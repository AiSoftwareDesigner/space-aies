#!/usr/bin/env python3
"""Outlook -> OpenAI signup probe: create-account path with email+password."""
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
    p = SHOTS / f"su_{tag}_{int(time.time())}.png"
    try:
        page.screenshot(path=str(p))
        log(f"[shot] {p}")
    except Exception:
        pass


def body(page):
    try:
        return (page.inner_text("body") or "").replace("\n", " | ")[:400]
    except Exception:
        return "?"


def visible(page, sel):
    try:
        return page.locator(f"{sel}:visible").count() > 0
    except Exception:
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

        try:
            entry = None
            for u in ("https://auth.openai.com/create-account", "https://chatgpt.com/auth/signup"):
                try:
                    page.goto(u, timeout=45000, wait_until="domcontentloaded")
                except Exception as e:
                    log(f"[{acct}] goto warn {u}: {type(e).__name__}")
                    continue
                for _ in range(8):
                    page.wait_for_timeout(2500)
                    if visible(page, "input[type=email]"):
                        break
                log(f"[{acct}] at {page.url} :: {body(page)[:120]!r}")
                if visible(page, "input[type=email]"):
                    entry = u
                    break
            shot(page, "entry")
            if not entry:
                log(f"[{acct}] no signup email field")
                return 2

            filled = False
            for attempt in range(6):
                try:
                    em = page.locator("input[type=email]:visible, input[name=email]:visible").first
                    em.wait_for(state="visible", timeout=10000)
                    em.click(timeout=8000)
                    em.fill(email, timeout=8000)
                    filled = True
                    break
                except Exception as e:
                    log(f"[{acct}] fill attempt {attempt} warn: {type(e).__name__}")
                    page.wait_for_timeout(3000)
            if not filled:
                log(f"[{acct}] cannot fill signup email url={page.url}")
                shot(page, "fill_fail")
                return 4
            page.wait_for_timeout(800)
            shot(page, "email")
            for sel in ["button:has-text('Continue')", "button:has-text('继续')", "button[type=submit]"]:
                b = page.locator(sel)
                for i in range(b.count()):
                    n = b.nth(i)
                    try:
                        if not n.is_visible():
                            continue
                        t = (n.inner_text(timeout=700) or "").strip()
                    except Exception:
                        continue
                    if any(x in t for x in ("Google", "Apple", "Microsoft", "phone")):
                        continue
                    n.click()
                    log(f"[{acct}] signup Continue clicked ({t!r})")
                    break
                else:
                    continue
                break

            t0 = time.time()
            outcome = None
            while time.time() - t0 < 120:
                page.wait_for_timeout(2500)
                b = body(page)
                if visible(page, "input[type=password]"):
                    outcome = "password"
                    break
                low = b.lower()
                if ("already have an account" not in low) and (
                    "already exists" in low or "already registered" in low or "already in use" in low
                    or "已有账号" in b or "已存在" in b
                ):
                    outcome = "exists"
                    break
                if "session has ended" in b:
                    outcome = "session_ended"
                    break
                if int(time.time() - t0) % 15 < 3:
                    shot(page, "poll")
            log(f"[{acct}] signup outcome={outcome} url={page.url} body={b[:250]!r}")
            shot(page, f"outcome_{outcome}")

            if outcome == "password" and password:
                pw_el = page.locator("input[type=password]:visible").first
                pw_el.click()
                pw_el.fill(password)
                page.wait_for_timeout(500)
                for sel in ["button:has-text('Continue')", "button[type=submit]", "button:has-text('Create')"]:
                    c = page.locator(sel)
                    if c.count() and c.first.is_visible():
                        c.first.click()
                        log(f"[{acct}] submitted signup password")
                        break
                t0 = time.time()
                while time.time() - t0 < 150:
                    u = page.url or ""
                    bb = body(page)
                    if visible(page, "input[name=code]") or "verify your email" in bb.lower() or "check your inbox" in bb.lower():
                        log(f"[{acct}] EMAIL_VERIFY_REQUIRED url={u}")
                        shot(page, "verify_email")
                        return 5
                    if visible(page, "input[name=totp], input[autocomplete=one-time-code]"):
                        log(f"[{acct}] OTP_REQUIRED url={u}")
                        shot(page, "otp")
                        return 6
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
                    page.wait_for_timeout(3000)
                log(f"[{acct}] signup pw timeout url={page.url} body={body(page)[:200]!r}")
                shot(page, "pw_timeout")
                return 1
            return 3 if outcome == "exists" else 1
        finally:
            try:
                ctx.close()
            except Exception:
                pass


if __name__ == "__main__":
    sys.exit(main())
