"""``/api/options`` endpoints: brokerage connection, account configuration, watchlist,
kill switch and overview. All routes require a verified, authenticated user; mutating routes
are CSRF-protected by the shared middleware and rate limited."""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request, Response, status
from fastapi.responses import StreamingResponse
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from scalper.api.deps import (
    Auth,
    DbSession,
    Keys,
    Limiter,
    Mailer,
    ReqCtx,
    SettingsDep,
    VerifiedUser,
    enforce_limit,
)
from scalper.api.errors import ApiError
from scalper.core.config import Settings
from scalper.core.db import get_sessionmaker, session_scope
from scalper.core.ratelimit import Limit
from scalper.core.redis import get_redis
from scalper.db.models.identity import User, UserSession
from scalper.options.api.schemas import (
    AvailableAccountOut,
    BacktestCreateRequest,
    BacktestRunOut,
    BrokerageAccountOut,
    BrokerBalancesOut,
    BrokerCredentialFieldOut,
    BrokerPositionOut,
    BrokerTransactionOut,
    CalibrateWeightsOut,
    CalibrateWeightsRequest,
    ChainExpirationSummaryOut,
    ChainSummaryOut,
    ChampionChallengerCandidateOut,
    ChampionChallengerRetrainOut,
    ChampionChallengerRetrainRequest,
    ConnectBrokerRequest,
    ConnectBrokerResponse,
    ContractRankRequest,
    ContractRankResponseOut,
    EnableLiveOptionsRequest,
    EnrichedChainOut,
    EnrichedOptionLegOut,
    EnrichedStrikeRowOut,
    FeeDragAttributionOut,
    GenAiQueryOut,
    GenAiQueryRequest,
    HistoricalQuoteImportOut,
    HistoricalQuoteImportRequest,
    JournalEntryCreateRequest,
    JournalEntryOut,
    KillSwitchOut,
    KillSwitchRequest,
    MlExperimentCreateRequest,
    MlExperimentOut,
    MlModelDeploymentOut,
    MlModelDeployRequest,
    MlModelHealthOut,
    MlModelOut,
    OptionsDailyDigestOut,
    OptionsDailyDigestRequest,
    OptionsFillOut,
    OptionsHealthOut,
    OptionsLiveReadinessOut,
    OptionsOrderEventOut,
    OptionsOrderOut,
    OptionsPerformanceOut,
    OptionsPositionOut,
    OptionsRiskEventOut,
    OptionsSignalDiagnosticsOut,
    OptionsSignalOut,
    OptionsStrategyOut,
    OptionsStrategyVersionOut,
    OptionsTradeOut,
    OrderDetailOut,
    OrderModifyRequest,
    OrderPreviewOut,
    OrderPreviewRequest,
    OrderSubmitRequest,
    OverviewOut,
    PaperAccountOut,
    PaperResetRequest,
    PerformanceSnapshotOut,
    PositionCloseRequest,
    PositionDiscrepancyOut,
    PromoteTournamentVariantRequest,
    QuoteArchiveCoverageOut,
    RankedContractOut,
    ReadinessGateOut,
    ReconciliationReportOut,
    RiskCheckOut,
    RiskProfileOut,
    RiskProfileUpdate,
    RiskValidateRequest,
    RiskValidationOut,
    ScannerResponseOut,
    ScoringWeightsOut,
    ScoringWeightsPayload,
    SelectAccountRequest,
    StrategyCloneRequest,
    StrategyCreateRequest,
    StrategyMetricsOut,
    StrategyPerformanceAttributionOut,
    StrategyToggleRequest,
    StrategyUpdateRequest,
    SupportedBrokerOut,
    TournamentEntryOut,
    UnderlyingScanOut,
    WalkForwardTournamentOut,
    WalkForwardTournamentRequest,
    WatchlistOut,
    WatchlistUpdate,
)
from scalper.options.backtest.service import OptionsBacktestService
from scalper.options.brokers.base import BrokerAdapterFactory
from scalper.options.brokers.registry import build_broker_adapter, list_broker_specs
from scalper.options.brokers.tastytrade.dxlink import WsConnectFn, default_dxlink_connect
from scalper.options.domain.enums import OptionsTradingMode
from scalper.options.marketdata.chains import ChainFilterSpec, EnrichedOptionLeg
from scalper.options.marketdata.quotes import OptionQuote, get_options_quote_cache
from scalper.options.marketdata.redis_bus import (
    hydrate_options_cache_from_redis,
    publish_options_reconcile_status_to_redis,
    read_options_reconcile_status_from_redis,
)
from scalper.options.oms.order_manager import (
    OptionsOrderManager,
    PaperAccountSummary,
    derive_preview_secret,
)
from scalper.options.oms.state_machine import WORKING_ORDER_STATUSES
from scalper.options.persistence.models import (
    OptionsBacktestResult,
    OptionsBacktestRun,
    OptionsBrokerageAccount,
    OptionsMlExperiment,
    OptionsMlModel,
    OptionsOrder,
    OptionsPerformanceSnapshot,
    OptionsPosition,
    OptionsRiskProfile,
)
from scalper.options.research.ml import AVAILABLE_OPTIONS_FEATURES
from scalper.options.research.service import OptionsResearchService
from scalper.options.risk.engine import OptionsRiskDecision
from scalper.options.selection.selector import ContractScoringWeights
from scalper.options.services.brokerage import OptionsBrokerageService
from scalper.options.services.config import (
    OptionsConfigService,
    build_risk_profile_debit_note,
)
from scalper.options.services.digest import (
    list_daily_digests,
    run_options_post_close_digest,
)
from scalper.options.services.journal_and_analytics import OptionsJournalAndAnalyticsService
from scalper.options.services.market_and_risk import OptionsMarketAndRiskService
from scalper.options.services.overview import (
    activate_kill_switch,
    active_kill_switches,
    build_overview,
    clear_kill_switch,
    us_equity_options_session,
)
from scalper.options.services.readiness import evaluate_options_live_readiness
from scalper.options.strategies.service import OptionsStrategyService, StrategyView

router = APIRouter(prefix="/api/options", tags=["options"])

OPTIONS_BROKER_CONNECT_USER = Limit("options_broker_connect_user", 10, 3600)
OPTIONS_BROKER_READ_USER = Limit("options_broker_read_user", 60, 60)
OPTIONS_CONFIG_WRITE_USER = Limit("options_config_write_user", 30, 60)
OPTIONS_ORDER_WRITE_USER = Limit("options_order_write_user", 30, 60)


def get_options_broker_factory() -> BrokerAdapterFactory:
    return build_broker_adapter


def get_brokerage_service(
    db: DbSession,
    keys: Keys,
    ctx: ReqCtx,
    factory: Annotated[BrokerAdapterFactory, Depends(get_options_broker_factory)],
) -> OptionsBrokerageService:
    return OptionsBrokerageService(db, keys, factory, ip=ctx.ip, request_id=ctx.request_id)


def get_config_service(db: DbSession, ctx: ReqCtx) -> OptionsConfigService:
    return OptionsConfigService(db, ip=ctx.ip, request_id=ctx.request_id)


Brokerage = Annotated[OptionsBrokerageService, Depends(get_brokerage_service)]
Config = Annotated[OptionsConfigService, Depends(get_config_service)]


def get_options_dxlink_connect() -> WsConnectFn:
    return default_dxlink_connect


OptionsRedisDep = Annotated[Redis, Depends(get_redis)]


def get_market_and_risk_service(
    db: DbSession,
    brokerage: Brokerage,
    cfg: Config,
    settings: SettingsDep,
    ctx: ReqCtx,
    redis: OptionsRedisDep,
    dxlink_connect: Annotated[WsConnectFn, Depends(get_options_dxlink_connect)],
) -> OptionsMarketAndRiskService:
    return OptionsMarketAndRiskService(
        db,
        brokerage,
        cfg,
        redis=redis,
        dxlink_connect=dxlink_connect,
        server_live_enabled=settings.options_live_trading_enabled,
        ip=ctx.ip,
        request_id=ctx.request_id,
    )


MarketRisk = Annotated[OptionsMarketAndRiskService, Depends(get_market_and_risk_service)]


async def get_order_manager(
    db: DbSession,
    user: VerifiedUser,
    brokerage: Brokerage,
    cfg: Config,
    settings: SettingsDep,
    ctx: ReqCtx,
    redis: OptionsRedisDep,
) -> OptionsOrderManager:
    await hydrate_options_cache_from_redis(redis, get_options_quote_cache(), include_bars=False)
    return OptionsOrderManager(
        db,
        brokerage,
        cfg,
        preview_secret=derive_preview_secret(settings.jwt_secret.get_secret_value()),
        live_executor=brokerage.build_live_executor(user),
        server_live_enabled=settings.options_live_trading_enabled,
        ip=ctx.ip,
        request_id=ctx.request_id,
    )


OrderMgr = Annotated[OptionsOrderManager, Depends(get_order_manager)]


def get_strategy_service(
    db: DbSession,
    cfg: Config,
    settings: SettingsDep,
    ctx: ReqCtx,
) -> OptionsStrategyService:
    return OptionsStrategyService(
        db,
        cfg,
        server_live_enabled=settings.options_live_trading_enabled,
        ip=ctx.ip,
        request_id=ctx.request_id,
    )


StrategySvc = Annotated[OptionsStrategyService, Depends(get_strategy_service)]


def get_backtest_service(
    db: DbSession,
    cfg: Config,
    mr: MarketRisk,
) -> OptionsBacktestService:
    return OptionsBacktestService(db, cfg, mr)


def get_journal_service(db: DbSession) -> OptionsJournalAndAnalyticsService:
    return OptionsJournalAndAnalyticsService(db)


BacktestSvc = Annotated[OptionsBacktestService, Depends(get_backtest_service)]
JournalSvc = Annotated[OptionsJournalAndAnalyticsService, Depends(get_journal_service)]


def get_research_service(
    db: DbSession,
    cfg: Config,
    settings: SettingsDep,
    ctx: ReqCtx,
) -> OptionsResearchService:
    return OptionsResearchService(
        db,
        cfg,
        server_live_enabled=settings.options_live_trading_enabled,
        ip=ctx.ip,
        request_id=ctx.request_id,
    )


ResearchSvc = Annotated[OptionsResearchService, Depends(get_research_service)]


def _acct_out(acct: OptionsBrokerageAccount, key_hint: str | None) -> BrokerageAccountOut:
    return BrokerageAccountOut(
        id=acct.id,
        broker=acct.broker,
        environment=acct.environment,
        label=acct.label,
        status=acct.status,
        broker_account_number=acct.broker_account_number,
        account_type=acct.account_type,
        trading_mode=acct.trading_mode,
        live_enabled=acct.live_enabled,
        key_hint=key_hint,
        available_accounts=[AvailableAccountOut(**a) for a in acct.available_accounts or []],
        options_level=(acct.permissions or {}).get("options_level"),
        last_validated_at=acct.last_validated_at,
        last_error=acct.last_error,
        created_at=acct.created_at,
    )


def _profile_out(p: OptionsRiskProfile) -> RiskProfileOut:
    return RiskProfileOut(
        id=p.id,
        version=p.version,
        name=p.name,
        account_type=p.account_type,
        starting_capital=p.starting_capital,
        max_premium_per_trade=p.max_premium_per_trade,
        preferred_premium_min=p.preferred_premium_min,
        preferred_premium_max=p.preferred_premium_max,
        max_contracts=p.max_contracts,
        max_loss_per_trade=p.max_loss_per_trade,
        max_daily_loss=p.max_daily_loss,
        max_trades_per_day=p.max_trades_per_day,
        max_paper_trades_per_day=getattr(p, "max_paper_trades_per_day", None),
        max_open_positions=p.max_open_positions,
        max_consecutive_losses=p.max_consecutive_losses,
        allow_overnight=p.allow_overnight,
        allow_0dte=p.allow_0dte,
        settled_cash_only=p.settled_cash_only,
        allowed_rights=list(p.allowed_rights),
        min_dte=p.min_dte,
        max_dte=p.max_dte,
        allowed_underlyings=list(p.allowed_underlyings),
        trading_start=p.trading_start,
        trading_end=p.trading_end,
        force_exit_time=p.force_exit_time,
        timezone=p.timezone,
        commission_per_contract_open=p.commission_per_contract_open,
        commission_per_contract_close=p.commission_per_contract_close,
        fees_per_contract=p.fees_per_contract,
        max_spread_pct=p.max_spread_pct,
        max_quote_age_seconds=p.max_quote_age_seconds,
        updated_at=p.updated_at,
        max_debit_note=build_risk_profile_debit_note(p),
    )


