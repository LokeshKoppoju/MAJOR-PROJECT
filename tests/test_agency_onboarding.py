"""Run real gateway auth/CSRF and SQLite onboarding with isolated runtime data."""
from contextlib import closing
import secrets

from fastapi.testclient import TestClient
import pytest

from application import main

PUBLIC='/api/agency/registration-requests'
STATUS='/api/agency/registration-status'
ADMIN='/api/admin/agency-registration-requests'
PASSWORD='Onboarding-test-password-123!'
ADMIN_PW='Operator-test-password-not-a-secret'


@pytest.fixture
def clients(tmp_path,monkeypatch):
    monkeypatch.setattr(main,'DB',tmp_path/'agency.sqlite3')
    monkeypatch.setattr(main,'APP_SECRET','isolated-onboarding-test-key-not-for-deployment')
    # The isolated test database also scopes the shared request counter.
    salt=secrets.token_hex(16)
    with closing(main.dbconn()) as db:
        db.execute('INSERT INTO users VALUES (?,?,?,?,?)',('admin','operator@test.invalid',salt,
                   main.pwd(ADMIN_PW,salt),'operator'))
    with TestClient(main.app) as applicant, TestClient(main.app) as operator:
        login=operator.post('/api/login',json={'email':'operator@test.invalid','password':ADMIN_PW})
        assert login.status_code==200,login.text
        operator.headers['X-CSRF-Token']=login.json()['csrf_token']
        yield applicant,operator


def new_application(email='staff@onboarding.test'):
    return {'name':'Agency Sample','email':email,'password':PASSWORD,'receipt':secrets.token_hex(32)}


def status(client, application):
    return client.get(STATUS,headers={'X-Agency-Request-Token':application['receipt']})


def test_approval_deferred_credentials_scoped_and_idempotent(clients):
    applicant,operator=clients
    registration=new_application()
    rejected=applicant.post(PUBLIC,json=registration,headers={'Origin':'https://other.invalid'})
    assert rejected.status_code==403
    assert applicant.post(PUBLIC,json=registration).status_code==202
    assert applicant.post(PUBLIC,json=registration).status_code==202
    assert status(applicant,registration).json()['status']=='PENDING'
    credentials={k:registration[k] for k in ('email','password')}
    assert applicant.post('/api/login',json=credentials).status_code==401
    assert applicant.get(ADMIN).status_code==401
    queue=operator.get(ADMIN).json()['requests']
    assert len(queue)==1
    assert {'password_hash','salt','receipt_hash','password'}.isdisjoint(queue[0])
    req=queue[0]['request_id']
    decision={'decision':'APPROVED','reason':'Verified agency manager and local operations.'}
    assert applicant.patch(f'{ADMIN}/{req}',json=decision).status_code==403
    approved=operator.patch(f'{ADMIN}/{req}',json=decision)
    assert approved.status_code==200,approved.text
    new_agency=approved.json()['agency_id']
    assert operator.patch(f'{ADMIN}/{req}',json=decision).json()['idempotent'] is True
    assert operator.patch(f'{ADMIN}/{req}',json={'decision':'REJECTED','reason':'A conflicting attempt'}).status_code==409
    now=status(applicant,registration).json()
    assert now['status']=='APPROVED' and now['facility_assigned'] is False
    signed=applicant.post('/api/login',json=credentials)
    assert signed.status_code==200 and signed.json()['role']=='agency',signed.text
    assert applicant.get('/api/agency/facilities').status_code==403
    path=f'/api/admin/agencies/{new_agency}/facility-assignments'
    applicant.headers['X-CSRF-Token']=signed.json()['csrf_token']
    assert applicant.post(path,json={'parking_id':'PARK-001'}).status_code==403
    assert operator.post(path,json={'parking_id':'UNREGISTERED'}).status_code==422
    assert operator.post(path,json={'parking_id':'PARK-001'}).json()['idempotent'] is False
    assert operator.post(path,json={'parking_id':'PARK-001'}).json()['idempotent'] is True
    assert status(applicant,registration).json()['facility_assigned'] is True
    with closing(main.dbconn()) as db:
        row=db.execute('SELECT salt,password_hash FROM agency_registration_requests WHERE request_id=?',(req,)).fetchone()
        assert list(row)==[None,None]
        assert db.execute('SELECT count(*) FROM agency_staff WHERE agency_id=?',(new_agency,)).fetchone()[0]==1
        assert db.execute("SELECT count(*) FROM audits WHERE action='agency_registration_reviewed'").fetchone()[0]==1


