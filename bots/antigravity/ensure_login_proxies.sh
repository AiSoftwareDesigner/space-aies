#!/usr/bin/env bash
# Antigravity / Google OAuth login network prep (from antigravity-skills, do not invent):
# 1) Clash :7890 on CF-OK exit (platform-pool/scripts/keep_clash_cf.sh)
# 2) google_connect_proxy :8899 (openab bin/) — bypass Clash fake-ip for Google API hosts
# 3) Optional IPRoyal sticky tunnel :18899 (telephone-code SOP) when AGY_RESIDENTIAL=1
#    IPRoyal is metered — only for Google account login Chrome, never global.
# 4) CF: prefer platform-pool keep_clash_cf.sh (CF-OK Clash exit). CapSolver AntiCloudflare
#    lives at softwares/antigravity-skills/x-auto-publish/scripts/cf_bypass.py — for X/Managed
#    Challenge pages, NOT for routine Google OAuth (Google uses accounts.google.com).
#    If Chrome hits a CF interstitial during login, set AGY_CF_BYPASS=1 and use
#    agy/cf_challenge_hint.md / import cf_bypass helpers manually; do not enable globally.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" && pwd)"
ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
SKILL_POOL="${ANTIGRAVITY_SKILLS:-/home/ubuntu/softwares/antigravity-skills}/platform-pool"
SOP_SCRIPT="${ANTIGRAVITY_SKILLS:-/home/ubuntu/softwares/antigravity-skills}/telephone-code/scripts/residential_google_login.py"

# --- Clash mixed-port ---
if ! (echo >/dev/tcp/127.0.0.1/7890) 2>/dev/null; then
  if [ -x "$ROOT/bin/ensure-clash.sh" ]; then
    bash "$ROOT/bin/ensure-clash.sh" || true
  fi
fi
# Prefer CF-OK node when controller sock exists
# Live mihomo controller (clash-verge-service). Stale UI sock under .local/share often refuses connect.
LIVE_SOCK=/run/clash-verge-service/users/1000/verge-mihomo.sock
STALE_SOCK=/home/ubuntu/.local/share/io.github.clash-verge-rev.clash-verge-rev/verge-mihomo.sock
if [ -S "$LIVE_SOCK" ] || [ -S /tmp/verge/verge-mihomo.sock ] || [ -S "$STALE_SOCK" ]; then
  mkdir -p /tmp/verge
  if [ -S "$LIVE_SOCK" ]; then
    ln -sfn "$LIVE_SOCK" /tmp/verge/verge-mihomo.sock 2>/dev/null || true
  elif [ -S "$STALE_SOCK" ]; then
    ln -sfn "$STALE_SOCK" /tmp/verge/verge-mihomo.sock 2>/dev/null || true
  fi
  if [ -x "$SKILL_POOL/scripts/keep_clash_cf.sh" ]; then
    bash "$SKILL_POOL/scripts/keep_clash_cf.sh" >/tmp/keep_clash_cf.out 2>&1 || true
  fi
fi

# --- google_connect_proxy :8899 ---
if ! (echo >/dev/tcp/127.0.0.1/8899) 2>/dev/null; then
  nohup python3 "$ROOT/bin/google_connect_proxy.py" >/tmp/google_connect_proxy.log 2>&1 &
  sleep 0.5
fi

# Default CLI/token refresh: Clash. Chrome Google OAuth API path can use 8899 via AGY_HTTPS_PROXY_GOOGLE.
export http_proxy="${http_proxy:-http://127.0.0.1:7890}"
export https_proxy="${https_proxy:-http://127.0.0.1:7890}"
export all_proxy="${all_proxy:-http://127.0.0.1:7890}"

# --- optional residential tunnel :18899 (SOP) ---
if [ "${AGY_RESIDENTIAL:-0}" = "1" ]; then
  # Sticky identity (country/session). Prefer state file from probe; else fresh session.
  if [ -f "$SCRIPT_DIR/state/iproyal-sticky.env" ]; then
    # shellcheck disable=SC1091
    source "$SCRIPT_DIR/state/iproyal-sticky.env" || true
  elif [ -f "$SCRIPT_DIR/state/iproyal-sticky.env" ]; then
    # shellcheck disable=SC1091
    source "$SCRIPT_DIR/state/iproyal-sticky.env" || true
  fi
  export AGY_IPROYAL_COUNTRY="${AGY_IPROYAL_COUNTRY:-us}"
  if [ -z "${AGY_IPROYAL_SESSION:-}" ]; then
    AGY_IPROYAL_SESSION="$(python3 -c 'import secrets,string; print("".join(secrets.choice(string.ascii_letters+string.digits) for _ in range(8)))')"
    export AGY_IPROYAL_SESSION
    echo "$(date "+%F %T %z") auto-sticky country=$AGY_IPROYAL_COUNTRY session=$AGY_IPROYAL_SESSION" >> "$SCRIPT_DIR/state/iproyal-sticky-rotations.log"
  fi
  export AGY_IPROYAL_LIFETIME="${AGY_IPROYAL_LIFETIME:-30m}"
  echo "IPRoyal sticky country=$AGY_IPROYAL_COUNTRY session=$AGY_IPROYAL_SESSION lifetime=$AGY_IPROYAL_LIFETIME"

  if ! (echo >/dev/tcp/127.0.0.1/18899) 2>/dev/null; then
        # Prep: DoH real IPs + mihomo TUN exclude (examplecorp blackholes IPRoyal :12321)
    python3 - <<'PREP' >/tmp/agy-residential-prep.log 2>&1 || true
import importlib.util
from pathlib import Path
p = Path("/home/ubuntu/softwares/antigravity-skills/telephone-code/scripts/residential_google_login.py")
spec = importlib.util.spec_from_file_location("rgl", p)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
print("upstream", mod.resolve_upstream())
PREP
    # Durable launcher (CONNECT host→IP rewrite in residential_google_login.py)
    LAUNCH="$SCRIPT_DIR/bin/start_residential_tunnel.py"
    [ -f "$LAUNCH" ] || LAUNCH=/tmp/start_agy_residential_tunnel.py
    setsid env AGY_IPROYAL_COUNTRY="$AGY_IPROYAL_COUNTRY" AGY_IPROYAL_SESSION="$AGY_IPROYAL_SESSION" AGY_IPROYAL_LIFETIME="$AGY_IPROYAL_LIFETIME" \
      python3 "$LAUNCH" >/tmp/agy-residential-tunnel.log 2>&1 < /dev/null &
    echo $! > /tmp/agy-residential-tunnel.pid
    sleep 2
  fi
  export AGY_CHROME_PROXY="${AGY_CHROME_PROXY:-http://127.0.0.1:18899}"
  echo "COST_WARNING proxy=iproyal_sticky chrome=$AGY_CHROME_PROXY"
else
  # Without residential: Chrome still uses Clash; token POSTs to Google APIs via 8899 if set
  export AGY_CHROME_PROXY="${AGY_CHROME_PROXY:-http://127.0.0.1:7890}"
  export AGY_GOOGLE_CONNECT="${AGY_GOOGLE_CONNECT:-http://127.0.0.1:8899}"
fi

echo "login-proxies: clash=7890 google_connect=8899 chrome_proxy=${AGY_CHROME_PROXY} residential=${AGY_RESIDENTIAL:-0}"
