"""Chat models for the deep agent: Claude through ``langchain-anthropic``, or the offline scripted model."""

from __future__ import annotations

from typing import Any, Protocol

from ctxhub_playground.config import anthropic_credentials_available
from ctxhub_playground.context import ResolvedContext
from langchain_core.language_models import BaseChatModel

from .config import Settings


class ModelProvider(Protocol):
    name: str  # "claude" | "scripted"
    model_id: str

    def for_turn(self, ctx: ResolvedContext, *, memory_writable: bool, skills_readable: bool) -> BaseChatModel: ...

    def middleware(self) -> list[Any]: ...


class ClaudeProvider:
    """``ChatAnthropic`` with adaptive thinking, an explicit effort and streaming.

    Refusals and API errors fall back client-side to ``fallback_model`` through
    LangChain's ``ModelFallbackMiddleware`` (deepagents' ``ModelRefusalMiddleware``
    turns a refusal into the error it catches).
    """

    name = "claude"

    def __init__(self, settings: Settings) -> None:
        from langchain_anthropic import ChatAnthropic

        def chat(model: str) -> BaseChatModel:
            return ChatAnthropic(
                model=model,
                max_tokens=settings.max_tokens,
                thinking={"type": "adaptive"},
                effort=settings.effort,
                streaming=True,  # long outputs and big max_tokens: stream to avoid request timeouts
            )

        self.model_id = settings.model
        self.model = chat(settings.model)
        self.fallback = chat(settings.fallback_model) if settings.fallback_model else None

    def for_turn(self, ctx: ResolvedContext, *, memory_writable: bool, skills_readable: bool) -> BaseChatModel:
        return self.model

    def middleware(self) -> list[Any]:
        if self.fallback is None:
            return []
        from langchain.agents.middleware import ModelFallbackMiddleware

        return [ModelFallbackMiddleware(self.fallback)]


class ScriptedProvider:
    name = "scripted"
    model_id = "scripted-offline"

    def __init__(self, delay: float = 0.015) -> None:
        self.delay = delay

    def for_turn(self, ctx: ResolvedContext, *, memory_writable: bool, skills_readable: bool) -> BaseChatModel:
        from .scripted import ScriptedChatModel

        return ScriptedChatModel(ctx=ctx, memory_writable=memory_writable, skills_readable=skills_readable, delay=self.delay)

    def middleware(self) -> list[Any]:
        return []


def make_provider(settings: Settings) -> ModelProvider:
    if settings.llm == "claude" or (settings.llm == "auto" and anthropic_credentials_available()):
        return ClaudeProvider(settings)
    return ScriptedProvider(delay=settings.scripted_delay)
