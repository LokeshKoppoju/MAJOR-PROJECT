"""Publication, suspension, capability and directory-sync regressions.

A real agency-style PMS and a real Network run as separate processes; the
gateway runs in-process so each test gets an isolated database. Nothing about
governance or the PMS is mocked. Only the Network address differs.
"""
import datetime as dt
import os
import secrets
import socket
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from application import main, publication

ROOT = Path(__file__).resolve().parents[1]
PMS = ROOT / 'modules/network/Parking_Management_System_NETWORK_TRANSPORT'
NETWORK = ROOT / 'modules/network/Parking_Network_Module_HTTP_TRANSPORT/Parking_Network_Module'
PID, PMS_PORT = 'PARK-013', 8113  # the address seed_network records for PARK-013
PASSWORD = 'publication-test-password'
REASON = {'reason': 'Checked by the test reviewer'}
AGENCY = f'/api/agency/facilities/{PID}'
ADMIN = f'/api/admin/publications/{PID}'


def free(port):
    with socket.socket() as sock:
        sock.settimeout(.2)
        return sock.connect_ex(('127.0.0.1', port)) != 0


def wait(url, process):
    for _ in range(100):
        assert process.poll() is None, 'test service exited during startup'
        try:
            if httpx.get(url, timeout=1, trust_env=False).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(.1)
    raise AssertionError('test service did not start: ' + url)


def sign_in(client, email):
    response = client.post('/api/login', json={'email': email, 'password': PASSWORD})
    assert response.status_code == 200, response.text
    client.headers['X-CSRF-Token'] = response.json()['csrf_token']


class World:
    def __init__(self, agency, operator, customer, network_url):
        self.agency, self.operator, self.customer, self.network_url = agency, operator, customer, network_url

    def listed(self):
        response = httpx.get(self.network_url + '/api/v1/directory?limit=100', trust_env=False, timeout=5)
        return next((row for row in response.json()['results'] if row['parking_id'] == PID), None)

    def add_bay(self, code, features=()):
        response = self.agency.post(AGENCY + '/slots', json={
            'slot_code': code, 'floor': 'G', 'zone': 'A', 'vehicle_type': 'CAR', 'features': list(features)})
        assert response.status_code == 200, response.text

    def publish(self):
        assert self.agency.patch(AGENCY, json={'status': 'OPEN'}).status_code == 200
        response = self.agency.post(AGENCY + '/publication/submit')
        assert response.status_code == 200, response.text
        response = self.operator.post(ADMIN + '/approve', json=REASON)
        assert response.status_code == 200, response.text
        assert response.json()['directory_synced'] is True

    def interval(self, hours=2):
        start = dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=hours)
        return start.isoformat(), (start + dt.timedelta(minutes=30)).isoformat()

    def vehicle(self):
        rows = self.customer.get('/api/vehicles').json()['vehicles']
        return rows[0]['vehicle_id']

    def review(self, code, hours=2):
        start, end = self.interval(hours)
        return self.customer.post('/api/bookings/review', json={
            'vehicle_id': self.vehicle(), 'slot_code': code, 'start_at': start, 'end_at': end, 'parking_id': PID})

    def discovered(self):
        start, end = self.interval()
        response = self.customer.post('/api/discover', json={
            'start_at': start, 'end_at': end, 'latitude': 17.0, 'longitude': 78.0, 'radius_km': 1})
        assert response.status_code == 200, response.text
        return [row['parking_id'] for row in response.json()['results']]


