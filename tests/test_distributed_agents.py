"""Real subprocess and durable SQL execution tests. HTTP model is a fixture, not Gemma."""
import json,os,subprocess,sys,threading,time
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path
import pytest
from application.agent_handoffs import Handoff
from application.agent_platform.gateway import collaborate
from application.agent_platform.store import Store,tasks,tools,decode
from application.agent_platform.contracts import REGISTRY
from application.recommendations import recommend
from fastapi import HTTPException

@pytest.fixture
def workers(tmp_path,monkeypatch):
    url='sqlite:///'+(tmp_path/'agents.sqlite').as_posix();monkeypatch.setenv('AGENT_DATABASE_URL',url);monkeypatch.delenv('AGENT_REDIS_URL',raising=False)
    if os.getenv('PF_ISOLATED_POSTGRES'):
        monkeypatch.setenv('AGENT_DATABASE_URL',os.environ['PF_ISOLATED_POSTGRES'])
        monkeypatch.setenv('AGENT_REDIS_URL',os.environ['PF_ISOLATED_REDIS'])
    store=Store();store.migrate();calls=[]
    prior={w['id'] for w in store.overview()['workers']}
    def fresh():
        return [w for w in store.overview()['workers'] if w['id'] not in prior]
    class Model(BaseHTTPRequestHandler):
        def do_POST(self):
            req=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            prompt=json.loads(req['messages'][1]['content']);objective=prompt['objective'];context=prompt['context'];calls.append((req['messages'][0]['content'],objective))
            ids=context.get('candidate_ids',[])
            if objective=='rank':
                ids=sorted(ids,reverse=True)
                if context['constraints']['origin']=='Hyderabad recheck' and context.get('recheck_allowed') and ids:objective='recheck';ids=ids[:1]
            body=json.dumps({'model':req['model'],'choices':[{'message':{'content':json.dumps({'action':objective,'ids':ids,'rationale':'fixture response'})}}]}).encode()
            self.send_response(200);self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)
        def log_message(self,*args):pass
    server=ThreadingHTTPServer(('127.0.0.1',0),Model);threading.Thread(target=server.serve_forever,daemon=True).start()
    env={**os.environ,'GEMMA_MODE':'local','GEMMA_BASE_URL':f'http://127.0.0.1:{server.server_port}/v1','GEMMA_API_KEY':'fixture-key-'+'x'*40,'GEMMA_TIMEOUT_SECONDS':'5'}
    procs=[subprocess.Popen([sys.executable,'-m','application.agent_platform.worker',role],env=env,cwd=Path(__file__).resolve().parents[1],stdout=subprocess.DEVNULL,stderr=subprocess.PIPE) for role in REGISTRY]
    try:
        deadline=time.time()+30
        while time.time()<deadline and len(fresh())<len(REGISTRY):
            if any(p.poll() is not None for p in procs):raise AssertionError([p.stderr.read().decode() if p.poll() is not None else '' for p in procs])
            time.sleep(.15)
        assert len(fresh())==len(REGISTRY)==9
        yield store,calls,procs,env
    finally:
        for p in procs:p.terminate()
        for p in procs:p.wait(timeout=8);p.stderr.close()
        server.shutdown();server.server_close();store.engine.dispose()

ARGS={'origin':'Hyderabad','start_time':'2027-01-01T10:00:00+05:30','end_time':'2027-01-01T13:00:00+05:30','vehicle_type':'CAR'}
def rank(data,vehicle,radius,features):
    data['results']=recommend(data['results'],routes={'PARK-001':1,'PARK-002':1},vehicle_type=vehicle,radius_km=radius,preferred_features=features);return data

def fixture_prepare(calls,empty=()):
    def prepare(user,tool,args,run_id=None):
        assert user['id']=='actor-A';calls.append((tool,args.copy()))
        if tool=='search_parking':
            result={'source':'parking_network_http_pms','results':[{'parking_id':pid,'vehicle_type_codes':['CAR'],'distance_meters':1500,'availability':{'status':'AVAILABLE','freshness':'FRESH','available_slot_count':1},'price_estimate':{'estimated_total_minor':5000,'freshness':'FRESH','currency':'INR'}} for pid in ('PARK-001','PARK-002')]}
        else:
            assert tool=='get_available_slots';assert args['start_time']==ARGS['start_time']
            result={'slots':[] if args['parking_id'] in empty else [{'slot_code':'A01'}]}
        return {'status':'EXECUTED','tool':tool,'result':result}
    return prepare

