"""Bot lifecycle, preflight, live-confirmation, and configuration endpoints: ``/api/bots``."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import exists, func, or_, select

from scalper.accounting.fees import DEFAULT_MAKER_RATE, DEFAULT_TAKER_RATE, FeeModel
from scalper.api.deps import CurrentUser, DbSession, Keys, ReqCtx, SettingsDep, VerifiedUser
from scalper.api.errors import ApiError
from scalper.api.routers.exchanges import get_account_adapter_factory
from scalper.api.schemas.common import DecimalStr
from scalper.core.audit import record_audit
from scalper.core.errors import AppError
from scalper.core.logging import get_logger
from scalper.core.money import plain
from scalper.db.models import (
    Bot,
    BotConfig,
    ExchangeAccount,
    Order,
    OrderEvent,
    Position,
    Strategy,
)
from scalper.domain.enums import (
    BotStatus,
    ExchangeAccountStatus,
    ExchangeEnvironment,
    ExitReason,
    OrderEventSource,
    OrderState,
    OrderType,
    PositionStatus,
    RunStatus,
    Side,
    TimeInForce,
    TradingMode,
)
from scalper.exchanges.alpaca.client import load_alpaca_credentials
from scalper.exchanges.alpaca.execution import AlpacaExecutionAdapter
from scalper.exchanges.base import (
    AccountAdapterFactory,
    ExchangeError,
    ExecutionAdapter,
    ProductCatalog,
    ProductRules,
)
from scalper.exchanges.coinbase.auth import load_signer
from scalper.exchanges.coinbase.execution import CoinbaseExecutionAdapter
from scalper.exchanges.mt5.client import load_mt5_credentials
from scalper.exchanges.mt5.execution import Mt5ExecutionAdapter
from scalper.exchanges.registry import UnsupportedExchange, get_spec
from scalper.exchanges.rules import default_product_rules
from scalper.execution.ledger import get_active_position, reconcile_position_on_order_close
from scalper.execution.order_manager import OrderManager, OrderSubmission
from scalper.execution.preflight import (
    LIVE_CONFIRMATION_PHRASE,
    CatalogFactory,
    decrypt_account_credentials,
    run_preflight,
)
from scalper.execution.state_machine import OPEN_STATES
from scalper.instruments.registry import get_instrument_registry
from scalper.paper.session import (
    DEFAULT_PAPER_QUOTE_BALANCE,
    PaperWallet,
    ensure_paper_session,
    get_running_paper_session,
    persist_wallet,
)
from scalper.risk import kill_switch as ks
from scalper.risk.models import IntentPurpose
from scalper.security.crypto import KeyRing
from scalper.strategies.registry import get_strategy

log = get_logger("api.bots")

router = APIRouter(prefix="/api/bots", tags=["bots"])

PAPER_DISCLAIMER = (
    "HYPOTHETICAL SIMULATION: Orders and fills in paper/sandbox mode are simulated against "
    "live market data and do not represent real exchange execution or guaranteed profits."
)


def _default_catalog_factory(exchange: str, env: ExchangeEnvironment) -> ProductCatalog:
    return get_spec(exchange).product_catalog(env)


def get_product_catalog_factory() -> CatalogFactory:
    return _default_catalog_factory


LiveExecutionFactory = Callable[
    [ExchangeEnvironment, str, str, ProductRules, bool], ExecutionAdapter
]


def _default_live_execution_factory(
    env: ExchangeEnvironment,
    api_key: str,
    api_secret: str,
    rules: ProductRules,
    live_trading_enabled: bool,
) -> ExecutionAdapter:
    return CoinbaseExecutionAdapter(
        env,
        load_signer(api_key, api_secret),
        rules,
        live_trading_enabled=live_trading_enabled,
    )


def _build_exchange_live_adapter(
    exchange: str,
    env: ExchangeEnvironment,
    api_key: str,
    api_secret: str,
    rules: ProductRules,
    live_trading_enabled: bool,
    live_exec_factory: LiveExecutionFactory,
) -> ExecutionAdapter:
    if live_exec_factory is _default_live_execution_factory and exchange == "alpaca":
        return AlpacaExecutionAdapter(
            env,
            load_alpaca_credentials(api_key, api_secret),
            rules,
            live_trading_enabled=live_trading_enabled,
        )
    if live_exec_factory is _default_live_execution_factory and exchange == "mt5":
        return Mt5ExecutionAdapter(
            env,
            load_mt5_credentials(api_key, api_secret),
            rules,
            live_trading_enabled=live_trading_enabled,
        )
    return live_exec_factory(env, api_key, api_secret, rules, live_trading_enabled)


AccountFactoryDep = Annotated[AccountAdapterFactory, Depends(get_account_adapter_factory)]
CatalogFactoryDep = Annotated[CatalogFactory, Depends(get_product_catalog_factory)]


def get_live_execution_adapter_factory() -> LiveExecutionFactory:
    return _default_live_execution_factory


LiveExecFactoryDep = Annotated[LiveExecutionFactory, Depends(get_live_execution_adapter_factory)]


class BotConfigOut(BaseModel):
    id: uuid.UUID
    version: int
    candle_interval: str
    strategy_params: dict[str, Any]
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


class PaperSessionOut(BaseModel):
    id: uuid.UUID
    status: RunStatus
    started_at: datetime
    ended_at: datetime | None
    starting_balances: dict[str, Any]
    balances: dict[str, Any]
    fee_model: dict[str, Any]
    slippage_model: dict[str, Any]
    hypothetical: bool


class ActivePositionSummary(BaseModel):
    id: uuid.UUID
    symbol: str
    status: PositionStatus
    quantity: DecimalStr
    avg_entry_price: DecimalStr | None
    stop_price: DecimalStr | None
    take_profit_price: DecimalStr | None
    opened_at: datetime


class BotSummaryOut(BaseModel):
    id: uuid.UUID
    name: str
    exchange: str
    symbol: str
    asset_class: str = "crypto"
    instrument_type: str = "crypto_spot"
    live_trading_approved: bool = False
    exchange_account_id: uuid.UUID | None = None
    exchange_account_label: str | None = None
    strategy_code: str
    mode: TradingMode
    status: BotStatus
    status_reason: str | None
    hypothetical: bool
    active_config_version: int | None
    live_confirmed_at: datetime | None
    started_at: datetime | None
    stopped_at: datetime | None
    created_at: datetime


class BotDetailOut(BotSummaryOut):
    disclaimer: str | None
    active_config: BotConfigOut | None
    paper_session: PaperSessionOut | None
    open_position: ActivePositionSummary | None


class PreflightCheckOut(BaseModel):
    name: str
    passed: bool
    message: str


class PreflightReportOut(BaseModel):
    target_mode: TradingMode
    ready: bool
    checks: list[PreflightCheckOut]
    fee_tier: dict[str, str | None] | None
    available_quote: str | None
    available_base: str | None
    checked_at: datetime


class PreflightRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_mode: TradingMode | None = None


class LiveConfirmRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confirmation_phrase: str = Field(min_length=1, max_length=120)
    acknowledge_loss_risk: bool
    promote_to_live: bool = True


class BotCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    exchange: Annotated[
        str, StringConstraints(strip_whitespace=True, to_lower=True, min_length=2, max_length=32)
    ] = "coinbase"
    symbol: Annotated[
        str, StringConstraints(strip_whitespace=True, to_upper=True, min_length=3, max_length=32)
    ] = "BTC/USD"
    strategy_code: str = Field(default="ema_scalper", min_length=1, max_length=64)
    mode: TradingMode = TradingMode.PAPER
    exchange_account_id: uuid.UUID | None = None
    candle_interval: Literal["1m", "5m"] = "1m"
    strategy_params: dict[str, Any] = Field(default_factory=dict)

    capital_per_trade_pct: Decimal = Field(default=Decimal("5"), gt=0, le=100)
    max_position_quote: Decimal = Field(default=Decimal("1000"), gt=0)
    max_open_positions: int = Field(default=1, ge=1, le=20)
    take_profit_pct: Decimal = Field(default=Decimal("0.6"), gt=0, lt=100)
    stop_loss_pct: Decimal = Field(default=Decimal("0.35"), gt=0, lt=100)
    max_daily_loss_quote: Decimal = Field(default=Decimal("100"), gt=0)
    max_drawdown_pct: Decimal = Field(default=Decimal("5"), gt=0, le=100)
    max_spread_bps: Decimal = Field(default=Decimal("10"), ge=0, le=1000)
    max_slippage_bps: Decimal = Field(default=Decimal("10"), ge=0, le=1000)
    min_ai_confidence: Decimal = Field(default=Decimal("0.60"), ge=0, le=1)
    use_ai_filter: bool = False
    max_trades_per_day: int = Field(default=20, ge=1, le=1000)
    loss_streak_cooldown_n: int = Field(default=3, ge=1, le=50)
    cooldown_minutes: int = Field(default=30, ge=0, le=10080)
    max_hold_minutes: int | None = Field(default=45, ge=1, le=10080)


class BotPatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: (
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
        | None
    ) = None
    exchange_account_id: uuid.UUID | None = None
    mode: Literal[TradingMode.PAPER, TradingMode.SANDBOX] | None = None
    candle_interval: Literal["1m", "5m"] | None = None
    strategy_params: dict[str, Any] | None = None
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


class BotStartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    initial_quote_balance: Decimal = Field(default=DEFAULT_PAPER_QUOTE_BALANCE, gt=0)
    maker_fee_rate: Decimal | None = Field(default=None, ge=0, lt=Decimal("0.1"))
    taker_fee_rate: Decimal | None = Field(default=None, ge=0, lt=Decimal("0.1"))
    extra_slippage_bps: Decimal = Field(default=Decimal("1"), ge=0, le=500)


class BotStopRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    end_paper_session: bool = False
    flatten_position: bool = False


_CONFIG_FIELDS = (
    "candle_interval",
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


@router.post("", status_code=status.HTTP_201_CREATED, response_model=BotDetailOut)
async def create_bot(
    body: BotCreateRequest,
    user: VerifiedUser,
    db: DbSession,
    settings: SettingsDep,
    ctx: ReqCtx,
) -> BotDetailOut:
    if body.mode is TradingMode.LIVE:
        if not settings.live_trading_enabled:
            raise ApiError(
                403,
                "live_trading_disabled",
                "Live trading is disabled by default (SCALPER_LIVE_TRADING_ENABLED=false).",
            )
        raise ApiError(
            409,
            "live_confirmation_required",
            "Create the bot in paper or sandbox mode first, then complete "
            "/preflight and /confirm-live.",
        )

    existing_bot_count = (
        await db.execute(select(func.count()).select_from(Bot).where(Bot.user_id == user.id))
    ).scalar_one()
    if int(existing_bot_count) >= settings.max_bots_per_user:
        raise ApiError(
            429,
            "bot_quota_exceeded",
            f"Account bot limit ({settings.max_bots_per_user}) reached. "
            "Stop and delete or reuse an existing bot.",
        )

    try:
        ex_spec = get_spec(body.exchange)
    except UnsupportedExchange as exc:
        raise ApiError(
            404, "exchange_not_found", f"Unsupported exchange '{body.exchange}'"
        ) from exc

    instrument = get_instrument_registry().get_by_symbol(body.symbol, exchange=ex_spec.id)
    if instrument is None:
        raise ApiError(
            404,
            "instrument_not_found",
            f"Instrument '{body.symbol}' is not registered on '{ex_spec.id}'.",
        )

    if body.mode is TradingMode.SANDBOX and body.exchange_account_id is None:
        raise ApiError(
            422,
            "exchange_account_required",
            "An active exchange account is required for sandbox order-preview mode.",
        )
    if body.exchange_account_id is not None:
        acct = (
            await db.execute(
                select(ExchangeAccount).where(
                    ExchangeAccount.id == body.exchange_account_id,
                    ExchangeAccount.user_id == user.id,
                    ExchangeAccount.status == ExchangeAccountStatus.ACTIVE,
                )
            )
        ).scalar_one_or_none()
        if acct is None:
            raise ApiError(404, "exchange_account_not_found", "Active exchange account not found")
        if acct.exchange != ex_spec.id:
            raise ApiError(
                422,
                "exchange_account_mismatch",
                f"Exchange account belongs to '{acct.exchange}', not '{ex_spec.id}'.",
            )

    try:
        spec = get_strategy(body.strategy_code)
    except LookupError as exc:
        raise ApiError(
            404, "strategy_not_found", f"Unknown strategy '{body.strategy_code}'"
        ) from exc

    compat, incompat_reason = spec.is_compatible(instrument)
    if not compat:
        raise ApiError(
            422,
            "strategy_instrument_incompatible",
            incompat_reason or "Strategy is incompatible with the selected instrument.",
        )

    strat = (
        await db.execute(
            select(Strategy).where(Strategy.code == spec.code, Strategy.version == spec.version)
        )
    ).scalar_one_or_none()
    if strat is None:
        strat = Strategy(
            code=spec.code,
            version=spec.version,
            name=spec.name,
            description=spec.description,
            params_schema=spec.params_schema(),
            is_enabled=True,
        )
        db.add(strat)
        await db.flush()

    try:
        validated_params = spec.validate_params(body.strategy_params, symbol=instrument.symbol)
    except Exception as exc:
        raise ApiError(422, "invalid_strategy_params", str(exc)) from exc

    bot = Bot(
        user_id=user.id,
        exchange_account_id=body.exchange_account_id,
        strategy_id=strat.id,
        name=body.name,
        exchange=body.exchange,
        symbol=body.symbol,
        mode=body.mode,
        status=BotStatus.STOPPED,
    )
    db.add(bot)
    await db.flush()

    cfg = BotConfig(
        bot_id=bot.id,
        version=1,
        created_by=user.id,
        candle_interval=body.candle_interval,
        strategy_params=validated_params,
        capital_per_trade_pct=body.capital_per_trade_pct,
        max_position_quote=body.max_position_quote,
        max_open_positions=body.max_open_positions,
        take_profit_pct=body.take_profit_pct,
        stop_loss_pct=body.stop_loss_pct,
        max_daily_loss_quote=body.max_daily_loss_quote,
        max_drawdown_pct=body.max_drawdown_pct,
        max_spread_bps=body.max_spread_bps,
        max_slippage_bps=body.max_slippage_bps,
        min_ai_confidence=body.min_ai_confidence,
        use_ai_filter=body.use_ai_filter,
        max_trades_per_day=body.max_trades_per_day,
        loss_streak_cooldown_n=body.loss_streak_cooldown_n,
        cooldown_minutes=body.cooldown_minutes,
        max_hold_minutes=body.max_hold_minutes,
    )
    db.add(cfg)
    await db.flush()
    bot.active_config_id = cfg.id

    record_audit(
        db,
        action="bot_created",
        user_id=user.id,
        entity_type="bot",
        entity_id=bot.id,
        ip_address=ctx.ip,
        details={"name": bot.name, "mode": bot.mode.value, "symbol": bot.symbol},
    )
    await db.commit()
    await db.refresh(bot)
    await db.refresh(cfg)
    return await _detail_out(db, bot, strat, cfg)


@router.get("", response_model=list[BotSummaryOut])
async def list_bots(user: CurrentUser, db: DbSession, settings: SettingsDep) -> list[BotSummaryOut]:
    rows = (
        await db.execute(
            select(Bot, Strategy, BotConfig, ExchangeAccount)
            .join(Strategy, Strategy.id == Bot.strategy_id)
            .outerjoin(BotConfig, BotConfig.id == Bot.active_config_id)
            .outerjoin(ExchangeAccount, ExchangeAccount.id == Bot.exchange_account_id)
            .where(Bot.user_id == user.id)
            .order_by(Bot.created_at.desc())
        )
    ).all()
    approved_syms = {s.upper().strip() for s in settings.live_approved_symbols}
    return [
        _summary_out(
            bot,
            strat,
            cfg.version if cfg is not None else None,
            acct.label if acct is not None else None,
            approved_syms,
        )
        for bot, strat, cfg, acct in rows
    ]


@router.get("/{bot_id}", response_model=BotDetailOut)
async def get_bot(bot_id: uuid.UUID, user: CurrentUser, db: DbSession) -> BotDetailOut:
    bot, strat, cfg = await _load_owned_bot(db, bot_id=bot_id, user_id=user.id)
    return await _detail_out(db, bot, strat, cfg)


@router.patch("/{bot_id}", response_model=BotDetailOut)
async def update_bot(
    bot_id: uuid.UUID,
    body: BotPatchRequest,
    user: CurrentUser,
    db: DbSession,
    ctx: ReqCtx,
) -> BotDetailOut:
    if not body.model_fields_set:
        raise ApiError(422, "empty_update", "Provide at least one field to update")

    for fname in body.model_fields_set:
        if (
            fname not in {"max_hold_minutes", "exchange_account_id"}
            and getattr(body, fname) is None
        ):
            raise ApiError(422, "invalid_null", f"{fname} cannot be null")

    bot, strat, prev_cfg = await _load_owned_bot(db, bot_id=bot_id, user_id=user.id)
    if bot.status in {BotStatus.RUNNING, BotStatus.STARTING} and (
        "mode" in body.model_fields_set or "exchange_account_id" in body.model_fields_set
    ):
        raise ApiError(409, "bot_running", "Stop the bot before changing mode or exchange account")

    if "name" in body.model_fields_set and body.name is not None:
        bot.name = body.name

    if "exchange_account_id" in body.model_fields_set:
        if body.exchange_account_id is not None:
            acct = (
                await db.execute(
                    select(ExchangeAccount).where(
                        ExchangeAccount.id == body.exchange_account_id,
                        ExchangeAccount.user_id == user.id,
                        ExchangeAccount.status == ExchangeAccountStatus.ACTIVE,
                    )
                )
            ).scalar_one_or_none()
            if acct is None:
                raise ApiError(
                    404, "exchange_account_not_found", "Active exchange account not found"
                )
        bot.exchange_account_id = body.exchange_account_id

    if "mode" in body.model_fields_set and body.mode is not None:
        if body.mode is TradingMode.SANDBOX and bot.exchange_account_id is None:
            raise ApiError(
                422,
                "exchange_account_required",
                "Link an active exchange account before switching to sandbox mode.",
            )
        bot.mode = body.mode

    cfg_fields_touched = body.model_fields_set - {"name", "exchange_account_id", "mode"}
    new_cfg = prev_cfg
    if cfg_fields_touched:
        if prev_cfg is None:
            raise ApiError(409, "missing_config", "Bot has no active configuration")
        raw_params = (
            body.strategy_params
            if "strategy_params" in body.model_fields_set and body.strategy_params is not None
            else dict(prev_cfg.strategy_params)
        )
        try:
            spec = get_strategy(strat.code)
            validated_params = spec.validate_params(raw_params, symbol=bot.symbol)
        except Exception as exc:
            raise ApiError(422, "invalid_strategy_params", str(exc)) from exc

        max_ver = (
            await db.execute(select(func.max(BotConfig.version)).where(BotConfig.bot_id == bot.id))
        ).scalar_one()
        next_ver = (max_ver or 0) + 1

        values: dict[str, Any] = {"strategy_params": validated_params}
        for fname in _CONFIG_FIELDS:
            if fname in body.model_fields_set:
                values[fname] = getattr(body, fname)
            else:
                values[fname] = getattr(prev_cfg, fname)

        new_cfg = BotConfig(
            bot_id=bot.id,
            version=next_ver,
            created_by=user.id,
            **values,
        )
        db.add(new_cfg)
        await db.flush()
        bot.active_config_id = new_cfg.id

    record_audit(
        db,
        action="bot_updated",
        user_id=user.id,
        entity_type="bot",
        entity_id=bot.id,
        ip_address=ctx.ip,
        details={
            "fields": sorted(body.model_fields_set),
            "config_version": new_cfg.version if new_cfg is not None else None,
        },
    )
    await db.commit()
    await db.refresh(bot)
    if new_cfg is not None:
        await db.refresh(new_cfg)
    return await _detail_out(db, bot, strat, new_cfg)


@router.post("/{bot_id}/preflight", response_model=PreflightReportOut)
async def preflight_bot(
    bot_id: uuid.UUID,
    user: VerifiedUser,
    db: DbSession,
    settings: SettingsDep,
    keys: Keys,
    account_factory: AccountFactoryDep,
    catalog_factory: CatalogFactoryDep,
    body: PreflightRequest | None = None,
) -> PreflightReportOut:
    bot, _, _ = await _load_owned_bot(db, bot_id=bot_id, user_id=user.id)
    target = body.target_mode if body and body.target_mode is not None else bot.mode
    if target is TradingMode.PAPER:
        target = TradingMode.SANDBOX
    rep = await run_preflight(
        db,
        bot=bot,
        target_mode=target,
        settings=settings,
        keyring=keys,
        account_factory=account_factory,
        catalog_factory=catalog_factory,
        require_confirmation=(target is TradingMode.LIVE),
    )
    return _preflight_out(rep)


@router.post("/{bot_id}/confirm-live", response_model=BotDetailOut)
async def confirm_live_bot(
    bot_id: uuid.UUID,
    body: LiveConfirmRequest,
    user: VerifiedUser,
    db: DbSession,
    settings: SettingsDep,
    keys: Keys,
    ctx: ReqCtx,
    account_factory: AccountFactoryDep,
    catalog_factory: CatalogFactoryDep,
) -> BotDetailOut:
    if (
        not body.acknowledge_loss_risk
        or body.confirmation_phrase.strip() != LIVE_CONFIRMATION_PHRASE
    ):
        raise ApiError(
            422,
            "invalid_live_confirmation",
            "Confirmation requires acknowledge_loss_risk=true and exact phrase "
            f"'{LIVE_CONFIRMATION_PHRASE}'.",
        )
    if not settings.live_trading_enabled:
        raise ApiError(
            403,
            "live_trading_disabled",
            "Live trading is disabled in server configuration "
            "(SCALPER_LIVE_TRADING_ENABLED=false).",
        )

    bot, strat, cfg = await _load_owned_bot(db, bot_id=bot_id, user_id=user.id)
    if bot.status in {BotStatus.RUNNING, BotStatus.STARTING}:
        raise ApiError(409, "bot_running", "Stop the bot before promoting to live mode")

    approved_syms = {s.upper().strip() for s in settings.live_approved_symbols}
    if (
        bot.symbol.upper() not in approved_syms
        and f"{bot.exchange}:{bot.symbol}".upper() not in approved_syms
    ):
        raise ApiError(
            403,
            "instrument_live_not_approved",
            f"Instrument '{bot.symbol}' has not yet been independently validated for live "
            "trading (Paper and Sandbox modes only).",
        )

    rep = await run_preflight(
        db,
        bot=bot,
        target_mode=TradingMode.LIVE,
        settings=settings,
        keyring=keys,
        account_factory=account_factory,
        catalog_factory=catalog_factory,
        require_confirmation=False,
    )
    if not rep.ready:
        raise ApiError(
            409,
            "preflight_failed",
            "; ".join(rep.failure_messages),
            extra={"preflight": rep.to_json()},
        )

    now = datetime.now(UTC)
    bot.live_confirmed_at = now
    bot.live_confirmed_ip = ctx.ip
    if body.promote_to_live:
        bot.mode = TradingMode.LIVE

    record_audit(
        db,
        action="bot_live_confirmed",
        user_id=user.id,
        entity_type="bot",
        entity_id=bot.id,
        ip_address=ctx.ip,
        details={
            "promoted_to_live": body.promote_to_live,
            "available_quote": plain(rep.available_quote) if rep.available_quote else None,
        },
    )
    await db.commit()
    await db.refresh(bot)
    return await _detail_out(db, bot, strat, cfg)


@router.post("/{bot_id}/start", response_model=BotDetailOut)
async def start_bot(
    bot_id: uuid.UUID,
    user: VerifiedUser,
    db: DbSession,
    settings: SettingsDep,
    keys: Keys,
    ctx: ReqCtx,
    account_factory: AccountFactoryDep,
    catalog_factory: CatalogFactoryDep,
    body: BotStartRequest | None = None,
) -> BotDetailOut:
    req = body or BotStartRequest()
    bot, strat, cfg = await _load_owned_bot(db, bot_id=bot_id, user_id=user.id)
    if cfg is None:
        raise ApiError(409, "missing_config", "Bot has no active configuration")
    if not strat.is_enabled:
        raise ApiError(409, "strategy_disabled", f"Strategy '{strat.code}' is disabled")

    ks_state = await ks.kill_switch_state(db, user.id, bot.id)
    if ks_state.active:
        raise ApiError(
            409,
            "kill_switch_active",
            f"Cannot start bot while kill switch is active ({','.join(ks_state.scopes)})",
        )

    if bot.mode is TradingMode.LIVE:
        if not settings.live_trading_enabled:
            raise ApiError(
                403,
                "live_trading_disabled",
                "Live trading is disabled (SCALPER_LIVE_TRADING_ENABLED=false).",
            )
        if bot.live_confirmed_at is None:
            raise ApiError(
                403,
                "live_confirmation_required",
                "Explicit user confirmation (/confirm-live) is required before "
                "starting a live bot.",
            )
        if bot.exchange_account_id is not None:
            other_live_pos = exists(
                select(Position.id).where(
                    Position.bot_id == Bot.id,
                    Position.mode == TradingMode.LIVE,
                    Position.status != PositionStatus.CLOSED,
                )
            )
            other_live_ord = exists(
                select(Order.id).where(
                    Order.bot_id == Bot.id,
                    Order.mode == TradingMode.LIVE,
                    Order.state.in_(list(OPEN_STATES)),
                )
            )
            conflicting_live_bot = (
                await db.execute(
                    select(Bot.id)
                    .where(
                        Bot.exchange_account_id == bot.exchange_account_id,
                        Bot.mode == TradingMode.LIVE,
                        Bot.id != bot.id,
                        or_(
                            Bot.status.in_([BotStatus.RUNNING, BotStatus.STARTING]),
                            other_live_pos,
                            other_live_ord,
                        ),
                    )
                    .limit(1)
                )
            ).first()
            if conflicting_live_bot is not None:
                raise ApiError(
                    409,
                    "exchange_account_in_use",
                    "Another live bot is already active or holds an open position/order on this "
                    "exchange account.",
                )
        rep = await run_preflight(
            db,
            bot=bot,
            target_mode=TradingMode.LIVE,
            settings=settings,
            keyring=keys,
            account_factory=account_factory,
            catalog_factory=catalog_factory,
            require_confirmation=True,
        )
        if not rep.ready:
            raise ApiError(
                409,
                "preflight_failed",
                "; ".join(rep.failure_messages),
                extra={"preflight": rep.to_json()},
            )

    elif bot.mode is TradingMode.SANDBOX:
        rep = await run_preflight(
            db,
            bot=bot,
            target_mode=TradingMode.SANDBOX,
            settings=settings,
            keyring=keys,
            account_factory=account_factory,
            catalog_factory=catalog_factory,
            require_confirmation=False,
        )
        if not rep.ready:
            raise ApiError(
                409,
                "preflight_failed",
                "; ".join(rep.failure_messages),
                extra={"preflight": rep.to_json()},
            )
        fees = (
            FeeModel(rep.fee_tier.maker_rate, rep.fee_tier.taker_rate)
            if rep.fee_tier is not None
            else await _resolve_paper_fees(
                db,
                bot=bot,
                maker_override=req.maker_fee_rate,
                taker_override=req.taker_fee_rate,
            )
        )
        bot_rules = default_product_rules(bot.symbol, exchange=bot.exchange)
        await ensure_paper_session(
            db,
            bot_id=bot.id,
            fees=fees,
            extra_slippage_bps=req.extra_slippage_bps,
            initial_quote=req.initial_quote_balance,
            quote_asset=bot_rules.quote_asset,
            base_asset=bot_rules.base_asset,
        )

    else:
        # PAPER mode
        bot_rules = default_product_rules(bot.symbol, exchange=bot.exchange)
        fees = await _resolve_paper_fees(
            db,
            bot=bot,
            maker_override=req.maker_fee_rate,
            taker_override=req.taker_fee_rate,
        )
        await ensure_paper_session(
            db,
            bot_id=bot.id,
            fees=fees,
            extra_slippage_bps=req.extra_slippage_bps,
            initial_quote=req.initial_quote_balance,
            quote_asset=bot_rules.quote_asset,
            base_asset=bot_rules.base_asset,
        )

    now = datetime.now(UTC)
    bot.status = BotStatus.RUNNING
    bot.status_reason = None
    bot.started_at = now
    record_audit(
        db,
        action="bot_started",
        user_id=user.id,
        entity_type="bot",
        entity_id=bot.id,
        ip_address=ctx.ip,
        details={"mode": bot.mode.value, "hypothetical": bot.mode is not TradingMode.LIVE},
    )
    await db.commit()
    await db.refresh(bot)
    return await _detail_out(db, bot, strat, cfg)


async def _is_mt5_broker_sandbox(db: DbSession, bot: Bot) -> bool:
    if (
        bot.exchange != "mt5"
        or bot.mode is not TradingMode.SANDBOX
        or bot.exchange_account_id is None
    ):
        return False
    acct = await db.get(ExchangeAccount, bot.exchange_account_id)
    return acct is not None and acct.environment is ExchangeEnvironment.SANDBOX


async def cancel_bot_open_orders(
    db: DbSession,
    *,
    bot: Bot,
    keyring: KeyRing,
    live_exec_factory: LiveExecutionFactory,
    live_trading_enabled: bool,
    reason: str,
    end_paper_session: bool = False,
) -> int:
    now = datetime.now(UTC)
    rules = default_product_rules(bot.symbol, exchange=bot.exchange)
    open_orders = list(
        (
            await db.execute(
                select(Order).where(Order.bot_id == bot.id, Order.state.in_(list(OPEN_STATES)))
            )
        ).scalars()
    )
    canceled_count = 0
    is_mt5_demo_broker = await _is_mt5_broker_sandbox(db, bot)
    if bot.mode in {TradingMode.PAPER, TradingMode.SANDBOX} and not is_mt5_demo_broker:
        for ord_row in open_orders:
            prev_state = ord_row.state
            ord_row.state = OrderState.CANCELED
            ord_row.state_reason = reason
            ord_row.closed_at = now
            db.add(
                OrderEvent(
                    order_id=ord_row.id,
                    from_state=prev_state,
                    to_state=OrderState.CANCELED,
                    source=OrderEventSource.ENGINE,
                    payload={"reason": reason},
                )
            )
            await reconcile_position_on_order_close(db, ord_row, rules=rules)
            canceled_count += 1

        ps = await get_running_paper_session(db, bot.id)
        if ps is not None:
            if open_orders:
                wallet = PaperWallet.from_json(
                    ps.balances, quote_asset=rules.quote_asset, base_asset=rules.base_asset
                )
                wallet.release(rules.quote_asset, wallet.held(rules.quote_asset))
                wallet.release(rules.base_asset, wallet.held(rules.base_asset))
                await persist_wallet(db, ps, wallet)
            if end_paper_session:
                ps.status = RunStatus.COMPLETED
                ps.ended_at = now
        return canceled_count

    # TradingMode.LIVE: cancel every resting order directly on the exchange adapter.
    if not open_orders or bot.exchange_account_id is None:
        return 0
    try:
        acct, api_key, api_secret = await decrypt_account_credentials(
            db, keyring, account_id=bot.exchange_account_id, user_id=bot.user_id
        )
    except AppError as exc:
        log.warning("live_stop_decrypt_failed", bot_id=str(bot.id), error=exc.message)
        return 0
    adapter = _build_exchange_live_adapter(
        acct.exchange,
        acct.environment,
        api_key,
        api_secret,
        rules,
        live_trading_enabled,
        live_exec_factory,
    )
    del api_key, api_secret
    om = OrderManager(adapter, rules, event_source=OrderEventSource.EXCHANGE_REST)
    try:
        for ord_row in open_orders:
            try:
                await om.cancel(db, ord_row, reason=reason)
                canceled_count += 1
            except (TimeoutError, ExchangeError) as exc:
                log.warning(
                    "live_stop_cancel_failed",
                    bot_id=str(bot.id),
                    order_id=str(ord_row.id),
                    error=repr(exc),
                )
    finally:
        close_fn = getattr(adapter, "close", None)
        if callable(close_fn):
            res = close_fn()
            if hasattr(res, "__await__"):
                await res
    return canceled_count


async def _flatten_bot_position(
    db: DbSession,
    *,
    bot: Bot,
    strat_code: str,
    keyring: KeyRing,
    live_exec_factory: LiveExecutionFactory,
    live_trading_enabled: bool,
) -> bool:
    pos = await get_active_position(db, bot.id, bot.symbol)
    if pos is None or pos.status is not PositionStatus.OPEN or pos.quantity <= 0:
        return False
    now = datetime.now(UTC)
    rules = default_product_rules(bot.symbol, exchange=bot.exchange)
    ref_price = pos.avg_entry_price or Decimal("50000")

    is_mt5_demo_broker = await _is_mt5_broker_sandbox(db, bot)
    if bot.mode in {TradingMode.PAPER, TradingMode.SANDBOX} and not is_mt5_demo_broker:
        from scalper.core.ids import client_order_id, uuid7
        from scalper.core.money import quantize_db
        from scalper.db.models import OrderFill
        from scalper.execution.ledger import apply_fill_to_position

        ps = await get_running_paper_session(db, bot.id)
        fees = (
            FeeModel(
                Decimal(str(ps.fee_model.get("maker_rate", DEFAULT_MAKER_RATE))),
                Decimal(str(ps.fee_model.get("taker_rate", DEFAULT_TAKER_RATE))),
            )
            if ps is not None and ps.fee_model
            else FeeModel.from_fee_tier(None)
        )
        oid = uuid7()
        mult = rules.contract_multiplier if rules.contract_multiplier > 0 else Decimal("1")
        quote_qty = quantize_db(pos.quantity * ref_price * mult)
        fee_q = quantize_db(quote_qty * fees.taker_rate)
        ord_row = Order(
            id=oid,
            client_order_id=client_order_id(oid),
            bot_id=bot.id,
            exchange_account_id=bot.exchange_account_id,
            position_id=pos.id,
            mode=bot.mode,
            symbol=bot.symbol,
            side=Side.SELL,
            type=OrderType.MARKET,
            time_in_force=TimeInForce.IOC,
            purpose="exit:manual",
            quantity=pos.quantity,
            filled_qty=pos.quantity,
            filled_quote=quote_qty,
            avg_fill_price=ref_price,
            fee_total=fee_q,
            fee_asset=rules.quote_asset,
            expected_price=ref_price,
            state=OrderState.FILLED,
            submitted_at=now,
            accepted_at=now,
            closed_at=now,
        )
        db.add(ord_row)
        await db.flush()
        fill_row = OrderFill(
            order_id=ord_row.id,
            exchange_trade_id=f"paper-flatten-{oid}",
            price=ref_price,
            quantity=pos.quantity,
            quote_quantity=quote_qty,
            fee=fee_q,
            fee_asset=rules.quote_asset,
            fee_quote_equiv=fee_q,
            is_maker=False,
            ts=now,
        )
        db.add(fill_row)
        await db.flush()
        await apply_fill_to_position(
            db, order=ord_row, fill=fill_row, strategy_code=strat_code, rules=rules
        )
        if ps is not None:
            wallet = PaperWallet.from_json(
                ps.balances,
                quote_asset=rules.quote_asset,
                base_asset=rules.base_asset,
            )
            if wallet.avail(rules.base_asset) >= fill_row.quantity:
                wallet.settle_sell(
                    base_qty=fill_row.quantity,
                    quote_proceeds=quote_qty,
                    fee_quote=fee_q,
                )
                await persist_wallet(db, ps, wallet)
        return True

    if (not live_trading_enabled and not is_mt5_demo_broker) or bot.exchange_account_id is None:
        raise ApiError(
            409,
            "live_flatten_unavailable",
            "Live trading adapter is disabled or missing exchange account.",
        )
    acct, api_key, api_secret = await decrypt_account_credentials(
        db, keyring, account_id=bot.exchange_account_id, user_id=bot.user_id
    )
    adapter = _build_exchange_live_adapter(
        acct.exchange,
        acct.environment,
        api_key,
        api_secret,
        rules,
        live_trading_enabled,
        live_exec_factory,
    )
    del api_key, api_secret
    om = OrderManager(adapter, rules, event_source=OrderEventSource.EXCHANGE_REST)
    try:
        res = await om.submit(
            db,
            OrderSubmission(
                bot_id=bot.id,
                mode=bot.mode,
                symbol=bot.symbol,
                side=Side.SELL,
                order_type=OrderType.MARKET,
                quantity=pos.quantity,
                expected_price=ref_price,
                purpose=IntentPurpose.EXIT,
                exit_reason=ExitReason.MANUAL,
                strategy_code=strat_code,
                position_id=pos.id,
                exchange_account_id=bot.exchange_account_id,
                time_in_force=TimeInForce.IOC,
            ),
        )
        if acct.exchange == "mt5" and res.order.state is OrderState.ACCEPTED:
            await om.reconcile_open_orders(db, bot_id=bot.id, strategy_code=strat_code)
        return res.order.state not in {OrderState.REJECTED, OrderState.CANCELED}
    finally:
        close_fn = getattr(adapter, "close", None)
        if callable(close_fn):
            closed = close_fn()
            if hasattr(closed, "__await__"):
                await closed


@router.post("/{bot_id}/stop", response_model=BotDetailOut)
async def stop_bot(
    bot_id: uuid.UUID,
    user: CurrentUser,
    db: DbSession,
    keys: Keys,
    settings: SettingsDep,
    ctx: ReqCtx,
    live_exec_factory: LiveExecFactoryDep,
    body: BotStopRequest | None = None,
) -> BotDetailOut:
    req = body or BotStopRequest()
    bot, strat, cfg = await _load_owned_bot(db, bot_id=bot_id, user_id=user.id)
    now = datetime.now(UTC)

    canceled_count = await cancel_bot_open_orders(
        db,
        bot=bot,
        keyring=keys,
        live_exec_factory=live_exec_factory,
        live_trading_enabled=settings.live_trading_enabled,
        reason="bot stopped by user",
        end_paper_session=req.end_paper_session,
    )
    flattened = False
    if req.flatten_position:
        flattened = await _flatten_bot_position(
            db,
            bot=bot,
            strat_code=strat.code,
            keyring=keys,
            live_exec_factory=live_exec_factory,
            live_trading_enabled=settings.live_trading_enabled,
        )

    open_pos = await get_active_position(db, bot.id, bot.symbol)
    if bot.mode is TradingMode.LIVE and open_pos is not None and not flattened:
        # Keep protective stop-loss supervision active in HALTED reduce-only mode until flat!
        bot.status = BotStatus.HALTED
        bot.stopped_at = now
        bot.status_reason = "stopped with open live position (protective exit active)"
    else:
        bot.status = BotStatus.STOPPED
        bot.stopped_at = now
        bot.status_reason = "stopped by user"

    record_audit(
        db,
        action="bot_stopped",
        user_id=user.id,
        entity_type="bot",
        entity_id=bot.id,
        ip_address=ctx.ip,
        details={
            "canceled_orders": canceled_count,
            "flattened": flattened,
            "end_paper_session": req.end_paper_session,
            "resulting_status": bot.status.value,
        },
    )
    await db.commit()
    await db.refresh(bot)
    return await _detail_out(db, bot, strat, cfg)


@router.post("/{bot_id}/cancel-orders", response_model=BotDetailOut)
async def cancel_orders_endpoint(
    bot_id: uuid.UUID,
    user: CurrentUser,
    db: DbSession,
    keys: Keys,
    settings: SettingsDep,
    ctx: ReqCtx,
    live_exec_factory: LiveExecFactoryDep,
) -> BotDetailOut:
    bot, strat, cfg = await _load_owned_bot(db, bot_id=bot_id, user_id=user.id)
    canceled_count = await cancel_bot_open_orders(
        db,
        bot=bot,
        keyring=keys,
        live_exec_factory=live_exec_factory,
        live_trading_enabled=settings.live_trading_enabled,
        reason="manual cancel-orders",
    )
    record_audit(
        db,
        action="bot_orders_canceled",
        user_id=user.id,
        entity_type="bot",
        entity_id=bot.id,
        ip_address=ctx.ip,
        details={"canceled_orders": canceled_count},
    )
    await db.commit()
    await db.refresh(bot)
    return await _detail_out(db, bot, strat, cfg)


@router.post("/{bot_id}/flatten", response_model=BotDetailOut)
async def flatten_bot_endpoint(
    bot_id: uuid.UUID,
    user: CurrentUser,
    db: DbSession,
    keys: Keys,
    settings: SettingsDep,
    ctx: ReqCtx,
    live_exec_factory: LiveExecFactoryDep,
) -> BotDetailOut:
    bot, strat, cfg = await _load_owned_bot(db, bot_id=bot_id, user_id=user.id)
    canceled_count = await cancel_bot_open_orders(
        db,
        bot=bot,
        keyring=keys,
        live_exec_factory=live_exec_factory,
        live_trading_enabled=settings.live_trading_enabled,
        reason="canceling open orders before flatten",
    )
    flattened = await _flatten_bot_position(
        db,
        bot=bot,
        strat_code=strat.code,
        keyring=keys,
        live_exec_factory=live_exec_factory,
        live_trading_enabled=settings.live_trading_enabled,
    )
    record_audit(
        db,
        action="bot_position_flattened",
        user_id=user.id,
        entity_type="bot",
        entity_id=bot.id,
        ip_address=ctx.ip,
        details={"canceled_orders": canceled_count, "flattened": flattened},
    )
    await db.commit()
    await db.refresh(bot)
    return await _detail_out(db, bot, strat, cfg)


def _preflight_out(rep: Any) -> PreflightReportOut:
    return PreflightReportOut(
        target_mode=rep.target_mode,
        ready=rep.ready,
        checks=[
            PreflightCheckOut(name=c.name, passed=c.passed, message=c.message) for c in rep.checks
        ],
        fee_tier=rep.fee_tier.as_json() if rep.fee_tier is not None else None,
        available_quote=plain(rep.available_quote) if rep.available_quote is not None else None,
        available_base=plain(rep.available_base) if rep.available_base is not None else None,
        checked_at=rep.checked_at,
    )


async def _load_owned_bot(
    db: DbSession, *, bot_id: uuid.UUID, user_id: uuid.UUID
) -> tuple[Bot, Strategy, BotConfig | None]:
    row = (
        await db.execute(
            select(Bot, Strategy, BotConfig)
            .join(Strategy, Strategy.id == Bot.strategy_id)
            .outerjoin(BotConfig, BotConfig.id == Bot.active_config_id)
            .where(Bot.id == bot_id, Bot.user_id == user_id)
        )
    ).one_or_none()
    if row is None:
        raise ApiError(404, "not_found", "Bot not found")
    bot, strat, cfg = row
    return bot, strat, cfg


async def _resolve_paper_fees(
    db: DbSession,
    *,
    bot: Bot,
    maker_override: Decimal | None,
    taker_override: Decimal | None,
) -> FeeModel:
    if maker_override is not None or taker_override is not None:
        return FeeModel(
            maker_override if maker_override is not None else DEFAULT_MAKER_RATE,
            taker_override if taker_override is not None else DEFAULT_TAKER_RATE,
        )
    if bot.exchange_account_id is not None:
        acct = await db.get(ExchangeAccount, bot.exchange_account_id)
        if acct is not None and acct.fee_tier:
            return FeeModel.from_fee_tier(acct.fee_tier)
    return FeeModel.from_fee_tier(None)


def _summary_out(
    bot: Bot,
    strat: Strategy,
    cfg_version: int | None,
    acct_label: str | None = None,
    approved_syms: set[str] | None = None,
) -> BotSummaryOut:
    inst = get_instrument_registry().get_by_symbol(bot.symbol, exchange=bot.exchange)
    approved = approved_syms if approved_syms is not None else {"BTC/USD"}
    is_live_ok = (
        bot.symbol.upper() in approved or f"{bot.exchange}:{bot.symbol}".upper() in approved
    )
    return BotSummaryOut(
        id=bot.id,
        name=bot.name,
        exchange=bot.exchange,
        symbol=bot.symbol,
        asset_class=inst.asset_class.value if inst is not None else "crypto",
        instrument_type=inst.instrument_type.value if inst is not None else "crypto_spot",
        live_trading_approved=is_live_ok,
        exchange_account_id=bot.exchange_account_id,
        exchange_account_label=acct_label,
        strategy_code=strat.code,
        mode=bot.mode,
        status=bot.status,
        status_reason=bot.status_reason,
        hypothetical=bot.mode is not TradingMode.LIVE,
        active_config_version=cfg_version,
        live_confirmed_at=bot.live_confirmed_at,
        started_at=bot.started_at,
        stopped_at=bot.stopped_at,
        created_at=bot.created_at,
    )


async def _detail_out(
    db: DbSession, bot: Bot, strat: Strategy, cfg: BotConfig | None
) -> BotDetailOut:
    from scalper.core.config import get_settings

    ps = (
        await get_running_paper_session(db, bot.id)
        if bot.mode in {TradingMode.PAPER, TradingMode.SANDBOX}
        else None
    )
    acct = (
        await db.get(ExchangeAccount, bot.exchange_account_id) if bot.exchange_account_id else None
    )
    inst = get_instrument_registry().get_by_symbol(bot.symbol, exchange=bot.exchange)
    approved = {s.upper().strip() for s in get_settings().live_approved_symbols}
    is_live_ok = (
        bot.symbol.upper() in approved or f"{bot.exchange}:{bot.symbol}".upper() in approved
    )
    pos = await get_active_position(db, bot.id, bot.symbol)
    hyp = bot.mode is not TradingMode.LIVE
    return BotDetailOut(
        id=bot.id,
        name=bot.name,
        exchange=bot.exchange,
        symbol=bot.symbol,
        asset_class=inst.asset_class.value if inst is not None else "crypto",
        instrument_type=inst.instrument_type.value if inst is not None else "crypto_spot",
        live_trading_approved=is_live_ok,
        exchange_account_id=bot.exchange_account_id,
        exchange_account_label=acct.label if acct is not None else None,
        strategy_code=strat.code,
        mode=bot.mode,
        status=bot.status,
        status_reason=bot.status_reason,
        hypothetical=hyp,
        disclaimer=PAPER_DISCLAIMER if hyp else None,
        active_config_version=cfg.version if cfg is not None else None,
        live_confirmed_at=bot.live_confirmed_at,
        active_config=(
            BotConfigOut(
                id=cfg.id,
                version=cfg.version,
                candle_interval=cfg.candle_interval,
                strategy_params=cfg.strategy_params,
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
            if cfg is not None
            else None
        ),
        paper_session=(
            PaperSessionOut(
                id=ps.id,
                status=ps.status,
                started_at=ps.started_at,
                ended_at=ps.ended_at,
                starting_balances=ps.starting_balances,
                balances=ps.balances,
                fee_model={k: plain(Decimal(str(v))) for k, v in ps.fee_model.items()},
                slippage_model=ps.slippage_model,
                hypothetical=ps.hypothetical,
            )
            if ps is not None
            else None
        ),
        open_position=(
            ActivePositionSummary(
                id=pos.id,
                symbol=pos.symbol,
                status=pos.status,
                quantity=pos.quantity,
                avg_entry_price=pos.avg_entry_price,
                stop_price=pos.stop_price,
                take_profit_price=pos.take_profit_price,
                opened_at=pos.opened_at,
            )
            if pos is not None
            else None
        ),
        started_at=bot.started_at,
        stopped_at=bot.stopped_at,
        created_at=bot.created_at,
    )
