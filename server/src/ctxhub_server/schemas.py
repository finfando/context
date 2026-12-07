"""Request models and response serialisers for the native API."""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Discriminator, Field, Tag

from .service import Entry


# --------------------------------------------------------------------------- requests
class FileEntryIn(BaseModel):
    type: Literal["file"] = "file"
    content: str


class LinkEntryIn(BaseModel):
    type: Literal["agent", "skill"]
    repo_handle: str
    owner: str | None = None
    #: Pin to a commit (hash prefix, tag or commit UUID). Omit to follow the target's latest.
    commit_hash: str | None = None
    commit_id: uuid.UUID | None = None


def _entry_kind(value: Any) -> str:
    kind = value.get("type", "file") if isinstance(value, dict) else getattr(value, "type", "file")
    return "file" if kind == "file" else "link"


#: A tree entry: ``{"content": ...}`` (type defaults to file) or a link ``{"type": "skill", ...}``.
EntryIn = Annotated[
    Annotated[FileEntryIn, Tag("file")] | Annotated[LinkEntryIn, Tag("link")],
    Discriminator(_entry_kind),
]


def entry_from_in(e: FileEntryIn | LinkEntryIn | None) -> Entry | None:
    if e is None:
        return None
    if isinstance(e, FileEntryIn):
        return Entry.file(e.content)
    pin = e.commit_hash or (str(e.commit_id) if e.commit_id else None)
    return Entry(type=e.type, owner=e.owner, repo_handle=e.repo_handle, commit_hash=pin)


class CommitIn(BaseModel):
    files: dict[str, EntryIn | None] = Field(
        description="Patch over the parent: path → entry. null deletes the path (or a whole folder)."
    )
    parent_commit: str | None = Field(
        default=None, description="Expected HEAD (hash prefix). Mismatch → 409 unless rebase."
    )
    message: str = ""
    rebase: bool = Field(
        default=False,
        description="If HEAD moved but none of the patched paths changed since parent_commit, apply on HEAD.",
    )


class RepoCreateIn(BaseModel):
    repo_handle: str
    repo_type: Literal["agent", "skill"]
    owner: str | None = None
    description: str = ""
    readme: str = ""
    tags: list[str] = []
    is_public: bool = False
    files: dict[str, EntryIn] | None = Field(default=None, description="Optional initial commit.")
    message: str | None = None


class RepoPatchIn(BaseModel):
    description: str | None = None
    readme: str | None = None
    tags: list[str] | None = None
    is_public: bool | None = None
    is_archived: bool | None = None


class TagIn(BaseModel):
    commit: str | None = Field(default=None, description="Version to point at (default: latest).")


class RestoreIn(BaseModel):
    commit: str
    keep_prefixes: list[str] | None = Field(
        default=None,
        description="Paths whose current state is kept. Default: ['memories'] for agents, [] for skills.",
    )
    message: str | None = None


class WebhookIn(BaseModel):
    url: str
    headers: dict[str, str] = {}
    repo_filter: str | None = Field(default=None, description="'owner/handle' or null for all repos.")
    description: str = ""


class WebhookPatchIn(BaseModel):
    url: str | None = None
    headers: dict[str, str] | None = None
    repo_filter: str | None = None
    description: str | None = None
    is_active: bool | None = None


# --------------------------------------------------------------------------- responses
def repo_out(r: dict[str, Any]) -> dict[str, Any]:
    head = None
    if r.get("head_commit_hash"):
        head = {
            "commit_hash": r["head_commit_hash"],
            "short_hash": r["head_commit_hash"][:8],
            "created_at": r.get("head_created_at"),
            "message": r.get("head_message"),
            "created_by": r.get("head_created_by"),
        }
    return {
        "id": r["id"],
        "owner": r["owner"],
        "handle": r["handle"],
        "repo_handle": r["handle"],
        "full_name": f"{r['owner']}/{r['handle']}",
        "repo_type": r["repo_type"],
        "description": r["description"],
        "readme": r["readme"],
        "tags": r["tags"],
        "is_public": r["is_public"],
        "is_archived": r["is_archived"],
        "num_commits": r["num_commits"],
        "created_at": r["created_at"],
        "updated_at": r["updated_at"],
        "head": head,
        "refs": [
            {
                "name": t["name"],
                "commit_hash": t["commit_hash"],
                "is_environment": t["is_environment"],
                "updated_at": t.get("updated_at"),
                "updated_by": t.get("updated_by"),
            }
            for t in r.get("refs", [])
        ],
    }


def commit_out(c: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": c["id"],
        "commit_hash": c["commit_hash"],
        "short_hash": c["commit_hash"][:8],
        "parent_commit_hash": c.get("parent_hash"),
        "seq": c["seq"],
        "message": c["message"],
        "created_by": c["created_by"],
        "created_at": c["created_at"],
        "files_changed": c["files_changed"],
        "tags": c.get("tags", []),
    }


def webhook_out(h: dict[str, Any], *, reveal: bool = False) -> dict[str, Any]:
    return {
        "id": h["id"],
        "url": h["url"],
        "header_names": sorted((h["headers"] or {}).keys()),
        "headers": h["headers"] if reveal else None,
        "repo_filter": h["repo_filter"],
        "description": h["description"],
        "is_active": h["is_active"],
        "secret": h["secret"] if reveal else None,
        "secret_preview": "whsec_…" + h["secret"][-4:],
        "created_at": h["created_at"],
        "updated_at": h["updated_at"],
    }
