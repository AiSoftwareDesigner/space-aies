#!/usr/bin/env bash
# Pull homes/<acct>/.gemini/antigravity-cli/antigravity-oauth-token (+ config.json)
# from ECS sole writer. HARD: PCs never login/relogin/push; this script only pulls.
# Usage: pull_auth_from_server.sh [account_name]
#   no arg  -> rsync all homes/ token trees + config.json
#   name    -> lightweight scp of that account's oauth token only
set -euo pipefail
# Local pool root on THIS machine (each PC has its own homes path).
# Default: parent of bin/ (wherever this script lives). Override with AGY_HOME or AGY_POOL_DIR.
if [[ -n "${AGY_HOME:-}" ]]; then
  POOL_DIR="$AGY_HOME"
elif [[ -n "${AGY_POOL_DIR:-}" ]]; then
  POOL_DIR="$AGY_POOL_DIR"
else
  POOL_DIR="$(cd "$(dirname "$0")/.." && pwd)"
fi
# Same ECS ticket store, two routes. Try one; if it fails, use the other.
# Public 203.0.113.10 and Tailscale . AGY_POOL_HOST is tried first
# when set, then the route that worked last time, then whichever is left.
PUBLIC_HOST="203.0.113.10"
TAILSCALE_HOST="${AGY_POOL_TAILSCALE_HOST:-100.64.0.14}"
PRIMARY="${AGY_POOL_HOST:-$PUBLIC_HOST}"
REMOTE="${AGY_POOL_REMOTE:-/opt/agy-pool}"
USER="${AGY_POOL_USER:-root}"
ONLY_NAME="${1:-}"
TOKEN_REL=".gemini/antigravity-cli/antigravity-oauth-token"
CONNECT_TIMEOUT="${AGY_POOL_CONNECT_TIMEOUT:-8}"
SSH_OPTS=(-o StrictHostKeyChecking=no -o ConnectTimeout="$CONNECT_TIMEOUT" -o BatchMode=yes)
RSYNC_SSH=(ssh "${SSH_OPTS[@]}")
if [[ -n "${SSHPASS:-}" ]] && command -v sshpass >/dev/null; then
  RSYNC_RSH=(sshpass -e "${RSYNC_SSH[@]}")
  SCP_CMD=(sshpass -e scp "${SSH_OPTS[@]}")
else
  RSYNC_RSH=("${RSYNC_SSH[@]}")
  SCP_CMD=(scp "${SSH_OPTS[@]}")
fi

ROUTE_FILE="$POOL_DIR/state/pull-route"
ROUTE_HOSTS=()
add_route() {
  local h="$1" x
  [[ -n "$h" ]] || return 0
  for x in "${ROUTE_HOSTS[@]:-}"; do
    [[ "$x" == "$h" ]] && return 0
  done
  ROUTE_HOSTS+=("$h")
}
if [[ -f "$ROUTE_FILE" ]]; then
  add_route "$(tr -d '[:space:]' < "$ROUTE_FILE")"
fi
add_route "$PRIMARY"
add_route "$PUBLIC_HOST"
add_route "$TAILSCALE_HOST"
add_route "${AGY_POOL_TAILSCALE_NAME:-tx-sg}"

remember_route() {
  mkdir -p "$POOL_DIR/state"
  printf '%s\n' "$1" > "$ROUTE_FILE"
}

# Run a transfer for one host. Nonzero means this route failed; caller tries the next.
with_route() {
  local host="$1"
  shift
  echo "agy pull try ${USER}@${host}" >&2
  if "$@"; then
    remember_route "$host"
    echo "agy pull route ${host} ok" >&2
    return 0
  fi
  echo "agy pull route ${host} failed, next" >&2
  return 1
}

if [[ -n "$ONLY_NAME" ]]; then
  # Reject path traversal before constructing local/remote paths.
  [[ "$ONLY_NAME" =~ ^[a-z0-9][a-z0-9_-]{0,30}$ ]] || { echo "invalid account name" >&2; exit 64; }
  dest_dir="$POOL_DIR/homes/$ONLY_NAME/.gemini/antigravity-cli"
  mkdir -p "$dest_dir"
  chmod 700 "$POOL_DIR/homes/$ONLY_NAME" "$dest_dir"
  # The installed ticket stays 0444. Download privately beside it, then rename.
  umask 077
  tmp="$(mktemp "$dest_dir/.token-pull.XXXXXXXX")"
  trap 'rm -f -- "$tmp"' EXIT
  pulled_host=""
  for host in "${ROUTE_HOSTS[@]}"; do
    if with_route "$host" "${SCP_CMD[@]}" \
      "${USER}@${host}:${REMOTE}/homes/${ONLY_NAME}/${TOKEN_REL}" "$tmp"; then
      pulled_host="$host"
      break
    fi
    rm -f -- "$tmp"
    tmp="$(mktemp "$dest_dir/.token-pull.XXXXXXXX")"
  done
  [[ -n "$pulled_host" ]] || { echo "agy pull: every route failed" >&2; exit 1; }
  python3 - "$tmp" <<'PYVALIDATE'
