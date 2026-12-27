"""LiveBotRunner: executes ``TradingMode.LIVE`` bots against a real exchange adapter,
private ``user`` WebSocket events, and ``ExchangeReconciler`` (exchange is truth).

Safety invariants:
1. Refuses to recover or submit orders unless ``live_trading_enabled=True`` AND
   ``bot.live_confirmed_at is not None``.
2. Startup recovery runs ``reconciler.reconcile`` BEFORE processing any strategy candles,
   resolving non-terminal / ``UNKNOWN`` orders and snapshotting real exchange balances.
3. Positions and trades change ONLY from exchange-confirmed ``OrderFill`` records.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from scalper.accounting.fees import FeeModel, Liquidity
from scalper.accounting.pnl import unrealized_long
from scalper.core.logging import get_logger
from scalper.db.models import Bot, RiskEvent, StrategySignal
from scalper.domain.enums import (
    BotStatus,
    ExitReason,
    OrderEventSource,
    OrderType,
    PositionStatus,
    RiskResult,
    Side,
    SignalOutcome,
    SignalType,
    TimeInForce,
    TradingMode,
)
from scalper.exchanges.base import AccountAdapter, ExecutionAdapter, ProductRules
from scalper.exchanges.coinbase.ws_user import (
    UserFeedItem,
    UserOrderEvent,
    UserStreamResyncRequired,
)
from scalper.exchanges.rules import round_limit_price
from scalper.execution.base_runner import BaseBotRunner
from scalper.execution.ledger import get_active_position, ledger_account_stats
from scalper.execution.order_manager import (
    DuplicateOrderError,
    OrderManager,
    OrderResult,
    OrderSubmission,
)
from scalper.execution.reconciler import (
    ExchangeBalanceView,
    ExchangeReconciler,
    ReconciliationReport,
)
from scalper.marketdata.health import FeedHealth
from scalper.marketdata.models import Candle, TradeEvent
from scalper.marketdata.orderbook import OrderBook
from scalper.ml.bundle import LoadedModel
from scalper.ml.inference import record_prediction
from scalper.risk import kill_switch as ks
from scalper.risk.models import AccountState, IntentPurpose, MarketState, OrderIntent
from scalper.risk.recorder import record_decision
from scalper.risk.sizing import size_entry
from scalper.strategies.base import MarketContext, PositionView

log = get_logger("execution.live_runner")


class LiveBotRunner(BaseBotRunner):
    """Drives one triple-gated ``TradingMode.LIVE`` bot."""

    def __init__(
        self,
        *,
        bot_id: uuid.UUID,
        user_id: uuid.UUID,
        exchange_account_id: uuid.UUID,
        symbol: str,
        rules: ProductRules,
        book: OrderBook,
        health: FeedHealth,
        execution_adapter: ExecutionAdapter,
        account_adapter: AccountAdapter,
        fees: FeeModel,
        live_trading_enabled: bool = False,
        expected_slippage_bps: Decimal = Decimal("2"),
        unknown_grace: timedelta = timedelta(seconds=60),
        predictor: LoadedModel | None = None,
        exchange: str | None = None,
        mode: TradingMode = TradingMode.LIVE,
        broker_sandbox_execution: bool = False,
    ) -> None:
        if mode is TradingMode.LIVE:
            if not live_trading_enabled:
                raise PermissionError(
                    "LiveBotRunner refuses to initialize when live_trading_enabled is False"
                )
        elif mode is TradingMode.SANDBOX:
            if not broker_sandbox_execution:
                raise PermissionError(
                    "LiveBotRunner SANDBOX mode requires explicit broker_sandbox_execution=True"
                )
        else:
            raise ValueError(f"Unsupported LiveBotRunner mode: {mode}")
        self.execution_adapter = execution_adapter
        self.account_adapter = account_adapter
        self.expected_slippage_bps = expected_slippage_bps
        self.broker_sandbox_execution = broker_sandbox_execution
        orders = OrderManager(execution_adapter, rules, event_source=OrderEventSource.EXCHANGE_REST)
        self.reconciler = ExchangeReconciler(
            bot_id=bot_id,
            user_id=user_id,
            exchange_account_id=exchange_account_id,
            rules=rules,
            order_manager=orders,
            account_adapter=account_adapter,
            unknown_grace=unknown_grace,
            mode=mode,
        )
        super().__init__(
            bot_id=bot_id,
            user_id=user_id,
            symbol=symbol,
            mode=mode,
            exchange_account_id=exchange_account_id,
            rules=rules,
            book=book,
            health=health,
            fees=fees,
            orders=orders,
            predictor=predictor,
            exchange=exchange,
        )
        self.exchange_account_id: uuid.UUID = exchange_account_id
        self._latest_balances: ExchangeBalanceView | None = None
        self._peak_equity: Decimal = Decimal(0)

    async def recover(
        self, db: AsyncSession, *, warmup_candles: Sequence[Candle] = ()
    ) -> ReconciliationReport:
        bot = await db.get(Bot, self.bot_id)
        if bot is None or bot.mode is not self.mode:
            raise ValueError(f"{self.mode.value} bot {self.bot_id} not found")
        if self.mode is TradingMode.LIVE and bot.live_confirmed_at is None:
            raise PermissionError(f"live bot {self.bot_id} lacks recorded user confirmation")
        if bot.peak_equity_quote is not None and bot.peak_equity_quote > self._peak_equity:
            self._peak_equity = bot.peak_equity_quote

        await self._sync_config(db, bot)
        await self._refresh_predictor(db)

        # Reconcile open/UNKNOWN orders and exchange balances BEFORE processing market events.
        report = await self.reconciler.reconcile(db, strategy_code=self.strategy_code)
        if report.balances is not None:
            self._latest_balances = report.balances

        assert self._extractor is not None
        for c in warmup_candles:
            if c.interval == self._candle_interval:
                self._last_ml_vec = self._extractor.step(c)
                self._last_ctx = self._extractor.engine.context(
                    self.book.top(), feed_live=self.health.is_live, now=c.close_time
                )
        return report

    async def on_user_ws_item(self, db: AsyncSession, item: UserFeedItem) -> OrderResult | None:
        if isinstance(item, UserStreamResyncRequired):
            rep = await self.reconciler.reconcile(db, strategy_code=self.strategy_code)
            if rep.balances is not None:
                self._latest_balances = rep.balances
            return None
        if isinstance(item, UserOrderEvent):
            res = await self.reconciler.handle_user_ws_event(
                db, item, strategy_code=self.strategy_code
            )
            if res is not None:
                rep = await self.reconciler.reconcile(db, strategy_code=self.strategy_code)
                if rep.balances is not None:
                    self._latest_balances = rep.balances
            return res
        return None

    async def periodic_reconcile(
        self, db: AsyncSession, *, now: datetime | None = None
    ) -> ReconciliationReport:
        rep = await self.reconciler.reconcile(db, strategy_code=self.strategy_code, now=now)
        if rep.balances is not None:
            self._latest_balances = rep.balances
        return rep

    async def on_trade(self, db: AsyncSession, ev: TradeEvent) -> list[OrderResult]:
        # Live order matching happens on the exchange, never locally.
        return []

    async def on_book(self, db: AsyncSession, now: datetime | None = None) -> OrderResult | None:
        ts = now or (self.book.last_update or datetime.now(UTC))
        bot = await db.get(Bot, self.bot_id)
        if bot is None or bot.status not in {BotStatus.RUNNING, BotStatus.HALTED}:
            return None
        await self._sync_config(db, bot)
        if bot.status is BotStatus.HALTED:
            await self.cancel_all_open_orders(
                db, reason="bot halted: canceling resting entry orders", side=Side.BUY
            )
        return await self._maybe_exit(db, bot=bot, ctx=self._last_ctx, now=ts)

    async def on_candle(
        self, db: AsyncSession, candle: Candle, *, now: datetime | None = None
    ) -> OrderResult | None:
        bot = await db.get(Bot, self.bot_id)
        if bot is None:
            return None
        await self._sync_config(db, bot)
        if candle.interval != self._candle_interval:
            return None

        assert (
            self._extractor is not None and self._strategy is not None and self._limits is not None
        )
        last_bar = self._extractor.engine.last
        if last_bar is not None and candle.open_time <= last_bar.open_time:
            return None
        ts = now or (candle.open_time + timedelta(minutes=5 if candle.interval == "5m" else 1))
        top = self.book.top()
        snap = self.health.snapshot(ts)
        self._last_ml_vec = self._extractor.step(candle)
        ctx = self._extractor.engine.context(top, feed_live=bool(snap["live"]), now=ts)
        self._last_ctx = ctx

        if self.mode is TradingMode.LIVE and bot.live_confirmed_at is None:
            return None
        if bot.status not in {BotStatus.RUNNING, BotStatus.HALTED}:
            await self.cancel_all_open_orders(db, reason=f"bot {bot.status.value}")
            return None

        # Refresh authoritative exchange balances & reconcile any pending orders before acting.
        rep = await self.reconciler.reconcile(db, strategy_code=self.strategy_code, now=ts)
        if not rep.exchange_reachable or rep.balances is None:
            return None
        self._latest_balances = rep.balances
        if rep.balance_drift_halted:
            return None

        if bot.status is BotStatus.HALTED:
            await self.cancel_all_open_orders(
                db, reason="bot halted: canceling resting entry orders", side=Side.BUY
            )
            pos = await get_active_position(db, self.bot_id, self.symbol)
            if pos is not None:
                return await self._maybe_exit(db, bot=bot, ctx=ctx, now=ts)
            return None

        await self._expire_stale_entry_orders(db, now=ts)

        pos = await get_active_position(db, self.bot_id, self.symbol)
        if pos is not None:
            return await self._maybe_exit(db, bot=bot, ctx=ctx, now=ts)

        if await self._has_open_orders(db):
            return None

        decision = self._strategy.evaluate_entry(ctx)
        assert self._config_id is not None
        if not decision.is_entry or decision.signal is None:
            db.add(
                StrategySignal(
                    bot_id=self.bot_id,
                    config_id=self._config_id,
                    mode=self.mode,
                    ts=ts,
                    symbol=self.symbol,
                    signal_type=SignalType.NO_TRADE,
                    side=None,
                    reason_codes=[r.value for r in decision.no_trade],
                    price_ref=ctx.best_ask or ctx.close,
                    features_snapshot=decision.features,
                    outcome=SignalOutcome.NO_TRADE,
                )
            )
            await db.commit()
            return None

        sig = decision.signal
        sig_row = StrategySignal(
            bot_id=self.bot_id,
            config_id=self._config_id,
            mode=self.mode,
            ts=ts,
            symbol=self.symbol,
            signal_type=SignalType.ENTRY,
            side=sig.side,
            reason_codes=list(sig.reasons),
            price_ref=sig.price_ref,
            features_snapshot=sig.features,
            outcome=SignalOutcome.PENDING,
        )
        db.add(sig_row)
        await db.flush()

        mark = top.mid if top is not None else ctx.close
        acc_state = await self._build_account_state(db, mark_price=mark, now=ts)
        mkt_state = self._build_market_state(now=ts)
        ks_state = await ks.kill_switch_state(db, self.user_id, self.bot_id)

        is_maker_entry = self._entry_liquidity == "maker"
        order_type = OrderType.LIMIT if is_maker_entry else OrderType.MARKET
        limit_px = (
            round_limit_price(top.best_bid, Side.BUY, self.rules)
            if (is_maker_entry and top is not None)
            else None
        )
        ref_px = limit_px if limit_px is not None else sig.price_ref
        liq = Liquidity.MAKER if is_maker_entry else Liquidity.TAKER

        sizing = size_entry(
            limits=self._limits,
            account=acc_state,
            price=ref_px,
            rules=self.rules,
            fees=self.fees,
            liquidity=liq,
            instrument=self.instrument,
            stop_price=sig.stop_price,
        )

        await self._refresh_predictor(db)
        ai_prob: Decimal | None = None
        ai_avail = False
        if self._predictor is not None and self._last_ml_vec is not None:
            ai_prob = self._predictor.predict_proba(self._last_ml_vec)
            ai_avail = True
            record_prediction(
                db,
                model=self._predictor,
                ts=ts,
                probability=ai_prob,
                threshold=self._limits.min_ai_confidence,
                bot_id=self.bot_id,
                signal_id=sig_row.id,
            )

        qty = sizing.quantity if sizing.ok else self.rules.base_min_size
        mult = (
            self.instrument.contract_multiplier
            if self.instrument is not None
            else self.rules.contract_multiplier
        )
        use_post_only = is_maker_entry and self.supports_post_only
        intent = OrderIntent(
            purpose=IntentPurpose.ENTRY,
            side=Side.BUY,
            quantity=qty,
            price_ref=ref_px,
            order_type=order_type,
            post_only=use_post_only,
            signal_present=True,
            ai_probability=ai_prob,
            ai_model_available=ai_avail,
            contract_multiplier=mult,
        )
        risk_dec = self.risk.evaluate(
            intent, self._limits, acc_state, mkt_state, self.fees, ks_state
        )
        record_decision(
            db, risk_dec, user_id=self.user_id, bot_id=self.bot_id, signal_id=sig_row.id
        )

        if not risk_dec.approved or not sizing.ok:
            failed_names = {c.name for c in risk_dec.failures}
            sig_row.outcome = (
                SignalOutcome.FILTERED_BY_AI
                if failed_names == {"ai_confidence"}
                else SignalOutcome.RISK_REJECTED
            )
            if risk_dec.halt:
                bot.status = BotStatus.HALTED
                bot.status_reason = "; ".join(risk_dec.reasons)[:255]
            await db.commit()
            return None

        acct_risk_err = await self._check_account_risk_profile(
            db, proposed_notional_quote=sizing.quantity * ref_px * mult, now=ts
        )
        if acct_risk_err is not None:
            sig_row.outcome = SignalOutcome.RISK_REJECTED
            db.add(
                RiskEvent(
                    bot_id=self.bot_id,
                    user_id=self.user_id,
                    signal_id=sig_row.id,
                    check_name="account_risk_profile",
                    result=RiskResult.REJECT,
                    message=acct_risk_err[:512],
                    details={"mode": self.mode.value},
                )
            )
            await db.commit()
            return None

        if is_maker_entry:
            limit_px = self.resolve_post_only_maker_buy_price(limit_px)
            if limit_px is not None and sig.stop_price is not None and limit_px <= sig.stop_price:
                sig_row.outcome = SignalOutcome.RISK_REJECTED
                db.add(
                    RiskEvent(
                        bot_id=self.bot_id,
                        user_id=self.user_id,
                        signal_id=sig_row.id,
                        check_name="post_only_repeg_below_stop",
                        result=RiskResult.REJECT,
                        message=(
                            f"Re-pegged maker limit {limit_px} fell at or below "
                            f"stop_price {sig.stop_price}"
                        ),
                        details={"mode": self.mode.value},
                    )
                )
                await db.commit()
                return None
            if limit_px is not None:
                ref_px = limit_px

        sig_row.outcome = SignalOutcome.ACTED
        await db.flush()
        try:
            res = await self.orders.submit(
                db,
                OrderSubmission(
                    bot_id=self.bot_id,
                    mode=self.mode,
                    symbol=self.symbol,
                    side=Side.BUY,
                    order_type=order_type,
                    quantity=sizing.quantity,
                    price=limit_px,
                    time_in_force=TimeInForce.GTC if is_maker_entry else TimeInForce.IOC,
                    post_only=use_post_only,
                    expected_price=ref_px,
                    purpose=IntentPurpose.ENTRY,
                    strategy_code=self.strategy_code,
                    signal_id=sig_row.id,
                    exchange_account_id=self.exchange_account_id,
                    stop_price=sig.stop_price,
                    take_profit_price=sig.take_profit_price,
                ),
            )
            if self.venue_id == "mt5" and order_type is OrderType.MARKET:
                rep_fill = await self.reconciler.reconcile(
                    db, strategy_code=self.strategy_code, now=ts
                )
                if rep_fill.balances is not None:
                    self._latest_balances = rep_fill.balances
            return res
        except DuplicateOrderError:
            sig_row.outcome = SignalOutcome.RISK_REJECTED
            await db.commit()
            return None

    async def _maybe_exit(
        self,
        db: AsyncSession,
        *,
        bot: Bot | None = None,
        ctx: MarketContext | None,
        now: datetime,
    ) -> OrderResult | None:
        assert (
            self._strategy is not None and self._limits is not None and self._config_id is not None
        )
        if self.instrument is not None and not self.instrument.trading_hours.is_open(now):
            return None
        active_pos = await get_active_position(db, self.bot_id, self.symbol)
        if active_pos is None or active_pos.status is not PositionStatus.OPEN:
            return None
        if active_pos.quantity <= 0 or active_pos.avg_entry_price is None:
            return None
        top = self.book.top()
        if top is None:
            return None
        if await self._has_open_orders(db, side=Side.SELL):
            return None

        ratcheted = self._maybe_ratchet_position_stop(active_pos, top.best_bid)

        view = PositionView(
            symbol=self.symbol,
            quantity=active_pos.quantity,
            entry_price=active_pos.avg_entry_price,
            opened_at=active_pos.opened_at,
            stop_price=active_pos.stop_price or Decimal(0),
            take_profit_price=active_pos.take_profit_price or Decimal("999999999"),
        )
        exit_sig = self._strategy.evaluate_exit(ctx, view, top.best_bid, now)
        acc_state: AccountState | None = None
        if exit_sig is None and self._latest_balances is not None:
            acc_state = await self._build_account_state(db, mark_price=top.mid, now=now)
            exit_sig = await self._check_intratrade_circuit_breaker(
                db, bot=bot, acc_state=acc_state, bid=top.best_bid
            )
        if exit_sig is None:
            if ratcheted:
                await db.commit()
            return None

        # Cancel any residual open BUY orders BEFORE submitting an exit sell to prevent late
        # partial entry fills from mutating a closed position.
        canceled_buys = await self.cancel_all_open_orders(
            db, reason="canceling residual buy before exit", side=Side.BUY
        )
        if canceled_buys:
            active_pos = await get_active_position(db, self.bot_id, self.symbol)
            if (
                active_pos is None
                or active_pos.status is not PositionStatus.OPEN
                or active_pos.quantity <= 0
            ):
                return None
            acc_state = None

        # Refresh real exchange balances before exit to confirm base asset availability.
        if self._latest_balances is None or canceled_buys:
            rep = await self.reconciler.reconcile(db, strategy_code=self.strategy_code, now=now)
            if rep.balances is not None:
                self._latest_balances = rep.balances
            if (
                rep.balance_drift_halted
                or not rep.exchange_reachable
                or self._latest_balances is None
            ):
                return None
            acc_state = None

        if acc_state is None:
            acc_state = await self._build_account_state(db, mark_price=top.mid, now=now)

        sig_row = StrategySignal(
            bot_id=self.bot_id,
            config_id=self._config_id,
            mode=self.mode,
            ts=now,
            symbol=self.symbol,
            signal_type=SignalType.EXIT,
            side=Side.SELL,
            reason_codes=[exit_sig.reason.value],
            price_ref=exit_sig.price_ref,
            features_snapshot={"detail": exit_sig.detail},
            outcome=SignalOutcome.PENDING,
        )
        db.add(sig_row)
        await db.flush()

        mkt_state = self._build_market_state(now=now)
        ks_state = await ks.kill_switch_state(db, self.user_id, self.bot_id)
        intent = OrderIntent(
            purpose=IntentPurpose.EXIT,
            side=Side.SELL,
            quantity=active_pos.quantity,
            price_ref=top.best_bid,
            order_type=OrderType.MARKET,
            signal_present=True,
            contract_multiplier=self.rules.contract_multiplier,
        )
        risk_dec = self.risk.evaluate(
            intent, self._limits, acc_state, mkt_state, self.fees, ks_state
        )
        record_decision(
            db, risk_dec, user_id=self.user_id, bot_id=self.bot_id, signal_id=sig_row.id
        )
        if not risk_dec.approved:
            sig_row.outcome = SignalOutcome.RISK_REJECTED
            await db.commit()
            return None

        sig_row.outcome = SignalOutcome.ACTED
        await db.flush()
        try:
            res = await self.orders.submit(
                db,
                OrderSubmission(
                    bot_id=self.bot_id,
                    mode=self.mode,
                    symbol=self.symbol,
                    side=Side.SELL,
                    order_type=OrderType.MARKET,
                    quantity=active_pos.quantity,
                    expected_price=top.best_bid,
                    purpose=IntentPurpose.EXIT,
                    exit_reason=exit_sig.reason,
                    strategy_code=self.strategy_code,
                    signal_id=sig_row.id,
                    position_id=active_pos.id,
                    exchange_account_id=self.exchange_account_id,
                    time_in_force=TimeInForce.IOC,
                ),
            )
            if self.venue_id == "mt5":
                rep_exit = await self.reconciler.reconcile(
                    db, strategy_code=self.strategy_code, now=now
                )
                if rep_exit.balances is not None:
                    self._latest_balances = rep_exit.balances
            return res
        except DuplicateOrderError:
            await db.commit()
            return None

    async def flatten_open_position(
        self,
        db: AsyncSession,
        *,
        reason: ExitReason = ExitReason.MANUAL,
        now: datetime | None = None,
    ) -> OrderResult | None:
        ts = now or datetime.now(UTC)
        bot = await db.get(Bot, self.bot_id)
        if bot is not None:
            await self._sync_config(db, bot)
        await self.cancel_all_open_orders(
            db, reason="canceling open orders before manual flatten", side=Side.BUY
        )
        rep = await self.reconciler.reconcile(db, strategy_code=self.strategy_code, now=ts)
        if rep.balances is not None:
            self._latest_balances = rep.balances
        if rep.balance_drift_halted:
            return None
        active_pos = await get_active_position(db, self.bot_id, self.symbol)
        if (
            active_pos is None
            or active_pos.status is not PositionStatus.OPEN
            or active_pos.quantity <= 0
        ):
            return None
        top = self.book.top()
        ref_bid = top.best_bid if top is not None else (active_pos.avg_entry_price or Decimal(0))
        if ref_bid <= 0:
            return None
        res = await self.orders.submit(
            db,
            OrderSubmission(
                bot_id=self.bot_id,
                mode=self.mode,
                symbol=self.symbol,
                side=Side.SELL,
                order_type=OrderType.MARKET,
                quantity=active_pos.quantity,
                expected_price=ref_bid,
                purpose=IntentPurpose.EXIT,
                exit_reason=reason,
                strategy_code=self.strategy_code,
                position_id=active_pos.id,
                exchange_account_id=self.exchange_account_id,
                time_in_force=TimeInForce.IOC,
            ),
        )
        if self.venue_id == "mt5":
            rep_flat = await self.reconciler.reconcile(db, strategy_code=self.strategy_code, now=ts)
            if rep_flat.balances is not None:
                self._latest_balances = rep_flat.balances
        return res

    async def _build_account_state(
        self, db: AsyncSession, *, mark_price: Decimal, now: datetime
    ) -> AccountState:
        stats = await ledger_account_stats(
            db,
            bot_id=self.bot_id,
            mode=self.mode,
            now=now,
            mark_price=mark_price,
        )
        pos = await get_active_position(db, self.bot_id, self.symbol)
        mult = (
            self.rules.contract_multiplier if self.rules.contract_multiplier > 0 else Decimal("1")
        )
        unrealized = (
            unrealized_long(
                pos.quantity,
                pos.avg_entry_price,
                mark_price,
                self.fees.taker_rate,
                contract_multiplier=mult,
            )
            if (pos is not None and pos.quantity > 0 and pos.avg_entry_price is not None)
            else Decimal(0)
        )
        bals = self._latest_balances
        avail_q = bals.available_quote if bals is not None else Decimal(0)
        avail_b = bals.available_base if bals is not None else Decimal(0)
        if bals is None:
            eq = Decimal(0)
        elif self.venue_id == "mt5":
            # MT5 reports cash balance in USD while XAU reflects open CFD lots (not spot cash);
            # account equity is cash balance + unrealized CFD P&L.
            eq = max(Decimal(0), bals.total_quote + unrealized)
        else:
            eq = bals.equity(mark_price)
        bot = await db.get(Bot, self.bot_id)
        if bot is not None and bot.peak_equity_quote and bot.peak_equity_quote > self._peak_equity:
            self._peak_equity = bot.peak_equity_quote
        if eq > self._peak_equity:
            self._peak_equity = eq
            if bot is not None:
                bot.peak_equity_quote = eq
                await db.flush()
        return AccountState(
            available_quote=avail_q,
            available_base=avail_b,
            equity_quote=eq,
            peak_equity_quote=max(self._peak_equity, eq),
            open_positions=stats.open_positions,
            exposure_quote=stats.exposure_quote,
            realized_pnl_today=stats.realized_pnl_today,
            unrealized_pnl=unrealized,
            trades_today=stats.trades_today,
            consecutive_losses=stats.consecutive_losses,
            last_loss_at=stats.last_loss_at,
            unresolved_orders=stats.unresolved_orders,
        )

    def _build_market_state(self, *, now: datetime) -> MarketState:
        return self._build_market_state_with_depth(now=now, depth=50)

    async def _sync_config(self, db: AsyncSession, bot: Bot) -> None:
        await self._sync_strategy_and_extractor(
            db,
            bot,
            expected_slippage_bps=self.expected_slippage_bps,
        )
