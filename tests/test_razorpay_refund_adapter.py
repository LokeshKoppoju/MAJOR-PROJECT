import httpx
import pytest

from modules.network.Parking_Management_System_NETWORK_TRANSPORT.app.adapters import RazorpayPaymentProvider


def test_refund_sends_provider_idempotency_header_and_receipt():
    seen = {}
    def handler(request):
        seen["headers"] = request.headers
        seen["body"] = request.read().decode()
        return httpx.Response(200, json={"id": "rfnd_123", "payment_id": "pay_123", "amount": 5000,
                                        "currency": "INR", "status": "processed"})
    provider = RazorpayPaymentProvider("key", "secret", "webhook-secret", "https://example.test/callback",
                                       client=httpx.Client(transport=httpx.MockTransport(handler)))
    result = provider.refund(payment_id="pay_123", amount_minor=5000, idempotency_key="pfref_123456789012345678901234")
    assert result["status"] == "processed"
    assert seen["headers"]["X-Refund-Idempotency"] == "pfref_123456789012345678901234"
    assert '"receipt":"pfref_123456789012345678901234"' in seen["body"]


def test_refund_rejects_invalid_idempotency_key_before_network_call():
    provider = RazorpayPaymentProvider("key", "secret", "webhook-secret", "https://example.test/callback")
    with pytest.raises(ValueError):
        provider.refund(payment_id="pay_123", amount_minor=5000, idempotency_key="short")
