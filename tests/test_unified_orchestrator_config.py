from fastapi import HTTPException
import pytest

from application.agent_platform.gateway import orchestration_mode
from application.agent_runtime import AGENTS, TO_AGENT
from application.agent_platform.contracts import GOALS


def test_public_adaptive_flag_enables_dynamic_task_graph():
    assert orchestration_mode({"PARKFLOW_ORCHESTRATOR": "adaptive", "AGENT_ORCHESTRATION": "fixed"}) == "dynamic"


def test_public_fixed_flag_overrides_legacy_dynamic_flag():
    assert orchestration_mode({"PARKFLOW_ORCHESTRATOR": "fixed", "AGENT_ORCHESTRATION": "dynamic"}) == "fixed"


def test_legacy_dynamic_flag_remains_supported():
    assert orchestration_mode({"AGENT_ORCHESTRATION": "dynamic"}) == "dynamic"


def test_invalid_public_mode_is_rejected():
    with pytest.raises(HTTPException):
        orchestration_mode({"PARKFLOW_ORCHESTRATOR": "random"})


def test_agent_responsibilities_and_worker_contracts_are_wired():
    assert TO_AGENT["get_booking"] == "operations"
    assert TO_AGENT["support_summary"] == "support"
    assert TO_AGENT["worker_health"] == "monitoring"
    assert TO_AGENT["platform_health"] == "monitoring"
    assert TO_AGENT["inspect_payment"] == "payment"
    assert TO_AGENT["get_slot_status"] == "operations"
    assert TO_AGENT["get_available_slots"] == "operations"
    assert TO_AGENT["confirm_booking"] == "payment"
    assert GOALS["create_hold"][0] == "booking"
    assert "create_hold" in AGENTS["reservation"].tools
    assert "confirm_booking" in AGENTS["payment"].tools
    assert AGENTS["operations"].tools
    assert AGENTS["support"].tools == ("support_summary",)
    assert set(AGENTS["monitoring"].tools) == {"worker_health", "platform_health"}


def test_every_service_goal_action_exists_in_its_worker_contract():
    from application.agent_platform.contracts import Decision, REGISTRY
    actions = set(Decision.model_fields["action"].annotation.__args__)
    for operation, (role, action) in GOALS.items():
        assert action in actions, (operation, role, action)
        assert action in set(REGISTRY[role][2]), (operation, role, action)
