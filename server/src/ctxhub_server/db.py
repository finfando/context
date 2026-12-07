"""PostgreSQL access: a psycopg 3 connection pool plus a tiny SQL migration runner."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from importlib import resources

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

log = logging.getLogger(__name__)

# Arbitrary constant used as the advisory-lock key for migrations.
_MIGRATION_LOCK_KEY = 0x0C7C_4B0B


class Database:
    def __init__(self, url: str, *, min_size: int = 1, max_size: int = 10) -> None:
        self.url = url
        self.min_size = min_size
        self.max_size = max_size
        self._pool: ConnectionPool | None = None

    @property
    def pool(self) -> ConnectionPool:
        if self._pool is None:
            raise RuntimeError("Database is not open; call open() first (the app lifespan does this).")
        return self._pool

    def open(self) -> None:
        """Open a fresh pool (re-openable, so app lifespans can run more than once)."""
        if self._pool is not None:
            return
        self._pool = ConnectionPool(
            self.url,
            min_size=self.min_size,
            max_size=self.max_size,
            kwargs={"row_factory": dict_row, "autocommit": False},
            open=False,
        )
        self._pool.open(wait=True, timeout=30)

    def close(self) -> None:
        if self._pool is not None:
            self._pool.close()
            self._pool = None

    @contextmanager
    def transaction(self) -> Iterator[psycopg.Connection]:
        """Yield a connection in a transaction: committed on success, rolled back on error."""
        with self.pool.connection() as conn:
            yield conn

    def migrate(self) -> list[str]:
        """Apply pending ``migrations/*.sql`` files in order. Safe to run concurrently."""
        applied: list[str] = []
        files = sorted(
            (f for f in resources.files("ctxhub_server.migrations").iterdir() if f.name.endswith(".sql")),
            key=lambda f: f.name,
        )
        with self.transaction() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (_MIGRATION_LOCK_KEY,))
            conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations ("
                " name text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
            )
            done = {r["name"] for r in conn.execute("SELECT name FROM schema_migrations")}
            for f in files:
                if f.name in done:
                    continue
                log.info("applying migration %s", f.name)
                conn.execute(f.read_text(encoding="utf-8"))
                conn.execute("INSERT INTO schema_migrations (name) VALUES (%s)", (f.name,))
                applied.append(f.name)
        return applied
