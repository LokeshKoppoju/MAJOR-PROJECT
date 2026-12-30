> **V25 architecture snapshot.** The current consolidated architecture, shared Supervisor contract and HTTP research harness are documented in [V26 Final Consolidation](PARKFLOW_V26_FINAL_CONSOLIDATION.md).

# ParkFlow · system architecture

The customer gateway on 8000 serves text, browser voice, manual booking, account and payment requests. The agency and operator sites on 3001 and 3002 reverse-proxy permitted paths to that gateway. Session identity, roles, facility membership, owner checks and CSRF are revalidated there. Agency managers position existing slots on tenant-specific floor and zone grids. The CSS perspective view and accessible list fetch interval status from the same PMS. Missing placements retain schematic ordering.

## Discovery and booking

1. The conversation manager binds typed state to the authenticated user and hashed session. Explicit answers and browser location actions update the current search. Existing vehicle ownership is checked at the gateway. A stale browser revision is rejected.
2. The Supervisor parses a bounded history with strict structured proposals. Only server-defined operations reach Safety. When enabled, the distributed supervisor delegates a search, interval checks and ranking. [Worker contracts](MULTI_AGENT_ARCHITECTURE.md) describe the separate execution roles.
3. Network on 8010 returns registered candidates. The only active PMS is modules/network/Parking_Management_System_NETWORK_TRANSPORT, instantiated for PARK-001 on 8001 and PARK-002 on 8002. PMS owns inventory, interval availability, prices, holds, payments, credentials and sessions. Live availability supersedes estimates.
4. The gateway obtains aggregate PMS signals for advisory forecasts. Current occupancy uses recorded sessions. Empty spaces can include reserved inventory. A half-hour forecast starts at the observation time, even for a future booking. It cannot promise availability at arrival.
5. The trusted executor produces a preview for a hold or cancellation. A separate customer control submits a signed, expiring, single-use approval. The PMS verifies the quote and availability on the hold path. Payment requires a second preview and confirmation. The sandbox supplies the transaction outcome. Confirmed owners retrieve QR credentials through the protected credential flow.
6. Agency scanning or a staff-attested fallback goes through PMS checks. PAC on 8003 independently validates signed commands and simulates gate operation. The gateway tracks delivery and reconciliation. A booking alone cannot authorize gate movement.

## Storage and boundaries

The local system retains five SQLite business databases. The distributed profile adds PostgreSQL for agent tasks, tool requests, events, inbox, outbox and scheduling, plus Redis Streams for delivery. Model artifacts are separate and read-only at runtime. The staging image contains application processes with separate SQL and Redis services in the optional overlay. This release has no vehicle-image recognition dependency.

Read [operational scope](IMPLEMENTATION_STATUS.md), [security](SECURITY_REPORT.md) and [the deployment guide](DEPLOYMENT_GUIDE.md). The OpenAPI snapshots cover gateway and PMS routes.
