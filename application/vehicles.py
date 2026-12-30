"""Platform-level vehicle ownership and cross-facility booking claims.

Vehicles belong to the ParkFlow account, not to any facility. Each PMS keeps a
copy only for the vehicles that book there (see main.own_vehicle).

A PMS can only see its own bookings, so the gateway takes a claim on
(plate, interval) before asking a PMS to hold a bay. The claim is only a lock:
whether it still blocks is decided by the live PMS reservation.
"""
from __future__ import annotations

import datetime as dt
import secrets
import sqlite3
import time
from contextlib import closing

from fastapi import HTTPException

LIVE_STATUSES = {"HELD", "CONFIRMED", "REASSIGNMENT_PENDING"}
VEHICLE_TYPES = {"CAR", "MOTORCYCLE", "SUV", "VAN", "TRUCK"}
# A claim whose hold outcome is unknown is kept until the PMS hold must have expired.
UNRESOLVED_SECONDS = 360
OVERLAP = "This vehicle already has a booking that overlaps this time."

_DDL = """
CREATE TABLE IF NOT EXISTS platform_vehicles (
    vehicle_id TEXT PRIMARY KEY, user_id TEXT NOT NULL, plate_number TEXT NOT NULL,
    vehicle_type TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1, created_at INTEGER NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS platform_vehicle_plate ON platform_vehicles(plate_number) WHERE active=1;
CREATE TABLE IF NOT EXISTS platform_vehicle_imports (user_id TEXT PRIMARY KEY, imported_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS vehicle_claims (
    claim_id TEXT PRIMARY KEY, plate TEXT NOT NULL, user_id TEXT NOT NULL, parking_id TEXT NOT NULL,
    reservation_id TEXT, slot_code TEXT, start_ts REAL NOT NULL, end_ts REAL NOT NULL,
    created_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS vehicle_claim_window ON vehicle_claims(plate, start_ts, end_ts);
CREATE TABLE IF NOT EXISTS vehicle_claim_backfills (plate TEXT PRIMARY KEY, completed_at INTEGER NOT NULL);
"""


def core():
    from . import main

    return main


def connect():
    db = core().dbconn()
    db.executescript(_DDL)
    return db


def normalize_plate(value):
    plate = "".join(ch for ch in str(value).upper().strip() if ch.isalnum())
    if not 4 <= len(plate) <= 20:
        raise HTTPException(422, "Vehicle plate must contain 4–20 letters/digits")
    return plate


def _type(value):
    kind = str(value).strip().upper()
    if kind not in VEHICLE_TYPES:
        raise HTTPException(422, "Unsupported vehicle_type")
    return kind


def _public(row):
    return {"vehicle_id": row["vehicle_id"], "plate_number": row["plate_number"],
            "vehicle_type": row["vehicle_type"], "active": bool(row["active"])}


def _import_legacy(user):
    """One-time copy of vehicles that older versions stored in PARK-001."""
    with closing(connect()) as db:
        if db.execute("SELECT 1 FROM platform_vehicle_imports WHERE user_id=?", (user["id"],)).fetchone():
            return
    main = core()
    rows = []
    if "PARK-001" in main.PMS_ROUTES:
        try:
            rows = main.pms_call(user, "GET", "/vehicles", parking_id="PARK-001").get("vehicles", [])
        except HTTPException:
            return  # try again on a later request; never block new vehicles on one facility
    with closing(connect()) as db:
        db.execute("BEGIN IMMEDIATE")
        for item in rows:
            added = db.execute(
                "INSERT OR IGNORE INTO platform_vehicles VALUES (?,?,?,?,1,?)",
                (item["vehicle_id"], user["id"], item["plate_number"], item["vehicle_type"], int(time.time())))
            if added.rowcount and "remote_vehicles" in {
                    r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}:
                db.execute("INSERT OR IGNORE INTO remote_vehicles VALUES (?,?,?,?)",
                           (user["id"], item["vehicle_id"], "PARK-001", item["vehicle_id"]))
        db.execute("INSERT OR IGNORE INTO platform_vehicle_imports VALUES (?,?)", (user["id"], int(time.time())))
        db.execute("COMMIT")


