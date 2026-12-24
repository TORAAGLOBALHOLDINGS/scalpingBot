"""Pre-trade risk engine: the mandatory gate between a strategy signal and an order.

Design rules:
* Pure and synchronous: no I/O, so it cannot fail open because a service is down.
* Every check runs and is reported (not just the first failure), for auditability.
* ENTRY orders must pass every check. EXIT orders are reduce-only and are allowed
  even while the kill switch or loss limits are active, because closing a position
  reduces risk. They still need a sane quantity, a tradable product and no
  unresolved order that could double-sell.
* HALT means "stop the bot until a human looks" (daily loss limit, max drawdown).
* The AI probability is one input among many. It can only veto; it can never
  approve a trade that another check rejects.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from scalper.accounting.fees import FeeModel, Liquidity
from scalper.core.metrics import RISK_CHECKS, RISK_DECISIONS
from scalper.domain.enums import InstrumentType, OrderType, RiskResult
from scalper.exchanges.rules import validate_order
from scalper.risk.asset_profiles import evaluate_instrument_checks
from scalper.risk.models import AccountState, IntentPurpose, MarketState, OrderIntent, RiskLimits
from scalper.risk.sizing import estimate_market_fill

HUNDRED = Decimal(100)
SIZE_TOLERANCE = Decimal("1.000001")  # rounding slack when comparing to percentage caps
MAX_SANE_FEE_RATE = Decimal("0.05")


@dataclass(frozen=True, slots=True)
class CheckResult:
    name: str
    result: RiskResult
    message: str = ""
    details: dict[str, Any] = field(default_factory=dict)

    @property
    def passed(self) -> bool:
        return self.result is RiskResult.PASS


@dataclass(frozen=True, slots=True)
class RiskDecision:
    approved: bool
    halt: bool
    checks: tuple[CheckResult, ...]

    @property
    def failures(self) -> list[CheckResult]:
        return [c for c in self.checks if not c.passed]

    @property
    def reasons(self) -> list[str]:
        return [f"{c.name}: {c.message}" for c in self.failures]


@dataclass(frozen=True, slots=True)
class KillSwitchState:
    active: bool
    scopes: tuple[str, ...] = ()
    reason: str | None = None


def _ok(name: str, msg: str = "", **details: Any) -> CheckResult:
    return CheckResult(name, RiskResult.PASS, msg, details)


def _reject(name: str, msg: str, **details: Any) -> CheckResult:
    return CheckResult(name, RiskResult.REJECT, msg, details)


def _halt(name: str, msg: str, **details: Any) -> CheckResult:
    return CheckResult(name, RiskResult.HALT, msg, details)


def _s(v: Decimal) -> str:
    return str(v)


class RiskEngine:
    def evaluate(
        self,
        intent: OrderIntent,
        limits: RiskLimits,
        account: AccountState,
        market: MarketState,
        fees: FeeModel,
        kill_switch: KillSwitchState,
    ) -> RiskDecision:
        checks = (
            self._entry_checks(intent, limits, account, market, fees, kill_switch)
            if intent.purpose is IntentPurpose.ENTRY
            else self._exit_checks(intent, account, market)
        )
        approved = all(c.passed for c in checks)
        halt = any(c.result is RiskResult.HALT for c in checks)
        for c in checks:
            RISK_CHECKS.labels(c.name, c.result.value).inc()
        outcome = "halt" if halt else ("approved" if approved else "rejected")
        RISK_DECISIONS.labels(intent.purpose.value, outcome).inc()
        return RiskDecision(approved, halt, tuple(checks))

    # ------------------------------------------------------------------ entry
    def _entry_checks(
        self,
        it: OrderIntent,
        lim: RiskLimits,
        acc: AccountState,
        mkt: MarketState,
        fees: FeeModel,
        ks: KillSwitchState,
    ) -> list[CheckResult]:
        out: list[CheckResult] = []
        notional = it.notional
        entry_liq = (
            Liquidity.MAKER
            if (it.order_type is OrderType.LIMIT and it.post_only)
            else Liquidity.TAKER
        )
        entry_fee = fees.fee(notional, entry_liq) if notional >= 0 else Decimal(0)
        taker_fee = fees.fee(notional, Liquidity.TAKER) if notional >= 0 else Decimal(0)

        # 0. Emergency stop
        out.append(
            _reject("kill_switch", f"kill switch active ({', '.join(ks.scopes)})", reason=ks.reason)
            if ks.active
            else _ok("kill_switch")
        )

        # Data and venue preconditions
        book_age = (mkt.now - mkt.book.ts).total_seconds() if mkt.book and mkt.book.ts else None
        if not mkt.feed_live or book_age is None or book_age > lim.max_book_age_seconds:
            out.append(
                _reject(
                    "data_freshness",
                    "market data not live or order book stale",
                    feed_live=mkt.feed_live,
                    book_age_seconds=book_age,
                )
            )
        else:
            out.append(_ok("data_freshness", book_age_seconds=book_age))
        r = mkt.rules
        if not r.trading_enabled or r.cancel_only:
            out.append(_reject("product_status", f"{r.symbol} not tradable ({r.status})"))
        elif r.limit_only and it.order_type is OrderType.MARKET:
            out.append(_reject("product_status", f"{r.symbol} is limit-only"))
        elif r.post_only and (it.order_type is OrderType.MARKET or not it.post_only):
            out.append(_reject("product_status", f"{r.symbol} is post-only"))
        else:
            out.append(_ok("product_status"))
        out.append(
            _reject(
                "unresolved_orders", f"{acc.unresolved_orders} order(s) awaiting reconciliation"
            )
            if acc.unresolved_orders
            else _ok("unresolved_orders")
        )

        # 7. Strategy signal
        out.append(
            _ok("strategy_signal")
            if it.signal_present
            else _reject("strategy_signal", "no strategy signal")
        )

        # 8. AI confidence (veto only; fail closed if the filter is on but no model is usable)
        if lim.use_ai_filter:
            if not it.ai_model_available or it.ai_probability is None:
                out.append(
                    _reject(
                        "ai_confidence",
                        "AI filter enabled but no validated model prediction is available",
                    )
                )
            elif it.ai_probability < lim.min_ai_confidence:
                out.append(
                    _reject(
                        "ai_confidence",
                        f"p={it.ai_probability} < min {lim.min_ai_confidence}",
                        probability=_s(it.ai_probability),
                    )
                )
            else:
                out.append(_ok("ai_confidence", probability=_s(it.ai_probability)))
        else:
            out.append(_ok("ai_confidence", "AI filter disabled"))

        # 1. Account balance
        out.append(
            _ok("account_balance", available_quote=_s(acc.available_quote))
            if acc.available_quote > 0 and acc.equity_quote > 0
            else _reject("account_balance", "no available quote balance / equity")
        )

        # 2. Available trading capital (spot cash or leveraged initial margin + entry fee)
        inst = mkt.instrument
        is_leveraged_margin = (
            inst is not None
            and inst.margin_requirement is not None
            and inst.instrument_type
            in {
                InstrumentType.FOREX_SPOT,
                InstrumentType.COMMODITY_SPOT,
                InstrumentType.CRYPTO_FUTURE,
                InstrumentType.CRYPTO_PERPETUAL,
                InstrumentType.TRADITIONAL_FUTURE,
            }
        )
        if is_leveraged_margin and inst is not None and inst.margin_requirement is not None:
            need = notional * inst.margin_requirement.initial_margin_rate + entry_fee
        else:
            need = notional + entry_fee
        out.append(
            _ok("available_capital", required=_s(need))
            if need <= acc.available_quote
            else _reject(
                "available_capital", f"requires {need} incl. fee, available {acc.available_quote}"
            )
        )

        # 3. Current exposure
        if acc.open_positions >= lim.max_open_positions:
            out.append(
                _reject(
                    "exposure",
                    f"{acc.open_positions} open position(s) >= max {lim.max_open_positions}",
                )
            )
        elif acc.exposure_quote + notional > lim.max_position_quote * SIZE_TOLERANCE:
            out.append(
                _reject(
                    "exposure",
                    f"exposure {acc.exposure_quote}+{notional} > max {lim.max_position_quote}",
                )
            )
        else:
            out.append(_ok("exposure", exposure_after=_s(acc.exposure_quote + notional)))

        # 4. Position size (spot notional vs capital_per_trade_pct, or initial margin for CFDs)
        cap = acc.equity_quote * lim.capital_per_trade_pct / HUNDRED
        alloc_used = (
            notional * inst.margin_requirement.initial_margin_rate
            if (is_leveraged_margin and inst is not None and inst.margin_requirement is not None)
            else notional
        )
        if it.quantity <= 0:
            out.append(_reject("position_size", "quantity must be positive"))
        elif alloc_used > cap * SIZE_TOLERANCE:
            label = "margin allocation" if is_leveraged_margin else "notional"
            out.append(
                _reject(
                    "position_size",
                    f"{label} {alloc_used} > {lim.capital_per_trade_pct}% of equity ({cap})",
                )
            )
        elif notional > lim.max_position_quote * SIZE_TOLERANCE:
            out.append(
                _reject("position_size", f"notional {notional} > max {lim.max_position_quote}")
            )
        else:
            out.append(_ok("position_size", notional=_s(notional)))

        # 5. Trading fees
        if fees.taker_rate > MAX_SANE_FEE_RATE or fees.maker_rate > MAX_SANE_FEE_RATE:
            out.append(_reject("fees", "fee rates outside sane bounds"))
        else:
            rt = entry_fee + taker_fee
            out.append(_ok("fees", entry_fee=_s(entry_fee), round_trip_fee_estimate=_s(rt)))

        # Spread
        spread = mkt.book.spread_bps if mkt.book else None
        out.append(
            _ok("spread", spread_bps=_s(spread))
            if spread is not None and spread <= lim.max_spread_bps
            else _reject("spread", f"spread {spread} bps > max {lim.max_spread_bps}")
        )

        # 6. Expected slippage (walk the visible book)
        est = estimate_market_fill(it.side, it.quantity, mkt.asks, mkt.bids)
        if est is None or not est.fillable:
            out.append(_reject("slippage", "visible depth cannot fill the order"))
        elif est.slippage_bps > lim.max_slippage_bps:
            out.append(
                _reject(
                    "slippage",
                    f"expected {est.slippage_bps:.2f} bps > max {lim.max_slippage_bps}",
                    avg_price=_s(est.avg_price),
                )
            )
        else:
            out.append(
                _ok(
                    "slippage",
                    expected_bps=_s(est.slippage_bps.quantize(Decimal("0.01"))),
                    avg_price=_s(est.avg_price),
                )
            )

        # 9. Daily loss limit (HALT)
        day_pnl = acc.realized_pnl_today + acc.unrealized_pnl
        out.append(
            _halt("daily_loss", f"day P&L {day_pnl} <= -{lim.max_daily_loss_quote}")
            if day_pnl <= -lim.max_daily_loss_quote
            else _ok("daily_loss", day_pnl=_s(day_pnl))
        )

        # Max drawdown (HALT)
        dd = (
            (acc.peak_equity_quote - acc.equity_quote) / acc.peak_equity_quote * HUNDRED
            if acc.peak_equity_quote > 0
            else Decimal(0)
        )
        out.append(
            _halt("max_drawdown", f"drawdown {dd:.2f}% >= {lim.max_drawdown_pct}%")
            if dd >= lim.max_drawdown_pct
            else _ok("max_drawdown", drawdown_pct=_s(dd))
        )

        # Trades per day
        out.append(
            _reject(
                "trades_per_day", f"{acc.trades_today} trades today >= max {lim.max_trades_per_day}"
            )
            if acc.trades_today >= lim.max_trades_per_day
            else _ok("trades_per_day")
        )

        # Cooldown after consecutive losses
        if (
            acc.consecutive_losses >= lim.loss_streak_cooldown_n
            and acc.last_loss_at is not None
            and mkt.now < acc.last_loss_at + lim.cooldown
        ):
            until = acc.last_loss_at + lim.cooldown
            out.append(
                _reject(
                    "loss_cooldown",
                    f"{acc.consecutive_losses} consecutive losses; "
                    f"cooling down until {until.isoformat()}",
                )
            )
        else:
            out.append(_ok("loss_cooldown"))

        # 10. Exchange trading rules
        violations = validate_order(it.quantity, it.price_ref * it.contract_multiplier, r)
        out.append(
            _reject(
                "exchange_rules",
                "; ".join(v.message for v in violations),
                codes=[v.code for v in violations],
            )
            if violations
            else _ok("exchange_rules")
        )

        # 11. Asset-class-specific risk gates (sessions, halts, margin, rollover, options expiry)
        if inst is not None:
            for ac in evaluate_instrument_checks(
                instrument=inst,
                intent=it,
                limits=lim,
                account=acc,
                market=mkt,
            ):
                out.append(CheckResult(ac.name, ac.result, ac.message))
        return out

    # ------------------------------------------------------------------- exit
    def _exit_checks(
        self, it: OrderIntent, acc: AccountState, mkt: MarketState
    ) -> list[CheckResult]:
        out: list[CheckResult] = []
        r = mkt.rules
        out.append(
            _reject("product_status", f"{r.symbol} not tradable ({r.status})")
            if not r.trading_enabled or r.cancel_only
            else _ok("product_status")
        )
        if it.quantity <= 0 or it.quantity > acc.available_base:
            out.append(
                _reject("reduce_only", f"exit qty {it.quantity} exceeds held {acc.available_base}")
            )
        else:
            out.append(_ok("reduce_only"))
        out.append(
            _reject("unresolved_orders", "an order is awaiting reconciliation")
            if acc.unresolved_orders
            else _ok("unresolved_orders")
        )
        violations = [
            v
            for v in validate_order(it.quantity, it.price_ref, r)
            if v.code != "PRODUCT_NOT_TRADABLE"
        ]
        out.append(
            _reject(
                "exchange_rules",
                "; ".join(v.message for v in violations),
                codes=[v.code for v in violations],
            )
            if violations
            else _ok("exchange_rules")
        )
        return out
