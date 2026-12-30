"""Facility-scoped agency APIs and platform-admin API. No broad PMS token is exposed
in the browser; tenant enforcement always happens before forwarding to PMS."""
from __future__ import annotations
import json,time,re,secrets
from typing import Literal
from fastapi import APIRouter,Body,Request,HTTPException,Query
from pydantic import BaseModel,ConfigDict,Field
from . import publication
router=APIRouter()

# Import lazily; main imports this module after registering its own route functions.
def core():
    from . import main
    return main

def ensure_agency_staff_revocations(db):
    db.execute("""CREATE TABLE IF NOT EXISTS agency_staff_revocations (
        user_id TEXT NOT NULL, agency_id TEXT NOT NULL, revoked_at INTEGER NOT NULL,
        revoked_by TEXT NOT NULL, reason TEXT NOT NULL, PRIMARY KEY(user_id,agency_id)
    )""")


def agency_user(request,facility=None,manager=False):
    m=core();u=m.identity(request,role='agency')
    with m.dbconn() as db:
        ensure_agency_staff_revocations(db)
        rows=[dict(x) for x in db.execute('''SELECT s.agency_id,s.role,a.status,f.parking_id FROM agency_staff s
        JOIN agencies a ON a.agency_id=s.agency_id JOIN agency_facilities f ON f.agency_id=s.agency_id
        WHERE s.user_id=? AND NOT EXISTS (SELECT 1 FROM agency_staff_revocations r
            WHERE r.agency_id=s.agency_id AND r.user_id=s.user_id)''',(u['id'],))]
    allowed=[r for r in rows if r['status']=='ACTIVE' and (not manager or r['role']=='manager')]
    if facility is not None and not any(r['parking_id']==facility for r in allowed):
        raise HTTPException(403,'Agency facility access denied')
    if not allowed:raise HTTPException(403,'No active authorised agency assignment')
    return u,allowed

def summary(u,pid,reservation_page=1,reservation_page_size=50):
    m=core()
    return {'parking_id':pid,
            'facility':m.pms_call(u,'GET','/facility',parking_id=pid),
            'slots':m.pms_call(u,'GET','/slots',parking_id=pid),
            'metrics':m.pms_call(u,'GET','/staff/metrics',parking_id=pid),
            'reservations':m.pms_call(u,'GET','/reservations',params={'page':reservation_page,'page_size':reservation_page_size},parking_id=pid),
            'gates':m.pms_call(u,'GET','/staff/gate-commands',parking_id=pid),
            'payments':m.pms_call(u,'GET','/staff/payments',parking_id=pid)}

@router.get('/api/agency/facilities')
def agency_facilities(req:Request):
    u,allowed=agency_user(req);ids=sorted({row['parking_id'] for row in allowed})
    results=[]
    for pid in ids:
        try:results.append({'parking_id':pid,'facility':core().pms_call(u,'GET','/facility',parking_id=pid),
                            'role':next(r['role'] for r in allowed if r['parking_id']==pid)})
        except HTTPException:results.append({'parking_id':pid,'unavailable':True})
    return {'facilities':results}

@router.get('/api/agency/facilities/{pid}/dashboard')
def agency_dashboard(pid:str,req:Request,reservation_page:int=Query(1,ge=1),reservation_page_size:int=Query(50,ge=1,le=200)):
    u,_=agency_user(req,pid)
    result=summary(u,pid,reservation_page,reservation_page_size)
    from .geometry import position_slots
    position_slots(pid,result['slots']['slots'])
    from .agent_runtime import trace_operation
    trace_operation(core().dbconn,u,'facility_operations','read_facility_operations','COMPLETED',{'parking_id':pid})
    return result

class FacilityEdit(BaseModel):
    name:str|None=Field(default=None,min_length=2,max_length=120)
    address:str|None=Field(default=None,min_length=5,max_length=255)
    base_price_per_hour:float|None=Field(default=None,ge=0,le=100000)
    timezone:str|None=Field(default=None,min_length=3,max_length=64)
    operating_hours:dict[str,dict[str,str]]|None=None
    status:str|None=None

