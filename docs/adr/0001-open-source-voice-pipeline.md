# ADR 0001: Build the voice agent on an open-source pipeline

**Status:** Accepted · **Date:** 2026-12-10

## Context
Hosted voice platforms (ElevenLabs Agents, Vapi, Retell) are fast to stand up. Northvale's IT team
asked three things a hosted platform answers poorly: can audio stay inside infrastructure we control,
can we swap the speech or language model if pricing or quality changes, and can we see exactly why
a call went wrong.

## Decision
Build the agent on Pipecat, with speech-to-text, the language model and text-to-speech each behind
its own adapter. Telephony stays on the client's Asterisk; the agent never owns the phone number.

## Consequences
- Each vendor is replaceable through configuration, and an outage at one is survivable.
- We own turn-taking, interruption handling and latency tuning: more engineering work than a hosted platform.
- Every pipeline stage can be traced, which the eval harness (Milestone 3) depends on.
