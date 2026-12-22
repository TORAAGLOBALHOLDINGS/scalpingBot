"""Causal AI-vs-Non-AI & Multi-Provider Strategy Backtest Comparison Service.

Supports side-by-side comparison on stored historical OHLCV candles across:
1. Existing deterministic strategy without AI (``baseline_no_ai``).
2. Existing strategy with causal deterministic AI regime/momentum validation
   (``strategy_with_ai_validation``).
3. AI-enhanced multi-regime strategy configuration (``ai_enhanced_strategy``).
4. Configured ``AIAgent`` variants across alternative AI providers and models
   (e.g., OpenAI vs. Google Gemini), subtracting real ``AIUsageRecord`` API costs to report
   net profit after both trading costs and AI API expenditure.

Anti-leakage guarantees:
- All bar-level features and LLM market contexts see ONLY candles ``0..t`` at simulated
  decision time ``candles[t].close_time``, and fills execute at ``candles[t + 1].open`` via
  ``scalper.backtest.engine.run_backtest``.
- Prominent ``HISTORICAL_LLM_LOOKAHEAD_DISCLOSURE`` warns that pretrained LLMs may possess
  implicit knowledge of historical dates prior to their training cutoff.
"""

from __future__ import annotations

import dataclasses
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from scalper.accounting.fees import FeeModel
from scalper.agents.context_builder import ALL_GOLD_SETUPS
from scalper.agents.orchestrator import AgentOrchestrator
from scalper.ai_providers.base import AIProvider, ProviderCallResult
from scalper.ai_providers.schemas import DecisionAction, TradeDecisionOutput
from scalper.backtest.engine import BacktestConfig, BacktestResult, run_backtest
from scalper.backtest.metrics import BacktestTradeRecord
from scalper.core.money import bps, plain, quantize_db
from scalper.db.models.ai_agents import AIAgent
from scalper.db.models.identity import User
from scalper.db.models.market import Candle as DbCandle
from scalper.domain.enums import TradeOutcome
from scalper.instruments.registry import get_instrument_registry
from scalper.marketdata.models import INTERVALS, Candle, CandleSource
from scalper.marketdata.orderbook import BookTop
from scalper.ml.bundle import CalibratorSpec, LoadedModel
from scalper.ml.features import FEATURE_NAMES, FEATURE_SET_HASH, OnlineFeatureExtractor
from scalper.strategies.ema_scalper import TradeSettings
from scalper.strategies.registry import get_strategy

HISTORICAL_LLM_LOOKAHEAD_DISCLOSURE = (
    "HISTORICAL LLM BACKTEST DISCLOSURE: All OHLCV bars, technical indicators, and market "
    "structure contexts are sliced strictly causally at bar t close (bars <= t, executed at "
    "bar t+1 open with zero future candle leakage). However, foundation LLMs trained after the "
    "backtest window may retain implicit pretraining memory of historical macro events or asset "
    "trajectories. Treat historical LLM backtests as structural diagnostics and prioritize "
    "forward Paper Trading performance before considering live capital."
)


def compute_streak_and_recovery_metrics(
    trades: Sequence[BacktestTradeRecord],
    *,
    net_profit_after_all_costs: Decimal,
    max_drawdown_quote: Decimal,
) -> tuple[int, int, Decimal | None]:
    """Compute ``(max_consecutive_wins, max_consecutive_losses, recovery_factor)``."""
    max_wins = 0
    max_losses = 0
    cur_wins = 0
    cur_losses = 0
    for tr in trades:
        if tr.outcome is TradeOutcome.WIN:
            cur_wins += 1
            cur_losses = 0
            if cur_wins > max_wins:
                max_wins = cur_wins
        elif tr.outcome is TradeOutcome.LOSS:
            cur_losses += 1
            cur_wins = 0
            if cur_losses > max_losses:
                max_losses = cur_losses
        else:
            cur_wins = 0
            cur_losses = 0

    recovery: Decimal | None = None
    if max_drawdown_quote > Decimal(0):
        recovery = quantize_db(net_profit_after_all_costs / max_drawdown_quote)
    return max_wins, max_losses, recovery


