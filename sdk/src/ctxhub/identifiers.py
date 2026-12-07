"""Identifier grammar shared with LangSmith: ``name``, ``owner/name``, ``owner/name:version``."""

from __future__ import annotations

from typing import NamedTuple


class Identifier(NamedTuple):
    owner: str  # "-" = the server's default owner
    name: str
    version: str | None  # tag, commit hash prefix, or None for latest

    @property
    def path(self) -> str:
        return f"{self.owner}/{self.name}"

    def __str__(self) -> str:
        return self.path + (f":{self.version}" if self.version else "")


def parse_identifier(identifier: str) -> Identifier:
    if not identifier or identifier.count("/") > 1 or identifier.startswith("/") or identifier.endswith("/"):
        raise ValueError(f"Invalid identifier {identifier!r}; expected name, owner/name or owner/name:version.")
    base, _, version = identifier.partition(":")
    if "/" in base:
        owner, name = base.split("/", 1)
    else:
        owner, name = "-", base
    if not owner or not name:
        raise ValueError(f"Invalid identifier {identifier!r}.")
    if version in ("", "latest"):
        version = None
    return Identifier(owner, name, version)
