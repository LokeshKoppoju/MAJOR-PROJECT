"""Versioned, bounded data-only contracts for independent discovery workers."""

from typing import Literal
from pydantic import BaseModel, ConfigDict, Field

Role = Literal[
    "supervisor",
    "search",
    "availability",
    "recommendation",
    "booking",
    "payment",
    "operations",
    "support",
    "monitoring",
]


class SearchInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    origin: str = Field(min_length=1, max_length=512)
    start_time: str = Field(max_length=80)
    end_time: str = Field(max_length=80)
    vehicle_type: str = Field(max_length=32)
    features: str | None = Field(default=None, max_length=512)


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    action: Literal[
        "delegate_discovery",
        "search",
        "check_availability",
        "rank",
        "recheck",
        "finish",
        "delegate_service",
        "review_hold",
        "review_cancellation",
        "review_payment",
        "inspect_directory",
        "inspect_inventory",
        "inspect_booking",
        "inspect_slot",
        "inspect_interval",
        "inspect_tickets",
        "inspect_workers",
        "inspect_platform",
        "inspect_payment",
        "handoff",
        "plan_verify",
        "plan_retry",
        "plan_finish",
    ]
    ids: list[str] = Field(default_factory=list, max_length=20)
    rationale: str = Field(max_length=400)


REGISTRY = {
    "supervisor": (
        "2.0",
        "For a single service request, delegate_service to its assigned role or handoff. For discovery, coordinate a safe objective. Delegate search, availability and recommendation in order; after results, finish. Never perform writes.",
        ("delegate_discovery", "finish", "delegate_service", "handoff",
         "plan_verify", "plan_retry", "plan_finish"),
    ),
    "search": (
        "1.0",
        "Select the registered Network search operation for the validated interval and features. Do not modify the search constraints or invent facilities.",
        ("search", "inspect_directory", "inspect_inventory"),
    ),
    "availability": (
        "1.0",
        "Select candidate facility IDs for live PMS interval verification. All required candidates must be checked; use only supplied IDs. Never infer availability from text.",
        ("check_availability",),
    ),
    "recommendation": (
        "1.0",
        "Order only verified, available facilities by the supplied price, distance and preferences. External occupancy forecasts are uncertain, use them only as context. Return their IDs in preference order; omit unsuitable ones. If recheck_allowed is true, you may instead request a single recheck of selected candidate IDs. Do not invent facts.",
        ("rank", "recheck"),
    ),
}

# The task names designate read/preview capabilities only. The gateway retains
# the binding from this single goal to actual authenticated arguments.
GOALS = {
    "list_facilities": ("search", "inspect_directory"),
    "facility_inventory": ("search", "inspect_inventory"),
    "create_hold": ("booking", "review_hold"),
    "cancel_booking": ("booking", "review_cancellation"),
    "confirm_booking": ("payment", "review_payment"),
    "get_booking": ("operations", "inspect_booking"),
    "get_slot_status": ("operations", "inspect_slot"),
    "get_available_slots": ("operations", "inspect_interval"),
    "get_available_slots_filtered": ("operations", "inspect_interval"),
    "support_summary": ("support", "inspect_tickets"),
    "worker_health": ("monitoring", "inspect_workers"),
    "platform_health": ("monitoring", "inspect_platform"),
    "inspect_payment": ("payment", "inspect_payment"),
}


class ServiceGoal(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    operation: Literal[
        "create_hold",
        "cancel_booking",
        "confirm_booking",
        "get_booking",
        "get_slot_status",
        "get_available_slots",
        "get_available_slots_filtered",
        "support_summary",
        "worker_health",
        "platform_health",
        "inspect_payment",
        "list_facilities",
        "facility_inventory",
    ]
    gateway_run_id: str = Field(min_length=1, max_length=80)
    conversation_id: str | None = Field(default=None, max_length=80)


class Envelope(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    schema_version: Literal["2"] = "2"
    message_id: str
    task_id: str
    parent_task_id: str
    correlation_id: str
    causation_id: str
    sender: str
    recipient: Role
    timestamp: str
    payload: Literal["fetch_bound_task"] = "fetch_bound_task"


REGISTRY.update(
    {
        "booking": (
            "2.0",
            "Inspect the selected interval or cancellation through the bound preview. Request a fresh review or handoff if the proposal is unsafe. Never commit.",
            ("review_hold", "review_cancellation", "handoff"),
        ),
        "payment": (
            "2.0",
            "Review a held reservation for the configured payment mode (sandbox or provider checkout), or inspect a customer's own payment status. Select only the requested read/review action. Never charge, confirm settlement or issue credentials.",
            ("review_payment", "inspect_payment", "handoff"),
        ),
        "operations": (
            "2.0",
            "Select the requested read-only PMS booking, slot status or interval inspection. Handoff if ambiguous. Never authorize access.",
            ("inspect_booking", "inspect_slot", "inspect_interval", "handoff"),
        ),
        "support": (
            "2.0",
            "Request a count of this customer’s own tickets or handoff. Do not disclose or write ticket contents.",
            ("inspect_tickets", "handoff"),
        ),
        "monitoring": (
            "2.0",
            "Inspect worker liveness, failed task totals and bounded service readiness for the operator or handoff. Do not change worker state.",
            ("inspect_workers", "inspect_platform", "handoff"),
        ),
    }
)