def test_conflicting_assignment_rolls_back_and_rejection_never_provisions(clients):
    applicant,operator=clients
    with closing(main.dbconn()) as db:
        db.execute("INSERT INTO agencies VALUES ('existing','Existing agency','ACTIVE')")
        db.execute("INSERT INTO agency_facilities VALUES ('existing','PARK-002')")
    registration=new_application()
    assert applicant.post(PUBLIC,json=registration).status_code==202
    req=operator.get(ADMIN).json()['requests'][0]['request_id']
    conflict=operator.patch(f'{ADMIN}/{req}',json={'decision':'APPROVED','reason':'Review complete',
                                                  'facilities':['PARK-001','PARK-002']})
    assert conflict.status_code==409,conflict.text
    with closing(main.dbconn()) as db:
        assert db.execute("SELECT count(*) FROM users WHERE role='agency'").fetchone()[0]==0
        assert db.execute("SELECT count(*) FROM agency_facilities WHERE parking_id='PARK-001'").fetchone()[0]==0
    assert status(applicant,registration).json()['status']=='PENDING'
    rejected=operator.patch(f'{ADMIN}/{req}',json={'decision':'REJECTED','reason':'Could not verify contact'})
    assert rejected.status_code==200,rejected.text
    found=status(applicant,registration).json()
    assert found['status']=='REJECTED' and 'reason' not in found
    assert applicant.post('/api/login',json={'email':registration['email'],'password':PASSWORD}).status_code==401


def test_rate_limit_and_validation_does_not_echo_credentials(clients):
    applicant,_=clients
    body=new_application()
    invalid=applicant.post(PUBLIC,json={**body,'name':'a','role':'agency'})
    assert invalid.status_code==422
    assert PASSWORD not in invalid.text and body['receipt'] not in invalid.text
    for _ in range(5):
        assert applicant.post(PUBLIC,json=body).status_code==202
    busy=applicant.post(PUBLIC,json=body)
    assert busy.status_code==429 and busy.headers['Retry-After']=='60'


def test_simultaneous_operator_approvals_only_provision_once(clients):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    applicant,operator=clients
    registration=new_application()
    assert applicant.post(PUBLIC,json=registration).status_code==202
    request_id=operator.get(ADMIN).json()['requests'][0]['request_id']
    decision={'decision':'APPROVED','reason':'Two operators submitted the same reviewed outcome.',
              'facilities':['PARK-001']}
    lockstep=Barrier(2)

    def approve():
        with TestClient(main.app) as reviewer:
            login=reviewer.post('/api/login',json={'email':'operator@test.invalid','password':ADMIN_PW})
            assert login.status_code==200,login.text
            csrf=login.json()['csrf_token']
            lockstep.wait(timeout=5)
            return reviewer.patch(f'{ADMIN}/{request_id}',json=decision,headers={'X-CSRF-Token':csrf})

    with ThreadPoolExecutor(max_workers=2) as pool:
        one,two=pool.submit(approve),pool.submit(approve)
        responses=[one.result(timeout=15),two.result(timeout=15)]
    assert all(response.status_code==200 for response in responses),[r.text for r in responses]
    assert sorted(response.json()['idempotent'] for response in responses)==[False,True]
    assert len({response.json()['agency_id'] for response in responses})==1
    with closing(main.dbconn()) as db:
        assert db.execute("SELECT count(*) FROM users WHERE role='agency'").fetchone()[0]==1
        assert db.execute("SELECT count(*) FROM agency_facilities").fetchone()[0]==1
        assert db.execute("SELECT count(*) FROM audits WHERE action='agency_registration_reviewed'").fetchone()[0]==1


