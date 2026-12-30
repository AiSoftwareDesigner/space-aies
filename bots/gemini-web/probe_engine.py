#!/usr/bin/env python3
"""探针：用 nodriver（nodeweb 同步层）打开某个账号的 Gemini 页面，判断是否可用、是否被风控、当前模型。

用法：
  python3 probe_engine.py acct5            # 默认 Xvfb 真窗口
  PROBE_HEADLESS=1 python3 probe_engine.py acct5
  PROBE_NO_PROXY=1 ...                     # 不走 Clash
"""
import json
import os
import subprocess
import sys
import time

DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, DIR)
import nodeweb  # noqa: E402

acct = sys.argv[1] if len(sys.argv) > 1 else "acct5"
headless = os.environ.get("PROBE_HEADLESS", "0") == "1"
proxy = None if os.environ.get("PROBE_NO_PROXY") == "1" else "http://127.0.0.1:7890"

prof = os.path.join(DIR, "profiles", acct)
xvfb = None
if not headless:
    disp = ":99"
    xvfb = subprocess.Popen(["Xvfb", disp, "-screen", "0", "1366x900x24", "-nolisten", "tcp"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(1.5)
    os.environ["DISPLAY"] = disp

out = {"acct": acct, "headless": headless, "proxy": proxy}
try:
    t0 = time.time()
    ctx = nodeweb.launch(prof, headless=headless, proxy=proxy,
                         extra_args=["--no-sandbox", "--disable-dev-shm-usage", "--profile-directory=Default"])
    out["launch_s"] = round(time.time() - t0, 1)
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    for url in ("https://gemini.google.com/app",):
        t1 = time.time()
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=60000)
        except Exception as e:
            out.setdefault("goto_err", []).append(f"{url}: {type(e).__name__}: {e}")
        time.sleep(6)
        out["url"] = page.url
        out["title"] = page.title()
        out["load_s"] = round(time.time() - t1, 1)
        try:
            out["body"] = page.inner_text("body")[:1500]
        except Exception as e:
            out["body"] = f"ERR {e}"
        try:
            out["has_input"] = page.evaluate(
                "() => !!document.querySelector('rich-textarea [contenteditable=\"true\"], div[contenteditable=\"true\"]')")
        except Exception as e:
            out["has_input"] = f"ERR {e}"
        try:
            page.screenshot(os.path.join(DIR, "state", f"probe-{acct}.png"))
        except Exception:
            pass
    try:
        out["cookies_auth"] = sum(1 for c in ctx.cookies() if c["name"] in
                                  ("__Secure-1PSID", "__Secure-3PSID", "SID", "HSID", "SSID"))
    except Exception as e:
        out["cookies_auth"] = f"ERR {e}"
    ctx.close()
finally:
    if xvfb:
        xvfb.terminate()

out["verdict"] = ("OK" if out.get("has_input") is True and not any(
    k in (out.get("body") or "") for k in ("unusual traffic", "异常流量", "not available", "此浏览器或应用可能不安全"))
    else "BLOCKED")
print(json.dumps(out, ensure_ascii=False, indent=1)[:4000])
