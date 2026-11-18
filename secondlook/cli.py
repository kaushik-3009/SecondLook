"""`secondlook` command line.

  secondlook web                 # HTTP service (webhooks + dashboard)
  secondlook worker              # job workers
  secondlook migrate             # apply DB migrations
  secondlook review-local DIR    # review the diff between two refs of a local repo (dry run, prints comments)
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import subprocess
import sys
import tempfile


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="secondlook")
    sub = ap.add_subparsers(dest="cmd", required=True)
    w = sub.add_parser("web")
    w.add_argument("--host", default="0.0.0.0")
    w.add_argument("--port", type=int, default=int(os.environ.get("PORT", 8080)))
    k = sub.add_parser("worker")
    k.add_argument("--concurrency", type=int)
    sub.add_parser("migrate")
    sub.add_parser("action", help="review the current pull request inside a GitHub Actions run")
    sm = sub.add_parser("llm-smoke", help="quick check that a model works: JSON round-trip + stage-1 on the demo bug")
    sm.add_argument("models", nargs="+")
    e = sub.add_parser("export-feedback", help="dump posted comments + live feedback as JSONL (live precision proxy)")
    e.add_argument("--days", type=int, default=90)
    e.add_argument("--out", default="-")
    r = sub.add_parser("review-local", help="dry-run review of base..head in a local git repo")
    r.add_argument("repo_dir")
    r.add_argument("--base", default="HEAD~1")
    r.add_argument("--head", default="HEAD")
    r.add_argument("--no-verify", action="store_true")
    r.add_argument("--model")
    r.add_argument("--sandbox", default=os.environ.get("SANDBOX_BACKEND", "docker"))
    r.add_argument("--json", action="store_true")
    sc = sub.add_parser("suggest-config", help="draft the .secondlook.yml sandbox section from docker-compose.yml")
    sc.add_argument("repo_dir", nargs="?", default=".")
    sc.add_argument("--write", action="store_true", help="write .secondlook.yml (only if it doesn't exist)")
    args = ap.parse_args(argv)

    if args.cmd == "web":
        import uvicorn

        uvicorn.run("secondlook.app:app", host=args.host, port=args.port, proxy_headers=True, forwarded_allow_ips="*")
    elif args.cmd == "worker":
        from .worker import main as worker_main

        worker_main(args.concurrency)
    elif args.cmd == "migrate":
        logging.basicConfig(level=logging.INFO)
        from . import db

        print("applied:", db.migrate() or "nothing")
    elif args.cmd == "review-local":
        return review_local(args)
    elif args.cmd == "export-feedback":
        return export_feedback(args)
    elif args.cmd == "action":
        from .action_mode import main as action_main

        return action_main()
    elif args.cmd == "llm-smoke":
        return llm_smoke(args.models)
    elif args.cmd == "suggest-config":
        return suggest_config_cmd(args)
    return 0


def suggest_config_cmd(args) -> int:
    from .suggest_config import suggest

    res = suggest(args.repo_dir)
    for n in res["notes"]:
        print(f"# note: {n}", file=sys.stderr)
    if not res["yaml"]:
        print("Nothing to suggest: no docker-compose services with an image, and Python dependencies are "
              "where the default setup finds them.", file=sys.stderr)
        return 1
    target = os.path.join(args.repo_dir, ".secondlook.yml")
    if args.write:
        if os.path.exists(target):
            print(f"{target} already exists; not overwriting. Suggested section:\n", file=sys.stderr)
            print(res["yaml"])
            return 1
        with open(target, "w") as f:
            f.write(res["yaml"])
        print(f"wrote {target}", file=sys.stderr)
        return 0
    print(res["yaml"])
    return 0


DEMO_DIFF = """diff --git a/mylib/seq.py b/mylib/seq.py
--- a/mylib/seq.py
+++ b/mylib/seq.py
@@ -1,11 +1,12 @@
 \"\"\"Small sequence helpers.\"\"\"


 def last_n(items, n):
     \"\"\"Return the last n items of a list (all of them if n > len(items)).\"\"\"
     if n <= 0:
         return []
-    return items[-n:]
+    start = len(items) - n + 1
+    return items[max(start, 0):]


 def chunked(items, size):
