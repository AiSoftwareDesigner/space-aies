#!/usr/bin/env python3
"""Outlook -> OpenAI native email+password login (no MS OAuth). Diagnostic screenshots."""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(os.environ.get("CHATGPTWEB_ROOT", "/home/ubuntu/ai-group-chat/chatgptweb"))
PROXY = os.environ.get("CHATGPTWEB_PROXY", "http://127.0.0.1:7890")
SHOT_DIR = Path(os.environ.get("SHOT_DIR", "/tmp/ms_login_shots"))


def log(msg: str) -> None:
    print(msg, flush=True)


def shot(page, tag: str) -> None:
    SHOT_DIR.mkdir(parents=True, exist_ok=True)
    p = SHOT_DIR / f"{tag}_{int(time.time())}.png"
    try:
        page.screenshot(path=str(p))
        log(f"[shot] {p}")
    except Exception as e:
        log(f"[shot] fail {tag}: {e}")


def main() -> int:
    acct = sys.argv[1] if len(sys.argv) > 1 else "acct14"
    email = sys.argv[2]
    password = sys.argv[3] if len(sys.argv) > 3 else ""
    from playwright.sync_api import sync_playwright

    prof = ROOT / "profiles" / acct
    prof.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env.setdefault("DISPLAY", ":0")
    log(f"[{acct}] native OpenAI email login for {email}")

    with sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(
            user_data_dir=str(prof),
            headless=False,
            channel="chrome",
            env=env,
            proxy={"server": PROXY, "bypass": "127.0.0.1,localhost"},
            locale="en-US",
            viewport={"width": 1280, "height": 860},
            args=[
                "--disable-blink-features=AutomationControlled",
                "--no-sandbox",
                "--no-first-run",
                "--disable-dev-shm-usage",
                "--disable-gpu",
            ],
            ignore_default_args=["--enable-automation"],
        )
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.add_init_script("Object.defineProperty(navigator,'webdriver',{get:()=>undefined});")
        graft = Path(os.environ.get("GRAFT_CF_JSON", "/tmp/cf_graft_cookies.json"))
        if graft.exists():
            try:
                ctx.add_cookies(json.loads(graft.read_text()))
                log(f"[{acct}] grafted CF cookies")
            except Exception as e:
                log(f"[{acct}] graft skip: {e}")
        try:
            # Step 1: reach welcome-back email page
            for url in ("https://auth.openai.com/log-in", "https://chatgpt.com/auth/login"):
                try:
                    page.goto(url, timeout=45000, wait_until="domcontentloaded")
                    page.wait_for_timeout(2500)
                    log(f"[{acct}] goto {url} -> {page.url}")
                    if page.locator("input[type=email]:visible").count() or page.locator("text=Welcome back").count():
                        break
                    # session-ended -> click 登录/Log in
                    page.evaluate(
                        """() => { const b=[...document.querySelectorAll('button,a')]
                        .find(e => ['登录','Log in','Log In'].includes((e.innerText||'').trim())); if(b) b.click(); }"""
                    )
                    page.wait_for_timeout(3000)
                    log(f"[{acct}] after 登录 click -> {page.url}")
                except Exception as e:
                    log(f"[{acct}] goto warn {url}: {type(e).__name__}")

            shot(page, "01_entry")

            # Step 2: fill email (visible only) and click Continue
            # login_with bounce: wait up to 60s for Welcome back email field (CF sometimes needs 2-3 reloads)
            for _ in range(12):
                if page.locator("input[type=email]:visible").count():
                    break
                if page.locator("text=Welcome back").count():
                    page.wait_for_timeout(2000)
                    break
                page.wait_for_timeout(5000)
            em = page.locator("input[type=email]:visible, input[name=email]:visible")
            if not em.count():
                log(f"[{acct}] no visible email input; url={page.url}")
                shot(page, "02_no_email")
                return 2
            em.first.click()
            em.first.fill(email)
            page.wait_for_timeout(800)
            shot(page, "03_email_filled")
            clicked = False
            for sel in [
                "button:has-text('Continue')",
                "button:has-text('继续')",
                "button[type=submit]",
            ]:
                b = page.locator(sel)
                if b.count():
                    try:
                        t = (b.first.inner_text(timeout=800) or "").strip()
                    except Exception:
                        t = ""
                    if "Google" in t or "Microsoft" in t or "Apple" in t:
                        continue
                    b.first.click()
                    log(f"[{acct}] clicked {sel} text={t!r}")
                    clicked = True
                    break
            if not clicked:
                page.keyboard.press("Enter")
                log(f"[{acct}] pressed Enter")

            # Step 3: wait for password page
            t0 = time.time()
            saw_pw = False
            while time.time() - t0 < 90:
                try:
                    if page.locator("input[type=password]:visible").count():
                        saw_pw = True
                        log(f"[{acct}] password page at {page.url}")
                        break
                except Exception:
                    pass
                page.wait_for_timeout(1500)
            shot(page, "04_after_email")
            if not saw_pw:
                log(f"[{acct}] no password field; url={page.url} body_head={page.content()[:200]!r}")
                return 3
            if not password:
                log(f"[{acct}] password not provided; stopping at password page")
                return 4
            pw = page.locator("input[type=password]:visible").first
            pw.click()
            pw.fill(password)
            page.wait_for_timeout(600)
            for sel in ["button:has-text('Continue')", "button:has-text('继续')", "button[type=submit]"]:
                b = page.locator(sel)
                if b.count():
                    b.first.click()
                    log(f"[{acct}] submitted password via {sel}")
                    break
            t0 = time.time()
            while time.time() - t0 < 120:
                u = page.url or ""
                if "chatgpt.com" in u and "/auth/" not in u:
                    log(f"[{acct}] BACK AT {u}")
                    shot(page, "05_back_chatgpt")
                    me = page.evaluate(
                        """async () => { try { const r=await fetch('/backend-api/me'); return r.ok?await r.json():null; } catch(e){ return null; } }"""
                    )
                    log(f"[{acct}] me={json.dumps(me, ensure_ascii=False)[:200] if me else None}")
                    if me and (me.get("email") or "").strip():
                        log(f"[{acct}] SUCCESS email={me['email']}")
                        return 0
                if page.locator("input[name=totp], input[autocomplete=one-time-code]").count():
                    log(f"[{acct}] OTP required url={u}")
                    shot(page, "06_otp")
                    return 5
                page.wait_for_timeout(2000)
            log(f"[{acct}] timeout url={page.url}")
            shot(page, "07_timeout")
            return 1
        finally:
            try:
                ctx.close()
            except Exception:
                pass


if __name__ == "__main__":
    sys.exit(main())