@router.patch('/api/agency/facilities/{pid}')
def agency_edit_facility(pid:str,body:FacilityEdit,req:Request):
    u,_=agency_user(req,pid,manager=True)
    values=body.model_dump(exclude_none=True)
    if not values:raise HTTPException(422,'No valid changes supplied')
    if 'status' in values and values['status'] not in {'OPEN','CLOSED','MAINTENANCE'}:
        raise HTTPException(422,'Invalid facility status')
    if values.get('status') == 'OPEN':
        with core().dbconn() as db:
            from scripts.facility_registry import DRAFT_SCHEMA
            db.execute(DRAFT_SCHEMA)
            created = db.execute('SELECT 1 FROM agency_facility_drafts WHERE parking_id=?', (pid,)).fetchone()
        if created:
            slots = core().pms_call(u, 'GET', '/slots', parking_id=pid)['slots']
            if not any(slot['operational_status'] == 'ACTIVE' for slot in slots):
                raise HTTPException(409, 'Add at least one active bay before opening this facility')
    result=core().pms_call(u,'PATCH','/facility',values,parking_id=pid)
    core().audit(u['id'],'agency_facility_edit','OK',{'parking_id':pid,'fields':list(values)})
    publication.record_agency_edit(pid,values)
    publication.sync(pid)
    return result

class SlotEdit(BaseModel):
    floor:str|None=Field(default=None,min_length=1,max_length=40)
    zone:str|None=Field(default=None,min_length=1,max_length=40)
    vehicle_type:str|None=None
    operational_status:str|None=None
    features:list[str]|None=None
    price_per_hour:float|None=Field(default=None,ge=0,le=100000)

@router.patch('/api/agency/facilities/{pid}/slots/{slot_code}')
def agency_slot_edit(pid:str,slot_code:str,body:SlotEdit,req:Request):
    u,_=agency_user(req,pid,manager=True)
    values=body.model_dump(exclude_none=True)
    if not values:raise HTTPException(422,'Invalid slot update')
    if 'operational_status' in values and values['operational_status'] not in {'ACTIVE','INACTIVE','MAINTENANCE'}:
        raise HTTPException(422,'Unsupported slot status')
    result=core().pms_call(u,'PATCH','/slots/'+slot_code,values,parking_id=pid)
    core().audit(u['id'],'agency_slot_edit','OK',{'parking_id':pid,'slot_code':slot_code,'fields':list(values)})
    publication.sync(pid)
    return result

class SlotCreate(BaseModel):
    slot_code:str=Field(min_length=1,max_length=32,pattern=r'^[A-Za-z0-9_-]+$')
    floor:str=Field(default='G',min_length=1,max_length=40)
    zone:str=Field(default='A',min_length=1,max_length=40)
    vehicle_type:str='CAR'
    operational_status:str='ACTIVE'
    features:list[str]=Field(default_factory=list,max_length=10)
    price_per_hour:float|None=Field(default=None,ge=0,le=100000)

@router.post('/api/agency/facilities/{pid}/slots')
def agency_create_slot(pid:str,body:SlotCreate,req:Request):
    u,_=agency_user(req,pid,manager=True)
    if body.operational_status not in {'ACTIVE','INACTIVE','MAINTENANCE'}:
        raise HTTPException(422,'Invalid slot operational status')
    result=core().pms_call(u,'POST','/slots',body.model_dump(),parking_id=pid)
    core().audit(u['id'],'agency_slot_created','SUCCESS',{'parking_id':pid,'slot':body.slot_code})
    publication.sync(pid)
    return result

@router.post('/api/agency/facilities/{pid}/slots/bulk')
def agency_create_slot_batch(pid: str, req: Request, body: list[SlotCreate] = Body(min_length=1, max_length=100)):
    user, _ = agency_user(req, pid, manager=True)
    result = core().pms_call(user, 'POST', '/slots/bulk', [slot.model_dump() for slot in body], parking_id=pid)
    core().audit(user['id'], 'agency_slot_batch_created', 'SUCCESS', {'parking_id': pid, 'count': len(body)})
    publication.sync(pid)
    return result


@router.get('/api/agency/facilities/{pid}/audit')
def agency_audit(pid:str,req:Request):
    u,_=agency_user(req,pid)
    return core().pms_call(u,'GET','/staff/audit-logs',parking_id=pid)

class CredentialCheck(BaseModel):
    qr_token:str=Field(min_length=20,max_length=256)
    observed_plate:str|None=Field(default=None,min_length=4,max_length=24)

class ScannedAgencyAccess(CredentialCheck):
    observed_plate:str=Field(min_length=4,max_length=24)
    gate_id:str=Field(min_length=1,max_length=80)
    direction:Literal['ENTRY','EXIT']

