import asyncio
import httpx

from application.main import app
from application.observability import current_request_id, new_request_id


def test_request_id_validation_rejects_untrusted_values():
    assert new_request_id('trace-12345678') == 'trace-12345678'
    generated = new_request_id('bad value with spaces')
    assert generated != 'bad value with spaces'
    assert 32 <= len(generated) <= 32


def test_gateway_propagates_valid_request_id_and_generates_missing_id():
    async def run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url='http://parkflow.test') as client:
            supplied = await client.get('/health?startup=true', headers={'X-Request-ID': 'trace-client-1234'})
            generated = await client.get('/health?startup=true')
        return supplied, generated

    supplied, generated = asyncio.run(run())
    assert supplied.status_code == 200
    assert supplied.headers['X-Request-ID'] == 'trace-client-1234'
    assert generated.status_code == 200
    assert len(generated.headers['X-Request-ID']) == 32
    assert current_request_id() is None
