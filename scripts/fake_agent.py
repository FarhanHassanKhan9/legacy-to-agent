"""A stand-in voice agent for telephony tests: no AI, no API keys.

It echoes the caller's audio back for a few seconds, then ends the call with
the action you choose. Used to prove the PBX -> bridge -> agent -> PBX path works
before any model is involved.

    python scripts/fake_agent.py --port 7860 --then transfer_oncall
"""

from __future__ import annotations

import argparse
import asyncio
import json
import time

import websockets


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=7860)
    ap.add_argument("--seconds", type=float, default=3.0)
    ap.add_argument("--then", choices=["hangup", "transfer_oncall", "transfer_dispatcher", "drop"], default="hangup")
    args = ap.parse_args()

    async def handler(ws):
        start = json.loads(await ws.recv())
        print(f"call {start['call_id']} from {start['caller'] or 'unknown'}", flush=True)
        received, began = 0, time.monotonic()
        async for msg in ws:
            if isinstance(msg, bytes):
                received += len(msg)
                await ws.send(msg)  # echo
            if time.monotonic() - began >= args.seconds:
                break
        print(f"received {received} bytes of caller audio; ending with {args.then}", flush=True)
        if args.then == "drop":
            await ws.close()
            return
        if args.then == "hangup":
            await ws.send(json.dumps({"type": "hangup"}))
        else:
            await ws.send(json.dumps({"type": "transfer", "target": args.then.removeprefix("transfer_")}))
        try:
            async for _ in ws:
                pass
        except websockets.ConnectionClosed:
            pass

    async def serve():
        async with websockets.serve(handler, args.host, args.port, max_size=None):
            print(f"fake agent listening on {args.host}:{args.port}", flush=True)
            await asyncio.Future()

    asyncio.run(serve())


if __name__ == "__main__":
    main()
