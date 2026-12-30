# Smart Parking — AI / Agent Layer

Standalone deterministic safety shell for a future Supervisor LLM (including the planned Gemma/llama.cpp adapter). **No LLM is loaded in this module and no real parking, payment, database, or barrier tool is called.** `execute-mock` returns a mock result only.

## Responsibilities

- Deterministic intent classification and plan construction.
- Fixed tool allowlist and exact per-tool argument schemas.
- Input size/type/character checks and timezone-aware interval validation.
- Fail-closed handling for ambiguous intents and prompt-injection text.
- Signed, short-lived confirmation receipts for state-changing tools; a client boolean is never accepted as proof of consent.
- Persistent, one-use receipt replay prevention and idempotency records in SQLite.
- Cross-thread/cross-process serialization of idempotency writes on a shared local SQLite database.
- A service-token boundary on the tool-execution API.
- Bounded in-memory diagnostic audit events without logging tool argument values or receipt secrets.

## Run on Windows PowerShell

From this folder, configure secrets for the trusted backend integration. Generate each secret separately; do not put them in browser JavaScript or commit them to source control:

```powershell
$env:AGENT_SERVICE_TOKEN = (python -c "import secrets; print(secrets.token_urlsafe(48))")
$env:AGENT_CONFIRMATION_SECRET = (python -c "import secrets; print(secrets.token_urlsafe(48))")
$env:AGENT_STATE_DB = ".\agent_state.sqlite3"
uvicorn app.main:app --host 127.0.0.1 --port 8030
```

Swagger: `http://127.0.0.1:8030/docs`

`AGENT_SERVICE_TOKEN` must be at least 32 bytes. The `POST /api/v1/agent/execute-mock` endpoint returns `503` if that setting is absent/too short and `401` if the caller's `X-Agent-Service-Token` is missing or incorrect. The service token is for the trusted User Application backend; never send it to an untrusted browser.

`AGENT_CONFIRMATION_SECRET` must also be at least 32 bytes. If it is not configured, write-tool execution is denied. A trusted, authenticated User Application backend signs a confirmation receipt only after the user confirms the exact action. The secret must remain server-side.

The state database must be persistent and protected by OS/database permissions. SQLite coordination in this version applies to processes on the same host sharing the same database file; it is not a distributed multi-host coordination service.

## Confirmation receipt contract

See [`docs/CONFIRMATION_RECEIPT.md`](docs/CONFIRMATION_RECEIPT.md). The receipt binds one actor, one write tool, and the SHA-256 hash of the exact normalized arguments. It expires within five minutes and is single-use. The agent does not expose an endpoint that mints these receipts.

## Tests

Run:

```powershell
python -m pip install -r requirements.txt
pytest -q
```

Current adversarial/regression suite: **96 passed**.

## Frozen boundary / limitations

- LLM output, once added, is untrusted proposed intent and tool arguments.
- Only allowlisted logical tools are available; extra arguments and transport-control arguments are rejected.
- Read-only tools need no confirmation receipt; every state-changing tool does.
- The agent has no direct DB, shell, arbitrary HTTP, payment-provider, PMS, Network, or physical barrier integration.
- Final booking authorization remains with PMS. Physical gate authorization remains with the Physical Access-Control module.
- Tool-execution API service authentication is present, but user authentication and confirmation issuance must be enforced by the trusted User Application backend.
- Audit events in `AgentCore.audit` are bounded in-memory diagnostics, not a durable compliance audit log. Persist/centralize audit events before any production integration.
- This is a prototype safety shell, not a production deployment. Before integration, test the actual trusted-backend authentication, confirmation signing, and shared persistent-store configuration end to end.
