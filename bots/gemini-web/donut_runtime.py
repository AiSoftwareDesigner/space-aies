#!/usr/bin/env python3
"""Donut/Wayfern CDP runtime for geminiweb bot.

Wayfern (Donut) blocks Runtime.evaluate without a paid plan, so Playwright
connect_over_cdp cannot drive the existing evaluate-heavy Gemini class.
This module talks raw CDP (DOM / Accessibility / Input / Page) against the
persistent profile under geminiweb_donut_profiles/acctN, started by
bin/launch_donut_geminiweb.sh.

Env:
  GEMINIWEB_BROWSER=donut|playwright   (web.py reads this; default playwright until unit sets donut)
  GEMINIWEB_DONUT_PORT_BASE=9600       port = base + acct number
  GEMINIWEB_DONUT_HOME=...             isolated HOME for Wayfern quota (Gemini-only 4 slots)
  GEMINIWEB_PROXY / launch script      proxy http://127.0.0.1:7890
  DISPLAY=:0  XAUTHORITY=...            same as launch script
"""
from __future__ import annotations
import html as html_lib

import fcntl
import json
import os
import re
import subprocess
import time
import urllib.request
from pathlib import Path

try:
    import websocket
except ImportError:  # pragma: no cover
    websocket = None

DIR = os.path.dirname(os.path.abspath(__file__))
LAUNCH = os.path.join(DIR, "bin", "launch_donut_geminiweb.sh")
DONUT_PROFILES = os.path.join(DIR, "geminiweb_donut_profiles")
PORT_BASE = int(os.environ.get("GEMINIWEB_DONUT_PORT_BASE", "9600"))


def browser_mode() -> str:
    v = (os.environ.get("GEMINIWEB_BROWSER") or "playwright").strip().lower()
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
import threading
import socket

LABEL_PREFIX = "geminiweb-"
SLOT_LOCK = os.path.join(DIR, "profiles", ".donut-slot.lock")
# Per-product ceiling inside Gemini's isolated Wayfern HOME (not machine-wide across ChatGPT).
MAX_BROWSERS = int(os.environ.get("GEMINIWEB_MAX_BROWSERS", "8"))
WAIT_SECONDS = 180.0


class DonutBusy(RuntimeError):
    """Bounded admission failed. Never evict another browser to satisfy it."""


def _read_cmdline(pid):
    """Return argv list for pid. Wayfern often packs the whole chrome command into argv[0]."""
    with open(f"/proc/{pid}/cmdline", "rb") as f:
        raw = [a.decode(errors="replace") for a in f.read().split(b"\0") if a]
    return _normalize_cmdline(raw)


def _normalize_cmdline(args):
    """Normalize /proc cmdline into discrete argv tokens.

    Wayfern root/child chromes on this host frequently expose a single cmdline
    field: `/.../wayfern/.../chrome --no-sandbox --user-data-dir=... url`.
    Admission used to require basename(args[0]) == "chrome" and separate
    --flag argv entries, so healthy browsers were invisible and CDP ports were
    mislabeled "unverified".
    """
    if not args:
        return []
    if len(args) == 1 and " " in args[0] and "/wayfern/" in args[0] and "/chrome" in args[0]:
        return args[0].split()
    return list(args)


def _is_wayfern_chrome(args):
    if not args:
        return False
    exe = args[0]
    return "/wayfern/" in exe and os.path.basename(exe) == "chrome"


def _arg(args, name):
    args = _normalize_cmdline(args)
    for i, a in enumerate(args):
        if a.startswith(name + "="):
            return a.split("=", 1)[1]
        if a == name and i + 1 < len(args):
            return args[i + 1]
    return None


