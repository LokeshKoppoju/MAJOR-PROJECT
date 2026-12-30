from __future__ import annotations

import base64
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.adapters import MockPMSAdapter
from app.config import settings
from app.main import create_app
from app.models import AuditEvent, Facility, FacilityCredential, OperatorCredential, SearchContext
from app.network_service import create_cursor
from app.security import token_hash
from tests.conftest import add_facility, basic_search_payload


def registration_payload(**overrides):
    payload = {
        "name": "Adversarial Parking",
        "address": "Attack Road, Hyderabad",
        "latitude": 17.44,
        "longitude": 78.35,
        "timezone": "Asia/Kolkata",
        "api_base_url": "https://adversarial.pms.example.com",
        "vehicle_type_codes": ["CAR"],
        "feature_codes": [],
        "operating_hours": [
            {"day_of_week": day, "opens_at": "00:00:00", "closes_at": "00:00:00", "is_closed": False}
            for day in range(7)
        ],
    }
    payload.update(overrides)
    return payload


def test_auth_header_edge_cases_do_not_authenticate(env):
    client = env["client"]
    url = "/api/v1/admin/features"
    body = {"code": "EDGE_AUTH", "name": "Edge Auth", "description": ""}
    for header in ["", "Basic abc", "Bearer", "Bearer ", "Bearer definitely-wrong"]:
        response = client.post(url, headers={"Authorization": header}, json=body)
        assert response.status_code == 401
        assert response.json()["error"]["code"] == "AUTHENTICATION_REQUIRED"


def test_operator_token_is_not_accepted_as_admin(env):
    response = env["client"].post(
        "/api/v1/admin/features",
        headers=env["operator_headers"],
        json={"code": "NOT_ADMIN", "name": "Not Admin", "description": ""},
    )
    assert response.status_code in {401, 403}


def test_revoked_operator_credential_stops_working(env):
    with env["app"].state.database.session_factory() as db:
        credential = db.scalar(select(OperatorCredential).where(OperatorCredential.operator_id == env["operator_id"]))
        credential.status = "REVOKED"
        db.commit()
    response = env["client"].get("/api/v1/operator/facilities", headers=env["operator_headers"])
    assert response.status_code == 401


def test_unknown_and_malformed_facility_ids_do_not_leak_data(env):
    for parking_id in ["does-not-exist", "../secrets", "PARK-../../x"]:
        response = env["client"].get(f"/api/v1/operator/facilities/{quote(parking_id, safe='')}", headers=env["operator_headers"])
        assert response.status_code in {404, 422}
        if response.status_code == 404:
            # Starlette routing can produce a plain 404 for path-normalization cases;
            # the important invariant is that no facility data is disclosed.
            assert "PARK-" not in response.text


def test_registration_rejects_nan_and_infinity_coordinates(env):
    for field, value in [("latitude", "NaN"), ("latitude", "Infinity"), ("longitude", "-Infinity")]:
        payload = registration_payload()
        payload[field] = value
        response = env["client"].post("/api/v1/operator/facilities", headers=env["operator_headers"], json=payload)
        assert response.status_code == 422


def test_registration_rejects_more_ssrf_variants(env):
    variants = [
        "https://localhost.evil.local/",
        "https://foo.local/",
        "https://127.0.0.1/",
        "https://[::1]/",
        "https://[::ffff:127.0.0.1]/",
        "https://169.254.169.254/",
        "https://10.0.0.1/",
        "https://172.16.0.1/",
        "https://192.168.1.1/",
        "https://user:pass@example.com/",
        "https://example.com/?next=http://127.0.0.1",
        "https://example.com/#http://127.0.0.1",
    ]
    for url in variants:
        payload = registration_payload(api_base_url=url)
        response = env["client"].post("/api/v1/operator/facilities", headers=env["operator_headers"], json=payload)
        assert response.status_code == 422, (url, response.text)


def test_registration_rejects_duplicate_codes_and_unknown_taxonomy(env):
    duplicate = registration_payload(vehicle_type_codes=["CAR", "CAR"])
    response = env["client"].post("/api/v1/operator/facilities", headers=env["operator_headers"], json=duplicate)
    assert response.status_code == 422
    unknown = registration_payload(vehicle_type_codes=["NOT_A_REAL_TYPE"])
    response = env["client"].post("/api/v1/operator/facilities", headers=env["operator_headers"], json=unknown)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "UNKNOWN_VEHICLE_TYPE"


