# Phase 1: governance and data correctness

Scope: facility publication, suspension, truthful capabilities and directory sync.
Phase 2 and later are not started.

## Behaviour

| State | In the directory | New holds, payment, extension |
|---|---|---|
| Draft (new agency facility) | No | No |
| Pending review | No | No |
| Approved | Yes | Yes |
| Rejected | No | No |
| Facility or agency suspended | No | No |

Existing bookings can still be viewed, cancelled, entered and exited.

* Agencies create and configure facilities, then submit them. A submission needs
  an active bay and operating hours. Administrators approve, reject, suspend and
  reinstate; they create nothing for the agency.
* The gateway enforces these rules itself (`application/publication.py`), so a
  stale or unreachable Network cannot make a blocked facility bookable.
* Vehicle types, features and hours come from the PMS. Name, address and
  location come from the PMS for agency-created facilities, and for other
  facilities only for fields an agency has edited.
* The Network is updated through `PUT /api/v1/admin/facilities/{id}/projection`
  (admin token) after each change and every 30 seconds
  (`PARKFLOW_DIRECTORY_SYNC_SECONDS`; `PARKFLOW_DIRECTORY_SYNC=false` disables it).

## Upgrading an existing installation

* Agency-created facilities become **private drafts**, even if they were public.
  The agency submits each one and an administrator approves it.
* Seeded facilities, and applications an administrator already approved, stay public.
* One new gateway table, `facility_publications`, is created automatically.
* A name or address edited on a seeded facility before the upgrade reaches the
  directory only after the agency saves it again.

## Modified files

| File | Change |
|---|---|
| application/publication.py | New: governance, capability derivation, sync, review API |
| application/main.py | Enforcement on customer tools and endpoints; sync lifecycle; booking names from the PMS |
| application/facility_directory.py, analytics_api.py | Publication filter |
| application/portals_api.py | Sync after agency changes and agency status changes |
| application/static/agency.html, admin.html | Submit and status; publication review tab |
| Network app/main.py, schemas.py | Projection endpoint |
| scripts/seed_network.py | Agency facilities start PENDING and claim nothing |
| tests/test_publication_governance.py, Network tests/test_projection.py | New: 9 tests |
| tests/test_master_workflows.py | Asserts a rename reaches the directory, then restores the shared name |

## Test results (Linux, deterministic test model)

| Suite | Before | After |
|---|---|---|
| PMS | 57 / 0 | 57 / 0 |
| Network | 73 / 0 | 75 / 0 |
| Safety | 97 / 1 | 97 / 1 |
| Supervisor | 69 / 0 | 69 / 0 |
| Physical access | 43 / 0 | 43 / 0 |
| Root and browser (2 skipped) | 220 / 11 | 227 / 11 |
| Total passed / failed | 559 / 12 | 568 / 12 |

The 12 failures are the same tests with the same first error as before the change.
They are not fixed here.

Also checked with `scripts.start_services`: upgrading data created by the old
code, and submit, approve and suspend through both portals in headless Chromium.

Not verified: Windows, live Gemma, real Redis or PostgreSQL, staging deployment.

## Remaining issues and limits

* Editing the name or address of an approved facility does not require re-review.
* An EV bay with no charger record is advertised with status UNKNOWN, matching
  what the PMS will book.
* A suspension that lands between the gateway check and the PMS write of a hold
  can let that one hold through.
* Directory sync runs inside the request that made the change. An agency with many
  facilities and an unreachable PMS could make a status change slow.
* The basic (non-Hyderabad) setup stores placeholder identity values in its PMS
  records, unlike its Network records.
* Adding a facility still restarts the platform, vehicles still live in PARK-001,
  and PMS identity still uses `/dev/token` (all Phase 2).

## Status

Completed: the four Phase 1 items and their regression tests.
Pending: Phases 2 to 6, and the 12 earlier test failures.
