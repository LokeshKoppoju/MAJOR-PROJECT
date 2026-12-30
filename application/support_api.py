"""First-party support cases and one verified rating per completed booking."""

from contextlib import closing
from pathlib import Path
import json
import secrets
import time
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

router = APIRouter()
CaseID = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{32}$")]
BookingID = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[A-Za-z0-9_-]{1,80}$")]
Subject = Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=120)]
Message = Annotated[str, StringConstraints(strip_whitespace=True, min_length=10, max_length=2000)]
Note = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
CaseStatus = Literal["OPEN", "IN_PROGRESS", "RESOLVED"]
CaseKind = Literal["FEEDBACK", "COMPLAINT", "RATING"]
_PUBLIC_COLUMNS = (
    "case_id,kind,subject,message,reservation_id,parking_id,rating,status,"
    "customer_reply,version,created_at,updated_at"
)
_TRANSITIONS = {
    "OPEN": {"IN_PROGRESS", "RESOLVED"},
    "IN_PROGRESS": {"OPEN", "RESOLVED"},
    "RESOLVED": {"OPEN"},
}


def core():
    from . import main
    return main


def support_db():
    db = core().dbconn()
    try:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS support_cases (
            case_id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id),
            kind TEXT NOT NULL CHECK(kind IN ('FEEDBACK','COMPLAINT','RATING')),
            subject TEXT NOT NULL, message TEXT NOT NULL, reservation_id TEXT,
            parking_id TEXT, rating INTEGER, status TEXT NOT NULL
              CHECK(status IN ('OPEN','IN_PROGRESS','RESOLVED')),
            customer_reply TEXT, version INTEGER NOT NULL DEFAULT 1,
            created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL,
            CHECK((kind = 'RATING' AND rating IS NOT NULL AND rating BETWEEN 1 AND 5
                   AND reservation_id IS NOT NULL AND parking_id IS NOT NULL)
               OR (kind != 'RATING' AND rating IS NULL)));
        CREATE INDEX IF NOT EXISTS support_cases_by_user
            ON support_cases(user_id, created_at DESC, case_id DESC);
        CREATE INDEX IF NOT EXISTS support_cases_by_kind_status
            ON support_cases(kind, status, created_at DESC, case_id DESC);
        CREATE UNIQUE INDEX IF NOT EXISTS support_one_rating_per_booking
            ON support_cases(user_id, parking_id, reservation_id) WHERE kind = 'RATING';
        """)
    except Exception:
        db.close()
        raise
    return db


def customer_case_summary(user_id: str) -> dict:
    """Aggregate only a customer's own support cases; never return case text."""
    with closing(support_db()) as db:
        rows = db.execute(
            "SELECT status,kind,count(*) AS total FROM support_cases "
            "WHERE user_id=? GROUP BY status,kind", (user_id,)
        ).fetchall()
    by_status = {"OPEN": 0, "IN_PROGRESS": 0, "RESOLVED": 0}
    by_kind = {"COMPLAINT": 0, "FEEDBACK": 0, "RATING": 0}
    total = 0
    for row in rows:
        count = int(row["total"])
        by_status[row["status"]] += count
        by_kind[row["kind"]] += count
        total += count
    return {"count": total, "by_status": by_status, "by_kind": by_kind}


def write_audit(db, actor, action, context):
    db.execute(
        "INSERT INTO audits(user_id,action,outcome,timestamp,context) VALUES (?,?,?,?,?)",
        (actor, action, "OK", int(time.time()), json.dumps(context, separators=(",", ":"))),
    )


class SupportCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: CaseKind
    subject: Subject
    message: Message
    reservation_id: BookingID | None = None
    rating: int | None = Field(default=None, strict=True, ge=1, le=5)

    @model_validator(mode="after")
    def check_rating(self):
        if self.kind == "RATING":
            if self.rating is None or self.reservation_id is None:
                raise ValueError("A rating needs a score and a completed booking")
        elif self.rating is not None:
            raise ValueError("A score is only valid for a parking rating")
        return self


class SupportUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: CaseStatus
    expected_version: int = Field(strict=True, ge=1)
    customer_reply: Note | None = None


