"""Replay a run's stored tests to measure new kinds of evidence, without any model call.

    python -m bench.evidence --run glm [--jobs 3] [--only coverage,fixes,existing] [--sample N]

For every pull request of the run it rebuilds the head and base trees and:

  coverage  reruns each test that *refuted* a suspicion (it passed) with coverage on, and
            records whether it executed the flagged lines. Suspicions whose test never
            reached the code are the ones the coverage gate stops dropping.
  fixes     applies each confirmed bug's suggested fix and reruns the test that proved it.
  existing  runs the project's own nearby tests on head and base (secondlook.pipeline.existing_tests).

Writes bench/results/evidence-<run>.json. Everything runs in the sandbox, offline.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from secondlook import coverage, diff as diffmod
from secondlook import repo_config as rc
from secondlook.llm import Ledger
from secondlook.pipeline import existing_tests
from secondlook.pipeline.verify import Verifier, classify
from secondlook.sandbox import Sandbox

from . import common
from .score import matches


def _verifier(sandbox, repo: str) -> Verifier:
    return Verifier(None, sandbox, Ledger(), sandbox_cfg=rc.RepoConfig().sandbox,
                    setup_env={"SL_GO_MODULE": f"github.com/{repo}"})


def _apply_fix(src: str, fix: dict) -> str | None:
    lines = src.split("\n")
    s, e = fix.get("start_line", 0), fix.get("end_line", 0)
    if not (1 <= s <= e <= len(lines)) or not fix.get("replacement", "").strip():
        return None
    return "\n".join(lines[: s - 1] + fix["replacement"].rstrip("\n").split("\n") + lines[e:])


def one(inst: dict, pred: dict, sandbox: Sandbox, only: set[str]) -> dict:
    out = {"id": inst["id"], "kind": inst["kind"], "language": inst["language"], "coverage": [], "fixes": [],
           "existing": [], "error": None}
    gt = inst.get("ground_truth") or []
    work = tempfile.mkdtemp(prefix="sl-evidence-", dir=str(common.cache_root() / "bench-work"))
    try:
        head, base = common.materialize(inst, work)
        base = common.make_base(head, base, inst["diff"])
        v = _verifier(sandbox, inst["repo"])
        for c in pred.get("candidates", []):
            ver = c.get("verification") or {}
            atts = ver.get("attempts") or []
            if not atts:
                continue
            last = atts[-1]
            lang = ver.get("language")
            t = {"test_path": last["test_path"], "test_code": last["test_code"], "command": last["command"]}
            if not (t["test_path"] and t["command"]) or lang not in ("python", "go", "javascript", "typescript", "java"):
                continue
            hit = inst["kind"] == "bug" and matches(c, gt)
            if "coverage" in only and ver.get("outcome") == "refuted":
                v.prepare(head, base, lang)
                r = v._run(head, lang, t, cover=c["path"])
                out["coverage"].append({
                    "path": c["path"], "line": c["line"], "title": c["title"], "confidence": c["confidence"],
                    "hit": hit, "class": classify(lang, r), "supported": coverage.supported(lang, t["command"], c["path"]),
                    "reached": coverage.reached(r.coverage, c["line"], c.get("end_line") or c["line"])})
            if "fixes" in only and ver.get("outcome") == "confirmed" and c.get("fix"):
                src = (Path(head) / c["path"]).read_text(errors="replace") if (Path(head) / c["path"]).is_file() else None
                patched = _apply_fix(src, c["fix"]) if src is not None else None
                if patched is None:
                    out["fixes"].append({"path": c["path"], "hit": hit, "result": "not_applicable", "posted": c in pred.get("posted", [])})
                    continue
                v.prepare(head, base, lang)
                r = v._run(head, lang, t, extra_files={c["path"]: patched})
                k = classify(lang, r)
                out["fixes"].append({"path": c["path"], "title": c["title"], "hit": hit,
                                     "result": {"pass": "passed", "fail": "failed"}.get(k, "unknown"),
                                     "posted": any(p["path"] == c["path"] and p["line"] == c["line"] for p in pred.get("posted", []))})
        if "existing" in only:
            found = existing_tests.regressions(v, diffmod.parse(inst["diff"]), head, base)
            for c in found:
                d = {"path": c.path, "line": c.line, "end_line": c.end_line}
                out["existing"].append({"path": c.path, "line": c.line, "failed": c.verification["existing_tests"]["failed"],
                                        "hit": inst["kind"] == "bug" and matches(d, gt, tol=10 ** 6)})
    except Exception as e:  # noqa: BLE001
        out["error"] = f"{type(e).__name__}: {e}"
    finally:
        import shutil
        shutil.rmtree(work, ignore_errors=True)
    return out


def summarize(rows: list[dict]) -> dict:
    cov = [c for r in rows for c in r["coverage"] if c["class"] == "pass"]
    known = [c for c in cov if c["reached"] is not None]
    missed = [c for c in known if c["reached"] is False]
    reached = [c for c in known if c["reached"] is True]
    rate = lambda xs: (sum(1 for x in xs if x["hit"]) / len(xs)) if xs else None  # noqa: E731
    fx = [f for r in rows for f in r["fixes"]]
    bug = [r for r in rows if r["kind"] == "bug"]
    clean = [r for r in rows if r["kind"] == "clean"]
    return {
        "prs": len(rows), "errors": sum(1 for r in rows if r["error"]),
        "refuted_rerun_passed": len(cov), "coverage_known": len(known),
        "refuted_missed_code": len(missed), "refuted_reached_code": len(reached),
        "hit_rate_missed": rate(missed), "hit_rate_reached": rate(reached),
        "missed_hits": sum(1 for c in missed if c["hit"]),
        "missed_hits_high_conf": sum(1 for c in missed if c["hit"] and c["confidence"] >= 0.85),
        "missed_nonhits_high_conf": sum(1 for c in missed if not c["hit"] and c["confidence"] >= 0.85),
        "fixes_checked": len([f for f in fx if f["result"] in ("passed", "failed")]),
        "fixes_passed": sum(1 for f in fx if f["result"] == "passed"),
        "fixes_failed": sum(1 for f in fx if f["result"] == "failed"),
        "fixes_unknown": sum(1 for f in fx if f["result"] in ("unknown", "not_applicable")),
        "existing_bug_prs_flagged": sum(1 for r in bug if r["existing"]),
        "existing_bug_prs_hit": sum(1 for r in bug if any(e["hit"] for e in r["existing"])),
        "existing_clean_prs_flagged": sum(1 for r in clean if r["existing"]),
        "bug_prs": len(bug), "clean_prs": len(clean),
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--run", default="glm")
    ap.add_argument("--jobs", type=int, default=3)
    ap.add_argument("--only", default="coverage,fixes,existing")
    ap.add_argument("--sample", type=int, default=0)
    ap.add_argument("--sandbox", default=os.environ.get("SANDBOX_BACKEND", "docker"))
    args = ap.parse_args(argv)
    only = set(args.only.split(","))
    os.environ.setdefault("SECONDLOOK_ENV_CACHE", str(common.cache_root() / "envcache"))
    (common.cache_root() / "bench-work").mkdir(parents=True, exist_ok=True)
    preds = {r["id"]: r for r in common.read_jsonl(common.RUNS / args.run / "predictions.jsonl")}
    insts = [i for i in common.load_instances(common.run_dataset(args.run)) if i["id"] in preds]
    if only <= {"coverage", "fixes"}:
        # Only pull requests that have something to replay.
        def wanted(p):
            for c in p.get("candidates", []):
                o = (c.get("verification") or {}).get("outcome")
                if ("coverage" in only and o == "refuted") or ("fixes" in only and o == "confirmed" and c.get("fix")):
                    return True
            return False
        insts = [i for i in insts if wanted(preds[i["id"]])]
    if args.sample:
        insts = random.Random(7).sample(insts, min(args.sample, len(insts)))
    sandbox = Sandbox(args.sandbox, timeout=180)
    # Resumable: finished pull requests are appended to a progress file as they complete.
    progress = common.RUNS / args.run / f"evidence-progress-{'-'.join(sorted(only))}.jsonl"
    rows = [r for r in common.read_jsonl(progress) if not r.get("error")]
    done = {r["id"] for r in rows}
    todo = [i for i in insts if i["id"] not in done]
    with ThreadPoolExecutor(max_workers=args.jobs) as ex, open(progress, "a") as fh:
        futs = {ex.submit(one, i, preds[i["id"]], sandbox, only): i["id"] for i in todo}
        for n, f in enumerate(as_completed(futs), 1):
            r = f.result()
            fh.write(json.dumps(r) + "\n")
            fh.flush()
            if not r.get("error"):
                rows.append(r)
            print(f"{n}/{len(todo)} {r['id']} {r.get('error') or ''}", file=sys.stderr, flush=True)
    rows = [r for r in rows if r["id"] in {i["id"] for i in insts}]
    rows.sort(key=lambda r: r["id"])
    summary = summarize(rows)
    out = common.RESULTS / f"evidence-{args.run}.json"
    out.write_text(json.dumps({"run": args.run, "only": sorted(only), "summary": summary, "rows": rows}, indent=1))
    print(json.dumps(summary, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
