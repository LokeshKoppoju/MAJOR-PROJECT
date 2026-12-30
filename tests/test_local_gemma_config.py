"""Check local model transport without contacting a real model or parking service."""
import httpx
import pytest

from application import integration as services
from application.model_config import live_model_config
from scripts.config_check import validate, KEYS
from scripts.verify_gemma_bridge import checked_config


def config():
    return {**{name: name + 'X' * 45 for name in KEYS},
            'GEMMA_MODE': 'local', 'GEMMA_API_KEY': 'X' * 48}


@pytest.mark.parametrize('url', [
    'http://127.0.0.1:8080/v1',
    'http://[::1]:8080/v1/',
])
def test_local_mode_contract_uses_same_settings_in_launcher_adapter_and_probe(monkeypatch, url):
    env = {**config(), 'GEMMA_BASE_URL': url, 'GEMMA_MODEL': 'gemma-4-e4b-it'}
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(services, 'MODE', 'local')
    assert validate(env) == []
    assert checked_config() == (url.rstrip('/'), env['GEMMA_API_KEY'], env['GEMMA_MODEL'])
    adapter = services.supervisor().adapter
    assert (adapter.base_url, adapter.api_key, adapter.model) == checked_config()
    assert env['GEMMA_API_KEY'] not in repr(live_model_config(env, 'local'))


@pytest.mark.parametrize('url', [
    'http://localhost:8080/v1', 'http://0.0.0.0:8080/v1', 'http://127.0.0.1:8080/',
])
def test_local_mode_requires_literal_loopback_and_expected_api_path(url):
    with pytest.raises(ValueError, match='literal loopback'):
        live_model_config({**config(), 'GEMMA_BASE_URL': url}, 'local')


def test_local_model_probe_and_unavailable_planner_are_honest(monkeypatch):
    monkeypatch.setattr(services, 'MODE', 'local')
    monkeypatch.setenv('GEMMA_API_KEY', 'X' * 48)
    monkeypatch.setenv('GEMMA_BASE_URL', 'http://127.0.0.1:8080/v1')
    monkeypatch.setenv('GEMMA_MODEL', 'gemma-4-e4b-it')

    class Client:
        def __init__(self, **kwargs):
            assert kwargs['follow_redirects'] is False and kwargs['trust_env'] is False

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            pass

        def get(self, url, headers):
            assert url == 'http://127.0.0.1:8080/v1/models'
            assert headers['Authorization'] == 'Bearer ' + 'X' * 48
            return httpx.Response(200, json={'data': [{'id': 'gemma-4-e4b-it'}]})

        def stream(self, *args, **kwargs):
            raise httpx.ConnectError('Model is offline')

    monkeypatch.setattr(services.httpx, 'Client', Client)
    health = services.gemma_health()
    assert health['configured_model_advertised'] is True
    assert health['completion_verified'] is False and health['gpu_verified'] is False
    plan = services.plan('Find parking')
    assert plan['status'] == 'REJECTED_INVALID_MODEL_OUTPUT'
    assert not plan['proposed_tool_calls']


def test_local_http_wire_contract_checks_model_and_returns_read_only_proposal(monkeypatch):
    from datetime import datetime, timedelta, timezone
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import json
    from threading import Thread

    key, model = 'Y' * 48, 'gemma-4-e4b-it'
    observed = []
    start = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(days=2)
    end = start + timedelta(hours=2)

    class Handler(BaseHTTPRequestHandler):
        def answer(self, body, status=200):
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            observed.append((self.command, self.path, self.headers.get('Authorization')))
            self.answer({'data': [{'id': model}]})

        def do_POST(self):
            observed.append((self.command, self.path, self.headers.get('Authorization')))
            req = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            if req.get('model') != model:
                return self.answer({'error': 'unexpected model'}, 400)
            content = json.dumps({'intent': 'search_parking', 'confidence': 0.99,
                                  'rationale': 'test only', 'slots': {
                                      'origin': 'Hyderabad', 'vehicle_type': 'CAR',
                                      'start_time': start.isoformat(), 'end_time': end.isoformat()}})
            self.answer({'model': model, 'choices': [{'message': {'content': content}}]})

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            monkeypatch.setattr(services, 'MODE', 'local')
            monkeypatch.setenv('GEMMA_API_KEY', key)
            monkeypatch.setenv('GEMMA_MODEL', model)
            monkeypatch.setenv('GEMMA_BASE_URL', f'http://127.0.0.1:{server.server_port}/v1')
            assert services.gemma_health()['configured_model_advertised']
            result = services.plan('Find parking in Hyderabad for a car')
            assert result['status'] == 'READY_FOR_SAFETY_REVIEW'
            assert [tool['tool'] for tool in result['proposed_tool_calls']] == ['search_parking']
        finally:
            server.shutdown()
            thread.join(timeout=2)
    assert observed == [('GET', '/v1/models', 'Bearer ' + key),
                        ('POST', '/v1/chat/completions', 'Bearer ' + key)]
