# Native Multi-Arch MetaTrader 5 Desktop UI (Xvfb + Openbox + x11vnc + noVNC) & HTTPS/WSS Bridge Host.
# - On linux/arm64 (Apple Silicon / AWS Graviton / Oracle ARM): runs Xvfb, x11vnc, websockify, and FastAPI
#   100% natively on arm64 and runs win_amd64 terminal64.exe via Hangover Wine 10.2 (FEX WoW64 PE translation),
#   avoiding qemu-x86_64 user-mode ELF emulation (CPU overload + MetaQuotes anti-debugger popup).
# - On linux/amd64 (x86_64 Linux VPS): runs pinned WineHQ Stable 10.0.0.0 natively (avoiding Wine 10.3+/11.0
#   NtQueryInformationProcess anti-debugger false positives).

FROM debian:bookworm-slim

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN set -eux; \
    arch="$(dpkg --print-architecture)"; \
    if [ "${arch}" = "amd64" ]; then \
        dpkg --add-architecture i386; \
    fi; \
    apt-get update; \
    apt-get install -y --no-install-recommends \
        ca-certificates \
        cabextract \
        curl \
        fonts-dejavu-core \
        fonts-liberation \
        gnupg \
        novnc \
        openbox \
        openssl \
        procps \
        python3 \
        python3-pip \
        python3-venv \
        tar \
        tini \
        unzip \
        websockify \
        x11-utils \
        x11-xserver-utils \
        x11vnc \
        xterm \
        xvfb; \
    if [ "${arch}" = "arm64" ]; then \
        mkdir -p /tmp/hangover; \
        curl -fsSL "https://github.com/AndreRH/hangover/releases/download/hangover-10.18/hangover_10.18_debian12_bookworm_arm64.tar" \
            -o /tmp/hangover/hangover.tar; \
        tar -xf /tmp/hangover/hangover.tar -C /tmp/hangover; \
        apt-get install -y --no-install-recommends \
            /tmp/hangover/hangover-wine_*.deb \
            /tmp/hangover/hangover-libwow64fex_*.deb \
            /tmp/hangover/hangover-libarm64ecfex_*.deb \
            /tmp/hangover/hangover-wowbox64_*.deb; \
        rm -rf /tmp/hangover; \
    elif [ "${arch}" = "amd64" ]; then \
        mkdir -pm755 /etc/apt/keyrings; \
        curl -fsSL "https://dl.winehq.org/wine-builds/winehq.key" -o /etc/apt/keyrings/winehq-archive.key; \
        curl -fsSL "https://dl.winehq.org/wine-builds/debian/dists/bookworm/winehq-bookworm.sources" \
            -o /etc/apt/sources.list.d/winehq-bookworm.sources; \
        apt-get update; \
        apt-get install -y --install-recommends \
            winbind \
            "wine-stable-i386:i386=10.0.0.0~bookworm-1" \
            "wine-stable-amd64=10.0.0.0~bookworm-1" \
            "wine-stable=10.0.0.0~bookworm-1" \
            "winehq-stable=10.0.0.0~bookworm-1"; \
    else \
        echo "Unsupported architecture: ${arch}" >&2; \
        exit 1; \
    fi; \
    rm -rf /var/lib/apt/lists/*

# Isolated modern FastAPI + Pydantic v2 runtime for bridge_server.py (:8443)
RUN python3 -m venv /opt/bridge-venv \
    && /opt/bridge-venv/bin/pip install --no-cache-dir \
        "fastapi>=0.115,<1.0" \
        "pydantic>=2.9,<3.0" \
        "uvicorn>=0.32,<1.0" \
        "websockets>=13.0,<16.0"

# Cache official Windows Python 3.11.9 NuGet archive + pre-fetched win_amd64 cp311 wheels for MetaTrader5
RUN mkdir -p /opt/installers/win_wheels /opt/mt5-bridge /data /tls /tmp/.X11-unix \
    && chmod 1777 /tmp/.X11-unix \
    && curl -fsSL "https://www.nuget.org/api/v2/package/python/3.11.9" \
        -o /opt/installers/python-3.11.9-win64.nupkg \
    && /opt/bridge-venv/bin/pip download \
        --platform win_amd64 \
        --python-version 311 \
        --only-binary=:all: \
        -d /opt/installers/win_wheels \
        "numpy<2" \
        "MetaTrader5"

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

HEALTHCHECK --interval=15s --timeout=5s --start-period=20s --retries=5 \
  CMD /opt/bridge-venv/bin/python -c "import ssl, urllib.request; ctx = ssl._create_unverified_context(); urllib.request.urlopen('https://127.0.0.1:8443/health', context=ctx, timeout=3)"

ENTRYPOINT ["/opt/mt5-bridge/entrypoint.sh"]
