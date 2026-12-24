#!/usr/bin/env bash
# Scalper Docker / Podman Compose Deployment & Operations CLI
#
# Zero-dependency operator CLI (Bash 3.2+ compatible for macOS & Linux) managing:
#   - Secret generation & 0600 environment bootstrapping (`init`)
#   - Pre-deployment safety, secret & compose schema validation (`preflight`)
#   - Stack lifecycle (`up`, `down`, `restart`, `build`, `--low-mem` sequential builds)
#   - Zero-downtime rolling upgrades with pre-upgrade backup + Alembic migration (`upgrade`)
#   - Container & subsystem readiness probing (`status`, `health`, `logs`)
#   - Containerized operator tasks (`migrate`, `cli`, `import-options-quotes`, `backup`, `restore`)
#
# Safety Invariant:
#   Live trading remains DISABLED by default (`SCALPER_LIVE_TRADING_ENABLED=false` and
#   `SCALPER_OPTIONS_LIVE_TRADING_ENABLED=false`) across every bootstrap and upgrade operation.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="${SCALPER_PROJECT_ROOT:-$(cd "${SCRIPT_DIR}/.." && pwd)}"

DEPLOY_ENV=""
ENABLE_MT5="0"
RUNTIME_PREF="${SCALPER_CONTAINER_RUNTIME:-auto}"
LOW_MEM="0"
DRY_RUN="0"

usage() {
  cat <<'EOF'
Scalper Compose Deployment CLI (Docker Compose & Podman Compose)

Usage:
  ./scripts/scalper-deploy.sh [global-options] <command> [command-options]

Global Options:
  -e, --env <dev|prod>        Target overlay (`dev` = docker-compose.dev.yml, `prod` = docker-compose.prod.yml).
                              Defaults to auto-detection from `.env` (`SCALPER_ENV_FILE`).
  --mt5                       Enable `--profile mt5` (Managed MetaTrader 5 Desktop noVNC + TLS Gold Bridge).
  --runtime <auto|docker|podman>
                              Container engine selection (default: `auto`).
  --low-mem                   Build images sequentially one service at a time (prevents OOM on <=4 GB hosts/VMs).
  --dry-run                   Print resolved compose commands without executing them.
  -h, --help                  Show this help message.

Commands:
  init [--domain <fqdn>] [--force]
                              Bootstrap `.env` and `env/{local,production}.env` (`chmod 600`) with fresh
                              cryptographic secrets while keeping live trading flags `false`.
  preflight                   Validate container runtime, 0600 secrets, 32-byte AES master key, MT5 secrets,
                              and `compose config` schema (`validate` alias supported).
  up [--no-build] [svc...]    Validate, build (unless `--no-build`), start stack detached, and print endpoints.
  down [--volumes --confirm-wipe]
                              Stop and remove stack containers (volume deletion requires `--confirm-wipe`).
  restart [svc...]            Restart application services without dropping stateful DB/Redis/MT5 sessions.
  build [--no-cache] [svc...] Build container images (supports `--low-mem` sequential mode).
  migrate [revision]          Run Alembic database migrations (`head` by default) via the `migrate` service.
  upgrade [--skip-backup]     Run preflight, pre-upgrade DB+ML backup, image build, migrations, and rolling reload.
  status                      Display container states, active overlay/profiles, and live-trading switch posture.
  health                      Probe `/health/live`, `/health/ready`, `/api/options/health`, engine metrics, & MT5.
  logs [-f] [--tail N] [svc...]
                              Stream or tail container logs.
  cli <args...>               Execute `python -m scalper.cli <args...>` inside the running `api` container.
  import-options-quotes <file> [--format csv|jsonl|json] [--source <name>]
                              Stream a host OPRA/vendor quote file into `api` and run the historical importer.
  backup [--output-dir <dir>] [--allow-unencrypted]
                              Create a verified PostgreSQL custom-format dump + ML artifacts archive + `.sha256`.
  restore <archive> [--confirm]
                              Verify `.sha256` and restore a backup archive into the compose `postgres` service.

Examples:
  ./scripts/scalper-deploy.sh --env dev --mt5 init
  ./scripts/scalper-deploy.sh --env dev --mt5 up
  ./scripts/scalper-deploy.sh --env prod init --domain app.yourdomain.com
  ./scripts/scalper-deploy.sh --env prod --low-mem up
  ./scripts/scalper-deploy.sh --env prod upgrade
  ./scripts/scalper-deploy.sh health
  ./scripts/scalper-deploy.sh cli backfill --symbol BTC/USD --interval 1m --days 30
EOF
}

log_info() {
  printf '[scalper-deploy] %s\n' "$*"
}

log_warn() {
  printf '[scalper-deploy] WARN: %s\n' "$*" >&2
}

die() {
  printf '[scalper-deploy] ERROR: %s\n' "$*" >&2
  exit 1
}

