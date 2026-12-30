# ParkFlow V26 — Final Consolidated Engineering Release

**Release date:** 29 December 2026  
**Research direction:** Safety-Constrained Adaptive Multi-Agent Orchestration for Intelligent Multi-Facility Smart Parking Management.

V26 consolidates the Claude Research Ready branch and ChatGPT V24 application branch. V24 is the integrated application base; Claude's HTTP experiment harness, task-graph contracts, additional baselines and ablation framework are merged alongside it. Overlapping modules were reconciled rather than copied wholesale.

This is a consolidated **source release for local development and controlled evaluation**. It is not a production certification and it does not claim that external accounts, a real Gemma endpoint, a merchant account, ElevenLabs or physical gates were available during this build.

## 1. Unified architecture

```mermaid
flowchart TD
  C[Customer / Agency / Admin UI] --> G[Authenticated ParkFlow Gateway]
  G --> L[Lara conversation + structured preferences]
  L --> S[Application Supervisor]
  S --> TG[Shared validated task-graph contract]
  TG --> D[Network Directory]
  TG --> P[PMS authoritative reads]
  TG --> A[Specialist workers]
  A --> E[Evidence validation + bounded recovery]
  E --> Q[Recommendation / booking proposal]
  Q --> U[Customer approval]
  U --> T[Safety receipt + Trusted Executor]
  T --> PMS[PMS transactional write]
  PMS --> PAY[Payment provider reconciliation]
  PMS --> QR[Reservation-bound QR / PAC]
```

- `PARKFLOW_ORCHESTRATOR=fixed|adaptive` is the canonical public mode. The legacy `AGENT_ORCHESTRATION=fixed|dynamic` remains a compatibility alias.
- Lara passes structured intent and preferences into the application Supervisor. The same task-graph validator is used by the application planner and the merged HTTP research harness.
- When the independent worker platform is enabled, the gateway maps `adaptive` to the bounded distributed Supervisor planner. The distributed workers run with role-specific contracts and are not given unrestricted database or transaction credentials.
- The in-process application planner, distributed worker task scheduler and research runner remain separate execution runtimes, but share the task-graph validation contract, registered tool boundaries and business invariants. This is an integrated design, not a claim that there is one OS process or one model call for every path.

## 2. Booking lifecycle and safety boundary

1. Lara parses destination, interval, vehicle, budget, required features and preferences into structured context. Corrections in later turns update the relevant fields rather than discarding the rest of the trip.
2. The Supervisor selects the permitted discovery/availability/recommendation/verification/booking-preview tasks.
3. Network discovery returns candidate facilities; the PMS remains authoritative for slot state and price.
4. Before preparing a hold, ParkFlow obtains a current PMS slot/quote and enforces the customer's maximum budget against that quote.
5. The server prepares a signed, expiring preview/receipt. The model and worker can propose or review; they cannot commit.
6. The authenticated customer explicitly approves. The Trusted Executor validates identity, receipt, operation, expiry, replay and PMS preconditions.
7. A five-minute hold is created with transactional overlap/concurrency safeguards.
8. Payment proceeds through the configured mock or provider adapter. A redirect, chat response or unverified webhook does not establish payment success.
9. For Razorpay, the server fetches Payment Link state and checks provider reference, full paid amount and INR currency before confirming the booking.
10. QR credentials are released only after the required confirmation conditions; credentials are reservation/facility bound, revocable and validated for single-use entry and matching exit transitions.

Cancellation and paid refunds use a durable provider refund intent. Razorpay refunds reuse the same operation key for uncertain outcomes and remain pending until provider reconciliation; staff-only reconciliation is available. Unpaid temporary holds do not enter the refund path. Sandbox refund outcomes are explicitly simulated.

## 3. Specialist-agent responsibilities

| Role | Responsibility | Permission boundary |
|---|---|---|
| Supervisor | Task planning, bounded delegation, validation, re-plan/recovery | Chooses only validated tasks; no direct business writes |
| Search | Directory and configured facility lookup | Read-only |
| Availability | Candidate interval/slot verification | Read-only PMS evidence |
| Recommendation | Rank verified candidates using customer constraints | Cannot modify source evidence or reserve |
| Booking | Inspect and prepare hold/cancellation review | Signed preview only; customer approval + Trusted Executor required |
| Payment | Review checkout and inspect customer-owned payment status | Cannot charge, settle or issue QR directly |
| Operations | Inspect reservation, slot and interval state | Read-only; no access-authorisation or tenant-crossing write |
| Support | Return customer-scoped support aggregates | No unbounded ticket disclosure or cross-customer reads |
| Monitoring | Inspect worker liveness, failed tasks and sanitised platform readiness | Operator-only read-only diagnostics |
| Physical Access | Validate credential/session transitions and issue controller command | PMS/PAC authority; controller adapter and idempotent command boundary |

