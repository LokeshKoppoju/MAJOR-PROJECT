"""Tenant manager/attendant permissions and durable revocation via real gateway."""
from contextlib import ExitStack,closing
import secrets

from fastapi.testclient import TestClient
import pytest

from application import main

PW='Staff-local-test-password-123'
ROUTE='/api/agency/facilities'
EMAIL='desk@local-agency.test'


def add_account(db,uid,email,role,agency=None,staff_role='manager'):
    salt=secrets.token_hex(16)
    db.execute('INSERT INTO users VALUES (?,?,?,?,?)',(uid,email,salt,main.pwd(PW,salt),role))
    if agency:
        db.execute('INSERT INTO agency_staff VALUES (?,?,?)',(uid,agency,staff_role))


def login(client,email,password=PW):
    response=client.post('/api/login',json={'email':email,'password':password})
    assert response.status_code==200,response.text
    client.headers['X-CSRF-Token']=response.json()['csrf_token']
    return response.json()


@pytest.fixture
def staff_clients(tmp_path,monkeypatch):
    monkeypatch.setattr(main,'DB',tmp_path/'staff.sqlite3')
    monkeypatch.setattr(main,'APP_SECRET','isolated-agency-staff-test-key-only')
    # The isolated test database also scopes the shared request counter.
    with closing(main.dbconn()) as db:
        db.executemany('INSERT INTO agencies VALUES (?,?,?)',
                       [('one','First agency','ACTIVE'),('two','Second agency','ACTIVE')])
        db.executemany('INSERT INTO agency_facilities VALUES (?,?)',[('one','PARK-001'),('two','PARK-002')])
        add_account(db,'manager-one','first@agency.test','agency','one')
        add_account(db,'manager-two','second@agency.test','agency','two')
        add_account(db,'existing-account','existing@agency.test','customer')
    with ExitStack() as stack:
        clients=[stack.enter_context(TestClient(main.app)) for _ in range(3)]
        login(clients[0],'first@agency.test')
        login(clients[1],'second@agency.test')
        yield clients


def test_provision_and_revoke_attendant_within_authorized_tenant(staff_clients):
    manager,other,attendant=staff_clients
    path=ROUTE+'/PARK-001/staff'
    foreign=ROUTE+'/PARK-002/staff'
    body={'email':EMAIL,'password':PW}
    escalated=manager.post(path,json={**body,'role':'manager'})
    assert escalated.status_code==422 and PW not in escalated.text
    assert manager.post(path,json={**body,'email':'existing@agency.test'}).status_code==409
    assert manager.post(foreign,json=body).status_code==403
    assert other.get(path).status_code==403
    assert other.get(foreign).json()['staff'][0]['email']=='second@agency.test'
    made=manager.post(path,json=body)
    assert made.status_code==201,made.text
    uid=made.json()['user_id']
    assert made.json()['role']=='attendant'
    assert manager.post(path,json=body).status_code==409
    assert login(attendant,EMAIL)['role']=='agency'
    assert attendant.get(path).status_code==403
    assert attendant.post(path,json=body).status_code==403
    assert attendant.get(ROUTE+'/PARK-001/reconciliation').status_code==200
    reason={'reason':'Attendant employment was ended by tenant manager.'}
    assert other.post(f'{foreign}/{uid}/revoke',json=reason).status_code==404
    assert manager.post(f'{path}/manager-one/revoke',json=reason).status_code==403
    removed=manager.post(f'{path}/{uid}/revoke',json=reason)
    assert removed.status_code==200 and removed.json()['idempotent'] is False,removed.text
    assert manager.post(f'{path}/{uid}/revoke',json=reason).json()['idempotent'] is True
    assert attendant.get('/api/me').status_code==401
    login(attendant,EMAIL)
    assert attendant.get(ROUTE+'/PARK-001/reconciliation').status_code==403
    listing=manager.get(path).json()['staff']
    assert next(row for row in listing if row['user_id']==uid)['status']=='REVOKED'
    with closing(main.dbconn()) as db:
        assert db.execute('SELECT 1 FROM agency_staff WHERE user_id=?',(uid,)).fetchone() is not None
        assert db.execute("SELECT count(*) FROM audits WHERE action='agency_attendant_revoked'").fetchone()[0]==1


def test_revoking_one_membership_preserves_independent_active_tenant_session(staff_clients):
    manager,other,attendant=staff_clients
    with closing(main.dbconn()) as db:
        add_account(db,'legacy-attendant',EMAIL,'agency','one','attendant')
        db.execute("INSERT INTO agency_staff VALUES ('legacy-attendant','two','attendant')")
    login(attendant,EMAIL)
    first=ROUTE+'/PARK-001'
    second=ROUTE+'/PARK-002'
    assert manager.post(first+'/staff/legacy-attendant/revoke',json={'reason':'First agency contract completed'}).status_code==200
    assert attendant.get('/api/me').status_code==200
    assert attendant.get(first+'/reconciliation').status_code==403
    assert attendant.get(second+'/reconciliation').status_code==200
    assert other.get(second+'/staff').status_code==200
