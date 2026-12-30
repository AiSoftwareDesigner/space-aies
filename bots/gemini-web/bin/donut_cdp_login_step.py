#!/usr/bin/env python3
"""Gemini Donut CDP login helper: AX + DOM + Input only. No Runtime.evaluate."""
import json, urllib.request, websocket, time, base64, os, sys

SHOT = "/tmp/geminiweb-login-shots"
os.makedirs(SHOT, exist_ok=True)
PORT = int(os.environ.get("CDP_PORT", "9605"))
EMAIL = os.environ.get("LOGIN_EMAIL", "")
PASSWORD = os.environ.get("LOGIN_PASSWORD", "")
TOTP = os.environ.get("LOGIN_TOTP", "")
ACCT = os.environ.get("ACCT", "acct5")
ACTION = sys.argv[1] if len(sys.argv) > 1 else "status"
ARG2 = sys.argv[2] if len(sys.argv) > 2 else ""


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


def connect_best(prefer=("accounts.google", "signin", "ServiceLogin", "challenge", "gemini.google", "auth", "login")):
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
        if r.lower() in ("button", "link", "textbox", "text field", "heading", "checkbox", "radio", "statictext") and name:
            print("AX", r, ":", name[:120])
    return ax


def click_name(cdp, want_name, want_roles=("button", "link", "textbox", "text field", "checkbox"), partial=False):
    ax = cdp.call("Accessibility.getFullAXTree")
    want_l = want_name.lower().strip()
    for n in ax.get("nodes", []):
        if n.get("ignored"):
            continue
        name = nm(n).strip()
        r = role(n).lower()
        if r not in [x.lower() for x in want_roles]:
            continue
        ok = (name.lower() == want_l) if not partial else (want_l in name.lower())
        if not ok:
            continue
        backend = n.get("backendDOMNodeId")
        if not backend:
            continue
        box = cdp.call("DOM.getBoxModel", {"backendNodeId": backend})
        content = box["model"]["content"]
        xs = content[0::2]
        ys = content[1::2]
        cx = sum(xs) / 4
        cy = sum(ys) / 4
        print(f"CLICK {name!r} role={r} @ {cx:.1f},{cy:.1f}")
        cdp.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": cx, "y": cy})
        cdp.call("Input.dispatchMouseEvent", {"type": "mousePressed", "x": cx, "y": cy, "button": "left", "clickCount": 1})
        cdp.call("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": cx, "y": cy, "button": "left", "clickCount": 1})
        return True
    print("MISS", want_name)
    return False


def focus_and_type(cdp, field_names, text):
    if isinstance(field_names, str):
        field_names = [field_names]
    last = None
    for fn in field_names:
        try:
            ok = click_name(cdp, fn, want_roles=("textbox", "text field", "combobox", "searchbox"), partial=True)
            if ok:
                last = fn
                break
        except Exception as e:
            print("FOCUS_ERR", fn, type(e).__name__)
    if not last:
        ax = cdp.call("Accessibility.getFullAXTree")
        for n in ax.get("nodes", []):
            if n.get("ignored"):
                continue
            if role(n).lower() in ("textbox", "text field") and n.get("backendDOMNodeId"):
                backend = n.get("backendDOMNodeId")
                box = cdp.call("DOM.getBoxModel", {"backendNodeId": backend})
                content = box["model"]["content"]
                xs = content[0::2]
                ys = content[1::2]
                cx = sum(xs) / 4
                cy = sum(ys) / 4
                print(f"CLICK_FALLBACK {nm(n)!r} @ {cx:.1f},{cy:.1f}")
                cdp.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": cx, "y": cy})
                cdp.call("Input.dispatchMouseEvent", {"type": "mousePressed", "x": cx, "y": cy, "button": "left", "clickCount": 1})
                cdp.call("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": cx, "y": cy, "button": "left", "clickCount": 1})
                last = nm(n) or "textbox"
                break
    if not last:
        raise RuntimeError("no field " + str(field_names))
    time.sleep(0.25)
    cdp.call("Input.dispatchKeyEvent", {"type": "keyDown", "key": "a", "code": "KeyA", "modifiers": 2, "windowsVirtualKeyCode": 65})
    cdp.call("Input.dispatchKeyEvent", {"type": "keyUp", "key": "a", "code": "KeyA", "modifiers": 2, "windowsVirtualKeyCode": 65})
    cdp.call("Input.dispatchKeyEvent", {"type": "keyDown", "key": "Backspace", "code": "Backspace", "windowsVirtualKeyCode": 8})
    cdp.call("Input.dispatchKeyEvent", {"type": "keyUp", "key": "Backspace", "code": "Backspace", "windowsVirtualKeyCode": 8})
    cdp.call("Input.insertText", {"text": text})
    print("TYPED_LEN", len(text), "into", last)


