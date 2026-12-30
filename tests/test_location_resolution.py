import pytest
from application import facility_directory


def test_cyber_towers_resolves_without_optional_geocoder(monkeypatch):
    monkeypatch.setattr(
        facility_directory,
        'directory',
        lambda: pytest.fail('known local landmark must not require directory/geocoder lookup'),
    )
    latitude, longitude = facility_directory.resolve_location('Cyber Towers')
    assert latitude == pytest.approx(17.45068)
    assert longitude == pytest.approx(78.38014)


def test_cyber_towers_hitec_city_alias_resolves_without_optional_geocoder(monkeypatch):
    monkeypatch.setattr(
        facility_directory,
        'directory',
        lambda: pytest.fail('known local landmark must not require directory/geocoder lookup'),
    )
    latitude, longitude = facility_directory.resolve_location('Cyber Towers, HITEC City')
    assert latitude == pytest.approx(17.45068)
    assert longitude == pytest.approx(78.38014)
