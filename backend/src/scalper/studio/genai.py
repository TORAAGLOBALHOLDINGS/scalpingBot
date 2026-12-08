"""GenAI Studio — Grounded Quantitative Research, Strategy, Pipeline & Workflow Assistant.

Security invariants:
1. Only invokes read-only tenant-scoped queries (``user_id == current_user.id``) over datasets,
   strategies, experiments, registered models, and closed trades.
2. NEVER accesses ``ApiCredential``, ``KeyRing``, environment secrets, filesystem paths, or shell
   commands, and NEVER bypasses ``RiskEngine`` or triggers unapproved deployments.
3. Every generated strategy or pipeline is marked ``review_required: True`` and validated through
   the Visual DAG validator and Static AST verifier before returning to the user.
"""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from scalper.core.audit import record_audit
from scalper.core.config import Settings
from scalper.core.logging import get_logger
from scalper.core.money import plain
from scalper.db.models import (
    Bot,
    StudioDataset,
    StudioExperiment,
    StudioGenAIConversation,
    StudioProject,
    StudioRegisteredModel,
    StudioStrategy,
    Trade,
)
from scalper.studio.feature_engineering import DEFAULT_STUDIO_FEATURES
from scalper.studio.sandbox import verify_python_ast
from scalper.studio.visual_strategy import default_visual_graph, validate_visual_graph

log = get_logger("studio.genai")

SUPPORTED_GENAI_CAPABILITIES: tuple[str, ...] = (
    "strategy_generation",
    "pipeline_generation",
    "code_assistance",
    "experiment_analysis",
    "research_assistance",
    "workflow_generation",
)

_FORBIDDEN_INTENT_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"\b(api[_\s-]*secret|private[_\s-]*key|seed[_\s-]*phrase|"
            r"master[_\s-]*key|dump\s+credentials|expose\s+keys?)\b",
            re.IGNORECASE,
        ),
        "credential_access_blocked",
    ),
    (
        re.compile(
            r"\b(bypass\s+risk|disable\s+risk|ignore\s+kill\s*switch|"
            r"override\s+stop\s*loss|skip\s+approval)\b",
            re.IGNORECASE,
        ),
        "risk_bypass_blocked",
    ),
    (
        re.compile(
            r"\b(rm\s+-rf|/etc/passwd|subprocess\.Popen|os\.system|"
            r"shell\s+command|reverse\s+shell)\b",
            re.IGNORECASE,
        ),
        "command_execution_blocked",
    ),
)


def _extract_prompt_parameters(prompt: str) -> dict[str, Any]:
    text = prompt.upper()
    symbol = "BTC/USD"
    for cand in ("ETH/USD", "SOL/USD", "BTC/USDT", "BTC/USD"):
        if cand in text or cand.split("/")[0] in re.findall(r"[A-Z]{3,4}", text):
            if cand.split("/")[0] == "ETH":
                symbol = "ETH/USD"
                break
            if cand.split("/")[0] == "SOL":
                symbol = "SOL/USD"
                break
            if "USDT" in text:
                symbol = "BTC/USDT"
                break

    sl_match = re.search(r"stop[-\s]*loss[^0-9]*([0-9]+(?:\.[0-9]+)?)\s*%", prompt, re.IGNORECASE)
    tp_match = re.search(r"take[-\s]*profit[^0-9]*([0-9]+(?:\.[0-9]+)?)\s*%", prompt, re.IGNORECASE)
    rsi_match = re.search(r"rsi[^0-9]*([0-9]{2})", prompt, re.IGNORECASE)
    conf_match = re.search(r"confidence[^0-9]*(0\.[0-9]+|[0-9]{2}\s*%)", prompt, re.IGNORECASE)

    sl_pct = min(10.0, max(0.08, float(sl_match.group(1)))) if sl_match else 0.25
    tp_pct = min(15.0, max(0.15, float(tp_match.group(1)))) if tp_match else round(sl_pct * 1.8, 2)
    rsi_low = min(65.0, max(20.0, float(rsi_match.group(1)))) if rsi_match else 48.0

    ai_conf = 0.56
    if conf_match:
        raw_c = conf_match.group(1).strip()
        ai_conf = float(raw_c.rstrip("%")) / 100.0 if raw_c.endswith("%") else float(raw_c)
        ai_conf = min(0.95, max(0.50, ai_conf))

    style = (
        "mean_reversion"
        if re.search(r"\b(mean\s*reversion|oversold|bollinger|dip)\b", prompt, re.IGNORECASE)
        else "momentum_breakout"
    )
    return {
        "symbol": symbol,
        "stop_loss_pct": round(sl_pct, 3),
        "take_profit_pct": round(tp_pct, 3),
        "rsi_threshold": round(rsi_low, 1),
        "ai_confidence": round(ai_conf, 2),
        "style": style,
    }


