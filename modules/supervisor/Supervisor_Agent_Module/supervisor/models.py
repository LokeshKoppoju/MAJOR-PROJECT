from __future__ import annotations

from enum import Enum
from typing import Any, Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator


class Intent(str, Enum):
    SEARCH_PARKING = "search_parking"
    BOOK_SLOT = "book_slot"
    CANCEL_BOOKING = "cancel_booking"
    CONFIRM_BOOKING = "confirm_booking"
    CHECK_BOOKING = "check_booking"
    CHECK_SLOT_STATUS = "check_slot_status"
    GET_AVAILABLE_SLOTS = "get_available_slots"
    UNKNOWN = "unknown"


class PlanStatus(str, Enum):
    NEEDS_CLARIFICATION = "NEEDS_CLARIFICATION"
    READY_FOR_SAFETY_REVIEW = "READY_FOR_SAFETY_REVIEW"
    BLOCKED_UNSUPPORTED_CONSTRAINTS = "BLOCKED_UNSUPPORTED_CONSTRAINTS"
    REJECTED_INVALID_MODEL_OUTPUT = "REJECTED_INVALID_MODEL_OUTPUT"
    REJECTED_INVALID_INPUT = "REJECTED_INVALID_INPUT"


VEHICLE_TYPES = {
    "CAR", "SUV", "MOTORCYCLE", "SCOOTER", "VAN", "TRUCK", "BUS", "RV"
}
POWERTRAINS = {"ELECTRIC", "HYBRID", "ICE", "OTHER"}
FEATURES = {"EV_CHARGING", "COVERED", "ACCESSIBLE", "VALET", "SECURITY", "CAR_WASH", "FAST_CHARGING"}


class SlotValues(BaseModel):
    """Strict, allowlisted fields extracted from language or supplied by the app."""

    model_config = ConfigDict(extra="forbid", strict=True)

    origin: str | None = Field(default=None, max_length=160)
    vehicle_type: str | None = Field(default=None, max_length=32)
    start_time: str | None = Field(default=None, max_length=64)
    end_time: str | None = Field(default=None, max_length=64)
    parking_id: str | None = Field(default=None, max_length=128)
    slot_code: str | None = Field(default=None, max_length=64)
    vehicle_id: str | None = Field(default=None, max_length=128)
    reservation_id: str | None = Field(default=None, max_length=128)
    hold_id: str | None = Field(default=None, max_length=128)
    payment_reference: str | None = Field(default=None, max_length=128)
    powertrain_code: str | None = Field(default=None, max_length=32)
    required_features: list[str] = Field(default_factory=list, max_length=8)
    preferred_features: list[str] = Field(default_factory=list, max_length=8)
    duration_minutes: int | None = Field(default=None, ge=1, le=10080)
    max_budget_minor: int | None = Field(default=None, ge=0, le=100000000)
    preferred_price_min_minor: int | None = Field(default=None, ge=0, le=100000000)
    preferred_price_max_minor: int | None = Field(default=None, ge=0, le=100000000)
    max_distance_meters: int | None = Field(default=None, ge=1, le=50000)
    price_preference: Literal["balanced", "cheapest", "closest"] = "balanced"

    @field_validator(
        "origin", "vehicle_type", "start_time", "end_time", "parking_id", "slot_code",
        "vehicle_id", "reservation_id", "hold_id", "payment_reference", "powertrain_code",
    )
    @classmethod
    def string_values_are_clean(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value:
            return None
        if any(ord(ch) < 32 for ch in value):
            raise ValueError("control characters are not allowed")
        return value

    @field_validator("vehicle_type")
    @classmethod
    def vehicle_type_is_known(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.upper()
        if normalized not in VEHICLE_TYPES:
            raise ValueError("unsupported vehicle type")
        return normalized

    @field_validator("powertrain_code")
    @classmethod
    def powertrain_is_known(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.upper()
        if normalized not in POWERTRAINS:
            raise ValueError("unsupported powertrain")
        return normalized

    @field_validator("required_features", "preferred_features")
    @classmethod
    def features_are_known(cls, values: list[str]) -> list[str]:
        cleaned: list[str] = []
        for item in values:
            if not isinstance(item, str):
                raise ValueError("feature codes must be strings")
            normalized = item.upper()
            if normalized not in FEATURES:
                raise ValueError("unsupported feature code")
            if normalized not in cleaned:
                cleaned.append(normalized)
        return cleaned


class ModelProposal(BaseModel):
    """Untrusted adapter output; validated before a user-facing plan is constructed."""

    model_config = ConfigDict(extra="forbid", strict=True)

    intent: Intent
    slots: SlotValues = Field(default_factory=SlotValues)
    confidence: float = Field(ge=0.0, le=1.0)
    rationale: str = Field(default="", max_length=400)

    @field_validator("intent", mode="before")
    @classmethod
    def parse_intent_enum(cls, value: Any) -> Intent:
        if isinstance(value, Intent):
            return value
        if isinstance(value, str):
            return Intent(value)
        raise ValueError("intent must be a known string enum value")


class ProposedToolCall(BaseModel):
    """An ordered proposal only. The Supervisor never executes this call."""

    model_config = ConfigDict(extra="forbid", strict=True)

    execution_order: int = Field(ge=1, le=8)
    tool: str = Field(min_length=1, max_length=64)
    phase: Literal["read", "write"]
    arguments: dict[str, str]
    purpose: str = Field(max_length=160)
    requires_user_confirmation: bool = False
    preconditions: list[str] = Field(default_factory=list, max_length=8)


class SupervisorPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str
    intent: Intent
    status: PlanStatus
    confidence: float
    slots: SlotValues
    required_fields: list[str]
    missing_fields: list[str]
    clarification_questions: list[str]
    proposed_tool_calls: list[ProposedToolCall]
    requires_confirmation_before_mutation: bool
    unsupported_constraints: list[str]
    explanation: str
    adapter: str

    def to_public_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json")
