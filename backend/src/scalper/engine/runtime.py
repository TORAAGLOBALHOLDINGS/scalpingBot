"""Engine runtime (Phase 4: market data only; strategy/risk/execution join later).

Run with ``python -m scalper.engine``. Exits non-zero on an unrecoverable task crash so the
container orchestrator restarts it; transient exchange/network problems are handled
inside the stream (reconnect with backoff) and never crash the process.
"""

from __future__ import annotations

import asyncio
import signal
from datetime import UTC, datetime, timedelta

from prometheus_client import start_http_server

from scalper.core.config import Settings, get_settings
from scalper.core.db import dispose_engine, get_sessionmaker
from scalper.core.logging import configure_logging, get_logger
from scalper.core.redis import close_redis, get_redis
from scalper.domain.enums import ExchangeEnvironment
from scalper.engine.lease import RedisLeaseStore, SymbolLeaseManager
from scalper.exchanges.base import MarketDataAdapter, ProductRules
from scalper.exchanges.mt5.client import resolve_managed_mt5_credentials
from scalper.exchanges.registry import get_spec
from scalper.exchanges.rules import default_product_rules
from scalper.instruments.registry import get_instrument_registry
from scalper.marketdata.backfill import Backfiller
from scalper.marketdata.publisher import RedisPublisher
from scalper.marketdata.service import MarketDataConfig, MarketDataService
from scalper.marketdata.writer import BatchWriter
from scalper.paper.supervisor import BotSupervisor

log = get_logger("engine")

ENGINE_HEARTBEAT_KEY = "engine:heartbeat"


async def _engine_heartbeat(stop: asyncio.Event) -> None:
    redis = get_redis()
    while not stop.is_set():
        try:
            await redis.set(ENGINE_HEARTBEAT_KEY, datetime.now(UTC).isoformat(), ex=15)
        except Exception as exc:
            log.debug("engine_heartbeat_failed", error=type(exc).__name__)
        try:
            await asyncio.wait_for(stop.wait(), timeout=5)
        except TimeoutError:
            pass


async def run_engine(settings: Settings, stop: asyncio.Event) -> None:
    spec = get_spec(settings.md_exchange)
    sessions = get_sessionmaker()
    publisher = RedisPublisher(get_redis())
    cfg = MarketDataConfig(
        book_snapshot_interval=settings.md_book_snapshot_interval_s,
        verify_interval=settings.md_verify_interval_s,
    )
    inst_registry = get_instrument_registry()
    lease_mgr = SymbolLeaseManager(
        RedisLeaseStore(get_redis()),
        ttl_ms=settings.engine_lease_ttl_ms,
        fail_open_on_error=not settings.engine_require_lease,
    )

    venue_targets: list[tuple[str, list[str]]] = [(spec.id, list(settings.md_symbols))]
    if spec.id != "mt5" and resolve_managed_mt5_credentials() is not None:
        venue_targets.append(("mt5", ["XAU/USD"]))
        log.info("engine_auxiliary_mt5_enabled", symbols=["XAU/USD"])

    adapters: list[MarketDataAdapter] = []
    writers: list[BatchWriter] = []
    backfill_pairs: list[tuple[Backfiller, str]] = []
    services: list[MarketDataService] = []
    supervisors: list[BotSupervisor] = []

    for venue_id, venue_symbols in venue_targets:
        v_spec = get_spec(venue_id)
        v_adapter = v_spec.market_data()
        adapters.append(v_adapter)
        v_backfiller = Backfiller(v_adapter, sessions, v_spec.id)
        v_writer = BatchWriter(sessions, v_spec.id)
        writers.append(v_writer)

        v_env = (
            ExchangeEnvironment.SANDBOX
            if venue_id == "mt5" and not settings.is_production
            else ExchangeEnvironment.PRODUCTION
        )
        v_catalog = v_spec.product_catalog(v_env)
        v_rules: dict[str, ProductRules] = {}
        try:
            for symbol in venue_symbols:
                try:
                    fetched_rules = await v_catalog.fetch_product_rules(symbol)
                    inst_registry.update_from_product_rules(v_spec.id, fetched_rules)
                    v_rules[symbol] = fetched_rules
                except Exception as exc:
                    log.warning(
                        "engine_product_rules_fallback",
                        exchange=v_spec.id,
                        symbol=symbol,
                        error=repr(exc),
                    )
                    v_rules[symbol] = default_product_rules(symbol, exchange=v_spec.id)
        finally:
            await v_catalog.close()

        for symbol in venue_symbols:
            backfill_pairs.append((v_backfiller, symbol))
            svc = MarketDataService(
                symbol,
                v_spec.id,
                v_adapter.stream([symbol]),
                v_writer,
                publisher,
                v_backfiller,
                cfg,
            )
            sup = BotSupervisor(
                exchange=v_spec.id,
                symbol=symbol,
                sessions=sessions,
                book=svc.book,
                health=svc.health,
                rules=v_rules[symbol],
                lease_manager=lease_mgr,
            )
            svc.listener = sup
            services.append(svc)
            supervisors.append(sup)

    async def _startup_backfill() -> None:
        if not settings.md_startup_backfill_hours:
            return
        for bf, symbol in backfill_pairs:
            if stop.is_set():
                break
            try:
                n = await bf.detect_and_repair(
                    symbol, timedelta(hours=settings.md_startup_backfill_hours)
                )
                log.info(
                    "md_startup_backfill_done",
                    exchange=bf.exchange,
                    symbol=symbol,
                    ranges=n,
                )
            except Exception as exc:  # do not block live ingestion on backfill problems
                log.error(
                    "md_startup_backfill_failed",
                    exchange=bf.exchange,
                    symbol=symbol,
                    error=repr(exc),
                )

    backfill_task = asyncio.create_task(_startup_backfill(), name="md-startup-backfill")
    tasks = [
        *[asyncio.create_task(w.run(stop), name=f"md-writer-{w.exchange}") for w in writers],
        asyncio.create_task(_engine_heartbeat(stop), name="engine-heartbeat"),
        *[asyncio.create_task(s.run(stop), name=f"md-{s.exchange}-{s.product}") for s in services],
        *[
            asyncio.create_task(sup.run(stop), name=f"paper-sup-{sup.exchange}-{sup.symbol}")
            for sup in supervisors
        ],
    ]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_EXCEPTION)
        for t in done:
            if t.exception() is not None:
                raise t.exception()  # type: ignore[misc]
    finally:
        stop.set()
        backfill_task.cancel()
        await asyncio.gather(*tasks, backfill_task, return_exceptions=True)
        for v_adapter in adapters:
            await v_adapter.close()


async def main() -> int:
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_json)
    start_http_server(settings.engine_metrics_port)
    log.info(
        "engine_starting",
        env=settings.app_env.value,
        symbols=settings.md_symbols,
        exchange=settings.md_exchange,
        live_trading_enabled=settings.live_trading_enabled,
    )
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    code = 0
    try:
        await run_engine(settings, stop)
    except Exception as exc:
        log.error("engine_crashed", error=repr(exc))
        code = 1
    finally:
        await close_redis()
        await dispose_engine()
        log.info("engine_stopped", exit_code=code)
    return code
