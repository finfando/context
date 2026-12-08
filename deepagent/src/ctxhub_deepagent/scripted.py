"""An offline, deterministic LangChain chat model for the deep agent.

It plays the model's part in the real deepagents graph: it emits ordinary
``tool_calls`` for the built-in tools (``write_file``, ``edit_file``,
``read_file``, ``delete``, ``ls``, ``write_todos``, ``task``), so the filesystem
middleware, the hub-backed ``/memories/`` route, subagents and checkpoints all
run for real without an API key. It understands the same phrasings as the
classic playground's scripted model, plus "plan … / delegate …", which plans
with ``write_todos``, hands the work to the ``general-purpose`` subagent and
keeps the findings in scratch space.
"""

from __future__ import annotations

import json
import re
import time
import uuid
from collections.abc import Iterator
from typing import Any

from ctxhub_playground.context import ResolvedContext
from ctxhub_playground.llm.scripted import (
    _BRIEF,
    _FACT,
    _FORGET,
    _RECALL,
    _REMEMBER,
    _SKILLS,
    _TIME,
    NOTES_PATH,
    PREFS_PATH,
    ScriptedModel,
    _mentions,
    _third_person,
)
from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    BaseMessage,
    HumanMessage,
    ToolMessage,
)
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import Field

from .backends import skill_dir

_DELEGATE = re.compile(r"\b(?:plan|delegate|sub-?agents?|break (?:it|this) down)\b", re.I)
SCRATCH_NOTES = "/workspace/notes.md"


def _call(name: str, args: dict[str, Any]) -> dict[str, Any]:
    return {"id": "call_" + uuid.uuid4().hex[:16], "name": name, "args": args, "type": "tool_call"}


def _text(message: BaseMessage) -> str:
    return str(message.text)


