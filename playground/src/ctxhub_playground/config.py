"""Playground settings (env prefix ``PLAYGROUND_``)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PLAYGROUND_", env_file=".env", extra="ignore")

    hub_url: str = Field(
        default="http://localhost:8000", validation_alias=AliasChoices("PLAYGROUND_HUB_URL", "CTXHUB_API_URL")
    )
    hub_api_key: str | None = Field(
        default=None, validation_alias=AliasChoices("PLAYGROUND_HUB_API_KEY", "CTXHUB_API_KEY")
    )
    #: Store backend for conversation threads (runtime state, not hub context).
    database_url: str = Field(
        default="postgresql://ctxhub:ctxhub@localhost:5432/ctxhub",
        validation_alias=AliasChoices("PLAYGROUND_DATABASE_URL", "DATABASE_URL"),
    )
    #: ``auto`` uses Claude when Anthropic credentials are configured, else the scripted model.
    llm: Literal["auto", "claude", "scripted"] = "auto"
    model: str = "claude-opus-5-5"
    effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"
    max_tokens: int = 64000
    max_tool_rounds: int = 8
    #: Simulated streaming delay per word for the scripted model (seconds).
    scripted_delay: float = 0.015
    default_agent: str = "default/assistant"
    #: Seed the demo agent + skills into the hub on startup (idempotent).
    seed: bool = True
    #: URL where the hub can reach this service; enables webhook self-registration.
    public_url: str | None = None
    register_webhook: bool = True
    #: Memory files larger than this (total bytes) are listed but not inlined into the prompt.
    memory_inline_bytes: int = 24_000
    cors_origins: str = "*"


def anthropic_credentials_available() -> bool:
    """Best-effort check for credentials the Anthropic SDK can use without arguments."""
    if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        return True
    if os.environ.get("ANTHROPIC_FEDERATION_RULE_ID") and os.environ.get("ANTHROPIC_ORGANIZATION_ID"):
        return True
    profile_dir = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "anthropic"
    return profile_dir.is_dir() and any(profile_dir.iterdir())
