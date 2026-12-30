"""Regression coverage for independent 2026-10-25 ParkFlow code-review findings.

Live tests require the five-service HTTP stack. PAC outbox tests simulate the
transport at the boundary and do not claim a hardware controller was tested.
"""
import datetime, json, os, sqlite3, subprocess, sys, time, uuid
from pathlib import Path
import httpx, pytest
from test_cross_module_e2e import client, vehicle, hold, payment, window
from application import pac_bridge

BASE='http://127.0.0.1:8000'
ROOT=Path(__file__).resolve().parents[1]


def test_vehicle_mirror_edit_then_secondary_booking_entry(client):
    v=vehicle(client)
    rid=hold(client,v,'PARK-002',slot='A02')['reservation_id']
    cr=client.post('/api/bookings/'+rid+'/cancel/review')
    assert cr.status_code==200,cr.text
    done=client.post('/api/bookings/'+rid+'/cancel',json={'receipt':cr.json()['receipt']})
    assert done.status_code==200,done.text
    new_plate='TS'+uuid.uuid4().hex[:9].upper()
    edited=client.patch('/api/vehicles/'+v['vehicle_id'],json={'plate_number':new_plate,'vehicle_type':'CAR'})
    assert edited.status_code==200,edited.text
    v['plate_number']=new_plate
    rid=hold(client,v,'PARK-002',slot='A02')['reservation_id']
    booking=client.get('/api/bookings/'+rid)
    assert booking.status_code==200
    assert booking.json()['vehicle_plate']==new_plate
    qr=payment(client,rid)
    entry=client.post('/api/gate/entry',json={'qr_token':qr,'observed_plate':new_plate,'gate_id':'demo2-entry'})
    assert entry.status_code==200,entry.text
    assert entry.json()['pac_acknowledged'] is True
    exit=client.post('/api/gate/exit',json={'qr_token':qr,'observed_plate':new_plate,'gate_id':'demo2-exit'})
    assert exit.status_code==200,exit.text


def test_edit_blocked_when_remote_booking_active(client):
    v=vehicle(client);rid=hold(client,v,'PARK-002',slot='A02')['reservation_id']
    new_plate='TS'+uuid.uuid4().hex[:9].upper()
    response=client.patch('/api/vehicles/'+v['vehicle_id'],json={'plate_number':new_plate,'vehicle_type':'CAR'})
    assert response.status_code==409,response.text
    actual=client.get('/api/vehicles').json()['vehicles']
    assert any(x['vehicle_id']==v['vehicle_id'] and x['plate_number']==v['plate_number'] for x in actual)
    cancel=client.post('/api/bookings/'+rid+'/cancel/review').json()['receipt']
    assert client.post('/api/bookings/'+rid+'/cancel',json={'receipt':cancel}).status_code==200
    assert client.delete('/api/vehicles/'+v['vehicle_id']).status_code==200
    assert not any(x['vehicle_id']==v['vehicle_id'] for x in client.get('/api/vehicles').json()['vehicles'])


def test_csrf_new_tab_logout_and_cross_site_rejection(client):
    # Session cookie persists; a separately opened tab has no sessionStorage token.
    tab=httpx.Client(base_url=BASE,timeout=15)
    try:
        tab.cookies.update(client.cookies)
        assert tab.get('/api/me').status_code==200
        assert tab.post('/api/logout').status_code==403
        refresh=tab.get('/api/csrf')
        assert refresh.status_code==200,refresh.text
        tab.headers['X-CSRF-Token']=refresh.json()['csrf_token']
        assert tab.post('/api/vehicles',json={'plate_number':'TS'+uuid.uuid4().hex[:9],'vehicle_type':'CAR'}).status_code in (200,201)
        cross=tab.post('/api/logout',headers={'Origin':'https://evil.invalid'})
        assert cross.status_code==403
        assert tab.get('/api/me').status_code==200
        assert tab.post('/api/logout').status_code==200
        assert tab.get('/api/me').status_code==401
    finally:tab.close()


