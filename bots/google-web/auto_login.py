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
import contextlib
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
    gsv,
    launch_xvfb_or_env,
    prepare_v10_profile_cookies,
    resolve_proxy_for_pool_account,
    safe_body_text,
    step_google_oauth,
        run_google_oauth_with_handoff,
    stop_xvfb,
    visible_locator,
    warm_sealed_gmail_in_context,
)

PROXY = os.environ.get("GOOGLEWEB_PROXY", "http://127.0.0.1:7890")
SIGNIN_URL = "https://accounts.google.com/ServiceLogin?hl=en&continue=https%3A%2F%2Fwww.google.com%2Fsearch%3Fudm%3D50%26hl%3Den%26gl%3Dus"
AI_MODE_URL = "https://www.google.com/search?udm=50&hl=en&gl=us"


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
        if gsv is not None:
            if gsv.profile_has_valid_google_auth(p):
                return p
        elif (p / "Default/Cookies").is_file() or (p / "Cookies").is_file():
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


def auto_login(acct: str, email: str = "", *, headful: bool = False, wait_manual: bool = False, timeout_sec: int = 120) -> int:
    creds = load_credentials_for_account(ROOT_CANDIDATE, pool="google-web", acct=acct, email=email)
    target_email = str(email or creds.get("raw_email") or creds.get("email") or "").strip()

    if gsv is not None and target_email:
        try:
            gsv.ensure_live_proxy_for_email(ROOT_CANDIDATE, target_email, prefer_us=True, check_connectivity=True)
        except Exception:
            pass
    active_proxy = resolve_proxy_for_pool_account(
        ROOT_CANDIDATE, "google-web", acct, fallback_proxy=PROXY, email_hint=target_email
    )

    # Fast path 0: seed directly from Single-Writer Google SSO Vault if available
    if gsv is not None and target_email:
        canon_em, _ = canonical_email(target_email)
        dst_prof = BOT_DIR / "profiles" / acct
        vault_cookies = gsv.checkout_latest_google_cookies(ROOT_CANDIDATE, canon_em, include_live_pools=True)
        if gsv.restore_v10_profile_bundle(ROOT_CANDIDATE, canon_em, dst_prof, clear_v11_chrome_marker=True, acct_name=acct):
            if vault_cookies:
                gsv.merge_freshest_google_cookies_into_profile(ROOT_CANDIDATE, canon_em, dst_prof, proxy_url=active_proxy, flush_sqlite=False, acct_name=acct)
            print(f"[{acct}] Restored v10 bundle + latest Single-Writer Vault cookies for {canon_em}; verifying...", flush=True)
            (BOT_DIR / "profiles" / f"{acct}.email").write_text(target_email + "\n", encoding="utf-8")
            if _run_accounts_check(acct) == 0:
                clear_web_bridge_cooldown(ROOT_CANDIDATE, "google-web", acct)
                gsv.record_google_sso_success(ROOT_CANDIDATE, canon_em, source_pool="google-web", source_profile_dir=dst_prof, verified_ok=True, propagate=True, flush_sqlite=False)
                print(f"[{acct}] Restored from Single-Writer Vault v10 bundle and verified OK.", flush=True)
                return 0
        if vault_cookies:
            print(f"[{acct}] Found Single-Writer Vault SSO cookies ({len(vault_cookies)}) for {canon_em}; injecting v10...", flush=True)
            inj = gsv.inject_plaintext_cookies_v10(
                dst_prof, vault_cookies, proxy_url=active_proxy, flush_sqlite=True, clear_v11_chrome_marker=True, acct_name=acct
            )
            if inj.get("ok"):
                (BOT_DIR / "profiles" / f"{acct}.email").write_text(target_email + "\n", encoding="utf-8")
                if _run_accounts_check(acct) == 0:
                    clear_web_bridge_cooldown(ROOT_CANDIDATE, "google-web", acct)
                    gsv.record_google_sso_success(ROOT_CANDIDATE, canon_em, source_pool="google-web", source_profile_dir=dst_prof, verified_ok=True, propagate=True, flush_sqlite=False)
                    print(f"[{acct}] Restored from Single-Writer Vault v10 and verified OK.", flush=True)
                    return 0

    # Fast path 1: clone matching Gemini Web session (plaintext v10, skipping anonymous NID shells)
    src_gm = _find_matching_gemini_profile(ROOT_CANDIDATE, acct, target_email)
    if src_gm is not None:
        print(f"[{acct}] Found matching Gemini Web profile ({src_gm.name}); syncing v10 SSO cookies...", flush=True)
        try:
            import sync_from_gemini as sg  # type: ignore

            dst_prof = BOT_DIR / "profiles" / acct
            if sg._clone_profile(src_gm, dst_prof, email=target_email):
                if target_email:
                    (BOT_DIR / "profiles" / f"{acct}.email").write_text(target_email + "\n", encoding="utf-8")
                if _run_accounts_check(acct) == 0:
                    clear_web_bridge_cooldown(ROOT_CANDIDATE, "google-web", acct)
                    print(f"[{acct}] Synced from gemini-web and verified OK.", flush=True)
                    return 0
                print(f"[{acct}] Cloned Gemini profile needs fresh Google login; continuing with OAuth...", flush=True)
        except Exception as exc:
            print(f"[{acct}] Gemini clone skipped ({exc}); continuing with Google login...", flush=True)

    _gw_has_vault = False
    if gsv is not None and target_email:
        try:
            _vck_gw, _ = gsv.load_master_vault_cookies(ROOT_CANDIDATE, target_email)
            _gw_has_vault = bool(_vck_gw and gsv.summarize_google_cookies(_vck_gw).get("valid_auth"))
        except Exception:
            _gw_has_vault = False
    if (not target_email or (not creds.get("password") and not _gw_has_vault)) and not wait_manual:
        print(f"[{acct}] 缺少邮箱或密码凭据，无法自动登录（请在添加时填写或切桌面交互）", flush=True)
        return 1

    try:
        from patchright.sync_api import sync_playwright
    except ImportError:
        from playwright.sync_api import sync_playwright

    prof_dir = BOT_DIR / "profiles" / acct
    env, headless, xvfb = launch_xvfb_or_env(acct, headful=headful)
    ctx = None
    lease_cm = (
        gsv.google_session_lease(ROOT_CANDIDATE, target_email, holder=f"oauth:google-web:{acct}", timeout_sec=90.0)
        if (gsv is not None and target_email and "@" in target_email)
        else contextlib.nullcontext({"acquired": False})
    )
    try:
        with lease_cm, sync_playwright() as pw:
            if gsv is not None:
                try:
                    gsv.scrub_duplicate_google_cookies_sqlite(prof_dir)
                except Exception:
                    pass
            vault_seed = prepare_v10_profile_cookies(
                ROOT_CANDIDATE, "google-web", acct, prof_dir, email_hint=target_email, proxy_url=active_proxy, for_oauth_login=True
            )
            ctx = build_chrome_context(pw, prof_dir, headless=headless, env=env, proxy_url=active_proxy)
            if vault_seed:
                try:
                    ctx.add_cookies(vault_seed)
                except Exception:
                    pass
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            warm_res = warm_sealed_gmail_in_context(
                ROOT_CANDIDATE, ctx, page, target_email, pool="google-web", acct=acct
            )
            try:
                page.goto(AI_MODE_URL, wait_until="domcontentloaded", timeout=45000)
            except Exception:
                pass
            page.wait_for_timeout(2000)
            if not _is_google_ai_ready(page):
                page.goto(SIGNIN_URL, wait_until="domcontentloaded", timeout=45000)
                ok, rc, detail = run_google_oauth_with_handoff(
                    page,
                    acct,
                    creds,
                    root=ROOT_CANDIDATE,
                    timeout_sec=(0 if (wait_manual and int(timeout_sec or 0) <= 0) else max(int(timeout_sec or 0), 240)),
                    wait_manual=wait_manual,
                    is_target_ready=_is_google_ai_ready,
                    disp=str(env.get("DISPLAY") or ":0"),
                )
                if not ok:
                    print(f"[{acct}] Google AI Mode login failed: {detail}", flush=True)
                    return rc
            try:
                ctx.storage_state(path=str(prof_dir / "storage_state.json"))
            except Exception:
                pass
            if target_email:
                prof_dir.parent.mkdir(parents=True, exist_ok=True)
                (prof_dir.parent / f"{acct}.email").write_text(target_email + "\n", encoding="utf-8")
            try:
                os.chmod(prof_dir, 0o700)
            except OSError:
                pass
    finally:
        if ctx is not None:
            if gsv is not None and target_email and "@" in target_email and not locals().get("warm_res", {}).get("signed_out"):
                try:
                    gsv.checkin_rotated_google_cookies(
                        ROOT_CANDIDATE, target_email, ctx.cookies() or [], source="pool:google-web:auto_login", profile_dir=prof_dir
                    )
                except Exception:
                    pass
            try:
                ctx.close()
            except Exception:
                pass
        stop_xvfb(xvfb)

    if gsv is not None:
        try:
            gsv.scrub_duplicate_google_cookies_sqlite(prof_dir)
        except Exception:
            pass
    rc_chk = _run_accounts_check(acct)
    if rc_chk == 0:
        clear_web_bridge_cooldown(ROOT_CANDIDATE, "google-web", acct)
        if gsv is not None and target_email:
            try:
                gsv.record_google_sso_success(ROOT_CANDIDATE, target_email, source_pool="google-web", source_profile_dir=prof_dir, verified_ok=True, propagate=True, flush_sqlite=False)
            except Exception:
                pass
        print(f"[{acct}] Google AI Mode login & check verified OK.", flush=True)
        return 0
    return rc_chk


def main() -> int:
    ap = argparse.ArgumentParser(description="Automated google-web login and Gemini profile sync")
    ap.add_argument("--acct", required=True)
    ap.add_argument("--email", default="")
    ap.add_argument("--headful", action="store_true")
    ap.add_argument("--wait-manual", action="store_true")
    ap.add_argument("--timeout", type=int, default=120)
    args = ap.parse_args()
    return auto_login(args.acct, args.email, headful=args.headful, wait_manual=bool(args.wait_manual), timeout_sec=args.timeout)


if __name__ == "__main__":
    raise SystemExit(main())
