import pytest

from application.orchestration.contracts import TaskRequest
from application.orchestration.model import task_planner
from application.orchestration.task_graph import validate_task_graph
from research_http.adaptive import validate_plan
from research_http.contracts import Requirements
from research_http.models import ModelError


def test_lara_and_research_harness_use_one_shared_graph_contract():
    plan = {
        "tasks": [
            {"agent": "location", "after": []},
            {"agent": "availability", "after": ["location"]},
            {"agent": "recommendation", "after": ["availability"]},
            {"agent": "verification", "after": ["recommendation"]},
            {"agent": "booking", "after": ["verification"]},
        ],
        "source": "search", "fanout": 6,
    }
    production = validate_task_graph(plan, intent="book", facility_known=True, planner_mode="test")
    research = validate_plan(plan, Requirements(intent="book", facility_id="PARK-101"))
    assert list(production.order) == research["order"]
    assert production.fanout == research["fanout"] == 6


def test_shared_graph_rejects_unknown_agent_cycle_and_missing_booking_dependency():
    invalid = [
        {"tasks": [{"agent": "shell", "after": []}], "source": "search", "fanout": 2},
        {"tasks": [{"agent": "discovery", "after": ["availability"]},
                    {"agent": "availability", "after": ["discovery"]},
                    {"agent": "recommendation", "after": ["availability"]}],
         "source": "search", "fanout": 2},
        {"tasks": [{"agent": "location", "after": []},
                    {"agent": "availability", "after": ["location"]},
                    {"agent": "recommendation", "after": ["availability"]},
                    {"agent": "booking", "after": []}],
         "source": "search", "fanout": 2},
    ]
    for plan in invalid:
        with pytest.raises(ValueError):
            validate_task_graph(plan, intent="book", facility_known=plan["tasks"][0]["agent"] == "location")


def test_application_planner_is_explicitly_deterministic_without_gemma(monkeypatch):
    monkeypatch.setenv("GEMMA_MODE", "deterministic_test")
    graph = task_planner()(TaskRequest(intent="book", facility_id="PARK-101"))
    assert graph.planner_mode == "deterministic_test"
    assert list(graph.order) == ["location", "availability", "recommendation", "verification", "booking"]


def test_research_wrapper_maps_invalid_graph_to_model_error():
    req = Requirements(intent="book")
    with pytest.raises(ModelError):
        validate_plan({"tasks": [], "source": "search", "fanout": 3}, req)


def test_live_planner_contract_includes_deferred_payment_marker(monkeypatch):
    import application.orchestration.model as planner_module

    class FakeConnection:
        def complete(self, payload, timeout):
            system = payload["messages"][0]["content"]
            assert "DEFERRED lifecycle marker" in system
            return {"choices": [{"message": {"content": (
                '{"tasks":['
                '{"agent":"discovery","after":[]},'
                '{"agent":"availability","after":["discovery"]},'
                '{"agent":"recommendation","after":["availability"]},'
                '{"agent":"verification","after":["recommendation"]},'
                '{"agent":"booking","after":["verification"]},'
                '{"agent":"payment","after":["booking"]}],'
                '"source":"search","fanout":3}'
            )}}]}

    monkeypatch.setenv("GEMMA_MODE", "local")
    monkeypatch.setattr(planner_module, "LIVE_MODES", {"local"})
    monkeypatch.setattr(planner_module, "live_model_config", lambda *_: type("Cfg", (), {"model":"fake", "timeout":1})())
    monkeypatch.setattr(planner_module, "connection", FakeConnection())
    graph = planner_module.task_planner()(TaskRequest(intent="book_and_pay", destination="Ameerpet"))
    assert list(graph.order) == ["discovery", "availability", "recommendation", "verification", "booking", "payment"]
