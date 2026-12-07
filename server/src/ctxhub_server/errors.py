"""Domain errors, mapped to HTTP responses in ``main.py``."""

from __future__ import annotations

from typing import Any


class HubError(Exception):
    status_code = 400
    code = "bad_request"

    def __init__(self, message: str, **extra: Any) -> None:
        super().__init__(message)
        self.message = message
        self.extra = extra

    def to_dict(self) -> dict[str, Any]:
        return {"error": self.code, "message": self.message, **self.extra}


class ValidationFailed(HubError):
    status_code = 422
    code = "validation_error"


class NotFound(HubError):
    status_code = 404
    code = "not_found"


class Conflict(HubError):
    status_code = 409
    code = "conflict"


class Unauthorized(HubError):
    status_code = 401
    code = "unauthorized"
