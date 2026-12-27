"""PaperBotRunner: executes strategy -> risk -> OrderManager -> PaperExchange for one bot,
including safe process-restart recovery."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from scalper.accounting.fees import FeeModel, Liquidity
from scalper.accounting.pnl import unrealized_long
from scalper.core.logging import get_logger
from scalper.db.models import (
    Bot,
    Order,
    OrderFill,
    PaperSession,
    RiskEvent,
    StrategySignal,
)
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
from scalper.exchanges.base import ExchangeFill, ExecutionAdapter, ProductRules
from scalper.exchanges.coinbase.execution import OrderPreviewer, SandboxPreviewExecutionAdapter
from scalper.exchanges.rules import round_limit_price
from scalper.execution.base_runner import BaseBotRunner
from scalper.execution.ledger import get_active_position, ledger_account_stats
from scalper.execution.order_manager import (
    DuplicateOrderError,
    OrderManager,
    OrderResult,
    OrderSubmission,
)
from scalper.execution.state_machine import OPEN_STATES, UNRESOLVED_STATES
from scalper.marketdata.health import FeedHealth
from scalper.marketdata.models import Candle, TradeEvent
from scalper.marketdata.orderbook import OrderBook
from scalper.ml.bundle import LoadedModel
from scalper.ml.inference import record_prediction
from scalper.paper.exchange import PaperExchange, PaperSlippageConfig
from scalper.paper.session import PaperWallet, ensure_paper_session, persist_wallet
from scalper.risk import kill_switch as ks
from scalper.risk.models import AccountState, IntentPurpose, MarketState, OrderIntent
from scalper.risk.recorder import record_decision
from scalper.risk.sizing import size_entry
from scalper.strategies.base import MarketContext, PositionView

log = get_logger("paper.runner")


class PaperBotRunner(BaseBotRunner):
    """Drives one ``PAPER`` or ``SANDBOX`` (Coinbase order-preview + simulated fills) bot."""

    def __init__(
        self,
        *,
        bot_id: uuid.UUID,
        user_id: uuid.UUID,
        symbol: str,
        rules: ProductRules,
        book: OrderBook,
        health: FeedHealth,
        mode: TradingMode = TradingMode.PAPER,
        exchange_account_id: uuid.UUID | None = None,
        previewer: OrderPreviewer | None = None,
        fees: FeeModel | None = None,
        extra_slippage_bps: Decimal = Decimal("1"),
        predictor: LoadedModel | None = None,
        exchange: str | None = None,
    ) -> None:
        if mode not in {TradingMode.PAPER, TradingMode.SANDBOX}:
            raise ValueError(f"PaperBotRunner supports PAPER or SANDBOX, got {mode}")
        if mode is TradingMode.SANDBOX and (previewer is None or exchange_account_id is None):
            raise ValueError("SANDBOX mode requires both previewer and exchange_account_id")
        resolved_fees = fees or FeeModel.from_fee_tier(None)
        self.slippage_cfg = PaperSlippageConfig(extra_slippage_bps=extra_slippage_bps)
        self.wallet = PaperWallet(quote_asset=rules.quote_asset, base_asset=rules.base_asset)
        self.exchange = PaperExchange(
            rules=rules,
            fees=resolved_fees,
            wallet=self.wallet,
            book_provider=lambda: self.book,
            slippage=self.slippage_cfg,
        )
        exec_adapter: ExecutionAdapter = (
            SandboxPreviewExecutionAdapter(previewer, self.exchange)
            if previewer is not None
            else self.exchange
        )
        orders = OrderManager(
            exec_adapter,
            rules,
            event_source=OrderEventSource.PAPER,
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
            fees=resolved_fees,
            orders=orders,
            predictor=predictor,
            exchange=exchange,
        )
        self._session_id: uuid.UUID | None = None

    async def recover(self, db: AsyncSession, *, warmup_candles: Sequence[Candle] = ()) -> None:
        """Hydrate paper session, open orders, positions, and indicator history after startup."""
        bot = await db.get(Bot, self.bot_id)
        if bot is None or bot.mode not in {TradingMode.PAPER, TradingMode.SANDBOX}:
            raise ValueError(f"paper/sandbox bot {self.bot_id} not found")
        self.mode = bot.mode
        if bot.exchange_account_id is not None:
            self.exchange_account_id = bot.exchange_account_id
        await self._sync_config(db, bot)

        ps = await ensure_paper_session(
            db,
            bot_id=self.bot_id,
            fees=self.fees,
            extra_slippage_bps=self.slippage_cfg.extra_slippage_bps,
            quote_asset=self.rules.quote_asset,
            base_asset=self.rules.base_asset,
        )
        self._session_id = ps.id
        if ps.fee_model and "maker_rate" in ps.fee_model and "taker_rate" in ps.fee_model:
            self.fees = FeeModel(
                Decimal(str(ps.fee_model["maker_rate"])),
                Decimal(str(ps.fee_model["taker_rate"])),
            )
            self.exchange.fees = self.fees
            # Re-bind strategy trade settings so fee model matches the session.
            await self._sync_config(db, bot, force=True)

        restored = PaperWallet.from_json(
            ps.balances,
            quote_asset=self.rules.quote_asset,
            base_asset=self.rules.base_asset,
        )
        self.wallet.available = restored.available
        self.wallet.hold = restored.hold
        self.wallet.peak_equity = restored.peak_equity

        # Re-hydrate any non-terminal orders that had already been accepted by PaperExchange.
        open_orders = list(
            (
                await db.execute(
                    select(Order)
                    .where(Order.bot_id == self.bot_id, Order.state.in_(list(OPEN_STATES)))
                    .order_by(Order.created_at)
                )
            ).scalars()
        )
        for ord_row in open_orders:
            if ord_row.exchange_order_id is None:
                # Never reached PaperExchange before crash: leave absent so reconciler aborts it.
                continue
            fill_rows = list(
                (
                    await db.execute(
                        select(OrderFill)
                        .where(OrderFill.order_id == ord_row.id)
                        .order_by(OrderFill.ts, OrderFill.created_at)
                    )
                ).scalars()
            )
            efills = [
                ExchangeFill(
                    exchange_trade_id=f.exchange_trade_id,
                    price=f.price,
                    quantity=f.quantity,
                    quote_quantity=f.quote_quantity,
                    fee=f.fee,
                    fee_asset=f.fee_asset,
                    fee_quote_equiv=f.fee_quote_equiv,
                    is_maker=f.is_maker,
                    ts=f.ts,
                )
                for f in fill_rows
            ]
            self.exchange.restore_open_order(
                client_order_id=ord_row.client_order_id,
                exchange_order_id=ord_row.exchange_order_id,
                symbol=ord_row.symbol,
                side=ord_row.side,
                order_type=ord_row.type,
                quantity=ord_row.quantity,
                price=ord_row.price,
                time_in_force=ord_row.time_in_force,
                state=ord_row.state,
                created_at=ord_row.created_at,
                fills=efills,
            )

        await self.orders.reconcile_open_orders(
            db, bot_id=self.bot_id, strategy_code=self.strategy_code
        )
        await self._refresh_predictor(db)
        await self._save_wallet(db)
        await db.commit()

        assert self._extractor is not None
        for c in warmup_candles:
            if c.interval == self._candle_interval:
                self._last_ml_vec = self._extractor.step(c)
                self._last_ctx = self._extractor.engine.context(
                    self.book.top(), feed_live=self.health.is_live, now=c.close_time
                )

    async def periodic_reconcile(
        self, db: AsyncSession, *, now: datetime | None = None
    ) -> list[OrderResult]:
        """Self-heal any interrupted write-ahead SUBMITTED/UNKNOWN paper orders after 15s grace."""
        results = await self.orders.reconcile_open_orders(
            db,
            bot_id=self.bot_id,
            strategy_code=self.strategy_code,
            unknown_grace=timedelta(seconds=15),
            now=now,
        )
        if results:
            top = self.book.top()
            await self._save_wallet(db, mark_price=top.mid if top else None)
            await db.commit()
        return results

    async def on_trade(self, db: AsyncSession, ev: TradeEvent) -> list[OrderResult]:
        updates = self.exchange.on_trade(ev.price, ev.size, ev.ts)
        return await self._apply_passive_updates(db, updates)

    async def on_book(self, db: AsyncSession, now: datetime | None = None) -> OrderResult | None:
        ts = now or (self.book.last_update or datetime.now(UTC))
        await self._apply_passive_updates(db, self.exchange.on_book(ts))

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

        if bot.status not in {BotStatus.RUNNING, BotStatus.HALTED}:
            await self.cancel_all_open_orders(db, reason=f"bot {bot.status.value}")
            return None

        if bot.status is BotStatus.HALTED:
            await self.cancel_all_open_orders(
                db, reason="bot halted: canceling resting entry orders", side=Side.BUY
            )
            pos = await get_active_position(db, self.bot_id, self.symbol)
            if pos is not None:
                return await self._maybe_exit(db, bot=bot, ctx=ctx, now=ts, pos=pos)
            return None

        await self._expire_stale_entry_orders(db, now=ts)

        # Self-heal any orphaned SUBMITTED/UNKNOWN paper order (e.g. interrupted exit leaving
        # position stuck in CLOSING) before evaluating exits and entries.
        unresolved = (
            await db.execute(
                select(Order.id)
                .where(Order.bot_id == self.bot_id, Order.state.in_(list(UNRESOLVED_STATES)))
                .limit(1)
            )
        ).first()
        if unresolved is not None:
            await self.periodic_reconcile(db, now=ts)

        # 1. Check exits first if a position is open.
        pos = await get_active_position(db, self.bot_id, self.symbol)
        if pos is not None:
            return await self._maybe_exit(db, bot=bot, ctx=ctx, now=ts, pos=pos)

        # 2. Do not evaluate entries if any order is still open/resting.
        if await self._has_open_orders(db):
            return None

        # 3. Evaluate entry signal.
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
        except DuplicateOrderError:
            sig_row.outcome = SignalOutcome.RISK_REJECTED
            await db.commit()
            return None

        await self._save_wallet(db, mark_price=mark)
        await db.commit()
        return res

    async def _maybe_exit(
        self,
        db: AsyncSession,
        *,
        bot: Bot,
        ctx: MarketContext | None,
        now: datetime,
        pos: object | None = None,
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
        acc_state = await self._build_account_state(db, mark_price=top.mid, now=now)
        if exit_sig is None:
            exit_sig = await self._check_intratrade_circuit_breaker(
                db, bot=bot, acc_state=acc_state, bid=top.best_bid
            )
        if exit_sig is None:
            if ratcheted:
                await db.commit()
            return None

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
        except DuplicateOrderError:
            await db.commit()
            return None

        await self._save_wallet(db, mark_price=top.mid)
        await db.commit()
        return res

    async def _after_orders_canceled(self, db: AsyncSession, count: int) -> None:
        if count > 0:
            await self._save_wallet(db)
            await db.commit()

    async def flatten_open_position(
        self,
        db: AsyncSession,
        *,
        reason: ExitReason = ExitReason.MANUAL,
        now: datetime | None = None,
    ) -> OrderResult | None:
        _ = now
        bot = await db.get(Bot, self.bot_id)
        if bot is not None:
            await self._sync_config(db, bot)
        await self.cancel_all_open_orders(
            db, reason="canceling open orders before manual flatten", side=Side.BUY
        )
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
        await self._save_wallet(db, mark_price=top.mid if top else ref_bid)
        await db.commit()
        return res

    async def _apply_passive_updates(
        self, db: AsyncSession, updates: Sequence[object]
    ) -> list[OrderResult]:
        from scalper.exchanges.base import ExchangeOrderUpdate

        results: list[OrderResult] = []
        for upd in updates:
            assert isinstance(upd, ExchangeOrderUpdate)
            ord_row = (
                await db.execute(select(Order).where(Order.client_order_id == upd.client_order_id))
            ).scalar_one_or_none()
            if ord_row is None:
                continue
            res = await self.orders.apply_update(
                db,
                ord_row,
                upd,
                strategy_code=self.strategy_code,
                source=OrderEventSource.PAPER,
            )
            results.append(res)
        if results:
            top = self.book.top()
            await self._save_wallet(db, mark_price=top.mid if top else None)
            await db.commit()
        return results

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
        eq = self.wallet.equity(mark_price, contract_multiplier=mult)
        return AccountState(
            available_quote=self.wallet.avail(self.rules.quote_asset),
            available_base=self.wallet.avail(self.rules.base_asset),
            equity_quote=eq,
            peak_equity_quote=self.wallet.peak_equity,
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
        return self._build_market_state_with_depth(
            now=now, depth=self.slippage_cfg.book_depth_levels
        )

    async def _sync_config(self, db: AsyncSession, bot: Bot, *, force: bool = False) -> None:
        await self._sync_strategy_and_extractor(
            db,
            bot,
            expected_slippage_bps=self.slippage_cfg.extra_slippage_bps,
            force=force,
        )

    async def _save_wallet(self, db: AsyncSession, *, mark_price: Decimal | None = None) -> None:
        if mark_price is not None and mark_price > 0:
            self.wallet.equity(
                mark_price,
                contract_multiplier=self.rules.contract_multiplier,
            )
        if self._session_id is not None:
            ps = await db.get(PaperSession, self._session_id)
            if ps is not None:
                await persist_wallet(db, ps, self.wallet)
