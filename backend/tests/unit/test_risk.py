from __future__ import annotations

import random
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest

from scalper.accounting.fees import FeeModel
from scalper.domain.enums import OrderType, RiskResult, Side
from scalper.risk.engine import KillSwitchState, RiskDecision, RiskEngine
from scalper.risk.models import AccountState, IntentPurpose, MarketState, OrderIntent, RiskLimits
from scalper.risk.sizing import estimate_market_fill, size_entry
from tests.trading_helpers import NOW, RULES, account, book, limits, market

D = Decimal
FEES = FeeModel(D("0.004"), D("0.006"))
OFF = KillSwitchState(False)


def entry(qty: str = "0.02", **kw: Any) -> OrderIntent:
    return OrderIntent(IntentPurpose.ENTRY, Side.BUY, D(qty), D("47000"), **kw)


def evaluate(
    intent: OrderIntent | None = None,
    *,
    ks: KillSwitchState = OFF,
    lim: RiskLimits | None = None,
    acc: AccountState | None = None,
    mkt: MarketState | None = None,
) -> RiskDecision:
    return RiskEngine().evaluate(
        intent or entry(), lim or limits(), acc or account(), mkt or market(), FEES, ks
    )


def failed(decision: RiskDecision) -> set[str]:
    return {c.name for c in decision.failures}


def test_baseline_entry_approved_and_all_checks_reported() -> None:
    d = evaluate()
    assert d.approved and not d.halt, d.reasons
    names = {c.name for c in d.checks}
    required = {"kill_switch", "data_freshness", "product_status", "unresolved_orders",
                "strategy_signal", "ai_confidence", "account_balance", "available_capital",
                "exposure", "position_size", "fees", "spread", "slippage", "daily_loss",
                "max_drawdown", "trades_per_day", "loss_cooldown", "exchange_rules"}  # fmt: skip
    assert required <= names


@pytest.mark.parametrize(
    ("kwargs", "check"),
    [
        ({"ks": KillSwitchState(True, ("user",), "panic")}, "kill_switch"),
        ({"mkt": market(feed_live=False)}, "data_freshness"),
        ({"mkt": market(book=book(ts=NOW - timedelta(seconds=30)))}, "data_freshness"),
        ({"mkt": market(rules=replace(RULES, trading_enabled=False))}, "product_status"),
        ({"mkt": market(rules=replace(RULES, limit_only=True))}, "product_status"),
        ({"acc": account(unresolved_orders=1)}, "unresolved_orders"),
        ({"intent": entry(signal_present=False)}, "strategy_signal"),
        ({"acc": account(available_quote=D("0"))}, "account_balance"),
        ({"acc": account(available_quote=D("500"))}, "available_capital"),
        ({"acc": account(open_positions=1)}, "exposure"),
        ({"acc": account(exposure_quote=D("1500"))}, "exposure"),
        ({"intent": entry("0.05")}, "position_size"),  # 2350 > 10 % of 10k equity
        ({"lim": limits(max_position_quote=D("500"))}, "position_size"),
        ({"mkt": market(book=book(spread_bps="8"))}, "spread"),
        ({"mkt": market(asks=[(D("47000"), D("0.01")), (D("47100"), D("10"))])},
         "slippage"),  # thin top of book: avg fill ~10 bps worse than best ask
        ({"intent": entry("10")}, "slippage"),  # deeper than visible depth
        ({"acc": account(trades_today=20)}, "trades_per_day"),
        ({"acc": account(consecutive_losses=3, last_loss_at=NOW - timedelta(minutes=5))},
         "loss_cooldown"),
        ({"intent": entry("0.000000015")}, "exchange_rules"),
    ],
)  # fmt: skip
def test_each_rule_rejects(kwargs: dict[str, object], check: str) -> None:
    d = evaluate(**kwargs)  # type: ignore[arg-type]
    assert not d.approved and check in failed(d), d.reasons


def test_cooldown_expires() -> None:
    acc = account(consecutive_losses=3, last_loss_at=NOW - timedelta(minutes=31))
    assert "loss_cooldown" not in failed(evaluate(acc=acc))


@pytest.mark.parametrize(
    ("acc", "check"),
    [
        (account(realized_pnl_today=D("-80"), unrealized_pnl=D("-25")), "daily_loss"),
        (account(equity_quote=D("8900"), peak_equity_quote=D("10000"),
                 available_quote=D("8900")), "max_drawdown"),
    ],
)  # fmt: skip
def test_loss_limits_halt(acc: AccountState, check: str) -> None:
    d = evaluate(acc=acc)
    assert not d.approved and d.halt
    assert next(c for c in d.checks if c.name == check).result is RiskResult.HALT


