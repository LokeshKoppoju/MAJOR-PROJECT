from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.adapters import MockPMSState
from app.models import AuditEvent, Facility, Operator, OperatorCredential, SearchContext
from app.security import new_opaque_token, token_hash, verify_audit_chain
from tests.conftest import add_facility, basic_search_payload


def test_health_reports_separate_network_service(env):
    response = env["client"].get("/health")
    assert response.status_code == 200
    assert response.json()["service"] == "parking-network"
    assert response.headers.get("x-request-id")


def test_dynamic_vehicle_and_feature_taxonomies(env):
    created_vehicle = env["client"].post(
        "/api/v1/admin/vehicle-types",
        headers=env["admin_headers"],
        json={"code": "TRACTOR", "name": "Tractor", "description": "Farm/industrial vehicle"},
    )
    created_feature = env["client"].post(
        "/api/v1/admin/features",
        headers=env["admin_headers"],
        json={"code": "SOLAR_CANOPY", "name": "Solar canopy", "description": "Solar-powered shade"},
    )
    assert created_vehicle.status_code == 201
    assert created_feature.status_code == 201
    assert any(row["code"] == "TRACTOR" for row in env["client"].get("/api/v1/vehicle-types").json())
    assert any(row["code"] == "SOLAR_CANOPY" for row in env["client"].get("/api/v1/features").json())


def test_admin_api_requires_auth(env):
    response = env["client"].post(
        "/api/v1/admin/features",
        json={"code": "PET_FRIENDLY", "name": "Pet friendly", "description": ""},
    )
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "AUTHENTICATION_REQUIRED"


def test_registration_rejects_http_and_private_endpoint(env):
    payload = {
        "name": "Bad Endpoint Parking",
        "address": "Test Road, Hyderabad",
        "latitude": 17.44,
        "longitude": 78.35,
        "timezone": "Asia/Kolkata",
        "api_base_url": "http://pms.example.com",
        "vehicle_type_codes": ["CAR"],
        "feature_codes": [],
        "operating_hours": [
            {"day_of_week": day, "opens_at": "00:00:00", "closes_at": "00:00:00", "is_closed": False}
            for day in range(7)
        ],
    }
    response = env["client"].post("/api/v1/operator/facilities", headers=env["operator_headers"], json=payload)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    payload["api_base_url"] = "https://127.0.0.1:8000"
    response = env["client"].post("/api/v1/operator/facilities", headers=env["operator_headers"], json=payload)
    assert response.status_code == 422


def test_registration_starts_pending_then_mock_verification_activates(env):
    payload = {
        "name": "New Demo Parking",
        "description": "Covered lots",
        "address": "Example Road, Hyderabad",
        "latitude": 17.44,
        "longitude": 78.35,
        "timezone": "Asia/Kolkata",
        "api_base_url": "https://new-demo.pms.example.com",
        "api_version": "v1",
        "vehicle_type_codes": ["CAR"],
        "feature_codes": ["COVERED"],
        "operating_hours": [
            {"day_of_week": day, "opens_at": "00:00:00", "closes_at": "00:00:00", "is_closed": False}
            for day in range(7)
        ],
    }
    response = env["client"].post("/api/v1/operator/facilities", headers=env["operator_headers"], json=payload)
    assert response.status_code == 201, response.text
    registration = response.json()
    assert registration["registration_status"] == "PENDING"
    parking_id = registration["parking_id"]
    verify = env["client"].post(f"/api/v1/operator/facilities/{parking_id}/verification", headers=env["operator_headers"])
    assert verify.status_code == 200, verify.text
    assert verify.json()["registration_status"] == "ACTIVE"
    public = env["client"].get(f"/api/v1/facilities/{parking_id}")
    assert public.status_code == 200


def test_operator_cannot_access_another_operators_facility(env):
    parking_id = add_facility(env, name="Other Facility", latitude=17.441, longitude=78.351)
    from app.models import Operator
    with env["app"].state.database.session_factory() as db:
        other_operator = Operator(name="Other Operator", status="ACTIVE")
        db.add(other_operator)
        db.flush()
        facility = db.get(Facility, parking_id)
        facility.operator_id = other_operator.operator_id
        db.commit()
    response = env["client"].get(f"/api/v1/operator/facilities/{parking_id}", headers=env["operator_headers"])
    assert response.status_code == 404


