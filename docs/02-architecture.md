# Architecture

```mermaid
flowchart LR
    caller([Caller]) -->|PSTN / SIP| pbx[Asterisk PBX<br/>client's existing phone system]
    pbx -->|AudioSocket| bridge[Telephony bridge]
    bridge -->|PCM audio over WebSocket| agent[Voice agent<br/>Pipecat: STT → LLM → TTS]
    agent -->|tool calls, JSON| gw[Integration gateway]
    gw -->|XML over HTTP| dsp[(NV-DISPATCH<br/>legacy, system of record)]
    gw --> pb[[Nightly price book CSV]]
    gw --> pg[(Postgres<br/>idempotency, audit, callbacks)]
    gw --> metrics[/Prometheus metrics/]
    agent -.->|transfer on emergency| pbx
```

All of it runs in `docker compose`. The PBX, legacy system and price book stand in for what the
client already has; the bridge, agent and gateway are what we deploy.

## A call, step by step

1. The call reaches Asterisk. The dialplan asks the bridge for a call id, passing the caller ID.
2. Asterisk dials the agent as an AudioSocket channel. The bridge opens a WebSocket to the agent.
3. The agent greets the caller with fixed text (no model latency on the first words), then runs
   speech-to-text, the language model with gateway tools, and text-to-speech.
4. When the caller talks over the agent, the agent tells the bridge to drop queued audio.
5. The agent ends the call with `hangup` or `transfer`. The bridge lets the last sentence finish,
   hangs up its leg, and the dialplan asks the bridge what to do next.

## Components

| Component | Owns | Does not own |
|---|---|---|
| **Asterisk** | Answering the call, transfers to humans | Any business logic |
| **Telephony bridge** | Turning PBX audio into a stream the agent can use | Conversation state |
| **Voice agent** | The conversation, deciding which tool to call | Prices, availability, anything factual |
| **Integration gateway** | The only path to client systems; correctness, safety, audit | Conversation |
| **NV-DISPATCH** | Customers, technicians, jobs (system of record) | Nothing new: we don't change it |

The rule that holds this together: **the agent never states a fact it didn't get from the gateway.**
Prices, slots, booking numbers and transfer numbers all come back from tool calls.

## Gateway API (v1)

| Method | Path | Purpose |
|---|---|---|
| GET | `/v1/services` | Services the agent can book |
| GET | `/v1/service-area/{zip}` | Is this ZIP served, and by which branch |
| GET | `/v1/quote?service=&zip=` | Diagnostic fee and typical range from the live price book |
| GET | `/v1/customers/lookup?phone=` | Recognise returning callers |
| GET | `/v1/availability?service=&zip=&days=` | Bookable windows as signed `slot_id`s |
| POST | `/v1/bookings` | Book exactly once (requires `Idempotency-Key`) |
| GET | `/v1/bookings?phone=` | A caller's upcoming bookings |
| POST | `/v1/bookings/{id}/cancel?phone=` | Cancel, only by the phone that owns the booking |
| POST | `/v1/escalations` | Emergency: returns the branch on-call number to transfer to |
| POST | `/v1/callbacks` | Degraded mode: queue a human callback when dispatch is down |
| GET | `/v1/calls/{call_id}/audit` | Every action taken on a call, PII redacted |
| GET | `/healthz`, `/readyz`, `/metrics` | Liveness, readiness (DB, price book, circuit state), Prometheus |

Errors are written for the agent to act on, not for a developer to read:

```json
{ "error": "dispatch_unavailable", "retryable": true, "fallback": "offer_callback",
  "message": "The scheduling system is not responding. Offer the caller a callback." }
```

## Failure modes and what the caller experiences

| Failure | Gateway behaviour | Caller hears |
|---|---|---|
| Legacy slow (< 4s) | Waits | Short filler ("Let me check the schedule…") |
| Legacy 503 / hang on a read | Retries with jittered backoff, up to 3 attempts | Nothing different |
| Ghost commit on booking | Finds the job by `EXT_REF`, returns it | A normal confirmation |
| Legacy down repeatedly | Circuit opens; fails fast with `fallback: offer_callback` | "Our scheduling system is down; can a dispatcher call you back within the hour?" |
| Agent invents or garbles a `slot_id` | HMAC check fails, `invalid_slot` | Agent re-checks availability and offers real times |
| Slot taken by another caller mid-call | `slot_taken` (409) | "That window just filled; I have 12 to 4 instead." |
| Bad price book upload | Keeps serving the last good file | Nothing different |

## Security and privacy

- Bearer token between agent and gateway; slot tokens signed with a separate key.
- Callers can only see or cancel bookings tied to the phone number they give.
- Phone numbers, emails and street addresses are redacted from logs (including library and access logs) and from the audit trail.
- The gateway container runs as a non-root user.