# ------------------------------------------------------------------ brokers


@router.get("/brokers/supported", response_model=list[SupportedBrokerOut])
async def supported_brokers(_user: VerifiedUser) -> list[SupportedBrokerOut]:
    return [
        SupportedBrokerOut(
            id=s.id,
            display_name=s.display_name,
            environments=sorted(s.environments),
            credential_fields=[
                BrokerCredentialFieldOut(
                    name=f.name,
                    label=f.label,
                    help=f.help,
                    secret=f.secret,
                    multiline=f.multiline,
                    required=f.required,
                )
                for f in s.credential_fields
            ],
            setup_instructions=list(s.setup_instructions),
            capabilities=s.capabilities.to_json(),
        )
        for s in list_broker_specs()
    ]


@router.post(
    "/brokers/connect", status_code=status.HTTP_201_CREATED, response_model=ConnectBrokerResponse
)
async def connect_broker(
    body: ConnectBrokerRequest, user: VerifiedUser, svc: Brokerage, limiter: Limiter, db: DbSession
) -> ConnectBrokerResponse:
    await enforce_limit(limiter, OPTIONS_BROKER_CONNECT_USER, str(user.id))
    outcome = await svc.connect(
        user,
        broker=body.broker,
        environment=body.environment,
        label=body.label,
        client_id=body.client_id,
        client_secret=body.client_secret.get_secret_value(),
        refresh_token=body.refresh_token.get_secret_value(),
        account_number=body.account_number,
    )
    await db.refresh(outcome.account)
    return ConnectBrokerResponse(
        account=_acct_out(outcome.account, outcome.key_hint), warnings=outcome.warnings
    )


@router.get("/brokers", response_model=list[BrokerageAccountOut])
async def list_brokers(user: VerifiedUser, svc: Brokerage) -> list[BrokerageAccountOut]:
    return [_acct_out(a, h) for a, h in await svc.list_accounts(user)]


async def _hint(svc: OptionsBrokerageService, user: VerifiedUser, acct_id: uuid.UUID) -> str | None:
    return next((h for a, h in await svc.list_accounts(user) if a.id == acct_id), None)


@router.put("/brokers/{account_id}/account", response_model=BrokerageAccountOut)
async def select_broker_account(
    account_id: uuid.UUID,
    body: SelectAccountRequest,
    user: VerifiedUser,
    svc: Brokerage,
    db: DbSession,
) -> BrokerageAccountOut:
    acct = await svc.select_account(user, account_id, body.account_number)
    await db.refresh(acct)
    return _acct_out(acct, await _hint(svc, user, acct.id))


@router.post("/brokers/{account_id}/validate", response_model=ConnectBrokerResponse)
async def revalidate_broker(
    account_id: uuid.UUID, user: VerifiedUser, svc: Brokerage, limiter: Limiter, db: DbSession
) -> ConnectBrokerResponse:
    await enforce_limit(limiter, OPTIONS_BROKER_CONNECT_USER, str(user.id))
    acct, warnings = await svc.revalidate(user, account_id)
    await db.refresh(acct)
    return ConnectBrokerResponse(
        account=_acct_out(acct, await _hint(svc, user, acct.id)), warnings=warnings
    )


@router.get("/brokers/{account_id}/balances", response_model=BrokerBalancesOut)
async def broker_balances(
    account_id: uuid.UUID, user: VerifiedUser, svc: Brokerage, limiter: Limiter
) -> BrokerBalancesOut:
    await enforce_limit(limiter, OPTIONS_BROKER_READ_USER, str(user.id))
    acct = await svc.get_account(user, account_id)
    env = acct.environment
    bal = await svc.balances(user, account_id)
    return BrokerBalancesOut(
        account_id=account_id,
        broker_account_number=bal.account_number,
        environment=env,
        cash_balance=bal.cash_balance,
        net_liquidating_value=bal.net_liquidating_value,
        derivative_buying_power=bal.derivative_buying_power,
        equity_buying_power=bal.equity_buying_power,
        cash_available_to_withdraw=bal.cash_available_to_withdraw,
        settled_cash_estimate=bal.settled_cash_estimate,
        pending_cash=bal.pending_cash,
        fetched_at=bal.fetched_at,
    )


@router.get("/brokers/{account_id}/positions", response_model=list[BrokerPositionOut])
async def broker_positions(
    account_id: uuid.UUID, user: VerifiedUser, svc: Brokerage, limiter: Limiter
) -> list[BrokerPositionOut]:
    await enforce_limit(limiter, OPTIONS_BROKER_READ_USER, str(user.id))
    return [
        BrokerPositionOut(
            symbol=p.symbol,
            instrument_type=p.instrument_type,
            underlying_symbol=p.underlying_symbol,
            quantity=p.quantity,
            direction=p.direction,
            average_open_price=p.average_open_price,
            close_price=p.close_price,
            multiplier=p.multiplier,
            expires_at=p.expires_at,
        )
        for p in await svc.positions(user, account_id)
    ]


@router.get("/brokers/{account_id}/transactions", response_model=list[BrokerTransactionOut])
async def broker_transactions(
    account_id: uuid.UUID,
    user: VerifiedUser,
    svc: Brokerage,
    limiter: Limiter,
    days: Annotated[int, Query(ge=1, le=365)] = 30,
) -> list[BrokerTransactionOut]:
    await enforce_limit(limiter, OPTIONS_BROKER_READ_USER, str(user.id))
    return [
        BrokerTransactionOut(
            transaction_id=t.transaction_id,
            transaction_type=t.transaction_type,
            transaction_sub_type=t.transaction_sub_type,
            symbol=t.symbol,
            underlying_symbol=t.underlying_symbol,
            action=t.action,
            quantity=t.quantity,
            price=t.price,
            net_value=t.net_value,
            commission=t.commission,
            clearing_fees=t.clearing_fees,
            regulatory_fees=t.regulatory_fees,
            total_fees=t.total_fees,
            executed_at=t.executed_at,
        )
        for t in await svc.transactions(user, account_id, days=days)
    ]


@router.get("/brokers/{account_id}/chains/{underlying}/expirations", response_model=ChainSummaryOut)
async def broker_chain_expirations(
    account_id: uuid.UUID,
    underlying: str,
    user: VerifiedUser,
    svc: Brokerage,
    cfg: Config,
    limiter: Limiter,
) -> ChainSummaryOut:
    await enforce_limit(limiter, OPTIONS_BROKER_READ_USER, str(user.id))
    profile = await cfg.get_default_profile(user)
    chain = await svc.option_chain(user, account_id, underlying)
    return ChainSummaryOut(
        underlying_symbol=chain.underlying_symbol,
        shares_per_contract=chain.shares_per_contract,
        expirations=[
            ChainExpirationSummaryOut(
                expiration=e.expiration,
                days_to_expiration=e.days_to_expiration,
                expiration_type=e.expiration_type,
                settlement_type=e.settlement_type,
                strike_count=len(e.strikes),
                min_strike=e.strikes[0].strike if e.strikes else None,
                max_strike=e.strikes[-1].strike if e.strikes else None,
                within_profile_dte=(
                    profile.min_dte <= e.days_to_expiration <= profile.max_dte
                    and (e.days_to_expiration > 0 or profile.allow_0dte)
                ),
            )
            for e in chain.expirations
        ],
    )


@router.delete("/brokers/{account_id}", status_code=status.HTTP_200_OK)
async def disconnect_broker(
    account_id: uuid.UUID, user: VerifiedUser, svc: Brokerage
) -> dict[str, str]:
    await svc.disconnect(user, account_id)
    return {
        "message": "Options brokerage disconnected and credentials destroyed.",
        "next_step": "Also revoke the OAuth application / refresh token in your broker portal.",
    }


# ------------------------------------------------------------- configuration


@router.get("/risk-profile", response_model=RiskProfileOut)
async def get_risk_profile(user: VerifiedUser, cfg: Config) -> RiskProfileOut:
    return _profile_out(await cfg.get_default_profile(user))


@router.put("/risk-profile", response_model=RiskProfileOut)
async def update_risk_profile(
    body: RiskProfileUpdate, user: VerifiedUser, cfg: Config, limiter: Limiter
) -> RiskProfileOut:
    await enforce_limit(limiter, OPTIONS_CONFIG_WRITE_USER, str(user.id))
    raw_updates = body.model_dump(exclude_unset=True)
    updates = {
        k: v for k, v in raw_updates.items() if v is not None or k == "max_paper_trades_per_day"
    }
    return _profile_out(await cfg.update_default_profile(user, updates))


@router.get("/watchlist", response_model=WatchlistOut)
async def get_watchlist(user: VerifiedUser, cfg: Config) -> WatchlistOut:
    return WatchlistOut(symbols=await cfg.get_watchlist(user))


@router.put("/watchlist", response_model=WatchlistOut)
async def put_watchlist(
    body: WatchlistUpdate, user: VerifiedUser, cfg: Config, limiter: Limiter
) -> WatchlistOut:
    await enforce_limit(limiter, OPTIONS_CONFIG_WRITE_USER, str(user.id))
    return WatchlistOut(symbols=await cfg.set_watchlist(user, body.symbols))


# ------------------------------------------------------------- kill switch


@router.get("/kill-switch", response_model=KillSwitchOut)
async def get_kill_switch(user: VerifiedUser, db: DbSession) -> KillSwitchOut:
    active = await active_kill_switches(db, user.id)
    return KillSwitchOut(
        active=bool(active),
        reason=active[0].reason if active else None,
        activated_at=active[0].activated_at if active else None,
    )


@router.post("/kill-switch", response_model=KillSwitchOut)
async def post_kill_switch(
    body: KillSwitchRequest, user: VerifiedUser, db: DbSession, ctx: ReqCtx
) -> KillSwitchOut:
    ks = await activate_kill_switch(
        db, user, reason=body.reason, ip=ctx.ip, request_id=ctx.request_id
    )
    return KillSwitchOut(active=True, reason=ks.reason, activated_at=ks.activated_at)


@router.delete("/kill-switch", response_model=KillSwitchOut)
async def delete_kill_switch(user: VerifiedUser, db: DbSession, ctx: ReqCtx) -> KillSwitchOut:
    await clear_kill_switch(db, user, ip=ctx.ip, request_id=ctx.request_id)
    return KillSwitchOut(active=False, reason=None, activated_at=None)


# ------------------------------------------------------------- overview


