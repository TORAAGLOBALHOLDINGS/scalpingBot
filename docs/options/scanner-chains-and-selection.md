# Market Scanner, Options Chains & 6-Factor Contract Selection

Domain 2 provides a dedicated intraday underlying scanner, a two-sided Greek-enriched options chain explorer, and an empirically calibrated **6-Factor Anti-Lottery Contract Selection Engine**.

---

## 1. Intraday Options Market Scanner (`scalper.options.services.market_and_risk`)

Accessible at **`/dashboard/options/scanner`** (`GET /api/options/scanner`):

- **Configurable Watchlist**: Ships with `IWM`, `SPY`, `QQQ` plus affordable liquid underlyings (`F`, `SOFI`, `XLF`, `SLV`) suited to small cash accounts, editable up to 30 underlyings (`PUT /api/options/watchlist`).
- **Real-Time Metrics Computed per Underlying**:
  - Spot / mark price & daily percentage change
  - Session `VWAP`, `9 EMA`, `20 EMA`, and `14 ATR`
  - Relative Volume (`RVOL` vs. trailing 20-bar mean)
  - Intraday Support & Resistance levels and confirmed Breakout / Breakdown flags
  - Directional Trend (`bullish`, `bearish`, `neutral`), Trend Strength (`0–100`), and Market Regime (`trending_up`, `trending_down`, `high_volatility_expansion`, `range_bound`)
- **Durable 5-Minute RTH Bar Archival (`options_underlying_bars`)**:
  - Every closed 5m underlying OHLCV + traded volume + VWAP bar is durably archived into TimescaleDB (`0018_options_underlying_bars`, 90-day retention) so walk-forward strategy backtests and pure-RTH ML retrains survive container restarts with full volume fidelity.

---

## 2. Interactive Options Chain Explorer (`/dashboard/options/chain`)

- **Sub-Second Streaming & Hypertable Persistence**:
  - `PersistentDxlinkStreamer` maintains a rotating multi-symbol ATM/near-ATM subscription window (up to 640 concurrent option legs) publishing into Redis (`options:md:quote:{occ_symbol}`) and archiving snapshots to `options_market_quotes`.
- **Displayed Contract Fields**:
  - Canonical 21-char OSI `occ_symbol` (e.g., `SOFI  270108P00013000`), Right (`CALL` / `PUT`), Expiration Date, `DTE`, and Strike
  - Two-sided `Bid`, `Ask`, `Mid`, `Spread ($)` and `Spread (% of Mid)` — with `Last` clearly marked reference-only
  - `Volume`, `Open Interest`, `Implied Volatility (IV)`, and Greeks (`Delta`, `Gamma`, `Theta`, `Vega`)
  - `Intrinsic Value`, `Extrinsic Value`, and `Break-Even Price` (`Strike + Ask` for Calls; `Strike - Ask` for Puts)
  - Quote age (seconds), affordability status against settled cash, and exact per-contract risk-filter pass/rejection reasons

---

## 3. 6-Factor Contract Selection Engine (`scalper.options.selection.selector`)

Selecting cheap out-of-the-money options purely by low dollar price destroys small accounts via wide bid-ask spreads, steep theta decay, and `10–25%+` round-trip commission drag. Scalper enforces a **two-phase selection pipeline**:

### Phase 1 — Hard Eligibility & Risk Pre-Filter
Before any contract receives a score, the selector **hard-rejects** contracts failing any account rule:

- Missing or stale two-sided quote (`bid <= 0`, `ask <= 0`, `ask < bid`, or `age > max_quote_age_seconds`)
- Spread `% of mid > max_spread_pct`
- `DTE < min_dte` or `DTE > max_dte`, or `DTE == 0` when `allow_0dte == false` (default: `14–30 DTE`, `0DTE` disabled)
- Contract debit (`ask * 100`) `> max_premium_per_trade`, `> settled_cash`, or planned stop + round-trip fees `> max_loss_per_trade`
- Below minimum liquidity floors (`volume` and `open_interest`)

### Phase 2 — Configurable 6-Factor Anti-Lottery Scoring Model

Eligible contracts are ranked on a `[0, 100]` composite score across six normalized (`[0, 1]`) sub-scores whose weights must sum to `100%`:

\[
S_{\text{total}} = 100 \times \sum_{k=1}^{6} w_k \cdot s_k
\]

| Component | Default Weight | Scoring Mechanics & Anti-Lottery Protection |
|---|---|---|
| **1. Liquidity (`liquidity`)** | **`20%`** | Log-scaled blend of intraday `volume` and `open_interest` rewarding deep queue depth |
| **2. Bid/Ask Spread (`spread`)** | **`20%`** | Linearly/convexly rewards tight spreads (`1 - spread_pct / max_spread_pct`) to minimize immediate entry/exit slippage |
| **3. Strategy Alignment (`strategy_alignment`)** | **`20%`** | Combines upstream strategy signal quality, directional right match, and DTE sweet-spot proximity (`14–30 DTE` buffers intraday theta bleed) |
| **4. Delta Suitability (`delta_suitability`)** | **`15%`** | Bell-curve centered on ATM / slightly ITM (`|\Delta| \approx 0.50\text{–}0.55`); **heavily penalizes deep-OTM lottery tickets (`|\Delta| < 0.25`)** |
| **5. Affordability & Fee-Drag (`affordability`)** | **`15%`** | Peaks inside `[preferred_premium_min, preferred_premium_max]` (not at `$0.01`!) and applies an explicit **fee-drag penalty multiplier** whenever `(open_fees + close_fees) / debit > 8%` |
| **6. IV & Theta Suitability (`iv_suitability`)** | **`10%`** | Penalizes extreme IV crush candidates and excessive daily `|theta| / ask` decay ratios |

---

## 4. Empirical Walk-Forward Weight Calibrator

Accessible on **`/dashboard/options/selection`** (`POST /api/options/selection/weights/calibrate`):

- Evaluates candidate weight vectors across archived historical multi-strike `options_market_quotes` snapshots using a **chronological 70% Train / 30% Out-of-Sample split** optimizing post-spread, post-fee forward contract return quality.
- Enforces structural anti-lottery guardrails (`delta_suitability >= 10%`, `affordability <= 25%`) so optimization can never degenerate into penny-option selection.
- Stamps `empirically_validated = true`, sample counts, and OOS metrics onto the profile. Any manual weight edit (`PUT /api/options/selection/weights`) automatically resets `empirically_validated = false` until re-calibrated.
