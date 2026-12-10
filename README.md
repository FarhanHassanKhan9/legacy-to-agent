# legacy-to-agent

**A forward-deployed AI voice agent, integrated into a messy legacy business system the way real deployments are.**

Most voice AI demos book appointments into Google Calendar. Real customers run 15-year-old dispatch
systems that return errors inside HTTP 200 responses, double-book under retry, and fall over on the
hottest day of the year. This project deploys an AI phone agent into exactly that kind of environment,
for **Northvale Home Services**, a fictional 12-branch HVAC, plumbing and electrical company in Texas.

> Northvale, its staff, customers and phone numbers are invented. NV-DISPATCH is a simulation built to
> behave like the legacy field-service systems found in real engagements.

## What's in here

| | |
|---|---|
| [Discovery](docs/01-discovery.md) | The client, the problem, the constraints, success metrics, rollout plan |
| [Architecture](docs/02-architecture.md) | Components, API, failure modes, security |
| [Decision records](docs/adr/) | Why an open-source pipeline, why an anti-corruption layer, how exactly-once booking works |
| [`services/legacy_dispatch`](services/legacy_dispatch) | NV-DISPATCH v3.2: the client's legacy system, with configurable chaos |
| [`services/gateway`](services/gateway) | The integration gateway: the only door between the AI and client systems |
| [Roadmap](docs/roadmap.md) | Milestones 2–4: telephony + voice agent, evals, ops dashboard |

## Highlights

- **Exactly-once booking over a non-idempotent API.** The legacy system sometimes saves a job and then
  reports failure. The gateway uses idempotency keys and reference lookups so a booking is never lost and
  never doubled. [ADR 0003](docs/adr/0003-exactly-once-booking.md)
- **Built to fail safely.** Retries with jitter, a circuit breaker, and errors that tell the agent what to
  say next (`"fallback": "offer_callback"`).
- **The model can't make things up where it matters.** Prices come from the live price book, and time
  slots are HMAC-signed, so a hallucinated `slot_id` is rejected before it reaches dispatch.
- **Privacy by default.** Phones, emails and addresses are redacted from every log line and the audit
  trail. Callers can only see and cancel their own bookings.
- **Emergencies go to a human.** Gas smells and no-heat calls get the branch's on-call number to transfer to.

## Quick start

```bash
cp .env.example .env
docker compose up --build
# in another terminal
python scripts/smoke.py --gateway http://localhost:8000 --token dev-token --bookings 25
```

The smoke test walks the caller path (availability → booking, retrying with the same key) while the
legacy system injects latency, 503s and ghost commits. Sample run with 20% ghost commits:

```
20 booked, 0 degraded to callback, 0 failed in 22.2s; ghost commits recovered: 7
```

Run the tests without Docker:

```bash
pip install -e "services/legacy_dispatch[dev]" -e "services/gateway[dev]"
make test
```

## Status

| Milestone | Scope | Status |
|---|---|---|
| 1 | Legacy system, price book, integration gateway, FDE docs | ✅ Done |
| 2 | Asterisk PBX, AudioSocket bridge, Pipecat voice agent | Next |
| 3 | Eval harness: scripted caller scenarios, scored on every change | Planned |
| 4 | Ops dashboard, cutover runbook, ROI memo, demo video | Planned |

---
Built by [Farhan Hassan Khan](https://linkedin.com/in/farhanhassankhan), forward deployed engineer.
