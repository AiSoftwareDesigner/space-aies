#!/usr/bin/env bash
set -euo pipefail
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
echo "[installer] Checking AI Group Chat runtime dependencies in $ROOT_DIR ..."

PY="${PYTHON_BIN:-$(command -v python3 || true)}"
if [ -z "$PY" ]; then
  echo "[installer] Installing python3..."
  sudo apt-get update -y && sudo apt-get install -y python3 python3-pip python3-venv curl sqlite3
  PY="$(command -v python3)"
fi

"$PY" -m pip install --user -q --upgrade aiohttp pyotp cryptography websockets playwright ||   "$PY" -m pip install --break-system-packages -q --upgrade aiohttp pyotp cryptography websockets playwright || true

if ! "$PY" - <<'PYCHECK' 2>/dev/null
import pathlib
from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    exe = p.chromium.executable_path
    assert pathlib.Path(exe).exists() or pathlib.Path("/usr/bin/google-chrome").exists()
PYCHECK
then
  echo "[installer] Installing Playwright Chromium browser..."
  "$PY" -m playwright install chromium || true
fi

if ! command -v node >/dev/null 2>&1 || ! command -v npm >/dev/null 2>&1; then
  echo "[installer] Node.js/npm missing — please install Node >= 18 to build frontend." >&2
else
  if [ -d "$ROOT_DIR/ui/frontend" ]; then
    echo "[installer] Building frontend UI bundle..."
    (cd "$ROOT_DIR/ui/frontend" && npm install --no-audit --no-fund && npm run build)
  fi
fi

mkdir -p "$HOME/.config/systemd/user" "$ROOT_DIR/state"
if [ -f "$ROOT_DIR/ui/aigroupchat-ui.service" ]; then
  cp "$ROOT_DIR/ui/aigroupchat-ui.service" "$HOME/.config/systemd/user/aigroupchat-ui.service"
fi
if [ -f "$HOME/.config/systemd/user/aigroupchat-ui.service" ]; then
  systemctl --user daemon-reload
  systemctl --user enable --now aigroupchat-ui.service
fi

if command -v loginctl >/dev/null 2>&1; then
  loginctl enable-linger "$USER" 2>/dev/null || true
fi

echo "[installer] Verification summary:"
"$PY" -m unittest discover -s "$ROOT_DIR/ui/tests" -q || true
echo "[installer] Done! Open http://127.0.0.1:8090"