async def _compose_overview_out(
    db: AsyncSession,
    user: User,
    settings: Settings,
) -> OverviewOut:
    cfg = OptionsConfigService(db)
    profile = await cfg.get_default_profile(user)
    data = await build_overview(
        db, user, profile, server_live_enabled=settings.options_live_trading_enabled
    )
    acct, snap, paper = data.account, data.snapshot, data.paper_account
    notes: list[str] = []
    if acct is None:
        notes.append("Connect a brokerage under Options → Brokerage Settings for live market data.")
    if data.trading_mode is OptionsTradingMode.PAPER:
        notes.append(
            "Active mode is PAPER — simulated bid/ask execution against isolated "
            "Options Paper Account."
        )
    qcache = get_options_quote_cache()
    if qcache.last_stream_event_at is not None:
        data_conn = "dxlink_active"
    elif acct is not None:
        data_conn = "dxlink_ready"
    else:
        data_conn = "not_connected"

    # Show real broker snapshot balances when available; otherwise show paper account balances
    eq = (
        snap.net_liquidating_value
        if snap is not None
        else (data.paper_equity if paper is not None else profile.starting_capital)
    )
    cash_bal = (
        snap.cash_balance
        if snap is not None
        else (paper.cash_balance if paper is not None else profile.starting_capital)
    )
    settled_bal = (
        snap.settled_cash_estimate
        if snap is not None
        else (paper.settled_cash if paper is not None else profile.starting_capital)
    )
    bp_bal = (
        (
            snap.derivative_buying_power
            if snap.derivative_buying_power > 0
            else snap.settled_cash_estimate
        )
        if snap is not None
        else settled_bal
    )
    return OverviewOut(
        trading_mode=data.trading_mode,
        server_live_trading_enabled=data.server_live_enabled,
        connected=acct is not None,
        broker=acct.broker if acct else None,
        environment=acct.environment if acct else None,
        broker_account_number=acct.broker_account_number if acct else None,
        account_type=acct.account_type if acct else profile.account_type,
        brokerage_status=acct.status.value if acct else "not_connected",
        last_validated_at=acct.last_validated_at if acct else None,
        balances_as_of=snap.created_at if snap else None,
        account_equity=eq,
        cash_balance=cash_bal,
        settled_cash_estimate=settled_bal,
        derivative_buying_power=bp_bal,
        open_positions=data.open_positions,
        realized_pnl_today=data.realized_pnl_today,
        unrealized_pnl=data.unrealized_pnl,
        fees_today=data.fees_today,
        trades_today=data.trades_today,
        win_rate=data.win_rate,
        profit_factor=data.profit_factor,
        max_drawdown_pct=data.max_drawdown_pct,
        daily_loss_limit=profile.max_daily_loss,
        daily_risk_used=data.daily_risk_used,
        max_trades_per_day=profile.max_trades_per_day,
        market_status=data.market_status,
        data_connection_status=data_conn,
        kill_switch_active=data.kill_switch_active,
        kill_switch_reason=data.kill_switch_reason,
        starting_capital=profile.starting_capital,
        notes=notes,
    )


@router.get("/overview", response_model=OverviewOut)
async def overview(
    user: VerifiedUser,
    db: DbSession,
    settings: SettingsDep,
    redis: OptionsRedisDep,
) -> OverviewOut:
    await hydrate_options_cache_from_redis(redis, get_options_quote_cache(), include_bars=False)
    return await _compose_overview_out(db, user, settings)


# --------------------------------------------------- M3 Scanner & Chain Explorer


def _leg_out(leg: EnrichedOptionLeg) -> EnrichedOptionLegOut:
    return EnrichedOptionLegOut(
        occ_symbol=leg.occ_symbol,
        streamer_symbol=leg.streamer_symbol,
        underlying_symbol=leg.underlying_symbol,
        expiration=leg.expiration,
        days_to_expiration=leg.days_to_expiration,
        right=leg.right,
        strike=leg.strike,
        multiplier=leg.multiplier,
        bid=leg.bid,
        ask=leg.ask,
        mid=leg.mid,
        last=leg.last,
        spread=leg.spread,
        spread_pct=leg.spread_pct,
        volume=leg.volume,
        open_interest=leg.open_interest,
        implied_volatility=leg.implied_volatility,
        delta=leg.delta,
        gamma=leg.gamma,
        theta=leg.theta,
        vega=leg.vega,
        intrinsic_value=leg.intrinsic_value,
        extrinsic_value=leg.extrinsic_value,
        breakeven_price=leg.breakeven_price,
        total_debit=leg.total_debit,
        estimated_open_fees=leg.estimated_open_fees,
        total_entry_cost=leg.total_entry_cost,
        quote_fresh=leg.quote_fresh,
        quote_executable=leg.quote_executable,
        quote_age_seconds=leg.quote_age_seconds,
        freshness_reasons=list(leg.freshness_reasons),
        affordable=leg.affordable,
        profile_eligible=leg.profile_eligible,
        ineligible_reasons=list(leg.ineligible_reasons),
    )


def _risk_out(dec: OptionsRiskDecision) -> RiskValidationOut:
    return RiskValidationOut(
        approved=dec.approved,
        halt=dec.halt,
        estimated_debit=dec.estimated_debit,
        estimated_fees=dec.estimated_fees,
        total_cost=dec.total_cost,
        max_possible_loss=dec.max_possible_loss,
        planned_loss=dec.planned_loss,
        stop_disclaimer=dec.stop_disclaimer,
        checks=[
            RiskCheckOut(
                name=c.name,
                verdict=c.verdict.value,
                passed=c.passed,
                message=c.message,
                details=c.details,
            )
            for c in dec.checks
        ],
        reasons=dec.reasons,
    )


def _weights_out(w: ContractScoringWeights, note: str | None = None) -> ScoringWeightsOut:
    out = ScoringWeightsOut(
        liquidity=w.liquidity,
        spread=w.spread,
        strategy_alignment=w.strategy_alignment,
        delta_suitability=w.delta_suitability,
        affordability=w.affordability,
        iv_suitability=w.iv_suitability,
        empirically_validated=w.empirically_validated,
    )
    if note:
        out.validation_note = note
    return out


@router.get("/scanner", response_model=ScannerResponseOut)
async def scan_market(
    user: VerifiedUser,
    svc: MarketRisk,
    limiter: Limiter,
    refresh_live: bool = True,
) -> ScannerResponseOut:
    await enforce_limit(limiter, OPTIONS_BROKER_READ_USER, str(user.id))
    rows, data_status = await svc.scan_watchlist(user, refresh_live=refresh_live)
    return ScannerResponseOut(
        data_status=data_status,
        scanned_at=datetime.now(UTC),
        items=[
            UnderlyingScanOut(
                symbol=r.symbol,
                underlying_price=r.underlying_price,
                bid=r.bid,
                ask=r.ask,
                daily_change_pct=r.daily_change_pct,
                vwap=r.vwap,
                ema_9=r.ema_9,
                ema_20=r.ema_20,
                relative_volume=r.relative_volume,
                atr_14=r.atr_14,
                support_level=r.support_level,
                resistance_level=r.resistance_level,
                market_direction=r.market_direction,
                trend_strength=r.trend_strength,
                breakout_signal=r.breakout_signal,
                market_regime=r.market_regime,
                bars_count=r.bars_count,
                as_of=r.as_of,
                data_source=r.data_source,
            )
            for r in rows
        ],
    )


@router.get("/chains/{underlying}", response_model=EnrichedChainOut)
async def explore_chain(
    underlying: str,
    user: VerifiedUser,
    svc: MarketRisk,
    cfg: Config,
    limiter: Limiter,
    expiration: date | None = None,
    right: Literal["all", "call", "put"] = "all",
    max_strike_distance_pct: Annotated[Decimal | None, Query(ge=1, le=100)] = Decimal("12"),
    min_delta: Annotated[Decimal | None, Query(ge=0, le=1)] = None,
    max_delta: Annotated[Decimal | None, Query(ge=0, le=1)] = None,
    max_debit: Annotated[Decimal | None, Query(gt=0)] = None,
    min_iv: Annotated[Decimal | None, Query(ge=0)] = None,
    max_iv: Annotated[Decimal | None, Query(ge=0)] = None,
    min_volume: Annotated[Decimal | None, Query(ge=0)] = None,
    min_open_interest: Annotated[Decimal | None, Query(ge=0)] = None,
    max_spread_pct: Annotated[Decimal | None, Query(gt=0, le=100)] = None,
    affordable_only: bool = False,
    profile_eligible_only: bool = False,
    refresh_live: bool = True,
) -> EnrichedChainOut:
    await enforce_limit(limiter, OPTIONS_BROKER_READ_USER, str(user.id))
    profile = await cfg.get_default_profile(user)
    flt = ChainFilterSpec(
        expiration=expiration,
        right=right,
        max_strike_distance_pct=max_strike_distance_pct,
        min_delta=min_delta,
        max_delta=max_delta,
        max_debit=max_debit,
        min_iv=min_iv,
        max_iv=max_iv,
        min_volume=min_volume,
        min_open_interest=min_open_interest,
        max_spread_pct=max_spread_pct,
        affordable_only=affordable_only,
        profile_eligible_only=profile_eligible_only,
    )
    chain, data_status = await svc.explore_chain(
        user, underlying, filters=flt, refresh_live=refresh_live
    )
    return EnrichedChainOut(
        underlying_symbol=chain.underlying_symbol,
        underlying_price=chain.underlying_price,
        shares_per_contract=chain.shares_per_contract,
        selected_expiration=chain.selected_expiration,
        days_to_expiration=chain.days_to_expiration,
        available_expirations=[
            ChainExpirationSummaryOut(
                expiration=e.expiration,
                days_to_expiration=e.days_to_expiration,
                expiration_type=e.expiration_type,
                settlement_type=e.settlement_type,
                strike_count=len(e.strikes),
                min_strike=e.strikes[0].strike if e.strikes else None,
                max_strike=e.strikes[-1].strike if e.strikes else None,
                within_profile_dte=(
                    profile.min_dte <= e.days_to_expiration <= profile.max_dte
                    and (e.days_to_expiration > 0 or profile.allow_0dte)
                ),
            )
            for e in chain.available_expirations
        ],
        rows=[
            EnrichedStrikeRowOut(
                strike=r.strike,
                strike_distance_pct=r.strike_distance_pct,
                call=_leg_out(r.call) if r.call is not None else None,
                put=_leg_out(r.put) if r.put is not None else None,
            )
            for r in chain.rows
        ],
        available_capital=chain.available_capital,
        max_debit_limit=chain.max_debit_limit,
        data_status=data_status,
    )


# -------------------------------------------- M4 Selection & Pre-Trade Risk Gates


@router.get("/selection/weights", response_model=ScoringWeightsOut)
async def get_selection_weights(user: VerifiedUser, svc: MarketRisk) -> ScoringWeightsOut:
    w, note = svc.get_scoring_weights_with_note(user)
    return _weights_out(w, note)


@router.put("/selection/weights", response_model=ScoringWeightsOut)
async def put_selection_weights(
    body: ScoringWeightsPayload, user: VerifiedUser, svc: MarketRisk, limiter: Limiter
) -> ScoringWeightsOut:
    await enforce_limit(limiter, OPTIONS_CONFIG_WRITE_USER, str(user.id))
    w = ContractScoringWeights(
        liquidity=body.liquidity,
        spread=body.spread,
        strategy_alignment=body.strategy_alignment,
        delta_suitability=body.delta_suitability,
        affordability=body.affordability,
        iv_suitability=body.iv_suitability,
        empirically_validated=False,
    )
    return _weights_out(await svc.update_scoring_weights(user, w))


@router.post("/selection/weights/calibrate", response_model=CalibrateWeightsOut)
async def calibrate_selection_weights(
    body: CalibrateWeightsRequest,
    user: VerifiedUser,
    svc: MarketRisk,
    limiter: Limiter,
) -> CalibrateWeightsOut:
    await enforce_limit(limiter, OPTIONS_CONFIG_WRITE_USER, str(user.id))
    res, applied = await svc.calibrate_scoring_weights(
        user,
        underlyings=body.underlyings,
        lookback_days=body.lookback_days,
        apply_if_validated=body.apply_if_validated,
    )
    return CalibrateWeightsOut(
        weights=_weights_out(res.weights, res.validation_note),
        empirically_validated=res.empirically_validated,
        snapshots_evaluated=res.snapshots_evaluated,
        contracts_evaluated=res.contracts_evaluated,
        train_snapshots=res.train_snapshots,
        oos_snapshots=res.oos_snapshots,
        baseline_oos_edge_pct=res.baseline_oos_edge_pct,
        calibrated_oos_edge_pct=res.calibrated_oos_edge_pct,
        applied=applied,
        validation_note=res.validation_note,
    )


