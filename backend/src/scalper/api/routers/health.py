"""Liveness, readiness and Prometheus metrics endpoints."""

from __future__ import annotations

import asyncio
import hmac
from collections.abc import Awaitable, Callable
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response, status
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel
from sqlalchemy import text

from scalper.core.config import Settings, get_settings
from scalper.core.db import get_engine

router = APIRouter(tags=["health"])

Check = Callable[[], Awaitable[None]]
CHECK_TIMEOUT_S = 2.0


async def check_database() -> None:
    async with get_engine().connect() as conn:
        await conn.execute(text("SELECT 1"))


async def check_redis() -> None:
    from redis.asyncio import Redis

    client = Redis.from_url(get_settings().redis_url)
    try:
        await client.ping()
    finally:
        await client.aclose()


def get_readiness_checks() -> dict[str, Check]:
    return {"database": check_database, "redis": check_redis}


class LiveResponse(BaseModel):
    status: str
    env: str
    live_trading_enabled: bool


class ReadyResponse(BaseModel):
    status: str
    checks: dict[str, str]


@router.get("/health/live", response_model=LiveResponse)
async def live(settings: Annotated[Settings, Depends(get_settings)]) -> LiveResponse:
    return LiveResponse(
        status="ok",
        env=settings.app_env.value,
        live_trading_enabled=settings.live_trading_enabled,
    )


@router.get("/health/ready", response_model=ReadyResponse)
async def ready(
    response: Response,
    checks: Annotated[dict[str, Check], Depends(get_readiness_checks)],
) -> ReadyResponse:
    async def run(fn: Check) -> str:
        try:
            await asyncio.wait_for(fn(), timeout=CHECK_TIMEOUT_S)
        except Exception as exc:  # report, never leak details like DSNs
            return f"error:{type(exc).__name__}"
        return "ok"

    names = list(checks)
    results = await asyncio.gather(*(run(checks[n]) for n in names))
    outcome = dict(zip(names, results, strict=True))
    healthy = all(v == "ok" for v in outcome.values())
    if not healthy:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return ReadyResponse(status="ok" if healthy else "degraded", checks=outcome)


@router.get("/metrics", include_in_schema=False)
async def metrics(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
) -> Response:
    if settings.metrics_bearer_token is not None:
        expected = f"Bearer {settings.metrics_bearer_token.get_secret_value()}"
        provided = request.headers.get("authorization", "")
        if not hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8")):
            return Response(status_code=status.HTTP_401_UNAUTHORIZED)
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)
