"""Real ParkFlow gateway over HTTP. Writes go through the normal review/approve path."""
import httpx

from .toolbox import PLACES, ToolError


def _kind(status):
    if status == 409:
        return 'conflict'
    if status == 404:
        return 'gone'
    return 'transient' if status >= 500 or status in {408, 429} else 'rejected'


class GatewayBackend:
    def __init__(self, client, vehicle_ids):
        self.c, self.vehicles = client, vehicle_ids

    def _request(self, method, path, **kw):
        try:
            r = self.c.request(method, path, **kw)
        except httpx.HTTPError as exc:
            raise ToolError('transient', type(exc).__name__) from None
        if r.status_code >= 400:
            raise ToolError(_kind(r.status_code), r.text[:200])
        return r.json()

    def search(self, req):
        lat, lon = PLACES[req.destination]
        data = self._request('POST', '/api/discover', json={
            'start_at': req.start_at, 'end_at': req.end_at, 'vehicle_type': req.vehicle_type,
            'features': list(req.features), 'latitude': lat, 'longitude': lon, 'radius_km': req.radius_km})
        return [{'parking_id': x['parking_id'], 'latitude': float(x['location']['latitude']),
                 'longitude': float(x['location']['longitude'])} for x in data['results']]

    def list_facilities(self, req):
        """Plain directory read: the alternative when ranked discovery is down."""
        response = httpx.get('http://127.0.0.1:8010/api/v1/directory?limit=100', timeout=10)
        if response.status_code >= 400:
            raise ToolError(_kind(response.status_code))
        return [{'parking_id': x['parking_id'], 'latitude': float(x['latitude']), 'longitude': float(x['longitude'])}
                for x in response.json()['results']]

    def facility(self, req, parking_id):
        x = self._request('GET', '/api/facility', params={'parking_id': parking_id})
        return {'parking_id': parking_id, 'latitude': float(x['latitude']), 'longitude': float(x['longitude'])}

    def availability(self, req, parking_id):
        data = self._request('GET', '/api/availability', params={
            'parking_id': parking_id, 'start_at': req.start_at, 'end_at': req.end_at,
            'vehicle_type': req.vehicle_type, 'features': ','.join(req.features)})
        # The envelope states which question this answers, so a consumer can check it.
        return {'parking_id': parking_id, 'start_at': req.start_at, 'end_at': req.end_at,
                'slots': [{'slot_code': s['slot_code'], 'price': float(s['estimated_amount'])} for s in data['slots']]}

    def hold(self, req, parking_id, slot_code):
        review = self._request('POST', '/api/bookings/review', json={
            'vehicle_id': self.vehicles[req.vehicle_type], 'parking_id': parking_id, 'slot_code': slot_code,
            'start_at': req.start_at, 'end_at': req.end_at})
        held = self._request('POST', '/api/bookings/confirm', json={'receipt': review['receipt']})
        return {'reservation_id': held['reservation_id'], 'parking_id': parking_id, 'slot_code': slot_code}

    def pay(self, req, reservation_id):
        review = self._request('POST', f'/api/bookings/{reservation_id}/pay/review')
        paid = self._request('POST', f'/api/bookings/{reservation_id}/pay', json={'receipt': review['receipt']})
        return {'reservation_id': reservation_id, 'payment_status': paid['payment_status']}

    def booking_status(self, req, reservation_id):
        x = self._request('GET', f'/api/bookings/{reservation_id}')
        return {'reservation_id': reservation_id, 'status': x['status'], 'payment_status': x['payment_status']}
