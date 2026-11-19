"""Learn from how a repository's team reacts to comments.

Every posted comment collects feedback: 👍/👎 reactions, a deleted comment, or the
flagged lines being changed afterwards (the strongest sign it was useful). When a
team keeps dismissing one *kind* of comment (a category such as `style` or
`error-handling`) and almost never acts on it, Second Look stops posting unproven
comments of that kind in that repository. Comments proven by a failing test are
always posted: evidence outranks preference. Held-back comments still appear in the
summary's "not posted" list, with the reason.
"""
from __future__ import annotations

import logging

log = logging.getLogger(__name__)

MIN_DISMISSALS = 3      # at least this many 👎 / deletions for a category ...
DISMISS_RATIO = 3.0     # ... and at least 3x more dismissals than 👍 / fixes
WINDOW_DAYS = 180


def quiet_categories(db, repo: str) -> list[str]:
    """Categories this repository's team keeps dismissing, from recent feedback."""
    try:
        rows = db.fetchall(
            """SELECT f.category,
                      count(*) FILTER (WHERE fb.kind IN ('thumbs_down', 'deleted')) AS down,
                      count(*) FILTER (WHERE fb.kind IN ('thumbs_up', 'lines_changed')) AS up
                 FROM comments c
                 JOIN findings f ON f.id = c.finding_id
                 JOIN feedback fb ON fb.comment_id = c.id
                WHERE c.repo_full_name = %s AND c.created_at > now() - make_interval(days => %s)
                  AND f.category IS NOT NULL
                GROUP BY f.category""",
            (repo, WINDOW_DAYS))
    except Exception:  # noqa: BLE001 - learning is advisory; never block a review on it
        log.exception("could not read feedback for %s", repo)
        return []
    return sorted(r["category"] for r in rows
                  if r["down"] >= MIN_DISMISSALS and r["down"] >= DISMISS_RATIO * max(r["up"], 0.0001)
                  and r["category"] not in ("syntax-error", "undefined-name", "regression"))
