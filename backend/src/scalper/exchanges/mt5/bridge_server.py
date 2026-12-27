"""Self-contained FastAPI MetaTrader 5 (MT5) HTTPS + WebSocket Bridge server.

Runs inside the ``mt5-bridge`` container on native Linux Python 3.12 (with TLS on ``:8443``)
and communicates over container-local loopback TCP JSON-RPC (``127.0.0.1:18861``) with the
Windows Python ``MetaTrader5`` C-extension worker running alongside ``terminal64.exe`` under
Wine + Xvfb + noVNC.

Keeping this module dependency-free outside Python stdlib + ``fastapi`` + ``pydantic`` allows:
1. Full ``ruff``, ``mypy``, and ``pytest`` verification against ``Mt5AccountAdapter``,
   ``Mt5ProductCatalog``, ``Mt5ExecutionAdapter``, and ``Mt5MarketData`` via ``ASGITransport``.
2. Direct execution inside the slim ``infra/mt5-bridge`` container without bundling PostgreSQL
   or ML dependencies.
"""

import asyncio
import hmac
import json
import os
import re
import sqlite3
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Protocol

from fastapi import (
    Depends,
    FastAPI,
    HTTPException,
    Query,
    Request,
    WebSocket,
    WebSocketDisconnect,
    status,
)
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

BRIDGE_VERSION = "0.9.0"
_SYMBOL_RE = re.compile(r"^[A-Za-z0-9._#\-]{2,24}$")
_CLIENT_ID_RE = re.compile(r"^[A-Za-z0-9_:\-]{4,64}$")
_VALID_TIMEFRAMES = frozenset({"M1", "M3", "M5", "M15", "M30", "H1", "H4", "D1"})


class BridgeBackendError(Exception):
    """Raised when the Wine MT5 IPC worker reports a terminal or brokerage error."""

    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


class Mt5IpcBackend(Protocol):
    """Protocol bridging native Linux FastAPI handlers to the Wine ``MetaTrader5`` worker."""

    async def get_session(self) -> dict[str, Any]: ...

    async def get_positions(self) -> list[dict[str, Any]]: ...

    async def get_symbol_info(self, symbol: str) -> dict[str, Any]: ...

    async def get_symbol_tick(self, symbol: str) -> dict[str, Any]: ...

    async def get_candles(
        self, symbol: str, *, timeframe: str, start: str, end: str, limit: int
    ) -> list[dict[str, Any]]: ...

    async def place_order(self, payload: dict[str, Any]) -> dict[str, Any]: ...

    async def get_order(self, ticket: str) -> dict[str, Any] | None: ...

    async def cancel_order(self, ticket: str) -> dict[str, Any]: ...


OpenConnFn = Callable[[str, int], Awaitable[tuple[asyncio.StreamReader, asyncio.StreamWriter]]]


