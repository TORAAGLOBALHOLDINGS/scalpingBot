"""Operator CLI.

python -m scalper.cli backfill --symbol BTC/USD --interval 1m --days 30
python -m scalper.cli repair-gaps --symbol BTC/USD --hours 48
python -m scalper.cli find-gaps --symbol BTC/USD --hours 24
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from scalper.core.config import get_settings
from scalper.core.db import dispose_engine, get_sessionmaker
from scalper.core.logging import configure_logging
from scalper.exchanges.registry import get_spec
from scalper.marketdata import store
from scalper.marketdata.backfill import Backfiller
from scalper.marketdata.models import INTERVALS, floor_time


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="scalper")
    sub = p.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("backfill", help="Load historical candles from the exchange REST API")
    b.add_argument("--symbol", default="BTC/USD")
    b.add_argument("--interval", choices=sorted(INTERVALS), default="1m")
    b.add_argument("--days", type=float, default=7.0)
    for name in ("repair-gaps", "find-gaps"):
        g = sub.add_parser(name)
        g.add_argument("--symbol", default="BTC/USD")
        g.add_argument("--hours", type=float, default=24.0)
    sp = sub.add_parser("signal-preview", help="HYPOTHETICAL strategy signal statistics")
    sp.add_argument("--symbol", default="BTC/USD")
    sp.add_argument("--days", type=float, default=3.0)
    sp.add_argument("--spread-bps", type=Decimal, default=Decimal("1"))
    sp.add_argument("--tp-pct", type=Decimal, default=Decimal("0.6"))
    sp.add_argument("--sl-pct", type=Decimal, default=Decimal("0.4"))
    sp.add_argument("--maker-rate", type=Decimal, default=None)
    sp.add_argument("--taker-rate", type=Decimal, default=None)
    sp.add_argument("--slippage-bps", type=Decimal, default=Decimal("2"))
    sp.add_argument("--params", default="{}", help="JSON strategy params override")

    bt = sub.add_parser("backtest", help="HYPOTHETICAL historical backtest over stored candles")
    bt.add_argument("--symbol", default="BTC/USD")
    bt.add_argument("--interval", choices=["1m", "5m"], default="1m")
    bt.add_argument("--days", type=float, default=7.0)
    bt.add_argument("--initial-equity", type=Decimal, default=Decimal("10000"))
    bt.add_argument("--spread-bps", type=Decimal, default=Decimal("1"))
    bt.add_argument("--slippage-bps", type=Decimal, default=Decimal("2"))
    bt.add_argument("--tp-pct", type=Decimal, default=Decimal("0.6"))
    bt.add_argument("--sl-pct", type=Decimal, default=Decimal("0.35"))
    bt.add_argument("--maker-rate", type=Decimal, default=Decimal("0.006"))
    bt.add_argument("--taker-rate", type=Decimal, default=Decimal("0.012"))
    bt.add_argument("--params", default="{}", help="JSON strategy params override")

    tm = sub.add_parser("train-model", help="Train, calibrate, evaluate, and register an ML filter")
    tm.add_argument("--symbol", default="BTC/USD")
    tm.add_argument("--interval", choices=["1m", "5m"], default="1m")
    tm.add_argument("--days", type=float, default=7.0)
    tm.add_argument("--algorithm", choices=["xgboost", "logreg"], default="xgboost")
    tm.add_argument(
        "--calibration", choices=["auto", "sigmoid", "isotonic", "none"], default="auto"
    )
    tm.add_argument("--tp-pct", type=Decimal, default=Decimal("0.30"))
    tm.add_argument("--sl-pct", type=Decimal, default=Decimal("0.20"))
    tm.add_argument("--horizon-bars", type=int, default=15)
    tm.add_argument("--maker-rate", type=Decimal, default=Decimal("0.0000"))
    tm.add_argument("--taker-rate", type=Decimal, default=Decimal("0.0005"))
    tm.add_argument("--entry-liquidity", choices=["maker", "taker"], default="maker")
    tm.add_argument("--threshold", type=Decimal, default=Decimal("0.55"))
    tm.add_argument("--candidate-only", dest="candidate_only", action="store_true")
    tm.add_argument(
        "--all-bars",
        dest="candidate_only",
        action="store_false",
        help="Train on all bars instead of meta-labeling candidate strategy signals only",
    )
    tm.set_defaults(candidate_only=True)
    tm.add_argument("--no-auto-promote", action="store_true")
    tm.add_argument("--force-promote", action="store_true")
    return p


async def _run(args: argparse.Namespace) -> int:
    settings = get_settings()
    spec = get_spec(settings.md_exchange)
    adapter = spec.market_data()
    sessions = get_sessionmaker()
    bf = Backfiller(adapter, sessions, spec.id)
    try:
        now = datetime.now(UTC)
        if args.cmd == "backfill":
            step = INTERVALS[args.interval]
            end = floor_time(now, step)
            start = end - timedelta(days=args.days)
            # Chunk by day so progress is visible and failures are resumable.
            cursor = start
            while cursor < end:
                chunk_end = min(end, cursor + timedelta(days=1))
                r = await bf.backfill_range(args.symbol, args.interval, cursor, chunk_end)
                print(
                    f"{cursor:%Y-%m-%d %H:%M} → {chunk_end:%Y-%m-%d %H:%M}: "
                    f"fetched={r.fetched} ffill={r.forward_filled} written={r.written}"
                )
                cursor = chunk_end
        elif args.cmd == "repair-gaps":
            n = await bf.detect_and_repair(args.symbol, timedelta(hours=args.hours))
            print(f"repaired ranges: {n}")
        elif args.cmd == "signal-preview":
            import json

            from scalper.accounting.fees import FeeModel
            from scalper.strategies.ema_scalper import EmaScalperParams, TradeSettings
            from scalper.strategies.preview import preview
            from scalper.strategies.registry import get_strategy

            fees = (
                FeeModel(args.maker_rate, args.taker_rate)
                if args.maker_rate is not None and args.taker_rate is not None
                else FeeModel.from_fee_tier(None)
            )
            settings_ = TradeSettings(
                take_profit_pct=args.tp_pct,
                stop_loss_pct=args.sl_pct,
                max_spread_bps=Decimal("5"),
                expected_slippage_bps=args.slippage_bps,
                fees=fees,
            )
            spec_ = get_strategy("ema_scalper")
            params = EmaScalperParams.model_validate(json.loads(args.params))
            strategy = spec_.create(params.model_dump(), settings_)
            end = floor_time(now, INTERVALS["1m"])
            async with sessions() as db:
                candles = await store.load_candles(
                    db, spec.id, args.symbol, "1m", end - timedelta(days=args.days), end
                )
            print(
                f"fees: maker={fees.maker_rate} taker={fees.taker_rate}  tp={args.tp_pct}% "
                f"sl={args.sl_pct}%  assumed spread={args.spread_bps} bps"
            )
            print(
                preview(
                    strategy, params.feature_config(), candles, spread_bps=args.spread_bps
                ).report()
            )
        elif args.cmd == "backtest":
            import json

            from scalper.backtest.engine import BacktestConfig, run_backtest

            end = floor_time(now, INTERVALS[args.interval])
            async with sessions() as db:
                candles = await store.load_candles(
                    db, spec.id, args.symbol, args.interval, end - timedelta(days=args.days), end
                )
            cfg = BacktestConfig(
                symbol=args.symbol,
                candle_interval=args.interval,
                strategy_params=json.loads(args.params),
                initial_equity=args.initial_equity,
                maker_fee_rate=args.maker_rate,
                taker_fee_rate=args.taker_rate,
                assumed_spread_bps=args.spread_bps,
                slippage_bps=args.slippage_bps,
                take_profit_pct=args.tp_pct,
                stop_loss_pct=args.sl_pct,
            )
            res = run_backtest(candles, cfg)
            print(json.dumps(res.metrics.to_json(), indent=2))
        elif args.cmd == "train-model":
            import json

            from scalper.ml.labeling import LabelSpec
            from scalper.ml.registry import register_trained_model
            from scalper.ml.training import TrainingConfig, train_model

            end = floor_time(now, INTERVALS[args.interval])
            start = end - timedelta(days=args.days)
            async with sessions() as db:
                candles = await store.load_candles(
                    db, spec.id, args.symbol, args.interval, start, end
                )
            expected_bars = int(
                (end - start).total_seconds() // INTERVALS[args.interval].total_seconds()
            )
            print(
                f"Loaded {len(candles)}/{expected_bars} stored {args.interval} candles for "
                f"{args.symbol} ({start:%Y-%m-%d %H:%M} → {end:%Y-%m-%d %H:%M} UTC)",
                file=sys.stderr,
            )
            if len(candles) < 200:
                print(
                    f"ERROR: Insufficient historical {args.interval} candles in database "
                    f"(found {len(candles)}, need >= 200 for purged train/val/test split).\n"
                    f"Run backfill first:\n"
                    f"  python -m scalper.cli backfill --symbol {args.symbol} "
                    f"--interval {args.interval} --days {args.days}",
                    file=sys.stderr,
                )
                return 2
            tcfg = TrainingConfig(
                model_name=settings.ml_default_model_name,
                symbol=args.symbol,
                candle_interval=args.interval,
                algorithm=args.algorithm,
                calibration=args.calibration,
                strategy_params={"entry_liquidity": args.entry_liquidity},
                label_spec=LabelSpec(
                    take_profit_pct=args.tp_pct,
                    stop_loss_pct=args.sl_pct,
                    horizon_bars=args.horizon_bars,
                    candle_interval=args.interval,
                    maker_fee_rate=args.maker_rate,
                    taker_fee_rate=args.taker_rate,
                    entry_liquidity=args.entry_liquidity,
                    candidate_only=args.candidate_only,
                ),
                confidence_threshold=args.threshold,
                auto_promote=not args.no_auto_promote,
                eval_maker_fee_rate=args.maker_rate,
                eval_taker_fee_rate=args.taker_rate,
            )
            try:
                out = train_model(candles, tcfg)
            except ValueError as exc:
                print(
                    f"ERROR: Model training could not build valid folds: {exc}\n"
                    f"Ensure historical candles are backfilled (python -m scalper.cli backfill "
                    f"--days {max(14, int(args.days))}).",
                    file=sys.stderr,
                )
                return 2
            async with sessions() as db:
                mv, _ = await register_trained_model(
                    db,
                    out,
                    artifacts_dir=settings.ml_artifacts_dir,
                    force_promote=args.force_promote,
                )
            summary = {
                "model_version_id": str(mv.id),
                "name": mv.name,
                "version": mv.version,
                "algorithm": mv.algorithm,
                "calibration": mv.calibration,
                "status": mv.status.value,
                "artifact_uri": mv.artifact_uri,
                "artifact_sha256": mv.artifact_sha256,
                "metrics": mv.metrics,
            }
            print(json.dumps(summary, indent=2))
        else:
            end = floor_time(now - timedelta(minutes=2), INTERVALS["1m"])
            async with sessions() as db:
                missing = await store.find_missing_open_times(
                    db, spec.id, args.symbol, "1m", end - timedelta(hours=args.hours), end
                )
            for lo, hi in store.group_contiguous(missing, INTERVALS["1m"]):
                minutes = int((hi - lo).total_seconds() // 60)
                print(f"gap {lo.isoformat()} → {hi.isoformat()} ({minutes} min)")
            print(f"missing/partial minutes: {len(missing)}")
        return 0
    finally:
        await adapter.close()
        await dispose_engine()


def main() -> int:
    settings = get_settings()
    configure_logging(settings.log_level, json=False)
    return asyncio.run(_run(_parser().parse_args()))


if __name__ == "__main__":
    sys.exit(main())
