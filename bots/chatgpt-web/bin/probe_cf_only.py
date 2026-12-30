#!/usr/bin/env python3
"""Minimal CF-only graft then login_with, to test whether oai-* graft cookies break sign-in."""
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(os.environ.get("CHATGPTWEB_ROOT", "/home/ubuntu/ai-group-chat/chatgptweb"))
PROXY = "http://127.0.0.1:7890"
SHOTS = Path("/tmp/ms_login_shots")
CF_ONLY = {"cf_clearance", "__cf_bm", "__cflb", "_cfuvid"}


def snap(page, tag):
    SHOTS.mkdir(parents=True, exist_ok=True)
    d = {"tag": tag, "url": page.url}
    try:
        d["body"] = (page.inner_text("body") or "")[:180].replace("\n", " | ")
    except Exception:
        d["body"] = "?"
    d["inputs"] = page.evaluate(
        "() => [...document.querySelectorAll('input')].map(i => i.type+':'+(i.name||'')).slice(0,8)"
    )
    try:
        page.screenshot(path=str(SHOTS / f"min_{tag}.png"))
    except Exception:
        pass
    print(json.dumps(d, ensure_ascii=False), flush=True)


def main():
    from playwright.sync_api import sync_playwright

    acct = sys.argv[1] if len(sys.argv) > 1 else "_min"
    prof = ROOT / "profiles" / acct
    prof.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env.setdefault("DISPLAY", ":0")
    src = json.loads(Path("/tmp/cf_graft_cookies.json").read_text())
    cf = [c for c in src if c.get("name") in CF_ONLY]
    print(f"cf-only cookies={[c['name'] for c in cf]}", flush=True)
    with sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(
            user_data_dir=str(prof), headless=False, channel="chrome", env=env,
            proxy={"server": PROXY, "bypass": "127.0.0.1,localhost"},
            locale="en-US", viewport={"width": 1280, "height": 860},
            args=["--disable-blink-features=AutomationControlled", "--no-sandbox", "--disable-dev-shm-usage"],
            ignore_default_args=["--enable-automation"],
        )
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        if cf:
            ctx.add_cookies(cf)
        try:
            page.goto("https://auth.openai.com/log-in", timeout=45000, wait_until="domcontentloaded")
            page.wait_for_timeout(4000)
            snap(page, "1_auth")
            page.evaluate(
                """() => { const b=[...document.querySelectorAll('button,a')]
                .find(e => ['登录','Log in','Log In'].includes((e.innerText||'').trim())); if(b) b.click(); }"""
            )
            for i in range(5):
                page.wait_for_timeout(8000)
                snap(page, f"2_{i}")
                body = ""
                try:
                    body = page.inner_text("body") or ""
                except Exception:
                    pass
                if "couldn" in body or "sign you in" in body:
                    print("[stop] sign-in failure text", flush=True)
                    break
                if page.locator("input[type=email]:visible").count():
                    print("[ok] email field appeared", flush=True)
                    break
        finally:
            ctx.close()


if __name__ == "__main__":
    main()
