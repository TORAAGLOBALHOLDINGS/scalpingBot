"""Coinbase Advanced Trade v3 order execution, order preview, and sandbox-preview adapter.

Safety invariants:
1. ``POST /orders`` is NEVER retried automatically; network timeouts raise
   ``ExchangeUnavailable`` so ``OrderManager`` transitions to ``UNKNOWN`` and reconciles by
   deterministic ``client_order_id``.
2. ``submit_order`` refuses to call ``POST /orders`` in ``ExchangeEnvironment.PRODUCTION``
   unless ``live_trading_enabled=True`` was explicitly injected.
3. A successful ``POST /orders`` returns ``OrderState.ACCEPTED`` with ``fills=()`` — fills are
   NEVER assumed from an order placement acknowledgment; they come strictly from
   ``GET /orders/historical/fills`` (triggered by the private ``user`` WS or reconciler).
4. ``SandboxPreviewExecutionAdapter`` validates every order against Coinbase's real
   ``POST /orders/preview`` endpoint (checking rules, balances, and fee estimates) without
   ever placing a real order, then simulates fills via ``PaperExchange``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Protocol

import httpx

from scalper.core.logging import get_logger
from scalper.core.money import plain, quantize_db, to_decimal
from scalper.domain.enums import (
    ExchangeEnvironment,
    OrderState,
    OrderType,
    Side,
    TimeInForce,
)
from scalper.exchanges.base import (
    ExchangeError,
    ExchangeFill,
    ExchangeOrderRequest,
    ExchangeOrderUpdate,
    ExchangeRejected,
    ExecutionAdapter,
    ProductRules,
)
from scalper.exchanges.coinbase.adapter import to_exchange_symbol
from scalper.exchanges.coinbase.auth import CoinbaseSigner
from scalper.exchanges.coinbase.client import CoinbaseRestClient
from scalper.exchanges.coinbase.ws import parse_ts
from scalper.exchanges.rules import round_limit_price, round_quantity

log = get_logger("coinbase.execution")


@dataclass(frozen=True, slots=True)
class OrderPreview:
    commission_total: Decimal
    quote_size: Decimal
    base_size: Decimal
    best_bid: Decimal | None
    best_ask: Decimal | None
    slippage: Decimal | None
    warnings: tuple[str, ...]


class OrderPreviewer(Protocol):
    async def preview_order(self, req: ExchangeOrderRequest) -> OrderPreview: ...


def _opt_dec(val: Any) -> Decimal | None:
    if val is None or val == "":
        return None
    if isinstance(val, Decimal):
        return val
    return to_decimal(str(val))


def _req_dec(val: Any, field: str) -> Decimal:
    d = _opt_dec(val)
    if d is None:
        raise ExchangeError(f"missing decimal field {field!r} in Coinbase order payload")
    return d


def build_order_configuration(
    req: ExchangeOrderRequest,
    rules: ProductRules,
    *,
    post_only: bool = False,
) -> dict[str, Any]:
    qty = round_quantity(req.quantity, rules)
    if qty <= 0 or qty != req.quantity:
        raise ExchangeRejected(
            f"quantity {req.quantity} does not align to base_increment {rules.base_increment}"
        )
    base_str = plain(qty)

    if req.order_type is OrderType.MARKET:
        return {"market_market_ioc": {"base_size": base_str}}

    if req.price is None or req.price <= 0:
        raise ExchangeRejected("limit order requires a positive price")
    limit_px = round_limit_price(req.price, req.side, rules)
    px_str = plain(limit_px)
    tif = req.time_in_force or TimeInForce.GTC

    if tif is TimeInForce.IOC:
        return {"sor_limit_ioc": {"base_size": base_str, "limit_price": px_str}}
    if tif is TimeInForce.FOK:
        return {"limit_limit_fok": {"base_size": base_str, "limit_price": px_str}}
    return {
        "limit_limit_gtc": {
            "base_size": base_str,
            "limit_price": px_str,
            "post_only": post_only,
        }
    }


def map_coinbase_status(raw_status: str, filled_size: Decimal) -> OrderState:
    st = raw_status.strip().upper()
    if st == "FILLED":
        return OrderState.FILLED
    if st in {"CANCELLED", "CANCELED"}:
        return OrderState.CANCELED
    if st == "EXPIRED":
        return OrderState.EXPIRED
    if st == "FAILED":
        return OrderState.REJECTED
    if st in {"OPEN", "PENDING", "QUEUED", "CANCEL_QUEUED"}:
        return OrderState.PARTIALLY_FILLED if filled_size > 0 else OrderState.ACCEPTED
    return OrderState.UNKNOWN


class CoinbaseExecutionAdapter:
    """Coinbase Advanced Trade v3 REST execution adapter."""

    def __init__(
        self,
        environment: ExchangeEnvironment,
        signer: CoinbaseSigner | None,
        rules: ProductRules,
        *,
        live_trading_enabled: bool = False,
        post_only_limits: bool = False,
        transport: httpx.AsyncBaseTransport | None = None,
        **client_kwargs: Any,
    ) -> None:
        self.environment = environment
        self.rules = rules
        self._live_trading_enabled = live_trading_enabled
        self._post_only_limits = post_only_limits
        self._client = CoinbaseRestClient(environment, signer, transport=transport, **client_kwargs)

    async def close(self) -> None:
        await self._client.close()

    async def preview_order(self, req: ExchangeOrderRequest) -> OrderPreview:
        """Validate an order against Coinbase ``POST /orders/preview`` without placing it."""
        body = {
            "product_id": to_exchange_symbol(req.symbol),
            "side": "BUY" if req.side is Side.BUY else "SELL",
            "order_configuration": build_order_configuration(
                req, self.rules, post_only=req.post_only or self._post_only_limits
            ),
        }
        data = await self._client.post("/orders/preview", body)
        errs = [str(e) for e in (data.get("errs") or []) if e]
        if errs:
            raise ExchangeRejected(f"Coinbase order preview rejected: {'; '.join(errs)}"[:400])
        warnings = tuple(str(w) for w in (data.get("warning") or []) if w)
        return OrderPreview(
            commission_total=_opt_dec(data.get("commission_total")) or Decimal(0),
            quote_size=_opt_dec(data.get("quote_size")) or Decimal(0),
            base_size=_opt_dec(data.get("base_size")) or req.quantity,
            best_bid=_opt_dec(data.get("best_bid")),
            best_ask=_opt_dec(data.get("best_ask")),
            slippage=_opt_dec(data.get("slippage")),
            warnings=warnings,
        )

    async def submit_order(self, req: ExchangeOrderRequest) -> ExchangeOrderUpdate:
        if self.environment is ExchangeEnvironment.PRODUCTION and not self._live_trading_enabled:
            raise ExchangeRejected(
                "Live trading is disabled (SCALPER_LIVE_TRADING_ENABLED=false); "
                "refusing POST /orders"
            )

        body = {
            "client_order_id": req.client_order_id,
            "product_id": to_exchange_symbol(req.symbol),
            "side": "BUY" if req.side is Side.BUY else "SELL",
            "order_configuration": build_order_configuration(
                req, self.rules, post_only=req.post_only or self._post_only_limits
            ),
        }
        data = await self._client.post("/orders", body)
        now = datetime.now(UTC)

        if not bool(data.get("success")):
            err = data.get("error_response") or {}
            code = str(err.get("error") or "")
            new_fail = str(err.get("new_order_failure_reason") or "")
            prev_fail = str(err.get("preview_failure_reason") or "")
            msg = str(err.get("message") or err.get("error_details") or "")
            combined = " ".join(p for p in (code, new_fail, prev_fail, msg) if p).strip()

            # Idempotent replay: client_order_id was already accepted earlier -> recover state.
            if "DUPLICATE_CLIENT_ORDER_ID" in combined.upper():
                existing = await self.get_order(client_order_id=req.client_order_id)
                if existing is not None:
                    return existing
            raise ExchangeRejected((combined or "Coinbase rejected order creation")[:400])

        succ = data.get("success_response") or {}
        ex_id = str(succ.get("order_id") or "") or None
        if ex_id is None:
            raise ExchangeError("Coinbase order creation succeeded without returning order_id")

        # Never assume fills on order submission ack; fills arrive via user WS / historical fills.
        return ExchangeOrderUpdate(
            client_order_id=req.client_order_id,
            exchange_order_id=ex_id,
            state=OrderState.ACCEPTED,
            ts=now,
            fills=(),
        )

    async def cancel_order(
        self, *, client_order_id: str, exchange_order_id: str | None = None
    ) -> ExchangeOrderUpdate:
        ex_id = exchange_order_id
        if not ex_id:
            found = await self.get_order(client_order_id=client_order_id)
            if found is None or not found.exchange_order_id:
                raise ExchangeRejected(f"cannot cancel unknown order {client_order_id}")
            if found.state in {
                OrderState.FILLED,
                OrderState.CANCELED,
                OrderState.REJECTED,
                OrderState.EXPIRED,
            }:
                return found
            ex_id = found.exchange_order_id

        data = await self._client.post("/orders/batch_cancel", {"order_ids": [ex_id]})
        results = data.get("results") or []
        first = results[0] if results else {}

        # Always query authoritative order + fills after cancel in case fills raced the cancel.
        refreshed = await self.get_order(client_order_id=client_order_id, exchange_order_id=ex_id)
        if refreshed is not None and refreshed.state in {
            OrderState.FILLED,
            OrderState.CANCELED,
            OrderState.EXPIRED,
        }:
            return refreshed

        if not bool(first.get("success", True)):
            reason = str(first.get("failure_reason") or "cancel rejected")
            if refreshed is not None:
                return refreshed
            raise ExchangeRejected(f"Coinbase batch_cancel failed: {reason}"[:300])

        fills = await self.fetch_order_fills(ex_id)
        return ExchangeOrderUpdate(
            client_order_id=client_order_id,
            exchange_order_id=ex_id,
            state=OrderState.CANCELED,
            ts=datetime.now(UTC),
            reason="canceled on exchange",
            fills=fills,
        )

    async def get_order(
        self, *, client_order_id: str, exchange_order_id: str | None = None
    ) -> ExchangeOrderUpdate | None:
        order_obj: dict[str, Any] | None = None

        if exchange_order_id:
            try:
                resp = await self._client.get(f"/orders/historical/{exchange_order_id}")
                order_obj = resp.get("order") if isinstance(resp, dict) else None
            except ExchangeRejected as exc:
                if "404" not in str(exc):
                    raise
                order_obj = None

        if order_obj is None:
            cursor: str | None = None
            for _ in range(10):
                params: dict[str, Any] = {
                    "product_ids": self.rules.exchange_symbol,
                    "limit": 100,
                }
                if cursor:
                    params["cursor"] = cursor
                resp = await self._client.get("/orders/historical/batch", params)
                for candidate in resp.get("orders") or []:
                    if str(candidate.get("client_order_id") or "") == client_order_id:
                        order_obj = candidate
                        break
                    if (
                        exchange_order_id
                        and str(candidate.get("order_id") or "") == exchange_order_id
                    ):
                        order_obj = candidate
                        break
                if order_obj is not None:
                    break
                cursor = resp.get("cursor") or None
                if not cursor or not resp.get("has_next", True):
                    break

        if order_obj is None:
            return None

        ex_id = str(order_obj.get("order_id") or exchange_order_id or "")
        cid = str(order_obj.get("client_order_id") or client_order_id)
        filled_sz = _opt_dec(order_obj.get("filled_size")) or Decimal(0)
        state = map_coinbase_status(str(order_obj.get("status") or ""), filled_sz)

        raw_ts = order_obj.get("last_fill_time") or order_obj.get("created_time") or None
        ts = parse_ts(str(raw_ts)) if raw_ts else datetime.now(UTC)
        reason = (
            str(order_obj.get("reject_message") or order_obj.get("cancel_message") or "") or None
        )

        fills: tuple[ExchangeFill, ...] = ()
        if ex_id and (
            filled_sz > 0
            or state in {OrderState.FILLED, OrderState.PARTIALLY_FILLED, OrderState.CANCELED}
        ):
            fills = await self.fetch_order_fills(ex_id)

        return ExchangeOrderUpdate(
            client_order_id=cid,
            exchange_order_id=ex_id or None,
            state=state,
            ts=ts,
            reason=reason,
            fills=fills,
        )

    async def fetch_order_fills(self, exchange_order_id: str) -> tuple[ExchangeFill, ...]:
        """Fetch all confirmed fills for ``exchange_order_id`` from Coinbase REST."""
        out: list[ExchangeFill] = []
        cursor: str | None = None
        for _ in range(10):
            params: dict[str, Any] = {"order_id": exchange_order_id, "limit": 100}
            if cursor:
                params["cursor"] = cursor
            data = await self._client.get("/orders/historical/fills", params)
            for f in data.get("fills") or []:
                trade_id = str(f.get("entry_id") or f.get("trade_id") or "")
                if not trade_id:
                    raise ExchangeError("Coinbase fill missing entry_id/trade_id")
                price = _req_dec(f.get("price"), "price")
                raw_size = _req_dec(f.get("size"), "size")
                # Coinbase v3 fills: size_in_quote is a boolean indicating whether `size` is
                # denominated in quote currency rather than base currency.
                in_quote = f.get("size_in_quote") is True
                if in_quote:
                    quote_qty = quantize_db(raw_size)
                    base_qty = round_quantity(quote_qty / price, self.rules)
                else:
                    base_qty = quantize_db(raw_size)
                    quote_qty = quantize_db(base_qty * price)

                fee = _opt_dec(f.get("commission")) or Decimal(0)
                liq = str(f.get("liquidity_indicator") or "").upper()
                is_maker = liq == "MAKER"
                ts_raw = f.get("trade_time")
                ts = parse_ts(str(ts_raw)) if ts_raw else datetime.now(UTC)

                out.append(
                    ExchangeFill(
                        exchange_trade_id=trade_id,
                        price=price,
                        quantity=base_qty,
                        quote_quantity=quote_qty,
                        fee=fee,
                        fee_asset=self.rules.quote_asset,
                        fee_quote_equiv=fee,
                        is_maker=is_maker,
                        ts=ts,
                    )
                )
            cursor = data.get("cursor") or None
            if not cursor:
                break

        out.sort(key=lambda item: (item.ts, item.exchange_trade_id))
        return tuple(out)


class SandboxPreviewExecutionAdapter:
    """Stage-2 ``TradingMode.SANDBOX`` adapter (ADR-001).

    Every order is validated live against Coinbase's ``POST /orders/preview`` using the user's
    real account rules and fee schedule, **never placed** on Coinbase, and then matched locally
    against live market data by ``PaperExchange``.
    """

    def __init__(self, previewer: OrderPreviewer, paper: ExecutionAdapter) -> None:
        self.previewer = previewer
        self.paper = paper

    async def submit_order(self, req: ExchangeOrderRequest) -> ExchangeOrderUpdate:
        existing = await self.paper.get_order(client_order_id=req.client_order_id)
        if existing is not None:
            return existing
        # Validate against Coinbase preview first; raises ExchangeRejected / ExchangeUnavailable
        # before any simulated fill can occur. On SELL exits, because SANDBOX mode never purchased
        # real base asset on Coinbase, allow simulated PaperExchange exit when Coinbase rejects
        # solely due to real-account base balance (PREVIEW_INSUFFICIENT_FUND).
        try:
            await self.previewer.preview_order(req)
        except ExchangeRejected as exc:
            msg_upper = str(exc).upper()
            if req.side is Side.SELL and (
                "INSUFFICIENT_FUND" in msg_upper or "INSUFFICIENT FUNDS" in msg_upper
            ):
                log.debug(
                    "sandbox_sell_preview_virtual_base_bypass",
                    client_order_id=req.client_order_id,
                    detail=str(exc)[:200],
                )
            else:
                raise
        return await self.paper.submit_order(req)

    async def cancel_order(
        self, *, client_order_id: str, exchange_order_id: str | None = None
    ) -> ExchangeOrderUpdate:
        return await self.paper.cancel_order(
            client_order_id=client_order_id, exchange_order_id=exchange_order_id
        )

    async def get_order(
        self, *, client_order_id: str, exchange_order_id: str | None = None
    ) -> ExchangeOrderUpdate | None:
        return await self.paper.get_order(
            client_order_id=client_order_id, exchange_order_id=exchange_order_id
        )
