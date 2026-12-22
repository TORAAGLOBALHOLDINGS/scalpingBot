"""FastAPI application factory."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from scalper.agents.scheduler import run_scheduler_loop
from scalper.api.csrf import CsrfMiddleware
from scalper.api.errors import install_error_handlers
from scalper.api.middleware import RequestContextMiddleware
from scalper.api.routers import (
    admin,
    ai,
    ai_agents,
    ai_providers,
    auth,
    backtests,
    bots,
    exchanges,
    health,
    instruments,
    market,
    risk,
    stream,
    studio,
    trading,
    users,
)
from scalper.core.config import Settings, get_settings
from scalper.core.db import dispose_engine, get_sessionmaker
from scalper.core.logging import configure_logging, get_logger
from scalper.core.redis import close_redis
from scalper.options.api.router import router as options_router
from scalper.security.crypto import KeyRing


def create_app(settings: Settings | None = None) -> FastAPI:
    s = settings or get_settings()
    configure_logging(s.log_level, s.log_json)
    log = get_logger("api")

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        log.info(
            "api_starting",
            env=s.app_env.value,
            live_trading_enabled=s.live_trading_enabled,
            ai_agent_scheduler_enabled=s.ai_agent_scheduler_enabled,
        )
        sched_stop = asyncio.Event()
        sched_task: asyncio.Task[None] | None = None
        if s.ai_agent_scheduler_enabled:
            sched_task = asyncio.create_task(
                run_scheduler_loop(
                    s,
                    get_sessionmaker(),
                    KeyRing.from_settings(s),
                    sched_stop,
                ),
                name="ai-agent-scheduler",
            )
        try:
            yield
        finally:
            if sched_task is not None:
                sched_stop.set()
                await asyncio.gather(sched_task, return_exceptions=True)
            await dispose_engine()
            await close_redis()
            log.info("api_stopped")

    app = FastAPI(
        title="Scalper API",
        version="0.5.0",
        lifespan=lifespan,
        # Interactive docs only outside production.
        docs_url=None if s.is_production else "/api/docs",
        redoc_url=None,
        openapi_url=None if s.is_production else "/api/openapi.json",
    )
    # Order matters: the last added middleware runs first.
    app.add_middleware(CsrfMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=s.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["Content-Type", "X-CSRF-Token", "X-Request-ID"],
    )
    app.add_middleware(RequestContextMiddleware)
    install_error_handlers(app)
    app.include_router(health.router)
    app.include_router(auth.router)
    app.include_router(users.router)
    app.include_router(admin.router)
    app.include_router(exchanges.router)
    app.include_router(instruments.router)
    app.include_router(market.router)
    app.include_router(risk.router)
    app.include_router(bots.router)
    app.include_router(trading.router)
    app.include_router(backtests.router)
    app.include_router(ai.router)
    app.include_router(ai_providers.router)
    app.include_router(ai_agents.router)
    app.include_router(studio.router)
    app.include_router(stream.router)
    # Options Trading domain (strictly separated; additive router only).
    app.include_router(options_router)
    return app


app = create_app()
