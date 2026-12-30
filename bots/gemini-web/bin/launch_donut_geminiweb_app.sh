#!/usr/bin/env bash
# Cold-start helper equivalent to Donut App play (start_url=https://gemini.google.com/).
# Prefer UUID user-data-dir when map entry exists; else physical donut profile.
set -euo pipefail
ACCT="${1:?acct}"
PORT="${2:-}"
BASE="/home/ubuntu/ai-group-chat/geminiweb"
MAP="$BASE/donut_app_profile_map.json"
export DISPLAY="${DISPLAY:-:0}"
export XAUTHORITY="${XAUTHORITY:-/run/user/1000/gdm/Xauthority}"
NUM=$(echo "$ACCT" | tr -cd '0-9')
PORT="${PORT:-$((9600 + ${NUM:-99}))}"
UD=""
if [[ -f "$MAP" ]]; then
  UUID=$(python3 - "$MAP" "$ACCT" <<'PY'
import json,sys
m=json.load(open(sys.argv[1]))
print(m.get("profiles",{}).get(sys.argv[2],""))
PY
)
  if [[ -n "$UUID" ]]; then
    CAND="$HOME/.local/share/DonutBrowser/profiles/$UUID/profile"
    if [[ -e "$CAND" ]]; then
      UD="$CAND"
    fi
  fi
fi
if [[ -z "$UD" ]]; then
  UD="$BASE/geminiweb_donut_profiles/$ACCT/profile"
fi
PHYS="$(readlink -f "$UD" 2>/dev/null || echo "$UD")"
WAYFERN="/home/ubuntu/.local/share/DonutBrowser/binaries/wayfern/156.0.8078.81/chrome"
if [[ ! -x "$WAYFERN" ]]; then
  echo "wayfern chrome missing: $WAYFERN" >&2
  exit 1
fi
fuser -k "${PORT}/tcp" >/dev/null 2>&1 || true
pkill -f "user-data-dir=$UD" >/dev/null 2>&1 || true
pkill -f "user-data-dir=$PHYS" >/dev/null 2>&1 || true
sleep 0.5
IDENTITY="$PHYS/wayfern-identity.json"
PERSONA="$PHYS/wayfern-persona.json"
EXTRA=()
[[ -f "$IDENTITY" ]] && EXTRA+=(--wayfern-identity-file="$IDENTITY")
[[ -f "$PERSONA" ]] && EXTRA+=(--wayfern-profile-persona="$PERSONA")
START_URL="https://gemini.google.com/"
LOG="/tmp/donut_gemini_${ACCT}_cold.log"
nohup "$WAYFERN" \
  --no-sandbox --disable-dev-shm-usage --ozone-platform=x11 \
  --remote-debugging-port="$PORT" --remote-debugging-address=127.0.0.1 --remote-allow-origins="*" \
  --user-data-dir="$UD" --no-first-run --no-default-browser-check \
  --hide-crash-restore-bubble --password-store=basic --use-mock-keychain \
  --wayfern-profile-label="GeminiWeb-${ACCT}" \
  --proxy-server="http://127.0.0.1:7890" \
  --wayfern-entitlement-cache-dir="$HOME/.cache/DonutBrowser/wayfern-entitlements" \
  "${EXTRA[@]}" \
  "$START_URL" \
  >"$LOG" 2>&1 &
echo "cold_started pid=$! port=$PORT ud=$UD start_url=$START_URL log=$LOG"
for i in $(seq 1 25); do
  if curl -sf "http://127.0.0.1:${PORT}/json/version" >/tmp/cdp_gemini_${ACCT}_cold.json 2>/dev/null; then
    echo "cdp_ready"; cat /tmp/cdp_gemini_${ACCT}_cold.json; exit 0
  fi
  sleep 1
done
echo "cdp_timeout"; tail -40 "$LOG"; exit 1
