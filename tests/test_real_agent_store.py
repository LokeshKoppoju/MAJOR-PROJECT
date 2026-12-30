import os, time
import pytest
from sqlalchemy import select
from application.agent_platform.store import Store, inbox, outbox, decode, tasks
from application.agent_platform.gateway import specialist
from test_distributed_agents import workers


@pytest.mark.skipif(
    not os.getenv("PF_ISOLATED_POSTGRES"),
    reason="Run scripts.isolated_agent_test with an isolated database",
)
def test_redis_delivery_and_idempotency(workers):
    store, _, _, _ = workers
    assert store.bus and store.engine.dialect.name == "postgresql"
    assert specialist(
        {"id": "test-operator", "role": "operator"},
        "monitor",
        "worker_health",
        lambda: {"ok": True},
        store=store,
    ) == {"ok": True}
    with store.engine.connect() as c:
        accepted = list(c.execute(select(inbox)).mappings())
        published = list(c.execute(select(outbox)).mappings())
    roles = {
        r["role"]
        for r in published
        if r["published"] and any(a["task"] == r["id"] for a in accepted)
    }
    assert {"supervisor", "monitoring"} <= roles
    entry = published[-1]
    body = decode(entry["body"])
    assert store.receive(entry["role"], "retry", body) is None
    with pytest.raises(ValueError):
        store.receive(entry["role"], "intruder", {**body, "sender": "unbound"})
    assert store.one(tasks, entry["id"])["attempt"] == 1
    assert store.bus.xlen("parkflow:agents:monitoring") >= 1