def _recognize_agency_credential(m,user,pid,body):
    with m.dbconn() as db:
        row=db.execute('SELECT reservation_id FROM credentials WHERE parking_id=? AND qr_hash=?',
                       (pid,m.digest(body.qr_token))).fetchone()
    if not row:
        m.audit(user['id'],'agency_credential_check','DENIED',{'parking_id':pid})
        raise HTTPException(403,'Credential is not registered for this facility')
    rid=row['reservation_id']
    reservation=m.pms_call(user,'GET','/reservations/'+rid,parking_id=pid)
    if reservation.get('status') not in {'CONFIRMED','IN_SESSION'}:
        m.audit(user['id'],'agency_credential_check','REVOKED',{'parking_id':pid})
        raise HTTPException(409,'Credential was revoked or booking is not active')
    if reservation.get('payment_status') != 'SUCCEEDED':
        raise HTTPException(409,'Booking does not have a verified successful payment')
    if body.observed_plate is not None:
        observed=''.join(c for c in body.observed_plate.upper() if c.isalnum())
        if not 4<=len(observed)<=20:
            raise HTTPException(422,'Vehicle plate must contain 4–20 letters or digits')
        if observed!=reservation.get('vehicle_plate'):
            m.audit(user['id'],'agency_credential_check','PLATE_MISMATCH',{'parking_id':pid})
            raise HTTPException(403,'Vehicle plate does not match this booking')
    return rid,reservation

@router.post('/api/agency/facilities/{pid}/credential-check')
def agency_credential_check(pid:str,body:CredentialCheck,req:Request):
    user,_=agency_user(req,pid)
    m=core()
    rid,reservation=_recognize_agency_credential(m,user,pid,body)
    m.audit(user['id'],'agency_credential_check','RECOGNIZED',{'parking_id':pid,'reservation_id':rid})
    return {'parking_id':pid,'reservation_id':rid,'slot_code':reservation.get('slot_code'),
            'start_at':reservation.get('start_at'),'end_at':reservation.get('end_at'),
            'reservation_status':reservation['status'],'credential_recognized':True,
            'note':'Read-only recognition. PMS and PAC independently authorize each entry or exit.'}

@router.post('/api/agency/facilities/{pid}/scanned-access')
def agency_scanned_access(pid:str,body:ScannedAgencyAccess,req:Request):
    user,_=agency_user(req,pid)
    m=core()
    if m.GATE_ROUTES.get(body.gate_id)!=(pid,body.direction):
        raise HTTPException(403,'Gate outside facility or wrong direction')
    rid,booking=_recognize_agency_credential(m,user,pid,body)
    # The PMS still validates the original QR, observed plate, arrival/session
    # state and replay under lock, and dispatches via the existing PAC bridge.
    direction=body.direction.lower()
    event={'parking_id':pid,'reservation_id':rid,'gate_id':body.gate_id,'direction':body.direction}
    try:
        result=m.pms_call(user,'POST','/access/'+direction,
                          body.model_dump(exclude={'direction'}),parking_id=pid,device=True)
    except HTTPException as exc:
        m.audit(user['id'],'agency_scanned_access','UNCERTAIN' if exc.status_code>=500 else 'REJECTED',event)
        raise
    gate_result=result.get('gate_command') or {}
    acknowledged=((result.get('barrier_opened') is True and gate_result.get('gate_status')=='OPENED')
                  or (result.get('gate_status')=='OPENED' and not result.get('idempotent_replay')))
    slot=booking.get('slot_code')
    if acknowledged and slot:
        now=int(time.time())
        with m.dbconn() as db:
            db.execute('INSERT OR IGNORE INTO occupancy_observations VALUES (?,?,?,?,?,?,?,?)',
                       (f'verified-{direction}-{rid}',pid,slot,'PAC_VERIFIED_'+body.gate_id,
                        'OCCUPIED' if direction=='entry' else 'FREE',now,now,'CONTROLLER_DERIVED'))
    m.audit(user['id'],'agency_scanned_access','ACKNOWLEDGED' if acknowledged else 'NO_NEW_ACCESS',event)
    from .agent_runtime import trace_operation
    trace_operation(m.dbconn,user,'access' if direction=='entry' else 'exit',
                    'agency_scanned_'+direction,'COMPLETED' if acknowledged else 'REJECTED',
                    {**event,'pac_acknowledged':acknowledged})
    return {**result,'parking_id':pid,'reservation_id':rid,'pac_acknowledged':acknowledged,
            'simulator':True}

