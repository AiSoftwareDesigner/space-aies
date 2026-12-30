#!/usr/bin/env python3
"""One-shot: Codex IdP login in Donut profile, then without restarting browser open chatgpt.com.

Tests whether IdP session can SSO into chatgpt web without the broken password form.
Usage: probe_idp_then_chatgpt.py <slot> <port>
"""
from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

os.environ["DISPLAY"] = os.environ.get("REAUTH_DISPLAY", ":99")
sys.path.insert(0, "/home/ubuntu/ai-group-chat/chatgpt/state")
sys.path.insert(0, "/home/ubuntu/ai-group-chat/chatgpt/bin")
import pyotp
import rotate_one_donut_wayfern as rw
import mfa_rotate_one as mr

URL_RE = re.compile(r"https://auth\.openai\.com/\S+")


def blob(cdp):
    return " | ".join((n or "").lower() for _, n, _ in cdp.ax())


def textbox(hits, *needles):
    for r, n, bid in hits:
        if r.lower() in ("textbox", "searchbox") and bid and any(k in (n or "").lower() for k in needles):
            return bid
    return None


def main():
    slot, port = sys.argv[1], int(sys.argv[2])
    acc = rw.load_rot()["accounts"][slot]
    email, password = acc["email"], acc["old_password"]
    totp = acc["totp_secret"].replace(" ", "").upper()
    home = Path(f"/home/ubuntu/ai-group-chat/chatgpt/accounts/{slot}")
    home.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env["CODEX_HOME"] = str(home)
    env["DISPLAY"] = os.environ.get("REAUTH_DISPLAY", ":99")
    # Don't delete auth.json; still need login URL — temporarily move it
    auth = home / "auth.json"
    bak = home / "auth.json.probe_bak"
    if auth.exists():
        auth.rename(bak)
    login = subprocess.Popen(["/home/ubuntu/.local/bin/codex", "login"], cwd=str(home), env=env,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
    url = ""
    buf = ""
    t0 = time.time()
    while time.time() - t0 < 90 and login.poll() is None:
        line = login.stdout.readline() if login.stdout else ""
        if not line:
            time.sleep(0.2)
            continue
        buf += line
        m = URL_RE.search(line)
        if m:
            url = m.group(0).rstrip(").,]")
            break
    print("URL", bool(url), flush=True)
    if not url:
        print("RESULT fail_no_url")
        login.kill()
        if bak.exists() and not auth.exists():
            bak.rename(auth)
        return 2

    proc = rw.launch(slot, port)
    try:
        for _ in range(50):
            try:
                tabs = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=2))
                if any(t.get("webSocketDebuggerUrl") for t in tabs if t.get("type") == "page"):
                    break
            except Exception:
                pass
            time.sleep(0.3)
        shot = Path(f"/tmp/idp_probe/{slot}")
        shot.mkdir(parents=True, exist_ok=True)
        cdp = rw.Cdp(port, shot)
        cdp.navigate(url, 6)
        did = {"e": 0, "p": 0, "t": 0}
        for i in range(45):
            if (home / "auth.json").exists() and did["t"]:
                print("STEP codex_auth_written", flush=True)
                break
            hits = cdp.ax()
            b = blob(cdp)
            cdp.shot(f"i{i:02d}")
            if "just a moment" in b or "security verification" in b:
                mr.cloudflare(cdp); time.sleep(4); continue
            if "use another account" in b and not did["e"]:
                cdp.click("button", "Use another account"); time.sleep(2); continue
            cbox = textbox(hits, "code", "one-time")
            pbox = textbox(hits, "password")
            ebox = textbox(hits, "email")
            if cbox and did["p"] and not did["t"]:
                cdp.click_bid(cbox); cdp.type_text(pyotp.TOTP(totp).now()); did["t"] += 1
                print("STEP totp", flush=True)
                for lab in ("Continue", "Verify"):
                    if cdp.click("button", lab):
                        break
                time.sleep(5); continue
            if pbox and not did["p"]:
                cdp.click_bid(pbox); cdp.type_text(password); did["p"] += 1
                print("STEP password", flush=True)
                for lab in ("Continue", "Log in"):
                    if cdp.click("button", lab):
                        break
                time.sleep(6); continue
            if ebox and not did["e"]:
                cdp.click_bid(ebox); cdp.type_text(email); did["e"] += 1
                print("STEP email", flush=True)
                cdp.click("button", "Continue"); time.sleep(4); continue
            for lab in ("Continue", "Accept", "Allow"):
                if cdp.click("button", lab):
                    print("STEP btn", lab, flush=True); time.sleep(3); break
            time.sleep(2)

        # SAME browser → chatgpt
        for url2 in ("https://chatgpt.com/", "https://chatgpt.com/settings/security",
                     "https://chatgpt.com/api/auth/signin/openai"):
            cdp.navigate(url2, 8)
            time.sleep(5)
            b = blob(cdp)
            cdp.shot("after_" + url2.rstrip("/").split("/")[-1])
            ok = (("ask chatgpt" in b or "ask anything" in b or "new chat" in b or "security and login" in b
                   or "authenticator app" in b or "upgrade plan" in b)
                  and "log in or sign up" not in b)
            print("PROBE", url2, "ok=", ok, "head=", b[:160], flush=True)
            if ok:
                print("RESULT", slot, "sso_ok", flush=True)
                # keep browser a bit for optional manual inspect
                time.sleep(3)
                return 0
        print("RESULT", slot, "sso_fail", flush=True)
        return 1
    finally:
        try:
            login.kill()
        except Exception:
            pass
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except Exception:
            pass
        if bak.exists():
            if auth.exists():
                bak.unlink(missing_ok=True)
            else:
                bak.rename(auth)


if __name__ == "__main__":
    raise SystemExit(main())
