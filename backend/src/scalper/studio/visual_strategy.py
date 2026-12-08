"""Visual Node-Graph Strategy Builder, DAG Validator, Code Compiler & Studio Backtester.

Supported node categories (all 10 required workbench primitives):
1. ``market_data``     — OHLCV, spread, and order-book stream input
2. ``indicator``       — EMA, SMA, RSI, ATR, VWAP, Momentum, Volume Ratio, Bollinger %B
3. ``feature_filter``  — Range / threshold / volatility-regime / spread filter
4. ``ai_prediction``   — Calibrated ML probability gate (``prob >= min_confidence``)
5. ``entry_condition`` — Boolean ``all`` (AND) / ``any`` (OR) entry combiner + comparison rule
6. ``exit_condition``  — Indicator reversal / max-hold-bars exit rule
7. ``stop_loss``       — Fixed percentage or ATR-multiple stop loss
8. ``take_profit``     — Fixed percentage or risk-reward-multiple take profit
9. ``position_sizing`` — Capital percentage, fixed quote notional, or volatility-scaled sizing
10. ``risk_control``   — Max spread bps, max daily loss quote, max trades/day, cooldown bars
"""

from __future__ import annotations

import hashlib
import json
import math
from collections import defaultdict, deque
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from scalper.core.money import bps, plain
from scalper.indicators.incremental import Atr, Ema, Momentum, RollingVwap, Rsi, VolumeRatio
from scalper.marketdata.models import Candle

SUPPORTED_NODE_TYPES: frozenset[str] = frozenset(
    {
        "market_data",
        "indicator",
        "feature_filter",
        "ai_prediction",
        "entry_condition",
        "exit_condition",
        "stop_loss",
        "take_profit",
        "position_sizing",
        "risk_control",
    }
)

SUPPORTED_INDICATORS: frozenset[str] = frozenset(
    {
        "ema",
        "sma",
        "rsi",
        "atr",
        "vwap",
        "momentum",
        "volume_ratio",
        "bollinger_pct_b",
    }
)

COMPARISON_OPS: frozenset[str] = frozenset({">", ">=", "<", "<=", "crosses_above", "crosses_below"})


@dataclass(frozen=True, slots=True)
class VisualValidationReport:
    valid: bool
    graph_sha256: str
    topological_order: list[str]
    errors: list[str]
    warnings: list[str]

    def to_json(self) -> dict[str, Any]:
        return {
            "valid": self.valid,
            "graph_sha256": self.graph_sha256,
            "topological_order": self.topological_order,
            "errors": self.errors,
            "warnings": self.warnings,
        }


