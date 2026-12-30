"""Exercise the actual FastAPI staging browser/gateway boundaries without ports."""
from contextlib import closing
import importlib.util
from pathlib import Path
import secrets

from fastapi.testclient import TestClient
import httpx
import pytest

from application import main
from application.web_security import BRIDGE_HEADER, EDGE_HEADER, SURFACE_HEADER, WebSecurity

ORIGINS={role:f'https://{role}.parking.test' for role in ('customer','agency','admin')}
EDGE='fixture-edge-2C_gxEvbfmhL6A_7qZDa48aJ'
BRIDGE='fixture-bridge-0N_azLS69cwbpV_8rHAqv6RWX'
PASSWORD='Local-staging-fixture-pass-ABC3'


@pytest.fixture
def config():
    return {'APP_ENV':'development','PARKFLOW_WEB_MODE':'staging',
            'PARKFLOW_TLS_EDGE_KEY':EDGE,'PARKFLOW_PORTAL_BRIDGE_KEY':BRIDGE,
            **{f'PARKFLOW_{k.upper()}_ORIGIN':v for k,v in ORIGINS.items()}}


@pytest.fixture
def stage(config,tmp_path,monkeypatch):
    settings=WebSecurity.from_env(config)
    monkeypatch.setattr(main,'WEB_SECURITY',settings)
    monkeypatch.setattr(main,'DB',tmp_path/'test.sqlite')
    # The isolated test database also scopes the shared request counter.
    monkeypatch.setattr(main,'APP_SECRET','test-only-staging-app-secret-abcdefghijkl')
    with closing(main.dbconn()) as db:
        for name,role in [('customer','customer'),('agency','agency'),('admin','operator')]:
            salt=secrets.token_hex(16)
            db.execute('INSERT INTO users VALUES (?,?,?,?,?)',(name,name+'@parking.test',salt,
                       main.pwd(PASSWORD,salt),role))
    return settings


def credentials(role):
    return {'email':role+'@parking.test','password':PASSWORD}


def test_even_opt_in_staging_requires_valid_independent_policy(config):
    default=WebSecurity.from_env({})
    assert not default.strict
    with pytest.raises(RuntimeError):
        WebSecurity.from_env({'APP_ENV':'production'})
    with pytest.raises(RuntimeError):
        WebSecurity.from_env({'PARKFLOW_WEB_MODE':'staging'})
    with pytest.raises(RuntimeError):
        WebSecurity.from_env({**config,'PARKFLOW_ADMIN_ORIGIN':'https://agency.parking.test:8443'})
    with pytest.raises(RuntimeError):
        WebSecurity.from_env({**config,'PARKFLOW_ADMIN_ORIGIN':'https://admin.parking.test/'})
    with pytest.raises(RuntimeError):
        WebSecurity.from_env({**config,'PARKFLOW_PORTAL_BRIDGE_KEY':EDGE})


def test_customer_https_origin_required_and_cookie_is_host_only(stage):
    origin=ORIGINS['customer']
    with TestClient(main.app,base_url=origin,client=('192.0.2.10',40000)) as customer:
        missing=customer.post('/api/login',json=credentials('customer'))
        assert missing.status_code==403
        mismatch=customer.post('/api/login',headers={'Origin':origin.replace('https:','http:')},json=credentials('customer'))
        assert mismatch.status_code==403
        assert customer.get('/',headers={'Host':'other.parking.test'}).status_code==400
        assert customer.get('/api/admin/overview').status_code==404
        assert customer.get('/docs').status_code==404
        assert customer.get('/health').status_code==403
        unwanted=customer.post('/api/login',headers={'Origin':origin},json=credentials('admin'))
        assert unwanted.status_code==401
        success=customer.post('/api/login',headers={'Origin':origin},json=credentials('customer'))
        assert success.status_code==200,success.text
        cookie=success.headers['set-cookie'].lower()
        assert 'httponly' in cookie and '; secure' in cookie and 'samesite=strict' in cookie and 'domain=' not in cookie
        assert success.headers['strict-transport-security']=='max-age=31536000'
        assert customer.get('/api/me').json()['role']=='customer'
        assert customer.get('/api/csrf',headers={'Origin':ORIGINS['agency']}).status_code==403
        csrf=success.json()['csrf_token']
        rejected=customer.post('/api/logout',headers={'Origin':ORIGINS['agency'],'X-CSRF-Token':csrf})
        assert rejected.status_code==403
        end=customer.post('/api/logout',headers={'Origin':origin,'X-CSRF-Token':csrf})
        assert end.status_code==200 and '; secure' in end.headers['set-cookie'].lower()