def test_ai_filter_vetoes_and_fails_closed() -> None:
    lim = limits(use_ai_filter=True)
    assert "ai_confidence" in failed(evaluate(lim=lim))  # no model -> fail closed
    low = entry(ai_model_available=True, ai_probability=D("0.40"))
    assert "ai_confidence" in failed(evaluate(low, lim=lim))
    high = entry(ai_model_available=True, ai_probability=D("0.70"))
    assert evaluate(high, lim=lim).approved


def test_ai_cannot_override_other_rejections() -> None:
    lim = limits(use_ai_filter=True)
    sure = entry(ai_model_available=True, ai_probability=D("0.99"))
    d = evaluate(sure, lim=lim, ks=KillSwitchState(True, ("bot",)))
    assert not d.approved and failed(d) == {"kill_switch"}


# ---------------------------------------------------------------- exits
def exit_(qty: str = "0.02") -> OrderIntent:
    return OrderIntent(IntentPurpose.EXIT, Side.SELL, D(qty), D("47000"))


def test_exits_allowed_during_kill_switch_and_loss_halt() -> None:
    acc = account(available_base=D("0.02"), realized_pnl_today=D("-500"))
    d = evaluate(exit_(), acc=acc, ks=KillSwitchState(True, ("global",)),
                 mkt=market(feed_live=False))  # fmt: skip
    assert d.approved, d.reasons


def test_exit_is_reduce_only_and_blocked_by_unresolved_orders() -> None:
    assert "reduce_only" in failed(evaluate(exit_("0.05"), acc=account(available_base=D("0.02"))))
    acc = account(available_base=D("0.02"), unresolved_orders=1)
    assert "unresolved_orders" in failed(evaluate(exit_(), acc=acc))


def test_exit_blocked_when_product_cancel_only() -> None:
    d = evaluate(exit_(), acc=account(available_base=D("0.02")),
                 mkt=market(rules=replace(RULES, cancel_only=True)))  # fmt: skip
    assert failed(d) == {"product_status"}


# --------------------------------------------------------------- sizing
def test_sizing_binding_constraints() -> None:
    r = size_entry(limits(), account(), D("47000"), RULES, FEES)
    assert r.limited_by == "capital_per_trade" and r.quote <= D("1000")
    r = size_entry(limits(max_position_quote=D("300")), account(), D("47000"), RULES, FEES)
    assert r.limited_by == "max_position" and r.quote <= D("300")
    r = size_entry(limits(), account(available_quote=D("100")), D("47000"), RULES, FEES)
    assert r.limited_by == "available_cash" and r.quote + r.entry_fee <= D("100")


def test_sizing_respects_exchange_minimum() -> None:
    r = size_entry(limits(), account(available_quote=D("0.50")), D("47000"), RULES, FEES)
    assert not r.ok and "minimum" in (r.reason or "")


def test_sized_order_passes_risk() -> None:
    r = size_entry(limits(), account(), D("47000"), RULES, FEES)
    d = evaluate(OrderIntent(IntentPurpose.ENTRY, Side.BUY, r.quantity, D("47000")))
    assert d.approved, d.reasons


def test_size_never_increases_after_a_loss() -> None:
    rnd = random.Random(42)
    for _ in range(500):
        equity = D(str(rnd.randint(100, 100_000)))
        loss = D(str(rnd.randint(1, 50)))
        acc_before = account(equity_quote=equity, available_quote=equity, peak_equity_quote=equity)
        after = equity - loss
        acc_after = account(equity_quote=after, available_quote=after, peak_equity_quote=equity,
                            consecutive_losses=5)  # fmt: skip
        price = D(str(rnd.randint(20_000, 90_000)))
        before_q = size_entry(limits(max_position_quote=D("1e9")), acc_before, price, RULES, FEES)
        after_q = size_entry(limits(max_position_quote=D("1e9")), acc_after, price, RULES, FEES)
        assert after_q.quantity <= before_q.quantity


def test_market_fill_estimate() -> None:
    m = market()
    est = estimate_market_fill(Side.BUY, D("1"), m.asks, m.bids)
    assert est is not None and est.fillable and est.levels_used == 2
    assert est.avg_price == (D("47000") * D("0.5") + D("47001") * D("0.5")) / 1
    sell = estimate_market_fill(Side.SELL, D("0.25"), m.asks, m.bids)
    assert sell is not None and sell.slippage_bps == 0
    assert estimate_market_fill(Side.BUY, D("100"), m.asks, m.bids).fillable is False  # type: ignore[union-attr]
    assert estimate_market_fill(Side.BUY, D("1"), [], []) is None
    assert OrderType.MARKET  # imported for intent defaults
