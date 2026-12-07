"""The agent loop: pull context from the hub, run the model, execute tools, persist.

Each call to :meth:`Agent.run_turn` is a generator of UI events (sent over SSE):
``context`` → (``text_delta``* · ``tool_call`` · ``tool_result``)* → ``message`` → ``done``
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Iterator
from typing import Any

from ctxhub import Client, CtxhubError

from .context import ResolvedContext, resolve_context
from .llm import ChatModel, ModelError
from .store import ThreadStore
from .tools import ToolRuntime, enabled_tools

log = logging.getLogger(__name__)


def consistent_history(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Trim back to the last *complete* exchange: a final assistant message without ``tool_use``.

    Used after a failed turn so the next request never replays a dangling user
    message or a ``tool_use`` that has no matching ``tool_result``.
    """
    out = list(messages)

    def complete(m: dict[str, Any]) -> bool:
        if m["role"] != "assistant":
            return False
        content = m["content"]
        return not (isinstance(content, list) and any(isinstance(b, dict) and b.get("type") == "tool_use" for b in content))

    while out and not complete(out[-1]):
        out.pop()
    return out


class Agent:
    def __init__(self, hub: Client, store: ThreadStore, model: ChatModel, *, max_tool_rounds: int = 8,
                 memory_inline_bytes: int = 24_000) -> None:
        self.hub = hub
        self.store = store
        self.model = model
        self.max_tool_rounds = max_tool_rounds
        self.memory_inline_bytes = memory_inline_bytes

    def preview_context(self, agent: str, version: str | None) -> dict[str, Any]:
        ctx = resolve_context(self.hub, agent, version, memory_inline_bytes=self.memory_inline_bytes)
        return ctx.to_event(enabled_tools(ctx.tools_config))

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
        messages: list[dict[str, Any]] = consistent_history(thread["api_messages"])
        title = user_text.strip().splitlines()[0][:60] if not transcript else None
        transcript.append({"role": "user", "text": user_text, "version": version})

        try:
            ctx: ResolvedContext = resolve_context(
                self.hub, thread["agent"], version, memory_inline_bytes=self.memory_inline_bytes
            )
        except CtxhubError as exc:
            transcript.append({"role": "error", "text": f"Could not load context: {exc}"})
            self.store.save(thread_id, api_messages=messages, transcript=transcript, title=title, version=version)
            yield {"type": "error", "message": f"Could not load agent context from the hub: {exc}"}
            yield {"type": "done"}
            return

        tool_names = enabled_tools(ctx.tools_config)
        runtime = ToolRuntime(self.hub.with_actor(f"agent:{ctx.handle}"), ctx, tool_names)
        tools = runtime.definitions()
        yield ctx.to_event(tool_names)

        messages.append({"role": "user", "content": user_text})
        usage: list[dict[str, Any]] = []
        error: str | None = None
        try:
            for _ in range(self.max_tool_rounds):
                turn = yield from self.model.stream_turn(
                    system=ctx.system_blocks(tool_names), messages=messages, tools=tools, context=ctx
                )
                if turn.usage:
                    usage.append(turn.usage)
                messages.append({"role": "assistant", "content": turn.content})
                if turn.text:
                    transcript.append({"role": "assistant", "text": turn.text, "model": turn.model})
                    yield {"type": "message", "text": turn.text, "model": turn.model}
                if turn.stop_reason == "pause_turn":
                    continue
                if not turn.tool_calls:
                    break
                results = []
                for call in turn.tool_calls:
                    yield {"type": "tool_call", "id": call.id, "name": call.name, "input": call.input}
                    outcome = runtime.execute(call.name, call.input)
                    event = {
                        "type": "tool_result",
                        "id": call.id,
                        "name": call.name,
                        "input": call.input,
                        "output": outcome.content,
                        "is_error": outcome.is_error,
                        "commit_hash": outcome.commit_hash,
                        "url": outcome.url,
                        "path": outcome.path,
                    }
                    transcript.append({"role": "tool", **{k: v for k, v in event.items() if k != "type"}})
                    yield event
                    results.append(
                        {"type": "tool_result", "tool_use_id": call.id, "content": outcome.content, "is_error": outcome.is_error}
                    )
                messages.append({"role": "user", "content": results})
                if runtime.memory_changed:
                    yield {"type": "memory", "memory_commit": ctx.memory_commit, "memories": dict(sorted(ctx.memories.items()))}
            else:
                error = f"Stopped after {self.max_tool_rounds} tool rounds."
        except ModelError as exc:
            error = str(exc)
        except Exception as exc:  # keep the thread usable whatever happens
            log.exception("turn failed")
            error = f"Unexpected error: {type(exc).__name__}: {exc}"

        if error:
            transcript.append({"role": "error", "text": error})
            yield {"type": "error", "message": error}
            messages = consistent_history(messages)
        self.store.save(thread_id, api_messages=messages, transcript=transcript, title=title, version=version)
        yield {"type": "done", "memory_commit": ctx.memory_commit, "usage": usage}
