"""Portable numeric model format. No pickle, dynamic imports or executable artifacts."""

from math import tanh, exp, fsum, isfinite
import json, gzip, hashlib
from io import BytesIO
from pathlib import Path

REGISTRY = Path(__file__).parent / "registry"


def load_model(folder, record):
    blob = (Path(folder) / record["file"]).read_bytes()
    if hashlib.sha256(blob).hexdigest() != record["sha256"]:
        raise ValueError("Model integrity failure")
    with gzip.open(BytesIO(blob)) as f:
        data = json.loads(f.read(64000000))
    if data["version"] != record["version"] or data["task"] != record["task"]:
        raise ValueError("Model metadata mismatch")
    return data


def score(model, x, site="", season=0):
    op = model["op"]
    if op == "persistence":
        return x[0]
    if op == "seasonal":
        return model["means"].get(f"{site}/{season}", x[0])
    if op == "stack":
        return model["bias"] + fsum(
            w * score(m, x, site, season)
            for w, m in zip(model["coef"], model["models"])
        )
    if op == "trees":
        total = model["bias"]
        for tree in model["trees"]:
            i = 0
            remaining = len(tree)
            while len(tree[i]) > 1:
                remaining -= 1
                if remaining <= 0:
                    raise ValueError("Invalid tree cycle")
                j, cut, left, right = tree[i]
                i = left if (x[j] < cut if model["strict"] else x[j] <= cut) else right
            total += tree[i][0]
        return total
    z = [(v - a) / b for v, a, b in zip(x, model["mean"], model["scale"], strict=True)]
    if op == "linear":
        return model["bias"] + fsum(a * b for a, b in zip(z, model["coef"]))
    if op == "svr":
        return model["bias"] + fsum(
            w * exp(-model["gamma"] * fsum((a - b) ** 2 for a, b in zip(z, p)))
            for w, p in zip(model["coef"], model["sv"])
        )
    if op == "sage":
        h = [
            tanh(b + fsum(u * v for u, v in zip(z, w)))
            for w, b in zip(model["w"], model["b"])
        ]
        if "svr" in model:
            return x[0] + score(model["svr"], h)
        return x[0] + fsum(a * b for a, b in zip(h, model["v"]))
    raise ValueError("Unknown numeric operator")


def predict(data, x, site="", season=0):
    if len(x) != len(data["features"]) or not all(map(isfinite, x)):
        raise ValueError("Invalid feature vector")
    value = score(data["model"], x, site, season)
    if not isfinite(value):
        raise ValueError("Invalid forecast")
    return max(0, min(value, 100) if data["task"] == "occupancy" else value)
