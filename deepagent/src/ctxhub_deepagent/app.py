"""Deep agent HTTP API: the same contract as the classic playground, on its own port (8002).

Threads, SSE turns, the context preview and the hub webhook feed come from the
playground's :func:`~ctxhub_playground.app.build_app`; only the runtime differs.
"""

from __future__ import annotations

import deepagents
from ctxhub import Client
from ctxhub_playground.app import build_app
from ctxhub_playground.store import ThreadStore
from fastapi import FastAPI

from . import __version__
from .checkpoints import Checkpoints
from .config import Settings
from .models import ModelProvider, make_provider
from .runtime import DeepAgentRunner


def create_app(settings: Settings | None = None, *, hub: Client | None = None, provider: ModelProvider | None = None) -> FastAPI:
    settings = settings or Settings()
    hub = hub or Client(settings.hub_url, settings.hub_api_key, actor="deepagent")
    provider = provider or make_provider(settings)
    store = ThreadStore(settings.database_url, schema="deepagent")
    checkpoints = Checkpoints(settings.database_url, schema="deepagent")
    runner = DeepAgentRunner(hub, store, checkpoints, provider, settings)
    app = build_app(
        settings,
        hub=hub,
        runner=runner,
        store=store,
        info={
            "runtime": "deepagent",
            "llm": provider.name,
            "model": provider.model_id,
            "framework": f"deepagents {deepagents.__version__}",
            "version": __version__,
        },
        title="ctxhub deep agent",
        on_startup=checkpoints.open,
        on_shutdown=checkpoints.close,
        on_delete_thread=runner.delete_thread,
    )
    app.state.checkpoints = checkpoints
    return app
