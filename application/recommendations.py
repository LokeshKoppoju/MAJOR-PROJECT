"""Rank verified Network results; never authorize a hold or invent data."""
from math import isfinite
import json
import os

_DEFAULT = {'distance': .35, 'price': .30, 'availability': .20, 'preference': .10, 'convenience': .05}


def weights(environ=None):
    raw = (os.environ if environ is None else environ).get('PARKFLOW_RECOMMENDATION_WEIGHTS_JSON', '')
    if not raw:
        return _DEFAULT.copy()
    try:
        configured = json.loads(raw)
        if not isinstance(configured, dict) or set(configured) != set(_DEFAULT):
            raise ValueError
        if any(type(x) not in (int, float) or not 0 <= x <= 1000 or not isfinite(x)
               for x in configured.values()):
            raise ValueError
        total = sum(configured.values())
        if not total:
            raise ValueError
    except (ValueError, TypeError):
        raise ValueError('Recommendation weights must specify five nonnegative finite values, with at least one positive value.') from None
    return {k: v / total for k, v in configured.items()}


def recommend(results, *, routes, vehicle_type, radius_km, preferred_features=(), budget_minor=None,
              max_distance_meters=None, preferred_price_min_minor=None,
              preferred_price_max_minor=None, price_preference="balanced"):
    """Rank current Network evidence; budget and distance are hard caps, price range is soft."""
    if price_preference not in {"balanced", "cheapest", "closest"}:
        raise ValueError("Unsupported price preference")
    configured = weights()
    preferred = set(preferred_features)
    rows = []
    for original in results:
        if not isinstance(original, dict) or not isinstance(original.get('parking_id'), str):
            continue
        row = dict(original)
        row['bookable_from_this_gateway'] = row['parking_id'] in routes
        estimate = row.get('price_estimate') or {}
        amount = estimate.get('estimated_total_minor')
        known = (type(amount) is int and amount >= 0 and estimate.get('currency') == 'INR'
                 and estimate.get('freshness') == 'FRESH')
        if budget_minor is not None and (not known or amount > budget_minor):
            continue
        if max_distance_meters is not None and (type(row.get("distance_meters")) is not int
                                                or row["distance_meters"] > max_distance_meters):
            continue
        available = row.get('availability') or {}
        distance = row.get('distance_meters')
        spaces = available.get('available_slot_count')
        eligible = (row['bookable_from_this_gateway'] and vehicle_type in (row.get('vehicle_type_codes') or [])
                    and available.get('status') == 'AVAILABLE' and available.get('freshness') == 'FRESH'
                    and type(spaces) is int and spaces > 0 and type(distance) is int and distance >= 0)
        rows.append((row, eligible, amount if known else None, distance, spaces))

    highest_price = max((amount for _, eligible, amount, _, _ in rows if eligible and amount is not None), default=0)
    max_slots = max((slots for _, eligible, _, _, slots in rows if eligible), default=1)
    completed = []
    for row, eligible, amount, distance, slots in rows:
        if eligible:
            offered = {x.get('code') for x in row.get('features', []) if isinstance(x, dict)
                       and x.get('support_status') == 'SUPPORTED' and x.get('operational_status') == 'AVAILABLE'}
            matched = preferred & offered
            factors = {
                'distance': max(0, 1 - distance / (radius_km * 1000)),
                'price': (0 if amount is None else
                          (1.0 if preferred_price_min_minor is not None and preferred_price_max_minor is not None
                           and preferred_price_min_minor <= amount <= preferred_price_max_minor else
                           max(0.0, 1.0 - amount / (highest_price + 1)) if highest_price else 1.0)),
                'availability': slots / max_slots,
                'preference': len(matched) / len(preferred) if preferred else 0,
                'convenience': float(not row.get('outside_preferred_radius', False)),
            }
            score = sum(configured[key] * val for key, val in factors.items())
            reason = f'{distance / 1000:.1f} km away, {slots} matching spaces reported'
            if amount is not None:
                reason += f', estimated ₹{amount // 100}.{amount % 100:02d}'
            if matched:
                reason += ', matching preferences: ' + ', '.join(sorted(matched))
            outlook=row.get('outlook',{})
            forecast=outlook.get('forecasts',{}).get('occupancy')
            queue=outlook.get('queue')
            if forecast:
                reason+=f", exploratory +30 min occupancy {forecast['value']:.0f}% ({forecast.get('source','benchmark')} model, measured from now)"
            if queue and queue['wait_minutes'] is not None:
                reason+=f", analytical entry wait {queue['wait_minutes']:.1f} min"
            row['recommendation'] = {'score': round(score, 6), 'reason': reason}
        completed.append(row)
    if price_preference == "cheapest":
        completed.sort(key=lambda row: (
            'recommendation' not in row,
            (row.get('price_estimate') or {}).get('estimated_total_minor') is None,
            (row.get('price_estimate') or {}).get('estimated_total_minor') or float('inf'),
            -row.get('recommendation', {}).get('score', 0), row['parking_id']))
    elif price_preference == "closest":
        completed.sort(key=lambda row: (
            'recommendation' not in row,
            row.get('distance_meters') is None,
            row.get('distance_meters') if row.get('distance_meters') is not None else float('inf'),
            -row.get('recommendation', {}).get('score', 0), row['parking_id']))
    else:
        completed.sort(key=lambda row: (
            'recommendation' not in row,
            -row.get('recommendation', {}).get('score', 0), row['parking_id']))
    return completed
