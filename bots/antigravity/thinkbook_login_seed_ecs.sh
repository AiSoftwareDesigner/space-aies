#!/usr/bin/env bash
# ThinkBook hardened Antigravity login → seed oauth token to ECS (Amanda 2026-10-27).
# Login runner: ThinkBook. Token authority: ECS /opt/agy-pool. No casual full-tree push.
# HARD: never seed pre-existing / stale tokens. Fresh mtime this run + oauth OK + check OK.
set -euo pipefail
# Amanda 2026-10-27: login moved to Grok Bot box. ThinkBook Chrome login forbidden by default.
if [ "${AGY_FORCE_THINKBOOK_LOGIN:-0}" != "1" ]; then
  echo "FORBIDDEN: agy Google OAuth login runs on Grok Bot box (/home/box/agy-login), not ThinkBook Chrome." >&2
  echo "禁止：agy Google 登录在 Grok Bot box；ThinkBook 只用凭据/SSH/pull。ECS 只存票。" >&2
  echo "Override only with AGY_FORCE_THINKBOOK_LOGIN=1 (not normal)." >&2
  exit 9
fi

DIR="$(cd "$(dirname "$0")" && pwd)"
ACCT="${1:?usage: thinkbook_login_seed_ecs.sh <acct>}"

case "$ACCT" in
  acct14) echo "REFUSE: acct14 cloud_restricted" >&2; exit 3 ;;
  acct1|acct4|acct7|acct11|acct12|acct13)
    if [ "${FORCE_GREEN:-0}" != "1" ]; then
      echo "REFUSE: $ACCT green/protected" >&2; exit 3
    fi
    ;;
esac

export AGY_HOME="$DIR"
export AGY_ALLOW_LOCAL_LOGIN=1
# Amanda 2026-10-27: default OFF residential; Clash :7890 for Google login.
export AGY_RESIDENTIAL="${AGY_RESIDENTIAL:-0}"
export AGY_NO_SMS_BURN="${AGY_NO_SMS_BURN:-1}"
export DISPLAY="${DISPLAY:-:0}"
export PYTHONPATH="$DIR:${PYTHONPATH:-}"
export CAPSOLVER_KEY_PATH="${CAPSOLVER_KEY_PATH:-/home/ubuntu/softwares/antigravity-skills/platform-pool/credentials/capsolver_key.json}"

LOG="$DIR/state/login-tb-${ACCT}-$(date +%Y%m%d-%H%M%S).log"
mkdir -p "$DIR/state" "$DIR/chrome-profiles/$ACCT"
exec > >(tee -a "$LOG") 2>&1
RUN_START_EPOCH="$(date +%s)"
echo "== $(date '+%F %T %z') ThinkBook hardened login+seed acct=$ACCT =="
echo "SOP: clash_or_residential isolated_chrome no_sms_burn capsolver prefer_totp seed_ecs_only_if_fresh"
echo "RUN_START_EPOCH=$RUN_START_EPOCH AGY_RESIDENTIAL=$AGY_RESIDENTIAL"

# proxies (+ optional sticky residential)
source "$DIR/ensure_login_proxies.sh"
if [ "${AGY_RESIDENTIAL}" = "1" ]; then
  trap '"$DIR/stop_residential_tunnel.sh" || true' EXIT
  # ensure_login_proxies starts tunnel async — wait up to ~25s
  up=0
  for i in $(seq 1 25); do
    if (echo >/dev/tcp/127.0.0.1/18899) 2>/dev/null; then up=1; break; fi
    sleep 1
  done
  if [ "$up" != "1" ]; then
    echo "FAIL: residential :18899 not up after wait" >&2; exit 4
  fi
  echo "OK sticky residential :18899"
else
  echo "OK non-residential chrome_proxy=${AGY_CHROME_PROXY:-unset} (Clash path)"
fi

PROF="$DIR/chrome-profiles/$ACCT"
if [ -d "$PROF/Default" ]; then echo "WARM_PROFILE $PROF"; else echo "COLD_PROFILE $PROF"; python3 "$DIR/chrome_profile.py" "$ACCT" || true; fi

# matrix (never print password)
python3 - <<PY
import json
from pathlib import Path
db=json.loads(Path("$DIR/skills/google-account-matrix/data/google_accounts_database.json").read_text())
row=next((a for a in db["accounts"] if a.get("agy_slot")=="$ACCT"), None)
assert row, "no matrix row"
print("email=", row.get("email"))
print("has_2fa=", bool(row.get("2fa_key")))
print("has_sms_api=", bool(row.get("sms_api")))
print("has_password=", bool(row.get("password")))
PY

