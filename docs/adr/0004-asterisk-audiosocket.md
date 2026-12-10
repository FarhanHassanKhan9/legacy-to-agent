# ADR 0004: Connect to the PBX with AudioSocket, not a SIP trunk

**Status:** Proposed (Milestone 2) · **Date:** 2026-12-10

## Context
The client's phone system is Asterisk. Adding a SIP trunk to an outside voice platform means new
firewall rules, new carrier configuration and audio leaving the network. On a previous real
deployment, local telecom rules did not allow the SIP route at all, so a custom bridge was needed.

## Decision
Use Asterisk's built-in AudioSocket application. The dialplan hands the call's raw audio to a small
bridge service over TCP inside the network; the bridge streams it to the voice agent. Transfers to
humans stay inside Asterisk.

## Consequences
- No carrier or trunk changes; IT adds one dialplan context.
- 8kHz audio: speech recognition is tuned for telephone-quality speech.
- We own the bridge, so it carries its own health checks and metrics.
