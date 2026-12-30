"""Create an idempotent set of sample parking slots for local development.

Run from the project root after installing requirements:
    python -m scripts.seed_demo
"""
from app.database import SessionLocal, init_db
from app.models import ParkingSlot
from app.services.parking_service import audit, seed_facility

DEMO_SLOTS = [
    {"slot_code": "A01", "floor": "G", "zone": "A", "vehicle_type": "CAR", "features": ["COVERED"], "price_per_hour": 40.0},
    {"slot_code": "A02", "floor": "G", "zone": "A", "vehicle_type": "CAR", "features": ["COVERED"], "price_per_hour": 40.0},
    {"slot_code": "A03", "floor": "G", "zone": "A", "vehicle_type": "CAR", "features": [], "price_per_hour": 35.0},
    {"slot_code": "EV01", "floor": "G", "zone": "EV", "vehicle_type": "CAR", "features": ["COVERED", "EV"], "price_per_hour": 60.0},
    {"slot_code": "ACC01", "floor": "G", "zone": "ACCESS", "vehicle_type": "CAR", "features": ["ACCESSIBLE", "COVERED"], "price_per_hour": 40.0},
    {"slot_code": "M01", "floor": "G", "zone": "MOTO", "vehicle_type": "MOTORCYCLE", "features": [], "price_per_hour": 15.0},
]


def main() -> None:
    init_db()
    created = 0
    with SessionLocal() as db:
        seed_facility(db)
        existing = {slot.slot_code for slot in db.query(ParkingSlot).all()}
        for item in DEMO_SLOTS:
            if item["slot_code"] in existing:
                continue
            db.add(ParkingSlot(**item, operational_status="ACTIVE"))
            created += 1
        if created:
            db.flush()
            audit(db, "SYSTEM", "demo-seed", "DEMO_SLOTS_SEEDED", "facility", "configured-facility",
                  {"created_slot_codes": [s["slot_code"] for s in DEMO_SLOTS if s["slot_code"] not in existing]})
        db.commit()
    print(f"Demo seed complete. Added {created} slot(s); existing slots were left unchanged.")


if __name__ == "__main__":
    main()
