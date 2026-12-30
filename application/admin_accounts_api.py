"""Customer-only administration and privacy-limited security event history."""
from contextlib import closing
import json
import time
from typing import Literal

from fastapi import APIRouter, HTTPException, Path, Query, Request
from pydantic import BaseModel, ConfigDict, Field

router = APIRouter()
CUSTOMER_JOIN = "FROM users u LEFT JOIN customer_account_status s ON s.user_id=u.id"
CUSTOMER_FIELDS = """u.id AS user_id, u.email,
       COALESCE(s.status,'ACTIVE') AS status, COALESCE(s.version,0) AS version,
       s.updated_at AS status_updated_at"""
SECURITY_ACTIONS = (
    'customer_account_status', 'account_recovery_issued', 'account_recovery_revoked',
    'password_recovered', 'password_changed', 'profile_email', 'agency_status',
    'agency_scanned_access', 'agency_credential_check', 'agency_manual_access',
    'staff_access_fallback', 'pac_reconcile', 'manual_pac_recovery',
    'agency_gate_recovery', 'platform_operations_export', 'agency_operations_export',
)


def ensure_customer_status_schema(db):
    # Reversible status is stored separately; existing accounts default to active.
    db.execute("""CREATE TABLE IF NOT EXISTS customer_account_status (
        user_id TEXT PRIMARY KEY REFERENCES users(id),
        status TEXT NOT NULL CHECK(status IN ('ACTIVE','SUSPENDED')),
        version INTEGER NOT NULL CHECK(version>=1),
        updated_at INTEGER NOT NULL)""")


def core():
    from . import main
    return main


def _like(value):
    return value.replace('!', '!!').replace('%', '!%').replace('_', '!_')


@router.get('/api/admin/customers')
def customer_directory(
    req: Request, q: str = Query(default='', max_length=254),
    status: Literal['ACTIVE', 'SUSPENDED'] | None = None,
    offset: int = Query(default=0, ge=0, le=1000000),
    limit: int = Query(default=30, ge=1, le=100),
):
    m = core()
    m.identity(req, 'operator')
    clauses = ["u.role='customer'"]
    params = []
    if q.strip():
        term = _like(q.strip().lower()) + '%'
        clauses.append("(lower(u.email) LIKE ? ESCAPE '!' OR lower(u.id) LIKE ? ESCAPE '!')")
        params.extend([term, term])
    if status:
        clauses.append("COALESCE(s.status,'ACTIVE')=?")
        params.append(status)
    with closing(m.dbconn()) as db:
        rows = db.execute(f"""SELECT {CUSTOMER_FIELDS} {CUSTOMER_JOIN}
            WHERE {' AND '.join(clauses)} ORDER BY lower(u.email),u.id LIMIT ? OFFSET ?""",
            (*params, limit + 1, offset)).fetchall()
    return {'customers': [dict(row) for row in rows[:limit]],
            'next_offset': offset + limit if len(rows) > limit else None}


class StatusUpdate(BaseModel):
    model_config = ConfigDict(extra='forbid')
    status: Literal['ACTIVE', 'SUSPENDED']
    expected_version: int = Field(ge=0, strict=True)
    reason_code: Literal['ACCOUNT_SECURITY', 'POLICY_VIOLATION', 'CUSTOMER_REQUEST',
                         'ADMIN_CORRECTION']


@router.patch('/api/admin/customers/{user_id}/status')
def set_customer_status(req: Request, body: StatusUpdate,
                        user_id: str = Path(min_length=1, max_length=128)):
    m = core()
    actor = m.identity(req, 'operator')
    with closing(m.dbconn()) as db, db:
        db.execute('BEGIN IMMEDIATE')
        row = db.execute(f"""SELECT {CUSTOMER_FIELDS} {CUSTOMER_JOIN}
            WHERE u.id=? AND u.role='customer'""", (user_id,)).fetchone()
        if not row:
            raise HTTPException(404, 'Customer account not found')
        if row['version'] != body.expected_version:
            raise HTTPException(409, 'Account status changed. Reload before updating.')
        if row['status'] == body.status:
            return dict(row)
        now = int(time.time())
        version = row['version'] + 1
        db.execute("""INSERT INTO customer_account_status(user_id,status,version,updated_at) VALUES (?,?,?,?)
            ON CONFLICT(user_id) DO UPDATE SET status=excluded.status,version=excluded.version,updated_at=excluded.updated_at""",
            (user_id, body.status, version, now))
        if body.status == 'SUSPENDED':
            db.execute('DELETE FROM sessions WHERE user_id=?', (user_id,))
            db.execute("UPDATE approvals SET state='REJECTED' WHERE user_id=? AND state='READY'", (user_id,))
        db.execute('INSERT INTO audits(user_id,action,outcome,timestamp,context) VALUES (?,?,?,?,?)',
                   (actor['id'], 'customer_account_status', body.status, now,
                    json.dumps({'customer_id': user_id, 'reason_code': body.reason_code},
                               separators=(',', ':'))))
        return {'user_id': user_id, 'email': row['email'], 'status': body.status,
                'version': version, 'status_updated_at': now}


@router.get('/api/admin/security-events')
def security_events(req: Request,
                    before: int | None = Query(default=None, ge=1),
                    limit: int = Query(default=30, ge=1, le=100)):
    m = core()
    m.identity(req, 'operator')
    placeholders = ','.join('?' for _ in SECURITY_ACTIONS)
    cursor_condition = ' AND id<?' if before is not None else ''
    params = (*SECURITY_ACTIONS, *((before,) if before is not None else ()), limit + 1)
    with closing(m.dbconn()) as db:
        rows = db.execute(f"""SELECT id,action,outcome,timestamp FROM audits
            WHERE action IN ({placeholders}){cursor_condition} ORDER BY id DESC LIMIT ?""",
            params).fetchall()
    # Deliberately omit actor identity and unstructured audit context.
    return {'events': [{'event_id': row['id'], 'action': row['action'],
                        'outcome': row['outcome'], 'timestamp': row['timestamp']} for row in rows[:limit]],
            'next_before': rows[limit-1]['id'] if len(rows) > limit else None}
