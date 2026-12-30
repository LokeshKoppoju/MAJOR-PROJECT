# Network -> PMS HTTP Transport

This transport is the real outbound boundary for the frozen Parking Network module.

## Request authentication

Each request is signed with HMAC-SHA256 over:

```text
UNIX_TIMESTAMP
REQUEST_ID
HTTP_METHOD
REQUEST_PATH
SHA256(BODY)
```

Headers:

- `X-PMS-Key-ID`
- `X-PMS-Timestamp`
- `X-PMS-Nonce`
- `X-Request-ID`
- `X-PMS-Signature`
- optional `X-PMS-Facility-Ref`

The PMS rejects stale timestamps, invalid signatures and replayed request IDs.

## PMS endpoints

```text
GET  /network/v1/verify
GET  /network/v1/health
GET  /network/v1/capabilities
POST /network/v1/availability
```

Only read/verification operations are implemented in `HTTPPMSAdapter`. State-changing parking operations remain explicit PMS-authoritative routes and are not exposed as a generic proxy.

## Security boundary

- Facility credentials are stored encrypted in the Network database.
- The raw secret is never written to Network audit events or URLs.
- Redirects are rejected.
- Endpoint URLs cannot contain userinfo, query strings or fragments.
- Production requires HTTPS.
- Local HTTP is available only through explicit development settings.
- Private, loopback, link-local, multicast, reserved and unspecified destinations are blocked unless explicitly allowed for local development.
- Read operations may be retried by the existing Network discovery policy. No state-changing HTTP operation is added to this adapter.
- PMS remains authoritative for health, capability and time-window availability data.

## Credential rotation

The Network already supports overlapping active credentials. Configure the new secret in the PMS as the current credential, optionally retain the previous credential during the overlap window, verify signed requests, then finalize the Network rotation.

## Prototype limitation

The endpoint is DNS-resolved and validated immediately before each request. A production deployment should additionally pin/validate the resolved destination at connection time to eliminate the remaining DNS-rebinding race window.
