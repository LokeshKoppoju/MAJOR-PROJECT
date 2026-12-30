# Status against the research brief

## Audit findings

| Finding | Status | Where | Regression test |
|---|---|---|---|
| Suspension not enforced | Fixed | publication.py | test_publication_governance |
| No publication review | Fixed | publication.py, portals | same |
| Invented facility features | Fixed | publication.py, seed_network.py | same |
| Full restart on onboarding | Fixed | start_services.py, route_registry.py | test_platform_architecture; live run |
| Gateway depends on /dev/token | Fixed for local use | service_identity.py, PMS security.py | same |
| Vehicles depend on PARK-001 | Fixed | vehicles.py | same |
| Cross-facility overlap | Fixed | vehicles.py | same |
| Time phrases read as places, facility forgotten | Fixed | conversation_manager.py | test_conversation_memory |
| Fixed Supervisor workflow | Addressed, with limits below | orchestration/, agent_platform/planning.py | test_adaptive_*, test_dynamic_* |
| scrypt instead of Argon2id | Fixed | main.py | test_password_upgrade |

## Requirements

| Area | State |
|---|---|
| Governance, multi-facility identity | Done |
| Adaptive Supervisor | Done for discovery and experiments; not the production booking path |
| Payment, Operations, Support, Monitoring agents | Not upgraded |
| Three architectures, 15 scenarios, metrics, export, ablations | Built; only simulated runs performed |
| Real experimental results | **None. Needs a live model** |
| Lara with live Gemma, voice streaming and interruption | **Not verified or changed** |
| Applications and 3D view | Publication screens and business profile only |
| Removing the legacy facility-application path | Not done |
| Redis caching, debounce, pagination, Brotli, skeletons, OpenTelemetry | Not done |
| ML validation for Hyderabad | Not done; existing forecasts are not locally validated |
| Production deployment, staging scripts, real payments, physical gates | Not done |
| Windows | Not tested |

## Tests

Linux, deterministic and fixture models: PMS 57, Network 75, Safety 98,
Supervisor 69, Physical access 43, root and browser 267:
**609 passed, 0 failed, 2 skipped.**

## Security notes

Argon2id (19 MiB, 2 passes); older hashes upgrade at login, so rolling back to an
older release would lock out upgraded users. Service identity is a shared secret:
TLS is required off one machine, and a token can be replayed for 60 seconds. No
penetration or load testing was done.

## Deploying on one machine

1. Stop every old ParkFlow process. Back up `runtime_data` and `.env`.
2. Unzip to a new folder; copy `.env` and `runtime_data` into it.
3. In a virtual environment: `pip install -r requirements.txt` (new: argon2-cffi).
4. Start it the way you did before (`scripts/start_services.py` or `start.ps1`).
5. PARK-001 must be up the first time each existing user opens their vehicles.
6. Submit and approve your agency-created facilities.

## Needed from outside

A Gemma endpoint, ElevenLabs credentials for provider voice, a payment provider,
gate hardware, TLS and hosting for anything beyond one machine, and local parking
data for any Hyderabad forecasting claim.
