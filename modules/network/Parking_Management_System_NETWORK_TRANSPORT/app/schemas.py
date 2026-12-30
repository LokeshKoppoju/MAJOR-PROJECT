from __future__ import annotations

from datetime import datetime
from typing import Literal
from pydantic import BaseModel, Field, field_validator, model_validator

FEATURES = {"COVERED", "EV", "ACCESSIBLE"}
VEHICLE_TYPES = {"CAR", "MOTORCYCLE", "SUV", "VAN", "TRUCK"}


def normalize_plate(value: str) -> str:
    normalized = "".join(ch for ch in value.upper().strip() if ch.isalnum())
    if len(normalized) < 4 or len(normalized) > 20:
        raise ValueError("Vehicle plate must contain 4–20 letters/digits")
    return normalized


def normalize_vehicle_type(value: str) -> str:
    result = value.strip().upper()
    if result not in VEHICLE_TYPES:
        raise ValueError(f"vehicle_type must be one of {sorted(VEHICLE_TYPES)}")
    return result


def normalize_features(value: list[str]) -> list[str]:
    result = sorted({item.strip().upper() for item in value})
    invalid = set(result) - FEATURES
    if invalid:
        raise ValueError(f"Unsupported features: {sorted(invalid)}")
    return result


class DevTokenRequest(BaseModel):
    subject: str = Field(min_length=1, max_length=255)
    role: Literal["CUSTOMER", "STAFF", "ADMIN", "DEVICE"] = "CUSTOMER"


class FacilityUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    address: str | None = Field(default=None, min_length=1, max_length=500)
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)
    timezone: str | None = Field(default=None, min_length=1, max_length=64)
    status: Literal["OPEN", "CLOSED", "MAINTENANCE"] | None = None
    operating_hours: dict[str, dict[str, str]] | None = None
    base_price_per_hour: float | None = Field(default=None, ge=0, le=100000)
    buffer_minutes_le_30: int | None = Field(default=None, ge=0, le=120)
    buffer_minutes_31_to_60: int | None = Field(default=None, ge=0, le=120)
    buffer_minutes_over_60: int | None = Field(default=None, ge=0, le=120)

    @field_validator("operating_hours")
    @classmethod
    def validate_hours(cls, value):
        if value is None:
            return value
        for day, interval in value.items():
            if day not in {"0", "1", "2", "3", "4", "5", "6"}:
                raise ValueError("operating_hours keys must be weekdays 0=Monday through 6=Sunday")
            if set(interval) != {"open", "close"}:
                raise ValueError("Each operating-hours entry must contain open and close")
            parsed = {}
            for field in ("open", "close"):
                time_value = interval[field]
                if field == "close" and time_value == "24:00":
                    parsed[field] = 24 * 60
                    continue
                parts = time_value.split(":")
                if len(parts) != 2 or not all(p.isdigit() for p in parts):
                    raise ValueError("Times must use HH:MM (close may be 24:00 for end-of-day)")
                hour, minute = map(int, parts)
                if hour > 23 or minute > 59:
                    raise ValueError("Invalid operating time")
                parsed[field] = hour * 60 + minute
            if parsed["open"] >= parsed["close"]:
                raise ValueError("Daily operating hours must end after opening; represent overnight hours across calendar days")
        return value


class SlotCreate(BaseModel):
    slot_code: str = Field(min_length=1, max_length=32, pattern=r"^[A-Za-z0-9_-]+$")
    floor: str = Field(default="G", min_length=1, max_length=40)
    zone: str = Field(default="A", min_length=1, max_length=40)
    vehicle_type: str = "CAR"
    operational_status: Literal["ACTIVE", "INACTIVE", "MAINTENANCE"] = "ACTIVE"
    features: list[str] = Field(default_factory=list)
    price_per_hour: float | None = Field(default=None, ge=0, le=100000)

    @field_validator("vehicle_type")
    @classmethod
    def validate_vehicle(cls, value):
        return normalize_vehicle_type(value)

    @field_validator("features")
    @classmethod
    def validate_features(cls, value):
        return normalize_features(value)


class SlotUpdate(BaseModel):
    floor: str | None = Field(default=None, min_length=1, max_length=40)
    zone: str | None = Field(default=None, min_length=1, max_length=40)
    vehicle_type: str | None = None
    operational_status: Literal["ACTIVE", "INACTIVE", "MAINTENANCE"] | None = None
    features: list[str] | None = None
    price_per_hour: float | None = Field(default=None, ge=0, le=100000)

    @field_validator("vehicle_type")
    @classmethod
    def validate_vehicle(cls, value):
        return None if value is None else normalize_vehicle_type(value)

    @field_validator("features")
    @classmethod
    def validate_features(cls, value):
        return None if value is None else normalize_features(value)


