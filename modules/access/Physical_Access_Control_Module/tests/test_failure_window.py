from app.core import AccessService, Direction, Gate, GateState, now_ms, sign

SECRET = b'failure-window-secret-32-bytes!!'

def build(db):
    s=AccessService(str(db))
    if 'G1' not in s.gates:s.add_gate(Gate('G1','PARK-1',Direction.ENTRY,controller_id='C1'))
    s.add_key('K1',SECRET); return s

def cmd(action='OPEN', **overrides):
    issued=now_ms(); c={'command_id':'fw-'+action+'-001','nonce':'fw-nonce-'+action,'parking_id':'PARK-1','gate_id':'G1','direction':'ENTRY','action':action,'issued_at_ms':issued,'expires_at_ms':issued+10000,'key_id':'K1','authorization_ref':'AUTH-FW'}; c.update(overrides); return c,sign(SECRET,c)

def test_response_lost_after_open_is_recovered_without_second_physical_action(tmp_path):
    s=build(tmp_path/'lost.db'); c,sig=cmd(); original=s._commit_security_state; calls=[]
    def crash_once(command,fingerprint,response):
        if not calls:
            calls.append(1); raise RuntimeError('simulated response loss / process crash window')
        return original(command,fingerprint,response)
    s._commit_security_state=crash_once
    try: s.execute_open(c,sig); assert False
    except RuntimeError: pass
    assert s.controllers['C1'].commands == [('G1', c['command_id'])]
    s._commit_security_state=original
    result=s.execute_open(c,sig)
    assert result['status']=='ALREADY_OPEN'
    assert len(s.controllers['C1'].commands)==1
    assert s.security_store.get_idempotency(c['command_id']) is not None

def test_response_lost_after_close_is_recovered_without_second_close(tmp_path):
    s=build(tmp_path/'lost-close.db'); open_cmd,open_sig=cmd(); s.execute_open(open_cmd,open_sig)
    close_cmd,close_sig=cmd('CLOSE', command_id='fw-close-001', nonce='fw-nonce-close')
    original=s._commit_security_state; calls=[]
    def crash_once(command,fingerprint,response):
        if not calls:
            calls.append(1); raise RuntimeError('simulated response loss')
        return original(command,fingerprint,response)
    s._commit_security_state=crash_once
    try: s.execute_close(close_cmd,close_sig); assert False
    except RuntimeError: pass
    s._commit_security_state=original
    result=s.execute_close(close_cmd,close_sig)
    assert result['status']=='ALREADY_CLOSED'
    assert s.controllers['C1'].physical_state==GateState.CLOSED

def test_concurrent_open_close_are_serialized_and_never_leave_impossible_state(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    s=build(tmp_path/'race.db')
    oc,osig=cmd()
    cc,csig=cmd('CLOSE', command_id='fw-close-race', nonce='fw-close-race')
    def do_open(): return s.execute_open(oc,osig)
    def do_close(): return s.execute_close(cc,csig)
    with ThreadPoolExecutor(max_workers=2) as ex:
        results=list(ex.map(lambda f:f(), [do_open, do_close]))
    assert all(r['status'] in {'OPENED','ALREADY_OPEN','CLOSED','ALREADY_CLOSED'} for r in results)
    assert s.gates['G1'].state in {GateState.OPEN, GateState.CLOSED}
    assert s.controllers['C1'].physical_state == s.gates['G1'].state
