"""Worker end-to-end against a fake GitHub: webhook -> queue -> checkout ->
pipeline (scripted LLM, real sandbox execution) -> inline comment with a
suggestion -> re-review edits instead of duplicating -> author fixes the line ->
comment resolved and `lines_changed` feedback recorded. Plus stale-SHA handling."""
import dataclasses
import os
from types import SimpleNamespace
import itertools

import pytest

from secondlook import queue, webhooks, worker
from secondlook.config import get_settings
from secondlook.llm import ScriptedLLM

from .conftest import git, scripted_responder

CONFIG = "severity_threshold: low\nsandbox:\n  setup: 'true'\n"


class FakeGitHub:
    def __init__(self, repo_path, head, base):
        self.repo_path, self.head, self.base = str(repo_path), head, base
        self.reviews, self.comments, self.updated, self.resolved, self.checks = [], [], [], [], []
        self._ids = itertools.count(1000)

    # --- reads
    def pull(self, repo, number):
        return {"head": {"sha": self.head}, "base": {"sha": self.base}, "state": "open", "draft": False,
                "title": "Avoid negative slicing", "body": "", "user": {"login": "dev"}}

    def pull_diff(self, repo, number):
        return git(self.repo_path, "diff", f"{self.base}...{self.head}")

    def file_content(self, repo, path, ref):
        return CONFIG if path == ".secondlook.yml" else None

    def clone_url(self, repo):
        return self.repo_path

    def review_comments(self, repo, number):
        return list(self.comments)

    def review_threads(self, repo, number):
        return [{"thread_id": f"T{c['id']}", "resolved": f"T{c['id']}" in self.resolved, "outdated": False,
                 "comment_id": c["id"]} for c in self.comments]

    def comment_reactions(self, repo, cid):
        return [{"content": "+1", "user": {"login": "dev"}}]

    # --- writes
    def create_review(self, repo, number, *, commit_id, body, comments, event="COMMENT"):
        rid = next(self._ids)
        self.reviews.append({"id": rid, "commit_id": commit_id, "body": body, "comments": comments})
        for c in comments:
            self.comments.append({**c, "id": next(self._ids), "node_id": "N", "pull_request_review_id": rid})
        return {"id": rid}

    def update_review_comment(self, repo, cid, body):
        self.updated.append(cid)

    def resolve_thread(self, tid):
        self.resolved.append(tid)

    def create_check_run(self, repo, sha, **kw):
        self.checks.append(("create", sha, kw))
        return {"id": 1}

    def update_check_run(self, repo, cid, **kw):
        self.checks.append(("update", cid, kw))


@pytest.fixture
def env(database, tiny_repo, tmp_path, monkeypatch):
    fake = FakeGitHub(tiny_repo["path"], tiny_repo["head"], tiny_repo["base"])
    settings = dataclasses.replace(get_settings(), sandbox_backend="none", workdir=str(tmp_path / "work"))
    monkeypatch.setattr(worker, "get_settings", lambda: settings)
    monkeypatch.setattr(worker, "GitHub", lambda inst: fake)
    monkeypatch.setattr(worker, "make_llm", lambda model, effort="high": ScriptedLLM(scripted_responder))
    monkeypatch.setenv("SECONDLOOK_ENV_CACHE", str(tmp_path / "envcache"))
    return fake, tiny_repo


def push(event_action, fake, delivery):
    payload = {"action": event_action, "installation": {"id": 1}, "repository": {"full_name": "o/r"},
               "pull_request": {"number": 7, "head": {"sha": fake.head}, "base": {"sha": fake.base}}}
    out = webhooks.handle("pull_request", delivery, payload)
    assert out.status == "enqueued", out
    job = queue.claim()
    worker.run_job(job)
    return job


def test_review_lifecycle(env, database):
    fake, repo = env
    push("opened", fake, "d1")
    assert len(fake.reviews) == 1
    [c] = fake.reviews[0]["comments"]
    assert c["path"] == "mylib/seq.py" and c["line"] == 5 and "```suggestion\n    start = len(items) - n\n```" in c["body"]
    assert "Confirmed by execution" in c["body"]
    rev = database.fetchone("SELECT * FROM reviews")
    assert rev["status"] == "completed" and rev["n_posted"] == 1 and rev["n_confirmed"] == 1 and rev["latency_ms"] > 0
    assert database.fetchone("SELECT count(*) AS n FROM findings")["n"] == 3
    assert database.fetchone("SELECT count(*) AS n FROM llm_calls")["n"] >= 4
    assert fake.checks[-1][2]["conclusion"] == "neutral"

    # Unrelated push: same finding re-detected -> no duplicate comment.
    p = repo["path"]
    (p / "mylib" / "extra.py").write_text("X = 1\n")
    git(p, "add", "-A")
    git(p, "commit", "-qm", "add extra")
    fake.head = git(p, "rev-parse", "HEAD").strip()
    push("synchronize", fake, "d2")
    assert len(fake.reviews) == 1 and len(fake.comments) == 1
    assert database.fetchone("SELECT count(*) AS n FROM comments")["n"] == 1

    # Author fixes the flagged line -> test passes -> comment resolved, feedback recorded.
    src = (p / "mylib" / "seq.py").read_text().replace("len(items) - n + 1", "len(items) - n")
    (p / "mylib" / "seq.py").write_text(src)
    git(p, "commit", "-qam", "fix off by one")
    fake.head = git(p, "rev-parse", "HEAD").strip()
    push("synchronize", fake, "d3")
    assert fake.resolved == [f"T{fake.comments[0]['id']}"]
    row = database.fetchone("SELECT * FROM comments")
    assert row["status"] == "resolved" and row["lines_changed"] is True
    assert database.fetchone("SELECT kind FROM feedback")["kind"] == "lines_changed"

    # Reactions sweep.
    worker.handle_feedback(queue.Job(0, "feedback", {}, 1, 1, None), SimpleNamespace(check=lambda: None))
    kinds = {r["kind"] for r in database.fetchall("SELECT kind FROM feedback")}
    assert kinds == {"lines_changed", "thumbs_up"}


