"""The deep agent runtime: hub context in, a LangChain deep agent per turn, UI events out.

Every turn:

1. resolves the agent's context from the hub (instructions and skills at the
   thread's version, memory at latest), exactly like the classic playground;
2. builds a deep agent with ``create_deep_agent`` over a ``CompositeBackend`` that
   mounts the hub repo (``/memories/`` read-write, ``/skills/`` read-only) on top
   of per-thread scratch files;
3. streams the LangGraph run (``stream_mode=["messages", "updates"]``, subgraphs
   included) and translates it into the playground's SSE events, plus ``todos``
   and subagent labels;
4. keeps the LangGraph state (messages, scratch files, todos) in a Postgres
   checkpoint keyed by the thread id, and the UI transcript in the thread store.

The graph is rebuilt each turn because the context is: a promotion or an edit in
the hub takes effect on the next message without a restart.
"""

from __future__ import annotations

import logging
import re
import threading
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any, cast

from ctxhub import Client, CtxhubError
from ctxhub_playground.context import ResolvedContext, resolve_context
from ctxhub_playground.store import ThreadStore
from ctxhub_playground.tools import enabled_tools
from deepagents import MemoryMiddleware, create_deep_agent
from deepagents.backends import CompositeBackend, StateBackend
from deepagents.middleware.memory import MemoryState, MemoryStateUpdate
from deepagents.middleware.skills import SkillsMiddleware
from langchain.agents.middleware import TodoListMiddleware
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool
from langgraph.errors import GraphRecursionError
from langgraph.runtime import Runtime

from .backends import CommitRecord, HubMemoryBackend, HubSnapshotBackend, skill_dir, skills_view
from .config import Settings
from .models import ModelProvider

log = logging.getLogger(__name__)

PREFERENCES = "/memories/user/preferences.md"
LESSONS = "/memories/agent/lessons.md"
FS_TOOLS = ["ls", "read_file", "write_file", "edit_file", "delete", "glob", "grep"]
MEMORY_WRITE_TOOLS = {"memory_write", "memory_append", "memory_delete"}  # classic tools.json names


@tool
def get_current_time() -> str:
    """Get the current date and time in UTC."""
    return datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S UTC (%A)")


class FreshMemoryMiddleware(MemoryMiddleware):
    """Reload memory files on every turn.

    deepagents' ``MemoryMiddleware`` loads its sources once per thread and keeps
    them in the checkpoint. Here the hub is the source of truth: memory can change
    between turns (another thread, a person in the web UI, the CLI), so each turn
    reads it again.
    """

    def before_agent(self, state: MemoryState, runtime: Runtime, config: RunnableConfig) -> MemoryStateUpdate | None:  # type: ignore[override]
        fresh = cast(MemoryState, {k: v for k, v in state.items() if k != "memory_contents"})
        return super().before_agent(fresh, runtime, config)

    async def abefore_agent(self, state: MemoryState, runtime: Runtime, config: RunnableConfig) -> MemoryStateUpdate | None:  # type: ignore[override]
        fresh = cast(MemoryState, {k: v for k, v in state.items() if k != "memory_contents"})
        return await super().abefore_agent(fresh, runtime, config)


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9-]+", "-", text.lower()).strip("-") or "subagent"


def _messages(value: Any) -> list[Any]:
    if value is None:
        return []
    value = getattr(value, "value", value)  # Overwrite(...) wrappers
    return list(value) if isinstance(value, list | tuple) else [value]


