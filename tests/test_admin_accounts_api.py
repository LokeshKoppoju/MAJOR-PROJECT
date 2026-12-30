from contextlib import closing
import secrets
import time

from application import main
from test_support_api import clients

DIRECTORY = '/api/admin/customers'
SECURITY = '/api/admin/security-events'
PASSWORD = 'not-a-real-password!'


def update(status='SUSPENDED', version=0):
    return {'status': status, 'expected_version': version, 'reason_code': 'ACCOUNT_SECURITY'}


def test_customer_directory_limits_scope_and_handles_literal_wildcard(clients):
    admin = clients['admin']
    assert clients['anon'].get(DIRECTORY).status_code == 401
    assert clients['alice'].get(DIRECTORY).status_code == 403
    assert clients['agency'].get(DIRECTORY).status_code == 403
    result = admin.get(DIRECTORY, params={'limit': 1})
    assert result.status_code == 200, result.text
    body = result.json()
    alice = body['customers'][0]
    assert set(alice) == {'user_id', 'email', 'status', 'version', 'status_updated_at'}
    assert alice['user_id'] == 'alice' and alice['status'] == 'ACTIVE'
    assert body['next_offset'] == 1
    assert admin.get(DIRECTORY, params={'offset': 1}).json()['customers'][0]['user_id'] == 'bob'
    assert admin.get(DIRECTORY, params={'q': '%'}).json()['customers'] == []
    assert admin.get(DIRECTORY, params={'q': 'ALICE@'}).json()['customers'] == [alice]
    assert admin.get(DIRECTORY, params={'q': 'admin'}).json()['customers'] == []
    for noncustomer in ['admin', 'agency', 'unknown']:
        assert admin.patch(DIRECTORY+'/'+noncustomer+'/status', json=update()).status_code == 404


def test_suspend_revokes_login_approvals_and_enforces_version(clients):
    admin, alice = clients['admin'], clients['alice']
    target = DIRECTORY+'/alice/status'
    with closing(main.dbconn()) as db:
        salt = secrets.token_hex(16)
        db.execute("UPDATE users SET password=?,salt=? WHERE id='alice'", (main.pwd(PASSWORD,salt), salt))
        for state in ['READY','EXECUTING','DONE']:
            db.execute("INSERT INTO approvals(receipt,user_id,tool,payload,expires,state) VALUES (?,?,?,?,?,?)",
                       (state, 'alice', 'create_hold', '{}', int(time.time())+3600, state))
    assert alice.get('/api/me').status_code == 200
    issue = alice.post('/api/account/recovery/code', json={'current_password': PASSWORD})
    assert issue.status_code == 200, issue.text
    reset = {'email':'alice@example.invalid','recovery_code':issue.json()['recovery_code'],
             'new_password':'replacement-not-real-password!'}
    assert alice.patch(target,json=update()).status_code == 403
    headers = dict(admin.headers)
    admin.headers.pop('X-CSRF-Token')
    assert admin.patch(target,json=update()).status_code == 403
    admin.headers.update(headers)
    response = admin.patch(target,json=update())
    assert response.status_code == 200, response.text
    assert response.json()['version'] == 1
    assert response.json()['status'] == 'SUSPENDED'
    assert alice.get('/api/me').status_code == 401
    assert alice.post('/api/login',json={'email':'alice@example.invalid','password':PASSWORD}).status_code == 401
    assert alice.post('/api/account/recovery/reset',json=reset).status_code == 400
    assert admin.patch(target,json=update('ACTIVE')).status_code == 409
    assert admin.get(DIRECTORY,params={'status':'SUSPENDED'}).json()['customers'][0]['user_id'] == 'alice'
    with closing(main.dbconn()) as db:
        assert db.execute("SELECT COUNT(*) FROM sessions WHERE user_id='alice'").fetchone()[0] == 0
        states = {row['receipt']:row['state'] for row in db.execute("SELECT receipt,state FROM approvals")}
        assert states == {'READY':'REJECTED','EXECUTING':'EXECUTING','DONE':'DONE'}
    assert admin.patch(target,json=update('ACTIVE',1)).json()['version'] == 2
    assert alice.get('/api/me').status_code == 401
    assert alice.post('/api/login',json={'email':'alice@example.invalid','password':PASSWORD}).status_code == 200
    assert alice.post('/api/account/recovery/reset',json=reset).status_code == 200


def test_security_events_only_return_allowlisted_redacted_metadata(clients):
    admin = clients['admin']
    main.audit('private-actor','password_recovered','ALL_SESSIONS_REVOKED',{'secret':'private'})
    main.audit('private-actor','account_recovery_issued','SUCCESS',{'secret':'private'})
    main.audit('private-actor','unrelated_internal_row','SUCCESS',{'secret':'private'})
    assert clients['alice'].get(SECURITY).status_code == 403
    data = admin.get(SECURITY,params={'limit':1}).json()
    assert [event['action'] for event in data['events']] == ['account_recovery_issued']
    assert set(data['events'][0]) == {'event_id','action','outcome','timestamp'}
    assert data['next_before'] is not None
    older = admin.get(SECURITY,params={'before':data['next_before']}).json()
    assert [event['action'] for event in older['events']] == ['password_recovered']
    assert older['next_before'] is None
