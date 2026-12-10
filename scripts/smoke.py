"""End-to-end smoke test against a running stack: walks the path a real caller would take.

    python scripts/smoke.py --gateway http://localhost:8000 --token dev-token --bookings 25

With the legacy chaos knobs on (the default), this shows the gateway absorbing
latency, 503s and ghost commits while every booking still lands exactly once.
"""

from __future__ import annotations

import argparse
import sys
import time
import uuid

import httpx


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--gateway", default="http://localhost:8000")
    ap.add_argument("--token", default="dev-token")
    ap.add_argument("--bookings", type=int, default=10)
    args = ap.parse_args()

    c = httpx.Client(base_url=args.gateway, headers={"Authorization": f"Bearer {args.token}"}, timeout=30)
    zips = ["78727", "75201", "77024", "79902", "78201"]
    services = ["ac_repair", "plumbing_repair", "drain_cleaning", "electrical_repair", "heating_repair"]
    ok = degraded = failed = 0
    started = time.perf_counter()

    for i in range(args.bookings):
        call_id = f"smoke-{uuid.uuid4().hex[:8]}"
        zip_, service = zips[i % len(zips)], services[i % len(services)]
        phone = f"512555{1000 + i:04d}"
        avail = c.get("/v1/availability", params={"service": service, "zip": zip_, "days": 5})
        if avail.status_code == 503:
            c.post("/v1/callbacks", json={"call_id": call_id, "phone": phone, "reason": "smoke: dispatch down"})
            degraded += 1
            print(f"{call_id}: dispatch unavailable -> callback queued")
            continue
        slots = avail.json().get("slots", [])
        if not slots:
            print(f"{call_id}: no slots for {service} in {zip_}")
            continue
        key = f"{call_id}-book"
        body = {
            "call_id": call_id, "slot_id": slots[i % len(slots)]["slot_id"], "service": service,
            "problem_summary": "Smoke test booking",
            "customer": {"phone": phone, "name": f"Smoke Tester{i}", "address": "1 Test Way", "zip": zip_},
        }
        # Retry like a real client would: same Idempotency-Key every time.
        for attempt in range(4):
            r = c.post("/v1/bookings", json=body, headers={"Idempotency-Key": key})
            if r.status_code in (201, 409, 422) or attempt == 3:
                break
            time.sleep(0.5 * (attempt + 1))
        if r.status_code == 201:
            ok += 1
            print(f"{call_id}: booked {r.json()['booking_id']} ({service}, {zip_})")
        else:
            failed += 1
            print(f"{call_id}: {r.status_code} {r.json().get('error')}")

    metrics = c.get("/metrics").text
    recoveries = next((ln.split()[-1] for ln in metrics.splitlines() if ln.startswith("booking_recoveries_total")), "0")
    print(f"\n{ok} booked, {degraded} degraded to callback, {failed} failed "
          f"in {time.perf_counter() - started:.1f}s; ghost commits recovered: {recoveries}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
