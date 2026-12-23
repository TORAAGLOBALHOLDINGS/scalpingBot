# syntax=docker/dockerfile:1.7
# Multi-stage build: dependencies resolved with uv from the lockfile, runtime is
# a slim image running as an unprivileged user.

FROM python:3.12-slim-bookworm AS builder
COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-project
COPY src ./src
COPY README.md ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev

FROM python:3.12-slim-bookworm AS runtime
RUN apt-get update \
 && apt-get install -y --no-install-recommends libgomp1 \
 && rm -rf /var/lib/apt/lists/* \
 && groupadd --system --gid 10001 scalper \
 && useradd --system --uid 10001 --gid scalper --no-create-home --shell /usr/sbin/nologin scalper
WORKDIR /app
RUN mkdir -p /app/artifacts/models /tls && chown -R scalper:scalper /app/artifacts /tls
COPY --from=builder --chown=scalper:scalper /app/.venv /app/.venv
COPY --chown=scalper:scalper src ./src
COPY --chown=scalper:scalper alembic ./alembic
COPY --chown=scalper:scalper alembic.ini ./
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1
USER scalper
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=3s --start-period=10s --retries=3 \
  CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health/live', timeout=2).status == 200 else 1)"]
CMD ["sh", "-c", "exec uvicorn scalper.api.main:app --host 0.0.0.0 --port 8000 --proxy-headers --forwarded-allow-ips \"${SCALPER_TRUSTED_PROXIES:-127.0.0.1}\" --no-server-header --no-access-log"]
