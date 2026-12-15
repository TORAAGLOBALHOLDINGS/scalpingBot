"""Options domain enumerations (independent of scalping enums)."""

from __future__ import annotations

from enum import StrEnum


class OptionRight(StrEnum):
    CALL = "call"
    PUT = "put"


class OptionsEnvironment(StrEnum):
    """Brokerage endpoint set. SANDBOX = broker-provided certification environment."""

    SANDBOX = "sandbox"
    PRODUCTION = "production"


class OptionsTradingMode(StrEnum):
    """PAPER: simulated fills against live quotes. LIVE: real broker orders (gated)."""

    PAPER = "paper"
    LIVE = "live"


class OptionsAccountType(StrEnum):
    CASH = "cash"
    MARGIN = "margin"


class OptionsAccountStatus(StrEnum):
    PENDING_VALIDATION = "pending_validation"
    ACTIVE = "active"
    INVALID = "invalid"
    REVOKED = "revoked"


class OptionsKillSwitchScope(StrEnum):
    USER = "user"
    ACCOUNT = "account"


class OptionsOrderAction(StrEnum):
    """Only long single-leg options are permitted initially."""

    BUY_TO_OPEN = "buy_to_open"
    SELL_TO_CLOSE = "sell_to_close"


class OptionsOrderType(StrEnum):
    """Only limit orders are permitted for options execution."""

    LIMIT = "limit"


class OptionsTimeInForce(StrEnum):
    DAY = "day"
    IOC = "ioc"
    GTC = "gtc"


class OptionsOrderStatus(StrEnum):
    PENDING_SUBMIT = "pending_submit"
    SUBMITTED = "submitted"
    ACCEPTED = "accepted"
    PARTIALLY_FILLED = "partially_filled"
    FILLED = "filled"
    CANCELED = "canceled"
    REJECTED = "rejected"
    EXPIRED = "expired"
    UNKNOWN = "unknown"

    @property
    def is_terminal(self) -> bool:
        return self in {
            OptionsOrderStatus.FILLED,
            OptionsOrderStatus.CANCELED,
            OptionsOrderStatus.REJECTED,
            OptionsOrderStatus.EXPIRED,
        }


class OptionsPositionStatus(StrEnum):
    OPEN = "open"
    CLOSED = "closed"
    EXPIRED = "expired"


class OptionsStrategyKind(StrEnum):
    VWAP_BREAKOUT_RETEST = "vwap_breakout_retest"
    OPENING_RANGE_BREAKOUT = "opening_range_breakout"
    MOMENTUM_PULLBACK = "momentum_pullback"
    TREND_CONTINUATION = "trend_continuation"
    CUSTOM = "custom"
