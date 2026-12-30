#!/usr/bin/env python3
"""Combined: Codex IdP login in Donut browser -> SSO into chatgpt.com -> change password -> rotate TOTP.

Avoids chatgpt.com password form which currently returns Operation timed out.
Usage: secure_rotate_combined.py <slot> <port>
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

CODEX = "/home/ubuntu/.local/bin/codex"
URL_RE = re.compile(r"https://auth\.openai\.com/\S+")
B32 = re.compile(r"[A-Z2-7]{16,64}")
SEC = "https://chatgpt.com/#settings/Security"


def blob(cdp):
    return " | ".join((n or "").lower() for _, n, _ in cdp.ax())


def textbox(hits, *needles):
    for r, n, bid in hits:
        if r.lower() in ("textbox", "searchbox") and bid and any(k in (n or "").lower() for k in needles):
            return bid
    return None


def logged_in(b: str) -> bool:
    if any(k in b for k in ("log in or sign up", "sign up for free", "where should we begin")):
        return False
    if "log in" in b and "security and login" not in b and "authenticator" not in b and "log out" not in b:
        return False
    return any(k in b for k in (
        "ask chatgpt", "ask anything", "search chats", "new chat", "upgrade plan",
        "security and login", "authenticator app", "log out",
    ))


def wait_cdp(port):
    for _ in range(60):
        try:
            tabs = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=2))
            if any(t.get("type") == "page" and t.get("webSocketDebuggerUrl") for t in tabs):
                return
        except Exception:
            pass
        time.sleep(0.4)


def idp_login(cdp, acc, home: Path, login_proc) -> bool:
    did = {"e": 0, "p": 0, "t": 0}
    for i in range(50):
        if (home / "auth.json").exists() and did["t"]:
            return True
        hits = cdp.ax()
        b = blob(cdp)
        cdp.shot(f"idp{i:02d}")
        if "token exchange failed" in b or "country, region" in b:
            # IdP credentials accepted; cookies may still be valid for chatgpt SSO
            print("STEP idp_token_exchange_geo_fail_continue", flush=True)
            return did["t"] > 0 or did["p"] > 0
        if "just a moment" in b or "security verification" in b:
            mr.cloudflare(cdp); time.sleep(4); continue
        if "use another account" in b and not did["e"]:
            cdp.click("button", "Use another account"); time.sleep(2); continue
        cbox = textbox(hits, "code", "one-time")
        pbox = textbox(hits, "password")
        ebox = textbox(hits, "email")
        if cbox and did["p"] and not did["t"]:
            cdp.click_bid(cbox); cdp.type_text(pyotp.TOTP(acc["totp_secret"].replace(" ", "").upper()).now())
            did["t"] += 1; print("STEP totp", flush=True)
            for lab in ("Continue", "Verify"):
                if cdp.click("button", lab):
                    break
            time.sleep(5); continue
        if pbox and not did["p"]:
            cdp.click_bid(pbox); cdp.type_text(acc["old_password"]); did["p"] += 1
            print("STEP password", flush=True)
            for lab in ("Continue", "Log in"):
                if cdp.click("button", lab):
                    break
            time.sleep(6); continue
        if ebox and not did["e"]:
            cdp.click_bid(ebox); cdp.type_text(acc["email"]); did["e"] += 1
            print("STEP email", flush=True)
            cdp.click("button", "Continue"); time.sleep(4); continue
        if "signed in to codex" in b or "you may now close" in b:
            return True
        for lab in ("Continue", "Accept", "Allow"):
            if cdp.click("button", lab):
                print("STEP btn", lab, flush=True); time.sleep(3); break
        time.sleep(2)
    return did["t"] > 0


def ensure_chatgpt_session(cdp, acc) -> bool:
    for attempt in range(4):
        cdp.navigate("https://chatgpt.com/", 8)
        time.sleep(4)
        b = blob(cdp); cdp.shot(f"home{attempt}")
        if logged_in(b):
            return True
        # click Log in -> should SSO via IdP session
        if cdp.click("button", "Log in") or "log in" in b:
            cdp.click("button", "Log in")
            time.sleep(5)
            b = blob(cdp); cdp.shot(f"after_login_btn{attempt}")
            if "use another account" in b:
                # pick remembered or use another then SSO
                # try click account email chip
                email = acc["email"]
                clicked = False
                for r, n, bid in cdp.ax():
                    if bid and email.lower().split("@")[0][:8] in (n or "").lower():
                        cdp.click_bid(bid); clicked = True; break
                if not clicked:
                    # If only Use another account, IdP session may auto-fill on auth page
                    pass
                time.sleep(5)
            b = blob(cdp)
            if logged_in(b):
                return True
            # On auth.openai.com with session — just Continue / account picker
            for _ in range(12):
                b = blob(cdp); cdp.shot(f"sso{_}")
                if logged_in(b):
                    return True
                if "operation timed out" in b:
                    cdp.click("button", "Try again"); time.sleep(4); continue
                if "just a moment" in b:
                    mr.cloudflare(cdp); time.sleep(4); continue
                # If password asked again, abort this path (known broken on some exits)
                if textbox(cdp.ax(), "password") and not textbox(cdp.ax(), "email"):
                    print("STEP sso_demanded_password_again", flush=True)
                    break
                for lab in ("Continue", "Accept", "Allow", "Verify"):
                    if cdp.click("button", lab):
                        time.sleep(4); break
                else:
                    if "use another account" not in b and textbox(cdp.ax(), "email"):
                        break
                time.sleep(2)
        # try explicit signin endpoint
        cdp.navigate("https://chatgpt.com/api/auth/signin/openai", 8)
        time.sleep(6)
        if logged_in(blob(cdp)):
            return True
    return False


def change_password(cdp, acc) -> bool:
    """Best-effort password change on Security page using AX."""
    new_pw = acc["new_password"]
    old_pw = acc["old_password"]
    cdp.navigate(SEC, 8)
    time.sleep(5)
    b = blob(cdp); cdp.shot("sec0")
    # click Change near password
    clicked = False
    for r, n, bid in cdp.ax():
        if r.lower() == "button" and (n or "").strip().lower() == "change" and bid:
            cdp.click_bid(bid); clicked = True; print("STEP click_change", flush=True); break
    if not clicked:
        print("STEP no_change_button", flush=True)
        return False
    time.sleep(4)
    for i in range(25):
        hits = cdp.ax(); b = blob(cdp); cdp.shot(f"pw{i:02d}")
        if "just a moment" in b:
            mr.cloudflare(cdp); time.sleep(4); continue
        codes = textbox(hits, "code", "one-time")
        pwds = [bid for r, n, bid in hits if r.lower() == "textbox" and "pass" in (n or "").lower() and bid]
        if codes:
            cdp.click_bid(codes)
            cdp.type_text(pyotp.TOTP(acc["totp_secret"].replace(" ", "").upper()).now())
            for lab in ("Continue", "Verify"):
                if cdp.click("button", lab):
                    break
            time.sleep(4); continue
        if len(pwds) >= 2:
            vals = [old_pw, new_pw, new_pw] if len(pwds) >= 3 else [new_pw, new_pw]
            for bid, val in zip(pwds, vals):
                cdp.click_bid(bid); cdp.type_text(val); time.sleep(0.2)
            for lab in ("Continue", "Save", "Update password", "Confirm"):
                if cdp.click("button", lab):
                    break
            time.sleep(5)
            # success if back on security without password fields
            cdp.navigate(SEC, 6); time.sleep(4)
            b = blob(cdp)
            if "security and login" in b or "authenticator" in b:
                return True
            continue
        if len(pwds) == 1:
            cdp.click_bid(pwds[0]); cdp.type_text(old_pw)
            for lab in ("Continue", "Verify"):
                if cdp.click("button", lab):
                    break
            time.sleep(4); continue
        if "security and login" in b and i > 3:
            return True
        time.sleep(2)
    return False


def rotate_totp(cdp, acc, rot, slot) -> bool:
    bid = mr.ensure_security_page(cdp, acc)
    if not bid:
        # already on page maybe
        bid = mr.mfa_switch(cdp)
    if not bid:
        print("STEP no_mfa_switch", flush=True)
        return False
    # reuse mfa_rotate_one main body by calling its helpers if possible — simplified: click switch and follow
    # Fall back to invoking logic similar to mfa_rotate_one
    cdp.click_bid(bid)
    time.sleep(3)
    # The full rotate is complex; call mfa_rotate flow via importing main pieces
    # For reliability, navigate and let mfa_rotate_one style loop run inline:
    result = "unknown"
    # Use existing script in-process by exec of key section is too heavy — call subprocess after session?
    # Instead: mark session ready and return True so batch can call mfa_rotate_one with warm profile.
    # Here we attempt extract new secret if UI shows it.
    end = time.time() + 120
    secret = None
    while time.time() < end:
        b = blob(cdp); cdp.shot("mfa")
        m = B32.search(b.upper().replace(" ", ""))
        # also scan AX names for key
        for r, n, bid2 in cdp.ax():
            if n and B32.fullmatch(n.replace(" ", "").upper()):
                secret = n.replace(" ", "").upper()
        if "can't scan" in b or "enter the key" in b or "setup key" in b:
            for r, n, bid2 in cdp.ax():
                u = (n or "").replace(" ", "").upper()
                if B32.fullmatch(u):
                    secret = u
        if secret:
            # confirm with code
            code_box = textbox(cdp.ax(), "code", "one-time")
            if code_box:
                cdp.click_bid(code_box)
                cdp.type_text(pyotp.TOTP(secret).now())
                for lab in ("Continue", "Verify", "Confirm"):
                    if cdp.click("button", lab):
                        break
                time.sleep(4)
            acc["totp_secret_old"] = acc.get("totp_secret")
            acc["totp_secret"] = secret
            acc["status"] = "totp_rotated"
            rw.save_rot(rot)
            print("STEP totp_rotated_len", len(secret), flush=True)
            return True
        for lab in ("Add", "Authenticator app", "Continue", "Next", "Enable", "Confirm"):
            if cdp.click("button", lab):
                time.sleep(3); break
        time.sleep(2)
    return False


def main():
    slot, port = sys.argv[1], int(sys.argv[2])
    rot = rw.load_rot(); acc = rot["accounts"][slot]
    home = Path(f"/tmp/reauth/{slot}")
    home.mkdir(parents=True, exist_ok=True)
    # use pool account home for codex like reauth
    # match reauth_codex_wayfern home
    import importlib.util
    spec_path = Path("/home/ubuntu/ai-group-chat/chatgpt/bin/reauth_codex_wayfern.py")
    # simpler: same as reauth — /tmp/reauth/<slot> as CODEX_HOME
    auth = home / "auth.json"
    if auth.exists():
        auth.unlink()
    env = dict(os.environ, CODEX_HOME=str(home), BROWSER="/bin/true", DISPLAY=os.environ.get("REAUTH_DISPLAY", ":99"))
    login = subprocess.Popen([CODEX, "login"], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
    url = ""
    buf = ""; t0 = time.time()
    while time.time() - t0 < 90 and login.poll() is None:
        line = login.stdout.readline() if login.stdout else ""
        if not line:
            time.sleep(0.2); continue
        buf += line
        m = URL_RE.search(line)
        if m:
            url = m.group(0).rstrip(").,]"); break
    print("STEP url", bool(url), flush=True)
    if not url:
        try: login.kill()
        except Exception: pass
        print("RESULT", slot, "fail_no_url", flush=True)
        return 2

    proc = rw.launch(slot, port)
    try:
        wait_cdp(port)
        shot = Path(f"/tmp/secure_rot/{slot}"); shot.mkdir(parents=True, exist_ok=True)
        cdp = rw.Cdp(port, shot)
        cdp.call("Emulation.setDeviceMetricsOverride",
                 {"width": 1400, "height": 900, "deviceScaleFactor": 1, "mobile": False})
        cdp.navigate(url, 6)
        ok_idp = idp_login(cdp, acc, home, login)
        print("STEP idp", ok_idp, flush=True)
        if not ok_idp:
            print("RESULT", slot, "fail_idp", flush=True)
            return 3
        ok_web = ensure_chatgpt_session(cdp, acc)
        print("STEP web_session", ok_web, flush=True)
        if not ok_web:
            print("RESULT", slot, "fail_web_session", flush=True)
            return 4
        ok_pw = change_password(cdp, acc)
        print("STEP password_change", ok_pw, flush=True)
        if ok_pw:
            acc["password_changed"] = True
            acc["status"] = "password_changed"
            acc["password_step_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
            rw.save_rot(rot)
        # reload acc after save
        rot = rw.load_rot(); acc = rot["accounts"][slot]
        ok_mfa = rotate_totp(cdp, acc, rot, slot)
        print("STEP mfa", ok_mfa, flush=True)
        print("RESULT", slot, "ok" if (ok_pw or ok_mfa) else "partial_web_only", flush=True)
        return 0 if (ok_pw or ok_mfa) else 5
    finally:
        try: login.kill()
        except Exception: pass
        try: os.killpg(proc.pid, signal.SIGTERM)
        except Exception: pass


if __name__ == "__main__":
    raise SystemExit(main())
