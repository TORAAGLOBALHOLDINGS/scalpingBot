"""Strict Pydantic v2 schemas for AI provider metadata, compact market contexts,
and validated structured trading decisions.

Note: LLM confidence values represent qualitative heuristic strength in [0.0, 1.0] and must
NEVER be treated as statistically calibrated probabilities of guaranteed profit.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

SUPPORTED_PROVIDERS: tuple[str, ...] = ("openai", "gemini")

CONFIDENCE_DISCLAIMER = (
    "LLM confidence is an uncalibrated qualitative score and NOT a probability of profit. "
    "All proposals require deterministic risk-engine validation."
)


class DecisionAction(StrEnum):
    BUY = "BUY"
    SELL = "SELL"
    BUY_CALL = "BUY_CALL"
    BUY_PUT = "BUY_PUT"
    HOLD = "HOLD"
    NO_TRADE = "NO_TRADE"
    CLOSE_POSITION = "CLOSE_POSITION"
    REDUCE_POSITION = "REDUCE_POSITION"


class MarketRegimeLabel(StrEnum):
    BULLISH_TREND = "bullish_trend"
    BEARISH_TREND = "bearish_trend"
    SIDEWAYS_MARKET = "sideways_market"
    HIGH_VOLATILITY = "high_volatility"
    LOW_VOLATILITY = "low_volatility"
    BREAKOUT = "breakout"
    PULLBACK = "pullback"
    CONSOLIDATION = "consolidation"
    UNCERTAIN_MARKET = "uncertain_market"
    NO_TRADE_CONDITION = "no_trade_condition"


class StrictAIModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ModelInfo(StrictAIModel):
    id: str = Field(min_length=1, max_length=120)
    display_name: str = Field(min_length=1, max_length=160)
    provider: Literal["openai", "gemini"]
    supports_structured_outputs: bool = True
    supports_temperature: bool = True
    context_window: int | None = None
    input_cost_per_1m_usd: Decimal = Field(default=Decimal(0), ge=0)
    output_cost_per_1m_usd: Decimal = Field(default=Decimal(0), ge=0)


class TokenUsage(StrictAIModel):
    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    estimated_cost_usd: Decimal = Field(default=Decimal(0), ge=0)
    latency_ms: int = Field(default=0, ge=0)


class ConnectionResult(StrictAIModel):
    ok: bool
    provider: Literal["openai", "gemini"]
    latency_ms: int = Field(default=0, ge=0)
    discovered_models: list[ModelInfo] = Field(default_factory=list)
    default_recommended_model: str | None = None
    error_code: str | None = None
    message: str


# ---------------------------------------------------------------------------
# Compact Input Contexts (Zero Credentials or Unnecessary PII)
# ---------------------------------------------------------------------------


class MarketContext(StrictAIModel):
    symbol: str = Field(min_length=1, max_length=32)
    timeframe: str = Field(min_length=1, max_length=16)
    as_of: datetime
    spot_price: Decimal = Field(gt=0)
    bid: Decimal | None = Field(default=None, gt=0)
    ask: Decimal | None = Field(default=None, gt=0)
    spread_bps: Decimal | None = Field(default=None, ge=0)
    session: str = Field(default="regular", max_length=48)
    recent_candles: list[dict[str, Any]] = Field(default_factory=list, max_length=60)
    indicators: dict[str, Any] = Field(default_factory=dict)
    multi_timeframe_summary: dict[str, Any] = Field(default_factory=dict)
    market_structure: dict[str, Any] = Field(default_factory=dict)
    economic_context: dict[str, Any] = Field(default_factory=dict)
    data_freshness_seconds: float = Field(default=0.0, ge=0.0)


class TradeContext(StrictAIModel):
    agent_id: str = Field(min_length=1, max_length=64)
    market: MarketContext
    enabled_strategies: list[str] = Field(default_factory=list)
    strategy_signals: list[dict[str, Any]] = Field(default_factory=list)
    open_positions: list[dict[str, Any]] = Field(default_factory=list)
    risk_limits: dict[str, Any] = Field(default_factory=dict)
    recent_performance: dict[str, Any] = Field(default_factory=dict)


class OptionsContractCandidateContext(StrictAIModel):
    contract_id: str = Field(min_length=1, max_length=64)
    expiration: str = Field(min_length=8, max_length=16)
    dte: int = Field(ge=0)
    right: Literal["call", "put"]
    strike: Decimal = Field(gt=0)
    bid: Decimal = Field(gt=0)
    ask: Decimal = Field(gt=0)
    spread_pct: Decimal = Field(ge=0)
    volume: int = Field(ge=0)
    open_interest: int = Field(ge=0)
    implied_volatility: Decimal | None = None
    delta: Decimal | None = None
    gamma: Decimal | None = None
    theta: Decimal | None = None
    vega: Decimal | None = None
    estimated_debit_usd: Decimal = Field(gt=0)
    estimated_fees_usd: Decimal = Field(ge=0)
    selector_score: Decimal = Field(ge=0, le=100)


class OptionsContext(StrictAIModel):
    agent_id: str = Field(min_length=1, max_length=64)
    underlying: str = Field(min_length=1, max_length=16)
    as_of: datetime
    underlying_price: Decimal = Field(gt=0)
    underlying_indicators: dict[str, Any] = Field(default_factory=dict)
    strategy_signals: list[dict[str, Any]] = Field(default_factory=list)
    eligible_contracts: list[OptionsContractCandidateContext] = Field(
        default_factory=list, max_length=25
    )
    available_buying_power_usd: Decimal = Field(ge=0)
    settled_cash_usd: Decimal = Field(ge=0)
    open_positions: list[dict[str, Any]] = Field(default_factory=list)
    risk_limits: dict[str, Any] = Field(default_factory=dict)
    economic_context: dict[str, Any] = Field(default_factory=dict)


class TradeReviewContext(StrictAIModel):
    trade_id: str = Field(min_length=1, max_length=64)
    domain: Literal["gold", "spot", "options"]
    symbol: str = Field(min_length=1, max_length=32)
    strategy: str = Field(min_length=1, max_length=64)
    market_regime_at_entry: str = Field(default="unknown", max_length=48)
    side_or_action: str = Field(min_length=1, max_length=32)
    entry_time: datetime
    exit_time: datetime
    entry_price: Decimal = Field(gt=0)
    exit_price: Decimal = Field(ge=0)
    quantity: Decimal = Field(gt=0)
    stop_loss: Decimal | None = None
    take_profit: Decimal | None = None
    gross_pnl_usd: Decimal
    fees_usd: Decimal = Field(ge=0)
    net_pnl_usd: Decimal
    mfe_usd: Decimal | None = None
    mae_usd: Decimal | None = None
    slippage_bps: Decimal | None = None
    entry_reasoning: list[str] = Field(default_factory=list)
    exit_reason: str = Field(default="unknown", max_length=64)


# ---------------------------------------------------------------------------
# Validated Structured Outputs Returned by AI Providers
# ---------------------------------------------------------------------------


class MarketAnalysisOutput(StrictAIModel):
    symbol: str = Field(min_length=1, max_length=32)
    timeframe: str = Field(min_length=1, max_length=16)
    timestamp: datetime
    market_regime: MarketRegimeLabel
    trend_direction: Literal["bullish", "bearish", "neutral"]
    volatility_state: Literal["low", "normal", "high", "extreme"]
    key_support: Decimal | None = Field(default=None, gt=0)
    key_resistance: Decimal | None = Field(default=None, gt=0)
    bias: Literal["long", "short", "neutral", "no_trade"]
    confidence: float = Field(ge=0.0, le=1.0)
    summary: str = Field(min_length=1, max_length=2000)
    observations: list[str] = Field(default_factory=list, max_length=15)
    risk_flags: list[str] = Field(default_factory=list, max_length=15)
    data_quality_notes: list[str] = Field(default_factory=list, max_length=10)
    confidence_disclaimer: str = Field(default=CONFIDENCE_DISCLAIMER)


class EntryOrderProposal(StrictAIModel):
    order_type: Literal["LIMIT", "MARKET"] = "LIMIT"
    price: Decimal = Field(gt=0)


class TradeDecisionOutput(StrictAIModel):
    """Structured Gold (XAU/USD) or Spot trading decision."""

    agent_id: str = Field(min_length=1, max_length=64)
    symbol: str = Field(min_length=1, max_length=32)
    timestamp: datetime
    market_regime: MarketRegimeLabel
    decision: DecisionAction
    strategy: str = Field(min_length=1, max_length=64)
    timeframe: str = Field(min_length=1, max_length=16)
    confidence: float = Field(ge=0.0, le=1.0)
    entry: EntryOrderProposal | None = None
    stop_loss: Decimal | None = Field(default=None, gt=0)
    take_profit: Decimal | None = Field(default=None, gt=0)
    risk_reward_ratio: Decimal | None = Field(default=None, gt=0)
    validity_seconds: int = Field(default=60, ge=5, le=3600)
    reasoning: list[str] = Field(min_length=1, max_length=15)
    risk_flags: list[str] = Field(default_factory=list, max_length=15)
    requires_risk_validation: Literal[True] = True

    @model_validator(mode="after")
    def _validate_directional_geometry(self) -> TradeDecisionOutput:
        if self.decision in {DecisionAction.BUY_CALL, DecisionAction.BUY_PUT}:
            raise ValueError(
                f"Options decision {self.decision.value!r} is invalid on "
                "spot/gold TradeDecisionOutput"
            )
        if self.decision in {DecisionAction.BUY, DecisionAction.SELL}:
            if self.entry is None or self.stop_loss is None or self.take_profit is None:
                raise ValueError(
                    f"Decision {self.decision.value} requires entry, stop_loss, and take_profit"
                )
            ep = self.entry.price
            if self.decision is DecisionAction.BUY and not (self.stop_loss < ep < self.take_profit):
                raise ValueError("BUY decision requires stop_loss < entry.price < take_profit")
            if self.decision is DecisionAction.SELL and not (
                self.take_profit < ep < self.stop_loss
            ):
                raise ValueError("SELL decision requires take_profit < entry.price < stop_loss")
        return self

    def expires_at(self) -> datetime:
        ts = self.timestamp if self.timestamp.tzinfo else self.timestamp.replace(tzinfo=UTC)
        return ts + timedelta(seconds=self.validity_seconds)

    def is_expired(self, *, now: datetime | None = None) -> bool:
        ref = now or datetime.now(UTC)
        return ref >= self.expires_at()


class OptionsExitConditions(StrictAIModel):
    profit_target_percent: Decimal = Field(gt=0, le=Decimal("500"))
    stop_loss_percent: Decimal = Field(gt=0, lt=Decimal("100"))


class OptionsDecisionOutput(StrictAIModel):
    """Structured single-leg Options trading decision (long Call / Put only)."""

    agent_id: str = Field(min_length=1, max_length=64)
    underlying: str = Field(min_length=1, max_length=16)
    timestamp: datetime
    market_regime: MarketRegimeLabel
    decision: Literal["BUY_CALL", "BUY_PUT", "HOLD", "NO_TRADE", "CLOSE_POSITION"]
    contract_id: str | None = Field(default=None, max_length=64)
    expiration: str | None = Field(default=None, max_length=16)
    strike: Decimal | None = Field(default=None, gt=0)
    quantity: int = Field(default=0, ge=0, le=100)
    limit_price: Decimal | None = Field(default=None, gt=0)
    estimated_total_cost: Decimal | None = Field(default=None, ge=0)
    confidence: float = Field(ge=0.0, le=1.0)
    strategy: str = Field(min_length=1, max_length=64)
    validity_seconds: int = Field(default=60, ge=5, le=3600)
    exit_conditions: OptionsExitConditions | None = None
    reasoning: list[str] = Field(min_length=1, max_length=15)
    risk_flags: list[str] = Field(default_factory=list, max_length=15)
    requires_risk_validation: Literal[True] = True

    @model_validator(mode="after")
    def _validate_options_fields(self) -> OptionsDecisionOutput:
        if self.decision in {"BUY_CALL", "BUY_PUT"}:
            missing = [
                name
                for name, val in (
                    ("contract_id", self.contract_id),
                    ("expiration", self.expiration),
                    ("strike", self.strike),
                    ("limit_price", self.limit_price),
                    ("exit_conditions", self.exit_conditions),
                )
                if val is None
            ]
            if missing or self.quantity < 1:
                raise ValueError(
                    f"{self.decision} requires quantity >= 1 and fields: {', '.join(missing)}"
                )
        return self

    def expires_at(self) -> datetime:
        ts = self.timestamp if self.timestamp.tzinfo else self.timestamp.replace(tzinfo=UTC)
        return ts + timedelta(seconds=self.validity_seconds)

    def is_expired(self, *, now: datetime | None = None) -> bool:
        ref = now or datetime.now(UTC)
        return ref >= self.expires_at()


class TradeReviewOutput(StrictAIModel):
    trade_id: str = Field(min_length=1, max_length=64)
    symbol: str = Field(min_length=1, max_length=32)
    entry_valid: bool
    strategy_followed: bool
    regime_accurate: bool
    stop_appropriate: bool
    exit_appropriate: bool
    ai_value_added: bool
    summary: str = Field(min_length=1, max_length=2500)
    contributing_factors: list[str] = Field(default_factory=list, max_length=12)
    improvement_observations: list[str] = Field(default_factory=list, max_length=12)
    advisory_only: Literal[True] = True
