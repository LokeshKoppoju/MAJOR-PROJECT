# ParkFlow V20

## Install over your working copy

Back up the V19 folder, stop ParkFlow and copy the V20 source into the working installation. Keep its private .env and runtime_data, including agents.env. Start with .\scripts\start.ps1 -Agents. The package contains no local databases or credentials.

## ElevenLabs voice

The assistant shows which audio mode is active. Browser voice means the browser is speaking. ElevenLabs live listening means the provider session reached its audio-ready event. Startup reports missing provider settings or packages. If the provider rejects the signed connection, the assistant displays its HTTP status without logging API keys or signed URLs.

Keep LARA_LIVE_VOICE=true, ELEVENLABS_API_KEY and ELEVENLABS_SPEECH_ENGINE_ID in your private .env. Follow LARA_LIVE_VOICE.md to install the optional dependencies, run the ingress on port 8099, and update your Speech Engine if your tunnel URL changed. Run the following from the project directory.

```powershell
& .\.venv\Scripts\python.exe -m scripts.verify_elevenlabs_voice
```

This checks ElevenLabs authorization and whether port 8099 is listening. It cannot confirm the public callback path or microphone playback. Start a conversation in the browser to check those. The live account and tunnel were unavailable in the test environment.

## Bookings, cancellations and support

Say “Show my bookings” or “Cancel booking PK-…”. Lara reads reservations from the authenticated owner's parking systems. If multiple eligible bookings exist, specify the booking reference. The system shows cancellation and any sandbox refund terms before confirmation. In the local launcher, pre-entry sandbox refunds default to enabled unless PARKFLOW_SANDBOX_REFUNDS=false is explicitly configured. Booking eligibility, refund idempotency and existing entry restrictions still apply. Production payment and refunds require a provider integration and reconciliation.

The complaint form refreshes a stale session CSRF token and retries once only after the gateway's explicit token rejection. The gateway still enforces same-origin requests and session ownership.

My bookings is the customer access-pass location. The Entry / Exit tab is removed from customer navigation. Facility attendants retain their scanner and gate responsibilities.

## Agency and Central Admin

- On the Agency sign-in page, apply to register an agency. Central Admin can approve the agency without assigning an existing facility.
- After approval, sign in as its manager. Use **List your facility** to enter the name, area, street address, coordinates and hourly rate.
- Central Admin opens **Agencies**, reviews the facility proposal, and approves it. The new path assigns one proposed facility to that agency. Existing multi-site assignments are retained.
- Restart the local stack to start its dedicated parking service and register it in the directory. The facility starts closed with zero bays and no synthetic bookings. The manager sets up the structure and bays, verifies the operating hours for the site, and opens the facility when ready.
- Agency **Bookings & payments** lists the selected facility's bookings and filters by booking code or plate. **Staff** allows managers to add, list and revoke attendants while retaining the audit history. Central Admin **Bookings** lets an operator inspect bookings by facility ID. **Customers** presents a list with account details and administrative actions on selection.
- Both portals use a lightweight light theme. The assistant face uses CSS and reacts to its current voice state. Reports and CSV exports exclude seeded DEMO reservation, payment and session activity. Amounts in the operations report still represent sandbox activity.

## Verification

The selected local integration and browser suite passed 50 tests with one optional ElevenLabs SDK test skipped. A separate onboarding and backup run passed 11 tests. An isolated launch successfully brought up PARK-013 and both portal stylesheets. The stale-CSRF browser test verifies that a complaint saves after a stale token and is visible after reloading. No real payment, physical barrier, external voice session or production deployment was tested.