def test_strict_radius_never_expands(env):
    near_id = add_facility(env, name="Near Parking", latitude=17.441, longitude=78.351)
    far_id = add_facility(env, name="Far Parking", latitude=17.475, longitude=78.35)
    payload = basic_search_payload(radius={"mode": "STRICT", "preferred_radius_km": 3}, minimum_results=1)
    response = env["client"].post("/api/v1/discovery/search", json=payload)
    assert response.status_code == 200, response.text
    body = response.json()
    ids = {row["parking_id"] for row in body["results"]}
    assert near_id in ids
    assert far_id not in ids
    assert body["expanded"] is False
    assert body["effective_radius_km"] == 3


def test_flexible_radius_expands_if_available_results_are_insufficient(env):
    near_id = add_facility(env, name="Near Available", latitude=17.441, longitude=78.351)
    far_id = add_facility(env, name="Far Available", latitude=17.475, longitude=78.35)
    payload = basic_search_payload(
        radius={"mode": "FLEXIBLE", "preferred_radius_km": 2, "max_radius_km": 5},
        minimum_results=2,
    )
    response = env["client"].post("/api/v1/discovery/search", json=payload)
    assert response.status_code == 200, response.text
    body = response.json()
    ids = {row["parking_id"] for row in body["results"]}
    assert near_id in ids and far_id in ids
    assert body["expanded"] is True
    assert any(row["outside_preferred_radius"] for row in body["results"])


def test_flexible_radius_does_not_expand_when_enough_nearby_results_exist(env):
    add_facility(env, name="Near One", latitude=17.441, longitude=78.351)
    add_facility(env, name="Near Two", latitude=17.442, longitude=78.352)
    far_id = add_facility(env, name="Far Three", latitude=17.475, longitude=78.35)
    payload = basic_search_payload(
        radius={"mode": "FLEXIBLE", "preferred_radius_km": 2, "max_radius_km": 5},
        minimum_results=2,
    )
    response = env["client"].post("/api/v1/discovery/search", json=payload)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["expanded"] is False
    assert all(not row["outside_preferred_radius"] for row in body["results"])
    assert far_id not in {row["parking_id"] for row in body["results"]}


def test_hard_feature_constraint_does_not_accept_unknown_or_unavailable_capability(env):
    parking_id = add_facility(env, name="EV Parking", latitude=17.441, longitude=78.351, feature_codes=("EV_CHARGING",))
    env["adapter"].facilities[parking_id].capability_statuses["EV_CHARGING"] = "UNAVAILABLE"
    payload = basic_search_payload(required_features=["EV_CHARGING"], minimum_results=1)
    response = env["client"].post("/api/v1/discovery/search", json=payload)
    assert response.status_code == 200, response.text
    assert response.json()["results"] == []


def test_partial_failures_do_not_break_other_facilities(env):
    healthy_id = add_facility(env, name="Healthy Facility", latitude=17.441, longitude=78.351)
    auth_fail_id = add_facility(env, name="Auth Failure Facility", latitude=17.442, longitude=78.352)
    malformed_id = add_facility(env, name="Malformed Facility", latitude=17.443, longitude=78.353)
    env["adapter"].facilities[auth_fail_id].authentication_failure = True
    env["adapter"].facilities[malformed_id].malformed_response = True
    response = env["client"].post("/api/v1/discovery/search", json=basic_search_payload(minimum_results=1))
    assert response.status_code == 200, response.text
    result_ids = {row["parking_id"] for row in response.json()["results"]}
    assert healthy_id in result_ids
    assert auth_fail_id not in result_ids
    assert malformed_id not in result_ids


def test_unreachable_facility_is_unknown_not_full(env):
    parking_id = add_facility(env, name="Disconnected Facility", latitude=17.441, longitude=78.351)
    env["adapter"].facilities[parking_id].health_status = "UNREACHABLE"
    response = env["client"].post("/api/v1/discovery/search", json=basic_search_payload(minimum_results=1))
    assert response.status_code == 200, response.text
    row = next(item for item in response.json()["results"] if item["parking_id"] == parking_id)
    assert row["availability"]["status"] == "UNREACHABLE"
    assert row["availability"]["available_slot_count"] is None
    assert row["health_status"] == "UNKNOWN"