class TcpWineIpcBackend:
    """Async JSON-line TCP client talking to ``wine_mt5_worker.py`` on ``127.0.0.1:18861``."""

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 18861,
        *,
        timeout_s: float = 8.0,
        open_conn: OpenConnFn = asyncio.open_connection,
    ) -> None:
        self.host = host
        self.port = port
        self.timeout_s = timeout_s
        self._open_conn = open_conn

    async def _call(self, method: str, params: dict[str, Any] | None = None) -> Any:
        req_line = json.dumps({"method": method, "params": params or {}}) + "\n"
        try:
            reader, writer = await asyncio.wait_for(
                self._open_conn(self.host, self.port),
                timeout=min(3.0, self.timeout_s),
            )
        except (OSError, TimeoutError) as exc:
            raise BridgeBackendError(
                503,
                "ipc_unreachable",
                f"Wine MT5 IPC worker is starting or unreachable ({type(exc).__name__}).",
            ) from None

        try:
            writer.write(req_line.encode("utf-8"))
            await asyncio.wait_for(writer.drain(), timeout=self.timeout_s)

            # Accumulate TCP chunks until newline or worker EOF (up to 16 MiB) so multi-day
            # 1m/5m candle payloads (>128 KiB) neither hit readline()'s 64 KiB cap nor truncate
            # at a single socket recv buffer.
            async def _read_full_response() -> bytes:
                buf = bytearray()
                max_bytes = 16 * 1024 * 1024
                while len(buf) < max_bytes:
                    chunk = await reader.read(65536)
                    if not chunk:
                        break
                    buf.extend(chunk)
                    if b"\n" in chunk:
                        break
                return bytes(buf)

            raw_resp = await asyncio.wait_for(
                _read_full_response(),
                timeout=self.timeout_s,
            )
        except (OSError, TimeoutError, ValueError) as exc:
            raise BridgeBackendError(
                503,
                "ipc_timeout",
                f"Timed out awaiting Wine MT5 IPC worker ({type(exc).__name__}).",
            ) from None
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass

        if not raw_resp:
            raise BridgeBackendError(503, "ipc_eof", "Empty response from Wine MT5 IPC worker.")
        try:
            decoded = json.loads(raw_resp.decode("utf-8"))
        except ValueError as exc:
            raise BridgeBackendError(502, "ipc_malformed", f"Invalid IPC JSON: {exc}") from None

        if not decoded.get("ok", False):
            err = decoded.get("error") or {}
            sc = int(err.get("status_code") or 400)
            code = str(err.get("code") or "mt5_error")
            msg = str(err.get("message") or "MT5 terminal rejected request")
            raise BridgeBackendError(sc, code, msg)
        return decoded.get("result")

    async def get_session(self) -> dict[str, Any]:
        res = await self._call("get_session")
        return dict(res) if isinstance(res, dict) else {}

    async def get_positions(self) -> list[dict[str, Any]]:
        res = await self._call("get_positions")
        return list(res) if isinstance(res, list) else []

    async def get_symbol_info(self, symbol: str) -> dict[str, Any]:
        res = await self._call("get_symbol_info", {"symbol": symbol})
        return dict(res) if isinstance(res, dict) else {}

    async def get_symbol_tick(self, symbol: str) -> dict[str, Any]:
        res = await self._call("get_symbol_tick", {"symbol": symbol})
        return dict(res) if isinstance(res, dict) else {}

    async def get_candles(
        self, symbol: str, *, timeframe: str, start: str, end: str, limit: int
    ) -> list[dict[str, Any]]:
        res = await self._call(
            "get_candles",
            {
                "symbol": symbol,
                "timeframe": timeframe,
                "start": start,
                "end": end,
                "limit": limit,
            },
        )
        return list(res) if isinstance(res, list) else []

    async def place_order(self, payload: dict[str, Any]) -> dict[str, Any]:
        res = await self._call("place_order", payload)
        return dict(res) if isinstance(res, dict) else {}

    async def get_order(self, ticket: str) -> dict[str, Any] | None:
        res = await self._call("get_order", {"ticket": ticket})
        return dict(res) if isinstance(res, dict) else None

    async def cancel_order(self, ticket: str) -> dict[str, Any]:
        res = await self._call("cancel_order", {"ticket": ticket})
        return dict(res) if isinstance(res, dict) else {}


@dataclass(frozen=True, slots=True)
class RecordedBridgeOrder:
    client_order_id: str
    account_login: str
    ticket: str
    symbol: str
    side: str
    order_type: str
    volume: str
    price: str | None
    created_at: str


class SqliteOrderIdempotencyStore:
    """Persistent ``client_order_id <-> MT5 ticket`` ledger preventing duplicate order sends."""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self._db_path = str(db_path)
        if self._db_path != ":memory:":
            Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self._db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS bridge_orders (
                client_order_id TEXT PRIMARY KEY,
                account_login TEXT NOT NULL,
                ticket TEXT NOT NULL,
                symbol TEXT NOT NULL,
                side TEXT NOT NULL,
                order_type TEXT NOT NULL,
                volume TEXT NOT NULL,
                price TEXT,
                created_at TEXT NOT NULL
            )
            """
        )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS ix_bridge_orders_ticket ON bridge_orders(ticket)"
        )
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def get_by_client_id(self, client_order_id: str) -> RecordedBridgeOrder | None:
        row = self._conn.execute(
            "SELECT * FROM bridge_orders WHERE client_order_id = ?",
            (client_order_id,),
        ).fetchone()
        return self._to_record(row) if row is not None else None

    def get_by_ticket(self, ticket: str) -> RecordedBridgeOrder | None:
        row = self._conn.execute(
            "SELECT * FROM bridge_orders WHERE ticket = ?",
            (ticket,),
        ).fetchone()
        return self._to_record(row) if row is not None else None

    def record(self, rec: RecordedBridgeOrder) -> None:
        self._conn.execute(
            """
            INSERT INTO bridge_orders (
                client_order_id, account_login, ticket, symbol, side,
                order_type, volume, price, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                rec.client_order_id,
                rec.account_login,
                rec.ticket,
                rec.symbol,
                rec.side,
                rec.order_type,
                rec.volume,
                rec.price,
                rec.created_at,
            ),
        )
        self._conn.commit()

    @staticmethod
    def _to_record(row: sqlite3.Row) -> RecordedBridgeOrder:
        return RecordedBridgeOrder(
            client_order_id=str(row["client_order_id"]),
            account_login=str(row["account_login"]),
            ticket=str(row["ticket"]),
            symbol=str(row["symbol"]),
            side=str(row["side"]),
            order_type=str(row["order_type"]),
            volume=str(row["volume"]),
            price=str(row["price"]) if row["price"] is not None else None,
            created_at=str(row["created_at"]),
        )


class BridgeOrderIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    symbol: str = Field(min_length=2, max_length=24)
    volume: str = Field(min_length=1, max_length=32)
    side: str = Field(pattern="^(buy|sell)$")
    type: str = Field(pattern="^(market|limit)$")
    price: str | None = Field(default=None, max_length=32)
    time_in_force: str = Field(default="GTC", pattern="^(GTC|IOC|FOK)$")
    client_order_id: str = Field(min_length=4, max_length=64)


def _validate_symbol(symbol: str) -> str:
    clean = symbol.strip().upper()
    if not _SYMBOL_RE.match(clean):
        raise HTTPException(status_code=422, detail="Invalid MT5 symbol format.")
    return clean


def _constant_time_bearer_ok(auth_header: str | None, expected_token: str) -> bool:
    if not auth_header or not expected_token:
        return False
    scheme, _, provided = auth_header.partition(" ")
    if scheme.lower() != "bearer" or not provided:
        return False
    return hmac.compare_digest(provided.strip().encode("utf-8"), expected_token.encode("utf-8"))


def _read_bootstrap_status(path_str: str | None = None) -> dict[str, Any]:
    raw_path = (path_str or os.environ.get("MT5_BOOTSTRAP_STATUS_FILE", "")).strip()
    if not raw_path:
        return {}
    p = Path(raw_path)
    if not p.is_file():
        return {}
    try:
        loaded = json.loads(p.read_text(encoding="utf-8"))
        return dict(loaded) if isinstance(loaded, dict) else {}
    except (OSError, ValueError):
        return {}


