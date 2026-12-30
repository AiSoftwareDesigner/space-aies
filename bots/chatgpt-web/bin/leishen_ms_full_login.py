#!/usr/bin/env python3
"""Leishen: full chatgpt-web account login with MS JS local injection.

Flow: auth.openai.com/log-in -> Continue with Microsoft -> login.live.com
      (JS bundles served from local dir because msauth CDN hangs on this egress)
      -> email/password -> back to chatgpt.com -> verify /backend-api/me
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(os.environ.get("CHATGPTWEB_ROOT", "/home/ubuntu/ai-group-chat/chatgptweb"))
PROXY = os.environ.get("CHATGPTWEB_PROXY", "http://127.0.0.1:7890")
MSJS = Path(os.environ.get("MSJS_DIR", "/home/ubuntu/msjs_plain"))
SHOTS = Path("/tmp/ms_login_shots")


def log(*a):
    print(*a, flush=True)


def shot(page, tag):
    SHOTS.mkdir(parents=True, exist_ok=True)
    p = SHOTS / f"ms_{tag}_{int(time.time())}.png"
    try:
        page.screenshot(path=str(p), timeout=15000)
        log(f"[shot] {p}")
    except Exception:
        pass


def txt(page):
    try:
        return (page.inner_text("body") or "").replace("\n", " | ")[:300]
    except Exception:
        return "?"


def vis(page, sel):
    try:
        return page.locator(f"{sel}:visible").count() > 0
    except Exception:
        return False


def install_ms_js(route, request):
    name = request.url.split("/")[-1].split("?")[0]
    f = MSJS / name
    if f.exists():
        route.fulfill(
            status=200,
            body=f.read_bytes(),
            headers={"Content-Type": "application/x-javascript", "Access-Control-Allow-Origin": "*"},
        )
    else:
        route.continue_()


def main() -> int:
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
            user_data_dir=str(prof),
            headless=False,
            channel="chrome",
            env=env,
            proxy={"server": PROXY, "bypass": "127.0.0.1,localhost"},
            locale="en-US",
            viewport={"width": 1280, "height": 900},
            args=[
                "--disable-blink-features=AutomationControlled",
                "--no-sandbox",
                "--disable-dev-shm-usage",
                "--disable-gpu",
                "--no-first-run",
            ],
            ignore_default_args=["--enable-automation"],
        )
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        ctx.route("**/logincdn.msauth.net/**", install_ms_js)
        ctx.route("**/acctcdn.msauth.net/**", install_ms_js)
        page.add_init_script("Object.defineProperty(navigator,'webdriver',{get:()=>undefined});")
        try:
            page.goto("https://auth.openai.com/log-in", timeout=45000, wait_until="domcontentloaded")
            page.wait_for_timeout(5000)
            log(f"[{acct}] at {page.url} :: {txt(page)[:110]}")

            # reach provider chooser
            for attempt in range(10):
                if vis(page, "button:has-text('Microsoft')"):
                    break
                body = txt(page).lower()
                if "session has ended" in body or "会话已结束" in body:
                    try:
                        page.evaluate(
                            """() => { const b=[...document.querySelectorAll('button,a')]
                            .find(e => ['登录','Log in','Log In'].includes((e.innerText||'').trim())); if(b) b.click(); }"""
                        )
                    except Exception:
                        pass
                page.wait_for_timeout(4000)
            if not vis(page, "button:has-text('Microsoft')"):
                log(f"[{acct}] no provider chooser :: {txt(page)[:200]}")
                shot(page, "no_chooser")
                return 2
            for sel in [
                "button:has-text('Continue with Microsoft')",
                "button:has-text('使用 Microsoft 账户继续')",
                "button:has-text('Microsoft')",
            ]:
                loc = page.locator(sel)
                if loc.count() and loc.first.is_visible():
                    loc.first.click()
                    log(f"[{acct}] clicked {sel}")
                    break

            # Microsoft IdP: email then password
            t0 = time.time()
            step = "email"
            ok_ms = False
            while time.time() - t0 < 300:
                page.wait_for_timeout(2000)
                u = page.url or ""
                body = txt(page)
                low = body.lower()
                if "login.live.com" in u or "login.microsoftonline.com" in u:
                    if step == "email" and (vis(page, "input[name=loginfmt]") or vis(page, "input[type=email]")):
                        el = page.locator("input[name=loginfmt]:visible, input[type=email]:visible").first
                        el.click()
                        el.fill(email)
                        b = page.locator("#idSIButton9")
                        if b.count() and b.first.is_visible():
                            b.first.click()
                        else:
                            page.keyboard.press("Enter")
                        log(f"[{acct}] MS email submitted")
                        step = "password"
                        continue
                    if step in ("email", "password") and vis(page, "input[name=passwd]"):
                        el = page.locator("input[name=passwd]:visible").first
                        el.click()
                        el.fill(password)
                        b = page.locator("#idSIButton9")
                        if b.count() and b.first.is_visible():
                            b.first.click()
                        else:
                            page.keyboard.press("Enter")
                        log(f"[{acct}] MS password submitted")
                        step = "kmsi"
                        continue
                    if "incorrect" in low or "错误" in body:
                        log(f"[{acct}] MS_BAD_PASSWORD :: {body[:150]}")
                        shot(page, "bad_password")
                        return 3
                    if "stay signed in" in low or vis(page, "#idSIButton9"):
                        b = page.locator("#idSIButton9")
                        if b.count() and b.first.is_visible():
                            b.first.click()
                            log(f"[{acct}] KMSI yes")
                            step = "done"
                        continue
                if "chatgpt.com" in u and "/auth/" not in u and "login" not in u:
                    me = page.evaluate(
                        """async () => { try { const r=await fetch('/backend-api/me'); return r.ok?await r.json():null; } catch(e){ return null; } }"""
                    )
                    if me and (me.get("email") or "").strip():
                        log(f"[{acct}] SUCCESS {me['email']}")
                        shot(page, "success")
                        return 0
                    ok_ms = True
                if "about-you" in u:
                    log(f"[{acct}] ABOUT_YOU {u}")
                    shot(page, "about_you")
                    return 7
                if vis(page, "input[name=totp], input[autocomplete=one-time-code]"):
                    log(f"[{acct}] OTP_REQUIRED {u}")
                    shot(page, "otp")
                    return 5
            log(f"[{acct}] TIMEOUT {page.url} :: {txt(page)[:200]} (ms_ok={ok_ms})")
            shot(page, "timeout")
            return 1
        finally:
            try:
                ctx.close()
            except Exception:
                pass


if __name__ == "__main__":
    sys.exit(main())