def list_for(user):
    _import_legacy(user)
    with closing(connect()) as db:
        return [_public(row) for row in db.execute(
            "SELECT * FROM platform_vehicles WHERE user_id=? AND active=1 ORDER BY created_at, rowid",
            (user["id"],))]


def owned(user, vehicle_id):
    item = next((v for v in list_for(user) if v["vehicle_id"] == vehicle_id), None)
    if not item:
        raise HTTPException(403, "Vehicle does not belong to this account")
    return item


def register(user, plate_number, vehicle_type):
    plate, kind = normalize_plate(plate_number), _type(vehicle_type)
    _import_legacy(user)
    with closing(connect()) as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM platform_vehicles WHERE plate_number=? AND active=1", (plate,)).fetchone()
        if row:
            db.execute("ROLLBACK")
            if row["user_id"] != user["id"]:
                raise HTTPException(409, "This vehicle plate is already registered to another user")
            if row["vehicle_type"] != kind:
                raise HTTPException(409, "This plate is already registered with a different vehicle type")
            return _public(row)
        vehicle_id = secrets.token_hex(16)
        db.execute("INSERT INTO platform_vehicles VALUES (?,?,?,?,1,?)",
                   (vehicle_id, user["id"], plate, kind, int(time.time())))
        db.execute("COMMIT")
    return {"vehicle_id": vehicle_id, "plate_number": plate, "vehicle_type": kind, "active": True}


def update(user, vehicle_id, plate_number, vehicle_type):
    plate, kind = normalize_plate(plate_number), _type(vehicle_type)
    with closing(connect()) as db:
        try:
            db.execute("UPDATE platform_vehicles SET plate_number=?, vehicle_type=? "
                       "WHERE vehicle_id=? AND user_id=? AND active=1", (plate, kind, vehicle_id, user["id"]))
        except sqlite3.IntegrityError:
            raise HTTPException(409, "This vehicle plate is already registered to another vehicle")
    return {"vehicle_id": vehicle_id, "plate_number": plate, "vehicle_type": kind, "active": True}


def ensure_plate_free(user, vehicle_id, plate_number):
    plate = normalize_plate(plate_number)
    with closing(connect()) as db:
        if db.execute("SELECT 1 FROM platform_vehicles WHERE plate_number=? AND active=1 AND vehicle_id!=?",
                      (plate, vehicle_id)).fetchone():
            raise HTTPException(409, "This vehicle plate is already registered to another vehicle")


def deactivate(user, vehicle_id):
    with closing(connect()) as db:
        db.execute("UPDATE platform_vehicles SET active=0 WHERE vehicle_id=? AND user_id=?",
                   (vehicle_id, user["id"]))
    return {"vehicle_id": vehicle_id, "active": False}


# Cross-facility claims ------------------------------------------------------

def _ts(value):
    moment = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=dt.timezone.utc)
    return moment.timestamp()


def _is_live(reservation):
    status = reservation.get("status")
    if status not in LIVE_STATUSES:
        return False
    expires = reservation.get("hold_expires_at")
    return not (status == "HELD" and expires and _ts(expires) <= time.time())


def _still_blocks(claim):
    """Ask the owning PMS. An unreachable PMS keeps the claim (fail closed)."""
    main = core()
    actor = {"id": claim["user_id"], "role": "customer"}
    try:
        if claim["reservation_id"]:
            return _is_live(main.pms_call(actor, "GET", "/reservations/" + claim["reservation_id"],
                                          parking_id=claim["parking_id"]))
        rows = main.pms_call(actor, "GET", "/reservations", parking_id=claim["parking_id"])["reservations"]
    except HTTPException as error:
        return error.status_code != 404 or claim["parking_id"] in main.PMS_ROUTES
    for row in rows:
        if row.get("slot_code") == claim["slot_code"] and abs(_ts(row["start_at"]) - claim["start_ts"]) < 1 and _is_live(row):
            return True
    return time.time() - claim["created_at"] < UNRESOLVED_SECONDS


