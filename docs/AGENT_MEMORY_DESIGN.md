# Memory and retention

The conversation table stores the latest 24 messages, structured slots, date hints, unresolved question, workflow state, selected results, booking reference and pending approval digest. A session lock serializes turns within the gateway. The client sends a conversation identifier and revision. History is validated on load. A corrupt or idle record older than 24 hours starts fresh. New chat discards a pending review without cancelling existing bookings. Expired chat records are pruned on writes. Legacy clients can omit the revision. Multiple gateway replicas require shared transactional revision enforcement.

The model receives a bounded conversational window, structured context and server clock. It cannot establish consent or verify ownership. Workers receive task constraints and compact evidence. The agent SQL database contains actor references and may hold search coordinates. Protect it as private data. Worker prompts redact coordinate strings for discovery. A user can still type personal information in free text.

Task lifetimes are bounded by deadlines. SQL traces persist beyond chat resets. Scheduler entries are cleaned after expiry plus one day. Business records and durable workflow history require an operator retention policy and deletion procedure before public operation. Aggregate telemetry follows [the ML retention rules](MODEL_MONITORING.md).
