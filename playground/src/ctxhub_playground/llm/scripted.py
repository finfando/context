"""An offline, deterministic stand-in for Claude.

It speaks the same protocol as the Claude adapter (Messages API content blocks,
``tool_use`` / ``tool_result``), so the agent loop, tools and hub commits are
exercised end to end without an API key. It recognises a few intents:

* "remember …", "my name is …", "I prefer …"  → ``memory_append``
* "forget …"                                  → ``memory_write`` / ``memory_delete``
* "what do you remember / know about me"      → ``memory_list`` then a summary
* mentions a skill (or "use the … skill")     → ``load_skill`` then a summary
* "what time / date"                          → ``get_current_time``
* anything else                               → a reply grounded in AGENTS.md + memory
"""

from __future__ import annotations

import json
import re
import time
import uuid
from collections.abc import Generator
from typing import Any

from ..context import ResolvedContext
from .base import ModelTurn, ToolCall

PREFS_PATH = "memories/user/preferences.md"
NOTES_PATH = "memories/agent/notes.md"
_REMEMBER = re.compile(r"^\s*(?:please\s+)?(?:remember|note|save|keep in mind)(?:\s+that)?\s*[:,]?\s*(?P<fact>.+)$", re.I | re.S)
_FACT = re.compile(r"^\s*(?P<fact>(?:my name is|i am|i'm|i prefer|i like|i don't like|i work|call me|from now on)\b.+)$", re.I | re.S)
_FORGET = re.compile(r"^\s*(?:please\s+)?forget(?:\s+(?:that|about))?\s+(?P<what>.+?)[.!?]*\s*$", re.I | re.S)
_RECALL = re.compile(r"what do you (?:remember|know)|what's in (?:your )?memory|show (?:me )?(?:your )?memory|do you remember", re.I)
_TIME = re.compile(r"\b(?:what time|what's the time|what is the time|what day|what date|today's date)\b", re.I)
_SKILLS = re.compile(r"\b(?:what|which) skills\b|\blist (?:your )?skills\b", re.I)
_NAME = re.compile(r"(?:my name is|call me)\s+([A-Z][\w-]*)", re.I)
_BRIEF = re.compile(r"\b(?:short|brief|concise|terse)\b", re.I)


def _tool_id() -> str:
    return "toolu_scripted_" + uuid.uuid4().hex[:16]


