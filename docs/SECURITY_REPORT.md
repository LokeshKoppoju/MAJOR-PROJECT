# Security review · 19 December 2026

## Controls exercised

Customer and staff authentication, session and CSRF validation, portal origin policy, tenant boundaries, protected approval handling, quote validation, QR/PAC checks, model error handling and workflow lease fencing have automated coverage. The customer composer sends only chat and action data. Rendered messages use text nodes. Customer progress hides internal requests. Staff manual verification records an attestation. No independent government identity verification is provided.

Sensitive actions use separate previews. A chat approval is associated with its session at save time. A protected executor checks receipt, identity, action arguments, expiry, replay and backend preconditions. A model message cannot spend it. The gateway returns verified outcomes. The PMS persists mapped INR amounts in integer paisa with a legacy mirror for compatibility. Existing API calculations still cross numeric JSON boundaries. Reconcile historical values before any non-sandbox use.

Request counters use atomic SQLite upserts by hashed peer and bucket. A fixed body limit of 100,000 bytes applies in the gateway. Shared proxy addresses can share limits. Worker processes receive restricted environment settings. They run as trusted processes on the same host and are not OS-isolated from the host filesystem. Refuse public exposure of private service ports.

## Dependency check

The initial staging dependency scan reported 17 advisory entries across cryptography and Starlette, including repeated identifiers. Upgraded the FastAPI/Starlette pair and cryptography, regenerated the staging pins and retested the stack. The final PyPI advisory scan reported no known vulnerabilities for 30 explicit pins. The scan excludes Docker base layers, training-only packages, external services and source-level issues. It is a snapshot of the advisory feed.

## Remaining release gates

Use separate production identities and service ACLs, rotated managed secrets, authenticated private transport, hardened reverse proxies, MFA for privileged roles, append-only external audit storage, private backup testing and incident procedures. Review data-processing consent for external inference, vendor retention, location handling and audit deletion. Restrict operator access to SQL and model promotion. Perform independent abuse, load and penetration testing before exposing the system. No live processor or hardware controls were used.
