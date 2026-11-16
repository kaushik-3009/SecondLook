"""Postgres access: a small connection pool and an idempotent migration runner."""
from __future__ import annotations

import atexit
import logging
from contextlib import contextmanager
from importlib import resources
from typing import Any, Iterator

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from .config import get_settings

log = logging.getLogger(__name__)
_pool: ConnectionPool | None = None


def pool() -> ConnectionPool:
    global _pool
    if _pool is None:
        _pool = ConnectionPool(
            get_settings().database_url,
            min_size=1,
            max_size=10,
            kwargs={"row_factory": dict_row, "autocommit": False},
            open=True,
        )
        atexit.register(close_pool)
    return _pool


def close_pool() -> None:
    global _pool
    if _pool is not None:
        _pool.close()
        _pool = None


@contextmanager
def tx() -> Iterator[psycopg.Connection]:
    """A transaction: commits on success, rolls back on exception."""
    with pool().connection() as conn:
        with conn.transaction():
            yield conn


def fetchone(sql: str, params: Any = None) -> dict | None:
    with tx() as c:
        return c.execute(sql, params).fetchone()


def fetchall(sql: str, params: Any = None) -> list[dict]:
    with tx() as c:
        return c.execute(sql, params).fetchall()


def execute(sql: str, params: Any = None) -> int:
    with tx() as c:
        return c.execute(sql, params).rowcount


def json(v: Any) -> Jsonb:
    return Jsonb(v)


def migrate() -> list[str]:
    """Apply every migrations/*.sql not yet recorded. Safe to run concurrently
    (guarded by an advisory lock) and on every boot."""
    applied: list[str] = []
    files = sorted(
        p for p in resources.files("secondlook.migrations").iterdir() if p.name.endswith(".sql")
    )
    with tx() as c:
        c.execute("SELECT pg_advisory_xact_lock(727274)")
        c.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations (version TEXT PRIMARY KEY, applied_at TIMESTAMPTZ DEFAULT now())"
        )
        done = {r["version"] for r in c.execute("SELECT version FROM schema_migrations").fetchall()}
        for f in files:
            if f.name in done:
                continue
            log.info("applying migration %s", f.name)
            c.execute(f.read_text())
            c.execute("INSERT INTO schema_migrations(version) VALUES (%s)", (f.name,))
            applied.append(f.name)
    return applied
