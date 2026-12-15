"""Options domain ORM models (``options_*`` tables). No scalping table is reused or altered.

Registered on the shared declarative ``Base`` (shared infrastructure) so a single Alembic
history manages the schema, but every table, constraint and index is options-specific.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from scalper.db.base import Base, CreatedAt, Timestamps, UUIDPk, str_enum
from scalper.options.domain.enums import (
    OptionRight,
    OptionsAccountStatus,
    OptionsAccountType,
    OptionsEnvironment,
    OptionsKillSwitchScope,
    OptionsOrderAction,
    OptionsOrderStatus,
    OptionsOrderType,
    OptionsPositionStatus,
    OptionsStrategyKind,
    OptionsTimeInForce,
    OptionsTradingMode,
)

# ---------------------------------------------------------------- 0014: core


class OptionsBrokerageAccount(UUIDPk, Timestamps, Base):
    """A user's connection to an options brokerage (one per broker/environment/label)."""

    __tablename__ = "options_brokerage_accounts"
    __table_args__ = (
        UniqueConstraint("user_id", "broker", "environment", "label"),
        CheckConstraint(
            "NOT live_enabled OR trading_mode = 'live'", name="live_enabled_requires_live_mode"
        ),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    broker: Mapped[str] = mapped_column(String(32), nullable=False)
    environment: Mapped[OptionsEnvironment] = mapped_column(
        str_enum(OptionsEnvironment, "options_environment"), nullable=False
    )
    label: Mapped[str] = mapped_column(String(64), nullable=False, default="default")
    status: Mapped[OptionsAccountStatus] = mapped_column(
        str_enum(OptionsAccountStatus, "options_account_status"),
        nullable=False,
        default=OptionsAccountStatus.PENDING_VALIDATION,
    )
    broker_account_number: Mapped[str | None] = mapped_column(String(32))
    account_type: Mapped[OptionsAccountType | None] = mapped_column(
        str_enum(OptionsAccountType, "options_account_type")
    )
    trading_mode: Mapped[OptionsTradingMode] = mapped_column(
        str_enum(OptionsTradingMode, "options_trading_mode"),
        nullable=False,
        default=OptionsTradingMode.PAPER,
    )
    # Live order submission additionally requires SCALPER_OPTIONS_LIVE_TRADING_ENABLED and a
    # separate explicit authorization flow (options OMS milestone). Always False on connect.
    live_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    live_enabled_at: Mapped[datetime | None]
    live_enabled_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    available_accounts: Mapped[list[Any]] = mapped_column(default=list, nullable=False)
    permissions: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    last_validated_at: Mapped[datetime | None]
    last_error: Mapped[str | None] = mapped_column(String(512))


class OptionsBrokerageCredential(UUIDPk, Timestamps, Base):
    """Envelope-encrypted OAuth client id / client secret / refresh token (KeyRing)."""

    __tablename__ = "options_brokerage_credentials"

    account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("options_brokerage_accounts.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    client_id_ciphertext: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    client_secret_ciphertext: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    refresh_token_ciphertext: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    data_key_wrapped: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    master_key_version: Mapped[int] = mapped_column(nullable=False)
    key_hint: Mapped[str] = mapped_column(String(8), nullable=False)
    refresh_token_rotated_at: Mapped[datetime | None]
    revoked_at: Mapped[datetime | None]


class OptionsAccountSnapshot(UUIDPk, CreatedAt, Base):
    """Balances reported BY THE BROKER (source of truth), kept for reconciliation/analytics."""

    __tablename__ = "options_account_snapshots"
    __table_args__ = (
        Index("ix_options_account_snapshots_account_created", "account_id", "created_at"),
    )

    account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("options_brokerage_accounts.id", ondelete="CASCADE"), nullable=False
    )
    broker_account_number: Mapped[str] = mapped_column(String(32), nullable=False)
    cash_balance: Mapped[Decimal] = mapped_column(nullable=False)
    net_liquidating_value: Mapped[Decimal] = mapped_column(nullable=False)
    derivative_buying_power: Mapped[Decimal] = mapped_column(nullable=False)
    equity_buying_power: Mapped[Decimal] = mapped_column(nullable=False)
    cash_available_to_withdraw: Mapped[Decimal] = mapped_column(nullable=False)
    settled_cash_estimate: Mapped[Decimal] = mapped_column(nullable=False)
    raw: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)


