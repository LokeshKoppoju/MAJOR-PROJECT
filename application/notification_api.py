"""User-scoped view of durable gateway and facility notifications."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime
import json
import re
import time

from fastapi import HTTPException

_LOCAL = re.compile(r"[a-f0-9]{24}")
_PMS = re.compile(r"pms:([A-Za-z0-9_-]{3,64}):([1-9][0-9]{0,18})")


def as_epoch(value):
    if not isinstance(value, str):
        raise ValueError("Expected UTC event date")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("Expected timezone-aware event date")
    return int(parsed.timestamp())


def facility_notifications(m, user, pid):
    try:
        data = m.pms_call(user, "GET", "/notifications", parking_id=pid)
        records = data.get("notifications") if isinstance(data, dict) else None
        if not isinstance(records, list):
            return [], False
        rows, valid = [], True
        for row in records[:200]:
            try:
                if (type(row["id"]) is not int or not 0 < row["id"] < 10**19
                    or not isinstance(row["message"], str) or not isinstance(row["event_type"], str)):
                    raise ValueError("Unexpected event shape")
                rows.append({
                    "id": f"pms:{pid}:{row['id']}", "created_at": as_epoch(row["created_at"]),
                    "message": row["message"], "read": bool(row["read_at"]),
                    "event_type": row["event_type"], "parking_id": pid,
                    "reservation_id": row.get("reservation_id"), "source": "facility",
                })
            except (KeyError, TypeError, ValueError, OverflowError):
                valid = False
        return rows, valid
    except HTTPException:
        return [], False


def list_customer_notifications(m, user):
    with closing(m.dbconn()) as db:
        rows = [dict(row) for row in db.execute(
            """SELECT id,created_at,message,read,'gateway' AS source
               FROM local_notifications WHERE user_id=?
               ORDER BY created_at DESC,id DESC LIMIT 60""", (user["id"],),
        )]
    for row in rows:
        row["read"] = bool(row["read"])
    failed = []
    routes = sorted(m.PMS_ROUTES)
    with ThreadPoolExecutor(max_workers=min(len(routes) or 1, 4)) as pool:
        futures = {pid: pool.submit(facility_notifications, m, user, pid) for pid in routes}
        for pid in routes:
            items, fully_available = futures[pid].result()
            rows.extend(items)
            if not fully_available:
                failed.append(pid)
    rows.sort(key=lambda row: (row["created_at"], row["id"]), reverse=True)
    return {"notifications": rows[:60], "partial_failure_facilities": failed}


def acknowledge_customer(m, user, notification_id):
    if _LOCAL.fullmatch(notification_id):
        with closing(m.dbconn()) as db:
            result = db.execute("UPDATE local_notifications SET read=1 WHERE id=? AND user_id=?",
                                (notification_id, user["id"]))
        if not result.rowcount:
            raise HTTPException(404, "Notification not found")
    else:
        reference = _PMS.fullmatch(notification_id)
        if not reference or reference[1] not in m.PMS_ROUTES:
            raise HTTPException(404, "Notification not found")
        m.pms_call(user, "POST", f"/notifications/{reference[2]}/read", parking_id=reference[1])
    return {"id": notification_id, "read": True}


def agency_db(m):
    db = m.dbconn()
    try:
        db.execute("""CREATE TABLE IF NOT EXISTS agency_alert_receipts (
                       agency_id TEXT NOT NULL,user_id TEXT NOT NULL,parking_id TEXT NOT NULL,
                       alert_id INTEGER NOT NULL,alert_created_at TEXT NOT NULL,read_at INTEGER NOT NULL,
                       PRIMARY KEY(agency_id,user_id,parking_id,alert_id,alert_created_at))""")
    except Exception:
        db.close()
        raise
    return db


def facility_alerts(m, user, pid):
    data = m.pms_call(user, "GET", "/staff/alerts", params={"status_filter": "ALL"}, parking_id=pid)
    if not isinstance(data, dict) or not isinstance(data.get("alerts"), list):
        raise HTTPException(502, "Malformed facility alerts response")
    result = []
    for row in data["alerts"][:100]:
        try:
            if type(row["id"]) is not int or not 0 < row["id"] <= 9223372036854775807:
                raise ValueError
            if not all(isinstance(row[k], str) for k in ("event_type", "message", "status", "created_at")):
                raise ValueError
            as_epoch(row["created_at"])
            result.append({k: row[k] for k in ("id", "event_type", "message", "status", "created_at")})
        except (KeyError, TypeError, ValueError, OverflowError):
            raise HTTPException(502, "Malformed facility alert")
    return result


def get_agency_notifications(m, user, agency_id, pid):
    rows = facility_alerts(m, user, pid)
    with closing(agency_db(m)) as db:
        read = {(row["alert_id"], row["alert_created_at"]) for row in db.execute(
            """SELECT alert_id,alert_created_at FROM agency_alert_receipts
               WHERE agency_id=? AND user_id=? AND parking_id=?""", (agency_id, user["id"], pid),
        )}
    for row in rows:
        row["read"] = (row["id"], row["created_at"]) in read
    return {"parking_id": pid, "notifications": rows}


def acknowledge_agency(m, user, agency_id, pid, alert_id):
    row = next((row for row in facility_alerts(m, user, pid) if row["id"] == alert_id), None)
    if not row:
        raise HTTPException(404, "Facility alert not found")
    with closing(agency_db(m)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        # The authoritative assignment may have changed while waiting for PMS.
        current = db.execute(
            """SELECT 1 FROM agency_staff s JOIN agency_facilities f ON f.agency_id=s.agency_id
               JOIN agencies a ON a.agency_id=s.agency_id
               WHERE s.agency_id=? AND s.user_id=? AND f.parking_id=? AND a.status='ACTIVE'""",
            (agency_id, user["id"], pid),
        ).fetchone()
        if not current:
            raise HTTPException(403, "Agency facility access denied")
        now = int(time.time())
        inserted = db.execute(
            """INSERT OR IGNORE INTO agency_alert_receipts
               (agency_id,user_id,parking_id,alert_id,alert_created_at,read_at) VALUES (?,?,?,?,?,?)""",
            (agency_id, user["id"], pid, alert_id, row["created_at"], now),
        )
        if inserted.rowcount == 1:
            db.execute("INSERT INTO audits(user_id,action,outcome,timestamp,context) VALUES (?,?,?,?,?)",
                       (user["id"],"agency_operational_alert_acknowledged","OK",now,
                        json.dumps({"agency_id":agency_id,"parking_id":pid,"alert_id":alert_id})))
    return {"id": alert_id, "read": True}
