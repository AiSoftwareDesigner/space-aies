#!/usr/bin/env python3
"""Probe: stay on chatgpt.com/auth/login_with and try clicking Continue to sign in."""
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(os.environ.get("CHATGPTWEB_ROOT", "/home/ubuntu/ai-group-chat/chatgptweb"))
PROXY = "http://127.0.0.1:7890"
SHOTS = Path("/tmp/ms_login_shots")


def snap(page, tag):
    SHOTS.mkdir(parents=True, exist_ok=True)
    d = {"tag": tag, "t": round(time.time()), "url": page.url}
    try:
        d["body"] = (page.inner_text("body") or "")[:200].replace("\n", " | ")
    except Exception:
        d["body"] = "?"
    try:
        d["inputs"] = page.evaluate(
            "() => [...document.querySelectorAll('input')].map(i => i.type+':'+(i.name||''))"
        )
    except Exception:
        pass
    p = SHOTS / f"p2_{tag}.png"
    try:
        page.screenshot(path=str(p))
    except Exception:
        pass
    print(json.dumps(d, ensure_ascii=False), flush=True)


def main():
    from playwright.sync_api import sync_playwright

    acct = sys.argv[1] if len(sys.argv) > 1 else "_probe2"
    prof = ROOT / "profiles" / acct
    prof.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env.setdefault("DISPLAY", ":0")
    with sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(
            user_data_dir=str(prof), headless=False, channel="chrome", env=env,
            proxy={"server": PROXY, "bypass": "127.0.0.1,localhost"},
            locale="en-US", viewport={"width": 1280, "height": 860},
            args=["--disable-blink-features=AutomationControlled", "--no-sandbox", "--disable-dev-shm-usage"],
            ignore_default_args=["--enable-automation"],
        )
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        g = Path("/tmp/cf_graft_cookies.json")
        if g.exists():
            ctx.add_cookies(json.loads(g.read_text()))
        net = []
        page.on("response", lambda r: net.append(f"{r.status} {r.url[:90]}") if r.status >= 400 else None)
        try:
            page.goto("https://chatgpt.com/auth/login_with?callback_path=/", timeout=60000, wait_until="domcontentloaded")
            page.wait_for_timeout(5000)
            snap(page, "t0")
            # click Continue to sign in if present
            try:
                link = page.get_by_text("Continue to sign in", exact=False)
                if link.count():
                    link.first.click()
                    print("[click] Continue to sign in", flush=True)
            except Exception as e:
                print(f"[click] warn {e}", flush=True)
            for i in range(6):
                page.wait_for_timeout(15000)
                snap(page, f"t{(i + 1) * 15}s")
            print("NETERR", json.dumps(net[:15]), flush=True)
        finally:
            ctx.close()


if __name__ == "__main__":
    main()
