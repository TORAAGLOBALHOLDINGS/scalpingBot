# Security, Tenant Isolation & Code Execution Architecture

## 1. Strict Per-User Tenant Isolation

Every Studio resource (`studio_projects`, `studio_datasets`, `studio_feature_sets`, `studio_strategies`, `studio_experiments`, `studio_registered_models`, `studio_deployments`, `studio_monitoring_alerts`, `studio_genai_conversations`) is bound to `user_id` (`ON DELETE CASCADE`) and filtered by `current_user.id` on every read and mutation endpoint. Cross-tenant IDs return `404` without leaking existence metadata.

When a user executes GDPR account deletion (`DELETE /api/users/me`), exchange API credentials are crypto-shredded first and all owned trading and Studio entities are purged in topological order.

---

## 2. Two-Stage Isolated Python Execution (`scalper/studio/sandbox.py`)

User-authored and GenAI-drafted Python strategies and feature transforms are treated as untrusted code:

1. **Never Executed In-Process**: The FastAPI API process and live trading `engine` never call `exec`/`eval` on user code.
2. **Stage 1 — Static AST Security Gate (`verify_python_ast`)**:
   - Parses source via `ast.parse` (max `32 KiB`).
   - Rejects all `import` / `from ... import` statements outside `{math, statistics, decimal, typing, dataclasses}`.
   - Rejects all dunder attribute lookups (`__globals__`, `__builtins__`, `__subclasses__`, `__import__`, `__code__`, `__class__`, `__dict__`).
   - Rejects `eval`, `exec`, `compile`, `open`, `input`, `getattr`, `setattr`, `delattr`, `globals`, `locals`, `vars`, `dir`, `breakpoint`, and async/generator escape constructs.
3. **Stage 2 — Isolated Subprocess Worker (`python -I`)**:
   - Spawns `python -I` (isolated mode) inside a fresh empty temporary directory (`tempfile.TemporaryDirectory`).
   - Passes a scrubbed environment `env={"PYTHONHASHSEED": "0"}` — **zero** parent environment variables, database DSNs, JWT keys, `CREDENTIALS_MASTER_KEY`, or exchange credentials exist in the worker process address space.
   - Applies POSIX `resource.setrlimit`: `RLIMIT_FSIZE = (0, 0)` (zero file writes permitted) and `RLIMIT_CPU = (6, 6)`.
   - Replaces `__builtins__` with a minimal pure-computation dictionary and enforces a hard wall-clock `asyncio.wait_for` timeout (`SCALPER_STUDIO_SANDBOX_TIMEOUT_S`, default `8.0s`), terminating timed-out processes via `SIGKILL`.

---

## 3. Zero-Pickle Model Serialization

All ML models (`logreg`, `random_forest`, `xgboost`, `lightgbm`, `pytorch_mlp`) and probability calibrators serialize strictly to UTF-8 JSON (`scalper_studio_json_v1`) and verify `SHA-256(bytes) == artifact_sha256` before loading. `pickle` and `joblib.load` are never used on model artifacts.

---

## 4. Credential & GenAI Isolation

- Exchange API keys remain AES-256-GCM encrypted in `api_credentials` (`View + Trade` permissions only; withdrawals rejected) and are never accessible to training workers, sandbox subprocesses, or GenAI Studio tools.
- All state-changing Studio operations (project creation, dataset/feature creation, strategy saving, experiment queueing/cancellation, model registration/approval, deployment, rollback, alert edits, and GenAI guardrail blocks) emit structured records to the append-only `audit_logs` table.
