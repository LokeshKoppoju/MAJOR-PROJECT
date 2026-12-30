"""New master-prompt workflow regressions. Requires scripts/launch_test_services.py."""
from __future__ import annotations
import datetime,hashlib,json,secrets,sqlite3,time,uuid,os,pathlib,subprocess,sys
import httpx,pytest
from test_cross_module_e2e import client,vehicle,hold,payment,window
ROOT=pathlib.Path(__file__).resolve().parents[1]
BASE='http://127.0.0.1:8000'
USER_DB=ROOT/'runtime_data/integration/users.sqlite'

def provision(role='operator',agency=None,staff_role='manager'):
    email='portal-'+uuid.uuid4().hex+'@example.invalid';pw='VeryStrongLocalPassword!2026'
    salt=secrets.token_hex(16);uid=uuid.uuid4().hex
    hashed=hashlib.scrypt(pw.encode(),salt=bytes.fromhex(salt),n=2**14,r=8,p=1).hex()
    with sqlite3.connect(USER_DB,timeout=15) as db:
        db.execute('INSERT INTO users VALUES (?,?,?,?,?)',(uid,email,salt,hashed,role))
        if agency:db.execute('INSERT INTO agency_staff VALUES (?,?,?)',(uid,agency,staff_role))
    c=httpx.Client(base_url=BASE,timeout=16)
    r=c.post('/api/login',json={'email':email,'password':pw})
    assert r.status_code==200,r.text
    c.headers['X-CSRF-Token']=r.json()['csrf_token']
    return c

@pytest.fixture
def platform_admin():
    c=provision()
    yield c
    c.close()


def test_admin_agents_handoffs_and_verified_tool_results(client,platform_admin):
    assert client.get('/api/admin/agents').status_code==403
    registry=platform_admin.get('/api/admin/agents')
    assert registry.status_code==200,registry.text
    names={a['id'] for a in registry.json()['agents']}
    from application.agent_runtime import AGENTS
    assert names == set(AGENTS) and {'conversation','supervisor','intent','discovery','availability','reservation','payment','operations','support','monitoring','access','exit','platform_diagnostics'} <= names
    response=client.post('/api/assistant',json={'text':'check slot status',
           'context':{'parking_id':'PARK-002','slot_code':'A03'}})
    assert response.status_code==200,response.text
    doc=response.json();assert doc['actions'][0]['tool']=='get_slot_status'
    assert doc['actions'][0]['result']['slot_code']=='A03'
    assert doc['run_id']
    trace=platform_admin.get('/api/admin/agent-runs/'+doc['run_id'])
    assert trace.status_code==200,trace.text
    events=trace.json()['events']
    assert {'conversation','supervisor','intent','operations'}<={x['agent_id'] for x in events}
    assert any(x['event']=='INTENT_RESULT' and x['agent_id']=='intent' and x['parent_agent']=='supervisor' for x in events)
    assert any(x['event']=='TOOL_RESULT' and x['agent_id']=='operations' for x in events)
    assert trace.json()['run']['status']=='COMPLETED'
    assert client.get('/api/admin/agent-runs/'+doc['run_id']).status_code==403



def test_assistant_discovery_ranks_real_network_evidence(client,platform_admin):
    begin=datetime.datetime.now(datetime.timezone.utc)+datetime.timedelta(days=3)
    end=begin+datetime.timedelta(minutes=45)
    response=client.post('/api/assistant',json={'text':'Find parking in Hyderabad for a car',
        'context':{'origin':'Hyderabad','vehicle_type':'CAR','start_time':begin.isoformat(),'end_time':end.isoformat()}})
    assert response.status_code==200,response.text
    doc=response.json()
    action=doc['actions'][0]
    assert action['status']=='EXECUTED' and action['tool']=='search_parking'
    assert action['result']['source']=='parking_network_http_pms'
    assert {'PARK-001','PARK-002'} <= {r['parking_id'] for r in action['result']['results']}
    assert doc['rankings'] and all(r['source']=='parking_network' for r in doc['rankings'])
    trace=platform_admin.get('/api/admin/agent-runs/'+doc['run_id'])
    assert trace.status_code==200,trace.text
    events={e['event']:e for e in trace.json()['events']}
    assert events['TOOL_RESULT']['agent_id']=='discovery'
    assert events['RANKED_VERIFIED_CANDIDATES']['parent_agent']=='discovery'
    assert (json.loads(events['TOOL_RESULT']['details'])['job_id']
            == json.loads(events['RANKED_VERIFIED_CANDIDATES']['details'])['upstream_job_id'])


