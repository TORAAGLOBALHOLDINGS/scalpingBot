"""Chronological event-driven backtester over historical OHLCV candles (HYPOTHETICAL).

Anti-leakage & realism guarantees:
1. Strictly ascending ``open_time`` required (raises ``ValueError`` otherwise).
2. Decisions at bar ``t`` close see ONLY bars ``0..t`` via ``FeatureEngine`` and execute at
   bar ``t + 1`` open (never bar ``t`` close), adjusted for half-spread and slippage.
3. Intrabar stop-loss and take-profit checks evaluate bar ``[low, high]`` with gap-at-open
   handling; when BOTH SL and TP are touched in the same bar, ``STOP_LOSS`` is assumed first.
4. Reuses the exact same ``Strategy``, ``size_entry``, ``RiskEngine``, ``FeeModel``, and
   ``long_round_trip`` (``Decimal``) used by paper and live trading.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

from scalper.accounting.fees import DEFAULT_MAKER_RATE, DEFAULT_TAKER_RATE, FeeModel, Liquidity
from scalper.accounting.pnl import Fill, long_round_trip, unrealized_long
from scalper.backtest.metrics import (
    BacktestMetrics,
    BacktestTradeRecord,
    EquityPoint,
    compute_metrics,
    downsample_curve,
)
from scalper.core.money import bps, plain, quantize_db
from scalper.domain.enums import ExitReason, OrderType, Side, TradeOutcome
from scalper.exchanges.base import ProductRules
from scalper.exchanges.rules import default_product_rules, round_limit_price
from scalper.instruments.registry import get_instrument_registry
from scalper.marketdata.models import INTERVALS, Candle
from scalper.marketdata.orderbook import BookTop
from scalper.ml.bundle import LoadedModel
from scalper.ml.features import OnlineFeatureExtractor
from scalper.risk.engine import KillSwitchState, RiskEngine
from scalper.risk.models import AccountState, IntentPurpose, MarketState, OrderIntent, RiskLimits
from scalper.risk.sizing import size_entry
from scalper.strategies.base import EntrySignal, PositionView
from scalper.strategies.ema_scalper import TradeSettings
from scalper.strategies.registry import get_strategy


@dataclass(frozen=True, slots=True)
class BacktestConfig:
    symbol: str = "BTC/USD"
    candle_interval: str = "1m"
    strategy_code: str = "ema_scalper"
    strategy_version: int = 1
    strategy_params: dict[str, Any] = field(default_factory=dict)
    initial_equity: Decimal = Decimal("10000")
    maker_fee_rate: Decimal = DEFAULT_MAKER_RATE
    taker_fee_rate: Decimal = DEFAULT_TAKER_RATE
    assumed_spread_bps: Decimal = Decimal("1")
    slippage_bps: Decimal = Decimal("2")
    capital_per_trade_pct: Decimal = Decimal("10")
    max_position_quote: Decimal = Decimal("2000")
    max_open_positions: int = 1
    take_profit_pct: Decimal = Decimal("0.6")
    stop_loss_pct: Decimal = Decimal("0.35")
    max_daily_loss_quote: Decimal = Decimal("200")
    max_drawdown_pct: Decimal = Decimal("10")
    max_spread_bps: Decimal = Decimal("10")
    max_slippage_bps: Decimal = Decimal("10")
    min_ai_confidence: Decimal = Decimal("0.55")
    use_ai_filter: bool = False
    max_trades_per_day: int = 30
    loss_streak_cooldown_n: int = 3
    cooldown_minutes: int = 30
    max_hold_minutes: int | None = 45

    def to_config_json(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "candle_interval": self.candle_interval,
            "strategy_code": self.strategy_code,
            "strategy_version": self.strategy_version,
            "strategy_params": dict(self.strategy_params),
            "capital_per_trade_pct": plain(self.capital_per_trade_pct),
            "max_position_quote": plain(self.max_position_quote),
            "max_open_positions": self.max_open_positions,
            "take_profit_pct": plain(self.take_profit_pct),
            "stop_loss_pct": plain(self.stop_loss_pct),
            "max_daily_loss_quote": plain(self.max_daily_loss_quote),
            "max_drawdown_pct": plain(self.max_drawdown_pct),
            "max_spread_bps": plain(self.max_spread_bps),
            "max_slippage_bps": plain(self.max_slippage_bps),
            "min_ai_confidence": plain(self.min_ai_confidence),
            "use_ai_filter": self.use_ai_filter,
            "max_trades_per_day": self.max_trades_per_day,
            "loss_streak_cooldown_n": self.loss_streak_cooldown_n,
            "cooldown_minutes": self.cooldown_minutes,
            "max_hold_minutes": self.max_hold_minutes,
        }

    def to_costs_json(self) -> dict[str, Any]:
        return {
            "initial_equity": plain(self.initial_equity),
            "maker_fee_rate": plain(self.maker_fee_rate),
            "taker_fee_rate": plain(self.taker_fee_rate),
            "assumed_spread_bps": plain(self.assumed_spread_bps),
            "slippage_bps": plain(self.slippage_bps),
            "intrabar_sl_tp_tie_rule": "stop_loss_first",
            "execution_timing": "next_bar_open",
        }

    @classmethod
    def from_stored_json(cls, config: dict[str, Any], costs: dict[str, Any]) -> BacktestConfig:
        max_hold_raw = config.get("max_hold_minutes", 45)
        return cls(
            symbol=str(config.get("symbol", "BTC/USD")),
            candle_interval=str(config.get("candle_interval", "1m")),
            strategy_code=str(config.get("strategy_code", "ema_scalper")),
            strategy_version=int(config.get("strategy_version", 1)),
            strategy_params=dict(config.get("strategy_params") or {}),
            initial_equity=Decimal(str(costs.get("initial_equity", "10000"))),
            maker_fee_rate=Decimal(str(costs.get("maker_fee_rate", DEFAULT_MAKER_RATE))),
            taker_fee_rate=Decimal(str(costs.get("taker_fee_rate", DEFAULT_TAKER_RATE))),
            assumed_spread_bps=Decimal(str(costs.get("assumed_spread_bps", "1"))),
            slippage_bps=Decimal(str(costs.get("slippage_bps", "2"))),
            capital_per_trade_pct=Decimal(str(config.get("capital_per_trade_pct", "10"))),
            max_position_quote=Decimal(str(config.get("max_position_quote", "2000"))),
            max_open_positions=int(config.get("max_open_positions", 1)),
            take_profit_pct=Decimal(str(config.get("take_profit_pct", "0.6"))),
            stop_loss_pct=Decimal(str(config.get("stop_loss_pct", "0.35"))),
            max_daily_loss_quote=Decimal(str(config.get("max_daily_loss_quote", "200"))),
            max_drawdown_pct=Decimal(str(config.get("max_drawdown_pct", "10"))),
            max_spread_bps=Decimal(str(config.get("max_spread_bps", "10"))),
            max_slippage_bps=Decimal(str(config.get("max_slippage_bps", "10"))),
            min_ai_confidence=Decimal(str(config.get("min_ai_confidence", "0.55"))),
            use_ai_filter=bool(config.get("use_ai_filter", False)),
            max_trades_per_day=int(config.get("max_trades_per_day", 30)),
            loss_streak_cooldown_n=int(config.get("loss_streak_cooldown_n", 3)),
            cooldown_minutes=int(config.get("cooldown_minutes", 30)),
            max_hold_minutes=int(max_hold_raw) if max_hold_raw is not None else None,
        )


@dataclass(frozen=True, slots=True)
class BacktestResult:
    metrics: BacktestMetrics
    trades: list[BacktestTradeRecord]
    equity_curve: list[EquityPoint]

    def sampled_curve_json(self, max_points: int = 500) -> list[dict[str, str]]:
        return downsample_curve(self.equity_curve, max_points=max_points)


@dataclass
class _OpenPosition:
    entry_price: Decimal
    quantity: Decimal
    entry_notional: Decimal
    margin_locked: Decimal
    entry_fee: Decimal
    entry_slippage_quote: Decimal
    entry_time: datetime
    stop_price: Decimal
    take_profit_price: Decimal
    ai_probability: Decimal | None = None


def _synthetic_book(mid: Decimal, spread_bps_val: Decimal, ts: datetime) -> BookTop:
    half = mid * bps(spread_bps_val) / Decimal(2)
    bid = quantize_db(mid - half)
    ask = quantize_db(mid + half)
    depth = Decimal("10000000")
    return BookTop(
        best_bid=bid,
        best_ask=ask,
        best_bid_qty=Decimal(100),
        best_ask_qty=Decimal(100),
        mid=mid,
        spread=ask - bid,
        spread_bps=spread_bps_val,
        bid_depth_quote=depth,
        ask_depth_quote=depth,
        imbalance=Decimal(0),
        depth_levels=10,
        ts=ts,
    )


def run_backtest(
    candles: Sequence[Candle],
    cfg: BacktestConfig,
    *,
    rules: ProductRules | None = None,
    predictor: LoadedModel | None = None,
) -> BacktestResult:
    if cfg.candle_interval not in INTERVALS:
        raise ValueError(f"unsupported candle_interval: {cfg.candle_interval}")
    if cfg.initial_equity <= 0:
        raise ValueError("initial_equity must be positive")
    if len(candles) < 2:
        raise ValueError("at least 2 historical candles are required for a backtest")

    for i in range(1, len(candles)):
        if candles[i].open_time <= candles[i - 1].open_time:
            raise ValueError("candles must be in strictly increasing chronological order")

    ex_hint = "mt5" if cfg.symbol.strip().upper() in {"XAU/USD", "XAUUSD"} else "coinbase"
    inst = get_instrument_registry().get_by_symbol(cfg.symbol, exchange=ex_hint)
    product_rules = rules or (
        inst.to_product_rules()
        if inst is not None
        else default_product_rules(cfg.symbol, exchange=ex_hint)
    )
    if inst is not None and rules is not None:
        inst = inst.with_exchange_rules(rules)
    mult = (
        product_rules.contract_multiplier if product_rules.contract_multiplier > 0 else Decimal("1")
    )
    init_margin_rate = (
        inst.margin_requirement.initial_margin_rate
        if (
            inst is not None
            and inst.margin_requirement is not None
            and inst.margin_requirement.initial_margin_rate > 0
        )
        else Decimal("1")
    )
    fees = FeeModel(cfg.maker_fee_rate, cfg.taker_fee_rate)
    spec = get_strategy(cfg.strategy_code)
    if inst is not None:
        compat, incompat_reason = spec.is_compatible(inst)
        if not compat:
            raise ValueError(incompat_reason or "Strategy incompatible with instrument")
    eff_raw = spec.effective_raw_params(cfg.strategy_params, symbol=cfg.symbol)
    params: Any = spec.params_model.model_validate(eff_raw)
    trade_settings = TradeSettings(
        take_profit_pct=cfg.take_profit_pct,
        stop_loss_pct=cfg.stop_loss_pct,
        max_spread_bps=cfg.max_spread_bps,
        expected_slippage_bps=cfg.slippage_bps,
        fees=fees,
        max_hold=(
            timedelta(minutes=cfg.max_hold_minutes) if cfg.max_hold_minutes is not None else None
        ),
        trading_hours=inst.trading_hours if inst is not None else None,
    )
    strategy = spec.create(cfg.strategy_params, trade_settings, symbol=cfg.symbol)
    extractor = OnlineFeatureExtractor(cfg.symbol, params.feature_config())
    risk_engine = RiskEngine()
    limits = RiskLimits(
        capital_per_trade_pct=cfg.capital_per_trade_pct,
        max_position_quote=cfg.max_position_quote,
        max_open_positions=cfg.max_open_positions,
        max_daily_loss_quote=cfg.max_daily_loss_quote,
        max_drawdown_pct=cfg.max_drawdown_pct,
        max_spread_bps=cfg.max_spread_bps,
        max_slippage_bps=cfg.max_slippage_bps,
        min_ai_confidence=cfg.min_ai_confidence,
        use_ai_filter=cfg.use_ai_filter,
        max_trades_per_day=cfg.max_trades_per_day,
        loss_streak_cooldown_n=cfg.loss_streak_cooldown_n,
        cooldown=timedelta(minutes=cfg.cooldown_minutes),
    )
    ks_off = KillSwitchState(False)

    bar_step = INTERVALS[cfg.candle_interval]
    half_sp = bps(cfg.assumed_spread_bps) / Decimal(2)
    slip_frac = bps(cfg.slippage_bps)
    is_maker_entry = str(getattr(params, "entry_liquidity", "taker")) == "maker"
    be_trigger_pct = Decimal(str(getattr(params, "breakeven_trigger_pct", 0.0) or 0.0))
    be_offset_pct = Decimal(str(getattr(params, "breakeven_offset_pct", 0.08) or 0.0))

    cash = quantize_db(cfg.initial_equity)
    peak_equity = cash
    pos: _OpenPosition | None = None
    pending_entry: tuple[EntrySignal, Decimal | None, Decimal | None, bool] | None = None
    pending_exit: ExitReason | None = None

    current_day: date | None = None
    realized_today = Decimal(0)
    trades_today = 0
    consecutive_losses = 0
    last_loss_at: datetime | None = None

    trades: list[BacktestTradeRecord] = []
    curve: list[EquityPoint] = []
    evaluated_bars = 0
    bars_in_position = 0
    halted_by_risk = False
    halt_reason: str | None = None

    def close_position(
        open_pos: _OpenPosition,
        *,
        exec_price: Decimal,
        exit_slip_quote: Decimal,
        exit_time: datetime,
        reason: ExitReason,
    ) -> None:
        nonlocal cash, pos, realized_today, trades_today, consecutive_losses, last_loss_at
        exit_notional = quantize_db(open_pos.quantity * exec_price * mult)
        exit_fee = quantize_db(exit_notional * fees.taker_rate)
        pnl = long_round_trip(
            [
                Fill(
                    open_pos.entry_price,
                    open_pos.quantity,
                    open_pos.entry_fee,
                    quote_qty=open_pos.entry_notional,
                )
            ],
            [
                Fill(
                    exec_price,
                    open_pos.quantity,
                    exit_fee,
                    quote_qty=exit_notional,
                )
            ],
        )
        cash = quantize_db(cash + open_pos.margin_locked + pnl.gross - exit_fee)
        rec = BacktestTradeRecord(
            entry_price=open_pos.entry_price,
            exit_price=exec_price,
            quantity=open_pos.quantity,
            entry_time=open_pos.entry_time,
            exit_time=max(exit_time, open_pos.entry_time),
            fees_quote=quantize_db(pnl.fees),
            slippage_quote=quantize_db(open_pos.entry_slippage_quote + exit_slip_quote),
            gross_pnl=quantize_db(pnl.gross),
            net_pnl=quantize_db(pnl.net),
            return_pct=quantize_db(pnl.return_pct),
            outcome=pnl.outcome,
            exit_reason=reason,
            ai_probability=open_pos.ai_probability,
        )
        trades.append(rec)
        realized_today = quantize_db(realized_today + rec.net_pnl)
        trades_today += 1
        if rec.outcome is TradeOutcome.LOSS:
            consecutive_losses += 1
            last_loss_at = rec.exit_time
        else:
            consecutive_losses = 0
        pos = None

    def build_account(mark_bid: Decimal) -> AccountState:
        unreal = (
            unrealized_long(
                pos.quantity,
                pos.entry_price,
                mark_bid,
                fees.taker_rate,
                contract_multiplier=mult,
            )
            if pos is not None
            else Decimal(0)
        )
        pos_val = quantize_db(pos.margin_locked + unreal) if pos is not None else Decimal(0)
        eq = quantize_db(cash + pos_val)
        return AccountState(
            available_quote=cash,
            available_base=pos.quantity if pos is not None else Decimal(0),
            equity_quote=eq,
            peak_equity_quote=max(peak_equity, eq),
            open_positions=1 if pos is not None else 0,
            exposure_quote=(
                quantize_db(pos.quantity * mark_bid * mult) if pos is not None else Decimal(0)
            ),
            realized_pnl_today=realized_today,
            unrealized_pnl=unreal,
            trades_today=trades_today,
            consecutive_losses=consecutive_losses,
            last_loss_at=last_loss_at,
            unresolved_orders=0,
        )

    for idx, bar in enumerate(candles):
        bar_open_ts = bar.open_time.astimezone(UTC)
        bar_close_ts = bar_open_ts + bar_step
        bar_day = bar_open_ts.date()
        if bar_day != current_day:
            current_day = bar_day
            realized_today = Decimal(0)
            trades_today = 0

        bid_open = quantize_db(bar.open * (Decimal(1) - half_sp))
        ask_open = quantize_db(bar.open * (Decimal(1) + half_sp))

        # --- Step A: Execute orders scheduled at previous bar's close at THIS bar's open ---
        if pending_exit is not None and pos is not None:
            exec_px = quantize_db(bid_open * (Decimal(1) - slip_frac))
            slip_q = max(Decimal(0), quantize_db(pos.quantity * mult * (bid_open - exec_px)))
            close_position(
                pos,
                exec_price=exec_px,
                exit_slip_quote=slip_q,
                exit_time=bar_open_ts,
                reason=pending_exit,
            )
            pending_exit = None

        if pending_entry is not None and pos is None and not halted_by_risk:
            sig, maker_limit_px, ai_prob, ai_avail = pending_entry
            pending_entry = None
            open_book = _synthetic_book(bar.open, cfg.assumed_spread_bps, bar_open_ts)
            acc = build_account(bid_open)

            if is_maker_entry and maker_limit_px is not None:
                # Maker limit fills ONLY if this bar's ask trades strictly below limit_px.
                ask_low = quantize_db(bar.low * (Decimal(1) + half_sp))
                if ask_low < maker_limit_px:
                    sizing = size_entry(
                        limits=limits,
                        account=acc,
                        price=maker_limit_px,
                        rules=product_rules,
                        fees=fees,
                        liquidity=Liquidity.MAKER,
                        instrument=inst,
                        stop_price=sig.stop_price,
                    )
                    qty = sizing.quantity if sizing.ok else product_rules.base_min_size
                    mkt = MarketState(
                        feed_live=True,
                        book=open_book,
                        asks=[(open_book.best_ask, Decimal(1000))],
                        bids=[(open_book.best_bid, Decimal(1000))],
                        rules=product_rules,
                        now=bar_open_ts,
                        instrument=inst,
                    )
                    intent = OrderIntent(
                        purpose=IntentPurpose.ENTRY,
                        side=Side.BUY,
                        quantity=qty,
                        price_ref=maker_limit_px,
                        order_type=OrderType.LIMIT,
                        ai_probability=ai_prob,
                        ai_model_available=ai_avail,
                        contract_multiplier=mult,
                    )
                    rdec = risk_engine.evaluate(intent, limits, acc, mkt, fees, ks_off)
                    if rdec.halt:
                        halted_by_risk = True
                        halt_reason = "; ".join(rdec.reasons)
                    elif rdec.approved and sizing.ok:
                        notional = quantize_db(sizing.quantity * maker_limit_px * mult)
                        margin_req = quantize_db(notional * init_margin_rate)
                        efee = quantize_db(notional * fees.maker_rate)
                        if cash >= margin_req + efee:
                            cash = quantize_db(cash - margin_req - efee)
                            pos = _OpenPosition(
                                entry_price=maker_limit_px,
                                quantity=sizing.quantity,
                                entry_notional=notional,
                                margin_locked=margin_req,
                                entry_fee=efee,
                                entry_slippage_quote=Decimal(0),
                                entry_time=bar_open_ts,
                                stop_price=_rescaled_level(
                                    sig.stop_price, sig.price_ref, maker_limit_px
                                ),
                                take_profit_price=_rescaled_level(
                                    sig.take_profit_price, sig.price_ref, maker_limit_px
                                ),
                                ai_probability=ai_prob,
                            )
            else:
                exec_px = quantize_db(ask_open * (Decimal(1) + slip_frac))
                sizing = size_entry(
                    limits=limits,
                    account=acc,
                    price=exec_px,
                    rules=product_rules,
                    fees=fees,
                    liquidity=Liquidity.TAKER,
                    instrument=inst,
                    stop_price=sig.stop_price,
                )
                qty = sizing.quantity if sizing.ok else product_rules.base_min_size
                mkt = MarketState(
                    feed_live=True,
                    book=open_book,
                    asks=[(ask_open, Decimal(0)), (exec_px, Decimal(1000))],
                    bids=[(open_book.best_bid, Decimal(1000))],
                    rules=product_rules,
                    now=bar_open_ts,
                    instrument=inst,
                )
                intent = OrderIntent(
                    purpose=IntentPurpose.ENTRY,
                    side=Side.BUY,
                    quantity=qty,
                    price_ref=ask_open,
                    order_type=OrderType.MARKET,
                    post_only=False,
                    ai_probability=ai_prob,
                    ai_model_available=ai_avail,
                    contract_multiplier=mult,
                )
                rdec = risk_engine.evaluate(intent, limits, acc, mkt, fees, ks_off)
                if rdec.halt:
                    halted_by_risk = True
                    halt_reason = "; ".join(rdec.reasons)
                elif rdec.approved and sizing.ok:
                    notional = quantize_db(sizing.quantity * exec_px * mult)
                    margin_req = quantize_db(notional * init_margin_rate)
                    efee = quantize_db(notional * fees.taker_rate)
                    if cash >= margin_req + efee:
                        cash = quantize_db(cash - margin_req - efee)
                        slip_q = max(
                            Decimal(0), quantize_db(sizing.quantity * mult * (exec_px - ask_open))
                        )
                        pos = _OpenPosition(
                            entry_price=exec_px,
                            quantity=sizing.quantity,
                            entry_notional=notional,
                            margin_locked=margin_req,
                            entry_fee=efee,
                            entry_slippage_quote=slip_q,
                            entry_time=bar_open_ts,
                            stop_price=_rescaled_level(sig.stop_price, sig.price_ref, exec_px),
                            take_profit_price=_rescaled_level(
                                sig.take_profit_price, sig.price_ref, exec_px
                            ),
                            ai_probability=ai_prob,
                        )

        # --- Step B: Intrabar protective STOP_LOSS / TAKE_PROFIT (SL wins on same-bar tie!) ---
        if pos is not None:
            bid_low = quantize_db(bar.low * (Decimal(1) - half_sp))
            bid_high = quantize_db(bar.high * (Decimal(1) - half_sp))
            hit_sl = bid_low <= pos.stop_price
            hit_tp = bid_high >= pos.take_profit_price

            if hit_sl:
                # Conservative: if both SL and TP touched in the same bar, SL executes first;
                # if bar gapped below stop at open, fill at bid_open minus slippage.
                trigger = min(pos.stop_price, bid_open)
                exec_px = quantize_db(trigger * (Decimal(1) - slip_frac))
                slip_q = max(Decimal(0), quantize_db(pos.quantity * mult * (trigger - exec_px)))
                close_position(
                    pos,
                    exec_price=exec_px,
                    exit_slip_quote=slip_q,
                    exit_time=bar_close_ts,
                    reason=ExitReason.STOP_LOSS,
                )
            elif hit_tp:
                trigger = max(pos.take_profit_price, bid_open)
                exec_px = quantize_db(trigger * (Decimal(1) - slip_frac))
                slip_q = max(Decimal(0), quantize_db(pos.quantity * mult * (trigger - exec_px)))
                close_position(
                    pos,
                    exec_price=exec_px,
                    exit_slip_quote=slip_q,
                    exit_time=bar_close_ts,
                    reason=ExitReason.TAKE_PROFIT,
                )
            elif be_trigger_pct > 0 and pos.entry_price > 0:
                # Post-intrabar breakeven stop ratchet (applies cleanly to bar t + 1 onward)
                hundred = Decimal(100)
                if bid_high >= pos.entry_price * (Decimal(1) + be_trigger_pct / hundred):
                    be_stop = quantize_db(pos.entry_price * (Decimal(1) + be_offset_pct / hundred))
                    if be_stop > pos.stop_price:
                        pos.stop_price = be_stop

        # --- Step C: Bar close — update indicators and schedule decisions for bar t + 1 ---
        close_book = _synthetic_book(bar.close, cfg.assumed_spread_bps, bar_close_ts)
        ml_vec = extractor.step(bar)
        ctx = extractor.engine.context(close_book, feed_live=True, now=bar_close_ts)
        bid_close = close_book.best_bid

        is_post_warmup = ctx.bars >= strategy.warmup_bars
        if is_post_warmup:
            evaluated_bars += 1
            if pos is not None:
                bars_in_position += 1

        acc_close = build_account(bid_close)
        eq_now = acc_close.equity_quote
        if eq_now > peak_equity:
            peak_equity = eq_now
        dd_pct = (
            quantize_db((peak_equity - eq_now) / peak_equity * Decimal(100))
            if peak_equity > 0
            else Decimal(0)
        )
        if is_post_warmup:
            curve.append(EquityPoint(ts=bar_close_ts, equity=eq_now, drawdown_pct=dd_pct))

        # Check loss/drawdown halts after bar close.
        if not halted_by_risk:
            today_loss = -(acc_close.realized_pnl_today + min(Decimal(0), acc_close.unrealized_pnl))
            if today_loss >= limits.max_daily_loss_quote:
                halted_by_risk = True
                halt_reason = f"daily loss {today_loss:.2f} >= {limits.max_daily_loss_quote}"
            elif dd_pct >= limits.max_drawdown_pct:
                halted_by_risk = True
                halt_reason = f"drawdown {dd_pct:.2f}% >= {limits.max_drawdown_pct}%"

        has_next_bar = idx + 1 < len(candles)
        if not has_next_bar:
            # Close any still-open position at end-of-window bid minus slippage & fee so all
            # simulated trades are fully realized and starting_equity + net_pnl == ending_equity.
            if pos is not None:
                exec_px = quantize_db(bid_close * (Decimal(1) - slip_frac))
                slip_q = max(Decimal(0), quantize_db(pos.quantity * mult * (bid_close - exec_px)))
                close_position(
                    pos,
                    exec_price=exec_px,
                    exit_slip_quote=slip_q,
                    exit_time=bar_close_ts,
                    reason=ExitReason.TIMEOUT,
                )
                if curve:
                    final_dd = (
                        quantize_db((peak_equity - cash) / peak_equity * Decimal(100))
                        if peak_equity > 0 and peak_equity > cash
                        else Decimal(0)
                    )
                    curve[-1] = EquityPoint(ts=bar_close_ts, equity=cash, drawdown_pct=final_dd)
            break

        if pos is not None:
            view = PositionView(
                symbol=cfg.symbol,
                quantity=pos.quantity,
                entry_price=pos.entry_price,
                opened_at=pos.entry_time,
                stop_price=pos.stop_price,
                take_profit_price=pos.take_profit_price,
            )
            exit_sig = strategy.evaluate_exit(ctx, view, bid_close, bar_close_ts)
            if exit_sig is not None:
                pending_exit = exit_sig.reason
        elif not halted_by_risk:
            entry_dec = strategy.evaluate_entry(ctx)
            if entry_dec.is_entry and entry_dec.signal is not None:
                maker_px = (
                    round_limit_price(close_book.best_bid, Side.BUY, product_rules)
                    if is_maker_entry
                    else None
                )
                next_ai_prob: Decimal | None = None
                next_ai_avail = False
                if predictor is not None and ml_vec is not None:
                    next_ai_prob = predictor.predict_proba(ml_vec)
                    next_ai_avail = True
                pending_entry = (entry_dec.signal, maker_px, next_ai_prob, next_ai_avail)

    metrics = compute_metrics(
        starting_equity=cfg.initial_equity,
        ending_equity=cash,
        trades=trades,
        curve=curve,
        candle_interval=cfg.candle_interval,
        total_bars=len(candles),
        evaluated_bars=evaluated_bars,
        bars_in_position=bars_in_position,
        halted_by_risk=halted_by_risk,
        halt_reason=halt_reason,
    )
    return BacktestResult(metrics=metrics, trades=trades, equity_curve=curve)


def _rescaled_level(level: Decimal, ref_price: Decimal, actual_entry: Decimal) -> Decimal:
    """Keep the strategy's intended fractional TP/SL distance anchored to actual fill price."""
    if ref_price <= 0:
        return level
    return quantize_db(actual_entry * (level / ref_price))
