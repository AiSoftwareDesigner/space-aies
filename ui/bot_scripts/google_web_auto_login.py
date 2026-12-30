#!/usr/bin/env python3
"""Automated Google AI Mode (`google-web`) login + session clone from `gemini-web`.

Order of operations:
1. If same canonical email already has a healthy `bots/gemini-web/profiles/<src>` Chrome profile,
   clone lightweight Google SSO session artifacts -> run `accounts.py check <acct>` -> clear bridge cooldown.
2. Otherwise resolve credentials from `cred_lookup.py` (state/ui_credentials.json + matrix/vault),
   automate Google Accounts Sign-In against `udm=50`, run `accounts.py check <acct>`, and clear `:8798` cooldown.
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT_CANDIDATE = SCRIPT_DIR.parent.parent if (SCRIPT_DIR.parent / "config.json").is_file() else Path(os.environ.get("OPENAB_HOME") or "/home/ubuntu/ai-group-chat")
BOT_DIR = SCRIPT_DIR.parent if (SCRIPT_DIR.parent / "accounts.py").is_file() else (ROOT_CANDIDATE / "bots/google-web")
SHARED_DIR = ROOT_CANDIDATE / "bots/shared"
for p in (str(SCRIPT_DIR), str(BOT_DIR), str(SHARED_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from cred_lookup import (  # noqa: E402
    canonical_email,
    clear_web_bridge_cooldown,
    load_credentials_for_account,
)
from google_web_sso import (  # noqa: E402
    build_chrome_context,
    launch_xvfb_or_env,
    safe_body_text,
    step_google_oauth,
    stop_xvfb,
    visible_locator,
)

PROXY = os.environ.get("GOOGLEWEB_PROXY", "http://127.0.0.1:7890")
SIGNIN_URL = "https://accounts.google.com/ServiceLogin?hl=zh-CN&continue=https%3A%2F%2Fwww.google.com%2Fsearch%3Fq%3Dhi%26udm%3D50"
AI_MODE_URL = "https://www.google.com/search?q=hi&udm=50"


def _find_matching_gemini_profile(root: Path, acct: str, target_email: str) -> Path | None:
    gm_dir = root / "bots/gemini-web"
    if not gm_dir.is_dir():
        return None
    canon_target, _ = canonical_email(target_email)
    try:
        import json
        cfg = json.loads((gm_dir / "config.json").read_text(encoding="utf-8"))
    except Exception:
        cfg = {}
    st_accounts = {}
    try:
        import json
        st_accounts = json.loads((gm_dir / "state/accounts-status.json").read_text(encoding="utf-8")).get("accounts") or {}
    except Exception:
        pass

    candidates: list[str] = []
    for item in cfg.get("accounts") or []:
        if not isinstance(item, dict) or not item.get("name"):
            continue
        cname = str(item["name"])
        c_em, _ = canonical_email(str(item.get("email") or ""))
        if (canon_target and c_em == canon_target) or cname == acct:
            candidates.append(cname)
    if acct not in candidates:
        candidates.append(acct)

    # Prefer ok state first
    candidates.sort(key=lambda n: 0 if (st_accounts.get(n) or {}).get("state") == "ok" else 1)
    for cname in candidates:
        p = gm_dir / "profiles" / cname
        if (p / "Default/Cookies").is_file() or (p / "Cookies").is_file():
            return p
    return None


def _run_accounts_check(acct: str) -> int:
    subprocess.run([sys.executable, str(BOT_DIR / "accounts.py"), "reset", acct], check=False)
    r = subprocess.run([sys.executable, str(BOT_DIR / "accounts.py"), "check", acct], check=False)
    return r.returncode


def _is_google_ai_ready(page: Any) -> bool:
    url = str(page.url or "").lower()
    if "accounts.google.com" in url:
        return False
    if "google.com" not in url:
        return False
    body = safe_body_text(page).lower()
    if "sign in" in body and visible_locator(page, 'a[href*="ServiceLogin"], a:has-text("Sign in"), a:has-text("登录")', 600):
        return False
    return bool(visible_locator(page, 'textarea, div[contenteditable="true"], input[name="q"]', 800))


def auto_login(acct: str, email: str = "", *, headful: bool = False, timeout_sec: int = 120) -> int:
    creds = load_credentials_for_account(ROOT_CANDIDATE, pool="google-web", acct=acct, email=email)
    target_email = str(email or creds.get("raw_email") or creds.get("email") or "").strip()

    # Fast path 1: clone matching Gemini Web session if healthy
    src_gm = _find_matching_gemini_profile(ROOT_CANDIDATE, acct, target_email)
    if src_gm is not None:
        print(f"[{acct}] Found matching Gemini Web profile ({src_gm.name}); syncing session cookies...", flush=True)
        try:
            import sync_from_gemini as sg  # type: ignore

            dst_prof = BOT_DIR / "profiles" / acct
            if sg._clone_profile(src_gm, dst_prof):
                if target_email:
                    (BOT_DIR / "profiles" / f"{acct}.email").write_text(target_email + "\n", encoding="utf-8")
                if _run_accounts_check(acct) == 0:
                    clear_web_bridge_cooldown(ROOT_CANDIDATE, "google-web", acct)
                    print(f"[{acct}] Synced from gemini-web and verified OK.", flush=True)
                    return 0
                print(f"[{acct}] Cloned Gemini profile needs fresh Google login; continuing with OAuth...", flush=True)
        except Exception as exc:
            print(f"[{acct}] Gemini clone skipped ({exc}); continuing with Google login...", flush=True)

    if not target_email or not creds.get("password"):
        print(f"[{acct}] 缺少邮箱或密码凭据，无法自动登录（请在添加时填写或切桌面交互）", flush=True)
        return 1

    try:
        from patchright.sync_api import sync_playwright
    except ImportError:
        from playwright.sync_api import sync_playwright

    prof_dir = BOT_DIR / "profiles" / acct
    env, headless, xvfb = launch_xvfb_or_env(acct, headful=headful)
    ctx = None
    try:
        with sync_playwright() as pw:
            ctx = build_chrome_context(pw, prof_dir, headless=headless, env=env, proxy_url=PROXY)
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            try:
                page.goto(AI_MODE_URL, wait_until="domcontentloaded", timeout=45000)
            except Exception:
                pass
            page.wait_for_timeout(2000)
            if not _is_google_ai_ready(page):
                page.goto(SIGNIN_URL, wait_until="domcontentloaded", timeout=45000)
                ok, rc, detail = step_google_oauth(
                    page,
                    acct,
                    creds,
                    root=ROOT_CANDIDATE,
                    timeout_sec=timeout_sec,
                    is_target_ready=_is_google_ai_ready,
                )
                if not ok:
                    print(f"[{acct}] Google AI Mode login failed: {detail}", flush=True)
                    return rc
            if target_email:
                prof_dir.parent.mkdir(parents=True, exist_ok=True)
                (prof_dir.parent / f"{acct}.email").write_text(target_email + "\n", encoding="utf-8")
            try:
                os.chmod(prof_dir, 0o700)
            except OSError:
                pass
    finally:
        if ctx is not None:
            try:
                ctx.close()
            except Exception:
                pass
        stop_xvfb(xvfb)

    rc_chk = _run_accounts_check(acct)
    if rc_chk == 0:
        clear_web_bridge_cooldown(ROOT_CANDIDATE, "google-web", acct)
        print(f"[{acct}] Google AI Mode login & check verified OK.", flush=True)
        return 0
    return rc_chk


def main() -> int:
    ap = argparse.ArgumentParser(description="Automated google-web login and Gemini profile sync")
    ap.add_argument("--acct", required=True)
    ap.add_argument("--email", default="")
    ap.add_argument("--headful", action="store_true")
    ap.add_argument("--timeout", type=int, default=120)
    args = ap.parse_args()
    return auto_login(args.acct, args.email, headful=args.headful, timeout_sec=args.timeout)


if __name__ == "__main__":
    raise SystemExit(main())
