#!/usr/bin/env python3
"""WorkBuddy desktop auth via browser-use Agent + persistent Donut profile.

Agent clicks through Google SSO. No fixed-selector login batch scripts.
Secrets stay in memory / sensitive_data; never printed.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path("/home/ubuntu/ai-group-chat")
POOL = ROOT / "bots/workbuddy"
STATUS = POOL / "state/accounts-status.json"
LIVE_MAP = POOL / "donut_live_profile_map.json"
GMAP = ROOT / "gmail/donut_gmail_profile_map.json"
CREDS = ROOT / "gmail/isolation/home/.gmail_batch_creds.json"
CONFIG = POOL / "config.json"
API = "https://www.workbuddy.ai"
PLATFORM = "workbuddy-ai"
UA = "WorkBuddyAI/5.5.2"
CHROME = str(
    sorted(Path.home().glob(".local/share/DonutBrowser/binaries/wayfern/*/chrome"))[-1]
)
BU_ENV = Path.home() / "software/browser-use/.env"
BU_PY = Path.home() / "software/browser-use/.venv/bin/python"


def load_json(path: Path, default):
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def save_json(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def api_json(method: str, path: str, body=None, headers=None, timeout=20):
    url = API + path
    data = None
    hdrs = {
        "User-Agent": UA,
        "Accept": "application/json",
        "X-No-Authorization": "true",
        "X-No-User-Id": "true",
        "X-No-Enterprise-Id": "true",
        "X-No-Department-Info": "true",
    }
    if headers:
        hdrs.update(headers)
    if body is not None:
        data = json.dumps(body).encode()
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        raw = e.read().decode(errors="replace")
        try:
            return e.code, json.loads(raw or "{}")
        except Exception:
            return e.code, {"raw": raw}


def fetch_auth_state():
    code, j = api_json("POST", f"/v2/plugin/auth/state?platform={PLATFORM}", body={})
    if code != 200 or not (j.get("data") or {}).get("state"):
        raise SystemExit(f"auth/state failed: {code} {j}")
    return j["data"]


def poll_token(state: str, timeout: float = 300):
    deadline = time.time() + timeout
    while time.time() < deadline:
        code, j = api_json("GET", f"/v2/plugin/auth/token?state={state}")
        data = (j or {}).get("data")
        if code == 200 and isinstance(data, dict) and data.get("accessToken"):
            auth = dict(data)
            now = int(time.time() * 1000)
            if not auth.get("expiresAt") and auth.get("expiresIn"):
                auth["expiresAt"] = now + int(auth["expiresIn"]) * 1000
            if not auth.get("refreshExpiresAt") and auth.get("refreshExpiresIn"):
                auth["refreshExpiresAt"] = now + int(auth["refreshExpiresIn"]) * 1000
            auth["lastRefreshTime"] = now
            return auth
        time.sleep(2)
    return None


def fetch_account(auth: dict):
    headers = {"Authorization": f"Bearer {auth['accessToken']}"}
    if auth.get("domain"):
        headers["X-Domain"] = auth["domain"]
    for k in list(headers):
        pass
    url = API + "/v2/plugin/account"
    # authenticated call without X-No-*
    hdrs = {"User-Agent": UA, "Accept": "application/json", **headers}
    req = urllib.request.Request(url, method="GET", headers=hdrs)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            j = json.loads(r.read().decode() or "{}")
            return (j or {}).get("data") or j
    except Exception:
        return None


def fetch_accounts(auth: dict):
    headers = {"Authorization": f"Bearer {auth['accessToken']}"}
    if auth.get("domain"):
        headers["X-Domain"] = auth["domain"]
    hdrs = {"User-Agent": UA, "Accept": "application/json", **headers}
    req = urllib.request.Request(API + "/v2/plugin/accounts", method="GET", headers=hdrs)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            j = json.loads(r.read().decode() or "{}")
            data = (j or {}).get("data")
            if isinstance(data, list):
                return data
            if isinstance(data, dict) and "accounts" in data:
                return data["accounts"]
            return data
    except Exception:
        return None


def resolve_acct(pool_acct: str):
    cfg = load_json(CONFIG, {})
    email = None
    gmail_id = pool_acct.replace("cb-", "")
    for a in cfg.get("accounts") or []:
        if a.get("name") == pool_acct:
            gmail_id = a.get("gmail_id") or gmail_id
            email = a.get("email")
            break
    email = email or f"{gmail_id}@gmail.com"
    live = load_json(LIVE_MAP, {}).get("profiles") or {}
    ud = live.get(pool_acct)
    if not ud:
        ud = str(ROOT / "gmail/gmail_donut_profiles" / gmail_id / "profile")
    ud_path = Path(ud)
    ud_path.mkdir(parents=True, exist_ok=True)
    return gmail_id, str(ud_path), email


def load_creds(gmail_id: str):
    allc = load_json(CREDS, {})
    c = allc.get(gmail_id) or {}
    return {
        "password": c.get("password") or "",
        "totp_secret": (c.get("2fa") or c.get("totp") or c.get("2fa_secret") or "").replace(" ", ""),
        "email": c.get("email") or f"{gmail_id}@gmail.com",
    }


def totp_now(secret: str) -> str:
    if not secret:
        return ""
    import pyotp

    return pyotp.TOTP(secret).now()


def update_status(pool_acct: str, state: str, detail: str):
    st = load_json(STATUS, {"accounts": {}})
    st.setdefault("accounts", {})[pool_acct] = {
        "state": state,
        "detail": detail,
        "updated": time.time(),
    }
    st["updated_at"] = time.time()
    save_json(STATUS, st)


def kill_profile_browsers(ud: str):
    subprocess.run(["pkill", "-f", f"user-data-dir={ud}"], check=False)
    time.sleep(2)


def find_cdp_for_profile(ud: str) -> int | None:
    try:
        out = subprocess.check_output(["pgrep", "-af", f"user-data-dir={ud}"], text=True)
    except subprocess.CalledProcessError:
        return None
    for line in out.splitlines():
        if "--type=" in line:
            continue
        if "remote-debugging-port=" in line:
            import re

            m = re.search(r"remote-debugging-port=(\d+)", line)
            if m:
                return int(m.group(1))
    return None


def extract_state_from_cmdline(ud: str) -> str | None:
    try:
        out = subprocess.check_output(["pgrep", "-af", f"user-data-dir={ud}"], text=True)
    except subprocess.CalledProcessError:
        return None
    import re

    for line in out.splitlines():
        m = re.search(r"state=([0-9a-fA-F-]{20,})", line)
        if m:
            return m.group(1)
    return None


async def run_agent(pool_acct: str, auth_url: str, ud: str, email: str, password: str, totp_secret: str, cdp_port: int | None):
    # ensure browser-use env
    from dotenv import load_dotenv

    load_dotenv(BU_ENV)
    from browser_use import Agent, Browser
    from browser_use.llm import ChatDeepSeek

    os.environ.setdefault("DISPLAY", ":0")
    os.environ.setdefault("XAUTHORITY", "/run/user/1000/gdm/Xauthority")
    os.environ["XMODIFIERS"] = "@im=none"

    sensitive = {}
    if password:
        sensitive["x_password"] = password
    if totp_secret:
        # refresh near use; agent may ask for code — provide current + instruction to re-ask
        sensitive["x_totp"] = totp_now(totp_secret)
    if email:
        sensitive["x_email"] = email

    task = f"""