class ManualAgencyAccess(BaseModel):
    reservation_id:str=Field(min_length=1,max_length=36)
    observed_plate:str=Field(min_length=4,max_length=24)
    gate_id:str=Field(min_length=4,max_length=80)
    direction:str
    verification_method:str
    verification_reference:str=Field(min_length=2,max_length=255)
    reason:str=Field(min_length=8,max_length=500)

@router.post('/api/agency/facilities/{pid}/verified-manual-access')
def agency_verified_manual_access(pid:str,body:ManualAgencyAccess,req:Request):
    user,_=agency_user(req,pid)
    m=core()
    if body.direction not in {'ENTRY','EXIT'} or body.verification_method not in {'BOOKING_DETAILS','GOVERNMENT_ID','PHONE_OTP','STAFF_SUPERVISOR'}:
        raise HTTPException(422,'Invalid verification policy')
    if m.GATE_ROUTES.get(body.gate_id)!=(pid,body.direction):
        raise HTTPException(403,'Gate outside facility or wrong direction')
    try:
        result=m.pms_call(user,'POST','/staff/access-fallback',body.model_dump(),parking_id=pid)
    except HTTPException:
        m.audit(user['id'],'agency_manual_access','REJECTED',{'parking_id':pid,'gate_id':body.gate_id})
        raise
    m.audit(user['id'],'agency_manual_access','PROCESSED',
            {'parking_id':pid,'gate_id':body.gate_id,'direction':body.direction,'reason':body.reason})
    return result

@router.get('/api/agency/facilities/{pid}/barriers')
def agency_barrier_states(pid:str,req:Request):
    user,_=agency_user(req,pid)
    m=core()
    import httpx
    try:
        r=httpx.get('http://127.0.0.1:8003/api/v1/gates',timeout=3,trust_env=False)
        r.raise_for_status();data=r.json()
    except (httpx.HTTPError,ValueError):raise HTTPException(503,'PAC state unavailable')
    allowed={g for g,(facility,_) in m.GATE_ROUTES.items() if facility==pid}
    if isinstance(data,list):filtered=[g for g in data if isinstance(g,dict) and (g.get('gate_id') or g.get('id')) in allowed]
    elif isinstance(data,dict):
        rows=data.get('gates',[])
        filtered=[g for g in rows if isinstance(g,dict) and (g.get('gate_id') or g.get('id')) in allowed]
    else:raise HTTPException(502,'Invalid PAC gate state')
    return {'parking_id':pid,'barriers':filtered,'simulator':True}

@router.get('/api/agency/facilities/{pid}/reconciliation')
def agency_reconciliation(pid:str,req:Request):
    u,_=agency_user(req,pid)
    m=core()
    with m.dbconn() as db:
        commands=[{'command_id':row['command_id'],'gate_id':json.loads(row['payload']).get('gate_id'),
                   'state':row['state'],'updated_at':row['updated_at']}
            for row in db.execute('SELECT * FROM pac_outbox WHERE parking_id=? ORDER BY updated_at DESC LIMIT 50',(pid,))]
        observations=[dict(row) for row in db.execute('SELECT * FROM occupancy_observations WHERE parking_id=? ORDER BY received_time DESC LIMIT 40',(pid,))]
    return {'parking_id':pid,'commands':commands,'observations':observations,
            'gate_routes':[{'gate_id':gate_id,'direction':direction}
                           for gate_id,(facility,direction) in sorted(m.GATE_ROUTES.items()) if facility==pid]}

class GateReconcile(BaseModel):
    reason:str=Field(min_length=8,max_length=500)

@router.post('/api/agency/facilities/{pid}/gates/{gate_id}/recover')
def agency_recover(pid:str,gate_id:str,body:GateReconcile,req:Request):
    u,_=agency_user(req,pid,manager=True)
    m=core()
    if m.GATE_ROUTES.get(gate_id,(None,None))[0]!=pid:raise HTTPException(403,'Gate outside facility')
    try:
        import httpx
        r=httpx.post('http://127.0.0.1:8003/api/v1/admin/gates/'+gate_id+'/recover',
                 headers={'X-Admin-Token':__import__('os').getenv('PAC_ADMIN_TOKEN','')},timeout=4,trust_env=False)
        data=r.json()
    except (httpx.HTTPError,ValueError):raise HTTPException(503,'PAC unavailable')
    if r.status_code>=400:raise HTTPException(r.status_code,data.get('detail','PAC rejected recovery'))
    m.audit(u['id'],'agency_gate_recovery','ACKNOWLEDGED',{'parking_id':pid,'gate':gate_id,'reason':body.reason})
    return data