# Read `KEY=VALUE` from an env file without sourcing arbitrary shell expressions.
read_env_var() {
  local file="$1"
  local key="$2"
  if [[ ! -f "${file}" ]]; then
    return 0
  fi
  awk -F '=' -v k="${key}" '
    $0 !~ /^[[:space:]]*#/ && $1 == k {
      sub(/^[^=]*=/, "", $0)
      gsub(/^[[:space:]]*["'\'']|["'\''][[:space:]]*$/, "", $0)
      print $0
      last = 1
    }
  ' "${file}" | tail -n 1
}

# Set or replace `KEY=VALUE` in an env file safely via Python or awk.
set_env_var() {
  local file="$1"
  local key="$2"
  local val="$3"
  local tmp="${file}.tmp.$$"
  awk -v k="${key}" -v v="${val}" '
    BEGIN { found = 0 }
    $0 !~ /^[[:space:]]*#/ && index($0, k "=") == 1 {
      print k "=" v
      found = 1
      next
    }
    { print $0 }
    END {
      if (!found) {
        print k "=" v
      }
    }
  ' "${file}" > "${tmp}"
  mv "${tmp}" "${file}"
}

detect_deploy_env() {
  if [[ -n "${DEPLOY_ENV}" ]]; then
    case "${DEPLOY_ENV}" in
      dev|local) DEPLOY_ENV="dev" ;;
      prod|production) DEPLOY_ENV="prod" ;;
      *) die "Unsupported --env '${DEPLOY_ENV}' (expected 'dev' or 'prod')." ;;
    esac
    return 0
  fi
  local env_file_ref
  env_file_ref="$(read_env_var "${PROJECT_ROOT}/.env" "SCALPER_ENV_FILE")"
  if [[ "${env_file_ref}" == *"production.env"* ]]; then
    DEPLOY_ENV="prod"
  else
    DEPLOY_ENV="dev"
  fi
}

COMPOSE_BIN=()

detect_compose_runtime() {
  COMPOSE_BIN=()
  case "${RUNTIME_PREF}" in
    docker)
      if command -v docker >/dev/null 2>&1 && docker compose version >/dev/null 2>&1; then
        COMPOSE_BIN=("docker" "compose")
      elif command -v docker-compose >/dev/null 2>&1; then
        COMPOSE_BIN=("docker-compose")
      else
        die "Docker Compose not found in PATH."
      fi
      ;;
    podman)
      if command -v podman >/dev/null 2>&1 && podman compose version >/dev/null 2>&1; then
        COMPOSE_BIN=("podman" "compose")
      elif command -v podman-compose >/dev/null 2>&1; then
        COMPOSE_BIN=("podman-compose")
      else
        die "Podman Compose not found in PATH."
      fi
      ;;
    auto)
      if command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1 && docker compose version >/dev/null 2>&1; then
        COMPOSE_BIN=("docker" "compose")
      elif command -v podman >/dev/null 2>&1 && podman compose version >/dev/null 2>&1; then
        COMPOSE_BIN=("podman" "compose")
      elif command -v docker-compose >/dev/null 2>&1 && command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
        COMPOSE_BIN=("docker-compose")
      elif command -v podman-compose >/dev/null 2>&1; then
        COMPOSE_BIN=("podman-compose")
      elif command -v docker >/dev/null 2>&1 && docker compose version >/dev/null 2>&1; then
        COMPOSE_BIN=("docker" "compose")
      elif command -v docker-compose >/dev/null 2>&1; then
        COMPOSE_BIN=("docker-compose")
      else
        die "Neither 'docker compose' nor 'podman compose' was found in PATH."
      fi
      ;;
    *)
      die "Unsupported --runtime '${RUNTIME_PREF}' (expected auto, docker, or podman)."
      ;;
  esac
}

COMPOSE_ARGS=()

build_compose_args() {
  detect_deploy_env
  detect_compose_runtime
  local overlay="docker-compose.dev.yml"
  if [[ "${DEPLOY_ENV}" == "prod" ]]; then
    overlay="docker-compose.prod.yml"
  fi
  COMPOSE_ARGS=(
    "${COMPOSE_BIN[@]}"
    "-f" "${PROJECT_ROOT}/docker-compose.yml"
    "-f" "${PROJECT_ROOT}/${overlay}"
  )
  if [[ -f "${PROJECT_ROOT}/.env" ]]; then
    COMPOSE_ARGS+=("--env-file" "${PROJECT_ROOT}/.env")
  fi
  if [[ "${ENABLE_MT5}" == "1" ]]; then
    COMPOSE_ARGS+=("--profile" "mt5")
  fi
}

run_compose() {
  build_compose_args
  if [[ "${DRY_RUN}" == "1" ]]; then
    printf '[dry-run] '
    printf '%q ' "${COMPOSE_ARGS[@]}" "$@"
    printf '\n'
    return 0
  fi
  "${COMPOSE_ARGS[@]}" "$@"
}

target_app_env_relpath() {
  detect_deploy_env
  if [[ "${DEPLOY_ENV}" == "prod" ]]; then
    printf 'env/production.env'
  else
    printf 'env/local.env'
  fi
}

