from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import math
import socket
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Protocol
from urllib.parse import urlsplit
from uuid import uuid4

import httpx

from .security import sign_pms_request


class PMSUnavailableError(Exception):
    """The facility PMS could not be reached reliably."""


class PMSAuthenticationError(Exception):
    """The facility rejected Network machine authentication."""


class PMSMalformedResponseError(Exception):
    """The facility returned a response that violates the adapter contract."""


class PMSConfigurationError(Exception):
    """The Network cannot safely connect to the configured PMS."""


class PMSAdapter(Protocol):
    async def verify_facility(self, parking_id: str, facility_metadata: dict) -> bool: ...
    async def health_check(self, parking_id: str) -> dict: ...
    async def get_capabilities(self, parking_id: str) -> dict[str, str]: ...
    async def check_availability(self, parking_id: str, starts_at: datetime, ends_at: datetime) -> dict: ...


@dataclass
class MockPMSState:
    health_status: str = "HEALTHY"
    available_slot_count: int = 10
    hourly_price_minor: int = 4000
    currency: str = "INR"
    response_delay_ms: int = 0
    checked_at_offset_seconds: int = 0
    malformed_response: bool = False
    authentication_failure: bool = False
    capability_statuses: dict[str, str] = field(default_factory=dict)
    vehicle_type_codes: list[str] = field(default_factory=list)


class MockPMSAdapter:
    """Deterministic, injectable PMS stand-in; never performs outbound network calls."""

    def __init__(self) -> None:
        self.facilities: dict[str, MockPMSState] = {}

    def ensure_facility(
        self,
        parking_id: str,
        default_features: list[str] | None = None,
        vehicle_type_codes: list[str] | None = None,
        **_connection_metadata,
    ) -> None:
        state = self.facilities.setdefault(parking_id, MockPMSState())
        for code in (default_features or []):
            state.capability_statuses.setdefault(code.upper(), "AVAILABLE")
        for code in (vehicle_type_codes or []):
            if code.upper() not in state.vehicle_type_codes:
                state.vehicle_type_codes.append(code.upper())

    def configure(self, parking_id: str, config, default_features: list[str] | None = None) -> None:
        base = self.facilities.get(parking_id, MockPMSState())
        base.health_status = config.health_status
        base.available_slot_count = config.available_slot_count
        base.hourly_price_minor = config.hourly_price_minor
        base.currency = config.currency
        base.response_delay_ms = config.response_delay_ms
        base.checked_at_offset_seconds = config.checked_at_offset_seconds
        base.malformed_response = config.malformed_response
        base.authentication_failure = config.authentication_failure
        base.capability_statuses.update({k.upper(): v.upper() for k, v in config.capability_statuses.items()})
        for code in (default_features or []):
            base.capability_statuses.setdefault(code.upper(), "AVAILABLE")
        self.facilities[parking_id] = base

    async def _before_response(self, parking_id: str) -> MockPMSState:
        state = self.facilities.setdefault(parking_id, MockPMSState())
        if state.response_delay_ms:
            await asyncio.sleep(state.response_delay_ms / 1000.0)
        if state.authentication_failure:
            raise PMSAuthenticationError("PMS authentication rejected")
        if state.health_status in {"UNREACHABLE", "UNKNOWN"}:
            raise PMSUnavailableError("PMS is unreachable")
        return state

    async def verify_facility(self, parking_id: str, facility_metadata: dict) -> bool:
        state = await self._before_response(parking_id)
        return state.health_status in {"HEALTHY", "DEGRADED"}

    async def health_check(self, parking_id: str) -> dict:
        state = await self._before_response(parking_id)
        return {"status": state.health_status, "checked_at": datetime.now(timezone.utc)}

    async def get_capabilities(self, parking_id: str) -> dict[str, str]:
        state = await self._before_response(parking_id)
        return dict(state.capability_statuses)

    async def check_availability(self, parking_id: str, starts_at: datetime, ends_at: datetime) -> dict:
        state = await self._before_response(parking_id)
        if state.malformed_response:
            return {
                "status": "AVAILABLE",
                "available_slot_count": "many",
                "checked_at": datetime.now(timezone.utc),
                "hourly_price_minor": state.hourly_price_minor,
                "currency": state.currency,
            }
        count = state.available_slot_count
        checked_at = datetime.now(timezone.utc) + timedelta(seconds=state.checked_at_offset_seconds)
        duration_hours = max(1, math.ceil((ends_at - starts_at).total_seconds() / 3600))
        return {
            "status": "AVAILABLE" if count > 0 else "FULL",
            "available_slot_count": count,
            "checked_at": checked_at,
            "estimated_total_minor": duration_hours * state.hourly_price_minor,
            "currency": state.currency,
            "basis": "REQUESTED_INTERVAL",
        }


