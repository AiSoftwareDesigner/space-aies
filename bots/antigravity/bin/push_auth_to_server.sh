#!/usr/bin/env bash
# HARD POLICY (2026-10-27 Amanda revised):
# - Casual PC/雷神 push of Antigravity oauth tokens is FORBIDDEN (would overwrite ECS good tickets).
# - Captain ONE-SHOT seed AFTER successful ThinkBook local login:
#     AGY_ALLOW_SEED_PUSH=1 bash push_auth_to_server.sh <acct>
# - AGY_SEED_REQUIRE_FRESH=1 (default when set by thinkbook_login_seed_ecs.sh): refuse unless
#   token mtime is recent relative to AGY_SEED_RUN_START / now, has refresh_token, and
#   access expiry is not long-stale. Prevents seeding pre-existing dead tokens.
# - Alternative: scp/rsync only the oauth token file to ECS (see SERVER-SYNC.md /
#   thinkbook_login_seed_ecs.sh). Do NOT install browsers on ECS for login.
set -euo pipefail

if [[ "${AGY_ALLOW_SEED_PUSH:-}" != "1" ]]; then
  echo "FORBIDDEN: casual push of Antigravity tokens is banned." >&2
  echo "禁止：日常禁止 push（会用本地旧票盖掉 ECS 好票）。雷神/其它 PC 只允许 pull。" >&2
  echo "队长在 ThinkBook 本机登录成功后的受控种子写票：" >&2
  echo "  AGY_ALLOW_SEED_PUSH=1 $0 <acct>" >&2
  echo "或单文件 scp/rsync → root@203.0.113.10:/opt/agy-pool/homes/<acct>/.../antigravity-oauth-token" >&2
  echo "票仓：root@203.0.113.10:/opt/agy-pool （禁止在 ECS 装浏览器登录）" >&2
  exit 1
fi

POOL_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# Multi-route ECS (public + Tailscale). Sticky last-good in state/ecs-route.
POOL_ROUTE_LABEL="agy"
POOL_USER="${AGY_POOL_USER:-root}"
# shellcheck source=/dev/null
source "/home/ubuntu/ai-group-chat/bots/shared/pool_ecs_routes.sh"
pool_ecs_build_routes "${AGY_POOL_HOST:-}"

HOST="$(pool_ecs_pick_host)"
REMOTE="${AGY_POOL_REMOTE:-/opt/agy-pool}"
USER="${AGY_POOL_USER:-root}"
ONLY_NAME="${1:-}"
SSH_OPTS=(-o StrictHostKeyChecking=no -o ConnectTimeout="${POOL_CONNECT_TIMEOUT:-8}")
if [[ -n "${SSHPASS:-}" ]] && command -v sshpass >/dev/null; then
  RSYNC_RSH=(sshpass -e ssh "${SSH_OPTS[@]}")
  SSH_CMD=(sshpass -e ssh "${SSH_OPTS[@]}")
else
  RSYNC_RSH=(ssh "${SSH_OPTS[@]}")
  SSH_CMD=(ssh "${SSH_OPTS[@]}")
fi

token_path() {
  local name="$1"
  echo "$POOL_DIR/homes/$name/.gemini/antigravity-cli/antigravity-oauth-token"
}

