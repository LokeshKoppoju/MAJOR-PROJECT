"""Integration test launcher for Linux sandbox; no network-exposed listeners."""
import os,sys,subprocess,uuid,time,json,secrets,pathlib,urllib.request,socket
ROOT=pathlib.Path(__file__).resolve().parents[1];RUNTIME=ROOT/'runtime_data'/'integration'
RUNTIME.mkdir(parents=True,exist_ok=True)
# Refuse to attach to unrelated/stale processes; PID checks alone are insufficient.
for port in (8000,8001,8002,8003,8010):
    with socket.socket() as sock:
        sock.settimeout(.35)
        if sock.connect_ex(('127.0.0.1',port))==0:
            raise SystemExit(f'Port {port} is already occupied. Stop the old stack before starting a new test stack.')

ENV_KEYS=['JWT_SECRET','DEVICE_API_TOKEN','NETWORK_CREDENTIAL_SECRET','NETWORK_CREDENTIAL_SECRET_2','APP_CONFIRMATION_SECRET','PAC_SIGNING_SECRET','PAC_ADMIN_TOKEN','NETWORK_ADMIN_TOKEN','BARRIER_CONTROLLER_TOKEN','PMS_IDENTITY_BRIDGE_TOKEN','PARKFLOW_SERVICE_SECRET']
secret_file=RUNTIME/'test-secrets.json'
if secret_file.exists():base=json.loads(secret_file.read_text())
else:
    base={k:secrets.token_urlsafe(50) for k in ENV_KEYS};secret_file.write_text(json.dumps(base))
if 'PARKFLOW_SERVICE_SECRET' not in base:
    base['PARKFLOW_SERVICE_SECRET']=secrets.token_urlsafe(50);secret_file.write_text(json.dumps(base))
# A test must never publish to an operator's durable queue or model endpoint.
clean={k:v for k,v in os.environ.items() if not k.startswith(('AGENT_','GEMMA_','PARKFLOW_'))}
base={**clean,**base,'APP_ENV':'development','ENABLE_DEV_AUTH':'true','ENABLE_BACKGROUND_WORKER':'false',
      'APP_DATABASE':str(RUNTIME/'users.sqlite'),'NETWORK_URL':'http://127.0.0.1:8010',
      'PAC_URL':'http://127.0.0.1:8003','GEMMA_MODE':'deterministic_test',
      'BARRIER_CONTROLLER_URL':'http://127.0.0.1:8000','PMS_ALLOW_INSECURE_HTTP':'true',
      'PMS_ALLOW_LOCAL_DESTINATIONS':'true','PARKFLOW_SANDBOX_REFUNDS':'true'}
pms=ROOT/'modules/network/Parking_Management_System_NETWORK_TRANSPORT'
network=ROOT/'modules/network/Parking_Network_Module_HTTP_TRANSPORT/Parking_Network_Module'
pac=ROOT/'modules/access/Physical_Access_Control_Module'
sys.path.insert(0,str(ROOT))
from application.service_identity import facility_key
procs=[]
def spawn(label,cwd,env,command):
    log=(RUNTIME/(label+'.log')).open('wb')
    p=subprocess.Popen(command,cwd=cwd,env=env,stdout=log,stderr=subprocess.STDOUT,start_new_session=True)
    print(label,p.pid,flush=True);procs.append(p)
    (RUNTIME/'pid-list.json').write_text(json.dumps([x.pid for x in procs]))
try:
    for name,port,secret in [('PARK-001',8001,'NETWORK_CREDENTIAL_SECRET'),('PARK-002',8002,'NETWORK_CREDENTIAL_SECRET_2')]:
        env={**base,'DATABASE_URL':'sqlite:///'+str(RUNTIME/(name+'.sqlite')),
             'FACILITY_ID':name,'NETWORK_FACILITY_REF':name,'NETWORK_CREDENTIAL_ID':'parkflow-'+name,
             'NETWORK_CREDENTIAL_SECRET':base[secret],
             'PARKFLOW_SERVICE_KEY':facility_key(base['PARKFLOW_SERVICE_SECRET'],name)}
        subprocess.run([sys.executable,'-m','scripts.seed_demo'],cwd=pms,env=env,timeout=45,check=True)
        spawn('pms-'+name,pms,env,[sys.executable,'-m','uvicorn','app.main:app','--host','127.0.0.1','--port',str(port)])
    nenv={**base,'DATABASE_URL':'sqlite:///'+str(RUNTIME/'network.sqlite'),'PMS_ADAPTER_MODE':'http'}
    subprocess.run([sys.executable,str(ROOT/'scripts/seed_network.py')],cwd=network,env=nenv,timeout=45,check=True)
    spawn('network',network,nenv,[sys.executable,'-m','uvicorn','app.main:app','--host','127.0.0.1','--port','8010'])
    penv={**base,'PAC_DB_PATH':str(RUNTIME/'pac.sqlite'),'PAC_ENTRY_GATE':'demo-entry',
          'PAC_EXIT_GATE':'demo-exit','PAC_ENABLE_SECONDARY':'true'}
    spawn('pac',pac,penv,[sys.executable,'-m','uvicorn','app.main:app','--host','127.0.0.1','--port','8003'])
    spawn('gateway',ROOT,base,[sys.executable,'-m','uvicorn','application.main:app','--host','127.0.0.1','--port','8000'])
    (RUNTIME/'pid-list.json').write_text(json.dumps([x.pid for x in procs]))
    for port in [8001,8002,8010,8003,8000]:
        for _ in range(80):
            try:
                if urllib.request.build_opener(urllib.request.ProxyHandler({})).open(f'http://127.0.0.1:{port}/health',timeout=1).status==200 and all(p.poll() is None for p in procs):break
            except Exception:time.sleep(.2)
        else:
            print(f'Port {port} did not become healthy',file=sys.stderr)
            for p in procs:
                if p.poll() is not None:print('Process exit',p.pid,p.returncode,file=sys.stderr)
            sys.exit(1)
    print('ALL SERVICES HEALTHY',flush=True)
    (RUNTIME/'test-env.json').write_text(json.dumps({k:base[k] for k in ENV_KEYS}|{'APP_DATABASE':base['APP_DATABASE']}))
except BaseException:
    for proc in reversed(procs):
        if proc.poll() is None:
            proc.terminate()
    for proc in reversed(procs):
        try:proc.wait(timeout=5)
        except subprocess.TimeoutExpired:proc.kill();proc.wait(timeout=3)
    raise