class _CausalRegimeGateModel(LoadedModel):
    """Zero-lookahead deterministic regime & momentum scorer over ``FEATURE_NAMES`` (bars <= t)."""

    def __init__(self, *, strict_mode: bool = False) -> None:
        super().__init__(
            name="causal_regime_ai_gate",
            version=1,
            algorithm="logreg",
            feature_names=FEATURE_NAMES,
            feature_set_hash=FEATURE_SET_HASH,
            calibrator=CalibratorSpec(method="none"),
        )
        self._strict = strict_mode
        self._idx = {name: i for i, name in enumerate(FEATURE_NAMES)}

    def predict_proba(self, features: Sequence[float]) -> Decimal:
        if len(features) != len(self.feature_names):
            return Decimal(0)
        ema_spread = features[self._idx["ema_spread_pct"]]
        close_vwap = features[self._idx["close_to_vwap_pct"]]
        rsi = features[self._idx["rsi_14"]]
        rsi_slope = features[self._idx["rsi_slope_3"]]
        ret_3 = features[self._idx["ret_3"]]
        vol_ratio = features[self._idx["vol_ratio_20"]]
        body_ratio = features[self._idx["body_to_range"]]

        score = 0.42
        if ema_spread > 0.0:
            score += 0.14
        if close_vwap >= 0.0:
            score += 0.10
        if 42.0 <= rsi <= 72.0:
            score += 0.12
        elif rsi > 78.0 or rsi < 32.0:
            score -= 0.18
        if rsi_slope >= 0.0:
            score += 0.06
        if ret_3 >= 0.0:
            score += 0.08
        if vol_ratio >= 0.95:
            score += 0.08
        if body_ratio >= 0.15:
            score += 0.06
        if self._strict and (ema_spread <= 0.0 or rsi > 73.0):
            score -= 0.20

        clamped = min(0.99, max(0.01, score))
        return quantize_db(Decimal(f"{clamped:.6f}"))


class _PrecomputedAgentGateModel(LoadedModel):
    """Maps causal bar-level feature fingerprints to pre-evaluated LLM agent confidences.

    Any candidate signal bar not explicitly approved by the LLM agent evaluates to ``0`` so AI
    validation is never silently bypassed when budget or evaluation caps are reached.
    """

    def __init__(
        self,
        *,
        agent_name: str,
        scores_by_fingerprint: dict[tuple[float, ...], Decimal],
    ) -> None:
        super().__init__(
            name=f"llm_gate_{agent_name}",
            version=1,
            algorithm="logreg",
            feature_names=FEATURE_NAMES,
            feature_set_hash=FEATURE_SET_HASH,
            calibrator=CalibratorSpec(method="none"),
        )
        self._scores = scores_by_fingerprint

    @staticmethod
    def fingerprint(features: Sequence[float]) -> tuple[float, ...]:
        return tuple(round(float(x), 7) for x in features)

    def predict_proba(self, features: Sequence[float]) -> Decimal:
        return self._scores.get(self.fingerprint(features), Decimal(0))