def test_feature_filter_applies_to_authoritative_slot_and_review(client):
    # Dedicated interval avoids collisions with earlier suite runs.
    start=datetime.datetime.now(datetime.timezone.utc)+datetime.timedelta(hours=8)
    a,b=start.isoformat(),(start+datetime.timedelta(minutes=40)).isoformat()
    v=vehicle(client)
    discovery=client.post('/api/discover',json={'start_at':a,'end_at':b,'vehicle_type':'CAR','features':['EV_CHARGING']})
    assert discovery.status_code==200,discovery.text
    assert {r['parking_id'] for r in discovery.json()['results']} >= {'PARK-001','PARK-002'}
    slots=client.get('/api/availability',params={'start_at':a,'end_at':b,'parking_id':'PARK-002','features':'EV_CHARGING'})
    assert slots.status_code==200,slots.text
    assert slots.json()['slots'] and all('EV' in s['features'] for s in slots.json()['slots'])
    rejected=client.post('/api/bookings/review',json={'vehicle_id':v['vehicle_id'],'parking_id':'PARK-002','slot_code':'A03',
                                                    'start_at':a,'end_at':b,'required_features':['EV_CHARGING']})
    assert rejected.status_code==409,rejected.text
    allowed=client.post('/api/bookings/review',json={'vehicle_id':v['vehicle_id'],'parking_id':'PARK-002','slot_code':'EV01',
                                                    'start_at':a,'end_at':b,'required_features':['EV_CHARGING']})
    assert allowed.status_code==200,allowed.text
    commit=client.post('/api/bookings/confirm',json={'receipt':allowed.json()['receipt']})
    assert commit.status_code==200,commit.text
    assert commit.json()['slot_code']=='EV01'


def test_development_pms_token_requires_bridge_secret():
    denied=httpx.post('http://127.0.0.1:8001/dev/token',json={'subject':'arbitrary','role':'ADMIN'},timeout=5)
    assert denied.status_code==401
    denied=httpx.post('http://127.0.0.1:8002/dev/token',json={'subject':'arbitrary','role':'CUSTOMER'},timeout=5)
    assert denied.status_code==401
    cfg=json.loads((ROOT/'runtime_data/integration/test-env.json').read_text())
    admin=httpx.post('http://127.0.0.1:8001/dev/token',json={'subject':'arbitrary','role':'ADMIN'},
                     headers={'X-ParkFlow-Bridge-Token':cfg['PMS_IDENTITY_BRIDGE_TOKEN']},timeout=5)
    assert admin.status_code==403


def test_operator_network_allowlist_and_occupancy_separation(client):
    from application.integration import network_call
    import application.integration as network
    original=network.NETWORK
    try:
        network.NETWORK='http://outside.example.invalid'
        with pytest.raises(Exception) as exc:network_call('GET','/api/v1/admin/facilities',admin=True)
        assert getattr(exc.value,'status_code',None)==503
    finally:network.NETWORK=original
    # Unknown sensor on PARK-001 must not poison PARK-002's reconciliation.
    # Operator-independent observations are tested separately below with function patch.
    import application.main as gateway
    from unittest.mock import patch
    calls=[]
    def fake_pms(user,method,path,**kwargs):
        calls.append(kwargs.get('parking_id'))
        return {'sessions_by_status':{'ACTIVE':0}}
    event={'event_id':str(uuid.uuid4()),'parking_id':'PARK-001','slot_code':'A01','source':'test','observed_state':'UNKNOWN',
           'source_time':int(time.time()),'received_time':int(time.time()),'kind':'SENSOR'}
    class FakeDB:
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def execute(self,*args):return [event]
    with patch.object(gateway,'dbconn',return_value=FakeDB()),patch.object(gateway,'pms_call',side_effect=fake_pms):
        result=gateway.operator_occupancy({'id':'operator','role':'operator'})
    assert result['facilities']['PARK-001']['reconciliation']=='REVIEW_REQUIRED'
    assert result['facilities']['PARK-002']['reconciliation']=='INSUFFICIENT_OBSERVATIONS'


def test_signed_pac_live_command_status_and_operator_reconciliation(client):
    v=vehicle(client);made=hold(client,v,'PARK-001',slot='A02');qr=payment(client,made['reservation_id'])
    entry=client.post('/api/gate/entry',json={'qr_token':qr,'observed_plate':v['plate_number'],'gate_id':'demo-entry'})
    assert entry.status_code==200,entry.text
    assert entry.json()['pac_acknowledged'] is True
    command_id=entry.json()['gate_command']['command_id']
    # The PMS command ID may not be the bridge/PAC idempotency key; query the durable gateway list.
    # Reject unauthorized staff-only reconciliation even for a known ID.
    blocked=client.post('/api/operator/pac-commands/'+command_id+'/reconcile')
    assert blocked.status_code==403


@pytest.fixture
def pac_db(tmp_path):
    path=tmp_path/'outbox.sqlite'
    db=sqlite3.connect(path)
    db.execute('CREATE TABLE pac_outbox(command_id TEXT PRIMARY KEY,payload TEXT NOT NULL,parking_id TEXT NOT NULL,result TEXT,state TEXT NOT NULL DEFAULT \'PENDING\',attempts INTEGER NOT NULL DEFAULT 0,updated_at INTEGER NOT NULL DEFAULT 0,close_payload TEXT,detail TEXT)')
    db.commit();db.close()
    return path


