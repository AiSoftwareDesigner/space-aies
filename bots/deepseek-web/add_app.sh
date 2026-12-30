#!/bin/bash
# Usage: add_app.sh <app> [acct]   e.g. add_app.sh deepseek-web1 acct1
# Prompts for the Slack app's xapp- and xoxb- tokens, writes apps/<app>/{app,bot}.token (600),
# maps app -> DeepSeek account in config.json, enables + starts openab-deepseekweb@<app>.
set -euo pipefail
export XDG_RUNTIME_DIR="/run/user/$(id -u)"
export DBUS_SESSION_BUS_ADDRESS="unix:path=${XDG_RUNTIME_DIR}/bus"
APP="${1:-deepseek-web1}"; ACCT="${2:-acct1}"
[[ "$APP" =~ ^[a-z0-9][a-z0-9_-]{0,30}$ && "$ACCT" =~ ^[a-z0-9][a-z0-9_-]{0,30}$ ]] || { echo "用法: $0 <app> [账号]（如 deepseek-web1 acct1）" >&2; exit 2; }
cd "$(dirname "$0")"; D="apps/$APP"; mkdir -p "$D"; chmod 700 apps "$D"
A="${3:-}"
B="${4:-}"
if [ -z "$A" ]; then
    read -rsp "粘贴 $APP 的 App-Level Token (xapp-...): " A; echo
fi
if [ -z "$B" ]; then
    read -rsp "粘贴 $APP 的 Bot Token (xoxb-...): " B; echo
fi
[[ "$A" == xapp-* ]] || { echo "App-Level Token 应以 xapp- 开头" >&2; exit 3; }
[[ "$B" == xoxb-* ]] || { echo "Bot Token 应以 xoxb- 开头" >&2; exit 3; }
umask 077; printf '%s\n' "$A" > "$D/app.token"; printf '%s\n' "$B" > "$D/bot.token"; chmod 600 "$D"/*.token
python3 - "$APP" "$ACCT" <<'PY'
import sys, gpool as P
c = P.load_config(); app, acct = sys.argv[1], sys.argv[2]
if acct not in [a["name"] for a in c["accounts"]]:
    c["accounts"].append({"name": acct, "enabled": True, "note": ""})
others = P.owners(c, P.read_status(), acct) - {app}
if others and acct not in c["shared"]:
    sys.exit(f"{acct} 已被 {','.join(sorted(others))} 使用；换一个账号，或先 accounts.py share {acct}")
c["bindings"][app] = acct
c["apps"].setdefault(app, {"model": "DeepSeek-R1 (深度思考)", "strength": "high"})
P.save_config(c)
PY
systemctl --user daemon-reload
systemctl --user enable --now "openab-deepseekweb@$APP"
sleep 3; systemctl --user is-active "openab-deepseekweb@$APP" || true
echo "完成。若还没登录 DeepSeek，请运行: $(pwd)/login.sh $ACCT ；然后在频道 /invite @$APP 并 @ 它测试。"
