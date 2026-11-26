"""Turn selected findings into GitHub review comments, idempotently.

* Each finding has a content-based fingerprint. A `comments` row per
  (repo, PR, fingerprint) remembers the GitHub comment we own.
* Re-review of a new head SHA:
    - same fingerprint, comment still current -> PATCH the body only if it changed
    - same fingerprint, comment outdated (code moved) -> post fresh, resolve old thread
    - new fingerprint -> new inline comment (batched into one review)
    - previously posted fingerprint not found again AND its lines were modified
      by the author -> mark resolved, resolve the thread, record `lines_changed`
      feedback (this is the "author changed the flagged lines" signal).
  Findings that merely weren't re-detected (model variance) are left alone so
  comments don't flap.
"""
from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass, field

from . import db
from .pipeline.types import Candidate

log = logging.getLogger(__name__)

SEV_EMOJI = {"critical": "🛑", "high": "🐛", "medium": "⚠️", "low": "💡"}
FP_MARKER = "<!-- secondlook:fp={fp} -->"


def _fence(text: str, lang: str = "") -> str:
    ticks = "```"
    while ticks in text:
        ticks += "`"
    return f"{ticks}{lang}\n{text.rstrip()}\n{ticks}"


def format_comment(c: Candidate, *, app_slug: str = "second-look") -> str:
    tier_line = {
        "confirmed": "✅ **Confirmed by execution**: a targeted test fails on this PR's code.",
        "plausible": "🔎 Not executed; upheld by an independent skeptical review.",
        "unverified": "❔ Unverified.",
    }.get(c.tier, "")
    parts = [f"{SEV_EMOJI.get(c.severity, '⚠️')} **{c.title}** · _{c.severity}_ · `{c.category}`", "", c.explanation.strip()]
    if c.failing_scenario:
        parts += ["", f"**Failing scenario:** {c.failing_scenario.strip()}"]
    static = c.verification.get("static")
    existing = c.verification.get("existing_tests")
    if static:
        check = static.get("check", "")
        why = ("the project's type checker reports this with the change and not without it"
               if check in ("tsc", "go vet", "mypy") else
               "this name is used but never defined or imported, and the base branch didn't have the problem"
               if check == "undefined-name" else
               "the parser rejects this file, and the base branch's version parsed")
        tier_line = f"✅ **Confirmed without a model** (`{check}`): {why}."
    elif existing:
        tier_line = "✅ **Confirmed by your own tests**: they pass on the base branch and fail with this change."
    if tier_line:
        parts += ["", tier_line]
    if static:
        parts += ["", _fence(static["error"], "text")]
    if existing:
        parts += ["", "<details><summary>Test output</summary>", "", f"`{existing['command']}`", "",
                  _fence(existing["output"][-3000:], "text"), "", "</details>"]
    test = c.verification.get("test")
    if c.tier == "confirmed" and test:
        last = (c.verification.get("attempts") or [{}])[-1]
        out = (last.get("head") or {}).get("output", "")
        tail = "\n".join(out.strip().splitlines()[-25:])
        parts += ["", "<details><summary>Test and output</summary>", "",
                  f"`{test['test_path']}` · `{test['command']}`", "", _fence(test["test_code"][:5000]), "",
                  "Output on this PR's head:", "", _fence(tail[:3000], "text")]
        if last.get("base_class") == "pass":
            parts += ["", "The same test **passes** on the base branch, so this PR introduces the failure."]
        parts += ["", "</details>"]
    if c.fix:
        if c.verification.get("fix_check") == "passed":
            parts += ["", "🧪 **Fix checked**: with this change applied, the test above passes."]
        if c.verification.get("fix_not_anchorable"):
            parts += ["", f"**Suggested fix** (lines {c.fix.start_line}-{c.fix.end_line}):", "", _fence(c.fix.replacement)]
        else:
            parts += ["", _fence(c.fix.replacement, "suggestion")]
    hint = " · reply <code>@second-look add test</code> to commit this test to the branch" if (c.tier == "confirmed" and test) else ""
    parts += ["", f"<sub>{app_slug} · react 👍 / 👎 to tell us whether this was useful{hint}</sub>",
              FP_MARKER.format(fp=c.fingerprint)]
    return "\n".join(parts)