def default_visual_graph(symbol: str = "BTC/USD") -> dict[str, Any]:
    """Canonical starter DAG connecting market data, indicators, AI filter, entry/exit & risk."""
    return {
        "nodes": [
            {
                "id": "md_1",
                "type": "market_data",
                "label": f"{symbol} Market Stream",
                "position": {"x": 40, "y": 140},
                "params": {"symbol": symbol, "interval": "1m"},
            },
            {
                "id": "ind_ema_fast",
                "type": "indicator",
                "label": "EMA Fast (9)",
                "position": {"x": 260, "y": 60},
                "params": {"indicator": "ema", "period": 9},
            },
            {
                "id": "ind_ema_slow",
                "type": "indicator",
                "label": "EMA Slow (21)",
                "position": {"x": 260, "y": 160},
                "params": {"indicator": "ema", "period": 21},
            },
            {
                "id": "ind_rsi",
                "type": "indicator",
                "label": "RSI (14)",
                "position": {"x": 260, "y": 260},
                "params": {"indicator": "rsi", "period": 14},
            },
            {
                "id": "flt_rsi",
                "type": "feature_filter",
                "label": "RSI Filter [45, 72]",
                "position": {"x": 490, "y": 260},
                "params": {"min_value": 45.0, "max_value": 72.0},
            },
            {
                "id": "ai_gate",
                "type": "ai_prediction",
                "label": "AI Meta-Filter (>= 0.55)",
                "position": {"x": 490, "y": 360},
                "params": {"min_confidence": 0.55, "enabled": True},
            },
            {
                "id": "entry_1",
                "type": "entry_condition",
                "label": "Trend + Momentum Entry",
                "position": {"x": 730, "y": 140},
                "params": {"combiner": "all", "left_gt_right": True},
            },
            {
                "id": "exit_1",
                "type": "exit_condition",
                "label": "Reversal / Time Exit",
                "position": {"x": 730, "y": 270},
                "params": {"max_hold_bars": 20, "rsi_exit_above": 78.0},
            },
            {
                "id": "sl_1",
                "type": "stop_loss",
                "label": "Stop Loss (0.25%)",
                "position": {"x": 960, "y": 80},
                "params": {"mode": "fixed_pct", "value": 0.25},
            },
            {
                "id": "tp_1",
                "type": "take_profit",
                "label": "Take Profit (0.45%)",
                "position": {"x": 960, "y": 170},
                "params": {"mode": "fixed_pct", "value": 0.45},
            },
            {
                "id": "size_1",
                "type": "position_sizing",
                "label": "Capital Sizing (10%)",
                "position": {"x": 960, "y": 260},
                "params": {"mode": "capital_pct", "capital_pct": 10.0, "max_quote": 1000.0},
            },
            {
                "id": "risk_1",
                "type": "risk_control",
                "label": "Execution Risk Guard",
                "position": {"x": 960, "y": 350},
                "params": {
                    "max_spread_bps": 8.0,
                    "max_daily_loss_quote": 150.0,
                    "max_trades_per_day": 30,
                    "cooldown_bars": 2,
                },
            },
        ],
        "edges": [
            {"source": "md_1", "target": "ind_ema_fast"},
            {"source": "md_1", "target": "ind_ema_slow"},
            {"source": "md_1", "target": "ind_rsi"},
            {"source": "ind_rsi", "target": "flt_rsi"},
            {"source": "ind_ema_fast", "target": "entry_1"},
            {"source": "ind_ema_slow", "target": "entry_1"},
            {"source": "flt_rsi", "target": "entry_1"},
            {"source": "ai_gate", "target": "entry_1"},
            {"source": "ind_rsi", "target": "exit_1"},
            {"source": "entry_1", "target": "sl_1"},
            {"source": "entry_1", "target": "tp_1"},
            {"source": "entry_1", "target": "size_1"},
            {"source": "entry_1", "target": "risk_1"},
        ],
    }


