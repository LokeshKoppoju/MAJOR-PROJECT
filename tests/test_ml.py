"""Inference artifacts, bounds, service isolation and formula regressions."""

from contextlib import closing
from datetime import datetime, timezone
import pytest
from modules.ml.queueing import estimate, from_events
from modules.ml.inference import forecast, current, loaded
from modules.ml.portable import REGISTRY, load_model, predict
from test_cross_module_e2e import client, window
from test_master_workflows import platform_admin, ensure_assigned_admin, provision


def test_mm1_mm2_and_loss():
    one = estimate(6, 10)
    assert one["wait_minutes"] == pytest.approx(9)
    assert one["total_minutes"] == pytest.approx(15)
    assert one["queue_length"] == pytest.approx(0.9)
    assert one["system_length"] == pytest.approx(1.5)
    assert one["utilization"] == pytest.approx(0.6)
    two = estimate(10, 10, 2)
    assert two["p_wait"] == pytest.approx(1 / 3)
    assert two["wait_minutes"] == pytest.approx(2)
    loss = estimate(20, 10, 2, 2, "parking_space")
    assert loss["p_block"] == pytest.approx(0.4) and loss["wait_minutes"] == 0
    assert loss["effective_per_hour"] == pytest.approx(12)
    finite = estimate(10, 10, 1, 3)
    assert finite["p_block"] == pytest.approx(0.25)
    assert finite["wait_minutes"] == pytest.approx(6)
    assert estimate(1000, 1, 900, 1000)["utilization"] <= 1.000001


def test_no_steady_state_or_bad_units():
    for rate in (20, 21):
        assert estimate(rate, 10, 2)["wait_minutes"] is None
    for args in [(-1, 10), (1, float("nan")), (1, 0), (1, 10, 3, 1), (2, 3, 1.1)]:
        with pytest.raises(ValueError):
            estimate(*args)
    assert estimate(0, 5)["total_minutes"] == 12
    row = from_events([0, 20, 40], [5, 15], 60, 1, "entry_gate")
    assert row["service_per_server_hour"] == 360 and row["arrival_per_hour"] == 180


def test_registry_round_trip_and_tamper(tmp_path):
    for task in ("occupancy", "demand"):
        rec, model = current(task)
        assert rec["test"]["mae"] >= 0 and len(model["features"]) == 9
        result = forecast(task, datetime.now(timezone.utc), 25, 20, 100, "PARK-001")
        assert result["kind"] == "exploratory" and result["version"] == rec["version"]
        assert result["value"] >= 0 and "Local accuracy unknown" in result["warning"]
        (tmp_path / rec["file"]).write_bytes(b"corrupt")
        with pytest.raises(ValueError, match="integrity"):
            load_model(tmp_path, rec)
    with pytest.raises(ValueError):
        forecast("occupancy", datetime.now(), 20, 10, 55, "A")


def test_causal_features_and_purged_split():
    pd = pytest.importorskip("pandas")
    from modules.ml.data import examples, partitions, NAMES
    from modules.ml.graph import messages

    stamp = pd.date_range("2016-11-01", "2016-12-04", freq="30min")
    d = pd.DataFrame({"site": "A", "time": stamp, "scale": 100, "value": 20.0})
    a = examples(d, "occupancy", 30)
    d.loc[2, "value"] = 90
    b = examples(d, "occupancy", 30)
    assert a.loc[0, NAMES].equals(b.loc[0, NAMES]) and a.loc[0, "y"] != b.loc[0, "y"]
    tr, va, te = partitions(a, "occupancy")
    assert tr.label_at.max() < va.time.min() and va.label_at.max() < te.time.min()
    g = d.copy()
    g["site"] = "B"
    g["time"] += pd.Timedelta(minutes=1)
    assert messages(a.iloc[:1], g, {"A": ["B"]})[0, -1] == 0


