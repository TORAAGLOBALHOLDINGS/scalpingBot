"""Unit & contract tests for the containerized MetaTrader 5 HTTPS/WSS Bridge server
(``scalper.exchanges.mt5.bridge_server``), ``TcpWineIpcBackend``, SQLite ``client_order_id``
idempotency store, custom CA ``build_mt5_ssl_context``, and end-to-end interoperability with
``Mt5AccountAdapter``, ``Mt5ProductCatalog``, ``Mt5ExecutionAdapter``, and ``Mt5MarketData``.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from scalper.domain.enums import (
    ExchangeEnvironment,
    OrderState,
    OrderType,
    Side,
    TimeInForce,
)
from scalper.exchanges.base import ExchangeAuthError, ExchangeOrderRequest, ExchangeRejected
from scalper.exchanges.mt5.adapter import Mt5AccountAdapter, Mt5ProductCatalog
from scalper.exchanges.mt5.bridge_server import (
    BridgeBackendError,
    SqliteOrderIdempotencyStore,
    TcpWineIpcBackend,
    create_mt5_bridge_app,
)
from scalper.exchanges.mt5.client import build_mt5_ssl_context, load_mt5_credentials
from scalper.exchanges.mt5.execution import Mt5ExecutionAdapter
from scalper.exchanges.mt5.market_data import Mt5MarketData

TEST_TOKEN = "test_mt5_bridge_token_alpha_0001"


class FakeWineIpcBackend:
    """Deterministic in-memory stand-in for ``wine_mt5_worker.py``."""

    def __init__(self) -> None:
        self.logged_in = True
        self.login = "50192834"
        self.server = "MetaQuotes-Demo"
        self.trade_allowed = True
        self.trade_expert = True
        self.investor_mode = False
        self.balance = "10000.00"
        self.free_margin = "9850.00"
        self.next_ticket = 900100
        self.orders: dict[str, dict[str, Any]] = {}

    async def get_session(self) -> dict[str, Any]:
        if not self.logged_in:
            return {"terminal_running": True, "logged_in": False, "trade_allowed": False}
        return {
            "terminal_running": True,
            "connected": True,
            "logged_in": True,
            "login": self.login,
            "server": self.server,
            "currency": "USD",
            "balance": self.balance,
            "equity": self.balance,
            "free_margin": self.free_margin,
            "leverage": 100,
            "trade_mode": "demo",
            "is_demo": True,
            "margin_mode": "retail_hedging",
            "trade_allowed": self.trade_allowed,
            "trade_expert": self.trade_expert,
            "investor_mode": self.investor_mode,
        }

    async def get_positions(self) -> list[dict[str, Any]]:
        return [
            {
                "ticket": "77001",
                "symbol": "XAUUSD.m",
                "side": "buy",
                "volume": "0.15",
                "price_open": "2648.50",
                "price_current": "2652.10",
                "profit": "54.00",
                "comment": "gold_runner",
            }
        ]

    async def get_symbol_info(self, symbol: str) -> dict[str, Any]:
        return {
            "symbol": symbol,
            "broker_symbol": f"{symbol}.m",
            "tradable": True,
            "volume_step": "0.01",
            "volume_min": "0.01",
            "volume_max": "100",
            "tick_size": "0.01",
            "digits": 2,
            "contract_size": "100",
        }

    async def get_symbol_tick(self, symbol: str) -> dict[str, Any]:
        return {
            "symbol": symbol,
            "bid": "2651.90",
            "ask": "2652.10",
            "last": "2652.00",
            "volume": "12",
            "ts": "2026-12-22T20:00:00Z",
        }

    async def get_candles(
        self, symbol: str, *, timeframe: str, start: str, end: str, limit: int
    ) -> list[dict[str, Any]]:
        base = datetime(2026, 12, 22, 19, 0, tzinfo=UTC)
        out: list[dict[str, Any]] = []
        for idx in range(min(5, limit)):
            t = (base + timedelta(minutes=5 * idx)).isoformat().replace("+00:00", "Z")
            out.append(
                {
                    "t": t,
                    "o": f"{2650.00 + idx:.2f}",
                    "h": f"{2651.50 + idx:.2f}",
                    "l": f"{2649.50 + idx:.2f}",
                    "c": f"{2650.80 + idx:.2f}",
                    "v": "140",
                }
            )
        return out

    async def place_order(self, payload: dict[str, Any]) -> dict[str, Any]:
        self.next_ticket += 1
        t_str = str(self.next_ticket)
        is_mkt = payload["type"] == "market"
        self.orders[t_str] = {
            "ticket": t_str,
            "status": "filled" if is_mkt else "accepted",
            "type": payload["type"],
            "filled_volume": payload["volume"] if is_mkt else "0",
            "avg_fill_price": "2652.10" if is_mkt else None,
            "commission": "0.13",
            "comment": payload["client_order_id"],
            "updated_at": "2026-12-22T20:00:02Z",
        }
        return {"ticket": t_str, "status": "accepted"}

    async def get_order(self, ticket: str) -> dict[str, Any] | None:
        return self.orders.get(ticket)

    async def cancel_order(self, ticket: str) -> dict[str, Any]:
        if ticket not in self.orders:
            raise BridgeBackendError(404, "not_found", "Unknown ticket")
        self.orders[ticket]["status"] = "canceled"
        return {"ticket": ticket, "status": "canceled"}


async def test_mt5_bridge_server_end_to_end_with_scalper_adapters(tmp_path: Path) -> None:
    fake_ipc = FakeWineIpcBackend()
    order_store = SqliteOrderIdempotencyStore(tmp_path / "orders.db")
    app = create_mt5_bridge_app(
        bridge_token=TEST_TOKEN,
        backend=fake_ipc,
        order_store=order_store,
        stream_poll_interval_s=0.05,
    )
    transport = httpx.ASGITransport(app=app)
    creds = load_mt5_credentials(f"https://mt5-bridge:8443|{fake_ipc.login}", TEST_TOKEN)

    # 1. Bad token and mismatched X-MT5-Account must be rejected
    bad_tok_acct = Mt5AccountAdapter(
        ExchangeEnvironment.SANDBOX,
        load_mt5_credentials(
            f"https://mt5-bridge:8443|{fake_ipc.login}",
            "wrong_mt5_bridge_token_value_9999",
        ),
        transport=transport,
    )
    with pytest.raises(ExchangeAuthError):
        await bad_tok_acct.fetch_key_permissions()
    await bad_tok_acct.close()

    wrong_login_acct = Mt5AccountAdapter(
        ExchangeEnvironment.SANDBOX,
        load_mt5_credentials("https://mt5-bridge:8443|99999999", TEST_TOKEN),
        transport=transport,
    )
    with pytest.raises(ExchangeAuthError):
        await wrong_login_acct.fetch_key_permissions()
    await wrong_login_acct.close()

    # 2. Account permissions, balances (including broker-suffixed XAUUSD.m -> XAU), & product rules
    acct_adapter = Mt5AccountAdapter(ExchangeEnvironment.SANDBOX, creds, transport=transport)
    perms = await acct_adapter.fetch_key_permissions()
    assert perms.can_view is True
    assert perms.can_trade is True
    assert perms.can_transfer is False
    assert perms.portfolio_id == "50192834"

    bals = {b.asset: b for b in await acct_adapter.fetch_balances()}
    assert bals["USD"].available == Decimal("9850.00")
    assert bals["USD"].hold == Decimal("150.00")
    assert bals["XAU"].available == Decimal("0.15")

    fee_tier = await acct_adapter.fetch_fee_tier()
    assert fee_tier.tier_name == "mt5_container_bridge"
    await acct_adapter.close()

    catalog = Mt5ProductCatalog(ExchangeEnvironment.SANDBOX, creds, transport=transport)
    rules = await catalog.fetch_product_rules("XAU/USD")
    assert rules.symbol == "XAU/USD"
    assert rules.base_increment == Decimal("0.01")
    assert rules.price_increment == Decimal("0.01")
    await catalog.close()

    # 3. Market data quotes & 5m candles
    md = Mt5MarketData(
        environment=ExchangeEnvironment.SANDBOX,
        credentials=creds,
        transport=transport,
    )
    bid, ask, _ = await md.fetch_quote("XAU/USD")
    assert bid == Decimal("2651.90") and ask == Decimal("2652.10")
    bars = await md.fetch_candles(
        "XAU/USD",
        "5m",
        datetime(2026, 12, 22, 18, 55, tzinfo=UTC),
        datetime(2026, 12, 22, 19, 30, tzinfo=UTC),
    )
    assert len(bars) == 5
    assert bars[0].symbol == "XAU/USD"
    await md.close()

    # 4. Order preview, submission, SQLite client_order_id idempotency, fill & cancellation
    exec_adapter = Mt5ExecutionAdapter(
        ExchangeEnvironment.SANDBOX,
        creds,
        rules,
        live_trading_enabled=False,
        transport=transport,
    )
    mkt_req = ExchangeOrderRequest(
        client_order_id="sc_gold_entry_001",
        symbol="XAU/USD",
        side=Side.BUY,
        order_type=OrderType.MARKET,
        quantity=Decimal("0.05"),
        price=Decimal("2652.10"),
        time_in_force=TimeInForce.IOC,
    )
    preview = await exec_adapter.preview_order(mkt_req)
    assert preview.base_size == Decimal("0.05")

    sub = await exec_adapter.submit_order(mkt_req)
    assert sub.state is OrderState.ACCEPTED
    assert sub.fills == ()

    # Duplicate submit with identical client_order_id triggers 409 on Bridge and reconciles cleanly!
    dup_reconciled = await exec_adapter.submit_order(mkt_req)
    assert dup_reconciled.exchange_order_id == sub.exchange_order_id
    assert dup_reconciled.state is OrderState.FILLED
    assert len(dup_reconciled.fills) == 1
    assert dup_reconciled.fills[0].price == Decimal("2652.10")

    # Limit order + cancel lifecycle
    lim_req = ExchangeOrderRequest(
        client_order_id="sc_gold_limit_002",
        symbol="XAU/USD",
        side=Side.BUY,
        order_type=OrderType.LIMIT,
        quantity=Decimal("0.02"),
        price=Decimal("2645.00"),
        time_in_force=TimeInForce.GTC,
    )
    lim_sub = await exec_adapter.submit_order(lim_req)
    canceled = await exec_adapter.cancel_order(
        client_order_id="sc_gold_limit_002",
        exchange_order_id=lim_sub.exchange_order_id,
    )
    assert canceled.state is OrderState.CANCELED

    # Disabling Algo Trading in MT5 toolbar blocks new orders on the bridge
    fake_ipc.trade_allowed = False
    with pytest.raises(ExchangeRejected):
        await exec_adapter.submit_order(
            ExchangeOrderRequest(
                client_order_id="sc_gold_blocked_003",
                symbol="XAU/USD",
                side=Side.BUY,
                order_type=OrderType.MARKET,
                quantity=Decimal("0.01"),
            )
        )
    await exec_adapter.close()
    order_store.close()


def test_mt5_bridge_websocket_stream_auth_and_ticks() -> None:
    fake_ipc = FakeWineIpcBackend()
    app = create_mt5_bridge_app(
        bridge_token=TEST_TOKEN,
        backend=fake_ipc,
        stream_poll_interval_s=0.05,
    )
    with TestClient(app) as tc:
        health = tc.get("/health").json()
        assert health["status"] == "ok"
        assert TEST_TOKEN not in json.dumps(health)

        # Unauthorized WebSocket closes with error frame
        with tc.websocket_connect("/v1/stream") as ws_bad:
            ws_bad.send_json({"action": "auth", "account": "50192834", "token": "bad_token"})
            err_frame = ws_bad.receive_json()
            assert err_frame["type"] == "error"

        # Valid WebSocket auth + subscribe emits subscribed + live tick frame
        with tc.websocket_connect("/v1/stream") as ws_ok:
            ws_ok.send_json({"action": "auth", "account": "50192834", "token": TEST_TOKEN})
            ws_ok.send_json({"action": "subscribe", "symbols": ["XAUUSD"]})
            sub_frame = ws_ok.receive_json()
            assert sub_frame == {"type": "subscribed", "symbols": ["XAUUSD"]}
            tick_frame = ws_ok.receive_json()
            assert tick_frame["type"] == "tick"
            assert tick_frame["symbol"] == "XAUUSD"
            assert tick_frame["bid"] == "2651.90"


async def test_tcp_wine_ipc_backend_and_ssl_context_loader(tmp_path: Path) -> None:
    class _MemWriter:
        def __init__(self, reader: asyncio.StreamReader) -> None:
            self._reader = reader

        def write(self, data: bytes) -> None:
            req = json.loads(data.decode("utf-8"))
            if req["method"] == "get_session":
                resp: dict[str, Any] = {
                    "ok": True,
                    "result": {"terminal_running": True, "logged_in": True, "login": "50192834"},
                }
            elif req["method"] == "get_candles":
                # >150 KiB single-line payload exceeding StreamReader's default 64 KiB readline cap
                resp = {
                    "ok": True,
                    "result": [
                        {
                            "t": f"2026-12-22T{idx // 60:02d}:{idx % 60:02d}:00Z",
                            "o": "3619.200",
                            "h": "3620.500",
                            "l": "3618.900",
                            "c": "3619.850",
                            "v": "420",
                        }
                        for idx in range(1440)
                    ],
                }
            else:
                resp = {
                    "ok": False,
                    "error": {"status_code": 400, "code": "bad_method", "message": "unsupported"},
                }
            self._reader.feed_data((json.dumps(resp) + "\n").encode("utf-8"))
            self._reader.feed_eof()

        async def drain(self) -> None:
            return None

        def close(self) -> None:
            return None

        async def wait_closed(self) -> None:
            return None

    async def _mem_open_conn(_host: str, _port: int) -> tuple[asyncio.StreamReader, Any]:
        reader = asyncio.StreamReader()
        return reader, _MemWriter(reader)

    ipc = TcpWineIpcBackend(host="127.0.0.1", port=18861, timeout_s=3.0, open_conn=_mem_open_conn)
    sess = await ipc.get_session()
    assert sess["login"] == "50192834"
    large_bars = await ipc.get_candles(
        "XAUUSD",
        timeframe="M1",
        start="2026-12-22T00:00:00Z",
        end="2026-12-23T00:00:00Z",
        limit=1500,
    )
    assert len(large_bars) == 1440
    with pytest.raises(BridgeBackendError):
        await ipc.get_positions()

    # Non-existent CA path gracefully falls back to system trust store (True)
    assert build_mt5_ssl_context(str(tmp_path / "missing-ca.pem")) is True


async def test_bridge_session_header_auth_and_bootstrap_status_propagation(tmp_path: Path) -> None:
    class _StartingIpcBackend(FakeWineIpcBackend):
        async def get_session(self) -> dict[str, Any]:
            raise BridgeBackendError(503, "ipc_unreachable", "Wine MT5 IPC worker is starting.")

    status_file = tmp_path / "mt5_bootstrap_status.json"
    status_file.write_text(
        json.dumps(
            {
                "stage": "mt5_install",
                "message": "Downloading and running official MetaTrader 5 installer",
                "terminal_running": False,
            }
        ),
        encoding="utf-8",
    )
    app = create_mt5_bridge_app(
        bridge_token=TEST_TOKEN,
        backend=_StartingIpcBackend(),
        bootstrap_status_file=str(status_file),
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="https://mt5-bridge:8443") as hc:
        unauth = await hc.get("/v1/bridge/session")
        assert unauth.status_code == 401

        ok_resp = await hc.get(
            "/v1/bridge/session",
            headers={"Authorization": f"Bearer {TEST_TOKEN}"},
        )
        assert ok_resp.status_code == 200
        body = ok_resp.json()
        assert body["ipc_connected"] is False
        assert "Downloading and running official MetaTrader 5 installer" in body["error"]

        health_resp = await hc.get("/health")
        assert health_resp.status_code == 200
        assert health_resp.json()["bootstrap_stage"] == "mt5_install"

    # Slow / modal-blocked IPC must NOT block /health beyond 1.5s
    class _SlowIpcBackend(FakeWineIpcBackend):
        async def get_session(self) -> dict[str, Any]:
            await asyncio.sleep(5.0)
            return {}

    slow_app = create_mt5_bridge_app(
        bridge_token=TEST_TOKEN,
        backend=_SlowIpcBackend(),
        bootstrap_status_file=str(status_file),
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=slow_app),
        base_url="https://mt5-bridge:8443",
    ) as slow_hc:
        t0 = asyncio.get_running_loop().time()
        slow_health = await slow_hc.get("/health")
        elapsed = asyncio.get_running_loop().time() - t0
        assert slow_health.status_code == 200
        assert slow_health.json()["status"] == "degraded"
        assert elapsed < 2.5


@pytest.mark.asyncio
async def test_tcp_wine_ipc_backend_reassembles_multi_chunk_large_candle_payload() -> None:
    """Payloads >128 KiB arriving across multiple TCP recv chunks must reassemble without
    JSON truncation."""
    large_bars = [
        {
            "t": f"2026-06-{(i % 28) + 1:02d}T12:{i % 60:02d}:00Z",
            "o": "3450.120",
            "h": "3452.840",
            "l": "3449.510",
            "c": "3451.900",
            "v": "245",
        }
        for i in range(3000)
    ]
    wire = (json.dumps({"ok": True, "result": large_bars}) + "\n").encode("utf-8")
    assert len(wire) > 250_000

    class _ChunkedReader:
        def __init__(self, payload: bytes) -> None:
            self._buf = payload
            self._pos = 0

        async def read(self, n: int = -1) -> bytes:
            # Force 24 KiB partial TCP chunks regardless of requested buffer size
            step = min(24_576, n if n > 0 else 24_576)
            out = self._buf[self._pos : self._pos + step]
            self._pos += len(out)
            return out

    class _DummyWriter:
        def write(self, data: bytes) -> None:
            pass

        async def drain(self) -> None:
            return None

        def close(self) -> None:
            pass

        async def wait_closed(self) -> None:
            return None

    async def _fake_open(host: str, port: int) -> tuple[Any, Any]:
        return _ChunkedReader(wire), _DummyWriter()

    ipc = TcpWineIpcBackend(open_conn=_fake_open)
    candles = await ipc.get_candles(
        "XAUUSD",
        timeframe="M1",
        start="2026-06-01T00:00:00Z",
        end="2026-06-05T00:00:00Z",
        limit=3000,
    )
    assert len(candles) == 3000
    assert candles[0]["c"] == "3451.900"


def test_wine_mt5_worker_uses_margin_mode_not_margin_so_mode_for_hedging_exits() -> None:
    """Brokers like Exness report ``margin_mode == 2`` (retail_hedging) alongside
    ``margin_so_mode == 0`` (percent stop-out); ``wine_mt5_worker`` must read ``margin_mode``
    and attach the oldest exact-volume open BUY ticket on exit SELL deals."""
    import importlib.util
    from pathlib import Path
    from types import SimpleNamespace

    worker_path = (
        Path(__file__).resolve().parents[3] / "infra" / "mt5-bridge" / "wine_mt5_worker.py"
    )
    spec = importlib.util.spec_from_file_location("wine_mt5_worker_test", worker_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    sent_requests: list[dict[str, Any]] = []

    class _FakeMt5:
        ORDER_FILLING_FOK = 0
        ORDER_FILLING_IOC = 1
        ORDER_FILLING_RETURN = 2
        ORDER_TIME_GTC = 0
        TRADE_ACTION_DEAL = 1
        TRADE_ACTION_PENDING = 5
        ORDER_TYPE_BUY = 0
        ORDER_TYPE_SELL = 1
        TRADE_RETCODE_DONE = 10009
        TRADE_RETCODE_DONE_PARTIAL = 10010
        TRADE_RETCODE_PLACED = 10008

        @staticmethod
        def initialize(**_: Any) -> bool:
            return True

        @staticmethod
        def terminal_info() -> Any:
            return SimpleNamespace(connected=True, trade_allowed=True)

        @staticmethod
        def account_info() -> Any:
            return SimpleNamespace(
                login=492088805,
                server="Exness-MT5Trial9",
                currency="USD",
                balance=500.0,
                equity=500.0,
                margin_free=500.0,
                leverage=2000,
                trade_mode=0,
                margin_mode=2,  # ACCOUNT_MARGIN_MODE_RETAIL_HEDGING
                margin_so_mode=0,  # ACCOUNT_STOPOUT_MODE_PERCENT
                trade_allowed=True,
                trade_expert=True,
            )

        @staticmethod
        def symbol_info(sym: str) -> Any:
            if sym == "XAUUSDm":
                return SimpleNamespace(
                    visible=True,
                    digits=2,
                    filling_mode=2,  # IOC
                    trade_mode=4,
                    volume_step=0.01,
                    volume_min=0.01,
                    volume_max=100.0,
                    trade_tick_size=0.01,
                    point=0.01,
                    trade_contract_size=100.0,
                )
            return None

        @staticmethod
        def symbol_info_tick(sym: str) -> Any:
            return SimpleNamespace(
                bid=3647.10, ask=3647.24, last=3647.17, volume=10, time=1700000000
            )

        @staticmethod
        def positions_get(symbol: str | None = None) -> tuple[Any, ...]:
            assert symbol == "XAUUSDm"
            return (
                SimpleNamespace(ticket=1001, symbol="XAUUSDm", type=0, volume=0.05, time_msc=100),
                SimpleNamespace(ticket=1003, symbol="XAUUSDm", type=0, volume=0.01, time_msc=300),
                SimpleNamespace(ticket=1002, symbol="XAUUSDm", type=0, volume=0.01, time_msc=200),
            )

        @staticmethod
        def order_send(req: dict[str, Any]) -> Any:
            sent_requests.append(dict(req))
            return SimpleNamespace(retcode=10009, order=9001, deal=9002, comment="Done")

    mod.mt5 = _FakeMt5()

    sess = mod._dispatch("get_session", {})
    assert sess["margin_mode"] == "retail_hedging"

    res = mod._dispatch(
        "place_order",
        {
            "symbol": "XAUUSD",
            "side": "sell",
            "type": "market",
            "volume": "0.01",
            "time_in_force": "IOC",
            "client_order_id": "exit_vel_001",
        },
    )
    assert res == {"ticket": "9001", "status": "accepted"}
    assert len(sent_requests) == 1
    # Must select ticket 1002 (oldest exact 0.01-lot open BUY position)
    assert sent_requests[0]["position"] == 1002


@pytest.mark.asyncio
async def test_upsert_balance_snapshots_compiles_atomic_pg_on_conflict() -> None:
    """``upsert_balance_snapshots`` must compile an atomic PostgreSQL ``ON CONFLICT DO UPDATE``
    statement, deduplicating repeated asset codes and clamping negative values."""
    import uuid

    from sqlalchemy.dialects import postgresql

    from scalper.exchanges.snapshots import upsert_balance_snapshots

    captured_sql: list[str] = []

    class _RecordingSession:
        async def execute(self, stmt: Any) -> None:
            compiled = str(
                stmt.compile(
                    dialect=postgresql.dialect(),
                    compile_kwargs={"literal_binds": False},
                )
            )
            captured_sql.append(compiled)

    await upsert_balance_snapshots(
        _RecordingSession(),  # type: ignore[arg-type]
        exchange_account_id=uuid.uuid4(),
        fetched_at=datetime(2026, 12, 24, 5, 30, tzinfo=UTC),
        balances=[
            ("usd", Decimal("498.50"), Decimal("1.50")),
            ("USD", Decimal("500.00"), Decimal("-0.10")),
            ("XAU", Decimal("0.01"), Decimal("0")),
        ],
    )
    assert len(captured_sql) == 1
    assert "ON CONFLICT (exchange_account_id, fetched_at, asset) DO UPDATE SET" in captured_sql[0]


def test_parse_mt5_ws_frame_heartbeats_keep_quiet_5m_window_complete() -> None:
    """Periodic ``heartbeat`` frames from ``bridge_server`` must advance ``ClockTick`` across
    quiet minutes so ``CandleBuilder`` forward-fills clean ``WS_FFILL`` 1m bars and ``aggregate``
    emits a complete ``AGG`` 5m bar without ``idle_timeout`` reconnect tainting."""
    from scalper.exchanges.mt5.market_data import parse_mt5_ws_frame
    from scalper.marketdata.candles import CandleBuilder, aggregate
    from scalper.marketdata.models import ClockTick, FeedHealthy, HeartbeatEvent

    allowed = frozenset({"XAUUSD"})
    sub_items = parse_mt5_ws_frame({"type": "subscribed", "symbols": ["XAUUSD"]}, allowed)
    assert len(sub_items) == 1 and isinstance(sub_items[0], FeedHealthy)

    hb_items = parse_mt5_ws_frame(
        {"type": "heartbeat", "seq": 7, "ts": "2026-12-24T18:25:05Z"},
        allowed,
    )
    assert len(hb_items) == 2
    assert isinstance(hb_items[0], HeartbeatEvent) and hb_items[0].counter == 7
    assert isinstance(hb_items[1], ClockTick)
    assert hb_items[1].ts == datetime(2026, 12, 24, 18, 25, 5, tzinfo=UTC)

    # Connect at 18:19:42Z; one tick in 18:20, then 4 quiet minutes kept alive solely by heartbeats
    builder = CandleBuilder("XAU/USD")
    builder.feed_healthy(datetime(2026, 12, 24, 18, 19, 42, tzinfo=UTC))
    tick_items = parse_mt5_ws_frame(
        {
            "type": "tick",
            "symbol": "XAUUSD",
            "bid": "3638.10",
            "ask": "3638.24",
            "last": "3638.17",
            "volume": "2",
            "ts": "2026-12-24T18:20:18Z",
        },
        allowed,
    )
    for ev in tick_items:
        if hasattr(ev, "trade_id"):
            builder.add_trade(ev)  # type: ignore[arg-type]
    bars_1m = builder.advance(hb_items[1].ts)
    bars_1820_1825 = [
        b for b in bars_1m if b.open_time >= datetime(2026, 12, 24, 18, 20, tzinfo=UTC)
    ]
    assert len(bars_1820_1825) == 5
    bar_5m = aggregate(bars_1820_1825, "5m")
    assert bar_5m.complete is True

    # Weekend heartbeat (Saturday 19:00 UTC = 14:00 ET) must keep connection alive via
    # HeartbeatEvent WITHOUT advancing ClockTick / synthesizing phantom weekend candles.
    wknd_hb = parse_mt5_ws_frame(
        {"type": "heartbeat", "seq": 8, "ts": "2026-12-26T19:00:00Z"},
        allowed,
    )
    assert len(wknd_hb) == 1 and isinstance(wknd_hb[0], HeartbeatEvent)
