"""Facility publication governance and the Network directory projection.

Two separate responsibilities:

* Governance (who may be found and booked) is decided here, from the gateway's
  own records, and enforced by the gateway on every customer path.
* Facility facts come from the PMS and are copied into the Network directory
  together with the governance status. The copy is repeated periodically, so a
  failed push is retried. Vehicle types, features and hours are always taken
  from the PMS. Name, address and location are taken from the PMS for
  agency-created facilities, and otherwise only for fields an agency has edited:
  platform-seeded PMS records can hold placeholder identity values.

Agencies create and configure facilities. Administrators only review them.
"""
from __future__ import annotations

import logging
import os
import sqlite3
import threading
import time
from contextlib import closing

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

router = APIRouter()
logger = logging.getLogger(__name__)

UNAVAILABLE = "This facility is not available for new parking."
SYNC_ACTOR = {"id": "system:directory-sync", "role": "operator"}
VEHICLE_TYPES = ("CAR", "SUV", "MOTORCYCLE", "VAN", "TRUCK")

_DDL = """
CREATE TABLE IF NOT EXISTS facility_publications (
    parking_id TEXT PRIMARY KEY,
    state TEXT NOT NULL CHECK (state IN ('DRAFT','PENDING_REVIEW','APPROVED','REJECTED')),
    suspended INTEGER NOT NULL DEFAULT 0,
    decision_reason TEXT,
    suspension_reason TEXT,
    submitted_at INTEGER, submitted_by TEXT,
    reviewed_at INTEGER, reviewer_id TEXT,
    managed_fields TEXT NOT NULL DEFAULT '',
    updated_at INTEGER NOT NULL
)
"""


def core():
    from . import main

    return main


def connect():
    db = core().dbconn()
    db.execute(_DDL)
    return db