@router.post("/contracts/rank", response_model=ContractRankResponseOut)
async def rank_contracts(
    body: ContractRankRequest, user: VerifiedUser, svc: MarketRisk, limiter: Limiter
) -> ContractRankResponseOut:
    await enforce_limit(limiter, OPTIONS_BROKER_READ_USER, str(user.id))
    w_override = (
        ContractScoringWeights(
            liquidity=body.weights.liquidity,
            spread=body.weights.spread,
            strategy_alignment=body.weights.strategy_alignment,
            delta_suitability=body.weights.delta_suitability,
            affordability=body.weights.affordability,
            iv_suitability=body.weights.iv_suitability,
        )
        if body.weights is not None
        else None
    )
    rep = await svc.rank_contracts_for_underlying(
        user,
        underlying=body.underlying,
        expiration=body.expiration,
        desired_right=body.right,
        weights_override=w_override,
        signal_quality=body.signal_quality,
        planned_stop_loss_pct=body.planned_stop_loss_pct,
        refresh_live=body.refresh_live,
        top_n=body.top_n,
    )
    return ContractRankResponseOut(
        underlying_symbol=rep.underlying_symbol,
        evaluated_count=rep.evaluated_count,
        eligible_count=rep.eligible_count,
        rejected_count=rep.rejected_count,
        rejection_counts=rep.rejection_counts,
        weights=_weights_out(rep.weights),
        ranked=[
            RankedContractOut(
                contract=_leg_out(rc.leg),
                total_score=rc.total_score,
                component_scores=rc.component_scores,
                weighted_contributions=rc.weighted_contributions,
                risk_validation=_risk_out(rc.risk_decision),
            )
            for rc in rep.ranked
        ],
    )


@router.post("/risk/validate", response_model=RiskValidationOut)
async def validate_options_order(
    body: RiskValidateRequest, user: VerifiedUser, svc: MarketRisk
) -> RiskValidationOut:
    now = datetime.now(UTC)
    q_override = (
        OptionQuote(
            occ_symbol=body.occ_symbol.strip().upper(),
            streamer_symbol=None,
            bid=body.quote_override.bid,
            ask=body.quote_override.ask,
            last=body.quote_override.last,
            quote_ts=now - timedelta(seconds=body.quote_override.age_seconds),
            source="preview_input",
        )
        if body.quote_override is not None
        else None
    )
    dec = await svc.validate_order(
        user,
        occ_symbol=body.occ_symbol,
        action=body.action,
        order_type=body.order_type,
        quantity=body.quantity,
        limit_price=body.limit_price,
        planned_stop_loss_pct=body.planned_stop_loss_pct,
        leg_count=body.leg_count,
        use_margin=body.use_margin,
        quote_override=q_override,
        now_override=now,
    )
    return _risk_out(dec)


# --------------------------------------------------- M5 OMS, Positions & Paper


def _order_out(o: OptionsOrder, *, idempotent_replay: bool = False) -> OptionsOrderOut:
    return OptionsOrderOut(
        id=o.id,
        trading_mode=o.trading_mode,
        client_order_id=o.client_order_id,
        broker_order_id=o.broker_order_id,
        occ_symbol=o.occ_symbol,
        underlying_symbol=o.underlying_symbol,
        option_right=o.option_right,
        strike=o.strike,
        expiration_date=o.expiration_date,
        multiplier=o.multiplier,
        action=o.action,
        order_type=o.order_type,
        time_in_force=o.time_in_force,
        quantity=o.quantity,
        filled_quantity=o.filled_quantity,
        limit_price=o.limit_price,
        avg_fill_price=o.avg_fill_price,
        estimated_fees=o.estimated_fees,
        realized_fees=o.realized_fees,
        status=o.status,
        rejection_reason=o.rejection_reason,
        profit_target_pct=o.profit_target_pct,
        stop_threshold_pct=o.stop_threshold_pct,
        underlying_invalidation_price=o.underlying_invalidation_price,
        max_hold_minutes=o.max_hold_minutes,
        submitted_at=o.submitted_at,
        completed_at=o.completed_at,
        created_at=o.created_at,
        updated_at=o.updated_at,
        idempotent_replay=idempotent_replay,
    )


def _pos_out(p: OptionsPosition) -> OptionsPositionOut:
    return OptionsPositionOut(
        id=p.id,
        trading_mode=p.trading_mode,
        occ_symbol=p.occ_symbol,
        underlying_symbol=p.underlying_symbol,
        option_right=p.option_right,
        strike=p.strike,
        expiration_date=p.expiration_date,
        multiplier=p.multiplier,
        status=p.status,
        quantity=p.quantity,
        initial_quantity=p.initial_quantity,
        avg_entry_price=p.avg_entry_price,
        current_bid=p.current_bid,
        current_ask=p.current_ask,
        current_mark=p.current_mark,
        entry_fees=p.entry_fees,
        exit_fees=p.exit_fees,
        realized_pnl=p.realized_pnl,
        unrealized_pnl=p.unrealized_pnl,
        profit_target_pct=p.profit_target_pct,
        stop_threshold_pct=p.stop_threshold_pct,
        underlying_invalidation_price=p.underlying_invalidation_price,
        max_hold_minutes=p.max_hold_minutes,
        opened_at=p.opened_at,
        closed_at=p.closed_at,
        close_reason=p.close_reason,
    )


def _paper_out(s: PaperAccountSummary) -> PaperAccountOut:
    a = s.account
    return PaperAccountOut(
        id=a.id,
        starting_capital=a.starting_capital,
        cash_balance=a.cash_balance,
        settled_cash=a.settled_cash,
        unsettled_proceeds=a.unsettled_proceeds,
        reserved_cash=s.reserved_cash,
        available_settled_cash=s.available_settled_cash,
        total_equity=s.total_equity,
        unrealized_pnl=s.unrealized_pnl,
        realized_pnl_today=s.realized_pnl_today,
        realized_pnl_total=a.realized_pnl_total,
        total_fees_paid=a.total_fees_paid,
        slippage_bps=a.slippage_bps,
        open_positions_count=s.open_positions_count,
        working_orders_count=s.working_orders_count,
        trades_today=s.trades_today,
        reset_count=a.reset_count,
        last_settlement_date=a.last_settlement_date,
    )


@router.post("/orders/preview", response_model=OrderPreviewOut)
async def preview_options_order(
    body: OrderPreviewRequest, user: VerifiedUser, oms: OrderMgr, limiter: Limiter
) -> OrderPreviewOut:
    await enforce_limit(limiter, OPTIONS_ORDER_WRITE_USER, str(user.id))
    out = await oms.preview_order(
        user,
        occ_symbol=body.occ_symbol,
        action=body.action,
        order_type=body.order_type,
        time_in_force=body.time_in_force,
        quantity=body.quantity,
        limit_price=body.limit_price,
        leg_count=body.leg_count,
        use_margin=body.use_margin,
        auto_exercise=body.auto_exercise,
        planned_stop_loss_pct=body.planned_stop_loss_pct,
    )
    return OrderPreviewOut(
        trading_mode=out.trading_mode,
        occ_symbol=out.occ_symbol,
        underlying_symbol=out.underlying_symbol,
        option_right=out.option_right,
        strike=out.strike,
        expiration_date=out.expiration_date,
        days_to_expiration=out.days_to_expiration,
        action=out.action,
        quantity=out.quantity,
        limit_price=out.limit_price,
        bid=out.quote.bid if out.quote else None,
        ask=out.quote.ask if out.quote else None,
        risk_validation=_risk_out(out.decision),
        preview_token=out.preview_token,
        preview_expires_at=out.preview_expires_at,
    )


@router.post("/orders", response_model=OptionsOrderOut, status_code=status.HTTP_201_CREATED)
async def submit_options_order(
    body: OrderSubmitRequest, user: VerifiedUser, oms: OrderMgr, limiter: Limiter
) -> OptionsOrderOut:
    await enforce_limit(limiter, OPTIONS_ORDER_WRITE_USER, str(user.id))
    order, replay = await oms.submit_order(
        user,
        occ_symbol=body.occ_symbol,
        action=body.action,
        order_type=body.order_type,
        time_in_force=body.time_in_force,
        quantity=body.quantity,
        limit_price=body.limit_price,
        idempotency_key=body.idempotency_key,
        preview_token=body.preview_token,
        confirmed=body.confirmed,
        profit_target_pct=body.profit_target_pct,
        stop_threshold_pct=body.stop_threshold_pct,
        underlying_invalidation_price=body.underlying_invalidation_price,
        max_hold_minutes=body.max_hold_minutes,
    )
    return _order_out(order, idempotent_replay=replay)


@router.get("/orders", response_model=list[OptionsOrderOut])
async def list_options_orders(
    user: VerifiedUser,
    oms: OrderMgr,
    limit: int = Query(default=100, ge=1, le=250),
    status_filter: str | None = Query(default=None),
) -> list[OptionsOrderOut]:
    rows = await oms.list_orders(user, limit=limit, status_filter=status_filter)
    return [_order_out(r) for r in rows]


@router.get("/orders/{order_id}/events", response_model=OrderDetailOut)
async def get_options_order_events(
    order_id: uuid.UUID, user: VerifiedUser, oms: OrderMgr
) -> OrderDetailOut:
    order, events, fills = await oms.get_order_events(user, order_id)
    return OrderDetailOut(
        order=_order_out(order),
        events=[
            OptionsOrderEventOut(
                id=e.id,
                from_status=e.from_status,
                to_status=e.to_status,
                event_type=e.event_type,
                message=e.message,
                payload=e.payload,
                created_at=e.created_at,
            )
            for e in events
        ],
        fills=[
            OptionsFillOut(
                id=f.id,
                trading_mode=f.trading_mode,
                broker_fill_id=f.broker_fill_id,
                occ_symbol=f.occ_symbol,
                action=f.action,
                quantity=f.quantity,
                fill_price=f.fill_price,
                commission=f.commission,
                regulatory_fees=f.regulatory_fees,
                slippage=f.slippage,
                filled_at=f.filled_at,
            )
            for f in fills
        ],
    )


@router.put("/orders/{order_id}", response_model=OptionsOrderOut)
async def modify_options_order(
    order_id: uuid.UUID,
    body: OrderModifyRequest,
    user: VerifiedUser,
    oms: OrderMgr,
    limiter: Limiter,
) -> OptionsOrderOut:
    await enforce_limit(limiter, OPTIONS_ORDER_WRITE_USER, str(user.id))
    return _order_out(await oms.modify_order(user, order_id, new_limit_price=body.limit_price))


@router.delete("/orders/{order_id}", response_model=OptionsOrderOut)
async def cancel_options_order(
    order_id: uuid.UUID, user: VerifiedUser, oms: OrderMgr, limiter: Limiter
) -> OptionsOrderOut:
    await enforce_limit(limiter, OPTIONS_ORDER_WRITE_USER, str(user.id))
    return _order_out(await oms.cancel_order(user, order_id))


@router.post("/orders/reconcile", response_model=ReconciliationReportOut)
async def reconcile_options_orders_and_positions(
    user: VerifiedUser, oms: OrderMgr, limiter: Limiter, redis: OptionsRedisDep
) -> ReconciliationReportOut:
    await enforce_limit(limiter, OPTIONS_BROKER_READ_USER, str(user.id))
    rep = await oms.reconcile_with_broker(user)
    prev = await read_options_reconcile_status_from_redis(redis)
    last_ev = (
        datetime.fromisoformat(str(prev["last_account_event_at"]))
        if prev and prev.get("last_account_event_at")
        else None
    )
    await publish_options_reconcile_status_to_redis(
        redis,
        account_streamer_up=bool(prev.get("account_streamer_up")) if prev else False,
        subscribed_accounts=list(prev.get("subscribed_accounts") or []) if prev else [],
        last_account_event_at=last_ev,
        last_reconciled_at=rep.checked_at,
        orders_checked=rep.orders_checked,
        unknown_orders_resolved=rep.unknown_orders_resolved,
        orders_updated=rep.orders_updated,
        unresolved_unknown_count=len(rep.unresolved_unknown_order_ids),
        positions_matched=rep.positions_matched,
        position_discrepancies_count=len(rep.position_discrepancies),
    )
    return ReconciliationReportOut(
        checked_at=rep.checked_at,
        orders_checked=rep.orders_checked,
        unknown_orders_resolved=rep.unknown_orders_resolved,
        orders_updated=rep.orders_updated,
        unresolved_unknown_order_ids=list(rep.unresolved_unknown_order_ids),
        positions_matched=rep.positions_matched,
        position_discrepancies=[
            PositionDiscrepancyOut(
                occ_symbol=d.occ_symbol,
                discrepancy_type=d.discrepancy_type,
                local_quantity=d.local_quantity,
                broker_quantity=d.broker_quantity,
                detail=d.detail,
            )
            for d in rep.position_discrepancies
        ],
    )


