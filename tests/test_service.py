import hashlib
import hmac
import json
import time

import pytest

from secondlook import queue, webhooks


def pr_payload(action="opened", sha="a" * 40, number=7, inst=99):
    return {"action": action, "installation": {"id": inst}, "repository": {"full_name": "o/r"},
            "pull_request": {"number": number, "head": {"sha": sha}, "base": {"sha": "b" * 40}}}


def test_queue_claim_complete_retry(database):
    j = queue.enqueue("review", {"x": 1}, dedup_key="k1")
    assert queue.enqueue("review", {"x": 2}, dedup_key="k1") is None  # deduped
    job = queue.claim()
    assert job.id == j and job.attempts == 1
    assert queue.claim() is None  # locked
    assert queue.fail(job, "boom") == "queued"
    assert queue.claim() is None  # backoff not elapsed
    database.execute("UPDATE jobs SET run_after = now() WHERE id=%s", (j,))
    job = queue.claim()
    assert job.attempts == 2
    assert queue.complete(job)
    assert database.fetchone("SELECT status FROM jobs WHERE id=%s", (j,))["status"] == "done"


def test_queue_dead_letter_and_expired_lease(database):
    j = queue.enqueue("review", {})
    database.execute("UPDATE jobs SET max_attempts=1 WHERE id=%s", (j,))
    job = queue.claim()
    job.max_attempts = 1
    assert queue.fail(job, "fatal") == "failed"
    k = queue.enqueue("review", {})
    queue.claim()
    database.execute("UPDATE jobs SET locked_until = now() - interval '1 second' WHERE id=%s", (k,))
    stale = database.fetchone("SELECT locked_by FROM jobs WHERE id=%s", (k,))["locked_by"]
    again = queue.claim()  # a crashed worker's job is reclaimed
    assert again.id == k and again.attempts == 2 and again.lease != stale
    # The original holder (if it was merely slow) has lost all rights over the job.
    old = queue.Job(k, "review", {}, 1, 5, None, stale)
    assert queue.is_cancelled(old) and not queue.heartbeat(old) and not queue.complete(old)
    assert queue.fail(old, "late failure") == "lost"
    assert not queue.is_cancelled(again) and queue.heartbeat(again)
    queue.release(again)
    assert database.fetchone("SELECT status, attempts FROM jobs WHERE id=%s", (k,)) == {"status": "queued", "attempts": 1}


def test_queue_kind_filter_respects_expired_leases(database):
    a = queue.enqueue("feedback", {})
    queue.claim(["feedback"])
    database.execute("UPDATE jobs SET locked_until = now() - interval '1 second' WHERE id=%s", (a,))
    assert queue.claim(["review"]) is None


def test_webhook_dedup_and_supersede(database):
    out = webhooks.handle("pull_request", "d1", pr_payload())
    assert out.status == "enqueued"
    assert webhooks.handle("pull_request", "d1", pr_payload()).status == "duplicate"
    # Same SHA via a different delivery (e.g. reopened) is not reviewed twice.
    assert webhooks.handle("pull_request", "d2", pr_payload(action="reopened")).status == "ignored"
    # Force-push: new SHA supersedes the queued review.
    out2 = webhooks.handle("pull_request", "d3", pr_payload(action="synchronize", sha="c" * 40))
    assert out2.status == "enqueued"
    jobs = database.fetchall("SELECT id, status FROM jobs ORDER BY id")
    assert [j["status"] for j in jobs] == ["cancelled", "queued"]
    revs = database.fetchall("SELECT status, superseded_by FROM reviews ORDER BY id")
    assert revs[0]["status"] == "cancelled" and revs[0]["superseded_by"] is not None and revs[1]["status"] == "queued"
    assert queue.is_cancelled(jobs[0]["id"])


def test_webhook_close_cancels_and_schedules_feedback(database):
    webhooks.handle("pull_request", "d1", pr_payload())
    out = webhooks.handle("pull_request", "d2", pr_payload(action="closed"))
    assert out.status == "enqueued"
    kinds = database.fetchall("SELECT kind, status FROM jobs ORDER BY id")
    assert kinds == [{"kind": "review", "status": "cancelled"}, {"kind": "feedback", "status": "queued"}]


def test_webhook_command_and_installation(database):
    p = {"action": "created", "installation": {"id": 5, "account": {"login": "me", "type": "User"}}}
    assert webhooks.handle("installation", "i1", p).status == "recorded"
    assert database.fetchone("SELECT account_login FROM installations WHERE id=5")["account_login"] == "me"
    cmd = {"action": "created", "installation": {"id": 5}, "repository": {"full_name": "o/r"},
           "issue": {"number": 3, "pull_request": {}}, "comment": {"body": "@second-look review please",
                                                                   "author_association": "OWNER"}}
    assert webhooks.handle("issue_comment", "c1", cmd).status == "enqueued"
    cmd["comment"]["author_association"] = "NONE"
    assert webhooks.handle("issue_comment", "c2", cmd).status == "ignored"


def test_http_endpoint(database, monkeypatch):
    from fastapi.testclient import TestClient

    from secondlook.app import app

    body = json.dumps(pr_payload()).encode()
    sig = "sha256=" + hmac.new(b"test-secret", body, hashlib.sha256).hexdigest()
    with TestClient(app) as client:
        r = client.post("/webhooks/github", content=body, headers={
            "x-hub-signature-256": sig, "x-github-delivery": "h1", "x-github-event": "pull_request"})
        assert r.status_code == 202 and r.json()["status"] == "enqueued"
        r = client.post("/webhooks/github", content=body, headers={
            "x-hub-signature-256": "sha256=00", "x-github-delivery": "h2", "x-github-event": "pull_request"})
        assert r.status_code == 401
        assert client.get("/readyz").json()["ok"]
        assert client.get("/api/stats").json()["reviews"]["in_flight"] == 1
        assert "Second Look" in client.get("/").text
        assert "secondlook_jobs" in client.get("/metrics").text


def test_postgres_bucket(database):
    from secondlook.github.ratelimit import PostgresTokenBucket

    b = PostgresTokenBucket(capacity=2, refill_per_sec=2)
    assert b.try_acquire(1) == 0 and b.try_acquire(1) == 0
    wait = b.try_acquire(1)
    assert 0 < wait <= 0.5
    time.sleep(wait + 0.05)
    assert b.try_acquire(1) == 0
    b.block_until(1, time.time() + 5)
    assert b.try_acquire(1) > 4
    assert b.try_acquire(2) == 0  # separate installation unaffected
