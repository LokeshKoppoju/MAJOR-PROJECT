import os
import tempfile
from pathlib import Path

# Configure an isolated database before importing application modules. A per-process
# filename avoids test runs deleting/locking another process's SQLite database.
os.environ["APP_ENV"] = "test"
_TEST_DB_PATH = (Path(tempfile.gettempdir()) / f"parking_management_service_tests_{os.getpid()}.db").resolve()
for _suffix in ("", "-wal", "-shm"):
    Path(f"{_TEST_DB_PATH}{_suffix}").unlink(missing_ok=True)
os.environ["DATABASE_URL"] = f"sqlite:///{_TEST_DB_PATH.as_posix()}"
os.environ["ENABLE_DEV_AUTH"] = "true"
os.environ["ENABLE_BACKGROUND_WORKER"] = "false"
os.environ["DEVICE_API_TOKEN"] = "test-device-token-which-is-long-enough"
os.environ["JWT_SECRET"] = "test-jwt-secret-key-with-more-than-32-characters"
os.environ["HOLD_MINUTES"] = "5"

import pytest
from fastapi.testclient import TestClient

from app.database import Base, engine, init_db, SessionLocal
from app.main import app
from app.security import create_token
from app.services.parking_service import seed_facility


@pytest.fixture
def client():
    Base.metadata.drop_all(engine)
    init_db()
    with SessionLocal() as db:
        seed_facility(db)
    with TestClient(app) as test_client:
        yield test_client


def auth(subject="customer-1", role="CUSTOMER"):
    return {"Authorization": f"Bearer {create_token(subject, role)}"}


def device_headers():
    return {"X-Device-Token": os.environ["DEVICE_API_TOKEN"]}


@pytest.fixture
def helpers(client):
    def create_slot(code, *, vehicle_type="CAR", features=None, price=None):
        response = client.post("/slots", headers=auth("staff-1", "STAFF"), json={
            "slot_code": code, "vehicle_type": vehicle_type,
            "features": features or [], "price_per_hour": price,
        })
        assert response.status_code == 201, response.text
        return response.json()

    def create_vehicle(user="customer-1", plate="TS09AB1234", vehicle_type="CAR"):
        response = client.post("/vehicles", headers=auth(user, "CUSTOMER"), json={
            "plate_number": plate, "vehicle_type": vehicle_type,
        })
        assert response.status_code in (200, 201), response.text
        return response.json()

    def hold_and_pay(user, vehicle, slot, start, end):
        hold_response = client.post("/reservations/hold", headers=auth(user, "CUSTOMER"), json={
            "vehicle_id": vehicle["vehicle_id"], "slot_code": slot,
            "start_at": start.isoformat(), "end_at": end.isoformat(),
        })
        assert hold_response.status_code == 201, hold_response.text
        pay_response = client.post(f"/reservations/{hold_response.json()['reservation_id']}/payment",
                                   headers=auth(user, "CUSTOMER"))
        assert pay_response.status_code == 200, pay_response.text
        return hold_response.json(), pay_response.json()

    return {"create_slot": create_slot, "create_vehicle": create_vehicle, "hold_and_pay": hold_and_pay}