@router.get("/positions", response_model=list[OptionsPositionOut])
async def list_options_positions(
    user: VerifiedUser,
    oms: OrderMgr,
    include_closed: bool = Query(default=False),
) -> list[OptionsPositionOut]:
    rows = await oms.list_positions(user, include_closed=include_closed)
    return [_pos_out(p) for p in rows]


@router.post("/positions/{position_id}/close", response_model=OptionsOrderOut)
async def close_options_position(
    position_id: uuid.UUID,
    body: PositionCloseRequest,
    user: VerifiedUser,
    oms: OrderMgr,
    limiter: Limiter,
) -> OptionsOrderOut:
    await enforce_limit(limiter, OPTIONS_ORDER_WRITE_USER, str(user.id))
    order = await oms.close_position(
        user, position_id, limit_price=body.limit_price, quantity=body.quantity
    )
    return _order_out(order)


@router.post("/positions/close-all", response_model=list[OptionsOrderOut])
async def close_all_options_positions(
    user: VerifiedUser, oms: OrderMgr, limiter: Limiter
) -> list[OptionsOrderOut]:
    await enforce_limit(limiter, OPTIONS_ORDER_WRITE_USER, str(user.id))
    orders = await oms.close_all_positions(user)
    return [_order_out(o) for o in orders]


@router.get("/trades", response_model=list[OptionsTradeOut])
async def list_options_trades(
    user: VerifiedUser,
    oms: OrderMgr,
    limit: int = Query(default=100, ge=1, le=500),
) -> list[OptionsTradeOut]:
    rows = await oms.list_trades(user, limit=limit)
    return [
        OptionsTradeOut(
            id=t.id,
            trading_mode=t.trading_mode,
            position_id=t.position_id,
            occ_symbol=t.occ_symbol,
            underlying_symbol=t.underlying_symbol,
            option_right=t.option_right,
            strike=t.strike,
            expiration_date=t.expiration_date,
            multiplier=t.multiplier,
            quantity=t.quantity,
            entry_price=t.entry_price,
            exit_price=t.exit_price,
            gross_pnl=t.gross_pnl,
            total_fees=t.total_fees,
            net_pnl=t.net_pnl,
            return_pct=t.return_pct,
            opened_at=t.opened_at,
            closed_at=t.closed_at,
            exit_reason=t.exit_reason,
        )
        for t in rows
    ]


@router.get("/risk/events", response_model=list[OptionsRiskEventOut])
async def list_options_risk_events(
    user: VerifiedUser,
    oms: OrderMgr,
    limit: int = Query(default=50, ge=1, le=200),
) -> list[OptionsRiskEventOut]:
    rows = await oms.list_risk_events(user, limit=limit)
    return [
        OptionsRiskEventOut(
            id=e.id,
            trading_mode=e.trading_mode,
            order_id=e.order_id,
            occ_symbol=e.occ_symbol,
            action=e.action,
            approved=e.approved,
            halt=e.halt,
            estimated_debit=e.estimated_debit,
            estimated_fees=e.estimated_fees,
            max_possible_loss=e.max_possible_loss,
            failed_checks=[str(c) for c in (e.failed_checks or [])],
            created_at=e.created_at,
        )
        for e in rows
    ]


@router.get("/paper/account", response_model=PaperAccountOut)
async def get_options_paper_account(user: VerifiedUser, oms: OrderMgr) -> PaperAccountOut:
    return _paper_out(await oms.paper_account_summary(user))


@router.post("/paper/reset", response_model=PaperAccountOut)
async def reset_options_paper_account(
    body: PaperResetRequest, user: VerifiedUser, oms: OrderMgr, limiter: Limiter
) -> PaperAccountOut:
    await enforce_limit(limiter, OPTIONS_CONFIG_WRITE_USER, str(user.id))
    return _paper_out(
        await oms.reset_paper_account(
            user, starting_capital=body.starting_capital, slippage_bps=body.slippage_bps
        )
    )


# --------------------------------------------------- M6 Strategy Engine


def _strategy_out(v: StrategyView) -> OptionsStrategyOut:
    s = v.strategy
    ver = v.active_version_row
    m = v.metrics
    return OptionsStrategyOut(
        id=s.id,
        name=s.name,
        strategy_kind=s.strategy_kind,
        description=s.description,
        timeframe=s.timeframe,
        enabled_paper=s.enabled_paper,
        enabled_live=s.enabled_live,
        is_experimental=s.is_experimental,
        active_version=s.active_version,
        underlyings=[str(u) for u in (s.underlyings or [])],
        risk_overrides=dict(s.risk_overrides or {}),
        parameters=dict(ver.parameters or {}),
        entry_rules=dict(ver.entry_rules or {}),
        exit_rules=dict(ver.exit_rules or {}),
        backtest_config=dict(ver.backtest_config or {}),
        metrics=StrategyMetricsOut(
            signals_count=m.signals_count,
            trades_count=m.trades_count,
            win_rate=m.win_rate,
            net_pnl=m.net_pnl,
            profit_factor=m.profit_factor,
            avg_return_pct=m.avg_return_pct,
        ),
        created_at=s.created_at,
        updated_at=s.updated_at,
    )


@router.get("/strategies", response_model=list[OptionsStrategyOut])
async def list_options_strategies(user: VerifiedUser, svc: StrategySvc) -> list[OptionsStrategyOut]:
    rows = await svc.list_strategies(user)
    return [_strategy_out(r) for r in rows]


@router.post("/strategies", response_model=OptionsStrategyOut, status_code=status.HTTP_201_CREATED)
async def create_options_strategy(
    body: StrategyCreateRequest, user: VerifiedUser, svc: StrategySvc, limiter: Limiter
) -> OptionsStrategyOut:
    await enforce_limit(limiter, OPTIONS_CONFIG_WRITE_USER, str(user.id))
    view = await svc.create_strategy(
        user,
        name=body.name,
        strategy_kind=body.strategy_kind,
        description=body.description,
        timeframe=body.timeframe,
        underlyings=body.underlyings,
        parameters=body.parameters,
        entry_rules=body.entry_rules,
        exit_rules=body.exit_rules,
        risk_overrides=body.risk_overrides,
        backtest_config=body.backtest_config,
        is_experimental=True,
    )
    return _strategy_out(view)


@router.put("/strategies/{strategy_id}", response_model=OptionsStrategyOut)
async def update_options_strategy(
    strategy_id: uuid.UUID,
    body: StrategyUpdateRequest,
    user: VerifiedUser,
    svc: StrategySvc,
    limiter: Limiter,
) -> OptionsStrategyOut:
    await enforce_limit(limiter, OPTIONS_CONFIG_WRITE_USER, str(user.id))
    view = await svc.update_strategy(
        user,
        strategy_id,
        name=body.name,
        description=body.description,
        timeframe=body.timeframe,
        underlyings=body.underlyings,
        risk_overrides=body.risk_overrides,
        parameters=body.parameters,
        entry_rules=body.entry_rules,
        exit_rules=body.exit_rules,
        backtest_config=body.backtest_config,
        notes=body.notes,
    )
    return _strategy_out(view)


@router.post(
    "/strategies/{strategy_id}/clone",
    response_model=OptionsStrategyOut,
    status_code=status.HTTP_201_CREATED,
)
async def clone_options_strategy(
    strategy_id: uuid.UUID,
    body: StrategyCloneRequest,
    user: VerifiedUser,
    svc: StrategySvc,
    limiter: Limiter,
) -> OptionsStrategyOut:
    await enforce_limit(limiter, OPTIONS_CONFIG_WRITE_USER, str(user.id))
    return _strategy_out(await svc.clone_strategy(user, strategy_id, new_name=body.new_name))


@router.post("/strategies/{strategy_id}/enable", response_model=OptionsStrategyOut)
async def enable_options_strategy(
    strategy_id: uuid.UUID,
    body: StrategyToggleRequest,
    user: VerifiedUser,
    svc: StrategySvc,
    limiter: Limiter,
) -> OptionsStrategyOut:
    await enforce_limit(limiter, OPTIONS_CONFIG_WRITE_USER, str(user.id))
    return _strategy_out(
        await svc.set_enabled(
            user,
            strategy_id,
            mode=body.mode,
            enabled=True,
            confirmed_live=body.confirmed_live,
        )
    )


@router.post("/strategies/{strategy_id}/disable", response_model=OptionsStrategyOut)
async def disable_options_strategy(
    strategy_id: uuid.UUID,
    body: StrategyToggleRequest,
    user: VerifiedUser,
    svc: StrategySvc,
    limiter: Limiter,
) -> OptionsStrategyOut:
    await enforce_limit(limiter, OPTIONS_CONFIG_WRITE_USER, str(user.id))
    return _strategy_out(await svc.set_enabled(user, strategy_id, mode=body.mode, enabled=False))


@router.post("/strategies/{strategy_id}/promote", response_model=OptionsStrategyOut)
async def promote_options_strategy_from_experimental(
    strategy_id: uuid.UUID,
    user: VerifiedUser,
    svc: StrategySvc,
    limiter: Limiter,
) -> OptionsStrategyOut:
    await enforce_limit(limiter, OPTIONS_CONFIG_WRITE_USER, str(user.id))
    return _strategy_out(await svc.promote_from_experimental(user, strategy_id))


@router.post("/strategies/{strategy_id}/promote-paper", response_model=OptionsStrategyOut)
async def promote_tournament_variant_to_paper_strategy(
    strategy_id: uuid.UUID,
    body: PromoteTournamentVariantRequest,
    user: VerifiedUser,
    svc: StrategySvc,
    limiter: Limiter,
) -> OptionsStrategyOut:
    await enforce_limit(limiter, OPTIONS_CONFIG_WRITE_USER, str(user.id))
    view = await svc.promote_tournament_variant_to_paper(
        user,
        strategy_id,
        variant_label=body.variant_label,
        parameters=body.parameters,
        exit_rules=body.exit_rules,
        underlyings=body.underlyings,
    )
    return _strategy_out(view)


@router.get("/strategies/{strategy_id}/versions", response_model=list[OptionsStrategyVersionOut])
async def list_options_strategy_versions(
    strategy_id: uuid.UUID, user: VerifiedUser, svc: StrategySvc
) -> list[OptionsStrategyVersionOut]:
    rows = await svc.list_versions(user, strategy_id)
    return [
        OptionsStrategyVersionOut(
            id=v.id,
            strategy_id=v.strategy_id,
            version=v.version,
            parameters=v.parameters,
            entry_rules=v.entry_rules,
            exit_rules=v.exit_rules,
            backtest_config=v.backtest_config,
            notes=v.notes,
            created_at=v.created_at,
        )
        for v in rows
    ]


@router.post("/strategies/{strategy_id}/evaluate", response_model=list[OptionsSignalOut])
async def evaluate_options_strategy(
    strategy_id: uuid.UUID, user: VerifiedUser, svc: StrategySvc, limiter: Limiter
) -> list[OptionsSignalOut]:
    await enforce_limit(limiter, OPTIONS_BROKER_READ_USER, str(user.id))
    sigs = await svc.evaluate_strategy_now(user, strategy_id, persist_signals=True)
    return [
        OptionsSignalOut(
            id=s.id,
            strategy_id=s.strategy_id,
            strategy_version=s.strategy_version,
            underlying_symbol=s.underlying_symbol,
            direction=s.direction,
            occ_symbol=s.occ_symbol,
            signal_quality=s.signal_quality,
            underlying_price=s.underlying_price,
            rationale=s.rationale,
            created_at=s.created_at,
        )
        for s in sigs
    ]


