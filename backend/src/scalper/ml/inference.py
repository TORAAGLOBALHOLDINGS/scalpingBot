"""Online decision-support inference logging and ex-post prediction outcome resolution."""

from __future__ import annotations

import bisect
import uuid
from datetime import UTC, datetime, timedelta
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


def _spec_from_json(raw: dict[str, object]) -> LabelSpec:
    return LabelSpec(
        take_profit_pct=Decimal(str(raw.get("take_profit_pct", "0.30"))),
        stop_loss_pct=Decimal(str(raw.get("stop_loss_pct", "0.20"))),
        horizon_bars=int(str(raw.get("horizon_bars", 15))),
        assumed_spread_bps=Decimal(str(raw.get("assumed_spread_bps", "1"))),
        slippage_bps=Decimal(str(raw.get("slippage_bps", "2"))),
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
    triple-barrier horizon has elapsed."""
    current = now or datetime.now(UTC)
    step = INTERVALS[interval]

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
    eligible: list[tuple[AIPrediction, LabelSpec]] = []
    min_ts: datetime | None = None
    max_end: datetime | None = None

    for pred, mv in rows:
        spec = specs.get(mv.id)
        if spec is None:
            spec = _spec_from_json(mv.label_spec or {})
            specs[mv.id] = spec
        needed_end = pred.ts + step * (spec.horizon_bars + 1)
        if needed_end > current:
            continue
        eligible.append((pred, spec))
        start_q = pred.ts - step * 2
        min_ts = start_q if min_ts is None else min(min_ts, start_q)
        max_end = needed_end if max_end is None else max(max_end, needed_end)

    if not eligible or min_ts is None or max_end is None:
        return 0

    candles = await store.load_candles(
        db, exchange, symbol, interval, min_ts, max_end + timedelta(minutes=1)
    )
    if len(candles) < 2:
        return 0

    close_times = [c.close_time for c in candles]
    resolved = 0
    for pred, spec in eligible:
        pos = bisect.bisect_right(close_times, pred.ts) - 1
        if pos < 0:
            continue
        # Ensure matched candle close_time is within one bar step of pred.ts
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
