> Earlier module notes. See [current architecture](FINAL_ARCHITECTURE.md) and [setup](DEPLOYMENT_GUIDE.md) for this release.

# Domain/tenant data ownership

```mermaid
erDiagram
    USER ||--o{ SESSION : authenticates
    USER ||--o{ VEHICLE : owns_in_PMS
    USER ||--o{ AGENCY_STAFF : assigned
    AGENCY ||--o{ AGENCY_STAFF : employs
    AGENCY ||--o{ AGENCY_FACILITY : controls
    FACILITY ||--o{ AGENCY_FACILITY : is_assigned
    FACILITY ||--o{ SLOT : manages_in_PMS
    VEHICLE ||--o{ RESERVATION : booked_for
    SLOT ||--o{ RESERVATION : allocated_interval
    RESERVATION ||--o{ PAYMENT : settles_in_PMS
    RESERVATION ||--o| SESSION : produces_in_PMS
    RESERVATION ||--o{ CREDENTIAL : grants_authorized_access
    FACILITY ||--o{ GATE : protects
    GATE ||--o{ PAC_COMMAND : signed_requests
    SESSION ||--o{ OCCUPANCY_OBSERVATION : reconciles_against
    USER ||--o{ AGENT_RUN : initiates
    AGENT_RUN ||--o{ AGENT_EVENT : records_handoff
    USER ||--o{ NOTIFICATION : receives
```

The diagram spans separate SQLite databases and services, so the relationships shown across databases are **logical**, not claimed to be enforced by one cross-service foreign-key constraint. Inside PMS and Network, the preserved ORM/database schema enforces its local invariants. Within the gateway, tenant assignments, audit, sessions and traces are SQLite tables created/migrated non-destructively by `application/main.py`.
