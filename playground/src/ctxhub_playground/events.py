"""Hub webhook receiver state: self-registration, signature verification, live feed."""

from __future__ import annotations

import hashlib
import hmac
import itertools
import logging
import threading
import time
from collections import deque
from datetime import UTC, datetime
from typing import Any

from ctxhub import Client, CtxhubError

log = logging.getLogger(__name__)


class HubEvents:
    def __init__(self, maxlen: int = 200) -> None:
        self._events: deque[dict[str, Any]] = deque(maxlen=maxlen)
        self._seen: deque[str] = deque(maxlen=1000)
        self._lock = threading.Lock()
        self._seq = itertools.count(1)
        self.secret: str | None = None
        self.webhook_id: str | None = None
        self.callback_url: str | None = None
        self.registration_error: str | None = None

    # ------------------------------------------------------------------ registration
    def register(self, hub: Client, callback_url: str) -> None:
        """Ensure a hub webhook points at us; keep its signing secret."""
        self.callback_url = callback_url
        hook = next((h for h in hub.list_webhooks() if h.url == callback_url), None)
        if hook is None:
            hook = hub.create_webhook(callback_url, description="ctxhub playground live activity feed")
            secret = hook.secret
        else:
            secret = hub.get_webhook_secret(str(hook.id))
        self.webhook_id, self.secret, self.registration_error = str(hook.id), secret, None
        log.info("registered hub webhook %s → %s", hook.id, callback_url)

    def register_in_background(self, hub: Client, callback_url: str, attempts: int = 30) -> threading.Thread:
        def run() -> None:
            for i in range(attempts):
                try:
                    self.register(hub, callback_url)
                    return
                except CtxhubError as exc:
                    self.registration_error = str(exc)
                    time.sleep(min(2 * (i + 1), 10))

        t = threading.Thread(target=run, name="webhook-register", daemon=True)
        t.start()
        return t

    # ------------------------------------------------------------------ receiving
    def verify(self, body: bytes, signature: str | None) -> bool:
        if not self.secret or not signature:
            return False
        expected = "sha256=" + hmac.new(self.secret.encode(), body, hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, signature)

    def add(self, event: dict[str, Any]) -> bool:
        """Store an event; returns False for duplicates (deliveries are at-least-once)."""
        with self._lock:
            event_id = str(event.get("id"))
            if event_id in self._seen:
                return False
            self._seen.append(event_id)
            self._events.append({"seq": next(self._seq), "received_at": datetime.now(UTC).isoformat(), "event": event})
            return True

    def list(self, after: int = 0) -> list[dict[str, Any]]:
        with self._lock:
            return [e for e in self._events if e["seq"] > after]

    def status(self) -> dict[str, Any]:
        return {
            "registered": self.secret is not None,
            "webhook_id": self.webhook_id,
            "callback_url": self.callback_url,
            "error": self.registration_error,
        }
