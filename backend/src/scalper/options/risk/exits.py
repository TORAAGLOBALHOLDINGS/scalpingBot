"""Exit rule evaluator for open long options positions (§7 Exit management).

Supports:
* Percentage-based profit target (vs entry premium)
* Percentage-based stop threshold (triggers a LIMIT sell-to-close at current ``bid``; NEVER
  presented as a guaranteed execution price!)
* Underlying-price invalidation level
* Time-based maximum hold duration
* End-of-day forced liquidation (``force_exit_time`` when ``allow_overnight=False``)
* Manual emergency close
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from zoneinfo import ZoneInfo

from scalper.options.domain.enums import OptionRight
from scalper.options.marketdata.calendar import (
    EARLY_CLOSE_FORCE_EXIT_MINUTES,
    is_us_options_early_close,
)
from scalper.options.marketdata.calendar import (
    NY as NY_TZ,
)

HUNDRED = Decimal(100)


class OptionsExitReason(StrEnum):
    PROFIT_TARGET = "profit_target"
    STOP_THRESHOLD = "stop_threshold"
    UNDERLYING_INVALIDATION = "underlying_invalidation"
    TIME_EXIT = "time_exit"
    EOD_LIQUIDATION = "eod_liquidation"
    MANUAL_EMERGENCY = "manual_emergency"


@dataclass(frozen=True, slots=True)
class OpenOptionPositionView:
    occ_symbol: str
    underlying_symbol: str
    right: OptionRight
    quantity: int
    entry_price: Decimal  # per-share entry premium
    opened_at: datetime
    profit_target_pct: Decimal | None = Decimal("25")
    stop_threshold_pct: Decimal | None = Decimal("30")
    underlying_invalidation_price: Decimal | None = None
    max_hold_minutes: int | None = 120


@dataclass(frozen=True, slots=True)
class OptionsExitSignal:
    occ_symbol: str
    reason: OptionsExitReason
    quantity: int
    limit_price: Decimal  # current executable bid
    unrealized_return_pct: Decimal
    detail: str
    disclaimer: str = (
        "Submitted as a Sell-to-Close limit order at current bid; stop/exit thresholds do not "
        "guarantee fill price in fast or gapping options markets."
    )


def evaluate_option_exit(
    pos: OpenOptionPositionView,
    *,
    current_bid: Decimal | None,
    underlying_price: Decimal | None,
    now: datetime,
    allow_overnight: bool,
    force_exit_time: str,
    timezone: str,
    manual_emergency: bool = False,
) -> OptionsExitSignal | None:
    if current_bid is None or current_bid <= 0 or pos.entry_price <= 0:
        return None

    ret_pct = ((current_bid - pos.entry_price) / pos.entry_price) * HUNDRED

    if manual_emergency:
        return OptionsExitSignal(
            pos.occ_symbol,
            OptionsExitReason.MANUAL_EMERGENCY,
            pos.quantity,
            current_bid,
            ret_pct,
            "manual emergency close requested",
        )

    if not allow_overnight:
        tz = ZoneInfo(timezone)
        loc = now.astimezone(tz)
        opened_loc = pos.opened_at.astimezone(tz)
        if opened_loc.date() < loc.date():
            return OptionsExitSignal(
                pos.occ_symbol,
                OptionsExitReason.EOD_LIQUIDATION,
                pos.quantity,
                current_bid,
                ret_pct,
                "prior-session position liquidated on market open (allow_overnight=False)",
            )
        ny_loc = now.astimezone(NY_TZ)
        early, early_reason = is_us_options_early_close(ny_loc.date())
        if early and (ny_loc.hour * 60 + ny_loc.minute) >= EARLY_CLOSE_FORCE_EXIT_MINUTES:
            return OptionsExitSignal(
                pos.occ_symbol,
                OptionsExitReason.EOD_LIQUIDATION,
                pos.quantity,
                current_bid,
                ret_pct,
                f"early-close EOD liquidation cutoff (12:45 ET, {early_reason})",
            )
        eh, em = (int(x) for x in force_exit_time.split(":", 1))
        if loc.weekday() < 5 and (loc.hour * 60 + loc.minute) >= (eh * 60 + em):
            return OptionsExitSignal(
                pos.occ_symbol,
                OptionsExitReason.EOD_LIQUIDATION,
                pos.quantity,
                current_bid,
                ret_pct,
                f"end-of-day liquidation cutoff ({force_exit_time} {timezone})",
            )

    if pos.stop_threshold_pct is not None and ret_pct <= -abs(pos.stop_threshold_pct):
        stop_abs = abs(pos.stop_threshold_pct)
        return OptionsExitSignal(
            pos.occ_symbol,
            OptionsExitReason.STOP_THRESHOLD,
            pos.quantity,
            current_bid,
            ret_pct,
            f"option return {ret_pct:.1f}% breached -{stop_abs:.1f}% stop threshold",
        )

    if (
        pos.underlying_invalidation_price is not None
        and underlying_price is not None
        and underlying_price > 0
    ):
        inv = pos.underlying_invalidation_price
        invalidated = (pos.right is OptionRight.CALL and underlying_price <= inv) or (
            pos.right is OptionRight.PUT and underlying_price >= inv
        )
        if invalidated:
            return OptionsExitSignal(
                pos.occ_symbol,
                OptionsExitReason.UNDERLYING_INVALIDATION,
                pos.quantity,
                current_bid,
                ret_pct,
                f"underlying {underlying_price} crossed invalidation {inv}",
            )

    if pos.profit_target_pct is not None and ret_pct >= pos.profit_target_pct:
        return OptionsExitSignal(
            pos.occ_symbol,
            OptionsExitReason.PROFIT_TARGET,
            pos.quantity,
            current_bid,
            ret_pct,
            f"option return {ret_pct:.1f}% reached +{pos.profit_target_pct:.1f}% target",
        )

    if pos.max_hold_minutes is not None and now - pos.opened_at >= timedelta(
        minutes=pos.max_hold_minutes
    ):
        return OptionsExitSignal(
            pos.occ_symbol,
            OptionsExitReason.TIME_EXIT,
            pos.quantity,
            current_bid,
            ret_pct,
            f"max hold time ({pos.max_hold_minutes}m) elapsed",
        )

    return None
