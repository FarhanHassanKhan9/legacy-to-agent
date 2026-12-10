"""End-to-end telephony test: a real Asterisk call through the bridge to an agent.

Places a call from a fake caller (a Local channel that plays audio files), lets the
dialplan hand it to the bridge, and checks the bridge's metrics for the outcome.

    # against docker compose (fake agent set to transfer to on-call):
    python scripts/telephony_e2e.py --expect transfer_oncall
    # agent stopped: the caller must be routed to a human
    python scripts/telephony_e2e.py --expect agent_failed
"""

from __future__ import annotations

import argparse
import re
import shlex
import subprocess
import sys
import time

import httpx


def metric(text: str, name: str, label: str | None = None) -> float:
    pattern = rf"^{re.escape(name)}" + (rf'\{{next_action="{re.escape(label)}"\}}' if label else "") + r" ([0-9.e+]+)$"
    m = re.search(pattern, text, re.MULTILINE)
    return float(m.group(1)) if m else 0.0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--asterisk-cmd", default="docker compose exec -T pbx asterisk -rx")
    ap.add_argument("--bridge", default="http://localhost:8090")
    ap.add_argument("--expect", required=True,
                    choices=["transfer_oncall", "transfer_dispatcher", "hangup", "agent_failed"])
    ap.add_argument("--wait", type=float, default=15)
    ap.add_argument("--min-frames", type=int, default=50, help="caller audio frames that must reach the agent")
    args = ap.parse_args()

    before = httpx.get(f"{args.bridge}/metrics").text
    count_before = metric(before, "bridge_calls_total", args.expect)
    frames_before = metric(before, "bridge_audio_frames_in_total")

    cmd = shlex.split(args.asterisk_cmd) + [
        "channel originate Local/s@test-caller application Playback hello-world&demo-congrats&hello-world"
    ]
    subprocess.run(cmd, check=True)

    deadline = time.time() + args.wait
    while time.time() < deadline:
        after = httpx.get(f"{args.bridge}/metrics").text
        if metric(after, "bridge_calls_total", args.expect) > count_before:
            frames = metric(after, "bridge_audio_frames_in_total") - frames_before
            print(f"PASS: call ended with {args.expect}; {int(frames)} caller audio frames reached the bridge")
            if frames < args.min_frames:
                print(f"FAIL: expected at least {args.min_frames} caller audio frames to reach the agent")
                return 1
            return 0
        time.sleep(1)
    print(f"FAIL: no call ended with {args.expect} within {args.wait}s")
    print(httpx.get(f"{args.bridge}/metrics").text[:2000])
    return 1


if __name__ == "__main__":
    sys.exit(main())
