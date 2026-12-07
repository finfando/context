"""Typed models returned and accepted by the ctxhub SDK.

Entry/context names mirror ``langsmith.schemas`` (``FileEntry``, ``AgentEntry``,
``SkillEntry``, ``AgentContext``, ``SkillContext``) so code ports either way.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class _Model(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)


# --------------------------------------------------------------------------- entries
class FileEntry(_Model):
    """A file with inline content."""

    type: Literal["file"] = "file"
    content: str


class _LinkEntry(_Model):
    repo_handle: str
    owner: str | None = None
    #: Pinned target commit (hash). When pulling, the *resolved* commit.
    commit_hash: str | None = None
    commit_id: uuid.UUID | None = None
    #: Set on pull: whether the link is pinned or follows the target's latest commit.
    pinned: bool | None = None
    error: str | None = None


class AgentEntry(_LinkEntry):
    """A link to another agent repo (a sub-agent)."""

    type: Literal["agent"] = "agent"


class SkillEntry(_LinkEntry):
    """A link to a skill repo."""

    type: Literal["skill"] = "skill"


Entry = Annotated[FileEntry | AgentEntry | SkillEntry, Field(discriminator="type")]


def entry_payload(entry: FileEntry | AgentEntry | SkillEntry | None) -> dict[str, Any] | None:
    if entry is None:
        return None
    if isinstance(entry, FileEntry):
        return {"type": "file", "content": entry.content}
    payload: dict[str, Any] = {"type": entry.type, "repo_handle": entry.repo_handle}
    if entry.owner:
        payload["owner"] = entry.owner
    if entry.commit_hash and entry.pinned is not False:
        payload["commit_hash"] = entry.commit_hash
    return payload


# --------------------------------------------------------------------------- contexts
class _Context(_Model):
    owner: str | None = None
    repo_handle: str | None = None
    repo_type: str | None = None
    commit_id: uuid.UUID
    commit_hash: str
    files: dict[str, Entry]

    def text(self, path: str) -> str | None:
        """Content of a file entry, or ``None``."""
        entry = self.files.get(path)
        return entry.content if isinstance(entry, FileEntry) else None


class AgentContext(_Context):
    """An agent snapshot pulled from the hub."""


class SkillContext(_Context):
    """A skill snapshot pulled from the hub."""


class LinkInfo(_Model):
    type: str
    owner: str | None = None
    repo_handle: str | None = None
    repo_type: str | None = None
    commit_hash: str | None = None
    pinned: bool = False
    error: str | None = None


class FlatContext(_Model):
    """A materialised snapshot: linked repos' files are inlined under the link path."""

    owner: str
    repo_handle: str
    repo_type: str
    commit_id: uuid.UUID
    commit_hash: str
    files: dict[str, str]
    links: dict[str, LinkInfo] = {}


# --------------------------------------------------------------------------- repos & commits
class Ref(_Model):
    name: str
    commit_hash: str
    is_environment: bool = False
    updated_at: datetime | None = None
    updated_by: str | None = None


class HeadInfo(_Model):
    commit_hash: str
    short_hash: str
    created_at: datetime | None = None
    message: str | None = None
    created_by: str | None = None


class Repo(_Model):
    id: uuid.UUID
    owner: str
    handle: str
    full_name: str
    repo_type: str
    description: str = ""
    readme: str = ""
    tags: list[str] = []
    is_public: bool = False
    is_archived: bool = False
    num_commits: int = 0
    created_at: datetime
    updated_at: datetime
    head: HeadInfo | None = None
    refs: list[Ref] = []

    @property
    def repo_handle(self) -> str:
        return self.handle

    def ref(self, name: str) -> str | None:
        return next((r.commit_hash for r in self.refs if r.name == name), None)


class RepoList(_Model):
    repos: list[Repo]
    total: int


class FileChange(_Model):
    path: str
    action: Literal["added", "modified", "removed"]


class Commit(_Model):
    id: uuid.UUID
    commit_hash: str
    short_hash: str
    parent_commit_hash: str | None = None
    seq: int
    message: str = ""
    created_by: str = ""
    created_at: datetime
    files_changed: list[FileChange] = []
    tags: list[str] = []


class CommitResult(_Model):
    commit: Commit
    created: bool
    rebased: bool = False
    url: str | None = None

    @property
    def commit_hash(self) -> str:
        return self.commit.commit_hash


class DiffChange(_Model):
    path: str
    action: Literal["added", "modified", "removed"]
    old: dict[str, Any] | None = None
    new: dict[str, Any] | None = None


class Diff(_Model):
    from_: Commit | None = Field(default=None, alias="from")
    to: Commit
    changes: list[DiffChange]


class TreeItem(_Model):
    path: str
    type: str
    size: int | None = None
    sha256: str | None = None
    owner: str | None = None
    repo_handle: str | None = None
    commit_hash: str | None = None
    pinned: bool | None = None
    error: str | None = None


class Webhook(_Model):
    id: uuid.UUID
    url: str
    header_names: list[str] = []
    repo_filter: str | None = None
    description: str = ""
    is_active: bool = True
    secret: str | None = None
    secret_preview: str | None = None
