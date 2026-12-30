import base64
import hashlib
import hmac
import json
import os
import time
import uuid
from urllib.parse import urlencode

from app.config import settings
from app.models import GatewayServiceTokenUse
from app.database import SessionLocal


def _b64(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def service_token(jti=None, *, method="GET", path="/vehicles", params=None, body=b""):
    secret = "test-service-replay-secret-that-is-long-enough"
    os.environ["PARKFLOW_SERVICE_KEY"] = secret
    now = int(time.time())
    query = urlencode(params, doseq=True) if params else ""
    target = path + (("?" + query) if query else "")
    canonical = "\n".join((method.upper(), target, hashlib.sha256(body).hexdigest()))
    scope = hashlib.sha256(canonical.encode()).hexdigest()
    header = _b64(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode())
    payload = _b64(json.dumps({"iss": "parkflow-gateway", "aud": settings.facility_id,
                              "sub": "gateway-customer", "role": "CUSTOMER", "scope": scope,
                              "iat": now, "exp": now + 60, "jti": jti or uuid.uuid4().hex},
                             separators=(",", ":")).encode())
    signature = _b64(hmac.new(secret.encode(), f"{header}.{payload}".encode(), hashlib.sha256).digest())
    return f"{header}.{payload}.{signature}"


def test_gateway_service_token_is_one_use_and_replay_is_rejected(client):
    token = service_token()
    headers = {"Authorization": f"Bearer {token}"}
    first = client.get("/vehicles", headers=headers)
    assert first.status_code == 200, first.text
    replay = client.get("/vehicles", headers=headers)
    assert replay.status_code == 401
    assert "replay" in replay.json()["detail"].lower()
    with SessionLocal() as db:
        assert db.query(GatewayServiceTokenUse).count() == 1


def test_expired_service_token_is_rejected_before_jti_is_recorded(client):
    secret = "test-service-replay-secret-that-is-long-enough"
    os.environ["PARKFLOW_SERVICE_KEY"] = secret
    now = int(time.time())
    header = _b64(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    payload = _b64(json.dumps({"iss": "parkflow-gateway", "aud": settings.facility_id,
                              "sub": "gateway-customer", "role": "CUSTOMER",
                              "iat": now - 120, "exp": now - 60, "jti": uuid.uuid4().hex}).encode())
    signature = _b64(hmac.new(secret.encode(), f"{header}.{payload}".encode(), hashlib.sha256).digest())
    response = client.get("/vehicles", headers={"Authorization": f"Bearer {header}.{payload}.{signature}"})
    assert response.status_code == 401
    with SessionLocal() as db:
        assert db.query(GatewayServiceTokenUse).count() == 0


def test_gateway_service_token_is_bound_to_method_and_path(client):
    token = service_token(method="GET", path="/vehicles")
    headers = {"Authorization": f"Bearer {token}"}
    wrong_path = client.get("/slots", headers=headers)
    assert wrong_path.status_code == 401
    assert "scope" in wrong_path.json()["detail"].lower()
    correct = client.get("/vehicles", headers=headers)
    assert correct.status_code == 200, correct.text


def test_gateway_service_token_is_bound_to_query_string(client):
    token = service_token(method="GET", path="/reservations", params={"limit": 1})
    headers = {"Authorization": f"Bearer {token}"}
    response = client.get("/reservations?limit=2", headers=headers)
    assert response.status_code == 401
    assert "scope" in response.json()["detail"].lower()


def test_gateway_service_token_is_bound_to_exact_request_body(client):
    token = service_token(method="POST", path="/vehicles", body=b'{"plate_number":"TS09AB1234","vehicle_type":"CAR"}')
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    response = client.post("/vehicles", headers=headers,
                           content=b'{"plate_number":"TS09AB9999","vehicle_type":"CAR"}')
    assert response.status_code == 401
    assert "scope" in response.json()["detail"].lower()
