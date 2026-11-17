"""GitHub Action mode: review the current pull request from inside a workflow run.

No server, queue or database. The workflow's checkout provides the code, GITHUB_TOKEN
posts the review, and comments are tracked through fingerprint markers in their bodies
(poster.post_stateless), so re-runs on new pushes edit and resolve instead of duplicating.

Inputs arrive as environment variables set by action.yml:
  INPUT_GITHUB_TOKEN, INPUT_MODEL, INPUT_MIN_TIER, INPUT_SEVERITY_THRESHOLD,
  INPUT_MAX_COMMENTS, INPUT_FAIL_ON (none|confirmed|any), INPUT_SANDBOX (docker|none)
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import tempfile

import httpx

from . import checkout, poster
from . import repo_config as rc
from .github.client import GitHub
from .github.ratelimit import MemoryTokenBucket
from .llm import Ledger, make_llm
from .pipeline.review import run_review
from .pipeline.types import ReviewInputs, ReviewOptions
from .sandbox import Sandbox

log = logging.getLogger("secondlook.action")


def _env(name: str, default: str = "") -> str:
    v = os.environ.get(name, "")
    return v if v.strip() else default


def _git(repo: str, *args: str) -> str:
    return checkout._git("-C", repo, *args)


def _has(repo: str, sha: str) -> bool:
    return subprocess.run(["git", "-C", repo, "cat-file", "-e", f"{sha}^{{commit}}"], capture_output=True).returncode == 0


def apply_overrides(cfg: rc.RepoConfig) -> rc.RepoConfig:
    """Action inputs override the repository file, so a workflow can be stricter."""
    if _env("INPUT_MIN_TIER") in rc.TIERS:
        cfg.min_tier = _env("INPUT_MIN_TIER")
    if _env("INPUT_SEVERITY_THRESHOLD") in rc.SEVERITIES:
        cfg.severity_threshold = _env("INPUT_SEVERITY_THRESHOLD")
    if _env("INPUT_MAX_COMMENTS").isdigit():
        cfg.max_comments = int(_env("INPUT_MAX_COMMENTS"))
    return cfg


def write_summary(path: str | None, res, posted_out, model: str, cfg) -> None:
    if not path:
        return
    lines = [f"### Second Look", "",
             f"**{len(res.posted)}** comment(s) posted · "
             f"{sum(1 for c in res.posted if c.tier == 'confirmed')} confirmed by a failing test · "
             f"{len(res.candidates)} suspicion(s) checked · model `{model}` · "
             f"${res.usage.get('cost_usd', 0):.4f} · {res.timings.get('total', 0):.0f}s", ""]
    if res.candidates:
        lines += ["| | Location | Finding | Tier | Outcome |", "|---|---|---|---|---|"]
        for c in res.candidates:
            mark = "posted" if c in res.posted else (c.dropped_reason or "dropped")
            lines.append(f"| {'✅' if c in res.posted else '·'} | `{c.path}:{c.line}` | {c.title.replace('|', '/')} | {c.tier} | {mark} |")
    if posted_out:
        lines += ["", f"Comments: {posted_out.created} new, {posted_out.updated} updated, "
                      f"{posted_out.resolved} resolved, {posted_out.unchanged} unchanged."]
    if cfg.errors:
        lines += ["", "`.secondlook.yml` problems: " + "; ".join(cfg.errors)]
    with open(path, "a") as f:
        f.write("\n".join(lines) + "\n")


def set_outputs(path: str | None, **kv) -> None:
    if path:
        with open(path, "a") as f:
            for k, v in kv.items():
                f.write(f"{k}={v}\n")


def run(event_path: str | None = None, workspace: str | None = None, gh=None, llm=None, sandbox=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    event_path = event_path or _env("GITHUB_EVENT_PATH")
    workspace = os.path.abspath(workspace or _env("GITHUB_WORKSPACE", "."))
    event = json.load(open(event_path)) if event_path and os.path.exists(event_path) else {}
    pr = event.get("pull_request")
    if not pr:
        print("Second Look: not a pull_request event; nothing to review.")
        return 0
    repo = _env("GITHUB_REPOSITORY") or event["repository"]["full_name"]
    number, head, base = pr["number"], pr["head"]["sha"], pr["base"]["sha"]

    cfg_text = None
    try:
        if not _has(workspace, base):
            _git(workspace, "fetch", "-q", "origin", base)
        if not _has(workspace, head):
            _git(workspace, "fetch", "-q", "origin", head)
        cfg_text = _git(workspace, "show", f"{base}:.secondlook.yml")
    except RuntimeError as e:
        if "secondlook.yml" not in str(e):
            print(f"::error::Second Look needs the full history: use actions/checkout with fetch-depth: 0 ({e})")
            return 1
    cfg = apply_overrides(rc.parse(cfg_text))
    if not cfg.enabled:
        print("Second Look is disabled for this repository (.secondlook.yml).")
        return 0
    if cfg.skip_drafts and pr.get("draft"):
        print("Draft pull request: skipped (set skip_drafts: false to review drafts).")
        return 0

    tmp = tempfile.mkdtemp(prefix="secondlook-")
    head_dir = checkout.worktree(workspace, head, os.path.join(tmp, "head"))
    merge_base = _git(workspace, "merge-base", head, base).strip()
    base_dir = checkout.worktree(workspace, merge_base, os.path.join(tmp, "base"))
    diff = checkout.git_diff(workspace, merge_base, head)

    model = _env("INPUT_MODEL", "z-ai/glm-5.3-flash")
    llm = llm or make_llm(model, effort=_env("INPUT_EFFORT", "high"))
    if sandbox is None and _env("INPUT_SANDBOX", "docker") != "none" and cfg.sandbox.enabled:
        sb = Sandbox(_env("INPUT_SANDBOX", "docker"), timeout=cfg.sandbox.timeout)
        sandbox = sb if sb.available() else None
    res = run_review(ReviewInputs(repo=repo, title=pr.get("title", ""), body=pr.get("body") or "", diff=diff,
                                  head_dir=head_dir, base_dir=base_dir, head_sha=head),
                     cfg, llm, sandbox, ReviewOptions(), ledger=Ledger())

    if gh is None:
        api = _env("GITHUB_API_URL", "https://api.github.com")
        gh = GitHub(0, token=_env("INPUT_GITHUB_TOKEN") or _env("GITHUB_TOKEN"),
                    bucket=MemoryTokenBucket(60, 1.0), http=httpx.Client(base_url=api, timeout=60))

    def changed(cm) -> bool:
        line = cm.get("original_line") or cm.get("line")
        sha = cm.get("original_commit_id") or cm.get("commit_id")
        if not (line and sha and _has(workspace, sha)):
            return False
        return any(abs(l - line) <= 2 for l in checkout.changed_lines_between(workspace, sha, head, cm["path"]))

    conf = sum(1 for c in res.posted if c.tier == "confirmed")
    summary = (f"**Second Look** reviewed this pull request: {len(res.posted)} issue(s) worth a look"
               + (f", {conf} confirmed by running a test in a sandbox." if conf else "."))
    out = poster.post_stateless(gh, repo=repo, pr=number, head_sha=head, findings=res.posted, summary=summary,
                                changed_lines_fn=changed)
    write_summary(_env("GITHUB_STEP_SUMMARY") or None, res, out, model, cfg)
    set_outputs(_env("GITHUB_OUTPUT") or None, findings=len(res.posted), confirmed=conf,
                cost_usd=f"{res.usage.get('cost_usd', 0):.6f}")
    print(f"Second Look: {len(res.posted)} posted ({conf} confirmed), {out.created} new, {out.updated} updated, "
          f"{out.resolved} resolved; cost ${res.usage.get('cost_usd', 0):.4f}")
    fail_on = _env("INPUT_FAIL_ON", "none")
    if (fail_on == "confirmed" and conf) or (fail_on == "any" and res.posted):
        print(f"::error::Second Look found {conf if fail_on == 'confirmed' else len(res.posted)} issue(s) (fail-on: {fail_on})")
        return 1
    return 0


def main() -> int:
    return run()


if __name__ == "__main__":
    sys.exit(main())
