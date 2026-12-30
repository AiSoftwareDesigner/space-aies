#!/usr/bin/env bash
set -euo pipefail
ACCT="${1:-}"
[[ "$ACCT" =~ ^[A-Za-z0-9._:@-]{1,80}$ ]] || { echo "usage: $0 <acct>" >&2; exit 2; }
DIR="$(cd "$(dirname "$0")" && pwd)"
PDIR="$DIR/profiles/$ACCT"
mkdir -p "$PDIR"
chmod 700 "$PDIR"
export DISPLAY="${DISPLAY:-:0}"
if [ -z "${GOOGLEWEB_PROXY:-}" ] || [ "${GOOGLEWEB_PROXY}" = "http://127.0.0.1:7890" ]; then
  PINNED_PROXY="$(python3 -c 'import sys; from pathlib import Path; sys.path.insert(0, str(Path("'"$DIR"'").parents[1]/"bots/shared")); import google_web_sso as g; print(g.resolve_proxy_for_pool_account(Path("'"$DIR"'").parents[1], "google-web", "'"$ACCT"'", fallback_proxy="http://127.0.0.1:7890"))' 2>/dev/null || true)"
  PROXY="${PINNED_PROXY:-http://127.0.0.1:7890}"
else
  PROXY="$GOOGLEWEB_PROXY"
fi
CHROME="$(command -v google-chrome || command -v chromium-browser || command -v chromium)"
echo "[google-web] Launching isolated Chrome for $ACCT (Google Search AI Mode)..."
"$CHROME" \
  --user-data-dir="$PDIR" \
  --proxy-server="$PROXY" \
  --disable-blink-features=AutomationControlled \
  --password-store=basic \
  --use-mock-keychain \
  --no-first-run \
  --no-default-browser-check \
  "https://accounts.google.com/ServiceLogin?continue=https%3A%2F%2Fwww.google.com%2Fsearch%3Fudm%3D50%26hl%3Den"
python3 "$DIR/accounts.py" check "$ACCT" || true
