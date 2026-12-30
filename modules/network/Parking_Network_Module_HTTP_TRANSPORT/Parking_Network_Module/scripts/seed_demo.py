from __future__ import annotations

import argparse
from datetime import time
from uuid import uuid4

from sqlalchemy import select

from app.config import settings
from app.database import create_database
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
from app.security import new_opaque_token, token_hash, write_audit

VEHICLE_TYPES = [
    ("CAR", "Car"),
    ("MOTORCYCLE", "Motorcycle"),
    ("SCOOTER", "Scooter"),
    ("SUV", "Sport utility vehicle"),
    ("VAN", "Van"),
    ("PICKUP_TRUCK", "Pickup truck"),
    ("TRUCK", "Truck"),
    ("HEAVY_TRUCK", "Heavy truck"),
    ("BUS", "Bus"),
    ("MINI_BUS", "Mini bus"),
    ("AUTO_RICKSHAW", "Auto rickshaw"),
    ("RV", "Recreational vehicle"),
    ("DELIVERY_VAN", "Delivery van"),
]
FEATURES = [
    ("EV_CHARGING", "EV charging"),
    ("FAST_CHARGING", "Fast EV charging"),
    ("COVERED", "Covered parking"),
    ("ACCESSIBLE", "Accessible parking"),
    ("VALET", "Valet service"),
    ("CAR_WASH", "Car wash"),
    ("SECURITY", "Security monitoring"),
]


def main() -> None:
    parser = argparse.ArgumentParser(description="Seed extensible Network taxonomies and demo facilities.")
    parser.add_argument("--no-demo-facilities", action="store_true", help="Seed taxonomies and operator only")
    args = parser.parse_args()

    database = create_database(settings.database_url)
    with database.session_factory() as db:
        for code, name in VEHICLE_TYPES:
            if db.scalar(select(VehicleType).where(VehicleType.code == code)) is None:
                db.add(VehicleType(code=code, name=name, description="Extensible seeded vehicle taxonomy", is_active=True))
        for code, name in FEATURES:
            if db.scalar(select(Feature).where(Feature.code == code)) is None:
                db.add(Feature(code=code, name=name, description="Extensible seeded facility feature", is_active=True))
        db.flush()

        operator = db.scalar(select(Operator).where(Operator.name == "Demo Operator"))
        if operator is None:
            operator = Operator(name="Demo Operator", status="ACTIVE")
            db.add(operator)
            db.flush()
            token = new_opaque_token("op_")
            db.add(OperatorCredential(
                operator_id=operator.operator_id,
                token_hash=token_hash(token),
                token_prefix=token[:10],
                status="ACTIVE",
            ))
            print("Demo operator token (shown once; save it now):")
            print(token)

        if not args.no_demo_facilities and db.scalar(select(Facility.parking_id).limit(1)) is None:
            car = db.scalar(select(VehicleType).where(VehicleType.code == "CAR"))
            suv = db.scalar(select(VehicleType).where(VehicleType.code == "SUV"))
            feature_by_code = {row.code: row for row in db.scalars(select(Feature)).all()}
            demo_rows = [
                {
                    "name": "Central Metro Parking",
                    "address": "Central Metro Road, Hyderabad",
                    "latitude": 17.4408,
                    "longitude": 78.3489,
                    "features": ["COVERED", "EV_CHARGING", "SECURITY"],
                },
                {
                    "name": "Lakeview Public Parking",
                    "address": "Lakeview Avenue, Hyderabad",
                    "latitude": 17.4510,
                    "longitude": 78.3590,
                    "features": ["COVERED", "ACCESSIBLE"],
                },
                {
                    "name": "Westside EV Parking",
                    "address": "Westside Road, Hyderabad",
                    "latitude": 17.4680,
                    "longitude": 78.3700,
                    "features": ["EV_CHARGING", "FAST_CHARGING", "COVERED"],
                },
            ]
            for item in demo_rows:
                parking_id = "PARK-" + uuid4().hex[:8].upper()
                facility = Facility(
                    parking_id=parking_id,
                    operator_id=operator.operator_id,
                    name=item["name"],
                    normalized_name=" ".join(item["name"].lower().split()),
                    description="Seeded discovery demonstration facility",
                    address=item["address"],
                    latitude=item["latitude"],
                    longitude=item["longitude"],
                    timezone="Asia/Kolkata",
                    api_base_url=f"https://{parking_id.lower()}.pms.example.com",
                    api_version="v1",
                    registration_status="ACTIVE",
                    health_status="HEALTHY",
                    duplicate_review_required=False,
                )
                db.add(facility)
                db.flush()
                db.add(FacilityVehicleType(parking_id=parking_id, vehicle_type_id=car.vehicle_type_id))
                db.add(FacilityVehicleType(parking_id=parking_id, vehicle_type_id=suv.vehicle_type_id))
                for feature_code in item["features"]:
                    db.add(FacilityFeature(
                        parking_id=parking_id,
                        feature_id=feature_by_code[feature_code].feature_id,
                        support_status="SUPPORTED",
                        operational_status="UNKNOWN",
                    ))
                for day in range(7):
                    db.add(OperatingHour(
                        parking_id=parking_id,
                        day_of_week=day,
                        opens_at=time(0, 0),
                        closes_at=time(0, 0),  # equal opening and closing means 24 hours
                        is_closed=False,
                    ))
                print(f"Seeded {item['name']} as {parking_id}")
        db.commit()
    print("Taxonomies and demo registry are ready.")
    print("Start with: uvicorn app.main:app --reload --port 8010")
    print(f"Admin API token currently configured: {'default development token' if settings.admin_token == 'dev-admin-token-change-me' else 'custom value'}")


if __name__ == "__main__":
    main()
