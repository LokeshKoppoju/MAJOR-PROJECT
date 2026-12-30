from __future__ import annotations

import hashlib
import hmac
import uuid
from decimal import Decimal, ROUND_HALF_UP
from dataclasses import dataclass
from typing import Protocol
import httpx

from .config import settings


@dataclass(frozen=True)
class PaymentResult:
    succeeded: bool
    provider_reference: str
    failure_reason: str | None = None


class PaymentProvider(Protocol):
    def charge(self, *, amount: float, idempotency_key: str, purpose: str) -> PaymentResult: ...


class MockPaymentProvider:
    """Deterministic payment adapter for the prototype; never handles real money."""
    def __init__(self, result: str | None = None):
        self.result = result or settings.payment_mock_result
        self._results: dict[str, PaymentResult] = {}

    def charge(self, *, amount: float, idempotency_key: str, purpose: str) -> PaymentResult:
        if idempotency_key in self._results:
            return self._results[idempotency_key]
        succeeded = self.result == "success"
        ref = "MOCK-" + hashlib.sha256(idempotency_key.encode()).hexdigest()[:20].upper()
        result = PaymentResult(succeeded, ref, None if succeeded else "Mock payment declined")
        self._results[idempotency_key] = result
        return result


class RazorpayPaymentProvider:
    """Razorpay Payment Links adapter. A link is never treated as paid until a
    server-side fetch confirms status, INR amount and full collection.
    """
    def __init__(self, key_id: str, key_secret: str, webhook_secret: str,
                 callback_url: str, timeout: float = 12.0, client=None):
        self.key_id = key_id
        self.key_secret = key_secret
        self.webhook_secret = webhook_secret
        self.callback_url = callback_url
        self.timeout = timeout
        self.client = client

    def _request(self, method: str, path: str, *, payload=None, headers=None):
        safe_headers = dict(headers or {})
        if self.client is not None:
            response = self.client.request(method, f"https://api.razorpay.com{path}",
                auth=(self.key_id, self.key_secret), json=payload, headers=safe_headers, timeout=self.timeout)
        else:
            response = httpx.request(method, f"https://api.razorpay.com{path}",
                auth=(self.key_id, self.key_secret), json=payload, headers=safe_headers,
                timeout=self.timeout, trust_env=False)
        response.raise_for_status()
        body = response.json()
        if not isinstance(body, dict):
            raise RuntimeError("Razorpay returned an invalid response")
        return body

    def create_payment_link(self, *, amount_minor: int, reference_id: str,
                            description: str, expire_by: int) -> dict:
        if amount_minor <= 0:
            raise ValueError("Payment amount must be positive")
        body = self._request("POST", "/v1/payment_links", payload={
            "amount": int(amount_minor), "currency": "INR", "accept_partial": False,
            "reference_id": reference_id[:40], "description": description[:255],
            "expire_by": int(expire_by), "callback_url": self.callback_url,
            "callback_method": "get", "notify": {"sms": False, "email": False},
            "reminder_enable": False,
        })
        link_id = body.get("id")
        short_url = body.get("short_url")
        if not isinstance(link_id, str) or not isinstance(short_url, str) or not short_url.startswith("https://"):
            raise RuntimeError("Razorpay did not return a valid payment link")
        if int(body.get("amount", -1)) != amount_minor or str(body.get("currency", "")).upper() != "INR":
            raise RuntimeError("Razorpay payment link amount/currency mismatch")
        return body

    def fetch_payment_link(self, provider_link_id: str) -> dict:
        return self._request("GET", f"/v1/payment_links/{provider_link_id}")

    def verify_webhook_signature(self, body: bytes, signature: str) -> bool:
        if not self.webhook_secret or not signature:
            return False
        expected = hmac.new(self.webhook_secret.encode(), body, hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, signature)

    def verify_callback_signature(self, *, link_id: str, reference_id: str,
                                  status: str, payment_id: str, signature: str) -> bool:
        message = "|".join((link_id, reference_id, status, payment_id)).encode()
        expected = hmac.new(self.key_secret.encode(), message, hashlib.sha256).hexdigest()
        return bool(signature) and hmac.compare_digest(expected, signature)

    def refund(self, *, payment_id: str, amount_minor: int, idempotency_key: str) -> dict:
        """Create an idempotent refund for a captured payment.

        The same key and exact payload must be reused if the outcome is uncertain.
        ParkFlow callers persist a refund intent before calling this method.
        """
        if amount_minor <= 0:
            raise ValueError("Refund amount must be positive")
        key = str(idempotency_key).strip()
        if len(key) < 10 or len(key) > 36 or not all(ch.isalnum() or ch in "-_" for ch in key):
            raise ValueError("Razorpay refund idempotency key must be 10-36 alphanumeric, dash or underscore characters")
        receipt = key[:40]
        return self._request("POST", f"/v1/payments/{payment_id}/refund", payload={
            "amount": int(amount_minor), "receipt": receipt,
            "notes": {"parkflow_refund_key": key[:200]}
        }, headers={"X-Refund-Idempotency": key})

    def fetch_refund(self, *, payment_id: str, refund_id: str) -> dict:
        if not payment_id or not refund_id:
            raise ValueError("Payment and refund identifiers are required")
        return self._request("GET", f"/v1/payments/{payment_id}/refunds/{refund_id}")

    def fetch_refunds(self, *, payment_id: str) -> dict:
        if not payment_id:
            raise ValueError("Payment identifier is required")
        return self._request("GET", f"/v1/payments/{payment_id}/refunds")