def create_mt5_bridge_app(
    *,
    bridge_token: str | None = None,
    backend: Mt5IpcBackend | None = None,
    order_store: SqliteOrderIdempotencyStore | None = None,
    novnc_check: Callable[[], bool] | None = None,
    bootstrap_status_file: str | None = None,
    stream_poll_interval_s: float = 0.25,
) -> FastAPI:
    """Create the FastAPI MT5 Bridge application implementing ``/health``, ``/v1/*``, and
    ``WS /v1/stream``."""
    resolved_token = (bridge_token or os.environ.get("MT5_BRIDGE_TOKEN", "")).strip()
    if len(resolved_token) < 16:
        raise RuntimeError(
            "MT5_BRIDGE_TOKEN must be configured with at least 16 high-entropy characters."
        )

    ipc = backend or TcpWineIpcBackend(
        host=os.environ.get("MT5_IPC_HOST", "127.0.0.1"),
        port=int(os.environ.get("MT5_IPC_PORT", "18861")),
    )
    db_path = os.environ.get("MT5_BRIDGE_ORDERS_DB", ":memory:")
    store = order_store or SqliteOrderIdempotencyStore(db_path)
    check_novnc = novnc_check or (lambda: os.environ.get("MT5_NOVNC_READY", "1") == "1")

    app = FastAPI(
        title="Scalper MetaTrader 5 HTTPS Bridge",
        version=BRIDGE_VERSION,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    @app.exception_handler(BridgeBackendError)
    async def _handle_backend_error(_req: Any, exc: BridgeBackendError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"code": exc.code, "message": exc.message},
        )

    def _require_token(request: Request) -> None:
        authorization = request.headers.get("authorization")
        if not _constant_time_bearer_ok(authorization, resolved_token):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or missing MT5 Bridge Bearer token.",
            )

    async def _require_active_account(
        request: Request,
        _auth: Annotated[None, Depends(_require_token)],
    ) -> dict[str, Any]:
        x_mt5_account = request.headers.get("x-mt5-account")
        sess = await ipc.get_session()
        if not sess.get("logged_in") or not sess.get("login"):
            raise BridgeBackendError(
                503,
                "terminal_not_logged_in",
                "No brokerage account is currently logged into the MT5 terminal UI.",
            )
        active_login = str(sess["login"]).strip()
        if x_mt5_account is not None and x_mt5_account.strip():
            requested_login = x_mt5_account.strip()
            if requested_login != active_login:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=(
                        f"MT5 terminal is logged into account {active_login}, "
                        f"not requested X-MT5-Account {requested_login}."
                    ),
                )
        return sess

    @app.get("/health")
    async def health() -> dict[str, Any]:
        boot = _read_bootstrap_status(bootstrap_status_file)
        try:
            sess = await asyncio.wait_for(ipc.get_session(), timeout=1.5)
            return {
                "status": "ok",
                "bridge_version": BRIDGE_VERSION,
                "terminal_running": bool(sess.get("terminal_running", True)),
                "ipc_connected": True,
                "logged_in": bool(sess.get("logged_in", False)),
                "trade_allowed": bool(sess.get("trade_allowed", False)),
                "novnc_ready": bool(check_novnc()),
                "bootstrap_stage": boot.get("stage"),
            }
        except (BridgeBackendError, TimeoutError):
            return {
                "status": "degraded",
                "bridge_version": BRIDGE_VERSION,
                "terminal_running": bool(boot.get("terminal_running", False)),
                "ipc_connected": False,
                "logged_in": False,
                "trade_allowed": False,
                "novnc_ready": bool(check_novnc()),
                "bootstrap_stage": boot.get("stage"),
                "bootstrap_message": boot.get("message"),
            }

    @app.get("/v1/bridge/session", dependencies=[Depends(_require_token)])
    async def bridge_session() -> dict[str, Any]:
        """Authenticated session discovery for the Settings UI 1-click MT5 Link flow."""
        boot = _read_bootstrap_status(bootstrap_status_file)
        try:
            sess = await ipc.get_session()
        except BridgeBackendError as exc:
            boot_msg = str(boot.get("message") or "").strip()
            return {
                "terminal_running": bool(boot.get("terminal_running", False)),
                "ipc_connected": False,
                "logged_in": False,
                "novnc_ready": bool(check_novnc()),
                "error": f"{boot_msg} ({exc.message})" if boot_msg else exc.message,
            }
        server_name = str(sess.get("server") or "")
        trade_mode = str(sess.get("trade_mode") or "").lower()
        is_demo = (
            bool(sess.get("is_demo"))
            or trade_mode == "demo"
            or "demo" in server_name.lower()
            or "trial" in server_name.lower()
        )
        return {
            "terminal_running": bool(sess.get("terminal_running", True)),
            "ipc_connected": True,
            "novnc_ready": bool(check_novnc()),
            "logged_in": bool(sess.get("logged_in", False)),
            "login": str(sess["login"]) if sess.get("login") else None,
            "server": server_name or None,
            "currency": str(sess.get("currency") or "USD") if sess.get("logged_in") else None,
            "balance": str(sess.get("balance")) if sess.get("balance") is not None else None,
            "equity": str(sess.get("equity")) if sess.get("equity") is not None else None,
            "free_margin": (
                str(sess.get("free_margin")) if sess.get("free_margin") is not None else None
            ),
            "leverage": int(sess["leverage"]) if sess.get("leverage") else None,
            "margin_mode": str(sess.get("margin_mode") or "retail_hedging"),
            "trade_allowed": bool(sess.get("trade_allowed", False)),
            "trade_expert": bool(sess.get("trade_expert", False)),
            "investor_mode": bool(sess.get("investor_mode", False)),
            "is_demo": is_demo if sess.get("logged_in") else None,
            "error": None,
        }

    @app.get("/v1/account")
    async def get_account(
        sess: Annotated[dict[str, Any], Depends(_require_active_account)],
    ) -> dict[str, Any]:
        return {
            "connected": bool(sess.get("connected", True)),
            "login": str(sess["login"]),
            "server": str(sess.get("server") or ""),
            "currency": str(sess.get("currency") or "USD"),
            "balance": str(sess.get("balance") or "0"),
            "equity": str(sess.get("equity") or sess.get("balance") or "0"),
            "free_margin": str(sess.get("free_margin") or sess.get("balance") or "0"),
            "leverage": int(sess.get("leverage") or 1),
            "margin_mode": str(sess.get("margin_mode") or "retail_hedging"),
            "trade_allowed": bool(sess.get("trade_allowed", False)),
            "trade_expert": bool(sess.get("trade_expert", True)),
            "investor_mode": bool(sess.get("investor_mode", False)),
            "can_withdraw": False,
            "api_can_transfer": False,
            "commission_bps": str(sess.get("commission_bps") or "0.5"),
            "tier_name": str(sess.get("tier_name") or "mt5_container_bridge"),
        }

    @app.get("/v1/positions")
    async def get_positions(
        _sess: Annotated[dict[str, Any], Depends(_require_active_account)],
    ) -> list[dict[str, Any]]:
        return await ipc.get_positions()

    @app.get("/v1/symbols/{symbol}", dependencies=[Depends(_require_token)])
    async def get_symbol(symbol: str) -> dict[str, Any]:
        clean = _validate_symbol(symbol)
        return await ipc.get_symbol_info(clean)

    @app.get("/v1/symbols/{symbol}/tick", dependencies=[Depends(_require_token)])
    async def get_tick(symbol: str) -> dict[str, Any]:
        clean = _validate_symbol(symbol)
        return await ipc.get_symbol_tick(clean)

    @app.get("/v1/symbols/{symbol}/candles", dependencies=[Depends(_require_token)])
    async def get_candles(
        symbol: str,
        timeframe: str = Query(default="M5"),
        start: str = Query(...),
        end: str = Query(...),
        limit: int = Query(default=1500, ge=1, le=5000),
    ) -> dict[str, Any]:
        clean = _validate_symbol(symbol)
        tf = timeframe.strip().upper()
        if tf not in _VALID_TIMEFRAMES:
            raise HTTPException(status_code=422, detail=f"Unsupported MT5 timeframe {timeframe!r}")
        bars = await ipc.get_candles(clean, timeframe=tf, start=start, end=end, limit=limit)
        return {"symbol": clean, "timeframe": tf, "candles": bars}

    @app.post("/v1/orders")
    async def submit_order(
        body: BridgeOrderIn,
        sess: Annotated[dict[str, Any], Depends(_require_active_account)],
    ) -> dict[str, Any]:
        clean_sym = _validate_symbol(body.symbol)
        if not _CLIENT_ID_RE.match(body.client_order_id):
            raise HTTPException(status_code=422, detail="Invalid client_order_id format.")
        if (
            not sess.get("trade_allowed")
            or not sess.get("trade_expert")
            or sess.get("investor_mode")
        ):
            raise BridgeBackendError(
                400,
                "algo_trading_disabled",
                "Algo Trading is disabled in the MT5 terminal toolbar or account is investor-only.",
            )

        existing = store.get_by_client_id(body.client_order_id)
        if existing is not None:
            raise BridgeBackendError(
                409,
                "duplicate_client_order_id",
                f"duplicate client_order_id {body.client_order_id} already exists",
            )

        placed = await ipc.place_order(
            {
                "symbol": clean_sym,
                "volume": body.volume,
                "side": body.side,
                "type": body.type,
                "price": body.price,
                "time_in_force": body.time_in_force,
                "client_order_id": body.client_order_id,
            }
        )
        ticket = str(placed.get("ticket") or placed.get("order_id") or "").strip()
        if not ticket:
            raise BridgeBackendError(
                502, "missing_ticket", "MT5 terminal returned no order ticket."
            )

        now_iso = datetime.now(UTC).isoformat().replace("+00:00", "Z")
        store.record(
            RecordedBridgeOrder(
                client_order_id=body.client_order_id,
                account_login=str(sess["login"]),
                ticket=ticket,
                symbol=clean_sym,
                side=body.side,
                order_type=body.type,
                volume=body.volume,
                price=body.price,
                created_at=now_iso,
            )
        )
        return {
            "ticket": ticket,
            "order_id": ticket,
            "client_order_id": body.client_order_id,
            "status": str(placed.get("status") or "accepted"),
            "submitted_at": now_iso,
        }

    @app.get("/v1/orders/by-client-id")
    async def get_order_by_client_id(
        _sess: Annotated[dict[str, Any], Depends(_require_active_account)],
        client_order_id: Annotated[str, Query(min_length=4, max_length=64)],
    ) -> dict[str, Any]:
        rec = store.get_by_client_id(client_order_id)
        if rec is None:
            raise BridgeBackendError(404, "order_not_found", "Unknown client_order_id.")
        found = await ipc.get_order(rec.ticket)
        if found is None:
            raise BridgeBackendError(404, "order_not_found", "Order ticket not found in MT5.")
        return {
            **found,
            "ticket": rec.ticket,
            "client_order_id": rec.client_order_id,
            "type": str(found.get("type") or rec.order_type),
        }

    @app.get("/v1/orders/{ticket}")
    async def get_order_by_ticket(
        ticket: str,
        _sess: Annotated[dict[str, Any], Depends(_require_active_account)],
    ) -> dict[str, Any]:
        clean_ticket = ticket.strip()
        if not clean_ticket.isalnum():
            raise HTTPException(status_code=422, detail="Invalid ticket identifier.")
        found = await ipc.get_order(clean_ticket)
        if found is None:
            raise BridgeBackendError(404, "order_not_found", "Order ticket not found in MT5.")
        rec = store.get_by_ticket(clean_ticket)
        return {
            **found,
            "ticket": clean_ticket,
            "client_order_id": rec.client_order_id if rec else found.get("client_order_id"),
        }

    @app.delete("/v1/orders/{ticket}")
    async def cancel_order(
        ticket: str,
        _sess: Annotated[dict[str, Any], Depends(_require_active_account)],
    ) -> dict[str, Any]:
        clean_ticket = ticket.strip()
        if not clean_ticket.isalnum():
            raise HTTPException(status_code=422, detail="Invalid ticket identifier.")
        return await ipc.cancel_order(clean_ticket)

    @app.websocket("/v1/stream")
    async def stream_ticks(ws: WebSocket) -> None:
        await ws.accept()
        try:
            auth_raw = await asyncio.wait_for(ws.receive_text(), timeout=10.0)
            auth_msg = json.loads(auth_raw)
            token = str(auth_msg.get("token") or "")
            req_acct = str(auth_msg.get("account") or "").strip()
            if auth_msg.get("action") != "auth" or not hmac.compare_digest(
                token.encode("utf-8"), resolved_token.encode("utf-8")
            ):
                await ws.send_json({"type": "error", "message": "unauthorized"})
                await ws.close(code=1008)
                return

            sess = await ipc.get_session()
            active_login = str(sess.get("login") or "").strip()
            if not sess.get("logged_in") or (req_acct and req_acct != active_login):
                await ws.send_json({"type": "error", "message": "account_mismatch_or_logged_out"})
                await ws.close(code=1008)
                return

            sub_raw = await asyncio.wait_for(ws.receive_text(), timeout=10.0)
            sub_msg = json.loads(sub_raw)
            raw_syms = sub_msg.get("symbols") if sub_msg.get("action") == "subscribe" else None
            if not isinstance(raw_syms, list) or not raw_syms:
                await ws.send_json({"type": "error", "message": "invalid_subscription"})
                await ws.close(code=1003)
                return

            symbols = [_validate_symbol(str(s)) for s in raw_syms[:20]]
            await ws.send_json({"type": "subscribed", "symbols": symbols})

            last_quotes: dict[str, tuple[str, str]] = {}
            ticks_sent_in_window = 0
            heartbeat_seq = 0
            window_steps = max(1, int(10.0 / max(0.05, stream_poll_interval_s)))
            while True:
                sent_any = False
                now_iso = datetime.now(UTC).isoformat().replace("+00:00", "Z")
                for sym in symbols:
                    try:
                        t = await ipc.get_symbol_tick(sym)
                    except BridgeBackendError:
                        continue
                    bid = str(t.get("bid") or "0")
                    ask = str(t.get("ask") or "0")
                    pair = (bid, ask)
                    changed = pair != last_quotes.get(sym)
                    if changed or ticks_sent_in_window == 0:
                        last_quotes[sym] = pair
                        tick_ts = str(t.get("ts") or now_iso) if changed else now_iso
                        await ws.send_json(
                            {
                                "type": "tick",
                                "symbol": sym,
                                "bid": bid,
                                "ask": ask,
                                "last": str(t.get("last") or bid),
                                "volume": str(t.get("volume") or "1"),
                                "ts": tick_ts,
                            }
                        )
                        sent_any = True
                if ticks_sent_in_window == 0 and not sent_any:
                    heartbeat_seq += 1
                    await ws.send_json(
                        {
                            "type": "heartbeat",
                            "seq": heartbeat_seq,
                            "ts": now_iso,
                        }
                    )
                ticks_sent_in_window = (ticks_sent_in_window + 1) % window_steps
                await asyncio.sleep(stream_poll_interval_s)
        except (TimeoutError, ValueError, BridgeBackendError, WebSocketDisconnect):
            try:
                await ws.close()
            except Exception:  # noqa: S110
                pass

    return app
