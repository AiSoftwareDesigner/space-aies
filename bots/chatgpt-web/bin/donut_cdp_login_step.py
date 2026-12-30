#!/usr/bin/env python3
import json, urllib.request, websocket, time, base64, os, sys

SHOT = "/tmp/chatgptweb-login-shots"
os.makedirs(SHOT, exist_ok=True)
PORT = int(os.environ.get("CDP_PORT", "9504"))
EMAIL = os.environ.get("LOGIN_EMAIL", "")
PASSWORD = os.environ.get("LOGIN_PASSWORD", "")
ACCT = os.environ.get("ACCT", "acct4")
ACTION = sys.argv[1] if len(sys.argv) > 1 else "status"


def tabs():
    return json.load(urllib.request.urlopen(f"http://127.0.0.1:{PORT}/json/list"))


class CDP:
    def __init__(self, wsurl):
        self.ws = websocket.create_connection(wsurl, timeout=90)
        self.mid = 1

    def call(self, method, params=None, timeout=90):
        payload = {"id": self.mid, "method": method}
        if params:
            payload["params"] = params
        cur = self.mid
        self.mid += 1
        self.ws.send(json.dumps(payload))
        deadline = time.time() + timeout
        while time.time() < deadline:
            d = json.loads(self.ws.recv())
            if d.get("id") == cur:
                if "error" in d:
                    raise RuntimeError(f"{method}: {d['error']}")
                return d.get("result", {})
        raise TimeoutError(method)

    def close(self):
        try:
            self.ws.close()
        except Exception:
            pass


def nm(n):
    v = n.get("name")
    return v.get("value", "") if isinstance(v, dict) else str(v or "")


def role(n):
    v = n.get("role")
    return v.get("value", "") if isinstance(v, dict) else str(v or "")


def connect_best(prefer=("auth", "login", "accounts.google", "signin", "chatgpt.com")):
    for key in prefer:
        for t in tabs():
            if t.get("type") != "page":
                continue
            u = t.get("url", "")
            if key in u and not u.startswith("chrome://"):
                return t
    for t in tabs():
        u = t.get("url", "")
        if t.get("type") == "page" and u not in ("about:blank",) and not u.startswith("chrome://"):
            return t
    raise RuntimeError("no page")


def shot(cdp, name):
    s = cdp.call("Page.captureScreenshot", {"format": "png"})
    path = f"{SHOT}/{name}"
    open(path, "wb").write(base64.b64decode(s["data"]))
    print("SHOT", path, os.path.getsize(path))
    return path


def dump_ax(cdp):
    ax = cdp.call("Accessibility.getFullAXTree")
    for n in ax.get("nodes", []):
        name = nm(n)
        r = role(n)
        if r.lower() in ("button", "link", "textbox", "text field", "heading") and name:
            print("AX", r, ":", name[:100])
    return ax


def click_name(cdp, want_name, want_roles=("button", "link", "textbox", "text field")):
    ax = cdp.call("Accessibility.getFullAXTree")
    for n in ax.get("nodes", []):
        if n.get("ignored"):
            continue
        name = nm(n).strip()
        r = role(n).lower()
        if name.lower() == want_name.lower() and r in [x.lower() for x in want_roles]:
            backend = n.get("backendDOMNodeId")
            box = cdp.call("DOM.getBoxModel", {"backendNodeId": backend})
            content = box["model"]["content"]
            xs = content[0::2]
            ys = content[1::2]
            cx = sum(xs) / 4
            cy = sum(ys) / 4
            print(f"CLICK {want_name!r} role={r} @ {cx:.1f},{cy:.1f}")
            cdp.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": cx, "y": cy})
            cdp.call("Input.dispatchMouseEvent", {"type": "mousePressed", "x": cx, "y": cy, "button": "left", "clickCount": 1})
            cdp.call("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": cx, "y": cy, "button": "left", "clickCount": 1})
            return True
    print("MISS", want_name)
    return False


def focus_and_type(cdp, field_name, text):
    ok = click_name(cdp, field_name, want_roles=("textbox", "text field", "combobox", "searchbox"))
    if not ok:
        raise RuntimeError("no field " + field_name)
    time.sleep(0.25)
    cdp.call("Input.dispatchKeyEvent", {"type": "keyDown", "key": "a", "code": "KeyA", "modifiers": 2, "windowsVirtualKeyCode": 65})
    cdp.call("Input.dispatchKeyEvent", {"type": "keyUp", "key": "a", "code": "KeyA", "modifiers": 2, "windowsVirtualKeyCode": 65})
    cdp.call("Input.dispatchKeyEvent", {"type": "keyDown", "key": "Backspace", "code": "Backspace", "windowsVirtualKeyCode": 8})
    cdp.call("Input.dispatchKeyEvent", {"type": "keyUp", "key": "Backspace", "code": "Backspace", "windowsVirtualKeyCode": 8})
    cdp.call("Input.insertText", {"text": text})
    print("TYPED_LEN", len(text), "into", field_name)


