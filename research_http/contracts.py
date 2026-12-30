"""Typed contracts shared by all three architectures."""
import dataclasses
import time


@dataclasses.dataclass
class Requirements:
    intent: str                          # discover | compare | book | book_and_pay
    vehicle_type: str = 'CAR'
    destination: str | None = None
    facility_id: str | None = None       # set when the customer already knows the facility
    features: tuple = ()
    preference: str = 'nearest'          # nearest | cheapest
    radius_km: float = 6.0
    start_at: str = ''
    end_at: str = ''
    consent: bool = False                # the customer approved booking / sandbox payment
    version: int = 1                     # increases when the customer changes their mind


@dataclasses.dataclass
class Budget:
    max_model_calls: int = 14
    max_tool_calls: int = 60
    max_agent_calls: int = 30
    max_retries: int = 1                 # transport retries for read tools, same for every architecture
    max_seconds: float = 90.0
    max_parallel: int = 4


@dataclasses.dataclass
class AgentResult:
    task_id: str
    agent: str
    status: str                          # ok | failed
    result: dict
    evidence: list                       # ids of the tool calls that support the result
    requirements_version: int
    timestamp: float = dataclasses.field(default_factory=time.time)
    error: str | None = None             # failure class: transient | conflict | gone | rejected | budget | invalid


def outcome(status, parking_id=None, slot_code=None, reservation_id=None):
    """status: RECOMMENDED | HELD | PAID | NO_AVAILABILITY | UNCERTAIN | FAILED"""
    return {'status': status, 'parking_id': parking_id, 'slot_code': slot_code, 'reservation_id': reservation_id}
