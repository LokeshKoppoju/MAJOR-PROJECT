from application import publication


class _DisposableConnection:
    def close(self):
        pass


def test_public_discovery_rows_label_seeded_demo_facilities(monkeypatch):
    monkeypatch.setattr(publication, 'connect', _DisposableConnection)
    monkeypatch.setattr(publication, 'governance', lambda db, pid: {'public': pid != 'PRIVATE-001'})
    rows = [
        {'parking_id': 'PARK-001', 'description': 'Seeded Hyderabad demo facility'},
        {'parking_id': 'PARK-002', 'description': 'Agency-operated facility'},
        {'parking_id': 'PRIVATE-001', 'description': 'Seeded Hyderabad demo facility'},
    ]
    result = publication.public_rows(rows)
    assert [row['parking_id'] for row in result] == ['PARK-001', 'PARK-002']
    assert result[0]['demo'] is True
    assert result[1]['demo'] is False
    assert 'demo' not in rows[0]
