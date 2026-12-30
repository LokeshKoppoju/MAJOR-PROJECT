# ParkFlow V21

## Run the existing installation on Windows

Back up the working installation first. Copy the V21 source into that installation and retain your private `.env` and everything in `runtime_data`. Keep the `runtime_data\agents.env` file that matches the existing Docker PostgreSQL volume. Open Docker Desktop and run these commands from the project's PowerShell directory.

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\scripts\start.ps1 -Agents
```

Customer is on http://127.0.0.1:8000, Agency on http://127.0.0.1:3001, and Central Admin on http://127.0.0.1:3002. Existing ElevenLabs setup is documented in LARA_LIVE_VOICE.md.

## Agency onboarding

1. Open Agency and choose **Register your parking agency**. The local installation creates the agency and manager account. An existing approved manager can sign in directly.
2. Complete **Set up a facility**. Pick a location on OpenStreetMap, select **Include marker** in its share panel and paste the link, or use device location. Save the draft. The draft persists across sessions.
3. Review the saved name and area. Choose **Set up this facility**. The supervisor reloads local services automatically and adds the new dedicated PMS, Network record, and simulated gate routes. The browser waits for the facility.
4. Configure floors and zones, add individual bays or review a bulk batch, and configure EV charger details. Save the operating schedule and review the rate.
5. Set the facility to **Open** after adding an active bay. Another facility can be created using **Add a facility**. Central Admin can inspect the owner and registration details without assigning a facility.

## Implementation and data changes

- `application/agency_onboarding_api.py` and `application/facility_applications.py` introduce local self-registration and tenant-owned draft APIs.
- Gateway schema adds `agency_business_profiles` and `agency_facility_drafts` on demand. The existing `agencies`, `agency_staff` and `agency_facilities` tables remain the authorization source. Existing records and V20 endpoints remain compatible.
- `scripts/facility_registry.py`, `scripts/start_services.py`, `scripts/hyderabad_demo.py` and `scripts/seed_network.py` provision closed, empty garages with a dedicated PMS and preserve the existing Network and gate transports. New facilities receive no seeded bookings.
- `application/portals_api.py` and the PMS routes and parking service add transactional bulk bay creation and manager-authorized schedule editing. A duplicate rejects the entire batch.
- The three portal HTML files, `product-theme.css`, and `parking-scene.js` share the reference palette and improve the layout. Customer WebGL and keyboard-accessible views use actual PMS interval data. The floor plan is schematic. It supports rotation, zoom, hover, selection and polling while visible.

## Scope limits

Self-registration is enabled on the local launcher. Email and phone ownership verification still require a configured delivery provider, and the local terms text requires legal review before public deployment. Provisioning a new facility briefly interrupts the local stack while trusted service routes reload. The active layout polls every 20 seconds while visible. Facility photographs, advanced pricing rules, drag-to-reorder floors, an embedded map, and automatic synchronization of later profile edits into Network metadata are outstanding. Administrative diagnostics retain technical detail. External voice playback and physical gate operation were outside this local verification.

## Multi-agent conversation update

See [the architecture audit](V21_MULTI_AGENT_AUDIT.md) for the corrected directory, inventory, inference lifecycle, verification results and remaining limits. Start using the existing `scripts/start.ps1 -Agents` command. Keep your private .env and runtime_data when updating an existing installation.
