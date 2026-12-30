from __future__ import annotations
import os

import asyncio
import hashlib
import hmac
import logging
import secrets
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

from fastapi import Body, Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session, joinedload

from . import adapters
from .config import settings
from .database import SessionLocal, get_db, init_db
from .models import AssignmentHistory, AuditLog, Facility, GateCommand, GateDevice, NetworkRequestNonce, Notification, OperationalAlert, ParkingSession, ParkingSlot, Payment, PaymentLink, PaymentWebhookEvent, Reservation, Vehicle
from .schemas import (
    AccessScanRequest, DevTokenRequest, FacilityUpdate, GateDeviceCreate, GateDeviceUpdate, ReservationHoldRequest,
    SlotCreate, SlotUpdate, StaffAccessFallbackRequest,
    StaffAlertResolveRequest, StaffManualAssignmentRequest, StaffManualBookingRequest, VehicleCreate,
)
from .security import (Principal, create_token, current_principal, optional_principal, require_roles, verify_network_request_signature, network_credential_valid)
from .services.parking_service import (
    ParkingError, access_entry, access_exit, audit, complete_booking_payment,
    create_hold, create_slot, create_slots, list_available_slots, facility_layout, manual_booking, reconcile_booking_payment, refresh_reservation_qr_credential,
    process_time_events, register_vehicle, retry_failed_gate_command,
    seed_facility, staff_access_fallback, staff_assign_pending_reservation,
    update_slot, _serialize_facility, _serialize_reservation, _serialize_slot,
)

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("parking-management")


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    with SessionLocal() as db:
        seed_facility(db)
    worker_task = None
    if settings.app_env not in {"test", "testing"} and settings.enable_background_worker:
        # Reconcile durable deadlines before starting to accept requests after a restart.
        await asyncio.to_thread(_run_maintenance_pass)
        worker_task = asyncio.create_task(_maintenance_worker())
    try:
        yield
    finally:
        if worker_task:
            worker_task.cancel()
            try:
                await worker_task
            except asyncio.CancelledError:
                pass


def _run_maintenance_pass() -> None:
    with SessionLocal() as db:
        summary = process_time_events(db)
    if any(summary.values()):
        log.info("Parking maintenance pass: %s", summary)


async def _maintenance_worker():
    while True:
        await asyncio.sleep(settings.worker_interval_seconds)
        try:
            # Synchronous SQLAlchemy and database lock waits cannot block the ASGI loop.
            await asyncio.to_thread(_run_maintenance_pass)
        except Exception:
            log.exception("Parking maintenance worker failed; it will retry on the next tick")


async def require_network_auth(request: Request, db: Session):
    key_id = request.headers.get("X-PMS-Key-ID", "")
    timestamp = request.headers.get("X-PMS-Timestamp", "")
    nonce = request.headers.get("X-PMS-Nonce", "") or request.headers.get("X-Request-ID", "")
    signature = request.headers.get("X-PMS-Signature", "")
    facility_ref = request.headers.get("X-PMS-Facility-Ref", "")
    body = await request.body()
    if not key_id or not timestamp or not nonce or not signature:
        raise HTTPException(status_code=401, detail="Network machine authentication required")
    if not verify_network_request_signature(
        key_id=key_id, signature=signature, timestamp=timestamp, request_id=nonce,
        method=request.method, path=request.url.path, body=body
    ):
        raise HTTPException(status_code=401, detail="Invalid or expired network machine authentication")
    if settings.network_facility_ref and facility_ref and facility_ref != settings.network_facility_ref:
        raise HTTPException(status_code=403, detail="Facility reference mismatch")
    if settings.network_facility_ref and not facility_ref:
        raise HTTPException(status_code=403, detail="Facility reference required")
    cutoff = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(seconds=settings.network_request_ttl_seconds)
    db.query(NetworkRequestNonce).filter(NetworkRequestNonce.received_at < cutoff).delete(synchronize_session=False)
    existing = db.get(NetworkRequestNonce, nonce)
    if existing is not None:
        raise HTTPException(status_code=409, detail="Network request replay detected")
    db.add(NetworkRequestNonce(request_id=nonce, credential_id=key_id))
    try:
        db.commit()
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="Network request replay detected") from exc
    return {"credential_id": key_id, "request_id": nonce}


app = FastAPI(title=settings.app_name, version="1.0.0", description=(
    "Standalone per-facility Parking Management Service. Availability, reservations, QR/plate access "
    "decisions and barrier commands are backend-owned; the service does not include a frontend, discovery "
    "network or LLM supervisor."), lifespan=lifespan)


@app.exception_handler(ParkingError)
async def parking_error_handler(_request, exc: ParkingError):
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})


@app.get("/health", tags=["system"])
def health():
    return {"status": "ok", "service": "parking-management", "environment": settings.app_env,
            "hardware_mode": "simulated" if isinstance(adapters.barrier_controller, adapters.MockBarrierController) else "integrated",
            "payment_mode": "mock" if isinstance(adapters.payment_provider, adapters.MockPaymentProvider) else "integrated"}


@app.get("/network/v1/verify", tags=["network-transport"])
async def network_verify(request: Request, db: Session = Depends(get_db)):
    auth = await require_network_auth(request, db)
    facility = seed_facility(db)
    return {"verified": True, "facility_id": facility.id, "request_id": auth["request_id"]}


@app.get("/network/v1/health", tags=["network-transport"])
async def network_health(request: Request, db: Session = Depends(get_db)):
    auth = await require_network_auth(request, db)
    facility = seed_facility(db)
    status_value = "HEALTHY" if facility.status == "OPEN" else "DEGRADED"
    return {"status": status_value, "checked_at": datetime.now(timezone.utc).isoformat(), "request_id": auth["request_id"]}


