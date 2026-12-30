"""``smc_pro_v3`` — SMC Confluence Professional Institutional Framework v3.3 for Gold (``XAU/USD``).

Deterministic, zero-lookahead Python port of ``smc_pro_v3_3_strategy.pine`` combining:
1. 5-Horizon Multi-Timeframe Confluence Matrix (``1D`` / ``4H`` / ``1H`` / ``15m`` / ``5m``)
2. Causal Swing Pivots (``ta.pivothigh`` / ``ta.pivotlow``) & Inducement (``IDM``) Sweeps
3. Break of Structure (``BOS``) & Change of Character (``CHoCH``) with body-displacement grading
4. Cumulative Delta Volume & Absorption Divergence Engine
5. Institutional Order Blocks (``OB``), ``50%`` Consequent Encroachment (``CE``), & Breaker Blocks
6. Fair Value Gaps (``FVG``) with ``50%`` CE & ATR-scaled minimum displacement
7. Buy-Side / Sell-Side Liquidity Pools & Stop-Hunt Sweep Detection
8. Premium / Discount / Optimal Trade Entry (``OTE``) Fibonacci Dealing Range
9. 5-State Volatility & DMI/ADX Market Regime Engine (``Trending``, ``Ranging``, ``Volatile``,
   ``Expansion``, ``Compression``) with adaptive factor weights
10. Session & ICT Silver Bullet 60-Minute Delivery Windows (``03:00-04:00``, ``10:00-11:00``,
    ``14:00-15:00`` ``America/New_York``)
11. Adaptive Confidence Score (``0-100``), 12-Factor Probability Score, Volatility-Adjusted
    Confidence Gate, & Composite Signal Grading (``A+``, ``A``, ``B``, ``C``, ``Avoid``)
12. Volume-Clustered Liquidity Wall Engine (overhead resistance wall filter & support confluence)
13. ATR Stop-Loss, Weighted 3-Tier Take-Profit (``TP1``/``TP2``/``TP3``), ``TP1`` Breakeven Lock,
    & Dynamic ATR Trailing Stop
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, model_validator

from scalper.accounting.fees import Liquidity, round_trip_cost
from scalper.domain.enums import ExitReason, Side
from scalper.indicators.batch import adx as batch_adx
from scalper.indicators.batch import atr as batch_atr
from scalper.indicators.batch import ema as batch_ema
from scalper.indicators.batch import macd as batch_macd
from scalper.indicators.batch import rsi as batch_rsi
from scalper.indicators.market_structure import GOLD_HOURS, classify_gold_session
from scalper.instruments.models import TradingHoursSpec
from scalper.marketdata.models import INTERVALS, Candle
from scalper.strategies.base import (
    EntryDecision,
    EntrySignal,
    ExitSignal,
    MarketContext,
    NoTradeReason,
    PositionView,
)
from scalper.strategies.ema_scalper import TradeSettings
from scalper.strategies.features import FeatureConfig

R = NoTradeReason
HUNDRED = Decimal(100)
NY_TZ = ZoneInfo("America/New_York")

GRADE_RANK: dict[str, int] = {
    "Avoid": 0,
    "C": 1,
    "B": 2,
    "A": 3,
    "A+": 4,
}


class SmcProGoldParams(BaseModel):
    """Configurable parameters mirroring ``smc_pro_v3_3_strategy.pine`` Section 1 inputs."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    # 2. Structure & Inducement (IDM)
    swing_len: int = Field(5, ge=2, le=25)
    atr_len: int = Field(14, ge=2, le=50)
    use_idm: bool = False  # Optional strict IDM gate (false = score IDM/sweeps without deadlocking)

    # 3. Order Blocks & Breakers
    ob_lookback: int = Field(50, ge=5, le=100)
    ob_max_age: int = Field(100, ge=10, le=300)
    use_breakers: bool = True
    use_ce_50: bool = True

    # 4. Fair Value Gaps (FVG)
    fvg_lookback: int = Field(20, ge=2, le=100)
    fvg_min_atr_pct: float = Field(0.15, ge=0.01, le=2.0)

    # 5 & 6. Liquidity, Cumulative Delta & RVOL
    use_delta_div: bool = True
    rvol_thresh: float = Field(1.5, ge=0.5, le=10.0)

    # 7. Momentum Oscillators
    rsi_len: int = Field(14, ge=2, le=50)
    adx_len: int = Field(14, ge=2, le=50)

    # 8. ICT Silver Bullet & Sessions
    use_sb_boost: bool = True
    use_sess_flt: bool = True

    # 9 & 13. Position Risk, Multi-TP Blending, Breakeven & ATR Trail
    atr_mult_sl: float = Field(1.5, ge=0.2, le=10.0)
    rr_ratio: float = Field(2.0, ge=0.5, le=15.0)
    tp2_mult: float = Field(3.0, ge=0.5, le=20.0)
    tp3_mult: float = Field(5.0, ge=0.5, le=30.0)
    use_be: bool = True
    use_ptp: bool = True
    tp1_weight_pct: float = Field(33.0, ge=0.0, le=100.0)
    tp2_weight_pct: float = Field(33.0, ge=0.0, le=100.0)
    use_trail: bool = True
    trail_mult: float = Field(1.5, ge=0.2, le=10.0)
    min_conf: int = Field(65, ge=0, le=100)
    use_vol_adj_conf: bool = True
    vol_adj_conf_add: int = Field(10, ge=0, le=40)
    min_grade: Literal["A+", "A", "B", "C"] = "B"

    # 10. Liquidity Walls
    use_walls: bool = True
    wall_lookback: int = Field(80, ge=10, le=240)
    wall_vol_mult: float = Field(2.2, ge=1.0, le=10.0)
    wall_merge_atr: float = Field(0.35, ge=0.05, le=2.0)
    wall_max_count: int = Field(6, ge=1, le=15)

    # Institutional Zone & Execution Guards
    require_ob_or_fvg_zone: bool = True
    allow_fvg_confluence_entry: bool = True
    avoid_premium_retest: bool = False
    retest_window_bars: int = Field(48, ge=6, le=144)
    min_htf_bull_count: int = Field(3, ge=1, le=5)
    min_atr_pct: float = Field(0.00015, ge=0.0, le=0.05)
    max_atr_pct: float = Field(0.020, gt=0.0, le=0.20)
    max_book_age_seconds: float = Field(15.0, gt=0.0, le=120.0)
    min_edge_multiple: float = Field(1.5, ge=1.0, le=10.0)
    entry_liquidity: Literal["taker", "maker"] = "taker"
    maker_entry_ttl_bars: int = Field(2, ge=1, le=20)
    history_bars: int = Field(720, ge=80, le=2000)

    @model_validator(mode="after")
    def _validate_bounds(self) -> SmcProGoldParams:
        if self.min_atr_pct >= self.max_atr_pct:
            raise ValueError("min_atr_pct must be below max_atr_pct")
        if self.tp1_weight_pct + self.tp2_weight_pct > 100.0:
            raise ValueError("tp1_weight_pct + tp2_weight_pct cannot exceed 100")
        if self.tp2_mult < self.rr_ratio or self.tp3_mult < self.tp2_mult:
            raise ValueError("TP multiples must satisfy rr_ratio <= tp2_mult <= tp3_mult")
        return self

    @property
    def effective_target_r(self) -> float:
        if not self.use_ptp:
            return self.rr_ratio
        w3 = max(0.0, 100.0 - self.tp1_weight_pct - self.tp2_weight_pct)
        return (
            self.rr_ratio * self.tp1_weight_pct
            + self.tp2_mult * self.tp2_weight_pct
            + self.tp3_mult * w3
        ) / 100.0

    def feature_config(self) -> FeatureConfig:
        return FeatureConfig(
            ema_fast=21,
            ema_slow=50,
            rsi_period=self.rsi_len,
            atr_period=self.atr_len,
            vwap_window=60,
            momentum_lookback=5,
            volume_lookback=20,
            history_window=self.history_bars,
        )


