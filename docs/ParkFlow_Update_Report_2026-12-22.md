# ParkFlow update report — 22 December 2026

## Delivery status

This is a tested, consolidated improvement to the supplied `parkflow_smart_parking(1).zip`, not a claim that every item in the wider product brief is finished. It addresses the repeated selection prompts, browser voice feedback loop, button-only approval flow, customer JSON presentation and several facility-management gaps. The existing Supervisor → Safety → trusted Executor → Network/PMS/PAC boundaries remain in place.

The original configuration and runtime data are excluded from the download. The installer preserves the existing model endpoint, model ID, secrets, databases and reservations. The user's configured 26B Gemma deployment is not replaced by a different model. No real payment or physical gate was exercised.

## What caused the reported experience

- Facility/slot selection relied too heavily on literal identifiers and expected fields; speech transcripts such as “eevee zero one” were not consistently resolved against offered results.
- The pending-action path instructed users to use a button even when they explicitly approved the current action in speech or text.
- Recognition callbacks could survive playback or a stopped recognition session. The screenshots are consistent with the assistant hearing its own output; real microphone confirmation remains necessary.
- A configured/reachable model endpoint is not proof of a successful completion. Prior live contract checks do not establish that later individual turns succeed.
- Several customer pages rendered internal response objects rather than user-oriented summaries. Browser speech synthesis also has its own voice quality and latency limits, independently of Gemma's parameter count.

## Implemented changes

| Area | Result |
|---|---|
| Spoken selection | Normalized facility names, bounded aliases/phonetic slot variants, offered-option selection and single-compatible-slot preparation; unclear selections still ask rather than inventing a slot. |
| Conversation | Facility listing and follow-up handling improved; state and selected values retained through the existing conversation manager. Missing details still require clarification. |
| Hold and payment | Explicit voice/text approvals resolve only the current pending signed receipt. Hold success prepares the separate sandbox payment review; payment requires its own approval. Expired or missing receipts are not bypassed. |
| Voice lifecycle | Recognition epoch invalidation, stale callback suppression, duplicate prevention, recent microphone activity gate, playback pause/cooldown, mute/end controls and explicit interruption. |
| Spoken responses | Sentence-sized browser synthesis, decimal-price preservation and clearer pronunciation of slot identifiers. No new external speech service is required. |
| Customer UI | Light responsive interface, voice state controls, readable booking/status cards, QR enlargement/download, account/support improvements, user-scoped local default vehicle and destination search. |
| Privacy of customer views | Booking projection excludes internal ledger fields; normal booking, entry/exit and profile rendering avoids raw JSON. Administrative diagnostics remain separate. |
| Locations | Search registered facilities without external service. Optional explicit-button geocoding/reverse lookup with provider configuration, cache and shared rate limit. |
| 3D slots | Locally bundled Three.js, actual PMS slots, interactive selection and floor/zone filters, independent charger marker, WebGL fallback. No CDN needed. |
| Slot suitability | Operator-recorded physical dimensions and allowed vehicle envelopes; compatibility checks apply at availability and hold creation. Unknown legacy data is left unknown. |
| EV infrastructure | Charger connector, power, price and status recorded independently of parking occupancy; configured offline/in-use chargers fail the EV-available filter. Legacy EV labels remain visibly unverified. |
| Facility structure | Editable floor/zone labels and optional elevation metadata; deleting populated structure is refused. Existing slot assignments remain authoritative. |
| Agency permissions | Space specifications, charger status and structure changes require the existing authorized manager/staff path. Tenant and PMS role validation remain active. |

## Validation

| Check | Observed result | Scope |
|---|---|---|
| Application `pytest tests -q` | **197 passed, 1 skipped**, 2 dependency warnings | Includes API/security/conversation regression checks and browser customer/agency/admin journeys. |
| PMS `pytest tests -q` | **57 passed**, 2 dependency warnings | Includes new dimensions, charger compatibility/status, booking protection and structure tests. |
| Supervisor module tests | Passed, exit code 0 | Existing structured proposal and validation tests. |
| Installer | Checked separately during packaging | Clean baseline application, repeat-run idempotence, modified-source refusal and preservation of configuration/runtime sentinels. |
| 3D visual check | Canvas rendered with software WebGL | Synthetic facility fixture; not a survey or real facility image. |

The skipped application test requires an isolated PostgreSQL/Redis configuration (`PF_ISOLATED_POSTGRES`). This release does not claim a fresh production database/broker deployment test. Browser tests use an HTTP transport bridge to the actual local services and preserve cookies, CSRF and CSP; they do not merely mock booking responses. Speech API events and microphone activity are simulated in automated tests. These tests cannot establish hardware noise rejection or accent recognition quality.

