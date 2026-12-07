"""User profile, password change, session management, admin listing (RBAC)."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Query
from sqlalchemy import func, select, update

from scalper.api.deps import AdminUser, Auth, CurrentUser, DbSession, ReqCtx
from scalper.api.errors import ApiError
from scalper.api.routers.auth import Service
from scalper.api.schemas.auth import (
    ChangePasswordRequest,
    MessageResponse,
    SessionInfo,
    UpdateProfileRequest,
    UserOut,
)
from scalper.auth.service import utcnow
from scalper.core.audit import record_audit
from scalper.db.models import User, UserSession

router = APIRouter(tags=["users"])


@router.get("/api/users/me", response_model=UserOut)
async def me(user: CurrentUser) -> UserOut:
    return UserOut.from_user(user)


@router.patch("/api/users/me", response_model=UserOut)
async def update_me(
    body: UpdateProfileRequest, user: CurrentUser, db: DbSession, ctx: ReqCtx
) -> UserOut:
    changed = body.model_dump(exclude_unset=True)
    if "display_name" in changed:
        user.display_name = body.display_name
    if body.preferences is not None:
        user.preferences = {**(user.preferences or {}), **body.preferences}
    record_audit(
        db, action="profile_updated", user_id=user.id, entity_type="user", entity_id=user.id,
        ip_address=ctx.ip, request_id=ctx.request_id, details={"fields": sorted(changed)},
    )  # fmt: skip
    await db.commit()
    await db.refresh(user)
    return UserOut.from_user(user)


@router.post("/api/users/me/password", response_model=MessageResponse)
async def change_password(body: ChangePasswordRequest, auth: Auth, svc: Service) -> MessageResponse:
    await svc.change_password(auth.user, auth.session, body.current_password, body.new_password)
    return MessageResponse(message="Password changed. Other sessions were signed out.")


@router.get("/api/users/me/sessions", response_model=list[SessionInfo])
async def list_sessions(auth: Auth, db: DbSession) -> list[SessionInfo]:
    rows = (
        await db.execute(
            select(UserSession)
            .where(
                UserSession.user_id == auth.user.id,
                UserSession.revoked_at.is_(None),
                UserSession.expires_at > utcnow(),
            )
            .order_by(UserSession.created_at.desc())
        )
    ).scalars()
    return [
        SessionInfo(
            id=s.id,
            created_at=s.created_at,
            last_used_at=s.last_used_at,
            ip_address=s.ip_address,
            user_agent=s.user_agent,
            current=s.id == auth.session.id,
        )
        for s in rows
    ]


@router.delete("/api/users/me/sessions/{session_id}", response_model=MessageResponse)
async def revoke_session(session_id: uuid.UUID, auth: Auth, db: DbSession) -> MessageResponse:
    result = await db.execute(
        update(UserSession)
        .where(
            UserSession.id == session_id,
            UserSession.user_id == auth.user.id,  # ownership check
            UserSession.revoked_at.is_(None),
        )
        .values(revoked_at=utcnow(), revoked_reason="user_revoked")
    )
    if result.rowcount == 0:  # type: ignore[attr-defined]
        raise ApiError(404, "not_found", "Session not found")
    await db.commit()
    return MessageResponse(message="Session revoked")


@router.get("/api/admin/users", response_model=list[UserOut])
async def admin_list_users(
    _admin: AdminUser,
    db: DbSession,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[UserOut]:
    rows = (
        await db.execute(select(User).order_by(User.created_at).limit(limit).offset(offset))
    ).scalars()
    return [UserOut.from_user(u) for u in rows]


@router.get("/api/admin/stats")
async def admin_stats(_admin: AdminUser, db: DbSession) -> dict[str, int]:
    total = (await db.execute(select(func.count()).select_from(User))).scalar_one()
    return {"users": int(total)}
