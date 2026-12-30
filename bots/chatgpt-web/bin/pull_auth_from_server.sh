#!/usr/bin/env bash
# Pull ChatGPT-web pool from ECS. Does NOT refresh sessions.
# After pull: make profile Cookies / Preferences harder to casual overwrite where safe.
set -euo pipefail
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
  SCP_CMD=(sshpass -e scp "${SSH_OPTS[@]}")
else
  RSYNC_RSH=(ssh "${SSH_OPTS[@]}")
  SCP_CMD=(scp "${SSH_OPTS[@]}")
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

if [[ -n "$ONLY_NAME" ]]; then
  mkdir -p "$POOL_DIR/profiles/$ONLY_NAME"
  rsync -az -e "${RSYNC_RSH[*]}" "${RSYNC_EXCLUDES[@]}" \
    "${USER}@${HOST}:${REMOTE}/profiles/${ONLY_NAME}/" "$POOL_DIR/profiles/${ONLY_NAME}/"
  echo "Pulled profiles/${ONLY_NAME}/"
else
  mkdir -p "$POOL_DIR/profiles"
  rsync -az -e "${RSYNC_RSH[*]}" "${RSYNC_EXCLUDES[@]}" \
    "${USER}@${HOST}:${REMOTE}/profiles/" "$POOL_DIR/profiles/"
  rsync -az -e "${RSYNC_RSH[*]}" \
    "${USER}@${HOST}:${REMOTE}/config.json" "$POOL_DIR/config.json"
  if ssh "${SSH_OPTS[@]}" "${USER}@${HOST}" "test -f ${REMOTE}/state/accounts-status.json"; then
    mkdir -p "$POOL_DIR/state"
    "${SCP_CMD[@]}" "${USER}@${HOST}:${REMOTE}/state/accounts-status.json" \
      "$POOL_DIR/state/ecs-status.json" || true
  fi
  echo "Pulled chatgptweb profiles/ + config.json from ${REMOTE}"
fi
exit 0
