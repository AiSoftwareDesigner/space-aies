#!/usr/bin/env bash
# AI Group Chat — Turnkey One-Command Open-Source Deployment Script
# Supports Ubuntu / Debian / Rocky / Arch / WSL2 / rootless Linux servers (x86_64 & ARM64)
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HOST="0.0.0.0"
PORT="${AGUI_PORT:-8090}"
USE_VENV=0
ISOLATED_VENV=0
WITH_PLAYWRIGHT=0
WITH_EASYTIER=0
SKIP_FRONTEND=0
SKIP_TESTS=0
FOREGROUND=0
TRUST_LOCAL=1
NO_AUTH=0

usage() {
  cat <<'EOF'
Usage: ./deploy.sh [options]

Options:
  --host <ADDR>          Bind address for WebUI (default: 0.0.0.0)
  --port <PORT>          Bind port for WebUI (default: 8090 or $AGUI_PORT)
  --venv                 Create/use $ROOT_DIR/.venv (inherits system-site-packages by default)
  --isolated-venv        Create/use a strictly isolated $ROOT_DIR/.venv without system packages
  --no-venv              Use current python3 directly (default; preserves host browser/GUI libs)
  --with-easytier        Auto-install & start userspace EasyTier TCP mesh (no root required)
  --with-playwright      Install Playwright + Chromium for automated browser login flows
  --skip-frontend        Skip npm install & Vite build if ui/frontend/dist already exists
  --skip-tests           Skip post-install unit test verification
  --strict-auth          Require UI token even on localhost / LAN / mesh IPs
  --no-auth              Disable UI token authentication completely (trusted private LAN only)
  --foreground           Run server in foreground instead of registering systemd/background service
  -h, --help             Show this help message
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    --host) HOST="$2"; shift 2 ;;
    --port) PORT="$2"; shift 2 ;;
    --venv) USE_VENV=1; shift ;;
    --isolated-venv) USE_VENV=1; ISOLATED_VENV=1; shift ;;
    --no-venv) USE_VENV=0; shift ;;
    --with-easytier) WITH_EASYTIER=1; shift ;;
    --with-playwright) WITH_PLAYWRIGHT=1; shift ;;
    --skip-frontend) SKIP_FRONTEND=1; shift ;;
    --skip-tests) SKIP_TESTS=1; shift ;;
    --strict-auth) TRUST_LOCAL=0; shift ;;
    --no-auth) NO_AUTH=1; shift ;;
    --foreground) FOREGROUND=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "[deploy] Unknown argument: $1" >&2; usage; exit 1 ;;
  esac
done

# Auto-discover Node/fnm/nvm & ~/.local/bin on non-interactive shells
for cand in "$HOME/.local/bin" "$HOME/.local/share/fnm" "$HOME/.fnm"; do
  [ -d "$cand" ] && export PATH="$cand:$PATH"
done
if command -v fnm >/dev/null 2>&1; then
  eval "$(fnm env 2>/dev/null || true)"
elif [ -s "$HOME/.nvm/nvm.sh" ]; then
  # shellcheck disable=SC1090
  . "$HOME/.nvm/nvm.sh" >/dev/null 2>&1 || true
fi