class Turn:
    """Settings derived from the resolved context for one turn."""

    def __init__(self, ctx: ResolvedContext, memory_inline_bytes: int) -> None:
        enabled = set(enabled_tools(ctx.tools_config))
        self.ctx = ctx
        self.memory_writable = bool(MEMORY_WRITE_TOOLS & enabled)
        self.skills_readable = "load_skill" in enabled
        self.time_tool = "get_current_time" in enabled
        # Memory files go into the prompt (deepagents memory middleware) up to the byte budget.
        self.memory_sources: list[str] = []
        self.memory_unloaded: list[str] = []
        used = 0
        for path, content in sorted(ctx.memories.items()):
            size = len(content.encode())
            if used + size <= memory_inline_bytes:
                self.memory_sources.append("/" + path)
                used += size
            else:
                self.memory_unloaded.append("/" + path)
        for default in (PREFERENCES, LESSONS):  # missing files are skipped; once created they load
            if default[1:] not in ctx.memories:
                self.memory_sources.append(default)
        self.subagents = [
            {
                "name": _slug(sa["mount"].rstrip("/").split("/")[-1]),
                "description": sa["summary"],
                "system_prompt": ctx.files.get(f"{sa['mount']}/AGENTS.md", "") or sa["summary"],
            }
            for sa in ctx.subagents
            if not sa.get("error")
        ]

    @property
    def tool_names(self) -> list[str]:
        return ["write_todos", "task", *FS_TOOLS, *(["get_current_time"] if self.time_tool else [])]

    def filesystem(self) -> list[dict[str, str]]:
        ctx = self.ctx
        mounts = [
            {
                "path": "/memories/",
                "source": f"{ctx.agent}:latest · memories/",
                "access": "read-write · each write is a commit" if self.memory_writable else "read-only (tools.json)",
            }
        ]
        if self.skills_readable:
            mounts.append({"path": "/skills/", "source": f"linked skills @ {ctx.requested_version}", "access": "read-only"})
        mounts.append({"path": "/ (anything else)", "source": "this thread's checkpoint", "access": "scratch, never committed"})
        return mounts

    def system_prompt(self) -> str:
        ctx = self.ctx
        lines = [
            ctx.agents_md.strip() or "You are a helpful assistant.",
            "",
            "---",
            "# Runtime context",
            "",
            "You run as a deep agent. Your context hub repo is mounted into your filesystem:",
        ]
        if self.memory_writable:
            lines.append(
                "- `/memories/`: your durable long-term memory, persisted across conversations. Every `write_file`, "
                "`edit_file` or `delete` there is a versioned commit in the context hub that operators can review and "
                f"revert. Keep user facts and preferences in `{PREFERENCES}` and lessons in `{LESSONS}`. Read a file "
                "before you change it, add to it with `edit_file` instead of overwriting it, and never store secrets."
            )
        else:
            lines.append("- `/memories/`: your long-term memory, read-only for this agent (memory writes are disabled in tools.json).")
        if self.skills_readable:
            lines.append("- `/skills/`: the skills linked into this agent at this version. Read-only.")
        elif ctx.skills:
            lines.append("- Skills (reading them is disabled in tools.json; rely on these descriptions):")
            lines += [f"  - **{s.name}**: {s.description}" for s in ctx.skills if not s.error]
        lines += [
            "- Every other path (for example `/workspace/`): scratch files private to this conversation. They are kept "
            "with the thread but never committed to the hub.",
            "",
            "Use `write_todos` to plan work with several steps, and `task` to hand a self-contained subtask to a "
            "subagent that works in its own context and returns only its result.",
        ]
        if self.memory_unloaded:
            lines.append("More memory files exist but were not loaded into this prompt (read them with `read_file`): "
                         + ", ".join(f"`{p}`" for p in self.memory_unloaded))
        lines += [
            "",
            "## Session",
            f"Agent `{ctx.agent}` · instructions @ `{ctx.requested_version}` ({ctx.instructions_commit[:8]}) · "
            f"today is {datetime.now(UTC):%Y-%m-%d}.",
        ]
        return "\n".join(lines)


