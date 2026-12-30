# Distributed execution

Run nine independent Python processes with the agent profile. application/agent_platform/contracts.py defines roles, versioned instructions, actions and strict Pydantic envelopes. application/agent_runtime.py retains the gateway contracts for trusted services such as credential and access handling. These contracts do not each launch a model.

A gateway plan creates a root workflow. The supervisor delegates discovery in order. Search requests Network discovery. Availability verifies candidates against PMS. Recommendation can request one new check of a subset before returning an order. Returned IDs must be unique and supported by positive evidence. Incomplete checks fail closed. A changed duration starts a fresh search with updated evidence. Planning is bounded to these workflows.

Booking, payment, operations, support and monitoring follow a second path. The gateway binds an operation to the authenticated request. The supervisor delegates it to the designated role. That role can choose its scoped review/read or hand off. The gateway verifies the actor, root, parent, lease and requested action before invoking its own bound function. A specialist receives an outcome code. Credentials and approval receipts stay outside model prompts.

Live decisions use a single OpenAI-compatible Gemma endpoint. Each worker uses an independent process, prompt, task and timeout. SQL admission tickets prioritize the planner, booking and payment, with FIFO order per priority. GEMMA_PARALLEL defaults to one and is bounded to four. Structured calls cap generation at 1,024 tokens and request thinking off. The operator view exposes worker health, execution traces and scheduler totals. A deterministic configuration runs the same bounded paths without any model inference.
