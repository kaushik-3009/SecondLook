"""Token-bucket rate limiting per GitHub installation.

GitHub's limits are per installation (5k-15k requests/hour) plus secondary
limits on content-creating requests. We keep a bucket per installation in
Postgres so every worker process shares the same budget, and additionally
honour GitHub's own signals: when a response says `x-ratelimit-remaining: 0`
or returns 403/429 with `retry-after`, we block the bucket until reset.
"""
from __future__ import annotations

import threading
import time
from typing import Protocol

from .. import db


class Bucket(Protocol):
    def acquire(self, installation_id: int, cost: float = 1.0) -> float: ...
    def block_until(self, installation_id: int, epoch: float) -> None: ...


class MemoryTokenBucket:
    """Single-process bucket (used in tests and the offline bench runner)."""

    def __init__(self, capacity: float, refill_per_sec: float, clock=time.monotonic, sleep=time.sleep):
        self.capacity, self.rate = capacity, refill_per_sec
        self.clock, self.sleep = clock, sleep
        self._state: dict[int, tuple[float, float]] = {}
        self._blocked: dict[int, float] = {}
        self._lock = threading.Lock()

    def try_acquire(self, installation_id: int, cost: float = 1.0) -> float:
        """Take tokens if available. Returns 0 on success, else seconds to wait."""
        with self._lock:
            now = self.clock()
            blocked = self._blocked.get(installation_id, 0) - time.time()
            if blocked > 0:
                return blocked
            tokens, last = self._state.get(installation_id, (self.capacity, now))
            tokens = min(self.capacity, tokens + (now - last) * self.rate)
            if tokens >= cost:
                self._state[installation_id] = (tokens - cost, now)
                return 0.0
            self._state[installation_id] = (tokens, now)
            return (cost - tokens) / self.rate

    def acquire(self, installation_id: int, cost: float = 1.0) -> float:
        waited = 0.0
        while (w := self.try_acquire(installation_id, cost)) > 0:
            self.sleep(w)
            waited += w
        return waited

    def block_until(self, installation_id: int, epoch: float) -> None:
        with self._lock:
            self._blocked[installation_id] = max(self._blocked.get(installation_id, 0), epoch)


class PostgresTokenBucket:
    """Cross-process bucket. The refill+take is a single atomic UPDATE."""

    def __init__(self, capacity: float, refill_per_sec: float, sleep=time.sleep):
        self.capacity, self.rate, self.sleep = capacity, refill_per_sec, sleep

    def try_acquire(self, installation_id: int, cost: float = 1.0) -> float:
        with db.tx() as c:
            c.execute(
                "INSERT INTO gh_rate_buckets (installation_id, tokens) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                (installation_id, self.capacity),
            )
            row = c.execute(
                """
                SELECT tokens, EXTRACT(EPOCH FROM now() - updated_at) AS dt,
                       EXTRACT(EPOCH FROM blocked_until - now()) AS blocked
                FROM gh_rate_buckets WHERE installation_id = %s FOR UPDATE
                """,
                (installation_id,),
            ).fetchone()
            if row["blocked"] is not None and float(row["blocked"]) > 0:
                return float(row["blocked"])
            tokens = min(self.capacity, float(row["tokens"]) + float(row["dt"]) * self.rate)
            if tokens >= cost:
                c.execute(
                    "UPDATE gh_rate_buckets SET tokens = %s, updated_at = now() WHERE installation_id = %s",
                    (tokens - cost, installation_id),
                )
                return 0.0
            c.execute(
                "UPDATE gh_rate_buckets SET tokens = %s, updated_at = now() WHERE installation_id = %s",
                (tokens, installation_id),
            )
            return (cost - tokens) / self.rate

    def acquire(self, installation_id: int, cost: float = 1.0) -> float:
        waited = 0.0
        while (w := self.try_acquire(installation_id, cost)) > 0:
            w = min(w, 60.0)
            self.sleep(w)
            waited += w
        return waited

    def block_until(self, installation_id: int, epoch: float) -> None:
        db.execute(
            """
            INSERT INTO gh_rate_buckets (installation_id, tokens, blocked_until)
            VALUES (%s, 0, to_timestamp(%s))
            ON CONFLICT (installation_id) DO UPDATE
               SET blocked_until = GREATEST(COALESCE(gh_rate_buckets.blocked_until, to_timestamp(0)), EXCLUDED.blocked_until)
            """,
            (installation_id, epoch),
        )
