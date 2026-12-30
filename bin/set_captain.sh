#!/bin/bash
# Usage: set_captain.sh <bot|@Uxxx> <thread_ts>   captain of ONE Slack thread (takes effect next message)
#        set_captain.sh <bot> --default            fallback for threads with no captain
#        set_captain.sh --clear <thread_ts>        thread falls back to auto-detect/default
#        set_captain.sh --list
set -euo pipefail
ROOT="${OPENAB_HOME:-$(cd "$(dirname "$0")/.." && pwd)}"
export OPENAB_HOME="$ROOT"
PY="$ROOT/bin/captains.py"
case "${1:-}" in
  --list) exec python3 "$PY" list ;;
  --clear) exec python3 "$PY" clear "${2:?thread_ts}" ;;
  ""|-h|--help) sed -n 2,5p "$0"; exit 2 ;;
esac
BOT="$1"; WHERE="${2:?give a thread_ts (or --default)}"
if [[ "$WHERE" == "--default" ]]; then
  [[ -f "$ROOT/$BOT.toml" ]] || case "$BOT" in agy) BOT=antigravity ;; codex) BOT=chatgpt ;; esac
  [[ -f "$ROOT/$BOT.toml" ]] || { echo "no such bot: $BOT" >&2; exit 2; }
  echo "$BOT" > "$ROOT/rules/CAPTAIN.tmp" && mv "$ROOT/rules/CAPTAIN.tmp" "$ROOT/rules/CAPTAIN"
  echo "default captain = $BOT"
else
  exec python3 "$PY" set "$BOT" "$WHERE"
fi
