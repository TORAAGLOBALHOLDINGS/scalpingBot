# Strategy Development Guide (Strategy Lab)

Strategy Lab (`/dashboard/studio` → **Strategy Lab**) provides three ways to author, validate, test, version, and backtest trading strategies.

---

## 1. Visual Strategy Builder (Node-Graph DAG)

Connect and configure 10 specialized node types:
- **`market_data`**: Instrument & candle interval input stream.
- **`indicator`**: `ema`, `sma`, `rsi`, `atr`, `vwap`, `momentum`, `volume_ratio`, `bollinger_pct_b`.
- **`feature_filter`**: Bounded range gate `[min_value, max_value]` on upstream indicator outputs.
- **`ai_prediction`**: Calibrated ML confidence gate (`ai_prob >= min_confidence`).
- **`entry_condition`**: Boolean `all` (AND) or `any` (OR) combiner + indicator crossover rule.
- **`exit_condition`**: Max holding bars or indicator exhaustion exit rule.
- **`stop_loss`** & **`take_profit`**: Required downside protection and profit target percentages.
- **`position_sizing`**: Percentage-of-capital allocation and max quote notional cap.
- **`risk_control`**: Spread limit (bps), daily loss cap, max daily trades, and post-exit cooldown bars.

### DAG Validation Rules
Before saving or backtesting, `validate_visual_graph` verifies:
1. Presence of `market_data`, `entry_condition`, and `stop_loss` nodes.
2. Valid edge endpoints and absence of self-loops or cycles (Kahn's topological sort).
3. Parameter bounds (`period in [1, 500]`, `min_confidence in [0, 1]`, `capital_pct in (0, 100]`).
4. Valid graphs automatically compile a readable Python strategy preview.

---

## 2. Secure Python Strategy Editor

Advanced users can write deterministic Python strategies conforming to the standard Studio contract:

```python
def on_bar(bar, history, state, params):
    """Evaluate closed bar `bar` using strictly causal `history` (<= current bar).

    Args:
      bar: dict with open, high, low, close, volume, ema_fast, ema_slow, rsi,
           atr, vwap, momentum, volume_ratio, spread_bps, imbalance, ai_prob
      history: trailing causal bars (up to 64 bars ending at `bar`)
      state: {"has_position": bool, "entry_price": float | None, "bars_held": int}
      params: user-configured strategy parameter dictionary

    Returns:
      {"action": "enter_long" | "exit" | "hold", "reason": str,
       "stop_loss_pct": float, "take_profit_pct": float}
    """
    if state.get("has_position") and state.get("bars_held", 0) >= 15:
        return {"action": "exit", "reason": "time_stop"}
    if bar["ema_fast"] > bar["ema_slow"] and bar["ai_prob"] >= 0.58:
        return {
            "action": "enter_long",
            "reason": "trend_plus_ai",
            "stop_loss_pct": 0.25,
            "take_profit_pct": 0.45,
        }
    return {"action": "hold", "reason": "no_setup"}


def test_custom_time_stop():
    bar = {"ema_fast": 101.0, "ema_slow": 100.0, "ai_prob": 0.70}
    out = on_bar(bar, [bar], {"has_position": True, "bars_held": 15}, {})
    assert out["action"] == "exit"
```

Click **Validate & Run Unit Tests** to run:
- Static AST security verification.
- Built-in 25-bar causal schema & determinism contract assertions.
- Every `def test_*():` function defined in your file inside an isolated `python -I` subprocess worker.

---

## 3. AI Strategy Builder

Enter a natural-language prompt describing your target market, entry setup, and risk bounds. The assistant generates both a validated Visual DAG and AST-checked Python code with unit tests, explains entry/exit mechanics and fee/regime risks, and loads the draft into the editor for review and historical backtesting.
