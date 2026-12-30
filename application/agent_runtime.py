"""Bounded specialist-agent coordinator. All state-changing actions pass the existing
Safety Layer and durable trusted executor; never accepts callable names or URLs from a model.
The model is used once for typed intent extraction, not as a transaction authority.
"""
from __future__ import annotations
from dataclasses import dataclass
import json,time,uuid
from fastapi import HTTPException
from .agent_handoffs import (Handoff, IntentSpecialist, RecommendationSpecialist,
                             SEARCH_TOOLS, check_read_evidence)

@dataclass(frozen=True)
class AgentSpec:
    id: str
    purpose: str
    tools: tuple[str,...]
    timeout_seconds: int=15
    max_steps: int=1
    version: str='1.0'

AGENTS={x.id:x for x in [
    AgentSpec('conversation','Validate and retain user turns',()),
    AgentSpec('supervisor','Coordinate bounded specialist handoffs',()),
    AgentSpec('intent','Interpret the turn through the configured typed planner',(),timeout_seconds=30),
    AgentSpec('discovery','Query registered Parking Network facilities',('search_parking','search_parking_filtered','get_facility','list_facilities','facility_inventory')),
    AgentSpec('availability','Verify candidate facility availability during multi-facility discovery; execution is coordinated by the distributed Supervisor',()),
    AgentSpec('recommendation','Rank returned eligible facilities',()),
    AgentSpec('reservation','Prepare PMS holds and cancellations',('create_hold','cancel_booking'),max_steps=2),
    AgentSpec('payment','Review provider-backed checkout and inspect customer-owned payment status; never charge or issue credentials directly',('confirm_booking','inspect_payment')),
    AgentSpec('credential','Read validated booking credentials',('get_booking',)),
    AgentSpec('access','Coordinate entry through PMS and PAC',()),
    AgentSpec('session','Inspect authoritative parking-session state',('get_booking',)),
    AgentSpec('exit','Coordinate policy-approved exit and charge',()),
    AgentSpec('notification','Record local booking/session events',()),
    AgentSpec('operations','Inspect authoritative reservation, slot and interval state',('get_booking','get_slot_status','get_available_slots','get_available_slots_filtered')),
    AgentSpec('support','Read customer-owned support aggregates; never expose case messages to model context',('support_summary',)),
    AgentSpec('monitoring','Read sanitised worker and platform health for operators only',('worker_health','platform_health')),
    AgentSpec('facility_operations','Inspect tenant-scoped health/reconciliation',()),
    AgentSpec('platform_diagnostics','Read sanitised service diagnostics',()),
]}
TO_AGENT={'list_facilities':'discovery','facility_inventory':'discovery','get_facility':'discovery','search_parking':'discovery','search_parking_filtered':'discovery','get_slot_status':'operations','get_available_slots':'operations','get_available_slots_filtered':'operations',
          'get_booking':'operations',
          'create_hold':'reservation','cancel_booking':'reservation','confirm_booking':'payment',
          'support_summary':'support','worker_health':'monitoring','platform_health':'monitoring','inspect_payment':'payment'}

def record(dbconn,run_id,agent,event,payload=None,status='OK',parent=None):
    details = dict(payload) if isinstance(payload, dict) else ({'value': payload} if payload is not None else {})
    try:
        from .observability import current_request_id
        correlation_id = current_request_id()
    except Exception:
        correlation_id = None
    if correlation_id:
        details.setdefault('correlation_id', correlation_id)
    try:
        from .telemetry import record_agent
        record_agent(agent, status)
    except Exception:
        pass
    with dbconn() as db:
        db.execute('INSERT INTO agent_events(run_id,agent_id,event,status,created_at,details,parent_agent) VALUES (?,?,?,?,?,?,?)',
          (run_id,agent,event,status,int(time.time()),json.dumps(details,separators=(',',':'),default=str)[:5000],parent))

def start(dbconn,user,text):
    run_id=str(uuid.uuid4());now=int(time.time())
    with dbconn() as db:
        db.execute('INSERT INTO agent_runs(run_id,user_id,status,intent,started_at,finished_at) VALUES (?,?,?,?,?,NULL)',
            (run_id,user['id'],'RUNNING','unknown',now))
    record(dbconn,run_id,'conversation','INPUT_ACCEPTED',{'characters':len(text)})
    return run_id