def list_cases(db, condition, parameters, limit, offset):
    result = list(db.execute(
        "SELECT " + _PUBLIC_COLUMNS + " FROM support_cases WHERE " + condition +
        " ORDER BY created_at DESC,case_id DESC LIMIT ? OFFSET ?",
        (*parameters, limit + 1, offset),
    ))
    return {
        "cases": [dict(row) for row in result[:limit]],
        "next_offset": offset + limit if len(result) > limit else None,
    }


@router.get("/parkflow-support.js", include_in_schema=False)
def customer_javascript():
    return FileResponse(Path(__file__).parent / "static" / "support.js", media_type="application/javascript")


@router.get("/api/support/cases")
def customer_cases(req: Request, limit: int = Query(30, ge=1, le=100), offset: int = Query(0, ge=0)):
    customer = core().identity(req, role="customer")
    with closing(support_db()) as db:
        return list_cases(db, "user_id=?", (customer["id"],), limit, offset)


@router.post("/api/support/cases", status_code=201)
def create_case(body: SupportCreate, req: Request):
    m = core()
    customer = m.identity(req, role="customer")
    parking_id = None
    if body.reservation_id is not None:
        parking_id = m.facility_for_booking(customer, body.reservation_id)
        if body.kind == "RATING":
            booking = m.pms_call(
                customer, "GET", "/reservations/" + body.reservation_id, parking_id=parking_id
            )
            if booking.get("status") != "COMPLETED":
                raise HTTPException(409, "Only a completed parking booking can be rated")
    now = int(time.time())
    case_id = secrets.token_hex(16)
    status = "RESOLVED" if body.kind == "RATING" else "OPEN"
    with closing(support_db()) as db:
        with db:
            db.execute("BEGIN IMMEDIATE")
            if body.kind == "RATING" and db.execute(
                """SELECT 1 FROM support_cases WHERE user_id=? AND parking_id=?
                   AND reservation_id=? AND kind='RATING'""",
                (customer["id"], parking_id, body.reservation_id),
            ).fetchone():
                raise HTTPException(409, "This booking has already been rated")
            db.execute(
                """INSERT INTO support_cases
                (case_id,user_id,kind,subject,message,reservation_id,parking_id,rating,
                 status,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (case_id, customer["id"], body.kind, body.subject, body.message, body.reservation_id,
                 parking_id, body.rating, status, now, now),
            )
            write_audit(db, customer["id"], "support_case_created", {"case_id": case_id, "kind": body.kind})
            row = db.execute(
                "SELECT " + _PUBLIC_COLUMNS + " FROM support_cases WHERE case_id=?", (case_id,)
            ).fetchone()
    return dict(row)


@router.get("/api/admin/support/cases")
def admin_cases(
    req: Request, kind: CaseKind = "COMPLAINT", status: CaseStatus | None = None,
    limit: int = Query(30, ge=1, le=100), offset: int = Query(0, ge=0),
):
    core().identity(req, role="operator")
    with closing(support_db()) as db:
        if status is not None:
            return list_cases(db, "kind=? AND status=?", (kind, status), limit, offset)
        return list_cases(db, "kind=?", (kind,), limit, offset)


@router.patch("/api/admin/support/cases/{case_id}")
def admin_update(case_id: CaseID, body: SupportUpdate, req: Request):
    operator = core().identity(req, role="operator")
    with closing(support_db()) as db:
        with db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                "SELECT kind,status,version FROM support_cases WHERE case_id=?", (case_id,),
            ).fetchone()
            if existing is None or existing["kind"] == "RATING":
                raise HTTPException(404, "Support case not found")
            if existing["version"] != body.expected_version:
                raise HTTPException(409, "This case was updated. Refresh before trying again")
            old = existing["status"]
            if body.status == old and body.customer_reply is None:
                raise HTTPException(422, "Change status or enter a reply")
            if body.status != old and body.status not in _TRANSITIONS[old]:
                raise HTTPException(409, "Unsupported case status change")
            db.execute(
                """UPDATE support_cases SET status=?,customer_reply=COALESCE(?,customer_reply),
                    version=version+1,updated_at=? WHERE case_id=?""",
                (body.status, body.customer_reply, int(time.time()), case_id),
            )
            write_audit(
                db, operator["id"], "support_case_updated",
                {"case_id": case_id, "previous_status": old, "status": body.status,
                 "reply_updated": body.customer_reply is not None},
            )
            row = db.execute(
                "SELECT " + _PUBLIC_COLUMNS + " FROM support_cases WHERE case_id=?", (case_id,)
            ).fetchone()
    return dict(row)