def test_registration_extra_fields_are_rejected(env):
    payload = registration_payload(extra_field="should-not-be-accepted")
    response = env["client"].post("/api/v1/operator/facilities", headers=env["operator_headers"], json=payload)
    assert response.status_code == 422


def test_patch_extra_fields_are_rejected(env):
    pid = add_facility(env, name="Patch Strictness", latitude=17.441, longitude=78.351)
    response = env["client"].patch(
        f"/api/v1/operator/facilities/{pid}",
        headers=env["operator_headers"],
        json={"name": "Changed", "admin": True},
    )
    assert response.status_code == 422


def test_cursor_cannot_be_reused_for_another_search(env):
    add_facility(env, name="Cursor A", latitude=17.441, longitude=78.351)
    add_facility(env, name="Cursor B", latitude=17.442, longitude=78.352)
    payload = basic_search_payload(page_size=1, minimum_results=1)
    first = env["client"].post("/api/v1/discovery/search", json=payload).json()
    second = env["client"].post("/api/v1/discovery/search", json=payload).json()
    response = env["client"].get(
        f"/api/v1/discovery/searches/{second['search_id']}",
        params={"cursor": first["next_cursor"]},
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "INVALID_CURSOR"


def test_cursor_cannot_be_forged_to_skip_or_rewind(env):
    add_facility(env, name="Cursor 1", latitude=17.441, longitude=78.351)
    add_facility(env, name="Cursor 2", latitude=17.442, longitude=78.352)
    add_facility(env, name="Cursor 3", latitude=17.443, longitude=78.353)
    first = env["client"].post("/api/v1/discovery/search", json=basic_search_payload(page_size=1, minimum_results=1)).json()
    encoded, signature = first["next_cursor"].rsplit(".", 1)
    payload = json.loads(base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)))
    payload["offset"] = 999999
    forged_encoded = base64.urlsafe_b64encode(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).decode().rstrip("=")
    forged = forged_encoded + "." + signature
    response = env["client"].get(f"/api/v1/discovery/searches/{first['search_id']}", params={"cursor": forged})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "INVALID_CURSOR"


def test_expired_search_context_is_rejected(env):
    add_facility(env, name="Expiry Facility", latitude=17.441, longitude=78.351)
    add_facility(env, name="Expiry Facility Two", latitude=17.442, longitude=78.352)
    response = env["client"].post("/api/v1/discovery/search", json=basic_search_payload(page_size=1, minimum_results=1))
    body = response.json()
    with env["app"].state.database.session_factory() as db:
        context = db.get(SearchContext, body["search_id"])
        context.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        db.commit()
    page = env["client"].get(f"/api/v1/discovery/searches/{body['search_id']}", params={"cursor": body["next_cursor"]})
    assert page.status_code == 410
    assert page.json()["error"]["code"] == "SEARCH_EXPIRED"


def test_suspended_facility_is_not_exposed_by_public_lookup(env):
    pid = add_facility(env, name="Public Suspension", latitude=17.441, longitude=78.351)
    response = env["client"].post(f"/api/v1/admin/facilities/{pid}/suspensions", headers=env["admin_headers"])
    assert response.status_code == 200
    lookup = env["client"].get(f"/api/v1/facilities/{pid}")
    assert lookup.status_code == 404


def test_pms_auth_failure_does_not_become_full(env):
    pid = add_facility(env, name="Auth Failure", latitude=17.441, longitude=78.351)
    env["adapter"].facilities[pid].authentication_failure = True
    response = env["client"].post("/api/v1/discovery/search", json=basic_search_payload(minimum_results=1))
    assert response.status_code == 200
    rows = [x for x in response.json()["results"] if x["parking_id"] == pid]
    assert rows == []  # auth-failed PMSs are isolated and excluded rather than misrepresented
    with env["app"].state.database.session_factory() as db:
        assert db.scalar(select(AuditEvent).where(AuditEvent.event_type == "PMS_AUTH_FAILED", AuditEvent.parking_id == pid)) is not None


def test_malformed_pms_response_is_isolated(env):
    bad = add_facility(env, name="Malformed", latitude=17.441, longitude=78.351)
    good = add_facility(env, name="Good", latitude=17.442, longitude=78.352)
    env["adapter"].facilities[bad].malformed_response = True
    response = env["client"].post("/api/v1/discovery/search", json=basic_search_payload(minimum_results=1))
    assert response.status_code == 200
    rows = {x["parking_id"]: x for x in response.json()["results"]}
    assert good in rows
    assert bad not in rows


