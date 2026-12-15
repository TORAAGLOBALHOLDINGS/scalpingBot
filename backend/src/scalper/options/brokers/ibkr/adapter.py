"""Interactive Brokers (IBKR) Client Portal / Web API ``BrokerAdapter`` + OMS live order
executor + REST market-data loader.

Translates IBKR Client Portal Web API v1 JSON payloads (``conid``-addressed security definitions,
two-sided market-data snapshots + Greeks, portfolio summaries/positions, and ``/iserver/account``
single-leg limit orders) into broker-agnostic domain dataclasses with canonical 21-char padded
OCC option symbols and ``Decimal``-only arithmetic.
"""

from __future__ import annotations

import calendar
import re
from collections.abc import Sequence
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import quote

import httpx

from scalper.options.brokers.base import (
    BrokerAccount,
    BrokerAuthError,
    BrokerBalances,
    BrokerCredentials,
    BrokerError,
    BrokerPosition,
    BrokerRejected,
    BrokerTransaction,
    ChainExpiration,
    ChainStrike,
    OptionChain,
    OptionContractInfo,
    QuoteStreamToken,
)
from scalper.options.brokers.ibkr.client import IbkrClient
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
_PRICE_CLEAN_RE = re.compile(r"[^0-9.\-]")
_DESC_OPT_RE = re.compile(
    r"^(?P<root>[A-Z]{1,6})\s+"
    r"(?:(?P<d1>\d{1,2})(?P<m1>[A-Z]{3})(?P<y1>\d{2,4})"
    r"|(?P<m2>[A-Z]{3})\s*(?P<d2>\d{1,2})?\s*['']?(?P<y2>\d{2,4})"
    r"|(?P<ymd>\d{8}))\s+"
    r"(?P<strike>\d+(?:\.\d+)?)\s*"
    r"(?P<right>C|P|CALL|PUT)\b",
    re.IGNORECASE,
)
_UNSAFE_REPLY_KEYWORDS = (
    "margin deficit",
    "insufficient",
    "naked",
    "uncovered",
    "short option",
    "exceeds equity",
)

ZERO = Decimal(0)
HUNDRED = Decimal(100)

_MONTH_NUMS: dict[str, int] = {
    "JAN": 1,
    "FEB": 2,
    "MAR": 3,
    "APR": 4,
    "MAY": 5,
    "JUN": 6,
    "JUL": 7,
    "AUG": 8,
    "SEP": 9,
    "OCT": 10,
    "NOV": 11,
    "DEC": 12,
}
_MONTH_ABBR: dict[int, str] = {v: k for k, v in _MONTH_NUMS.items()}

# IBKR Client Portal /iserver/marketdata/snapshot field codes:
# 31=Last, 84=Bid, 85=AskSize, 86=Ask, 87=Volume, 88=BidSize, 7282=AvgVolume,
# 7308=Delta, 7309=Gamma, 7310=Theta, 7311=Vega, 7633=IV%, 7638=OpenInterest, 7741=PriorClose
SNAPSHOT_FIELDS = "31,84,85,86,87,88,7282,7308,7309,7310,7311,7633,7638,7741"


def validate_ibkr_account_number(account_number: str) -> str:
    cleaned = account_number.strip().upper()
    if not _ACCT_RE.match(cleaned):
        raise BrokerError("invalid IBKR account number format")
    return cleaned


def _validate_underlying(symbol: str) -> str:
    cleaned = symbol.strip().upper()
    if not _SYM_RE.match(cleaned):
        raise BrokerError("invalid underlying symbol")
    return cleaned


def _clean_numeric_str(val: Any) -> str | None:
    if val is None or val == "" or val == "null" or isinstance(val, bool):
        return None
    if isinstance(val, (int, Decimal)):
        return str(val)
    raw = str(val).strip()
    if not raw or raw.upper() in {"N/A", "NAN", "NULL", "NONE"}:
        return None
    # Strip IBKR prefixes like 'C' (closing price), 'H' (halted), '$' or ',' or '%'.
    multiplier = Decimal(1)
    if raw.endswith("K") or raw.endswith("k"):
        multiplier = Decimal(1_000)
        raw = raw[:-1]
    elif raw.endswith("M") or raw.endswith("m"):
        multiplier = Decimal(1_000_000)
        raw = raw[:-1]
    elif raw.endswith("B") or raw.endswith("b"):
        multiplier = Decimal(1_000_000_000)
        raw = raw[:-1]
    cleaned = _PRICE_CLEAN_RE.sub("", raw)
    if not cleaned or cleaned in {"-", ".", "-."}:
        return None
    try:
        dec = Decimal(cleaned) * multiplier
    except InvalidOperation:
        return None
    return str(dec) if dec.is_finite() else None


def _dec(val: Any, default: Decimal = ZERO) -> Decimal:
    cleaned = _clean_numeric_str(val)
    if cleaned is None:
        return default
    try:
        d = Decimal(cleaned)
    except InvalidOperation:
        return default
    return d if d.is_finite() else default


def _opt_dec(val: Any) -> Decimal | None:
    cleaned = _clean_numeric_str(val)
    if cleaned is None:
        return None
    try:
        d = Decimal(cleaned)
    except InvalidOperation:
        return None
    return d if d.is_finite() else None


def _parse_iv(val: Any) -> Decimal | None:
    """Normalize IBKR field 7633 (e.g. ``'28.4%'`` or ``0.284``) into decimal IV (``0.284``)."""
    if val is None:
        return None
    raw_txt = str(val).strip()
    d = _opt_dec(val)
    if d is None or d <= 0:
        return None
    if "%" in raw_txt or d > Decimal("3"):
        return (d / HUNDRED).quantize(Decimal("0.0001"))
    return d


def _opt_dt(val: Any) -> datetime | None:
    if val is None or val == "" or val == "null":
        return None
    if isinstance(val, (int, Decimal)):
        num = int(val)
        if num <= 0:
            return None
        sec = num / 1000.0 if num > 10_000_000_000 else float(num)
        return datetime.fromtimestamp(sec, tz=UTC)
    if isinstance(val, str):
        txt = val.strip()
        if txt.isdigit():
            num = int(txt)
            if len(txt) == 8:
                try:
                    d = datetime.strptime(txt, "%Y%m%d").replace(tzinfo=UTC)
                    return d
                except ValueError:
                    return None
            sec = num / 1000.0 if num > 10_000_000_000 else float(num)
            return datetime.fromtimestamp(sec, tz=UTC)
        # IBKR trade_time format: YYYYMMDD-HH:MM:SS or YYMMDDHHMMSS
        for fmt in ("%Y%m%d-%H:%M:%S", "%y%m%d%H%M%S", "%Y-%m-%d %H:%M:%S"):
            try:
                return datetime.strptime(txt, fmt).replace(tzinfo=UTC)
            except ValueError:
                pass
        if txt.endswith("Z"):
            txt = txt[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(txt)
            return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)
        except ValueError:
            return None
    return None