def test_assistant_context_followup_and_reset(client):
    a=client.post('/api/assistant',json={'text':'check slot status','context':{'parking_id':'PARK-001','slot_code':'A02'}})
    assert a.status_code==200,a.text
    b=client.post('/api/assistant',json={'text':'check slot status','context':{}})
    assert b.status_code==200,b.text
    assert b.json()['actions'][0]['result']['slot_code']=='A02'
    reset=client.delete('/api/assistant/context')
    assert reset.status_code==200,reset.text
    c=client.post('/api/assistant',json={'text':'check slot status','context':{}})
    assert c.status_code==200 and c.json()['status']=='NEEDS_CLARIFICATION'


def test_qr_generation_is_owned_and_paid(client):
    v=vehicle(client)
    start=datetime.datetime.now(datetime.timezone.utc)+datetime.timedelta(days=2)
    a,b=start.isoformat(),(start+datetime.timedelta(minutes=45)).isoformat()
    available=client.get('/api/availability',params={'parking_id':'PARK-001','vehicle_type':'CAR','start_at':a,'end_at':b})
    assert available.status_code==200,available.text
    slots=available.json().get('slots',[])
    if not slots:pytest.skip('No free slot for this already-seeded test interval')
    rv=client.post('/api/bookings/review',json={'parking_id':'PARK-001','vehicle_id':v['vehicle_id'],
                'slot_code':slots[0]['slot_code'],'start_at':a,'end_at':b})
    assert rv.status_code==200,rv.text
    h=client.post('/api/bookings/confirm',json={'receipt':rv.json()['receipt']})
    assert h.status_code==200,h.text
    rid=h.json()['reservation_id'];token=payment(client,rid)
    image=client.post('/api/credentials/qr',json={'qr_token':token})
    assert image.status_code==200,image.text[:300] if image.status_code!=200 else ''
    assert image.headers['content-type']=='image/png'
    assert image.content[:8]==b'\x89PNG\r\n\x1a\n'
    assert client.post('/api/credentials/qr',json={'qr_token':'not-valid-token-is-long-enough'}).status_code==403
    other=provision('customer')
    try:assert other.post('/api/credentials/qr',json={'qr_token':token}).status_code==403
    finally:other.close()


def test_agency_tenant_isolation_and_admin_onboarding(platform_admin):
    agencies=[]
    for pid in ('PARK-001','PARK-002'):
        with sqlite3.connect(USER_DB) as db:
            row=db.execute('SELECT agency_id FROM agency_facilities WHERE parking_id=?',(pid,)).fetchone()
        if row:agency=row[0]
        else:
            agency='test-'+uuid.uuid4().hex[:10]
            resp=platform_admin.post('/api/admin/agencies',json={'agency_id':agency,'name':'Test '+pid,'facilities':[pid]})
            assert resp.status_code==200,resp.text
        agencies.append(agency)
    first=provision('agency',agencies[0]);second=provision('agency',agencies[1])
    try:
        assert first.get('/api/me').json()['role']=='agency'
        assert first.get('/api/agency/facilities/PARK-001/dashboard').status_code==200
        assert first.get('/api/agency/facilities/PARK-002/dashboard').status_code==403
        assert second.get('/api/agency/facilities/PARK-001/dashboard').status_code==403
        assert second.get('/api/agency/facilities/PARK-002/dashboard').status_code==200
        assert first.get('/api/vehicles').status_code==403
        assert first.get('/api/bookings').status_code==403
        assert first.get('/api/operator/operations').status_code==403
        assert first.get('/api/admin/overview').status_code==403
        assert platform_admin.get('/api/admin/overview').status_code==200
        assert first.patch('/api/agency/facilities/PARK-002',json={'name':'EVIL'}).status_code==403
        assert first.patch('/api/agency/facilities/PARK-001',json={'name':'Metro Verified'}).status_code==200
        # The rename reaches the shared Network directory. Restore it for later tests.
        from application.facility_directory import directory
        assert any(row['name']=='Metro Verified' for row in directory())
        assert first.patch('/api/agency/facilities/PARK-001',json={'name':'Central Metro Parking'}).status_code==200
        assert any(row['name']=='Central Metro Parking' for row in directory())
        assert platform_admin.get('/api/admin/agencies').status_code==200
        assert first.get('/api/agency/facilities/PARK-001/reconciliation').status_code==200
    finally:first.close();second.close()


