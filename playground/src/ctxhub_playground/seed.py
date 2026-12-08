"""Demo contexts: one agent that links two skills, promoted to staging and production."""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable

from ctxhub import Client, ConflictError, FileEntry, SkillEntry

log = logging.getLogger(__name__)

RESEARCH_SKILL = """---
name: research-notes
description: Turn a research question into concise, sourced notes with findings, confidence levels and open questions.
---
# Research notes

Use this skill when the user asks you to research, compare or summarise a topic.

## Procedure
1. Restate the question in one sentence.
2. List 3–5 key findings as bullets, each marked with a confidence level (high / medium / low).
3. Cite a source for every finding (title + URL or document name). Never invent sources; write "no source available" instead.
4. Finish with **Open questions**: what is still unknown and how to find out.

## Style
- Short sentences, plain words.
- Put numbers and dates in **bold**.
- Use the template in `templates/notes.md` when the user wants a document.
"""

RESEARCH_TEMPLATE = """# {Topic}

**Question:** {one sentence}

## Findings
- {finding} — _confidence: high_ — [source](url)

## Open questions
- {question} — how to find out: {method}
"""

EMAIL_SKILL = """---
name: email-writer
description: Draft clear, friendly emails and replies in the user's preferred tone and sign-off.
---
# Email writer

Use this skill when the user asks you to write, reply to or improve an email.

## Procedure
1. Check memory for the user's name, sign-off and tone preferences (`memories/user/preferences.md`).
2. Subject line: at most **8 words**, specific.
3. Body: greeting → one-paragraph purpose → bullet list of asks or next steps → closing line.
4. Sign with the user's preferred sign-off, or "Best," if unknown.
5. If you learn a new preference (e.g. "never use exclamation marks"), save it to memory.
"""

AGENTS_MD = """# Atlas, personal assistant

You are Atlas, a concise and friendly personal assistant.

## Operating instructions
- Lead with the answer, then the details. Use Markdown for structure.
- When a task matches one of your skills, load the skill and follow it.
- Keep your long-term memory useful:
  - When the user shares a stable fact or preference (name, role, tone, recurring tasks), add it to
    `memories/user/preferences.md` with your memory tools (append; keep what is already there).
  - When you learn a lesson about doing your job better, save it to `memories/agent/lessons.md`.
  - Never store secrets, passwords or one-off details.
- Before answering questions about the user, check your memory. If memory and the conversation disagree,
  trust the conversation and update memory.
"""

TOOLS_JSON = json.dumps(
    {
        "tools": [
            {"name": "memory_list", "enabled": True},
            {"name": "memory_read", "enabled": True},
            {"name": "memory_write", "enabled": True},
            {"name": "memory_append", "enabled": True},
            {"name": "memory_delete", "enabled": True},
            {"name": "load_skill", "enabled": True},
            {"name": "get_current_time", "enabled": True},
        ]
    },
    indent=2,
) + "\n"

README = """Demo agent for the ctxhub playground.

* `AGENTS.md`: system prompt (edit it in the hub, then promote to production).
* `tools.json`: which built-in playground tools are enabled.
* `skills/*`: links to skill repos (unpinned → always the skill's latest commit).
* `memories/`: written by the agent itself; every change is a commit.
"""


_lock = threading.Lock()


def _create_once(hub: Client, identifier: str, create: Callable[[], object]) -> bool:
    """Run ``create`` unless the repo exists; tolerate a concurrent seeder winning the race."""
    if hub.repo_exists(identifier):
        return False
    try:
        create()
    except ConflictError:
        return False
    return True


def seed(hub: Client, agent: str = "default/assistant") -> list[str]:
    """Create the demo repos if missing. Returns the identifiers that were created."""
    with _lock:
        return _seed(hub, agent)


def _seed(hub: Client, agent: str) -> list[str]:
    created: list[str] = []
    owner = agent.split("/")[0] if "/" in agent else "-"
    research, email = f"{owner}/research-notes", f"{owner}/email-writer"
    link_owner = owner if owner != "-" else None
    if _create_once(hub, research, lambda: hub.push_skill(
            research,
            files={"SKILL.md": FileEntry(content=RESEARCH_SKILL), "templates/notes.md": FileEntry(content=RESEARCH_TEMPLATE)},
            description="Structured, sourced research notes.",
            tags=["research", "writing"],
            message="Initial skill",
    )):
        created.append(research)
    if _create_once(hub, email, lambda: hub.push_skill(
            email,
            files={"SKILL.md": FileEntry(content=EMAIL_SKILL)},
            description="Clear, friendly emails in the user's tone.",
            tags=["email", "writing"],
            message="Initial skill",
    )):
        created.append(email)
    if _create_once(hub, agent, lambda: hub.push_agent(
            agent,
            files={
                "AGENTS.md": FileEntry(content=AGENTS_MD),
                "tools.json": FileEntry(content=TOOLS_JSON),
                "skills/research-notes": SkillEntry(repo_handle="research-notes", owner=link_owner),
                "skills/email-writer": SkillEntry(repo_handle="email-writer", owner=link_owner),
            },
            description="Atlas: a personal assistant that remembers what you tell it.",
            readme=README,
            tags=["demo", "assistant"],
            message="Initial agent",
    )):
        hub.promote(agent, "staging")
        hub.promote(agent, "production")
        created.append(agent)
    if created:
        log.info("seeded demo contexts: %s", ", ".join(created))
    return created
