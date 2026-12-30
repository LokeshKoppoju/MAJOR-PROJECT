"""Regression tests for safety-relevant gateway/Supervisor boundary contracts."""
import pytest
from application import integration as services
from application import conversation_manager as cm


def test_configured_model_timeout_is_bounded_and_env_controlled(monkeypatch):
    monkeypatch.setattr(services,'MODE','kaggle_ssh')
    monkeypatch.setenv('GEMMA_BASE_URL','http://127.0.0.1:18081/v1')
    monkeypatch.setenv('GEMMA_API_KEY','X'*48)
    monkeypatch.setenv('GEMMA_TIMEOUT_SECONDS','90')
    assert services.supervisor().adapter.timeout_seconds==90
    monkeypatch.setenv('GEMMA_TIMEOUT_SECONDS','9999')
    with pytest.raises(ValueError,match='timeout_seconds'):
        services.supervisor()


def test_lightweight_health_does_not_claim_completion_or_gpu(monkeypatch):
    import httpx
    monkeypatch.setattr(services,'MODE','kaggle_ssh')
    monkeypatch.setenv('GEMMA_BASE_URL','http://127.0.0.1:18081/v1')
    monkeypatch.setenv('GEMMA_API_KEY','X'*48)
    monkeypatch.setenv('GEMMA_MODEL','gemma-4-e4b-it')
    class FakeClient:
        def __init__(self,**kwargs):pass
        def __enter__(self):return self
        def __exit__(self,*exc):pass
        def get(self,*args,**kwargs):
            return httpx.Response(200,json={'data':[{'id':'wrong-model'}]})
    monkeypatch.setattr(services.httpx,'Client',FakeClient)
    health=services.gemma_health()
    assert health['status']=='endpoint_reachable'
    assert health['reachable']
    assert not health['configured_model_advertised']
    assert not health['completion_verified'] and not health['gpu_verified']
    FakeClient.get=lambda self,*a,**kw:httpx.Response(200,json={'data':[{'id':'gemma-4-e4b-it'}]})
    health=services.gemma_health()
    assert health['configured_model_advertised']
    assert health['status']=='configured_model_advertised'
    assert not health['completion_verified']


def test_conversation_hold_preview_carries_feature_constraints(monkeypatch):
    events=[]
    def record_trace(*args,**kwargs):return None
    monkeypatch.setattr(cm,'start',lambda *a,**k:'test-run')
    monkeypatch.setattr(cm,'record',record_trace)
    monkeypatch.setattr(cm,'finish',record_trace)
    def mock_dispatch(dbconn,run_id,agent,tool,args,prepare,user,*,parent,conversation_id):
        assert conversation_id==state.conversation_id
        assert parent=='conversation'
        return prepare(user,tool,args,run_id=run_id)
    monkeypatch.setattr(cm,'dispatch',mock_dispatch)
    def prepare(user,tool,args,required_features=None,run_id=None):
        events.append((tool,required_features,run_id))
        return {'status':'AWAITING_CONFIRMATION','receipt':'test-receipt','preview':{}}
    state=cm.new_state()
    got=cm.traced_prepare(lambda:None,{'id':'user'},state,'create_hold',{'slot_code':'A01'},prepare,
                    required_features=['EV_CHARGING'])
    assert got['status']=='AWAITING_CONFIRMATION'
    assert events==[('create_hold',['EV_CHARGING'],'test-run')]


def test_live_model_failure_is_reported_and_runs_nothing(monkeypatch):
    # V21 has no mock fallback in live mode: a model failure must be visible.
    from unittest.mock import Mock
    state=cm.new_state()
    monkeypatch.setattr(cm,'load',lambda *a:state)
    monkeypatch.setattr(cm,'save',lambda *a:None)
    monkeypatch.setattr(cm,'record',lambda *a,**k:None)
    monkeypatch.setattr(cm.services,'MODE','kaggle')
    monkeypatch.setenv('GEMMA_MODE','kaggle')
    monkeypatch.setattr(cm.services,'plan',lambda *a,**k:{'status':'REJECTED_INVALID_MODEL_OUTPUT'})
    calls=[]
    def run(db,user,text,context,planner,prepare,**kw):
        plan=planner(text,context);calls.append(plan)
        return {'plan':plan,'run_id':'r','actions':[]}
    monkeypatch.setattr(cm,'run_message',run)
    no_write=Mock(side_effect=AssertionError('No write'))
    for text in ('Find parking in Hyderabad tomorrow at 6 PM for two hours for a car','Cancel my booking'):
        result=cm.process(None,{'id':'alice'},'session',text,'message',None,no_write,no_write)
        assert result['mode']=='DEGRADED_NO_MODEL' and 'No action was taken' in result['message']
        assert not result['cards'] and not result['confirmation']
        assert not calls[-1].get('proposed_tool_calls')
    no_write.assert_not_called()