# Why a suspicion wasn't posted, in words a reader understands. Reasons not listed here
# (refuted by a passing test, duplicate, style, ignored path, outside the diff) are noise.
_UNPROVEN_WHY = {
    "below_tier": "not proven, and the model wasn't confident enough",
    "below_severity": "below your severity threshold",
    "over_limit": "over the comment limit for one pull request",
    "not_verified_budget": "not checked: too many suspicions for one review",
    "team_dismissed": "not proven, and your team usually dismisses this kind of comment",
}


def review_summary(result, cfg, *, max_unproven: int = 8) -> str:
    """Review body: what was posted, and (collapsed) what was suspected but not posted."""
    n = len(result.posted)
    conf = sum(1 for c in result.posted if c.tier == "confirmed")
    lines = [f"**Second Look** reviewed this pull request: {n} issue(s) worth a look"
             + (f", {conf} confirmed by running a test in a sandbox." if conf else ".")]
    unproven = [c for c in result.candidates if c.dropped_reason in _UNPROVEN_WHY]
    discarded = sum(1 for c in result.candidates if c.dropped_reason and c.dropped_reason not in _UNPROVEN_WHY)
    if unproven and getattr(cfg, "show_unproven", True):
        unproven.sort(key=lambda c: (-c.score, c.path, c.line))
        lines += ["", f"<details><summary>{len(unproven)} more suspicion(s), not posted</summary>", "",
                  "Worth a glance; none of these were proven.", ""]
        for c in unproven[:max_unproven]:
            title = c.title.replace("\n", " ").strip()
            lines.append(f"- `{c.path}:{c.line}` **{title}** · _{c.severity}_ · {_UNPROVEN_WHY[c.dropped_reason]}")
        if len(unproven) > max_unproven:
            lines.append(f"- … and {len(unproven) - max_unproven} more")
        lines += ["", "</details>"]
    if discarded:
        lines.append(f"\n<sub>{discarded} other suspicion(s) were discarded (a test showed the code was correct, "
                     "or they duplicated another comment).</sub>")
    for note in getattr(result, "notes", None) or []:
        lines.append(f"\n<sub>💡 {note}</sub>")
    if getattr(cfg, "errors", None):
        lines.append("\n`.secondlook.yml` problems: " + "; ".join(cfg.errors))
    return "\n".join(lines)


def body_hash(body: str) -> str:
    return hashlib.sha256(body.encode()).hexdigest()[:16]


def comment_payload(c: Candidate, body: str) -> dict:
    p = {"path": c.path, "line": c.comment_line, "side": "RIGHT", "body": body}
    if c.comment_start_line and c.comment_start_line < c.comment_line:
        p.update(start_line=c.comment_start_line, start_side="RIGHT")
    return p


@dataclass
class PostOutcome:
    created: int = 0
    updated: int = 0
    unchanged: int = 0
    reposted: int = 0
    resolved: int = 0
    review_id: int | None = None
    errors: list[str] = field(default_factory=list)