class OptionsRiskProfile(UUIDPk, Timestamps, Base):
    """Options-only risk limits & account configuration (independent of scalping BotConfig).

    ``account_id IS NULL`` = the user's default (paper) profile.
    """

    __tablename__ = "options_risk_profiles"
    __table_args__ = (
        Index(
            "uq_options_risk_profiles_user_default",
            "user_id",
            unique=True,
            postgresql_where=text("account_id IS NULL"),
        ),
        CheckConstraint("starting_capital > 0", name="starting_capital_pos"),
        CheckConstraint("max_premium_per_trade > 0", name="max_premium_pos"),
        CheckConstraint(
            "preferred_premium_min >= 0 AND preferred_premium_min <= preferred_premium_max",
            name="preferred_premium_range",
        ),
        CheckConstraint("max_contracts BETWEEN 1 AND 100", name="max_contracts_range"),
        CheckConstraint("max_loss_per_trade > 0", name="max_loss_pos"),
        CheckConstraint("max_daily_loss > 0", name="max_daily_loss_pos"),
        CheckConstraint("max_trades_per_day BETWEEN 0 AND 100", name="max_trades_range"),
        CheckConstraint("max_open_positions BETWEEN 0 AND 50", name="max_open_range"),
        CheckConstraint("max_consecutive_losses BETWEEN 1 AND 50", name="max_consec_range"),
        CheckConstraint("min_dte >= 0 AND min_dte <= max_dte", name="dte_range"),
        CheckConstraint("max_spread_pct > 0 AND max_spread_pct <= 100", name="spread_range"),
        CheckConstraint("max_quote_age_seconds BETWEEN 1 AND 300", name="quote_age_range"),
        CheckConstraint(
            "commission_per_contract_open >= 0 AND commission_per_contract_close >= 0 "
            "AND fees_per_contract >= 0",
            name="fees_nonneg",
        ),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    account_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("options_brokerage_accounts.id", ondelete="CASCADE"), unique=True
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    account_type: Mapped[OptionsAccountType] = mapped_column(
        str_enum(OptionsAccountType, "options_profile_account_type"), nullable=False
    )
    starting_capital: Mapped[Decimal] = mapped_column(nullable=False)
    max_premium_per_trade: Mapped[Decimal] = mapped_column(nullable=False)
    preferred_premium_min: Mapped[Decimal] = mapped_column(nullable=False)
    preferred_premium_max: Mapped[Decimal] = mapped_column(nullable=False)
    max_contracts: Mapped[int] = mapped_column(Integer, nullable=False)
    max_loss_per_trade: Mapped[Decimal] = mapped_column(nullable=False)
    max_daily_loss: Mapped[Decimal] = mapped_column(nullable=False)
    max_trades_per_day: Mapped[int] = mapped_column(Integer, nullable=False)
    max_open_positions: Mapped[int] = mapped_column(Integer, nullable=False)
    max_consecutive_losses: Mapped[int] = mapped_column(Integer, nullable=False)
    allow_overnight: Mapped[bool] = mapped_column(Boolean, nullable=False)
    allow_0dte: Mapped[bool] = mapped_column(Boolean, nullable=False)
    settled_cash_only: Mapped[bool] = mapped_column(Boolean, nullable=False)
    allowed_rights: Mapped[list[Any]] = mapped_column(nullable=False)
    min_dte: Mapped[int] = mapped_column(Integer, nullable=False)
    max_dte: Mapped[int] = mapped_column(Integer, nullable=False)
    allowed_underlyings: Mapped[list[Any]] = mapped_column(nullable=False)
    trading_start: Mapped[str] = mapped_column(String(5), nullable=False)
    trading_end: Mapped[str] = mapped_column(String(5), nullable=False)
    force_exit_time: Mapped[str] = mapped_column(String(5), nullable=False)
    timezone: Mapped[str] = mapped_column(String(64), nullable=False)
    commission_per_contract_open: Mapped[Decimal] = mapped_column(nullable=False)
    commission_per_contract_close: Mapped[Decimal] = mapped_column(nullable=False)
    fees_per_contract: Mapped[Decimal] = mapped_column(nullable=False)
    max_spread_pct: Mapped[Decimal] = mapped_column(nullable=False)
    max_quote_age_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)


class OptionsKillSwitch(UUIDPk, Base):
    """Options-only emergency stop. Never affects scalping bots (and vice versa)."""

    __tablename__ = "options_kill_switches"
    __table_args__ = (
        Index(
            "uq_options_kill_switches_active",
            "user_id",
            "scope",
            text("coalesce(account_id, '00000000-0000-0000-0000-000000000000'::uuid)"),
            unique=True,
            postgresql_where=text("cleared_at IS NULL"),
        ),
        CheckConstraint(
            "(scope = 'user' AND account_id IS NULL) "
            "OR (scope = 'account' AND account_id IS NOT NULL)",
            name="scope_matches_account",
        ),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    scope: Mapped[OptionsKillSwitchScope] = mapped_column(
        str_enum(OptionsKillSwitchScope, "options_kill_switch_scope"), nullable=False
    )
    account_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("options_brokerage_accounts.id", ondelete="CASCADE")
    )
    reason: Mapped[str] = mapped_column(String(255), nullable=False)
    activated_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    activated_at: Mapped[datetime] = mapped_column(nullable=False)
    cleared_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    cleared_at: Mapped[datetime | None]


