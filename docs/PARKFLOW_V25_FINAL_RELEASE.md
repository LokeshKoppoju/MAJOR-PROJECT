> **Historical V25 snapshot.** V26 supersedes this guide. Use [V26 Final Consolidation](PARKFLOW_V26_FINAL_CONSOLIDATION.md), [V26 implementation status](IMPLEMENTATION_STATUS.md), [V26 tests](FINAL_TEST_REPORT.md) and [V26 limitations](KNOWN_LIMITATIONS.md) for the current release.

# ParkFlow V25 — Unified Final Consolidation Release

## Purpose

V25 consolidates the application code and research work delivered across the Claude Research Ready source and ChatGPT V24. The two uploaded ZIPs were not independent applications: V24 already included most of the Claude application modules, so the consolidation resolves overlapping contracts and extends the common source tree rather than copying entire directories over one another.

The research target remains **Safety-Constrained Adaptive Multi-Agent Orchestration for Intelligent Multi-Facility Smart Parking Management**.

## Unified orchestration responsibilities

- Lara extracts customer intent and carries structured preferences into the application orchestration context.
- The in-process application Supervisor selects authorised application tools and coordinates read/preview specialists.
- When the independent worker platform is enabled, the public `PARKFLOW_ORCHESTRATOR=adaptive` setting maps to its bounded dynamic task planner.
- Search, availability, recommendation, booking, payment, operations, support and monitoring retain bounded role/tool contracts.
- A worker or language model can propose work but cannot commit a booking, settle payment or open a gate. All writes remain behind the existing signed Safety receipt and trusted executor.
- `fixed` remains available as a controlled baseline. `adaptive` selects the adaptive path.

The in-process app Supervisor and distributed worker scheduler are now configured through one public orchestration flag, and the application tool roles are aligned with the worker goal registry. The task-graph worker architecture remains a distinct distributed execution layer; this does not claim that every task planner is a single process or a single model.

## Booking, payment and access lifecycle

### Booking

1. Customer request and preferences are validated.
2. Discovery and live PMS checks establish candidate facilities and slots.
3. The current PMS quote is obtained; a configured budget cap is enforced against it.
4. A signed approval receipt is presented to the customer.
5. The customer explicitly approves the operation.
6. The trusted executor revalidates the hold and applies transaction-safe PMS rules.
7. Payment is processed through the configured adapter.
8. Access credentials are available only after payment/booking preconditions have been verified.

Retries must reuse the same idempotent operation or reconcile its state. A browser redirect or an unverified webhook is not proof of payment.

### Payment modes

- `PAYMENT_MODE=mock`: local sandbox only. The UI identifies that no real funds move.
- `PAYMENT_MODE=razorpay`: Payment Links adapter. Set the required credentials on each PMS service process. The webhook is HMAC-verified and deduplicated. The PMS fetches the Payment Link state from Razorpay and checks the reference, exact amount and currency before confirming. A timeout during uncertain link creation is not blindly retried, to avoid duplicate collection.
- Real Razorpay checkout has **not** been exercised in this environment because no merchant credentials or externally reachable HTTPS callback/webhook were supplied.
- Sandbox refund recording is not a real refund. Post-settlement provider refund policy remains an operational/provider workflow and must be reconciled under the merchant's actual policy before launch.

### Exit charges

In Razorpay mode, an extra exit charge uses a durable Payment Link intent. The gate remains closed until the next scan reconciles provider truth and the exact amount. The same payment attempt is reused across uncertain retries. In mock mode the existing sandbox path remains explicitly simulated.

### QR and gates

- Credentials are reservation/facility bound, revocable and single-use for transitions.
- A confirmed booking can request a credential refresh if the initial response is lost, before entry.
- The local barrier adapter is simulated. Production PMS configuration refuses mock payment/dev auth/simulated barrier settings and requires a real authenticated barrier controller. Physical wiring and safety testing remain site-specific.

## Agents and their authority

