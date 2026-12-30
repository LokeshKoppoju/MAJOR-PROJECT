"""Authenticated model/structured-planning probe; run on Windows against a live bridge.

Unlike the gateway's lightweight /health, this performs an actual chat completion.
It never prints tokens, prompts from user sessions, private URLs or response bodies.
"""
from __future__ import annotations
import argparse
import os
from pathlib import Path
import sys
import httpx

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from application.model_config import live_model_config
try:
    from dotenv import load_dotenv
except ImportError:
    load_dotenv=None


def checked_config():
    if load_dotenv:load_dotenv(ROOT/'.env',override=False)
    cfg = live_model_config(os.environ, os.getenv('GEMMA_MODE', ''))
    return cfg.url, cfg.key, cfg.model


def verify(url,key,model,contract=False):
    headers={'Authorization':'Bearer '+key}
    with httpx.Client(timeout=httpx.Timeout(90,connect=10),follow_redirects=False,trust_env=False) as client:
        r=client.get(url+'/models',headers=headers)
        r.raise_for_status()
        models={i.get('id') for i in r.json().get('data',[]) if isinstance(i,dict)}
        if model not in models:raise ValueError('Configured model ID not advertised by endpoint')
        print('Authenticated model list: expected model ID advertised.')
        payload={'model':model,'messages':[{'role':'user','content':'Reply with one word: READY'}],
                 'temperature':0,'stream':False,'max_tokens':64,'chat_template_kwargs':{'enable_thinking':False}}
        response=client.post(url+'/chat/completions',headers=headers,json=payload)
        response.raise_for_status()
        body=response.json()
        if body.get('model')!=model:
            raise ValueError('Completion returned a different model ID')
        choices=body.get('choices') or []
        if not choices or not str(choices[0].get('message',{}).get('content') or '').strip():
            raise ValueError('Completion did not return text')
        print('Authenticated live chat completion: passed (model ID matched).')
    if contract:
        sys.path.insert(0,str(ROOT/'modules'/'supervisor'/'Supervisor_Agent_Module'))
        from supervisor.adapter import LlamaCppHTTPAdapter
        from supervisor.core import SupervisorCore
        from supervisor.models import PlanStatus
        from datetime import datetime,timedelta,timezone
        start=(datetime.now(timezone.utc)+timedelta(days=2)).replace(hour=12,minute=0,second=0,microsecond=0)
        end=start+timedelta(hours=2)
        message='Find parking in Hyderabad for my car from '+start.isoformat()+' until '+end.isoformat()
        adapter=LlamaCppHTTPAdapter(url,model,key,timeout_seconds=90,allow_remote=url.startswith('https://'))
        result=SupervisorCore(adapter).plan(message)
        if result.status!=PlanStatus.READY_FOR_SAFETY_REVIEW:
            raise ValueError('Supervisor strict JSON/intent schema contract not satisfied: '+result.status.value)
        if not result.proposed_tool_calls or result.proposed_tool_calls[0].tool not in {'search_parking','search_parking_filtered'}:
            raise ValueError('Supervisor did not produce a valid read-only search proposal')
        print('Live Gemma -> strict Supervisor schema -> safe READ proposal: passed.')
        print('No tool execution, booking, payment or gate command was performed.')


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--supervisor-contract',action='store_true',help='Also validate live model output through the strict planning schema')
    opts=parser.parse_args(argv)
    try:
        verify(*checked_config(),contract=opts.supervisor_contract)
    except (ValueError,httpx.HTTPError,RuntimeError) as exc:
        # Keep endpoint URL, keys, provider response bodies and prompt details private.
        print('Bridge verification failed:',type(exc).__name__,file=sys.stderr)
        return 1
    return 0

if __name__=='__main__':raise SystemExit(main())