class OptionsWatchlistItem(UUIDPk, CreatedAt, Base):
    __tablename__ = "options_watchlist_items"
    __table_args__ = (UniqueConstraint("user_id", "symbol"),)

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    symbol: Mapped[str] = mapped_column(String(16), nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


# -------------------------------------------------------------- 0015: market


class OptionsInstrument(UUIDPk, Timestamps, Base):
    """Optionable underlying (ETF / equity) metadata."""

    __tablename__ = "options_instruments"

    symbol: Mapped[str] = mapped_column(String(16), nullable=False, unique=True)
    display_name: Mapped[str | None] = mapped_column(String(160))
    instrument_type: Mapped[str] = mapped_column(String(16), nullable=False, default="equity")
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    details: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)


class OptionsContract(UUIDPk, Timestamps, Base):
    """Option contract reference data (OCC symbology)."""

    __tablename__ = "options_contracts"
    __table_args__ = (
        Index("ix_options_contracts_underlying_exp", "underlying_symbol", "expiration_date"),
        CheckConstraint("strike > 0", name="strike_pos"),
        CheckConstraint("multiplier > 0", name="multiplier_pos"),
    )

    occ_symbol: Mapped[str] = mapped_column(String(32), nullable=False, unique=True)
    underlying_symbol: Mapped[str] = mapped_column(String(16), nullable=False)
    root_symbol: Mapped[str] = mapped_column(String(16), nullable=False)
    expiration_date: Mapped[date] = mapped_column(Date, nullable=False)
    option_right: Mapped[OptionRight] = mapped_column(
        str_enum(OptionRight, "option_right"), nullable=False
    )
    strike: Mapped[Decimal] = mapped_column(nullable=False)
    multiplier: Mapped[int] = mapped_column(Integer, nullable=False, default=100)
    exercise_style: Mapped[str | None] = mapped_column(String(16))
    streamer_symbol: Mapped[str | None] = mapped_column(String(48))
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    source_broker: Mapped[str] = mapped_column(String(32), nullable=False)


class OptionsMarketQuote(Base):
    """Time-series option quotes + Greeks (TimescaleDB hypertable when available)."""

    __tablename__ = "options_market_quotes"
    __table_args__ = (CheckConstraint("bid >= 0 AND ask >= 0", name="prices_nonneg"),)

    occ_symbol: Mapped[str] = mapped_column(String(32), primary_key=True)
    ts: Mapped[datetime] = mapped_column(primary_key=True)
    bid: Mapped[Decimal] = mapped_column(nullable=False)
    ask: Mapped[Decimal] = mapped_column(nullable=False)
    bid_size: Mapped[Decimal | None]
    ask_size: Mapped[Decimal | None]
    last: Mapped[Decimal | None]
    volume: Mapped[Decimal | None]
    open_interest: Mapped[Decimal | None]
    implied_volatility: Mapped[Decimal | None]
    delta: Mapped[Decimal | None]
    gamma: Mapped[Decimal | None]
    theta: Mapped[Decimal | None]
    vega: Mapped[Decimal | None]
    underlying_price: Mapped[Decimal | None]
    source: Mapped[str] = mapped_column(String(16), nullable=False)


class OptionsUnderlyingBar(Base):
    """Time-series underlying OHLCV + VWAP bars (TimescaleDB hypertable when available)."""

    __tablename__ = "options_underlying_bars"
    __table_args__ = (
        CheckConstraint(
            "open > 0 AND high > 0 AND low > 0 AND close > 0 AND volume >= 0",
            name="ohlcv_valid",
        ),
    )

    symbol: Mapped[str] = mapped_column(String(16), primary_key=True)
    timeframe: Mapped[str] = mapped_column(String(8), primary_key=True)
    ts: Mapped[datetime] = mapped_column(primary_key=True)
    open: Mapped[Decimal] = mapped_column(nullable=False)
    high: Mapped[Decimal] = mapped_column(nullable=False)
    low: Mapped[Decimal] = mapped_column(nullable=False)
    close: Mapped[Decimal] = mapped_column(nullable=False)
    volume: Mapped[Decimal] = mapped_column(nullable=False)
    vwap: Mapped[Decimal | None]
    source: Mapped[str] = mapped_column(String(16), nullable=False)


# ------------------------------------------------------------- 0016: trading


