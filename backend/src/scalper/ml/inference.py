"""Online decision-support inference logging and ex-post prediction outcome resolution."""

from __future__ import annotations

import bisect
import uuid
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from scalper.core.metrics import AI_PREDICTIONS
from scalper.core.money import quantize_db
from scalper.db.models import AIPrediction, ModelVersion
from scalper.marketdata import store
from scalper.marketdata.models import INTERVALS
from scalper.ml.bundle import LoadedModel
from scalper.ml.labeling import LabelSpec, resolve_triple_barrier


def record_prediction(
    db: AsyncSession,
    *,
    model: LoadedModel,
    ts: datetime,
    probability: Decimal,
    threshold: Decimal,
    bot_id: uuid.UUID | None = None,
    signal_id: uuid.UUID | None = None,
) -> AIPrediction | None:
    """Persist an ``AIPrediction`` row when ``model`` is backed by a registered ``ModelVersion``."""
    if model.model_version_id is None:
        return None
    prob = min(Decimal(1), max(Decimal(0), quantize_db(probability)))
    thr = min(Decimal(1), max(Decimal(0), quantize_db(threshold)))
    passed = prob >= thr
    row = AIPrediction(
        model_version_id=model.model_version_id,
        bot_id=bot_id,
        signal_id=signal_id,
        ts=ts,
        probability=prob,
        threshold=thr,
        passed=passed,
    )
    db.add(row)
    AI_PREDICTIONS.labels("passed" if passed else "vetoed").inc()
    return row


def _spec_from_json(raw: dict[str, object], *, default_interval: str = "1m") -> LabelSpec:
    raw_interval = str(raw.get("candle_interval", default_interval))
    candle_interval = raw_interval if raw_interval in {"1m", "5m"} else "1m"
    raw_liq = str(raw.get("entry_liquidity", "maker"))
    entry_liquidity = raw_liq if raw_liq in {"maker", "taker"} else "maker"
    return LabelSpec(
        take_profit_pct=Decimal(str(raw.get("take_profit_pct", "0.30"))),
        stop_loss_pct=Decimal(str(raw.get("stop_loss_pct", "0.20"))),
        horizon_bars=int(str(raw.get("horizon_bars", 15))),
        candle_interval=candle_interval,
        assumed_spread_bps=Decimal(str(raw.get("assumed_spread_bps", "1"))),
        slippage_bps=Decimal(str(raw.get("slippage_bps", "2"))),
        maker_fee_rate=Decimal(str(raw.get("maker_fee_rate", "0.0000"))),
        taker_fee_rate=Decimal(str(raw.get("taker_fee_rate", "0.0005"))),
        entry_liquidity=entry_liquidity,
        candidate_only=bool(raw.get("candidate_only", False)),
    )


async def resolve_pending_predictions(
    db: AsyncSession,
    *,
    exchange: str = "coinbase",
    symbol: str = "BTC/USD",
    interval: str = "1m",
    now: datetime | None = None,
    limit: int = 200,
) -> int:
    """Score unresolved ``AIPrediction`` rows (both accepted and vetoed!) once their
    triple-barrier horizon has elapsed, grouping each prediction by its own ``ModelVersion``
    ``candle_interval`` so ``1m`` and ``5m`` models never cross-contaminate horizons."""
    current = now or datetime.now(UTC)

    rows = (
        await db.execute(
            select(AIPrediction, ModelVersion)
            .join(ModelVersion, ModelVersion.id == AIPrediction.model_version_id)
            .where(AIPrediction.realized_label.is_(None))
            .order_by(AIPrediction.ts.asc())
            .limit(limit)
        )
    ).all()
    if not rows:
        return 0

    specs: dict[uuid.UUID, LabelSpec] = {}
    by_interval: dict[str, list[tuple[AIPrediction, LabelSpec]]] = {}
    bounds_by_interval: dict[str, tuple[datetime, datetime]] = {}

    for pred, mv in rows:
        spec = specs.get(mv.id)
        if spec is None:
            spec = _spec_from_json(mv.label_spec or {}, default_interval=interval)
            specs[mv.id] = spec
        spec_interval = spec.candle_interval if spec.candle_interval in INTERVALS else interval
        step = INTERVALS[spec_interval]
        needed_end = pred.ts + step * (spec.horizon_bars + 1)
        if needed_end > current:
            continue
        by_interval.setdefault(spec_interval, []).append((pred, spec))
        start_q = pred.ts - step * 2
        if spec_interval not in bounds_by_interval:
            bounds_by_interval[spec_interval] = (start_q, needed_end)
        else:
            prev_min, prev_max = bounds_by_interval[spec_interval]
            bounds_by_interval[spec_interval] = (min(prev_min, start_q), max(prev_max, needed_end))

    if not by_interval:
        return 0

    resolved = 0
    for spec_interval, eligible in by_interval.items():
        step = INTERVALS[spec_interval]
        min_ts, max_end = bounds_by_interval[spec_interval]
        candles = await store.load_candles(
            db, exchange, symbol, spec_interval, min_ts, max_end + step
        )
        if len(candles) < 2:
            continue
        close_times = [c.close_time for c in candles]
        for pred, spec in eligible:
            pos = bisect.bisect_right(close_times, pred.ts) - 1
            if pos < 0:
                continue
            if abs((candles[pos].close_time - pred.ts).total_seconds()) > step.total_seconds():
                continue
            outcome = resolve_triple_barrier(candles, pos, spec)
            if outcome is None:
                continue
            label, end_idx = outcome
            pred.realized_label = label
            pred.realized_at = candles[end_idx].close_time
            resolved += 1

    if resolved:
        await db.flush()
    return resolved
