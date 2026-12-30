"""Phase 2: platform-owned vehicles, cross-facility overlap, service identity, live routes.

Uses the two real PMS services from the test stack; the gateway runs in-process
with its own database.
"""
import datetime as dt
import json
import secrets

import httpx
import pytest
from fastapi.testclient import TestClient

from application import main, route_registry, service_identity, vehicles

PASSWORD = 'architecture-test-password'


def interval(hours, minutes=40):
    start = dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=hours)
    return start.isoformat(), (start + dt.timedelta(minutes=minutes)).isoformat()


@pytest.fixture
def customer(tmp_path, monkeypatch):
    stack = json.loads(open('runtime_data/integration/test-env.json').read())
    monkeypatch.setattr(main, 'DB', tmp_path / 'gateway.sqlite')
    monkeypatch.setattr(main, 'APP_SECRET', stack['APP_CONFIRMATION_SECRET'])
    for key, value in stack.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv('PARKFLOW_DIRECTORY_SYNC', 'false')
    monkeypatch.setenv('APP_ENV', 'development')
    monkeypatch.setenv('ENABLE_DEV_AUTH', 'true')
    with TestClient(main.app) as client:
        email = secrets.token_hex(6) + '@test.invalid'
        assert client.post('/api/register', json={'email': email, 'password': PASSWORD}).status_code == 200
        login = client.post('/api/login', json={'email': email, 'password': PASSWORD})
        client.headers['X-CSRF-Token'] = login.json()['csrf_token']
        yield client


def add_vehicle(client):
    plate = 'P2' + secrets.token_hex(4).upper()
    response = client.post('/api/vehicles', json={'plate_number': plate})
    assert response.status_code == 200, response.text
    return response.json()


def review(client, vehicle_id, facility, window):
    slots = client.get('/api/availability', params={
        'start_at': window[0], 'end_at': window[1], 'parking_id': facility}).json()['slots']
    assert slots, 'test stack has no free bay for this window'
    return client.post('/api/bookings/review', json={
        'vehicle_id': vehicle_id, 'slot_code': slots[0]['slot_code'], 'start_at': window[0],
        'end_at': window[1], 'parking_id': facility})


def hold(client, response):
    assert response.status_code == 200, response.text
    return client.post('/api/bookings/confirm', json={'receipt': response.json()['receipt']})


def test_vehicles_do_not_depend_on_any_facility(customer, monkeypatch):
    vehicle = add_vehicle(customer)
    monkeypatch.setattr(main, 'PMS_ROUTES', {'PARK-001': 'http://127.0.0.1:9'})  # nothing listens
    assert [v['vehicle_id'] for v in customer.get('/api/vehicles').json()['vehicles']] == [vehicle['vehicle_id']]
    assert add_vehicle(customer)['active'] is True


def test_overlapping_bookings_across_facilities_are_refused(customer):
    vehicle = add_vehicle(customer)['vehicle_id']
    window = interval(30)
    # Both previews are approved before either hold exists: the commit must still refuse one.
    first, second = review(customer, vehicle, 'PARK-001', window), review(customer, vehicle, 'PARK-002', window)
    assert second.status_code == 200, second.text
    held = hold(customer, first)
    assert held.status_code == 200, held.text
    refused = hold(customer, second)
    assert refused.status_code == 409 and 'overlaps' in refused.text
    assert review(customer, vehicle, 'PARK-002', window).status_code == 409
    later = hold(customer, review(customer, vehicle, 'PARK-002', interval(33)))
    assert later.status_code == 200, later.text
    # Cancelling frees the interval for the other facility.
    rid = held.json()['reservation_id']
    cancel = customer.post(f'/api/bookings/{rid}/cancel/review')
    assert customer.post(f'/api/bookings/{rid}/cancel', json={'receipt': cancel.json()['receipt']}).status_code == 200
    again = hold(customer, review(customer, vehicle, 'PARK-002', window))
    assert again.status_code == 200, again.text


