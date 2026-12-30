"""Read the Network's active directory. Never accept a URL from a facility record."""
import re
import unicodedata
from fastapi import HTTPException
from . import integration

def normalized(value):
    return ' '.join('hitec' if word == 'hitech' else word for word in re.findall(r'[\w]+', unicodedata.normalize('NFKC', value).casefold()))

def is_directory_request(value):
    """Recognize a read-only request to list registered facilities without trip details.

    Keep this deliberately separate from availability searches: listing the
    directory must not inherit an older parking-search intent or ask for an
    arrival interval.
    """
    text = unicodedata.normalize('NFKC', str(value or '')).strip()
    text = re.sub(r"^\s*(?:hi|hey|hello)\s+lara\s*[,!.:]?\s*", "", text, flags=re.I)
    starts_as_listing = re.match(
        r"^(?:please\s+)?(?:(?:can|could|would)\s+you\s+)?"
        r"(?:list|show|see|view|display)\b",
        text,
        flags=re.I,
    )
    names_facilities = re.search(r"\b(?:parking\s+)?facilit(?:y|ies)\b", text, flags=re.I)
    if not starts_as_listing or not names_facilities:
        return False
    # These terms make the request a trip/location-specific search, not a
    # general directory listing. "available in the system" remains a listing.
    search_only = re.search(
        r"\b(?:find|search|look\s+for|recommend|book|reserve|hold|near|nearby|"
        r"closest|nearest|tomorrow|today|tonight|right\s+now|currently|"
        r"from\s+\d|at\s+\d|for\s+\d)\b",
        text,
        flags=re.I,
    )
    return search_only is None

def directory():
    # Cache only the public facility directory projection (no prices, live slot
    # status, booking, payment, or credential data). PMS checks remain live.
    from . import cache
    key = "parkflow:public-directory:v1"
    cached = cache.get_json(key)
    if isinstance(cached, list):
        return cached
    rows = []
    offset = 0
    while offset is not None and offset < 10000:
        page = integration.network_call('GET', f'/api/v1/directory?offset={offset}&limit=100')
        rows.extend(page['results'])
        following = page.get('next_offset')
        if following is not None and (type(following) is not int or following <= offset):
            raise HTTPException(502, 'Invalid Network directory')
        offset = following
    if offset is not None:
        raise HTTPException(503, 'Directory exceeds supported size')
    from .publication import public_rows
    public = public_rows(rows)
    cache.set_json(key, public, ttl_seconds=30)
    return public

def match(value, rows):
    query = normalized(value)
    if not query:
        return []
    exact = [r for r in rows if query in {normalized(r['parking_id']), normalized(r['name'])}]
    if exact:
        return exact
    # Allow a spoken name inside a request, with boundaries. Ambiguity is preserved.
    padded = ' ' + query + ' '
    return [r for r in rows if any(' ' + normalized(r[k]) + ' ' in padded
                                  for k in ('parking_id', 'name') if r.get(k))]

def resolve_location(origin):
    q = normalized(origin)
    # The local demo intentionally does not enable an external geocoder by
    # default. Resolve this common HITEC City landmark locally so an otherwise
    # valid demo search does not fail before it reaches Network/PMS. This is a
    # search origin only (not a claim that a demo facility is located here).
    local_landmarks = {
        "cyber towers": (17.45068, 78.38014),
        "cyber towers hitec city": (17.45068, 78.38014),
        "cyber towers hyderabad": (17.45068, 78.38014),
    }
    if q in local_landmarks:
        return local_landmarks[q]
    rows = directory()
    found = match(origin, rows)
    if not found:
        found = [r for r in rows if q and (
            normalized(r['name']).startswith(q + ' ') or
            ' ' + q + ' ' in ' ' + normalized(r.get('address') or '') + ' ')]
    if len(found) == 1:
        return float(found[0]['latitude']), float(found[0]['longitude'])
    # A city-only query uses the centroid of matching registered facilities.
    # It is a search area, not the user's physical location.
    city_rows = [r for r in rows if q and normalized((r.get('address') or '').split(',')[-1]) == q]
    if len(city_rows) > 1:
        return (sum(float(r['latitude']) for r in city_rows)/len(city_rows),
                sum(float(r['longitude']) for r in city_rows)/len(city_rows))
    if len(found) > 1:
        raise HTTPException(422, 'Several facilities match. Choose a specific location.')
    from .geocoding import request_provider
    results = request_provider('search', {'q': origin, 'limit': 2, 'addressdetails': 0})
    if len(results) != 1:
        raise HTTPException(422, 'Location is ambiguous or could not be resolved.')
    return results[0]['latitude'], results[0]['longitude']
