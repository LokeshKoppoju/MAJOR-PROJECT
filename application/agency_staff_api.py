"""Facility-scoped attendant management; revocations preserve tenancy history."""
from contextlib import closing
import secrets
import time

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator

from .agency_onboarding_api import Application, ConfidentialInputRoute, _audit, ParkingID
from .portals_api import agency_user, core, ensure_agency_staff_revocations

router = APIRouter(route_class=ConfidentialInputRoute)


class AttendantCreate(BaseModel):
    model_config = ConfigDict(extra='forbid')

    email: str = Field(min_length=5,max_length=254)
    password: str = Field(min_length=10,max_length=256,repr=False)

    @field_validator('email',mode='before')
    @classmethod
    def normalize_email(cls,value):
        return Application.normalize_email(value)

    @field_validator('email')
    @classmethod
    def validate_email(cls,value):
        return Application.validate_email(value)


class Revocation(BaseModel):
    model_config = ConfigDict(extra='forbid')

    reason: str = Field(min_length=8,max_length=500)

    @field_validator('reason',mode='before')
    @classmethod
    def trim_reason(cls,value):
        return value.strip() if isinstance(value,str) else value


def _agency_for_manager(db,user_id,pid):
    """Recheck current authorization inside the same snapshot as the action."""
    row=db.execute('''SELECT s.agency_id FROM agency_staff s
        JOIN agencies a ON a.agency_id=s.agency_id AND a.status='ACTIVE'
        JOIN agency_facilities f ON f.agency_id=s.agency_id AND f.parking_id=?
        WHERE s.user_id=? AND s.role='manager' AND NOT EXISTS (
            SELECT 1 FROM agency_staff_revocations r WHERE r.user_id=s.user_id AND r.agency_id=s.agency_id)
        ''',(pid,user_id)).fetchone()
    if row is None:
        raise HTTPException(403,'Agency facility manager access denied')
    return row['agency_id']


@router.get('/api/agency/facilities/{pid}/staff')
def list_staff(pid:ParkingID,req:Request,limit:int=Query(default=100,ge=1,le=200),
               offset:int=Query(default=0,ge=0,le=100000)):
    user,_=agency_user(req,pid,manager=True)
    with closing(core().dbconn()) as db, db:
        ensure_agency_staff_revocations(db)
        db.execute('BEGIN')
        tenant=_agency_for_manager(db,user['id'],pid)
        rows=db.execute('''SELECT u.id AS user_id,u.email,s.role,
                     CASE WHEN r.user_id IS NULL THEN 'ACTIVE' ELSE 'REVOKED' END AS status
                FROM agency_staff s JOIN users u ON u.id=s.user_id AND u.role='agency'
                LEFT JOIN agency_staff_revocations r ON r.user_id=s.user_id AND r.agency_id=s.agency_id
                WHERE s.agency_id=? ORDER BY u.email LIMIT ? OFFSET ?''',(tenant,limit,offset)).fetchall()
    return {'parking_id':pid,'agency_id':tenant,'staff':[dict(row) for row in rows]}


@router.post('/api/agency/facilities/{pid}/staff',status_code=201)
def create_attendant(pid:ParkingID,body:AttendantCreate,req:Request):
    user,_=agency_user(req,pid,manager=True)
    main=core()
    salt=secrets.token_hex(16)
    hashed=main.pwd(body.password,salt)
    with closing(main.dbconn()) as db, db:
        ensure_agency_staff_revocations(db)
        db.execute('BEGIN IMMEDIATE')
        tenant=_agency_for_manager(db,user['id'],pid)
        if db.execute('SELECT 1 FROM users WHERE email=?',(body.email,)).fetchone():
            raise HTTPException(409,'Choose an unused email address; existing accounts cannot be assigned here')
        uid=secrets.token_hex(16)
        db.execute("INSERT INTO users(id,email,salt,password,role) VALUES (?,?,?,?,'agency')",
                   (uid,body.email,salt,hashed))
        db.execute("INSERT INTO agency_staff(user_id,agency_id,role) VALUES (?,?,'attendant')",(uid,tenant))
        _audit(db,user['id'],'agency_attendant_created','SUCCESS',{'agency_id':tenant,'user_id':uid})
    return {'user_id':uid,'role':'attendant','email':body.email,'status':'ACTIVE'}


@router.post('/api/agency/facilities/{pid}/staff/{staff_id}/revoke')
def revoke_attendant(pid:ParkingID,staff_id:str,body:Revocation,req:Request):
    user,_=agency_user(req,pid,manager=True)
    with closing(core().dbconn()) as db, db:
        ensure_agency_staff_revocations(db)
        db.execute('BEGIN IMMEDIATE')
        tenant=_agency_for_manager(db,user['id'],pid)
        target=db.execute('''SELECT s.role FROM agency_staff s JOIN users u ON u.id=s.user_id AND u.role='agency'
                             WHERE s.user_id=? AND s.agency_id=?''',(staff_id,tenant)).fetchone()
        if target is None:
            raise HTTPException(404,'Agency staff member not found')
        if target['role']!='attendant':
            raise HTTPException(403,'Agency managers may only revoke attendants')
        inserted=db.execute('''INSERT INTO agency_staff_revocations(user_id,agency_id,revoked_at,revoked_by,reason)
                            VALUES (?,?,?,?,?) ON CONFLICT(user_id,agency_id) DO NOTHING''',
                            (staff_id,tenant,int(time.time()),user['id'],body.reason))
        sessions_revoked=0
        if inserted.rowcount:
            # Do not destroy sessions used by an independent active assignment.
            # The shared tenant authorization guard rejects this revoked agency.
            alternate=db.execute('''SELECT 1 FROM agency_staff s JOIN agencies a ON a.agency_id=s.agency_id
                JOIN agency_facilities f ON f.agency_id=s.agency_id WHERE s.user_id=? AND s.agency_id<>?
                AND a.status='ACTIVE' AND NOT EXISTS (SELECT 1 FROM agency_staff_revocations r
                   WHERE r.user_id=s.user_id AND r.agency_id=s.agency_id) LIMIT 1''',(staff_id,tenant)).fetchone()
            if not alternate:
                sessions_revoked=db.execute('DELETE FROM sessions WHERE user_id=?',(staff_id,)).rowcount
            _audit(db,user['id'],'agency_attendant_revoked','SUCCESS',
                   {'agency_id':tenant,'user_id':staff_id,'reason':body.reason,'sessions_revoked':sessions_revoked})
    return {'user_id':staff_id,'status':'REVOKED','idempotent':not bool(inserted.rowcount)}