cmd_init() {
  detect_deploy_env
  local domain=""
  local force="0"
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --domain)
        [[ $# -ge 2 ]] || die "--domain requires a value (e.g. app.example.com)."
        domain="$2"
        shift 2
        ;;
      --force)
        force="1"
        shift
        ;;
      -h|--help)
        usage
        return 0
        ;;
      *)
        die "Unknown option for 'init': $1"
        ;;
    esac
  done

  command -v openssl >/dev/null 2>&1 || die "'openssl' is required to generate cryptographic secrets."

  local dot_env="${PROJECT_ROOT}/.env"
  local app_rel
  app_rel="$(target_app_env_relpath)"
  local app_env="${PROJECT_ROOT}/${app_rel}"
  local app_tpl="${app_env}.example"

  [[ -f "${PROJECT_ROOT}/.env.example" ]] || die "Missing ${PROJECT_ROOT}/.env.example"
  [[ -f "${app_tpl}" ]] || die "Missing ${app_tpl}"

  if [[ "${DRY_RUN}" == "1" ]]; then
    log_info "[dry-run] Would initialize ${dot_env} and ${app_env} (env=${DEPLOY_ENV}, mt5=${ENABLE_MT5}, force=${force})"
    return 0
  fi

  umask 077
  mkdir -p "$(dirname "${app_env}")"

  if [[ ! -f "${dot_env}" || "${force}" == "1" ]]; then
    cp "${PROJECT_ROOT}/.env.example" "${dot_env}"
    chmod 600 "${dot_env}"
    set_env_var "${dot_env}" "POSTGRES_PASSWORD" "$(openssl rand -hex 24)"
    set_env_var "${dot_env}" "REDIS_PASSWORD" "$(openssl rand -hex 24)"
    set_env_var "${dot_env}" "GRAFANA_ADMIN_PASSWORD" "$(openssl rand -hex 24)"
    log_info "Generated fresh credentials in ${dot_env} (mode 0600)."
  else
    chmod 600 "${dot_env}"
    log_info "Preserving existing ${dot_env} (pass --force to regenerate)."
  fi

  set_env_var "${dot_env}" "SCALPER_ENV_FILE" "${app_rel}"
  if [[ -n "${domain}" ]]; then
    set_env_var "${dot_env}" "SCALPER_DOMAIN" "${domain}"
  fi

  local mt5_tok
  mt5_tok="$(read_env_var "${dot_env}" "MT5_BRIDGE_TOKEN")"
  local mt5_vnc
  mt5_vnc="$(read_env_var "${dot_env}" "MT5_VNC_PASSWORD")"
  if [[ "${ENABLE_MT5}" == "1" || "${force}" == "1" ]]; then
    if [[ -z "${mt5_tok}" || "${force}" == "1" ]]; then
      mt5_tok="$(openssl rand -hex 32)"
      set_env_var "${dot_env}" "MT5_BRIDGE_TOKEN" "${mt5_tok}"
    fi
    if [[ -z "${mt5_vnc}" || "${force}" == "1" ]]; then
      mt5_vnc="$(openssl rand -hex 12)"
      set_env_var "${dot_env}" "MT5_VNC_PASSWORD" "${mt5_vnc}"
    fi
  fi

  if [[ ! -f "${app_env}" || "${force}" == "1" ]]; then
    cp "${app_tpl}" "${app_env}"
    chmod 600 "${app_env}"
    set_env_var "${app_env}" "SCALPER_JWT_SECRET" "$(openssl rand -base64 48 | tr -d '\n')"
    set_env_var "${app_env}" "SCALPER_CREDENTIALS_MASTER_KEY" "$(openssl rand -base64 32 | tr -d '\n')"
    log_info "Generated JWT secret & 32-byte AES-256-GCM master key in ${app_env} (mode 0600)."
  else
    chmod 600 "${app_env}"
    log_info "Preserving existing ${app_env} (pass --force to regenerate)."
  fi

  if [[ -n "${domain}" && "${DEPLOY_ENV}" == "prod" ]]; then
    set_env_var "${app_env}" "SCALPER_CORS_ORIGINS" "[\"https://${domain}\"]"
    set_env_var "${app_env}" "SCALPER_FRONTEND_BASE_URL" "https://${domain}"
  fi

  if [[ -n "${mt5_tok}" ]]; then
    set_env_var "${app_env}" "SCALPER_MT5_BRIDGE_TOKEN" "${mt5_tok}"
  fi

  # Safety invariant: always enforce live trading OFF during bootstrap.
  set_env_var "${app_env}" "SCALPER_LIVE_TRADING_ENABLED" "false"
  set_env_var "${app_env}" "SCALPER_OPTIONS_LIVE_TRADING_ENABLED" "false"

  log_info "Initialization complete (SCALPER_LIVE_TRADING_ENABLED=false, SCALPER_OPTIONS_LIVE_TRADING_ENABLED=false)."
}

