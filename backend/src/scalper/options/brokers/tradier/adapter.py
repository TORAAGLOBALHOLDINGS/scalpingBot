"""Tradier ``BrokerAdapter`` implementation + OMS live order executor + REST market-data loader.

Translates Tradier Brokerage API v1 JSON payloads into broker-agnostic domain dataclasses
(canonical 21-char padded OCC option symbols internally, compact OCC symbols on Tradier wire
requests). All numeric parsing uses ``Decimal``.
"""

from __future__ import annotations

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
    BrokerNotSupported,
    BrokerPosition,
    BrokerRejected,
    BrokerTransaction,
    ChainExpiration,
    ChainStrike,
    OptionChain,
    OptionContractInfo,
    QuoteStreamToken,
)
from scalper.options.brokers.tradier.client import TradierClient
from scalper.options.domain.enums import (
    OptionRight,
    OptionsAccountType,
    OptionsEnvironment,
    OptionsOrderAction,
    OptionsOrderStatus,
    OptionsTimeInForce,
)
from scalper.options.domain.occ import InvalidOccSymbol, OccSymbol
from scalper.options.marketdata.quotes import OptionsQuoteCache, UnderlyingBar
from scalper.options.oms.reconciler import BrokerDryRunResult, BrokerOrderSnapshot

_ACCT_RE = re.compile(r"^[A-Za-z0-9\-]{4,24}$")
_SYM_RE = re.compile(r"^[A-Z0-9./]{1,16}$")
ZERO = Decimal(0)
HUNDRED = Decimal(100)


def validate_tradier_account_number(account_number: str) -> str:
    cleaned = account_number.strip().upper()
    if not _ACCT_RE.match(cleaned):
        raise BrokerError("invalid Tradier account number format")
    return cleaned


def _validate_underlying(symbol: str) -> str:
    cleaned = symbol.strip().upper()
    if not _SYM_RE.match(cleaned):
        raise BrokerError("invalid underlying symbol")
    return cleaned


def _dec(val: Any, default: Decimal = ZERO) -> Decimal:
    if val is None or val == "" or val == "null":
        return default
    if isinstance(val, Decimal):
        return val if val.is_finite() else default
    try:
        d = Decimal(str(val))
    except (InvalidOperation, ValueError, TypeError):
        return default
    return d if d.is_finite() else default


def _opt_dec(val: Any) -> Decimal | None:
    if val is None or val == "" or val == "null":
        return None
    if isinstance(val, Decimal):
        return val if val.is_finite() else None
    try:
        d = Decimal(str(val))
    except (InvalidOperation, ValueError, TypeError):
        return None
    return d if d.is_finite() else None


