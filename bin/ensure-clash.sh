#!/bin/bash
# Fail the bot start unless Clash mixed-port can reach the three APIs these bots use.
set -euo pipefail
PROXY="${BOTS_PROXY:-http://127.0.0.1:7890}"

if ! systemctl is-active --quiet clash-verge-service; then
  systemctl start clash-verge-service || true
fi

# TUN off during Playwright OAuth (TUN+mixed-port double-proxy blanks MS login)
SOCK=/run/clash-verge-service/users/1000/verge-mihomo.sock
if [ -S "$SOCK" ]; then
  curl -s -X PATCH --unix-socket "$SOCK" http://localhost/configs \
    -H 'Content-Type: application/json' \
    -d '{"tun":{"enable":false}}' >/dev/null || true
fi

python3 - "$PROXY" <<'PY'
import socket, sys, time, urllib.request, urllib.error
proxy = sys.argv[1]
host, _, port_s = proxy.split("://", 1)[-1].partition(":")
port = int(port_s or "7890")
deadline = time.time() + 25
while time.time() < deadline:
    try:
        with socket.create_connection((host, port), timeout=2):
            break
    except OSError:
        time.sleep(1)
else:
    raise SystemExit(f"clash not listening on {host}:{port}")

opener = urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
checks = [
    ("https://api2.cursor.sh/", {200}),
    ("https://oauth2.googleapis.com/token", {404}),
    ("http://llm.example.invalid:9000/v1/models", {200, 401}),
]
for url, ok in checks:
    try:
        with opener.open(url, timeout=20) as response:
            code = response.status
    except urllib.error.HTTPError as exc:
        code = exc.code
    if code not in ok:
        raise SystemExit(f"clash {proxy} {url} -> {code}, want {sorted(ok)}")
print(f"clash ok {proxy}")
PY
