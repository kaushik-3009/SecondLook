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
    return 0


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
    from .llm import LLM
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
    llm = LLM(args.model or s.model, effort=s.effort)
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
