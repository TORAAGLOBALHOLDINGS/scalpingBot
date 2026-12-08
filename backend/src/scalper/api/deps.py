"""FastAPI dependencies: settings, DB session, auth context, RBAC, rate limiting."""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import lru_cache
from typing import Annotated, Any

from fastapi import Depends, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from scalper.api.cookies import ACCESS_COOKIE
from scalper.api.errors import ApiError
from scalper.core.config import Settings, get_settings
from scalper.core.db import session_scope
from scalper.core.email import EmailSender, build_email_sender
from scalper.core.ratelimit import Limit, RateLimiter, RedisRateLimiter
from scalper.core.redis import get_redis
from scalper.db.models import User, UserSession
from scalper.domain.enums import UserRole
from scalper.security.crypto import KeyRing
from scalper.security.tokens import InvalidToken, decode_access_token

SettingsDep = Annotated[Settings, Depends(get_settings)]
DbSession = Annotated[AsyncSession, Depends(session_scope)]


def get_redis_dep() -> Any:
    return get_redis()


RedisDep = Annotated[Any, Depends(get_redis_dep)]


@dataclass(frozen=True, slots=True)
class RequestContext:
    ip: str | None
    user_agent: str | None
    request_id: str | None


def sanitize_client_ip(raw: str | None) -> str | None:
    if not raw:
        return None
    candidate = raw.strip()
    if not candidate:
        return None
    if candidate == "testclient":
        return "127.0.0.1"
    # Strip optional IPv6 zone index (%eth0) before parsing.
    if "%" in candidate:
        candidate = candidate.split("%", 1)[0]
    try:
        normalized = ipaddress.ip_address(candidate).compressed
    except ValueError:
        return None
    return normalized if len(normalized) <= 45 else None


def get_request_context(request: Request) -> RequestContext:
    return RequestContext(
        ip=sanitize_client_ip(request.client.host if request.client else None),
        user_agent=(request.headers.get("user-agent") or "")[:512] or None,
        request_id=getattr(request.state, "request_id", None),
    )


ReqCtx = Annotated[RequestContext, Depends(get_request_context)]


class _NoopLimiter:
    async def hit(self, limit: Limit, key: str):  # type: ignore[no-untyped-def]
        from scalper.core.ratelimit import Decision

        return Decision(True, limit.max_requests, 0)


def get_rate_limiter() -> RateLimiter:
    if not get_settings().rate_limit_enabled:
        return _NoopLimiter()
    return RedisRateLimiter(get_redis())


Limiter = Annotated[RateLimiter, Depends(get_rate_limiter)]


async def enforce_limit(limiter: RateLimiter, limit: Limit, key: str | None) -> None:
    decision = await limiter.hit(limit, key or "unknown")
    if not decision.allowed:
        raise ApiError(
            429,
            "rate_limited",
            "Too many requests. Please try again later.",
            headers={"Retry-After": str(decision.retry_after)},
        )


@lru_cache(maxsize=1)
def _email_sender() -> EmailSender:
    return build_email_sender(get_settings())


def get_email_sender() -> EmailSender:
    return _email_sender()


Mailer = Annotated[EmailSender, Depends(get_email_sender)]


@lru_cache(maxsize=1)
def _keyring() -> KeyRing:
    return KeyRing.from_settings(get_settings())


def get_keyring() -> KeyRing:
    return _keyring()


Keys = Annotated[KeyRing, Depends(get_keyring)]


@dataclass(slots=True)
class AuthContext:
    user: User
    session: UserSession


_UNAUTHENTICATED = ApiError(401, "unauthenticated", "Authentication required")


async def get_auth_context(request: Request, db: DbSession, settings: SettingsDep) -> AuthContext:
    token = request.cookies.get(ACCESS_COOKIE)
    if not token:
        raise _UNAUTHENTICATED
    try:
        claims = decode_access_token(token, secret=settings.jwt_secret.get_secret_value())
    except InvalidToken:
        raise _UNAUTHENTICATED from None
    # Check the session server-side on every request so logout/revocation is immediate.
    row = (
        await db.execute(
            select(UserSession, User)
            .join(User, User.id == UserSession.user_id)
            .where(UserSession.id == claims.session_id, User.id == claims.user_id)
        )
    ).one_or_none()
    if row is None:
        raise _UNAUTHENTICATED
    sess, user = row
    if sess.revoked_at is not None or sess.expires_at <= datetime.now(UTC) or not user.is_active:
        raise _UNAUTHENTICATED
    return AuthContext(user=user, session=sess)


Auth = Annotated[AuthContext, Depends(get_auth_context)]


async def get_current_user(ctx: Auth) -> User:
    return ctx.user


CurrentUser = Annotated[User, Depends(get_current_user)]


async def require_verified_user(user: CurrentUser) -> User:
    if user.email_verified_at is None:
        raise ApiError(403, "email_not_verified", "Verify your email address first")
    return user


VerifiedUser = Annotated[User, Depends(require_verified_user)]


def require_role(*roles: UserRole):  # type: ignore[no-untyped-def]
    async def _check(user: VerifiedUser) -> User:
        if user.role not in roles:
            raise ApiError(403, "forbidden", "Insufficient permissions")
        return user

    return _check


AdminUser = Annotated[User, Depends(require_role(UserRole.ADMIN))]
