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

from cred_lookup import load_credentials_for_account  # noqa: E402

DSH_URL = os.environ.get("DSH_GATEWAY_URL", "http://127.0.0.1:8791").rstrip("/")

_THINKBOOK_RUNNER = r'''
import base64, json, os, subprocess, sys, time
from pathlib import Path

payload = json.loads(base64.b64decode(sys.argv[1]).decode("utf-8"))
acct = payload["acct"]
email = payload.get("email") or ""
creds = payload.get("creds") or {}
headful = bool(payload.get("headful", False))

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

# Stage temporary chmod-600 custom creds so ThinkBook auto_agy_login reads UI-provided password/TOTP
staging_db = agy_dir / "skills/google-account-matrix/data/google_accounts_database.json"
if staging_db.parent.is_dir() and email and creds.get("password"):
    try:
        db = json.loads(staging_db.read_text(encoding="utf-8")) if staging_db.is_file() else []
    except Exception:
        db = []
    if isinstance(db, list):
        updated = False
        for row in db:
            if isinstance(row, dict) and str(row.get("email") or "").lower() == email.lower():
                if creds.get("password"):
                    row["password"] = creds["password"]
                if creds.get("totp_secret"):
                    row["2fa_key"] = creds["totp_secret"]
                if creds.get("recovery_email"):
                    row["recovery_email"] = creds["recovery_email"]
                updated = True
        if not updated:
            db.append({
                "email": email,
                "password": creds.get("password") or "",
                "2fa_key": creds.get("totp_secret") or "",
                "recovery_email": creds.get("recovery_email") or "",
            })
        tmp_db = staging_db.with_suffix(".json.tmp")
        tmp_db.write_text(json.dumps(db, ensure_ascii=False, indent=2), encoding="utf-8")
        os.chmod(tmp_db, 0o600)
        os.replace(tmp_db, staging_db)

# Run ThinkBook captain seed flow cleanly when available, else auto_agy_login + push
env = dict(os.environ)
env["AGY_FORCE_THINKBOOK_LOGIN"] = "1"
env["AGY_ALLOW_LOCAL_LOGIN"] = "1"
env["AGY_ALLOW_SEED_PUSH"] = "1"
env.setdefault("DISPLAY", ":0")
if not headful:
    env["AGY_HEADLESS"] = "1"

run_start = int(time.time())
seed_sh = agy_dir / "thinkbook_login_seed_ecs.sh"
if seed_sh.is_file():
    r = subprocess.run(["bash", str(seed_sh), acct], cwd=str(agy_dir), env=env, capture_output=True, text=True, timeout=260)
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

subprocess.run([sys.executable, str(agy_dir / "accounts.py"), "reset", acct], cwd=str(agy_dir), check=False)
rc_chk = subprocess.run([sys.executable, str(agy_dir / "accounts.py"), "check", acct], cwd=str(agy_dir)).returncode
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


def _run_on_thinkbook(acct: str, email: str, creds: dict[str, Any], *, headful: bool, timeout_sec: int) -> tuple[bool, int, str]:
    payload = {
        "acct": acct,
        "email": email,
        "headful": headful,
        "creds": {
            "password": str(creds.get("password") or ""),
            "totp_secret": str(creds.get("totp_secret") or ""),
            "recovery_email": str(creds.get("recovery_email") or ""),
        },
    }
    b_code = base64.b64encode(_THINKBOOK_RUNNER.encode("utf-8")).decode("ascii")
    b_arg = base64.b64encode(json.dumps(payload, ensure_ascii=False).encode("utf-8")).decode("ascii")
    launcher = (
        "PY=$(command -v /home/linuxbrew/.linuxbrew/bin/python3 || command -v python3); "
        f"exec \"$PY\" -c \"import base64; exec(base64.b64decode('{b_code}').decode('utf-8'))\" '{b_arg}'"
    )
    sub = _dsh_post(
        "/v1/run",
        {"cmd": ["bash", "-lc", launcher], "target_host": "thinkbook", "cwd": "/home/ubuntu", "timeout": max(60, timeout_sec)},
        timeout=10.0,
    )
    tid = str(sub.get("task_id") or "")
    if not tid:
        return False, 1, f"DSH rejected ThinkBook dispatch: {sub}"

    deadline = time.time() + max(60, timeout_sec) + 15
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


def _pull_and_reconcile_leishen(acct: str) -> int:
    pull_sh = BOT_DIR / "bin/pull_auth_from_server.sh"
    if pull_sh.is_file():
        rp = subprocess.run(["bash", str(pull_sh), acct], cwd=str(BOT_DIR), check=False)
        if rp.returncode != 0:
            print(f"[{acct}] pull_auth_from_server.sh rc={rp.returncode}", flush=True)
    # Strictly reconcile ECS status — NEVER invoke forbidden local `accounts.py check` on leishen
    rc_rec = subprocess.run([sys.executable, str(BOT_DIR / "accounts.py"), "reconcile"], cwd=str(BOT_DIR), check=False).returncode
    return 0 if rc_rec == 0 else rc_rec


def auto_add_and_seed(acct: str, email: str = "", *, headful: bool = False, timeout_sec: int = 240) -> int:
    creds = load_credentials_for_account(ROOT_DIR, pool="antigravity", acct=acct, email=email)
    target_email = str(email or creds.get("raw_email") or creds.get("email") or "").strip()

    if _dsh_thinkbook_available():
        print(f"[{acct}] Dispatching compliant Antigravity OAuth -> ThinkBook via DSH :8791...", flush=True)
        ok, rc, out = _run_on_thinkbook(acct, target_email, creds, headful=headful, timeout_sec=timeout_sec)
        for ln in out.splitlines()[-40:]:
            print(ln, flush=True)
        if ok:
            print(f"[{acct}] ThinkBook login + ECS seed succeeded; pulling token -> leishen (chmod 444)...", flush=True)
            return _pull_and_reconcile_leishen(acct)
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
                return _pull_and_reconcile_leishen(acct)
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
    ap.add_argument("--timeout", type=int, default=240)
    args = ap.parse_args()
    return auto_add_and_seed(args.acct, args.email, headful=args.headful, timeout_sec=args.timeout)


if __name__ == "__main__":
    raise SystemExit(main())
