"""Offline challenger training using only aggregate observations stored by the gateway."""

import argparse
import hashlib
import json
from pathlib import Path
import sqlite3

import pandas as pd
from threadpoolctl import threadpool_limits


def observations(db, task, site):
    data = pd.read_sql_query(
        "SELECT observed,level,capacity FROM ml_observations WHERE site=? AND task=? ORDER BY epoch",
        db,
        params=(site, task),
    )
    if len(data) < 160:
        raise ValueError("Need at least 160 distinct intervals for local retraining")
    # Use the recorded local calendar. Drop repeated wall times during DST fallback.
    data["time"] = pd.to_datetime(
        data.observed.str.slice(0, 19), format="%Y-%m-%dT%H:%M:%S"
    )
    data = (
        data.drop_duplicates("time", keep=False)
        .sort_values("time")
        .reset_index(drop=True)
    )
    data["value"] = data.level
    if data.value.nunique() < 5:
        raise ValueError("Insufficient target variation")
    if task == "demand":
        continuous = data.time.diff().dt.days.eq(1).rolling(6).sum().eq(6)
        data["scale"] = data.value.rolling(7).mean().where(continuous)
    else:
        data["scale"] = data.capacity
    data["site"] = site
    return data[["site", "time", "value", "scale"]]


if __name__ == "__main__":
    from .train import fit

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("task", choices=["occupancy", "demand"])
    parser.add_argument("--site", required=True)
    parser.add_argument(
        "--database", type=Path, default=Path("runtime_data/users.sqlite")
    )
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    db = sqlite3.connect(args.database.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        frame = observations(db, args.task, args.site)
    finally:
        db.close()
    digest = hashlib.sha256(frame.to_csv(index=False).encode()).hexdigest()
    args.out.mkdir(parents=True, exist_ok=False)
    with threadpool_limits(limits=1):
        fit(
            args.task,
            30 if args.task == "occupancy" else 1440,
            args.out,
            frame,
            "Local " + args.site,
        )
    report = args.out / (args.task + ".json")
    data = json.loads(report.read_bytes())
    data["champion"]["sources"] = {"aggregate_observations": digest}
    report.write_text(json.dumps(data, indent=2))