import json, sys
try:
    with open(sys.argv[1]) as f:
        data = json.load(f)
    token = data.get("token", data) if isinstance(data, dict) else None
    if not isinstance(token, dict) or not isinstance(token.get("access_token"), str) or not token["access_token"].strip():
        raise ValueError("missing access token")
except (OSError, ValueError, TypeError):
    print("downloaded ticket failed JSON/access-token validation", file=sys.stderr)
    sys.exit(65)
PYVALIDATE
  chmod 444 "$tmp"
  mv -fT -- "$tmp" "$dest_dir/antigravity-oauth-token"
  trap - EXIT
  echo "Pulled ${ONLY_NAME} via ${pulled_host}: validated atomic replacement; token chmod 444."
  exit 0
fi

mkdir -p "$POOL_DIR/homes" "$POOL_DIR/state/keepalive"
CFG_TMP="$(mktemp "$POOL_DIR/.config-pull.XXXXXXXX")"
trap 'rm -f -- "$CFG_TMP"' EXIT
# Merge remote homes (token trees only on ECS) into local homes — no --delete, and NEVER blindly overwrite config.json
pulled_host=""
for host in "${ROUTE_HOSTS[@]}"; do
  if with_route "$host" rsync -az -e "${RSYNC_RSH[*]}" \
      "${USER}@${host}:${REMOTE}/homes/" \
      "$POOL_DIR/homes/" \
    && with_route "$host" rsync -az -e "${RSYNC_RSH[*]}" \
      "${USER}@${host}:${REMOTE}/config.json" \
      "$CFG_TMP"; then
    pulled_host="$host"
    break
  fi
done
[[ -n "$pulled_host" ]] || { echo "agy pull: every route failed" >&2; exit 1; }

POOL_DIR="$POOL_DIR" CFG_TMP="$CFG_TMP" python3 - <<'PYMERGE'
import fcntl, json, os, re, tempfile
from pathlib import Path

pool_dir = Path(os.environ["POOL_DIR"])
root_dir = pool_dir.parent.parent
cfg_path = pool_dir / "config.json"
remote_path = Path(os.environ["CFG_TMP"])
lock_path = pool_dir / ".config.json.lock"

def canon_em(e: str) -> str:
    s = str(e or "").strip().lower()
    if "@" not in s:
        return s
    loc, dom = s.split("@", 1)
    if dom in ("gmail.com", "googlemail.com"):
        loc = loc.split("+", 1)[0].replace(".", "")
        dom = "gmail.com"
    return f"{loc}@{dom}"