cmd_preflight() {
  detect_deploy_env
  detect_compose_runtime

  local dot_env="${PROJECT_ROOT}/.env"
  [[ -f "${dot_env}" ]] || die "Missing ${dot_env}. Run './scripts/scalper-deploy.sh --env ${DEPLOY_ENV} init' first."

  local app_rel
  app_rel="$(read_env_var "${dot_env}" "SCALPER_ENV_FILE")"
  if [[ -z "${app_rel}" ]]; then
    app_rel="$(target_app_env_relpath)"
  fi
  local app_env="${PROJECT_ROOT}/${app_rel}"
  [[ -f "${app_env}" ]] || die "Missing ${app_env} referenced by SCALPER_ENV_FILE. Run 'init' first."

  local pg_pw redis_pw graf_pw
  pg_pw="$(read_env_var "${dot_env}" "POSTGRES_PASSWORD")"
  redis_pw="$(read_env_var "${dot_env}" "REDIS_PASSWORD")"
  graf_pw="$(read_env_var "${dot_env}" "GRAFANA_ADMIN_PASSWORD")"

  [[ -n "${pg_pw}" ]] || die "POSTGRES_PASSWORD is empty in .env"
  [[ -n "${redis_pw}" ]] || die "REDIS_PASSWORD is empty in .env"

  if [[ "${DEPLOY_ENV}" == "prod" ]]; then
    [[ "${pg_pw}" != "change-me" ]] || die "POSTGRES_PASSWORD in .env is still placeholder 'change-me'."
    [[ "${redis_pw}" != "change-me" ]] || die "REDIS_PASSWORD in .env is still placeholder 'change-me'."
    [[ -n "${graf_pw}" && "${graf_pw}" != "change-me" ]] || die "GRAFANA_ADMIN_PASSWORD in .env must be set for production."

    local domain
    domain="$(read_env_var "${dot_env}" "SCALPER_DOMAIN")"
    [[ -n "${domain}" && "${domain}" != "app.example.com" ]] || die "Set SCALPER_DOMAIN in .env to your real domain before production deployment."

    local jwt_sec master_key
    jwt_sec="$(read_env_var "${app_env}" "SCALPER_JWT_SECRET")"
    master_key="$(read_env_var "${app_env}" "SCALPER_CREDENTIALS_MASTER_KEY")"
    [[ "${#jwt_sec}" -ge 32 && "${jwt_sec}" != "dev-insecure-change-me" ]] || die "SCALPER_JWT_SECRET in ${app_rel} must be >= 32 random chars for production."
    [[ -n "${master_key}" && "${master_key}" != "dev-insecure-change-me" ]] || die "SCALPER_CREDENTIALS_MASTER_KEY in ${app_rel} is missing or placeholder."

    if command -v python3 >/dev/null 2>&1; then
      python3 - "${master_key}" <<'PY' || die "SCALPER_CREDENTIALS_MASTER_KEY in ${app_rel} must base64-decode to exactly 32 bytes (use: openssl rand -base64 32)."
import base64, sys
raw = base64.b64decode(sys.argv[1], validate=True)
if len(raw) != 32:
    raise SystemExit(1)
PY
    fi
  fi

  if [[ "${ENABLE_MT5}" == "1" ]]; then
    local mt5_tok mt5_vnc
    mt5_tok="$(read_env_var "${dot_env}" "MT5_BRIDGE_TOKEN")"
    mt5_vnc="$(read_env_var "${dot_env}" "MT5_VNC_PASSWORD")"
    [[ "${#mt5_tok}" -ge 16 ]] || die "--mt5 requires MT5_BRIDGE_TOKEN (>= 16 chars) in .env (run: ./scripts/scalper-deploy.sh --mt5 init)."
    [[ "${#mt5_vnc}" -ge 8 ]] || die "--mt5 requires MT5_VNC_PASSWORD (>= 8 chars) in .env (run: ./scripts/scalper-deploy.sh --mt5 init)."
  fi

  if [[ "$(uname -s)" == "Linux" && -f /proc/sys/vm/overcommit_memory ]]; then
    local overcommit
    overcommit="$(cat /proc/sys/vm/overcommit_memory 2>/dev/null || echo 1)"
    if [[ "${overcommit}" != "1" ]]; then
      log_warn "Linux vm.overcommit_memory=${overcommit} (recommended: 1 for Redis background AOF saves)."
    fi
  fi

  build_compose_args
  if [[ "${DRY_RUN}" == "1" ]]; then
    log_info "[dry-run] Preflight checks passed (runtime='${COMPOSE_BIN[*]}', env=${DEPLOY_ENV}, mt5=${ENABLE_MT5})."
    return 0
  fi

  "${COMPOSE_ARGS[@]}" config -q
  local live_sc live_opt
  live_sc="$(read_env_var "${app_env}" "SCALPER_LIVE_TRADING_ENABLED")"
  live_opt="$(read_env_var "${app_env}" "SCALPER_OPTIONS_LIVE_TRADING_ENABLED")"
  log_info "Preflight OK | runtime='${COMPOSE_BIN[*]}' | env=${DEPLOY_ENV} | mt5=${ENABLE_MT5} | live_scalping=${live_sc:-false} | live_options=${live_opt:-false}"
}