@dataclass(frozen=True)
class BarrierResult:
    acknowledged: bool
    controller_reference: str
    failure_reason: str | None = None


class BarrierController(Protocol):
    def open_barrier(self, *, gate_id: str, command_id: str, direction: str) -> BarrierResult: ...


class MockBarrierController:
    """Simulation adapter. A real facility must replace this with its gate controller."""
    def __init__(self, result: str | None = None):
        self.result = result or settings.barrier_mock_result
        self._commands: dict[str, BarrierResult] = {}

    def open_barrier(self, *, gate_id: str, command_id: str, direction: str) -> BarrierResult:
        if command_id in self._commands:
            return self._commands[command_id]
        succeeded = self.result == "success"
        result = BarrierResult(succeeded, f"SIM-{uuid.uuid4().hex[:16]}",
                               None if succeeded else "Simulated barrier controller failure")
        self._commands[command_id] = result
        return result


class HTTPBarrierController:
    """Adapter for a trusted local gate-controller bridge.

    The bridge is responsible for safely controlling the actual relay/PLC and for
    deduplicating command_id values durably. The service never drives motor GPIOs.
    The bridge contract is POST <base_url>/commands/open with a signed bearer token
    and JSON {command_id, gate_id, direction}; response must include acknowledged=true.
    """
    def __init__(self, base_url: str, token: str, timeout: float = 4.0):
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout = timeout

    def open_barrier(self, *, gate_id: str, command_id: str, direction: str) -> BarrierResult:
        try:
            response = httpx.post(
                f"{self.base_url}/commands/open",
                headers={"Authorization": f"Bearer {self.token}", "Idempotency-Key": command_id},
                json={"command_id": command_id, "gate_id": gate_id, "direction": direction},
                timeout=self.timeout,trust_env=False,
            )
            response.raise_for_status()
            body = response.json()
            if body.get("acknowledged") is True:
                return BarrierResult(True, str(body.get("controller_reference") or command_id))
            return BarrierResult(False, str(body.get("controller_reference") or "unknown"),
                                 str(body.get("reason") or "Controller did not acknowledge the open command"))
        except Exception as exc:
            # A timeout may be an ambiguous result (the gate could have opened).
            # The same command ID is sent on retry; controller-side deduplication is mandatory.
            return BarrierResult(False, command_id, f"HTTP controller error: {exc.__class__.__name__}")


def normalize_verified_plate(value: str) -> str:
    """Normalize staff/device-attested registered vehicle text, not camera data."""
    plate = "".join(ch for ch in value.upper().strip() if ch.isalnum())
    if not 4 <= len(plate) <= 20:
        raise ValueError("Invalid registered vehicle plate")
    return plate


payment_provider: PaymentProvider = (
    RazorpayPaymentProvider(settings.razorpay_key_id, settings.razorpay_key_secret,
                            settings.razorpay_webhook_secret, settings.razorpay_callback_url,
                            settings.razorpay_timeout_seconds)
    if settings.payment_mode == "razorpay" else MockPaymentProvider()
)
barrier_controller: BarrierController = (
    HTTPBarrierController(settings.barrier_controller_url, settings.barrier_controller_token, settings.barrier_timeout_seconds)
    if settings.barrier_controller_url else MockBarrierController()
)
