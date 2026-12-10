# ADR 0005: Every failure ends with a human, never with dead air

**Status:** Accepted · **Date:** 2026-12-11

## Context
Northvale's callers are often stressed (no heat, a leak). An AI that fails silently, or hangs up,
costs the business the customer and, for emergencies, could cost more. Every component in the call
path can fail: the agent, its speech and model providers, the gateway, the legacy system.

## Decision
Each layer has a defined fallback, and the end state of every fallback is a person:

| Failure | Who notices | What the caller gets |
|---|---|---|
| Bridge unreachable | Dialplan (`CURL()` returns nothing) | Straight to a dispatcher |
| Agent unreachable or crashes mid-call | Bridge | Dispatcher (`agent_failed`) |
| Agent missing API keys | Agent, at call start | Dispatcher, before saying anything |
| Legacy dispatch down | Gateway circuit breaker | Ava offers a callback; queued in the gateway |
| Gateway down during an emergency | Agent tool | Transfer to on-call still happens (PBX-side) |
| On-call technician doesn't answer | Dialplan | Dispatcher |
| Nobody answers | Dialplan | "Nobody is available" message |

## Consequences
- These paths are tested: unit tests in the bridge and agent, and a CI job that places real calls
  through Asterisk with the agent up and then with it stopped.
- A dispatcher queue must exist even after hours. For the client this is one on-call phone.
