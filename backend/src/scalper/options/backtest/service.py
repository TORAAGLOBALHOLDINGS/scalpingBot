"""Application service for Options Backtesting: persistence, historical quote querying, strategy
version comparison, and CSV/JSON export (§9)."""

from __future__ import annotations

import csv
import io
import json
import uuid
from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from scalper.core.audit import record_audit
from scalper.core.errors import AppError
from scalper.db.models.identity import User
from scalper.options.backtest.engine import (
    BacktestConfigSpec,
    HistoricalOptionQuotePoint,
    run_options_backtest,
)
from scalper.options.backtest.importer import (
    MAX_HTTP_IMPORT_BYTES,
    HistoricalQuoteImportSummary,
    QuoteArchiveCoverage,
    import_historical_option_quotes,
    list_quote_archive_coverage,
)
from scalper.options.backtest.tournament import (
    WalkForwardTournamentSummary,
    run_walk_forward_tournament,
)
from scalper.options.domain.enums import OptionsStrategyKind
from scalper.options.domain.occ import InvalidOccSymbol, OccSymbol
from scalper.options.marketdata.bar_store import load_underlying_bars, merge_bar_series
from scalper.options.marketdata.calendar import NY
from scalper.options.marketdata.quotes import (
    OptionsQuoteCache,
    UnderlyingBar,
    get_options_quote_cache,
)
from scalper.options.persistence.models import (
    OptionsBacktestResult,
    OptionsBacktestRun,
    OptionsMarketQuote,
    OptionsStrategy,
    OptionsStrategyVersion,
)
from scalper.options.services.config import OptionsConfigService, normalize_symbols
from scalper.options.services.market_and_risk import OptionsMarketAndRiskService
from scalper.options.strategies.service import OptionsStrategyService


def _align_bars_to_quote_archive(
    bars: Sequence[UnderlyingBar],
    quotes: Sequence[HistoricalOptionQuotePoint],
    *,
    min_bars: int = 18,
) -> Sequence[UnderlyingBar]:
    """Restrict cached 24h equity bars to the RTH window covered by archived OPRA quotes."""
    if not bars or not quotes:
        return bars
    q_min = quotes[0].ts - timedelta(minutes=5)
    q_max = quotes[-1].ts + timedelta(minutes=5)
    in_span = [b for b in bars if q_min <= b.ts <= q_max]
    rth_in_span = [
        b
        for b in in_span
        if 9 * 60 + 30 <= (b.ts.astimezone(NY).hour * 60 + b.ts.astimezone(NY).minute) < 16 * 60
    ]
    if len(rth_in_span) >= min_bars:
        return rth_in_span
    if len(in_span) >= min_bars:
        return in_span
    return bars


