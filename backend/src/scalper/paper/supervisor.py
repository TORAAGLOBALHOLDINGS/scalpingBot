"""BotSupervisor: bridges live ``MarketDataService`` events to running ``PAPER``,
``SANDBOX`` (Coinbase order-preview), and triple-gated ``LIVE`` bots."""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Protocol

from sqlalchemy import exists, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

if TYPE_CHECKING:
    from scalper.engine.lease import SymbolLeaseManager

from scalper.accounting.fees import FeeModel
from scalper.core.config import get_settings
from scalper.core.logging import get_logger
from scalper.db.models import Bot, BotConfig, Order, Position
from scalper.domain.enums import BotStatus, ExchangeEnvironment, PositionStatus, TradingMode
from scalper.exchanges.alpaca.adapter import AlpacaAccountAdapter
from scalper.exchanges.alpaca.client import load_alpaca_credentials
from scalper.exchanges.alpaca.execution import AlpacaExecutionAdapter
from scalper.exchanges.base import AccountAdapter, ExecutionAdapter, ProductRules
from scalper.exchanges.coinbase.adapter import CoinbaseAccountAdapter, to_exchange_symbol
from scalper.exchanges.coinbase.auth import load_signer
from scalper.exchanges.coinbase.execution import CoinbaseExecutionAdapter, OrderPreviewer
from scalper.exchanges.coinbase.ws_user import CoinbaseUserStream
from scalper.exchanges.mt5.adapter import Mt5AccountAdapter
from scalper.exchanges.mt5.client import load_mt5_credentials
from scalper.exchanges.mt5.execution import Mt5ExecutionAdapter
from scalper.exchanges.rules import default_product_rules
from scalper.execution.live_runner import LiveBotRunner
from scalper.execution.order_manager import OrderResult
from scalper.execution.preflight import decrypt_account_credentials
from scalper.execution.state_machine import OPEN_STATES
from scalper.instruments.registry import get_instrument_registry
from scalper.marketdata import store
from scalper.marketdata.health import FeedHealth
from scalper.marketdata.models import Candle, TradeEvent
from scalper.marketdata.orderbook import OrderBook
from scalper.paper.runner import PaperBotRunner
from scalper.security.crypto import KeyRing

log = get_logger("paper.supervisor")


class BotRunnerProtocol(Protocol):
    async def on_trade(self, db: AsyncSession, ev: TradeEvent) -> list[OrderResult]: ...
    async def on_book(
        self, db: AsyncSession, now: datetime | None = None
    ) -> OrderResult | None: ...
    async def on_candle(
        self, db: AsyncSession, candle: Candle, *, now: datetime | None = None
    ) -> OrderResult | None: ...


class _BotMailbox:
    """Non-blocking bounded per-bot event mailbox.

    * Closed candles are queued FIFO (bounded at ``max_candles``) so indicator state never skips.
    * Orderbook ticks coalesce to ``latest_book_ts`` so high-rate L2 updates never build lag.
    * Trades queue FIFO up to ``max_trades`` (dropping oldest ticks only under backpressure).
    """

    def __init__(self, *, max_candles: int = 64, max_trades: int = 256) -> None:
        self.candles: deque[Candle] = deque()
        self.trades: deque[TradeEvent] = deque()
        self.latest_book_ts: datetime | None = None
        self.max_candles = max_candles
        self.max_trades = max_trades
        self.dropped_trades = 0
        self.dropped_candles = 0
        self.in_flight = False
        self.wakeup = asyncio.Event()
        self.idle = asyncio.Event()
        self.idle.set()

    def _mark_active(self) -> None:
        self.idle.clear()
        self.wakeup.set()

    def has_pending(self) -> bool:
        return bool(self.candles or self.trades or self.latest_book_ts is not None)

    def push_candle(self, candle: Candle) -> None:
        if len(self.candles) >= self.max_candles:
            self.candles.popleft()
            self.dropped_candles += 1
        self.candles.append(candle)
        self._mark_active()

    def push_trade(self, ev: TradeEvent) -> None:
        if len(self.trades) >= self.max_trades:
            self.trades.popleft()
            self.dropped_trades += 1
        self.trades.append(ev)
        self._mark_active()

    def push_book(self, ts: datetime) -> None:
        self.latest_book_ts = ts
        self._mark_active()