def finish(dbconn,run_id,status,intent='unknown'):
    with dbconn() as db:
        db.execute('UPDATE agent_runs SET status=?,intent=?,finished_at=? WHERE run_id=?',
            (status,intent,int(time.time()),run_id))

def dispatch(dbconn,run_id,agent,tool,args,prepare,user,*,task=None,parent='supervisor',conversation_id=None):
    spec=AGENTS.get(agent)
    if spec is None or tool not in spec.tools:
        raise HTTPException(403,'Agent tool permission denied')
    task=task or Handoff.for_tool(tool,args)
    metadata={'tool':task.tool,'job_id':task.job_id,'phase':task.phase}
    record(dbconn,run_id,agent,'TOOL_PROPOSED',metadata,parent=parent)
    began=time.monotonic()
    try:
        # This callback is server-owned. It never accepts a model-selected
        # callable and always goes through the existing Safety/executor.
        from .agent_platform.gateway import enabled, specialist
        from .agent_platform.contracts import GOALS
        def execute():
            from .telemetry import span, record_tool
            with span('parkflow.agent.tool', {'agent.role': agent, 'tool.name': task.tool, 'tool.phase': task.phase}):
                return _execute_bound_tool(task, user, run_id, prepare, record_tool)
        def _execute_bound_tool(task, user, run_id, prepare, record_tool):
            if task.tool == 'support_summary':
                if user.get('role') != 'customer':
                    raise HTTPException(403, 'Customer support scope required')
                from .support_api import customer_case_summary
                result = customer_case_summary(user['id'])
                record_tool(task.tool, 'success')
                return {'status': 'EXECUTED', 'tool': task.tool, 'result': result}
            if task.tool == 'worker_health':
                if user.get('role') != 'operator':
                    raise HTTPException(403, 'Operator scope required')
                from .agent_platform.store import Store
                result = Store().health_snapshot(freshness_seconds=15)
                record_tool(task.tool, 'success')
                return {'status': 'EXECUTED', 'tool': task.tool, 'result': result}
            if task.tool == 'platform_health':
                if user.get('role') != 'operator':
                    raise HTTPException(403, 'Operator scope required')
                import asyncio, os
                from contextlib import closing
                from . import main as gateway_main
                from .readiness_api import collect_readiness
                from .cache import _redis_client
                from .model_connection import connection
                from .resilience import breakers
                try:
                    readiness = asyncio.run(collect_readiness(gateway_main))
                except Exception as exc:
                    readiness = {'probe_collection': 'unavailable'}
                try:
                    with closing(gateway_main.dbconn()) as connection_db:
                        connection_db.execute('SELECT 1')
                    database = 'ready'
                except Exception:
                    database = 'unavailable'
                redis = _redis_client()
                try:
                    cache_state = 'disabled' if redis is None and not (os.getenv('PARKFLOW_CACHE_REDIS_URL') or os.getenv('AGENT_REDIS_URL')) else ('ready' if redis and redis.ping() else 'unavailable')
                except Exception:
                    cache_state = 'unavailable'
                model_state = connection.status()
                result = {'services': readiness, 'database': database, 'redis_cache': cache_state,
                          'model_inference_verified': bool(model_state.get('inference_verified')),
                          'model_mode': os.getenv('GEMMA_MODE', 'deterministic_test'),
                          'circuit_breakers': breakers.snapshot()}
                record_tool(task.tool, 'success')
                return {'status': 'EXECUTED', 'tool': task.tool, 'result': result}
            if task.tool == 'inspect_payment':
                if user.get('role') != 'customer':
                    raise HTTPException(403, 'Customer payment scope required')
                reservation_id = task.arguments.get('reservation_id')
                if not reservation_id:
                    raise HTTPException(422, 'Reservation ID is required')
                booking = prepare(user, 'get_booking', {'reservation_id': reservation_id}, run_id=run_id)
                if booking.get('status') != 'EXECUTED' or booking.get('tool') != 'get_booking':
                    raise HTTPException(502, 'Authoritative booking status unavailable')
                source = booking.get('result') or {}
                result = {'reservation_id': source.get('reservation_id'),
                          'status': source.get('status'), 'payment_status': source.get('payment_status'),
                          'amount_paid': source.get('amount_paid'),
                          'scheduled_amount': source.get('scheduled_amount'),
                          'currency': 'INR', 'payment_mode': source.get('payment_mode', 'configured')}
                record_tool(task.tool, 'success')
                return {'status': 'EXECUTED', 'tool': task.tool, 'result': result}
            result = prepare(user,task.tool,dict(task.arguments),run_id=run_id)
            record_tool(task.tool, result.get('status','unknown'))
            return result
        if task.tool in {'list_facilities','facility_inventory'}:
            # Core directory reads remain available when model workers are offline.
            # Only the worker path is represented as distributed execution.
            from .model_connection import connection
            import os
            from .model_config import LIVE_MODES
            model_ready = os.getenv('GEMMA_MODE') not in LIVE_MODES or connection.status()['inference_verified']
            if enabled() and model_ready:
                outcome=specialist(user,run_id,task.tool,execute,conversation_id)
            else:
                record(dbconn,run_id,agent,'CORE_READ_ONLY',{'distributed':False},parent=parent)
                outcome=execute()
        elif enabled() and task.tool in GOALS:
            outcome=specialist(user,run_id,task.tool,execute,conversation_id)
        else:
            outcome=execute()
        expected='AWAITING_CONFIRMATION' if task.phase=='write' else 'EXECUTED'
        if not isinstance(outcome,dict) or outcome.get('status')!=expected or outcome.get('tool',tool)!=tool:
            raise HTTPException(502,'Unexpected authoritative tool outcome')
        if task.phase=='read':
            check_read_evidence(task,outcome.get('result'))
        elif not isinstance(outcome.get('receipt'),str) or not outcome['receipt']:
            raise HTTPException(502,'Missing trusted confirmation receipt')
    except Exception as exc:
        record(dbconn,run_id,agent,'TOOL_FAILED',
               {**metadata,'error_type':type(exc).__name__,'elapsed_ms':int((time.monotonic()-began)*1000)},
               'FAILED',parent)
        raise
    record(dbconn,run_id,agent,'TOOL_RESULT',
           {**metadata,'status':outcome['status'],'elapsed_ms':int((time.monotonic()-began)*1000)},'OK',parent)
    return outcome


