# State-Changing Tool Confirmation Receipt

The Agent API does **not** accept `user_confirmed: true` and does not provide a public receipt-minting endpoint. A trusted User Application backend must authenticate the user, show the exact action/arguments for confirmation, receive explicit user consent, and sign a receipt server-side.

## Payload

The base64url payload is canonical JSON with exactly these fields:

```json
{
  "version": 1,
  "jti": "unique-one-use-id",
  "actor_id": "authenticated-user-id",
  "tool": "create_hold",
  "arguments_sha256": "sha256-of-canonical-action-json",
  "issued_at": 1790000000,
  "expires_at": 1790000120
}
```

`arguments_sha256` is SHA-256 over compact JSON with sorted keys for this object (and the exact normalized argument strings):

```json
{"tool":"create_hold","arguments":{"end_time":"...","parking_id":"P1","slot_code":"A01","start_time":"...","vehicle_id":"V1"}}
```

The receipt is `base64url(canonical_payload) + "." + base64url(HMAC-SHA256(secret, encoded_payload_ascii))`. Padding is removed from base64url strings. The shared secret is `AGENT_CONFIRMATION_SECRET` and must be 32 bytes or longer. Use a cryptographically random secret and protect it like a credential.

## Trusted backend example

This example belongs in the **trusted backend only**. Do not ship it or its secret to a browser/client. Normalize values in exactly the same way as the Agent tool schema before asking the user to confirm and before signing.

```python
import base64
import hashlib
import hmac
import json
import secrets
import time


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def issue_confirmation(secret: bytes, actor_id: str, tool: str, arguments: dict[str, str]) -> str:
    action = {"tool": tool, "arguments": arguments}
    arguments_sha256 = hashlib.sha256(
        json.dumps(action, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    now = int(time.time())
    payload = {
        "version": 1,
        "jti": secrets.token_urlsafe(24),
        "actor_id": actor_id,
        "tool": tool,
        "arguments_sha256": arguments_sha256,
        "issued_at": now,
        "expires_at": now + 120,
    }
    encoded_payload = b64url(
        json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    )
    signature = hmac.new(secret, encoded_payload.encode("ascii"), hashlib.sha256).digest()
    return encoded_payload + "." + b64url(signature)
```

The example does not authenticate the user; the surrounding User Application backend must do so before calling it. The same receipt must not authorize a different tool or arguments. After use, replay is rejected. An identical retry should reuse the same `idempotency_key` so the previous result is returned rather than attempting a second action.