class OptionsPaperAccount(UUIDPk, Timestamps, Base):
    """Independent options paper-trading balance & T+1 settlement state."""

    __tablename__ = "options_paper_accounts"
    __table_args__ = (
        CheckConstraint("starting_capital > 0", name="starting_capital_pos"),
        CheckConstraint("cash_balance >= 0", name="cash_nonneg"),
        CheckConstraint("settled_cash >= 0", name="settled_nonneg"),
        CheckConstraint("unsettled_proceeds >= 0", name="unsettled_nonneg"),
        CheckConstraint("slippage_bps >= 0 AND slippage_bps <= 1000", name="slippage_range"),
        CheckConstraint("reset_count >= 0", name="reset_nonneg"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, unique=True
    )
    starting_capital: Mapped[Decimal] = mapped_column(nullable=False)
    cash_balance: Mapped[Decimal] = mapped_column(nullable=False)
    settled_cash: Mapped[Decimal] = mapped_column(nullable=False)
    unsettled_proceeds: Mapped[Decimal] = mapped_column(nullable=False, default=Decimal(0))
    last_settlement_date: Mapped[date | None] = mapped_column(Date)
    realized_pnl_total: Mapped[Decimal] = mapped_column(nullable=False, default=Decimal(0))
    total_fees_paid: Mapped[Decimal] = mapped_column(nullable=False, default=Decimal(0))
    slippage_bps: Mapped[Decimal] = mapped_column(nullable=False, default=Decimal(25))
    reset_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class OptionsStrategy(UUIDPk, Timestamps, Base):
    """Independent options strategy definition (never shared with scalping bots)."""

    __tablename__ = "options_strategies"
    __table_args__ = (
        UniqueConstraint("user_id", "name"),
        CheckConstraint(
            "NOT (is_experimental AND enabled_live)",
            name="experimental_cannot_enable_live",
        ),
        CheckConstraint("active_version >= 1", name="active_version_pos"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    strategy_kind: Mapped[OptionsStrategyKind] = mapped_column(
        str_enum(OptionsStrategyKind, "options_strategy_kind"), nullable=False
    )
    description: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    timeframe: Mapped[str] = mapped_column(String(16), nullable=False, default="5m")
    enabled_paper: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    enabled_live: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_experimental: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    active_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    underlyings: Mapped[list[Any]] = mapped_column(default=list, nullable=False)
    risk_overrides: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)


class OptionsStrategyVersion(UUIDPk, CreatedAt, Base):
    """Immutable versioned parameters, entry/exit rules, and backtest config for a strategy."""

    __tablename__ = "options_strategy_versions"
    __table_args__ = (
        UniqueConstraint("strategy_id", "version"),
        Index("ix_options_strategy_versions_user_created", "user_id", "created_at"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    strategy_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("options_strategies.id", ondelete="CASCADE"), nullable=False
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    parameters: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    entry_rules: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    exit_rules: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    backtest_config: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    notes: Mapped[str | None] = mapped_column(String(255))


class OptionsSignal(UUIDPk, CreatedAt, Base):
    """Strategy signal emitted by the Options Strategy Engine."""

    __tablename__ = "options_signals"
    __table_args__ = (Index("ix_options_signals_user_created", "user_id", "created_at"),)

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    strategy_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("options_strategies.id", ondelete="SET NULL")
    )
    strategy_version: Mapped[int | None] = mapped_column(Integer)
    underlying_symbol: Mapped[str] = mapped_column(String(16), nullable=False)
    direction: Mapped[OptionRight] = mapped_column(
        str_enum(OptionRight, "options_signal_direction"), nullable=False
    )
    occ_symbol: Mapped[str | None] = mapped_column(String(32))
    signal_quality: Mapped[Decimal] = mapped_column(nullable=False)
    underlying_price: Mapped[Decimal] = mapped_column(nullable=False)
    rationale: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    acted_order_id: Mapped[uuid.UUID | None]


class OptionsOrder(UUIDPk, Timestamps, Base):
    """Options single-leg long-only limit order tracked by the Options OMS."""

    __tablename__ = "options_orders"
    __table_args__ = (
        Index("ix_options_orders_user_created", "user_id", "created_at"),
        Index("ix_options_orders_user_status", "user_id", "status"),
        CheckConstraint("contracts > 0", name="contracts_pos"),
        CheckConstraint(
            "filled_contracts >= 0 AND filled_contracts <= contracts",
            name="filled_contracts_range",
        ),
        CheckConstraint("limit_price > 0", name="limit_price_pos"),
        CheckConstraint("multiplier > 0", name="multiplier_pos"),
        CheckConstraint("estimated_fees >= 0 AND realized_fees >= 0", name="fees_nonneg"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    trading_mode: Mapped[OptionsTradingMode] = mapped_column(
        str_enum(OptionsTradingMode, "options_order_trading_mode"), nullable=False
    )
    brokerage_account_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("options_brokerage_accounts.id", ondelete="SET NULL")
    )
    paper_account_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("options_paper_accounts.id", ondelete="SET NULL")
    )
    strategy_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("options_strategies.id", ondelete="SET NULL")
    )
    client_order_id: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    preview_token_hash: Mapped[str | None] = mapped_column(String(64))
    broker_order_id: Mapped[str | None] = mapped_column(String(64), index=True)
    occ_symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    underlying_symbol: Mapped[str] = mapped_column(String(16), nullable=False)
    option_right: Mapped[OptionRight] = mapped_column(
        str_enum(OptionRight, "options_order_right"), nullable=False
    )
    strike: Mapped[Decimal] = mapped_column(nullable=False)
    expiration_date: Mapped[date] = mapped_column(Date, nullable=False)
    multiplier: Mapped[int] = mapped_column(Integer, nullable=False, default=100)
    action: Mapped[OptionsOrderAction] = mapped_column(
        str_enum(OptionsOrderAction, "options_order_action"), nullable=False
    )
    order_type: Mapped[OptionsOrderType] = mapped_column(
        str_enum(OptionsOrderType, "options_order_type"), nullable=False
    )
    time_in_force: Mapped[OptionsTimeInForce] = mapped_column(
        str_enum(OptionsTimeInForce, "options_time_in_force"), nullable=False
    )
    quantity: Mapped[int] = mapped_column("contracts", Integer, nullable=False)
    filled_quantity: Mapped[int] = mapped_column(
        "filled_contracts", Integer, nullable=False, default=0
    )
    limit_price: Mapped[Decimal] = mapped_column(nullable=False)
    avg_fill_price: Mapped[Decimal | None]
    estimated_fees: Mapped[Decimal] = mapped_column(nullable=False, default=Decimal(0))
    realized_fees: Mapped[Decimal] = mapped_column(nullable=False, default=Decimal(0))
    status: Mapped[OptionsOrderStatus] = mapped_column(
        str_enum(OptionsOrderStatus, "options_order_status"), nullable=False
    )
    rejection_reason: Mapped[str | None] = mapped_column(String(512))
    profit_target_pct: Mapped[Decimal | None]
    stop_threshold_pct: Mapped[Decimal | None]
    underlying_invalidation_price: Mapped[Decimal | None]
    max_hold_minutes: Mapped[int | None] = mapped_column(Integer)
    submitted_at: Mapped[datetime | None]
    completed_at: Mapped[datetime | None]
    raw_broker: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)


class OptionsOrderEvent(UUIDPk, CreatedAt, Base):
    """Immutable lifecycle audit trail for every options order state transition."""

    __tablename__ = "options_order_events"
    __table_args__ = (Index("ix_options_order_events_order_created", "order_id", "created_at"),)

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    order_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("options_orders.id", ondelete="CASCADE"), nullable=False
    )
    from_status: Mapped[str | None] = mapped_column(String(32))
    to_status: Mapped[str] = mapped_column(String(32), nullable=False)
    event_type: Mapped[str] = mapped_column(String(48), nullable=False)
    message: Mapped[str | None] = mapped_column(String(512))
    payload: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)


