"""ParkFlow local integration gateway. Only the model is remotely hosted when explicitly enabled.
PMS is authoritative; network handles discovery; PAC handles physical gate commands.
"""
import hashlib,hmac,json,os,secrets,sqlite3,sys,threading,time,re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Literal
import httpx
from decimal import Decimal
from fastapi import FastAPI,Request,HTTPException
from fastapi.responses import FileResponse,JSONResponse
from pydantic import BaseModel,Field
from . import integration as services
from .passwords import hash_password
from . import publication
from . import service_identity
from .payment_contract import PAYMENT_REVIEW_MARKER
from . import route_registry
from . import vehicles as vehicles_registry
from .web_security import WebSecurity, clear_auth_cookie, security_response_headers, set_auth_cookie

ROOT=Path(__file__).resolve().parent
DB=Path(os.getenv('APP_DATABASE',str(ROOT.parent/'runtime_data'/'users.sqlite')))
def trusted_routes():
    """Operator-controlled registry, never sourced from untrusted discovery URLs."""
    return validate_routes(json.loads(os.getenv('PMS_FACILITY_ROUTES_JSON','{"PARK-001":"http://127.0.0.1:8001","PARK-002":"http://127.0.0.1:8002"}')))

def validate_routes(routes):
    if not isinstance(routes,dict) or not routes:raise RuntimeError('Invalid facility route registry')
    from urllib.parse import urlsplit
    for pid,url in routes.items():
        u=urlsplit(url)
        if not re.fullmatch(r'[A-Za-z0-9_-]{3,64}',pid) or u.scheme!='http' or u.hostname not in {'127.0.0.1','localhost'} or u.port not in range(1024,65536) or u.path or u.query or u.fragment or u.username or u.password:
            raise RuntimeError('Untrusted PMS route configuration')
    return routes
PMS_ROUTES=trusted_routes()
def trusted_gates():
    default={'demo-entry':{'parking_id':'PARK-001','direction':'ENTRY'},
             'demo-exit':{'parking_id':'PARK-001','direction':'EXIT'},
             'demo2-entry':{'parking_id':'PARK-002','direction':'ENTRY'},
             'demo2-exit':{'parking_id':'PARK-002','direction':'EXIT'}}
    return validate_gates(json.loads(os.getenv('PARKFLOW_GATE_ROUTES_JSON',json.dumps(default))),PMS_ROUTES)

def validate_gates(routes,facilities):
    if not isinstance(routes,dict) or not routes:raise RuntimeError('Invalid trusted gate registry')
    for gate,info in routes.items():
        if not isinstance(gate,str) or not re.fullmatch(r'[A-Za-z0-9_-]{3,64}',gate) or not isinstance(info,dict) or set(info)!={'parking_id','direction'} or info['parking_id'] not in facilities or info['direction'] not in {'ENTRY','EXIT'}:
            raise RuntimeError('Untrusted gate registry entry')
    return {key:(info['parking_id'],info['direction']) for key,info in routes.items()}
GATE_ROUTES=trusted_gates()
FEATURE_TO_PMS={'COVERED':'COVERED','SECURITY':None,'ACCESSIBLE':'ACCESSIBLE','EV_CHARGING':'EV'}
def mapped_features(values):
    if not isinstance(values,list) or len(values)>8 or any(v not in FEATURE_TO_PMS for v in values):raise HTTPException(422,'Unsupported parking feature')
    if 'SECURITY' in values:raise HTTPException(422,'Security cannot be guaranteed as a PMS slot feature')
    return sorted({FEATURE_TO_PMS[v] for v in values})

APP_SECRET=os.getenv('APP_CONFIRMATION_SECRET','')
BRIDGE_SECRET=os.getenv('BARRIER_CONTROLLER_TOKEN','')
WEB_SECURITY=WebSecurity.from_env()
app=FastAPI(title='ParkFlow Integration Gateway',version='1.0.0')

@app.middleware('http')
async def request_correlation(request:Request, call_next):
    from .observability import new_request_id, bind_request_id, reset_request_id
    request_id = new_request_id(request.headers.get('X-Request-ID'))
    token = bind_request_id(request_id)
    began = time.perf_counter()
    try:
        from .telemetry import span, record_http
        with span('gateway.http.request', {'http.request.method': request.method,
                   'url.path': request.url.path[:120]}):
            response = await call_next(request)
        response.headers['X-Request-ID'] = request_id
        record_http(request.method, request.url.path, response.status_code,
                    (time.perf_counter()-began)*1000)
        return response
    finally:
        reset_request_id(token)

PUBLIC_AUTH_WRITES={'/api/login','/api/register','/api/account/recovery/reset','/api/agency/registration-requests','/api/agency/self-registration'}

def digest(s):return hashlib.sha256(s.encode()).hexdigest()
def pwd(password,salt):
    """Compatibility wrapper around the shared Argon2id password primitive."""
    return hash_password(password, salt)
def legacy_pwd(password,salt):return hashlib.scrypt(password.encode(),salt=bytes.fromhex(salt),n=2**14,r=8,p=1).hex()
def verify_password(password,stored,salt):
    current=stored.startswith('argon2id$')
    return hmac.compare_digest(stored,(pwd if current else legacy_pwd)(password,salt))
def dbconn():
    DB.parent.mkdir(parents=True,exist_ok=True)
    db=sqlite3.connect(DB,timeout=15,isolation_level=None)
    db.row_factory=sqlite3.Row
    db.execute('PRAGMA journal_mode=WAL')
    db.executescript('''CREATE TABLE IF NOT EXISTS users (id TEXT PRIMARY KEY,email TEXT UNIQUE NOT NULL,salt TEXT NOT NULL,password TEXT NOT NULL,role TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS sessions (token_hash TEXT PRIMARY KEY,user_id TEXT NOT NULL,csrf_hash TEXT NOT NULL,expiry INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS approvals(receipt TEXT PRIMARY KEY,user_id TEXT NOT NULL,tool TEXT NOT NULL,payload TEXT NOT NULL,expires INTEGER NOT NULL,state TEXT NOT NULL DEFAULT 'READY',result TEXT);
    CREATE TABLE IF NOT EXISTS audits(id INTEGER PRIMARY KEY AUTOINCREMENT,user_id TEXT,action TEXT,outcome TEXT,timestamp INTEGER,context TEXT);
    CREATE TABLE IF NOT EXISTS reservation_facility(reservation_id TEXT PRIMARY KEY,user_id TEXT NOT NULL,parking_id TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS remote_vehicles(user_id TEXT NOT NULL,local_id TEXT NOT NULL,parking_id TEXT NOT NULL,remote_id TEXT NOT NULL,PRIMARY KEY(user_id,local_id,parking_id));
    CREATE TABLE IF NOT EXISTS credentials(qr_hash TEXT PRIMARY KEY,user_id TEXT NOT NULL,parking_id TEXT NOT NULL,reservation_id TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS pac_outbox(command_id TEXT PRIMARY KEY,payload TEXT NOT NULL,parking_id TEXT NOT NULL,result TEXT,state TEXT NOT NULL DEFAULT 'PENDING',attempts INTEGER NOT NULL DEFAULT 0,updated_at INTEGER NOT NULL DEFAULT 0,close_payload TEXT,detail TEXT);
    CREATE TABLE IF NOT EXISTS agencies (agency_id TEXT PRIMARY KEY,name TEXT NOT NULL,status TEXT NOT NULL CHECK(status IN ('ACTIVE','SUSPENDED')));
    CREATE TABLE IF NOT EXISTS agency_facilities (agency_id TEXT NOT NULL,parking_id TEXT NOT NULL,PRIMARY KEY(agency_id,parking_id),FOREIGN KEY(agency_id) REFERENCES agencies(agency_id));
    CREATE TABLE IF NOT EXISTS agency_staff (user_id TEXT NOT NULL,agency_id TEXT NOT NULL,role TEXT NOT NULL CHECK(role IN ('manager','attendant')),PRIMARY KEY(user_id,agency_id),FOREIGN KEY(user_id) REFERENCES users(id),FOREIGN KEY(agency_id) REFERENCES agencies(agency_id));
    CREATE TABLE IF NOT EXISTS agent_runs (run_id TEXT PRIMARY KEY,user_id TEXT NOT NULL,status TEXT NOT NULL,intent TEXT NOT NULL,started_at INTEGER NOT NULL,finished_at INTEGER);
    CREATE TABLE IF NOT EXISTS agent_events (id INTEGER PRIMARY KEY AUTOINCREMENT,run_id TEXT NOT NULL,agent_id TEXT NOT NULL,event TEXT NOT NULL,status TEXT NOT NULL,created_at INTEGER NOT NULL,details TEXT,parent_agent TEXT,FOREIGN KEY(run_id) REFERENCES agent_runs(run_id));
    CREATE INDEX IF NOT EXISTS idx_agent_events_run ON agent_events(run_id,id);
    CREATE TABLE IF NOT EXISTS conversation_state (session_hash TEXT PRIMARY KEY,user_id TEXT NOT NULL,slots_json TEXT NOT NULL,updated_at INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS local_notifications(id TEXT PRIMARY KEY,user_id TEXT NOT NULL,created_at INTEGER NOT NULL,message TEXT NOT NULL,read INTEGER NOT NULL DEFAULT 0);
    CREATE TABLE IF NOT EXISTS occupancy_observations(event_id TEXT PRIMARY KEY,parking_id TEXT NOT NULL,slot_code TEXT NOT NULL,source TEXT NOT NULL,observed_state TEXT NOT NULL CHECK(observed_state IN ('OCCUPIED','FREE','UNKNOWN')),source_time INTEGER NOT NULL,received_time INTEGER NOT NULL,kind TEXT NOT NULL);
    ''')
    from .admin_accounts_api import ensure_customer_status_schema
    ensure_customer_status_schema(db)
    # Upgrade existing milestone databases without dropping user accounts.
    session_columns={row[1] for row in db.execute('PRAGMA table_info(sessions)')}
    if 'csrf_hash' not in session_columns:
        db.execute("ALTER TABLE sessions ADD COLUMN csrf_hash TEXT NOT NULL DEFAULT ''")
    for column,ddl in [('state',"TEXT NOT NULL DEFAULT 'PENDING'"),('attempts','INTEGER NOT NULL DEFAULT 0'),('updated_at','INTEGER NOT NULL DEFAULT 0'),('close_payload','TEXT'),('detail','TEXT')]:
        if column not in {row[1] for row in db.execute('PRAGMA table_info(pac_outbox)')}:
            db.execute(f'ALTER TABLE pac_outbox ADD COLUMN {column} {ddl}')
    if 'state_json' not in {row[1] for row in db.execute('PRAGMA table_info(conversation_state)')}:
        db.execute('ALTER TABLE conversation_state ADD COLUMN state_json TEXT')
    if 'required_features' not in {row[1] for row in db.execute('PRAGMA table_info(approvals)')}:
        db.execute("ALTER TABLE approvals ADD COLUMN required_features TEXT NOT NULL DEFAULT '[]'")
    if 'run_id' not in {row[1] for row in db.execute('PRAGMA table_info(approvals)')}:
        db.execute('ALTER TABLE approvals ADD COLUMN run_id TEXT')
    columns={r[1] for r in db.execute('PRAGMA table_info(approvals)')}
    if 'quoted_paisa' not in columns:
        db.execute('ALTER TABLE approvals ADD COLUMN quoted_paisa INTEGER')
    if 'chat_session' not in columns:
        db.execute('ALTER TABLE approvals ADD COLUMN chat_session TEXT')
    return db

