# Model Registry & Deployment Center Guide

## 1. Immutable Model Registry Lifecycle

Every registered model version (`StudioRegisteredModel`) follows an explicit lifecycle state machine:

```
Draft → Training → Evaluated → Registered → Approved → Deployed → Archived
```

- **Immutability**: Upon registration (`POST /api/studio/models/register`), the platform verifies the on-disk JSON artifact SHA-256 and computes `immutable_hash` across `(user_id, name, version, model_type, dataset_sha, feature_hash, artifact_sha256, code_version)`. Version numbers increment monotonically per `(user_id, name)` and cannot be overwritten.
- **Approval Governance**: Transitioning `Registered → Approved` (`POST /api/studio/models/{id}/lifecycle`) re-verifies artifact SHA-256 integrity, enforces validation quality thresholds (`val_roc_auc >= 0.50` for classifiers), stamps `approved_by_user_id` and `approved_at`, and appends an immutable `AuditLog` entry.

---

## 2. 7-Gate Pre-Deployment Validation

Before any deployment starts (`POST /api/studio/deployments/precheck` and `POST /api/studio/deployments`), all 7 checks must pass:

1. **`artifact_integrity`**: Pure-JSON model artifact exists on disk and matches `artifact_sha256`.
2. **`model_lifecycle_ready` / `model_approval_gate`**: `Registered+` required for Paper/Sandbox; `Approved` strictly required for Live.
3. **`instrument_compatible`**: Target symbol is active in `InstrumentRegistry` and listed in `model.supported_instruments`.
4. **`strategy_validated`**: Built-in strategy is compatible with the instrument, or custom Studio strategy is in `validated` / `tested` status.
5. **`risk_controls_valid`**: Positive capital allocation and bounded `stop_loss_pct`, `take_profit_pct`, `max_daily_loss_quote`, and `max_drawdown_pct`.
6. **`exchange_account_active`**: Connected `ACTIVE` non-custodial exchange account bound for `Sandbox` and `Live` modes.
7. **Live Safety Hard Gates** (`Live` mode only):
   - `SCALPER_LIVE_TRADING_ENABLED=true` (disabled by default across all environments).
   - Symbol listed in `SCALPER_LIVE_APPROVED_SYMBOLS` (only independently validated instruments).
   - `acknowledge_loss_risk=true` and exact confirmation phrase `I ACCEPT LIVE TRADING RISK`.

---

## 3. Lifecycle Controls & Atomic Model Rollback

- **Pause / Stop / Restart**: `POST /api/studio/deployments/{id}/control` updates both the Studio deployment state and the underlying execution `Bot`.
- **One-Click Rollback**: `POST /api/studio/deployments/{id}/rollback` verifies the prior model version's SHA-256 artifact (and `Approved` status for Live deployments), creates a new immutable `BotConfig` revision pointing to the rollback model version, records `previous_registered_model_id`, and preserves all independent `RiskEngine` limits unchanged.