def test_bookings_made_before_the_claim_ledger_are_respected(customer):
    vehicle = add_vehicle(customer)['vehicle_id']
    window = interval(36)
    assert hold(customer, review(customer, vehicle, 'PARK-001', window)).status_code == 200
    with vehicles.connect() as db:  # as if the booking predates this version
        db.execute('DELETE FROM vehicle_claims')
        db.execute('DELETE FROM vehicle_claim_backfills')
    assert review(customer, vehicle, 'PARK-002', window).status_code == 409


def test_pms_accepts_only_its_own_short_lived_gateway_identity(customer, monkeypatch):
    import os
    secret = os.getenv('PARKFLOW_SERVICE_SECRET')
    assert secret, 'the test stack must configure service identity'
    base = 'http://127.0.0.1:8001'

    def call(token):
        return httpx.get(base + '/vehicles', headers={'Authorization': 'Bearer ' + token},
                         trust_env=False).status_code

    assert call(service_identity.token(secret, 'PARK-001', 'someone', 'CUSTOMER', method='GET', path='/vehicles')) == 200
    assert call(service_identity.token(secret, 'PARK-002', 'someone', 'CUSTOMER', method='GET', path='/vehicles')) == 401
    assert call(service_identity.token('x' * 48, 'PARK-001', 'someone', 'CUSTOMER', method='GET', path='/vehicles')) == 401
    assert call(service_identity.token(secret, 'PARK-001', 'someone', 'ADMIN', method='GET', path='/vehicles')) == 401
    monkeypatch.setattr(service_identity, 'LIFETIME_SECONDS', -1)
    assert call(service_identity.token(secret, 'PARK-001', 'someone', 'CUSTOMER', method='GET', path='/vehicles')) == 401
    monkeypatch.setattr(service_identity, 'LIFETIME_SECONDS', 60)
    # With the gateway identity, no development token endpoint is needed.
    monkeypatch.setenv('APP_ENV', 'production')
    monkeypatch.delenv('PMS_IDENTITY_BRIDGE_TOKEN')
    user = {'id': 'production-check', 'role': 'customer'}
    assert main.pms_call(user, 'GET', '/vehicles') == {'vehicles': []}


def test_new_routes_are_loaded_while_running_and_bad_files_ignored(tmp_path, monkeypatch):
    before = dict(main.PMS_ROUTES)
    monkeypatch.setattr(main, 'PMS_ROUTES', dict(before))
    monkeypatch.setattr(main, 'GATE_ROUTES', dict(main.GATE_ROUTES))
    path = tmp_path / 'routes.json'
    monkeypatch.setenv('PARKFLOW_ROUTE_REGISTRY', str(path))
    gates = {name: {'parking_id': pid, 'direction': way} for name, (pid, way) in main.GATE_ROUTES.items()}
    path.write_text(json.dumps({'routes': {**before, 'PARK-099': 'http://127.0.0.1:8199'}, 'gates': gates}))
    assert route_registry.refresh(main) is True and 'PARK-099' in main.PMS_ROUTES
    path.write_text(json.dumps({'routes': {'PARK-001': 'http://attacker.example:80'}, 'gates': {}}))
    assert route_registry.refresh(main) is False and 'PARK-099' in main.PMS_ROUTES


def test_chat_search_runs_the_adaptive_supervisor_against_real_services(customer, monkeypatch):
    monkeypatch.setenv('PARKFLOW_ORCHESTRATOR', 'adaptive')
    monkeypatch.setenv('GEMMA_MODE', 'deterministic_test')
    add_vehicle(customer)
    conversation = customer.get('/api/assistant/chat').json()['conversation_id']
    response = customer.post('/api/assistant/chat', json={
        'conversation_id': conversation,
        'text': 'Find parking near Central Metro tomorrow at 6 PM for two hours for my car'})
    assert response.status_code == 200, response.text
    assert response.json()['status'] == 'AWAITING_SELECTION' and response.json()['cards'], response.text
    with main.dbconn() as db:
        tables = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        recorded = any(db.execute(f"SELECT 1 FROM {t} WHERE " + ' OR '.join(
            f"CAST({c[1]} AS TEXT)='ADAPTIVE_DISCOVERY_COMPLETED'" for c in db.execute(f'PRAGMA table_info({t})'))
        ).fetchone() for t in tables)
    assert recorded, 'the adaptive engine did not run'
