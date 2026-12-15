"""Base types and pure-Decimal intraday indicator primitives for Options Strategies."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Protocol

from scalper.options.domain.enums import OptionRight, OptionsStrategyKind
from scalper.options.marketdata.quotes import UnderlyingBar

ZERO = Decimal(0)
ONE = Decimal(1)
TWO = Decimal(2)
THREE = Decimal(3)


@dataclass(frozen=True, slots=True)
class OptionsStrategySignalCandidate:
    strategy_kind: OptionsStrategyKind
    underlying_symbol: str
    direction: OptionRight  # CALL or PUT (long single-leg only)
    signal_quality: Decimal  # [0, 1]
    underlying_price: Decimal
    invalidation_price: Decimal | None
    indicators: dict[str, str]
    rationale: dict[str, Any]


class OptionsStrategyEvaluator(Protocol):
    kind: OptionsStrategyKind

    def evaluate(
        self,
        symbol: str,
        bars: Sequence[UnderlyingBar],
        parameters: dict[str, Any],
        *,
        timezone: str = "America/New_York",
    ) -> OptionsStrategySignalCandidate | None: ...


def dec_param(params: dict[str, Any], key: str, default: str) -> Decimal:
    raw = params.get(key, default)
    return Decimal(str(raw))


def int_param(params: dict[str, Any], key: str, default: int) -> int:
    raw = params.get(key, default)
    return int(raw)


def bool_param(params: dict[str, Any], key: str, default: bool) -> bool:
    raw = params.get(key, default)
    if isinstance(raw, bool):
        return raw
    return str(raw).strip().lower() in {"1", "true", "yes"}


def compute_ema_series(closes: Sequence[Decimal], period: int) -> list[Decimal]:
    """Return EMA values aligned to ``closes[period - 1:]``."""
    if period <= 0 or len(closes) < period:
        return []
    mult = TWO / Decimal(period + 1)
    val = sum(closes[:period], ZERO) / Decimal(period)
    out = [val]
    for px in closes[period:]:
        val = (px - val) * mult + val
        out.append(val)
    return out


def compute_session_vwap(bars: Sequence[UnderlyingBar]) -> Decimal | None:
    if not bars:
        return None
    pv = ZERO
    vol = ZERO
    for b in bars:
        tp = b.vwap if (b.vwap is not None and b.vwap > 0) else (b.high + b.low + b.close) / THREE
        if b.volume > 0:
            pv += tp * b.volume
            vol += b.volume
    return (pv / vol) if vol > 0 else bars[-1].close


def compute_atr(bars: Sequence[UnderlyingBar], period: int = 14) -> Decimal | None:
    if len(bars) < 2:
        return None
    trs: list[Decimal] = []
    for i in range(1, len(bars)):
        cur = bars[i]
        prev_c = bars[i - 1].close
        trs.append(max(cur.high - cur.low, abs(cur.high - prev_c), abs(cur.low - prev_c)))
    win = trs[-period:] if len(trs) >= period else trs
    return (sum(win, ZERO) / Decimal(len(win))) if win else None


def compute_rvol(bars: Sequence[UnderlyingBar], lookback: int = 15) -> Decimal | None:
    if len(bars) < 3:
        return None
    prior = [b.volume for b in bars[-(lookback + 1) : -1] if b.volume > 0]
    if not prior:
        return None
    avg = sum(prior, ZERO) / Decimal(len(prior))
    if avg <= 0:
        return None
    return bars[-1].volume / avg


def clamp_unit(val: Decimal) -> Decimal:
    return max(Decimal("0.01"), min(ONE, val.quantize(Decimal("0.0001"))))
