"""Database-backed backtest execution service."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from scalper.backtest.engine import BacktestConfig, BacktestResult, run_backtest
from scalper.core.config import get_settings
from scalper.core.errors import AppError
from scalper.db.models import BacktestRun, BacktestTrade
from scalper.domain.enums import RunStatus
from scalper.exchanges.rules import default_product_rules
from scalper.marketdata import store
from scalper.ml.bundle import LoadedModel
from scalper.ml.registry import load_active_model
from scalper.strategies.ema_scalper import EmaScalperParams
from scalper.strategies.registry import get_strategy


async def execute_backtest_run(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    cfg: BacktestConfig,
    data_start: datetime,
    data_end: datetime,
    exchange: str = "coinbase",
) -> tuple[BacktestRun, list[BacktestTrade], BacktestResult]:
    if data_end <= data_start:
        raise AppError(422, "invalid_range", "data_end must be after data_start")

    # Validate strategy exists and params conform before touching candles.
    get_strategy(cfg.strategy_code)
    params = EmaScalperParams.model_validate(cfg.strategy_params)
    min_bars = (
        max(
            params.ema_slow + 1,
            params.rsi_period + 1,
            params.atr_period + 1,
            params.vwap_window,
            params.momentum_lookback + 1,
            params.volume_lookback + 1,
        )
        + 2
    )

    candles = await store.load_candles(
        db, exchange, cfg.symbol, cfg.candle_interval, data_start, data_end
    )
    if len(candles) < min_bars:
        raise AppError(
            422,
            "insufficient_market_data",
            f"Found {len(candles)} closed {cfg.candle_interval} candles in range; "
            f"at least {min_bars} are required for indicator warm-up and execution.",
        )

    predictor: LoadedModel | None = None
    model_version_id: uuid.UUID | None = None
    if cfg.use_ai_filter:
        active = await load_active_model(db, get_settings().ml_default_model_name)
        if active is not None:
            mv, predictor = active
            model_version_id = mv.id

    now = datetime.now(UTC)
    run = BacktestRun(
        user_id=user_id,
        strategy_code=cfg.strategy_code,
        symbol=cfg.symbol,
        candle_interval=cfg.candle_interval,
        data_start=data_start,
        data_end=data_end,
        config=cfg.to_config_json(),
        cost_assumptions=cfg.to_costs_json(),
        model_version_id=model_version_id,
        status=RunStatus.RUNNING,
        started_at=now,
        hypothetical=True,
    )
    db.add(run)
    await db.flush()

    try:
        result = run_backtest(
            candles,
            cfg,
            rules=default_product_rules(cfg.symbol),
            predictor=predictor,
        )
    except Exception as exc:
        run.status = RunStatus.FAILED
        run.error = str(exc)[:2000]
        run.finished_at = datetime.now(UTC)
        await db.commit()
        raise

    trade_rows: list[BacktestTrade] = []
    for t in result.trades:
        row = BacktestTrade(
            backtest_run_id=run.id,
            entry_price=t.entry_price,
            exit_price=t.exit_price,
            quantity=t.quantity,
            entry_time=t.entry_time,
            exit_time=t.exit_time,
            fees_quote=t.fees_quote,
            slippage_quote=t.slippage_quote,
            gross_pnl=t.gross_pnl,
            net_pnl=t.net_pnl,
            outcome=t.outcome,
            exit_reason=t.exit_reason,
            ai_probability=t.ai_probability,
        )
        db.add(row)
        trade_rows.append(row)

    run.metrics = result.metrics.to_json()
    run.equity_curve = result.sampled_curve_json()
    run.status = RunStatus.COMPLETED
    run.finished_at = datetime.now(UTC)
    await db.commit()
    await db.refresh(run)
    return run, trade_rows, result
