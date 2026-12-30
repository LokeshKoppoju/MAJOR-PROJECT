"""Populate one isolated PMS database from the local Hyderabad demo profile."""
from datetime import datetime, timedelta, timezone
import json
import os

from app.database import SessionLocal, init_db
from app.models import FacilityStructure, ParkingSession, ParkingSlot, Payment, Reservation, SlotSpecification, Vehicle
from app.services.parking_service import audit, seed_facility, utc_now, _within_operating_hours
from app.slot_specifications import Specification

FLOORS = {"G": ("Ground floor", 0), "B1": ("Basement 1", -3.2),
          "B2": ("Basement 2", -6.4), "L1": ("Level 1", 3.2)}
ZONES = {"A": "Compact and standard", "B": "Standard and SUV", "MOTO": "Two-wheelers",
         "EV": "EV charging", "ACCESS": "Accessible"}
ENVELOPES = {"CAR": (4.55, 2.25, 1.9), "SUV": (5.25, 2.55, 2.1), "MOTORCYCLE": (2.25, 0.85, 1.6)}


def dimensions(values):
    return dict(zip(("length_m", "width_m", "height_m"), values))


def bays(profile):
    ev_left = profile["ev_count"]
    number = int(profile["parking_id"][-3:])
    for floor, count in profile["floors"]:
        sequence = {}
        for i in range(count):
            features = ["COVERED"] if floor != "G" or number % 3 == 0 else []
            charger = None
            status = "MAINTENANCE" if i == count - 1 and floor == "G" else "ACTIVE"
            if floor == "G" and i < 2:
                zone, size, kinds, surcharge = "ACCESS", (5.6, 3.6, 2.4), ("CAR", "SUV"), 0
                features.append("ACCESSIBLE")
            elif ev_left and floor != "B2" and i % 4 == 2:
                zone, size, kinds, surcharge = "EV", (5.5, 2.8, 2.4), ("CAR", "SUV"), 20
                features.append("EV")
                fast = number in {3, 8, 12} and ev_left % 3 == 0
                charger = dict(charger_type="DC" if fast else "AC", connector="CCS2" if fast else "Type 2",
                               power_kw=30 if fast else 7.4, price_per_kwh=18 if fast else 12,
                               status="OFFLINE" if ev_left == 1 and number % 2 == 0 else "AVAILABLE")
                ev_left -= 1
            elif i % (4 + number % 3) == 1:
                zone, size, kinds, surcharge = "MOTO", (2.6, 1.15, 2.1), ("MOTORCYCLE",), -20
            elif i % 3 == 0:
                zone, size, kinds, surcharge = "B", (5.5, 2.7, 2.3), ("SUV", "CAR"), 10
            else:
                zone, size, kinds, surcharge = "A", ((4.65, 2.35, 2.1) if i % 2 else (5, 2.45, 2.2)), ("CAR",), 0
            sequence[zone] = sequence.get(zone, 0) + 1
            spec = Specification(dimensions=dimensions(size), vehicle_envelopes={
                kind: dimensions(ENVELOPES[kind]) for kind in kinds
            }, charger=charger)
            yield ParkingSlot(slot_code=f"{floor}-{zone}{sequence[zone]:02d}", floor=floor,
                              zone=zone, vehicle_type=kinds[0], features=features,
                              price_per_hour=max(10, profile["hourly_price"]+surcharge),
                              operational_status=status, specification=SlotSpecification(data=spec.model_dump()))


def add_demo_activity(db, facility, slots):
    """Import one synthetic snapshot. The normal lifecycle manages it after import."""
    from zoneinfo import ZoneInfo

    now = utc_now()
    local = now.replace(tzinfo=timezone.utc).astimezone(ZoneInfo(facility.timezone))
    for index, state in enumerate(("HELD", "BOOKED", "OCCUPIED"), 1):
        slot = slots[index - 1]
        start, end = now, now + timedelta(hours=1)
        if not _within_operating_hours(facility, start, end):
            # Reserve the next morning window when the garage is closed.
            if state == "OCCUPIED":
                continue
            today = local.replace(hour=10, minute=0, second=0, microsecond=0)
            start = (today if today > local else today + timedelta(days=1)).astimezone(timezone.utc).replace(tzinfo=None)
            end = start + timedelta(hours=1)
        if not _within_operating_hours(facility, start, end):
            continue
        owner = f"parkflow-demo:{facility.id}:{state.lower()}"
        vehicle = Vehicle(user_ref=owner, plate_number=f"DEMO{facility.id[-3:]}{index}", vehicle_type="CAR")
        db.add(vehicle)
        db.flush()
        paid = state != "HELD"
        cost = slot.price_per_hour
        reservation = Reservation(reservation_code=f"DEMO-{facility.id[-3:]}-{state}", user_ref=owner,
                                  vehicle_id=vehicle.id, slot_id=slot.id, start_at=start, end_at=end,
                                  entry_deadline=start + timedelta(minutes=30),
                                  status="CONFIRMED" if paid else "HELD", scheduled_amount=cost,
                                  price_per_hour_snapshot=cost, amount_paid=cost if paid else 0,
                                  payment_status="SUCCEEDED" if paid else "PENDING",
                                  hold_expires_at=None if paid else now + timedelta(minutes=5))
        db.add(reservation)
        db.flush()
        if paid:
            db.add(Payment(reservation_id=reservation.id, idempotency_key=f"seed:{reservation.reservation_code}",
                           amount=cost, status="SUCCEEDED", provider_reference="DEMO-SNAPSHOT"))
        if state == "OCCUPIED":
            db.add(ParkingSession(reservation_id=reservation.id, status="ACTIVE", entry_at=now))


def main():
    profile = json.loads(os.environ["PARKFLOW_DEMO_FACILITY"])
    init_db()
    with SessionLocal() as db:
        facility = seed_facility(db)
        from app.models import AuditLog

        seeded = db.query(AuditLog).filter_by(event_type="HYDERABAD_DEMO_SEEDED", entity_id=facility.id).first()
        if seeded:
            return
        existing = {row.slot_code for row in db.query(ParkingSlot)}
        if not existing:
            if not profile["floors"]:
                facility.status = "CLOSED"
            facility.operating_hours = {str(day): {"open": profile["opens"], "close": profile["closes"]} for day in range(7)}
        areas = {(row.kind, row.floor_code, row.code) for row in db.query(FacilityStructure)}
        added = []
        for slot in bays(profile):
            for kind, parent, code, label, elevation in (
                ("floor", "", slot.floor, *FLOORS[slot.floor]),
                ("zone", slot.floor, slot.zone, ZONES[slot.zone], None),
            ):
                if (kind, parent, code) not in areas:
                    areas.add((kind, parent, code))
                    db.add(FacilityStructure(kind=kind, floor_code=parent, code=code, label=label, elevation_m=elevation))
            if slot.slot_code not in existing:
                db.add(slot)
                added.append(slot)
        db.flush()
        # Avoid adding synthetic reservations to any pre-existing garage.
        if not existing and added:
            eligible = [slot for slot in added if slot.operational_status == "ACTIVE"
                        and "CAR" in slot.specification.data["vehicle_envelopes"]
                        and "EV" not in slot.features and "ACCESSIBLE" not in slot.features]
            add_demo_activity(db, facility, eligible[:3])
        audit(db, "SYSTEM", "parkflow-demo", "HYDERABAD_DEMO_SEEDED", "facility", facility.id,
              {"added_slots": len(added), "synthetic_activity": bool(not existing and added)})
        db.commit()
        print(f"{facility.id}: added {len(added)} bays", flush=True)


if __name__ == "__main__":
    main()
