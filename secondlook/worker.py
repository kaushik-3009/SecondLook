"""Worker process: claims jobs from the Postgres queue and runs them.

Job kinds:
  review    - check out PR at the exact SHA, run the pipeline, post comments
  feedback  - poll reactions on our comments + detect changed lines (GitHub has
              no webhook for reactions, so this is a periodic sweep)
"""
from __future__ import annotations

import logging
import os
import signal
import threading
import time
import traceback
from datetime import datetime, timezone

from . import checkout, db, poster, queue
from . import repo_config as rc
from .config import get_settings
from .github.client import GitHub, GitHubError
from .llm import LLM, Ledger
from .pipeline.review import Cancelled, run_review
from .pipeline.types import ReviewInputs, ReviewOptions
from .sandbox import Sandbox

log = logging.getLogger(__name__)
_stop = threading.Event()


class Stale(Exception):
    pass


# ---------------------------------------------------------------- review
def handle_review(job: queue.Job) -> None:
    s = get_settings()
    p = job.payload
    repo, number, review_id, inst = p["repo"], p["pr"], p["review_id"], p["installation_id"]
    gh = GitHub(inst)

    def check_cancelled() -> None:
        if queue.is_cancelled(job.id) or _stop.is_set():
            raise Cancelled()

    pr = gh.pull(repo, number)
    head_sha, base_ref_sha = pr["head"]["sha"], pr["base"]["sha"]
    if p.get("head_sha") and p["head_sha"] != head_sha:
        # A newer push exists; its own webhook will (or did) enqueue a review.
        _finish_review(review_id, "cancelled", "stale_sha")
        return
    if pr["state"] != "open":
        _finish_review(review_id, "skipped", "pr_not_open")
        return
    db.execute("UPDATE reviews SET status='running', started_at=now(), head_sha=%s, base_sha=%s WHERE id=%s",
               (head_sha, base_ref_sha, review_id))

    cfg = rc.parse(load_config_text(gh, repo, base_ref_sha))
    db.execute("UPDATE reviews SET config=%s WHERE id=%s", (db.json(cfg.to_dict()), review_id))
    if not cfg.enabled:
        return _finish_review(review_id, "skipped", "disabled_by_config")
    if cfg.skip_drafts and pr.get("draft") and p.get("trigger") != "manual":
        return _finish_review(review_id, "skipped", "draft")
    if (pr.get("user") or {}).get("login") in cfg.skip_authors:
        return _finish_review(review_id, "skipped", "author_skipped")
    budget = float(os.environ.get("INSTALLATION_MONTHLY_BUDGET_USD", "0") or 0)
    if budget > 0:
        spent = db.fetchone(
            "SELECT coalesce(sum(cost_usd), 0) AS s FROM reviews WHERE installation_id=%s "
            "AND queued_at >= date_trunc('month', now())", (inst,))["s"]
        if float(spent) >= budget:
            log.warning("installation %s over monthly budget ($%.2f >= $%.2f)", inst, spent, budget)
            return _finish_review(review_id, "skipped", "budget_exceeded")

    check_run_id = None
    if os.environ.get("SECONDLOOK_CHECK_RUNS", "1") == "1":
        try:
            check_run_id = gh.create_check_run(repo, head_sha, status="in_progress",
                                               output={"title": "Reviewing", "summary": "Second Look is reviewing this PR."})["id"]
        except GitHubError as e:
            log.info("check runs unavailable: %s", e)

    url = gh.clone_url(repo)
    token = getattr(gh, "git_token", lambda: None)()
    work = os.path.join(s.workdir, f"review-{review_id}")
    mirror = checkout.mirror(s.workdir, repo, url, [head_sha, base_ref_sha], token=token)
    head_dir = checkout.worktree(mirror, head_sha, os.path.join(work, "head"))
    base_dir, diff_text = None, None
    try:
        merge_base = checkout._git("-C", mirror, "merge-base", head_sha, base_ref_sha).strip()
        base_dir = checkout.worktree(mirror, merge_base, os.path.join(work, "base"))
        # Same three-dot semantics as GitHub's PR diff, but no size limit (the
        # API refuses diffs of very large PRs) and no extra API call.
        diff_text = checkout._git("-C", mirror, "diff", "--no-color", "--no-ext-diff", "--no-renames",
                                  "--src-prefix=a/", "--dst-prefix=b/", merge_base, head_sha)
    except Exception as e:
        log.warning("no base checkout: %s", e)
    if diff_text is None:
        diff_text = gh.pull_diff(repo, number)
    check_cancelled()

    sandbox = Sandbox(s.sandbox_backend, timeout=cfg.sandbox.timeout or s.sandbox_timeout,
                      memory=s.sandbox_memory, cpus=s.sandbox_cpus) if cfg.sandbox.enabled else None
    if sandbox and not sandbox.available():
        log.warning("sandbox backend %s unavailable; verification falls back to skeptic review", s.sandbox_backend)
        sandbox = None
    llm = LLM(s.model, effort=s.effort)
    judge = LLM(s.verify_model, effort=s.effort) if s.verify_model != s.model else llm
    ledger = Ledger()
    hb = _Heartbeat(job.id)
    hb.start()
    try:
        result = run_review(
            ReviewInputs(repo=repo, title=pr.get("title", ""), body=pr.get("body") or "", diff=diff_text,
                         head_dir=head_dir, base_dir=base_dir, head_sha=head_sha),
            cfg, llm, sandbox, ReviewOptions(), judge_llm=judge, check_cancelled=check_cancelled, ledger=ledger,
        )
    finally:
        hb.stop()
        _record_llm_calls(review_id, ledger)
        import shutil
        shutil.rmtree(work, ignore_errors=True)

    # Last line of defence against posting on a stale SHA.
    check_cancelled()
    if gh.pull(repo, number)["head"]["sha"] != head_sha:
        _finish_review(review_id, "cancelled", "stale_sha_before_post")
        return

    finding_ids = _store_findings(review_id, result)
    n_confirmed = sum(1 for c in result.posted if c.tier == "confirmed")
    summary = _summary(result, cfg)

    def lines_changed(row) -> bool | None:
        try:
            checkout.mirror(s.workdir, repo, url, [row["commit_sha"], head_sha], token=token)
            changed = checkout.changed_lines_between(mirror, row["commit_sha"], head_sha, row["path"])
            return any(abs(l - row["line"]) <= 2 for l in changed)
        except Exception as e:
            log.warning("lines_changed failed: %s", e)
            return None

    out = poster.post(gh, repo=repo, pr=number, head_sha=head_sha, review_id=review_id, installation_id=inst,
                      findings=result.posted, finding_ids=finding_ids, summary=summary,
                      lines_changed_fn=lines_changed, app_slug=s.app_slug)
    if check_run_id:
        try:
            gh.update_check_run(repo, check_run_id, status="completed", conclusion="neutral" if result.posted else "success",
                                output={"title": f"{len(result.posted)} issue(s) found" if result.posted else "No issues found",
                                        "summary": summary})
        except GitHubError as e:
            log.warning("check run update failed: %s", e)

    received = db.fetchone("SELECT queued_at FROM reviews WHERE id=%s", (review_id,))["queued_at"]
    latency_ms = int((datetime.now(timezone.utc) - received).total_seconds() * 1000)
    db.execute(
        """UPDATE reviews SET status='completed', finished_at=now(), latency_ms=%s, input_tokens=%s, output_tokens=%s,
               cost_usd=%s, sandbox_seconds=%s, n_candidates=%s, n_confirmed=%s, n_posted=%s, github_review_id=%s,
               status_reason=%s WHERE id=%s""",
        (latency_ms, ledger.input_tokens, ledger.output_tokens, ledger.cost, result.sandbox_seconds,
         len(result.candidates), n_confirmed, len(result.posted), out.review_id,
         f"created={out.created} updated={out.updated} reposted={out.reposted} resolved={out.resolved}", review_id),
    )


