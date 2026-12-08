# AI Trading Studio — Platform Architecture

## 1. Overview

The **AI Trading Studio** extends Scalper v0.2.0 into a tenant-isolated quantitative research, machine-learning experimentation, generative AI research, and MLOps platform accessible at `/dashboard/studio` and backed by `/api/studio/*`.

All experimentation, dataset versioning, feature engineering, strategy authoring, training, hyperparameter optimization (HPO), model registration, and deployment management run directly from the UI while keeping **research workloads strictly isolated from live trading execution and exchange API credentials**.

---

## 2. Service & Process Boundaries

```
┌─────────────────────────────────────────────────────────────────────────┐
│ Next.js 15 Workbench UI (/dashboard/studio — Dark & Light Themes)       │
│ Overview · Strategy Lab · Data & Features · ML Studio · Experiments     │
│ GenAI Studio · Model Registry · Deployment Center · Monitoring · Config │
└───────────────────────────────────┬─────────────────────────────────────┘
                                    │ HTTPS + Cookie JWT + X-CSRF-Token
┌───────────────────────────────────▼─────────────────────────────────────┐
│ FastAPI Control Plane (/api/studio/*)                                   │
│ • Strict user_id tenant isolation + append-only AuditLog                │
│ • Visual DAG validator & Static Python AST security verifier            │
│ • 7-gate pre-deployment validator & model lifecycle governance          │
└─────────┬─────────────────────────────────┬─────────────────────────────┘
          │ Redis worker:jobs + Postgres    │ Subprocess stdin/stdout JSON
┌─────────▼─────────────────────────┐ ┌─────▼─────────────────────────────┐
│ Background Worker (scalper.worker)│ │ Isolated Sandbox (python -I)      │
│ • studio_experiment (train / HPO) │ │ • Empty env={} (ZERO secrets)     │
│ • Walk-forward & OOS evaluation   │ │ • RLIMIT_CPU & RLIMIT_FSIZE=0     │
│ • Pure-JSON SHA-256 model bundles │ │ • Custom strategies & transforms  │
└─────────┬─────────────────────────┘ └───────────────────────────────────┘
          │ Immutable SHA-256 JSON artifacts
┌─────────▼───────────────────────────────────────────────────────────────┐
│ Trading Execution Engine (scalper.engine)                               │
│ • Independent RiskEngine & KillSwitch (never disabled by model issues)  │
│ • PaperBotRunner · Sandbox Order Preview · Approval-Gated LiveRunner    │
└─────────────────────────────────────────────────────────────────────────┘
```

---

## 3. Database Models (`scalper/db/models/studio.py`, Migration `0012`)

Every Studio table includes `user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE` and is queried exclusively with `WHERE user_id = :current_user_id`:

1. **`studio_projects`**: Top-level workspace grouping datasets, feature sets, target specifications, experiments, and registered models.
2. **`studio_datasets`**: Immutable versioned (`(user_id, name, version)`) candle snapshots with missing-bar gap reports, completeness metrics, and canonical `content_sha256`.
3. **`studio_feature_sets`**: Versioned causal feature definitions (built-in catalog + isolated custom Python transforms), `feature_hash`, and forward-perturbation `leakage_report`.
4. **`studio_strategies`**: Versioned strategies (`visual`, `python`, `genai`) storing `graph_spec`, `python_code`, `validation_status` (`draft | validated | tested | invalid`), unit test results, and `code_sha256`.
5. **`studio_experiments`**: Asynchronous training and HPO runs tracking `split_spec`, `hyperparams`, `hpo_trials`, `train_metrics`, `val_metrics` (model selection fold), `test_metrics` (locked OOS fold), `trading_metrics` (net-of-cost OOS economics), `walk_forward_report`, `feature_importances`, `artifact_sha256`, `resource_usage`, and `logs`.
6. **`studio_registered_models`**: Immutable model versions governed by `Draft → Training → Evaluated → Registered → Approved → Deployed → Archived`, storing `immutable_hash` over the complete lineage manifest.
7. **`studio_deployments`**: Active/historical bindings of `(registered_model_id, strategy, instrument, exchange, mode)` to an execution `Bot` + `BotConfig`, supporting `previous_registered_model_id` atomic rollback.
8. **`studio_monitoring_alerts`**: Per-deployment PSI feature drift, prediction drift, confidence, latency, and error-rate thresholds plus `auto_suspend_on_breach` policy.
9. **`studio_genai_conversations`**: Grounded GenAI chat sessions recording authorized read-only tool calls and generated draft artifacts.

---

## 4. API Surface (`/api/studio`)

| Method & Path | Purpose |
| --- | --- |
| `GET /api/studio/overview` | Workspace counts, active worker jobs, algorithm & runtime capability matrix |
| `GET/POST /api/studio/projects` | List or create ML research projects |
| `GET /api/studio/datasets/availability` | Inspect stored candle bounds, completeness %, and missing-bar gaps |
| `GET/POST /api/studio/datasets` | List or create immutable SHA-256 versioned datasets |
| `GET /api/studio/datasets/{id}/preview` | Preview dataset OHLCV rows |
| `GET /api/studio/datasets/{id}/export` | Export dataset in `csv` or `jsonl` format |
| `GET/POST /api/studio/features` | List or create zero-leakage verified feature sets |
| `GET /api/studio/features/{id}/inspect` | Compute feature distributions, histograms, and correlation matrix |
| `POST /api/studio/strategies/validate` | Validate visual DAG or run isolated Python AST + unit tests |
| `GET/POST /api/studio/strategies` | List or save versioned Studio strategies |
| `POST /api/studio/strategies/{id}/test` | Re-run isolated sandbox unit tests |
| `POST /api/studio/strategies/{id}/backtest` | Run causal net-of-cost historical backtest on a versioned dataset |
| `GET/POST /api/studio/experiments` | List or dispatch async training / chronological HPO jobs |
| `POST /api/studio/experiments/{id}/cancel` | Cooperatively cancel pending/running experiment job |
| `POST /api/studio/experiments/compare` | Rank and compare multiple runs strictly on validation fold |
| `GET/POST /api/studio/models`, `/models/register` | List or register immutable model versions |
| `POST /api/studio/models/{id}/lifecycle` | Approve or archive registered model versions |
| `GET /api/studio/genai/conversations`, `POST /genai/chat` | Grounded GenAI Studio assistant |
| `POST /api/studio/deployments/precheck`, `GET/POST /deployments` | Run 7-gate precheck or deploy to Paper / Sandbox / Live |
| `POST /api/studio/deployments/{id}/control` | Pause, stop, or restart a deployment |
| `POST /api/studio/deployments/{id}/rollback` | Atomically roll back to prior registered model version |
| `GET /api/studio/monitoring/{id}`, `PUT /monitoring/{id}/alerts` | Compute live PSI drift/latency telemetry or update alert policy |
