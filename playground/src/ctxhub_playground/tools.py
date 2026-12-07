"""Built-in tools of the playground agent.

Memory tools commit to the agent's own hub repo under ``memories/``. Every write
uses the latest memory commit as ``parent_commit`` with path-level ``rebase`` so a
human editing ``AGENTS.md`` at the same time never conflicts with the agent.
Model-supplied paths are untrusted: they are normalised and confined to
``memories/`` before any write.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from ctxhub import Client, ConflictError, CtxhubError, FileEntry
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .context import MEMORY_PREFIX, ResolvedContext


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class NoInput(_In):
    pass


class PathInput(_In):
    path: str = Field(description="Memory file path, e.g. 'memories/user/preferences.md'.")


class WriteInput(_In):
    path: str = Field(description="Memory file path under memories/, e.g. 'memories/user/preferences.md'.")
    content: str = Field(description="The complete new file content (Markdown).")
    reason: str = Field(description="Short commit message explaining why memory changed.")


class AppendInput(_In):
    path: str = Field(description="Memory file path under memories/.")
    text: str = Field(description="Text to append, e.g. '- Prefers short answers'.")
    reason: str = Field(description="Short commit message explaining why memory changed.")


class DeleteInput(_In):
    path: str = Field(description="Memory file path under memories/.")
    reason: str = Field(description="Short commit message explaining why.")


class SkillInput(_In):
    name: str = Field(description="Skill name as listed in the system prompt.")


TOOLS: dict[str, tuple[str, type[_In]]] = {
    "memory_list": ("List the files in your long-term memory.", NoInput),
    "memory_read": ("Read one file from your long-term memory.", PathInput),
    "memory_write": (
        "Create or overwrite a memory file. Each change becomes a versioned commit in the context hub.",
        WriteInput,
    ),
    "memory_append": (
        "Append text to a memory file (created if missing). Preferred for adding new facts.",
        AppendInput,
    ),
    "memory_delete": ("Delete a memory file that is wrong or no longer useful.", DeleteInput),
    "load_skill": ("Load the full instructions (SKILL.md) of one of your skills.", SkillInput),
    "get_current_time": ("Get the current date and time in UTC.", NoInput),
}


def tool_definitions(names: list[str]) -> list[dict[str, Any]]:
    out = []
    for name in names:
        description, model = TOOLS[name]
        schema = model.model_json_schema()
        schema.pop("title", None)
        for prop in schema.get("properties", {}).values():
            prop.pop("title", None)
        schema.setdefault("properties", {})
        out.append({"name": name, "description": description, "input_schema": schema})
    return out


def enabled_tools(tools_config: Any) -> list[str]:
    """``tools.json``: ``{"tools": [{"name": ..., "enabled": true}]}`` or ``{"tools": ["name", ...]}``.

    Missing/invalid config enables every built-in tool; unknown names are ignored.
    """
    if not isinstance(tools_config, dict) or not isinstance(tools_config.get("tools"), list):
        return list(TOOLS)
    names: list[str] = []
    for item in tools_config["tools"]:
        if isinstance(item, str):
            name, enabled = item, True
        elif isinstance(item, dict):
            name, enabled = str(item.get("name", "")), item.get("enabled", True) is not False
        else:
            continue
        if enabled and name in TOOLS and name not in names:
            names.append(name)
    return names


def memory_path(raw: str) -> str:
    """Normalise and confine a model-supplied path to ``memories/``."""
    p = (raw or "").strip().replace("\\", "/").lstrip("/")
    if p == MEMORY_PREFIX or not p.startswith(MEMORY_PREFIX + "/"):
        p = f"{MEMORY_PREFIX}/{p}" if p and p != MEMORY_PREFIX else ""
    parts = p.split("/")
    if len(parts) < 2 or any(seg in ("", ".", "..") for seg in parts):
        raise ValueError(f"Invalid memory path {raw!r}; use something like 'memories/user/preferences.md'.")
    return p


@dataclass
class ToolOutcome:
    content: str
    is_error: bool = False
    commit_hash: str | None = None
    url: str | None = None
    path: str | None = None


class ToolRuntime:
    def __init__(self, hub: Client, ctx: ResolvedContext, names: list[str]) -> None:
        self.hub = hub  # already attributed as agent:<handle>
        self.ctx = ctx
        self.names = names
        self.memory_changed = False

    def definitions(self) -> list[dict[str, Any]]:
        return tool_definitions(self.names)

    def execute(self, name: str, raw_input: Any) -> ToolOutcome:
        if name not in self.names:
            return ToolOutcome(f"Tool {name!r} is not enabled for this agent.", is_error=True)
        _, model = TOOLS[name]
        try:
            args = model.model_validate(raw_input if isinstance(raw_input, dict) else {})
        except ValidationError as exc:
            return ToolOutcome(json.dumps({"INVALID_INPUT": exc.errors(include_url=False)}, default=str), is_error=True)
        try:
            return getattr(self, f"_{name}")(args)
        except ValueError as exc:
            return ToolOutcome(str(exc), is_error=True)
        except CtxhubError as exc:
            return ToolOutcome(f"Context hub error: {exc}", is_error=True)

    # ------------------------------------------------------------------ memory
    def _memory_list(self, _: NoInput) -> ToolOutcome:
        files = [{"path": p, "bytes": len(c.encode())} for p, c in sorted(self.ctx.memories.items())]
        return ToolOutcome(json.dumps({"memory_commit": self.ctx.memory_commit[:8], "files": files}))

    def _memory_read(self, args: PathInput) -> ToolOutcome:
        path = memory_path(args.path)
        if path not in self.ctx.memories:
            return ToolOutcome(f"No memory file at {path}.", is_error=True)
        return ToolOutcome(self.ctx.memories[path], path=path)

    def _commit(self, path: str, content: str | None, reason: str) -> ToolOutcome:
        files = {path: FileEntry(content=content) if content is not None else None}
        result = self.hub.commit(
            self.ctx.agent, files, parent_commit=self.ctx.memory_commit, rebase=True, message=f"memory: {reason}"[:200]
        )
        self.ctx.memory_commit = result.commit.commit_hash
        if content is None:
            self.ctx.memories.pop(path, None)
        else:
            self.ctx.memories[path] = content
        self.memory_changed = self.memory_changed or result.created
        verb = "deleted" if content is None else "saved"
        msg = {"ok": True, "path": path, verb: True, "commit": result.commit.short_hash, "changed": result.created}
        return ToolOutcome(json.dumps(msg), commit_hash=result.commit.commit_hash, url=result.url, path=path)

    def _refresh(self, path: str) -> None:
        """Re-read one memory file at latest (after a concurrent change to the same path)."""
        latest = self.hub.pull(self.ctx.agent, prefix=path)
        self.ctx.memory_commit = latest.commit_hash
        if path in latest.files:
            self.ctx.memories[path] = latest.files[path]
        else:
            self.ctx.memories.pop(path, None)

    def _memory_write(self, args: WriteInput) -> ToolOutcome:
        path = memory_path(args.path)
        try:
            return self._commit(path, args.content, args.reason)
        except ConflictError:
            self._refresh(path)
            return ToolOutcome(
                f"{path} was changed by someone else since you read it. Current content:\n{self.ctx.memories.get(path, '(deleted)')}\n"
                "Merge your change into it and write again.",
                is_error=True,
            )

    def _memory_append(self, args: AppendInput) -> ToolOutcome:
        path = memory_path(args.path)
        for attempt in range(2):
            current = self.ctx.memories.get(path, "")
            sep = "" if not current or current.endswith("\n") else "\n"
            text = args.text if args.text.endswith("\n") else args.text + "\n"
            try:
                return self._commit(path, current + sep + text, args.reason)
            except ConflictError:
                if attempt:
                    raise
                self._refresh(path)  # someone appended concurrently: re-read and retry once
        raise AssertionError("unreachable")

    def _memory_delete(self, args: DeleteInput) -> ToolOutcome:
        path = memory_path(args.path)
        if path not in self.ctx.memories:
            return ToolOutcome(f"No memory file at {path}.", is_error=True)
        return self._commit(path, None, args.reason)

    # ------------------------------------------------------------------ other
    def _load_skill(self, args: SkillInput) -> ToolOutcome:
        skill = self.ctx.skill(args.name)
        if skill is None:
            available = ", ".join(s.name for s in self.ctx.skills) or "none"
            return ToolOutcome(f"Unknown skill {args.name!r}. Available: {available}.", is_error=True)
        if skill.error:
            return ToolOutcome(f"Skill {skill.name} is unavailable: {skill.error}", is_error=True)
        extra = [f for f in skill.files if f != "SKILL.md"]
        note = f"\n\n(Supporting files in this skill: {', '.join(extra)})" if extra else ""
        return ToolOutcome(skill.body + note, commit_hash=skill.commit_hash, path=skill.mount + "/SKILL.md")

    def _get_current_time(self, _: NoInput) -> ToolOutcome:
        return ToolOutcome(datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S UTC (%A)"))
