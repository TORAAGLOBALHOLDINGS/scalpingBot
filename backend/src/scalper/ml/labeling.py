"""Cost-aware triple-barrier meta-labeling (strictly forward-of-t labels, past-of-t features).

Label definition at bar ``t`` close:
* Simulated entry occurs at bar ``t + 1`` open ask + slippage (matching ``run_backtest``).
* ``take_profit_price = entry * (1 + tp_pct / 100)``
* ``stop_loss_price   = entry * (1 - sl_pct / 100)``
* Across bars ``k in [t + 1 .. t + horizon_bars]``:
  - If ``bid_low_k <= stop_loss_price`` (including same-bar SL/TP ties!): ``label = 0``,
    ``event_end_idx = k``.
  - Else if ``bid_high_k >= take_profit_price``: ``label = 1``, ``event_end_idx = k``.
  - If neither hits within ``horizon_bars``: ``label = 0``, ``event_end_idx = t + horizon_bars``.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

import numpy as np
import numpy.typing as npt

from scalper.accounting.fees import FeeModel
from scalper.core.money import bps, plain
from scalper.marketdata.models import Candle
from scalper.marketdata.orderbook import BookTop
from scalper.ml.features import FEATURE_NAMES, FEATURE_SET_HASH, OnlineFeatureExtractor
from scalper.strategies.ema_scalper import EmaScalperParams, TradeSettings
from scalper.strategies.registry import get_strategy


@dataclass(frozen=True, slots=True)
class LabelSpec:
    take_profit_pct: Decimal = Decimal("0.30")
    stop_loss_pct: Decimal = Decimal("0.20")
    horizon_bars: int = 15
    candle_interval: str = "1m"
    assumed_spread_bps: Decimal = Decimal("1")
    slippage_bps: Decimal = Decimal("2")
    maker_fee_rate: Decimal = Decimal("0.0000")
    taker_fee_rate: Decimal = Decimal("0.0005")
    entry_liquidity: str = "maker"
    candidate_only: bool = False

    def __post_init__(self) -> None:
        if self.take_profit_pct <= 0 or self.stop_loss_pct <= 0:
            raise ValueError("take_profit_pct and stop_loss_pct must be positive")
        if self.horizon_bars < 1:
            raise ValueError("horizon_bars must be >= 1")
        if self.maker_fee_rate < 0 or self.taker_fee_rate < 0:
            raise ValueError("maker_fee_rate and taker_fee_rate must be >= 0")
        if self.entry_liquidity not in {"maker", "taker"}:
            raise ValueError("entry_liquidity must be 'maker' or 'taker'")
        if self.candle_interval not in {"1m", "5m"}:
            raise ValueError("candle_interval must be '1m' or '5m'")

    def to_json(self) -> dict[str, Any]:
        return {
            "take_profit_pct": plain(self.take_profit_pct),
            "stop_loss_pct": plain(self.stop_loss_pct),
            "horizon_bars": self.horizon_bars,
            "candle_interval": self.candle_interval,
            "assumed_spread_bps": plain(self.assumed_spread_bps),
            "slippage_bps": plain(self.slippage_bps),
            "maker_fee_rate": plain(self.maker_fee_rate),
            "taker_fee_rate": plain(self.taker_fee_rate),
            "entry_liquidity": self.entry_liquidity,
            "candidate_only": self.candidate_only,
            "net_of_fees": True,
            "tie_rule": "stop_loss_first",
            "entry_timing": "next_bar_open",
        }


@dataclass(frozen=True, slots=True)
class LabeledDataset:
    X: npt.NDArray[np.float64]
    y: npt.NDArray[np.int64]
    bar_indices: list[int]
    event_end_indices: list[int]
    timestamps: list[datetime]
    feature_names: tuple[str, ...] = FEATURE_NAMES
    feature_set_hash: str = FEATURE_SET_HASH


def resolve_triple_barrier(
    candles: Sequence[Candle],
    decision_idx: int,
    spec: LabelSpec,
) -> tuple[int, int] | None:
    """Resolve ``(label, event_end_idx)`` for a decision made at ``candles[decision_idx]`` close.

    Returns ``None`` if fewer than ``spec.horizon_bars`` future bars exist after ``decision_idx``,
    preventing right-censoring bias.
    """
    end_horizon = decision_idx + spec.horizon_bars
    if decision_idx < 0 or end_horizon >= len(candles):
        return None

    half_sp = bps(spec.assumed_spread_bps) / Decimal(2)
    slip = bps(spec.slippage_bps)
    entry_fee_rate = spec.maker_fee_rate if spec.entry_liquidity == "maker" else spec.taker_fee_rate
    exit_fee_rate = spec.taker_fee_rate

    entry_bar = candles[decision_idx + 1]
    if spec.entry_liquidity == "taker":
        ask_open = entry_bar.open * (Decimal(1) + half_sp)
        entry_px = ask_open * (Decimal(1) + slip)
    else:
        entry_px = entry_bar.open
    tp_px = entry_px * (Decimal(1) + spec.take_profit_pct / Decimal(100))
    sl_px = entry_px * (Decimal(1) - spec.stop_loss_pct / Decimal(100))

    entry_cost = entry_px * (Decimal(1) + entry_fee_rate)
    tp_exit_px = tp_px * (Decimal(1) - slip)
    tp_net_proceeds = tp_exit_px * (Decimal(1) - exit_fee_rate)

    for k in range(decision_idx + 1, end_horizon + 1):
        bar = candles[k]
        bid_low = bar.low * (Decimal(1) - half_sp)
        bid_high = bar.high * (Decimal(1) - half_sp)
        hit_sl = bid_low <= sl_px
        hit_tp = bid_high >= tp_px
        if hit_sl:
            # Conservative tie-breaker: stop-loss wins if both touched in the same bar.
            return 0, k
        if hit_tp:
            # Positive label requires net-after-fee-and-exit-slippage profitability.
            return (1 if tp_net_proceeds > entry_cost else 0), k

    return 0, end_horizon


def _synthetic_book(mid: Decimal, spread_bps_val: Decimal, ts: datetime) -> BookTop:
    half = mid * bps(spread_bps_val) / Decimal(2)
    bid = mid - half
    ask = mid + half
    depth = Decimal("10000000")
    return BookTop(
        best_bid=bid,
        best_ask=ask,
        best_bid_qty=Decimal(100),
        best_ask_qty=Decimal(100),
        mid=mid,
        spread=ask - bid,
        spread_bps=spread_bps_val,
        bid_depth_quote=depth,
        ask_depth_quote=depth,
        imbalance=Decimal(0),
        depth_levels=10,
        ts=ts,
    )


def build_labeled_dataset(
    candles: Sequence[Candle],
    spec: LabelSpec,
    *,
    symbol: str = "BTC/USD",
    strategy_code: str = "ema_scalper",
    strategy_params: dict[str, Any] | None = None,
) -> LabeledDataset:
    """Build ``(X, y)`` where row ``i`` uses ONLY features up to ``bar_indices[i]`` and label
    from ``bar_indices[i] + 1 .. event_end_indices[i]``."""
    for i in range(1, len(candles)):
        if candles[i].open_time <= candles[i - 1].open_time:
            raise ValueError("candles must be strictly sorted by ascending open_time")

    raw_params = strategy_params or {}
    params = EmaScalperParams.model_validate(raw_params)
    extractor = OnlineFeatureExtractor(symbol=symbol, cfg=params.feature_config())

    strat = None
    if spec.candidate_only:
        strat_spec = get_strategy(strategy_code)
        # Use zero-fee settings when screening candidate technical setups so meta-labeling
        # learns signal quality across fee tiers.
        settings = TradeSettings(
            take_profit_pct=spec.take_profit_pct,
            stop_loss_pct=spec.stop_loss_pct,
            max_spread_bps=Decimal("50"),
            expected_slippage_bps=Decimal("0"),
            fees=FeeModel(Decimal("0"), Decimal("0")),
        )
        strat = strat_spec.create(raw_params, settings)

    x_rows: list[tuple[float, ...]] = []
    y_rows: list[int] = []
    b_idx: list[int] = []
    end_idx: list[int] = []
    ts_list: list[datetime] = []

    for idx, bar in enumerate(candles):
        vec = extractor.step(bar)
        if vec is None:
            continue
        if strat is not None:
            book = _synthetic_book(bar.close, spec.assumed_spread_bps, bar.close_time)
            ctx = extractor.engine.context(book, feed_live=True, now=bar.close_time)
            if not strat.evaluate_entry(ctx).is_entry:
                continue
        outcome = resolve_triple_barrier(candles, idx, spec)
        if outcome is None:
            continue
        label, ev_end = outcome
        x_rows.append(vec)
        y_rows.append(label)
        b_idx.append(idx)
        end_idx.append(ev_end)
        ts_list.append(bar.close_time)

    if not x_rows:
        return LabeledDataset(
            X=np.empty((0, len(FEATURE_NAMES)), dtype=np.float64),
            y=np.empty((0,), dtype=np.int64),
            bar_indices=[],
            event_end_indices=[],
            timestamps=[],
        )

    return LabeledDataset(
        X=np.asarray(x_rows, dtype=np.float64),
        y=np.asarray(y_rows, dtype=np.int64),
        bar_indices=b_idx,
        event_end_indices=end_idx,
        timestamps=ts_list,
    )