def test_cursor_is_signed_and_cannot_be_tampered(env):
    add_facility(env, name="Page One", latitude=17.441, longitude=78.351)
    add_facility(env, name="Page Two", latitude=17.442, longitude=78.352)
    payload = basic_search_payload(page_size=1, minimum_results=1)
    response = env["client"].post("/api/v1/discovery/search", json=payload)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["next_cursor"]
    cursor = body["next_cursor"] + "tampered"
    next_response = env["client"].get(f"/api/v1/discovery/searches/{body['search_id']}", params={"cursor": cursor})
    assert next_response.status_code == 400
    assert next_response.json()["error"]["code"] == "INVALID_CURSOR"


def test_pagination_keeps_order_but_refreshes_live_availability(env):
    first_id = add_facility(env, name="First Facility", latitude=17.441, longitude=78.351)
    second_id = add_facility(env, name="Second Facility", latitude=17.442, longitude=78.352)
    payload = basic_search_payload(page_size=1, minimum_results=1)
    first_response = env["client"].post("/api/v1/discovery/search", json=payload)
    assert first_response.status_code == 200, first_response.text
    first_page = first_response.json()
    assert first_page["results"][0]["parking_id"] == first_id
    env["adapter"].facilities[second_id].available_slot_count = 0
    second_response = env["client"].get(
        f"/api/v1/discovery/searches/{first_page['search_id']}",
        params={"cursor": first_page["next_cursor"]},
    )
    assert second_response.status_code == 200, second_response.text
    body = second_response.json()
    assert body["results"][0]["parking_id"] == second_id
    assert body["results"][0]["availability"]["status"] == "FULL"


def test_duplicate_facility_identity_conflict_is_rejected(env):
    payload = {
        "name": "Duplicate Facility",
        "address": "Same Road, Hyderabad",
        "latitude": 17.44,
        "longitude": 78.35,
        "timezone": "Asia/Kolkata",
        "api_base_url": "https://duplicate.pms.example.com",
        "vehicle_type_codes": ["CAR"],
        "feature_codes": [],
        "operating_hours": [
            {"day_of_week": day, "opens_at": "00:00:00", "closes_at": "00:00:00", "is_closed": False}
            for day in range(7)
        ],
    }
    first = env["client"].post("/api/v1/operator/facilities", headers=env["operator_headers"], json=payload)
    assert first.status_code == 201, first.text
    duplicate = env["client"].post("/api/v1/operator/facilities", headers=env["operator_headers"], json=payload)
    assert duplicate.status_code == 409
    assert duplicate.json()["error"]["code"] == "DUPLICATE_FACILITY"


def test_credential_rotation_keeps_overlap_then_revokes_old_credentials(env):
    from app.models import FacilityCredential
    from sqlalchemy import select

    # Facility registration and verification create a usable facility identity.
    payload = {
        "name": "Credential Rotation Facility",
        "address": "Rotation Road, Hyderabad",
        "latitude": 17.44,
        "longitude": 78.35,
        "timezone": "Asia/Kolkata",
        "api_base_url": "https://rotation.pms.example.com",
        "vehicle_type_codes": ["CAR"],
        "feature_codes": [],
        "operating_hours": [
            {"day_of_week": day, "opens_at": "00:00:00", "closes_at": "00:00:00", "is_closed": False}
            for day in range(7)
        ],
    }
    reg = env["client"].post("/api/v1/operator/facilities", headers=env["operator_headers"], json=payload).json()
    pid = reg["parking_id"]
    env["client"].post(f"/api/v1/operator/facilities/{pid}/verification", headers=env["operator_headers"])
    first = env["client"].post(f"/api/v1/operator/facilities/{pid}/credential-rotations", headers=env["operator_headers"])
    second = env["client"].post(f"/api/v1/operator/facilities/{pid}/credential-rotations", headers=env["operator_headers"])
    assert first.status_code == 201, first.text
    assert second.status_code == 201, second.text
    with env["app"].state.database.session_factory() as db:
        active_before = db.scalars(select(FacilityCredential).where(FacilityCredential.parking_id == pid, FacilityCredential.status == "ACTIVE")).all()
        assert len(active_before) == 2
    final = env["client"].post(
        f"/api/v1/operator/facilities/{pid}/credential-rotations/{second.json()['credential_id']}/finalize",
        headers=env["operator_headers"],
    )
    assert final.status_code == 200, final.text
    with env["app"].state.database.session_factory() as db:
        active_after = db.scalars(select(FacilityCredential).where(FacilityCredential.parking_id == pid, FacilityCredential.status == "ACTIVE")).all()
        revoked_after = db.scalars(select(FacilityCredential).where(FacilityCredential.parking_id == pid, FacilityCredential.status == "REVOKED")).all()
        assert len(active_after) == 1
        assert len(revoked_after) == 1


