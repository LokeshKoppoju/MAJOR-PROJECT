"""Offline customer recovery and optional profile details.

A recovery code is an opt-in bearer credential protected like a password. The
gateway generates it, exposes it once, and retains only its digest. No email,
SMS, help-desk override, or agency/admin reset is implied.
"""

from contextlib import closing
import hmac
import json
from pathlib import Path
import re
import secrets
import time

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from starlette.concurrency import run_in_threadpool
from .web_security import clear_auth_cookie

router = APIRouter()
RECOVERY_TTL = 365 * 24 * 60 * 60
_DENIAL = "Email or recovery code is incorrect or no longer valid"
_CODE = re.compile(r"[A-Za-z0-9_-]{43}")
_PHONE = re.compile(r"\+[1-9][0-9]{6,14}")


def core():
    from . import main
    return main


def account_db():
    db = core().dbconn()
    try:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS customer_recovery (
            user_id TEXT PRIMARY KEY REFERENCES users(id), code_hash TEXT UNIQUE NOT NULL,
            account_binding TEXT NOT NULL, issued_at INTEGER NOT NULL, expires_at INTEGER NOT NULL);
        CREATE TRIGGER IF NOT EXISTS customer_recovery_invalidate_after_credentials_change
            AFTER UPDATE OF email,salt ON users
            WHEN NEW.email<>OLD.email OR NEW.salt<>OLD.salt
            BEGIN
                DELETE FROM customer_recovery WHERE user_id=NEW.id;
            END;
        CREATE TABLE IF NOT EXISTS customer_profile_details (
            user_id TEXT PRIMARY KEY REFERENCES users(id), name TEXT, phone TEXT);
        """)
    except Exception:
        db.close()
        raise
    return db


async def body_values(req, fields, error):
    # Never serialize invalid inputs into validation errors: two routes carry
    # passwords, and the reset route also carries the one-use credential.
    try:
        raw = bytearray()
        async for chunk in req.stream():
            raw.extend(chunk)
            if len(raw) > 8192:
                raise HTTPException(413, "Request too large")
        data = json.loads(raw)
    except (ValueError, UnicodeError):
        raise HTTPException(422, error) from None
    if type(data) is not dict or set(data) != fields:
        raise HTTPException(422, error)
    return data


def valid_text(value, shortest, longest):
    if type(value) is not str or not shortest <= len(value) <= longest:
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def audit(db, user_id, action, outcome):
    db.execute(
        "INSERT INTO audits(user_id,action,outcome,timestamp,context) VALUES (?,?,?,?,?)",
        (user_id, action, outcome, int(time.time()), "{}"),
    )


def binding(m, account):
    # Both login-email and password version changes invalidate old codes.
    return m.digest(json.dumps([account["email"], account["salt"]], separators=(",", ":")))


def active_account(db, m, req, user_id):
    return db.execute(
        """SELECT u.id,u.email,u.password,u.salt FROM users u JOIN sessions s ON s.user_id=u.id
           WHERE u.id=? AND u.role='customer' AND s.token_hash=? AND s.expiry>?""",
        (user_id, m.digest(req.cookies.get("parking_session", "")), int(time.time())),
    ).fetchone()


def update_code(req, password, issue):
    m = core()
    user = m.identity(req, role="customer")
    with closing(account_db()) as db:
        account = active_account(db, m, req, user["id"])
        if account is None or not m.verify_password(password, account["password"], account["salt"]):
            raise HTTPException(403, "Current password did not match")
        with db:
            db.execute("BEGIN IMMEDIATE")
            current = active_account(db, m, req, user["id"])
            if current is None or current["password"] != account["password"] or current["salt"] != account["salt"]:
                raise HTTPException(403, "Sign in again before changing your recovery code")
            db.execute("DELETE FROM customer_recovery WHERE user_id=?", (user["id"],))
            if not issue:
                audit(db, user["id"], "account_recovery_revoked", "SUCCESS")
                return {"revoked": True}
            code = secrets.token_urlsafe(32)
            now = int(time.time())
            expires = now + RECOVERY_TTL
            db.execute(
                "INSERT INTO customer_recovery(user_id,code_hash,account_binding,issued_at,expires_at) VALUES (?,?,?,?,?)",
                (user["id"], m.digest(code), binding(m, current), now, expires),
            )
            audit(db, user["id"], "account_recovery_issued", "SUCCESS")
            return {"recovery_code": code, "expires_at": expires}


def eligible(db, m, email, code_hash):
    row = db.execute(
        """SELECT u.id,u.email,u.salt,r.account_binding
           FROM customer_recovery r JOIN users u ON u.id=r.user_id
           WHERE r.code_hash=? AND r.expires_at>? AND u.role='customer' AND u.email=?
           AND NOT EXISTS (SELECT 1 FROM customer_account_status c WHERE c.user_id=u.id AND c.status='SUSPENDED')""",
        (code_hash, int(time.time()), email),
    ).fetchone()
    if row is None or not hmac.compare_digest(binding(m, row), row["account_binding"]):
        return None
    return row


def reset_password(email, code, password):
    m = core()
    code_hash = m.digest(code)
    with closing(account_db()) as db:
        if eligible(db, m, email, code_hash) is None:
            raise HTTPException(400, _DENIAL)
        salt = secrets.token_hex(16)
        password_hash = m.pwd(password, salt)
        with db:
            db.execute("BEGIN IMMEDIATE")
            account = eligible(db, m, email, code_hash)
            if account is None:
                raise HTTPException(400, _DENIAL)
            user_id = account["id"]
            db.execute("DELETE FROM customer_recovery WHERE user_id=?", (user_id,))
            db.execute("UPDATE users SET salt=?,password=? WHERE id=?", (salt, password_hash, user_id))
            db.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
            audit(db, user_id, "password_recovered", "ALL_SESSIONS_REVOKED")
    response = JSONResponse({"password_changed": True, "login_required": True})
    return response


@router.get("/parkflow-account.js", include_in_schema=False)
def account_javascript():
    return FileResponse(Path(__file__).parent / "static" / "account.js", media_type="application/javascript")


@router.post("/api/account/recovery/code")
async def issue_recovery_code(req: Request):
    payload = await body_values(req, {"current_password"}, "Enter your current password")
    password = payload["current_password"]
    if not valid_text(password, 10, 256):
        raise HTTPException(422, "Enter your current password")
    return await run_in_threadpool(update_code, req, password, True)


@router.delete("/api/account/recovery/code")
async def revoke_recovery_code(req: Request):
    payload = await body_values(req, {"current_password"}, "Enter your current password")
    password = payload["current_password"]
    if not valid_text(password, 10, 256):
        raise HTTPException(422, "Enter your current password")
    return await run_in_threadpool(update_code, req, password, False)


@router.post("/api/account/recovery/reset")
async def use_recovery_code(req: Request):
    payload = await body_values(req, {"email", "recovery_code", "new_password"}, "Enter email, recovery code and new password")
    email, code, password = (payload[k] for k in ("email", "recovery_code", "new_password"))
    if not valid_text(email, 5, 254) or "@" not in email:
        raise HTTPException(400, _DENIAL)
    if type(code) is not str or not _CODE.fullmatch(code.strip()):
        raise HTTPException(400, _DENIAL)
    if not valid_text(password, 12, 256):
        raise HTTPException(422, "Choose a new password from 12 to 256 characters")
    response=await run_in_threadpool(reset_password, email.strip().lower(), code.strip(), password)
    clear_auth_cookie(response,req)
    return response


@router.get("/api/account/settings")
def account_settings(req: Request):
    m = core()
    user = m.identity(req, role="customer")
    with closing(account_db()) as db:
        row = db.execute(
            """SELECT p.name,p.phone,u.email,u.salt,r.account_binding,r.expires_at
               FROM users u LEFT JOIN customer_profile_details p ON p.user_id=u.id
               LEFT JOIN customer_recovery r ON r.user_id=u.id WHERE u.id=?""",
            (user["id"],),
        ).fetchone()
    if row is None:
        raise HTTPException(401, "Login required")
    valid = row["expires_at"] is not None and row["expires_at"] > int(time.time()) and hmac.compare_digest(
        binding(m, row), row["account_binding"]
    )
    return {"name": row["name"], "phone": row["phone"],
            "recovery_code_enabled": valid, "recovery_code_expires_at": row["expires_at"] if valid else None}


def write_settings(req, name, phone):
    m = core()
    user = m.identity(req, role="customer")
    with closing(account_db()) as db:
        with db:
            db.execute("BEGIN IMMEDIATE")
            if active_account(db, m, req, user["id"]) is None:
                raise HTTPException(401, "Login required")
            db.execute(
                """INSERT INTO customer_profile_details (user_id,name,phone) VALUES (?,?,?)
                   ON CONFLICT(user_id) DO UPDATE SET name=excluded.name,phone=excluded.phone""",
                (user["id"], name, phone),
            )
            audit(db, user["id"], "customer_details_updated", "SUCCESS")
    return {"name": name, "phone": phone}


@router.patch("/api/account/settings")
async def update_account_settings(req: Request):
    payload = await body_values(req, {"name", "phone"}, "Send a name and phone or leave them blank")
    name, phone = payload["name"], payload["phone"]
    if name is not None:
        if type(name) is not str or len(name) > 120 or (name.strip() and not name.strip().isprintable()):
            raise HTTPException(422, "Enter a name of up to 120 printable characters")
        name = name.strip() or None
    if phone is not None:
        if type(phone) is not str or len(phone) > 32 or (phone.strip() and not _PHONE.fullmatch(phone.strip())):
            raise HTTPException(422, "Use a phone number in international format, such as +919876543210")
        phone = phone.strip() or None
    return await run_in_threadpool(write_settings, req, name, phone)