def run_message(dbconn,user,text,context,plan,prepare,*,recommend=None,conversation_id=None):
    run_id=start(dbconn,user,text)
    try:
        intent_job=str(uuid.uuid4())
        record(dbconn,run_id,'intent','INTENT_REQUESTED',{'job_id':intent_job},parent='supervisor')
        began=time.monotonic()
        try:
            p,interpreted=IntentSpecialist().interpret(plan,text,context)
        except Exception:
            record(dbconn,run_id,'intent','INTENT_FAILED',{'job_id':intent_job},'FAILED','supervisor')
            raise
        intent=interpreted.intent
        intent_outcome=(
            'OK' if interpreted.status=='READY_FOR_SAFETY_REVIEW' else
            'WAITING_FOR_USER' if interpreted.status=='NEEDS_CLARIFICATION' else 'REJECTED'
        )
        record(dbconn,run_id,'intent','INTENT_RESULT',
               {'job_id':intent_job,'status':interpreted.status,'intent':intent,
                'elapsed_ms':int((time.monotonic()-began)*1000)},intent_outcome,'supervisor')
        record(dbconn,run_id,'supervisor','PLAN_VALIDATED',
               {'intent':intent,'status':interpreted.status,'intent_job_id':intent_job},parent='conversation')
        if interpreted.status!='READY_FOR_SAFETY_REVIEW':
            record(dbconn,run_id,'conversation','CLARIFICATION_OR_REJECTION',
                   {'question_count':len(p.get('clarification_questions') or [])})
            finish(dbconn,run_id,'WAITING_FOR_USER',intent)
            return {'status':p['status'],'plan':p,'message':p.get('explanation'),'run_id':run_id}
        # Validate the complete proposed sequence before dispatching any step.
        tasks=[]
        per_agent={}
        for sequence,call in enumerate(interpreted.proposed_tool_calls,start=1):
            if call.get('phase') not in ('read','write') or call.get('execution_order',sequence)!=sequence:
                raise HTTPException(422,'Invalid ordered specialist handoff')
            tool=call.get('tool')
            if not isinstance(tool,str) or tool not in TO_AGENT:
                raise HTTPException(403,'Supervisor proposed unregistered tool')
            task=Handoff.for_tool(tool,call.get('arguments'),call.get('phase'))
            agent=TO_AGENT[tool]
            per_agent[agent]=per_agent.get(agent,0)+1
            if per_agent[agent]>AGENTS[agent].max_steps:
                raise HTTPException(422,'Specialist step limit exceeded')
            origin=task.arguments.get('origin','')
            if task.tool in SEARCH_TOOLS and ',' in origin and origin!=context.get('origin'):
                raise HTTPException(422,'User must supply verified search coordinates')
            tasks.append(task)
        if any(task.phase=='write' for task in tasks[:-1]):
            raise HTTPException(422,'A write proposal must terminate this turn')
        actions=[];rankings=[]
        for task in tasks:
            agent=TO_AGENT[task.tool]
            from .agent_platform.gateway import enabled, collaborate
            import os as _os
            from .agent_platform.gateway import orchestration_mode
            adaptive = (task.tool in SEARCH_TOOLS and recommend is not None and not enabled()
                        and orchestration_mode() == 'dynamic')
            if task.tool in SEARCH_TOOLS and not enabled() and not adaptive:
                from .model_config import LIVE_MODES
                import os
                if os.getenv('GEMMA_MODE') in LIVE_MODES:
                    raise HTTPException(503,'Independent workers are required for live AI discovery')
            distributed = enabled() and task.tool in SEARCH_TOOLS and recommend is not None
            if distributed:
                outcome=collaborate(user,run_id,task,prepare,recommend,conversation_id=conversation_id)
                record(dbconn,run_id,'supervisor','DISTRIBUTED_DISCOVERY_COMPLETED',{'root':outcome['distributed_root']})
            elif adaptive:
                from .orchestration.gateway_tools import adaptive_discovery
                outcome=adaptive_discovery(user,run_id,task,prepare,recommend,context=context)
                record(dbconn,run_id,'supervisor','ADAPTIVE_DISCOVERY_COMPLETED',outcome['result']['orchestration']['counts'])
                distributed=True  # already verified and ranked
            else:
                outcome=dispatch(dbconn,run_id,agent,task.tool,task.arguments,prepare,user,task=task,conversation_id=conversation_id)
            if task.tool in SEARCH_TOOLS and recommend is not None and not distributed:
                recommend_job=str(uuid.uuid4())
                parent_link={'job_id':recommend_job,'upstream_job_id':task.job_id}
                record(dbconn,run_id,'recommendation','RECOMMENDATION_REQUESTED',parent_link,parent='discovery')
                began=time.monotonic()
                try:
                    result,rankings=RecommendationSpecialist().rank(task,outcome.get('result'),recommend,context=context)
                except Exception:
                    record(dbconn,run_id,'recommendation','RECOMMENDATION_FAILED',parent_link,'FAILED','discovery')
                    raise
                outcome={**outcome,'result':result}
                record(dbconn,run_id,'recommendation','RANKED_VERIFIED_CANDIDATES',
                       {**parent_link,'count':len(rankings),'elapsed_ms':int((time.monotonic()-began)*1000)},
                       parent='discovery')
            actions.append(outcome)
        final='AWAITING_CONFIRMATION' if any(x['status']=='AWAITING_CONFIRMATION' for x in actions) else 'COMPLETED'
        record(dbconn,run_id,'conversation','OUTCOME_READY',{'state':final})
        finish(dbconn,run_id,final,intent)
        return {'status':'PROPOSED_OR_EXECUTED','plan':p,'actions':actions,'rankings':rankings,'run_id':run_id}
    except Exception:
        record(dbconn,run_id,'supervisor','RUN_FAILED',{},'FAILED')
        finish(dbconn,run_id,'FAILED')
        raise


def trace_operation(dbconn,user,agent,intent,status,context=None):
    """Record evidence for normal (non-LLM) service operations as specialist tasks.
    Does not itself execute anything or authorize a transaction.
    """
    if agent not in AGENTS:raise ValueError('Agent is not registered')
    run=start(dbconn,user,intent)
    record(dbconn,run,agent,'AUTHORITATIVE_SERVICE_RESULT',context,status,parent=None)
    finish(dbconn,run,status,intent)
    return run
