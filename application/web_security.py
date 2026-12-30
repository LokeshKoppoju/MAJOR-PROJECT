"""Opt-in ParkFlow browser boundary for explicitly configured HTTPS staging."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import hmac
import base64
import hashlib
from html.parser import HTMLParser
from pathlib import Path
from functools import lru_cache
from ipaddress import ip_address
import os
import re
from urllib.parse import urlsplit

from fastapi import HTTPException, Request
from starlette.responses import Response

EDGE_HEADER = 'x-parkflow-tls-edge'
BRIDGE_HEADER = 'x-parkflow-portal-bridge'
SURFACE_HEADER = 'x-parkflow-portal-surface'
SURFACE_ROLES = {'customer':'customer', 'agency':'agency', 'admin':'operator'}
COMMON_PORTAL_API = {'/api/login', '/api/logout', '/api/me', '/api/csrf'}
GENERIC_PROXY_HEADERS = ('forwarded','x-forwarded-for','x-forwarded-host','x-forwarded-port',
                         'x-forwarded-proto','x-forwarded-scheme','x-forwarded-ssl','x-real-ip')
INTERNAL_PORTS = {'customer':8000,'agency':3001,'admin':3002}
PRIVATE_DOC_PATHS = {'/openapi.json','/docs','/redoc','/docs/oauth2-redirect'}
UNSAFE = {'POST','PUT','PATCH','DELETE'}
COOKIE_NAME = 'parking_session'


def _canonical_origin(origin:str)->str:
    try:
        parsed=urlsplit(origin)
        port=parsed.port
    except ValueError:
        raise RuntimeError('ParkFlow requires a canonical HTTPS origin for each browser surface') from None
    host=parsed.hostname
    parts=host.split('.') if host else []
    if (parsed.scheme!='https' or len(parts)<2 or
            any(not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?',part) for part in parts)
            or parts[-1].isdigit() or port in {0,443} or parsed.username is not None
            or parsed.password is not None or parsed.path or parsed.query or parsed.fragment
            or origin!=('https://'+host+(f':{port}' if port is not None else ''))):
        raise RuntimeError('ParkFlow requires a canonical HTTPS origin for each browser surface')
    return origin


def _key(environ: Mapping[str,str], name:str)->str:
    value=environ.get(name,'')
    if not re.fullmatch(r'[A-Za-z0-9_-]{32,256}',value) or len(set(value))<12:
        raise RuntimeError(f'{name} must contain a separate high-entropy URL-safe secret')
    return value


def _single(req:Request, header:str)->str|None:
    values=req.headers.getlist(header)
    if len(values)>1:
        raise HTTPException(400,'Duplicate request security header')
    return values[0] if values else None


def _loopback(req:Request)->bool:
    peer=req.scope.get('client')
    if not peer:
        return False
    try:
        return ip_address(peer[0]).is_loopback
    except ValueError:
        return False


def _matches(supplied:str|None, expected:str)->bool:
    return supplied is not None and hmac.compare_digest(supplied.encode('utf-8'),expected.encode('ascii'))


def portal_api_allowed(surface:str,path:str)->bool:
    return (path in COMMON_PORTAL_API or
            (surface=='agency' and path.startswith('/api/agency/')) or
            (surface=='admin' and path.startswith(('/api/admin/','/api/operator/'))))


@dataclass(frozen=True, repr=False)
class WebSecurity:
    mode:str
    origins:Mapping[str,str]
    edge_key:str=''
    bridge_key:str=''

    @classmethod
    def from_env(cls,environ:Mapping[str,str]|None=None):
        env=os.environ if environ is None else environ
        mode=env.get('PARKFLOW_WEB_MODE','local').strip().lower()
        if mode=='local':
            if env.get('APP_ENV','development').strip().lower() not in {'development','dev','local','test','testing'}:
                raise RuntimeError('Local browser mode is not valid outside the local simulator environment')
            return cls(mode,{})
        if mode not in {'staging','production'}:
            raise RuntimeError('PARKFLOW_WEB_MODE must be local, staging or production')
        origins={surface:_canonical_origin(env.get('PARKFLOW_'+surface.upper()+'_ORIGIN','')) for surface in SURFACE_ROLES}
        # Host-only cookies isolate browser surfaces. Two ports on the same
        # hostname are not sufficient because browser cookies ignore ports.
        if len({urlsplit(origin).hostname for origin in origins.values()})!=len(origins):
            raise RuntimeError('Staging requires different DNS hostnames for customer, agency and admin')
        edge=_key(env,'PARKFLOW_TLS_EDGE_KEY')
        bridge=_key(env,'PARKFLOW_PORTAL_BRIDGE_KEY')
        if hmac.compare_digest(edge,bridge):
            raise RuntimeError('Staging requires distinct TLS and portal bridge secrets')
        return cls(mode,origins,edge,bridge)

    @property
    def strict(self)->bool:
        return self.mode in {'staging','production'}

    def _browser(self,req:Request,surface:str,host:str,edge:str|None):
        expected=self.origins[surface]
        if host != urlsplit(expected).netloc:
            raise HTTPException(400,'Unrecognized ParkFlow host')
        if edge is not None:
            if not (_loopback(req) and _matches(edge,self.edge_key)):
                raise HTTPException(403,'Invalid ParkFlow TLS edge')
        elif req.scope.get('scheme')!='https':
            raise HTTPException(403,'HTTPS is required for ParkFlow staging')
        if req.url.path in PRIVATE_DOC_PATHS:
            raise HTTPException(404,'Documentation is not published in staging')
        if req.url.path.startswith('/api/'):
            if surface=='customer' and req.url.path.startswith(('/api/agency/','/api/admin/','/api/operator/')):
                raise HTTPException(404,'This API is available only through its assigned ParkFlow portal')
            if surface in {'agency','admin'} and not portal_api_allowed(surface,req.url.path):
                raise HTTPException(404,'This API is not available through this ParkFlow portal')
            fetch_site=_single(req,'sec-fetch-site')
            if fetch_site is not None and fetch_site not in {'same-origin','none'}:
                raise HTTPException(403,'Cross-origin request rejected')
            origin=_single(req,'origin')
            if origin is not None and origin!=expected:
                raise HTTPException(403,'ParkFlow origin mismatch')
            if req.method in UNSAFE and origin is None:
                raise HTTPException(403,'Canonical request Origin is required')
        req.state.parkflow_surface=surface
        req.state.parkflow_secure=True

    def validate(self,req:Request,surface:str,*,gateway:bool=False):
        # Local promises unchanged: loopback binding is a launcher invariant.
        # No forwarded header is interpreted by this code in either mode.
        if not self.strict:
            req.state.parkflow_surface='local'
            req.state.parkflow_secure=False
            return
        if any(header in req.headers for header in GENERIC_PROXY_HEADERS):
            raise HTTPException(400,'Generic proxy headers are not accepted')
        host=_single(req,'host')
        if not host:
            raise HTTPException(400,'ParkFlow Host is required')
        edge=_single(req,EDGE_HEADER)
        bridge=_single(req,BRIDGE_HEADER)
        claimed_surface=_single(req,SURFACE_HEADER)
        if gateway and (bridge is not None or claimed_surface is not None):
            if (edge is not None or not _loopback(req) or host!='127.0.0.1:8000'
                    or req.scope.get('scheme')!='http' or not _matches(bridge,self.bridge_key)
                    or claimed_surface not in {'agency','admin'}
                    or not portal_api_allowed(claimed_surface,req.url.path)):
                raise HTTPException(403,'Unrecognized ParkFlow portal bridge')
            req.state.parkflow_surface=claimed_surface
            req.state.parkflow_secure=True
            return
        if bridge is not None or claimed_surface is not None:
            raise HTTPException(403,'Unexpected ParkFlow portal bridge header')
        if req.url.path=='/health' or (gateway and req.url.path=='/commands/open'):
            private_port=INTERNAL_PORTS[surface]
            internal_hosts={f'127.0.0.1:{private_port}',f'localhost:{private_port}'}
            if not (_loopback(req) and host in internal_hosts and edge is None
                    and req.scope.get('scheme')=='http' and _single(req,'origin') is None
                    and _single(req,'sec-fetch-site') is None):
                raise HTTPException(403,'Private ParkFlow operation')
            req.state.parkflow_surface='internal'
            req.state.parkflow_secure=False
            return
        self._browser(req,surface,host,edge)

    def role_allowed(self,req:Request,role:str)->bool:
        if not self.strict:
            return True
        return role==SURFACE_ROLES.get(getattr(req.state,'parkflow_surface',None))

    def upstream_headers(self,surface:str)->dict[str,str]:
        if not self.strict:
            return {}
        if surface not in {'agency','admin'}:
            raise ValueError('Only agency/admin portals proxy to the customer gateway')
        return {BRIDGE_HEADER:self.bridge_key,SURFACE_HEADER:surface}


def secure_context(req:Request)->bool:
    return bool(getattr(req.state,'parkflow_secure',False))


def set_auth_cookie(response:Response,req:Request,session:str):
    response.set_cookie(COOKIE_NAME,session,httponly=True,samesite='strict',max_age=3600,
                        secure=secure_context(req),path='/')


def clear_auth_cookie(response:Response,req:Request):
    response.delete_cookie(COOKIE_NAME,httponly=True,samesite='strict',
                           secure=secure_context(req),path='/')


class _InlineHashes(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.scripts=set();self.styles=set();self.kind=None;self.parts=[]
    @staticmethod
    def digest(value):
        return "'sha256-"+base64.b64encode(hashlib.sha256(value.encode('utf-8')).digest()).decode()+"'"
    def handle_starttag(self,tag,attrs):
        attrs=dict(attrs)
        for name,value in attrs.items():
            if value is not None and name.startswith('on'):self.scripts.add(self.digest(value))
            if value is not None and name=='style':self.styles.add(self.digest(value))
        if tag in {'script','style'} and 'src' not in attrs:self.kind=tag;self.parts=[]
    def handle_data(self,data):
        if self.kind:self.parts.append(data)
    def handle_endtag(self,tag):
        if tag==self.kind:
            (self.scripts if tag=='script' else self.styles).add(self.digest(''.join(self.parts)))
            self.kind=None

@lru_cache(maxsize=3)
def content_security_policy(surface='customer'):
    parser=_InlineHashes()
    name={'customer':'index','agency':'agency','admin':'admin'}[surface]
    parser.feed((Path(__file__).resolve().parent/'static'/(name+'.html')).read_text(encoding='utf-8'))
    # Exact static inline blocks and handler hashes only. No blanket inline execution.
    return ("default-src 'self'; script-src 'self' 'unsafe-hashes' "+' '.join(sorted(parser.scripts))+
            "; style-src 'self' 'unsafe-hashes' "+' '.join(sorted(parser.styles))+
            "; connect-src 'self'; img-src 'self' blob: data:; media-src 'self' blob:; "
            "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")


def security_response_headers(response:Response,req:Request,surface=None):
    response.headers['X-Content-Type-Options']='nosniff'
    response.headers['X-Frame-Options']='DENY'
    response.headers['Cache-Control']='no-store'
    response.headers['Referrer-Policy']='no-referrer'
    if secure_context(req):
        response.headers['Strict-Transport-Security']='max-age=31536000; includeSubDomains'
    response.headers['Content-Security-Policy']=content_security_policy(surface or 'customer')
    if secure_context(req):
        response.headers['Strict-Transport-Security']='max-age=31536000'
        response.headers['Cross-Origin-Resource-Policy']='same-origin'
        surface=getattr(req.state,'parkflow_surface',None)
        camera='(self)' if surface=='agency' else '()'
        microphone='(self)' if surface=='customer' else '()'
        response.headers['Permissions-Policy']=f'camera={camera}, microphone={microphone}'
