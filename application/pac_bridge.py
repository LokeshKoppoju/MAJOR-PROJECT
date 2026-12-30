"""Durable, local-only PAC command state machine.

A successful OPEN does not imply a successful CLOSE.  PMS is acknowledged only
when both separately signed controller commands have positively completed.
A timeout/ambiguous outcome is never treated as rejection or permission to retry.
"""
import base64, hashlib, hmac, json, os, secrets, sqlite3, time
import httpx
from fastapi import HTTPException

PAC=os.getenv('PAC_URL','http://127.0.0.1:8003').rstrip('/')
if PAC not in {'http://127.0.0.1:8003','http://localhost:8003'}:
    raise RuntimeError('PAC_URL must reference the configured loopback service')


def _sign(payload):
    key=os.getenv('PAC_SIGNING_SECRET','')
    if len(key)<32:raise HTTPException(503,'PAC signing secret unconfigured')
    wire=json.dumps(payload,separators=(',',':'),sort_keys=True).encode()
    return base64.urlsafe_b64encode(hmac.new(key.encode(),wire,hashlib.sha256).digest()).decode().rstrip('=')


def _command(command_id,parking_id,gate_id,direction,action):
    now=int(time.time()*1000)
    return {'command_id':command_id,'nonce':secrets.token_urlsafe(20),
            'parking_id':parking_id,'gate_id':gate_id,'direction':direction,
            'action':action,'issued_at_ms':now,'expires_at_ms':now+10000,
            'key_id':'pms-key-1','authorization_ref':command_id.removeprefix('close-')}


def _set(db,command_id,state,detail=None,result=None,close_payload=None):
    # The command journal is an operator-readable record even after an HTTP failure.
    db.execute('UPDATE pac_outbox SET state=?,updated_at=?,detail=?,result=COALESCE(?,result),close_payload=COALESCE(?,close_payload) WHERE command_id=?',
               (state,int(time.time()),json.dumps(detail or {},separators=(',',':')),json.dumps(result) if result is not None else None,
                json.dumps(close_payload,separators=(',',':'),sort_keys=True) if close_payload is not None else None,command_id))


def _post(gate_id,action,payload):
    try:
        with httpx.Client(timeout=3,follow_redirects=False,trust_env=False) as client:
            r=client.post(f'{PAC}/api/v1/gates/{gate_id}/{action.lower()}',json=payload,
                          headers={'X-Access-Signature':_sign(payload)})
        if r.status_code!=200:
            return 'REJECTED',{'http_status':r.status_code}
        result=r.json()
        expected={'OPEN':{'OPENED'},'CLOSE':{'CLOSED','ALREADY_CLOSED'}}[action]
        if not isinstance(result,dict) or result.get('status') not in expected or result.get('command_id')!=payload['command_id']:
            return 'UNCERTAIN',{'reason':'INVALID_PAC_ACK'}
        return 'ACKNOWLEDGED',result
    except (httpx.RequestError,ValueError):
        return 'UNCERTAIN',{'reason':'PAC_TIMEOUT_OR_INVALID_RESPONSE'}


def _failure(command_id,reason,status,detail):
    return {'acknowledged':False,'controller_reference':command_id,
            'state':status,'reason':reason,'reconciliation_required':status not in {'ACKNOWLEDGED','REJECTED'},
            'detail':detail}