class ScriptedChatModel(BaseChatModel):
    """Deterministic stand-in for Claude; one instance per turn, bound to that turn's context."""

    ctx: Any = Field(default=None, exclude=True)  # ResolvedContext; kept current by the memory backend
    memory_writable: bool = True
    skills_readable: bool = True
    delay: float = 0.015
    model_name: str = "scripted-offline"

    @property
    def _llm_type(self) -> str:
        return "ctxhub-scripted"

    def bind_tools(self, tools: Any, *, tool_choice: Any = None, **kwargs: Any) -> Any:
        names = [convert_to_openai_tool(t)["function"]["name"] for t in tools]
        return self.bind(tools=names, **kwargs)

    # ------------------------------------------------------------------ LangChain protocol
    def _generate(self, messages: list[BaseMessage], stop: list[str] | None = None,
                  run_manager: CallbackManagerForLLMRun | None = None, **kwargs: Any) -> ChatResult:
        return ChatResult(generations=[ChatGeneration(message=self._respond(messages, kwargs.get("tools") or []))])

    def _stream(self, messages: list[BaseMessage], stop: list[str] | None = None,
                run_manager: CallbackManagerForLLMRun | None = None, **kwargs: Any) -> Iterator[ChatGenerationChunk]:
        reply = self._respond(messages, kwargs.get("tools") or [])
        for word in re.findall(r"\S+\s*|\s+", _text(reply)):
            if self.delay:
                time.sleep(self.delay)
            chunk = ChatGenerationChunk(message=AIMessageChunk(content=word))
            if run_manager:
                run_manager.on_llm_new_token(word, chunk=chunk)
            yield chunk
        yield ChatGenerationChunk(
            message=AIMessageChunk(
                content="",
                tool_call_chunks=[
                    {"name": c["name"], "args": json.dumps(c["args"]), "id": c["id"], "index": i, "type": "tool_call_chunk"}
                    for i, c in enumerate(reply.tool_calls)
                ],
                response_metadata={"model_name": self.model_name, "stop_reason": "tool_use" if reply.tool_calls else "end_turn"},
            )
        )

    # ------------------------------------------------------------------ planning
    def _respond(self, messages: list[BaseMessage], tools: list[str]) -> AIMessage:
        available = set(tools)
        last = messages[-1]
        subagent = "task" not in available  # subagents get no `task` tool
        if subagent:
            task = next((_text(m) for m in messages if isinstance(m, HumanMessage)), "")
            if isinstance(last, ToolMessage) or "ls" not in available:
                text, calls = self._subagent(task, _text(last) if isinstance(last, ToolMessage) else ""), []
            else:  # look around in its own context first, so its tool calls show up under the subagent
                text, calls = "", [_call("ls", {"path": "/skills" if self.skills_readable else "/"})]
        elif isinstance(last, ToolMessage):
            i = max(i for i, m in enumerate(messages) if isinstance(m, AIMessage))
            results = {m.tool_call_id: m for m in messages[i + 1:] if isinstance(m, ToolMessage)}
            text, calls = self._after_tools(messages[i], results)
        else:
            text, calls = self._plan(_text(last), available)
        return AIMessage(content=text, tool_calls=calls, response_metadata={"model_name": self.model_name})

    def _plan(self, text: str, tools: set[str]) -> tuple[str, list[dict[str, Any]]]:
        ctx: ResolvedContext = self.ctx
        stripped = text.strip()
        memories = dict(ctx.memories)

        if m := _FORGET.match(stripped):
            what = m.group("what").strip()
            if not self.memory_writable:
                return "I can't change my memory: memory writes are disabled in tools.json.", []
            for path, content in sorted(memories.items()):
                lines = content.splitlines(keepends=True)
                kept = [ln for ln in lines if not _mentions(ln, what)]
                if len(kept) != len(lines):
                    if "".join(kept).strip():
                        call = _call("edit_file", {"file_path": "/" + path, "old_string": content, "new_string": "".join(kept)})
                    else:
                        call = _call("delete", {"file_path": "/" + path})
                    return f"Removing what I remembered about “{what}”.", [call]
            return f"I don't have anything about “{what}” in memory.", []

        fact = None
        if m := _REMEMBER.match(stripped) or _FACT.match(stripped):
            fact = m.group("fact").strip().rstrip(".!")
        if fact:
            if not self.memory_writable:
                return "I'd like to remember that, but memory writes are disabled in tools.json.", []
            first_person = re.match(r"(?i)(my|i|i'm|call me|from now on)\b", fact)
            path = PREFS_PATH if first_person or _BRIEF.search(fact) else NOTES_PATH
            entry = f"- {_third_person(fact)}\n"
            current = memories.get(path)
            if current is None:
                return "", [_call("write_file", {"file_path": "/" + path, "content": entry})]
            sep = "" if current.endswith("\n") or not current else "\n"
            return "", [_call("edit_file", {"file_path": "/" + path, "old_string": current, "new_string": current + sep + entry})]

        if _RECALL.search(stripped):
            if memories:
                return "", [_call("read_file", {"file_path": "/" + p}) for p in sorted(memories)[:4]]
            return "", [_call("ls", {"path": "/memories"})]

        if _SKILLS.search(stripped):
            if not ctx.skills:
                return "I don't have any skills linked yet.", []
            lines = [f"- **{s.name}**: {s.description} (`/skills/{skill_dir(s)}/SKILL.md`)" for s in ctx.skills]
            return "These are my skills, mounted read-only from the hub at this version:\n" + "\n".join(lines), []

        if _DELEGATE.search(stripped) and {"task", "write_todos"} <= tools:
            topic = re.sub(r"(?i)^\s*(?:please\s+)?(?:plan|delegate)\s*(?:a|an|the)?\s*", "", stripped)
            topic = re.sub(r"(?i),?\s+and\s+(?:delegate|hand|use a sub-?agent|break).*$", "", topic).rstrip(".!? ") or stripped
            todos = [
                {"content": f"Research: {topic[:80]}", "status": "in_progress"},
                {"content": f"Keep the findings in {SCRATCH_NOTES}", "status": "pending"},
                {"content": "Summarise the answer", "status": "pending"},
            ]
            task = {"description": f"Research this and report concise findings: {stripped}", "subagent_type": "general-purpose"}
            return "I'll plan this and hand the research to a subagent.", [_call("write_todos", {"todos": todos}), _call("task", task)]

        skill = ScriptedModel._mentioned_skill(stripped, ctx)
        if skill and self.skills_readable:
            return "", [_call("read_file", {"file_path": f"/skills/{skill_dir(ctx.skill(skill))}/SKILL.md"})]

        if _TIME.search(stripped) and "get_current_time" in tools:
            return "", [_call("get_current_time", {})]

        return self._default_reply(), []

    def _after_tools(self, ai: AIMessage, results: dict[str, ToolMessage]) -> tuple[str, list[dict[str, Any]]]:
        ctx: ResolvedContext = self.ctx
        names = {c["name"] for c in ai.tool_calls}
        by_name = {c["name"]: c for c in ai.tool_calls}

        if {"write_todos", "task"} <= names and by_name["task"]["id"] in results:
            findings = _text(results[by_name["task"]["id"]]).strip()
            todos = [{**t, "status": "completed"} for t in by_name["write_todos"]["args"]["todos"]]
            note = f"# Notes\n\n{findings}\n"
            return "", [_call("write_todos", {"todos": todos}), _call("write_file", {"file_path": SCRATCH_NOTES, "content": note})]
        if "write_todos" in names and by_name.get("write_file", {}).get("args", {}).get("file_path") == SCRATCH_NOTES:
            findings = by_name["write_file"]["args"]["content"].split("\n", 2)[-1].strip()
            excerpt = "\n".join(f"> {ln}" for ln in findings.splitlines()[:6])
            return (
                "Done. I planned the work with `write_todos`, delegated the research to the `general-purpose` subagent "
                f"and kept its findings in `{SCRATCH_NOTES}`, which is scratch space for this conversation only "
                f"(not a hub commit).\n\n{excerpt}"
            ), []

        replies: list[str] = []
        summarised = False
        for call in ai.tool_calls:
            result = results.get(call["id"])
            if result is None:
                continue
            output = _text(result)
            if result.status == "error":
                replies.append(f"That didn't work: {output}")
                continue
            path = str(call["args"].get("file_path") or call["args"].get("path") or "")
            name = call["name"]
            if path.startswith("/memories") and name in ("write_file", "edit_file", "delete"):
                commit = f"commit `{ctx.memory_commit[:8]}`"
                grew = name == "write_file" or len(call["args"].get("new_string", "")) > len(call["args"].get("old_string", ""))
                if name == "delete":
                    replies.append(f"Done. I deleted `{path[1:]}` ({commit}).")
                elif grew:
                    replies.append(f"Got it. I saved that to `{path[1:]}` ({commit}), so I'll remember it in future conversations.")
                else:
                    replies.append(f"Done. I updated `{path[1:]}` ({commit}).")
            elif path.startswith("/memories") and not summarised:
                summarised = True
                replies.append(ScriptedModel._memory_summary(ctx))
            elif path.startswith("/skills/") and name == "read_file":
                skill = next((s for s in ctx.skills if path.startswith(f"/skills/{skill_dir(s)}/")), None)
                body = ctx.files.get(f"{skill.mount}/SKILL.md", output) if skill else output
                body = body.split("---", 2)[-1].strip() if body.startswith("---") else body
                excerpt = "\n".join(f"> {ln}" for ln in body.splitlines()[:8] if ln.strip())
                replies.append(
                    f"I read the **{skill.name if skill else path}** skill"
                    + (f" (commit `{skill.commit_hash[:8]}`)" if skill and skill.commit_hash else "")
                    + f". Here's how it tells me to work:\n\n{excerpt}\n\n"
                    "_Offline scripted mode: with `ANTHROPIC_API_KEY` set, Claude would now apply the skill to your request._"
                )
            elif name == "get_current_time":
                replies.append(f"It's {output}.")
        return "\n\n".join(replies) or "Done.", []

    @staticmethod
    def _subagent(task: str, listing: str) -> str:
        topic = task.split(":", 1)[-1].strip()
        seen = ", ".join(sorted({p.rstrip("/").split("/")[-1] for p in re.findall(r"/[\w./-]+", listing)})) or "nothing"
        return (
            f"Findings for “{topic[:120]}” (offline scripted subagent):\n"
            f"- I worked in my own context with the same filesystem; I looked at the skills and saw: {seen}.\n"
            "- Only this summary returns to the main agent; my intermediate steps stay in my context.\n"
            "- I can't do real research offline; with `ANTHROPIC_API_KEY` set, Claude does this step."
        )

    def _default_reply(self) -> str:
        ctx: ResolvedContext = self.ctx
        memory = "\n".join(ctx.memories.values())
        m = re.search(r"(?:name is|call (?:them|me)|called)\s+([A-Z][\w-]*)", memory, re.I)
        greeting = f"Hi {m.group(1)}!" if m else "Hi!"
        title = next((ln.lstrip("#").strip() for ln in ctx.agents_md.splitlines() if ln.strip()), "your assistant")
        if _BRIEF.search(memory):
            return f"{greeting} (Keeping it short, as you prefer.) I'm {title}, running as a deep agent. Ask me to remember, recall, plan or use a skill."
        return (
            f"{greeting} I'm **{title}**, running as a LangChain **deep agent** in offline scripted mode.\n\n"
            f"My instructions are `{ctx.agent}` @ `{ctx.requested_version}` (commit `{ctx.instructions_commit[:8]}`). "
            "My hub repo is mounted as files: `/memories/` (every write is a hub commit), `/skills/` (read-only at this "
            "version), and scratch space for this conversation everywhere else.\n\n"
            "Try: *“remember that I prefer short answers”*, *“what do you remember about me?”*, "
            "*“plan a comparison of Postgres and MySQL and delegate the research”* or *“use the research notes skill”*. "
            "Set `ANTHROPIC_API_KEY` to talk to Claude instead."
        )
