#!/bin/bash
# No-terminal "Gemini 添加账号" (desktop icon). Uses Mia's NORMAL Chrome (her saved Google accounts):
# opens a new window there at Google's account chooser -> Gemini; she just picks an account (or switches
# Chrome user / account and opens gemini.google.com). The script sees that Gemini visit in Chrome's history,
# copies that account's Google session (cookies only, her Chrome is never modified) into profiles/acctN,
# verifies it headless, reads the email, skips accounts already in the pool, registers + checks it.
# No password retyping. Fallback (GEMINI_ADD_MODE=window): separate visible window, sign in there.
# Log: state/add-account.log. Re-login of an existing account: ./add-account-bg.sh acct2
DIR="$(cd "$(dirname "$0")" && pwd)"; cd "$DIR"
LOG="$DIR/state/add-account.log"; mkdir -p "$DIR/state"
export DISPLAY="${DISPLAY:-:0}" XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="${DBUS_SESSION_BUS_ADDRESS:-unix:path=$XDG_RUNTIME_DIR/bus}"
export GEMINIWEB_PROXY="${GEMINIWEB_PROXY:-http://127.0.0.1:7890}" HTTPS_PROXY="${HTTPS_PROXY:-http://127.0.0.1:7890}"
note() { command -v notify-send >/dev/null && notify-send -a "Gemini 添加账号" "Gemini 添加账号" "$1" || true; }
{
  echo "== $(date '+%F %T') start"; python3 accounts.py status
  if [ -n "${1:-}" ]; then
    ACCT="$1"; echo "== re-login $ACCT"
    APPS=$(python3 -c "import gpool as P;c=P.load_config();st=P.read_status();print(' '.join(sorted(P.owners(c,st,'$ACCT'))))")
    for a in $APPS; do systemctl --user stop "openab-geminiweb@$a" 2>/dev/null || true; done
    if python3 accounts.py relogin "$ACCT"; then :; else
      note "请在打开的 Chrome 窗口里登录 $ACCT，成功后窗口自动关闭。"
      python3 geminiweb.py addlogin "$ACCT" < /dev/null
    fi
    python3 accounts.py check "$ACCT"; RC=$?
    for a in $APPS; do [ -s "apps/$a/bot.token" ] && systemctl --user restart "openab-geminiweb@$a"; done
  else
    ACCT="$(python3 accounts.py _new)"; echo "== new $ACCT"
    if [ "${GEMINI_ADD_MODE:-chrome}" = window ]; then
      note "请在打开的窗口里登录要添加的谷歌账号，成功后窗口自动关闭（$ACCT）。"
      python3 geminiweb.py addlogin "$ACCT" < /dev/null
    else
      PROF=$(python3 -c "import chromecookies as C;p=C.profiles();print(p[0]['dir'] if p else 'Default')")
      google-chrome --profile-directory="$PROF" --new-window \
        "https://accounts.google.com/AccountChooser?continue=https%3A%2F%2Fgemini.google.com%2Fapp" >/dev/null 2>&1 &
      note "在 Chrome 里选一个谷歌账号打开 Gemini 即可（也可切换 Chrome 用户后打开 gemini.google.com）。已在池中的账号会自动跳过。"
      python3 accounts.py _chrome_add "$ACCT"
    fi
    python3 accounts.py _finish "$ACCT"; RC=$?
  fi
  echo "== $(date '+%F %T') done rc=$RC"; python3 accounts.py status
  if [ "$RC" = 0 ]; then note "✔ 已添加/登录 $ACCT：$(cat profiles/$ACCT.email 2>/dev/null)"; else note "✖ $ACCT 未完成，详见 geminiweb/state/add-account.log"; fi
} >> "$LOG" 2>&1