def flags_from_ax(ax):
    names = [nm(n).lower() for n in ax.get("nodes", [])]
    joined = " | ".join(names)
    has_pwd = any(
        (("password" in nm(n).lower()) or ("密码" in nm(n))) and role(n).lower() in ("textbox", "text field")
        for n in ax.get("nodes", [])
    )
    has_email = any(
        any(k in nm(n).lower() for k in ("email", "邮箱", "phone", "电话")) and role(n).lower() in ("textbox", "text field")
        for n in ax.get("nodes", [])
    )
    captcha_keys = ("captcha", "not a robot", "i'm not a robot", "cloudflare", "verify you are human", "attention required", "我不是机器人", "just a moment", "verifying")
    twofa_keys = ("authenticator", "verification code", "enter code", "2-step", "two-step", "totp", "验证码", "身份验证器")
    phone_keys = ("text message", "sms", "phone number", "短信", "手机号", "get a verification code")
    qr_keys = ("scan with phone", "scan the qr", "iap", "verify your info", "用手机扫描")
    gemini_ok = any(k in joined for k in ("new chat", "发起新对话", "ask gemini", "向 gemini", "prompt", "输入提示"))
    has_captcha = any(x in joined for x in captcha_keys)
    has_2fa = any(x in joined for x in twofa_keys)
    has_phone = any(x in joined for x in phone_keys)
    has_qr = any(x in joined for x in qr_keys)
    return {
        "has_pwd": has_pwd,
        "has_email": has_email,
        "has_captcha": has_captcha,
        "has_2fa": has_2fa,
        "has_phone": has_phone,
        "has_qr": has_qr,
        "gemini_ok": gemini_ok,
    }


def open_cdp():
    page = connect_best()
    print("URL", page.get("url"))
    print("TITLE", page.get("title"))
    cdp = CDP(page["webSocketDebuggerUrl"])
    cdp.call("Page.enable")
    cdp.call("DOM.enable")
    cdp.call("Accessibility.enable")
    return page, cdp


def judge(page, fl):
    u = page.get("url", "")
    if "gemini.google.com" in u and "/app" in u and not any(x in u for x in ("signin", "accounts.google")):
        print("JUDGE logged_in_gemini")
        return "logged_in"
    if fl.get("gemini_ok") and "gemini.google.com" in u:
        print("JUDGE logged_in_gemini_ax")
        return "logged_in"
    if fl.get("has_qr"):
        print("JUDGE dead_qr_or_iap")
        return "dead"
    if fl.get("has_phone") and not fl.get("has_pwd") and not fl.get("has_2fa"):
        print("JUDGE phone_challenge")
        return "phone"
    if fl.get("has_captcha"):
        print("JUDGE captcha_or_cf")
        return "captcha"
    if fl.get("has_2fa"):
        print("JUDGE need_2fa")
        return "2fa"
    if fl.get("has_pwd"):
        print("JUDGE need_password")
        return "password"
    if fl.get("has_email"):
        print("JUDGE need_email")
        return "email"
    print("JUDGE intermediate")
    return "intermediate"


def click_next(cdp):
    for label in ("Next", "Continue", "下一步", "继续", "Log in", "Sign in", "Submit", "Verify", "验证", "Done", "完成"):
        if click_name(cdp, label, want_roles=("button",), partial=False):
            return label
        if click_name(cdp, label, want_roles=("button",), partial=True):
            return label
    return None


