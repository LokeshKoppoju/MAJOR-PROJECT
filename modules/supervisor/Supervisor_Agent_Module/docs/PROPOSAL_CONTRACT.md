# Supervisor Proposal Contract

## Status values

- `NEEDS_CLARIFICATION`: intent is unknown/ambiguous, confidence is too low, or required data is missing.
- `READY_FOR_SAFETY_REVIEW`: proposal is complete and maps to the current tool argument schema; this is not authorization.
- `BLOCKED_UNSUPPORTED_CONSTRAINTS`: a hard requirement cannot be represented by the downstream tool contract, so no tool call is emitted.
- `REJECTED_INVALID_MODEL_OUTPUT`: model response fails schema/time validation.
- `REJECTED_INVALID_INPUT`: user input, request ID, or supplied context is invalid.

## Proposal semantics

`proposed_tool_calls` is an ordered, declarative plan. Each entry includes a step order, tool name, phase (`read` or `write`), exact argument object, purpose, confirmation marker, and preconditions.

The caller must not execute these proposals directly. It must pass tool name and arguments through the separate Agent Safety Layer, which owns allowlist checks, authorization/confirmation receipt verification, and idempotency. PMS remains authoritative for availability, booking, payment state and reservation creation. Physical Access-Control remains authoritative for safe execution of valid signed gate commands.

## Write gates

- `create_hold`: slot preflight must be positive; current total price/terms must be shown; a valid action-bound confirmation receipt must be supplied; PMS atomically rechecks price/availability.
- `cancel_booking`: authenticated ownership and policy/fees must be checked and shown; a valid action-bound confirmation receipt must be supplied.
- `confirm_booking`: PMS must verify hold validity/ownership and the trusted payment backend must verify payment; an action-bound confirmation receipt is still required by the current Safety Layer contract.

A Supervisor boolean is not a consent credential. Never mint confirmation receipts from LLM output.