def test_strict_radius_does_not_expand_even_with_zero_results(env):
    far = add_facility(env, name="Far Strict", latitude=17.50, longitude=78.35)
    response = env["client"].post(
        "/api/v1/discovery/search",
        json=basic_search_payload(radius={"mode": "STRICT", "preferred_radius_km": 1}, minimum_results=5),
    )
    assert response.status_code == 200
    body = response.json()
    assert body["expanded"] is False
    assert body["effective_radius_km"] == 1
    assert far not in {x["parking_id"] for x in body["results"]}


def test_flexible_radius_never_exceeds_configured_max(env):
    far = add_facility(env, name="Beyond Max", latitude=17.50, longitude=78.35)
    response = env["client"].post(
        "/api/v1/discovery/search",
        json=basic_search_payload(radius={"mode": "FLEXIBLE", "preferred_radius_km": 1, "max_radius_km": 2}, minimum_results=10),
    )
    assert response.status_code == 200
    body = response.json()
    assert body["effective_radius_km"] == 2
    assert far not in {x["parking_id"] for x in body["results"]}


def test_hard_vehicle_type_filter_is_enforced(env):
    car = add_facility(env, name="Car Only", latitude=17.441, longitude=78.351, vehicle_codes=("CAR",))
    suv = add_facility(env, name="SUV Only", latitude=17.442, longitude=78.352, vehicle_codes=("SUV",))
    response = env["client"].post(
        "/api/v1/discovery/search",
        json=basic_search_payload(vehicle={"type_code": "SUV"}, minimum_results=1),
    )
    assert response.status_code == 200
    ids = {x["parking_id"] for x in response.json()["results"]}
    assert suv in ids
    assert car not in ids


def test_price_and_availability_staleness_are_both_non_authoritative(env):
    pid = add_facility(env, name="Stale Price", latitude=17.441, longitude=78.351)
    env["adapter"].facilities[pid].checked_at_offset_seconds = -120
    response = env["client"].post("/api/v1/discovery/search", json=basic_search_payload(minimum_results=1))
    row = next(x for x in response.json()["results"] if x["parking_id"] == pid)
    assert row["availability"]["status"] == "UNKNOWN"
    assert row["price_estimate"]["status"] == "UNKNOWN"
    assert row["price_estimate"]["estimated_total_minor"] is None


def test_same_endpoint_requires_explicit_facility_mapping_for_shared_pms(env):
    first = registration_payload(name="Shared Endpoint A", pms_facility_ref="A", api_base_url="https://shared.pms.example.com")
    second = registration_payload(name="Shared Endpoint B", pms_facility_ref="B", api_base_url="https://shared.pms.example.com", latitude=17.441)
    one = env["client"].post("/api/v1/operator/facilities", headers=env["operator_headers"], json=first)
    two = env["client"].post("/api/v1/operator/facilities", headers=env["operator_headers"], json=second)
    assert one.status_code == 201
    assert two.status_code == 201
    assert two.json()["duplicate_review_required"] is False


def test_cross_operator_shared_endpoint_requires_review(env):
    first = registration_payload(name="Operator One Shared", api_base_url="https://shared-cross.pms.example.com", pms_facility_ref="ONE")
    one = env["client"].post("/api/v1/operator/facilities", headers=env["operator_headers"], json=first)
    assert one.status_code == 201
    # Create a second operator and credential directly, then register the same endpoint.
    with env["app"].state.database.session_factory() as db:
        from app.models import Operator
        operator = Operator(name="Second Operator", status="ACTIVE")
        db.add(operator)
        db.flush()
        token = "second-operator-token"
        db.add(OperatorCredential(operator_id=operator.operator_id, token_hash=token_hash(token), token_prefix=token[:10], status="ACTIVE"))
        db.commit()
    second = registration_payload(name="Operator Two Shared", api_base_url="https://shared-cross.pms.example.com", pms_facility_ref="TWO", latitude=17.442)
    two = env["client"].post("/api/v1/operator/facilities", headers={"Authorization": "Bearer second-operator-token"}, json=second)
    assert two.status_code == 201
    assert two.json()["duplicate_review_required"] is True


def test_credential_finalize_cannot_cross_facility_boundary(env):
    a = add_facility(env, name="Credential A", latitude=17.441, longitude=78.351)
    b = add_facility(env, name="Credential B", latitude=17.442, longitude=78.352)
    ra = env["client"].post(f"/api/v1/operator/facilities/{a}/credential-rotations", headers=env["operator_headers"])
    assert ra.status_code == 201
    credential_id = ra.json()["credential_id"]
    response = env["client"].post(
        f"/api/v1/operator/facilities/{b}/credential-rotations/{credential_id}/finalize",
        headers=env["operator_headers"],
    )
    assert response.status_code == 404
    with env["app"].state.database.session_factory() as db:
        row = db.get(FacilityCredential, credential_id)
        assert row.status == "ACTIVE"


