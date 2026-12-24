"""Windows Python (Wine) IPC worker bridging ``terminal64.exe`` to ``bridge_server.py``.

Executed inside the ``mt5-bridge`` container's Wine prefix via:
    wine python.exe /opt/mt5-bridge/wine_mt5_worker.py

Listens strictly on container-local loopback ``127.0.0.1:18861`` so Wine's Windows socket layer
never terminates external TLS or long-lived WebSockets.
"""

from __future__ import annotations

import json
import os
import socketserver
import threading
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

try:
    import MetaTrader5 as mt5  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover
    mt5 = None

_MT5_LOCK = threading.Lock()
_GOLD_ALIASES = (
    "XAUUSD",
    "XAUUSDm",
    "XAUUSD.m",
    "XAUUSD.raw",
    "XAUUSD.pro",
    "XAUUSD#",
    "GOLD",
)


def _fmt_dec(val: float | Decimal, places: int | None = None) -> str:
    if places is not None:
        return f"{Decimal(str(val)):.{places}f}"
    return format(Decimal(str(val)).normalize(), "f")


def _iso_utc(epoch_s: float) -> str:
    return datetime.fromtimestamp(float(epoch_s), tz=UTC).isoformat().replace("+00:00", "Z")


def _parse_iso(ts_raw: str) -> datetime:
    cleaned = ts_raw.strip().replace("Z", "+00:00")
    dt = datetime.fromisoformat(cleaned)
    return dt.astimezone(UTC) if dt.tzinfo else dt.replace(tzinfo=UTC)


def _ensure_initialized() -> bool:
    if mt5 is None:
        return False
    term_path = os.environ.get("MT5_TERMINAL_PATH", "").strip()
    timeout_ms = int(os.environ.get("MT5_INIT_TIMEOUT_MS", "3000"))
    ok = (
        mt5.initialize(path=term_path, timeout=timeout_ms)
        if term_path
        else mt5.initialize(timeout=timeout_ms)
    )
    return bool(ok)


def _resolve_broker_symbol(canonical_mt5: str) -> str:
    assert mt5 is not None
    candidates = [canonical_mt5]
    if canonical_mt5 == "XAUUSD":
        candidates.extend(s for s in _GOLD_ALIASES if s != "XAUUSD")
    else:
        for suffix in ("m", ".m", ".raw", ".pro", "#"):
            candidates.append(f"{canonical_mt5}{suffix}")

    for cand in candidates:
        info = mt5.symbol_info(cand)
        if info is not None:
            if not info.visible:
                mt5.symbol_select(cand, True)
            return cand
    raise ValueError(f"Symbol {canonical_mt5} is not available on the connected MT5 broker server.")


def _timeframe_const(tf: str) -> int:
    assert mt5 is not None
    mapping = {
        "M1": mt5.TIMEFRAME_M1,
        "M3": mt5.TIMEFRAME_M3,
        "M5": mt5.TIMEFRAME_M5,
        "M15": mt5.TIMEFRAME_M15,
        "M30": mt5.TIMEFRAME_M30,
        "H1": mt5.TIMEFRAME_H1,
        "H4": mt5.TIMEFRAME_H4,
        "D1": mt5.TIMEFRAME_D1,
    }
    if tf not in mapping:
        raise ValueError(f"Unsupported timeframe {tf}")
    return int(mapping[tf])


def _account_margin_mode(acct: Any) -> int:
    """Return MT5 ``ENUM_ACCOUNT_MARGIN_MODE`` (0=netting, 1=exchange, 2=hedging).

    Note: ``acct.margin_mode`` is the margin accounting mode, whereas ``acct.margin_so_mode``
    is the stop-out unit (0=percent, 1=money). Fall back to ``margin_so_mode`` only when a
    stub object omits ``margin_mode``.
    """
    raw = getattr(acct, "margin_mode", None)
    if raw is None:
        raw = getattr(acct, "margin_so_mode", 2)
    return int(raw)


