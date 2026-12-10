# Memo: the business case for Northvale's AI phone line

**To:** Northvale leadership · **From:** Forward deployed engineer · **Re:** Expected return after 60 days

> Northvale is a fictional client. The baseline figures are the illustrative ones from the
> [discovery document](01-discovery.md); every assumption is listed so it can be replaced with real data.
> The ops dashboard reports the measured numbers once the line is live.

## Recommendation

Go ahead with phases 1 and 2 of the rollout (after-hours calls). On the assumptions below, the AI line
recovers about **$187,000 of booked work a month**, worth about **$47,000 a month** in contribution,
for roughly **$700 a month** in running costs.
Phase 3 (daytime overflow) should be decided after 30 days of measured results, not on this estimate.

## Where the money comes from

After-hours calls currently go to voicemail. Many of those callers book a competitor before the
morning callback. The AI answers them and books on the spot.

| | Figure | Source |
|---|---|---|
| Weekday inbound calls | 1,400 | Discovery |
| Share arriving after hours | 22% → about 308 a weekday | Discovery |
| Of those, calls that want a booking | 50% → 154 | Assumption |
| Bookings the AI completes (target from discovery) | 35% → about 54 a weekday | Discovery target |
| Of those, bookings Northvale was losing anyway | 50% → 27 a weekday | Assumption: half would have waited for the morning callback |
| Average job value | $350 | Assumption: replace with Northvale's real figure |
| Recovered bookings | 27 × $350 × 22 weekdays ≈ $207,900 a month | |
| Less 10% cancellations | ≈ **$187,100 a month** of booked work | Assumption |
| Contribution at 25% gross margin | ≈ **$46,800 a month** | Assumption: replace with Northvale's margin |

Weekend calls are left out, so this is a floor on volume. The assumptions most worth testing in the
shadow week are the booking-intent share and the share of bookings that were being lost.

## What it costs to run

| Item | Monthly | Basis |
|---|---|---|
| Speech-to-text, model and voice | ~$500 | About 6,700 AI-handled calls of ~3 minutes at roughly $0.025 a minute all in; varies by provider |
| Server (gateway, bridge, agent, Postgres) | ~$100 | One mid-size cloud VM or a box on Northvale's network |
| Monitoring and backups | ~$100 | |
| **Total** | **~$700** | Excludes the build and support fees in the engagement contract |

## What could make this wrong

| Risk | Effect | How we'll know |
|---|---|---|
| Fewer after-hours callers want a booking than assumed | Recovered revenue scales down linearly | Dashboard: booking attempts per after-hours call, week 1 |
| AI booking rate below the 35% target | Same | Dashboard: bookings vs calls |
| Callers hang up on an AI | Lower volume reaches booking | Calls under 20 seconds in the recent-calls list |
| NV-DISPATCH outages | Callers get callbacks instead of bookings | Legacy circuit and callback queue on the dashboard |

## Decision needed

1. Approve phases 1–2 of the [runbook](05-runbook.md).
2. Provide Northvale's real average job value and after-hours call share so this memo can be re-run
   on actual data at day 30.
