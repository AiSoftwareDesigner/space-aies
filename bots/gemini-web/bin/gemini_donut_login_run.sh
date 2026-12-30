#!/usr/bin/env bash
set -euo pipefail
ACCT="${1:?acct}"
PORT="${2:?port}"
ACTION="${3:?action}"
export ACCT CDP_PORT="$PORT"
export DISPLAY="${DISPLAY:-:0}"
export XAUTHORITY="${XAUTHORITY:-/run/user/1000/gdm/Xauthority}"
MATRIX="/home/ubuntu/ai-group-chat/workspace/NOTION_ACCOUNTS_MATRIX.json"
# Load email/password/totp into env without echoing secrets
eval "$(python3 - "$ACCT" "$MATRIX" <<'PY'
import json,sys,os
acct,path=sys.argv[1],sys.argv[2]
m=json.load(open(path))
c=m.get(acct) or {}
# Prefer config email when present for login identity
cfg=json.load(open("/home/ubuntu/ai-group-chat/geminiweb/config.json"))
email=None
for a in cfg.get("accounts",[]):
    if a.get("name")==acct:
        email=a.get("email"); break
email=email or c.get("email") or c.get("raw_email") or ""
pw=c.get("password") or ""
sec=(c.get("2fa_key") or c.get("2fa_secret") or "").strip()
code=""
if sec:
    try:
        import pyotp
        code=pyotp.TOTP(sec.replace(" ","")).now()
    except Exception:
        # fallback hmac
        import hmac,hashlib,struct,time,base64
        s=sec.replace(" ","").upper()
        pad="="*((8-len(s)%8)%8)
        key=base64.b32decode(s+pad)
        counter=int(time.time())//30
        msg=struct.pack(">Q",counter)
        h=hmac.new(key,msg,hashlib.sha1).digest()
        o=h[19]&15
        code=str((struct.unpack(">I",h[o:o+4])[0]&0x7fffffff)%1000000).zfill(6)
# shell-escape
import shlex
print("export LOGIN_EMAIL="+shlex.quote(email))
print("export LOGIN_PASSWORD="+shlex.quote(pw))
print("export LOGIN_TOTP="+shlex.quote(code))
print("export HAS_2FA="+("1" if sec else "0"))
print("# email_len", len(email), "pw_len", len(pw), "totp_len", len(code), file=sys.stderr)
PY
)"
python3 /home/ubuntu/ai-group-chat/geminiweb/bin/donut_cdp_login_step.py "$ACTION" ${4:-}
