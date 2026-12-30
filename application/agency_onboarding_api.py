"""Deferred agency onboarding. Applying never grants a role or a facility."""
from __future__ import annotations

from contextlib import closing
import json
import secrets
import time
from typing import Annotated, Literal

from fastapi import APIRouter, Header, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from .portals_api import core

class ConfidentialInputRoute(APIRoute):
    """Do not return the applicant's password in Pydantic error input fields."""
    def get_route_handler(self):
        route = super().get_route_handler()
        async def safe_handler(request):
            try:
                return await route(request)
            except RequestValidationError as exc:
                raise HTTPException(422,'Invalid application, confirmation reference, or review fields') from exc
        return safe_handler


router = APIRouter(route_class=ConfidentialInputRoute)
Receipt = Annotated[str, StringConstraints(pattern=r'^[a-f0-9]{64}$')]
RID = Annotated[str, StringConstraints(pattern=r'^[a-f0-9]{32}$')]
ParkingID = Annotated[str, StringConstraints(pattern=r'^[A-Za-z0-9_-]{3,64}$')]
Status = Literal['PENDING', 'APPROVED', 'REJECTED']

_DDL = """
CREATE TABLE IF NOT EXISTS agency_registration_requests (
    request_id TEXT PRIMARY KEY, receipt_hash TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL, email TEXT NOT NULL, salt TEXT, password_hash TEXT,
    status TEXT NOT NULL CHECK (status IN ('PENDING','APPROVED','REJECTED')),
    created_at INTEGER NOT NULL, reviewed_at INTEGER, reviewer_id TEXT,
    decision_reason TEXT, agency_id TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS agency_registration_open_email
    ON agency_registration_requests(email) WHERE status IN ('PENDING','APPROVED');
CREATE INDEX IF NOT EXISTS agency_registration_status_date
    ON agency_registration_requests(status,created_at);
CREATE TABLE IF NOT EXISTS agency_registration_rate (
    client TEXT NOT NULL, ts INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS agency_registration_rate_time ON agency_registration_rate(ts);
"""


class Application(BaseModel):
    model_config = ConfigDict(extra='forbid')

    name: str = Field(min_length=3, max_length=120)
    email: str = Field(min_length=5, max_length=254)
    password: str = Field(min_length=10, max_length=256, repr=False)
    receipt: Receipt = Field(repr=False)

    @field_validator('name', mode='before')
    @classmethod
    def trim_name(cls, value):
        return value.strip() if isinstance(value, str) else value

    @field_validator('email', mode='before')
    @classmethod
    def normalize_email(cls, value):
        return value.strip().lower() if isinstance(value, str) else value

    @field_validator('email')
    @classmethod
    def validate_email(cls, value):
        import re
        if not re.fullmatch(r'[^\s@]+@[^\s@.]+(?:\.[^\s@.]+)+', value):
            raise ValueError('A contact email address is required')
        return value


class Decision(BaseModel):
    model_config = ConfigDict(extra='forbid')

    decision: Literal['APPROVED', 'REJECTED']
    reason: str = Field(min_length=8, max_length=500)
    facilities: list[ParkingID] = Field(default_factory=list, max_length=30)

    @field_validator('reason', mode='before')
    @classmethod
    def trim_reason(cls, value):
        return value.strip() if isinstance(value, str) else value


class FacilityAssignment(BaseModel):
    model_config = ConfigDict(extra='forbid')
    parking_id: ParkingID


def connect(main):
    db = main.dbconn()
    try:
        db.executescript(_DDL)
    except Exception:
        db.close()
        raise
    return db


