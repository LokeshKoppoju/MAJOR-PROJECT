"""Live HTTP cross-module tests: start five processes with scripts/launch_test_services.py first."""
import base64,datetime,hashlib,hmac,json,os,secrets,uuid
from pathlib import Path
import httpx,pytest

ROOT=Path(__file__).resolve().parents[1]
base='http://127.0.0.1:8000'

@pytest.fixture
def client():
    try:
        health=httpx.get(base+'/health',timeout=3).json()
    except Exception:
        pytest.fail('Start the actual multi-service stack first: python scripts/launch_test_services.py')
    assert all(v=='ok' for v in health['services'].values()),health
    with httpx.Client(base_url=base,timeout=16) as c:
        email='test'+uuid.uuid4().hex+'@example.invalid';passwd='LongUniquePassword00001!'
        assert c.post('/api/register',json={'email':email,'password':passwd}).status_code==200
        login=c.post('/api/login',json={'email':email,'password':passwd})
        assert login.status_code==200
        c.headers['X-CSRF-Token']=login.json()['csrf_token']
        yield c


def window():
    a=datetime.datetime.now(datetime.timezone.utc)+datetime.timedelta(minutes=3)
    return a.isoformat(),(a+datetime.timedelta(minutes=40)).isoformat()


def vehicle(c):
    plate='TS'+uuid.uuid4().hex[:9].upper()
    r=c.post('/api/vehicles',json={'plate_number':plate,'vehicle_type':'CAR'})
    assert r.status_code==200,r.text
    return r.json()


def hold(c,v,pid,slot='A03'):
    start,end=window()
    data={'vehicle_id':v['vehicle_id'],'parking_id':pid,'slot_code':slot,'start_at':start,'end_at':end}
    review=c.post('/api/bookings/review',json=data)
    assert review.status_code==200,review.text
    receipt=review.json()['receipt']
    response=c.post('/api/bookings/confirm',json={'receipt':receipt})
    assert response.status_code==200,response.text
    assert c.post('/api/bookings/confirm',json={'receipt':receipt}).status_code==409
    return response.json()


def payment(c,rid):
    preview=c.post('/api/bookings/'+rid+'/pay/review')
    assert preview.status_code==200,preview.text
    paid=c.post('/api/bookings/'+rid+'/pay',json={'receipt':preview.json()['receipt']})
    assert paid.status_code==200,paid.text
    assert paid.json()['payment_status']=='SUCCEEDED'
    return paid.json()['qr_token']


def test_network_multi_facility_authoritative_http(client):
    a,b=window()
    r=client.post('/api/discover',json={'start_at':a,'end_at':b,'vehicle_type':'CAR','latitude':17.4408,'longitude':78.3489})
    assert r.status_code==200,r.text
    d=r.json();assert d['source']=='parking_network_http_pms'
    found={v['parking_id']:v for v in d['results']}
    assert {'PARK-001','PARK-002'}<=found.keys(),d
    assert httpx.get('http://127.0.0.1:8010/health').json()['pms_adapter']=='http'
    for id in ('PARK-001','PARK-002'):
        assert found[id]['availability']['status']=='AVAILABLE'
        assert found[id]['price_estimate']['basis']=='REQUESTED_INTERVAL'
        r=client.get('/api/availability',params={'parking_id':id,'start_at':a,'end_at':b,'vehicle_type':'CAR'})
        assert r.status_code==200 and r.json()['slots']


def test_supervisor_safety_reads_writes_replays_and_cancellation(client):
    v=vehicle(client);a,b=window()
    read=client.post('/api/assistant',json={'text':'check slot status available',
                     'context':{'parking_id':'PARK-002','slot_code':'A03'}})
    assert read.status_code==200,read.text
    doc=read.json();assert doc['plan']['adapter']=='deterministic-mock'
    assert doc['actions'][0]['status']=='EXECUTED'
    assert doc['actions'][0]['result']['slot_code']=='A03'
    attempt=client.post('/api/assistant',json={'text':'book slot',
         'context':{'parking_id':'PARK-002','slot_code':'A03','start_time':a,'end_time':b,'vehicle_id':v['vehicle_id']}})
    assert attempt.status_code==200,attempt.text
    planned=attempt.json();assert planned['plan']['intent']=='book_slot'
    assert planned['actions'][-1]['status']=='AWAITING_CONFIRMATION'
    receipt=planned['actions'][-1]['receipt']
    assert not client.get('/api/bookings').json()['reservations']
    confirmed=client.post('/api/assistant/execute',json={'receipt':receipt})
    assert confirmed.status_code==200,confirmed.text
    rid=confirmed.json()['result']['reservation_id']
    assert client.post('/api/assistant/execute',json={'receipt':receipt}).status_code==409
    assert client.get('/api/bookings/'+rid).json()['status']=='HELD'
    cancel=client.post('/api/assistant',json={'text':'cancel booking','context':{'reservation_id':rid}})
    assert cancel.status_code==200,cancel.text
    assert cancel.json()['actions'][-1]['status']=='AWAITING_CONFIRMATION'
    commit=client.post('/api/assistant/execute',json={'receipt':cancel.json()['actions'][-1]['receipt']})
    assert commit.status_code==200,commit.text
    assert commit.json()['result']['status']=='CANCELLED'
    assert client.get('/api/bookings/'+rid).json()['status']=='CANCELLED'


