from app.core import AccessService, Direction, Gate, GateState, now_ms, sign

SECRET = b'persistence-test-secret-32-bytes!!'


def build_service(db_path):
    svc = AccessService(str(db_path))
    if 'G1' not in svc.gates:svc.add_gate(Gate('G1', 'PARK-1', Direction.ENTRY, controller_id='C1'))
    svc.add_key('K1', SECRET)
    return svc


def command(**overrides):
    issued = now_ms()
    c = {
        'command_id': 'cmd-persist-001',
        'nonce': 'nonce-persist-001',
        'parking_id': 'PARK-1',
        'gate_id': 'G1',
        'direction': 'ENTRY',
        'action': 'OPEN',
        'issued_at_ms': issued,
        'expires_at_ms': issued + 10_000,
        'key_id': 'K1',
        'authorization_ref': 'AUTH-1',
    }
    c.update(overrides)
    return c, sign(SECRET, c)


def test_nonce_replay_survives_service_restart(tmp_path):
    db = tmp_path / 'security.db'
    svc1 = build_service(db)
    c, sig = command()
    assert svc1.execute_open(c, sig)['status'] == 'OPENED'
    svc1.security_store.close()

    svc2 = build_service(db)
    c2 = dict(c, command_id='cmd-persist-002')
    sig2 = sign(SECRET, c2)
    try:
        svc2.execute_open(c2, sig2)
        assert False, 'replayed nonce was accepted after restart'
    except Exception as exc:
        assert getattr(exc, 'code', None) == 'REPLAY_DETECTED'
    finally:
        svc2.security_store.close()


def test_idempotency_record_survives_service_restart(tmp_path):
    db = tmp_path / 'security.db'
    svc1 = build_service(db)
    c, sig = command()
    first = svc1.execute_open(c, sig)
    svc1.security_store.close()

    svc2 = build_service(db)
    try:
        second = svc2.execute_open(c, sig)
        assert second['idempotent_replay'] is True
        assert second['status'] == first['status']
    finally:
        svc2.security_store.close()


def test_concurrent_distinct_commands_cannot_consume_same_nonce(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    db = tmp_path / 'security.db'
    svc = build_service(db)
    # Serialize service execution exactly as the HTTP boundary does, while the
    # persistent UNIQUE nonce constraint remains the cross-process safety net.
    base, _ = command()
    commands = [dict(base, command_id=f'cmd-{i}') for i in range(12)]
    signed = [(c, sign(SECRET, c)) for c in commands]
    results = []
    def run(item):
        c, s = item
        try:
            return svc.execute_open(c, s)
        except Exception as e:
            return getattr(e, 'code', type(e).__name__)
    with ThreadPoolExecutor(max_workers=12) as pool:
        results = list(pool.map(run, signed))
    assert sum(isinstance(r, dict) and r.get('status') == 'OPENED' for r in results) == 1
    assert sum(r == 'REPLAY_DETECTED' for r in results) == 11
    svc.security_store.close()