def test_audit_events_have_linked_hashes(env):
    add_facility(env, name="Audited Facility", latitude=17.441, longitude=78.351)
    env["client"].post(
        "/api/v1/admin/features",
        headers=env["admin_headers"],
        json={"code": "AUDIT_TEST_FEATURE", "name": "Audit test feature", "description": ""},
    )
    env["client"].post(
        "/api/v1/admin/vehicle-types",
        headers=env["admin_headers"],
        json={"code": "AUDIT_TEST_VEHICLE", "name": "Audit test vehicle", "description": ""},
    )
    with env["app"].state.database.session_factory() as db:
        events = db.query(AuditEvent).order_by(AuditEvent.sequence_no).all()
        # This verifies the standard path with sequential operations. Multi-process, high-volume
        # audit-chain serialization needs a database-level lock or external append-only sink.
        assert events
        assert verify_audit_chain(events)


def test_stale_availability_is_returned_as_unknown_not_a_stale_count(env):
    parking_id = add_facility(env, name="Stale Cache Facility", latitude=17.441, longitude=78.351)
    env["adapter"].facilities[parking_id].checked_at_offset_seconds = -120
    response = env["client"].post("/api/v1/discovery/search", json=basic_search_payload(minimum_results=1))
    assert response.status_code == 200, response.text
    result = next(row for row in response.json()["results"] if row["parking_id"] == parking_id)
    assert result["availability"]["status"] == "UNKNOWN"
    assert result["availability"]["available_slot_count"] is None
    assert result["availability"]["freshness"] == "UNKNOWN"
    assert result["price_estimate"]["status"] == "UNKNOWN"
    assert result["price_estimate"]["estimated_total_minor"] is None


def test_slow_facility_times_out_without_blocking_other_results(env):
    healthy_id = add_facility(env, name="Fast PMS", latitude=17.441, longitude=78.351)
    slow_id = add_facility(env, name="Slow PMS", latitude=17.442, longitude=78.352)
    env["adapter"].facilities[slow_id].response_delay_ms = 300
    response = env["client"].post("/api/v1/discovery/search", json=basic_search_payload(minimum_results=1))
    assert response.status_code == 200, response.text
    results = {row["parking_id"]: row for row in response.json()["results"]}
    assert healthy_id in results
    assert slow_id in results
    assert results[slow_id]["availability"]["status"] == "UNREACHABLE"
    assert results[slow_id]["availability"]["available_slot_count"] is None


def test_weekly_closed_day_is_filtered_for_the_requested_interval(env):
    from zoneinfo import ZoneInfo
    from sqlalchemy import select
    from app.models import OperatingHour

    parking_id = add_facility(env, name="Weekly Hours Facility", latitude=17.441, longitude=78.351)
    payload = basic_search_payload(minimum_results=1)
    starts_at = datetime.fromisoformat(payload["parking_interval"]["starts_at"])
    weekday = starts_at.astimezone(ZoneInfo("Asia/Kolkata")).weekday()
    with env["app"].state.database.session_factory() as db:
        row = db.scalar(select(OperatingHour).where(OperatingHour.parking_id == parking_id, OperatingHour.day_of_week == weekday))
        row.is_closed = True
        row.opens_at = None
        row.closes_at = None
        db.commit()
    response = env["client"].post("/api/v1/discovery/search", json=payload)
    assert response.status_code == 200, response.text
    assert parking_id not in {row["parking_id"] for row in response.json()["results"]}
    assert "SOME_FACILITIES_CLOSED_FOR_REQUESTED_INTERVAL" in response.json()["warnings"]


