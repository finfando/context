"""Resolve an agent's context from the hub and turn it into a system prompt.

Instructions and skills come from the *requested* version (e.g. ``production``);
memories always come from ``latest`` so promoting or rolling back instructions
never rolls back what the agent has learned.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import yaml
from ctxhub import Client, parse_identifier

MEMORY_PREFIX = "memories"
_FRONTMATTER = re.compile(r"^---\s*\n(.*?)\n---\s*\n?", re.DOTALL)


@dataclass
class SkillInfo:
    mount: str
    name: str
    description: str
    owner: str | None
    repo_handle: str | None
    commit_hash: str | None
    pinned: bool
    body: str
    files: list[str] = field(default_factory=list)
    error: str | None = None


@dataclass
class ResolvedContext:
    agent: str  # owner/handle
    requested_version: str
    instructions_commit: str
    memory_commit: str
    agents_md: str
    tools_config: Any
    tools_config_error: str | None
    skills: list[SkillInfo]
    subagents: list[dict[str, Any]]
    memories: dict[str, str]
    other_files: list[str]
    memory_inline_bytes: int = 24_000
    #: Every file of the instructions snapshot (linked repos inlined under their mounts).
    files: dict[str, str] = field(default_factory=dict)

    @property
    def handle(self) -> str:
        return self.agent.split("/", 1)[1]

    def skill(self, name: str) -> SkillInfo | None:
        key = name.strip().lower()
        for s in self.skills:
            if key in (s.name.lower(), s.mount.lower(), s.mount.split("/")[-1].lower(), (s.repo_handle or "").lower()):
                return s
        return None

    # ------------------------------------------------------------------ prompt
    def system_blocks(self, tool_names: list[str]) -> list[dict[str, Any]]:
        """Stable part first (cached), volatile memory/session part second."""
        stable = [self.agents_md.strip() or "You are a helpful assistant.", "", "---", "# Runtime context", ""]
        if self.skills:
            stable += [
                "## Skills",
                "Skills are loaded on demand: call `load_skill` with the skill name before following one."
                if "load_skill" in tool_names
                else "Skills (loading is disabled in tools.json; rely on the descriptions):",
            ]
            stable += [f"- **{s.name}**: {s.description}" for s in self.skills if not s.error]
            stable.append("")
        if self.subagents:
            stable.append("## Linked sub-agents (reference only)")
            stable += [f"- {a['mount']}: {a['summary']}" for a in self.subagents]
            stable.append("")

        volatile = ["## Long-term memory"]
        if any(t.startswith("memory_") for t in tool_names):
            volatile += [
                f"Your durable memory lives in the context hub under `{MEMORY_PREFIX}/` and persists across "
                "conversations. Operators can review, edit and revert every change. Save stable facts, user "
                "preferences and lessons learned with the memory tools; don't store secrets or one-off details.",
            ]
        else:
            volatile.append("Memory tools are disabled for this agent; memory is read-only.")
        total = sum(len(v.encode()) for v in self.memories.values())
        if not self.memories:
            volatile.append("(Memory is empty.)")
        elif total <= self.memory_inline_bytes:
            volatile.append(f"Current memory (commit {self.memory_commit[:8]}):")
            for path, content in sorted(self.memories.items()):
                volatile.append(f'<memory path="{path}">\n{content.strip()}\n</memory>')
        else:
            volatile.append("Memory is large; read files with `memory_read`. Files: " + ", ".join(sorted(self.memories)))
        volatile += [
            "",
            "## Session",
            f"Agent `{self.agent}` · instructions @ `{self.requested_version}` ({self.instructions_commit[:8]}) · "
            f"today is {datetime.now(UTC):%Y-%m-%d}.",
        ]
        return [
            {"type": "text", "text": "\n".join(stable), "cache_control": {"type": "ephemeral"}},
            {"type": "text", "text": "\n".join(volatile)},
        ]

    def to_event(self, tool_names: list[str]) -> dict[str, Any]:
        return {
            "type": "context",
            "agent": self.agent,
            "requested_version": self.requested_version,
            "instructions_commit": self.instructions_commit,
            "memory_commit": self.memory_commit,
            "agents_md": self.agents_md,
            "skills": [
                {
                    "name": s.name,
                    "description": s.description,
                    "mount": s.mount,
                    "repo": f"{s.owner}/{s.repo_handle}",
                    "commit_hash": s.commit_hash,
                    "pinned": s.pinned,
                    "error": s.error,
                }
                for s in self.skills
            ],
            "subagents": self.subagents,
            "memories": dict(sorted(self.memories.items())),
            "tools": tool_names,
            "tools_config_error": self.tools_config_error,
            "other_files": self.other_files,
        }


def parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    m = _FRONTMATTER.match(text or "")
    if not m:
        return {}, text or ""
    try:
        data = yaml.safe_load(m.group(1)) or {}
    except yaml.YAMLError:
        data = {}
    return (data if isinstance(data, dict) else {}), text[m.end():]


def _first_line(text: str) -> str:
    for line in (text or "").splitlines():
        line = line.strip().lstrip("#").strip()
        if line:
            return line[:160]
    return ""


def resolve_context(hub: Client, agent: str, version: str | None, *, memory_inline_bytes: int = 24_000) -> ResolvedContext:
    ident = parse_identifier(agent)
    version = version or ident.version or "latest"
    snap = hub.pull(ident.path, version=None if version == "latest" else version)
    full_name = f"{snap.owner}/{snap.repo_handle}"

    if version == "latest":
        memory_commit = snap.commit_hash
        memories = {p: c for p, c in snap.files.items() if p.startswith(MEMORY_PREFIX + "/")}
    else:
        latest = hub.pull(ident.path, prefix=MEMORY_PREFIX)
        memory_commit = latest.commit_hash
        memories = {p: c for p, c in latest.files.items() if p.startswith(MEMORY_PREFIX + "/")}

    skills: list[SkillInfo] = []
    subagents: list[dict[str, Any]] = []
    mounts = list(snap.links)
    for mount, link in snap.links.items():
        if any(mount.startswith(m + "/") for m in mounts if m != mount):
            continue  # nested link inside a linked repo; its parent describes it
        if link.repo_type == "skill" or link.type == "skill":
            body = snap.files.get(f"{mount}/SKILL.md", "")
            meta, _ = parse_frontmatter(body)
            skills.append(
                SkillInfo(
                    mount=mount,
                    name=str(meta.get("name") or mount.split("/")[-1]),
                    description=str(meta.get("description") or _first_line(body) or "(no description)"),
                    owner=link.owner,
                    repo_handle=link.repo_handle,
                    commit_hash=link.commit_hash,
                    pinned=link.pinned,
                    body=body,
                    files=sorted(p[len(mount) + 1:] for p in snap.files if p.startswith(mount + "/")),
                    error=link.error,
                )
            )
        else:
            subagents.append(
                {
                    "mount": mount,
                    "repo": f"{link.owner}/{link.repo_handle}",
                    "commit_hash": link.commit_hash,
                    "summary": _first_line(snap.files.get(f"{mount}/AGENTS.md", "")) or "(no AGENTS.md)",
                    "error": link.error,
                }
            )

    tools_config: Any = None
    tools_error = None
    if "tools.json" in snap.files:
        try:
            tools_config = json.loads(snap.files["tools.json"])
        except json.JSONDecodeError as exc:
            tools_error = f"tools.json is not valid JSON ({exc}); all tools enabled."

    own = [p for p in snap.files if not any(p.startswith(m + "/") for m in mounts)]
    return ResolvedContext(
        agent=full_name,
        requested_version=version,
        instructions_commit=snap.commit_hash,
        memory_commit=memory_commit,
        agents_md=snap.files.get("AGENTS.md", ""),
        tools_config=tools_config,
        tools_config_error=tools_error,
        skills=skills,
        subagents=subagents,
        memories=memories,
        other_files=sorted(p for p in own if p not in ("AGENTS.md", "tools.json") and not p.startswith(MEMORY_PREFIX + "/")),
        memory_inline_bytes=memory_inline_bytes,
        files=dict(snap.files),
    )
