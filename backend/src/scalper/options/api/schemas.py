"""Request/response models for ``/api/options``. Secrets are input-only (``SecretStr``)."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, StringConstraints

from scalper.api.schemas.common import DecimalStr
from scalper.options.domain.enums import (
    OptionRight,
    OptionsAccountStatus,
    OptionsAccountType,
    OptionsEnvironment,
    OptionsOrderAction,
    OptionsOrderStatus,
    OptionsOrderType,
    OptionsPositionStatus,
    OptionsStrategyKind,
    OptionsTimeInForce,
    OptionsTradingMode,
)

Label = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=40, pattern=r"^[A-Za-z0-9 _.\-]+$"
    ),
]
BrokerId = Annotated[str, StringConstraints(pattern=r"^[a-z0-9_]{2,32}$")]
AccountNumber = Annotated[
    str, StringConstraints(strip_whitespace=True, to_upper=True, pattern=r"^[A-Z0-9]{4,16}$")
]
HHMM = Annotated[str, StringConstraints(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")]

OPTIONS_SECURITY_NOTICE = (
    "Options credentials are envelope-encrypted at rest and never returned by the API. "
    "Connecting a brokerage does NOT enable live trading: the options module starts in PAPER "
    "mode and only permits long calls/puts (buy to open / sell to close) with limit orders."
)


class BrokerCredentialFieldOut(BaseModel):
    name: str
    label: str
    help: str
    secret: bool
    multiline: bool
    required: bool = True


class SupportedBrokerOut(BaseModel):
    id: str
    display_name: str
    environments: list[OptionsEnvironment]
    credential_fields: list[BrokerCredentialFieldOut]
    setup_instructions: list[str]
    capabilities: dict[str, Any]
    security_notice: str = OPTIONS_SECURITY_NOTICE


class ConnectBrokerRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    broker: BrokerId = "tastytrade"
    environment: OptionsEnvironment = OptionsEnvironment.SANDBOX
    label: Label = "default"
    client_id: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=4, max_length=128)
    ]
    client_secret: SecretStr
    refresh_token: SecretStr = Field(default_factory=lambda: SecretStr(""))
    account_number: AccountNumber | None = None


class AvailableAccountOut(BaseModel):
    account_number: str
    account_type: str | None = None
    nickname: str | None = None
    is_closed: bool = False
    options_level: str | None = None


class BrokerageAccountOut(BaseModel):
    id: uuid.UUID
    broker: str
    environment: OptionsEnvironment
    label: str
    status: OptionsAccountStatus
    broker_account_number: str | None
    account_type: OptionsAccountType | None
    trading_mode: OptionsTradingMode
    live_enabled: bool
    key_hint: str | None
    available_accounts: list[AvailableAccountOut]
    options_level: str | None
    last_validated_at: datetime | None
    last_error: str | None
    created_at: datetime


class ConnectBrokerResponse(BaseModel):
    account: BrokerageAccountOut
    warnings: list[str]
    security_notice: str = OPTIONS_SECURITY_NOTICE


class SelectAccountRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    account_number: AccountNumber


class BrokerBalancesOut(BaseModel):
    account_id: uuid.UUID
    broker_account_number: str
    environment: OptionsEnvironment
    cash_balance: DecimalStr
    net_liquidating_value: DecimalStr
    derivative_buying_power: DecimalStr
    equity_buying_power: DecimalStr
    cash_available_to_withdraw: DecimalStr
    settled_cash_estimate: DecimalStr
    pending_cash: DecimalStr
    fetched_at: datetime
    source: str = "broker"


class BrokerPositionOut(BaseModel):
    symbol: str
    instrument_type: str
    underlying_symbol: str | None
    quantity: DecimalStr
    direction: str
    average_open_price: DecimalStr | None
    close_price: DecimalStr | None
    multiplier: DecimalStr
    expires_at: datetime | None


class BrokerTransactionOut(BaseModel):
    transaction_id: str
    transaction_type: str
    transaction_sub_type: str | None
    symbol: str | None
    underlying_symbol: str | None
    action: str | None
    quantity: DecimalStr | None
    price: DecimalStr | None
    net_value: DecimalStr
    commission: DecimalStr
    clearing_fees: DecimalStr
    regulatory_fees: DecimalStr
    total_fees: DecimalStr
    executed_at: datetime | None


class ChainExpirationSummaryOut(BaseModel):
    expiration: date
    days_to_expiration: int
    expiration_type: str | None
    settlement_type: str | None
    strike_count: int
    min_strike: DecimalStr | None
    max_strike: DecimalStr | None
    within_profile_dte: bool


class ChainSummaryOut(BaseModel):
    underlying_symbol: str
    shares_per_contract: int
    expirations: list[ChainExpirationSummaryOut]
    note: str = (
        "Contract listing only. Executable prices require live bid/ask quotes with freshness "
        "validation (options market-data milestone); last-traded prices are never used as fills."
    )


class RiskProfileOut(BaseModel):
    id: uuid.UUID
    version: int
    name: str
    account_type: OptionsAccountType
    starting_capital: DecimalStr
    max_premium_per_trade: DecimalStr
    preferred_premium_min: DecimalStr
    preferred_premium_max: DecimalStr
    max_contracts: int
    max_loss_per_trade: DecimalStr
    max_daily_loss: DecimalStr
    max_trades_per_day: int
    max_paper_trades_per_day: int | None = None
    max_open_positions: int
    max_consecutive_losses: int
    allow_overnight: bool
    allow_0dte: bool
    settled_cash_only: bool
    allowed_rights: list[str]
    min_dte: int
    max_dte: int
    allowed_underlyings: list[str]
    trading_start: str
    trading_end: str
    force_exit_time: str
    timezone: str
    commission_per_contract_open: DecimalStr
    commission_per_contract_close: DecimalStr
    fees_per_contract: DecimalStr
    max_spread_pct: DecimalStr
    max_quote_age_seconds: int
    updated_at: datetime
    max_debit_note: str


class RiskProfileUpdate(BaseModel):
    """Partial update. Hard safety invariants (long-only, no naked shorts, no margin borrowing,
    no multi-leg) are NOT configurable and are enforced in code."""

    model_config = ConfigDict(extra="forbid")

    name: (
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
        | None
    ) = None
    account_type: OptionsAccountType | None = None
    starting_capital: Decimal | None = Field(default=None, gt=0, le=Decimal("10000000"))
    max_premium_per_trade: Decimal | None = Field(default=None, gt=0, le=Decimal("1000000"))
    preferred_premium_min: Decimal | None = Field(default=None, ge=0)
    preferred_premium_max: Decimal | None = Field(default=None, ge=0)
    max_contracts: int | None = Field(default=None, ge=1, le=100)
    max_loss_per_trade: Decimal | None = Field(default=None, gt=0)
    max_daily_loss: Decimal | None = Field(default=None, gt=0)
    max_trades_per_day: int | None = Field(default=None, ge=0, le=100)
    max_paper_trades_per_day: int | None = Field(default=None, ge=0, le=100)
    max_open_positions: int | None = Field(default=None, ge=0, le=50)
    max_consecutive_losses: int | None = Field(default=None, ge=1, le=50)
    allow_overnight: bool | None = None
    allow_0dte: bool | None = None
    settled_cash_only: bool | None = None
    allowed_rights: list[Literal["call", "put"]] | None = Field(default=None, min_length=1)
    min_dte: int | None = Field(default=None, ge=0, le=730)
    max_dte: int | None = Field(default=None, ge=0, le=730)
    allowed_underlyings: list[str] | None = Field(default=None, min_length=1, max_length=30)
    trading_start: HHMM | None = None
    trading_end: HHMM | None = None
    force_exit_time: HHMM | None = None
    timezone: Annotated[str, StringConstraints(max_length=64)] | None = None
    commission_per_contract_open: Decimal | None = Field(default=None, ge=0, le=Decimal("50"))
    commission_per_contract_close: Decimal | None = Field(default=None, ge=0, le=Decimal("50"))
    fees_per_contract: Decimal | None = Field(default=None, ge=0, le=Decimal("50"))
    max_spread_pct: Decimal | None = Field(default=None, gt=0, le=100)
    max_quote_age_seconds: int | None = Field(default=None, ge=1, le=300)


class WatchlistOut(BaseModel):
    symbols: list[str]


class WatchlistUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    symbols: list[str] = Field(min_length=1, max_length=30)


class KillSwitchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=255)]


class KillSwitchOut(BaseModel):
    active: bool
    reason: str | None
    activated_at: datetime | None
    note: str = (
        "Blocks ALL new automated options entries. Exits / position management remain allowed. "
        "Does not affect the Scalping environment."
    )


class OverviewOut(BaseModel):
    trading_mode: OptionsTradingMode
    server_live_trading_enabled: bool
    connected: bool
    broker: str | None
    environment: OptionsEnvironment | None
    broker_account_number: str | None
    account_type: OptionsAccountType | None
    brokerage_status: str
    last_validated_at: datetime | None
    balances_as_of: datetime | None
    account_equity: DecimalStr | None
    cash_balance: DecimalStr | None
    settled_cash_estimate: DecimalStr | None
    derivative_buying_power: DecimalStr | None
    open_positions: int | None
    realized_pnl_today: DecimalStr | None
    unrealized_pnl: DecimalStr | None
    fees_today: DecimalStr | None
    trades_today: int | None
    win_rate: DecimalStr | None
    profit_factor: DecimalStr | None
    max_drawdown_pct: DecimalStr | None
    daily_loss_limit: DecimalStr
    daily_risk_used: DecimalStr
    max_trades_per_day: int
    market_status: str
    data_connection_status: str
    kill_switch_active: bool
    kill_switch_reason: str | None
    starting_capital: DecimalStr
    notes: list[str]


# ----------------------------------------------------------- M3 Scanner & Chain


class UnderlyingScanOut(BaseModel):
    symbol: str
    underlying_price: DecimalStr | None
    bid: DecimalStr | None
    ask: DecimalStr | None
    daily_change_pct: DecimalStr | None
    vwap: DecimalStr | None
    ema_9: DecimalStr | None
    ema_20: DecimalStr | None
    relative_volume: DecimalStr | None
    atr_14: DecimalStr | None
    support_level: DecimalStr | None
    resistance_level: DecimalStr | None
    market_direction: str
    trend_strength: int
    breakout_signal: str
    market_regime: str
    bars_count: int
    as_of: datetime | None
    data_source: str


class ScannerResponseOut(BaseModel):
    data_status: str
    scanned_at: datetime
    items: list[UnderlyingScanOut]


class EnrichedOptionLegOut(BaseModel):
    occ_symbol: str
    streamer_symbol: str | None
    underlying_symbol: str
    expiration: date
    days_to_expiration: int
    right: OptionRight
    strike: DecimalStr
    multiplier: int
    bid: DecimalStr | None
    ask: DecimalStr | None
    mid: DecimalStr | None
    last: DecimalStr | None
    spread: DecimalStr | None
    spread_pct: DecimalStr | None
    volume: DecimalStr | None
    open_interest: DecimalStr | None
    implied_volatility: DecimalStr | None
    delta: DecimalStr | None
    gamma: DecimalStr | None
    theta: DecimalStr | None
    vega: DecimalStr | None
    intrinsic_value: DecimalStr | None
    extrinsic_value: DecimalStr | None
    breakeven_price: DecimalStr | None
    total_debit: DecimalStr | None
    estimated_open_fees: DecimalStr
    total_entry_cost: DecimalStr | None
    quote_fresh: bool
    quote_executable: bool
    quote_age_seconds: float | None
    freshness_reasons: list[str]
    affordable: bool
    profile_eligible: bool
    ineligible_reasons: list[str]


class EnrichedStrikeRowOut(BaseModel):
    strike: DecimalStr
    strike_distance_pct: DecimalStr | None
    call: EnrichedOptionLegOut | None
    put: EnrichedOptionLegOut | None


class EnrichedChainOut(BaseModel):
    underlying_symbol: str
    underlying_price: DecimalStr | None
    shares_per_contract: int
    selected_expiration: date | None
    days_to_expiration: int | None
    available_expirations: list[ChainExpirationSummaryOut]
    rows: list[EnrichedStrikeRowOut]
    available_capital: DecimalStr
    max_debit_limit: DecimalStr
    data_status: str
    pricing_notice: str = (
        "Executable entry prices use current ASK quotes only after freshness validation. "
        "Last-traded prices are informational and never treated as executable."
    )


# --------------------------------------------------- M4 Selection & Pre-Trade Risk


class ScoringWeightsPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    liquidity: Decimal = Field(default=Decimal("20"), ge=0, le=100)
    spread: Decimal = Field(default=Decimal("20"), ge=0, le=100)
    strategy_alignment: Decimal = Field(default=Decimal("20"), ge=0, le=100)
    delta_suitability: Decimal = Field(default=Decimal("15"), ge=0, le=100)
    affordability: Decimal = Field(default=Decimal("15"), ge=0, le=100)
    iv_suitability: Decimal = Field(default=Decimal("10"), ge=0, le=100)


class ScoringWeightsOut(BaseModel):
    liquidity: DecimalStr
    spread: DecimalStr
    strategy_alignment: DecimalStr
    delta_suitability: DecimalStr
    affordability: DecimalStr
    iv_suitability: DecimalStr
    empirically_validated: bool
    validation_note: str = (
        "Default heuristic weights — not yet empirically calibrated against qualified historical "
        "options chain backtests."
    )


class CalibrateWeightsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    underlyings: list[str] | None = None
    lookback_days: int = Field(default=30, ge=1, le=365)
    apply_if_validated: bool = True


class CalibrateWeightsOut(BaseModel):
    weights: ScoringWeightsOut
    empirically_validated: bool
    snapshots_evaluated: int
    contracts_evaluated: int
    train_snapshots: int
    oos_snapshots: int
    baseline_oos_edge_pct: DecimalStr
    calibrated_oos_edge_pct: DecimalStr
    applied: bool
    validation_note: str


class RiskCheckOut(BaseModel):
    name: str
    verdict: str
    passed: bool
    message: str
    details: dict[str, Any]


class RiskValidationOut(BaseModel):
    approved: bool
    halt: bool
    estimated_debit: DecimalStr
    estimated_fees: DecimalStr
    total_cost: DecimalStr
    max_possible_loss: DecimalStr
    planned_loss: DecimalStr
    stop_disclaimer: str
    checks: list[RiskCheckOut]
    reasons: list[str]


class RankedContractOut(BaseModel):
    contract: EnrichedOptionLegOut
    total_score: DecimalStr
    component_scores: dict[str, DecimalStr]
    weighted_contributions: dict[str, DecimalStr]
    risk_validation: RiskValidationOut


class ContractRankRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    underlying: Annotated[
        str, StringConstraints(strip_whitespace=True, to_upper=True, min_length=1, max_length=10)
    ]
    expiration: date | None = None
    right: OptionRight | None = None
    signal_quality: Decimal = Field(default=Decimal("0.75"), ge=0, le=1)
    planned_stop_loss_pct: Decimal | None = Field(default=Decimal("30"), gt=0, lt=100)
    weights: ScoringWeightsPayload | None = None
    refresh_live: bool = True
    top_n: int = Field(default=10, ge=1, le=50)


class ContractRankResponseOut(BaseModel):
    underlying_symbol: str
    evaluated_count: int
    eligible_count: int
    rejected_count: int
    rejection_counts: dict[str, int]
    weights: ScoringWeightsOut
    ranked: list[RankedContractOut]


class QuoteOverrideIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    bid: Decimal = Field(ge=0)
    ask: Decimal = Field(ge=0)
    last: Decimal | None = Field(default=None, ge=0)
    age_seconds: float = Field(default=0.5, ge=0, le=86400)


class RiskValidateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    occ_symbol: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=15, max_length=32)
    ]
    action: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=3, max_length=32)
    ] = "buy_to_open"
    order_type: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=3, max_length=16)
    ] = "limit"
    quantity: int = Field(default=1, ge=0, le=1000)
    limit_price: Decimal = Field(gt=0, le=Decimal("10000"))
    planned_stop_loss_pct: Decimal | None = Field(default=Decimal("30"), gt=0, lt=100)
    leg_count: int = Field(default=1, ge=1, le=8)
    use_margin: bool = False
    quote_override: QuoteOverrideIn | None = None


# --------------------------------------------------- M5 OMS, Positions & Paper


class OrderPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    occ_symbol: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=15, max_length=32)
    ]
    action: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=3, max_length=32)
    ] = "buy_to_open"
    order_type: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=3, max_length=16)
    ] = "limit"
    time_in_force: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=3, max_length=8)
    ] = "day"
    quantity: int = Field(default=1, ge=1, le=100)
    limit_price: Decimal = Field(gt=0, le=Decimal("10000"))
    leg_count: int = Field(default=1, ge=1, le=8)
    use_margin: bool = False
    auto_exercise: bool = False
    planned_stop_loss_pct: Decimal | None = Field(default=Decimal("30"), gt=0, lt=100)


class OrderPreviewOut(BaseModel):
    trading_mode: OptionsTradingMode
    occ_symbol: str
    underlying_symbol: str
    option_right: OptionRight
    strike: DecimalStr
    expiration_date: str
    days_to_expiration: int
    action: OptionsOrderAction
    quantity: int
    limit_price: DecimalStr
    bid: DecimalStr | None
    ask: DecimalStr | None
    risk_validation: RiskValidationOut
    preview_token: str | None
    preview_expires_at: datetime | None


class OrderSubmitRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    occ_symbol: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=15, max_length=32)
    ]
    action: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=3, max_length=32)
    ] = "buy_to_open"
    order_type: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=3, max_length=16)
    ] = "limit"
    time_in_force: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=3, max_length=8)
    ] = "day"
    quantity: int = Field(default=1, ge=1, le=100)
    limit_price: Decimal = Field(gt=0, le=Decimal("10000"))
    idempotency_key: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=4, max_length=64)
    ]
    preview_token: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=10, max_length=512)
    ]
    confirmed: bool
    profit_target_pct: Decimal | None = Field(default=Decimal("25"), gt=0, le=500)
    stop_threshold_pct: Decimal | None = Field(default=Decimal("30"), gt=0, lt=100)
    underlying_invalidation_price: Decimal | None = Field(default=None, gt=0)
    max_hold_minutes: int | None = Field(default=120, ge=1, le=1440)


class OrderModifyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    limit_price: Decimal = Field(gt=0, le=Decimal("10000"))


class OptionsOrderOut(BaseModel):
    id: uuid.UUID
    trading_mode: OptionsTradingMode
    client_order_id: str
    broker_order_id: str | None
    occ_symbol: str
    underlying_symbol: str
    option_right: OptionRight
    strike: DecimalStr
    expiration_date: date
    multiplier: int
    action: OptionsOrderAction
    order_type: OptionsOrderType
    time_in_force: OptionsTimeInForce
    quantity: int
    filled_quantity: int
    limit_price: DecimalStr
    avg_fill_price: DecimalStr | None
    estimated_fees: DecimalStr
    realized_fees: DecimalStr
    status: OptionsOrderStatus
    rejection_reason: str | None
    profit_target_pct: DecimalStr | None
    stop_threshold_pct: DecimalStr | None
    underlying_invalidation_price: DecimalStr | None
    max_hold_minutes: int | None
    submitted_at: datetime | None
    completed_at: datetime | None
    created_at: datetime
    updated_at: datetime
    idempotent_replay: bool = False


class OptionsOrderEventOut(BaseModel):
    id: uuid.UUID
    from_status: str | None
    to_status: str
    event_type: str
    message: str | None
    payload: dict[str, Any]
    created_at: datetime


class OptionsFillOut(BaseModel):
    id: uuid.UUID
    trading_mode: OptionsTradingMode
    broker_fill_id: str | None
    occ_symbol: str
    action: OptionsOrderAction
    quantity: int
    fill_price: DecimalStr
    commission: DecimalStr
    regulatory_fees: DecimalStr
    slippage: DecimalStr
    filled_at: datetime


class OrderDetailOut(BaseModel):
    order: OptionsOrderOut
    events: list[OptionsOrderEventOut]
    fills: list[OptionsFillOut]


class OptionsPositionOut(BaseModel):
    id: uuid.UUID
    trading_mode: OptionsTradingMode
    occ_symbol: str
    underlying_symbol: str
    option_right: OptionRight
    strike: DecimalStr
    expiration_date: date
    multiplier: int
    status: OptionsPositionStatus
    quantity: int
    initial_quantity: int
    avg_entry_price: DecimalStr
    current_bid: DecimalStr | None
    current_ask: DecimalStr | None
    current_mark: DecimalStr | None
    entry_fees: DecimalStr
    exit_fees: DecimalStr
    realized_pnl: DecimalStr
    unrealized_pnl: DecimalStr
    profit_target_pct: DecimalStr | None
    stop_threshold_pct: DecimalStr | None
    underlying_invalidation_price: DecimalStr | None
    max_hold_minutes: int | None
    opened_at: datetime
    closed_at: datetime | None
    close_reason: str | None


class PositionCloseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    limit_price: Decimal | None = Field(default=None, gt=0, le=Decimal("10000"))
    quantity: int | None = Field(default=None, ge=1, le=100)


class OptionsTradeOut(BaseModel):
    id: uuid.UUID
    trading_mode: OptionsTradingMode
    position_id: uuid.UUID | None
    occ_symbol: str
    underlying_symbol: str
    option_right: OptionRight
    strike: DecimalStr
    expiration_date: date
    multiplier: int
    quantity: int
    entry_price: DecimalStr
    exit_price: DecimalStr
    gross_pnl: DecimalStr
    total_fees: DecimalStr
    net_pnl: DecimalStr
    return_pct: DecimalStr
    opened_at: datetime
    closed_at: datetime
    exit_reason: str


class OptionsRiskEventOut(BaseModel):
    id: uuid.UUID
    trading_mode: OptionsTradingMode
    order_id: uuid.UUID | None
    occ_symbol: str
    action: str
    approved: bool
    halt: bool
    estimated_debit: DecimalStr
    estimated_fees: DecimalStr
    max_possible_loss: DecimalStr
    failed_checks: list[str]
    created_at: datetime


class PaperAccountOut(BaseModel):
    id: uuid.UUID
    starting_capital: DecimalStr
    cash_balance: DecimalStr
    settled_cash: DecimalStr
    unsettled_proceeds: DecimalStr
    reserved_cash: DecimalStr
    available_settled_cash: DecimalStr
    total_equity: DecimalStr
    unrealized_pnl: DecimalStr
    realized_pnl_today: DecimalStr
    realized_pnl_total: DecimalStr
    total_fees_paid: DecimalStr
    slippage_bps: DecimalStr
    open_positions_count: int
    working_orders_count: int
    trades_today: int
    reset_count: int
    last_settlement_date: date | None
    isolation_note: str = (
        "Options Paper Account is completely isolated from scalping paper bots and cannot "
        "submit live brokerage orders."
    )


class PaperResetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    starting_capital: Decimal | None = Field(default=None, gt=0, le=Decimal("1000000"))
    slippage_bps: Decimal | None = Field(default=None, ge=0, le=1000)


class PositionDiscrepancyOut(BaseModel):
    occ_symbol: str
    discrepancy_type: str
    local_quantity: int
    broker_quantity: int
    detail: str


class ReconciliationReportOut(BaseModel):
    checked_at: datetime
    orders_checked: int
    unknown_orders_resolved: int
    orders_updated: int
    unresolved_unknown_order_ids: list[str]
    positions_matched: int
    position_discrepancies: list[PositionDiscrepancyOut]


# --------------------------------------------------- M6 Strategy Engine


class StrategyMetricsOut(BaseModel):
    signals_count: int
    trades_count: int
    win_rate: DecimalStr | None
    net_pnl: DecimalStr
    profit_factor: DecimalStr | None
    avg_return_pct: DecimalStr | None


class OptionsStrategyVersionOut(BaseModel):
    id: uuid.UUID
    strategy_id: uuid.UUID
    version: int
    parameters: dict[str, Any]
    entry_rules: dict[str, Any]
    exit_rules: dict[str, Any]
    backtest_config: dict[str, Any]
    notes: str | None
    created_at: datetime


class OptionsStrategyOut(BaseModel):
    id: uuid.UUID
    name: str
    strategy_kind: OptionsStrategyKind
    description: str
    timeframe: str
    enabled_paper: bool
    enabled_live: bool
    is_experimental: bool
    active_version: int
    underlyings: list[str]
    risk_overrides: dict[str, Any]
    parameters: dict[str, Any]
    entry_rules: dict[str, Any]
    exit_rules: dict[str, Any]
    backtest_config: dict[str, Any]
    metrics: StrategyMetricsOut
    created_at: datetime
    updated_at: datetime


class StrategyCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=120)]
    strategy_kind: OptionsStrategyKind = OptionsStrategyKind.VWAP_BREAKOUT_RETEST
    description: str = Field(default="", max_length=512)
    timeframe: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=2, max_length=8)
    ] = "5m"
    underlyings: list[str] | None = None
    parameters: dict[str, Any] = Field(default_factory=dict)
    entry_rules: dict[str, Any] = Field(default_factory=dict)
    exit_rules: dict[str, Any] = Field(default_factory=dict)
    risk_overrides: dict[str, Any] = Field(default_factory=dict)
    backtest_config: dict[str, Any] = Field(default_factory=dict)


class StrategyUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, max_length=120)
    description: str | None = Field(default=None, max_length=512)
    timeframe: str | None = Field(default=None, max_length=8)
    underlyings: list[str] | None = None
    risk_overrides: dict[str, Any] | None = None
    parameters: dict[str, Any] | None = None
    entry_rules: dict[str, Any] | None = None
    exit_rules: dict[str, Any] | None = None
    backtest_config: dict[str, Any] | None = None
    notes: str | None = Field(default=None, max_length=255)


class StrategyCloneRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    new_name: str | None = Field(default=None, max_length=120)


class StrategyToggleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: OptionsTradingMode = OptionsTradingMode.PAPER
    confirmed_live: bool = False


class PromoteTournamentVariantRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    variant_label: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=2, max_length=120)
    ]
    parameters: dict[str, Any] = Field(default_factory=dict)
    exit_rules: dict[str, Any] = Field(default_factory=dict)
    underlyings: list[str] | None = None


class OptionsSignalOut(BaseModel):
    id: uuid.UUID
    strategy_id: uuid.UUID | None
    strategy_version: int | None
    underlying_symbol: str
    direction: OptionRight
    occ_symbol: str | None
    signal_quality: DecimalStr
    underlying_price: DecimalStr
    rationale: dict[str, Any]
    created_at: datetime


class OptionsSignalDiagnosticsOut(BaseModel):
    evaluated_signals: int
    outcomes: dict[str, int]
    ml_statuses: dict[str, int]
    top_rejection_reasons: dict[str, int]
    by_underlying: dict[str, dict[str, int]]


# --------------------------------------------------- M7 Backtesting, Journal & Performance


class BacktestCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    strategy_id: uuid.UUID | None = None
    strategy_kind: OptionsStrategyKind | None = None
    strategy_version: int | None = Field(default=None, ge=1)
    underlyings: list[str] | None = None
    start_date: date
    end_date: date
    min_dte: int | None = Field(default=None, ge=0, le=365)
    max_dte: int | None = Field(default=None, ge=0, le=365)
    starting_capital: Decimal = Field(default=Decimal("1000"), gt=0, le=Decimal("1000000"))
    max_premium_per_trade: Decimal | None = Field(default=None, gt=0, le=Decimal("1000000"))
    slippage_bps: Decimal = Field(default=Decimal("25"), ge=0, le=1000)
    refresh_live_bars: bool = False


class BacktestRunOut(BaseModel):
    id: uuid.UUID
    strategy_id: uuid.UUID | None
    strategy_version: int
    strategy_kind: OptionsStrategyKind
    underlyings: list[str]
    start_date: date
    end_date: date
    min_dte: int
    max_dte: int
    starting_capital: DecimalStr
    slippage_bps: DecimalStr
    data_quality: str
    is_approximation: bool
    data_quality_notice: str
    status: str
    trades_count: int
    win_rate: DecimalStr | None
    avg_return_pct: DecimalStr | None
    avg_win: DecimalStr | None
    avg_loss: DecimalStr | None
    profit_factor: DecimalStr | None
    max_drawdown_pct: DecimalStr
    expectancy: DecimalStr | None
    sharpe_ratio: DecimalStr | None
    total_fees: DecimalStr
    total_slippage: DecimalStr
    net_pnl: DecimalStr
    ending_equity: DecimalStr
    equity_curve: list[dict[str, Any]]
    trades_ledger: list[dict[str, Any]]
    created_at: datetime


class WalkForwardTournamentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    strategy_kinds: list[OptionsStrategyKind] | None = None
    underlyings: list[str] | None = None
    start_date: date
    end_date: date
    min_dte: int | None = Field(default=None, ge=0, le=365)
    max_dte: int | None = Field(default=None, ge=0, le=365)
    starting_capital: Decimal = Field(default=Decimal("100"), gt=0, le=Decimal("1000000"))
    max_premium_per_trade: Decimal | None = Field(default=None, gt=0, le=Decimal("1000000"))
    slippage_bps: Decimal = Field(default=Decimal("25"), ge=0, le=1000)
    train_ratio: float = Field(default=0.70, ge=0.50, le=0.85)
    purge_bars: int = Field(default=2, ge=1, le=20)
    persist_winner_run: bool = True
    refresh_live_bars: bool = False


class TournamentEntryOut(BaseModel):
    rank: int
    strategy_id: uuid.UUID | None
    strategy_kind: OptionsStrategyKind
    variant_label: str
    parameters: dict[str, Any]
    exit_rules: dict[str, Any]
    tournament_score: DecimalStr
    data_quality: str
    is_approximation: bool
    train_trades: int
    train_net_pnl: DecimalStr
    train_expectancy: DecimalStr | None
    train_win_rate: DecimalStr | None
    oos_trades: int
    oos_net_pnl: DecimalStr
    oos_expectancy: DecimalStr | None
    oos_win_rate: DecimalStr | None
    oos_profit_factor: DecimalStr | None
    oos_max_drawdown_pct: DecimalStr
    oos_total_fees: DecimalStr
    oos_fee_drag_pct: DecimalStr | None


class WalkForwardTournamentOut(BaseModel):
    data_quality: str
    is_approximation: bool
    data_quality_notice: str
    underlyings: list[str]
    train_bar_count: int
    oos_bar_count: int
    purge_bars: int
    train_start_ts: datetime | None
    train_end_ts: datetime | None
    oos_start_ts: datetime | None
    oos_end_ts: datetime | None
    candidates_evaluated: int
    persisted_winner_run_id: uuid.UUID | None
    entries: list[TournamentEntryOut]


class JournalEntryCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    trade_id: uuid.UUID | None = None
    position_id: uuid.UUID | None = None
    occ_symbol: str | None = Field(default=None, max_length=32)
    setup_tag: str | None = Field(default=None, max_length=64)
    emotion_tag: str | None = Field(default=None, max_length=32)
    rating: int | None = Field(default=None, ge=1, le=5)
    notes: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
    lessons_learned: str | None = Field(default=None, max_length=2000)
    adhered_to_plan: bool = True


class JournalEntryOut(BaseModel):
    id: uuid.UUID
    trade_id: uuid.UUID | None
    position_id: uuid.UUID | None
    occ_symbol: str | None
    setup_tag: str | None
    emotion_tag: str | None
    rating: int | None
    notes: str
    lessons_learned: str | None
    adhered_to_plan: bool
    created_at: datetime
    updated_at: datetime


class HistoricalQuoteImportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    format: Literal["csv", "jsonl", "json"] = "csv"
    payload: Annotated[str, StringConstraints(min_length=10, max_length=2_100_000)]
    source: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=2, max_length=16)
    ] = "imported"
    derive_underlying_bars: bool = True


class HistoricalQuoteImportOut(BaseModel):
    contracts_upserted: int
    quotes_upserted: int
    bars_derived: int
    skipped_invalid_rows: int
    underlyings: list[str]
    min_ts: datetime | None
    max_ts: datetime | None
    rejection_reasons: dict[str, int]


class QuoteArchiveCoverageOut(BaseModel):
    underlying_symbol: str
    distinct_contracts: int
    quote_rows: int
    min_ts: datetime
    max_ts: datetime


class FeeDragAttributionOut(BaseModel):
    avg_fee_per_trade: DecimalStr
    fee_to_gross_win_pct: DecimalStr | None
    fee_pct_of_starting_capital: DecimalStr
    breakeven_win_rate_after_fees_pct: DecimalStr | None


class StrategyPerformanceAttributionOut(BaseModel):
    strategy_id: str | None
    strategy_name: str
    trades: int
    win_rate: str
    gross_pnl: str
    total_fees: str
    net_pnl: str
    expectancy: str
    fee_drag_pct: str | None


class PerformanceSnapshotOut(BaseModel):
    id: uuid.UUID
    trading_mode: OptionsTradingMode
    snapshot_date: date
    equity: DecimalStr
    cash_balance: DecimalStr
    realized_pnl_day: DecimalStr
    unrealized_pnl: DecimalStr
    fees_day: DecimalStr
    trades_count: int
    win_rate: DecimalStr | None
    profit_factor: DecimalStr | None
    max_drawdown_pct: DecimalStr
    created_at: datetime


class OptionsPerformanceOut(BaseModel):
    trading_mode: OptionsTradingMode
    starting_capital: DecimalStr
    current_equity: DecimalStr
    net_pnl: DecimalStr
    gross_pnl: DecimalStr
    total_fees: DecimalStr
    trades_count: int
    win_rate: DecimalStr | None
    avg_return_pct: DecimalStr | None
    avg_win: DecimalStr | None
    avg_loss: DecimalStr | None
    profit_factor: DecimalStr | None
    expectancy: DecimalStr | None
    sharpe_ratio: DecimalStr | None
    max_drawdown_pct: DecimalStr
    by_underlying: dict[str, dict[str, Any]]
    by_exit_reason: dict[str, int]
    equity_curve: list[dict[str, str]]
    fee_drag: FeeDragAttributionOut
    by_strategy: list[StrategyPerformanceAttributionOut] = Field(default_factory=list)
    daily_snapshots: list[PerformanceSnapshotOut] = Field(default_factory=list)


# --------------------------------------------------- M8 AI/ML Research & Grounded GenAI


class MlExperimentCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=120)]
    task_type: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=3, max_length=48)
    ] = "breakout_probability"
    algorithm: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=3, max_length=32)
    ] = "logistic_regression"
    underlyings: list[str] | None = None
    features: list[str] | None = None
    hyperparameters: dict[str, Any] = Field(default_factory=dict)
    cv_splits: int = Field(default=4, ge=2, le=10)
    purge_bars: int = Field(default=3, ge=1, le=30)
    horizon_bars: int = Field(default=3, ge=1, le=20)
    register_model: bool = True
    refresh_live_bars: bool = False


class MlExperimentOut(BaseModel):
    id: uuid.UUID
    name: str
    task_type: str
    algorithm: str
    underlyings: list[str]
    features: list[str]
    hyperparameters: dict[str, Any]
    cv_splits: int
    purge_bars: int
    status: str
    metrics_in_sample: dict[str, Any]
    metrics_out_of_sample: dict[str, Any]
    notes: str | None
    registered_model_id: uuid.UUID | None = None
    created_at: datetime


class MlModelOut(BaseModel):
    id: uuid.UUID
    experiment_id: uuid.UUID
    name: str
    version: int
    task_type: str
    algorithm: str
    features: list[str]
    feature_importances: dict[str, Any]
    oos_accuracy: DecimalStr
    oos_brier: DecimalStr
    validated: bool
    disclaimer: str
    created_at: datetime


class MlModelDeployRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_environment: OptionsTradingMode = OptionsTradingMode.PAPER
    confirmed_live_approval: bool = False
    approval_note: str | None = Field(default=None, max_length=255)


class MlModelDeploymentOut(BaseModel):
    id: uuid.UUID
    model_id: uuid.UUID
    target_environment: OptionsTradingMode
    active: bool
    approval_note: str | None
    deployed_at: datetime
    deactivated_at: datetime | None


class MlModelHealthOut(BaseModel):
    model_id: uuid.UUID
    model_name: str
    model_version: int
    task_type: str
    target_environment: str
    active: bool
    evaluated_at: datetime
    status: Literal["healthy", "warning", "fallback_rules_only", "insufficient_data"]
    fallback_to_rules_only: bool
    evaluation_samples: int
    realized_samples: int
    max_feature_psi: float
    prediction_psi: float
    oos_brier_baseline: float
    realized_brier: float | None
    brier_ceiling: float
    feature_psi: dict[str, float]
    drifted_features: list[str]
    reasons: list[str]


class ChampionChallengerCandidateOut(BaseModel):
    algorithm: str
    experiment_id: uuid.UUID
    oos_accuracy: float
    oos_brier: float
    validated: bool


class ChampionChallengerRetrainRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=120)] = (
        "RTH Multi-Symbol Breakout Scorer"
    )
    task_type: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=3, max_length=48)
    ] = "breakout_probability"
    algorithms: list[str] | None = None
    underlyings: list[str] | None = None
    features: list[str] | None = None
    cv_splits: int = Field(default=4, ge=2, le=10)
    purge_bars: int = Field(default=3, ge=1, le=20)
    min_brier_improvement: float = Field(default=0.002, ge=0.0, le=0.25)
    auto_deploy_paper: bool = True
    refresh_live_bars: bool = False


class ChampionChallengerRetrainOut(BaseModel):
    evaluated_at: datetime
    task_type: str
    underlyings: list[str]
    sample_count: int
    champion_model_id: uuid.UUID | None
    champion_model_name: str | None
    champion_oos_brier: float | None
    champion_fallback_active: bool
    winner_algorithm: str
    winner_model_id: uuid.UUID
    winner_model_name: str
    winner_model_version: int
    winner_oos_brier: float
    winner_oos_accuracy: float
    winner_validated: bool
    promoted_to_paper: bool
    promotion_reason: str
    candidates: list[ChampionChallengerCandidateOut]


class GenAiQueryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    report_type: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=3, max_length=40)
    ] = "history_query"
    prompt: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=2, max_length=1000)
    ] = "Summarize my options trading performance and risk warnings."


class GenAiQueryOut(BaseModel):
    report_type: str
    answer: str
    citations: dict[str, Any]
    risk_warnings: list[str]
    order_authority: str


# --------------------------------------------------- M9 Live Gate & Health


class EnableLiveOptionsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confirmation_phrase: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=5, max_length=80)
    ]
    confirmed: bool
    override_paper_soak: bool = False


class ReadinessGateOut(BaseModel):
    name: str
    label: str
    category: str
    passed: bool
    current_value: str
    required_value: str
    detail: str


class OptionsLiveReadinessOut(BaseModel):
    evaluated_at: datetime
    ready_for_live: bool
    soak_ready: bool
    passed_count: int
    total_count: int
    min_required_paper_trades: int
    completed_paper_trades: int
    paper_net_pnl: DecimalStr
    paper_net_expectancy: DecimalStr | None
    paper_profit_factor: DecimalStr | None
    paper_fee_drag_pct: DecimalStr | None
    worst_daily_paper_pnl: DecimalStr
    max_daily_loss_limit: DecimalStr
    gates: list[ReadinessGateOut]
    blocking_reasons: list[str]
    summary_note: str


class OptionsDailyDigestRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_date: date | None = None
    send_email: bool = True
    force: bool = True


class OptionsDailyDigestOut(BaseModel):
    session_date: str
    generated_at: str
    equity: str
    realized_pnl_day: str
    fees_day: str
    trades_day: int
    readiness_passed_count: int
    readiness_total_count: int
    ready_for_live: bool
    soak_ready: bool
    completed_paper_trades: int
    min_required_paper_trades: int
    paper_net_pnl: str
    paper_net_expectancy: str | None = None
    paper_fee_drag_pct: str | None = None
    blocking_reasons: list[str] = Field(default_factory=list)
    weights_empirically_validated: bool
    calibration_snapshots: int
    calibrated_oos_edge_pct: str | None = None
    ml_status: str
    ml_fallback_active: bool = False
    ml_max_feature_psi: float = 0.0
    ml_realized_brier: float | None = None
    tournament_data_quality: str
    tournament_is_approximation: bool
    tournament_underlyings: list[str] = Field(default_factory=list)
    tournament_top_variant: str | None = None
    tournament_top_strategy_kind: str | None = None
    tournament_top_oos_net_pnl: str | None = None
    tournament_top_oos_trades: int = 0
    email_delivered: bool = False


class OptionsHealthOut(BaseModel):
    status: str
    options_live_trading_enabled: bool
    scalping_live_trading_enabled: bool
    market_status: str
    cached_option_quotes: int
    last_dxlink_event_at: datetime | None
    account_streamer_up: bool = False
    subscribed_accounts: list[str] = Field(default_factory=list)
    last_account_event_at: datetime | None = None
    last_reconciled_at: datetime | None = None
    position_discrepancies_count: int = 0
    unresolved_unknown_orders_count: int = 0
    required_confirmation_phrase: str