def _overlapping(db, plate, start, end, exclude):
    return [dict(row) for row in db.execute(
        "SELECT * FROM vehicle_claims WHERE plate=? AND start_ts<? AND end_ts>? "
        "AND COALESCE(reservation_id,'')!=?", (plate, end, start, exclude or ""))]


def _backfill(user, plate):
    """Claim bookings made before this version, once per plate."""
    with closing(connect()) as db:
        if db.execute("SELECT 1 FROM vehicle_claim_backfills WHERE plate=?", (plate,)).fetchone():
            return
    found = core().list_owned_bookings(user)
    with closing(connect()) as db:
        db.execute("BEGIN IMMEDIATE")
        for row in found["reservations"]:
            if row.get("vehicle_plate") != plate or not _is_live(row):
                continue
            if db.execute("SELECT 1 FROM vehicle_claims WHERE reservation_id=?", (row["reservation_id"],)).fetchone():
                continue
            db.execute("INSERT INTO vehicle_claims VALUES (?,?,?,?,?,?,?,?,?)",
                       (secrets.token_hex(12), plate, user["id"], row["parking_id"], row["reservation_id"],
                        row.get("slot_code"), _ts(row["start_at"]), _ts(row["end_at"]), time.time()))
        if not found["partial_failure_facilities"]:
            db.execute("INSERT OR IGNORE INTO vehicle_claim_backfills VALUES (?,?)", (plate, int(time.time())))
        db.execute("COMMIT")


def check(user, plate, start_at, end_at, exclude=None):
    """Raise 409 if a live booking overlaps; drop claims whose booking has ended."""
    plate = normalize_plate(plate)
    _backfill(user, plate)
    try:
        start, end = _ts(start_at), _ts(end_at)
    except ValueError:
        raise HTTPException(422, "Invalid booking time")
    with closing(connect()) as db:
        claims = _overlapping(db, plate, start, end, exclude)
    for claim in claims:
        if _still_blocks(claim):
            raise HTTPException(409, OVERLAP)
        with closing(connect()) as db:
            db.execute("DELETE FROM vehicle_claims WHERE claim_id=?", (claim["claim_id"],))
    return plate, start, end


def acquire(user, plate, parking_id, slot_code, start_at, end_at):
    plate, start, end = check(user, plate, start_at, end_at)
    claim_id = secrets.token_hex(12)
    with closing(connect()) as db:
        db.execute("BEGIN IMMEDIATE")  # two facilities cannot both pass this point
        if _overlapping(db, plate, start, end, None):
            db.execute("ROLLBACK")
            raise HTTPException(409, OVERLAP)
        db.execute("INSERT INTO vehicle_claims VALUES (?,?,?,?,NULL,?,?,?,?)",
                   (claim_id, plate, user["id"], parking_id, slot_code, start, end, time.time()))
        db.execute("COMMIT")
    return claim_id


def attach(claim_id, reservation_id):
    with closing(connect()) as db:
        db.execute("UPDATE vehicle_claims SET reservation_id=? WHERE claim_id=?", (reservation_id, claim_id))


def release(claim_id):
    with closing(connect()) as db:
        db.execute("DELETE FROM vehicle_claims WHERE claim_id=?", (claim_id,))


def release_reservation(reservation_id):
    with closing(connect()) as db:
        db.execute("DELETE FROM vehicle_claims WHERE reservation_id=?", (reservation_id,))


def extend(reservation_id, end_at):
    with closing(connect()) as db:
        db.execute("UPDATE vehicle_claims SET end_ts=? WHERE reservation_id=?", (_ts(end_at), reservation_id))
