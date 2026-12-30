# V26: Lara reliability, deadlines and complex input

## Root causes (reproduced against the original code with a fixture model)
1. Lara's planner was capped at `min(12, GEMMA_TIMEOUT_SECONDS)`; a 15 s reply failed at 12.0 s.
2. The 30 s background probe (8 s limit) queued behind real requests, timed out, opened the circuit,
   and the next customer was rejected immediately.
3. One Lara turn interpreted the same message several times (planner, Supervisor, composer), in
   addition to the sequential agent-worker calls.
4. HTTPX timeouts apply per socket operation, so they did not bound a whole exchange.
5. The server parser lost or changed constraints ("30 minutes later" became a 30-minute stay).

Which of 1 and 2 caused a given production failure cannot be told from a `ReadTimeout` log line.

## Deadline policy
| Stage | Bound |
|---|---|
| Lara turn, model work | `LARA_PLANNING_TIMEOUT_SECONDS` (default 45, 5-120), shared by planner and later optional calls |
| One call | also never above `GEMMA_TIMEOUT_SECONDS` |
| Queue wait | spent from the same deadline |
| Connect | at most 10 s; one retry for connection failures only, same deadline |
| Response | total wall clock, 64 KiB limit, cancellable |

Agent workflows keep `AGENT_WORKFLOW_TIMEOUT`. PMS and Network reads keep their own timeouts and are
not part of the model budget. The budget starts at the first model stage, not at HTTP arrival.

## Error codes (logged with a request ID)
INFERENCE_QUEUE_TIMEOUT, MODEL_CONNECT_TIMEOUT, MODEL_READ_TIMEOUT, MODEL_HTTP_ERROR,
MODEL_AUTH_ERROR, MODEL_RESPONSE_TOO_LARGE, MODEL_INVALID_JSON, MODEL_WRONG_IDENTITY,
MODEL_OUTPUT_TRUNCATED, MODEL_SCHEMA_VALIDATION_FAILED, MODEL_CIRCUIT_OPEN,
WORKER_DEADLINE_EXCEEDED, REQUEST_CANCELLED.

The circuit ignores cancellations, request-specific 4xx errors and timeouts caused by a budget under
10 s. Each call logs `inference {queue_ms, first_byte_ms, total_ms, prompt_tokens,
completion_tokens, prompt_ms, tokens_per_second, validation_ms, retries, outcome}`. Requests are not
streamed, so first_byte_ms is time to response headers, not time to first token.

## Measurements (fixture model, not Gemma)
- Lara planner prompt, synthetic 10-facility state: 8351 to 3025 characters.
- Model calls per turn, real local stack with workers: search 6 to 5, correction 8 to 5,
  free-form search 10 to 8.
- 16 targeted parser cases: original 3, updated 16. These were chosen to cover found defects and are
  not a general accuracy score.
- Token counts, live latency, P95 and live accuracy: NOT MEASURED.

## Known limitations
- Workers still make one model call each, in sequence. This is the largest remaining model cost.
- Typed HTTP chat cannot detect a client disconnect; voice turns can be cancelled.
- The Supervisor adapter checks its total deadline between chunks, and does not use the circuit.
- Existing reservations cannot be rescheduled from chat.
- "Same facility as before, but tomorrow" searches again; the earlier choice is not retained.
- "Closest if prices are similar" and CCTV cannot be enforced; Lara says so on search results.
- A search with several dates or a time with no am/pm may still need a clarification.
- The parser understands English patterns; unusual phrasing depends on the model.
- A crashed process holding an ACTIVE queue ticket blocks until that ticket's deadline.

## Validate
    python scripts/run_all_tests.py
    python scripts/verify_gemma_bridge.py
    python scripts/evaluate_lara_live.py planner --repeat 5
    python scripts/evaluate_lara_live.py gateway --email <test customer> --repeat 3

## Post-review corrections (30 December 2026)

A follow-up review of the release ZIP made three narrow corrections:

1. `application/model_transport.py` now explicitly awaits asynchronous-generator shutdown on its private event loop before closing it. The cleanup is bounded to one second and does not wait for the default executor, so a stuck DNS lookup cannot turn the request deadline into an unbounded shutdown wait.
2. `scripts/evaluate_lara_live.py planner` now reports Gemma's planner-action check separately from deterministic fact extraction performed by `conversation_manager.explicit_updates()`. The latter is explicitly labelled as deterministic application-parser output, not Gemma constraint-extraction accuracy.
3. Gateway scenario 4 now begins with its own baseline search and correction. Scenarios 5 and 6 continue that same scenario-4 conversation. The evaluator still never sends an approval or booking-commit action; any returned pending preview is explicitly discarded.

