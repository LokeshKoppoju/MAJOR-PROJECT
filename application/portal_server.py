"""Independent loopback-only agency/admin frontends with same-origin API reverse proxy.
The gateway validates sessions/CSRF, roles and agency/facility scopes.
"""
import os
from pathlib import Path
import httpx
from fastapi import FastAPI,Request,HTTPException
from fastapi.responses import FileResponse,Response,JSONResponse
from .web_security import WebSecurity,security_response_headers,portal_api_allowed,COOKIE_NAME

MODE=os.getenv('PARKFLOW_PORTAL','')
if MODE not in {'agency','admin'}:raise RuntimeError('PARKFLOW_PORTAL must be agency or admin')
app=FastAPI(title='ParkFlow '+MODE.title()+' Portal')
WEB_SECURITY=WebSecurity.from_env()
ROOT=Path(__file__).resolve().parent
BACKEND='http://127.0.0.1:8000'

@app.middleware('http')
async def portal_browser_boundary(req:Request,call_next):
    try:
        WEB_SECURITY.validate(req,MODE)
    except HTTPException as exc:
        res=JSONResponse({'detail':exc.detail},status_code=exc.status_code)
    else:
        res=await call_next(req)
    security_response_headers(res,req,MODE)
    return res

@app.get('/')
def index():return FileResponse(ROOT/'static'/(MODE+'.html'))
@app.get('/health')
def health():return {'portal':MODE,'status':'ok','backend':BACKEND}
@app.api_route('/api/{path:path}',methods=['GET','POST','PATCH','PUT','DELETE'])
async def proxy(path:str,request:Request):
    # fixed local backend URL; no arbitrary redirect, origin, host or auth destinations.
    if not path or len(path)>500 or '..' in path or not portal_api_allowed(MODE,'/api/'+path):raise HTTPException(404)
    headers={k:v for k,v in request.headers.items() if k.lower() in {'cookie','x-csrf-token','content-type','x-agency-request-token'}}
    # Browser must initiate portal same-origin calls. CSRF token is validated again at gateway.
    origin=request.headers.get('origin')
    if origin:
        from urllib.parse import urlsplit
        if urlsplit(origin).netloc!=request.url.netloc:raise HTTPException(403,'Portal origin mismatch')
    if request.headers.get('sec-fetch-site','same-origin') not in {'same-origin','none'}:
        raise HTTPException(403,'Cross-site portal request denied')
    if not WEB_SECURITY.strict:
        # Cookies ignore ports. Local portals use distinct names and forward only
        # their own token under the gateway's existing canonical cookie name.
        headers.pop('cookie',None)
        token=request.cookies.get('parkflow_'+MODE+'_session')
        if token and __import__('re').fullmatch(r'[A-Za-z0-9_-]{20,128}',token):
            headers['cookie']=COOKIE_NAME+'='+token
    headers.update(WEB_SECURITY.upstream_headers(MODE))
    data=await request.body()
    if len(data)>100000:raise HTTPException(413)
    try:
        async with httpx.AsyncClient(timeout=15,follow_redirects=False,trust_env=False) as client:
            response=await client.request(request.method,BACKEND+'/api/'+path,
                params=request.query_params,content=data,headers=headers)
    except httpx.RequestError:raise HTTPException(503,'Gateway unavailable')
    if not WEB_SECURITY.strict and path=='login' and response.status_code==200:
        if response.json().get('role')!=({'agency':'agency','admin':'operator'}[MODE]):
            raise HTTPException(401,'Invalid credentials for this portal')
    kept={'content-type':response.headers.get('content-type','application/json'),
          'cache-control':'no-store','X-Content-Type-Options':'nosniff',
          'X-Frame-Options':'DENY'}
    outgoing=Response(content=response.content,status_code=response.status_code,headers=kept)
    for cookie in response.headers.get_list('set-cookie'):
        if not WEB_SECURITY.strict and cookie.startswith(COOKIE_NAME+'='):
            cookie='parkflow_'+MODE+'_session='+cookie[len(COOKIE_NAME)+1:]
        outgoing.headers.append('set-cookie',cookie)
    return outgoing
@app.get('/static/workspace-light.css')
def light_workspace():
    return FileResponse(ROOT/'static'/'workspace-light.css', media_type='text/css')


@app.get('/static/portals.css')
def stylesheet():return FileResponse(ROOT/'static'/'portals.css',media_type='text/css')

@app.get('/static/qr-decoder.js')
def qr_decoder():
    if MODE != 'agency':
        raise HTTPException(404)
    return FileResponse(ROOT/'static'/'vendor'/'jsqr-1.4.0.js',media_type='text/javascript',
                        headers={'X-Content-Type-Options':'nosniff'})

@app.get('/static/parkflow-theme.css')
def theme():
    return FileResponse(ROOT/'static'/'parkflow-theme.css',media_type='text/css')


@app.get('/static/parkflow-garage.webp')
def garage_image():
    return FileResponse(ROOT/'static'/'parkflow-garage.webp',media_type='image/webp')

@app.get('/static/space-specifications.js')
def specifications_script():
    if MODE!='agency':raise HTTPException(404)
    return FileResponse(ROOT/'static'/'space-specifications.js',media_type='text/javascript')


@app.get('/static/product-theme.css', include_in_schema=False)
def product_theme():
    return FileResponse(ROOT / 'static' / 'product-theme.css', media_type='text/css')
