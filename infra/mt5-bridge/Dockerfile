# Self-contained MetaTrader 5 Desktop UI (Wine + Xvfb + noVNC) & HTTPS/WSS Bridge Host.
# Build from repo root:
#   docker compose -f docker-compose.yml -f docker-compose.dev.yml --profile mt5 up -d --build mt5-bridge
#
# Note: MetaQuotes' terminal64.exe and the MetaTrader5 Python C-extension are win_amd64 binaries,
# so this image targets linux/amd64.

FROM --platform=linux/amd64 debian:bookworm-slim

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN dpkg --add-architecture i386 \
    && apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        curl \
        gnupg \
        novnc \
        openbox \
        openssl \
        procps \
        python3 \
        python3-fastapi \
        python3-pydantic \
        python3-uvicorn \
        python3-websockets \
        websockify \
        wine \
        wine32 \
        wine64 \
        winbind \
        x11vnc \
        xvfb \
    && rm -rf /var/lib/apt/lists/*

# Cache official Python 3.11 win_amd64 installer so Wine prefix bootstrap installs MetaTrader5 IPC
RUN mkdir -p /opt/installers /opt/mt5-bridge /data /tls \
    && curl -fsSL "https://www.python.org/ftp/python/3.11.9/python-3.11.9-amd64.exe" \
        -o /opt/installers/python-win64.exe

COPY backend/src/scalper/exchanges/mt5/bridge_server.py /opt/mt5-bridge/bridge_server.py
COPY infra/mt5-bridge/wine_mt5_worker.py /opt/mt5-bridge/wine_mt5_worker.py
COPY infra/mt5-bridge/entrypoint.sh /opt/mt5-bridge/entrypoint.sh

RUN chmod +x /opt/mt5-bridge/entrypoint.sh \
    && useradd --create-home --uid 10001 mt5user \
    && chown -R mt5user:mt5user /opt/mt5-bridge /data /tls

USER mt5user
WORKDIR /opt/mt5-bridge

EXPOSE 6080 8443

HEALTHCHECK --interval=15s --timeout=4s --start-period=25s --retries=5 \
  CMD python3 -c "import ssl, urllib.request; ctx = ssl._create_unverified_context(); urllib.request.urlopen('https://127.0.0.1:8443/health', context=ctx, timeout=3)"

ENTRYPOINT ["/opt/mt5-bridge/entrypoint.sh"]
