"""Conversation threads: *runtime state*, kept in the playground's own Postgres schema.

This is the "store backend" half of the Context Hub vs. store split: threads are
per-session data, while instructions, skills and durable memory live in the hub.
Each runtime keeps its threads in its own schema (``playground`` for the classic
agent, ``deepagent`` for the Deep Agents runtime).
"""

from __future__ import annotations

import re
import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

SCHEMA = """
CREATE SCHEMA IF NOT EXISTS {schema};
CREATE TABLE IF NOT EXISTS {schema}.threads (
    id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    agent         text NOT NULL,
    version       text NOT NULL DEFAULT 'latest',
    title         text NOT NULL DEFAULT 'New conversation',
    api_messages  jsonb NOT NULL DEFAULT '[]'::jsonb,
    transcript    jsonb NOT NULL DEFAULT '[]'::jsonb,
    created_at    timestamptz NOT NULL DEFAULT now(),
    updated_at    timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS threads_agent_idx ON {schema}.threads (agent, updated_at DESC);
"""
_IDENT = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")


class ThreadStore:
    def __init__(self, url: str, schema: str = "playground") -> None:
        if not _IDENT.match(schema):
            raise ValueError(f"invalid schema name {schema!r}")
        self.url = url
        self.schema = schema
        self._table = f"{schema}.threads"
        self._pool: ConnectionPool | None = None
        self._locks: dict[uuid.UUID, threading.Lock] = {}
        self._locks_guard = threading.Lock()

    def open(self) -> None:
        if self._pool is None:
            self._pool = ConnectionPool(self.url, min_size=1, max_size=5, kwargs={"row_factory": dict_row}, open=False)
            self._pool.open(wait=True, timeout=30)
            with self._pool.connection() as conn:
                conn.execute("SELECT pg_advisory_xact_lock(7473)")
                conn.execute(SCHEMA.format(schema=self.schema))

    def close(self) -> None:
        if self._pool is not None:
            self._pool.close()
            self._pool = None

    @contextmanager
    def _tx(self) -> Iterator[Any]:
        assert self._pool is not None, "ThreadStore.open() not called"
        with self._pool.connection() as conn:
            yield conn

    def lock(self, thread_id: uuid.UUID) -> threading.Lock:
        """One turn at a time per thread (single-process playground)."""
        with self._locks_guard:
            return self._locks.setdefault(thread_id, threading.Lock())

    def create(self, agent: str, version: str = "latest") -> dict[str, Any]:
        with self._tx() as conn:
            return conn.execute(
                f"INSERT INTO {self._table} (agent, version) VALUES (%s, %s) RETURNING *", (agent, version)
            ).fetchone()

    def get(self, thread_id: uuid.UUID) -> dict[str, Any] | None:
        with self._tx() as conn:
            return conn.execute(f"SELECT * FROM {self._table} WHERE id = %s", (thread_id,)).fetchone()

    def list(self, agent: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        with self._tx() as conn:
            return conn.execute(
                f"""
                SELECT id, agent, version, title, created_at, updated_at, jsonb_array_length(transcript) AS n_items
                FROM {self._table}
                WHERE (%(agent)s::text IS NULL OR agent = %(agent)s)
                ORDER BY updated_at DESC LIMIT %(limit)s
                """,
                {"agent": agent, "limit": limit},
            ).fetchall()

    def save(
        self,
        thread_id: uuid.UUID,
        *,
        api_messages: list[dict[str, Any]],
        transcript: list[dict[str, Any]],
        title: str | None = None,
        version: str | None = None,
    ) -> None:
        with self._tx() as conn:
            conn.execute(
                f"""
                UPDATE {self._table}
                   SET api_messages = %s, transcript = %s, title = COALESCE(%s, title),
                       version = COALESCE(%s, version), updated_at = now()
                 WHERE id = %s
                """,
                (Jsonb(api_messages), Jsonb(transcript), title, version, thread_id),
            )

    def update(self, thread_id: uuid.UUID, *, title: str | None = None, version: str | None = None) -> dict[str, Any] | None:
        with self._tx() as conn:
            return conn.execute(
                f"""
                UPDATE {self._table} SET title = COALESCE(%s, title), version = COALESCE(%s, version),
                       updated_at = now() WHERE id = %s RETURNING *
                """,
                (title, version, thread_id),
            ).fetchone()

    def delete(self, thread_id: uuid.UUID) -> None:
        with self._tx() as conn:
            conn.execute(f"DELETE FROM {self._table} WHERE id = %s", (thread_id,))
