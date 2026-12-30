"""Version-pinned inputs. The downloader never overwrites raw observations."""

import argparse
import hashlib
from pathlib import Path
import zipfile
import httpx
import pandas as pd
import numpy as np
from .features import NAMES, vector

RAW = Path("runtime_data/ml")
SOURCES = {
    "birmingham.zip": (
        "https://archive.ics.uci.edu/static/public/482/parking+birmingham.zip",
        "af7d1b1b5bb85aa6cbf0e5212d06e76470a7fbe6c42c86ea01bf4c36d3a56ad8",
    ),
    **{
        key + ".csv": (
            "https://www.sfmta.com/media/" + key + "/download?inline",
            checksum,
        )
        for key, checksum in {
            "13850": "e45a263606efe4787a2d03c7d2b2274ea2407019907611416acde8fc24ffd0f8",
            "13852": "9ee50e0efb4ac3ea6f322c90350df50d883879cc7bbfac765a0e2e369fbfd0db",
            "13863": "e1d76e62863a7a82202b3968f874b4238785d3294c10e01443ad1a25bed96fe8",
        }.items()
    },
}


def verified(name, download=False):
    path = RAW / name
    url, checksum = SOURCES[name]
    if download and not path.exists():
        path.parent.mkdir(exist_ok=True, parents=True)
        with httpx.stream("GET", url, follow_redirects=True, timeout=60) as response:
            response.raise_for_status()
            data = bytearray()
            for chunk in response.iter_bytes():
                data.extend(chunk)
                if len(data) > 3000000:
                    raise ValueError("Source too large")
        if hashlib.sha256(data).hexdigest() != checksum:
            raise ValueError("Source changed. Review before training.")
        with path.open("xb") as out:
            out.write(data)
    if hashlib.sha256(path.read_bytes()).hexdigest() != checksum:
        raise ValueError("Raw file integrity failure")
    return path


def observations(task):
    if task == "occupancy":
        with zipfile.ZipFile(verified("birmingham.zip")) as z:
            d = pd.read_csv(z.open("dataset.csv"), parse_dates=["LastUpdated"])
        if list(d) != ["SystemCodeNumber", "Capacity", "Occupancy", "LastUpdated"]:
            raise ValueError("Schema changed")
        d.columns = ["site", "scale", "count", "time"]
        d = d.dropna().drop_duplicates().query("0<=count<=scale and scale>0").copy()
        d["value"] = 100 * d["count"] / d.scale
    elif task == "demand":
        parts = []
        for name in SOURCES:
            if not name.endswith(".csv"):
                continue
            v = pd.read_csv(
                verified(name), skiprows=2, usecols=[0, 1, 2, 3], thousands=","
            )
            v["Usage Type"] = v["Usage Type"].ffill()
            v["time"] = pd.to_datetime(v.Date, format="%m/%d/%Y")
            if (
                v.isna().any().any()
                or v.duplicated(["time", "Usage Type"]).any()
                or (v["Total Entries"] < 0).any()
            ):
                raise ValueError("Check SFpark report")
            f = (
                v.groupby("time", as_index=False)["Total Entries"]
                .sum()
                .rename(columns={"Total Entries": "value"})
            )
            f["site"] = name[:-4]
            parts.append(f)
        d = pd.concat(parts)
        d["scale"] = d.groupby("site").value.transform(lambda x: x.rolling(7).mean())
    else:
        raise ValueError("Unknown prediction target")
    return d.sort_values(["site", "time"]).reset_index(drop=True)


def examples(d, task, horizon):
    """Issue a prediction after the current reading. Read labels by future timestamp only."""
    occupancy = task == "occupancy"
    step = 30 if occupancy else 1440
    tolerance = 6 if occupancy else 0
    if horizon not in ([30, 60, 180, 360, 1440] if occupancy else [1440]):
        raise ValueError("Unsupported sampling horizon")
    frames = []
    for site, group in d.groupby("site"):
        g = group.copy()
        g["previous"] = g.value.shift()
        g["gap"] = g.time.diff().dt.total_seconds() / 60
        g["issue"] = g.time + pd.Timedelta(minutes=horizon)
        future = g[["time", "value"]].rename(columns={"time": "label_at", "value": "y"})
        samples = pd.merge_asof(
            g,
            future,
            left_on="issue",
            right_on="label_at",
            direction="nearest",
            tolerance=pd.Timedelta(minutes=tolerance),
        )
        samples = samples.loc[(samples.gap - step).abs() <= tolerance].dropna()
        frames.append(samples)
    rows = pd.concat(frames).sort_values(["time", "site"]).reset_index(drop=True)
    rows[NAMES] = [
        vector(task, r.time, r.value, r.previous, r.scale) for r in rows.itertuples()
    ]
    rows["season"] = (
        rows.issue.dt.weekday * 48
        + (rows.issue.dt.hour * 60 + rows.issue.dt.minute + 15) // 30
    )
    return rows


def partitions(rows, task):
    # Purge crossings even on horizons longer than one observation.
    if task == "occupancy":
        a, b = "2016-11-16", "2016-12-01"
    elif task == "demand":
        a, b = "2012-10-01", "2013-02-01"
    else:
        dates = sorted(rows.time.unique())
        a, b = dates[int(len(dates) * 0.6)], dates[int(len(dates) * 0.8)]
    groups = [
        rows[rows.label_at < a],
        rows[(rows.time >= a) & (rows.label_at < b)],
        rows[rows.time >= b],
    ]
    if min(map(len, groups)) < 30:
        raise ValueError("Insufficient chronological coverage")
    return [g.reset_index(drop=True) for g in groups]


if __name__ == "__main__":
    for name in SOURCES:
        print(verified(name, True))
