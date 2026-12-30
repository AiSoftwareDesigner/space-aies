#!/usr/bin/env python3
"""Login CodeBuddy via Donut/Wayfern Gmail profile — AX + DOM + Input only.

Free Donut blocks Runtime.evaluate ("paid plan" message). Same pattern as
gemini-web: Accessibility / DOM.performSearch / Input.dispatchMouseEvent /
Network.getCookies / DOMStorage. No Runtime.evaluate.

Usage:
  python3 bots/workbuddy/bin/login_codebuddy_donut.py <pool_acct> [--port N] [--keep-open] [--no-proxy]
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

try:
    import websocket
except ImportError:
    subprocess.check_call([sys.executable, "-m", "pip", "install", "-q", "websocket-client"])
    import websocket

ROOT = Path("/home/ubuntu/ai-group-chat")
POOL = ROOT / "bots/workbuddy"
GMAIL_PROFILES = ROOT / "gmail/gmail_donut_profiles"
CONFIG = POOL / "config.json"
STATUS = POOL / "state/accounts-status.json"

WAYFERN_CANDIDATES = [
    Path("/home/ubuntu/.local/share/DonutBrowser/binaries/wayfern/156.0.8078.86/chrome"),
    Path("/home/ubuntu/.local/share/DonutBrowser/binaries/wayfern/156.0.8078.84/chrome"),
    Path("/home/ubuntu/.local/share/DonutBrowser/binaries/wayfern/156.0.8078.82/chrome"),
]
LOGIN_URL = "https://www.codebuddy.ai/login"
PROXY = "http://127.0.0.1:7890"


def wayfern() -> Path:
    for p in WAYFERN_CANDIDATES:
        if p.exists():
            return p
    raise SystemExit("Wayfern chrome binary not found under DonutBrowser/binaries/wayfern")


def load_json(path: Path, default):
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def save_json(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


class CDP:
    def __init__(self, ws_url: str, timeout: float = 30):
        self.ws = websocket.create_connection(ws_url, timeout=timeout)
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
            self.ws.settimeout(max(0.5, min(15, deadline - time.time())))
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


def wait_tab(port: int, timeout: float = 45, prefer: tuple[str, ...] = ()):
    url = f"http://127.0.0.1:{port}/json/list"
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            tabs = json.loads(urllib.request.urlopen(url, timeout=2).read().decode())
            pages = [t for t in tabs if t.get("type") == "page" and t.get("webSocketDebuggerUrl")]
            for key in prefer:
                for t in pages:
                    if key in (t.get("url") or ""):
                        return t
            if pages:
                return pages[0]
        except Exception:
            time.sleep(0.4)
    return None


def list_pages(port: int):
    try:
        tabs = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=3).read())
        return [t for t in tabs if t.get("type") == "page"]
    except Exception:
        return []


def role(n):
    r = n.get("role") or {}
    return r.get("value") if isinstance(r, dict) else (r or "")


def nm(n):
    name = n.get("name") or {}
    return name.get("value") if isinstance(name, dict) else (name or "")


def click_xy(cdp: CDP, x: float, y: float, label: str = ""):
    for typ in ("mouseMoved", "mousePressed", "mouseReleased"):
        ev = {"type": typ, "x": x, "y": y}
        if typ != "mouseMoved":
            ev.update(button="left", clickCount=1)
        cdp.call("Input.dispatchMouseEvent", ev)
    print(f"[+] click_xy {label} @ {x:.1f},{y:.1f}")


def click_backend(cdp: CDP, backend: int, label: str = "") -> bool:
    try:
        box = cdp.call("DOM.getBoxModel", {"backendNodeId": backend})
    except Exception as e:
        print(f"[!] box fail {label}: {e}")
        return False
    c = box["model"]["content"]
    xs, ys = c[0::2], c[1::2]
    cx, cy = sum(xs) / 4, sum(ys) / 4
    click_xy(cdp, cx, cy, label)
    return True


def click_ax(cdp: CDP, labels: list[str], roles=("button", "link", "listitem", "menuitem", "checkbox", "radio")) -> bool:
    ax = cdp.call("Accessibility.getFullAXTree")
    want = [x.lower() for x in labels]
    for n in ax.get("nodes", []):
        if n.get("ignored"):
            continue
        r = role(n).lower()
        if r not in {x.lower() for x in roles}:
            continue
        label = nm(n).strip()
        ll = label.lower()
        if not any(w == ll or w in ll for w in want):
            continue
        bid = n.get("backendDOMNodeId")
        if not bid:
            continue
        if click_backend(cdp, bid, label[:60]):
            return True
    return False



def load_gmail_secrets(gmail_id: str) -> dict:
    """Load password/totp from known gmail batch files. Never log secrets."""
    for rel in ("gmail/batch_login_guoan.py", "gmail/setup_gmail_donut.py"):
        path = ROOT / rel
        if not path.exists():
            continue
        ns: dict = {}
        try:
            exec(compile(path.read_text(encoding="utf-8"), str(path), "exec"), ns)
        except Exception:
            continue
        for key in ("ACCOUNTS", "GMAIL_ACCOUNTS", "accounts"):
            rows = ns.get(key) or []
            for a in rows:
                if not isinstance(a, dict):
                    continue
                if a.get("id") == gmail_id or a.get("email", "").startswith(gmail_id + "@"):
                    return {
                        "password": a.get("password") or "",
                        "totp": a.get("totp") or a.get("totp_key") or "",
                        "recovery": a.get("recovery") or "",
                    }
    return {}


def get_totp_code(secret: str) -> str:
    if not secret:
        return ""
    import base64, hmac, hashlib, struct
    secret = secret.replace(" ", "").upper()
    pad = len(secret) % 8
    if pad:
        secret += "=" * (8 - pad)
    key = base64.b32decode(secret)
    counter = int(time.time() // 30)
    h = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = h[-1] & 0x0F
    return f"{(struct.unpack('>I', h[offset:offset+4])[0] & 0x7FFFFFFF) % 1000000:06d}"


def click_ax_safe(cdp: CDP, labels: list[str], ban_substrings: tuple[str, ...] = ("切换账号", "switch account")) -> bool:
    ax = cdp.call("Accessibility.getFullAXTree")
    want = [x.lower() for x in labels]
    bans = [b.lower() for b in ban_substrings]
    for n in ax.get("nodes", []):
        if n.get("ignored"):
            continue
        r = role(n).lower()
        label = nm(n).strip()
        ll = label.lower()
        if any(b in ll for b in bans):
            continue
        if not any(w == ll or w in ll for w in want):
            continue
        if r not in {"button", "link", "listitem", "menuitem", "checkbox", "radio"} and not any(
            w in ll for w in want if "@" in w or w.endswith(".com")
        ):
            # allow email-bearing generic/listitem names
            if "@" not in ll and "gmail" not in ll:
                continue
        bid = n.get("backendDOMNodeId")
        if not bid:
            continue
        if click_backend(cdp, bid, label[:60]):
            return True
    return False


def fill_password_if_needed(cdp: CDP, password: str) -> bool:
    if not password:
        return False
    ax = cdp.call("Accessibility.getFullAXTree")
    pwd_bid = None
    next_bid = None
    for n in ax.get("nodes", []):
        if n.get("ignored"):
            continue
        r = role(n).lower()
        label = nm(n)
        if r == "textbox" and ("密码" in label or "password" in label.lower() or "输入您的密码" in label):
            pwd_bid = n.get("backendDOMNodeId")
        if r == "button" and label.strip() in ("下一步", "Next", "继续", "Continue"):
            next_bid = n.get("backendDOMNodeId")
    if not pwd_bid:
        return False
    if not click_backend(cdp, pwd_bid, "password-box"):
        return False
    time.sleep(0.2)
    cdp.call("Input.insertText", {"text": password})
    print("[+] password filled")
    if next_bid:
        click_backend(cdp, next_bid, "下一步")
    return True

def walk(node, parent=None, out=None):
    if out is None:
        out = []
    out.append((node, parent))
    for c in node.get("children") or []:
        walk(c, node, out)
    if "contentDocument" in node:
        walk(node["contentDocument"], node, out)
    return out


def attrs(n):
    a = n.get("attributes") or []
    return dict(zip(a[0::2], a[1::2])) if a else {}


def pierce_click_login_google(cdp: CDP) -> str | bool:
    """CodeBuddy login SPA lives in iframe; pierce DOM, switch 登录, agree, Google.

    Returns Google broker href if found (caller may Page.navigate), else bool.
    """
    cdp.call("DOM.enable")
    # Wait for login iframe content (SPA often starts about:blank)
    href = None
    for _wait in range(20):
        doc = cdp.call("DOM.getDocument", {"depth": -1, "pierce": True}, timeout=90)
        nodes = walk(doc["root"])
        if any(attrs(n).get("id") == "social-google" for n, _ in nodes):
            break
        time.sleep(0.5)
    else:
        doc = cdp.call("DOM.getDocument", {"depth": -1, "pierce": True}, timeout=90)
        nodes = walk(doc["root"])

    # 登录 tab (data-tab=email)
    for n, p in nodes:
        ad = attrs(n)
        if n.get("nodeName") == "DIV" and ad.get("data-tab") == "email" and "login-tab" in ad.get("class", ""):
            click_backend(cdp, n["backendNodeId"], "登录-tab")
            time.sleep(0.8)
            break

    doc = cdp.call("DOM.getDocument", {"depth": -1, "pierce": True}, timeout=90)
    nodes = walk(doc["root"])

    # policy checkboxes that have a box (login panel)
    for n, _p in nodes:
        ad = attrs(n)
        if n.get("nodeName") == "LABEL" and "custom-checkbox" in ad.get("class", ""):
            try:
                click_backend(cdp, n["backendNodeId"], "policy-cb")
                time.sleep(0.25)
            except Exception:
                pass

    # modal 同意
    for n, p in nodes:
        if n.get("nodeName") == "#text" and (n.get("nodeValue") or "").strip() == "同意" and p:
            if click_backend(cdp, p["backendNodeId"], "同意"):
                time.sleep(1.0)
                break
    # re-fetch after modal
    doc = cdp.call("DOM.getDocument", {"depth": -1, "pierce": True}, timeout=90)
    nodes = walk(doc["root"])
    for n, p in nodes:
        if n.get("nodeName") == "#text" and (n.get("nodeValue") or "").strip() == "同意" and p:
            click_backend(cdp, p["backendNodeId"], "同意2")
            time.sleep(0.8)
            break

    doc = cdp.call("DOM.getDocument", {"depth": -1, "pierce": True}, timeout=90)
    nodes = walk(doc["root"])
    google = None
    for n, p in nodes:
        ad = attrs(n)
        if n.get("nodeName") == "A" and ad.get("id") == "social-google":
            texts = []

            def collect(x, d=0):
                if d > 5:
                    return
                if x.get("nodeName") == "#text" and (x.get("nodeValue") or "").strip():
                    texts.append((x.get("nodeValue") or "").strip())
                for c in x.get("children") or []:
                    collect(c, d + 1)

            collect(p or n)
            if ad.get("href"):
                href = ad.get("href")
            # Prefer visible 登录 button over 注册
            try:
                box = cdp.call("DOM.getBoxModel", {"backendNodeId": n["backendNodeId"]})
                if box["model"]["width"] < 10:
                    continue
            except Exception:
                continue
            if any("使用 Google 登录" in t for t in texts):
                google = n
                break
            if any("使用 Google 注册" in t for t in texts) and google is None:
                google = n  # fallback
            elif google is None:
                google = n
    if google:
        click_backend(cdp, google["backendNodeId"], "使用 Google 登录/注册")
        return href or True
    if href:
        return href
    click_xy(cdp, 462.8, 235.0, "google-fallback")
    return True


def dump_storage_cdp(cdp: CDP, origin: str = "https://www.codebuddy.ai") -> dict:
    """Collect auth-shaped storage without Runtime.evaluate."""
    import re

    out: dict = {"cookies": [], "local": {}, "session": {}}
    key_re = re.compile(r"token|auth|account|user|session|refresh|access", re.I)
    try:
        cdp.call("Network.enable")
        cookies = cdp.call("Network.getAllCookies").get("cookies") or []
        for c in cookies:
            dom = c.get("domain") or ""
            if "codebuddy" not in dom and "workbuddy" not in dom:
                continue
            name = c.get("name") or ""
            item = {k: c.get(k) for k in ("name", "domain", "path", "secure", "httpOnly", "expires")}
            if key_re.search(name):
                item["value"] = c.get("value")
            out["cookies"].append(item)
    except Exception as e:
        out["cookies_err"] = str(e)
    try:
        cdp.call("DOMStorage.enable")
        for is_local in (True, False):
            sid = {"securityOrigin": origin, "isLocalStorage": is_local}
            try:
                items = cdp.call("DOMStorage.getDOMStorageItems", {"storageId": sid}).get("entries") or []
            except Exception:
                continue
            bucket = out["local"] if is_local else out["session"]
            for pair in items:
                if not pair or len(pair) < 2:
                    continue
                k, v = pair[0], pair[1]
                if key_re.search(k) or (v and ("accessToken" in v or "refreshToken" in v or '"auth"' in v)):
                    bucket[k] = v
    except Exception as e:
        out["storage_err"] = str(e)
    return out


def looks_logged_in(url: str, dump: dict) -> bool:
    u = (url or "").lower()
    if any(x in u for x in ["/ide", "/chat", "/home", "/workspace", "app.codebuddy"]):
        if "login" not in u:
            return True
    blob = json.dumps(dump.get("local") or {}) + json.dumps(dump.get("session") or {})
    if "accessToken" in blob or "refreshToken" in blob:
        return True
    return False


def build_auth_artifact(dump: dict, email: str) -> dict | None:
    candidates = []
    for store in (dump.get("local") or {}, dump.get("session") or {}):
        for k, v in store.items():
            if not v:
                continue
            try:
                obj = json.loads(v)
            except Exception:
                continue
            candidates.append((k, obj))
    for k, obj in candidates:
        if isinstance(obj, dict) and isinstance(obj.get("auth"), dict) and obj["auth"].get("accessToken"):
            acc = obj.get("account") or {}
            if isinstance(acc, dict) and not acc.get("nickname"):
                acc["nickname"] = email
                obj["account"] = acc
            return obj
        if isinstance(obj, dict) and obj.get("accessToken"):
            return {
                "account": {"nickname": email, "type": "personal", "lastLogin": True},
                "auth": {
                    "accessToken": obj.get("accessToken"),
                    "refreshToken": obj.get("refreshToken") or "",
                    "tokenType": obj.get("tokenType") or "bearerToken",
                    "expiresAt": obj.get("expiresAt") or 0,
                    "refreshExpiresAt": obj.get("refreshExpiresAt") or 0,
                },
                "accounts": [{"nickname": email, "type": "personal", "lastLogin": True}],
                "allAccounts": [{"nickname": email, "type": "personal", "lastLogin": True}],
            }
    return None


def launch(acct_gmail: str, port: int, url: str, use_proxy: bool, profile_dir: Path | None = None) -> subprocess.Popen:
    ud = Path(profile_dir) if profile_dir else (GMAIL_PROFILES / acct_gmail / "profile")
    if not ud.exists():
        raise SystemExit(f"missing Donut profile: {ud}")
    subprocess.run(["pkill", "-f", f"user-data-dir={ud}"], check=False)
    time.sleep(0.8)
    bin_path = wayfern()
    env = dict(os.environ)
    env["DISPLAY"] = os.environ.get("DISPLAY") or ":0"
    env["XAUTHORITY"] = os.environ.get("XAUTHORITY") or "/run/user/1000/gdm/Xauthority"
    if not Path(env["XAUTHORITY"]).exists():
        env["XAUTHORITY"] = str(Path.home() / ".Xauthority")
    cmd = [
        str(bin_path),
        "--no-sandbox",
        "--disable-dev-shm-usage",
        "--ozone-platform=x11",
        f"--remote-debugging-port={port}",
        "--remote-debugging-address=127.0.0.1",
        "--remote-allow-origins=*",
        f"--user-data-dir={ud}",
        "--no-first-run",
        "--no-default-browser-check",
        "--hide-crash-restore-bubble",
        "--password-store=basic",
        "--use-mock-keychain",
        f"--wayfern-profile-label=CodeBuddy-{acct_gmail}",
        "--wayfern-entitlement-cache-dir=/home/ubuntu/.cache/DonutBrowser/wayfern-entitlements",
    ]
    if use_proxy:
        cmd.append(f"--proxy-server={PROXY}")
        # codebuddy.ai is reachable DIRECT but fails via US nodes; Google needs proxy
        cmd.append("--proxy-bypass-list=*.codebuddy.ai,*.codebuddy.com,*.workbuddy.ai,<local>")
    # Clash/curl respect no_proxy=*; Chromium may too — clear for login
    for k in ("no_proxy", "NO_PROXY", "http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"):
        env.pop(k, None)
    cmd.append(url)
    print(f"[*] launch Wayfern gmail={acct_gmail} port={port} proxy={use_proxy} profile={ud}")
    return subprocess.Popen(cmd, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def bind_page(port: int, prefer=()) -> tuple[dict, CDP]:
    tab = wait_tab(port, prefer=prefer)
    if not tab:
        raise RuntimeError("CDP not ready")
    cdp = CDP(tab["webSocketDebuggerUrl"])
    cdp.call("Page.enable")
    cdp.call("DOM.enable")
    cdp.call("Accessibility.enable")
    return tab, cdp


def resolve_profile_dir(pool_acct: str, gmail_id: str, override: str | None = None) -> Path:
    if override:
        return Path(override)
    live = load_json(POOL / "donut_live_profile_map.json", {})
    mapped = (live.get("profiles") or {}).get(pool_acct)
    if mapped and Path(mapped).exists():
        return Path(mapped)
    return GMAIL_PROFILES / gmail_id / "profile"


def login_one(
    pool_acct: str,
    port: int,
    keep_open: bool,
    use_proxy: bool,
    profile_dir: str | None = None,
) -> int:
    cfg = load_json(CONFIG, {"accounts": []})
    row = next((a for a in cfg.get("accounts", []) if a.get("name") == pool_acct), None)
    if not row:
        raise SystemExit(f"pool account not found: {pool_acct}")
    gmail_id = row["gmail_id"]
    email = row.get("email") or f"{gmail_id}@gmail.com"
    ud = resolve_profile_dir(pool_acct, gmail_id, profile_dir)

    launch(gmail_id, port, LOGIN_URL, use_proxy=use_proxy, profile_dir=ud)
    tab, cdp = bind_page(port)
    time.sleep(5)

    print("[*] CodeBuddy login: AX/DOM pierce (no Runtime.evaluate)")
    broker_href = None
    try:
        ret = pierce_click_login_google(cdp)
        if isinstance(ret, str) and ret.startswith("http"):
            broker_href = ret
    except Exception as e:
        print(f"[!] pierce flow err: {e}; trying AX labels")
        click_ax(cdp, ["登录", "同意", "使用 Google 登录", "Google"])

    # If still on codebuddy login after click, force-navigate broker href
    time.sleep(3)
    pages = list_pages(port)
    if broker_href and all("accounts.google" not in (p.get("url") or "") for p in pages):
        print(f"[*] navigate broker href")
        try:
            cdp.call("Page.navigate", {"url": broker_href})
        except Exception as e:
            print(f"[!] navigate warn: {e}")

    ok = False
    dump: dict = {}
    for i in range(90):
        time.sleep(2)
        pages = list_pages(port)
        urls = [(p.get("url") or "") for p in pages]
        print(f"[{i}] " + " | ".join(u[:100] for u in urls))

        # prefer google / codebuddy page
        prefer = ("accounts.google", "codebuddy.ai", "signin")
        best = None
        for key in prefer:
            for p in pages:
                if key in (p.get("url") or ""):
                    best = p
                    break
            if best:
                break
        if not best and pages:
            best = pages[0]
        if best and best.get("webSocketDebuggerUrl") != tab.get("webSocketDebuggerUrl"):
            try:
                cdp.close()
            except Exception:
                pass
            tab = best
            cdp = CDP(tab["webSocketDebuggerUrl"])
            try:
                cdp.call("Page.enable")
                cdp.call("DOM.enable")
                cdp.call("Accessibility.enable")
            except Exception as e:
                print(f"[!] rebind warn: {e}")

        url = (tab.get("url") or "")
        # OAuth steps with live Donut Google session
        try:
            if "challenge/pwd" in url:
                secrets = load_gmail_secrets(gmail_id)
                fill_password_if_needed(cdp, secrets.get("password") or "")
            elif "challenge" in url and ("totp" in url or "iap" in url):
                secrets = load_gmail_secrets(gmail_id)
                code = get_totp_code(secrets.get("totp") or "")
                if code:
                    click_ax_safe(cdp, ["验证码", "Enter code", "code"])
                    cdp.call("Input.insertText", {"text": code})
                    click_ax_safe(cdp, ["下一步", "Next", "验证", "Verify"])
            elif "accountchooser" in url:
                click_ax_safe(cdp, [email, gmail_id])
            else:
                click_ax_safe(
                    cdp,
                    [
                        email,
                        gmail_id,
                        "Continue",
                        "继续",
                        "Next",
                        "下一步",
                        "Allow",
                        "允许",
                        "Accept",
                        "同意",
                        "确认",
                    ],
                )
        except Exception as e:
            print(f"[!] oauth step warn: {e}")

        if "codebuddy.ai" in url and "accounts.google" not in url and "login" not in url.lower():
            try:
                dump = dump_storage_cdp(cdp)
                dump["url"] = url
            except Exception as e:
                dump = {"err": str(e), "url": url}
            if looks_logged_in(url, dump):
                ok = True
                break
        # also accept select/complete pages after oauth
        if "codebuddy.ai" in url and any(x in url for x in ("/login/select", "/register/user/complete", "/ide", "/home", "/chat")):
            try:
                dump = dump_storage_cdp(cdp)
                dump["url"] = url
            except Exception as e:
                dump = {"err": str(e), "url": url}
            if looks_logged_in(url, dump) or "accessToken" in json.dumps(dump):
                ok = True
                break
        if any("ERR_" in (p.get("title") or "") for p in pages):
            print("[!] browser error page detected (likely proxy/Google unreachable)")

    artifact = build_auth_artifact(dump, email) if ok else None
    home_auth = POOL / "homes" / pool_acct / "auth"
    home_auth.mkdir(parents=True, exist_ok=True)
    meta = {
        "pool_acct": pool_acct,
        "gmail_id": gmail_id,
        "email": email,
        "ok": ok,
        "profile_dir": str(ud),
        "final_url": (dump.get("url") if isinstance(dump, dict) else None),
        "local_keys": list((dump.get("local") or {}).keys()) if isinstance(dump, dict) else [],
        "session_keys": list((dump.get("session") or {}).keys()) if isinstance(dump, dict) else [],
        "cookie_names": [c.get("name") for c in (dump.get("cookies") or [])] if isinstance(dump, dict) else [],
        "has_artifact": bool(artifact),
        "method": "live_donut_profile_ax_dom",
        "ts": time.time(),
    }
    (home_auth / "login_meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n")

    st = load_json(STATUS, {"accounts": {}})
    if artifact:
        out = home_auth / "workbuddy-desktop-ai.info"
        out.write_text(json.dumps(artifact, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.chmod(out, 0o600)
        st.setdefault("accounts", {})[pool_acct] = {
            "state": "ok",
            "detail": f"web oauth artifact saved via {ud}",
            "updated": time.time(),
        }
        print(f"[✅] auth artifact written for {pool_acct}")
        rc = 0
    elif ok:
        st.setdefault("accounts", {})[pool_acct] = {
            "state": "web_logged_in_no_desktop_token",
            "detail": "CodeBuddy web session present; desktop auth artifact missing",
            "updated": time.time(),
        }
        print(f"[!] {pool_acct} web login likely ok, but no desktop auth JSON in storage")
        rc = 3
    else:
        st.setdefault("accounts", {})[pool_acct] = {
            "state": "pending_login",
            "detail": "oauth not completed (live donut profile path)",
            "updated": time.time(),
        }
        print(f"[!] {pool_acct} login not confirmed")
        rc = 1

    st["updated_at"] = time.time()
    save_json(STATUS, st)

    try:
        cdp.close()
    except Exception:
        pass
    if not keep_open:
        subprocess.run(["pkill", "-f", f"user-data-dir={ud}"], check=False)
    return rc


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("pool_acct")
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--keep-open", action="store_true")
    ap.add_argument("--no-proxy", action="store_true", help="omit --proxy-server (default uses 7890)")
    ap.add_argument("--profile-dir", default="", help="override Donut user-data-dir (live Google session)")
    x = ap.parse_args()
    port = x.port or (9900 + (abs(hash(x.pool_acct)) % 500))
    sys.exit(
        login_one(
            x.pool_acct,
            port,
            x.keep_open,
            use_proxy=not x.no_proxy,
            profile_dir=x.profile_dir or None,
        )
    )


if __name__ == "__main__":
    main()