@router.get("/signals", response_model=list[OptionsSignalOut])
async def list_options_signals(
    user: VerifiedUser,
    svc: StrategySvc,
    limit: int = Query(default=50, ge=1, le=200),
) -> list[OptionsSignalOut]:
    sigs = await svc.list_signals(user, limit=limit)
    return [
        OptionsSignalOut(
            id=s.id,
            strategy_id=s.strategy_id,
            strategy_version=s.strategy_version,
            underlying_symbol=s.underlying_symbol,
            direction=s.direction,
            occ_symbol=s.occ_symbol,
            signal_quality=s.signal_quality,
            underlying_price=s.underlying_price,
            rationale=s.rationale,
            created_at=s.created_at,
        )
        for s in sigs
    ]


@router.get("/signals/diagnostics", response_model=OptionsSignalDiagnosticsOut)
async def get_options_signal_diagnostics(
    user: VerifiedUser,
    svc: StrategySvc,
    limit: int = Query(default=200, ge=1, le=500),
) -> OptionsSignalDiagnosticsOut:
    summary = await svc.summarize_signal_diagnostics(user, limit=limit)
    return OptionsSignalDiagnosticsOut(**summary)


# --------------------------------------------------- M7 Backtesting, Journal & Performance


def _backtest_out(
    run: OptionsBacktestRun, res: OptionsBacktestResult | None, *, include_ledger: bool = True
) -> BacktestRunOut:
    return BacktestRunOut(
        id=run.id,
        strategy_id=run.strategy_id,
        strategy_version=run.strategy_version,
        strategy_kind=run.strategy_kind,
        underlyings=[str(u) for u in (run.underlyings or [])],
        start_date=run.start_date,
        end_date=run.end_date,
        min_dte=run.min_dte,
        max_dte=run.max_dte,
        starting_capital=run.starting_capital,
        slippage_bps=run.slippage_bps,
        data_quality=run.data_quality,
        is_approximation=run.is_approximation,
        data_quality_notice=run.data_quality_notice,
        status=run.status,
        trades_count=res.trades_count if res else 0,
        win_rate=res.win_rate if res else None,
        avg_return_pct=res.avg_return_pct if res else None,
        avg_win=res.avg_win if res else None,
        avg_loss=res.avg_loss if res else None,
        profit_factor=res.profit_factor if res else None,
        max_drawdown_pct=res.max_drawdown_pct if res else Decimal(0),
        expectancy=res.expectancy if res else None,
        sharpe_ratio=res.sharpe_ratio if res else None,
        total_fees=res.total_fees if res else Decimal(0),
        total_slippage=res.total_slippage if res else Decimal(0),
        net_pnl=res.net_pnl if res else Decimal(0),
        ending_equity=res.ending_equity if res else run.starting_capital,
        equity_curve=list(res.equity_curve or []) if (res and include_ledger) else [],
        trades_ledger=list(res.trades_ledger or []) if (res and include_ledger) else [],
        created_at=run.created_at,
    )


@router.post("/backtests", response_model=BacktestRunOut, status_code=status.HTTP_201_CREATED)
async def create_options_backtest(
    body: BacktestCreateRequest,
    user: VerifiedUser,
    svc: BacktestSvc,
    limiter: Limiter,
) -> BacktestRunOut:
    await enforce_limit(limiter, OPTIONS_CONFIG_WRITE_USER, str(user.id))
    run, res = await svc.create_and_run_backtest(
        user,
        strategy_id=body.strategy_id,
        strategy_kind=body.strategy_kind,
        strategy_version=body.strategy_version,
        underlyings=body.underlyings,
        start_date=body.start_date,
        end_date=body.end_date,
        min_dte=body.min_dte,
        max_dte=body.max_dte,
        starting_capital=body.starting_capital,
        max_premium_per_trade=body.max_premium_per_trade,
        slippage_bps=body.slippage_bps,
        refresh_live_bars=body.refresh_live_bars,
    )
    return _backtest_out(run, res, include_ledger=True)


@router.post("/backtests/tournament", response_model=WalkForwardTournamentOut)
async def run_options_walk_forward_tournament(
    body: WalkForwardTournamentRequest,
    user: VerifiedUser,
    svc: BacktestSvc,
    limiter: Limiter,
) -> WalkForwardTournamentOut:
    await enforce_limit(limiter, OPTIONS_CONFIG_WRITE_USER, str(user.id))
    summary, strat_map, winner_run_id = await svc.run_tournament(
        user,
        strategy_kinds=body.strategy_kinds,
        underlyings=body.underlyings,
        start_date=body.start_date,
        end_date=body.end_date,
        min_dte=body.min_dte,
        max_dte=body.max_dte,
        starting_capital=body.starting_capital,
        max_premium_per_trade=body.max_premium_per_trade,
        slippage_bps=body.slippage_bps,
        train_ratio=body.train_ratio,
        purge_bars=body.purge_bars,
        persist_winner_run=body.persist_winner_run,
        refresh_live_bars=body.refresh_live_bars,
    )
    return WalkForwardTournamentOut(
        data_quality=summary.data_quality,
        is_approximation=summary.is_approximation,
        data_quality_notice=summary.data_quality_notice,
        underlyings=summary.underlyings,
        train_bar_count=summary.train_bar_count,
        oos_bar_count=summary.oos_bar_count,
        purge_bars=summary.purge_bars,
        train_start_ts=summary.train_start_ts,
        train_end_ts=summary.train_end_ts,
        oos_start_ts=summary.oos_start_ts,
        oos_end_ts=summary.oos_end_ts,
        candidates_evaluated=summary.candidates_evaluated,
        persisted_winner_run_id=winner_run_id,
        entries=[
            TournamentEntryOut(
                rank=e.rank,
                strategy_id=strat_map.get(e.strategy_kind),
                strategy_kind=e.strategy_kind,
                variant_label=e.variant_label,
                parameters=e.parameters,
                exit_rules=e.exit_rules,
                tournament_score=e.tournament_score,
                data_quality=e.data_quality,
                is_approximation=e.is_approximation,
                train_trades=e.train_trades,
                train_net_pnl=e.train_net_pnl,
                train_expectancy=e.train_expectancy,
                train_win_rate=e.train_win_rate,
                oos_trades=e.oos_trades,
                oos_net_pnl=e.oos_net_pnl,
                oos_expectancy=e.oos_expectancy,
                oos_win_rate=e.oos_win_rate,
                oos_profit_factor=e.oos_profit_factor,
                oos_max_drawdown_pct=e.oos_max_drawdown_pct,
                oos_total_fees=e.oos_total_fees,
                oos_fee_drag_pct=e.oos_fee_drag_pct,
            )
            for e in summary.entries
        ],
    )


@router.get("/backtests", response_model=list[BacktestRunOut])
async def list_options_backtests(
    user: VerifiedUser,
    svc: BacktestSvc,
    limit: int = Query(default=30, ge=1, le=100),
) -> list[BacktestRunOut]:
    rows = await svc.list_backtests(user, limit=limit)
    return [_backtest_out(run, res, include_ledger=False) for run, res in rows]


@router.get("/backtests/quote-coverage", response_model=list[QuoteArchiveCoverageOut])
async def get_options_backtest_quote_coverage(
    _user: VerifiedUser,
    svc: BacktestSvc,
) -> list[QuoteArchiveCoverageOut]:
    rows = await svc.list_quote_coverage()
    return [
        QuoteArchiveCoverageOut(
            underlying_symbol=r.underlying_symbol,
            distinct_contracts=r.distinct_contracts,
            quote_rows=r.quote_rows,
            min_ts=r.min_ts,
            max_ts=r.max_ts,
        )
        for r in rows
    ]


@router.post(
    "/backtests/import-quotes",
    response_model=HistoricalQuoteImportOut,
    status_code=status.HTTP_201_CREATED,
)
async def import_options_backtest_quotes(
    body: HistoricalQuoteImportRequest,
    user: VerifiedUser,
    svc: BacktestSvc,
    limiter: Limiter,
) -> HistoricalQuoteImportOut:
    await enforce_limit(limiter, OPTIONS_CONFIG_WRITE_USER, str(user.id))
    summary = await svc.import_quotes(
        user,
        fmt=body.format,
        payload=body.payload,
        source=body.source,
        derive_underlying_bars=body.derive_underlying_bars,
    )
    return HistoricalQuoteImportOut(
        contracts_upserted=summary.contracts_upserted,
        quotes_upserted=summary.quotes_upserted,
        bars_derived=summary.bars_derived,
        skipped_invalid_rows=summary.skipped_invalid_rows,
        underlyings=summary.underlyings,
        min_ts=summary.min_ts,
        max_ts=summary.max_ts,
        rejection_reasons=summary.rejection_reasons,
    )


@router.get("/backtests/{run_id}", response_model=BacktestRunOut)
async def get_options_backtest(
    run_id: uuid.UUID, user: VerifiedUser, svc: BacktestSvc
) -> BacktestRunOut:
    run, res = await svc.get_backtest(user, run_id)
    return _backtest_out(run, res, include_ledger=True)


@router.get("/backtests/{run_id}/export")
async def export_options_backtest(
    run_id: uuid.UUID,
    user: VerifiedUser,
    svc: BacktestSvc,
    fmt: Literal["json", "csv"] = Query(default="json"),
) -> Response:
    content, media_type = await svc.export_backtest(user, run_id, fmt=fmt)
    ext = "csv" if fmt == "csv" else "json"
    return Response(
        content=content,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="options-backtest-{run_id}.{ext}"'},
    )


@router.get("/journal", response_model=list[JournalEntryOut])
async def list_options_journal(
    user: VerifiedUser,
    svc: JournalSvc,
    limit: int = Query(default=100, ge=1, le=300),
) -> list[JournalEntryOut]:
    rows = await svc.list_journal_entries(user, limit=limit)
    return [
        JournalEntryOut(
            id=r.id,
            trade_id=r.trade_id,
            position_id=r.position_id,
            occ_symbol=r.occ_symbol,
            setup_tag=r.setup_tag,
            emotion_tag=r.emotion_tag,
            rating=r.rating,
            notes=r.notes,
            lessons_learned=r.lessons_learned,
            adhered_to_plan=r.adhered_to_plan,
            created_at=r.created_at,
            updated_at=r.updated_at,
        )
        for r in rows
    ]


@router.post("/journal", response_model=JournalEntryOut, status_code=status.HTTP_201_CREATED)
async def create_options_journal_entry(
    body: JournalEntryCreateRequest,
    user: VerifiedUser,
    svc: JournalSvc,
    limiter: Limiter,
) -> JournalEntryOut:
    await enforce_limit(limiter, OPTIONS_CONFIG_WRITE_USER, str(user.id))
    r = await svc.create_journal_entry(
        user,
        trade_id=body.trade_id,
        position_id=body.position_id,
        occ_symbol=body.occ_symbol,
        setup_tag=body.setup_tag,
        emotion_tag=body.emotion_tag,
        rating=body.rating,
        notes=body.notes,
        lessons_learned=body.lessons_learned,
        adhered_to_plan=body.adhered_to_plan,
    )
    return JournalEntryOut(
        id=r.id,
        trade_id=r.trade_id,
        position_id=r.position_id,
        occ_symbol=r.occ_symbol,
        setup_tag=r.setup_tag,
        emotion_tag=r.emotion_tag,
        rating=r.rating,
        notes=r.notes,
        lessons_learned=r.lessons_learned,
        adhered_to_plan=r.adhered_to_plan,
        created_at=r.created_at,
        updated_at=r.updated_at,
    )


@router.delete("/journal/{entry_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_options_journal_entry(
    entry_id: uuid.UUID, user: VerifiedUser, svc: JournalSvc, limiter: Limiter
) -> None:
    await enforce_limit(limiter, OPTIONS_CONFIG_WRITE_USER, str(user.id))
    await svc.delete_journal_entry(user, entry_id)