sequential_build_services() {
  local extra_flags=()
  if [[ "${1:-}" == "--no-cache" ]]; then
    extra_flags+=("--no-cache")
    shift
  fi
  local services=("$@")
  if [[ ${#services[@]} -eq 0 ]]; then
    services=("api" "engine" "options-engine" "worker" "frontend")
    if [[ "${ENABLE_MT5}" == "1" ]]; then
      services+=("mt5-bridge")
    fi
  fi
  local svc
  for svc in "${services[@]}"; do
    log_info "Building service '${svc}' sequentially (--low-mem)..."
    run_compose build ${extra_flags[@]+"${extra_flags[@]}"} "${svc}"
  done
}

print_endpoints() {
  detect_deploy_env
  local dot_env="${PROJECT_ROOT}/.env"
  if [[ "${DEPLOY_ENV}" == "prod" ]]; then
    local domain
    domain="$(read_env_var "${dot_env}" "SCALPER_DOMAIN")"
    log_info "Production stack active: https://${domain:-app.example.com}"
    log_info "Grafana / Prometheus (SSH tunnel): 127.0.0.1:3001 / 127.0.0.1:9090"
  else
    local fe_port api_port gf_port mp_port
    fe_port="$(read_env_var "${dot_env}" "FRONTEND_HOST_PORT")"
    api_port="$(read_env_var "${dot_env}" "API_HOST_PORT")"
    gf_port="$(read_env_var "${dot_env}" "GRAFANA_HOST_PORT")"
    mp_port="$(read_env_var "${dot_env}" "MAILPIT_HTTP_PORT")"
    log_info "Web UI:      http://localhost:${fe_port:-3000}"
    log_info "API Ready:   http://localhost:${api_port:-8000}/health/ready"
    log_info "Grafana:     http://localhost:${gf_port:-3001}"
    log_info "Mailpit:     http://localhost:${mp_port:-8025}"
  fi
  if [[ "${ENABLE_MT5}" == "1" ]]; then
    local vnc_port
    vnc_port="$(read_env_var "${dot_env}" "MT5_NOVNC_HOST_PORT")"
    log_info "MT5 noVNC:   http://127.0.0.1:${vnc_port:-6080}/vnc.html?autoconnect=true&resize=scale"
  fi
}

cmd_build() {
  local no_cache="0"
  local services=()
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --no-cache) no_cache="1"; shift ;;
      -h|--help) usage; return 0 ;;
      *) services+=("$1"); shift ;;
    esac
  done
  cmd_preflight
  if [[ "${LOW_MEM}" == "1" ]]; then
    if [[ "${no_cache}" == "1" ]]; then
      sequential_build_services --no-cache ${services[@]+"${services[@]}"}
    else
      sequential_build_services ${services[@]+"${services[@]}"}
    fi
  else
    local b_args=("build")
    if [[ "${no_cache}" == "1" ]]; then
      b_args+=("--no-cache")
    fi
    run_compose "${b_args[@]}" ${services[@]+"${services[@]}"}
  fi
}

cmd_up() {
  local do_build="1"
  local services=()
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --no-build) do_build="0"; shift ;;
      -h|--help) usage; return 0 ;;
      *) services+=("$1"); shift ;;
    esac
  done
  cmd_preflight
  if [[ "${do_build}" == "1" ]]; then
    if [[ "${LOW_MEM}" == "1" ]]; then
      sequential_build_services ${services[@]+"${services[@]}"}
      run_compose up -d ${services[@]+"${services[@]}"}
    else
      run_compose up -d --build ${services[@]+"${services[@]}"}
    fi
  else
    run_compose up -d ${services[@]+"${services[@]}"}
  fi
  if [[ "${DRY_RUN}" != "1" ]]; then
    print_endpoints
  fi
}

cmd_down() {
  local with_volumes="0"
  local confirm_wipe="0"
  while [[ $# -gt 0 ]]; do
    case "$1" in
      -v|--volumes) with_volumes="1"; shift ;;
      --confirm-wipe) confirm_wipe="1"; shift ;;
      -h|--help) usage; return 0 ;;
      *) die "Unknown option for 'down': $1" ;;
    esac
  done
  if [[ "${with_volumes}" == "1" && "${confirm_wipe}" != "1" ]]; then
    die "Refusing to delete persistent database/MT5 volumes without '--volumes --confirm-wipe'."
  fi
  if [[ "${with_volumes}" == "1" ]]; then
    run_compose down --volumes --remove-orphans
  else
    run_compose down --remove-orphans
  fi
}