def _tables(db):
    return {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def governance(db, parking_id):
    """Effective governance for one facility.

    A facility an agency created itself starts as DRAFT and is private until an
    administrator approves it. Facilities provisioned by the platform operator
    (seed data, and applications an operator already approved) have no draft
    record and are treated as approved.
    """
    tables = _tables(db)
    row = db.execute("SELECT * FROM facility_publications WHERE parking_id=?", (parking_id,)).fetchone()
    drafted = "agency_facility_drafts" in tables and db.execute(
        "SELECT 1 FROM agency_facility_drafts WHERE parking_id=?", (parking_id,)
    ).fetchone()
    agency_suspended = bool(db.execute(
        "SELECT 1 FROM agency_facilities f JOIN agencies a ON a.agency_id=f.agency_id "
        "WHERE f.parking_id=? AND a.status!='ACTIVE'", (parking_id,)
    ).fetchone())
    state = row["state"] if row else ("DRAFT" if drafted else "APPROVED")
    suspended = bool(row and row["suspended"])
    return {
        "parking_id": parking_id,
        "state": state,
        "suspended": suspended,
        "agency_suspended": agency_suspended,
        "public": state == "APPROVED" and not suspended and not agency_suspended,
        "decision_reason": row["decision_reason"] if row else None,
        "suspension_reason": row["suspension_reason"] if row else None,
    }


def is_public(parking_id):
    with closing(connect()) as db:
        return governance(db, parking_id)["public"]


def require_public(parking_id, status=404):
    if not is_public(parking_id):
        raise HTTPException(status, UNAVAILABLE)


def public_rows(rows):
    """Drop non-public facilities and make seeded demo provenance visible."""
    visible = []
    with closing(connect()) as db:
        for original in rows:
            if not isinstance(original, dict) or not governance(db, original.get("parking_id"))["public"]:
                continue
            row = dict(original)
            description = str(row.get("description") or "")
            row["demo"] = description.startswith("Seeded Hyderabad demo")
            visible.append(row)
    return visible


def network_status(info):
    if info["suspended"] or info["agency_suspended"]:
        return "SUSPENDED"
    return {"APPROVED": "ACTIVE", "DRAFT": "PENDING",
            "PENDING_REVIEW": "PENDING_REVIEW", "REJECTED": "REJECTED"}[info["state"]]


# Facts derived from the PMS -------------------------------------------------

def _fits(space, vehicle):
    return all(space[key] >= vehicle[key] for key in ("length_m", "width_m", "height_m"))


def capabilities(slots):
    """Vehicle types and features backed by at least one ACTIVE bay.

    The rules mirror the PMS compatibility check so the directory never offers
    something the PMS would refuse to book.
    """
    vehicles, features, chargers = set(), set(), []
    for slot in slots:
        if slot.get("operational_status") != "ACTIVE":
            continue
        recorded = slot.get("dimensions_recorded")
        if recorded:
            vehicles.update(kind for kind, envelope in (slot.get("vehicle_envelopes") or {}).items()
                            if _fits(slot["dimensions"], envelope))
        else:
            vehicles.add(slot.get("vehicle_type"))
        tags = set(slot.get("features") or [])
        features.update(tags & {"COVERED", "ACCESSIBLE"})
        if "EV" in tags:
            charger = slot.get("charger")
            if recorded and not charger:
                continue  # measured bay with no charger installed
            chargers.append(charger.get("status", "UNKNOWN") if charger else "UNKNOWN")
    result = [{"code": code, "operational_status": "AVAILABLE"} for code in sorted(features)]
    if chargers:
        status = ("AVAILABLE" if "AVAILABLE" in chargers else
                  "UNKNOWN" if "UNKNOWN" in chargers else "UNAVAILABLE")
        result.append({"code": "EV_CHARGING", "operational_status": status})
    return sorted(vehicles & set(VEHICLE_TYPES)), result


def weekly_hours(configured):
    """Translate PMS hours (missing day means closed) to seven Network rows."""
    rows = []
    for day in range(7):
        entry = (configured or {}).get(str(day))
        opens, closes = (entry or {}).get("open"), (entry or {}).get("close")
        usable = bool(opens and closes) and (closes == "24:00" or closes > opens)
        rows.append({
            "day_of_week": day,
            "opens_at": opens if usable else None,
            "closes_at": ("00:00" if closes == "24:00" else closes) if usable else None,
            "is_closed": not usable,
        })
    return rows


IDENTITY_FIELDS = ("name", "address", "latitude", "longitude", "timezone")


def _identity_fields(db, parking_id):
    """Identity fields for which the PMS value may replace the directory value."""
    if "agency_facility_drafts" in _tables(db) and db.execute(
            "SELECT 1 FROM agency_facility_drafts WHERE parking_id=?", (parking_id,)).fetchone():
        return IDENTITY_FIELDS
    row = db.execute("SELECT managed_fields FROM facility_publications WHERE parking_id=?",
                     (parking_id,)).fetchone()
    edited = set((row["managed_fields"] if row else "").split(","))
    return tuple(field for field in IDENTITY_FIELDS if field in edited)


def record_agency_edit(parking_id, fields):
    """Remember which identity fields the agency now manages, so retries include them."""
    edited = set(fields) & set(IDENTITY_FIELDS)
    if not edited:
        return
    with closing(connect()) as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT managed_fields FROM facility_publications WHERE parking_id=?",
                         (parking_id,)).fetchone()
        edited |= set(filter(None, (row["managed_fields"] if row else "").split(",")))
        _write(db, parking_id, managed_fields=",".join(sorted(edited)))
        db.execute("COMMIT")


def _pms_facts(parking_id):
    main = core()
    facility = main.pms_call(SYNC_ACTOR, "GET", "/facility", parking_id=parking_id)
    slots = main.pms_call(SYNC_ACTOR, "GET", "/slots", parking_id=parking_id)["slots"]
    vehicles, features = capabilities(slots)
    with closing(connect()) as db:
        facts = {key: facility[key] for key in _identity_fields(db, parking_id)}
    facts.update(vehicle_type_codes=vehicles, features=features,
                 operating_hours=weekly_hours(facility.get("operating_hours")))
    return facts