CLI="$DIR/homes/$ACCT/.gemini/antigravity-cli"
TOKEN="$CLI/antigravity-oauth-token"
BAK="$DIR/state/relogin-bak-$(date +%Y%m%d-%H%M%S)-$ACCT"
RESULT_FLAG="$DIR/state/totp-enroll/${ACCT}_RESULT.json"
mkdir -p "$CLI" "$BAK" "$DIR/state/totp-enroll"
PRE_MTIME=0
PRE_SIZE=0
if [ -f "$TOKEN" ]; then
  PRE_MTIME="$(stat -c %Y "$TOKEN")"
  PRE_SIZE="$(stat -c %s "$TOKEN")"
  cp -a "$TOKEN" "$BAK/"
  echo "backed up prior token mtime=$PRE_MTIME size=$PRE_SIZE -> $BAK"
  # Move aside so a failed login cannot leave the old file looking like a fresh grant
  mv "$TOKEN" "$TOKEN.prelogin-aside"
  echo "ASIDE stale token for duration of login (refuse seed-of-old)"
fi
# Clear prior RESULT so we do not reuse an old oauth-ok flag
rm -f "$RESULT_FLAG"

# Prefer auton_captcha_login (CapSolver+vision).
AUTON="$DIR/state/totp-enroll/auton_captcha_login.py"
if [ "${AGY_RESIDENTIAL}" = "1" ]; then
  export AGY_CHROME_PROXY="${AGY_CHROME_PROXY:-http://127.0.0.1:18899}"
else
  export AGY_CHROME_PROXY="${AGY_CHROME_PROXY:-http://127.0.0.1:7890}"
fi
cd "$DIR"
set +e
python3 "$AUTON" "$ACCT"
rc=$?
set -e
echo "== auton rc=$rc =="

# Restore aside only on failure paths below — never treat aside as fresh.
restore_aside() {
  if [ ! -f "$TOKEN" ] && [ -f "$TOKEN.prelogin-aside" ]; then
    mv "$TOKEN.prelogin-aside" "$TOKEN"
    echo "RESTORED prelogin aside token locally (NOT seeded)"
  fi
}

# Amanda HARD: wrong password / SMS / timeout → leave Chrome open; keep residential tunnel.
# Closing browser resets passed captcha steps — forbidden.
if [ ! -f "$TOKEN" ] || [ "$(wc -c < "$TOKEN")" -le 40 ]; then
  action=""
  if [ -f "$RESULT_FLAG" ]; then
    action=$(python3 -c "import json,sys; print(json.load(open(sys.argv[1])).get('action',''))" "$RESULT_FLAG" 2>/dev/null || true)
  fi
  case "$action" in
    wrong_password|sms_needed|token_timeout)
      echo "BROWSER_LEFT_OPEN action=$action acct=$ACCT — disarm tunnel trap; do NOT kill Chrome"
      trap - EXIT
      restore_aside
      [ -f "$RESULT_FLAG" ] && echo "RESULT=$(cat "$RESULT_FLAG")"
      echo "KEEP_TUNNEL_AND_BROWSER proxy=${AGY_CHROME_PROXY:-} :18899 may still be needed"
      exit "${rc:-6}"
      ;;
  esac
  echo "FAIL: no usable token after login"
  restore_aside
  [ -f "$RESULT_FLAG" ] && echo "RESULT=$(cat "$RESULT_FLAG")"
  exit "${rc:-1}"
fi

# HARD seed gates: fresh this run + refresh present + not expired access (or check OK) + oauth flag or auton ok
set +e
SEED_GATE_RC=0
POOL_TOKEN="$TOKEN" POOL_RESULT="$RESULT_FLAG" POOL_PRE_MTIME="$PRE_MTIME" \
POOL_RUN_START="$RUN_START_EPOCH" POOL_AUTON_RC="$rc" MAX_AGE_SEC="${AGY_SEED_MAX_AGE_SEC:-900}" python3 - <<'PY'
import json, os, sys, time
from datetime import datetime

token_path = os.environ["POOL_TOKEN"]
result_path = os.environ.get("POOL_RESULT") or ""
pre_mtime = int(float(os.environ.get("POOL_PRE_MTIME") or "0"))
run_start = int(float(os.environ.get("POOL_RUN_START") or "0"))
auton_rc = int(os.environ.get("POOL_AUTON_RC") or "1")
max_age = int(os.environ.get("MAX_AGE_SEC") or "900")
now = time.time()
st = os.stat(token_path)
mtime = int(st.st_mtime)
age = int(now - mtime)
print(f"token_mtime={mtime} age_sec={age} pre_mtime={pre_mtime} run_start={run_start} auton_rc={auton_rc}")

