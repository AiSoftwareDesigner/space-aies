#!/bin/bash
# HARD POLICY: local login/add/relogin needs AGY_ALLOW_LOCAL_LOGIN=1 (ThinkBook captain login). 雷神禁止。勿在 ECS 装浏览器登录。
DIR="$(cd "$(dirname "$0")" && pwd)"
if [ "${AGY_ALLOW_LOCAL_LOGIN:-}" != "1" ]; then
  ACCT="${1:-}"
  if [ -n "$ACCT" ] && [ -f "$DIR/bin/auto_add_and_seed.py" ]; then
    exec python3 "$DIR/bin/auto_add_and_seed.py" --acct "$ACCT"
  fi
  echo "FORBIDDEN: set AGY_ALLOW_LOCAL_LOGIN=1 for ThinkBook captain login; tokens seed to ECS." >&2
  echo "禁止：雷神禁止本机登录。ThinkBook 队长登录需 AGY_ALLOW_LOCAL_LOGIN=1；票种子写 ECS；勿在 ECS 装浏览器登录。" >&2
  exit 1
fi
# Safe Antigravity re-login: never leave an account without a token on failure.
# Usage: relogin-safe.sh <acct>
set -u
DIR="$(cd "$(dirname "$0")" && pwd)"
# Wire CF-OK Clash + google_connect :8899 (+ optional residential :18899)
source "$DIR/ensure_login_proxies.sh"
# Destroy metered residential tunnel on exit (SOP zero-leak).
if [ "${AGY_RESIDENTIAL:-0}" = "1" ]; then
  trap '"$DIR/stop_residential_tunnel.sh" || true' EXIT
fi

ACCT="${1:?usage: relogin-safe.sh <acct>}"
CLI="$DIR/homes/$ACCT/.gemini/antigravity-cli"
LOG="$DIR/state/relogin-${ACCT}.log"
STAMP="$(date +%Y%m%d-%H%M%S)"
BAK_DIR="$DIR/state/relogin-bak-$STAMP"
mkdir -p "$DIR/state" "$BAK_DIR" "$CLI"

export DISPLAY="${DISPLAY:-:0}"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/1000}"
export DBUS_SESSION_BUS_ADDRESS="${DBUS_SESSION_BUS_ADDRESS:-unix:path=$XDG_RUNTIME_DIR/bus}"
export XAUTHORITY="${XAUTHORITY:-/run/user/1000/gdm/Xauthority}"
export https_proxy="${https_proxy:-http://127.0.0.1:7890}"
export http_proxy="${http_proxy:-http://127.0.0.1:7890}"
export all_proxy="${all_proxy:-http://127.0.0.1:7890}"
export AGY_LOGIN_TIMEOUT="${AGY_LOGIN_TIMEOUT:-3600}"

# Refuse to touch accounts that are currently ok with a live token (unless FORCE=1).
if [ "${FORCE:-0}" != "1" ]; then
  if python3 - "$DIR" "$ACCT" <<'PY'
import json, os, sys
d, acct = sys.argv[1], sys.argv[2]
st = {}
try:
    st = json.load(open(os.path.join(d, "state", "accounts-status.json")))
except Exception:
    pass
info = (st.get("accounts") or {}).get(acct) or {}
tok = os.path.join(d, "homes", acct, ".gemini", "antigravity-cli", "antigravity-oauth-token")
ok = str(info.get("state") or "").lower() in {"ok", "valid", "healthy"} and os.path.isfile(tok) and os.path.getsize(tok) >= 40
sys.exit(0 if ok else 1)
PY
  then
    echo "REFUSE: $ACCT is ok with a token. Set FORCE=1 to override." | tee -a "$LOG"
    exit 3
  fi
fi

{
  echo "== $(date '+%F %T') safe relogin start $ACCT =="
  # Ensure chrome profile dir exists (persistent)
  python3 "$DIR/chrome_profile.py" "$ACCT" || true

  TOKEN="$CLI/antigravity-oauth-token"
  if [ -f "$TOKEN" ]; then
    cp -a "$TOKEN" "$BAK_DIR/antigravity-oauth-token"
    # Move aside but keep backup path for rollback
    mv "$TOKEN" "$BAK_DIR/antigravity-oauth-token.active"
    echo "token moved aside -> $BAK_DIR (will restore on failure)"
  fi
  rm -f "$CLI/cli.log" 2>/dev/null || true
  rm -f "$DIR/homes/$ACCT/.agy-login-bin/login-url.txt" 2>/dev/null || true

  python3 "$DIR/login_pty.py" "$ACCT" < /dev/null
  rc=$?
  echo "== $(date '+%F %T') login_pty rc=$rc =="

  if python3 -c "import sys; sys.path.insert(0,'$DIR'); import pool as P; sys.exit(0 if P.token_files('$ACCT') else 1)"; then
    python3 "$DIR/accounts.py" reset "$ACCT" || true
    python3 "$DIR/accounts.py" check "$ACCT" || true
    echo "== $(date '+%F %T') SUCCESS for $ACCT =="
    exit 0
  fi

  # Rollback
  if [ -f "$BAK_DIR/antigravity-oauth-token.active" ]; then
    cp -a "$BAK_DIR/antigravity-oauth-token.active" "$TOKEN"
    echo "ROLLBACK restored previous token for $ACCT"
  elif [ -f "$BAK_DIR/antigravity-oauth-token" ]; then
    cp -a "$BAK_DIR/antigravity-oauth-token" "$TOKEN"
    echo "ROLLBACK restored backup token for $ACCT"
  else
    echo "FAIL: no token after login and no backup to restore"
  fi
  exit 1
} >> "$LOG" 2>&1