| Specialist | Responsibility | Authority boundary |
|---|---|---|
| Search / Discovery | Directory search and candidate retrieval | Read-only |
| Availability | Check candidate availability for the requested interval | Read-only PMS evidence |
| Recommendation | Rank verified evidence using price, distance and declared preferences | Cannot modify source evidence or create bookings |
| Booking / Reservation | Prepare hold/cancellation preview and signed receipt | Cannot commit without customer approval/trusted executor |
| Payment | Review checkout terms and inspect customer-owned payment status | Cannot mark settlement, charge or issue QR directly |
| Operations | Read authoritative reservation, slot and interval state | Cannot authorize access or alter tenant data through a model proposal |
| Support | Read customer-scoped support aggregate | No cross-customer messages or unbounded ticket disclosure |
| Monitoring | Inspect worker liveness and sanitised platform readiness | Operator-only read access; no infrastructure mutation |
| Access / Session / Exit | Coordinate the corresponding service lifecycle | PMS/PAC and payment adapters remain authoritative |

The worker roles use bounded, versioned ServiceGoal/Envelope contracts. A tool must be registered and assigned to the responsible role. Failure paths are observable, and circuit breakers fail safely rather than retrying unsafe writes.

## Storage, cache and observability

- PMS state remains authoritative in the configured database.
- PostgreSQL is used by the optional distributed agent-platform profile; Redis is used for worker coordination and, optionally, the application public-directory cache.
- The public-directory cache is short-lived and best-effort. Cache failure bypasses to the source. Live availability, reservations, payments, QR credentials and secrets are not cached.
- Facility publication/configuration changes invalidate public-directory cache keys.
- Request IDs are accepted only when valid, otherwise generated. Trace context propagates across gateway/service HTTP calls where enabled.
- Optional OpenTelemetry traces and metrics are enabled by setting `OTEL_EXPORTER_OTLP_ENDPOINT` and installing `requirements-observability.txt`.
- Logs and telemetry must not contain credentials, payment secrets, QR tokens, or raw customer-authentication material.
- Circuit breakers are applied to upstream Network/PMS calls. Unsafe writes are not automatically retried.

## Frontend and Three.js

The customer, agency and admin applications retain separate role boundaries, CSRF-protected unsafe requests and secure-cookie behavior in strict web mode. Targeted loading skeletons, debounced search, request cancellation/stale-result protection and paginated tables are present in the affected views.

The parking scene derives bays, floor/zone labels, state, feature status and recorded agency-grid positions from facility/slot data. It adapts layout columns and camera fit to the loaded facility and supports pointer/keyboard selection. Its geometry is **schematic** unless surveyed geometry is supplied; it is not a physical digital twin.

Seeded demo facilities are now explicitly labelled in public discovery results. Do not use seeded records as claims of real businesses or measured occupancy.

## Local Windows setup

1. Extract the ZIP to a new folder. Keep the old installation and database as a backup; do not overwrite the V24 folder.
2. Start Docker Desktop if using the distributed agent profile.
3. Open PowerShell in `parkflow_smart_parking`.
4. Run:

```powershell
Set-ExecutionPolicy -Scope Process Bypass
```

5. In `.env`, retain the generated private secrets and local adapter settings. For the integrated adaptive application path set:

```env
PARKFLOW_ORCHESTRATOR=adaptive
```

6. Start all portals and the distributed worker stack:

```powershell
.\scripts\start.ps1 -Agents
```

Use `-NoPortals` only when you intentionally do not want the browser portals. Do not delete `runtime_data/agents.env`; it contains private local service credentials. Back it up securely.

If starting without distributed workers, use `.\scripts\start.ps1`; the in-process adaptive application Supervisor still works when `PARKFLOW_ORCHESTRATOR=adaptive`.

## Real Gemma setup

- Run a real local `llama.cpp` OpenAI-compatible server or a properly authenticated HTTPS model bridge.
- Set `GEMMA_MODE=local` (or a supported remote mode), `GEMMA_BASE_URL`, `GEMMA_API_KEY` where required, and `GEMMA_MODEL` matching the server alias.
- The model connection must pass the project's completion verification check. A configured URL alone is not evidence of live inference.
- Deterministic mode is useful for tests only. The UI and experiment exporter must distinguish it from live model inference.

No live Gemma inference or model-powered research experiment was run for this release because no verified endpoint/credentials were supplied.

## ElevenLabs voice setup

Set `LARA_LIVE_VOICE=true`, `ELEVENLABS_API_KEY`, and the configured `ELEVENLABS_SPEECH_ENGINE_ID` (Speech Engine ID). Live voice requires an authenticated customer session, signed provider-to-server handshake, matching configured customer HTTPS origin and a provider account configured for the application. Voice audio is routed to Lara; the provider does not replace ParkFlow's Supervisor or Gemma reasoning layer.