@app.get("/network/v1/capabilities", tags=["network-transport"])
async def network_capabilities(request: Request, db: Session = Depends(get_db)):
    auth = await require_network_auth(request, db)
    seed_facility(db)
    slots = db.query(ParkingSlot).filter(ParkingSlot.operational_status == "ACTIVE").all()
    feature_codes = sorted({str(feature).upper() for slot in slots for feature in (slot.features or [])})
    capabilities = {code: "AVAILABLE" for code in feature_codes}
    # Network exposes customer-facing EV_CHARGING, PMS slots use EV.
    if 'EV' in capabilities:capabilities['EV_CHARGING']='AVAILABLE'
    return {"capabilities": capabilities, "request_id": auth["request_id"]}


@app.post("/network/v1/availability", tags=["network-transport"])
async def network_availability(request: Request, db: Session = Depends(get_db)):
    auth = await require_network_auth(request, db)
    try:
        payload = await request.json()
        starts_at = datetime.fromisoformat(str(payload["start_at"]).replace("Z", "+00:00"))
        ends_at = datetime.fromisoformat(str(payload["end_at"]).replace("Z", "+00:00"))
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail="Invalid availability interval") from exc
    if starts_at.tzinfo is None or ends_at.tzinfo is None or ends_at <= starts_at:
        raise HTTPException(status_code=422, detail="Availability interval must be timezone-aware and end after start")
    facility = seed_facility(db)
    vehicle_type = payload.get("vehicle_type")
    features = payload.get("features", [])
    types = ("CAR", "MOTORCYCLE", "SUV", "VAN", "TRUCK")
    feature_map = {"COVERED": "COVERED", "ACCESSIBLE": "ACCESSIBLE", "EV_CHARGING": "EV"}
    if vehicle_type is not None and vehicle_type not in types:
        raise HTTPException(422, "Unsupported vehicle type")
    if not isinstance(features, list) or len(features) > 8 or any(
        not isinstance(feature, str) or feature not in feature_map for feature in features
    ):
        raise HTTPException(422, "Unsupported availability features")
    from .services.parking_service import list_available_slots
    matched = {}
    if facility.status == "OPEN":
        for kind in (vehicle_type,) if vehicle_type else types:
            for slot in list_available_slots(db, starts_at, ends_at, kind, [feature_map[f] for f in features]):
                matched[slot["slot_code"]] = slot["estimated_amount"]
    count = len(matched)
    chargeable_hours = max(1, int((ends_at - starts_at).total_seconds() + 3599) // 3600)
    estimated = min(matched.values()) if vehicle_type and matched else facility.base_price_per_hour * chargeable_hours
    checked_at = datetime.now(timezone.utc)
    return {
        "status": "AVAILABLE" if count > 0 else "FULL",
        "available_slot_count": count,
        "checked_at": checked_at.isoformat(),
        "estimated_total_minor": int(round(estimated * 100)),
        "currency": "INR",
        "basis": "REQUESTED_INTERVAL",
        "request_id": auth["request_id"],
    }


@app.post("/dev/token", tags=["development"], include_in_schema=True)
def dev_token(body: DevTokenRequest, x_parkflow_bridge_token: str = Header(default="")):
    if not settings.enable_dev_auth or settings.app_env not in {"dev", "development", "local", "test", "testing"}:
        raise HTTPException(status_code=404, detail="Not found")
    # The gateway authenticates even its local-only development identity assertion.
    # This is NOT production identity federation and stays disabled outside local/test.
    bridge_secret=os.getenv('PMS_IDENTITY_BRIDGE_TOKEN','')
    if len(bridge_secret)<32 or not secrets.compare_digest(x_parkflow_bridge_token,bridge_secret):
        raise HTTPException(status_code=401, detail="Authenticated development identity bridge required")
    if body.role not in {'CUSTOMER','STAFF'}:
        raise HTTPException(status_code=403, detail='Privileged development roles are not issued through the gateway bridge')
    return {"access_token": create_token(body.subject, body.role), "token_type": "bearer",
            "expires_in_seconds": settings.jwt_ttl_minutes * 60,
            "warning": "Development-only identity token endpoint. Disable ENABLE_DEV_AUTH outside local/test deployments."}


@app.get("/facility", tags=["facility"])
def get_facility(db: Session = Depends(get_db)):
    return _serialize_facility(seed_facility(db))


@app.patch("/facility", tags=["facility"])
def patch_facility(body: FacilityUpdate,
                   principal: Principal = Depends(require_roles("STAFF", "ADMIN")),
                   db: Session = Depends(get_db)):
    facility = seed_facility(db)
    changes = body.model_dump(exclude_unset=True, exclude_none=True)
    if "timezone" in changes:
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
        try:
            ZoneInfo(changes["timezone"])
        except ZoneInfoNotFoundError as exc:
            raise HTTPException(422, "Unknown IANA timezone") from exc
    old = {key: getattr(facility, key) for key in changes}
    for key, value in changes.items():
        setattr(facility, key, value)
    audit(db, "STAFF", principal.subject, "FACILITY_CONFIGURATION_UPDATED", "facility", facility.id,
          {"old": old, "new": changes})
    db.commit()
    db.refresh(facility)
    return _serialize_facility(facility)


@app.post("/slots", status_code=201, tags=["slots"])
def post_slot(body: SlotCreate,
              principal: Principal = Depends(require_roles("STAFF", "ADMIN")),
              db: Session = Depends(get_db)):
    return create_slot(db, body.model_dump(), principal.subject)


@app.post("/slots/bulk", status_code=201, tags=["slots"])
def post_slot_batch(
    body: list[SlotCreate] = Body(min_length=1, max_length=100),
    principal: Principal = Depends(require_roles("STAFF", "ADMIN")),
    db: Session = Depends(get_db),
):
    from .models import FacilityStructure

    areas = {(row.floor_code, row.code) for row in db.query(FacilityStructure).filter_by(kind="zone")}
    for slot in body:
        if (slot.floor, slot.zone) not in areas:
            raise HTTPException(422, "Create the selected floor and zone before adding bays")
    return {"slots": create_slots(db, [slot.model_dump() for slot in body], principal.subject)}


@app.get("/slots", tags=["slots"])
def get_slots(page: int = Query(1, ge=1), page_size: int = Query(500, ge=1, le=1000),
              db: Session = Depends(get_db),
              principal: Principal = Depends(require_roles("CUSTOMER", "STAFF", "ADMIN"))):
    # Slots expose stable operational state, not a global FREE/BOOKED bit. Query
    # /availability for a specific interval. Pagination is additive; the default
    # page still covers the existing demo inventory without changing old callers.
    query = db.query(ParkingSlot).order_by(ParkingSlot.floor, ParkingSlot.zone, ParkingSlot.slot_code)
    total = query.order_by(None).count()
    rows = query.offset((page - 1) * page_size).limit(page_size).all()
    return {"slots": [_serialize_slot(slot) for slot in rows],
            "pagination": {"page": page, "page_size": page_size, "total_items": total,
                           "total_pages": (total + page_size - 1) // page_size,
                           "has_previous": page > 1, "has_next": page * page_size < total},
            "note": "Availability is time-dependent; use GET /availability with start_at and end_at."}


@app.patch("/slots/{slot_code}", tags=["slots"])
def patch_slot(slot_code: str, body: SlotUpdate,
               principal: Principal = Depends(require_roles("STAFF", "ADMIN")),
               db: Session = Depends(get_db)):
    return update_slot(db, slot_code, body.model_dump(exclude_unset=True, exclude_none=True), principal.subject)


@app.get("/availability", tags=["availability"])
def availability(start_at: datetime, end_at: datetime,
                 vehicle_type: str = Query(default="CAR"),
                 features: str = Query(default="", description="Comma-separated feature requirements: COVERED,EV,ACCESSIBLE"),
                 db: Session = Depends(get_db), principal: Principal = Depends(require_roles("CUSTOMER", "STAFF", "ADMIN"))):
    feature_list = [x.strip().upper() for x in features.split(",") if x.strip()]
    invalid = set(feature_list) - {"COVERED", "EV", "ACCESSIBLE"}
    if invalid:
        raise HTTPException(422, f"Unsupported features: {sorted(invalid)}")
    return {"slots": list_available_slots(db, start_at, end_at, vehicle_type, feature_list),
            "checked_interval": {"start_at": start_at.isoformat(), "end_at": end_at.isoformat()},
            "buffer_policy_minutes": _serialize_facility(seed_facility(db))["buffer_policy_minutes"]}


@app.get("/layout", tags=["availability"])
def layout(start_at: datetime, end_at: datetime, vehicle_type: str = "CAR", features: str = "",
           db: Session = Depends(get_db), principal: Principal = Depends(require_roles("CUSTOMER", "STAFF", "ADMIN"))):
    required = [x.strip().upper() for x in features.split(",") if x.strip()]
    if set(required) - {"COVERED", "EV", "ACCESSIBLE"}:
        raise HTTPException(422, "Unsupported features")
    return facility_layout(db, start_at, end_at, vehicle_type, required)


@app.post("/vehicles", status_code=201, tags=["vehicles"])
def post_vehicle(body: VehicleCreate, principal: Principal = Depends(require_roles("CUSTOMER", "STAFF", "ADMIN")),
                 db: Session = Depends(get_db)):
    return register_vehicle(db, principal.subject, body.plate_number, body.vehicle_type)


@app.get("/vehicles", tags=["vehicles"])
def get_vehicles(principal: Principal = Depends(require_roles("CUSTOMER", "STAFF", "ADMIN")),
                 db: Session = Depends(get_db)):
    vehicles = db.query(Vehicle).filter(Vehicle.user_ref == principal.subject, Vehicle.active.is_(True)).all()
    return {"vehicles": [{"vehicle_id": v.id, "plate_number": v.plate_number,
                           "vehicle_type": v.vehicle_type, "active": v.active} for v in vehicles]}


@app.post("/reservations/hold", status_code=201, tags=["reservations"])
def create_reservation_hold(body: ReservationHoldRequest,
                            principal: Principal = Depends(require_roles("CUSTOMER", "STAFF", "ADMIN")),
                            db: Session = Depends(get_db)):
    return create_hold(db, principal.subject, body.vehicle_id, body.slot_code, body.start_at, body.end_at, quoted_paisa=body.quoted_paisa, required_features=body.required_features,
                       actor_type="CUSTOMER" if principal.role == "CUSTOMER" else "STAFF",
                       actor_ref=principal.subject)


@app.post("/reservations/{reservation_id}/payment", tags=["reservations", "payments"])
def pay_reservation(reservation_id: str,
                    principal: Principal = Depends(require_roles("CUSTOMER", "STAFF", "ADMIN")),
                    db: Session = Depends(get_db)):
    return complete_booking_payment(db, reservation_id, principal.subject,
                                    actor_type="CUSTOMER" if principal.role == "CUSTOMER" else "STAFF",
                       actor_ref=principal.subject)


@app.get("/reservations/{reservation_id}/payment-status", tags=["reservations", "payments"])
def reservation_payment_status(reservation_id: str,
        principal: Principal = Depends(require_roles("CUSTOMER", "STAFF", "ADMIN")),
        db: Session = Depends(get_db)):
    try:
        return reconcile_booking_payment(db, reservation_id, principal.subject,
            actor_type="CUSTOMER" if principal.role == "CUSTOMER" else "STAFF",
            actor_ref=principal.subject)
    except ParkingError:
        db.rollback()
        raise


@app.post("/payments/razorpay/webhook", tags=["payments"])
async def razorpay_webhook(request: Request, db: Session = Depends(get_db)):
    """Authenticate and deduplicate provider events; reconciliation always fetches provider truth."""
    provider = adapters.payment_provider
    if not hasattr(provider, "verify_webhook_signature"):
        raise HTTPException(404, "Razorpay webhook is disabled")
    raw = await request.body()
    signature = request.headers.get("X-Razorpay-Signature", "")
    event_id = request.headers.get("x-razorpay-event-id", "")
    if not provider.verify_webhook_signature(raw, signature):
        raise HTTPException(401, "Invalid payment webhook signature")
    if not event_id or len(event_id) > 160:
        raise HTTPException(400, "Missing or invalid provider event id")
    try:
        payload = await request.json()
    except ValueError as exc:
        raise HTTPException(400, "Invalid webhook payload") from exc
    event_type = str(payload.get("event", "unknown"))[:100]
    entity = (((payload.get("payload") or {}).get("payment_link") or {}).get("entity") or {})
    link_id = entity.get("id") if isinstance(entity, dict) else None
    row = PaymentWebhookEvent(provider_event_id=event_id, event_type=event_type,
        payment_link_id=str(link_id) if link_id else None,
        payload_sha256=hashlib.sha256(raw).hexdigest())
    db.add(row)
    try:
        db.commit()
    except Exception:
        db.rollback()
        # Duplicate provider delivery is an expected idempotent replay.
        if db.get(PaymentWebhookEvent, event_id):
            return {"received": True, "duplicate": True}
        raise HTTPException(503, "Webhook event could not be recorded")
    return {"received": True, "reconciliation": "server-side-fetch-required"}


@app.post("/reservations/{reservation_id}/access-credential/refresh", tags=["reservations", "access"])
def refresh_access_credential(reservation_id: str,
        principal: Principal = Depends(require_roles("CUSTOMER", "STAFF", "ADMIN")),
        db: Session = Depends(get_db)):
    try:
        return refresh_reservation_qr_credential(db, reservation_id, principal.subject,
            actor_type="CUSTOMER" if principal.role == "CUSTOMER" else "STAFF", actor_ref=principal.subject)
    except ParkingError:
        db.rollback()
        raise


@app.get("/reservations", tags=["reservations"])
def list_reservations(page: int = Query(1, ge=1), page_size: int = Query(200, ge=1, le=500),
                      principal: Principal = Depends(require_roles("CUSTOMER", "STAFF", "ADMIN")),
                      db: Session = Depends(get_db)):
    query = db.query(Reservation).options(joinedload(Reservation.vehicle), joinedload(Reservation.slot))
    if principal.role == "CUSTOMER":
        query = query.filter(Reservation.user_ref == principal.subject)
    total = query.order_by(None).count()
    rows = query.order_by(Reservation.created_at.desc(), Reservation.id.desc()).offset((page - 1) * page_size).limit(page_size).all()
    return {"reservations": [_serialize_reservation(db, r) for r in rows],
            "pagination": {"page": page, "page_size": page_size, "total_items": total,
                           "total_pages": (total + page_size - 1) // page_size,
                           "has_previous": page > 1, "has_next": page * page_size < total}}


@app.get("/reservations/{reservation_id}", tags=["reservations"])
def get_reservation(reservation_id: str, principal: Principal = Depends(require_roles("CUSTOMER", "STAFF", "ADMIN")), db: Session = Depends(get_db)):
    reservation = db.query(Reservation).options(joinedload(Reservation.vehicle), joinedload(Reservation.slot)).filter(
        Reservation.id == reservation_id).first()
    if not reservation:
        raise HTTPException(404, "Reservation not found")
    if principal.role == "CUSTOMER" and reservation.user_ref != principal.subject:
        raise HTTPException(403, "Cannot view another user's reservation")
    return _serialize_reservation(db, reservation)


@app.get("/reservations/{reservation_id}/exit-quote", tags=["reservations", "payments"])
def exit_quote(reservation_id: str, principal: Principal = Depends(require_roles("CUSTOMER", "STAFF", "ADMIN")),
               db: Session = Depends(get_db)):
    """Read-only fee estimate from PMS authoritative session and stored rate snapshot.

    Payment and barrier authorization are evaluated again at the actual exit.
    """
    from .services.parking_service import utc_now, _chargeable_hours
    reservation = db.get(Reservation, reservation_id)
    if reservation is None:
        raise HTTPException(404, "Reservation not found")
    if principal.role == "CUSTOMER" and reservation.user_ref != principal.subject:
        raise HTTPException(403, "Cannot access another user's exit quotation")
    session = db.query(ParkingSession).filter(ParkingSession.reservation_id == reservation_id).first()
    if session is None or not session.entry_at:
        raise HTTPException(409, "An active parking session is required for an exit quote")
    if session.status not in {"ACTIVE", "OVERSTAY"}:
        raise HTTPException(409, "The parking session is not exit-eligible")
    now = utc_now()
    hourly_rate = float(reservation.price_per_hour_snapshot if reservation.price_per_hour_snapshot is not None else reservation.slot.price_per_hour)
    charge=round(hourly_rate*_chargeable_hours(session.entry_at,now),2)
    outstanding=round(max(0.0,charge-float(reservation.amount_paid)),2)
    return {"reservation_id":reservation_id,"session_id":session.id,"session_status":session.status,
            "currency":"INR","current_duration_seconds":max(0,int((now-session.entry_at).total_seconds())),
            "estimated_total":charge,"already_paid":round(float(reservation.amount_paid),2),
            "estimated_outstanding":outstanding,"as_of_utc":now.isoformat()+"Z",
            "disclaimer":"Advisory quote only. PMS rechecks final price/payment before exit gate command."}


@app.get("/reservations/{reservation_id}/assignments", tags=["reservations"])
def assignment_history(reservation_id: str, principal: Principal = Depends(require_roles("CUSTOMER", "STAFF", "ADMIN")), db: Session = Depends(get_db)):
    reservation = db.get(Reservation, reservation_id)
    if not reservation:
        raise HTTPException(404, "Reservation not found")
    if principal.role == "CUSTOMER" and reservation.user_ref != principal.subject:
        raise HTTPException(403, "Cannot view another user's reservation")
    items = db.query(AssignmentHistory).filter(AssignmentHistory.reservation_id == reservation_id).order_by(
        AssignmentHistory.created_at.asc()).all()
    slots = {s.id: s.slot_code for s in db.query(ParkingSlot).all()}
    return {"assignments": [{"from_slot": slots.get(i.from_slot_id, str(i.from_slot_id)),
                             "to_slot": slots.get(i.to_slot_id, str(i.to_slot_id)),
                             "reason": i.reason, "actor_ref": i.actor_ref,
                             "created_at": i.created_at.isoformat() + "Z"} for i in items]}


def _verify_gate_device(db: Session, gate_id: str, direction: str,
                        x_device_token: str | None, principal: Principal | None) -> str:
    gate = db.query(GateDevice).filter(GateDevice.gate_id == gate_id).first()
    if gate is not None:
        if not gate.active:
            raise HTTPException(403, "Gate device is disabled")
        if gate.direction not in {direction, "BOTH"}:
            raise HTTPException(403, f"Gate device is not authorized for {direction.lower()}")
        token_valid = bool(x_device_token and hmac.compare_digest(
            hashlib.sha256(x_device_token.encode("utf-8")).hexdigest(), gate.credential_hash))
        jwt_valid = bool(principal and principal.role == "DEVICE" and principal.subject == gate.gate_id)
        if not (token_valid or jwt_valid):
            raise HTTPException(401, "Invalid credential for this gate device")
        return f"gate:{gate.gate_id}"
    # Backwards-compatible single shared token is allowed only in local/demo mode.
    # Once a gate is registered, its own credential and direction always win.
    if settings.app_env in {"dev", "development", "local", "test", "testing"} and x_device_token and hmac.compare_digest(
        x_device_token, settings.device_api_token):
        return f"gate:{gate_id}:development-shared-credential"
    raise HTTPException(401, "Gate is not registered or its per-gate credential is missing")


@app.post("/access/entry", tags=["physical access"])
def gate_entry(body: AccessScanRequest,
               x_device_token: str | None = Header(default=None, alias="X-Device-Token"),
               principal: Principal | None = Depends(optional_principal),
               db: Session = Depends(get_db)):
    actor_ref = _verify_gate_device(db, body.gate_id, "ENTRY", x_device_token, principal)
    try:
        observed = adapters.normalize_verified_plate(body.observed_plate)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return access_entry(db, body.qr_token, observed, body.gate_id,
                        actor_type="DEVICE", actor_ref=actor_ref)


@app.post("/access/exit", tags=["physical access"])
def gate_exit(body: AccessScanRequest,
              x_device_token: str | None = Header(default=None, alias="X-Device-Token"),
              principal: Principal | None = Depends(optional_principal),
              db: Session = Depends(get_db)):
    actor_ref = _verify_gate_device(db, body.gate_id, "EXIT", x_device_token, principal)
    try:
        observed = adapters.normalize_verified_plate(body.observed_plate)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return access_exit(db, body.qr_token, observed, body.gate_id,
                       actor_type="DEVICE", actor_ref=actor_ref)


@app.post("/staff/gates", status_code=201, tags=["staff operations"])
def create_gate_device(body: GateDeviceCreate,
                       principal: Principal = Depends(require_roles("STAFF", "ADMIN")), db: Session = Depends(get_db)):
    if db.query(GateDevice).filter(GateDevice.gate_id == body.gate_id).first():
        raise HTTPException(409, "Gate ID already exists")
    raw_token = secrets.token_urlsafe(36)
    gate = GateDevice(gate_id=body.gate_id, direction=body.direction,
                      credential_hash=hashlib.sha256(raw_token.encode("utf-8")).hexdigest(), active=True)
    db.add(gate)
    db.flush()
    audit(db, "STAFF", principal.subject, "GATE_DEVICE_REGISTERED", "gate_device", gate.id,
          {"gate_id": gate.gate_id, "direction": gate.direction})
    db.commit()
    return {"gate_id": gate.gate_id, "direction": gate.direction, "active": True,
            "device_token": raw_token,
            "warning": "Store this token securely on this gate controller. It is displayed only once; use token rotation if lost."}


@app.get("/staff/gates", tags=["staff operations"])
def list_gate_devices(principal: Principal = Depends(require_roles("STAFF", "ADMIN")), db: Session = Depends(get_db)):
    gates = db.query(GateDevice).order_by(GateDevice.gate_id).all()
    return {"gates": [{"gate_id": g.gate_id, "direction": g.direction, "active": g.active,
                       "created_at": g.created_at.isoformat() + "Z"} for g in gates]}


@app.patch("/staff/gates/{gate_id}", tags=["staff operations"])
def update_gate_device(gate_id: str, body: GateDeviceUpdate,
                       principal: Principal = Depends(require_roles("STAFF", "ADMIN")), db: Session = Depends(get_db)):
    gate = db.query(GateDevice).filter(GateDevice.gate_id == gate_id).first()
    if not gate:
        raise HTTPException(404, "Gate device not found")
    changes = body.model_dump(exclude_unset=True)
    old = {key: getattr(gate, key) for key in changes}
    for key, value in changes.items():
        setattr(gate, key, value)
    audit(db, "STAFF", principal.subject, "GATE_DEVICE_UPDATED", "gate_device", gate.id,
          {"gate_id": gate_id, "old": old, "new": changes})
    db.commit()
    return {"gate_id": gate.gate_id, "direction": gate.direction, "active": gate.active}


@app.post("/staff/gates/{gate_id}/rotate-token", tags=["staff operations"])
def rotate_gate_token(gate_id: str,
                      principal: Principal = Depends(require_roles("STAFF", "ADMIN")), db: Session = Depends(get_db)):
    gate = db.query(GateDevice).filter(GateDevice.gate_id == gate_id).first()
    if not gate:
        raise HTTPException(404, "Gate device not found")
    raw_token = secrets.token_urlsafe(36)
    gate.credential_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    from .services.parking_service import utc_now
    gate.updated_at = utc_now()
    audit(db, "STAFF", principal.subject, "GATE_DEVICE_TOKEN_ROTATED", "gate_device", gate.id,
          {"gate_id": gate_id})
    db.commit()
    return {"gate_id": gate.gate_id, "device_token": raw_token,
            "warning": "The previous token is invalid immediately. Store the new token securely."}


@app.post("/staff/access-fallback", tags=["staff operations"])
def staff_fallback(body: StaffAccessFallbackRequest,
                   principal: Principal = Depends(require_roles("STAFF", "ADMIN")), db: Session = Depends(get_db)):
    return staff_access_fallback(db, principal.subject, body.direction, body.reservation_id,
                                 body.observed_plate, body.gate_id, body.verification_method,
                                 body.verification_reference, body.reason)


@app.post("/staff/manual-bookings", status_code=201, tags=["staff operations"])
def create_manual_booking(body: StaffManualBookingRequest,
                          principal: Principal = Depends(require_roles("STAFF", "ADMIN")), db: Session = Depends(get_db)):
    return manual_booking(db, principal.subject, body.user_ref, body.plate_number, body.vehicle_type,
                          body.slot_code, body.start_at, body.end_at)


@app.get("/staff/alerts", tags=["staff operations"])
def staff_alerts(status_filter: str = Query(default="OPEN", pattern="^(OPEN|RESOLVED|ALL)$"),
                 principal: Principal = Depends(require_roles("STAFF", "ADMIN")), db: Session = Depends(get_db)):
    query = db.query(OperationalAlert)
    if status_filter != "ALL":
        query = query.filter(OperationalAlert.status == status_filter)
    rows = query.order_by(OperationalAlert.created_at.desc()).limit(300).all()
    return {"alerts": [{"id": a.id, "event_type": a.event_type, "entity_type": a.entity_type,
                        "entity_id": a.entity_id, "message": a.message, "status": a.status,
                        "created_at": a.created_at.isoformat() + "Z",
                        "resolved_at": None if not a.resolved_at else a.resolved_at.isoformat() + "Z"} for a in rows]}


@app.post("/staff/alerts/{alert_id}/resolve", tags=["staff operations"])
def resolve_staff_alert(alert_id: int, body: StaffAlertResolveRequest,
                        principal: Principal = Depends(require_roles("STAFF", "ADMIN")),
                        db: Session = Depends(get_db)):
    alert = db.query(OperationalAlert).filter(OperationalAlert.id == alert_id).first()
    if not alert:
        raise HTTPException(404, "Operational alert not found")
    if alert.status == "RESOLVED":
        return {"id": alert.id, "status": alert.status, "message": "Alert was already resolved"}
    from .services.parking_service import utc_now
    alert.status = "RESOLVED"
    alert.resolved_at = utc_now()
    audit(db, "STAFF", principal.subject, "OPERATIONAL_ALERT_RESOLVED", alert.entity_type,
          alert.entity_id, {"alert_id": alert.id, "event_type": alert.event_type,
                            "resolution": body.resolution})
    db.commit()
    return {"id": alert.id, "status": alert.status, "resolved_at": alert.resolved_at.isoformat() + "Z"}


@app.post("/staff/reassignments/{reservation_id}/assign", tags=["staff operations"])
def manually_assign_pending(reservation_id: str, body: StaffManualAssignmentRequest,
                            principal: Principal = Depends(require_roles("STAFF", "ADMIN")), db: Session = Depends(get_db)):
    return staff_assign_pending_reservation(db, reservation_id, body.slot_code, principal.subject, body.reason)


@app.post("/staff/gate-commands/{command_id}/retry", tags=["staff operations"])
def retry_gate_command(command_id: str, principal: Principal = Depends(require_roles("STAFF", "ADMIN")),
                       db: Session = Depends(get_db)):
    return retry_failed_gate_command(db, command_id, principal.subject)




@app.get("/staff/gate-commands", tags=["staff operations"])
def staff_gate_commands(
    status_filter: str = Query(default="ALL", pattern="^(QUEUED|ACKNOWLEDGED|FAILED|ALL)$"),
    limit: int = Query(default=100, ge=1, le=500),
    principal: Principal = Depends(require_roles("STAFF", "ADMIN")),
    db: Session = Depends(get_db),
):
    query = db.query(GateCommand)
    if status_filter != "ALL":
        query = query.filter(GateCommand.status == status_filter)
    rows = query.order_by(GateCommand.created_at.desc()).limit(limit).all()
    return {"commands": [{
        "command_id": row.id,
        "gate_id": row.gate_id,
        "direction": row.direction,
        "session_id": row.session_id,
        "status": row.status,
        "attempts": row.attempts,
        "last_error": row.last_error,
        "created_at": row.created_at.isoformat() + "Z",
        "updated_at": row.updated_at.isoformat() + "Z",
    } for row in rows]}


@app.get("/staff/payments", tags=["staff operations", "payments"])
def staff_payments(
    status_filter: str = Query(default="ALL", pattern="^(PENDING|SUCCEEDED|FAILED|ALL)$"),
    limit: int = Query(default=100, ge=1, le=500),
    principal: Principal = Depends(require_roles("STAFF", "ADMIN")),
    db: Session = Depends(get_db),
):
    query = db.query(Payment)
    if status_filter != "ALL":
        query = query.filter(Payment.status == status_filter)
    rows = query.order_by(Payment.created_at.desc()).limit(limit).all()
    return {"payments": [{
        "payment_id": row.id,
        "reservation_id": row.reservation_id,
        "purpose": row.purpose,
        "amount": round(row.amount, 2),
        "status": row.status,
        "provider_reference": row.provider_reference,
        "failure_reason": row.failure_reason,
        "created_at": row.created_at.isoformat() + "Z",
    } for row in rows]}


@app.post("/staff/process-events", tags=["staff operations"])
def run_maintenance(principal: Principal = Depends(require_roles("STAFF", "ADMIN")), db: Session = Depends(get_db)):
    result = process_time_events(db)
    audit(db, "STAFF", principal.subject, "MANUAL_MAINTENANCE_PASS", "facility", settings.facility_id, result)
    db.commit()
    return result


@app.get("/staff/audit-logs", tags=["staff operations"])
def audit_logs(limit: int = Query(default=100, ge=1, le=500),
               principal: Principal = Depends(require_roles("STAFF", "ADMIN")), db: Session = Depends(get_db)):
    rows = db.query(AuditLog).order_by(AuditLog.created_at.desc()).limit(limit).all()
    return {"logs": [{"id": r.id, "actor_type": r.actor_type, "actor_ref": r.actor_ref,
                       "event_type": r.event_type, "entity_type": r.entity_type,
                       "entity_id": r.entity_id, "details": r.details,
                       "created_at": r.created_at.isoformat() + "Z"} for r in rows]}


@app.get("/notifications", tags=["notifications"])
def notifications(principal: Principal = Depends(require_roles("CUSTOMER", "STAFF", "ADMIN")),
                  db: Session = Depends(get_db)):
    rows = db.query(Notification).filter(Notification.user_ref == principal.subject).order_by(
        Notification.created_at.desc()).limit(200).all()
    return {"notifications": [{"id": n.id, "reservation_id": n.reservation_id,
                                "event_type": n.event_type, "message": n.message,
                                "created_at": n.created_at.isoformat() + "Z",
                                "read_at": None if not n.read_at else n.read_at.isoformat() + "Z"} for n in rows]}


@app.post("/notifications/{notification_id}/read", tags=["notifications"])
def mark_notification_read(notification_id: int,
                           principal: Principal = Depends(require_roles("CUSTOMER", "STAFF", "ADMIN")),
                           db: Session = Depends(get_db)):
    from .services.parking_service import utc_now
    row = db.query(Notification).filter(Notification.id == notification_id,
                                        Notification.user_ref == principal.subject).first()
    if not row:
        raise HTTPException(404, "Notification not found")
    # Preserve the original acknowledgement even when a request is replayed.
    if row.read_at is None:
        from sqlalchemy import update
        db.execute(update(Notification).where(Notification.id == notification_id,
                   Notification.user_ref == principal.subject, Notification.read_at.is_(None)).values(read_at=utc_now()))
        db.commit()
    return {"id": row.id, "read": True}


@app.get("/staff/metrics", tags=["staff operations"])
def metrics(principal: Principal = Depends(require_roles("STAFF", "ADMIN")), db: Session = Depends(get_db)):
    from sqlalchemy import func
    slots = db.query(ParkingSlot).all()
    statuses = {"ACTIVE": 0, "INACTIVE": 0, "MAINTENANCE": 0}
    for slot in slots:
        statuses[slot.operational_status] = statuses.get(slot.operational_status, 0) + 1
    reservations = dict(db.query(Reservation.status, func.count(Reservation.id)).group_by(Reservation.status).all())
    sessions = dict(db.query(ParkingSession.status, func.count(ParkingSession.id)).group_by(ParkingSession.status).all())
    return {"facility_id": settings.facility_id, "slot_operational_statuses": statuses,
            "reservations_by_status": reservations, "sessions_by_status": sessions,
            "open_alerts": db.query(OperationalAlert).filter(OperationalAlert.status == "OPEN").count(),
            "failed_gate_commands": db.query(GateCommand).filter(GateCommand.status == "FAILED").count()}

# ParkFlow user-owned vehicle management and cancellable unpaid holds.
@app.patch('/vehicles/{vehicle_id}',tags=['vehicles'])
def edit_owned_vehicle(vehicle_id:str,body:VehicleCreate,
        principal:Principal=Depends(require_roles('CUSTOMER','STAFF','ADMIN')),db:Session=Depends(get_db)):
    v=db.query(Vehicle).filter(Vehicle.id==vehicle_id,Vehicle.user_ref==principal.subject,Vehicle.active.is_(True)).first()
    if not v:raise HTTPException(404,'Vehicle not found for account')
    active=db.query(Reservation).filter(Reservation.vehicle_id==vehicle_id,Reservation.status.in_(['HELD','CONFIRMED','REASSIGNMENT_PENDING'])).first()
    if active:raise HTTPException(409,'Vehicle has active reservations; changes are not permitted')
    from .services.parking_service import normalize_plate
    v.plate_number=normalize_plate(body.plate_number)
    v.vehicle_type=body.vehicle_type.strip().upper()
    try:db.commit()
    except Exception:
        db.rollback();raise HTTPException(409,'Vehicle registration conflicts with an existing plate')
    return {'vehicle_id':v.id,'plate_number':v.plate_number,'vehicle_type':v.vehicle_type,'active':v.active}

@app.delete('/vehicles/{vehicle_id}',tags=['vehicles'])
def delete_owned_vehicle(vehicle_id:str,
        principal:Principal=Depends(require_roles('CUSTOMER','STAFF','ADMIN')),db:Session=Depends(get_db)):
    v=db.query(Vehicle).filter(Vehicle.id==vehicle_id,Vehicle.user_ref==principal.subject,Vehicle.active.is_(True)).first()
    if not v:raise HTTPException(404,'Vehicle not found for account')
    active=db.query(Reservation).filter(Reservation.vehicle_id==vehicle_id,Reservation.status.in_(['HELD','CONFIRMED','REASSIGNMENT_PENDING'])).first()
    if active:raise HTTPException(409,'Vehicle has active reservations; removal is not permitted')
    v.active=False
    db.commit()
    return {'vehicle_id':v.id,'deleted':True}

@app.get('/reservations/{reservation_id}/cancel/preview', tags=['reservations'])
def cancel_preview(reservation_id:str,
        principal:Principal=Depends(require_roles('CUSTOMER','STAFF','ADMIN')),db:Session=Depends(get_db)):
    from .sandbox_refunds import preview
    return preview(db,reservation_id,principal.subject)

@app.post('/reservations/{reservation_id}/cancel', tags=['reservations'])
def cancel_owned_booking(reservation_id:str,
        principal:Principal=Depends(require_roles('CUSTOMER','STAFF','ADMIN')),db:Session=Depends(get_db)):
    from .sandbox_refunds import cancel
    return cancel(db,reservation_id,principal.subject)


@app.post('/reservations/{reservation_id}/refund/reconcile', tags=['staff operations'])
def reconcile_booking_refund(reservation_id: str,
        principal: Principal = Depends(require_roles('STAFF', 'ADMIN')),
        db: Session = Depends(get_db)):
    """Reconcile a pending/uncertain provider refund; never exposed to customers."""
    from .sandbox_refunds import reconcile_provider_refund
    return reconcile_provider_refund(db, reservation_id)


# Aggregate-only facility reports.
from .reporting import router as reporting_router
app.include_router(reporting_router)


# Owned and policy-gated active-session extension.
from .extensions import router as extension_router
app.include_router(extension_router)

@app.get('/analytics/signals', tags=['availability'])
def signals(principal: Principal = Depends(require_roles('CUSTOMER','STAFF','ADMIN')),
            db: Session = Depends(get_db)):
    """Aggregate completed admissions. No user, vehicle or reservation identifiers."""
    from zoneinfo import ZoneInfo
    from sqlalchemy import or_
    facility=db.get(Facility,settings.facility_id)
    zone=ZoneInfo(facility.timezone)
    now=datetime.now(timezone.utc)
    local=now.astimezone(zone)
    def utc(t):
        return t.astimezone(timezone.utc).replace(tzinfo=None)
    def count(t):
        return db.query(ParkingSession).filter(ParkingSession.entry_at<=utc(t),
            or_(ParkingSession.exit_at==None,ParkingSession.exit_at>utc(t))).count()
    def admissions(start,end):
        return db.query(ParkingSession).filter(ParkingSession.entry_at>=utc(start),
            ParkingSession.entry_at<utc(end)).count()
    prior=now-timedelta(minutes=30)
    midnight=local.replace(hour=0,minute=0,second=0,microsecond=0)
    days=[midnight-timedelta(days=i) for i in range(7,0,-1)]
    changes=db.query(ParkingSlot).filter(ParkingSlot.updated_at>utc(prior)).count()
    return dict(facility=facility.id,as_of=local.isoformat(),capacity=db.query(ParkingSlot).count(),
                occupied=count(now),previous=count(prior) if facility.created_at<=utc(prior) and not changes else None,
                admitted_last_hour=admissions(now-timedelta(hours=1),now) if facility.created_at<=utc(now-timedelta(hours=1)) else None,
                daily=[admissions(day,day+timedelta(days=1)) if facility.created_at<=utc(day) else None for day in days])


from .slot_specifications import Specification, save_specification
@app.put("/slots/{slot_code}/specification", tags=["slots"])
def put_slot_specification(slot_code: str, body: Specification,
        principal: Principal = Depends(require_roles("STAFF", "ADMIN")), db: Session = Depends(get_db)):
    return save_specification(db,slot_code,body,principal.subject)

from pydantic import BaseModel
from typing import Literal

class ChargerStatusChange(BaseModel):
    status: Literal["AVAILABLE","IN_USE","OFFLINE","UNKNOWN"]

@app.patch("/slots/{slot_code}/charger-status", tags=["slots"])
def change_charger_status(slot_code:str,body:ChargerStatusChange,
        principal:Principal=Depends(require_roles("STAFF","ADMIN")),db:Session=Depends(get_db)):
    from .services.parking_service import _lock_for_slot_transaction
    slot=db.query(ParkingSlot).filter(ParkingSlot.slot_code==slot_code.upper()).first()
    if not slot:raise HTTPException(404,"Slot not found")
    _lock_for_slot_transaction(db,slot)
    db.refresh(slot)
    if slot.specification is None or not slot.specification.data.get("charger"):
        raise HTTPException(409,"No charger is configured for this space")
    data=slot.specification.data
    slot.specification.data={**data,"charger":{**data["charger"],"status":body.status}}
    audit(db,"STAFF",principal.subject,"CHARGER_STATUS_UPDATED","slot",slot.id,{"status":body.status})
    db.commit()
    return {"slot_code":slot.slot_code,"charger":slot.specification.data["charger"]}

from .structure import StructureItem, directory as structure_directory, change as structure_change
@app.get('/facility/structure')
def get_structure(principal:Principal=Depends(require_roles('CUSTOMER','STAFF','ADMIN')),db:Session=Depends(get_db)):
    return structure_directory(db)

@app.put('/facility/structure/{kind}/{code}')
def put_structure(kind:Literal['floor','zone'],code:str,body:StructureItem,floor:str='',principal:Principal=Depends(require_roles('STAFF','ADMIN')),db:Session=Depends(get_db)):
    return structure_change(db,kind,code,floor,body,principal.subject)

@app.delete('/facility/structure/{kind}/{code}')
def delete_structure(kind:Literal['floor','zone'],code:str,floor:str='',principal:Principal=Depends(require_roles('STAFF','ADMIN')),db:Session=Depends(get_db)):
    return structure_change(db,kind,code,floor,None,principal.subject)