def load_config_text(gh, repo: str, base_sha: str) -> str | None:
    """Repo config from the PR's base commit; otherwise the installation-wide
    default in `<owner>/.github/.secondlook.yml` (GitHub's community-health
    convention), so an org can set policy once for all repos."""
    text = gh.file_content(repo, ".secondlook.yml", base_sha)
    if text is not None:
        return text
    owner = repo.split("/")[0]
    try:
        return gh.file_content(f"{owner}/.github", ".secondlook.yml", "HEAD")
    except GitHubError:
        return None


def _summary(result, cfg) -> str:
    n = len(result.posted)
    conf = sum(1 for c in result.posted if c.tier == "confirmed")
    lines = [f"**Second Look** reviewed this PR: {n} issue(s) worth a look"
             + (f", {conf} confirmed by running a test in a sandbox." if conf else ".")]
    dropped = sum(1 for c in result.candidates if c.dropped_reason)
    if dropped:
        lines.append(f"<sub>{dropped} other suspicion(s) were checked and discarded (refuted by execution, "
                     f"below threshold, or duplicates).</sub>")
    if cfg.errors:
        lines.append("\n`.secondlook.yml` problems: " + "; ".join(cfg.errors))
    return "\n".join(lines)


def _store_findings(review_id: int, result) -> dict[str, int]:
    ids = {}
    posted = {id(c) for c in result.posted}
    with db.tx() as c:
        for f in result.candidates:
            row = c.execute(
                """INSERT INTO findings (review_id, fingerprint, path, line, end_line, severity, category, title, body,
                       scenario, llm_confidence, tier, score, verification, suggestion, posted, dropped_reason)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
                (review_id, f.fingerprint or "-", f.path, f.line, f.end_line, f.severity, f.category, f.title,
                 f.explanation, f.failing_scenario, f.confidence, f.tier, f.score, db.json(f.verification),
                 f.fix.replacement if f.fix else None, id(f) in posted, f.dropped_reason),
            ).fetchone()
            if id(f) in posted:
                ids[f.fingerprint] = row["id"]
    return ids


def _record_llm_calls(review_id: int, ledger: Ledger) -> None:
    with db.tx() as c:
        for u in ledger.calls:
            c.execute(
                """INSERT INTO llm_calls (review_id, stage, model, input_tokens, output_tokens, cache_read_tokens,
                       cache_write_tokens, cost_usd, latency_ms) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (review_id, u.stage, u.model, u.input_tokens, u.output_tokens, u.cache_read_tokens,
                 u.cache_write_tokens, u.cost, u.latency_ms))