@dataclass
class _OrderBlockZone:
    top: float
    bottom: float
    ce_50: float
    direction: Literal["bull", "bear"]
    strength: Literal["strong", "medium", "weak"]
    age: int = 0
    mitigated: bool = False


@dataclass
class _BreakerZone:
    top: float
    bottom: float
    direction: Literal["bull_breaker", "bear_breaker"]
    age: int = 0


@dataclass
class _FvgZone:
    top: float
    bottom: float
    ce_50: float
    direction: Literal["bull", "bear"]
    age: int = 0


@dataclass
class _LiquidityPoolLevel:
    price: float
    direction: Literal["bsl", "ssl"]
    swept: bool = False


@dataclass
class _LiquidityWallZone:
    top: float
    bottom: float
    vol_weight: float
    age: int = 0
    broken: bool = False


@dataclass(frozen=True, slots=True)
class SmcProSnapshot:
    regime: str
    session_label: str
    is_silver_bullet: bool
    session_ok: bool
    trend_label: str
    htf_bull_count: int
    htf_bear_count: int
    htf_is_bull: bool
    str_bull: bool
    making_hh: bool
    making_hl: bool
    bos_bull: bool
    choch_bull: bool
    recent_bull_break: bool
    bos_strength: str
    idm_bull_swept: bool
    idm_bear_swept: bool
    inside_bull_ob: bool
    inside_bull_breaker: bool
    bull_fvg_active: bool
    bull_sweep: bool
    in_discount: bool
    in_premium: bool
    in_ote: bool
    delta_bull_div: bool
    above_vwap: bool
    rvol: float
    atr_val: float
    rsi_val: float
    adx_val: float
    long_conf: int
    eff_min_conf: int
    prob_long: int
    composite: int
    grade: str
    active_walls: int
    nearest_wall_sup: float | None
    nearest_wall_res: float | None
    long_triggered: bool
    block_reasons: tuple[str, ...]

    def to_features_dict(self) -> dict[str, Any]:
        return {
            "smc_regime": self.regime,
            "smc_session": self.session_label,
            "smc_silver_bullet": self.is_silver_bullet,
            "smc_trend": self.trend_label,
            "smc_htf_bull_cnt": self.htf_bull_count,
            "smc_htf_bear_cnt": self.htf_bear_count,
            "smc_str_bull": self.str_bull,
            "smc_bos_bull": self.bos_bull,
            "smc_choch_bull": self.choch_bull,
            "smc_idm_swept": self.idm_bull_swept,
            "smc_idm_bear_swept": self.idm_bear_swept,
            "smc_inside_bull_ob": self.inside_bull_ob,
            "smc_inside_bull_breaker": self.inside_bull_breaker,
            "smc_bull_fvg": self.bull_fvg_active,
            "smc_bull_sweep": self.bull_sweep,
            "smc_pd_zone": (
                "OTE"
                if self.in_ote
                else ("Discount" if self.in_discount else ("Premium" if self.in_premium else "Eq"))
            ),
            "smc_delta_bull_div": self.delta_bull_div,
            "smc_rvol": round(self.rvol, 3),
            "smc_adx": round(self.adx_val, 2),
            "smc_long_conf": self.long_conf,
            "smc_eff_min_conf": self.eff_min_conf,
            "smc_prob_long": self.prob_long,
            "smc_composite": self.composite,
            "smc_grade": self.grade,
            "smc_active_walls": self.active_walls,
            "smc_nearest_wall_sup": (
                round(self.nearest_wall_sup, 3) if self.nearest_wall_sup is not None else None
            ),
            "smc_nearest_wall_res": (
                round(self.nearest_wall_res, 3) if self.nearest_wall_res is not None else None
            ),
        }


_CANDLE_FLOAT_CACHE: dict[int, tuple[Candle, int, float, float, float, float, float]] = {}


def _extract_candle_arrays(
    candles: Sequence[Candle],
) -> tuple[list[int], list[float], list[float], list[float], list[float], list[float]]:
    """Convert ``Candle`` sequence to numeric arrays with identity-checked float caching."""
    cache = _CANDLE_FLOAT_CACHE
    if len(cache) > 8192:
        cache.clear()
    epochs: list[int] = []
    opens: list[float] = []
    highs: list[float] = []
    lows: list[float] = []
    closes: list[float] = []
    vols: list[float] = []
    for c in candles:
        cid = id(c)
        hit = cache.get(cid)
        if hit is not None and hit[0] is c:
            _, ep, o, h, lo, cl, v = hit
        else:
            ep = int(c.open_time.timestamp())
            o = float(c.open)
            h = float(c.high)
            lo = float(c.low)
            cl = float(c.close)
            v = max(float(c.volume), 1e-9)
            cache[cid] = (c, ep, o, h, lo, cl, v)
        epochs.append(ep)
        opens.append(o)
        highs.append(h)
        lows.append(lo)
        closes.append(cl)
        vols.append(v)
    return epochs, opens, highs, lows, closes, vols


def _rollup_bucket_closes(
    epochs: Sequence[int],
    closes: Sequence[float],
    *,
    src_sec: int,
    target_sec: int,
) -> list[float]:
    """Zero-allocation causal bucket-last-close rollup matching ``floor_time``."""
    if src_sec == target_sec:
        return list(closes)
    if src_sec > target_sec or not epochs:
        return []
    out: list[float] = []
    last_bucket = -1
    for ep, cl in zip(epochs, closes, strict=False):
        b = ep // target_sec
        if b == last_bucket:
            out[-1] = cl
        else:
            out.append(cl)
            last_bucket = b
    return out


