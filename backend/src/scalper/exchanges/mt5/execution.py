"""MetaTrader 5 Bridge ``ExecutionAdapter``, ``ReconciliationAdapter``, and ``OrderPreviewer``.

Safety invariants:
1. ``POST /v1/orders`` is NEVER retried automatically; network timeouts raise
   ``ExchangeUnavailable`` so ``OrderManager`` transitions to ``UNKNOWN`` and reconciles via
   deterministic ``client_order_id``.
2. ``submit_order`` refuses ``ExchangeEnvironment.PRODUCTION`` unless ``live_trading_enabled=True``.
3. Submission acknowledgment returns ``OrderState.ACCEPTED`` with ``fills=()`` — fills are read
   strictly from confirmed ``get_order`` / reconciliation responses.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import httpx

from scalper.core.money import plain, quantize_db, to_decimal
from scalper.domain.enums import (
    ExchangeEnvironment,
    OrderState,
    OrderType,
    Side,
    TimeInForce,
)
from scalper.exchanges.alpaca.market_data import parse_alpaca_ts
from scalper.exchanges.base import (
    Balance,
    ExchangeError,
    ExchangeFill,
    ExchangeOrderRequest,
    ExchangeOrderUpdate,
    ExchangeRejected,
    ProductRules,
)
from scalper.exchanges.coinbase.execution import OrderPreview
from scalper.exchanges.coinbase.ws import InvalidMessage
from scalper.exchanges.mt5.adapter import Mt5AccountAdapter, to_mt5_symbol
from scalper.exchanges.mt5.client import Mt5BridgeClient, Mt5Credentials
from scalper.exchanges.rules import round_limit_price, round_quantity


def _opt_dec(val: Any) -> Decimal | None:
    if val is None or val == "":
        return None
    if isinstance(val, Decimal):
        return val
    return to_decimal(str(val))


def _parse_ts(order_obj: dict[str, Any]) -> datetime:
    for key in ("filled_at", "canceled_at", "updated_at", "submitted_at", "created_at"):
        raw = order_obj.get(key)
        if isinstance(raw, str) and raw.strip():
            try:
                return parse_alpaca_ts(raw)
            except InvalidMessage:
                continue
    return datetime.now(UTC)


def build_mt5_order_payload(req: ExchangeOrderRequest, rules: ProductRules) -> dict[str, Any]:
    """Validate and serialize an ``ExchangeOrderRequest`` into an MT5 Bridge ``POST /v1/orders``."""
    if req.post_only:
        raise ExchangeRejected("MT5 does not support post_only maker-only flags")

    qty = round_quantity(req.quantity, rules)
    if qty <= 0 or qty != req.quantity:
        raise ExchangeRejected(
            f"quantity {req.quantity} does not align to lot step {rules.base_increment}"
        )
    if qty < rules.base_min_size:
        raise ExchangeRejected(f"quantity {qty} is below minimum lot size {rules.base_min_size}")

    tif = req.time_in_force or TimeInForce.GTC
    tif_map = {
        TimeInForce.GTC: "GTC",
        TimeInForce.IOC: "IOC",
        TimeInForce.FOK: "FOK",
    }
    payload: dict[str, Any] = {
        "symbol": to_mt5_symbol(req.symbol),
        "volume": plain(qty),
        "side": "buy" if req.side is Side.BUY else "sell",
        "time_in_force": tif_map.get(tif, "GTC"),
        "client_order_id": req.client_order_id,
    }
    if req.order_type is OrderType.MARKET:
        payload["type"] = "market"
        return payload
    if req.order_type is OrderType.LIMIT:
        if req.price is None or req.price <= 0:
            raise ExchangeRejected("limit order requires a positive price")
        limit_px = round_limit_price(req.price, req.side, rules)
        payload["type"] = "limit"
        payload["price"] = plain(limit_px)
        return payload
    raise ExchangeRejected(f"unsupported MT5 order_type {req.order_type!r}")


def map_mt5_status(raw_status: str, filled_qty: Decimal) -> OrderState:
    st = raw_status.strip().lower()
    if st in {"filled", "done"}:
        return OrderState.FILLED
    if st in {"partial", "partially_filled", "done_partial"}:
        return OrderState.PARTIALLY_FILLED
    if st in {"canceled", "cancelled"}:
        return OrderState.CANCELED
    if st == "expired":
        return OrderState.EXPIRED
    if st in {"rejected", "invalid", "error"}:
        return OrderState.REJECTED
    if st in {"placed", "started", "accepted", "new", "pending"}:
        return OrderState.PARTIALLY_FILLED if filled_qty > 0 else OrderState.ACCEPTED
    return OrderState.UNKNOWN


class Mt5ExecutionAdapter:
    """Implements ``ExecutionAdapter``, ``ReconciliationAdapter``, and ``OrderPreviewer``."""

    def __init__(
        self,
        environment: ExchangeEnvironment,
        credentials: Mt5Credentials | None,
        rules: ProductRules,
        *,
        live_trading_enabled: bool = False,
        transport: httpx.AsyncBaseTransport | None = None,
        **client_kwargs: Any,
    ) -> None:
        self.environment = environment
        self.rules = rules
        self._live_trading_enabled = live_trading_enabled
        self._client = Mt5BridgeClient(
            environment, credentials, transport=transport, **client_kwargs
        )
        self._account = Mt5AccountAdapter(
            environment, credentials, transport=transport, **client_kwargs
        )

    async def close(self) -> None:
        await self._client.close()
        await self._account.close()

    async def preview_order(self, req: ExchangeOrderRequest) -> OrderPreview:
        payload = build_mt5_order_payload(req, self.rules)
        acct = await self._client.get("/v1/account")
        if not isinstance(acct, dict):
            raise ExchangeError("unexpected /v1/account payload during MT5 order preview")

        if not bool(acct.get("connected", True)) or not bool(acct.get("trade_allowed", False)):
            raise ExchangeRejected("MT5 account is disconnected or trading is disabled on terminal")

        qty = to_decimal(str(payload["volume"]))
        mult = (
            self.rules.contract_multiplier if self.rules.contract_multiplier > 0 else Decimal("1")
        )
        est_px = req.price if req.price is not None and req.price > 0 else Decimal(0)
        est_quote = quantize_db(qty * est_px * mult) if est_px > 0 else Decimal(0)
        raw_lev = acct.get("leverage")
        leverage = (
            max(Decimal("1"), to_decimal(str(raw_lev)))
            if raw_lev not in (None, "")
            else (Decimal("20") if mult > Decimal("1") else Decimal("1"))
        )
        req_margin = quantize_db(est_quote / leverage) if est_quote > 0 else Decimal(0)
        free_margin = _opt_dec(acct.get("free_margin")) or _opt_dec(acct.get("balance"))
        if req.side is Side.BUY and req_margin > 0 and free_margin is not None:
            if req_margin > free_margin:
                raise ExchangeRejected(
                    f"MT5 preview insufficient free margin: required {req_margin} USD, "
                    f"available {free_margin} USD"
                )

        comm_bps = _opt_dec(acct.get("commission_bps")) or Decimal("0.5")
        est_comm = (
            quantize_db(est_quote * comm_bps / Decimal("10000")) if est_quote > 0 else Decimal(0)
        )
        return OrderPreview(
            commission_total=est_comm,
            quote_size=est_quote,
            base_size=qty,
            best_bid=None,
            best_ask=None,
            slippage=None,
            warnings=(),
        )

    async def submit_order(self, req: ExchangeOrderRequest) -> ExchangeOrderUpdate:
        if self.environment is ExchangeEnvironment.PRODUCTION and not self._live_trading_enabled:
            raise ExchangeRejected(
                "Live trading is disabled (SCALPER_LIVE_TRADING_ENABLED=false); "
                "refusing MT5 Bridge POST /v1/orders in production"
            )

        body = build_mt5_order_payload(req, self.rules)
        try:
            data = await self._client.post("/v1/orders", body)
        except ExchangeRejected as exc:
            msg_lower = str(exc).lower()
            if "client_order_id" in msg_lower and (
                "duplicate" in msg_lower or "already" in msg_lower or "exists" in msg_lower
            ):
                existing = await self.get_order(client_order_id=req.client_order_id)
                if existing is not None:
                    return existing
            raise

        if not isinstance(data, dict):
            raise ExchangeError("unexpected /v1/orders payload from MT5 Bridge")

        ex_id = str(data.get("ticket") or data.get("order_id") or data.get("id") or "") or None
        if ex_id is None:
            raise ExchangeError("MT5 Bridge order placement returned no ticket/order_id")

        return ExchangeOrderUpdate(
            client_order_id=req.client_order_id,
            exchange_order_id=ex_id,
            state=OrderState.ACCEPTED,
            ts=datetime.now(UTC),
            fills=(),
        )

    async def cancel_order(
        self, *, client_order_id: str, exchange_order_id: str | None = None
    ) -> ExchangeOrderUpdate:
        ex_id = exchange_order_id
        if not ex_id:
            found = await self.get_order(client_order_id=client_order_id)
            if found is None or not found.exchange_order_id:
                raise ExchangeRejected(f"cannot cancel unknown MT5 order {client_order_id}")
            if found.state in {
                OrderState.FILLED,
                OrderState.CANCELED,
                OrderState.REJECTED,
                OrderState.EXPIRED,
            }:
                return found
            ex_id = found.exchange_order_id

        try:
            await self._client.delete(f"/v1/orders/{ex_id}")
        except ExchangeRejected as exc:
            refreshed = await self.get_order(
                client_order_id=client_order_id, exchange_order_id=ex_id
            )
            if refreshed is not None and refreshed.state in {
                OrderState.FILLED,
                OrderState.CANCELED,
                OrderState.EXPIRED,
                OrderState.REJECTED,
            }:
                return refreshed
            raise exc

        refreshed = await self.get_order(client_order_id=client_order_id, exchange_order_id=ex_id)
        if refreshed is not None and refreshed.state in {
            OrderState.FILLED,
            OrderState.CANCELED,
            OrderState.EXPIRED,
        }:
            return refreshed
        fills = refreshed.fills if refreshed is not None else ()
        return ExchangeOrderUpdate(
            client_order_id=client_order_id,
            exchange_order_id=ex_id,
            state=OrderState.CANCELED,
            ts=datetime.now(UTC),
            reason="canceled on MT5 Bridge",
            fills=fills,
        )

    async def get_order(
        self, *, client_order_id: str, exchange_order_id: str | None = None
    ) -> ExchangeOrderUpdate | None:
        order_obj: dict[str, Any] | None = None
        if exchange_order_id:
            try:
                resp = await self._client.get(f"/v1/orders/{exchange_order_id}")
                if isinstance(resp, dict):
                    order_obj = resp
            except ExchangeRejected as exc:
                if "404" not in str(exc):
                    raise

        if order_obj is None:
            try:
                resp = await self._client.get(
                    "/v1/orders/by-client-id",
                    {"client_order_id": client_order_id},
                )
                if isinstance(resp, dict):
                    order_obj = resp
            except ExchangeRejected as exc:
                if "404" not in str(exc):
                    raise

        if order_obj is None:
            return None

        ex_id = str(
            order_obj.get("ticket")
            or order_obj.get("order_id")
            or order_obj.get("id")
            or exchange_order_id
            or ""
        )
        cid = str(order_obj.get("client_order_id") or client_order_id)
        filled_qty = _opt_dec(
            order_obj.get("filled_volume") or order_obj.get("filled_qty")
        ) or Decimal(0)
        avg_px = _opt_dec(order_obj.get("avg_fill_price") or order_obj.get("price_current"))
        fee_quote = _opt_dec(order_obj.get("commission")) or Decimal(0)
        state = map_mt5_status(str(order_obj.get("status") or ""), filled_qty)
        ts = _parse_ts(order_obj)

        fills: tuple[ExchangeFill, ...] = ()
        if ex_id and filled_qty > 0 and avg_px is not None and avg_px > 0:
            mult = (
                self.rules.contract_multiplier
                if self.rules.contract_multiplier > 0
                else Decimal("1")
            )
            base_qty = quantize_db(filled_qty)
            quote_qty = quantize_db(base_qty * avg_px * mult)
            is_maker = str(order_obj.get("type") or "").lower() == "limit"
            clean_fee = abs(quantize_db(fee_quote))
            fills = (
                ExchangeFill(
                    exchange_trade_id=f"mt5:{ex_id}:{plain(base_qty)}",
                    price=avg_px,
                    quantity=base_qty,
                    quote_quantity=quote_qty,
                    fee=clean_fee,
                    fee_asset=self.rules.quote_asset,
                    fee_quote_equiv=clean_fee,
                    is_maker=is_maker,
                    ts=ts,
                ),
            )

        return ExchangeOrderUpdate(
            client_order_id=cid,
            exchange_order_id=ex_id or None,
            state=state,
            ts=ts,
            reason=str(order_obj.get("comment")) if order_obj.get("comment") else None,
            fills=fills,
        )

    async def fetch_balances(self) -> list[Balance]:
        return await self._account.fetch_balances()
