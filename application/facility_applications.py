"""Agency facility proposal and local operator approval."""
import os
from typing import Annotated
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, StringConstraints
from scripts.facility_registry import SCHEMA

router = APIRouter()
Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=120)]


class Listing(BaseModel):
    name: Label
    area: Label
    road: Label
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    rate: float = Field(ge=0, le=100000)


def local_gateway():
    from . import main
    if main.WEB_SECURITY.strict or os.getenv('PARKFLOW_HYDERABAD_DEMO') != 'true':
        raise HTTPException(404, 'Local facility onboarding is unavailable')
    return main


def manager_agency(db, user_id):
    rows = db.execute("""
        SELECT s.agency_id FROM agency_staff s
        JOIN agencies a ON a.agency_id=s.agency_id
        WHERE s.user_id=? AND s.role='manager' AND a.status='ACTIVE'
        AND NOT EXISTS (SELECT 1 FROM agency_staff_revocations r
            WHERE r.agency_id=s.agency_id AND r.user_id=s.user_id)
    """, (user_id,)).fetchall()
    if len(rows) != 1:
        raise HTTPException(403, 'One active agency manager assignment is required')
    return rows[0]['agency_id']


class FacilityDraft(Listing):
    city: Label
    postal_code: str = Field(pattern=r'^\d{6}$')
    facility_type: str = Field(min_length=3, max_length=80)
    contact: str = Field(default='', max_length=120)
    instructions: str = Field(default='', max_length=1000)


@router.get('/api/agency/facility-drafts')
def list_drafts(req: Request):
    from scripts.facility_registry import DRAFT_SCHEMA
    from .portals_api import ensure_agency_staff_revocations
    main = local_gateway()
    user = main.identity(req, role='agency')
    with main.dbconn() as db:
        db.execute(DRAFT_SCHEMA)
        ensure_agency_staff_revocations(db)
        agency_id = manager_agency(db, user['id'])
        return {'drafts': [dict(row) for row in db.execute(
            'SELECT * FROM agency_facility_drafts WHERE agency_id=? ORDER BY id DESC', (agency_id,)
        )]}


@router.post('/api/agency/facility-drafts')
def save_draft(body: FacilityDraft, req: Request, draft_id: int | None = None):
    import sqlite3
    from scripts.facility_registry import DRAFT_SCHEMA
    from .portals_api import ensure_agency_staff_revocations
    main = local_gateway()
    user = main.identity(req, role='agency')
    details = body.model_dump_json(include={'city', 'postal_code', 'facility_type', 'contact', 'instructions'})
    values = (body.name, body.area, body.road, body.latitude, body.longitude, body.rate, details)
    try:
        with main.dbconn() as db:
            db.execute(DRAFT_SCHEMA)
            ensure_agency_staff_revocations(db)
            db.execute('BEGIN IMMEDIATE')
            agency_id = manager_agency(db, user['id'])
            if draft_id is None:
                draft_id = db.execute(
                    'INSERT INTO agency_facility_drafts(agency_id,name,area,road,latitude,longitude,rate,details) '
                    'VALUES (?,?,?,?,?,?,?,?)', (agency_id, *values)
                ).lastrowid
            elif not db.execute(
                'UPDATE agency_facility_drafts SET name=?,area=?,road=?,latitude=?,longitude=?,rate=?,details=? '
                'WHERE id=? AND agency_id=? AND parking_id IS NULL', (*values, draft_id, agency_id)
            ).rowcount:
                raise HTTPException(404, 'Editable draft not found')
    except sqlite3.IntegrityError as exc:
        raise HTTPException(409, 'This agency already has a facility with that name and address') from exc
    return {'id': draft_id}


@router.post('/api/agency/facility-drafts/{draft_id}/configure')
def configure_draft(draft_id: int, req: Request):
    import json
    from scripts.facility_registry import DRAFT_SCHEMA
    from .portals_api import ensure_agency_staff_revocations
    from .agency_onboarding_api import _audit
    main = local_gateway()
    user = main.identity(req, role='agency')
    with main.dbconn() as db:
        db.execute(SCHEMA)
        db.execute(DRAFT_SCHEMA)
        ensure_agency_staff_revocations(db)
        db.execute('BEGIN IMMEDIATE')
        agency_id = manager_agency(db, user['id'])
        row = db.execute('SELECT * FROM agency_facility_drafts WHERE id=? AND agency_id=?',
                         (draft_id, agency_id)).fetchone()
        if not row:
            raise HTTPException(404, 'Facility draft not found')
        if row['parking_id']:
            return {'parking_id': row['parking_id']}
        reserved = set(main.PMS_ROUTES)
        reserved.update(x[0] for x in db.execute('SELECT parking_id FROM agency_facilities'))
        reserved.update(x[0] for x in db.execute('SELECT parking_id FROM facility_applications'))
        parking_id = next((pid for n in range(13, 1000) if (pid := f'PARK-{n:03d}') not in reserved), None)
        if not parking_id:
            raise HTTPException(409, 'Local facility capacity has been reached')
        info = json.loads(row['details'])
        address = f"{row['road']}, {row['area']}, {info['city']} {info['postal_code']}"
        if len(address) > 255:
            raise HTTPException(422, 'Shorten the facility address to 255 characters')
        db.execute('UPDATE agency_facility_drafts SET parking_id=? WHERE id=?', (parking_id, draft_id))
        db.execute('INSERT INTO agency_facilities(agency_id,parking_id) VALUES (?,?)', (agency_id, parking_id))
        _audit(db, user['id'], 'agency_facility_created', 'SUCCESS', {'parking_id': parking_id, 'agency_id': agency_id})
    return {'parking_id': parking_id}
