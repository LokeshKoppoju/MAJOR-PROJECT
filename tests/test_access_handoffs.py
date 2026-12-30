"""Customer gate specialists preserve the trusted boundary and correlate evidence."""
from contextlib import nullcontext
from dataclasses import dataclass
from hashlib import sha256
import json
import sqlite3

from fastapi import HTTPException
import pytest

from application.access_handoffs import run_customer_gate

ACTOR={'id':'customer-1'}
OTHER={'id':'customer-2'}
TOKEN='private-token-for-test-fixture'
PLATE='TESTPRIVATE99'
RID='private-reservation-reference'
SESSION='private-session-reference'
PID='PARK-001'
DIGEST=lambda raw: sha256(raw.encode()).hexdigest()


@dataclass
class Scan:
    qr_token: str
    observed_plate: str
    gate_id: str

    def model_dump(self):
        return vars(self)


@pytest.fixture
def store():
    db=sqlite3.connect(':memory:',isolation_level=None)
    db.row_factory=sqlite3.Row
    db.executescript("""
    CREATE TABLE credentials(qr_hash TEXT,user_id TEXT,parking_id TEXT,reservation_id TEXT);
    CREATE TABLE agent_runs(run_id TEXT,user_id TEXT,status TEXT,intent TEXT,started_at INTEGER,finished_at INTEGER);
    CREATE TABLE agent_events(id INTEGER PRIMARY KEY,run_id TEXT,agent_id TEXT,event TEXT,status TEXT,
                              created_at INTEGER,details TEXT,parent_agent TEXT);
    """)
    db.execute('INSERT INTO credentials VALUES (?,?,?,?)',(DIGEST(TOKEN),ACTOR['id'],PID,RID))
    try:
        yield db,lambda:nullcontext(db)
    finally:
        db.close()


def execute(dbconn,actor,direction,pms_call):
    return run_customer_gate(dbconn,actor,direction,Scan(TOKEN,PLATE,'demo-'+direction),
                             digest=DIGEST,gate_routes={'demo-entry':(PID,'ENTRY'),'demo-exit':(PID,'EXIT')},
                             pms_call=pms_call)


@pytest.mark.parametrize('direction,gate_agent,session_status,reservation_status,event_type',[
    ('entry','access','ACTIVE','CONFIRMED','ENTRY_CONFIRMED'),
    ('exit','exit','CLOSED','COMPLETED','SESSION_COMPLETED'),
])
def test_successful_gate_confirms_pms_state_and_persisted_notification(
        store, direction, gate_agent,session_status,reservation_status,event_type):
    db,dbconn=store
    calls=[]
    def pms(actor,method,path,body=None,parking_id=PID,device=False):
        assert actor==ACTOR and parking_id==PID
        calls.append((method,path,device))
        if path=='/reservations/'+RID:
            return {'reservation_id':RID,'vehicle_plate':PLATE,'slot_code':'A02',
                    'status':reservation_status,'session':{'session_id':SESSION,'status':session_status}}
        if path=='/vehicles':
            return {'vehicles':[{'plate_number':PLATE}]}
        if path=='/access/'+direction:
            assert body=={'qr_token':TOKEN,'observed_plate':PLATE,'gate_id':'demo-'+direction}
            return {'barrier_opened':True,'session_id':SESSION,'gate_command':{'gate_status':'OPENED'}}
        assert path=='/notifications'
        return {'notifications':[{'reservation_id':RID,'event_type':event_type,'message':'private user notification'}]}

    flow=execute(dbconn,ACTOR,direction,pms)
    assert flow.pac_acknowledged and flow.parking_id==PID and flow.slot_code=='A02'
    assert calls==[('GET','/reservations/'+RID,False),('GET','/vehicles',False),
                   ('POST','/access/'+direction,True),('GET','/reservations/'+RID,False),('GET','/notifications',False)]
    events={row['event']:dict(row) for row in db.execute('SELECT * FROM agent_events')}
    gate=events['AUTHORITATIVE_GATE_RESULT']
    session=events['SESSION_EVIDENCE_RESULT']
    notification=events['NOTIFICATION_EVIDENCE_RESULT']
    assert gate['agent_id']==gate_agent and gate['parent_agent']=='credential'
    assert session['agent_id']=='session' and session['parent_agent']==gate_agent
    assert json.loads(gate['details'])['job_id']==json.loads(session['details'])['upstream_job_id']
    assert notification['status']=='OK' and notification['parent_agent']=='session'
    assert json.loads(notification['details'])['notification_type']==event_type
    assert db.execute('SELECT status FROM agent_runs').fetchone()[0]=='COMPLETED'
    joined=json.dumps(events)
    assert not any(secret in joined or secret in repr(flow)
                   for secret in [TOKEN,DIGEST(TOKEN),PLATE,RID,SESSION,'private user notification'])


def test_unowned_credential_stops_before_pms_or_gate(store):
    db,dbconn=store
    def pms(*args,**kwargs):
        pytest.fail('unowned credential reached PMS')
    with pytest.raises(HTTPException) as exc:
        execute(dbconn,OTHER,'entry',pms)
    assert exc.value.status_code==403
    assert db.execute('SELECT status FROM agent_runs').fetchone()[0]=='REJECTED'
    assert not db.execute("SELECT id FROM agent_events WHERE agent_id='access'").fetchall()


@pytest.mark.parametrize('scenario,final_state,post_calls',[
    ('pms-write-error','UNCERTAIN',1),
    ('no-new-open','NO_NEW_ACCESS',1),
    ('post-ack-read-error','ACKNOWLEDGED_SESSION_UNVERIFIED',1),
])
def test_gate_job_is_not_replayed_on_missing_evidence(store,scenario,final_state,post_calls):
    db,dbconn=store
    calls=[]
    def pms(actor,method,path,body=None,parking_id=PID,device=False):
        calls.append((method,path))
        if path=='/reservations/'+RID:
            if calls.count(('GET',path))>1:
                raise HTTPException(503,'temporary unavailable')
            return {'reservation_id':RID,'vehicle_plate':PLATE,'slot_code':'A02'}
        if path=='/vehicles':
            return {'vehicles':[{'plate_number':PLATE}]}
        assert path=='/access/entry'
        if scenario=='pms-write-error':
            raise HTTPException(503,'unknown gate result')
        if scenario=='no-new-open':
            return {'barrier_opened':False,'idempotent':True}
        return {'barrier_opened':True,'session_id':SESSION,'gate_command':{'gate_status':'OPENED'}}
    if scenario=='pms-write-error':
        with pytest.raises(HTTPException):
            execute(dbconn,ACTOR,'entry',pms)
    else:
        flow=execute(dbconn,ACTOR,'entry',pms)
        assert flow.pac_acknowledged is (scenario=='post-ack-read-error')
    assert calls.count(('POST','/access/entry'))==post_calls
    assert ('GET','/notifications') not in calls
    assert db.execute('SELECT status FROM agent_runs').fetchone()[0]==final_state
