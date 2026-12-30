"""Private end-to-end HTTPS smoke test for the reference TLS edge (no shared ports)."""
from contextlib import ExitStack,closing,contextmanager
import importlib.util
from pathlib import Path
import secrets
import shutil
import socket
import ssl
import subprocess
import threading
import time

import httpx
import pytest
import uvicorn

from application import main
from application.web_security import EDGE_HEADER, WebSecurity
from deployment.https_edge import create_app

NAMES={surface:f'{surface}.parking.test' for surface in ('customer','agency','admin')}
EDGE_KEY='fixture-edge-2C_gxEvbfmhL6A_7qZDa48aJ'
BRIDGE_KEY='fixture-bridge-0N_azLS69cwbpV_8rHAqv6RWX'
PASSWORD='Local-TLS-staging-fixture-password-123'


def bound_loopback_socket():
    sock=socket.socket(socket.AF_INET,socket.SOCK_STREAM)
    sock.bind(('127.0.0.1',0))
    return sock


@contextmanager
def serving(app,sock,**kwargs):
    server=uvicorn.Server(uvicorn.Config(app,proxy_headers=False,access_log=False,
                                        log_level='error',**kwargs))
    worker=threading.Thread(target=server.run,kwargs={'sockets':[sock]},daemon=True)
    worker.start()
    deadline=time.monotonic()+6
    try:
        while not server.started and worker.is_alive() and time.monotonic()<deadline:
            time.sleep(.02)
        assert server.started,'Temporary loopback HTTPS test service did not start'
        yield sock.getsockname()[1]
    finally:
        server.should_exit=True
        worker.join(6)


def portal_app(mode, config, monkeypatch):
    monkeypatch.setenv('PARKFLOW_PORTAL',mode)
    source=Path(main.__file__).with_name('portal_server.py')
    spec=importlib.util.spec_from_file_location('application._edge_'+mode+'_test',source)
    portal=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(portal)
    portal.WEB_SECURITY=config
    return portal.app


def test_reference_edge_real_pinned_tls_and_privately_routed_surfaces(tmp_path,monkeypatch):
    openssl=shutil.which('openssl')
    if not openssl:
        pytest.skip('OpenSSL CLI is necessary for the temporary local test certificate')
    cert,key=tmp_path/'fixture-cert.pem',tmp_path/'fixture-key.pem'
    subprocess.run([openssl,'req','-x509','-newkey','rsa:2048','-nodes','-sha256','-days','1',
                    '-subj','/CN=customer.parking.test',
                    '-addext','subjectAltName='+','.join(f'DNS:{name}' for name in NAMES.values()),
                    '-keyout',str(key),'-out',str(cert)],check=True,capture_output=True,timeout=12)
    tls=ssl.create_default_context(cafile=str(cert))
    lookup=socket.getaddrinfo

    def private_lookup(host,*args,**kwargs):
        name=host.decode('ascii') if isinstance(host,bytes) else host
        return lookup('127.0.0.1' if name in NAMES.values() else host,*args,**kwargs)

    monkeypatch.setattr(socket,'getaddrinfo',private_lookup)
    monkeypatch.setattr(main,'DB',tmp_path/'test.sqlite')
    # The isolated test database also scopes the shared request counter.
    monkeypatch.setattr(main,'APP_SECRET','test-only-staging-app-secret-abcdefghijkl')
    salt=secrets.token_hex(16)
    with closing(main.dbconn()) as db:
        db.execute("INSERT INTO users VALUES (?,?,?,?,?)",
                   ('test-user','customer@parking.test',salt,main.pwd(PASSWORD,salt),'customer'))

    with ExitStack() as stack:
        edge_socket=stack.enter_context(bound_loopback_socket())
        port=edge_socket.getsockname()[1]
        origins={surface:f'https://{name}:{port}' for surface,name in NAMES.items()}
        edge_env={'PARKFLOW_WEB_MODE':'staging','PARKFLOW_TLS_EDGE_KEY':EDGE_KEY,
                  **{f'PARKFLOW_{key.upper()}_ORIGIN':value for key,value in origins.items()}}
        # The HTTPS process is configured without the private portal bridge key.
        staging=WebSecurity.from_env({**edge_env,'PARKFLOW_PORTAL_BRIDGE_KEY':BRIDGE_KEY})
        monkeypatch.setattr(main,'WEB_SECURITY',staging)
        upstreams={}
        for surface in NAMES:
            app=main.app if surface=='customer' else portal_app(surface,staging,monkeypatch)
            sock=stack.enter_context(bound_loopback_socket())
            upstreams[surface]=stack.enter_context(serving(app,sock))
        stack.enter_context(serving(create_app(edge_env,upstream_ports=upstreams),
                                    edge_socket,ssl_certfile=str(cert),ssl_keyfile=str(key)))

        client=stack.enter_context(httpx.Client(verify=tls,trust_env=False,timeout=6))
        for surface,expected in [('customer','ParkFlow'),('agency','Agency sign in'),
                                 ('admin','Platform administrator')]:
            result=client.get(origins[surface]+'/')
            assert result.status_code==200 and expected.lower() in result.text.lower(),(surface,result.status_code)
            assert result.headers['strict-transport-security']=='max-age=31536000'
            css=client.get(origins[surface]+'/static/parkflow-theme.css')
            assert css.status_code==200 and css.headers['content-type'].startswith('text/css') and css.content
            image=client.get(origins[surface]+'/static/parkflow-garage.webp')
            assert image.status_code==200 and image.headers['content-type']=='image/webp' and image.content.startswith(b'RIFF')
        origin=origins['customer']
        for asset in ('/parkflow-support.js','/parkflow-account.js'):
            script=client.get(origin+asset)
            assert script.status_code==200 and 'javascript' in script.headers['content-type'] and script.content
            assert client.get(origins['agency']+asset).status_code==404
        login={'email':'customer@parking.test','password':PASSWORD}
        assert client.get(origin+'/',headers={'Host':'other.parking.test'}).status_code==421
        assert client.get(origin+'/health').status_code==404
        assert client.post(origin+'/commands/open',json={}).status_code==404
        assert client.post(origin+'/api/login',headers={'Origin':origins['agency']},json=login).status_code==403
        actual=client.post(origin+'/api/login',headers={'Origin':origin,EDGE_HEADER:'do-not-forward',
                           'X-Forwarded-Proto':'http'},json=login)
        assert actual.status_code==200,actual.text
        assert 'Secure' in actual.headers['set-cookie']
        assert client.get(origin+'/api/me').json()['role']=='customer'
        ignored=client.get(origins['admin']+'/')
        assert ignored.status_code==200 and 'parking_session' not in ignored.request.headers.get('cookie','')
