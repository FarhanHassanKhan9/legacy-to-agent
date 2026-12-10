# Roadmap

## Milestone 2: Telephony and the voice agent (done)
- Asterisk in Docker with a softphone extension for testing, and a dialplan that hands calls to AudioSocket
- Telephony bridge: AudioSocket (TCP, 8kHz) ↔ WebSocket, with health checks and per-call metrics
- Pipecat agent: streaming STT → LLM with gateway tools → streaming TTS, barge-in, filler speech on slow tools
- Emergency detection that transfers to the on-call number in under 60 seconds
- Later: browser test client so reviewers can talk to the agent without a SIP phone

## Milestone 3: Evals (done, see [04-evals.md](04-evals.md))
- 50+ scripted caller scenarios (simulated callers driven by an LLM): angry callers, wrong ZIPs, emergencies,
  interruptions, callers who change their minds
- Scored on: booking success, correct escalation, no invented facts, turns to resolution, latency
- Runs in CI against the chaos-enabled legacy system; results published per commit

## Milestone 4: Operate and hand over (done)
- Ops dashboard at `/ops`: calls, AI-resolved rate, bookings, estimated revenue, emergencies, callback queue, legacy health
- [Go-live runbook](05-runbook.md) and [ROI memo](06-roi-memo.md)

## Next, if this were a live engagement
- A recorded demo call and a browser test client, once someone has time for live calls
- Alerting rules on the Prometheus metrics (callback queue age, agent failures, legacy circuit)
- Eval scenarios built from real (redacted) call transcripts after the shadow week