def flags_from_ax(ax):
    names = [nm(n).lower() for n in ax.get("nodes", [])]
    joined = " | ".join(names)
    has_pwd = any(
        "password" in nm(n).lower() and role(n).lower() in ("textbox", "text field")
        for n in ax.get("nodes", [])
    )
    has_email = any(
        "email" in nm(n).lower() and role(n).lower() in ("textbox", "text field")
        for n in ax.get("nodes", [])
    )
    captcha_keys = ("captcha", "not a robot", "cloudflare", "verify you are human", "attention required")
    twofa_keys = ("authenticator", "verification code", "enter code", "2-step", "two-step", "phone number")
    has_captcha = any(x in joined for x in captcha_keys)
    has_2fa = any(x in joined for x in twofa_keys)
    return {"has_pwd": has_pwd, "has_email": has_email, "has_captcha": has_captcha, "has_2fa": has_2fa}


def open_cdp():
    page = connect_best()
    print("URL", page.get("url"))
    print("TITLE", page.get("title"))
    cdp = CDP(page["webSocketDebuggerUrl"])
    cdp.call("Page.enable")
    cdp.call("DOM.enable")
    cdp.call("Accessibility.enable")
    return page, cdp


def main():
    if ACTION == "status":
        for t in tabs():
            if t.get("type") == "page":
                print("TAB", t.get("url"), "|", t.get("title"))
        page, cdp = open_cdp()
        dump_ax(cdp)
        shot(cdp, f"{ACCT}_status.png")
        cdp.close()
        return

    if ACTION == "email":
        if not EMAIL:
            raise SystemExit("LOGIN_EMAIL missing")
        page, cdp = open_cdp()
        dump_ax(cdp)
        focus_and_type(cdp, "Email address", EMAIL)
        time.sleep(0.4)
        shot(cdp, f"{ACCT}_03_email_filled.png")
        click_name(cdp, "Continue", want_roles=("button",))
        time.sleep(5)
        cdp.close()
        page, cdp = open_cdp()
        ax = dump_ax(cdp)
        shot(cdp, f"{ACCT}_04_after_email_continue.png")
        print("FLAGS", flags_from_ax(ax))
        cdp.close()
        return

    if ACTION == "password":
        if not PASSWORD:
            raise SystemExit("LOGIN_PASSWORD missing")
        page, cdp = open_cdp()
        ax = dump_ax(cdp)
        fl = flags_from_ax(ax)
        print("FLAGS", fl)
        if fl["has_captcha"]:
            shot(cdp, f"{ACCT}_pause_captcha.png")
            print("PAUSE_REASON captcha")
            cdp.close()
            return
        if fl["has_2fa"] and not fl["has_pwd"]:
            shot(cdp, f"{ACCT}_pause_2fa.png")
            print("PAUSE_REASON 2fa")
            cdp.close()
            return
        if not fl["has_pwd"]:
            shot(cdp, f"{ACCT}_pause_unexpected.png")
            print("PAUSE_REASON unexpected_page")
            cdp.close()
            return
        pwd_name = None
        for n in ax.get("nodes", []):
            if "password" in nm(n).lower() and role(n).lower() in ("textbox", "text field"):
                pwd_name = nm(n)
                break
        focus_and_type(cdp, pwd_name or "Password", PASSWORD)
        time.sleep(0.4)
        shot(cdp, f"{ACCT}_05_password_filled.png")
        for label in ("Continue", "Next", "Log in", "Sign in", "Submit"):
            if click_name(cdp, label, want_roles=("button",)):
                break
        time.sleep(7)
        cdp.close()
        page, cdp = open_cdp()
        ax = dump_ax(cdp)
        shot(cdp, f"{ACCT}_06_after_password.png")
        fl = flags_from_ax(ax)
        print("FLAGS", fl)
        u = page.get("url", "")
        if "chatgpt.com" in u and "auth" not in u and "login" not in u:
            print("STATUS on_chatgpt")
        elif fl["has_captcha"]:
            print("PAUSE_REASON captcha")
        elif fl["has_2fa"]:
            print("PAUSE_REASON 2fa")
        else:
            print("STATUS intermediate")
        cdp.close()
        return

    raise SystemExit("unknown action " + ACTION)


if __name__ == "__main__":
    main()