def test_stale_sha_is_not_reviewed(env, database):
    fake, repo = env
    payload = {"action": "opened", "installation": {"id": 1}, "repository": {"full_name": "o/r"},
               "pull_request": {"number": 7, "head": {"sha": fake.head}, "base": {"sha": fake.base}}}
    webhooks.handle("pull_request", "s1", payload)
    fake.head = "f" * 40  # a force-push landed before the worker picked the job up
    worker.run_job(queue.claim())
    assert fake.reviews == []
    assert database.fetchone("SELECT status, status_reason FROM reviews") == {"status": "cancelled", "status_reason": "stale_sha"}


def test_superseded_running_job_stops(env, database):
    fake, repo = env
    webhooks.handle("pull_request", "x1", {"action": "opened", "installation": {"id": 1}, "repository": {"full_name": "o/r"},
                                         "pull_request": {"number": 7, "head": {"sha": fake.head}, "base": {"sha": fake.base}}})
    job = queue.claim()
    # A new push arrives while the job is running: its group is cancelled.
    webhooks.handle("pull_request", "x2", {"action": "synchronize", "installation": {"id": 1}, "repository": {"full_name": "o/r"},
                                         "pull_request": {"number": 7, "head": {"sha": "e" * 40}, "base": {"sha": fake.base}}})
    worker.run_job(job)
    assert fake.reviews == []
    statuses = [r["status"] for r in database.fetchall("SELECT status FROM reviews ORDER BY id")]
    assert statuses == ["cancelled", "queued"]


def test_poster_falls_back_to_individual_comments_on_422(database, tiny_repo):
    from secondlook import poster
    from secondlook.github.client import GitHubError
    from secondlook.pipeline.types import Candidate

    class Picky(FakeGitHub):
        def create_review(self, repo, number, *, commit_id, body, comments, event="COMMENT"):
            if any(c["line"] == 999 for c in comments):
                raise GitHubError(422, "Line could not be resolved")
            return super().create_review(repo, number, commit_id=commit_id, body=body, comments=comments)

    gh = Picky(tiny_repo["path"], tiny_repo["head"], tiny_repo["base"])
    good = Candidate("mylib/seq.py", 5, 5, "high", "logic", "good one", "x", "y", 0.9, tier="confirmed",
                     comment_line=5, fingerprint="aaaa")
    bad = Candidate("mylib/seq.py", 999, 999, "high", "logic", "bad one", "x", "y", 0.9, tier="confirmed",
                    comment_line=999, fingerprint="bbbb")
    out = poster.post(gh, repo="o/r", pr=7, head_sha=gh.head, review_id=1, installation_id=1,
                      findings=[good, bad], finding_ids={}, summary="s")
    assert out.created == 1 and len(out.errors) == 1 and "rejected" in out.errors[0]
    assert [c["line"] for c in gh.comments] == [5]


def test_git_token_never_in_argv_or_url():
    from secondlook.checkout import auth_env
    from secondlook.github.client import GitHub

    env = auth_env("ghs_secret")
    assert "ghs_secret" not in " ".join(env.values())  # base64-encoded header, not the raw token in a URL
    assert GitHub.clone_url(None, "o/r") == "https://github.com/o/r.git"


def test_monthly_budget_skips_review(env, database, monkeypatch):
    fake, repo = env
    monkeypatch.setenv("INSTALLATION_MONTHLY_BUDGET_USD", "1.00")
    # Spend from a review that never completed (e.g. superseded) still counts.
    rid = database.fetchone("INSERT INTO reviews (installation_id, repo_full_name, pr_number, head_sha, status) "
                            "VALUES (1, 'o/r', 1, 'x', 'cancelled') RETURNING id")["id"]
    database.execute("INSERT INTO llm_calls (review_id, stage, model, input_tokens, output_tokens, cost_usd, latency_ms) "
                     "VALUES (%s, 'candidates', 'claude-opus-5-5', 1, 1, 1.5, 1)", (rid,))
    push("opened", fake, "b1")
    assert fake.reviews == []
    assert database.fetchone("SELECT status_reason FROM reviews WHERE pr_number=7")["status_reason"] == "budget_exceeded"


