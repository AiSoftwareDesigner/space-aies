#!/usr/bin/env python3
"""Antigravity compliant auto-login orchestrator (ThinkBook DSH -> ECS seed -> leishen pull).

Enforces antigravity-account-pool HARD RULES:
- Never runs unauthorized local browser login or forbidden local `check`/`health` on leishen.
- Dispatches ThinkBook login via DSH Gateway (:8791) with encrypted/temp chmod-600 credential
  delivery -> ThinkBook verifies fresh refresh_token + `accounts.py check` -> single-shot
  `AGY_ALLOW_SEED_PUSH=1 push_auth_to_server.sh <acct>` -> leishen pulls back via
  `pull_auth_from_server.sh <acct>` (chmod 444) + `accounts.py reconcile`.
- Only falls back to local desktop flow if caller explicitly sets `AGY_ALLOW_LOCAL_LOGIN=1`.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
BOT_DIR = SCRIPT_DIR.parent.parent if (SCRIPT_DIR.parent.parent / "accounts.py").is_file() else Path(os.environ.get("OPENAB_HOME") or "/home/ubuntu/ai-group-chat") / "bots/antigravity"
if not (BOT_DIR / "accounts.py").is_file():
    BOT_DIR = Path("/home/ubuntu/ai-group-chat/bots/antigravity")
ROOT_DIR = BOT_DIR.parent.parent
SHARED_DIR = ROOT_DIR / "bots/shared"
for p in (str(SCRIPT_DIR), str(BOT_DIR), str(SHARED_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from cred_lookup import canonical_email, load_credentials_for_account  # noqa: E402

DSH_URL = os.environ.get("DSH_GATEWAY_URL", "http://127.0.0.1:8791").rstrip("/")

_THINKBOOK_RUNNER = r'''
import base64, json, os, subprocess, sys, time
from datetime import datetime, timezone, timedelta
from pathlib import Path

payload = json.loads(base64.b64decode(sys.argv[1]).decode("utf-8"))
acct = payload["acct"]
email = (payload.get("email") or "").strip()
creds = payload.get("creds") or {}
headful = bool(payload.get("headful", False))
wait_manual = bool(payload.get("wait_manual", False))
seed_cookies = payload.get("seed_cookies") or []
pinned_proxy_node = str(payload.get("pinned_proxy_node") or "").strip()

agy_dir = Path("/home/ubuntu/openab-scheme1/agy")
if not (agy_dir / "accounts.py").is_file():
    agy_dir = Path("/home/ubuntu/softwares/antigravity-skills/slack-bot/leishen/agy")
if not (agy_dir / "accounts.py").is_file():
    raise SystemExit("ThinkBook missing agy pool directory")

# Ensure account entry in ThinkBook agy config.json
cfg_p = agy_dir / "config.json"
cfg = json.loads(cfg_p.read_text(encoding="utf-8")) if cfg_p.is_file() else {"accounts": []}
accts = cfg.setdefault("accounts", [])
entry = next((a for a in accts if isinstance(a, dict) and a.get("name") == acct), None)
if entry is None:
    accts.append({"name": acct, "email": email, "enabled": True, "mode": "home"})
    cfg_p.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
elif email and not entry.get("email"):
    entry["email"] = email
    cfg_p.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")

# Stage chmod-600 matrix entry supporting both {"accounts": [...]} dict and legacy list schemas
staging_db = agy_dir / "skills/google-account-matrix/data/google_accounts_database.json"
if staging_db.parent.is_dir() and (email or creds.get("password") or seed_cookies):
    try:
        db = json.loads(staging_db.read_text(encoding="utf-8")) if staging_db.is_file() else {"accounts": []}
    except Exception:
        db = {"accounts": []}
    if isinstance(db, dict):
        rows = db.get("accounts")
        if not isinstance(rows, list):
            rows = []
            db["accounts"] = rows
    elif isinstance(db, list):
        rows = db
    else:
        db = {"accounts": []}
        rows = db["accounts"]

    email_low = email.lower()
    matched = None
    for row in rows:
        if not isinstance(row, dict):
            continue
        if str(row.get("agy_slot") or "").strip() == acct:
            matched = row
            break
        row_em = str(row.get("email") or row.get("raw_email") or "").strip().lower()
        if email_low and row_em == email_low:
            matched = row
            break

    if matched is not None:
        matched["agy_slot"] = acct
        if email and not matched.get("email"):
            matched["email"] = email
        if email and not matched.get("raw_email"):
            matched["raw_email"] = email
        if creds.get("password"):
            matched["password"] = creds["password"]
        if creds.get("totp_secret"):
            matched["2fa_key"] = creds["totp_secret"]
        if creds.get("recovery_email"):
            matched["recovery_email"] = creds["recovery_email"]
    else:
        rows.append({
            "email": email,
            "raw_email": email,
            "password": creds.get("password") or "",
            "2fa_key": creds.get("totp_secret") or "",
            "recovery_email": creds.get("recovery_email") or "",
            "country": "",
            "agy_slot": acct,
            "agy_status": "",
            "cloud_restricted": False,
            "do_not_enroll": False,
            "tier": "leishen_sealed_import",
            "note": "staged by auto_add_and_seed.py",
            "sources": ["leishen_auto_add_and_seed"],
        })
    if isinstance(db, dict):
        db["total_accounts"] = len(rows)
        db["updated_at"] = datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds")
    tmp_db = staging_db.with_suffix(".json.tmp")
    tmp_db.write_text(json.dumps(db, ensure_ascii=False, indent=2), encoding="utf-8")
    os.chmod(tmp_db, 0o600)
    os.replace(tmp_db, staging_db)

# Run ThinkBook captain seed flow cleanly when available, else auto_agy_login + push
env = dict(os.environ)
env["PATH"] = ":".join(
    p for p in ("/home/linuxbrew/.linuxbrew/bin", str(Path(sys.executable).parent), env.get("PATH") or "")
    if p
)
matched_proxy_port = ""
if pinned_proxy_node and not env.get("AGY_CHROME_PROXY"):
    import re as _re
    ai_vault = Path.home() / ".local/bin/ai-vault"
    if ai_vault.is_file():
        try:
            pr = subprocess.run([str(ai_vault), "proxies"], capture_output=True, text=True, timeout=10)
            for ln in (pr.stdout or "").splitlines():
                if f"node={pinned_proxy_node}" in ln:
                    m = _re.search(r":(\d{4,5})\b", ln)
                    if m:
                        matched_proxy_port = m.group(1)
                        env["AGY_CHROME_PROXY"] = f"http://127.0.0.1:{matched_proxy_port}"
                        print(f"[{acct}] Matched local Clash proxy :{matched_proxy_port} for node={pinned_proxy_node}", flush=True)
                        break
        except Exception as _pe:
            print(f"[{acct}] warn: proxy node match failed: {_pe}", flush=True)

# Stage sealed Google SSO cookies ONLY when proxy matches pinned node (or no node pinned).
# Replaying sealed Google cookies from a mismatched VPS IP (:7890) triggers server-side sign-out.
prof_dir = agy_dir / "chrome-profiles" / acct
prof_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
seed_cookies_file = prof_dir / "seed_cookies.json"
if seed_cookies and (not pinned_proxy_node or matched_proxy_port or env.get("AGY_CHROME_PROXY")):
    tmp_ck = seed_cookies_file.with_suffix(".json.tmp")
    tmp_ck.write_text(json.dumps(seed_cookies, ensure_ascii=False), encoding="utf-8")
    os.chmod(tmp_ck, 0o600)
    os.replace(tmp_ck, seed_cookies_file)
    env["AGY_SEED_COOKIES_FILE"] = str(seed_cookies_file)
    env["AGY_USE_EXISTING_SESSION"] = "1"
    print(f"[{acct}] Staged {len(seed_cookies)} sealed Google cookies for Chrome SSO reuse", flush=True)
elif seed_cookies and pinned_proxy_node:
    seed_cookies_file.unlink(missing_ok=True)
    print(f"[{acct}] SKIPPED cookie staging: local Clash has no port matching pinned node={pinned_proxy_node} (refusing to burn session on :7890)", flush=True)
env["AGY_FORCE_THINKBOOK_LOGIN"] = "1"
env["AGY_ALLOW_LOCAL_LOGIN"] = "1"
env["AGY_ALLOW_LOCAL_CHECK"] = "1"
env["AGY_ALLOW_SEED_PUSH"] = "1"
env.setdefault("DISPLAY", ":0")
if wait_manual:
    env["AGY_WAIT_MANUAL"] = "1"
if not headful:
    env["AGY_HEADLESS"] = "1"

run_start = int(time.time())
seed_sh = agy_dir / "thinkbook_login_seed_ecs.sh"
if seed_sh.is_file():
    r = subprocess.run(["bash", str(seed_sh), acct], cwd=str(agy_dir), env=env, capture_output=True, text=True, timeout=(3500 if wait_manual else 260))
    print(r.stdout)
    if r.stderr:
        print(r.stderr, file=sys.stderr)
    raise SystemExit(r.returncode)

login_py = agy_dir / "auto_agy_login.py"
if not login_py.is_file():
    raise SystemExit("ThinkBook missing thinkbook_login_seed_ecs.sh and auto_agy_login.py")
r1 = subprocess.run([sys.executable, str(login_py), acct], cwd=str(agy_dir), env=env, capture_output=True, text=True, timeout=220)
print(r1.stdout)
if r1.stderr:
    print(r1.stderr, file=sys.stderr)
if r1.returncode != 0:
    raise SystemExit(r1.returncode)

subprocess.run([sys.executable, str(agy_dir / "accounts.py"), "reset", acct], cwd=str(agy_dir), env=env, check=False)
rc_chk = subprocess.run([sys.executable, str(agy_dir / "accounts.py"), "check", acct], cwd=str(agy_dir), env=env).returncode
if rc_chk != 0:
    raise SystemExit(rc_chk)

push_sh = agy_dir / "bin/push_auth_to_server.sh"
if push_sh.is_file():
    env["AGY_SEED_REQUIRE_FRESH"] = "1"
    env["AGY_SEED_RUN_START"] = str(run_start)
    rp = subprocess.run(["bash", str(push_sh), acct], cwd=str(agy_dir), env=env)
    raise SystemExit(rp.returncode)
raise SystemExit(0)
'''


def _load_sealed_google_cookies(acct: str, email: str) -> list[dict[str, Any]]:
    """Load sealed plaintext Google SSO cookies from Leishen vault or profile (never logged)."""
    _, slug = canonical_email(email)
    candidates: list[Path] = []
    if slug:
        candidates.append(ROOT_DIR / "state/google_sso_vault" / slug / "master_state.json")
    if acct:
        candidates.append(ROOT_DIR / "bots/antigravity/profiles" / acct / "storage_state.json")
    raw_cookies: list[Any] = []
    for p in candidates:
        if not p.is_file():
            continue
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(doc, dict) and isinstance(doc.get("cookies"), list) and doc["cookies"]:
                raw_cookies = doc["cookies"]
                break
        except Exception:
            continue
    out: list[dict[str, Any]] = []
    for c in raw_cookies:
        if not isinstance(c, dict):
            continue
        dom = str(c.get("domain") or "").lower()
        name = str(c.get("name") or "")
        val = str(c.get("value") or "")
        if not name or not dom:
            continue
        if "google." not in dom and "googleapis.com" not in dom:
            continue
        if dom == "mail.google.com":
            continue
        item: dict[str, Any] = {
            "name": name,
            "value": val,
            "domain": str(c.get("domain") or ""),
            "path": str(c.get("path") or "/"),
            "secure": bool(c.get("secure", False)),
            "httpOnly": bool(c.get("httpOnly", False)),
        }
        ss = str(c.get("sameSite") or "").strip().capitalize()
        if ss in ("Strict", "Lax", "None"):
            item["sameSite"] = ss
        exp = c.get("expires")
        if isinstance(exp, (int, float)) and exp > 0:
            item["expires"] = float(exp)
        out.append(item)
    return out[:100]


def _load_pinned_proxy_node(email: str) -> str:
    """Return pinned Clash node name from Leishen google_sso_vault if available."""
    _, slug = canonical_email(email)
    if not slug:
        return ""
    p = ROOT_DIR / "state/google_sso_vault" / slug / "pinned_proxy.json"
    if not p.is_file():
        return ""
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
        return str(doc.get("proxy_node") or "").strip() if isinstance(doc, dict) else ""
    except Exception:
        return ""


def _dsh_post(route: str, body: dict[str, Any], timeout: float = 8.0) -> dict[str, Any]:
    req = urllib.request.Request(
        f"{DSH_URL}{route}",
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _dsh_thinkbook_available() -> bool:
    try:
        req = urllib.request.Request(f"{DSH_URL}/health")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=2.5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        peers = data.get("peers") or data.get("hosts") or {}
        if isinstance(peers, dict) and "thinkbook" in peers:
            return bool((peers["thinkbook"] or {}).get("online", True))
        return True
    except Exception:
        return False


def _run_on_thinkbook(
    acct: str,
    email: str,
    creds: dict[str, Any],
    *,
    headful: bool,
    wait_manual: bool = False,
    seed_cookies: list[dict[str, Any]] | None = None,
    pinned_proxy_node: str = "",
    timeout_sec: int,
) -> tuple[bool, int, str]:
    payload = {
        "acct": acct,
        "email": email,
        "headful": headful,
        "wait_manual": wait_manual,
        "seed_cookies": list(seed_cookies or []),
        "pinned_proxy_node": pinned_proxy_node,
        "creds": {
            "password": str(creds.get("password") or ""),
            "totp_secret": str(creds.get("totp_secret") or ""),
            "recovery_email": str(creds.get("recovery_email") or ""),
        },
    }
    b_code = base64.b64encode(_THINKBOOK_RUNNER.encode("utf-8")).decode("ascii")
    b_arg = base64.b64encode(json.dumps(payload, ensure_ascii=False).encode("utf-8")).decode("ascii")
    launcher = (
        "PY=\"\"; "
        "for c in /home/linuxbrew/.linuxbrew/bin/python3 $(command -v python3) /usr/bin/python3; do "
        "if [ -x \"$c\" ] && \"$c\" -c \"import patchright\" >/dev/null 2>&1; then PY=\"$c\"; break; fi; "
        "done; "
        "[ -n \"$PY\" ] || PY=$(command -v /home/linuxbrew/.linuxbrew/bin/python3 || command -v python3); "
        f"exec \"$PY\" -c \"import base64; exec(base64.b64decode('{b_code}').decode('utf-8'))\" '{b_arg}'"
    )
    eff_timeout = 3600 if int(timeout_sec or 0) <= 0 else max(60, int(timeout_sec))
    sub = _dsh_post(
        "/v1/run",
        {"cmd": ["bash", "-lc", launcher], "target_host": "thinkbook", "cwd": "/home/ubuntu", "timeout": eff_timeout},
        timeout=10.0,
    )
    tid = str(sub.get("task_id") or "")
    if not tid:
        return False, 1, f"DSH rejected ThinkBook dispatch: {sub}"

    deadline = time.time() + eff_timeout + 15
    while time.time() < deadline:
        st = _dsh_post("/v1/task_status", {"task_id": tid}, timeout=6.0)
        status = str(st.get("status") or "")
        if status == "done":
            res = st.get("result") or {}
            rc = int(res.get("exit_code", 1))
            out = (str(res.get("stdout") or "") + "\n" + str(res.get("stderr") or "")).strip()
            return rc == 0, rc, out
        if status in ("error", "cancelled", "interrupted"):
            return False, 1, str(st.get("error") or f"DSH task {status}")
        time.sleep(1.0)
    return False, 1, f"ThinkBook DSH task timed out ({tid})"


def _ensure_leishen_config_entry(acct: str, email: str) -> None:
    cfg_p = BOT_DIR / "config.json"
    if not cfg_p.is_file():
        return
    try:
        cfg = json.loads(cfg_p.read_text(encoding="utf-8"))
        if not isinstance(cfg, dict):
            return
        accts = cfg.setdefault("accounts", [])
        if not isinstance(accts, list):
            return
        entry = next((a for a in accts if isinstance(a, dict) and a.get("name") == acct), None)
        changed = False
        if entry is None:
            accts.append({
                "name": acct,
                "enabled": True,
                "mode": "home",
                "email": email,
                "note": f"{email} | Gmail固化导入" if email else "Gmail固化导入",
            })
            changed = True
        elif email and not entry.get("email"):
            entry["email"] = email
            changed = True
        if changed:
            tmp_p = cfg_p.with_suffix(".json.tmp")
            tmp_p.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
            os.chmod(tmp_p, 0o600)
            os.replace(tmp_p, cfg_p)
    except Exception as exc:
        print(f"[{acct}] warn: could not update leishen config.json: {exc}", flush=True)


def _pull_and_reconcile_leishen(acct: str, email: str = "") -> int:
    _ensure_leishen_config_entry(acct, email)
    pull_sh = BOT_DIR / "bin/pull_auth_from_server.sh"
    if pull_sh.is_file():
        rp = subprocess.run(["bash", str(pull_sh), acct], cwd=str(BOT_DIR), check=False)
        if rp.returncode != 0:
            print(f"[{acct}] pull_auth_from_server.sh rc={rp.returncode}", flush=True)
    # Strictly reconcile ECS status — NEVER invoke forbidden local `accounts.py check` on leishen
    rc_rec = subprocess.run([sys.executable, str(BOT_DIR / "accounts.py"), "reconcile"], cwd=str(BOT_DIR), check=False).returncode
    return 0 if rc_rec == 0 else rc_rec


def auto_add_and_seed(acct: str, email: str = "", *, headful: bool = False, wait_manual: bool = False, timeout_sec: int = 240) -> int:
    creds = load_credentials_for_account(ROOT_DIR, pool="antigravity", acct=acct, email=email)
    target_email = str(email or creds.get("raw_email") or creds.get("email") or "").strip()
    seed_cookies = _load_sealed_google_cookies(acct, target_email)
    pinned_proxy_node = _load_pinned_proxy_node(target_email)

    if wait_manual:
        os.environ["AGY_WAIT_MANUAL"] = "1"
        if int(timeout_sec or 0) <= 0:
            timeout_sec = 0
    if _dsh_thinkbook_available():
        print(f"[{acct}] Dispatching compliant Antigravity OAuth -> ThinkBook via DSH :8791...", flush=True)
        ok, rc, out = _run_on_thinkbook(
            acct,
            target_email,
            creds,
            headful=headful,
            wait_manual=wait_manual,
            seed_cookies=seed_cookies,
            pinned_proxy_node=pinned_proxy_node,
            timeout_sec=timeout_sec,
        )
        for ln in out.splitlines()[-40:]:
            print(ln, flush=True)
        if ok:
            print(f"[{acct}] ThinkBook login + ECS seed succeeded; pulling token -> leishen (chmod 444)...", flush=True)
            return _pull_and_reconcile_leishen(acct, target_email)
        print(f"[{acct}] ThinkBook DSH login did not complete (rc={rc}).", flush=True)
        return rc or 1

    if os.environ.get("AGY_ALLOW_LOCAL_LOGIN") == "1" and (BOT_DIR / "login_pty.py").is_file():
        rc_login = subprocess.run([sys.executable, str(BOT_DIR / "login_pty.py"), acct], cwd=str(BOT_DIR), env=os.environ.copy()).returncode
        if rc_login == 0:
            subprocess.run([sys.executable, str(BOT_DIR / "accounts.py"), "reset", acct], cwd=str(BOT_DIR), check=False)
            rc_chk = subprocess.run([sys.executable, str(BOT_DIR / "accounts.py"), "check", acct], cwd=str(BOT_DIR)).returncode
            if rc_chk == 0 and (BOT_DIR / "bin/push_auth_to_server.sh").is_file():
                subprocess.run(
                    ["bash", str(BOT_DIR / "bin/push_auth_to_server.sh"), acct],
                    cwd=str(BOT_DIR),
                    env=dict(os.environ, AGY_ALLOW_SEED_PUSH="1"),
                    check=False,
                )
                return _pull_and_reconcile_leishen(acct, target_email)
        return rc_login or 1

    print(
        "FORBIDDEN: set AGY_ALLOW_LOCAL_LOGIN=1 for ThinkBook captain login; tokens seed to ECS.\n"
        f"[{acct}] ThinkBook DSH (:8791) unavailable and AGY_ALLOW_LOCAL_LOGIN != 1 on leishen.",
        file=sys.stderr,
        flush=True,
    )
    return 1


def main() -> int:
    ap = argparse.ArgumentParser(description="Compliant Antigravity login orchestrator")
    ap.add_argument("--acct", required=True)
    ap.add_argument("--email", default="")
    ap.add_argument("--headful", action="store_true")
    ap.add_argument("--wait-manual", action="store_true")
    ap.add_argument("--timeout", type=int, default=240)
    args = ap.parse_args()
    return auto_add_and_seed(args.acct, args.email, headful=args.headful, wait_manual=args.wait_manual, timeout_sec=args.timeout)


if __name__ == "__main__":
    raise SystemExit(main())