# Projection -----------------------------------------------------------------

_sync_lock = threading.Lock()


def sync_enabled():
    return bool(os.getenv("NETWORK_ADMIN_TOKEN")) and os.getenv("PARKFLOW_DIRECTORY_SYNC", "true") == "true"


def sync(parking_id):
    """Push one facility to the Network. Never raises: returns False to be retried."""
    if not sync_enabled() or parking_id not in core().PMS_ROUTES:
        return False
    with _sync_lock:
        try:
            with closing(connect()) as db:
                body = {"registration_status": network_status(governance(db, parking_id))}
            complete = True
            try:
                body.update(_pms_facts(parking_id))
            except (HTTPException, KeyError, TypeError):
                complete = False  # still publish the status, above all a suspension
            core().services.network_call(
                "PUT", f"/api/v1/admin/facilities/{parking_id}/projection", body, admin=True)
            from . import cache
            cache.delete("parkflow:public-directory:v1")
            return complete
        except (HTTPException, sqlite3.Error) as error:
            logger.warning("Directory sync deferred for %s (%s)", parking_id, type(error).__name__)
            return False


def sync_all():
    return {parking_id: sync(parking_id) for parking_id in list(core().PMS_ROUTES)}


_stop = threading.Event()


def start_background_sync():
    if not sync_enabled():
        return
    _stop.clear()
    interval = max(5, int(os.getenv("PARKFLOW_DIRECTORY_SYNC_SECONDS", "30")))

    def loop():
        while not _stop.is_set():
            try:
                sync_all()
            except Exception:  # keep retrying; the gateway filter still enforces access
                logger.exception("Directory reconciliation failed")
            _stop.wait(interval)

    threading.Thread(target=loop, name="parkflow-directory-sync", daemon=True).start()


def stop_background_sync():
    _stop.set()


# Review workflow ------------------------------------------------------------

def readiness(parking_id):
    """Reasons a facility cannot be published yet. Empty means ready."""
    main = core()
    facility = main.pms_call(SYNC_ACTOR, "GET", "/facility", parking_id=parking_id)
    slots = main.pms_call(SYNC_ACTOR, "GET", "/slots", parking_id=parking_id)["slots"]
    problems = []
    if not capabilities(slots)[0]:
        problems.append("Add at least one active bay.")
    if all(day["is_closed"] for day in weekly_hours(facility.get("operating_hours"))):
        problems.append("Set operating hours for at least one day.")
    return problems


def _write(db, parking_id, **values):
    current = governance(db, parking_id)
    db.execute("INSERT OR IGNORE INTO facility_publications(parking_id,state,updated_at) VALUES (?,?,?)",
               (parking_id, current["state"], int(time.time())))
    values["updated_at"] = int(time.time())
    assignments = ",".join(f"{key}=?" for key in values)  # keys are fixed literals below
    db.execute(f"UPDATE facility_publications SET {assignments} WHERE parking_id=?",
               (*values.values(), parking_id))


def _transition(parking_id, actor_id, action, allowed, values, reason=None):
    with closing(connect()) as db:
        db.execute("BEGIN IMMEDIATE")
        current = governance(db, parking_id)
        if not allowed(current):
            db.execute("ROLLBACK")
            raise HTTPException(409, f"Cannot {action} a facility in its current state")
        _write(db, parking_id, **values)
        db.execute("COMMIT")
        info = governance(db, parking_id)
    core().audit(actor_id, "facility_" + action, "SUCCESS", {"parking_id": parking_id, "reason": reason})
    info["directory_synced"] = sync(parking_id)
    return info