cmd_restart() {
  local services=("$@")
  if [[ ${#services[@]} -eq 0 ]]; then
    services=("api" "engine" "options-engine" "worker" "frontend")
  fi
  run_compose restart "${services[@]}"
}

cmd_migrate() {
  local revision="${1:-head}"
  cmd_preflight
  run_compose run --rm migrate alembic upgrade "${revision}"
}

cmd_status() {
  detect_deploy_env
  local dot_env="${PROJECT_ROOT}/.env"
  local app_rel
  app_rel="$(read_env_var "${dot_env}" "SCALPER_ENV_FILE")"
  [[ -n "${app_rel}" ]] || app_rel="$(target_app_env_relpath)"
  local app_env="${PROJECT_ROOT}/${app_rel}"
  local live_sc live_opt
  live_sc="$(read_env_var "${app_env}" "SCALPER_LIVE_TRADING_ENABLED")"
  live_opt="$(read_env_var "${app_env}" "SCALPER_OPTIONS_LIVE_TRADING_ENABLED")"
  log_info "Environment: ${DEPLOY_ENV} (${app_rel}) | MT5 profile: ${ENABLE_MT5}"
  log_info "Master Switches: SCALPER_LIVE_TRADING_ENABLED=${live_sc:-false} | SCALPER_OPTIONS_LIVE_TRADING_ENABLED=${live_opt:-false}"
  run_compose ps
}

cmd_health() {
  detect_deploy_env
  if [[ "${DRY_RUN}" == "1" ]]; then
    log_info "[dry-run] Would probe api, engine, options-engine, worker, postgres, redis (mt5=${ENABLE_MT5})."
    return 0
  fi
  local failures=0

  log_info "Probing PostgreSQL & Redis..."
  if run_compose exec -T postgres sh -c 'pg_isready -U "${POSTGRES_USER:-scalper}" -d "${POSTGRES_DB:-scalper}"' >/dev/null 2>&1; then
    log_info "  [OK] postgres (pg_isready)"
  else
    log_warn "  [FAIL] postgres"
    failures=$((failures + 1))
  fi

  if run_compose exec -T redis sh -c 'redis-cli -a "${REDIS_PASSWORD}" --no-auth-warning ping | grep -q PONG' >/dev/null 2>&1; then
    log_info "  [OK] redis (PONG)"
  else
    log_warn "  [FAIL] redis"
    failures=$((failures + 1))
  fi

  log_info "Probing API & Trading Engines..."
  if run_compose exec -T api python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health/ready', timeout=4)" >/dev/null 2>&1; then
    log_info "  [OK] api (/health/ready)"
  else
    log_warn "  [FAIL] api (/health/ready)"
    failures=$((failures + 1))
  fi

  if run_compose exec -T api python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/options/health', timeout=4)" >/dev/null 2>&1; then
    log_info "  [OK] api (/api/options/health)"
  else
    log_warn "  [FAIL] api (/api/options/health)"
    failures=$((failures + 1))
  fi

  local pair
  for pair in "engine:9101" "worker:9102" "options-engine:9103"; do
    local svc="${pair%%:*}"
    local port="${pair##*:}"
    if run_compose exec -T "${svc}" python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:${port}/metrics', timeout=4)" >/dev/null 2>&1; then
      log_info "  [OK] ${svc} (:${port}/metrics)"
    else
      log_warn "  [FAIL] ${svc} (:${port}/metrics)"
      failures=$((failures + 1))
    fi
  done

  if [[ "${ENABLE_MT5}" == "1" ]]; then
    if run_compose exec -T mt5-bridge /opt/bridge-venv/bin/python -c "import ssl, urllib.request; ctx = ssl._create_unverified_context(); urllib.request.urlopen('https://127.0.0.1:8443/health', context=ctx, timeout=4)" >/dev/null 2>&1; then
      log_info "  [OK] mt5-bridge (https://127.0.0.1:8443/health)"
    else
      log_warn "  [FAIL] mt5-bridge (https://127.0.0.1:8443/health)"
      failures=$((failures + 1))
    fi
  fi

  if [[ "${failures}" -gt 0 ]]; then
    die "Health check reported ${failures} failing component(s)."
  fi
  log_info "All probed services are healthy."
}

cmd_logs() {
  local args=("logs")
  while [[ $# -gt 0 ]]; do
    case "$1" in
      -f|--follow) args+=("-f"); shift ;;
      --tail)
        [[ $# -ge 2 ]] || die "--tail requires a line count."
        args+=("--tail" "$2")
        shift 2
        ;;
      *) args+=("$1"); shift ;;
    esac
  done
  run_compose "${args[@]}"
}

cmd_cli() {
  [[ $# -ge 1 ]] || die "Usage: ./scripts/scalper-deploy.sh cli <scalper.cli subcommand & args>"
  run_compose exec -T api python -m scalper.cli "$@"
}

cmd_import_options_quotes() {
  [[ $# -ge 1 ]] || die "Usage: ./scripts/scalper-deploy.sh import-options-quotes <host-file> [--format csv|jsonl|json] [--source opra_csv]"
  local host_file="$1"
  shift
  [[ -f "${host_file}" ]] || die "Quote archive not found: ${host_file}"

  local fmt=""
  local src="opra_csv"
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --format) fmt="$2"; shift 2 ;;
      --source) src="$2"; shift 2 ;;
      *) die "Unknown option for 'import-options-quotes': $1" ;;
    esac
  done
  if [[ -z "${fmt}" ]]; then
    case "${host_file}" in
      *.jsonl) fmt="jsonl" ;;
      *.json) fmt="json" ;;
      *) fmt="csv" ;;
    esac
  fi

  local remote_tmp="/tmp/options_import_$$.${fmt}"
  if [[ "${DRY_RUN}" == "1" ]]; then
    log_info "[dry-run] Would stream ${host_file} into api:${remote_tmp} and run scalper.options.backtest.importer (--format ${fmt} --source ${src})"
    return 0
  fi

  build_compose_args
  "${COMPOSE_ARGS[@]}" exec -T api sh -c "cat > '${remote_tmp}'" < "${host_file}"
  local rc=0
  "${COMPOSE_ARGS[@]}" exec -T api python -m scalper.options.backtest.importer \
    --file "${remote_tmp}" \
    --format "${fmt}" \
    --source "${src}" || rc=$?
  "${COMPOSE_ARGS[@]}" exec -T api rm -f "${remote_tmp}" >/dev/null 2>&1 || true
  return "${rc}"
}

cmd_backup() {
  local backup_dir="${BACKUP_DIR:-${PROJECT_ROOT}/backups}"
  local allow_unenc="${ALLOW_UNENCRYPTED_BACKUP:-NO}"
  local age_rec="${AGE_RECIPIENT:-${AGE_PUBLIC_KEY:-}}"
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --output-dir) backup_dir="$2"; shift 2 ;;
      --allow-unencrypted) allow_unenc="YES"; shift ;;
      -h|--help) usage; return 0 ;;
      *) die "Unknown option for 'backup': $1" ;;
    esac
  done

  if [[ -z "${age_rec}" && "${allow_unenc}" != "YES" ]]; then
    die "Set AGE_RECIPIENT for encrypted backups, or pass --allow-unencrypted for local backups."
  fi
  if [[ -n "${age_rec}" ]] && ! command -v age >/dev/null 2>&1; then
    die "'age' binary not found in PATH for encrypted backup."
  fi

  if [[ "${DRY_RUN}" == "1" ]]; then
    log_info "[dry-run] Would create verified PostgreSQL + ML artifacts backup in ${backup_dir}"
    return 0
  fi

  build_compose_args
  umask 077
  mkdir -p "${backup_dir}"
  local stage_dir
  stage_dir="$(mktemp -d "${backup_dir}/.stage_compose_backup.XXXXXX")"
  trap 'rm -rf "${stage_dir}"' RETURN

  local pg_user pg_db
  pg_user="$(read_env_var "${PROJECT_ROOT}/.env" "POSTGRES_USER")"
  pg_db="$(read_env_var "${PROJECT_ROOT}/.env" "POSTGRES_DB")"
  pg_user="${pg_user:-scalper}"
  pg_db="${pg_db:-scalper}"

  local dump_file="${stage_dir}/db.dump"
  log_info "Dumping PostgreSQL database '${pg_db}' from compose 'postgres' service..."
  "${COMPOSE_ARGS[@]}" exec -T postgres pg_dump \
    -U "${pg_user}" \
    -d "${pg_db}" \
    --format=custom \
    --compress=6 \
    --no-owner \
    --no-privileges > "${dump_file}"

  local toc_lines
  toc_lines="$("${COMPOSE_ARGS[@]}" exec -T postgres pg_restore --list < "${dump_file}" | wc -l | tr -d ' ')"
  [[ "${toc_lines}" -ge 10 ]] || die "Backup archive TOC check failed (${toc_lines} entries < 10)."

  mkdir -p "${stage_dir}/ml_artifacts"
  "${COMPOSE_ARGS[@]}" exec -T api sh -c 'if [ -d /app/artifacts/models ]; then tar -C /app/artifacts/models -cf - .; fi' \
    | tar -C "${stage_dir}/ml_artifacts" -xf - 2>/dev/null || true

  local ts out_file
  ts="$(date -u +"%Y%m%dT%H%M%SZ")"
  if [[ -n "${age_rec}" ]]; then
    out_file="${backup_dir}/scalper_${ts}.tar.age"
    tar -C "${stage_dir}" -cf - db.dump ml_artifacts | age -r "${age_rec}" > "${out_file}"
  else
    out_file="${backup_dir}/scalper_${ts}.tar"
    tar -C "${stage_dir}" -cf "${out_file}" db.dump ml_artifacts
  fi

  local sha_file="${out_file}.sha256"
  if command -v sha256sum >/dev/null 2>&1; then
    (cd "${backup_dir}" && sha256sum "$(basename "${out_file}")") > "${sha_file}"
  else
    (cd "${backup_dir}" && shasum -a 256 "$(basename "${out_file}")") > "${sha_file}"
  fi
  log_info "Verified backup written to ${out_file} (TOC entries: ${toc_lines}, checksum: ${sha_file})"
}

