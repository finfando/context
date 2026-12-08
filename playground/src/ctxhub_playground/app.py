"""Playground HTTP API: threads, streaming chat (SSE), context preview, hub webhooks."""

from __future__ import annotations

import json
import logging
import threading
import uuid
from collections.abc import Callable, Iterator
from contextlib import asynccontextmanager
from typing import Any, Protocol

from ctxhub import Client, CtxhubError
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from . import __version__
from .agent import Agent
from .config import Settings
from .events import HubEvents
from .llm import ChatModel, make_model
from .seed import seed
from .store import ThreadStore

log = logging.getLogger("ctxhub.playground")


class ThreadIn(BaseModel):
    agent: str | None = None
    version: str = "latest"


class ThreadPatch(BaseModel):
    title: str | None = None
    version: str | None = None


class MessageIn(BaseModel):
    content: str = Field(min_length=1, max_length=20_000)
    version: str | None = None


def _sse(events: Iterator[dict[str, Any]]) -> Iterator[bytes]:
    try:
        for event in events:
            yield f"data: {json.dumps(event, default=str)}\n\n".encode()
    except Exception as exc:  # never break the stream without telling the client
        log.exception("stream failed")
        yield f"data: {json.dumps({'type': 'error', 'message': str(exc)})}\n\n".encode()
        yield b'data: {"type": "done"}\n\n'


class TurnRunner(Protocol):
    """What :func:`build_app` needs from an agent runtime (classic loop or Deep Agents)."""

    def preview_context(self, agent: str, version: str | None) -> dict[str, Any]: ...

    def run_turn(self, thread_id: uuid.UUID, user_text: str, version: str | None = None) -> Iterator[dict[str, Any]]: ...


class ServiceSettings(Protocol):
    hub_url: str
    default_agent: str
    seed: bool
    public_url: str | None
    register_webhook: bool
    cors_origins: str


def create_app(
    settings: Settings | None = None,
    *,
    hub: Client | None = None,
    model: ChatModel | None = None,
) -> FastAPI:
    settings = settings or Settings()
    hub = hub or Client(settings.hub_url, settings.hub_api_key, actor="playground")
    model = model or make_model(settings)
    store = ThreadStore(settings.database_url)
    agent = Agent(hub, store, model, max_tool_rounds=settings.max_tool_rounds,
                  memory_inline_bytes=settings.memory_inline_bytes)
    app = build_app(
        settings,
        hub=hub,
        runner=agent,
        store=store,
        info={"runtime": "classic", "llm": model.name, "model": model.model_id},
        title="ctxhub playground",
    )
    app.state.agent = agent
    return app


def build_app(
    settings: ServiceSettings,
    *,
    hub: Client,
    runner: TurnRunner,
    store: ThreadStore,
    info: dict[str, Any],
    title: str,
    on_startup: Callable[[], None] | None = None,
    on_shutdown: Callable[[], None] | None = None,
    on_delete_thread: Callable[[uuid.UUID], None] | None = None,
) -> FastAPI:
    """The playground HTTP API around any :class:`TurnRunner`.

    Both runtimes serve the same contract (threads, SSE turns, context preview,
    webhook feed), so the web UI drives either one by switching its base URL.
    """
    events = HubEvents()

    def seed_in_background() -> None:
        for _ in range(30):
            try:
                seed(hub, settings.default_agent)
                return
            except CtxhubError as exc:
                log.warning("seeding failed (%s); retrying", exc)
                threading.Event().wait(2)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        store.open()
        if on_startup:
            on_startup()
        if settings.seed:
            threading.Thread(target=seed_in_background, name="seed", daemon=True).start()
        if settings.public_url and settings.register_webhook:
            events.register_in_background(hub, settings.public_url.rstrip("/") + "/webhooks/ctxhub")
        log.info("%s ready: runtime=%s model=%s (%s), hub=%s", title, info.get("runtime"), info.get("llm"),
                 info.get("model"), settings.hub_url)
        try:
            yield
        finally:
            if on_shutdown:
                on_shutdown()
            store.close()

    app = FastAPI(title=title, version=__version__, lifespan=lifespan)
    app.state.settings, app.state.runner, app.state.store, app.state.events = settings, runner, store, events
    origins = [o.strip() for o in settings.cors_origins.split(",") if o.strip()]
    app.add_middleware(CORSMiddleware, allow_origins=origins, allow_methods=["*"], allow_headers=["*"])

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/config")
    def config() -> dict[str, Any]:
        return {
            **info,
            "hub_url": settings.hub_url,
            "default_agent": settings.default_agent,
            "webhook": events.status(),
        }

    @app.post("/api/seed")
    def run_seed() -> dict[str, Any]:
        return {"created": seed(hub, settings.default_agent)}

    @app.get("/api/context")
    def context(agent_id: str | None = None, version: str = "latest") -> dict[str, Any]:
        try:
            return runner.preview_context(agent_id or settings.default_agent, version)
        except CtxhubError as exc:
            raise HTTPException(status_code=getattr(exc, "status_code", None) or 502, detail=str(exc)) from exc

    # ------------------------------------------------------------------ threads
    def _thread(thread_id: uuid.UUID) -> dict[str, Any]:
        thread = store.get(thread_id)
        if thread is None:
            raise HTTPException(status_code=404, detail="Thread not found.")
        return thread

    def _thread_out(t: dict[str, Any], full: bool = False) -> dict[str, Any]:
        out = {k: t[k] for k in ("id", "agent", "version", "title", "created_at", "updated_at") if k in t}
        if full:
            out["transcript"] = t["transcript"]
            out["n_api_messages"] = len(t["api_messages"])
        return out

    @app.get("/api/threads")
    def list_threads(agent_id: str | None = None) -> dict[str, Any]:
        return {"threads": [_thread_out(t) for t in store.list(agent_id)]}

    @app.post("/api/threads", status_code=201)
    def create_thread(body: ThreadIn) -> dict[str, Any]:
        return {"thread": _thread_out(store.create(body.agent or settings.default_agent, body.version), full=True)}

    @app.get("/api/threads/{thread_id}")
    def get_thread(thread_id: uuid.UUID) -> dict[str, Any]:
        return {"thread": _thread_out(_thread(thread_id), full=True)}

    @app.patch("/api/threads/{thread_id}")
    def patch_thread(thread_id: uuid.UUID, body: ThreadPatch) -> dict[str, Any]:
        _thread(thread_id)
        return {"thread": _thread_out(store.update(thread_id, title=body.title, version=body.version), full=True)}

    @app.delete("/api/threads/{thread_id}", status_code=204)
    def delete_thread(thread_id: uuid.UUID) -> None:
        if on_delete_thread:
            on_delete_thread(thread_id)
        store.delete(thread_id)

    @app.post("/api/threads/{thread_id}/messages")
    def send_message(thread_id: uuid.UUID, body: MessageIn) -> StreamingResponse:
        _thread(thread_id)
        return StreamingResponse(
            _sse(runner.run_turn(thread_id, body.content, body.version)),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    # ------------------------------------------------------------------ hub webhooks
    @app.post("/webhooks/ctxhub")
    async def receive_webhook(request: Request) -> dict[str, Any]:
        body = await request.body()  # verify the raw bytes before parsing
        if not events.verify(body, request.headers.get("x-ctxhub-signature")):
            raise HTTPException(status_code=401, detail="Invalid or missing signature.")
        payload = json.loads(body)
        return {"ok": True, "new": events.add(payload)}

    @app.get("/api/hub-events")
    def hub_events(after: int = 0) -> dict[str, Any]:
        return {"events": events.list(after), "webhook": events.status()}

    return app
