"""Only pinned numeric artifacts can be served. Benchmark domains are never implied to be local."""

from datetime import datetime, timezone, timedelta
import hashlib, json, os, time
from functools import lru_cache
from .features import vector
from .governance import select_folder
from .portable import REGISTRY, load_model, predict


@lru_cache(maxsize=12)
def loaded(task, folder, pin):
    path = folder / (task + ".json")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != pin:
        raise ValueError("Unapproved report")
    rec = json.loads(raw)["champion"]
    if rec["task"] != task or os.path.basename(rec["file"]) != rec["file"]:
        raise ValueError("Invalid registry")
    return rec, load_model(folder, rec)


def current(task):
    if task not in ("occupancy", "demand"):
        raise ValueError("Unsupported model")
    root = REGISTRY
    pins = json.loads((root / "approved.json").read_bytes())
    return loaded(task, select_folder(root, task, pins[task]), pins[task])


def forecast(task, at, current_value, previous, scale, site, model=None):
    if at.tzinfo is None:
        raise ValueError("Offset required")
    record, artifact = model or current(task)
    if record["scope"].startswith("Local ") and record["scope"] != "Local " + site:
        raise ValueError("Outside the approved site")
    x = vector(task, at, current_value, previous, scale)
    target = at + timedelta(minutes=record["horizon_minutes"])
    key = target.weekday() * 48 + (target.hour * 60 + target.minute + 15) // 30
    value = predict(artifact, x, site, key)
    drift = any(
        abs(a - b) > 3 * max(0.001, s)
        for a, b, s in zip(x, record["inputs_mean"], record["inputs_sd"])
    )
    now = datetime.now(timezone.utc)
    return dict(
        target=task,
        units=record["units"],
        value=round(value, 3),
        model=record["name"],
        version=record["version"],
        source=record["scope"],
        input_at=at.isoformat(),
        predicted_at=now.isoformat(),
        target_at=target.isoformat(),
        horizon_minutes=record["horizon_minutes"],
        age_seconds=max(0, int((now - at).total_seconds())),
        input_shift=drift,
        warning="Local challenger estimate. Check current conditions."
        if record["scope"].startswith("Local ")
        else "External benchmark applied outside its training region. Local accuracy unknown.",
        kind="exploratory",
        features=x,
    )