def _perf_snapshot_out(s: OptionsPerformanceSnapshot) -> PerformanceSnapshotOut:
    return PerformanceSnapshotOut(
        id=s.id,
        trading_mode=s.trading_mode,
        snapshot_date=s.snapshot_date,
        equity=s.equity,
        cash_balance=s.cash_balance,
        realized_pnl_day=s.realized_pnl_day,
        unrealized_pnl=s.unrealized_pnl,
        fees_day=s.fees_day,
        trades_count=s.trades_count,
        win_rate=s.win_rate,
        profit_factor=s.profit_factor,
        max_drawdown_pct=s.max_drawdown_pct,
        created_at=s.created_at,
    )


@router.get("/performance", response_model=OptionsPerformanceOut)
async def get_options_performance(
    user: VerifiedUser,
    cfg: Config,
    svc: JournalSvc,
    mode: Annotated[OptionsTradingMode, Query()] = OptionsTradingMode.PAPER,
) -> OptionsPerformanceOut:
    prof = await cfg.get_default_profile(user)
    rep = await svc.build_performance_report(user, prof, mode=mode)
    return OptionsPerformanceOut(
        trading_mode=rep.trading_mode,
        starting_capital=rep.starting_capital,
        current_equity=rep.current_equity,
        net_pnl=rep.net_pnl,
        gross_pnl=rep.gross_pnl,
        total_fees=rep.total_fees,
        trades_count=rep.trades_count,
        win_rate=rep.win_rate,
        avg_return_pct=rep.avg_return_pct,
        avg_win=rep.avg_win,
        avg_loss=rep.avg_loss,
        profit_factor=rep.profit_factor,
        expectancy=rep.expectancy,
        sharpe_ratio=rep.sharpe_ratio,
        max_drawdown_pct=rep.max_drawdown_pct,
        by_underlying=rep.by_underlying,
        by_exit_reason=rep.by_exit_reason,
        equity_curve=rep.equity_curve,
        fee_drag=FeeDragAttributionOut(
            avg_fee_per_trade=rep.fee_drag.avg_fee_per_trade,
            fee_to_gross_win_pct=rep.fee_drag.fee_to_gross_win_pct,
            fee_pct_of_starting_capital=rep.fee_drag.fee_pct_of_starting_capital,
            breakeven_win_rate_after_fees_pct=rep.fee_drag.breakeven_win_rate_after_fees_pct,
        ),
        by_strategy=[StrategyPerformanceAttributionOut(**row) for row in rep.by_strategy],
        daily_snapshots=[_perf_snapshot_out(s) for s in rep.daily_snapshots],
    )


@router.post("/performance/rollup", response_model=PerformanceSnapshotOut)
async def rollup_options_performance_snapshot(
    user: VerifiedUser,
    cfg: Config,
    svc: JournalSvc,
    limiter: Limiter,
    mode: Annotated[OptionsTradingMode, Query()] = OptionsTradingMode.PAPER,
    snapshot_date: Annotated[date | None, Query()] = None,
) -> PerformanceSnapshotOut:
    await enforce_limit(limiter, OPTIONS_CONFIG_WRITE_USER, str(user.id))
    prof = await cfg.get_default_profile(user)
    snap = await svc.rollup_daily_performance_snapshot(
        user, prof, mode=mode, snapshot_date=snapshot_date
    )
    return _perf_snapshot_out(snap)


# --------------------------------------------------- M8 AI/ML Research & Grounded GenAI


def _exp_out(e: OptionsMlExperiment, model_id: uuid.UUID | None = None) -> MlExperimentOut:
    return MlExperimentOut(
        id=e.id,
        name=e.name,
        task_type=e.task_type,
        algorithm=e.algorithm,
        underlyings=[str(u) for u in (e.underlyings or [])],
        features=[str(f) for f in (e.features or [])],
        hyperparameters=dict(e.hyperparameters or {}),
        cv_splits=e.cv_splits,
        purge_bars=e.purge_bars,
        status=e.status,
        metrics_in_sample=dict(e.metrics_in_sample or {}),
        metrics_out_of_sample=dict(e.metrics_out_of_sample or {}),
        notes=e.notes,
        registered_model_id=model_id,
        created_at=e.created_at,
    )


def _model_out(m: OptionsMlModel) -> MlModelOut:
    art = m.artifact_json or {}
    return MlModelOut(
        id=m.id,
        experiment_id=m.experiment_id,
        name=m.name,
        version=m.version,
        task_type=m.task_type,
        algorithm=m.algorithm,
        features=[str(f) for f in (m.features or [])],
        feature_importances=dict(art.get("feature_importances") or {}),
        oos_accuracy=m.oos_accuracy,
        oos_brier=m.oos_brier,
        validated=m.validated,
        disclaimer=m.disclaimer,
        created_at=m.created_at,
    )


@router.get("/research/features", response_model=list[str])
async def list_options_ml_features(_user: VerifiedUser) -> list[str]:
    return list(AVAILABLE_OPTIONS_FEATURES)


