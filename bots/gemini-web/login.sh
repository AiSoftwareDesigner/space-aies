#!/usr/bin/env bash
# Usage: ./login.sh <acct> [email]
# Launches visible Chrome on DISPLAY=:0, auto-fills stored credentials/2FA when available,
# and waits cleanly for manual login/verification without hiding logs or scanning 88 Chrome profiles.
set -euo pipefail
ACCT="${1:-}"
EMAIL="${2:-}"
[[ "$ACCT" =~ ^[a-z0-9][a-z0-9._:@-]{0,79}$ ]] || { echo "用法: $0 <账号名> [邮箱]" >&2; exit 2; }
DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$DIR"

export DISPLAY="${DISPLAY:-:0}"
if [ -z "${XAUTHORITY:-}" ] && [ -r "/run/user/$(id -u)/gdm/Xauthority" ]; then
  export XAUTHORITY="/run/user/$(id -u)/gdm/Xauthority"
else
  export XAUTHORITY="${XAUTHORITY:-/home/ubuntu/.Xauthority}"
fi
export GEMINIWEB_PROXY="${GEMINIWEB_PROXY:-http://127.0.0.1:7890}"
export PYTHONUNBUFFERED=1

echo "=== 启动 Gemini Web 账号 [$ACCT] 桌面交互登录流程 ==="
echo "使用显示器: $DISPLAY, XAUTHORITY: $XAUTHORITY, 代理: $GEMINIWEB_PROXY"
CMD=(python3 -u "$DIR/auto_login_google.py" login "$ACCT" --headful --wait-manual --timeout 300)
if [ -n "$EMAIL" ]; then
  CMD+=(--email "$EMAIL")
fi
"${CMD[@]}"
