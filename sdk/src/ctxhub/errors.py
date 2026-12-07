"""SDK exceptions, mapped from HTTP status codes."""

from __future__ import annotations

from typing import Any


class CtxhubError(Exception):
    """Base error. ``payload`` holds the server's JSON error body when available."""

    def __init__(self, message: str, *, status_code: int | None = None, payload: dict[str, Any] | None = None):
        super().__init__(message)
        self.status_code = status_code
        self.payload = payload or {}


class AuthError(CtxhubError):
    pass


class NotFoundError(CtxhubError):
    pass


class ValidationError(CtxhubError):
    pass


class ConflictError(CtxhubError):
    """409: the parent commit is stale (or paths conflict when rebasing)."""

    @property
    def head_commit_hash(self) -> str | None:
        return self.payload.get("head_commit_hash")

    @property
    def conflicting_paths(self) -> list[str]:
        return list(self.payload.get("conflicting_paths") or [])


def error_for(status: int, message: str, payload: dict[str, Any]) -> CtxhubError:
    cls: type[CtxhubError] = {
        401: AuthError,
        403: AuthError,
        404: NotFoundError,
        409: ConflictError,
        422: ValidationError,
    }.get(status, CtxhubError)
    return cls(message, status_code=status, payload=payload)
