# pool_ecs_routes.sh

Multi-route access to the ECS ticket store for all bot account pools.

## Routes (ordered, unique)

1. Sticky last-good: `<pool>/state/ecs-route`
2. Explicit `POOL_HOST` / `CHATGPT_POOL_HOST` / `AGY_POOL_HOST` / `CHATGPTWEB_POOL_HOST`
3. Public `203.0.113.20`
4. Tailscale IP `100.64.0.16`
5. Tailscale MagicDNS `ecs-old`

Pull/push **probe** SSH and stick to the first that works.

## Wired

- chatgpt + chatgpt-codex `{pull,push}_auth_*`
- chatgpt-web `{pull,push}_auth_*`
- antigravity `push_auth_*` (pull already multi-route; also tries `ecs-old`)