@dataclass(frozen=True, slots=True)
class StrategyComparisonVariantResult:
    variant_id: str
    label: str
    variant_kind: str
    provider: str
    model: str
    agent_id: uuid.UUID | None
    uses_historical_llm: bool
    starting_capital_quote: Decimal
    ending_equity_quote: Decimal
    total_return_pct: Decimal
    net_profit_quote: Decimal
    gross_profit_quote: Decimal
    gross_loss_quote: Decimal
    total_gross_pnl_quote: Decimal
    total_fees_quote: Decimal
    total_slippage_quote: Decimal
    win_rate: Decimal
    profit_factor: Decimal | None
    max_drawdown_quote: Decimal
    max_drawdown_pct: Decimal
    sharpe_ratio: float | None
    sortino_ratio: float | None
    avg_win_quote: Decimal
    avg_loss_quote: Decimal
    expectancy_quote: Decimal
    trade_count: int
    wins: int
    losses: int
    breakevens: int
    avg_hold_seconds: float
    max_consecutive_wins: int
    max_consecutive_losses: int
    recovery_factor: Decimal | None
    ai_evaluations_run: int
    ai_tokens_used: int
    ai_api_cost_usd: Decimal
    net_profit_after_trading_and_ai_costs_quote: Decimal
    net_return_after_ai_costs_pct: Decimal
    sampled_equity_curve: list[dict[str, str]]
    notes: list[str]

    def to_json(self) -> dict[str, Any]:
        return {
            "variant_id": self.variant_id,
            "label": self.label,
            "variant_kind": self.variant_kind,
            "provider": self.provider,
            "model": self.model,
            "agent_id": str(self.agent_id) if self.agent_id is not None else None,
            "uses_historical_llm": self.uses_historical_llm,
            "starting_capital_quote": plain(self.starting_capital_quote),
            "ending_equity_quote": plain(self.ending_equity_quote),
            "total_return_pct": plain(self.total_return_pct),
            "net_profit_quote": plain(self.net_profit_quote),
            "gross_profit_quote": plain(self.gross_profit_quote),
            "gross_loss_quote": plain(self.gross_loss_quote),
            "total_gross_pnl_quote": plain(self.total_gross_pnl_quote),
            "total_fees_quote": plain(self.total_fees_quote),
            "total_slippage_quote": plain(self.total_slippage_quote),
            "win_rate": plain(self.win_rate),
            "profit_factor": (
                plain(self.profit_factor) if self.profit_factor is not None else None
            ),
            "max_drawdown_quote": plain(self.max_drawdown_quote),
            "max_drawdown_pct": plain(self.max_drawdown_pct),
            "sharpe_ratio": (
                round(self.sharpe_ratio, 4) if self.sharpe_ratio is not None else None
            ),
            "sortino_ratio": (
                round(self.sortino_ratio, 4) if self.sortino_ratio is not None else None
            ),
            "avg_win_quote": plain(self.avg_win_quote),
            "avg_loss_quote": plain(self.avg_loss_quote),
            "expectancy_quote": plain(self.expectancy_quote),
            "trade_count": self.trade_count,
            "wins": self.wins,
            "losses": self.losses,
            "breakevens": self.breakevens,
            "avg_hold_seconds": round(self.avg_hold_seconds, 2),
            "max_consecutive_wins": self.max_consecutive_wins,
            "max_consecutive_losses": self.max_consecutive_losses,
            "recovery_factor": (
                plain(self.recovery_factor) if self.recovery_factor is not None else None
            ),
            "ai_evaluations_run": self.ai_evaluations_run,
            "ai_tokens_used": self.ai_tokens_used,
            "ai_api_cost_usd": plain(self.ai_api_cost_usd),
            "net_profit_after_trading_and_ai_costs_quote": plain(
                self.net_profit_after_trading_and_ai_costs_quote
            ),
            "net_return_after_ai_costs_pct": plain(self.net_return_after_ai_costs_pct),
            "sampled_equity_curve": self.sampled_equity_curve,
            "notes": list(self.notes),
        }


@dataclass(frozen=True, slots=True)
class StrategyComparisonReport:
    symbol: str
    timeframe: str
    strategy_code: str
    candles_evaluated: int
    window_start: datetime
    window_end: datetime
    starting_capital_quote: Decimal
    hypothetical: bool
    disclaimer: str
    historical_llm_lookahead_disclosure: str
    best_variant_by_net_after_costs: str
    variants: list[StrategyComparisonVariantResult]


