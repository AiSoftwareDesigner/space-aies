#!/usr/bin/env bash
# Smart hold: only PATCH false when runtime tun.enable is true.
# Avoid unconditional PATCH (causes Playwright net::ERR_NETWORK_CHANGED).
set -u
SOCK=/run/clash-verge-service/users/1000/verge-mihomo.sock
VERGE="$HOME/.local/share/io.github.clash-verge-rev.clash-verge-rev/verge.yaml"
[ -S "$SOCK" ] || exit 0

if [ -f "$VERGE" ] && grep -q '^enable_tun_mode:[[:space:]]*true' "$VERGE" 2>/dev/null; then
  sed -i 's/^enable_tun_mode:[[:space:]]*true/enable_tun_mode: false/' "$VERGE" || true
fi

en=$(curl -sS -m 3 --unix-socket "$SOCK" http://localhost/configs 2>/dev/null \
  | python3 -c 'import sys,json;print((json.load(sys.stdin).get("tun") or {}).get("enable"))' 2>/dev/null || echo unknown)

if [ "$en" = "True" ] || [ "$en" = "true" ]; then
  curl -sS -m 5 -X PATCH -H 'Content-Type: application/json' --unix-socket "$SOCK" \
    http://localhost/configs -d '{"tun":{"enable":false}}' >/dev/null 2>&1 || true
fi