cmd_restore() {
  [[ $# -ge 1 ]] || die "Usage: ./scripts/scalper-deploy.sh restore <backup-archive> [--confirm]"
  local archive="$1"
  shift
  local confirmed="${CONFIRM_RESTORE:-NO}"
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --confirm) confirmed="YES"; shift ;;
      *) die "Unknown option for 'restore': $1" ;;
    esac
  done
  [[ -f "${archive}" ]] || die "Backup archive not found: ${archive}"
  [[ "${confirmed}" == "YES" ]] || die "Restore is destructive. Pass '--confirm' (or CONFIRM_RESTORE=YES)."

  local sha_file="${archive}.sha256"
  [[ -f "${sha_file}" ]] || die "Missing mandatory SHA-256 checksum sidecar: ${sha_file}"

  if [[ "${DRY_RUN}" == "1" ]]; then
    log_info "[dry-run] Would verify ${sha_file} and restore ${archive} into compose 'postgres' service."
    return 0
  fi

  local expected actual
  expected="$(awk '{print $1}' "${sha_file}")"
  if command -v sha256sum >/dev/null 2>&1; then
    actual="$(sha256sum "${archive}" | awk '{print $1}')"
  else
    actual="$(shasum -a 256 "${archive}" | awk '{print $1}')"
  fi
  [[ -n "${expected}" && "${expected}" == "${actual}" ]] || die "SHA-256 checksum mismatch for ${archive}!"

  umask 077
  local work_dir
  work_dir="$(mktemp -d "${TMPDIR:-/tmp}/scalper_compose_restore.XXXXXX")"
  trap 'rm -rf "${work_dir}"' RETURN

  local dump_file=""
  case "${archive}" in
    *.tar.age)
      [[ -n "${AGE_IDENTITY_FILE:-}" && -f "${AGE_IDENTITY_FILE}" ]] || die "Set AGE_IDENTITY_FILE to decrypt ${archive}"
      age -d -i "${AGE_IDENTITY_FILE}" "${archive}" | tar -C "${work_dir}" -xf -
      dump_file="${work_dir}/db.dump"
      ;;
    *.tar)
      tar -C "${work_dir}" -xf "${archive}"
      dump_file="${work_dir}/db.dump"
      ;;
    *)
      dump_file="${archive}"
      ;;
  esac
  [[ -f "${dump_file}" ]] || die "Database dump not found inside ${archive}"

  build_compose_args
  local pg_user pg_db
  pg_user="$(read_env_var "${PROJECT_ROOT}/.env" "POSTGRES_USER")"
  pg_db="$(read_env_var "${PROJECT_ROOT}/.env" "POSTGRES_DB")"
  pg_user="${pg_user:-scalper}"
  pg_db="${pg_db:-scalper}"

  log_info "Restoring '${dump_file}' into PostgreSQL '${pg_db}'..."
  "${COMPOSE_ARGS[@]}" exec -T postgres pg_restore \
    -U "${pg_user}" \
    -d "${pg_db}" \
    --clean \
    --if-exists \
    --no-owner \
    --no-privileges \
    --single-transaction < "${dump_file}"
  log_info "Database restore completed successfully."
}