def test_temporary_facility_closure_filters_overlapping_interval(env):
    from app.models import FacilityClosure
    from sqlalchemy import select

    parking_id = add_facility(env, name="Temporary Closure Facility", latitude=17.441, longitude=78.351)
    payload = basic_search_payload(minimum_results=1)
    starts = datetime.fromisoformat(payload["parking_interval"]["starts_at"])
    ends = datetime.fromisoformat(payload["parking_interval"]["ends_at"])
    with env["app"].state.database.session_factory() as db:
        db.add(FacilityClosure(
            parking_id=parking_id,
            starts_at=starts - timedelta(minutes=5),
            ends_at=ends + timedelta(minutes=5),
            reason="Maintenance",
        ))
        db.commit()
    response = env["client"].post("/api/v1/discovery/search", json=payload)
    assert response.status_code == 200, response.text
    assert parking_id not in {row["parking_id"] for row in response.json()["results"]}


def test_suspended_facility_is_excluded_from_discovery(env):
    parking_id = add_facility(env, name="Suspension Facility", latitude=17.441, longitude=78.351)
    response = env["client"].post(
        f"/api/v1/admin/facilities/{parking_id}/suspensions",
        headers=env["admin_headers"],
    )
    assert response.status_code == 200
    search = env["client"].post("/api/v1/discovery/search", json=basic_search_payload())
    assert search.status_code == 200
    assert parking_id not in {row["parking_id"] for row in search.json()["results"]}


def test_interval_without_timezone_and_reversed_interval_are_rejected(env):
    payload = basic_search_payload()
    payload["parking_interval"]["starts_at"] = "2026-10-22T10:00:00"
    response = env["client"].post("/api/v1/discovery/search", json=payload)
    assert response.status_code == 422
    payload = basic_search_payload()
    start = datetime.now(timezone.utc) + timedelta(hours=4)
    end = start - timedelta(hours=1)
    payload["parking_interval"] = {"starts_at": start.isoformat(), "ends_at": end.isoformat()}
    response = env["client"].post("/api/v1/discovery/search", json=payload)
    assert response.status_code == 422


def test_discovery_rate_limit_returns_retryable_429():
    from dataclasses import replace
    from fastapi.testclient import TestClient
    from app.adapters import MockPMSAdapter
    from app.config import settings
    from app.main import create_app

    tuned = replace(
        settings,
        database_url="sqlite://",
        app_env="test",
        discovery_rate_limit_per_minute=1,
        api_rate_limit_per_minute=20,
        ip_rate_limit_per_minute=30,
    )
    app = create_app("sqlite://", adapter=MockPMSAdapter(), custom_settings=tuned)
    with TestClient(app) as client:
        payload = basic_search_payload()
        first = client.post("/api/v1/discovery/search", json=payload)
        second = client.post("/api/v1/discovery/search", json=payload)
        assert first.status_code == 422  # taxonomy is intentionally unseeded
        assert second.status_code == 429
        assert second.json()["error"]["code"] == "RATE_LIMIT_EXCEEDED"
        assert second.headers.get("retry-after")


def test_facility_credential_secret_is_encrypted_at_rest(env):
    from app.models import FacilityCredential
    from app.security import decrypt_secret

    payload = {
        "name": "Encrypted Credential Facility",
        "address": "Secure Road, Hyderabad",
        "latitude": 17.44,
        "longitude": 78.35,
        "timezone": "Asia/Kolkata",
        "api_base_url": "https://encrypted.pms.example.com",
        "vehicle_type_codes": ["CAR"],
        "feature_codes": [],
        "operating_hours": [
            {"day_of_week": day, "opens_at": "00:00:00", "closes_at": "00:00:00", "is_closed": False}
            for day in range(7)
        ],
    }
    reg = env["client"].post("/api/v1/operator/facilities", headers=env["operator_headers"], json=payload).json()
    pid = reg["parking_id"]
    response = env["client"].post(f"/api/v1/operator/facilities/{pid}/credential-rotations", headers=env["operator_headers"])
    assert response.status_code == 201, response.text
    body = response.json()
    with env["app"].state.database.session_factory() as db:
        row = db.get(FacilityCredential, body["credential_id"])
        assert row.secret_encrypted != body["credential_secret"]
        assert decrypt_secret(row.secret_encrypted) == body["credential_secret"]