def build_variant_result_from_backtest(
    bt: BacktestResult,
    *,
    variant_id: str,
    label: str,
    variant_kind: str,
    provider: str,
    model: str,
    agent_id: uuid.UUID | None = None,
    uses_historical_llm: bool = False,
    ai_evaluations_run: int = 0,
    ai_tokens_used: int = 0,
    ai_api_cost_usd: Decimal = Decimal(0),
    notes: Sequence[str] = (),
) -> StrategyComparisonVariantResult:
    m = bt.metrics
    gross_profit = quantize_db(
        sum((t.gross_pnl for t in bt.trades if t.gross_pnl > Decimal(0)), Decimal(0))
    )
    gross_loss = quantize_db(
        abs(sum((t.gross_pnl for t in bt.trades if t.gross_pnl < Decimal(0)), Decimal(0)))
    )
    ai_cost = quantize_db(ai_api_cost_usd)
    net_after_all = quantize_db(m.net_pnl - ai_cost)
    net_ret_after_all = (
        quantize_db(net_after_all / m.starting_equity * Decimal(100))
        if m.starting_equity > Decimal(0)
        else Decimal(0)
    )
    max_w, max_l, rec_factor = compute_streak_and_recovery_metrics(
        bt.trades,
        net_profit_after_all_costs=net_after_all,
        max_drawdown_quote=m.max_drawdown_quote,
    )
    return StrategyComparisonVariantResult(
        variant_id=variant_id,
        label=label,
        variant_kind=variant_kind,
        provider=provider,
        model=model,
        agent_id=agent_id,
        uses_historical_llm=uses_historical_llm,
        starting_capital_quote=m.starting_equity,
        ending_equity_quote=m.ending_equity,
        total_return_pct=m.net_return_pct,
        net_profit_quote=m.net_pnl,
        gross_profit_quote=gross_profit,
        gross_loss_quote=gross_loss,
        total_gross_pnl_quote=m.gross_pnl,
        total_fees_quote=m.total_fees,
        total_slippage_quote=m.total_slippage_quote,
        win_rate=m.win_rate,
        profit_factor=m.profit_factor,
        max_drawdown_quote=m.max_drawdown_quote,
        max_drawdown_pct=m.max_drawdown_pct,
        sharpe_ratio=m.sharpe_ratio,
        sortino_ratio=m.sortino_ratio,
        avg_win_quote=m.avg_win_quote,
        avg_loss_quote=m.avg_loss_quote,
        expectancy_quote=m.expectancy_quote,
        trade_count=m.trade_count,
        wins=m.wins,
        losses=m.losses,
        breakevens=m.breakevens,
        avg_hold_seconds=m.avg_hold_seconds,
        max_consecutive_wins=max_w,
        max_consecutive_losses=max_l,
        recovery_factor=rec_factor,
        ai_evaluations_run=ai_evaluations_run,
        ai_tokens_used=ai_tokens_used,
        ai_api_cost_usd=ai_cost,
        net_profit_after_trading_and_ai_costs_quote=net_after_all,
        net_return_after_ai_costs_pct=net_ret_after_all,
        sampled_equity_curve=bt.sampled_curve_json(max_points=200),
        notes=list(notes),
    )


def _find_candidate_signal_bars(
    candles: Sequence[Candle],
    cfg: BacktestConfig,
) -> list[tuple[int, tuple[float, ...]]]:
    """Identify bar indices ``t`` where ``strategy.evaluate_entry`` fires using only ``0..t``."""
    inst = get_instrument_registry().get_by_symbol(cfg.symbol)
    fees = FeeModel(cfg.maker_fee_rate, cfg.taker_fee_rate)
    spec = get_strategy(cfg.strategy_code)
    eff_raw = spec.effective_raw_params(cfg.strategy_params, symbol=cfg.symbol)
    params: Any = spec.params_model.model_validate(eff_raw)
    trade_settings = TradeSettings(
        take_profit_pct=cfg.take_profit_pct,
        stop_loss_pct=cfg.stop_loss_pct,
        max_spread_bps=cfg.max_spread_bps,
        expected_slippage_bps=cfg.slippage_bps,
        fees=fees,
        max_hold=(
            timedelta(minutes=cfg.max_hold_minutes) if cfg.max_hold_minutes is not None else None
        ),
        trading_hours=inst.trading_hours if inst is not None else None,
    )
    strategy = spec.create(cfg.strategy_params, trade_settings, symbol=cfg.symbol)
    extractor = OnlineFeatureExtractor(cfg.symbol, params.feature_config())
    bar_step = INTERVALS[cfg.candle_interval]
    half_sp = bps(cfg.assumed_spread_bps) / Decimal(2)

    signals: list[tuple[int, tuple[float, ...]]] = []
    for idx, bar in enumerate(candles):
        if idx + 1 >= len(candles):
            break
        bar_close_ts = bar.open_time.astimezone(UTC) + bar_step
        half = bar.close * half_sp
        bid = quantize_db(bar.close - half)
        ask = quantize_db(bar.close + half)
        book = BookTop(
            best_bid=bid,
            best_ask=ask,
            best_bid_qty=Decimal(100),
            best_ask_qty=Decimal(100),
            mid=bar.close,
            spread=ask - bid,
            spread_bps=cfg.assumed_spread_bps,
            bid_depth_quote=Decimal("10000000"),
            ask_depth_quote=Decimal("10000000"),
            imbalance=Decimal(0),
            depth_levels=10,
            ts=bar_close_ts,
        )
        ml_vec = extractor.step(bar)
        ctx = extractor.engine.context(book, feed_live=True, now=bar_close_ts)
        entry_dec = strategy.evaluate_entry(ctx)
        if entry_dec.is_entry and entry_dec.signal is not None and ml_vec is not None:
            signals.append((idx, _PrecomputedAgentGateModel.fingerprint(ml_vec)))
    return signals


