#!/usr/bin/env bash
set -euo pipefail
ISO_HOME="${GEMINIWEB_DONUT_HOME:-/home/ubuntu/ai-group-chat/geminiweb/isolation/home}"
WAYFERN="/home/ubuntu/.local/share/DonutBrowser/binaries/wayfern/156.0.8078.81/chrome"
mkdir -p "$ISO_HOME"/{.config/Wayfern,.local/share,.local/state,.cache}
export HOME="$ISO_HOME" XDG_CONFIG_HOME="$ISO_HOME/.config" XDG_DATA_HOME="$ISO_HOME/.local/share" \
  XDG_STATE_HOME="$ISO_HOME/.local/state" XDG_CACHE_HOME="$ISO_HOME/.cache"
if [[ ! -f "$ISO_HOME/.config/Wayfern/license-accepted" ]]; then
  "$WAYFERN" --accept-terms-and-conditions >/dev/null 2>&1 || true
fi
echo "ISO_HOME=$ISO_HOME"
ls -la "$ISO_HOME/.config/Wayfern/" || true