def audit(user,action,outcome,context=None):
    with dbconn() as db:
        db.execute('INSERT INTO audits(user_id,action,outcome,timestamp,context) VALUES (?,?,?,?,?)',
                   (user,action,outcome,int(time.time()),json.dumps(context or {},separators=(',',':'))))

@app.middleware('http')
async def guard(req:Request,call_next):
    try:
        WEB_SECURITY.validate(req,'customer',gateway=True)
    except HTTPException as exc:
        response=JSONResponse({'detail':exc.detail},status_code=exc.status_code)
        security_response_headers(response,req)
        return response
    try: length=int(req.headers.get('content-length') or '0')
    except ValueError: return JSONResponse({'detail':'Invalid request size'},status_code=400)
    if length<0 or length>100_000:
        return JSONResponse({'detail':'Request too large'},status_code=413)
    if req.url.path.startswith('/api/'):
        ip=req.client.host if req.client else 'unknown'
        bucket='login' if req.method=='POST' and req.url.path in PUBLIC_AUTH_WRITES else 'api'
        development=os.getenv('APP_ENV') in {'development','dev','local','test','testing'}
        limit=(200 if development else 20) if bucket=='login' else (2000 if development else 180)
        if req.headers.get('transfer-encoding') and req.method in {'POST','PATCH','PUT','DELETE'}:
            size=0
            async for part in req.stream():
                size+=len(part)
                if size>100000:return JSONResponse({'detail':'Request too large'},status_code=413)
            return JSONResponse({'detail':'Send a fixed-length body'},status_code=411)
        # Atomic, shared across gateway processes on this installation.
        window=int(time.time()//60)
        with dbconn() as db:
            db.execute('CREATE TABLE IF NOT EXISTS request_limits(k TEXT PRIMARY KEY, window INTEGER, hits INTEGER)')
            blocked=db.execute('INSERT INTO request_limits VALUES(?,?,1) ON CONFLICT(k) DO UPDATE SET '
                'hits=CASE WHEN window=excluded.window THEN hits+1 ELSE 1 END,window=excluded.window RETURNING hits',
                (digest(ip+bucket),window)).fetchone()[0]>limit
            if secrets.randbelow(100)==0:db.execute('DELETE FROM request_limits WHERE window<?',(window-2,))
        if blocked:return JSONResponse({'detail':'Rate limit exceeded'},status_code=429)
        # Cross-origin scripts cannot read CSRF refresh responses. Reject cross-site
        # state changes even if a browser accidentally includes cookies.
        if req.method in {'POST','PUT','PATCH','DELETE'}:
            if req.headers.get('sec-fetch-site','same-origin') not in {'same-origin','none'}:
                return JSONResponse({'detail':'Cross-site request rejected'},status_code=403)
            from urllib.parse import urlsplit
            origin=req.headers.get('origin')
            if origin and urlsplit(origin).netloc!=req.url.netloc:
                return JSONResponse({'detail':'Origin mismatch'},status_code=403)
        if req.method in {'POST','PUT','PATCH','DELETE'} and not (req.method=='POST' and req.url.path in PUBLIC_AUTH_WRITES):
            token=req.cookies.get('parking_session','')
            csrf=req.headers.get('X-CSRF-Token','')
            with dbconn() as db:
                session=db.execute('SELECT s.csrf_hash,u.role FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.token_hash=? AND s.expiry>?',(digest(token),int(time.time()))).fetchone()
            if not session or not WEB_SECURITY.role_allowed(req,session['role']) or not csrf or not hmac.compare_digest(digest(csrf),session['csrf_hash']):
                return JSONResponse({'detail':'CSRF token required'},status_code=403)
    response=await call_next(req)
    security_response_headers(response,req)
    return response

class Credentials(BaseModel):
    email:str=Field(min_length=5,max_length=254)
    password:str=Field(min_length=10,max_length=256)
class Vehicle(BaseModel):
    plate_number:str=Field(min_length=4,max_length=24)
    vehicle_type:str='CAR'
class BookingProposal(BaseModel):
    vehicle_id:str
    slot_code:str
    start_at:str
    end_at:str
    parking_id:str='PARK-001'
    required_features:list[str]=Field(default_factory=list,max_length=8)
class Receipt(BaseModel):receipt:str
class Scan(BaseModel):
    qr_token:str
    observed_plate:str
    gate_id:str
class AssistantMessage(BaseModel):
    text:str=Field(min_length=1,max_length=2000)
    context:dict=Field(default_factory=dict)
class StaffFallback(BaseModel):
    parking_id:str=Field(min_length=3,max_length=64,pattern=r'^[A-Za-z0-9_-]+$')
    reservation_id:str=Field(min_length=1,max_length=36)
    observed_plate:str=Field(min_length=4,max_length=24)
    gate_id:str=Field(min_length=4,max_length=80)
    direction:Literal['ENTRY','EXIT']
    verification_method:Literal['GOVERNMENT_ID','PHONE_OTP','BOOKING_DETAILS','STAFF_SUPERVISOR']
    verification_reference:str=Field(min_length=2,max_length=255)
    reason:str=Field(min_length=5,max_length=500)

class OccupancyObservation(BaseModel):
    event_id:str=Field(min_length=8,max_length=128)
    parking_id:str=Field(min_length=3,max_length=64)
    slot_code:str=Field(min_length=2,max_length=32)
    observed_state:Literal['OCCUPIED','FREE','UNKNOWN']
    source:str=Field(min_length=3,max_length=64)
    source_time:int

class Discovery(BaseModel):
    start_at:str
    end_at:str
    vehicle_type:str='CAR'
    features:list[str]=Field(default_factory=list)
    preferred_features:list[str]=Field(default_factory=list)
    latitude:float=Field(default=17.4408,ge=-90,le=90)
    longitude:float=Field(default=78.3489,ge=-180,le=180)
    radius_km:float=Field(default=15,gt=0,le=25)
    max_budget_minor:int|None=Field(default=None,ge=0,le=100000000,strict=True)
    preferred_price_min_minor:int|None=Field(default=None,ge=0,le=100000000,strict=True)
    preferred_price_max_minor:int|None=Field(default=None,ge=0,le=100000000,strict=True)
    max_distance_meters:int|None=Field(default=None,ge=1,le=50000,strict=True)
    price_preference:Literal['balanced','cheapest','closest']='balanced'


def identity(request,role=None,allow_agency=False):
    with dbconn() as db:
        row=db.execute("SELECT u.id,u.role,u.email FROM users u JOIN sessions s ON s.user_id=u.id WHERE s.token_hash=? AND s.expiry>? AND NOT EXISTS (SELECT 1 FROM customer_account_status c WHERE c.user_id=u.id AND c.status='SUSPENDED')",
                       (digest(request.cookies.get('parking_session','')),int(time.time()))).fetchone()
    if not row:raise HTTPException(401,'Login required')
    user=dict(row)
    if not WEB_SECURITY.role_allowed(request,user['role']):raise HTTPException(403,'This account cannot use this ParkFlow portal')
    if role and user['role']!=role:raise HTTPException(403,'Required role is not assigned')
    if user['role']=='agency' and role is None and not allow_agency:
        raise HTTPException(403,'Agency accounts must use tenant-scoped agency APIs')
    return user

def pms_call(user,method,path,payload=None,params=None,parking_id='PARK-001',device=False):
    base=PMS_ROUTES.get(parking_id)
    if not base:raise HTTPException(404,'Unknown facility')
    try:
        with httpx.Client(timeout=9,follow_redirects=False,trust_env=False) as client:
            body=service_identity.body_bytes(payload)
            from .observability import current_request_id
            request_id = current_request_id()
            if device:
                token=os.getenv('DEVICE_API_TOKEN','')
                if len(token)<32:raise HTTPException(503,'Device credential is not configured')
                headers={'X-Device-Token':token}
            else:
                role='STAFF' if user['role'] in {'operator','agency'} else 'CUSTOMER'
                secret=service_identity.master()
                if secret:
                    headers={'Authorization':'Bearer '+service_identity.token(secret,parking_id,user['id'],role,
                        method=method,path=path,params=params,body=body)}
                    if payload is not None:headers['Content-Type']='application/json'
                elif os.getenv('APP_ENV','development') in {'dev','development','local','test','testing'}:
                    bridge_headers={'X-ParkFlow-Bridge-Token':os.getenv('PMS_IDENTITY_BRIDGE_TOKEN','')}
                    if request_id:bridge_headers['X-Request-ID']=request_id
                    response=client.post(base+'/dev/token',json={'subject':user['id'],'role':role},headers=bridge_headers)
                    response.raise_for_status()
                    headers={'Authorization':'Bearer '+response.json()['access_token']}
                else:raise HTTPException(503,'Service identity is not configured')
            if payload is not None:headers.setdefault('Content-Type','application/json')
            if request_id:headers['X-Request-ID']=request_id
            from .telemetry import span, inject_headers
            from .resilience import breakers
            with span('pms.http.request', {'server.address': parking_id, 'http.request.method': method, 'url.path': path[:120]}):
                def send_pms_request():
                    response = client.request(method, base+path, headers=inject_headers(headers),
                                              content=body if payload is not None else None, params=params)
                    if response.status_code >= 500:
                        response.raise_for_status()
                    return response
                r=breakers.execute('pms:'+parking_id, send_pms_request)
    except (httpx.HTTPError,KeyError):raise HTTPException(503,'Facility PMS unavailable')
    try:data=r.json()
    except ValueError:raise HTTPException(502,'Malformed PMS response')
    if r.status_code>=400:raise HTTPException(r.status_code,data.get('detail',data))
    return data

def facility_for_booking(user,reservation_id):
    with dbconn() as db:
        row=db.execute('SELECT parking_id FROM reservation_facility WHERE reservation_id=? AND user_id=?',(reservation_id,user['id'])).fetchone()
    if row:return row['parking_id']
    raise HTTPException(404,'Booking not found for this account')

def account_pms_call(user,method,path,*args,**kwargs):
    """pms_call for flows that also need the account's vehicles, which the platform owns."""
    if method=='GET' and path=='/vehicles' and not args and 'parking_id' not in kwargs:
        return {'vehicles':vehicles_registry.list_for(user)}
    return pms_call(user,method,path,*args,**kwargs)

def _primary_vehicle(user,vehicle_id):
    return vehicles_registry.owned(user,vehicle_id)

def _mirrors(user,vehicle_id):
    with dbconn() as db:
        return [dict(x) for x in db.execute('SELECT * FROM remote_vehicles WHERE user_id=? AND local_id=?', (user['id'],vehicle_id))]

def _sync_remote_vehicle(user,vehicle_id,parking_id,remote_id,current):
    # Reject/repair stale remote mirrors before producing a new reservation.
    vehicles=pms_call(user,'GET','/vehicles',parking_id=parking_id).get('vehicles',[])
    existing=next((v for v in vehicles if v['vehicle_id']==remote_id),None)
    if existing is None:
        with dbconn() as db:
            db.execute('DELETE FROM remote_vehicles WHERE user_id=? AND local_id=? AND parking_id=?', (user['id'],vehicle_id,parking_id))
        return None
    if (existing['plate_number'],existing['vehicle_type'])!=(current['plate_number'],current['vehicle_type']):
        pms_call(user,'PATCH','/vehicles/'+remote_id,{'plate_number':current['plate_number'],'vehicle_type':current['vehicle_type']},parking_id=parking_id)
    return remote_id

def own_vehicle(user,vehicle_id,parking_id):
    item=_primary_vehicle(user,vehicle_id)
    if parking_id not in PMS_ROUTES:raise HTTPException(404,'Unregistered facility')
    old=next((m for m in _mirrors(user,vehicle_id) if m['parking_id']==parking_id),None)
    if old:
        valid=_sync_remote_vehicle(user,vehicle_id,parking_id,old['remote_id'],item)
        if valid:return valid,item
    remote=pms_call(user,'POST','/vehicles',{'plate_number':item['plate_number'],'vehicle_type':item['vehicle_type']},parking_id=parking_id)
    remote_id=remote['vehicle_id']
    with dbconn() as db:
        db.execute('INSERT OR REPLACE INTO remote_vehicles VALUES (?,?,?,?)',(user['id'],vehicle_id,parking_id,remote_id))
    return remote_id,item


def execute_tool(user,tool,args,required_features=None,*,rank_search=True,quoted_paisa=None):
    if tool=='list_facilities':
        rows=[]; offset=0
        while offset is not None and offset < 10000:
            page=services.network_call('GET',f'/api/v1/directory?offset={offset}&limit=100')
            rows.extend(page['results'])
            following=page.get('next_offset')
            if following is not None and (type(following) is not int or following <= offset):
                raise HTTPException(502,'Invalid directory pagination')
            offset=following
        if offset is not None:raise HTTPException(503,'Directory exceeds supported limit')
        return {'facilities':publication.public_rows(rows),'source':'parking_network_http'}
    if tool=='facility_inventory':
        pid=args['parking_id']
        publication.require_public(pid)
        facility=services.network_call('GET','/api/v1/facilities/'+pid)
        slots=pms_call(user,'GET','/slots',parking_id=pid)
        return {'facility':facility,'slots':slots.get('slots',[]) if isinstance(slots,dict) else slots,
                'source':'network_pms'}
    if tool=='get_facility':
        pid=args['parking_id']
        if pid not in PMS_ROUTES:raise HTTPException(404,'Unregistered facility')
        publication.require_public(pid)
        return services.network_call('GET','/api/v1/facilities/'+pid)
    if tool in {'search_parking','search_parking_filtered'}:
        # Geocoded location must be verified by the app; don't invent coordinates for arbitrary text.
        origin=args['origin'].strip().lower()
        if re.fullmatch(r'-?\d{1,2}(?:\.\d{1,7})?,\s*-?\d{1,3}(?:\.\d{1,7})?',origin):
            lat,lon=map(float,origin.split(','))
            if not -90<=lat<=90 or not -180<=lon<=180:raise HTTPException(422,'Invalid location coordinates')
        else:
            from .facility_directory import resolve_location
            lat,lon=resolve_location(origin)
        filtered=[]
        if tool=='search_parking_filtered':
            filtered=[x.strip() for x in args['features'].split(',') if x.strip()]
            mapped_features(filtered)  # Reject unknown or non-enforceable constraints.
            if not filtered:raise HTTPException(422,'At least one required feature is needed')
        result=services.discover(args['start_time'],args['end_time'],args['vehicle_type'],
                                 features=filtered,latitude=lat,longitude=lon)
        result['results']=publication.public_rows(result.get('results',[]))
        from .analytics_api import enrich
        enrich(user,result)
        return ranked_discovery(result,args['vehicle_type'],15,filtered) if rank_search else result
    if tool in {'get_available_slots','get_available_slots_filtered'}:
        if args['parking_id'] not in PMS_ROUTES:raise HTTPException(404,'Facility not recognized')
        publication.require_public(args['parking_id'])
        if args['vehicle_type'] not in {'CAR','SUV','MOTORCYCLE','SCOOTER','VAN','TRUCK','BUS','RV'}:
            raise HTTPException(422,'Invalid vehicle type')
        mapped=[]
        if tool=='get_available_slots_filtered':
            required=[x.strip() for x in args['features'].split(',') if x.strip()]
            mapped=mapped_features(required)
            if not required:raise HTTPException(422,'At least one required feature is needed')
        return pms_call(user,'GET','/availability',params={
            'start_at':args['start_time'],'end_at':args['end_time'],
            'vehicle_type':args['vehicle_type'],'features':','.join(mapped)},parking_id=args['parking_id'])
    if tool=='get_slot_status':
        if args['parking_id'] not in PMS_ROUTES:raise HTTPException(404,'Facility not recognized')
        publication.require_public(args['parking_id'])
        result=pms_call(user,'GET','/slots',parking_id=args['parking_id'])
        rows=result if isinstance(result,list) else result.get('slots',[])
        match=next((s for s in rows if s.get('slot_code')==args['slot_code']),None)
        if not match:raise HTTPException(404,'Slot not found')
        return match
    if tool=='get_booking':
        parking_id=facility_for_booking(user,args['reservation_id'])
        return pms_call(user,'GET','/reservations/'+args['reservation_id'],parking_id=parking_id)
    if tool=='create_hold':
        pid=args['parking_id']
        publication.require_public(pid,409)
        remote,vehicle=own_vehicle(user,args['vehicle_id'],pid)
        available=pms_call(user,'GET','/availability',params={'start_at':args['start_time'],'end_at':args['end_time'],'vehicle_type':vehicle['vehicle_type'],'features':','.join(mapped_features(required_features or []))},parking_id=pid)
        if not any(slot['slot_code']==args['slot_code'] for slot in available.get('slots',[])):
            raise HTTPException(409,'PMS reports slot unavailable')
        claim=vehicles_registry.acquire(user,vehicle['plate_number'],pid,args['slot_code'],args['start_time'],args['end_time'])
        try:
            result=pms_call(user,'POST','/reservations/hold',{'vehicle_id':remote,'slot_code':args['slot_code'],'start_at':args['start_time'],'end_at':args['end_time'],'quoted_paisa':quoted_paisa,'required_features':mapped_features(required_features or [])},parking_id=pid)
        except HTTPException as error:
            # A definite refusal frees the interval. An unknown outcome keeps it until verified.
            if error.status_code<500:vehicles_registry.release(claim)
            raise
        vehicles_registry.attach(claim,result['reservation_id'])
        with dbconn() as db:
            db.execute('INSERT INTO reservation_facility VALUES (?,?,?)',(result['reservation_id'],user['id'],pid))
        return {**result,'parking_id':pid}
    if tool=='cancel_booking':
        rid=args['reservation_id'];pid=facility_for_booking(user,rid)
        outcome=pms_call(user,'POST','/reservations/'+rid+'/cancel',{},parking_id=pid)
        if outcome.get('status')=='CANCELLED':
            vehicles_registry.release_reservation(rid)
            with dbconn() as db:
                db.execute('DELETE FROM credentials WHERE user_id=? AND parking_id=? AND reservation_id=?',(user['id'],pid,rid))
        return outcome
    if tool=='confirm_booking':
        rid=args['hold_id'];pid=facility_for_booking(user,rid)
        publication.require_public(pid,409)
        if args['payment_reference']!=PAYMENT_REVIEW_MARKER:
            raise HTTPException(403,'Payment reference must be issued by the trusted payment review')
        result=pms_call(user,'POST','/reservations/'+rid+'/payment',{},parking_id=pid)
        if result.get('payment_status')=='FAILED':
            raise HTTPException(409,'Payment was declined. No QR was issued. Check the hold before retrying.')
        if result.get('payment_status')=='PENDING' and isinstance(result.get('checkout_url'),str):
            return result
        if result.get('payment_status')!='SUCCEEDED' or not isinstance(result.get('qr_token'),str) or not result['qr_token']:
            raise HTTPException(502,'Payment status or credential unavailable. Check My Bookings before retrying.')
        if result.get('qr_token'):
            with dbconn() as db:
                db.execute('INSERT OR REPLACE INTO credentials VALUES (?,?,?,?)',(digest(result['qr_token']),user['id'],pid,rid))
        return result
    raise HTTPException(403,'Tool is not on the trusted executor allowlist')

def prepare_action(user,tool,args,required_features=None,run_id=None,max_budget_minor=None):
    if tool not in services.TOOLS:raise HTTPException(403,'Unknown action')
    mapped_features(required_features or [])
    # Both reading and state-changing action proposals must first pass the actual frozen Safety Layer.
    if services.TOOLS[tool].risk==services.ToolRisk.READ:
        services.validate(tool,args)
        result=(execute_tool(user,tool,args,rank_search=False)
                if run_id and tool in {'search_parking','search_parking_filtered'} else execute_tool(user,tool,args))
        audit(user['id'],tool,'READ_OK')
        return {'status':'EXECUTED','tool':tool,'result':result}
    if tool=='create_hold':
        pid=args['parking_id']
        publication.require_public(pid,409)
        chosen=_primary_vehicle(user,args['vehicle_id'])
        vehicles_registry.check(user,chosen['plate_number'],args['start_time'],args['end_time'])
        _,vehicle=own_vehicle(user,args['vehicle_id'],pid)
        a=pms_call(user,'GET','/availability',params={'start_at':args['start_time'],'end_at':args['end_time'],'vehicle_type':vehicle['vehicle_type'],'features':','.join(mapped_features(required_features or []))},parking_id=pid)
        slot=next((s for s in a.get('slots',[]) if s['slot_code']==args['slot_code']),None)
        if not slot:raise HTTPException(409,'No authoritative availability for proposed slot')
        preview={'facility_id':pid,'slot':slot,'vehicle':vehicle['plate_number'],'start_at':args['start_time'],
                 'end_at':args['end_time'],'pricing_note':'PMS finalizes price atomically when the hold is created'}
    elif tool in {'cancel_booking','confirm_booking'}:
        rid=args.get('reservation_id',args.get('hold_id'))
        pid=facility_for_booking(user,rid)
        if tool=='confirm_booking':publication.require_public(pid,409)  # cancel stays open
        booking=pms_call(user,'GET','/reservations/'+rid,parking_id=pid)
        preview={'booking':booking,'parking_id':pid,'terms':('Razorpay secure checkout. Booking is confirmed only after server-side provider verification.' if os.getenv('PAYMENT_MODE','mock').lower()=='razorpay' else 'Sandbox payment, no real-money refunds')}
        if tool=='cancel_booking':
            quote=pms_call(user,'GET','/reservations/'+rid+'/cancel/preview',parking_id=pid)
            if quote.get('can_cancel') is not True:
                raise HTTPException(409,quote.get('reason') or 'Booking cannot be cancelled')
            preview['cancellation']=quote
            preview['terms']=('The booking will be cancelled and the Razorpay refund will be verified server-side; if the provider response is pending or uncertain, its status will remain pending for staff reconciliation.' if quote.get('payment_mode')=='RAZORPAY' else 'This is an unpaid hold. Cancelling it does not initiate a refund.' if quote.get('payment_mode')=='NONE' else 'Only the authoritative parking ledger can cancel this booking; any sandbox refund is simulated and no real money will move.')
    else:raise HTTPException(403,'Unsupported mutation')
    quote=int(Decimal(str(slot['estimated_amount']))*100) if tool=='create_hold' else None
    if tool=='create_hold' and max_budget_minor is not None and quote > max_budget_minor:
        raise HTTPException(409,'The current PMS quote exceeds your maximum budget; no hold was created.')
    receipt=services.signed_receipt(user['id'],tool,args)
    services.validate(tool,args,receipt)
    with dbconn() as db:
        db.execute('INSERT INTO approvals(receipt,user_id,tool,payload,expires,required_features,run_id,quoted_paisa) VALUES (?,?,?,?,?,?,?,?)',
                   (digest(receipt),user['id'],tool,json.dumps(args,separators=(',',':')),int(time.time())+120,json.dumps(required_features or []),run_id,quote))
    audit(user['id'],tool,'PREVIEW')
    return {'status':'AWAITING_CONFIRMATION','tool':tool,'receipt':receipt,'preview':preview,'expires_in_seconds':120}

def approval_failure_state(error: Exception) -> str:
    """Classify only definitive PMS rejections as REJECTED.

    Transport errors, 408/429, and any 5xx can occur after a remote write and
    remain UNCERTAIN. No automatic retry of a consumed approval is permitted.
    """
    if isinstance(error,HTTPException) and 400<=error.status_code<500 and error.status_code not in {408,429}:
        return 'REJECTED'
    return 'UNCERTAIN'


def commit_action(user,receipt,*,tool_scope=None,session=None):
    with dbconn() as db:
        db.execute('BEGIN IMMEDIATE')
        row=db.execute('SELECT * FROM approvals WHERE receipt=? AND user_id=? AND state=? AND expires>?',
                       (digest(receipt),user['id'],'READY',int(time.time()))).fetchone()
        if not row:
            db.execute('ROLLBACK');raise HTTPException(409,'Receipt expired, replayed, or not owned by this user')
        args=json.loads(row['payload']);tool=row['tool']
        if (tool_scope and tool!=tool_scope) or session!=row['chat_session']:
            raise HTTPException(409,'Confirmation belongs to a different action or conversation')
        if tool=='create_hold' and row['quoted_paisa'] is None:
            raise HTTPException(409,'Review a fresh price before confirming')
        services.validate(tool,args,receipt)
        db.execute('UPDATE approvals SET state=? WHERE receipt=?',('EXECUTING',digest(receipt)))
        db.execute('COMMIT')
    # No blind retry on an uncertain PMS outcome: mark it for human reconciliation.
    try:
        result=execute_tool(user,tool,args,json.loads(row['required_features']),quoted_paisa=row['quoted_paisa'])
        outcome='SUCCESS';state='DONE'
    except Exception as exc:
        # An authoritative 4xx rejection is not the same as a lost acknowledgement.
        # Network/timeout/5xx errors may occur *after* a remote mutation; those
        # remain UNCERTAIN and must never be blindly replayed.
        failed_state=approval_failure_state(exc)
        definite=failed_state=='REJECTED'
        with dbconn() as db:
            db.execute('UPDATE approvals SET state=? WHERE receipt=?',(failed_state,digest(receipt)))
        audit(user['id'],tool,'REJECTED' if definite else 'UNCERTAIN')
        if row['run_id']:
            from .agent_runtime import record,finish,TO_AGENT
            record(dbconn,row['run_id'],TO_AGENT.get(tool,'reservation'),
                   'TRUSTED_EXECUTOR_REJECTED' if definite else 'TRUSTED_EXECUTOR_UNCERTAIN',
                   {'tool':tool,'error_type':type(exc).__name__},failed_state,'supervisor')
            finish(dbconn,row['run_id'],failed_state,tool)
        raise
    with dbconn() as db:
        db.execute('UPDATE approvals SET state=?,result=? WHERE receipt=?',(state,json.dumps({k:result[k] for k in ('status','reservation_id','payment_status') if k in result}),digest(receipt)))
    audit(user['id'],tool,outcome)
    from .agent_runtime import record,finish,trace_operation,TO_AGENT
    if row['run_id']:
        record(dbconn,row['run_id'],TO_AGENT.get(tool,'reservation'),'TRUSTED_EXECUTOR_COMMITTED',
               {'tool':tool,'verified_status':result.get('status','SUCCESS')},parent='supervisor')
        finish(dbconn,row['run_id'],'COMPLETED_AFTER_CONFIRMATION',tool)
    else:
        trace_operation(dbconn,user,TO_AGENT.get(tool,'reservation'),tool,'COMPLETED',{'tool':tool})
    with dbconn() as db:
        db.execute('INSERT INTO local_notifications VALUES (?,?,?,?,0)',
                   (secrets.token_hex(12),user['id'],int(time.time()),
                    {'create_hold':'Parking hold created. Complete sandbox payment before expiry.',
                     'confirm_booking':'Payment was accepted for verification; your parking credential will be available after the PMS confirms settlement.',
                     'cancel_booking':'Parking hold cancelled.'}.get(tool,'Parking operation completed.')))
    return {'status':'EXECUTED','tool':tool,'result':result}

@app.get('/')
def index():return FileResponse(ROOT/'static'/'index.html')
@app.get('/health')
def health(startup: bool = False):
    # Startup probes must not wait for a remote model or other HTTP calls.
    if startup:
        return {'gateway':'ok'}
    services_status={}
    for name,url in [('pms_primary','http://127.0.0.1:8001/health'),('pms_secondary','http://127.0.0.1:8002/health'),
                     ('network','http://127.0.0.1:8010/health'),('physical_access','http://127.0.0.1:8003/health')]:
        try:services_status[name]='ok' if httpx.get(url,timeout=.6,trust_env=False).status_code==200 else 'error'
        except httpx.HTTPError:services_status[name]='unavailable'
    return {'gateway':'ok','services':services_status,'gemma':services.gemma_health(),
            'assistant_contract':'supervisor->safety->trusted-executor',
            'network_transport':'HTTPPMSAdapter','barrier_transport':'PMS->signed PAC bridge',
            'circuit_breakers':__import__('application.resilience',fromlist=['breakers']).breakers.snapshot(),
            'telemetry':'enabled' if os.getenv('OTEL_EXPORTER_OTLP_ENDPOINT') else 'optional_not_configured'}
_model_monitor_stop = threading.Event()

@app.on_event('startup')
def start_model_monitor():
    from .telemetry import init_telemetry
    init_telemetry()
    from .model_config import LIVE_MODES
    if os.getenv('GEMMA_MODE') not in LIVE_MODES:
        return
    from .model_connection import connection
    _model_monitor_stop.clear()
    def monitor():
        while not _model_monitor_stop.is_set():
            connection.probe()
            _model_monitor_stop.wait(30)
    threading.Thread(target=monitor,name='parkflow-model-monitor',daemon=True).start()

@app.on_event('startup')
def start_directory_sync():
    publication.start_background_sync()

@app.on_event('shutdown')
def stop_directory_sync():
    publication.stop_background_sync()

@app.on_event('shutdown')
def stop_model_monitor():
    _model_monitor_stop.set()

@app.post('/api/admin/model-probe')
def model_probe(req:Request):
    identity(req,'operator')
    from .model_connection import connection, execution_mode
    from .model_config import LIVE_MODES
    from .agent_platform.gateway import enabled
    from .agent_platform.store import Store
    verified = connection.probe(force=True) if os.getenv('GEMMA_MODE') in LIVE_MODES else False
    roles = set()
    if enabled():
        try:
            roles = {w['role'] for w in Store().overview()['workers'] if time.time()-w['seen'] < 15}
        except Exception:
            pass
    ready = {'supervisor','search','availability','recommendation','booking','payment'} <= roles
    return {'authenticated_inference': verified, 'workers_ready': ready,
            'execution_mode': execution_mode(ready), 'connection': connection.status()}

@app.post('/api/register')
def register(c:Credentials):
    email=c.email.strip().lower()
    if '@' not in email:raise HTTPException(422,'Invalid email')
    salt=secrets.token_hex(16)
    with dbconn() as db:
        try:db.execute('INSERT INTO users VALUES (?,?,?,?,?)',(secrets.token_hex(12),email,salt,pwd(c.password,salt),'customer'))
        except sqlite3.IntegrityError:raise HTTPException(409,'Email already registered')
    return {'registered':True}
@app.post('/api/login')
def login(c:Credentials,req:Request):
    with dbconn() as db:
        user=db.execute('SELECT * FROM users WHERE email=?',(c.email.strip().lower(),)).fetchone()
        if not user or not WEB_SECURITY.role_allowed(req,user['role']) or not verify_password(c.password,user['password'],user['salt']):
            raise HTTPException(401,'Invalid credentials')
        session=secrets.token_urlsafe(32);csrf=hmac.new(APP_SECRET.encode(),session.encode(),hashlib.sha256).hexdigest() if len(APP_SECRET)>=32 else secrets.token_urlsafe(32)
        created=db.execute("INSERT INTO sessions(token_hash,user_id,csrf_hash,expiry) SELECT ?,id,?,? FROM users WHERE id=? AND password=? AND salt=? AND NOT EXISTS (SELECT 1 FROM customer_account_status c WHERE c.user_id=users.id AND c.status='SUSPENDED')",
                           (digest(session),digest(csrf),int(time.time())+3600,user['id'],user['password'],user['salt']))
        if created.rowcount!=1:raise HTTPException(401,'Invalid credentials')
        if not user['password'].startswith('argon2id$'):  # upgrade an older scrypt hash
            db.execute('UPDATE users SET password=? WHERE id=? AND password=?',(pwd(c.password,user['salt']),user['id'],user['password']))
    result=JSONResponse({'email':user['email'],'role':user['role'],'csrf_token':csrf})
    set_auth_cookie(result,req,session)
    return result
@app.post('/api/logout')
def logout(req:Request):
    with dbconn() as db:db.execute('DELETE FROM sessions WHERE token_hash=?',(digest(req.cookies.get('parking_session','')),))
    res=JSONResponse({'logged_out':True});clear_auth_cookie(res,req);return res
@app.get('/api/me')
def me(req:Request):return identity(req,allow_agency=True)
@app.get('/api/csrf')
def csrf_refresh(req:Request):
    """A cookie-authenticated, same-origin synchronizer token recoverable in new tabs."""
    identity(req,allow_agency=True)
    if req.headers.get('sec-fetch-site','same-origin') not in {'same-origin','none'}:
        raise HTTPException(403,'Cross-origin token refresh forbidden')
    from urllib.parse import urlsplit
    if req.headers.get('origin') and urlsplit(req.headers['origin']).netloc!=req.url.netloc:
        raise HTTPException(403,'Origin mismatch')
    if len(APP_SECRET)<32:raise HTTPException(503,'CSRF secret unconfigured')
    csrf=hmac.new(APP_SECRET.encode(),req.cookies['parking_session'].encode(),hashlib.sha256).hexdigest()
    with dbconn() as db:
        db.execute('UPDATE sessions SET csrf_hash=? WHERE token_hash=?',(digest(csrf),digest(req.cookies['parking_session'])))
    return {'csrf_token':csrf}
class ProfileUpdate(BaseModel):
    email:str=Field(min_length=5,max_length=254)
    current_password:str=Field(min_length=10,max_length=256)
class PasswordUpdate(BaseModel):
    current_password:str=Field(min_length=10,max_length=256)
    new_password:str=Field(min_length=12,max_length=256)

@app.get('/api/profile')
def profile(req:Request):
    user=identity(req)
    return {'email':user['email'],'role':user['role'],'password_change_supported':True,
            'privacy':'Your session is stored as a token digest; local demo has no external analytics.'}

@app.patch('/api/profile')
def update_profile(payload:ProfileUpdate,req:Request):
    user=identity(req);email=payload.email.strip().lower()
    if '@' not in email:raise HTTPException(422,'Invalid email')
    with dbconn() as db:
        row=db.execute('SELECT password,salt FROM users WHERE id=?',(user['id'],)).fetchone()
        if not verify_password(payload.current_password,row['password'],row['salt']):
            raise HTTPException(403,'Current password did not match')
        try:db.execute('UPDATE users SET email=? WHERE id=?',(email,user['id']))
        except sqlite3.IntegrityError:raise HTTPException(409,'Email already in use')
    audit(user['id'],'profile_email','SUCCESS')
    return {'email':email,'updated':True}

@app.post('/api/profile/password')
def update_password(payload:PasswordUpdate,req:Request):
    user=identity(req)
    with dbconn() as db:
        db.execute('BEGIN IMMEDIATE')
        row=db.execute('SELECT password,salt FROM users WHERE id=?',(user['id'],)).fetchone()
        if not verify_password(payload.current_password,row['password'],row['salt']):
            db.rollback();raise HTTPException(403,'Current password did not match')
        salt=secrets.token_hex(16)
        db.execute('UPDATE users SET salt=?,password=? WHERE id=?',(salt,pwd(payload.new_password,salt),user['id']))
        db.execute('DELETE FROM sessions WHERE user_id=?',(user['id'],))
        db.commit()
    audit(user['id'],'password_changed','ALL_SESSIONS_REVOKED')
    response=JSONResponse({'password_changed':True,'login_required':True})
    clear_auth_cookie(response,req)
    return response

def customer_view(req,parking_id):
    """Customers see published facilities only; operators may inspect any."""
    user=identity(req)
    if user['role']!='operator':publication.require_public(parking_id)
    return user

@app.get('/api/facility')
def facility(req:Request,parking_id:str='PARK-001'):
    identity(req)
    if parking_id not in PMS_ROUTES:raise HTTPException(404,'Unrecognized facility')
    publication.require_public(parking_id)
    return services.network_call('GET','/api/v1/facilities/'+parking_id)
@app.get('/api/slots')
def slots(req:Request,parking_id:str='PARK-001',page:int=1,page_size:int=500):
    if page < 1 or not 1 <= page_size <= 1000:
        raise HTTPException(422,'Invalid slot pagination')
    return pms_call(customer_view(req,parking_id),'GET','/slots',params={'page':page,'page_size':page_size},parking_id=parking_id)
@app.get('/api/availability')
def availability(req:Request,start_at:str,end_at:str,vehicle_type:str='CAR',parking_id:str='PARK-001',features:str=''):
    values=[f.strip() for f in features.split(',') if f.strip()]
    return pms_call(customer_view(req,parking_id),'GET','/availability',params={'start_at':start_at,'end_at':end_at,'vehicle_type':vehicle_type,'features':','.join(mapped_features(values))},parking_id=parking_id)
@app.get('/api/layout')
def layout(req:Request,start_at:str,end_at:str,vehicle_type:str='CAR',parking_id:str='PARK-001',features:str=''):
    values=[f.strip() for f in features.split(',') if f.strip()]
    result=pms_call(customer_view(req,parking_id),'GET','/layout',params={'start_at':start_at,'end_at':end_at,'vehicle_type':vehicle_type,'features':','.join(mapped_features(values))},parking_id=parking_id)

    from .geometry import position_slots
    position_slots(parking_id,result['slots'])
    if any(x.get('position') for x in result['slots']):result['geometry']='agency_grid'
    return result

@app.post('/api/discover')
def discover(body:Discovery,req:Request):
    from .analytics_api import enrich
    user=identity(req)
    data=services.discover(body.start_at,body.end_at,body.vehicle_type,body.features,body.latitude,body.longitude,body.radius_km)
    data['results']=publication.public_rows(data.get('results',[]))
    return ranked_discovery(enrich(user,data),body.vehicle_type,body.radius_km,body.features,
                            body.max_budget_minor,body.max_distance_meters,body.preferred_features,
                            body.preferred_price_min_minor,body.preferred_price_max_minor,
                            body.price_preference)


def ranked_discovery(data,vehicle_type,radius_km,preferences=(),budget_minor=None,
                     max_distance_meters=None,soft_features=(),price_min_minor=None,
                     price_max_minor=None,price_preference='balanced'):
    from .recommendations import recommend
    try:
        data['results']=recommend(data.get('results',[]),routes=PMS_ROUTES,
                                  vehicle_type=vehicle_type.upper(),radius_km=radius_km,
                                  preferred_features=tuple(preferences)+tuple(soft_features),
                                  budget_minor=budget_minor,max_distance_meters=max_distance_meters,
                                  preferred_price_min_minor=price_min_minor,
                                  preferred_price_max_minor=price_max_minor,
                                  price_preference=price_preference)
    except ValueError:
        raise HTTPException(503,'Invalid parking recommendation configuration') from None
    return data
@app.middleware('http')
async def pick_up_new_facilities(request,call_next):
    route_registry.refresh(sys.modules[__name__])
    return await call_next(request)

@app.get('/api/vehicles')
def vehicles(req:Request):return {'vehicles':vehicles_registry.list_for(identity(req))}
@app.post('/api/vehicles',status_code=200)
def add_vehicle(v:Vehicle,req:Request):return vehicles_registry.register(identity(req),v.plate_number,v.vehicle_type)
@app.patch('/api/vehicles/{vehicle_id}')
def edit_vehicle(vehicle_id:str,v:Vehicle,req:Request):
    user=identity(req)
    old=vehicles_registry.owned(user,vehicle_id)
    vehicles_registry.ensure_plate_free(user,vehicle_id,v.plate_number)
    updated=[]
    try:
        # Each facility holding a copy refuses the change while it has a live booking.
        for m in _mirrors(user,vehicle_id):
            pms_call(user,'PATCH','/vehicles/'+m['remote_id'],v.model_dump(),parking_id=m['parking_id'])
            updated.append(m)
        result=vehicles_registry.update(user,vehicle_id,v.plate_number,v.vehicle_type)
        audit(user['id'],'vehicle_updated','SYNCED',{'mirror_count':len(updated)})
        return result
    except Exception:
        failed=False
        for m in reversed(updated):
            try:pms_call(user,'PATCH','/vehicles/'+m['remote_id'],{'plate_number':old['plate_number'],'vehicle_type':old['vehicle_type']},parking_id=m['parking_id'])
            except HTTPException:failed=True
        if failed:
            audit(user['id'],'vehicle_updated','RECONCILIATION_REQUIRED')
            raise HTTPException(503,'Vehicle mirror reconciliation required; contact operator')
        raise
@app.delete('/api/vehicles/{vehicle_id}')
def delete_vehicle(vehicle_id:str,req:Request):
    user=identity(req);vehicles_registry.owned(user,vehicle_id)
    # Each PMS checks its own live bookings before allowing its copy to be deleted.
    for m in _mirrors(user,vehicle_id):
        pms_call(user,'DELETE','/vehicles/'+m['remote_id'],parking_id=m['parking_id'])
        with dbconn() as db:db.execute('DELETE FROM remote_vehicles WHERE user_id=? AND local_id=? AND parking_id=?',(user['id'],vehicle_id,m['parking_id']))
    return vehicles_registry.deactivate(user,vehicle_id)
@app.get('/api/bookings')
def bookings(req:Request, page:int=1, page_size:int=50):
    if page < 1 or not 1 <= page_size <= 100:
        raise HTTPException(422, 'Invalid booking pagination')
    return list_owned_bookings(identity(req), page=page, page_size=page_size)

def list_owned_bookings(user, page=None, page_size=50):
    # Snapshot the customer's ownership map once, then fetch independent facility PMS
    # pages concurrently. This keeps a 12-facility booking-history read bounded without
    # weakening tenant filtering or truncating a facility's paginated result.
    with dbconn() as db:
        ownership = {row['reservation_id']: row['parking_id'] for row in db.execute(
            'SELECT reservation_id,parking_id FROM reservation_facility WHERE user_id=?', (user['id'],))}

    def read_facility(pid):
        items=[]
        try:
            page_number = 1
            while True:
                data=pms_call(user,'GET','/reservations',params={'page':page_number,'page_size':200},parking_id=pid)
                items.extend(data.get('reservations', []))
                pagination=data.get('pagination') or {}
                if not pagination.get('has_next'):
                    return pid, items, None
                page_number += 1
                if page_number > 10000:
                    raise HTTPException(502,'Reservation pagination exceeded its safety bound')
        except HTTPException:
            return pid, items, pid

    results=[];errors=[]
    facility_ids=list(PMS_ROUTES)
    with ThreadPoolExecutor(max_workers=min(8, max(1, len(facility_ids)))) as pool:
        for pid, items, error in pool.map(read_facility, facility_ids):
            if error:
                errors.append(error)
            for item in items:
                rid=item.get('reservation_id')
                if ownership.get(rid)==pid or pid=='PARK-001':
                    results.append({**item,'parking_id':pid})
    results.sort(key=lambda row: (str(row.get('start_at') or ''), str(row.get('reservation_id') or '')), reverse=True)
    response={'reservations':results,'partial_failure_facilities':errors}
    if page is not None:
        total=len(results)
        start=(page-1)*page_size
        response['reservations']=results[start:start+page_size]
        response['pagination']={'page':page,'page_size':page_size,'total_items':total,
                                'total_pages':(total+page_size-1)//page_size,
                                'has_previous':page>1,'has_next':start+page_size<total}
    return response
@app.get('/api/bookings/{rid}')
def booking(rid:str,req:Request):
    user=identity(req);pid=facility_for_booking(user,rid)
    return pms_call(user,'GET','/reservations/'+rid,parking_id=pid)
@app.get('/api/bookings/{rid}/exit-quote')
def exit_quote_for_customer(rid:str,req:Request):
    user=identity(req);pid=facility_for_booking(user,rid)
    return pms_call(user,'GET','/reservations/'+rid+'/exit-quote',parking_id=pid)

class ExtensionMinutes(BaseModel):
    minutes:int=Field(strict=True,ge=1,le=120)

class ExtensionWindow(BaseModel):
    previous_end_at:str=Field(min_length=20,max_length=45)
    new_end_at:str=Field(min_length=20,max_length=45)

@app.post('/api/bookings/{rid}/extension/preview')
def preview_session_extension(rid:str,body:ExtensionMinutes,req:Request):
    user=identity(req,role='customer');pid=facility_for_booking(user,rid)
    publication.require_public(pid,409)
    return pms_call(user,'POST','/reservations/'+rid+'/extension/preview',body.model_dump(),parking_id=pid)

@app.post('/api/bookings/{rid}/extension/confirm')
def confirm_session_extension(rid:str,body:ExtensionWindow,req:Request):
    user=identity(req,role='customer');pid=facility_for_booking(user,rid)
    publication.require_public(pid,409)
    # The longer session must not run into this vehicle's booking somewhere else.
    booking=pms_call(user,'GET','/reservations/'+rid,parking_id=pid)
    if booking.get('vehicle_plate'):
        vehicles_registry.check(user,booking['vehicle_plate'],body.previous_end_at,body.new_end_at,exclude=rid)
    # The authoritative PMS rechecks ownership, old end time, overlap and exactly zero cost.
    result=pms_call(user,'POST','/reservations/'+rid+'/extension/confirm',body.model_dump(),parking_id=pid)
    vehicles_registry.extend(rid,body.new_end_at)
    return result

def specialist_review(user, operation, prepared):
    """Have the distributed specialist inspect an already-safe proposal, if enabled."""
    from .agent_platform.gateway import enabled, orchestration_mode, specialist
    if not (enabled() and orchestration_mode() == 'dynamic'):
        return prepared
    run_id = 'review-' + secrets.token_hex(12)
    return specialist(user, run_id, operation, lambda: prepared)


@app.post('/api/bookings/review')
def review(p:BookingProposal,req:Request):
    user=identity(req)
    args={'parking_id':p.parking_id,'slot_code':p.slot_code,'vehicle_id':p.vehicle_id,
          'start_time':p.start_at,'end_time':p.end_at}
    result=prepare_action(user,'create_hold',args,p.required_features)
    result=specialist_review(user,'create_hold',result)
    return {'receipt':result['receipt'],'proposal':p.model_dump(),'preview':result['preview'],
            'expires_in_seconds':result['expires_in_seconds']}
@app.post('/api/bookings/confirm')
def confirm(a:Receipt,req:Request):return commit_action(identity(req),a.receipt,tool_scope='create_hold')['result']
@app.post('/api/bookings/{rid}/pay/review')
def pay_review(rid:str,req:Request):
    user=identity(req);facility_for_booking(user,rid)
    result=prepare_action(user,'confirm_booking',{'hold_id':rid,'payment_reference':PAYMENT_REVIEW_MARKER})
    return specialist_review(user,'confirm_booking',result)
@app.post('/api/bookings/{rid}/pay')
def pay(rid:str,a:Receipt,req:Request):
    user=identity(req)
    with dbconn() as db:
        row=db.execute('SELECT tool,payload FROM approvals WHERE receipt=? AND user_id=?',
                       (digest(a.receipt),user['id'])).fetchone()
    if not row or row['tool']!='confirm_booking' or json.loads(row['payload']).get('hold_id')!=rid:
        raise HTTPException(403,'Confirmation does not match payment target')
    return commit_action(user,a.receipt)['result']
@app.get('/api/bookings/{rid}/payment-status')
def booking_payment_status(rid:str,req:Request):
    user=identity(req);pid=facility_for_booking(user,rid)
    result=pms_call(user,'GET','/reservations/'+rid+'/payment-status',parking_id=pid)
    if result.get('qr_token'):
        with dbconn() as db:
            db.execute('INSERT OR REPLACE INTO credentials VALUES (?,?,?,?)',
                (digest(result['qr_token']),user['id'],pid,rid))
    return result


@app.post('/api/bookings/{rid}/access-credential/refresh')
def refresh_booking_credential(rid:str,req:Request):
    user=identity(req);pid=facility_for_booking(user,rid)
    result=pms_call(user,'POST','/reservations/'+rid+'/access-credential/refresh',{},parking_id=pid)
    with dbconn() as db:
        db.execute('DELETE FROM credentials WHERE user_id=? AND parking_id=? AND reservation_id=?',
            (user['id'],pid,rid))
        db.execute('INSERT INTO credentials VALUES (?,?,?,?)',
            (digest(result['qr_token']),user['id'],pid,rid))
    return result


@app.post('/api/bookings/{rid}/cancel/review')
def cancel_review(rid:str,req:Request):
    user=identity(req);result=prepare_action(user,'cancel_booking',{'reservation_id':rid})
    return specialist_review(user,'cancel_booking',result)
@app.post('/api/bookings/{rid}/cancel')
def cancel(rid:str,a:Receipt,req:Request):
    user=identity(req)
    with dbconn() as db:row=db.execute('SELECT tool,payload FROM approvals WHERE receipt=? AND user_id=?',(digest(a.receipt),user['id'])).fetchone()
    if not row or row['tool']!='cancel_booking' or json.loads(row['payload']).get('reservation_id')!=rid:
        raise HTTPException(403,'Confirmation does not match cancellation target')
    return commit_action(user,a.receipt)['result']
@app.post('/api/assistant')
def assistant(m:AssistantMessage,req:Request):
    user=identity(req)
    from .agent_runtime import run_message
    session_hash=digest(req.cookies.get('parking_session',''))
    with dbconn() as db:
        previous=db.execute('SELECT slots_json FROM conversation_state WHERE session_hash=? AND user_id=?',(session_hash,user['id'])).fetchone()
    # Only schema-validated Supervisor slots are retained; latest explicit user input wins.
    context={**(json.loads(previous['slots_json']) if previous else {}),**m.context}
    result=run_message(dbconn,user,m.text,context,services.plan,prepare_action,recommend=ranked_discovery)
    if result.get('plan') and isinstance(result['plan'].get('slots'),dict):
        from supervisor.models import SlotValues
        slots={**context,**{k:v for k,v in result['plan']['slots'].items() if v is not None and v!='' and v!=[]}}
        try:stored=SlotValues.model_validate(slots).model_dump(exclude_none=True)
        except Exception:stored={k:v for k,v in context.items() if k in SlotValues.model_fields}
        with dbconn() as db:
            db.execute('INSERT INTO conversation_state(session_hash,user_id,slots_json,updated_at) VALUES (?,?,?,?) '
                           'ON CONFLICT(session_hash) DO UPDATE SET user_id=excluded.user_id,'
                           'slots_json=excluded.slots_json,updated_at=excluded.updated_at',
                           (session_hash,user['id'],json.dumps(stored,default=str),int(time.time())))
    return {**result,'mode':services.MODE}
class ChatRequest(BaseModel):
    revision:int|None=Field(default=None,ge=0,strict=True)
    model_config = {'extra':'forbid'}
    text:str=Field(default='',max_length=2000)
    action:Literal['message','share_location','select_facility','select_slot','select_vehicle','pay_booking','discard_pending','new']='message'
    value:str|None=Field(default=None,max_length=160)
    conversation_id:str|None=Field(default=None,pattern=r'^[a-f0-9]{32}$')

@app.get('/api/assistant/chat')
def chat_history(req:Request):
    user=identity(req)
    from .conversation_manager import load,save,view,locked
    sh=digest(req.cookies.get('parking_session',''))
    with locked(sh):
        state=load(dbconn,sh,user['id'])
        save(dbconn,sh,user['id'],state)  # Stable initial conversation across GET and POST.
    return view(state)

@app.get('/api/assistant/agent-progress/{conversation_id}')
def agent_progress(conversation_id:str,req:Request):
    user=identity(req)
    from .agent_platform.gateway import enabled
    from .agent_platform.store import Store
    if not re.fullmatch(r'[a-f0-9]{32}',conversation_id):raise HTTPException(422,'Invalid conversation ID')
    if not enabled():return {'tasks':[]}
    return Store().progress(user['id'],conversation_id)

@app.post('/api/assistant/chat')
def chat_message(m:ChatRequest,req:Request):
    user=identity(req)
    from .conversation_manager import load,process,locked
    sh=digest(req.cookies.get('parking_session',''))
    with locked(sh):
        state=load(dbconn,sh,user['id'])
        if (m.conversation_id and m.conversation_id!=state.conversation_id) or (m.revision is not None and m.revision!=state.revision):
            raise HTTPException(409,'Conversation changed. Refresh your chat before sending.')
        from .model_config import LIVE_MODES
        if m.action == 'message' and m.text.strip() and not state.pending_action:
            from .lara import _PARKING_SEARCH, _explicit_search_goal, booking_intent, conversational_turn
            if (services.MODE in LIVE_MODES or state.search_goal or booking_intent(m.text)
                or (_PARKING_SEARCH.search(m.text) and _explicit_search_goal(m.text))):
                return conversational_turn(sys.modules[__name__], user, sh, state, m.text)
        return process(dbconn,user,sh,m.text,m.action,m.value,prepare_action,account_pms_call)

@app.post('/api/assistant/chat/confirm')
def chat_confirmation(a:Receipt,req:Request):
    user=identity(req)
    from .conversation_manager import load,locked,after_confirmation
    sh=digest(req.cookies.get('parking_session',''))
    with locked(sh):
        state=load(dbconn,sh,user['id'])
        row=None
        with dbconn() as db:
            row=db.execute('SELECT tool FROM approvals WHERE receipt=? AND user_id=? AND state=?',
                           (digest(a.receipt),user['id'],'READY')).fetchone()
        if not row or row['tool']!=state.pending_action or digest(a.receipt)!=state.pending_receipt_hash:
            raise HTTPException(409,'No matching confirmed action in this conversation')
        outcome=commit_action(user,a.receipt,session=sh)
        answer=after_confirmation(dbconn,user,sh,outcome['tool'],outcome['result'])
        answer['verified_result']=outcome['result']
        return answer

@app.post('/api/assistant/chat/reject')
def chat_reject(a:Receipt,req:Request):
    user=identity(req)
    from .conversation_manager import load,save,locked,view,append
    sh=digest(req.cookies.get('parking_session',''))
    with locked(sh):
        state=load(dbconn,sh,user['id'])
        if state.pending_receipt_hash!=digest(a.receipt) or not state.pending_action:
            raise HTTPException(409,'No matching pending action')
        with dbconn() as db:
            db.execute('UPDATE approvals SET state=? WHERE receipt=? AND user_id=? AND state=?',
                       ('REJECTED',digest(a.receipt),user['id'],'READY'))
        state.pending_receipt_hash=None;state.pending_action=None
        state.status='SLOTS_AVAILABLE' if state.available_slots else 'COLLECTING_INFORMATION'
        message='No action was taken. You can select a different slot or continue the conversation.'
        append(state,'assistant',message);save(dbconn,sh,user['id'],state)
        return view(state,message)

@app.delete('/api/assistant/context')
def clear_assistant_context(req:Request):
    user=identity(req)
    with dbconn() as db:
        db.execute('DELETE FROM conversation_state WHERE session_hash=? AND user_id=?',(digest(req.cookies.get('parking_session','')),user['id']))
    return {'cleared':True}

@app.post('/api/assistant/execute')
def assistant_execute(a:Receipt,req:Request):return commit_action(identity(req),a.receipt)
class QrRequest(BaseModel):
    qr_token:str=Field(min_length=20,max_length=512)

@app.post('/api/credentials/qr')
def credential_qr(payload:QrRequest,req:Request):
    user=identity(req)
    with dbconn() as db:
        row=db.execute('SELECT reservation_id,parking_id FROM credentials WHERE user_id=? AND qr_hash=?',
                       (user['id'],digest(payload.qr_token))).fetchone()
    if row is None:raise HTTPException(403,'Unknown or unowned access credential')
    booking=pms_call(user,'GET','/reservations/'+row['reservation_id'],parking_id=row['parking_id'])
    if booking.get('status') not in {'CONFIRMED','IN_SESSION'}:
        raise HTTPException(409,'Credential is not valid for a booked or active session')
    try:
        import io,qrcode
        img=qrcode.make(payload.qr_token)
        buffer=io.BytesIO();img.save(buffer,format='PNG')
        from fastapi.responses import Response
        return Response(buffer.getvalue(),media_type='image/png',headers={'Cache-Control':'no-store'})
    except ImportError:raise HTTPException(503,'QR renderer not installed')

@app.post('/api/gate/{direction}')
def gate(direction:Literal['entry','exit'],s:Scan,req:Request):
    user=identity(req)
    from .access_handoffs import run_customer_gate
    flow=run_customer_gate(dbconn,user,direction,s,digest=digest,gate_routes=GATE_ROUTES,pms_call=account_pms_call)
    result,pid,slot,rid=flow.result,flow.parking_id,flow.slot_code,flow.reservation_id
    if not flow.pac_acknowledged:
        return {**result,'pac_acknowledged':False}
    audit(user['id'],'gate_'+direction,'OPENED',{'parking_id':pid,'gate_id':s.gate_id,'command_id':result.get('gate_command',{}).get('command_id')})
    # Controller-derived observations never authorize entry and do not change the PMS session.
    if slot:
        event_id='verified-'+direction+'-'+rid
        with dbconn() as db:
            db.execute('INSERT OR IGNORE INTO occupancy_observations VALUES (?,?,?,?,?,?,?,?)',
                       (event_id,pid,slot,'PAC_VERIFIED_'+s.gate_id,'OCCUPIED' if direction=='entry' else 'FREE',int(time.time()),int(time.time()),'CONTROLLER_DERIVED'))
    return {**result,'parking_id':pid,'pac_acknowledged':True}

def _local_vehicle_for_reservation(user,pid,rid):
    reservation=pms_call(user,'GET','/reservations/'+rid,parking_id=pid)
    remote=reservation['vehicle_id']
    with dbconn() as db:
        row=db.execute('SELECT local_id FROM remote_vehicles WHERE user_id=? AND parking_id=? AND remote_id=?',
                       (user['id'],pid,remote)).fetchone()
    if not row:raise HTTPException(403,'Vehicle remote mapping missing')
    return row['local_id']

@app.post('/commands/open')
def barrier_bridge(body:dict,req:Request):
    authorization=req.headers.get('Authorization','')
    if len(BRIDGE_SECRET)<32 or not hmac.compare_digest(authorization,'Bearer '+BRIDGE_SECRET):
        raise HTTPException(401,'PMS controller bridge authentication required')
    if set(body)!={'command_id','gate_id','direction'} or not all(isinstance(v,str) for v in body.values()):
        raise HTTPException(422,'Invalid controller command')
    command_id=body['command_id'];gate_id=body['gate_id'];direction=body['direction']
    if len(command_id)>128 or len(command_id)<8:raise HTTPException(422,'Invalid command ID')
    if gate_id not in GATE_ROUTES:raise HTTPException(403,'Unregistered gate')
    parking_id,required_direction=GATE_ROUTES[gate_id]
    if direction!=required_direction:raise HTTPException(403,'Gate direction mismatch')
    # Persist the signed PAC command BEFORE sending it; retry the SAME bytes if outcome uncertain.
    from .pac_bridge import dispatch_pac
    result=dispatch_pac(DB,command_id,parking_id,gate_id,direction)
    audit('device:'+parking_id,'pac_open',str(result.get('acknowledged')),{'command_id':command_id,'gate_id':gate_id})
    return result

@app.get('/api/operator/operations')
def operations(req:Request):
    user=identity(req,'operator');result={'facilities':None,'pms':{},'gates':None,'pac_audit':None,'local_audit':[],'occupancy':None,'pac_commands':[],'errors':[]}
    token=os.getenv('NETWORK_ADMIN_TOKEN','')
    try:
        result['facilities']=services.network_call('GET','/api/v1/admin/facilities',admin=True)
    except HTTPException:result['errors'].append('network_admin')
    for pid in PMS_ROUTES:
        try:
            result['pms'][pid]={'metrics':pms_call(user,'GET','/staff/metrics',parking_id=pid),
                                'payments':pms_call(user,'GET','/staff/payments',parking_id=pid),
                                'gate_commands':pms_call(user,'GET','/staff/gate-commands',parking_id=pid)}
        except HTTPException:result['errors'].append('pms_'+pid)
    try:
        with httpx.Client(timeout=3,follow_redirects=False,trust_env=False) as client:
            result['gates']=client.get('http://127.0.0.1:8003/api/v1/gates').json()
            r=client.get('http://127.0.0.1:8003/api/v1/admin/audit',headers={'X-Admin-Token':os.getenv('PAC_ADMIN_TOKEN','')})
        r.raise_for_status();result['pac_audit']=r.json()
    except (httpx.HTTPError,ValueError):result['errors'].append('pac')
    with dbconn() as db:
        result['local_audit']=[dict(row) for row in db.execute('SELECT * FROM audits ORDER BY id DESC LIMIT 80')]
        result['pac_commands']=[{k:v for k,v in dict(row).items() if k not in {'payload','close_payload'}} for row in db.execute('SELECT * FROM pac_outbox ORDER BY updated_at DESC LIMIT 100')]
    result['occupancy']=operator_occupancy(user)
    return result
@app.post('/api/operator/pac-commands/{command_id}/reconcile')
def reconcile_pac_command(command_id:str,req:Request):
    user=identity(req,'operator')
    if len(command_id)<8 or len(command_id)>128:raise HTTPException(422,'Invalid command ID')
    from .pac_bridge import reconcile_pac
    outcome=reconcile_pac(DB,command_id)
    audit(user['id'],'pac_reconcile','INSPECTED',{'command_id':command_id,'state':outcome['outbox_state']})
    return outcome

@app.get('/api/operator/metrics')
def metrics(req:Request):return operations(req)['pms']
@app.get('/api/operator/audit')
def logs(req:Request):return operations(req)['local_audit']


def operator_occupancy(user):
    now=int(time.time())
    with dbconn() as db:
        readings=[dict(x) for x in db.execute('SELECT * FROM occupancy_observations ORDER BY received_time DESC LIMIT 200')]
    output={'observations':readings,'facilities':{},'conflicts':[],'stale':[],'unknown':[]}
    for pid in PMS_ROUTES:
        try:
            # Authoritative count is sourced only from PMS sessions. Sensors can disagree.
            metrics=pms_call(user,'GET','/staff/metrics',parking_id=pid)
            statuses=metrics['sessions_by_status']
            authoritative_active=int(statuses.get('ACTIVE',0))
            latest={}
            for event in readings:
                if event['parking_id']==pid and event['slot_code'] not in latest:latest[event['slot_code']]=event
            for code,reading in latest.items():
                if reading['observed_state']=='UNKNOWN':output['unknown'].append({'parking_id':pid,'slot_code':code})
                elif now-reading['source_time']>90:output['stale'].append({'parking_id':pid,'slot_code':code})
            issues=[e for e in output['stale']+output['unknown'] if e['parking_id']==pid]
            output['facilities'][pid]={'authoritative_active_sessions':authoritative_active,
                 'latest_sensor_slots':len(latest),'observed_occupied_slots':sum(1 for e in latest.values() if e['observed_state']=='OCCUPIED'),
                 'reconciliation':'INSUFFICIENT_OBSERVATIONS' if not latest else 'REVIEW_REQUIRED' if issues else 'OBSERVATIONS_AVAILABLE',
                 'source':'PMS_SESSIONS_PLUS_SEPARATE_SENSOR_READINGS'}
            for code,reading in latest.items():
                if reading['kind']=='CONTROLLER_DERIVED' and reading['observed_state']=='OCCUPIED' and authoritative_active==0:
                    output['conflicts'].append({'parking_id':pid,'slot_code':code,'reason':'Controller entry observation with no PMS active sessions'})
        except HTTPException:
            output['facilities'][pid]={'reconciliation':'PMS_UNAVAILABLE','authoritative_active_sessions':None}
    return output

@app.post('/api/operator/observations')
def submit_observation(observation:OccupancyObservation,req:Request):
    user=identity(req,'operator')
    now=int(time.time())
    if observation.source_time>now+30 or observation.source_time<now-86400:
        raise HTTPException(422,'Sensor timestamp outside permitted range')
    slots=pms_call(user,'GET','/slots',parking_id=observation.parking_id)
    if observation.slot_code not in {s['slot_code'] for s in slots.get('slots',[])}:
        raise HTTPException(404,'Facility slot not found')
    with dbconn() as db:
        try:
            db.execute('INSERT INTO occupancy_observations VALUES (?,?,?,?,?,?,?,?)',
                  (observation.event_id,observation.parking_id,observation.slot_code,observation.source,observation.observed_state,observation.source_time,now,'SENSOR'))
        except sqlite3.IntegrityError:raise HTTPException(409,'Sensor event already ingested')
    audit(user['id'],'sensor_event','ACCEPTED',{'event_id':observation.event_id,'parking_id':observation.parking_id})
    return {'accepted':True,'event_id':observation.event_id,'authoritative_booking_changed':False}

@app.get('/api/operator/occupancy')
def occupancy_dashboard(req:Request):return operator_occupancy(identity(req,'operator'))

@app.post('/api/operator/gates/{gate_id}/recover')
def recover_gate(gate_id:str,req:Request):
    user=identity(req,'operator')
    if gate_id not in GATE_ROUTES:raise HTTPException(404,'Gate not recognized')
    try:
        r=httpx.post('http://127.0.0.1:8003/api/v1/admin/gates/'+gate_id+'/recover',headers={'X-Admin-Token':os.getenv('PAC_ADMIN_TOKEN','')},timeout=3,trust_env=False)
        content=r.json()
    except (httpx.HTTPError,ValueError):raise HTTPException(503,'PAC recovery service unavailable')
    if r.status_code>=400:raise HTTPException(r.status_code,content.get('detail','Recovery failed'))
    audit(user['id'],'manual_pac_recovery','ACCEPTED',{'gate_id':gate_id,'result':content.get('status')})
    return content

@app.post('/api/operator/access-fallback')
def manual_access_fallback(payload:StaffFallback,req:Request):
    user=identity(req,'operator')
    if GATE_ROUTES.get(payload.gate_id)!=(payload.parking_id,payload.direction):
        raise HTTPException(403,'Manual fallback facility/gate/direction mismatch')
    # PMS staff verification is authoritative; it still delegates controller
    # operation through the signed PAC bridge. A staff note alone opens nothing.
    try:
        result=pms_call(user,'POST','/staff/access-fallback',
              payload.model_dump(exclude={'parking_id'}),parking_id=payload.parking_id)
    except HTTPException:
        audit(user['id'],'staff_access_fallback','DENIED',{'parking_id':payload.parking_id,'gate_id':payload.gate_id})
        raise
    audit(user['id'],'staff_access_fallback','PROCESSED',{'parking_id':payload.parking_id,'gate_id':payload.gate_id})
    return result

# Optional tenant, agent and notifications endpoints are separate from the customer routes.
from .portals_api import router as portal_router
app.include_router(portal_router)
app.include_router(publication.router)
from .support_api import router as support_router
app.include_router(support_router)
from .reporting_api import router as reporting_router
app.include_router(reporting_router)
from .account_api import router as account_router
app.include_router(account_router)
from .agency_onboarding_api import router as agency_onboarding_router
app.include_router(agency_onboarding_router)
from .facility_applications import router as facility_application_router
app.include_router(facility_application_router)
from .admin_accounts_api import router as admin_accounts_router
app.include_router(admin_accounts_router)
from .agency_staff_api import router as agency_staff_router
app.include_router(agency_staff_router)
from .readiness_api import router as readiness_router
app.include_router(readiness_router)


@app.get('/static/parkflow-theme.css',include_in_schema=False)
def parkflow_theme():
    return FileResponse(ROOT/'static'/'parkflow-theme.css',media_type='text/css')

@app.get('/static/parkflow-garage.webp',include_in_schema=False)
def parkflow_hero_art():
    return FileResponse(ROOT/'static'/'parkflow-garage.webp',media_type='image/webp')

from .analytics_api import router as analytics_router
app.include_router(analytics_router)

from .geometry import router as geometry_router
app.include_router(geometry_router)


@app.get('/static/customer-experience.css', include_in_schema=False)
def customer_styles():
    return FileResponse(ROOT/'static'/'customer-experience.css', media_type='text/css')

@app.get('/api/customer/locations')
def customer_locations(req:Request, q:str=''):
    identity(req)
    if len(q)>160:raise HTTPException(422,'Location query is too long')
    locations=[]
    for pid in PMS_ROUTES:
        if not publication.is_public(pid):
            continue
        try:
            f=services.network_call('GET','/api/v1/facilities/'+pid)
        except HTTPException:
            continue
        if q.casefold() in (str(f.get('name',''))+' '+str(f.get('address',''))).casefold():
            location = {k: f[k] for k in ('parking_id', 'name', 'address', 'latitude', 'longitude') if k in f}
            location['demo'] = str(f.get('description') or '').startswith('Seeded Hyderabad demo')
            location['gate_ids'] = {direction.lower(): gate for gate, (facility, direction) in GATE_ROUTES.items()
                                    if facility == pid}
            locations.append(location)
    return {'locations':locations}

@app.get('/static/parking-scene.js', include_in_schema=False)
def parking_scene_script():
    return FileResponse(ROOT/'static'/'parking-scene.js', media_type='text/javascript')

@app.get('/static/vendor/three/{asset}', include_in_schema=False)
def three_asset(asset:str):
    if asset not in {'three.module.js','three.core.js','OrbitControls.js'}:
        raise HTTPException(404,'Unknown asset')
    return FileResponse(ROOT/'static'/'vendor'/'three'/asset,media_type='text/javascript')

@app.get('/api/customer/bookings')
def customer_bookings(req:Request, page:int=1, page_size:int=20):
    """Customer projection. Internal ledger fields stay on the legacy API."""
    if page < 1 or not 1 <= page_size <= 100:
        raise HTTPException(422, 'Invalid booking pagination')
    result=list_owned_bookings(identity(req), page=page, page_size=page_size)
    fields=('reservation_id','reservation_code','parking_id','status','vehicle_plate',
            'vehicle_type','slot_code','start_at','end_at','amount_paid','payment_status')
    names={}
    output=[]
    for raw in result['reservations']:
        pid=raw['parking_id']
        if pid not in names:
            # From the PMS, so a customer keeps seeing the name after a facility is unlisted.
            try:names[pid]=pms_call({'id':raw.get('user_ref') or 'customer','role':'customer'},'GET','/facility',parking_id=pid)
            except HTTPException:names[pid]={}
        item={k:raw.get(k) for k in fields}
        item['facility_name']=names[pid].get('name',pid)
        item['facility_address']=names[pid].get('address')
        item['session']={'status':raw['session'].get('status')} if raw.get('session') else None
        output.append(item)
    return {'reservations':output,'partial_failure_facilities':result['partial_failure_facilities'],
            'pagination':result.get('pagination')}

@app.get('/static/space-specifications.js', include_in_schema=False)
def space_specifications_script():
    return FileResponse(ROOT/'static'/'space-specifications.js',media_type='text/javascript')

from .geocoding import router as geocoding_router
app.include_router(geocoding_router)

from .live_voice import router as live_voice_router
app.include_router(live_voice_router)


@app.get('/static/lara-live.js', include_in_schema=False)
@app.get('/static/lara-microphone.js', include_in_schema=False)
def lara_script(req: Request):
    from fastapi.responses import FileResponse

    name = req.url.path.rsplit('/', 1)[1]
    return FileResponse(Path(__file__).parent / 'static' / name, media_type='text/javascript')


@app.get('/static/product-theme.css', include_in_schema=False)
def product_theme():
    return FileResponse(ROOT / 'static' / 'product-theme.css', media_type='text/css')