"""


def llm_smoke(models: list[str]) -> int:
    """For each model: (1) a trivial structured-output call, (2) the real stage-1
    prompt on the demo PR, which has one off-by-one bug at mylib/seq.py:9."""
    import time

    from . import repo_config as rc
    from .context import ReviewContext
    from .diff import parse
    from .llm import Ledger, make_llm
    from .pipeline import candidates as stage1

    ok_all = True
    for model in models:
        print(f"== {model}")
        llm = make_llm(model, effort="medium")
        ledger = Ledger()
        try:
            t0 = time.monotonic()
            out = llm.json_call(stage="smoke", system="Answer with JSON only.",
                                user="What is 17 * 3? Also name the language of `fmt.Println`.",
                                schema={"type": "object", "additionalProperties": False, "required": ["product", "language"],
                                        "properties": {"product": {"type": "integer"}, "language": {"type": "string"}}},
                                ledger=ledger, max_tokens=2000)
            print(f"  json round-trip: {out}  ({time.monotonic() - t0:.1f}s)  {'OK' if out.get('product') == 51 else 'WRONG'}")
            t0 = time.monotonic()
            ctx = ReviewContext(repo="demo/mylib", title="Avoid negative slicing", body="", files=parse(DEMO_DIFF))
            cands = stage1.propose(llm, ctx, ledger)
            hit = any(c.path == "mylib/seq.py" and 8 <= c.line <= 10 for c in cands)
            print(f"  stage 1: {len(cands)} candidate(s) in {time.monotonic() - t0:.1f}s; found the off-by-one: {'YES' if hit else 'NO'}")
            for c in cands:
                print(f"    - {c.path}:{c.line} [{c.severity}, conf {c.confidence:.2f}] {c.title}")
            served = sorted({u.provider for u in ledger.calls if u.provider})
            print(f"  tokens in/out: {ledger.input_tokens}/{ledger.output_tokens}, cost ${ledger.cost:.4f}"
                  + (f", served by: {', '.join(served)}" if served else ""))
            ok_all &= hit
        except Exception as ex:  # noqa: BLE001
            ok_all = False
            print(f"  FAILED: {type(ex).__name__}: {ex}")
    return 0 if ok_all else 1


def export_feedback(args) -> int:
    """One row per inline comment thread with its finding and every feedback
    signal. `useful` is the live label used next to benchmark precision:
    True if 👍 > 👎 or the author changed the flagged lines, False if 👎 > 👍,
    None when there is no signal."""
    from . import db

    rows = db.fetchall(
        """
        SELECT c.repo_full_name, c.pr_number, c.path, c.line, c.status, c.lines_changed, c.created_at,
               f.title, f.severity, f.category, f.tier, f.score,
               count(fb.*) FILTER (WHERE fb.kind='thumbs_up') AS up,
               count(fb.*) FILTER (WHERE fb.kind='thumbs_down') AS down
        FROM comments c
        LEFT JOIN findings f ON f.id = c.finding_id
        LEFT JOIN feedback fb ON fb.comment_id = c.id
        WHERE c.created_at > now() - make_interval(days => %s)
        GROUP BY c.id, f.id ORDER BY c.id
        """, (args.days,))
    out = sys.stdout if args.out == "-" else open(args.out, "w")
    for r in rows:
        useful = True if (r["up"] > r["down"] or r["lines_changed"]) else False if r["down"] > r["up"] else None
        out.write(json.dumps({**r, "useful": useful}, default=str) + "\n")
    if out is not sys.stdout:
        out.close()
    labeled = [r for r in rows if (r["up"] or r["down"] or r["lines_changed"] is not None)]
    print(f"{len(rows)} comments, {len(labeled)} with a feedback signal", file=sys.stderr)
    return 0


def review_local(args) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    from . import checkout, poster
    from . import repo_config as rc
    from .config import get_settings
    from .llm import make_llm
    from .pipeline.review import run_review
    from .pipeline.types import ReviewInputs, ReviewOptions
    from .sandbox import Sandbox

    s = get_settings()
    repo = os.path.abspath(args.repo_dir)
    git = lambda *a: subprocess.run(["git", "-C", repo, *a], capture_output=True, text=True, check=True).stdout
    head, base = git("rev-parse", args.head).strip(), git("rev-parse", args.base).strip()
    diff = git("diff", f"{base}...{head}")
    cfg_text = None
    try:
        cfg_text = git("show", f"{base}:.secondlook.yml")
    except subprocess.CalledProcessError:
        pass
    cfg = rc.parse(cfg_text)
    tmp = tempfile.mkdtemp(prefix="sl-local-")
    head_dir = checkout.worktree(repo, head, os.path.join(tmp, "head"))
    base_dir = checkout.worktree(repo, git("merge-base", base, head).strip(), os.path.join(tmp, "base"))
    sandbox = Sandbox(args.sandbox, timeout=s.sandbox_timeout)
    if not sandbox.available():
        print(f"sandbox {args.sandbox} unavailable; continuing without execution", file=sys.stderr)
        sandbox = None
    llm = make_llm(args.model or s.model, effort=s.effort)
    title = git("log", "-1", "--format=%s", head).strip()
    res = run_review(ReviewInputs(repo=os.path.basename(repo), title=title, body="", diff=diff, head_dir=head_dir,
                                  base_dir=base_dir, head_sha=head), cfg, llm, sandbox,
                     ReviewOptions(verify=not args.no_verify))
    if args.json:
        print(json.dumps({"posted": [c.to_dict() for c in res.posted], "candidates": [c.to_dict() for c in res.candidates],
                          "usage": res.usage, "timings": res.timings}, indent=1, default=str))
        return 0
    for c in res.candidates:
        mark = "POST" if c in res.posted else f"drop:{c.dropped_reason}"
        print(f"[{mark}] [{c.tier}] {c.path}:{c.line} {c.severity} {c.title}")
    for c in res.posted:
        print("\n" + "=" * 70 + f"\n{c.path}:{c.comment_line}\n" + poster.format_comment(c))
    print(f"\nusage: {res.usage}\ntimings: {res.timings}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
