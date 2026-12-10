# Discovery: Northvale Home Services

> **Fictional client.** Northvale is an invented company used to show how a real
> forward-deployed engagement runs. The constraints below are modelled on
> patterns from real field-service deployments.

## The business

| | |
|---|---|
| Company | Northvale Home Services: HVAC, plumbing, electrical |
| Footprint | 12 branches across Texas, 4 pricing regions |
| Call volume | ~1,400 inbound calls per weekday; peaks of 3x during heat waves |
| Hours | Call centre staffed 7am–7pm Mon–Sat |
| Core system | NV-DISPATCH v3.2, built in-house in 2011, owned by a 2-person IT team |

## The problem, in the client's words

1. **After-hours calls go to voicemail.** About 22% of calls arrive outside staffed hours. Callbacks
   happen the next morning, by which time many callers have booked a competitor.
2. **Peak days overwhelm the call centre.** On the hottest days, average hold time exceeds 6 minutes
   and abandonment passes 30%.
3. **Emergencies are not triaged.** A gas smell and a dripping tap wait in the same queue.

## What we must not break

- **NV-DISPATCH stays the system of record.** No new CRM, no data migration. Dispatchers keep working in it.
- **The IT team will not change NV-DISPATCH.** We integrate with the HTTP interface it already exposes.
- **Prices come from the nightly price book export**, not from anything the AI invents.
- **Emergencies always reach a human.** The on-call technician for the caller's branch, immediately.

## What we found in the existing system

| Finding | Why it matters | How the design handles it |
|---|---|---|
| Every response is HTTP 200 with the status buried in XML | Generic HTTP clients will treat failures as success | The gateway parses `<STATUS>` on every call and maps legacy codes to typed errors |
| `BookJob` is not idempotent, and under load it sometimes commits the row and then returns 503 | A naive retry double-books a technician; no retry loses the booking | Booking idempotency keys, sent as `EXT_REF`, with a reference lookup before any retry (ADR 0003) |
| p95 latency is ~900ms, with occasional 30s hangs | A voice caller hears dead air | 4s timeouts, jittered retries on reads, circuit breaker, agent filler speech |
| Names are stored `LAST, FIRST`, capped at 30 chars; problem text is cut to 60 chars | The agent must not read back garbled data | All translation lives in one module (the anti-corruption layer, ADR 0002) |
| The price book is a CSV with `$` signs, padding and future-dated rows | Parsing mistakes become wrong quotes said aloud | Strict parser; future rows ignored; a bad file keeps the last good copy |
| No way to list a customer's jobs by phone | Callers don't know their job number | Phone → customer → open jobs, scoped so callers only see their own bookings |

## Success metrics (agreed before build)

| Metric | Baseline | Target after 60 days |
|---|---|---|
| After-hours calls that end in a booking | ~0% (voicemail) | ≥ 35% |
| Peak-day abandonment | 30%+ | < 10% |
| Emergency calls reaching on-call within 60s | not measured | 100% |
| Double bookings caused by the integration | n/a | 0 |
| Calls handed to a human that needed a human | n/a | ≥ 90% of transfers judged correct in QA review |

## Rollout plan

1. **Shadow week:** agent answers only after hours, books only into one branch (AUS1). Daily call review.
2. **Expand after hours** to all 12 branches once booking success ≥ 80% and zero integration defects.
3. **Overflow:** agent picks up daytime calls only when hold time passes 90 seconds.
4. **Steady state:** weekly eval run against the regression call set before any prompt or model change.

## Open questions for the client

- Who owns the callback queue when the agent can't reach NV-DISPATCH? (Proposal: first dispatcher on shift.)
- Is call recording disclosure required in every state the branches serve? (Texas is one-party consent; confirm for any out-of-state callers.)
- Can IT whitelist the gateway's IP for the dispatch API, or does it need to sit inside their network?
