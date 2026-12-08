"""Admin operations endpoints: ``/api/admin/overview`` and ``/api/admin/audit-logs``."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Query
from pydantic import BaseModel
from sqlalchemy import func, select

from scalper.api.deps import AdminUser, DbSession, RedisDep, SettingsDep
from scalper.db.models import AuditLog, BackgroundJob, Bot, KillSwitch, ModelVersion, User
from scalper.domain.enums import KillSwitchScope, ModelStatus
from scalper.engine.lease import lease_key
from scalper.engine.runtime import ENGINE_HEARTBEAT_KEY
from scalper.worker.runtime import WORKER_HEARTBEAT_KEY

router = APIRouter(prefix="/api/admin", tags=["admin"])


class AdminOverviewOut(BaseModel):
    checked_at: datetime
    app_env: str
    live_trading_enabled: bool
    engine_alive: bool
    engine_heartbeat_at: str | None
    worker_alive: bool
    worker_heartbeat_at: str | None
    engine_leases: dict[str, str | None]
    global_kill_switch_active: bool
    global_kill_switch_reason: str | None
    users_total: int
    users_verified: int
    users_mfa_enabled: int
    bots_total: int
    bots_by_status: dict[str, int]
    bots_by_mode: dict[str, int]
    jobs_by_status: dict[str, int]
    active_model_version: str | None


class AdminAuditLogOut(BaseModel):
    id: uuid.UUID
    user_id: uuid.UUID | None
    action: str
    entity_type: str | None
    entity_id: str | None
    ip_address: str | None
    request_id: str | None
    details: dict[str, Any]
    created_at: datetime


def _decode_opt(val: Any) -> str | None:
    if val is None:
        return None
    return val.decode() if isinstance(val, bytes) else str(val)


@router.get("/overview", response_model=AdminOverviewOut)
async def admin_overview(
    _admin: AdminUser,
    db: DbSession,
    redis: RedisDep,
    settings: SettingsDep,
) -> AdminOverviewOut:
    now = datetime.now(UTC)
    engine_hb: str | None = None
    worker_hb: str | None = None
    leases: dict[str, str | None] = {}
    try:
        engine_hb = _decode_opt(await redis.get(ENGINE_HEARTBEAT_KEY))
        worker_hb = _decode_opt(await redis.get(WORKER_HEARTBEAT_KEY))
        for sym in settings.md_symbols:
            leases[sym] = _decode_opt(await redis.get(lease_key(settings.md_exchange, sym)))
    except Exception:
        for sym in settings.md_symbols:
            leases.setdefault(sym, None)

    users_total = int((await db.execute(select(func.count()).select_from(User))).scalar_one())
    users_verified = int(
        (
            await db.execute(
                select(func.count()).select_from(User).where(User.email_verified_at.is_not(None))
            )
        ).scalar_one()
    )
    users_mfa = int(
        (
            await db.execute(
                select(func.count()).select_from(User).where(User.mfa_enabled.is_(True))
            )
        ).scalar_one()
    )

    status_rows = (await db.execute(select(Bot.status, func.count()).group_by(Bot.status))).all()
    bots_by_status = {
        (st.value if hasattr(st, "value") else str(st)): int(cnt) for st, cnt in status_rows
    }
    bots_total = sum(bots_by_status.values())

    mode_rows = (await db.execute(select(Bot.mode, func.count()).group_by(Bot.mode))).all()
    bots_by_mode = {
        (md.value if hasattr(md, "value") else str(md)): int(cnt) for md, cnt in mode_rows
    }

    job_rows = (
        await db.execute(select(BackgroundJob.status, func.count()).group_by(BackgroundJob.status))
    ).all()
    jobs_by_status = {
        (st.value if hasattr(st, "value") else str(st)): int(cnt) for st, cnt in job_rows
    }

    global_ks = (
        await db.execute(
            select(KillSwitch)
            .where(KillSwitch.scope == KillSwitchScope.GLOBAL, KillSwitch.cleared_at.is_(None))
            .limit(1)
        )
    ).scalar_one_or_none()

    active_mv = (
        await db.execute(
            select(ModelVersion)
            .where(
                ModelVersion.name == settings.ml_default_model_name,
                ModelVersion.status == ModelStatus.ACTIVE,
            )
            .limit(1)
        )
    ).scalar_one_or_none()

    return AdminOverviewOut(
        checked_at=now,
        app_env=settings.app_env.value,
        live_trading_enabled=settings.live_trading_enabled,
        engine_alive=engine_hb is not None,
        engine_heartbeat_at=engine_hb,
        worker_alive=worker_hb is not None,
        worker_heartbeat_at=worker_hb,
        engine_leases=leases,
        global_kill_switch_active=global_ks is not None,
        global_kill_switch_reason=global_ks.reason if global_ks is not None else None,
        users_total=users_total,
        users_verified=users_verified,
        users_mfa_enabled=users_mfa,
        bots_total=bots_total,
        bots_by_status=bots_by_status,
        bots_by_mode=bots_by_mode,
        jobs_by_status=jobs_by_status,
        active_model_version=(
            f"{active_mv.name}:v{active_mv.version} ({active_mv.algorithm})"
            if active_mv is not None
            else None
        ),
    )


@router.get("/audit-logs", response_model=list[AdminAuditLogOut])
async def admin_audit_logs(
    _admin: AdminUser,
    db: DbSession,
    action: str | None = None,
    user_id: uuid.UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[AdminAuditLogOut]:
    stmt = select(AuditLog).order_by(AuditLog.created_at.desc()).limit(limit).offset(offset)
    if action:
        stmt = stmt.where(AuditLog.action == action)
    if user_id is not None:
        stmt = stmt.where(AuditLog.user_id == user_id)
    rows = list((await db.execute(stmt)).scalars())
    return [
        AdminAuditLogOut(
            id=r.id,
            user_id=r.user_id,
            action=r.action,
            entity_type=r.entity_type,
            entity_id=r.entity_id,
            ip_address=r.ip_address,
            request_id=r.request_id,
            details=r.details or {},
            created_at=r.created_at,
        )
        for r in rows
    ]
