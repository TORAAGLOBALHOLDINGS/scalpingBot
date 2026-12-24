# Production Deployment Guide (Linux VPS / Cloud)

> **Safety Invariant:** Live trading is **disabled by default** via two independent server flags (`SCALPER_LIVE_TRADING_ENABLED=false` for Scalping/Gold and `SCALPER_OPTIONS_LIVE_TRADING_ENABLED=false` for Options) across every environment template and container configuration. Deploying to production keeps the platform in paper and sandbox order-preview modes until an operator deliberately enables the domain environment flag AND a user completes the 8-check live preflight (or 8-Gate Options Readiness Scorecard), TOTP MFA, and explicit typed risk confirmation.

---

## 1. Host Prerequisites

- **OS:** Ubuntu 24.04 LTS or Debian 12 (x86_64 or arm64), minimum 2 vCPU / 4 GB RAM / 40 GB SSD.
- **Runtime:** Docker Engine `>= 26.x` with Docker Compose plugin `>= 2.27`.
- **Clock Synchronization (Mandatory for Coinbase CDP JWTs):** Ensure `chrony` or `systemd-timesyncd` is active (`timedatectl status` showing `System clock synchronized: yes`). Skew > 30 seconds causes Coinbase REST/WS JWT rejections.
- **Linux Kernel Redis Overcommit (`vm.overcommit_memory`):** Enable memory overcommit so Redis background AOF/RDB `fork()` copy-on-write saves never fail under memory pressure:
  ```bash
  echo "vm.overcommit_memory = 1" | sudo tee /etc/sysctl.d/99-scalper-redis.conf
  sudo sysctl --system
  ```
- **Firewall (UFW / Cloud Security Group):**
  - Inbound: `22/tcp` (SSH, restricted to operator IPs), `80/tcp` (HTTP ACME redirect), `443/tcp` & `443/udp` (HTTPS / HTTP/3 via Caddy).
  - Block all external inbound traffic to `5432`, `6080`, `6379`, `8000`, `8443`, `3000`, `3001`, `9090`, `9101`, `9102`, `9103`. (In `docker-compose.prod.yml`, Prometheus, Grafana, and the optional `mt5-bridge` `noVNC` port `6080` bind strictly to `127.0.0.1` for SSH-tunneled operator access.)

---

## 2. Environment Profiles

Scalper ships separate templates under `env/` for each rollout stage:

| Stage | Template | Purpose | Live Orders |
|---|---|---|---|
| Local Dev | `env/local.env.example` | Local laptop / `docker-compose.dev.yml` + Mailpit | Disabled (`false`) |
| Paper Trading | `env/paper.env.example` | Cloud paper-trading soak against live Coinbase WS market feed | Disabled (`false`) |
| Testnet / Sandbox | `env/testnet.env.example` / `env/sandbox.env.example` | Live Coinbase WS + real `POST /orders/preview` validation, simulated fills | Disabled (`false`) |
| Production | `env/production.env.example` | Production deployment (paper/sandbox active; live gated off until explicit opt-in) | Disabled by default (`false`) |

---

## 3. Initial Production Setup

### Streamlined CLI Bootstrap (`./scripts/scalper-deploy.sh` / `Makefile`, Recommended)

Scalper ships `./scripts/scalper-deploy.sh` (zero-dependency Bash CLI supporting Docker Compose and Podman Compose) and root `Makefile` shortcuts to automate secret generation, `0600` file permissions, 32-byte AES-256-GCM key validation, preflight checks, low-memory sequential image builds (`--low-mem`), rolling upgrades, and internal-network PostgreSQL backups:

```bash
# 1. Bootstrap .env + env/production.env (chmod 600, fresh secrets, live trading forced false):
./scripts/scalper-deploy.sh --env prod init --domain app.yourdomain.com
# (Or: make init-prod DOMAIN=app.yourdomain.com)

# 2. Configure SMTP delivery in env/production.env (SCALPER_SMTP_HOST, SCALPER_EMAIL_FROM, etc.), then validate:
./scripts/scalper-deploy.sh --env prod preflight

# 3. Build and launch (add --low-mem on <= 4 GB RAM VPSes; add --mt5 to include Managed MT5 Bridge):
./scripts/scalper-deploy.sh --env prod up
./scripts/scalper-deploy.sh --env prod health
```

### Manual Step-by-Step Alternative

1. **Clone repository and create secrets (never commit `.env` or `env/*.env`):**
   ```bash
   cp .env.example .env
   cp env/production.env.example env/production.env
   chmod 600 .env env/production.env
   ```

