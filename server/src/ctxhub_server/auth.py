"""Optional API-key auth and commit attribution."""

from __future__ import annotations

import hmac

from fastapi import Request

from .errors import Unauthorized


def _presented_key(request: Request) -> str | None:
    key = request.headers.get("x-api-key")
    if key:
        return key
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return None


def require_auth(request: Request) -> None:
    """Router dependency: reject requests without a valid key when auth is enabled."""
    settings = request.app.state.settings
    if not settings.auth_enabled:
        request.state.key_name = None
        return
    presented = _presented_key(request) or ""
    for key, name in settings.api_key_map.items():
        if hmac.compare_digest(key.encode(), presented.encode()):
            request.state.key_name = name
            return
    raise Unauthorized("Missing or invalid API key (send X-API-Key or Authorization: Bearer).")


def actor(request: Request) -> str:
    """Commit author: ``X-Ctxhub-Actor`` header, else the API key name, else 'anonymous'."""
    explicit = (request.headers.get("x-ctxhub-actor") or "").strip()
    key_name = getattr(request.state, "key_name", None)
    return (explicit or key_name or "anonymous")[:200]