@router.get('/api/admin/overview')
def admin_overview(req:Request):
    m=core();u=m.identity(req,'operator')
    with m.dbconn() as db:
        counts={'customers':db.execute("SELECT count(*) FROM users WHERE role='customer'").fetchone()[0],
                'agencies':db.execute('SELECT count(*) FROM agencies').fetchone()[0],
                'agency_staff':db.execute('SELECT count(*) FROM agency_staff').fetchone()[0],
                'active_workflows':db.execute("SELECT count(*) FROM agent_runs WHERE status='RUNNING'").fetchone()[0],
                'failed_workflows':db.execute("SELECT count(*) FROM agent_runs WHERE status='FAILED'").fetchone()[0]}
    result={'counts':counts,'service_health':m.health(),'facility_ids':list(m.PMS_ROUTES),'model_mode':m.services.MODE}
    from .agent_runtime import trace_operation
    trace_operation(m.dbconn,u,'platform_diagnostics','read_platform_health','COMPLETED',{'service_count':len(result['service_health']['services'])})
    return result

@router.get('/api/admin/facility-capacity')
def admin_facility_capacity(req: Request):
    from concurrent.futures import ThreadPoolExecutor

    gateway = core()
    operator = gateway.identity(req, 'operator')

    def read_facility(pid):
        try:
            facility = gateway.pms_call(operator, 'GET', '/facility', parking_id=pid)
            slots = gateway.pms_call(operator, 'GET', '/slots', parking_id=pid)['slots']
        except HTTPException:
            return {'parking_id': pid, 'unavailable': True}
        return {'parking_id': pid, 'name': facility['name'], 'status': facility['status'],
                'capacity': len(slots), 'active_bays': sum(slot['operational_status'] == 'ACTIVE' for slot in slots)}

    with ThreadPoolExecutor(max_workers=8) as workers:
        facilities = list(workers.map(read_facility, gateway.PMS_ROUTES))
    return {'facilities': facilities, 'reported_capacity': sum(row.get('capacity', 0) for row in facilities),
            'complete': all('capacity' in row for row in facilities)}


@router.get('/api/admin/agents')
def admin_agent_registry(req:Request):
    core().identity(req,'operator')
    from .agent_runtime import AGENTS
    return {'agents':[{'id':x.id,'version':x.version,'purpose':x.purpose,'allowed_tools':list(x.tools),'timeout_seconds':x.timeout_seconds,'max_steps':x.max_steps} for x in AGENTS.values()]}

@router.get('/api/admin/agent-runs')
def admin_agent_runs(req:Request,limit:int=Query(default=25,ge=1,le=100)):
    m=core();m.identity(req,'operator')
    with m.dbconn() as db:
        return {'runs':[dict(x) for x in db.execute('SELECT * FROM agent_runs ORDER BY started_at DESC LIMIT ?',(limit,))]}

@router.get('/api/admin/agent-runs/{run_id}')
def admin_agent_trace(run_id:str,req:Request):
    m=core();m.identity(req,'operator')
    with m.dbconn() as db:
        run=db.execute('SELECT * FROM agent_runs WHERE run_id=?',(run_id,)).fetchone()
        if run is None:raise HTTPException(404,'Agent run not found')
        events=[dict(e) for e in db.execute('SELECT id,agent_id,event,status,created_at,details,parent_agent FROM agent_events WHERE run_id=? ORDER BY id',(run_id,))]
    return {'run':dict(run),'events':events}

@router.get('/api/admin/distributed-agents')
def distributed_agents(req:Request):
    core().identity(req,'operator')
    from .agent_platform.gateway import enabled
    from .agent_platform.contracts import REGISTRY
    from .agent_platform.store import Store
    if not enabled():return {'enabled':False,'workers':[],'tasks':[]}
    from .agent_platform.scheduler import metrics
    store=Store()
    return {'enabled':True,'registry':list(REGISTRY),'inference':metrics(store),**store.overview()}

