"""Option & underlying quote models, intrinsic/extrinsic/break-even math, quote freshness
validation, and in-memory quote cache.

Safety invariant (§3.4 & §7):
* An option's ``last`` traded price is NEVER treated as an executable price.
* Executable entry price is strictly ``ask`` and executable exit price is strictly ``bid``,
  and ONLY when ``evaluate_quote_freshness`` confirms ``bid > 0``, ``ask > 0``, ``ask >= bid``,
  and ``age_seconds <= max_quote_age_seconds``.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import Decimal

from scalper.options.domain.enums import OptionRight

HUNDRED = Decimal(100)
TWO = Decimal(2)


@dataclass(frozen=True, slots=True)
class UnderlyingQuote:
    symbol: str
    bid: Decimal | None = None
    ask: Decimal | None = None
    last: Decimal | None = None
    prev_close: Decimal | None = None
    day_volume: Decimal | None = None
    ts: datetime | None = None
    source: str = "dxlink"

    @property
    def mark(self) -> Decimal | None:
        if self.bid is not None and self.ask is not None and self.bid > 0 and self.ask >= self.bid:
            return (self.bid + self.ask) / TWO
        if self.last is not None and self.last > 0:
            return self.last
        return self.prev_close if (self.prev_close is not None and self.prev_close > 0) else None

    @property
    def daily_change_pct(self) -> Decimal | None:
        m = self.mark
        if m is None or self.prev_close is None or self.prev_close <= 0:
            return None
        return ((m - self.prev_close) / self.prev_close) * HUNDRED


@dataclass(frozen=True, slots=True)
class UnderlyingBar:
    symbol: str
    ts: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal
    vwap: Decimal | None = None


@dataclass(frozen=True, slots=True)
class OptionQuote:
    occ_symbol: str
    streamer_symbol: str | None
    bid: Decimal | None = None
    ask: Decimal | None = None
    bid_size: Decimal | None = None
    ask_size: Decimal | None = None
    last: Decimal | None = None
    volume: Decimal | None = None
    open_interest: Decimal | None = None
    implied_volatility: Decimal | None = None
    delta: Decimal | None = None
    gamma: Decimal | None = None
    theta: Decimal | None = None
    vega: Decimal | None = None
    quote_ts: datetime | None = None
    greeks_ts: datetime | None = None
    source: str = "dxlink"

    @property
    def has_two_sided_quote(self) -> bool:
        return (
            self.bid is not None
            and self.ask is not None
            and self.bid > 0
            and self.ask > 0
            and self.ask >= self.bid
        )

    @property
    def mid(self) -> Decimal | None:
        if not self.has_two_sided_quote:
            return None
        assert self.bid is not None and self.ask is not None
        return (self.bid + self.ask) / TWO

    @property
    def spread(self) -> Decimal | None:
        if not self.has_two_sided_quote:
            return None
        assert self.bid is not None and self.ask is not None
        return self.ask - self.bid

    @property
    def spread_pct_of_mid(self) -> Decimal | None:
        m = self.mid
        sp = self.spread
        if m is None or sp is None or m <= 0:
            return None
        return (sp / m) * HUNDRED


@dataclass(frozen=True, slots=True)
class QuoteFreshness:
    is_two_sided: bool
    is_uncrossed: bool
    is_fresh: bool
    age_seconds: float | None
    reasons: tuple[str, ...]

    @property
    def is_executable(self) -> bool:
        return self.is_two_sided and self.is_uncrossed and self.is_fresh and not self.reasons


def evaluate_quote_freshness(
    quote: OptionQuote | None,
    *,
    now: datetime | None = None,
    max_quote_age_seconds: int = 5,
) -> QuoteFreshness:
    ref_now = now or datetime.now(UTC)
    if quote is None:
        return QuoteFreshness(False, False, False, None, ("missing_quote",))

    reasons: list[str] = []
    two_sided = quote.bid is not None and quote.ask is not None and quote.bid > 0 and quote.ask > 0
    if not two_sided:
        reasons.append("missing_or_zero_bid_ask")

    uncrossed = quote.bid is not None and quote.ask is not None and quote.ask >= quote.bid
    if quote.bid is not None and quote.ask is not None and quote.ask < quote.bid:
        reasons.append("crossed_quote")

    age_s: float | None = None
    fresh = False
    if quote.quote_ts is None:
        reasons.append("missing_quote_timestamp")
    else:
        age_s = max(0.0, (ref_now - quote.quote_ts).total_seconds())
        if age_s <= float(max_quote_age_seconds):
            fresh = True
        else:
            reasons.append(f"quote_stale_{age_s:.1f}s_gt_{max_quote_age_seconds}s")

    return QuoteFreshness(
        is_two_sided=two_sided,
        is_uncrossed=uncrossed,
        is_fresh=fresh,
        age_seconds=age_s,
        reasons=tuple(reasons),
    )


def compute_intrinsic_extrinsic_breakeven(
    *,
    right: OptionRight,
    strike: Decimal,
    underlying_price: Decimal | None,
    option_price: Decimal | None,
    fees_per_share: Decimal = Decimal(0),
) -> tuple[Decimal | None, Decimal | None, Decimal | None]:
    """Return ``(intrinsic_value, extrinsic_value, breakeven_underlying_price)`` per share.

    ``option_price`` should be ``ask`` (entry debit per share) or ``mid`` when displaying chain
    analytics — NEVER ``last`` when ``bid``/``ask`` are absent.
    """
    intrinsic: Decimal | None = None
    if underlying_price is not None and underlying_price > 0:
        if right is OptionRight.CALL:
            intrinsic = max(Decimal(0), underlying_price - strike)
        else:
            intrinsic = max(Decimal(0), strike - underlying_price)

    extrinsic: Decimal | None = None
    if intrinsic is not None and option_price is not None and option_price >= 0:
        extrinsic = max(Decimal(0), option_price - intrinsic)

    breakeven: Decimal | None = None
    if option_price is not None and option_price > 0:
        cost_per_share = option_price + max(Decimal(0), fees_per_share)
        breakeven = (
            strike + cost_per_share
            if right is OptionRight.CALL
            else max(Decimal(0), strike - cost_per_share)
        )

    return intrinsic, extrinsic, breakeven


class OptionsQuoteCache:
    """Thread-safe in-memory quote & intraday bar store for the Options domain."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._options_by_occ: dict[str, OptionQuote] = {}
        self._occ_by_streamer: dict[str, str] = {}
        self._underlyings: dict[str, UnderlyingQuote] = {}
        self._bars: dict[tuple[str, str], list[UnderlyingBar]] = {}
        self.last_stream_event_at: datetime | None = None

    def bind_streamer_symbol(self, occ_symbol: str, streamer_symbol: str | None) -> None:
        if not streamer_symbol:
            return
        with self._lock:
            self._occ_by_streamer[streamer_symbol] = occ_symbol

    def resolve_occ(self, symbol: str) -> str:
        with self._lock:
            return self._occ_by_streamer.get(symbol, symbol)

    def upsert_option_quote(self, occ_symbol: str, **updates: object) -> OptionQuote:
        with self._lock:
            cur = self._options_by_occ.get(occ_symbol) or OptionQuote(
                occ_symbol=occ_symbol, streamer_symbol=None
            )
            clean = {k: v for k, v in updates.items() if v is not None}
            nxt = replace(cur, **clean)  # type: ignore[arg-type]
            self._options_by_occ[occ_symbol] = nxt
            if nxt.streamer_symbol:
                self._occ_by_streamer[nxt.streamer_symbol] = occ_symbol
            self.last_stream_event_at = datetime.now(UTC)
            return nxt

    def get_option_quote(self, occ_symbol: str) -> OptionQuote | None:
        with self._lock:
            return self._options_by_occ.get(occ_symbol)

    def upsert_underlying_quote(self, symbol: str, **updates: object) -> UnderlyingQuote:
        sym = symbol.upper()
        with self._lock:
            cur = self._underlyings.get(sym) or UnderlyingQuote(symbol=sym)
            clean = {k: v for k, v in updates.items() if v is not None}
            nxt = replace(cur, **clean)  # type: ignore[arg-type]
            self._underlyings[sym] = nxt
            self.last_stream_event_at = datetime.now(UTC)
            return nxt

    def get_underlying_quote(self, symbol: str) -> UnderlyingQuote | None:
        with self._lock:
            return self._underlyings.get(symbol.upper())

    def put_bars(self, symbol: str, interval: str, bars: list[UnderlyingBar]) -> None:
        ordered = sorted(bars, key=lambda b: b.ts)
        with self._lock:
            self._bars[(symbol.upper(), interval)] = ordered

    def upsert_bar(
        self,
        bar: UnderlyingBar,
        interval: str = "5m",
        *,
        max_bars: int = 240,
    ) -> None:
        key = (bar.symbol.upper(), interval)
        with self._lock:
            existing = list(self._bars.get(key, ()))
            if existing and existing[-1].ts == bar.ts:
                existing[-1] = bar
            else:
                by_ts = {b.ts: b for b in existing}
                by_ts[bar.ts] = bar
                existing = sorted(by_ts.values(), key=lambda b: b.ts)
            if len(existing) > max_bars:
                existing = existing[-max_bars:]
            self._bars[key] = existing
            self.last_stream_event_at = datetime.now(UTC)

    def get_bars(self, symbol: str, interval: str = "5m") -> list[UnderlyingBar]:
        with self._lock:
            return list(self._bars.get((symbol.upper(), interval), ()))

    def snapshot_all(
        self,
    ) -> tuple[
        list[UnderlyingQuote],
        list[OptionQuote],
        dict[tuple[str, str], list[UnderlyingBar]],
        datetime | None,
    ]:
        with self._lock:
            return (
                list(self._underlyings.values()),
                list(self._options_by_occ.values()),
                {k: list(v) for k, v in self._bars.items()},
                self.last_stream_event_at,
            )

    @property
    def option_quotes_count(self) -> int:
        with self._lock:
            return len(self._options_by_occ)

    @property
    def underlying_quotes_count(self) -> int:
        with self._lock:
            return len(self._underlyings)


_GLOBAL_QUOTE_CACHE = OptionsQuoteCache()


def get_options_quote_cache() -> OptionsQuoteCache:
    return _GLOBAL_QUOTE_CACHE