cmd_upgrade() {
  local skip_backup="0"
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --skip-backup) skip_backup="1"; shift ;;
      -h|--help) usage; return 0 ;;
      *) die "Unknown option for 'upgrade': $1" ;;
    esac
  done

  cmd_preflight
  if [[ "${skip_backup}" != "1" ]]; then
    if [[ -n "${AGE_RECIPIENT:-${AGE_PUBLIC_KEY:-}}" ]]; then
      cmd_backup
    else
      log_info "AGE_RECIPIENT not set; creating local pre-upgrade backup in ${PROJECT_ROOT}/backups..."
      cmd_backup --allow-unencrypted
    fi
  fi

  if [[ "${LOW_MEM}" == "1" ]]; then
    sequential_build_services
  else
    run_compose build
  fi

  run_compose run --rm migrate alembic upgrade head
  run_compose up -d
  if [[ "${DRY_RUN}" != "1" ]]; then
    sleep 4
    cmd_health
  fi
}

main() {
  while [[ $# -gt 0 ]]; do
    case "$1" in
      -e|--env)
        [[ $# -ge 2 ]] || die "--env requires 'dev' or 'prod'."
        DEPLOY_ENV="$2"
        shift 2
        ;;
      --mt5)
        ENABLE_MT5="1"
        shift
        ;;
      --runtime)
        [[ $# -ge 2 ]] || die "--runtime requires 'auto', 'docker', or 'podman'."
        RUNTIME_PREF="$2"
        shift 2
        ;;
      --low-mem)
        LOW_MEM="1"
        shift
        ;;
      --dry-run)
        DRY_RUN="1"
        shift
        ;;
      -h|--help)
        usage
        return 0
        ;;
      --)
        shift
        break
        ;;
      -*)
        die "Unknown global option: $1 (run --help for usage)."
        ;;
      *)
        break
        ;;
    esac
  done

  local subcmd="${1:-help}"
  if [[ $# -gt 0 ]]; then
    shift
  fi

  case "${subcmd}" in
    init) cmd_init "$@" ;;
    preflight|validate) cmd_preflight "$@" ;;
    up) cmd_up "$@" ;;
    down) cmd_down "$@" ;;
    restart|reload) cmd_restart "$@" ;;
    build) cmd_build "$@" ;;
    migrate) cmd_migrate "$@" ;;
    upgrade) cmd_upgrade "$@" ;;
    status|ps) cmd_status "$@" ;;
    health) cmd_health "$@" ;;
    logs) cmd_logs "$@" ;;
    cli) cmd_cli "$@" ;;
    import-options-quotes) cmd_import_options_quotes "$@" ;;
    backup) cmd_backup "$@" ;;
    restore) cmd_restore "$@" ;;
    help) usage ;;
    *) die "Unknown command '${subcmd}'. Run './scripts/scalper-deploy.sh --help' for usage." ;;
  esac
}

main "$@"