@router.get("/api/agency/facilities/{pid}/publication")
def agency_publication(pid: str, req: Request):
    from .portals_api import agency_user

    agency_user(req, pid)
    with closing(connect()) as db:
        info = governance(db, pid)
    info["missing"] = readiness(pid) if info["state"] in {"DRAFT", "REJECTED"} else []
    return info


@router.post("/api/agency/facilities/{pid}/publication/submit")
def submit_publication(pid: str, req: Request):
    from .portals_api import agency_user

    user, _ = agency_user(req, pid, manager=True)
    problems = readiness(pid)
    if problems:
        raise HTTPException(409, " ".join(problems))
    return _transition(
        pid, user["id"], "submit", lambda now: now["state"] in {"DRAFT", "REJECTED"},
        {"state": "PENDING_REVIEW", "submitted_at": int(time.time()), "submitted_by": user["id"],
         "decision_reason": None})


class Review(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    reason: str = Field(min_length=8, max_length=500)


@router.get("/api/admin/publications")
def admin_publications(req: Request):
    main = core()
    admin = main.identity(req, "operator")
    rows = []
    with closing(connect()) as db:
        for pid in sorted(main.PMS_ROUTES):
            info = governance(db, pid)
            owner = db.execute(
                "SELECT a.name FROM agency_facilities f JOIN agencies a ON a.agency_id=f.agency_id "
                "WHERE f.parking_id=?", (pid,)).fetchone()
            rows.append({**info, "agency": owner["name"] if owner else None})
    for row in rows:
        try:
            facility = main.pms_call(admin, "GET", "/facility", parking_id=row["parking_id"])
            slots = main.pms_call(admin, "GET", "/slots", parking_id=row["parking_id"])["slots"]
        except HTTPException:
            row.update(name=None, unavailable=True)
            continue
        vehicles, features = capabilities(slots)
        row.update(name=facility["name"], address=facility["address"],
                   latitude=facility["latitude"], longitude=facility["longitude"],
                   active_bays=sum(s["operational_status"] == "ACTIVE" for s in slots),
                   vehicle_types=vehicles, features=[f["code"] for f in features])
    return {"facilities": rows}


def _admin_target(req, pid):
    main = core()
    admin = main.identity(req, "operator")
    if pid not in main.PMS_ROUTES:
        raise HTTPException(404, "Facility not registered")
    return admin


@router.post("/api/admin/publications/{pid}/approve")
def approve(pid: str, body: Review, req: Request):
    admin = _admin_target(req, pid)
    problems = readiness(pid)
    if problems:
        raise HTTPException(409, " ".join(problems))
    return _transition(
        pid, admin["id"], "approve", lambda now: now["state"] == "PENDING_REVIEW",
        {"state": "APPROVED", "reviewed_at": int(time.time()), "reviewer_id": admin["id"],
         "decision_reason": body.reason}, body.reason)


@router.post("/api/admin/publications/{pid}/reject")
def reject(pid: str, body: Review, req: Request):
    admin = _admin_target(req, pid)
    return _transition(
        pid, admin["id"], "reject", lambda now: now["state"] == "PENDING_REVIEW",
        {"state": "REJECTED", "reviewed_at": int(time.time()), "reviewer_id": admin["id"],
         "decision_reason": body.reason}, body.reason)


@router.post("/api/admin/publications/{pid}/suspend")
def suspend(pid: str, body: Review, req: Request):
    admin = _admin_target(req, pid)
    return _transition(pid, admin["id"], "suspend", lambda now: not now["suspended"],
                       {"suspended": 1, "suspension_reason": body.reason}, body.reason)


@router.post("/api/admin/publications/{pid}/reinstate")
def reinstate(pid: str, body: Review, req: Request):
    admin = _admin_target(req, pid)
    return _transition(pid, admin["id"], "reinstate", lambda now: now["suspended"],
                       {"suspended": 0, "suspension_reason": None}, body.reason)
