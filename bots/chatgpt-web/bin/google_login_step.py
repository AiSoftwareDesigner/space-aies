#!/usr/bin/env python3
import json, urllib.request, websocket, time, base64, os, sys

SHOT = "/tmp/chatgptweb-login-shots"
WS = "/home/ubuntu/ai-group-chat/chatgptweb/workspace/login-shots"
os.makedirs(SHOT, exist_ok=True)
os.makedirs(WS, exist_ok=True)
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


def best(prefer=("accounts.google", "auth.openai", "chatgpt.com", "login", "signin")):
    for key in prefer:
        for t in tabs():
            u = t.get("url", "")
            if t.get("type") == "page" and key in u and not u.startswith("chrome://"):
                return t
    for t in tabs():
        u = t.get("url", "")
        if t.get("type") == "page" and u not in ("about:blank",) and not u.startswith("chrome://"):
            return t
    raise RuntimeError("no page")


def shot(cdp, name):
    s = cdp.call("Page.captureScreenshot", {"format": "png"})
    raw = base64.b64decode(s["data"])
    for d in (SHOT, WS):
        open(os.path.join(d, name), "wb").write(raw)
    print("SHOT", name, len(raw))
    return name


def dump_ax(cdp):
    ax = cdp.call("Accessibility.getFullAXTree")
    for n in ax.get("nodes", []):
        name = nm(n)
        r = role(n)
        if name and r.lower() in ("button", "link", "textbox", "text field", "heading", "checkbox", "combobox"):
            print("AX", r, ":", name[:140])
    return ax


def click_name(cdp, want, roles=("button", "link", "textbox", "text field")):
    ax = cdp.call("Accessibility.getFullAXTree")
    for n in ax.get("nodes", []):
        if n.get("ignored"):
            continue
        if nm(n).strip().lower() == want.lower() and role(n).lower() in [x.lower() for x in roles]:
            box = cdp.call("DOM.getBoxModel", {"backendNodeId": n["backendDOMNodeId"]})
            c = box["model"]["content"]
            xs, ys = c[0::2], c[1::2]
            cx, cy = sum(xs) / 4, sum(ys) / 4
            print("CLICK", want, role(n), round(cx, 1), round(cy, 1))
            cdp.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": cx, "y": cy})
            cdp.call("Input.dispatchMouseEvent", {"type": "mousePressed", "x": cx, "y": cy, "button": "left", "clickCount": 1})
            cdp.call("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": cx, "y": cy, "button": "left", "clickCount": 1})
            return True
    print("MISS", want)
    return False


def type_into(cdp, field, text):
    if not click_name(cdp, field, ("textbox", "text field", "combobox", "searchbox")):
        raise RuntimeError("no field " + field)
    time.sleep(0.2)
    cdp.call("Input.dispatchKeyEvent", {"type": "keyDown", "key": "a", "code": "KeyA", "modifiers": 2, "windowsVirtualKeyCode": 65})
    cdp.call("Input.dispatchKeyEvent", {"type": "keyUp", "key": "a", "code": "KeyA", "modifiers": 2, "windowsVirtualKeyCode": 65})
    cdp.call("Input.dispatchKeyEvent", {"type": "keyDown", "key": "Backspace", "code": "Backspace", "windowsVirtualKeyCode": 8})
    cdp.call("Input.dispatchKeyEvent", {"type": "keyUp", "key": "Backspace", "code": "Backspace", "windowsVirtualKeyCode": 8})
    cdp.call("Input.insertText", {"text": text})
    print("TYPED_LEN", len(text), "into", field)


def classify(ax, url, title):
    joined = " | ".join(nm(n).lower() for n in ax.get("nodes", []))
    has_pwd = any("password" in nm(n).lower() and role(n).lower() in ("textbox", "text field") for n in ax.get("nodes", []))
    has_email = any(
        any(k in nm(n).lower() for k in ("email", "phone", "identifier")) and role(n).lower() in ("textbox", "text field")
        for n in ax.get("nodes", [])
    )
    captcha = any(k in joined for k in ("captcha", "not a robot", "verify you are human", "recaptcha"))
    cf = any(k in f"{title} {url} {joined}".lower() for k in ("just a moment", "performing security verification", "verifying", "cloudflare"))
    twofa = any(k in joined for k in ("authenticator", "verification code", "2-step", "two-step", "enter the code", "phone number"))
    return {"has_pwd": has_pwd, "has_email": has_email, "captcha": captcha, "cf": cf, "twofa": twofa}


