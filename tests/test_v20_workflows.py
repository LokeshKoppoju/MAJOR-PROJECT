import sqlite3

from scripts.facility_registry import SCHEMA, configured_facilities
from test_cross_module_e2e import client, hold, payment, vehicle


def test_lara_finds_and_cancels_paid_booking_from_new_conversation(client):
    booked = hold(client, vehicle(client), 'PARK-001', 'A03')
    payment(client, booked['reservation_id'])
    path = '/api/assistant/chat'
    listing = client.post(path, json={'text':'Can you see my bookings?'}).raise_for_status().json()
    code = booked['reservation_code']
    assert code in listing['message'] and 'confirmed' in listing['message']
    review = client.post(path, json={'text':f'Cancel booking {code}'}).raise_for_status().json()
    assert review['confirmation']['tool'] == 'cancel_booking'
    assert 'sandbox refund' in review['message']
    persisted = client.get('/api/bookings').raise_for_status().json()['reservations']
    assert persisted[0]['status'] == 'CONFIRMED'
    result = client.post(path+'/confirm', json={'receipt':review['confirmation']['receipt']}).raise_for_status().json()
    assert result['verified_result']['status'] == 'CANCELLED'
    assert result['verified_result']['refund_status'] == 'SIMULATED_REFUND_RECORDED'


def test_only_approved_facility_is_loaded_by_launcher(tmp_path):
    database = tmp_path/'users.sqlite'
    with sqlite3.connect(database) as db:
        db.execute(SCHEMA)
        db.execute("""INSERT INTO facility_applications(agency_id,name,area,road,latitude,longitude,rate)
            VALUES('agency-local','My garage','Miyapur','Main Road',17.49,78.35,50)""")
    assert len(configured_facilities(database)) == 12
    with sqlite3.connect(database) as db:
        db.execute("UPDATE facility_applications SET status='APPROVED', parking_id='PARK-013'")
    branch = configured_facilities(database)[-1]
    assert branch.parking_id == 'PARK-013' and branch.port == 8113
    assert branch.floors == () and branch.ev_count == 0
