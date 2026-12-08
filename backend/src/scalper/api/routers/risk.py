"""Risk endpoints: status, versioned risk configuration, and emergency kill switch."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import func, select

from scalper.api.deps import CurrentUser, DbSession, Keys, Mailer, ReqCtx, SettingsDep
from scalper.api.errors import ApiError
from scalper.api.routers.bots import LiveExecFactoryDep, cancel_bot_open_orders
from scalper.api.schemas.common import DecimalStr
from scalper.core.audit import record_audit
from scalper.core.money import plain
from scalper.core.notifications import NotificationDispatcher, NotificationEvent
from scalper.db.models import Bot, BotConfig, RiskEvent
from scalper.domain.enums import KillSwitchScope, UserRole
from scalper.risk import kill_switch as ks

router = APIRouter(prefix="/api/risk", tags=["risk"])

_DEFAULT_RISK: dict[str, Any] = {
    "candle_interval": "1m",
    "strategy_params": {},
    "capital_per_trade_pct": Decimal("5"),
    "max_position_quote": Decimal("1000"),
    "max_open_positions": 1,
    "take_profit_pct": Decimal("0.6"),
    "stop_loss_pct": Decimal("0.35"),
    "max_daily_loss_quote": Decimal("100"),
    "max_drawdown_pct": Decimal("5"),
    "max_spread_bps": Decimal("10"),
    "max_slippage_bps": Decimal("10"),
    "min_ai_confidence": Decimal("0.60"),
    "use_ai_filter": True,
    "max_trades_per_day": 20,
    "loss_streak_cooldown_n": 3,
    "cooldown_minutes": 30,
    "max_hold_minutes": 45,
}

_RISK_FIELDS = (
    "capital_per_trade_pct",
    "max_position_quote",
    "max_open_positions",
    "take_profit_pct",
    "stop_loss_pct",
    "max_daily_loss_quote",
    "max_drawdown_pct",
    "max_spread_bps",
    "max_slippage_bps",
    "min_ai_confidence",
    "use_ai_filter",
    "max_trades_per_day",
    "loss_streak_cooldown_n",
    "cooldown_minutes",
    "max_hold_minutes",
)


class KillSwitchOut(BaseModel):
    id: uuid.UUID
    scope: KillSwitchScope
    scope_id: uuid.UUID | None
    reason: str
    activated_at: datetime


class RiskEventOut(BaseModel):
    id: uuid.UUID
    bot_id: uuid.UUID | None
    check_name: str
    result: str
    message: str | None
    created_at: datetime


class BotRiskOut(BaseModel):
    id: uuid.UUID
    name: str
    mode: str
    status: str
    status_reason: str | None


class RiskStatus(BaseModel):
    trading_blocked: bool
    kill_switches: list[KillSwitchOut]
    bots: list[BotRiskOut]
    recent_events: list[RiskEventOut]


class KillSwitchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["activate", "clear"]
    scope: Literal["user", "bot", "global"] = "user"
    bot_id: uuid.UUID | None = None
    reason: Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)] = Field(
        default="manual emergency stop"
    )


class RiskConfigPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    bot_id: uuid.UUID
    capital_per_trade_pct: Decimal | None = Field(default=None, gt=0, le=100)
    max_position_quote: Decimal | None = Field(default=None, gt=0)
    max_open_positions: int | None = Field(default=None, ge=1, le=20)
    take_profit_pct: Decimal | None = Field(default=None, gt=0, lt=100)
    stop_loss_pct: Decimal | None = Field(default=None, gt=0, lt=100)
    max_daily_loss_quote: Decimal | None = Field(default=None, gt=0)
    max_drawdown_pct: Decimal | None = Field(default=None, gt=0, le=100)
    max_spread_bps: Decimal | None = Field(default=None, ge=0, le=1000)
    max_slippage_bps: Decimal | None = Field(default=None, ge=0, le=1000)
    min_ai_confidence: Decimal | None = Field(default=None, ge=0, le=1)
    use_ai_filter: bool | None = None
    max_trades_per_day: int | None = Field(default=None, ge=1, le=1000)
    loss_streak_cooldown_n: int | None = Field(default=None, ge=1, le=50)
    cooldown_minutes: int | None = Field(default=None, ge=0, le=10080)
    max_hold_minutes: int | None = Field(default=None, ge=1, le=10080)


class RiskConfigOut(BaseModel):
    id: uuid.UUID
    bot_id: uuid.UUID
    version: int
    capital_per_trade_pct: DecimalStr
    max_position_quote: DecimalStr
    max_open_positions: int
    take_profit_pct: DecimalStr
    stop_loss_pct: DecimalStr
    max_daily_loss_quote: DecimalStr
    max_drawdown_pct: DecimalStr
    max_spread_bps: DecimalStr
    max_slippage_bps: DecimalStr
    min_ai_confidence: DecimalStr
    use_ai_filter: bool
    max_trades_per_day: int
    loss_streak_cooldown_n: int
    cooldown_minutes: int
    max_hold_minutes: int | None
    created_at: datetime


@router.get("/status", response_model=RiskStatus)
async def status(
    user: CurrentUser, db: DbSession, limit: Annotated[int, Query(ge=1, le=200)] = 50
) -> RiskStatus:
    bots = list((await db.execute(select(Bot).where(Bot.user_id == user.id))).scalars())
    switches = await ks.active_switches(db, user_id=user.id)
    for b in bots:
        switches += [
            s for s in await ks.active_switches(db, bot_id=b.id) if s.scope is KillSwitchScope.BOT
        ]
    unique = {s.id: s for s in switches}.values()
    events = (
        await db.execute(
            select(RiskEvent)
            .where(RiskEvent.user_id == user.id)
            .order_by(RiskEvent.created_at.desc())
            .limit(limit)
        )
    ).scalars()
    return RiskStatus(
        trading_blocked=any(
            s.scope in (KillSwitchScope.GLOBAL, KillSwitchScope.USER) for s in unique
        ),
        kill_switches=[
            KillSwitchOut(
                id=s.id,
                scope=s.scope,
                scope_id=s.scope_id,
                reason=s.reason,
                activated_at=s.activated_at,
            )
            for s in unique
        ],
        bots=[
            BotRiskOut(
                id=b.id,
                name=b.name,
                mode=b.mode.value,
                status=b.status.value,
                status_reason=b.status_reason,
            )
            for b in bots
        ],
        recent_events=[
            RiskEventOut(
                id=e.id,
                bot_id=e.bot_id,
                check_name=e.check_name,
                result=e.result.value,
                message=e.message,
                created_at=e.created_at,
            )
            for e in events
        ],
    )


@router.post("/kill-switch", response_model=RiskStatus)
async def kill_switch(
    body: KillSwitchRequest,
    user: CurrentUser,
    db: DbSession,
    keys: Keys,
    mailer: Mailer,
    settings: SettingsDep,
    ctx: ReqCtx,
    live_exec_factory: LiveExecFactoryDep,
) -> RiskStatus:
    scope = KillSwitchScope(body.scope)
    scope_id: uuid.UUID | None
    if scope is KillSwitchScope.GLOBAL:
        if user.role is not UserRole.ADMIN:
            raise ApiError(403, "forbidden", "Only administrators can use the global kill switch")
        scope_id = None
    elif scope is KillSwitchScope.USER:
        scope_id = user.id
    else:
        if body.bot_id is None:
            raise ApiError(422, "bot_id_required", "bot_id is required for bot scope")
        owned = await db.execute(
            select(Bot.id).where(Bot.id == body.bot_id, Bot.user_id == user.id)
        )
        if owned.first() is None:
            raise ApiError(404, "not_found", "Bot not found")
        scope_id = body.bot_id
    if body.action == "activate":
        await ks.activate(
            db, scope=scope, scope_id=scope_id, reason=body.reason, actor_id=user.id, ip=ctx.ip
        )
        affected_stmt = select(Bot)
        if scope is KillSwitchScope.USER:
            affected_stmt = affected_stmt.where(Bot.user_id == scope_id)
        elif scope is KillSwitchScope.BOT:
            affected_stmt = affected_stmt.where(Bot.id == scope_id)
        affected_bots = list((await db.execute(affected_stmt)).scalars())
        for b in affected_bots:
            await cancel_bot_open_orders(
                db,
                bot=b,
                keyring=keys,
                live_exec_factory=live_exec_factory,
                live_trading_enabled=settings.live_trading_enabled,
                reason=f"kill switch: {body.reason}",
            )
        await db.commit()

        dispatcher = NotificationDispatcher(email_sender=mailer)
        recipient_ids = {b.user_id for b in affected_bots} | {user.id}
        for uid in recipient_ids:
            await dispatcher.notify_user(
                db,
                user_id=uid,
                event=NotificationEvent(
                    event_type="kill_switch_activated",
                    title=f"Emergency Kill Switch Activated ({scope.value})",
                    message=(
                        f"Emergency kill switch ({scope.value}) was activated: {body.reason}. "
                        "Affected bots have been transitioned to HALTED and open exchange orders "
                        "were requested to cancel."
                    ),
                    bot_id=scope_id if scope is KillSwitchScope.BOT else None,
                    details={"scope": scope.value, "reason": body.reason},
                ),
            )
    else:
        await ks.clear(db, scope=scope, scope_id=scope_id, actor_id=user.id, ip=ctx.ip)
    return await status(user, db)


@router.patch("/config", response_model=RiskConfigOut)
async def update_risk_config(
    body: RiskConfigPatch, user: CurrentUser, db: DbSession, ctx: ReqCtx
) -> RiskConfigOut:
    updated_fields = body.model_fields_set - {"bot_id"}
    if not updated_fields:
        raise ApiError(422, "empty_update", "Provide at least one risk setting to update")

    for field_name in updated_fields:
        if field_name != "max_hold_minutes" and getattr(body, field_name) is None:
            raise ApiError(422, "invalid_null", f"{field_name} cannot be null")

    bot = (
        await db.execute(select(Bot).where(Bot.id == body.bot_id, Bot.user_id == user.id))
    ).scalar_one_or_none()
    if bot is None:
        raise ApiError(404, "not_found", "Bot not found")

    prev: BotConfig | None = None
    if bot.active_config_id is not None:
        prev = await db.get(BotConfig, bot.active_config_id)

    max_ver = (
        await db.execute(select(func.max(BotConfig.version)).where(BotConfig.bot_id == bot.id))
    ).scalar_one()
    next_version = (max_ver or 0) + 1

    values: dict[str, Any] = {
        "candle_interval": prev.candle_interval if prev else _DEFAULT_RISK["candle_interval"],
        "strategy_params": (
            dict(prev.strategy_params) if prev else dict(_DEFAULT_RISK["strategy_params"])
        ),
    }
    for name in _RISK_FIELDS:
        if name in updated_fields:
            values[name] = getattr(body, name)
        elif prev is not None:
            values[name] = getattr(prev, name)
        else:
            values[name] = _DEFAULT_RISK[name]

    cfg = BotConfig(
        bot_id=bot.id,
        version=next_version,
        created_by=user.id,
        **values,
    )
    db.add(cfg)
    await db.flush()
    bot.active_config_id = cfg.id

    audit_changes = {
        k: plain(v) if isinstance(v, Decimal) else v
        for k, v in ((name, values[name]) for name in sorted(updated_fields))
    }
    record_audit(
        db,
        action="risk_config_updated",
        user_id=user.id,
        entity_type="bot_config",
        entity_id=cfg.id,
        ip_address=ctx.ip,
        details={"bot_id": str(bot.id), "version": next_version, "changes": audit_changes},
    )
    await db.commit()
    await db.refresh(cfg)
    return RiskConfigOut(
        id=cfg.id,
        bot_id=cfg.bot_id,
        version=cfg.version,
        capital_per_trade_pct=cfg.capital_per_trade_pct,
        max_position_quote=cfg.max_position_quote,
        max_open_positions=cfg.max_open_positions,
        take_profit_pct=cfg.take_profit_pct,
        stop_loss_pct=cfg.stop_loss_pct,
        max_daily_loss_quote=cfg.max_daily_loss_quote,
        max_drawdown_pct=cfg.max_drawdown_pct,
        max_spread_bps=cfg.max_spread_bps,
        max_slippage_bps=cfg.max_slippage_bps,
        min_ai_confidence=cfg.min_ai_confidence,
        use_ai_filter=cfg.use_ai_filter,
        max_trades_per_day=cfg.max_trades_per_day,
        loss_streak_cooldown_n=cfg.loss_streak_cooldown_n,
        cooldown_minutes=cfg.cooldown_minutes,
        max_hold_minutes=cfg.max_hold_minutes,
        created_at=cfg.created_at,
    )
