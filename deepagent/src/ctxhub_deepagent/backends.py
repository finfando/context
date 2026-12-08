"""deepagents backends that mount a ctxhub agent repo into the deep agent's filesystem.

The agent sees one virtual filesystem (a deepagents ``CompositeBackend``):

* ``/memories/`` → :class:`HubMemoryBackend`: the agent repo's ``memories/`` at
  **latest**. ``write_file``, ``edit_file`` and ``delete`` each become a hub
  commit authored by ``agent:<handle>``, with the latest memory commit as parent
  and path-level rebase, so a person editing ``AGENTS.md`` at the same time never
  conflicts with the agent.
* ``/skills/`` → :class:`HubSnapshotBackend`: the skills linked into the agent at
  the **requested version** (``production``, a hash, …). Read-only.
* everything else → deepagents' ``StateBackend``: scratch files private to the
  conversation, checkpointed with the thread, never committed.

Backends receive paths with the route prefix stripped (``/user/preferences.md``),
and they never raise for expected failures: they return the ``error`` field of
the deepagents result types, which the filesystem tools show to the model.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from ctxhub import Client, ConflictError, CtxhubError, FileEntry
from ctxhub_playground.context import MEMORY_PREFIX, ResolvedContext, SkillInfo
from deepagents.backends.protocol import (
    BackendProtocol,
    DeleteResult,
    EditResult,
    FileDownloadResponse,
    FileInfo,
    FileUploadResponse,
    GlobResult,
    GrepResult,
    LsResult,
    ReadResult,
    WriteResult,
)
from deepagents.backends.utils import (
    InvalidGlobPatternError,
    compile_grep_include_glob,
    create_file_data,
    grep_matches_from_files,
    perform_string_replacement,
    slice_read_response,
)

log = logging.getLogger(__name__)


def _clean(path: str) -> str | None:
    """Backend path → ``/a/b`` form, or None if it is not a valid file path."""
    p = "/" + (path or "").strip().replace("\\", "/").strip("/")
    segments = p.split("/")[1:]
    if p == "/" or any(seg in ("", ".", "..") for seg in segments):
        return None
    return p


class _FilesBackend(BackendProtocol):
    """Read operations over an in-memory ``{"/path": content}`` view; writes refused."""

    mount = "/"

    def _view(self) -> dict[str, str]:  # pragma: no cover - abstract
        raise NotImplementedError

    def _read_only(self, path: str) -> str:
        return f"Error: {self.mount.rstrip('/')}{path} is read-only."

    # ------------------------------------------------------------------ reads
    def ls(self, path: str = "/") -> LsResult:
        base = "/" + path.strip("/")
        prefix = "/" if base == "/" else base + "/"
        files: list[FileInfo] = []
        dirs: set[str] = set()
        for p, content in self._view().items():
            if not p.startswith(prefix):
                continue
            head, _, rest = p[len(prefix):].partition("/")
            if rest:
                dirs.add(prefix + head + "/")
            else:
                files.append(FileInfo(path=p, is_dir=False, size=len(content.encode()), modified_at=""))
        files += [FileInfo(path=d, is_dir=True, size=0, modified_at="") for d in dirs]
        return LsResult(entries=sorted(files, key=lambda f: f["path"]))

    def read(self, file_path: str, offset: int = 0, limit: int = 2000) -> ReadResult:
        content = self._view().get(_clean(file_path) or "")
        if content is None:
            return ReadResult(error=f"File '{self.mount.rstrip('/')}{file_path}' not found")
        return slice_read_response(create_file_data(content), offset, limit)

    def grep(self, pattern: str, path: str | None = None, glob: str | None = None, *, max_count: int | None = None) -> GrepResult:
        data = {p: create_file_data(c) for p, c in self._view().items()}
        return grep_matches_from_files(data, pattern, path or "/", glob, max_count=max_count)

    def glob(self, pattern: str, path: str | None = None) -> GlobResult:
        try:
            matcher = compile_grep_include_glob(pattern)
        except InvalidGlobPatternError as exc:
            return GlobResult(error=str(exc))
        root = "/" + (path or "/").strip("/")
        matches: list[FileInfo] = []
        for p, content in sorted(self._view().items()):
            if root != "/" and not p.startswith(root + "/"):
                continue
            rel = p[len(root):].lstrip("/")
            if matcher(rel) or matcher(p[1:]):
                matches.append(FileInfo(path=p, is_dir=False, size=len(content.encode()), modified_at=""))
        return GlobResult(matches=matches)

    def download_files(self, paths: list[str]) -> list[FileDownloadResponse]:
        view = self._view()
        out = []
        for p in paths:
            content = view.get(_clean(p) or "")
            if content is None:
                out.append(FileDownloadResponse(path=p, content=None, error="file_not_found"))
            else:
                out.append(FileDownloadResponse(path=p, content=content.encode(), error=None))
        return out

    # ------------------------------------------------------------------ writes (refused)
    def write(self, file_path: str, content: str) -> WriteResult:
        return WriteResult(error=self._read_only(file_path))

    def edit(self, file_path: str, old_string: str, new_string: str, replace_all: bool = False) -> EditResult:
        return EditResult(error=self._read_only(file_path))

    def delete(self, file_path: str) -> DeleteResult:
        return DeleteResult(error=self._read_only(file_path))

    def upload_files(self, files: list[tuple[str, bytes]]) -> list[FileUploadResponse]:
        return [FileUploadResponse(path=p, error="permission_denied") for p, _ in files]


def skill_dir(skill: SkillInfo) -> str:
    """Where a linked skill appears under ``/skills/``: its mount's last segment."""
    return skill.mount.rstrip("/").split("/")[-1]


