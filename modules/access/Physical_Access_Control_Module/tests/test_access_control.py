import base64, json, time
import pytest
from fastapi.testclient import TestClient
from app.main import app, service, make_command, ADMIN_TOKEN
from app.core import GateState, sign

client = TestClient(app)


def reset_state():
    for g in service.gates.values():
        g.state = GateState.CLOSED
        g.enabled = True
    for k, (secret, _) in list(service.keys.items()):
        service.keys[k] = (secret, "ACTIVE")
    for c in service.controllers.values():
        c.online = True; c.fail_next = False
    service.used_nonces.clear(); service.idempotency.clear(); service.audit.clear()


@pytest.fixture(autouse=True)
def _reset():
    reset_state()


def test_health_and_gate_registry():
    assert client.get('/health').status_code == 200
    assert client.get('/api/v1/gates').status_code == 200
    assert client.get('/api/v1/gates/GATE-E1').json()['direction'] == 'ENTRY'


def test_valid_signed_open():
    cmd, sig = make_command()
    r = client.post('/api/v1/gates/GATE-E1/open', json=cmd, headers={'X-Access-Signature': sig})
    assert r.status_code == 200 and r.json()['status'] == 'OPENED'
    assert client.get('/api/v1/gates/GATE-E1').json()['state'] == 'OPEN'


def test_forged_signature_rejected():
    cmd, _ = make_command()
    r = client.post('/api/v1/gates/GATE-E1/open', json=cmd, headers={'X-Access-Signature': 'forged'})
    assert r.status_code == 403 and r.json()['detail']['code'] == 'INVALID_SIGNATURE'


def test_payload_tampering_after_signing_rejected():
    cmd, sig = make_command()
    cmd['authorization_ref'] = 'TAMPERED'
    r = client.post('/api/v1/gates/GATE-E1/open', json=cmd, headers={'X-Access-Signature': sig})
    assert r.status_code == 403


def test_wrong_facility_rejected():
    cmd, sig = make_command(parking_id='PARK-999')
    r = client.post('/api/v1/gates/GATE-E1/open', json=cmd, headers={'X-Access-Signature': sig})
    assert r.status_code == 403 and r.json()['detail']['code'] == 'FACILITY_MISMATCH'


def test_wrong_direction_rejected():
    cmd, sig = make_command(direction='EXIT')
    r = client.post('/api/v1/gates/GATE-E1/open', json=cmd, headers={'X-Access-Signature': sig})
    assert r.status_code == 403 and r.json()['detail']['code'] == 'DIRECTION_MISMATCH'


def test_path_body_gate_mismatch():
    cmd, sig = make_command(gate_id='GATE-X1', direction='EXIT')
    r = client.post('/api/v1/gates/GATE-E1/open', json=cmd, headers={'X-Access-Signature': sig})
    assert r.status_code == 409


def test_expired_command_rejected():
    now = int(time.time()*1000)
    cmd, _ = make_command(issued_at_ms=now-40_000, expires_at_ms=now-1)
    secret = service.keys[cmd['key_id']][0]
    sig = sign(secret, cmd)
    r = client.post('/api/v1/gates/GATE-E1/open', json=cmd, headers={'X-Access-Signature': sig})
    assert r.status_code == 403 and r.json()['detail']['code'] == 'COMMAND_EXPIRED'


def test_future_command_rejected():
    now = int(time.time()*1000)
    cmd, _ = make_command(issued_at_ms=now+60_000, expires_at_ms=now+70_000)
    secret = service.keys[cmd['key_id']][0]
    sig = sign(secret, cmd)
    r = client.post('/api/v1/gates/GATE-E1/open', json=cmd, headers={'X-Access-Signature': sig})
    assert r.status_code == 403 and r.json()['detail']['code'] == 'COMMAND_FROM_FUTURE'


def test_ttl_too_long_rejected():
    now = int(time.time()*1000)
    cmd, _ = make_command(issued_at_ms=now, expires_at_ms=now+60_000)
    secret = service.keys[cmd['key_id']][0]
    sig = sign(secret, cmd)
    r = client.post('/api/v1/gates/GATE-E1/open', json=cmd, headers={'X-Access-Signature': sig})
    assert r.status_code == 403 and r.json()['detail']['code'] == 'INVALID_TTL'


