# Worker transport

The producer commits a task and outbox record in SQL. Redis receives a version-2 envelope on parkflow:agents:<role>. It contains message, task, parent, correlation and causation IDs, sender, recipient, timestamp and a fixed fetch instruction. SQL retains the bound payload. A Redis message alone grants no authority.

A consumer in parkflow-workers-v1 cross-checks the envelope against its outbox row, leases work and records inbox acceptance. Acknowledgement follows durable handling. The relay republishes unsent rows. Consumers reclaim stale pending deliveries and poll durable work for recovery. Repeated messages cannot claim a completed task. Child UUIDs are deterministic per parent and delegation label. Results require current worker, attempt and unexpired lease.

Compare the distributed root and task events with the gateway run ID and the conversation ID. Administrative trace routes are GET /api/admin/distributed-agents and GET /api/admin/distributed-agents/{root}. Customer progress is scoped to the signed-in actor and conversation. Transport offers at-least-once delivery. Protected operations use separate business idempotency and explicit confirmation.
