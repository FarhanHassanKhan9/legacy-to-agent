# ADR 0003: Exactly-once booking over a non-idempotent legacy API

**Status:** Accepted · **Date:** 2026-12-10

## Context
`BookJob` has no idempotency. Under load it sometimes writes the job and then returns 503
("ghost commit"). Retrying blindly double-books a technician. Not retrying loses a booking the
caller was promised. The voice agent may also retry the same tool call after a network blip.

## Decision
1. `POST /v1/bookings` requires an `Idempotency-Key`. The gateway claims the key in Postgres before
   doing anything; a replay returns the stored response, and reusing a key with a different body is rejected.
2. The key is hashed into `EXT_REF`, a free-text field NV-DISPATCH already stores and can search.
3. Before the first post, and after any ambiguous failure, the gateway looks up `EXT_REF`. If a job
   exists, that is the booking. Only if none exists does it post again.

## Consequences
- In the chaos smoke run (20% ghost commits, 10% random 503s), every booking landed exactly once.
- One extra read per booking (~200ms).
- Relies on IT not repurposing `EXT_REF`, which is recorded with the client as an integration contract.
