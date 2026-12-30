#!/usr/bin/env python3
"""Obtain WorkBuddy/CodeBuddy desktop auth (workbuddy-desktop-ai.info) via Donut.

Uses the same APP login protocol as WorkBuddy AI:
  1) POST /v2/plugin/auth/state?platform=workbuddy-ai  → {state, authUrl}
  2) Open authUrl in the account's live Donut profile (Google session)
  3) Complete Google OAuth in-browser (AX/DOM; no Runtime.evaluate)
  4) Poll GET /v2/plugin/auth/token?state=... until tokens arrive
  5) GET /v2/plugin/account (+ /accounts) and write homes/<acct>/auth/workbuddy-desktop-ai.info

Usage:
  python3 bots/workbuddy/bin/login_desktop_token.py <pool_acct> [--port N] [--keep-open] [--attach-only]
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

# Reuse CDP helpers / Google click from web login script
sys.path.insert(0, str(Path(__file__).resolve().parent))
from login_codebuddy_donut import (  # noqa: E402
    CDP,
    click_ax_safe,
    fill_password_if_needed,
    launch,
    list_pages,
    pierce_click_login_google,
    wait_tab,
)

ROOT = Path("/home/ubuntu/ai-group-chat")
POOL = ROOT / "bots/workbuddy"
STATUS = POOL / "state/accounts-status.json"
LIVE_MAP = POOL / "donut_live_profile_map.json"
CONFIG = POOL / "config.json"
API = "https://www.workbuddy.ai"
PLATFORM = "workbuddy-ai"
UA = "WorkBuddyAI/5.5.2"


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


def poll_token(state: str, timeout: float = 180):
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
    # drop X-No-* for authenticated calls
    url = API + "/v2/plugin/account"
    req = urllib.request.Request(
        url,
        method="GET",
        headers={
            "User-Agent": UA,
            "Accept": "application/json",
            "Authorization": f"Bearer {auth['accessToken']}",
            **({"X-Domain": auth["domain"]} if auth.get("domain") else {}),
        },
    )
    with urllib.request.urlopen(req, timeout=20) as r:
        j = json.loads(r.read().decode())
    return (j.get("data") or {})


def fetch_accounts(auth: dict):
    req = urllib.request.Request(
        API + "/v2/plugin/accounts",
        method="GET",
        headers={
            "User-Agent": UA,
            "Accept": "application/json",
            "Authorization": f"Bearer {auth['accessToken']}",
            **({"X-Domain": auth["domain"]} if auth.get("domain") else {}),
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            j = json.loads(r.read().decode())
        return (j.get("data") or {}).get("accounts") or []
    except Exception:
        return []


def resolve_profile(pool_acct: str) -> tuple[str, Path, str]:
    """Resolve permanent Donut/Wayfern profile. Prefer live map, else gmail_donut_profiles fallback."""
    cfg = load_json(CONFIG, {"accounts": []})
    row = next((a for a in cfg.get("accounts") or [] if a.get("name") == pool_acct), None)
    if not row:
        raise SystemExit(f"unknown pool acct: {pool_acct}")
    gmail_id = row.get("gmail_id") or row.get("gmail") or ""
    email = row.get("email") or (f"{gmail_id}@gmail.com" if gmail_id else pool_acct)
    live = load_json(LIVE_MAP, {"profiles": {}}).get("profiles") or {}
    ud = live.get(pool_acct)
    candidates = []
    if ud:
        candidates.append(Path(ud))
    if gmail_id:
        candidates.append(ROOT / "gmail/gmail_donut_profiles" / gmail_id / "profile")
    candidates.append(POOL / "codebuddy_donut_profiles" / pool_acct / "profile")
    p = None
    for c in candidates:
        if c.exists():
            p = c
            break
    if p is None:
        # create permanent gmail Donut profile dir for first login
        if not gmail_id:
            raise SystemExit(f"no live Donut map / gmail_id for {pool_acct}")
        p = ROOT / "gmail/gmail_donut_profiles" / gmail_id / "profile"
        p.mkdir(parents=True, exist_ok=True)
    return gmail_id, p, email


def _norm_gmail(email: str) -> str:
    e = (email or "").lower().strip()
    if "@" in e:
        local, dom = e.split("@", 1)
        if "gmail" in dom or "googlemail" in dom:
            return local.replace(".", "") + "@gmail.com"
    return e


def gmail_secrets(gmail_id: str) -> dict:
    """password/totp from matrix or local files. Never print secrets."""
    out = {"password": "", "totp": ""}
    matrix = ROOT / "agy/skills/google-account-matrix/data/google_accounts_database.json"
    if matrix.exists():
        try:
            raw = json.loads(matrix.read_text())
            rows = raw if isinstance(raw, list) else raw.get("accounts", [])
            if isinstance(raw, dict) and not rows and all(isinstance(v, dict) for v in raw.values()):
                rows = [{"email": k, **v} for k, v in raw.items()]
            want = _norm_gmail(gmail_id if "@" in gmail_id else f"{gmail_id}@gmail.com")
            for r in rows:
                if not isinstance(r, dict):
                    continue
                if _norm_gmail(r.get("email") or "") == want or gmail_id in (r.get("email") or ""):
                    out["password"] = r.get("password") or ""
                    out["totp"] = r.get("2fa_key") or r.get("totp") or ""
                    break
        except Exception:
            pass
    if out["password"]:
        return out
    # gmail_donut_profiles batch creds (Friday Gmail batch etc.)
    batch = ROOT / "gmail" / "isolation" / "home" / ".gmail_batch_creds.json"
    if batch.exists():
        try:
            raw = json.loads(batch.read_text())
            key = gmail_id.split("@")[0] if "@" in gmail_id else gmail_id
            row = raw.get(key) or raw.get(gmail_id)
            if isinstance(row, dict):
                out["password"] = row.get("password") or out["password"]
                out["totp"] = row.get("2fa") or row.get("totp") or out["totp"]
                if out["password"]:
                    return out
        except Exception:
            pass
    # setup_gmail_donut / batch_login_guoan embedded ACCOUNTS
    for rel in ("gmail/setup_gmail_donut.py", "gmail/batch_login_guoan.py"):
        path = ROOT / rel
        if not path.exists():
            continue
        ns: dict = {}
        try:
            exec(compile(path.read_text(encoding="utf-8"), str(path), "exec"), ns)
        except Exception:
            continue
        for key in ("ACCOUNTS", "GMAIL_ACCOUNTS", "accounts"):
            rows = ns.get(key) or []
            for a in rows:
                if not isinstance(a, dict):
                    continue
                if a.get("id") == gmail_id or (a.get("email") or "").startswith(gmail_id + "@"):
                    out["password"] = a.get("password") or out["password"]
                    out["totp"] = a.get("2fa_key") or a.get("totp") or a.get("totp_key") or out["totp"]
                    if out["password"]:
                        return out
    candidates = [
        ROOT / "gmail" / "credentials.json",
        ROOT / "gmail" / "passwords.json",
        ROOT / "state" / "gmail_passwords.json",
    ]
    for c in candidates:
        if not c.exists():
            continue
        try:
            d = json.loads(c.read_text())
            if isinstance(d, dict):
                if gmail_id in d:
                    v = d[gmail_id]
                    if isinstance(v, dict):
                        out["password"] = v.get("password") or ""
                        out["totp"] = v.get("2fa_key") or v.get("totp") or ""
                    else:
                        out["password"] = str(v)
                    return out
                for k, v in d.items():
                    if gmail_id in k:
                        if isinstance(v, dict):
                            out["password"] = v.get("password") or ""
                            out["totp"] = v.get("2fa_key") or v.get("totp") or ""
                        else:
                            out["password"] = str(v)
                        return out
        except Exception:
            pass
    return out


def gmail_password(gmail_id: str) -> str:
    return gmail_secrets(gmail_id).get("password") or ""


def drive_oauth(port: int, email: str, password: str, timeout: float = 120):
    """Click through WorkBuddy login + Google chooser using existing CDP helpers."""
    deadline = time.time() + timeout
    last_url = ""
    while time.time() < deadline:
        pages = list_pages(port)
        urls = [p.get("url") or "" for p in pages]
        print("[*] pages:", [u[:100] for u in urls])
        # prefer google / login iframe host
        tab = wait_tab(port, timeout=5, prefer=("accounts.google", "signin", "workbuddy.ai/login", "codebuddy.ai/login"))
        if not tab:
            time.sleep(1)
            continue
        url = tab.get("url") or ""
        last_url = url
        cdp = CDP(tab["webSocketDebuggerUrl"])
        try:
            if "accounts.google.com" in url:
                # Password reauth for third-party OAuth
                if "challenge/pwd" in url or "/signin/challenge/pwd" in url:
                    print("[*] google password challenge")
                    if password and fill_password_if_needed(cdp, password):
                        click_ax_safe(cdp, ["Next", "下一步", "继续", "Continue", "Sign in", "登录"])
                        time.sleep(3)
                        continue
                    print("[!] password challenge but no password on disk")
                    return "challenge"
                # TOTP / authenticator
                if any(x in url for x in ("totp", "challenge/totp", "/signin/challenge/totp")):
                    secrets = gmail_secrets(email)
                    totp = secrets.get("totp") or ""
                    if totp:
                        from login_codebuddy_donut import get_totp_code, click_backend
                        code = get_totp_code(totp)
                        print("[*] filling TOTP ******")
                        focused = False
                        ax = cdp.call("Accessibility.getFullAXTree")
                        for n in ax.get("nodes", []):
                            name = n.get("name")
                            role = n.get("role")
                            if isinstance(name, dict):
                                name = name.get("value") or ""
                            if isinstance(role, dict):
                                role = role.get("value") or ""
                            low = str(name).lower()
                            if role == "textbox":
                                bid = n.get("backendDOMNodeId")
                                if bid and click_backend(cdp, bid, "totp-box"):
                                    focused = True
                                    break
                        if not focused:
                            click_ax_safe(cdp, ["Enter code", "验证码", "code", "PIN", "Nhập mã"])
                        time.sleep(0.3)
                        for _ in range(10):
                            cdp.call("Input.dispatchKeyEvent", {"type": "rawKeyDown", "key": "Backspace", "windowsVirtualKeyCode": 8, "nativeVirtualKeyCode": 8})
                            cdp.call("Input.dispatchKeyEvent", {"type": "keyUp", "key": "Backspace", "windowsVirtualKeyCode": 8, "nativeVirtualKeyCode": 8})
                        cdp.call("Input.insertText", {"text": code})
                        time.sleep(0.5)
                        if not click_ax_safe(cdp, ["Next", "下一步", "继续", "Continue", "Verify", "验证", "Tiếp theo"]):
                            cdp.call("Input.dispatchKeyEvent", {"type": "rawKeyDown", "key": "Enter", "windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13})
                            cdp.call("Input.dispatchKeyEvent", {"type": "keyUp", "key": "Enter", "windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13})
                        time.sleep(4)
                        continue
                    print("[!] totp challenge; need human — window kept if --keep-open")
                    return "challenge"
                if "challenge/selection" in url:
                    print("[*] challenge selection — try authenticator / password options")
                    if click_ax_safe(cdp, [
                        "Google Authenticator", "身份验证器", "使用身份验证器应用",
                        "Authenticator", "输入密码", "password", "密码",
                        "Get a verification code from the Google Authenticator app",
                    ]):
                        time.sleep(3)
                        continue
                    print("[!] selection page unresolved; need human")
                    return "challenge"
                # choose account / next / password on generic pages
                if click_ax_safe(cdp, [email, email.split("@")[0], "继续", "Continue", "Next", "下一步"]):
                    print("[+] clicked google chooser/next")
                    time.sleep(2)
                    continue
                if password and fill_password_if_needed(cdp, password):
                    click_ax_safe(cdp, ["Next", "下一步", "继续", "Continue", "Sign in", "登录"])
                    time.sleep(2)
                    continue
                # SMS / phone human path only
                ax = cdp.call("Accessibility.getFullAXTree")
                blob = json.dumps(ax)[:4000].lower()
                if any(x in blob for x in ("验证码", "text message", "sms", "phone", "短信", "recaptcha", "i'm not a robot")):
                    if "password" in blob or "密码" in blob:
                        if password and fill_password_if_needed(cdp, password):
                            click_ax_safe(cdp, ["Next", "下一步", "继续", "Continue"])
                            time.sleep(2)
                            continue
                    print("[!] google challenge detected; need human SMS/captcha")
                    return "challenge"
                time.sleep(2)
                continue
            if "workbuddy.ai/login" in url or "codebuddy.ai/login" in url:
                href = pierce_click_login_google(cdp)
                print(f"[+] pierce google click → {href}")
                if isinstance(href, str) and href.startswith("http"):
                    cdp.call("Page.navigate", {"url": href})
                time.sleep(2.5)
                continue
            if any(x in url for x in ("/login/select", "/login/signin-callback", "/login/oneid", "success")):
                print("[+] oauth callback/select page", url[:120])
                time.sleep(2)
                # try click continue if needed
                click_ax_safe(cdp, ["继续", "Continue", "进入", "确认", "Confirm", "完成"])
                time.sleep(1)
                continue
            # maybe already done
            if "workbuddy.ai" in url and "login" not in url:
                print("[+] left login page:", url[:120])
                return "ok"
        except Exception as e:
            print(f"[!] drive step warn: {e}")
        finally:
            cdp.close()
        time.sleep(1.5)
    print(f"[!] drive_oauth timeout last={last_url[:120]}")
    return "timeout"


def login_one(pool_acct: str, port: int, keep_open: bool, attach_only: bool) -> int:
    gmail_id, ud, email = resolve_profile(pool_acct)
    print(f"[*] desktop login {pool_acct} gmail={gmail_id} profile={ud} port={port}")

    state_obj = fetch_auth_state()
    state = state_obj["state"]
    auth_url = state_obj["authUrl"]
    print(f"[*] state={state}")
    print(f"[*] authUrl={auth_url}")

    pages = list_pages(port)
    if pages and attach_only:
        print(f"[*] attach-only: {len(pages)} page(s) on :{port}")
        tab = wait_tab(port, timeout=5)
        cdp = CDP(tab["webSocketDebuggerUrl"])
        cdp.call("Page.navigate", {"url": auth_url})
        cdp.close()
    else:
        # launch (or relaunch) with the desktop authUrl
        launch(gmail_id, port, auth_url, use_proxy=True, profile_dir=ud)
        time.sleep(2)

    password = gmail_password(gmail_id)
    print(f"[*] matrix/local password present={bool(password)} len={len(password)}")
    drive_rc = drive_oauth(port, email, password, timeout=240)
    print(f"[*] drive_oauth → {drive_rc}")

    auth = poll_token(state, timeout=180 if drive_rc != "challenge" else 45)
    home_auth = POOL / "homes" / pool_acct / "auth"
    home_auth.mkdir(parents=True, exist_ok=True)
    meta = {
        "pool_acct": pool_acct,
        "gmail_id": gmail_id,
        "email": email,
        "state": state,
        "auth_url": auth_url,
        "drive_rc": drive_rc,
        "has_token": bool(auth),
        "method": "desktop_auth_state_poll",
        "ts": time.time(),
    }

    st = load_json(STATUS, {"accounts": {}})
    if not auth:
        meta["ok"] = False
        (home_auth / "desktop_login_meta.json").write_text(
            json.dumps(meta, ensure_ascii=False, indent=2) + "\n"
        )
        st.setdefault("accounts", {})[pool_acct] = {
            "state": "pending_desktop_token" if drive_rc != "challenge" else "awaiting_sms",
            "detail": f"desktop OAuth incomplete ({drive_rc})",
            "updated": time.time(),
        }
        st["updated_at"] = time.time()
        save_json(STATUS, st)
        print(f"[!] no desktop token for {pool_acct}")
        if not keep_open:
            subprocess.run(["pkill", "-f", f"user-data-dir={ud}"], check=False)
        return 3 if drive_rc == "challenge" else 1

    account = fetch_account(auth)
    accounts = fetch_accounts(auth) or ([account] if account else [])
    # normalize lastLogin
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
    out = home_auth / "workbuddy-desktop-ai.info"
    out.write_text(json.dumps(artifact, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.chmod(out, 0o600)
    meta["ok"] = True
    meta["uid"] = (account or {}).get("uid")
    meta["nickname"] = (account or {}).get("nickname")
    (home_auth / "desktop_login_meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2) + "\n"
    )
    st.setdefault("accounts", {})[pool_acct] = {
        "state": "ok",
        "detail": f"desktop token saved ({(account or {}).get('nickname')})",
        "updated": time.time(),
    }
    st["updated_at"] = time.time()
    save_json(STATUS, st)
    print(f"[✅] desktop auth written {out}")
    if not keep_open:
        subprocess.run(["pkill", "-f", f"user-data-dir={ud}"], check=False)
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("pool_acct")
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--keep-open", action="store_true")
    ap.add_argument("--attach-only", action="store_true", help="reuse existing CDP browser on port")
    x = ap.parse_args()
    port = x.port or (9940 + (abs(hash(x.pool_acct)) % 40))
    # Prefer 9942 if already up for demo_trial01
    if x.attach_only and not x.port:
        port = 9942
    sys.exit(login_one(x.pool_acct, port, x.keep_open, x.attach_only))


if __name__ == "__main__":
    main()
