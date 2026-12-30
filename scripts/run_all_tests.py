"""Isolate the five independent module pytest packages and run root E2E tests
against a fresh five-service HTTP stack, not imported FastAPI mocks.
Compatible with Python 3.12 on Windows and Python 3.13 on Linux.
"""
import argparse,json,os,pathlib,shutil,signal,socket,subprocess,sys,time
ROOT=pathlib.Path(__file__).resolve().parents[1]
RUNTIME=ROOT/'runtime_data'/'integration'
PORTS=(8000,8001,8002,8003,8010)
SUITES=[('active_pms','modules/network/Parking_Management_System_NETWORK_TRANSPORT'),
('network','modules/network/Parking_Network_Module_HTTP_TRANSPORT/Parking_Network_Module'),
('safety','modules/safety/AI_Agent_Module'),('supervisor','modules/supervisor/Supervisor_Agent_Module'),
('physical_access','modules/access/Physical_Access_Control_Module')]

def run(label,cwd,args):
    print(f'\n==== {label}: {cwd} ====\n',flush=True)
    try:
        rc=subprocess.call([sys.executable,'-m','pytest','-q',*args],cwd=cwd,
            env={**os.environ,'PYTHONPATH':str(cwd)},timeout=300)
    except subprocess.TimeoutExpired:
        rc=124
        print('Suite timed out after 300 seconds',flush=True)
    print(f'==== {label}: {"PASS" if rc==0 else "FAIL"} (exit {rc}) ====',flush=True)
    return rc

def occupied():
    result=[]
    for port in PORTS:
        with socket.socket() as sock:
            sock.settimeout(.25)
            if sock.connect_ex(('127.0.0.1',port))==0:result.append(port)
    return result

def stop_test_stack():
    file=RUNTIME/'pid-list.json'
    if not file.exists():return
    for pid in json.loads(file.read_text()):
        try:os.kill(int(pid),signal.SIGTERM)
        except (ProcessLookupError,PermissionError,OSError):pass
    for _ in range(40):
        if not occupied():break
        time.sleep(.25)
    if occupied():print('Warning: Some test service ports remain occupied: '+str(occupied()),file=sys.stderr)

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--modules-only',action='store_true')
    parser.add_argument('--integration-only',action='store_true')
    args=parser.parse_args()
    if args.integration_only and args.modules_only:parser.error('Choose one test group')
    failed=[]
    if not args.integration_only:
        for label,path in SUITES:
            if run(label,ROOT/path,['tests']):failed.append(label)
    if not args.modules_only:
        busy=occupied()
        if busy:
            print('Refusing to attach integration tests to running services on ports '+str(busy),file=sys.stderr)
            print('Stop ParkFlow with scripts/stop_all.ps1 and rerun this command.',file=sys.stderr)
            failed.append('stack_not_clean')
        else:
            # Never touch normal runtime_data/users.sqlite or actual demo databases.
            if RUNTIME.exists():shutil.rmtree(RUNTIME)
            started=False
            try:
                rc=subprocess.call([sys.executable,str(ROOT/'scripts/launch_test_services.py')],cwd=ROOT,timeout=90)
                if rc:failed.append('test_stack_start')
                else:
                    started=True
                    if run('root_integration_browser_and_agent_tests',ROOT,['tests']):failed.append('root_tests')
            except subprocess.TimeoutExpired:failed.append('test_stack_timeout')
            finally:
                # Startup may have produced only a subset of children.
                # The launcher records each PID as it spawns it.
                stop_test_stack()
    print('\nFAILED GROUPS:',failed if failed else 'none',flush=True)
    return 1 if failed else 0
if __name__=='__main__':sys.exit(main())
