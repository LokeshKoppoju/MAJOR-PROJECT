import pytest
from application.recommendations import recommend, weights


def facility(id, distance, amount, *, freshness='FRESH', vehicle='CAR', slots=2):
    return dict(parking_id=id, distance_meters=distance, vehicle_type_codes=[vehicle],
                availability=dict(status='AVAILABLE', freshness=freshness, available_slot_count=slots),
                price_estimate=dict(currency='INR', estimated_total_minor=amount, freshness=freshness))


def test_bounded_ranking_has_reasons_and_preserves_authoritative_result():
    far = facility('FAR',9000,5000)
    near = facility('NEAR',300,5000)
    stale = facility('STALE',20,3000,freshness='AGING')
    private = facility('NO_ROUTE',20,3000)
    rows = recommend([far, stale, private, near], routes={'FAR','NEAR','STALE'}, vehicle_type='CAR', radius_km=15)
    assert [x['parking_id'] for x in rows[:2]] == ['NEAR','FAR']
    assert '0.3 km' in rows[0]['recommendation']['reason']
    assert all('recommendation' not in x for x in rows[2:])
    assert 'recommendation' not in near
    assert rows[0]['availability'] == near['availability']


def test_budget_does_not_treat_missing_stale_or_non_inr_quotes_as_free():
    result = [facility('FREE',100,0),facility('UNKNOWN',100,None),facility('STALE',100,0,freshness='AGING')]
    assert [r['parking_id'] for r in recommend(result,routes={'FREE'},vehicle_type='CAR',radius_km=15,budget_minor=0)] == ['FREE']


def test_invalid_or_empty_configuration_rejected():
    with pytest.raises(ValueError):
        weights({'PARKFLOW_RECOMMENDATION_WEIGHTS_JSON':'{"distance":1}'})
    assert sum(weights({}).values()) == pytest.approx(1)
