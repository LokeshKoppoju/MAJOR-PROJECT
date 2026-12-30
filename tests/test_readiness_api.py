import httpx

from application import readiness_api as module
from test_support_api import clients


def test_ready_is_operator_only_and_returns_degraded_status(clients, monkeypatch):
    calls = []
    async def probe(_m):
        calls.append(1)
        return {'network':'ready','physical_access':'unavailable','pms:PARK-001':'ready'}
    monkeypatch.setattr(module,'collect_readiness',probe)
    path = '/api/admin/readiness'
    assert clients['anon'].get(path).status_code == 401
    assert clients['alice'].get(path).status_code == 403
    assert clients['agency'].get(path).status_code == 403
    assert not calls
    result = clients['admin'].get(path)
    assert result.status_code == 503
    assert result.json()['ready'] is False
    assert result.json()['gemma_required_for_core_parking'] is False
    assert result.headers['cache-control'] == 'no-store'
    assert calls == [1]

    async def success(_m):
        return {'network':'ready','physical_access':'ready','pms:PARK-001':'ready'}
    monkeypatch.setattr(module,'collect_readiness',success)
    result = clients['admin'].get(path)
    assert result.status_code == 200 and result.json()['ready'] is True


def test_probe_matches_service_contract_and_does_not_follow_redirects():
    import asyncio
    calls = []
    def response(request):
        calls.append(request.url.path)
        if request.url.host == 'localhost':
            return httpx.Response(301, headers={'Location':'http://127.0.0.1/other'})
        return httpx.Response(200,json={'status':'ok','service':'parking-network','private':'ignored'})
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(response),follow_redirects=False) as client:
            assert await module._probe(client,'http://127.0.0.1','service','parking-network')
            assert not await module._probe(client,'http://127.0.0.1','service','wrong')
            assert not await module._probe(client,'http://localhost','service','parking-network')
    asyncio.run(run())
    assert calls == ['/health']*3
