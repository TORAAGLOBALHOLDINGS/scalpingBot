"""Strategy signal preview over stored candles (NOT a backtest: no fills, no P&L).

Shows how often the strategy would want to enter and WHY it declines otherwise.
Historical order-book data is not available, so a constant spread/imbalance must be
assumed; results are HYPOTHETICAL and labelled as such.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal

from scalper.accounting.fees import FeeModel
from scalper.marketdata.models import Candle
from scalper.marketdata.orderbook import BookTop
from scalper.strategies.base import Strategy
from scalper.strategies.features import FeatureConfig, FeatureEngine


@dataclass
class PreviewResult:
    bars: int
    evaluated: int
    entries: int
    reasons: Counter[str]
    first_entry_times: list[str]

    def report(self) -> str:
        lines = [
            "HYPOTHETICAL signal preview (assumed constant spread; no fills or P&L simulated)",
            f"bars loaded: {self.bars}   evaluated (post warm-up): {self.evaluated}   "
            f"entry signals: {self.entries} "
            f"({(self.entries / self.evaluated * 100) if self.evaluated else 0:.2f}%)",
            "no-trade reasons (a bar can have several):",
        ]
        for reason, n in self.reasons.most_common():
            pct = n / self.evaluated * 100 if self.evaluated else 0
            lines.append(f"  {reason:<24} {n:>7}  ({pct:5.1f}% of bars)")
        if self.first_entry_times:
            lines.append("first entry signals: " + ", ".join(self.first_entry_times))
        return "\n".join(lines)


def synthetic_book(candle: Candle, spread_bps: Decimal, imbalance: Decimal) -> BookTop:
    mid = candle.close
    half = mid * spread_bps / Decimal(20_000)
    return BookTop(
        best_bid=mid - half,
        best_ask=mid + half,
        best_bid_qty=Decimal(1),
        best_ask_qty=Decimal(1),
        mid=mid,
        spread=half * 2,
        spread_bps=spread_bps,
        bid_depth_quote=Decimal(0),
        ask_depth_quote=Decimal(0),
        imbalance=imbalance,
        depth_levels=0,
        ts=candle.close_time,
    )


def preview(
    strategy: Strategy,
    feature_cfg: FeatureConfig,
    candles: list[Candle],
    *,
    spread_bps: Decimal,
    imbalance: Decimal = Decimal(0),
) -> PreviewResult:
    engine = FeatureEngine(candles[0].symbol if candles else "BTC/USD", feature_cfg)
    reasons: Counter[str] = Counter()
    entries, evaluated = 0, 0
    first: list[str] = []
    for c in candles:
        engine.update(c)
        if engine.bars < strategy.warmup_bars:
            continue
        evaluated += 1
        ctx = engine.context(
            synthetic_book(c, spread_bps, imbalance),
            feed_live=True,
            now=c.close_time + timedelta(seconds=1),
        )
        d = strategy.evaluate_entry(ctx)
        if d.is_entry:
            entries += 1
            if len(first) < 5:
                first.append(c.close_time.isoformat())
        reasons.update(r.value for r in d.no_trade)
    return PreviewResult(len(candles), evaluated, entries, reasons, first)


__all__ = ["FeeModel", "PreviewResult", "preview"]
