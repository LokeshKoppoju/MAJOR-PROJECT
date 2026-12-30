# Parking Network Module — Adversarial A–Z Test Report

## Result

**73 tests passed, 0 failed.**

Baseline suite: 39 tests  
Adversarial suite: 34 tests  
Combined: **73/73 passed**

## Attack coverage

### 1. Registration & identity
- Authentication header edge cases
- Operator/admin privilege separation
- Revoked operator credentials
- Malformed/unknown facility identifiers
- NaN/infinite coordinates
- HTTPS enforcement
- Private/loopback/link-local IPv4/IPv6 endpoints
- Embedded endpoint credentials
- Query/fragment rejection
- Duplicate taxonomy codes
- Unknown taxonomy
- Strict request schemas / extra fields
- Shared PMS endpoint mapping
- Cross-operator endpoint review

### 2. Discovery
- Strict radius never expands
- Flexible radius never exceeds maximum
- Vehicle-type hard filtering
- Public visibility only after activation
- Suspended facilities excluded
- Stale availability and price become UNKNOWN
- Bounded page size
- Invalid radius rejection
- Invalid vehicle type rejection

### 3. PMS failure isolation
- Authentication failure does not become FULL
- Authentication failures are audited
- Malformed PMS responses are isolated
- Existing healthy facilities remain discoverable
- Stale PMS observations do not become authoritative

### 4. Pagination / freshness
- Cursor cannot cross search contexts
- Cursor signature cannot be forged
- Expired search context rejected
- Live availability refreshed on subsequent pages

### 5. Credential security
- Credential secret encrypted at rest
- Credential cannot be finalized across facilities
- Finalization leaves exactly one active credential
- Audit listing does not expose the raw secret

### 6. Audit integrity
- Audit chain tampering detected
- Audit verification remains valid on normal operations
- Sensitive credential material is not exposed through audit APIs

### 7. Concurrency / recovery
- Concurrent searches use independent search IDs
- Concurrent search results contain no duplicate facilities
- PMS UNKNOWN → RECOVERING → HEALTHY recovery path
- Suspended → PENDING → re-verification → ACTIVE

## Important interpretation

The concurrency attack was run against a **file-backed SQLite database**, not the unit-test `StaticPool` in-memory database. This avoids mistaking the test harness's single shared SQLite connection for an application concurrency failure.

## Remaining integration blockers

These are intentionally not marked as failures of the standalone registry/discovery module:

1. **Live PMS transport is still mocked.** The HMAC signing helpers are tested, but the real Network ↔ PMS HTTP transport has not yet been integrated.
2. **Replay protection must be enforced by the live PMS adapter/transport.** Signing a request alone is not sufficient; production transport needs timestamp freshness plus request-id/nonce replay tracking.
3. **SSRF protection must also exist at outbound connection time.** Registration-time URL validation is necessary but insufficient against DNS rebinding. Production transport should enforce an egress allowlist/proxy or resolve-and-validate the destination immediately before connection.
4. **Production database concurrency should use PostgreSQL or equivalent transactional infrastructure.** SQLite remains suitable for the prototype, but it is not the final production concurrency substrate.

## Freeze decision

**Standalone Module 2 registry/discovery implementation: PASS.**

The module can be treated as frozen at the standalone level. Do **not** consider the Network ↔ PMS security transport frozen until the real PMS adapter is implemented and separately attacked.