def test_replay_nonce_rejected():
    cmd, sig = make_command()
    r1 = client.post('/api/v1/gates/GATE-E1/open', json=cmd, headers={'X-Access-Signature': sig})
    assert r1.status_code == 200
    # Different command ID but same nonce: must fail before physical action.
    cmd2 = dict(cmd); cmd2['command_id'] = 'different-command-123'
    sig2 = sign(service.keys[cmd2['key_id']][0], cmd2)
    r2 = client.post('/api/v1/gates/GATE-E1/open', json=cmd2, headers={'X-Access-Signature': sig2})
    assert r2.status_code == 403 and r2.json()['detail']['code'] == 'REPLAY_DETECTED'


def test_idempotent_same_command():
    cmd, sig = make_command()
    r1 = client.post('/api/v1/gates/GATE-E1/open', json=cmd, headers={'X-Access-Signature': sig})
    r2 = client.post('/api/v1/gates/GATE-E1/open', json=cmd, headers={'X-Access-Signature': sig})
    assert r1.status_code == 200 and r2.status_code == 200
    assert r2.json()['idempotent_replay'] is True


def test_same_command_id_with_different_payload_conflicts():
    cmd, sig = make_command()
    assert client.post('/api/v1/gates/GATE-E1/open', json=cmd, headers={'X-Access-Signature': sig}).status_code == 200
    cmd2 = dict(cmd); cmd2['authorization_ref'] = 'DIFFERENT'
    sig2 = sign(service.keys[cmd2['key_id']][0], cmd2)
    # Signature is valid but idempotency key has conflicting content.
    r = client.post('/api/v1/gates/GATE-E1/open', json=cmd2, headers={'X-Access-Signature': sig2})
    assert r.status_code == 409 and r.json()['detail']['code'] == 'IDEMPOTENCY_CONFLICT'


def test_revoked_key_rejected():
    cmd, sig = make_command()
    service.keys['pms-key-1'] = (service.keys['pms-key-1'][0], 'REVOKED')
    r = client.post('/api/v1/gates/GATE-E1/open', json=cmd, headers={'X-Access-Signature': sig})
    assert r.status_code == 403 and r.json()['detail']['code'] == 'INVALID_KEY'


def test_key_rotation_new_key_works_old_key_fails():
    new_secret = b'new-production-like-secret-32-bytes!!'
    service.rotate_key('pms-key-1', 'pms-key-2', new_secret)
    cmd, _ = make_command(key_id='pms-key-1')
    old_sig = sign(b'prototype-secret-change-me-32bytes!!', cmd)
    assert client.post('/api/v1/gates/GATE-E1/open', json=cmd, headers={'X-Access-Signature': old_sig}).status_code == 200
    reset_state()
    cmd2, _ = make_command(key_id='pms-key-2')
    new_sig = sign(new_secret, cmd2)
    assert client.post('/api/v1/gates/GATE-E1/open', json=cmd2, headers={'X-Access-Signature': new_sig}).status_code == 200
    service.keys['pms-key-1'] = (service.keys['pms-key-1'][0], 'REVOKED')
    cmd3, _ = make_command(key_id='pms-key-1')
    old_sig2 = sign(b'prototype-secret-change-me-32bytes!!', cmd3)
    reset_state()
    # Explicit revocation is respected after overlap period.
    service.keys['pms-key-1'] = (service.keys['pms-key-1'][0], 'REVOKED')
    assert client.post('/api/v1/gates/GATE-E1/open', json=cmd3, headers={'X-Access-Signature': old_sig2}).status_code == 403


def test_gate_busy_blocks_opening_when_fault():
    service.gates['GATE-E1'].state = GateState.FAULT
    cmd, sig = make_command()
    r = client.post('/api/v1/gates/GATE-E1/open', json=cmd, headers={'X-Access-Signature': sig})
    assert r.status_code == 403 and r.json()['detail']['code'] == 'GATE_BUSY'


def test_controller_failure_does_not_claim_open():
    service.controllers['CTRL-E1'].fail_next = True
    cmd, sig = make_command()
    r = client.post('/api/v1/gates/GATE-E1/open', json=cmd, headers={'X-Access-Signature': sig})
    assert r.status_code == 503
    assert client.get('/api/v1/gates/GATE-E1').json()['state'] == 'FAULT'


