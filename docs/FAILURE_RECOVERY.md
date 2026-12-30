# Recovery procedures

* **Model unavailable.** Check the model alias and private configuration. A failed live turn leaves manual parking available. Use the bridge contract check after changing the endpoint. Never turn on simulation to represent real AI.
* **Worker exit.** The supervisor restarts failed children with bounded backoff. A heartbeat is normally sent every three seconds. Leases last 20 seconds and renew during work. A stale worker cannot complete or request a tool against a newer attempt. Retryable work has up to three attempts. Review dead-letter rows and traces before initiating a fresh request.
* **Stream interruption.** Restore private Redis connectivity. SQL retains authoritative task and outbox state. On SQL outage restore PostgreSQL before the worker fleet. Timed-out gateway callbacks require a new customer request.
* **Unknown payment or barrier result.** Check the PMS reservation, session and reconciliation records first. Never issue another debit or gate movement on the basis of an LLM response. An operator must resolve uncertain delivery.
* **Stale predictions.** Preserve current inventory, inspect feature age and use the previous reviewed model digest if needed.
* **Host recovery.** Stop all writers. Restore the encrypted five-database snapshot into a new offline directory. Keep the exact matching secrets separate. Restore PostgreSQL from the matching private dump. Use a fresh Redis namespace after rollback to avoid stale tasks. Check health and pending actions before reopening.
