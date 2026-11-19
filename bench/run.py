"""Run a reviewer over the benchmark and write predictions.

    python -m bench.run --name full                       # Opus 5.5, verification + repo context
    python -m bench.run --name no-verify --no-verify      # ablation: no sandbox stage
    python -m bench.run --name no-context --no-context    # ablation: diff only
    python -m bench.run --name sonnet --model claude-sonnet-5-5
    python -m bench.run --name heuristic --reviewer heuristic   # trivial non-LLM baseline
    python -m bench.run --name full --replay              # re-run from the committed LLM cache, no API calls

Output: bench/runs/<name>/predictions.jsonl (+ config.json). Resumable: instances
already in predictions.jsonl are skipped unless --force.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import sys
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bench import common  # noqa: E402
from secondlook import diff as diffmod  # noqa: E402
from secondlook import repo_config as rc  # noqa: E402
from secondlook.context import language_of  # noqa: E402
from secondlook.llm import LLM, Ledger, make_llm  # noqa: E402
from secondlook.pipeline.review import run_review  # noqa: E402
from secondlook.pipeline.types import Candidate, ReviewInputs, ReviewOptions  # noqa: E402
from secondlook.sandbox import Sandbox  # noqa: E402

log = logging.getLogger("bench.run")
_write_lock = threading.Lock()


def candidate_record(c: Candidate) -> dict:
    return {
        "path": c.path, "line": c.line, "end_line": c.end_line, "comment_line": c.comment_line,
        "comment_start_line": c.comment_start_line, "severity": c.severity, "category": c.category,
        "title": c.title, "explanation": c.explanation, "failing_scenario": c.failing_scenario,
        "confidence": c.confidence, "tier": c.tier, "score": c.score, "dropped_reason": c.dropped_reason,
        "fingerprint": c.fingerprint, "has_fix": c.fix is not None,
        "fix": {"start_line": c.fix.start_line, "end_line": c.fix.end_line, "replacement": c.fix.replacement} if c.fix else None,
        "verification_outcome": c.verification.get("outcome"),
        "verification": _slim_verification(c.verification),
    }


def _slim_verification(v: dict) -> dict:
    out = {k: v[k] for k in ("outcome", "language", "untestable_reason", "skeptic", "errors", "fix_check",
                             "uncovered_passes", "double_checked", "static", "not_executed_reason") if k in v}
    if "existing_tests" in v:
        out["existing_tests"] = {k: v["existing_tests"][k] for k in ("command", "failed")}
    if "fix_rejected" in v:
        out["fix_rejected"] = v["fix_rejected"][:2000]
    atts = []
    for a in v.get("attempts", []):
        atts.append({
            "test_path": a["test"].get("test_path"), "command": a["test"].get("command"),
            "test_code": a["test"].get("test_code", "")[:6000],
            "head_class": a.get("head_class"), "head_exit": a["head"]["exit_code"],
            "head_tail": a["head"]["output"][-1500:], "base_class": a.get("base_class"),
            "judge": a.get("judge"), "reached": a.get("reached"),
        })
    if atts:
        out["attempts"] = atts
    return out


def heuristic_review(inst: dict) -> dict:
    """Trivial baseline: one comment on the first added line of the largest hunk.
    Measures how much 'recall' the benchmark gives away for free."""
    best = None
    for f in diffmod.parse(inst["diff"]):
        if f.deleted or language_of(f.path) is None or "test" in f.path.lower():
            continue
        for h in f.hunks:
            n = sum(1 for l in h.lines if l[:1] in "+-")
            if best is None or n > best[0]:
                line, cur = h.new_start, h.new_start
                for l in h.lines:
                    if l.startswith("+"):
                        line = cur
                        break
                    if not l.startswith("-"):
                        cur += 1
                best = (n, f.path, line)
    posted = []
    if best:
        posted.append({"path": best[1], "line": best[2], "end_line": best[2], "comment_line": best[2],
                       "severity": "medium", "category": "logic", "title": "Largest change in the PR",
                       "tier": "unverified", "score": 0.1, "dropped_reason": None, "confidence": 0.5,
                       "has_fix": False, "fix": None})
    return {"posted": posted, "candidates": posted, "usage": {"cost_usd": 0.0, "input_tokens": 0, "output_tokens": 0},
            "timings": {"total": 0.0}, "sandbox_seconds": 0.0}


def review_instance(inst: dict, args, llm: LLM | None, judge: LLM | None) -> dict:
    t0 = time.monotonic()
    if args.reviewer == "heuristic":
        rec = heuristic_review(inst)
        rec.update(id=inst["id"], wall_seconds=round(time.monotonic() - t0, 3), error=None)
        return rec
    work = str(common.cache_root() / "bench-work" / args.name / inst["id"])
    try:
        head, base = common.materialize(inst, work)
        sandbox = None
        if not args.no_verify and args.sandbox != "off":
            sandbox = Sandbox(args.sandbox, timeout=args.sandbox_timeout)
        if sandbox:
            # Install deps once on head, then derive base from the prepared tree.
            from secondlook.pipeline.verify import Verifier
            env_cache = str(common.cache_root() / "envcache")
            os.environ.setdefault("SECONDLOOK_ENV_CACHE", env_cache)
            prep = sandbox.prepare(head, inst["language"], env_cache=env_cache,
                                   env={"SL_GO_MODULE": f"github.com/{inst['repo']}"})
            if prep.exit_code != 0:
                log.warning("%s: prepare failed (%s)", inst["id"], prep.output[-300:])
        base = common.make_base(head, base, inst["diff"])
        cfg = rc.RepoConfig(max_comments=args.max_comments, min_tier=args.min_tier,
                            severity_threshold=args.severity_threshold)
        ledger = Ledger()
        res = run_review(
            ReviewInputs(repo=inst["repo"], title=common.neutral_title(inst), body="", diff=inst["diff"],
                         head_dir=head, base_dir=base, head_sha=inst["head_sha"]),
            cfg, llm, sandbox,
            ReviewOptions(verify=not args.no_verify, repo_context=not args.no_context, hunt=getattr(args, "hunt", False), skeptic_for_untestable=getattr(args, "skeptic", False),
                          max_candidates_to_verify=args.max_verify, parallelism=args.verify_parallelism),
            judge_llm=judge, ledger=ledger,
        )
        rec = {
            "id": inst["id"], "posted": [candidate_record(c) for c in res.posted],
            "candidates": [candidate_record(c) for c in res.candidates], "usage": res.usage,
            "timings": res.timings, "sandbox_seconds": res.sandbox_seconds, "context_chars": res.context_chars,
            "wall_seconds": round(time.monotonic() - t0, 2), "error": None,
        }
    except Exception as e:  # noqa: BLE001
        log.error("%s failed: %s", inst["id"], e)
        rec = {"id": inst["id"], "posted": [], "candidates": [], "usage": {}, "timings": {},
               "wall_seconds": round(time.monotonic() - t0, 2),
               "error": f"{type(e).__name__}: {e}", "traceback": traceback.format_exc()[-3000:]}
    finally:
        if not args.keep_work:
            shutil.rmtree(work, ignore_errors=True)
    return rec


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--name", required=True)
    ap.add_argument("--reviewer", choices=["secondlook", "heuristic"], default="secondlook")
    ap.add_argument("--model", default=os.environ.get("SECONDLOOK_MODEL", "claude-opus-5-5"))
    ap.add_argument("--judge-model")
    ap.add_argument("--effort", default="high")
    ap.add_argument("--no-verify", action="store_true")
    ap.add_argument("--no-context", action="store_true")
    ap.add_argument("--hunt", action="store_true", help="enable the second, recall-focused candidate pass")
    ap.add_argument("--skeptic", action="store_true", help="use the skeptic review for suspicions that can't be executed")
    ap.add_argument("--sandbox", default="docker", help="docker | unshare | none | off")
    ap.add_argument("--sandbox-timeout", type=int, default=180)
    ap.add_argument("--max-comments", type=int, default=5)
    ap.add_argument("--max-verify", type=int, default=6)
    ap.add_argument("--verify-parallelism", type=int, default=3)
    ap.add_argument("--min-tier", default="plausible")
    ap.add_argument("--severity-threshold", default="low")
    ap.add_argument("--dataset", choices=sorted(common.DATASETS), default=common.DEFAULT_DATASET)
    ap.add_argument("--ids", nargs="*")
    ap.add_argument("--languages", nargs="*")
    ap.add_argument("--kinds", nargs="*")
    ap.add_argument("--sample", type=int, help="stratified subset size")
    ap.add_argument("--jobs", type=int, default=2)
    ap.add_argument("--replay", action="store_true", help="LLM calls must hit the committed cache")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--keep-work", action="store_true")
    ap.add_argument("--replay-of", help="re-execute committed run NAME with identical settings from the LLM cache")
    args = ap.parse_args(argv)
    if args.replay_of:
        src = json.loads((common.RUNS / args.replay_of / "config.json").read_text())
        for k, v in src.items():
            if k in ("name", "instances", "replay", "replay_of"):
                continue
            setattr(args, k, v)
        if "skeptic" not in src:
            args.skeptic = True  # runs before v0.5.0 always used the skeptic review
        args.ids = src.get("instances")
        args.sample = None
        args.name = args.replay_of + "-replay"
        args.replay = True
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)

    run_dir = common.RUNS / args.name
    run_dir.mkdir(parents=True, exist_ok=True)
    pred_path = run_dir / "predictions.jsonl"
    instances = common.select(common.load_instances(args.dataset), ids=args.ids, languages=args.languages, kinds=args.kinds,
                              sample=args.sample)
    done = set() if args.force else {r["id"] for r in common.read_jsonl(pred_path) if not r.get("error")}
    if args.force and pred_path.exists():
        pred_path.unlink()
    elif pred_path.exists():
        # Drop errored rows so they are retried.
        keep = [r for r in common.read_jsonl(pred_path) if not r.get("error")]
        pred_path.write_text("".join(json.dumps(r) + "\n" for r in keep))
    todo = [i for i in instances if i["id"] not in done]
    cfg = {k: v for k, v in vars(args).items() if k not in ("force", "keep_work", "jobs")}
    cfg["instances"] = [i["id"] for i in instances]
    (run_dir / "config.json").write_text(json.dumps(cfg, indent=1))
    log.info("run %s: %d instances (%d already done)", args.name, len(instances), len(instances) - len(todo))

    llm = judge = None
    if args.reviewer == "secondlook":
        cache_dir = str(common.LLM_CACHE)
        llm = make_llm(args.model, effort=args.effort, cache_dir=cache_dir, replay_only=args.replay)
        judge = make_llm(args.judge_model, effort=args.effort, cache_dir=cache_dir, replay_only=args.replay) \
            if args.judge_model else llm

    total_cost = 0.0
    with ThreadPoolExecutor(max_workers=max(1, args.jobs)) as ex:
        futs = {ex.submit(review_instance, i, args, llm, judge): i for i in todo}
        for n, fut in enumerate(as_completed(futs), 1):
            rec = fut.result()
            total_cost += (rec.get("usage") or {}).get("cost_usd", 0) or 0
            with _write_lock, open(pred_path, "a") as f:
                f.write(json.dumps(rec) + "\n")
            log.info("[%d/%d] %s posted=%d cands=%d cost=$%.3f total=$%.2f %s", n, len(todo), rec["id"],
                     len(rec["posted"]), len(rec["candidates"]), (rec.get("usage") or {}).get("cost_usd", 0) or 0,
                     total_cost, rec.get("error") or "")
    return 0


if __name__ == "__main__":
    sys.exit(main())
