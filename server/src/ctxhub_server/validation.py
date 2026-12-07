"""Validation and normalisation of identifiers, paths and tag names."""

from __future__ import annotations

import re

from .errors import ValidationFailed

HANDLE_RE = re.compile(r"^[a-z][a-z0-9-_]{0,99}$")
TAG_RE = re.compile(r"^[a-z][a-z0-9._-]{0,63}$")
HEX_RE = re.compile(r"^[0-9a-f]{4,64}$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
RESERVED_TAGS = {"latest"}
MAX_PATH_LEN = 512


def validate_handle(value: str, what: str = "repo_handle") -> str:
    if not HANDLE_RE.match(value or ""):
        raise ValidationFailed(f"Invalid {what} {value!r}: must match {HANDLE_RE.pattern}.")
    return value


def validate_tag(name: str) -> str:
    if name in RESERVED_TAGS:
        raise ValidationFailed(f"Tag {name!r} is reserved.")
    if not TAG_RE.match(name or ""):
        raise ValidationFailed(f"Invalid tag {name!r}: must match {TAG_RE.pattern}.")
    return name


def normalize_path(path: str) -> str:
    """Return a canonical relative POSIX path or raise.

    A leading ``/`` is stripped so ``/memories/x.md`` (deep-agent mount style)
    and ``memories/x.md`` address the same file.
    """
    if not isinstance(path, str):
        raise ValidationFailed("Path must be a string.")
    p = path.strip().replace("\\", "/").lstrip("/")
    if not p or len(p) > MAX_PATH_LEN:
        raise ValidationFailed(f"Invalid path {path!r}: empty or longer than {MAX_PATH_LEN}.")
    if _CONTROL.search(p):
        raise ValidationFailed(f"Invalid path {path!r}: control characters are not allowed.")
    segments = p.split("/")
    for seg in segments:
        if seg in ("", ".", ".."):
            raise ValidationFailed(f"Invalid path {path!r}: empty, '.' or '..' segment.")
        if len(seg) > 255:
            raise ValidationFailed(f"Invalid path {path!r}: segment longer than 255.")
    return "/".join(segments)


def check_nesting(paths: set[str]) -> None:
    """No entry may live *inside* another entry (e.g. a file under a link mount)."""
    for p in paths:
        parts = p.split("/")
        for i in range(1, len(parts)):
            prefix = "/".join(parts[:i])
            if prefix in paths:
                raise ValidationFailed(
                    f"Path {p!r} is nested under entry {prefix!r}; an entry can't be both a file and a folder.",
                    path=p,
                )