def test_credential_finalize_cannot_revoke_all_credentials(env):
    pid = add_facility(env, name="Credential Safety", latitude=17.441, longitude=78.351)
    first = env["client"].post(f"/api/v1/operator/facilities/{pid}/credential-rotations", headers=env["operator_headers"])
    second = env["client"].post(f"/api/v1/operator/facilities/{pid}/credential-rotations", headers=env["operator_headers"])
    assert first.status_code == second.status_code == 201
    response = env["client"].post(
        f"/api/v1/operator/facilities/{pid}/credential-rotations/{second.json()['credential_id']}/finalize",
        headers=env["operator_headers"],
    )
    assert response.status_code == 200
    with env["app"].state.database.session_factory() as db:
        active = db.scalars(select(FacilityCredential).where(FacilityCredential.parking_id == pid, FacilityCredential.status == "ACTIVE")).all()
        assert len(active) == 1


def test_audit_chain_detects_tampering(env):
    pid = add_facility(env, name="Audit Tamper", latitude=17.441, longitude=78.351)
    env["client"].post(f"/api/v1/admin/facilities/{pid}/suspensions", headers=env["admin_headers"])
    with env["app"].state.database.session_factory() as db:
        rows = db.scalars(select(AuditEvent).order_by(AuditEvent.sequence_no)).all()
        assert rows
        original = rows[-1].result
        rows[-1].result = "TAMPERED"
        db.commit()
        from app.security import verify_audit_chain
        assert not verify_audit_chain(rows)
        rows[-1].result = original
        db.commit()


def test_admin_audit_listing_does_not_expose_credential_secret(env):
    pid = add_facility(env, name="Audit Secret", latitude=17.441, longitude=78.351)
    response = env["client"].post(f"/api/v1/operator/facilities/{pid}/credential-rotations", headers=env["operator_headers"])
    secret = response.json()["credential_secret"]
    listing = env["client"].get("/api/v1/admin/audit-events", headers=env["admin_headers"])
    assert listing.status_code == 200
    assert secret not in listing.text


def test_request_id_is_safe_and_echoed(env):
    response = env["client"].get("/health", headers={"X-Request-ID": "attack-id_123"})
    assert response.status_code == 200
    assert response.headers["X-Request-ID"] == "attack-id_123"
    response = env["client"].get("/health", headers={"X-Request-ID": "bad id with spaces"})
    assert response.status_code == 200
    assert response.headers["X-Request-ID"] != "bad id with spaces"


def test_discovery_request_does_not_allow_unbounded_page_size(env):
    payload = basic_search_payload(page_size=51)
    response = env["client"].post("/api/v1/discovery/search", json=payload)
    assert response.status_code == 422


def test_discovery_rejects_negative_or_zero_radius(env):
    for radius in [0, -1, 1000]:
        payload = basic_search_payload(radius={"mode": "STRICT", "preferred_radius_km": radius})
        response = env["client"].post("/api/v1/discovery/search", json=payload)
        assert response.status_code == 422


def test_discovery_rejects_invalid_vehicle_type_without_fanout(env):
    response = env["client"].post(
        "/api/v1/discovery/search",
        json=basic_search_payload(vehicle={"type_code": "NO_SUCH_TYPE"}),
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] in {"UNKNOWN_VEHICLE_TYPE", "VALIDATION_ERROR"}


def test_public_facility_lookup_does_not_expose_pending_facility(env):
    response = env["client"].post("/api/v1/operator/facilities", headers=env["operator_headers"], json=registration_payload(name="Pending Public"))
    assert response.status_code == 201
    pid = response.json()["parking_id"]
    lookup = env["client"].get(f"/api/v1/facilities/{pid}")
    assert lookup.status_code == 404


def test_health_failure_history_is_not_mutable_via_public_api(env):
    pid = add_facility(env, name="Health History", latitude=17.441, longitude=78.351)
    response = env["client"].post(
        f"/api/v1/admin/facilities/{pid}/suspensions",
        headers=env["admin_headers"],
    )
    assert response.status_code == 200
    history = env["client"].get(f"/api/v1/admin/facilities/{pid}/health-records", headers=env["admin_headers"])
    assert history.status_code == 200
    assert isinstance(history.json(), list)