def _tf_closes_ema_vote(
    rolled_closes: Sequence[float], period: int = 50
) -> tuple[bool, bool] | None:
    if len(rolled_closes) < 8:
        return None
    eff_p = min(period, max(5, len(rolled_closes) // 2))
    e = batch_ema(rolled_closes, eff_p)
    last_e = e[-1]
    if last_e is None:
        return None
    c = rolled_closes[-1]
    return (c > last_e, c < last_e)


def _compute_mtf_votes(
    candles: Sequence[Candle],
    *,
    epochs: Sequence[int] | None = None,
    closes: Sequence[float] | None = None,
) -> tuple[int, int]:
    """Compute causal 5-slot MTF alignment counts (``5m``, ``15m``, ``1h``, ``4h``, ``1d``)."""
    if epochs is None or closes is None:
        epochs, _, _, _, closes, _ = _extract_candle_arrays(candles)
    src_sec = int(INTERVALS.get(candles[0].interval, INTERVALS["5m"]).total_seconds())
    ema_20 = batch_ema(closes, min(20, max(5, len(closes) // 3)))[-1]
    ema_50 = batch_ema(closes, min(50, max(8, len(closes) // 2)))[-1]
    ema_120 = batch_ema(closes, min(120, max(15, int(len(closes) * 0.75))))[-1]
    ema_200 = batch_ema(closes, min(200, max(21, len(closes) - 5)))[-1]
    c_now = closes[-1]

    votes: list[tuple[bool, bool]] = []
    for tf, fb_ema in (
        ("5m", ema_20),
        ("15m", ema_50),
        ("1h", ema_120),
        ("4h", ema_200),
    ):
        rolled_c = _rollup_bucket_closes(
            epochs,
            closes,
            src_sec=src_sec,
            target_sec=int(INTERVALS[tf].total_seconds()),
        )
        v = _tf_closes_ema_vote(rolled_c, 50)
        if v is not None:
            votes.append(v)
        elif fb_ema is not None:
            votes.append((c_now > fb_ema, c_now < fb_ema))

    # Slot 5: Daily / Macro structural bias (close > EMA50 > EMA200 equivalent)
    d_closes = _rollup_bucket_closes(
        epochs,
        closes,
        src_sec=src_sec,
        target_sec=int(INTERVALS["1d"].total_seconds()),
    )
    if len(d_closes) >= 20:
        de50 = batch_ema(d_closes, min(50, len(d_closes) // 2))[-1]
        de200 = batch_ema(d_closes, min(200, len(d_closes) - 2))[-1]
        if de50 is not None and de200 is not None:
            votes.append(
                (d_closes[-1] > de50 and de50 > de200, d_closes[-1] < de50 and de50 < de200)
            )
        elif ema_50 is not None and ema_200 is not None:
            votes.append(
                (c_now > ema_50 and ema_50 >= ema_200, c_now < ema_50 and ema_50 <= ema_200)
            )
    elif ema_50 is not None and ema_200 is not None:
        votes.append((c_now > ema_50 and ema_50 >= ema_200, c_now < ema_50 and ema_50 <= ema_200))

    b_cnt = sum(1 for b, _ in votes if b)
    s_cnt = sum(1 for _, s in votes if s)
    return b_cnt, s_cnt


def _evaluate_ny_session_and_silver_bullet(
    ts: datetime, *, use_sess_flt: bool
) -> tuple[str, bool, bool]:
    ny = ts.astimezone(NY_TZ)
    # TradingView "23456" = Mon(0)..Fri(4) in Python weekday
    is_weekday = ny.weekday() in {0, 1, 2, 3, 4}
    mins = ny.hour * 60 + ny.minute

    in_london = is_weekday and (3 * 60 <= mins < 12 * 60)
    in_ny = is_weekday and (8 * 60 <= mins < 17 * 60)
    in_asian = (ny.weekday() in {0, 1, 2, 3, 6} and mins >= 20 * 60) or (
        is_weekday and mins < 3 * 60
    )

    sb_london = is_weekday and (3 * 60 <= mins < 4 * 60)
    sb_ny_am = is_weekday and (10 * 60 <= mins < 11 * 60)
    sb_ny_pm = is_weekday and (14 * 60 <= mins < 15 * 60)
    is_sb = sb_london or sb_ny_am or sb_ny_pm

    session_ok = (in_london or in_ny) if use_sess_flt else GOLD_HOURS.is_open(ts)
    if is_sb:
        label = "Silver Bullet"
    elif in_london and in_ny:
        label = "London/NY"
    elif in_london:
        label = "London"
    elif in_ny:
        label = "New York"
    elif in_asian:
        label = "Asian"
    else:
        label = "Off-Hours"
    return label, is_sb, session_ok


def evaluate_smc_pro_snapshot(
    candles: Sequence[Candle],
    params: SmcProGoldParams,
    *,
    ts: datetime,
    vwap_override: float | None = None,
) -> SmcProSnapshot | None:
    """Run the causal SMC Pro v3.3 state machine across ``candles`` up to ``ts``."""
    n = len(candles)
    L = params.swing_len
    min_needed = max(2 * L + 5, params.atr_len + 5, params.adx_len * 2 + 2, 35)
    if n < min_needed:
        return None

    epochs, opens, highs, lows, closes, vols = _extract_candle_arrays(candles)

    atr_series = batch_atr(highs, lows, closes, params.atr_len)
    rsi_series = batch_rsi(closes, params.rsi_len)
    adx_series, pdi_series, mdi_series = batch_adx(highs, lows, closes, params.adx_len)
    _, _, macd_hist = batch_macd(closes, 12, 26, 9)
    ema21_s = batch_ema(closes, 21)
    ema50_s = batch_ema(closes, min(50, max(22, n - 2)))

    last_atr = atr_series[-1]
    last_rsi = rsi_series[-1]
    last_adx = adx_series[-1]
    last_pdi = pdi_series[-1]
    last_mdi = mdi_series[-1]
    last_hist = macd_hist[-1]
    last_e21 = ema21_s[-1]
    last_e50 = ema50_s[-1]
    if (
        last_atr is None
        or last_atr <= 0
        or last_rsi is None
        or last_adx is None
        or last_pdi is None
        or last_mdi is None
        or last_hist is None
        or last_e21 is None
        or last_e50 is None
    ):
        return None

    # Causal bar-by-bar SMC structural state evolution
    last_ph: float | None = None
    prev_ph: float | None = None
    last_pl: float | None = None
    last_pl_idx: int = 0
    prev_pl: float | None = None
    internal_ph: float | None = None
    internal_pl: float | None = None
    swing_high_range: float | None = None
    swing_low_range: float | None = None
    trend_state = "neutral"
    idm_bull_swept = False
    idm_bear_swept = False

    active_obs: list[_OrderBlockZone] = []
    active_breakers: list[_BreakerZone] = []
    active_fvgs: list[_FvgZone] = []
    active_liq: list[_LiquidityPoolLevel] = []
    active_walls: list[_LiquidityWallZone] = []
    cum_delta_hist: list[float] = []
    cum_delta = 0.0

    bos_bull = False
    choch_bull = False
    bos_bear = False
    choch_bear = False
    bos_strength = "weak"
    bull_sweep = False
    bear_sweep = False
    liq_score = 0.0
    rvol = 1.0
    delta_bull_div = False
    bars_since_bull_break = 999

    for idx in range(n):
        o_i, h_i, l_i, c_i, v_i = opens[idx], highs[idx], lows[idx], closes[idx], vols[idx]
        atr_i = atr_series[idx] or last_atr

        # Volume & Cumulative Delta
        v_win_start = max(0, idx - 19)
        vol_avg = sum(vols[v_win_start : idx + 1]) / max(1, idx - v_win_start + 1)
        rvol = v_i / vol_avg if vol_avg > 0 else 1.0
        c_rng = h_i - l_i
        buy_pres = (c_i - l_i) / c_rng if c_rng > 0 else 0.5
        sell_pres = (h_i - c_i) / c_rng if c_rng > 0 else 0.5
        cum_delta += (buy_pres - sell_pres) * v_i
        cum_delta_hist.append(cum_delta)

        # Confirmed Swing Pivots (confirmed L bars after pivot_idx = idx - L -> zero look-ahead)
        ph_confirmed: float | None = None
        pl_confirmed: float | None = None
        if idx >= 2 * L:
            p_idx = idx - L
            cand_h = highs[p_idx]
            left_h = highs[p_idx - L : p_idx]
            right_h = highs[p_idx + 1 : idx + 1]
            if cand_h >= max(left_h) and cand_h > max(right_h):
                ph_confirmed = cand_h
                prev_ph = last_ph
                last_ph = cand_h
                internal_ph = cand_h
                active_liq.append(_LiquidityPoolLevel(price=cand_h, direction="bsl"))
                if len(active_liq) > 6:
                    active_liq.pop(0)

            cand_l = lows[p_idx]
            left_l = lows[p_idx - L : p_idx]
            right_l = lows[p_idx + 1 : idx + 1]
            if cand_l <= min(left_l) and cand_l < min(right_l):
                pl_confirmed = cand_l
                prev_pl = last_pl
                last_pl = cand_l
                last_pl_idx = p_idx
                internal_pl = cand_l
                active_liq.append(_LiquidityPoolLevel(price=cand_l, direction="ssl"))
                if len(active_liq) > 6:
                    active_liq.pop(0)

            # Section 17: Liquidity Wall Engine at confirmed pivot bar
            if params.use_walls and (ph_confirmed is not None or pl_confirmed is not None):
                w_start = max(0, idx - params.wall_lookback + 1)
                wall_vol_avg = sum(vols[w_start : idx + 1]) / max(1, idx - w_start + 1)
                piv_vol = vols[p_idx]
                if wall_vol_avg > 0 and piv_vol >= wall_vol_avg * params.wall_vol_mult:
                    vol_w = piv_vol / wall_vol_avg
                    if ph_confirmed is not None:
                        _merge_or_add_wall(
                            active_walls,
                            top_in=ph_confirmed,
                            bottom_in=ph_confirmed - atr_i * 0.15,
                            vol_w=vol_w,
                            merge_tol=atr_i * params.wall_merge_atr,
                            max_count=params.wall_max_count,
                        )
                    if pl_confirmed is not None:
                        _merge_or_add_wall(
                            active_walls,
                            top_in=pl_confirmed + atr_i * 0.15,
                            bottom_in=pl_confirmed,
                            vol_w=vol_w,
                            merge_tol=atr_i * params.wall_merge_atr,
                            max_count=params.wall_max_count,
                        )

        making_hh_i = last_ph is not None and prev_ph is not None and last_ph > prev_ph
        making_ll_i = last_pl is not None and prev_pl is not None and last_pl < prev_pl
        if making_hh_i and last_ph is not None:
            swing_high_range = last_ph
        if making_ll_i and last_pl is not None:
            swing_low_range = last_pl

        # IDM sweep detection
        if internal_pl is not None and l_i < internal_pl and c_i > internal_pl:
            idm_bull_swept = True
        if internal_ph is not None and h_i > internal_ph and c_i < internal_ph:
            idm_bear_swept = True

        # Delta-Price Absorption Divergence
        delta_bull_div = bool(making_ll_i and idx >= L and cum_delta > cum_delta_hist[idx - L])

        # BOS / CHoCH
        prev_c = closes[idx - 1] if idx > 0 else o_i
        bos_up = last_ph is not None and prev_c <= last_ph and c_i > last_ph
        bos_dn = last_pl is not None and prev_c >= last_pl and c_i < last_pl

        choch_bull = bos_up and trend_state == "bearish"
        choch_bear = bos_dn and trend_state == "bullish"
        bos_bull = bos_up and trend_state != "bearish"
        bos_bear = bos_dn and trend_state != "bullish"

        if bos_up:
            trend_state = "bullish"
            idm_bull_swept = False
            bars_since_bull_break = 0
        else:
            bars_since_bull_break += 1
        if bos_dn:
            trend_state = "bearish"
            idm_bear_swept = False

        body_pct = abs(c_i - o_i) / c_rng if c_rng > 0 else 0.5
        if bos_up or bos_dn:
            bos_strength = (
                "strong" if body_pct > 0.65 else ("medium" if body_pct > 0.40 else "weak")
            )
        else:
            bos_strength = "weak"

        # Section 7: Age/mitigate Order Blocks & transition broken OBs into Breakers
        for ob_idx in range(len(active_obs) - 1, -1, -1):
            ob = active_obs[ob_idx]
            ob.age += 1
            if ob.direction == "bull" and c_i < ob.bottom:
                if params.use_breakers:
                    active_breakers.append(
                        _BreakerZone(top=ob.top, bottom=ob.bottom, direction="bear_breaker")
                    )
                active_obs.pop(ob_idx)
            elif ob.direction == "bear" and c_i > ob.top:
                if params.use_breakers:
                    active_breakers.append(
                        _BreakerZone(top=ob.top, bottom=ob.bottom, direction="bull_breaker")
                    )
                active_obs.pop(ob_idx)
            elif ob.age > params.ob_max_age:
                active_obs.pop(ob_idx)

        if bos_bull or choch_bull or bos_bear or choch_bear:
            ob_dir: Literal["bull", "bear"] = "bull" if (bos_bull or choch_bull) else "bear"
            ob_str: Literal["strong", "medium", "weak"] = (
                "strong" if rvol >= 1.5 else ("medium" if rvol >= 1.0 else "weak")
            )
            max_lb = min(params.ob_lookback, 50, idx)
            for lb in range(1, max_lb + 1):
                k = idx - lb
                is_opposing = (ob_dir == "bull" and closes[k] < opens[k]) or (
                    ob_dir == "bear" and closes[k] > opens[k]
                )
                if is_opposing:
                    active_obs.append(
                        _OrderBlockZone(
                            top=highs[k],
                            bottom=lows[k],
                            ce_50=(highs[k] + lows[k]) / 2.0,
                            direction=ob_dir,
                            strength=ob_str,
                        )
                    )
                    if len(active_obs) > 5:
                        active_obs.pop(0)
                    break

        for br_idx in range(len(active_breakers) - 1, -1, -1):
            brk = active_breakers[br_idx]
            brk.age += 1
            if (
                (brk.direction == "bull_breaker" and c_i < brk.bottom)
                or (brk.direction == "bear_breaker" and c_i > brk.top)
                or brk.age > params.ob_max_age
            ):
                active_breakers.pop(br_idx)

        # Section 8: Fair Value Gaps
        for f_idx in range(len(active_fvgs) - 1, -1, -1):
            fvg = active_fvgs[f_idx]
            fvg.age += 1
            f_target = (
                fvg.ce_50
                if params.use_ce_50
                else (fvg.bottom if fvg.direction == "bull" else fvg.top)
            )
            if (
                (fvg.direction == "bull" and c_i < fvg.bottom and l_i <= f_target)
                or (fvg.direction == "bear" and c_i > fvg.top and h_i >= f_target)
                or fvg.age > params.fvg_lookback
            ):
                active_fvgs.pop(f_idx)

        min_fvg = atr_i * params.fvg_min_atr_pct
        if idx >= 2:
            if l_i > highs[idx - 2] and (l_i - highs[idx - 2]) >= min_fvg:
                active_fvgs.append(
                    _FvgZone(
                        top=l_i,
                        bottom=highs[idx - 2],
                        ce_50=(l_i + highs[idx - 2]) / 2.0,
                        direction="bull",
                    )
                )
                if len(active_fvgs) > 5:
                    active_fvgs.pop(0)
            if h_i < lows[idx - 2] and (lows[idx - 2] - h_i) >= min_fvg:
                active_fvgs.append(
                    _FvgZone(
                        top=lows[idx - 2],
                        bottom=h_i,
                        ce_50=(lows[idx - 2] + h_i) / 2.0,
                        direction="bear",
                    )
                )
                if len(active_fvgs) > 5:
                    active_fvgs.pop(0)

        # Section 9: Liquidity Sweeps
        bull_sweep = False
        bear_sweep = False
        liq_score = 0.0
        for pool in active_liq:
            if not pool.swept:
                if pool.direction == "bsl" and h_i > pool.price and c_i < pool.price:
                    bear_sweep = True
                    liq_score = max(liq_score, 0.9)
                    pool.swept = True
                elif pool.direction == "ssl" and l_i < pool.price and c_i > pool.price:
                    bull_sweep = True
                    liq_score = max(liq_score, 0.9)
                    pool.swept = True
        if not bull_sweep and last_pl is not None and l_i < last_pl and c_i > last_pl:
            bull_sweep = True
            liq_score = max(liq_score, 0.6)
        if not bear_sweep and last_ph is not None and h_i > last_ph and c_i < last_ph:
            bear_sweep = True
            liq_score = max(liq_score, 0.6)

        # Age / break Liquidity Walls
        if params.use_walls:
            for w_idx in range(len(active_walls) - 1, -1, -1):
                w = active_walls[w_idx]
                w.age += 1
                if not w.broken and (c_i > w.top or c_i < w.bottom):
                    w.broken = True
                if w.age > params.wall_lookback * 3:
                    active_walls.pop(w_idx)

    # Evaluate final bar (idx = n - 1) confluence state
    c_now = closes[-1]
    h_now = highs[-1]
    l_now = lows[-1]
    o_now = opens[-1]

    making_hh = bool(last_ph is not None and prev_ph is not None and last_ph > prev_ph)
    making_hl = bool(last_pl is not None and prev_pl is not None and last_pl > prev_pl)
    str_bull = making_hh and making_hl

    inside_bull_ob = False
    inside_bull_breaker = False
    ob_score = 0.0
    for ob in active_obs:
        # Touching or trading inside active Bullish OB zone (within 0.25 ATR tolerance on touch)
        if ob.direction == "bull" and l_now <= ob.top + last_atr * 0.20 and c_now >= ob.bottom:
            str_val = 1.0 if ob.strength == "strong" else (0.6 if ob.strength == "medium" else 0.3)
            age_val = max(0.0, 1.0 - ob.age / float(max(params.ob_max_age, 1)))
            inside_bull_ob = True
            ob_score = max(ob_score, str_val * age_val)

    for brk in active_breakers:
        if (
            brk.direction == "bull_breaker"
            and l_now <= brk.top + last_atr * 0.20
            and c_now >= brk.bottom
        ):
            inside_bull_breaker = True
            ob_score = max(ob_score, 0.85)

    bull_fvg_active = False
    fvg_score = 0.0
    for fvg in active_fvgs:
        if fvg.direction == "bull" and c_now >= fvg.bottom:
            prox = abs(c_now - fvg.ce_50) / last_atr
            sc = max(0.0, 1.0 - fvg.age / float(params.fvg_lookback)) * max(0.0, 1.0 - prox * 0.5)
            bull_fvg_active = True
            fvg_score = max(fvg_score, sc)

    # Section 10: Dealing Range Premium / Discount / OTE anchored to current swing leg
    if last_pl is not None:
        leg_hi = max(highs[last_pl_idx:])
        if last_ph is not None and last_ph > leg_hi:
            leg_hi = last_ph
        if leg_hi > last_pl:
            swing_low_range = last_pl
            swing_high_range = leg_hi
    if (
        swing_high_range is not None
        and swing_low_range is not None
        and swing_high_range > swing_low_range
    ):
        pd_pos = (c_now - swing_low_range) / (swing_high_range - swing_low_range)
    else:
        recent_hi = max(highs[-min(60, n) :])
        recent_lo = min(lows[-min(60, n) :])
        pd_pos = (c_now - recent_lo) / (recent_hi - recent_lo) if recent_hi > recent_lo else 0.5

    # Bullish Fibonacci Dealing Range [0.0 = Swing Low, 1.0 = Swing High]:
    # - Discount: below 50% Equilibrium (pd_pos <= 0.50)
    # - Bullish OTE (61.8% - 78.6% pullback from High toward Low): 0.214 <= pd_pos <= 0.382
    # - Premium: upper 38.2% zone (pd_pos >= 0.618)
    in_discount = pd_pos <= 0.50
    in_premium = pd_pos >= 0.618
    in_ote = 0.214 <= pd_pos <= 0.382

    # Section 11: Market Regime & Adaptive Multipliers
    valid_atrs = [x for x in atr_series[-20:] if x is not None]
    atr_sma = sum(valid_atrs) / len(valid_atrs) if valid_atrs else last_atr
    atr_ratio = last_atr / atr_sma if atr_sma > 0 else 1.0

    if atr_ratio > 1.8 and last_adx > 25.0:
        regime = "Volatile"
    elif atr_ratio > 1.8:
        regime = "Expansion"
    elif atr_ratio < 0.6:
        regime = "Compression"
    elif last_adx > 25.0:
        regime = "Trending"
    elif last_adx < 20.0:
        regime = "Ranging"
    else:
        regime = "Trending"

    rw_trend = 1.5 if regime == "Trending" else 1.0
    rw_str = 1.5 if regime == "Trending" else 1.0
    rw_ob = 1.8 if regime == "Ranging" else 1.0
    rw_liq = 1.8 if regime == "Ranging" else 1.0
    rw_bos = 2.0 if regime == "Compression" else 1.0
    rw_rvol = 1.5 if regime == "Compression" else 1.0

    # Section 12 & 13: VWAP & Momentum Composite
    if vwap_override is not None and vwap_override > 0:
        vwap_val = vwap_override
    else:
        vw_slice = min(60, n)
        num = sum(
            ((highs[-i] + lows[-i] + closes[-i]) / 3.0) * vols[-i] for i in range(1, vw_slice + 1)
        )
        den = sum(vols[-vw_slice:])
        vwap_val = num / den if den > 0 else c_now
    above_vwap = c_now > vwap_val

    ema_bull = c_now > last_e21 and last_e21 > last_e50
    e21_prev5 = ema21_s[-6] if n >= 6 and ema21_s[-6] is not None else last_e21
    slope_bull = last_e21 > e21_prev5
    rsi_bull = last_rsi > 55.0
    macd_bull = last_hist > 0.0

    b_cnt = (
        int(ema_bull)
        + int(slope_bull)
        + int(last_pdi > last_mdi and last_adx > 25.0)
        + int(str_bull)
        + int(rsi_bull)
        + int(macd_bull)
    )
    bull_score = b_cnt / 6.0
    trend_label = (
        "Bullish" if bull_score >= 0.6 else ("Weak Bull" if bull_score >= 0.34 else "Neutral/Bear")
    )

    # Section 3: Multi-Timeframe Matrix
    htf_b_cnt, htf_s_cnt = _compute_mtf_votes(candles, epochs=epochs, closes=closes)
    htf_is_bull = htf_b_cnt >= params.min_htf_bull_count

    # Section 14: Session & ICT Silver Bullet
    session_label, is_sb, session_ok = _evaluate_ny_session_and_silver_bullet(
        ts, use_sess_flt=params.use_sess_flt
    )

    # Section 15: Adaptive Confidence (0-100), 12-Factor Probability, & Composite Grade
    w_trend = 0.22 * rw_trend
    w_str = 0.18 * rw_str
    w_bos = 0.15 * rw_bos
    w_ob = 0.12 * rw_ob
    w_fvg = 0.08
    w_liq = 0.08 * rw_liq
    w_vwap = 0.07
    w_rvol = 0.05 * rw_rvol
    w_mom = 0.05
    total_w = w_trend + w_str + w_bos + w_ob + w_fvg + w_liq + w_vwap + w_rvol + w_mom
    scl = 1.0 / (total_w if total_w > 0 else 1.0)

    recent_bull_break = bos_bull or choch_bull or bars_since_bull_break <= params.retest_window_bars
    bos_m = (
        (1.0 if bos_strength == "strong" else (0.7 if bos_strength == "medium" else 0.4))
        if (bos_bull or choch_bull)
        else (0.60 if recent_bull_break else 0.0)
    )
    rvol_q = min(1.0, rvol / max(0.1, params.rvol_thresh * 2.0))
    rsi_bq = max(0.0, (last_rsi - 50.0) / 50.0)
    mcd_bq = 1.0 if last_hist > 0 else 0.0
    mom_b = (rsi_bq + mcd_bq) / 2.0

    struct_ok = (
        str_bull
        or choch_bull
        or bos_bull
        or (trend_state == "bullish" and (making_hl or making_hh))
    )

    long_raw = (
        (1.0 if htf_is_bull else 0.0) * w_trend
        + (1.0 if (struct_ok or trend_state == "bullish") else 0.0) * w_str
        + bos_m * w_bos
        + (ob_score if (inside_bull_ob or inside_bull_breaker) else 0.0) * w_ob
        + (fvg_score if bull_fvg_active else 0.0) * w_fvg
        + (liq_score if bull_sweep else 0.0) * w_liq
        + (1.0 if above_vwap else 0.0) * w_vwap
        + rvol_q * w_rvol
        + mom_b * w_mom
    ) * scl

    if in_discount and not in_premium:
        long_raw += 0.10
    if in_ote:
        long_raw += 0.04
    if delta_bull_div and params.use_delta_div:
        long_raw += 0.08
    if is_sb and params.use_sb_boost:
        long_raw += 0.05
    long_raw = min(1.0, max(0.0, long_raw))
    long_conf = round(long_raw * 100.0)

    # 9 orthogonal institutional confluence dimensions (avoiding mutually contradictory
    # simultaneous swing-high BOS + deep-discount SSL sweep requirements on a single bar).
    pb_cnt = (
        int(htf_is_bull)
        + int(struct_ok)
        + int(bos_bull or choch_bull or recent_bull_break)
        + int(inside_bull_ob or inside_bull_breaker or bull_fvg_active)
        + int(bull_sweep or idm_bull_swept or in_discount or in_ote or bos_bull)
        + int(above_vwap or in_discount)
        + int(rvol >= min(params.rvol_thresh, 1.15) or delta_bull_div)
        + int(last_rsi >= 50.0 or macd_bull)
        + int(last_adx >= 20.0 or is_sb)
    )
    prob_long = min(100, round((pb_cnt / 9.0) * 100.0))
    composite = round(0.60 * long_conf + 0.40 * prob_long)

    if composite >= 90:
        grade = "A+"
    elif composite >= 80:
        grade = "A"
    elif composite >= 65:
        grade = "B"
    elif composite >= 50:
        grade = "C"
    else:
        grade = "Avoid"

    eff_min_conf = params.min_conf + (
        params.vol_adj_conf_add if (params.use_vol_adj_conf and regime == "Volatile") else 0
    )

    # Nearest unbroken Liquidity Walls
    unbroken_walls = [w for w in active_walls if not w.broken]
    nearest_res: float | None = None
    nearest_sup: float | None = None
    for w in unbroken_walls:
        if w.bottom > c_now and (nearest_res is None or w.bottom < nearest_res):
            nearest_res = w.bottom
        if w.top < c_now and (nearest_sup is None or w.top > nearest_sup):
            nearest_sup = w.top

    # Section 16 Entry Gating
    blocks: list[str] = []
    if not session_ok:
        blocks.append("session_filtered")
    if not htf_is_bull:
        blocks.append("mtf_not_bullish")
    if not struct_ok:
        blocks.append("structure_not_bullish")

    zone_hit = (
        inside_bull_ob
        or inside_bull_breaker
        or (params.allow_fvg_confluence_entry and bull_fvg_active)
    )
    if params.require_ob_or_fvg_zone and not zone_hit:
        blocks.append("outside_ob_breaker_fvg_zone")

    if (
        params.avoid_premium_retest
        and in_premium
        and not (bos_bull or choch_bull or bars_since_bull_break <= 2)
    ):
        blocks.append("premium_zone_exhaustion")

    bar_rng_now = h_now - l_now
    close_loc_now = (c_now - l_now) / bar_rng_now if bar_rng_now > 0 else 0.5
    bull_rejection_bar = c_now > o_now and close_loc_now >= 0.50
    trigger_hit = (
        bos_bull
        or choch_bull
        or bull_sweep
        or (zone_hit and (recent_bull_break or trend_state == "bullish") and bull_rejection_bar)
    )
    if not trigger_hit:
        blocks.append("awaiting_bos_choch_or_sweep_trigger")

    if params.use_idm and not (idm_bull_swept or bull_sweep):
        blocks.append("awaiting_idm_sweep")

    if long_conf < eff_min_conf:
        blocks.append(f"confidence_{long_conf}_below_{eff_min_conf}")
    if GRADE_RANK.get(grade, 0) < GRADE_RANK.get(params.min_grade, 2):
        blocks.append(f"grade_{grade}_below_{params.min_grade}")

    risk_dist = last_atr * params.atr_mult_sl
    if params.use_walls and nearest_res is not None and (nearest_res - c_now) < 0.5 * risk_dist:
        blocks.append("overhead_liquidity_wall")

    return SmcProSnapshot(
        regime=regime,
        session_label=session_label,
        is_silver_bullet=is_sb,
        session_ok=session_ok,
        trend_label=trend_label,
        htf_bull_count=htf_b_cnt,
        htf_bear_count=htf_s_cnt,
        htf_is_bull=htf_is_bull,
        str_bull=str_bull,
        making_hh=making_hh,
        making_hl=making_hl,
        bos_bull=bos_bull,
        choch_bull=choch_bull,
        recent_bull_break=recent_bull_break,
        bos_strength=bos_strength,
        idm_bull_swept=idm_bull_swept,
        idm_bear_swept=idm_bear_swept,
        inside_bull_ob=inside_bull_ob,
        inside_bull_breaker=inside_bull_breaker,
        bull_fvg_active=bull_fvg_active,
        bull_sweep=bull_sweep,
        in_discount=in_discount,
        in_premium=in_premium,
        in_ote=in_ote,
        delta_bull_div=delta_bull_div,
        above_vwap=above_vwap,
        rvol=rvol,
        atr_val=last_atr,
        rsi_val=last_rsi,
        adx_val=last_adx,
        long_conf=long_conf,
        eff_min_conf=eff_min_conf,
        prob_long=prob_long,
        composite=composite,
        grade=grade,
        active_walls=len(unbroken_walls),
        nearest_wall_sup=nearest_sup,
        nearest_wall_res=nearest_res,
        long_triggered=(len(blocks) == 0),
        block_reasons=tuple(blocks),
    )


def _merge_or_add_wall(
    walls: list[_LiquidityWallZone],
    *,
    top_in: float,
    bottom_in: float,
    vol_w: float,
    merge_tol: float,
    max_count: int,
) -> None:
    new_mid = (top_in + bottom_in) / 2.0
    for w in walls:
        w_mid = (w.top + w.bottom) / 2.0
        if abs(w_mid - new_mid) <= merge_tol:
            w.top = max(w.top, top_in)
            w.bottom = min(w.bottom, bottom_in)
            w.vol_weight = max(w.vol_weight, vol_w)
            w.age = 0
            w.broken = False
            return
    walls.append(_LiquidityWallZone(top=top_in, bottom=bottom_in, vol_weight=vol_w))
    if len(walls) > max_count:
        walls.pop(0)


class SmcProGoldStrategy:
    """Institutional SMC Pro v3.3 Gold (``XAU/USD``) Trading Strategy."""

    code = "smc_pro_v3"
    version = 3

    def __init__(self, params: SmcProGoldParams, settings: TradeSettings) -> None:
        self.p = params
        self.s = settings
        self.features_cfg = params.feature_config()

    @property
    def warmup_bars(self) -> int:
        return max(self.features_cfg.warmup_bars, 2 * self.p.swing_len + 10, 40)

    def _effective_hours(self) -> TradingHoursSpec:
        return self.s.trading_hours if self.s.trading_hours is not None else GOLD_HOURS

    def evaluate_entry(self, ctx: MarketContext) -> EntryDecision:
        p, s = self.p, self.s
        reasons: list[NoTradeReason] = []
        features = ctx.features()
        hours = self._effective_hours()
        gold_session = classify_gold_session(ctx.ts)

        if not ctx.feed_live:
            reasons.append(R.DATA_NOT_LIVE)
        if not hours.is_open(ctx.ts, apply_buffers=False) or gold_session == "weekend_closed":
            reasons.append(R.MARKET_CLOSED)

        if (
            not ctx.candle_complete
            or ctx.best_ask is None
            or ctx.best_bid is None
            or ctx.book_age_seconds is None
            or ctx.book_age_seconds > p.max_book_age_seconds
        ):
            reasons.append(R.DATA_INCOMPLETE)

        if ctx.bars < self.warmup_bars or len(ctx.recent_candles) < 35:
            reasons.append(R.INSUFFICIENT_HISTORY)
            return EntryDecision(None, tuple(reasons), features)

        # Fast-path off-session / closed-market / stale-quote bars before running 300-bar SMC batch
        sess_label, is_sb, sess_ok = _evaluate_ny_session_and_silver_bullet(
            ctx.ts, use_sess_flt=p.use_sess_flt
        )
        if not sess_ok and R.MARKET_CLOSED not in reasons:
            reasons.append(R.MARKET_CLOSED)
        if reasons:
            early_blocks: list[str] = []
            if not sess_ok or R.MARKET_CLOSED in reasons:
                early_blocks.append("session_filtered")
            if R.DATA_NOT_LIVE in reasons:
                early_blocks.append("data_not_live")
            if R.DATA_INCOMPLETE in reasons:
                early_blocks.append("data_incomplete")
            features.update(
                {
                    "smc_session": sess_label,
                    "smc_silver_bullet": is_sb,
                    "smc_grade": "Avoid",
                    "smc_long_conf": 0,
                    "smc_block_reasons": early_blocks or [r.value.lower() for r in reasons],
                }
            )
            return EntryDecision(None, tuple(reasons), features)

        candles: Sequence[Candle] = tuple(c for c in ctx.recent_candles if isinstance(c, Candle))
        if len(candles) < 35:
            reasons.append(R.INSUFFICIENT_HISTORY)
            return EntryDecision(None, tuple(reasons), features)

        snap = evaluate_smc_pro_snapshot(
            candles,
            p,
            ts=ctx.ts,
            vwap_override=ctx.vwap,
        )
        if snap is None:
            reasons.append(R.INSUFFICIENT_HISTORY)
            return EntryDecision(None, tuple(reasons), features)

        features.update(snap.to_features_dict())

        if not snap.session_ok:
            if R.MARKET_CLOSED not in reasons:
                reasons.append(R.MARKET_CLOSED)
        if not snap.htf_is_bull or not (snap.str_bull or snap.recent_bull_break):
            reasons.append(R.TREND_NOT_UP)
        if not snap.long_triggered and not reasons:
            if any(
                b.startswith("confidence_") or b.startswith("grade_") for b in snap.block_reasons
            ):
                reasons.append(R.MOMENTUM_WEAK)
            elif "outside_ob_breaker_fvg_zone" in snap.block_reasons:
                reasons.append(R.PRICE_BELOW_FAST_EMA)
            else:
                reasons.append(R.TREND_NOT_UP)

        if ctx.spread_bps is None or ctx.spread_bps > s.max_spread_bps:
            reasons.append(R.SPREAD_TOO_WIDE)

        atr_pct = snap.atr_val / float(ctx.close) if ctx.close > 0 else None
        if atr_pct is None or atr_pct < p.min_atr_pct:
            reasons.append(R.VOLATILITY_TOO_LOW)
        elif atr_pct > p.max_atr_pct:
            reasons.append(R.VOLATILITY_TOO_HIGH)

        entry_liq = Liquidity.MAKER if p.entry_liquidity == "maker" else Liquidity.TAKER
        spread_used = Decimal(0) if entry_liq is Liquidity.MAKER else (ctx.spread_bps or Decimal(0))
        rt_cost = round_trip_cost(
            s.fees,
            spread_bps=spread_used,
            slippage_bps=s.expected_slippage_bps,
            entry=entry_liq,
            exit_=Liquidity.TAKER,
        )
        expected_cost_pct = rt_cost.total * HUNDRED

        if reasons or not snap.long_triggered or ctx.best_ask is None or ctx.best_bid is None:
            features["smc_block_reasons"] = list(snap.block_reasons)
            return EntryDecision(None, tuple(reasons), features)

        price_ref = ctx.best_bid if entry_liq is Liquidity.MAKER else ctx.best_ask
        atr_risk_dist = Decimal(str(round(snap.atr_val * p.atr_mult_sl, 4)))
        pct_stop_dist = price_ref * (s.stop_loss_pct / HUNDRED)
        risk_dist = atr_risk_dist if atr_risk_dist > Decimal("0.05") else pct_stop_dist

        target_r = Decimal(str(round(p.effective_target_r, 4)))
        reward_dist = risk_dist * target_r
        effective_tp_pct = (reward_dist / price_ref) * HUNDRED if price_ref > 0 else Decimal(0)
        if effective_tp_pct < expected_cost_pct * Decimal(str(p.min_edge_multiple)):
            return EntryDecision(None, (R.EDGE_BELOW_COSTS,), features)

        stop_px = price_ref - risk_dist
        tp_px = price_ref + reward_dist
        tp1_px = price_ref + risk_dist * Decimal(str(p.rr_ratio))
        tp2_px = price_ref + risk_dist * Decimal(str(p.tp2_mult))
        tp3_px = price_ref + risk_dist * Decimal(str(p.tp3_mult))
        features.update(
            {
                "smc_tp1_price": str(tp1_px),
                "smc_tp2_price": str(tp2_px),
                "smc_tp3_price": str(tp3_px),
                "smc_risk_dist": str(risk_dist),
            }
        )

        tags: list[str] = [
            f"smc_pro_v3_grade_{snap.grade}",
            f"conf_{snap.long_conf}pct",
            f"regime_{snap.regime.lower()}",
            f"mtf_{snap.htf_bull_count}of5",
        ]
        if snap.is_silver_bullet:
            tags.append("ict_silver_bullet")
        if snap.inside_bull_ob:
            tags.append("bull_order_block")
        if snap.inside_bull_breaker:
            tags.append("bull_breaker_block")
        if snap.bull_fvg_active:
            tags.append("bull_fvg_ce50")
        if snap.bull_sweep:
            tags.append("ssl_liquidity_sweep")

        return EntryDecision(
            EntrySignal(
                symbol=ctx.symbol,
                side=Side.BUY,
                price_ref=price_ref,
                stop_price=stop_px,
                take_profit_price=tp_px,
                reasons=tuple(tags),
                features=features,
                expected_cost_pct=expected_cost_pct,
            ),
            (),
            features,
        )

    def evaluate_exit(
        self, ctx: MarketContext | None, position: PositionView, bid: Decimal, now: datetime
    ) -> ExitSignal | None:
        if bid <= position.stop_price:
            return ExitSignal(
                position.symbol,
                ExitReason.STOP_LOSS,
                bid,
                f"bid {bid} <= stop {position.stop_price}",
            )
        if bid >= position.take_profit_price:
            return ExitSignal(
                position.symbol,
                ExitReason.TAKE_PROFIT,
                bid,
                f"bid {bid} >= smc target {position.take_profit_price}",
            )
        if self.s.max_hold is not None and now - position.opened_at >= self.s.max_hold:
            return ExitSignal(position.symbol, ExitReason.TIMEOUT, bid, "max hold time reached")

        init_risk = position.entry_price - position.stop_price
        if init_risk <= 0 or ctx is None:
            return None

        # Reconstruct peak favorable excursion across closed bars strictly AFTER position entry
        peak_px = bid
        for raw_c in ctx.recent_candles:
            if isinstance(raw_c, Candle) and raw_c.close_time > position.opened_at:
                if raw_c.high > peak_px:
                    peak_px = raw_c.high

        tp1_px = position.entry_price + init_risk * Decimal(str(self.p.rr_ratio))
        if self.p.use_be and peak_px >= tp1_px:
            be_floor = position.entry_price + init_risk * Decimal("0.15")
            if bid <= be_floor:
                return ExitSignal(
                    position.symbol,
                    ExitReason.SIGNAL,
                    bid,
                    f"SMC Pro v3.3 breakeven stop after TP1 ({tp1_px}) tagged",
                )

        if self.p.use_trail and ctx.atr is not None and ctx.atr > 0 and peak_px >= tp1_px:
            trail_dist = Decimal(str(round(ctx.atr * self.p.trail_mult, 4)))
            trail_stop = peak_px - trail_dist
            if trail_stop > position.stop_price and bid <= trail_stop:
                return ExitSignal(
                    position.symbol,
                    ExitReason.SIGNAL,
                    bid,
                    f"SMC Pro v3.3 ATR trailing stop ({trail_stop}) hit from peak {peak_px}",
                )

        return None