enabled_names() {
  POOL_CONFIG="$POOL_DIR/config.json" python3 - <<'PY'
import json, os, sys
path = os.environ["POOL_CONFIG"]
try:
    cfg = json.load(open(path, encoding="utf-8"))
except (OSError, ValueError) as e:
    print(f"cannot read config: {e}", file=sys.stderr)
    sys.exit(1)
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
  echo "No accounts to seed-push" >&2
  exit 0
fi

# Prefer seeding a single named acct; refuse blanket push without a name to limit blast radius
if [[ -z "$ONLY_NAME" ]]; then
  echo "REFUSE: AGY_ALLOW_SEED_PUSH requires an account name: $0 <acct>" >&2
  echo "拒绝：受控种子必须指定账号，禁止无参数全量 push。" >&2
  exit 2
fi

pushed=0
for name in "${names[@]}"; do
  [[ -n "$name" ]] || continue
  local_tok="$(token_path "$name")"
  if [[ ! -f "$local_tok" ]]; then
    echo "skip $name: missing local antigravity-oauth-token" >&2
    continue
  fi
  bytes=$(wc -c < "$local_tok" | tr -d ' ')
  if [[ "$bytes" -lt 40 ]]; then
    echo "skip $name: token too small ($bytes) — refuse seed empty shell" >&2
    continue
  fi
  # JSON / refresh_token + optional freshness gate
  if ! POOL_TOKEN="$local_tok" \
      AGY_SEED_REQUIRE_FRESH="${AGY_SEED_REQUIRE_FRESH:-0}" \
      AGY_SEED_RUN_START="${AGY_SEED_RUN_START:-0}" \
      AGY_SEED_MAX_AGE_SEC="${AGY_SEED_MAX_AGE_SEC:-900}" python3 - <<'PY'
import json, os, sys, time
from datetime import datetime
p = os.environ["POOL_TOKEN"]
require_fresh = os.environ.get("AGY_SEED_REQUIRE_FRESH") == "1"
run_start = int(float(os.environ.get("AGY_SEED_RUN_START") or "0"))
max_age = int(os.environ.get("AGY_SEED_MAX_AGE_SEC") or "900")
try:
    t = json.load(open(p, encoding="utf-8"))
except Exception as e:
    print(f"bad json: {e}", file=sys.stderr)
    sys.exit(1)
nested = t.get("token") if isinstance(t.get("token"), dict) else {}
if not (t.get("refresh_token") or t.get("refreshToken") or nested.get("refresh_token") or nested.get("refreshToken")):
    print("refuse: no refresh_token key", file=sys.stderr)
    sys.exit(1)
st = os.stat(p)
mtime = int(st.st_mtime)
age = int(time.time() - mtime)
print(f"sanity ok size={st.st_size} mtime={mtime} age_sec={age} require_fresh={require_fresh}", flush=True)
if require_fresh:
    if run_start and mtime < run_start - 5:
        print(f"refuse: token mtime {mtime} older than run_start {run_start} (stale pre-existing)", file=sys.stderr)
        sys.exit(2)
    if age > max_age:
        print(f"refuse: token age_sec={age} > max {max_age}", file=sys.stderr)
        sys.exit(2)
    exp = nested.get("expiry") or t.get("expiry")
    if exp:
        try:
            s = str(exp).replace("Z", "+00:00")
            if "." in s:
                head, tail = s.split(".", 1)
                frac = "".join(ch for ch in tail if ch.isdigit())
                tz = "".join(ch for ch in tail if not ch.isdigit())
                s = f"{head}.{frac[:6]}{tz}"
            dt = datetime.fromisoformat(s)
            # allow short skew; reject if access expired > 2h ago (clearly not this login)
            if dt.timestamp() < time.time() - 7200:
                print(f"refuse: access expiry far past: {exp}", file=sys.stderr)
                sys.exit(2)
        except Exception as e:
            print(f"warn: expiry parse {e}", file=sys.stderr)
sys.exit(0)
PY
  then
    echo "skip $name: token failed sanity/freshness check" >&2
    continue
  fi
  rdir="${REMOTE}/homes/${name}/.gemini/antigravity-cli"
  "${SSH_CMD[@]}" "${USER}@${HOST}" "mkdir -p -m 700 '${REMOTE}/homes/${name}' '${REMOTE}/homes/${name}/.gemini' '${rdir}'"
  rsync -az -e "${RSYNC_RSH[*]}" \
    "$local_tok" \
    "${USER}@${HOST}:${rdir}/antigravity-oauth-token"
  "${SSH_CMD[@]}" "${USER}@${HOST}" "chmod 600 '${rdir}/antigravity-oauth-token'" || true
  ENTRY_B64="$(POOL_CONFIG="$POOL_DIR/config.json" POOL_TOKEN="$local_tok" ACCT_NAME="$name" python3 - <<'PYENTRY'
import base64, json, os
name = os.environ["ACCT_NAME"]
cfg_p = os.environ["POOL_CONFIG"]
tok_p = os.environ["POOL_TOKEN"]
entry = None
try:
    cfg = json.load(open(cfg_p, encoding="utf-8"))
    for a in (cfg.get("accounts") or []):
        if isinstance(a, dict) and a.get("name") == name:
            entry = {k: v for k, v in a.items() if k in ("name", "enabled", "mode", "email", "note")}
            break
except Exception:
    pass
if not entry:
    em = ""
    ck = "antigravity_enterprise"
    try:
        td = json.load(open(tok_p, encoding="utf-8"))
        em = str(td.get("id_token_email") or td.get("email") or "").strip()
        ck = str(td.get("oauth_client_key") or ck).strip()
    except Exception:
        pass
    entry = {"name": name, "enabled": True, "mode": "home", "note": f"{em} | seeded {ck}".strip(" |")}
    if em:
        entry["email"] = em
entry["name"] = name
entry.setdefault("enabled", True)
entry.setdefault("mode", "home")
raw = json.dumps(entry, ensure_ascii=False).encode("utf-8")
print(base64.b64encode(raw).decode("ascii"))
PYENTRY
)"
  "${SSH_CMD[@]}" "${USER}@${HOST}" "REMOTE_DIR='${REMOTE}' ENTRY_B64='${ENTRY_B64}' python3 -" <<'PYECS'
import base64, fcntl, json, os, tempfile
rdir = os.environ["REMOTE_DIR"]
cfg_p = os.path.join(rdir, "config.json")
lk_p = os.path.join(rdir, ".config.json.lock")
entry = json.loads(base64.b64decode(os.environ["ENTRY_B64"]).decode("utf-8"))
with open(lk_p, "a+", encoding="utf-8") as lf:
    fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
    cfg = json.load(open(cfg_p, encoding="utf-8")) if os.path.isfile(cfg_p) else {"accounts": []}
    accts = cfg.setdefault("accounts", [])
    hit = next((a for a in accts if isinstance(a, dict) and a.get("name") == entry["name"]), None)
    if hit is None:
        accts.append(entry)
    else:
        hit["enabled"] = entry.get("enabled", True)
        hit["mode"] = entry.get("mode", "home")
        if entry.get("email"):
            hit["email"] = entry["email"]
        if entry.get("note"):
            hit["note"] = entry["note"]
    fd, tmp = tempfile.mkstemp(prefix=".cfg.", dir=rdir)
    with os.fdopen(fd, "w", encoding="utf-8") as wf:
        json.dump(cfg, wf, ensure_ascii=False, indent=2)
        wf.write(chr(10))
    os.chmod(tmp, 0o600)
    os.replace(tmp, cfg_p)
print("ECS config.json upserted:", entry["name"], "total=", len(accts))
PYECS
  echo "SEED-pushed homes/${name}/.../antigravity-oauth-token ($bytes bytes) + synced ECS config.json"
  pushed=$((pushed + 1))
done

echo "Captain seed pushed ${pushed} oauth token(s) -> ${USER}@${HOST}:${REMOTE}"
echo "NOTE: ECS is token store only. Do NOT install browsers on ECS for login. Other PCs pull only."
[[ "$pushed" -gt 0 ]] || exit 14
