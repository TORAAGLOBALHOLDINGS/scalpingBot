"""Registry of built-in strategies with declarative instrument-type compatibility.

Users choose a strategy and validated parameters; arbitrary user code is never executed.
Strategies declare ``supported_asset_classes`` and ``supported_instrument_types`` so
incompatible ``(strategy, instrument)`` combinations are rejected at bot creation,
backtesting, preflight, and runtime.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel

from scalper.domain.enums import AssetClass, InstrumentType
from scalper.strategies.base import Strategy
from scalper.strategies.crypto_momentum import CryptoMomentumParams, CryptoMomentumStrategy
from scalper.strategies.ema_scalper import EmaScalper, EmaScalperParams, TradeSettings
from scalper.strategies.equity_session_momentum import (
    EquitySessionMomentumParams,
    EquitySessionMomentumStrategy,
)
from scalper.strategies.gold_intraday import GoldIntradayParams, GoldIntradayStrategy
from scalper.strategies.gold_velocity_scalper import (
    GoldVelocityScalperParams,
    GoldVelocityScalperStrategy,
)
from scalper.strategies.high_beta_breakout import (
    HighBetaBreakoutParams,
    HighBetaBreakoutStrategy,
)
from scalper.strategies.smc_pro_gold import SmcProGoldParams, SmcProGoldStrategy

if TYPE_CHECKING:
    from scalper.instruments.models import Instrument


STUDIO_METADATA_KEYS: frozenset[str] = frozenset(
    {"studio_registered_model_id", "studio_strategy_id", "inference_frequency"}
)


@dataclass(frozen=True, slots=True)
class StrategySpec:
    code: str
    version: int
    name: str
    description: str
    params_model: type[BaseModel]
    build: Callable[[Any, TradeSettings], Strategy]
    supported_asset_classes: frozenset[AssetClass] = frozenset({AssetClass.CRYPTO})
    supported_instrument_types: frozenset[InstrumentType] = frozenset({InstrumentType.CRYPTO_SPOT})
    supported_symbols: frozenset[str] | None = None
    default_params_by_symbol: Mapping[str, dict[str, Any]] = field(default_factory=dict)

    def params_schema(self) -> dict[str, Any]:
        return self.params_model.model_json_schema()

    def effective_raw_params(
        self, raw_params: dict[str, Any] | None, *, symbol: str | None = None
    ) -> dict[str, Any]:
        sym_defaults = dict(self.default_params_by_symbol.get(symbol.upper(), {})) if symbol else {}
        cleaned = {k: v for k, v in (raw_params or {}).items() if k not in STUDIO_METADATA_KEYS}
        return {**sym_defaults, **cleaned}

    def validate_params(
        self, raw_params: dict[str, Any], *, symbol: str | None = None
    ) -> dict[str, Any]:
        merged = self.effective_raw_params(raw_params, symbol=symbol)
        return self.params_model.model_validate(merged).model_dump()

    def create(
        self,
        raw_params: dict[str, Any],
        settings: TradeSettings,
        *,
        symbol: str | None = None,
    ) -> Strategy:
        merged = self.effective_raw_params(raw_params, symbol=symbol)
        params = self.params_model.model_validate(merged)
        return self.build(params, settings)

    def is_compatible(self, instrument: Instrument) -> tuple[bool, str | None]:
        if instrument.asset_class not in self.supported_asset_classes:
            allowed_ac = ", ".join(sorted(a.value for a in self.supported_asset_classes))
            return (
                False,
                f"Strategy '{self.code}' supports asset classes [{allowed_ac}], "
                f"not '{instrument.asset_class.value}' ({instrument.symbol}).",
            )
        if instrument.instrument_type not in self.supported_instrument_types:
            allowed_it = ", ".join(sorted(t.value for t in self.supported_instrument_types))
            return (
                False,
                f"Strategy '{self.code}' supports instrument types [{allowed_it}], "
                f"not '{instrument.instrument_type.value}' ({instrument.symbol}).",
            )
        if self.supported_symbols is not None and instrument.symbol not in self.supported_symbols:
            allowed_sym = ", ".join(sorted(self.supported_symbols))
            return (
                False,
                f"Strategy '{self.code}' is restricted to symbols [{allowed_sym}], "
                f"not '{instrument.symbol}'.",
            )
        return True, None


STRATEGIES: dict[str, StrategySpec] = {
    "ema_scalper": StrategySpec(
        code="ema_scalper",
        version=1,
        name="EMA/RSI/VWAP Crypto Spot Scalper",
        description=(
            "Long-only crypto spot pullback/trend scalper combining EMA9/EMA21 alignment, "
            "rolling VWAP, RSI14, ATR14 volatility regime, L2 book imbalance, and round-trip "
            "fee-edge filtering."
        ),
        params_model=EmaScalperParams,
        build=lambda p, s: EmaScalper(p, s),
        supported_asset_classes=frozenset({AssetClass.CRYPTO}),
        supported_instrument_types=frozenset({InstrumentType.CRYPTO_SPOT}),
        default_params_by_symbol={
            "BTC/USD": {"min_atr_pct": 0.0004, "max_atr_pct": 0.010},
            "BTC/USDT": {"min_atr_pct": 0.0004, "max_atr_pct": 0.010},
            "ETH/USD": {"min_atr_pct": 0.0005, "max_atr_pct": 0.014},
            "SOL/USD": {"min_atr_pct": 0.0008, "max_atr_pct": 0.022},
        },
    ),
    "crypto_momentum": StrategySpec(
        code="crypto_momentum",
        version=1,
        name="Crypto Spot Momentum & Volume Breakout",
        description=(
            "Long-only crypto spot momentum strategy targeting high-participation breakouts "
            "above fast EMA and rolling VWAP with calibrated ATR bounds for BTC, ETH, and SOL."
        ),
        params_model=CryptoMomentumParams,
        build=lambda p, s: CryptoMomentumStrategy(p, s),
        supported_asset_classes=frozenset({AssetClass.CRYPTO}),
        supported_instrument_types=frozenset({InstrumentType.CRYPTO_SPOT}),
        default_params_by_symbol={
            "BTC/USD": {"min_momentum": 0.0008, "min_volume_ratio": 1.15, "max_atr_pct": 0.015},
            "BTC/USDT": {"min_momentum": 0.0008, "min_volume_ratio": 1.15, "max_atr_pct": 0.015},
            "ETH/USD": {"min_momentum": 0.0010, "min_volume_ratio": 1.15, "max_atr_pct": 0.020},
            "SOL/USD": {"min_momentum": 0.0014, "min_volume_ratio": 1.20, "max_atr_pct": 0.028},
        },
    ),
    "equity_session_momentum": StrategySpec(
        code="equity_session_momentum",
        version=1,
        name="U.S. Equity Regular-Session VWAP & Momentum",
        description=(
            "Long-only U.S. equity regular-session (09:30-16:00 ET) momentum strategy combining "
            "intraday VWAP, EMA9/EMA21 alignment, RSI14, opening/closing auction buffers, and "
            "automatic end-of-day flattening before the 16:00 ET close."
        ),
        params_model=EquitySessionMomentumParams,
        build=lambda p, s: EquitySessionMomentumStrategy(p, s),
        supported_asset_classes=frozenset({AssetClass.EQUITY}),
        supported_instrument_types=frozenset({InstrumentType.EQUITY_SPOT}),
        default_params_by_symbol={
            "SPY/USD": {
                "min_momentum": 0.0004,
                "min_volume_ratio": 1.08,
                "min_atr_pct": 0.0002,
                "max_atr_pct": 0.008,
            },
            "QQQ/USD": {
                "min_momentum": 0.0005,
                "min_volume_ratio": 1.10,
                "min_atr_pct": 0.0003,
                "max_atr_pct": 0.010,
            },
            "AAPL/USD": {
                "min_momentum": 0.0006,
                "min_volume_ratio": 1.12,
                "min_atr_pct": 0.0003,
                "max_atr_pct": 0.012,
            },
            "NVDA/USD": {
                "min_momentum": 0.0008,
                "min_volume_ratio": 1.15,
                "min_atr_pct": 0.0005,
                "max_atr_pct": 0.020,
            },
        },
    ),
    "high_beta_breakout": StrategySpec(
        code="high_beta_breakout",
        version=1,
        name="High-Beta Volatility Expansion & Asymmetric R:R Scalper",
        description=(
            "Aggressive long-only crypto spot volatility-expansion scalper targeting 3:1+ "
            "asymmetric reward-to-risk surges on SOL/USD, ETH/USD, and BTC/USD with ATR-floored "
            "stops, 2x round-trip fee-edge hurdle, and mid-run profit-lock protection."
        ),
        params_model=HighBetaBreakoutParams,
        build=lambda p, s: HighBetaBreakoutStrategy(p, s),
        supported_asset_classes=frozenset({AssetClass.CRYPTO}),
        supported_instrument_types=frozenset({InstrumentType.CRYPTO_SPOT}),
        default_params_by_symbol={
            "SOL/USD": {
                "min_momentum": 0.0018,
                "min_volume_ratio": 1.35,
                "min_atr_pct": 0.0012,
                "max_atr_pct": 0.0350,
            },
            "ETH/USD": {
                "min_momentum": 0.0014,
                "min_volume_ratio": 1.30,
                "min_atr_pct": 0.0009,
                "max_atr_pct": 0.0280,
            },
            "BTC/USD": {
                "min_momentum": 0.0010,
                "min_volume_ratio": 1.25,
                "min_atr_pct": 0.0007,
                "max_atr_pct": 0.0220,
            },
        },
    ),
    "gold_intraday": StrategySpec(
        code="gold_intraday",
        version=1,
        name="Gold (XAU/USD) Multi-Session Intraday & Structure Scalper",
        description=(
            "Multi-mode Spot Gold (XAU/USD) day-trading strategy supporting EMA trend following, "
            "breakout & retest, momentum scalping, liquidity-sweep reversal, S/R reversal, VWAP "
            "mean reversion, and London/New York session breakouts on 24/5 metals hours."
        ),
        params_model=GoldIntradayParams,
        build=lambda p, s: GoldIntradayStrategy(p, s),
        supported_asset_classes=frozenset({AssetClass.COMMODITY, AssetClass.FOREX}),
        supported_instrument_types=frozenset(
            {InstrumentType.COMMODITY_SPOT, InstrumentType.FOREX_SPOT}
        ),
        default_params_by_symbol={
            "XAU/USD": {
                "min_momentum": 0.0003,
                "min_volume_ratio": 0.95,
                "min_atr_pct": 0.0002,
                "max_atr_pct": 0.012,
            },
        },
    ),
    "smc_pro_v3": StrategySpec(
        code="smc_pro_v3",
        version=3,
        name="SMC Pro v3.3 Institutional Confluence Framework (Gold / FX)",
        description=(
            "Institutional Smart Money Concepts v3.3 strategy combining 5-timeframe MTF alignment, "
            "BOS/CHoCH, Order Blocks & Breaker Blocks, Fair Value Gaps (50% CE), Liquidity Sweeps "
            "& IDM, Cumulative Delta divergence, ICT Silver Bullet windows, Liquidity Walls, "
            "Adaptive Confidence grading (A+/A/B), TP1 breakeven lock, and ATR trailing exits."
        ),
        params_model=SmcProGoldParams,
        build=lambda p, s: SmcProGoldStrategy(p, s),
        supported_asset_classes=frozenset({AssetClass.COMMODITY, AssetClass.FOREX}),
        supported_instrument_types=frozenset(
            {InstrumentType.COMMODITY_SPOT, InstrumentType.FOREX_SPOT}
        ),
        default_params_by_symbol={
            "XAU/USD": {
                "min_conf": 72,
                "min_grade": "B",
                "atr_mult_sl": 1.8,
                "rr_ratio": 2.2,
                "tp2_mult": 3.0,
                "tp3_mult": 5.0,
                "use_ptp": False,
                "avoid_premium_retest": True,
                "retest_window_bars": 36,
                "history_bars": 1440,
                "use_sess_flt": True,
                "use_sb_boost": True,
                "use_walls": True,
                "entry_liquidity": "taker",
            },
        },
    ),
    "gold_velocity_scalper": StrategySpec(
        code="gold_velocity_scalper",
        version=1,
        name="Gold Velocity & Squeeze Impulse Scalper (1m / 5m MT5)",
        description=(
            "High-frequency Spot Gold (XAU/USD) micro-scalper combining Bollinger-Keltner "
            "Volatility Squeeze breakouts, Fast-EMA/VWAP support-pocket pullbacks, and compressed "
            "micro-box breakouts with ATR dollar-bounded stops ($1.80-$9.50/oz), +0.85R breakeven "
            "lock, and +1.35R velocity chandelier trailing."
        ),
        params_model=GoldVelocityScalperParams,
        build=lambda p, s: GoldVelocityScalperStrategy(p, s),
        supported_asset_classes=frozenset({AssetClass.COMMODITY, AssetClass.FOREX}),
        supported_instrument_types=frozenset(
            {InstrumentType.COMMODITY_SPOT, InstrumentType.FOREX_SPOT}
        ),
        default_params_by_symbol={
            "XAU/USD": {
                "scalp_mode": "hybrid",
                "session_filter": "london_ny",
                "min_volume_ratio": 1.18,
                "min_body_ratio": 0.48,
                "sl_atr_mult": 1.35,
                "tp_atr_mult": 2.95,
                "rr_ratio": 2.20,
                "min_sl_usd": 3.20,
                "max_sl_usd": 10.50,
                "use_breakeven": True,
                "breakeven_trigger_r": 1.15,
                "breakeven_offset_r": 0.25,
                "use_velocity_trail": True,
                "trail_activate_r": 1.65,
                "trail_atr_mult": 1.10,
                "entry_liquidity": "taker",
            },
        },
    ),
}


def get_strategy(code: str) -> StrategySpec:
    try:
        return STRATEGIES[code]
    except KeyError:
        raise LookupError(f"unknown strategy {code!r}") from None


def list_strategies(
    *,
    instrument_type: InstrumentType | None = None,
    asset_class: AssetClass | None = None,
) -> list[StrategySpec]:
    return [
        spec
        for spec in STRATEGIES.values()
        if (instrument_type is None or instrument_type in spec.supported_instrument_types)
        and (asset_class is None or asset_class in spec.supported_asset_classes)
    ]
