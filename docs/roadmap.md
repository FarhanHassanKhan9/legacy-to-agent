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

## Milestone 4: Operate and hand over
- Ops dashboard: live calls, outcomes, escalations, callback queue, legacy health, estimated revenue recovered
- Cutover runbook (shadow week → after-hours → overflow), rollback plan, on-call guide
- ROI memo for the client's leadership; 3-minute demo video
