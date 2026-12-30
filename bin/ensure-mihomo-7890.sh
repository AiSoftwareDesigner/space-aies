#!/usr/bin/env bash
# Keep mixed-port 7890 alive WITHOUT spawning a second verge-mihomo.
# A sidecar core fights clash-verge-service (SameOwnerFailure / TUN flaps / disconnects).
set -euo pipefail
if ss -lntp 2>/dev/null | grep -q ':7890'; then
  exit 0
fi
if systemctl is-active --quiet clash-verge-service 2>/dev/null; then
  systemctl restart clash-verge-service || true
  sleep 2
fi
ss -lntp 2>/dev/null | grep -q ':7890'
