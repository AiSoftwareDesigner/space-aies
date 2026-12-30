#!/usr/bin/env bash
# 2FA rotation for slots whose web session expired: Codex login -> web login -> rotate -> read-only check.
# Stops a slot at its first failed login so no email exceeds the 2-failures-per-day rule.
# Full step logs: /tmp/mfa_try/<slot>.full.log
cd "$(dirname "$0")"
ROT=/home/ubuntu/ai-group-chat/chatgpt/state/credential_rotation_2026-11-12.json
mkdir -p /tmp/mfa_try
port=9700
for slot in "$@"; do
  port=$((port+4))
  log=/tmp/mfa_try/$slot.full.log
  email=$(python3 -c "import json;print(json.load(open('$ROT'))['accounts']['$slot']['email'])")
  echo "=== $slot $(date +%H:%M:%S)"
  python3 reauth_codex_wayfern.py "$slot" "$email" $port </dev/null >>"$log" 2>&1
  out=$(grep '^RESULT' "$log" | tail -1); echo "codex: $out"
  case "$out" in *" ok "*) ;; *) echo "SLOT $slot stop_codex_login"; continue;; esac
  python3 web_login_one.py "$slot" $((port+1)) </dev/null >>"$log" 2>&1
  out=$(grep '^RESULT' "$log" | tail -1); echo "web: $out"
  case "$out" in *" ok"*) ;; *) echo "SLOT $slot stop_web_login"; continue;; esac
  python3 mfa_rotate_one.py "$slot" $((port+2)) </dev/null >>"$log" 2>&1
  echo "rotate: $(grep '^RESULT\|^STEP page detached' "$log" | tail -2 | tr '\n' ' ')"
  python3 mfa_check_one.py "$slot" $((port+3)) </dev/null >>"$log" 2>&1
  echo "check: $(grep '^MFA_STATE' "$log" | tail -1)"
  echo "SLOT $slot done"
done