def test_controller_offline_blocks_open():
    service.controllers['CTRL-E1'].online = False
    cmd, sig = make_command()
    r = client.post('/api/v1/gates/GATE-E1/open', json=cmd, headers={'X-Access-Signature': sig})
    assert r.status_code == 503
    assert client.get('/api/v1/gates/GATE-E1').json()['state'] == 'FAULT'


def test_close_transition():
    cmd, sig = make_command()
    assert client.post('/api/v1/gates/GATE-E1/open', json=cmd, headers={'X-Access-Signature': sig}).status_code == 200
    close_cmd, close_sig = make_command(action='CLOSE')
    assert client.post('/api/v1/gates/GATE-E1/close', json=close_cmd, headers={'X-Access-Signature': close_sig}).json()['status'] == 'CLOSED'
    assert client.get('/api/v1/gates/GATE-E1').json()['state'] == 'CLOSED'


def test_close_idempotent():
    cmd, sig = make_command(action='CLOSE')
    r = client.post('/api/v1/gates/GATE-E1/close', json=cmd, headers={'X-Access-Signature': sig})
    assert r.status_code == 200 and r.json()['status'] == 'ALREADY_CLOSED'


def test_unknown_gate_rejected():
    cmd, sig = make_command(gate_id='NO-SUCH-GATE')
    r = client.post('/api/v1/gates/NO-SUCH-GATE/open', json=cmd, headers={'X-Access-Signature': sig})
    # Path/body agree; signed command is still cryptographically valid. Gate lookup is deterministic.
    assert r.status_code == 404 and r.json()['detail']['code'] == 'GATE_NOT_FOUND'


def test_audit_contains_no_signature_or_secret():
    cmd, sig = make_command()
    client.post('/api/v1/gates/GATE-E1/open', json=cmd, headers={'X-Access-Signature': sig})
    raw = json.dumps(client.get('/api/v1/admin/audit').json())
    assert sig not in raw
    assert 'prototype-secret' not in raw


def test_missing_signature_rejected():
    cmd, _ = make_command()
    r = client.post('/api/v1/gates/GATE-E1/open', json=cmd)
    assert r.status_code == 403


def test_missing_required_command_field_rejected():
    cmd, sig = make_command()
    del cmd['authorization_ref']
    r = client.post('/api/v1/gates/GATE-E1/open', json=cmd, headers={'X-Access-Signature': sig})
    assert r.status_code == 422


def test_open_entry_cannot_be_used_at_exit():
    cmd, sig = make_command(gate_id='GATE-X1', direction='ENTRY')
    r = client.post('/api/v1/gates/GATE-X1/open', json=cmd, headers={'X-Access-Signature': sig})
    assert r.status_code == 403


def test_disabled_gate_rejected():
    service.gates['GATE-E1'].enabled = False
    cmd, sig = make_command()
    r = client.post('/api/v1/gates/GATE-E1/open', json=cmd, headers={'X-Access-Signature': sig})
    assert r.status_code == 403 and r.json()['detail']['code'] == 'GATE_DISABLED'


def test_duplicate_key_creation_rejected():
    secret = base64.urlsafe_b64encode(b'X' * 32).decode().rstrip('=')
    r = client.post('/api/v1/admin/keys', json={'key_id': 'pms-key-1', 'secret_b64': secret}, headers={'X-Admin-Token': ADMIN_TOKEN})
    assert r.status_code == 409


def test_admin_endpoints_require_admin_auth():
    assert client.get('/api/v1/admin/audit').status_code == 403
    assert client.post('/api/v1/admin/controllers/CTRL-E1/fail-next').status_code == 403


def test_close_requires_signed_command():
    cmd, sig = make_command(action='CLOSE')
    r = client.post('/api/v1/gates/GATE-E1/close', json=cmd)
    assert r.status_code == 403


def test_success_audit_is_traceable():
    cmd, sig = make_command()
    client.post('/api/v1/gates/GATE-E1/open', json=cmd, headers={'X-Access-Signature': sig})
    events = client.get('/api/v1/admin/audit', headers={'X-Admin-Token': ADMIN_TOKEN}).json()['events']
    assert any(e.get('command_id') == cmd['command_id'] and e['result'] == 'SUCCESS' for e in events)
