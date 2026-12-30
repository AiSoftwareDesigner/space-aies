#!/usr/bin/env python3
"""完成 auth.openai.com/about-you（全名 + 生日）并验证登录。"""
import json, sys, time
from pathlib import Path
from playwright.sync_api import sync_playwright

DIR = Path("/home/ubuntu/ai-group-chat/chatgptweb")
acct = sys.argv[1]
FULL_NAME = sys.argv[2] if len(sys.argv) > 2 else "Hai Guoan"
BD = (("06", "15", "1995") if len(sys.argv) < 4 else tuple(sys.argv[3].split("-")))
START = (sys.argv[4] if len(sys.argv) > 4 else
         "https://chatgpt.com/auth/login_with?callback_path=%2F&connection=google-oauth2&screen_hint=login_or_signup")

def is_logged_in(page):
    try:
        me = page.evaluate("""async () => { try { const r=await fetch('/backend-api/me');
            return r.ok?await r.json():null; } catch(e){ return null; } }""")
        return bool(me and me.get("id") and (me.get("email") or "").strip()), (me or {}).get("email")
    except Exception:
        return False, None

with sync_playwright() as pw:
    ctx = pw.chromium.launch_persistent_context(str(DIR/"profiles"/acct), headless=True,
        proxy={"server": "http://127.0.0.1:7890", "bypass": "127.0.0.1,localhost"}, locale="en-US",
        viewport={"width": 1280, "height": 900},
        args=["--disable-blink-features=AutomationControlled", "--no-sandbox",
              "--disable-dev-shm-usage", "--disable-gpu"],
        ignore_default_args=["--enable-automation"])
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    try:
        for i in range(4):
            try:
                page.goto(START, timeout=60000, wait_until="commit"); break
            except Exception as e:
                print("goto retry", str(e)[:60], flush=True); page.wait_for_timeout(3000)
        t0 = time.monotonic()
        while time.monotonic() - t0 < 240:
            page.wait_for_timeout(7000)
            try:
                if page.locator("input[name=name]").count():
                    break
            except Exception:
                pass
        print("url:", page.url[:90], flush=True)
        if not page.locator("input[name=name]").count():
            print("表单不在，可能已完成；检查登录态…", flush=True)
        else:
            page.fill("input[name=name]", FULL_NAME)
            page.wait_for_timeout(800)
            for label, val in (("month", BD[0]), ("day", BD[1]), ("year", BD[2])):
                seg = page.locator(f'[aria-label="{label}, "], [aria-label^="{label}"]').first
                if not seg.count():
                    print("缺字段", label, flush=True); continue
                seg.click()
                page.wait_for_timeout(300)
                page.keyboard.press("Control+A")
                page.keyboard.type(val, delay=90)
                page.wait_for_timeout(300)
                print(f"{label} -> {val}", flush=True)
            page.wait_for_timeout(800)
            bd = page.evaluate("() => (document.querySelector('input[name=birthday]')||{}).value")
            print("birthday 隐藏值:", bd, flush=True)
            # 点 Continue
            clicked = page.evaluate("""() => {
                const n = Array.from(document.querySelectorAll('button')).find(e =>
                    /Continue|继续/i.test(e.innerText||'') && e.getBoundingClientRect().width);
                if (n) { n.click(); return true; } return false; }""")
            print("点击 Continue:", clicked, flush=True)
            page.wait_for_timeout(12000)
        print("after url:", page.url[:100], flush=True)
        for i in range(12):
            ok, me = is_logged_in(page)
            if ok:
                print("SUCCESS 登录成功:", me, flush=True)
                ctx.close(); sys.exit(0)
            page.wait_for_timeout(4000)
        body = page.evaluate("() => (document.body&&document.body.innerText||'').slice(0,300)")
        print("FAILED url:", page.url[:100], "body:", (body or '').replace(chr(10), " | "), flush=True)
        page.screenshot(path=f"/tmp/poolcheck/{acct}_aboutyou_after.png", timeout=20000)
    finally:
        try: ctx.close()
        except Exception: pass
