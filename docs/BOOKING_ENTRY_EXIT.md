# Authoritative booking, entry and exit

```mermaid
sequenceDiagram
  participant UI as Customer/Agency
  participant GW as Gateway / Safety
  participant NW as Parking Network
  participant PMS as Facility PMS
  participant PAC as Separate PAC simulator
  UI->>GW: Search interval / requirements
  GW->>NW: Discovery query
  NW->>PMS: Authenticated HTTP availability
  NW-->>UI: Discovery, price, freshness
  UI->>GW: Select vehicle/slot & review
  GW->>PMS: Recheck PMS availability
  GW-->>UI: Confirmation receipt
  UI->>GW: Confirm hold once
  GW->>PMS: Authorised, idempotent hold
  PMS-->>UI: HELD reservation
  UI->>GW: Confirm sandbox payment
  GW->>PMS: Sandbox payment
  PMS-->>UI: CONFIRMED + opaque QR credential
  UI->>GW: Credential/plate/gate ENTRY
  GW->>PMS: Authoritative access entry request
  PMS->>GW: Authenticated controller request
  GW->>PAC: HMAC, nonce, TTL, facility, gate, ENTRY OPEN
  PAC-->>GW: Signed command acknowledged state
  GW->>PAC: Separate signed CLOSE after simulated passage
  PAC-->>GW: Controller CLOSE outcome
  GW-->>PMS: Confirmed or uncertain controller result
  PMS-->>UI: Active session only if acknowledged
  UI->>PMS: Advisory exit charge quote
  UI->>GW: Credential/plate/gate EXIT
  GW->>PMS: Authoritative exit request
  PMS->>GW: Validated command request
  GW->>PAC: Signed EXIT OPEN & CLOSE
  PAC-->>GW: Controller outcome(s)
  GW-->>PMS: Acknowledgement or reconciliation-required
  PMS-->>UI: COMPLETED and final sandbox amount if valid
```

**Failure invariant:** unknown/failed PAC outcomes must not be treated as confirmed vehicle passage. The bridge persists uncertain and close-failure states; an operator may inspect PAC's original execution record but may not blindly retry the same OPEN. The simulator cannot prove a physical car has actually passed.
