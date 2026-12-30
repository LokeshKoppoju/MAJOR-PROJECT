"""Phase 3: the Supervisor plans, re-plans and recovers within fixed limits.

Real worker processes and the durable task store; the model is an HTTP fixture,
so this verifies the mechanics, not the quality of a live model's decisions.
"""
import pytest
from fastapi import HTTPException

from application.agent_handoffs import Handoff
from application.agent_platform import planning
from application.agent_platform.gateway import collaborate
from test_distributed_agents import ARGS, rank, workers  # noqa: F401


def facilities(count):
    return [f'PARK-{n:03d}' for n in range(1, count + 1)]


def scenario(ids, calls, *, empty=(), fail_times=None):
    failures = dict(fail_times or {})

    def prepare(user, tool, args, run_id=None):
        calls.append((tool, args.get('parking_id')))
        if tool == 'search_parking':
            result = {'source': 'parking_network_http_pms', 'results': [
                {'parking_id': pid, 'vehicle_type_codes': ['CAR'], 'distance_meters': 1000 + i,
                 'availability': {'status': 'AVAILABLE', 'freshness': 'FRESH', 'available_slot_count': 1},
                 'price_estimate': {'estimated_total_minor': 5000, 'freshness': 'FRESH', 'currency': 'INR'}}
                for i, pid in enumerate(ids)]}
        else:
            pid = args['parking_id']
            if failures.get(pid, 0) > 0:
                failures[pid] -= 1
                raise HTTPException(503, 'Facility PMS unavailable')
            result = {'slots': [] if pid in empty else [{'slot_code': 'A01'}]}
        return {'status': 'EXECUTED', 'tool': tool, 'result': result}

    return prepare


def keep_all(data, vehicle, radius, features):
    return data


def discover(store, ids, monkeypatch, **options):
    monkeypatch.setenv('AGENT_ORCHESTRATION', 'dynamic')
    calls = []
    response = collaborate({'id': 'actor-A'}, 'run', Handoff.for_tool('search_parking', ARGS),
                           scenario(ids, calls, **options), keep_all, store=store, timeout=30)
    trace = store.trace(response['distributed_root'])
    roles = [e['role'] for e in trace if e['event'] == 'TASK_SUCCEEDED']
    found = [r['parking_id'] for r in response['result']['results']]
    return found, calls, roles, response


def test_one_failing_facility_is_retried_instead_of_failing_the_request(workers, monkeypatch):
    store = workers[0]
    found, calls, roles, _ = discover(store, facilities(2), monkeypatch, fail_times={'PARK-002': 1})
    assert sorted(found) == facilities(2)
    assert calls.count(('get_available_slots', 'PARK-002')) == 2
    assert roles.count('availability') == 2


def test_a_dead_facility_is_reported_and_never_presented(workers, monkeypatch):
    store = workers[0]
    found, calls, _, response = discover(store, facilities(2), monkeypatch, fail_times={'PARK-002': 99})
    assert found == ['PARK-001']
    assert calls.count(('get_available_slots', 'PARK-002')) == planning.MAX_ATTEMPTS
    assert response['result']['orchestration']['unverified_facilities'] == ['PARK-002']
    assert response['result']['orchestration']['ranking'] == 'not_needed'
    assert 'PMS_VERIFICATION_INCOMPLETE' in response['result']['warnings']


def test_recommendation_agent_is_not_used_when_nothing_is_available(workers, monkeypatch):
    store = workers[0]
    found, _, roles, _ = discover(store, facilities(2), monkeypatch, empty=facilities(2))
    assert found == [] and 'recommendation' not in roles


def test_nothing_verifiable_is_an_error_not_an_empty_answer(workers, monkeypatch):
    store = workers[0]
    with pytest.raises(HTTPException) as error:
        discover(store, facilities(2), monkeypatch, fail_times={p: 99 for p in facilities(2)})
    assert error.value.status_code == 503


def test_large_result_sets_are_verified_in_batches(workers, monkeypatch):
    store = workers[0]
    found, calls, roles, _ = discover(store, facilities(6), monkeypatch)
    assert sorted(found) == facilities(6)
    assert roles.count('availability') == 2 and len(calls) == 7


def test_guards_bound_every_plan():
    ids = facilities(6)
    assert planning.legal_steps(ids, {}, {}, set(), 0) == [planning.VERIFY]
    checked = {pid: 1 for pid in ids[:4]}
    assert planning.FINISH not in planning.legal_steps(ids, checked, dict.fromkeys(ids[:2]), set(), 1)
    assert planning.legal_steps(ids, checked, dict.fromkeys(ids[:3]), set(), 1) == [planning.VERIFY, planning.FINISH]
    assert planning.legal_steps(ids, {p: 2 for p in ids}, {}, set(ids), 2) == [planning.FINISH]
    assert planning.legal_steps(ids, {}, {}, set(), planning.MAX_STEPS) == [planning.FINISH]
