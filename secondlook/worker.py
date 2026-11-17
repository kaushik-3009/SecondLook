"""Worker process: claims jobs from the Postgres queue and runs them.

Job kinds:
  review    - check out PR at the exact SHA, run the pipeline, post comments
  feedback  - poll reactions on our comments + detect changed lines (GitHub has
              no webhook for reactions, so this is a periodic sweep)
"""
from __future__ import annotations

import logging
import os
import shutil
import signal
import threading
import time
import traceback
from datetime import datetime, timezone

from . import billing, checkout, db, poster, queue
from . import repo_config as rc
from .config import get_settings
from .github.client import GitHub, GitHubError
from .llm import Ledger, make_llm
from .pipeline.review import Cancelled, run_review
from .pipeline.types import ReviewInputs, ReviewOptions
from .sandbox import Sandbox

log = logging.getLogger(__name__)
_stop = threading.Event()


class Shutdown(Exception):
    """The worker is stopping (deploy/SIGTERM): give the job back, don't mark anything."""


class Control:
    """Cancellation checkpoint for a running job: superseded, lease lost, or shutting down."""

    def __init__(self, job: queue.Job):
        self.job = job
        self.lost = threading.Event()  # set by the heartbeat when we no longer hold the lease

    def check(self) -> None:
        if _stop.is_set():
            raise Shutdown()
        if self.lost.is_set() or queue.is_cancelled(self.job):
            raise Cancelled()


# ---------------------------------------------------------------- review
def handle_review(job: queue.Job, ctl: Control | None = None) -> None:
    s = get_settings()
    ctl = ctl or Control(job)
    p = job.payload
    repo, number, review_id, inst = p["repo"], p["pr"], p["review_id"], p["installation_id"]
    gh = GitHub(inst)
    check_cancelled = ctl.check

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
    if over_budget(inst):
        return _finish_review(review_id, "skipped", "budget_exceeded")
    private = bool(((pr.get("base") or {}).get("repo") or {}).get("private", True))
    db.execute("UPDATE reviews SET private=%s WHERE id=%s", (private, review_id))
    allowed, why = billing.quota_check(inst, private)
    if not allowed:
        _finish_review(review_id, "skipped", "plan_limit")
        if os.environ.get("SECONDLOOK_CHECK_RUNS", "1") == "1":
            try:
                gh.create_check_run(repo, head_sha, status="completed", conclusion="neutral",
                                    output={"title": "Monthly review limit reached", "summary": why +
                                            ". Upgrade the plan from the Second Look dashboard to keep reviewing."})
            except GitHubError as e:
                log.info("check run unavailable: %s", e)
        return

    check_run_id = _ensure_check_run(gh, repo, head_sha, review_id)
    conclusion: tuple[str, str, str] = ("cancelled", "Review stopped", "The review did not finish (superseded or failed).")
    work = os.path.join(s.workdir, f"review-{review_id}")
    ledger = Ledger()
    try:
        url = gh.clone_url(repo)
        token = getattr(gh, "git_token", lambda: None)()
        mirror = checkout.mirror(s.workdir, repo, url, [head_sha, base_ref_sha], token=token)
        check_cancelled()
        head_dir = checkout.worktree(mirror, head_sha, os.path.join(work, "head"))
        base_dir, diff_text = None, None
        try:
            merge_base = checkout._git("-C", mirror, "merge-base", head_sha, base_ref_sha).strip()
            base_dir = checkout.worktree(mirror, merge_base, os.path.join(work, "base"))
            # Same three-dot semantics as GitHub's PR diff, but no size limit (the
            # API refuses diffs of very large PRs) and no extra API call.
            diff_text = checkout.git_diff(mirror, merge_base, head_sha)
        except Exception as e:  # noqa: BLE001
            log.warning("no base checkout: %s", e)
        if diff_text is None:
            diff_text = gh.pull_diff(repo, number)
        check_cancelled()

        sandbox = Sandbox(s.sandbox_backend, timeout=cfg.sandbox.timeout or s.sandbox_timeout,
                          memory=s.sandbox_memory, cpus=s.sandbox_cpus) if cfg.sandbox.enabled else None
        if sandbox and not sandbox.available():
            log.warning("sandbox backend %s unavailable; verification falls back to skeptic review", s.sandbox_backend)
            sandbox = None
        llm = make_llm(s.model, effort=s.effort)
        judge = make_llm(s.verify_model, effort=s.effort) if s.verify_model != s.model else llm
        try:
            result = run_review(
                ReviewInputs(repo=repo, title=pr.get("title", ""), body=pr.get("body") or "", diff=diff_text,
                             head_dir=head_dir, base_dir=base_dir, head_sha=head_sha),
                cfg, llm, sandbox, ReviewOptions(), judge_llm=judge, check_cancelled=check_cancelled, ledger=ledger,
            )
        finally:
            _record_llm_calls(review_id, ledger)

        # Last line of defence against posting on a stale SHA.
        check_cancelled()
        if gh.pull(repo, number)["head"]["sha"] != head_sha:
            _finish_review(review_id, "cancelled", "stale_sha_before_post")
            conclusion = ("cancelled", "Superseded", "A newer commit was pushed; it is reviewed separately.")
            return

        finding_ids = _store_findings(review_id, result)
        n_confirmed = sum(1 for c in result.posted if c.tier == "confirmed")
        summary = _summary(result, cfg)

        def lines_changed(row) -> bool | None:
            try:
                checkout.mirror(s.workdir, repo, url, [row["commit_sha"], head_sha], token=token)
                changed = checkout.changed_lines_between(mirror, row["commit_sha"], head_sha, row["path"])
                return any(abs(l - row["line"]) <= 2 for l in changed)
            except Exception as e:  # noqa: BLE001
                log.warning("lines_changed failed: %s", e)
                return None

        check_cancelled()
        out = poster.post(gh, repo=repo, pr=number, head_sha=head_sha, review_id=review_id, installation_id=inst,
                          findings=result.posted, finding_ids=finding_ids, summary=summary,
                          lines_changed_fn=lines_changed, app_slug=s.app_slug)
        conclusion = (("neutral" if result.posted else "success"),
                      (f"{len(result.posted)} issue(s) found" if result.posted else "No issues found"), summary)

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
    except Shutdown:
        conclusion = None  # job is released and will be retried; keep the check run open for the retry
        raise
    finally:
        shutil.rmtree(work, ignore_errors=True)
        if ledger.calls:  # spend is recorded even when the review didn't complete
            db.execute("UPDATE reviews SET cost_usd=%s, input_tokens=%s, output_tokens=%s WHERE id=%s AND status<>'completed'",
                       (ledger.cost, ledger.input_tokens, ledger.output_tokens, review_id))
        if check_run_id and conclusion:
            try:
                gh.update_check_run(repo, check_run_id, status="completed", conclusion=conclusion[0],
                                    output={"title": conclusion[1], "summary": conclusion[2]})
            except Exception as e:  # noqa: BLE001
                log.warning("check run update failed: %s", e)


