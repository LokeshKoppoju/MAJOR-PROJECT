from app.core import AccessService, Direction, Gate, AccessError
import pytest


def test_registry_audit_and_revocation_survive_restart(tmp_path):
    path=str(tmp_path/'pac.sqlite'); secret=b'x'*32
    first=AccessService(path)
    first.add_gate(Gate('G-new','PARK-2',Direction.EXIT,controller_id='C-new'))
    first.add_key('K-new',secret);first.revoke_key('K-new')
    first.security_store.close()
    second=AccessService(path)
    assert second.gates['G-new'].parking_id=='PARK-2'
    assert second.gates['G-new'].direction==Direction.EXIT
    assert any(e['event']=='KEY_REVOKED' for e in second.recent_audit())
    with pytest.raises(ValueError):second.add_key('K-new',b'y'*32)
    second.add_key('K-new',secret)
    assert second.keys['K-new'][1]=='REVOKED'
    with pytest.raises(AccessError) as exc:
        second.verify_command(dict.fromkeys(['command_id','nonce','parking_id','gate_id','direction','action','issued_at_ms','expires_at_ms'])|{'key_id':'K-new'},'')
    assert exc.value.code=='INVALID_KEY'
    second.security_store.close()