def test_real_pac_entry_exit_dual_facility(client):
    v=vehicle(client)
    for pid,prefix in [('PARK-001','demo-'),('PARK-002','demo2-')]:
        made=hold(client,v,pid,slot='A03')
        rid=made['reservation_id']
        qr=payment(client,rid)
        wrong=client.post('/api/gate/entry',json={'qr_token':qr,'observed_plate':v['plate_number'],'gate_id':prefix+'exit'})
        assert wrong.status_code==403
        wrongplate=client.post('/api/gate/entry',json={'qr_token':qr,'observed_plate':'FAKE5555','gate_id':prefix+'entry'})
        assert wrongplate.status_code==403
        entry=client.post('/api/gate/entry',json={'qr_token':qr,'observed_plate':v['plate_number'],'gate_id':prefix+'entry'})
        assert entry.status_code==200,entry.text
        assert entry.json()['pac_acknowledged'] is True
        assert entry.json()['session_status']=='ACTIVE'
        active=client.get('/api/bookings/'+rid).json()
        assert active['session']['status']=='ACTIVE'
        replay=client.post('/api/gate/entry',json={'qr_token':qr,'observed_plate':v['plate_number'],'gate_id':prefix+'entry'})
        assert replay.status_code in (200,409)
        if replay.status_code==200:assert replay.json().get('barrier_opened') is False
        exit=client.post('/api/gate/exit',json={'qr_token':qr,'observed_plate':v['plate_number'],'gate_id':prefix+'exit'})
        assert exit.status_code==200,exit.text
        assert exit.json()['pac_acknowledged'] is True
        assert client.get('/api/bookings/'+rid).json()['status']=='COMPLETED'
        assert client.post('/api/gate/exit',json={'qr_token':qr,'observed_plate':v['plate_number'],'gate_id':prefix+'exit'}).status_code==409
        # Linked specialist jobs must exist for the real gateway/PMS/PAC operations.
        import sqlite3
        user=client.get('/api/me').json()['id']
        with sqlite3.connect(ROOT/'runtime_data'/'integration'/'users.sqlite') as db:
            for direction, specialist in [('entry','access'),('exit','exit')]:
                run=db.execute("SELECT run_id FROM agent_runs WHERE user_id=? AND intent=? AND status='COMPLETED' ORDER BY rowid DESC LIMIT 1",(user,'gate_'+direction)).fetchone()
                assert run is not None
                edges={(agent,parent) for agent,parent in db.execute('SELECT agent_id,parent_agent FROM agent_events WHERE run_id=?',run)}
                assert {(specialist,'credential'),('session',specialist),('notification','session')}<=edges

    h=httpx.get('http://127.0.0.1:8003/api/v1/gates').json()
    assert len(h)>=4
    with __import__('sqlite3').connect(ROOT/'runtime_data/integration/pac.sqlite') as db:
        assert db.execute('select count(*) from command_idempotency').fetchone()[0]>=4


def test_unowned_and_csrf_denied(client):
    v=vehicle(client)
    a,b=window()
    assert client.post('/api/bookings/review',json={'parking_id':'PARK-001','slot_code':'A03','vehicle_id':'another-user-id','start_at':a,'end_at':b}).status_code==403
    good=client.headers['X-CSRF-Token'];client.headers.pop('X-CSRF-Token')
    assert client.post('/api/vehicles',json={'plate_number':'TS99112233','vehicle_type':'CAR'}).status_code==403
    client.headers['X-CSRF-Token']=good
    assert client.post('/api/assistant/execute',json={'receipt':'not-a-receipt'}).status_code==409
    assert client.get('/api/operator/operations').status_code==403
    assert client.get('/api/bookings/not-owned-by-user/exit-quote').status_code==404


