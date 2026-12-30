"""Verify local recovery and optional account profile through the real gateway."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import time

from fastapi.testclient import TestClient
import pytest

from application import main


PASSWORD = "OriginalCustomerPassword!"
NEW_PASSWORD = "UpdatedCustomerPassword!"
CODE = "/api/account/recovery/code"
RESET = "/api/account/recovery/reset"
SETTINGS = "/api/account/settings"


@pytest.fixture
def account_environment(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DB", tmp_path / "account.sqlite")
    monkeypatch.setattr(main, "APP_SECRET", "a-test-secret-for-session-csrf-only" * 2)
    # The isolated test database also scopes the shared request counter.
    with closing(main.dbconn()) as db:
        for account, role in (("alice", "customer"), ("bob", "customer"), ("operator", "operator")):
            salt = "fe" * 16
            db.execute(
                "INSERT INTO users(id,email,salt,password,role) VALUES(?,?,?,?,?)",
                (account, address(account), salt, main.pwd(PASSWORD, salt), role),
            )


def address(account):
    return account + "@example.invalid"


def sign_in(client, account, password=PASSWORD):
    result = client.post("/api/login", json={"email": address(account), "password": password})
    if result.is_success:
        client.headers["X-CSRF-Token"] = result.json()["csrf_token"]
    return result


def issue(client, password=PASSWORD):
    return client.post(CODE, json={"current_password": password})


def reset(client, account, code, password=NEW_PASSWORD, headers=None):
    return client.post(RESET, json={"email":address(account), "recovery_code":code,
                                    "new_password":password}, headers=headers)


def test_offline_code_opt_in_rotation_digest_and_recovery(account_environment):
    with TestClient(main.app) as signed, TestClient(main.app) as second, TestClient(main.app) as public:
        assert sign_in(signed, "alice").is_success and sign_in(second, "alice").is_success
        assert signed.get(SETTINGS).json()["recovery_code_enabled"] is False
        assert issue(signed, "WrongCustomerPassword!").status_code == 403
        initial = issue(signed)
        assert initial.status_code == 200, initial.text
        assert initial.headers["cache-control"] == "no-store"
        code1 = initial.json()["recovery_code"]
        code2 = issue(signed).json()["recovery_code"]
        assert len(code1) == len(code2) == 43 and code1 != code2
        info = signed.get(SETTINGS).json()
        assert info["recovery_code_enabled"] is True and code2 not in str(info)
        with closing(main.dbconn()) as db:
            recovered = db.execute("SELECT * FROM customer_recovery").fetchone()
            assert recovered["code_hash"] == main.digest(code2) and code2 not in str(dict(recovered))
            assert recovered["expires_at"] > int(time.time())
            assert db.execute("SELECT context FROM audits").fetchone()["context"] == "{}"

        denied = reset(public, "alice", code1)
        assert denied.status_code == 400
        assert denied.json() == reset(public, "unknown", code2).json() == reset(public, "alice", "x"*43).json()
        assert reset(public, "alice", code2, headers={"Sec-Fetch-Site":"cross-site"}).status_code == 403
        assert reset(public, "alice", code2, headers={"Origin":"https://external.invalid"}).status_code == 403
        updated = reset(public, "alice", code2)
        assert updated.status_code == 200, updated.text
        assert signed.get("/api/me").status_code == second.get("/api/me").status_code == 401
        assert reset(public, "alice", code2).status_code == 400
        assert sign_in(public, "alice").status_code == 401
        assert sign_in(public, "alice", NEW_PASSWORD).status_code == 200
        assert public.get(SETTINGS).json()["recovery_code_enabled"] is False


def test_recovery_revocation_expiry_and_credentials_version(account_environment):
    with TestClient(main.app) as signed, TestClient(main.app) as public:
        assert sign_in(signed, "alice").is_success
        code = issue(signed).json()["recovery_code"]
        denied = signed.request("DELETE", CODE, json={"current_password":"WrongCustomerPassword!"})
        assert denied.status_code == 403
        assert signed.request("DELETE", CODE, json={"current_password":PASSWORD}).status_code == 200
        assert reset(public, "alice", code).status_code == 400

        code = issue(signed).json()["recovery_code"]
        with closing(main.dbconn()) as db:
            db.execute("UPDATE customer_recovery SET expires_at=?", (int(time.time())-1,))
        assert reset(public, "alice", code).status_code == 400

        code = issue(signed).json()["recovery_code"]
        for email in ("alice-new@example.invalid", address("alice")):
            update = signed.patch("/api/profile", json={"email":email,"current_password":PASSWORD})
            assert update.status_code == 200, update.text
        assert reset(public, "alice", code).status_code == 400

        code = issue(signed).json()["recovery_code"]
        assert signed.post("/api/profile/password", json={
            "current_password":PASSWORD, "new_password":NEW_PASSWORD
        }).status_code == 200
        assert reset(public, "alice", code).status_code == 400


def test_concurrent_reset_only_one_can_change_password(account_environment):
    with TestClient(main.app) as signed:
        assert sign_in(signed, "alice").is_success
        code = issue(signed).json()["recovery_code"]
    passwords = (NEW_PASSWORD, "OtherWinningPassword!")
    def attempt(password):
        with TestClient(main.app) as transport:
            return reset(transport, "alice", code, password).status_code
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, passwords))
    assert sorted(results) == [200, 400]
    with TestClient(main.app) as public:
        assert sign_in(public, "alice", passwords[results.index(200)]).status_code == 200


def test_account_details_ownership_validation_and_csrf(account_environment):
    with TestClient(main.app) as alice, TestClient(main.app) as bob, TestClient(main.app) as operator:
        for name, client in (("alice",alice),("bob",bob),("operator",operator)):
            assert sign_in(client, name).is_success
        assert operator.get(SETTINGS).status_code == 403
        assert issue(operator).status_code == 403
        csrf = alice.headers.pop("X-CSRF-Token")
        assert issue(alice).status_code == 403
        assert alice.patch(SETTINGS,json={"name":"Alice","phone":"+919876543210"}).status_code == 403
        alice.headers["X-CSRF-Token"] = csrf
        assert alice.patch(SETTINGS,json={"name":"Alice","phone":"not a phone"}).status_code == 422
        assert alice.patch(SETTINGS,json={"name":"Alice","phone":"+919876543210","user_id":"bob"}).status_code == 422
        response = alice.patch(SETTINGS,json={"name":" Alice ","phone":"+919876543210"})
        assert response.status_code == 200, response.text
        assert alice.get(SETTINGS).json()["name"] == "Alice"
        assert alice.get(SETTINGS).json()["phone"] == "+919876543210"
        assert bob.get(SETTINGS).json()["name"] is None
        assert alice.patch(SETTINGS,json={"name":None,"phone":""}).json() == {"name": None, "phone": None}
        js = alice.get("/parkflow-account.js")
        assert js.status_code == 200 and "parkflowLoadAccountSettings" in js.text


def test_in_flight_old_password_cannot_create_session_after_recovery(account_environment, monkeypatch):
    from threading import Event

    with TestClient(main.app) as signed:
        assert sign_in(signed, "alice").is_success
        code = issue(signed).json()["recovery_code"]
    computing, complete = Event(), Event()
    normal_pwd = main.pwd
    def synchronized_pwd(password, salt):
        result = normal_pwd(password, salt)
        if password == PASSWORD and not computing.is_set():
            computing.set()
            assert complete.wait(3)
        return result
    monkeypatch.setattr(main, "pwd", synchronized_pwd)

    def stale_login():
        with TestClient(main.app) as stale:
            return sign_in(stale, "alice").status_code

    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(stale_login)
        try:
            assert computing.wait(3)
            with TestClient(main.app) as public:
                assert reset(public, "alice", code).status_code == 200
        finally:
            complete.set()
        assert pending.result(3) == 401
    with closing(main.dbconn()) as db:
        assert db.execute("SELECT COUNT(*) FROM sessions WHERE user_id='alice'").fetchone()[0] == 0
