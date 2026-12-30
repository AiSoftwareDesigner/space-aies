#!/usr/bin/env python3
import json, urllib.request, websocket, time, base64, os, datetime

PORT = int(os.environ.get("CDP_PORT", "9504"))
SHOT = "/tmp/chatgptweb-login-shots"
WS_SHOT = "/home/ubuntu/ai-group-chat/chatgptweb/workspace/login-shots"
os.makedirs(SHOT, exist_ok=True)
os.makedirs(WS_SHOT, exist_ok=True)
ACCT = os.environ.get("ACCT", "acct4")
MAX_SEC = int(os.environ.get("CF_WAIT_SEC", "300"))
INTERVAL = int(os.environ.get("CF_POLL_SEC", "12"))


def tabs():
    return json.load(urllib.request.urlopen(f"http://127.0.0.1:{PORT}/json/list"))


class CDP:
    def __init__(self, wsurl):
        self.ws = websocket.create_connection(wsurl, timeout=60)
        self.mid = 1

    def call(self, method, params=None, timeout=60):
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


def best_page():
    for t in tabs():
        if t.get("type") != "page":
            continue
        u = t.get("url", "")
        if u.startswith("chrome://") or u == "about:blank":
            continue
        return t
    raise RuntimeError("no page")


def ax_summary(cdp):
    ax = cdp.call("Accessibility.getFullAXTree")
    parts = []
    interactive = []
    for n in ax.get("nodes", []):
        name = nm(n).strip()
        r = role(n).lower()
        if not name:
            continue
        if r in ("heading", "statictext") and len(name) < 120:
            parts.append(f"{r}:{name}")
        if r in ("button", "link", "checkbox", "textbox", "text field"):
            interactive.append(f"{r}:{name}")
            parts.append(f"{r}:{name}")
    return " | ".join(parts[:40]), interactive, ax


def screenshot(cdp, tag, n):
    s = cdp.call("Page.captureScreenshot", {"format": "png"})
    name = f"{ACCT}_{tag}_{n:02d}.png"
    raw = base64.b64decode(s["data"])
    for d in (SHOT, WS_SHOT):
        path = os.path.join(d, name)
        open(path, "wb").write(raw)
    print("SHOT", name, len(raw))
    return name


def is_cf(title, url, summary):
    blob = f"{title} {url} {summary}".lower()
    keys = ("just a moment", "performing security verification", "verifying", "cloudflare", "attention required", "verify you are human")
    return any(k in blob for k in keys)


def has_password(interactive, ax):
    for n in ax.get("nodes", []):
        if "password" in nm(n).lower() and role(n).lower() in ("textbox", "text field"):
            return True
    return False


def has_interactive_captcha(interactive):
    blob = " | ".join(interactive).lower()
    return any(k in blob for k in ("checkbox", "not a robot", "verify you are human", "i am human", "confirm you are human"))


def click_label(cdp, ax, labels):
    for want in labels:
        for n in ax.get("nodes", []):
            if n.get("ignored"):
                continue
            if nm(n).strip().lower() != want.lower():
                continue
            backend = n.get("backendDOMNodeId")
            try:
                box = cdp.call("DOM.getBoxModel", {"backendNodeId": backend})
            except Exception:
                continue
            content = box["model"]["content"]
            xs = content[0::2]
            ys = content[1::2]
            cx = sum(xs) / 4
            cy = sum(ys) / 4
            print(f"CLICK_CAPTCHA {want!r} @ {cx:.1f},{cy:.1f}")
            cdp.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": cx, "y": cy})
            cdp.call("Input.dispatchMouseEvent", {"type": "mousePressed", "x": cx, "y": cy, "button": "left", "clickCount": 1})
            cdp.call("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": cx, "y": cy, "button": "left", "clickCount": 1})
            return True
    return False


def main():
    start = time.time()
    shot_n = 0
    last_sig = None
    cleared = False
    print("CF_WAIT_START", datetime.datetime.now().strftime("%F %T"), "max", MAX_SEC, "interval", INTERVAL)
    while time.time() - start < MAX_SEC:
        elapsed = int(time.time() - start)
        page = best_page()
        url = page.get("url", "")
        title = page.get("title", "")
        cdp = CDP(page["webSocketDebuggerUrl"])
        cdp.call("Page.enable")
        cdp.call("DOM.enable")
        cdp.call("Accessibility.enable")
        summary, interactive, ax = ax_summary(cdp)
        sig = f"{url}|{title}|{summary[:200]}"
        cf = is_cf(title, url, summary)
        pwd = has_password(interactive, ax)
        print(f"POLL t={elapsed}s cf={cf} pwd={pwd} title={title!r} url={url[:100]}")
        print(f"  AX={summary[:240]}")
        if sig != last_sig:
            shot_n += 1
            tag = "05_cf_wait"
            if pwd:
                tag = "05_cf_cleared_password"
            elif not cf:
                tag = "05_cf_cleared"
            screenshot(cdp, tag, shot_n)
            last_sig = sig
        if pwd or (not cf and ("auth.openai.com" in url or "chatgpt.com" in url or "accounts.google" in url)):
            if not cf or pwd:
                print("CF_CLEARED")
                cleared = True
                cdp.close()
                break
        if has_interactive_captcha(interactive):
            print("INTERACTIVE_CAPTCHA")
            click_label(cdp, ax, ["Verify you are human", "I am human", "I'm not a robot", "Confirm"])
            time.sleep(3)
            shot_n += 1
            screenshot(cdp, "05_cf_captcha_click", shot_n)
        cdp.close()
        time.sleep(INTERVAL)

    # final state
    page = best_page()
    cdp = CDP(page["webSocketDebuggerUrl"])
    cdp.call("Page.enable")
    cdp.call("DOM.enable")
    cdp.call("Accessibility.enable")
    summary, interactive, ax = ax_summary(cdp)
    shot_n += 1
    screenshot(cdp, "05_cf_final", shot_n)
    print("FINAL_URL", page.get("url"))
    print("FINAL_TITLE", page.get("title"))
    print("FINAL_AX", summary[:400])
    if has_password(interactive, ax):
        print("RESULT password_page")
    elif is_cf(page.get("title", ""), page.get("url", ""), summary):
        print("RESULT cf_still")
    else:
        print("RESULT other_cleared" if cleared else "RESULT other")
    cdp.close()
    print("CF_WAIT_END", datetime.datetime.now().strftime("%F %T"), "elapsed", int(time.time() - start))


if __name__ == "__main__":
    main()
