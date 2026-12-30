#!/usr/bin/env bash
# Pull ChatGPT pool from ECS. NEVER refreshes tokens.
# HARD 2026-10-27: after pull, auth.json is chmod 444 so local Codex cannot rewrite refresh_token.
# HARD 2026-10-27b: also pull ECS accounts-status; merge so false local「需登录」is cleared when ECS ok.
# HARD 2026-11-25: stage into homes.staging and strip refresh_token BEFORE atomic install into homes/.
set -euo pipefail
POOL_DIR="$(cd "$(dirname "$0")/.." && pwd)"
mkdir -p "$POOL_DIR/state/keepalive"
LOCK_FILE="$POOL_DIR/state/keepalive/pull.lock"
exec 9>"$LOCK_FILE"
if ! flock -n 9; then
  echo "pull_auth_from_server already running; skip"
  exit 0
fi


# GUARD_ISOLATED_GW_MASTER_20261221: Never let legacy ECS (203.0.113.10) wipe :8047 isolated master config/pool
if [[ "${CHATGPT_FORCE_ECS_PULL:-0}" != "1" ]] && [[ -f "${HOME}/.codex-gateway/config.json" ]]; then
  if python3 - <<'PYGUARD'
import json
from pathlib import Path
try:
    c = json.loads((Path.home() / ".codex-gateway/config.json").read_text(encoding="utf-8"))
    raise SystemExit(0 if not c.get("upstream_gateway_urls") else 1)
except Exception:
    raise SystemExit(1)
PYGUARD
  then
    echo "[pull_auth_from_server] Local :8047 codex-gateway is master (isolated full-RT pool); skipping ECS pull/overwrite."
    exit 0
  fi
fi

HOST="${CHATGPT_POOL_HOST:-203.0.113.10}"
REMOTE="${CHATGPT_POOL_REMOTE:-/opt/chatgpt-pool}"
USER="${CHATGPT_POOL_USER:-root}"
ONLY_NAME="${1:-}"
SSH_OPTS=(-o StrictHostKeyChecking=no -o ConnectTimeout=15)
if [[ -n "${SSHPASS:-}" ]] && command -v sshpass >/dev/null; then
  RSYNC_RSH=(sshpass -e ssh "${SSH_OPTS[@]}")
  SCP_CMD=(sshpass -e scp "${SSH_OPTS[@]}")
else
  RSYNC_RSH=(ssh "${SSH_OPTS[@]}")
  SCP_CMD=(scp "${SSH_OPTS[@]}")
fi

