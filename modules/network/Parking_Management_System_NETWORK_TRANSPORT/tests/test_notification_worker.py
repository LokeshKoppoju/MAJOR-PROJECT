from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

from app.database import SessionLocal
from app.models import Notification, NotificationDeliveryKey, ParkingSession, ParkingSlot, Reservation
from app.services.parking_service import process_time_events, utc_now
from .conftest import auth


def test_reminder_windows_dedup_read_ack_and_customer_isolation(client, helpers):
    now = utc_now()
    vehicle = helpers["create_vehicle"](plate="TS07XZ4321")
    for code in ("HOLD1", "ARRIVE1", "LEAVE1"):
        helpers["create_slot"](code)
    with SessionLocal() as db:
        slots = {row.slot_code: row.id for row in db.query(ParkingSlot).all()}
        def reservation(code, start, end, status, payment_status, expiry=None):
            return Reservation(reservation_code=code,user_ref="customer-1",vehicle_id=vehicle["vehicle_id"],
                slot_id=slots[code],start_at=start,end_at=end,entry_deadline=start+timedelta(minutes=10),
                status=status,payment_status=payment_status,hold_expires_at=expiry,buffer_minutes_snapshot=10)
        a = reservation("HOLD1",now+timedelta(hours=1),now+timedelta(hours=2),
                        "HELD","PENDING",now+timedelta(seconds=80))
        b = reservation("ARRIVE1",now+timedelta(minutes=10),now+timedelta(hours=1),"CONFIRMED","SUCCEEDED")
        c = reservation("LEAVE1",now-timedelta(minutes=25),now+timedelta(minutes=5),"CONFIRMED","SUCCEEDED")
        db.add_all([a,b,c])
        db.flush()
        db.add(ParkingSession(reservation_id=c.id,status="ACTIVE",entry_at=c.start_at))
        db.commit()

    def tick(moment):
        with SessionLocal() as db:
            return process_time_events(db, now=moment)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(tick, [now, now]))
    assert sorted(x["reminders_emitted"] for x in results) == [0,3]
    assert tick(now+timedelta(seconds=10))["reminders_emitted"] == 0
    feed = client.get("/notifications", headers=auth()).json()["notifications"]
    assert {row["event_type"] for row in feed} == {"HOLD_EXPIRING","BOOKING_STARTING","SESSION_ENDING"}
    assert all(row["read_at"] is None for row in feed)
    assert client.get("/notifications",headers=auth("other")).json()["notifications"] == []
    target = f"/notifications/{feed[0]['id']}/read"
    assert client.post(target, headers=auth("other")).status_code == 404
    assert client.post(target, headers=auth()).status_code == 200
    read_at = client.get("/notifications", headers=auth()).json()["notifications"][0]["read_at"]
    assert read_at is not None
    assert client.post(target, headers=auth()).status_code == 200
    assert client.get("/notifications", headers=auth()).json()["notifications"][0]["read_at"] == read_at
    late = now + timedelta(minutes=18)
    assert tick(late)["reminders_emitted"] == 1
    assert tick(late+timedelta(seconds=1))["reminders_emitted"] == 0
    with SessionLocal() as db:
        assert db.query(NotificationDeliveryKey).count() == 4
        assert db.query(Notification).filter_by(event_type="SESSION_OVERSTAY").count() == 1