def post(gh, *, repo: str, pr: int, head_sha: str, review_id: int, installation_id: int, findings: list[Candidate],
         finding_ids: dict[str, int], summary: str, lines_changed_fn=None, app_slug: str = "second-look") -> PostOutcome:
    out = PostOutcome()
    existing = {r["fingerprint"]: r for r in db.fetchall(
        "SELECT * FROM comments WHERE repo_full_name=%s AND pr_number=%s AND status='open'", (repo, pr))}
    threads = None

    def thread_for(comment_id: int) -> dict | None:
        nonlocal threads
        if threads is None:
            try:
                threads = {t["comment_id"]: t for t in gh.review_threads(repo, pr)}
            except Exception as e:  # GraphQL failure shouldn't block posting
                log.warning("could not list review threads: %s", e)
                threads = {}
        return threads.get(comment_id)

    new_comments: list[tuple[Candidate, str]] = []
    for c in findings:
        body = format_comment(c, app_slug=app_slug)
        row = existing.pop(c.fingerprint, None)
        if row is None:
            new_comments.append((c, body))
            continue
        th = thread_for(row["github_comment_id"])
        if th and th.get("outdated"):
            # Code moved under the old comment: resolve it and post at the new location.
            try:
                gh.resolve_thread(th["thread_id"])
            except Exception as e:
                out.errors.append(f"resolve: {e}")
            # Keep the row (and the feedback attached to it); only the open thread is unique per fingerprint.
            db.execute("UPDATE comments SET status='resolved', updated_at=now() WHERE id=%s", (row["id"],))
            new_comments.append((c, body))
            out.reposted += 1
            continue
        if row["body_hash"] != body_hash(body):
            try:
                gh.update_review_comment(repo, row["github_comment_id"], body)
                out.updated += 1
            except Exception as e:
                out.errors.append(f"update: {e}")
        else:
            out.unchanged += 1
        db.execute("UPDATE comments SET body_hash=%s, last_review_id=%s, finding_id=%s, updated_at=now() WHERE id=%s",
                   (body_hash(body), review_id, finding_ids.get(c.fingerprint), row["id"]))

    # Previously flagged, not re-found: resolve only if the author touched those lines.
    for fp, row in existing.items():
        changed = lines_changed_fn(row) if lines_changed_fn else False
        if changed is None:
            continue
        if changed:
            th = thread_for(row["github_comment_id"])
            try:
                if th and not th.get("resolved"):
                    gh.resolve_thread(th["thread_id"])
            except Exception as e:
                out.errors.append(f"resolve: {e}")
            db.execute("UPDATE comments SET status='resolved', lines_changed=true, updated_at=now() WHERE id=%s", (row["id"],))
            db.execute("INSERT INTO feedback(comment_id, kind, actor, value) VALUES (%s,'lines_changed','',%s) "
                       "ON CONFLICT DO NOTHING", (row["id"], head_sha))
            out.resolved += 1

    if new_comments:
        payload = [comment_payload(c, b) for c, b in new_comments]
        review_ids: set = set()
        try:
            resp = gh.create_review(repo, pr, commit_id=head_sha, body=summary, comments=payload)
            review_ids.add(resp.get("id"))
        except Exception as e:
            # One unanchorable comment (422) rejects the whole batch: post one by one, skip the bad ones.
            if getattr(e, "status", None) != 422:
                raise
            log.warning("batched review rejected (%s); posting comments individually", e)
            kept = []
            for (c, b), pl in zip(new_comments, payload):
                try:
                    r = gh.create_review(repo, pr, commit_id=head_sha, body="" if kept else summary, comments=[pl])
                    review_ids.add(r.get("id"))
                    kept.append((c, b))
                except Exception as e2:  # noqa: BLE001
                    out.errors.append(f"comment {c.path}:{c.comment_line} rejected: {e2}")
            new_comments = kept
        out.review_id = next(iter(review_ids), None)
        # Map created comments back to fingerprints via the marker in the body.
        created = [cm for cm in gh.review_comments(repo, pr) if cm.get("pull_request_review_id") in review_ids]
        by_fp = {}
        for cm in created:
            for c, b in new_comments:
                if FP_MARKER.format(fp=c.fingerprint) in cm.get("body", ""):
                    by_fp[c.fingerprint] = cm
        for c, b in new_comments:
            cm = by_fp.get(c.fingerprint, {})
            db.execute(
                """INSERT INTO comments (installation_id, repo_full_name, pr_number, fingerprint, github_comment_id,
                       github_node_id, path, line, commit_sha, body_hash, finding_id, first_review_id, last_review_id)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                   ON CONFLICT (repo_full_name, pr_number, fingerprint) WHERE status = 'open' DO UPDATE SET
                       github_comment_id=EXCLUDED.github_comment_id, line=EXCLUDED.line, commit_sha=EXCLUDED.commit_sha,
                       body_hash=EXCLUDED.body_hash, last_review_id=EXCLUDED.last_review_id, status='open', updated_at=now()""",
                (installation_id, repo, pr, c.fingerprint, cm.get("id"), cm.get("node_id"), c.path, c.comment_line,
                 head_sha, body_hash(b), finding_ids.get(c.fingerprint), review_id, review_id),
            )
            out.created += 1
    return out