Complete WorkBuddy desktop Google SSO login end-to-end.

Start URL (already open or navigate there): {auth_url}
Target Google account email: use sensitive data placeholder x_email

Steps the Agent must do itself:
1. On workbuddy.ai login page, click "Continue with Google" / Google SSO if shown.
2. If Google account chooser appears, select {email} (x_email).
3. If email identifier page: enter x_email and Next.
4. If password page: enter x_password and Next. Never echo the password.
5. If TOTP / 2-Step Verification / Authenticator code is asked: enter x_totp. If code rejected as expired, wait and stop with reason totp_retry_needed.
6. Solve/click through captcha / human verification if possible (checkbox). If stuck on SMS phone challenge, stop with reason=sms_blocked.
7. Approve/allow WorkBuddy / CodeBuddy OAuth consent if shown.
8. Success = landed on workbuddy.ai (not login) OR Google shows account connected / redirect completed.

Stop as soon as OAuth redirect finishes successfully. Report final URL and short status. Do not print secrets.
"""

    llm = ChatDeepSeek(model="deepseek-chat", temperature=0.2)

    if cdp_port:
        browser = Browser(cdp_url=f"http://127.0.0.1:{cdp_port}", is_local=True, keep_alive=True)
    else:
        browser = Browser(
            executable_path=CHROME,
            user_data_dir=ud,
            headless=False,
            keep_alive=True,
            chromium_sandbox=False,
            args=[
                "--no-sandbox",
                "--disable-dev-shm-usage",
                "--ozone-platform=x11",
                "--no-first-run",
                "--no-default-browser-check",
                "--password-store=basic",
                f"--proxy-server={os.environ.get('HTTPS_PROXY', 'http://127.0.0.1:7890')}",
                "--proxy-bypass-list=*.codebuddy.ai,*.codebuddy.com,*.workbuddy.ai,<local>",
            ],
        )

    agent = Agent(
        task=task,
        llm=llm,
        browser=browser,
        sensitive_data=sensitive or None,
        use_vision=True,
        max_failures=8,
        max_actions_per_step=4,
        flash_mode=False,
    )
    # navigate first if we launched fresh
    if not cdp_port:
        # Agent will open URL via task; also set initial action
        agent = Agent(
            task=task,
            llm=llm,
            browser=browser,
            sensitive_data=sensitive or None,
            use_vision=True,
            max_failures=8,
            initial_actions=[{"navigate": {"url": auth_url}}],
        )

    history = await agent.run(max_steps=40)
    final = ""
    try:
        final = history.final_result() if history else ""
    except Exception:
        final = str(history)[-500:] if history else ""
    return final


def save_auth(pool_acct: str, email: str, auth: dict, state: str, auth_url: str, ud: str):
    account = fetch_account(auth)
    accounts = fetch_accounts(auth) or ([account] if account else [])
    if isinstance(account, dict):
        account["lastLogin"] = True
        if not account.get("nickname"):
            account["nickname"] = email
    artifact = {
        "account": account,
        "auth": auth,
        "accounts": accounts,
        "allAccounts": accounts,
    }
    home_auth = POOL / "homes" / pool_acct / "auth"
    home_auth.mkdir(parents=True, exist_ok=True)
    out = home_auth / "workbuddy-desktop-ai.info"
    out.write_text(json.dumps(artifact, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.chmod(out, 0o600)
    meta = {
        "pool_acct": pool_acct,
        "email": email,
        "state": state,
        "auth_url": auth_url,
        "has_token": True,
        "method": "browser_use_agent",
        "profile": ud,
        "ok": True,
        "uid": (account or {}).get("uid") if isinstance(account, dict) else None,
        "nickname": (account or {}).get("nickname") if isinstance(account, dict) else None,
        "ts": time.time(),
    }
    (home_auth / "desktop_login_meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    update_status(pool_acct, "ok", f"desktop token saved via browser-use Agent ({meta.get('nickname')})")
    return str(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("pool_acct")
    ap.add_argument("--attach", action="store_true", help="attach existing CDP for this profile")
    ap.add_argument("--reuse-state", action="store_true", help="reuse state from existing chrome cmdline")
    ap.add_argument("--keep-open", action="store_true")
    ap.add_argument("--agent-timeout", type=int, default=420)
    x = ap.parse_args()
    pool_acct = x.pool_acct

    gmail_id, ud, email = resolve_acct(pool_acct)
    creds = load_creds(gmail_id)
    if pool_acct == "cb-demo_acct01" or (not creds["password"] and gmail_id == "demo_acct01"):
        update_status(pool_acct, "blocked", "no password in creds; SMS required")
        print(f"RESULT blocked | {pool_acct} | no password / SMS")
        return 4
    if not creds["password"]:
        update_status(pool_acct, "blocked", "no password in creds")
        print(f"RESULT blocked | {pool_acct} | no password")
        return 4

    print(f"[*] {pool_acct} gmail={gmail_id} profile={ud} has_2fa={bool(creds['totp_secret'])}")

    cdp = find_cdp_for_profile(ud) if x.attach else None
    state = None
    auth_url = None
    if x.reuse_state and cdp:
        state = extract_state_from_cmdline(ud)
        if state:
            auth_url = f"https://www.workbuddy.ai/login?platform=workbuddy-ai&state={state}"
            print(f"[*] reuse state from running chrome")
    if not state:
        if cdp and not x.reuse_state:
            # kill and relaunch cleanly with new state
            print("[*] killing existing profile browser for fresh state")
            kill_profile_browsers(ud)
            cdp = None
        state_obj = fetch_auth_state()
        state = state_obj["state"]
        auth_url = state_obj["authUrl"]
    print(f"[*] state ready (not printing full secrets)")

    # run agent
    try:
        final = asyncio.run(
            asyncio.wait_for(
                run_agent(
                    pool_acct,
                    auth_url,
                    ud,
                    email,
                    creds["password"],
                    creds["totp_secret"],
                    cdp,
                ),
                timeout=x.agent_timeout,
            )
        )
    except Exception as e:
        final = f"agent_error:{type(e).__name__}"
        print(f"[!] agent failed: {type(e).__name__}: {e}")

    print(f"[*] agent finished: {str(final)[:300]}")

    # poll token regardless — oauth may have completed
    auth = poll_token(state, timeout=120)
    if not auth:
        detail = f"no desktop token after agent ({str(final)[:120]})"
        if "sms" in str(final).lower():
            update_status(pool_acct, "awaiting_sms", detail)
            print(f"RESULT fail | {pool_acct} | sms/challenge")
            rc = 3
        else:
            update_status(pool_acct, "pending_desktop_token", detail)
            print(f"RESULT fail | {pool_acct} | no token")
            rc = 1
        if not x.keep_open:
            kill_profile_browsers(ud)
        return rc

    out = save_auth(pool_acct, email, auth, state, auth_url, ud)
    print(f"RESULT ok | {pool_acct} | auth={out}")
    if not x.keep_open:
        kill_profile_browsers(ud)
    return 0


if __name__ == "__main__":
    sys.exit(main())
