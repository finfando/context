"""LangGraph checkpoints in Postgres (``langgraph-checkpoint-postgres``), in the ``deepagent`` schema.

A checkpoint holds the deep agent's thread state: messages, scratch files
(``StateBackend``) and todos. The connections use ``search_path=deepagent`` so the
saver's tables sit next to ``deepagent.threads`` and away from the hub's tables.
"""

from __future__ import annotations

from typing import Any

from langgraph.checkpoint.postgres import PostgresSaver
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool


class Checkpoints:
    def __init__(self, url: str, schema: str = "deepagent") -> None:
        self.url = url
        self.schema = schema
        self.pool: ConnectionPool | None = None
        self.saver: Any = None

    def open(self) -> None:
        """Open the pool and run the saver's migrations (the schema must exist: the thread store creates it)."""
        if self.pool is not None:
            return
        self.pool = ConnectionPool(
            self.url,
            min_size=1,
            max_size=8,
            open=False,
            # What PostgresSaver requires, plus our schema.
            kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row,
                    "options": f"-c search_path={self.schema}"},
        )
        self.pool.open(wait=True, timeout=30)
        with self.pool.connection() as conn:
            conn.execute("SELECT pg_advisory_lock(7474)")  # one migrator at a time
            try:
                self.saver = PostgresSaver(self.pool)
                self.saver.setup()
            finally:
                conn.execute("SELECT pg_advisory_unlock(7474)")

    def close(self) -> None:
        if self.pool is not None:
            self.pool.close()
            self.pool = None
            self.saver = None
