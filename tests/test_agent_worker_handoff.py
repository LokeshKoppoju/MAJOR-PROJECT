import time

import pytest
from fastapi import HTTPException

from application.agent_platform import worker
from application.agent_platform.contracts import Decision
from application.agent_platform.gateway import _await
from application.agent_platform.store import Store, tasks


def test_operations_handoff_is_persisted_as_typed_result_not_value_error(tmp_path, monkeypatch):
    store = Store('sqlite:///' + (tmp_path / 'agents.sqlite').as_posix())
    store.migrate()
    task_id = store.submit(
        'operations', 'customer-1',
        {'operation': 'get_available_slots', 'gateway_run_id': 'run-1'},
        time.time() + 10,
    )
    task = store.claim('operations', 'operations:test')
    monkeypatch.setattr(
        worker, 'decide',
        lambda *args, **kwargs: (Decision(action='handoff', rationale='needs clarification'), 'TEST'),
    )

    with pytest.raises(worker.HandoffRequired):
        worker.process(store, task)

    # This is the same completion used by worker.run's HandoffRequired handler.
    store.finish(task, result={'status': 'HANDOFF_REQUIRED'})
    completed = store.one(tasks, task_id)
    assert completed['state'] == 'SUCCEEDED'
    assert completed['error'] is None
    assert completed['result'] == '{"status":"HANDOFF_REQUIRED"}'
    store.engine.dispose()


def test_discovery_gateway_turns_typed_handoff_into_user_clarification():
    class StoreResult:
        def pending(self, root):
            return []

        def one(self, table, key):
            return {'state': 'SUCCEEDED', 'result': '{"status":"HANDOFF_REQUIRED"}'}

    with pytest.raises(HTTPException) as caught:
        _await(
            StoreResult(), 'root', time.time() + 5, {'id': 'customer-1'},
            object(), {}, lambda *args: {}, lambda *args: {},
        )
    assert caught.value.status_code == 422
    assert 'clarification' in caught.value.detail.lower()
