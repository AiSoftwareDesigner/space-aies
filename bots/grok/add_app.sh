#!/bin/bash
# Usage: add_app.sh <name>   e.g. add_app.sh pro1
# Prompts for the app's xapp- (app-level, connections:write) and xoxb- (bot) tokens, writes
# apps/<name>/{app,bot}.token (chmod 600) and enables + starts openab-grokbot@<name>.
set -euo pipefail
NAME="${1:-}"
[[ "$NAME" =~ ^[a-z0-9][a-z0-9_-]{0,30}$ && "$NAME" != main ]] || { echo "用法: $0 <name>（如 pro1；main 用原来的 grokbot-*.token）" >&2; exit 2; }
DIR="$(cd "$(dirname "$0")" && pwd)/apps/$NAME"
mkdir -p "$DIR"; chmod 700 "$DIR"
read -rsp "粘贴 grokbot-$NAME 的 App-Level Token (xapp-...): " APP; echo
read -rsp "粘贴 grokbot-$NAME 的 Bot Token (xoxb-...): " BOT; echo
[[ "$APP" == xapp-* ]] || { echo "App-Level Token 应以 xapp- 开头" >&2; exit 3; }
[[ "$BOT" == xoxb-* ]] || { echo "Bot Token 应以 xoxb- 开头" >&2; exit 3; }
umask 077
printf '%s\n' "$APP" > "$DIR/app.token"; printf '%s\n' "$BOT" > "$DIR/bot.token"
chmod 600 "$DIR"/*.token
systemctl --user daemon-reload
systemctl --user enable --now "openab-grokbot@$NAME"
sleep 6
systemctl --user is-active "openab-grokbot@$NAME"
tail -3 "$DIR/relay.log" 2>/dev/null || true
echo "完成。在频道里 /invite @grokbot-$NAME 后 @ 它测试。"