def over_budget(inst: int) -> bool:
    """Monthly spend cap per installation. Counts every LLM call (including
    reviews that were later cancelled or failed), not just completed reviews."""
    budget = float(os.environ.get("INSTALLATION_MONTHLY_BUDGET_USD", "0") or 0)
    if budget <= 0:
        return False
    spent = db.fetchone(
        """SELECT coalesce(sum(l.cost_usd), 0) AS s FROM llm_calls l JOIN reviews r ON r.id = l.review_id
           WHERE r.installation_id=%s AND l.created_at >= date_trunc('month', now())""", (inst,))["s"]
    if float(spent) >= budget:
        log.warning("installation %s over monthly budget ($%.2f >= $%.2f)", inst, spent, budget)
        return True
    return False


def _ensure_check_run(gh, repo: str, head_sha: str, review_id: int) -> int | None:
    """One check run per review, reused across retries."""
    if os.environ.get("SECONDLOOK_CHECK_RUNS", "1") != "1":
        return None
    row = db.fetchone("SELECT check_run_id FROM reviews WHERE id=%s", (review_id,))
    if row and row["check_run_id"]:
        return row["check_run_id"]
    try:
        cid = gh.create_check_run(repo, head_sha, status="in_progress",
                                  output={"title": "Reviewing", "summary": "Second Look is reviewing this PR."})["id"]
    except GitHubError as e:
        log.info("check runs unavailable: %s", e)
        return None
    db.execute("UPDATE reviews SET check_run_id=%s WHERE id=%s", (cid, review_id))
    return cid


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
def handle_feedback(job: queue.Job, ctl: Control | None = None) -> None:
    """Sweep reactions for our comments on recently active PRs. Errors are
    contained per installation, so one uninstalled app can't block the rest."""
    ctl = ctl or Control(job)
    p = job.payload
    params: list = []
    where = "c.updated_at > now() - interval '30 days'"
    if p.get("repo"):
        where += " AND c.repo_full_name=%s AND c.pr_number=%s"
        params += [p["repo"], p["pr"]]
    rows = db.fetchall(
        f"""SELECT c.* FROM comments c LEFT JOIN installations i ON i.id = c.installation_id
            WHERE {where} AND c.github_comment_id IS NOT NULL AND c.status <> 'deleted'
              AND i.deleted_at IS NULL AND i.suspended_at IS NULL
            ORDER BY c.installation_id, c.id""", params)
    s = get_settings()
    me = f"{s.app_slug}[bot]"
    clients: dict[int, GitHub] = {}
    broken: set[int] = set()
    for row in rows:
        ctl.check()
        inst = row["installation_id"]
        if inst in broken:
            continue
        gh = clients.setdefault(inst, GitHub(inst))
        try:
            reactions = gh.comment_reactions(row["repo_full_name"], row["github_comment_id"])
        except GitHubError as e:
            if e.status == 404 and "installation token" not in str(e):
                db.execute("UPDATE comments SET status='deleted' WHERE id=%s", (row["id"],))
                db.execute("INSERT INTO feedback(comment_id, kind) VALUES (%s,'deleted') ON CONFLICT DO NOTHING", (row["id"],))
                continue
            if e.status in (403, 429) and "rate limit" in str(e):
                raise  # whole sweep backs off and retries
            log.warning("feedback sweep: skipping installation %s (%s)", inst, e)
            broken.add(inst)
            continue
        for r in reactions:
            actor = (r.get("user") or {}).get("login", "")
            if actor == me:
                continue
            kind = {"+1": "thumbs_up", "-1": "thumbs_down"}.get(r.get("content"))
            if kind:
                db.execute("INSERT INTO feedback(comment_id, kind, actor) VALUES (%s,%s,%s) ON CONFLICT DO NOTHING",
                           (row["id"], kind, actor))
    if p.get("final") and p.get("repo") and rows and rows[0]["installation_id"] not in broken:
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


