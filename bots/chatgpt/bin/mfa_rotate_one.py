#!/usr/bin/env python3
"""Rotate the authenticator (TOTP) secret of one ChatGPT account through its Donut profile.

Usage: mfa_rotate_one.py <slot> <port>
Reads email / password / current TOTP secret from the rotation file, removes the old authenticator,
enrolls a new one and stores the new secret there (old kept as totp_secret_old). Prints no secrets.
"""
import os
import re
import signal
import sys
import time
from pathlib import Path

os.environ["DISPLAY"] = os.environ.get("MFA_DISPLAY", ":99")
sys.path.insert(0, "/home/ubuntu/ai-group-chat/chatgpt/state")
import pyotp  # noqa: E402
import rotate_one_donut_wayfern as rw  # noqa: E402

B32 = re.compile(r"[A-Z2-7]{16,64}")
SEC = "https://chatgpt.com/#settings/Security"


def names(cdp):
    try:
        return cdp.ax()
    except Exception:
        return []


def blob(cdp):
    return " | ".join(n.lower() for _, n, _ in names(cdp))


def cloudflare(cdp):
    """Tick the Cloudflare Turnstile checkbox (chatgpt.com and auth.openai.com layouts)."""
    for _ in range(4):
        b = blob(cdp)
        if "just a moment" not in b and "performing security verification" not in b and "verify you are human" not in b:
            return
        widget = None
        for r, n, bid in names(cdp):
            if r.lower() == "iframe" and "cloudflare" in n.lower() and bid:
                widget = bid
                break
        if widget:
            try:
                cdp.call("DOM.scrollIntoViewIfNeeded", {"backendNodeId": widget})
                q = cdp.call("DOM.getBoxModel", {"backendNodeId": widget})["model"]["border"]
                xs, ys = q[0::2], q[1::2]
                x, y = min(xs) + 28, (min(ys) + max(ys)) / 2
            except Exception:
                widget = None
        if not widget:
            m = cdp.call("Page.getLayoutMetrics")
            x, y = 0.2325 * m["cssVisualViewport"]["clientWidth"], 0.369 * m["cssVisualViewport"]["clientHeight"]
        for typ in ("mouseMoved", "mousePressed", "mouseReleased"):
            p = {"type": typ, "x": x, "y": y}
            if typ != "mouseMoved":
                p.update({"button": "left", "clickCount": 1})
            cdp.call("Input.dispatchMouseEvent", p)
            time.sleep(0.15)
        time.sleep(10)


def fill(cdp, needle, value, buttons=("Continue",)):
    for r, n, b in names(cdp):
        if r.lower() == "textbox" and needle.lower() in n.lower() and b:
            click_el(cdp, b)
            cdp.type_text(value)
            for lab in buttons:
                if press(cdp, lab):
                    break
            time.sleep(7)
            return True
    return False


def click_el(cdp, bid):
    try:
        cdp.call("DOM.scrollIntoViewIfNeeded", {"backendNodeId": bid})
        time.sleep(1)
    except Exception:
        pass
    cdp.click_bid(bid)


def wait_change(cdp, before, seconds=20):
    end = time.time() + seconds
    while time.time() < end:
        time.sleep(2)
        if blob(cdp) != before:
            time.sleep(3)
            return


def press(cdp, label):
    for r, n, b in names(cdp):
        if r.lower() == "button" and n.strip().lower() == label.lower() and b:
            click_el(cdp, b)
            return True
    return False


def mfa_switch(cdp):
    for r, n, b in names(cdp):
        if r == "switch" and n.strip() == "Authenticator app" and b:
            return b
    return None


def switch_checked(cdp, bid):
    tree = cdp.call("Accessibility.getFullAXTree")
    for n in tree.get("nodes", []):
        if n.get("backendDOMNodeId") == bid:
            for prop in n.get("properties", []):
                if prop.get("name") == "checked":
                    return str(prop.get("value", {}).get("value")) == "true"
    return None


def verify_identity(cdp, acc):
    """Handle password / TOTP / Cloudflare step-up pages until none is left."""
    for _ in range(4):
        cloudflare(cdp)
        b = blob(cdp)
        if "check your inbox" in b or "check your email" in b:
            return "needs_email_code"
        if "enter your phone number" in b:
            return "needs_phone"
        if re.search(r"verify it.s you", b) and fill(cdp, "password", acc["old_password"]):
            continue
        if "authenticator app" in b and "one-time" in b and fill(cdp, "one-time code",
                                                                 pyotp.TOTP(acc["totp_secret"].replace(" ", "").upper()).now()):
            continue
        return "ok"
    return "ok"