### Verification after these corrections

- `tests/test_v26_lara_reliability.py`: **46 passed** with `PYTHONASYNCIODEBUG=1` and warnings enabled. The previous un-awaited `aclose` RuntimeWarning did not recur. Five remaining warnings are FastAPI `on_event` deprecation warnings from application startup/shutdown registration.
- Related isolated Lara/model tests: **17 passed, 1 skipped, 7 deselected**. Service-dependent gateway tests were excluded from this isolated run.
- A broader combined invocation exposed **7 setup errors** because the required multi-service test stack was not running (`scripts/launch_test_services.py`). These are environment/service-startup blockers, not assertion failures; those gateway tests remain unverified here.
- `python -m compileall -q application scripts tests`: passed.
- `python scripts/evaluate_lara_live.py --help`: passed.
- **Live Gemma planner inference and live gateway evaluation have not been run as part of this review.** No real-model accuracy or latency claim is made.


## Final review corrections (30 December 2026)

A second audit of the V26 source ZIP reproduced the location parsing defect from the reported
HITEC City request. The explicit-facts parser previously captured `Cyber Towers From 10 AM To
12 PM` as one location string. It now stops the location before `from <time>` and `between
<time>` ranges. The local demo directory also resolves the Cyber Towers landmark to a fixed
Hyderabad search-origin coordinate, avoiding an optional external geocoder for this known landmark.
This coordinate is an origin for proximity search, not a claim that a ParkFlow facility is located
at Cyber Towers.

Worker/model `handoff` decisions are now represented as a typed `HANDOFF_REQUIRED` result rather
than a `ValueError` worker crash. The gateway converts that result into a clarification response
(HTTP 422), so the customer can clarify instead of receiving the generic worker-unavailable message.
Tool failures in the gateway journal now retain a bounded, sanitized HTTP status/detail or exception
summary, and dependent task failures preserve that cause rather than only `RuntimeError`.

### Verification for these corrections

- Location parsing, local landmark resolution, worker handoff and V26 reliability tests: **53 passed**.
- Separate real-subprocess tests passed for four-role collaboration, one-facility retry, and the
  independent directory/search worker. These tests use a fixture OpenAI-compatible model endpoint,
  not live Gemma.
- `python -m compileall -q application scripts tests`: passed.
- The worker startup fixture now allows 30 seconds for all nine role processes to heartbeat; this
  avoids false setup failures under slow test-host process startup.
- **Still not verified in this audit:** live Gemma response quality/latency and the complete
  Windows gateway + user's configured Gemma endpoint + real local PMS/Network stack. These require
  the user's runtime credentials, services and data. The test results above are not a claim that
  those live systems were executed.

## Facility-directory intent routing correction (30 December 2026)

A follow-up inspection of the delivered source ZIP reproduced why customer phrasing such as
`List the facilities available in the system.` could be sent into the parking-trip clarification
flow. Both the Lara fast path and the conversation manager previously depended on a narrow,
exact directory-listing regular expression. The planner prompt said directory requests should
`continue`, but the downstream deterministic parser did not recognise the longer wording; with
an existing `search_parking` conversation state, the fallback asked for arrival day/time.

The correction adds one shared directory-intent classifier used by both layers. It recognises
listing verbs plus facility/facilities, tolerates qualifiers such as `registered` and
`available in the system`, and explicitly excludes time- or location-specific parking searches.
A directory listing bypasses the Gemma planner and reads the registered directory; it does not
require an arrival interval or vehicle. Regression tests cover the exact reported phrase, the
`show me all registered parking facilities` variant, stale search state, and negative cases that
must remain parking searches.

Verification for this correction:
- The focused V26 reliability suite and its new directory-routing tests are run as part of this
  package's release checks.
- An end-to-end HTTP regression is included in `tests/test_v21_architecture.py`; it requires the
  local multi-service test stack and is not represented as run in this isolated audit.
- This correction does not establish live Gemma quality, multi-agent booking, or the complete
  user's Windows environment. Those still require live verification on that machine.