def _limit_creation(main, request):
    # Never trust forwarded network headers. A shared reverse-proxy address
    # intentionally gets a shared limit. A separate cap protects scrypt work.
    peer = request.client.host if request.client else 'unknown'
    now = int(time.time())
    client_hash = main.digest(peer)
    with closing(connect(main)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        db.execute('DELETE FROM agency_registration_rate WHERE ts<=?', (now-60,))
        if db.execute('SELECT count(*) FROM agency_registration_rate WHERE client=?', (client_hash,)).fetchone()[0]>=5 or \
                db.execute('SELECT count(*) FROM agency_registration_rate').fetchone()[0]>=50:
            raise HTTPException(429, 'Too many agency applications. Try again later.', headers={'Retry-After': '60'})
        db.execute('INSERT INTO agency_registration_rate(client,ts) VALUES (?,?)', (client_hash,now))


def _audit(db, actor, action, outcome, details):
    db.execute('INSERT INTO audits(user_id,action,outcome,timestamp,context) VALUES (?,?,?,?,?)',
               (actor,action,outcome,int(time.time()),json.dumps(details,separators=(',',':'))))


def _public_ack():
    return {'status':'RECEIVED','message':'If the application can be accepted for review, this reference will show its status.'}


@router.post('/api/agency/registration-requests', status_code=202)
def apply_for_agency(body:Application, req:Request):
    main = core()
    receipt_hash = main.digest(body.receipt)
    now = int(time.time())
    _limit_creation(main, req)
    with closing(connect(main)) as db:
        if db.execute('SELECT 1 FROM agency_registration_requests WHERE receipt_hash=?', (receipt_hash,)).fetchone():
            return _public_ack()
    # Hash outside the write transaction. Only a hash with a unique salt is
    # temporarily retained while the application awaits an operator decision.
    salt = secrets.token_hex(16)
    password_hash = main.pwd(body.password, salt)
    with closing(connect(main)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        if db.execute('SELECT 1 FROM users WHERE email=?', (body.email,)).fetchone():
            return _public_ack()
        request_id = secrets.token_hex(16)
        inserted = db.execute('''INSERT INTO agency_registration_requests
            (request_id,receipt_hash,name,email,salt,password_hash,status,created_at)
            VALUES (?,?,?,?,?,?,'PENDING',?) ON CONFLICT DO NOTHING''',
            (request_id,receipt_hash,body.name,body.email,salt,password_hash,now))
        if inserted.rowcount:
            _audit(db, None, 'agency_registration_requested', 'PENDING', {'request_id':request_id})
    return _public_ack()


@router.get('/api/agency/registration-status')
def agency_registration_status(reference: Annotated[Receipt, Header(alias='X-Agency-Request-Token')]):
    main = core()
    with closing(connect(main)) as db:
        row=db.execute('SELECT status,created_at,reviewed_at,agency_id FROM agency_registration_requests WHERE receipt_hash=?',
                       (main.digest(reference),)).fetchone()
        if not row:
            raise HTTPException(404, 'No application was found for this reference')
        facility_assigned=bool(row['agency_id'] and db.execute('SELECT 1 FROM agency_facilities WHERE agency_id=?',
                                                                (row['agency_id'],)).fetchone())
    return {'status':row['status'],'submitted_at':row['created_at'],'reviewed_at':row['reviewed_at'],
            'facility_assigned':facility_assigned}


@router.get('/api/admin/agency-registration-requests')
def review_queue(req:Request, status:Status='PENDING', limit:int=Query(default=100,ge=1,le=200),
                 offset:int=Query(default=0,ge=0,le=100000)):
    main=core()
    main.identity(req,'operator')
    with closing(connect(main)) as db:
        rows=db.execute('''SELECT request_id,name,email,status,created_at,reviewed_at,agency_id
            FROM agency_registration_requests WHERE status=?
            ORDER BY created_at DESC,request_id DESC LIMIT ? OFFSET ?''',(status,limit,offset)).fetchall()
    return {'requests':[dict(row) for row in rows]}


def _assignment(db, main, agency_id, parking_id):
    if parking_id not in main.PMS_ROUTES:
        raise HTTPException(422, 'Only registered facility adapters may be assigned')
    assigned = db.execute('SELECT agency_id FROM agency_facilities WHERE parking_id=?',(parking_id,)).fetchone()
    if assigned:
        if assigned['agency_id']!=agency_id:
            raise HTTPException(409, 'Facility already assigned to another agency')
        return False
    db.execute('INSERT INTO agency_facilities(agency_id,parking_id) VALUES (?,?)',(agency_id,parking_id))
    return True


@router.patch('/api/admin/agency-registration-requests/{request_id}')
def decide_registration(request_id:RID, body:Decision, req:Request):
    main=core()
    actor=main.identity(req,'operator')
    if len(set(body.facilities))!=len(body.facilities) or (body.decision=='REJECTED' and body.facilities):
        raise HTTPException(422,'Facility assignments must be unique and require approval')
    with closing(connect(main)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        row=db.execute('SELECT * FROM agency_registration_requests WHERE request_id=?',(request_id,)).fetchone()
        if not row:
            raise HTTPException(404,'Agency application not found')
        if row['status']!='PENDING':
            if row['status']!=body.decision:
                raise HTTPException(409,'The application already has a final decision')
            return {'request_id':request_id,'status':row['status'],'agency_id':row['agency_id'],'idempotent':True}
        agency_id=None
        if body.decision=='APPROVED':
            if db.execute('SELECT 1 FROM users WHERE email=?',(row['email'],)).fetchone():
                raise HTTPException(409,'This contact email now belongs to an existing account; no role was changed')
            if not row['salt'] or not row['password_hash']:
                raise HTTPException(409,'Application credentials are no longer available')
            agency_id='agency-'+request_id
            user_id=secrets.token_hex(16)
            db.execute('INSERT INTO agencies(agency_id,name,status) VALUES (?, ?, ?)',(agency_id,row['name'],'ACTIVE'))
            db.execute('INSERT INTO users(id,email,salt,password,role) VALUES (?,?,?,?,?)',
                       (user_id,row['email'],row['salt'],row['password_hash'],'agency'))
            db.execute('INSERT INTO agency_staff(user_id,agency_id,role) VALUES (?,?,?)',(user_id,agency_id,'manager'))
            for parking_id in body.facilities:
                _assignment(db, main, agency_id, parking_id)
        db.execute('''UPDATE agency_registration_requests SET status=?,reviewed_at=?,reviewer_id=?,
            decision_reason=?,agency_id=?,salt=NULL,password_hash=NULL WHERE request_id=?''',
            (body.decision,int(time.time()),actor['id'],body.reason,agency_id,request_id))
        _audit(db, actor['id'], 'agency_registration_reviewed', body.decision,
               {'request_id':request_id,'agency_id':agency_id,'facilities':body.facilities,'reason':body.reason})
    return {'request_id':request_id,'status':body.decision,'agency_id':agency_id,'idempotent':False}


@router.post('/api/admin/agencies/{agency_id}/facility-assignments')
def assign_facility(agency_id:str, body:FacilityAssignment, req:Request):
    main=core()
    actor=main.identity(req,'operator')
    with closing(connect(main)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        agency=db.execute('SELECT status FROM agencies WHERE agency_id=?',(agency_id,)).fetchone()
        if not agency:
            raise HTTPException(404,'Agency not found')
        if agency['status']!='ACTIVE':
            raise HTTPException(409,'Agency must be active before assigning a facility')
        inserted=_assignment(db,main,agency_id,body.parking_id)
        if inserted:
            _audit(db,actor['id'],'agency_facility_assigned','SUCCESS',
                   {'agency_id':agency_id,'parking_id':body.parking_id})
    return {'agency_id':agency_id,'parking_id':body.parking_id,'idempotent':not inserted}


class OwnerRegistration(Application):
    receipt: Receipt = Field(default_factory=lambda: secrets.token_hex(32), exclude=True)
    contact_name: str = Field(min_length=2, max_length=120)
    phone: str = Field(pattern=r'^\+?[0-9]{8,15}$')
    address: str = Field(min_length=5, max_length=250)
    city: str = Field(min_length=2, max_length=100)
    business_details: str = Field(default='', max_length=1000)
    accepted_terms: Literal[True]


@router.post('/api/agency/self-registration', status_code=201)
def register_owner(body: OwnerRegistration, req: Request):
    from .facility_applications import local_gateway

    main = local_gateway()
    _limit_creation(main, req)
    salt = secrets.token_hex(16)
    password_hash = main.pwd(body.password, salt)
    agency_id, user_id = 'agency-' + secrets.token_hex(16), secrets.token_hex(16)
    with closing(connect(main)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS agency_business_profiles (
            agency_id TEXT PRIMARY KEY REFERENCES agencies(agency_id),
            contact_name TEXT NOT NULL, phone TEXT NOT NULL, address TEXT NOT NULL,
            city TEXT NOT NULL, business_details TEXT NOT NULL, terms_accepted_at INTEGER NOT NULL
        )""")
        db.execute('BEGIN IMMEDIATE')
        if db.execute('SELECT 1 FROM users WHERE email=?', (body.email,)).fetchone() or db.execute(
            "SELECT 1 FROM agency_registration_requests WHERE email=? AND status='PENDING'", (body.email,)
        ).fetchone():
            raise HTTPException(409, 'An account or pending registration already uses this email.')
        db.execute("INSERT INTO agencies(agency_id,name,status) VALUES (?,?,'ACTIVE')", (agency_id, body.name))
        db.execute("INSERT INTO users(id,email,salt,password,role) VALUES (?,?,?,?,'agency')",
                   (user_id, body.email, salt, password_hash))
        db.execute("INSERT INTO agency_staff(user_id,agency_id,role) VALUES (?,?,'manager')", (user_id, agency_id))
        db.execute('INSERT INTO agency_business_profiles VALUES (?,?,?,?,?,?,?)',
                   (agency_id, body.contact_name, body.phone, body.address, body.city, body.business_details, int(time.time())))
        _audit(db, user_id, 'agency_owner_registered', 'SUCCESS', {'agency_id': agency_id})
    return {'status': 'REGISTERED', 'contact_verified': False}