def _dispatch(method: str, params: dict[str, Any]) -> Any:
    if not _ensure_initialized():
        if method == "get_session":
            term_path = os.environ.get("MT5_TERMINAL_PATH", "").strip()
            return {
                "terminal_running": bool(term_path and os.path.exists(term_path)),
                "logged_in": False,
                "trade_allowed": False,
            }
        raise RuntimeError("MetaTrader 5 terminal is not initialized or no account is logged in.")

    term = mt5.terminal_info()
    acct = mt5.account_info()

    if method == "get_session":
        if term is None or acct is None or not getattr(acct, "login", 0):
            return {
                "terminal_running": term is not None,
                "logged_in": False,
                "trade_allowed": False,
            }
        trade_mode_map = {0: "demo", 1: "contest", 2: "real"}
        margin_mode_map = {0: "retail_netting", 1: "exchange", 2: "retail_hedging"}
        t_mode = trade_mode_map.get(int(getattr(acct, "trade_mode", 0)), "demo")
        term_algo = bool(getattr(term, "trade_allowed", False))
        acct_trade = bool(getattr(acct, "trade_allowed", False))
        acct_expert = bool(getattr(acct, "trade_expert", True))
        return {
            "terminal_running": True,
            "connected": bool(getattr(term, "connected", True)),
            "logged_in": True,
            "login": str(acct.login),
            "server": str(getattr(acct, "server", "")),
            "currency": str(getattr(acct, "currency", "USD")),
            "balance": _fmt_dec(acct.balance, 2),
            "equity": _fmt_dec(acct.equity, 2),
            "free_margin": _fmt_dec(acct.margin_free, 2),
            "leverage": int(getattr(acct, "leverage", 1) or 1),
            "trade_mode": t_mode,
            "is_demo": t_mode != "real",
            "margin_mode": margin_mode_map.get(_account_margin_mode(acct), "retail_hedging"),
            "trade_allowed": term_algo and acct_trade,
            "trade_expert": acct_expert,
            "investor_mode": not acct_trade,
        }

    if acct is None or not getattr(acct, "login", 0):
        raise RuntimeError("No MT5 brokerage account is logged in.")

    if method == "get_positions":
        rows = mt5.positions_get() or ()
        return [
            {
                "ticket": str(p.ticket),
                "symbol": str(p.symbol),
                "side": "buy" if int(p.type) == 0 else "sell",
                "volume": _fmt_dec(p.volume),
                "price_open": _fmt_dec(p.price_open),
                "price_current": _fmt_dec(p.price_current),
                "profit": _fmt_dec(p.profit, 2),
                "comment": str(getattr(p, "comment", "")),
            }
            for p in rows
        ]

    if method == "get_symbol_info":
        req_sym = str(params["symbol"])
        brk_sym = _resolve_broker_symbol(req_sym)
        info = mt5.symbol_info(brk_sym)
        if info is None:
            raise ValueError(f"Unable to read symbol_info for {brk_sym}")
        return {
            "symbol": req_sym,
            "broker_symbol": brk_sym,
            "tradable": int(getattr(info, "trade_mode", 4)) != 0,
            "volume_step": _fmt_dec(info.volume_step),
            "volume_min": _fmt_dec(info.volume_min),
            "volume_max": _fmt_dec(info.volume_max),
            "tick_size": _fmt_dec(info.trade_tick_size or info.point),
            "digits": int(info.digits),
            "contract_size": _fmt_dec(info.trade_contract_size),
        }

    if method == "get_symbol_tick":
        req_sym = str(params["symbol"])
        brk_sym = _resolve_broker_symbol(req_sym)
        info = mt5.symbol_info(brk_sym)
        digits = int(info.digits) if info is not None else 2
        tick = mt5.symbol_info_tick(brk_sym)
        if tick is None or tick.bid <= 0 or tick.ask <= 0:
            raise ValueError(f"No live tick available for {brk_sym}")
        vol = getattr(tick, "volume_real", 0.0) or getattr(tick, "volume", 0) or 1
        return {
            "symbol": req_sym,
            "bid": _fmt_dec(tick.bid, digits),
            "ask": _fmt_dec(tick.ask, digits),
            "last": _fmt_dec(tick.last if tick.last > 0 else (tick.bid + tick.ask) / 2.0, digits),
            "volume": _fmt_dec(vol),
            "ts": _iso_utc(
                getattr(tick, "time_msc", 0) / 1000.0 if getattr(tick, "time_msc", 0) else tick.time
            ),
        }

    if method == "get_candles":
        req_sym = str(params["symbol"])
        brk_sym = _resolve_broker_symbol(req_sym)
        info = mt5.symbol_info(brk_sym)
        digits = int(info.digits) if info is not None else 2
        tf_val = _timeframe_const(str(params["timeframe"]))
        start_dt = _parse_iso(str(params["start"]))
        end_dt = _parse_iso(str(params["end"]))
        limit = int(params.get("limit") or 1500)
        rates = mt5.copy_rates_range(brk_sym, tf_val, start_dt, end_dt)
        if rates is None:
            return []
        sliced = rates[-limit:] if len(rates) > limit else rates
        return [
            {
                "t": _iso_utc(int(r["time"])),
                "o": _fmt_dec(float(r["open"]), digits),
                "h": _fmt_dec(float(r["high"]), digits),
                "l": _fmt_dec(float(r["low"]), digits),
                "c": _fmt_dec(float(r["close"]), digits),
                "v": _fmt_dec(
                    float(r["real_volume"] if r["real_volume"] > 0 else r["tick_volume"])
                ),
            }
            for r in sliced
        ]

    if method == "place_order":
        req_sym = str(params["symbol"])
        brk_sym = _resolve_broker_symbol(req_sym)
        info = mt5.symbol_info(brk_sym)
        tick = mt5.symbol_info_tick(brk_sym)
        if tick is None:
            raise ValueError(f"No live quote for {brk_sym}")
        side = str(params["side"]).lower()
        otype = str(params["type"]).lower()
        vol_f = float(params["volume"])
        tif = str(params.get("time_in_force") or "GTC").upper()

        # Negotiate broker-supported filling mode from symbol_info.filling_mode bitmask
        # (bit 1 = SYMBOL_FILLING_FOK, bit 2 = SYMBOL_FILLING_IOC; pending orders use RETURN).
        f_mode = int(getattr(info, "filling_mode", 0)) if info is not None else 0
        if otype != "market":
            tif_const = mt5.ORDER_FILLING_RETURN
        elif tif == "FOK" and (f_mode & 1):
            tif_const = mt5.ORDER_FILLING_FOK
        elif f_mode & 2:
            tif_const = mt5.ORDER_FILLING_IOC
        elif f_mode & 1:
            tif_const = mt5.ORDER_FILLING_FOK
        else:
            tif_const = mt5.ORDER_FILLING_RETURN

        request: dict[str, Any] = {
            "symbol": brk_sym,
            "volume": vol_f,
            "deviation": 20,
            "magic": 202608,
            "comment": str(params.get("client_order_id") or "")[:31],
            "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": tif_const,
        }
        if otype == "market":
            request["action"] = mt5.TRADE_ACTION_DEAL
            request["type"] = mt5.ORDER_TYPE_BUY if side == "buy" else mt5.ORDER_TYPE_SELL
            request["price"] = float(tick.ask if side == "buy" else tick.bid)
            # On retail_hedging accounts (margin_mode == 2), attach open BUY position ticket
            # so exit SELL deals close an existing long position (preferring exact-volume FIFO)
            # instead of opening an opposing hedged short.
            if side == "sell" and _account_margin_mode(acct) == 2:
                open_buys = sorted(
                    [
                        p
                        for p in (mt5.positions_get(symbol=brk_sym) or ())
                        if int(getattr(p, "type", 1)) == 0
                    ],
                    key=lambda p: (
                        int(getattr(p, "time_msc", 0) or getattr(p, "time", 0)),
                        int(p.ticket),
                    ),
                )
                if open_buys:
                    exact_eq = [
                        p for p in open_buys if round(float(p.volume), 4) == round(vol_f, 4)
                    ]
                    covering = [
                        p for p in open_buys if round(float(p.volume), 4) >= round(vol_f, 4)
                    ]
                    chosen = (
                        exact_eq
                        or covering
                        or sorted(open_buys, key=lambda p: float(p.volume), reverse=True)
                    )[0]
                    request["position"] = int(chosen.ticket)
        else:
            request["action"] = mt5.TRADE_ACTION_PENDING
            request["type"] = (
                mt5.ORDER_TYPE_BUY_LIMIT if side == "buy" else mt5.ORDER_TYPE_SELL_LIMIT
            )
            request["price"] = float(params["price"])

        res = mt5.order_send(request)
        if res is None:
            raise RuntimeError(f"mt5.order_send returned None: {mt5.last_error()}")
        ok_codes = {
            mt5.TRADE_RETCODE_DONE,
            mt5.TRADE_RETCODE_DONE_PARTIAL,
            mt5.TRADE_RETCODE_PLACED,
        }
        if int(res.retcode) not in ok_codes:
            raise ValueError(f"MT5 retcode {res.retcode}: {res.comment}")
        ticket = int(res.order or res.deal)
        return {"ticket": str(ticket), "status": "accepted"}

    if method == "get_order":
        ticket_int = int(params["ticket"])
        open_ords = mt5.orders_get(ticket=ticket_int)
        if open_ords:
            o = open_ords[0]
            filled = float(o.volume_initial - o.volume_current)
            return {
                "ticket": str(ticket_int),
                "status": "partially_filled" if filled > 0 else "accepted",
                "filled_volume": _fmt_dec(max(0.0, filled)),
                "avg_fill_price": _fmt_dec(o.price_open) if filled > 0 else None,
                "commission": "0",
                "comment": str(getattr(o, "comment", "")),
                "updated_at": _iso_utc(o.time_setup),
            }
        now_dt = datetime.now(UTC) + timedelta(days=1)
        hist_from = now_dt - timedelta(days=30)
        deals = mt5.history_deals_get(hist_from, now_dt, position=ticket_int) or ()
        ord_deals = [
            d
            for d in (mt5.history_deals_get(hist_from, now_dt) or ())
            if int(d.order) == ticket_int
        ]
        matched_deals = list(ord_deals or deals)
        hist_ords = mt5.history_orders_get(ticket=ticket_int) or ()
        if not hist_ords and not matched_deals:
            return None
        total_vol = sum(float(d.volume) for d in matched_deals)
        vwap = (
            sum(float(d.volume) * float(d.price) for d in matched_deals) / total_vol
            if total_vol > 0
            else 0.0
        )
        comm = sum(
            abs(float(getattr(d, "commission", 0.0))) + abs(float(getattr(d, "fee", 0.0)))
            for d in matched_deals
        )
        st = "filled"
        upd_ts = datetime.now(UTC).timestamp()
        comment = ""
        if hist_ords:
            ho = hist_ords[0]
            comment = str(getattr(ho, "comment", ""))
            upd_ts = float(getattr(ho, "time_done", 0) or ho.time_setup)
            state_map = {
                mt5.ORDER_STATE_CANCELED: "canceled",
                mt5.ORDER_STATE_PARTIAL: "partially_filled",
                mt5.ORDER_STATE_FILLED: "filled",
                mt5.ORDER_STATE_REJECTED: "rejected",
                mt5.ORDER_STATE_EXPIRED: "expired",
            }
            st = state_map.get(int(ho.state), "filled" if total_vol > 0 else "accepted")
        return {
            "ticket": str(ticket_int),
            "status": st,
            "filled_volume": _fmt_dec(total_vol),
            "avg_fill_price": _fmt_dec(vwap) if total_vol > 0 else None,
            "commission": _fmt_dec(comm, 4),
            "comment": comment,
            "filled_at": _iso_utc(upd_ts),
        }

    if method == "cancel_order":
        ticket_int = int(params["ticket"])
        open_ords = mt5.orders_get(ticket=ticket_int)
        if not open_ords:
            raise ValueError(f"Pending order {ticket_int} is not active on MT5.")
        res = mt5.order_send({"action": mt5.TRADE_ACTION_REMOVE, "order": ticket_int})
        if res is None or int(res.retcode) != mt5.TRADE_RETCODE_DONE:
            code = getattr(res, "retcode", "none")
            raise ValueError(f"Failed to cancel order {ticket_int} (retcode={code})")
        return {"ticket": str(ticket_int), "status": "canceled"}

    raise ValueError(f"Unknown IPC method {method!r}")


class _IpcHandler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        raw = self.rfile.readline()
        if not raw:
            return
        try:
            req = json.loads(raw.decode("utf-8"))
            method = str(req.get("method") or "")
            params = dict(req.get("params") or {})
            with _MT5_LOCK:
                result = _dispatch(method, params)
            resp = {"ok": True, "result": result}
        except ValueError as exc:
            resp = {
                "ok": False,
                "error": {
                    "status_code": 400,
                    "code": "mt5_rejected",
                    "message": str(exc),
                },
            }
        except Exception as exc:
            resp = {
                "ok": False,
                "error": {
                    "status_code": 503,
                    "code": "mt5_unavailable",
                    "message": str(exc),
                },
            }
        self.wfile.write((json.dumps(resp) + "\n").encode("utf-8"))


class _ThreadedServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    allow_reuse_address = True
    daemon_threads = True


def main() -> None:
    host = os.environ.get("MT5_IPC_HOST", "127.0.0.1")
    port = int(os.environ.get("MT5_IPC_PORT", "18861"))
    with _ThreadedServer((host, port), _IpcHandler) as srv:
        srv.serve_forever()


if __name__ == "__main__":
    main()