def _finish_review(review_id: int, status: str, reason: str) -> None:
    db.execute("UPDATE reviews SET status=%s, status_reason=%s, finished_at=now() WHERE id=%s AND status IN ('queued','running')",
               (status, reason, review_id))


# ---------------------------------------------------------------- feedback
def handle_feedback(job: queue.Job) -> None:
    """Sweep reactions for our comments on recently active PRs."""
    p = job.payload
    params: list = []
    where = "c.updated_at > now() - interval '30 days'"
    if p.get("repo"):
        where += " AND c.repo_full_name=%s AND c.pr_number=%s"
        params += [p["repo"], p["pr"]]
    rows = db.fetchall(f"SELECT c.* FROM comments c WHERE {where} AND c.github_comment_id IS NOT NULL", params)
    s = get_settings()
    me = f"{s.app_slug}[bot]"
    clients: dict[int, GitHub] = {}
    for row in rows:
        gh = clients.setdefault(row["installation_id"], GitHub(row["installation_id"]))
        try:
            reactions = gh.comment_reactions(row["repo_full_name"], row["github_comment_id"])
        except GitHubError as e:
            if e.status == 404:
                db.execute("UPDATE comments SET status='deleted' WHERE id=%s", (row["id"],))
                db.execute("INSERT INTO feedback(comment_id, kind) VALUES (%s,'deleted') ON CONFLICT DO NOTHING", (row["id"],))
                continue
            raise
        for r in reactions:
            actor = (r.get("user") or {}).get("login", "")
            if actor == me:
                continue
            kind = {"+1": "thumbs_up", "-1": "thumbs_down"}.get(r.get("content"))
            if kind:
                db.execute("INSERT INTO feedback(comment_id, kind, actor) VALUES (%s,%s,%s) ON CONFLICT DO NOTHING",
                           (row["id"], kind, actor))
    if p.get("final") and p.get("repo"):
        _final_lines_changed(p, rows, clients)


