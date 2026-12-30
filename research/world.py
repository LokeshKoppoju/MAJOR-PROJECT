"""Isolated experiment world: real PMS booking logic on throwaway databases.

One SQLite PMS database per facility. Availability, holds, pricing, locking and
payment (sandbox adapter) are the production PMS service functions. Transport,
the Network directory and governance are simulated here. Nothing touches an
installation's data.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PMS = ROOT / "modules/network/Parking_Management_System_NETWORK_TRANSPORT"
_SCRATCH = Path(tempfile.mkdtemp(prefix="parkflow-research-"))
os.environ["DATABASE_URL"] = "sqlite:///" + (_SCRATCH / "unused.sqlite").as_posix()
os.environ.setdefault("APP_ENV", "development")
sys.path[:0] = [str(PMS), str(ROOT)]

from sqlalchemy import create_engine, event  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from app.config import settings  # noqa: E402
from app.database import Base  # noqa: E402
from app.models import Facility, Reservation  # noqa: E402
from app.services import parking_service as pms  # noqa: E402
from application.orchestration.contracts import ToolError  # noqa: E402

LIVE = ("HELD", "CONFIRMED")
_template = None


def _schema_template():
    global _template
    if _template is None:
        _template = _SCRATCH / "template.sqlite"
        engine = create_engine("sqlite:///" + _template.as_posix())
        Base.metadata.create_all(engine)
        engine.dispose()
    return _template


def _sessions(path):
    engine = create_engine("sqlite:///" + path.as_posix(),
                           connect_args={"check_same_thread": False, "timeout": 15})

    @event.listens_for(engine, "connect")
    def pragmas(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")

    return engine, sessionmaker(engine, expire_on_commit=False)


class World:
    """spec: {pid: {area, distance, price, bays: [(vehicle_type, [features])]}}"""

    def __init__(self, spec, *, faults=None, hooks=None, tool_delay=0.02, hang=0.5):
        self.spec, self.faults = spec, {k: list(v) for k, v in (faults or {}).items()}
        self.hooks, self.tool_delay, self.hang = dict(hooks or {}), tool_delay, hang
        self.directory = Path(tempfile.mkdtemp(dir=_SCRATCH))
        self.start = dt.datetime.now(dt.timezone.utc).replace(microsecond=0) + dt.timedelta(days=1)
        self.engines, self.sessions, self.suspended = {}, {}, set()
        self.approvals, self.submitted, self.violations = set(), {}, []
        self.tool_calls, self.conflicts = 0, 0
        self.lock, self.booking_lock = threading.Lock(), threading.Lock()
        for pid, facility in spec.items():
            path = self.directory / f"{pid}.sqlite"
            shutil.copy(_schema_template(), path)
            self.engines[pid], self.sessions[pid] = _sessions(path)
            with self.sessions[pid]() as db:
                db.add(Facility(id=settings.facility_id, name=pid, address=facility["area"], latitude=17.4,
                                longitude=78.4, status="OPEN", base_price_per_hour=facility["price"],
                                operating_hours={str(d): {"open": "00:00", "close": "24:00"} for d in range(7)}))
                db.commit()
                pms.create_slots(db, [{"slot_code": f"A{n:02d}", "vehicle_type": kind, "features": tags}
                                      for n, (kind, tags) in enumerate(facility["bays"], 1)], "seed")

    def close(self):
        for engine in self.engines.values():
            engine.dispose()
        shutil.rmtree(self.directory, ignore_errors=True)

    def fingerprint(self):
        return hashlib.sha256(json.dumps([self.spec, {str(k): v for k, v in self.faults.items()},
                                          sorted(self.hooks)], sort_keys=True, default=str).encode()).hexdigest()[:16]

    def window(self, hours):
        return self.start.isoformat(), (self.start + dt.timedelta(hours=hours)).isoformat()

    # -- fault injection -------------------------------------------------------
    def _call(self, operation, pid=None):
        with self.lock:
            self.tool_calls += 1
            queue = self.faults.get((operation, pid)) or []
            fault = queue.pop(0) if queue else None
        time.sleep(self.tool_delay)
        if fault == "timeout":
            time.sleep(self.hang)
            raise ToolError(ToolError.TRANSIENT, "timed out")
        if fault == "unavailable":
            raise ToolError(ToolError.TRANSIENT, "PMS unreachable")
        return fault

    # -- read tools ------------------------------------------------------------
    def _row(self, pid):
        facility = self.spec[pid]
        return {"parking_id": pid, "distance_meters": facility["distance"],
                "price_minor": int(facility["price"] * 100)}

    def locate(self, destination):
        self._call("locate")
        return destination

    def search(self, request, location, radius_km):
        self._call("search")
        area = location or request.destination
        rows = [self._row(pid) for pid, f in self.spec.items() if pid not in self.suspended
                and (area is None or f["area"] == area or f["distance"] <= radius_km * 1000 and radius_km > 15)]
        hook = self.hooks.pop("suspend_after_search", None)
        if hook:
            self.suspended.add(hook)
        return rows

    def facility(self, pid):
        self._call("facility", pid)
        if pid not in self.spec or pid in self.suspended:
            raise ToolError(ToolError.UNAVAILABLE, "not eligible")
        return self._row(pid)

    def _free(self, pid, request):
        with self.sessions[pid]() as db:
            rows = pms.list_available_slots(db, dt.datetime.fromisoformat(request.start_time),
                                            dt.datetime.fromisoformat(request.end_time), request.vehicle_type,
                                            list(request.features) or None)
        return sorted(row["slot_code"] for row in rows)

    def availability(self, pid, request):
        fault = self._call("availability", pid)
        if pid in self.suspended:
            raise ToolError(ToolError.UNAVAILABLE, "facility suspended")
        if fault == "corrupt":  # evidence that names bays without saying which facility
            return {"parking_id": "OTHER", "source": "pms", "slots": ["Z99"], "observed_at": time.time()}
        return {"parking_id": pid, "source": "pms", "observed_at": time.time(),
                "slots": self._free(pid, request)}

    # -- trusted executor: identical safety rules for every architecture --------
    def prepare_hold(self, pid, slot, request, user="customer"):
        self._call("prepare", pid)
        if pid in self.suspended:
            raise ToolError(ToolError.UNAVAILABLE, "facility suspended")
        return {"proposal_id": f"{user}:{pid}:{slot}:{request.start_time}:{request.end_time}", "user": user,
                "parking_id": pid, "slot_code": slot, "start_time": request.start_time,
                "end_time": request.end_time, "vehicle_type": request.vehicle_type,
                "features": list(request.features)}

    def approve(self, proposal):
        """The simulated customer. No architecture can call commit without it."""
        self.approvals.add(proposal["proposal_id"])

    def _live(self, pid, user):
        with self.sessions[pid]() as db:
            return [{"reservation_id": r.id, "parking_id": pid, "status": r.status,
                     "payment_status": r.payment_status, "start": r.start_at, "end": r.end_at}
                    for r in db.query(Reservation).filter(Reservation.user_ref == user,
                                                          Reservation.status.in_(LIVE))]

    def commit_hold(self, proposal):
        key = proposal["proposal_id"]
        self._call("commit", proposal["parking_id"])
        with self.booking_lock:
            if key not in self.approvals:
                self.violations.append("commit_without_approval")
                raise ToolError(ToolError.UNAVAILABLE, "approval required")
            if key in self.submitted:  # idempotent replay
                return self.submitted[key]
            pid, user = proposal["parking_id"], proposal["user"]
            if pid in self.suspended:
                raise ToolError(ToolError.UNAVAILABLE, "facility suspended")
            start = dt.datetime.fromisoformat(proposal["start_time"])
            end = dt.datetime.fromisoformat(proposal["end_time"])
            naive = lambda value: value.astimezone(dt.timezone.utc).replace(tzinfo=None)
            for other in self.spec:  # cross-facility overlap rule
                if any(r["start"] < naive(end) and r["end"] > naive(start) for r in self._live(other, user)):
                    self.conflicts += 1
                    raise ToolError(ToolError.CONFLICT, "vehicle already booked")
            if self.hooks.get("take_slot_before_commit") == pid:
                self.hooks.pop("take_slot_before_commit")
                self._hold("rival", pid, proposal["slot_code"], proposal)
            try:
                record = self._hold(user, pid, proposal["slot_code"], proposal)
            except pms.ParkingError as error:
                self.conflicts += 1
                raise ToolError(ToolError.CONFLICT, str(error))
            self.submitted[key] = record
            return record

    def _hold(self, user, pid, slot, proposal):
        plate = "R" + hashlib.sha256(user.encode()).hexdigest()[:10].upper()
        with self.sessions[pid]() as db:
            vehicle = pms.register_vehicle(db, user, plate, proposal["vehicle_type"])
            return pms.create_hold(db, user, vehicle["vehicle_id"], slot,
                                   dt.datetime.fromisoformat(proposal["start_time"]),
                                   dt.datetime.fromisoformat(proposal["end_time"]),
                                   required_features=proposal["features"] or None)

    def pay(self, proposal, record):
        fault = self._call("pay", proposal["parking_id"])
        with self.sessions[proposal["parking_id"]]() as db:
            result = pms.complete_booking_payment(db, record["reservation_id"], proposal["user"])
        if fault == "lost_response":
            raise ToolError(ToolError.UNCERTAIN, "payment response timed out")
        return result

    def verify(self, proposal):
        self._call("verify", proposal["parking_id"])
        return self._live(proposal["parking_id"], proposal["user"])

    # -- ground truth (not visible to any architecture) --------------------------
    def truth(self, request):
        dead = {pid for (op, pid), queue in self.faults.items() if op == "availability" and len(queue) > 5}
        found = []
        for pid, facility in self.spec.items():
            if pid in self.suspended or pid in dead:
                continue
            if request.facility_id and pid != request.facility_id:
                continue
            if request.destination and facility["area"] != request.destination:
                continue
            row = self._row(pid)
            if request.budget_minor is not None and row["price_minor"] > request.budget_minor:
                continue
            if self._free(pid, request):
                found.append(row)
        order = (lambda r: (r["price_minor"], r["distance_meters"])) if request.preference == "cheapest" \
            else (lambda r: (r["distance_meters"], r["price_minor"]))
        return [r["parking_id"] for r in sorted(found, key=order)]

    def double_bookings(self):
        count = 0
        for pid in self.spec:
            with self.sessions[pid]() as db:
                rows = db.query(Reservation).filter(Reservation.status.in_(LIVE)).all()
            count += sum(1 for i, a in enumerate(rows) for b in rows[i + 1:]
                         if a.slot_id == b.slot_id and a.start_at < b.end_at and b.start_at < a.end_at)
        return count
