# Network -> PMS Machine Authentication

The PMS exposes a dedicated machine-to-machine boundary under `/network/v1/*`.

## Authentication

Every request requires HMAC-SHA256 authentication with timestamp and unique request ID. The canonical signature is:

```text
UNIX_TIMESTAMP
REQUEST_ID
HTTP_METHOD
REQUEST_PATH
SHA256(BODY)
```

Replay protection is persistent in the PMS database through `network_request_nonces`.

## Endpoints

- `GET /network/v1/verify`
- `GET /network/v1/health`
- `GET /network/v1/capabilities`
- `POST /network/v1/availability`


## Credential rotation

The PMS accepts a current credential and an optional previous credential during rotation. Configure the new Network-issued credential before finalizing the rotation on the Network side.