@pytest.mark.parametrize('close_outcome', [('REJECTED',{'http_status':409}),('UNCERTAIN',{'reason':'timeout'})])
def test_close_failure_never_acknowledges_pms(monkeypatch,pac_db,close_outcome):
    monkeypatch.setenv('PAC_SIGNING_SECRET','x'*48)
    calls=[]
    def transport(gate,action,payload):
        calls.append(action)
        return ('ACKNOWLEDGED',{'status':'OPENED','command_id':payload['command_id']}) if action=='OPEN' else close_outcome
    monkeypatch.setattr(pac_bridge,'_post',transport)
    one=pac_bridge.dispatch_pac(pac_db,'gate-command-1234','PARK-001','demo-entry','ENTRY')
    assert one['acknowledged'] is False
    assert one['reconciliation_required'] is True
    assert one['state'] in ('CLOSE_FAILED','CLOSE_UNCERTAIN')
    two=pac_bridge.dispatch_pac(pac_db,'gate-command-1234','PARK-001','demo-entry','ENTRY')
    assert two['acknowledged'] is False
    assert calls==['OPEN','CLOSE']  # no dangerous duplicate opens
    db=sqlite3.connect(pac_db)
    state,attempts,close=db.execute('SELECT state,attempts,close_payload FROM pac_outbox').fetchone()
    assert state==one['state'] and attempts==2 and close
    db.close()


def test_pac_open_timeout_persists_uncertain_and_does_not_replay(monkeypatch,pac_db):
    monkeypatch.setenv('PAC_SIGNING_SECRET','x'*48)
    calls=[]
    def timeout(gate,action,payload):
        calls.append(action);return 'UNCERTAIN',{'reason':'lost ack'}
    monkeypatch.setattr(pac_bridge,'_post',timeout)
    assert pac_bridge.dispatch_pac(pac_db,'gate-command-5678','PARK-002','demo2-entry','ENTRY')['state']=='UNCERTAIN'
    assert pac_bridge.dispatch_pac(pac_db,'gate-command-5678','PARK-002','demo2-entry','ENTRY')['acknowledged'] is False
    assert calls==['OPEN']


