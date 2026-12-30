"""Staging acceptance check over the published localhost HTTP surfaces."""
import secrets

import httpx

from .health import EDGES


def main():
    for name, (port, _) in EDGES.items():
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=10) as client:
            home = client.get("/")
            home.raise_for_status()
            assert "ParkFlow" in home.text, f"{name} returned the wrong application"
            assert client.get("/health").status_code == 200
            assert client.post("/commands/open", json={}).status_code == 404
            assert client.get("/", headers={"Host": "wrong.invalid"}).status_code == 400
            assert client.get("/", headers={"Origin": "https://wrong.invalid"}).status_code == 403
            assert client.get("/docs").status_code == 404
            assert client.get("/static/parkflow-theme.css").headers["content-type"].startswith("text/css")
            assert client.get("/static/parkflow-garage.webp").headers["content-type"] == "image/webp"
            expected_support=200 if name=="customer" else 404
            assert client.get("/parkflow-support.js").status_code == expected_support
            assert client.get("/parkflow-account.js").status_code == expected_support
            if name != "customer":
                assert client.get("/static/portals.css").status_code == 200
                continue
            origin = f"http://127.0.0.1:{port}"
            headers = {"Origin": origin, "Sec-Fetch-Site": "same-origin"}
            email = f"staging-check-{secrets.token_hex(8)}@example.invalid"
            password = secrets.token_urlsafe(26)
            credentials = {"email": email, "password": password}
            client.post("/api/register", json=credentials, headers=headers).raise_for_status()
            login = client.post("/api/login", json=credentials, headers=headers)
            login.raise_for_status()
            assert "parking_session" in client.cookies
            client.get("/api/me", headers=headers).raise_for_status()
            vehicle = {"plate": ("ST" + secrets.token_hex(6)).upper(), "vehicle_type": "CAR"}
            assert client.post("/api/vehicles", json=vehicle, headers=headers).status_code == 403
            csrf = login.json()["csrf_token"]
            client.post("/api/logout", headers={**headers, "X-CSRF-Token": csrf}).raise_for_status()
    print("Staging HTTP smoke passed across customer, agency and admin boundaries.")


if __name__ == "__main__":
    main()