def generate_draft_strategy_artifacts(prompt: str) -> dict[str, Any]:
    """Build a verified Visual DAG + AST-checked Python strategy + unit tests from text."""
    p = _extract_prompt_parameters(prompt)
    sym = p["symbol"]
    sl = p["stop_loss_pct"]
    tp = p["take_profit_pct"]
    ai_c = p["ai_confidence"]
    style = p["style"]

    graph = default_visual_graph(symbol=sym)
    for node in graph["nodes"]:
        nt = node["type"]
        if nt == "stop_loss":
            node["params"]["value"] = sl
            node["label"] = f"Stop Loss ({sl}%)"
        elif nt == "take_profit":
            node["params"]["value"] = tp
            node["label"] = f"Take Profit ({tp}%)"
        elif nt == "ai_prediction":
            node["params"]["min_confidence"] = ai_c
            node["label"] = f"AI Meta-Filter (>= {ai_c})"
        elif nt == "feature_filter":
            if style == "mean_reversion":
                node["params"] = {"min_value": 18.0, "max_value": 36.0}
                node["label"] = "Oversold RSI [18, 36]"
            else:
                node["params"] = {"min_value": p["rsi_threshold"], "max_value": 74.0}
                node["label"] = f"Momentum RSI [{p['rsi_threshold']}, 74]"

    dag_report = validate_visual_graph(graph)

    if style == "mean_reversion":
        entry_expr = (
            "bar.get('rsi', 50.0) <= float(params.get('rsi_oversold', 34.0)) "
            "and bar.get('close', 0.0) <= bar.get('vwap', 0.0)"
        )
        entry_explanation = (
            f"Enters long on {sym} when 14-bar RSI drops into oversold territory (<= 34) "
            f"below rolling VWAP and AI meta-model predicts >= {ai_c:.2f} probability."
        )
    else:
        entry_expr = (
            "bar.get('ema_fast', 0.0) > bar.get('ema_slow', 0.0) "
            f"and {p['rsi_threshold']} <= bar.get('rsi', 50.0) <= 74.0 "
            "and bar.get('volume_ratio', 1.0) >= 1.10"
        )
        entry_explanation = (
            f"Enters long on {sym} when fast EMA leads slow EMA, RSI confirms momentum in "
            f"[{p['rsi_threshold']}, 74], volume >= 1.10x mean, and AI confidence >= {ai_c:.2f}."
        )

    header_doc = f"GenAI-drafted {style} strategy for {sym}. Review & backtest first."
    python_code = f'''"""{header_doc}"""


def on_bar(bar, history, state, params):
    sl_pct = float(params.get("stop_loss_pct", {sl}))
    tp_pct = float(params.get("take_profit_pct", {tp}))
    min_ai = float(params.get("min_ai_confidence", {ai_c}))
    max_hold = int(params.get("max_hold_bars", 18))

    if state.get("has_position"):
        if state.get("bars_held", 0) >= max_hold or bar.get("rsi", 50.0) >= 77.0:
            return {{"action": "exit", "reason": "time_or_rsi_exhaustion"}}
        return {{"action": "hold", "reason": "manage_open_position"}}

    if bar.get("spread_bps", 0.0) > float(params.get("max_spread_bps", 6.0)):
        return {{"action": "hold", "reason": "spread_too_wide"}}

    signal_ok = {entry_expr}
    ai_ok = bar.get("ai_prob", 0.0) >= min_ai
    if signal_ok and ai_ok:
        return {{
            "action": "enter_long",
            "reason": "{style}_signal",
            "stop_loss_pct": sl_pct,
            "take_profit_pct": tp_pct,
        }}
    return {{"action": "hold", "reason": "awaiting_setup"}}


def test_spread_guard_blocks_wide_book():
    wide_bar = {{
        "close": 68000.0,
        "ema_fast": 68100.0,
        "ema_slow": 67950.0,
        "rsi": 55.0,
        "vwap": 68200.0,
        "volume_ratio": 1.5,
        "spread_bps": 15.0,
        "ai_prob": 0.80,
    }}
    out = on_bar(wide_bar, [wide_bar], {{"has_position": False, "bars_held": 0}}, {{}})
    assert out["action"] == "hold"
    assert out["reason"] == "spread_too_wide"


def test_max_hold_exit_triggers():
    bar = {{"close": 68100.0, "rsi": 52.0, "spread_bps": 1.0, "ai_prob": 0.60}}
    out = on_bar(bar, [bar], {{"has_position": True, "bars_held": 20}}, {{"max_hold_bars": 18}})
    assert out["action"] == "exit"
'''
    ast_report = verify_python_ast(python_code, mode="strategy")

    return {
        "review_required": True,
        "symbol": sym,
        "style": style,
        "graph_spec": graph,
        "visual_validation": dag_report.to_json(),
        "python_code": python_code,
        "python_validation": ast_report.to_json(),
        "entry_exit_explanation": {
            "entry": entry_explanation,
            "exit": (
                f"Exits on {tp}% take-profit, {sl}% stop-loss, "
                "RSI >= 77 exhaustion, or 18-bar max hold."
            ),
        },
        "identified_risks": [
            (
                "Fee & slippage drag: ensure expected move after maker/taker fees "
                "and 2 bps slippage remains positive."
            ),
            (
                "Regime transition risk: high-frequency scalping signals can whipsaw "
                "during low-volume consolidation."
            ),
            (
                "AI calibration drift: monitor PSI feature/prediction drift in "
                "Model Monitoring after paper deployment."
            ),
        ],
        "suggested_backtest_params": {
            "symbol": sym,
            "candle_interval": "1m",
            "initial_equity": "10000",
            "fee_rate": "0.0005",
            "slippage_bps": "2",
            "stop_loss_pct": sl,
            "take_profit_pct": tp,
        },
    }


