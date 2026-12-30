#!/usr/bin/env bash
# Usage: ./login.sh <acct> [email]
# Launches headful Chrome on DISPLAY=:0 with Chrome 145 Sync Data quarantine,
# smart overseas Clash proxy probing, pre-filled email/Google cookies, and
# auto-verification polling until manual login/challenge succeeds.
set -euo pipefail
umask 077
ACCT="${1:-acct1}"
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
export PYTHONUNBUFFERED=1

systemctl --user stop "deepseek-login-$ACCT.service" 2>/dev/null || true

echo "=== 启动 DeepSeek Web 账号 [$ACCT] 桌面交互登录流程 ==="
echo "使用显示器: $DISPLAY, XAUTHORITY: $XAUTHORITY"

(
  sleep 2
  command -v notify-send >/dev/null && notify-send -a "DeepSeek WebBot" "DeepSeek 登录窗口已开启" "已为账号 $ACCT 打开桌面登录窗口，请完成登录/人机验证。" || true
  for _ in {1..10}; do
    WID=$(xdotool search --onlyvisible --class "google-chrome" 2>/dev/null | tail -n 1 || true)
    if [ -n "$WID" ]; then
      xdotool windowactivate "$WID" 2>/dev/null || true
      xdotool windowraise "$WID" 2>/dev/null || true
      xdotool windowfocus "$WID" 2>/dev/null || true
      break
    fi
    sleep 1
  done
) >/dev/null 2>&1 &

CMD=(python3 -u "$DIR/auto_login.py" --acct "$ACCT" --headful --wait-manual --timeout 300)
if [ -n "$EMAIL" ]; then
  CMD+=(--email "$EMAIL")
fi
if [ -n "${DEEPSEEKWEB_PROXY:-}" ] && [ "${DEEPSEEKWEB_PROXY}" != "http://127.0.0.1:7890" ]; then
  CMD+=(--proxy "$DEEPSEEKWEB_PROXY")
fi
"${CMD[@]}"