pull_and_merge_ecs_status() {
  mkdir -p "$POOL_DIR/state/keepalive"
  local tmp="$POOL_DIR/state/ecs-status.json.tmp.$$"
  if ssh "${SSH_OPTS[@]}" "${USER}@${HOST}" "test -f ${REMOTE}/state/accounts-status.json"; then
    if "${SCP_CMD[@]}" "${USER}@${HOST}:${REMOTE}/state/accounts-status.json" "$tmp" 2>/dev/null; then
      mv -f "$tmp" "$POOL_DIR/state/ecs-status.json"
    else
      rm -f "$tmp" 2>/dev/null || true
    fi
  fi
  POOL_DIR="$POOL_DIR" ONLY_NAME="${ONLY_NAME:-}" python3 - <<'PY'
import json, os, sys
from pathlib import Path
root = Path(os.environ["POOL_DIR"])
sys.path.insert(0, str(root))
import pool as P

cfg = P.load_config()
allowed = {a.get("name") for a in (cfg.get("accounts") or []) if a.get("name")}
ecs_path = root / "state" / "ecs-status.json"
ecs_st = {}
if ecs_path.is_file():
    try:
        ecs_st = json.loads(ecs_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        ecs_st = {}
P._ECS_STATUS_CACHE = {"ts": __import__("time").time(), "data": ecs_st, "err": ""}
actions = P.merge_local_status_from_ecs(ecs_st, caller="pull_auth_from_server", cfg=cfg)
with P._locked_status() as st:
    acc = st.get("accounts") or {}
    st["accounts"] = {k: v for k, v in acc.items() if k in allowed}
cleared = [a["account"] for a in actions if a.get("action") == "cleared_local"]
kept = [a["account"] for a in actions if a.get("action") == "kept_invalid"]
print(f"ecs_status_keys={len((ecs_st.get('accounts') or {}))} local_pruned={len(allowed)} cleared={cleared} kept_invalid={kept}")
PY
}

if [[ -n "$ONLY_NAME" ]]; then
  mkdir -p "$POOL_DIR/homes/$ONLY_NAME"
  TMP_AUTH="$POOL_DIR/homes/$ONLY_NAME/auth.json.tmp.$$"
  "${SCP_CMD[@]}" "${USER}@${HOST}:${REMOTE}/homes/${ONLY_NAME}/auth.json" "$TMP_AUTH"
  POOL_DIR="$POOL_DIR" TMP_AUTH="$TMP_AUTH" DST_AUTH="$POOL_DIR/homes/$ONLY_NAME/auth.json" python3 - <<'PY'
import json, os, sys
sys.path.insert(0, os.environ["POOL_DIR"])
import pool as P
tmp = os.environ["TMP_AUTH"]
dst = os.environ["DST_AUTH"]
changed = 0
if os.environ.get("CHATGPT_KEEP_LOCAL_RT") != "1":
    with open(tmp, encoding="utf-8") as f:
        data = json.load(f)
    tokens = data.get("tokens")
    if isinstance(tokens, dict) and "access_token" in tokens:
        if tokens.get("refresh_token") != P.LOCAL_RT_PLACEHOLDER:
            tokens["refresh_token"] = P.LOCAL_RT_PLACEHOLDER
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f)
            changed = 1
os.chmod(tmp, 0o444)
os.replace(tmp, dst)
print(f"stripped_refresh_token={changed}")
PY
  bytes=$(wc -c < "$POOL_DIR/homes/$ONLY_NAME/auth.json" | tr -d ' ')
  echo "Pulled homes/${ONLY_NAME}/auth.json ($bytes bytes) [readonly, refresh_token replaced locally]"
  if [[ "$bytes" -lt 1000 ]]; then
    echo "WARN: auth.json suspiciously small" >&2
    exit 1
  fi
  pull_and_merge_ecs_status || true
  exit 0
fi

STAGING="$POOL_DIR/homes.staging"
mkdir -p "$POOL_DIR/homes" "$STAGING"
find "$STAGING" -name auth.json -type f -exec chmod u+w {} + 2>/dev/null || true
rsync -az --delete -e "${RSYNC_RSH[*]}" \
  --exclude 'sessions/' --exclude 'tmp/' --exclude 'cache/' --exclude 'plugins/' \
  "${USER}@${HOST}:${REMOTE}/homes/" "$STAGING/"
CFG_TMP="$POOL_DIR/config.json.tmp.$$"
rsync -az -e "${RSYNC_RSH[*]}" \
  "${USER}@${HOST}:${REMOTE}/config.json" "$CFG_TMP"
POOL_DIR="$POOL_DIR" CFG_TMP="$CFG_TMP" python3 - <<'PYCGMERGE'
import json, os, tempfile
from pathlib import Path
pdir = Path(os.environ["POOL_DIR"])
cfg_p = pdir / "config.json"
rem_p = Path(os.environ["CFG_TMP"])
rcfg = json.loads(rem_p.read_text(encoding="utf-8")) if rem_p.is_file() else {}
lcfg = json.loads(cfg_p.read_text(encoding="utf-8")) if cfg_p.is_file() else {}
by_name = {}
order = []
for row in (rcfg.get("accounts") or []) + (lcfg.get("accounts") or []):
    if isinstance(row, dict) and row.get("name"):
        nm = str(row["name"])
        if nm not in by_name:
            by_name[nm] = dict(row)
            order.append(nm)
        else:
            for k, v in row.items():
                if v not in (None, "", 0) and by_name[nm].get(k) in (None, "", 0):
                    by_name[nm][k] = v