class OptionsFill(UUIDPk, CreatedAt, Base):
    """Individual options execution fill (supports partial and full fills)."""

    __tablename__ = "options_fills"
    __table_args__ = (
        Index("ix_options_fills_order_created", "order_id", "created_at"),
        Index("ix_options_fills_user_created", "user_id", "created_at"),
        CheckConstraint("contracts > 0", name="contracts_pos"),
        CheckConstraint("fill_price >= 0", name="fill_price_nonneg"),
        CheckConstraint(
            "commission >= 0 AND regulatory_fees >= 0 AND slippage >= 0", name="fees_nonneg"
        ),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    order_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("options_orders.id", ondelete="CASCADE"), nullable=False
    )
    trading_mode: Mapped[OptionsTradingMode] = mapped_column(
        str_enum(OptionsTradingMode, "options_fill_trading_mode"), nullable=False
    )
    broker_fill_id: Mapped[str | None] = mapped_column(String(64))
    occ_symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    action: Mapped[OptionsOrderAction] = mapped_column(
        str_enum(OptionsOrderAction, "options_fill_action"), nullable=False
    )
    quantity: Mapped[int] = mapped_column("contracts", Integer, nullable=False)
    fill_price: Mapped[Decimal] = mapped_column(nullable=False)
    commission: Mapped[Decimal] = mapped_column(nullable=False, default=Decimal(0))
    regulatory_fees: Mapped[Decimal] = mapped_column(nullable=False, default=Decimal(0))
    slippage: Mapped[Decimal] = mapped_column(nullable=False, default=Decimal(0))
    filled_at: Mapped[datetime] = mapped_column(nullable=False)