def test_release_reset_paths_and_deps(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from scripts import reset_demo
    from scripts.hyderabad_demo import FACILITIES
    from scripts.start_services import PORTS

    reset = (ROOT / 'scripts/reset_demo.ps1').read_text()
    start = (ROOT / 'scripts/start.ps1').read_text()
    expected = {'users.sqlite', 'pac.sqlite', 'network/network.sqlite'} | {
        f'parking/pms_{facility.parking_id}.sqlite' for facility in FACILITIES
    }
    assert len(FACILITIES) == 12 and len(expected) == 15
    assert set(reset_demo.FILES) == expected
    assert all(PORTS['pms-' + facility.parking_id[-3:]] == facility.port for facility in FACILITIES)
    assert 'scripts.start_services' in start
    assert 'scripts.reset_demo' in reset and 'RESET ALL' in reset

    monkeypatch.setattr(reset_demo, 'ROOT', tmp_path)
    runtime = tmp_path / 'runtime_data'
    for name in expected:
        path = runtime / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    unrelated = runtime / 'parking' / 'unrelated.sqlite'
    unrelated.touch()

    class Probe:
        listening = FACILITIES[-1].port

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def settimeout(self, timeout):
            pass

        def connect_ex(self, address):
            return 0 if address[1] == self.listening else 1

    monkeypatch.setattr(reset_demo, 'socket', SimpleNamespace(socket=Probe))
    with pytest.raises(SystemExit, match='active service'):
        reset_demo.reset('RESET ALL')
    assert all((runtime / name).is_file() for name in expected)
    Probe.listening = None
    assert set(reset_demo.reset('RESET ALL')) == {f'runtime_data/{name}' for name in expected}
    assert all(not (runtime / name).exists() for name in expected)
    assert unrelated.is_file()
    assert '.env' in (ROOT/'.gitignore').read_text() and 'runtime_data/' in (ROOT/'.gitignore').read_text()
    assert 'playwright' in (ROOT/'requirements-browser.txt').read_text().lower()
    # A missing PAC signing key is generated randomly for isolated unit tests,
    # never replaced with a predictable shared production/demo credential.
    pac_source=(ROOT/'modules/access/Physical_Access_Control_Module/app/main.py').read_text()
    assert "'pytest' in sys.modules" in pac_source
    assert 'Strong PAC_SIGNING_SECRET required' in pac_source


def test_trusted_facility_routes_reject_untrusted_destination():
    from application.main import trusted_routes
    env=os.environ.copy()
    env['PMS_FACILITY_ROUTES_JSON']='{"PARK-NEW":"https://evil.example/steal"}'
    # Function reads the environment at invocation and refuses arbitrary URLs.
    from unittest.mock import patch
    with patch.dict(os.environ,{'PMS_FACILITY_ROUTES_JSON':env['PMS_FACILITY_ROUTES_JSON']}):
        with pytest.raises(RuntimeError):trusted_routes()


def test_pac_command_left_pending_by_crash_is_not_replayed(monkeypatch,pac_db):
    monkeypatch.setenv('PAC_SIGNING_SECRET','x'*48)
    cmd='crash-pending-1234'
    payload=pac_bridge._command(cmd,'PARK-001','demo-entry','ENTRY','OPEN')
    with sqlite3.connect(pac_db) as db:
        db.execute('INSERT INTO pac_outbox(command_id,payload,parking_id,state) VALUES (?,?,?,?)',
                   (cmd,json.dumps(payload),'PARK-001','PENDING'))
    monkeypatch.setattr(pac_bridge,'_post',lambda *a,**k:pytest.fail('Crash recovery must not resend OPEN'))
    result=pac_bridge.dispatch_pac(pac_db,cmd,'PARK-001','demo-entry','ENTRY')
    assert result['acknowledged'] is False and result['reconciliation_required'] is True
    assert result['state']=='PENDING'


def test_actual_pac_durable_status_and_operator_lookup(client):
    import hashlib,secrets
    cfg=json.loads((ROOT/'runtime_data/integration/test-env.json').read_text())
    with sqlite3.connect(cfg['APP_DATABASE']) as db:
        cmd=db.execute("SELECT command_id FROM pac_outbox WHERE state='ACKNOWLEDGED' ORDER BY updated_at DESC LIMIT 1").fetchone()
    assert cmd is not None
    cid=cmd[0]
    with httpx.Client(timeout=5,headers={'X-Admin-Token':cfg['PAC_ADMIN_TOKEN']}) as c:
        r=c.get('http://127.0.0.1:8003/api/v1/admin/commands/'+cid)
        assert r.status_code==200,r.text
        assert r.json()['status']=='SUCCEEDED'
    denied=httpx.get('http://127.0.0.1:8003/api/v1/admin/commands/'+cid,timeout=5)
    assert denied.status_code==403
    email='operator'+uuid.uuid4().hex+'@example.invalid';password='LocalStrongOperatorPass2026!'
    salt=secrets.token_hex(16)
    hashed=hashlib.scrypt(password.encode(),salt=bytes.fromhex(salt),n=2**14,r=8,p=1).hex()
    with sqlite3.connect(cfg['APP_DATABASE']) as db:
        db.execute('INSERT INTO users VALUES (?,?,?,?,?)',(uuid.uuid4().hex,email,salt,hashed,'operator'))
    with httpx.Client(base_url=BASE,timeout=15) as staff:
        login=staff.post('/api/login',json={'email':email,'password':password})
        assert login.status_code==200
        staff.headers['X-CSRF-Token']=login.json()['csrf_token']
        inspected=staff.post('/api/operator/pac-commands/'+cid+'/reconcile')
        assert inspected.status_code==200,inspected.text
        assert inspected.json()['pac_execution']['status']=='SUCCEEDED'
        assert inspected.json()['outbox_state']=='ACKNOWLEDGED'
        assert inspected.json()['requires_pms_staff_reconciliation'] is False


def test_kaggle_ssh_bridge_requires_loopback_and_no_downgrade(monkeypatch):
    import application.integration as integration
    monkeypatch.setattr(integration,'MODE','kaggle_ssh')
    monkeypatch.setenv('GEMMA_API_KEY','s'*48)
    monkeypatch.setenv('GEMMA_BASE_URL','http://attacker.invalid/v1')
    with pytest.raises(Exception) as exc:integration.supervisor()
    assert getattr(exc.value,'status_code',None)==503
    monkeypatch.setenv('GEMMA_BASE_URL','http://127.0.0.1:18081/v1')
    obj=integration.supervisor()
    assert obj is not None
    assert integration.gemma_health()['mode']=='kaggle_ssh'
    # No test claims that Kaggle was reached: connection health is independent.


def test_invalid_gate_registry_is_refused(monkeypatch):
    import application.main as gateway
    monkeypatch.setenv('PARKFLOW_GATE_ROUTES_JSON',json.dumps({'invalid-gate':{'parking_id':'PARK-404','direction':'ENTRY'}}))
    with pytest.raises(RuntimeError):gateway.trusted_gates()
