from __future__ import annotations

from typing import Literal

from datetime import datetime, time, timedelta
from enum import Enum
from ipaddress import ip_address
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .config import settings


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class RegistrationStatus(str, Enum):
    PENDING = "PENDING"
    VERIFICATION = "VERIFICATION"
    ACTIVE = "ACTIVE"
    REJECTED = "REJECTED"
    INACTIVE = "INACTIVE"
    SUSPENDED = "SUSPENDED"
    PENDING_REVIEW = "PENDING_REVIEW"


class HealthStatus(str, Enum):
    HEALTHY = "HEALTHY"
    DEGRADED = "DEGRADED"
    UNKNOWN = "UNKNOWN"
    RECOVERING = "RECOVERING"


class RadiusMode(str, Enum):
    FLEXIBLE = "FLEXIBLE"
    STRICT = "STRICT"


class AvailabilityStatus(str, Enum):
    AVAILABLE = "AVAILABLE"
    FULL = "FULL"
    UNKNOWN = "UNKNOWN"
    UNREACHABLE = "UNREACHABLE"


class Freshness(str, Enum):
    FRESH = "FRESH"
    AGING = "AGING"
    UNKNOWN = "UNKNOWN"


class Origin(StrictModel):
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)


class RadiusRequest(StrictModel):
    mode: RadiusMode = RadiusMode.FLEXIBLE
    preferred_radius_km: float = Field(gt=0, le=100)
    max_radius_km: float | None = Field(default=None, gt=0, le=100)

    @model_validator(mode="after")
    def validate_radii(self):
        if self.mode == RadiusMode.STRICT:
            if self.max_radius_km is not None and abs(self.max_radius_km - self.preferred_radius_km) > 1e-9:
                raise ValueError("STRICT mode must not expand beyond preferred_radius_km")
            self.max_radius_km = self.preferred_radius_km
        else:
            if self.max_radius_km is None:
                self.max_radius_km = self.preferred_radius_km
            if self.max_radius_km < self.preferred_radius_km:
                raise ValueError("max_radius_km must be >= preferred_radius_km in FLEXIBLE mode")
        return self


class VehicleQuery(StrictModel):
    type_code: str = Field(min_length=1, max_length=64, pattern=r"^[A-Z0-9][A-Z0-9_\-]*$")


class ParkingInterval(StrictModel):
    starts_at: datetime
    ends_at: datetime

    @field_validator("starts_at", "ends_at")
    @classmethod
    def require_aware_datetimes(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Datetime must include a timezone offset")
        return value

    @model_validator(mode="after")
    def check_interval(self):
        if self.ends_at <= self.starts_at:
            raise ValueError("ends_at must be later than starts_at")
        if self.ends_at - self.starts_at > timedelta(days=7):
            raise ValueError("Parking intervals longer than 7 days are not supported by discovery")
        return self


class DiscoverySearchRequest(StrictModel):
    origin: Origin
    radius: RadiusRequest
    vehicle: VehicleQuery
    required_features: list[str] = Field(default_factory=list, max_length=20)
    parking_interval: ParkingInterval
    minimum_results: int = Field(default=3, ge=1, le=20)
    page_size: int = Field(default=10, ge=1, le=50)

    @field_validator("required_features")
    @classmethod
    def normalize_features(cls, values: list[str]) -> list[str]:
        normalized = [v.strip().upper() for v in values]
        if any(not v or len(v) > 64 for v in normalized):
            raise ValueError("Feature codes must be non-empty and at most 64 characters")
        if len(set(normalized)) != len(normalized):
            raise ValueError("required_features must not contain duplicates")
        for value in normalized:
            if not all(c.isalnum() or c in "_-" for c in value):
                raise ValueError(f"Invalid feature code: {value}")
        return normalized


class OperatingHourInput(StrictModel):
    day_of_week: int = Field(ge=0, le=6, description="Monday=0, Sunday=6")
    opens_at: time | None = None
    closes_at: time | None = None
    is_closed: bool = False

    @model_validator(mode="after")
    def validate_hours(self):
        if self.is_closed:
            if self.opens_at is not None or self.closes_at is not None:
                raise ValueError("Closed schedule entries must not specify opening/closing times")
        elif self.opens_at is None or self.closes_at is None:
            raise ValueError("Open schedule entries require opens_at and closes_at")
        return self


class ProjectedFeature(StrictModel):
    code: str = Field(min_length=2, max_length=64)
    operational_status: Literal["AVAILABLE", "UNAVAILABLE", "UNKNOWN"]


class FacilityProjection(StrictModel):
    """Platform-owned copy of one facility. It never carries a PMS URL or credential.

    Facts are optional so that a status change can still be applied while the
    facility's PMS is unreachable.
    """

    registration_status: Literal["ACTIVE", "PENDING", "PENDING_REVIEW", "REJECTED", "SUSPENDED"]
    name: str | None = Field(default=None, min_length=1, max_length=200)
    address: str | None = Field(default=None, min_length=1, max_length=500)
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)
    timezone: str | None = Field(default=None, min_length=1, max_length=64)
    vehicle_type_codes: list[str] | None = Field(default=None, max_length=12)
    features: list[ProjectedFeature] | None = Field(default=None, max_length=12)
    operating_hours: list[OperatingHourInput] | None = Field(default=None, max_length=7)


