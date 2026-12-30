# Module 3 Security Model

## Trust boundary
Only the PMS is expected to issue access commands. The module treats every inbound command as untrusted until signature, time, facility, gate, direction, replay, and state checks pass.

## Non-authority principle
This module cannot create a parking authorization. `authorization_ref` is only an opaque reference for traceability. No QR/ANPR interpretation is implemented here.

## Command authentication
HMAC-SHA256 over canonical JSON. Each command has a key id, nonce, command id, issued time and expiry. Production deployment should use an external KMS/HSM or equivalent secret store and transport TLS.

## Anti-replay
A nonce can be consumed once. A command id is idempotent only when its payload fingerprint is identical. Reusing a command id with a changed payload is a conflict.

## Physical safety
Controller acceptance is required before state becomes OPEN. Controller failure moves the gate to FAULT and returns 503. A FAULT gate cannot be opened until an explicit recovery/maintenance procedure resets it.