@router.post('/api/admin/worker-check')
def worker_check(req:Request):
    from .agent_platform.gateway import enabled,specialist
    from .agent_platform.store import Store,uid
    from .agent_platform.contracts import REGISTRY
    user=core().identity(req,'operator')
    if not enabled():raise HTTPException(409,'Independent workers disabled')
    def inspect():
        snapshot = Store().health_snapshot(freshness_seconds=15)
        expected = sorted(REGISTRY)
        roles = snapshot['workers_by_role']
        active = sorted(role for role, value in roles.items() if value['status'] == 'ONLINE')
        missing = sorted(set(expected) - set(active))
        states = snapshot['tasks_by_state_15m']
        snapshot.update({
            'expected_worker_roles': expected,
            'active_worker_roles': active,
            'missing_or_stale_roles': missing,
            'queued_tasks': int(states.get('QUEUED', 0)),
            'running_tasks': int(states.get('RUNNING', 0)),
            'failed_or_timed_out_tasks': int(states.get('FAILED', 0)) + int(states.get('TIMED_OUT', 0)),
            'status': 'HEALTHY' if not missing and not (states.get('FAILED', 0) or states.get('TIMED_OUT', 0)) else 'DEGRADED',
        })
        return snapshot
    return specialist(user,uid(),'worker_health',inspect)

@router.get('/api/admin/distributed-agents/{root}')
def distributed_agent_trace(root:str,req:Request):
    core().identity(req,'operator')
    from .agent_platform.gateway import enabled
    from .agent_platform.store import Store
    if not enabled():raise HTTPException(404,'Distributed workers disabled')
    import uuid
    try:root=str(uuid.UUID(root))
    except ValueError:raise HTTPException(422,'Invalid workflow ID') from None
    return {'events':Store().trace(root)}

@router.get('/api/admin/agencies')
def admin_agencies(req:Request):
    m=core();m.identity(req,'operator')
    with m.dbconn() as db:
        profiles = {}
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='agency_business_profiles'").fetchone():
            profiles = {row['agency_id']: dict(row) for row in db.execute('SELECT * FROM agency_business_profiles')}
        agencies = [dict(row) for row in db.execute('SELECT * FROM agencies ORDER BY name')]
        for agency in agencies:
            agency['business'] = profiles.get(agency['agency_id'])
        return {'agencies': agencies,
                'assignments':[dict(x) for x in db.execute('SELECT * FROM agency_facilities ORDER BY agency_id,parking_id')]}

class AgencyCreate(BaseModel):
    agency_id:str=Field(pattern=r'^[A-Za-z0-9_-]{3,64}$')
    name:str=Field(min_length=3,max_length=120)
    facilities:list[str]=Field(min_length=1,max_length=30)

@router.post('/api/admin/agencies')
def admin_create_agency(body:AgencyCreate,req:Request):
    m=core();u=m.identity(req,'operator')
    if len(set(body.facilities))!=len(body.facilities) or any(pid not in m.PMS_ROUTES for pid in body.facilities):
        raise HTTPException(422,'Only registered facility adapters may be assigned')
    with m.dbconn() as db:
        try:
            db.execute('BEGIN IMMEDIATE')
            db.execute('INSERT INTO agencies VALUES (?,?,?)',(body.agency_id,body.name,'ACTIVE'))
            for pid in body.facilities:
                # One facility can belong to one active agency in this prototype.
                existing=db.execute('SELECT agency_id FROM agency_facilities WHERE parking_id=?',(pid,)).fetchone()
                if existing:raise HTTPException(409,'Facility already assigned to an agency')
                db.execute('INSERT INTO agency_facilities VALUES (?,?)',(body.agency_id,pid))
            db.commit()
        except HTTPException:db.rollback();raise
        except __import__('sqlite3').IntegrityError:db.rollback();raise HTTPException(409,'Agency already exists')
    m.audit(u['id'],'create_agency','SUCCESS',{'agency':body.agency_id,'facilities':body.facilities})
    return {'agency_id':body.agency_id,'facilities':body.facilities}

class AgencyStatus(BaseModel):
    status:str
    reason:str=Field(min_length=8,max_length=500)

