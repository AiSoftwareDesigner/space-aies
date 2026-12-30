#!/usr/bin/env bash
set -euo pipefail
UD="${1:?user-data-dir}"
PORT="${2:?port}"
URL="${3:-about:blank}"
export DISPLAY="${DISPLAY:-:0}"
export XAUTHORITY="${XAUTHORITY:-/run/user/1000/gdm/Xauthority}"
export XMODIFIERS="@im=none"
loginctl unlock-session 2 >/dev/null 2>&1 || true
mkdir -p "$UD"
rm -f "$UD/SingletonLock" "$UD/SingletonSocket" "$UD/SingletonCookie" 2>/dev/null || true
CHROME=/usr/bin/google-chrome
BYPASS="*.codebuddy.ai,*.codebuddy.com,*.workbuddy.ai,<local>"
exec "$CHROME" \
  --no-sandbox \
  --disable-dev-shm-usage \
  --disable-gpu \
  --use-gl=swiftshader \
  --disable-software-rasterizer \
  --ozone-platform=x11 \
  --remote-debugging-port="$PORT" \
  --remote-debugging-address=127.0.0.1 \
  --remote-allow-origins=* \
  --user-data-dir="$UD" \
  --no-first-run \
  --no-default-browser-check \
  --hide-crash-restore-bubble \
  --password-store=basic \
  --use-mock-keychain \
  --window-size=1280,900 \
  --proxy-server="${HTTPS_PROXY:-http://127.0.0.1:7890}" \
  --proxy-bypass-list="$BYPASS" \
  "$URL"