def test_shutdown_releases_job_and_closes_nothing(env, database, monkeypatch):
    fake, repo = env
    webhooks.handle("pull_request", "sd1", {"action": "opened", "installation": {"id": 1}, "repository": {"full_name": "o/r"},
                                          "pull_request": {"number": 7, "head": {"sha": fake.head}, "base": {"sha": fake.base}}})
    job = queue.claim()
    worker._stop.set()
    try:
        worker.run_job(job)
    finally:
        worker._stop.clear()
    j = database.fetchone("SELECT status, attempts FROM jobs WHERE id=%s", (job.id,))
    assert j == {"status": "queued", "attempts": 0}
    assert database.fetchone("SELECT status FROM reviews")["status"] == "queued"
    assert fake.reviews == []
    # The retry reuses the same check run instead of creating another.
    worker.run_job(queue.claim())
    assert sum(1 for c in fake.checks if c[0] == "create") == 1
    assert fake.checks[-1][2]["status"] == "completed"


def test_cancelled_review_completes_its_check_run_and_cleans_up(env, database, tmp_path):
    fake, repo = env
    webhooks.handle("pull_request", "cc1", {"action": "opened", "installation": {"id": 1}, "repository": {"full_name": "o/r"},
                                          "pull_request": {"number": 7, "head": {"sha": fake.head}, "base": {"sha": fake.base}}})
    job = queue.claim()
    webhooks.handle("pull_request", "cc2", {"action": "synchronize", "installation": {"id": 1}, "repository": {"full_name": "o/r"},
                                          "pull_request": {"number": 7, "head": {"sha": "e" * 40}, "base": {"sha": fake.base}}})
    worker.run_job(job)
    assert fake.checks[-1][2]["conclusion"] == "cancelled"
    work = worker.get_settings().workdir
    assert not [d for d in os.listdir(work) if d.startswith("review-")]


def test_lost_lease_aborts_without_posting(env, database):
    fake, repo = env
    webhooks.handle("pull_request", "ll1", {"action": "opened", "installation": {"id": 1}, "repository": {"full_name": "o/r"},
                                          "pull_request": {"number": 7, "head": {"sha": fake.head}, "base": {"sha": fake.base}}})
    job = queue.claim()
    # Simulate: our lease expired and another worker reclaimed the job.
    database.execute("UPDATE jobs SET locked_by='someone-else' WHERE id=%s", (job.id,))
    worker.run_job(job)
    assert fake.reviews == []
    assert database.fetchone("SELECT status, locked_by FROM jobs WHERE id=%s", (job.id,)) == {"status": "running", "locked_by": "someone-else"}


def test_add_test_command_commits_the_confirming_test(env, database):
    fake, repo = env
    push("opened", fake, "at1")
    [c] = fake.comments
    assert "@second-look add test" in c["body"]

    files, replies = {}, []
    fake.file_exists = lambda r, path, ref: path in files or path == "tests/test_secondlook_last_n.py.taken"
    fake.create_file = lambda r, path, branch, content, message: files.update({path: (branch, content)}) or {"commit": {"sha": "abc1234567"}}
    fake.reply_to_review_comment = lambda r, pr, cid, body: replies.append((cid, body)) or {}
    base_pull = fake.pull
    fake.pull = lambda r, n: {**base_pull(r, n), "head": {"sha": fake.head, "ref": "feature", "repo": {"full_name": "o/r"}}}

    payload = {"action": "created", "installation": {"id": 1}, "repository": {"full_name": "o/r"},
               "pull_request": {"number": 7},
               "comment": {"body": "@second-look add test please", "in_reply_to_id": c["id"],
                           "author_association": "OWNER", "user": {"login": "dev"}}}
    assert webhooks.handle("pull_request_review_comment", "at2", payload).status == "enqueued"
    worker.run_job(queue.claim())
    [(path, (branch, content))] = files.items()
    assert path == "tests/test_secondlook_last_n.py" and branch == "feature" and "def test_last_two" in content
    assert replies and "Added `tests/test_secondlook_last_n.py` in abc1234" in replies[-1][1]

    # Non-collaborators can't trigger it; forks get the test inline instead of a push.
    payload["comment"]["author_association"] = "NONE"
    assert webhooks.handle("pull_request_review_comment", "at3", payload).status == "ignored"
    fake.pull = lambda r, n: {**base_pull(r, n), "head": {"sha": fake.head, "ref": "x", "repo": {"full_name": "fork/r"}}}
    payload["comment"]["author_association"] = "OWNER"
    webhooks.handle("pull_request_review_comment", "at4", payload)
    worker.run_job(queue.claim())
    assert len(files) == 1 and "comes from a fork" in replies[-1][1]
