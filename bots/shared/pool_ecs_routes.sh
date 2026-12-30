#!/usr/bin/env bash
# Multi-route ECS ticket store access (public IP + Tailscale + sticky last-good).
# Source from pool pull/push scripts after POOL_DIR is known.
#
# Expected caller env (optional overrides):
#   POOL_DIR                 local pool root (for state/ecs-route sticky file)
#   POOL_ROUTE_LABEL         log prefix (chatgpt|agy|chatgptweb|...)
#   POOL_PUBLIC_HOST         default 203.0.113.10
#   POOL_TAILSCALE_HOST      default 
#   POOL_TAILSCALE_NAME      default tx-sg (MagicDNS; tried if resolvable)
#   POOL_HOST / CHATGPT_POOL_HOST / AGY_POOL_HOST / CHATGPTWEB_POOL_HOST
#                            primary preference (tried early)
#   POOL_CONNECT_TIMEOUT     ssh ConnectTimeout seconds (default 8)
#   POOL_USER                ssh user (default root) — only for reachability probe
#
# Exports:
#   POOL_ROUTE_HOSTS=(...)   ordered unique candidates
#   pool_ecs_remember_route <host>
#   pool_ecs_with_route <host> <cmd...>
#   pool_ecs_pick_host       -> prints first reachable host; exit 1 if none
#   pool_ecs_run_first_ok <fn>  call fn "$host"; first success wins

POOL_PUBLIC_HOST="${POOL_PUBLIC_HOST:-203.0.113.10}"
POOL_TAILSCALE_HOST="${POOL_TAILSCALE_HOST:-100.64.0.14}"
POOL_TAILSCALE_NAME="${POOL_TAILSCALE_NAME:-tx-sg}"
POOL_CONNECT_TIMEOUT="${POOL_CONNECT_TIMEOUT:-8}"
POOL_ROUTE_LABEL="${POOL_ROUTE_LABEL:-pool}"
POOL_USER="${POOL_USER:-root}"

_pool_ecs_add_route() {
  local h="$1" x
  [[ -n "$h" ]] || return 0
  for x in "${POOL_ROUTE_HOSTS[@]:-}"; do
    [[ "$x" == "$h" ]] && return 0
  done
  POOL_ROUTE_HOSTS+=("$h")
}

pool_ecs_build_routes() {
  local primary="${1:-}" sticky=""
  POOL_ROUTE_HOSTS=()
  if [[ -n "${POOL_DIR:-}" && -f "$POOL_DIR/state/ecs-route" ]]; then
    sticky="$(tr -d '[:space:]' < "$POOL_DIR/state/ecs-route" || true)"
    _pool_ecs_add_route "$sticky"
  fi
  # explicit primary from caller / env family
  if [[ -z "$primary" ]]; then
    primary="${POOL_HOST:-${CHATGPT_POOL_HOST:-${AGY_POOL_HOST:-${CHATGPTWEB_POOL_HOST:-}}}}"
  fi
  _pool_ecs_add_route "$primary"
  _pool_ecs_add_route "$POOL_PUBLIC_HOST"
  _pool_ecs_add_route "$POOL_TAILSCALE_HOST"
  # MagicDNS name if distinct
  if [[ -n "$POOL_TAILSCALE_NAME" && "$POOL_TAILSCALE_NAME" != "$POOL_TAILSCALE_HOST" && "$POOL_TAILSCALE_NAME" != "$POOL_PUBLIC_HOST" ]]; then
    _pool_ecs_add_route "$POOL_TAILSCALE_NAME"
  fi
}

pool_ecs_remember_route() {
  local host="$1"
  [[ -n "${POOL_DIR:-}" ]] || return 0
  mkdir -p "$POOL_DIR/state"
  printf '%s\n' "$host" > "$POOL_DIR/state/ecs-route"
}

pool_ecs_with_route() {
  local host="$1"
  shift
  echo "${POOL_ROUTE_LABEL} route try ${POOL_USER}@${host}" >&2
  if "$@"; then
    pool_ecs_remember_route "$host"
    echo "${POOL_ROUTE_LABEL} route ${host} ok" >&2
    return 0
  fi
  echo "${POOL_ROUTE_LABEL} route ${host} failed, next" >&2
  return 1
}

pool_ecs_host_reachable() {
  local host="$1"
  ssh -o StrictHostKeyChecking=no -o BatchMode=yes -o ConnectTimeout="$POOL_CONNECT_TIMEOUT" \
    "${POOL_USER}@${host}" "true" >/dev/null 2>&1
}

# Print first reachable host; remember it. Exit 1 if all fail.
pool_ecs_pick_host() {
  local host
  [[ ${#POOL_ROUTE_HOSTS[@]} -gt 0 ]] || pool_ecs_build_routes
  for host in "${POOL_ROUTE_HOSTS[@]}"; do
    echo "${POOL_ROUTE_LABEL} probe ${POOL_USER}@${host}" >&2
    if pool_ecs_host_reachable "$host"; then
      pool_ecs_remember_route "$host"
      echo "${POOL_ROUTE_LABEL} picked ${host}" >&2
      printf '%s\n' "$host"
      return 0
    fi
    echo "${POOL_ROUTE_LABEL} probe ${host} failed" >&2
  done
  echo "${POOL_ROUTE_LABEL}: every ECS route failed (tried: ${POOL_ROUTE_HOSTS[*]})" >&2
  return 1
}

# Call: pool_ecs_run_first_ok my_fn
# my_fn receives host as $1 and must return 0 on success.
pool_ecs_run_first_ok() {
  local fn="$1" host
  shift || true
  [[ ${#POOL_ROUTE_HOSTS[@]} -gt 0 ]] || pool_ecs_build_routes
  for host in "${POOL_ROUTE_HOSTS[@]}"; do
    if pool_ecs_with_route "$host" "$fn" "$host" "$@"; then
      return 0
    fi
  done
  echo "${POOL_ROUTE_LABEL}: every ECS route failed (tried: ${POOL_ROUTE_HOSTS[*]})" >&2
  return 1
}
