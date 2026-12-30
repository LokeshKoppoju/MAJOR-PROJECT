# Permission matrix

| Worker | Permitted decision | Authority that supplies evidence |
|---|---|---|
| Supervisor | Delegate discovery or an assigned service, finish or hand off | Gateway checks task bindings |
| Search | Request a registered search | Parking Network |
| Availability | Inspect interval for candidate IDs | Routed PMS |
| Recommendation | Rank verified IDs or perform one bounded recheck | Availability child and gateway |
| Booking | Review temporary hold or cancellation | Gateway Safety and PMS preview |
| Payment | Review sandbox payment | Owned hold and gateway Safety |
| Operations | Inspect a booking, slot or interval | User-scoped PMS read |
| Support | Count current customer's tickets | Gateway customer records |
| Monitoring | Inspect worker health | Operator-authorized task store |

No worker directly spends a receipt, issues a QR, writes a payment, opens a gate, runs arbitrary code or chooses an HTTP endpoint. Role-specific prompts and deterministic modes use the same operation allowlist. The shared database credentials are a trusted-host boundary. Distinct database and stream ACLs per role remain a production hardening task.
