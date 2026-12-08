"""Alpaca Markets U.S. Equities ``AccountAdapter``, ``ProductCatalog``, and Market Clock."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import httpx

from scalper.core.money import to_decimal
from scalper.domain.enums import ExchangeEnvironment
from scalper.exchanges.alpaca.client import AlpacaCredentials, AlpacaRestClient
from scalper.exchanges.base import (
    Balance,
    ExchangeError,
    FeeTier,
    KeyPermissions,
    ProductRules,
)


def to_alpaca_symbol(symbol: str) -> str:
    """Convert internal canonical symbol ``'SPY/USD'`` (or ``'SPY'``) -> Alpaca ticker ``'SPY'``."""
    s = symbol.strip().upper()
    if not s:
        raise ValueError("empty symbol")
    if "/" in s:
        base, _, quote = s.partition("/")
        if not base or quote != "USD":
            raise ValueError(f"Alpaca U.S. equities require USD quote currency, got {symbol!r}")
        return base
    return s


def from_alpaca_symbol(ticker: str) -> str:
    """Convert Alpaca ticker ``'SPY'`` -> internal canonical symbol ``'SPY/USD'``."""
    clean = ticker.strip().upper()
    if not clean:
        raise ValueError("empty Alpaca ticker")
    return clean if "/" in clean else f"{clean}/USD"


def _dec(val: Any, field: str, *, default: Decimal | None = None) -> Decimal:
    if val is None or val == "":
        if default is not None:
            return default
        raise ExchangeError(f"missing field {field!r} in Alpaca response")
    if isinstance(val, Decimal):
        return val
    return to_decimal(str(val))


@dataclass(frozen=True, slots=True)
class MarketClockStatus:
    timestamp: datetime
    is_open: bool
    next_open: datetime | None
    next_close: datetime | None


def _parse_iso(raw: Any) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    txt = raw.strip().replace("Z", "+00:00")
    dt = datetime.fromisoformat(txt)
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


class AlpacaAccountAdapter:
    """Implements ``AccountAdapter`` against Alpaca Trading API v2 (Paper & Live)."""

    def __init__(
        self,
        environment: ExchangeEnvironment,
        credentials: AlpacaCredentials | None,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        **client_kwargs: Any,
    ) -> None:
        self.environment = environment
        self._client = AlpacaRestClient(
            environment, credentials, transport=transport, **client_kwargs
        )

    async def close(self) -> None:
        await self._client.close()

    async def fetch_key_permissions(self) -> KeyPermissions:
        data = await self._client.get("/v2/account")
        if not isinstance(data, dict):
            raise ExchangeError("unexpected /v2/account payload from Alpaca")

        status = str(data.get("status", "")).upper()
        trading_blocked = bool(data.get("trading_blocked", False))
        account_blocked = bool(data.get("account_blocked", False))
        transfers_blocked = data.get("transfers_blocked")

        can_view = status in {"ACTIVE", "ONBOARDING", "SUBMITTED", "ACCOUNT_UPDATED"}
        can_trade = status == "ACTIVE" and not trading_blocked and not account_blocked
        # Standard Alpaca Trading API keys (APCA-API-KEY-ID) have no withdrawal/ACH endpoints;
        # only reject if an explicit broker-transfer capability flag is surfaced as True.
        explicit_transfer_cap = bool(data.get("api_can_transfer", False))

        return KeyPermissions(
            can_view=can_view,
            can_trade=can_trade,
            can_transfer=True if explicit_transfer_cap else False,
            portfolio_id=str(data.get("account_number") or data.get("id") or "") or None,
            ip_restricted=None,
            details={
                "account_status": status,
                "trading_blocked": trading_blocked,
                "account_blocked": account_blocked,
                "transfers_blocked": transfers_blocked,
                "pattern_day_trader": bool(data.get("pattern_day_trader", False)),
                "daytrade_count": int(data.get("daytrade_count", 0) or 0),
                "shorting_enabled": bool(data.get("shorting_enabled", False)),
                "multiplier": str(data.get("multiplier", "1")),
            },
        )

    async def fetch_balances(self) -> list[Balance]:
        """Return USD cash balance (available vs order-held) plus open equity share holdings."""
        acct = await self._client.get("/v2/account")
        positions = await self._client.get("/v2/positions")
        if not isinstance(acct, dict) or not isinstance(positions, list):
            raise ExchangeError("unexpected account/positions payload from Alpaca")

        total_cash = max(Decimal(0), _dec(acct.get("cash"), "cash", default=Decimal(0)))
        # Prefer non_marginable_buying_power (1x cash) so we never assume margin debt
        avail_raw = acct.get("non_marginable_buying_power")
        if avail_raw is None or avail_raw == "":
            avail_raw = acct.get("cash")
        avail_cash = max(Decimal(0), min(total_cash, _dec(avail_raw, "cash", default=Decimal(0))))
        held_cash = max(Decimal(0), total_cash - avail_cash)

        out: dict[str, Balance] = {}
        if total_cash > 0 or avail_cash > 0:
            out["USD"] = Balance(asset="USD", available=avail_cash, hold=held_cash)

        for pos in positions:
            if not isinstance(pos, dict):
                continue
            side = str(pos.get("side", "long")).lower()
            if side != "long":
                continue
            ticker = str(pos.get("symbol", "")).strip().upper()
            if not ticker:
                continue
            qty = max(Decimal(0), _dec(pos.get("qty"), "qty", default=Decimal(0)))
            qty_avail = _dec(pos.get("qty_available"), "qty_available", default=qty)
            qty_avail = max(Decimal(0), min(qty, qty_avail))
            hold_qty = max(Decimal(0), qty - qty_avail)
            if qty > 0:
                out[ticker] = Balance(asset=ticker, available=qty_avail, hold=hold_qty)

        return sorted(out.values(), key=lambda b: b.asset)

    async def fetch_fee_tier(self) -> FeeTier:
        # Verify credentials are valid before returning standard Alpaca U.S. equity commission tier
        await self._client.get("/v2/account")
        return FeeTier(
            maker_rate=Decimal("0.0000"),
            taker_rate=Decimal("0.0000"),
            tier_name="alpaca_us_equities_commission_free",
        )

    async def fetch_market_clock(self) -> MarketClockStatus:
        data = await self._client.get("/v2/clock")
        if not isinstance(data, dict):
            raise ExchangeError("unexpected /v2/clock payload from Alpaca")
        ts = _parse_iso(data.get("timestamp")) or datetime.now(UTC)
        return MarketClockStatus(
            timestamp=ts,
            is_open=bool(data.get("is_open", False)),
            next_open=_parse_iso(data.get("next_open")),
            next_close=_parse_iso(data.get("next_close")),
        )


class AlpacaProductCatalog:
    """Implements ``ProductCatalog`` for U.S. equities on Alpaca Markets."""

    def __init__(
        self,
        environment: ExchangeEnvironment = ExchangeEnvironment.SANDBOX,
        credentials: AlpacaCredentials | None = None,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        **client_kwargs: Any,
    ) -> None:
        self.environment = environment
        self._has_creds = credentials is not None
        self._client = (
            AlpacaRestClient(environment, credentials, transport=transport, **client_kwargs)
            if credentials is not None
            else None
        )

    async def close(self) -> None:
        if self._client is not None:
            await self._client.close()

    async def fetch_product_rules(self, symbol: str) -> ProductRules:
        ticker = to_alpaca_symbol(symbol)
        canonical = from_alpaca_symbol(ticker)

        if self._client is None:
            # Unauthenticated fallback: resolve from InstrumentRegistry or Reg-NMS defaults
            from scalper.instruments.registry import get_instrument_registry

            reg_inst = get_instrument_registry().get_by_symbol(canonical, exchange="alpaca")
            if reg_inst is not None:
                return reg_inst.to_product_rules()
            return ProductRules(
                symbol=canonical,
                exchange_symbol=ticker,
                base_asset=ticker,
                quote_asset="USD",
                base_increment=Decimal("1"),
                price_increment=Decimal("0.01"),
                base_min_size=Decimal("1"),
                base_max_size=Decimal("100000"),
                quote_min_size=Decimal("1"),
                quote_max_size=Decimal("10000000"),
                trading_enabled=True,
                status="online",
            )

        data = await self._client.get(f"/v2/assets/{ticker}")
        if not isinstance(data, dict):
            raise ExchangeError(f"unexpected /v2/assets/{ticker} payload from Alpaca")

        raw_status = str(data.get("status", "active")).lower()
        tradable = bool(data.get("tradable", False)) and raw_status == "active"
        fractionable = bool(data.get("fractionable", False))

        default_step = Decimal("0.01") if fractionable else Decimal("1")
        min_step = _dec(
            data.get("min_trade_increment"),
            "min_trade_increment",
            default=default_step,
        )
        min_order = _dec(
            data.get("min_order_size"),
            "min_order_size",
            default=min_step,
        )
        price_inc = _dec(
            data.get("price_increment"),
            "price_increment",
            default=Decimal("0.01"),
        )

        return ProductRules(
            symbol=canonical,
            exchange_symbol=ticker,
            base_asset=ticker,
            quote_asset="USD",
            base_increment=min_step if min_step > 0 else default_step,
            price_increment=price_inc if price_inc > 0 else Decimal("0.01"),
            base_min_size=min_order if min_order > 0 else default_step,
            base_max_size=Decimal("100000"),
            quote_min_size=Decimal("1"),
            quote_max_size=Decimal("25000000"),
            trading_enabled=tradable,
            status="online" if tradable else ("halted" if raw_status != "active" else "offline"),
        )