def _final_lines_changed(p, rows, clients) -> None:
    """On PR close: did the author change the flagged lines before merging?"""
    s = get_settings()
    open_rows = [r for r in rows if r["lines_changed"] is None]
    if not open_rows:
        return
    gh = clients.get(open_rows[0]["installation_id"]) or GitHub(open_rows[0]["installation_id"])
    pr = gh.pull(p["repo"], p["pr"])
    head = pr["head"]["sha"]
    mirror = checkout.mirror(s.workdir, p["repo"], gh.clone_url(p["repo"]), [head] + [r["commit_sha"] for r in open_rows],
                             token=getattr(gh, "git_token", lambda: None)())
    for r in open_rows:
        changed = checkout.changed_lines_between(mirror, r["commit_sha"], head, r["path"])
        hit = any(abs(l - r["line"]) <= 2 for l in changed)
        db.execute("UPDATE comments SET lines_changed=%s WHERE id=%s", (hit, r["id"]))
        if hit:
            db.execute("INSERT INTO feedback(comment_id, kind, actor, value) VALUES (%s,'lines_changed','',%s) "
                       "ON CONFLICT DO NOTHING", (r["id"], head))


HANDLERS = {"review": handle_review, "feedback": handle_feedback}


# ---------------------------------------------------------------- loop
class _Heartbeat(threading.Thread):
    def __init__(self, job_id: int, every: float = 30):
        super().__init__(daemon=True)
        self.job_id, self.every, self._ev = job_id, every, threading.Event()

    def run(self) -> None:
        while not self._ev.wait(self.every):
            try:
                queue.heartbeat(self.job_id)
            except Exception:  # noqa: BLE001
                log.exception("heartbeat failed")

    def stop(self) -> None:
        self._ev.set()


def run_job(job: queue.Job) -> None:
    handler = HANDLERS.get(job.kind)
    if handler is None:
        queue.fail(job, f"unknown job kind {job.kind}", retryable=False)
        return
    t0 = time.monotonic()
    try:
        handler(job)
        queue.complete(job.id)
        log.info("job %s %s done in %.1fs", job.id, job.kind, time.monotonic() - t0)
    except Cancelled:
        log.info("job %s cancelled (superseded)", job.id)
        if job.kind == "review":
            _finish_review(job.payload["review_id"], "cancelled", "superseded")
    except GitHubError as e:
        retryable = e.status in (403, 429) or e.status >= 500
        st = queue.fail(job, str(e), retryable=retryable, retry_after=e.retry_after)
        if st == "failed" and job.kind == "review":
            _fail_review(job, str(e))
    except Exception as e:  # noqa: BLE001
        st = queue.fail(job, f"{type(e).__name__}: {e}\n{traceback.format_exc()[-2000:]}")
        log.exception("job %s failed (%s)", job.id, st)
        if st == "failed" and job.kind == "review":
            _fail_review(job, str(e))


def _fail_review(job, err: str) -> None:
    db.execute("UPDATE reviews SET status='failed', error=%s, finished_at=now() WHERE id=%s",
               (err[:2000], job.payload["review_id"]))


def scheduler_tick() -> None:
    hour = datetime.now(timezone.utc).strftime("%Y%m%d%H")
    queue.enqueue("feedback", {}, dedup_key=f"feedback-sweep:{hour}", priority=300)
    db.execute("DELETE FROM webhook_deliveries WHERE received_at < now() - interval '30 days'")


def main(concurrency: int | None = None) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    db.migrate()
    n = concurrency or get_settings().worker_concurrency
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: _stop.set())

    def loop(i: int) -> None:
        while not _stop.is_set():
            try:
                job = queue.claim()
            except Exception:  # noqa: BLE001 - db blip
                log.exception("claim failed")
                _stop.wait(5)
                continue
            if job is None:
                _stop.wait(2)
                continue
            if job.attempts > job.max_attempts:
                queue.fail(job, "exceeded max attempts (lease expired repeatedly)", retryable=False)
                continue
            run_job(job)

    threads = [threading.Thread(target=loop, args=(i,), daemon=True) for i in range(n)]
    for t in threads:
        t.start()
    log.info("worker started with %d threads", n)
    while not _stop.wait(60):
        try:
            scheduler_tick()
        except Exception:  # noqa: BLE001
            log.exception("scheduler tick failed")
    for t in threads:
        t.join(timeout=30)