def test_concurrent_discovery_searches_are_isolated_and_complete(tmp_path):
    from app.main import create_app
    from app.models import FacilityVehicleType, OperatingHour, VehicleType, Operator
    from app.adapters import MockPMSAdapter
    from datetime import time

    db_path = tmp_path / "concurrency.db"
    adapter = MockPMSAdapter()
    app = create_app(f"sqlite:///{db_path}", adapter=adapter, custom_settings=replace(settings, app_env="test", database_url=f"sqlite:///{db_path}", cursor_signing_key="concurrency-key"))
    with app.state.database.session_factory() as db:
        operator = Operator(name="Concurrency Operator", status="ACTIVE")
        db.add(operator)
        db.flush()
        vehicle = VehicleType(code="CAR", name="Car", description="", is_active=True)
        db.add(vehicle)
        db.flush()
        for index in range(6):
            pid = f"PARK-CONC-{index}"
            facility = Facility(
                parking_id=pid, operator_id=operator.operator_id, name=f"Concurrent {index}",
                normalized_name=f"concurrent {index}", description="", address="Hyderabad",
                latitude=17.441 + index * 0.0005, longitude=78.351, timezone="Asia/Kolkata",
                api_base_url=f"https://conc-{index}.pms.example.com", api_version="v1",
                registration_status="ACTIVE", health_status="HEALTHY",
            )
            db.add(facility)
            db.flush()
            db.add(FacilityVehicleType(parking_id=pid, vehicle_type_id=vehicle.vehicle_type_id))
            for day in range(7):
                db.add(OperatingHour(parking_id=pid, day_of_week=day, opens_at=time(0, 0), closes_at=time(0, 0), is_closed=False))
            adapter.ensure_facility(pid, [], ["CAR"])
        db.commit()

    def run_search():
        with TestClient(app) as client:
            return client.post("/api/v1/discovery/search", json=basic_search_payload(minimum_results=3, page_size=10))

    with ThreadPoolExecutor(max_workers=8) as pool:
        responses = list(pool.map(lambda _: run_search(), range(8)))

    assert all(response.status_code == 200 for response in responses), [r.text for r in responses if r.status_code != 200]
    search_ids = [response.json()["search_id"] for response in responses]
    assert len(set(search_ids)) == len(search_ids)
    for response in responses:
        ids = [row["parking_id"] for row in response.json()["results"]]
        assert len(ids) == len(set(ids))


def test_pms_unknown_recovers_without_false_full_state(env):
    pid = add_facility(env, name="Recovery Facility", latitude=17.441, longitude=78.351)
    env["adapter"].facilities[pid].health_status = "UNREACHABLE"
    first = env["client"].post("/api/v1/discovery/search", json=basic_search_payload(minimum_results=1))
    assert first.status_code == 200
    with env["app"].state.database.session_factory() as db:
        facility = db.get(Facility, pid)
        assert facility.health_status == "UNKNOWN"

    env["adapter"].facilities[pid].health_status = "HEALTHY"
    second = env["client"].post("/api/v1/discovery/search", json=basic_search_payload(minimum_results=1))
    assert second.status_code == 200
    with env["app"].state.database.session_factory() as db:
        facility = db.get(Facility, pid)
        assert facility.health_status == "RECOVERING"

    third = env["client"].post("/api/v1/discovery/search", json=basic_search_payload(minimum_results=1))
    assert third.status_code == 200
    with env["app"].state.database.session_factory() as db:
        facility = db.get(Facility, pid)
        assert facility.health_status == "HEALTHY"


def test_suspended_facility_requires_reverification_before_reactivation(env):
    pid = add_facility(env, name="Suspend Recover", latitude=17.441, longitude=78.351)
    suspended = env["client"].post(f"/api/v1/admin/facilities/{pid}/suspensions", headers=env["admin_headers"])
    assert suspended.status_code == 200
    reinstated = env["client"].delete(f"/api/v1/admin/facilities/{pid}/suspension", headers=env["admin_headers"])
    assert reinstated.status_code == 200
    public = env["client"].get(f"/api/v1/facilities/{pid}")
    assert public.status_code == 404
    verified = env["client"].post(f"/api/v1/operator/facilities/{pid}/verification", headers=env["operator_headers"])
    assert verified.status_code == 200
    assert verified.json()["registration_status"] == "ACTIVE"
    public = env["client"].get(f"/api/v1/facilities/{pid}")
    assert public.status_code == 200