def test_four_processes_collaborate_and_model_order_controls_verified_results(workers):
    store,model_calls,procs,_=workers;calls=[]
    response=collaborate({'id':'actor-A'},'run-A',Handoff.for_tool('search_parking',ARGS),fixture_prepare(calls),rank,store=store,timeout=25)
    assert [r['parking_id'] for r in response['result']['results']]==['PARK-002','PARK-001']
    assert len(calls)==3
    trace=store.trace(response['distributed_root']);accepted=[x for x in trace if x['event']=='TASK_ACCEPTED']
    assert len({x['worker'] for x in accepted})==4
    assert {x['role'] for x in accepted}=={'supervisor','search','availability','recommendation'}
    assert len(model_calls)==5 and len({x[0].split('\nCurrent objective:',1)[0] for x in model_calls})==4
    assert len([x for x in trace if x['event']=='TOOL_RESULT'])==3
    assert len([x for x in trace if x['event']=='TASK_SUCCEEDED'])==4

def test_unavailable_candidate_is_excluded(workers):
    store,_,_,_=workers;calls=[]
    response=collaborate({'id':'actor-A'},'run-B',Handoff.for_tool('search_parking',ARGS),fixture_prepare(calls,empty=('PARK-002',)),rank,store=store,timeout=25)
    assert [r['parking_id'] for r in response['result']['results']]==['PARK-001']

def test_expired_lease_is_reclaimed_and_stale_completion_fenced(tmp_path,monkeypatch):
    monkeypatch.delenv('AGENT_REDIS_URL',raising=False)
    store=Store('sqlite:///'+(tmp_path/'lease.sqlite').as_posix());store.migrate()
    key=store.submit('search','actor-A',{'constraints':ARGS},time.time()+60)
    first=store.claim('search','first');assert first['id']==key
    from sqlalchemy import update
    with store.engine.begin() as c:c.execute(update(tasks).where(tasks.c.id==key).values(lease=time.time()-1))
    second=store.claim('search','second');assert second['id']==key and second['attempt']==2
    store.finish(first,result={'bad':True});assert store.one(tasks,key)['state']=='RUNNING'
    store.finish(second,result={'ok':True});assert decode(store.one(tasks,key)['result'])=={'ok':True}
    # Reopening the database preserves the durable completion.
    assert Store('sqlite:///'+(tmp_path/'lease.sqlite').as_posix()).one(tasks,key)['state']=='SUCCEEDED'

def test_worker_model_outage_fails_closed(tmp_path,monkeypatch):
    from application.agent_platform.worker import decide
    monkeypatch.setenv('GEMMA_MODE','deterministic_test');monkeypatch.delenv('AGENT_ALLOW_SIMULATION',raising=False)
    with pytest.raises(RuntimeError,match='LLM_UNAVAILABLE'):decide('search','search',{},time.time()+1)


def test_recommendation_delegates_bounded_recheck(workers):
    store,model_calls,_,_=workers;calls=[]
    response=collaborate({'id':'actor-A'},'run-C',Handoff.for_tool('search_parking',{**ARGS,'origin':'Hyderabad recheck'}),fixture_prepare(calls),rank,store=store,timeout=25)
    assert len(calls)==4
    assert len(model_calls)==7
    records=store.overview()['tasks'];assert len(records)==5
    recommendation=next(t for t in records if t['role']=='recommendation')
    assert any(t['role']=='availability' and t['parent']==recommendation['id'] for t in records)
    assert all(t['state']=='SUCCEEDED' for t in records)

def test_directory_service_uses_independent_search_worker(workers):
    from application.agent_platform.gateway import specialist
    from application.agent_platform.store import uid
    store, calls, _, _ = workers
    evidence={'status':'EXECUTED','tool':'list_facilities',
              'result':{'source':'parking_network_http','facilities':[]}}
    result=specialist({'id':'test-customer','role':'customer'},uid(),'list_facilities',
                      lambda:evidence,store=store)
    assert result==evidence
    tasks=store.overview()['tasks']
    assert {t['role'] for t in tasks}=={'supervisor','search'}
    assert len({t['worker'] for t in tasks})==2
    assert all(t['state']=='SUCCEEDED' for t in tasks)
    assert any(action=='inspect_directory' for _,action in calls)
