"""New gateway instance uses actual running Network/PMS stack and separate model fixture workers.
Run via scripts.run_all_tests; no live Gemma claim.
"""
import json,os,socket,subprocess,sys,time,uuid
from pathlib import Path
import httpx,pytest
from test_distributed_agents import workers
ROOT=Path(__file__).resolve().parents[1]

def test_actual_gateway_chat_dispatches_independent_workers(workers,tmp_path):
    store,model_calls,_,_=workers
    env_file=ROOT/'runtime_data'/'integration'/'test-env.json'
    assert env_file.exists(),'Run through scripts.run_all_tests or scripts.launch_test_services'
    env={**os.environ,**json.loads(env_file.read_text()),'APP_ENV':'development','ENABLE_DEV_AUTH':'true','ENABLE_BACKGROUND_WORKER':'false','GEMMA_MODE':'deterministic_test','AGENT_PLATFORM_ENABLED':'true','AGENT_WORKFLOW_TIMEOUT':'35','APP_DATABASE':str(tmp_path/'gateway.sqlite')}
    with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
    log=tmp_path/'gateway.log'
    with log.open('wb') as output:
        p=subprocess.Popen([sys.executable,'-m','uvicorn','application.main:app','--host','127.0.0.1','--port',str(port)],cwd=ROOT,env=env,stdout=output,stderr=subprocess.STDOUT)
        try:
            with httpx.Client(base_url=f'http://127.0.0.1:{port}',timeout=45,trust_env=False) as c:
                for _ in range(80):
                    try:
                        if c.get('/health',timeout=1).status_code==200:break
                    except httpx.HTTPError:pass
                    time.sleep(.15)
                else:pytest.fail(log.read_text())
                email='distributed-'+uuid.uuid4().hex+'@example.invalid';password='StrongUniquePassword001!'
                r=c.post('/api/register',json={'email':email,'password':password});assert r.status_code==200,r.text
                r=c.post('/api/login',json={'email':email,'password':password});assert r.status_code==200,r.text
                c.headers['X-CSRF-Token']=r.json()['csrf_token']
                r=c.post('/api/assistant/chat',json={'text':'Find parking in Hyderabad tomorrow at 6 PM for two hours for a car'});assert r.status_code==200,(r.text,log.read_text())
                assert r.json()['cards'],r.text
                assert r.json()['status']=='AWAITING_SELECTION'
                assert c.get('/api/bookings').json()['reservations']==[]
                assert c.get('/api/admin/distributed-agents').status_code==403
                tasks=store.overview()['tasks'];assert len(tasks)==4,tasks
                assert all(t['state']=='SUCCEEDED' for t in tasks),tasks
                assert len({t['worker'] for t in tasks})==4
                assert len(model_calls)==5
                assert len([e for e in store.trace(tasks[0]['root']) if e['event']=='TOOL_RESULT'])>=2
                cid=r.json()['conversation_id']
                progress=c.get('/api/assistant/agent-progress/'+cid);assert progress.status_code==200 and len(progress.json()['tasks'])==4
                correction=c.post('/api/assistant/chat',json={'text':'Actually, change it to four hours and choose a cheaper one','conversation_id':cid})
                assert correction.status_code==200 and correction.json()['status']=='AWAITING_SELECTION',correction.text
                records=store.overview()['tasks'];assert len(records)==8
                assert len({t['root'] for t in records})==2
                assert c.get('/api/bookings').json()['reservations']==[]
                from test_cross_module_e2e import vehicle
                from test_conversational_assistant import say
                vehicle(c)
                slots=say(c,'Show me slots at the first one.')
                assert slots['status']=='SLOTS_AVAILABLE' and slots['cards']
                review=say(c,action='select_slot',value=slots['cards'][0]['id'])
                assert review['confirmation']['tool']=='create_hold'
                assert c.get('/api/bookings').json()['reservations']==[]
                approval={'receipt':review['confirmation']['receipt']}
                assert c.post('/api/bookings/confirm',json=approval).status_code==409
                hold=c.post('/api/assistant/chat/confirm',json=approval)
                assert hold.status_code==200 and hold.json()['verified_result']['status']=='HELD'
                pay=say(c,'Review payment')
                assert pay['confirmation']['tool']=='confirm_booking'
                assert 'qr_token' not in str(pay)
                approval={'receipt':pay['confirmation']['receipt']}
                charged=c.post('/api/assistant/chat/confirm',json=approval)
                assert charged.status_code==200 and charged.json()['verified_result']['payment_status']=='SUCCEEDED'
                assert charged.json()['verified_result']['qr_token']
                assert c.post('/api/assistant/chat/confirm',json=approval).status_code==409
                assert '0 support cases' in say(c,'Show my support tickets')['message']
                records=store.overview()['tasks']
                assert {'booking','operations','payment','support'}<={t['role'] for t in records if t['state']=='SUCCEEDED'}
                assert len({prompt for prompt,action in model_calls})>=8
                import sqlite3
                with sqlite3.connect(env['APP_DATABASE']) as db:
                    assert all('qr_token' not in str(row) for row in db.execute('SELECT result FROM approvals'))

        finally:p.terminate();p.wait(timeout=8)