All worker inputs and outputs are validated against role contracts. A role cannot claim an action outside its registry. A worker's missing optional `handoff` action is not silently added to its permitted action set.

## 4. Payment, refunds and physical access integrations

### Razorpay

`PAYMENT_MODE=razorpay` selects the Payment Links adapter in each PMS process. Configuration is per facility/PMS process:

```env
PAYMENT_MODE=razorpay
RAZORPAY_KEY_ID=...
RAZORPAY_KEY_SECRET=...
RAZORPAY_WEBHOOK_SECRET=...
RAZORPAY_CALLBACK_URL=https://your-customer-origin/payments/return
RAZORPAY_TIMEOUT_SECONDS=12
```

The adapter supports Payment Link creation/fetch, HMAC webhook signature verification, provider event-ID deduplication, and idempotent provider refund calls/fetch. The webhook is an authenticated event notification; ParkFlow still fetches provider state before changing a booking to paid. The callback/redirect is not the payment authority.

**Not verified here:** no merchant credentials, public callback/webhook endpoint or live payment were supplied. Run the provider test-account checklist in `docs/KNOWN_LIMITATIONS.md` before enabling it for real users. Razorpay's current documentation specifies the Payment Links API, server-side signature verification and webhook event de-duplication: [Payment Links API](https://razorpay.com/docs/api/payments/payment-links), [Payment Link callback verification](https://razorpay.com/docs/payments/payment-links/apis), [Webhook handling](https://razorpay.com/docs/webhooks).

### Physical barrier

The local launcher selects the explicitly simulated barrier adapter. Production PMS configuration requires the trusted `HTTPBarrierController` adapter, configured with `BARRIER_CONTROLLER_URL` and `BARRIER_CONTROLLER_TOKEN`. The bridge must durably deduplicate `command_id` and control the real relay/PLC under its own safety interlocks. No GPIO or PLC hardware is driven by this project. No physical controller was available for verification.

## 5. Storage, caching and reliability

- PMS transactional databases are authoritative for bookings, payment state and sessions.
- The distributed agent profile uses PostgreSQL for durable worker state and Redis Streams for coordination when configured via `AGENT_DATABASE_URL` and `AGENT_REDIS_URL`.
- Optional `PARKFLOW_CACHE_REDIS_URL` (or the configured agent Redis URL fallback) caches only non-sensitive public directory results. Cache keys are namespaced and expiring; publication/configuration changes invalidate relevant keys. On Redis outage, the application fails open to the source directory and uses a reconnect cooldown. Live availability, reservation state, payments, QR secrets and customer-private data are never served from this cache.
- Selected API collections support bounded pagination and stable sorting. Search input uses debounce and stale-request protection in the relevant UI flows.
- Upstream read calls use circuit breakers. Mutating calls are not automatically retried; uncertain payments/refunds are reconciled using persisted operation identities.
- Request IDs are validated or generated at the gateway and propagated through service requests. Optional OpenTelemetry traces/metrics require `requirements-observability.txt` and a configured OTLP collector.

## 6. Customer, Agency, Admin and 3D experience

The three portals include role-aware workflows, explicit loading/error/empty states in the updated views, debounced customer discovery, selected paginated lists, and customer-safe rendering. Agency facility edits feed the directory after governance approval. Demo/seed facilities are labelled as demonstrations.

The Three.js scene derives slot state and layout positions/zone metadata from facility configuration, adapts its grid/camera to the loaded facility and supports selection. Where surveyed geometry is absent, the display remains a labelled schematic; it is not a physically accurate digital twin.

## 7. Windows local startup

Extract the source ZIP into a **new folder**. Keep the previous project and its database as a backup. In PowerShell from the `parkflow_smart_parking` root:

```powershell
Set-ExecutionPolicy -Scope Process Bypass
.\scripts\start.ps1
```

