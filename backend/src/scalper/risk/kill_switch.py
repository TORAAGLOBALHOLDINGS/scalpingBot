"""Kill switch (global / user / bot) — persisted in PostgreSQL, checked before every order.

Activation also flips affected running bots to HALTED so they stop placing entries
immediately; clearing a switch does NOT restart bots (a human must restart them).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import and_, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from scalper.core.audit import record_audit
from scalper.core.errors import AppError
from scalper.core.metrics import KILL_SWITCH_EVENTS
from scalper.db.models import Bot, KillSwitch
from scalper.domain.enums import BotStatus, KillSwitchScope
from scalper.risk.engine import KillSwitchState


def _now() -> datetime:
    return datetime.now(UTC)


async def active_switches(
    db: AsyncSession, *, user_id: uuid.UUID | None = None, bot_id: uuid.UUID | None = None
) -> list[KillSwitch]:
    conds = [KillSwitch.scope == KillSwitchScope.GLOBAL]
    if user_id is not None:
        conds.append(and_(KillSwitch.scope == KillSwitchScope.USER, KillSwitch.scope_id == user_id))
    if bot_id is not None:
        conds.append(and_(KillSwitch.scope == KillSwitchScope.BOT, KillSwitch.scope_id == bot_id))
    rows = await db.execute(
        select(KillSwitch)
        .where(KillSwitch.cleared_at.is_(None), or_(*conds))
        .order_by(KillSwitch.activated_at)
    )
    return list(rows.scalars())


async def kill_switch_state(
    db: AsyncSession, user_id: uuid.UUID, bot_id: uuid.UUID
) -> KillSwitchState:
    switches = await active_switches(db, user_id=user_id, bot_id=bot_id)
    if not switches:
        return KillSwitchState(False)
    return KillSwitchState(True, tuple(s.scope.value for s in switches), switches[0].reason)


async def activate(
    db: AsyncSession,
    *,
    scope: KillSwitchScope,
    scope_id: uuid.UUID | None,
    reason: str,
    actor_id: uuid.UUID | None,
    ip: str | None = None,
) -> KillSwitch:
    existing = await db.execute(
        select(KillSwitch).where(
            KillSwitch.scope == scope,
            KillSwitch.scope_id.is_(None) if scope_id is None else KillSwitch.scope_id == scope_id,
            KillSwitch.cleared_at.is_(None),
        )
    )
    ks = existing.scalar_one_or_none()
    if ks is None:
        ks = KillSwitch(
            scope=scope,
            scope_id=scope_id,
            reason=reason[:255],
            activated_by=actor_id,
            activated_at=_now(),
        )
        db.add(ks)
        await db.flush()
    # Halt affected running bots right away.
    stmt = update(Bot).where(Bot.status.in_([BotStatus.RUNNING, BotStatus.STARTING]))
    if scope is KillSwitchScope.USER:
        stmt = stmt.where(Bot.user_id == scope_id)
    elif scope is KillSwitchScope.BOT:
        stmt = stmt.where(Bot.id == scope_id)
    await db.execute(
        stmt.values(status=BotStatus.HALTED, status_reason=f"kill switch: {reason}"[:255])
    )
    record_audit(
        db,
        action="kill_switch_activated",
        user_id=actor_id,
        entity_type="kill_switch",
        entity_id=ks.id,
        ip_address=ip,
        details={
            "scope": scope.value,
            "scope_id": str(scope_id) if scope_id else None,
            "reason": reason[:255],
        },
    )
    await db.commit()
    KILL_SWITCH_EVENTS.labels("activate", scope.value).inc()
    return ks


async def clear(
    db: AsyncSession,
    *,
    scope: KillSwitchScope,
    scope_id: uuid.UUID | None,
    actor_id: uuid.UUID | None,
    ip: str | None = None,
) -> bool:
    result = await db.execute(
        update(KillSwitch)
        .where(
            KillSwitch.scope == scope,
            KillSwitch.scope_id.is_(None) if scope_id is None else KillSwitch.scope_id == scope_id,
            KillSwitch.cleared_at.is_(None),
        )
        .values(cleared_at=_now(), cleared_by=actor_id)
    )
    if not result.rowcount:  # type: ignore[attr-defined]
        raise AppError(404, "not_active", "No active kill switch for this scope")
    record_audit(
        db,
        action="kill_switch_cleared",
        user_id=actor_id,
        entity_type="kill_switch",
        ip_address=ip,
        details={"scope": scope.value, "scope_id": str(scope_id) if scope_id else None},
    )
    await db.commit()
    KILL_SWITCH_EVENTS.labels("clear", scope.value).inc()
    return True
