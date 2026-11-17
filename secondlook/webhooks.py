"""Webhook ingestion: verify -> dedupe -> enqueue, all inside one transaction,
then return 202. Nothing slow (no GitHub API calls, no git) happens here; GitHub
times deliveries out after 10s."""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
from dataclasses import dataclass

from . import db, queue

log = logging.getLogger(__name__)

REVIEW_ACTIONS = {"opened", "reopened", "synchronize", "ready_for_review"}
ADD_TEST_RX = re.compile(r"(^|\s)@?second[- ]?look\s+add[- ]?test\b", re.I)
COMMAND_RX = re.compile(r"(^|\s)@?second[- ]?look\s+(review|re-?review)\b", re.I)


def verify_signature(secret: str | None, body: bytes, header: str | None) -> bool:
    if not secret:
        return False
    if not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header.removeprefix("sha256="))


@dataclass
class Outcome:
    status: str          # duplicate | ignored | enqueued | recorded
    detail: str = ""
    job_id: int | None = None


def handle(event: str, delivery_id: str, payload: dict) -> Outcome:
    inst = (payload.get("installation") or {}).get("id")
    repo = (payload.get("repository") or {}).get("full_name")
    action = payload.get("action")
    with db.tx() as c:
        row = c.execute(
            """INSERT INTO webhook_deliveries (delivery_id, event, action, installation_id, repo_full_name)
               VALUES (%s,%s,%s,%s,%s) ON CONFLICT (delivery_id) DO NOTHING RETURNING delivery_id""",
            (delivery_id, event, action, inst, repo),
        ).fetchone()
        if row is None:
            return Outcome("duplicate", "delivery already processed")
        out = _route(c, event, action, delivery_id, payload)
        c.execute("UPDATE webhook_deliveries SET outcome=%s WHERE delivery_id=%s", (out.status, delivery_id))
        return out


def _route(c, event: str, action: str | None, delivery_id: str, p: dict) -> Outcome:
    inst = (p.get("installation") or {}).get("id")
    if event == "installation":
        acct = p["installation"]["account"]
        if action in ("created", "unsuspend", "new_permissions_accepted"):
            c.execute("""INSERT INTO installations (id, account_login, account_type) VALUES (%s,%s,%s)
                         ON CONFLICT (id) DO UPDATE SET suspended_at=NULL, deleted_at=NULL, account_login=EXCLUDED.account_login""",
                      (inst, acct["login"], acct.get("type")))
        elif action == "deleted":
            c.execute("UPDATE installations SET deleted_at=now() WHERE id=%s", (inst,))
        elif action == "suspend":
            c.execute("UPDATE installations SET suspended_at=now() WHERE id=%s", (inst,))
        return Outcome("recorded", f"installation {action}")

    if event == "pull_request":
        pr = p["pull_request"]
        repo = p["repository"]["full_name"]
        group = f"review:{repo}#{pr['number']}"
        if action == "closed":
            n = queue.cancel_group(group, reason="pr closed", conn=c)
            _cancel_reviews(c, repo, pr["number"], "pr_closed")
            jid = queue.enqueue("feedback", {"installation_id": inst, "repo": repo, "pr": pr["number"], "final": True},
                                dedup_key=f"feedback-final:{repo}#{pr['number']}", priority=200, conn=c)
            return Outcome("enqueued", f"closed; cancelled {n}", jid)
        if action not in REVIEW_ACTIONS:
            return Outcome("ignored", f"pull_request.{action}")
        return _enqueue_review(c, inst, repo, pr["number"], pr["head"]["sha"], pr["base"]["sha"], action, delivery_id)

    if event == "issue_comment" and action == "created":
        issue = p.get("issue") or {}
        body = (p.get("comment") or {}).get("body") or ""
        if "pull_request" in issue and COMMAND_RX.search(body) and \
                (p.get("comment") or {}).get("author_association") in ("OWNER", "MEMBER", "COLLABORATOR"):
            repo = p["repository"]["full_name"]
            # Head SHA unknown here; the worker resolves it.
            return _enqueue_review(c, inst, repo, issue["number"], None, None, "manual", delivery_id)
        return Outcome("ignored", "comment")

    if event == "pull_request_review_comment" and action == "created":
        cm = p.get("comment") or {}
        if cm.get("in_reply_to_id") and ADD_TEST_RX.search(cm.get("body") or "") and \
                cm.get("author_association") in ("OWNER", "MEMBER", "COLLABORATOR"):
            repo = p["repository"]["full_name"]
            jid = queue.enqueue("add_test", {"installation_id": inst, "repo": repo, "pr": p["pull_request"]["number"],
                                             "reply_to": cm["in_reply_to_id"], "requested_by": (cm.get("user") or {}).get("login")},
                                dedup_key=f"add_test:{delivery_id}", priority=50, conn=c)
            return Outcome("enqueued", "add test", jid)
        return Outcome("ignored", "review comment")

    if event == "ping":
        return Outcome("recorded", "pong")
    return Outcome("ignored", event)


def _cancel_reviews(c, repo: str, pr: int, reason: str, superseded_by: int | None = None) -> None:
    c.execute(
        """UPDATE reviews SET status='cancelled', status_reason=%s, superseded_by=%s, finished_at=now()
           WHERE repo_full_name=%s AND pr_number=%s AND status IN ('queued','running')""",
        (reason, superseded_by, repo, pr),
    )


def _enqueue_review(c, inst, repo, number, head_sha, base_sha, trigger, delivery_id) -> Outcome:
    if head_sha:
        done = c.execute(
            "SELECT id FROM reviews WHERE repo_full_name=%s AND pr_number=%s AND head_sha=%s AND status IN ('queued','running','completed')",
            (repo, number, head_sha)).fetchone()
        if done and trigger != "manual":
            return Outcome("ignored", f"sha already reviewed (review {done['id']})")
    group = f"review:{repo}#{number}"
    # New push supersedes in-flight work for the same PR (stale-SHA cancellation).
    queue.cancel_group(group, reason=f"superseded by {head_sha or 'manual'}", conn=c)
    _cancel_reviews(c, repo, number, "superseded")
    review = c.execute(
        """INSERT INTO reviews (installation_id, repo_full_name, pr_number, head_sha, base_sha, trigger)
           VALUES (%s,%s,%s,%s,%s,%s) RETURNING id""",
        (inst, repo, number, head_sha or "pending", base_sha, trigger),
    ).fetchone()
    c.execute("UPDATE reviews SET superseded_by=%s WHERE repo_full_name=%s AND pr_number=%s AND status='cancelled' "
              "AND status_reason='superseded' AND superseded_by IS NULL AND id<>%s", (review["id"], repo, number, review["id"]))
    jid = queue.enqueue(
        "review",
        {"installation_id": inst, "repo": repo, "pr": number, "head_sha": head_sha, "base_sha": base_sha,
         "review_id": review["id"], "trigger": trigger, "delivery_id": delivery_id},
        group_key=group, dedup_key=f"review:{delivery_id}", conn=c,
    )
    c.execute("UPDATE reviews SET job_id=%s WHERE id=%s", (jid, review["id"]))
    return Outcome("enqueued", f"review {review['id']}", jid)


def parse_body(body: bytes) -> dict:
    return json.loads(body.decode("utf-8"))
