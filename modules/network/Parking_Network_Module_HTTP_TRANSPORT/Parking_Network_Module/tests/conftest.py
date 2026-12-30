from __future__ import annotations

from dataclasses import replace
from datetime import time
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.adapters import MockPMSAdapter
from app.config import settings
from app.main import create_app
from app.models import (
    Facility,
    FacilityFeature,
    FacilityVehicleType,
    Feature,
    OperatingHour,
    Operator,
    OperatorCredential,
    VehicleType,
)
from app.security import token_hash

ADMIN_TOKEN = "test-admin-token"
OPERATOR_TOKEN = "test-operator-token"


@pytest.fixture
def env():
    adapter = MockPMSAdapter()
    test_settings = replace(
        settings,
        app_env="test",
        database_url="sqlite://",
        admin_token=ADMIN_TOKEN,
        cursor_signing_key="unit-test-cursor-key",
        max_discovery_radius_km=25,
        max_candidates_per_search=100,
        max_page_size=50,
        max_pms_concurrency=20,
        pms_request_timeout_seconds=0.15,
        discovery_deadline_seconds=2.0,
        availability_fresh_seconds=30,
        availability_unknown_seconds=60,
        search_context_ttl_seconds=90,
    )
    app = create_app("sqlite://", adapter=adapter, custom_settings=test_settings)
    client = TestClient(app)
    with app.state.database.session_factory() as db:
        operator = Operator(name="Test Operator", status="ACTIVE")
        db.add(operator)
        db.flush()
        db.add(OperatorCredential(
            operator_id=operator.operator_id,
            token_hash=token_hash(OPERATOR_TOKEN),
            token_prefix=OPERATOR_TOKEN[:10],
            status="ACTIVE",
        ))
        vehicle_codes = ["CAR", "SUV", "BUS", "TRUCK", "ELECTRIC_SCOOTER"]
        vehicles = {}
        for code in vehicle_codes:
            row = VehicleType(code=code, name=code.replace("_", " ").title(), description="test", is_active=True)
            db.add(row)
            db.flush()
            vehicles[code] = row
        feature_codes = ["COVERED", "EV_CHARGING", "ACCESSIBLE", "SECURITY"]
        features = {}
        for code in feature_codes:
            row = Feature(code=code, name=code.replace("_", " ").title(), description="test", is_active=True)
            db.add(row)
            db.flush()
            features[code] = row
        db.commit()
        operator_id = operator.operator_id
        vehicle_id_by_code = {k: v.vehicle_type_id for k, v in vehicles.items()}
        feature_id_by_code = {k: v.feature_id for k, v in features.items()}
    data = {
        "app": app,
        "client": client,
        "adapter": adapter,
        "operator_id": operator_id,
        "vehicle_ids": vehicle_id_by_code,
        "feature_ids": feature_id_by_code,
        "admin_headers": {"Authorization": f"Bearer {ADMIN_TOKEN}"},
        "operator_headers": {"Authorization": f"Bearer {OPERATOR_TOKEN}"},
    }
    yield data
    client.close()


def add_facility(
    env,
    *,
    name: str,
    latitude: float,
    longitude: float,
    vehicle_codes: tuple[str, ...] = ("CAR",),
    feature_codes: tuple[str, ...] = (),
    registration_status: str = "ACTIVE",
    api_base_url: str | None = None,
):
    with env["app"].state.database.session_factory() as db:
        parking_id = "PARK-" + uuid4().hex[:8].upper()
        facility = Facility(
            parking_id=parking_id,
            operator_id=env["operator_id"],
            name=name,
            normalized_name=" ".join(name.lower().split()),
            description="Test facility",
            address=f"{name}, Hyderabad",
            latitude=latitude,
            longitude=longitude,
            timezone="Asia/Kolkata",
            api_base_url=api_base_url or f"https://{parking_id.lower()}.pms.example.com",
            api_version="v1",
            registration_status=registration_status,
            health_status="HEALTHY",
        )
        db.add(facility)
        db.flush()
        for code in vehicle_codes:
            db.add(FacilityVehicleType(parking_id=parking_id, vehicle_type_id=env["vehicle_ids"][code]))
        for code in feature_codes:
            db.add(FacilityFeature(
                parking_id=parking_id,
                feature_id=env["feature_ids"][code],
                support_status="SUPPORTED",
                operational_status="UNKNOWN",
            ))
        for day in range(7):
            db.add(OperatingHour(
                parking_id=parking_id,
                day_of_week=day,
                opens_at=time(0, 0),
                closes_at=time(0, 0),
                is_closed=False,
            ))
        db.commit()
    env["adapter"].ensure_facility(parking_id, list(feature_codes), list(vehicle_codes))
    return parking_id


def basic_search_payload(**overrides):
    from datetime import datetime, timedelta, timezone

    start = datetime.now(timezone.utc) + timedelta(hours=2)
    end = start + timedelta(hours=2)
    payload = {
        "origin": {"latitude": 17.44, "longitude": 78.35},
        "radius": {"mode": "STRICT", "preferred_radius_km": 3},
        "vehicle": {"type_code": "CAR"},
        "required_features": [],
        "parking_interval": {"starts_at": start.isoformat(), "ends_at": end.isoformat()},
        "minimum_results": 3,
        "page_size": 10,
    }
    payload.update(overrides)
    return payload