This integration was code-checked but not exercised against an actual ElevenLabs account in this environment.

## Razorpay setup

Set on the PMS process environment for every facility that uses the provider:

```env
PAYMENT_MODE=razorpay
RAZORPAY_KEY_ID=...
RAZORPAY_KEY_SECRET=...
RAZORPAY_WEBHOOK_SECRET=...
RAZORPAY_CALLBACK_URL=https://your-customer-origin/...
RAZORPAY_TIMEOUT_SECONDS=12
```

Configure the provider webhook to the PMS `/payments/razorpay/webhook` endpoint through a trusted HTTPS reverse proxy. Keep the PMS internal listener private; do not expose it directly. Use test credentials and verify create, return, webhook, server-side reconciliation, amount mismatch, duplicate webhook, timeout, failed payment, hold expiry and cancellation flows before switching to a live merchant account.

No payment provider credentials were included or used for a live transaction in this release.

## Production security profile

Do not deploy the local simulator configuration to production. The production configuration requires at minimum:

- `APP_ENV=production`, `ENABLE_DEV_AUTH=false`, strong independent secrets and authenticated service identities.
- `PAYMENT_MODE=razorpay` with real provider credentials and HTTPS callback/webhook.
- A real authenticated barrier controller (`BARRIER_CONTROLLER_URL` and strong `BARRIER_CONTROLLER_TOKEN`); the production PMS config rejects simulated barriers.
- `PARKFLOW_WEB_MODE=production`, three distinct HTTPS hostnames, trusted TLS termination, strong distinct edge and portal-bridge secrets, and a reverse proxy that strips generic forwarded headers and only injects the server-owned ParkFlow edge proof.
- Private PMS, Network, PAC, database and Redis listeners, managed backups, secret rotation, log retention, TLS, monitoring, firewall/IP controls and incident response.
- Independent penetration testing, provider webhook verification and physical gate safety certification before accepting public customers.

Read `docs/STAGING_WEB_SECURITY.md` and `docs/DEPLOYMENT_GUIDE.md` before building the external proxy/deployment environment. The bundled local launcher and reference staging edge are not production hosting by themselves.

## Research and experiments

Run a small simulation smoke test:

```powershell
python -m research.run --repeats 1 --scenarios S01 --out results/v25-smoke --seed 7
```

Run a genuine experimental plan only after verified live Gemma is configured:

```powershell
python -m research.run --repeats 30 --out results/v25-live --ablations --seed 7
```

Without a verified live model, the harness reports simulation mode, uses the rule planner for adaptive execution, and skips the single-agent LLM arm. Those numbers are implementation smoke checks, not paper results. Do not combine simulation rows with live-model rows.

The runner compares fixed, fixed-retry, single-agent and adaptive architectures, and includes ablations. The scenario set in the checked-in source is 16 scenarios (15 original plus one evidence-corruption scenario); the uploaded Claude status text described 17, but that seventeenth scenario and the separate HTTP experiment harness were not present in the delivered ZIP, so they are not claimed as merged in this release. The runner's world uses isolated PMS service logic and a synthetic directory; it is not a disposable HTTP copy of the full multi-service gateway. For a publication-grade evaluation, keep baseline safety/tools/data budgets equivalent, run repeat trials, report confidence intervals and evaluate on a controlled real application stack as a complementary experiment.

## Tests and verification

Install test/browser and observability packages separately when required:

```powershell
python -m pip install -r requirements-test.txt
python -m pip install -r requirements-browser.txt
python -m pip install -r requirements-observability.txt
```

Run application tests:

```powershell
python -m pytest -q tests
```

Run PMS integration tests from its module directory using `PYTHONPATH=.` (see the per-module `tests` directories). The implementation report shipped beside this release records exact suites executed in the build environment.

Browser tests require Playwright and installed browser binaries; an app compiling or JavaScript passing syntax checks does not count as browser verification.

## Release boundary

This is the final consolidated source release, not a claim that external credentials, production hosting, surveyed geometry, real hardware, real provider settlement, real voice or live-model experiments have been proven in this environment. These integrations are adapter/configuration-ready with explicit safety checks, but they still require the operator's accounts, endpoint/network setup and site hardware. Never represent absent integrations as successful operations.
