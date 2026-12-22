# AI Provider Vault, OpenAI & Gemini Adapters, and Spend Governance

Scalper allows every authenticated operator to configure per-user **OpenAI** and **Google Gemini** API keys directly in the UI (**AI/ML Research Lab -> AI Provider Settings** at `/dashboard/ai-providers`, or inside **AI Trading Studio -> AI Provider Settings**) without editing `.env` files or exposing secrets.

---

## 1. Security & Cryptographic Vault Invariants

- **Per-Record Envelope Encryption (`KeyRing` AES-256-GCM)**:
  - Each row in `ai_provider_credentials` generates a fresh random 256-bit Data Encryption Key (DEK) wrapped under the versioned `SCALPER_CREDENTIALS_MASTER_KEY` and cryptographically bound to `ai_provider:{user_id}:{credential_id}` AAD.
  - Production startup fails closed if `SCALPER_CREDENTIALS_MASTER_KEY` is missing or invalid.
- **Strict Write-Only Lifecycle**:
  - Plaintext keys are accepted only in `POST /api/ai/providers/credentials` and `PUT /api/ai/providers/credentials/{id}`, wiped immediately from React state after submission, and represented thereafter solely by a non-reversible 4-character suffix (`••••9f2a`).
  - **Header-Only Gemini Auth**: `GeminiProvider` transmits keys strictly via the `x-goog-api-key` HTTP header—never in `?key=` URL query strings—preventing accidental key leakage in proxy logs or exception stack traces.
  - **Secret Redaction & Crypto-Shredding**: `sanitize_provider_message()` scrubs any `sk-...`, `AIza...`, or `Bearer ...` token before logging errors. Deleting a credential (or deleting a user account via `DELETE /api/users/me`) zeroes ciphertexts and wrapped DEKs before row removal and writes an immutable `audit_logs` entry.

---

## 2. Dynamic Model Discovery & Structured Decision Schemas

- **No Hardcoded Model Names**:
  - `OpenAIProvider.get_available_models()` queries `GET https://api.openai.com/v1/models`, filtering to chat/reasoning-capable models and automatically omitting `temperature` for `o1`/`o3`/`o4` reasoning models.
  - `GeminiProvider.get_available_models()` queries `GET https://generativelanguage.googleapis.com/v1beta/models`, keeping models supporting `generateContent`.
- **Validated Structured Outputs (`scalper.ai_providers.schemas`)**:
  - All four core agent operations (`analyze_market`, `evaluate_trade`, `analyze_options`, `review_trade`) enforce JSON mode and validate responses against `extra="forbid"` Pydantic v2 schemas (`MarketAnalysisOutput`, `TradeDecisionOutput`, `OptionsDecisionOutput`, `TradeReviewOutput`).
  - Directional geometry is verified before risk evaluation (`BUY` requires `stop_loss < entry.price < take_profit`; `SELL` requires `take_profit < entry.price < stop_loss`), and every recommendation carries `validity_seconds` (`is_expired()`) plus `requires_risk_validation = true`.
  - Malformed, incomplete, or timed-out LLM calls raise typed `AIProviderError` exceptions and **never** synthesize trading signals.

---

## 3. Rate Limits, USD Spend Budgets & Explicit Fallback Policy

- **Per-User RPM & Daily/Monthly USD Spend Circuit Breakers**:
  - Every call checks `max_requests_per_minute` via `RateLimiter` and compares UTC daily and monthly `SUM(estimated_cost_usd)` in `ai_usage_records` against `daily_budget_usd` and `monthly_budget_usd`, blocking calls (`HTTP 429 ai_provider_budget_exceeded`) when exhausted.
- **Explicit Opt-In Fallback Only**:
  - When `fallback_enabled = false` (default), Scalper **never** switches providers silently.
  - When `fallback_enabled = true` and a distinct `fallback_provider` is configured, transient upstream failures (`429`, timeout, `5xx`) fail over once and stamp `used_fallback = true` in `ai_usage_records`.

---

## 4. REST Endpoints (`/api/ai/providers`)

| Method & Path | Description |
|---|---|
| `GET /api/ai/providers` | Returns OpenAI & Gemini provider cards, active governance settings, and UTC daily/monthly spend summary |
| `POST /api/ai/providers/credentials` | Encrypts and stores a user's OpenAI or Gemini API key via `KeyRing` |
| `PUT /api/ai/providers/credentials/{id}` | Rotates an encrypted API key and/or updates `selected_model` |
| `DELETE /api/ai/providers/credentials/{id}` | Crypto-shreds and deletes a stored credential |
| `POST /api/ai/providers/{provider}/test` | Tests connectivity, refreshes discovered models, and records latency/audit |
| `GET /api/ai/providers/{provider}/models` | Lists models available to the configured provider (`?refresh=true` to re-query) |
| `GET /api/ai/providers/settings`, `PUT /settings` | Reads or updates default provider/model, fallback policy, RPM, timeout, and USD budgets |
| `GET /api/ai/providers/usage` | Lists recent `ai_usage_records` token and estimated USD cost entries |
