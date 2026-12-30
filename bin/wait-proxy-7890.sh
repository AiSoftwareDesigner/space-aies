#!/bin/bash
# Wait until Clash/Mihomo mixed-port 7890 accepts connections (and optionally reaches Slack).
# Used as ExecStartPre so openab-* do not race a cold proxy at boot.
set -euo pipefail
PROXY="${BOTS_PROXY:-http://127.0.0.1:7890}"
HOSTPORT="${PROXY#*://}"
HOST="${HOSTPORT%%:*}"
PORT="${HOSTPORT##*:}"
PORT="${PORT:-7890}"
HOST="${HOST:-127.0.0.1}"
DEADLINE="${PROXY_WAIT_SEC:-45}"

# Best-effort: start system Clash Verge service if inactive (may need polkit).
if command -v systemctl >/dev/null 2>&1; then
  if ! systemctl is-active --quiet clash-verge-service 2>/dev/null; then
    systemctl start clash-verge-service 2>/dev/null || true
  fi
fi

# Keep TUN off for mixed-port/Playwright OAuth.
if [ -S /run/clash-verge-service/users/1000/verge-mihomo.sock ]; then
  # DISABLED (user needs TUN): curl -s -X PATCH -d '{"tun":{"enable":false}}' \
    --unix-socket /run/clash-verge-service/users/1000/verge-mihomo.sock \
    http://localhost/configs >/dev/null 2>&1 || true
fi

python3 - "$HOST" "$PORT" "$DEADLINE" "$PROXY" <<'PY'
import socket, sys, time, urllib.request
host, port, deadline, proxy = sys.argv[1], int(sys.argv[2]), float(sys.argv[3]), sys.argv[4]
end = time.time() + deadline
while time.time() < end:
    try:
        with socket.create_connection((host, port), timeout=2):
            break
    except OSError:
        time.sleep(0.5)
else:
    sys.exit(f"proxy not listening on {host}:{port} after {deadline}s")

# Soft Slack check (non-fatal if 7890 up but Slack briefly flaky).
try:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    with opener.open("https://slack.com/", timeout=12) as r:
        code = r.status
    print(f"proxy ok {proxy} slack={code}")
except Exception as e:
    print(f"proxy port ok {proxy}; slack check skipped ({type(e).__name__})")
PY
