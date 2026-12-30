#!/bin/bash
# HARD POLICY: local login/add/relogin needs AGY_ALLOW_LOCAL_LOGIN=1 (ThinkBook captain login). 雷神禁止。勿在 ECS 装浏览器登录。
if [ "${AGY_ALLOW_LOCAL_LOGIN:-}" != "1" ]; then
  echo "FORBIDDEN: set AGY_ALLOW_LOCAL_LOGIN=1 for ThinkBook captain login; tokens seed to ECS." >&2
  echo "禁止：雷神禁止本机登录。ThinkBook 队长登录需 AGY_ALLOW_LOCAL_LOGIN=1；票种子写 ECS；勿在 ECS 装浏览器登录。" >&2
  exit 1
fi
# No-terminal variant: same flow as add-account.sh, run in the background, log to state/add-account.log.
# Chrome opens the Google account chooser; the auth code is picked up automatically.
DIR="$(cd "$(dirname "$0")" && pwd)"; cd "$DIR"
LOG="$DIR/state/add-account.log"; mkdir -p "$DIR/state"
{
  export DISPLAY="${DISPLAY:-:0}" XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
  export DBUS_SESSION_BUS_ADDRESS="${DBUS_SESSION_BUS_ADDRESS:-unix:path=$XDG_RUNTIME_DIR/bus}"
  export https_proxy="${https_proxy:-http://127.0.0.1:7890}" http_proxy="${http_proxy:-http://127.0.0.1:7890}" all_proxy="${all_proxy:-http://127.0.0.1:7890}"
  export AGY_LOGIN_TIMEOUT="${AGY_LOGIN_TIMEOUT:-900}"
  echo "== $(date '+%F %T') start"; python3 accounts.py status
  ACCT="$(python3 accounts.py _new)"; echo "== new $ACCT"
  python3 login_pty.py "$ACCT" < /dev/null
  python3 accounts.py _finish "$ACCT"; echo "== $(date '+%F %T') done"; python3 accounts.py status
} > "$LOG" 2>&1
