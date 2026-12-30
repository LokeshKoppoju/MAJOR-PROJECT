> Earlier module notes. See [current architecture](FINAL_ARCHITECTURE.md) and [setup](DEPLOYMENT_GUIDE.md) for this release.

# API release notes

New read-only endpoint `GET /api/layout` on gateway, authenticated. Parameters: `parking_id`, `start_at`, `end_at` (ISO-8601 timezone-aware), `vehicle_type`, optional comma-separated `features`. It forwards to `GET /layout` on the trusted PMS. Response: facility_id, geometry=`schematic`, currency=`INR`, checked_interval, checked_at, and slots with slot_code, floor, zone, vehicle_type, features, state, estimated_amount. No reservation IDs or user identities are returned. States describe compatibility and conflicts for the requested interval; OCCUPIED refers to session-based blocking, not physical sensor data. UNAVAILABLE includes operationally disabled, incompatible or closed-facility slots. Availability is a snapshot, never a hold. Use existing review/confirm endpoints for transactional booking.

Removed image-upload access endpoints from the active PMS. Existing QR entry/exit JSON endpoints and agency scanner remain. Local agency/admin login sets `parkflow_agency_session` or `parkflow_admin_session`; the gateway's existing cookie is not forwarded by the local portal. Existing HTTPS staging host-only cookie behavior is unchanged.

The gateway and active PMS OpenAPI snapshots in this directory are generated from the application objects; they are not evidence of live external integrations.