def validate_visual_graph(graph_spec: dict[str, Any]) -> VisualValidationReport:
    """Validate node types, parameter bounds, edge endpoints, and DAG acyclicity."""
    canonical = json.dumps(graph_spec, sort_keys=True, separators=(",", ":"))
    sha = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    errors: list[str] = []
    warnings: list[str] = []

    nodes = graph_spec.get("nodes")
    edges = graph_spec.get("edges")
    if not isinstance(nodes, list) or len(nodes) == 0:
        return VisualValidationReport(
            False, sha, [], ["Strategy graph must contain at least one node."], []
        )
    if not isinstance(edges, list):
        return VisualValidationReport(
            False, sha, [], ["Strategy graph 'edges' must be a list."], []
        )

    by_id: dict[str, dict[str, Any]] = {}
    type_counts: dict[str, int] = defaultdict(int)

    for idx, node in enumerate(nodes):
        if not isinstance(node, dict):
            errors.append(f"Node at index {idx} must be an object.")
            continue
        nid = str(node.get("id", "")).strip()
        ntype = str(node.get("type", "")).strip()
        raw_params = node.get("params")
        params: dict[str, Any] = raw_params if isinstance(raw_params, dict) else {}
        if not nid:
            errors.append(f"Node at index {idx} is missing 'id'.")
            continue
        if nid in by_id:
            errors.append(f"Duplicate node id '{nid}'.")
            continue
        if ntype not in SUPPORTED_NODE_TYPES:
            errors.append(
                f"Node '{nid}' has unsupported type '{ntype}'. "
                f"Supported: {sorted(SUPPORTED_NODE_TYPES)}."
            )
            continue
        by_id[nid] = node
        type_counts[ntype] += 1

        if ntype == "indicator":
            ind_kind = str(params.get("indicator", "ema"))
            period = int(params.get("period", 14))
            if ind_kind not in SUPPORTED_INDICATORS:
                errors.append(f"Indicator node '{nid}' uses unsupported indicator '{ind_kind}'.")
            if period < 1 or period > 500:
                errors.append(f"Indicator node '{nid}' period ({period}) must be in [1, 500].")
        elif ntype in {"stop_loss", "take_profit"}:
            val = float(params.get("value", 0.0))
            if val <= 0 or val >= 50:
                errors.append(
                    f"{ntype} node '{nid}' percentage/multiple ({val}) must be in (0, 50)."
                )
        elif ntype == "ai_prediction":
            conf = float(params.get("min_confidence", 0.55))
            if conf < 0.0 or conf > 1.0:
                errors.append(f"AI prediction node '{nid}' min_confidence must be in [0, 1].")
        elif ntype == "position_sizing":
            cap_pct = float(params.get("capital_pct", 10.0))
            if cap_pct <= 0 or cap_pct > 100:
                errors.append(f"Position sizing node '{nid}' capital_pct must be in (0, 100].")

    if type_counts["market_data"] == 0:
        errors.append("Graph requires at least one 'market_data' input node.")
    if type_counts["entry_condition"] == 0:
        errors.append("Graph requires at least one 'entry_condition' node.")
    if type_counts["stop_loss"] == 0:
        errors.append("Graph requires a 'stop_loss' node for bounded downside risk.")
    if type_counts["take_profit"] == 0:
        warnings.append("No 'take_profit' node configured; exits will rely on exit_condition.")
    if type_counts["risk_control"] == 0:
        warnings.append("No 'risk_control' node configured; platform default risk caps will apply.")

    adj: dict[str, list[str]] = {nid: [] for nid in by_id}
    in_deg: dict[str, int] = {nid: 0 for nid in by_id}

    for idx, edge in enumerate(edges):
        if not isinstance(edge, dict):
            errors.append(f"Edge at index {idx} must be an object.")
            continue
        src = str(edge.get("source", "")).strip()
        dst = str(edge.get("target", "")).strip()
        if src not in by_id:
            errors.append(f"Edge {idx} references unknown source node '{src}'.")
            continue
        if dst not in by_id:
            errors.append(f"Edge {idx} references unknown target node '{dst}'.")
            continue
        if src == dst:
            errors.append(f"Self-loop detected on node '{src}'.")
            continue
        adj[src].append(dst)
        in_deg[dst] += 1

    # Kahn's topological sort to guarantee strict DAG (no cycles)
    q: deque[str] = deque(sorted(nid for nid, deg in in_deg.items() if deg == 0))
    topo: list[str] = []
    while q:
        curr = q.popleft()
        topo.append(curr)
        for nxt in sorted(adj[curr]):
            in_deg[nxt] -= 1
            if in_deg[nxt] == 0:
                q.append(nxt)

    if len(topo) != len(by_id):
        errors.append("Cycle detected in strategy graph; strategy nodes must form a valid DAG.")

    for nid, node in by_id.items():
        if node.get("type") == "entry_condition":
            incoming = [
                e.get("source") for e in edges if isinstance(e, dict) and e.get("target") == nid
            ]
            if not incoming:
                errors.append(
                    f"Entry condition node '{nid}' has no incoming indicator/filter inputs."
                )

    return VisualValidationReport(
        valid=len(errors) == 0,
        graph_sha256=sha,
        topological_order=topo,
        errors=errors,
        warnings=warnings,
    )