def test_vehicle_edit_delete_and_booking_overlap(client):
    v=vehicle(client)
    fresh='TS'+uuid.uuid4().hex[:9].upper()
    r=client.patch('/api/vehicles/'+v['vehicle_id'],json={'plate_number':fresh,'vehicle_type':'CAR'})
    assert r.status_code==200,r.text
    v['plate_number']=fresh
    made=hold(client,v,'PARK-001','A01')
    assert client.delete('/api/vehicles/'+v['vehicle_id']).status_code==409
    assert client.patch('/api/vehicles/'+v['vehicle_id'],json={'plate_number':'TS33445566','vehicle_type':'CAR'}).status_code==409
    # PMS enforces overlap even when the gateway did not reserve the slot in discovery.
    r=client.post('/api/bookings/review',json={'vehicle_id':v['vehicle_id'],'parking_id':'PARK-001',
                    'slot_code':'A01','start_at':made['start_at'],'end_at':made['end_at']})
    assert r.status_code==409
    receipt=client.post('/api/bookings/'+made['reservation_id']+'/cancel/review')
    assert receipt.status_code==200,receipt.text
    assert client.post('/api/bookings/'+made['reservation_id']+'/cancel',json={'receipt':receipt.json()['receipt']}).status_code==200
    assert client.delete('/api/vehicles/'+v['vehicle_id']).status_code==200


def test_pac_signature_binding_and_nonce_replay():
    secret=json.loads((ROOT/'runtime_data/integration/test-env.json').read_text())['PAC_SIGNING_SECRET']
    issued=int(__import__('time').time()*1000)
    def sign(payload):
        raw=json.dumps(payload,separators=(',',':'),sort_keys=True).encode()
        return base64.urlsafe_b64encode(hmac.new(secret.encode(),raw,hashlib.sha256).digest()).decode().rstrip('=')
    cmd={'command_id':'test-'+uuid.uuid4().hex,'nonce':secrets.token_urlsafe(18),'parking_id':'PARK-001',
         'gate_id':'demo-entry','direction':'ENTRY','action':'OPEN','issued_at_ms':issued,
         'expires_at_ms':issued+6000,'key_id':'pms-key-1','authorization_ref':'negative-test'}
    url='http://127.0.0.1:8003/api/v1/gates/demo-entry/open'
    assert httpx.post(url,json=cmd,headers={'X-Access-Signature':'invalid'},timeout=4).status_code==403
    wrong={**cmd,'parking_id':'PARK-002'}
    assert httpx.post(url,json=wrong,headers={'X-Access-Signature':sign(wrong)},timeout=4).status_code==403
    assert httpx.post(url,json=cmd,headers={'X-Access-Signature':sign(cmd)},timeout=4).status_code==200
    replay={**cmd,'command_id':'test-'+uuid.uuid4().hex}
    assert httpx.post(url,json=replay,headers={'X-Access-Signature':sign(replay)},timeout=4).status_code==403
    expired={**cmd,'command_id':'test-'+uuid.uuid4().hex,'nonce':secrets.token_urlsafe(18),
             'issued_at_ms':issued-30000,'expires_at_ms':issued-20000}
    assert httpx.post(url,json=expired,headers={'X-Access-Signature':sign(expired)},timeout=4).status_code==403
    # All direct gate commands must be paired with an independently signed close.
    closed={**cmd,'command_id':'closed-'+uuid.uuid4().hex,'nonce':secrets.token_urlsafe(18),
            'issued_at_ms':int(__import__('time').time()*1000),'expires_at_ms':int(__import__('time').time()*1000)+6000,'action':'CLOSE'}
    rc=httpx.post('http://127.0.0.1:8003/api/v1/gates/demo-entry/close',json=closed,headers={'X-Access-Signature':sign(closed)},timeout=4)
    assert rc.status_code==200,rc.text
    assert rc.json()['status']=='CLOSED'