def _opt_dt(val: Any) -> datetime | None:
    if not val or not isinstance(val, str) or val == "null":
        return None
    txt = val.strip()
    if txt.endswith("Z"):
        txt = txt[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(txt)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _as_dict(val: Any) -> dict[str, Any]:
    return val if isinstance(val, dict) else {}


def _as_list(val: Any) -> list[dict[str, Any]]:
    """Normalize Tradier's null / 'null' / single-dict / list-of-dicts JSON shapes."""
    if val is None or val == "null" or val == "":
        return []
    if isinstance(val, dict):
        return [val]
    if isinstance(val, list):
        return [item for item in val if isinstance(item, dict)]
    return []


def _classify_tradier_account_type(item: dict[str, Any]) -> OptionsAccountType | None:
    raw = " ".join(
        str(item.get(k) or "") for k in ("type", "classification", "account_type")
    ).lower()
    if "cash" in raw:
        return OptionsAccountType.CASH
    if "margin" in raw or "pdt" in raw:
        return OptionsAccountType.MARGIN
    return None


class TradierAdapter:
    """Tradier Brokerage API v1 ``BrokerAdapter`` + OMS live executor + REST quote loader."""

    def __init__(
        self,
        environment: OptionsEnvironment,
        credentials: BrokerCredentials,
        *,
        base_url: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        rate_per_sec: float = 2.0,
        backoff_base: float = 0.25,
    ) -> None:
        self._client = TradierClient(
            environment,
            credentials,
            base_url=base_url,
            transport=transport,
            rate_per_sec=rate_per_sec,
            backoff_base=backoff_base,
        )

    def rotated_refresh_token(self) -> str | None:
        return self._client.rotated_refresh_token()

    async def close(self) -> None:
        await self._client.close()

    # ---------------------------------------------------------------- accounts
    async def list_accounts(self) -> list[BrokerAccount]:
        payload = await self._client.get("/user/profile", log_path="/user/profile")
        prof = payload.get("profile") if isinstance(payload, dict) else None
        raw_accts = _as_list(prof.get("account") if isinstance(prof, dict) else None)
        out: list[BrokerAccount] = []
        for a in raw_accts:
            num = str(a.get("account_number") or "").strip().upper()
            if not num:
                continue
            status_raw = str(a.get("status") or "active").strip().lower()
            opt_lvl = str(a.get("option_level")) if a.get("option_level") is not None else None
            nick = str(prof.get("name") or a.get("classification") or "").strip() or None  # type: ignore[union-attr]
            out.append(
                BrokerAccount(
                    account_number=num,
                    account_type=_classify_tradier_account_type(a),
                    nickname=nick,
                    is_closed=(status_raw == "closed"),
                    options_level=opt_lvl,
                    details={
                        "classification": a.get("classification"),
                        "day_trader": bool(a.get("day_trader")),
                        "status": status_raw,
                    },
                )
            )
        return out

    async def get_balances(self, account_number: str) -> BrokerBalances:
        acct = validate_tradier_account_number(account_number)
        payload = await self._client.get(
            f"/accounts/{acct}/balances", log_path="/accounts/{acct}/balances"
        )
        b = (payload.get("balances") if isinstance(payload, dict) else None) or {}
        if not isinstance(b, dict):
            b = {}

        total_cash = _dec(b.get("total_cash"))
        total_eq = _dec(b.get("total_equity"), default=total_cash)
        pending_cash = _dec(b.get("pending_cash"))
        acct_type = str(b.get("account_type") or "").lower()

        cash_sub = _as_dict(b.get("cash"))
        margin_sub = _as_dict(b.get("margin"))
        pdt_sub = _as_dict(b.get("pdt"))

        if acct_type == "cash" or (cash_sub and not margin_sub and not pdt_sub):
            unsettled = _dec(cash_sub.get("unsettled_funds"))
            cash_avail = _opt_dec(cash_sub.get("cash_available"))
            settled = (
                cash_avail
                if cash_avail is not None
                else max(ZERO, total_cash - max(ZERO, unsettled))
            )
            deriv_bp = _opt_dec(b.get("option_buying_power")) or settled
            eq_bp = _opt_dec(b.get("stock_buying_power")) or settled
            withdrawable = settled
        else:
            sub = margin_sub or pdt_sub
            deriv_bp = _dec(
                sub.get("option_buying_power")
                if sub.get("option_buying_power") is not None
                else (b.get("option_buying_power") or total_cash)
            )
            eq_bp = _dec(
                sub.get("stock_buying_power")
                if sub.get("stock_buying_power") is not None
                else (b.get("stock_buying_power") or total_cash)
            )
            withdrawable = _dec(
                cash_sub.get("cash_available")
                if cash_sub.get("cash_available") is not None
                else total_cash
            )

        return BrokerBalances(
            account_number=acct,
            cash_balance=total_cash,
            net_liquidating_value=total_eq,
            derivative_buying_power=max(ZERO, deriv_bp),
            equity_buying_power=max(ZERO, eq_bp),
            cash_available_to_withdraw=max(ZERO, withdrawable),
            pending_cash=pending_cash,
            fetched_at=datetime.now(UTC),
            environment=self._client.environment,
            raw={
                k: str(v) for k, v in b.items() if v is not None and not isinstance(v, (dict, list))
            },
        )

    async def get_positions(self, account_number: str) -> list[BrokerPosition]:
        acct = validate_tradier_account_number(account_number)
        payload = await self._client.get(
            f"/accounts/{acct}/positions", log_path="/accounts/{acct}/positions"
        )
        pos_wrap = payload.get("positions") if isinstance(payload, dict) else None
        items = _as_list(pos_wrap.get("position") if isinstance(pos_wrap, dict) else None)
        out: list[BrokerPosition] = []
        for p in items:
            raw_sym = str(p.get("symbol") or "").strip().upper()
            if not raw_sym:
                continue
            qty_signed = _dec(p.get("quantity"))
            qty_abs = abs(qty_signed)
            direction = "long" if qty_signed > 0 else ("short" if qty_signed < 0 else "zero")

            try:
                occ = OccSymbol.parse(raw_sym)
                norm_sym = occ.padded()
                inst_type = "Equity Option"
                underlying = occ.root
                mult = HUNDRED
                exp_dt: datetime | None = datetime(
                    occ.expiration.year,
                    occ.expiration.month,
                    occ.expiration.day,
                    21,
                    0,
                    tzinfo=UTC,
                )
            except InvalidOccSymbol:
                norm_sym = raw_sym
                inst_type = "Equity"
                underlying = raw_sym
                mult = Decimal(1)
                exp_dt = None

            cost_basis = _opt_dec(p.get("cost_basis"))
            avg_open: Decimal | None = None
            if cost_basis is not None and qty_abs > 0 and mult > 0:
                avg_open = (abs(cost_basis) / (qty_abs * mult)).quantize(Decimal("0.0001"))

            out.append(
                BrokerPosition(
                    symbol=norm_sym,
                    instrument_type=inst_type,
                    underlying_symbol=underlying,
                    quantity=qty_abs,
                    direction=direction,
                    average_open_price=avg_open,
                    close_price=None,
                    multiplier=mult,
                    expires_at=exp_dt,
                )
            )
        return out

    async def get_transactions(
        self, account_number: str, *, start: date, end: date, limit: int = 250
    ) -> list[BrokerTransaction]:
        acct = validate_tradier_account_number(account_number)
        payload = await self._client.get(
            f"/accounts/{acct}/history",
            {
                "start": start.isoformat(),
                "end": end.isoformat(),
                "limit": min(500, max(1, limit)),
            },
            log_path="/accounts/{acct}/history",
        )
        hist = payload.get("history") if isinstance(payload, dict) else None
        events = _as_list(hist.get("event") if isinstance(hist, dict) else None)
        out: list[BrokerTransaction] = []
        for idx, ev in enumerate(events):
            ev_type = str(ev.get("type") or "event")
            amount = _dec(ev.get("amount"))
            dt = _opt_dt(ev.get("date"))
            detail = _as_dict(ev.get(ev_type))
            raw_sym = str(detail.get("symbol") or ev.get("symbol") or "").strip().upper() or None
            norm_sym = raw_sym
            underlying: str | None = None
            if raw_sym:
                try:
                    occ = OccSymbol.parse(raw_sym)
                    norm_sym = occ.padded()
                    underlying = occ.root
                except InvalidOccSymbol:
                    underlying = raw_sym
            comm = abs(_dec(detail.get("commission") or ev.get("commission")))
            out.append(
                BrokerTransaction(
                    transaction_id=str(ev.get("id") or f"tradier-{idx}-{ev.get('date')}"),
                    transaction_type=ev_type,
                    transaction_sub_type=str(detail.get("trade_type") or "") or None,
                    symbol=norm_sym,
                    underlying_symbol=underlying,
                    action=str(detail.get("description") or "")[:64] or None,
                    quantity=(
                        abs(_dec(detail.get("quantity")))
                        if detail.get("quantity") is not None
                        else None
                    ),
                    price=_opt_dec(detail.get("price")),
                    net_value=amount,
                    commission=comm,
                    clearing_fees=ZERO,
                    regulatory_fees=ZERO,
                    executed_at=dt,
                )
            )
        return out[:limit]

    # ----------------------------------------------------------- market data
    async def get_option_chain(self, underlying: str) -> OptionChain:
        sym = _validate_underlying(underlying)
        payload = await self._client.get(
            "/markets/options/expirations",
            {"symbol": sym, "includeAllRoots": "true", "strikes": "true"},
            log_path="/markets/options/expirations",
        )
        exp_wrap = payload.get("expirations") if isinstance(payload, dict) else None
        exp_items: list[dict[str, Any]] = []
        if isinstance(exp_wrap, dict):
            if "expiration" in exp_wrap:
                exp_items = _as_list(exp_wrap.get("expiration"))
            elif "date" in exp_wrap:
                raw_dates = exp_wrap.get("date")
                if isinstance(raw_dates, list):
                    exp_items = [{"date": str(d)} for d in raw_dates if d]
                elif isinstance(raw_dates, str):
                    exp_items = [{"date": raw_dates}]

        today = datetime.now(UTC).date()
        exps: list[ChainExpiration] = []
        for item in exp_items:
            raw_date = str(item.get("date") or "").strip()
            if not raw_date:
                continue
            exp_date = date.fromisoformat(raw_date)
            strikes_wrap = item.get("strikes")
            raw_strikes: list[Any] = []
            if isinstance(strikes_wrap, dict):
                st_val = strikes_wrap.get("strike")
                if isinstance(st_val, list):
                    raw_strikes = st_val
                elif st_val is not None and st_val != "null":
                    raw_strikes = [st_val]

            strikes: list[ChainStrike] = []
            for rs in raw_strikes:
                st_dec = _opt_dec(rs)
                if st_dec is None or st_dec <= 0:
                    continue
                try:
                    c_occ = OccSymbol(sym, exp_date, OptionRight.CALL, st_dec.normalize())
                    p_occ = OccSymbol(sym, exp_date, OptionRight.PUT, st_dec.normalize())
                except InvalidOccSymbol:
                    continue
                strikes.append(
                    ChainStrike(
                        strike=st_dec,
                        call_symbol=c_occ.padded(),
                        put_symbol=p_occ.padded(),
                        call_streamer_symbol=c_occ.compact(),
                        put_streamer_symbol=p_occ.compact(),
                    )
                )

            # Fallback if strikes were omitted on `/expirations`: load `/markets/options/chains`
            if not strikes:
                chain_pay = await self._client.get(
                    "/markets/options/chains",
                    {"symbol": sym, "expiration": exp_date.isoformat(), "greeks": "false"},
                    log_path="/markets/options/chains",
                )
                opts_wrap = (
                    _as_dict(chain_pay.get("options")) if isinstance(chain_pay, dict) else {}
                )
                by_strike: dict[Decimal, dict[str, tuple[str, str]]] = {}
                for opt in _as_list(opts_wrap.get("option")):
                    st_dec = _opt_dec(opt.get("strike"))
                    raw_osym = str(opt.get("symbol") or "").strip().upper()
                    if st_dec is None or st_dec <= 0 or not raw_osym:
                        continue
                    try:
                        occ = OccSymbol.parse(raw_osym)
                    except InvalidOccSymbol:
                        continue
                    slot = by_strike.setdefault(st_dec, {})
                    slot[occ.right.value] = (occ.padded(), occ.compact())
                for st_dec, sides in sorted(by_strike.items()):
                    c_pair = sides.get("call")
                    p_pair = sides.get("put")
                    strikes.append(
                        ChainStrike(
                            strike=st_dec,
                            call_symbol=c_pair[0] if c_pair else None,
                            put_symbol=p_pair[0] if p_pair else None,
                            call_streamer_symbol=c_pair[1] if c_pair else None,
                            put_streamer_symbol=p_pair[1] if p_pair else None,
                        )
                    )

            strikes.sort(key=lambda s: s.strike)
            exps.append(
                ChainExpiration(
                    expiration=exp_date,
                    days_to_expiration=(exp_date - today).days,
                    expiration_type=str(item.get("expiration_type") or "standard"),
                    settlement_type=str(item.get("settlement_type") or "PM"),
                    strikes=tuple(strikes),
                )
            )
        exps.sort(key=lambda e: e.expiration)
        return OptionChain(
            underlying_symbol=sym,
            root_symbol=sym,
            shares_per_contract=100,
            expirations=tuple(exps),
        )

    async def get_option_contract(self, symbol: str) -> OptionContractInfo:
        try:
            occ = OccSymbol.parse(symbol)
        except InvalidOccSymbol as exc:
            raise BrokerError(str(exc)) from None
        payload = await self._client.get(
            "/markets/quotes",
            {"symbols": occ.compact(), "greeks": "true"},
            log_path="/markets/quotes",
        )
        quotes_wrap = payload.get("quotes") if isinstance(payload, dict) else None
        found = _as_list(quotes_wrap.get("quote") if isinstance(quotes_wrap, dict) else None)
        today = datetime.now(UTC).date()
        return OptionContractInfo(
            symbol=occ.padded(),
            underlying_symbol=occ.root,
            root_symbol=occ.root,
            expiration=occ.expiration,
            right=occ.right,
            strike=occ.strike,
            shares_per_contract=100,
            exercise_style="American",
            active=bool(found),
            streamer_symbol=occ.compact(),
            days_to_expiration=occ.days_to_expiration(today),
        )

    async def get_quote_stream_token(self) -> QuoteStreamToken:
        if self._client.environment is OptionsEnvironment.SANDBOX:
            raise BrokerNotSupported(
                "Tradier Sandbox uses REST market quotes "
                "(/markets/quotes & /markets/options/chains)."
            )
        payload = await self._client.post_form(
            "/markets/events/session", {}, log_path="/markets/events/session"
        )
        stream = payload.get("stream") if isinstance(payload, dict) else None
        sid = str((stream or {}).get("sessionid") or "").strip() if isinstance(stream, dict) else ""
        url = (
            str((stream or {}).get("url") or "wss://ws.tradier.com/v1/markets/events")
            if isinstance(stream, dict)
            else "wss://ws.tradier.com/v1/markets/events"
        )
        if not sid:
            raise BrokerError("Tradier stream session response missing sessionid")
        return QuoteStreamToken(
            token=sid,
            websocket_url=url,
            level="tradier_live",
            expires_at=datetime.now(UTC) + timedelta(minutes=5),
        )

    def _apply_quote_item_to_cache(
        self, q: dict[str, Any], cache: OptionsQuoteCache, now: datetime
    ) -> int:
        raw_sym = str(q.get("symbol") or "").strip().upper()
        if not raw_sym:
            return 0
        q_type = str(q.get("type") or "").lower()
        is_opt = q_type == "option"
        occ: OccSymbol | None = None
        if not is_opt:
            try:
                occ = OccSymbol.parse(raw_sym)
                is_opt = True
            except InvalidOccSymbol:
                is_opt = False
        else:
            try:
                occ = OccSymbol.parse(raw_sym)
            except InvalidOccSymbol:
                return 0

        if is_opt and occ is not None:
            greeks = _as_dict(q.get("greeks"))
            iv = (
                _opt_dec(greeks.get("mid_iv"))
                or _opt_dec(greeks.get("smv_vol"))
                or _opt_dec(greeks.get("ask_iv"))
            )
            q_ts = _opt_dt(q.get("bid_date")) or _opt_dt(q.get("ask_date")) or now
            # Tradier bid_date/ask_date may be epoch ms integers!
            if isinstance(q.get("ask_date"), (int, Decimal)) and int(q["ask_date"]) > 0:
                ms = int(q["ask_date"])
                q_ts = datetime.fromtimestamp(
                    ms / 1000.0 if ms > 10_000_000_000 else float(ms), tz=UTC
                )
                # In sandbox delayed data, clamp freshness timestamp to `now` when bid/ask exist
                if self._client.environment is OptionsEnvironment.SANDBOX:
                    q_ts = now
            cache.upsert_option_quote(
                occ.padded(),
                streamer_symbol=occ.compact(),
                bid=_opt_dec(q.get("bid")),
                ask=_opt_dec(q.get("ask")),
                bid_size=_opt_dec(q.get("bidsize")),
                ask_size=_opt_dec(q.get("asksize")),
                last=_opt_dec(q.get("last")),
                volume=_opt_dec(q.get("volume")),
                open_interest=_opt_dec(q.get("open_interest")),
                implied_volatility=iv,
                delta=_opt_dec(greeks.get("delta")),
                gamma=_opt_dec(greeks.get("gamma")),
                theta=_opt_dec(greeks.get("theta")),
                vega=_opt_dec(greeks.get("vega")),
                quote_ts=q_ts,
                greeks_ts=_opt_dt(greeks.get("updated_at")) or now,
                source="tradier",
            )
            return 1

        cache.upsert_underlying_quote(
            raw_sym,
            bid=_opt_dec(q.get("bid")),
            ask=_opt_dec(q.get("ask")),
            last=_opt_dec(q.get("last")),
            prev_close=_opt_dec(q.get("prevclose")),
            day_volume=_opt_dec(q.get("volume")),
            ts=now,
            source="tradier",
        )
        return 1

    async def refresh_market_snapshot(
        self,
        cache: OptionsQuoteCache,
        *,
        underlying_symbols: Sequence[str] = (),
        option_symbols: Sequence[str] = (),
        include_bars: bool = True,
        chain_underlying: str | None = None,
        chain_expiration: date | None = None,
    ) -> int:
        """Populate ``OptionsQuoteCache`` via Tradier REST quotes, chains+Greeks, and 5m bars."""
        now = datetime.now(UTC)
        applied = 0

        wire_syms: list[str] = []
        for u in dict.fromkeys(s.strip().upper() for s in underlying_symbols if s):
            wire_syms.append(u)
        for osym in option_symbols:
            try:
                wire_syms.append(OccSymbol.parse(osym).compact())
            except InvalidOccSymbol:
                continue

        for start_i in range(0, len(wire_syms), 80):
            batch = wire_syms[start_i : start_i + 80]
            payload = await self._client.get(
                "/markets/quotes",
                {"symbols": ",".join(batch), "greeks": "true"},
                log_path="/markets/quotes",
            )
            q_wrap = payload.get("quotes") if isinstance(payload, dict) else None
            for q in _as_list(q_wrap.get("quote") if isinstance(q_wrap, dict) else None):
                applied += self._apply_quote_item_to_cache(q, cache, now)

        if chain_underlying and chain_expiration is not None:
            csym = _validate_underlying(chain_underlying)
            cpay = await self._client.get(
                "/markets/options/chains",
                {
                    "symbol": csym,
                    "expiration": chain_expiration.isoformat(),
                    "greeks": "true",
                },
                log_path="/markets/options/chains",
            )
            o_wrap = cpay.get("options") if isinstance(cpay, dict) else None
            for opt in _as_list(o_wrap.get("option") if isinstance(o_wrap, dict) else None):
                opt_copy = dict(opt)
                opt_copy.setdefault("type", "option")
                applied += self._apply_quote_item_to_cache(opt_copy, cache, now)

        if include_bars and underlying_symbols:
            start_dt = (now - timedelta(days=3)).strftime("%Y-%m-%d %H:%M")
            for u in dict.fromkeys(s.strip().upper() for s in underlying_symbols if s):
                try:
                    tpay = await self._client.get(
                        "/markets/timesales",
                        {
                            "symbol": u,
                            "interval": "5min",
                            "start": start_dt,
                            "session_filter": "open",
                        },
                        log_path="/markets/timesales",
                    )
                except BrokerError:
                    continue
                series = tpay.get("series") if isinstance(tpay, dict) else None
                pts = _as_list(series.get("data") if isinstance(series, dict) else None)
                bars: list[UnderlyingBar] = []
                for pt in pts:
                    ts = _opt_dt(pt.get("time"))
                    if ts is None and pt.get("timestamp") is not None:
                        ts = datetime.fromtimestamp(int(pt["timestamp"]), tz=UTC)
                    o = _opt_dec(pt.get("open"))
                    h = _opt_dec(pt.get("high"))
                    lo = _opt_dec(pt.get("low"))
                    c = _opt_dec(pt.get("close") or pt.get("price"))
                    v = _dec(pt.get("volume"))
                    vw = _opt_dec(pt.get("vwap"))
                    if ts is None or o is None or h is None or lo is None or c is None or lo <= 0:
                        continue
                    bars.append(UnderlyingBar(u, ts, o, h, lo, c, max(ZERO, v), vw))
                if bars:
                    cache.put_bars(u, "5m", bars)
                    applied += len(bars)

        return applied

    # ---------------------------------------------------- M9 OMS order execution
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
        acct = validate_tradier_account_number(account_number)
        form = build_tradier_option_order_form(
            occ_symbol=occ_symbol,
            action=action,
            quantity=quantity,
            limit_price=limit_price,
            time_in_force=time_in_force,
            preview=True,
        )
        payload = await self._client.post_form(
            f"/accounts/{acct}/orders",
            form,
            log_path="/accounts/{acct}/orders?preview=true",
        )
        return parse_tradier_preview_response(payload)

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
        acct = validate_tradier_account_number(account_number)
        occ = OccSymbol.parse(occ_symbol)
        form = build_tradier_option_order_form(
            occ_symbol=occ_symbol,
            action=action,
            quantity=quantity,
            limit_price=limit_price,
            time_in_force=time_in_force,
            client_order_id=client_order_id,
            preview=False,
        )
        payload = await self._client.post_form(
            f"/accounts/{acct}/orders",
            form,
            log_path="/accounts/{acct}/orders",
        )
        order_wrap = payload.get("order") if isinstance(payload, dict) else None
        if not isinstance(order_wrap, dict) or not order_wrap.get("id"):
            raise BrokerError("Tradier order submission response missing order id")
        oid = str(order_wrap["id"]).strip()
        raw_st = str(order_wrap.get("status") or "ok").lower()
        if raw_st in {"rejected", "error"}:
            return BrokerOrderSnapshot(
                broker_order_id=oid,
                client_order_id=client_order_id,
                occ_symbol=occ.padded(),
                action=action,
                status=OptionsOrderStatus.REJECTED,
                quantity=quantity,
                filled_quantity=0,
                limit_price=limit_price,
                rejection_reason=str(order_wrap.get("reason_description") or raw_st)[:240],
                updated_at=datetime.now(UTC),
                raw={"id": oid, "status": raw_st},
            )
        try:
            return await self.get_order(acct, oid, fallback_client_id=client_order_id)
        except BrokerError:
            return BrokerOrderSnapshot(
                broker_order_id=oid,
                client_order_id=client_order_id,
                occ_symbol=occ.padded(),
                action=action,
                status=OptionsOrderStatus.SUBMITTED,
                quantity=quantity,
                filled_quantity=0,
                limit_price=limit_price,
                updated_at=datetime.now(UTC),
                raw={"id": oid, "status": raw_st},
            )

    async def replace_order(
        self,
        account_number: str,
        broker_order_id: str,
        *,
        quantity: int,
        limit_price: Decimal,
        time_in_force: OptionsTimeInForce = OptionsTimeInForce.DAY,
    ) -> BrokerOrderSnapshot:
        acct = validate_tradier_account_number(account_number)
        oid = broker_order_id.strip()
        if not oid:
            raise BrokerError("missing broker_order_id")
        if quantity <= 0 or limit_price <= 0:
            raise BrokerError("quantity and limit_price must be positive")
        dur = _tradier_duration(time_in_force)
        await self._client.put_form(
            f"/accounts/{acct}/orders/{quote(oid, safe='')}",
            {"type": "limit", "duration": dur, "price": str(limit_price)},
            log_path="/accounts/{acct}/orders/{id}",
        )
        return await self.get_order(acct, oid)

    async def cancel_order(self, account_number: str, broker_order_id: str) -> BrokerOrderSnapshot:
        acct = validate_tradier_account_number(account_number)
        oid = broker_order_id.strip()
        if not oid:
            raise BrokerError("missing broker_order_id")
        await self._client.delete(
            f"/accounts/{acct}/orders/{quote(oid, safe='')}",
            log_path="/accounts/{acct}/orders/{id}",
        )
        snap = await self.get_order(acct, oid)
        if snap.status in {OptionsOrderStatus.ACCEPTED, OptionsOrderStatus.SUBMITTED}:
            return BrokerOrderSnapshot(
                broker_order_id=snap.broker_order_id,
                client_order_id=snap.client_order_id,
                occ_symbol=snap.occ_symbol,
                action=snap.action,
                status=OptionsOrderStatus.CANCELED,
                quantity=snap.quantity,
                filled_quantity=snap.filled_quantity,
                limit_price=snap.limit_price,
                avg_fill_price=snap.avg_fill_price,
                fees=snap.fees,
                updated_at=datetime.now(UTC),
                raw=snap.raw,
            )
        return snap

    async def get_order(
        self,
        account_number: str,
        broker_order_id: str,
        *,
        fallback_client_id: str | None = None,
    ) -> BrokerOrderSnapshot:
        acct = validate_tradier_account_number(account_number)
        oid = broker_order_id.strip()
        if not oid:
            raise BrokerError("missing broker_order_id")
        payload = await self._client.get(
            f"/accounts/{acct}/orders/{quote(oid, safe='')}",
            {"includeTags": "true"},
            log_path="/accounts/{acct}/orders/{id}",
        )
        order_obj = payload.get("order") if isinstance(payload, dict) else None
        if not isinstance(order_obj, dict):
            raise BrokerError("Tradier order detail missing 'order' object")
        return parse_tradier_order(order_obj, fallback_client_id=fallback_client_id)

    async def list_orders(
        self, account_number: str, *, limit: int = 100
    ) -> list[BrokerOrderSnapshot]:
        acct = validate_tradier_account_number(account_number)
        payload = await self._client.get(
            f"/accounts/{acct}/orders",
            {"includeTags": "true"},
            log_path="/accounts/{acct}/orders",
        )
        orders_wrap = payload.get("orders") if isinstance(payload, dict) else None
        items = _as_list(orders_wrap.get("order") if isinstance(orders_wrap, dict) else None)
        out: list[BrokerOrderSnapshot] = []
        for item in items[: max(1, limit)]:
            try:
                out.append(parse_tradier_order(item))
            except BrokerError:
                continue
        return out


def _tradier_duration(tif: OptionsTimeInForce) -> str:
    if tif is OptionsTimeInForce.DAY:
        return "day"
    if tif is OptionsTimeInForce.GTC:
        return "gtc"
    raise BrokerRejected("Tradier equity options support DAY or GTC limit durations.")


def build_tradier_option_order_form(
    *,
    occ_symbol: str,
    action: OptionsOrderAction,
    quantity: int,
    limit_price: Decimal,
    time_in_force: OptionsTimeInForce = OptionsTimeInForce.DAY,
    client_order_id: str | None = None,
    preview: bool = False,
) -> dict[str, str]:
    """Construct a single-leg long-only Equity Option Limit form payload for Tradier v1."""
    try:
        occ = OccSymbol.parse(occ_symbol)
    except InvalidOccSymbol as exc:
        raise BrokerError(str(exc)) from None
    if quantity <= 0 or limit_price <= 0:
        raise BrokerError("quantity and limit_price must be positive")
    if action not in {OptionsOrderAction.BUY_TO_OPEN, OptionsOrderAction.SELL_TO_CLOSE}:
        raise BrokerError(f"prohibited options action: {action}")

    form: dict[str, str] = {
        "class": "option",
        "symbol": occ.root,
        "option_symbol": occ.compact(),
        "side": action.value,
        "quantity": str(quantity),
        "type": "limit",
        "price": str(limit_price),
        "duration": _tradier_duration(time_in_force),
    }
    if preview:
        form["preview"] = "true"
    elif client_order_id:
        clean_tag = re.sub(r"[^A-Za-z0-9\-]", "-", client_order_id)[:255]
        form["tag"] = clean_tag
    return form


def parse_tradier_preview_response(payload: Any) -> BrokerDryRunResult:
    order_obj = (payload.get("order") if isinstance(payload, dict) else None) or {}
    if not isinstance(order_obj, dict):
        order_obj = {}
    raw_status = str(order_obj.get("status") or "ok")
    approved = raw_status.lower() in {"ok", "open", "pending"}
    comm = abs(_dec(order_obj.get("commission")))
    fees = abs(_dec(order_obj.get("fees")))
    total_fees = comm + fees
    bp_eff = (
        abs(_dec(order_obj.get("order_cost") or order_obj.get("cost")))
        if (order_obj.get("order_cost") is not None or order_obj.get("cost") is not None)
        else None
    )
    warnings: list[str] = []
    if order_obj.get(" warnings"):
        warnings.append(str(order_obj.get(" warnings")))
    if order_obj.get("result") is False and order_obj.get("reason_description"):
        approved = False
        warnings.append(str(order_obj.get("reason_description")))
    return BrokerDryRunResult(
        approved=approved,
        estimated_fees=total_fees,
        buying_power_effect=bp_eff,
        warnings=tuple(warnings),
        raw={"status": raw_status, "strategy": order_obj.get("strategy")},
    )


def _map_tradier_status(raw_status: str, qty: int, filled: int) -> OptionsOrderStatus:
    st = raw_status.strip().lower()
    if st == "filled":
        return OptionsOrderStatus.FILLED
    if st == "partially_filled":
        return OptionsOrderStatus.PARTIALLY_FILLED
    if st in {"canceled", "cancelled"}:
        return OptionsOrderStatus.CANCELED
    if st in {"rejected", "error"}:
        return OptionsOrderStatus.REJECTED
    if st in {"expired", "calculated"}:
        return OptionsOrderStatus.EXPIRED
    if st in {"open", "pending"}:
        return (
            OptionsOrderStatus.PARTIALLY_FILLED if 0 < filled < qty else OptionsOrderStatus.ACCEPTED
        )
    return OptionsOrderStatus.SUBMITTED


def parse_tradier_order(
    data: dict[str, Any], *, fallback_client_id: str | None = None
) -> BrokerOrderSnapshot:
    oid = str(data.get("id") or "").strip()
    if not oid:
        raise BrokerError("Tradier order missing id")
    cls = str(data.get("class") or "").lower()
    raw_opt_sym = str(data.get("option_symbol") or "").strip().upper()
    if cls and cls != "option" and not raw_opt_sym:
        raise BrokerError("non-single-leg-option Tradier order")
    try:
        occ = OccSymbol.parse(raw_opt_sym or str(data.get("symbol") or ""))
    except InvalidOccSymbol as exc:
        raise BrokerError(f"invalid OCC symbol on Tradier order: {exc}") from None

    side_raw = str(data.get("side") or "").strip().lower()
    if side_raw == "buy_to_open":
        action = OptionsOrderAction.BUY_TO_OPEN
    elif side_raw == "sell_to_close":
        action = OptionsOrderAction.SELL_TO_CLOSE
    else:
        raise BrokerError(f"unsupported Tradier option side: {side_raw}")

    qty = max(1, int(_dec(data.get("quantity"), Decimal(1))))
    exec_qty = max(0, int(_dec(data.get("exec_quantity"), ZERO)))
    rem_qty = _opt_dec(data.get("remaining_quantity"))
    if exec_qty == 0 and rem_qty is not None and int(rem_qty) < qty:
        exec_qty = max(0, qty - int(rem_qty))
    raw_status = str(data.get("status") or "pending")
    if raw_status.strip().lower() == "filled" and exec_qty == 0:
        exec_qty = qty

    status = _map_tradier_status(raw_status, qty, exec_qty)
    limit_px = _dec(data.get("price") or data.get("avg_fill_price"), Decimal("0.01"))
    avg_fill = _opt_dec(data.get("avg_fill_price"))
    if avg_fill is not None and avg_fill <= 0:
        avg_fill = None
    tag = str(data.get("tag") or "").strip() or fallback_client_id
    rej_reason = str(data.get("reason_description") or "").strip() or None
    upd_dt = _opt_dt(data.get("transaction_date") or data.get("create_date")) or datetime.now(UTC)

    return BrokerOrderSnapshot(
        broker_order_id=oid,
        client_order_id=tag,
        occ_symbol=occ.padded(),
        action=action,
        status=status,
        quantity=qty,
        filled_quantity=min(qty, exec_qty),
        limit_price=max(Decimal("0.01"), limit_px),
        avg_fill_price=avg_fill,
        fees=ZERO,
        rejection_reason=rej_reason,
        updated_at=upd_dt,
        raw={"id": oid, "status": raw_status},
    )
