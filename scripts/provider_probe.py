"""Probe OpenRouter providers for one model with the real stage-1 prompt.

    python scripts/provider_probe.py z-ai/glm-5.3-flash darkbloom/fp4 wafer/us morph/fp8 ...

For each provider (pinned, no fallbacks): runs the demo-PR review N times and
reports JSON validity, whether the planted bug was found, latency, tokens and
billed cost. Used to pick and order a provider chain by measured cost per call.
"""
from __future__ import annotations

import os
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from secondlook.cli import DEMO_DIFF  # noqa: E402
from secondlook.context import ReviewContext  # noqa: E402
from secondlook.diff import parse  # noqa: E402
from secondlook.llm import Ledger, OpenRouterLLM  # noqa: E402
from secondlook.pipeline import candidates as stage1  # noqa: E402


def probe(model: str, provider: str, runs: int) -> dict:
    res = {"provider": provider, "ok": 0, "found": 0, "lat": [], "cost": 0.0, "in": 0, "out": 0, "errors": []}
    for i in range(runs):
        llm = OpenRouterLLM(model, providers=[provider])
        llm._key = lambda *a, i=i, **k: f"probe-{time.time()}-{i}"  # never cached
        ledger = Ledger()
        ctx = ReviewContext(repo="demo/mylib", title="Avoid negative slicing", body="", files=parse(DEMO_DIFF))
        t0 = time.monotonic()
        try:
            cands = stage1.propose(llm, ctx, ledger)
            res["ok"] += 1
            res["found"] += any(c.path == "mylib/seq.py" and 8 <= c.line <= 10 for c in cands)
            res["lat"].append(time.monotonic() - t0)
        except Exception as e:  # noqa: BLE001
            res["errors"].append(str(e)[:120])
        res["cost"] += ledger.cost
        res["in"] += ledger.input_tokens
        res["out"] += ledger.output_tokens
    return res


def main() -> int:
    model, providers = sys.argv[1], sys.argv[2:]
    runs = int(os.environ.get("PROBE_RUNS", "2"))
    print(f"{'provider':16s} {'valid':>6s} {'found':>6s} {'p50 s':>7s} {'cost/call':>11s} {'in/out tok':>14s}")
    for p in providers:
        r = probe(model, p, runs)
        lat = statistics.median(r["lat"]) if r["lat"] else float("nan")
        per = r["cost"] / max(1, r["ok"] + len(r["errors"]))
        print(f"{p:16s} {r['ok']}/{runs:<4d} {r['found']}/{runs:<4d} {lat:7.1f} {per:11.6f} {r['in']//runs:>6d}/{r['out']//runs:<6d}"
              + (f"  errors: {r['errors'][:1]}" if r["errors"] else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
