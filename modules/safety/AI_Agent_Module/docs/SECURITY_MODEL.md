# AI / Agent Security Model

1. The LLM is not a security authority. Its output is untrusted until deterministic policy validates it.
2. Only the fixed allowlist in `app/core.py` can be selected.
3. Each tool accepts only its exact defined argument set. Nested values, unexpected fields, transport controls, non-string values, control characters, excessive values, and invalid time intervals are rejected.
4. Ambiguous/mixed intents fail closed with no tool calls.
5. State-changing tools require an HMAC-signed, short-lived, action-bound confirmation receipt. A caller-supplied boolean is not proof of consent.
6. Confirmation receipts are single-use. Receipt consumption and mock execution idempotency are recorded transactionally in SQLite.
7. The tool-execution API is disabled unless a strong `AGENT_SERVICE_TOKEN` is configured, and then requires `X-Agent-Service-Token` from the trusted backend.
8. The trusted User Application backend authenticates the user, obtains explicit consent, and signs the exact action. The confirmation secret is server-side only; the agent does not mint receipts.
9. The prototype uses a local SQLite database. It coordinates across processes sharing the same file on one host; it is not a multi-host distributed lock/store.
10. This implementation executes mock tools only. It has no direct PMS, Network, payment, database query, shell, arbitrary HTTP, or barrier integration.
11. Final booking authorization remains with PMS, and physical gate authorization remains with Physical Access-Control.
12. Diagnostic audit events avoid tool argument values and receipt secrets, but are bounded in-memory only. Durable/central audit logging is a production integration requirement.