@pytest.fixture
def world(tmp_path, monkeypatch):
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        network_port = sock.getsockname()[1]
    if not free(PMS_PORT):
        pytest.skip(f'port {PMS_PORT} is in use (a local ParkFlow is running)')
    network_url = f'http://127.0.0.1:{network_port}'
    secret = {key: secrets.token_urlsafe(48) for key in (
        'JWT_SECRET', 'DEVICE_API_TOKEN', 'NETWORK_CREDENTIAL_SECRET', 'NETWORK_CREDENTIAL_SECRET_2',
        'APP_CONFIRMATION_SECRET', 'PAC_SIGNING_SECRET', 'NETWORK_ADMIN_TOKEN', 'PMS_IDENTITY_BRIDGE_TOKEN')}
    settings = {**secret, 'APP_ENV': 'development', 'ENABLE_DEV_AUTH': 'true', 'ENABLE_BACKGROUND_WORKER': 'false',
                'APP_DATABASE': str(tmp_path / 'gateway.sqlite'), 'PARKFLOW_HYDERABAD_DEMO': 'true',
                'PMS_ALLOW_INSECURE_HTTP': 'true', 'PMS_ALLOW_LOCAL_DESTINATIONS': 'true',
                'PMS_ADAPTER_MODE': 'http', 'PARKFLOW_ANALYTICS': 'false'}
    for key, value in settings.items():
        monkeypatch.setenv(key, value)
    # No background loop: every directory change below comes from an explicit action.
    monkeypatch.setenv('PARKFLOW_DIRECTORY_SYNC', 'true')
    monkeypatch.setattr(publication, 'start_background_sync', lambda: None)
    monkeypatch.setattr(main, 'DB', tmp_path / 'gateway.sqlite')
    monkeypatch.setattr(main, 'APP_SECRET', secret['APP_CONFIRMATION_SECRET'])
    monkeypatch.setattr(main, 'PMS_ROUTES', {})

    def network_call(method, path, payload=None, admin=False):
        headers = {'Authorization': 'Bearer ' + secret['NETWORK_ADMIN_TOKEN']} if admin else {}
        response = httpx.request(method, network_url + path, json=payload, headers=headers,
                                 timeout=10, trust_env=False)
        if response.status_code >= 400:
            raise main.HTTPException(502, 'Parking Network returned an error')
        return response.json()

    monkeypatch.setattr(main.services, 'network_call', network_call)
    salt = secrets.token_hex(16)
    with closing(main.dbconn()) as db:
        db.execute('INSERT INTO users VALUES (?,?,?,?,?)',
                   ('op', 'operator@test.invalid', salt, main.pwd(PASSWORD, salt), 'operator'))
    processes = []
    with TestClient(main.app) as agency, TestClient(main.app) as operator, TestClient(main.app) as customer:
        # The agency registers and creates its own facility through the public APIs.
        response = agency.post('/api/agency/self-registration', json={
            'name': 'Publication Agency', 'email': 'owner@test.invalid', 'password': PASSWORD,
            'contact_name': 'Owner', 'phone': '+919999999999', 'address': '1 Test Road', 'city': 'Hyderabad',
            'accepted_terms': True})
        assert response.status_code == 201, response.text
        sign_in(agency, 'owner@test.invalid')
        draft = agency.post('/api/agency/facility-drafts', json={
            'name': 'Draft Garage', 'area': 'Test Area', 'road': 'Test Road', 'latitude': 17.0, 'longitude': 78.0,
            'rate': 40, 'city': 'Hyderabad', 'postal_code': '500032', 'facility_type': 'Garage'})
        assert draft.status_code == 200, draft.text
        configured = agency.post(f"/api/agency/facility-drafts/{draft.json()['id']}/configure")
        assert configured.json() == {'parking_id': PID}, configured.text
        main.PMS_ROUTES[PID] = f'http://127.0.0.1:{PMS_PORT}'

        # Provision exactly as scripts/start_services.py does.
        from scripts.facility_registry import configured_facilities
        from scripts.hyderabad_demo import credential
        facility = next(f for f in configured_facilities(settings['APP_DATABASE']) if f.parking_id == PID)
        base = {k: v for k, v in os.environ.items() if not k.startswith(('AGENT_', 'GEMMA_'))}
        pms_env = {**base, 'DATABASE_URL': 'sqlite:///' + str(tmp_path / 'pms.sqlite'), 'FACILITY_ID': PID,
                   'NETWORK_FACILITY_REF': PID, 'NETWORK_CREDENTIAL_ID': 'parkflow-' + PID,
                   'NETWORK_CREDENTIAL_SECRET': credential(facility, os.environ), 'FACILITY_NAME': facility.name,
                   'FACILITY_ADDRESS': facility.address, 'FACILITY_LATITUDE': str(facility.latitude),
                   'FACILITY_LONGITUDE': str(facility.longitude), 'PARKFLOW_DEMO_FACILITY': facility.payload()}
        net_env = {**base, 'DATABASE_URL': 'sqlite:///' + str(tmp_path / 'network.sqlite')}

        def serve(cwd, env, port):
            log = (tmp_path / f'{port}.log').open('wb')
            process = subprocess.Popen([sys.executable, '-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1',
                                        '--port', str(port)], cwd=cwd, env=env, stdout=log, stderr=log)
            processes.append(process)
            wait(f'http://127.0.0.1:{port}/health', process)

        try:
            subprocess.run([sys.executable, '-m', 'scripts.seed_hyderabad'], cwd=PMS, env=pms_env, check=True,
                           timeout=60, capture_output=True)
            subprocess.run([sys.executable, str(ROOT / 'scripts/seed_network.py')], cwd=NETWORK, env=net_env,
                           check=True, timeout=60, capture_output=True)
            serve(PMS, pms_env, PMS_PORT)
            serve(NETWORK, net_env, network_port)
            sign_in(operator, 'operator@test.invalid')
            assert customer.post('/api/register', json={
                'email': 'driver@test.invalid', 'password': PASSWORD}).status_code == 200
            sign_in(customer, 'driver@test.invalid')
            # Vehicles currently live in PARK-001 (a Phase 2 item); point that at this PMS.
            main.PMS_ROUTES['PARK-001'] = main.PMS_ROUTES[PID]
            assert customer.post('/api/vehicles', json={'plate_number': 'TS09AA0001'}).status_code == 200
            for kind, code, floor in (('floor', 'G', ''), ('zone', 'A', 'G')):
                response = agency.put(f'{AGENCY}/structure/{kind}/{code}', params={'floor': floor},
                                      json={'label': code})
                assert response.status_code == 200, response.text
            yield World(agency, operator, customer, network_url)
        finally:
            for process in reversed(processes):
                process.terminate()
                process.wait(timeout=10)


