#!/usr/bin/env python3
"""Inject storage_state.json cookies into a local Chromium profile and optionally verify login.

Usage:
  import_session.py <acct> [--state path] [--profile-dir path] [--verify]
  import_session.py <acct> --fresh --verify   # wipe target profile first (DANGEROUS on prod)
"""
from __future__ import annotations
import argparse, json, os, shutil, sys, time

DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, DIR)
import accounts as A
from playwright.sync_api import sync_playwright

PROXY = os.environ.get("CHATGPTWEB_PROXY", "http://127.0.0.1:7890")
HOME = "https://chatgpt.com/"


def chrome_path():
    for c in ("/opt/google/chrome/chrome", "/usr/bin/google-chrome", "/usr/bin/chromium-browser", "/usr/bin/chromium"):
        if os.path.exists(c):
            return c
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("acct")
    ap.add_argument("--state", default="")
    ap.add_argument("--profile-dir", default="")
    ap.add_argument("--fresh", action="store_true", help="delete target profile before inject")
    ap.add_argument("--verify", action="store_true")
    ap.add_argument("--allow-prod-fresh", action="store_true", help="required with --fresh if profile-dir is under profiles/<acct> production name")
    args = ap.parse_args()
    acct = args.acct
    state_path = args.state or os.path.join(DIR, "sessions", acct, "storage_state.json")
    pdir = args.profile_dir or os.path.join(DIR, "profiles", acct)

    if not os.path.isfile(state_path):
        print(f"missing state: {state_path}", file=sys.stderr)
        return 1
    data = json.load(open(state_path))
    cookies = data.get("cookies") or []
    if not cookies:
        print("empty cookies", file=sys.stderr)
        return 3
    has_st = any("session-token" in (c.get("name") or "") for c in cookies)
    if not has_st:
        print("FAIL: storage_state lacks session-token", file=sys.stderr)
        return 3

    # safety: refuse wiping real prod profile unless explicit
    prod = os.path.join(DIR, "profiles", acct)
    if args.fresh and os.path.abspath(pdir) == os.path.abspath(prod) and not args.allow_prod_fresh:
        print("REFUSE --fresh on production profiles/<acct> without --allow-prod-fresh", file=sys.stderr)
        return 4

    if A.busy(acct) and os.path.abspath(pdir) == os.path.abspath(prod):
        print(f"BUSY prod lock for {acct}", file=sys.stderr)
        return 2

    if args.fresh and os.path.isdir(pdir):
        shutil.rmtree(pdir)
    os.makedirs(pdir, mode=0o700, exist_ok=True)
    for lock in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
        lp = os.path.join(pdir, lock)
        if os.path.exists(lp) or os.path.islink(lp):
            try:
                os.unlink(lp)
            except OSError:
                pass

    kw = dict(
        user_data_dir=pdir,
        headless=True,
        locale="zh-CN",
        viewport={"width": 1280, "height": 860},
        args=["--disable-blink-features=AutomationControlled", "--no-first-run", "--no-sandbox",
              "--disable-dev-shm-usage", "--disable-gpu"],
        ignore_default_args=["--enable-automation"],
        timeout=45000,
    )
    if PROXY:
        kw["proxy"] = {"server": PROXY, "bypass": "127.0.0.1,localhost"}
    cp = chrome_path()
    if cp:
        kw["executable_path"] = cp

    status = "injected"
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(**kw)
        # Playwright wants cookie domains without scheme; storage_state already OK
        # Filter expired
        now = time.time()
        clean = []
        for c in cookies:
            exp = c.get("expires")
            if exp is not None and exp != -1 and exp < now:
                continue
            # sameSite None requires secure in chromium
            if c.get("sameSite") == "None" and not c.get("secure"):
                c = dict(c)
                c["sameSite"] = "Lax"
            clean.append(c)
        ctx.add_cookies(clean)
        if args.verify:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.goto(HOME, timeout=45000)
            page.wait_for_timeout(2500)
            has_input = page.locator("#prompt-textarea").count() > 0
            login_btn = page.locator("button[data-testid='login-button'], a[href*='/auth/login']").count() > 0
            status = "ok" if (has_input and not login_btn) else ("anonymous" if has_input else "logged_out")
            print(f"verify status={status} has_input={has_input} login_btn={login_btn} cookies={len(clean)}")
            if status != "ok":
                ctx.close()
                return 5
        ctx.close()
    print(json.dumps({"acct": acct, "profile": pdir, "cookies": len(clean), "status": status}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
