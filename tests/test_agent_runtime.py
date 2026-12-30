"""Every registered agent has a declared bounded tool contract; no model-selected tool
can execute unless assigned to that specialist. Uses in-memory fake executor only in
unit tests; real PMS/PAC execution is covered by cross-module tests."""
import sqlite3,pytest,uuid
from application.agent_runtime import AGENTS,dispatch,record,start,finish,run_message
from fastapi import HTTPException

class Transaction:
    def __init__(self,c):self.c=c
    def __enter__(self):return self.c
    def __exit__(self,*args):return False

def memory_db():
    db=sqlite3.connect(':memory:');db.row_factory=sqlite3.Row
    db.executescript('''CREATE TABLE agent_runs(run_id TEXT,user_id TEXT,status TEXT,intent TEXT,started_at INTEGER,finished_at INTEGER);
                    CREATE TABLE agent_events(id INTEGER PRIMARY KEY,run_id TEXT,agent_id TEXT,event TEXT,status TEXT,created_at INTEGER,details TEXT,parent_agent TEXT);''')
    return lambda:Transaction(db),db

@pytest.mark.parametrize('agent_id',sorted(AGENTS))
def test_each_agent_has_a_bounded_schema_and_registered_identity(agent_id):
    a=AGENTS[agent_id]
    assert a.id==agent_id and a.version and a.purpose
    assert a.timeout_seconds<=30 and a.max_steps<=6
    assert len(a.tools)==len(set(a.tools))


def test_tool_registry_rejects_cross_agent_calls():
    conn,db=memory_db();user={'id':'customer-A'};run=start(conn,user,'check a booking')
    called=[]
    def fake_prepare(user,tool,args,**kwargs):
        called.append(tool);return {'status':'EXECUTED','result':{'slot_code':args['slot_code']}}
    with pytest.raises(HTTPException) as error:
        dispatch(conn,run,'conversation','create_hold',{},fake_prepare,user)
    assert error.value.status_code==403 and called==[]
    valid=dispatch(conn,run,'operations','get_slot_status',{'parking_id':'PARK-001','slot_code':'A03'},fake_prepare,user)
    assert called==['get_slot_status'] and valid['status']=='EXECUTED'
    assert db.execute("select count(*) from agent_events where event='TOOL_RESULT'").fetchone()[0]==1


def test_supervisor_handoff_exposes_real_status_not_model_claim():
    conn,db=memory_db();user={'id':'customer-B'}
    def plan(text,ctx):return {'status':'READY_FOR_SAFETY_REVIEW','intent':'check_slot_status','request_id':uuid.uuid4().hex,
                              'proposed_tool_calls':[{'tool':'get_slot_status','arguments':{'parking_id':'PARK-001','slot_code':'A03'},'phase':'read'}]}
    def prepare(u,tool,args,**kwargs):return {'status':'EXECUTED','tool':tool,'result':{'slot_code':args['slot_code'],'operational_status':'ACTIVE'}}
    response=run_message(conn,user,'check slot',{},plan,prepare)
    assert response['actions'][0]['result']['slot_code']=='A03'
    assert {'conversation','supervisor','operations'}<={x['agent_id'] for x in db.execute('select agent_id from agent_events')}
    assert db.execute('select status from agent_runs').fetchone()[0]=='COMPLETED'


def test_ambiguity_executes_no_tools():
    conn,db=memory_db();user={'id':'customer-C'};calls=[]
    def plan(text,ctx):return {'status':'NEEDS_CLARIFICATION','intent':'book_slot','explanation':'Missing slot','clarification_questions':['Which slot?'],'proposed_tool_calls':[]}
    def prepare(*args,**kwargs):calls.append(1);raise AssertionError('Never invoked')
    result=run_message(conn,user,'book',{},plan,prepare)
    assert result['status']=='NEEDS_CLARIFICATION' and not calls
    assert db.execute('select status from agent_runs').fetchone()[0]=='WAITING_FOR_USER'


def test_intent_discovery_and_recommendation_exchange_verified_data():
    import json
    from application.recommendations import recommend

    conn,db=memory_db()
    user={'id':'customer-D'}
    calls=[]
    args={'origin':'Hyderabad','vehicle_type':'CAR','features':'COVERED'}
    def plan(text,ctx):
        calls.append('interpret')
        return {'status':'READY_FOR_SAFETY_REVIEW','intent':'search_parking',
                'proposed_tool_calls':[{'tool':'search_parking_filtered','arguments':args,'phase':'read'}]}

    def row(pid, distance, cost):
        return {'parking_id':pid,'distance_meters':distance,'vehicle_type_codes':['CAR'],
                'availability':{'status':'AVAILABLE','freshness':'FRESH','available_slot_count':2},
                'price_estimate':{'estimated_total_minor':cost,'currency':'INR','freshness':'FRESH'}}

    distant, nearby=row('PARK-001',5500,9000),row('PARK-002',1500,5000)
    def prepare(actor,tool,arguments,*,run_id):
        calls.append('discovery')
        assert actor==user and tool=='search_parking_filtered' and arguments==args and run_id
        return {'status':'EXECUTED','tool':tool,
                'result':{'source':'parking_network_http_pms','results':[distant,nearby],'warnings':[]}}

    def rank(data,vehicle_type,radius,features,budget=None,max_distance=None,soft_features=None,
             price_min=None,price_max=None,preference='balanced'):
        calls.append('recommendation')
        assert features==['COVERED'] and vehicle_type=='CAR' and radius==15
        data['results']=recommend(data['results'],routes={'PARK-001':None,'PARK-002':None},
                                  vehicle_type=vehicle_type,radius_km=radius,preferred_features=list(dict.fromkeys(features+(soft_features or []))),
                                  budget_minor=budget,max_distance_meters=max_distance,
                                  preferred_price_min_minor=price_min,preferred_price_max_minor=price_max,
                                  price_preference=preference)
        return data

    out=run_message(conn,user,'Find covered parking',{},plan,prepare,recommend=rank)
    assert calls==['interpret','discovery','recommendation']
    ranked=out['actions'][0]['result']['results']
    assert [r['parking_id'] for r in ranked]==['PARK-002','PARK-001']
    assert ranked[0]['price_estimate']==nearby['price_estimate']
    assert 'recommendation' not in nearby and 'recommendation' not in distant
    assert out['rankings'][0]['parking_id']=='PARK-002'
    wiring={e['event']:e for e in db.execute('select * from agent_events order by id')}
    assert wiring['INTENT_RESULT']['parent_agent']=='supervisor'
    assert wiring['RANKED_VERIFIED_CANDIDATES']['parent_agent']=='discovery'
    assert (json.loads(wiring['TOOL_RESULT']['details'])['job_id']
            ==json.loads(wiring['RANKED_VERIFIED_CANDIDATES']['details'])['upstream_job_id'])