The test environment emitted pytest plugin and Starlette/httpx deprecation warnings. User dependency pins were preserved. Existing supplied documentation may contain older test counts; this report describes this update only.

## Data and API changes

PMS startup creates two additive tables using the existing initialization path:

- `parking_slot_specifications`: dimensions, vehicle envelopes and charger metadata linked to a slot.
- `facility_structure`: stable floor/zone codes, labels and optional elevation.

The optional geocoding component creates its own cache/rate tables in the application database. No existing bookings or slots are deleted. Back up databases before first restart; source rollback alone does not roll back database content. The old application can ignore these additive tables.

New protected PMS endpoints include slot specification updates, charger-status updates and facility-structure maintenance. Gateway agency routes retain tenant authorization and forward validated requests to PMS. The customer location/bookings projections require the signed-in customer session.

No data is fabricated to fill missing measurements. Configured fit checks use operator-supplied category envelopes, not measurements of a user's individual vehicle. Floor layouts are schematic; they are not an as-built 3D model.

## Voice and authorization behavior

A spoken final transcript follows the same input handler as typed text. The current action and unexpired receipt determine what “confirm” means. Supported explicit forms include “confirm hold,” “confirm payment” and “confirm cancellation.” Negated/composite phrases are not accepted as blanket consent. The exact current action is reviewed before it can execute, and the backend remains responsible for ownership, receipt validation, idempotency and state checks.

During speech playback recognition is detached and paused. A short cooldown reduces self-listening on resume. The microphone activity gate rejects unsupported silence/noise events, but does not replace a speech recognizer or acoustic echo canceller. Interruption uses the visible Interrupt reply control. Voice mode stops media resources when ended or when the page becomes hidden.

## Remaining gaps and practical limits

- **Not Gemini Live/Siri parity:** native browser recognition and speech synthesis are still used. There is no full-duplex audio model, neural TTS service, streamed model/audio response, or hands-free barge-in. Voice quality depends on installed browser/OS voices and device audio.
- **Live model not verified here:** Kaggle session/tunnel failures, generation timeouts, and actual Gemma turn quality need a live run on the user's endpoint. Existing deterministic/model-stub tests are not presented as live model evaluation. Several workflow responses remain templated; a general conversational speech layer has not been completed.
- **QR recovery:** newly issued credentials can be displayed and saved. There is no new server recovery/reissue mechanism for an already-issued raw credential after page/session loss; preserve the downloaded pass.
- **Locations:** registered facility search works by default. Wider address search requires an operator-configured Nominatim-compatible provider. There is no embedded interactive map; existing map links open externally.
- **Public geocoding:** the public Nominatim service is not silently enabled. It requires deliberate policy acceptance and identifying user-agent configuration. Its use policy applies; do not assume a public endpoint is a production-scale backend. No keystroke autocomplete is sent.
- **Facility presentation:** no new facility-photo upload, amenities/hours editor, structural ramp/road model, or stacked-floor scene was added. Existing backend data is retained.
- **Account features:** default vehicle preference is local to the browser/user. New account deletion, synchronized defaults and notification-preference systems are not included.
- **Production readiness:** real payment providers, physical barriers, deployment capacity and field audio behavior are outside this validation. The UI continues to identify sandbox payment and simulated access behavior.

## Installation and acceptance

Follow the bundled `START_HERE.md`. The installer validates the entire change set before writing, refuses unknown source changes, backs up overwritten source, and rolls back written files on an installation exception. It only accepts known source versions. Do not rerun older one-off patch scripts after this update.

After restart, perform these device checks:

1. Facility listing → spoken facility name → slots → spoken/ordinal selection.
2. Hold review → “confirm hold” → separate payment review → “confirm payment” → confirmed booking.
3. Remain silent during an assistant reply; confirm no assistant phrase appears as a user message. Then use Interrupt reply, mute and End voice.
4. Try an ambiguous facility, an unavailable slot and an expired review; verify no false booking success.
5. Verify the live Gemma bridge using the existing script and inspect local logs if a turn reports unavailable. Do not share API keys or runtime environment files.
6. On the Agency portal, enter real dimensions/charger data and check the Customer filters. Test charger fault state separately from parking occupancy.

Use the original project `.venv` interpreter with an absolute installer path. Keep existing `.env` settings and the current Kaggle model ID. New optional geocoder settings are documented in `.env.example`; they are never automatically copied over real secrets.
