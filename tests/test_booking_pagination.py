from contextlib import contextmanager
import sqlite3


def test_booking_pagination_is_stable_and_internal_default_remains_unpaged(monkeypatch):
    from application import main

    db = sqlite3.connect(':memory:')
    db.row_factory = sqlite3.Row
    db.execute('CREATE TABLE reservation_facility(reservation_id TEXT, user_id TEXT, parking_id TEXT)')
    records = [
        {'reservation_id': f'R-{n}', 'reservation_code': f'PK-{n}',
         'start_at': f'2026-12-{n:02d}T10:00:00+05:30', 'end_at': f'2026-12-{n:02d}T11:00:00+05:30'}
        for n in range(1, 6)
    ]

    @contextmanager
    def dbconn():
        yield db

    monkeypatch.setattr(main, 'dbconn', dbconn)
    monkeypatch.setattr(main, 'PMS_ROUTES', {'PARK-001': 'http://127.0.0.1:8001'})
    monkeypatch.setattr(main, 'pms_call', lambda *a, **kw: {'reservations': records})

    page = main.list_owned_bookings({'id': 'customer-1'}, page=2, page_size=2)
    assert [row['reservation_id'] for row in page['reservations']] == ['R-3', 'R-2']
    assert page['pagination'] == {
        'page': 2, 'page_size': 2, 'total_items': 5, 'total_pages': 3,
        'has_previous': True, 'has_next': True,
    }

    internal = main.list_owned_bookings({'id': 'customer-1'})
    assert len(internal['reservations']) == 5
    assert 'pagination' not in internal