class DeepAgentRunner:
    def __init__(self, hub: Client, store: ThreadStore, checkpointer: Any, provider: ModelProvider, settings: Settings) -> None:
        self.hub = hub
        self.store = store
        self.checkpointer = checkpointer  # object with ``.saver`` (a LangGraph checkpointer), opened at startup
        self.provider = provider
        self.settings = settings

    # ------------------------------------------------------------------ context
    def _resolve(self, agent: str, version: str | None) -> Turn:
        ctx = resolve_context(self.hub, agent, version, memory_inline_bytes=self.settings.memory_inline_bytes)
        return Turn(ctx, self.settings.memory_inline_bytes)

    def _context_event(self, turn: Turn) -> dict[str, Any]:
        event = turn.ctx.to_event(turn.tool_names)
        event.update(
            runtime="deepagent",
            filesystem=turn.filesystem(),
            subagent_names=["general-purpose", *(s["name"] for s in turn.subagents)],
            skills=[{**s, "path": f"/skills/{skill_dir(info)}/SKILL.md"} for s, info in zip(event["skills"], turn.ctx.skills, strict=True)],
        )
        return event

    def preview_context(self, agent: str, version: str | None) -> dict[str, Any]:
        return self._context_event(self._resolve(agent, version))

    def delete_thread(self, thread_id: uuid.UUID) -> None:
        saver = getattr(self.checkpointer, "saver", None)
        if saver is not None:
            saver.delete_thread(str(thread_id))

    # ------------------------------------------------------------------ build
    def build(self, turn: Turn, on_commit: Any = None) -> tuple[Any, HubMemoryBackend]:
        ctx = turn.ctx
        memory = HubMemoryBackend(self.hub.with_actor(f"agent:{ctx.handle}"), ctx, writable=turn.memory_writable, on_commit=on_commit)
        routes: dict[str, Any] = {"/memories/": memory}
        if turn.skills_readable:
            routes["/skills/"] = HubSnapshotBackend(skills_view(ctx), mount="/skills/", version=ctx.requested_version)
        backend = CompositeBackend(default=StateBackend(), routes=routes)
        middleware: list[Any] = [
            TodoListMiddleware(),
            FreshMemoryMiddleware(backend=backend, sources=turn.memory_sources),
            *self.provider.middleware(),
        ]
        if turn.skills_readable:
            middleware.append(SkillsMiddleware(backend=backend, sources=[("/skills/", "Context hub")]))
        agent = create_deep_agent(
            model=self.provider.for_turn(ctx, memory_writable=turn.memory_writable, skills_readable=turn.skills_readable),
            tools=[get_current_time] if turn.time_tool else [],
            system_prompt=turn.system_prompt(),
            middleware=middleware,
            subagents=turn.subagents or None,
            backend=backend,
            checkpointer=self.checkpointer.saver,
            name=ctx.handle,
        )
        return agent, memory

    # ------------------------------------------------------------------ turn
    def run_turn(self, thread_id: uuid.UUID, user_text: str, version: str | None = None) -> Iterator[dict[str, Any]]:
        lock = self.store.lock(thread_id)
        if not lock.acquire(blocking=False):
            yield {"type": "error", "message": "This thread is already answering; wait for it to finish."}
            return
        try:
            yield from self._run_turn(thread_id, user_text, version)
        finally:
            lock.release()

    def _run_turn(self, thread_id: uuid.UUID, user_text: str, version: str | None) -> Iterator[dict[str, Any]]:
        thread = self.store.get(thread_id)
        if thread is None:
            yield {"type": "error", "message": "Thread not found."}
            return
        version = version or thread["version"] or "latest"
        transcript: list[dict[str, Any]] = list(thread["transcript"])
        title = user_text.strip().splitlines()[0][:60] if not transcript else None
        transcript.append({"role": "user", "text": user_text, "version": version})

        try:
            turn = self._resolve(thread["agent"], version)
        except CtxhubError as exc:
            transcript.append({"role": "error", "text": f"Could not load context: {exc}"})
            self.store.save(thread_id, api_messages=[], transcript=transcript, title=title, version=version)
            yield {"type": "error", "message": f"Could not load agent context from the hub: {exc}"}
            yield {"type": "done"}
            return

        commits: dict[str, list[CommitRecord]] = {}
        commits_lock = threading.Lock()

        def on_commit(record: CommitRecord) -> None:
            with commits_lock:
                commits.setdefault(record.path.rstrip("/"), []).append(record)

        def take_commit(path: str) -> CommitRecord | None:
            with commits_lock:
                records = commits.get(path.rstrip("/"))
                return records.pop(0) if records else None

        yield self._context_event(turn)
        try:
            agent, memory = self.build(turn, on_commit)
        except Exception as exc:  # a bad linked sub-agent or middleware config must not wedge the thread
            log.exception("could not build the deep agent")
            transcript.append({"role": "error", "text": f"Could not build the agent: {exc}"})
            self.store.save(thread_id, api_messages=[], transcript=transcript, title=title, version=version)
            yield {"type": "error", "message": f"Could not build the agent: {type(exc).__name__}: {exc}"}
            yield {"type": "done"}
            return

        inputs: dict[str, Any] = {"messages": [HumanMessage(user_text)]}
        if turn.skills_readable:
            inputs["skills_metadata"] = None  # re-list skills from the hub this turn (deepagents caches them per thread)
        config = {"configurable": {"thread_id": str(thread_id)}, "recursion_limit": self.settings.recursion_limit}

        pending: dict[str, dict[str, Any]] = {}  # tool_call_id → name/args/subagent
        open_tasks: list[str] = []  # subagent_type of root `task` calls not yet answered
        labels: dict[str, str] = {}  # subgraph namespace → subagent label
        usage: list[dict[str, Any]] = []
        error: str | None = None

        def label(ns: tuple[str, ...]) -> str | None:
            if not ns:
                return None
            if ns[0] not in labels:
                taken = list(labels.values())
                free = [t for t in open_tasks if taken.count(t) < open_tasks.count(t)]
                labels[ns[0]] = free[0] if free else "subagent"
            return labels[ns[0]]

        try:
            for ns, mode, data in agent.stream(inputs, config, stream_mode=["messages", "updates"], subgraphs=True):
                if mode == "messages":
                    chunk, meta = data
                    if not ns and isinstance(chunk, AIMessageChunk | AIMessage) and meta.get("langgraph_node") == "model":
                        if text := str(chunk.text):
                            yield {"type": "text_delta", "text": text}
                    continue
                for update in (data or {}).values():
                    if not isinstance(update, dict):
                        continue
                    for msg in _messages(update.get("messages")):
                        if isinstance(msg, AIMessage):
                            sub = label(ns)
                            if not ns:
                                if msg.usage_metadata:
                                    usage.append(dict(msg.usage_metadata))
                                if text := str(msg.text).strip():
                                    model = msg.response_metadata.get("model_name") or self.provider.model_id
                                    transcript.append({"role": "assistant", "text": text, "model": model})
                                    yield {"type": "message", "text": text, "model": model}
                            for call in msg.tool_calls:
                                pending[call["id"]] = {"name": call["name"], "input": call["args"], "subagent": sub}
                                if not ns and call["name"] == "task":
                                    open_tasks.append(str(call["args"].get("subagent_type") or "subagent"))
                                yield {"type": "tool_call", "id": call["id"], "name": call["name"], "input": call["args"], "subagent": sub}
                        elif isinstance(msg, ToolMessage):
                            call = pending.pop(msg.tool_call_id, {"name": msg.name or "tool", "input": {}, "subagent": label(ns)})
                            if not ns and call["name"] == "task":
                                kind = str(call["input"].get("subagent_type") or "subagent")
                                if kind in open_tasks:
                                    open_tasks.remove(kind)
                            path = str(call["input"].get("file_path") or call["input"].get("path") or "") or None
                            record = take_commit(path) if path and call["name"] in ("write_file", "edit_file", "delete") else None
                            event = {
                                "type": "tool_result",
                                "id": msg.tool_call_id,
                                "name": call["name"],
                                "input": call["input"],
                                "output": str(msg.text) if msg.content else "",
                                "is_error": msg.status == "error",
                                "commit_hash": record.commit_hash if record else None,
                                "url": record.url if record else None,
                                "path": path,
                                "subagent": call["subagent"],
                            }
                            transcript.append({"role": "tool", **{k: v for k, v in event.items() if k != "type"}})
                            yield event
                            if record and record.created:
                                memory_commit, memories = memory.snapshot()
                                yield {"type": "memory", "memory_commit": memory_commit, "memories": memories}
                    if not ns and "todos" in update:
                        yield {"type": "todos", "todos": update["todos"]}
        except GraphRecursionError:
            error = f"Stopped after {self.settings.recursion_limit} steps (the LangGraph recursion limit)."
        except Exception as exc:  # keep the thread usable whatever happens
            error = describe_error(exc)
            if error.startswith("Unexpected"):
                log.exception("deep agent turn failed")

        if error:
            transcript.append({"role": "error", "text": error})
            yield {"type": "error", "message": error}
        self.store.save(thread_id, api_messages=[], transcript=transcript, title=title, version=version)
        memory_commit, _ = memory.snapshot()
        yield {"type": "done", "memory_commit": memory_commit, "usage": usage}


def describe_error(exc: Exception) -> str:
    """A user-facing message for a failed turn (model refusal, API errors, anything else)."""
    from langchain_core.exceptions import ModelRefusalError

    if isinstance(exc, ModelRefusalError):
        return "The model declined this request."
    try:
        import anthropic
    except ImportError:  # pragma: no cover - langchain-anthropic depends on it
        anthropic = None
    if anthropic is not None:
        if isinstance(exc, anthropic.AuthenticationError):
            return "Anthropic authentication failed; check ANTHROPIC_API_KEY or `ant auth login`."
        if isinstance(exc, anthropic.RateLimitError):
            return "Rate limited by the Anthropic API (after retries); try again shortly."
        if isinstance(exc, anthropic.BadRequestError):
            return f"Anthropic API rejected the request: {exc.message}"
        if isinstance(exc, anthropic.APIStatusError):
            return f"Anthropic API error {exc.status_code}: {exc.message}"
        if isinstance(exc, anthropic.APIConnectionError):
            return "Could not reach the Anthropic API."
    return f"Unexpected error: {type(exc).__name__}: {exc}"