def test_edge_and_internal_gateway_have_distinct_trust(stage):
    url=ORIGINS['customer'].replace('https:','http:')
    with TestClient(main.app,base_url=url,client=('192.0.2.22',40000)) as untrusted:
        assert untrusted.get('/',headers={EDGE_HEADER:EDGE}).status_code==403
        assert untrusted.get('/',headers={'X-Forwarded-Proto':'https'}).status_code==400
    with TestClient(main.app,base_url=url,client=('127.0.0.1',40000)) as edge:
        assert edge.get('/').status_code==403
        valid=edge.get('/',headers={EDGE_HEADER:EDGE})
        assert valid.status_code==200 and 'strict-transport-security' in valid.headers
        assert edge.get('/',headers={EDGE_HEADER:'wrong'}).status_code==403
        assert edge.get('/',headers=[(EDGE_HEADER,EDGE),(EDGE_HEADER,EDGE)]).status_code==400
        assert edge.post('/commands/open',headers={EDGE_HEADER:EDGE},json={}).status_code==403
    with TestClient(main.app,base_url='http://127.0.0.1:8000',client=('127.0.0.1',40000)) as internal:
        denied=internal.post('/commands/open',json={})
        assert denied.status_code==401 # request reached the independently authenticated callback
        assert internal.get('/api/me').status_code==400
        assert internal.get('/api/me',headers={BRIDGE_HEADER:EDGE,SURFACE_HEADER:'admin'}).status_code==403


def test_real_portal_proxy_preserves_secure_auth_and_role_boundaries(stage,monkeypatch):
    # A fresh portal module avoids affecting local portal tests in this process.
    monkeypatch.setenv('PARKFLOW_PORTAL','agency')
    source=Path(main.__file__).with_name('portal_server.py')
    spec=importlib.util.spec_from_file_location('application._agency_security_test_instance',source)
    portal=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(portal)
    portal.WEB_SECURITY=stage
    real_async=httpx.AsyncClient
    def local_async(*args,**kwargs):
        transport=httpx.ASGITransport(app=main.app,client=('127.0.0.1',42000))
        return real_async(*args,transport=transport,**kwargs)
    monkeypatch.setattr(portal.httpx,'AsyncClient',local_async)
    origin=ORIGINS['agency']
    with TestClient(portal.app,base_url=origin,client=('192.0.2.25',40000)) as agency:
        wrong=agency.post('/api/login',headers={'Origin':ORIGINS['customer']},json=credentials('agency'))
        assert wrong.status_code==403
        assert agency.get('/api/admin/customers').status_code==404
        assert agency.get('/openapi.json').status_code==404
        assert agency.get('/health').status_code==403
        assert agency.post('/api/login',headers={'Origin':origin},json=credentials('admin')).status_code==401
        response=agency.post('/api/login',headers={'Origin':origin},json=credentials('agency'))
        assert response.status_code==200,response.text
        assert 'Secure' in response.headers['set-cookie']
        assert response.headers['permissions-policy']=='camera=(self), microphone=()'
        assert agency.get('/api/me').json()['role']=='agency'
        assert agency.get('/api/csrf').status_code==200
        token=agency.cookies.get('parking_session')
        csrf=response.json()['csrf_token']
        with TestClient(main.app,base_url=ORIGINS['customer'],client=('192.0.2.25',40000)) as other:
            copied={'Cookie':'parking_session='+token}
            assert other.get('/api/me',headers=copied).status_code==403
            assert other.post('/api/logout',headers={**copied,'Origin':ORIGINS['customer'],
                                                    'X-CSRF-Token':csrf}).status_code==403
        assert agency.get('/api/me').status_code==200


def test_local_loopback_cookie_and_flow_remain_compatible(config,stage,monkeypatch):
    monkeypatch.setattr(main,'WEB_SECURITY',WebSecurity.from_env({}))
    with TestClient(main.app,base_url='http://127.0.0.1') as local:
        response=local.post('/api/login',json=credentials('admin'))
        assert response.status_code==200,response.text
        assert 'Secure' not in response.headers['set-cookie']
        assert 'strict-transport-security' not in response.headers
        assert local.get('/api/me').status_code==200
