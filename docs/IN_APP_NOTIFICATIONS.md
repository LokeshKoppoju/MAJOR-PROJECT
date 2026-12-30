# In-app notifications and operational alerts

The Customer **Notifications** tab displays the signed-in user's latest 60 gateway and facility events in timestamp order. The gateway requests each configured PMS with the customer's scoped identity. A facility that cannot be reached is named as a partial failure; its absence does not imply there are no events. Event IDs distinguish gateway records from facility-local IDs. **Mark as read** is a same-origin, CSRF-protected write to the owning store and is safe to retry.

The existing PMS maintenance worker generates reminders from its authoritative reservation and session state:

| In-app event | Worker condition |
| --- | --- |
| Hold expiring | Active unpaid hold has 90 seconds or less remaining. |
| Booking starting | Paid, confirmed booking begins in the next 15 minutes and has no session. |
| Session ending | Active session reaches scheduled booking end in the next 10 minutes. |
| Session overstay | Active or overstay session has reached its reservation's protected end after grace. |

Every scheduled reminder is keyed by booking, event type and actual deadline. The unique key and notification persist in the same database transaction as the worker pass. Startup creates the additive `notification_delivery_keys` table and, when the background worker is enabled, runs maintenance immediately. A reminder window missed while the PMS is offline is not reconstructed once its deadline has passed; expiry and overstay outcomes can still be reconciled. Exact delivery timing depends on the worker interval and service availability.

The Agency **Operational alerts** tab displays PMS alerts for the selected assigned facility. **Mark as read** is a personal acknowledgement, not a state change to the underlying facility incident. The gateway persists the receipt across sessions and records a first-acknowledgement audit entry without copying the alert message to the audit log. Another authorized staff member retains their own unread state.

This is an in-app feed, not an email, SMS or push service. No credentials leave ParkFlow, and notification acknowledgements never authorize payments, gate commands, slot changes or booking changes. Test mode can disable the timed worker; targeted tests advance the authoritative worker clock directly.
