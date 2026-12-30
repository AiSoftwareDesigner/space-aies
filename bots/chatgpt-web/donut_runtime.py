#!/usr/bin/env python3
"""Donut/Wayfern CDP runtime for chatgptweb bot.

Wayfern (Donut) blocks Runtime.evaluate without a paid plan, so Playwright
connect_over_cdp cannot drive the existing evaluate-heavy ChatGPT class.
This module talks raw CDP (DOM / Accessibility / Input / Page) against the
persistent profile under chatgptweb_donut_profiles/acctN, started by
bin/launch_donut_chatgptweb.sh.

Env:
  CHATGPTWEB_BROWSER=donut|playwright   (web.py reads this; default donut)
  CHATGPTWEB_DONUT_PORT_BASE=9500       port = base + acct number
  CHATGPTWEB_DONUT_HOME=...             isolated HOME for Wayfern quota (ChatGPT-only 4 slots)
  CHATGPTWEB_MAX_BROWSERS=4             product-local concurrent ceiling
  CHATGPTWEB_PROXY / launch script      proxy http://127.0.0.1:7890
  DISPLAY=:0  XAUTHORITY=...            same as launch script
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import subprocess
import time
import urllib.request

try:
    import websocket
except ImportError:  # pragma: no cover
    websocket = None

DIR = os.path.dirname(os.path.abspath(__file__))
LAUNCH = os.path.join(DIR, "bin", "launch_donut_chatgptweb.sh")
DONUT_PROFILES = os.path.join(DIR, "chatgptweb_donut_profiles")
PORT_BASE = int(os.environ.get("CHATGPTWEB_DONUT_PORT_BASE", "9500"))


def browser_mode() -> str:
    v = (os.environ.get("CHATGPTWEB_BROWSER") or "donut").strip().lower()
    if v in {"patchright", "playwright", "profiles", "chrome", "system", "legacy"}:
        return "playwright"
    return "donut"


def acct_num(acct: str) -> int:
    m = re.search(r"(\d+)", acct or "")
    if not m:
        raise ValueError(f"cannot derive CDP port from acct={acct!r}")
    return int(m.group(1))


def cdp_port(acct: str) -> int:
    return PORT_BASE + acct_num(acct)


def donut_user_data_dir(acct: str) -> str:
    return os.path.join(DONUT_PROFILES, acct, "profile")


def cdp_ready(port: int, timeout: float = 0.8) -> dict | None:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=timeout) as r:
            return json.load(r)
    except Exception:
        return None


def list_tabs(port: int) -> list:
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=3) as r:
        return json.load(r)


import signal

LABEL_PREFIX = "chatgptweb-"
SLOT_LOCK = os.path.join(DIR, "profiles", ".donut-slot.lock")
MAX_BROWSERS = int(os.environ.get("CHATGPTWEB_MAX_BROWSERS", "4"))



def _display_alive(display: str, xauth: str = "") -> bool:
    env = dict(os.environ)
    env["DISPLAY"] = display
    if xauth:
        env["XAUTHORITY"] = xauth
    try:
        r = subprocess.run(
            ["xdpyinfo"],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=3,
        )
        return r.returncode == 0
    except Exception:
        return False


def _pick_display(env: dict) -> tuple[str, str]:
    """Prefer the service DISPLAY if alive; else fall back to long-lived Xvfb :99.

    2026-11-11: gdm :0 briefly vanished → chrome "Missing X server" → acct4 DonutBusy,
    sticky thread stuck on error. Xvfb :99 stayed up the whole time.
    """
    xauth = env.get("XAUTHORITY") or "/run/user/1000/gdm/Xauthority"
    candidates = []
    cur = (env.get("DISPLAY") or "").strip()
    if cur:
        candidates.append(cur)
    for d in (":0", ":99"):
        if d not in candidates:
            candidates.append(d)
    for d in candidates:
        if d == ":99":
            if _display_alive(":99", ""):
                return ":99", ""
            continue
        if _display_alive(d, xauth):
            return d, xauth
    return (cur or ":99"), ("" if (cur or ":99") == ":99" else xauth)


class DonutBusy(RuntimeError):
    """Bounded admission failed. Never evict another browser to satisfy it."""


def _wayfern_roots():
    """Root Wayfern chrome processes only (skip --type= children)."""
    try:
        out = subprocess.check_output(["ps", "-eo", "pid,args"], text=True, errors="replace")
    except Exception:
        return []
    rows = []
    for line in out.splitlines():
        line = line.strip()
        if not line:
            continue
        pid_s, _, rest = line.partition(" ")
        if not pid_s.isdigit():
            continue
        if "wayfern" not in rest and "--wayfern-profile-label=" not in rest:
            continue
        args = rest.split()
        if any(a.startswith("--type=") for a in args):
            continue
        rows.append((int(pid_s), args))
    return rows


def _is_product(args) -> bool:
    label = "--wayfern-profile-label=" + LABEL_PREFIX
    return any(
        a.startswith(label) or (a.startswith("--user-data-dir=") and DONUT_PROFILES in a)
        for a in args
    )


def _is_keep(args, acct: str) -> bool:
    label = "--wayfern-profile-label=" + LABEL_PREFIX + acct
    ud = "--user-data-dir=" + donut_user_data_dir(acct)
    return any(a == label or a == ud for a in args)


def _clear_singleton(ud: str) -> None:
    for name in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
        path = os.path.join(ud, name)
        try:
            if os.path.lexists(path):
                os.unlink(path)
        except Exception:
            pass


def stop_donut(acct: str, log=None) -> None:
    """Kill this account's Wayfern window. Path is the Donut profile, not profiles/."""
    ud = donut_user_data_dir(acct)
    killed = []
    for pid, args in _wayfern_roots():
        if not _is_keep(args, acct):
            continue
        try:
            os.kill(pid, signal.SIGKILL)
            killed.append(pid)
        except ProcessLookupError:
            pass
        except Exception as e:
            if log:
                log.warning("stop_donut pid=%s: %s", pid, e)
    subprocess.run(
        ["pkill", "-9", "-f", "--", "--user-data-dir=" + ud],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    _clear_singleton(ud)
    if log and killed:
        log.info("stopped donut acct=%s pids=%s", acct, killed)


def release_other_donut_slots(keep_acct: str, log=None):
    """Compatibility stub: multi-open warm_slots policy never kills sibling ChatGPT windows."""
    if log:
        log.info("release_other_donut_slots ignored keep=%s (warm_slots multi-open)", keep_acct)
    return []


def _find_idle_product_account(exclude_acct: str) -> str | None:
    for pid, args in _wayfern_roots():
        if not _is_product(args):
            continue
        cand_acct = None
        for a in args:
            if a.startswith("--wayfern-profile-label=" + LABEL_PREFIX):
                cand_acct = a.split("=", 1)[1][len(LABEL_PREFIX):]
                break
            elif a.startswith("--user-data-dir="):
                cand_acct = a.split("/")[-2]
                break
        if not cand_acct or cand_acct == exclude_acct:
            continue
        lk_path = os.path.join(DIR, "profiles", cand_acct + ".lock")
        if os.path.exists(lk_path):
            try:
                with open(lk_path, "a") as f:
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    fcntl.flock(f, fcntl.LOCK_UN)
                    return cand_acct
            except (OSError, IOError):
                continue
        else:
            return cand_acct
    return None


def ensure_donut(acct: str, log=None, force_restart: bool = False) -> int:
    """Ensure one Wayfern window for this account inside ChatGPT's isolated 4-slot HOME.

    Does NOT kill sibling chatgptweb browsers unless capacity is full and an idle browser can be evicted.
    """
    if force_restart:
        raise DonutBusy("destructive restart disabled; refuse force_restart")
    port = cdp_port(acct)
    ud = donut_user_data_dir(acct)
    os.makedirs(ud, mode=0o700, exist_ok=True)
    os.makedirs(os.path.dirname(SLOT_LOCK), exist_ok=True)
    with open(SLOT_LOCK, "a") as slot:
        fcntl.flock(slot, fcntl.LOCK_EX)
        try:
            info = cdp_ready(port)
            if info:
                if log:
                    log.info("donut already up acct=%s port=%s browser=%s", acct, port, info.get("Browser"))
                return port
            # If this profile already has a browser on another port, refuse replacement.
            for pid, args in _wayfern_roots():
                if _is_keep(args, acct):
                    raise DonutBusy(f"account {acct} already has a browser; refusing replacement")
            product = [r for r in _wayfern_roots() if _is_product(r[1])]
            if len(product) >= MAX_BROWSERS:
                idle = _find_idle_product_account(acct)
                if idle:
                    if log:
                        log.info("chatgpt browser capacity full (%d/%d); evicting idle %s", len(product), MAX_BROWSERS, idle)
                    stop_donut(idle, log=log)
                    product = [r for r in _wayfern_roots() if _is_product(r[1])]
                if len(product) >= MAX_BROWSERS:
                    raise DonutBusy("chatgpt isolated browser capacity full")
            if not os.path.isfile(LAUNCH) or not os.access(LAUNCH, os.X_OK):
                raise RuntimeError(f"missing launch script: {LAUNCH}")
            env = dict(os.environ)
            disp, xauth = _pick_display(env)
            env["DISPLAY"] = disp
            if xauth:
                env["XAUTHORITY"] = xauth
            else:
                env.pop("XAUTHORITY", None)
            if log:
                log.info("donut display acct=%s DISPLAY=%s", acct, disp)
            if log:
                log.info("starting donut acct=%s port=%s ud=%s", acct, port, ud)
            proc = subprocess.run(
                ["bash", LAUNCH, acct, str(port)],
                cwd=DIR,
                env=env,
                capture_output=True,
                text=True,
                timeout=90,
            )
            if proc.returncode != 0:
                raise DonutBusy(
                    f"launch_donut failed rc={proc.returncode} out={proc.stdout[-500:]} err={proc.stderr[-500:]}"
                )
            info = cdp_ready(port, timeout=2.0)
            if not info:
                raise DonutBusy(f"donut cdp not ready after launch acct={acct} port={port}")
            if log:
                log.info("donut ready acct=%s port=%s browser=%s", acct, port, info.get("Browser"))
            return port
        finally:
            fcntl.flock(slot, fcntl.LOCK_UN)


class CDP:
    def __init__(self, wsurl: str, timeout: float = 90):
        if websocket is None:
            raise RuntimeError("websocket-client required for Donut CDP runtime")
        self.ws = websocket.create_connection(wsurl, timeout=timeout)
        self.mid = 1

    def call(self, method: str, params: dict | None = None, timeout: float = 90):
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


def _nm(n) -> str:
    v = n.get("name")
    return v.get("value", "") if isinstance(v, dict) else str(v or "")


def _role(n) -> str:
    v = n.get("role")
    return v.get("value", "") if isinstance(v, dict) else str(v or "")


def pick_page_tab(port: int, prefer=("chatgpt.com", "auth", "login")) -> dict:
    tabs = list_tabs(port)
    for key in prefer:
        for t in tabs:
            if t.get("type") != "page":
                continue
            u = t.get("url", "")
            if key in u and not u.startswith("chrome://"):
                return t
    for t in tabs:
        u = t.get("url", "")
        if t.get("type") == "page" and u not in ("about:blank",) and not u.startswith("chrome://"):
            return t
    for t in tabs:
        if t.get("type") == "page":
            return t
    raise RuntimeError("no CDP page target")


class DonutSession:
    """One CDP attachment to a running Donut/Wayfern for a single account."""

    def __init__(self, acct: str, port: int, log=None):
        self.acct = acct
        self.port = port
        self.log = log
        self.cdp = None
        self.target_id = None
        self._attach()

    def _attach(self):
        if self.cdp:
            try:
                self.cdp.close()
            except Exception:
                pass
        tab = pick_page_tab(self.port)
        self.target_id = tab.get("id")
        self.cdp = CDP(tab["webSocketDebuggerUrl"])
        self.cdp.call("Page.enable")
        self.cdp.call("DOM.enable")
        self.cdp.call("Accessibility.enable")
        try:
            self.cdp.call("Network.enable")
        except Exception:
            pass

    def reattach(self):
        self._attach()

    def close(self):
        if self.cdp:
            try:
                self.cdp.close()
            except Exception:
                pass
        self.cdp = None

    @property
    def url(self) -> str:
        try:
            tab = pick_page_tab(self.port)
            return tab.get("url") or ""
        except Exception:
            return ""

    def title(self) -> str:
        try:
            tab = pick_page_tab(self.port)
            return tab.get("title") or ""
        except Exception:
            return ""

    def goto(self, url: str, timeout_ms: int = 60000):
        assert self.cdp
        want_path = ""
        if "://" in url:
            after_scheme = url.split("://", 1)[1]
            if "/" in after_scheme:
                want_path = "/" + after_scheme.split("/", 1)[1].split("?", 1)[0].strip("/")
        try:
            self.cdp.call("Page.navigate", {"url": url}, timeout=max(10, timeout_ms / 1000))
        except Exception as e:
            if self.log:
                self.log.warning("Page.navigate: %s", e)
        time.sleep(1.2)
        deadline = time.time() + timeout_ms / 1000
        while time.time() < deadline:
            try:
                self.reattach()
                u = self.url
                matched = (
                    url.rstrip("/") in u.rstrip("/")
                    or (bool(want_path and want_path != "/") and want_path in u)
                    or ((not want_path or want_path == "/") and "chatgpt.com" in u and "/settings/" not in u)
                    or "/auth/login" in u
                    or "chrome-error" in u
                )
                if u and u != "about:blank" and matched:
                    return
            except Exception:
                pass
            time.sleep(0.5)
        self.reattach()

    def ax_nodes(self) -> list:
        assert self.cdp
        try:
            return self.cdp.call("Accessibility.getFullAXTree").get("nodes", [])
        except Exception:
            self.reattach()
            return self.cdp.call("Accessibility.getFullAXTree").get("nodes", [])

    def click_ax(self, want_name: str, want_roles=("button", "link", "textbox", "text field")) -> bool:
        assert self.cdp
        for n in self.ax_nodes():
            if n.get("ignored"):
                continue
            name = _nm(n).strip()
            role = _role(n).lower()
            if name.lower() == want_name.lower() and role in [x.lower() for x in want_roles]:
                backend = n.get("backendDOMNodeId")
                if not backend:
                    continue
                box = self.cdp.call("DOM.getBoxModel", {"backendNodeId": backend})
                content = box["model"]["content"]
                xs, ys = content[0::2], content[1::2]
                cx, cy = sum(xs) / 4, sum(ys) / 4
                self.cdp.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": cx, "y": cy})
                self.cdp.call(
                    "Input.dispatchMouseEvent",
                    {"type": "mousePressed", "x": cx, "y": cy, "button": "left", "clickCount": 1},
                )
                self.cdp.call(
                    "Input.dispatchMouseEvent",
                    {"type": "mouseReleased", "x": cx, "y": cy, "button": "left", "clickCount": 1},
                )
                return True
        return False

    def click_selector(self, css: str) -> bool:
        assert self.cdp
        self.cdp.call("DOM.getDocument", {"depth": 1})
        sr = self.cdp.call("DOM.performSearch", {"query": css})
        n = int(sr.get("resultCount") or 0)
        if n <= 0:
            return False
        nodes = self.cdp.call(
            "DOM.getSearchResults", {"searchId": sr["searchId"], "fromIndex": max(0, n - 1), "toIndex": n}
        )
        nid = (nodes.get("nodeIds") or [None])[0]
        if not nid:
            return False
        try:
            box = self.cdp.call("DOM.getBoxModel", {"nodeId": nid})
        except Exception:
            return False
        content = box["model"]["content"]
        xs, ys = content[0::2], content[1::2]
        cx, cy = sum(xs) / 4, sum(ys) / 4
        self.cdp.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": cx, "y": cy})
        self.cdp.call(
            "Input.dispatchMouseEvent",
            {"type": "mousePressed", "x": cx, "y": cy, "button": "left", "clickCount": 1},
        )
        self.cdp.call(
            "Input.dispatchMouseEvent",
            {"type": "mouseReleased", "x": cx, "y": cy, "button": "left", "clickCount": 1},
        )
        return True

    def focus_composer(self) -> bool:
        for label in ("Ask ChatGPT", "Message ChatGPT", "给 ChatGPT 发送消息", "发送消息"):
            if self.click_ax(label, want_roles=("textbox", "text field", "combobox", "searchbox")):
                return True
        for css in (
            'div[contenteditable="true"].ProseMirror',
            "div#prompt-textarea",
            'div[contenteditable="true"]',
            "textarea#prompt-textarea",
            "textarea",
        ):
            if self.click_selector(css):
                return True
        return False

    def has_composer(self) -> bool:
        for n in self.ax_nodes():
            role = _role(n).lower()
            name = _nm(n).lower()
            if role in ("textbox", "text field", "combobox", "searchbox") and (
                "chatgpt" in name or "message" in name or "ask" in name or "发送" in name or "消息" in name
            ):
                return True
        assert self.cdp
        try:
            self.cdp.call("DOM.getDocument", {"depth": 1})
            for css in ('div[contenteditable="true"]', "textarea#prompt-textarea", "div#prompt-textarea"):
                sr = self.cdp.call("DOM.performSearch", {"query": css})
                if int(sr.get("resultCount") or 0) > 0:
                    return True
        except Exception:
            pass
        return False

    def composer_text(self) -> str:
        """Donut-native composer readback (AX first, CDP evaluate fallback).

        Distinct from Playwright `ChatGPTWeb.composer_text` — callers must not
        substitute one for the other when proving pre-send input_verified.
        """
        try:
            for n in self.ax_nodes():
                role = _role(n).lower()
                name = _nm(n)
                low = name.lower()
                if role not in ("textbox", "text field", "combobox", "searchbox"):
                    continue
                if not (
                    "chatgpt" in low
                    or "message" in low
                    or "ask" in low
                    or "发送" in name
                    or "消息" in name
                    or "prompt" in low
                ):
                    continue
                val = n.get("value")
                if isinstance(val, dict):
                    return str(val.get("value") or "")
                if val is not None:
                    return str(val)
        except Exception:
            pass
        assert self.cdp
        try:
            # ProseMirror often exposes text via DOM, not AX value.
            r = self.cdp.call(
                "Runtime.evaluate",
                {
                    "expression": """(() => {
                      const vis = e => !!e && !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
                      const sels = ['div[contenteditable="true"].ProseMirror', 'div#prompt-textarea',
                                    'textarea#prompt-textarea', '#pending-home-input', 'textarea'];
                      for (const s of sels) {
                        for (const el of document.querySelectorAll(s)) {
                          if (!vis(el)) continue;
                          if (el.closest('main [data-testid^="conversation-turn"], article, [data-message-author-role]')) continue;
                          const t = (el.innerText || el.value || '').trim();
                          if (t) return t;
                        }
                      }
                      return '';
                    })()""",
                    "returnByValue": True,
                },
            )
            return str(((r or {}).get("result") or {}).get("value") or "")
        except Exception:
            return ""

    def clear_and_type(self, text: str):
        assert self.cdp
        self.cdp.call(
            "Input.dispatchKeyEvent",
            {"type": "keyDown", "key": "a", "code": "KeyA", "modifiers": 2, "windowsVirtualKeyCode": 65},
        )
        self.cdp.call(
            "Input.dispatchKeyEvent",
            {"type": "keyUp", "key": "a", "code": "KeyA", "modifiers": 2, "windowsVirtualKeyCode": 65},
        )
        self.cdp.call(
            "Input.dispatchKeyEvent",
            {"type": "keyDown", "key": "Backspace", "code": "Backspace", "windowsVirtualKeyCode": 8},
        )
        self.cdp.call(
            "Input.dispatchKeyEvent",
            {"type": "keyUp", "key": "Backspace", "code": "Backspace", "windowsVirtualKeyCode": 8},
        )
        if text:
            step = 800
            for i in range(0, len(text), step):
                self.cdp.call("Input.insertText", {"text": text[i : i + step]})

    def click_send(self) -> bool:
        for label in ("Send prompt", "Send", "发送", "提交"):
            if self.click_ax(label, want_roles=("button",)):
                return True
        for css in (
            "button[data-testid='send-button']",
            "button[aria-label*='Send' i]",
            "button[aria-label*='发送']",
        ):
            if self.click_selector(css):
                return True
        # Enter is a last-resort keystroke only. It must NOT report success:
        # AX/CSS miss + Enter proves neither composer submit nor a new bubble.
        # Callers must confirm delivery via message/count increment (+ Slack ok/ts).
        # Verified 2026-11-22: Enter path always returns False (no DELIVERED false-positive).
        assert self.cdp
        self.cdp.call(
            "Input.dispatchKeyEvent",
            {"type": "keyDown", "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13},
        )
        self.cdp.call(
            "Input.dispatchKeyEvent",
            {"type": "keyUp", "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13},
        )
        return False

    def body_text(self, limit: int = 4000) -> str:
        html = self.body_html()
        t = re.sub(r"<script[\s\S]*?</script>", " ", html, flags=re.I)
        t = re.sub(r"<style[\s\S]*?</style>", " ", t, flags=re.I)
        t = re.sub(r"<[^>]+>", " ", t)
        t = re.sub(r"\s+", " ", t)
        return t[:limit]

    def body_html(self) -> str:
        assert self.cdp
        try:
            self.cdp.call("DOM.getDocument", {"depth": 1})
            sr = self.cdp.call("DOM.performSearch", {"query": "body"})
            if int(sr.get("resultCount") or 0) <= 0:
                return ""
            nodes = self.cdp.call(
                "DOM.getSearchResults", {"searchId": sr["searchId"], "fromIndex": 0, "toIndex": 1}
            )
            nid = (nodes.get("nodeIds") or [None])[0]
            if not nid:
                return ""
            return self.cdp.call("DOM.getOuterHTML", {"nodeId": nid}).get("outerHTML") or ""
        except Exception as e:
            if self.log:
                self.log.warning("body_html failed: %s", e)
            try:
                self.reattach()
            except Exception:
                pass
            return ""

    def stop_visible(self) -> bool:
        for n in self.ax_nodes():
            role = _role(n).lower()
            name = _nm(n).lower()
            if role == "button" and ("stop" in name or "停止" in name):
                return True
        assert self.cdp
        try:
            self.cdp.call("DOM.getDocument", {"depth": 1})
            for css in (
                "button[data-testid='stop-button']",
                "button[aria-label*='Stop']",
                "button[aria-label*='停止']",
            ):
                sr = self.cdp.call("DOM.performSearch", {"query": css})
                if int(sr.get("resultCount") or 0) > 0:
                    return True
        except Exception:
            pass
        return False

    def assistant_html(self) -> tuple:
        selectors = [
            "[data-markdown-text-style='assistant-message']",
            "[data-content-search-unit-key*='assistant']",
            "div[data-message-author-role='assistant'] .markdown",
            "article div[data-message-author-role='assistant'] .markdown",
            "div[data-message-author-role='assistant']",
            "[data-message-author-role='assistant']",
        ]
        assert self.cdp
        self.cdp.call("DOM.getDocument", {"depth": 1})
        for css in selectors:
            try:
                sr = self.cdp.call("DOM.performSearch", {"query": css})
            except Exception:
                continue
            n = int(sr.get("resultCount") or 0)
            if n <= 0:
                continue
            nodes = self.cdp.call(
                "DOM.getSearchResults", {"searchId": sr["searchId"], "fromIndex": n - 1, "toIndex": n}
            )
            nid = (nodes.get("nodeIds") or [None])[0]
            if not nid:
                continue
            html = self.cdp.call("DOM.getOuterHTML", {"nodeId": nid}).get("outerHTML") or ""
            return n, html
        return 0, ""

    def user_count(self) -> int:
        assert self.cdp
        try:
            self.cdp.call("DOM.getDocument", {"depth": 1})
            sr = self.cdp.call("DOM.performSearch", {"query": "[data-message-author-role='user']"})
            return int(sr.get("resultCount") or 0)
        except Exception:
            return 0

    def snapshot(self) -> dict:
        url = self.url
        title = self.title()
        body = self.body_text(4000)
        count, html = self.assistant_html()
        uc = self.user_count()
        signin = bool(re.search(r"(log in|sign in|登录)", body, re.I)) or bool(re.search(r"/auth/login", url))
        if not signin:
            for n in self.ax_nodes():
                if _role(n).lower() in ("button", "link") and re.search(r"^(log in|sign in|登录)$", _nm(n), re.I):
                    signin = True
                    break
        switched = bool(
            re.search(
                r"(你的账户已切换|账户已切换|account has been switched|Please resend your message|请重新发送消息)",
                body,
                re.I,
            )
        )
        pagerr = url.startswith("chrome-error") or "chromewebdata" in url
        limit = bool(
            re.search(
                r"(升级即可使用高级模型|你正在使用 ChatGPT 免费版|You.?ve reached your limit|limit will reset|upgrade to Plus)",
                body,
                re.I,
            )
        )
        return {
            "url": url,
            "title": title,
            "count": count,
            "user_count": uc,
            "html": html,
            "stop": self.stop_visible(),
            "signin": signin,
            "switched": switched,
            "pagerr": pagerr,
            "limit": limit,
            "body": body,
        }


class DonutBox:
    """Tiny stand-in so open() can return a truthy box without Playwright locators."""

    def count(self):
        return 1

    @property
    def last(self):
        return self

    def is_visible(self):
        return True

    def click(self, timeout=3000, force=True):
        return True

    def fill(self, text, timeout=None, force=True):
        return True