with open(lock_path, "a+", encoding="utf-8") as lf:
    fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
    remote_cfg = json.loads(remote_path.read_text(encoding="utf-8")) if remote_path.is_file() else {}
    local_cfg = json.loads(cfg_path.read_text(encoding="utf-8")) if cfg_path.is_file() else {}
    if not isinstance(remote_cfg, dict):
        remote_cfg = {}
    if not isinstance(local_cfg, dict):
        local_cfg = {}

    recycled_names = set()
    recycled_emails = set()
    rb_idx = root_dir / "state" / "antigravity_recycle_bin" / "index.json"
    if rb_idx.is_file():
        try:
            rb_doc = json.loads(rb_idx.read_text(encoding="utf-8"))
            for item in (rb_doc.get("items") or []):
                if isinstance(item, dict):
                    if item.get("account"):
                        recycled_names.add(str(item["account"]).strip())
                    if item.get("email"):
                        recycled_emails.add(canon_em(str(item["email"])))
        except Exception:
            pass
    tomb_dir = root_dir / "state" / "account-tombstones"
    if tomb_dir.is_dir():
        for td in tomb_dir.iterdir():
            m = re.match(r"^\d+_antigravity_(.+)$", td.name)
            if m:
                recycled_names.add(m.group(1))

    cap_path = pool_dir / "state" / "account-capabilities.json"
    cap_accts = {}
    if cap_path.is_file():
        try:
            cap_accts = (json.loads(cap_path.read_text(encoding="utf-8")).get("accounts") or {})
        except Exception:
            cap_accts = {}

    merged = dict(local_cfg)
    for k, v in remote_cfg.items():
        if k != "accounts":
            merged.setdefault(k, v)

    by_name = {}
    order = []
    seen_canons = {}

    for src_label, accts in (("remote", remote_cfg.get("accounts") or []), ("local", local_cfg.get("accounts") or [])):
        for row in accts:
            if not isinstance(row, dict) or not row.get("name"):
                continue
            nm = str(row["name"]).strip()
            if nm in recycled_names:
                continue
            if nm not in by_name:
                by_name[nm] = dict(row)
                order.append(nm)
            else:
                cur = by_name[nm]
                for fk, fv in row.items():
                    if fv not in (None, "", 0) and cur.get(fk) in (None, "", 0):
                        cur[fk] = fv
                if src_label == "local":
                    for lk in ("proxy_port", "proxy_node", "group", "email", "note"):
                        if row.get(lk) not in (None, "", 0):
                            cur[lk] = row[lk]
            em = canon_em(by_name[nm].get("email") or "")
            if em:
                seen_canons[em] = nm

    # Auto-recover any valid non-recycled home token directory missing from config.json
    homes_dir = pool_dir / "homes"
    if homes_dir.is_dir():
        candidates = []
        for hd in sorted(homes_dir.iterdir()):
            if not hd.is_dir() or hd.name.startswith(".") or hd.name in by_name or hd.name in recycled_names:
                continue
            if not re.match(r"^[a-z0-9][a-z0-9_-]{0,30}$", hd.name):
                continue
            tp = hd / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"
            if not tp.is_file() or tp.stat().st_size < 40:
                continue
            try:
                tdoc = json.loads(tp.read_text(encoding="utf-8"))
            except Exception:
                continue
            tnode = tdoc.get("token") if isinstance(tdoc.get("token"), dict) else tdoc
            rt = str((tnode or {}).get("refresh_token") or tdoc.get("refresh_token") or "").strip()
            if not rt:
                continue
            em_raw = str(tdoc.get("id_token_email") or tdoc.get("email") or "").strip()
            em_c = canon_em(em_raw)
            if em_c and em_c in recycled_emails:
                continue
            cap_row = cap_accts.get(hd.name) if isinstance(cap_accts.get(hd.name), dict) else {}
            ineligible = bool(cap_row.get("account_ineligible")) or str(cap_row.get("quota_error_code") or "") in ("VALIDATION_REQUIRED", "TOS_VIOLATION")
            candidates.append((hd.name, em_raw, em_c, int(tp.stat().st_mtime), ineligible, str(tdoc.get("oauth_client_key") or "antigravity_enterprise"), str(cap_row.get("subscription_tier") or "")))

        # Prefer eligible & newer mtime when multiple orphan dirs share the same canonical email
        best_by_email = {}
        for item in candidates:
            nm, em_raw, em_c, mtime, inelig, ckey, tier = item
            if em_c and em_c in seen_canons:
                continue
            key = em_c or f"slot:{nm}"
            prev = best_by_email.get(key)
            score = (0 if inelig else 1, mtime)
            if prev is None or score > prev[0]:
                best_by_email[key] = (score, item)

        for _, (nm, em_raw, em_c, mtime, inelig, ckey, tier) in sorted(best_by_email.values(), key=lambda x: x[1][0]):
            if inelig:
                continue
            note_parts = [p for p in [em_raw, "auto-recovered from homes/", ckey, tier] if p]
            entry = {
                "name": nm,
                "enabled": True,
                "mode": "home",
                "note": " | ".join(note_parts),
            }
            if em_raw:
                entry["email"] = em_raw
            by_name[nm] = entry
            order.append(nm)
            if em_c:
                seen_canons[em_c] = nm

    merged["accounts"] = [by_name[nm] for nm in order if nm in by_name]
    fd, tmp_out = tempfile.mkstemp(prefix=".config.merged.", dir=str(pool_dir))
    with os.fdopen(fd, "w", encoding="utf-8") as wf:
        json.dump(merged, wf, ensure_ascii=False, indent=2)
        wf.write(chr(10))
    os.chmod(tmp_out, 0o600)
    os.replace(tmp_out, cfg_path)
    print(f"Merged config.json safely: remote={len(remote_cfg.get('accounts') or [])} local={len(local_cfg.get('accounts') or [])} final={len(merged['accounts'])}")
PYMERGE
rm -f -- "$CFG_TMP"
trap - EXIT
# Phase-2: dirs stay writable for rsync; oauth token files read-only (444) so PCs cannot rewrite tickets
find "$POOL_DIR/homes" -type d -name antigravity-cli -exec chmod 700 {} \; 2>/dev/null || true
find "$POOL_DIR/homes" -name antigravity-oauth-token -exec chmod 444 {} \; 2>/dev/null || true
chmod 600 "$POOL_DIR/config.json" || true
echo "Pulled agy oauth+config via ${pulled_host} from ${USER}@${REMOTE} -> ${POOL_DIR}"
echo "POLICY: ThinkBook/雷神/box 只 pull；token chmod 444；写票只在 ECS keepalive/seed。"
wc -c "$POOL_DIR"/homes/*/.gemini/antigravity-cli/antigravity-oauth-token 2>/dev/null | sed "s|$POOL_DIR/||" || true
