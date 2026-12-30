#!/usr/bin/env bash
set -euo pipefail
export DISPLAY="${DISPLAY:-:0}"
export XAUTHORITY="${XAUTHORITY:-/run/user/1000/gdm/Xauthority}"
BASE=/home/ubuntu/ai-group-chat/chatgptweb
OPEN=$BASE/bin/open_chatgptweb_donut.sh
# order: prefer known good first
ACCTS=(acct1 acct2 acct4 acct5 acct6 acct9 acct11 acct12 acct13 acct14 acct30)
for a in "${ACCTS[@]}"; do
  if [[ -d "$BASE/chatgptweb_donut_profiles/$a/profile" ]]; then
    echo "==== open $a ===="
    "$OPEN" "$a" || echo "FAIL $a"
    sleep 1.5
  else
    echo "skip $a (no profile)"
  fi
done
echo DONE
ss -lntp 2>/dev/null | grep -E ':96(0[1-9]|1[1-4]|30)\b' || true