def open_cdp():
    page = best()
    print("URL", page.get("url")[:200])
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
                print("TAB", t.get("title"), t.get("url", "")[:140])
        page, cdp = open_cdp()
        ax = dump_ax(cdp)
        print("FLAGS", classify(ax, page.get("url", ""), page.get("title", "")))
        shot(cdp, f"{ACCT}_google_status.png")
        cdp.close()
        return

    if ACTION == "email":
        page, cdp = open_cdp()
        ax = dump_ax(cdp)
        fl = classify(ax, page.get("url", ""), page.get("title", ""))
        print("FLAGS", fl)
        shot(cdp, f"{ACCT}_06_google_signin.png")
        # find field
        field = None
        for n in ax.get("nodes", []):
            if role(n).lower() in ("textbox", "text field") and nm(n):
                name = nm(n)
                if any(k in name.lower() for k in ("email", "phone", "identifier")):
                    field = name
                    break
        if not field:
            for n in ax.get("nodes", []):
                if role(n).lower() in ("textbox", "text field") and nm(n):
                    field = nm(n)
                    break
        if not field:
            print("PAUSE_REASON no_email_field")
            cdp.close()
            return
        type_into(cdp, field, EMAIL)
        time.sleep(0.3)
        shot(cdp, f"{ACCT}_07_google_email_filled.png")
        for label in ("Next", "Continue", "下一步", "继续"):
            if click_name(cdp, label, ("button",)):
                break
        time.sleep(6)
        cdp.close()
        page, cdp = open_cdp()
        ax = dump_ax(cdp)
        fl = classify(ax, page.get("url", ""), page.get("title", ""))
        print("FLAGS", fl)
        shot(cdp, f"{ACCT}_08_after_google_email_next.png")
        if fl["cf"]:
            print("STATUS cf_verifying_wait")
        elif fl["captcha"]:
            print("PAUSE_REASON captcha")
        elif fl["has_pwd"]:
            print("STATUS password_page")
        elif fl["twofa"]:
            print("PAUSE_REASON 2fa")
        else:
            print("STATUS intermediate")
        cdp.close()
        return

    if ACTION == "password":
        page, cdp = open_cdp()
        ax = dump_ax(cdp)
        fl = classify(ax, page.get("url", ""), page.get("title", ""))
        print("FLAGS", fl)
        if fl["cf"]:
            shot(cdp, f"{ACCT}_cf_again.png")
            print("STATUS cf_verifying_wait")
            cdp.close()
            return
        if fl["captcha"]:
            shot(cdp, f"{ACCT}_pause_captcha.png")
            print("PAUSE_REASON captcha")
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
        type_into(cdp, pwd_name or "Enter your password", PASSWORD)
        time.sleep(0.3)
        shot(cdp, f"{ACCT}_09_google_password_filled.png")
        for label in ("Next", "Continue", "Sign in", "Log in", "下一步", "继续"):
            if click_name(cdp, label, ("button",)):
                break
        time.sleep(8)
        cdp.close()
        page, cdp = open_cdp()
        ax = dump_ax(cdp)
        fl = classify(ax, page.get("url", ""), page.get("title", ""))
        print("FLAGS", fl)
        shot(cdp, f"{ACCT}_10_after_google_password.png")
        u = page.get("url", "")
        if "chatgpt.com" in u and "auth" not in u and "accounts.google" not in u:
            print("STATUS on_chatgpt")
        elif fl["cf"]:
            print("STATUS cf_verifying_wait")
        elif fl["captcha"]:
            print("PAUSE_REASON captcha")
        elif fl["twofa"]:
            print("PAUSE_REASON 2fa")
        else:
            print("STATUS intermediate")
        cdp.close()
        return

    raise SystemExit("unknown " + ACTION)


if __name__ == "__main__":
    main()
