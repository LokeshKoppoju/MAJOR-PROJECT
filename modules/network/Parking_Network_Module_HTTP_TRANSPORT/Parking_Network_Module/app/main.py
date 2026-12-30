from __future__ import annotations

import asyncio
import hashlib
import hmac
import math
import threading
import time as monotonic_time
from dataclasses import dataclass
from datetime import datetime, time as time_type, timedelta, timezone
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import delete, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .adapters import (
    HTTPPMSAdapter,
    MockPMSAdapter,
    PMSAdapter,
    PMSAuthenticationError,
    PMSMalformedResponseError,
    PMSUnavailableError,
    PMSConfigurationError,
)
from .config import Settings, settings
from .database import Database, create_database
from .models import (
    AuditEvent,
    Facility,
    FacilityClosure,
    FacilityCredential,
    FacilityFeature,
    FacilityVehicleType,
    Feature,
    HealthRecord,
    OperatingHour,
    Operator,
    OperatorCredential,
    SearchContext,
    SearchContextItem,
    VehicleType,
    utcnow as model_utcnow,
)
from .network_service import (
    InvalidCursorError,
    create_cursor,
    create_search_context,
    haversine_meters,
    is_closed_during,
    operating_hours_cover,
    parse_cursor,
    purge_expired_search_contexts,
)
from .schemas import (
    AvailabilityResult,
    AvailabilityStatus,
    BasicMessage,
    CapabilityResult,
    DiscoveryFacilityResult,
    DiscoverySearchRequest,
    DiscoverySearchResponse,
    FacilityMetadataPatch,
    FacilityProjection,
    FacilityRegistrationRequest,
    FacilityClosureRequest,
    OperatingHoursUpdateRequest,
    TaxonomyStatusPatch,
    FacilitySummary,
    Freshness,
    HealthStatus,
    MockPMSConfig,
    MockPMSConfigResponse,
    OperatorCreateRequest,
    OperatorTokenResponse,
    PriceEstimateResult,
    RegistrationResponse,
    RegistrationStatus,
    TaxonomyCreateRequest,
    TaxonomyItem,
)
from .security import (
    authenticate_operator,
    decrypt_secret,
    encrypt_secret,
    new_opaque_token,
    parse_bearer,
    token_hash,
    verify_audit_chain,
    write_audit,
)


def as_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def public_now() -> datetime:
    return datetime.now(timezone.utc)


def normalized_name(value: str) -> str:
    return " ".join(value.lower().split())


def taxonomy_item(row: VehicleType | Feature) -> dict[str, Any]:
    return {
        "code": row.code,
        "name": row.name,
        "description": row.description,
        "is_active": row.is_active,
    }


def get_facility_vehicle_codes(db: Session, parking_id: str) -> list[str]:
    rows = db.execute(
        select(VehicleType.code)
        .join(FacilityVehicleType, FacilityVehicleType.vehicle_type_id == VehicleType.vehicle_type_id)
        .where(FacilityVehicleType.parking_id == parking_id)
        .order_by(VehicleType.code)
    ).all()
    return [row[0] for row in rows]


def get_facility_feature_rows(db: Session, parking_id: str) -> list[tuple[Feature, FacilityFeature]]:
    return list(
        db.execute(
            select(Feature, FacilityFeature)
            .join(FacilityFeature, FacilityFeature.feature_id == Feature.feature_id)
            .where(FacilityFeature.parking_id == parking_id)
            .order_by(Feature.code)
        ).all()
    )


def get_facility_feature_codes(db: Session, parking_id: str) -> list[str]:
    return [feature.code for feature, relation in get_facility_feature_rows(db, parking_id) if relation.support_status == "SUPPORTED"]


def facility_summary(db: Session, facility: Facility) -> dict[str, Any]:
    return {
        "parking_id": facility.parking_id,
        "name": facility.name,
        "description": facility.description,
        "address": facility.address,
        "latitude": facility.latitude,
        "longitude": facility.longitude,
        "timezone": facility.timezone,
        "api_version": facility.api_version,
        "registration_status": facility.registration_status,
        "health_status": facility.health_status,
        "duplicate_review_required": facility.duplicate_review_required,
        "vehicle_type_codes": get_facility_vehicle_codes(db, facility.parking_id),
        "feature_codes": get_facility_feature_codes(db, facility.parking_id),
        "created_at": as_utc(facility.created_at),
        "updated_at": as_utc(facility.updated_at),
    }


def get_db(request: Request):
    db = request.app.state.database.session_factory()
    try:
        yield db
    finally:
        db.close()


def require_admin(request: Request, authorization: str | None = Header(default=None)) -> str:
    token = parse_bearer(authorization)
    if not token or not hmac.compare_digest(token, request.app.state.settings.admin_token):
        raise HTTPException(status_code=401, detail={"code": "AUTHENTICATION_REQUIRED", "message": "Valid administrator credentials are required."})
    return "admin"