echo "[deploy] 1/5 Preparing runtime directories in $ROOT_DIR ..."
mkdir -p "$ROOT_DIR/state" "$ROOT_DIR/logs" "$ROOT_DIR/workspace" "$ROOT_DIR/rules" "$ROOT_DIR/config"
for ex_cfg in "$ROOT_DIR"/bots/*/config.example.json; do
  [ -f "$ex_cfg" ] || continue
  target_cfg="${ex_cfg%.example.json}.json"
  if [ ! -f "$target_cfg" ]; then
    cp "$ex_cfg" "$target_cfg"
  fi
done

BASE_PY="${PYTHON_BIN:-$(command -v python3 || true)}"
if [ -z "$BASE_PY" ]; then
  echo "[deploy] python3 not found. Attempting package manager install..."
  if command -v apt-get >/dev/null 2>&1; then
    sudo apt-get update -y && sudo apt-get install -y python3 python3-pip python3-venv curl sqlite3
  elif command -v dnf >/dev/null 2>&1; then
    sudo dnf install -y python3 python3-pip curl sqlite
  else
    echo "[deploy] Error: python3 (>=3.10) is required." >&2
    exit 1
  fi
  BASE_PY="$(command -v python3)"
fi

PY="$BASE_PY"
if [ "$USE_VENV" -eq 1 ]; then
  VENV_FLAGS="--system-site-packages"
  [ "$ISOLATED_VENV" -eq 1 ] && VENV_FLAGS=""
  if [ ! -x "$ROOT_DIR/.venv/bin/python3" ]; then
    echo "[deploy] 2/5 Creating Python virtualenv ($ROOT_DIR/.venv $VENV_FLAGS) ..."
    # shellcheck disable=SC2086
    if "$BASE_PY" -m venv $VENV_FLAGS "$ROOT_DIR/.venv" 2>/dev/null; then
      PY="$ROOT_DIR/.venv/bin/python3"
    else
      echo "[deploy] Note: python3-venv unavailable; falling back to host python3."
      PY="$BASE_PY"
    fi
  else
    PY="$ROOT_DIR/.venv/bin/python3"
  fi
fi

echo "[deploy] Installing Python dependencies from requirements.txt ($PY) ..."
if [ "$PY" = "$ROOT_DIR/.venv/bin/python3" ]; then
  "$PY" -m pip install -q --upgrade pip
  "$PY" -m pip install -q -r "$ROOT_DIR/requirements.txt"
else
  "$PY" -m pip install --user -q -r "$ROOT_DIR/requirements.txt" 2>/dev/null || \
    "$PY" -m pip install --user --break-system-packages -q -r "$ROOT_DIR/requirements.txt"
fi

if [ "$WITH_PLAYWRIGHT" -eq 1 ]; then
  echo "[deploy] Installing Playwright + Chromium ..."
  "$PY" -m pip install -q playwright 2>/dev/null || "$PY" -m pip install --user --break-system-packages -q playwright
  "$PY" -m playwright install chromium
fi

echo "[deploy] 3/5 Checking frontend bundle (ui/frontend/dist) ..."
if [ "$SKIP_FRONTEND" -eq 1 ] && [ -f "$ROOT_DIR/ui/frontend/dist/index.html" ]; then
  echo "[deploy] Reusing existing prebuilt frontend bundle."
elif [ -d "$ROOT_DIR/ui/frontend" ]; then
  if command -v node >/dev/null 2>&1 && command -v npm >/dev/null 2>&1; then
    echo "[deploy] Building React/Vite console bundle ..."
    (cd "$ROOT_DIR/ui/frontend" && npm install --no-audit --no-fund && npm run build)
  elif [ -f "$ROOT_DIR/ui/frontend/dist/index.html" ]; then
    echo "[deploy] Node.js not found, using existing ui/frontend/dist bundle."
  else
    echo "[deploy] Warning: Node.js (>=18) not found and ui/frontend/dist is not built yet." >&2
    echo "[deploy] Install Node.js >= 18 (e.g. https://nodejs.org) and re-run ./deploy.sh to build UI assets." >&2
  fi
fi

AUTH_FLAGS=""
[ "$TRUST_LOCAL" -eq 1 ] && AUTH_FLAGS="$AUTH_FLAGS --trust-local"
[ "$NO_AUTH" -eq 1 ] && AUTH_FLAGS="$AUTH_FLAGS --no-auth"
AUTH_FLAGS="$(echo "$AUTH_FLAGS" | xargs)"

"$PY" "$ROOT_DIR/ui/server.py" --root "$ROOT_DIR" init-auth >/dev/null

if [ "$WITH_EASYTIER" -eq 1 ]; then
  echo "[deploy] Installing & starting userspace EasyTier TCP mesh plugin ..."
  "$PY" - "$ROOT_DIR" <<'PYET'
import pathlib, sys, time
root = pathlib.Path(sys.argv[1])
sys.path.insert(0, str(root / "ui"))
import network_helper as nh
job = nh.start_plugin_install_job(root, "easytier")
jid = job["job_id"]
for _ in range(70):
    st = nh.get_plugin_install_job(jid)
    if st["state"] in ("succeeded", "failed"):
        print("\n".join(st["logs"][-4:]))
        break
    time.sleep(1.0)
nh.switch_or_configure_provider(root, {"provider_id": "easytier", "set_active": True})
PYET
fi

if [ "$SKIP_TESTS" -eq 0 ] && [ -f "$ROOT_DIR/ui/tests/test_network_management.py" ]; then
  echo "[deploy] 4/5 Running automated verification tests ..."
  "$PY" -m unittest "$ROOT_DIR/ui/tests/test_network_management.py" -q
fi

if [ "$FOREGROUND" -eq 1 ]; then
  echo "[deploy] 5/5 Starting AI Group Chat WebUI in foreground on http://${HOST}:${PORT} ..."
  # shellcheck disable=SC2086
  exec "$PY" "$ROOT_DIR/ui/server.py" --root "$ROOT_DIR" --host "$HOST" --port "$PORT" $AUTH_FLAGS serve
fi

echo "[deploy] 5/5 Registering & starting background service ..."
UNIT_TEMPLATE="$ROOT_DIR/systemd/aigroupchat-ui.service.in"
UNIT_DEST="$HOME/.config/systemd/user/aigroupchat-ui.service"
STARTED_MODE="nohup"

if command -v systemctl >/dev/null 2>&1 && systemctl --user show-environment >/dev/null 2>&1; then
  mkdir -p "$HOME/.config/systemd/user"
  sed \
    -e "s|__ROOT_DIR__|$ROOT_DIR|g" \
    -e "s|__PYTHON_BIN__|$PY|g" \
    -e "s|__HOST__|$HOST|g" \
    -e "s|__PORT__|$PORT|g" \
    -e "s|__AUTH_FLAGS__|$AUTH_FLAGS|g" \
    "$UNIT_TEMPLATE" > "$UNIT_DEST"
  systemctl --user daemon-reload
  systemctl --user enable --now aigroupchat-ui.service
  systemctl --user restart aigroupchat-ui.service
  if command -v loginctl >/dev/null 2>&1; then
    loginctl enable-linger "${USER:-$(id -un)}" 2>/dev/null || true
  fi
  STARTED_MODE="systemd --user (aigroupchat-ui.service)"
else
  PID_FILE="$ROOT_DIR/state/aigroupchat-ui.pid"
  if [ -f "$PID_FILE" ] && kill -0 "$(cat "$PID_FILE")" 2>/dev/null; then
    kill "$(cat "$PID_FILE")" 2>/dev/null || true
    sleep 1
  fi
  # shellcheck disable=SC2086
  nohup "$PY" "$ROOT_DIR/ui/server.py" --root "$ROOT_DIR" --host "$HOST" --port "$PORT" $AUTH_FLAGS serve \
    >> "$ROOT_DIR/logs/aigroupchat-ui.stdout.log" 2>&1 &
  echo $! > "$PID_FILE"
  STARTED_MODE="background daemon (PID $(cat "$PID_FILE"), log: logs/aigroupchat-ui.stdout.log)"
fi

for _ in $(seq 1 20); do
  if curl -fsS --max-time 2 "http://127.0.0.1:${PORT}/health" >/dev/null 2>&1; then
    break
  fi
  sleep 0.5
done

LAN_IP="$(ip -4 route get 223.5.5.5 2>/dev/null | awk '{for(i=1;i<=NF;i++) if($i=="src") print $(i+1)}' | head -n1 || true)"
UI_TOKEN="$("$PY" -c "import json,pathlib; p=pathlib.Path('$ROOT_DIR/state/ui_auth.json'); print(json.loads(p.read_text()).get('token','') if p.exists() else '')")"

echo ""
echo "=================================================================="
echo " AI Group Chat Deployed & Running"
echo "------------------------------------------------------------------"
echo " Service Mode : $STARTED_MODE"
echo " Local URL    : http://127.0.0.1:${PORT}"
[ -n "$LAN_IP" ] && echo " LAN URL      : http://${LAN_IP}:${PORT}"
echo " UI Token     : ${UI_TOKEN}"
echo " Worker Join  : Open [网络与组网管理 -> 子节点一键接入指南] in WebUI"
echo "=================================================================="
