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
export WINEDEBUG="${MT5_WINEDEBUG:-err+seh,err+module}"
export WINEDLLOVERRIDES="mscoree,mshtml="
export MT5_BOOTSTRAP_STATUS_FILE="/data/bridge/bootstrap_status.json"
mkdir -p /data/wine /data/bridge /tls /tmp/.X11-unix 2>/dev/null || true

write_bootstrap_status() {
  local stage="$1"
  local message="$2"
  local term_running="${3:-false}"
  /opt/bridge-venv/bin/python -c '
import json, os, sys
p = os.environ["MT5_BOOTSTRAP_STATUS_FILE"]
payload = {"stage": sys.argv[1], "message": sys.argv[2], "terminal_running": sys.argv[3] == "true"}
with open(p, "w", encoding="utf-8") as fh:
    json.dump(payload, fh)
' "${stage}" "${message}" "${term_running}" || true
}

write_bootstrap_status "starting" "Initializing virtual X11 desktop and TLS bridge..." "false"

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

# 2. Start virtual X11 display, Openbox window manager, password-protected x11vnc, and noVNC
rm -f /tmp/.X99-lock /tmp/.X11-unix/X99
Xvfb :99 -screen 0 "${MT5_SCREEN_GEOMETRY:-1366x768x24}" -ac +extension GLX +render -noreset &
for _ in {1..20}; do
  if xdpyinfo -display :99 >/dev/null 2>&1; then
    break
  fi
  sleep 0.25
done
xsetroot -display :99 -solid "#0f172a" >/dev/null 2>&1 || true
openbox >/dev/null 2>&1 &

VNC_PASS_FILE="/tmp/x11vnc.pass"
x11vnc -storepasswd "${MT5_VNC_PASSWORD}" "${VNC_PASS_FILE}" >/dev/null 2>&1
chmod 600 "${VNC_PASS_FILE}"
x11vnc -display :99 -rfbauth "${VNC_PASS_FILE}" -localhost -rfbport 5900 -forever -shared -noxdamage -noxfixes -bg >/dev/null 2>&1
websockify --web=/usr/share/novnc 0.0.0.0:6080 127.0.0.1:5900 >/dev/null 2>&1 &
export MT5_NOVNC_READY="1"

# 3. Bootstrap Windows Python 3.11 (NuGet unpack) + MetaTrader5 IPC & MT5 Terminal inside /data/wine
WIN_PY_DIR="${WINEPREFIX}/drive_c/Python311"
MT5_EXE="${WINEPREFIX}/drive_c/Program Files/MetaTrader 5/terminal64.exe"
export MT5_TERMINAL_PATH="C:\\Program Files\\MetaTrader 5\\terminal64.exe"

show_desktop_banner() {
  local msg="$1"
  pkill -f "xmessage" >/dev/null 2>&1 || true
  xmessage -display :99 -center -title "Scalper Managed MT5 Desktop" \
    -bg "#1e293b" -fg "#f8fafc" -buttons "Dismiss:0" -timeout 120 "${msg}" >/dev/null 2>&1 &
}

