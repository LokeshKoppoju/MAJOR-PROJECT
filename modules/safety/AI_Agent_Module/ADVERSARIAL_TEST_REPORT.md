# AI / Agent Layer — Adversarial Test Report

**Result: 96 passed, 0 failed.**

The tests validate the standalone deterministic safety shell only. They do not claim that a Gemma/llama.cpp model or real parking tools have been secured; neither is connected in this package.

## Attack areas exercised

- **Tool allowlist and shape:** unknown tools, malformed calls, missing keys, unexpected top-level keys, non-object arguments, and forbidden transport/shell/SQL-control fields.
- **Input hardening:** nested/non-string context, unknown fields, oversized values, control characters, whitespace-only input, malformed request IDs, excessive text, oversized arguments, and malformed receipt encodings.
- **Intent safety:** prompt-injection phrases, ambiguous/mixed intents, cancellation vs generic booking wording, negated booking request, unknown intent, explicit slot status, and fail-closed planning.
- **Argument semantics:** exact argument schemas, string-only bounded values, ISO-8601 timezone-aware timestamps, and start-before-end interval validation.
- **Write authorization:** missing receipt, missing signing configuration, forged/tampered signature, malformed signed payload, wrong action/argument binding, expired receipt, future timestamp, excessive lifetime, and replayed receipt.
- **Idempotency and persistence:** same action/key returns the same execution ID, different action with same key conflicts, consumed receipt survives restart, cached idempotency survives restart.
- **Concurrency:** 100 duplicate requests across two AgentCore instances sharing SQLite return one execution ID; reusing one receipt with distinct keys produces exactly one successful mock execution.
- **Service boundary:** execution disabled without service-token configuration; missing/wrong token rejected; authenticated mock read succeeds.
- **Audit behavior:** bounded diagnostic memory, actor traceability, and no receipt or argument-value leakage.
- **Live process smoke:** Uvicorn health/OpenAPI/plan passed; unauthenticated execution returned `401`; authenticated mock read returned `200`.

## Problems found and fixed

1. Malformed tool calls could crash the validator.
2. Extra arguments could pass to a future adapter.
3. Nested or unknown context values were accepted.
4. Timestamp format, timezone, and interval ordering were not validated.
5. Ambiguous intent text could be classified as an action; slot-status requests had no explicit intent.
6. `user_confirmed: true` could bypass the consent gate.
7. Writes lacked a cryptographically verified, action-bound consent receipt.
8. Receipts could be replayed.
9. Duplicate writes could create distinct execution IDs.
10. Cross-instance idempotency checks had a read-before-write race.
11. The mock execution API had no service-token boundary.
12. Audit memory had no bound and risked retaining sensitive action details.

## Remaining prototype limitations — do not hide these

- No actual LLM is loaded. Prompt-injection testing here proves only that this deterministic parser does not turn the tested text into arbitrary tools; model-specific jailbreaks must be tested after the LLM adapter exists.
- All tool execution returns `MOCKED`; nothing is booked, charged, queried from a real database, or sent to a barrier.
- `/plan` is not authenticated or rate-limited in this prototype. Before an LLM/cost-bearing workflow is attached or the service is exposed beyond localhost/trusted network, add caller authentication and per-user/IP rate limits.
- The execution API uses one service-token value and one active confirmation secret. The trusted User Application backend must authenticate the user, present the exact action for consent, and sign the receipt. Do not put either secret in browser code.
- SQLite supports local shared-file coordination; a multi-host deployment needs a transactional shared database. Receipts/idempotency rows currently have no cleanup/retention job.
- The diagnostic `audit` list is in-memory, not durable/tamper-evident. Add durable centralized audit before production.

## Run from a clean checkout

```powershell
python -m pip install -r requirements.txt
pytest -q
```