def test_operator_sensor_occupancy_and_reconciliation(client):
    import sqlite3,time,hashlib
    from pathlib import Path
    cfg=json.loads((ROOT/'runtime_data/integration/test-env.json').read_text())
    email='operator'+uuid.uuid4().hex+'@example.invalid';password='LocalStrongOperatorPassword!023'
    salt=secrets.token_hex(16)
    password_hash=hashlib.scrypt(password.encode(),salt=bytes.fromhex(salt),n=2**14,r=8,p=1).hex()
    with sqlite3.connect(cfg['APP_DATABASE']) as db:
        db.execute('INSERT INTO users VALUES (?,?,?,?,?)',(uuid.uuid4().hex,email,salt,password_hash,'operator'))
    with httpx.Client(base_url=base,timeout=20) as admin:
        r=admin.post('/api/login',json={'email':email,'password':password})
        assert r.status_code==200,r.text
        admin.headers['X-CSRF-Token']=r.json()['csrf_token']
        event={'event_id':str(uuid.uuid4()),'parking_id':'PARK-001','slot_code':'A03',
               'source':'simulated-camera-A','observed_state':'UNKNOWN','source_time':int(time.time())}
        assert client.post('/api/operator/observations',json=event).status_code==403
        result=admin.post('/api/operator/observations',json=event)
        assert result.status_code==200,result.text
        assert result.json()['authoritative_booking_changed'] is False
        assert admin.post('/api/operator/observations',json=event).status_code==409
        dashboard=admin.get('/api/operator/occupancy')
        assert dashboard.status_code==200,dashboard.text
        assert dashboard.json()['facilities']['PARK-001']['authoritative_active_sessions']>=0
        assert {'parking_id':'PARK-001','slot_code':'A03'} in dashboard.json()['unknown']
        assert 'occupancy' in admin.get('/api/operator/operations').json()
        assert admin.get('/api/operator/operations').json()['gates'] is not None
        # Actual PMS staff fallback still crosses the signed PAC controller boundary.
        v=vehicle(client)
        booked=hold(client,v,'PARK-001',slot='EV01')
        _=payment(client,booked['reservation_id'])
        gate={'parking_id':'PARK-001','reservation_id':booked['reservation_id'],
              'observed_plate':v['plate_number'],'gate_id':'demo-entry','direction':'ENTRY',
              'verification_method':'BOOKING_DETAILS','verification_reference':'staff-review-123',
              'reason':'Customer lost access to original credential; staff verified booking data'}
        assert client.post('/api/operator/access-fallback',json=gate).status_code==403
        wrong={**gate,'gate_id':'demo-exit'}
        assert admin.post('/api/operator/access-fallback',json=wrong).status_code==403
        fallback=admin.post('/api/operator/access-fallback',json=gate)
        assert fallback.status_code==200,fallback.text
        assert fallback.json()['staff_fallback'] is True
        assert fallback.json()['barrier_opened'] is True
        assert client.get('/api/bookings/'+booked['reservation_id']).json()['session']['status']=='ACTIVE'


def test_controller_failure_no_false_pms_session_and_audited_recovery(client):
    v=vehicle(client)
    made=hold(client,v,'PARK-002','EV01')
    rid=made['reservation_id'];qr=payment(client,rid)
    cfg=json.loads((ROOT/'runtime_data/integration/test-env.json').read_text())
    url='http://127.0.0.1:8003'
    with httpx.Client(base_url=url,timeout=5,headers={'X-Admin-Token':cfg['PAC_ADMIN_TOKEN']}) as admin:
        r=admin.post('/api/v1/admin/controllers/CTRL-E2/fail-next')
        assert r.status_code==200,r.text
    rejected=client.post('/api/gate/entry',json={'qr_token':qr,'observed_plate':v['plate_number'],'gate_id':'demo2-entry'})
    assert rejected.status_code>=400,rejected.text
    booking=client.get('/api/bookings/'+rid).json()
    assert booking.get('session') is None or booking['session'].get('status')!='ACTIVE'
    with httpx.Client(base_url=url,timeout=5,headers={'X-Admin-Token':cfg['PAC_ADMIN_TOKEN']}) as admin:
        assert next(g for g in admin.get('/api/v1/gates').json() if g['gate_id']=='demo2-entry')['state']=='FAULT'
        recovery=admin.post('/api/v1/admin/gates/demo2-entry/recover')
        assert recovery.status_code==200,recovery.text
        assert recovery.json()['controller_confirmed']
    # Do not silently retry an ambiguous PMS operation: an audited operator
    # must decide whether to issue a new authorized access request.
    assert client.get('/api/bookings/'+rid).json()['status']=='CONFIRMED'
