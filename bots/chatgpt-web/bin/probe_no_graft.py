#!/usr/bin/env python3
"""Control test: fresh profile, NO cookie graft, see if CF challenge passes natively."""
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path("/home/ubuntu/ai-group-chat/chatgptweb")
PROXY = "http://127.0.0.1:7890"


def main():
    try:
        from playwright.sync_api import sync_playwright
    except Exception as e:
        print("no playwright", e)
        return 1
    acct = "_nograft"
    tag = f"{acct}{int(time.time())}"
    prof = ROOT / "profiles" / tag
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
        out = {}
        try:
            page.goto("https://auth.openai.com/log-in", timeout=45000, wait_until="domcontentloaded")
            for i in range(6):
                page.wait_for_timeout(5000)
                try:
                    b = (page.inner_text("body") or "").replace("\n", " | ")[:160]
                except Exception:
                    b = "?"
                out[f"t{(i + 1) * 5}s"] = {"url": page.url, "body": b}
                print(json.dumps({f"t{(i + 1) * 5}s": out[f't{(i + 1) * 5}s']}, ensure_ascii=False), flush=True)
                if "Welcome back" in b:
                    break
            page.screenshot(path=f"/tmp/ms_login_shots/nograft_{tag}.png")
        finally:
            ctx.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