def _wayfern_roots():
    rows = []
    try:
        entries = os.listdir("/proc")
    except OSError as e:
        raise DonutBusy("cannot inventory browser capacity") from e
    for pid in entries:
        if not pid.isdigit():
            continue
        try:
            args = _read_cmdline(pid)
            if not _is_wayfern_chrome(args):
                continue
            if any(a.startswith("--type=") for a in args):
                continue
            rows.append((int(pid), args))
        except FileNotFoundError:
            continue
        except PermissionError as e:
            # Hidden processes mean capacity cannot safely be assumed available.
            raise DonutBusy("browser inventory permission denied") from e
        except ProcessLookupError:
            continue
    return rows


def _is_product(args):
    args = _normalize_cmdline(args)
    label = "--wayfern-profile-label=" + LABEL_PREFIX
    if any(a.startswith(label) for a in args):
        return True
    ud = _arg(args, "--user-data-dir")
    return bool(ud and os.path.commonpath([os.path.realpath(ud), os.path.realpath(DONUT_PROFILES)]) == os.path.realpath(DONUT_PROFILES))


def _is_keep(args, acct):
    args = _normalize_cmdline(args)
    label = "--wayfern-profile-label=" + LABEL_PREFIX + acct
    if any(a == label for a in args):
        return True
    ud = _arg(args, "--user-data-dir")
    return bool(ud and os.path.realpath(ud) == os.path.realpath(donut_user_data_dir(acct)))


def _identity(pid):
    try:
        with open(f"/proc/{pid}/stat") as f:
            # comm can contain spaces or parentheses; starttime is field22.
            tail = f.read().rsplit(")", 1)[1].split()
        args = _read_cmdline(pid)
        return tail[19], args
    except (OSError, IndexError):
        return None


def _bounded_lock(file, deadline, what):
    while True:
        try:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            if time.monotonic() >= deadline:
                raise DonutBusy(f"{what}: busy; admission deadline exceeded")
            time.sleep(min(.05, max(0, deadline - time.monotonic())))


_turn_local = threading.local()


class AccountTurn:
    """Cross-process full-turn lock, reentrant only on the same calling thread."""
    def __init__(self, acct, timeout=WAIT_SECONDS):
        if not re.fullmatch(r"acct\d+", acct):
            raise ValueError("invalid account identifier")
        self.path = os.path.join(DIR, "profiles", acct + ".turn.lock")
        self.timeout = timeout

    def __enter__(self):
        if getattr(_turn_local, "pid", None) != os.getpid():
            for inherited in getattr(_turn_local, "held", {}).values():
                inherited[0].close()  # child fd only; parent's flock remains held
            _turn_local.held = {}
            _turn_local.pid = os.getpid()
        held = getattr(_turn_local, "held", None)
        if held is None:
            held = _turn_local.held = {}
        if self.path in held:
            held[self.path][1] += 1
        else:
            os.makedirs(os.path.dirname(self.path), mode=0o700, exist_ok=True)
            f = open(self.path, "a")
            try:
                _bounded_lock(f, time.monotonic() + self.timeout, "whole account turn")
            except BaseException:
                f.close()
                raise
            held[self.path] = [f, 1]
        return self

    def __exit__(self, *exc):
        entry = _turn_local.held[self.path]
        entry[1] -= 1
        if not entry[1]:
            entry[0].close()
            del _turn_local.held[self.path]


