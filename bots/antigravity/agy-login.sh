#!/bin/bash
# HARD POLICY: local login/add/relogin needs AGY_ALLOW_LOCAL_LOGIN=1 (ThinkBook captain login). 雷神禁止。勿在 ECS 装浏览器登录。
if [ "${AGY_ALLOW_LOCAL_LOGIN:-}" != "1" ]; then
  echo "FORBIDDEN: set AGY_ALLOW_LOCAL_LOGIN=1 for ThinkBook captain login; tokens seed to ECS." >&2
  echo "禁止：雷神禁止本机登录。ThinkBook 队长登录需 AGY_ALLOW_LOCAL_LOGIN=1；票种子写 ECS；勿在 ECS 装浏览器登录。" >&2
  exit 1
fi
# Sign a Google account into an isolated Antigravity CLI home: ./agy-login.sh <acct>
# Uses HOME=agy/homes/<acct> and a dedicated Chrome --user-data-dir=agy/chrome-profiles/<acct>.
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
# Wire CF-OK Clash + google_connect :8899 (+ optional residential :18899)
source "$DIR/ensure_login_proxies.sh"
# Destroy metered residential tunnel on exit (SOP zero-leak).
if [ "${AGY_RESIDENTIAL:-0}" = "1" ]; then
  trap '"$DIR/stop_residential_tunnel.sh" || true' EXIT
fi

ACCT="${1:?usage: agy-login.sh <acct>}"
cd "$DIR"
python3 -c "import pool,sys; a=pool.account(pool.load_config(),'$ACCT'); sys.exit(0 if a and a.get('mode')!='system' else 1)" \
  || { echo "先运行: $DIR/accounts.py add $ACCT   (acct1 用的是原 keyring 登录，不需要这个脚本)"; exit 1; }
H="$(python3 -c "import pool; print(pool.prepare_home('$ACCT'))")"
CHROME_DIR="$(python3 "$DIR/chrome_profile.py" "$ACCT")"
export https_proxy="${https_proxy:-http://127.0.0.1:7890}" http_proxy="${http_proxy:-http://127.0.0.1:7890}" all_proxy="${all_proxy:-http://127.0.0.1:7890}"
echo "== 登录 Antigravity 账号 $ACCT (HOME=$H) =="
echo "== Chrome 持久目录: $CHROME_DIR =="
echo "推荐用: python3 $DIR/login_pty.py $ACCT   （会自动用该 Chrome 目录打开 OAuth）"
echo "或继续下方交互式 agy（若弹浏览器，请确认用的是上述 user-data-dir）。"
mkdir -p -m 700 "$H/.run"; cd "$H"
# Prefer login_pty which is wired to chrome_profile
if [ "${AGY_LOGIN_PTY:-1}" = "1" ]; then
  exec python3 "$DIR/login_pty.py" "$ACCT"
fi
env -u DBUS_SESSION_BUS_ADDRESS -u GNOME_KEYRING_CONTROL XDG_RUNTIME_DIR="$H/.run" HOME="$H" \
  "$HOME/.local/bin/agy" || true
echo "== 检查 $ACCT =="
python3 "$DIR/accounts.py" check "$ACCT"