def _parse_yyyymmdd(raw: Any) -> date | None:
    if not raw:
        return None
    txt = str(raw).strip()
    if len(txt) == 8 and txt.isdigit():
        try:
            return date(int(txt[:4]), int(txt[4:6]), int(txt[6:8]))
        except ValueError:
            return None
    try:
        return date.fromisoformat(txt[:10])
    except ValueError:
        return None


def _third_friday(year: int, month: int) -> date:
    cal = calendar.monthcalendar(year, month)
    fridays = [week[calendar.FRIDAY] for week in cal if week[calendar.FRIDAY] != 0]
    return date(year, month, fridays[2])


def format_ibkr_month(exp: date) -> str:
    return f"{_MONTH_ABBR[exp.month]}{str(exp.year)[-2:]}"


def parse_ibkr_month_token(token: str) -> tuple[int, int] | None:
    cleaned = token.strip().upper()
    if len(cleaned) < 5:
        return None
    m_num = _MONTH_NUMS.get(cleaned[:3])
    if m_num is None:
        return None
    yr_raw = cleaned[3:]
    if not yr_raw.isdigit():
        return None
    yr = int(yr_raw)
    if yr < 100:
        yr += 2000
    return yr, m_num


def parse_occ_from_ibkr_fields(item: dict[str, Any]) -> OccSymbol | None:
    """Reconstruct a canonical ``OccSymbol`` from IBKR position, order, trade, or secdef dicts."""
    # 1. Direct OCC string on localSymbol / symbol / contractDesc / ticker
    for key in ("localSymbol", "option_symbol", "contractDesc", "symbol", "ticker"):
        cand = str(item.get(key) or "").strip().upper()
        if len(cand) >= 15:
            try:
                return OccSymbol.parse(cand)
            except InvalidOccSymbol:
                pass

    # 2. Structured fields (undSym + expiry/maturityDate + right/putOrCall + strike)
    root = (
        str(
            item.get("undSym")
            or item.get("underlyingSymbol")
            or item.get("underlying")
            or item.get("ticker")
            or item.get("symbol")
            or ""
        )
        .strip()
        .upper()
    )
    exp_date = _parse_yyyymmdd(
        item.get("expiry") or item.get("maturityDate") or item.get("lastTradingDay")
    )
    right_raw = str(item.get("putOrCall") or item.get("right") or "").strip().upper()
    strike_dec = _opt_dec(item.get("strike"))
    if root and exp_date is not None and strike_dec is not None and strike_dec > 0:
        if right_raw in {"C", "CALL"}:
            try:
                return OccSymbol(root, exp_date, OptionRight.CALL, strike_dec.normalize())
            except InvalidOccSymbol:
                pass
        elif right_raw in {"P", "PUT"}:
            try:
                return OccSymbol(root, exp_date, OptionRight.PUT, strike_dec.normalize())
            except InvalidOccSymbol:
                pass

    # 3. Human-readable IBKR contract description (e.g. "F 31DEC26 11.0 C" or "SPY DEC26 585 CALL")
    for desc_key in (
        "contractDesc",
        "description1",
        "contract_description_1",
        "orderDesc",
        "companyName",
    ):
        desc = " ".join(str(item.get(desc_key) or "").upper().split())
        if not desc:
            continue
        m = _DESC_OPT_RE.match(desc)
        if not m:
            continue
        d_root = m.group("root")
        d_strike = _opt_dec(m.group("strike"))
        d_right = OptionRight.CALL if m.group("right").upper().startswith("C") else OptionRight.PUT
        d_exp: date | None = None
        if m.group("ymd"):
            d_exp = _parse_yyyymmdd(m.group("ymd"))
        elif m.group("m1") and m.group("d1") and m.group("y1"):
            mn = _MONTH_NUMS.get(m.group("m1").upper())
            yr = int(m.group("y1"))
            if yr < 100:
                yr += 2000
            if mn is not None:
                try:
                    d_exp = date(yr, mn, int(m.group("d1")))
                except ValueError:
                    d_exp = None
        elif m.group("m2") and m.group("y2"):
            mn = _MONTH_NUMS.get(m.group("m2").upper())
            yr = int(m.group("y2"))
            if yr < 100:
                yr += 2000
            if mn is not None:
                if m.group("d2"):
                    try:
                        d_exp = date(yr, mn, int(m.group("d2")))
                    except ValueError:
                        d_exp = None
                else:
                    d_exp = _third_friday(yr, mn)
        if d_root and d_exp is not None and d_strike is not None and d_strike > 0:
            try:
                return OccSymbol(d_root, d_exp, d_right, d_strike.normalize())
            except InvalidOccSymbol:
                continue
    return None


def _classify_ibkr_account_type(item: dict[str, Any]) -> OptionsAccountType | None:
    raw = " ".join(
        str(item.get(k) or "") for k in ("type", "tradingType", "accountType", "ibEntity")
    ).upper()
    if "CASH" in raw:
        return OptionsAccountType.CASH
    if "MARGIN" in raw or "MGN" in raw or "PMRGN" in raw:
        return OptionsAccountType.MARGIN
    return None


def _summary_field(summary: dict[str, Any], key: str) -> Decimal | None:
    node = summary.get(key)
    if isinstance(node, dict):
        return _opt_dec(node.get("amount"))
    return _opt_dec(node)


def _summary_str(summary: dict[str, Any], key: str) -> str:
    node = summary.get(key)
    if isinstance(node, dict):
        return str(node.get("value") or "")
    return str(node or "")


