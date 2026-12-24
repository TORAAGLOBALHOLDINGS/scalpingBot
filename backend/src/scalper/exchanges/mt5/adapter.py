"""MetaTrader 5 Bridge ``AccountAdapter`` and ``ProductCatalog`` for Spot Gold (``XAU/USD``)."""

from __future__ import annotations

import re
from decimal import Decimal
from typing import Any

import httpx

from scalper.core.money import to_decimal
from scalper.domain.enums import ExchangeEnvironment
from scalper.exchanges.base import (
    Balance,
    ExchangeError,
    FeeTier,
    KeyPermissions,
    ProductRules,
)
from scalper.exchanges.mt5.client import (
    Mt5BridgeClient,
    Mt5Credentials,
    resolve_managed_mt5_credentials,
)

_KNOWN_PREFIXES: tuple[str, ...] = ("XAU", "XAG", "EUR", "GBP", "AUD", "NZD", "BTC", "ETH")


def to_mt5_symbol(symbol: str) -> str:
    """Convert canonical symbol ``'XAU/USD'`` (or ``'XAUUSD'``) -> MT5 symbol ``'XAUUSD'``."""
    s = symbol.strip().upper()
    if not s:
        raise ValueError("empty symbol")
    if "/" in s:
        base, _, quote = s.partition("/")
        if not base or not quote:
            raise ValueError(f"invalid canonical symbol {symbol!r}")
        return f"{base}{quote}"
    return s


def from_mt5_symbol(mt5_symbol: str) -> str:
    """Convert MT5 symbol (e.g. ``'XAUUSD'``, ``'XAUUSDm'``, ``'GOLD'``) -> ``'XAU/USD'``."""
    clean = mt5_symbol.strip().upper()
    if not clean:
        raise ValueError("empty MT5 symbol")
    if "/" in clean:
        return clean
    core = re.split(r"[.#_+]", clean, maxsplit=1)[0]
    if core == "GOLD" or core.startswith("XAUUSD"):
        return "XAU/USD"
    if core == "SILVER" or core.startswith("XAGUSD"):
        return "XAG/USD"
    if len(core) >= 6 and core[:3] in _KNOWN_PREFIXES and core[3:6] == "USD":
        return f"{core[:3]}/USD"
    return f"{core}/USD"


def _dec(val: Any, field: str, *, default: Decimal | None = None) -> Decimal:
    if val is None or val == "":
        if default is not None:
            return default
        raise ExchangeError(f"missing field {field!r} in MT5 Bridge response")
    if isinstance(val, Decimal):
        return val
    return to_decimal(str(val))


class Mt5AccountAdapter:
    """Implements ``AccountAdapter`` against the MetaTrader 5 HTTPS Bridge."""

    def __init__(
        self,
        environment: ExchangeEnvironment,
        credentials: Mt5Credentials | None,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        **client_kwargs: Any,
    ) -> None:
        self.environment = environment
        self._client = Mt5BridgeClient(
            environment, credentials, transport=transport, **client_kwargs
        )

    async def close(self) -> None:
        await self._client.close()

    async def fetch_key_permissions(self) -> KeyPermissions:
        data = await self._client.get("/v1/account")
        if not isinstance(data, dict):
            raise ExchangeError("unexpected /v1/account payload from MT5 Bridge")

        connected = bool(data.get("connected", True))
        trade_allowed = bool(data.get("trade_allowed", False))
        trade_expert = bool(data.get("trade_expert", True))
        investor_only = bool(data.get("investor_mode", False))
        can_withdraw = bool(data.get("api_can_transfer", False) or data.get("can_withdraw", False))

        return KeyPermissions(
            can_view=connected,
            can_trade=connected and trade_allowed and trade_expert and not investor_only,
            can_transfer=can_withdraw,
            portfolio_id=str(data.get("login") or data.get("account_id") or "") or None,
            ip_restricted=data.get("ip_restricted")
            if isinstance(data.get("ip_restricted"), bool)
            else None,
            details={
                "server": str(data.get("server") or ""),
                "currency": str(data.get("currency") or "USD"),
                "leverage": int(data.get("leverage", 1) or 1),
                "margin_mode": str(data.get("margin_mode") or "retail_netting"),
                "trade_allowed": trade_allowed,
                "trade_expert": trade_expert,
                "investor_mode": investor_only,
            },
        )

    async def fetch_balances(self) -> list[Balance]:
        """Return USD free-margin/balance plus any open long Gold/FX base holdings."""
        acct = await self._client.get("/v1/account")
        positions = await self._client.get("/v1/positions")
        if not isinstance(acct, dict) or not isinstance(positions, list):
            raise ExchangeError("unexpected account/positions payload from MT5 Bridge")

        currency = str(acct.get("currency") or "USD").strip().upper()
        balance_val = max(Decimal(0), _dec(acct.get("balance"), "balance", default=Decimal(0)))
        free_margin = _dec(acct.get("free_margin"), "free_margin", default=balance_val)
        avail_cash = max(Decimal(0), min(balance_val, free_margin))
        held_cash = max(Decimal(0), balance_val - avail_cash)

        out: dict[str, Balance] = {}
        if balance_val > 0 or avail_cash > 0:
            out[currency] = Balance(asset=currency, available=avail_cash, hold=held_cash)

        for pos in positions:
            if not isinstance(pos, dict):
                continue
            side = str(pos.get("side") or pos.get("type") or "buy").lower()
            if side not in {"buy", "long", "0"}:
                continue
            raw_sym = str(pos.get("symbol") or "").strip()
            if not raw_sym:
                continue
            canonical = from_mt5_symbol(raw_sym)
            base_asset = canonical.partition("/")[0]
            vol = max(
                Decimal(0), _dec(pos.get("volume") or pos.get("qty"), "volume", default=Decimal(0))
            )
            if vol > 0:
                prev = out.get(base_asset)
                total_vol = vol + (prev.available if prev is not None else Decimal(0))
                out[base_asset] = Balance(asset=base_asset, available=total_vol, hold=Decimal(0))

        return sorted(out.values(), key=lambda b: b.asset)

    async def fetch_fee_tier(self) -> FeeTier:
        acct = await self._client.get("/v1/account")
        if not isinstance(acct, dict):
            raise ExchangeError("unexpected /v1/account payload from MT5 Bridge")
        comm_bps = _dec(acct.get("commission_bps"), "commission_bps", default=Decimal("0.5"))
        rate = max(Decimal(0), comm_bps / Decimal("10000"))
        return FeeTier(
            maker_rate=rate,
            taker_rate=rate,
            tier_name=str(acct.get("tier_name") or "mt5_raw_spread_bridge"),
        )


