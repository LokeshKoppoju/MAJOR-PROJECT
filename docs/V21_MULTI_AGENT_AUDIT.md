# ParkFlow V21 — conversation and execution correction

## Scope and baseline

The supplied V21 source was inspected and updated in place. The earlier V20 description in the brief was compared with the actual V21 implementation. Existing agency onboarding, PMS, Safety, signed approvals, payment and PAC code are retained.

| Path | Previous behavior | Updated behavior |
| --- | --- | --- |
| Greeting | Fixed social greeting, no inference | Short local greeting; no operational claim |
| List facilities | Iterated `PMS_ROUTES`, capped at 20, called each Network facility endpoint | Paginated active Network directory, validated read, optional independent search worker; cards show up to 20 |
| Show spaces at a named facility | Entered `selected_facility_question` and requested a booking interval and vehicle | Reads Network identity and PMS inventory, summarizes floors/zones, displays read-only spaces |
| Available now | Could enter booking clarification | Checks a one-minute PMS interval; asks for vehicle only if missing |
| Future search | Mixed fixed field parsing, mock Supervisor proposals, model fallback and worker execution | Live Lara interpretation, validated read constraints, distributed Supervisor/search/availability/recommendation when enabled; no live-mode mock proposal fallback |
| Model disconnected | Some paths silently used deterministic proposals or canned replies | Circuit breaker, bounded connect retry, authenticated completion monitoring and explicit degraded status; core reads and manual parking remain available |

## Execution boundaries

The Network directory is authoritative for active registration. The trusted local service registry remains a separate security boundary for PMS routing. Network records cannot supply arbitrary gateway URLs. The local launcher still provisions registered local facilities and reloads services when onboarding changes; this is a local deployment constraint. The 12 Hyderabad examples remain optional local seed data, and are not queried as the runtime directory.

The gateway owns tool binding and credentials. Worker tasks have SQL identities, parent/root relationships, leases, attempts and bounded tools. Redis accelerates delivery. The Supervisor delegates the search, availability and recommendation workflow. The gateway validates returned evidence and executes Safety-bound reads. Booking and payment are distinct preview tasks, with separate signed approvals. Directory and inventory reads may use a core-only path if inference has not been verified. These reads must not be counted as distributed execution.

```mermaid
flowchart TD
  U[Customer] --> L[Lara]
  L --> S[Supervisor worker]
  S --> D[Search worker]
  D --> N[Network]
  S --> A[Availability worker]
  A --> P[PMS via trusted gateway]
  S --> R[Recommendation worker]
  R --> S
  S --> L
  L --> C[Core directory when offline]
```

## Trace paths

- Greeting: social branch, no model call, worker, Network or PMS.
- Directory: Lara core read → Safety → Network directory. When the gateway has verified inference and workers are enabled, the search service worker authorizes the bound read through the Supervisor. Otherwise this is explicitly a core read.
- Named inventory: directory match → bound inventory read → Network facility and PMS slots. No arrival, duration or vehicle is required.
- Future availability: Lara structured interpretation → validated trip fields → Supervisor worker → search worker → availability worker → PMS checks → recommendation worker → evidence validation → Lara. The exact path depends on configured workers and the request. Read-only actions require no approval.
- Hold/payment/cancellation: bound specialist preview → Safety → signed receipt → explicit user approval → trusted executor/PMS. Payment has its own approval. A preview is not a commit.

## Model lifecycle

The gateway probes an authenticated completion every 30 seconds in live modes. It records only error categories and success age. A failed connection opens a bounded exponential circuit; later probes or requests can recover. Each worker has its own circuit. A reachable model list alone is not inference proof. The operator can request a fresh probe using POST /api/admin/model-probe with an authenticated operator session and CSRF token. No Kaggle restart is attempted. An expired Kaggle runtime must be restarted and its bridge configuration updated by the operator.

## Verification

Local HTTP Network/PMS/PAC/gateway stack: 38 targeted tests passed before the final current-availability addition. The latest dedicated architecture suite passed 7 tests. The distributed worker and gateway integration suites passed 12 tests using a **local HTTP model fixture** and independent worker processes. These tests establish transport and task execution, not Gemma quality or Kaggle latency. No live Kaggle credentials were available in this environment. Live inference, actual outage/recovery, ElevenLabs audio, Windows startup and physical hardware remain unverified.

## Research measurements

Worker events now include inference_ms on validated model decisions and elapsed_ms on TASK_EXECUTION_TIME. The admin distributed trace endpoint /api/admin/distributed-agents/{root} exposes the event journal. Customer progress /api/assistant/agent-progress/{conversation_id} returns the latest owned root and task states. Use scripts/evaluate_lara.py --email <customer-email> with a running installation to record actual turn latency, mode and response. The script prompts for the password. For a research run, record the corresponding root and export the operator trace, count unique task IDs and parent links, and report inference and workflow durations separately. Include failed attempts in failure rates. Do not count the local fixture as live inference.

## Remaining limits

Natural language field extraction still uses conservative server-side parsing alongside Gemma's typed turn classification. Unrecognized phrasing can require clarification. A city-only search uses the centroid of registered facilities in that city as an approximate search origin; distances are measured from that point. Other unresolved locations require the configured geocoder or coordinates. Live model outputs can be rejected by strict schemas. No automatic fallback model is installed. The local provisioning design is not a production service registry.

To summarize a recorded workflow, run `python -m scripts.measure_agent_trace --root <workflow-root> --email <operator-email>`. This reports the observed event span, task outcomes, retries, and measured inference and task times. Event span excludes time before the first journal event and after the last. Collect many runs before estimating success rates. Use `scripts/evaluate_lara.py` for read-only turn timing. To evaluate recovery, disconnect and restore your own Kaggle endpoint, record each mode and probe result, and verify that no pending write is committed automatically.