t = json.load(open(token_path, encoding="utf-8"))
keys = sorted(t.keys())
nested = t.get("token") if isinstance(t.get("token"), dict) else {}
has_rt = bool(
    t.get("refresh_token") or t.get("refreshToken")
    or nested.get("refresh_token") or nested.get("refreshToken")
)
print("token_keys", keys)
print("nested_token_keys", sorted(nested.keys()) if nested else [])
print("has_refresh", has_rt)
print("email", t.get("id_token_email") or t.get("email"))
print("size", st.st_size)

# oauth success flag from this run
oauth_ok = False
if result_path and os.path.isfile(result_path):
    try:
        r = json.load(open(result_path, encoding="utf-8"))
        r_mtime = int(os.stat(result_path).st_mtime)
        print("result_action", r.get("action"), "result_age", int(now - r_mtime))
        if r.get("action") == "ok" and r_mtime >= run_start - 5:
            oauth_ok = True
    except Exception as e:
        print("result_parse_err", e)

fresh_mtime = (mtime >= run_start - 5) and (mtime > pre_mtime) and (age <= max_age)
print("fresh_mtime", fresh_mtime, "oauth_ok_flag", oauth_ok)

# access expiry sanity (nested.expiry ISO)
access_expired = False
exp = nested.get("expiry") or t.get("expiry")
if exp:
    print("access_expiry", exp)
    try:
        s = str(exp).replace("Z", "+00:00")
        # trim oversized fractional seconds
        if "." in s:
            head, tail = s.split(".", 1)
            frac = "".join(ch for ch in tail if ch.isdigit())
            tz = "".join(ch for ch in tail if not ch.isdigit())
            s = f"{head}.{frac[:6]}{tz}"
        dt = datetime.fromisoformat(s)
        access_expired = dt.timestamp() < now - 60
    except Exception as e:
        print("expiry_parse_err", e)
print("access_expired", access_expired)

fail = False
if not has_rt:
    print("FAIL: token missing refresh_token — refuse ECS seed")
    fail = True
if not fresh_mtime and not oauth_ok:
    print("FAIL: token not freshly produced this run (mtime/oauth flag) — refuse seed of pre-existing/stale")
    fail = True
if auton_rc != 0 and not oauth_ok:
    print(f"FAIL: auton rc={auton_rc} and no oauth ok flag — refuse seed")
    fail = True
if access_expired and not oauth_ok:
    # If oauth just succeeded, access may still show short window; flag+fresh mtime wins.
    print("FAIL: access token expiry already past and no oauth ok — refuse seed")
    fail = True
if fail:
    sys.exit(11)
print("SEED_GATE_OK fresh_or_oauth")
sys.exit(0)
PY
vr=$?
set -e
if [ "$vr" != "0" ]; then
  echo "FAIL: seed gate rc=$vr (auton rc=$rc) — will NOT seed ECS"
  # Keep any new (bad) file out of the way; restore aside for local continuity only
  if [ -f "$TOKEN" ] && [ -f "$TOKEN.prelogin-aside" ]; then
    mv "$TOKEN" "$BAK/rejected-new-token" 2>/dev/null || true
  fi
  restore_aside
  rm -f "$TOKEN.prelogin-aside"
  [ -f "$RESULT_FLAG" ] && echo "RESULT=$(cat "$RESULT_FLAG")"
  exit "$vr"
fi
rm -f "$TOKEN.prelogin-aside"

# HARD: accounts.py check must pass before seed (truth over fake green)
echo "== accounts.py check (must pass before ECS seed) =="
set +e
python3 "$DIR/accounts.py" reset "$ACCT" 2>/dev/null
python3 "$DIR/accounts.py" check "$ACCT"
check_rc=$?
set -e
if [ "$check_rc" != "0" ]; then
  echo "FAIL: accounts.py check rc=$check_rc — refuse ECS seed (token present but unusable)"
  # do not leave a fake-good token on ECS path; keep local for debug in bak
  cp -a "$TOKEN" "$BAK/check-failed-token" 2>/dev/null || true
  restore_aside
  exit 12
fi

# Seed ONLY the oauth token file to ECS (intentional seed after local login).
if AGY_ALLOW_SEED_PUSH=1 AGY_SEED_REQUIRE_FRESH=1 AGY_SEED_RUN_START="$RUN_START_EPOCH" \
    "$DIR/bin/push_auth_to_server.sh" "$ACCT"; then
  echo "SEEDED_ECS via AGY_ALLOW_SEED_PUSH push_auth acct=$ACCT"
else
  echo "FAIL: gated push_auth seed failed — NOT falling back to blind rsync of possibly-stale token" >&2
  exit 13
fi
echo "SEEDED_ECS token for $ACCT"
echo "HARD_RULES_APPLIED: thinkbook_login clash_default no_sms_burn capsolver_vision prefer_totp seed_only_if_fresh_and_check_ok"
exit 0