def ensure_security_page(cdp, acc):
    """Navigate to Security settings, passing Cloudflare and re-logging in if the session expired."""
    relogged = False
    cdp.navigate(SEC, 7)
    end = time.time() + 75
    while time.time() < end:
        bid = mfa_switch(cdp)
        if bid:
            return bid
        b = blob(cdp)
        if "just a moment" in b or "performing security verification" in b:
            cloudflare(cdp)
            time.sleep(5)
            continue
        if not relogged and ("session has expired" in b or "log in or sign up" in b or ("log in" in b and "security and login" not in b)):
            relogged = True
            cdp.navigate("https://chatgpt.com/auth/login", 6)
            cloudflare(cdp)
            ok = rw.do_login(cdp, acc["email"], acc["old_password"], acc["totp_secret"])
            print("STEP relogin", ok, flush=True)
            cdp.navigate(SEC, 8)
            continue
        time.sleep(3)
    return None


def main() -> int:
    slot, port = sys.argv[1], int(sys.argv[2])
    rot = rw.load_rot()
    acc = rot["accounts"][slot]
    proc = rw.launch(slot, port)
    result = "unknown"
    try:
        for _ in range(60):
            try:
                if any(t.get("type") == "page" for t in __import__("json").load(
                        __import__("urllib.request").request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=2))):
                    break
            except Exception:
                pass
            time.sleep(0.5)
        cdp = rw.Cdp(port, Path(f"/tmp/mfa_rot/{slot}"))
        try:
            cdp.call("Emulation.setDeviceMetricsOverride",
                     {"width": 1400, "height": 900, "deviceScaleFactor": 1, "mobile": False})
        except Exception as exc:
            print("STEP viewport override failed", type(exc).__name__, flush=True)
        time.sleep(6)
        bid = ensure_security_page(cdp, acc)
        if not bid:
            result = "no_mfa_switch"
            return 3
        if switch_checked(cdp, bid):
            before = blob(cdp)
            click_el(cdp, bid)
            wait_change(cdp, before)
            st = verify_identity(cdp, acc)
            if st != "ok":
                result = st
                return 4
            end_wait = time.time() + 40
            while time.time() < end_wait and "remove authentication method" not in blob(cdp):
                cloudflare(cdp)
                time.sleep(3)
            if not press(cdp, "Remove"):
                print("DEBUG page:", [n[:60] for r, n, _ in names(cdp) if r in ("dialog", "heading", "button", "RootWebArea") and len(n) < 70][:18], flush=True)
                result = "no_remove_button"
                cdp.shot("no_remove")
                return 5
            time.sleep(5)
            bid = ensure_security_page(cdp, acc)
        # enroll new authenticator
        before = blob(cdp)
        click_el(cdp, bid)
        wait_change(cdp, before)
        st = verify_identity(cdp, acc)
        if st != "ok":
            result = "enroll_" + st
            return 6
        press(cdp, "Continue")
        time.sleep(5)
        if not press(cdp, "Key"):
            for r, n, b in names(cdp):
                if r.lower() in ("button", "link") and "manually" in n.lower() and b:
                    click_el(cdp, b)
                    break
        time.sleep(3)
        secret = ""
        for _, n, _ in names(cdp):
            s = n.replace(" ", "").strip()
            if B32.fullmatch(s):
                secret = s
                break
        if not secret:
            time.sleep(2)
            for _, n, _ in names(cdp):
                t = n.replace(" ", "").strip()
                if B32.fullmatch(t):
                    secret = t
                    break
        if not secret:
            cdp.shot("no_key")
            print("DEBUG dialog:", [n[:60] for r, n, _ in names(cdp) if r in ("dialog", "heading", "button", "tab")][:15], flush=True)
            result = "no_key_text"
            return 7
        rot = rw.load_rot()
        acc = rot["accounts"][slot]
        if acc.get("totp_secret") != secret:
            acc["totp_secret_old"] = acc.get("totp_secret")
            acc["totp_secret"] = secret
        rw.save_rot(rot)
        if not any(r.lower() == "textbox" for r, _, _ in names(cdp)):
            press(cdp, "Continue")
            time.sleep(5)
        fill(cdp, "", pyotp.TOTP(secret).now(), buttons=("Verify", "Continue", "Enable"))
        try:
            cdp.shot("enrolled")
            added = "authenticator app added" in blob(cdp)
            press(cdp, "Done")
            time.sleep(2)
            on = switch_checked(cdp, ensure_security_page(cdp, acc))
            result = "ok" if (added or on) else f"enroll_unconfirmed(added={added},on={on})"
        except RuntimeError as exc:
            # The page navigates away once the code is accepted; mfa_check_one.py confirms the switch.
            print("STEP page detached after verify:", str(exc)[:80], flush=True)
            result = "verify_sent_check_needed"
        rot = rw.load_rot()
        rot["accounts"][slot]["mfa_rotated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        rot["accounts"][slot]["mfa_rotation_result"] = result
        rw.save_rot(rot)
        return 0 if result == "ok" else 8
    finally:
        print("RESULT", slot, result, flush=True)
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except Exception:
            pass


if __name__ == "__main__":
    sys.exit(main())
