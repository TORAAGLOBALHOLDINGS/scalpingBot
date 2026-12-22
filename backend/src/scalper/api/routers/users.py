"""User profile, account-wide risk profile, GDPR export/delete, sessions, admin users."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select, update

from scalper.api.cookies import clear_auth_cookies
from scalper.api.deps import (
    AdminUser,
    Auth,
    CurrentUser,
    DbSession,
    Limiter,
    ReqCtx,
    SettingsDep,
    VerifiedUser,
    enforce_limit,
)
from scalper.api.errors import ApiError
from scalper.api.routers.auth import Service
from scalper.api.schemas.auth import (
    ChangePasswordRequest,
    LoginPassword,
    MessageResponse,
    MfaOrRecoveryCode,
    SessionInfo,
    StrictModel,
    UpdateProfileRequest,
    UserOut,
)
from scalper.api.schemas.common import DecimalStr
from scalper.auth.service import utcnow
from scalper.core import ratelimit as rl
from scalper.core.audit import record_audit
from scalper.core.money import plain, quantize_db
from scalper.db.models import (
    AIProviderCredential,
    ApiCredential,
    AuditLog,
    BacktestRun,
    Bot,
    ExchangeAccount,
    Order,
    Position,
    StrategySignal,
    StudioDeployment,
    StudioExperiment,
    Trade,
    User,
    UserSession,
)
from scalper.domain.enums import BotStatus, PositionStatus, TradingMode
from scalper.execution.state_machine import OPEN_STATES
from scalper.security import passwords

router = APIRouter(tags=["users"])


class RiskProfileRequest(StrictModel):
    max_daily_loss_quote: Decimal | None = Field(default=None, gt=0, le=Decimal("10000000"))
    max_total_exposure_quote: Decimal | None = Field(default=None, gt=0, le=Decimal("10000000"))


class RiskProfileOut(BaseModel):
    max_daily_loss_quote: DecimalStr | None
    max_total_exposure_quote: DecimalStr | None
    current_exposure_quote: DecimalStr
    realized_pnl_today_quote: DecimalStr


class DeleteAccountRequest(StrictModel):
    password: LoginPassword
    mfa_code: MfaOrRecoveryCode | None = None
    confirm_phrase: Literal["DELETE MY ACCOUNT"]


def _parse_opt_decimal(val: Any) -> Decimal | None:
    if val is None or val == "":
        return None
    try:
        dec = Decimal(str(val))
        return dec if dec > 0 else None
    except (InvalidOperation, ValueError):
        return None


async def _build_risk_profile_out(
    db: DbSession, user: User, *, mode: TradingMode | None = None
) -> RiskProfileOut:
    prefs = user.preferences or {}
    rp_candidate = prefs.get("risk_profile")
    raw_rp: dict[str, Any] = rp_candidate if isinstance(rp_candidate, dict) else {}
    max_daily_loss = _parse_opt_decimal(raw_rp.get("max_daily_loss_quote"))
    max_exposure = _parse_opt_decimal(raw_rp.get("max_total_exposure_quote"))

    pos_stmt = (
        select(func.coalesce(func.sum(Position.cost_basis_quote), Decimal(0)))
        .join(Bot, Bot.id == Position.bot_id)
        .where(Bot.user_id == user.id, Position.status != PositionStatus.CLOSED)
    )
    if mode is not None:
        pos_stmt = pos_stmt.where(Position.mode == mode)
    open_exp = quantize_db((await db.execute(pos_stmt)).scalar_one())

    day_start = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    pnl_stmt = (
        select(func.coalesce(func.sum(Trade.net_pnl), Decimal(0)))
        .join(Bot, Bot.id == Trade.bot_id)
        .where(Bot.user_id == user.id, Trade.exit_time >= day_start)
    )
    if mode is not None:
        pnl_stmt = pnl_stmt.where(Trade.mode == mode)
    pnl_today = quantize_db((await db.execute(pnl_stmt)).scalar_one())

    return RiskProfileOut(
        max_daily_loss_quote=max_daily_loss,
        max_total_exposure_quote=max_exposure,
        current_exposure_quote=open_exp,
        realized_pnl_today_quote=pnl_today,
    )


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


@router.get("/api/users/me/risk-profile", response_model=RiskProfileOut)
async def get_risk_profile(
    user: CurrentUser, db: DbSession, mode: TradingMode | None = None
) -> RiskProfileOut:
    return await _build_risk_profile_out(db, user, mode=mode)


@router.put("/api/users/me/risk-profile", response_model=RiskProfileOut)
async def put_risk_profile(
    body: RiskProfileRequest, user: VerifiedUser, db: DbSession, ctx: ReqCtx
) -> RiskProfileOut:
    rp_json = {
        "max_daily_loss_quote": (
            plain(body.max_daily_loss_quote) if body.max_daily_loss_quote is not None else None
        ),
        "max_total_exposure_quote": (
            plain(body.max_total_exposure_quote)
            if body.max_total_exposure_quote is not None
            else None
        ),
    }
    user.preferences = {**(user.preferences or {}), "risk_profile": rp_json}
    record_audit(
        db,
        action="risk_profile_updated",
        user_id=user.id,
        entity_type="user",
        entity_id=user.id,
        ip_address=ctx.ip,
        request_id=ctx.request_id,
        details=rp_json,
    )
    await db.commit()
    await db.refresh(user)
    return await _build_risk_profile_out(db, user)


@router.get("/api/users/me/export")
async def export_my_data(user: CurrentUser, db: DbSession, ctx: ReqCtx) -> dict[str, Any]:
    accounts = list(
        (
            await db.execute(
                select(ExchangeAccount)
                .where(ExchangeAccount.user_id == user.id)
                .order_by(ExchangeAccount.created_at.asc())
            )
        ).scalars()
    )
    bots = list(
        (
            await db.execute(
                select(Bot).where(Bot.user_id == user.id).order_by(Bot.created_at.asc())
            )
        ).scalars()
    )
    orders = list(
        (
            await db.execute(
                select(Order)
                .join(Bot, Bot.id == Order.bot_id)
                .where(Bot.user_id == user.id)
                .order_by(Order.created_at.desc())
                .limit(5000)
            )
        ).scalars()
    )
    trades = list(
        (
            await db.execute(
                select(Trade)
                .join(Bot, Bot.id == Trade.bot_id)
                .where(Bot.user_id == user.id)
                .order_by(Trade.exit_time.desc())
                .limit(5000)
            )
        ).scalars()
    )
    backtests = list(
        (
            await db.execute(
                select(BacktestRun)
                .where(BacktestRun.user_id == user.id)
                .order_by(BacktestRun.created_at.desc())
                .limit(1000)
            )
        ).scalars()
    )
    audits = list(
        (
            await db.execute(
                select(AuditLog)
                .where(AuditLog.user_id == user.id)
                .order_by(AuditLog.created_at.desc())
                .limit(1000)
            )
        ).scalars()
    )
    rp = await _build_risk_profile_out(db, user)
    record_audit(
        db,
        action="user_data_exported",
        user_id=user.id,
        entity_type="user",
        entity_id=user.id,
        ip_address=ctx.ip,
        request_id=ctx.request_id,
    )
    await db.commit()
    return {
        "exported_at": utcnow().isoformat(),
        "user": UserOut.from_user(user).model_dump(mode="json"),
        "risk_profile": rp.model_dump(mode="json"),
        "exchange_accounts": [
            {
                "id": str(a.id),
                "exchange": a.exchange,
                "environment": a.environment.value,
                "label": a.label,
                "status": a.status.value,
                "permissions": a.permissions,
                "transfer_enabled": a.transfer_enabled,
                "portfolio_id": a.portfolio_id,
                "fee_tier": a.fee_tier,
                "created_at": a.created_at.isoformat(),
            }
            for a in accounts
        ],
        "bots": [
            {
                "id": str(b.id),
                "name": b.name,
                "exchange": b.exchange,
                "symbol": b.symbol,
                "mode": b.mode.value,
                "status": b.status.value,
                "created_at": b.created_at.isoformat(),
            }
            for b in bots
        ],
        "orders": [
            {
                "id": str(o.id),
                "bot_id": str(o.bot_id),
                "client_order_id": o.client_order_id,
                "mode": o.mode.value,
                "symbol": o.symbol,
                "side": o.side.value,
                "type": o.type.value,
                "quantity": plain(o.quantity),
                "filled_qty": plain(o.filled_qty),
                "avg_fill_price": plain(o.avg_fill_price) if o.avg_fill_price is not None else None,
                "fee_total": plain(o.fee_total),
                "state": o.state.value,
                "created_at": o.created_at.isoformat(),
            }
            for o in orders
        ],
        "trades": [
            {
                "id": str(t.id),
                "bot_id": str(t.bot_id),
                "mode": t.mode.value,
                "hypothetical": t.mode is not TradingMode.LIVE,
                "symbol": t.symbol,
                "entry_price": plain(t.entry_price),
                "exit_price": plain(t.exit_price),
                "quantity": plain(t.quantity),
                "gross_pnl": plain(t.gross_pnl),
                "fees_quote": plain(t.fees_quote),
                "net_pnl": plain(t.net_pnl),
                "outcome": t.outcome.value,
                "exit_reason": t.exit_reason.value,
                "entry_time": t.entry_time.isoformat(),
                "exit_time": t.exit_time.isoformat(),
            }
            for t in trades
        ],
        "backtest_runs": [
            {
                "id": str(r.id),
                "strategy_code": r.strategy_code,
                "symbol": r.symbol,
                "candle_interval": r.candle_interval,
                "status": r.status.value,
                "metrics": r.metrics,
                "created_at": r.created_at.isoformat(),
            }
            for r in backtests
        ],
        "audit_logs": [
            {
                "id": str(al.id),
                "action": al.action,
                "entity_type": al.entity_type,
                "created_at": al.created_at.isoformat(),
            }
            for al in audits
        ],
    }


@router.delete("/api/users/me", response_model=MessageResponse)
async def delete_my_account(
    body: DeleteAccountRequest,
    auth: Auth,
    db: DbSession,
    svc: Service,
    limiter: Limiter,
    settings: SettingsDep,
    ctx: ReqCtx,
    response: Response,
) -> MessageResponse:
    await enforce_limit(limiter, rl.PASSWORD_CHANGE_USER, str(auth.user.id))
    locked_user = (
        await db.execute(select(User).where(User.id == auth.user.id).with_for_update())
    ).scalar_one_or_none()
    if locked_user is None or not locked_user.is_active:
        raise ApiError(401, "session_invalid", "Session expired. Please sign in again.")

    if not passwords.verify_password(locked_user.password_hash, body.password):
        raise ApiError(400, "invalid_password", "Current password is incorrect")

    if locked_user.mfa_enabled:
        if not body.mfa_code:
            raise ApiError(
                401,
                "mfa_required",
                "Enter your 6-digit authenticator code or recovery code to delete your account",
            )
        if not svc.verify_mfa_challenge(locked_user, body.mfa_code):
            raise ApiError(400, "invalid_mfa_code", "Invalid authentication code")

    active_live_bot = (
        await db.execute(
            select(Bot.id)
            .where(
                Bot.user_id == locked_user.id,
                Bot.mode == TradingMode.LIVE,
                Bot.status.in_([BotStatus.RUNNING, BotStatus.STARTING]),
            )
            .limit(1)
        )
    ).first()
    open_live_pos = (
        await db.execute(
            select(Position.id)
            .join(Bot, Bot.id == Position.bot_id)
            .where(
                Bot.user_id == locked_user.id,
                Position.mode == TradingMode.LIVE,
                Position.status != PositionStatus.CLOSED,
            )
            .limit(1)
        )
    ).first()
    open_live_order = (
        await db.execute(
            select(Order.id)
            .join(Bot, Bot.id == Order.bot_id)
            .where(
                Bot.user_id == locked_user.id,
                Order.mode == TradingMode.LIVE,
                Order.state.in_(list(OPEN_STATES)),
            )
            .limit(1)
        )
    ).first()
    if active_live_bot is not None or open_live_pos is not None or open_live_order is not None:
        raise ApiError(
            409,
            "active_live_exposure",
            "Stop all live bots, cancel open live orders, and flatten live positions "
            "before deleting your account.",
        )

    now = utcnow()
    # Explicitly crypto-shred all stored API credentials before cascade deletion.
    acct_ids = list(
        (
            await db.execute(
                select(ExchangeAccount.id).where(ExchangeAccount.user_id == locked_user.id)
            )
        ).scalars()
    )
    shredded_count = 0
    if acct_ids:
        creds = list(
            (
                await db.execute(
                    select(ApiCredential).where(ApiCredential.exchange_account_id.in_(acct_ids))
                )
            ).scalars()
        )
        for cred in creds:
            cred.key_ciphertext = b""
            cred.secret_ciphertext = b""
            cred.data_key_wrapped = b""
            cred.key_hint = "0000"
            cred.revoked_at = now
            shredded_count += 1
        await db.flush()

    ai_creds = list(
        (
            await db.execute(
                select(AIProviderCredential).where(AIProviderCredential.user_id == locked_user.id)
            )
        ).scalars()
    )
    if ai_creds:
        for ai_cred in ai_creds:
            ai_cred.api_key_ciphertext = b""
            ai_cred.data_key_wrapped = b""
            ai_cred.key_hint = "0000"
            ai_cred.revoked_at = now
            shredded_count += 1
        await db.flush()

    await db.execute(
        update(UserSession)
        .where(UserSession.user_id == locked_user.id, UserSession.revoked_at.is_(None))
        .values(revoked_at=now, revoked_reason="account_deleted")
    )

    # Delete owned trading entities in topological order to honor ON DELETE RESTRICT guards.
    user_bot_ids = list(
        (await db.execute(select(Bot.id).where(Bot.user_id == locked_user.id))).scalars()
    )
    if user_bot_ids:
        await db.execute(delete(Trade).where(Trade.bot_id.in_(user_bot_ids)))
        await db.execute(delete(Order).where(Order.bot_id.in_(user_bot_ids)))
        await db.execute(delete(Position).where(Position.bot_id.in_(user_bot_ids)))
        await db.execute(delete(StrategySignal).where(StrategySignal.bot_id.in_(user_bot_ids)))
        await db.execute(update(Bot).where(Bot.id.in_(user_bot_ids)).values(active_config_id=None))
        await db.execute(delete(Bot).where(Bot.id.in_(user_bot_ids)))
    if acct_ids:
        await db.execute(delete(ExchangeAccount).where(ExchangeAccount.id.in_(acct_ids)))
    await db.execute(delete(StudioDeployment).where(StudioDeployment.user_id == locked_user.id))
    await db.execute(delete(StudioExperiment).where(StudioExperiment.user_id == locked_user.id))
    await db.flush()

    deleted_user_id = locked_user.id
    await db.delete(locked_user)
    await db.flush()

    record_audit(
        db,
        action="account_deleted",
        user_id=None,
        entity_type="user",
        entity_id=deleted_user_id,
        ip_address=ctx.ip,
        request_id=ctx.request_id,
        details={"crypto_shredded_credentials": shredded_count},
    )
    await db.commit()
    clear_auth_cookies(response, settings)
    return MessageResponse(message="Account deleted and credentials crypto-shredded.")


@router.post("/api/users/me/password", response_model=MessageResponse)
async def change_password(
    body: ChangePasswordRequest, auth: Auth, svc: Service, limiter: Limiter
) -> MessageResponse:
    await enforce_limit(limiter, rl.PASSWORD_CHANGE_USER, str(auth.user.id))
    await svc.change_password(
        auth.user,
        auth.session,
        body.current_password,
        body.new_password,
        totp_code=body.totp_code,
    )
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
async def revoke_session(
    session_id: uuid.UUID, auth: Auth, db: DbSession, ctx: ReqCtx
) -> MessageResponse:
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
    record_audit(
        db,
        action="session_revoked",
        user_id=auth.user.id,
        entity_type="user_session",
        entity_id=session_id,
        ip_address=ctx.ip,
        request_id=ctx.request_id,
    )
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