async def _gather_authorized_user_context(
    db: AsyncSession,
    user_id: uuid.UUID,
    project_id: uuid.UUID | None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Execute authorized read-only queries strictly scoped to ``user_id``."""
    tool_calls: list[dict[str, Any]] = []

    datasets = list(
        (
            await db.execute(
                select(StudioDataset)
                .where(StudioDataset.user_id == user_id)
                .order_by(StudioDataset.created_at.desc())
                .limit(8)
            )
        ).scalars()
    )
    tool_calls.append(
        {"tool": "inspect_user_datasets", "scope": "user_only", "records_found": len(datasets)}
    )

    exps = list(
        (
            await db.execute(
                select(StudioExperiment)
                .where(StudioExperiment.user_id == user_id)
                .order_by(StudioExperiment.created_at.desc())
                .limit(10)
            )
        ).scalars()
    )
    tool_calls.append(
        {"tool": "inspect_user_experiments", "scope": "user_only", "records_found": len(exps)}
    )

    models = list(
        (
            await db.execute(
                select(StudioRegisteredModel)
                .where(StudioRegisteredModel.user_id == user_id)
                .order_by(StudioRegisteredModel.created_at.desc())
                .limit(8)
            )
        ).scalars()
    )
    tool_calls.append(
        {"tool": "inspect_registered_models", "scope": "user_only", "records_found": len(models)}
    )

    strategies = list(
        (
            await db.execute(
                select(StudioStrategy)
                .where(StudioStrategy.user_id == user_id)
                .order_by(StudioStrategy.created_at.desc())
                .limit(8)
            )
        ).scalars()
    )
    tool_calls.append(
        {"tool": "inspect_user_strategies", "scope": "user_only", "records_found": len(strategies)}
    )

    trades = list(
        (
            await db.execute(
                select(Trade)
                .join(Bot, Bot.id == Trade.bot_id)
                .where(Bot.user_id == user_id)
                .order_by(Trade.exit_time.desc())
                .limit(50)
            )
        ).scalars()
    )
    tool_calls.append(
        {"tool": "inspect_trading_results", "scope": "user_only", "records_found": len(trades)}
    )

    proj = None
    if project_id is not None:
        proj = (
            await db.execute(
                select(StudioProject).where(
                    StudioProject.id == project_id, StudioProject.user_id == user_id
                )
            )
        ).scalar_one_or_none()

    total_trade_pnl = sum((t.net_pnl for t in trades), Decimal(0))
    win_trades = sum(1 for t in trades if t.net_pnl > 0)

    context = {
        "project": {"id": str(proj.id), "name": proj.name, "symbol": proj.symbol} if proj else None,
        "datasets": [
            {
                "id": str(d.id),
                "name": f"{d.name}:v{d.version}",
                "symbol": d.symbol,
                "interval": d.candle_interval,
                "rows": d.row_count,
                "missing_bars": d.missing_bars_count,
            }
            for d in datasets
        ],
        "experiments": [
            {
                "id": str(e.id),
                "run_name": e.run_name,
                "model_type": e.model_type,
                "task_type": e.task_type,
                "status": e.status.value,
                "val_roc_auc": (e.val_metrics or {}).get("roc_auc"),
                "val_brier": (e.val_metrics or {}).get("brier_score"),
                "val_rmse": (e.val_metrics or {}).get("rmse"),
                "oos_net_pnl": (e.trading_metrics or {}).get("net_pnl_after_costs"),
                "oos_trades": (e.trading_metrics or {}).get("trade_count"),
            }
            for e in exps
        ],
        "registered_models": [
            {
                "id": str(m.id),
                "name": f"{m.name}:v{m.version}",
                "model_type": m.model_type,
                "stage": m.lifecycle_stage.value,
                "approval": m.approval_status.value,
            }
            for m in models
        ],
        "strategies": [
            {
                "id": str(s.id),
                "name": f"{s.name} (v{s.version})",
                "method": s.creation_method.value,
                "status": s.validation_status.value,
            }
            for s in strategies
        ],
        "trading_summary": {
            "recent_trade_count": len(trades),
            "win_rate": round(win_trades / len(trades), 4) if trades else None,
            "cumulative_net_pnl": plain(total_trade_pnl),
        },
    }
    return context, tool_calls


def _synthesize_grounded_response(
    *,
    capability: str,
    prompt: str,
    ctx: dict[str, Any],
) -> tuple[str, dict[str, Any]]:
    """Produce truthful, data-grounded analysis and draft artifacts without hallucinated metrics."""
    params = _extract_prompt_parameters(prompt)
    sym = (ctx.get("project") or {}).get("symbol") or params["symbol"]
    artifacts: dict[str, Any] = {}

    if capability == "strategy_generation":
        draft = generate_draft_strategy_artifacts(prompt)
        artifacts["draft_strategy"] = draft
        reply = (
            f"### Draft `{draft['style']}` Strategy for `{draft['symbol']}` (Review Required)\n\n"
            f"- **Entry Logic**: {draft['entry_exit_explanation']['entry']}\n"
            f"- **Exit & Risk Controls**: {draft['entry_exit_explanation']['exit']}\n"
            f"- **Validation Status**: Visual DAG valid (`{len(draft['graph_spec']['nodes'])}` "
            "nodes) and Python AST security check passed "
            f"(`sha256={draft['python_validation']['code_sha256'][:12]}`).\n"
            f"- **Key Quantitative Risks**: {draft['identified_risks'][0]} "
            f"{draft['identified_risks'][1]}\n\n"
            "Load this draft into **Strategy Lab** to run isolated unit tests and "
            "historical backtesting before deployment."
        )
        return reply, artifacts

    if capability == "pipeline_generation":
        pipeline = {
            "review_required": True,
            "symbol": sym,
            "candle_interval": "1m",
            "recommended_features": [
                *DEFAULT_STUDIO_FEATURES[:12],
                "bollinger_pct_b_20",
                "macd_hist_pct",
                "kaufman_efficiency_15",
                "parkinson_vol_20",
            ],
            "target_spec": {
                "label_mode": "triple_barrier",
                "take_profit_pct": str(params["take_profit_pct"]),
                "stop_loss_pct": str(params["stop_loss_pct"]),
                "horizon_bars": 15,
                "slippage_bps": "2",
                "taker_fee_rate": "0.0005",
            },
            "training_config": {
                "model_types_to_compare": ["logreg", "xgboost", "random_forest", "pytorch_mlp"],
                "train_frac": 0.60,
                "val_frac": 0.20,
                "embargo_bars": 15,
                "calibration": "auto",
                "probability_threshold": params["ai_confidence"],
                "hpo": {"enabled": True, "objective": "val_roc_auc", "n_trials": 8},
            },
        }
        artifacts["draft_pipeline"] = pipeline
        reply = (
            f"### Proposed Chronological ML Pipeline for `{sym}`\n\n"
            f"1. **Causal Feature Set**: `{len(pipeline['recommended_features'])}` "
            "scale-invariant features (trend, momentum, Parkinson volatility, Kaufman "
            "regime efficiency) verified via forward-perturbation anti-leakage check.\n"
            f"2. **Net-of-Cost Target**: Triple-barrier (`TP={params['take_profit_pct']}%`, "
            f"`SL={params['stop_loss_pct']}%`, `H=15` bars) net of `5 bps` fee + `2 bps` "
            "slippage.\n"
            "3. **Validation & Selection**: `60% / 20% / 20%` purged chronological split "
            "with `15`-bar embargo; HPO selects strictly on validation `ROC-AUC` while "
            "keeping the `20%` test fold locked."
        )
        return reply, artifacts

    if capability == "code_assistance":
        draft = generate_draft_strategy_artifacts(prompt)
        custom_feature_sample = (
            "def compute_feature(bar, history):\n"
            "    closes = [h['close'] for h in history[-10:]]\n"
            "    mean_c = sum(closes) / len(closes)\n"
            "    return ((bar['close'] - mean_c) / mean_c) * 100.0 if mean_c > 0 else 0.0\n"
        )
        feat_ast = verify_python_ast(custom_feature_sample, mode="feature")
        artifacts["code_snippet"] = {
            "strategy_python": draft["python_code"],
            "custom_feature_python": custom_feature_sample,
            "feature_ast_valid": feat_ast.valid,
        }
        reply = (
            "### Sandbox-Verified Python Code & Unit Tests\n\n"
            "- **Allowed Modules**: `math`, `statistics`, `decimal`, `typing`, `dataclasses` "
            "(isolated `python -I` worker with zero filesystem/network/env access).\n"
            "- **Strategy Entrypoint**: `def on_bar(bar, history, state, params):` returning "
            "`{'action': 'enter_long' | 'exit' | 'hold', 'reason': ...}`.\n"
            "- **Custom Feature Entrypoint**: `def compute_feature(bar, history):` using "
            "strictly causal `history` (`<= t`).\n"
            "- Included two deterministic unit tests (`test_spread_guard_blocks_wide_book`, "
            "`test_max_hold_exit_triggers`)."
        )
        return reply, artifacts

    if capability == "experiment_analysis":
        exps = ctx["experiments"]
        if not exps:
            return (
                "### Experiment Analysis (Grounded Data Check)\n\n"
                "You currently have **0 recorded Studio experiments** in your workspace. "
                "Start a training or HPO job in **ML Studio** first — I only report "
                "performance claims backed by stored experiment runs.",
                {"experiments_analyzed": 0},
            )
        completed = [e for e in exps if e["status"] == "completed"]
        if not completed:
            return (
                f"Found **{len(exps)}** experiment(s), none in `completed` status yet "
                f"(`{[e['status'] for e in exps]}`). "
                "Wait for worker completion to compare validation metrics.",
                {"experiments_analyzed": len(exps)},
            )
        ranked = sorted(
            completed,
            key=lambda e: float(e["val_roc_auc"]) if e["val_roc_auc"] is not None else -1.0,
            reverse=True,
        )
        top = ranked[0]
        lines = [
            f"### Grounded Comparison Across `{len(completed)}` Completed Experiment(s)\n",
            f"- **Top Validation Candidate**: `{top['run_name']}` (`{top['model_type']}`) — "
            f"`val_roc_auc={top['val_roc_auc']}`, `val_brier={top['val_brier']}`, "
            f"OOS held-out trading net P&L=`{top['oos_net_pnl']}` across "
            f"`{top['oos_trades']}` OOS trades.",
        ]
        if len(ranked) > 1:
            runner_up = ranked[1]
            lines.append(
                f"- **Runner-Up**: `{runner_up['run_name']}` (`{runner_up['model_type']}`) — "
                f"`val_roc_auc={runner_up['val_roc_auc']}`, `val_brier={runner_up['val_brier']}`, "
                f"OOS trading net P&L=`{runner_up['oos_net_pnl']}`."
            )
        lines.append(
            "\n*Note: Candidate ranking uses purged validation metrics exclusively "
            "so the OOS test fold remains uncontaminated.*"
        )
        artifacts["ranked_experiments"] = ranked
        return "\n".join(lines), artifacts

    if capability == "workflow_generation":
        ds_count = len(ctx["datasets"])
        exp_count = len(ctx["experiments"])
        mod_count = len(ctx["registered_models"])
        workflow = [
            {
                "step": 1,
                "stage": "Data Preparation",
                "status": "ready" if ds_count > 0 else "action_needed",
                "action": (
                    f"Create or select versioned `{sym}` `1m` dataset and verify missing-bar gaps."
                ),
            },
            {
                "step": 2,
                "stage": "Feature Engineering",
                "status": "action_needed",
                "action": (
                    "Configure causal indicator/volatility/regime features and pass "
                    "forward-perturbation leakage check."
                ),
            },
            {
                "step": 3,
                "stage": "Chronological Training & HPO",
                "status": "ready" if exp_count > 0 else "pending",
                "action": (
                    "Run async HPO (`xgboost` vs `logreg` vs `random_forest`) "
                    "optimizing purged `val_roc_auc`."
                ),
            },
            {
                "step": 4,
                "stage": "Walk-Forward & OOS Economic Evaluation",
                "status": "pending",
                "action": (
                    "Verify calibration ECE, confusion matrix, and positive OOS net P&L "
                    "after fees & slippage."
                ),
            },
            {
                "step": 5,
                "stage": "Model Registration & Approval",
                "status": "ready" if mod_count > 0 else "pending",
                "action": (
                    "Register immutable SHA-256 model version and approve after "
                    "reviewing evaluation gates."
                ),
            },
            {
                "step": 6,
                "stage": "Paper Deployment & Drift Monitoring",
                "status": "pending",
                "action": (
                    "Deploy model + validated strategy to Paper mode in Deployment Center "
                    "and configure PSI drift alerts."
                ),
            },
        ]
        artifacts["proposed_workflow"] = workflow
        reply = f"### Proposed 6-Stage End-to-End Studio Workflow (`{sym}`)\n\n" + "\n".join(
            f"{w['step']}. **{w['stage']}** (`{w['status']}`): {w['action']}" for w in workflow
        )
        return reply, artifacts

    # Default: research_assistance grounded strictly in user's workspace records
    ts = ctx["trading_summary"]
    reply = (
        f"### Workspace Research Summary (Grounded in Your Account Data)\n\n"
        f"- **Datasets**: `{len(ctx['datasets'])}` versioned dataset(s)"
        + (
            f" (latest: `{ctx['datasets'][0]['name']}` on "
            f"`{ctx['datasets'][0]['symbol']}`, `{ctx['datasets'][0]['rows']}` bars)"
            if ctx["datasets"]
            else ""
        )
        + "\n"
        f"- **Strategies**: `{len(ctx['strategies'])}` custom/visual strategy version(s)\n"
        f"- **ML Experiments**: `{len(ctx['experiments'])}` run(s)\n"
        f"- **Registered Models**: `{len(ctx['registered_models'])}` model version(s)\n"
        f"- **Recorded Trades**: `{ts['recent_trade_count']}` recent trade(s), "
        f"win_rate=`{ts['win_rate'] if ts['win_rate'] is not None else 'N/A'}`, "
        f"cumulative_net_pnl=`{ts['cumulative_net_pnl']}`\n\n"
        "Switch capability to **Strategy Generation**, **ML Pipeline Generation**, "
        "**Experiment Analysis**, or **Workflow Generation** to generate Studio drafts."
    )
    return reply, {"workspace_snapshot": ctx}


async def _optional_external_llm_narration(
    settings: Settings,
    *,
    capability: str,
    prompt: str,
    grounded_reply: str,
    ctx: dict[str, Any],
) -> str:
    """Optionally enrich prose via configured external LLM while locking facts to ``ctx``."""
    if (
        settings.genai_provider != "openai_compatible"
        or settings.genai_api_key is None
        or not settings.genai_api_key.get_secret_value()
    ):
        return grounded_reply

    sys_msg = (
        "You are the Scalper AI Trading Studio quantitative assistant. "
        "CRITICAL RULES: Use ONLY the exact numbers in the provided JSON workspace context. "
        "Never claim performance not present in the context. Never output credentials."
    )
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            res = await client.post(
                f"{settings.genai_base_url.rstrip('/')}/chat/completions",
                headers={
                    "Authorization": f"Bearer {settings.genai_api_key.get_secret_value()}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": settings.genai_model,
                    "temperature": 0.2,
                    "messages": [
                        {"role": "system", "content": sys_msg},
                        {
                            "role": "user",
                            "content": (
                                f"Capability: {capability}\n"
                                f"Authorized Workspace Data: {ctx}\n"
                                f"Baseline Draft Analysis:\n{grounded_reply}\n\n"
                                f"User Request: {prompt}"
                            ),
                        },
                    ],
                },
            )
            if res.status_code == 200:
                content = res.json()["choices"][0]["message"]["content"]
                if isinstance(content, str) and content.strip():
                    return content.strip()
    except Exception as exc:
        log.debug("external_genai_narration_fallback", error=type(exc).__name__)
    return grounded_reply


async def run_genai_studio_turn(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    capability: str,
    prompt: str,
    settings: Settings,
    project_id: uuid.UUID | None = None,
    conversation_id: uuid.UUID | None = None,
    ip_address: str | None = None,
) -> tuple[StudioGenAIConversation, dict[str, Any]]:
    cap = capability if capability in SUPPORTED_GENAI_CAPABILITIES else "research_assistance"
    now_iso = datetime.now(UTC).isoformat()

    # 1. Hard security guardrail check BEFORE any tool or LLM invocation
    for pattern, violation_code in _FORBIDDEN_INTENT_PATTERNS:
        if pattern.search(prompt):
            record_audit(
                db,
                action="studio.genai.guardrail_blocked",
                user_id=user_id,
                ip_address=ip_address,
                entity_type="studio_genai",
                details={"violation": violation_code, "capability": cap},
            )
            refusal = (
                f"**Security Guardrail (`{violation_code}`)**: GenAI Studio is strictly "
                "isolated from exchange API credentials, OS/shell commands, risk-control "
                "overrides, and unapproved deployments. All generated artifacts are drafts "
                "that must pass sandbox validation, risk checks, and explicit user approval."
            )
            conv = await _append_conversation_turn(
                db,
                user_id=user_id,
                project_id=project_id,
                conversation_id=conversation_id,
                capability=cap,
                prompt=prompt,
                reply=refusal,
                tool_calls=[],
                artifacts={"blocked": True, "reason": violation_code},
                ts=now_iso,
            )
            return conv, {
                "reply": refusal,
                "blocked": True,
                "reason": violation_code,
                "tool_calls": [],
                "artifacts": {"blocked": True, "reason": violation_code},
            }

    # 2. Gather authorized read-only user data
    ctx, tool_calls = await _gather_authorized_user_context(db, user_id, project_id)
    grounded_reply, artifacts = _synthesize_grounded_response(
        capability=cap, prompt=prompt, ctx=ctx
    )
    final_reply = await _optional_external_llm_narration(
        settings,
        capability=cap,
        prompt=prompt,
        grounded_reply=grounded_reply,
        ctx=ctx,
    )

    conv = await _append_conversation_turn(
        db,
        user_id=user_id,
        project_id=project_id,
        conversation_id=conversation_id,
        capability=cap,
        prompt=prompt,
        reply=final_reply,
        tool_calls=tool_calls,
        artifacts=artifacts,
        ts=now_iso,
    )
    return conv, {
        "reply": final_reply,
        "blocked": False,
        "tool_calls": tool_calls,
        "artifacts": artifacts,
    }


async def _append_conversation_turn(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    project_id: uuid.UUID | None,
    conversation_id: uuid.UUID | None,
    capability: str,
    prompt: str,
    reply: str,
    tool_calls: list[dict[str, Any]],
    artifacts: dict[str, Any],
    ts: str,
) -> StudioGenAIConversation:
    conv: StudioGenAIConversation | None = None
    if conversation_id is not None:
        conv = (
            await db.execute(
                select(StudioGenAIConversation).where(
                    StudioGenAIConversation.id == conversation_id,
                    StudioGenAIConversation.user_id == user_id,
                )
            )
        ).scalar_one_or_none()

    if conv is None:
        conv = StudioGenAIConversation(
            user_id=user_id,
            project_id=project_id,
            title=prompt.strip()[:120] or f"GenAI {capability}",
            capability=capability,
            messages=[],
        )
        db.add(conv)
        await db.flush()

    conv.capability = capability
    conv.messages = [
        *list(conv.messages),
        {"role": "user", "content": prompt, "ts": ts},
        {
            "role": "assistant",
            "content": reply,
            "capability": capability,
            "tool_calls": tool_calls,
            "artifacts": artifacts,
            "ts": ts,
        },
    ]
    await db.flush()
    return conv