def test_new_facility_is_private_claims_nothing_and_needs_review(world):
    assert world.listed() is None
    assert publication.sync(PID) is True
    assert world.listed() is None
    state = world.agency.get(AGENCY + '/publication').json()
    assert state['state'] == 'DRAFT' and not state['public']
    assert 'Add at least one active bay.' in state['missing']
    assert world.agency.post(AGENCY + '/publication/submit').status_code == 409
    world.add_bay('A01')
    assert world.agency.patch(AGENCY, json={'status': 'OPEN'}).status_code == 200
    # An open, configured facility is still not public or bookable.
    assert world.listed() is None and PID not in world.discovered()
    assert world.review('A01').status_code == 409
    assert world.customer.get('/api/slots', params={'parking_id': PID}).status_code == 404
    assert world.agency.post(AGENCY + '/publication/submit').status_code == 200
    assert world.listed() is None


def test_only_an_operator_can_decide_and_rejection_can_be_resubmitted(world):
    world.add_bay('A01')
    assert world.operator.post(ADMIN + '/approve', json=REASON).status_code == 409  # not submitted
    assert world.agency.post(AGENCY + '/publication/submit').status_code == 200
    assert world.agency.post(ADMIN + '/approve', json=REASON).status_code == 403
    assert world.customer.post(AGENCY + '/publication/submit').status_code == 403
    assert world.operator.post(ADMIN + '/reject', json={'reason': 'x'}).status_code == 422
    assert world.operator.post(ADMIN + '/reject', json=REASON).status_code == 200
    assert world.listed() is None
    assert world.agency.get(AGENCY + '/publication').json()['state'] == 'REJECTED'
    world.publish()
    assert world.listed()['registration_status'] == 'ACTIVE'
    assert world.discovered() == [PID]


def test_directory_capabilities_and_metadata_follow_the_pms(world):
    world.add_bay('A01', ['COVERED'])
    world.publish()
    row = world.listed()
    assert row['vehicle_type_codes'] == ['CAR'] and row['feature_codes'] == ['COVERED']
    world.add_bay('A02', ['EV'])
    assert world.listed()['feature_codes'] == ['COVERED', 'EV_CHARGING']
    assert world.agency.patch(AGENCY + '/slots/A02', json={'operational_status': 'INACTIVE'}).status_code == 200
    assert world.listed()['feature_codes'] == ['COVERED']
    assert world.agency.patch(AGENCY, json={'name': 'Renamed Garage', 'address': '9 New Road, Hyderabad'}
                              ).status_code == 200
    row = world.listed()
    assert (row['name'], row['address']) == ('Renamed Garage', '9 New Road, Hyderabad')
    # Closed every day: the Network must stop offering the facility for any interval.
    assert PID in world.discovered()
    assert world.agency.patch(AGENCY, json={'operating_hours': {}}).status_code == 200
    assert PID not in world.discovered()


