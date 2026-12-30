#!/usr/bin/env bash
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
ACCT="${1:?usage: login.sh <acct> [email]}"
EMAIL="${2:-}"
exec python3 "$DIR/auto_login.py" --acct "$ACCT" ${EMAIL:+--email "$EMAIL"} --headful --wait-manual --timeout 300
