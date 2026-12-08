"""Shared pytest fixtures: a ctxhub app on a dedicated test database.

Set ``CTXHUB_TEST_DATABASE_URL`` to point the suites at another Postgres.
"""

from __future__ import annotations

import os
import socket
import threading
import time
from collections.abc import Iterator

import psycopg
import psycopg.conninfo
import psycopg.sql
import pytest
import uvicorn
from ctxhub_server.config import Settings
from ctxhub_server.main import create_app
from fastapi.testclient import TestClient

TEST_DB = os.environ.get(
    "CTXHUB_TEST_DATABASE_URL", "postgresql://ctxhub:ctxhub@localhost:5432/ctxhub_test"
)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _ensure_database(url: str) -> None:
    """Create the test database if it doesn't exist (the role needs CREATEDB)."""
    info = psycopg.conninfo.conninfo_to_dict(url)
    name = info.get("dbname")
    try:
        psycopg.connect(url).close()
        return
    except psycopg.OperationalError:
        pass
    admin = psycopg.conninfo.make_conninfo(url, dbname="postgres")
    with psycopg.connect(admin, autocommit=True) as conn:
        conn.execute(psycopg.sql.SQL("CREATE DATABASE {}").format(psycopg.sql.Identifier(name)))


@pytest.fixture(scope="session")
def hub_settings() -> Settings:
    _ensure_database(TEST_DB)
    return Settings(database_url=TEST_DB, webhook_worker=False, public_url="http://ui.test")


@pytest.fixture(scope="session")
def hub_app(hub_settings: Settings):
    app = create_app(hub_settings, start_worker=False)
    with TestClient(app):  # runs lifespan: pool + migrations
        yield app


@pytest.fixture()
def clean_db(hub_app) -> None:
    with psycopg.connect(TEST_DB, autocommit=True) as conn:
        conn.execute(
            "TRUNCATE repos, commits, tree_entries, tags, tag_events, blobs, webhooks, webhook_deliveries CASCADE"
        )
        conn.execute("DROP SCHEMA IF EXISTS playground CASCADE")
        conn.execute("DROP SCHEMA IF EXISTS deepagent CASCADE")


@pytest.fixture()
def client(hub_app, clean_db) -> Iterator[TestClient]:
    """In-process HTTP client for the hub (it is an ``httpx.Client``)."""
    with TestClient(hub_app, base_url="http://hub.test") as c:
        yield c


@pytest.fixture(scope="session")
def live_hub(hub_settings: Settings) -> Iterator[str]:
    """The hub served by a real uvicorn on a free port (for SDKs that use their own HTTP stack)."""
    port = _free_port()
    app = create_app(hub_settings, start_worker=False)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 15
    while not server.started:
        if time.time() > deadline:
            raise RuntimeError("live hub did not start")
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=5)
