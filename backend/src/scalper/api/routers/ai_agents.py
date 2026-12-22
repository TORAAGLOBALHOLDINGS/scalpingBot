"""REST API for Versioned AI Trading Agents (``/api/ai/agents``), the 3-Mode Trade Approval
Gateway (``/api/trading/decisions``), Global Agent Risk Profiles (``/api/ai/risk-profile``),
and the Spot Gold ``XAU/USD`` Multi-Timeframe Dashboard (``/api/gold/overview``).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import desc, select
from sqlalchemy.orm.attributes import flag_modified

from scalper.agents.approval_gateway import ApprovalGatewayError, TradeApprovalGateway
from scalper.agents.context_builder import (
    ALL_GOLD_SETUPS,
    MarketContextBuilder,
    MarketDataUnavailableError,
    build_economic_context,
)
from scalper.agents.options_bridge import OptionsAgentContextBridge
from scalper.agents.orchestrator import (
    AGENT_TYPES,
    OPERATING_MODES,
    AgentOrchestrator,
    AgentThrottledError,
)
from scalper.agents.risk_validator import AgentRiskAssessment, GoldAgentRiskProfile
from scalper.ai_providers.base import (
    AIProviderAuthError,
    AIProviderBudgetExceededError,
    AIProviderError,
    AIProviderNotConfiguredError,
    AIProviderRateLimitError,
)
from scalper.ai_providers.service import AIProviderService
from scalper.api.deps import (
    CurrentUser,
    DbSession,
    Keys,
    Limiter,
    ReqCtx,
    SettingsDep,
    VerifiedUser,
    enforce_limit,
)
from scalper.api.errors import ApiError
from scalper.api.schemas.common import DecimalStr
from scalper.core import ratelimit as rl
from scalper.core.audit import record_audit
from scalper.db.models import Bot, ExchangeAccount, Position, Trade
from scalper.db.models.ai_agents import (
    AIAgent,
    AIAgentRun,
    AITradeDecision,
    AITradeReview,
)
from scalper.db.models.identity import User
from scalper.domain.enums import ExchangeAccountStatus, PositionStatus
from scalper.indicators.market_structure import (
    SUPPORTED_GOLD_TIMEFRAMES,
    classify_gold_session,
)
from scalper.options.api.router import get_options_broker_factory
from scalper.options.brokers.base import BrokerAdapterFactory
from scalper.options.domain.enums import OptionRight
from scalper.options.oms.order_manager import OptionsOrderManager, derive_preview_secret
from scalper.options.services.brokerage import OptionsBrokerageService
from scalper.options.services.config import OptionsConfigService
from scalper.options.services.market_and_risk import OptionsMarketAndRiskService

router = APIRouter(tags=["ai-agents"])

AgentTypeLiteral = Literal[
    "gold_day_trading",
    "options_trading",
    "market_intelligence",
    "strategy_evaluation",
    "trade_review",
]
OperatingModeLiteral = Literal["analysis_only", "paper", "live"]
ProviderLiteral = Literal["openai", "gemini"]


def get_agent_orchestrator(
    db: DbSession,
    keyring: Keys,
    limiter: Limiter,
    settings: SettingsDep,
) -> AgentOrchestrator:
    prov_svc = AIProviderService(db, keyring, rate_limiter=limiter)
    return AgentOrchestrator(
        db,
        prov_svc,
        live_trading_enabled=settings.live_trading_enabled,
        options_live_trading_enabled=settings.options_live_trading_enabled,
    )


def get_approval_gateway(
    db: DbSession,
    keyring: Keys,
    settings: SettingsDep,
) -> TradeApprovalGateway:
    return TradeApprovalGateway(
        db,
        keyring,
        live_trading_enabled=settings.live_trading_enabled,
    )


OrchestratorDep = Annotated[AgentOrchestrator, Depends(get_agent_orchestrator)]
GatewayDep = Annotated[TradeApprovalGateway, Depends(get_approval_gateway)]


@dataclass
class OptionsAgentServices:
    """Isolated Options-domain services used by the AI Options agent & approval gateway."""

    db: Any
    brokerage: OptionsBrokerageService
    config: OptionsConfigService
    market_risk: OptionsMarketAndRiskService
    preview_secret: bytes
    server_live_enabled: bool
    ip: str | None
    request_id: str | None

    def bridge(self) -> OptionsAgentContextBridge:
        return OptionsAgentContextBridge(self.db, self.market_risk, self.config)

    def build_oms(self, user: User) -> OptionsOrderManager:
        return OptionsOrderManager(
            self.db,
            self.brokerage,
            self.config,
            preview_secret=self.preview_secret,
            live_executor=self.brokerage.build_live_executor(user),
            server_live_enabled=self.server_live_enabled,
            ip=self.ip,
            request_id=self.request_id,
        )


def get_options_agent_services(
    db: DbSession,
    keyring: Keys,
    settings: SettingsDep,
    ctx: ReqCtx,
    factory: Annotated[BrokerAdapterFactory, Depends(get_options_broker_factory)],
) -> OptionsAgentServices:
    brokerage = OptionsBrokerageService(db, keyring, factory, ip=ctx.ip, request_id=ctx.request_id)
    cfg = OptionsConfigService(db, ip=ctx.ip, request_id=ctx.request_id)
    mr = OptionsMarketAndRiskService(
        db,
        brokerage,
        cfg,
        server_live_enabled=settings.options_live_trading_enabled,
        ip=ctx.ip,
        request_id=ctx.request_id,
    )
    return OptionsAgentServices(
        db=db,
        brokerage=brokerage,
        config=cfg,
        market_risk=mr,
        preview_secret=derive_preview_secret(settings.jwt_secret.get_secret_value()),
        server_live_enabled=settings.options_live_trading_enabled,
        ip=ctx.ip,
        request_id=ctx.request_id,
    )


OptionsSvcsDep = Annotated[OptionsAgentServices, Depends(get_options_agent_services)]


def _parse_right(raw: str | None) -> OptionRight | None:
    if raw is None:
        return None
    return OptionRight.CALL if raw == "call" else OptionRight.PUT


class StrictReq(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CreateAgentRequest(StrictReq):
    name: str = Field(min_length=1, max_length=120)
    agent_type: AgentTypeLiteral
    provider: ProviderLiteral = "openai"
    model: str = Field(min_length=1, max_length=120)
    operating_mode: OperatingModeLiteral = "analysis_only"
    description: str | None = Field(default=None, max_length=1000)
    system_prompt: str | None = Field(default=None, max_length=8000)
    supported_instruments: list[str] | None = Field(default=None, max_length=50)
    supported_timeframes: list[str] | None = Field(default=None, max_length=12)
    analysis_frequency_seconds: int = Field(default=300, ge=15, le=86400)
    strategy_config: dict[str, Any] | None = None
    risk_config: dict[str, Any] | None = None
    max_daily_budget_usd: Decimal = Field(default=Decimal("2.00"), ge=0, le=Decimal("1000"))
    enabled: bool = False
    live_confirmed: bool = False


class UpdateAgentRequest(StrictReq):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=1000)
    provider: ProviderLiteral | None = None
    model: str | None = Field(default=None, min_length=1, max_length=120)
    operating_mode: OperatingModeLiteral | None = None
    system_prompt: str | None = Field(default=None, max_length=8000)
    supported_instruments: list[str] | None = Field(default=None, max_length=50)
    supported_timeframes: list[str] | None = Field(default=None, max_length=12)
    analysis_frequency_seconds: int | None = Field(default=None, ge=15, le=86400)
    strategy_config: dict[str, Any] | None = None
    risk_config: dict[str, Any] | None = None
    max_daily_budget_usd: Decimal | None = Field(default=None, ge=0, le=Decimal("1000"))
    enabled: bool | None = None
    change_note: str = Field(default="configuration updated", max_length=256)
    live_confirmed: bool = False


class DuplicateAgentRequest(StrictReq):
    new_name: str | None = Field(default=None, max_length=120)


class RunAgentAnalyzeRequest(StrictReq):
    symbol: str | None = Field(default=None, max_length=32)
    timeframe: str | None = Field(default=None, max_length=16)
    trigger_type: str = Field(default="manual", max_length=48)
    desired_right: Literal["call", "put"] | None = None


class OptionsAnalyzeRequest(StrictReq):
    agent_id: uuid.UUID
    underlying: str = Field(min_length=1, max_length=16)
    desired_right: Literal["call", "put"] | None = None
    trigger_type: str = Field(default="manual", max_length=48)


class DecisionActionReasonRequest(StrictReq):
    reason: str = Field(default="rejected by user", max_length=256)


class AIAgentOut(BaseModel):
    id: uuid.UUID
    name: str
    agent_type: str
    description: str | None
    enabled: bool
    operating_mode: str
    provider: str
    model: str
    system_prompt: str
    supported_instruments: list[str]
    supported_timeframes: list[str]
    analysis_frequency_seconds: int
    strategy_config: dict[str, Any]
    risk_config: dict[str, Any]
    max_daily_budget_usd: DecimalStr
    active_version: int
    performance_summary: dict[str, Any]
    last_run_at: datetime | None
    created_at: datetime
    updated_at: datetime


class AIAgentVersionOut(BaseModel):
    id: uuid.UUID
    agent_id: uuid.UUID
    version: int
    provider: str
    model: str
    operating_mode: str
    system_prompt: str
    config_snapshot: dict[str, Any]
    change_note: str | None
    created_at: datetime


class AIAgentRunOut(BaseModel):
    id: uuid.UUID
    agent_id: uuid.UUID
    agent_version: int
    trigger_type: str
    symbol: str
    timeframe: str
    provider: str
    model: str
    status: str
    context_summary: dict[str, Any]
    output_payload: dict[str, Any]
    prompt_tokens: int
    completion_tokens: int
    estimated_cost_usd: DecimalStr
    latency_ms: int
    error_message: str | None
    created_at: datetime


class AITradeDecisionOut(BaseModel):
    id: uuid.UUID
    agent_id: uuid.UUID | None
    run_id: uuid.UUID | None
    domain: str
    operating_mode: str
    symbol: str
    contract_identifier: str | None
    timeframe: str
    market_regime: str
    decision: str
    strategy_name: str
    confidence_raw: DecimalStr
    entry_price: DecimalStr | None
    stop_loss: DecimalStr | None
    take_profit: DecimalStr | None
    quantity: DecimalStr | None
    risk_reward_ratio: DecimalStr | None
    reasoning: list[str]
    risk_flags: list[str]
    decision_payload: dict[str, Any]
    risk_assessment: dict[str, Any]
    risk_approved: bool
    approval_status: str
    expires_at: datetime
    is_expired: bool
    decided_by_user_at: datetime | None
    executed_order_id: str | None
    rejection_reason: str | None
    created_at: datetime


class AITradeReviewOut(BaseModel):
    id: uuid.UUID
    agent_id: uuid.UUID | None
    domain: str
    trade_ref_id: str
    symbol: str
    provider: str
    model: str
    entry_valid: bool
    strategy_followed: bool
    regime_accurate: bool
    stop_appropriate: bool
    exit_appropriate: bool
    ai_value_added: bool
    summary: str
    observations: list[str]
    created_at: datetime


class AnalyzeAgentResponseOut(BaseModel):
    run: AIAgentRunOut
    decision: AITradeDecisionOut | None = None
    review: AITradeReviewOut | None = None


class DecisionValidationResponseOut(BaseModel):
    decision: AITradeDecisionOut
    risk_assessment: AgentRiskAssessment


class DecisionApprovalResponseOut(BaseModel):
    decision: AITradeDecisionOut
    risk_assessment: AgentRiskAssessment
    order_id: str | None
    order_state: str | None


class AgentsCatalogOut(BaseModel):
    agents: list[AIAgentOut]
    supported_agent_types: list[str]
    operating_modes: list[str]
    supported_timeframes: list[str]
    gold_setups: list[str]
    live_trading_enabled: bool
    options_live_trading_enabled: bool


class GoldOverviewOut(BaseModel):
    symbol: str
    exchange: str
    timeframe: str
    higher_timeframe: str
    as_of: datetime
    data_available: bool
    session: str
    spot_price: DecimalStr | None
    bid: DecimalStr | None
    ask: DecimalStr | None
    spread_bps: DecimalStr | None
    data_freshness_seconds: float | None
    candles: list[dict[str, Any]]
    indicators: dict[str, Any]
    market_structure: dict[str, Any]
    multi_timeframe_summary: dict[str, Any]
    economic_context: dict[str, Any]
    strategy_signals: list[dict[str, Any]]
    mt5_connected: bool
    mt5_environment: str | None
    open_positions: list[dict[str, Any]]
    recent_trades: list[dict[str, Any]]
    recent_decisions: list[AITradeDecisionOut]


def _agent_out(a: AIAgent) -> AIAgentOut:
    return AIAgentOut(
        id=a.id,
        name=a.name,
        agent_type=a.agent_type,
        description=a.description,
        enabled=a.enabled,
        operating_mode=a.operating_mode,
        provider=a.provider,
        model=a.model,
        system_prompt=a.system_prompt,
        supported_instruments=[str(x) for x in a.supported_instruments],
        supported_timeframes=[str(x) for x in a.supported_timeframes],
        analysis_frequency_seconds=a.analysis_frequency_seconds,
        strategy_config=dict(a.strategy_config or {}),
        risk_config=dict(a.risk_config or {}),
        max_daily_budget_usd=a.max_daily_budget_usd.quantize(Decimal("0.01")),
        active_version=a.active_version,
        performance_summary=dict(a.performance_summary or {}),
        last_run_at=a.last_run_at,
        created_at=a.created_at,
        updated_at=a.updated_at,
    )


def _run_out(r: AIAgentRun) -> AIAgentRunOut:
    return AIAgentRunOut(
        id=r.id,
        agent_id=r.agent_id,
        agent_version=r.agent_version,
        trigger_type=r.trigger_type,
        symbol=r.symbol,
        timeframe=r.timeframe,
        provider=r.provider,
        model=r.model,
        status=r.status,
        context_summary=dict(r.context_summary or {}),
        output_payload=dict(r.output_payload or {}),
        prompt_tokens=r.prompt_tokens,
        completion_tokens=r.completion_tokens,
        estimated_cost_usd=r.estimated_cost_usd.quantize(Decimal("0.00000001")),
        latency_ms=r.latency_ms,
        error_message=r.error_message,
        created_at=r.created_at,
    )


def _decision_out(d: AITradeDecision, *, now: datetime | None = None) -> AITradeDecisionOut:
    ref = (now or datetime.now(UTC)).astimezone(UTC)
    exp = d.expires_at.astimezone(UTC) if d.expires_at.tzinfo else d.expires_at.replace(tzinfo=UTC)
    return AITradeDecisionOut(
        id=d.id,
        agent_id=d.agent_id,
        run_id=d.run_id,
        domain=d.domain,
        operating_mode=d.operating_mode,
        symbol=d.symbol,
        contract_identifier=d.contract_identifier,
        timeframe=d.timeframe,
        market_regime=d.market_regime,
        decision=d.decision,
        strategy_name=d.strategy_name,
        confidence_raw=d.confidence_raw,
        entry_price=d.entry_price,
        stop_loss=d.stop_loss,
        take_profit=d.take_profit,
        quantity=d.quantity,
        risk_reward_ratio=d.risk_reward_ratio,
        reasoning=[str(x) for x in (d.reasoning or [])],
        risk_flags=[str(x) for x in (d.risk_flags or [])],
        decision_payload=dict(d.decision_payload or {}),
        risk_assessment=dict(d.risk_assessment or {}),
        risk_approved=d.risk_approved,
        approval_status=d.approval_status,
        expires_at=exp,
        is_expired=(ref >= exp),
        decided_by_user_at=d.decided_by_user_at,
        executed_order_id=d.executed_order_id,
        rejection_reason=d.rejection_reason,
        created_at=d.created_at,
    )


def _review_out(rv: AITradeReview) -> AITradeReviewOut:
    return AITradeReviewOut(
        id=rv.id,
        agent_id=rv.agent_id,
        domain=rv.domain,
        trade_ref_id=rv.trade_ref_id,
        symbol=rv.symbol,
        provider=rv.provider,
        model=rv.model,
        entry_valid=rv.entry_valid,
        strategy_followed=rv.strategy_followed,
        regime_accurate=rv.regime_accurate,
        stop_appropriate=rv.stop_appropriate,
        exit_appropriate=rv.exit_appropriate,
        ai_value_added=rv.ai_value_added,
        summary=rv.summary,
        observations=[str(x) for x in (rv.observations or [])],
        created_at=rv.created_at,
    )


def _translate_agent_error(exc: Exception) -> ApiError:
    if isinstance(exc, ApprovalGatewayError):
        return ApiError(409, exc.code, str(exc))
    if isinstance(exc, ApiError):
        return exc
    if isinstance(exc, MarketDataUnavailableError):
        return ApiError(400, "market_data_unavailable", str(exc))
    if isinstance(exc, AgentThrottledError):
        return ApiError(429, "ai_agent_throttled", str(exc))
    if isinstance(exc, ValueError):
        return ApiError(422, "invalid_ai_agent_input", str(exc))
    if isinstance(exc, LookupError):
        return ApiError(404, "ai_agent_resource_not_found", str(exc))
    if isinstance(exc, AIProviderNotConfiguredError):
        return ApiError(400, exc.code, str(exc))
    if isinstance(exc, AIProviderAuthError):
        return ApiError(401, exc.code, str(exc))
    if isinstance(exc, AIProviderRateLimitError):
        return ApiError(429, exc.code, str(exc))
    if isinstance(exc, AIProviderBudgetExceededError):
        return ApiError(429, exc.code, str(exc))
    if isinstance(exc, AIProviderError):
        return ApiError(502, exc.code, str(exc))
    return ApiError(500, "ai_agent_internal_error", "Unexpected AI agent error")


# ---------------------------------------------------------------------------
# AI Agents CRUD, Versioning & Event-Driven Analysis (/api/ai/agents)
# ---------------------------------------------------------------------------


@router.get("/api/ai/agents", response_model=AgentsCatalogOut)
async def list_ai_agents(
    user: CurrentUser,
    orch: OrchestratorDep,
    settings: SettingsDep,
    agent_type: Annotated[str | None, Query()] = None,
) -> AgentsCatalogOut:
    rows = await orch.list_agents(user, agent_type=agent_type)
    return AgentsCatalogOut(
        agents=[_agent_out(a) for a in rows],
        supported_agent_types=list(AGENT_TYPES),
        operating_modes=list(OPERATING_MODES),
        supported_timeframes=list(SUPPORTED_GOLD_TIMEFRAMES),
        gold_setups=list(ALL_GOLD_SETUPS),
        live_trading_enabled=settings.live_trading_enabled,
        options_live_trading_enabled=settings.options_live_trading_enabled,
    )


@router.post(
    "/api/ai/agents",
    response_model=AIAgentOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_ai_agent(
    body: CreateAgentRequest,
    user: VerifiedUser,
    orch: OrchestratorDep,
    db: DbSession,
    limiter: Limiter,
    ctx: ReqCtx,
) -> AIAgentOut:
    await enforce_limit(limiter, rl.AI_AGENT_MUTATE_USER, str(user.id))
    try:
        agent = await orch.create_agent(
            user,
            name=body.name,
            agent_type=body.agent_type,
            provider=body.provider,
            model=body.model,
            operating_mode=body.operating_mode,
            description=body.description,
            system_prompt=body.system_prompt,
            supported_instruments=body.supported_instruments,
            supported_timeframes=body.supported_timeframes,
            analysis_frequency_seconds=body.analysis_frequency_seconds,
            strategy_config=body.strategy_config,
            risk_config=body.risk_config,
            max_daily_budget_usd=body.max_daily_budget_usd,
            enabled=body.enabled,
            live_confirmed=body.live_confirmed,
            ip_address=ctx.ip,
            request_id=ctx.request_id,
        )
        await db.commit()
        await db.refresh(agent)
        return _agent_out(agent)
    except Exception as exc:
        await db.rollback()
        raise _translate_agent_error(exc) from None


@router.get("/api/ai/agents/{agent_id}", response_model=AIAgentOut)
async def get_ai_agent(
    agent_id: uuid.UUID,
    user: CurrentUser,
    orch: OrchestratorDep,
) -> AIAgentOut:
    try:
        agent = await orch.get_agent(user, agent_id)
        return _agent_out(agent)
    except Exception as exc:
        raise _translate_agent_error(exc) from None


@router.put("/api/ai/agents/{agent_id}", response_model=AIAgentOut)
async def update_ai_agent(
    agent_id: uuid.UUID,
    body: UpdateAgentRequest,
    user: VerifiedUser,
    orch: OrchestratorDep,
    db: DbSession,
    limiter: Limiter,
    ctx: ReqCtx,
) -> AIAgentOut:
    await enforce_limit(limiter, rl.AI_AGENT_MUTATE_USER, str(user.id))
    try:
        updates = body.model_dump(exclude_unset=True)
        note = str(updates.pop("change_note", "configuration updated"))
        live_conf = bool(updates.pop("live_confirmed", False))
        agent = await orch.update_agent(
            user,
            agent_id,
            updates,
            change_note=note,
            live_confirmed=live_conf,
            ip_address=ctx.ip,
            request_id=ctx.request_id,
        )
        await db.commit()
        await db.refresh(agent)
        return _agent_out(agent)
    except Exception as exc:
        await db.rollback()
        raise _translate_agent_error(exc) from None


@router.delete("/api/ai/agents/{agent_id}")
async def delete_ai_agent(
    agent_id: uuid.UUID,
    user: VerifiedUser,
    orch: OrchestratorDep,
    db: DbSession,
    limiter: Limiter,
    ctx: ReqCtx,
) -> dict[str, bool]:
    await enforce_limit(limiter, rl.AI_AGENT_MUTATE_USER, str(user.id))
    try:
        await orch.delete_agent(user, agent_id, ip_address=ctx.ip, request_id=ctx.request_id)
        await db.commit()
        return {"deleted": True}
    except Exception as exc:
        await db.rollback()
        raise _translate_agent_error(exc) from None


@router.post(
    "/api/ai/agents/{agent_id}/duplicate",
    response_model=AIAgentOut,
    status_code=status.HTTP_201_CREATED,
)
async def duplicate_ai_agent(
    agent_id: uuid.UUID,
    body: DuplicateAgentRequest,
    user: VerifiedUser,
    orch: OrchestratorDep,
    db: DbSession,
    limiter: Limiter,
    ctx: ReqCtx,
) -> AIAgentOut:
    await enforce_limit(limiter, rl.AI_AGENT_MUTATE_USER, str(user.id))
    try:
        clone = await orch.duplicate_agent(
            user,
            agent_id,
            new_name=body.new_name,
            ip_address=ctx.ip,
            request_id=ctx.request_id,
        )
        await db.commit()
        await db.refresh(clone)
        return _agent_out(clone)
    except Exception as exc:
        await db.rollback()
        raise _translate_agent_error(exc) from None


@router.post("/api/ai/agents/{agent_id}/enable", response_model=AIAgentOut)
async def enable_ai_agent(
    agent_id: uuid.UUID,
    user: VerifiedUser,
    orch: OrchestratorDep,
    db: DbSession,
    limiter: Limiter,
    ctx: ReqCtx,
) -> AIAgentOut:
    await enforce_limit(limiter, rl.AI_AGENT_MUTATE_USER, str(user.id))
    try:
        agent = await orch.set_enabled(
            user, agent_id, enabled=True, ip_address=ctx.ip, request_id=ctx.request_id
        )
        await db.commit()
        await db.refresh(agent)
        return _agent_out(agent)
    except Exception as exc:
        await db.rollback()
        raise _translate_agent_error(exc) from None


@router.post("/api/ai/agents/{agent_id}/disable", response_model=AIAgentOut)
async def disable_ai_agent(
    agent_id: uuid.UUID,
    user: VerifiedUser,
    orch: OrchestratorDep,
    db: DbSession,
    limiter: Limiter,
    ctx: ReqCtx,
) -> AIAgentOut:
    await enforce_limit(limiter, rl.AI_AGENT_MUTATE_USER, str(user.id))
    try:
        agent = await orch.set_enabled(
            user, agent_id, enabled=False, ip_address=ctx.ip, request_id=ctx.request_id
        )
        await db.commit()
        await db.refresh(agent)
        return _agent_out(agent)
    except Exception as exc:
        await db.rollback()
        raise _translate_agent_error(exc) from None


@router.post("/api/ai/agents/{agent_id}/analyze", response_model=AnalyzeAgentResponseOut)
async def run_ai_agent_analysis(
    agent_id: uuid.UUID,
    body: RunAgentAnalyzeRequest,
    user: VerifiedUser,
    orch: OrchestratorDep,
    opt_svcs: OptionsSvcsDep,
    db: DbSession,
    limiter: Limiter,
) -> AnalyzeAgentResponseOut:
    await enforce_limit(limiter, rl.AI_AGENT_ANALYZE_USER, str(user.id))
    orch.options_context_provider = opt_svcs.bridge().build
    try:
        outcome = await orch.run_agent_analysis(
            user,
            agent_id,
            symbol=body.symbol,
            timeframe=body.timeframe,
            trigger_type=body.trigger_type,
            desired_right=_parse_right(body.desired_right),
        )
        await db.commit()
        return AnalyzeAgentResponseOut(
            run=_run_out(outcome.run),
            decision=_decision_out(outcome.decision) if outcome.decision else None,
            review=_review_out(outcome.review) if outcome.review else None,
        )
    except AIProviderError as exc:
        # Persist the failed AIAgentRun & AIUsageRecord row before surfacing 4xx/502!
        await db.commit()
        raise _translate_agent_error(exc) from None
    except Exception as exc:
        await db.rollback()
        raise _translate_agent_error(exc) from None


@router.post("/api/options/analyze", response_model=AnalyzeAgentResponseOut)
async def analyze_options_with_agent(
    body: OptionsAnalyzeRequest,
    user: VerifiedUser,
    orch: OrchestratorDep,
    opt_svcs: OptionsSvcsDep,
    db: DbSession,
    limiter: Limiter,
) -> AnalyzeAgentResponseOut:
    """Run an ``options_trading`` agent over the deterministic ContractSelector whitelist.

    Returns ``NO_TRADE`` (without calling the LLM) when zero contracts satisfy the Options
    profile's affordability, liquidity, spread, DTE, and buying-power rules.
    """
    await enforce_limit(limiter, rl.AI_AGENT_ANALYZE_USER, str(user.id))
    orch.options_context_provider = opt_svcs.bridge().build
    try:
        agent = await orch.get_agent(user, body.agent_id)
        if agent.agent_type != "options_trading":
            raise ValueError("Selected agent is not an options_trading agent.")
        outcome = await orch.run_agent_analysis(
            user,
            body.agent_id,
            symbol=body.underlying,
            trigger_type=body.trigger_type,
            desired_right=_parse_right(body.desired_right),
        )
        await db.commit()
        return AnalyzeAgentResponseOut(
            run=_run_out(outcome.run),
            decision=_decision_out(outcome.decision) if outcome.decision else None,
            review=None,
        )
    except AIProviderError as exc:
        await db.commit()
        raise _translate_agent_error(exc) from None
    except Exception as exc:
        await db.rollback()
        raise _translate_agent_error(exc) from None


@router.get("/api/ai/agents/{agent_id}/runs", response_model=list[AIAgentRunOut])
async def list_ai_agent_runs(
    agent_id: uuid.UUID,
    user: CurrentUser,
    orch: OrchestratorDep,
    limit: Annotated[int, Query(ge=1, le=200)] = 30,
) -> list[AIAgentRunOut]:
    try:
        runs = await orch.list_agent_runs(user, agent_id, limit=limit)
        return [_run_out(r) for r in runs]
    except Exception as exc:
        raise _translate_agent_error(exc) from None


@router.get("/api/ai/agents/{agent_id}/versions", response_model=list[AIAgentVersionOut])
async def list_ai_agent_versions(
    agent_id: uuid.UUID,
    user: CurrentUser,
    orch: OrchestratorDep,
) -> list[AIAgentVersionOut]:
    try:
        versions = await orch.list_agent_versions(user, agent_id)
        return [
            AIAgentVersionOut(
                id=v.id,
                agent_id=v.agent_id,
                version=v.version,
                provider=v.provider,
                model=v.model,
                operating_mode=v.operating_mode,
                system_prompt=v.system_prompt,
                config_snapshot=dict(v.config_snapshot or {}),
                change_note=v.change_note,
                created_at=v.created_at,
            )
            for v in versions
        ]
    except Exception as exc:
        raise _translate_agent_error(exc) from None


# ---------------------------------------------------------------------------
# Global Agent Risk Profile (/api/ai/risk-profile)
# ---------------------------------------------------------------------------


@router.get("/api/ai/risk-profile", response_model=GoldAgentRiskProfile)
async def get_global_agent_risk_profile(user: CurrentUser) -> GoldAgentRiskProfile:
    prefs = user.preferences if isinstance(user.preferences, dict) else {}
    raw = prefs.get("agent_global_risk_limits")
    return GoldAgentRiskProfile.model_validate(raw if isinstance(raw, dict) else {})


@router.put("/api/ai/risk-profile", response_model=GoldAgentRiskProfile)
async def update_global_agent_risk_profile(
    body: GoldAgentRiskProfile,
    user: VerifiedUser,
    db: DbSession,
    ctx: ReqCtx,
) -> GoldAgentRiskProfile:
    prefs = dict(user.preferences) if isinstance(user.preferences, dict) else {}
    prefs["agent_global_risk_limits"] = body.model_dump(mode="json")
    user.preferences = prefs
    flag_modified(user, "preferences")
    record_audit(
        db,
        action="ai_agent_global_risk_profile_updated",
        user_id=user.id,
        entity_type="user",
        entity_id=user.id,
        ip_address=ctx.ip,
        request_id=ctx.request_id,
        details={
            "max_daily_loss_usd": str(body.max_daily_loss_usd),
            "min_risk_reward_ratio": str(body.min_risk_reward_ratio),
        },
    )
    await db.commit()
    return body


# ---------------------------------------------------------------------------
# Trade Approval Gateway (/api/trading/decisions)
# ---------------------------------------------------------------------------


@router.get("/api/trading/decisions", response_model=list[AITradeDecisionOut])
async def list_trading_decisions(
    user: CurrentUser,
    gateway: GatewayDep,
    domain: Annotated[str | None, Query()] = None,
    approval_status: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[AITradeDecisionOut]:
    rows = await gateway.list_decisions(
        user, domain=domain, approval_status=approval_status, limit=limit
    )
    return [_decision_out(r) for r in rows]


@router.get("/api/trading/decisions/{decision_id}", response_model=AITradeDecisionOut)
async def get_trading_decision(
    decision_id: uuid.UUID,
    user: CurrentUser,
    gateway: GatewayDep,
) -> AITradeDecisionOut:
    try:
        row = await gateway.get_decision(user, decision_id)
        return _decision_out(row)
    except Exception as exc:
        raise _translate_agent_error(exc) from None


@router.post(
    "/api/trading/decisions/{decision_id}/validate",
    response_model=DecisionValidationResponseOut,
)
async def validate_trading_decision(
    decision_id: uuid.UUID,
    user: VerifiedUser,
    gateway: GatewayDep,
    opt_svcs: OptionsSvcsDep,
    db: DbSession,
) -> DecisionValidationResponseOut:
    gateway.options_oms = opt_svcs.build_oms(user)
    try:
        row, assess = await gateway.revalidate_decision(user, decision_id)
        await db.commit()
        return DecisionValidationResponseOut(
            decision=_decision_out(row),
            risk_assessment=assess,
        )
    except Exception as exc:
        await db.rollback()
        raise _translate_agent_error(exc) from None


@router.post(
    "/api/trading/decisions/{decision_id}/approve",
    response_model=DecisionApprovalResponseOut,
)
async def approve_trading_decision(
    decision_id: uuid.UUID,
    user: VerifiedUser,
    gateway: GatewayDep,
    opt_svcs: OptionsSvcsDep,
    db: DbSession,
    ctx: ReqCtx,
) -> DecisionApprovalResponseOut:
    gateway.options_oms = opt_svcs.build_oms(user)
    try:
        res = await gateway.approve_decision(
            user,
            decision_id,
            ip_address=ctx.ip,
            request_id=ctx.request_id,
        )
        await db.commit()
        return DecisionApprovalResponseOut(
            decision=_decision_out(res.decision),
            risk_assessment=res.risk_assessment,
            order_id=res.order_id,
            order_state=res.order_state,
        )
    except ApprovalGatewayError as exc:
        # Persist expiry / revalidation rejection status updates before returning 409!
        await db.commit()
        raise _translate_agent_error(exc) from None
    except Exception as exc:
        await db.rollback()
        raise _translate_agent_error(exc) from None


@router.post("/api/trading/decisions/{decision_id}/reject", response_model=AITradeDecisionOut)
async def reject_trading_decision(
    decision_id: uuid.UUID,
    body: DecisionActionReasonRequest,
    user: VerifiedUser,
    gateway: GatewayDep,
    db: DbSession,
    ctx: ReqCtx,
) -> AITradeDecisionOut:
    try:
        row = await gateway.reject_decision(
            user,
            decision_id,
            reason=body.reason,
            status_label="rejected",
            ip_address=ctx.ip,
            request_id=ctx.request_id,
        )
        await db.commit()
        return _decision_out(row)
    except Exception as exc:
        await db.rollback()
        raise _translate_agent_error(exc) from None


@router.post("/api/trading/decisions/{decision_id}/cancel", response_model=AITradeDecisionOut)
async def cancel_trading_decision(
    decision_id: uuid.UUID,
    body: DecisionActionReasonRequest,
    user: VerifiedUser,
    gateway: GatewayDep,
    db: DbSession,
    ctx: ReqCtx,
) -> AITradeDecisionOut:
    try:
        row = await gateway.reject_decision(
            user,
            decision_id,
            reason=body.reason or "canceled by user",
            status_label="canceled",
            ip_address=ctx.ip,
            request_id=ctx.request_id,
        )
        await db.commit()
        return _decision_out(row)
    except Exception as exc:
        await db.rollback()
        raise _translate_agent_error(exc) from None


# ---------------------------------------------------------------------------
# Gold (XAU/USD) Multi-Timeframe Dashboard Overview (/api/gold/overview)
# ---------------------------------------------------------------------------


@router.get("/api/gold/overview", response_model=GoldOverviewOut)
async def get_gold_overview(
    user: CurrentUser,
    db: DbSession,
    gateway: GatewayDep,
    timeframe: Annotated[str, Query(pattern="^(1m|3m|5m|15m|30m|1h|4h|1d)$")] = "5m",
    htf: Annotated[str, Query(pattern="^(15m|30m|1h|4h|1d)$")] = "1h",
) -> GoldOverviewOut:
    now = datetime.now(UTC)
    builder = MarketContextBuilder(db)

    mt5_acct = (
        (
            await db.execute(
                select(ExchangeAccount).where(
                    ExchangeAccount.user_id == user.id,
                    ExchangeAccount.exchange == "mt5",
                    ExchangeAccount.status == ExchangeAccountStatus.ACTIVE,
                )
            )
        )
        .scalars()
        .first()
    )

    open_pos_rows = list(
        (
            await db.execute(
                select(Position)
                .join(Bot, Bot.id == Position.bot_id)
                .where(
                    Bot.user_id == user.id,
                    Position.symbol == "XAU/USD",
                    Position.status != PositionStatus.CLOSED,
                )
                .order_by(desc(Position.opened_at))
                .limit(10)
            )
        ).scalars()
    )
    recent_trade_rows = list(
        (
            await db.execute(
                select(Trade)
                .join(Bot, Bot.id == Trade.bot_id)
                .where(Bot.user_id == user.id, Trade.symbol == "XAU/USD")
                .order_by(desc(Trade.exit_time))
                .limit(20)
            )
        ).scalars()
    )
    decisions = await gateway.list_decisions(user, domain="gold", limit=15)

    open_pos_out = [
        {
            "id": str(p.id),
            "mode": p.mode.value,
            "quantity": str(p.quantity),
            "avg_entry_price": str(p.avg_entry_price) if p.avg_entry_price else None,
            "stop_price": str(p.stop_price) if p.stop_price else None,
            "take_profit_price": str(p.take_profit_price) if p.take_profit_price else None,
            "opened_at": p.opened_at.astimezone(UTC).isoformat(),
        }
        for p in open_pos_rows
    ]
    recent_trades_out = [
        {
            "id": str(t.id),
            "mode": t.mode.value,
            "strategy_code": t.strategy_code,
            "entry_price": str(t.entry_price),
            "exit_price": str(t.exit_price),
            "quantity": str(t.quantity),
            "net_pnl": str(t.net_pnl),
            "outcome": t.outcome.value,
            "exit_reason": t.exit_reason.value,
            "exit_time": t.exit_time.astimezone(UTC).isoformat(),
        }
        for t in recent_trade_rows
    ]

    try:
        trade_ctx = await builder.build_trade_context(
            user,
            agent_identifier="gold_dashboard",
            symbol="XAU/USD",
            timeframe=timeframe,
            higher_timeframes=(htf, "4h", "1d"),
            now=now,
        )
        m = trade_ctx.market
        return GoldOverviewOut(
            symbol="XAU/USD",
            exchange="mt5",
            timeframe=timeframe,
            higher_timeframe=htf,
            as_of=now,
            data_available=True,
            session=m.session,
            spot_price=m.spot_price,
            bid=m.bid,
            ask=m.ask,
            spread_bps=m.spread_bps,
            data_freshness_seconds=m.data_freshness_seconds,
            candles=m.recent_candles,
            indicators=m.indicators,
            market_structure=m.market_structure,
            multi_timeframe_summary=m.multi_timeframe_summary,
            economic_context=m.economic_context,
            strategy_signals=trade_ctx.strategy_signals,
            mt5_connected=(mt5_acct is not None),
            mt5_environment=(mt5_acct.environment.value if mt5_acct is not None else None),
            open_positions=open_pos_out,
            recent_trades=recent_trades_out,
            recent_decisions=[_decision_out(d, now=now) for d in decisions],
        )
    except MarketDataUnavailableError:
        return GoldOverviewOut(
            symbol="XAU/USD",
            exchange="mt5",
            timeframe=timeframe,
            higher_timeframe=htf,
            as_of=now,
            data_available=False,
            session=classify_gold_session(now),
            spot_price=None,
            bid=None,
            ask=None,
            spread_bps=None,
            data_freshness_seconds=None,
            candles=[],
            indicators={},
            market_structure={},
            multi_timeframe_summary={},
            economic_context=build_economic_context(now, symbol="XAU/USD"),
            strategy_signals=[],
            mt5_connected=(mt5_acct is not None),
            mt5_environment=(mt5_acct.environment.value if mt5_acct is not None else None),
            open_positions=open_pos_out,
            recent_trades=recent_trades_out,
            recent_decisions=[_decision_out(d, now=now) for d in decisions],
        )
