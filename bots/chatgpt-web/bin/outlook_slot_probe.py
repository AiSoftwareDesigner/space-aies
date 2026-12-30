#!/usr/bin/env python3
"""Outlook slot provisioning: detect whether OpenAI account exists, else sign up."""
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
    p = SHOTS / f"p_{tag}_{int(time.time())}.png"
    try:
        page.screenshot(path=str(p))
        log(f"[shot] {p}")
    except Exception as e:
        log(f"[shot] {e}")


def body(page):
    try:
        return (page.inner_text("body") or "").replace("\n", " | ")[:300]
    except Exception:
        return "?"


def goto_welcome(page, acct, tries=6):
    """Reach the 'Welcome back' email page (login_with bounce needs 2-3 reloads)."""
    for i in range(tries):
        try:
            page.goto("https://auth.openai.com/log-in", timeout=45000, wait_until="domcontentloaded")
        except Exception as e:
            log(f"[{acct}] goto warn {type(e).__name__}")
            continue
        page.wait_for_timeout(3500)
        try:
            if page.locator("input[type=email]:visible").count():
                log(f"[{acct}] welcome page on try {i}")
                return True
        except Exception:
            continue
        # click Log in
        try:
            page.evaluate(
                """() => { const b=[...document.querySelectorAll('button,a')]
                .find(e => ['登录','Log in','Log In'].includes((e.innerText||'').trim())); if(b) b.click(); }"""
            )
        except Exception:
            pass
        for _ in range(4):
            page.wait_for_timeout(5000)
            try:
                if page.locator("input[type=email]:visible").count():
                    log(f"[{acct}] welcome page after bounce (try {i})")
                    return True
            except Exception:
                continue
    return False


def main():
    acct = sys.argv[1]
    email = sys.argv[2]
    password = sys.argv[3] if len(sys.argv) > 3 else ""
    from playwright.sync_api import sync_playwright

    prof = ROOT / "profiles" / acct
    prof.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env.setdefault("DISPLAY", ":0")
    with sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(
            user_data_dir=str(prof), headless=False, channel="chrome", env=env,
            proxy={"server": PROXY, "bypass": "127.0.0.1,localhost"},
            locale="en-US", viewport={"width": 1280, "height": 860},
            args=["--disable-blink-features=AutomationControlled", "--no-sandbox",
                  "--disable-dev-shm-usage", "--disable-gpu"],
            ignore_default_args=["--enable-automation"],
        )
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.add_init_script("Object.defineProperty(navigator,'webdriver',{get:()=>undefined});")
        # Graft only if explicitly enabled: clean profiles pass CF natively in ~5s.
        g = Path("/tmp/cf_graft_cookies.json")
        if os.environ.get("ALLOW_GRAFT") == "1" and g.exists():
            ctx.add_cookies(json.loads(g.read_text()))
            log(f"[{acct}] grafted {len(json.loads(g.read_text()))} CF-only cookies")
        try:
            if not goto_welcome(page, acct):
                log(f"[{acct}] cannot reach welcome page")
                shot(page, "no_welcome")
                return 2

            em = page.locator("input[type=email]:visible").first
            em.click()
            em.fill(email)
            page.wait_for_timeout(700)
            shot(page, "email_filled")
            # click the real Continue button (exclude provider buttons)
            clicked = False
            for sel in ["button:has-text('Continue')", "button[type=submit]"]:
                loc = page.locator(sel)
                for i in range(loc.count()):
                    b = loc.nth(i)
                    try:
                        if not b.is_visible():
                            continue
                        t = (b.inner_text(timeout=800) or "").strip()
                    except Exception:
                        continue
                    if any(x in t for x in ("Google", "Apple", "Microsoft", "phone")):
                        continue
                    b.click()
                    log(f"[{acct}] clicked Continue (text={t!r})")
                    clicked = True
                    break
                if clicked:
                    break
            if not clicked:
                page.keyboard.press("Enter")
                log(f"[{acct}] Enter fallback")

            t0 = time.time()
            outcome = None
            while time.time() - t0 < 100:
                page.wait_for_timeout(2500)
                b = body(page)
                try:
                    if page.locator("input[type=password]:visible").count():
                        outcome = "password"
                        break
                except Exception:
                    continue
                if "couldn’t find" in b or "couldn't find" in b or "找不到" in b:
                    outcome = "no_account"
                    break
                if "Welcome back" in b or "欢迎回来" in b:
                    outcome = "still_welcome"
                if "session has ended" in b:
                    outcome = "session_ended"
            log(f"[{acct}] outcome={outcome} url={page.url} body={b[:200]!r}")
            shot(page, f"outcome_{outcome}")

            if outcome == "password" and password:
                pw_el = page.locator("input[type=password]:visible").first
                pw_el.click()
                pw_el.fill(password)
                page.wait_for_timeout(600)
                for sel in ["button:has-text('Continue')", "button:has-text('Log in')", "button[type=submit]"]:
                    c = page.locator(sel)
                    if c.count() and c.first.is_visible():
                        c.first.click()
                        log(f"[{acct}] submitted password")
                        break
                t0 = time.time()
                while time.time() - t0 < 120:
                    u = page.url or ""
                    if "chatgpt.com" in u and "/auth/" not in u:
                        me = page.evaluate(
                            """async () => { try { const r=await fetch('/backend-api/me'); return r.ok?await r.json():null; } catch(e){ return null; } }"""
                        )
                        if me and (me.get("email") or "").strip():
                            log(f"[{acct}] SUCCESS {me['email']}")
                            shot(page, "success")
                            return 0
                    if page.locator("input[name=totp], input[autocomplete=one-time-code]").count():
                        log(f"[{acct}] OTP_REQUIRED url={u}")
                        shot(page, "otp")
                        return 5
                    page.wait_for_timeout(2500)
                log(f"[{acct}] password timeout url={page.url}")
                shot(page, "pw_timeout")
                return 1
            return 3 if outcome == "no_account" else 1
        finally:
            try:
                ctx.close()
            except Exception:
                pass


if __name__ == "__main__":
    sys.exit(main())
