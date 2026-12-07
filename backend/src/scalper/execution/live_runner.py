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

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from scalper.accounting.fees import FeeModel, Liquidity
from scalper.accounting.pnl import unrealized_long
from scalper.core.config import get_settings
from scalper.core.logging import get_logger
from scalper.db.models import Bot, BotConfig, Order, Strategy, StrategySignal
from scalper.domain.enums import (
    BotStatus,
    OrderEventSource,
    OrderType,
    PositionStatus,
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
from scalper.execution.state_machine import OPEN_STATES
from scalper.marketdata.health import FeedHealth
from scalper.marketdata.models import Candle, TradeEvent
from scalper.marketdata.orderbook import OrderBook
from scalper.ml.bundle import LoadedModel
from scalper.ml.features import OnlineFeatureExtractor
from scalper.ml.inference import record_prediction, resolve_pending_predictions
from scalper.ml.registry import load_active_model
from scalper.risk import kill_switch as ks
from scalper.risk.engine import RiskEngine
from scalper.risk.models import AccountState, IntentPurpose, MarketState, OrderIntent, RiskLimits
from scalper.risk.recorder import record_decision
from scalper.risk.sizing import size_entry
from scalper.strategies.base import MarketContext, PositionView
from scalper.strategies.base import Strategy as StrategyImpl
from scalper.strategies.ema_scalper import EmaScalperParams, TradeSettings
from scalper.strategies.registry import get_strategy

log = get_logger("execution.live_runner")


class LiveBotRunner:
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
        unknown_grace: timedelta = timedelta(seconds=10),
        predictor: LoadedModel | None = None,
    ) -> None:
        if not live_trading_enabled:
            raise PermissionError(
                "LiveBotRunner refuses to initialize when live_trading_enabled is False"
            )
        self.bot_id = bot_id
        self.user_id = user_id
        self.exchange_account_id = exchange_account_id
        self.symbol = symbol
        self.rules = rules
        self.book = book
        self.health = health
        self.execution_adapter = execution_adapter
        self.account_adapter = account_adapter
        self.fees = fees
        self.expected_slippage_bps = expected_slippage_bps
        self.orders = OrderManager(
            execution_adapter, rules, event_source=OrderEventSource.EXCHANGE_REST
        )
        self.reconciler = ExchangeReconciler(
            bot_id=bot_id,
            user_id=user_id,
            exchange_account_id=exchange_account_id,
            rules=rules,
            order_manager=self.orders,
            account_adapter=account_adapter,
            unknown_grace=unknown_grace,
        )
        self.risk = RiskEngine()
        self.strategy_code = "ema_scalper"
        self._config_id: uuid.UUID | None = None
        self._candle_interval = "1m"
        self._entry_liquidity = "taker"
        self._strategy: StrategyImpl | None = None
        self._extractor: OnlineFeatureExtractor | None = None
        self._limits: RiskLimits | None = None
        self._last_ctx: MarketContext | None = None
        self._last_ml_vec: tuple[float, ...] | None = None
        self._predictor: LoadedModel | None = predictor
        self._pinned_predictor = predictor is not None
        self._latest_balances: ExchangeBalanceView | None = None
        self._peak_equity: Decimal = Decimal(0)

    async def recover(
        self, db: AsyncSession, *, warmup_candles: Sequence[Candle] = ()
    ) -> ReconciliationReport:
        bot = await db.get(Bot, self.bot_id)
        if bot is None or bot.mode is not TradingMode.LIVE:
            raise ValueError(f"live bot {self.bot_id} not found")
        if bot.live_confirmed_at is None:
            raise PermissionError(f"live bot {self.bot_id} lacks recorded user confirmation")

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
        if bot is None or bot.status is not BotStatus.RUNNING:
            return None
        await self._sync_config(db, bot)
        return await self._maybe_exit(db, ctx=self._last_ctx, now=ts)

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
        ts = now or (candle.open_time + timedelta(minutes=5 if candle.interval == "5m" else 1))
        top = self.book.top()
        snap = self.health.snapshot(ts)
        self._last_ml_vec = self._extractor.step(candle)
        ctx = self._extractor.engine.context(top, feed_live=bool(snap["live"]), now=ts)
        self._last_ctx = ctx

        try:
            await resolve_pending_predictions(
                db, symbol=self.symbol, interval=self._candle_interval, now=ts
            )
        except Exception as exc:
            log.debug("live_resolve_predictions_failed", error=repr(exc))

        if bot.status is not BotStatus.RUNNING or bot.live_confirmed_at is None:
            return None

        # Refresh authoritative exchange balances & reconcile any pending orders before acting.
        rep = await self.reconciler.reconcile(db, strategy_code=self.strategy_code, now=ts)
        if not rep.exchange_reachable or rep.balance_drift_halted or rep.balances is None:
            return None
        self._latest_balances = rep.balances

        pos = await get_active_position(db, self.bot_id, self.symbol)
        if pos is not None:
            return await self._maybe_exit(db, ctx=ctx, now=ts)

        if await self._has_open_orders(db):
            return None

        decision = self._strategy.evaluate_entry(ctx)
        assert self._config_id is not None
        if not decision.is_entry or decision.signal is None:
            db.add(
                StrategySignal(
                    bot_id=self.bot_id,
                    config_id=self._config_id,
                    mode=TradingMode.LIVE,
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
            mode=TradingMode.LIVE,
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
        intent = OrderIntent(
            purpose=IntentPurpose.ENTRY,
            side=Side.BUY,
            quantity=qty,
            price_ref=ref_px,
            order_type=order_type,
            signal_present=True,
            ai_probability=ai_prob,
            ai_model_available=ai_avail,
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

        sig_row.outcome = SignalOutcome.ACTED
        await db.flush()
        try:
            return await self.orders.submit(
                db,
                OrderSubmission(
                    bot_id=self.bot_id,
                    mode=TradingMode.LIVE,
                    symbol=self.symbol,
                    side=Side.BUY,
                    order_type=order_type,
                    quantity=sizing.quantity,
                    price=limit_px,
                    time_in_force=TimeInForce.GTC if is_maker_entry else TimeInForce.IOC,
                    expected_price=ref_px,
                    purpose=IntentPurpose.ENTRY,
                    strategy_code=self.strategy_code,
                    signal_id=sig_row.id,
                    exchange_account_id=self.exchange_account_id,
                    stop_price=sig.stop_price,
                    take_profit_price=sig.take_profit_price,
                ),
            )
        except DuplicateOrderError:
            sig_row.outcome = SignalOutcome.RISK_REJECTED
            await db.commit()
            return None

    async def _maybe_exit(
        self,
        db: AsyncSession,
        *,
        ctx: MarketContext | None,
        now: datetime,
    ) -> OrderResult | None:
        assert (
            self._strategy is not None and self._limits is not None and self._config_id is not None
        )
        active_pos = await get_active_position(db, self.bot_id, self.symbol)
        if active_pos is None or active_pos.status is not PositionStatus.OPEN:
            return None
        if active_pos.quantity <= 0 or active_pos.avg_entry_price is None:
            return None
        top = self.book.top()
        if top is None:
            return None

        view = PositionView(
            symbol=self.symbol,
            quantity=active_pos.quantity,
            entry_price=active_pos.avg_entry_price,
            opened_at=active_pos.opened_at,
            stop_price=active_pos.stop_price or Decimal(0),
            take_profit_price=active_pos.take_profit_price or Decimal("999999999"),
        )
        exit_sig = self._strategy.evaluate_exit(ctx, view, top.best_bid, now)
        if exit_sig is None:
            return None

        # Refresh real exchange balances before exit to confirm base asset availability.
        if self._latest_balances is None:
            rep = await self.reconciler.reconcile(db, strategy_code=self.strategy_code, now=now)
            if rep.balances is not None:
                self._latest_balances = rep.balances
            if rep.balance_drift_halted:
                return None

        sig_row = StrategySignal(
            bot_id=self.bot_id,
            config_id=self._config_id,
            mode=TradingMode.LIVE,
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

        acc_state = await self._build_account_state(db, mark_price=top.mid, now=now)
        mkt_state = self._build_market_state(now=now)
        ks_state = await ks.kill_switch_state(db, self.user_id, self.bot_id)
        intent = OrderIntent(
            purpose=IntentPurpose.EXIT,
            side=Side.SELL,
            quantity=active_pos.quantity,
            price_ref=top.best_bid,
            order_type=OrderType.MARKET,
            signal_present=True,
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
            return await self.orders.submit(
                db,
                OrderSubmission(
                    bot_id=self.bot_id,
                    mode=TradingMode.LIVE,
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
        except DuplicateOrderError:
            await db.commit()
            return None

    async def _has_open_orders(self, db: AsyncSession) -> bool:
        row = (
            await db.execute(
                select(Order.id)
                .where(Order.bot_id == self.bot_id, Order.state.in_(list(OPEN_STATES)))
                .limit(1)
            )
        ).first()
        return row is not None

    async def _build_account_state(
        self, db: AsyncSession, *, mark_price: Decimal, now: datetime
    ) -> AccountState:
        stats = await ledger_account_stats(
            db,
            bot_id=self.bot_id,
            mode=TradingMode.LIVE,
            now=now,
            mark_price=mark_price,
        )
        pos = await get_active_position(db, self.bot_id, self.symbol)
        unrealized = (
            unrealized_long(pos.quantity, pos.avg_entry_price, mark_price, self.fees.taker_rate)
            if (pos is not None and pos.quantity > 0 and pos.avg_entry_price is not None)
            else Decimal(0)
        )
        bals = self._latest_balances
        avail_q = bals.available_quote if bals is not None else Decimal(0)
        avail_b = bals.available_base if bals is not None else Decimal(0)
        eq = bals.equity(mark_price) if bals is not None else Decimal(0)
        if eq > self._peak_equity:
            self._peak_equity = eq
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
        snap = self.health.snapshot(now)
        return MarketState(
            feed_live=bool(snap["live"]),
            book=self.book.top(),
            asks=self.book.asks(50) if self.book.initialized else [],
            bids=self.book.bids(50) if self.book.initialized else [],
            rules=self.rules,
            now=now,
        )

    async def _sync_config(self, db: AsyncSession, bot: Bot) -> None:
        if bot.active_config_id is None:
            raise ValueError(f"bot {bot.id} has no active_config_id")
        if self._config_id == bot.active_config_id and self._strategy is not None:
            return
        cfg = await db.get(BotConfig, bot.active_config_id)
        if cfg is None:
            raise ValueError(f"BotConfig {bot.active_config_id} not found")
        strat_row = await db.get(Strategy, bot.strategy_id)
        self.strategy_code = strat_row.code if strat_row is not None else "ema_scalper"

        spec = get_strategy(self.strategy_code)
        params = EmaScalperParams.model_validate(cfg.strategy_params or {})
        trade_settings = TradeSettings(
            take_profit_pct=cfg.take_profit_pct,
            stop_loss_pct=cfg.stop_loss_pct,
            max_spread_bps=cfg.max_spread_bps,
            expected_slippage_bps=self.expected_slippage_bps,
            fees=self.fees,
            max_hold=(
                timedelta(minutes=cfg.max_hold_minutes)
                if cfg.max_hold_minutes is not None
                else None
            ),
        )
        self._strategy = spec.create(cfg.strategy_params or {}, trade_settings)
        if self._extractor is None or self._candle_interval != cfg.candle_interval:
            self._extractor = OnlineFeatureExtractor(self.symbol, params.feature_config())
        self._candle_interval = cfg.candle_interval
        self._entry_liquidity = params.entry_liquidity
        self._limits = RiskLimits.from_bot_config(cfg)
        self._config_id = cfg.id

    async def _refresh_predictor(self, db: AsyncSession) -> None:
        if self._pinned_predictor:
            return
        try:
            active = await load_active_model(db, get_settings().ml_default_model_name)
            self._predictor = active[1] if active is not None else None
        except Exception as exc:
            log.warning("live_load_active_model_failed", error=repr(exc))
            self._predictor = None
