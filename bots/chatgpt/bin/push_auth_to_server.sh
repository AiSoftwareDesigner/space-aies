#!/usr/bin/env bash
# HARD POLICY (2026-10-27 Amanda): PCs MUST NOT push/refresh ChatGPT tokens in daily use.
# Only ECS root@203.0.113.10:/opt/chatgpt-pool may run refresh_pool_tokens.py.
# Captain one-shot seed after OAuth: CHATGPT_ALLOW_PUSH=1 bash push_auth_to_server.sh <name>
# ACP/Slack Codex path MUST NOT push (dual-writer → refresh_token_invalidated).
set -euo pipefail
if [[ "${CHATGPT_ALLOW_PUSH:-}" != "1" ]]; then
  echo "FORBIDDEN: PC/雷神禁止 push ChatGPT auth.json（会双写 RT）。" >&2
  echo "日常只允许 pull。队长 OAuth 入库播种请：CHATGPT_ALLOW_PUSH=1 $0 <name>" >&2
  echo "权威源：root@203.0.113.10:/opt/chatgpt-pool" >&2
  exit 1
fi
# HARD 2026-11-22: single pool root. Codex-New and chatgpt share this.
if [[ -n "${CHATGPT_POOL_DIR:-}" ]]; then
  POOL_DIR="$(cd "${CHATGPT_POOL_DIR}" && pwd)"
else
  POOL_DIR="$(cd "$(dirname "$0")/.." && pwd)"
fi
# Multi-route ECS (public + Tailscale). Sticky last-good in state/ecs-route.
POOL_ROUTE_LABEL="chatgpt"
POOL_USER="${CHATGPT_POOL_USER:-root}"
# shellcheck source=/dev/null
source "/home/ubuntu/ai-group-chat/bots/shared/pool_ecs_routes.sh"
pool_ecs_build_routes "${CHATGPT_POOL_HOST:-}"

HOST="$(pool_ecs_pick_host)"
REMOTE="${CHATGPT_POOL_REMOTE:-/opt/chatgpt-pool}"
USER="${CHATGPT_POOL_USER:-root}"
ONLY_NAME="${1:-}"
PUSH_CONFIG="${PUSH_CONFIG:-1}"
SSH_OPTS=(-o StrictHostKeyChecking=no -o ConnectTimeout="${POOL_CONNECT_TIMEOUT:-8}")
if [[ -n "${SSHPASS:-}" ]] && command -v sshpass >/dev/null; then
  RSYNC_RSH=(sshpass -e ssh "${SSH_OPTS[@]}")
  SSH_CMD=(sshpass -e ssh "${SSH_OPTS[@]}")
else
  RSYNC_RSH=(ssh "${SSH_OPTS[@]}")
  SSH_CMD=(ssh "${SSH_OPTS[@]}")
fi

enabled_names() {
  POOL_CONFIG="$POOL_DIR/config.json" python3 - <<'PY'
import json, os, sys
path = os.environ["POOL_CONFIG"]
cfg = json.load(open(path, encoding="utf-8"))
for a in cfg.get("accounts") or []:
    name = a.get("name")
    if name and a.get("enabled", True):
        print(name)
PY
}

names=()
if [[ -n "$ONLY_NAME" ]]; then
  names=("$ONLY_NAME")
else
  mapfile -t names < <(enabled_names)
fi
if [[ ${#names[@]} -eq 0 ]]; then
  echo "No accounts to push" >&2
  exit 0
fi
pushed=0
for name in "${names[@]}"; do
  [[ -n "$name" ]] || continue
  local_auth="$POOL_DIR/homes/$name/auth.json"
  if [[ ! -f "$local_auth" ]]; then
    echo "skip $name: missing local auth.json" >&2
    continue
  fi
  bytes=$(wc -c < "$local_auth" | tr -d ' ')
  if [[ "$bytes" -lt 1000 ]]; then
    echo "skip $name: auth.json too small ($bytes) — refuse seed empty shell" >&2
    continue
  fi
  if ! python3 - "$local_auth" <<'PY'
import json, sys
data = json.load(open(sys.argv[1], encoding="utf-8"))
rt = ((data.get("tokens") or {}).get("refresh_token") or "").strip()
sys.exit(0 if len(rt) >= 80 and rt != "local-no-refresh" else 1)
PY
  then
    echo "skip $name: local auth.json has no refresh_token — refuse to overwrite ECS" >&2
    continue
  fi
  "${SSH_CMD[@]}" "${USER}@${HOST}" "mkdir -p '${REMOTE}/homes/${name}' && chmod 700 '${REMOTE}/homes/${name}'"
  rsync -az -e "${RSYNC_RSH[*]}" "$local_auth" "${USER}@${HOST}:${REMOTE}/homes/${name}/auth.json"
  "${SSH_CMD[@]}" "${USER}@${HOST}" "chmod 600 '${REMOTE}/homes/${name}/auth.json'" || true
  echo "SEED-pushed homes/${name}/auth.json ($bytes bytes)"
  POOL_DIR="$POOL_DIR" SEED_NAME="$name" python3 - <<'PY'
import os, sys
sys.path.insert(0, os.environ["POOL_DIR"])
import pool as P
P.strip_local_refresh_tokens(os.environ["SEED_NAME"])
PY
  # Drop stale invalid cooldown locally + on ECS (pre-reauth detail must not stick)
  POOL_DIR="$POOL_DIR" SEED_NAME="$name" python3 - <<'CLEARPY' || true
import os, sys
sys.path.insert(0, os.environ["POOL_DIR"])
import pool as P
P.clear_status_after_seed(os.environ["SEED_NAME"])
print(f"CLEARED local status for {os.environ['SEED_NAME']}")
CLEARPY
  "${SSH_CMD[@]}" "${USER}@${HOST}" "REMOTE='${REMOTE}' SEED_NAME='${name}' python3 -" <<'CLEARREMOTE' || true
import json, os, time
from pathlib import Path
remote = os.environ.get("REMOTE") or "/opt/chatgpt-pool"
name = os.environ["SEED_NAME"]
status_path = Path(remote) / "state" / "accounts-status.json"
st = {}
if status_path.is_file():
    try:
        st = json.loads(status_path.read_text(encoding="utf-8"))
    except Exception:
        st = {}
st.setdefault("accounts", {})
info = st["accounts"].setdefault(name, {})
info["state"] = "ok"
info["until"] = 0
info["detail"] = ""
info["last_ok"] = time.time()
status_path.parent.mkdir(parents=True, exist_ok=True)
tmp = status_path.with_suffix(".json.tmp")
tmp.write_text(json.dumps(st, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
tmp.replace(status_path)
print(f"CLEARED ECS status for {name}")
CLEARREMOTE
  pushed=$((pushed + 1))
done
if [[ "$PUSH_CONFIG" == "1" && -f "$POOL_DIR/config.json" ]]; then
  rsync -az -e "${RSYNC_RSH[*]}" "$POOL_DIR/config.json" "${USER}@${HOST}:${REMOTE}/config.json"
  "${SSH_CMD[@]}" "${USER}@${HOST}" "chmod 600 '${REMOTE}/config.json'" || true
  echo "SEED-pushed config.json"
fi
echo "Captain seed pushed ${pushed} auth.json -> ${USER}@${HOST}:${REMOTE}"
echo "NOTE: ECS remains sole refresh writer. Do NOT refresh on this PC."
