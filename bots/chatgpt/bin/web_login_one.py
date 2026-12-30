#!/usr/bin/env python3
"""chatgpt.com web login for one pool slot through its Donut Wayfern profile (CDP AX + Input).

Usage: web_login_one.py <slot> <port>
Waits for the slow login modal and clicks through Cloudflare; submits email, password and TOTP once each.
Credentials come from the rotation file and are never printed.
"""
from __future__ import annotations

import json
import os
import signal
import sys
import time
import urllib.request
from pathlib import Path

os.environ["DISPLAY"] = os.environ.get("REAUTH_DISPLAY", ":99")
sys.path.insert(0, "/home/ubuntu/ai-group-chat/chatgpt/state")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pyotp  # noqa: E402
import rotate_one_donut_wayfern as rw  # noqa: E402
import mfa_rotate_one as mr  # noqa: E402


def textbox(hits, *needles):
    for r, n, bid in hits:
        if r.lower() in ("textbox", "searchbox") and bid and any(k in (n or "").lower() for k in needles):
            return bid
    return None


def main() -> int:
    slot, port = sys.argv[1], int(sys.argv[2])
    acc = rw.load_rot()["accounts"][slot]
    proc = rw.launch(slot, port)
    result = "unknown"
    try:
        for _ in range(75):
            try:
                tabs = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=2))
                if any(t.get("type") == "page" and t.get("webSocketDebuggerUrl") for t in tabs):
                    break
            except Exception:
                pass
            time.sleep(0.4)
        cdp = rw.Cdp(port, Path(f"/tmp/web_login/{slot}"))
        cdp.call("Emulation.setDeviceMetricsOverride",
                 {"width": 1400, "height": 900, "deviceScaleFactor": 1, "mobile": False})
        cdp.navigate("https://chatgpt.com/", 10)
        did = {"login": 0, "email": 0, "pwd": 0, "totp": 0}
        for i in range(36):
            hits = cdp.ax()
            b = " | ".join((n or "").lower() for _, n, _ in hits)
            cdp.shot(f"w{i:02d}")
            logged_out = "sign up for free" in b or "log in or sign up" in b or "session has expired" in b
            if not logged_out and ("search chats" in b or "new chat" in b) and "log in" not in b:
                result = "ok"
                break
            if "authentication error" in b or "incorrect" in b or (did["totp"] and "couldn" in b):
                result = "auth_error"
                break
            if "phone number" in b or "check your inbox" in b:
                result = "needs_extra_verification"
                break
            if "just a moment" in b or "security verification" in b:
                mr.cloudflare(cdp)
                time.sleep(5)
                continue
            e, p, c = textbox(hits, "email"), textbox(hits, "password"), textbox(hits, "code", "one-time")
            if c and did["pwd"] and not did["totp"]:
                cdp.click_bid(c)
                cdp.type_text(pyotp.TOTP(acc["totp_secret"].replace(" ", "").upper()).now())
                did["totp"] += 1
                print("STEP totp", flush=True)
                for lab in ("Continue", "Verify"):
                    if cdp.click("button", lab):
                        break
            elif p and not did["pwd"]:
                cdp.click_bid(p)
                cdp.type_text(acc.get("new_password") if acc.get("status") == "password_changed" else acc["old_password"])
                did["pwd"] += 1
                print("STEP password", flush=True)
                for lab in ("Continue", "Log in"):
                    if cdp.click("button", lab):
                        break
            elif e and not did["email"]:
                cdp.click_bid(e)
                cdp.type_text(acc["email"])
                did["email"] += 1
                print("STEP email", flush=True)
                cdp.click("button", "Continue")
            elif "log in" in b and did["login"] < 3 and not did["email"]:
                cdp.click("button", "Log in")
                did["login"] += 1
            time.sleep(5)
    finally:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except Exception:
            pass
    print("RESULT", slot, result, flush=True)
    return 0 if result == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