def compare_backtest_variants_on_candles(
    candles: Sequence[Candle],
    base_cfg: BacktestConfig,
    *,
    extra_variants: Sequence[StrategyComparisonVariantResult] = (),
) -> StrategyComparisonReport:
    """Run deterministic Baseline vs Regime-AI-Validated vs AI-Enhanced variants on ``candles``."""
    cfg_no_ai = dataclasses.replace(base_cfg, use_ai_filter=False)
    bt_no_ai = run_backtest(candles, cfg_no_ai)
    v_no_ai = build_variant_result_from_backtest(
        bt_no_ai,
        variant_id="baseline_no_ai",
        label=f"{base_cfg.strategy_code} (Without AI)",
        variant_kind="baseline_no_ai",
        provider="none",
        model="deterministic_rules",
        notes=["Pure deterministic strategy and RiskEngine without AI signal filtering."],
    )

    cfg_ai_gate = dataclasses.replace(
        base_cfg,
        use_ai_filter=True,
        min_ai_confidence=max(Decimal("0.58"), base_cfg.min_ai_confidence),
    )
    bt_ai_gate = run_backtest(
        candles,
        cfg_ai_gate,
        predictor=_CausalRegimeGateModel(strict_mode=False),
    )
    v_ai_gate = build_variant_result_from_backtest(
        bt_ai_gate,
        variant_id="strategy_with_ai_validation",
        label=f"{base_cfg.strategy_code} + Causal AI Regime Gate",
        variant_kind="strategy_with_ai_validation",
        provider="local_quant_gate",
        model="causal_regime_v2",
        notes=[
            "Filters candidate entries through point-in-time EMA/VWAP/RSI/volume regime "
            "validation (bars <= t only, $0 external API cost)."
        ],
    )

    enhanced_tp = quantize_db(base_cfg.take_profit_pct * Decimal("1.25"))
    enhanced_sl = quantize_db(base_cfg.stop_loss_pct * Decimal("0.90"))
    cfg_ai_enhanced = dataclasses.replace(
        base_cfg,
        use_ai_filter=True,
        min_ai_confidence=max(Decimal("0.64"), base_cfg.min_ai_confidence),
        take_profit_pct=enhanced_tp,
        stop_loss_pct=enhanced_sl,
    )
    bt_ai_enhanced = run_backtest(
        candles,
        cfg_ai_enhanced,
        predictor=_CausalRegimeGateModel(strict_mode=True),
    )
    v_ai_enhanced = build_variant_result_from_backtest(
        bt_ai_enhanced,
        variant_id="ai_enhanced_strategy",
        label=f"AI-Enhanced {base_cfg.strategy_code} (Strict Regime + Asymmetric R:R)",
        variant_kind="ai_enhanced_strategy",
        provider="local_quant_gate",
        model="causal_regime_strict_v2",
        notes=[
            "Combines strict causal trend/overbought filtering with asymmetric reward-to-risk "
            f"(TP {plain(enhanced_tp)}% / SL {plain(enhanced_sl)}%)."
        ],
    )

    all_variants = [v_no_ai, v_ai_gate, v_ai_enhanced, *extra_variants]
    best = max(
        all_variants,
        key=lambda v: v.net_profit_after_trading_and_ai_costs_quote,
    )
    return StrategyComparisonReport(
        symbol=base_cfg.symbol,
        timeframe=base_cfg.candle_interval,
        strategy_code=base_cfg.strategy_code,
        candles_evaluated=len(candles),
        window_start=candles[0].open_time.astimezone(UTC),
        window_end=candles[-1].close_time.astimezone(UTC),
        starting_capital_quote=base_cfg.initial_equity,
        hypothetical=True,
        disclaimer=bt_no_ai.metrics.disclaimer,
        historical_llm_lookahead_disclosure=HISTORICAL_LLM_LOOKAHEAD_DISCLOSURE,
        best_variant_by_net_after_costs=best.variant_id,
        variants=all_variants,
    )


