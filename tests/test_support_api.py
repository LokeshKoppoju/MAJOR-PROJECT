"""Exercise the actual gateway and role/CSRF middleware against isolated SQLite."""

from contextlib import ExitStack, closing
import json
import time

from fastapi.testclient import TestClient
import pytest

from application import main


@pytest.fixture
def clients(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DB", tmp_path / "support.sqlite")
    # The isolated test database also scopes the shared request counter.
    accounts = {"alice": "customer", "bob": "customer", "agency": "agency", "admin": "operator"}
    with closing(main.dbconn()) as db:
        for account, role in accounts.items():
            db.execute(
                "INSERT INTO users(id,email,salt,password,role) VALUES(?,?,?,?,?)",
                (account, account + "@example.invalid", "unused", "unused", role),
            )
            db.execute(
                "INSERT INTO sessions(token_hash,user_id,csrf_hash,expiry) VALUES(?,?,?,?)",
                (main.digest("token-" + account), account,
                 main.digest("csrf-" + account), int(time.time()) + 3600),
            )
        db.executemany(
            "INSERT INTO reservation_facility(reservation_id,user_id,parking_id) VALUES(?,?,?)",
            [("alice-done", "alice", "PARK-001"), ("alice-held", "alice", "PARK-001"),
             ("bob-done", "bob", "PARK-002")],
        )
    with ExitStack() as stack:
        authenticated = {}
        for name in accounts:
            session = stack.enter_context(TestClient(main.app))
            session.cookies.set("parking_session", "token-" + name)
            session.headers["X-CSRF-Token"] = "csrf-" + name
            authenticated[name] = session
        authenticated["anon"] = stack.enter_context(TestClient(main.app))
        yield authenticated


def complaint(**extra):
    return {"kind": "COMPLAINT", "subject": "Need help with parking",
            "message": "The barrier attendant was unavailable.", **extra}


def rating(reservation_id, **extra):
    return {"kind": "RATING", "subject": "Good experience",
            "message": "Well lit and easy to find.", "reservation_id": reservation_id,
            "rating": 4, **extra}


def test_support_persistence_customer_ownership_and_admin_resolution(clients):
    response = clients["alice"].post("/api/support/cases", json=complaint(reservation_id="alice-done"))
    assert response.status_code == 201, response.text
    case = response.json()
    assert case["status"] == "OPEN" and case["parking_id"] == "PARK-001"
    assert clients["bob"].get("/api/support/cases").json()["cases"] == []
    response = clients["bob"].post("/api/support/cases", json=complaint(reservation_id="alice-done"))
    assert response.status_code == 404
    assert clients["agency"].get("/api/support/cases").status_code == 403
    assert clients["anon"].get("/api/support/cases").status_code == 401
    admin_url = "/api/admin/support/cases"
    assert clients["alice"].get(admin_url).status_code == 403
    assert clients["agency"].get(admin_url).status_code == 403
    assert clients["admin"].get(admin_url + "?status=OPEN").json()["cases"] == [case]
    update = {"status": "RESOLVED", "customer_reply": "The facility has corrected this.", "expected_version": 1}
    target = admin_url + "/" + case["case_id"]
    assert clients["bob"].patch(target, json=update).status_code == 403
    response = clients["admin"].patch(target, json=update)
    assert response.status_code == 200, response.text
    assert clients["admin"].patch(target, json=update).status_code == 409
    with TestClient(main.app) as reconnected:
        reconnected.cookies.set("parking_session", "token-alice")
        persisted = reconnected.get("/api/support/cases").json()["cases"][0]
        assert persisted["status"] == "RESOLVED"
        assert persisted["customer_reply"] == update["customer_reply"]
        assert persisted["version"] == 2
    with closing(main.dbconn()) as db:
        audit = list(db.execute("SELECT action, context FROM audits ORDER BY id"))
        assert [row["action"] for row in audit] == ["support_case_created", "support_case_updated"]
        assert json.loads(audit[1]["context"])["case_id"] == case["case_id"]
        assert update["customer_reply"] not in audit[1]["context"]
        assert case["message"] not in audit[0]["context"]


def test_completed_booking_rating_is_strict_and_unique(clients, monkeypatch):
    calls = []
    def reservation(user, method, path, *, parking_id):
        calls.append((user["id"], method, path, parking_id))
        return {"status": "HELD" if path.endswith("-held") else "COMPLETED"}
    monkeypatch.setattr(main, "pms_call", reservation)
    alice = clients["alice"]
    route = "/api/support/cases"
    assert alice.post(route, json=rating("bob-done")).status_code == 404
    assert calls == []
    assert alice.post(route, json=rating("alice-held")).status_code == 409
    assert alice.post(route, json={**rating("alice-done"), "rating": True}).status_code == 422
    assert alice.post(route, json={**rating("alice-done"), "rating": 6}).status_code == 422
    response = alice.post(route, json=rating("alice-done"))
    assert response.status_code == 201, response.text
    result = response.json()
    assert result["rating"] == 4
    assert alice.post(route, json=rating("alice-done")).status_code == 409
    assert calls[-1] == ("alice", "GET", "/reservations/alice-done", "PARK-001")
    public = clients["admin"].get("/api/admin/support/cases?kind=RATING").json()["cases"]
    assert public == [result] and "user_id" not in result and "email" not in result
    assert clients["admin"].patch("/api/admin/support/cases/" + result["case_id"],
        json={"status": "OPEN", "expected_version": 1}).status_code == 404


def test_support_uses_existing_csrf_guard_and_paginates(clients):
    alice = clients["alice"]
    route = "/api/support/cases"
    csrf = alice.headers.pop("X-CSRF-Token")
    assert alice.post(route, json=complaint()).status_code == 403
    alice.headers["X-CSRF-Token"] = csrf
    assert alice.post(route, json=complaint(), headers={"Origin": "https://example.invalid"}).status_code == 403
    assert alice.post(route, json={**complaint(), "subject": "   "}).status_code == 422
    assert alice.post(route, json={**complaint(), "user_id": "bob"}).status_code == 422
    for kind in ("COMPLAINT", "FEEDBACK"):
        assert alice.post(route, json={**complaint(), "kind": kind}).status_code == 201
    first = alice.get(route + "?limit=1").json()
    second = alice.get(route + "?limit=1&offset=1").json()
    assert first["next_offset"] == 1 and second["next_offset"] is None
    assert {first["cases"][0]["kind"], second["cases"][0]["kind"]} == {"COMPLAINT", "FEEDBACK"}
    js = alice.get("/parkflow-support.js")
    assert js.status_code == 200 and "parkflowLoadSupport" in js.text
