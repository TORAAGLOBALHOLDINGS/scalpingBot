"""tastytrade read-side ``BrokerAdapter`` (accounts, balances, positions, chains, contracts,
transactions, quote-stream token).

Response shapes follow the tastytrade Open API: dasherized keys, single objects under
``data`` and collections under ``data.items``. Unknown or missing optional fields degrade to
``None`` / ``0`` rather than failing, but required identifiers raise ``BrokerError``.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import quote

import httpx

from scalper.options.brokers.base import (
    BrokerAccount,
    BrokerBalances,
    BrokerCredentials,
    BrokerError,
    BrokerPosition,
    BrokerTransaction,
    BrokerUnavailable,
    ChainExpiration,
    ChainStrike,
    OptionChain,
    OptionContractInfo,
    QuoteStreamToken,
)
from scalper.options.brokers.tastytrade.client import TastytradeClient
from scalper.options.domain.enums import (
    OptionRight,
    OptionsAccountType,
    OptionsEnvironment,
    OptionsOrderAction,
    OptionsOrderStatus,
    OptionsTimeInForce,
)
from scalper.options.domain.occ import InvalidOccSymbol, OccSymbol
from scalper.options.oms.reconciler import BrokerDryRunResult, BrokerOrderSnapshot

_ACCOUNT_RE = re.compile(r"^[A-Z0-9]{4,16}$")
_UNDERLYING_RE = re.compile(r"^[A-Z][A-Z0-9./]{0,9}$")


def validate_account_number(raw: str) -> str:
    acct = raw.strip().upper()
    if not _ACCOUNT_RE.match(acct):
        raise BrokerError("invalid tastytrade account number format")
    return acct


def validate_underlying(raw: str) -> str:
    sym = raw.strip().upper()
    if not _UNDERLYING_RE.match(sym):
        raise BrokerError(f"invalid underlying symbol {raw!r}")
    return sym


def _dec(val: Any, default: Decimal = Decimal(0)) -> Decimal:
    if val is None or val == "":
        return default
    if isinstance(val, Decimal):
        return val
    try:
        d = Decimal(str(val))
    except (InvalidOperation, ValueError):
        return default
    return d if d.is_finite() else default


def _opt_dec(val: Any) -> Decimal | None:
    if val is None or val == "":
        return None
    d = _dec(val, Decimal("NaN"))
    return None if d.is_nan() else d


def _signed(val: Any, effect: Any) -> Decimal:
    amount = abs(_dec(val))
    return -amount if str(effect or "").lower() == "debit" else amount


def _ts(val: Any) -> datetime | None:
    if not isinstance(val, str) or not val.strip():
        return None
    try:
        dt = datetime.fromisoformat(val.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def _date(val: Any) -> date | None:
    if not isinstance(val, str) or not val.strip():
        return None
    try:
        return date.fromisoformat(val.strip()[:10])
    except ValueError:
        return None


def _data(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), dict):
        raise BrokerError("unexpected tastytrade response envelope")
    return payload["data"]  # type: ignore[no-any-return]


def _items(payload: Any) -> list[dict[str, Any]]:
    items = _data(payload).get("items")
    if not isinstance(items, list):
        raise BrokerError("unexpected tastytrade collection response")
    return [i for i in items if isinstance(i, dict)]


def parse_account(item: dict[str, Any]) -> BrokerAccount:
    acct = item.get("account", item)
    number = str(acct.get("account-number") or "").strip().upper()
    if not number:
        raise BrokerError("tastytrade account missing account-number")
    moc = str(acct.get("margin-or-cash") or "").lower()
    acct_type = (
        OptionsAccountType.CASH
        if moc == "cash"
        else OptionsAccountType.MARGIN
        if moc == "margin"
        else None
    )
    return BrokerAccount(
        account_number=number,
        account_type=acct_type,
        nickname=acct.get("nickname"),
        is_closed=bool(acct.get("is-closed", False)),
        options_level=acct.get("suitable-options-level"),
        details={
            "account_type_name": acct.get("account-type-name"),
            "authority_level": item.get("authority-level"),
            "is_futures_approved": acct.get("is-futures-approved"),
            "day_trader_status": acct.get("day-trader-status"),
        },
    )


_BALANCE_FIELDS = (
    "cash-balance",
    "net-liquidating-value",
    "derivative-buying-power",
    "equity-buying-power",
    "cash-available-to-withdraw",
    "pending-cash",
    "long-equity-option-value",
    "maintenance-requirement",
    "day-trading-buying-power",
)


def parse_balances(
    account_number: str,
    data: dict[str, Any],
    *,
    environment: OptionsEnvironment = OptionsEnvironment.PRODUCTION,
) -> BrokerBalances:
    pending = _signed(data.get("pending-cash"), data.get("pending-cash-effect"))
    return BrokerBalances(
        account_number=account_number,
        cash_balance=_dec(data.get("cash-balance")),
        net_liquidating_value=_dec(data.get("net-liquidating-value")),
        derivative_buying_power=_dec(data.get("derivative-buying-power")),
        equity_buying_power=_dec(data.get("equity-buying-power")),
        cash_available_to_withdraw=_dec(data.get("cash-available-to-withdraw")),
        pending_cash=pending,
        fetched_at=datetime.now(UTC),
        environment=environment,
        raw={k: str(data[k]) for k in _BALANCE_FIELDS if data.get(k) is not None},
    )


def parse_position(item: dict[str, Any]) -> BrokerPosition:
    symbol = str(item.get("symbol") or "").strip()
    if not symbol:
        raise BrokerError("tastytrade position missing symbol")
    return BrokerPosition(
        symbol=symbol,
        instrument_type=str(item.get("instrument-type") or ""),
        underlying_symbol=item.get("underlying-symbol"),
        quantity=_dec(item.get("quantity")),
        direction=str(item.get("quantity-direction") or "zero").lower(),
        average_open_price=_opt_dec(item.get("average-open-price")),
        close_price=_opt_dec(item.get("close-price")),
        multiplier=_dec(item.get("multiplier"), Decimal(1)),
        expires_at=_ts(item.get("expires-at")),
    )


def parse_transaction(item: dict[str, Any]) -> BrokerTransaction:
    tid = str(item.get("id") or "").strip()
    if not tid:
        raise BrokerError("tastytrade transaction missing id")
    return BrokerTransaction(
        transaction_id=tid,
        transaction_type=str(item.get("transaction-type") or ""),
        transaction_sub_type=item.get("transaction-sub-type"),
        symbol=item.get("symbol"),
        underlying_symbol=item.get("underlying-symbol"),
        action=item.get("action"),
        quantity=_opt_dec(item.get("quantity")),
        price=_opt_dec(item.get("price")),
        net_value=_signed(item.get("net-value"), item.get("net-value-effect")),
        commission=abs(_dec(item.get("commission"))),
        clearing_fees=abs(_dec(item.get("clearing-fees"))),
        regulatory_fees=abs(_dec(item.get("regulatory-fees")))
        + abs(_dec(item.get("proprietary-index-option-fees"))),
        executed_at=_ts(item.get("executed-at")),
    )


def parse_nested_chain(underlying: str, data_item: dict[str, Any]) -> OptionChain:
    expirations: list[ChainExpiration] = []
    for exp in data_item.get("expirations") or []:
        if not isinstance(exp, dict):
            continue
        exp_date = _date(exp.get("expiration-date"))
        if exp_date is None:
            continue
        strikes: list[ChainStrike] = []
        for s in exp.get("strikes") or []:
            if not isinstance(s, dict):
                continue
            strike = _opt_dec(s.get("strike-price"))
            if strike is None or strike <= 0:
                continue
            strikes.append(
                ChainStrike(
                    strike=strike,
                    call_symbol=s.get("call"),
                    put_symbol=s.get("put"),
                    call_streamer_symbol=s.get("call-streamer-symbol"),
                    put_streamer_symbol=s.get("put-streamer-symbol"),
                )
            )
        strikes.sort(key=lambda x: x.strike)
        dte_raw = exp.get("days-to-expiration")
        expirations.append(
            ChainExpiration(
                expiration=exp_date,
                days_to_expiration=int(dte_raw) if dte_raw is not None else 0,
                expiration_type=exp.get("expiration-type"),
                settlement_type=exp.get("settlement-type"),
                strikes=tuple(strikes),
            )
        )
    expirations.sort(key=lambda e: e.expiration)
    return OptionChain(
        underlying_symbol=str(data_item.get("underlying-symbol") or underlying),
        root_symbol=data_item.get("root-symbol"),
        shares_per_contract=int(data_item.get("shares-per-contract") or 100),
        expirations=tuple(expirations),
    )


def parse_option_contract(data: dict[str, Any]) -> OptionContractInfo:
    symbol = str(data.get("symbol") or "").strip()
    exp = _date(data.get("expiration-date"))
    strike = _opt_dec(data.get("strike-price"))
    opt_type = str(data.get("option-type") or "").upper()
    if not symbol or exp is None or strike is None or opt_type not in {"C", "P"}:
        raise BrokerError("tastytrade option instrument response missing required fields")
    dte = data.get("days-to-expiration")
    return OptionContractInfo(
        symbol=symbol,
        underlying_symbol=str(data.get("underlying-symbol") or ""),
        root_symbol=str(data.get("root-symbol") or ""),
        expiration=exp,
        right=OptionRight.CALL if opt_type == "C" else OptionRight.PUT,
        strike=strike,
        shares_per_contract=int(data.get("shares-per-contract") or 100),
        exercise_style=data.get("exercise-style"),
        active=bool(data.get("active", False)),
        streamer_symbol=data.get("streamer-symbol"),
        days_to_expiration=int(dte) if dte is not None else None,
    )


class TastytradeAdapter:
    """Implements ``BrokerAdapter`` against the tastytrade Open API (sandbox & production)."""

    def __init__(
        self,
        environment: OptionsEnvironment,
        credentials: BrokerCredentials,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        **client_kwargs: Any,
    ) -> None:
        self.environment = environment
        self._client = TastytradeClient(
            environment, credentials, transport=transport, **client_kwargs
        )

    async def close(self) -> None:
        await self._client.close()

    def rotated_refresh_token(self) -> str | None:
        return self._client.tokens.rotated_refresh_token

    async def list_accounts(self) -> list[BrokerAccount]:
        payload = await self._client.get("/customers/me/accounts")
        return [parse_account(i) for i in _items(payload)]

    async def get_balances(self, account_number: str) -> BrokerBalances:
        acct = validate_account_number(account_number)
        payload = await self._client.get(
            f"/accounts/{acct}/balances", log_path="/accounts/{acct}/balances"
        )
        return parse_balances(acct, _data(payload), environment=self.environment)

    async def get_positions(self, account_number: str) -> list[BrokerPosition]:
        acct = validate_account_number(account_number)
        payload = await self._client.get(
            f"/accounts/{acct}/positions", log_path="/accounts/{acct}/positions"
        )
        return [parse_position(i) for i in _items(payload)]

    async def get_option_chain(self, underlying: str) -> OptionChain:
        sym = validate_underlying(underlying)
        payload = await self._client.get(
            f"/option-chains/{quote(sym, safe='')}/nested",
            log_path="/option-chains/{symbol}/nested",
        )
        items = _items(payload)
        if not items:
            raise BrokerError(f"no option chain returned for {sym}")
        # Prefer the standard (non-adjusted) chain when several roots are returned.
        std = next(
            (i for i in items if str(i.get("option-chain-type") or "").lower() == "standard"),
            items[0],
        )
        return parse_nested_chain(sym, std)

    async def get_option_contract(self, symbol: str) -> OptionContractInfo:
        clean = symbol.strip().upper()
        if not clean or len(clean) > 32:
            raise BrokerError("invalid option symbol")
        payload = await self._client.get(
            f"/instruments/equity-options/{quote(clean, safe='')}",
            log_path="/instruments/equity-options/{symbol}",
        )
        return parse_option_contract(_data(payload))

    async def get_transactions(
        self, account_number: str, *, start: date, end: date, limit: int = 250
    ) -> list[BrokerTransaction]:
        acct = validate_account_number(account_number)
        out: list[BrokerTransaction] = []
        per_page = min(250, max(1, limit))
        page = 0
        while len(out) < limit and page < 20:
            payload = await self._client.get(
                f"/accounts/{acct}/transactions",
                {
                    "start-date": start.isoformat(),
                    "end-date": end.isoformat(),
                    "per-page": per_page,
                    "page-offset": page,
                    "sort": "Desc",
                },
                log_path="/accounts/{acct}/transactions",
            )
            items = _items(payload)
            out.extend(parse_transaction(i) for i in items)
            pagination = payload.get("pagination") if isinstance(payload, dict) else None
            total_pages = (
                int(pagination.get("total-pages") or 1) if isinstance(pagination, dict) else 1
            )
            page += 1
            if not items or page >= total_pages:
                break
        return out[:limit]

    async def get_quote_stream_token(self) -> QuoteStreamToken:
        data = _data(await self._client.get("/api-quote-tokens"))
        token = data.get("token")
        url = data.get("dxlink-url")
        if not isinstance(token, str) or not isinstance(url, str) or not url.startswith("wss://"):
            raise BrokerError("tastytrade quote token response missing token or dxlink-url")
        return QuoteStreamToken(token=token, websocket_url=url, level=data.get("level"))

    async def get_account_stream_token_and_expiry(
        self, account_numbers: Sequence[str]
    ) -> tuple[str, str, tuple[str, ...], datetime]:
        """Mint/fetch an OAuth2 access token and environment streamer URL for Account Streamer."""
        accts = tuple(validate_account_number(a) for a in account_numbers if a.strip())
        if not accts:
            raise BrokerError("at least one tastytrade account number is required")
        token = await self._client.tokens.access_token()
        ttl_s = max(60.0, self._client.tokens.remaining_ttl_seconds)
        ws_url = (
            "wss://streamer.cert.tastyworks.com"
            if self.environment is OptionsEnvironment.SANDBOX
            else "wss://streamer.tastyworks.com"
        )
        return ws_url, token, accts, datetime.now(UTC) + timedelta(seconds=ttl_s)

    # ------------------------------------------------- M9 Live Order Execution
    async def dry_run_order(
        self,
        account_number: str,
        *,
        occ_symbol: str,
        action: OptionsOrderAction,
        quantity: int,
        limit_price: Decimal,
        time_in_force: OptionsTimeInForce = OptionsTimeInForce.DAY,
    ) -> BrokerDryRunResult:
        acct = validate_account_number(account_number)
        body = build_tastytrade_option_order_payload(
            occ_symbol=occ_symbol,
            action=action,
            quantity=quantity,
            limit_price=limit_price,
            time_in_force=time_in_force,
        )
        # /orders/dry-run is a pure read-only preflight simulation (never creates an order),
        # so transient 5xx responses from tastytrade sandbox/prod can be safely retried.
        last_exc: BrokerUnavailable | None = None
        for attempt in range(3):
            try:
                payload = await self._client.post(
                    f"/accounts/{acct}/orders/dry-run",
                    body,
                    log_path="/accounts/{acct}/orders/dry-run",
                )
                return parse_dry_run_response(_data(payload))
            except BrokerUnavailable as exc:
                last_exc = exc
                if attempt < 2:
                    await asyncio.sleep(self._client._backoff * (2**attempt))
        assert last_exc is not None
        raise last_exc

    async def submit_order(
        self,
        account_number: str,
        *,
        client_order_id: str,
        occ_symbol: str,
        action: OptionsOrderAction,
        quantity: int,
        limit_price: Decimal,
        time_in_force: OptionsTimeInForce = OptionsTimeInForce.DAY,
    ) -> BrokerOrderSnapshot:
        acct = validate_account_number(account_number)
        body = build_tastytrade_option_order_payload(
            occ_symbol=occ_symbol,
            action=action,
            quantity=quantity,
            limit_price=limit_price,
            time_in_force=time_in_force,
            client_order_id=client_order_id,
        )
        payload = await self._client.post(
            f"/accounts/{acct}/orders",
            body,
            log_path="/accounts/{acct}/orders",
        )
        return parse_tastytrade_order(_data(payload), fallback_client_id=client_order_id)

    async def replace_order(
        self,
        account_number: str,
        broker_order_id: str,
        *,
        quantity: int,
        limit_price: Decimal,
        time_in_force: OptionsTimeInForce = OptionsTimeInForce.DAY,
    ) -> BrokerOrderSnapshot:
        acct = validate_account_number(account_number)
        oid = broker_order_id.strip()
        if not oid:
            raise BrokerError("missing broker_order_id")
        # Fetch current order to preserve OCC leg, action, & price-effect cleanly on PUT replace
        existing = await self.get_order(acct, oid)
        body = build_tastytrade_option_order_payload(
            occ_symbol=existing.occ_symbol,
            action=existing.action,
            quantity=quantity,
            limit_price=limit_price,
            time_in_force=time_in_force,
            client_order_id=existing.client_order_id,
        )
        # PUT /orders/{id} targets a specific existing broker_order_id; on transient 5xx,
        # verify via get_order whether `oid` is still unreplaced before retrying PUT.
        last_exc: BrokerUnavailable | None = None
        for attempt in range(4):
            try:
                payload = await self._client.put(
                    f"/accounts/{acct}/orders/{quote(oid, safe='')}",
                    body,
                    log_path="/accounts/{acct}/orders/{id}",
                )
                return parse_tastytrade_order(_data(payload))
            except BrokerUnavailable as exc:
                last_exc = exc
                try:
                    cur = await self.get_order(acct, oid)
                    if cur.status.is_terminal:
                        recent = await self.list_orders(acct, limit=15)
                        replaced = next(
                            (
                                o
                                for o in recent
                                if o.broker_order_id != oid
                                and o.occ_symbol == existing.occ_symbol
                                and o.action is existing.action
                                and o.limit_price == limit_price
                            ),
                            None,
                        )
                        if replaced is not None:
                            return replaced
                        return cur
                except BrokerUnavailable:
                    pass
                if attempt < 3:
                    await asyncio.sleep(self._client._backoff * (2**attempt))
        assert last_exc is not None
        raise last_exc

    async def cancel_order(self, account_number: str, broker_order_id: str) -> BrokerOrderSnapshot:
        acct = validate_account_number(account_number)
        oid = broker_order_id.strip()
        if not oid:
            raise BrokerError("missing broker_order_id")
        # Canceling a specific broker_order_id is idempotent and can never create an order;
        # on transient 5xx/timeout, inspect authoritative order state before retrying DELETE.
        last_exc: BrokerUnavailable | None = None
        for attempt in range(3):
            try:
                payload = await self._client.delete(
                    f"/accounts/{acct}/orders/{quote(oid, safe='')}",
                    log_path="/accounts/{acct}/orders/{id}",
                )
                if not payload:
                    return await self.get_order(acct, oid)
                return parse_tastytrade_order(_data(payload))
            except BrokerUnavailable as exc:
                last_exc = exc
                try:
                    cur = await self.get_order(acct, oid)
                    if cur.status.is_terminal:
                        return cur
                except BrokerUnavailable:
                    pass
                if attempt < 2:
                    await asyncio.sleep(self._client._backoff * (2**attempt))
        assert last_exc is not None
        raise last_exc

    async def get_order(self, account_number: str, broker_order_id: str) -> BrokerOrderSnapshot:
        acct = validate_account_number(account_number)
        oid = broker_order_id.strip()
        if not oid:
            raise BrokerError("missing broker_order_id")
        payload = await self._client.get(
            f"/accounts/{acct}/orders/{quote(oid, safe='')}",
            log_path="/accounts/{acct}/orders/{id}",
        )
        return parse_tastytrade_order(_data(payload))

    async def list_orders(
        self, account_number: str, *, limit: int = 100
    ) -> list[BrokerOrderSnapshot]:
        acct = validate_account_number(account_number)
        payload = await self._client.get(
            f"/accounts/{acct}/orders",
            {"per-page": min(100, max(1, limit)), "sort": "Desc"},
            log_path="/accounts/{acct}/orders",
        )
        out: list[BrokerOrderSnapshot] = []
        for item in _items(payload):
            try:
                out.append(parse_tastytrade_order(item))
            except BrokerError:
                # Skip multi-leg or non-option orders outside our single-leg domain
                continue
        return out


_TIF_TO_TASTY: dict[OptionsTimeInForce, str] = {
    OptionsTimeInForce.DAY: "Day",
    OptionsTimeInForce.IOC: "IOC",
    OptionsTimeInForce.GTC: "GTC",
}


def build_tastytrade_option_order_payload(
    *,
    occ_symbol: str,
    action: OptionsOrderAction,
    quantity: int,
    limit_price: Decimal,
    time_in_force: OptionsTimeInForce = OptionsTimeInForce.DAY,
    client_order_id: str | None = None,
) -> dict[str, Any]:
    """Construct a single-leg long-only Equity Option Limit order payload for tastytrade."""
    try:
        occ = OccSymbol.parse(occ_symbol)
    except InvalidOccSymbol as exc:
        raise BrokerError(str(exc)) from None
    if quantity <= 0 or limit_price <= 0:
        raise BrokerError("quantity and limit_price must be positive")
    if action is OptionsOrderAction.BUY_TO_OPEN:
        leg_action = "Buy to Open"
        effect = "Debit"
    elif action is OptionsOrderAction.SELL_TO_CLOSE:
        leg_action = "Sell to Close"
        effect = "Credit"
    else:
        raise BrokerError(f"prohibited options action: {action}")

    payload: dict[str, Any] = {
        "time-in-force": _TIF_TO_TASTY[time_in_force],
        "order-type": "Limit",
        "price": str(limit_price),
        "price-effect": effect,
        "legs": [
            {
                "instrument-type": "Equity Option",
                "symbol": occ.padded(),
                "quantity": quantity,
                "action": leg_action,
            }
        ],
    }
    if client_order_id:
        payload["source"] = client_order_id[:48]
    return payload


def parse_dry_run_response(data: dict[str, Any]) -> BrokerDryRunResult:
    fee_calc = data.get("fee-calculation")
    total_fees = Decimal(0)
    if isinstance(fee_calc, dict):
        if fee_calc.get("total-fees") is not None:
            total_fees = abs(_dec(fee_calc.get("total-fees")))
        else:
            total_fees = (
                abs(_dec(fee_calc.get("commission")))
                + abs(_dec(fee_calc.get("clearing-fees")))
                + abs(_dec(fee_calc.get("regulatory-fees")))
            )
    bp_eff = data.get("buying-power-effect")
    bp_change = (
        abs(_dec(bp_eff.get("change-in-buying-power")))
        if isinstance(bp_eff, dict) and bp_eff.get("change-in-buying-power") is not None
        else None
    )
    warnings = tuple(
        str(w.get("message") or w.get("code") or "")
        for w in (data.get("warnings") or [])
        if isinstance(w, dict) and (w.get("message") or w.get("code"))
    )
    maybe_order = data.get("order")
    order_obj: dict[str, Any] = maybe_order if isinstance(maybe_order, dict) else data
    raw_status = str(order_obj.get("status") or "Received")
    approved = raw_status.lower() not in {"rejected", "removed"}
    return BrokerDryRunResult(
        approved=approved,
        estimated_fees=total_fees,
        buying_power_effect=bp_change,
        warnings=warnings,
        raw={"status": raw_status},
    )


def _map_tastytrade_status(raw_status: str, qty: int, filled: int) -> OptionsOrderStatus:
    st = raw_status.strip().lower()
    if st == "filled":
        return OptionsOrderStatus.FILLED
    if st in {"cancelled", "canceled"}:
        return OptionsOrderStatus.CANCELED
    if st in {"rejected", "removed"}:
        return OptionsOrderStatus.REJECTED
    if st == "expired":
        return OptionsOrderStatus.EXPIRED
    if st in {"live", "cancel requested", "replace requested"}:
        return (
            OptionsOrderStatus.PARTIALLY_FILLED if 0 < filled < qty else OptionsOrderStatus.ACCEPTED
        )
    return OptionsOrderStatus.SUBMITTED


def parse_tastytrade_order(
    data: dict[str, Any], *, fallback_client_id: str | None = None
) -> BrokerOrderSnapshot:
    maybe_order = data.get("order")
    order_obj: dict[str, Any] = maybe_order if isinstance(maybe_order, dict) else data
    oid = str(order_obj.get("id") or "").strip()
    if not oid:
        raise BrokerError("tastytrade order response missing id")
    legs = order_obj.get("legs")
    if not isinstance(legs, list) or len(legs) != 1 or not isinstance(legs[0], dict):
        raise BrokerError("unsupported non-single-leg order in tastytrade response")
    leg = legs[0]
    if "option" not in str(leg.get("instrument-type") or "").lower():
        raise BrokerError("non-option order in tastytrade response")

    sym = str(leg.get("symbol") or "").strip()
    raw_act = str(leg.get("action") or "").strip().lower()
    if "buy to open" in raw_act:
        act = OptionsOrderAction.BUY_TO_OPEN
    elif "sell to close" in raw_act:
        act = OptionsOrderAction.SELL_TO_CLOSE
    else:
        raise BrokerError(f"unsupported leg action {raw_act!r}")

    qty = max(1, int(_dec(leg.get("quantity"), Decimal(1))))
    raw_fills = leg.get("fills")
    fills: list[Any] = raw_fills if isinstance(raw_fills, list) else []
    filled_qty = 0
    fill_notional = Decimal(0)
    for f in fills:
        if isinstance(f, dict):
            fq = int(_dec(f.get("quantity")))
            fpx = _dec(f.get("fill-price"))
            filled_qty += fq
            fill_notional += Decimal(fq) * fpx
    if (
        filled_qty == 0
        and order_obj.get("size")
        and order_obj.get("remaining-quantity") is not None
    ):
        rem = int(_dec(order_obj.get("remaining-quantity")))
        filled_qty = max(0, qty - rem)

    avg_px = (fill_notional / Decimal(filled_qty)) if filled_qty > 0 and fill_notional > 0 else None
    limit_px = _dec(order_obj.get("price"), Decimal("0.01"))
    status = _map_tastytrade_status(str(order_obj.get("status") or "Received"), qty, filled_qty)
    src = str(order_obj.get("source") or "").strip() or fallback_client_id
    rej = order_obj.get("reject-reason") or order_obj.get("cancelled-at")
    return BrokerOrderSnapshot(
        broker_order_id=oid,
        client_order_id=src,
        occ_symbol=sym,
        action=act,
        status=status,
        quantity=qty,
        filled_quantity=min(qty, filled_qty),
        limit_price=limit_px,
        avg_fill_price=avg_px,
        rejection_reason=str(rej)[:255]
        if isinstance(rej, str) and status is OptionsOrderStatus.REJECTED
        else None,
        updated_at=_ts(order_obj.get("updated-at")),
        raw={"id": oid, "status": str(order_obj.get("status") or "")},
    )