def test_portal_server_real_http_and_login_bridge(platform_admin):
    for mode,port in [('agency',3001),('admin',3002)]:
        env={**os.environ,'PARKFLOW_PORTAL':mode}
        proc=subprocess.Popen([sys.executable,'-m','uvicorn','application.portal_server:app',
            '--host','127.0.0.1','--port',str(port)],cwd=ROOT,env=env,
            stdout=subprocess.DEVNULL,stderr=subprocess.STDOUT)
        try:
            for _ in range(50):
                try:
                    if httpx.get(f'http://127.0.0.1:{port}/health',timeout=1).status_code==200:break
                except httpx.HTTPError:time.sleep(.1)
            else:pytest.fail(mode+' portal failed to start')
            r=httpx.get(f'http://127.0.0.1:{port}/')
            assert r.status_code==200 and 'ParkFlow' in r.text
            assert httpx.get(f'http://127.0.0.1:{port}/static/portals.css').status_code==200
            with httpx.Client(base_url=f'http://127.0.0.1:{port}',timeout=8) as portal:
                noauth=portal.get('/api/admin/overview' if mode=='admin' else '/api/agency/facilities')
                assert noauth.status_code==401
                # A copied customer/gateway cookie is not a portal session.
                portal.cookies.update(platform_admin.cookies)
                assert portal.get('/api/me').status_code==401
                email=platform_admin.get('/api/me').json()['email']
                if mode=='agency':
                    assert portal.post('/api/login',json={'email':email,'password':'VeryStrongLocalPassword!2026'}).status_code==401
                    agency=provision(role='agency')
                    try:email=agency.get('/api/me').json()['email']
                    finally:agency.close()
                logged=portal.post('/api/login',json={'email':email,'password':'VeryStrongLocalPassword!2026'})
                assert logged.status_code==200,logged.text
                assert 'parkflow_'+mode+'_session=' in logged.headers['set-cookie']
                assert portal.get('/api/me').status_code==200
                assert portal.get('/api/csrf').status_code==200
                if mode=='admin':assert portal.get('/api/admin/agents').status_code==200
                else:assert portal.get('/api/admin/agents').status_code==404
        finally:
            proc.terminate()
            try:proc.wait(timeout=8)
            except subprocess.TimeoutExpired:proc.kill();proc.wait(timeout=3)


def test_voice_and_portal_frontend_static_contracts():
    customer=(ROOT/'application/static/index.html').read_text()
    agency=(ROOT/'application/static/agency.html').read_text()
    admin=(ROOT/'application/static/admin.html').read_text()
    assert 'SpeechRecognition' in customer and 'SpeechSynthesisUtterance' in customer
    assert "'/api/assistant/chat'" in customer and 'renderCredentialQr' in customer
    assert "'/api/agency/facilities'" in agency
    assert "'/api/admin/agents'" in admin

def ensure_assigned_admin(platform_admin,pid):
    with sqlite3.connect(USER_DB) as db:
        row=db.execute('SELECT agency_id FROM agency_facilities WHERE parking_id=?',(pid,)).fetchone()
    if row:return row[0]
    agency='agency-'+uuid.uuid4().hex[:10]
    r=platform_admin.post('/api/admin/agencies',json={'agency_id':agency,'name':'Managed '+pid,'facilities':[pid]})
    assert r.status_code==200,r.text
    return agency


