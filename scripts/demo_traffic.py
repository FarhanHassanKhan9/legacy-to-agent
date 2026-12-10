"""Fill the ops dashboard with a realistic mix of calls, without any AI or API keys.

Each simulated call goes through the real gateway (and so the real legacy system): bookings,
price checks, emergencies, callbacks and transfers, then records how the call ended.

    python scripts/demo_traffic.py --calls 40
    # then open http://localhost:8000/ops and use the ops token (default: ops-dev-token)
"""

from __future__ import annotations

import argparse
import random
import uuid

import httpx

ZIPS = ["78727", "75201", "77024", "79902", "78201", "76102"]
SERVICES = ["ac_repair", "heating_repair", "plumbing_repair", "drain_cleaning", "electrical_repair"]
OUTCOME_MIX = [("booking", 0.45), ("price_only", 0.15), ("transfer_dispatcher", 0.15), ("emergency", 0.07),
               ("callback", 0.1), ("agent_failed", 0.03), ("cancel", 0.05)]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--gateway", default="http://localhost:8000")
    ap.add_argument("--token", default="dev-token")
    ap.add_argument("--calls", type=int, default=40)
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args()
    rng = random.Random(args.seed)
    gw = httpx.Client(base_url=args.gateway, headers={"Authorization": f"Bearer {args.token}"}, timeout=30)
    kinds, weights = zip(*OUTCOME_MIX)
    booked: list[tuple[str, str]] = []

    for i in range(args.calls):
        call_id = f"demo-{uuid.uuid4().hex[:8]}"
        kind = rng.choices(kinds, weights)[0]
        zip_, service = rng.choice(ZIPS), rng.choice(SERVICES)
        phone = f"512555{3000 + i:04d}"
        tools: list[str] = []
        outcome = "hangup"

        if kind == "booking":
            tools.append("check_availability")
            avail = gw.get("/v1/availability", params={"service": service, "zip": zip_, "days": 5})
            slots = avail.json().get("slots", []) if avail.status_code == 200 else []
            if slots:
                tools.append("book_appointment")
                r = gw.post("/v1/bookings", headers={"Idempotency-Key": f"{call_id}-b"}, json={
                    "call_id": call_id, "slot_id": rng.choice(slots)["slot_id"], "service": service,
                    "problem_summary": "Demo booking", "customer": {
                        "phone": phone, "name": f"Demo Caller{i}", "address": f"{100 + i} Demo St", "zip": zip_}})
                if r.status_code == 201:
                    booked.append((r.json()["booking_id"], phone))
            else:
                tools.append("request_callback")
                gw.post("/v1/callbacks", json={"call_id": call_id, "phone": phone, "zip": zip_,
                                               "reason": "No slots or dispatch slow; caller wants a call back"})
        elif kind == "price_only":
            tools.append("get_quote")
            gw.get("/v1/quote", params={"service": service, "zip": zip_})
        elif kind == "emergency":
            tools.append("escalate_emergency")
            gw.post("/v1/escalations", json={"call_id": call_id, "zip": zip_, "phone": phone,
                                             "reason": rng.choice(["Gas smell in kitchen", "No heat, infant at home",
                                                                   "Water pouring from ceiling"])})
            outcome = "transfer_oncall"
        elif kind == "callback":
            tools.append("request_callback")
            gw.post("/v1/callbacks", json={"call_id": call_id, "phone": phone, "zip": zip_,
                                           "reason": rng.choice(["Wants a quote for a new AC unit",
                                                                 "Question about last week's invoice"])})
        elif kind == "cancel" and booked:
            booking_id, owner = booked.pop(0)
            tools += ["find_my_bookings", "cancel_booking"]
            gw.post(f"/v1/bookings/{booking_id}/cancel", params={"phone": owner, "call_id": call_id})
        elif kind == "transfer_dispatcher":
            outcome = "transfer_dispatcher"
        elif kind == "agent_failed":
            outcome = "agent_failed"

        gw.post(f"/v1/calls/{call_id}/end", json={"outcome": outcome, "duration_s": round(rng.uniform(25, 240), 1),
                                                  "tools": tools})
        print(f"{call_id}: {kind} -> {outcome}")

    print(f"\n{args.calls} demo calls recorded. Open {args.gateway}/ops")


if __name__ == "__main__":
    main()