class Mt5ProductCatalog:
    """Implements ``ProductCatalog`` for MetaTrader 5 instruments (default ``XAU/USD``)."""

    def __init__(
        self,
        environment: ExchangeEnvironment = ExchangeEnvironment.SANDBOX,
        credentials: Mt5Credentials | None = None,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        **client_kwargs: Any,
    ) -> None:
        self.environment = environment
        resolved = credentials if credentials is not None else resolve_managed_mt5_credentials()
        self._client = (
            Mt5BridgeClient(environment, resolved, transport=transport, **client_kwargs)
            if resolved is not None
            else None
        )

    async def close(self) -> None:
        if self._client is not None:
            await self._client.close()

    async def fetch_product_rules(self, symbol: str) -> ProductRules:
        mt5_sym = to_mt5_symbol(symbol)
        canonical = from_mt5_symbol(mt5_sym)
        base_asset, _, quote_asset = canonical.partition("/")

        if self._client is None:
            from scalper.instruments.registry import get_instrument_registry

            reg_inst = get_instrument_registry().get_by_symbol(canonical, exchange="mt5")
            if reg_inst is not None:
                return reg_inst.to_product_rules()
            return ProductRules(
                symbol=canonical,
                exchange_symbol=mt5_sym,
                base_asset=base_asset,
                quote_asset=quote_asset or "USD",
                base_increment=Decimal("0.01"),
                price_increment=Decimal("0.01"),
                base_min_size=Decimal("0.01"),
                base_max_size=Decimal("1000"),
                quote_min_size=Decimal("10"),
                quote_max_size=Decimal("10000000"),
                trading_enabled=True,
                status="online",
            )

        data = await self._client.get(f"/v1/symbols/{mt5_sym}")
        if not isinstance(data, dict):
            raise ExchangeError(f"unexpected /v1/symbols/{mt5_sym} payload from MT5 Bridge")

        tradable = bool(data.get("tradable", True))
        vol_step = _dec(data.get("volume_step"), "volume_step", default=Decimal("0.01"))
        vol_min = _dec(data.get("volume_min"), "volume_min", default=vol_step)
        vol_max = _dec(data.get("volume_max"), "volume_max", default=Decimal("1000"))
        tick_size = _dec(data.get("tick_size"), "tick_size", default=Decimal("0.01"))
        default_mult = Decimal("100") if canonical == "XAU/USD" else Decimal("1")
        contract_size = _dec(data.get("contract_size"), "contract_size", default=default_mult)

        return ProductRules(
            symbol=canonical,
            exchange_symbol=mt5_sym,
            base_asset=base_asset,
            quote_asset=quote_asset or "USD",
            base_increment=vol_step if vol_step > 0 else Decimal("0.01"),
            price_increment=tick_size if tick_size > 0 else Decimal("0.01"),
            base_min_size=vol_min if vol_min > 0 else Decimal("0.01"),
            base_max_size=vol_max if vol_max > 0 else Decimal("1000"),
            quote_min_size=Decimal("10"),
            quote_max_size=Decimal("50000000"),
            trading_enabled=tradable,
            status="online" if tradable else "halted",
            contract_multiplier=contract_size if contract_size > 0 else default_mult,
        )