@router.patch('/api/admin/agencies/{agency_id}/status')
def admin_agency_status(agency_id:str,body:AgencyStatus,req:Request):
    m=core();u=m.identity(req,'operator')
    if body.status not in {'ACTIVE','SUSPENDED'}:raise HTTPException(422,'Invalid status')
    with m.dbconn() as db:
        cursor=db.execute('UPDATE agencies SET status=? WHERE agency_id=?',(body.status,agency_id))
        if not cursor.rowcount:raise HTTPException(404,'Agency not found')
    m.audit(u['id'],'agency_status','SUCCESS',{'agency_id':agency_id,'new_status':body.status,'reason':body.reason})
    with m.dbconn() as db:
        owned=[row[0] for row in db.execute('SELECT parking_id FROM agency_facilities WHERE agency_id=?',(agency_id,))]
    for pid in owned:publication.sync(pid)
    return {'agency_id':agency_id,'status':body.status}

@router.get('/api/admin/audit')
def admin_audit(req:Request):
    m=core();m.identity(req,'operator')
    with m.dbconn() as db:return {'events':[dict(x) for x in db.execute('SELECT * FROM audits ORDER BY id DESC LIMIT 100')]}

@router.get('/api/notifications')
def notifications(req: Request):
    from .notification_api import list_customer_notifications
    m = core()
    return list_customer_notifications(m, m.identity(req))


@router.post('/api/notifications/{notification_id}/read')
def notification_read(notification_id: str, req: Request):
    from .notification_api import acknowledge_customer
    m = core()
    return acknowledge_customer(m, m.identity(req), notification_id)


@router.get('/api/agency/facilities/{pid}/notifications')
def agency_notifications(pid: str, req: Request):
    from .notification_api import get_agency_notifications
    user, assignments = agency_user(req, pid)
    agency_id = next(row['agency_id'] for row in assignments if row['parking_id'] == pid)
    return get_agency_notifications(core(), user, agency_id, pid)


@router.post('/api/agency/facilities/{pid}/notifications/{alert_id}/read')
def agency_notification_read(pid: str, alert_id: int, req: Request):
    from .notification_api import acknowledge_agency
    user, assignments = agency_user(req, pid)
    agency_id = next(row['agency_id'] for row in assignments if row['parking_id'] == pid)
    return acknowledge_agency(core(), user, agency_id, pid, alert_id)


class SpaceSpecification(BaseModel):
    # The authoritative PMS performs the full typed measurement validation.
    dimensions: dict[str,float]
    vehicle_envelopes: dict[str,dict[str,float]] = Field(min_length=1,max_length=5)
    charger: dict | None = None

@router.put('/api/agency/facilities/{pid}/slots/{slot_code}/specification')
def agency_space_specification(pid:str,slot_code:str,body:SpaceSpecification,req:Request):
    user,_=agency_user(req,pid,manager=True)
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,32}',slot_code):raise HTTPException(422,'Invalid slot code')
    if len(json.dumps(body.model_dump()))>6000:raise HTTPException(422,'Specification too large')
    result=core().pms_call(user,'PUT','/slots/'+slot_code+'/specification',body.model_dump(),parking_id=pid)
    core().audit(user['id'],'agency_space_specification','SUCCESS',{'parking_id':pid,'slot_code':slot_code})
    publication.sync(pid)
    return result

class ChargerStatusUpdate(BaseModel):
    status:Literal['AVAILABLE','IN_USE','OFFLINE','UNKNOWN']

@router.patch('/api/agency/facilities/{pid}/slots/{slot_code}/charger-status')
def agency_charger_status(pid:str,slot_code:str,body:ChargerStatusUpdate,req:Request):
    user,_=agency_user(req,pid,manager=True)
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,32}',slot_code):raise HTTPException(422,'Invalid slot code')
    result=core().pms_call(user,'PATCH','/slots/'+slot_code+'/charger-status',body.model_dump(),parking_id=pid)
    core().audit(user['id'],'agency_charger_status','SUCCESS',{'parking_id':pid,'slot_code':slot_code,'status':body.status})
    publication.sync(pid)
    return result

class StructureEntry(BaseModel):
    label:str=Field(min_length=1,max_length=100)
    elevation_m:float|None=Field(default=None,ge=-100,le=1000)

@router.get('/api/agency/facilities/{pid}/structure')
def agency_structure(pid:str,req:Request):
    user,_=agency_user(req,pid)
    return core().pms_call(user,'GET','/facility/structure',parking_id=pid)

