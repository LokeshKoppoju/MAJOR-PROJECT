from application.orchestration.contracts import TaskRequest
from application.orchestration.gateway_tools import adaptive_booking_proposal


def _prepare_factory(*, slots=None, amount=45.0):
    calls = []
    slots = slots if slots is not None else [{"slot_code": "A-01", "estimated_amount": amount}]

    def prepare(user, tool, args, **kwargs):
        calls.append((tool, dict(args), dict(kwargs)))
        if tool == "get_facility":
            return {"status": "EXECUTED", "tool": tool, "result": {
                "parking_id": args["parking_id"], "name": "Selected facility",
                "vehicle_type_codes": ["CAR"],
            }}
        if tool in {"get_available_slots", "get_available_slots_filtered"}:
            return {"status": "EXECUTED", "tool": tool, "result": {"slots": slots}}
        if tool == "create_hold":
            return {"status": "AWAITING_CONFIRMATION", "tool": tool,
                    "receipt": "signed-receipt", "preview": {"slot": slots[0]},
                    "expires_in_seconds": 120}
        raise AssertionError(tool)

    return prepare, calls


def test_adaptive_supervisor_prepares_hold_but_never_commits(monkeypatch):
    monkeypatch.setenv("GEMMA_MODE", "deterministic_test")
    prepare, calls = _prepare_factory()
    request = TaskRequest(
        intent="book", facility_id="PARK-101", vehicle_type="CAR",
        start_time="2026-12-30T18:00:00+05:30", end_time="2026-12-30T20:00:00+05:30",
        features=("COVERED",), vehicle_id="vehicle-1", slot_code="A-01",
        budget_minor=5000,
    )
    outcome = adaptive_booking_proposal({"id": "user-1"}, "run-1", prepare, request)

    assert outcome["status"] == "AWAITING_APPROVAL"
    assert outcome["proposal"]["receipt"] == "signed-receipt"
    assert [call[0] for call in calls] == [
        "get_facility", "get_available_slots_filtered",
        "get_available_slots_filtered", "create_hold",
    ]
    assert outcome["task_graph"]["planner_mode"] == "deterministic_test"
    assert outcome["lifecycle"]["customer_approval_required"] is True
    assert outcome["lifecycle"]["model_cannot_authorize_writes"] is True
    assert calls[-1][2]["required_features"] == ["COVERED"]
    assert calls[-1][2]["max_budget_minor"] == 5000
    assert "confirm_booking" not in [call[0] for call in calls]


def test_adaptive_supervisor_refuses_slot_outside_authoritative_availability(monkeypatch):
    monkeypatch.setenv("GEMMA_MODE", "deterministic_test")
    prepare, calls = _prepare_factory(slots=[])
    request = TaskRequest(
        intent="book", facility_id="PARK-101", vehicle_type="CAR",
        start_time="2026-12-30T18:00:00+05:30", end_time="2026-12-30T20:00:00+05:30",
        vehicle_id="vehicle-1", slot_code="A-01",
    )
    outcome = adaptive_booking_proposal({"id": "user-1"}, "run-1", prepare, request)

    assert outcome["status"] == "NO_AVAILABILITY"
    assert "create_hold" not in [call[0] for call in calls]


def test_adaptive_supervisor_enforces_budget_before_creating_approval(monkeypatch):
    monkeypatch.setenv("GEMMA_MODE", "deterministic_test")
    prepare, calls = _prepare_factory(amount=75.0)
    request = TaskRequest(
        intent="book", facility_id="PARK-101", vehicle_type="CAR",
        start_time="2026-12-30T18:00:00+05:30", end_time="2026-12-30T20:00:00+05:30",
        vehicle_id="vehicle-1", slot_code="A-01", budget_minor=5000,
    )
    outcome = adaptive_booking_proposal({"id": "user-1"}, "run-1", prepare, request)

    assert outcome["status"] == "FAILED"
    assert "budget" in str(outcome.get("reason", "")).lower() or outcome.get("reason") == "UNAVAILABLE"
    assert "create_hold" not in [call[0] for call in calls]