class OperatingHoursUpdateRequest(StrictModel):
    operating_hours: list[OperatingHourInput] = Field(min_length=1, max_length=28)

    @model_validator(mode="after")
    def ensure_each_weekday_represented(self):
        days = {item.day_of_week for item in self.operating_hours}
        if days != set(range(7)):
            raise ValueError("operating_hours must define every weekday (Monday=0 through Sunday=6)")
        for day in range(7):
            entries = [item for item in self.operating_hours if item.day_of_week == day]
            if any(item.is_closed for item in entries) and len(entries) > 1:
                raise ValueError("A closed day cannot also have open time windows")
        return self


class FacilityClosureRequest(StrictModel):
    starts_at: datetime
    ends_at: datetime
    reason: str = Field(min_length=2, max_length=300)

    @field_validator("starts_at", "ends_at")
    @classmethod
    def require_aware_closure_datetimes(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Closure datetimes must include a timezone offset")
        return value

    @model_validator(mode="after")
    def validate_closure_interval(self):
        if self.ends_at <= self.starts_at:
            raise ValueError("ends_at must be later than starts_at")
        if self.ends_at - self.starts_at > timedelta(days=365):
            raise ValueError("A single closure cannot exceed 365 days")
        return self


class TaxonomyStatusPatch(StrictModel):
    is_active: bool


class FacilityRegistrationRequest(StrictModel):
    name: str = Field(min_length=2, max_length=200)
    description: str = Field(default="", max_length=1000)
    address: str = Field(min_length=3, max_length=500)
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    timezone: str = Field(min_length=1, max_length=80)
    api_base_url: str = Field(min_length=8, max_length=500)
    pms_facility_ref: str | None = Field(default=None, min_length=1, max_length=128, pattern=r"^[A-Za-z0-9._:-]+$")
    api_version: str = Field(default="v1", min_length=1, max_length=30)
    vehicle_type_codes: list[str] = Field(min_length=1, max_length=40)
    feature_codes: list[str] = Field(default_factory=list, max_length=40)
    operating_hours: list[OperatingHourInput] = Field(min_length=1, max_length=28)

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError as exc:
            raise ValueError("timezone must be a recognized IANA timezone") from exc
        return value

    @field_validator("api_base_url")
    @classmethod
    def validate_api_url(cls, value: str) -> str:
        parts = urlsplit(value)
        if parts.scheme.lower() != "https":
            raise ValueError("PMS api_base_url must use HTTPS")
        if not parts.hostname or parts.username or parts.password:
            raise ValueError("PMS api_base_url must have a hostname and must not embed credentials")
        if parts.query or parts.fragment:
            raise ValueError("PMS api_base_url must not contain query or fragment components")
        hostname = parts.hostname.rstrip(".").lower()
        if hostname in {"localhost", "localhost.localdomain"} or hostname.endswith(".localhost") or hostname.endswith(".local"):
            raise ValueError("Local/private PMS hostnames are not allowed")
        try:
            ip = ip_address(hostname)
        except ValueError:
            ip = None
        if ip is not None and not ip.is_global:
            raise ValueError("PMS api_base_url must not target a private, loopback, or reserved IP")
        if parts.port is not None and not (1 <= parts.port <= 65535):
            raise ValueError("Invalid PMS endpoint port")
        return value.rstrip("/")

    @field_validator("vehicle_type_codes", "feature_codes")
    @classmethod
    def normalize_codes(cls, values: list[str]) -> list[str]:
        normalized = [v.strip().upper() for v in values]
        if any(not v or len(v) > 64 for v in normalized):
            raise ValueError("Codes must be non-empty and at most 64 characters")
        if len(set(normalized)) != len(normalized):
            raise ValueError("Codes must not contain duplicates")
        for value in normalized:
            if not all(c.isalnum() or c in "_-" for c in value):
                raise ValueError(f"Invalid code: {value}")
        return normalized

    @model_validator(mode="after")
    def ensure_each_weekday_represented(self):
        days = {item.day_of_week for item in self.operating_hours}
        if days != set(range(7)):
            raise ValueError("operating_hours must define every weekday (Monday=0 through Sunday=6)")
        return self


class FacilityMetadataPatch(StrictModel):
    name: str | None = Field(default=None, min_length=2, max_length=200)
    description: str | None = Field(default=None, max_length=1000)
    address: str | None = Field(default=None, min_length=3, max_length=500)
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)
    timezone: str | None = Field(default=None, min_length=1, max_length=80)
    api_base_url: str | None = Field(default=None, min_length=8, max_length=500)
    pms_facility_ref: str | None = Field(default=None, min_length=1, max_length=128, pattern=r"^[A-Za-z0-9._:-]+$")

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, value: str | None) -> str | None:
        if value is None:
            return value
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError as exc:
            raise ValueError("timezone must be a recognized IANA timezone") from exc
        return value

    @field_validator("api_base_url")
    @classmethod
    def validate_api_url(cls, value: str | None) -> str | None:
        if value is None:
            return value
        return FacilityRegistrationRequest.validate_api_url(value)

    @model_validator(mode="after")
    def require_patch_field(self):
        if not self.model_fields_set:
            raise ValueError("At least one field must be supplied")
        return self


