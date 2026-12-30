#!/bin/bash
# Usage: ./login.sh <acct> [email]
# Launches visible Chrome on DISPLAY=:0, auto-fills stored credentials/2FA when available,
# and keeps window open for human verification if Cloudflare/CAPTCHA/QR appears.
set -euo pipefail
ACCT="${1:-acct2}"
EMAIL="${2:-}"
DIR="$(cd "$(dirname "$0")" && pwd)"
export DISPLAY="${DISPLAY:-:0}"
if [ -z "${XAUTHORITY:-}" ] && [ -r "/run/user/$(id -u)/gdm/Xauthority" ]; then
  export XAUTHORITY="/run/user/$(id -u)/gdm/Xauthority"
else
  export XAUTHORITY="${XAUTHORITY:-/home/ubuntu/.Xauthority}"
fi
export CHATGPTWEB_PROXY="${CHATGPTWEB_PROXY:-http://127.0.0.1:7890}"
export CHATGPTWEB_USE_CHROME=1
export CHATGPTWEB_BROWSER="${CHATGPTWEB_BROWSER:-patchright}"
export CHATGPTWEB_ALLOW_EXTENSIONS="${CHATGPTWEB_ALLOW_EXTENSIONS:-1}"
echo "=== 启动 ChatGPT 账号 [$ACCT] 桌面交互登录流程 ==="
echo "使用显示器: $DISPLAY, XAUTHORITY: $XAUTHORITY, 代理: $CHATGPTWEB_PROXY"
CMD=(python3 "$DIR/login_google.py" --acct "$ACCT" --headful --wait-manual --timeout 300)
if [ -n "$EMAIL" ]; then
  CMD+=(--email "$EMAIL")
fi
"${CMD[@]}"