@router.post(
    "/research/experiments",
    response_model=MlExperimentOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_options_ml_experiment(
    body: MlExperimentCreateRequest,
    user: VerifiedUser,
    svc: ResearchSvc,
    mr: MarketRisk,
    limiter: Limiter,
) -> MlExperimentOut:
    await enforce_limit(limiter, OPTIONS_CONFIG_WRITE_USER, str(user.id))
    if body.refresh_live_bars:
        await mr.scan_watchlist(user, refresh_live=True, collect_timeout_s=2.0)
    exp, model = await svc.create_and_train_experiment(
        user,
        name=body.name,
        task_type=body.task_type,
        algorithm=body.algorithm,
        underlyings=body.underlyings,
        features=body.features,
        hyperparameters=body.hyperparameters,
        cv_splits=body.cv_splits,
        purge_bars=body.purge_bars,
        horizon_bars=body.horizon_bars,
        register_model=body.register_model,
    )
    return _exp_out(exp, model.id if model else None)


@router.get("/research/experiments", response_model=list[MlExperimentOut])
async def list_options_ml_experiments(
    user: VerifiedUser, svc: ResearchSvc
) -> list[MlExperimentOut]:
    rows = await svc.list_experiments(user)
    return [_exp_out(r) for r in rows]


@router.get("/research/models", response_model=list[MlModelOut])
async def list_options_ml_models(user: VerifiedUser, svc: ResearchSvc) -> list[MlModelOut]:
    rows = await svc.list_models(user)
    return [_model_out(m) for m in rows]


@router.post(
    "/research/models/{model_id}/deploy",
    response_model=MlModelDeploymentOut,
    status_code=status.HTTP_201_CREATED,
)
async def deploy_options_ml_model(
    model_id: uuid.UUID,
    body: MlModelDeployRequest,
    user: VerifiedUser,
    svc: ResearchSvc,
    limiter: Limiter,
) -> MlModelDeploymentOut:
    await enforce_limit(limiter, OPTIONS_CONFIG_WRITE_USER, str(user.id))
    dep = await svc.deploy_model(
        user,
        model_id,
        target_environment=body.target_environment,
        confirmed_live_approval=body.confirmed_live_approval,
        approval_note=body.approval_note,
    )
    return MlModelDeploymentOut(
        id=dep.id,
        model_id=dep.model_id,
        target_environment=dep.target_environment,
        active=dep.active,
        approval_note=dep.approval_note,
        deployed_at=dep.deployed_at,
        deactivated_at=dep.deactivated_at,
    )


@router.get("/research/deployments", response_model=list[MlModelDeploymentOut])
async def list_options_ml_deployments(
    user: VerifiedUser, svc: ResearchSvc
) -> list[MlModelDeploymentOut]:
    rows = await svc.list_deployments(user)
    return [
        MlModelDeploymentOut(
            id=d.id,
            model_id=d.model_id,
            target_environment=d.target_environment,
            active=d.active,
            approval_note=d.approval_note,
            deployed_at=d.deployed_at,
            deactivated_at=d.deactivated_at,
        )
        for d in rows
    ]


@router.get("/research/monitoring", response_model=list[MlModelHealthOut])
async def list_options_ml_monitoring(
    user: VerifiedUser,
    svc: ResearchSvc,
    mr: MarketRisk,
    redis: OptionsRedisDep,
    refresh_live_bars: bool = Query(default=False),
) -> list[MlModelHealthOut]:
    if refresh_live_bars:
        await mr.scan_watchlist(user, refresh_live=True, collect_timeout_s=1.8)
    else:
        await hydrate_options_cache_from_redis(redis, svc.cache, include_bars=True)
    reports = await svc.evaluate_models_health(user)
    return [
        MlModelHealthOut(
            model_id=uuid.UUID(r.model_id),
            model_name=r.model_name,
            model_version=r.model_version,
            task_type=r.task_type,
            target_environment=r.target_environment,
            active=r.active,
            evaluated_at=r.evaluated_at,
            status=r.status,
            fallback_to_rules_only=r.fallback_to_rules_only,
            evaluation_samples=r.evaluation_samples,
            realized_samples=r.realized_samples,
            max_feature_psi=round(r.max_feature_psi, 4),
            prediction_psi=round(r.prediction_psi, 4),
            oos_brier_baseline=round(r.oos_brier_baseline, 4),
            realized_brier=(round(r.realized_brier, 4) if r.realized_brier is not None else None),
            brier_ceiling=round(r.brier_ceiling, 4),
            feature_psi={k: round(v, 4) for k, v in r.feature_psi.items()},
            drifted_features=list(r.drifted_features),
            reasons=list(r.reasons),
        )
        for r in reports
    ]


@router.post("/research/retrain-challenger", response_model=ChampionChallengerRetrainOut)
async def run_options_champion_challenger_retrain(
    body: ChampionChallengerRetrainRequest,
    user: VerifiedUser,
    svc: ResearchSvc,
    mr: MarketRisk,
    redis: OptionsRedisDep,
    limiter: Limiter,
) -> ChampionChallengerRetrainOut:
    await enforce_limit(limiter, OPTIONS_CONFIG_WRITE_USER, str(user.id))
    if body.refresh_live_bars:
        await mr.scan_watchlist(user, refresh_live=True, collect_timeout_s=1.8)
    else:
        await hydrate_options_cache_from_redis(redis, svc.cache, include_bars=True)
    res = await svc.run_champion_challenger_retrain(
        user,
        name=body.name,
        task_type=body.task_type,
        algorithms=body.algorithms,
        underlyings=body.underlyings,
        features=body.features,
        cv_splits=body.cv_splits,
        purge_bars=body.purge_bars,
        min_brier_improvement=body.min_brier_improvement,
        auto_deploy_paper=body.auto_deploy_paper,
    )
    return ChampionChallengerRetrainOut(
        evaluated_at=res.evaluated_at,
        task_type=res.task_type,
        underlyings=res.underlyings,
        sample_count=res.sample_count,
        champion_model_id=uuid.UUID(res.champion_model_id) if res.champion_model_id else None,
        champion_model_name=res.champion_model_name,
        champion_oos_brier=res.champion_oos_brier,
        champion_fallback_active=res.champion_fallback_active,
        winner_algorithm=res.winner_algorithm,
        winner_model_id=uuid.UUID(res.winner_model_id),
        winner_model_name=res.winner_model_name,
        winner_model_version=res.winner_model_version,
        winner_oos_brier=res.winner_oos_brier,
        winner_oos_accuracy=res.winner_oos_accuracy,
        winner_validated=res.winner_validated,
        promoted_to_paper=res.promoted_to_paper,
        promotion_reason=res.promotion_reason,
        candidates=[
            ChampionChallengerCandidateOut(
                algorithm=c.algorithm,
                experiment_id=uuid.UUID(c.experiment_id),
                oos_accuracy=c.oos_accuracy,
                oos_brier=c.oos_brier,
                validated=c.validated,
            )
            for c in res.candidates
        ],
    )


@router.post("/genai/query", response_model=GenAiQueryOut)
async def query_options_genai(
    body: GenAiQueryRequest, user: VerifiedUser, svc: ResearchSvc, limiter: Limiter
) -> GenAiQueryOut:
    await enforce_limit(limiter, OPTIONS_BROKER_READ_USER, str(user.id))
    out = await svc.query_genai(user, report_type=body.report_type, prompt=body.prompt)
    return GenAiQueryOut(
        report_type=out.report_type,
        answer=out.answer,
        citations=out.citations,
        risk_warnings=out.risk_warnings,
        order_authority=out.order_authority,
    )


# --------------------------------------------------- M9 Live Execution Gate & Health


@router.get("/readiness", response_model=OptionsLiveReadinessOut)
async def get_options_live_readiness(
    user: VerifiedUser,
    db: DbSession,
    cfg: Config,
    settings: SettingsDep,
    redis: OptionsRedisDep,
) -> OptionsLiveReadinessOut:
    prof = await cfg.get_default_profile(user)
    rep = await evaluate_options_live_readiness(
        db,
        user,
        prof,
        server_live_enabled=settings.options_live_trading_enabled,
        redis=redis,
    )
    return OptionsLiveReadinessOut(
        evaluated_at=rep.evaluated_at,
        ready_for_live=rep.ready_for_live,
        soak_ready=rep.soak_ready,
        passed_count=rep.passed_count,
        total_count=rep.total_count,
        min_required_paper_trades=rep.min_required_paper_trades,
        completed_paper_trades=rep.completed_paper_trades,
        paper_net_pnl=rep.paper_net_pnl,
        paper_net_expectancy=rep.paper_net_expectancy,
        paper_profit_factor=rep.paper_profit_factor,
        paper_fee_drag_pct=rep.paper_fee_drag_pct,
        worst_daily_paper_pnl=rep.worst_daily_paper_pnl,
        max_daily_loss_limit=rep.max_daily_loss_limit,
        gates=[
            ReadinessGateOut(
                name=g.name,
                label=g.label,
                category=g.category,
                passed=g.passed,
                current_value=g.current_value,
                required_value=g.required_value,
                detail=g.detail,
            )
            for g in rep.gates
        ],
        blocking_reasons=list(rep.blocking_reasons),
        summary_note=rep.summary_note,
    )


@router.get("/readiness/digests", response_model=list[OptionsDailyDigestOut])
async def get_options_daily_digests(
    user: VerifiedUser,
    limit: int = Query(default=14, ge=1, le=14),
) -> list[OptionsDailyDigestOut]:
    return [OptionsDailyDigestOut(**d) for d in list_daily_digests(user, limit=limit)]


@router.post("/readiness/digest", response_model=OptionsDailyDigestOut)
async def generate_options_daily_digest(
    body: OptionsDailyDigestRequest,
    user: VerifiedUser,
    db: DbSession,
    settings: SettingsDep,
    redis: OptionsRedisDep,
    mailer: Mailer,
    limiter: Limiter,
) -> OptionsDailyDigestOut:
    await enforce_limit(limiter, OPTIONS_CONFIG_WRITE_USER, str(user.id))
    digest = await run_options_post_close_digest(
        db,
        user,
        settings,
        redis=redis,
        email_sender=mailer,
        session_date=body.session_date,
        send_email=body.send_email,
        force=body.force,
    )
    return OptionsDailyDigestOut(**digest)


@router.post("/brokers/{account_id}/enable-live", response_model=BrokerageAccountOut)
async def enable_live_options_account(
    account_id: uuid.UUID,
    body: EnableLiveOptionsRequest,
    user: VerifiedUser,
    brokerage: Brokerage,
    settings: SettingsDep,
    redis: OptionsRedisDep,
    limiter: Limiter,
) -> BrokerageAccountOut:
    await enforce_limit(limiter, OPTIONS_BROKER_CONNECT_USER, str(user.id))
    acct, hint = await brokerage.enable_live_trading(
        user,
        account_id,
        confirmation_phrase=body.confirmation_phrase,
        confirmed=body.confirmed,
        server_live_enabled=settings.options_live_trading_enabled,
        override_paper_soak=body.override_paper_soak,
        redis=redis,
    )
    return _acct_out(acct, hint)


@router.post("/brokers/{account_id}/disable-live", response_model=BrokerageAccountOut)
async def disable_live_options_account(
    account_id: uuid.UUID,
    user: VerifiedUser,
    brokerage: Brokerage,
    limiter: Limiter,
) -> BrokerageAccountOut:
    await enforce_limit(limiter, OPTIONS_CONFIG_WRITE_USER, str(user.id))
    acct, hint = await brokerage.disable_live_trading(user, account_id)
    return _acct_out(acct, hint)


@router.get("/health", response_model=OptionsHealthOut)
async def options_subsystem_health(
    settings: SettingsDep,
    redis: OptionsRedisDep,
) -> OptionsHealthOut:
    qcache = get_options_quote_cache()
    await hydrate_options_cache_from_redis(redis, qcache, include_bars=False)
    rec = await read_options_reconcile_status_from_redis(redis) or {}
    last_ev = (
        datetime.fromisoformat(str(rec["last_account_event_at"]))
        if rec.get("last_account_event_at")
        else None
    )
    last_rec = (
        datetime.fromisoformat(str(rec["last_reconciled_at"]))
        if rec.get("last_reconciled_at")
        else None
    )
    return OptionsHealthOut(
        status="ok",
        options_live_trading_enabled=settings.options_live_trading_enabled,
        scalping_live_trading_enabled=settings.live_trading_enabled,
        market_status=us_equity_options_session(datetime.now(UTC)),
        cached_option_quotes=qcache.option_quotes_count,
        last_dxlink_event_at=qcache.last_stream_event_at,
        account_streamer_up=bool(rec.get("account_streamer_up")),
        subscribed_accounts=[str(s) for s in (rec.get("subscribed_accounts") or [])],
        last_account_event_at=last_ev,
        last_reconciled_at=last_rec,
        position_discrepancies_count=int(rec.get("position_discrepancies_count") or 0),
        unresolved_unknown_orders_count=int(rec.get("unresolved_unknown_count") or 0),
        required_confirmation_phrase=OptionsBrokerageService.LIVE_CONFIRMATION_PHRASE,
    )


# --------------------------------------------------- Live SSE Push Stream (/api/options/stream)

_OPTIONS_SSE_LEASE_TTL_S = 45.0
_LOCAL_OPTIONS_SSE_CONNS: dict[uuid.UUID, dict[str, float]] = {}


def reset_local_options_sse_leases() -> None:
    _LOCAL_OPTIONS_SSE_CONNS.clear()


async def _acquire_options_sse_lease(
    redis: Redis,
    *,
    user_id: uuid.UUID,
    conn_id: str,
    max_streams: int,
) -> bool:
    now = time.time()
    key = f"options:sse:conns:{user_id}"
    try:
        await redis.zremrangebyscore(key, "-inf", now - _OPTIONS_SSE_LEASE_TTL_S)
        current = int(await redis.zcard(key))
        if current >= max_streams:
            return False
        await redis.zadd(key, {conn_id: now})
        await redis.expire(key, int(_OPTIONS_SSE_LEASE_TTL_S) + 15)
        return True
    except (RedisError, OSError):
        bucket = _LOCAL_OPTIONS_SSE_CONNS.setdefault(user_id, {})
        expired = [cid for cid, ts in bucket.items() if now - ts > _OPTIONS_SSE_LEASE_TTL_S]
        for cid in expired:
            bucket.pop(cid, None)
        if len(bucket) >= max_streams:
            return False
        bucket[conn_id] = now
        return True


async def _heartbeat_options_sse_lease(redis: Redis, *, user_id: uuid.UUID, conn_id: str) -> None:
    now = time.time()
    key = f"options:sse:conns:{user_id}"
    try:
        await redis.zadd(key, {conn_id: now})
        await redis.expire(key, int(_OPTIONS_SSE_LEASE_TTL_S) + 15)
    except (RedisError, OSError):
        _LOCAL_OPTIONS_SSE_CONNS.setdefault(user_id, {})[conn_id] = now


async def _release_options_sse_lease(redis: Redis, *, user_id: uuid.UUID, conn_id: str) -> None:
    key = f"options:sse:conns:{user_id}"
    try:
        await redis.zrem(key, conn_id)
    except (RedisError, OSError):
        pass
    bucket = _LOCAL_OPTIONS_SSE_CONNS.get(user_id)
    if bucket is not None:
        bucket.pop(conn_id, None)


@contextlib.asynccontextmanager
async def _open_options_stream_db(request: Request) -> AsyncIterator[AsyncSession]:
    override = request.app.dependency_overrides.get(session_scope)
    if override is not None:
        gen = override()
        s = await anext(gen)
        try:
            yield s
        finally:
            await gen.aclose()
    else:
        sm = get_sessionmaker()
        async with sm() as s:
            yield s


@router.get("/stream")
async def stream_options_live(
    request: Request,
    auth: Auth,
    settings: SettingsDep,
    redis: OptionsRedisDep,
    interval_ms: Annotated[int, Query(ge=250, le=15_000)] = 2000,
    max_events: Annotated[int | None, Query(ge=1, le=500)] = None,
) -> StreamingResponse:
    """Cookie-authenticated SSE stream pushing live Options Overview, working order count,
    and DXLink quote-cache telemetry without holding DB connections across sleep intervals."""
    if auth.user.email_verified_at is None:
        raise ApiError(403, "email_not_verified", "Verify your email address first")

    max_streams = max(1, int(getattr(settings, "sse_max_streams_per_user", 3)))
    conn_id = uuid.uuid4().hex
    user_id = auth.user.id
    session_id = auth.session.id
    if not await _acquire_options_sse_lease(
        redis, user_id=user_id, conn_id=conn_id, max_streams=max_streams
    ):
        raise ApiError(
            429,
            "too_many_options_streams",
            f"Maximum {max_streams} concurrent Options SSE streams reached.",
        )

    floor_ms = max(250, int(getattr(settings, "sse_min_interval_ms", 1000)))
    cadence_s = max(interval_ms, floor_ms) / 1000.0
    if max_events is not None:
        cadence_s = max(interval_ms, 250) / 1000.0

    async def _event_gen() -> AsyncIterator[str]:
        emitted = 0
        try:
            while True:
                if await request.is_disconnected():
                    break
                now_utc = datetime.now(UTC)
                async with _open_options_stream_db(request) as s:
                    row = (
                        await s.execute(
                            select(UserSession, User)
                            .join(User, User.id == UserSession.user_id)
                            .where(UserSession.id == session_id, User.id == user_id)
                        )
                    ).one_or_none()
                    if row is None:
                        yield 'event: auth_expired\ndata: {"reason":"session_missing"}\n\n'
                        break
                    sess_row, user_row = row
                    if (
                        sess_row.revoked_at is not None
                        or sess_row.expires_at <= now_utc
                        or not user_row.is_active
                    ):
                        yield 'event: auth_expired\ndata: {"reason":"session_revoked"}\n\n'
                        break

                    await hydrate_options_cache_from_redis(
                        redis, get_options_quote_cache(), include_bars=False
                    )
                    ov = await _compose_overview_out(s, user_row, settings)
                    working_orders = int(
                        (
                            await s.execute(
                                select(func.count())
                                .select_from(OptionsOrder)
                                .where(
                                    OptionsOrder.user_id == user_id,
                                    OptionsOrder.status.in_(WORKING_ORDER_STATUSES),
                                )
                            )
                        ).scalar_one()
                    )

                qcache = get_options_quote_cache()
                frame = {
                    "ts": now_utc.isoformat(),
                    "overview": ov.model_dump(mode="json"),
                    "working_orders_count": working_orders,
                    "quote_cache": {
                        "cached_option_quotes": qcache.option_quotes_count,
                        "last_dxlink_event_at": (
                            qcache.last_stream_event_at.isoformat()
                            if qcache.last_stream_event_at is not None
                            else None
                        ),
                    },
                }
                yield f"event: options_snapshot\ndata: {json.dumps(frame)}\n\n"
                emitted += 1
                if max_events is not None and emitted >= max_events:
                    break
                await _heartbeat_options_sse_lease(redis, user_id=user_id, conn_id=conn_id)
                await asyncio.sleep(cadence_s)
        finally:
            await _release_options_sse_lease(redis, user_id=user_id, conn_id=conn_id)

    return StreamingResponse(
        _event_gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
