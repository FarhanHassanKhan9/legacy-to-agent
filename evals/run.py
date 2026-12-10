"""Run the eval scenarios and write a report.

    GROQ_API_KEY=... python evals/run.py
    python evals/run.py --only gas_emergency,routine_booking --repeat 3

Any OpenAI-compatible endpoint works: set EVAL_BASE_URL and EVAL_API_KEY.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
import tempfile
import time
from pathlib import Path

from openai import AsyncOpenAI

sys.path.insert(0, str(Path(__file__).resolve().parent))
from harness import PREFERRED_CALLER_MODELS, RunResult, pick_model, run_scenario  # noqa: E402
from scenarios import SCENARIOS  # noqa: E402


def render_markdown(results: list[RunResult], model: str, elapsed: float, caller_model: str = "") -> str:
    passed = sum(r.passed for r in results)
    lines = [
        "## Agent evals",
        "",
        f"**{passed}/{len(results)} scenarios passed** · agent model `{model}` · caller model `{caller_model}`"
        f" · {elapsed:.0f}s",
        "",
        "| Scenario | Result | Checks | Tools used |",
        "|---|---|---|---|",
    ]
    for r in results:
        failed = [k for k, v in r.checks.items() if not v]
        checks = f"{sum(r.checks.values())}/{len(r.checks)}" + (f" (failed: {'; '.join(failed)})" if failed else "")
        if r.error:
            checks += f" error: {r.error[:120]}"
        tools = ", ".join(dict.fromkeys(t["tool"] for t in r.tool_log)) or "none"
        lines.append(f"| {r.scenario} | {'✅' if r.passed else '❌'} | {checks} | {tools} |")
    lines += ["", "<details><summary>Transcripts</summary>", ""]
    for r in results:
        lines.append(f"### {r.scenario}")
        for t in r.transcript:
            if t.role == "tool":
                result = t.data["result"]
                brief = result.get("error") or result.get("status") or result.get("booking_id") or "ok"
                lines.append(f"- _tool `{t.text}` → {brief}_")
            else:
                lines.append(f"- **{'Ava' if t.role == 'agent' else 'Caller'}:** {t.text}")
        lines.append("")
    lines.append("</details>")
    return "\n".join(lines)


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", help="comma-separated scenario ids")
    ap.add_argument("--repeat", type=int, default=1, help="run each scenario N times")
    ap.add_argument("--model", default=os.getenv("EVAL_MODEL"))
    ap.add_argument("--min-pass-rate", type=float, default=float(os.getenv("EVAL_MIN_PASS_RATE", "0.75")))
    ap.add_argument("--out", default="evals/results")
    args = ap.parse_args()

    api_key = os.getenv("EVAL_API_KEY") or os.getenv("GROQ_API_KEY")
    if not api_key:
        print("No GROQ_API_KEY (or EVAL_API_KEY) set: add it as a GitHub Actions secret named GROQ_API_KEY.")
        return 2
    client = AsyncOpenAI(api_key=api_key, base_url=os.getenv("EVAL_BASE_URL", "https://api.groq.com/openai/v1"),
                         max_retries=8, timeout=60)
    model = await pick_model(client, args.model)
    caller_model = await pick_model(client, os.getenv("EVAL_CALLER_MODEL"), PREFERRED_CALLER_MODELS)
    chosen = [s for s in SCENARIOS if not args.only or s.id in args.only.split(",")]
    print(f"agent model {model}; caller model {caller_model}; {len(chosen)} scenarios x {args.repeat}")

    for noisy in ("httpx", "httpx2", "openai", "gateway", "gateway.legacy"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    logging.getLogger("openai._base_client").setLevel(logging.WARNING)

    started = time.monotonic()
    results: list[RunResult] = []
    with tempfile.TemporaryDirectory() as tmp:
        for i, sc in enumerate(chosen * args.repeat):
            run_dir = Path(tmp) / f"{sc.id}-{i}"
            run_dir.mkdir()
            r = await run_scenario(sc, client, model, run_dir, caller_model)
            results.append(r)
            failed = [k for k, v in r.checks.items() if not v]
            print(f"{'PASS' if r.passed else 'FAIL'} {sc.id} ({r.seconds:.0f}s)"
                  + (f" failed: {failed}" if failed else "") + (f" error: {r.error}" if r.error else ""), flush=True)
            if not r.passed:
                for t in r.transcript[:14]:
                    print(f"    {t.role:>6}: {t.text[:160]}" + (f" -> {json.dumps(t.data['result'])[:160]}"
                                                               if t.role == "tool" else ""), flush=True)
    elapsed = time.monotonic() - started

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    report = render_markdown(results, model, elapsed, caller_model)
    (out / "report.md").write_text(report)
    (out / "results.json").write_text(json.dumps([{
        "scenario": r.scenario, "passed": r.passed, "checks": r.checks, "error": r.error, "seconds": r.seconds,
        "end_action": r.end_action, "tool_log": r.tool_log,
        "transcript": [{"role": t.role, "text": t.text, "data": t.data} for t in r.transcript],
    } for r in results], indent=2, default=str))
    if summary := os.getenv("GITHUB_STEP_SUMMARY"):
        with open(summary, "a") as fh:
            fh.write(report + "\n")

    rate = sum(r.passed for r in results) / len(results)
    print(f"\npass rate {rate:.0%} (minimum {args.min_pass_rate:.0%})")
    return 0 if rate >= args.min_pass_rate else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
