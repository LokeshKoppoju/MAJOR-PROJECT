"""Deterministic domain logic that all architectures share, so none gets better ranking."""
import math

from .toolbox import PLACES


def distance_km(a, b):
    la1, lo1, la2, lo2 = map(math.radians, (*a, *b))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 12742 * math.asin(math.sqrt(h))


def candidate_ids(req, facilities):
    """Order facilities by distance within the radius; a named facility stands alone."""
    if req.facility_id:
        return [req.facility_id]
    origin = PLACES[req.destination]
    ranked = sorted((distance_km(origin, (f['latitude'], f['longitude'])), f['parking_id']) for f in facilities)
    return [pid for km, pid in ranked if km <= req.radius_km]


def rank(req, ids, available):
    """available: {parking_id: [slots]}. Returns [(parking_id, slot_code, price)] best first."""
    options = [(s['price'], ids.index(pid), pid, s['slot_code']) for pid, slots in available.items()
               if pid in ids for s in slots]
    options.sort(key=lambda o: (o[0], o[1]) if req.preference == 'cheapest' else (o[1], o[0]))
    return [(pid, slot, price) for price, _, pid, slot in options]
