#!/usr/bin/env bash
set -euo pipefail

if [[ -z "${MT5_BRIDGE_TOKEN:-}" || "${#MT5_BRIDGE_TOKEN}" -lt 16 ]]; then
  echo "FATAL: MT5_BRIDGE_TOKEN must be set (>= 16 characters) in your environment." >&2
  exit 1
fi

if [[ -z "${MT5_VNC_PASSWORD:-}" || "${#MT5_VNC_PASSWORD}" -lt 8 ]]; then
  echo "FATAL: MT5_VNC_PASSWORD must be set (>= 8 characters) to protect the noVNC MT5 desktop." >&2
  exit 1
fi

export DISPLAY=":99"
export WINEPREFIX="/data/wine"
export WINEARCH="win64"
export WINEDEBUG="-all"
mkdir -p /data/wine /data/bridge /tls

# 1. Generate internal ECDSA P-256 TLS certificate + CA bundle if not already provisioned
if [[ ! -s /tls/mt5-bridge.crt || ! -s /tls/mt5-bridge.key ]]; then
  echo "[mt5-bridge] Generating internal TLS certificate (SAN: DNS:mt5-bridge, DNS:localhost, IP:127.0.0.1)..."
  openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 \
    -days 825 -nodes \
    -keyout /tls/mt5-bridge.key \
    -out /tls/mt5-bridge.crt \
    -subj "/CN=mt5-bridge" \
    -addext "subjectAltName=DNS:mt5-bridge,DNS:localhost,IP:127.0.0.1"
  chmod 600 /tls/mt5-bridge.key
  chmod 644 /tls/mt5-bridge.crt
fi
cp -f /tls/mt5-bridge.crt /tls/mt5-bridge-ca.pem
chmod 644 /tls/mt5-bridge-ca.pem

# 2. Start virtual X11 display, window manager, password-protected x11vnc (loopback), and noVNC
rm -f /tmp/.X99-lock
Xvfb :99 -screen 0 "${MT5_SCREEN_GEOMETRY:-1366x768x24}" -ac +extension GLX +render -noreset &
sleep 1
openbox-session >/dev/null 2>&1 &

VNC_PASS_FILE="/tmp/x11vnc.pass"
x11vnc -storepasswd "${MT5_VNC_PASSWORD}" "${VNC_PASS_FILE}" >/dev/null 2>&1
chmod 600 "${VNC_PASS_FILE}"
x11vnc -display :99 -rfbauth "${VNC_PASS_FILE}" -localhost -rfbport 5900 -forever -shared -bg >/dev/null 2>&1
websockify --web=/usr/share/novnc 0.0.0.0:6080 127.0.0.1:5900 >/dev/null 2>&1 &
export MT5_NOVNC_READY="1"

# 3. Bootstrap Windows Python + MetaTrader5 package & MT5 Terminal inside persistent /data/wine
WIN_PY_DIR="${WINEPREFIX}/drive_c/Python311"
MT5_EXE="${WINEPREFIX}/drive_c/Program Files/MetaTrader 5/terminal64.exe"
export MT5_TERMINAL_PATH="C:\\Program Files\\MetaTrader 5\\terminal64.exe"

bootstrap_wine_stack() {
  wineboot --init >/dev/null 2>&1 || true
  if [[ ! -f "${WIN_PY_DIR}/python.exe" && -f "/opt/installers/python-win64.exe" ]]; then
    echo "[mt5-bridge] Installing Windows Python 3.11 into persistent Wine prefix..."
    wine /opt/installers/python-win64.exe /quiet InstallAllUsers=1 PrependPath=1 TargetDir="C:\\Python311" || true
    wine "${WIN_PY_DIR}/python.exe" -m pip install --no-warn-script-location MetaTrader5 || true
  fi

  if [[ ! -f "${MT5_EXE}" ]]; then
    echo "[mt5-bridge] Downloading official MetaTrader 5 installer (mt5setup.exe)..."
    curl -fsSL "https://download.mql5.com/cdn/web/metaquotes.software.corp/mt5/mt5setup.exe" -o /data/mt5setup.exe || true
    if [[ -s /data/mt5setup.exe ]]; then
      echo "[mt5-bridge] Launching MT5 installer inside noVNC display (:99)..."
      wine /data/mt5setup.exe /auto &
    fi
  fi

  while true; do
    if [[ -f "${MT5_EXE}" ]] && ! pgrep -f "terminal64.exe" >/dev/null 2>&1; then
      echo "[mt5-bridge] Starting MetaTrader 5 terminal64.exe on display :99..."
      wine "${MT5_EXE}" /portable &
    fi
    if [[ -f "${WIN_PY_DIR}/python.exe" ]] && ! pgrep -f "wine_mt5_worker.py" >/dev/null 2>&1; then
      echo "[mt5-bridge] Starting Wine MetaTrader5 IPC worker on 127.0.0.1:18861..."
      wine "${WIN_PY_DIR}/python.exe" "Z:\\opt\\mt5-bridge\\wine_mt5_worker.py" &
    fi
    sleep 10
  done
}

bootstrap_wine_stack &

# 4. Run native Linux Python 3.12 FastAPI HTTPS + WSS Bridge on :8443
export MT5_BRIDGE_ORDERS_DB="/data/bridge/bridge_orders.db"
echo "[mt5-bridge] Starting HTTPS/WSS Bridge API on 0.0.0.0:8443 (noVNC UI on :6080)..."
exec python3 -m uvicorn bridge_server:create_mt5_bridge_app \
  --factory \
  --app-dir /opt/mt5-bridge \
  --host 0.0.0.0 \
  --port 8443 \
  --ssl-keyfile /tls/mt5-bridge.key \
  --ssl-certfile /tls/mt5-bridge.crt
