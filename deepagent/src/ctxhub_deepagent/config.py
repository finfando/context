"""Deep agent settings (env prefix ``DEEPAGENT_``; hub and database URLs shared with the playground)."""

from __future__ import annotations

from typing import Literal

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="DEEPAGENT_", env_file=".env", extra="ignore")

    hub_url: str = Field(
        default="http://localhost:8000", validation_alias=AliasChoices("DEEPAGENT_HUB_URL", "CTXHUB_API_URL")
    )
    hub_api_key: str | None = Field(
        default=None, validation_alias=AliasChoices("DEEPAGENT_HUB_API_KEY", "CTXHUB_API_KEY")
    )
    #: Threads (``deepagent.threads``) and LangGraph checkpoints live in the ``deepagent`` schema.
    database_url: str = Field(
        default="postgresql://ctxhub:ctxhub@localhost:5432/ctxhub",
        validation_alias=AliasChoices("DEEPAGENT_DATABASE_URL", "DATABASE_URL"),
    )
    #: ``auto`` uses Claude when Anthropic credentials are configured, else the offline scripted model.
    llm: Literal["auto", "claude", "scripted"] = "auto"
    model: str = "claude-opus-5-5"
    effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"
    #: Client-side fallback (LangChain ``ModelFallbackMiddleware``) when the main model refuses or errors.
    #: Empty disables it.
    fallback_model: str = "claude-opus-4-8"
    max_tokens: int = 64000
    #: LangGraph super-step limit for one turn (model calls + tool rounds, subagents included).
    recursion_limit: int = 150
    #: Simulated streaming delay per word for the scripted model (seconds).
    scripted_delay: float = 0.015
    default_agent: str = "default/assistant"
    seed: bool = True
    #: URL where the hub can reach this service; enables webhook self-registration.
    public_url: str | None = None
    register_webhook: bool = True
    #: Memory files are loaded into the prompt up to this many bytes; the rest stay readable with read_file.
    memory_inline_bytes: int = 24_000
    cors_origins: str = "*"
