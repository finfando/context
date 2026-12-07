"""Runtime configuration, read from environment variables (prefix ``CTXHUB_``)."""

from __future__ import annotations

from functools import cached_property

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CTXHUB_", env_file=".env", extra="ignore")

    database_url: str = Field(
        default="postgresql://ctxhub:ctxhub@localhost:5432/ctxhub",
        validation_alias=AliasChoices("CTXHUB_DATABASE_URL", "DATABASE_URL"),
    )
    #: Namespace used when an identifier has no owner (``name``) or uses ``-``.
    default_owner: str = "default"
    #: Comma-separated environment tags with promotion semantics.
    environments: str = "staging,production"
    #: Comma-separated ``name:key`` pairs. Empty = open dev mode (no auth).
    api_keys: str = ""
    #: Public base URL of the web UI, used for deep links in API and webhook payloads.
    public_url: str = "http://localhost:5173"
    #: Run the webhook delivery worker inside the API process.
    webhook_worker: bool = True
    webhook_poll_interval: float = 0.5
    webhook_timeout: float = 20.0
    cors_origins: str = "*"
    max_file_bytes: int = 1_048_576
    max_tree_entries: int = 2000
    max_link_depth: int = 5
    pool_min_size: int = 1
    pool_max_size: int = 10

    @cached_property
    def environment_list(self) -> list[str]:
        return [e.strip() for e in self.environments.split(",") if e.strip()]

    @cached_property
    def api_key_map(self) -> dict[str, str]:
        """Map of API key -> key name."""
        result: dict[str, str] = {}
        for pair in self.api_keys.split(","):
            pair = pair.strip()
            if not pair:
                continue
            name, _, key = pair.partition(":")
            if not key:
                name, key = "default", name
            result[key.strip()] = name.strip()
        return result

    @property
    def auth_enabled(self) -> bool:
        return bool(self.api_key_map)