def test_agency_live_slot_changes_tenant_denial_and_suspend(platform_admin):
    agency=ensure_assigned_admin(platform_admin,'PARK-001')
    staff=provision('agency',agency)
    try:
        code='T'+uuid.uuid4().hex[:9].upper()
        added=staff.post('/api/agency/facilities/PARK-001/slots',json={
            'slot_code':code,'floor':'G','zone':'TEST','vehicle_type':'CAR',
            'operational_status':'ACTIVE','features':['COVERED']})
        assert added.status_code in (200,201),added.text
        assert staff.post('/api/agency/facilities/PARK-002/slots',json={'slot_code':'BAD01'}).status_code==403
        edited=staff.patch('/api/agency/facilities/PARK-001/slots/'+code,json={'operational_status':'MAINTENANCE'})
        assert edited.status_code==200,edited.text
        actual=staff.get('/api/agency/facilities/PARK-001/dashboard').json()
        assert next(x for x in actual['slots']['slots'] if x['slot_code']==code)['operational_status']=='MAINTENANCE'
        restore=staff.patch('/api/agency/facilities/PARK-001/slots/'+code,json={'operational_status':'ACTIVE'})
        assert restore.status_code==200,restore.text
        status=platform_admin.patch('/api/admin/agencies/'+agency+'/status',json={'status':'SUSPENDED','reason':'Verification of staff suspension'})
        assert status.status_code==200,status.text
        assert staff.get('/api/agency/facilities/PARK-001/dashboard').status_code==403
        restored=platform_admin.patch('/api/admin/agencies/'+agency+'/status',json={'status':'ACTIVE','reason':'Verification passed; restore tenant service'})
        assert restored.status_code==200,restored.text
        assert staff.get('/api/agency/facilities/PARK-001/dashboard').status_code==200
    finally:staff.close()


def test_agency_credential_read_only_and_wrong_facility(client,platform_admin):
    agency=ensure_assigned_admin(platform_admin,'PARK-002')
    staff=provision('agency',agency)
    try:
        v=vehicle(client)
        start=datetime.datetime.now(datetime.timezone.utc)+datetime.timedelta(days=3)
        a,b=start.isoformat(),(start+datetime.timedelta(minutes=40)).isoformat()
        available=client.get('/api/availability',params={'parking_id':'PARK-002','vehicle_type':'CAR','start_at':a,'end_at':b})
        assert available.status_code==200
        slots=available.json()['slots']
        if not slots:pytest.skip('No currently available demo slot for credential test interval')
        proposal=client.post('/api/bookings/review',json={'parking_id':'PARK-002','vehicle_id':v['vehicle_id'],
                                            'slot_code':slots[0]['slot_code'],'start_at':a,'end_at':b})
        assert proposal.status_code==200,proposal.text
        held=client.post('/api/bookings/confirm',json={'receipt':proposal.json()['receipt']})
        assert held.status_code==200,held.text
        rid=held.json()['reservation_id'];token=payment(client,rid)
        valid=staff.post('/api/agency/facilities/PARK-002/credential-check',json={'qr_token':token,'observed_plate':v['plate_number']})
        assert valid.status_code==200,valid.text
        assert valid.json()['credential_recognized'] and valid.json()['reservation_id']==rid
        assert staff.post('/api/agency/facilities/PARK-002/credential-check',json={
            'qr_token':token,'observed_plate':'WRONG1234'}).status_code==403
        assert staff.post('/api/agency/facilities/PARK-001/credential-check',json={'qr_token':token}).status_code==403
        assert client.post('/api/agency/facilities/PARK-002/credential-check',json={'qr_token':token}).status_code==403
        assert staff.post('/api/agency/facilities/PARK-002/verified-manual-access',json={
            'reservation_id':rid,'observed_plate':v['plate_number'],'gate_id':'demo-entry',
            'direction':'ENTRY','verification_method':'BOOKING_DETAILS','verification_reference':'test-2026',
            'reason':'Test attempted cross-facility gate'}).status_code==403
    finally:staff.close()


def test_customer_profile_email_password_change_revoke(client):
    old=client.get('/api/profile')
    assert old.status_code==200,old.text
    invalid=client.patch('/api/profile',json={'email':'changed'+uuid.uuid4().hex+'@example.invalid','current_password':'invalidpassword'})
    assert invalid.status_code==403
    new_email='updated'+uuid.uuid4().hex+'@example.invalid'
    result=client.patch('/api/profile',json={'email':new_email,'current_password':'LongUniquePassword00001!'})
    assert result.status_code==200,result.text
    assert client.get('/api/profile').json()['email']==new_email
    rotated=client.post('/api/profile/password',json={'current_password':'LongUniquePassword00001!',
                                                      'new_password':'NewSecurePasswordABC12345!'})
    assert rotated.status_code==200,rotated.text
    assert client.get('/api/me').status_code==401
    assert client.post('/api/login',json={'email':new_email,'password':'LongUniquePassword00001!'}).status_code==401
    relogin=client.post('/api/login',json={'email':new_email,'password':'NewSecurePasswordABC12345!'})
    assert relogin.status_code==200,relogin.text
    client.headers['X-CSRF-Token']=relogin.json()['csrf_token']
    assert client.get('/api/profile').status_code==200
