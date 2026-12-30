#!/usr/bin/env bash
# HARD: PCs must NOT casually push chatgptweb profiles (multi-writer corrupts sessions).
# Captain seed after login: CHATGPTWEB_ALLOW_PUSH=1 bash push_auth_to_server.sh [acct]
set -euo pipefail
if [[ "${CHATGPTWEB_ALLOW_PUSH:-}" != "1" ]]; then
  echo "FORBIDDEN: 日常禁止 push ChatGPT-web profiles（会双写会话）。" >&2
  echo "播种请：CHATGPTWEB_ALLOW_PUSH=1 $0 [acct]" >&2
  echo "权威源：root@203.0.113.10:/opt/chatgptweb-pool" >&2
  exit 1
fi
POOL_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# Multi-route ECS (public + Tailscale). Sticky last-good in state/ecs-route.
POOL_ROUTE_LABEL="chatgptweb"
POOL_USER="${CHATGPTWEB_POOL_USER:-root}"
# shellcheck source=/dev/null
source "/home/ubuntu/ai-group-chat/bots/shared/pool_ecs_routes.sh"
pool_ecs_build_routes "${CHATGPTWEB_POOL_HOST:-}"

HOST="$(pool_ecs_pick_host)"
REMOTE="${CHATGPTWEB_POOL_REMOTE:-/opt/chatgptweb-pool}"
USER="${CHATGPTWEB_POOL_USER:-root}"
ONLY_NAME="${1:-}"
SSH_OPTS=(-o StrictHostKeyChecking=no -o ConnectTimeout="${POOL_CONNECT_TIMEOUT:-8}")
if [[ -n "${SSHPASS:-}" ]] && command -v sshpass >/dev/null; then
  RSYNC_RSH=(sshpass -e ssh "${SSH_OPTS[@]}")
  SSH_CMD=(sshpass -e ssh "${SSH_OPTS[@]}")
else
  RSYNC_RSH=(ssh "${SSH_OPTS[@]}")
  SSH_CMD=(ssh "${SSH_OPTS[@]}")
fi

RSYNC_EXCLUDES=(
  --exclude 'SingletonLock'
  --exclude 'SingletonCookie'
  --exclude 'SingletonSocket'
  --exclude '**/Cache/**'
  --exclude '**/Code Cache/**'
  --exclude '**/GPUCache/**'
  --exclude '**/ShaderCache/**'
  --exclude '**/GrShaderCache/**'
  --exclude '*.lock'
)

"${SSH_CMD[@]}" "${USER}@${HOST}" "mkdir -p '${REMOTE}/profiles' '${REMOTE}/state/keepalive' && chmod 700 '${REMOTE}' '${REMOTE}/profiles'"

# Always seed config when full or named push
rsync -az -e "${RSYNC_RSH[*]}" "$POOL_DIR/config.json" "${USER}@${HOST}:${REMOTE}/config.json"
echo "SEED-pushed config.json"

# status snapshot (optional)
if [[ -f "$POOL_DIR/state/accounts-status.json" ]]; then
  rsync -az -e "${RSYNC_RSH[*]}" "$POOL_DIR/state/accounts-status.json" \
    "${USER}@${HOST}:${REMOTE}/state/accounts-status.json" || true
fi

names=()
if [[ -n "$ONLY_NAME" ]]; then
  names=("$ONLY_NAME")
else
  mapfile -t names < <(python3 - <<PY
import json
cfg=json.load(open("$POOL_DIR/config.json",encoding="utf-8"))
for a in cfg.get("accounts") or []:
  n=a.get("name")
  if n and a.get("enabled", True):
    print(n)
PY
)
fi

pushed=0
for name in "${names[@]}"; do
  [[ -n "$name" ]] || continue
  local_p="$POOL_DIR/profiles/$name"
  if [[ ! -d "$local_p" ]]; then
    echo "skip $name: missing profiles/$name" >&2
    continue
  fi
  "${SSH_CMD[@]}" "${USER}@${HOST}" "mkdir -p '${REMOTE}/profiles/${name}' && chmod 700 '${REMOTE}/profiles/${name}'"
  rsync -az -e "${RSYNC_RSH[*]}" "${RSYNC_EXCLUDES[@]}" \
    "$local_p/" "${USER}@${HOST}:${REMOTE}/profiles/${name}/"
  echo "SEED-pushed profiles/${name}/"
  pushed=$((pushed+1))
done
echo "done: seeded $pushed profile(s) -> ${REMOTE}"