def require_operator(
    request: Request,
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> Operator:
    token = parse_bearer(authorization)
    operator = authenticate_operator(db, token)
    if operator is None:
        raise HTTPException(status_code=401, detail={"code": "OPERATOR_AUTHENTICATION_REQUIRED", "message": "Valid operator credentials are required."})
    return operator


@dataclass
class QueryOutcome:
    parking_id: str
    kind: str  # OK, UNREACHABLE, AUTH_FAILURE, MALFORMED
    health_status: str = "UNKNOWN"
    capability_statuses: dict[str, str] | None = None
    availability: dict[str, Any] | None = None
    elapsed_ms: int | None = None
    failure_reason: str | None = None


async def query_one_pms(
    adapter: PMSAdapter,
    facility: Facility,
    starts_at: datetime,
    ends_at: datetime,
    timeout_seconds: float,
    semaphore: asyncio.Semaphore,
    vehicle_type: str | None = None,
    features: tuple[str, ...] = (),
) -> QueryOutcome:
    last_reason = "PMS_UNREACHABLE"
    started_total = monotonic_time.perf_counter()
    for attempt in range(2):
        try:
            async with semaphore:
                async def one_attempt():
                    filters = {"vehicle_type": vehicle_type, "features": features} if isinstance(adapter, HTTPPMSAdapter) else {}
                    return await asyncio.gather(
                        adapter.health_check(facility.parking_id),
                        adapter.get_capabilities(facility.parking_id),
                        adapter.check_availability(facility.parking_id, starts_at, ends_at, **filters),
                    )
                health, capabilities, availability = await asyncio.wait_for(
                    one_attempt(), timeout=timeout_seconds
                )
            if not isinstance(health, dict) or health.get("status") not in {"HEALTHY", "DEGRADED"}:
                raise PMSMalformedResponseError("Invalid health response")
            if not isinstance(capabilities, dict):
                raise PMSMalformedResponseError("Invalid capability response")
            for code, state in capabilities.items():
                if not isinstance(code, str) or state not in {"AVAILABLE", "UNAVAILABLE", "UNKNOWN"}:
                    raise PMSMalformedResponseError("Invalid capability response")
            if not isinstance(availability, dict):
                raise PMSMalformedResponseError("Invalid availability response")
            if availability.get("status") not in {"AVAILABLE", "FULL"}:
                raise PMSMalformedResponseError("Invalid availability status")
            count = availability.get("available_slot_count")
            if isinstance(count, bool) or not isinstance(count, int) or count < 0:
                raise PMSMalformedResponseError("Invalid availability count")
            checked_at = availability.get("checked_at")
            if not isinstance(checked_at, datetime) or checked_at.tzinfo is None or checked_at.utcoffset() is None:
                raise PMSMalformedResponseError("Availability timestamp must be timezone-aware")
            if as_utc(checked_at) > public_now() + timedelta(seconds=10):
                raise PMSMalformedResponseError("Availability timestamp is unreasonably far in the future")
            estimate = availability.get("estimated_total_minor")
            currency = availability.get("currency")
            if isinstance(estimate, bool) or not isinstance(estimate, int) or estimate < 0:
                raise PMSMalformedResponseError("Invalid price estimate")
            if not isinstance(currency, str) or len(currency) != 3 or not currency.isalpha() or currency.upper() != currency:
                raise PMSMalformedResponseError("Invalid currency")
            # Copy and normalize untrusted adapter data before it reaches response models.
            availability = dict(availability)
            availability["checked_at"] = as_utc(checked_at)
            availability["currency"] = currency
            capabilities = {key.upper(): value for key, value in capabilities.items()}
            return QueryOutcome(
                parking_id=facility.parking_id,
                kind="OK",
                health_status=health["status"],
                capability_statuses=capabilities,
                availability=availability,
                elapsed_ms=int((monotonic_time.perf_counter() - started_total) * 1000),
            )
        except PMSAuthenticationError:
            return QueryOutcome(
                parking_id=facility.parking_id,
                kind="AUTH_FAILURE",
                elapsed_ms=int((monotonic_time.perf_counter() - started_total) * 1000),
                failure_reason="PMS_AUTHENTICATION_FAILED",
            )
        except PMSMalformedResponseError:
            return QueryOutcome(
                parking_id=facility.parking_id,
                kind="MALFORMED",
                elapsed_ms=int((monotonic_time.perf_counter() - started_total) * 1000),
                failure_reason="PMS_INVALID_RESPONSE",
            )
        except (asyncio.TimeoutError, TimeoutError, PMSUnavailableError) as exc:
            last_reason = "PMS_TIMEOUT" if isinstance(exc, (asyncio.TimeoutError, TimeoutError)) else "PMS_UNREACHABLE"
            if attempt == 0:
                continue
        except Exception:
            return QueryOutcome(
                parking_id=facility.parking_id,
                kind="MALFORMED",
                elapsed_ms=int((monotonic_time.perf_counter() - started_total) * 1000),
                failure_reason="PMS_ADAPTER_ERROR",
            )
    return QueryOutcome(
        parking_id=facility.parking_id,
        kind="UNREACHABLE",
        elapsed_ms=int((monotonic_time.perf_counter() - started_total) * 1000),
        failure_reason=last_reason,
    )


def capability_result_rows(
    db: Session, facility: Facility, outcome: QueryOutcome | None
) -> list[dict[str, Any]]:
    checked_at = None
    statuses = outcome.capability_statuses if outcome and outcome.kind == "OK" else {}
    if outcome and outcome.availability:
        checked_at = outcome.availability.get("checked_at")
    results: list[dict[str, Any]] = []
    for feature, relation in get_facility_feature_rows(db, facility.parking_id):
        if relation.support_status != "SUPPORTED":
            continue
        op_status = statuses.get(feature.code, "UNKNOWN")
        results.append({
            "code": feature.code,
            "support_status": "SUPPORTED",
            "operational_status": op_status,
            "checked_at": checked_at,
        })
    return results


def outcome_to_result(
    db: Session,
    facility: Facility,
    outcome: QueryOutcome | None,
    distance_meters: int,
    outside_preferred: bool,
    required_features: list[str],
) -> dict[str, Any] | None:
    caps = outcome.capability_statuses if outcome and outcome.kind == "OK" else {}
    if required_features:
        # Hard constraints are not satisfied by UNKNOWN, missing, or unavailable capability data.
        for code in required_features:
            if caps.get(code) != "AVAILABLE":
                return None
    if outcome and outcome.kind in {"AUTH_FAILURE", "MALFORMED"}:
        return None

    health_status = facility.health_status if outcome and outcome.kind == "OK" else "UNKNOWN"
    availability_data = outcome.availability if outcome and outcome.kind == "OK" else None
    if availability_data:
        checked_at = as_utc(availability_data["checked_at"])
        age_seconds = max(0.0, (public_now() - checked_at).total_seconds())
        if age_seconds <= settings.availability_fresh_seconds:
            freshness = "FRESH"
            availability_status = availability_data["status"]
            price_status = "AVAILABLE"
            estimated_total = availability_data["estimated_total_minor"]
            currency = availability_data["currency"]
        elif age_seconds <= settings.availability_unknown_seconds:
            freshness = "AGING"
            availability_status = availability_data["status"]
            price_status = "AVAILABLE"
            estimated_total = availability_data["estimated_total_minor"]
            currency = availability_data["currency"]
        else:
            freshness = "UNKNOWN"
            availability_status = "UNKNOWN"
            price_status = "UNKNOWN"
            estimated_total = None
            currency = None
        slot_count = availability_data["available_slot_count"] if freshness != "UNKNOWN" else None
    else:
        checked_at = None
        freshness = "UNKNOWN"
        availability_status = "UNREACHABLE" if outcome and outcome.kind == "UNREACHABLE" else "UNKNOWN"
        price_status = "UNKNOWN"
        slot_count = None
        estimated_total = None
        currency = None

    return {
        "parking_id": facility.parking_id,
        "name": facility.name,
        "address": facility.address,
        "location": {"latitude": facility.latitude, "longitude": facility.longitude},
        "distance_meters": distance_meters,
        "timezone": facility.timezone,
        "registration_status": facility.registration_status,
        "health_status": health_status,
        "vehicle_type_codes": get_facility_vehicle_codes(db, facility.parking_id),
        "features": capability_result_rows(db, facility, outcome),
        "availability": {
            "status": availability_status,
            "available_slot_count": slot_count,
            "checked_at": checked_at,
            "freshness": freshness,
        },
        "price_estimate": {
            "status": price_status,
            "estimated_total_minor": estimated_total,
            "currency": currency,
            "basis": "REQUESTED_INTERVAL",
            "checked_at": checked_at,
            "freshness": freshness,
        },
        "outside_preferred_radius": outside_preferred,
    }


def persist_outcome(db: Session, request: Request, facility: Facility, outcome: QueryOutcome) -> None:
    checked_at = public_now()
    if outcome.kind == "OK":
        previous_record = db.scalar(
            select(HealthRecord)
            .where(HealthRecord.parking_id == facility.parking_id)
            .order_by(HealthRecord.checked_at.desc(), HealthRecord.health_record_id.desc())
            .limit(1)
        )
        previous_check_succeeded = bool(
            previous_record
            and previous_record.status in {"HEALTHY", "DEGRADED"}
            and previous_record.failure_reason is None
        )
        if facility.health_status in {"UNKNOWN", "DEGRADED", "RECOVERING"} and not previous_check_succeeded:
            facility.health_status = "RECOVERING"
        else:
            facility.health_status = outcome.health_status
        facility.last_health_check = checked_at
        for feature, relation in get_facility_feature_rows(db, facility.parking_id):
            status_value = (outcome.capability_statuses or {}).get(feature.code, "UNKNOWN")
            relation.operational_status = status_value
            relation.operational_checked_at = checked_at
        # Store the observed check separately from the aggregate recovery state.
        record_status = outcome.health_status
        reason = None
    elif outcome.kind == "UNREACHABLE":
        facility.health_status = "UNKNOWN"
        facility.last_health_check = checked_at
        record_status = "UNKNOWN"
        reason = outcome.failure_reason or "PMS_UNREACHABLE"
    else:
        facility.health_status = "DEGRADED"
        facility.last_health_check = checked_at
        record_status = "DEGRADED"
        reason = outcome.failure_reason or "PMS_INVALID_RESPONSE"

    db.add(HealthRecord(
        parking_id=facility.parking_id,
        status=record_status,
        response_time_ms=outcome.elapsed_ms,
        checked_at=checked_at,
        failure_reason=reason,
    ))
    if outcome.kind == "AUTH_FAILURE":
        write_audit(
            db,
            event_type="PMS_AUTH_FAILED",
            actor_type="NETWORK",
            actor_id="discovery",
            parking_id=facility.parking_id,
            request_id=getattr(request.state, "request_id", None),
            result="DENIED",
            metadata={"reason": "PMS_AUTHENTICATION_FAILED"},
        )
    elif outcome.kind in {"UNREACHABLE", "MALFORMED"}:
        write_audit(
            db,
            event_type="PMS_DISCOVERY_FAILURE",
            actor_type="NETWORK",
            actor_id="discovery",
            parking_id=facility.parking_id,
            request_id=getattr(request.state, "request_id", None),
            result="FAILED",
            metadata={"reason": outcome.failure_reason or "PMS_UNREACHABLE"},
        )


def configure_pms_adapter_for_facility(adapter: PMSAdapter, facility: Facility, db: Session) -> None:
    """Load the facility-scoped machine credential and connection metadata into the adapter."""
    active = db.scalars(
        select(FacilityCredential)
        .where(FacilityCredential.parking_id == facility.parking_id, FacilityCredential.status == "ACTIVE")
        .order_by(FacilityCredential.created_at.desc())
    ).first()
    credential_id = None
    credential_secret = None
    if active is not None:
        credential_id = active.credential_reference
        credential_secret = decrypt_secret(active.secret_encrypted)
    try:
        adapter.ensure_facility(
            facility.parking_id,
            get_facility_feature_codes(db, facility.parking_id),
            get_facility_vehicle_codes(db, facility.parking_id),
            api_base_url=facility.api_base_url,
            api_version=facility.api_version,
            credential_id=credential_id,
            credential_secret=credential_secret,
            facility_ref=facility.pms_facility_ref,
        )
    except TypeError:
        # Backward-compatible path for third-party adapters implementing only the frozen mock signature.
        adapter.ensure_facility(
            facility.parking_id,
            get_facility_feature_codes(db, facility.parking_id),
            get_facility_vehicle_codes(db, facility.parking_id),
        )


def create_app(
    database_url: str | None = None,
    *,
    adapter: PMSAdapter | None = None,
    custom_settings: Settings | None = None,
) -> FastAPI:
    runtime_settings = custom_settings or settings
    database = create_database(database_url or runtime_settings.database_url)
    if adapter is not None:
        pms_adapter = adapter
    elif runtime_settings.pms_adapter_mode == "http":
        pms_adapter = HTTPPMSAdapter(
            timeout_seconds=runtime_settings.pms_request_timeout_seconds,
            allow_insecure_http=runtime_settings.pms_allow_insecure_http,
            allow_local_destinations=runtime_settings.pms_allow_local_destinations,
            timestamp_skew_seconds=runtime_settings.pms_timestamp_skew_seconds,
        )
    else:
        pms_adapter = MockPMSAdapter()

    app = FastAPI(
        title="Parking Network API",
        version="1.0.0",
        description=(
            "Facility registry, discovery and routing boundary. The Network is not the source of truth "
            "for reservations, sessions, payment, QR credentials, slot state or barrier authorization."
        ),
        openapi_url="/openapi.json",
        docs_url="/docs",
        redoc_url="/redoc",
    )
    app.state.database = database
    app.state.pms_adapter = pms_adapter
    app.state.settings = runtime_settings
    app.state.rate_limit_buckets = {}
    app.state.rate_limit_lock = threading.Lock()
    if hasattr(pms_adapter, "close"):
        app.router.add_event_handler("shutdown", pms_adapter.close)

    @app.middleware("http")
    async def request_id_middleware(request: Request, call_next):
        candidate = request.headers.get("X-Request-ID")
        if candidate and len(candidate) <= 100 and all(c.isalnum() or c in "._-" for c in candidate):
            request_id = candidate
        else:
            request_id = f"req_{uuid4().hex}"
        request.state.request_id = request_id
        if request.url.path.startswith("/api/") and request.method.upper() != "OPTIONS":
            now = monotonic_time.monotonic()
            client_ip = request.client.host if request.client else "unknown"
            authorization = request.headers.get("Authorization", "")
            identity_key = hashlib.sha256(authorization.encode("utf-8")).hexdigest() if authorization else client_ip
            is_discovery = request.url.path == "/api/v1/discovery/search" or request.url.path.startswith("/api/v1/discovery/searches/")
            identity_limit = runtime_settings.discovery_rate_limit_per_minute if is_discovery else runtime_settings.api_rate_limit_per_minute
            checks = [
                (f"ip:{client_ip}", runtime_settings.ip_rate_limit_per_minute),
                (f"identity:{identity_key}:{'discovery' if is_discovery else 'api'}", identity_limit),
            ]
            retry_after = None
            with request.app.state.rate_limit_lock:
                buckets = request.app.state.rate_limit_buckets
                for key, _limit in checks:
                    bucket = buckets.get(key)
                    if bucket is None or now - bucket[0] >= 60.0:
                        buckets[key] = (now, 0)
                for key, limit in checks:
                    started, count = buckets[key]
                    if count >= limit:
                        retry_after = max(1, int(60.0 - (now - started)))
                        break
                if retry_after is None:
                    for key, _limit in checks:
                        started, count = buckets[key]
                        buckets[key] = (started, count + 1)
                    if len(buckets) > 10000:
                        stale = [key for key, (started, _count) in buckets.items() if now - started >= 60.0]
                        for key in stale:
                            buckets.pop(key, None)
            if retry_after is not None:
                response = JSONResponse(
                    status_code=429,
                    content={
                        "error": {"code": "RATE_LIMIT_EXCEEDED", "message": "Too many requests. Please retry later.", "details": [], "retryable": True},
                        "request_id": request_id,
                    },
                    headers={"Retry-After": str(retry_after), "X-Request-ID": request_id},
                )
                return response
        response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        return response

    @app.exception_handler(HTTPException)
    async def http_error_handler(request: Request, exc: HTTPException):
        detail = exc.detail
        if isinstance(detail, dict):
            code = str(detail.get("code", "REQUEST_FAILED"))
            message = str(detail.get("message", "The request could not be completed."))
            extra = detail.get("details", [])
            retryable = bool(detail.get("retryable", False))
        else:
            code = "REQUEST_FAILED"
            message = str(detail)
            extra = []
            retryable = exc.status_code in {429, 502, 503, 504}
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "error": {"code": code, "message": message, "details": extra, "retryable": retryable},
                "request_id": getattr(request.state, "request_id", "unknown"),
            },
            headers=exc.headers,
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(request: Request, exc: RequestValidationError):
        details = [
            {"loc": [str(v) for v in error.get("loc", [])], "msg": error.get("msg", "Invalid value"), "type": error.get("type", "value_error")}
            for error in exc.errors()
        ]
        return JSONResponse(
            status_code=422,
            content={
                "error": {"code": "VALIDATION_ERROR", "message": "Request validation failed.", "details": details, "retryable": False},
                "request_id": getattr(request.state, "request_id", "unknown"),
            },
        )

    @app.get("/health", tags=["System"])
    def health():
        return {
            "status": "ok",
            "service": "parking-network",
            "api_version": "v1",
            "pms_adapter": runtime_settings.pms_adapter_mode,
            "limits": {
                "max_discovery_radius_km": runtime_settings.max_discovery_radius_km,
                "max_candidates_per_search": runtime_settings.max_candidates_per_search,
                "max_page_size": runtime_settings.max_page_size,
                "discovery_rate_limit_per_minute": runtime_settings.discovery_rate_limit_per_minute,
            },
        }

    @app.get("/api/v1/vehicle-types", response_model=list[TaxonomyItem], tags=["Taxonomy"])
    def list_vehicle_types(active_only: bool = True, db: Session = Depends(get_db)):
        statement = select(VehicleType)
        if active_only:
            statement = statement.where(VehicleType.is_active.is_(True))
        return [taxonomy_item(row) for row in db.scalars(statement.order_by(VehicleType.code)).all()]

    @app.get("/api/v1/features", response_model=list[TaxonomyItem], tags=["Taxonomy"])
    def list_features(active_only: bool = True, db: Session = Depends(get_db)):
        statement = select(Feature)
        if active_only:
            statement = statement.where(Feature.is_active.is_(True))
        return [taxonomy_item(row) for row in db.scalars(statement.order_by(Feature.code)).all()]

    @app.patch("/api/v1/admin/vehicle-types/{code}", response_model=TaxonomyItem, tags=["Administration"])
    def patch_vehicle_type_status(
        code: str,
        body: TaxonomyStatusPatch,
        request: Request,
        _admin: str = Depends(require_admin),
        db: Session = Depends(get_db),
    ):
        row = db.scalar(select(VehicleType).where(VehicleType.code == code.upper()))
        if row is None:
            raise HTTPException(status_code=404, detail={"code": "VEHICLE_TYPE_NOT_FOUND", "message": "Vehicle type not found."})
        row.is_active = body.is_active
        write_audit(db, event_type="VEHICLE_TYPE_STATUS_CHANGED", actor_type="ADMIN", actor_id="admin", request_id=request.state.request_id, result="SUCCESS", metadata={"code": row.code, "is_active": row.is_active})
        db.commit()
        db.refresh(row)
        return taxonomy_item(row)

    @app.patch("/api/v1/admin/features/{code}", response_model=TaxonomyItem, tags=["Administration"])
    def patch_feature_status(
        code: str,
        body: TaxonomyStatusPatch,
        request: Request,
        _admin: str = Depends(require_admin),
        db: Session = Depends(get_db),
    ):
        row = db.scalar(select(Feature).where(Feature.code == code.upper()))
        if row is None:
            raise HTTPException(status_code=404, detail={"code": "FEATURE_NOT_FOUND", "message": "Feature not found."})
        row.is_active = body.is_active
        write_audit(db, event_type="FEATURE_STATUS_CHANGED", actor_type="ADMIN", actor_id="admin", request_id=request.state.request_id, result="SUCCESS", metadata={"code": row.code, "is_active": row.is_active})
        db.commit()
        db.refresh(row)
        return taxonomy_item(row)

    @app.post("/api/v1/admin/operators", response_model=OperatorTokenResponse, status_code=201, tags=["Administration"])
    def create_operator(
        body: OperatorCreateRequest,
        request: Request,
        _admin: str = Depends(require_admin),
        db: Session = Depends(get_db),
    ):
        operator = Operator(name=body.name, status="ACTIVE")
        db.add(operator)
        db.flush()
        raw_token = new_opaque_token("op_")
        credential = OperatorCredential(
            operator_id=operator.operator_id,
            token_hash=token_hash(raw_token),
            token_prefix=raw_token[:10],
            status="ACTIVE",
        )
        db.add(credential)
        write_audit(
            db,
            event_type="OPERATOR_REGISTERED",
            actor_type="ADMIN",
            actor_id="admin",
            request_id=request.state.request_id,
            result="SUCCESS",
            metadata={"operator_id": operator.operator_id},
        )
        db.commit()
        return {
            "operator_id": operator.operator_id,
            "name": operator.name,
            "operator_token": raw_token,
        }

    @app.post("/api/v1/admin/vehicle-types", response_model=TaxonomyItem, status_code=201, tags=["Administration"])
    def create_vehicle_type(
        body: TaxonomyCreateRequest,
        request: Request,
        _admin: str = Depends(require_admin),
        db: Session = Depends(get_db),
    ):
        if db.scalar(select(VehicleType).where(VehicleType.code == body.code)):
            raise HTTPException(status_code=409, detail={"code": "VEHICLE_TYPE_EXISTS", "message": "Vehicle type code already exists."})
        row = VehicleType(code=body.code, name=body.name, description=body.description, is_active=True)
        db.add(row)
        write_audit(db, event_type="VEHICLE_TYPE_CREATED", actor_type="ADMIN", actor_id="admin", request_id=request.state.request_id, result="SUCCESS", metadata={"code": body.code})
        db.commit()
        return taxonomy_item(row)

    @app.post("/api/v1/admin/features", response_model=TaxonomyItem, status_code=201, tags=["Administration"])
    def create_feature(
        body: TaxonomyCreateRequest,
        request: Request,
        _admin: str = Depends(require_admin),
        db: Session = Depends(get_db),
    ):
        if db.scalar(select(Feature).where(Feature.code == body.code)):
            raise HTTPException(status_code=409, detail={"code": "FEATURE_EXISTS", "message": "Feature code already exists."})
        row = Feature(code=body.code, name=body.name, description=body.description, is_active=True)
        db.add(row)
        write_audit(db, event_type="FEATURE_CREATED", actor_type="ADMIN", actor_id="admin", request_id=request.state.request_id, result="SUCCESS", metadata={"code": body.code})
        db.commit()
        return taxonomy_item(row)

    @app.get("/api/v1/admin/audit-events", tags=["Administration"])
    def list_audit_events(
        _admin: str = Depends(require_admin),
        limit: int = Query(default=100, ge=1, le=500),
        db: Session = Depends(get_db),
    ):
        rows = db.scalars(select(AuditEvent).order_by(AuditEvent.sequence_no.desc()).limit(limit)).all()
        return [
            {
                "sequence_no": row.sequence_no,
                "audit_id": row.audit_id,
                "event_type": row.event_type,
                "actor_type": row.actor_type,
                "actor_id": row.actor_id,
                "parking_id": row.parking_id,
                "request_id": row.request_id,
                "timestamp": as_utc(row.timestamp),
                "result": row.result,
                "metadata": row.metadata_json,
                "previous_hash": row.previous_hash,
                "event_hash": row.event_hash,
            }
            for row in rows
        ]

    @app.get("/api/v1/admin/audit-events/verify", tags=["Administration"])
    def verify_audit_events(
        _admin: str = Depends(require_admin),
        db: Session = Depends(get_db),
    ):
        rows = db.scalars(select(AuditEvent).order_by(AuditEvent.sequence_no.asc())).all()
        verified = verify_audit_chain(rows)
        return {
            "verified": verified,
            "event_count": len(rows),
            "tail_hash": rows[-1].event_hash if rows else None,
            "verification_scope": "Application-level hash chain. For production tamper evidence, anchor hashes in an external append-only/WORM system.",
        }

    @app.post("/api/v1/operator/facilities", response_model=RegistrationResponse, status_code=201, tags=["Operator Facilities"])
    def register_facility(
        body: FacilityRegistrationRequest,
        request: Request,
        operator: Operator = Depends(require_operator),
        db: Session = Depends(get_db),
    ):
        vehicle_rows = list(db.scalars(select(VehicleType).where(VehicleType.code.in_(body.vehicle_type_codes), VehicleType.is_active.is_(True))).all())
        feature_rows = list(db.scalars(select(Feature).where(Feature.code.in_(body.feature_codes), Feature.is_active.is_(True))).all()) if body.feature_codes else []
        if {row.code for row in vehicle_rows} != set(body.vehicle_type_codes):
            raise HTTPException(status_code=422, detail={"code": "UNKNOWN_VEHICLE_TYPE", "message": "One or more vehicle_type_codes are unknown or inactive."})
        if {row.code for row in feature_rows} != set(body.feature_codes):
            raise HTTPException(status_code=422, detail={"code": "UNKNOWN_FEATURE", "message": "One or more feature_codes are unknown or inactive."})

        normalized = normalized_name(body.name)
        normalized_url = body.api_base_url.rstrip("/").lower()
        possible_rows = db.scalars(select(Facility).where(or_(
            Facility.normalized_name == normalized,
            func.lower(Facility.api_base_url) == normalized_url,
        ))).all()
        duplicate_review = False
        for existing in possible_rows:
            distance = haversine_meters(body.latitude, body.longitude, existing.latitude, existing.longitude)
            same_name = existing.normalized_name == normalized
            same_endpoint = existing.api_base_url.rstrip("/").lower() == normalized_url
            same_pms_ref = existing.pms_facility_ref == (body.pms_facility_ref or "")
            if (
                existing.operator_id == operator.operator_id
                and same_name
                and distance <= 20
                and same_endpoint
                and same_pms_ref
            ):
                raise HTTPException(status_code=409, detail={"code": "DUPLICATE_FACILITY", "message": "A matching facility identity is already registered for this operator."})
            if same_name and distance <= 150:
                duplicate_review = True
            if same_endpoint:
                # Shared PMS endpoints are supported only with distinct per-facility refs under
                # one operator. Unmapped/reused or cross-operator endpoints need review.
                explicitly_mapped_share = (
                    existing.operator_id == operator.operator_id
                    and bool(existing.pms_facility_ref)
                    and bool(body.pms_facility_ref)
                    and not same_pms_ref
                )
                if not explicitly_mapped_share:
                    duplicate_review = True

        parking_id = "PARK-" + uuid4().hex[:8].upper()
        facility = Facility(
            parking_id=parking_id,
            operator_id=operator.operator_id,
            name=body.name,
            normalized_name=normalized_name(body.name),
            description=body.description,
            address=body.address,
            latitude=body.latitude,
            longitude=body.longitude,
            timezone=body.timezone,
            api_base_url=body.api_base_url,
            pms_facility_ref=body.pms_facility_ref or "",
            api_version=body.api_version,
            registration_status="PENDING_REVIEW" if duplicate_review else "PENDING",
            health_status="UNKNOWN",
            duplicate_review_required=duplicate_review,
        )
        db.add(facility)
        db.flush()
        for row in vehicle_rows:
            db.add(FacilityVehicleType(parking_id=parking_id, vehicle_type_id=row.vehicle_type_id))
        for row in feature_rows:
            db.add(FacilityFeature(parking_id=parking_id, feature_id=row.feature_id, support_status="SUPPORTED", operational_status="UNKNOWN"))
        for hours in body.operating_hours:
            db.add(OperatingHour(
                parking_id=parking_id,
                day_of_week=hours.day_of_week,
                opens_at=hours.opens_at,
                closes_at=hours.closes_at,
                is_closed=hours.is_closed,
            ))
        write_audit(
            db,
            event_type="FACILITY_REGISTERED",
            actor_type="OPERATOR",
            actor_id=operator.operator_id,
            parking_id=parking_id,
            request_id=request.state.request_id,
            result="PENDING_REVIEW" if duplicate_review else "PENDING",
            metadata={"api_host": urlsplit(body.api_base_url).hostname, "duplicate_review_required": duplicate_review},
        )
        db.commit()
        return {
            "parking_id": parking_id,
            "registration_status": facility.registration_status,
            "duplicate_review_required": duplicate_review,
            "message": "Possible duplicate requires review." if duplicate_review else "Facility registered and awaiting verification.",
        }

    @app.get("/api/v1/operator/facilities", response_model=list[FacilitySummary], tags=["Operator Facilities"])
    def list_operator_facilities(
        operator: Operator = Depends(require_operator),
        db: Session = Depends(get_db),
    ):
        rows = db.scalars(select(Facility).where(Facility.operator_id == operator.operator_id).order_by(Facility.created_at.desc())).all()
        return [facility_summary(db, row) for row in rows]

    @app.get("/api/v1/operator/facilities/{parking_id}", response_model=FacilitySummary, tags=["Operator Facilities"])
    def get_operator_facility(
        parking_id: str,
        operator: Operator = Depends(require_operator),
        db: Session = Depends(get_db),
    ):
        facility = db.get(Facility, parking_id)
        if facility is None or facility.operator_id != operator.operator_id:
            raise HTTPException(status_code=404, detail={"code": "FACILITY_NOT_FOUND", "message": "Facility not found."})
        return facility_summary(db, facility)

    @app.get("/api/v1/directory", tags=["Discovery"])
    def public_directory(offset: int = 0, limit: int = 100, db: Session = Depends(get_db)):
        if offset < 0 or not 1 <= limit <= 100:
            raise HTTPException(422, "Invalid directory pagination")
        rows = db.scalars(select(Facility).where(
            Facility.registration_status == "ACTIVE"
        ).order_by(Facility.parking_id).offset(offset).limit(limit + 1)).all()
        return {"results": [facility_summary(db, row) for row in rows[:limit]],
                "next_offset": offset + limit if len(rows) > limit else None}

    @app.get("/api/v1/facilities/{parking_id}", response_model=FacilitySummary, tags=["Discovery"])
    def get_public_facility(parking_id: str, db: Session = Depends(get_db)):
        facility = db.get(Facility, parking_id)
        if facility is None or facility.registration_status != "ACTIVE":
            raise HTTPException(status_code=404, detail={"code": "FACILITY_NOT_FOUND", "message": "Facility not found."})
        return facility_summary(db, facility)

    @app.patch("/api/v1/operator/facilities/{parking_id}", response_model=FacilitySummary, tags=["Operator Facilities"])
    def patch_operator_facility(
        parking_id: str,
        body: FacilityMetadataPatch,
        request: Request,
        operator: Operator = Depends(require_operator),
        db: Session = Depends(get_db),
    ):
        facility = db.get(Facility, parking_id)
        if facility is None or facility.operator_id != operator.operator_id:
            raise HTTPException(status_code=404, detail={"code": "FACILITY_NOT_FOUND", "message": "Facility not found."})
        changes = body.model_dump(exclude_unset=True)
        new_name = changes.get("name", facility.name)
        new_normalized_name = normalized_name(new_name)
        new_latitude = changes.get("latitude", facility.latitude)
        new_longitude = changes.get("longitude", facility.longitude)
        new_url = changes.get("api_base_url", facility.api_base_url).rstrip("/").lower()
        new_pms_ref = changes.get("pms_facility_ref", facility.pms_facility_ref) or ""
        identity_rows = db.scalars(select(Facility).where(
            Facility.parking_id != parking_id,
            or_(Facility.normalized_name == new_normalized_name, func.lower(Facility.api_base_url) == new_url),
        )).all()
        review_required = False
        for existing in identity_rows:
            distance = haversine_meters(new_latitude, new_longitude, existing.latitude, existing.longitude)
            same_name = existing.normalized_name == new_normalized_name
            same_endpoint = existing.api_base_url.rstrip("/").lower() == new_url
            same_pms_ref = existing.pms_facility_ref == new_pms_ref
            if facility.operator_id == existing.operator_id and same_name and distance <= 20 and same_endpoint and same_pms_ref:
                raise HTTPException(status_code=409, detail={"code": "DUPLICATE_FACILITY", "message": "The metadata change would duplicate another facility identity."})
            if same_name and distance <= 150:
                review_required = True
            if same_endpoint:
                explicit_share = facility.operator_id == existing.operator_id and bool(new_pms_ref) and bool(existing.pms_facility_ref) and not same_pms_ref
                if not explicit_share:
                    review_required = True
        for field, value in changes.items():
            if field == "pms_facility_ref":
                value = value or ""
            setattr(facility, field, value)
        facility.normalized_name = new_normalized_name
        facility.duplicate_review_required = review_required
        if review_required:
            facility.registration_status = "PENDING_REVIEW"
        elif facility.registration_status == "PENDING_REVIEW":
            facility.registration_status = "PENDING"
        if "api_base_url" in changes or "timezone" in changes or "pms_facility_ref" in changes:
            if not review_required:
                facility.registration_status = "PENDING"
            facility.health_status = "UNKNOWN"
            facility.verified_at = None
        facility.updated_at = public_now()
        write_audit(db, event_type="FACILITY_METADATA_UPDATED", actor_type="OPERATOR", actor_id=operator.operator_id, parking_id=parking_id, request_id=request.state.request_id, result="PENDING_REVIEW" if review_required else "SUCCESS", metadata={"fields": sorted(changes), "duplicate_review_required": review_required})
        db.commit()
        db.refresh(facility)
        return facility_summary(db, facility)

    @app.get("/api/v1/operator/facilities/{parking_id}/operating-hours", tags=["Operator Facilities"])
    def get_operator_operating_hours(
        parking_id: str,
        operator: Operator = Depends(require_operator),
        db: Session = Depends(get_db),
    ):
        facility = db.get(Facility, parking_id)
        if facility is None or facility.operator_id != operator.operator_id:
            raise HTTPException(status_code=404, detail={"code": "FACILITY_NOT_FOUND", "message": "Facility not found."})
        rows = db.scalars(select(OperatingHour).where(OperatingHour.parking_id == parking_id).order_by(OperatingHour.day_of_week, OperatingHour.opens_at)).all()
        return {"parking_id": parking_id, "timezone": facility.timezone, "operating_hours": [{
            "day_of_week": row.day_of_week,
            "opens_at": row.opens_at.isoformat() if row.opens_at else None,
            "closes_at": row.closes_at.isoformat() if row.closes_at else None,
            "is_closed": row.is_closed,
        } for row in rows]}

    @app.put("/api/v1/operator/facilities/{parking_id}/operating-hours", tags=["Operator Facilities"])
    def replace_operator_operating_hours(
        parking_id: str,
        body: OperatingHoursUpdateRequest,
        request: Request,
        operator: Operator = Depends(require_operator),
        db: Session = Depends(get_db),
    ):
        facility = db.get(Facility, parking_id)
        if facility is None or facility.operator_id != operator.operator_id:
            raise HTTPException(status_code=404, detail={"code": "FACILITY_NOT_FOUND", "message": "Facility not found."})
        db.execute(delete(OperatingHour).where(OperatingHour.parking_id == parking_id))
        for item in body.operating_hours:
            db.add(OperatingHour(
                parking_id=parking_id,
                day_of_week=item.day_of_week,
                opens_at=item.opens_at,
                closes_at=item.closes_at,
                is_closed=item.is_closed,
            ))
        facility.updated_at = public_now()
        write_audit(db, event_type="FACILITY_OPERATING_HOURS_REPLACED", actor_type="OPERATOR", actor_id=operator.operator_id, parking_id=parking_id, request_id=request.state.request_id, result="SUCCESS", metadata={"window_count": len(body.operating_hours)})
        db.commit()
        rows = db.scalars(select(OperatingHour).where(OperatingHour.parking_id == parking_id).order_by(OperatingHour.day_of_week, OperatingHour.opens_at)).all()
        return {"parking_id": parking_id, "timezone": facility.timezone, "operating_hours": [{
            "day_of_week": row.day_of_week,
            "opens_at": row.opens_at.isoformat() if row.opens_at else None,
            "closes_at": row.closes_at.isoformat() if row.closes_at else None,
            "is_closed": row.is_closed,
        } for row in rows]}

    @app.get("/api/v1/operator/facilities/{parking_id}/closures", tags=["Operator Facilities"])
    def list_operator_facility_closures(
        parking_id: str,
        include_expired: bool = False,
        operator: Operator = Depends(require_operator),
        db: Session = Depends(get_db),
    ):
        facility = db.get(Facility, parking_id)
        if facility is None or facility.operator_id != operator.operator_id:
            raise HTTPException(status_code=404, detail={"code": "FACILITY_NOT_FOUND", "message": "Facility not found."})
        statement = select(FacilityClosure).where(FacilityClosure.parking_id == parking_id)
        if not include_expired:
            statement = statement.where(FacilityClosure.ends_at > public_now())
        rows = db.scalars(statement.order_by(FacilityClosure.starts_at)).all()
        return {"parking_id": parking_id, "closures": [{
            "closure_id": row.closure_id,
            "starts_at": as_utc(row.starts_at),
            "ends_at": as_utc(row.ends_at),
            "reason": row.reason,
            "created_at": as_utc(row.created_at),
        } for row in rows]}

    @app.post("/api/v1/operator/facilities/{parking_id}/closures", status_code=201, tags=["Operator Facilities"])
    def create_operator_facility_closure(
        parking_id: str,
        body: FacilityClosureRequest,
        request: Request,
        operator: Operator = Depends(require_operator),
        db: Session = Depends(get_db),
    ):
        facility = db.get(Facility, parking_id)
        if facility is None or facility.operator_id != operator.operator_id:
            raise HTTPException(status_code=404, detail={"code": "FACILITY_NOT_FOUND", "message": "Facility not found."})
        closure = FacilityClosure(
            closure_id=str(uuid4()),
            parking_id=parking_id,
            starts_at=body.starts_at.astimezone(timezone.utc),
            ends_at=body.ends_at.astimezone(timezone.utc),
            reason=body.reason,
        )
        db.add(closure)
        write_audit(db, event_type="FACILITY_CLOSURE_CREATED", actor_type="OPERATOR", actor_id=operator.operator_id, parking_id=parking_id, request_id=request.state.request_id, result="SUCCESS", metadata={"closure_id": closure.closure_id, "starts_at": body.starts_at.isoformat(), "ends_at": body.ends_at.isoformat()})
        db.commit()
        return {"closure_id": closure.closure_id, "parking_id": parking_id, "starts_at": as_utc(closure.starts_at), "ends_at": as_utc(closure.ends_at), "reason": closure.reason}

    @app.delete("/api/v1/operator/facilities/{parking_id}/closures/{closure_id}", response_model=BasicMessage, tags=["Operator Facilities"])
    def delete_operator_facility_closure(
        parking_id: str,
        closure_id: str,
        request: Request,
        operator: Operator = Depends(require_operator),
        db: Session = Depends(get_db),
    ):
        facility = db.get(Facility, parking_id)
        closure = db.get(FacilityClosure, closure_id)
        if facility is None or facility.operator_id != operator.operator_id or closure is None or closure.parking_id != parking_id:
            raise HTTPException(status_code=404, detail={"code": "CLOSURE_NOT_FOUND", "message": "Closure not found."})
        db.delete(closure)
        write_audit(db, event_type="FACILITY_CLOSURE_DELETED", actor_type="OPERATOR", actor_id=operator.operator_id, parking_id=parking_id, request_id=request.state.request_id, result="SUCCESS", metadata={"closure_id": closure_id})
        db.commit()
        return {"message": "Temporary closure deleted."}

    @app.post("/api/v1/operator/facilities/{parking_id}/verification", response_model=RegistrationResponse, tags=["Operator Facilities"])
    async def verify_operator_facility(
        parking_id: str,
        request: Request,
        operator: Operator = Depends(require_operator),
        db: Session = Depends(get_db),
    ):
        facility = db.get(Facility, parking_id)
        if facility is None or facility.operator_id != operator.operator_id:
            raise HTTPException(status_code=404, detail={"code": "FACILITY_NOT_FOUND", "message": "Facility not found."})
        if facility.registration_status == "PENDING_REVIEW":
            raise HTTPException(status_code=409, detail={"code": "DUPLICATE_REVIEW_REQUIRED", "message": "An administrator must resolve the possible duplicate before verification."})
        facility.registration_status = "VERIFICATION"
        db.flush()
        adapter: PMSAdapter = request.app.state.pms_adapter
        try:
            configure_pms_adapter_for_facility(adapter, facility, db)
        except (PMSConfigurationError, ValueError):
            facility.registration_status = "REJECTED"
            facility.health_status = "UNKNOWN"
            write_audit(db, event_type="FACILITY_VERIFICATION_FAILED", actor_type="OPERATOR", actor_id=operator.operator_id, parking_id=parking_id, request_id=request.state.request_id, result="REJECTED", metadata={"reason": "PMS_CONFIGURATION_FAILED"})
            db.commit()
            return {"parking_id": parking_id, "registration_status": "REJECTED", "duplicate_review_required": False, "message": "PMS transport configuration is invalid."}
        try:
            async def verify_and_read_capabilities():
                verification_ok = await adapter.verify_facility(
                    parking_id, {"api_base_url": facility.api_base_url, "api_version": facility.api_version}
                )
                if not verification_ok:
                    return False, {}
                current_capabilities = await adapter.get_capabilities(parking_id)
                return True, current_capabilities
            okay, verified_capabilities = await asyncio.wait_for(
                verify_and_read_capabilities(),
                timeout=request.app.state.settings.pms_request_timeout_seconds,
            )
        except (asyncio.TimeoutError, TimeoutError, PMSUnavailableError, PMSAuthenticationError):
            okay, verified_capabilities = False, {}
        if not okay:
            facility.registration_status = "REJECTED"
            facility.health_status = "UNKNOWN"
            write_audit(db, event_type="FACILITY_VERIFICATION_FAILED", actor_type="OPERATOR", actor_id=operator.operator_id, parking_id=parking_id, request_id=request.state.request_id, result="REJECTED", metadata={"reason": "PMS_VERIFICATION_FAILED"})
            db.commit()
            return {"parking_id": parking_id, "registration_status": "REJECTED", "duplicate_review_required": False, "message": "PMS verification failed; review endpoint, credential and transport configuration, then retry after administrative reset."}
        checked_at = public_now()
        for feature, relation in get_facility_feature_rows(db, parking_id):
            relation.operational_status = verified_capabilities.get(feature.code, "UNKNOWN")
            relation.operational_checked_at = checked_at
        facility.registration_status = "ACTIVE"
        facility.health_status = "HEALTHY"
        facility.verified_at = checked_at
        facility.last_health_check = checked_at
        db.add(HealthRecord(parking_id=parking_id, status="HEALTHY", response_time_ms=0, checked_at=checked_at, failure_reason=None))
        write_audit(db, event_type="FACILITY_VERIFIED", actor_type="OPERATOR", actor_id=operator.operator_id, parking_id=parking_id, request_id=request.state.request_id, result="ACTIVE", metadata={"adapter": type(adapter).__name__})
        db.commit()
        return {"parking_id": parking_id, "registration_status": "ACTIVE", "duplicate_review_required": False, "message": "Facility passed PMS verification and is discoverable."}

    @app.post("/api/v1/admin/facilities/{parking_id}/review/approve", response_model=BasicMessage, tags=["Administration"])
    def approve_facility_review(
        parking_id: str,
        request: Request,
        _admin: str = Depends(require_admin),
        db: Session = Depends(get_db),
    ):
        facility = db.get(Facility, parking_id)
        if facility is None or facility.registration_status != "PENDING_REVIEW":
            raise HTTPException(status_code=404, detail={"code": "REVIEW_NOT_FOUND", "message": "No pending duplicate review exists for this facility."})
        facility.duplicate_review_required = False
        facility.registration_status = "PENDING"
        write_audit(db, event_type="FACILITY_DUPLICATE_REVIEW_APPROVED", actor_type="ADMIN", actor_id="admin", parking_id=parking_id, request_id=request.state.request_id, result="APPROVED", metadata={})
        db.commit()
        return {"message": "Facility review approved; operator may now verify the facility."}

    @app.get("/api/v1/admin/facilities", tags=["Administration"])
    def list_admin_facilities(
        _admin: str = Depends(require_admin),
        registration_status: str | None = Query(default=None, pattern=r"^(PENDING|VERIFICATION|ACTIVE|REJECTED|INACTIVE|SUSPENDED|PENDING_REVIEW)$"),
        limit: int = Query(default=100, ge=1, le=500),
        db: Session = Depends(get_db),
    ):
        statement = select(Facility)
        if registration_status:
            statement = statement.where(Facility.registration_status == registration_status)
        rows = db.scalars(statement.order_by(Facility.created_at.desc(), Facility.parking_id).limit(limit)).all()
        return [facility_summary(db, facility) for facility in rows]

    @app.get("/api/v1/admin/facilities/{parking_id}/health-records", tags=["Administration"])
    def list_facility_health_records(
        parking_id: str,
        _admin: str = Depends(require_admin),
        limit: int = Query(default=100, ge=1, le=500),
        db: Session = Depends(get_db),
    ):
        if db.get(Facility, parking_id) is None:
            raise HTTPException(status_code=404, detail={"code": "FACILITY_NOT_FOUND", "message": "Facility not found."})
        rows = db.scalars(select(HealthRecord).where(HealthRecord.parking_id == parking_id).order_by(HealthRecord.checked_at.desc()).limit(limit)).all()
        return [{
            "health_record_id": row.health_record_id,
            "parking_id": row.parking_id,
            "status": row.status,
            "response_time_ms": row.response_time_ms,
            "checked_at": as_utc(row.checked_at),
            "failure_reason": row.failure_reason,
        } for row in rows]

    @app.post("/api/v1/admin/facilities/{parking_id}/review/reject", response_model=BasicMessage, tags=["Administration"])
    def reject_facility_review(
        parking_id: str,
        request: Request,
        _admin: str = Depends(require_admin),
        db: Session = Depends(get_db),
    ):
        facility = db.get(Facility, parking_id)
        if facility is None or facility.registration_status != "PENDING_REVIEW":
            raise HTTPException(status_code=404, detail={"code": "REVIEW_NOT_FOUND", "message": "No pending duplicate review exists for this facility."})
        facility.duplicate_review_required = False
        facility.registration_status = "REJECTED"
        write_audit(db, event_type="FACILITY_DUPLICATE_REVIEW_REJECTED", actor_type="ADMIN", actor_id="admin", parking_id=parking_id, request_id=request.state.request_id, result="REJECTED", metadata={})
        db.commit()
        return {"message": "Facility registration rejected after duplicate review."}

    @app.put("/api/v1/admin/facilities/{parking_id}/projection", response_model=BasicMessage, tags=["Administration"])
    def project_facility(
        parking_id: str,
        body: FacilityProjection,
        request: Request,
        _admin: str = Depends(require_admin),
        db: Session = Depends(get_db),
    ):
        facility = db.get(Facility, parking_id)
        if facility is None:
            raise HTTPException(status_code=404, detail={"code": "FACILITY_NOT_FOUND", "message": "Facility not found."})
        changed: list[str] = []
        status_value = body.registration_status
        # A suspension placed directly in the Network stays until a Network reinstatement.
        direct = db.scalars(select(AuditEvent.event_type).where(
            AuditEvent.parking_id == parking_id,
            AuditEvent.event_type.in_(["FACILITY_SUSPENDED", "FACILITY_REINSTATEMENT_REQUESTED"]),
        ).order_by(AuditEvent.sequence_no.desc())).first()
        if direct == "FACILITY_SUSPENDED":
            status_value = "SUSPENDED"
        if facility.registration_status != status_value:
            facility.registration_status = status_value
            changed.append("registration_status")
        for field in ("name", "address", "latitude", "longitude", "timezone"):
            value = getattr(body, field)
            if value is not None and getattr(facility, field) != value:
                setattr(facility, field, value)
                changed.append(field)
        facility.normalized_name = normalized_name(facility.name)

        if body.vehicle_type_codes is not None:
            wanted = {row.code: row.vehicle_type_id for row in db.scalars(
                select(VehicleType).where(VehicleType.code.in_(body.vehicle_type_codes))).all()}
            if set(wanted) != set(body.vehicle_type_codes):
                raise HTTPException(status_code=422, detail={"code": "UNKNOWN_VEHICLE_TYPE", "message": "Unknown vehicle type."})
            if sorted(wanted) != get_facility_vehicle_codes(db, parking_id):
                db.execute(delete(FacilityVehicleType).where(FacilityVehicleType.parking_id == parking_id))
                db.add_all(FacilityVehicleType(parking_id=parking_id, vehicle_type_id=key) for key in wanted.values())
                changed.append("vehicle_type_codes")

        if body.features is not None:
            wanted_features = {item.code: item.operational_status for item in body.features}
            rows = db.scalars(select(Feature).where(Feature.code.in_(list(wanted_features)))).all()
            if {row.code for row in rows} != set(wanted_features):
                raise HTTPException(status_code=422, detail={"code": "UNKNOWN_FEATURE", "message": "Unknown feature."})
            current = {feature.code: relation.operational_status
                       for feature, relation in get_facility_feature_rows(db, parking_id)}
            if current != wanted_features:
                db.execute(delete(FacilityFeature).where(FacilityFeature.parking_id == parking_id))
                db.add_all(FacilityFeature(parking_id=parking_id, feature_id=row.feature_id, support_status="SUPPORTED",
                                           operational_status=wanted_features[row.code],
                                           operational_checked_at=public_now()) for row in rows)
                changed.append("feature_codes")

        if body.operating_hours is not None:
            def key(day, opens, closes, closed):
                return (day, str(opens), str(closes), bool(closed))

            existing = sorted(key(row.day_of_week, row.opens_at, row.closes_at, row.is_closed) for row in db.scalars(
                select(OperatingHour).where(OperatingHour.parking_id == parking_id)).all())
            proposed = sorted(key(row.day_of_week, row.opens_at, row.closes_at, row.is_closed)
                              for row in body.operating_hours)
            if existing != proposed:
                db.execute(delete(OperatingHour).where(OperatingHour.parking_id == parking_id))
                db.add_all(OperatingHour(parking_id=parking_id, day_of_week=row.day_of_week, opens_at=row.opens_at,
                                         closes_at=row.closes_at, is_closed=row.is_closed)
                           for row in body.operating_hours)
                changed.append("operating_hours")

        if changed:
            facility.updated_at = public_now()
            write_audit(db, event_type="FACILITY_PROJECTED", actor_type="ADMIN", actor_id="platform-gateway",
                        parking_id=parking_id, request_id=request.state.request_id, result=status_value,
                        metadata={"fields": sorted(changed)})
        db.commit()
        return {"message": "updated" if changed else "unchanged"}

    @app.post("/api/v1/admin/facilities/{parking_id}/suspensions", response_model=BasicMessage, tags=["Administration"])
    def suspend_facility(
        parking_id: str,
        request: Request,
        _admin: str = Depends(require_admin),
        db: Session = Depends(get_db),
    ):
        facility = db.get(Facility, parking_id)
        if facility is None:
            raise HTTPException(status_code=404, detail={"code": "FACILITY_NOT_FOUND", "message": "Facility not found."})
        facility.registration_status = "SUSPENDED"
        write_audit(db, event_type="FACILITY_SUSPENDED", actor_type="ADMIN", actor_id="admin", parking_id=parking_id, request_id=request.state.request_id, result="SUCCESS", metadata={})
        db.commit()
        return {"message": "Facility suspended and excluded from normal discovery."}

    @app.delete("/api/v1/admin/facilities/{parking_id}/suspension", response_model=BasicMessage, tags=["Administration"])
    def reinstate_facility(
        parking_id: str,
        request: Request,
        _admin: str = Depends(require_admin),
        db: Session = Depends(get_db),
    ):
        facility = db.get(Facility, parking_id)
        if facility is None or facility.registration_status != "SUSPENDED":
            raise HTTPException(status_code=404, detail={"code": "SUSPENDED_FACILITY_NOT_FOUND", "message": "Suspended facility not found."})
        facility.registration_status = "PENDING"
        facility.health_status = "UNKNOWN"
        facility.verified_at = None
        write_audit(db, event_type="FACILITY_REINSTATEMENT_REQUESTED", actor_type="ADMIN", actor_id="admin", parking_id=parking_id, request_id=request.state.request_id, result="PENDING_VERIFICATION", metadata={})
        db.commit()
        return {"message": "Facility reinstated to PENDING; operator must verify before discovery resumes."}

    @app.post("/api/v1/operator/facilities/{parking_id}/credential-rotations", status_code=201, tags=["Operator Facilities"])
    def rotate_facility_credential(
        parking_id: str,
        request: Request,
        operator: Operator = Depends(require_operator),
        db: Session = Depends(get_db),
    ):
        facility = db.get(Facility, parking_id)
        if facility is None or facility.operator_id != operator.operator_id:
            raise HTTPException(status_code=404, detail={"code": "FACILITY_NOT_FOUND", "message": "Facility not found."})
        credential_id = str(uuid4())
        raw_secret = new_opaque_token("fac_")
        db.add(FacilityCredential(
            credential_id=credential_id,
            parking_id=parking_id,
            credential_reference=f"facility-credential:{credential_id}",
            secret_encrypted=encrypt_secret(raw_secret),
            status="ACTIVE",
        ))
        write_audit(
            db,
            event_type="FACILITY_CREDENTIAL_ROTATION_STARTED",
            actor_type="OPERATOR",
            actor_id=operator.operator_id,
            parking_id=parking_id,
            request_id=request.state.request_id,
            result="SUCCESS",
            metadata={"credential_id": credential_id, "active_credentials_overlap": True},
        )
        db.commit()
        return {
            "parking_id": parking_id,
            "credential_id": credential_id,
            "credential_secret": raw_secret,
            "status": "ACTIVE",
            "notice": "Secret is shown once. Configure the PMS with this secret, verify signed requests, then finalize rotation.",
        }

    @app.post("/api/v1/operator/facilities/{parking_id}/credential-rotations/{credential_id}/finalize", response_model=BasicMessage, tags=["Operator Facilities"])
    def finalize_facility_credential_rotation(
        parking_id: str,
        credential_id: str,
        request: Request,
        operator: Operator = Depends(require_operator),
        db: Session = Depends(get_db),
    ):
        facility = db.get(Facility, parking_id)
        new_credential = db.get(FacilityCredential, credential_id)
        if facility is None or facility.operator_id != operator.operator_id or new_credential is None or new_credential.parking_id != parking_id or new_credential.status != "ACTIVE":
            raise HTTPException(status_code=404, detail={"code": "CREDENTIAL_NOT_FOUND", "message": "Active facility credential not found."})
        old_credentials = db.scalars(select(FacilityCredential).where(
            FacilityCredential.parking_id == parking_id,
            FacilityCredential.status == "ACTIVE",
            FacilityCredential.credential_id != credential_id,
        )).all()
        now = public_now()
        for row in old_credentials:
            row.status = "REVOKED"
            row.revoked_at = now
        write_audit(
            db,
            event_type="FACILITY_CREDENTIAL_ROTATION_FINALIZED",
            actor_type="OPERATOR",
            actor_id=operator.operator_id,
            parking_id=parking_id,
            request_id=request.state.request_id,
            result="SUCCESS",
            metadata={"credential_id": credential_id, "revoked_count": len(old_credentials)},
        )
        db.commit()
        return {"message": f"Credential rotation finalized; {len(old_credentials)} previous credential(s) revoked."}

    @app.put("/api/v1/admin/dev/mock-pms/{parking_id}", response_model=MockPMSConfigResponse, tags=["Development Tools"])
    def configure_mock_pms(
        parking_id: str,
        body: MockPMSConfig,
        request: Request,
        _admin: str = Depends(require_admin),
        db: Session = Depends(get_db),
    ):
        if request.app.state.settings.app_env == "production" or request.app.state.settings.pms_adapter_mode != "mock":
            raise HTTPException(status_code=404, detail="Not found")
        facility = db.get(Facility, parking_id)
        if facility is None:
            raise HTTPException(status_code=404, detail={"code": "FACILITY_NOT_FOUND", "message": "Facility not found."})
        adapter: MockPMSAdapter = request.app.state.pms_adapter
        adapter.configure(parking_id, body, get_facility_feature_codes(db, parking_id))
        write_audit(db, event_type="MOCK_PMS_CONFIGURED", actor_type="ADMIN", actor_id="admin", parking_id=parking_id, request_id=request.state.request_id, result="SUCCESS", metadata={"health_status": body.health_status, "malformed_response": body.malformed_response, "authentication_failure": body.authentication_failure})
        db.commit()
        return {"parking_id": parking_id, "configured": True}

    @app.post("/api/v1/discovery/search", response_model=DiscoverySearchResponse, tags=["Discovery"])
    async def discovery_search(
        body: DiscoverySearchRequest,
        request: Request,
        db: Session = Depends(get_db),
    ):
        app_settings = request.app.state.settings
        purge_expired_search_contexts(db)
        if body.radius.preferred_radius_km > app_settings.max_discovery_radius_km or (body.radius.max_radius_km or 0) > app_settings.max_discovery_radius_km:
            raise HTTPException(status_code=422, detail={"code": "RADIUS_LIMIT_EXCEEDED", "message": f"Discovery radius cannot exceed {app_settings.max_discovery_radius_km:g} km."})
        if body.page_size > app_settings.max_page_size:
            raise HTTPException(status_code=422, detail={"code": "PAGE_SIZE_LIMIT_EXCEEDED", "message": f"page_size cannot exceed {app_settings.max_page_size}."})
        vehicle_type = db.scalar(select(VehicleType).where(VehicleType.code == body.vehicle.type_code, VehicleType.is_active.is_(True)))
        if vehicle_type is None:
            raise HTTPException(status_code=422, detail={"code": "UNKNOWN_VEHICLE_TYPE", "message": "Requested vehicle type is unknown or inactive."})
        requested_features = set(body.required_features)
        if requested_features:
            known_features = set(db.scalars(select(Feature.code).where(Feature.code.in_(requested_features), Feature.is_active.is_(True))).all())
            if known_features != requested_features:
                raise HTTPException(status_code=422, detail={"code": "UNKNOWN_FEATURE", "message": "One or more required features are unknown or inactive."})

        eligible = db.scalars(
            select(Facility)
            .join(FacilityVehicleType, FacilityVehicleType.parking_id == Facility.parking_id)
            .where(
                FacilityVehicleType.vehicle_type_id == vehicle_type.vehicle_type_id,
                Facility.registration_status == "ACTIVE",
            )
            .distinct()
        ).all()
        preferred = body.radius.preferred_radius_km
        max_radius = body.radius.max_radius_km or preferred
        candidate_rows: list[dict[str, Any]] = []
        skipped_closed = 0
        for facility in eligible:
            static_features = set(get_facility_feature_codes(db, facility.parking_id))
            if not requested_features.issubset(static_features):
                continue
            distance = haversine_meters(body.origin.latitude, body.origin.longitude, facility.latitude, facility.longitude)
            distance_km = distance / 1000.0
            if distance_km > max_radius:
                continue
            if is_closed_during(db, facility.parking_id, body.parking_interval.starts_at, body.parking_interval.ends_at):
                skipped_closed += 1
                continue
            if not operating_hours_cover(db, facility.parking_id, facility.timezone, body.parking_interval.starts_at, body.parking_interval.ends_at):
                skipped_closed += 1
                continue
            candidate_rows.append({"facility": facility, "distance_meters": distance, "distance_km": distance_km})
        candidate_rows.sort(key=lambda item: (item["distance_meters"], item["facility"].parking_id))
        warnings: list[str] = []
        if len(candidate_rows) > app_settings.max_candidates_per_search:
            candidate_rows = candidate_rows[: app_settings.max_candidates_per_search]
            warnings.append("CANDIDATE_LIMIT_REACHED")
        if skipped_closed:
            warnings.append("SOME_FACILITIES_CLOSED_FOR_REQUESTED_INTERVAL")

        adapter: PMSAdapter = request.app.state.pms_adapter
        for candidate in candidate_rows:
            configure_pms_adapter_for_facility(adapter, candidate["facility"], db)
        semaphore = asyncio.Semaphore(app_settings.max_pms_concurrency)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + app_settings.discovery_deadline_seconds
        outcomes: dict[str, QueryOutcome] = {}
        response_results: dict[str, dict[str, Any]] = {}
        effective_radius = preferred
        tiers: list[float] = [preferred]
        if body.radius.mode.value == "FLEXIBLE" and max_radius > preferred:
            radius = preferred
            while radius < max_radius:
                radius = min(max_radius, radius + 1.0)
                if radius > tiers[-1] + 1e-9:
                    tiers.append(radius)
        previous_tier = 0.0
        timed_out = False
        for tier in tiers:
            if previous_tier <= 1e-9:
                batch = [row for row in candidate_rows if row["distance_km"] <= tier + 1e-9 and row["facility"].parking_id not in outcomes]
            else:
                batch = [row for row in candidate_rows if previous_tier - 1e-9 < row["distance_km"] <= tier + 1e-9 and row["facility"].parking_id not in outcomes]
            if batch:
                tasks = {
                    asyncio.create_task(query_one_pms(
                        adapter,
                        row["facility"],
                        body.parking_interval.starts_at,
                        body.parking_interval.ends_at,
                        app_settings.pms_request_timeout_seconds,
                        semaphore,
                        body.vehicle.type_code,
                        tuple(body.required_features),
                    )): row
                    for row in batch
                }
                remaining = max(0.0, deadline - loop.time())
                if remaining <= 0:
                    done, pending = set(), set(tasks)
                else:
                    done, pending = await asyncio.wait(tasks.keys(), timeout=remaining)
                for task in done:
                    row = tasks[task]
                    try:
                        outcome = task.result()
                    except Exception:
                        outcome = QueryOutcome(parking_id=row["facility"].parking_id, kind="MALFORMED", failure_reason="PMS_ADAPTER_ERROR")
                    outcomes[outcome.parking_id] = outcome
                    facility = row["facility"]
                    persist_outcome(db, request, facility, outcome)
                    result = outcome_to_result(
                        db,
                        facility,
                        outcome,
                        row["distance_meters"],
                        row["distance_km"] > preferred,
                        body.required_features,
                    )
                    if result is not None:
                        response_results[facility.parking_id] = result
                if pending:
                    timed_out = True
                    for task in pending:
                        row = tasks[task]
                        task.cancel()
                        outcome = QueryOutcome(
                            parking_id=row["facility"].parking_id,
                            kind="UNREACHABLE",
                            failure_reason="GLOBAL_DISCOVERY_DEADLINE",
                        )
                        outcomes[outcome.parking_id] = outcome
                        facility = row["facility"]
                        persist_outcome(db, request, facility, outcome)
                        result = outcome_to_result(
                            db,
                            facility,
                            outcome,
                            row["distance_meters"],
                            row["distance_km"] > preferred,
                            body.required_features,
                        )
                        if result is not None:
                            response_results[facility.parking_id] = result
                    if pending:
                        await asyncio.gather(*pending, return_exceptions=True)
                    if timed_out:
                        warnings.append("GLOBAL_DISCOVERY_DEADLINE_REACHED_PARTIAL_RESULTS_RETURNED")
                previous_tier = tier
            effective_radius = tier
            available_count = sum(1 for result in response_results.values() if result["availability"]["status"] == "AVAILABLE" and result["availability"]["freshness"] != "UNKNOWN" and result["health_status"] == "HEALTHY")
            if body.radius.mode.value == "STRICT" or available_count >= body.minimum_results or tier >= max_radius or timed_out:
                break

        if any(o.kind!='OK' for o in outcomes.values()):
            warnings.append('PMS_VERIFICATION_INCOMPLETE')
        ordered_results = sorted(
            response_results.values(),
            key=lambda item: (item["outside_preferred_radius"], item["distance_meters"], item["parking_id"]),
        )
        search_id = str(uuid4())
        params = body.model_dump(mode="json")
        context, expires_at = create_search_context(
            db,
            search_id=search_id,
            parameters=params,
            preferred_radius_km=preferred,
            effective_radius_km=effective_radius,
            radius_mode=body.radius.mode.value,
            page_size=body.page_size,
            result_items=[{
                "parking_id": item["parking_id"],
                "distance_meters": item["distance_meters"],
                "outside_preferred_radius": item["outside_preferred_radius"],
            } for item in ordered_results],
            ttl_seconds=app_settings.search_context_ttl_seconds,
        )
        db.commit()
        page = ordered_results[: body.page_size]
        next_cursor = create_cursor(search_id, body.page_size, expires_at, app_settings.cursor_signing_key) if len(ordered_results) > body.page_size else None
        return {
            "request_id": request.state.request_id,
            "search_id": search_id,
            "created_at": as_utc(context.created_at),
            "expires_at": as_utc(expires_at),
            "radius_mode": body.radius.mode,
            "preferred_radius_km": preferred,
            "effective_radius_km": effective_radius,
            "expanded": effective_radius > preferred,
            "results": page,
            "next_cursor": next_cursor,
            "warnings": warnings,
        }

    @app.get("/api/v1/discovery/searches/{search_id}", response_model=DiscoverySearchResponse, tags=["Discovery"])
    async def discovery_search_page(
        search_id: str,
        request: Request,
        cursor: str = Query(..., min_length=10, max_length=2048),
        db: Session = Depends(get_db),
    ):
        context = db.get(SearchContext, search_id)
        if context is None:
            raise HTTPException(status_code=404, detail={"code": "SEARCH_NOT_FOUND", "message": "Search context not found."})
        if as_utc(context.expires_at) < public_now():
            raise HTTPException(status_code=410, detail={"code": "SEARCH_EXPIRED", "message": "Search context has expired; submit a new search."})
        try:
            offset, _exp = parse_cursor(cursor, search_id, request.app.state.settings.cursor_signing_key)
        except InvalidCursorError as exc:
            raise HTTPException(status_code=400, detail={"code": "INVALID_CURSOR", "message": str(exc)}) from exc
        items = db.scalars(
            select(SearchContextItem)
            .where(SearchContextItem.search_id == search_id, SearchContextItem.sort_order >= offset)
            .order_by(SearchContextItem.sort_order)
            .limit(context.page_size)
        ).all()
        params = DiscoverySearchRequest.model_validate(context.parameters)
        if not items:
            raise HTTPException(status_code=400, detail={"code": "CURSOR_OUT_OF_RANGE", "message": "No results remain for this cursor."})
        adapter: PMSAdapter = request.app.state.pms_adapter
        semaphore = asyncio.Semaphore(request.app.state.settings.max_pms_concurrency)
        facilities_by_id: dict[str, Facility] = {}
        tasks = {}
        for item in items:
            facility = db.get(Facility, item.parking_id)
            if facility is None or facility.registration_status != "ACTIVE":
                continue
            facilities_by_id[facility.parking_id] = facility
            configure_pms_adapter_for_facility(adapter, facility, db)
            tasks[asyncio.create_task(query_one_pms(
                adapter,
                facility,
                params.parking_interval.starts_at,
                params.parking_interval.ends_at,
                request.app.state.settings.pms_request_timeout_seconds,
                semaphore,
                params.vehicle.type_code,
                tuple(params.required_features),
            ))] = item
        done, pending = await asyncio.wait(tasks.keys(), timeout=request.app.state.settings.discovery_deadline_seconds)
        warnings: list[str] = []
        item_by_id = {item.parking_id: item for item in items}
        result_map: dict[str, dict[str, Any]] = {}
        for task in done:
            item = tasks[task]
            try:
                outcome = task.result()
            except Exception:
                outcome = QueryOutcome(parking_id=item.parking_id, kind="MALFORMED", failure_reason="PMS_ADAPTER_ERROR")
            facility = facilities_by_id[item.parking_id]
            persist_outcome(db, request, facility, outcome)
            result = outcome_to_result(db, facility, outcome, item.distance_meters, item.outside_preferred_radius, params.required_features)
            if result is not None:
                result_map[facility.parking_id] = result
        if pending:
            warnings.append("GLOBAL_DISCOVERY_DEADLINE_REACHED_PARTIAL_RESULTS_RETURNED")
            for task in pending:
                item = tasks[task]
                task.cancel()
                facility = facilities_by_id[item.parking_id]
                outcome = QueryOutcome(parking_id=item.parking_id, kind="UNREACHABLE", failure_reason="GLOBAL_DISCOVERY_DEADLINE")
                persist_outcome(db, request, facility, outcome)
                result = outcome_to_result(db, facility, outcome, item.distance_meters, item.outside_preferred_radius, params.required_features)
                if result is not None:
                    result_map[facility.parking_id] = result
            await asyncio.gather(*pending, return_exceptions=True)
        db.commit()
        ordered_results = [result_map[item.parking_id] for item in items if item.parking_id in result_map]
        next_offset = offset + context.page_size
        has_more = db.scalar(select(SearchContextItem.item_id).where(SearchContextItem.search_id == search_id, SearchContextItem.sort_order >= next_offset).limit(1)) is not None
        next_cursor = create_cursor(search_id, next_offset, context.expires_at, request.app.state.settings.cursor_signing_key) if has_more else None
        return {
            "request_id": request.state.request_id,
            "search_id": search_id,
            "created_at": as_utc(context.created_at),
            "expires_at": as_utc(context.expires_at),
            "radius_mode": context.radius_mode,
            "preferred_radius_km": context.preferred_radius_km,
            "effective_radius_km": context.effective_radius_km,
            "expanded": context.effective_radius_km > context.preferred_radius_km,
            "results": ordered_results,
            "next_cursor": next_cursor,
            "warnings": warnings,
        }

    return app


app = create_app()