class TaxonomyCreateRequest(StrictModel):
    code: str = Field(min_length=2, max_length=64, pattern=r"^[A-Z0-9][A-Z0-9_\-]*$")
    name: str = Field(min_length=2, max_length=120)
    description: str = Field(default="", max_length=500)


class OperatorCreateRequest(StrictModel):
    name: str = Field(min_length=2, max_length=160)


class OperatorTokenResponse(StrictModel):
    operator_id: str
    name: str
    operator_token: str
    token_notice: str = "The operator token is shown once. Store it securely."


class TaxonomyItem(StrictModel):
    code: str
    name: str
    description: str
    is_active: bool


class FacilitySummary(StrictModel):
    parking_id: str
    name: str
    description: str
    address: str
    latitude: float
    longitude: float
    timezone: str
    api_version: str
    registration_status: RegistrationStatus
    health_status: HealthStatus
    duplicate_review_required: bool
    vehicle_type_codes: list[str]
    feature_codes: list[str]
    created_at: datetime
    updated_at: datetime


class RegistrationResponse(StrictModel):
    parking_id: str
    registration_status: RegistrationStatus
    duplicate_review_required: bool
    message: str


class CapabilityResult(StrictModel):
    code: str
    support_status: str
    operational_status: str
    checked_at: datetime | None = None


class AvailabilityResult(StrictModel):
    status: AvailabilityStatus
    available_slot_count: int | None = None
    checked_at: datetime | None = None
    freshness: Freshness


class PriceEstimateResult(StrictModel):
    status: str
    estimated_total_minor: int | None = None
    currency: str | None = None
    basis: str = "REQUESTED_INTERVAL"
    checked_at: datetime | None = None
    freshness: Freshness


class DiscoveryFacilityResult(StrictModel):
    parking_id: str
    name: str
    address: str
    location: Origin
    distance_meters: int
    timezone: str
    registration_status: RegistrationStatus
    health_status: HealthStatus
    vehicle_type_codes: list[str]
    features: list[CapabilityResult]
    availability: AvailabilityResult
    price_estimate: PriceEstimateResult
    outside_preferred_radius: bool


class DiscoverySearchResponse(StrictModel):
    request_id: str
    search_id: str
    created_at: datetime
    expires_at: datetime
    radius_mode: RadiusMode
    preferred_radius_km: float
    effective_radius_km: float
    expanded: bool
    results: list[DiscoveryFacilityResult]
    next_cursor: str | None = None
    warnings: list[str] = Field(default_factory=list)


class ErrorBody(StrictModel):
    code: str
    message: str
    details: list[dict] = Field(default_factory=list)
    retryable: bool = False


class ErrorResponse(StrictModel):
    error: ErrorBody
    request_id: str


class MockPMSConfig(StrictModel):
    health_status: str = Field(default="HEALTHY", pattern=r"^(HEALTHY|DEGRADED|UNKNOWN|UNREACHABLE)$")
    available_slot_count: int = Field(default=10, ge=0, le=100000)
    hourly_price_minor: int = Field(default=4000, ge=0, le=100000000)
    currency: str = Field(default="INR", min_length=3, max_length=3, pattern=r"^[A-Z]{3}$")
    response_delay_ms: int = Field(default=0, ge=0, le=60000)
    checked_at_offset_seconds: int = Field(default=0, ge=-86400, le=86400)
    malformed_response: bool = False
    authentication_failure: bool = False
    capability_statuses: dict[str, str] = Field(default_factory=dict)

    @field_validator("capability_statuses")
    @classmethod
    def validate_capability_statuses(cls, value: dict[str, str]) -> dict[str, str]:
        normalized: dict[str, str] = {}
        for code, status in value.items():
            code = code.strip().upper()
            status = status.strip().upper()
            if status not in {"AVAILABLE", "UNAVAILABLE", "UNKNOWN"}:
                raise ValueError("Capability status must be AVAILABLE, UNAVAILABLE, or UNKNOWN")
            normalized[code] = status
        return normalized


class MockPMSConfigResponse(StrictModel):
    parking_id: str
    configured: bool


class BasicMessage(StrictModel):
    message: str