class OptionsBacktestService:
    def __init__(
        self,
        db: AsyncSession,
        config: OptionsConfigService,
        market_risk: OptionsMarketAndRiskService,
        *,
        quote_cache: OptionsQuoteCache | None = None,
    ) -> None:
        self.db = db
        self.config = config
        self.market_risk = market_risk
        self.cache = quote_cache or get_options_quote_cache()

    async def _load_historical_quotes(
        self, symbols: list[str], start_date: date, end_date: date
    ) -> tuple[
        dict[str, list[HistoricalOptionQuotePoint]],
        dict[str, list[UnderlyingBar]],
    ]:
        start_dt = datetime.combine(start_date, time.min, tzinfo=UTC)
        end_dt = datetime.combine(end_date, time.max, tzinfo=UTC)
        sym_set = {s.upper() for s in symbols}
        prefix_clauses = []
        for s in sorted(sym_set):
            padded_root = f"{s:<6}"
            prefix_clauses.append(OptionsMarketQuote.occ_symbol.like(f"{padded_root}%"))
            prefix_clauses.append(OptionsMarketQuote.occ_symbol.like(f"{s}2%"))
        stmt = select(OptionsMarketQuote).where(
            OptionsMarketQuote.ts >= start_dt,
            OptionsMarketQuote.ts <= end_dt,
        )
        if prefix_clauses:
            stmt = stmt.where(or_(*prefix_clauses))
        rows = list(
            (
                await self.db.execute(stmt.order_by(OptionsMarketQuote.ts.asc()).limit(250000))
            ).scalars()
        )
        out: dict[str, list[HistoricalOptionQuotePoint]] = {s: [] for s in sym_set}
        spot_buckets: dict[str, dict[datetime, list[Decimal]]] = {
            s: defaultdict(list) for s in sym_set
        }
        for r in rows:
            try:
                occ = OccSymbol.parse(r.occ_symbol)
            except InvalidOccSymbol:
                continue
            if occ.root in sym_set:
                out[occ.root].append(
                    HistoricalOptionQuotePoint(
                        ts=r.ts,
                        occ_symbol=occ.padded(),
                        underlying_symbol=occ.root,
                        expiration_date=occ.expiration,
                        right=occ.right,
                        strike=occ.strike,
                        bid=r.bid,
                        ask=r.ask,
                    )
                )
                if r.underlying_price is not None and r.underlying_price > 0:
                    b_ts = r.ts.replace(minute=(r.ts.minute // 5) * 5, second=0, microsecond=0)
                    spot_buckets[occ.root][b_ts].append(r.underlying_price)

        derived_bars: dict[str, list[UnderlyingBar]] = {}
        for sym, bmap in spot_buckets.items():
            if not bmap:
                continue
            derived_bars[sym] = [
                UnderlyingBar(
                    symbol=sym,
                    ts=ts_k,
                    open=pxs[0],
                    high=max(pxs),
                    low=min(pxs),
                    close=pxs[-1],
                    volume=Decimal("150000"),
                    vwap=sum(pxs, Decimal(0)) / Decimal(len(pxs)),
                )
                for ts_k, pxs in sorted(bmap.items())
            ]
        return out, derived_bars

    async def import_quotes(
        self,
        user: User,
        *,
        fmt: str,
        payload: str,
        source: str = "imported",
        derive_underlying_bars: bool = True,
    ) -> HistoricalQuoteImportSummary:
        if len(payload.encode("utf-8")) > MAX_HTTP_IMPORT_BYTES:
            raise AppError(
                413,
                "import_payload_too_large",
                "Import payload exceeds 2 MB HTTP limit; use the CLI importer for larger files.",
            )
        summary = await import_historical_option_quotes(
            self.db,
            fmt=fmt,
            payload=payload,
            source=source,
            derive_underlying_bars=derive_underlying_bars,
            quote_cache=self.cache,
        )
        record_audit(
            self.db,
            action="options.backtest.import_quotes",
            user_id=user.id,
            entity_type="options_market_quotes",
            details={
                "format": fmt,
                "contracts_upserted": summary.contracts_upserted,
                "quotes_upserted": summary.quotes_upserted,
                "skipped_invalid_rows": summary.skipped_invalid_rows,
                "underlyings": summary.underlyings,
            },
        )
        await self.db.commit()
        return summary

    async def list_quote_coverage(self) -> list[QuoteArchiveCoverage]:
        return await list_quote_archive_coverage(self.db)

    async def create_and_run_backtest(
        self,
        user: User,
        *,
        strategy_id: uuid.UUID | None,
        strategy_kind: OptionsStrategyKind | None = None,
        strategy_version: int | None = None,
        underlyings: list[str] | None = None,
        start_date: date,
        end_date: date,
        min_dte: int | None = None,
        max_dte: int | None = None,
        starting_capital: Decimal | None = None,
        max_premium_per_trade: Decimal | None = None,
        slippage_bps: Decimal = Decimal("25"),
        refresh_live_bars: bool = False,
        override_bars: dict[str, Sequence[UnderlyingBar]] | None = None,
        override_quotes: dict[str, Sequence[HistoricalOptionQuotePoint]] | None = None,
    ) -> tuple[OptionsBacktestRun, OptionsBacktestResult]:
        if start_date > end_date:
            raise AppError(422, "invalid_date_range", "start_date must be <= end_date.")

        prof = await self.config.get_default_profile(user)
        params: dict[str, Any] = {}
        exit_rules: dict[str, Any] = {}
        resolved_ver = 1
        resolved_kind = strategy_kind or OptionsStrategyKind.VWAP_BREAKOUT_RETEST
        syms = normalize_symbols(underlyings or list(prof.allowed_underlyings)[:3])

        if strategy_id is not None:
            strat = await self.db.get(OptionsStrategy, strategy_id)
            if strat is None or strat.user_id != user.id:
                raise AppError(404, "strategy_not_found", "Options strategy not found.")
            resolved_kind = strat.strategy_kind
            resolved_ver = strategy_version or strat.active_version
            ver_row = (
                await self.db.execute(
                    select(OptionsStrategyVersion).where(
                        OptionsStrategyVersion.strategy_id == strat.id,
                        OptionsStrategyVersion.version == resolved_ver,
                    )
                )
            ).scalar_one_or_none()
            if ver_row is not None:
                params = dict(ver_row.parameters or {})
                exit_rules = dict(ver_row.exit_rules or {})
            if not underlyings and strat.underlyings:
                syms = normalize_symbols([str(s) for s in strat.underlyings])

        if refresh_live_bars and override_bars is None:
            await self.market_risk.scan_watchlist(user, refresh_live=True, collect_timeout_s=2.0)

        bars_map: dict[str, Sequence[UnderlyingBar]] = {}
        if override_bars is not None:
            bars_map = dict(override_bars)
        else:
            persisted = await load_underlying_bars(
                self.db,
                syms,
                timeframe="5m",
                start_dt=datetime.combine(start_date, time.min, tzinfo=UTC),
                end_dt=datetime.combine(end_date, time.max, tzinfo=UTC),
            )
            for s in syms:
                cached_bars = [
                    b for b in self.cache.get_bars(s, "5m") if start_date <= b.ts.date() <= end_date
                ]
                bars_map[s] = merge_bar_series(persisted.get(s, ()), cached_bars)

        quotes_map: dict[str, Sequence[HistoricalOptionQuotePoint]]
        db_derived_bars: dict[str, list[UnderlyingBar]] = {}
        if override_quotes is not None:
            quotes_map = dict(override_quotes)
        else:
            loaded, db_derived_bars = await self._load_historical_quotes(syms, start_date, end_date)
            quotes_map = {k: v for k, v in loaded.items() if v}

        if override_bars is None:
            for s in syms:
                if not bars_map.get(s) and db_derived_bars.get(s):
                    bars_map[s] = db_derived_bars[s]
                elif bars_map.get(s) and quotes_map.get(s):
                    bars_map[s] = _align_bars_to_quote_archive(
                        bars_map[s], quotes_map[s], min_bars=12
                    )

        cap = starting_capital if starting_capital is not None else Decimal("1000")
        max_prem = (
            max_premium_per_trade
            if max_premium_per_trade is not None
            else min(cap, max(prof.max_premium_per_trade, Decimal("250")))
        )
        eff_min_dte = min_dte if min_dte is not None else prof.min_dte
        eff_max_dte = max_dte if max_dte is not None else prof.max_dte
        if eff_min_dte > eff_max_dte:
            raise AppError(422, "invalid_dte_range", "min_dte must be <= max_dte.")

        spec = BacktestConfigSpec(
            strategy_kind=resolved_kind,
            parameters=params,
            exit_rules=exit_rules,
            min_dte=eff_min_dte,
            max_dte=eff_max_dte,
            starting_capital=cap,
            max_premium_per_trade=max_prem,
            commission_open=prof.commission_per_contract_open,
            commission_close=prof.commission_per_contract_close,
            fees_per_contract=prof.fees_per_contract,
            slippage_bps=slippage_bps,
            allow_overnight=prof.allow_overnight,
            force_exit_time=prof.force_exit_time,
            timezone=prof.timezone,
        )
        summary = run_options_backtest(
            bars_map,
            spec,
            historical_quotes_by_symbol=quotes_map or None,
        )

        now = datetime.now(UTC)
        run = OptionsBacktestRun(
            user_id=user.id,
            strategy_id=strategy_id,
            strategy_version=resolved_ver,
            strategy_kind=resolved_kind,
            underlyings=syms,
            start_date=start_date,
            end_date=end_date,
            min_dte=eff_min_dte,
            max_dte=eff_max_dte,
            starting_capital=cap,
            slippage_bps=slippage_bps,
            data_quality=summary.data_quality,
            is_approximation=summary.is_approximation,
            data_quality_notice=summary.data_quality_notice,
            parameters=params,
            status="completed",
            completed_at=now,
        )
        self.db.add(run)
        await self.db.flush()

        res = OptionsBacktestResult(
            user_id=user.id,
            run_id=run.id,
            trades_count=summary.trades_count,
            win_rate=summary.win_rate,
            avg_return_pct=summary.avg_return_pct,
            avg_win=summary.avg_win,
            avg_loss=summary.avg_loss,
            profit_factor=summary.profit_factor,
            max_drawdown_pct=summary.max_drawdown_pct,
            expectancy=summary.expectancy,
            sharpe_ratio=summary.sharpe_ratio,
            total_fees=summary.total_fees,
            total_slippage=summary.total_slippage,
            net_pnl=summary.net_pnl,
            ending_equity=summary.ending_equity,
            equity_curve=summary.equity_curve,
            trades_ledger=summary.trades_ledger,
        )
        self.db.add(res)
        await self.db.commit()
        await self.db.refresh(run)
        await self.db.refresh(res)
        return run, res

    async def run_tournament(
        self,
        user: User,
        *,
        strategy_kinds: list[OptionsStrategyKind] | None = None,
        underlyings: list[str] | None = None,
        start_date: date,
        end_date: date,
        min_dte: int | None = None,
        max_dte: int | None = None,
        starting_capital: Decimal | None = None,
        max_premium_per_trade: Decimal | None = None,
        slippage_bps: Decimal = Decimal("25"),
        train_ratio: float = 0.70,
        purge_bars: int = 2,
        persist_winner_run: bool = True,
        refresh_live_bars: bool = False,
    ) -> tuple[
        WalkForwardTournamentSummary,
        dict[OptionsStrategyKind, uuid.UUID],
        uuid.UUID | None,
    ]:
        if start_date > end_date:
            raise AppError(422, "invalid_date_range", "start_date must be <= end_date.")

        strat_svc = OptionsStrategyService(self.db, self.config, quote_cache=self.cache)
        await strat_svc.ensure_builtin_strategies(user)
        user_strats = list(
            (
                await self.db.execute(
                    select(OptionsStrategy)
                    .where(OptionsStrategy.user_id == user.id)
                    .order_by(OptionsStrategy.created_at.asc())
                )
            ).scalars()
        )
        strategy_id_by_kind: dict[OptionsStrategyKind, uuid.UUID] = {}
        for st in user_strats:
            if st.strategy_kind not in strategy_id_by_kind:
                strategy_id_by_kind[st.strategy_kind] = st.id

        prof = await self.config.get_default_profile(user)
        syms = normalize_symbols(underlyings or list(prof.allowed_underlyings)[:3])

        if refresh_live_bars:
            await self.market_risk.scan_watchlist(user, refresh_live=True, collect_timeout_s=2.0)

        persisted = await load_underlying_bars(
            self.db,
            syms,
            timeframe="5m",
            start_dt=datetime.combine(start_date, time.min, tzinfo=UTC),
            end_dt=datetime.combine(end_date, time.max, tzinfo=UTC),
        )
        bars_map: dict[str, Sequence[UnderlyingBar]] = {}
        for s in syms:
            cached_bars = [
                b for b in self.cache.get_bars(s, "5m") if start_date <= b.ts.date() <= end_date
            ]
            bars_map[s] = merge_bar_series(persisted.get(s, ()), cached_bars)

        loaded, db_derived_bars = await self._load_historical_quotes(syms, start_date, end_date)
        quotes_map: dict[str, Sequence[HistoricalOptionQuotePoint]] = {
            k: v for k, v in loaded.items() if v
        }
        for s in syms:
            if not bars_map.get(s) and db_derived_bars.get(s):
                bars_map[s] = db_derived_bars[s]
            elif bars_map.get(s) and quotes_map.get(s):
                bars_map[s] = _align_bars_to_quote_archive(bars_map[s], quotes_map[s], min_bars=18)

        cap = starting_capital if starting_capital is not None else prof.starting_capital
        default_prem_cap = (
            min(cap, prof.max_premium_per_trade)
            if cap <= Decimal("200")
            else min(cap, max(prof.max_premium_per_trade, cap * Decimal("0.25")))
        )
        max_prem = max_premium_per_trade if max_premium_per_trade is not None else default_prem_cap
        eff_min_dte = min_dte if min_dte is not None else prof.min_dte
        eff_max_dte = max_dte if max_dte is not None else prof.max_dte
        if eff_min_dte > eff_max_dte:
            raise AppError(422, "invalid_dte_range", "min_dte must be <= max_dte.")

        base_spec = BacktestConfigSpec(
            strategy_kind=OptionsStrategyKind.VWAP_BREAKOUT_RETEST,
            min_dte=eff_min_dte,
            max_dte=eff_max_dte,
            starting_capital=cap,
            max_premium_per_trade=max_prem,
            commission_open=prof.commission_per_contract_open,
            commission_close=prof.commission_per_contract_close,
            fees_per_contract=prof.fees_per_contract,
            slippage_bps=slippage_bps,
            allow_overnight=prof.allow_overnight,
            force_exit_time=prof.force_exit_time,
            timezone=prof.timezone,
        )

        summary = run_walk_forward_tournament(
            bars_map,
            historical_quotes_by_symbol=quotes_map or None,
            strategy_kinds=strategy_kinds,
            base_spec=base_spec,
            train_ratio=train_ratio,
            purge_bars=purge_bars,
        )

        winner_run_id: uuid.UUID | None = None
        if persist_winner_run and summary.entries:
            top = summary.entries[0]
            oos_s = top.oos_summary
            now = datetime.now(UTC)
            win_strat_id = strategy_id_by_kind.get(top.strategy_kind)
            run = OptionsBacktestRun(
                user_id=user.id,
                strategy_id=win_strat_id,
                strategy_version=1,
                strategy_kind=top.strategy_kind,
                underlyings=syms,
                start_date=start_date,
                end_date=end_date,
                min_dte=eff_min_dte,
                max_dte=eff_max_dte,
                starting_capital=cap,
                slippage_bps=slippage_bps,
                data_quality=oos_s.data_quality,
                is_approximation=top.is_approximation,
                data_quality_notice=summary.data_quality_notice,
                parameters={
                    "tournament_variant": top.variant_label,
                    "parameters": top.parameters,
                    "exit_rules": top.exit_rules,
                },
                status="completed",
                completed_at=now,
            )
            self.db.add(run)
            await self.db.flush()
            self.db.add(
                OptionsBacktestResult(
                    user_id=user.id,
                    run_id=run.id,
                    trades_count=oos_s.trades_count,
                    win_rate=oos_s.win_rate,
                    avg_return_pct=oos_s.avg_return_pct,
                    avg_win=oos_s.avg_win,
                    avg_loss=oos_s.avg_loss,
                    profit_factor=oos_s.profit_factor,
                    max_drawdown_pct=oos_s.max_drawdown_pct,
                    expectancy=oos_s.expectancy,
                    sharpe_ratio=oos_s.sharpe_ratio,
                    total_fees=oos_s.total_fees,
                    total_slippage=oos_s.total_slippage,
                    net_pnl=oos_s.net_pnl,
                    ending_equity=oos_s.ending_equity,
                    equity_curve=oos_s.equity_curve,
                    trades_ledger=oos_s.trades_ledger,
                )
            )
            winner_run_id = run.id

        record_audit(
            self.db,
            action="options.backtest.tournament",
            user_id=user.id,
            entity_type="options_backtest_run",
            entity_id=winner_run_id,
            details={
                "underlyings": syms,
                "candidates_evaluated": summary.candidates_evaluated,
                "data_quality": summary.data_quality,
                "is_approximation": summary.is_approximation,
                "winner_variant": summary.entries[0].variant_label if summary.entries else None,
            },
        )
        await self.db.commit()
        return summary, strategy_id_by_kind, winner_run_id

    async def list_backtests(
        self, user: User, *, limit: int = 50
    ) -> list[tuple[OptionsBacktestRun, OptionsBacktestResult | None]]:
        runs = list(
            (
                await self.db.execute(
                    select(OptionsBacktestRun)
                    .where(OptionsBacktestRun.user_id == user.id)
                    .order_by(OptionsBacktestRun.created_at.desc())
                    .limit(min(100, max(1, limit)))
                )
            ).scalars()
        )
        if not runs:
            return []
        run_ids = [r.id for r in runs]
        results = list(
            (
                await self.db.execute(
                    select(OptionsBacktestResult).where(OptionsBacktestResult.run_id.in_(run_ids))
                )
            ).scalars()
        )
        by_run = {res.run_id: res for res in results}
        return [(r, by_run.get(r.id)) for r in runs]

    async def get_backtest(
        self, user: User, run_id: uuid.UUID
    ) -> tuple[OptionsBacktestRun, OptionsBacktestResult]:
        run = await self.db.get(OptionsBacktestRun, run_id)
        if run is None or run.user_id != user.id:
            raise AppError(404, "backtest_not_found", "Options backtest run not found.")
        res = (
            await self.db.execute(
                select(OptionsBacktestResult).where(OptionsBacktestResult.run_id == run.id)
            )
        ).scalar_one_or_none()
        if res is None:
            raise AppError(404, "backtest_result_missing", "Backtest result missing.")
        return run, res

    async def export_backtest(
        self, user: User, run_id: uuid.UUID, *, fmt: str = "json"
    ) -> tuple[str, str]:
        """Return ``(content, media_type)`` with mandatory data-qualification header."""
        run, res = await self.get_backtest(user, run_id)
        if fmt.lower() == "csv":
            buf = io.StringIO()
            writer = csv.writer(buf)
            writer.writerow(
                [
                    f"# DATA_QUALITY={run.data_quality}",
                    f"IS_APPROXIMATION={run.is_approximation}",
                    run.data_quality_notice,
                ]
            )
            writer.writerow(
                [
                    "underlying",
                    "occ_symbol",
                    "right",
                    "strike",
                    "entry_ts",
                    "exit_ts",
                    "entry_price",
                    "exit_price",
                    "fees",
                    "net_pnl",
                    "return_pct",
                    "exit_reason",
                    "pricing_source",
                ]
            )
            for t in res.trades_ledger:
                writer.writerow(
                    [
                        t.get("underlying"),
                        t.get("occ_symbol"),
                        t.get("right"),
                        t.get("strike"),
                        t.get("entry_ts"),
                        t.get("exit_ts"),
                        t.get("entry_price"),
                        t.get("exit_price"),
                        t.get("fees"),
                        t.get("net_pnl"),
                        t.get("return_pct"),
                        t.get("exit_reason"),
                        t.get("pricing_source"),
                    ]
                )
            return buf.getvalue(), "text/csv"

        payload = {
            "run_id": str(run.id),
            "strategy_kind": run.strategy_kind.value,
            "strategy_version": run.strategy_version,
            "data_quality": run.data_quality,
            "is_approximation": run.is_approximation,
            "data_quality_notice": run.data_quality_notice,
            "underlyings": run.underlyings,
            "start_date": run.start_date.isoformat(),
            "end_date": run.end_date.isoformat(),
            "starting_capital": str(run.starting_capital),
            "ending_equity": str(res.ending_equity),
            "net_pnl": str(res.net_pnl),
            "trades_count": res.trades_count,
            "win_rate": str(res.win_rate) if res.win_rate is not None else None,
            "profit_factor": str(res.profit_factor) if res.profit_factor is not None else None,
            "max_drawdown_pct": str(res.max_drawdown_pct),
            "total_fees": str(res.total_fees),
            "total_slippage": str(res.total_slippage),
            "equity_curve": res.equity_curve,
            "trades_ledger": res.trades_ledger,
        }
        return json.dumps(payload, indent=2), "application/json"
