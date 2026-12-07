"""BotSupervisor: bridges live ``MarketDataService`` events to running ``PAPER``,
``SANDBOX`` (Coinbase order-preview), and triple-gated ``LIVE`` bots."""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Protocol

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from scalper.accounting.fees import FeeModel
from scalper.core.config import get_settings
from scalper.core.logging import get_logger
from scalper.db.models import Bot
from scalper.domain.enums import BotStatus, TradingMode
from scalper.exchanges.base import ProductRules
from scalper.exchanges.coinbase.adapter import CoinbaseAccountAdapter, to_exchange_symbol
from scalper.exchanges.coinbase.auth import load_signer
from scalper.exchanges.coinbase.execution import CoinbaseExecutionAdapter
from scalper.exchanges.coinbase.ws_user import CoinbaseUserStream
from scalper.exchanges.rules import default_product_rules
from scalper.execution.live_runner import LiveBotRunner
from scalper.execution.order_manager import OrderResult
from scalper.execution.preflight import decrypt_account_credentials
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


@dataclass
class _ManagedBot:
    runner: BotRunnerProtocol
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
    ) -> None:
        self.exchange = exchange
        self.symbol = symbol
        self.sessions = sessions
        self.book = book
        self.health = health
        self.rules = rules or default_product_rules(symbol)
        self.sync_interval_s = sync_interval_s
        self.reconcile_interval_s = reconcile_interval_s
        self._bots: dict[uuid.UUID, _ManagedBot] = {}
        self._lock = asyncio.Lock()

    @property
    def active_bot_ids(self) -> tuple[uuid.UUID, ...]:
        return tuple(self._bots)

    async def sync_once(self) -> None:
        settings = get_settings()
        keyring = KeyRing.from_settings(settings)

        async with self._lock, self.sessions() as db:
            running = list(
                (
                    await db.execute(
                        select(Bot).where(
                            Bot.symbol == self.symbol,
                            Bot.status == BotStatus.RUNNING,
                            Bot.active_config_id.is_not(None),
                        )
                    )
                ).scalars()
            )
            desired = {b.id: b for b in running}
            for gone_id in list(self._bots):
                if gone_id not in desired:
                    old_bot = self._bots.pop(gone_id)
                    await old_bot.shutdown()
                    log.info("bot_unloaded", bot_id=str(gone_id))

            now = datetime.now(UTC)
            for bot_id, bot in desired.items():
                if bot_id in self._bots:
                    continue
                try:
                    warmup = await store.load_candles(
                        db,
                        self.exchange,
                        self.symbol,
                        "1m",
                        now - timedelta(hours=12),
                        now,
                    )
                    managed = await self._start_bot(
                        db,
                        bot=bot,
                        warmup=warmup,
                        keyring=keyring,
                        live_enabled=settings.live_trading_enabled,
                    )
                    if managed is not None:
                        self._bots[bot_id] = managed
                        log.info(
                            "bot_recovered",
                            bot_id=str(bot_id),
                            mode=bot.mode.value,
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
            )
            await runner.recover(db, warmup_candles=warmup)
            return _ManagedBot(runner=runner)

        if bot.exchange_account_id is None:
            log.error("bot_missing_exchange_account", bot_id=str(bot.id), mode=bot.mode.value)
            return None

        acct, api_key, api_secret = await decrypt_account_credentials(
            db, keyring, account_id=bot.exchange_account_id, user_id=bot.user_id
        )
        signer = load_signer(api_key, api_secret)
        del api_key, api_secret
        fees = FeeModel.from_fee_tier(acct.fee_tier)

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
            )
            await s_runner.recover(db, warmup_candles=warmup)
            return _ManagedBot(runner=s_runner, closers=[preview_adapter])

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
        )
        await l_runner.recover(db, warmup_candles=warmup)

        user_stream = CoinbaseUserStream(
            signer=signer, product_ids=(to_exchange_symbol(self.symbol),)
        )
        ws_task = asyncio.create_task(
            self._consume_user_ws(l_runner, user_stream),
            name=f"user-ws-{bot.id}",
        )
        recon_task = asyncio.create_task(
            self._periodic_reconcile(l_runner),
            name=f"reconcile-{bot.id}",
        )
        return _ManagedBot(
            runner=l_runner,
            tasks=[ws_task, recon_task],
            closers=[exec_adapter, acct_adapter],
        )

    async def _consume_user_ws(self, runner: LiveBotRunner, stream: CoinbaseUserStream) -> None:
        try:
            async for item in stream.events():
                async with self._lock, self.sessions() as db:
                    await runner.on_user_ws_item(db, item)
        except asyncio.CancelledError:
            stream.stop()
            raise

    async def _periodic_reconcile(self, runner: LiveBotRunner) -> None:
        while True:
            await asyncio.sleep(self.reconcile_interval_s)
            try:
                async with self._lock, self.sessions() as db:
                    await runner.periodic_reconcile(db)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning(
                    "live_periodic_reconcile_failed",
                    bot_id=str(runner.bot_id),
                    error=repr(exc),
                )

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

    async def on_trade(self, ev: TradeEvent) -> None:
        if not self._bots:
            return
        async with self._lock, self.sessions() as db:
            for bid, managed in list(self._bots.items()):
                try:
                    await managed.runner.on_trade(db, ev)
                except Exception as exc:
                    log.error("bot_trade_error", bot_id=str(bid), error=repr(exc))

    async def on_book(self, ts: datetime) -> None:
        if not self._bots:
            return
        async with self._lock, self.sessions() as db:
            for bid, managed in list(self._bots.items()):
                try:
                    await managed.runner.on_book(db, ts)
                except Exception as exc:
                    log.error("bot_book_error", bot_id=str(bid), error=repr(exc))

    async def on_candle(self, candle: Candle) -> None:
        if not self._bots:
            return
        async with self._lock, self.sessions() as db:
            for bid, managed in list(self._bots.items()):
                try:
                    await managed.runner.on_candle(db, candle)
                except Exception as exc:
                    log.error("bot_candle_error", bot_id=str(bid), error=repr(exc))