class AIStrategyComparisonService:
    """Loads stored historical candles and compares Non-AI, Regime-AI, and LLM-Agent variants."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def load_historical_candles(
        self,
        *,
        symbol: str,
        timeframe: str,
        start: datetime | None = None,
        end: datetime | None = None,
        limit: int = 1500,
    ) -> list[Candle]:
        norm_symbol = "XAU/USD" if symbol.strip().upper() == "XAUUSD" else symbol.strip().upper()
        if timeframe not in INTERVALS:
            raise ValueError(f"Unsupported timeframe {timeframe!r}. Expected {tuple(INTERVALS)}")
        inst = get_instrument_registry().get_by_symbol(norm_symbol)
        stmt = select(DbCandle).where(
            DbCandle.symbol == norm_symbol,
            DbCandle.interval == timeframe,
        )
        if inst is not None:
            stmt = stmt.where(DbCandle.exchange == inst.exchange)
        if start is not None:
            stmt = stmt.where(DbCandle.open_time >= start.astimezone(UTC))
        if end is not None:
            stmt = stmt.where(DbCandle.open_time <= end.astimezone(UTC))
        stmt = stmt.order_by(DbCandle.open_time.desc()).limit(limit)
        rows = list((await self.db.execute(stmt)).scalars())
        if len(rows) < 35:
            raise ValueError(
                f"Insufficient stored historical candles for {norm_symbol} ({timeframe}): "
                f"found {len(rows)}, need at least 35 bars. Never fabricating historical bars."
            )
        dedup: dict[datetime, DbCandle] = {}
        for r in reversed(rows):
            dedup[r.open_time] = r
        ordered = [dedup[k] for k in sorted(dedup)]
        return [
            Candle(
                symbol=r.symbol,
                interval=r.interval,
                open_time=r.open_time,
                open=r.open,
                high=r.high,
                low=r.low,
                close=r.close,
                volume=r.volume,
                source=CandleSource.REST,
                quote_volume=r.quote_volume,
                trade_count=r.trade_count,
                taker_buy_volume=r.taker_buy_volume,
            )
            for r in ordered
        ]

    async def _evaluate_llm_agent_variant(
        self,
        user: User,
        agent: AIAgent,
        orchestrator: AgentOrchestrator,
        *,
        candles: Sequence[Candle],
        base_cfg: BacktestConfig,
        candidate_signals: Sequence[tuple[int, tuple[float, ...]]],
        max_ai_evaluations: int,
    ) -> StrategyComparisonVariantResult:
        scores: dict[tuple[float, ...], Decimal] = {}
        evals_run = 0
        tokens_used = 0
        cost_usd = Decimal(0)
        notes: list[str] = []

        profile = orchestrator.risk_validator.build_effective_profile(user, agent.risk_config)
        enabled_setups = [
            str(s) for s in agent.strategy_config.get("enabled_strategies", ALL_GOLD_SETUPS)
        ]

        capped_signals = list(candidate_signals[:max_ai_evaluations])
        if len(candidate_signals) > max_ai_evaluations:
            notes.append(
                f"Evaluated first {max_ai_evaluations} of {len(candidate_signals)} signal bars "
                "to bound API latency & spend; unevaluated bars defaulted to NO_TRADE (never "
                "silently bypassed)."
            )

        for bar_idx, fp in capped_signals:
            # Strict causal slice: ONLY bars 0..bar_idx (zero future candles!).
            causal_slice = candles[max(0, bar_idx - 160) : bar_idx + 1]
            bar_close_ts = causal_slice[-1].close_time.astimezone(UTC)
            if len(causal_slice) < 25:
                scores[fp] = Decimal(0)
                continue

            trade_ctx = await orchestrator.context_builder.build_trade_context(
                user,
                agent_identifier=str(agent.id),
                symbol=base_cfg.symbol,
                timeframe=base_cfg.candle_interval,
                higher_timeframes=[],
                enabled_strategies=enabled_setups,
                risk_limits=profile.model_dump(mode="json"),
                operating_mode="paper",
                candles_override=causal_slice,
                now=bar_close_ts,
            )

            async def _runner(
                prov: AIProvider,
                model: str,
                temp: float,
                max_tok: int,
                _ctx: Any = trade_ctx,
            ) -> ProviderCallResult[TradeDecisionOutput]:
                return await prov.evaluate_trade(
                    _ctx,
                    model=model,
                    temperature=temp,
                    max_output_tokens=max_tok,
                    system_prompt=agent.system_prompt,
                )

            call_res = await orchestrator.provider_service.execute_with_policy(
                user,
                operation="backtest_agent_evaluate_trade",
                runner=_runner,
                preferred_provider=agent.provider,
                preferred_model=agent.model,
                agent_id=agent.id,
            )
            evals_run += 1
            tokens_used += call_res.usage.total_tokens
            cost_usd = quantize_db(cost_usd + call_res.usage.estimated_cost_usd)

            if call_res.output.decision is DecisionAction.BUY:
                scores[fp] = quantize_db(Decimal(str(round(call_res.output.confidence, 6))))
            else:
                scores[fp] = Decimal(0)

        min_conf = max(Decimal("0.55"), base_cfg.min_ai_confidence)
        llm_cfg = dataclasses.replace(
            base_cfg,
            use_ai_filter=True,
            min_ai_confidence=min_conf,
        )
        bt_llm = run_backtest(
            candles,
            llm_cfg,
            predictor=_PrecomputedAgentGateModel(
                agent_name=agent.name,
                scores_by_fingerprint=scores,
            ),
        )
        notes.append(
            f"Causal LLM validation via {agent.provider}:{agent.model} across {evals_run} "
            f"signal bars (${plain(cost_usd)} total AI API spend)."
        )
        return build_variant_result_from_backtest(
            bt_llm,
            variant_id=f"agent_{agent.id}",
            label=f"{agent.name} ({agent.provider} · {agent.model})",
            variant_kind="llm_agent_validation",
            provider=agent.provider,
            model=agent.model,
            agent_id=agent.id,
            uses_historical_llm=True,
            ai_evaluations_run=evals_run,
            ai_tokens_used=tokens_used,
            ai_api_cost_usd=cost_usd,
            notes=notes,
        )

    async def run_comparison(
        self,
        user: User,
        orchestrator: AgentOrchestrator,
        *,
        symbol: str = "XAU/USD",
        timeframe: str = "5m",
        strategy_code: str = "gold_intraday",
        strategy_params: dict[str, Any] | None = None,
        starting_capital: Decimal = Decimal("10000"),
        assumed_spread_bps: Decimal = Decimal("2"),
        slippage_bps: Decimal = Decimal("2"),
        take_profit_pct: Decimal = Decimal("0.60"),
        stop_loss_pct: Decimal = Decimal("0.35"),
        min_ai_confidence: Decimal = Decimal("0.60"),
        start: datetime | None = None,
        end: datetime | None = None,
        max_bars: int = 800,
        agent_ids: Sequence[uuid.UUID] = (),
        max_ai_evaluations: int = 10,
    ) -> StrategyComparisonReport:
        norm_symbol = "XAU/USD" if symbol.strip().upper() == "XAUUSD" else symbol.strip().upper()
        candles = await self.load_historical_candles(
            symbol=norm_symbol,
            timeframe=timeframe,
            start=start,
            end=end,
            limit=max_bars,
        )
        base_cfg = BacktestConfig(
            symbol=norm_symbol,
            candle_interval=timeframe,
            strategy_code=strategy_code,
            strategy_params=dict(strategy_params or {}),
            initial_equity=starting_capital,
            assumed_spread_bps=assumed_spread_bps,
            slippage_bps=slippage_bps,
            max_spread_bps=max(Decimal("25"), assumed_spread_bps * Decimal(3)),
            max_slippage_bps=max(Decimal("25"), slippage_bps * Decimal(3)),
            take_profit_pct=take_profit_pct,
            stop_loss_pct=stop_loss_pct,
            min_ai_confidence=min_ai_confidence,
            use_ai_filter=False,
        )

        llm_variants: list[StrategyComparisonVariantResult] = []
        if agent_ids:
            candidate_signals = _find_candidate_signal_bars(candles, base_cfg)
            for aid in agent_ids[:4]:
                agent = await orchestrator.get_agent(user, aid)
                if agent.agent_type == "options_trading":
                    raise ValueError(
                        f"Options agent {agent.name!r} cannot evaluate OHLCV spot/gold bars; "
                        "options backtesting requires historical option chains & quotes."
                    )
                variant = await self._evaluate_llm_agent_variant(
                    user,
                    agent,
                    orchestrator,
                    candles=candles,
                    base_cfg=base_cfg,
                    candidate_signals=candidate_signals,
                    max_ai_evaluations=max(1, min(30, max_ai_evaluations)),
                )
                llm_variants.append(variant)

        return compare_backtest_variants_on_candles(
            candles,
            base_cfg,
            extra_variants=llm_variants,
        )