class DonutLease:
    """Account exclusivity for the whole callback; kernel locks recover on process exit.

    The global lock covers inventory AND launch, not inference. Owned browsers are
    gracefully closed at callback end; attached pre-existing browsers are never killed.
    """
    def __init__(self, acct, log=None, timeout=WAIT_SECONDS):
        if not re.fullmatch(r"acct\d+", acct):
            raise ValueError("invalid Gemini account identifier")
        self.acct, self.log = acct, log
        self.deadline = time.monotonic() + max(0, timeout)
        self.account_file = None
        self.owned = None
        self.closed = False
        self.creator_pid = os.getpid()

    def _remember(self, output):
        if isinstance(output, bytes):
            output = output.decode(errors="replace")
        m = re.search(r"started pid=(\d+) start_ticks=(\d+)", output or "")
        if m:
            pid = int(m[1]); ident = _identity(pid)
            if ident and ident[0] == m[2] and _is_wayfern_chrome(ident[1]) and _is_keep(ident[1], self.acct):
                self.owned = (pid, ident[0])

    def start(self):
        try:
            os.makedirs(os.path.dirname(SLOT_LOCK), mode=0o700, exist_ok=True)
            self.account_file = open(os.path.join(DIR, "profiles", self.acct + ".lock"), "a")
            _bounded_lock(self.account_file, self.deadline, "account " + self.acct)
            port = cdp_port(self.acct)
            while True:
                with open(SLOT_LOCK, "a") as slot:
                    _bounded_lock(slot, self.deadline, "browser capacity")
                    roots = _wayfern_roots()
                    mine = [(pid, args) for pid, args in roots if _is_keep(args, self.acct)]
                    if mine:
                        if len(mine) == 1 and _arg(mine[0][1], "--remote-debugging-port") == str(port) and cdp_ready(port):
                            return port
                        reason = "existing account browser not ready; refusing to replace it"
                    elif cdp_ready(port):
                        raise DonutBusy("CDP port belongs to an unverified browser")
                    elif len([r for r in roots if _is_product(r[1])]) >= MAX_BROWSERS:
                        reason = "gemini isolated browser capacity full"
                    else:
                        if not os.path.isfile(LAUNCH):
                            raise RuntimeError("missing Gemini Donut launcher")
                        remaining = self.deadline - time.monotonic()
                        if remaining <= 0:
                            raise DonutBusy("launch admission deadline exceeded")
                        try:
                            proc = subprocess.run(["bash", LAUNCH, self.acct, str(port)], cwd=DIR,
                                env=dict(os.environ), capture_output=True, text=True, timeout=min(remaining, 25))
                            self._remember(proc.stdout)
                        except subprocess.TimeoutExpired as e:
                            self._remember(e.stdout)
                            raise DonutBusy("Donut launch deadline exceeded") from e
                        if proc.returncode:
                            raise DonutBusy(f"Donut launch failed rc={proc.returncode}; no browser was evicted")
                        if not self.owned or not cdp_ready(port):
                            raise RuntimeError("launched browser identity/CDP could not be verified")
                        if self.log:
                            self.log.info("donut lease started acct=%s pid=%s port=%s", self.acct, self.owned[0], port)
                        return port
                if time.monotonic() >= self.deadline:
                    raise DonutBusy(reason + "; admission deadline exceeded")
                time.sleep(min(.1, max(0, self.deadline - time.monotonic())))
        except BaseException:
            self.close()
            raise

    def close(self):
        if self.closed:
            return
        self.closed = True
        try:
            # keep_alive / disowned leases must not SIGTERM pool browsers.
            if self.owned and self.creator_pid == os.getpid() and not getattr(self, "keep_alive", False):
                pid, start = self.owned
                # pidfd makes the signal immune to PID reuse. No pkill/SIGKILL or
                # Singleton deletion; if pidfds are unavailable, fail closed.
                fd = None
                try:
                    fd = os.pidfd_open(pid)
                    ident = _identity(pid)
                    if ident and ident[0] == start and _is_keep(ident[1], self.acct):
                        signal.pidfd_send_signal(fd, signal.SIGTERM)
                        import select
                        select.select([fd], [], [], 3.0)
                except (OSError, AttributeError):
                    if self.log:
                        self.log.warning("owned browser cleanup unavailable acct=%s pid=%s; no broad kill attempted", self.acct, pid)
                finally:
                    if fd is not None:
                        os.close(fd)
        finally:
            if self.account_file:
                self.account_file.close()  # flock releases even on failures
                self.account_file = None


def ensure_donut(acct, log=None, force_restart=False, *, lease=None):
    if force_restart or lease is None or lease.acct != acct:
        raise DonutBusy("explicit account lease required; destructive restart is disabled")
    return lease.start()


def stop_donut(acct, log=None):
    # Legacy reset callers may race active work. Only DonutLease.close owns a PID.
    if log:
        log.info("unowned stop ignored acct=%s; browser lifecycle is lease-owned", acct)


