#!/usr/bin/env bash
# Stop IPRoyal sticky tunnel on :18899 (SOP: destroy immediately after login).
# Never touches Clash :7890 or google_connect :8899.
set -euo pipefail
PORT="${AGY_RESIDENTIAL_PORT:-18899}"
# Kill only processes bound to the local tunnel port / known log marker.
if ss -lntp 2>/dev/null | grep -q ":${PORT}"; then
  # Prefer PIDs listening on PORT
  pids=$(ss -lntp 2>/dev/null | awk -v p=":${PORT}" '$4 ~ p {print}' | grep -oP 'pid=\K[0-9]+' | sort -u || true)
  for pid in $pids; do
    # Safety: only kill if cmdline mentions residential / LocalProxyTunnel / 18899
    cmd=$(tr '\0' ' ' < /proc/$pid/cmdline 2>/dev/null || true)
    if echo "$cmd" | grep -Eqi 'residential_google_login|LocalProxyTunnel|18899|agy-residential'; then
      kill "$pid" 2>/dev/null || true
      echo "stopped residential tunnel pid=$pid port=$PORT"
    elif [ -f /tmp/agy-residential-tunnel.pid ] && [ "$(cat /tmp/agy-residential-tunnel.pid 2>/dev/null)" = "$pid" ]; then
      kill "$pid" 2>/dev/null || true
      echo "stopped residential tunnel pid=$pid port=$PORT (pidfile match; cmdline=$cmd)"
    elif echo "$cmd" | grep -Eq '^python3[[:space:]]+-[[:space:]]*$'; then
      # ensure_login_proxies starts LocalProxyTunnel via python3 - <<'PY'
      kill "$pid" 2>/dev/null || true
      echo "stopped residential tunnel pid=$pid port=$PORT (python3 - heredoc)"
    else
      echo "REFUSE kill pid=$pid (cmdline not residential): $cmd"
    fi
  done
fi
# Also clear nohup wrappers recorded in log
if [ -f /tmp/agy-residential-tunnel.pid ]; then
  pid=$(cat /tmp/agy-residential-tunnel.pid 2>/dev/null || true)
  if [ -n "${pid:-}" ] && kill -0 "$pid" 2>/dev/null; then
    kill "$pid" 2>/dev/null || true
    echo "stopped residential pidfile pid=$pid"
  fi
  rm -f /tmp/agy-residential-tunnel.pid
fi
ss -lntp 2>/dev/null | grep -q ":${PORT}" && echo "WARN: port $PORT still listening" || echo "residential tunnel down port=$PORT"
