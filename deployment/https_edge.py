"""Private reference TLS edge for ParkFlow's three staging DNS hostnames."""
from __future__ import annotations

from collections.abc import Mapping
import os
from pathlib import Path
import re
from urllib.parse import urlsplit

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import Response

from application.web_security import EDGE_HEADER, INTERNAL_PORTS, SURFACE_ROLES, UNSAFE
from application.web_security import _canonical_origin, _key, _single, portal_api_allowed

REQUEST_HEADERS = {'cookie','content-type','origin','sec-fetch-site','x-csrf-token',
                   'x-agency-request-token','accept'}
RESPONSE_HEADERS = {'content-type','cache-control','content-disposition','content-security-policy',
                    'x-content-type-options','x-frame-options','referrer-policy','retry-after',
                    'strict-transport-security','permissions-policy','cross-origin-resource-policy'}
CAP = 100_000


def edge_config(environ: Mapping[str,str]):
    if environ.get('PARKFLOW_WEB_MODE')!='staging':
        raise RuntimeError('The private HTTPS edge requires PARKFLOW_WEB_MODE=staging')
    origins={surface:_canonical_origin(environ.get('PARKFLOW_'+surface.upper()+'_ORIGIN',''))
             for surface in SURFACE_ROLES}
    split={surface:urlsplit(origin) for surface,origin in origins.items()}
    if len({url.hostname for url in split.values()})!=len(split):
        raise RuntimeError('Each staging app requires its own DNS hostname')
    ports={url.port or 443 for url in split.values()}
    if len(ports)!=1:
        raise RuntimeError('The three staging hostnames must share the reference edge HTTPS port')
    return origins,{parsed.netloc:surface for surface,parsed in split.items()},ports.pop(),_key(environ,'PARKFLOW_TLS_EDGE_KEY')


def permitted(surface:str,path:str)->bool:
    if path in {'/','/static/parkflow-theme.css','/static/parkflow-garage.webp'}:
        return True
    if path in {'/parkflow-support.js','/parkflow-account.js'}:
        return surface=='customer'
    if path=='/static/portals.css':
        return surface in {'agency','admin'}
    if path=='/static/qr-decoder.js':
        return surface=='agency'
    if not re.fullmatch(r'/api/[A-Za-z0-9_/-]+',path) or '//' in path:
        return False
    if surface=='customer':
        return not path.startswith(('/api/agency/','/api/admin/','/api/operator/'))
    return portal_api_allowed(surface,path)


def create_app(environ:Mapping[str,str]|None=None,*,upstream_ports:Mapping[str,int]|None=None):
    origins,hosts,_,edge_key=edge_config(os.environ if environ is None else environ)
    upstreams=dict(INTERNAL_PORTS if upstream_ports is None else upstream_ports)
    if set(upstreams)!=set(SURFACE_ROLES) or any(not isinstance(port,int) or not 1024<=port<=65535
                                                for port in upstreams.values()):
        raise RuntimeError('Invalid private ParkFlow upstream ports')
    app=FastAPI(docs_url=None,redoc_url=None,openapi_url=None,redirect_slashes=False)

    @app.api_route('/{tail:path}',methods=['GET','HEAD','POST','PATCH','PUT','DELETE'])
    async def forward(tail:str,request:Request):
        if request.scope.get('scheme')!='https':
            raise HTTPException(403,'TLS transport is required at the staging edge')
        host=_single(request,'host')
        surface=hosts.get(host)
        if surface is None:
            raise HTTPException(421,'Unrecognized ParkFlow staging host')
        path='/'+tail
        if not permitted(surface,path):
            raise HTTPException(404,'Not found on this ParkFlow staging surface')
        origin=_single(request,'origin')
        if request.url.path.startswith('/api/'):
            if (origin is not None or request.method in UNSAFE) and origins[surface]!=origin:
                raise HTTPException(403,'ParkFlow staging origin mismatch')
            if _single(request,'sec-fetch-site') not in {None,'same-origin','none'}:
                raise HTTPException(403,'Cross-origin request rejected')
        body=bytearray()
        async for chunk in request.stream():
            if len(body)+len(chunk)>CAP:
                raise HTTPException(413,'Request too large')
            body.extend(chunk)
        # Never copy arbitrary forwarding, edge, portal, or device credentials.
        headers={key:value for key in REQUEST_HEADERS if (value:=_single(request,key)) is not None}
        headers.update({'host':host,EDGE_HEADER:edge_key})
        try:
            async with httpx.AsyncClient(timeout=30,trust_env=False,follow_redirects=False) as client:
                result=await client.request(request.method,f'http://127.0.0.1:{upstreams[surface]}{path}',
                                            params=request.query_params,headers=headers,content=bytes(body))
        except httpx.HTTPError as exc:
            raise HTTPException(503,'ParkFlow app unavailable') from exc
        if 300<=result.status_code<400 and 'location' in result.headers:
            raise HTTPException(404,'Use the canonical ParkFlow URL')
        response=Response(result.content,status_code=result.status_code,
                          headers={key:value for key,value in result.headers.items() if key in RESPONSE_HEADERS})
        for cookie in result.headers.get_list('set-cookie'):
            response.headers.append('set-cookie',cookie)
        response.headers['Cache-Control']='no-store'
        response.headers['Strict-Transport-Security']='max-age=31536000'
        return response

    return app


def main():
    _,_,port,_=edge_config(os.environ)
    cert_value=os.getenv('PARKFLOW_EDGE_TLS_CERT','')
    key_value=os.getenv('PARKFLOW_EDGE_TLS_PRIVATE_KEY','')
    cert=Path(cert_value)
    key=Path(key_value)
    if not (cert_value and key_value and cert.is_absolute() and key.is_absolute()
            and cert.is_file() and key.is_file() and cert!=key):
        raise RuntimeError('Set distinct absolute paths to the external TLS certificate and private key')
    import uvicorn
    uvicorn.run(create_app(),host='127.0.0.1',port=port,
                ssl_certfile=str(cert),ssl_keyfile=str(key),proxy_headers=False,
                server_header=False,access_log=False)


if __name__=='__main__':
    main()