2. **Generate cryptographic keys:**
   ```bash
   # 1. Docker Compose Postgres, Redis & Grafana passwords (URL-safe alphanumeric)
   openssl rand -hex 24

   # 2. FastAPI JWT signing secret (>= 48 chars)
   openssl rand -base64 48

   # 3. AES-256-GCM Credentials Master Key (MUST decode to exactly 32 random bytes)
   openssl rand -base64 32
   ```
   Populate `.env`:
   - `POSTGRES_PASSWORD`, `REDIS_PASSWORD`, `GRAFANA_ADMIN_PASSWORD`
   - `SCALPER_ENV_FILE=env/production.env`
   - `SCALPER_DOMAIN=app.yourdomain.com` (DNS `A`/`AAAA` record pointing to the VPS IP)

   Populate `env/production.env`:
   - `SCALPER_JWT_SECRET=<generated>`
   - `SCALPER_CREDENTIALS_MASTER_KEY=<generated 32-byte base64>`
   - `SCALPER_CORS_ORIGINS=["https://app.yourdomain.com"]`
   - `SCALPER_FRONTEND_BASE_URL=https://app.yourdomain.com`
   - `SCALPER_SMTP_HOST`, `SCALPER_SMTP_PORT`, `SCALPER_SMTP_USERNAME`, `SCALPER_SMTP_PASSWORD`, `SCALPER_EMAIL_FROM`
   - Keep `SCALPER_LIVE_TRADING_ENABLED=false` during initial burn-in.

3. **Build and launch the hardened stack:**
   ```bash
   docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --build
   ```
   `migrate` runs `alembic upgrade head` automatically before `api`, `engine`, and `worker` start. Caddy automatically provisions Let's Encrypt TLS certificates for `SCALPER_DOMAIN`.

4. **Verify health and readiness:**
   ```bash
   curl -fsS https://app.yourdomain.com/health/live
   curl -fsS https://app.yourdomain.com/health/ready
   # Verify /metrics is blocked on the public edge (must return HTTP 403):
   curl -I https://app.yourdomain.com/metrics
   ```

5. **Access Grafana & Prometheus via SSH tunnel:**
   ```bash
   ssh -L 3001:127.0.0.1:3001 -L 9090:127.0.0.1:9090 operator@app.yourdomain.com
   # Open http://127.0.0.1:3001 -> Dashboards -> Scalper -> Trading, Risk & Reconciliation Overview
   ```

---

## 4. Zero-Risk Rolling Upgrade Procedure

With the deployment CLI (automatically runs `preflight`, takes a verified internal-network `postgres` + ML artifacts backup, rebuilds images, executes `alembic upgrade head`, rolls containers, and probes `/health/ready` + engine metrics):

```bash
git fetch --tags && git checkout <release-tag>
AGE_RECIPIENT="age1..." ./scripts/scalper-deploy.sh --env prod upgrade
# (Add --low-mem on <= 4 GB VPSes, or --mt5 when running the MT5 Gold Bridge; shortcut: make prod-upgrade)
```

Manual step-by-step equivalent:

1. Take a verified pre-upgrade database backup:
   ```bash
   PGURL="postgresql://scalper:${POSTGRES_PASSWORD}@127.0.0.1:5432/scalper" \
     ./scripts/backup-postgres.sh
   ```
2. Pull the target release tag and rebuild images:
   ```bash
   git fetch --tags && git checkout <release-tag>
   docker compose -f docker-compose.yml -f docker-compose.prod.yml build
   ```
3. Apply migrations and roll containers (`engine` and `options-engine` drain gracefully within `stop_grace_period: 20s` and reconcile open orders on startup before evaluating strategies):
   ```bash
   docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d
   ```

---

## 5. Optional Managed MetaTrader 5 Desktop UI & Gold Bridge (`--profile mt5`, `v0.9.0`)

For live `24/5` Spot Gold (`XAU/USD`) streaming and execution against an MT5 broker, provision an **`x86_64` (`amd64`)** Linux VPS so Wine executes `terminal64.exe` natively without emulation overhead:

1. Generate strong secrets in `.env`:
   - `MT5_BRIDGE_TOKEN` (`>= 16` random chars via `openssl rand -hex 32`)
   - `MT5_VNC_PASSWORD` (`>= 8` chars)
2. Launch with `--profile mt5`:
   ```bash
   docker compose --profile mt5 -f docker-compose.yml -f docker-compose.prod.yml up -d --build
   ```
3. Tunnel `noVNC` over SSH (`127.0.0.1:6080` is never exposed on `0.0.0.0` or Caddy):
   ```bash
   ssh -L 6080:127.0.0.1:6080 operator@app.yourdomain.com
   ```
   Open `http://127.0.0.1:6080/vnc.html?autoconnect=true&resize=scale` locally, authenticate your broker inside the MT5 Desktop UI, and click **Link Bridge to Encrypted Vault** in `https://app.yourdomain.com/dashboard/settings`.