def test_write_specialist_only_returns_trusted_receipt_preview_not_commit():
    conn,db=memory_db()
    user={'id':'customer-E'}
    calls=[]
    def plan(*args):
        return {'status':'READY_FOR_SAFETY_REVIEW','intent':'confirm_booking',
                'proposed_tool_calls':[{'tool':'confirm_booking','phase':'write',
                                        'arguments':{'hold_id':'existing-hold','payment_reference':'reference'}}]}
    def prepare(actor,tool,args,*,run_id):
        calls.append((actor,tool,run_id))
        return {'status':'AWAITING_CONFIRMATION','tool':tool,'preview':{'amount':100},'receipt':'trusted-receipt'}
    out=run_message(conn,user,'Confirm booking',{},plan,prepare)
    assert calls==[(user,'confirm_booking',out['run_id'])]
    assert out['actions'][0]['receipt']=='trusted-receipt'
    assert db.execute('select status from agent_runs').fetchone()[0]=='AWAITING_CONFIRMATION'
    assert db.execute("select agent_id from agent_events where event='TOOL_RESULT'").fetchone()[0]=='payment'


def test_direct_service_trace_is_not_misattributed_to_supervisor():
    from application.agent_runtime import trace_operation
    conn,db=memory_db()
    run=trace_operation(conn,{'id':'customer-F'},'access','qr_entry','COMPLETED',{'pac_acknowledged':True})
    event=db.execute("select * from agent_events where event='AUTHORITATIVE_SERVICE_RESULT' and run_id=?",(run,)).fetchone()
    assert event['agent_id']=='access' and event['parent_agent'] is None


def test_recommendation_does_not_silently_replace_reported_price():
    conn,db=memory_db()
    def plan(*args):
        return {'status':'READY_FOR_SAFETY_REVIEW','intent':'search_parking',
                'proposed_tool_calls':[{'tool':'search_parking','phase':'read',
                                        'arguments':{'vehicle_type':'CAR','origin':'Hyderabad'}}]}
    def prepare(*args,**kwargs):
        return {'status':'EXECUTED','result':{'source':'parking_network_http_pms',
                'results':[{'parking_id':'PARK-001','price_estimate':{'estimated_total_minor':900}}]}}
    def wrong_rank(data,*args):
        data['results'][0]['price_estimate']['estimated_total_minor']=0
        return data
    with pytest.raises(HTTPException) as error:
        run_message(conn,{'id':'customer-G'},'Find parking',{},plan,prepare,recommend=wrong_rank)
    assert error.value.status_code==502
    assert db.execute("select status from agent_events where event='RECOMMENDATION_FAILED'").fetchone()[0]=='FAILED'
    assert db.execute('select status from agent_runs').fetchone()[0]=='FAILED'


def test_payment_specialist_can_only_read_customer_owned_payment_projection():
    conn, db = memory_db(); user = {"id": "customer-payment", "role": "customer"}
    run = start(conn, user, "inspect payment")
    calls = []

    def prepare(actor, tool, args, *, run_id):
        calls.append((actor["id"], tool, args, run_id))
        assert tool == "get_booking"
        return {"status": "EXECUTED", "tool": tool, "result": {
            "reservation_id": args["reservation_id"], "status": "CONFIRMED",
            "payment_status": "PENDING", "amount_paid": 0, "scheduled_amount": 125,
            "qr_token": "never-return-this", "payment_secret": "never-return-this"}}

    result = dispatch(conn, run, "payment", "inspect_payment",
                      {"reservation_id": "reservation-owned"}, prepare, user)
    assert result["result"]["payment_status"] == "PENDING"
    assert "qr_token" not in result["result"] and "payment_secret" not in result["result"]
    assert calls[0][1] == "get_booking"


def test_payment_specialist_cannot_inspect_another_customers_payment_through_executor():
    conn, _ = memory_db(); user = {"id": "customer-payment", "role": "customer"}
    run = start(conn, user, "inspect payment")
    def prepare(*args, **kwargs):
        raise HTTPException(404, "Reservation not found")
    with pytest.raises(HTTPException):
        dispatch(conn, run, "payment", "inspect_payment",
                 {"reservation_id": "other-customers-reservation"}, prepare, user)