class VehicleCreate(BaseModel):
    plate_number: str = Field(min_length=4, max_length=24)
    vehicle_type: str = "CAR"

    @field_validator("plate_number")
    @classmethod
    def validate_plate(cls, value):
        return normalize_plate(value)

    @field_validator("vehicle_type")
    @classmethod
    def validate_vehicle(cls, value):
        return normalize_vehicle_type(value)


class ReservationHoldRequest(BaseModel):
    required_features: list[str] = Field(default_factory=list,max_length=10)

    @field_validator("required_features")
    @classmethod
    def valid_required_features(cls,value):
        return normalize_features(value)

    quoted_paisa: int | None = Field(default=None, strict=True, ge=0)
    vehicle_id: str = Field(min_length=1, max_length=36)
    slot_code: str = Field(min_length=1, max_length=32)
    start_at: datetime
    end_at: datetime

    @field_validator("start_at", "end_at")
    @classmethod
    def require_timezone(cls, value):
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Datetime must include a timezone offset, e.g. 2026-10-22T10:00:00+05:30")
        return value

    @model_validator(mode="after")
    def check_interval(self):
        if self.end_at <= self.start_at:
            raise ValueError("end_at must be after start_at")
        duration = (self.end_at - self.start_at).total_seconds() / 60
        if duration < 15 or duration > 24 * 60:
            raise ValueError("Reservation duration must be between 15 minutes and 24 hours")
        return self


class StaffManualBookingRequest(BaseModel):
    user_ref: str = Field(default="walk-in", min_length=1, max_length=255)
    plate_number: str = Field(min_length=4, max_length=24)
    vehicle_type: str = "CAR"
    slot_code: str = Field(min_length=1, max_length=32)
    start_at: datetime
    end_at: datetime

    @field_validator("start_at", "end_at")
    @classmethod
    def require_timezone(cls, value):
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Datetime must include a timezone offset")
        return value

    @model_validator(mode="after")
    def check_interval(self):
        if self.end_at <= self.start_at:
            raise ValueError("end_at must be after start_at")
        duration = (self.end_at - self.start_at).total_seconds() / 60
        if duration < 15 or duration > 24 * 60:
            raise ValueError("Reservation duration must be between 15 minutes and 24 hours")
        return self

    @field_validator("vehicle_type")
    @classmethod
    def validate_vehicle(cls, value):
        return normalize_vehicle_type(value)

    @field_validator("plate_number")
    @classmethod
    def validate_plate(cls, value):
        return normalize_plate(value)


class AccessScanRequest(BaseModel):
    qr_token: str = Field(min_length=20, max_length=256)
    observed_plate: str = Field(min_length=4, max_length=24)
    gate_id: str = Field(min_length=1, max_length=80)

    @field_validator("observed_plate")
    @classmethod
    def validate_plate(cls, value):
        return normalize_plate(value)


class StaffAccessFallbackRequest(BaseModel):
    direction: Literal["ENTRY", "EXIT"]
    reservation_id: str = Field(min_length=1, max_length=36)
    observed_plate: str = Field(min_length=4, max_length=24)
    gate_id: str = Field(min_length=1, max_length=80)
    verification_method: Literal["GOVERNMENT_ID", "PHONE_OTP", "BOOKING_DETAILS", "STAFF_SUPERVISOR"]
    verification_reference: str = Field(min_length=2, max_length=255)
    reason: str = Field(min_length=5, max_length=500)

    @field_validator("observed_plate")
    @classmethod
    def validate_plate(cls, value):
        return normalize_plate(value)


class StaffManualAssignmentRequest(BaseModel):
    slot_code: str = Field(min_length=1, max_length=32)
    reason: str = Field(min_length=5, max_length=500)


class GateDeviceCreate(BaseModel):
    gate_id: str = Field(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9_-]+$")
    direction: Literal["ENTRY", "EXIT", "BOTH"]


class GateDeviceUpdate(BaseModel):
    direction: Literal["ENTRY", "EXIT", "BOTH"] | None = None
    active: bool | None = None


class StaffAlertResolveRequest(BaseModel):
    resolution: str = Field(min_length=5, max_length=500)
