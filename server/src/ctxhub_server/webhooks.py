"""Commit webhooks: transactional outbox + background delivery with HMAC signatures.

Event envelope mirrors LangSmith's ``context_hub.commit.created.v1`` so existing
consumers port easily. Delivery is at-least-once; receivers dedupe on ``id``.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import secrets
import threading
import uuid
from datetime import UTC, datetime
from typing import Any

import httpx
import psycopg
from psycopg.types.json import Jsonb

log = logging.getLogger(__name__)

EVENT_COMMIT_CREATED = "context_hub.commit.created.v1"
EVENT_PING = "ping"
SIGNATURE_HEADER = "X-Ctxhub-Signature"
MAX_ATTEMPTS = 4
BACKOFF_SECONDS = [1, 5, 25]  # delay after attempt 1, 2, 3
RETRY_STATUS = {408, 425, 429}
LEASE_SECONDS = 60
PROTECTED_HEADERS = {"content-type", SIGNATURE_HEADER.lower(), "x-ctxhub-event", "x-ctxhub-delivery"}


def new_secret() -> str:
    return "whsec_" + secrets.token_urlsafe(32)


def sign(secret: str, body: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


def verify(secret: str, body: bytes, signature: str | None) -> bool:
    return bool(signature) and hmac.compare_digest(sign(secret, body), signature or "")


def _body(event_type: str, data: dict[str, Any]) -> tuple[uuid.UUID, str]:
    event_id = uuid.uuid4()
    envelope = {
        "id": str(event_id),
        "type": event_type,
        "created": int(datetime.now(UTC).timestamp()),
        "data": data,
    }
    return event_id, json.dumps(envelope, separators=(",", ":"), ensure_ascii=False, default=str)


def enqueue_commit_event(
    conn: psycopg.Connection,
    *,
    repo: dict[str, Any],
    commit: dict[str, Any],
    parent_hash: str | None,
    files_changed: list[dict[str, str]],
    url: str,
) -> int:
    """Insert one pending delivery per matching webhook (same transaction as the commit)."""
    full_name = f"{repo['owner']}/{repo['handle']}"
    hooks = conn.execute(
        "SELECT id FROM webhooks WHERE is_active AND (repo_filter IS NULL OR repo_filter = %s)",
        (full_name,),
    ).fetchall()
    if not hooks:
        return 0
    data_commit: dict[str, Any] = {
        "repo_id": str(repo["id"]),
        "repo_owner": repo["owner"],
        "repo_handle": repo["handle"],
        "repo_type": repo["repo_type"],
        "commit_id": str(commit["id"]),
        "commit_hash": commit["commit_hash"],
        "created_at": commit["created_at"].isoformat().replace("+00:00", "Z"),
        "created_by": commit["created_by"],
        "message": commit["message"],
        "url": url,
        "files_changed": files_changed,
    }
    if parent_hash:
        data_commit["parent_commit_hash"] = parent_hash
    event_id, body = _body(EVENT_COMMIT_CREATED, {"commit": data_commit})
    conn.cursor().executemany(
        "INSERT INTO webhook_deliveries (webhook_id, event_id, event_type, body) VALUES (%s, %s, %s, %s)",
        [(h["id"], event_id, EVENT_COMMIT_CREATED, body) for h in hooks],
    )
    conn.execute("NOTIFY ctxhub_webhooks")
    return len(hooks)


def enqueue_ping(conn: psycopg.Connection, webhook_id: uuid.UUID) -> uuid.UUID:
    event_id, body = _body(EVENT_PING, {"webhook_id": str(webhook_id), "message": "ctxhub webhook test"})
    conn.execute(
        "INSERT INTO webhook_deliveries (webhook_id, event_id, event_type, body) VALUES (%s, %s, %s, %s)",
        (webhook_id, event_id, EVENT_PING, body),
    )
    conn.execute("NOTIFY ctxhub_webhooks")
    return event_id


# --------------------------------------------------------------------------- CRUD
def create_webhook(
    conn: psycopg.Connection,
    *,
    url: str,
    headers: dict[str, str] | None,
    repo_filter: str | None,
    description: str = "",
) -> dict[str, Any]:
    return conn.execute(
        """
        INSERT INTO webhooks (url, headers, secret, repo_filter, description)
        VALUES (%s, %s, %s, %s, %s) RETURNING *
        """,
        (url, Jsonb(_clean_headers(headers)), new_secret(), repo_filter or None, description or ""),
    ).fetchone()


def update_webhook(conn: psycopg.Connection, hook_id: uuid.UUID, **fields: Any) -> dict[str, Any] | None:
    updates = {k: v for k, v in fields.items() if v is not None}
    if "headers" in updates:
        updates["headers"] = Jsonb(_clean_headers(updates["headers"]))
    if "repo_filter" in updates and updates["repo_filter"] == "":
        updates["repo_filter"] = None
    if not updates:
        return conn.execute("SELECT * FROM webhooks WHERE id = %s", (hook_id,)).fetchone()
    sets = ", ".join(f"{k} = %({k})s" for k in updates)
    return conn.execute(
        f"UPDATE webhooks SET {sets}, updated_at = now() WHERE id = %(id)s RETURNING *",
        {**updates, "id": hook_id},
    ).fetchone()


def roll_secret(conn: psycopg.Connection, hook_id: uuid.UUID) -> dict[str, Any] | None:
    return conn.execute(
        "UPDATE webhooks SET secret = %s, updated_at = now() WHERE id = %s RETURNING *",
        (new_secret(), hook_id),
    ).fetchone()


def _clean_headers(headers: dict[str, str] | None) -> dict[str, str]:
    return {
        str(k): str(v) for k, v in (headers or {}).items() if str(k).lower() not in PROTECTED_HEADERS
    }


# --------------------------------------------------------------------------- delivery
def deliver_due(db: Any, client: httpx.Client, *, limit: int = 20) -> int:
    """Deliver due events once. Returns the number of attempts made.

    Rows are *leased* (next_attempt_at pushed forward) in a short transaction so
    HTTP calls never hold row locks; several workers can run concurrently.
    """
    with db.transaction() as conn:
        rows = conn.execute(
            f"""
            UPDATE webhook_deliveries d
               SET next_attempt_at = now() + interval '{LEASE_SECONDS} seconds'
             WHERE d.id IN (
                   SELECT id FROM webhook_deliveries
                    WHERE status = 'pending' AND next_attempt_at <= now()
                    ORDER BY created_at
                    LIMIT %s
                    FOR UPDATE SKIP LOCKED)
            RETURNING d.id, d.webhook_id, d.event_id, d.event_type, d.body, d.attempts
            """,
            (limit,),
        ).fetchall()
        hooks = {}
        if rows:
            hooks = {
                h["id"]: h
                for h in conn.execute(
                    "SELECT id, url, headers, secret FROM webhooks WHERE id = ANY(%s)",
                    ([r["webhook_id"] for r in rows],),
                ).fetchall()
            }
    for row in rows:
        hook = hooks.get(row["webhook_id"])
        if hook is None:
            continue
        status_code, error, retryable = _attempt(client, hook, row)
        attempts = row["attempts"] + 1
        if error is None:
            new_status, delay = "succeeded", None
        elif retryable and attempts < MAX_ATTEMPTS:
            new_status, delay = "pending", BACKOFF_SECONDS[min(attempts - 1, len(BACKOFF_SECONDS) - 1)]
        else:
            new_status, delay = "failed", None
        with db.transaction() as conn:
            conn.execute(
                """
                UPDATE webhook_deliveries
                   SET status = %s, attempts = %s, last_status_code = %s, last_error = %s,
                       next_attempt_at = CASE WHEN %s::int IS NULL THEN next_attempt_at
                                              ELSE now() + make_interval(secs => %s::int) END,
                       updated_at = now()
                 WHERE id = %s
                """,
                (new_status, attempts, status_code, error, delay, delay, row["id"]),
            )
    return len(rows)


def _attempt(client: httpx.Client, hook: dict[str, Any], row: dict[str, Any]) -> tuple[int | None, str | None, bool]:
    body = row["body"].encode("utf-8")
    headers = dict(hook["headers"] or {})
    headers.update(
        {
            "Content-Type": "application/json",
            SIGNATURE_HEADER: sign(hook["secret"], body),
            "X-Ctxhub-Event": row["event_type"],
            "X-Ctxhub-Delivery": str(row["event_id"]),
            "User-Agent": "ctxhub-webhooks/0.1",
        }
    )
    try:
        resp = client.post(hook["url"], content=body, headers=headers)
    except httpx.HTTPError as exc:
        return None, f"{type(exc).__name__}: {exc}"[:500], True
    if resp.status_code < 400:
        return resp.status_code, None, False
    retryable = resp.status_code in RETRY_STATUS or resp.status_code >= 500
    return resp.status_code, f"HTTP {resp.status_code}", retryable


class DeliveryWorker(threading.Thread):
    """Background thread that polls the outbox (woken early by NOTIFY)."""

    def __init__(self, db: Any, *, poll_interval: float = 0.5, timeout: float = 20.0) -> None:
        super().__init__(name="ctxhub-webhooks", daemon=True)
        self.db = db
        self.poll_interval = poll_interval
        self.timeout = timeout
        self._stop_event = threading.Event()

    def stop(self) -> None:
        self._stop_event.set()

    def run(self) -> None:
        with httpx.Client(timeout=self.timeout, follow_redirects=False) as client:
            while not self._stop_event.is_set():
                try:
                    n = deliver_due(self.db, client)
                except Exception:  # keep the worker alive on transient DB errors
                    log.exception("webhook delivery loop failed")
                    n = 0
                if n == 0:
                    self._stop_event.wait(self.poll_interval)