@dataclass(frozen=True)
class PMSConnection:
    base_url: str
    api_version: str
    credential_id: str
    secret: str
    facility_ref: str = ""


class HTTPPMSAdapter:
    """Real Network -> PMS transport.

    Only read/verification operations are exposed by this adapter. Every request is
    independently signed with an opaque credential, timestamp and unique request ID.
    The PMS is still the authoritative source of operational state.
    """

    def __init__(
        self,
        *,
        timeout_seconds: float = 0.8,
        allow_insecure_http: bool = False,
        allow_local_destinations: bool = True,
        timestamp_skew_seconds: int = 60,
    ) -> None:
        self.timeout_seconds = float(timeout_seconds)
        self.allow_insecure_http = bool(allow_insecure_http)
        self.allow_local_destinations = bool(allow_local_destinations)
        self.timestamp_skew_seconds = int(timestamp_skew_seconds)
        self.facilities: dict[str, PMSConnection] = {}
        self._client: httpx.AsyncClient | None = None

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    def ensure_facility(
        self,
        parking_id: str,
        default_features: list[str] | None = None,
        vehicle_type_codes: list[str] | None = None,
        *,
        api_base_url: str | None = None,
        api_version: str = "v1",
        credential_id: str | None = None,
        credential_secret: str | None = None,
        facility_ref: str = "",
        **_ignored,
    ) -> None:
        del default_features, vehicle_type_codes
        if not api_base_url or not credential_id or not credential_secret:
            raise PMSConfigurationError("PMS endpoint and active facility credential are required")
        self._validate_destination(api_base_url)
        self.facilities[parking_id] = PMSConnection(
            base_url=api_base_url.rstrip("/"),
            api_version=api_version.strip("/") or "v1",
            credential_id=credential_id,
            secret=credential_secret,
            facility_ref=facility_ref,
        )

    def _validate_destination(self, url: str) -> None:
        parsed = urlsplit(url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise PMSConfigurationError("PMS endpoint must be an absolute HTTP(S) URL")
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise PMSConfigurationError("PMS endpoint must not contain credentials, query strings or fragments")
        host = parsed.hostname.lower().rstrip(".")
        is_local_name = host in {"localhost", "localhost.localdomain"}
        try:
            ip = ipaddress.ip_address(host)
            is_loopback = ip.is_loopback
            if parsed.scheme != "https" and not (self.allow_insecure_http and self.allow_local_destinations and is_loopback):
                raise PMSConfigurationError("PMS HTTP transport requires HTTPS outside explicitly allowed local development")
            self._reject_ip(ip, allow_local=self.allow_local_destinations)
            return
        except ValueError:
            pass
        if parsed.scheme != "https" and not (self.allow_insecure_http and self.allow_local_destinations and is_local_name):
            raise PMSConfigurationError("PMS HTTP transport requires HTTPS outside explicitly allowed local development")
        try:
            infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)
        except OSError as exc:
            raise PMSConfigurationError("PMS hostname could not be resolved") from exc
        addresses = {info[4][0] for info in infos}
        for address in addresses:
            self._reject_ip(ipaddress.ip_address(address), allow_local=self.allow_local_destinations and is_local_name)

    @staticmethod
    def _reject_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address, *, allow_local: bool) -> None:
        if allow_local and ip.is_loopback:
            return
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast or ip.is_unspecified:
            raise PMSConfigurationError("PMS destination resolves to a forbidden network address")

    async def _client_for_request(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                trust_env=False,
                timeout=httpx.Timeout(self.timeout_seconds, connect=self.timeout_seconds),
                follow_redirects=False,
                headers={"User-Agent": "SmartParking-Network/1.0"},
            )
        return self._client

    def _connection(self, parking_id: str) -> PMSConnection:
        connection = self.facilities.get(parking_id)
        if connection is None:
            raise PMSConfigurationError(f"No PMS connection configured for {parking_id}")
        return connection

    async def _request(self, parking_id: str, method: str, path: str, *, params: dict | None = None, body: bytes = b"") -> dict:
        connection = self._connection(parking_id)
        self._validate_destination(connection.base_url)
        request_id = f"net_{uuid4().hex}"
        timestamp = str(int(datetime.now(timezone.utc).timestamp()))
        request_path = f"/network/{connection.api_version}{path}"
        signature = sign_pms_request(
            connection.secret,
            timestamp=timestamp,
            request_id=request_id,
            method=method,
            path=request_path,
            body=body,
        )
        headers = {
            "X-PMS-Key-ID": connection.credential_id,
            "X-PMS-Timestamp": timestamp,
            "X-PMS-Nonce": request_id,
            "X-Request-ID": request_id,
            "X-PMS-Signature": signature,
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        if connection.facility_ref:
            headers["X-PMS-Facility-Ref"] = connection.facility_ref
        url = f"{connection.base_url}{request_path}"
        try:
            client = await self._client_for_request()
            response = await client.request(method, url, params=params, content=body, headers=headers)
        except (httpx.TimeoutException, httpx.NetworkError) as exc:
            raise PMSUnavailableError("PMS transport failed") from exc
        except httpx.HTTPError as exc:
            raise PMSUnavailableError("PMS transport error") from exc
        if response.is_redirect or response.is_informational:
            raise PMSMalformedResponseError("PMS redirects are not accepted")
        if response.status_code in {401, 403}:
            raise PMSAuthenticationError("PMS authentication rejected")
        if response.status_code >= 500:
            raise PMSUnavailableError("PMS service failure")
        if response.status_code >= 400:
            raise PMSMalformedResponseError(f"PMS returned HTTP {response.status_code}")
        try:
            payload = response.json()
        except ValueError as exc:
            raise PMSMalformedResponseError("PMS returned non-JSON response") from exc
        if not isinstance(payload, dict):
            raise PMSMalformedResponseError("PMS response must be a JSON object")
        return payload

    async def verify_facility(self, parking_id: str, facility_metadata: dict) -> bool:
        del facility_metadata
        payload = await self._request(parking_id, "GET", "/verify")
        return payload.get("verified") is True

    async def health_check(self, parking_id: str) -> dict:
        payload = await self._request(parking_id, "GET", "/health")
        status = payload.get("status")
        checked_at = payload.get("checked_at")
        if status not in {"HEALTHY", "DEGRADED", "UNKNOWN"} or not isinstance(checked_at, str):
            raise PMSMalformedResponseError("Invalid PMS health response")
        try:
            parsed = datetime.fromisoformat(checked_at.replace("Z", "+00:00"))
        except ValueError as exc:
            raise PMSMalformedResponseError("Invalid PMS health timestamp") from exc
        return {"status": status, "checked_at": parsed}

    async def get_capabilities(self, parking_id: str) -> dict[str, str]:
        payload = await self._request(parking_id, "GET", "/capabilities")
        capabilities = payload.get("capabilities")
        if not isinstance(capabilities, dict):
            raise PMSMalformedResponseError("Invalid PMS capabilities response")
        result: dict[str, str] = {}
        for code, state in capabilities.items():
            if not isinstance(code, str) or state not in {"AVAILABLE", "UNAVAILABLE", "UNKNOWN"}:
                raise PMSMalformedResponseError("Invalid PMS capability value")
            result[code.upper()] = state
        return result

    async def check_availability(self, parking_id: str, starts_at: datetime, ends_at: datetime, *,
                                 vehicle_type: str | None = None, features: tuple[str, ...] = ()) -> dict:
        body_obj = {
            "start_at": starts_at.astimezone(timezone.utc).isoformat(),
            "end_at": ends_at.astimezone(timezone.utc).isoformat(),
        }
        if vehicle_type is not None:
            body_obj["vehicle_type"] = vehicle_type
            body_obj["features"] = list(features)
        body = json.dumps(body_obj, separators=(",", ":"), sort_keys=True).encode("utf-8")
        payload = await self._request(parking_id, "POST", "/availability", body=body)
        required = {"status", "available_slot_count", "checked_at", "estimated_total_minor", "currency", "basis"}
        if not required.issubset(payload):
            raise PMSMalformedResponseError("Incomplete PMS availability response")
        if payload.get("status") not in {"AVAILABLE", "FULL"}:
            raise PMSMalformedResponseError("Invalid PMS availability status")
        count = payload.get("available_slot_count")
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise PMSMalformedResponseError("Invalid PMS availability count")
        checked_at = payload.get("checked_at")
        if not isinstance(checked_at, str):
            raise PMSMalformedResponseError("Invalid PMS availability timestamp")
        try:
            parsed = datetime.fromisoformat(checked_at.replace("Z", "+00:00"))
        except ValueError as exc:
            raise PMSMalformedResponseError("Invalid PMS availability timestamp") from exc
        payload["checked_at"] = parsed
        return payload
