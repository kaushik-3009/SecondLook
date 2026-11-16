"""Aggregates for the dashboard and /api/stats."""
from __future__ import annotations

from . import db, queue


def _f(v, nd=2):
    return round(float(v), nd) if v is not None else None


def overview(days: int = 30) -> dict:
    r = db.fetchone(
        """
        SELECT count(*) FILTER (WHERE status='completed') AS completed,
               count(*) FILTER (WHERE status='cancelled') AS cancelled,
               count(*) FILTER (WHERE status='failed') AS failed,
               count(*) FILTER (WHERE status='skipped') AS skipped,
               count(*) FILTER (WHERE status IN ('queued','running')) AS in_flight,
               percentile_cont(0.5) WITHIN GROUP (ORDER BY latency_ms) FILTER (WHERE status='completed') AS p50,
               percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms) FILTER (WHERE status='completed') AS p95,
               avg(cost_usd) FILTER (WHERE status='completed') AS cost_avg,
               percentile_cont(0.95) WITHIN GROUP (ORDER BY cost_usd) FILTER (WHERE status='completed') AS cost_p95,
               sum(cost_usd) AS cost_total,
               sum(n_candidates) AS candidates, sum(n_posted) AS posted, sum(n_confirmed) AS confirmed,
               avg(sandbox_seconds) FILTER (WHERE status='completed') AS sandbox_avg
        FROM reviews WHERE queued_at > now() - make_interval(days => %s)
        """, (days,))
    fb = db.fetchone(
        """
        WITH per AS (
          SELECT c.id, c.lines_changed, c.status,
                 count(*) FILTER (WHERE f.kind='thumbs_up') AS up,
                 count(*) FILTER (WHERE f.kind='thumbs_down') AS down
          FROM comments c LEFT JOIN feedback f ON f.comment_id=c.id
          WHERE c.created_at > now() - make_interval(days => %s)
          GROUP BY c.id)
        SELECT count(*) AS comments,
               count(*) FILTER (WHERE up > down) AS accepted,
               count(*) FILTER (WHERE down > up) AS dismissed,
               count(*) FILTER (WHERE up > 0 OR down > 0) AS reacted,
               count(*) FILTER (WHERE lines_changed) AS changed,
               count(*) FILTER (WHERE lines_changed IS NOT NULL) AS changed_known,
               count(*) FILTER (WHERE status='deleted') AS deleted
        FROM per
        """, (days,))
    tiers = db.fetchall(
        """SELECT tier, count(*) AS n, count(*) FILTER (WHERE posted) AS posted FROM findings f
           JOIN reviews r ON r.id=f.review_id WHERE r.queued_at > now() - make_interval(days => %s)
           GROUP BY tier ORDER BY tier""", (days,))
    drops = db.fetchall(
        """SELECT coalesce(dropped_reason, 'posted') AS reason, count(*) AS n FROM findings f
           JOIN reviews r ON r.id=f.review_id WHERE r.queued_at > now() - make_interval(days => %s)
           GROUP BY 1 ORDER BY n DESC""", (days,))
    daily = db.fetchall(
        """SELECT date_trunc('day', queued_at)::date AS day, count(*) FILTER (WHERE status='completed') AS reviews,
                  coalesce(sum(n_posted),0) AS posted, coalesce(sum(cost_usd),0) AS cost,
                  percentile_cont(0.5) WITHIN GROUP (ORDER BY latency_ms) AS p50
           FROM reviews WHERE queued_at > now() - make_interval(days => %s) GROUP BY 1 ORDER BY 1""", (days,))
    stage_cost = db.fetchall(
        """SELECT stage, model, count(*) AS calls, sum(cost_usd) AS cost, avg(latency_ms) AS latency
           FROM llm_calls WHERE created_at > now() - make_interval(days => %s) GROUP BY 1,2 ORDER BY cost DESC""", (days,))
    reacted = fb["reacted"] or 0
    return {
        "window_days": days,
        "reviews": {k: r[k] for k in ("completed", "cancelled", "failed", "skipped", "in_flight")},
        "latency_ms": {"p50": _f(r["p50"], 0), "p95": _f(r["p95"], 0)},
        "cost_usd": {"avg_per_pr": _f(r["cost_avg"], 4), "p95_per_pr": _f(r["cost_p95"], 4), "total": _f(r["cost_total"], 2)},
        "sandbox_seconds_avg": _f(r["sandbox_avg"], 1),
        "findings": {"candidates": r["candidates"] or 0, "posted": r["posted"] or 0, "confirmed": r["confirmed"] or 0},
        "feedback": {
            **{k: fb[k] for k in ("comments", "accepted", "dismissed", "reacted", "changed", "changed_known", "deleted")},
            "accept_rate": _f(fb["accepted"] / reacted, 3) if reacted else None,
            "dismiss_rate": _f(fb["dismissed"] / reacted, 3) if reacted else None,
            "lines_changed_rate": _f(fb["changed"] / fb["changed_known"], 3) if fb["changed_known"] else None,
        },
        "tiers": [dict(t) for t in tiers],
        "drop_reasons": [dict(d) for d in drops],
        "daily": [{**d, "day": d["day"].isoformat(), "cost": _f(d["cost"], 4), "p50": _f(d["p50"], 0)} for d in daily],
        "stage_cost": [{**s, "cost": _f(s["cost"], 4), "latency": _f(s["latency"], 0)} for s in stage_cost],
        "queue": queue.stats(),
    }


def recent_reviews(limit: int = 50) -> list[dict]:
    return db.fetchall(
        """SELECT id, repo_full_name, pr_number, left(head_sha, 7) AS sha, status, status_reason, trigger,
                  n_candidates, n_confirmed, n_posted, latency_ms, cost_usd, queued_at
           FROM reviews ORDER BY id DESC LIMIT %s""", (limit,))


def review_detail(review_id: int) -> dict | None:
    r = db.fetchone("SELECT * FROM reviews WHERE id=%s", (review_id,))
    if not r:
        return None
    r["findings"] = db.fetchall("SELECT * FROM findings WHERE review_id=%s ORDER BY posted DESC, score DESC NULLS LAST", (review_id,))
    r["llm_calls"] = db.fetchall("SELECT stage, model, input_tokens, output_tokens, cost_usd, latency_ms FROM llm_calls WHERE review_id=%s ORDER BY id", (review_id,))
    return r
