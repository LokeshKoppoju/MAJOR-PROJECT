# Adversarial Test and Implementation Status

## Result

- **96 tests passed** in the full standalone suite.
- **0 failures** in the latest run.
- The suite includes the original behaviors plus malformed input, tool-schema abuse, prompt-injection text, ambiguous intents, confirmation receipt abuse, stale/future receipts, replay, persistence across restart, idempotency conflicts, and threaded/cross-instance concurrency.

## Issues found and fixed during the attack

1. Malformed `tool` and `arguments` values could crash validation rather than return a rejection.
2. Extra tool arguments were accepted; arguments are now exact-schema and bounded.
3. Context accepted nested/non-string/unknown values and oversized fields; it is now allowlisted and bounded.
4. Time ranges were accepted without timezone/ordering checks; now use timezone-aware ISO-8601 and require start < end.
5. Ambiguous mixed requests could be misclassified; conflicts now fail closed. Explicit slot-status intent maps to a read-only tool.
6. A plain `user_confirmed: true` was treated as proof of consent; it is rejected by the API schema. Writes require an action-bound HMAC receipt from the trusted backend.
7. Confirmation receipts were not replay-protected; one-use receipt IDs are stored persistently.
8. Duplicate write requests could return distinct execution IDs; persistent idempotency returns the original result for the same key/action and rejects key reuse for a different action.
9. Two independent AgentCore instances could race while checking idempotency; `BEGIN IMMEDIATE` now serializes check + consume + result write on shared local SQLite.
10. The mock execution route had no service boundary; it is disabled unless a 32+ byte `AGENT_SERVICE_TOKEN` is configured and then requires `X-Agent-Service-Token`.
11. Non-canonical Base64URL signature encodings were accepted; receipt decoding now requires canonical encoding.
12. Audit memory could grow without limit and included too much risk of argument leakage; it is capped at 10,000 lightweight events and avoids logging argument values/receipts.

## Deliberate non-goals / not claimed as complete

- No Gemma/llama.cpp model is connected in this module.
- No real parking, booking, payment, PMS, Network, database, shell, HTTP, or barrier tools execute here; successful tool execution returns `MOCKED`.
- The trusted User Application backend must perform user authentication and issue receipts only after explicit user consent.
- SQLite persistence is a same-host prototype, not a distributed database/lock service.
- Audit diagnostics are in-memory only; durable/central audit is required before production.
- Real integration requires a separate end-to-end security pass against the actual trusted backend, adapters, and persistent infrastructure.

## Test command

```powershell
pytest -q
```
