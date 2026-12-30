# ParkFlow V26 — verified boundaries and remaining release gates

This document supersedes the 19 December 2026 limitation snapshot. “Implemented” means source code exists and targeted tests exercise the contract; it does not mean an external provider, model, physical device or production host was available.

| Area | Current code state | Still required before production/research claims |
|---|---|---|
| Gemma | Local/Kaggle-compatible OpenAI endpoint adapters, structured task planning, strict output validation and connection verification path | Configure an actual authenticated endpoint, perform real completions, measure failures/latency/token usage, run repeat trials. Deterministic test mode is not AI inference. |
| Lara voice | Browser voice-turn controller and optional ElevenLabs integration/handshake configuration | Real account credentials, HTTPS origin, live audio tests on target devices, streaming/interruption/turn-taking/latency and supported-language tests. |
| Razorpay payments | Payment Links creation/fetch, provider callback/webhook signature checks, event-ID deduplication, full amount/reference/currency reconciliation, durable idempotent provider refunds and staff reconciliation endpoint | Merchant test credentials, public HTTPS webhook/callback routing, live/test-account end-to-end verification, settlement/refund policy review, incident/reconciliation drill. No live funds were moved here. |
| Payment sandbox | Mock provider and explicit sandbox state/results | Never present mock success as real payment. No payment provider secrets are included in the source release. |
| Physical access | PAC credential/session validation, simulator and authenticated HTTP controller adapter | Real controller bridge, durable command-ID deduplication, site wiring/relay commissioning, emergency stop/interlock checks and safety certification. No physical barrier was connected. |
| Agents | Nine bounded roles, typed registry/goals, independent worker processes, durable task store, role-bound tools, lease/retry/error handling, heartbeat/task monitoring | Production OS/container isolation, per-service/role identities and database/stream ACLs, worker restart/load drills and operator alert routing. Agents do not receive unrestricted transaction-write privileges. |
| Supervisor | Lara/application task graph plus the bounded distributed worker planner; shared validator and canonical `PARKFLOW_ORCHESTRATOR` mode | Compare live model planning quality across full journeys; validate all intents, preference updates, uncertainty and failures with live Gemma. The model never commits writes. |
| Redis | Optional public-directory cache with expiry, invalidation, reconnect cooldown and fail-open. Redis Streams/PostgreSQL profile for worker coordination. | Actual Redis 7/PostgreSQL deployment and outage/restart/load tests on the target host. This build environment lacked the Redis Python client and Docker-backed production stack, so no live Redis claim is made. |
| Pagination/search | Bounded page/size contracts on selected APIs and UI pagination; debounced customer discovery with stale-response protection | Review each large endpoint for pagination needs, query plans/indexes and high-volume behaviour; not every endpoint should be paginated. |
| Tracing/resilience | Request correlation, propagation, circuit-breaker helpers, optional OpenTelemetry traces/metrics | Install observability extras, configure and validate an OTLP collector; tune alert thresholds and verify end-to-end trace completeness and failure injection. |
| Security | Authentication/CSRF/tenant/receipt/QR checks, request-scoped one-use service tokens, Argon2id migration and security test coverage | Separate production service identities, managed secret rotation, HTTPS private transport, strict reverse proxy, MFA, external append-only audit, backup protection, independent penetration/abuse testing and production cookie/origin review. |
| UI/browser | Responsive portal flows, selected skeleton/empty/error states, accessible controls and automated Chromium tests | Cross-browser/mobile/device testing, visual/accessibility audit, real microphone and user acceptance tests. Browser tests in this build were run per suite, not as one monolithic command. |
| Three.js | Facility/slot-derived schematic layout, state display, selection and camera/grid adaptation | Surveyed dimension/geometry/coordinate data, site validation and performance test for large layouts. Current schematic must not be represented as a physical digital twin. |
| ML/queueing | Existing model training/evaluation/forecast APIs and queue calculations remain in the project | Representative, authorised local arrival/occupancy/entry-exit/queue labels, independent temporal holdout, drift monitoring and measured wait-time validation before local predictive claims. |
| Hosting/scale | Windows/Linux launch scripts, Compose profiles, health checks and source-only release builder | Windows execution, Docker deployment, managed database migration, backup/restore, high availability, sustained concurrency, disaster recovery and production network hardening. |
| Research results | HTTP harness (17 scenarios, matched fixed verification control, single-agent, adaptive and ablations), isolated PMS runner, result merger and research metrics | Live Gemma repetitions, baseline parity/fairness, pre-registered hypotheses, confidence intervals and independent replication. V26 smoke tests are not publishable results. |

## Safe local defaults

- `GEMMA_MODE=deterministic_test` (no live model call).
- `PAYMENT_MODE=mock` (no real money).
- PAC simulator (no physical barrier).
- `AGENT_PLATFORM_ENABLED=false` unless the operator enables the Docker agent profile.
- Local web mode; development authentication only for local development.

Never expose internal PMS, Network, PAC, PostgreSQL or Redis ports publicly. Do not commit `.env`, `runtime_data`, private keys or provider secrets.
