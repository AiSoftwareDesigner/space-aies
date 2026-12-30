#!/usr/bin/env bash
# Ensure Gemini sidecar :17890 is up and can reach Google; prefer SG if examplecorp delay=0.
set -euo pipefail
SOCK=/home/ubuntu/ai-group-chat/clash-gemini/mihomo.sock
PORT=17890
if ! ss -lntp 2>/dev/null | grep -q ":${PORT}"; then
  systemctl --user start openab-clash-gemini.service || true
  sleep 2
fi
ss -lntp 2>/dev/null | grep -q ":${PORT}"
# delay probe
delay=$(curl -s --max-time 8 --unix-socket "$SOCK" \
  'http://localhost/proxies/auto/delay?url=https%3A%2F%2Fwww.google.com%2Fgenerate_204&timeout=6000' \
  | python3 -c 'import sys,json; print(json.load(sys.stdin).get("delay",0))' || echo 0)
if [ "${delay:-0}" = "0" ]; then
  echo "clash-gemini UNHEALTHY delay=0" >&2
  exit 1
fi
echo "clash-gemini ok :${PORT} delay=${delay}ms"
