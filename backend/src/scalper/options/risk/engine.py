"""Deterministic 13-check pre-trade ``OptionsRiskEngine`` (§7 & §8).

Invariants:
1. Pure and synchronous (zero network or DB I/O) — cannot fail open.
2. Evaluates and reports EVERY check so audit logs and UI quick-trade panels show the complete
   verdict, not just the first failure.
3. Remains active regardless of whether an AI model or automated strategy is enabled.
4. Enforces long-only single-leg limit orders (``buy_to_open`` / ``sell_to_close``); naked shorts,
   uncovered option writing, multi-leg spreads, market orders, and margin borrowing are rejected.
5. ``sell_to_close`` exits remain allowed even when the Options Kill Switch or daily loss limit
   is active, so open positions can always be managed or liquidated.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any
from zoneinfo import ZoneInfo

from prometheus_client import Counter

from scalper.options.domain.enums import (
    OptionRight,
    OptionsAccountStatus,
    OptionsOrderAction,
    OptionsTradingMode,
)
from scalper.options.marketdata.calendar import (
    EARLY_CLOSE_FORCE_EXIT_MINUTES,
    is_us_options_early_close,
    is_us_options_holiday,
)
from scalper.options.marketdata.calendar import (
    NY as NY_TZ,
)
from scalper.options.marketdata.quotes import OptionQuote, evaluate_quote_freshness

HUNDRED = Decimal(100)

OPTIONS_RISK_CHECKS = Counter(
    "scalper_options_risk_checks_total",
    "Options pre-trade risk check outcomes",
    ["check", "result"],
)
OPTIONS_RISK_DECISIONS = Counter(
    "scalper_options_risk_decisions_total",
    "Options pre-trade risk decisions",
    ["action", "outcome"],
)


class OptionsRiskVerdict(StrEnum):
    PASS = "pass"  # noqa: S105 - enum value, not a password
    REJECT = "reject"
    HALT = "halt"


@dataclass(frozen=True, slots=True)
class OptionsRiskCheckResult:
    name: str
    verdict: OptionsRiskVerdict
    message: str = ""
    details: dict[str, Any] = field(default_factory=dict)

    @property
    def passed(self) -> bool:
        return self.verdict is OptionsRiskVerdict.PASS


@dataclass(frozen=True, slots=True)
class OptionsRiskLimits:
    account_type: str  # "cash" | "margin"
    starting_capital: Decimal
    max_premium_per_trade: Decimal
    preferred_premium_min: Decimal
    preferred_premium_max: Decimal
    max_contracts: int
    max_loss_per_trade: Decimal
    max_daily_loss: Decimal
    max_trades_per_day: int
    max_open_positions: int
    max_consecutive_losses: int
    allow_overnight: bool
    allow_0dte: bool
    settled_cash_only: bool
    allowed_rights: frozenset[str]
    min_dte: int
    max_dte: int
    allowed_underlyings: frozenset[str]
    trading_start: str  # "HH:MM"
    trading_end: str  # "HH:MM"
    force_exit_time: str  # "HH:MM"
    timezone: str
    commission_per_contract_open: Decimal
    commission_per_contract_close: Decimal
    fees_per_contract: Decimal
    max_spread_pct: Decimal
    max_quote_age_seconds: int
    max_paper_trades_per_day: int | None = None

    def effective_max_trades_per_day(self, mode: OptionsTradingMode) -> int:
        """Paper-soak daily trade cap override; LIVE mode strictly enforces `max_trades_per_day`."""
        if mode is OptionsTradingMode.PAPER and self.max_paper_trades_per_day is not None:
            return self.max_paper_trades_per_day
        return self.max_trades_per_day

    @classmethod
    def from_profile_model(
        cls, prof: Any, *, max_paper_trades_per_day: int | None = None
    ) -> OptionsRiskLimits:
        acct_t = (
            prof.account_type.value
            if hasattr(prof.account_type, "value")
            else str(prof.account_type)
        )
        raw_paper_cap = (
            max_paper_trades_per_day
            if max_paper_trades_per_day is not None
            else getattr(prof, "max_paper_trades_per_day", None)
        )
        paper_cap = int(raw_paper_cap) if raw_paper_cap is not None else None
        return cls(
            account_type=acct_t,
            starting_capital=Decimal(str(prof.starting_capital)),
            max_premium_per_trade=Decimal(str(prof.max_premium_per_trade)),
            preferred_premium_min=Decimal(str(prof.preferred_premium_min)),
            preferred_premium_max=Decimal(str(prof.preferred_premium_max)),
            max_contracts=int(prof.max_contracts),
            max_loss_per_trade=Decimal(str(prof.max_loss_per_trade)),
            max_daily_loss=Decimal(str(prof.max_daily_loss)),
            max_trades_per_day=int(prof.max_trades_per_day),
            max_open_positions=int(prof.max_open_positions),
            max_consecutive_losses=int(prof.max_consecutive_losses),
            allow_overnight=bool(prof.allow_overnight),
            allow_0dte=bool(prof.allow_0dte),
            settled_cash_only=bool(prof.settled_cash_only),
            allowed_rights=frozenset(str(r).lower() for r in prof.allowed_rights),
            min_dte=int(prof.min_dte),
            max_dte=int(prof.max_dte),
            allowed_underlyings=frozenset(str(s).upper() for s in prof.allowed_underlyings),
            trading_start=str(prof.trading_start),
            trading_end=str(prof.trading_end),
            force_exit_time=str(prof.force_exit_time),
            timezone=str(prof.timezone),
            commission_per_contract_open=Decimal(str(prof.commission_per_contract_open)),
            commission_per_contract_close=Decimal(str(prof.commission_per_contract_close)),
            fees_per_contract=Decimal(str(prof.fees_per_contract)),
            max_spread_pct=Decimal(str(prof.max_spread_pct)),
            max_quote_age_seconds=int(prof.max_quote_age_seconds),
            max_paper_trades_per_day=paper_cap,
        )


@dataclass(frozen=True, slots=True)
class OptionsPortfolioState:
    trading_mode: OptionsTradingMode
    broker_account_status: OptionsAccountStatus
    account_live_enabled: bool
    server_live_enabled: bool
    cash_balance: Decimal
    settled_cash: Decimal
    derivative_buying_power: Decimal
    daily_realized_pnl: Decimal = Decimal(0)
    open_positions_count: int = 0
    trades_today: int = 0
    consecutive_losses: int = 0
    held_contracts_for_symbol: int = 0
    open_order_symbols_and_actions: frozenset[tuple[str, str]] = frozenset()
    kill_switch_active: bool = False
    kill_switch_reason: str | None = None


@dataclass(frozen=True, slots=True)
class OptionsOrderProposal:
    occ_symbol: str
    underlying_symbol: str
    right: OptionRight
    strike: Decimal
    days_to_expiration: int
    contract_active: bool
    action: str  # validated against OptionsOrderAction
    order_type: str  # must be "limit"
    quantity: int
    limit_price: Decimal  # per-share option premium
    multiplier: int = 100
    leg_count: int = 1
    use_margin: bool = False
    planned_stop_loss_pct: Decimal | None = None  # threshold % of debit (not guaranteed fill!)
    broker_dry_run_fees: Decimal | None = None


@dataclass(frozen=True, slots=True)
class OptionsRiskDecision:
    approved: bool
    halt: bool
    checks: tuple[OptionsRiskCheckResult, ...]
    estimated_debit: Decimal
    estimated_fees: Decimal
    total_cost: Decimal
    max_possible_loss: Decimal
    planned_loss: Decimal
    stop_disclaimer: str = (
        "Options stop thresholds trigger a limit sell-to-close order and are NOT guaranteed "
        "execution prices; maximum contractual loss on a long option is total debit + fees."
    )

    @property
    def failures(self) -> list[OptionsRiskCheckResult]:
        return [c for c in self.checks if not c.passed]

    @property
    def reasons(self) -> list[str]:
        return [f"{c.name}: {c.message}" for c in self.failures]


def _ok(name: str, msg: str = "", **details: Any) -> OptionsRiskCheckResult:
    return OptionsRiskCheckResult(name, OptionsRiskVerdict.PASS, msg, details)


def _rej(name: str, msg: str, **details: Any) -> OptionsRiskCheckResult:
    return OptionsRiskCheckResult(name, OptionsRiskVerdict.REJECT, msg, details)


def _halt(name: str, msg: str, **details: Any) -> OptionsRiskCheckResult:
    return OptionsRiskCheckResult(name, OptionsRiskVerdict.HALT, msg, details)


def _hhmm_minutes(hhmm: str) -> int:
    h, m = hhmm.split(":", 1)
    return int(h) * 60 + int(m)


def _in_entry_window(now: datetime, limits: OptionsRiskLimits) -> tuple[bool, str]:
    ny_loc = now.astimezone(NY_TZ)
    if ny_loc.weekday() >= 5:
        return False, "weekend_market_closed"
    is_hol, hol_name = is_us_options_holiday(ny_loc.date())
    if is_hol:
        return False, f"exchange_holiday_closed_{hol_name}"

    early, early_reason = is_us_options_early_close(ny_loc.date())
    ny_mins = ny_loc.hour * 60 + ny_loc.minute
    if early and ny_mins >= EARLY_CLOSE_FORCE_EXIT_MINUTES:
        return False, f"past_early_close_cutoff_12:45_{early_reason}"

    tz = ZoneInfo(limits.timezone)
    loc = now.astimezone(tz)
    if loc.weekday() >= 5:
        return False, "weekend_market_closed"
    mins = loc.hour * 60 + loc.minute
    start_m = _hhmm_minutes(limits.trading_start)
    end_m = _hhmm_minutes(limits.trading_end)
    exit_m = _hhmm_minutes(limits.force_exit_time)
    if not limits.allow_overnight and mins >= exit_m:
        return False, f"past_force_exit_cutoff_{limits.force_exit_time}"
    if not (start_m <= mins < end_m):
        return False, f"outside_entry_window_{limits.trading_start}_{limits.trading_end}"
    return True, "ok"


class OptionsRiskEngine:
    """Independent 13-check pre-trade risk engine for the Options Trading domain."""

    def evaluate(
        self,
        proposal: OptionsOrderProposal,
        limits: OptionsRiskLimits,
        portfolio: OptionsPortfolioState,
        quote: OptionQuote | None,
        *,
        now: datetime,
    ) -> OptionsRiskDecision:
        qty_dec = Decimal(max(0, proposal.quantity))
        mult_dec = Decimal(max(1, proposal.multiplier))
        est_debit = (
            proposal.limit_price * mult_dec * qty_dec
            if proposal.limit_price > 0 and proposal.quantity > 0
            else Decimal(0)
        )

        is_close = proposal.action == OptionsOrderAction.SELL_TO_CLOSE.value
        per_ct_comm = (
            limits.commission_per_contract_close
            if is_close
            else limits.commission_per_contract_open
        )
        fallback_fees = (per_ct_comm + limits.fees_per_contract) * qty_dec
        est_fees = (
            proposal.broker_dry_run_fees
            if proposal.broker_dry_run_fees is not None
            else fallback_fees
        )
        close_fees_est = (limits.commission_per_contract_close + limits.fees_per_contract) * qty_dec

        total_cost = Decimal(0) if is_close else (est_debit + est_fees)
        max_loss = Decimal(0) if is_close else (est_debit + est_fees + close_fees_est)

        if is_close:
            planned_loss = Decimal(0)
        elif (
            proposal.planned_stop_loss_pct is not None
            and Decimal(0) < proposal.planned_stop_loss_pct < HUNDRED
        ):
            planned_loss = (
                est_debit * (proposal.planned_stop_loss_pct / HUNDRED) + est_fees + close_fees_est
            )
        else:
            planned_loss = est_debit + est_fees

        checks = (
            self._evaluate_close(proposal, limits, portfolio, quote, est_fees, now)
            if is_close
            else self._evaluate_open(
                proposal,
                limits,
                portfolio,
                quote,
                est_debit,
                est_fees,
                total_cost,
                max_loss,
                planned_loss,
                now,
            )
        )

        approved = all(c.passed for c in checks)
        halt = any(c.verdict is OptionsRiskVerdict.HALT for c in checks)
        for c in checks:
            OPTIONS_RISK_CHECKS.labels(c.name, c.verdict.value).inc()
        outcome = "halt" if halt else ("approved" if approved else "rejected")
        OPTIONS_RISK_DECISIONS.labels(proposal.action, outcome).inc()

        return OptionsRiskDecision(
            approved=approved,
            halt=halt,
            checks=tuple(checks),
            estimated_debit=Decimal(0) if is_close else est_debit,
            estimated_fees=est_fees,
            total_cost=total_cost,
            max_possible_loss=max_loss,
            planned_loss=planned_loss,
        )

    def _evaluate_open(
        self,
        p: OptionsOrderProposal,
        lim: OptionsRiskLimits,
        pf: OptionsPortfolioState,
        quote: OptionQuote | None,
        est_debit: Decimal,
        est_fees: Decimal,
        total_cost: Decimal,
        max_loss: Decimal,
        planned_loss: Decimal,
        now: datetime,
    ) -> list[OptionsRiskCheckResult]:
        out: list[OptionsRiskCheckResult] = []

        # 1. Kill switch
        if pf.kill_switch_active:
            out.append(
                _rej(
                    "kill_switch",
                    f"options kill switch active ({pf.kill_switch_reason or 'halted'})",
                )
            )
        else:
            out.append(_ok("kill_switch"))

        # 2. Brokerage account status & live gate
        if pf.trading_mode is OptionsTradingMode.LIVE:
            if not pf.server_live_enabled or not pf.account_live_enabled:
                out.append(
                    _rej(
                        "broker_account_status",
                        "live options execution is not authorized on both server and account",
                    )
                )
            elif pf.broker_account_status is not OptionsAccountStatus.ACTIVE:
                out.append(
                    _rej(
                        "broker_account_status",
                        f"brokerage account status is {pf.broker_account_status.value}",
                    )
                )
            else:
                out.append(_ok("broker_account_status", mode="live"))
        else:
            if pf.broker_account_status in {
                OptionsAccountStatus.INVALID,
                OptionsAccountStatus.REVOKED,
            }:
                out.append(
                    _rej(
                        "broker_account_status",
                        f"brokerage account status is {pf.broker_account_status.value}",
                    )
                )
            else:
                out.append(_ok("broker_account_status", mode="paper"))

        # 3. Order structure (long-only single-leg limit orders; prohibit shorts/spreads/margin)
        struct_errs: list[str] = []
        if p.action != OptionsOrderAction.BUY_TO_OPEN.value:
            struct_errs.append(f"prohibited action {p.action!r} (only buy_to_open / sell_to_close)")
        if p.order_type.lower() != "limit":
            struct_errs.append(f"options orders must be limit orders, got {p.order_type!r}")
        if p.limit_price <= 0:
            struct_errs.append("limit_price must be positive")
        if p.leg_count != 1:
            struct_errs.append("multi-leg options strategies are prohibited initially")
        if p.use_margin:
            struct_errs.append("margin borrowing is prohibited")
        out.append(
            _rej("order_structure", "; ".join(struct_errs))
            if struct_errs
            else _ok("order_structure")
        )

        # 4. Contract eligibility (active, underlying, right, DTE, 0DTE gate)
        elig_errs: list[str] = []
        if not p.contract_active:
            elig_errs.append("option contract is not active")
        if p.underlying_symbol.upper() not in lim.allowed_underlyings:
            elig_errs.append(f"underlying {p.underlying_symbol} is not in allowed_underlyings")
        if p.right.value not in lim.allowed_rights:
            elig_errs.append(f"option right {p.right.value} is disabled")
        if p.days_to_expiration < 0:
            elig_errs.append("option contract is expired")
        elif p.days_to_expiration == 0 and not lim.allow_0dte:
            elig_errs.append("0DTE options trading is disabled")
        elif not (lim.min_dte <= p.days_to_expiration <= lim.max_dte):
            elig_errs.append(
                f"DTE {p.days_to_expiration} outside allowed [{lim.min_dte}, {lim.max_dte}]"
            )
        out.append(
            _rej("contract_eligibility", "; ".join(elig_errs))
            if elig_errs
            else _ok("contract_eligibility", dte=p.days_to_expiration)
        )

        # 5. Market data / quote freshness (never substitute last price for bid/ask!)
        fresh = evaluate_quote_freshness(
            quote, now=now, max_quote_age_seconds=lim.max_quote_age_seconds
        )
        if not fresh.is_executable:
            out.append(
                _rej(
                    "quote_freshness",
                    f"option quote not executable ({', '.join(fresh.reasons)})",
                    age_seconds=fresh.age_seconds,
                )
            )
        else:
            out.append(_ok("quote_freshness", age_seconds=fresh.age_seconds))

        # 6. Bid/ask spread bound
        sp_pct = quote.spread_pct_of_mid if quote is not None else None
        if sp_pct is None or sp_pct > lim.max_spread_pct:
            out.append(
                _rej(
                    "bid_ask_spread",
                    f"bid/ask spread {sp_pct}% exceeds max {lim.max_spread_pct}%",
                )
            )
        else:
            out.append(_ok("bid_ask_spread", spread_pct=str(sp_pct.quantize(Decimal("0.01")))))

        # 7. Contract quantity bound
        if p.quantity <= 0 or p.quantity > lim.max_contracts:
            out.append(
                _rej(
                    "contract_quantity",
                    f"quantity {p.quantity} outside [1, {lim.max_contracts}]",
                )
            )
        else:
            out.append(_ok("contract_quantity", quantity=p.quantity))

        # 8. Contract premium ceiling
        if est_debit <= 0 or est_debit > lim.max_premium_per_trade:
            out.append(
                _rej(
                    "premium_ceiling",
                    f"debit ${est_debit:.2f} exceeds max premium ${lim.max_premium_per_trade:.2f}",
                    debit=str(est_debit),
                )
            )
        else:
            out.append(_ok("premium_ceiling", debit=str(est_debit)))

        # 9. Estimated fees sanity
        if est_fees < 0 or (est_debit > 0 and est_fees > est_debit):
            out.append(
                _rej(
                    "estimated_fees",
                    f"estimated fees ${est_fees:.2f} exceed contract debit ${est_debit:.2f}",
                    fees=str(est_fees),
                )
            )
        else:
            out.append(_ok("estimated_fees", fees=str(est_fees)))

        # 10. Maximum possible / planned loss per trade
        if planned_loss > lim.max_loss_per_trade:
            out.append(
                _rej(
                    "max_possible_loss",
                    f"planned risk ${planned_loss:.2f} (max contractual loss ${max_loss:.2f}) "
                    f"exceeds per-trade cap ${lim.max_loss_per_trade:.2f}",
                    max_loss=str(max_loss),
                    planned_loss=str(planned_loss),
                )
            )
        else:
            out.append(
                _ok(
                    "max_possible_loss",
                    max_loss=str(max_loss),
                    planned_loss=str(planned_loss),
                )
            )

        # 11. Available cash, settled cash & derivative buying power
        usable_cash = pf.settled_cash if lim.settled_cash_only else pf.cash_balance
        cash_label = "settled cash" if lim.settled_cash_only else "available cash"
        bp_errs: list[str] = []
        if total_cost > usable_cash:
            bp_errs.append(f"cost ${total_cost:.2f} > {cash_label} ${usable_cash:.2f}")
        if total_cost > pf.derivative_buying_power:
            bp_errs.append(
                f"cost ${total_cost:.2f} > options buying power ${pf.derivative_buying_power:.2f}"
            )
        out.append(
            _rej("buying_power_and_settled_cash", "; ".join(bp_errs))
            if bp_errs
            else _ok(
                "buying_power_and_settled_cash",
                required=str(total_cost),
                usable_cash=str(usable_cash),
            )
        )

        # 12. Daily realized loss limit & consecutive loss streak
        if pf.daily_realized_pnl <= -lim.max_daily_loss:
            out.append(
                _halt(
                    "daily_loss_and_streak",
                    f"daily realized P&L ${pf.daily_realized_pnl:.2f} breached "
                    f"-${lim.max_daily_loss:.2f} daily loss limit",
                )
            )
        elif pf.consecutive_losses >= lim.max_consecutive_losses:
            out.append(
                _rej(
                    "daily_loss_and_streak",
                    f"{pf.consecutive_losses} losses in a row >= max {lim.max_consecutive_losses}",
                )
            )
        else:
            out.append(_ok("daily_loss_and_streak", daily_pnl=str(pf.daily_realized_pnl)))

        # 13. Open positions, daily trade count, duplicate orders, and session window
        lim_errs: list[str] = []
        if pf.open_positions_count >= lim.max_open_positions:
            lim_errs.append(
                f"open positions {pf.open_positions_count} >= max {lim.max_open_positions}"
            )
        eff_max_trades = lim.effective_max_trades_per_day(pf.trading_mode)
        if pf.trades_today >= eff_max_trades:
            lim_errs.append(f"trades today {pf.trades_today} >= max {eff_max_trades}")
        if (p.occ_symbol, p.action) in pf.open_order_symbols_and_actions:
            lim_errs.append(f"duplicate working order already exists for {p.occ_symbol}")
        in_win, win_reason = _in_entry_window(now, lim)
        if not in_win:
            lim_errs.append(win_reason)

        out.append(
            _rej("position_trade_limits_and_session", "; ".join(lim_errs))
            if lim_errs
            else _ok("position_trade_limits_and_session")
        )
        return out

    def _evaluate_close(
        self,
        p: OptionsOrderProposal,
        lim: OptionsRiskLimits,
        pf: OptionsPortfolioState,
        quote: OptionQuote | None,
        est_fees: Decimal,
        now: datetime,
    ) -> list[OptionsRiskCheckResult]:
        """Reduce-only validation for ``sell_to_close`` exits (allowed during kill switch!)."""
        out: list[OptionsRiskCheckResult] = [
            _ok("kill_switch", "sell_to_close reduce-only exits permitted while halted"),
        ]
        if pf.trading_mode is OptionsTradingMode.LIVE and (
            not pf.server_live_enabled or not pf.account_live_enabled
        ):
            out.append(_rej("broker_account_status", "live options execution not authorized"))
        else:
            out.append(_ok("broker_account_status"))

        struct_errs: list[str] = []
        if p.order_type.lower() != "limit" or p.limit_price <= 0:
            struct_errs.append("sell_to_close requires a positive limit price")
        if p.leg_count != 1:
            struct_errs.append("multi-leg orders prohibited")
        out.append(
            _rej("order_structure", "; ".join(struct_errs))
            if struct_errs
            else _ok("order_structure")
        )

        if p.quantity <= 0 or p.quantity > pf.held_contracts_for_symbol:
            out.append(
                _rej(
                    "contract_quantity",
                    f"close qty {p.quantity} exceeds held long contracts "
                    f"{pf.held_contracts_for_symbol} (uncovered short selling prohibited)",
                )
            )
        else:
            out.append(_ok("contract_quantity", quantity=p.quantity))

        fresh = evaluate_quote_freshness(
            quote, now=now, max_quote_age_seconds=max(lim.max_quote_age_seconds, 15)
        )
        if quote is None or quote.bid is None or quote.bid <= 0 or not fresh.is_fresh:
            out.append(
                _rej("quote_freshness", f"exit quote not fresh ({', '.join(fresh.reasons)})")
            )
        else:
            out.append(_ok("quote_freshness", age_seconds=fresh.age_seconds))

        if (p.occ_symbol, p.action) in pf.open_order_symbols_and_actions:
            out.append(
                _rej(
                    "position_trade_limits_and_session",
                    f"duplicate sell_to_close order already working for {p.occ_symbol}",
                )
            )
        else:
            out.append(_ok("position_trade_limits_and_session"))

        out.append(_ok("estimated_fees", fees=str(est_fees)))
        return out
