#!/bin/bash
# Kill recursive "pnpm view @tencent-ai/codebuddy-code@latest version" fork bombs.
set -euo pipefail
n=$(pgrep -c -f 'pnpm.*view @tencent-ai/codebuddy-code@latest version' 2>/dev/null || true)
n=${n:-0}
# pgrep -c exits 1 when count is 0 but still prints 0; keep digits only
n=${n//[^0-9]/}
n=${n:-0}
if [ "$n" -gt 15 ]; then
  logger -t kill-pnpm-view-storm "killing storm count=$n"
  pkill -9 -f 'pnpm.*view @tencent-ai/codebuddy-code@latest version' || true
fi