class OptionsPosition(UUIDPk, Timestamps, Base):
    """Long options position (never reused for scalping positions)."""

    __tablename__ = "options_positions"
    __table_args__ = (
        Index("ix_options_positions_user_status", "user_id", "status"),
        Index(
            "uq_options_positions_open_contract",
            "user_id",
            "trading_mode",
            text("coalesce(brokerage_account_id, '00000000-0000-0000-0000-000000000000'::uuid)"),
            "occ_symbol",
            unique=True,
            postgresql_where=text("status = 'open'"),
        ),
        CheckConstraint("contracts >= 0", name="contracts_nonneg"),
        CheckConstraint("initial_contracts > 0", name="initial_contracts_pos"),
        CheckConstraint("avg_entry_price > 0", name="entry_price_pos"),
        CheckConstraint("multiplier > 0", name="multiplier_pos"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    trading_mode: Mapped[OptionsTradingMode] = mapped_column(
        str_enum(OptionsTradingMode, "options_position_trading_mode"), nullable=False
    )
    brokerage_account_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("options_brokerage_accounts.id", ondelete="SET NULL")
    )
    paper_account_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("options_paper_accounts.id", ondelete="SET NULL")
    )
    strategy_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("options_strategies.id", ondelete="SET NULL")
    )
    entry_order_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("options_orders.id", ondelete="SET NULL")
    )
    occ_symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    underlying_symbol: Mapped[str] = mapped_column(String(16), nullable=False)
    option_right: Mapped[OptionRight] = mapped_column(
        str_enum(OptionRight, "options_position_right"), nullable=False
    )
    strike: Mapped[Decimal] = mapped_column(nullable=False)
    expiration_date: Mapped[date] = mapped_column(Date, nullable=False)
    multiplier: Mapped[int] = mapped_column(Integer, nullable=False, default=100)
    status: Mapped[OptionsPositionStatus] = mapped_column(
        str_enum(OptionsPositionStatus, "options_position_status"), nullable=False
    )
    quantity: Mapped[int] = mapped_column("contracts", Integer, nullable=False)
    initial_quantity: Mapped[int] = mapped_column("initial_contracts", Integer, nullable=False)
    avg_entry_price: Mapped[Decimal] = mapped_column(nullable=False)
    current_bid: Mapped[Decimal | None]
    current_ask: Mapped[Decimal | None]
    current_mark: Mapped[Decimal | None]
    entry_fees: Mapped[Decimal] = mapped_column(nullable=False, default=Decimal(0))
    exit_fees: Mapped[Decimal] = mapped_column(nullable=False, default=Decimal(0))
    realized_pnl: Mapped[Decimal] = mapped_column(nullable=False, default=Decimal(0))
    unrealized_pnl: Mapped[Decimal] = mapped_column(nullable=False, default=Decimal(0))
    profit_target_pct: Mapped[Decimal | None]
    stop_threshold_pct: Mapped[Decimal | None]
    underlying_invalidation_price: Mapped[Decimal | None]
    max_hold_minutes: Mapped[int | None] = mapped_column(Integer)
    opened_at: Mapped[datetime] = mapped_column(nullable=False)
    closed_at: Mapped[datetime | None]
    close_reason: Mapped[str | None] = mapped_column(String(64))


class OptionsTrade(UUIDPk, CreatedAt, Base):
    """Realized closed (or partially closed / expired) options trade ledger record."""

    __tablename__ = "options_trades"
    __table_args__ = (
        Index("ix_options_trades_user_closed", "user_id", "closed_at"),
        CheckConstraint("contracts > 0", name="contracts_pos"),
        CheckConstraint("entry_price > 0 AND exit_price >= 0", name="prices_valid"),
        CheckConstraint("total_fees >= 0", name="fees_nonneg"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    trading_mode: Mapped[OptionsTradingMode] = mapped_column(
        str_enum(OptionsTradingMode, "options_trade_trading_mode"), nullable=False
    )
    position_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("options_positions.id", ondelete="SET NULL")
    )
    entry_order_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("options_orders.id", ondelete="SET NULL")
    )
    exit_order_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("options_orders.id", ondelete="SET NULL")
    )
    strategy_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("options_strategies.id", ondelete="SET NULL")
    )
    occ_symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    underlying_symbol: Mapped[str] = mapped_column(String(16), nullable=False)
    option_right: Mapped[OptionRight] = mapped_column(
        str_enum(OptionRight, "options_trade_right"), nullable=False
    )
    strike: Mapped[Decimal] = mapped_column(nullable=False)
    expiration_date: Mapped[date] = mapped_column(Date, nullable=False)
    multiplier: Mapped[int] = mapped_column(Integer, nullable=False, default=100)
    quantity: Mapped[int] = mapped_column("contracts", Integer, nullable=False)
    entry_price: Mapped[Decimal] = mapped_column(nullable=False)
    exit_price: Mapped[Decimal] = mapped_column(nullable=False)
    gross_pnl: Mapped[Decimal] = mapped_column(nullable=False)
    total_fees: Mapped[Decimal] = mapped_column(nullable=False)
    net_pnl: Mapped[Decimal] = mapped_column(nullable=False)
    return_pct: Mapped[Decimal] = mapped_column(nullable=False)
    opened_at: Mapped[datetime] = mapped_column(nullable=False)
    closed_at: Mapped[datetime] = mapped_column(nullable=False)
    exit_reason: Mapped[str] = mapped_column(String(64), nullable=False)