def _user_text(message: dict[str, Any]) -> str | None:
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        texts = [b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"]
        return "\n".join(texts) if texts else None
    return None


class ScriptedModel:
    name = "scripted"
    model_id = "scripted-offline"

    def __init__(self, *, delay: float = 0.015) -> None:
        self.delay = delay

    # ------------------------------------------------------------------ protocol
    def stream_turn(
        self,
        *,
        system: list[dict[str, Any]],
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        context: ResolvedContext,
    ) -> Generator[dict[str, Any], None, ModelTurn]:
        available = {t["name"] for t in tools}
        last = messages[-1]
        if last["role"] == "user" and _user_text(last) is None:
            text, calls = self._after_tools(messages, context, available)
        else:
            text, calls = self._plan(_user_text(last) or "", context, available)

        content: list[dict[str, Any]] = []
        if text:
            for chunk in re.findall(r"\S+\s*|\s+", text):
                if self.delay:
                    time.sleep(self.delay)
                yield {"type": "text_delta", "text": chunk}
            content.append({"type": "text", "text": text})
        content += [{"type": "tool_use", "id": c.id, "name": c.name, "input": c.input} for c in calls]
        return ModelTurn(
            content=content,
            stop_reason="tool_use" if calls else "end_turn",
            text=text,
            tool_calls=calls,
            model=self.model_id,
        )

    # ------------------------------------------------------------------ planning
    def _plan(self, text: str, ctx: ResolvedContext, tools: set[str]) -> tuple[str, list[ToolCall]]:
        stripped = text.strip()

        if m := _FORGET.match(stripped):
            what = m.group("what").strip()
            if not {"memory_write", "memory_delete"} & tools:
                return "I can't change my memory: memory tools are disabled in tools.json.", []
            for path, content in sorted(ctx.memories.items()):
                lines = content.splitlines(keepends=True)
                kept = [ln for ln in lines if not _mentions(ln, what)]
                if len(kept) != len(lines):
                    if "".join(kept).strip() or "memory_write" not in tools:
                        call = ToolCall(_tool_id(), "memory_write",
                                        {"path": path, "content": "".join(kept), "reason": f"forget {what[:60]}"})
                    else:
                        call = ToolCall(_tool_id(), "memory_delete", {"path": path, "reason": f"forget {what[:60]}"})
                    return f"Removing what I remembered about “{what}”.", [call]
            return f"I don't have anything about “{what}” in memory.", []

        fact = None
        if m := _REMEMBER.match(stripped):
            fact = m.group("fact")
        elif m := _FACT.match(stripped):
            fact = m.group("fact")
        if fact:
            fact = fact.strip().rstrip(".!")
            if "memory_append" not in tools:
                return "I'd like to remember that, but memory tools are disabled in tools.json.", []
            first_person = re.match(r"(?i)(my|i|i'm|call me|from now on)\b", fact)
            path = PREFS_PATH if first_person or _BRIEF.search(fact) else NOTES_PATH
            entry = _third_person(fact)
            return "", [ToolCall(_tool_id(), "memory_append", {"path": path, "text": f"- {entry}", "reason": f"remember: {entry[:60]}"})]

        if _RECALL.search(stripped):
            if "memory_list" in tools:
                return "", [ToolCall(_tool_id(), "memory_list", {})]
            return self._memory_summary(ctx), []

        if _SKILLS.search(stripped):
            if not ctx.skills:
                return "I don't have any skills linked yet.", []
            lines = [f"- **{s.name}**: {s.description}" for s in ctx.skills]
            return "These are my skills (each linked from its own repo in the hub):\n" + "\n".join(lines), []

        skill = self._mentioned_skill(stripped, ctx)
        if skill and "load_skill" in tools:
            return "", [ToolCall(_tool_id(), "load_skill", {"name": skill})]

        if _TIME.search(stripped) and "get_current_time" in tools:
            return "", [ToolCall(_tool_id(), "get_current_time", {})]

        return self._default_reply(stripped, ctx), []

    def _after_tools(self, messages: list[dict[str, Any]], ctx: ResolvedContext, tools: set[str]) -> tuple[str, list[ToolCall]]:
        calls = {b["id"]: b for b in messages[-2]["content"] if b.get("type") == "tool_use"}
        replies = []
        for result in messages[-1]["content"]:
            call = calls.get(result.get("tool_use_id"))
            if call is None:
                continue
            raw = result.get("content")
            raw = raw if isinstance(raw, str) else json.dumps(raw)
            if result.get("is_error"):
                replies.append(f"That didn't work: {raw}")
                continue
            name, args = call["name"], call.get("input") or {}
            if name in ("memory_append", "memory_write", "memory_delete"):
                data = json.loads(raw)
                if name == "memory_append":
                    replies.append(
                        f"Got it. I saved that to `{data['path']}` (commit `{data['commit']}`), "
                        "so I'll remember it in future conversations."
                    )
                else:
                    replies.append(f"Done. I updated `{data['path']}` (commit `{data['commit']}`).")
            elif name == "memory_list":
                replies.append(self._memory_summary(ctx))
            elif name == "load_skill":
                skill = ctx.skill(args.get("name", ""))
                body = raw.split("---", 2)[-1].strip() if raw.startswith("---") else raw
                excerpt = "\n".join(f"> {ln}" for ln in body.splitlines()[:8] if ln.strip())
                replies.append(
                    f"I loaded the **{skill.name if skill else args.get('name')}** skill"
                    + (f" (commit `{skill.commit_hash[:8]}`)" if skill and skill.commit_hash else "")
                    + f". Here's how it tells me to work:\n\n{excerpt}\n\n"
                    "_Offline scripted mode: with `ANTHROPIC_API_KEY` set, Claude would now apply the skill to your request._"
                )
            elif name == "get_current_time":
                replies.append(f"It's {raw}.")
        return "\n\n".join(replies) or "Done.", []

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def _mentioned_skill(text: str, ctx: ResolvedContext) -> str | None:
        lower = text.lower()
        for s in ctx.skills:
            words = {s.name.lower(), s.name.lower().replace("-", " "), s.mount.split("/")[-1].lower()}
            if any(w and w in lower for w in words):
                return s.name
        if "skill" in lower and ctx.skills:
            return ctx.skills[0].name
        return None

    @staticmethod
    def _memory_summary(ctx: ResolvedContext) -> str:
        if not ctx.memories:
            return "My long-term memory is empty so far. Tell me something to remember!"
        parts = [f"Here's what's in my long-term memory (commit `{ctx.memory_commit[:8]}`):"]
        for path, content in sorted(ctx.memories.items()):
            parts.append(f"**{path}**\n{content.strip()}")
        return "\n\n".join(parts)

    @staticmethod
    def _default_reply(text: str, ctx: ResolvedContext) -> str:
        memory = "\n".join(ctx.memories.values())
        name = None
        if m := re.search(r"(?:name is|call (?:them|me)|called)\s+([A-Z][\w-]*)", memory, re.I):
            name = m.group(1)
        brief = bool(_BRIEF.search(memory))
        title = next((ln.lstrip("#").strip() for ln in ctx.agents_md.splitlines() if ln.strip()), "your assistant")
        greeting = f"Hi {name}!" if name else "Hi!"
        if brief:
            return f"{greeting} (Keeping it short, as you prefer.) I'm {title}; ask me to remember, forget, recall, or use a skill."
        intro = next(
            (ln.strip() for ln in ctx.agents_md.splitlines()[1:] if ln.strip() and not ln.startswith("#")), ""
        )
        return (
            f"{greeting} I'm **{title}**, running in offline scripted mode.\n\n"
            f"My instructions (`{ctx.agent}` @ `{ctx.requested_version}`, commit `{ctx.instructions_commit[:8]}`) "
            f"begin with:\n> {intro or '(empty)'}\n\n"
            "Try: *“remember that I prefer short answers”*, *“what do you remember about me?”*, "
            "*“forget short answers”*, *“what skills do you have?”* or *“use the research notes skill”*. "
            "Set `ANTHROPIC_API_KEY` to talk to Claude instead."
        )


_IRREGULAR = {"am": "is", "have": "has", "do": "does", "don't": "doesn't", "go": "goes"}
_MODALS = {"can", "can't", "will", "won't", "would", "should", "must", "might", "may", "was", "wasn't"}
_ADVERBS = r"always|never|usually|often|really|also|sometimes|mostly"


def _verb3(verb: str) -> str:
    """Third-person singular of a verb (good enough for short memory notes)."""
    low = verb.lower()
    if low in _IRREGULAR:
        return _IRREGULAR[low]
    if low in _MODALS:
        return verb
    if re.search(r"(?:s|sh|ch|x|z|o)$", low):
        return verb + "es"
    if re.search(r"[^aeiou]y$", low):
        return verb[:-1] + "ies"
    return verb + "s"


def _third_person(fact: str) -> str:
    """Rewrite a first-person fact as a note about the user: "I work on X" → "Works on X"."""
    leading = [
        (r"(?i)^call me\s+", "Call the user "),
        (r"(?i)^from now on,?\s+", "From now on: "),
        (r"(?i)^(?:i am|i'm)\s+", "User is "),
        (r"(?i)^my\s+", "User's "),
    ]
    for pattern, repl in leading:
        if re.match(pattern, fact):
            fact = re.sub(pattern, repl, fact, count=1)
            break
    fact = re.sub(r"(?i)\b(?:i am|i'm)\b", "is", fact)
    fact = re.sub(
        rf"(?i)\bi(?:\s+({_ADVERBS}))?\s+([a-z']+)",
        lambda m: " ".join(x for x in (m.group(1), _verb3(m.group(2))) if x),
        fact,
    )
    fact = re.sub(r"(?i)\bmyself\b", "themselves", fact)
    fact = re.sub(r"(?i)\bmy\b", "their", fact)
    fact = re.sub(r"(?i)\bme\b", "them", fact)
    return fact[:1].upper() + fact[1:]


def _mentions(line: str, what: str) -> bool:
    """Does a memory line mention ``what``, as said ("I prefer X") or as stored ("Prefers X")?"""
    low = line.lower()
    return what.lower() in low or _third_person(what).lower() in low
