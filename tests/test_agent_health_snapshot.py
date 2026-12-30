from application.agent_platform.store import Store, tasks, workers, dead
from sqlalchemy import insert
import time


def test_health_snapshot_reports_worker_freshness_and_aggregate_task_state(tmp_path):
    store = Store('sqlite:///' + (tmp_path / 'agents.sqlite').as_posix())
    store.migrate()
    now = time.time()
    with store.engine.begin() as connection:
        connection.execute(insert(workers), [
            {'id': 'search-1', 'role': 'search', 'seen': now},
            {'id': 'payment-1', 'role': 'payment', 'seen': now - 60},
        ])
        connection.execute(insert(tasks), [
            {'id': 't1', 'root': 'r1', 'role': 'search', 'actor': 'customer', 'payload': '{}',
             'state': 'QUEUED', 'created': now, 'deadline': now + 30, 'lease': 0, 'attempt': 0},
            {'id': 't2', 'root': 'r2', 'role': 'payment', 'actor': 'customer', 'payload': '{}',
             'state': 'FAILED', 'created': now, 'deadline': now + 30, 'lease': 0, 'attempt': 1},
        ])
        connection.execute(insert(dead), [
            {'id': 'd1', 'role': 'payment', 'at': now - 10, 'reason': 'timeout'},
        ])
    snapshot = store.health_snapshot(freshness_seconds=15, now=now)
    assert snapshot['workers_by_role']['search']['status'] == 'ONLINE'
    assert snapshot['workers_by_role']['payment']['status'] == 'STALE'
    assert snapshot['tasks_by_state'] == {'FAILED': 1, 'QUEUED': 1}
    assert snapshot['recent_dead_letters_15m'] == 1
    assert snapshot['tasks_by_state_15m'] == {'FAILED': 1, 'QUEUED': 1}
    store.engine.dispose()