class OptionsRiskEvent(UUIDPk, CreatedAt, Base):
    """Audit record of every 13-check pre-trade validation decision."""

    __tablename__ = "options_risk_events"
    __table_args__ = (Index("ix_options_risk_events_user_created", "user_id", "created_at"),)

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    trading_mode: Mapped[OptionsTradingMode] = mapped_column(
        str_enum(OptionsTradingMode, "options_risk_event_mode"), nullable=False
    )
    order_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("options_orders.id", ondelete="SET NULL")
    )
    occ_symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    approved: Mapped[bool] = mapped_column(Boolean, nullable=False)
    halt: Mapped[bool] = mapped_column(Boolean, nullable=False)
    estimated_debit: Mapped[Decimal] = mapped_column(nullable=False)
    estimated_fees: Mapped[Decimal] = mapped_column(nullable=False)
    max_possible_loss: Mapped[Decimal] = mapped_column(nullable=False)
    failed_checks: Mapped[list[Any]] = mapped_column(default=list, nullable=False)
    checks: Mapped[list[Any]] = mapped_column(default=list, nullable=False)


class OptionsTradeJournal(UUIDPk, Timestamps, Base):
    """Structured options trade journal entry."""

    __tablename__ = "options_trade_journals"
    __table_args__ = (
        Index("ix_options_trade_journals_user_created", "user_id", "created_at"),
        CheckConstraint("rating IS NULL OR (rating BETWEEN 1 AND 5)", name="rating_range"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    trade_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("options_trades.id", ondelete="SET NULL")
    )
    position_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("options_positions.id", ondelete="SET NULL")
    )
    occ_symbol: Mapped[str | None] = mapped_column(String(32))
    setup_tag: Mapped[str | None] = mapped_column(String(64))
    emotion_tag: Mapped[str | None] = mapped_column(String(32))
    rating: Mapped[int | None] = mapped_column(Integer)
    notes: Mapped[str] = mapped_column(String(4000), nullable=False)
    lessons_learned: Mapped[str | None] = mapped_column(String(2000))
    adhered_to_plan: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


