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
| [Call the agent](docs/03-calling-the-agent.md) | Step-by-step: talk to the agent from a softphone on your laptop |
| [`services/legacy_dispatch`](services/legacy_dispatch) | NV-DISPATCH v3.2: the client's legacy system, with configurable chaos |
| [`services/gateway`](services/gateway) | The integration gateway: the only door between the AI and client systems |
| [`services/pbx`](services/pbx) | Asterisk 20: the client's phone system, with the dialplan that hands calls to the AI |
| [`services/bridge`](services/bridge) | Telephony bridge: Asterisk AudioSocket to the agent over WebSocket |
| [`services/agent`](services/agent) | The voice agent: Pipecat, with swappable speech, model and voice providers |
| [Evals](docs/04-evals.md) | Simulated callers scored on facts, on every push |
| [Go-live runbook](docs/05-runbook.md) | Rollout phases with exit criteria, what to watch, one-minute rollback, incidents |
| [ROI memo](docs/06-roi-memo.md) | One-page business case for the client's leadership, with every assumption listed |

![Ops dashboard](docs/img/ops-dashboard.png)
<sub>The ops dashboard (`/ops`) dispatch staff use: calls, AI-resolved rate, bookings, emergencies, the callback queue and legacy health. Filled here with `scripts/demo_traffic.py`.</sub>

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
- **Evaluated on every push.** Eight simulated calls (booking, pricing, gas leak, outage, cancellation,
  prompt injection, ...) scored on facts: jobs in the legacy database, prices traced to the price book,
  911 guidance, transfers. The evals have already caught three real bugs. [Evals](docs/04-evals.md)
- **Built for the people who run it.** An ops dashboard for dispatch staff (behind its own read-only token),
  a go-live runbook with a one-minute rollback, and an ROI memo for the client's leadership.
- **Emergencies go to a human.** Gas smells and no-heat calls are told to get to safety, then transferred to the on-call technician.
- **Every failure ends with a person, never dead air.** Agent down, keys missing, bridge down, legacy down:
  each has a tested fallback that reaches a human. [ADR 0005](docs/adr/0005-every-failure-ends-with-a-human.md)
- **Plugs into the phone system the client already has.** Asterisk hands calls to the AI over AudioSocket:
  no SIP trunk, no carrier changes, audio stays on the network. [ADR 0004](docs/adr/0004-asterisk-audiosocket.md)

## Quick start

```bash
cp .env.example .env            # add your Deepgram, LLM and TTS keys to talk to the agent
docker compose up --build
```

Then call it from a softphone: [docs/03-calling-the-agent.md](docs/03-calling-the-agent.md).

No keys yet? These run without any:

```bash
python scripts/smoke.py --gateway http://localhost:8000 --token dev-token --bookings 25   # booking path
make call-test                                                                           # phone path
python scripts/demo_traffic.py --calls 40     # then open http://localhost:8000/ops (token: ops-dev-token)
```

The smoke test walks the caller path (availability → booking, retrying with the same key) while the
legacy system injects latency, 503s and ghost commits. Sample run with 20% ghost commits:

```
20 booked, 0 degraded to callback, 0 failed in 22.2s; ghost commits recovered: 7
```

Run the tests without Docker:

```bash
pip install -e "services/legacy_dispatch[dev]" -e "services/gateway[dev]" \
            -e "services/bridge[dev]" -e "services/agent[dev]"
make test
```

CI runs the unit tests, the chaos booking smoke test, and real phone calls through Asterisk
(agent up, then agent down) on every push.

## Status

| Milestone | Scope | Status |
|---|---|---|
| 1 | Legacy system, price book, integration gateway, FDE docs | ✅ Done |
| 2 | Asterisk PBX, AudioSocket bridge, Pipecat voice agent | ✅ Done |
| 3 | Eval harness: simulated callers, scored on every push | ✅ Done |
| 4 | Ops dashboard, go-live runbook, ROI memo | ✅ Done |

---
Built by [Farhan Hassan Khan](https://linkedin.com/in/farhanhassankhan), forward deployed engineer.
