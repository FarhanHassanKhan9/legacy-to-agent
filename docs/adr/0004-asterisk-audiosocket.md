# ADR 0004: Connect to the PBX with AudioSocket, not a SIP trunk

**Status:** Accepted · **Date:** 2026-12-11

## Context
The client's phone system is Asterisk. Adding a SIP trunk to an outside voice platform means new
firewall rules, new carrier configuration and audio leaving the network. On a previous real
deployment, local telecom rules did not allow the SIP route at all, so a custom bridge was needed.

## Decision
Use Asterisk's built-in AudioSocket support. The dialplan hands the call's raw audio (8 kHz, 16-bit)
to a small bridge service over TCP inside the network; the bridge streams it to the voice agent over a
WebSocket. Transfers to humans stay inside Asterisk.

Two details matter:

1. **Dial the AudioSocket channel, not the `AudioSocket()` application.** We first used the
   application. When the agent ends its side, the application exits with an error and Asterisk hangs
   up on the caller, so a transfer is impossible. Dialling `AudioSocket/<bridge>/<call id>` with the
   `g` option treats the agent as one more leg of the call: when it hangs up, the dialplan carries on.
2. **The bridge tells the dialplan what to do next.** AudioSocket has no way to pass instructions
   back. After the agent's leg ends, the dialplan asks the bridge over HTTP (`CURL()`): hang up,
   transfer to on-call, or hand to a dispatcher. The same call passes the caller ID in, which
   AudioSocket also doesn't carry.

## Consequences
- No carrier or trunk changes; IT adds one dialplan context.
- 8 kHz audio: speech recognition runs on telephone-quality speech.
- We own the bridge, so it carries its own health checks, metrics and tests.