def dispatch_pac(db_file,command_id,parking_id,gate_id,direction):
    _sign({})  # fail closed on missing signer, before creating a command
    db=sqlite3.connect(db_file,timeout=10,isolation_level=None)
    db.row_factory=sqlite3.Row
    try:
        db.execute('BEGIN IMMEDIATE')
        old=db.execute('SELECT * FROM pac_outbox WHERE command_id=?',(command_id,)).fetchone()
        if old:
            payload=json.loads(old['payload'])
            if old['parking_id']!=parking_id or payload['gate_id']!=gate_id or payload['direction']!=direction:
                db.execute('ROLLBACK');raise HTTPException(409,'Command target mismatch')
            # Never retransmit an old OPEN nonce on an ambiguous outcome.
            # If an operator reconciles the gate, PMS still reconciles its own session.
            if old['result']:
                db.execute('COMMIT');return json.loads(old['result'])
            db.execute('COMMIT')
            return _failure(command_id,'ORIGINAL_COMMAND_REQUIRES_RECONCILIATION',old['state'],old['detail'])
        payload=_command(command_id,parking_id,gate_id,direction,'OPEN')
        db.execute('INSERT INTO pac_outbox(command_id,payload,parking_id,state,updated_at) VALUES (?,?,?,?,?)',
                   (command_id,json.dumps(payload,separators=(',',':'),sort_keys=True),parking_id,'PENDING',int(time.time())))
        db.execute('COMMIT')
        db.execute('UPDATE pac_outbox SET attempts=attempts+1 WHERE command_id=?',(command_id,))
        status,opened=_post(gate_id,'OPEN',payload)
        if status!='ACKNOWLEDGED':
            state='REJECTED' if status=='REJECTED' else 'UNCERTAIN'
            answer=_failure(command_id,'PAC_OPEN_'+state,state,opened)
            _set(db,command_id,state,opened,answer if state=='REJECTED' else None)
            return answer
        _set(db,command_id,'OPEN_ACKNOWLEDGED',opened)
        # The prototype reports a deterministic synthetic vehicle-passage event.
        # This is NOT a physical beam sensor acknowledgement.
        event={'event_id':'passage-'+command_id,'kind':'SIMULATED_PASSAGE','occurred_at_ms':int(time.time()*1000)}
        closed_payload=_command('close-'+command_id,parking_id,gate_id,direction,'CLOSE')
        _set(db,command_id,'CLOSE_PENDING',event,close_payload=closed_payload)
        db.execute('UPDATE pac_outbox SET attempts=attempts+1 WHERE command_id=?',(command_id,))
        close_status,closed=_post(gate_id,'CLOSE',closed_payload)
        if close_status!='ACKNOWLEDGED':
            state='CLOSE_FAILED' if close_status=='REJECTED' else 'CLOSE_UNCERTAIN'
            answer=_failure(command_id,state,state,{'open':opened,'close':closed,'passage':event})
            _set(db,command_id,state,answer)
            return answer
        answer={'acknowledged':True,'controller_reference':command_id,'state':'ACKNOWLEDGED',
                'pac_result':opened,'post_passage_close':closed,'passage':event,
                'reconciliation_required':False}
        _set(db,command_id,'ACKNOWLEDGED',answer,answer)
        return answer
    finally:db.close()


def reconcile_pac(db_file,command_id):
    """Staff-only read of original durable PAC execution and current gate state.

    This endpoint does not redispatch an ambiguous OPEN or silently transition PMS.
    """
    db=sqlite3.connect(db_file,timeout=10)
    db.row_factory=sqlite3.Row
    try:
        row=db.execute('SELECT * FROM pac_outbox WHERE command_id=?',(command_id,)).fetchone()
        if row is None:raise HTTPException(404,'PAC command not found')
        payload=json.loads(row['payload'])
        headers={'X-Admin-Token':os.getenv('PAC_ADMIN_TOKEN','')}
        try:
            with httpx.Client(timeout=3,follow_redirects=False,trust_env=False) as client:
                status=client.get(PAC+'/api/v1/admin/commands/'+command_id,headers=headers)
                gate=client.get(PAC+'/api/v1/gates/'+payload['gate_id'])
            status.raise_for_status();gate.raise_for_status()
            response={'command_id':command_id,'outbox_state':row['state'],
                      'pac_execution':status.json(),'gate':gate.json(),
                      'requires_pms_staff_reconciliation':row['state']!='ACKNOWLEDGED'}
            db.execute('UPDATE pac_outbox SET updated_at=?,detail=? WHERE command_id=?',
                       (int(time.time()),json.dumps(response),command_id))
            db.commit()
            return response
        except (httpx.RequestError,httpx.HTTPStatusError,ValueError):
            raise HTTPException(503,'PAC command status unavailable; outcome remains uncertain')
    finally:db.close()
