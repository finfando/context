"""FastAPI application factory."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from . import __version__
from .api import router as api_router
from .compat import router as compat_router
from .config import Settings
from .db import Database
from .errors import HubError
from .service import HubService
from .webhooks import DeliveryWorker

log = logging.getLogger("ctxhub")


def create_app(settings: Settings | None = None, *, start_worker: bool | None = None) -> FastAPI:
    settings = settings or Settings()
    db = Database(settings.database_url, min_size=settings.pool_min_size, max_size=settings.pool_max_size)
    run_worker = settings.webhook_worker if start_worker is None else start_worker

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        db.open()
        applied = db.migrate()
        if applied:
            log.info("applied migrations: %s", ", ".join(applied))
        worker = None
        if run_worker:
            worker = DeliveryWorker(db, poll_interval=settings.webhook_poll_interval, timeout=settings.webhook_timeout)
            worker.start()
        try:
            yield
        finally:
            if worker:
                worker.stop()
                worker.join(timeout=5)
            db.close()

    app = FastAPI(
        title="ctxhub",
        version=__version__,
        description="Open, self-hostable Context Hub: versioned instructions, skills and memory for AI agents.",
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.db = db
    app.state.hub = HubService(settings)

    origins = [o.strip() for o in settings.cors_origins.split(",") if o.strip()]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["*"],
    )

    @app.exception_handler(HubError)
    async def _hub_error(_: Request, exc: HubError) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.message, **exc.to_dict()})

    @app.get("/healthz", tags=["meta"])
    def healthz() -> dict[str, str]:
        with db.transaction() as conn:
            conn.execute("SELECT 1")
        return {"status": "ok"}

    app.include_router(api_router)
    app.include_router(compat_router)
    return app