def test_live_signals_and_fallback(monkeypatch, tmp_path):
    from application import analytics_api as analytics, main

    monkeypatch.setattr(main, "DB", tmp_path / "measure.sqlite")
    monkeypatch.setenv(
        "PARKFLOW_QUEUE_CONFIG", '{"PARK-001":{"per_hour":50,"lanes":1}}'
    )
    row = dict(
        facility="PARK-001",
        as_of=datetime.now(timezone.utc).isoformat(),
        capacity=250,
        occupied=100,
        previous=90,
        daily=[20] * 7,
        admitted_last_hour=60,
    )
    result = analytics.compute(row)
    assert set(result["forecasts"]) == {"occupancy", "demand"}
    assert 0 <= result["forecasts"]["occupancy"]["value"] <= 100
    assert result["queue"]["wait_minutes"] is None
    monkeypatch.setattr(
        analytics, "forecast", lambda *a: (_ for _ in ()).throw(ValueError())
    )
    fallback = analytics.compute(row)
    assert not fallback["forecasts"] and fallback["utilization"] == 40
    assert fallback["status"]["demand"] == "model_unavailable"


def test_authorized_analytics_and_real_slot_geometry(client, platform_admin):
    assert client.get("/api/admin/ml").status_code == 403
    assert client.get("/api/ml/facilities/PARK-001").json()["capacity"] > 0
    assert client.get("/api/ml/facilities/unregistered").status_code == 404
    assert len(platform_admin.get("/api/admin/ml").json()["registry"]) == 2
    assert platform_admin.post(
        "/api/admin/ml/queue", json={"arrivals": 6, "service": 10}
    ).json()["wait_minutes"] == pytest.approx(9)
    assert (
        platform_admin.post(
            "/api/admin/ml/queue", json={"arrivals": 6, "service": 10, "url": "x"}
        ).status_code
        == 422
    )
    agency = ensure_assigned_admin(platform_admin, "PARK-001")
    with closing(provision("agency", agency)) as staff:
        path = "/api/agency/facilities/PARK-001"
        assert staff.get(path + "/analytics").json()["capacity"] > 0
        assert staff.get("/api/agency/facilities/PARK-002/analytics").status_code == 403
        slot = staff.get(path + "/dashboard").json()["slots"]["slots"][0]["slot_code"]
        data = {"slot_code": slot, "column": 3, "row": 2}
        assert staff.put(path + "/position", json=data).status_code == 200
        assert (
            staff.put(path.replace("001", "002") + "/position", json=data).status_code
            == 403
        )
    a, b = window()
    res = client.get(
        "/api/layout", params={"parking_id": "PARK-001", "start_at": a, "end_at": b}
    ).json()
    assert res["geometry"] == "agency_grid"
    assert next(x for x in res["slots"] if x["slot_code"] == slot)["position"] == {
        "column": 3,
        "row": 2,
    }


def test_review_promotion_and_rollback(tmp_path):
    import hashlib, json, shutil
    from modules.ml.governance import activate, select_folder, check

    root = tmp_path / "models"
    folder = root / "demand"
    shutil.copytree(REGISTRY / "demand", folder)
    shutil.copyfile(REGISTRY / "approved.json", root / "approved.json")
    candidate = tmp_path / "review"
    shutil.copytree(folder, candidate)
    report = candidate / "demand.json"
    report.write_bytes(report.read_bytes() + b"\n")
    new = hashlib.sha256(report.read_bytes()).hexdigest()
    with pytest.raises(ValueError):
        activate("demand", "0" * 64, candidate, root)
    before = activate("demand", new, candidate, root)
    assert (
        check(select_folder(root, "demand", new), "demand", new)["name"] == "histogram"
    )
    assert activate("demand", before, root=root) == new
    assert json.loads((root / "approved.json").read_text())["demand"] == before


def test_complete_day_labels_and_missing_observations(tmp_path, monkeypatch):
    from application import main, analytics_api as a
    from datetime import timedelta

    monkeypatch.setattr(main, "DB", tmp_path / "metrics.sqlite")
    now = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    a.log_prediction(
        "X",
        "demand",
        "ok",
        __import__("time").monotonic(),
        {"version": "v", "value": 18, "target_at": now.isoformat()},
        None,
        now - timedelta(days=1),
    )
    a.collect({"facility": "X", "daily": [None] * 6 + [21], "capacity": 30}, now, 20)
    with a.metrics_db() as db:
        assert db.execute("SELECT actual FROM ml_events").fetchone()[0] == 21
        assert db.execute("SELECT count(*) FROM ml_observations").fetchone()[0] == 2
