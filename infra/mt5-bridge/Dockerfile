# Self-contained MetaTrader 5 Desktop UI (Wine + Xvfb + noVNC) & HTTPS/WSS Bridge Host.
# Build from repo root:
#   docker compose -f docker-compose.yml -f docker-compose.dev.yml --profile mt5 up -d --build mt5-bridge
#
# Note: MetaQuotes' terminal64.exe and the MetaTrader5 Python C-extension are win_amd64 binaries,
# so this image targets linux/amd64. Using Debian bookworm's wine 8.0 avoids Wine 9+ 16KB
# KernelPageSize assertions on Apple Silicon Linux VMs while working natively on x86_64 hosts.

FROM --platform=linux/amd64 debian:bookworm-slim

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN dpkg --add-architecture i386 \
    && apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        cabextract \
        curl \
        fonts-dejavu-core \
        fonts-liberation \
        fonts-wine \
        gnupg \
        novnc \
        openbox \
        openssl \
        procps \
        python3 \
        python3-pip \
        python3-venv \
        tini \
        unzip \
        websockify \
        wine \
        wine32 \
        wine64 \
        winbind \
        x11-utils \
        x11-xserver-utils \
        x11vnc \
        xterm \
        xvfb \
    && rm -rf /var/lib/apt/lists/*

# Isolated modern FastAPI + Pydantic v2 runtime for bridge_server.py (:8443)
RUN python3 -m venv /opt/bridge-venv \
    && /opt/bridge-venv/bin/pip install --no-cache-dir \
        "fastapi>=0.115,<1.0" \
        "pydantic>=2.9,<3.0" \
        "uvicorn>=0.32,<1.0" \
        "websockets>=13.0,<16.0"

# Cache official Windows Python 3.11.9 NuGet archive (pure zip extraction, no fragile MSI/WiX GUI under Wine)
# plus get-pip.py so Wine prefix bootstrap installs the MetaTrader5 IPC wheel cleanly.
RUN mkdir -p /opt/installers /opt/mt5-bridge /data /tls /tmp/.X11-unix \
    && chmod 1777 /tmp/.X11-unix \
    && curl -fsSL "https://www.nuget.org/api/v2/package/python/3.11.9" \
        -o /opt/installers/python-3.11.9-win64.nupkg \
    && curl -fsSL "https://bootstrap.pypa.io/get-pip.py" \
        -o /opt/installers/get-pip.py

# Auto-redirect http://127.0.0.1:6080/ directly into the auto-connecting, auto-scaling noVNC viewer
RUN printf '%s\n' \
    '<!doctype html><html><head><meta charset="utf-8">' \
    '<meta http-equiv="refresh" content="0; url=vnc.html?autoconnect=true&amp;resize=scale">' \
    '<title>Scalper MT5 Desktop UI (noVNC)</title></head>' \
    '<body style="background:#0f172a;color:#e2e8f0;font-family:sans-serif;padding:2rem">' \
    'Redirecting to <a style="color:#38bdf8" href="vnc.html?autoconnect=true&amp;resize=scale">MetaTrader 5 Desktop UI</a>…' \
    '</body></html>' > /usr/share/novnc/index.html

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
  CMD /opt/bridge-venv/bin/python -c "import ssl, urllib.request; ctx = ssl._create_unverified_context(); urllib.request.urlopen('https://127.0.0.1:8443/health', context=ctx, timeout=3)"

ENTRYPOINT ["/opt/mt5-bridge/entrypoint.sh"]