For the independent worker platform, install/run Docker Desktop and use:

```powershell
.\scripts\start.ps1 -Agents
```

The agent profile installs `deployment/requirements-agents.txt`, starts local PostgreSQL/Redis, and launches workers. Keep `runtime_data/agents.env` private and do not delete it while the local data volume is in use. To enable the integrated adaptive path, set the following in the private `.env` before startup:

```env
PARKFLOW_ORCHESTRATOR=adaptive
```

For agent-backed dynamic planning also ensure `AGENT_PLATFORM_ENABLED=true` (the `-Agents` startup profile sets up the services; inspect the generated private config and startup output). Deterministic mode is explicitly a test/simulation mode and does not call Gemma. The model URL must pass a real completion check before any result is described as live inference.

Portal URLs in the local configuration:
- Customer: `http://127.0.0.1:8000`
- Agency: `http://127.0.0.1:3001`
- Administrator: `http://127.0.0.1:3002`

Use the root launcher. Do not expose the internal PMS, Network, PAC, PostgreSQL or Redis ports publicly.

## 8. Gemma and voice setup

For local Gemma, start a compatible llama.cpp OpenAI-compatible server and configure `GEMMA_MODE=local`, `GEMMA_BASE_URL`, `GEMMA_API_KEY` (where required), and `GEMMA_MODEL` to exactly match its model alias. For a remote bridge, use an authenticated HTTPS endpoint. After changing mode, call the model-connection verification endpoint/script and perform an actual completion. A configured endpoint URL is not proof of inference.

Lara's ElevenLabs code path requires `LARA_LIVE_VOICE=true`, an account API key, the configured speech engine/voice identifier, authenticated user session and matching HTTPS origin/handshake settings. The browser voice event controller has automated tests, but live streaming quality, interruption, device microphone permissions, Telugu recognition and provider turn-taking were not verified against a real ElevenLabs account.

## 9. Research experiment commands

The merged HTTP harness starts a disposable copy of the actual gateway/PMS stack and uses a synthetic experiment directory. It does not touch normal user/demo databases. A harness smoke run (not publishable research) is:

```powershell
python -m research_http.run --model stub --runs 1 --architectures A_fixed --scenarios S01 --output runtime_data/research_http_smoke
python -m research_http.run --model stub --runs 1 --architectures C_adaptive --scenarios S01 --output runtime_data/research_http_smoke
```

A live Gemma test requires a verified endpoint:

```powershell
$env:GEMMA_API_KEY = "<private-token>"
python -m research_http.run --model gemma --url https://<authenticated-model-bridge>/v1 --model-id <model-alias> --runs 30 --seed 2026 --architectures A_fixed A_fixed_verified B_single_agent C_adaptive C_no_replanning C_no_validation C_no_recovery C_sequential --output runtime_data/research_http_live
```

The HTTP harness includes 17 scenarios, a fixed baseline, a fixed-with-verification control, a single-agent baseline, adaptive multi-agent execution and ablations. CSV rows, JSONL traces, manifest, code hash and summary are emitted per run. Merge only experiment folders with the same model, code hash and seed:

```powershell
python -m research_http.report runtime_data/research_http_live/<run-folder-1> runtime_data/research_http_live/<run-folder-2>
```

The original isolated `research` runner remains available and provides independent PMS-world measurements. Its scenario set and metrics are not automatically interchangeable with the HTTP harness. Compare the baselines with equivalent data, safety, retries and model budgets. Smoke results using `stub` or `deterministic_test` are engineering checks only—not paper findings. No live Gemma experiments were run for V26.

## 10. Verification summary and release boundary

The current build was tested with the module suites, focused gateway/agent/research/security/payment suites and browser suites. See `docs/FINAL_TEST_REPORT.md` for exact groups and limitations. A full root test run was not completed in a single invocation because multi-process test fixtures exceeded the execution window; this is explicitly not described as “all tests passed.”

Production deployment still requires: live Gemma validation; live ElevenLabs validation if voice is enabled; Razorpay merchant test/live account verification; external HTTPS reverse proxy and managed secrets; real barrier-controller commissioning and site safety checks; production database migration/backup/restore drills; security penetration and load testing; representative local data before claiming predictive ML accuracy; and surveyed geometry before claiming a physical twin.
