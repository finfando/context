"""Model adapters: Claude (Anthropic SDK) and an offline scripted model with the same interface."""

from __future__ import annotations

from ..config import Settings, anthropic_credentials_available
from .base import ChatModel, ModelError, ModelTurn, ToolCall


def make_model(settings: Settings) -> ChatModel:
    use_claude = settings.llm == "claude" or (settings.llm == "auto" and anthropic_credentials_available())
    if use_claude:
        from .claude import ClaudeModel

        return ClaudeModel(model=settings.model, effort=settings.effort, max_tokens=settings.max_tokens)
    from .scripted import ScriptedModel

    return ScriptedModel(delay=settings.scripted_delay)


__all__ = ["ChatModel", "ModelError", "ModelTurn", "ToolCall", "make_model"]
