"""Durable job queue on Postgres.

* enqueue() is transactional and supports a `dedup_key` (unique) so the same
  logical job is never queued twice, and a `group_key` so a newer job for the
  same PR supersedes (cancels) older queued/running ones.
* claim() uses FOR UPDATE SKIP LOCKED, so many workers can poll concurrently.
  A claimed job holds a lease (`locked_until`); if the worker dies the lease
  expires and another worker reclaims it.
* fail() retries with exponential backoff up to max_attempts, then parks the
  job as `failed` (a dead-letter state visible on the dashboard).
"""
from __future__ import annotations

import logging
import os
import socket
import uuid
from dataclasses import dataclass
from typing import Any

import psycopg

from . import db
from .config import get_settings

log = logging.getLogger(__name__)
WORKER_ID = f"{socket.gethostname()}:{os.getpid()}"


@dataclass
class Job:
    id: int
    kind: str
    payload: dict
    attempts: int
    max_attempts: int
    group_key: str | None
    lease: str = ""   # unique per claim: a reclaimed job gets a new lease, the old holder loses its rights


def enqueue(
    kind: str,
    payload: dict,
    *,
    group_key: str | None = None,
    dedup_key: str | None = None,
    priority: int = 100,
    delay_seconds: float = 0,
    supersede: bool = False,
    conn: psycopg.Connection | None = None,
) -> int | None:
    """Insert a job. Returns its id, or None if dedup_key already existed."""

    def _do(c: psycopg.Connection) -> int | None:
        if supersede and group_key:
            cancel_group(group_key, reason="superseded", conn=c)
        row = c.execute(
            """
            INSERT INTO jobs (kind, payload, group_key, dedup_key, priority, max_attempts, run_after)
            VALUES (%s, %s, %s, %s, %s, %s, now() + make_interval(secs => %s))
            ON CONFLICT (dedup_key) WHERE dedup_key IS NOT NULL DO NOTHING
            RETURNING id
            """,
            (kind, db.json(payload), group_key, dedup_key, priority, get_settings().job_max_attempts, delay_seconds),
        ).fetchone()
        return row["id"] if row else None

    if conn is not None:
        return _do(conn)
    with db.tx() as c:
        return _do(c)


def cancel_group(group_key: str, *, reason: str, conn: psycopg.Connection) -> int:
    """Cancel queued *and* running jobs in a group. Running workers notice via
    is_cancelled() at their next checkpoint and abandon work cooperatively."""
    return conn.execute(
        """
        UPDATE jobs SET status = 'cancelled', last_error = %s, finished_at = now()
        WHERE group_key = %s AND status IN ('queued', 'running')
        """,
        (reason, group_key),
    ).rowcount


def claim(kinds: list[str] | None = None) -> Job | None:
    lease = get_settings().job_lease_seconds
    token = f"{WORKER_ID}:{uuid.uuid4().hex[:12]}"
    with db.tx() as c:
        row = c.execute(
            """
            WITH next AS (
                SELECT id FROM jobs
                WHERE ((status = 'queued' AND run_after <= now())
                       OR (status = 'running' AND locked_until < now()))   -- expired lease: worker died
                  AND (%(kinds)s::text[] IS NULL OR kind = ANY(%(kinds)s::text[]))
                ORDER BY priority, run_after, id
                FOR UPDATE SKIP LOCKED
                LIMIT 1
            )
            UPDATE jobs j SET status = 'running', attempts = j.attempts + 1,
                   locked_by = %(me)s, locked_until = now() + make_interval(secs => %(lease)s),
                   started_at = COALESCE(j.started_at, now())
            FROM next WHERE j.id = next.id
            RETURNING j.id, j.kind, j.payload, j.attempts, j.max_attempts, j.group_key
            """,
            {"kinds": kinds, "me": token, "lease": lease},
        ).fetchone()
    if not row:
        return None
    return Job(row["id"], row["kind"], row["payload"], row["attempts"], row["max_attempts"], row["group_key"], token)


def heartbeat(job: Job) -> bool:
    """Extend our lease. False means we no longer own the job (cancelled, or
    reclaimed by another worker after our lease expired): stop working on it."""
    n = db.execute(
        "UPDATE jobs SET locked_until = now() + make_interval(secs => %s) "
        "WHERE id = %s AND status = 'running' AND locked_by = %s",
        (get_settings().job_lease_seconds, job.id, job.lease),
    )
    return n > 0


def is_cancelled(job: Job | int) -> bool:
    """True if the job was cancelled (superseded) or, for a Job, if we lost its lease."""
    if isinstance(job, Job):
        row = db.fetchone("SELECT status, locked_by FROM jobs WHERE id = %s", (job.id,))
        return not row or row["status"] != "running" or row["locked_by"] != job.lease
    row = db.fetchone("SELECT status FROM jobs WHERE id = %s", (job,))
    return bool(row and row["status"] == "cancelled")


def complete(job: Job) -> bool:
    return db.execute(
        "UPDATE jobs SET status = 'done', finished_at = now(), locked_until = NULL "
        "WHERE id = %s AND status = 'running' AND locked_by = %s",
        (job.id, job.lease),
    ) > 0


def release(job: Job) -> None:
    """Give a job back without penalty (worker shutting down)."""
    db.execute(
        "UPDATE jobs SET status = 'queued', run_after = now(), attempts = greatest(attempts - 1, 0), "
        "locked_until = NULL, locked_by = NULL WHERE id = %s AND status = 'running' AND locked_by = %s",
        (job.id, job.lease),
    )


def fail(job: Job, error: str, *, retryable: bool = True, retry_after: float | None = None) -> str:
    """Record a failure; returns the new status ('queued' for retry or 'failed')."""
    if retryable and job.attempts < job.max_attempts:
        backoff = retry_after if retry_after is not None else min(600, 5 * 2 ** (job.attempts - 1))
        n = db.execute(
            """UPDATE jobs SET status = 'queued', last_error = %s, locked_until = NULL, locked_by = NULL,
                   run_after = now() + make_interval(secs => %s)
               WHERE id = %s AND status = 'running' AND locked_by = %s""",
            (error[:4000], backoff, job.id, job.lease),
        )
        return "queued" if n else "lost"
    n = db.execute(
        "UPDATE jobs SET status = 'failed', last_error = %s, finished_at = now(), locked_until = NULL "
        "WHERE id = %s AND status = 'running' AND locked_by = %s",
        (error[:4000], job.id, job.lease),
    )
    return "failed" if n else "lost"


def stats() -> dict[str, Any]:
    rows = db.fetchall("SELECT status, count(*) AS n FROM jobs GROUP BY status")
    out = {r["status"]: r["n"] for r in rows}
    oldest = db.fetchone(
        "SELECT EXTRACT(EPOCH FROM now() - min(run_after)) AS age FROM jobs WHERE status = 'queued' AND run_after <= now()"
    )
    out["oldest_queued_seconds"] = float(oldest["age"]) if oldest and oldest["age"] is not None else 0.0
    return out
