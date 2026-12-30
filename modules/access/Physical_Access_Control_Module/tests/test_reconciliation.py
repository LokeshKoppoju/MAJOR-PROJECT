from app.core import AccessService, Direction, Gate, GateState, now_ms, sign

SECRET = b'reconcile-test-secret-32-bytes!!'

def build(db):
    s = AccessService(str(db))
    if 'G1' not in s.gates:s.add_gate(Gate('G1','PARK-1',Direction.ENTRY,controller_id='C1'))
    s.add_key('K1', SECRET)
    return s

def cmd(action='OPEN', **overrides):
    issued=now_ms(); c={
      'command_id':'recon-'+action+'-001','nonce':'nonce-'+action+'-001',
      'parking_id':'PARK-1','gate_id':'G1','direction':'ENTRY','action':action,
      'issued_at_ms':issued,'expires_at_ms':issued+10000,'key_id':'K1','authorization_ref':'AUTH-1'}
    c.update(overrides); return c,sign(SECRET,c)

def test_restart_reconciles_external_open_state(tmp_path):
    db=tmp_path/'recon.db'; s1=build(db); c,sig=cmd(); assert s1.execute_open(c,sig)['status']=='OPENED'; s1.security_store.close()
    s2=build(db)
    result=s2.reconcile_gate('G1')
    assert result['status']=='FAULT'; assert result['observed_state']=='OPEN'; assert s2.gates['G1'].state==GateState.FAULT

def test_restart_does_not_assume_closed_and_open_again(tmp_path):
    db=tmp_path/'recon2.db'; s1=build(db); c,sig=cmd(); s1.execute_open(c,sig); s1.security_store.close()
    s2=build(db); s2.reconcile_gate('G1')
    c2,sig2=cmd(command_id='new-command-002',nonce='new-nonce-002')
    try: s2.execute_open(c2,sig2); assert False
    except Exception as e: assert e.code=='GATE_BUSY'

def test_sensor_disagreement_is_fail_safe(tmp_path):
    s=build(tmp_path/'sensor.db'); c,sig=cmd(); assert s.execute_open(c,sig)['status']=='OPENED'
    ctrl=s.controllers['C1']; ctrl.set_reported_state_for_test(GateState.CLOSED)
    result=s.reconcile_gate('G1')
    assert result['status']=='FAULT'; assert 'sensor disagreement' in result['reason']; assert s.gates['G1'].state==GateState.FAULT

def test_controller_offline_reconciliation_is_fail_safe(tmp_path):
    s=build(tmp_path/'offline.db'); s.controllers['C1'].online=False
    result=s.reconcile_gate('G1')
    assert result['status']=='FAULT'; assert s.gates['G1'].state==GateState.FAULT

def test_matching_controller_state_reconciles(tmp_path):
    s=build(tmp_path/'match.db'); result=s.reconcile_gate('G1')
    assert result['status']=='SYNCHRONIZED'; assert result['state']=='CLOSED'
