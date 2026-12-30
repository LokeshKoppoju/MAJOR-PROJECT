# Customer experience implementation

The source is the user upload parkflow_smart_parking(1).zip received December 20, 2026.

## Integration map

- Customer rendering and browser speech live in application/static/index.html. All mutations use api(), session cookies and CSRF.
- Conversation state is session-owned in conversation_manager.py. main.py owns receipt preparation and confirmation. PostgreSQL workers and the Supervisor retain their existing interfaces.
- Network discovery supplies facilities. PMS availability and layout supply interval-specific slots. Agency positions are supplied by geometry.py.
- Booking/payment previews use signed receipts. QR rendering validates credential ownership through /api/credentials/qr. PAC remains the access authority.
- Account and support interfaces are separate scripts backed by existing account_api.py and support_api.py.

## Order of work

1. Invalidate recognition callbacks before speech, gate silence, prevent duplicate turns, implement explicit interruption and voice states.
2. Route explicit spoken/typed approvals to the current receipt and retain an in-memory preview across ordinary pending replies.
3. Replace customer JSON with readable cards, dashboard, QR pass and location choices.
4. Review facility compatibility and management, layout, agency and admin boundaries.
5. Run focused voice, API and regression checks and record unverified device-dependent behavior.
