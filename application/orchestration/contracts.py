"""Typed task, result and budget contracts for adaptive orchestration."""
from __future__ import annotations

import time
import uuid
from dataclasses import asdict, dataclass, field


@dataclass(frozen=True)
class TaskRequest:
    """Structured requirements, as handed over by Lara."""

    intent: str = "discover"            # discover | book
    destination: str | None = None
    facility_id: str | None = None      # the customer already named a facility
    vehicle_type: str = "CAR"
    start_time: str = ""
    end_time: str = ""
    features: tuple[str, ...] = ()
    preferred_features: tuple[str, ...] = ()
    budget_minor: int | None = None
    preferred_price_min_minor: int | None = None
    preferred_price_max_minor: int | None = None
    max_distance_meters: int | None = None
    preference: str = "closest"         # closest | cheapest | balanced
    vehicle_id: str | None = None
    slot_code: str | None = None


@dataclass
class AgentResult:
    task_id: str
    agent_id: str
    status: str                          # OK | FAILED
    result: object = None
    evidence: dict = field(default_factory=dict)
    timestamp: float = field(default_factory=time.time)
    error: dict | None = None

    def as_dict(self):
        return asdict(self)


@dataclass
class Budget:
    max_tool_calls: int = 40
    max_model_calls: int = 6
    max_attempts: int = 2                # per read step
    max_seconds: float = 30.0
    step_timeout: float = 5.0
    max_parallel: int = 4


@dataclass(frozen=True)
class Features:
    """Switches used only by ablation experiments. Production uses the defaults.

    Safety rules (eligibility, approval, idempotency, no blind write retry) are
    enforced by the executor and PMS and cannot be switched off here.
    """

    replanning: bool = True
    validation: bool = True
    recovery: bool = True
    parallel: bool = True


class ToolError(Exception):
    """A tool failure with a class the Supervisor can act on."""

    TRANSIENT = "TRANSIENT"       # timeout or 5xx: a read may be retried
    UNAVAILABLE = "UNAVAILABLE"   # not eligible or not found: exclude
    CONFLICT = "CONFLICT"         # state changed: recheck
    UNCERTAIN = "UNCERTAIN"       # a write may have happened: verify, never repeat

    def __init__(self, kind, message=""):
        super().__init__(message or kind)
        self.kind = kind


def new_id():
    return uuid.uuid4().hex[:12]