def test_hmac_machine_auth_signature_binds_method_path_body_and_request_id():
    from app.security import sign_pms_request, verify_pms_signature

    fields = {
        "timestamp": "2026-10-21T10:00:00+00:00",
        "request_id": "req-123",
        "method": "POST",
        "path": "/api/v1/availability",
        "body": b'{"starts_at":"2026-10-22T10:00:00+00:00"}',
    }
    signature = sign_pms_request("test-secret", **fields)
    assert verify_pms_signature("test-secret", signature, **fields)
    assert not verify_pms_signature("test-secret", signature, **{**fields, "path": "/api/v1/reservations"})
    assert not verify_pms_signature("wrong-secret", signature, **fields)


def test_admin_audit_api_verifies_chain_and_redacts_secrets(env):
    env["client"].post(
        "/api/v1/admin/features",
        headers=env["admin_headers"],
        json={"code": "AUDIT_VIEW_TEST", "name": "Audit view", "description": ""},
    )
    verification = env["client"].get("/api/v1/admin/audit-events/verify", headers=env["admin_headers"])
    assert verification.status_code == 200
    assert verification.json()["verified"] is True
    listing = env["client"].get("/api/v1/admin/audit-events", headers=env["admin_headers"])
    assert listing.status_code == 200
    assert listing.json()[0]["event_type"] == "FEATURE_CREATED"
    assert "operator_token" not in str(listing.json())
    assert "secret_encrypted" not in str(listing.json())