merged = dict(lcfg)
for k, v in rcfg.items():
    if k != "accounts":
        merged.setdefault(k, v)
merged["accounts"] = [by_name[n] for n in order]
fd, tmp = tempfile.mkstemp(prefix=".cgcfg.", dir=str(pdir))
with os.fdopen(fd, "w", encoding="utf-8") as wf:
    json.dump(merged, wf, ensure_ascii=False, indent=2)
    wf.write(chr(10))
os.chmod(tmp, 0o600)
os.replace(tmp, cfg_p)
rem_p.unlink(missing_ok=True)
PYCGMERGE

POOL_DIR="$POOL_DIR" STAGING="$STAGING" python3 - <<'PY'
import json, os, shutil, sys
from pathlib import Path

root = Path(os.environ["POOL_DIR"])
staging = Path(os.environ["STAGING"])
homes = root / "homes"
sys.path.insert(0, str(root))
import pool as P

keep_rt = os.environ.get("CHATGPT_KEEP_LOCAL_RT") == "1"
stripped = 0
installed = 0

for acct_dir in sorted(staging.iterdir()):
    if not acct_dir.is_dir():
        continue
    dst_dir = homes / acct_dir.name
    dst_dir.mkdir(parents=True, exist_ok=True)
    for item in acct_dir.iterdir():
        dst_item = dst_dir / item.name
        if item.name == "auth.json" and item.is_file():
            try:
                os.chmod(item, 0o600)
                data = json.loads(item.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            tokens = data.get("tokens")
            if not keep_rt and isinstance(tokens, dict) and "access_token" in tokens:
                if tokens.get("refresh_token") != P.LOCAL_RT_PLACEHOLDER:
                    tokens["refresh_token"] = P.LOCAL_RT_PLACEHOLDER
                    item.write_text(json.dumps(data), encoding="utf-8")
                    stripped += 1
            raw = item.read_bytes()
            same = False
            if dst_item.is_file():
                try:
                    same = (dst_item.read_bytes() == raw)
                except OSError:
                    same = False
            if not same:
                tmp = dst_dir / f"auth.json.tmp.{os.getpid()}"
                tmp.write_bytes(raw)
                os.chmod(tmp, 0o444)
                os.replace(tmp, dst_item)
                installed += 1
            else:
                try:
                    os.chmod(dst_item, 0o444)
                except OSError:
                    pass
        elif item.is_file():
            shutil.copy2(item, dst_item)

print(f"stripped_refresh_token={stripped} installed_auth={installed}")
PY

pull_and_merge_ecs_status
echo "Pulled auth+config+status from ${USER}@${HOST}:${REMOTE} -> $POOL_DIR (staged+stripped before atomic install, 444 readonly)"
POOL_DIR="$POOL_DIR" python3 - <<'PY'
import json, os, sys
from pathlib import Path
root = Path(os.environ["POOL_DIR"])
cfg = json.loads((root / "config.json").read_text(encoding="utf-8"))
ok = 0
bad = []
for a in cfg.get("accounts") or []:
    if not a.get("enabled", True):
        continue
    name = a.get("name") or ""
    p = root / "homes" / name / "auth.json"
    n = p.stat().st_size if p.is_file() else 0
    if n >= 1000:
        ok += 1
    else:
        bad.append(f"{name}:{n}")
print(f"enabled_with_auth={ok} bad={bad}")
if ok < 1:
    sys.exit(1)
PY

# Notify local codex-gateway (:8047) to reload new/refreshed accounts and auto-bind Clash slots
python3 - <<'PY' || true
import json, urllib.request
from pathlib import Path
cfg_p = Path.home() / ".codex-gateway/config.json"
if cfg_p.is_file():
    cfg = json.loads(cfg_p.read_text())
    if not cfg.get("upstream_gateway_urls"):
        port = int(cfg.get("port") or 8047)
        key = str(cfg.get("api_key") or "")
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/admin/reload",
            data=b"{}",
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            method="POST",
        )
        urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=4.0).read()
        print("codex-gateway reloaded")
PY
