"""Canonical model-only Kaggle launcher for ParkFlow (not the Windows services).

Usage in Kaggle: python kaggle/serve_gemma.py start|status|stop
Requires GEMMA_GGUF_PATH, GEMMA_API_KEY and an existing CUDA llama-server.
It never accepts a model or URL proposed by an LLM.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

WORKDIR=Path(os.environ.get('KAGGLE_WORKING_DIR','/kaggle/working'))
PID_FILE=WORKDIR/'parkflow-gemma.pid.json'
LOG_FILE=WORKDIR/'gemma-server.log'
HOST='127.0.0.1'
PORT=int(os.environ.get('GEMMA_KAGGLE_PORT','8081'))


def binary_path() -> Path:
    explicit=os.environ.get('LLAMA_SERVER_BIN')
    paths=[Path(explicit)] if explicit else [WORKDIR/'llama.cpp/build/bin/llama-server',
           WORKDIR/'llama.cpp/llama.cpp/build/bin/llama-server',
           WORKDIR/'llama.cpp/llama.cpp/llama.cpp/build/bin/llama-server']
    for candidate in paths:
        if candidate.is_file() and os.access(candidate,os.X_OK):
            return candidate.resolve()
    raise RuntimeError('No executable llama-server found; set LLAMA_SERVER_BIN to the existing CUDA build')


def listener_active() -> bool:
    with socket.socket() as sock:
        sock.settimeout(0.3)
        return sock.connect_ex((HOST,PORT))==0


def owned_process() -> int | None:
    if not PID_FILE.exists():return None
    try:
        record=json.loads(PID_FILE.read_text())
        pid=int(record['pid']); expected=str(Path(record['binary']).resolve())
        if pid<=1:return None
        cmdline=Path(f'/proc/{pid}/cmdline').read_bytes().split(b'\0')
        if cmdline and str(Path(os.fsdecode(cmdline[0])).resolve())==expected:
            return pid
    except (OSError,KeyError,ValueError,TypeError,json.JSONDecodeError):
        pass
    return None


def terminate_owned(pid:int) -> None:
    if owned_process()!=pid:
        raise RuntimeError('Refusing to stop a process that does not match the recorded llama-server executable')
    os.kill(pid,signal.SIGTERM)
    deadline=time.monotonic()+10
    while time.monotonic()<deadline:
        if not Path(f'/proc/{pid}').exists():break
        time.sleep(.2)
    if PID_FILE.exists():PID_FILE.unlink()


def secure_request(path:str,key:str,body:dict|None=None,timeout:float=10) -> dict:
    data=None if body is None else json.dumps(body).encode()
    req=urllib.request.Request(f'http://{HOST}:{PORT}{path}', data=data,
        headers={'Authorization':'Bearer '+key,'Content-Type':'application/json'},
        method='GET' if data is None else 'POST')
    with urllib.request.urlopen(req,timeout=timeout) as response:
        if response.status!=200:raise RuntimeError('Model service did not report HTTP 200')
        raw=response.read(128*1024+1)
    if len(raw)>128*1024:raise RuntimeError('Inference response exceeded size limit')
    return json.loads(raw)


def start():
    if PID_FILE.exists():
        if owned_process():raise RuntimeError('ParkFlow Gemma is already running; use status/stop')
        raise RuntimeError('Stale/foreign PID record: inspect it and remove manually, never kill an unknown process')
    if listener_active():raise RuntimeError('Port is already occupied; refusing to start on an unknown listener')
    key=os.environ.get('GEMMA_API_KEY','')
    if len(key)<32 or any(c.isspace() for c in key):raise RuntimeError('Set a strong GEMMA_API_KEY in Kaggle private environment')
    model=Path(os.environ.get('GEMMA_GGUF_PATH',''))
    if not model.is_file() or model.suffix.casefold()!='.gguf':raise RuntimeError('GEMMA_GGUF_PATH must name the uploaded GGUF file')
    binary=binary_path()
    alias=os.environ.get('GEMMA_MODEL','gemma-4-e4b-it')
    if not alias or len(alias)>128:raise RuntimeError('Invalid GEMMA_MODEL alias')
    context=os.environ.get('GEMMA_CONTEXT_SIZE','4096')
    if not context.isdecimal() or not 512<=int(context)<=32768:raise RuntimeError('Invalid GEMMA_CONTEXT_SIZE')
    # Validate the active build's flags rather than relying on other recipe variants.
    help_result=subprocess.run([str(binary),'--help'],capture_output=True,text=True,timeout=20)
    help_text=help_result.stdout+'\n'+help_result.stderr
    for flag in ('--reasoning','--alias','--port'):
        if flag not in help_text:raise RuntimeError('Installed llama-server does not support required flag: '+flag)
    args=[str(binary),'-m',str(model),'--host',HOST,'--port',str(PORT),
          '-ngl',os.environ.get('GEMMA_GPU_LAYERS','all'),'-c',context,
          '--reasoning','off','--alias',alias]
    env={**os.environ,'LLAMA_API_KEY':key}
    WORKDIR.mkdir(parents=True,exist_ok=True)
    with LOG_FILE.open('ab') as log:
        process=subprocess.Popen(args,env=env,stdout=log,stderr=subprocess.STDOUT,start_new_session=True)
    PID_FILE.write_text(json.dumps({'pid':process.pid,'binary':str(binary),'port':PORT}))
    try:
        deadline=time.monotonic()+int(os.environ.get('GEMMA_STARTUP_TIMEOUT_SECONDS','240'))
        while time.monotonic()<deadline:
            if process.poll() is not None:raise RuntimeError('llama-server exited before becoming ready; inspect gemma-server.log')
            try:
                response=secure_request('/v1/models',key,timeout=3)
                ids={m.get('id') for m in response.get('data',[]) if isinstance(m,dict)}
                if alias in ids:break
            except (urllib.error.URLError,TimeoutError,ValueError,KeyError):pass
            time.sleep(2)
        else:raise RuntimeError('Model list did not advertise the configured alias before the deadline')
        # An actual completion is needed; /health by itself is insufficient.
        completion=secure_request('/v1/chat/completions',key,{
            'model':alias,'messages':[{'role':'user','content':'Reply with the single word READY'}],
            'temperature':0,'max_tokens':32,'stream':False},timeout=120)
        if completion.get('model')!=alias or not isinstance((completion.get('choices') or [{}])[0].get('message',{}).get('content'),str):
            raise RuntimeError('Invalid model completion contract or unexpected model alias')
        print('Authenticated models + chat completion verified on Kaggle localhost:'+str(PORT))
        print('Running PID:',process.pid,'Log:',LOG_FILE)
        print('This does NOT prove the Windows tunnel, Supervisor JSON schema, or GPU allocation.')
    except Exception:
        # Only the process this invocation started can be terminated.
        try:terminate_owned(process.pid)
        except (OSError,RuntimeError):pass
        raise


def status():
    pid=owned_process()
    print('Recorded process:',pid if pid else 'not active or not owned')
    print('Port occupied:',listener_active())
    print('Log:',LOG_FILE)


def stop():
    pid=owned_process()
    if pid is None:raise RuntimeError('No verified ParkFlow llama-server process to stop')
    terminate_owned(pid)
    print('Stopped managed Gemma server PID:',pid)


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command',choices=('start','status','stop'),nargs='?',default='start')
    command=parser.parse_args(argv).command
    {'start':start,'status':status,'stop':stop}[command]()


if __name__=='__main__':
    try:main()
    except Exception as exc:
        print('Gemma launcher error:',str(exc),file=sys.stderr)
        raise SystemExit(1)
