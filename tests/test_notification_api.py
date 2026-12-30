from contextlib import closing
import time

from fastapi import HTTPException
from fastapi.testclient import TestClient

from application import main


def test_customer_notification_sources_reads_and_ownership(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DB", tmp_path / "gateway.sqlite")
    # The isolated test database also scopes the shared request counter.
    monkeypatch.setattr(main, "PMS_ROUTES", {"PARK-001": "unused", "PARK-002": "unavailable"})
    _account("alice")
    _account("bob")
    local_id = "ab" * 12
    epoch = 1600000000
    with closing(main.dbconn()) as db:
        db.execute("INSERT INTO local_notifications VALUES(?,?,?,?,0)",
                   (local_id, "alice", epoch, "Gateway event"))
    remote = {"id": 4, "created_at": "2030-03-01T08:30:00Z", "message": "Booking soon",
              "event_type": "BOOKING_STARTING", "reservation_id": "reservation-1", "read_at": None}

    def pms(user, method, path, *, parking_id):
        if parking_id == "PARK-002":
            raise HTTPException(503)
        if method == "GET":
            return {"notifications": [remote] if user["id"] == "alice" else []}
        assert path == "/notifications/4/read"
        if user["id"] != "alice":
            raise HTTPException(404, "Notification not found")
        remote["read_at"] = "2030-03-01T08:40:00Z"
        return {"id": 4, "read": True}

    monkeypatch.setattr(main, "pms_call", pms)
    with _client("alice") as alice, _client("bob") as bob:
        feed = alice.get("/api/notifications").json()
        assert feed["partial_failure_facilities"] == ["PARK-002"]
        assert [row["id"] for row in feed["notifications"]] == ["pms:PARK-001:4", local_id]
        assert not any(row["read"] for row in feed["notifications"])
        assert bob.get("/api/notifications").json()["notifications"] == []
        for notification_id in ("pms:PARK-001:4", local_id, "pms:OTHER-999:4"):
            assert bob.post(f"/api/notifications/{notification_id}/read").status_code == 404
        csrf = alice.headers.pop("X-CSRF-Token")
        assert alice.post(f"/api/notifications/{local_id}/read").status_code == 403
        alice.headers["X-CSRF-Token"] = csrf
        assert alice.post("/api/notifications/pms:PARK-001:4/read").json()["read"] is True
        assert alice.post(f"/api/notifications/{local_id}/read").json()["read"] is True
        assert all(row["read"] for row in alice.get("/api/notifications").json()["notifications"])
    with _client("alice") as another_session:
        assert all(row["read"] for row in another_session.get("/api/notifications").json()["notifications"])


def test_agency_alert_receipts_are_personal_tenant_scoped_and_audited(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DB", tmp_path / "agency.sqlite")
    # The isolated test database also scopes the shared request counter.
    for staff in ("mgr", "att"):
        _account(staff, "agency")
    _account("alice")
    with closing(main.dbconn()) as db:
        db.execute("INSERT INTO agencies VALUES('agency-one','Agency One','ACTIVE')")
        db.execute("INSERT INTO agency_facilities VALUES('agency-one','PARK-001')")
        db.executemany("INSERT INTO agency_staff VALUES(?,?,?)",
                       [("mgr","agency-one","manager"),("att","agency-one","attendant")])
    alert = {"id": 9, "event_type": "SESSION_OVERSTAY", "message": "An active session exceeded grace period.",
             "status": "OPEN", "created_at": "2030-03-01T08:30:00Z"}

    def pms(user, method, path, *, params, parking_id):
        assert parking_id == "PARK-001" and path == "/staff/alerts" and method == "GET"
        assert params == {"status_filter": "ALL"}
        return {"alerts":[alert]}

    monkeypatch.setattr(main, "pms_call", pms)
    route = "/api/agency/facilities/PARK-001/notifications"
    with _client("mgr") as manager, _client("att") as attendant, _client("alice") as customer:
        assert customer.get(route).status_code == 403
        assert manager.get(route.replace("001","002")).status_code == 403
        assert manager.get(route).json()["notifications"][0]["read"] is False
        assert manager.post(route + "/999/read").status_code == 404
        for _ in range(2):
            assert manager.post(route + "/9/read").json()["read"] is True
        shown = manager.get(route).json()["notifications"][0]
        assert shown["read"] and shown["status"] == "OPEN"
        assert attendant.get(route).json()["notifications"][0]["read"] is False
        with closing(main.dbconn()) as db:
            assert db.execute(
                "SELECT COUNT(*) FROM audits WHERE action='agency_operational_alert_acknowledged'"
            ).fetchone()[0] == 1
            db.execute("UPDATE agencies SET status='SUSPENDED' WHERE agency_id='agency-one'")
        assert manager.post(route + "/9/read").status_code == 403


def _account(user, role="customer"):
    with closing(main.dbconn()) as db:
        db.execute("INSERT INTO users VALUES(?,?,?,?,?)", (user,user + "@example.invalid","unused","unused",role))
        db.execute("INSERT INTO sessions VALUES(?,?,?,?)",
                   (main.digest("token-" + user),user,main.digest("csrf-" + user),int(time.time())+3600))


def _client(user):
    client = TestClient(main.app)
    client.cookies.set("parking_session", "token-" + user)
    client.headers["X-CSRF-Token"] = "csrf-" + user
    return client
