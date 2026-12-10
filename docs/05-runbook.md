# Go-live runbook

How the AI phone line goes live at Northvale, how to watch it, and how to turn it off in under a minute.
Written for Northvale's IT lead and the dispatch supervisor.

## Who does what

| Role | Person (fill in) | Responsibilities |
|---|---|---|
| Deployment owner | Forward deployed engineer | Releases, config changes, eval runs, incident lead for AI issues |
| Client IT lead | | Dialplan changes, firewall, server access, NV-DISPATCH contact |
| Dispatch supervisor | | Watches the dashboard, works the callback queue, flags bad calls |
| On-call technician | Rotation | Receives emergency transfers (extension 2001 in the demo) |

## Before go-live (checklist)

- [ ] All CI jobs green on the release commit, including evals at or above the agreed pass rate
- [ ] Production `.env` set: new `GATEWAY_API_TOKEN`, `OPS_TOKEN`, `SLOT_SIGNING_KEY`, `SIP_PASSWORD`; none of the dev defaults
- [ ] `AVG_TICKET_USD` set from Northvale's actual average job value
- [ ] Gateway can reach NV-DISPATCH from the production network; `/readyz` shows `database`, `pricebook` true and circuit `closed`
- [ ] Price book export lands where the gateway reads it, and the file updates nightly
- [ ] Agent `/readyz` shows `"ready": true`
- [ ] Test calls from a softphone: one booking, one price question, one emergency (on-call phone rings), one "talk to a person"
- [ ] Booking from the test call visible in NV-DISPATCH by a dispatcher, then cancelled
- [ ] Dispatch supervisor can open `/ops` with the ops token and mark a callback done
- [ ] Rollback rehearsed once (below)

## Rollout phases

Each phase runs until its exit criteria are met; any stop condition sends it back a phase.

| Phase | What the AI answers | Exit criteria | Stop conditions |
|---|---|---|---|
| 1. Shadow week | After-hours calls for one branch (AUS1) only | 5 business days; booking success ≥ 80% of booking attempts; zero integration defects; every call reviewed daily | Any double booking; any emergency not transferred; caller complaint about the AI |
| 2. After hours, all branches | All after-hours calls | 2 weeks; AI-resolved rate stable; callback queue cleared each morning | Same as phase 1; callback queue not cleared by 10am twice in a week |
| 3. Daytime overflow | Daytime calls only when hold time passes 90 seconds | 2 weeks; peak-day abandonment below 10% | Dispatchers report the AI booking into slots they had promised by phone |
| 4. Steady state | As agreed | Weekly eval run before any prompt or model change | Eval pass rate drops below the agreed line |

Phase routing is a dialplan change (time-of-day and queue checks in `extensions.conf`), owned by client IT.

## What to watch

The dashboard at `/ops` (ops token) refreshes every 15 seconds.

| Signal | Healthy | Act when |
|---|---|---|
| Resolved by AI | Stable week on week | Drops by more than 10 points in a day: read the day's transcripts |
| AI failed → person | Close to zero | Any sustained count: check `docker compose logs agent` and provider status |
| Callbacks waiting | Cleared within the hour in business hours | Anything older than 1 hour during staffed hours |
| Legacy circuit | Healthy | "Down": NV-DISPATCH is failing; callers are being offered callbacks automatically |
| Transient failure rate | Under 10% | Over 10% for an hour: raise with client IT |

Prometheus metrics (`/metrics` on the gateway and the bridge) carry the same signals for alerting.

## Turning the AI off (rollback)

The AI never owns the phone number, so turning it off is a one-line dialplan change and takes effect on
the next call. Calls in progress finish normally.

1. On the PBX, point the inbound line at the human path:
   ```
   ; extensions.conf, [northvale-inbound]
   exten => s,1,Goto(human,1)
   ```
2. Reload: `asterisk -rx "dialplan reload"`
3. Place a test call and confirm it reaches a dispatcher.

Undo by restoring the original first line and reloading. If the PBX can't be reached, stopping the
agent (`docker compose stop agent`) has the same effect: the bridge routes every call to a person.

## Incidents

| Symptom | Likely cause | First action |
|---|---|---|
| Every call goes straight to "one moment please" | Agent down, missing keys, or bridge down | `curl agent:7860/readyz`, `docker compose logs agent bridge` |
| Ava says the scheduling system is down | NV-DISPATCH unreachable or circuit open | Gateway `/readyz`; check NV-DISPATCH with client IT. Callers get callbacks meanwhile. |
| Long silences on calls | Speech or model provider latency or outage | Agent logs; switch provider through `.env` (`LLM_PROVIDER`, `TTS_PROVIDER`) and restart the agent |
| Wrong price quoted | Price book stale or malformed | Check the export's date; the gateway keeps the last good file and logs parse errors |
| Duplicate booking reported | Should be impossible: treat as severity 1 | Pull the call's audit trail (`/v1/calls/<id>/audit`) and the `EXT_REF` on both jobs |

## Changing the agent safely

1. Make the change on a branch.
2. CI runs unit tests, the telephony call test and the evals.
3. Compare the eval report with the last release's: no scenario that passed may now fail.
4. Release outside peak hours; watch the dashboard for an hour.