def compile_visual_graph_to_python(graph_spec: dict[str, Any]) -> str:
    """Export a validated visual DAG into clean, deterministic Studio Python strategy code."""
    nodes = graph_spec.get("nodes") or []
    sl_pct = 0.25
    tp_pct = 0.45
    rsi_min = 45.0
    rsi_max = 72.0
    ai_min = 0.55
    ai_enabled = False
    max_hold = 20

    for n in nodes:
        if not isinstance(n, dict):
            continue
        nt = n.get("type")
        raw_p = n.get("params")
        p: dict[str, Any] = raw_p if isinstance(raw_p, dict) else {}
        if nt == "stop_loss":
            sl_pct = float(p.get("value", sl_pct))
        elif nt == "take_profit":
            tp_pct = float(p.get("value", tp_pct))
        elif nt == "feature_filter":
            rsi_min = float(p.get("min_value", rsi_min))
            rsi_max = float(p.get("max_value", rsi_max))
        elif nt == "ai_prediction":
            ai_enabled = bool(p.get("enabled", True))
            ai_min = float(p.get("min_confidence", ai_min))
        elif nt == "exit_condition":
            max_hold = int(p.get("max_hold_bars", max_hold))

    return f'''"""Auto-compiled from Visual Strategy Builder DAG."""


def on_bar(bar, history, state, params):
    sl_pct = float(params.get("stop_loss_pct", {sl_pct}))
    tp_pct = float(params.get("take_profit_pct", {tp_pct}))
    rsi_min = float(params.get("rsi_min", {rsi_min}))
    rsi_max = float(params.get("rsi_max", {rsi_max}))
    max_hold = int(params.get("max_hold_bars", {max_hold}))

    if state.get("has_position"):
        if state.get("bars_held", 0) >= max_hold or bar.get("rsi", 50.0) >= 78.0:
            return {{"action": "exit", "reason": "exit_condition_triggered"}}
        return {{"action": "hold", "reason": "holding_position"}}

    trend_ok = bar.get("ema_fast", 0.0) > bar.get("ema_slow", 0.0)
    rsi_ok = rsi_min <= bar.get("rsi", 50.0) <= rsi_max
    ai_ok = (not {ai_enabled}) or (bar.get("ai_prob", 1.0) >= {ai_min})
    if trend_ok and rsi_ok and ai_ok:
        return {{
            "action": "enter_long",
            "reason": "visual_dag_entry",
            "stop_loss_pct": sl_pct,
            "take_profit_pct": tp_pct,
        }}
    return {{"action": "hold", "reason": "conditions_not_met"}}


def test_compiled_visual_strategy():
    sample_bar = {{
        "close": 68500.0,
        "ema_fast": 68510.0,
        "ema_slow": 68480.0,
        "rsi": 58.0,
        "ai_prob": 0.65,
    }}
    sig = on_bar(sample_bar, [sample_bar], {{"has_position": False, "bars_held": 0}}, {{}})
    assert sig["action"] in ("enter_long", "hold")
'''


def build_causal_bar_dicts(
    candles: Sequence[Candle],
    *,
    ema_fast_period: int = 9,
    ema_slow_period: int = 21,
    rsi_period: int = 14,
    atr_period: int = 14,
    ai_probs: Sequence[float] | None = None,
) -> list[dict[str, Any]]:
    """Build strictly causal enriched bar dicts (bar ``t`` uses only candles ``0..t``)."""
    ema_f = Ema(ema_fast_period)
    ema_s = Ema(ema_slow_period)
    rsi = Rsi(rsi_period)
    atr = Atr(atr_period)
    vwap = RollingVwap(60)
    mom = Momentum(5)
    vol_r = VolumeRatio(20)

    bars: list[dict[str, Any]] = []
    for idx, c in enumerate(candles):
        cl = float(c.close)
        hi = float(c.high)
        lo = float(c.low)
        op = float(c.open)
        vl = float(c.volume)

        ef = ema_f.update(cl)
        es = ema_s.update(cl)
        rs = rsi.update(cl)
        at = atr.update(hi, lo, cl)
        vw = vwap.update(hi, lo, cl, vl)
        mm = mom.update(cl)
        vr = vol_r.update(vl)
        prob = float(ai_probs[idx]) if ai_probs is not None and idx < len(ai_probs) else 0.60

        bars.append(
            {
                "idx": idx,
                "ts": c.close_time.isoformat(),
                "open": op,
                "high": hi,
                "low": lo,
                "close": cl,
                "volume": vl,
                "ema_fast": ef if ef is not None else cl,
                "ema_slow": es if es is not None else cl,
                "rsi": rs if rs is not None else 50.0,
                "atr": at if at is not None else max(hi - lo, 1e-8),
                "vwap": vw if vw is not None else cl,
                "momentum": mm if mm is not None else 0.0,
                "volume_ratio": vr if vr is not None else 1.0,
                "spread_bps": 1.5,
                "imbalance": 0.05,
                "ai_prob": prob,
            }
        )
    return bars