def skills_view(ctx: ResolvedContext) -> dict[str, str]:
    """``{"/<skill>/<file>": content}`` for every healthy skill linked into the agent at its version."""
    view: dict[str, str] = {}
    for skill in ctx.skills:
        if skill.error:
            continue
        for rel in skill.files:
            content = ctx.files.get(f"{skill.mount}/{rel}")
            if content is not None:
                view[f"/{skill_dir(skill)}/{rel}"] = content
    return view


class HubSnapshotBackend(_FilesBackend):
    """Read-only files from the agent's instructions snapshot (the linked skills)."""

    def __init__(self, view: dict[str, str], *, mount: str, version: str) -> None:
        self._files = dict(view)
        self.mount = mount
        self.version = version

    def _view(self) -> dict[str, str]:
        return self._files

    def _read_only(self, path: str) -> str:
        return (
            f"Error: {self.mount.rstrip('/')}{path} is read-only. Skills come from the context hub at version "
            f"'{self.version}'; a person changes them in the hub and promotes them."
        )


@dataclass
class CommitRecord:
    path: str  # as the agent sees it, e.g. /memories/user/preferences.md
    commit_hash: str
    url: str | None
    created: bool


class HubMemoryBackend(_FilesBackend):
    """``memories/`` of the agent repo at latest; every change is a hub commit.

    ``ctx.memories`` and ``ctx.memory_commit`` are updated in place after each
    commit, so later reads in the same turn (and the runtime's events) see them.
    """

    mount = "/memories/"

    def __init__(self, hub: Client, ctx: ResolvedContext, *, writable: bool = True,
                 on_commit: Callable[[CommitRecord], None] | None = None) -> None:
        self.hub = hub  # already attributed as agent:<handle>
        self.ctx = ctx
        self.writable = writable
        self.on_commit = on_commit
        self.changed = False
        # One commit at a time: parallel tool calls must not race each other. Reentrant because
        # a mutation reads the current view while holding it.
        self._lock = threading.RLock()

    def _view(self) -> dict[str, str]:
        cut = len(MEMORY_PREFIX) + 1
        with self._lock:
            return {"/" + p[cut:]: c for p, c in self.ctx.memories.items()}

    def snapshot(self) -> tuple[str, dict[str, str]]:
        """``(memory_commit, memories)`` as of now, consistent with any commit in flight."""
        with self._lock:
            return self.ctx.memory_commit, dict(sorted(self.ctx.memories.items()))

    @staticmethod
    def _hub_path(path: str) -> str:
        return f"{MEMORY_PREFIX}{path}"

    def _shown(self, path: str) -> str:
        return f"/{MEMORY_PREFIX}{path}"

    def _commit(self, changes: dict[str, str | None], message: str) -> CommitRecord:
        files = {self._hub_path(p): (FileEntry(content=c) if c is not None else None) for p, c in changes.items()}
        result = self.hub.commit(self.ctx.agent, files, parent_commit=self.ctx.memory_commit, rebase=True, message=message[:200])
        self.ctx.memory_commit = result.commit.commit_hash
        for p, c in changes.items():
            if c is None:
                self.ctx.memories.pop(self._hub_path(p), None)
            else:
                self.ctx.memories[self._hub_path(p)] = c
        self.changed = self.changed or result.created
        shown = self._shown(next(iter(changes))) if len(changes) == 1 else self._shown(_common_dir(list(changes)))
        record = CommitRecord(path=shown, commit_hash=result.commit.commit_hash, url=result.url, created=result.created)
        if self.on_commit:
            self.on_commit(record)
        return record

    def _refresh(self, path: str) -> None:
        """Re-read one memory path (file or directory) at latest after a concurrent change."""
        hub_path = self._hub_path(path).rstrip("/")
        latest = self.hub.pull(self.ctx.agent, prefix=hub_path)
        self.ctx.memory_commit = latest.commit_hash
        for p in [p for p in self.ctx.memories if p == hub_path or p.startswith(hub_path + "/")]:
            self.ctx.memories.pop(p)
        self.ctx.memories.update({p: c for p, c in latest.files.items() if p.startswith(MEMORY_PREFIX + "/")})

    def _mutate(self, path: str, apply: Callable[[], tuple[dict[str, str | None], Any] | str], message: str) -> tuple[Any, str | None]:
        """Run ``apply`` (current state → changes) and commit; on a same-path conflict refresh and retry once."""
        if not self.writable:
            return None, "Error: memory is read-only for this agent (memory tools are disabled in tools.json)."
        with self._lock:
            for attempt in range(2):
                planned = apply()
                if isinstance(planned, str):
                    return None, planned
                changes, value = planned
                try:
                    self._commit(changes, message)
                    return value, None
                except ConflictError:
                    if attempt:
                        return None, "Error: memory changed concurrently twice in a row; read it again and retry."
                    self._refresh(path)
                except CtxhubError as exc:
                    return None, f"Error: the context hub rejected the change: {exc}"
        raise AssertionError("unreachable")

    # ------------------------------------------------------------------ writes
    def write(self, file_path: str, content: str) -> WriteResult:
        path = _clean(file_path)
        if path is None:
            return WriteResult(error=f"Error: invalid memory path '{file_path}'.")
        _, error = self._mutate(path, lambda: ({path: content}, None), f"memory: write {self._hub_path(path)}")
        return WriteResult(error=error) if error else WriteResult(path=file_path)

    def edit(self, file_path: str, old_string: str, new_string: str, replace_all: bool = False) -> EditResult:
        path = _clean(file_path)
        if path is None:
            return EditResult(error=f"Error: invalid memory path '{file_path}'.")

        def apply() -> tuple[dict[str, str | None], int] | str:
            current = self._view().get(path)
            if current is None:
                return f"Error: File '{self._shown(path)}' not found"
            result = perform_string_replacement(current, old_string, new_string, replace_all)
            if isinstance(result, str):
                return result
            content, occurrences = result
            return {path: content}, occurrences

        occurrences, error = self._mutate(path, apply, f"memory: edit {self._hub_path(path)}")
        return EditResult(error=error) if error else EditResult(path=file_path, occurrences=int(occurrences))

    def delete(self, file_path: str) -> DeleteResult:
        path = _clean(file_path)
        if path is None:
            return DeleteResult(error=f"Error: refusing to delete '{file_path}'; name a memory file or folder.")

        def apply() -> tuple[dict[str, str | None], None] | str:
            doomed = [p for p in self._view() if p == path or p.startswith(path + "/")]
            if not doomed:
                return f"Error: File '{self._shown(path)}' not found"
            return dict.fromkeys(doomed), None

        _, error = self._mutate(path, apply, f"memory: delete {self._hub_path(path)}")
        return DeleteResult(error=error) if error else DeleteResult(path=file_path)

    def upload_files(self, files: list[tuple[str, bytes]]) -> list[FileUploadResponse]:
        changes: dict[str, str | None] = {}
        out: list[FileUploadResponse] = []
        for raw, data in files:
            path = _clean(raw)
            try:
                text = data.decode("utf-8")
            except UnicodeDecodeError:
                text = None
            if path is None or text is None:
                out.append(FileUploadResponse(path=raw, error="invalid_path"))
                continue
            changes[path] = text
            out.append(FileUploadResponse(path=raw, error=None))
        if changes:
            _, error = self._mutate(_common_dir(list(changes)), lambda: (dict(changes), None), "memory: upload files")
            if error:
                return [FileUploadResponse(path=r.path, error=r.error or "permission_denied") for r in out]
        return out


def _common_dir(paths: list[str]) -> str:
    parts = [p.strip("/").split("/")[:-1] for p in paths]
    common: list[str] = []
    for segs in zip(*parts, strict=False):
        if len(set(segs)) != 1:
            break
        common.append(segs[0])
    return "/" + "/".join(common) if common else "/"
