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
import contextlib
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


def _extract_cursor_auth_from_ctx(ctx: Any, acct: str, email: str) -> tuple[bool, str]:
    import pool as P  # type: ignore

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
                return True, "xdg_auth_json"
        except Exception:
            pass
    try:
        cks = ctx.cookies(["https://www.cursor.com", "https://cursor.com", "https://authenticator.cursor.sh"])
        st_val = ""
        at_val = ""
        for ck in cks:
            nm = str(ck.get("name") or "")
            val = str(ck.get("value") or "")
            if nm == "WorkosCursorSessionToken" and val:
                st_val = val
            elif nm == "access-token" and val:
                at_val = val
        if st_val or at_val:
            uid = st_val.split("::", 1)[0] if "::" in st_val else ""
            P.write_account_tokens(
                acct,
                email=email,
                access_token=at_val,
                session_token=st_val,
                auth_id=uid,
            )
            return True, "cursor_cookie"
    except Exception:
        pass
    return False, ""


def _run_gmail_browser_oauth(
    acct: str,
    email: str,
    *,
    headful: bool = False,
    wait_manual: bool = False,
    timeout_sec: int = 180,
) -> int:
    import pool as P  # type: ignore

    sys.path.insert(0, str(SHARED_DIR))
    from cred_lookup import load_credentials_for_account
    from google_web_sso import (
        build_chrome_context,
        effective_manual_wait_sec,
        ensure_google_sso_seeded_into_profile,
        launch_xvfb_or_env,
        poll_handoff_cmd_file,
        resolve_proxy_for_pool_account,
        run_google_oauth_with_handoff,
        step_google_oauth,
        stop_xvfb,
        warm_sealed_gmail_in_context,
    )
    try:
        import google_sso_vault as gsv  # type: ignore
    except Exception:
        gsv = None

    creds = load_credentials_for_account(ROOT_DIR, pool="cursor", acct=acct, email=email)
    target_email = str(email or creds.get("raw_email") or creds.get("email") or "").strip()
    proxy_url = resolve_proxy_for_pool_account(ROOT_DIR, "cursor", acct, email_hint=target_email)

    agent_bin = shutil.which("cursor-agent") or str(Path.home() / ".local/bin/cursor-agent")
    xdg = P.xdg_home(acct)
    xdg.mkdir(parents=True, mode=0o700, exist_ok=True)
    cli_proc = None
    auth_url = ""
    if Path(agent_bin).is_file() or shutil.which(agent_bin):
        c_env = dict(os.environ, XDG_CONFIG_HOME=str(xdg), BROWSER="/bin/echo")
        cli_proc = subprocess.Popen([agent_bin, "login"], env=c_env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
        dl_u = time.time() + 12
        while time.time() < dl_u and cli_proc.stdout is not None:
            ln = cli_proc.stdout.readline()
            m = re.search(r"https://[^\s]+", ln or "") if ln else None
            if m and ("cursor" in m.group(0).lower() or "workos" in m.group(0).lower()):
                auth_url = m.group(0).strip()
                break
            if cli_proc.poll() is not None:
                break
    if not auth_url:
        auth_url = "https://authenticator.cursor.sh/"

    prof_dir = BOT_DIR / "profiles" / acct
    prof_dir.mkdir(parents=True, mode=0o700, exist_ok=True)

    try:
        from patchright.sync_api import sync_playwright
    except ImportError:
        from playwright.sync_api import sync_playwright

    env, headless, xvfb = launch_xvfb_or_env(acct, headful=headful)
    ctx = None
    lease_cm = (
        gsv.google_session_lease(ROOT_DIR, target_email, holder=f"oauth:cursor:{acct}", timeout_sec=90.0)
        if (gsv is not None and "@" in target_email)
        else contextlib.nullcontext({"acquired": False})
    )
    try:
        with lease_cm, sync_playwright() as pw:
            seeded, vault_ck = ensure_google_sso_seeded_into_profile(ROOT_DIR, "cursor", acct, target_email, prof_dir, proxy_url=proxy_url)
            ctx = build_chrome_context(pw, prof_dir, headless=headless, env=env, proxy_url=proxy_url, locale="en-US")
            if vault_ck:
                try:
                    ctx.add_cookies(vault_ck)
                except Exception:
                    pass
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            if vault_ck and "@" in target_email:
                warm_sealed_gmail_in_context(ROOT_DIR, ctx, page, target_email, pool="cursor", acct=acct)
            try:
                page.goto(auth_url, wait_until="domcontentloaded", timeout=35000)
            except Exception:
                pass

            def _cursor_ready(_p: Any = None) -> bool:
                ok_e, _ = _extract_cursor_auth_from_ctx(ctx, acct, target_email)
                return ok_e

            eff_wait = effective_manual_wait_sec(timeout_sec, 180) if wait_manual else max(60, int(timeout_sec or 120))
            deadline = time.time() + eff_wait
            g_clicked = False
            g_state: dict[str, Any] = {"sent_ts": time.time()}
            disp_v = str(env.get("DISPLAY") or ":0").strip() or ":0"
            tgt_v = str(os.environ.get("AIGROUPCHAT_HANDOFF_TARGET") or ("recovery" if disp_v == ":98" else "display0"))
            announced = False

            while time.time() < deadline:
                if _cursor_ready(page):
                    break
                try:
                    pgs = [p for p in ctx.pages if not p.is_closed()]
                except Exception:
                    break
                if not pgs:
                    break
                cp = pgs[-1]
                cu = str(getattr(cp, "url", "") or "").lower()
                poll_handoff_cmd_file(cp, creds, g_state, target_ready_fn=_cursor_ready)

                if "accounts.google.com" in cu:
                    if wait_manual:
                        ok_g, rc_g, det_g = run_google_oauth_with_handoff(
                            cp, acct, creds, root=ROOT_DIR,
                            timeout_sec=(0 if int(timeout_sec or 0) <= 0 else max(45, int(deadline - time.time()))),
                            wait_manual=True, is_target_ready=_cursor_ready, started_ts=g_state["sent_ts"], disp=disp_v,
                        )
                    else:
                        ok_g, rc_g, det_g = step_google_oauth(
                            cp, acct, creds, root=ROOT_DIR,
                            timeout_sec=min(75, max(25, int(deadline - time.time()))),
                            is_target_ready=_cursor_ready, started_ts=g_state["sent_ts"], pause_on_challenge=True, state=g_state,
                        )
                    if ok_g or _cursor_ready():
                        break
                    if not wait_manual:
                        print(f"[{acct}] needs_human_verification: Cursor Google SSO paused ({det_g})", flush=True)
                        return rc_g or 1

                if not g_clicked and ("cursor" in cu or "workos" in cu):
                    for sel in ("button:has-text('Continue with Google')", "a:has-text('Continue with Google')", "button:has-text('Google')"):
                        try:
                            loc = cp.locator(sel).first
                            if loc.count() > 0 and loc.is_visible():
                                loc.click(timeout=3000)
                                g_clicked = True
                                print(f"[{acct}] Clicked Cursor Continue with Google...", flush=True)
                                break
                        except Exception:
                            pass

                for btxt in ("Yes, Log In", "Authorize", "Continue", "Allow"):
                    try:
                        loc = cp.locator(f"button:has-text('{btxt}')").first
                        if loc.count() > 0 and loc.is_visible():
                            loc.click(timeout=2000)
                            time.sleep(1.5)
                            break
                    except Exception:
                        pass

                if wait_manual and not announced and (time.time() - g_state["sent_ts"]) > 12:
                    announced = True
                    print(f"[{acct}] [HANDOFF_REQUIRED] target={tgt_v} display={disp_v} reason=请在画面完成 Cursor Google 授权或验证", flush=True)

                time.sleep(0.8)

            if _cursor_ready(page):
                ok_v, det_v = P.probe_account(P.get_account(acct, P.load_config()) or {"name": acct, "email": target_email})
                if ok_v:
                    P.record_ok(acct, f"gmail sso ok ({det_v})")
                if gsv is not None:
                    try:
                        gsv.wean_third_party_profile_google_cookies(ROOT_DIR, "cursor", prof_dir, email=target_email, ctx=ctx, source="oauth_wean:cursor")
                    except Exception:
                        pass
                print(f"[{acct}] Cursor Gmail Google OAuth ok (seeded={seeded}).", flush=True)
                return 0
            print(f"[{acct}] needs_human_verification: Cursor OAuth did not complete", flush=True)
            return 1
    finally:
        if ctx is not None:
            try:
                ctx.close()
            except Exception:
                pass
        stop_xvfb(xvfb)
        if cli_proc is not None and cli_proc.poll() is None:
            try:
                cli_proc.terminate()
            except Exception:
                pass


def auto_login(acct: str, email: str = "", *, mode: str = "auto", headful: bool = False, wait_manual: bool = False, gmail_sso: bool = False, timeout_sec: int = 220) -> int:
    cfg = P.load_config()
    acct_obj = P.get_account(acct, cfg) or {"name": acct, "email": email}
    target_email = str(email or acct_obj.get("email") or "").strip()

    # 1. Existing valid token check
    ok_now, det_now = P.probe_account(acct_obj)
    if ok_now:
        P.record_ok(acct, det_now)
        print(f"[{acct}] Cursor credentials already valid ({det_now}).", flush=True)
        return 0

    if gmail_sso or (target_email.lower().endswith(("@gmail.com", "@googlemail.com")) and (headful or wait_manual or not load_credentials_for_account(ROOT_DIR, pool="cursor", acct=acct, email=target_email).get("cursor_password"))):
        return _run_gmail_browser_oauth(acct, target_email, headful=headful, wait_manual=wait_manual, timeout_sec=timeout_sec)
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
    ap.add_argument("--headful", action="store_true")
    ap.add_argument("--wait-manual", action="store_true")
    ap.add_argument("--gmail-sso", action="store_true")
    ap.add_argument("--timeout", type=int, default=220)
    args = ap.parse_args()
    return auto_login(args.acct, args.email, mode=args.mode, headful=args.headful, wait_manual=args.wait_manual, gmail_sso=args.gmail_sso, timeout_sec=args.timeout)


if __name__ == "__main__":
    raise SystemExit(main())