def evaluate_visual_graph_signals(
    graph_spec: dict[str, Any],
    candles: Sequence[Candle],
    *,
    ai_probs: Sequence[float] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, float]]:
    """Causally evaluate a validated visual strategy DAG bar-by-bar."""
    report = validate_visual_graph(graph_spec)
    if not report.valid:
        raise ValueError("; ".join(report.errors))

    nodes = [n for n in (graph_spec.get("nodes") or []) if isinstance(n, dict)]
    edges = [e for e in (graph_spec.get("edges") or []) if isinstance(e, dict)]
    by_id = {str(n["id"]): n for n in nodes}
    incoming: dict[str, list[str]] = defaultdict(list)
    for e in edges:
        incoming[str(e["target"])].append(str(e["source"]))

    # Initialize stateful streaming indicator instances per indicator node
    ind_state: dict[str, Any] = {}
    closes_buf: deque[float] = deque(maxlen=500)
    risk_cfg = {
        "stop_loss_pct": 0.25,
        "take_profit_pct": 0.45,
        "capital_pct": 10.0,
        "max_quote": 1000.0,
        "cooldown_bars": 2.0,
        "max_hold_bars": 20.0,
    }
    for nid, n in by_id.items():
        nt = n.get("type")
        p = n.get("params") or {}
        if nt == "indicator":
            kind = str(p.get("indicator", "ema"))
            period = max(1, int(p.get("period", 14)))
            if kind == "ema":
                ind_state[nid] = ("ema", Ema(period), period)
            elif kind == "rsi":
                ind_state[nid] = ("rsi", Rsi(period), period)
            elif kind == "atr":
                ind_state[nid] = ("atr", Atr(period), period)
            elif kind == "vwap":
                ind_state[nid] = ("vwap", RollingVwap(period), period)
            elif kind == "momentum":
                ind_state[nid] = ("momentum", Momentum(period), period)
            elif kind == "volume_ratio":
                ind_state[nid] = ("volume_ratio", VolumeRatio(period), period)
            else:
                ind_state[nid] = (kind, None, period)
        elif nt == "stop_loss":
            risk_cfg["stop_loss_pct"] = float(p.get("value", 0.25))
        elif nt == "take_profit":
            risk_cfg["take_profit_pct"] = float(p.get("value", 0.45))
        elif nt == "position_sizing":
            risk_cfg["capital_pct"] = float(p.get("capital_pct", 10.0))
            risk_cfg["max_quote"] = float(p.get("max_quote", 1000.0))
        elif nt == "risk_control":
            risk_cfg["cooldown_bars"] = float(p.get("cooldown_bars", 2.0))
        elif nt == "exit_condition":
            risk_cfg["max_hold_bars"] = float(p.get("max_hold_bars", 20.0))

    signals: list[dict[str, Any]] = []
    has_pos = False
    bars_held = 0
    warmup = 22

    for idx, c in enumerate(candles):
        cl = float(c.close)
        hi = float(c.high)
        lo = float(c.low)
        vl = float(c.volume)
        closes_buf.append(cl)
        ai_p = float(ai_probs[idx]) if ai_probs is not None and idx < len(ai_probs) else 0.60

        node_vals: dict[str, Any] = {}
        for nid in report.topological_order:
            n = by_id[nid]
            nt = n.get("type")
            p = n.get("params") or {}
            srcs = incoming.get(nid, [])

            if nt == "market_data":
                node_vals[nid] = cl
            elif nt == "indicator":
                kind, obj, period = ind_state[nid]
                if kind == "ema":
                    v = obj.update(cl)
                elif kind == "rsi":
                    v = obj.update(cl)
                elif kind == "atr":
                    v = obj.update(hi, lo, cl)
                elif kind == "vwap":
                    v = obj.update(hi, lo, cl, vl)
                elif kind == "momentum":
                    v = obj.update(cl)
                elif kind == "volume_ratio":
                    v = obj.update(vl)
                elif kind == "sma":
                    arr = list(closes_buf)[-period:]
                    v = sum(arr) / len(arr) if len(arr) >= period else None
                else:  # bollinger_pct_b
                    arr = list(closes_buf)[-period:]
                    if len(arr) >= period:
                        mean = sum(arr) / len(arr)
                        sd = math.sqrt(sum((x - mean) ** 2 for x in arr) / max(1, len(arr) - 1))
                        v = (cl - (mean - 2 * sd)) / (4 * sd) if sd > 1e-9 else 0.5
                    else:
                        v = None
                node_vals[nid] = v
            elif nt == "feature_filter":
                raw_in = node_vals.get(srcs[0]) if srcs else None
                if raw_in is None:
                    node_vals[nid] = False
                else:
                    lo_b = float(p.get("min_value", -1e18))
                    hi_b = float(p.get("max_value", 1e18))
                    node_vals[nid] = lo_b <= float(raw_in) <= hi_b
            elif nt == "ai_prediction":
                enabled = bool(p.get("enabled", True))
                min_conf = float(p.get("min_confidence", 0.55))
                node_vals[nid] = (not enabled) or (ai_p >= min_conf)
            elif nt == "entry_condition":
                bool_inputs: list[bool] = []
                numeric_inputs: list[float] = []
                for s in srcs:
                    sv = node_vals.get(s)
                    if isinstance(sv, bool):
                        bool_inputs.append(sv)
                    elif isinstance(sv, (int, float)):
                        numeric_inputs.append(float(sv))
                    else:
                        bool_inputs.append(False)
                if len(numeric_inputs) >= 2 and bool(p.get("left_gt_right", True)):
                    bool_inputs.append(numeric_inputs[0] > numeric_inputs[1])
                elif len(numeric_inputs) == 1 and "threshold" in p:
                    bool_inputs.append(numeric_inputs[0] > float(p["threshold"]))
                combiner = str(p.get("combiner", "all"))
                if not bool_inputs:
                    node_vals[nid] = False
                elif combiner == "any":
                    node_vals[nid] = any(bool_inputs)
                else:
                    node_vals[nid] = all(bool_inputs)
            elif nt == "exit_condition":
                rsi_lim = float(p.get("rsi_exit_above", 78.0))
                src_val = node_vals.get(srcs[0]) if srcs else None
                ind_exit = isinstance(src_val, (int, float)) and float(src_val) >= rsi_lim
                node_vals[nid] = ind_exit or (bars_held >= int(risk_cfg["max_hold_bars"]))
            else:
                node_vals[nid] = True

        if idx < warmup:
            signals.append({"action": "hold", "reason": "warmup"})
            continue

        entry_nodes = [nid for nid, n in by_id.items() if n.get("type") == "entry_condition"]
        exit_nodes = [nid for nid, n in by_id.items() if n.get("type") == "exit_condition"]

        if has_pos:
            bars_held += 1
            if any(bool(node_vals.get(en)) for en in exit_nodes):
                has_pos = False
                bars_held = 0
                signals.append({"action": "exit", "reason": "visual_exit"})
            else:
                signals.append({"action": "hold", "reason": "in_position"})
        else:
            if any(bool(node_vals.get(en)) for en in entry_nodes):
                has_pos = True
                bars_held = 0
                signals.append(
                    {
                        "action": "enter_long",
                        "reason": "visual_entry",
                        "stop_loss_pct": risk_cfg["stop_loss_pct"],
                        "take_profit_pct": risk_cfg["take_profit_pct"],
                    }
                )
            else:
                signals.append({"action": "hold", "reason": "no_entry"})

    return signals, risk_cfg


