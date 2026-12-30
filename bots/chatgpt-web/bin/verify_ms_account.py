#!/usr/bin/env python3
"""Verify an Outlook account itself can sign in at login.live.com (independent of OpenAI)."""
import os
import sys
import time
from pathlib import Path

ROOT = Path(os.environ.get("CHATGPTWEB_ROOT", "/home/ubuntu/ai-group-chat/chatgptweb"))
PROXY = "http://127.0.0.1:7890"
SHOTS = Path("/tmp/ms_login_shots")


def log(m):
    print(m, flush=True)


def txt(page):
    try:
        return (page.inner_text("body") or "").replace("\n", " | ")[:280]
    except Exception:
        return "?"


def vis(page, sel):
    try:
        return page.locator(f"{sel}:visible").count() > 0
    except Exception:
        return False


def main():
    tag = sys.argv[1]
    email = sys.argv[2]
    password = sys.argv[3]
    from playwright.sync_api import sync_playwright

    prof = ROOT / "profiles" / f"_msverify_{int(time.time())}"
    prof.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env.setdefault("DISPLAY", ":0")
    with sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(
            user_data_dir=str(prof), headless=False, channel="chrome", env=env,
            proxy={"server": PROXY, "bypass": "127.0.0.1,localhost"},
            locale="en-US", viewport={"width": 1280, "height": 900},
            args=["--disable-blink-features=AutomationControlled", "--no-sandbox",
                  "--disable-dev-shm-usage", "--disable-gpu"],
            ignore_default_args=["--enable-automation"],
        )
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        try:
            ok=False
            for u in ("https://login.live.com/", "https://account.microsoft.com/", "https://login.microsoftonline.com/"):
                for wu in ("commit", "domcontentloaded"):
                    try:
                        page.goto(u, timeout=40000, wait_until=wu)
                        ok=True
                        log(f"[{tag}] goto {u} ({wu}) -> {page.url}")
                        break
                    except Exception as e:
                        log(f"[{tag}] goto warn {u}/{wu}: {type(e).__name__}")
                if ok: break
            if not ok:
                log(f"[{tag}] cannot open MS login")
                return 9
            page.wait_for_timeout(4000)
            log(f"[{tag}] {page.url} :: {txt(page)[:150]}")
            # fill email
            for sel in ["input[name=loginfmt]", "input[type=email]"]:
                if vis(page, sel):
                    el = page.locator(f"{sel}:visible").first
                    el.click()
                    el.fill(email)
                    for s in ["#idSIButton9", "input[type=submit]"]:
                        b = page.locator(s)
                        if b.count() and b.first.is_visible():
                            b.first.click()
                            break
                    log(f"[{tag}] email submitted")
                    break
            page.wait_for_timeout(6000)
            body = txt(page)
            log(f"[{tag}] after email: {page.url} :: {body[:200]}")
            # login.live.com renders via JS; wait for the password input
            for _ in range(12):
                if vis(page, "input[name=passwd]") or vis(page, "input[type=email]") or vis(page, "input[name=loginfmt]"):
                    break
                page.wait_for_timeout(2500)
            if vis(page, "input[name=passwd]"):
                el = page.locator("input[name=passwd]:visible").first
                el.click()
                el.fill(password)
                for s in ["#idSIButton9", "input[type=submit]"]:
                    b = page.locator(s)
                    if b.count() and b.first.is_visible():
                        b.first.click()
                        break
                log(f"[{tag}] password submitted")
                page.wait_for_timeout(8000)
                body = txt(page)
                log(f"[{tag}] after password: {page.url} :: {body[:220]}")
                low = body.lower()
                if "stay signed in" in low or "account.microsoft" in page.url or "login.live.com/oauth20" in page.url:
                    log(f"[{tag}] MS_LOGIN_OK")
                    return 0
                if "password is incorrect" in low or "incorrect" in low or "错误" in body:
                    log(f"[{tag}] MS_LOGIN_BAD_PASSWORD")
                    return 3
                if "doesn't exist" in low or "not exist" in low or "找不到" in body:
                    log(f"[{tag}] MS_ACCOUNT_NOT_EXIST")
                    return 4
                if "help us protect" in low or "verify" in low:
                    log(f"[{tag}] MS_NEEDS_VERIFICATION")
                    return 5
                return 1
            log(f"[{tag}] no password field")
            return 2
        finally:
            ctx.close()


if __name__ == "__main__":
    sys.exit(main())
