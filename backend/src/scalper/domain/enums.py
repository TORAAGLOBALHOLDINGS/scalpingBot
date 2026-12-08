"""Domain enumerations shared by the database, API, and engine."""

from __future__ import annotations

from enum import StrEnum


class UserRole(StrEnum):
    USER = "user"
    ADMIN = "admin"


class EmailTokenPurpose(StrEnum):
    VERIFY_EMAIL = "verify_email"
    RESET_PASSWORD = "reset_password"  # noqa: S105 - enum value, not a secret


class ExchangeEnvironment(StrEnum):
    """Which exchange endpoint set an account belongs to.

    PRODUCTION: the real exchange (credentials control a real account).
    SANDBOX: an exchange-provided test environment, when one exists (Coinbase's is a
    static mock used only for automated contract tests, see ADR-001).
    """

    SANDBOX = "sandbox"
    PRODUCTION = "production"


class ExchangeAccountStatus(StrEnum):
    PENDING_VALIDATION = "pending_validation"
    ACTIVE = "active"
    INVALID = "invalid"
    REVOKED = "revoked"


class TradingMode(StrEnum):
    """Rollout stages (ADR-001).

    PAPER:   live market data, locally simulated orders and fills.
    SANDBOX: live market data; every order validated by the exchange (e.g. Coinbase
             order preview) against the real account, but never placed; fills simulated.
    LIVE:    real orders; the exchange is the source of truth for orders, fills, balances.
    """

    PAPER = "paper"
    SANDBOX = "sandbox"
    LIVE = "live"


class BotStatus(StrEnum):
    STOPPED = "stopped"
    STARTING = "starting"
    RUNNING = "running"
    HALTED = "halted"  # stopped by risk engine / kill switch; needs human action
    ERROR = "error"


class KillSwitchScope(StrEnum):
    GLOBAL = "global"
    USER = "user"
    BOT = "bot"


class SignalType(StrEnum):
    ENTRY = "entry"
    EXIT = "exit"
    NO_TRADE = "no_trade"


class SignalOutcome(StrEnum):
    PENDING = "pending"
    ACTED = "acted"
    RISK_REJECTED = "risk_rejected"
    FILTERED_BY_AI = "filtered_by_ai"
    NO_TRADE = "no_trade"


class Side(StrEnum):
    BUY = "buy"
    SELL = "sell"


class OrderType(StrEnum):
    MARKET = "market"
    LIMIT = "limit"


class TimeInForce(StrEnum):
    GTC = "GTC"
    IOC = "IOC"
    FOK = "FOK"


class OrderState(StrEnum):
    PENDING_SUBMIT = "pending_submit"
    SUBMITTED = "submitted"
    ACCEPTED = "accepted"
    PARTIALLY_FILLED = "partially_filled"
    FILLED = "filled"
    CANCELED = "canceled"
    REJECTED = "rejected"
    EXPIRED = "expired"
    UNKNOWN = "unknown"


class OrderEventSource(StrEnum):
    ENGINE = "engine"
    EXCHANGE_WS = "exchange_ws"
    EXCHANGE_REST = "exchange_rest"
    RECONCILER = "reconciler"
    PAPER = "paper"
    BACKTEST = "backtest"


class PositionStatus(StrEnum):
    OPEN = "open"
    CLOSING = "closing"
    CLOSED = "closed"


class TradeOutcome(StrEnum):
    WIN = "win"
    LOSS = "loss"
    BREAKEVEN = "breakeven"


class ExitReason(StrEnum):
    TAKE_PROFIT = "take_profit"
    STOP_LOSS = "stop_loss"
    SIGNAL = "signal"
    TIMEOUT = "timeout"
    KILL_SWITCH = "kill_switch"
    MANUAL = "manual"


class RiskResult(StrEnum):
    PASS = "pass"  # noqa: S105 - not a password
    REJECT = "reject"
    HALT = "halt"


class ModelStatus(StrEnum):
    CANDIDATE = "candidate"
    ACTIVE = "active"
    RETIRED = "retired"
    REJECTED = "rejected"


class RunStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELED = "canceled"


class CandleInterval(StrEnum):
    M1 = "1m"
    M5 = "5m"


class AssetClass(StrEnum):
    CRYPTO = "crypto"
    EQUITY = "equity"
    FOREX = "forex"
    COMMODITY = "commodity"


class InstrumentType(StrEnum):
    CRYPTO_SPOT = "crypto_spot"
    EQUITY_SPOT = "equity_spot"
    FOREX_SPOT = "forex_spot"
    COMMODITY_SPOT = "commodity_spot"
    CRYPTO_PERPETUAL = "crypto_perpetual"
    CRYPTO_FUTURE = "crypto_future"
    TRADITIONAL_FUTURE = "traditional_future"
    OPTION = "option"


class VenueCategory(StrEnum):
    CRYPTO_EXCHANGE = "crypto_exchange"
    SECURITIES_BROKER = "securities_broker"
    FOREX_BROKER = "forex_broker"
    FUTURES_BROKER = "futures_broker"


class InstrumentTradingStatus(StrEnum):
    ONLINE = "online"
    LIMIT_ONLY = "limit_only"
    POST_ONLY = "post_only"
    CANCEL_ONLY = "cancel_only"
    HALTED = "halted"
    OFFLINE = "offline"
    PAPER_ONLY = "paper_only"
    M15 = "15m"
    H1 = "1h"


class StrategyCreationMethod(StrEnum):
    VISUAL = "visual"
    PYTHON = "python"
    GENAI = "genai"


class StudioValidationStatus(StrEnum):
    DRAFT = "draft"
    VALIDATED = "validated"
    TESTED = "tested"
    INVALID = "invalid"


class ModelLifecycleStage(StrEnum):
    DRAFT = "draft"
    TRAINING = "training"
    EVALUATED = "evaluated"
    REGISTERED = "registered"
    APPROVED = "approved"
    DEPLOYED = "deployed"
    ARCHIVED = "archived"


class ModelApprovalStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class DeploymentStatus(StrEnum):
    PENDING_VALIDATION = "pending_validation"
    ACTIVE = "active"
    PAUSED = "paused"
    STOPPED = "stopped"
    ROLLED_BACK = "rolled_back"
    FAILED = "failed"