def handle_add_test(job: queue.Job, ctl: Control | None = None) -> None:
    """`@second-look add test` in reply to a confirmed comment: commit the test that
    proved the bug to the pull request's branch. Never pushes to forks, never overwrites."""
    p = job.payload
    repo, number, reply_to = p["repo"], p["pr"], p["reply_to"]
    gh = GitHub(p["installation_id"])
    row = db.fetchone(
        """SELECT f.verification, f.tier, f.title FROM comments c JOIN findings f ON f.id = c.finding_id
           WHERE c.repo_full_name=%s AND c.pr_number=%s AND c.github_comment_id=%s""", (repo, number, reply_to))
    say = lambda msg: gh.reply_to_review_comment(repo, number, reply_to, msg)  # noqa: E731
    test = (row or {}).get("verification", {}).get("test") if row else None
    if not row or row["tier"] != "confirmed" or not test:
        say("I can only add tests for findings confirmed by a failing test, and this comment has none.")
        return
    pr = gh.pull(repo, number)
    if pr["head"]["repo"] is None or pr["head"]["repo"]["full_name"] != repo:
        say("This pull request comes from a fork, so I can't push to its branch. Here's the test to add yourself:\n\n"
            f"`{test['test_path']}`\n\n" + poster._fence(test["test_code"]))
        return
    branch, path = pr["head"]["ref"], test["test_path"]
    stem, dot, ext = path.rpartition(".")
    n = 2
    while gh.file_exists(repo, path, branch):
        path = f"{stem}_{n}.{ext}" if dot else f"{test['test_path']}_{n}"
        n += 1
    res = gh.create_file(repo, path, branch=branch, content=test["test_code"].rstrip() + "\n",
                         message=f"Add regression test: {row['title'][:60]}\n\nRequested by @{p.get('requested_by') or 'author'} via Second Look.")
    sha = (res.get("commit") or {}).get("sha", "")[:7]
    say(f"Added `{path}` in {sha}. It fails on the code as it was when I commented, and should pass once the bug is fixed.")


HANDLERS = {"review": handle_review, "feedback": handle_feedback, "add_test": handle_add_test}


# ---------------------------------------------------------------- loop
class _Heartbeat(threading.Thread):
    """Renews the job's lease for the whole duration of the handler. If the
    renewal fails because we lost the lease, flags it so the next checkpoint aborts."""

    def __init__(self, job: queue.Job, ctl: Control, every: float = 30):
        super().__init__(daemon=True)
        self.job, self.ctl, self.every, self._ev = job, ctl, every, threading.Event()

    def run(self) -> None:
        while not self._ev.wait(self.every):
            try:
                if not queue.heartbeat(self.job):
                    self.ctl.lost.set()
                    return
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
    ctl = Control(job)
    hb = _Heartbeat(job, ctl)
    hb.start()
    try:
        handler(job, ctl)
        if not queue.complete(job):
            log.warning("job %s finished but its lease was lost; result kept, job state untouched", job.id)
        log.info("job %s %s done in %.1fs", job.id, job.kind, time.monotonic() - t0)
    except Shutdown:
        log.info("job %s released (worker shutting down)", job.id)
        queue.release(job)
        if job.kind == "review":
            db.execute("UPDATE reviews SET status='queued' WHERE id=%s AND status='running'", (job.payload["review_id"],))
    except Cancelled:
        if ctl.lost.is_set() and not queue.is_cancelled(job.id):
            log.warning("job %s: lease lost to another worker; abandoning", job.id)
        else:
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
    finally:
        hb.stop()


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
                if job.kind == "review":
                    _fail_review(job, "exceeded max attempts")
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
