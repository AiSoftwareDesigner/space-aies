#!/usr/bin/env python3
"""Outlook slot via Microsoft OAuth (Continue with Microsoft) on a clean profile."""
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(os.environ.get("CHATGPTWEB_ROOT", "/home/ubuntu/ai-group-chat/chatgptweb"))
PROXY = "http://127.0.0.1:7890"
SHOTS = Path("/tmp/ms_login_shots")


def log(m):
    print(m, flush=True)


def shot(page, tag):
    SHOTS.mkdir(parents=True, exist_ok=True)
    p = SHOTS / f"mo_{tag}_{int(time.time())}.png"
    try:
        page.screenshot(path=str(p))
        log(f"[shot] {p}")
    except Exception:
        pass


def txt(page):
    try:
        return (page.inner_text("body") or "").replace("\n", " | ")[:260]
    except Exception:
        return "?"


def vis(page, sel):
    try:
        return page.locator(f"{sel}:visible").count() > 0
    except Exception:
        return False


def main():
    acct = sys.argv[1]
    email = sys.argv[2]
    password = sys.argv[3]
    from playwright.sync_api import sync_playwright

    prof = ROOT / "profiles" / acct
    prof.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env.setdefault("DISPLAY", ":0")
    with sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(
            user_data_dir=str(prof), headless=False, channel="chrome", env=env,
            proxy={"server": PROXY, "bypass": "127.0.0.1,localhost"},
            locale="en-US", viewport={"width": 1280, "height": 900},
            args=["--disable-blink-features=AutomationControlled", "--no-sandbox",
                  "--disable-dev-shm-usage", "--disable-gpu", "--no-first-run"],
            ignore_default_args=["--enable-automation"],
        )
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.add_init_script("Object.defineProperty(navigator,'webdriver',{get:()=>undefined});")
        try:
            page.goto("https://auth.openai.com/log-in", timeout=45000, wait_until="domcontentloaded")
            page.wait_for_timeout(5000)
            log(f"[{acct}] at {page.url} :: {txt(page)[:120]}")

            # Loop until provider chooser (Welcome back) is on screen.
            for attempt in range(8):
                if vis(page, "button:has-text('Microsoft')"):
                    log(f"[{acct}] provider chooser ready (attempt {attempt})")
                    break
                body = txt(page).lower()
                if "session has ended" in body or "会话已结束" in body:
                    try:
                        page.evaluate(
                            """() => { const b=[...document.querySelectorAll('button,a')]
                            .find(e => ['登录','Log in','Log In'].includes((e.innerText||'').trim())); if(b) b.click(); }"""
                        )
                        log(f"[{acct}] clicked Log in (attempt {attempt})")
                    except Exception as e:
                        log(f"[{acct}] login click warn {e}")
                page.wait_for_timeout(4000)
            shot(page, "welcome")

            # click Continue with Microsoft
            clicked = False
            for sel in [
                "button:has-text('Continue with Microsoft')",
                "button:has-text('使用 Microsoft 账户继续')",
                "button:has-text('Microsoft')",
            ]:
                loc = page.locator(sel)
                if loc.count() and loc.first.is_visible():
                    loc.first.click()
                    clicked = True
                    log(f"[{acct}] clicked {sel}")
                    break
            if not clicked:
                log(f"[{acct}] no Microsoft button; body={txt(page)[:200]!r}")
                shot(page, "no_ms_button")
                return 2

            # handle login.live.com email then password
            t0 = time.time()
            step = "email"
            while time.time() - t0 < 260:
                page.wait_for_timeout(2500)
                u = page.url or ""
                if "login.live.com" in u or "login.microsoftonline.com" in u:
                    if step == "email" and (vis(page, "input[name=loginfmt]") or vis(page, "input[type=email]")):
                        el = page.locator("input[name=loginfmt]:visible, input[type=email]:visible").first
                        el.click()
                        el.fill(email)
                        page.wait_for_timeout(500)
                        for s in ["#idSIButton9", "input[type=submit]", "button:has-text('Next')",
                                  "button:has-text('下一步')"]:
                            b = page.locator(s)
                            if b.count() and b.first.is_visible():
                                b.first.click()
                                log(f"[{acct}] MS email submitted via {s}")
                                step = "password"
                                break
                        shot(page, "ms_email")
                        continue
                    if step in ("email", "password") and vis(page, "input[name=passwd]"):
                        el = page.locator("input[name=passwd]:visible").first
                        el.click()
                        el.fill(password)
                        page.wait_for_timeout(500)
                        for s in ["#idSIButton9", "input[type=submit]", "button:has-text('Sign in')",
                                  "button:has-text('登录')"]:
                            b = page.locator(s)
                            if b.count() and b.first.is_visible():
                                b.first.click()
                                log(f"[{acct}] MS password submitted via {s}")
                                step = "kmsi"
                                break
                        shot(page, "ms_password")
                        continue
                    if vis(page, "text=Stay signed in") or vis(page, "#idSIButton9"):
                        b = page.locator("#idSIButton9")
                        if b.count() and b.first.is_visible():
                            b.first.click()
                            log(f"[{acct}] KMSI clicked Yes")
                            shot(page, "kmsi")
                            continue
                if "chatgpt.com" in u and "/auth/" not in u:
                    me = page.evaluate(
                        """async () => { try { const r=await fetch('/backend-api/me'); return r.ok?await r.json():null; } catch(e){ return null; } }"""
                    )
                    if me and (me.get("email") or "").strip():
                        log(f"[{acct}] SUCCESS {me['email']}")
                        shot(page, "success")
                        return 0
                if "about-you" in u:
                    log(f"[{acct}] ABOUT_YOU url={u}")
                    shot(page, "about_you")
                    return 7
                if vis(page, "input[name=totp], input[autocomplete=one-time-code]"):
                    log(f"[{acct}] OTP_REQUIRED url={u}")
                    shot(page, "otp")
                    return 5
                if "session has ended" in txt(page):
                    log(f"[{acct}] session_ended url={u}")
                    shot(page, "session_ended")
            log(f"[{acct}] timeout url={page.url} :: {txt(page)[:200]!r}")
            shot(page, "timeout")
            return 1
        finally:
            try:
                ctx.close()
            except Exception:
                pass


if __name__ == "__main__":
    sys.exit(main())