class IbkrAdapter:
    """Interactive Brokers Client Portal Web API v1 ``BrokerAdapter`` + OMS live executor."""

    def __init__(
        self,
        environment: OptionsEnvironment,
        credentials: BrokerCredentials,
        *,
        base_url: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        rate_per_sec: float = 5.0,
        backoff_base: float = 0.25,
    ) -> None:
        self._client = IbkrClient(
            environment,
            credentials,
            base_url=base_url,
            transport=transport,
            rate_per_sec=rate_per_sec,
            backoff_base=backoff_base,
        )
        self._underlying_conids: dict[str, int] = {}
        self._conid_to_underlying: dict[int, str] = {}
        self._underlying_months: dict[str, tuple[str, ...]] = {}
        self._occ_to_conid: dict[str, int] = {}
        self._conid_to_occ: dict[int, str] = {}
        self._iserver_primed: bool = False

    def rotated_refresh_token(self) -> str | None:
        return self._client.rotated_refresh_token()

    async def close(self) -> None:
        await self._client.close()

    def _register_option_conid(self, occ: OccSymbol, conid: int) -> None:
        if conid > 0:
            padded = occ.padded()
            self._occ_to_conid[padded] = conid
            self._conid_to_occ[conid] = padded

    async def _ensure_authenticated(self) -> None:
        status = await self._client.get("/iserver/auth/status", log_path="/iserver/auth/status")
        authed = bool(isinstance(status, dict) and status.get("authenticated"))
        if not authed:
            reinit = await self._client.post_json(
                "/iserver/auth/ssodh/init",
                {"publish": True, "compete": True},
                log_path="/iserver/auth/ssodh/init",
                safe_to_retry=True,
            )
            authed = bool(isinstance(reinit, dict) and reinit.get("authenticated"))
        if not authed:
            raise BrokerAuthError(
                "IBKR Client Portal session is not authenticated. Re-authenticate your IBKR "
                "Web API token or Client Portal Gateway session."
            )

    async def _prime_iserver_accounts(self) -> None:
        if self._iserver_primed:
            return
        await self._ensure_authenticated()
        await self._client.get("/iserver/accounts", log_path="/iserver/accounts")
        self._iserver_primed = True

    # ---------------------------------------------------------------- accounts
    async def list_accounts(self) -> list[BrokerAccount]:
        await self._prime_iserver_accounts()
        payload = await self._client.get("/portfolio/accounts", log_path="/portfolio/accounts")
        raw_list = payload if isinstance(payload, list) else []
        out: list[BrokerAccount] = []
        for item in raw_list:
            if not isinstance(item, dict):
                continue
            acct_id = str(item.get("accountId") or item.get("id") or "").strip().upper()
            if not acct_id:
                continue
            acct_status = str(item.get("accountStatus") or "OPEN").strip().upper()
            is_paper = acct_id.startswith(("DU", "DF")) or bool(item.get("isPaper"))
            # Prevent live U-accounts from being used when SANDBOX (Paper) environment is chosen
            if self._client.environment is OptionsEnvironment.SANDBOX and not is_paper:
                continue
            nick = (
                str(
                    item.get("accountAlias")
                    or item.get("displayName")
                    or item.get("accountTitle")
                    or ""
                ).strip()
                or None
            )
            out.append(
                BrokerAccount(
                    account_number=acct_id,
                    account_type=_classify_ibkr_account_type(item),
                    nickname=nick,
                    is_closed=(acct_status in {"CLOSED", "CLOSING", "INACTIVE"}),
                    options_level=str(item.get("optionsLevel") or "") or None,
                    details={
                        "trading_type": item.get("tradingType"),
                        "currency": item.get("currency", "USD"),
                        "brokerage_access": bool(item.get("brokerageAccess", True)),
                        "is_paper": is_paper,
                    },
                )
            )
        return out

    async def get_balances(self, account_number: str) -> BrokerBalances:
        acct = validate_ibkr_account_number(account_number)
        payload = await self._client.get(
            f"/portfolio/{acct}/summary",
            log_path="/portfolio/{acct}/summary",
        )
        s = payload if isinstance(payload, dict) else {}

        total_cash = _summary_field(s, "totalcashvalue")
        if total_cash is None:
            total_cash = _summary_field(s, "cashbalance") or ZERO
        settled_cash = _summary_field(s, "settledcash")
        if settled_cash is None:
            settled_cash = total_cash
        net_liq = _summary_field(s, "netliquidation")
        if net_liq is None:
            net_liq = total_cash
        avail_funds = _summary_field(s, "availablefunds")
        buying_power = _summary_field(s, "buyingpower")

        acct_type_str = _summary_str(s, "accounttype").upper()
        is_cash = "CASH" in acct_type_str or (
            buying_power is not None
            and total_cash > ZERO
            and buying_power <= total_cash * Decimal("1.05")
        )

        settled_clamped = max(ZERO, min(total_cash, settled_cash))
        if is_cash:
            deriv_bp = (
                min(avail_funds, settled_clamped) if avail_funds is not None else settled_clamped
            )
            eq_bp = buying_power if buying_power is not None else settled_clamped
            withdrawable = settled_clamped
        else:
            deriv_bp = (
                avail_funds
                if avail_funds is not None
                else (buying_power if buying_power is not None else total_cash)
            )
            eq_bp = buying_power if buying_power is not None else deriv_bp
            withdrawable = settled_clamped

        pending_cash = settled_cash - total_cash
        raw_flat: dict[str, str] = {}
        for k, v in s.items():
            if isinstance(v, dict) and v.get("amount") is not None:
                raw_flat[k] = str(v.get("amount"))
            elif isinstance(v, dict) and v.get("value") is not None:
                raw_flat[k] = str(v.get("value"))
            elif v is not None and not isinstance(v, (dict, list)):
                raw_flat[k] = str(v)

        return BrokerBalances(
            account_number=acct,
            cash_balance=total_cash,
            net_liquidating_value=net_liq,
            derivative_buying_power=max(ZERO, deriv_bp),
            equity_buying_power=max(ZERO, eq_bp),
            cash_available_to_withdraw=max(ZERO, withdrawable),
            pending_cash=pending_cash,
            fetched_at=datetime.now(UTC),
            environment=self._client.environment,
            raw=raw_flat,
        )

    async def get_positions(self, account_number: str) -> list[BrokerPosition]:
        acct = validate_ibkr_account_number(account_number)
        payload = await self._client.get(
            f"/portfolio/{acct}/positions/0",
            log_path="/portfolio/{acct}/positions/0",
        )
        items = payload if isinstance(payload, list) else []
        out: list[BrokerPosition] = []
        for p in items:
            if not isinstance(p, dict):
                continue
            qty_signed = _dec(p.get("position"))
            qty_abs = abs(qty_signed)
            direction = "long" if qty_signed > 0 else ("short" if qty_signed < 0 else "zero")
            asset_cls = str(p.get("assetClass") or p.get("secType") or "").strip().upper()
            mult = _dec(p.get("multiplier"), HUNDRED if asset_cls == "OPT" else Decimal(1))
            if mult <= 0:
                mult = HUNDRED if asset_cls == "OPT" else Decimal(1)

            occ = parse_occ_from_ibkr_fields(p) if asset_cls in {"OPT", ""} else None
            if occ is not None:
                norm_sym = occ.padded()
                inst_type = "Equity Option"
                underlying = occ.root
                conid_raw = int(_dec(p.get("conid")))
                self._register_option_conid(occ, conid_raw)
                exp_dt: datetime | None = datetime(
                    occ.expiration.year,
                    occ.expiration.month,
                    occ.expiration.day,
                    21,
                    0,
                    tzinfo=UTC,
                )
            else:
                raw_sym = (
                    str(p.get("ticker") or p.get("contractDesc") or p.get("symbol") or "")
                    .strip()
                    .upper()
                )
                if not raw_sym:
                    continue
                norm_sym = raw_sym
                inst_type = "Equity Option" if asset_cls == "OPT" else "Equity"
                underlying = str(p.get("undSym") or raw_sym).strip().upper()
                exp_dt = None

            avg_px = _opt_dec(p.get("avgPrice"))
            if avg_px is None:
                avg_cost = _opt_dec(p.get("avgCost"))
                if avg_cost is not None and mult > 0:
                    avg_px = (
                        (abs(avg_cost) / mult).quantize(Decimal("0.0001"))
                        if inst_type == "Equity Option"
                        else abs(avg_cost)
                    )

            out.append(
                BrokerPosition(
                    symbol=norm_sym,
                    instrument_type=inst_type,
                    underlying_symbol=underlying,
                    quantity=qty_abs,
                    direction=direction,
                    average_open_price=avg_px,
                    close_price=_opt_dec(p.get("mktPrice")),
                    multiplier=mult,
                    expires_at=exp_dt,
                )
            )
        return out

    async def get_transactions(
        self, account_number: str, *, start: date, end: date, limit: int = 250
    ) -> list[BrokerTransaction]:
        acct = validate_ibkr_account_number(account_number)
        await self._prime_iserver_accounts()
        span_days = max(1, min(30, (end - start).days + 2))
        payload = await self._client.get(
            "/iserver/account/trades",
            {"days": span_days, "accountId": acct},
            log_path="/iserver/account/trades",
        )
        trades = payload if isinstance(payload, list) else []
        out: list[BrokerTransaction] = []
        for idx, tr in enumerate(trades):
            if not isinstance(tr, dict):
                continue
            tr_acct = str(tr.get("account") or tr.get("accountCode") or acct).strip().upper()
            if tr_acct and tr_acct != acct:
                continue
            dt = _opt_dt(tr.get("trade_time_r") or tr.get("trade_time"))
            if dt is not None and not (start <= dt.date() <= end):
                continue

            sec_type = str(tr.get("sec_type") or "").strip().upper()
            conid = int(_dec(tr.get("conid")))
            occ: OccSymbol | None = None
            if conid in self._conid_to_occ:
                occ = OccSymbol.parse(self._conid_to_occ[conid])
            elif sec_type in {"OPT", ""}:
                occ = parse_occ_from_ibkr_fields(tr)

            if occ is not None:
                norm_sym: str | None = occ.padded()
                underlying: str | None = occ.root
                self._register_option_conid(occ, conid)
            else:
                raw_s = str(tr.get("symbol") or "").strip().upper() or None
                norm_sym = raw_s
                underlying = raw_s

            side_raw = str(tr.get("side") or "").strip().upper()
            is_buy = side_raw in {"B", "BOT", "BUY"}
            qty = _opt_dec(tr.get("size") or tr.get("quantity"))
            px = _opt_dec(tr.get("price"))
            comm = abs(_dec(tr.get("commission")))
            raw_net = _opt_dec(tr.get("net_amount"))
            if raw_net is not None:
                net_val = -abs(raw_net) if is_buy else abs(raw_net)
            elif qty is not None and px is not None:
                mult = HUNDRED if (occ is not None or sec_type == "OPT") else Decimal(1)
                gross = abs(qty) * px * mult
                net_val = -(gross + comm) if is_buy else (gross - comm)
            else:
                net_val = ZERO

            out.append(
                BrokerTransaction(
                    transaction_id=str(
                        tr.get("execution_id") or tr.get("order_ref") or f"ibkr-{idx}"
                    ),
                    transaction_type="Trade",
                    transaction_sub_type=sec_type or None,
                    symbol=norm_sym,
                    underlying_symbol=underlying,
                    action="Buy" if is_buy else ("Sell" if side_raw else None),
                    quantity=abs(qty) if qty is not None else None,
                    price=px,
                    net_value=net_val,
                    commission=comm,
                    clearing_fees=ZERO,
                    regulatory_fees=ZERO,
                    executed_at=dt,
                )
            )
            if len(out) >= limit:
                break
        return out

    # ----------------------------------------------------------- secdef helpers
    async def _resolve_underlying(self, symbol: str) -> tuple[int, tuple[str, ...]]:
        sym = _validate_underlying(symbol)
        if sym in self._underlying_conids and sym in self._underlying_months:
            return self._underlying_conids[sym], self._underlying_months[sym]

        await self._ensure_authenticated()
        payload = await self._client.get(
            "/iserver/secdef/search",
            {"symbol": sym, "secType": "STK"},
            log_path="/iserver/secdef/search",
        )
        records = payload if isinstance(payload, list) else []
        chosen: dict[str, Any] | None = None
        for rec in records:
            if not isinstance(rec, dict):
                continue
            rec_sym = str(rec.get("symbol") or "").strip().upper()
            if rec_sym == sym and _dec(rec.get("conid")) > 0:
                chosen = rec
                break
        if chosen is None:
            for rec in records:
                if isinstance(rec, dict) and _dec(rec.get("conid")) > 0:
                    chosen = rec
                    break
        if chosen is None:
            raise BrokerError(f"IBKR security definition not found for underlying {sym}")

        u_conid = int(_dec(chosen.get("conid")))
        months: list[str] = []
        sections = chosen.get("sections")
        if isinstance(sections, list):
            for sec in sections:
                if not isinstance(sec, dict):
                    continue
                if str(sec.get("secType") or "").strip().upper() == "OPT":
                    raw_m = str(sec.get("months") or "")
                    for tok in raw_m.split(";"):
                        t = tok.strip().upper()
                        if t and t not in months:
                            months.append(t)
        self._underlying_conids[sym] = u_conid
        self._conid_to_underlying[u_conid] = sym
        self._underlying_months[sym] = tuple(months)
        return u_conid, tuple(months)

    async def _resolve_option_conid(self, occ: OccSymbol) -> int | None:
        padded = occ.padded()
        cached = self._occ_to_conid.get(padded)
        if cached is not None:
            return cached
        u_conid, _ = await self._resolve_underlying(occ.root)
        month_tok = format_ibkr_month(occ.expiration)
        right_ch = "C" if occ.right is OptionRight.CALL else "P"
        strike_str = format(occ.strike.normalize(), "f")
        payload = await self._client.get(
            "/iserver/secdef/info",
            {
                "conid": str(u_conid),
                "secType": "OPT",
                "month": month_tok,
                "strike": strike_str,
                "right": right_ch,
            },
            log_path="/iserver/secdef/info",
        )
        items = (
            payload
            if isinstance(payload, list)
            else ([payload] if isinstance(payload, dict) else [])
        )
        target_ymd = occ.expiration.strftime("%Y%m%d")
        fallback_conid: int | None = None
        for item in items:
            if not isinstance(item, dict):
                continue
            cid = int(_dec(item.get("conid")))
            if cid <= 0:
                continue
            mat = str(item.get("maturityDate") or item.get("expiry") or "").strip()
            parsed_occ = parse_occ_from_ibkr_fields({**item, "undSym": occ.root})
            if parsed_occ is not None:
                self._register_option_conid(parsed_occ, cid)
            if mat == target_ymd:
                self._register_option_conid(occ, cid)
                return cid
            if fallback_conid is None:
                fallback_conid = cid
        if fallback_conid is not None:
            self._register_option_conid(occ, fallback_conid)
        return fallback_conid

    # ----------------------------------------------------------- market data
    async def get_option_chain(self, underlying: str) -> OptionChain:
        sym = _validate_underlying(underlying)
        u_conid, months = await self._resolve_underlying(sym)
        today = datetime.now(UTC).date()
        if not months:
            # Synthesize current + next 2 monthly tokens if sections omitted months
            cur_y, cur_m = today.year, today.month
            gen: list[str] = []
            for offset in range(3):
                m_i = ((cur_m - 1 + offset) % 12) + 1
                y_i = cur_y + ((cur_m - 1 + offset) // 12)
                gen.append(f"{_MONTH_ABBR[m_i]}{str(y_i)[-2:]}")
            months = tuple(gen)

        by_exp: dict[date, dict[Decimal, dict[str, tuple[str, str]]]] = {}
        for month_tok in months[:6]:
            strikes_pay = await self._client.get(
                "/iserver/secdef/strikes",
                {"conid": str(u_conid), "sectype": "OPT", "month": month_tok},
                log_path="/iserver/secdef/strikes",
            )
            call_strikes: set[Decimal] = set()
            put_strikes: set[Decimal] = set()
            if isinstance(strikes_pay, dict):
                for cs in strikes_pay.get("call") or []:
                    d = _opt_dec(cs)
                    if d is not None and d > 0:
                        call_strikes.add(d)
                for ps in strikes_pay.get("put") or []:
                    d = _opt_dec(ps)
                    if d is not None and d > 0:
                        put_strikes.add(d)

            # Query month-level secdef/info to harvest exact weekly/monthly maturityDates & conids
            info_items: list[dict[str, Any]] = []
            try:
                info_pay = await self._client.get(
                    "/iserver/secdef/info",
                    {"conid": str(u_conid), "secType": "OPT", "month": month_tok},
                    log_path="/iserver/secdef/info",
                )
                if isinstance(info_pay, list):
                    info_items = [x for x in info_pay if isinstance(x, dict)]
                elif isinstance(info_pay, dict) and info_pay.get("conid"):
                    info_items = [info_pay]
            except BrokerError:
                info_items = []

            if info_items:
                for item in info_items:
                    cid = int(_dec(item.get("conid")))
                    exp_d = _parse_yyyymmdd(item.get("maturityDate") or item.get("expiry"))
                    st_d = _opt_dec(item.get("strike"))
                    r_raw = str(item.get("right") or item.get("putOrCall") or "").strip().upper()
                    if exp_d is None or st_d is None or st_d <= 0 or r_raw not in {"C", "P"}:
                        continue
                    right = OptionRight.CALL if r_raw == "C" else OptionRight.PUT
                    try:
                        occ = OccSymbol(sym, exp_d, right, st_d.normalize())
                    except InvalidOccSymbol:
                        continue
                    self._register_option_conid(occ, cid)
                    streamer_id = str(cid) if cid > 0 else occ.compact()
                    slot = by_exp.setdefault(exp_d, {}).setdefault(st_d, {})
                    slot[right.value] = (occ.padded(), streamer_id)
            else:
                ym = parse_ibkr_month_token(month_tok)
                if ym is None:
                    continue
                exp_d = _third_friday(ym[0], ym[1])
                all_strikes = sorted(call_strikes | put_strikes)
                for st_d in all_strikes:
                    slot = by_exp.setdefault(exp_d, {}).setdefault(st_d, {})
                    if st_d in call_strikes or not call_strikes:
                        try:
                            c_occ = OccSymbol(sym, exp_d, OptionRight.CALL, st_d.normalize())
                            c_cid = self._occ_to_conid.get(c_occ.padded())
                            slot["call"] = (
                                c_occ.padded(),
                                str(c_cid) if c_cid else c_occ.compact(),
                            )
                        except InvalidOccSymbol:
                            pass
                    if st_d in put_strikes or not put_strikes:
                        try:
                            p_occ = OccSymbol(sym, exp_d, OptionRight.PUT, st_d.normalize())
                            p_cid = self._occ_to_conid.get(p_occ.padded())
                            slot["put"] = (
                                p_occ.padded(),
                                str(p_cid) if p_cid else p_occ.compact(),
                            )
                        except InvalidOccSymbol:
                            pass

        exps: list[ChainExpiration] = []
        for exp_d in sorted(by_exp):
            strikes_list: list[ChainStrike] = []
            for st_d in sorted(by_exp[exp_d]):
                sides = by_exp[exp_d][st_d]
                c_pair = sides.get("call")
                p_pair = sides.get("put")
                strikes_list.append(
                    ChainStrike(
                        strike=st_d,
                        call_symbol=c_pair[0] if c_pair else None,
                        put_symbol=p_pair[0] if p_pair else None,
                        call_streamer_symbol=c_pair[1] if c_pair else None,
                        put_streamer_symbol=p_pair[1] if p_pair else None,
                    )
                )
            is_third_fri = exp_d == _third_friday(exp_d.year, exp_d.month)
            exps.append(
                ChainExpiration(
                    expiration=exp_d,
                    days_to_expiration=(exp_d - today).days,
                    expiration_type="standard" if is_third_fri else "weekly",
                    settlement_type="PM",
                    strikes=tuple(strikes_list),
                )
            )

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
        cid = await self._resolve_option_conid(occ)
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
            active=(cid is not None and cid > 0),
            streamer_symbol=str(cid) if cid else occ.compact(),
            days_to_expiration=occ.days_to_expiration(today),
        )

    async def get_quote_stream_token(self) -> QuoteStreamToken:
        payload = await self._client.post_json(
            "/tickle",
            {},
            log_path="/tickle",
            safe_to_retry=True,
        )
        session_tok = (
            str((payload or {}).get("session") or "").strip() if isinstance(payload, dict) else ""
        )
        if not session_tok:
            raise BrokerError("IBKR /tickle response missing session token")
        ws_base = self._client.base_url
        if ws_base.startswith("https://"):
            ws_url = "wss://" + ws_base[len("https://") :] + "/ws"
        elif ws_base.startswith("http://"):
            ws_url = "ws://" + ws_base[len("http://") :] + "/ws"
        else:
            ws_url = "wss://api.ibkr.com/v1/api/ws"
        return QuoteStreamToken(
            token=session_tok,
            websocket_url=ws_url,
            level="ibkr_cp_ws",
            expires_at=None,
        )

    async def _fetch_snapshots_with_preflight(self, conids: list[int]) -> list[dict[str, Any]]:
        """Query ``/iserver/marketdata/snapshot`` and perform one follow-up read if IBKR's
        subscription pre-flight omitted two-sided bid/ask fields on the first call."""
        results_by_conid: dict[int, dict[str, Any]] = {}
        for start_i in range(0, len(conids), 50):
            batch = conids[start_i : start_i + 50]
            conid_csv = ",".join(str(c) for c in batch)
            first = await self._client.get(
                "/iserver/marketdata/snapshot",
                {"conids": conid_csv, "fields": SNAPSHOT_FIELDS},
                log_path="/iserver/marketdata/snapshot",
            )
            need_second = False
            for row in first if isinstance(first, list) else []:
                if not isinstance(row, dict):
                    continue
                cid = int(_dec(row.get("conid")))
                if cid > 0:
                    results_by_conid[cid] = dict(row)
                    if row.get("84") is None or row.get("86") is None:
                        need_second = True
            if not results_by_conid or need_second:
                second = await self._client.get(
                    "/iserver/marketdata/snapshot",
                    {"conids": conid_csv, "fields": SNAPSHOT_FIELDS},
                    log_path="/iserver/marketdata/snapshot",
                )
                for row in second if isinstance(second, list) else []:
                    if not isinstance(row, dict):
                        continue
                    cid = int(_dec(row.get("conid")))
                    if cid > 0:
                        merged = dict(results_by_conid.get(cid, {}))
                        merged.update({k: v for k, v in row.items() if v is not None})
                        results_by_conid[cid] = merged
        return list(results_by_conid.values())

    def _apply_snapshot_item_to_cache(
        self, row: dict[str, Any], cache: OptionsQuoteCache, now: datetime
    ) -> int:
        cid = int(_dec(row.get("conid")))
        if cid <= 0:
            return 0

        bid = _opt_dec(row.get("84"))
        ask = _opt_dec(row.get("86"))
        last = _opt_dec(row.get("31"))
        bid_sz = _opt_dec(row.get("88"))
        ask_sz = _opt_dec(row.get("85"))
        vol = _opt_dec(row.get("87")) or _opt_dec(row.get("7282"))
        upd_dt = _opt_dt(row.get("_updated")) or now
        if (
            self._client.environment is OptionsEnvironment.SANDBOX
            and bid is not None
            and ask is not None
        ):
            upd_dt = now

        if cid in self._conid_to_occ:
            occ_padded = self._conid_to_occ[cid]
            # Never synthesize executable option bid/ask from last traded price (field 31)!
            cache.upsert_option_quote(
                occ_padded,
                streamer_symbol=str(cid),
                bid=bid,
                ask=ask,
                bid_size=bid_sz,
                ask_size=ask_sz,
                last=last,
                volume=vol,
                open_interest=_opt_dec(row.get("7638")),
                implied_volatility=_parse_iv(row.get("7633")),
                delta=_opt_dec(row.get("7308")),
                gamma=_opt_dec(row.get("7309")),
                theta=_opt_dec(row.get("7310")),
                vega=_opt_dec(row.get("7311")),
                quote_ts=upd_dt,
                greeks_ts=upd_dt,
                source="ibkr",
            )
            return 1

        u_sym = self._conid_to_underlying.get(cid)
        if u_sym:
            cache.upsert_underlying_quote(
                u_sym,
                bid=bid,
                ask=ask,
                last=last,
                prev_close=_opt_dec(row.get("7741")),
                day_volume=vol,
                ts=upd_dt,
                source="ibkr",
            )
            return 1
        return 0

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
        """Populate ``OptionsQuoteCache`` via IBKR ``/iserver/marketdata/snapshot`` and 5m bars."""
        now = datetime.now(UTC)
        applied = 0
        await self._prime_iserver_accounts()

        conids: list[int] = []
        clean_underlyings = list(dict.fromkeys(s.strip().upper() for s in underlying_symbols if s))
        for u in clean_underlyings:
            try:
                u_cid, _ = await self._resolve_underlying(u)
                if u_cid not in conids:
                    conids.append(u_cid)
            except BrokerError:
                continue

        for osym in option_symbols:
            try:
                occ = OccSymbol.parse(osym)
                o_cid = await self._resolve_option_conid(occ)
                if o_cid and o_cid not in conids:
                    conids.append(o_cid)
            except (InvalidOccSymbol, BrokerError):
                continue

        if chain_underlying and chain_expiration is not None:
            csym = _validate_underlying(chain_underlying)
            u_cid, _ = await self._resolve_underlying(csym)
            if u_cid not in conids:
                conids.append(u_cid)
            # First ensure underlying mark is known so we can center ATM strikes if needed
            if cache.get_underlying_quote(csym) is None:
                u_rows = await self._fetch_snapshots_with_preflight([u_cid])
                for r in u_rows:
                    applied += self._apply_snapshot_item_to_cache(r, cache, now)

            chain = await self.get_option_chain(csym)
            exp_obj = next((e for e in chain.expirations if e.expiration == chain_expiration), None)
            if exp_obj is not None:
                uq = cache.get_underlying_quote(csym)
                u_mark = uq.mark if uq is not None else None
                strikes = list(exp_obj.strikes)
                if u_mark is not None and u_mark > 0:
                    strikes.sort(key=lambda s: abs(s.strike - u_mark))
                for st in strikes[:20]:
                    for sym_opt in (st.call_symbol, st.put_symbol):
                        if not sym_opt:
                            continue
                        occ = OccSymbol.parse(sym_opt)
                        o_cid = await self._resolve_option_conid(occ)
                        if o_cid and o_cid not in conids:
                            conids.append(o_cid)

        if conids:
            rows = await self._fetch_snapshots_with_preflight(conids)
            for r in rows:
                applied += self._apply_snapshot_item_to_cache(r, cache, now)

        if include_bars and clean_underlyings:
            for u in clean_underlyings:
                u_cid_opt = self._underlying_conids.get(u)
                if u_cid_opt is None:
                    continue
                try:
                    hpay = await self._client.get(
                        "/iserver/marketdata/history",
                        {
                            "conid": str(u_cid_opt),
                            "period": "3d",
                            "bar": "5min",
                            "outsideRth": "false",
                        },
                        log_path="/iserver/marketdata/history",
                    )
                except BrokerError:
                    continue
                pts = hpay.get("data") if isinstance(hpay, dict) else None
                bars: list[UnderlyingBar] = []
                for pt in pts if isinstance(pts, list) else []:
                    if not isinstance(pt, dict):
                        continue
                    ts = _opt_dt(pt.get("t"))
                    o = _opt_dec(pt.get("o"))
                    h = _opt_dec(pt.get("h"))
                    lo = _opt_dec(pt.get("l"))
                    c = _opt_dec(pt.get("c"))
                    v = _dec(pt.get("v"))
                    if ts is None or o is None or h is None or lo is None or c is None or lo <= 0:
                        continue
                    bars.append(UnderlyingBar(u, ts, o, h, lo, c, max(ZERO, v), None))
                if bars:
                    cache.put_bars(u, "5m", bars)
                    applied += len(bars)

        return applied

    # ---------------------------------------------------- M9 OMS order execution
    async def _require_option_conid_with_snapshot_prime(self, occ: OccSymbol) -> int:
        await self._prime_iserver_accounts()
        cid = await self._resolve_option_conid(occ)
        if cid is None or cid <= 0:
            raise BrokerError(f"IBKR option contract conid not found for {occ.padded()}")
        # IBKR requires a snapshot query on the instrument prior to /whatif or /orders placement
        await self._client.get(
            "/iserver/marketdata/snapshot",
            {"conids": str(cid), "fields": "31,84,86"},
            log_path="/iserver/marketdata/snapshot",
        )
        return cid

    async def _confirm_precautionary_replies(self, payload: Any) -> Any:
        """Confirm up to 2 standard IBKR precautionary notices; refuse margin/short warnings."""
        cur = payload
        for _ in range(2):
            if not (isinstance(cur, list) and cur and isinstance(cur[0], dict)):
                break
            first = cur[0]
            if first.get("order_id") or first.get("orderId"):
                break
            reply_id = str(first.get("id") or "").strip()
            if not reply_id:
                break
            raw_msgs = first.get("message") or first.get("error") or ""
            msg_text = (
                " ".join(str(m) for m in raw_msgs) if isinstance(raw_msgs, list) else str(raw_msgs)
            )
            lowered = msg_text.lower()
            if any(bad in lowered for bad in _UNSAFE_REPLY_KEYWORDS):
                raise BrokerRejected(
                    f"IBKR order warning refused by safety guard: {msg_text[:220]}"
                )
            cur = await self._client.post_json(
                f"/iserver/reply/{quote(reply_id, safe='')}",
                {"confirmed": True},
                log_path="/iserver/reply/{id}",
                safe_to_retry=False,
            )
        return cur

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
        acct = validate_ibkr_account_number(account_number)
        try:
            occ = OccSymbol.parse(occ_symbol)
        except InvalidOccSymbol as exc:
            raise BrokerError(str(exc)) from None
        cid = await self._require_option_conid_with_snapshot_prime(occ)
        ticket = build_ibkr_option_order_ticket(
            conid=cid,
            occ=occ,
            action=action,
            quantity=quantity,
            limit_price=limit_price,
            time_in_force=time_in_force,
            acct=acct,
        )
        payload = await self._client.post_json(
            f"/iserver/account/{acct}/orders/whatif",
            {"orders": [ticket]},
            log_path="/iserver/account/{acct}/orders/whatif",
            safe_to_retry=True,
        )
        return parse_ibkr_whatif_response(payload)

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
        acct = validate_ibkr_account_number(account_number)
        try:
            occ = OccSymbol.parse(occ_symbol)
        except InvalidOccSymbol as exc:
            raise BrokerError(str(exc)) from None
        cid = await self._require_option_conid_with_snapshot_prime(occ)
        ticket = build_ibkr_option_order_ticket(
            conid=cid,
            occ=occ,
            action=action,
            quantity=quantity,
            limit_price=limit_price,
            time_in_force=time_in_force,
            acct=acct,
            client_order_id=client_order_id,
        )
        # Single-attempt POST: NEVER blindly retried on timeout/5xx
        raw_resp = await self._client.post_json(
            f"/iserver/account/{acct}/orders",
            {"orders": [ticket]},
            log_path="/iserver/account/{acct}/orders",
            safe_to_retry=False,
        )
        resolved = await self._confirm_precautionary_replies(raw_resp)
        first = (
            resolved[0]
            if isinstance(resolved, list) and resolved and isinstance(resolved[0], dict)
            else (resolved if isinstance(resolved, dict) else {})
        )
        if first.get("error"):
            raise BrokerRejected(str(first["error"])[:260])

        oid = str(first.get("order_id") or first.get("orderId") or "").strip()
        if not oid:
            raise BrokerError("IBKR order submission response missing order_id")
        raw_status = str(first.get("order_status") or first.get("status") or "Submitted")
        mapped_st = _map_ibkr_status(raw_status, quantity, 0)
        if mapped_st is OptionsOrderStatus.REJECTED:
            return BrokerOrderSnapshot(
                broker_order_id=oid,
                client_order_id=client_order_id,
                occ_symbol=occ.padded(),
                action=action,
                status=OptionsOrderStatus.REJECTED,
                quantity=quantity,
                filled_quantity=0,
                limit_price=limit_price,
                rejection_reason=str(first.get("text") or raw_status)[:240],
                updated_at=datetime.now(UTC),
                raw={"order_id": oid, "order_status": raw_status},
            )
        try:
            return await self.get_order(acct, oid, fallback_client_id=client_order_id)
        except BrokerError:
            return BrokerOrderSnapshot(
                broker_order_id=oid,
                client_order_id=client_order_id,
                occ_symbol=occ.padded(),
                action=action,
                status=mapped_st,
                quantity=quantity,
                filled_quantity=0,
                limit_price=limit_price,
                updated_at=datetime.now(UTC),
                raw={"order_id": oid, "order_status": raw_status},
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
        acct = validate_ibkr_account_number(account_number)
        oid = broker_order_id.strip()
        if not oid:
            raise BrokerError("missing broker_order_id")
        if quantity <= 0 or limit_price <= 0:
            raise BrokerError("quantity and limit_price must be positive")

        existing = await self.get_order(acct, oid)
        occ = OccSymbol.parse(existing.occ_symbol)
        cid = self._occ_to_conid.get(occ.padded()) or await self._resolve_option_conid(occ)
        if cid is None or cid <= 0:
            raise BrokerError(f"IBKR conid unknown for order {oid}")
        ticket = build_ibkr_option_order_ticket(
            conid=cid,
            occ=occ,
            action=existing.action,
            quantity=quantity,
            limit_price=limit_price,
            time_in_force=time_in_force,
            acct=acct,
        )
        raw_resp = await self._client.post_json(
            f"/iserver/account/{acct}/order/{quote(oid, safe='')}",
            ticket,
            log_path="/iserver/account/{acct}/order/{id}",
            safe_to_retry=False,
        )
        resolved = await self._confirm_precautionary_replies(raw_resp)
        first = (
            resolved[0]
            if isinstance(resolved, list) and resolved and isinstance(resolved[0], dict)
            else (resolved if isinstance(resolved, dict) else {})
        )
        new_oid = str(first.get("order_id") or first.get("orderId") or oid).strip()
        return await self.get_order(acct, new_oid, fallback_client_id=existing.client_order_id)

    async def cancel_order(self, account_number: str, broker_order_id: str) -> BrokerOrderSnapshot:
        acct = validate_ibkr_account_number(account_number)
        oid = broker_order_id.strip()
        if not oid:
            raise BrokerError("missing broker_order_id")
        await self._prime_iserver_accounts()
        await self._client.delete(
            f"/iserver/account/{acct}/order/{quote(oid, safe='')}",
            log_path="/iserver/account/{acct}/order/{id}",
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
        acct = validate_ibkr_account_number(account_number)
        oid = broker_order_id.strip()
        if not oid:
            raise BrokerError("missing broker_order_id")
        await self._prime_iserver_accounts()
        payload = await self._client.get(
            f"/iserver/account/order/status/{quote(oid, safe='')}",
            log_path="/iserver/account/order/status/{id}",
        )
        if isinstance(payload, dict) and (payload.get("order_id") or payload.get("orderId")):
            return parse_ibkr_order(
                payload,
                conid_to_occ=self._conid_to_occ,
                fallback_client_id=fallback_client_id,
            )
        for item in await self.list_orders(acct, limit=200):
            if item.broker_order_id == oid:
                return item
        raise BrokerError(f"IBKR order {oid} not found")

    async def list_orders(
        self, account_number: str, *, limit: int = 100
    ) -> list[BrokerOrderSnapshot]:
        acct = validate_ibkr_account_number(account_number)
        await self._prime_iserver_accounts()
        payload = await self._client.get(
            "/iserver/account/orders",
            {"accountId": acct},
            log_path="/iserver/account/orders",
        )
        raw_orders = (
            payload.get("orders")
            if isinstance(payload, dict)
            else (payload if isinstance(payload, list) else [])
        )
        out: list[BrokerOrderSnapshot] = []
        for item in raw_orders if isinstance(raw_orders, list) else []:
            if not isinstance(item, dict):
                continue
            item_acct = str(item.get("acct") or item.get("account") or acct).strip().upper()
            if item_acct and item_acct != acct:
                continue
            try:
                snap = parse_ibkr_order(item, conid_to_occ=self._conid_to_occ)
            except BrokerError:
                continue
            out.append(snap)
            if len(out) >= max(1, limit):
                break
        return out


def _ibkr_tif(tif: OptionsTimeInForce) -> str:
    if tif is OptionsTimeInForce.DAY:
        return "DAY"
    if tif is OptionsTimeInForce.GTC:
        return "GTC"
    raise BrokerRejected("IBKR equity options support DAY or GTC limit orders.")


def build_ibkr_option_order_ticket(
    *,
    conid: int,
    occ: OccSymbol,
    action: OptionsOrderAction,
    quantity: int,
    limit_price: Decimal,
    time_in_force: OptionsTimeInForce = OptionsTimeInForce.DAY,
    acct: str | None = None,
    client_order_id: str | None = None,
) -> dict[str, Any]:
    """Construct a single-leg long-only Equity Option Limit order ticket for IBKR Web API."""
    if conid <= 0:
        raise BrokerError("conid must be a positive integer")
    if quantity <= 0 or limit_price <= 0:
        raise BrokerError("quantity and limit_price must be positive")
    if action is OptionsOrderAction.BUY_TO_OPEN:
        side = "BUY"
    elif action is OptionsOrderAction.SELL_TO_CLOSE:
        side = "SELL"
    else:
        raise BrokerError(f"prohibited options action: {action}")

    quant_px = limit_price.quantize(Decimal("0.01"))
    ticket: dict[str, Any] = {
        "conid": conid,
        "secType": f"{conid}:OPT",
        "ticker": occ.root,
        "orderType": "LMT",
        "price": float(quant_px),
        "side": side,
        "tif": _ibkr_tif(time_in_force),
        "quantity": int(quantity),
        "outsideRth": False,
    }
    if acct:
        ticket["acctId"] = acct
    if client_order_id:
        clean_coid = re.sub(r"[^A-Za-z0-9_\-]", "-", client_order_id)[:64]
        ticket["cOID"] = clean_coid
    return ticket


def parse_ibkr_whatif_response(payload: Any) -> BrokerDryRunResult:
    data = payload if isinstance(payload, dict) else {}
    err = str(data.get("error") or "").strip()
    raw_amt = data.get("amount")
    amount_node: dict[str, Any] = raw_amt if isinstance(raw_amt, dict) else {}
    comm = abs(_dec(amount_node.get("commission")))
    total_cost = _opt_dec(amount_node.get("total")) or _opt_dec(amount_node.get("amount"))

    warnings: list[str] = []
    if data.get("warn"):
        warnings.append(str(data["warn"])[:240])
    if err:
        warnings.append(err[:240])

    return BrokerDryRunResult(
        approved=(not bool(err)),
        estimated_fees=comm,
        buying_power_effect=abs(total_cost) if total_cost is not None else None,
        warnings=tuple(warnings),
        raw={"error": err or None, "equity": data.get("equity")},
    )


def _map_ibkr_status(raw_status: str, qty: int, filled: int) -> OptionsOrderStatus:
    st = raw_status.strip().lower().replace("_", "")
    if st == "filled":
        return OptionsOrderStatus.FILLED
    if st in {"cancelled", "canceled", "apicancelled"}:
        return OptionsOrderStatus.CANCELED
    if st in {"inactive", "rejected"}:
        return OptionsOrderStatus.REJECTED
    if st in {"expired", "lapsed"}:
        return OptionsOrderStatus.EXPIRED
    if st in {"submitted", "presubmitted"}:
        return (
            OptionsOrderStatus.PARTIALLY_FILLED if 0 < filled < qty else OptionsOrderStatus.ACCEPTED
        )
    return OptionsOrderStatus.SUBMITTED


def parse_ibkr_order(
    data: dict[str, Any],
    *,
    conid_to_occ: dict[int, str] | None = None,
    fallback_client_id: str | None = None,
) -> BrokerOrderSnapshot:
    oid = str(data.get("orderId") or data.get("order_id") or "").strip()
    if not oid:
        raise BrokerError("IBKR order missing orderId")

    sec_type = str(data.get("secType") or data.get("assetClass") or "OPT").strip().upper()
    if sec_type and not sec_type.endswith("OPT"):
        raise BrokerError("non-option IBKR order")

    cid = int(_dec(data.get("conid")))
    occ: OccSymbol | None = None
    if conid_to_occ and cid in conid_to_occ:
        occ = OccSymbol.parse(conid_to_occ[cid])
    else:
        occ = parse_occ_from_ibkr_fields(data)
    if occ is None:
        raise BrokerError(f"cannot resolve OCC option symbol for IBKR order {oid}")

    side_raw = str(data.get("side") or "").strip().upper()
    if side_raw in {"BUY", "B", "BOT"}:
        action = OptionsOrderAction.BUY_TO_OPEN
    elif side_raw in {"SELL", "S", "SLD"}:
        action = OptionsOrderAction.SELL_TO_CLOSE
    else:
        raise BrokerError(f"unsupported IBKR option side: {side_raw}")

    filled_qty = max(
        0,
        int(_dec(data.get("filledQuantity") or data.get("cum_fill") or data.get("filled"), ZERO)),
    )
    rem_qty = _opt_dec(data.get("remainingQuantity") or data.get("size_remain"))
    total_raw = _opt_dec(data.get("totalSize") or data.get("quantity") or data.get("size"))
    if total_raw is not None and int(total_raw) > 0:
        qty = int(total_raw)
    elif rem_qty is not None and (filled_qty + int(rem_qty)) > 0:
        qty = filled_qty + int(rem_qty)
    else:
        qty = max(1, filled_qty)

    raw_status = str(data.get("status") or data.get("order_status") or "Submitted")
    if raw_status.strip().lower() == "filled" and filled_qty == 0:
        filled_qty = qty
    status = _map_ibkr_status(raw_status, qty, filled_qty)

    limit_px = _dec(
        data.get("price") or data.get("limit_price") or data.get("avgPrice"),
        Decimal("0.01"),
    )
    avg_fill = _opt_dec(data.get("avgPrice") or data.get("average_price"))
    if avg_fill is not None and avg_fill <= 0:
        avg_fill = None

    coid = (
        str(data.get("order_ref") or data.get("cOID") or data.get("orderRef") or "").strip()
        or fallback_client_id
    )
    rej_reason = (
        str(data.get("text") or data.get("order_ccp_status") or "").strip() or None
        if status is OptionsOrderStatus.REJECTED
        else None
    )
    upd_dt = _opt_dt(
        data.get("lastExecutionTime_r") or data.get("lastExecutionTime")
    ) or datetime.now(UTC)

    return BrokerOrderSnapshot(
        broker_order_id=oid,
        client_order_id=coid,
        occ_symbol=occ.padded(),
        action=action,
        status=status,
        quantity=qty,
        filled_quantity=min(qty, filled_qty),
        limit_price=max(Decimal("0.01"), limit_px),
        avg_fill_price=avg_fill,
        fees=abs(_dec(data.get("commission"))),
        rejection_reason=rej_reason,
        updated_at=upd_dt,
        raw={"orderId": oid, "conid": cid, "status": raw_status},
    )