def test_obsolete_facility_application_route_is_removed_and_draft_workflow_remains(clients, monkeypatch):
    applicant, operator = clients
    monkeypatch.setenv('PARKFLOW_HYDERABAD_DEMO', 'true')
    registration = new_application()
    assert applicant.post(PUBLIC, json=registration).status_code == 202
    request_id = operator.get(ADMIN).json()['requests'][0]['request_id']
    assert operator.patch(f'{ADMIN}/{request_id}', json={
        'decision': 'APPROVED', 'reason': 'Verified operator for agency-managed facility creation.'
    }).status_code == 200
    login = applicant.post('/api/login', json={k: registration[k] for k in ('email', 'password')}).raise_for_status()
    applicant.headers['X-CSRF-Token'] = login.json()['csrf_token']

    # The obsolete single-facility application endpoints are intentionally gone.
    assert applicant.get('/api/agency/facility-application').status_code == 404
    assert applicant.post('/api/agency/facility-application', json={}).status_code == 404
    assert operator.get('/api/admin/facility-applications').status_code == 404

    # Agency-managed draft/configuration remains the supported workflow.
    draft = {'name':'Miyapur Parking', 'area':'Miyapur', 'road':'Main Road',
             'city':'Hyderabad', 'postal_code':'500049', 'facility_type':'Public parking',
             'latitude':17.49, 'longitude':78.35, 'rate':55}
    saved = applicant.post('/api/agency/facility-drafts', json=draft)
    assert saved.status_code == 200, saved.text
    created = applicant.post(f"/api/agency/facility-drafts/{saved.json()['id']}/configure")
    assert created.status_code == 200, created.text
    assert created.json()['parking_id'] == 'PARK-013'
    assert applicant.post(f"/api/agency/facility-drafts/{saved.json()['id']}/configure").json() == created.json()


def test_self_registered_owner_can_create_multiple_facilities_and_other_agency_is_denied(clients, monkeypatch):
    from scripts.facility_registry import configured_facilities

    monkeypatch.setenv('PARKFLOW_HYDERABAD_DEMO', 'true')
    owner, operator = clients

    def register(client, email):
        response = client.post('/api/agency/self-registration', json={
            'name': 'Tenant Garages', 'email': email, 'password': PASSWORD,
            'contact_name': 'Test Manager', 'phone': '9000000001', 'address': 'Test Road',
            'city': 'Hyderabad', 'accepted_terms': True,
        })
        assert response.status_code == 201, response.text
        login = client.post('/api/login', json={'email': email, 'password': PASSWORD})
        assert login.status_code == 200, login.text
        client.headers['X-CSRF-Token'] = login.json()['csrf_token']

    register(owner, 'owner@example.test')
    draft = {'name': 'Test Garage', 'area': 'Madhapur', 'road': 'Test Road', 'city': 'Hyderabad',
             'postal_code': '500081', 'facility_type': 'Public parking', 'latitude': 17.44,
             'longitude': 78.39, 'rate': 55}
    ids = []
    for name in ('Test Garage', 'Second Garage'):
        saved = owner.post('/api/agency/facility-drafts', json={**draft, 'name': name})
        assert saved.status_code == 200, saved.text
        saved_id = saved.json()['id']
        endpoint = f'/api/agency/facility-drafts/{saved_id}/configure'
        created = owner.post(endpoint)
        assert created.status_code == 200, created.text
        assert owner.post(endpoint).json() == created.json()
        ids.append((saved_id, created.json()['parking_id']))
    assert [f.parking_id for f in configured_facilities(main.DB)[-2:]] == [pid for _, pid in ids]
    assignments = operator.get('/api/admin/agencies').json()['assignments']
    assert {item['parking_id'] for item in assignments} >= {pid for _, pid in ids}
    with TestClient(main.app) as outsider:
        register(outsider, 'outsider@example.test')
        assert outsider.get('/api/agency/facility-drafts').json()['drafts'] == []
        assert outsider.post(f'/api/agency/facility-drafts/{ids[0][0]}/configure').status_code == 404
        assert outsider.get(f'/api/agency/facilities/{ids[0][1]}/dashboard').status_code == 403
