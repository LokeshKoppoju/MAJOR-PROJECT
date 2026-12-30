"""Real supervisor planning and Safety Layer validation, with trusted (never LLM-owned) dispatch.
The Supervisor and Safety Layer are imported from the preserved upstream source.
"""
import base64, hashlib, hmac, importlib.util, json, os, secrets, sys, time
from pathlib import Path
import httpx
from fastapi import HTTPException

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'modules'/'supervisor'/'Supervisor_Agent_Module'))
from supervisor.core import SupervisorCore
from supervisor.adapter import DeterministicMockAdapter, LlamaCppHTTPAdapter

safety_path=ROOT/'modules'/'safety'/'AI_Agent_Module'/'app'/'core.py'
spec=importlib.util.spec_from_file_location('parkflow_upstream_safety',safety_path)
safety_module=importlib.util.module_from_spec(spec)
sys.modules[spec.name]=safety_module
spec.loader.exec_module(safety_module)
AgentCore=safety_module.AgentCore
TOOLS=safety_module.TOOLS
ToolRisk=safety_module.ToolRisk

NETWORK=os.getenv('NETWORK_URL','http://127.0.0.1:8010').rstrip('/')
MODE=os.getenv('GEMMA_MODE','deterministic_test')


def supervisor():
    from .model_config import LIVE_MODES, ModelTimeoutConfigError, live_model_config

    if MODE in LIVE_MODES:
        try:
            cfg = live_model_config(os.environ, MODE)
        except ModelTimeoutConfigError:
            # Preserve the adapter's previous timeout-validation contract.
            raise
        except ValueError:
            raise HTTPException(503, 'Gemma planning is not configured; manual parking remains available') from None
        adapter = LlamaCppHTTPAdapter(base_url=cfg.url, model=cfg.model, api_key=cfg.key,
                                    timeout_seconds=cfg.timeout, allow_remote=cfg.allow_remote)
    elif MODE == 'deterministic_test':
        adapter = DeterministicMockAdapter()
    else:
        raise HTTPException(503, 'Invalid GEMMA_MODE')
    return SupervisorCore(adapter)


def plan(text, context=None, history=None, intent_hint=None, pending_field=None):
    try:
        if MODE == 'deterministic_test':
            result=supervisor().plan(text,context or {},history=history,intent_hint=intent_hint,pending_field=pending_field)
        else:
            from .inference_budget import admitted, deadline_for
            from .model_config import live_model_config
            cfg = live_model_config(os.environ, MODE)
            # One deadline covers the queue and the model call.
            with admitted('planner', deadline_for(cfg.timeout)) as (_, deadline):
                core = supervisor()
                core.adapter.timeout_seconds = max(1.0, deadline-time.monotonic())
                result=core.plan(text,context or {},history=history,intent_hint=intent_hint,pending_field=pending_field)
        return result.to_public_dict()
    except HTTPException: raise
    except Exception as exc:
        import logging
        logging.getLogger('parkflow.inference').warning('supervisor planning failed %s', getattr(exc, 'code', type(exc).__name__))
        raise HTTPException(503,'Supervisor unavailable or model response invalid')


def safety():
    key=os.getenv('APP_CONFIRMATION_SECRET','')
    if len(key)<32:
        raise HTTPException(503,'Server confirmation secret has not been configured')
    return AgentCore(confirmation_secret=key, state_db_path=':memory:')


def validate(tool,args,receipt=None):
    core=safety()
    try:
        ok,reason=core.validate_tool_call({'tool':tool,'arguments':args},receipt)
    finally:core.close()
    if not ok:raise HTTPException(403,'Safety Layer rejected the request: '+reason)


