#!/usr/bin/env python3
"""Automated Cursor account login / token extraction for bots/cursor.

Supports:
1. Direct verification when CURSOR_API_KEY / WorkosCursorSessionToken / auth.json already present.
2. Automated Cursor email + password + Outlook OTP login (via `email_login_cursor/scripts/login_cursor.py`)
   either locally or dispatched to ThinkBook via DSH Gateway (:8791).
3. Interactive fallback (`cursor-agent login` with isolated `XDG_CONFIG_HOME`).

Never prints plaintext passwords or raw tokens to stdout.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
BOT_DIR = SCRIPT_DIR.parent if (SCRIPT_DIR.parent / "pool.py").is_file() else Path(os.environ.get("OPENAB_HOME") or "/home/ubuntu/ai-group-chat") / "bots/cursor"
if not (BOT_DIR / "pool.py").is_file():
    BOT_DIR = Path("/home/ubuntu/ai-group-chat/bots/cursor")
ROOT_DIR = BOT_DIR.parent.parent
SHARED_DIR = ROOT_DIR / "bots/shared"
for p in (str(SCRIPT_DIR), str(BOT_DIR), str(SHARED_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from cred_lookup import load_credentials_for_account  # noqa: E402
import pool as P  # type: ignore  # noqa: E402

DSH_URL = os.environ.get("DSH_GATEWAY_URL", "http://127.0.0.1:8791").rstrip("/")
LOCAL_LOGIN_CURSOR = Path("/home/ubuntu/softwares/antigravity-skills/email_login_cursor/scripts/login_cursor.py")

_DSH_TB_CURSOR_RUNNER = r'''
import base64, json, os, subprocess, sys
from pathlib import Path

payload = json.loads(base64.b64decode(sys.argv[1]).decode("utf-8"))
script = Path("/home/ubuntu/softwares/antigravity-skills/email_login_cursor/scripts/login_cursor.py")
if not script.is_file():
    print("__RESULT__" + json.dumps({"ok": False, "error": "login_cursor.py missing on ThinkBook"}))
    raise SystemExit(1)

save_p = Path(f"/tmp/cursor_dsh_{payload['acct']}.json")
cmd = [
    sys.executable, str(script),
    "--email", payload["email"],
    "--mail-password", payload["mail_password"],
    "--cursor-password", payload["cursor_password"],
    "--save-session", str(save_p),
]
if payload.get("headed"):
    cmd.append("--headed")
proc = subprocess.run(cmd, capture_output=True, text=True, timeout=220)
res = {"ok": False, "rc": proc.returncode, "need_phone": False, "error": ""}
txt = (proc.stdout or "") + "\n" + (proc.stderr or "")
for line in txt.splitlines():
    if line.startswith("TOKEN "):
        res["token"] = line[6:].strip()
    elif line.startswith("TOKEN_EMAIL "):
        res["token_email"] = line[12:].strip()
    elif line.startswith("USER "):
        res["workos_id"] = line[5:].strip()
    elif line.startswith("NEED_PHONE "):
        res["need_phone"] = "是" in line
    elif line.startswith("ERROR "):
        res["error"] = line[6:].strip()
if save_p.is_file():
    try:
        sdoc = json.loads(save_p.read_text(encoding="utf-8"))
        for ck in (sdoc.get("cookies") or []):
            if ck.get("name") == "access-token" and ck.get("value"):
                res["access_token"] = ck["value"]
            elif ck.get("name") == "WorkosCursorSessionToken" and ck.get("value") and not res.get("token"):
                import urllib.parse
                res["token"] = urllib.parse.unquote(ck["value"])
    except Exception:
        pass
    save_p.unlink(missing_ok=True)
res["ok"] = bool(proc.returncode == 0 and res.get("token"))
# Only emit structured marker (avoid printing mail/cursor password lines)
print("__RESULT__" + json.dumps(res, ensure_ascii=False))
raise SystemExit(0 if res["ok"] else (2 if res["need_phone"] else 1))
'''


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


def _run_dsh_login(acct: str, email: str, mail_pwd: str, cursor_pwd: str, *, headful: bool) -> dict[str, Any]:
    payload = {
        "acct": acct,
        "email": email,
        "mail_password": mail_pwd,
        "cursor_password": cursor_pwd,
        "headed": headful,
    }
    b_code = base64.b64encode(_DSH_TB_CURSOR_RUNNER.encode("utf-8")).decode("ascii")
    b_arg = base64.b64encode(json.dumps(payload, ensure_ascii=False).encode("utf-8")).decode("ascii")
    launcher = (
        "PY=$(command -v /home/linuxbrew/.linuxbrew/bin/python3 || command -v python3); "
        f"exec \"$PY\" -c \"import base64; exec(base64.b64decode('{b_code}').decode('utf-8'))\" '{b_arg}'"
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(
        f"{DSH_URL}/v1/run",
        data=json.dumps({"cmd": ["bash", "-lc", launcher], "target_host": "thinkbook", "cwd": "/home/ubuntu", "timeout": 230}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with opener.open(req, timeout=10) as resp:
        sub = json.loads(resp.read().decode("utf-8"))
    tid = str(sub.get("task_id") or "")
    if not tid:
        return {"ok": False, "error": f"DSH task failed to queue: {sub}"}
    deadline = time.time() + 250
    while time.time() < deadline:
        r2 = urllib.request.Request(
            f"{DSH_URL}/v1/task_status",
            data=json.dumps({"task_id": tid}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with opener.open(r2, timeout=6) as resp:
            st = json.loads(resp.read().decode("utf-8"))
        if st.get("status") == "done":
            res = st.get("result") or {}
            out = str(res.get("stdout") or "") + "\n" + str(res.get("stderr") or "")
            for line in out.splitlines():
                if line.startswith("__RESULT__"):
                    try:
                        return json.loads(line[len("__RESULT__"):])
                    except Exception:
                        pass
            return {"ok": False, "error": out[-240:] or f"DSH exit {res.get('exit_code')}"}
        if st.get("status") in ("error", "cancelled", "interrupted"):
            return {"ok": False, "error": str(st.get("error") or st.get("status"))}
        time.sleep(1.0)
    return {"ok": False, "error": "ThinkBook DSH Cursor login timed out"}


def _run_interactive_cli_login(acct: str, email: str, timeout_sec: int = 180) -> int:
    agent_bin = shutil.which("cursor-agent") or str(Path.home() / ".local/bin/cursor-agent")
    if not Path(agent_bin).is_file() and not shutil.which(agent_bin):
        print(f"[{acct}] cursor-agent CLI not found: {agent_bin}", flush=True)
        return 1
    xdg = P.xdg_home(acct)
    xdg.mkdir(parents=True, mode=0o700, exist_ok=True)
    env = dict(os.environ, XDG_CONFIG_HOME=str(xdg))
    print(f"[{acct}] Starting isolated `cursor-agent login` (XDG_CONFIG_HOME={xdg})...", flush=True)
    proc = subprocess.Popen([agent_bin, "login"], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
    deadline = time.time() + max(60, timeout_sec)
    while time.time() < deadline:
        if proc.stdout is not None:
            try:
                line = proc.stdout.readline()
            except Exception:
                line = ""
            if line:
                print(line.rstrip(), flush=True)
        if P.xdg_auth_file(acct).is_file():
            try:
                doc = json.loads(P.xdg_auth_file(acct).read_text(encoding="utf-8"))
                if doc.get("accessToken") or doc.get("refreshToken"):
                    P.write_account_tokens(
                        acct,
                        email=email,
                        access_token=str(doc.get("accessToken") or ""),
                        refresh_token=str(doc.get("refreshToken") or ""),
                    )
                    P.record_ok(acct, "cursor-agent login ok")
                    print(f"[{acct}] Cursor CLI OAuth login saved.", flush=True)
                    try:
                        proc.wait(timeout=5)
                    except Exception:
                        proc.terminate()
                    return 0
            except Exception:
                pass
        if proc.poll() is not None:
            break
        time.sleep(0.5)
    return 1


def auto_login(acct: str, email: str = "", *, mode: str = "auto", timeout_sec: int = 220) -> int:
    cfg = P.load_config()
    acct_obj = P.get_account(acct, cfg) or {"name": acct, "email": email}
    target_email = str(email or acct_obj.get("email") or "").strip()

    # 1. Existing valid token check
    ok_now, det_now = P.probe_account(acct_obj)
    if ok_now:
        P.record_ok(acct, det_now)
        print(f"[{acct}] Cursor credentials already valid ({det_now}).", flush=True)
        return 0

    if mode == "interactive":
        return _run_interactive_cli_login(acct, target_email, timeout_sec=timeout_sec)

    # 2. Automated email/password login via email_login_cursor (ThinkBook DSH or local)
    creds = load_credentials_for_account(ROOT_DIR, pool="cursor", acct=acct, email=target_email)
    cursor_pwd = str(creds.get("cursor_password") or creds.get("password") or "").strip()
    mail_pwd = str(creds.get("email_password") or creds.get("password_alt") or cursor_pwd).strip()
    if not target_email or not cursor_pwd:
        print(
            f"[{acct}] 缺少 Cursor 密码/邮箱，无法自动登录；"
            "请贴入 WorkosCursorSessionToken / API Key，或在弹窗填好密码，或切「桌面/CLI 交互」跑 cursor-agent login。",
            flush=True,
        )
        return 1

    res: dict[str, Any] = {}
    if LOCAL_LOGIN_CURSOR.is_file():
        save_p = Path(f"/tmp/cursor_local_{acct}.json")
        cmd = [
            sys.executable,
            str(LOCAL_LOGIN_CURSOR),
            "--email",
            target_email,
            "--mail-password",
            mail_pwd,
            "--cursor-password",
            cursor_pwd,
            "--save-session",
            str(save_p),
        ]
        print(f"[{acct}] Running local Cursor automated login...", flush=True)
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_sec)
        txt = (p.stdout or "") + "\n" + (p.stderr or "")
        for line in txt.splitlines():
            if line.startswith("TOKEN "):
                res["token"] = line[6:].strip()
            elif line.startswith("USER "):
                res["workos_id"] = line[5:].strip()
            elif line.startswith("NEED_PHONE "):
                res["need_phone"] = "是" in line
            elif line.startswith("ERROR "):
                res["error"] = line[6:].strip()
        if save_p.is_file():
            try:
                sdoc = json.loads(save_p.read_text(encoding="utf-8"))
                for ck in (sdoc.get("cookies") or []):
                    if ck.get("name") == "access-token" and ck.get("value"):
                        res["access_token"] = ck["value"]
            except Exception:
                pass
            save_p.unlink(missing_ok=True)
        res["ok"] = bool(p.returncode == 0 and res.get("token"))
    elif _dsh_thinkbook_available():
        print(f"[{acct}] Dispatching Cursor automated login -> ThinkBook via DSH :8791...", flush=True)
        res = _run_dsh_login(acct, target_email, mail_pwd, cursor_pwd, headful=False)
    else:
        print(f"[{acct}] 本机无 login_cursor.py 且 ThinkBook DSH 离线，请切「交互模式」执行 cursor-agent login 或直接粘贴 WorkosCursorSessionToken。", flush=True)
        return 1

    if res.get("need_phone"):
        P.record_error(acct, "Cursor 要求手机号验证（自动中止，未消耗手机号）", cfg)
        print(f"[{acct}] manual phone verification required (aborted safely).", flush=True)
        return 2

    if res.get("ok") and res.get("token"):
        P.write_account_tokens(
            acct,
            email=str(res.get("token_email") or target_email),
            access_token=str(res.get("access_token") or ""),
            session_token=str(res["token"]),
            auth_id=str(res.get("workos_id") or ""),
        )
        ok_verify, det_verify = P.probe_account(P.get_account(acct, cfg) or {"name": acct, "email": target_email})
        if ok_verify:
            P.record_ok(acct, f"auto login ok ({det_verify})")
            print(f"[{acct}] Cursor automated login & verification OK ({det_verify}).", flush=True)
            return 0
        P.record_error(acct, f"token saved but probe failed: {det_verify}", cfg)
        print(f"[{acct}] Token saved but verification notice: {det_verify}", flush=True)
        return 1

    err = str(res.get("error") or "Cursor login did not return token")
    P.record_error(acct, err, cfg)
    print(f"[{acct}] Cursor automated login failed: {err}", flush=True)
    return 1


def main() -> int:
    ap = argparse.ArgumentParser(description="Automated Cursor pool login")
    ap.add_argument("--acct", required=True)
    ap.add_argument("--email", default="")
    ap.add_argument("--mode", default="auto", choices=("auto", "interactive"))
    ap.add_argument("--timeout", type=int, default=220)
    args = ap.parse_args()
    return auto_login(args.acct, args.email, mode=args.mode, timeout_sec=args.timeout)


if __name__ == "__main__":
    raise SystemExit(main())