def test_facility_suspension_blocks_an_already_reviewed_hold(world):
    world.add_bay('A01')
    world.publish()
    review = world.review('A01')
    assert review.status_code == 200, review.text
    assert world.operator.post(ADMIN + '/suspend', json=REASON).status_code == 200
    assert world.listed() is None and PID not in world.discovered()
    confirm = world.customer.post('/api/bookings/confirm', json={'receipt': review.json()['receipt']})
    assert confirm.status_code == 409, confirm.text
    assert world.review('A01').status_code == 409
    assert world.operator.post(ADMIN + '/reinstate', json=REASON).status_code == 200
    assert world.listed() is not None
    assert world.review('A01').status_code == 200


def test_agency_suspension_blocks_payment_but_not_cancellation(world):
    world.add_bay('A01')
    world.publish()
    hold = world.customer.post('/api/bookings/confirm', json={'receipt': world.review('A01').json()['receipt']})
    assert hold.status_code == 200, hold.text
    rid = hold.json()['reservation_id']
    agency_id = world.operator.get('/api/admin/agencies').json()['agencies'][0]['agency_id']

    def set_status(value):
        response = world.operator.patch(f'/api/admin/agencies/{agency_id}/status',
                                        json={'status': value, **REASON})
        assert response.status_code == 200, response.text

    set_status('SUSPENDED')
    assert world.listed() is None and PID not in world.discovered()
    assert world.review('A01', hours=5).status_code == 409
    assert world.customer.post(f'/api/bookings/{rid}/pay/review').status_code == 409
    names = world.customer.get('/api/customer/bookings').json()['reservations']
    assert names[0]['facility_name'] == 'Draft Garage'
    cancel = world.customer.post(f'/api/bookings/{rid}/cancel/review')
    assert cancel.status_code == 200, cancel.text
    set_status('ACTIVE')
    assert world.listed() is not None


def test_gateway_enforces_suspension_even_if_the_directory_is_stale(world, monkeypatch):
    world.add_bay('A01')
    world.publish()
    monkeypatch.setenv('PARKFLOW_DIRECTORY_SYNC', 'false')
    response = world.operator.post(ADMIN + '/suspend', json=REASON)
    assert response.json()['directory_synced'] is False
    assert world.listed() is not None  # deliberately stale
    assert PID not in world.discovered()
    assert world.review('A01').status_code == 409
    assert world.customer.get('/api/facility', params={'parking_id': PID}).status_code == 404
    monkeypatch.setenv('PARKFLOW_DIRECTORY_SYNC', 'true')
    assert publication.sync(PID) is True  # what the background loop does
    assert world.listed() is None


def test_agency_manages_its_own_business_profile(world):
    profile = world.agency.get('/api/agency/profile').json()
    assert profile['name'] == 'Publication Agency' and profile['city'] == 'Hyderabad'
    changed = {**profile, 'name': 'Renamed Parking Co', 'phone': '+91 90000 00000'}
    assert world.agency.patch('/api/agency/profile', json=changed).status_code == 200
    assert world.agency.get('/api/agency/profile').json() == changed
    assert world.operator.get('/api/admin/agencies').json()['agencies'][0]['name'] == 'Renamed Parking Co'
    assert world.customer.get('/api/agency/profile').status_code == 403
    assert world.agency.patch('/api/agency/profile', json={**changed, 'status': 'ACTIVE'}).status_code == 422


def test_capability_rules_match_pms_compatibility():
    size = {'length_m': 5, 'width_m': 2.5, 'height_m': 2}
    bay = {'operational_status': 'ACTIVE', 'vehicle_type': 'CAR', 'features': ['EV'], 'dimensions_recorded': True,
           'dimensions': size, 'vehicle_envelopes': {'CAR': size, 'TRUCK': {**size, 'height_m': 4}}}
    assert publication.capabilities([{**bay, 'charger': None}]) == (['CAR'], [])
    offline = publication.capabilities([{**bay, 'charger': {'status': 'OFFLINE'}}])[1]
    assert offline == [{'code': 'EV_CHARGING', 'operational_status': 'UNAVAILABLE'}]
    assert publication.capabilities([{**bay, 'operational_status': 'MAINTENANCE'}]) == ([], [])
    hours = publication.weekly_hours({'0': {'open': '00:00', 'close': '24:00'}, '1': {'open': '22:00', 'close': '02:00'}})
    assert hours[0] == {'day_of_week': 0, 'opens_at': '00:00', 'closes_at': '00:00', 'is_closed': False}
    assert hours[1]['is_closed'] and hours[2]['is_closed']