bootstrap_wine_stack() {
  set +e
  local rosetta_blocked="0"
  chmod -R u+rwX "${WINEPREFIX}" 2>/dev/null || true
  if grep -qi "VirtualApple" /proc/cpuinfo 2>/dev/null && [[ -e /proc/1 ]]; then
    echo "[mt5-bridge] NOTE: If running under Linux Rosetta 2 binfmt on Apple Silicon, switch x86_64 binfmt to QEMU via:"
    echo "[mt5-bridge]   podman machine ssh 'echo -1 | sudo tee /proc/sys/fs/binfmt_misc/rosetta && sudo /usr/lib/systemd/systemd-binfmt /etc/binfmt.d/qemu-x86_64-static.conf'"
  fi

  write_bootstrap_status "wine_init" "Initializing 64-bit Wine prefix (/data/wine)..." "false"
  show_desktop_banner "Scalper MT5 Desktop is initializing Wine, Windows Python 3.11, and MetaTrader 5. This window will close automatically once MetaTrader 5 launches (first boot takes ~1-3 minutes)."
  wineboot --init || true

  if [[ ! -f "${WIN_PY_DIR}/python.exe" || ! -f "${WIN_PY_DIR}/python311.dll" ]] && [[ -f "/opt/installers/python-3.11.9-win64.nupkg" ]]; then
    echo "[mt5-bridge] Unpacking Windows Python 3.11.9 into ${WIN_PY_DIR}..."
    write_bootstrap_status "python_install" "Unpacking Windows Python 3.11 and installing MetaTrader5 IPC package..." "false"
    chmod -R u+rwX "${WIN_PY_DIR}" 2>/dev/null || true
    local py_stage="/data/bridge/.py_nuget_stage"
    rm -rf "${py_stage}" "${WIN_PY_DIR}"
    mkdir -p "${py_stage}" "${WINEPREFIX}/drive_c"
    unzip -q /opt/installers/python-3.11.9-win64.nupkg "tools/*" -d "${py_stage}"
    chmod -R u+rwX "${py_stage}"
    mv "${py_stage}/tools" "${WIN_PY_DIR}"
    chmod -R u+rwX "${WIN_PY_DIR}"
    rm -rf "${py_stage}"
  fi

  if [[ -f "${WIN_PY_DIR}/python.exe" && ! -d "${WIN_PY_DIR}/Lib/site-packages/MetaTrader5" ]]; then
    echo "[mt5-bridge] Bootstrapping pip + numpy<2 + MetaTrader5 wheel under Wine..."
    if [[ ! -d "${WIN_PY_DIR}/Lib/site-packages/pip" ]]; then
      script -qfc "wine \"${WIN_PY_DIR}/python.exe\" \"Z:\\\\opt\\\\installers\\\\get-pip.py\" --no-warn-script-location" /dev/null || true
    fi
    script -qfc "wine \"${WIN_PY_DIR}/python.exe\" -m pip install --no-cache-dir --prefer-binary --no-warn-script-location \"numpy<2\" MetaTrader5" /dev/null || true
    chmod -R u+rwX "${WIN_PY_DIR}" 2>/dev/null || true
  fi

  if [[ ! -f "${MT5_EXE}" ]]; then
    write_bootstrap_status "mt5_install" "Downloading and running official MetaTrader 5 installer (mt5setup.exe) inside noVNC (:99)..." "false"
    if [[ ! -s /data/mt5setup.exe ]]; then
      echo "[mt5-bridge] Downloading official MetaTrader 5 installer (mt5setup.exe)..."
      curl -fsSL "https://download.mql5.com/cdn/web/metaquotes.software.corp/mt5/mt5setup.exe" -o /data/mt5setup.exe || true
    fi
    if [[ -s /data/mt5setup.exe ]]; then
      echo "[mt5-bridge] Launching MetaTrader 5 installer (/data/mt5setup.exe /auto) on display :99..."
      pkill -f "xmessage" >/dev/null 2>&1 || true
      if ! wine /data/mt5setup.exe /auto >/tmp/mt5setup.log 2>&1; then
        if grep -q "Got unexpected trap 0" /tmp/mt5setup.log 2>/dev/null; then
          rosetta_blocked="1"
          local rmsg="Apple Rosetta 2 binfmt trapped on MetaQuotes 64-bit Windows SEH packer (trap 0). Switch Podman VM x86_64 binfmt to QEMU via: podman machine ssh 'echo -1 | sudo tee /proc/sys/fs/binfmt_misc/rosetta && sudo /usr/lib/systemd/systemd-binfmt /etc/binfmt.d/qemu-x86_64-static.conf' and restart mt5-bridge (or deploy on an x86_64 Linux host)."
          echo "[mt5-bridge] ERROR: ${rmsg}" >&2
          write_bootstrap_status "emulator_trap" "${rmsg}" "false"
          show_desktop_banner "${rmsg}"
        else
          echo "[mt5-bridge] WARNING: mt5setup.exe exited non-zero; tail of /tmp/mt5setup.log:" >&2
          tail -n 20 /tmp/mt5setup.log >&2 || true
        fi
      fi
    fi
  fi

  while true; do
    if [[ -f "${MT5_EXE}" ]]; then
      pkill -f "xmessage" >/dev/null 2>&1 || true
      if ! pgrep -f "terminal64.exe" >/dev/null 2>&1; then
        echo "[mt5-bridge] Starting MetaTrader 5 terminal64.exe on display :99..."
        wine "${MT5_EXE}" /portable >/tmp/mt5_terminal.log 2>&1 &
        sleep 3
      fi
      write_bootstrap_status "ready" "MetaTrader 5 terminal is running on noVNC (:6080)." "true"
    elif [[ "${rosetta_blocked}" == "0" ]] && pgrep -f "mt5setup.exe" >/dev/null 2>&1; then
      write_bootstrap_status "mt5_installing" "MetaTrader 5 installer is downloading platform components inside noVNC (:6080)..." "false"
    fi

    if [[ -f "${WIN_PY_DIR}/python.exe" && -f "${MT5_EXE}" ]] && ! pgrep -f "wine_mt5_worker.py" >/dev/null 2>&1; then
      echo "[mt5-bridge] Starting Wine MetaTrader5 IPC worker on 127.0.0.1:18861..."
      tail -f /dev/null | script -qfc "wine \"${WIN_PY_DIR}/python.exe\" \"Z:\\\\opt\\\\mt5-bridge\\\\wine_mt5_worker.py\"" /tmp/wine_mt5_worker.log >/dev/null 2>&1 &
    fi
    sleep 10
  done
}

bootstrap_wine_stack &

# 4. Run native Linux Python 3.12 FastAPI HTTPS + WSS Bridge on :8443
export MT5_BRIDGE_ORDERS_DB="/data/bridge/bridge_orders.db"
echo "[mt5-bridge] Starting HTTPS/WSS Bridge API on 0.0.0.0:8443 (noVNC UI on :6080)..."
exec /opt/bridge-venv/bin/python -m uvicorn bridge_server:create_mt5_bridge_app \
  --factory \
  --app-dir /opt/mt5-bridge \
  --host 0.0.0.0 \
  --port 8443 \
  --ssl-keyfile /tls/mt5-bridge.key \
  --ssl-certfile /tls/mt5-bridge.crt
