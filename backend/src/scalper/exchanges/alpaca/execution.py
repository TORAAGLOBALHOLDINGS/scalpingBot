"""Alpaca Markets Trading API v2 ``ExecutionAdapter``, ``ReconciliationAdapter``, and previewer.

Safety invariants:
1. ``POST /v2/orders`` is NEVER retried automatically; network timeouts raise
   ``ExchangeUnavailable`` so ``OrderManager`` transitions to ``UNKNOWN`` and reconciles via
   deterministic ``client_order_id``.
2. ``submit_order`` refuses to call ``POST /v2/orders`` in ``ExchangeEnvironment.PRODUCTION``
   unless ``live_trading_enabled=True`` was explicitly injected.
3. A successful ``POST /v2/orders`` returns ``OrderState.ACCEPTED`` with ``fills=()`` — fills are
   NEVER assumed from order submission acknowledgment; they are read strictly from authoritative
   ``get_order`` / reconciliation queries.
4. Fractional share quantities automatically map to ``time_in_force="day"`` (Alpaca rule), while
   IOC/FOK fractional orders and crypto-only ``post_only`` flags are rejected deterministically.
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
from scalper.exchanges.alpaca.adapter import AlpacaAccountAdapter, to_alpaca_symbol
from scalper.exchanges.alpaca.client import AlpacaCredentials, AlpacaRestClient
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
from scalper.exchanges.rules import round_limit_price, round_quantity


def _opt_dec(val: Any) -> Decimal | None:
    if val is None or val == "":
        return None
    if isinstance(val, Decimal):
        return val
    return to_decimal(str(val))


def _parse_order_ts(order_obj: dict[str, Any]) -> datetime:
    for key in (
        "filled_at",
        "canceled_at",
        "expired_at",
        "updated_at",
        "submitted_at",
        "created_at",
    ):
        raw = order_obj.get(key)
        if isinstance(raw, str) and raw.strip():
            try:
                return parse_alpaca_ts(raw)
            except InvalidMessage:
                continue
    return datetime.now(UTC)


def build_alpaca_order_payload(req: ExchangeOrderRequest, rules: ProductRules) -> dict[str, Any]:
    """Validate & format an ``ExchangeOrderRequest`` into an Alpaca ``POST /v2/orders`` body."""
    if req.post_only:
        raise ExchangeRejected("Alpaca U.S. equities do not support crypto-style post_only flag")

    qty = round_quantity(req.quantity, rules)
    if qty <= 0 or qty != req.quantity:
        raise ExchangeRejected(
            f"quantity {req.quantity} does not align to base_increment {rules.base_increment}"
        )
    if qty < rules.base_min_size:
        raise ExchangeRejected(f"quantity {qty} is below minimum order size {rules.base_min_size}")

    is_fractional = qty != qty.to_integral_value()
    tif = req.time_in_force or TimeInForce.GTC
    if is_fractional:
        if tif in {TimeInForce.IOC, TimeInForce.FOK}:
            raise ExchangeRejected(
                "Alpaca fractional share orders require DAY time-in-force (cannot use IOC/FOK)"
            )
        tif_str = "day"
    else:
        tif_map = {
            TimeInForce.GTC: "gtc",
            TimeInForce.IOC: "ioc",
            TimeInForce.FOK: "fok",
        }
        tif_str = tif_map.get(tif, "day")

    ticker = to_alpaca_symbol(req.symbol)
    payload: dict[str, Any] = {
        "symbol": ticker,
        "qty": plain(qty),
        "side": "buy" if req.side is Side.BUY else "sell",
        "time_in_force": tif_str,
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
        payload["limit_price"] = plain(limit_px)
        return payload

    raise ExchangeRejected(f"unsupported Alpaca order_type {req.order_type!r}")


def map_alpaca_status(raw_status: str, filled_qty: Decimal) -> OrderState:
    st = raw_status.strip().lower()
    if st == "filled":
        return OrderState.FILLED
    if st == "partially_filled":
        return OrderState.PARTIALLY_FILLED
    if st in {"canceled", "cancelled", "replaced"}:
        return OrderState.CANCELED
    if st in {"expired", "done_for_day"}:
        return OrderState.EXPIRED
    if st in {"rejected", "suspended"}:
        return OrderState.REJECTED
    if st in {
        "new",
        "accepted",
        "pending_new",
        "accepted_for_bidding",
        "pending_cancel",
        "pending_replace",
        "calculated",
        "held",
        "stopped",
    }:
        return OrderState.PARTIALLY_FILLED if filled_qty > 0 else OrderState.ACCEPTED
    return OrderState.UNKNOWN


class AlpacaExecutionAdapter:
    """Implements ``ExecutionAdapter``, ``ReconciliationAdapter``, and ``OrderPreviewer``."""

    def __init__(
        self,
        environment: ExchangeEnvironment,
        credentials: AlpacaCredentials | None,
        rules: ProductRules,
        *,
        live_trading_enabled: bool = False,
        transport: httpx.AsyncBaseTransport | None = None,
        **client_kwargs: Any,
    ) -> None:
        self.environment = environment
        self.rules = rules
        self._live_trading_enabled = live_trading_enabled
        self._client = AlpacaRestClient(
            environment, credentials, transport=transport, **client_kwargs
        )
        self._account = AlpacaAccountAdapter(
            environment, credentials, transport=transport, **client_kwargs
        )

    async def close(self) -> None:
        await self._client.close()
        await self._account.close()

    async def preview_order(self, req: ExchangeOrderRequest) -> OrderPreview:
        """Validate order formatting & live Alpaca account eligibility without placing an order."""
        payload = build_alpaca_order_payload(req, self.rules)
        acct = await self._client.get("/v2/account")
        if not isinstance(acct, dict):
            raise ExchangeError("unexpected /v2/account payload during Alpaca order preview")

        status = str(acct.get("status", "")).upper()
        if status != "ACTIVE" or bool(acct.get("trading_blocked", False)):
            raise ExchangeRejected(
                f"Alpaca account not eligible to trade (status={status}, "
                f"trading_blocked={acct.get('trading_blocked')})"
            )

        qty = to_decimal(str(payload["qty"]))
        est_px = req.price if req.price is not None and req.price > 0 else Decimal(0)
        est_quote = quantize_db(qty * est_px) if est_px > 0 else Decimal(0)

        if req.side is Side.BUY and est_quote > 0:
            cash_avail = _opt_dec(acct.get("non_marginable_buying_power")) or _opt_dec(
                acct.get("cash")
            )
            if cash_avail is not None and est_quote > cash_avail:
                raise ExchangeRejected(
                    f"Alpaca preview insufficient funds: required {est_quote} USD, "
                    f"available {cash_avail} USD"
                )

        warnings: list[str] = []
        if bool(acct.get("pattern_day_trader", False)):
            warnings.append("account_flagged_pattern_day_trader")

        return OrderPreview(
            commission_total=Decimal(0),
            quote_size=est_quote,
            base_size=qty,
            best_bid=None,
            best_ask=None,
            slippage=None,
            warnings=tuple(warnings),
        )

    async def submit_order(self, req: ExchangeOrderRequest) -> ExchangeOrderUpdate:
        if self.environment is ExchangeEnvironment.PRODUCTION and not self._live_trading_enabled:
            raise ExchangeRejected(
                "Live trading is disabled (SCALPER_LIVE_TRADING_ENABLED=false); "
                "refusing Alpaca POST /v2/orders in production"
            )

        body = build_alpaca_order_payload(req, self.rules)
        try:
            data = await self._client.post("/v2/orders", body)
        except ExchangeRejected as exc:
            msg_lower = str(exc).lower()
            if "client_order_id" in msg_lower and (
                "unique" in msg_lower or "already" in msg_lower or "exists" in msg_lower
            ):
                existing = await self.get_order(client_order_id=req.client_order_id)
                if existing is not None:
                    return existing
            raise

        if not isinstance(data, dict):
            raise ExchangeError("unexpected /v2/orders payload from Alpaca")

        ex_id = str(data.get("id") or "") or None
        if ex_id is None:
            raise ExchangeError("Alpaca order creation succeeded without returning id")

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
                raise ExchangeRejected(f"cannot cancel unknown Alpaca order {client_order_id}")
            if found.state in {
                OrderState.FILLED,
                OrderState.CANCELED,
                OrderState.REJECTED,
                OrderState.EXPIRED,
            }:
                return found
            ex_id = found.exchange_order_id

        try:
            await self._client.delete(f"/v2/orders/{ex_id}")
        except ExchangeRejected as exc:
            # 422 on DELETE typically means the order already transitioned to FILLED or CANCELED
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
            reason="canceled on Alpaca",
            fills=fills,
        )

    async def get_order(
        self, *, client_order_id: str, exchange_order_id: str | None = None
    ) -> ExchangeOrderUpdate | None:
        order_obj: dict[str, Any] | None = None

        if exchange_order_id:
            try:
                resp = await self._client.get(f"/v2/orders/{exchange_order_id}")
                if isinstance(resp, dict):
                    order_obj = resp
            except ExchangeRejected as exc:
                if "404" not in str(exc):
                    raise
                order_obj = None

        if order_obj is None:
            try:
                resp = await self._client.get(
                    "/v2/orders:by_client_order_id",
                    {"client_order_id": client_order_id},
                )
                if isinstance(resp, dict):
                    order_obj = resp
            except ExchangeRejected as exc:
                if "404" not in str(exc):
                    raise
                order_obj = None

        if order_obj is None:
            return None

        ex_id = str(order_obj.get("id") or exchange_order_id or "")
        cid = str(order_obj.get("client_order_id") or client_order_id)
        filled_qty = _opt_dec(order_obj.get("filled_qty")) or Decimal(0)
        avg_px = _opt_dec(order_obj.get("filled_avg_price"))
        state = map_alpaca_status(str(order_obj.get("status") or ""), filled_qty)
        ts = _parse_order_ts(order_obj)

        fills: tuple[ExchangeFill, ...] = ()
        if ex_id and filled_qty > 0 and avg_px is not None and avg_px > 0:
            base_qty = quantize_db(filled_qty)
            quote_qty = quantize_db(base_qty * avg_px)
            is_maker = str(order_obj.get("type") or "").lower() == "limit"
            fills = (
                ExchangeFill(
                    exchange_trade_id=f"{ex_id}:fill:{plain(base_qty)}",
                    price=avg_px,
                    quantity=base_qty,
                    quote_quantity=quote_qty,
                    fee=Decimal(0),
                    fee_asset=self.rules.quote_asset,
                    fee_quote_equiv=Decimal(0),
                    is_maker=is_maker,
                    ts=ts,
                ),
            )

        return ExchangeOrderUpdate(
            client_order_id=cid,
            exchange_order_id=ex_id or None,
            state=state,
            ts=ts,
            reason=None,
            fills=fills,
        )

    async def fetch_balances(self) -> list[Balance]:
        return await self._account.fetch_balances()
