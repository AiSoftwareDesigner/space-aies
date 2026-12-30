#!/bin/bash
# Usage: run-openab.sh <toml> <bot-token-file> <app-token-file>
set -euo pipefail
ROOT="${OPENAB_HOME:-$(cd "$(dirname "$0")/.." && pwd)}"
if [[ $# -eq 1 ]]; then
  ARG="$1"
  if [[ "$ARG" == *.toml ]]; then
    TOML="$ARG"
    BASE="$(basename "$ARG" .toml)"
  else
    TOML="${ARG}.toml"
    BASE="$ARG"
  fi
  BOT_FILE="${BASE}-bot.token"
  APP_FILE="${BASE}-app.token"
  if [[ ! -f "$ROOT/$BOT_FILE" ]] && [[ "$BASE" == "antigravity" ]] && [[ -f "$ROOT/agy-bot.token" ]]; then
    BOT_FILE="agy-bot.token"
    APP_FILE="agy-app.token"
  fi
elif [[ $# -ge 3 ]]; then
  TOML="$1"
  BOT_FILE="$2"
  APP_FILE="$3"
else
  echo "Usage: $0 <toml|bot_name> [<bot-token-file> <app-token-file>]" >&2
  exit 1
fi
cd "$ROOT"
# Each bot keeps its own thread→session map. A shared ~/.openab/thread_map.json
# made one Slack thread load another bot's session and print "starting fresh".
STATE_NAME="$(basename "$TOML" .toml)"
export OPENAB_BOT="$STATE_NAME"  # captain flag: slack_format.py compares it with rules/CAPTAIN
mkdir -p "$ROOT/state/$STATE_NAME"
export HOME="$ROOT/state/$STATE_NAME"
# Guard: the per-bot HOME must exist under state/ (never the real ~ with the shared ~/.openab).
case "$HOME" in
  "$ROOT"/state/?*) ;;
  *) echo "REFUSE: HOME=$HOME not under $ROOT/state/" >&2; exit 3 ;;
esac
if [[ ! -f "$TOML" || ! -x "$ROOT/bin/openab" ]]; then
  echo "REFUSE: missing $TOML or $ROOT/bin/openab (is OPENAB_HOME=$ROOT right?)" >&2; exit 3
fi
export BOTS_REAL_HOME="${BOTS_REAL_HOME:-@@USER_HOME@@}"
export SLACK_BOT_TOKEN="$(tr -d '\n' < "$BOT_FILE")"
export SLACK_APP_TOKEN="$(tr -d '\n' < "$APP_FILE")"
export RUST_LOG=debug
if [[ -n "${BOTS_PROXY:-}" ]]; then
  export https_proxy="$BOTS_PROXY"
  export http_proxy="$BOTS_PROXY"
  export HTTPS_PROXY="$BOTS_PROXY"
  export HTTP_PROXY="$BOTS_PROXY"
  export ALL_PROXY="$BOTS_PROXY"
  export all_proxy="$BOTS_PROXY"
fi
# Pre-flight: warm up Slack auth.test to guarantee bot_user_id is resolved on start
for i in $(seq 1 10); do
  if curl -s -m 10 -H "Authorization: Bearer $SLACK_BOT_TOKEN" https://slack.com/api/auth.test | grep -q '"ok":true'; then
    echo "Slack auth.test pre-flight verified ok"
    break
  fi
  echo "Slack auth.test pre-flight attempt $i failed, retrying..."
  sleep 1
done
exec "$ROOT/bin/openab" run -c "$TOML"
