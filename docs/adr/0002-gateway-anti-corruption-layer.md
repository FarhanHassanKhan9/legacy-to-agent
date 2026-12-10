# ADR 0002: Put an anti-corruption layer between the agent and NV-DISPATCH

**Status:** Accepted · **Date:** 2026-12-10

## Context
NV-DISPATCH speaks XML, reports errors inside HTTP 200 responses, stores names as `LAST, FIRST` and
truncates text. A language model that sees these quirks will repeat them to callers, and every quirk
spread through prompts becomes a bug that is hard to find.

## Decision
All access to client systems goes through one service, the integration gateway. Only
`legacy_client.py` knows legacy field names and error codes. The agent sees a small JSON API in
business terms (services, slots, bookings), with errors that say what to do next.

## Consequences
- Prompts stay short and stable; legacy changes are absorbed in one file.
- The gateway can be tested without any AI involved (22 automated tests at Milestone 1).
- One more service to deploy and monitor.
