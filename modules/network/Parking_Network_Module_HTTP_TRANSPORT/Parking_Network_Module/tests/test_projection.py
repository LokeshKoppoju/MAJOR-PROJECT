from __future__ import annotations

from .conftest import add_facility

URL = "/api/v1/admin/facilities/{}/projection"


def test_projection_requires_admin_and_replaces_claims(env):
    pid = add_facility(env, name="Projected", latitude=17.44, longitude=78.35, feature_codes=("COVERED",))
    body = {"registration_status": "ACTIVE", "name": "New Name", "vehicle_type_codes": ["SUV"], "features": []}
    assert env["client"].put(URL.format(pid), json=body).status_code in {401, 403}
    assert env["client"].put(URL.format(pid), headers=env["operator_headers"], json=body).status_code in {401, 403}
    first = env["client"].put(URL.format(pid), headers=env["admin_headers"], json=body)
    assert first.json() == {"message": "updated"}
    row = env["client"].get(f"/api/v1/facilities/{pid}").json()
    assert (row["name"], row["vehicle_type_codes"], row["feature_codes"]) == ("New Name", ["SUV"], [])
    again = env["client"].put(URL.format(pid), headers=env["admin_headers"], json=body)
    assert again.json() == {"message": "unchanged"}
    leaked = env["client"].put(URL.format(pid), headers=env["admin_headers"],
                               json={**body, "api_base_url": "https://elsewhere.example.com"})
    assert leaked.status_code == 422


def test_projection_cannot_lift_a_direct_network_suspension(env):
    pid = add_facility(env, name="Held", latitude=17.44, longitude=78.35)
    suspended = env["client"].post(f"/api/v1/admin/facilities/{pid}/suspensions", headers=env["admin_headers"])
    assert suspended.status_code == 200
    env["client"].put(URL.format(pid), headers=env["admin_headers"], json={"registration_status": "ACTIVE"})
    assert env["client"].get(f"/api/v1/facilities/{pid}").status_code == 404
