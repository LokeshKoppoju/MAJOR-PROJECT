"""Logged-in, advisory forecasts. No input from a model can update a PMS resource."""

import os, time, json, sqlite3, logging
from datetime import datetime, timedelta, timezone
from fastapi import APIRouter, Request, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from typing import Literal
from modules.ml.inference import current, forecast
from modules.ml.queueing import estimate

router = APIRouter()
logger = logging.getLogger(__name__)


def core():
    from . import main

    return main


def metrics_db():
    db = core().dbconn()
    db.execute("""CREATE TABLE IF NOT EXISTS ml_events(
        site TEXT,task TEXT,bucket INTEGER,version TEXT,status TEXT,latency REAL,
        prediction REAL,target INTEGER,actual REAL,shift INTEGER,features TEXT,
        PRIMARY KEY(site,task,bucket,version))""")
    db.execute("""CREATE TABLE IF NOT EXISTS ml_observations(
        site TEXT, task TEXT, bucket INTEGER, epoch INTEGER, observed TEXT,
        level REAL, capacity INTEGER, PRIMARY KEY(site,task,bucket))""")
    return db


def collect(row, at, pct):
    # Facility-level gauges only. Missing dates are never backfilled with zeroes.
    now = int(at.timestamp())
    pid = row["facility"]
    records = [
        (pid, "occupancy", now // 1800, now, at.isoformat(), pct, row["capacity"])
    ]
    end = at.replace(hour=0, minute=0, second=0, microsecond=0)
    with metrics_db() as db:
        for offset, count in enumerate(reversed(row["daily"]), 1):
            if count is None:
                continue
            day = end - timedelta(days=offset)
            records.append(
                (
                    pid,
                    "demand",
                    day.date().toordinal(),
                    int(day.timestamp()),
                    day.isoformat(),
                    count,
                    None,
                )
            )
            target = int((day + timedelta(days=1)).timestamp())
            db.execute(
                "UPDATE ml_events SET actual=? WHERE site=? AND task='demand' AND actual IS NULL AND target BETWEEN ? AND ?",
                (count, pid, target - 7200, target + 7200),
            )
        db.executemany(
            "INSERT OR REPLACE INTO ml_observations VALUES (?,?,?,?,?,?,?)", records
        )
        db.execute("DELETE FROM ml_observations WHERE epoch<?", (now - 730 * 86400,))


def log_prediction(pid, task, status, started, result, actual, at):
    now = int(at.timestamp())
    with metrics_db() as db:
        # Once per facility and 30-minute bin. Match only temporally aligned observations.
        if actual is not None:
            db.execute(
                "UPDATE ml_events SET actual=? WHERE site=? AND task=? AND actual IS NULL AND target BETWEEN ? AND ?",
                (actual, pid, task, now - 180, now + 180),
            )
        db.execute(
            """INSERT OR REPLACE INTO ml_events VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (
                pid,
                task,
                now // 1800,
                result.get("version", "-"),
                status,
                round(1000 * (time.monotonic() - started), 3),
                result.get("value"),
                int(datetime.fromisoformat(result["target_at"]).timestamp())
                if result
                else None,
                None,
                int(result.get("input_shift", False)),
                json.dumps(result.get("features", [])),
            ),
        )
        db.execute("DELETE FROM ml_events WHERE bucket<?", (now // 1800 - 48 * 90,))


def compute(row):
    pid = row["facility"]
    at = datetime.fromisoformat(row["as_of"])
    if at.tzinfo is None or not -10 < time.time() - at.timestamp() < 180:
        raise ValueError("Stale snapshot")
    n = row["capacity"]
    if n < 1 or not 0 <= row["occupied"] <= n:
        raise ValueError("Invalid capacity")
    pct = 100 * row["occupied"] / n
    collect(row, at, pct)
    info = dict(
        as_of=at.isoformat(),
        occupied=row["occupied"],
        capacity=n,
        utilization=round(pct, 2),
        last_hour=row["admitted_last_hour"],
        daily=row["daily"],
        queue=None,
        forecasts={},
        status={},
    )
    for task in ("occupancy", "demand"):
        start = time.monotonic()
        result = {}
        state = "insufficient_history"
        actual = None
        try:
            if task == "occupancy":
                actual = pct
                if row["previous"] is not None and 0 <= row["previous"] <= n:
                    result = forecast(task, at, pct, 100 * row["previous"] / n, n, pid)
            elif len(row["daily"]) == 7 and None not in row["daily"]:
                # SFpark Date is the start of a completed reporting day. Its successor is today.
                end = at.replace(hour=0, minute=0, second=0, microsecond=0)
                daily = row["daily"]
                result = forecast(
                    task,
                    end - timedelta(days=1),
                    daily[-1],
                    daily[-2],
                    sum(daily) / 7,
                    pid,
                )
                result["target_at"] = (end + timedelta(days=1)).isoformat()
                result["input_at"] = end.isoformat()
                result["age_seconds"] = int((at - end).total_seconds())
                result["warning"] += (
                    " Full calendar day estimate from the preceding seven days."
                )
            if result:
                state = "ok"
        except (
            ValueError,
            OSError,
            KeyError,
            TypeError,
            ArithmeticError,
            IndexError,
            EOFError,
        ):
            state = "model_unavailable"
        log_prediction(pid, task, state, start, result, actual, at)
        if result:
            result.pop("features", None)
            info["forecasts"][task] = result
        info["status"][task] = state
    try:
        policy = json.loads(os.getenv("PARKFLOW_QUEUE_CONFIG", "{}")).get(pid)
        if policy and row["admitted_last_hour"] is not None:
            info["queue"] = estimate(
                row["admitted_last_hour"], policy["per_hour"], policy["lanes"]
            )
            info["queue"]["basis"] = (
                "Last hour admissions as arrival proxy and configured service rates. No observed waits."
            )
    except (TypeError, KeyError, ValueError, AttributeError):
        info["status"]["queue"] = "invalid_configuration"
    return info


def insights(user, pid):
    m = core()
    if pid not in m.PMS_ROUTES:
        raise HTTPException(404, "Unknown facility")
    try:
        row = m.pms_call(user, "GET", "/analytics/signals", parking_id=pid)
        if row["facility"] != pid:
            raise ValueError("Facility mismatch")
        return compute(row)
    except (
        HTTPException,
        sqlite3.Error,
        OSError,
        ValueError,
        TypeError,
        KeyError,
        ArithmeticError,
    ) as exc:
        logger.warning("Facility analytics unavailable (%s)", type(exc).__name__)
        return {"status": {"analytics": "unavailable"}, "forecasts": {}, "queue": None}


def enrich(user, data):
    if os.getenv("PARKFLOW_ANALYTICS", "true") != "true":
        return data
    for row in data.get("results", [])[:20]:
        pid = row.get("parking_id")
        if pid in core().PMS_ROUTES:
            info = insights(user, pid)
            row["outlook"] = {k: info[k] for k in ("forecasts", "queue", "status")}
    return data


@router.get("/api/ml/facilities/{pid}")
def for_customer(req: Request, pid: str):
    user = core().identity(req, role="customer")
    from .publication import require_public

    require_public(pid)
    return insights(user, pid)


@router.get("/api/agency/facilities/{pid}/analytics")
def for_agency(req: Request, pid: str):
    from .portals_api import agency_user

    user, _ = agency_user(req, pid)
    return insights(user, pid)


class QueueScenario(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    arrivals: float = Field(ge=0, le=1e6)
    service: float = Field(gt=0, le=1e6)
    servers: int = Field(default=1, ge=1, le=10000)
    capacity: int | None = Field(default=None, ge=1, le=20000)
    process: Literal["entry_gate", "exit_gate", "parking_space"] = "entry_gate"


@router.post("/api/admin/ml/queue")
def scenario(body: QueueScenario, req: Request):
    core().identity(req, role="operator")
    try:
        return estimate(**body.model_dump())
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None


@router.get("/api/admin/ml")
def health(req: Request):
    core().identity(req, role="operator")
    registry = []
    for task in ("occupancy", "demand"):
        try:
            rec, _ = current(task)
            registry.append({**rec, "state": "benchmark"})
        except (ValueError, TypeError, KeyError, OSError, EOFError):
            registry.append(dict(task=task, state="unavailable"))
    with metrics_db() as db:
        metrics = [
            dict(r)
            for r in db.execute("""SELECT site,task,version,status,count(*) AS bins,
        round(avg(latency),3) AS mean_ms,round(avg(prediction),2) AS prediction_mean,
        round(avg(abs(prediction-actual)),2) AS matched_mae,count(actual) AS matched,
        sum(shift) AS shift_alerts,max(bucket)*1800 AS last_bin FROM ml_events GROUP BY site,task,version,status""")
        ]
    for row in metrics:
        row["input_alert"] = row["shift_alerts"] >= max(1, row["bins"] * 0.2)
        row["observed_through"] = row["last_bin"] + 1800
        row["alert"] = row["status"] != "ok" or row["input_alert"]
    return dict(
        registry=registry,
        metrics=metrics,
        assumptions="Occupancy uses recorded sessions. Queue estimates assume stationary Poisson arrivals and exponential service.",
    )