class OptionsPerformanceSnapshot(UUIDPk, CreatedAt, Base):
    """Daily equity & performance metrics snapshot for Options Performance Analytics."""

    __tablename__ = "options_performance_snapshots"
    __table_args__ = (
        Index(
            "ix_options_perf_snapshots_user_mode_date",
            "user_id",
            "trading_mode",
            "snapshot_date",
        ),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    trading_mode: Mapped[OptionsTradingMode] = mapped_column(
        str_enum(OptionsTradingMode, "options_perf_trading_mode"), nullable=False
    )
    snapshot_date: Mapped[date] = mapped_column(Date, nullable=False)
    equity: Mapped[Decimal] = mapped_column(nullable=False)
    cash_balance: Mapped[Decimal] = mapped_column(nullable=False)
    realized_pnl_day: Mapped[Decimal] = mapped_column(nullable=False)
    unrealized_pnl: Mapped[Decimal] = mapped_column(nullable=False)
    fees_day: Mapped[Decimal] = mapped_column(nullable=False)
    trades_count: Mapped[int] = mapped_column(Integer, nullable=False)
    win_rate: Mapped[Decimal | None]
    profit_factor: Mapped[Decimal | None]
    max_drawdown_pct: Mapped[Decimal] = mapped_column(nullable=False, default=Decimal(0))


# ------------------------------------------------------------ 0017: research


class OptionsBacktestRun(UUIDPk, CreatedAt, Base):
    """Options strategy backtest run with mandatory data-qualification labeling (§9)."""

    __tablename__ = "options_backtest_runs"
    __table_args__ = (
        Index("ix_options_backtest_runs_user_created", "user_id", "created_at"),
        CheckConstraint("starting_capital > 0", name="starting_capital_pos"),
        CheckConstraint("min_dte >= 0 AND min_dte <= max_dte", name="dte_range"),
        CheckConstraint("slippage_bps >= 0 AND slippage_bps <= 1000", name="slippage_range"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    strategy_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("options_strategies.id", ondelete="SET NULL")
    )
    strategy_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    strategy_kind: Mapped[OptionsStrategyKind] = mapped_column(
        str_enum(OptionsStrategyKind, "options_bt_strategy_kind"), nullable=False
    )
    underlyings: Mapped[list[Any]] = mapped_column(default=list, nullable=False)
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    end_date: Mapped[date] = mapped_column(Date, nullable=False)
    min_dte: Mapped[int] = mapped_column(Integer, nullable=False)
    max_dte: Mapped[int] = mapped_column(Integer, nullable=False)
    starting_capital: Mapped[Decimal] = mapped_column(nullable=False)
    slippage_bps: Mapped[Decimal] = mapped_column(nullable=False, default=Decimal(25))
    data_quality: Mapped[str] = mapped_column(String(40), nullable=False)
    is_approximation: Mapped[bool] = mapped_column(Boolean, nullable=False)
    data_quality_notice: Mapped[str] = mapped_column(String(512), nullable=False)
    parameters: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="completed")
    completed_at: Mapped[datetime | None]


class OptionsBacktestResult(UUIDPk, CreatedAt, Base):
    """Metrics, equity curve, and trade ledger for an ``OptionsBacktestRun``."""

    __tablename__ = "options_backtest_results"
    __table_args__ = (CheckConstraint("trades_count >= 0", name="trades_nonneg"),)

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("options_backtest_runs.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    trades_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    win_rate: Mapped[Decimal | None]
    avg_return_pct: Mapped[Decimal | None]
    avg_win: Mapped[Decimal | None]
    avg_loss: Mapped[Decimal | None]
    profit_factor: Mapped[Decimal | None]
    max_drawdown_pct: Mapped[Decimal] = mapped_column(nullable=False, default=Decimal(0))
    expectancy: Mapped[Decimal | None]
    sharpe_ratio: Mapped[Decimal | None]
    total_fees: Mapped[Decimal] = mapped_column(nullable=False, default=Decimal(0))
    total_slippage: Mapped[Decimal] = mapped_column(nullable=False, default=Decimal(0))
    net_pnl: Mapped[Decimal] = mapped_column(nullable=False, default=Decimal(0))
    ending_equity: Mapped[Decimal] = mapped_column(nullable=False)
    equity_curve: Mapped[list[Any]] = mapped_column(default=list, nullable=False)
    trades_ledger: Mapped[list[Any]] = mapped_column(default=list, nullable=False)


class OptionsMlExperiment(UUIDPk, Timestamps, Base):
    """Independent Options AI/ML experiment with purged time-series validation (§10)."""

    __tablename__ = "options_ml_experiments"
    __table_args__ = (
        Index("ix_options_ml_experiments_user_created", "user_id", "created_at"),
        CheckConstraint("cv_splits BETWEEN 2 AND 20", name="cv_splits_range"),
        CheckConstraint("purge_bars >= 0", name="purge_bars_nonneg"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    task_type: Mapped[str] = mapped_column(String(48), nullable=False)
    algorithm: Mapped[str] = mapped_column(String(32), nullable=False)
    underlyings: Mapped[list[Any]] = mapped_column(default=list, nullable=False)
    features: Mapped[list[Any]] = mapped_column(default=list, nullable=False)
    hyperparameters: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    cv_splits: Mapped[int] = mapped_column(Integer, nullable=False, default=4)
    purge_bars: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="completed")
    metrics_in_sample: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    metrics_out_of_sample: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    notes: Mapped[str | None] = mapped_column(String(512))


class OptionsMlModel(UUIDPk, CreatedAt, Base):
    """Registered Options ML model artifact (JSON-serialized parameters, never pickle)."""

    __tablename__ = "options_ml_models"
    __table_args__ = (
        Index("ix_options_ml_models_user_created", "user_id", "created_at"),
        UniqueConstraint("user_id", "name", "version"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    experiment_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("options_ml_experiments.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    task_type: Mapped[str] = mapped_column(String(48), nullable=False)
    algorithm: Mapped[str] = mapped_column(String(32), nullable=False)
    features: Mapped[list[Any]] = mapped_column(default=list, nullable=False)
    artifact_json: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    oos_accuracy: Mapped[Decimal] = mapped_column(nullable=False)
    oos_brier: Mapped[Decimal] = mapped_column(nullable=False)
    validated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    disclaimer: Mapped[str] = mapped_column(String(512), nullable=False)


class OptionsModelDeployment(UUIDPk, CreatedAt, Base):
    """Deployment record for an Options ML model (Paper by default; Live requires approval)."""

    __tablename__ = "options_model_deployments"
    __table_args__ = (Index("ix_options_model_deployments_user_active", "user_id", "active"),)

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    model_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("options_ml_models.id", ondelete="CASCADE"), nullable=False
    )
    target_environment: Mapped[OptionsTradingMode] = mapped_column(
        str_enum(OptionsTradingMode, "options_model_deploy_env"), nullable=False
    )
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    approved_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    approval_note: Mapped[str | None] = mapped_column(String(255))
    deployed_at: Mapped[datetime] = mapped_column(nullable=False)
    deactivated_at: Mapped[datetime | None]