@dataclass
class _ManagedBot:
    runner: BotRunnerProtocol
    mailbox: _BotMailbox = field(default_factory=_BotMailbox)
    bot_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    tasks: list[asyncio.Task[None]] = field(default_factory=list)
    closers: list[object] = field(default_factory=list)

    async def shutdown(self) -> None:
        for t in self.tasks:
            t.cancel()
        if self.tasks:
            await asyncio.gather(*self.tasks, return_exceptions=True)
        for c in self.closers:
            close_fn = getattr(c, "close", None)
            if callable(close_fn):
                with contextlib.suppress(Exception):
                    res = close_fn()
                    if asyncio.iscoroutine(res):
                        await res


class BotSupervisor:
    """Supervises all ``RUNNING`` bots for one symbol inside the engine process."""

    def __init__(
        self,
        *,
        exchange: str,
        symbol: str,
        sessions: async_sessionmaker[AsyncSession],
        book: OrderBook,
        health: FeedHealth,
        rules: ProductRules | None = None,
        sync_interval_s: float = 5.0,
        reconcile_interval_s: float = 30.0,
        lease_manager: SymbolLeaseManager | None = None,
    ) -> None:
        self.exchange = exchange
        self.symbol = symbol
        self.sessions = sessions
        self.book = book
        self.health = health
        self.rules = rules or default_product_rules(symbol, exchange=exchange)
        self.sync_interval_s = sync_interval_s
        self.reconcile_interval_s = reconcile_interval_s
        self.lease_manager = lease_manager
        self._has_lease = lease_manager is None
        self._bots: dict[uuid.UUID, _ManagedBot] = {}
        self._lock = asyncio.Lock()

    @property
    def has_lease(self) -> bool:
        return self._has_lease

    @property
    def active_bot_ids(self) -> tuple[uuid.UUID, ...]:
        return tuple(self._bots)

    async def sync_once(self) -> None:
        settings = get_settings()
        keyring = KeyRing.from_settings(settings)

        async with self._lock:
            if self.lease_manager is not None:
                acquired = await self.lease_manager.acquire_or_renew(self.exchange, self.symbol)
                if not acquired:
                    if self._bots:
                        log.warning(
                            "supervisor_lease_standby_unloading",
                            symbol=self.symbol,
                            holder=self.lease_manager.holder_id,
                            unloading_bots=len(self._bots),
                        )
                        for managed in self._bots.values():
                            await managed.shutdown()
                        self._bots.clear()
                    self._has_lease = False
                    return
                self._has_lease = True
            async with self.sessions() as db:
                has_open_pos = exists(
                    select(Position.id).where(
                        Position.bot_id == Bot.id,
                        Position.status != PositionStatus.CLOSED,
                    )
                )
                has_open_ord = exists(
                    select(Order.id).where(
                        Order.bot_id == Bot.id,
                        Order.state.in_(list(OPEN_STATES)),
                    )
                )
                supervised_rows = list(
                    (
                        await db.execute(
                            select(Bot).where(
                                Bot.exchange == self.exchange,
                                Bot.symbol == self.symbol,
                                Bot.active_config_id.is_not(None),
                                or_(
                                    Bot.status == BotStatus.RUNNING,
                                    (Bot.status == BotStatus.HALTED)
                                    & (has_open_pos | has_open_ord),
                                    (Bot.status == BotStatus.STOPPED) & has_open_ord,
                                ),
                            )
                        )
                    ).scalars()
                )
                desired = {b.id: b for b in supervised_rows}

            for gone_id in list(self._bots):
                if gone_id not in desired:
                    old_bot = self._bots.pop(gone_id)
                    cancel_fn = getattr(old_bot.runner, "cancel_all_open_orders", None)
                    if callable(cancel_fn):
                        try:
                            async with self.sessions() as cancel_db:
                                await cancel_fn(cancel_db, reason="bot unloaded by supervisor")
                        except Exception as exc:
                            log.warning(
                                "bot_unload_cancel_failed",
                                bot_id=str(gone_id),
                                error=repr(exc),
                            )
                    await old_bot.shutdown()
                    log.info("bot_unloaded", bot_id=str(gone_id))

            now = datetime.now(UTC)
            for bot_id in desired:
                if bot_id in self._bots:
                    continue
                try:
                    async with self.sessions() as bot_db:
                        fresh_bot = await bot_db.get(Bot, bot_id)
                        if fresh_bot is None:
                            continue
                        cfg = (
                            await bot_db.get(BotConfig, fresh_bot.active_config_id)
                            if fresh_bot.active_config_id is not None
                            else None
                        )
                        interval = cfg.candle_interval if cfg is not None else "1m"
                        lookback = timedelta(hours=120 if interval == "5m" else 24)
                        warmup = await store.load_candles(
                            bot_db,
                            self.exchange,
                            self.symbol,
                            interval,
                            now - lookback,
                            now,
                        )
                        inst = get_instrument_registry().get_by_symbol(
                            self.symbol, exchange=self.exchange
                        )
                        is_24_7 = (
                            inst.trading_hours.is_24_7
                            if inst is not None
                            else (self.exchange == "coinbase")
                        )
                        if len(warmup) < 300 and not is_24_7:
                            # Across weekend / holiday closures (e.g. 24/5 Spot Gold or U.S.
                            # Equities), the trailing 24h wall-clock window may hold 0 bars;
                            # fall back to the most recent 1,440 stored closed bars prior to `now`.
                            warmup = await store.latest_candles(
                                bot_db,
                                self.exchange,
                                self.symbol,
                                interval,
                                1440,
                                before=now,
                            )
                        recovered_bot = await self._start_bot(
                            bot_db,
                            bot=fresh_bot,
                            warmup=warmup,
                            keyring=keyring,
                            live_enabled=settings.live_trading_enabled,
                        )
                        if recovered_bot is not None:
                            self._bots[bot_id] = recovered_bot
                            log.info(
                                "bot_recovered",
                                bot_id=str(bot_id),
                                mode=fresh_bot.mode.value,
                                status=fresh_bot.status.value,
                                warmup_bars=len(warmup),
                            )
                except Exception as exc:
                    log.error("bot_recover_failed", bot_id=str(bot_id), error=repr(exc))

    async def _start_bot(
        self,
        db: AsyncSession,
        *,
        bot: Bot,
        warmup: list[Candle],
        keyring: KeyRing,
        live_enabled: bool,
    ) -> _ManagedBot | None:
        if bot.mode is TradingMode.PAPER:
            runner = PaperBotRunner(
                bot_id=bot.id,
                user_id=bot.user_id,
                symbol=self.symbol,
                rules=self.rules,
                book=self.book,
                health=self.health,
                exchange=self.exchange,
            )
            await runner.recover(db, warmup_candles=warmup)
            managed = _ManagedBot(runner=runner)
            managed.tasks.extend(
                [
                    asyncio.create_task(
                        self._bot_event_worker(bot.id, managed),
                        name=f"bot-loop-{bot.id}",
                    ),
                    asyncio.create_task(
                        self._periodic_reconcile(runner, managed.bot_lock),
                        name=f"reconcile-{bot.id}",
                    ),
                ]
            )
            return managed

        if bot.exchange_account_id is None:
            log.error("bot_missing_exchange_account", bot_id=str(bot.id), mode=bot.mode.value)
            return None

        acct, api_key, api_secret = await decrypt_account_credentials(
            db, keyring, account_id=bot.exchange_account_id, user_id=bot.user_id
        )
        fees = FeeModel.from_fee_tier(acct.fee_tier)

        if acct.exchange == "alpaca":
            alpaca_creds = load_alpaca_credentials(api_key, api_secret)
            del api_key, api_secret
            if bot.mode is TradingMode.SANDBOX:
                alpaca_preview: OrderPreviewer = AlpacaExecutionAdapter(
                    acct.environment, alpaca_creds, self.rules, live_trading_enabled=False
                )
                s_runner = PaperBotRunner(
                    bot_id=bot.id,
                    user_id=bot.user_id,
                    symbol=self.symbol,
                    rules=self.rules,
                    book=self.book,
                    health=self.health,
                    mode=TradingMode.SANDBOX,
                    exchange_account_id=acct.id,
                    previewer=alpaca_preview,
                    fees=fees,
                    exchange=acct.exchange,
                )
                await s_runner.recover(db, warmup_candles=warmup)
                managed = _ManagedBot(runner=s_runner, closers=[alpaca_preview])
                managed.tasks.extend(
                    [
                        asyncio.create_task(
                            self._bot_event_worker(bot.id, managed),
                            name=f"bot-loop-{bot.id}",
                        ),
                        asyncio.create_task(
                            self._periodic_reconcile(s_runner, managed.bot_lock),
                            name=f"reconcile-{bot.id}",
                        ),
                    ]
                )
                return managed

            if not live_enabled or bot.live_confirmed_at is None:
                log.error(
                    "live_bot_blocked_by_engine_gate",
                    bot_id=str(bot.id),
                    live_enabled=live_enabled,
                    confirmed=bot.live_confirmed_at is not None,
                )
                bot.status = BotStatus.HALTED
                bot.status_reason = "blocked by engine live-trading safety gate"
                await db.commit()
                return None

            alpaca_exec: ExecutionAdapter = AlpacaExecutionAdapter(
                acct.environment, alpaca_creds, self.rules, live_trading_enabled=True
            )
            alpaca_acct: AccountAdapter = AlpacaAccountAdapter(acct.environment, alpaca_creds)
            l_runner = LiveBotRunner(
                bot_id=bot.id,
                user_id=bot.user_id,
                exchange_account_id=acct.id,
                symbol=self.symbol,
                rules=self.rules,
                book=self.book,
                health=self.health,
                execution_adapter=alpaca_exec,
                account_adapter=alpaca_acct,
                fees=fees,
                live_trading_enabled=True,
                exchange=acct.exchange,
            )
            await l_runner.recover(db, warmup_candles=warmup)
            managed = _ManagedBot(runner=l_runner, closers=[alpaca_exec, alpaca_acct])
            managed.tasks.extend(
                [
                    asyncio.create_task(
                        self._bot_event_worker(bot.id, managed),
                        name=f"bot-loop-{bot.id}",
                    ),
                    asyncio.create_task(
                        self._periodic_reconcile(l_runner, managed.bot_lock),
                        name=f"reconcile-{bot.id}",
                    ),
                ]
            )
            return managed

        if acct.exchange == "mt5":
            mt5_creds = load_mt5_credentials(api_key, api_secret)
            del api_key, api_secret
            if bot.mode is TradingMode.SANDBOX:
                if acct.environment is ExchangeEnvironment.SANDBOX:
                    # Connected MT5 Demo/Sandbox terminal: execute & reconcile real Demo orders
                    # directly on the connected MT5 account while refusing PRODUCTION accounts.
                    mt5_sbx_exec: ExecutionAdapter = Mt5ExecutionAdapter(
                        ExchangeEnvironment.SANDBOX,
                        mt5_creds,
                        self.rules,
                        live_trading_enabled=False,
                    )
                    mt5_sbx_acct: AccountAdapter = Mt5AccountAdapter(
                        ExchangeEnvironment.SANDBOX, mt5_creds
                    )
                    sbx_live_runner = LiveBotRunner(
                        bot_id=bot.id,
                        user_id=bot.user_id,
                        exchange_account_id=acct.id,
                        symbol=self.symbol,
                        rules=self.rules,
                        book=self.book,
                        health=self.health,
                        execution_adapter=mt5_sbx_exec,
                        account_adapter=mt5_sbx_acct,
                        fees=fees,
                        live_trading_enabled=False,
                        exchange=acct.exchange,
                        mode=TradingMode.SANDBOX,
                        broker_sandbox_execution=True,
                    )
                    await sbx_live_runner.recover(db, warmup_candles=warmup)
                    managed = _ManagedBot(
                        runner=sbx_live_runner, closers=[mt5_sbx_exec, mt5_sbx_acct]
                    )
                    managed.tasks.extend(
                        [
                            asyncio.create_task(
                                self._bot_event_worker(bot.id, managed),
                                name=f"bot-loop-{bot.id}",
                            ),
                            asyncio.create_task(
                                self._periodic_reconcile(sbx_live_runner, managed.bot_lock),
                                name=f"reconcile-{bot.id}",
                            ),
                        ]
                    )
                    return managed

                mt5_preview: OrderPreviewer = Mt5ExecutionAdapter(
                    acct.environment, mt5_creds, self.rules, live_trading_enabled=False
                )
                s_runner = PaperBotRunner(
                    bot_id=bot.id,
                    user_id=bot.user_id,
                    symbol=self.symbol,
                    rules=self.rules,
                    book=self.book,
                    health=self.health,
                    mode=TradingMode.SANDBOX,
                    exchange_account_id=acct.id,
                    previewer=mt5_preview,
                    fees=fees,
                    exchange=acct.exchange,
                )
                await s_runner.recover(db, warmup_candles=warmup)
                managed = _ManagedBot(runner=s_runner, closers=[mt5_preview])
                managed.tasks.extend(
                    [
                        asyncio.create_task(
                            self._bot_event_worker(bot.id, managed),
                            name=f"bot-loop-{bot.id}",
                        ),
                        asyncio.create_task(
                            self._periodic_reconcile(s_runner, managed.bot_lock),
                            name=f"reconcile-{bot.id}",
                        ),
                    ]
                )
                return managed

            if not live_enabled or bot.live_confirmed_at is None:
                log.error(
                    "live_bot_blocked_by_engine_gate",
                    bot_id=str(bot.id),
                    live_enabled=live_enabled,
                    confirmed=bot.live_confirmed_at is not None,
                )
                bot.status = BotStatus.HALTED
                bot.status_reason = "blocked by engine live-trading safety gate"
                await db.commit()
                return None

            mt5_exec: ExecutionAdapter = Mt5ExecutionAdapter(
                acct.environment, mt5_creds, self.rules, live_trading_enabled=True
            )
            mt5_acct: AccountAdapter = Mt5AccountAdapter(acct.environment, mt5_creds)
            l_runner = LiveBotRunner(
                bot_id=bot.id,
                user_id=bot.user_id,
                exchange_account_id=acct.id,
                symbol=self.symbol,
                rules=self.rules,
                book=self.book,
                health=self.health,
                execution_adapter=mt5_exec,
                account_adapter=mt5_acct,
                fees=fees,
                live_trading_enabled=True,
                exchange=acct.exchange,
            )
            await l_runner.recover(db, warmup_candles=warmup)
            managed = _ManagedBot(runner=l_runner, closers=[mt5_exec, mt5_acct])
            managed.tasks.extend(
                [
                    asyncio.create_task(
                        self._bot_event_worker(bot.id, managed),
                        name=f"bot-loop-{bot.id}",
                    ),
                    asyncio.create_task(
                        self._periodic_reconcile(l_runner, managed.bot_lock),
                        name=f"reconcile-{bot.id}",
                    ),
                ]
            )
            return managed

        signer = load_signer(api_key, api_secret)
        del api_key, api_secret

        if bot.mode is TradingMode.SANDBOX:
            preview_adapter = CoinbaseExecutionAdapter(
                acct.environment, signer, self.rules, live_trading_enabled=False
            )
            s_runner = PaperBotRunner(
                bot_id=bot.id,
                user_id=bot.user_id,
                symbol=self.symbol,
                rules=self.rules,
                book=self.book,
                health=self.health,
                mode=TradingMode.SANDBOX,
                exchange_account_id=acct.id,
                previewer=preview_adapter,
                fees=fees,
                exchange=acct.exchange,
            )
            await s_runner.recover(db, warmup_candles=warmup)
            managed = _ManagedBot(runner=s_runner, closers=[preview_adapter])
            managed.tasks.extend(
                [
                    asyncio.create_task(
                        self._bot_event_worker(bot.id, managed),
                        name=f"bot-loop-{bot.id}",
                    ),
                    asyncio.create_task(
                        self._periodic_reconcile(s_runner, managed.bot_lock),
                        name=f"reconcile-{bot.id}",
                    ),
                ]
            )
            return managed

        # TradingMode.LIVE — enforce triple gate at engine boundary too
        if not live_enabled or bot.live_confirmed_at is None:
            log.error(
                "live_bot_blocked_by_engine_gate",
                bot_id=str(bot.id),
                live_enabled=live_enabled,
                confirmed=bot.live_confirmed_at is not None,
            )
            bot.status = BotStatus.HALTED
            bot.status_reason = "blocked by engine live-trading safety gate"
            await db.commit()
            return None

        exec_adapter = CoinbaseExecutionAdapter(
            acct.environment, signer, self.rules, live_trading_enabled=True
        )
        acct_adapter = CoinbaseAccountAdapter(acct.environment, signer)
        l_runner = LiveBotRunner(
            bot_id=bot.id,
            user_id=bot.user_id,
            exchange_account_id=acct.id,
            symbol=self.symbol,
            rules=self.rules,
            book=self.book,
            health=self.health,
            execution_adapter=exec_adapter,
            account_adapter=acct_adapter,
            fees=fees,
            live_trading_enabled=True,
            exchange=acct.exchange,
        )
        await l_runner.recover(db, warmup_candles=warmup)

        user_stream = CoinbaseUserStream(
            signer=signer, product_ids=(to_exchange_symbol(self.symbol),)
        )
        managed = _ManagedBot(
            runner=l_runner,
            closers=[exec_adapter, acct_adapter],
        )
        loop_task = asyncio.create_task(
            self._bot_event_worker(bot.id, managed),
            name=f"bot-loop-{bot.id}",
        )
        ws_task = asyncio.create_task(
            self._consume_user_ws(l_runner, user_stream, managed.bot_lock),
            name=f"user-ws-{bot.id}",
        )
        recon_task = asyncio.create_task(
            self._periodic_reconcile(l_runner, managed.bot_lock),
            name=f"reconcile-{bot.id}",
        )
        managed.tasks.extend([loop_task, ws_task, recon_task])
        return managed

    async def _bot_event_worker(self, bot_id: uuid.UUID, managed: _ManagedBot) -> None:
        mb = managed.mailbox
        while True:
            await mb.wakeup.wait()
            mb.wakeup.clear()
            mb.in_flight = True
            try:
                while mb.has_pending():
                    while mb.candles:
                        candle = mb.candles.popleft()
                        try:
                            async with managed.bot_lock, self.sessions() as db:
                                await managed.runner.on_candle(db, candle)
                        except asyncio.CancelledError:
                            raise
                        except Exception as exc:
                            log.error("bot_candle_error", bot_id=str(bot_id), error=repr(exc))

                    while mb.trades:
                        ev = mb.trades.popleft()
                        try:
                            async with managed.bot_lock, self.sessions() as db:
                                await managed.runner.on_trade(db, ev)
                        except asyncio.CancelledError:
                            raise
                        except Exception as exc:
                            log.error("bot_trade_error", bot_id=str(bot_id), error=repr(exc))

                    if mb.latest_book_ts is not None:
                        book_ts = mb.latest_book_ts
                        mb.latest_book_ts = None
                        try:
                            async with managed.bot_lock, self.sessions() as db:
                                await managed.runner.on_book(db, book_ts)
                        except asyncio.CancelledError:
                            raise
                        except Exception as exc:
                            log.error("bot_book_error", bot_id=str(bot_id), error=repr(exc))
            finally:
                mb.in_flight = False
                if not mb.has_pending():
                    mb.idle.set()

    async def _consume_user_ws(
        self,
        runner: LiveBotRunner,
        stream: CoinbaseUserStream,
        bot_lock: asyncio.Lock,
    ) -> None:
        try:
            async for item in stream.events():
                try:
                    async with bot_lock, self.sessions() as db:
                        await runner.on_user_ws_item(db, item)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    log.error(
                        "live_user_ws_item_failed",
                        bot_id=str(runner.bot_id),
                        error=repr(exc),
                    )
        except asyncio.CancelledError:
            stream.stop()
            raise

    async def _periodic_reconcile(
        self,
        runner: LiveBotRunner | PaperBotRunner,
        bot_lock: asyncio.Lock,
    ) -> None:
        while True:
            await asyncio.sleep(self.reconcile_interval_s)
            try:
                async with bot_lock, self.sessions() as db:
                    await runner.periodic_reconcile(db)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning(
                    "periodic_reconcile_failed",
                    bot_id=str(runner.bot_id),
                    error=repr(exc),
                )

    async def flush(self, *, max_wait_s: float = 5.0) -> None:
        """Wait for all currently queued per-bot market events to finish processing."""
        managed_list = list(self._bots.values())
        if not managed_list:
            return
        async with asyncio.timeout(max_wait_s):
            await asyncio.gather(*(m.mailbox.idle.wait() for m in managed_list))

    async def run(self, stop: asyncio.Event) -> None:
        await self.sync_once()
        try:
            while not stop.is_set():
                try:
                    await asyncio.wait_for(stop.wait(), timeout=self.sync_interval_s)
                    break
                except TimeoutError:
                    try:
                        await self.sync_once()
                    except Exception as exc:
                        log.warning("supervisor_sync_failed", error=repr(exc))
        finally:
            async with self._lock:
                for managed in self._bots.values():
                    await managed.shutdown()
                self._bots.clear()
                if self.lease_manager is not None and self._has_lease:
                    await self.lease_manager.release(self.exchange, self.symbol)
                    self._has_lease = False

    async def on_trade(self, ev: TradeEvent) -> None:
        if not self._bots:
            return
        for managed in tuple(self._bots.values()):
            managed.mailbox.push_trade(ev)
        await asyncio.sleep(0)

    async def on_book(self, ts: datetime) -> None:
        if not self._bots:
            return
        for managed in tuple(self._bots.values()):
            managed.mailbox.push_book(ts)
        await asyncio.sleep(0)

    async def on_candle(self, candle: Candle) -> None:
        if not self._bots:
            return
        for managed in tuple(self._bots.values()):
            managed.mailbox.push_candle(candle)
        await asyncio.sleep(0)