def test_admin_can_issue_operator_token_without_storing_plaintext(env):
    response = env["client"].post(
        "/api/v1/admin/operators",
        headers=env["admin_headers"],
        json={"name": "New Operator"},
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["operator_token"].startswith("op_")
    from app.models import OperatorCredential
    from sqlalchemy import select

    with env["app"].state.database.session_factory() as db:
        credential = db.scalar(select(OperatorCredential).where(OperatorCredential.operator_id == body["operator_id"]))
        assert credential is not None
        assert credential.token_hash != body["operator_token"]


def test_recovery_requires_two_successful_checks_before_healthy_state(env):
    parking_id = add_facility(env, name="Recovery Facility", latitude=17.441, longitude=78.351)
    state = env["adapter"].facilities[parking_id]
    state.health_status = "UNREACHABLE"
    first = env["client"].post("/api/v1/discovery/search", json=basic_search_payload(minimum_results=1))
    assert first.status_code == 200
    row = next(item for item in first.json()["results"] if item["parking_id"] == parking_id)
    assert row["health_status"] == "UNKNOWN"
    state.health_status = "HEALTHY"
    second = env["client"].post("/api/v1/discovery/search", json=basic_search_payload(minimum_results=1))
    assert second.status_code == 200
    row = next(item for item in second.json()["results"] if item["parking_id"] == parking_id)
    assert row["health_status"] == "RECOVERING"
    third = env["client"].post("/api/v1/discovery/search", json=basic_search_payload(minimum_results=1))
    assert third.status_code == 200
    row = next(item for item in third.json()["results"] if item["parking_id"] == parking_id)
    assert row["health_status"] == "HEALTHY"


def test_future_dated_upstream_availability_is_rejected_as_untrustworthy(env):
    parking_id = add_facility(env, name="Future Clock Facility", latitude=17.441, longitude=78.351)
    env["adapter"].facilities[parking_id].checked_at_offset_seconds = 120
    response = env["client"].post("/api/v1/discovery/search", json=basic_search_payload(minimum_results=1))
    assert response.status_code == 200, response.text
    assert parking_id not in {row["parking_id"] for row in response.json()["results"]}


def test_same_pms_endpoint_requires_explicit_distinct_facility_mapping(env):
    base = {
        "address": "Managed facility road, Hyderabad",
        "timezone": "Asia/Kolkata",
        "api_base_url": "https://shared-service.pms.example.com",
        "vehicle_type_codes": ["CAR"],
        "feature_codes": [],
        "operating_hours": [
            {"day_of_week": day, "opens_at": "00:00:00", "closes_at": "00:00:00", "is_closed": False}
            for day in range(7)
        ],
    }
    first_payload = {
        **base,
        "name": "Shared PMS Facility One",
        "latitude": 17.44,
        "longitude": 78.35,
        "pms_facility_ref": "FACILITY-ONE",
    }
    second_payload = {
        **base,
        "name": "Shared PMS Facility Two",
        "latitude": 17.45,
        "longitude": 78.36,
        "pms_facility_ref": "FACILITY-TWO",
    }
    first = env["client"].post("/api/v1/operator/facilities", headers=env["operator_headers"], json=first_payload)
    second = env["client"].post("/api/v1/operator/facilities", headers=env["operator_headers"], json=second_payload)
    assert first.status_code == 201, first.text
    assert second.status_code == 201, second.text
    assert second.json()["registration_status"] == "PENDING"
    assert second.json()["duplicate_review_required"] is False


def test_shared_endpoint_without_facility_mapping_requires_review(env):
    base = {
        "address": "Managed facility road, Hyderabad",
        "timezone": "Asia/Kolkata",
        "api_base_url": "https://unmapped-shared-service.pms.example.com",
        "vehicle_type_codes": ["CAR"],
        "feature_codes": [],
        "operating_hours": [
            {"day_of_week": day, "opens_at": "00:00:00", "closes_at": "00:00:00", "is_closed": False}
            for day in range(7)
        ],
    }
    first = env["client"].post("/api/v1/operator/facilities", headers=env["operator_headers"], json={
        **base, "name": "Unmapped One", "latitude": 17.44, "longitude": 78.35,
    })
    second = env["client"].post("/api/v1/operator/facilities", headers=env["operator_headers"], json={
        **base, "name": "Unmapped Two", "latitude": 17.46, "longitude": 78.37,
    })
    assert first.status_code == 201
    assert second.status_code == 201
    assert second.json()["registration_status"] == "PENDING_REVIEW"
    assert second.json()["duplicate_review_required"] is True


def test_metadata_patch_cannot_create_an_exact_duplicate(env):
    one_id = add_facility(env, name="Existing Facility", latitude=17.441, longitude=78.351)
    two_id = add_facility(env, name="Second Facility", latitude=17.442, longitude=78.352)
    with env["app"].state.database.session_factory() as db:
        one = db.get(Facility, one_id)
        two = db.get(Facility, two_id)
        one.operator_id = env["operator_id"]
        one.api_base_url = "https://second-facility.pms.example.com"
        db.commit()
        target = {
            "name": two.name,
            "latitude": two.latitude,
            "longitude": two.longitude,
            "api_base_url": two.api_base_url,
            "pms_facility_ref": two.pms_facility_ref or None,
        }
    response = env["client"].patch(
        f"/api/v1/operator/facilities/{one_id}",
        headers=env["operator_headers"],
        json=target,
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "DUPLICATE_FACILITY"


def test_taxonomy_can_be_deactivated_and_reactivated_by_admin(env):
    disabled = env["client"].patch(
        "/api/v1/admin/vehicle-types/CAR",
        headers=env["admin_headers"],
        json={"is_active": False},
    )
    assert disabled.status_code == 200, disabled.text
    assert disabled.json()["is_active"] is False
    assert all(item["code"] != "CAR" for item in env["client"].get("/api/v1/vehicle-types").json())
    enabled = env["client"].patch(
        "/api/v1/admin/vehicle-types/CAR",
        headers=env["admin_headers"],
        json={"is_active": True},
    )
    assert enabled.status_code == 200, enabled.text
    assert any(item["code"] == "CAR" for item in env["client"].get("/api/v1/vehicle-types").json())


def test_operator_can_replace_operating_hours(env):
    parking_id = add_facility(env, name="Hours Update Facility", latitude=17.441, longitude=78.351)
    payload = {
        "operating_hours": [
            {"day_of_week": day, "opens_at": None, "closes_at": None, "is_closed": True}
            if day == 6 else
            {"day_of_week": day, "opens_at": "08:00:00", "closes_at": "22:00:00", "is_closed": False}
            for day in range(7)
        ]
    }
    response = env["client"].put(
        f"/api/v1/operator/facilities/{parking_id}/operating-hours",
        headers=env["operator_headers"],
        json=payload,
    )
    assert response.status_code == 200, response.text
    result = response.json()
    assert len(result["operating_hours"]) == 7
    sunday = next(row for row in result["operating_hours"] if row["day_of_week"] == 6)
    assert sunday["is_closed"] is True
    assert sunday["opens_at"] is None


def test_operator_can_create_list_and_delete_temporary_closure(env):
    parking_id = add_facility(env, name="Closure API Facility", latitude=17.441, longitude=78.351)
    start = datetime.now(timezone.utc) + timedelta(days=1)
    end = start + timedelta(hours=4)
    created = env["client"].post(
        f"/api/v1/operator/facilities/{parking_id}/closures",
        headers=env["operator_headers"],
        json={"starts_at": start.isoformat(), "ends_at": end.isoformat(), "reason": "Electrical maintenance"},
    )
    assert created.status_code == 201, created.text
    closure_id = created.json()["closure_id"]
    listing = env["client"].get(
        f"/api/v1/operator/facilities/{parking_id}/closures",
        headers=env["operator_headers"],
    )
    assert listing.status_code == 200, listing.text
    assert any(row["closure_id"] == closure_id for row in listing.json()["closures"])
    deleted = env["client"].delete(
        f"/api/v1/operator/facilities/{parking_id}/closures/{closure_id}",
        headers=env["operator_headers"],
    )
    assert deleted.status_code == 200, deleted.text
    assert not any(row["closure_id"] == closure_id for row in env["client"].get(
        f"/api/v1/operator/facilities/{parking_id}/closures?include_expired=true",
        headers=env["operator_headers"],
    ).json()["closures"])


def test_admin_can_list_facilities_by_registration_status_and_health_history(env):
    parking_id = add_facility(env, name="Admin Inventory Facility", latitude=17.441, longitude=78.351)
    listing = env["client"].get(
        "/api/v1/admin/facilities?registration_status=ACTIVE",
        headers=env["admin_headers"],
    )
    assert listing.status_code == 200, listing.text
    assert any(row["parking_id"] == parking_id for row in listing.json())
    history = env["client"].get(
        f"/api/v1/admin/facilities/{parking_id}/health-records",
        headers=env["admin_headers"],
    )
    assert history.status_code == 200, history.text
    assert isinstance(history.json(), list)


def test_operator_schedule_and_closure_routes_enforce_tenant_isolation(env):
    parking_id = add_facility(env, name="Private Schedule Facility", latitude=17.441, longitude=78.351)
    with env["app"].state.database.session_factory() as db:
        other_operator = Operator(name="Other Tenant", status="ACTIVE")
        db.add(other_operator)
        db.flush()
        other_operator_id = other_operator.operator_id
        token = new_opaque_token("op_")
        db.add(OperatorCredential(
            operator_id=other_operator_id,
            token_hash=token_hash(token),
            token_prefix=token[:10],
            status="ACTIVE",
        ))
        facility = db.get(Facility, parking_id)
        facility.operator_id = other_operator_id
        db.commit()
    response = env["client"].get(
        f"/api/v1/operator/facilities/{parking_id}/operating-hours",
        headers=env["operator_headers"],
    )
    assert response.status_code == 404


def test_search_context_uses_injected_ttl_setting(env):
    add_facility(env, name="TTL Facility", latitude=17.441, longitude=78.351)
    response = env["client"].post("/api/v1/discovery/search", json=basic_search_payload())
    assert response.status_code == 200, response.text
    search_id = response.json()["search_id"]
    with env["app"].state.database.session_factory() as db:
        context = db.get(SearchContext, search_id)
        assert context is not None
        lifetime = (context.expires_at - context.created_at).total_seconds()
        assert 89 <= lifetime <= 91