@router.put('/api/agency/facilities/{pid}/structure/{kind}/{code}')
def agency_structure_save(pid:str,kind:Literal['floor','zone'],code:str,body:StructureEntry,req:Request,floor:str=''):
    user,_=agency_user(req,pid,manager=True)
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,40}',code):raise HTTPException(422,'Invalid area code')
    return core().pms_call(user,'PUT','/facility/structure/'+kind+'/'+code,body.model_dump(),params={'floor':floor},parking_id=pid)

@router.delete('/api/agency/facilities/{pid}/structure/{kind}/{code}')
def agency_structure_delete(pid:str,kind:Literal['floor','zone'],code:str,req:Request,floor:str=''):
    user,_=agency_user(req,pid,manager=True)
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,40}',code):raise HTTPException(422,'Invalid area code')
    return core().pms_call(user,'DELETE','/facility/structure/'+kind+'/'+code,params={'floor':floor},parking_id=pid)


@router.get('/api/admin/facilities/{pid}/booking-register')
def admin_booking_register(pid: str, req: Request, page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=200)):
    main = core()
    user = main.identity(req, 'operator')
    if pid not in main.PMS_ROUTES:
        raise HTTPException(404, 'Facility not registered')
    result = main.pms_call(user, 'GET', '/reservations', params={'page':page,'page_size':page_size}, parking_id=pid)
    fields = ('reservation_code', 'vehicle_plate', 'slot_code', 'status', 'start_at', 'end_at', 'payment_status')
    return {'reservations': [{k: row.get(k) for k in fields}
                             for row in result.get('reservations', [])],
            'pagination': result.get('pagination')}

class BusinessProfile(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    name: str = Field(min_length=2, max_length=120)
    contact_name: str = Field(min_length=2, max_length=120)
    phone: str = Field(min_length=7, max_length=24, pattern=r'^[+0-9 ()-]+$')
    address: str = Field(min_length=5, max_length=300)
    city: str = Field(min_length=2, max_length=80)
    business_details: str = Field(default='', max_length=1000)


def _managed_agency(req):
    """The caller's own active agency. Works before any facility exists."""
    m = core(); user = m.identity(req, role='agency')
    with m.dbconn() as db:
        ensure_agency_staff_revocations(db)
        row = db.execute("""SELECT a.agency_id,a.name FROM agency_staff s JOIN agencies a ON a.agency_id=s.agency_id
            WHERE s.user_id=? AND s.role='manager' AND a.status='ACTIVE' AND NOT EXISTS (
            SELECT 1 FROM agency_staff_revocations r WHERE r.agency_id=s.agency_id AND r.user_id=s.user_id)""",
            (user['id'],)).fetchone()
    if not row:
        raise HTTPException(403, 'Only an agency manager can manage the business profile')
    return m, user, row


def _profile_table(db):
    db.execute("""CREATE TABLE IF NOT EXISTS agency_business_profiles (
        agency_id TEXT PRIMARY KEY REFERENCES agencies(agency_id),
        contact_name TEXT NOT NULL, phone TEXT NOT NULL, address TEXT NOT NULL,
        city TEXT NOT NULL, business_details TEXT NOT NULL, terms_accepted_at INTEGER NOT NULL)""")


@router.get('/api/agency/profile')
def business_profile(req: Request):
    m, _, agency = _managed_agency(req)
    with m.dbconn() as db:
        _profile_table(db)
        row = db.execute('SELECT contact_name,phone,address,city,business_details FROM agency_business_profiles '
                         'WHERE agency_id=?', (agency['agency_id'],)).fetchone()
    fields = dict.fromkeys(('contact_name', 'phone', 'address', 'city', 'business_details'), '')
    return {'name': agency['name'], **(dict(row) if row else fields)}


@router.patch('/api/agency/profile')
def edit_business_profile(body: BusinessProfile, req: Request):
    m, user, agency = _managed_agency(req)
    with m.dbconn() as db:
        _profile_table(db)
        db.execute('UPDATE agencies SET name=? WHERE agency_id=?', (body.name, agency['agency_id']))
        db.execute("""INSERT INTO agency_business_profiles VALUES (?,?,?,?,?,?,0)
            ON CONFLICT(agency_id) DO UPDATE SET contact_name=excluded.contact_name, phone=excluded.phone,
            address=excluded.address, city=excluded.city, business_details=excluded.business_details""",
            (agency['agency_id'], body.contact_name, body.phone, body.address, body.city, body.business_details))
    m.audit(user['id'], 'agency_profile_edit', 'SUCCESS', {'agency_id': agency['agency_id']})
    return body.model_dump()
