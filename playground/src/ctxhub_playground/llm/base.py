"""The interface every model adapter implements.

``stream_turn`` is a generator: it yields UI events (``text_delta``, ``text_reset``)
while the model runs and *returns* the finished :class:`ModelTurn`, so the agent
loop can write ``turn = yield from model.stream_turn(...)``.
"""

from __future__ import annotations

from collections.abc import Generator
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from ..context import ResolvedContext


@dataclass
class ToolCall:
    id: str
    name: str
    input: Any


@dataclass
class ModelTurn:
    #: Assistant content blocks in Messages API *param* format (echoed back next request).
    content: list[dict[str, Any]]
    stop_reason: str
    text: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    model: str = ""
    usage: dict[str, Any] | None = None


class ModelError(Exception):
    """A model-level failure the user should see (refusal, truncation, API error)."""


class ChatModel(Protocol):
    name: str  # "claude" | "scripted"
    model_id: str

    def stream_turn(
        self,
        *,
        system: list[dict[str, Any]],
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        context: ResolvedContext,
    ) -> Generator[dict[str, Any], None, ModelTurn]: ...