# ---------------------------------------------------------------- stateless (GitHub Action mode)
_FP_RX = __import__("re").compile(r"<!-- secondlook:fp=([0-9a-f]+) -->")


def post_stateless(gh, *, repo: str, pr: int, head_sha: str, findings: list[Candidate], summary: str,
                   changed_lines_fn=None, app_slug: str = "second-look") -> PostOutcome:
    """Same contract as `post`, without a database: the comments we own are found on
    GitHub by the fingerprint marker embedded in their body. Used by the GitHub Action,
    where nothing persists between runs."""
    out = PostOutcome()
    ours: dict[str, dict] = {}
    for cm in gh.review_comments(repo, pr):
        m = _FP_RX.search(cm.get("body") or "")
        if m and not cm.get("in_reply_to_id"):
            # Keep the newest comment per fingerprint (older ones are superseded re-posts).
            prev = ours.get(m.group(1))
            if prev is None or cm["id"] > prev["id"]:
                ours[m.group(1)] = cm
    threads = None

    def thread_for(comment_id):
        nonlocal threads
        if threads is None:
            try:
                threads = {t["comment_id"]: t for t in gh.review_threads(repo, pr)}
            except Exception as e:  # noqa: BLE001
                log.warning("could not list review threads: %s", e)
                threads = {}
        return threads.get(comment_id)

    new_comments: list[tuple[Candidate, str]] = []
    seen: set[str] = set()
    for c in findings:
        body = format_comment(c, app_slug=app_slug)
        seen.add(c.fingerprint)
        cm = ours.get(c.fingerprint)
        th = thread_for(cm["id"]) if cm else None
        if cm is None or (th and th.get("resolved")):
            new_comments.append((c, body))
            continue
        if th and th.get("outdated"):
            try:
                gh.resolve_thread(th["thread_id"])
            except Exception as e:  # noqa: BLE001
                out.errors.append(f"resolve: {e}")
            new_comments.append((c, body))
            out.reposted += 1
        elif (cm.get("body") or "").strip() != body.strip():
            try:
                gh.update_review_comment(repo, cm["id"], body)
                out.updated += 1
            except Exception as e:  # noqa: BLE001
                out.errors.append(f"update: {e}")
        else:
            out.unchanged += 1

    for fp, cm in ours.items():
        if fp in seen:
            continue
        th = thread_for(cm["id"])
        if not th or th.get("resolved"):
            continue
        changed = changed_lines_fn(cm) if changed_lines_fn else False
        if changed:
            try:
                gh.resolve_thread(th["thread_id"])
                out.resolved += 1
            except Exception as e:  # noqa: BLE001
                out.errors.append(f"resolve: {e}")

    if new_comments:
        payload = [comment_payload(c, b) for c, b in new_comments]
        try:
            out.review_id = gh.create_review(repo, pr, commit_id=head_sha, body=summary, comments=payload).get("id")
            out.created = len(payload)
        except Exception as e:
            if getattr(e, "status", None) != 422:
                raise
            for (c, b), pl in zip(new_comments, payload):
                try:
                    r = gh.create_review(repo, pr, commit_id=head_sha, body="" if out.created else summary, comments=[pl])
                    out.review_id = out.review_id or r.get("id")
                    out.created += 1
                except Exception as e2:  # noqa: BLE001
                    out.errors.append(f"comment {c.path}:{c.comment_line} rejected: {e2}")
    return out
