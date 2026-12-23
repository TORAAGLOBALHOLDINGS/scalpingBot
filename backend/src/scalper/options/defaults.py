"""Default options account configuration (all values user-editable and persisted).

Defaults follow the approved initial configuration: $100 starting capital, cash account,
1 contract maximum, 14-30 DTE, ATM / slightly ITM preference, and a $15 maximum total debit.

NOTE: A $15 maximum debit on a 100-share-multiplier contract means a quoted premium of at most
$0.15. Most ATM/ITM 14-30 DTE contracts on SPY/QQQ/IWM cost far more, so the contract selector
will reject them. Lower-priced underlyings are included (approved) to widen the eligible set,
but strict eligibility rules still apply - the system never chooses a contract just because it
is cheap.
"""

from __future__ import annotations

from decimal import Decimal

PRIMARY_UNDERLYINGS: tuple[str, ...] = ("IWM", "SPY", "QQQ")
# Lower-priced, liquid optionable underlyings (approved option 4). Editable in the UI.
LOWER_PRICED_UNDERLYINGS: tuple[str, ...] = ("F", "SOFI", "XLF", "SLV")
DEFAULT_WATCHLIST: tuple[str, ...] = (*PRIMARY_UNDERLYINGS, *LOWER_PRICED_UNDERLYINGS)

DEFAULT_RISK_PROFILE: dict[str, object] = {
    "name": "Default options risk profile",
    "account_type": "cash",
    "starting_capital": Decimal("100"),
    "max_premium_per_trade": Decimal("15"),
    "preferred_premium_min": Decimal("5"),
    "preferred_premium_max": Decimal("10"),
    "max_contracts": 1,
    "max_loss_per_trade": Decimal("5"),
    "max_daily_loss": Decimal("7"),
    "max_trades_per_day": 1,
    "max_open_positions": 1,
    "max_consecutive_losses": 2,
    "allow_overnight": False,
    "allow_0dte": False,
    "settled_cash_only": True,
    "allowed_rights": ["call", "put"],
    "min_dte": 14,
    "max_dte": 30,
    "allowed_underlyings": list(DEFAULT_WATCHLIST),
    "trading_start": "09:45",
    "trading_end": "15:30",
    "force_exit_time": "15:45",
    "timezone": "America/New_York",
    "commission_per_contract_open": Decimal("1.00"),
    "commission_per_contract_close": Decimal("0.00"),
    "fees_per_contract": Decimal("0.15"),
    "max_spread_pct": Decimal("10"),
    "max_quote_age_seconds": 5,
}

# Recommended multi-strategy paper-soak profile overrides ($2,000 paper baseline, 7-symbol DXLink
# rotation). Preserves live `max_trades_per_day = 1` while unblocking paper-soak sample velocity.
PAPER_SOAK_PROFILE_TUNING: dict[str, object] = {
    "max_paper_trades_per_day": 4,
    "max_open_positions": 2,
    "max_quote_age_seconds": 12,
}