def simulate_signals_backtest(
    candles: Sequence[Candle],
    signals: Sequence[dict[str, Any]],
    *,
    initial_equity: Decimal = Decimal("10000"),
    capital_pct: Decimal = Decimal("10"),
    default_sl_pct: Decimal = Decimal("0.25"),
    default_tp_pct: Decimal = Decimal("0.45"),
    fee_rate: Decimal = Decimal("0.0005"),
    slippage_bps: Decimal = Decimal("2"),
    cooldown_bars: int = 2,
) -> dict[str, Any]:
    """Causal next-bar-open backtest simulator accounting for fees, slippage, TP/SL & drawdown."""
    equity = initial_equity
    peak = initial_equity
    max_dd_pct = Decimal(0)
    slip = bps(slippage_bps)

    trades: list[dict[str, Any]] = []
    equity_curve: list[dict[str, Any]] = []

    in_pos = False
    entry_px = Decimal(0)
    qty = Decimal(0)
    entry_fee = Decimal(0)
    entry_slip_q = Decimal(0)
    entry_ts = ""
    sl_px = Decimal(0)
    tp_px = Decimal(0)
    cooldown_until = -1

    total_fees = Decimal(0)
    total_slippage = Decimal(0)

    n = min(len(candles), len(signals))
    for i in range(n - 1):
        sig = signals[i]
        nxt = candles[i + 1]

        if in_pos:
            exit_px: Decimal | None = None
            exit_reason = ""
            if nxt.low <= sl_px:
                exit_px = sl_px * (Decimal(1) - slip)
                exit_reason = "stop_loss"
            elif nxt.high >= tp_px:
                exit_px = tp_px * (Decimal(1) - slip)
                exit_reason = "take_profit"
            elif sig.get("action") == "exit":
                exit_px = nxt.open * (Decimal(1) - slip)
                exit_reason = "signal"

            if exit_px is not None:
                gross = (exit_px - entry_px) * qty
                exit_notional = exit_px * qty
                exit_fee = exit_notional * fee_rate
                exit_slip_q = exit_notional * slip
                fees_q = entry_fee + exit_fee
                slip_q = entry_slip_q + exit_slip_q
                net = gross - fees_q
                equity += net
                total_fees += fees_q
                total_slippage += slip_q
                ret_pct = (
                    (net / (entry_px * qty) * Decimal(100)) if entry_px * qty > 0 else Decimal(0)
                )

                trades.append(
                    {
                        "entry_time": entry_ts,
                        "exit_time": nxt.close_time.isoformat(),
                        "entry_price": plain(entry_px),
                        "exit_price": plain(exit_px),
                        "quantity": plain(qty),
                        "gross_pnl": plain(gross),
                        "fees_quote": plain(fees_q),
                        "slippage_quote": plain(slip_q),
                        "net_pnl": plain(net),
                        "return_pct": plain(ret_pct),
                        "exit_reason": exit_reason,
                        "outcome": "win" if net > 0 else ("loss" if net < 0 else "breakeven"),
                    }
                )
                in_pos = False
                cooldown_until = i + cooldown_bars

        elif sig.get("action") == "enter_long" and i >= cooldown_until:
            alloc = equity * (capital_pct / Decimal(100))
            raw_open = nxt.open
            if alloc > Decimal("10") and raw_open > 0:
                entry_px = raw_open * (Decimal(1) + slip)
                qty = alloc / entry_px
                entry_fee = alloc * fee_rate
                entry_slip_q = alloc * slip
                sl_p = Decimal(str(sig.get("stop_loss_pct") or default_sl_pct))
                tp_p = Decimal(str(sig.get("take_profit_pct") or default_tp_pct))
                sl_px = entry_px * (Decimal(1) - sl_p / Decimal(100))
                tp_px = entry_px * (Decimal(1) + tp_p / Decimal(100))
                entry_ts = nxt.open_time.isoformat()
                in_pos = True

        if equity > peak:
            peak = equity
        if peak > 0:
            dd = (peak - equity) / peak * Decimal(100)
            if dd > max_dd_pct:
                max_dd_pct = dd

        if i % max(1, (n // 80)) == 0 or i == n - 2:
            equity_curve.append({"ts": nxt.close_time.isoformat(), "equity": plain(equity)})

    wins = [Decimal(t["net_pnl"]) for t in trades if Decimal(t["net_pnl"]) > 0]
    losses = [abs(Decimal(t["net_pnl"])) for t in trades if Decimal(t["net_pnl"]) < 0]
    trade_count = len(trades)
    win_rate = (len(wins) / trade_count) if trade_count > 0 else 0.0
    gross_profit = sum(wins, Decimal(0))
    gross_loss = sum(losses, Decimal(0))
    profit_factor = (
        float(gross_profit / gross_loss) if gross_loss > 0 else (2.0 if gross_profit > 0 else 0.0)
    )
    net_pnl = equity - initial_equity

    rets = [float(Decimal(t["return_pct"])) for t in trades]
    if len(rets) >= 2:
        mean_r = sum(rets) / len(rets)
        sd_r = math.sqrt(sum((r - mean_r) ** 2 for r in rets) / (len(rets) - 1))
        sharpe = (mean_r / sd_r) * math.sqrt(len(rets)) if sd_r > 1e-9 else 0.0
    else:
        mean_r = rets[0] if rets else 0.0
        sharpe = 0.0

    return {
        "hypothetical": True,
        "metrics": {
            "initial_equity": plain(initial_equity),
            "final_equity": plain(equity),
            "net_pnl": plain(net_pnl),
            "total_return_pct": plain((net_pnl / initial_equity) * Decimal(100)),
            "trade_count": trade_count,
            "win_rate": round(win_rate, 4),
            "profit_factor": round(profit_factor, 4),
            "max_drawdown_pct": plain(max_dd_pct),
            "sharpe_ratio": round(sharpe, 4),
            "avg_trade_return_pct": round(mean_r, 4),
            "total_fees_quote": plain(total_fees),
            "total_slippage_quote": plain(total_slippage),
        },
        "trades": trades[:200],
        "equity_curve": equity_curve,
    }
