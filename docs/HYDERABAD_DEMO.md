# Hyderabad demonstration network

The full source ZIP contains the launcher, all three portals, PMS, Network, PAC simulator, agent workers, model artifacts and tests. It creates fresh local SQLite databases at first launch. Run the commands in the root README from the extracted project's own folder.

The default Windows launcher starts 12 loopback PMS processes. The first two use ports 8001 and 8002. The remaining ten use 8103 through 8112. Allow startup to finish before opening the portals. A fresh install has 460 spaces. Coordinates represent real Hyderabad neighbourhoods. Garage names, bay measurements, chargers, hours and sample bookings are illustrative. They do not assert that an actual garage or charger operates at the pin.

| ID | Area | Bays |
|---|---|---:|
| PARK-001 | Hitech City | 40 |
| PARK-002 | Madhapur | 36 |
| PARK-003 | Gachibowli | 44 |
| PARK-004 | Kondapur | 34 |
| PARK-005 | Kukatpally | 38 |
| PARK-006 | Ameerpet | 32 |
| PARK-007 | Begumpet | 35 |
| PARK-008 | Secunderabad | 45 |
| PARK-009 | Banjara Hills | 34 |
| PARK-010 | Jubilee Hills | 38 |
| PARK-011 | Uppal | 36 |
| PARK-012 | Financial District | 48 |

## Use the portals

1. Open Customer at http://127.0.0.1:8000, register and add your vehicle. Search by neighbourhood or location and choose an interval. Discovery cards are ordered by straight-line distance. Select a garage to inspect its PMS-backed floor and zone layout and available spaces. Set EV charging as a required feature to filter on operational chargers.
2. In a second PowerShell window, run `& .\.venv\Scripts\python.exe -m scripts.create_operator` to provision a Central Admin account. Open http://127.0.0.1:3002 to see facility capacity.
3. In Central Admin, create an agency and assign its facility IDs from the table. From the project folder, run `& .\.venv\Scripts\python.exe -m scripts.provision_agency_staff --agency your-agency-id` and follow the prompts. Sign in at http://127.0.0.1:3001. The agency dashboard and analytics require an authorized assignment.

## Seed and availability

`scripts/hyderabad_demo.py` defines the local seed profile. The launcher calls `scripts.seed_network` to register the directory and `scripts.seed_hyderabad` inside each isolated PMS module to create bays and structure. All sites use the existing signed HTTP discovery transport. No new dependency or database migration is required. The existing schema creates the facility structure and slot specification tables on initialization.

An audit marker prevents reinserting or resetting a facility on subsequent launches. Existing bay and booking records are preserved. On a fresh fleet, each garage has a small sample of fixtures with `DEMO-` reservation codes, synthetic owners and sandbox ledger references. A held fixture expires after five minutes. A confirmed fixture affects only its scheduled interval, and an occupied fixture is imported for open garages through a synthetic session. Availability comes from the existing PMS interval and lifecycle rules. A bay under maintenance is unavailable. A charger can be offline while its parking bay remains available for an ordinary booking. The 3D view is schematic and renders PMS bays and floor/zone data.

Existing local admin and agent accounts are deliberately absent from the archive. Keep your original project and its private configuration if you need them. The archive includes an optional Docker profile for independent agents and the existing Gemma configuration options. This expansion uses the packaged browser voice experience. Live ElevenLabs integration and the single-utterance automatic selection workflow from the broader Lara brief are still outstanding.

## Implementation map

| Files | Purpose |
|---|---|
| `scripts/hyderabad_demo.py` and PMS `scripts/seed_hyderabad.py` | Demo profile, transactional floors/zones/bays and lifecycle fixtures |
| `scripts/start_services.py`, `scripts/start.ps1`, `scripts/seed_network.py` | First-run setup, facility credentials, signed HTTP registration and launch |
| Network `app/adapters.py` and `app/main.py`, PMS `app/main.py` | Forward vehicle/feature filters and count exact matching bays |
| `application/main.py`, `application/conversation_manager.py`, Customer `index.html` | Directory lookup, geographic search order and dynamic gate selection |
| `application/portals_api.py` and Admin `admin.html` | Add authenticated `GET /api/admin/facility-capacity` with per-facility totals |
| PAC `app/main.py`, `scripts/backup_runtime.py`, and reset scripts | Simulated gate registration and expanded local database lifecycle |

## Verification

The expanded stack was launched from an extracted source archive. Live HTTP checks loaded all 12 facility layouts, compared EV discovery counts against exact PMS availability, and created and paid for one sandbox reservation per garage. The Admin endpoint reported 460 bays. An Agency account assigned to PARK-012 could load that dashboard and analytics, and received HTTP 403 for the PARK-001 dashboard. Repeated launches retained 460 bays and one seed marker per garage. The PMS suite passed 57 tests and the Parking Network suite passed 73 tests.

Chromium rendered the Financial District layout on a WebGL canvas using the live PMS data. The browser selected Basement 2 and changed its zone filter.

The existing two-garage regression harness passed 196 tests and skipped one. Its remaining test expected the old five-database reset list. The updated test passed and verifies that reset protects a running expansion port, removes all 15 configured databases when offline, and preserves unrelated files. A separate expanded backup/restore round trip restored all 15 databases and the 460-bay inventory.
