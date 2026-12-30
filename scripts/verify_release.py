"""Inspect a packaged ParkFlow source release without extracting unsafe paths."""
import hashlib,json,sys,zipfile
from pathlib import PurePosixPath

REQUIRED={
    'research/run.py','research/world.py','research_http/run.py','research_http/backend.py',
    'research_http/adaptive.py','research_http/fixed_verified.py','application/orchestration/task_graph.py',
    'application/orchestration/supervisor.py',
    'application/agent_platform/worker.py','application/agent_platform/scheduler.py',
    'application/analytics_api.py','application/geometry.py','deployment/compose.agents.yaml',
    'deployment/compose.distributed.yaml','scripts/agent_setup.py','modules/ml/train.py',
    'modules/ml/registry/approved.json','modules/ml/governance.py','docs/IMPLEMENTATION_STATUS.md',
    'docs/MODEL_BENCHMARK_REPORT.md','docs/FINAL_TEST_REPORT.md',
    'README.md','VERIFICATION.md','REVIEW_FIXES.md','.env.example','.gitignore','requirements.txt','requirements-browser.txt',
    'application/main.py','application/integration.py','application/pac_bridge.py','application/conversation_manager.py',
    'application/static/index.html','scripts/start.ps1','scripts/stop.ps1','scripts/reset_demo.ps1',
    'scripts/seed_network.py','scripts/create_operator.py','kaggle/serve_gemma.py',
    'kaggle/start_ssh_reverse_bridge.py','scripts/windows_gemma_ssh_bridge.ps1','scripts/verify_gemma_bridge.py',
    'tests/test_cross_module_e2e.py','tests/test_gateway_e2e.py','tests/test_browser_journey.py','tests/test_review_fixes.py',
    'tests/test_research_http_harness.py','tests/test_shared_task_graph.py','tests/test_adaptive_booking_gateway.py',
    'tests/test_razorpay_refund_adapter.py','tests/test_research_runner_edge_cases.py',
    'tests/test_launcher_security.py','tests/test_master_workflows.py','tests/test_agent_runtime.py',
    'tests/test_portal_browser.py','tests/test_voice_browser.py','tests/test_conversation_browser.py',
    'tests/test_conversation_memory.py','tests/test_conversation_model_adapter.py','tests/test_conversational_assistant.py',
    'application/agent_runtime.py','application/portals_api.py','application/portal_server.py',
    'application/static/agency.html','application/static/admin.html',
    'scripts/start_services.py','scripts/start_all.ps1','scripts/stop_all.ps1',
    'scripts/start_user.ps1','scripts/start_agency.ps1','scripts/start_admin.ps1',
    'scripts/run_all_tests.ps1','scripts/run_all_tests.py','docs/LIMITATIONS.md','docs/CONVERSATIONAL_ASSISTANT_VERIFICATION.md',
    'modules/network/Parking_Management_System_NETWORK_TRANSPORT/app/main.py',
    'modules/network/Parking_Network_Module_HTTP_TRANSPORT/Parking_Network_Module/app/main.py',
    'modules/access/Physical_Access_Control_Module/app/core.py',
    'modules/access/Physical_Access_Control_Module/app/main.py',
    'modules/safety/AI_Agent_Module/app/core.py',
    'modules/supervisor/Supervisor_Agent_Module/supervisor/core.py',
}

def main(path):
    with zipfile.ZipFile(path) as z:
        assert z.testzip() is None,'ZIP contains corrupt data'
        members=z.namelist()
        root='parkflow_smart_parking/'
        assert all(n.startswith(root) for n in members),'unexpected ZIP root'
        relative=[n[len(root):] for n in members if n and not n.endswith('/')]
        assert len(set(relative))==len(relative),'duplicate ZIP member'
        assert all(not PurePosixPath(n).is_absolute() and '..' not in PurePosixPath(n).parts for n in relative),'unsafe ZIP path'
        assert REQUIRED<=set(relative),'missing source files: '+repr(sorted(REQUIRED-set(relative)))
        assert all('runtime_data/' not in n and '__pycache__' not in n and '.pytest_cache' not in n for n in relative)
        assert all(not n.lower().endswith(('.key','.pem','.sqlite','.sqlite3','.db','.pyc','.log')) for n in relative)
        assert '.env' not in relative
        manifest=json.loads(z.read(root+'MANIFEST.json'))
        entries=manifest['files']
        assert set(entries)==set(relative)-{'MANIFEST.json'},'manifest and ZIP contents differ'
        for n,record in entries.items():
            data=z.read(root+n)
            assert len(data)==record['bytes'] and hashlib.sha256(data).hexdigest()==record['sha256'],n
        pins=json.loads(z.read(root+'modules/ml/registry/approved.json'))
        for task in ['occupancy','demand']:
            prefix=root+'modules/ml/registry/'+task+'/'
            archived=prefix+'versions/'+pins[task]+'/'
            if archived+task+'.json' in members:prefix=archived
            raw=z.read(prefix+task+'.json')
            assert hashlib.sha256(raw).hexdigest()==pins[task]
            model=json.loads(raw)['champion']
            assert hashlib.sha256(z.read(prefix+model['file'])).hexdigest()==model['sha256']
        print('Release validated:',len(entries),'hashed files,',len(REQUIRED),'required paths, no packaged credentials or databases')
        print('Archive SHA-256:',hashlib.sha256(open(path,'rb').read()).hexdigest())

if __name__=='__main__':
    if len(sys.argv)!=2:raise SystemExit('usage: python scripts/verify_release.py <release.zip>')
    main(sys.argv[1])
