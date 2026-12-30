#!/bin/bash
# Boot shim first. Real HOME keeps Cursor login. Host ~/.cursor/mcp.json is empty on this
# ACP host so cold-start cannot spawn artemis/browser-use/lark/mobile/social trees.
set -euo pipefail
_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
case "$HOME/" in
  "$_ROOT/state/"?*/) ;;
  *) echo "REFUSE: HOME=$HOME is not under $_ROOT/state/<bot>; start via bin/run-openab.sh" >&2; exit 3 ;;
esac
export OPENAB_SELF="${OPENAB_SELF:-$(basename "$HOME")}"
export HOME="${BOTS_REAL_HOME:-/home/ubuntu}"
export PYTHONUNBUFFERED=1

PINNED_DIR="/home/ubuntu/.config/Cursor/User/globalStorage/anysphere.cursor-agent-worker/agent-cli/.local/share/cursor-agent/versions/2026.11.19-f005e9d"
if [[ -x "${CURSOR_AGENT_DIR:-}/node" && -f "${CURSOR_AGENT_DIR:-}/index.js" ]]; then
  AGENT_DIR="$CURSOR_AGENT_DIR"
elif [[ -x "$PINNED_DIR/node" && -f "$PINNED_DIR/index.js" ]]; then
  AGENT_DIR="$PINNED_DIR"
elif [[ -x "$HOME/.local/bin/agent" ]]; then
  AGENT_DIR="$(dirname "$(realpath "$HOME/.local/bin/agent")")"
elif [[ -x "$HOME/.local/bin/cursor-agent" ]]; then
  AGENT_DIR="$(dirname "$(realpath "$HOME/.local/bin/cursor-agent")")"
else
  echo "REFUSE: no cursor-agent" >&2; exit 3
fi

export CURSOR_INVOKED_AS=cursor
export NODE_OPTIONS="${NODE_OPTIONS:+$NODE_OPTIONS }--dns-result-order=ipv4first"
_MODEL="${CURSOR_MODEL:-auto}"
case "$_MODEL" in grok*|Grok*) _MODEL=auto ;; esac
_WS="${_ROOT}/bots/cursor/project-roots/unbound"
mkdir -p "$_WS"

# Fast route pick (cached). Default direct+proxy — matches working production path.
_CACHE="$_ROOT/state/cursor/GATEWAY_USABLE_CACHE"
_ASKED="${CURSOR_ROUTE:-auto}"
_ROUTE="direct"
if [[ "$_ASKED" == "gateway" || "$_ASKED" == "auto" ]]; then
  _NOW=$(date +%s)
  _USE_GW=0
  if [[ -f "$_CACHE" ]]; then
    _CACHED=$(cat "$_CACHE" 2>/dev/null || true)
    _TS="${_CACHED%% *}"; _VAL="${_CACHED##* }"
    if [[ -n "$_TS" && -n "$_VAL" && $((_NOW - _TS)) -lt 20 && "$_VAL" == "1" ]]; then
      _USE_GW=1
    fi
  fi
  if [[ "$_USE_GW" == "0" && "$_ASKED" == "gateway" ]]; then
    # one short probe only when forced gateway
    if timeout 0.8 bash -c 'echo | openssl s_client -connect 127.1.1.5:443 -servername api2.cursor.sh 2>/dev/null | head -1' >/dev/null 2>&1; then
      _USE_GW=1
      mkdir -p "$_ROOT/state/cursor"; echo "$_NOW 1" > "$_CACHE"
    else
      mkdir -p "$_ROOT/state/cursor"; echo "$_NOW 0" > "$_CACHE"
    fi
  fi
  if [[ "$_USE_GW" == "1" ]]; then
    _ROUTE="gateway"
  fi
fi
export CURSOR_ACTIVE_ROUTE="$_ROUTE"
if [[ "$_ROUTE" == "gateway" ]]; then
  unset http_proxy https_proxy all_proxy HTTP_PROXY HTTPS_PROXY ALL_PROXY
  export NO_PROXY='*' no_proxy='*'
else
  _P="${BOTS_PROXY:-http://127.0.0.1:7890}"
  export http_proxy="$_P" https_proxy="$_P" HTTP_PROXY="$_P" HTTPS_PROXY="$_P"
  unset NO_PROXY no_proxy
fi

echo "cursor-acp: boot-shim agent_dir=${AGENT_DIR} route=${_ROUTE}" >&2
exec python3 -u "$_ROOT/bin/cursor_acp_boot.py" \
  "$AGENT_DIR/node" --use-system-ca "$AGENT_DIR/index.js" \
  --trust acp --model "$_MODEL" --workspace "$_WS" "$@"