def release_other_donut_slots(keep_acct, log=None):
    # Compatibility only: a different account is NEVER a reclaimable slot.
    return []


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


def pick_page_tab(port: int, prefer=("gemini.google", "accounts.google", "auth", "login", "ServiceLogin")) -> dict:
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
        try:
            self.cdp.call("Page.navigate", {"url": url}, timeout=max(10, timeout_ms / 1000))
        except Exception as e:
            if self.log:
                self.log.warning("Page.navigate: %s", e)
        time.sleep(1.2)
        deadline = time.time() + timeout_ms / 1000
        want_app = "/app" in (url or "")
        while time.time() < deadline:
            try:
                self.reattach()
                u = self.url
                if u and u != "about:blank":
                    reached = (
                        url.rstrip("/") in u.rstrip("/")
                        or ("/app" in u if want_app else "gemini.google" in u)
                        or "accounts.google" in u
                        or "sorry/index" in u
                        or "chrome-error" in u
                    )
                    if reached:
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
        if (max(xs) - min(xs)) < 2 or (max(ys) - min(ys)) < 2:
            return False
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
        for label in (
            "问问 Gemini", "Ask Gemini", "Frag Gemini", "为 Gemini 输入提示",
            "Enter a prompt for Gemini", "Einen Prompt für Gemini eingeben",
            "Prompt", "给 Gemini 发送消息", "Nhập câu lệnh cho Gemini", "Nhập câu lệnh", "Hỏi Gemini",
        ):
            if self.click_ax(label, want_roles=("textbox", "text field", "combobox", "searchbox")):
                return True
        # partial AX match for Gemini compose
        for n in self.ax_nodes():
            role = _role(n).lower()
            name = _nm(n)
            if role in ("textbox", "text field", "combobox", "searchbox") and (
                "Gemini" in name or "gemini" in name.lower() or "提示" in name or "Prompt" in name
                or "nhập" in name.lower() or "câu lệnh" in name.lower() or "hỏi" in name.lower()
            ):
                backend = n.get("backendDOMNodeId")
                if not backend:
                    continue
                try:
                    box = self.cdp.call("DOM.getBoxModel", {"backendNodeId": backend})
                    content = box["model"]["content"]
                    xs, ys = content[0::2], content[1::2]
                    if (max(xs) - min(xs)) < 2 or (max(ys) - min(ys)) < 2:
                        continue
                    cx, cy = sum(xs) / 4, sum(ys) / 4
                    self.cdp.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": cx, "y": cy})
                    self.cdp.call("Input.dispatchMouseEvent", {"type": "mousePressed", "x": cx, "y": cy, "button": "left", "clickCount": 1})
                    self.cdp.call("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": cx, "y": cy, "button": "left", "clickCount": 1})
                    return True
                except Exception:
                    continue
        for css in (
            "rich-textarea div.ql-editor[contenteditable='true']",
            "div.ql-editor[contenteditable='true']",
            "div[contenteditable='true'][role='textbox']",
            'div[contenteditable="true"]',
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
                "gemini" in name or "ask" in name or "prompt" in name or "提示" in name
                or "问问" in name or "frag" in name or "发送" in name
                or "nhập" in name.lower() or "câu lệnh" in name.lower()
            ):
                return True
        assert self.cdp
        try:
            self.cdp.call("DOM.getDocument", {"depth": 1})
            for css in (
                "rich-textarea div.ql-editor[contenteditable='true']",
                "div.ql-editor[contenteditable='true']",
                "div[contenteditable='true'][role='textbox']",
                'div[contenteditable="true"]',
            ):
                sr = self.cdp.call("DOM.performSearch", {"query": css})
                cnt = int(sr.get("resultCount") or 0)
                if cnt > 0:
                    nodes = self.cdp.call("DOM.getSearchResults", {"searchId": sr["searchId"], "fromIndex": max(0, cnt - 1), "toIndex": cnt})
                    nid = (nodes.get("nodeIds") or [None])[0]
                    if nid:
                        try:
                            bm = self.cdp.call("DOM.getBoxModel", {"nodeId": nid})
                            c = bm["model"]["content"]
                            xs, ys = c[0::2], c[1::2]
                            if (max(xs) - min(xs)) >= 2 and (max(ys) - min(ys)) >= 2:
                                return True
                        except Exception:
                            continue
        except Exception:
            pass
        return False

    def composer_text(self) -> str:
        """AX value of the Gemini compose box (empty if unfocused / unset)."""
        try:
            for n in self.ax_nodes():
                role = _role(n).lower()
                name = _nm(n)
                if role not in ("textbox", "text field", "combobox", "searchbox"):
                    continue
                low = name.lower()
                if not (
                    "gemini" in low
                    or "prompt" in low
                    or "提示" in name
                    or "问问" in name
                    or "ask" in low
                    or "frag" in low
                    or "发送" in name
                    or "nhập" in low
                    or "câu lệnh" in low
                ):
                    continue
                val = n.get("value")
                if isinstance(val, dict):
                    return str(val.get("value") or "")
                return str(val or "")
        except Exception:
            pass
        return ""

    def _clipboard_write(self, text: str) -> bool:
        """Put text on X11 clipboard for Ctrl+V (Quill accepts paste; insertText often does not)."""
        import shutil
        import subprocess
        display = os.environ.get("DISPLAY")
        if not display:
            return False
        xauth = os.environ.get("XAUTHORITY") or ""
        env = dict(os.environ)
        env["DISPLAY"] = display
        if xauth:
            env["XAUTHORITY"] = xauth
        payload = text.encode("utf-8", errors="replace")
        candidates = []
        for bin_name, args in (
            ("xclip", ["-selection", "clipboard"]),
            ("xsel", ["--clipboard", "--input"]),
        ):
            path = shutil.which(bin_name) or (f"/home/ubuntu/.local/bin/{bin_name}" if Path(f"/home/ubuntu/.local/bin/{bin_name}").is_file() else None)
            if path:
                candidates.append([path, *args])
        for cmd in candidates:
            try:
                subprocess.run(cmd, input=payload, env=env, check=True, timeout=1)
                return True
            except Exception as e:
                if self.log:
                    self.log.warning("clipboard via %s failed: %s", cmd[0], e)
        return False

    def clear_and_type(self, text: str):
        """Type into Gemini composer (no hard clipboard dependency).

        2026-11-20 real-machine probe (workspace/web_send_engine/acceptance_longtext.py):
        CDP Input.insertText chunked at 800 chars writes the full 9990-char prompt into
        the Quill composer (AX length exact match) and enables the Send button, with
        DISPLAY unset. Clipboard paste (xclip) is therefore demoted to a fallback only.
        """
        assert self.cdp
        # Prefer real editor node over AX placeholder labels.
        focused = False
        for css in (
            "rich-textarea div.ql-editor[contenteditable='true']",
            "div.ql-editor[contenteditable='true']",
            "div[contenteditable='true'][role='textbox']",
            'div[contenteditable="true"]',
        ):
            if self.click_selector(css):
                focused = True
                break
        if not focused:
            self.focus_composer()
        time.sleep(0.15)
        # Select-all + backspace
        for args in (
            {"type": "keyDown", "key": "a", "code": "KeyA", "modifiers": 2, "windowsVirtualKeyCode": 65},
            {"type": "keyUp", "key": "a", "code": "KeyA", "modifiers": 2, "windowsVirtualKeyCode": 65},
            {"type": "keyDown", "key": "Backspace", "code": "Backspace", "windowsVirtualKeyCode": 8},
            {"type": "keyUp", "key": "Backspace", "code": "Backspace", "windowsVirtualKeyCode": 8},
        ):
            self.cdp.call("Input.dispatchKeyEvent", args)
        time.sleep(0.1)
        if not text:
            return
        # Primary path: CDP Input.insertText in 800-char chunks (no clipboard needed).
        step = 800
        for i in range(0, len(text), step):
            self.cdp.call("Input.insertText", {"text": text[i : i + step]})
        time.sleep(0.35)
        got = self.composer_text()
        ok = len((got or "").strip()) >= min(16, max(1, len(text) // 20))
        if ok:
            # Nudge Quill/Angular input listeners so the Send button enables.
            for args in (
                {"type": "keyDown", "key": " ", "code": "Space", "windowsVirtualKeyCode": 32},
                {"type": "keyUp", "key": " ", "code": "Space", "windowsVirtualKeyCode": 32},
                {"type": "keyDown", "key": "Backspace", "code": "Backspace", "windowsVirtualKeyCode": 8},
                {"type": "keyUp", "key": "Backspace", "code": "Backspace", "windowsVirtualKeyCode": 8},
            ):
                self.cdp.call("Input.dispatchKeyEvent", args)
            return
        if self.log:
            self.log.warning("insertText weak composer_len=%d prompt_len=%d; trying clipboard fallback",
                             len(got or ""), len(text))
        # Fallback: re-focus explicitly, clear again, then X11 clipboard paste.
        self.focus_composer()
        time.sleep(0.15)
        for args in (
            {"type": "keyDown", "key": "a", "code": "KeyA", "modifiers": 2, "windowsVirtualKeyCode": 65},
            {"type": "keyUp", "key": "a", "code": "KeyA", "modifiers": 2, "windowsVirtualKeyCode": 65},
            {"type": "keyDown", "key": "Backspace", "code": "Backspace", "windowsVirtualKeyCode": 8},
            {"type": "keyUp", "key": "Backspace", "code": "Backspace", "windowsVirtualKeyCode": 8},
        ):
            self.cdp.call("Input.dispatchKeyEvent", args)
        time.sleep(0.2)
        if self._clipboard_write(text):
            self.cdp.call(
                "Input.dispatchKeyEvent",
                {"type": "keyDown", "key": "v", "code": "KeyV", "modifiers": 2, "windowsVirtualKeyCode": 86},
            )
            self.cdp.call(
                "Input.dispatchKeyEvent",
                {"type": "keyUp", "key": "v", "code": "KeyV", "modifiers": 2, "windowsVirtualKeyCode": 86},
            )
            time.sleep(0.45)
            for args in (
                {"type": "keyDown", "key": " ", "code": "Space", "windowsVirtualKeyCode": 32},
                {"type": "keyUp", "key": " ", "code": "Space", "windowsVirtualKeyCode": 32},
                {"type": "keyDown", "key": "Backspace", "code": "Backspace", "windowsVirtualKeyCode": 8},
                {"type": "keyUp", "key": "Backspace", "code": "Backspace", "windowsVirtualKeyCode": 8},
            ):
                self.cdp.call("Input.dispatchKeyEvent", args)

    def click_send(self) -> bool:
        for label in (
            "Send", "发送", "提交", "Send message", "发送消息", "发送提示",
            "Gửi tin nhắn", "Gửi", "Nachricht senden", "Senden", "Submit"
        ):
            if self.click_ax(label, want_roles=("button",)):
                return True
        for css in (
            "button[aria-label*='Send']",
            "button[aria-label*='发送']",
            "button[aria-label*='Gửi']",
            "button[aria-label*='Senden']",
            "button[aria-label*='Nachricht']",
            "button.send-button",
            "button.mat-mdc-icon-button",
        ):
            if self.click_selector(css):
                return True
        # Enter is last-resort only — never treat keystroke as DELIVERED.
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
        # Prefer Accessibility text: Gemini UI lives in shadow DOM and DOM.outerHTML often misses it.
        parts = []
        try:
            for n in self.ax_nodes():
                if n.get("ignored"):
                    continue
                name = _nm(n).strip()
                if name:
                    parts.append(name)
        except Exception:
            parts = []
        ax = re.sub(r"\s+", " ", " ".join(parts)).strip()
        if len(ax) >= 40:
            return ax[:limit]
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
            if role == "button" and ("stop" in name or "停止" in name or "dừng" in name or "stoppen" in name):
                return True
        assert self.cdp
        try:
            self.cdp.call("DOM.getDocument", {"depth": 1})
            for css in (
                "button[data-testid='stop-button']",
                "button[aria-label*='Stop']",
                "button[aria-label*='停止']",
                "button[aria-label*='Dừng']",
                "button[aria-label*='Stoppen']",
            ):
                sr = self.cdp.call("DOM.performSearch", {"query": css})
                if int(sr.get("resultCount") or 0) > 0:
                    return True
        except Exception:
            pass
        return False

    def assistant_html(self) -> tuple:
        selectors = [
            "model-response message-content .markdown",
            "model-response .markdown",
            "message-content .markdown",
            ".model-response-text",
            "model-response",
            "message-content",
        ]
        assert self.cdp
        try:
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
                if html and len(html) > 20:
                    return n, html
        except Exception as e:
            if self.log:
                self.log.warning("assistant_html CSS path failed: %s", e)

        # AX fallback: Gemini answers live under shadow roots; DOM.performSearch often returns 0.
        chrome = re.compile(
            r"^(Gemini|Pro|New chat|Notebooks?|笔记本|Conversation with Gemini|与 Gemini 对话|"
            r"Google (Account|账号)|Sign in|登录|Ask Gemini|问问 Gemini|Enter a prompt|Prompt)$",
            re.I,
        )
        chunks = []
        try:
            for n in self.ax_nodes():
                if n.get("ignored"):
                    continue
                role = _role(n).lower()
                name = _nm(n).strip()
                if not name or len(name) < 40:
                    continue
                if role not in ("statictext", "inlinetextbox", "paragraph", "generic", "listitem", "cell"):
                    continue
                if chrome.match(name) or name.startswith("Google 账号") or name.startswith("Google Account"):
                    continue
                # Skip Angular <style> StaticText dumps (e.g. [_nghost-ng-c...]{display:contents}...)
                if "_nghost-ng-" in name or "_ngcontent-ng-" in name or (
                    name.count("{") >= 5 and name.count(":") >= 10 and ("display:" in name or "@media" in name or "var(--" in name)
                ):
                    continue
                if name in chunks:
                    continue
                chunks.append(name)
        except Exception as e:
            if self.log:
                self.log.warning("assistant_html AX path failed: %s", e)
            return 0, ""
        if not chunks:
            return 0, ""
        last = max(chunks[-5:], key=len)
        count = max(1, sum(1 for t in chunks if len(t) >= 80))
        escaped = html_lib.escape(last).replace("\n", "<br>")
        return count, f"<div>{escaped}</div>"

    def snapshot(self) -> dict:
        url = self.url
        title = self.title()
        body = self.body_text(4000)
        count, html = self.assistant_html()
        signin = bool(re.search(r"(sign in|log in|登录|使用您的 Google 账号|邮箱或电话)", body, re.I)) or (
            "accounts.google" in (url or "") or "ServiceLogin" in (url or "")
        )
        if not signin:
            for n in self.ax_nodes():
                if _role(n).lower() in ("button", "link") and re.search(r"^(log in|sign in|登录)$", _nm(n), re.I):
                    signin = True
                    break
        switched = False
        pagerr = url.startswith("chrome-error") or "chromewebdata" in url
        limit = bool(
            re.search(
                r"(usage limit|quota|已达到|限额|rate limit|try again later|用量上限)",
                body,
                re.I,
            )
        )
        return {
            "url": url,
            "title": title,
            "count": count,
            "html": html,
            "stop": self.stop_visible(),
            "signin": signin,
            "switched": switched,
            "pagerr": pagerr,
            "limit": limit,
            "body": body,
        }



    def evaluate(self, *_a, **_k):
        """Playwright compatibility stub. Wayfern blocks Runtime.evaluate."""
        raise RuntimeError("DonutSession.evaluate is unavailable on Wayfern; use AX/DOM helpers")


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
