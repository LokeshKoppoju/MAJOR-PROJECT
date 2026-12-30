"""Offline promotion by a trusted release maintainer. Keep every approved version for rollback."""

import argparse
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import tempfile

from .features import NAMES
from .portable import REGISTRY, load_model, predict


def select_folder(root, task, pin):
    if task not in ("occupancy", "demand") or not re.fullmatch("[0-9a-f]{64}", pin):
        raise ValueError("Invalid approval")
    archive = root / task / "versions" / pin
    return archive if archive.is_dir() else root / task


def check(folder, task, pin):
    raw = (folder / (task + ".json")).read_bytes()
    if hashlib.sha256(raw).hexdigest() != pin:
        raise ValueError("Report digest mismatch")
    report = json.loads(raw)
    rec = report["champion"]
    if rec["task"] != task or not re.fullmatch(r"[a-z0-9_-]+\.json\.gz", rec["file"]):
        raise ValueError("Invalid model reference")
    scores = report["comparison"]
    if len(report["split"]) != 3 or any(g["n"] < 30 for g in report["split"]):
        raise ValueError("Insufficient chronological coverage")
    winner = rec["name"]
    if any(
        not math.isfinite(s["validation_rmse"])
        or s["validation_rmse"] < scores[winner]["validation_rmse"]
        for s in scores.values()
    ):
        raise ValueError("Invalid selection evidence")
    if rec["test"] != scores[winner]["test"] or not all(
        map(math.isfinite, rec["test"].values())
    ):
        raise ValueError("Invalid test evidence")
    data = load_model(folder, rec)
    if (
        data["features"] != NAMES
        or data["name"] != winner
        or data["horizon"] != {"occupancy": 30, "demand": 1440}[task]
        or data["horizon"] != rec["horizon_minutes"]
    ):
        raise ValueError("Incompatible serving features or horizon")
    predict(data, rec["inputs_mean"])
    return rec


def activate(task, pin, source=None, root=REGISTRY):
    destination = select_folder(root, task, pin)
    if source is not None:
        rec = check(source, task, pin)
        parent = root / task / "versions"
        parent.mkdir(exist_ok=True)
        if not (parent / pin).exists():
            with tempfile.TemporaryDirectory(dir=parent) as staging:
                tmp = Path(staging)
                for name in (task + ".json", rec["file"]):
                    (tmp / name).write_bytes((source / name).read_bytes())
                check(tmp, task, pin)
                tmp.rename(parent / pin)
        destination = parent / pin
    check(destination, task, pin)
    lock = root / ".promotion-lock"
    lock.open("x").close()
    try:
        manifest = root / "approved.json"
        pins = json.loads(manifest.read_text())
        before = pins[task]
        pins[task] = pin
        with (root / "reviews.jsonl").open("a") as audit:
            audit.write(
                json.dumps(
                    dict(
                        reviewed=datetime.now(timezone.utc).isoformat(),
                        task=task,
                        previous=before,
                        approved=pin,
                    )
                )
                + "\n"
            )
        pending = root / ".reviewed.tmp"
        pending.write_text(json.dumps(pins, indent=2))
        os.replace(pending, manifest)
    finally:
        lock.unlink()
    return before


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("task", choices=["occupancy", "demand"])
    ap.add_argument(
        "--candidate",
        type=Path,
        help="Directory holding the independently reviewed report and numeric artifact",
    )
    ap.add_argument(
        "--approve-sha256",
        required=True,
        help="Omit --candidate to restore a previous digest",
    )
    args = ap.parse_args()
    print(
        "Previous report digest",
        activate(args.task, args.approve_sha256, args.candidate),
    )