def main():
    if ACTION == "status":
        for t in tabs():
            if t.get("type") == "page":
                print("TAB", t.get("url"), "|", t.get("title"))
        page, cdp = open_cdp()
        ax = dump_ax(cdp)
        fl = flags_from_ax(ax)
        print("FLAGS", fl)
        shot(cdp, f"{ACCT}_status.png")
        print("JUDGE_RESULT", judge(page, fl))
        cdp.close()
        return

    if ACTION == "navigate":
        url = ARG2 or "https://accounts.google.com/ServiceLogin?hl=zh-CN&continue=https://gemini.google.com/app"
        page, cdp = open_cdp()
        cdp.call("Page.navigate", {"url": url})
        time.sleep(4)
        cdp.close()
        page, cdp = open_cdp()
        ax = dump_ax(cdp)
        fl = flags_from_ax(ax)
        shot(cdp, f"{ACCT}_nav.png")
        print("FLAGS", fl)
        print("JUDGE_RESULT", judge(page, fl))
        cdp.close()
        return

    if ACTION == "email":
        if not EMAIL:
            raise SystemExit("LOGIN_EMAIL missing")
        page, cdp = open_cdp()
        dump_ax(cdp)
        focus_and_type(
            cdp,
            ["Email or phone", "Email address", "邮箱或电话", "电子邮件或电话", "Email", "电话号码或电子邮箱"],
            EMAIL,
        )
        time.sleep(0.4)
        shot(cdp, f"{ACCT}_03_email_filled.png")
        click_next(cdp)
        time.sleep(5)
        cdp.close()
        page, cdp = open_cdp()
        ax = dump_ax(cdp)
        fl = flags_from_ax(ax)
        shot(cdp, f"{ACCT}_04_after_email.png")
        print("FLAGS", fl)
        print("JUDGE_RESULT", judge(page, fl))
        cdp.close()
        return

    if ACTION == "password":
        if not PASSWORD:
            raise SystemExit("LOGIN_PASSWORD missing")
        page, cdp = open_cdp()
        ax = dump_ax(cdp)
        fl = flags_from_ax(ax)
        print("FLAGS", fl)
        j = judge(page, fl)
        if j in ("captcha", "2fa", "dead", "phone", "logged_in"):
            shot(cdp, f"{ACCT}_pause_{j}.png")
            print("PAUSE_REASON", j)
            print("JUDGE_RESULT", j)
            cdp.close()
            return
        if not fl["has_pwd"]:
            shot(cdp, f"{ACCT}_pause_unexpected.png")
            print("PAUSE_REASON unexpected_page")
            print("JUDGE_RESULT", j)
            cdp.close()
            return
        focus_and_type(cdp, ["Enter your password", "Password", "密码", "输入密码"], PASSWORD)
        time.sleep(0.4)
        shot(cdp, f"{ACCT}_05_password_filled.png")
        click_next(cdp)
        time.sleep(7)
        cdp.close()
        page, cdp = open_cdp()
        ax = dump_ax(cdp)
        fl = flags_from_ax(ax)
        shot(cdp, f"{ACCT}_06_after_password.png")
        print("FLAGS", fl)
        print("JUDGE_RESULT", judge(page, fl))
        cdp.close()
        return

    if ACTION == "totp":
        if not TOTP:
            raise SystemExit("LOGIN_TOTP missing")
        page, cdp = open_cdp()
        ax = dump_ax(cdp)
        fl = flags_from_ax(ax)
        print("FLAGS", fl)
        focus_and_type(
            cdp,
            ["Enter code", "Code", "验证码", "输入验证码", "6-digit code", "TOTP", "Authenticator"],
            TOTP,
        )
        time.sleep(0.3)
        shot(cdp, f"{ACCT}_07_totp_filled.png")
        click_next(cdp)
        time.sleep(8)
        cdp.close()
        page, cdp = open_cdp()
        ax = dump_ax(cdp)
        fl = flags_from_ax(ax)
        shot(cdp, f"{ACCT}_08_after_totp.png")
        print("FLAGS", fl)
        print("JUDGE_RESULT", judge(page, fl))
        cdp.close()
        return

    if ACTION == "click":
        if not ARG2:
            raise SystemExit("click needs name")
        page, cdp = open_cdp()
        dump_ax(cdp)
        ok = click_name(cdp, ARG2, want_roles=("button", "link", "checkbox", "radio"), partial=True)
        print("CLICK_OK", ok)
        time.sleep(3)
        cdp.close()
        page, cdp = open_cdp()
        ax = dump_ax(cdp)
        fl = flags_from_ax(ax)
        shot(cdp, f"{ACCT}_click.png")
        print("FLAGS", fl)
        print("JUDGE_RESULT", judge(page, fl))
        cdp.close()
        return

    if ACTION == "wait":
        secs = int(ARG2 or "5")
        time.sleep(secs)
        page, cdp = open_cdp()
        ax = dump_ax(cdp)
        fl = flags_from_ax(ax)
        shot(cdp, f"{ACCT}_wait.png")
        print("FLAGS", fl)
        print("JUDGE_RESULT", judge(page, fl))
        cdp.close()
        return

    raise SystemExit("unknown action " + ACTION)


if __name__ == "__main__":
    main()