def signed_receipt(user_id,tool,args):
    key=os.getenv('APP_CONFIRMATION_SECRET','')
    if len(key)<32:raise HTTPException(503,'Confirmation secret not configured')
    issued=int(time.time())
    payload={'version':1,'jti':secrets.token_urlsafe(18),'actor_id':user_id,'tool':tool,
             'arguments_sha256':safety_module.action_hash(tool,args),'issued_at':issued,'expires_at':issued+120}
    enc=base64.urlsafe_b64encode(json.dumps(payload,sort_keys=True,separators=(',',':')).encode()).decode().rstrip('=')
    sig=base64.urlsafe_b64encode(hmac.new(key.encode(),enc.encode('ascii'),hashlib.sha256).digest()).decode().rstrip('=')
    return enc+'.'+sig


def network_call(method,path,payload=None,admin=False):
    if NETWORK not in {'http://127.0.0.1:8010','http://localhost:8010'}:
        raise HTTPException(503,'The network service must use the configured loopback port')
    try:
        with httpx.Client(timeout=5,follow_redirects=False,trust_env=False) as client:
            headers={'Authorization':'Bearer '+os.getenv('NETWORK_ADMIN_TOKEN','')} if admin else {}
            from .observability import current_request_id
            request_id = current_request_id()
            if request_id:headers['X-Request-ID']=request_id
            from .telemetry import span, inject_headers
            from .resilience import breakers
            with span('network.http.request', {'server.address': 'network-directory', 'http.request.method': method, 'url.path': path[:120]}):
                def send_network_request():
                    response = client.request(method, NETWORK+path, json=payload, headers=inject_headers(headers))
                    if response.status_code >= 500:
                        response.raise_for_status()
                    return response
                r=breakers.execute('network-directory', send_network_request)
    except httpx.RequestError:raise HTTPException(503,'Parking Network unavailable')
    if r.status_code>=400:raise HTTPException(502,'Parking Network returned an error')
    try:return r.json()
    except ValueError:raise HTTPException(502,'Malformed Parking Network response')


def discover(start,end,vehicle_type='CAR',features=None,latitude=17.4408,longitude=78.3489,radius_km=15):
    request={'origin':{'latitude':latitude,'longitude':longitude},
             'radius':{'mode':'STRICT','preferred_radius_km':radius_km},
             'vehicle':{'type_code':vehicle_type.upper()},'required_features':features or [],
             'parking_interval':{'starts_at':start,'ends_at':end},'minimum_results':1,'page_size':20}
    data=network_call('POST','/api/v1/discovery/search',request)
    data['source']='parking_network_http_pms'
    return data


def gemma_health():
    """Lightweight model-list probe; does NOT assert inference or GPU usage."""
    from .model_config import LIVE_MODES, live_model_config

    not_configured = {'mode': MODE, 'status': 'not_configured', 'reachable': False,
                      'configured_model_advertised': False, 'completion_verified': False, 'gpu_verified': False}
    if MODE not in LIVE_MODES:
        return not_configured
    try:
        cfg = live_model_config(os.environ, MODE)
    except ValueError:
        return not_configured
    url, key, expected = cfg.url, cfg.key, cfg.model
    try:
        with httpx.Client(timeout=3,follow_redirects=False,trust_env=False) as client:
            r=client.get(url+'/models',headers={'Authorization':'Bearer '+key})
        if r.status_code!=200:
            return {'mode':MODE,'status':'endpoint_unavailable','reachable':False,
                    'configured_model_advertised':False,'completion_verified':False,'gpu_verified':False}
        body=r.json()
        ids={item.get('id') for item in body.get('data',[]) if isinstance(item,dict)}
        matched=expected in ids
    except (httpx.RequestError,ValueError,TypeError,AttributeError):
        return {'mode':MODE,'status':'endpoint_unavailable','reachable':False,
                'configured_model_advertised':False,'completion_verified':False,'gpu_verified':False}
    return {'mode':MODE,'status':'configured_model_advertised' if matched else 'endpoint_reachable',
            'reachable':True,'configured_model_advertised':matched,
            'completion_verified':False,'gpu_verified':False}
