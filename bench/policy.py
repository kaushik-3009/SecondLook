"""Replay posting policies over recorded candidates. No model calls, no spend.

    python -m bench.policy glm

Every run records each candidate's tier, confidence, verification outcome and drop reason,
so a different *posting* policy can be evaluated exactly on the same suspicions. Policies:

  pipeline       what the run actually posted
  no-execution   post if model confidence >= 0.6 (the no-verify ablation's rule)
  hybrid         post confirmed bugs; never post what a test refuted; for suspicions that
                 could not be executed, post if confidence >= threshold (skeptic not consulted)
Each policy keeps the per-PR comment cap (5) and severity >= low, like the runs.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bench import common  # noqa: E402
from bench.score import matches  # noqa: E402

CAP = 5


def executed_refuted(c: dict) -> bool:
    return c.get("verification_outcome") == "refuted"


def policies(threshold: float):
    return {
        "pipeline": lambda c: c.get("dropped_reason") is None,
        "no-execution": lambda c: c.get("dropped_reason") in (None, "refuted", "skeptic_refuted", "below_tier",
                                                              "not_verified_budget") and c["confidence"] >= 0.6
                                  and c.get("dropped_reason") not in ("style", "outside_diff", "ignored_path", "unknown_path"),
        f"hybrid@{threshold}": lambda c: c.get("dropped_reason") not in ("style", "outside_diff", "ignored_path", "unknown_path")
                                         and (c.get("tier") == "confirmed"
                                              or (not executed_refuted(c) and c["confidence"] >= threshold)),
    }


def v05(threshold: float = 0.85):
    """v0.5.0 default: proven -> post; refuted by a passing test -> drop; otherwise confidence >= threshold."""
    bad = ("style", "outside_diff", "ignored_path", "unknown_path")

    def keep(c):
        if c.get("dropped_reason") in bad:
            return False
        if c.get("tier") == "confirmed":
            return True
        if c.get("verification_outcome") == "refuted":
            return False
        return c["confidence"] >= threshold
    return keep


def _half(iid: str) -> int:
    import hashlib

    return int(hashlib.sha1(iid.encode()).hexdigest(), 16) % 2


def evaluate(run: str, threshold: float, extra: dict | None = None, part: int | None = None) -> dict:
    inst = {i["id"]: i for i in common.load_instances(common.run_dataset(run))}
    preds = common.read_jsonl(common.RUNS / run / "predictions.jsonl")
    out = {}
    pol = dict(policies(threshold), **(extra or {}))
    for name, keep in pol.items():
        bugs = hits = posted = correct = clean_posts = clean = 0
        for p in preds:
            i = inst.get(p["id"])
            if not i or p.get("error") or (part is not None and _half(p["id"]) != part):
                continue
            chosen = []
            for c in sorted(p.get("candidates", []), key=lambda c: (-(c.get("tier") == "confirmed"), -c["confidence"])):
                if keep(c) and not any(abs(c["line"] - k["line"]) <= 3 and c["path"] == k["path"] for k in chosen):
                    chosen.append(c)
            chosen = chosen[:CAP]
            if i["kind"] == "bug":
                bugs += 1
                m = [matches(c, i["ground_truth"]) for c in chosen]
                hits += any(m)
                correct += sum(m)
            else:
                clean += 1
                clean_posts += len(chosen)
            posted += len(chosen)
        out[name] = {"recall": hits / bugs if bugs else None, "precision_auto": correct / posted if posted else None,
                     "false_comments_per_clean_pr": clean_posts / clean if clean else None, "posted": posted}
    return out


def main(argv=None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    run = argv[0] if argv else "glm"
    rows = {}
    for t in (0.6, 0.7, 0.8, 0.9):
        for k, v in evaluate(run, t).items():
            rows.setdefault(k, v)
    print(f"Posting policies replayed on run '{run}' (same candidates, no model calls)\n")
    print(f"{'policy':16s} {'recall':>8s} {'precision':>10s} {'false/clean':>12s} {'posted':>7s}")
    for k, v in rows.items():
        print(f"{k:16s} {v['recall']*100:7.1f}% {v['precision_auto']*100:9.1f}% {v['false_comments_per_clean_pr']:12.2f} {v['posted']:7d}")
    common.RESULTS.mkdir(exist_ok=True)
    (common.RESULTS / f"policies-{run}.json").write_text(json.dumps(rows, indent=1))
    # Held-out comparison: thresholds were chosen on half 0; report half 1 only.
    held = evaluate(run, 0.85, extra={"v0.5": v05(0.85)}, part=1)
    held = {"v0.4": held["pipeline"], "v0.5": held["v0.5"], "split": "sha1(id) % 2 == 1", "threshold": 0.85}
    (common.RESULTS / f"policy-holdout-{run}.json").write_text(json.dumps(held, indent=1))
    print(f"\nheld-out half: v0.4 {held['v0.4']}\n               v0.5 {held['v0.5']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
