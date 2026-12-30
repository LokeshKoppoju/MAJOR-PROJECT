"""Optional operator-configured Nominatim-compatible geocoder.

No public provider is selected automatically. Requests are explicit (no
keystroke autocomplete), cached, and globally throttled by the gateway DB.
"""
import hashlib,json,math,os,time
from contextlib import closing
from urllib.parse import urlsplit
import httpx
from fastapi import APIRouter,HTTPException,Query,Request
router=APIRouter()

def core():
    from . import main
    return main

def provider():
    url=os.getenv('PARKFLOW_GEOCODER_URL','').rstrip('/')
    if not url:raise HTTPException(503,'Address lookup is not configured. Choose a registered facility or use your location.')
    parsed=urlsplit(url)
    if parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.scheme not in {'https','http'} or not parsed.hostname:
        raise HTTPException(503,'Address provider configuration is invalid')
    if parsed.scheme=='http' and parsed.hostname not in {'127.0.0.1','localhost','::1'}:
        raise HTTPException(503,'Address provider requires HTTPS or a local self-hosted service')
    if parsed.hostname=='nominatim.openstreetmap.org' and os.getenv('PARKFLOW_PUBLIC_GEOCODER_POLICY_ACCEPTED')!='true':
        raise HTTPException(503,'The operator must review and accept the public provider usage policy before enabling this endpoint')
    return url

def request_provider(path,params):
    url=provider();key=hashlib.sha256((url+path+json.dumps(params,sort_keys=True)).encode()).hexdigest();now=time.time()
    with closing(core().dbconn()) as db, db:
        db.execute('CREATE TABLE IF NOT EXISTS geocode_cache (cache_key TEXT PRIMARY KEY, response TEXT NOT NULL, expires REAL NOT NULL)')
        db.execute('CREATE TABLE IF NOT EXISTS geocode_rate (id INTEGER PRIMARY KEY, last_request REAL NOT NULL)')
        db.execute('BEGIN IMMEDIATE')
        db.execute('DELETE FROM geocode_cache WHERE expires<?',(now,))
        saved=db.execute('SELECT response FROM geocode_cache WHERE cache_key=?',(key,)).fetchone()
        if saved:return json.loads(saved['response'])
        last=db.execute('SELECT last_request FROM geocode_rate WHERE id=1').fetchone()
        if last and now-last['last_request']<1.1:raise HTTPException(429,'Please wait a moment before searching again')
        db.execute('INSERT OR REPLACE INTO geocode_rate VALUES (1,?)',(now,))
    try:
        with httpx.Client(timeout=8,follow_redirects=False,trust_env=False) as client:
            with client.stream('GET',url+'/'+path,params={**params,'format':'jsonv2'},headers={'User-Agent':os.getenv('PARKFLOW_GEOCODER_USER_AGENT','ParkFlow-Local-Prototype/1.0'),'Accept':'application/json'}) as response:
                response.raise_for_status();raw=bytearray()
                for part in response.iter_bytes():
                    raw.extend(part)
                    if len(raw)>200000:raise ValueError('Oversized response')
                data=json.loads(raw)
        rows=data if isinstance(data,list) else [data]
        results=[]
        for row in rows[:6]:
            lat,lon=float(row['lat']),float(row['lon'])
            if not (math.isfinite(lat) and math.isfinite(lon) and -90<=lat<=90 and -180<=lon<=180):continue
            name=row.get('display_name')
            if isinstance(name,str) and name:results.append({'name':name[:700],'latitude':lat,'longitude':lon})
    except (httpx.HTTPError,ValueError,TypeError,KeyError):
        raise HTTPException(503,'Address lookup is unavailable. Try a registered facility or your location.') from None
    with closing(core().dbconn()) as db, db:
        db.execute('INSERT OR REPLACE INTO geocode_cache VALUES (?,?,?)',(key,json.dumps(results),now+600))
    return results

@router.get('/api/customer/geocode')
def search(req:Request,q:str=Query(min_length=3,max_length=200)):
    core().identity(req)
    return {'locations':request_provider('search',{'q':q,'limit':6,'addressdetails':0}), 'attribution':'© OpenStreetMap contributors'}

@router.get('/api/customer/reverse-geocode')
def reverse(req:Request,latitude:float=Query(ge=-90,le=90),longitude:float=Query(ge=-180,le=180)):
    core().identity(req)
    return {'locations':request_provider('reverse',{'lat':round(latitude,5),'lon':round(longitude,5),'zoom':18,'addressdetails':0}), 'attribution':'© OpenStreetMap contributors'}
