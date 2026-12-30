# Phase 2: platform architecture (and the earlier test failures)

## Changes

* **Vehicles belong to the account** (`application/vehicles.py`). Vehicles that
  were stored in PARK-001 are imported with the same IDs on the owner's first use.
  A facility receives a copy only when the vehicle books there.
* **No overlapping bookings across facilities.** The gateway takes an atomic claim
  on (plate, interval) before a PMS hold. Whether a claim still blocks is decided
  by the live PMS reservation. Earlier bookings are claimed on first use.
* **Service identity.** The gateway signs 60-second tokens with a key derived per
  facility; each PMS holds only its own key. `/dev/token` is used only when no
  `PARKFLOW_SERVICE_SECRET` is set in a development environment.
* **No platform restart** when a facility is added. The launcher starts the new
  PMS, registers it, restarts only the gate controller and publishes the routes.

## Earlier 12 test failures

Fixed product bugs: times ("around 6 PM") read as places; "near my office"
stored as a place name; a selected facility being forgotten after showing its
spaces; "list the parking slots available" asking for a time.

Updated outdated tests: the safety tool list, a sign-in label, the V21 removal of
the live-mode mock fallback, the attendant-only gate screen, V21 showing spaces
when a facility is named, and two tests that depended on shared or wrong state.
The suite runner's time limit went from 180 to 300 seconds.

## Test results (Linux, deterministic test model)

PMS 57, Network 75, Safety 98, Supervisor 69, Physical access 43, root and
browser 251: **593 passed, 0 failed, 2 skipped**.

With `scripts.start_services`: a booking made by the old code still blocked the
same time elsewhere after upgrading; a new facility was usable in 5.2 s with no
failed health samples; no development tokens were requested.

## Upgrade notes

* Back up `runtime_data` first. Agency-created facilities become private drafts
  (see PHASE1_GOVERNANCE.md).
* PARK-001 must be running the first time each existing user opens their vehicles.
* A plate can now be registered to only one account across the platform.
* Stop all old processes before starting: the PMS and gateway changed together.

## Remaining limits

* Service identity is a shared secret. Off one machine it needs TLS, routes are
  still restricted to loopback, and `deployment/` (staging) was not updated or tested.
  This is not yet a production deployment.
* A token could be replayed within its 60-second life.
* Gates are unavailable for a few seconds while the gate controller restarts.
* If a facility is unreachable during the first booking after upgrade, older
  bookings there are not seen until a later attempt.
* Vehicle claims live in the gateway's SQLite database: run one gateway database.

## Not started

Phase 3 (dynamic Supervisor), Phase 4 (live Gemma and voice), Phase 5, Phase 6.
Not verified: Windows, live Gemma, ElevenLabs, real Redis or PostgreSQL.
