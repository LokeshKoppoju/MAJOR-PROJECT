from datetime import datetime, timedelta, timezone
from .conftest import auth


def test_slots_pagination_has_stable_order_and_bounds(client, helpers):
    for code in ('PAGE01', 'PAGE02', 'PAGE03'):
        helpers['create_slot'](code)
    first = client.get('/slots?page=1&page_size=2', headers=auth()).json()
    second = client.get('/slots?page=2&page_size=2', headers=auth()).json()
    assert len(first['slots']) == 2
    assert first['pagination']['has_next'] is True
    assert second['pagination']['has_previous'] is True
    assert not ({row['slot_code'] for row in first['slots']} &
                {row['slot_code'] for row in second['slots']})
    assert client.get('/slots?page=0', headers=auth()).status_code == 422
    assert client.get('/slots?page_size=1001', headers=auth()).status_code == 422


def test_reservation_pagination_is_user_scoped_and_stable(client, helpers):
    start = datetime.now(timezone.utc) + timedelta(days=2)
    ids = []
    for index in range(3):
        user = f'page-customer-{index}'
        vehicle = helpers['create_vehicle'](user=user, plate=f'TS09PG{index:04d}')
        slot_code = f'PAGE-R{index}'
        helpers['create_slot'](slot_code)
        hold, _ = helpers['hold_and_pay'](user, vehicle, slot_code,
            start + timedelta(hours=index * 4), start + timedelta(hours=index * 4 + 2))
        ids.append(hold['reservation_id'])
    page1 = client.get('/reservations?page=1&page_size=2', headers=auth('staff-1', 'STAFF'))
    page2 = client.get('/reservations?page=2&page_size=2', headers=auth('staff-1', 'STAFF'))
    assert page1.status_code == page2.status_code == 200
    assert len(page1.json()['reservations']) == 2
    assert page1.json()['pagination']['has_next'] is True
    assert page2.json()['pagination']['has_previous'] is True
    returned = {row['reservation_id'] for page in (page1.json(), page2.json()) for row in page['reservations']}
    assert set(ids) <= returned
    own = client.get('/reservations?page=1&page_size=10', headers=auth('page-customer-1', 'CUSTOMER')).json()
    assert {row['reservation_id'] for row in own['reservations']} == {ids[1]}
    assert client.get('/reservations?page_size=501', headers=auth()).status_code == 422
