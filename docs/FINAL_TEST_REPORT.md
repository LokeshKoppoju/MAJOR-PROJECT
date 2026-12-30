# ParkFlow V26 — test evidence

**Verification date:** 29 December 2026.  
**Environment:** Linux, Python 3.13.5, pytest 9, system Chromium `/usr/bin/chromium`. Some service-dependent tests require isolated local stacks. The full root pytest suite did not finish in one invocation; results below are targeted suites and must not be summed as unique tests where they overlap.

## Completed verification groups

| Scope | Result | Notes |
|---|---:|---|
| Five standalone module suites via `python scripts/run_all_tests.py --modules-only` | **356 passed** | Active PMS, Network HTTP transport, Safety, Supervisor and Physical Access. |
| `tests/test_distributed_agents.py` | **6 passed** | Nine worker-role processes with HTTP model fixture; lease recovery, evidence validation and read-only tool contracts. The run exposed and fixed default handoff being incorrectly added to roles that do not register it. |
| `tests/test_dynamic_orchestration.py` | **6 passed** across separated invocations | Retry, dead facility exclusion, no-availability abstention, bounded batch verification and planner guard checks. Running all cases together stalled after the first four due to subprocess fixture lifecycle; cases were rerun individually/in smaller groups. |
| Shared task graph + Supervisor hardening | **9 passed** | Includes live-planner contract failure handling and deferred payment marker validation. |
| Focused root contract/config/booking group | **43 passed** | Adaptive booking gateway, orchestration, agent health/runtime/startup, approvals, pagination, config. |
| Research HTTP harness + metrics + cache | **29 passed** | Oracle-based availability accuracy, recommendation MRR, sample-weighted aggregation, None-safe paired comparisons, cache fail-open/reconnect and invalid configuration. |
| Lara context with live gateway services | **16 passed** | Preference continuity, intent correction and safe review handoff. |
| Gateway review/security regression | **16 passed** | Request, owner, CSRF, facility feature, access and identity review cases. |
| Master workflows + V20/V21 architecture regression | **19 passed** | Updated the historical 15-agent assertion to the actual V26 role registry and verifies the Operations Agent handoff for slot inspection. |
| ML/API integration | **8 passed** | Current signals, forecast/fallback and model API integration. |
| Account/onboarding/admin/reporting/support APIs | **26 passed** | Portal ownership and API boundary checks. |
| Backup, TLS edge, launcher, local environment, handoff and start-up checks | **21 passed** | Includes local edge/TLS and launcher security contracts. |
| Razorpay payment-link/webhook flow | **7 passed** | Provider contract fixtures; not a live merchant transaction. |
| Sandbox refund flow | **3 passed** | Explicit sandbox behavior, not a real refund. |
| Distributed gateway HTTP integration | **1 passed** | Cross-service agent request flow. |
| Browser: Customer booking journey | **1 passed** | Real served page and API journey in Chromium. |
| Browser: Lara conversation | **1 passed** | Rendering and turn interaction. |
| Browser: Customer/Agency/Admin portals | **2 passed** | Portal functional checks. |
| Browser: Support | **1 passed** | Support browser flow. |
| Browser: Voice | **1 passed** | Voice UI browser flow. |
| Browser: voice turn controller | **7 passed** | Speech/microphone APIs are deterministic test shims; this is not a physical microphone/ElevenLabs quality test. The test fixture was corrected to initialize its shims after `page.set_content`. |
| Cross-module booking/QR/PAC integration | **8 passed** | Fresh disposable integration databases. |
| Fresh-stack gateway/Lara/review/distributed HTTP regression rerun | **34 passed** | Includes gateway booking-through-PMS, Lara context continuity, review/security checks and distributed gateway HTTP integration; 8 FastAPI lifecycle deprecation warnings. |
| Razorpay adapter + adaptive booking proposal rerun | **5 passed** | Provider refund-adapter contracts and adaptive proposal gateway tests; no live merchant transaction. |
| Additional gateway deployment/customer projection/facility directory batch | **7 passed** | Isolated local service stack. |
| Platform architecture/service identity | **6 passed** | Fresh local test services; includes identity boundaries. |
| Research HTTP smoke: `A_fixed`, scenario `S01`, one run with `stub` model | **100% scenario success** | Harness plumbing only; not publishable. |
| Research HTTP smoke: `C_adaptive`, scenario `S01`, one run with `stub` model | **100% scenario success** | Harness plumbing only; not publishable. |

The publication/governance file was verified in split runs: its first five tests passed in the initial batch and the remaining three tests passed in a separate batch; executing the whole file as one pytest process stalled during repeated local subprocess setup. The earlier V26 focused payment/refund group (including Razorpay adapter and sandbox/refund flow contracts) passed 10 tests; the combined request-scoped service identity/payment set passed 15 tests. The request-token replay/expiry/scope test file passed 5 tests. These overlap other focused groups and are listed as separate recorded runs, not additive totals.

## Build and static checks

- Python source compilation completed with `python -m compileall -q application modules research research_http scripts tests` after the final code changes.
- JavaScript syntax checks completed with `node --check` for every JavaScript file under `application/static`.
- Source-release ZIP builder uses an allowlist and excludes `.env`, runtime databases, logs, keys, private certificates, model weights, generated secrets and virtual environments.
- ZIP integrity and manifest hashes are checked during packaging.

## Known test limitations

- The full unfiltered root test suite timed out and was not reported as passing.
- The full multi-service root test batch exceeded the tool execution window; service-dependent suites were run in fresh isolated batches. The all-root suite is therefore not reported as one complete passing run.
- The combined browser command exceeded the execution window, but each browser suite passed individually.
- The entire dynamic-orchestration test file stalled when all subprocess tests ran in one pytest process; all six cases passed across smaller/individual invocations.
- No live Gemma inference, ElevenLabs account, Razorpay merchant transaction, physical gate, Docker production deployment, Windows execution or live Redis 7 test was possible in this runtime.
- Existing FastAPI `on_event` deprecation warnings remain. They are technical-debt warnings, not test failures.

## Reproduction commands

```powershell
# Five standalone module suites
python scripts/run_all_tests.py --modules-only

# Focused root suites
python -m pytest -q tests/test_distributed_agents.py
python -m pytest -q tests/test_shared_task_graph.py tests/test_supervisor_integration_hardening.py
python -m pytest -q tests/test_research_http_harness.py tests/test_research_metrics_v25.py tests/test_read_cache.py
python -m pytest -q tests/test_gateway_e2e.py tests/test_lara_context.py tests/test_review_fixes.py tests/test_distributed_gateway_integration.py

# Browser suites (install requirements-browser.txt and Chromium first)
$env:PARKFLOW_TEST_CHROMIUM = "<path-to-chromium>"
python -m pytest -q tests/test_browser_journey.py
python -m pytest -q tests/test_conversation_browser.py
python -m pytest -q tests/test_portal_browser.py
python -m pytest -q tests/test_support_browser.py
python -m pytest -q tests/test_voice_browser.py
python -m pytest -q tests/test_voice_turn_controller.py

# HTTP harness plumbing smoke tests; not publication results
python -m research_http.run --model stub --runs 1 --architectures A_fixed --scenarios S01 --output runtime_data/research_http_smoke
python -m research_http.run --model stub --runs 1 --architectures C_adaptive --scenarios S01 --output runtime_data/research_http_smoke
```
