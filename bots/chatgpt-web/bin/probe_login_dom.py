#!/usr/bin/env python3
"""Diagnostic: dump DOM state on auth.openai.com and chatgpt.com/auth/login."""
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(os.environ.get("CHATGPTWEB_ROOT", "/home/ubuntu/ai-group-chat/chatgptweb"))
PROXY = "http://127.0.0.1:7890"
SHOTS = Path("/tmp/ms_login_shots")


def dump(page, tag):
    SHOTS.mkdir(parents=True, exist_ok=True)
    info = {"tag": tag, "url": page.url}
    try:
        info["title"] = (page.title() or "")[:120]
    except Exception:
        info["title"] = "?"
    try:
        info["inputs"] = page.evaluate(
            """() => [...document.querySelectorAll('input')].map(i => ({
                type: i.type, name: i.name, vis: !!(i.offsetParent || i.getClientRects().length),
                ph: i.placeholder || '' }))"""
        )
    except Exception as e:
        info["inputs"] = f"err {e}"
    try:
        info["buttons"] = page.evaluate(
            """() => [...document.querySelectorAll('button,a[role=button]')]
              .map(b => (b.innerText||'').trim()).filter(Boolean).slice(0, 15)"""
        )
    except Exception:
        info["buttons"] = []
    try:
        info["body_head"] = (page.inner_text("body") or "")[:300]
    except Exception:
        info["body_head"] = ""
    p = SHOTS / f"probe_{tag}_{int(time.time())}.png"
    try:
        page.screenshot(path=str(p))
        info["shot"] = str(p)
    except Exception as e:
        info["shot"] = f"fail {e}"
    print(json.dumps(info, ensure_ascii=False), flush=True)


def main():
    from playwright.sync_api import sync_playwright

    acct = sys.argv[1] if len(sys.argv) > 1 else "probe"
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
            viewport={"width": 1280, "height": 860},
            args=["--disable-blink-features=AutomationControlled", "--no-sandbox", "--disable-dev-shm-usage"],
            ignore_default_args=["--enable-automation"],
        )
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.add_init_script("Object.defineProperty(navigator,'webdriver',{get:()=>undefined});")
        g = Path("/tmp/cf_graft_cookies.json")
        if g.exists():
            ctx.add_cookies(json.loads(g.read_text()))
        try:
            page.goto("https://auth.openai.com/log-in", timeout=45000, wait_until="domcontentloaded")
            page.wait_for_timeout(4000)
            dump(page, "a1_loggedin_page")
            # click 登录 / Log in
            page.evaluate(
                """() => { const b=[...document.querySelectorAll('button,a')]
                .find(e => ['登录','Log in','Log In'].includes((e.innerText||'').trim())); if(b) b.click(); }"""
            )
            page.wait_for_timeout(8000)
            dump(page, "a2_after_login_click")
            page.wait_for_timeout(10000)
            dump(page, "a3_after_18s")
        finally:
            ctx.close()


if __name__ == "__main__":
    main()
