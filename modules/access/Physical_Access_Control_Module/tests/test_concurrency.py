from concurrent.futures import ThreadPoolExecutor
from fastapi.testclient import TestClient
from app.main import app, service, make_command
client = TestClient(app)
from app.core import GateState, sign


def reset():
    service.gates['GATE-E1'].state = GateState.CLOSED
    service.used_nonces.clear(); service.idempotency.clear(); service.audit.clear()
    service.controllers['CTRL-E1'].online = True; service.controllers['CTRL-E1'].fail_next = False
    for k,(s,_) in list(service.keys.items()): service.keys[k]=(s,'ACTIVE')


def test_same_command_concurrency_is_idempotent_not_double_open():
    reset()
    cmd, sig = make_command()
    def call(_):
        return client.post('/api/v1/gates/GATE-E1/open', json=cmd, headers={'X-Access-Signature': sig})
    with ThreadPoolExecutor(max_workers=8) as ex:
        results = list(ex.map(call, range(8)))
    assert all(r.status_code == 200 for r in results)
    assert sum(1 for r in results if not r.json().get('idempotent_replay')) == 1
    assert sum(1 for r in results if r.json().get('idempotent_replay')) == 7
