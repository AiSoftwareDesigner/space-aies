#!/usr/bin/env python3
"""Dual-Host Per-Bot Isolated Virtual Desktop Engine (`bot_desktop_engine.py`).

Runs natively on both `leishen` (imported directly by `ai-group-chat/ui/server.py`) and
`thinkbook` (exposed via lightweight `aiohttp` HTTP + WebSocket daemon on `127.0.0.1:8049` /
`0.0.0.0:8049`, plus reverse-tunneled to `leishen` `127.0.0.1:18049` for universal remote access).
"""
from __future__ import annotations

import asyncio
import contextlib
import ctypes
import ctypes.util
import glob
import hashlib
import io
import json
import os
import re
import secrets
import shlex
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

_ENGINE_DIR = str(Path(__file__).resolve().parent)
if _ENGINE_DIR not in sys.path:
    sys.path.insert(0, _ENGINE_DIR)

import freefall_desktop_bridge as ffb

ENGINE_VERSION = "1.1.0"
DEFAULT_DAEMON_PORT = int(os.environ.get("AGUI_BOT_DESKTOP_PORT", "8049"))
REVERSE_TUNNEL_PORT = int(os.environ.get("AGUI_THINKBOOK_DESKTOP_TUNNEL_PORT", "18049"))
THINKBOOK_TAILSCALE_IP = os.environ.get("AGUI_THINKBOOK_TS_IP", "100.64.0.11")
THINKBOOK_EASYTIER_IP = os.environ.get("AGUI_THINKBOOK_ET_IP", "10.144.144.2")
EASYTIER_SOCKS5_PORT = int(os.environ.get("EASYTIER_SOCKS_PORT", "15890"))

BOT_SPECS: dict[str, dict[str, Any]] = {
    "antigravity": {
        "id": "antigravity",
        "display_name": "Antigravity",
        "kind": "native_ide",
        "slot_offset": 0,
        "software": "Antigravity IDE (Electron X11)",
        "default_url": "https://antigravity.google/",
        "wm_classes": ["antigravity", "Antigravity"],
    },
    "cursor": {
        "id": "cursor",
        "display_name": "Cursor",
        "kind": "native_ide",
        "slot_offset": 1,
        "software": "Cursor IDE (Electron X11)",
        "default_url": "https://cursor.com/dashboard",
        "wm_classes": ["Cursor", "cursor"],
    },
    "workbuddy": {
        "id": "workbuddy",
        "display_name": "WorkBuddy",
        "kind": "native_ide",
        "slot_offset": 2,
        "software": "WorkBuddy AI IDE",
        "default_url": "https://www.codebuddy.ai/",
        "wm_classes": ["workbuddyai", "WorkBuddy"],
    },
    "claude": {
        "id": "claude",
        "display_name": "Claude Code",
        "kind": "cli_agent",
        "slot_offset": 3,
        "software": "Claude Code CLI + Companion Browser",
        "default_url": "https://claude.ai/",
        "cli_bin": "claude",
    },
    "chatgpt": {
        "id": "chatgpt",
        "display_name": "ChatGPT / Codex",
        "kind": "cli_agent",
        "slot_offset": 4,
        "software": "OpenAI Codex CLI + Companion Browser",
        "default_url": "https://chatgpt.com/",
        "cli_bin": "codex",
    },
    "chatgpt-codex-new": {
        "id": "chatgpt-codex-new",
        "display_name": "Codex New",
        "kind": "cli_agent",
        "slot_offset": 5,
        "software": "OpenAI Codex New + Companion Browser",
        "default_url": "https://chatgpt.com/",
        "cli_bin": "codex",
    },
    "geminiweb": {
        "id": "geminiweb",
        "display_name": "Gemini Web",
        "kind": "web_browser",
        "slot_offset": 6,
        "software": "Chrome / DonutBrowser (Gemini)",
        "default_url": "https://gemini.google.com/app",
        "proc_markers": ["gemini-web", "geminiweb", "gemini.google.com"],
    },
    "chatgptweb": {
        "id": "chatgptweb",
        "display_name": "ChatGPT Web",
        "kind": "web_browser",
        "slot_offset": 7,
        "software": "Chrome / DonutBrowser (ChatGPT)",
        "default_url": "https://chatgpt.com/",
        "proc_markers": ["chatgptweb", "chatgpt-web", "chatgpt.com"],
    },
    "deepseekweb": {
        "id": "deepseekweb",
        "display_name": "DeepSeek Web",
        "kind": "web_browser",
        "slot_offset": 8,
        "software": "Chrome / Playwright (DeepSeek)",
        "default_url": "https://chat.deepseek.com/",
        "proc_markers": ["deepseek-web", "deepseekweb", "chat.deepseek.com"],
    },
    "googleweb": {
        "id": "googleweb",
        "display_name": "Google AI Mode",
        "kind": "web_browser",
        "slot_offset": 9,
        "software": "Chrome / Playwright (Google AI udm=50)",
        "default_url": "https://www.google.com/search?udm=50&hl=en",
        "proc_markers": ["google-web", "googleweb", "udm=50"],
    },
    "grokbot": {
        "id": "grokbot",
        "display_name": "Grok",
        "kind": "web_browser",
        "slot_offset": 10,
        "software": "Chrome / Grok Workspace",
        "default_url": "https://grok.com/",
        "proc_markers": ["grokbot", "grok-web", "grok.com"],
    },
    "display0": {
        "id": "display0",
        "display_name": "宿主物理桌面 (:0)",
        "kind": "physical_desktop",
        "slot_offset": -1,
        "software": "Host X11 Physical Desktop (:0)",
        "default_url": "",
    },
}

BOT_ALIASES: dict[str, str] = {
    "agy": "antigravity",
    "antigravity": "antigravity",
    "cursor": "cursor",
    "workbuddy": "workbuddy",
    "wb": "workbuddy",
    "claude": "claude",
    "claude-code": "claude",
    "chatgpt": "chatgpt",
    "codex": "chatgpt",
    "chatgpt-codex-new": "chatgpt-codex-new",
    "codex-new": "chatgpt-codex-new",
    "gemini": "geminiweb",
    "gemini-web": "geminiweb",
    "geminiweb": "geminiweb",
    "chatgpt-web": "chatgptweb",
    "chatgptweb": "chatgptweb",
    "deepseek": "deepseekweb",
    "deepseek-web": "deepseekweb",
    "deepseekweb": "deepseekweb",
    "google": "googleweb",
    "google-web": "googleweb",
    "google-ai": "googleweb",
    "googleweb": "googleweb",
    "grok": "grokbot",
    "grokbot": "grokbot",
    "display0": "display0",
    "physical": "display0",
}

HOST_ALIASES: dict[str, str] = {
    "leishen": "leishen",
    "control-node": "leishen",
    "control-node": "leishen",
    "control-node-01": "leishen",
    "server": "leishen",
    "thinkbook": "thinkbook",
    "ubuntu-thinkbook": "thinkbook",
    "ubuntu-thinkbook-16-g7-iah": "thinkbook",
    "local": "thinkbook",
}

BASE_DISPLAY_NUM = 240
DEFAULT_SCREEN_GEOM = "1440x900x24"
_IGNORED_WIN_TITLES = frozenset({
    "Desktop", "@!0,0;BDHF", "gnome-shell", "mutter guard window", "ibus-xim",
    "fcitx", "xdg-desktop-portal", "gsd-xsettings", "Openbox",
})


def detect_self_host_id() -> str:
    forced = os.environ.get("AGUI_SELF_HOST_ID", "").strip().lower()
    if forced in ("leishen", "thinkbook"):
        return forced
    hn = socket.gethostname().lower()
    if "control-node" in hn or "leishen" in hn:
        return "leishen"
    return "thinkbook"


SELF_HOST_ID = detect_self_host_id()


def normalize_host_id(raw_host: str) -> str:
    key = str(raw_host or "").strip().lower()
    if not key or key == "auto":
        return SELF_HOST_ID
    if key in HOST_ALIASES:
        return HOST_ALIASES[key]
    if "thunder" in key or "leishen" in key:
        return "leishen"
    if "think" in key:
        return "thinkbook"
    raise ValueError(f"Unknown host_id: {raw_host}")


def normalize_bot_id(raw_bot: str) -> str:
    key = str(raw_bot or "").strip().lower()
    if key in BOT_ALIASES:
        return BOT_ALIASES[key]
    m_xd = re.fullmatch(r"xdisplay[_:-]?(\d{1,4})", key)
    if m_xd:
        return f"xdisplay_{int(m_xd.group(1))}"
    clean = re.sub(r"[^a-z0-9_-]+", "", key)
    if clean in BOT_ALIASES:
        return BOT_ALIASES[clean]
    if clean in BOT_SPECS:
        return clean
    if clean and len(clean) <= 36:
        return clean
    raise ValueError(f"Unknown bot_id: {raw_bot}")


def parse_bot_target(target: str) -> tuple[str, str, str]:
    """Parse `bot:<host>:<bot>[:<view_mode>]` -> `(host_id, bot_id, view_mode)`.

    `view_mode` is one of:
      - `auto` (default: live browser Xvfb if web bot has one, otherwise isolated managed Xvfb)
      - `isolated` (always the bot's dedicated isolated Xvfb virtual desktop)
      - `live` (prefer the bot's active browser Xvfb if present)
      - `display0` (that host's physical `:0` desktop)
    """
    raw = str(target or "").strip()
    parts = raw.split(":")
    if len(parts) < 3 or parts[0].lower() != "bot":
        raise ValueError(f"Invalid bot desktop target: {target}")
    host_id = normalize_host_id(parts[1])
    bot_id = normalize_bot_id(parts[2])
    mode = parts[3].strip().lower() if len(parts) >= 4 and parts[3].strip() else "auto"
    if bot_id == "display0":
        mode = "display0"
    if mode not in ("auto", "isolated", "live", "display0"):
        mode = "auto"
    return host_id, bot_id, mode


def format_bot_target(host_id: str, bot_id: str, mode: str = "auto") -> str:
    h = normalize_host_id(host_id)
    b = normalize_bot_id(bot_id)
    m = str(mode or "auto").strip().lower()
    if b == "display0" or m in ("", "auto"):
        return f"bot:{h}:{b}"
    return f"bot:{h}:{b}:{m}"


def is_bot_desktop_target(target: str) -> bool:
    return str(target or "").strip().lower().startswith("bot:")


def _extra_path() -> str:
    cur = os.environ.get("PATH") or ""
    extra = [
        str(Path.home() / ".local/bin"),
        "/home/linuxbrew/.linuxbrew/bin",
        "/usr/local/bin",
        "/usr/bin",
        "/bin",
        "/snap/bin",
    ]
    parts = cur.split(":") if cur else []
    for p in reversed(extra):
        if os.path.isdir(p) and p not in parts:
            parts.insert(0, p)
    return ":".join(parts)


def _which(cmd: str) -> str:
    return shutil.which(cmd, path=_extra_path()) or ""


def _runtime_base_dir() -> Path:
    uid = os.getuid()
    run_dir = Path(f"/run/user/{uid}/agui-bot-desktop")
    try:
        run_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(run_dir, 0o700)
        return run_dir
    except Exception:
        fallback = Path(tempfile.gettempdir()) / f"agui-bot-desktop-{uid}"
        fallback.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(Exception):
            os.chmod(fallback, 0o700)
        return fallback


def _profiles_base_dir() -> Path:
    base = Path.home() / ".cache" / "agui-bot-virtual-desktops"
    base.mkdir(parents=True, exist_ok=True)
    return base


def _encode_xauth_field(val: bytes) -> bytes:
    return struct.pack("!H", len(val)) + val


def _encode_xauthority(display_num: int, cookie: bytes | None = None) -> bytes:
    """Binary MIT-MAGIC-COOKIE-1 Xauthority record (FamilyLocal + FamilyWild)."""
    ck = cookie or secrets.token_bytes(16)
    num_b = str(display_num).encode("utf-8")
    host_b = socket.gethostname().encode("utf-8")
    magic = b"MIT-MAGIC-COOKIE-1"
    rec_local = (
        struct.pack("!H", 0x0100)
        + _encode_xauth_field(host_b)
        + _encode_xauth_field(num_b)
        + _encode_xauth_field(magic)
        + _encode_xauth_field(ck)
    )
    rec_wild = (
        struct.pack("!H", 0xFFFF)
        + _encode_xauth_field(b"")
        + _encode_xauth_field(num_b)
        + _encode_xauth_field(magic)
        + _encode_xauth_field(ck)
    )
    return rec_local + rec_wild


def _x11_socket_exists(display_num: int) -> bool:
    return Path(f"/tmp/.X11-unix/X{display_num}").exists()


def _read_display_lock_pid(display_num: int) -> int | None:
    lock_file = Path(f"/tmp/.X{display_num}-lock")
    if not lock_file.is_file():
        return None
    try:
        txt = lock_file.read_text(encoding="utf-8", errors="ignore").strip()
        return int(txt) if txt.isdigit() else None
    except Exception:
        return None


def _pid_alive(pid: int | None) -> bool:
    if not pid or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _read_proc_xauth(pid: int | None) -> str:
    if not _pid_alive(pid):
        return ""
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\x00")
        args = [x.decode("utf-8", errors="ignore") for x in raw]
        for idx, val in enumerate(args[:-1]):
            if val == "-auth" and args[idx + 1]:
                cand = args[idx + 1].strip()
                if os.path.isfile(cand):
                    return cand
    except Exception:
        pass
    return ""


def _resolve_display_xauth(display: str, managed_auth: str = "") -> str:
    if managed_auth and os.path.isfile(managed_auth):
        return managed_auth
    num_s = str(display or "").lstrip(":").split(".")[0]
    if display == ":0":
        for cand in (
            f"/run/user/{os.getuid()}/gdm/Xauthority",
            str(Path.home() / ".Xauthority"),
        ):
            if os.path.isfile(cand):
                return cand
        return ""
    if num_s.isdigit():
        lpid = _read_display_lock_pid(int(num_s))
        found = _read_proc_xauth(lpid)
        if found:
            return found
    return ""


def _build_x11_env(display: str, auth_file: str = "") -> dict[str, str]:
    env = dict(os.environ)
    env["DISPLAY"] = display
    env["PATH"] = _extra_path()
    xauth = _resolve_display_xauth(display, auth_file)
    if xauth:
        env["XAUTHORITY"] = xauth
    else:
        env.pop("XAUTHORITY", None)
    # Prevent children from inheriting Wayland and bypassing our isolated Xvfb
    env.pop("WAYLAND_DISPLAY", None)
    env.pop("WAYLAND_SOCKET", None)
    env["GDK_BACKEND"] = "x11"
    env["QT_QPA_PLATFORM"] = "xcb"
    env["ELECTRON_OZONE_PLATFORM_HINT"] = "x11"
    env["ORCA_BACKGROUND_LAUNCH"] = "1"
    return env


def _discover_ide_binary(bot_id: str) -> list[str]:
    home = Path.home()
    if bot_id == "antigravity":
        for p in (
            "/opt/antigravity/antigravity",
            "/opt/antigravity/Antigravity-x64/antigravity",
            str(home / ".local/opt/antigravity/Antigravity-x64/antigravity"),
            "/opt/antigravity-ide/antigravity",
            _which("antigravity"),
        ):
            if p and os.path.isfile(p) and os.access(p, os.X_OK):
                return [p]
    elif bot_id == "cursor":
        for p in (
            "/usr/share/cursor/cursor",
            "/opt/cursor/cursor",
            str(home / "Downloads/cursor.AppImage"),
            _which("cursor"),
        ):
            if p and os.path.isfile(p) and os.access(p, os.X_OK):
                # Avoid CLI-only shim if /usr/share/cursor/cursor wasn't found
                if p.endswith("/.local/bin/cursor") and not os.path.isfile("/usr/share/cursor/cursor"):
                    continue
                return [p]
    elif bot_id == "workbuddy":
        for p in (
            str(home / ".local/opt/WorkBuddy AI/workbuddyai"),
            "/opt/WorkBuddy AI/workbuddyai",
            _which("workbuddy-ai"),
            _which("workbuddy"),
        ):
            if p and os.path.isfile(p) and os.access(p, os.X_OK):
                return [p]
    return []


def _discover_browser_binary() -> str:
    home = Path.home()
    donut_glob = sorted(glob.glob(str(home / ".local/share/DonutBrowser/binaries/wayfern/*/chrome")))
    candidates = [
        "/opt/google/chrome/chrome",
        _which("google-chrome"),
        *(donut_glob[-1:] if donut_glob else []),
        "/snap/bin/chromium",
        _which("chromium"),
        _which("chromium-browser"),
    ]
    for c in candidates:
        if c and os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    return ""


def _clash_proxy_alive() -> bool:
    try:
        with socket.create_connection(("127.0.0.1", 7890), timeout=0.35):
            return True
    except OSError:
        return False


_GUI_PROC_HINTS: tuple[str, ...] = (
    "chrome", "chromium", "wayfern", "antigravity", "cursor", "workbuddy",
    "agui_wm_helper", "electron", "firefox", "brave", "msedge", "xterm",
    "openbox", "fluxbox", "jwm", "xfwm4", "metacity",
)

_BOT_ACTIVITY_PATTERNS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "antigravity": (
        ("language_server_linux_x64", "/antigravity/antigravity", "antigravity-ide", "override_ide_name antigravity"),
        ("openab", "antigravity_bot"),
    ),
    "cursor": (
        ("cursor-agent", "/usr/share/cursor/cursor", "/opt/cursor/cursor"),
        ("cursor_bot", "openab"),
    ),
    "workbuddy": (
        ("workbuddyai", "codebuddy", "@tencent-ai/codebuddy"),
        ("workbuddy_bot",),
    ),
    "claude": (
        ("/claude ", "claude --", "claude -p"),
        ("claude_bot", "openab"),
    ),
    "chatgpt": (
        ("/codex ", "codex exec", "codex --"),
        ("chatgpt_bot", "codex_bot"),
    ),
    "geminiweb": (
        ("gemini.google.com", "gemini_web", "/bots/gemini-web/"),
        ("gemini-web-bridge", "8796"),
    ),
    "chatgptweb": (
        ("chatgpt.com", "chatgpt_web", "/bots/chatgpt-web/"),
        ("chatgpt-web-bridge", "8795"),
    ),
    "deepseekweb": (
        ("chat.deepseek.com", "deepseek_web", "/bots/deepseek-web/"),
        ("deepseek-web-bridge", "8797"),
    ),
    "googleweb": (
        ("udm=50", "google_web", "/bots/google-web/"),
        ("google-web-bridge", "8798"),
    ),
    "grokbot": (
        ("grok.com", "grok_web", "/bots/grok"),
        ("grokbot",),
    ),
}

_PROC_SCAN_LOCK = threading.Lock()
_PROC_SCAN_STATE: dict[str, Any] = {
    "ts": 0.0,
    "by_disp": {},
    "exec_counts": {},
    "daemon_counts": {},
}


def _invalidate_proc_scan_cache() -> None:
    _PROC_SCAN_STATE["ts"] = 0.0


def _scan_host_processes_cached(ttl: float = 4.0) -> tuple[dict[str, list[dict[str, Any]]], dict[str, int], dict[str, int]]:
    """Single-pass, singleflight `/proc` scanner with TTL cache (eliminates repeated `/proc` scans & GIL contention)."""
    now = time.monotonic()
    if _PROC_SCAN_STATE["ts"] > 0 and (now - float(_PROC_SCAN_STATE["ts"])) < ttl:
        return (
            _PROC_SCAN_STATE["by_disp"],
            _PROC_SCAN_STATE["exec_counts"],
            _PROC_SCAN_STATE["daemon_counts"],
        )
    with _PROC_SCAN_LOCK:
        now2 = time.monotonic()
        if _PROC_SCAN_STATE["ts"] > 0 and (now2 - float(_PROC_SCAN_STATE["ts"])) < ttl:
            return (
                _PROC_SCAN_STATE["by_disp"],
                _PROC_SCAN_STATE["exec_counts"],
                _PROC_SCAN_STATE["daemon_counts"],
            )
        by_disp: dict[str, list[dict[str, Any]]] = {}
        exec_counts: dict[str, int] = {k: 0 for k in _BOT_ACTIVITY_PATTERNS}
        daemon_counts: dict[str, int] = {k: 0 for k in _BOT_ACTIVITY_PATTERNS}
        uid = os.getuid()

        with contextlib.suppress(Exception):
            with os.scandir("/proc") as it:
                for entry in it:
                    name = entry.name
                    if not name.isdigit():
                        continue
                    try:
                        if entry.stat(follow_symlinks=False).st_uid != uid:
                            continue
                        pid = int(name)
                        cmd_raw = Path(f"/proc/{name}/cmdline").read_bytes()
                        if not cmd_raw:
                            continue
                        if (
                            b"--type=renderer" in cmd_raw
                            or b"--type=utility" in cmd_raw
                            or b"--type=gpu-process" in cmd_raw
                            or b"--type=zygote" in cmd_raw
                            or b"crashpad" in cmd_raw
                        ):
                            continue
                        cmd = cmd_raw.replace(b"\x00", b" ").decode("utf-8", errors="ignore").strip()
                        if not cmd or cmd.startswith(("Xvfb ", "/usr/bin/Xvfb ")) or "bot_desktop_engine.py" in cmd:
                            continue
                        cmd_low = cmd.lower()
                        for b_key, (ekws, dkws) in _BOT_ACTIVITY_PATTERNS.items():
                            if any(k in cmd_low for k in ekws):
                                exec_counts[b_key] += 1
                            elif any(k in cmd_low for k in dkws):
                                daemon_counts[b_key] += 1
                        if not any(h in cmd_low for h in _GUI_PROC_HINTS):
                            continue
                        env_raw = Path(f"/proc/{name}/environ").read_bytes()
                        idx = env_raw.find(b"DISPLAY=")
                        if idx < 0:
                            continue
                        if idx > 0 and env_raw[idx - 1] != 0:
                            # Ensure DISPLAY= is at start of an env var entry
                            parts_e = [x for x in env_raw.split(b"\x00") if x.startswith(b"DISPLAY=")]
                            if not parts_e:
                                continue
                            disp = parts_e[0][8:].decode("utf-8", errors="ignore").strip()
                        else:
                            end_idx = env_raw.find(b"\x00", idx + 8)
                            raw_d = env_raw[idx + 8 : end_idx] if end_idx >= 0 else env_raw[idx + 8 :]
                            disp = raw_d.decode("utf-8", errors="ignore").strip()
                        if disp:
                            by_disp.setdefault(disp, []).append({"pid": pid, "cmd": cmd[:2600]})
                    except Exception:
                        continue

        _PROC_SCAN_STATE["by_disp"] = by_disp
        _PROC_SCAN_STATE["exec_counts"] = exec_counts
        _PROC_SCAN_STATE["daemon_counts"] = daemon_counts
        _PROC_SCAN_STATE["ts"] = time.monotonic()
        return by_disp, exec_counts, daemon_counts


def _scan_processes_by_display() -> dict[str, list[dict[str, Any]]]:
    """Return cached `DISPLAY` -> active top-level GUI/browser processes."""
    by_disp, _, _ = _scan_host_processes_cached(ttl=3.5)
    return by_disp


_POOL_DIR_TO_BOT: dict[str, str] = {
    "gemini-web": "geminiweb",
    "geminiweb": "geminiweb",
    "chatgpt-web": "chatgptweb",
    "chatgptweb": "chatgptweb",
    "deepseek-web": "deepseekweb",
    "deepseekweb": "deepseekweb",
    "google-web": "googleweb",
    "googleweb": "googleweb",
    "grok-web": "grokbot",
    "grokbot": "grokbot",
    "antigravity": "antigravity",
    "cursor": "cursor",
    "workbuddy": "workbuddy",
    "claude": "claude",
    "chatgpt": "chatgpt",
}


def _clean_win_title(raw_title: str) -> str:
    t = re.sub(r"[\u200b-\u200f\u202a-\u202e\ufeff]", "", str(raw_title or "")).strip()
    return t


def _short_win_title(raw_title: str) -> str:
    t = _clean_win_title(raw_title)
    for suffix in (" - Google Chrome", " - Chromium", " — Mozilla Firefox"):
        if t.endswith(suffix) and len(t) > len(suffix) + 1:
            t = t[: -len(suffix)].strip()
    return t


def _extract_proc_identity(cmd: str) -> dict[str, str]:
    """Extract `(bot_id, account, workspace, role)` from a GUI/browser command line."""
    low = cmd.lower()
    bot_id = ""
    account = ""
    workspace = ""
    role = ""

    # 1. Pool / web-bridge profile path: /bots/<pool>/profiles/<account>
    m_pool = re.search(r"/bots/([a-zA-Z0-9_-]+)/profiles/([^/\s\"']+)", cmd)
    if m_pool:
        raw_pool = m_pool.group(1).lower()
        bot_id = _POOL_DIR_TO_BOT.get(raw_pool, normalize_bot_id(raw_pool))
        account = m_pool.group(2).strip()
        role = "pool_browser"
        return {"bot_id": bot_id, "account": account, "workspace": workspace, "role": role}

    # 2. Managed isolated virtual desktop profile: /agui-bot-virtual-desktops/<bot_id>/
    m_mg = re.search(r"/agui-bot-virtual-desktops/([a-zA-Z0-9_-]+)/", cmd)
    if m_mg:
        bot_id = normalize_bot_id(m_mg.group(1))
        role = "managed"

    # 3. CLI Console loopback app URL: /console?bot=<bot>&ws=<ws>
    if "/console?" in cmd and "bot=" in cmd:
        m_q = re.search(r"(/console\?[^\s\"']+)", cmd)
        if m_q:
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(m_q.group(1)).query)
            if qs.get("bot"):
                bot_id = normalize_bot_id(qs["bot"][0])
            if qs.get("ws"):
                workspace = qs["ws"][0]
            role = "console"
            return {"bot_id": bot_id, "account": account, "workspace": workspace, "role": role}

    # 4. Native IDE binaries
    if "/antigravity/" in low or low.startswith("antigravity ") or "override_ide_name antigravity" in low:
        bot_id = bot_id or "antigravity"
        role = "ide"
    elif "/usr/share/cursor/cursor" in low or "/opt/cursor/cursor" in low or "cursor.appimage" in low:
        bot_id = bot_id or "cursor"
        role = "ide"
    elif "workbuddyai" in low or "workbuddy ai" in low:
        bot_id = bot_id or "workbuddy"
        role = "ide"

    # 5. Other explicit --user-data-dir=/path/<profile>
    if not account and ("chrome" in low or "chromium" in low or "wayfern" in low):
        m_ud = re.search(r"--user-data-dir=([^\s\"']+)", cmd)
        if m_ud:
            ud_path = Path(m_ud.group(1).rstrip("/"))
            leaf = ud_path.name
            if leaf and leaf not in ("browser-profile", "console-app-profile", "ide-user-data", "Default") and not leaf.startswith(("tmp", ".", "puppeteer", "playwright")):
                account = leaf
            role = role or "browser"
        else:
            role = role or "browser"

    return {"bot_id": bot_id, "account": account, "workspace": workspace, "role": role}


def _find_live_bot_display(bot_id: str, proc_by_disp: dict[str, list[dict[str, Any]]] | None = None) -> tuple[str, list[dict[str, Any]]]:
    """Check if `bot_id` (especially web-bridge bots or active browser MCPs) already owns a live non-:0 Xvfb."""
    b = normalize_bot_id(bot_id)
    spec = BOT_SPECS.get(b) or {}
    markers = [m.lower() for m in (spec.get("proc_markers") or [])]
    if not markers:
        markers = [b.lower()]
    by_disp = proc_by_disp if proc_by_disp is not None else _scan_processes_by_display()
    best_disp = ""
    best_procs: list[dict[str, Any]] = []
    for disp, plist in by_disp.items():
        if disp == ":0":
            continue
        num_s = disp.lstrip(":").split(".")[0]
        if not num_s.isdigit() or not _x11_socket_exists(int(num_s)):
            continue
        # Do not mistake our own managed isolated display (:240+) for an external pool live_display
        if int(num_s) >= BASE_DISPLAY_NUM and any("/agui-bot-virtual-desktops/" in p["cmd"] or "agui_wm_helper" in p["cmd"] for p in plist):
            continue
        matched = []
        for p in plist:
            ident = _extract_proc_identity(p["cmd"])
            if ident.get("bot_id") == b or any(mk in p["cmd"].lower() for mk in markers):
                matched.append(p)
        if matched:
            if not best_procs or max(x["pid"] for x in matched) > max(x["pid"] for x in best_procs):
                best_disp = disp
                best_procs = matched
    return best_disp, best_procs


def _list_active_browser_displays(proc_by_disp: dict[str, list[dict[str, Any]]] | None = None) -> list[dict[str, Any]]:
    """List all live non-:0 Xvfb displays currently running a browser or GUI window on this host."""
    by_disp = proc_by_disp if proc_by_disp is not None else _scan_processes_by_display()
    items: list[dict[str, Any]] = []
    for disp, plist in sorted(by_disp.items()):
        if disp == ":0":
            continue
        num_s = disp.lstrip(":").split(".")[0]
        if not num_s.isdigit() or not _x11_socket_exists(int(num_s)):
            continue
        num = int(num_s)
        browser_procs = [
            p for p in plist
            if any(k in p["cmd"].lower() for k in ("chrome", "chromium", "wayfern", "playwright", "antigravity", "cursor", "workbuddy"))
        ]
        if not browser_procs and not plist:
            continue
        sample_cmd = (browser_procs[0]["cmd"] if browser_procs else plist[0]["cmd"])[:140]
        items.append({
            "display": disp,
            "display_num": num,
            "bot_id": f"xdisplay_{num}",
            "target": f"bot:{SELF_HOST_ID}:xdisplay_{num}",
            "process_count": len(plist),
            "sample_cmd": sample_cmd,
        })
    return items


def _detect_bot_runtime_activity(bot_id: str, proc_by_disp: dict[str, list[dict[str, Any]]] | None = None) -> dict[str, Any]:
    """Check whether `bot_id` has live CLI/IDE/Bridge processes currently running on this host (O(1) from single-pass cache)."""
    b = normalize_bot_id(bot_id)
    if b == "display0" or b.startswith("xdisplay_"):
        return {"executing_now": False, "daemon_online": _x11_socket_exists(0), "activity_summary": ""}

    cached_disp, exec_counts, daemon_counts = _scan_host_processes_cached(ttl=4.0)
    exec_hits = int(exec_counts.get(b, 0))
    daemon_hits = int(daemon_counts.get(b, 0))
    by_disp = proc_by_disp if proc_by_disp is not None else cached_disp
    live_disp, live_procs = _find_live_bot_display(b, by_disp) if by_disp else ("", [])
    executing = exec_hits > 0 or bool(live_disp)
    summary = ""
    if live_disp:
        summary = f"活跃浏览器 {live_disp} ({len(live_procs)} 进程)"
    elif exec_hits > 0:
        summary = f"运行中 ({exec_hits} 活跃进程)"
    elif daemon_hits > 0:
        summary = "桥接守护在线"
    return {
        "executing_now": executing,
        "daemon_online": daemon_hits > 0 or executing,
        "exec_process_count": exec_hits,
        "activity_summary": summary,
    }


def _seed_isolated_ide_profile(bot_id: str, profile_dir: Path) -> None:
    """Copy lightweight non-locking user settings/auth state once so the isolated IDE theme/login feels native."""
    marker = profile_dir / ".agui_seeded_v2"
    if marker.exists():
        return
    profile_dir.mkdir(parents=True, exist_ok=True)
    real_home = Path(os.environ.get("HOME") or "/home/ubuntu")
    if bot_id == "workbuddy":
        src_wb = real_home / ".workbuddy-ai"
        dst_wb = profile_dir / ".workbuddy-ai"
        if src_wb.is_dir():
            dst_wb.mkdir(parents=True, exist_ok=True)
            for item in src_wb.iterdir():
                if item.name in ("app", "logs", "cache", "shell-snapshots", "binaries", "plugins"):
                    continue
                dst_item = dst_wb / item.name
                try:
                    if item.is_file() and item.stat().st_size < 15 * 1024 * 1024 and not dst_item.exists():
                        shutil.copy2(item, dst_item)
                except Exception:
                    pass
            # Symlink heavy read-only binaries/plugins so WorkBuddy doesn't re-download them
            for shared_dir in ("binaries", "plugins"):
                s_dir = src_wb / shared_dir
                d_dir = dst_wb / shared_dir
                if s_dir.exists() and not d_dir.exists():
                    with contextlib.suppress(Exception):
                        os.symlink(str(s_dir), str(d_dir))
            # Copy auth/storage inside app/User without copying SingletonLock/SingletonSocket
            src_app_user = src_wb / "app" / "User"
            dst_app_user = dst_wb / "app" / "User"
            if src_app_user.is_dir():
                dst_app_user.mkdir(parents=True, exist_ok=True)
                for fname in ("settings.json", "keybindings.json", "globalStorage"):
                    si = src_app_user / fname
                    di = dst_app_user / fname
                    try:
                        if si.is_file() and not di.exists():
                            shutil.copy2(si, di)
                        elif si.is_dir() and not di.exists():
                            di.mkdir(parents=True, exist_ok=True)
                            for ch in si.iterdir():
                                if ch.is_file() and ch.stat().st_size < 25 * 1024 * 1024 and not ch.name.endswith(("-wal", "-shm", ".lock")):
                                    shutil.copy2(ch, di / ch.name)
                    except Exception:
                        pass
        for dot_name in (".gitconfig", ".ssh"):
            sd = real_home / dot_name
            dd = profile_dir / dot_name
            if sd.exists() and not dd.exists():
                with contextlib.suppress(Exception):
                    os.symlink(str(sd), str(dd))
        with contextlib.suppress(Exception):
            marker.write_text(str(int(time.time())), encoding="utf-8")
        return

    src_candidates: list[Path] = []
    if bot_id == "antigravity":
        src_candidates = [real_home / ".config/Antigravity", real_home / ".config/antigravity"]
    elif bot_id == "cursor":
        src_candidates = [real_home / ".config/Cursor", real_home / ".config/cursor"]

    for src in src_candidates:
        if not src.is_dir():
            continue
        user_src = src / "User"
        user_dst = profile_dir / "User"
        if user_src.is_dir():
            user_dst.mkdir(parents=True, exist_ok=True)
            for fname in ("settings.json", "keybindings.json", "globalStorage"):
                s_item = user_src / fname
                d_item = user_dst / fname
                try:
                    if s_item.is_file() and not d_item.exists():
                        shutil.copy2(s_item, d_item)
                    elif s_item.is_dir() and not d_item.exists():
                        d_item.mkdir(parents=True, exist_ok=True)
                        for child in s_item.iterdir():
                            if child.is_file() and child.stat().st_size < 25 * 1024 * 1024 and not child.name.endswith(("-wal", "-shm", ".lock")):
                                shutil.copy2(child, d_item / child.name)
                except Exception:
                    pass
        for top_file in ("Local State",):
            sf = src / top_file
            df = profile_dir / top_file
            if sf.is_file() and not df.exists():
                with contextlib.suppress(Exception):
                    shutil.copy2(sf, df)
        break
    with contextlib.suppress(Exception):
        marker.write_text(str(int(time.time())), encoding="utf-8")


def _tile_mode_path(display: str) -> Path:
    num = str(display or "").lstrip(":").split(".")[0] or "0"
    return _runtime_base_dir() / f"tile-mode-{num}.txt"


_WM_HELPER_SCRIPT = r"""#!/usr/bin/env python3
import os, subprocess, sys, time
disp = sys.argv[1]
xd = sys.argv[2]
sw = int(sys.argv[3])
sh = int(sys.argv[4])
mode_file = sys.argv[5] if len(sys.argv) > 5 else ""
env = dict(os.environ, DISPLAY=disp)

for bg_cmd in (["xsetroot", "-solid", "#090d16"],):
    try:
        subprocess.run(bg_cmd, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=2)
    except Exception:
        pass

managed = {}
while True:
    try:
        tile_mode = "full"
        if mode_file and os.path.isfile(mode_file):
            try:
                tile_mode = open(mode_file, "r", encoding="utf-8").read().strip() or "full"
            except Exception:
                tile_mode = "full"
        cp = subprocess.run([xd, "search", "--onlyvisible", "--name", "."], env=env, capture_output=True, text=True, timeout=2)
        wids = [w.strip() for w in (cp.stdout or "").splitlines() if w.strip().isdigit()]
        if tile_mode == "split" and len(wids) >= 2:
            hw = sw // 2
            pair = (wids[0], wids[-1])
            if managed.get("split_pair") != (pair, sw, sh):
                subprocess.run([xd, "windowmove", pair[0], "0", "0"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=1.5)
                subprocess.run([xd, "windowsize", pair[0], str(hw), str(sh)], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=1.5)
                subprocess.run([xd, "windowmove", pair[1], str(hw), "0"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=1.5)
                subprocess.run([xd, "windowsize", pair[1], str(sw - hw), str(sh)], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=1.5)
                managed["split_pair"] = (pair, sw, sh)
        elif len(wids) >= 1:
            managed.pop("split_pair", None)
            for w in wids:
                if managed.get(w) != ("full", sw, sh):
                    subprocess.run([xd, "windowmove", w, "0", "0"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=1.5)
                    subprocess.run([xd, "windowsize", w, str(sw), str(sh)], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=1.5)
                    managed[w] = ("full", sw, sh)
    except Exception:
        pass
    time.sleep(1.6)
"""

_CONSOLE_TOKEN = secrets.token_urlsafe(24)
_LOOPBACK_CONSOLE_LOCK = threading.Lock()
_LOOPBACK_CONSOLE_PORT: int = 0

_ORCA_WEB_CONSOLE_HTML = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8"/>
<title>__TITLE__ · Virtual Desktop Console</title>
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body { background: #070b14; color: #e2e8f0; font-family: 'DejaVu Sans Mono', 'JetBrains Mono', monospace; height: 100vh; display: flex; flex-direction: column; overflow: hidden; }
  header { background: #0e1422; border-bottom: 1px solid #1e293b; padding: 10px 16px; display: flex; align-items: center; justify-content: space-between; }
  .badge { background: rgba(6,182,212,0.16); border: 1px solid rgba(6,182,212,0.45); color: #67e8f9; padding: 3px 10px; border-radius: 999px; font-size: 12px; font-weight: 700; }
  .meta { color: #94a3b8; font-size: 12px; }
  .quick-btns button { background: #131c2e; border: 1px solid #334155; color: #cbd5e1; padding: 4px 10px; border-radius: 6px; cursor: pointer; font-size: 11px; margin-left: 6px; }
  .quick-btns button:hover { border-color: #38bdf8; color: #fff; }
  main { flex: 1; display: grid; grid-template-columns: 1.65fr 1fr; gap: 10px; padding: 10px; min-height: 0; }
  .panel { background: #0b101b; border: 1px solid #1e293b; border-radius: 10px; display: flex; flex-direction: column; min-height: 0; overflow: hidden; }
  .panel-hdr { background: #111827; border-bottom: 1px solid #1e293b; padding: 8px 12px; font-size: 12px; font-weight: 700; color: #a7f3d0; display: flex; justify-content: space-between; }
  .panel-hdr.amber { color: #fde68a; }
  pre { flex: 1; padding: 12px; overflow-y: auto; font-size: 12.5px; line-height: 1.55; white-space: pre-wrap; word-break: break-all; color: #e2e8f0; }
  #procs { font-size: 11.5px; color: #94a3b8; }
  form { display: flex; border-top: 1px solid #1e293b; background: #0e1422; padding: 8px; gap: 8px; }
  .prompt { color: #38bdf8; font-weight: bold; align-self: center; padding-left: 4px; }
  input { flex: 1; background: #070b14; border: 1px solid #334155; color: #f8fafc; border-radius: 6px; padding: 7px 10px; font-family: inherit; font-size: 12.5px; outline: none; }
  input:focus { border-color: #06b6d4; }
  button.run { background: #0284c7; border: none; color: white; font-weight: 700; padding: 0 16px; border-radius: 6px; cursor: pointer; }
</style>
</head>
<body>
  <header>
    <div style="display:flex;align-items:center;gap:12px;">
      <span class="badge">● __TITLE__</span>
      <span class="meta">Host: __HOST__ &nbsp;|&nbsp; Display: __DISPLAY__ &nbsp;|&nbsp; CLI: __CLI__</span>
    </div>
    <div class="quick-btns">
      <button onclick="runCmd('__CLI_CMD__ --version || which __CLI_CMD__')">检测 CLI</button>
      <button onclick="runCmd('pwd && ls -la')">查看工作区</button>
      <button onclick="runCmd('git status -sb 2>/dev/null || ls -lt | head -n 15')">Git 状态</button>
      <button onclick="openUrl('__DEFAULT_URL__')">打开官方 Web</button>
    </div>
  </header>
  <main>
    <section class="panel">
      <div class="panel-hdr"><span>Interactive Agent Terminal (__WORKSPACE__)</span><span id="status">Ready</span></div>
      <pre id="term">[__HOST__ __DISPLAY__] __TITLE__ 虚拟桌面工作台已就绪。
可在下方直接输入命令执行（例如 `__CLI_CMD__ --help`、`ls -la`、启动本地服务或调试脚本）：
</pre>
      <form onsubmit="submitForm(event)">
        <span class="prompt">$</span>
        <input id="cmd" autofocus autocomplete="off" placeholder="输入 Shell / __CLI_CMD__ 命令并回车..." />
        <button class="run" type="submit">执行</button>
      </form>
    </section>
    <section class="panel">
      <div class="panel-hdr amber"><span>Live Bot &amp; Browser Activity (__HOST__)</span><span id="ts">-</span></div>
      <pre id="procs">正在扫描当前主机上的活跃 Agent 与浏览器进程...</pre>
    </section>
  </main>
<script>
const TOKEN = "__TOKEN__";
const BOT = "__BOT__";
const WS_DIR = "__WORKSPACE__";
const term = document.getElementById('term');
const cmdInput = document.getElementById('cmd');
const statusEl = document.getElementById('status');

async function runCmd(command) {
  if (!command) return;
  term.textContent += "\\n$ " + command + "\\n";
  term.scrollTop = term.scrollHeight;
  statusEl.textContent = "Running...";
  try {
    const r = await fetch(`/exec?token=${encodeURIComponent(TOKEN)}`, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({cmd: command, cwd: WS_DIR, bot: BOT})
    });
    const d = await r.json();
    term.textContent += (d.output || "(no output)") + `\\n[exit ${d.exit_code}]\\n`;
  } catch (e) {
    term.textContent += "[error] " + e.message + "\\n";
  }
  statusEl.textContent = "Ready";
  term.scrollTop = term.scrollHeight;
}
function submitForm(e) {
  e.preventDefault();
  const v = cmdInput.value.trim();
  if (!v) return;
  cmdInput.value = '';
  runCmd(v);
}
function openUrl(u) {
  if (u) window.open(u, '_blank');
}
async function pollProcs() {
  try {
    const r = await fetch(`/procs?token=${encodeURIComponent(TOKEN)}&bot=${encodeURIComponent(BOT)}`);
    const d = await r.json();
    document.getElementById('procs').textContent = (d.lines || []).join("\\n") || "暂无活跃子进程";
    document.getElementById('ts').textContent = d.time || "";
  } catch {}
}
pollProcs();
setInterval(pollProcs, 2200);
</script>
</body>
</html>
"""


def _ensure_loopback_console_server() -> int:
    """Start a tiny 127.0.0.1-only HTTP console server for Chrome `--app` inside CLI-bot Xvfb displays."""
    global _LOOPBACK_CONSOLE_PORT
    with _LOOPBACK_CONSOLE_LOCK:
        if _LOOPBACK_CONSOLE_PORT > 0:
            return _LOOPBACK_CONSOLE_PORT
        import http.server

        class _Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_args: Any) -> None:
                return

            def _check_token(self, qs: dict[str, list[str]]) -> bool:
                return (qs.get("token") or [""])[0] == _CONSOLE_TOKEN

            def do_GET(self) -> None:
                parsed = urllib.parse.urlparse(self.path)
                qs = urllib.parse.parse_qs(parsed.query)
                if not self._check_token(qs):
                    self.send_response(403)
                    self.end_headers()
                    return
                bot_id = normalize_bot_id((qs.get("bot") or ["claude"])[0])
                spec = BOT_SPECS.get(bot_id) or {}
                if parsed.path == "/console":
                    ws_dir = (qs.get("ws") or [str(Path.home())])[0]
                    disp = (qs.get("disp") or [""])[0]
                    cli_name = str(spec.get("cli_bin") or bot_id)
                    cli_full = _which(cli_name) or cli_name
                    html = (
                        _ORCA_WEB_CONSOLE_HTML
                        .replace("__TITLE__", str(spec.get("display_name") or bot_id))
                        .replace("__BOT__", bot_id)
                        .replace("__HOST__", socket.gethostname())
                        .replace("__DISPLAY__", disp)
                        .replace("__CLI__", cli_full)
                        .replace("__CLI_CMD__", cli_name)
                        .replace("__WORKSPACE__", ws_dir.replace('"', ""))
                        .replace("__DEFAULT_URL__", str(spec.get("default_url") or "https://www.google.com/"))
                        .replace("__TOKEN__", _CONSOLE_TOKEN)
                    )
                    body = html.encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if parsed.path == "/procs":
                    uid = os.getuid()
                    kws = (bot_id.lower(), "claude", "codex", "agy", "antigravity", "cursor", "workbuddy", "openab", "playwright", "chrome")
                    lines: list[str] = []
                    for p in sorted(glob.glob("/proc/[0-9]*/cmdline"), key=lambda x: int(x.split("/")[2]))[-450:]:
                        pid = p.split("/")[2]
                        try:
                            if os.stat(p).st_uid != uid:
                                continue
                            cmd = Path(p).read_bytes().replace(b"\x00", b" ").decode("utf-8", "ignore").strip()
                            if not cmd or "--type=" in cmd or "crashpad" in cmd:
                                continue
                            if any(k in cmd.lower() for k in kws):
                                lines.append(f"PID {pid:>7} | {cmd[:115]}")
                        except Exception:
                            pass
                    out = json.dumps({"ok": True, "time": time.strftime("%H:%M:%S"), "lines": lines[-38:]}, ensure_ascii=False).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Length", str(len(out)))
                    self.end_headers()
                    self.wfile.write(out)
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self) -> None:
                parsed = urllib.parse.urlparse(self.path)
                qs = urllib.parse.parse_qs(parsed.query)
                if not self._check_token(qs) or parsed.path != "/exec":
                    self.send_response(403)
                    self.end_headers()
                    return
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(min(length, 65536))
                data = json.loads(raw.decode("utf-8", errors="replace") or "{}")
                cmd = str(data.get("cmd") or "").strip()
                cwd = str(data.get("cwd") or str(Path.home()))
                if not os.path.isdir(cwd):
                    cwd = str(Path.home())
                env = dict(os.environ, PATH=_extra_path())
                try:
                    cp = subprocess.run(["bash", "-lc", cmd], cwd=cwd, env=env, capture_output=True, text=True, timeout=25.0)
                    res = {"ok": cp.returncode == 0, "exit_code": cp.returncode, "output": ((cp.stdout or "") + (cp.stderr or ""))[-16000:]}
                except subprocess.TimeoutExpired:
                    res = {"ok": False, "exit_code": 124, "output": "[command timed out after 25s]"}
                except Exception as exc:
                    res = {"ok": False, "exit_code": 1, "output": str(exc)}
                out = json.dumps(res, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

        class _ThreadedHTTPServer(http.server.ThreadingHTTPServer):
            daemon_threads = True

        srv = _ThreadedHTTPServer(("127.0.0.1", 0), _Handler)
        _LOOPBACK_CONSOLE_PORT = int(srv.server_address[1])
        threading.Thread(target=srv.serve_forever, name="agui-bot-loopback-console", daemon=True).start()
        return _LOOPBACK_CONSOLE_PORT


class LocalBotDesktopManager:
    """Manages per-bot Xvfb displays, native apps/browsers, frame capture, and X11 input on this host."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._sessions: dict[str, dict[str, Any]] = {}
        self._capture_locks: dict[str, threading.Lock] = {}
        self._mss_cache: dict[str, Any] = {}
        self._xlib_cache: dict[str, Any] = {}
        self._xtest_lock = threading.Lock()
        self._catalog_lock = threading.Lock()
        self._list_cache: tuple[float, dict[str, Any]] = (0.0, {})
        self._last_proc_scan: tuple[float, dict[str, list[dict[str, Any]]]] = (0.0, {})
        self._win_cache: dict[str, tuple[float, list[dict[str, str]], dict[str, str]]] = {}
        self._frame_micro_cache: dict[tuple[str, int, int], tuple[float, dict[str, Any]]] = {}

    def invalidate_catalog_cache(self) -> None:
        _invalidate_proc_scan_cache()
        self._list_cache = (0.0, {})

    def _adopt_surviving_sessions(self, proc_map: dict[str, list[dict[str, Any]]]) -> None:
        """Re-adopt surviving per-bot isolated Xvfb sessions (`xauth-<bot>-<num>-*`) across daemon/UI restarts."""
        run_dir = _runtime_base_dir()
        for auth_p in sorted(run_dir.glob("xauth-*-*")):
            m = re.fullmatch(r"xauth-([a-zA-Z0-9_-]+)-(\d+)-[0-9a-f]+", auth_p.name)
            if not m:
                continue
            raw_bot, num_s = m.group(1), m.group(2)
            num = int(num_s)
            disp = f":{num}"
            lpid = _read_display_lock_pid(num)
            if not _x11_socket_exists(num) or not _pid_alive(lpid):
                with contextlib.suppress(OSError):
                    auth_p.unlink()
                continue
            xvfb_auth = _read_proc_xauth(lpid)
            if xvfb_auth and os.path.abspath(xvfb_auth) != os.path.abspath(str(auth_p)):
                continue
            b = normalize_bot_id(raw_bot)
            with self._lock:
                cur = self._sessions.get(b)
                if cur and cur.get("display") == disp and _pid_alive(int(cur.get("xvfb_pid") or 0)):
                    continue
                plist = proc_map.get(disp) or []
                wm_pid = None
                launched: list[dict[str, Any]] = []
                ws_dir = ""
                for p in plist:
                    c = p["cmd"]
                    if "agui_wm_helper" in c:
                        wm_pid = p["pid"]
                    else:
                        ident = _extract_proc_identity(c)
                        if ident.get("workspace") and not ws_dir:
                            ws_dir = ident["workspace"]
                        launched.append({"role": ident.get("role") or "app", "pid": p["pid"], "bin": c.split()[0]})
                self._sessions[b] = {
                    "bot_id": b,
                    "display": disp,
                    "auth_file": str(auth_p),
                    "xvfb_proc": None,
                    "xvfb_pid": lpid,
                    "wm_proc": None,
                    "wm_pid": wm_pid,
                    "launched": launched,
                    "workspace": ws_dir,
                    "created_at": auth_p.stat().st_mtime,
                    "updated_at": time.time(),
                }

    def _list_windows_cached(self, display: str, auth_file: str = "", ttl: float = 3.2) -> tuple[list[dict[str, str]], dict[str, str]]:
        now = time.monotonic()
        cached = self._win_cache.get(display)
        if cached and (now - cached[0]) < ttl:
            return cached[1], cached[2]
        wins, active = self.list_windows(display, auth_file)
        self._win_cache[display] = (now, wins, active)
        return wins, active

    def _proc_map_cached(self, ttl: float = 3.5) -> dict[str, list[dict[str, Any]]]:
        by_disp, _, _ = _scan_host_processes_cached(ttl=ttl)
        return by_disp

    def _drop_xlib(self, display: str) -> None:
        inst = self._xlib_cache.pop(display, None)
        if inst is not None:
            with contextlib.suppress(Exception):
                inst.close()

    def _xlib_pointer_fast(
        self,
        display: str,
        auth_file: str,
        ev_type: str,
        x: int,
        y: int,
        *,
        button: int = 1,
        delta_y: float = 0.0,
    ) -> bool:
        """Zero-subprocess pure-Python Xlib XTEST pointer motion & button injection (~0.3ms)."""
        try:
            from Xlib import X, display as xdisplay  # type: ignore
            from Xlib.ext import xtest  # type: ignore
        except Exception:
            return False

        with self._xtest_lock:
            for attempt in range(2):
                try:
                    d = self._xlib_cache.get(display)
                    if d is None:
                        xauth = _resolve_display_xauth(display, auth_file)
                        old_xa = os.environ.get("XAUTHORITY")
                        try:
                            if xauth:
                                os.environ["XAUTHORITY"] = xauth
                            else:
                                os.environ.pop("XAUTHORITY", None)
                            d = xdisplay.Display(display)
                            self._xlib_cache[display] = d
                        finally:
                            if old_xa is not None:
                                os.environ["XAUTHORITY"] = old_xa
                            else:
                                os.environ.pop("XAUTHORITY", None)
                    ix, iy = int(x), int(y)
                    xtest.fake_input(d, X.MotionNotify, 0, X.CurrentTime, X.NONE, ix, iy)
                    with contextlib.suppress(Exception):
                        d.screen().root.warp_pointer(ix, iy)
                    if ev_type == "mousemove":
                        d.sync()
                        return True
                    d.flush()
                    if ev_type == "wheel":
                        wbtn = 5 if delta_y > 0 else 4
                        for _ in range(3):
                            xtest.fake_input(d, X.ButtonPress, wbtn)
                            xtest.fake_input(d, X.ButtonRelease, wbtn)
                        d.sync()
                        return True
                    # Focus & raise window under pointer BEFORE ButtonPress on virtual displays (bare Xvfb / WM frames)
                    if ev_type in ("mousedown", "click", "dblclick") and display != ":0":
                        with contextlib.suppress(Exception):
                            d.sync()
                            qp = d.screen().root.query_pointer()
                            top_child = getattr(qp, "child", None) if qp else None
                            if top_child and top_child != X.NONE:
                                with contextlib.suppress(Exception):
                                    top_child.raise_window()
                                target_win = top_child
                                cur_w = top_child
                                for _ in range(4):
                                    sub_qp = cur_w.query_pointer()
                                    sub_c = getattr(sub_qp, "child", None) if sub_qp else None
                                    if not sub_c or sub_c == X.NONE:
                                        break
                                    attrs = sub_c.get_attributes()
                                    if getattr(attrs, "map_state", 0) == X.IsViewable and getattr(attrs, "win_class", 1) == X.InputOutput:
                                        target_win = sub_c
                                    cur_w = sub_c
                                with contextlib.suppress(Exception):
                                    target_win.set_input_focus(X.RevertToPointerRoot, X.CurrentTime)
                                d.sync()
                    btn = 3 if ev_type == "rightclick" else max(1, min(int(button or 1), 5))
                    if ev_type == "mousedown":
                        xtest.fake_input(d, X.ButtonPress, btn)
                    elif ev_type == "mouseup":
                        xtest.fake_input(d, X.ButtonRelease, btn)
                    elif ev_type == "dblclick":
                        for _ in range(2):
                            xtest.fake_input(d, X.ButtonPress, btn)
                            xtest.fake_input(d, X.ButtonRelease, btn)
                    else:
                        xtest.fake_input(d, X.ButtonPress, btn)
                        xtest.fake_input(d, X.ButtonRelease, btn)
                    d.sync()
                    return True
                except Exception:
                    self._drop_xlib(display)
                    if attempt == 1:
                        return False
        return False

    def _get_capture_lock(self, display: str) -> threading.Lock:
        with self._lock:
            lk = self._capture_locks.get(display)
            if lk is None:
                lk = threading.Lock()
                self._capture_locks[display] = lk
            return lk

    def _drop_mss(self, display: str) -> None:
        inst = self._mss_cache.pop(display, None)
        if inst is not None:
            with contextlib.suppress(Exception):
                inst.close()

    def _preferred_display_num(self, bot_id: str) -> int:
        spec = BOT_SPECS.get(bot_id)
        if spec and int(spec.get("slot_offset", -1)) >= 0:
            return BASE_DISPLAY_NUM + int(spec["slot_offset"])
        digest = int(hashlib.sha1(bot_id.encode("utf-8")).hexdigest()[:4], 16)
        return BASE_DISPLAY_NUM + 12 + (digest % 20)

    def _allocate_and_start_xvfb(self, bot_id: str, width: int = 1440, height: int = 900) -> tuple[str, str, subprocess.Popen[Any]]:
        xvfb_bin = _which("Xvfb")
        if not xvfb_bin:
            raise RuntimeError(f"{SELF_HOST_ID} 未安装 Xvfb")
        pref = self._preferred_display_num(bot_id)
        candidates = [pref] + [n for n in range(BASE_DISPLAY_NUM, BASE_DISPLAY_NUM + 45) if n != pref]
        run_dir = _runtime_base_dir()

        for num in candidates:
            lpid = _read_display_lock_pid(num)
            if _pid_alive(lpid) or _x11_socket_exists(num):
                if not _pid_alive(lpid) and _x11_socket_exists(num):
                    # Stale socket left by crashed Xvfb owned by us
                    with contextlib.suppress(OSError):
                        os.unlink(f"/tmp/.X11-unix/X{num}")
                    with contextlib.suppress(OSError):
                        os.unlink(f"/tmp/.X{num}-lock")
                else:
                    continue

            auth_path = run_dir / f"xauth-{bot_id}-{num}-{secrets.token_hex(4)}"
            auth_path.write_bytes(_encode_xauthority(num))
            os.chmod(auth_path, 0o600)
            disp = f":{num}"
            proc = subprocess.Popen(
                [
                    xvfb_bin,
                    disp,
                    "-auth",
                    str(auth_path),
                    "-screen",
                    "0",
                    f"{width}x{height}x24",
                    "-nolisten",
                    "tcp",
                    "+extension",
                    "COMPOSITE",
                    "+extension",
                    "RANDR",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            deadline = time.monotonic() + 4.5
            ready = False
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    break
                if _x11_socket_exists(num) and _read_display_lock_pid(num) == proc.pid:
                    ready = True
                    break
                time.sleep(0.05)
            if ready:
                return disp, str(auth_path), proc
            with contextlib.suppress(Exception):
                proc.terminate()
            with contextlib.suppress(OSError):
                auth_path.unlink()
        raise RuntimeError(f"{SELF_HOST_ID} 无法分配空闲 Xvfb 显示器 (:{BASE_DISPLAY_NUM}..:{BASE_DISPLAY_NUM + 44})")

    def _start_window_helper(self, bot_id: str, display: str, auth_file: str, width: int = 1440, height: int = 900) -> subprocess.Popen[Any] | None:
        env = _build_x11_env(display, auth_file)
        for wm_name, wm_args in (
            ("openbox", []),
            ("fluxbox", []),
            ("jwm", []),
            ("xfwm4", ["--compositor=off"]),
            ("metacity", []),
        ):
            wm_bin = _which(wm_name)
            if wm_bin:
                return subprocess.Popen(
                    [wm_bin, *wm_args],
                    env=env,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
        xd = _which("xdotool")
        if not xd:
            return None
        helper_file = _runtime_base_dir() / "agui_wm_helper_v2.py"
        if not helper_file.is_file():
            helper_file.write_text(_WM_HELPER_SCRIPT, encoding="utf-8")
            os.chmod(helper_file, 0o755)
        mode_file = _tile_mode_path(display)
        mode_file.write_text("full", encoding="utf-8")
        return subprocess.Popen(
            [sys.executable, str(helper_file), display, xd, str(width), str(height), str(mode_file)],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )

    def _spawn_bot_software(
        self,
        bot_id: str,
        display: str,
        auth_file: str,
        *,
        workspace: str = "",
        url: str = "",
        launch_kind: str = "default",
    ) -> dict[str, Any]:
        """Launch the bot's native GUI IDE, companion browser, or graphical CLI console inside `display`."""
        spec = BOT_SPECS.get(bot_id) or {
            "id": bot_id,
            "display_name": bot_id,
            "kind": "cli_agent",
            "software": f"{bot_id} Workspace",
            "default_url": "",
        }
        env = _build_x11_env(display, auth_file)
        prof_root = _profiles_base_dir() / bot_id
        prof_root.mkdir(parents=True, exist_ok=True)
        ws_dir = workspace.strip() if workspace and os.path.isdir(workspace.strip()) else str(Path.home())
        kind = launch_kind if launch_kind != "default" else str(spec.get("kind") or "cli_agent")

        proxy_up = _clash_proxy_alive()
        if bot_id == "workbuddy":
            for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "all_proxy"):
                env.pop(k, None)
            env["NO_PROXY"] = "*"
            env["no_proxy"] = "*"
        elif proxy_up:
            env["http_proxy"] = "http://127.0.0.1:7890"
            env["https_proxy"] = "http://127.0.0.1:7890"
            env["HTTP_PROXY"] = "http://127.0.0.1:7890"
            env["HTTPS_PROXY"] = "http://127.0.0.1:7890"
            env.pop("ALL_PROXY", None)
            env.pop("all_proxy", None)
            env["NO_PROXY"] = "127.0.0.1,localhost,::1"
            env["no_proxy"] = "127.0.0.1,localhost,::1"

        launched: list[dict[str, Any]] = []

        if kind in ("native_ide", "ide"):
            ide_cmd = _discover_ide_binary(bot_id)
            if ide_cmd:
                ide_env = dict(env)
                args = [
                    *ide_cmd,
                    "--no-sandbox",
                    "--ozone-platform=x11",
                    "--disable-gpu",
                    "--disable-dev-shm-usage",
                    "--window-size=1440,900",
                    "--window-position=0,0",
                ]
                if bot_id == "workbuddy":
                    wb_home = prof_root / "wb-home"
                    _seed_isolated_ide_profile(bot_id, wb_home)
                    ide_env["HOME"] = str(wb_home)
                    args.append("--proxy-server=direct://")
                elif bot_id == "antigravity":
                    ide_prof = prof_root / "ide-user-data"
                    _seed_isolated_ide_profile(bot_id, ide_prof)
                    args.append(f"--user-data-dir={ide_prof}")
                else:
                    ide_prof = prof_root / "ide-user-data"
                    _seed_isolated_ide_profile(bot_id, ide_prof)
                    args.extend([f"--user-data-dir={ide_prof}", "--new-window", ws_dir])
                p_ide = subprocess.Popen(
                    args,
                    cwd=ws_dir,
                    env=ide_env,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
                launched.append({"role": "ide", "pid": p_ide.pid, "bin": ide_cmd[0]})
            else:
                kind = "cli_agent"

        if kind in ("web_browser", "browser"):
            b_bin = _discover_browser_binary()
            if not b_bin:
                raise RuntimeError(f"{SELF_HOST_ID} 未找到 Chrome / Chromium 浏览器")
            b_prof = prof_root / "browser-profile"
            b_prof.mkdir(parents=True, exist_ok=True)
            target_url = (url or str(spec.get("default_url") or "https://www.google.com/")).strip()
            b_args = [
                b_bin,
                "--no-sandbox",
                "--ozone-platform=x11",
                "--disable-gpu",
                "--disable-software-rasterizer",
                "--disable-dev-shm-usage",
                "--no-first-run",
                "--no-default-browser-check",
                "--password-store=basic",
                "--use-mock-keychain",
                "--window-position=0,0",
                "--window-size=1440,900",
                f"--user-data-dir={b_prof}",
            ]
            if proxy_up and bot_id != "workbuddy":
                b_args.append("--proxy-server=http://127.0.0.1:7890")
            b_args.append(target_url)
            p_br = subprocess.Popen(
                b_args,
                cwd=ws_dir,
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            launched.append({"role": "browser", "pid": p_br.pid, "bin": b_bin, "url": target_url})

        if kind in ("cli_agent", "terminal"):
            b_bin = _discover_browser_binary()
            if b_bin:
                c_port = _ensure_loopback_console_server()
                c_prof = prof_root / "console-app-profile"
                c_prof.mkdir(parents=True, exist_ok=True)
                qs = urllib.parse.urlencode({
                    "bot": bot_id,
                    "ws": ws_dir,
                    "disp": display,
                    "token": _CONSOLE_TOKEN,
                })
                console_url = f"http://127.0.0.1:{c_port}/console?{qs}"
                c_env = dict(env)
                c_env["NO_PROXY"] = "127.0.0.1,localhost,::1"
                c_env["no_proxy"] = "127.0.0.1,localhost,::1"
                c_args = [
                    b_bin,
                    "--no-sandbox",
                    "--ozone-platform=x11",
                    "--disable-gpu",
                    "--disable-dev-shm-usage",
                    "--no-first-run",
                    "--no-default-browser-check",
                    "--password-store=basic",
                    "--use-mock-keychain",
                    "--window-position=0,0",
                    "--window-size=1440,900",
                    f"--user-data-dir={c_prof}",
                    f"--app={console_url}",
                ]
                if proxy_up:
                    c_args.extend(["--proxy-server=http://127.0.0.1:7890", "--proxy-bypass-list=127.0.0.1;localhost;::1"])
                p_con = subprocess.Popen(
                    c_args,
                    cwd=ws_dir,
                    env=c_env,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
                launched.append({"role": "console", "pid": p_con.pid, "bin": b_bin, "url": console_url})

        return {"launched": launched, "workspace": ws_dir}

    def list_windows(self, display: str, auth_file: str = "") -> tuple[list[dict[str, str]], dict[str, str]]:
        num_s = str(display or "").lstrip(":").split(".")[0]
        if not num_s.isdigit() or not _x11_socket_exists(int(num_s)):
            return [], {"id": "", "title": ""}
        env = _build_x11_env(display, auth_file)
        xd = _which("xdotool")
        if not xd:
            return [], {"id": "", "title": ""}
        wins: list[dict[str, str]] = []
        active = {"id": "", "title": ""}
        try:
            cp_a = subprocess.run([xd, "getactivewindow"], env=env, capture_output=True, text=True, timeout=1.2)
            if cp_a.returncode == 0 and (cp_a.stdout or "").strip().isdigit():
                aid = int(cp_a.stdout.strip())
                cp_an = subprocess.run([xd, "getwindowname", str(aid)], env=env, capture_output=True, text=True, timeout=1.0)
                active = {"id": f"0x{aid:x}", "title": (cp_an.stdout or "").strip()[:90]}
        except Exception:
            pass
        try:
            cp = subprocess.run([xd, "search", "--onlyvisible", "--name", "."], env=env, capture_output=True, text=True, timeout=1.8)
            if cp.returncode == 0:
                for line in (cp.stdout or "").splitlines():
                    w_dec = line.strip()
                    if not w_dec.isdigit():
                        continue
                    cp_n = subprocess.run([xd, "getwindowname", w_dec], env=env, capture_output=True, text=True, timeout=0.8)
                    title = (cp_n.stdout or "").strip()[:90]
                    if not title or title in _IGNORED_WIN_TITLES:
                        continue
                    wins.append({"id": f"0x{int(w_dec):x}", "title": title})
        except Exception:
            pass
        return wins, active

    def resolve_effective_display(self, bot_id: str, mode: str = "auto", *, auto_start: bool = False, workspace: str = "", url: str = "") -> dict[str, Any]:
        b = normalize_bot_id(bot_id)
        if b.startswith("xdisplay_"):
            num = int(b.split("_", 1)[1])
            disp = f":{num}"
            ready = _x11_socket_exists(num)
            return {
                "bot_id": b,
                "host_id": SELF_HOST_ID,
                "mode": "live",
                "source": "raw_xdisplay",
                "display": disp if ready else "",
                "auth_file": _resolve_display_xauth(disp) if ready else "",
                "ready": ready,
            }
        if b == "display0" or mode == "display0":
            ready = _x11_socket_exists(0)
            auth0 = _resolve_display_xauth(":0")
            return {
                "bot_id": b,
                "host_id": SELF_HOST_ID,
                "mode": "display0",
                "source": "physical_display0",
                "display": ":0",
                "auth_file": auth0,
                "ready": ready,
            }

        if mode in ("auto", "live"):
            live_disp, live_procs = _find_live_bot_display(b, self._proc_map_cached())
            if live_disp:
                return {
                    "bot_id": b,
                    "host_id": SELF_HOST_ID,
                    "mode": mode,
                    "source": "live_bot_xvfb",
                    "display": live_disp,
                    "auth_file": _resolve_display_xauth(live_disp),
                    "ready": True,
                    "live_processes": live_procs,
                }

        with self._lock:
            sess = self._sessions.get(b)
            if sess:
                disp = str(sess.get("display") or "")
                num_s = disp.lstrip(":").split(".")[0]
                xvfb_proc = sess.get("xvfb_proc")
                alive = bool(num_s.isdigit() and _x11_socket_exists(int(num_s)) and (xvfb_proc is None or xvfb_proc.poll() is None))
                if alive:
                    app_procs = [p for p in (sess.get("launched") or []) if _pid_alive(int(p.get("pid") or 0))]
                    if auto_start and not app_procs:
                         wins, _ = self.list_windows(disp, str(sess.get("auth_file") or ""))
                         if not wins:
                             sp = self._spawn_bot_software(b, disp, str(sess.get("auth_file") or ""), workspace=workspace, url=url)
                             sess["launched"] = sp["launched"]
                    return {
                        "bot_id": b,
                        "host_id": SELF_HOST_ID,
                        "mode": "isolated",
                        "source": "isolated_xvfb",
                        "display": disp,
                        "auth_file": str(sess.get("auth_file") or ""),
                        "ready": True,
                        "xvfb_pid": sess.get("xvfb_pid"),
                        "launched": sess.get("launched") or [],
                        "workspace": sess.get("workspace") or "",
                    }
                self._sessions.pop(b, None)
                if disp:
                    self._drop_mss(disp)

        if not auto_start:
            return {
                "bot_id": b,
                "host_id": SELF_HOST_ID,
                "mode": "isolated",
                "source": "sleeping",
                "display": "",
                "auth_file": "",
                "ready": False,
            }

        return self.ensure_bot_desktop(b, workspace=workspace, url=url, mode=mode)

    def ensure_bot_desktop(
        self,
        bot_id: str,
        *,
        workspace: str = "",
        url: str = "",
        mode: str = "isolated",
        launch_kind: str = "default",
    ) -> dict[str, Any]:
        b = normalize_bot_id(bot_id)
        if b == "display0" or mode == "display0":
            return self.resolve_effective_display("display0", "display0")

        if mode in ("auto", "live") and launch_kind == "default":
            live_disp, live_procs = _find_live_bot_display(b)
            if live_disp:
                return {
                    "ok": True,
                    "bot_id": b,
                    "host_id": SELF_HOST_ID,
                    "mode": mode,
                    "source": "live_bot_xvfb",
                    "display": live_disp,
                    "auth_file": _resolve_display_xauth(live_disp),
                    "ready": True,
                    "live_processes": live_procs,
                }

        with self._lock:
            existing = self._sessions.get(b)
            if existing:
                disp = str(existing.get("display") or "")
                num_s = disp.lstrip(":").split(".")[0]
                xproc = existing.get("xvfb_proc")
                if num_s.isdigit() and _x11_socket_exists(int(num_s)) and (xproc is None or xproc.poll() is None):
                    if launch_kind != "default" or url:
                        sp = self._spawn_bot_software(
                            b,
                            disp,
                            str(existing.get("auth_file") or ""),
                            workspace=workspace or str(existing.get("workspace") or ""),
                            url=url,
                            launch_kind=launch_kind,
                        )
                        existing["launched"] = [*(existing.get("launched") or []), *sp["launched"]]
                    existing["updated_at"] = time.time()
                    return {
                        "ok": True,
                        "bot_id": b,
                        "host_id": SELF_HOST_ID,
                        "mode": "isolated",
                        "source": "isolated_xvfb",
                        "display": disp,
                        "auth_file": str(existing.get("auth_file") or ""),
                        "ready": True,
                        "xvfb_pid": existing.get("xvfb_pid"),
                        "launched": existing.get("launched") or [],
                        "workspace": existing.get("workspace") or "",
                    }

            disp, auth_file, xvfb_proc = self._allocate_and_start_xvfb(b)
            wm_proc = self._start_window_helper(b, disp, auth_file)
            spawn_info = self._spawn_bot_software(
                b,
                disp,
                auth_file,
                workspace=workspace,
                url=url,
                launch_kind=launch_kind,
            )
            rec = {
                "bot_id": b,
                "display": disp,
                "auth_file": auth_file,
                "xvfb_proc": xvfb_proc,
                "xvfb_pid": xvfb_proc.pid,
                "wm_proc": wm_proc,
                "wm_pid": wm_proc.pid if wm_proc else None,
                "launched": spawn_info["launched"],
                "workspace": spawn_info["workspace"],
                "created_at": time.time(),
                "updated_at": time.time(),
            }
            self._sessions[b] = rec
            return {
                "ok": True,
                "bot_id": b,
                "host_id": SELF_HOST_ID,
                "mode": "isolated",
                "source": "isolated_xvfb",
                "display": disp,
                "auth_file": auth_file,
                "ready": True,
                "xvfb_pid": xvfb_proc.pid,
                "launched": spawn_info["launched"],
                "workspace": spawn_info["workspace"],
            }

    def stop_bot_desktop(self, bot_id: str) -> dict[str, Any]:
        b = normalize_bot_id(bot_id)
        if b == "display0":
            return {"ok": False, "error": "不能关闭宿主物理桌面 :0"}
        with self._lock:
            sess = self._sessions.pop(b, None)
        if not sess:
            return {"ok": True, "bot_id": b, "host_id": SELF_HOST_ID, "stopped": False}
        disp = str(sess.get("display") or "")
        if disp:
            self._drop_mss(disp)
            self._drop_xlib(disp)
        for item in reversed(sess.get("launched") or []):
            pid = int(item.get("pid") or 0)
            if _pid_alive(pid):
                with contextlib.suppress(OSError):
                    os.killpg(pid, signal.SIGTERM)
                with contextlib.suppress(OSError):
                    os.kill(pid, signal.SIGTERM)
        for p_key, pid_key in (("wm_proc", "wm_pid"), ("xvfb_proc", "xvfb_pid")):
            proc = sess.get(p_key)
            raw_pid = int(sess.get(pid_key) or 0)
            if proc is not None and proc.poll() is None:
                with contextlib.suppress(Exception):
                    proc.terminate()
                    proc.wait(timeout=1.5)
                if proc.poll() is None:
                    with contextlib.suppress(Exception):
                        proc.kill()
            elif _pid_alive(raw_pid):
                with contextlib.suppress(OSError):
                    os.kill(raw_pid, signal.SIGTERM)
        auth_file = str(sess.get("auth_file") or "")
        if auth_file and os.path.isfile(auth_file):
            with contextlib.suppress(OSError):
                os.unlink(auth_file)
        return {"ok": True, "bot_id": b, "host_id": SELF_HOST_ID, "stopped": True, "display": disp}

    def _apply_tile_mode_now(self, display: str, auth_file: str, tile_mode: str, width: int = 1440, height: int = 900) -> dict[str, Any]:
        mode_file = _tile_mode_path(display)
        mode_file.write_text(tile_mode, encoding="utf-8")
        xd = _which("xdotool")
        wins, _ = self.list_windows(display, auth_file)
        if not xd or not wins:
            return {"tile_mode": tile_mode, "windows": wins}
        env = _build_x11_env(display, auth_file)
        if tile_mode == "split" and len(wins) >= 2:
            hw = width // 2
            w_left = str(int(wins[0]["id"], 16))
            w_right = str(int(wins[-1]["id"], 16))
            for wid, wx, ww in ((w_left, 0, hw), (w_right, hw, width - hw)):
                subprocess.run([xd, "windowmove", wid, str(wx), "0"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=1.5)
                subprocess.run([xd, "windowsize", wid, str(ww), str(height)], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=1.5)
        else:
            for item in wins:
                wid = str(int(item["id"], 16))
                subprocess.run([xd, "windowmove", wid, "0", "0"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=1.5)
                subprocess.run([xd, "windowsize", wid, str(width), str(height)], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=1.5)
        return {"tile_mode": tile_mode, "windows": wins}

    def bot_action(self, bot_id: str, action: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        body = payload or {}
        act = str(action or "").strip().lower()
        b = normalize_bot_id(bot_id)
        ws = str(body.get("workspace") or "")
        url = str(body.get("url") or "")
        mode = str(body.get("mode") or "isolated")

        try:
            if act in ("start", "ensure", "wake"):
                return self.ensure_bot_desktop(b, workspace=ws, url=url, mode=mode)
            if act == "restart":
                self.stop_bot_desktop(b)
                return self.ensure_bot_desktop(b, workspace=ws, url=url, mode="isolated")
            if act == "stop":
                return self.stop_bot_desktop(b)
            if act in ("open_browser", "launch_browser"):
                return self.ensure_bot_desktop(b, workspace=ws, url=url, mode="isolated", launch_kind="browser")
            if act == "open_browser_split":
                base = self.ensure_bot_desktop(b, workspace=ws, mode="isolated")
                disp = str(base.get("display") or "")
                auth = str(base.get("auth_file") or "")
                wins, _ = self.list_windows(disp, auth) if disp else ([], {})
                has_browser = any("chrome" in (w.get("title") or "").lower() or "google" in (w.get("title") or "").lower() for w in wins)
                if len(wins) < 2 or url or not has_browser:
                    self.ensure_bot_desktop(b, workspace=ws, url=url, mode="isolated", launch_kind="browser")
                    time.sleep(0.9)
                tile_res = self._apply_tile_mode_now(disp, auth, "split") if disp else {}
                return {**base, "ok": True, **tile_res}
            if act in ("tile_split", "split"):
                resolved = self.resolve_effective_display(b, "isolated", auto_start=True, workspace=ws)
                disp = str(resolved.get("display") or "")
                auth = str(resolved.get("auth_file") or "")
                tile_res = self._apply_tile_mode_now(disp, auth, "split") if disp else {}
                return {"ok": True, "bot_id": b, "host_id": SELF_HOST_ID, "display": disp, **tile_res}
            if act in ("tile_maximize", "tile_full", "maximize"):
                resolved = self.resolve_effective_display(b, "isolated", auto_start=False)
                disp = str(resolved.get("display") or "")
                auth = str(resolved.get("auth_file") or "")
                tile_res = self._apply_tile_mode_now(disp, auth, "full") if disp else {}
                return {"ok": True, "bot_id": b, "host_id": SELF_HOST_ID, "display": disp, **tile_res}
            if act in ("open_ide", "launch_ide"):
                return self.ensure_bot_desktop(b, workspace=ws, url=url, mode="isolated", launch_kind="ide")
            if act in ("open_terminal", "launch_terminal"):
                return self.ensure_bot_desktop(b, workspace=ws, url=url, mode="isolated", launch_kind="terminal")
            if act in ("freefall_run", "freefall", "freefall_auto", "skydive"):
                return self.run_freefall(b, body)
            if act == "freefall_status":
                jid = str(body.get("job_id") or "").strip()
                if jid:
                    job = ffb.get_freefall_job(jid)
                    return {"ok": job is not None, "job": job, "error": "" if job else f"Unknown job_id {jid}"}
                return {"ok": True, "brain": ffb.brain_reachable(), "jobs": ffb.list_freefall_jobs(limit=15)}
            raise ValueError(f"Unsupported bot desktop action: {action}")
        finally:
            self.invalidate_catalog_cache()
            _invalidate_fleet_cache()

    def run_freefall(self, bot_id: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        body = payload or {}
        b = normalize_bot_id(bot_id)
        desk_mode = str(body.get("mode") or "auto")
        ff_mode = str(body.get("freefall_mode") or "drive").strip().lower()
        if ff_mode not in ("dry-run", "guide", "drive"):
            ff_mode = "drive"
        prompt = str(body.get("prompt") or body.get("text") or "").strip()
        timeout_sec = max(8.0, min(float(body.get("timeout_sec") or 48.0), 180.0))
        run_async = bool(body.get("async"))
        reason_code = str(body.get("reason_code") or "")
        context_hint = str(body.get("context_hint") or "")
        auto_approve = bool(body.get("auto_approve_confirmations", True))
        ws_dir = str(body.get("workspace") or "")

        resolved = self.resolve_effective_display(b, desk_mode, auto_start=True, workspace=ws_dir)
        if not resolved.get("ready"):
            return {
                "ok": False,
                "status": "display_not_ready",
                "error": f"{SELF_HOST_ID} Bot ({b}) 虚拟桌面未就绪",
            }
        target_label = format_bot_target(SELF_HOST_ID, b, desk_mode)

        def _cap() -> dict[str, Any]:
            return self.capture_frame(b, mode=desk_mode, quality=78, scale=1.0, prev_hash="")

        def _disp(ev: dict[str, Any]) -> dict[str, Any]:
            return self.dispatch_input(b, ev, mode=desk_mode)

        def _open_url(u: str) -> dict[str, Any]:
            return self.ensure_bot_desktop(b, workspace=ws_dir, url=u, mode="isolated", launch_kind="browser")

        runner_kwargs: dict[str, Any] = {
            "capture_fn": _cap,
            "dispatch_fn": _disp,
            "open_url_fn": _open_url,
            "mode": ff_mode,
            "timeout_sec": timeout_sec,
            "auto_approve_confirmations": auto_approve,
            "reason_code": reason_code,
            "context_hint": context_hint,
        }
        if run_async:
            return ffb.start_background_freefall_job(
                target_label=target_label,
                prompt=prompt,
                runner_kwargs=runner_kwargs,
            )
        return ffb.run_freefall_virtual_session_sync(
            target_label=target_label,
            prompt=prompt,
            **runner_kwargs,
        )

    def _describe_single_display(
        self,
        disp: str,
        plist: list[dict[str, Any]],
        managed_by_disp: dict[str, dict[str, Any]],
    ) -> dict[str, Any] | None:
        if disp == ":0":
            return None
        num_s = disp.lstrip(":").split(".")[0]
        if not num_s.isdigit() or not _x11_socket_exists(int(num_s)):
            return None
        num = int(num_s)
        host_short = "本机" if SELF_HOST_ID == "thinkbook" else "雷神"
        managed_sess = managed_by_disp.get(disp)
        auth_file = str(managed_sess.get("auth_file") or "") if managed_sess else _resolve_display_xauth(disp)

        owner_bot = str(managed_sess.get("bot_id") or "") if managed_sess else ""
        accounts: list[str] = []
        bot_hits: list[str] = []
        workspace = str(managed_sess.get("workspace") or "") if managed_sess else ""
        roles: set[str] = set()

        for p in plist:
            c = p["cmd"]
            if "agui_wm_helper" in c:
                continue
            ident = _extract_proc_identity(c)
            if ident["bot_id"] and ident["bot_id"] not in bot_hits:
                bot_hits.append(ident["bot_id"])
            if ident["account"] and ident["account"] not in accounts:
                accounts.append(ident["account"])
            if ident["workspace"] and not workspace:
                workspace = ident["workspace"]
            if ident["role"]:
                roles.add(ident["role"])

        if not owner_bot and bot_hits:
            owner_bot = bot_hits[0]

        if not plist and not managed_sess:
            return None

        wins, active_win = self._list_windows_cached(disp, auth_file, ttl=3.2)
        clean_wins = [{"id": w["id"], "title": _clean_win_title(w["title"])} for w in wins if _clean_win_title(w.get("title", ""))]
        primary_win = _clean_win_title(active_win.get("title") or "")
        if not primary_win or primary_win.lower().startswith("about:blank"):
            non_blank = [w["title"] for w in clean_wins if not w["title"].lower().startswith("about:blank")]
            primary_win = non_blank[0] if non_blank else (clean_wins[0]["title"] if clean_wins else "")
        short_win = _short_win_title(primary_win)

        is_managed = bool(managed_sess)
        if disp == ":98" and SELF_HOST_ID == "leishen":
            owner_bot = owner_bot or "recovery"
            owner_bot_label = "恢复桌面"
            category = "system"
            target = "recovery"
        elif is_managed and owner_bot:
            spec = BOT_SPECS.get(owner_bot) or {}
            owner_bot_label = str(spec.get("display_name") or owner_bot)
            k = str(spec.get("kind") or "cli_agent")
            category = "ide" if k == "native_ide" else ("terminal" if k == "cli_agent" else "browser")
            target = format_bot_target(SELF_HOST_ID, owner_bot, "isolated")
        else:
            spec = BOT_SPECS.get(owner_bot) or {}
            owner_bot_label = str(spec.get("display_name") or (owner_bot if owner_bot else "受控浏览器"))
            if "ide" in roles or (spec.get("kind") == "native_ide"):
                category = "ide"
            elif "console" in roles:
                category = "terminal"
            else:
                category = "browser"
            target = f"bot:{SELF_HOST_ID}:xdisplay_{num}"

        if disp == ":98" and SELF_HOST_ID == "leishen":
            title_label = "账号恢复桌面 (:98)"
        elif is_managed:
            kind_tag = "原生软件" if category == "ide" else ("终端工作台" if category == "terminal" else "独立浏览器")
            ws_leaf = Path(workspace).name if workspace and workspace != str(Path.home()) else ""
            title_label = f"{owner_bot_label} · {kind_tag}" + (f" ({ws_leaf})" if ws_leaf else "")
        elif accounts:
            if len(accounts) == 1:
                title_label = f"{owner_bot_label} · {accounts[0]}"
            else:
                title_label = f"{owner_bot_label} · {accounts[0]} 等{len(accounts)}号"
        elif owner_bot:
            title_label = f"{owner_bot_label}"
        elif short_win:
            title_label = f"虚拟窗口 · {short_win[:24]}"
        else:
            title_label = f"虚拟屏幕 {disp}"

        badge_label = f"{host_short} · {title_label} ({disp})"
        window_summary = short_win or ("待命 / 空白页" if plist else "无活跃窗口")
        sample_cmd = (plist[0]["cmd"][:180] if plist else "")
        search_blob = " ".join([
            SELF_HOST_ID,
            host_short,
            disp,
            str(num),
            owner_bot,
            owner_bot_label,
            " ".join(bot_hits),
            " ".join(accounts),
            title_label,
            window_summary,
            " ".join(w["title"] for w in clean_wins),
            workspace,
        ]).lower()

        return {
            "host_id": SELF_HOST_ID,
            "host_label": host_short,
            "display": disp,
            "display_num": num,
            "bot_id": owner_bot or f"xdisplay_{num}",
            "raw_bot_id": f"xdisplay_{num}",
            "owner_bot": owner_bot,
            "related_bots": bot_hits or ([owner_bot] if owner_bot else []),
            "owner_bot_label": owner_bot_label,
            "category": category,
            "is_managed": is_managed,
            "account": accounts[0] if accounts else "",
            "accounts": accounts,
            "workspace": workspace,
            "target": target,
            "raw_target": f"bot:{SELF_HOST_ID}:xdisplay_{num}",
            "title_label": title_label,
            "badge_label": badge_label,
            "window_title": window_summary,
            "window_count": len(clean_wins),
            "windows": clean_wins,
            "process_count": len(plist),
            "sample_cmd": sample_cmd,
            "search_text": search_blob,
        }

    def build_active_desktops(self, proc_map: dict[str, list[dict[str, Any]]] | None = None) -> list[dict[str, Any]]:
        pm = proc_map if proc_map is not None else self._proc_map_cached()
        self._adopt_surviving_sessions(pm)
        with self._lock:
            managed_by_disp = {
                str(s.get("display")): dict(s)
                for s in self._sessions.values()
                if s.get("display")
            }
        all_disps = sorted(
            set(pm.keys()) | set(managed_by_disp.keys()),
            key=lambda d: (
                0 if d in managed_by_disp else (1 if d != ":98" else 2),
                int(d.lstrip(":").split(".")[0]) if d.lstrip(":").split(".")[0].isdigit() else 9999,
            ),
        )
        items: list[dict[str, Any]] = []
        for disp in all_disps:
            rec = self._describe_single_display(disp, pm.get(disp) or [], managed_by_disp)
            if rec is not None:
                items.append(rec)
        return items

    def get_bot_info(self, bot_id: str, mode: str = "auto", *, include_windows: bool = True) -> dict[str, Any]:
        b = normalize_bot_id(bot_id)
        proc_map = self._proc_map_cached()
        self._adopt_surviving_sessions(proc_map)
        host_short = "本机" if SELF_HOST_ID == "thinkbook" else "雷神"

        if b.startswith("xdisplay_"):
            num = int(b.split("_", 1)[1])
            disp = f":{num}"
            with self._lock:
                managed_by_disp = {str(s.get("display")): dict(s) for s in self._sessions.values() if s.get("display")}
            desc = self._describe_single_display(disp, proc_map.get(disp) or [], managed_by_disp)
            ready = _x11_socket_exists(num)
            wins, active = (self._list_windows_cached(disp, _resolve_display_xauth(disp), ttl=3.0) if (ready and include_windows) else ([], {"id": "", "title": ""}))
            d_name = desc["title_label"] if desc else f"虚拟屏幕 {disp}"
            b_label = desc["badge_label"] if desc else f"{host_short} · 虚拟屏幕 ({disp})"
            return {
                "ok": True,
                "host_id": SELF_HOST_ID,
                "host_label": host_short,
                "hostname": socket.gethostname(),
                "bot_id": b,
                "owner_bot": desc.get("owner_bot") if desc else "",
                "account": desc.get("account") if desc else "",
                "accounts": desc.get("accounts") if desc else [],
                "target": format_bot_target(SELF_HOST_ID, b, mode),
                "display_name": d_name,
                "badge_label": b_label,
                "kind": "web_browser",
                "software": desc.get("owner_bot_label") if desc else f"虚拟屏幕 {disp}",
                "default_url": "",
                "ide_installed": False,
                "browser_installed": bool(_discover_browser_binary()),
                "mode": "live",
                "source": "raw_xdisplay",
                "display": disp if ready else "",
                "ready": ready,
                "tile_mode": "full",
                "live_display": disp if ready else "",
                "live_process_count": len(proc_map.get(disp) or []),
                "executing_now": bool(proc_map.get(disp)),
                "daemon_online": ready,
                "activity_summary": desc.get("window_title") if desc else "",
                "display0_ready": _x11_socket_exists(0),
                "windows": wins,
                "active_window": active,
                "workspace": desc.get("workspace") if desc else "",
            }

        spec = BOT_SPECS.get(b) or {
            "id": b,
            "display_name": b,
            "kind": "cli_agent",
            "software": f"{b} Workspace",
            "default_url": "",
        }
        resolved = self.resolve_effective_display(b, mode, auto_start=False)
        disp = str(resolved.get("display") or "")
        auth = str(resolved.get("auth_file") or "")
        wins, active = (self._list_windows_cached(disp, auth, ttl=3.0) if (disp and resolved.get("ready") and include_windows) else ([], {"id": "", "title": ""}))
        live_disp, live_procs = _find_live_bot_display(b, proc_map)
        ide_avail = bool(_discover_ide_binary(b)) if spec.get("kind") == "native_ide" else False
        runtime_act = _detect_bot_runtime_activity(b, proc_map)
        tile_mode = "full"
        if disp:
            mf = _tile_mode_path(disp)
            if mf.is_file():
                with contextlib.suppress(Exception):
                    tile_mode = mf.read_text(encoding="utf-8").strip() or "full"
        disp_name = str(spec.get("display_name") or b)
        badge_label = f"{host_short} · {disp_name}" + (f" ({disp})" if disp else "")
        return {
            "ok": True,
            "host_id": SELF_HOST_ID,
            "host_label": host_short,
            "hostname": socket.gethostname(),
            "bot_id": b,
            "owner_bot": b,
            "account": "",
            "accounts": [],
            "target": format_bot_target(SELF_HOST_ID, b, mode),
            "display_name": disp_name,
            "badge_label": badge_label,
            "kind": spec.get("kind") or "cli_agent",
            "software": spec.get("software") or b,
            "default_url": spec.get("default_url") or "",
            "ide_installed": ide_avail,
            "browser_installed": bool(_discover_browser_binary()),
            "mode": resolved.get("mode") or mode,
            "source": resolved.get("source") or "sleeping",
            "display": disp,
            "ready": bool(resolved.get("ready")),
            "tile_mode": tile_mode,
            "live_display": live_disp,
            "live_process_count": len(live_procs),
            "executing_now": bool(runtime_act.get("executing_now")),
            "daemon_online": bool(runtime_act.get("daemon_online")),
            "activity_summary": str(runtime_act.get("activity_summary") or ""),
            "display0_ready": _x11_socket_exists(0),
            "windows": wins,
            "active_window": active,
            "workspace": resolved.get("workspace") or "",
        }

    def list_all_bots(self, *, force: bool = False) -> dict[str, Any]:
        now = time.monotonic()
        if not force:
            c_ts, c_val = self._list_cache
            if c_val and (now - c_ts) < 3.5:
                return c_val
        with self._catalog_lock:
            now2 = time.monotonic()
            if not force:
                c_ts, c_val = self._list_cache
                if c_val and (now2 - c_ts) < 3.5:
                    return c_val
            proc_map = self._proc_map_cached(ttl=0.0 if force else 3.5)
            active_desktops = self.build_active_desktops(proc_map)
            desktops_by_bot: dict[str, list[dict[str, Any]]] = {}
            for d in active_desktops:
                rel = d.get("related_bots") or ([d["owner_bot"]] if d.get("owner_bot") else [])
                for rb in rel:
                    if rb:
                        desktops_by_bot.setdefault(rb, []).append(d)

            items: list[dict[str, Any]] = []
            ordered_ids = [
                "antigravity", "cursor", "workbuddy", "claude", "chatgpt",
                "geminiweb", "chatgptweb", "deepseekweb", "googleweb", "grokbot", "display0",
            ]
            with self._lock:
                extra_ids = [k for k in self._sessions if k not in ordered_ids]
            for bid in [*ordered_ids, *extra_ids]:
                info = self.get_bot_info(bid, "auto", include_windows=(bid != "display0"))
                b_desks = desktops_by_bot.get(bid) or []
                info["desktops"] = b_desks
                info["desktop_count"] = len(b_desks)
                if bid != "display0" and not info.get("live_display"):
                    ext_desks = [x for x in b_desks if not x.get("is_managed")]
                    if ext_desks:
                        info["live_display"] = ext_desks[0]["display"]
                        info["live_process_count"] = ext_desks[0]["process_count"]
                items.append(info)
            result = {
                "ok": True,
                "host_id": SELF_HOST_ID,
                "host_label": "本机" if SELF_HOST_ID == "thinkbook" else "雷神",
                "hostname": socket.gethostname(),
                "display0_ready": _x11_socket_exists(0),
                "bots": items,
                "active_desktops": active_desktops,
                "active_browsers": active_desktops,
                "ts": time.time(),
            }
            self._list_cache = (time.monotonic(), result)
            return result

    def _get_mss(self, display: str, auth_file: str = ""):
        import mss

        inst = self._mss_cache.get(display)
        if inst is not None:
            return inst
        xauth = _resolve_display_xauth(display, auth_file)
        old_xauth = os.environ.get("XAUTHORITY")
        try:
            if xauth:
                os.environ["XAUTHORITY"] = xauth
            else:
                os.environ.pop("XAUTHORITY", None)
            inst = mss.MSS(display=display)
            self._mss_cache[display] = inst
            return inst
        finally:
            if old_xauth is not None:
                os.environ["XAUTHORITY"] = old_xauth
            else:
                os.environ.pop("XAUTHORITY", None)

    def capture_frame(
        self,
        bot_id: str,
        *,
        mode: str = "auto",
        quality: int = 68,
        scale: float = 0.9,
        prev_hash: str = "",
        auto_start: bool = True,
    ) -> dict[str, Any]:
        resolved = self.resolve_effective_display(bot_id, mode, auto_start=auto_start)
        disp = str(resolved.get("display") or "")
        auth = str(resolved.get("auth_file") or "")
        if not disp or not resolved.get("ready"):
            raise RuntimeError(f"{SELF_HOST_ID} 上的 {bot_id} 虚拟桌面尚未启动")

        q = max(35, min(int(quality or 68), 92))
        sc = max(0.5, min(float(scale or 1.0), 1.0))
        target_str = format_bot_target(SELF_HOST_ID, bot_id, mode)
        micro_key = (disp, q, int(round(sc * 100)))
        now_m = time.monotonic()
        cached_f = self._frame_micro_cache.get(micro_key)
        if cached_f is not None and (now_m - cached_f[0]) < 0.028:
            cf = cached_f[1]
            if prev_hash and cf.get("raw_hash") == prev_hash:
                return {
                    **cf,
                    "unchanged": True,
                    "jpeg": b"",
                    "target": target_str,
                }
            return {**cf, "unchanged": False, "target": target_str}

        shot = None
        with self._get_capture_lock(disp):
            for attempt in range(2):
                try:
                    sct = self._get_mss(disp, auth)
                    mon = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
                    shot = sct.grab(mon)
                    break
                except Exception:
                    self._drop_mss(disp)
                    if attempt == 1:
                        raise

        orig_w, orig_h = shot.size
        out_w = max(2, int(round(orig_w * sc))) if sc < 0.99 else orig_w
        out_h = max(2, int(round(orig_h * sc))) if sc < 0.99 else orig_h

        np_mod = None
        try:
            import numpy as np  # type: ignore

            np_mod = np
            sample = np.ascontiguousarray(np.frombuffer(shot.bgra, dtype=np.uint32).reshape(orig_h, orig_w)[::3, ::3])
            raw_sig = hashlib.blake2b(sample, digest_size=12).hexdigest()
        except Exception:
            raw_sig = hashlib.blake2b(shot.bgra, digest_size=12).hexdigest()

        state_hash = f"{disp}:{raw_sig}:{q}:{out_w}x{out_h}"
        if prev_hash and state_hash == prev_hash:
            return {
                "unchanged": True,
                "raw_hash": state_hash,
                "jpeg": b"",
                "width": out_w,
                "height": out_h,
                "device_width": orig_w,
                "device_height": orig_h,
                "target": target_str,
                "display": disp,
                "source": resolved.get("source") or "",
                "stream_backend": f"x11-{SELF_HOST_ID}",
            }

        try:
            import cv2

            np = np_mod or __import__("numpy")
            arr4 = np.frombuffer(shot.bgra, dtype=np.uint8).reshape(orig_h, orig_w, 4)
            if out_w != orig_w or out_h != orig_h:
                resized = cv2.resize(arr4, (out_w, out_h), interpolation=cv2.INTER_LINEAR)[:, :, :3]
            else:
                resized = arr4[:, :, :3]
            ok, enc = cv2.imencode(".jpg", resized, [int(cv2.IMWRITE_JPEG_QUALITY), q])
            if not ok:
                raise RuntimeError("cv2.imencode failed")
            jpeg_bytes = enc.tobytes()
        except Exception:
            from PIL import Image

            img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
            if out_w != orig_w or out_h != orig_h:
                img = img.resize((out_w, out_h), Image.Resampling.BILINEAR)
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=q, optimize=False)
            jpeg_bytes = buf.getvalue()

        result_frame = {
            "unchanged": False,
            "raw_hash": state_hash,
            "jpeg": jpeg_bytes,
            "width": out_w,
            "height": out_h,
            "device_width": orig_w,
            "device_height": orig_h,
            "target": target_str,
            "display": disp,
            "source": resolved.get("source") or "",
            "stream_backend": f"x11-{SELF_HOST_ID}",
        }
        self._frame_micro_cache[micro_key] = (time.monotonic(), result_frame)
        return result_frame

    def dispatch_input(self, bot_id: str, event: dict[str, Any], *, mode: str = "auto") -> dict[str, Any]:
        resolved = self.resolve_effective_display(bot_id, mode, auto_start=True)
        disp = str(resolved.get("display") or "")
        auth = str(resolved.get("auth_file") or "")
        if not disp or not resolved.get("ready"):
            return {"ok": False, "error": f"{SELF_HOST_ID} 显示器未就绪"}

        env = _build_x11_env(disp, auth)
        xd = _which("xdotool")
        if not xd:
            return {"ok": False, "error": f"{SELF_HOST_ID} 未安装 xdotool"}

        ev_type = str(event.get("type") or "").strip().lower()
        self._frame_micro_cache.clear()
        sw = max(1.0, float(event.get("stream_width") or 1440))
        sh = max(1.0, float(event.get("stream_height") or 900))
        dw = max(1.0, float(event.get("device_width") or sw))
        dh = max(1.0, float(event.get("device_height") or sh))

        def _scale_pt(vx: Any, vy: Any) -> tuple[int, int]:
            rx = max(0, min(int(round(float(vx or 0) * dw / sw)), int(dw) - 1))
            ry = max(0, min(int(round(float(vy or 0) * dh / sh)), int(dh) - 1))
            return rx, ry

        def _run_xd(args: list[str], timeout: float = 2.5) -> tuple[int, str]:
            cp = subprocess.run([xd, *args], env=env, capture_output=True, text=True, timeout=timeout)
            return cp.returncode, ((cp.stdout or "") + (cp.stderr or "")).strip()

        def _focus_under_pointer() -> None:
            rc_m, out_m = _run_xd(["getmouselocation", "--shell"], timeout=1.2)
            if rc_m == 0:
                for ln in out_m.splitlines():
                    if ln.startswith("WINDOW="):
                        wid = ln.split("=", 1)[1].strip()
                        if wid and wid != "0":
                            _run_xd(["windowactivate", wid], timeout=1.2)
                            _run_xd(["windowfocus", wid], timeout=1.2)
                        break

        if ev_type == "focus_window":
            wid_raw = str(event.get("window_id") or "").strip()
            if not wid_raw:
                return {"ok": False, "error": "Missing window_id"}
            wid_arg = str(int(wid_raw, 16)) if wid_raw.lower().startswith("0x") else wid_raw
            _run_xd(["windowactivate", wid_arg])
            _run_xd(["windowraise", wid_arg])
            rc, out = _run_xd(["windowfocus", "--sync", wid_arg])
            _, active = self.list_windows(disp, auth)
            return {"ok": rc == 0, "action": "focus_window", "active_window": active, "output": out}

        if ev_type in ("mousemove", "mousedown", "mouseup", "click", "dblclick", "rightclick", "wheel"):
            x, y = _scale_pt(event.get("x"), event.get("y"))
            btn_int = int(event.get("button") or 1)
            if self._xlib_pointer_fast(
                disp,
                auth,
                ev_type,
                x,
                y,
                button=btn_int,
                delta_y=float(event.get("delta_y") or 0.0),
            ):
                return {"ok": True, "action": ev_type, "x": x, "y": y, "fast": "xtest"}
            btn = str(btn_int)
            if ev_type == "mousemove":
                rc, _ = _run_xd(["mousemove", str(x), str(y)], timeout=1.2)
                return {"ok": rc == 0, "action": "mousemove", "x": x, "y": y}
            if ev_type == "wheel":
                dy = float(event.get("delta_y") or 0)
                wbtn = "5" if dy > 0 else "4"
                rc, out = _run_xd(["mousemove", str(x), str(y), "click", "--repeat", "3", wbtn])
                return {"ok": rc == 0, "action": "wheel", "output": out}
            if ev_type == "rightclick":
                btn = "3"
            if ev_type in ("mousedown", "click", "dblclick") and disp != ":0":
                _run_xd(["mousemove", str(x), str(y)], timeout=1.2)
                _focus_under_pointer()
            if ev_type == "dblclick":
                rc, out = _run_xd(["mousemove", str(x), str(y), "click", "--repeat", "2", "--delay", "50", btn])
            elif ev_type == "mousedown":
                rc, out = _run_xd(["mousemove", str(x), str(y), "mousedown", btn])
            elif ev_type == "mouseup":
                rc, out = _run_xd(["mousemove", str(x), str(y), "mouseup", btn])
            else:
                rc, out = _run_xd(["mousemove", str(x), str(y), "click", btn])
            return {"ok": rc == 0, "action": ev_type, "x": x, "y": y, "output": out}

        if ev_type == "drag":
            x1, y1 = _scale_pt(event.get("x1"), event.get("y1"))
            x2, y2 = _scale_pt(event.get("x2"), event.get("y2"))
            btn = str(int(event.get("button") or 1))
            rc, out = _run_xd(["mousemove", str(x1), str(y1), "mousedown", btn, "sleep", "0.04", "mousemove", "--sync", str(x2), str(y2), "mouseup", btn])
            return {"ok": rc == 0, "action": "drag", "output": out}

        if ev_type == "key":
            combo = _map_key_combo(
                str(event.get("key") or ""),
                ctrl=bool(event.get("ctrl")),
                alt=bool(event.get("alt")),
                shift=bool(event.get("shift")),
            )
            if not combo:
                return {"ok": False, "error": "Unsupported key"}
            rc, out = _run_xd(["key", "--clearmodifiers", combo])
            return {"ok": rc == 0, "action": "key", "combo": combo, "fast": "xdotool", "output": out}

        if ev_type in ("type", "paste_text", "type_exact"):
            txt = str(event.get("text") or "")
            if not txt:
                return {"ok": True, "action": "noop", "chars": 0}
            press_enter = bool(event.get("press_enter"))
            is_ascii = all(32 <= ord(c) <= 126 for c in txt)
            if ev_type == "type_exact" or (ev_type == "type" and len(txt) <= 2 and is_ascii):
                rc, out = _run_xd(["type", "--clearmodifiers", "--delay", "12", "--", txt], timeout=6.0)
                if rc == 0 and press_enter:
                    _run_xd(["key", "--clearmodifiers", "Return"])
                return {"ok": rc == 0, "action": ev_type, "chars": len(txt), "fast": "xtest", "output": out}

            xclip = _which("xclip")
            if xclip:
                cp_c = subprocess.run(
                    [xclip, "-i", "-selection", "clipboard"],
                    input=txt.encode("utf-8"),
                    env=env,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=2.0,
                )
                if cp_c.returncode == 0:
                    rc, out = _run_xd(["key", "--clearmodifiers", "ctrl+v"])
                    if rc == 0 and press_enter:
                        time.sleep(0.05)
                        _run_xd(["key", "--clearmodifiers", "Return"])
                    return {"ok": rc == 0, "action": ev_type, "chars": len(txt), "fast": "clipboard", "output": out}

            rc, out = _run_xd(["type", "--clearmodifiers", "--delay", "10", "--", txt], timeout=8.0)
            if rc == 0 and press_enter:
                _run_xd(["key", "--clearmodifiers", "Return"])
            return {"ok": rc == 0, "action": ev_type, "chars": len(txt), "fast": "xdotool", "output": out}

        if ev_type == "switch_ascii_ime":
            return {"ok": True, "action": "switch_ascii_ime", "ime_engine": "xkb:us::eng"}

        return {"ok": False, "error": f"Unsupported input event: {ev_type}"}


_KEY_MAP: dict[str, str] = {
    "Enter": "Return",
    "Return": "Return",
    "Backspace": "BackSpace",
    "Tab": "Tab",
    "Escape": "Escape",
    "Esc": "Escape",
    "Delete": "Delete",
    "Insert": "Insert",
    "Home": "Home",
    "End": "End",
    "PageUp": "Prior",
    "PageDown": "Next",
    "ArrowUp": "Up",
    "ArrowDown": "Down",
    "ArrowLeft": "Left",
    "ArrowRight": "Right",
    " ": "space",
    "Space": "space",
}


def _map_key_combo(key: str, *, ctrl: bool = False, alt: bool = False, shift: bool = False) -> str:
    k = str(key or "").strip()
    if not k:
        return ""
    base = _KEY_MAP.get(k, "")
    if not base:
        if re.fullmatch(r"F([1-9]|1[0-2])", k, re.I):
            base = k.upper()
        elif len(k) == 1 and 33 <= ord(k) <= 126:
            base = k.lower() if (ctrl or alt) and k.isalpha() else _char_to_keysym(k)
    if not base:
        return ""
    mods: list[str] = []
    if ctrl:
        mods.append("ctrl")
    if alt:
        mods.append("alt")
    if shift and (len(k) > 1 or ctrl or alt):
        mods.append("shift")
    return "+".join([*mods, base])


_CHAR_KEYSYM: dict[str, str] = {
    "-": "minus", "_": "underscore", "=": "equal", "+": "plus",
    "[": "bracketleft", "]": "bracketright", "{": "braceleft", "}": "braceright",
    "\\": "backslash", "|": "bar", ";": "semicolon", ":": "colon",
    "'": "apostrophe", '"': "quotedbl", ",": "comma", "<": "less",
    ".": "period", ">": "greater", "/": "slash", "?": "question",
    "`": "grave", "~": "asciitilde", "!": "exclam", "@": "at",
    "#": "numbersign", "$": "dollar", "%": "percent", "^": "asciicircum",
    "&": "ampersand", "*": "asterisk", "(": "parenleft", ")": "parenright",
}


def _char_to_keysym(ch: str) -> str:
    if ch.isalnum():
        return ch
    return _CHAR_KEYSYM.get(ch, "")


LOCAL_MANAGER = LocalBotDesktopManager()


# ---------------------------------------------------------------------------
# Cross-Host Bridge: Leishen <-> ThinkBook Remote Client
# ---------------------------------------------------------------------------
def _socks5_http_request(
    socks_port: int,
    dst_host: str,
    dst_port: int,
    method: str,
    path: str,
    body_bytes: bytes | None = None,
    timeout: float = 4.0,
) -> tuple[int, dict[str, str], bytes]:
    """Zero-dependency HTTP/1.1 client over EasyTier userspace SOCKS5 (`127.0.0.1:15890`)."""
    with socket.create_connection(("127.0.0.1", socks_port), timeout=min(1.5, timeout)) as sock:
        sock.settimeout(timeout)
        sock.sendall(b"\x05\x01\x00")
        if sock.recv(2) != b"\x05\x00":
            raise ConnectionError("SOCKS5 greeting rejected")
        sock.sendall(b"\x05\x01\x00\x01" + socket.inet_aton(dst_host) + struct.pack("!H", dst_port))
        rep = sock.recv(10)
        if len(rep) < 4 or rep[1] != 0:
            raise ConnectionError("SOCKS5 connect rejected")
        hdrs = [
            f"{method} {path} HTTP/1.1",
            f"Host: {dst_host}:{dst_port}",
            "Connection: close",
            "X-Local-UI-Request: 1",
        ]
        if body_bytes is not None:
            hdrs.append("Content-Type: application/json")
            hdrs.append(f"Content-Length: {len(body_bytes)}")
        raw_req = ("\r\n".join(hdrs) + "\r\n\r\n").encode("utf-8") + (body_bytes or b"")
        sock.sendall(raw_req)
        chunks: list[bytes] = []
        while True:
            buf = sock.recv(65536)
            if not buf:
                break
            chunks.append(buf)
    data = b"".join(chunks)
    head_b, _, payload = data.partition(b"\r\n\r\n")
    lines = head_b.decode("iso-8859-1", errors="replace").split("\r\n")
    status_code = int(lines[0].split(" ")[1]) if lines and len(lines[0].split(" ")) >= 2 else 502
    resp_headers: dict[str, str] = {}
    for ln in lines[1:]:
        if ":" in ln:
            k, v = ln.split(":", 1)
            resp_headers[k.strip().lower()] = v.strip()
    if resp_headers.get("transfer-encoding", "").lower() == "chunked":
        payload = _decode_chunked(payload)
    return status_code, resp_headers, payload


def _decode_chunked(raw: bytes) -> bytes:
    out = bytearray()
    idx = 0
    n = len(raw)
    while idx < n:
        end = raw.find(b"\r\n", idx)
        if end < 0:
            break
        size_str = raw[idx:end].split(b";", 1)[0].strip()
        if not size_str:
            break
        chunk_len = int(size_str, 16)
        idx = end + 2
        if chunk_len == 0:
            break
        out.extend(raw[idx:idx + chunk_len])
        idx += chunk_len + 2
    return bytes(out)


def _call_thinkbook_daemon_raw(
    method: str,
    path: str,
    body: dict[str, Any] | None = None,
    *,
    timeout: float = 4.5,
) -> tuple[int, dict[str, str], bytes]:
    """Race fast routes from Leishen to ThinkBook's `:8049` Bot Desktop Daemon:
       1. Reverse SSH tunnel `127.0.0.1:18049` (~45-110ms)
       2. Tailscale direct `100.64.0.11:8049` (~110-300ms)
       3. EasyTier SOCKS5 `127.0.0.1:15890 -> 10.144.144.2:8049`
    """
    body_bytes = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    last_err: Exception | None = None

    for base_url, t_lim in (
        (f"http://127.0.0.1:{REVERSE_TUNNEL_PORT}", min(2.2, timeout)),
        (f"http://{THINKBOOK_TAILSCALE_IP}:{DEFAULT_DAEMON_PORT}", timeout),
    ):
        try:
            hdrs = {"X-Local-UI-Request": "1"}
            if body_bytes is not None:
                hdrs["Content-Type"] = "application/json"
            req = urllib.request.Request(f"{base_url}{path}", data=body_bytes, headers=hdrs, method=method)
            with opener.open(req, timeout=t_lim) as resp:
                code = int(getattr(resp, "status", 200) or 200)
                rh = {k.lower(): v for k, v in resp.headers.items()}
                return code, rh, resp.read()
        except urllib.error.HTTPError as he:
            return int(he.code), {k.lower(): v for k, v in he.headers.items()}, he.read()
        except Exception as exc:
            last_err = exc

    try:
        return _socks5_http_request(
            EASYTIER_SOCKS5_PORT,
            THINKBOOK_EASYTIER_IP,
            DEFAULT_DAEMON_PORT,
            method,
            path,
            body_bytes,
            timeout=timeout,
        )
    except Exception as exc:
        last_err = exc

    raise RuntimeError(f"ThinkBook 虚拟桌面守护进程 (:8049) 暂不可达: {last_err}")


def _call_thinkbook_daemon_json(
    method: str,
    path: str,
    body: dict[str, Any] | None = None,
    *,
    timeout: float = 5.0,
) -> dict[str, Any]:
    code, _hdrs, raw = _call_thinkbook_daemon_raw(method, path, body, timeout=timeout)
    try:
        parsed = json.loads(raw.decode("utf-8", errors="replace"))
    except Exception:
        parsed = {"ok": False, "error": raw.decode("utf-8", errors="replace")[:300] or f"HTTP {code}"}
    if code >= 400 and isinstance(parsed, dict) and parsed.get("ok") is not False:
        parsed["ok"] = False
    return parsed


# ---------------------------------------------------------------------------
# Unified Dual-Host Entry Points (called by Leishen `server.py` & `pools_helper.py`)
# ---------------------------------------------------------------------------
_FLEET_CACHE_LOCK = threading.Lock()
_FLEET_CACHE_STATE: dict[str, Any] = {"ts": 0.0, "data": None}


def _invalidate_fleet_cache() -> None:
    _FLEET_CACHE_STATE["ts"] = 0.0


def get_fleet_catalog(*, force: bool = False) -> dict[str, Any]:
    """Return both `leishen` and `thinkbook` bot desktop statuses with 3.0s singleflight cache."""
    now = time.monotonic()
    if not force and _FLEET_CACHE_STATE["data"] is not None and (now - float(_FLEET_CACHE_STATE["ts"])) < 3.0:
        return _FLEET_CACHE_STATE["data"]
    with _FLEET_CACHE_LOCK:
        now2 = time.monotonic()
        if not force and _FLEET_CACHE_STATE["data"] is not None and (now2 - float(_FLEET_CACHE_STATE["ts"])) < 3.0:
            return _FLEET_CACHE_STATE["data"]
        local_data = LOCAL_MANAGER.list_all_bots(force=force)
        local_data["reachable"] = True
        hosts: dict[str, Any] = {SELF_HOST_ID: local_data}
        other_host = "thinkbook" if SELF_HOST_ID == "leishen" else "leishen"
        if other_host == "thinkbook":
            try:
                tb_data = _call_thinkbook_daemon_json("GET", "/local/bot-desktop/list", timeout=2.8)
                tb_data["reachable"] = True
                hosts["thinkbook"] = tb_data
            except Exception as exc:
                hosts["thinkbook"] = {
                    "ok": False,
                    "host_id": "thinkbook",
                    "reachable": False,
                    "error": str(exc),
                    "bots": [],
                    "active_browsers": [],
                }

        by_host_bot: dict[str, dict[str, dict[str, Any]]] = {}
        all_bot_ids: set[str] = set()
        for hid, hinfo in hosts.items():
            bmap: dict[str, dict[str, Any]] = {}
            for item in (hinfo.get("bots") or []):
                bid = str(item.get("bot_id") or "")
                if bid:
                    bmap[bid] = item
                    all_bot_ids.add(bid)
            by_host_bot[hid] = bmap

        recommended_hosts: dict[str, str] = {}
        for bid in sorted(all_bot_ids):
            tb_b = by_host_bot.get("thinkbook", {}).get(bid) or {}
            ls_b = by_host_bot.get("leishen", {}).get(bid) or {}
            tb_reach = bool(hosts.get("thinkbook", {}).get("reachable"))

            def _score(b_item: dict[str, Any], host_name: str) -> int:
                if not b_item:
                    return -100
                sc = 0
                if b_item.get("ready"):
                    sc += 40
                if b_item.get("live_display"):
                    sc += 35
                if b_item.get("executing_now"):
                    sc += 25
                if b_item.get("ide_installed"):
                    sc += 18
                if b_item.get("daemon_online"):
                    sc += 8
                # Web-bridge bots normally execute on leishen; native IDEs often execute on thinkbook when reachable
                if b_item.get("kind") == "web_browser" and host_name == "leishen":
                    sc += 10
                if b_item.get("kind") == "native_ide" and host_name == "thinkbook" and tb_reach:
                    sc += 6
                return sc

            sc_tb = _score(tb_b, "thinkbook") if tb_reach else -999
            sc_ls = _score(ls_b, "leishen")
            recommended_hosts[bid] = "thinkbook" if sc_tb > sc_ls else "leishen"

        all_active_desktops: list[dict[str, Any]] = []
        for hid in ("thinkbook", "leishen"):
            h_obj = hosts.get(hid) or {}
            for item in (h_obj.get("active_desktops") or h_obj.get("active_browsers") or []):
                if isinstance(item, dict):
                    all_active_desktops.append({**item, "host_id": hid})

        result_payload = {
            "ok": True,
            "self_host": SELF_HOST_ID,
            "hosts": hosts,
            "all_active_desktops": all_active_desktops,
            "recommended_hosts": recommended_hosts,
            "specs": BOT_SPECS,
            "freefall": ffb.brain_reachable(),
            "ts": time.time(),
        }
        _FLEET_CACHE_STATE["data"] = result_payload
        _FLEET_CACHE_STATE["ts"] = time.monotonic()
        return result_payload


def remote_target_info(target: str) -> dict[str, Any]:
    host_id, bot_id, mode = parse_bot_target(target)
    if host_id == SELF_HOST_ID:
        return LOCAL_MANAGER.get_bot_info(bot_id, mode)
    qs = urllib.parse.urlencode({"bot": bot_id, "mode": mode})
    return _call_thinkbook_daemon_json("GET", f"/local/bot-desktop/info?{qs}", timeout=3.5)


def remote_target_action(target: str, action: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    host_id, bot_id, mode = parse_bot_target(target)
    body = {**(payload or {}), "bot": bot_id, "action": action, "mode": (payload or {}).get("mode") or mode}
    if host_id == SELF_HOST_ID:
        return LOCAL_MANAGER.bot_action(bot_id, action, body)
    act_low = str(action or "").strip().lower()
    req_timeout = (
        max(22.0, float(body.get("timeout_sec") or 48.0) + 12.0)
        if act_low in ("freefall_run", "freefall", "freefall_auto", "skydive") and not body.get("async")
        else 14.0
    )
    return _call_thinkbook_daemon_json("POST", "/local/bot-desktop/action", body, timeout=req_timeout)


def remote_target_freefall(target: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    return remote_target_action(target, "freefall_run", payload)


def capture_target_frame(
    target: str,
    *,
    quality: int = 68,
    scale: float = 0.9,
    prev_hash: str = "",
) -> dict[str, Any]:
    host_id, bot_id, mode = parse_bot_target(target)
    if host_id == SELF_HOST_ID:
        return LOCAL_MANAGER.capture_frame(bot_id, mode=mode, quality=quality, scale=scale, prev_hash=prev_hash)
    qs = urllib.parse.urlencode({
        "bot": bot_id,
        "mode": mode,
        "quality": int(quality),
        "scale": round(float(scale), 3),
        "prev_hash": prev_hash,
    })
    code, hdrs, jpeg = _call_thinkbook_daemon_raw("GET", f"/local/bot-desktop/frame?{qs}", timeout=4.5)
    if code == 304:
        return {
            "unchanged": True,
            "raw_hash": hdrs.get("x-frame-hash") or prev_hash,
            "jpeg": b"",
            "width": int(hdrs.get("x-desktop-width") or 1440),
            "height": int(hdrs.get("x-desktop-height") or 900),
            "device_width": int(hdrs.get("x-device-width") or 1440),
            "device_height": int(hdrs.get("x-device-height") or 900),
            "target": format_bot_target(host_id, bot_id, mode),
            "display": hdrs.get("x-display") or "",
            "stream_backend": "x11-thinkbook-tunnel",
        }
    if code >= 400:
        try:
            err_msg = json.loads(jpeg.decode("utf-8", errors="replace")).get("error")
        except Exception:
            err_msg = jpeg.decode("utf-8", errors="replace")[:240]
        raise RuntimeError(err_msg or f"ThinkBook frame HTTP {code}")
    return {
        "unchanged": False,
        "raw_hash": hdrs.get("x-frame-hash") or "",
        "jpeg": jpeg,
        "width": int(hdrs.get("x-desktop-width") or 1440),
        "height": int(hdrs.get("x-desktop-height") or 900),
        "device_width": int(hdrs.get("x-device-width") or 1440),
        "device_height": int(hdrs.get("x-device-height") or 900),
        "target": format_bot_target(host_id, bot_id, mode),
        "display": hdrs.get("x-display") or "",
        "stream_backend": "x11-thinkbook-tunnel",
    }


def dispatch_target_input(target: str, event: dict[str, Any]) -> dict[str, Any]:
    host_id, bot_id, mode = parse_bot_target(target)
    if host_id == SELF_HOST_ID:
        return LOCAL_MANAGER.dispatch_input(bot_id, event, mode=mode)
    return _call_thinkbook_daemon_json(
        "POST",
        "/local/bot-desktop/input",
        {"bot": bot_id, "mode": mode, "event": event},
        timeout=5.0,
    )


# ---------------------------------------------------------------------------
# Standalone HTTP + WebSocket Daemon (for ThinkBook :8049 & direct browser WS)
# ---------------------------------------------------------------------------
def build_daemon_app():
    from aiohttp import web

    @web.middleware
    async def cors_middleware(request: web.Request, handler):
        if request.method == "OPTIONS":
            resp = web.Response(status=204)
        else:
            try:
                resp = await handler(request)
            except web.HTTPException as ex:
                resp = ex
            except Exception as exc:
                resp = web.json_response({"ok": False, "error": str(exc)}, status=500)
        origin = request.headers.get("Origin") or "*"
        resp.headers["Access-Control-Allow-Origin"] = origin
        resp.headers["Access-Control-Allow-Credentials"] = "true"
        resp.headers["Access-Control-Allow-Headers"] = "Content-Type, Authorization, X-Local-UI-Request"
        resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
        resp.headers["Access-Control-Expose-Headers"] = "X-Desktop-Width, X-Desktop-Height, X-Device-Width, X-Device-Height, X-Frame-Hash, X-Display, X-Stream-Backend"
        return resp

    async def handle_health(_request: web.Request) -> web.Response:
        ff_state = await asyncio.to_thread(ffb.brain_reachable)
        return web.json_response({
            "ok": True,
            "service": "agui-bot-desktop-daemon",
            "version": ENGINE_VERSION,
            "host_id": SELF_HOST_ID,
            "hostname": socket.gethostname(),
            "display0_ready": _x11_socket_exists(0),
            "freefall": ff_state,
        })

    async def handle_list(_request: web.Request) -> web.Response:
        res = await asyncio.to_thread(LOCAL_MANAGER.list_all_bots)
        return web.json_response(res)

    async def handle_info(request: web.Request) -> web.Response:
        raw_target = request.query.get("target") or ""
        if raw_target and is_bot_desktop_target(raw_target):
            _, bot_id, mode = parse_bot_target(raw_target)
        else:
            bot_id = request.query.get("bot") or "antigravity"
            mode = request.query.get("mode") or "auto"
        res = await asyncio.to_thread(LOCAL_MANAGER.get_bot_info, bot_id, mode)
        return web.json_response(res)

    async def handle_action(request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        raw_target = str(body.get("target") or "")
        if raw_target and is_bot_desktop_target(raw_target):
            _, bot_id, mode = parse_bot_target(raw_target)
            body.setdefault("mode", mode)
        else:
            bot_id = str(body.get("bot") or "antigravity")
        action = str(body.get("action") or "ensure")
        res = await asyncio.to_thread(LOCAL_MANAGER.bot_action, bot_id, action, body)
        return web.json_response(res)

    async def handle_frame(request: web.Request) -> web.Response:
        raw_target = request.query.get("target") or ""
        if raw_target and is_bot_desktop_target(raw_target):
            _, bot_id, mode = parse_bot_target(raw_target)
        else:
            bot_id = request.query.get("bot") or "antigravity"
            mode = request.query.get("mode") or "auto"
        q = int(request.query.get("quality") or 68)
        sc = float(request.query.get("scale") or 0.9)
        prev_hash = str(request.query.get("prev_hash") or "")
        frame = await asyncio.to_thread(
            LOCAL_MANAGER.capture_frame,
            bot_id,
            mode=mode,
            quality=q,
            scale=sc,
            prev_hash=prev_hash,
        )
        hdrs = {
            "Cache-Control": "no-store",
            "X-Desktop-Width": str(frame["width"]),
            "X-Desktop-Height": str(frame["height"]),
            "X-Device-Width": str(frame["device_width"]),
            "X-Device-Height": str(frame["device_height"]),
            "X-Frame-Hash": str(frame.get("raw_hash") or ""),
            "X-Display": str(frame.get("display") or ""),
            "X-Stream-Backend": f"x11-{SELF_HOST_ID}-direct",
        }
        if frame.get("unchanged") and prev_hash:
            return web.Response(status=304, headers=hdrs)
        return web.Response(body=frame["jpeg"], content_type="image/jpeg", headers=hdrs)

    async def handle_input(request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        raw_target = str(body.get("target") or "")
        if raw_target and is_bot_desktop_target(raw_target):
            _, bot_id, mode = parse_bot_target(raw_target)
        else:
            bot_id = str(body.get("bot") or "antigravity")
            mode = str(body.get("mode") or "auto")
        ev = body.get("event") if isinstance(body.get("event"), dict) else body
        res = await asyncio.to_thread(LOCAL_MANAGER.dispatch_input, bot_id, ev, mode=mode)
        return web.json_response(res)

    async def handle_freefall_get(request: web.Request) -> web.Response:
        jid = str(request.query.get("job_id") or "").strip()
        if jid:
            job = ffb.get_freefall_job(jid)
            if job is None:
                return web.json_response({"ok": False, "error": f"Unknown job_id: {jid}"}, status=404)
            return web.json_response({"ok": True, "job": job})
        tgt = str(request.query.get("target") or "").strip()
        ff_state = await asyncio.to_thread(ffb.brain_reachable)
        return web.json_response({
            "ok": True,
            "host_id": SELF_HOST_ID,
            "brain": ff_state,
            "jobs": ffb.list_freefall_jobs(target=tgt, limit=20),
        })

    async def handle_freefall_post(request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        raw_target = str(body.get("target") or "")
        if raw_target and is_bot_desktop_target(raw_target):
            _, bot_id, mode = parse_bot_target(raw_target)
            body.setdefault("mode", mode)
        else:
            bot_id = str(body.get("bot") or "antigravity")
        res = await asyncio.to_thread(LOCAL_MANAGER.run_freefall, bot_id, body)
        return web.json_response(res)

    active_ws_set: set[Any] = set()

    async def handle_ws(request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(heartbeat=20.0, max_msg_size=4 * 1024 * 1024)
        await ws.prepare(request)
        active_ws_set.add(ws)
        raw_target = request.query.get("target") or f"bot:{SELF_HOST_ID}:antigravity"
        try:
            _, init_bot, init_mode = parse_bot_target(raw_target)
        except Exception:
            init_bot, init_mode = normalize_bot_id(request.query.get("bot") or "antigravity"), "auto"

        state: dict[str, Any] = {
            "bot": init_bot,
            "mode": init_mode,
            "paused": False,
            "quality": max(35, min(int(request.query.get("quality") or 68), 92)),
            "scale": max(0.5, min(float(request.query.get("scale") or 0.9), 1.0)),
            "force_keyframe": True,
            "sent_seq": 0,
            "ack_seq": 0,
            "client_acks": False,
        }
        wake_evt = asyncio.Event()
        ack_evt = asyncio.Event()
        wake_evt.set()
        ack_evt.set()

        async def _sender() -> None:
            last_hash = ""
            last_meta = None
            idle_streak = 0
            last_keepalive_ts = time.monotonic()
            while not ws.closed:
                if state["paused"]:
                    with contextlib.suppress(asyncio.TimeoutError):
                        await asyncio.wait_for(wake_evt.wait(), timeout=0.5)
                    wake_evt.clear()
                    continue
                if state["client_acks"] and (state["sent_seq"] - state["ack_seq"]) >= 2:
                    ack_evt.clear()
                    if (state["sent_seq"] - state["ack_seq"]) >= 2:
                        with contextlib.suppress(asyncio.TimeoutError):
                            await asyncio.wait_for(ack_evt.wait(), timeout=0.14)
                prev_h = "" if state["force_keyframe"] else last_hash
                try:
                    frame = await asyncio.to_thread(
                        LOCAL_MANAGER.capture_frame,
                        state["bot"],
                        mode=state["mode"],
                        quality=state["quality"],
                        scale=state["scale"],
                        prev_hash=prev_h,
                    )
                    state["force_keyframe"] = False
                    cur_t = format_bot_target(SELF_HOST_ID, state["bot"], state["mode"])
                    meta_key = (cur_t, frame["width"], frame["height"], frame["device_width"], frame["device_height"], frame.get("display"))
                    if meta_key != last_meta:
                        await ws.send_json({
                            "type": "meta",
                            "target": cur_t,
                            "width": frame["width"],
                            "height": frame["height"],
                            "device_width": frame["device_width"],
                            "device_height": frame["device_height"],
                            "display": frame.get("display") or "",
                            "stream_backend": f"x11-{SELF_HOST_ID}-direct",
                            "seq": state["sent_seq"],
                        })
                        last_meta = meta_key
                    if frame.get("unchanged") and prev_h:
                        idle_streak = min(idle_streak + 1, 8)
                        now_m = time.monotonic()
                        if (now_m - last_keepalive_ts) >= 2.0 and not ws.closed:
                            await ws.send_json({"type": "keepalive", "ts": int(time.time() * 1000), "seq": state["sent_seq"]})
                            last_keepalive_ts = now_m
                    else:
                        jpeg = frame.get("jpeg") or b""
                        if jpeg:
                            await ws.send_bytes(jpeg)
                            state["sent_seq"] += 1
                            last_hash = str(frame.get("raw_hash") or "")
                            idle_streak = 0
                            last_keepalive_ts = time.monotonic()
                        else:
                            idle_streak = min(idle_streak + 1, 8)
                except Exception as exc:
                    if not ws.closed:
                        await ws.send_json({"type": "error", "error": str(exc)})
                        await asyncio.sleep(0.9)
                        continue

                interval = 0.026 if idle_streak == 0 else (0.05 if idle_streak <= 3 else 0.12)
                try:
                    await asyncio.wait_for(wake_evt.wait(), timeout=interval)
                    wake_evt.clear()
                    idle_streak = 0
                except asyncio.TimeoutError:
                    pass

        latest_move: dict[str, Any] = {"event": None}
        move_evt = asyncio.Event()

        async def _mover() -> None:
            while not ws.closed:
                await move_evt.wait()
                move_evt.clear()
                ev = latest_move["event"]
                latest_move["event"] = None
                if ev is None:
                    continue
                with contextlib.suppress(Exception):
                    await asyncio.to_thread(
                        LOCAL_MANAGER.dispatch_input,
                        state["bot"],
                        ev,
                        mode=state["mode"],
                    )
                    wake_evt.set()

        async def _receiver() -> None:
            async for msg in ws:
                if msg.type != web.WSMsgType.TEXT:
                    continue
                try:
                    data = json.loads(msg.data)
                except Exception:
                    continue
                if not isinstance(data, dict):
                    continue
                mtype = str(data.get("type") or "").strip().lower()
                if mtype == "switch_target":
                    nt = str(data.get("target") or "")
                    with contextlib.suppress(Exception):
                        h_id, b_id, m_id = parse_bot_target(nt)
                        if h_id == SELF_HOST_ID:
                            state["bot"] = b_id
                            state["mode"] = m_id
                            state["force_keyframe"] = True
                            wake_evt.set()
                elif mtype == "set_options":
                    if "quality" in data:
                        state["quality"] = max(35, min(int(data.get("quality") or 68), 92))
                    if "scale" in data:
                        state["scale"] = max(0.5, min(float(data.get("scale") or 0.9), 1.0))
                    state["force_keyframe"] = True
                    wake_evt.set()
                elif mtype == "pause":
                    state["paused"] = bool(data.get("paused", True))
                    if not state["paused"]:
                        state["force_keyframe"] = True
                    wake_evt.set()
                elif mtype == "frame_ack":
                    state["client_acks"] = True
                    if "seq" in data and data.get("seq") is not None:
                        state["ack_seq"] = max(state["ack_seq"], min(state["sent_seq"], int(data["seq"])))
                    else:
                        state["ack_seq"] = min(state["sent_seq"], state["ack_seq"] + 1)
                    ack_evt.set()
                elif mtype == "refresh":
                    state["force_keyframe"] = True
                    wake_evt.set()
                elif mtype == "mousemove":
                    latest_move["event"] = data
                    move_evt.set()
                else:
                    latest_move["event"] = None
                    res_in = await asyncio.to_thread(
                        LOCAL_MANAGER.dispatch_input,
                        state["bot"],
                        data,
                        mode=state["mode"],
                    )
                    wake_evt.set()
                    if not ws.closed:
                        if res_in.get("ok") is False:
                            await ws.send_json({"type": "input_error", "error": str(res_in.get("error") or "输入失败")})
                        elif mtype in ("type", "paste_text", "type_exact", "key", "focus_window", "switch_ascii_ime"):
                            await ws.send_json({
                                "type": "input_ack",
                                "action": str(res_in.get("action") or mtype),
                                "fast": str(res_in.get("fast") or ""),
                                "chars": int(res_in.get("chars") or 0),
                                "combo": str(res_in.get("combo") or ""),
                                "active_window": res_in.get("active_window"),
                            })

        t_send = asyncio.create_task(_sender())
        t_recv = asyncio.create_task(_receiver())
        t_move = asyncio.create_task(_mover())
        try:
            done, pending = await asyncio.wait([t_send, t_recv, t_move], return_when=asyncio.FIRST_COMPLETED)
            for t in pending:
                t.cancel()
            for t in done:
                if not t.cancelled():
                    _ = t.exception()
        finally:
            active_ws_set.discard(ws)
            for t in (t_send, t_recv, t_move):
                if not t.done():
                    t.cancel()
            if not ws.closed:
                await ws.close()
        return ws

    async def _close_daemon_ws(_app: web.Application) -> None:
        for w in list(active_ws_set):
            if not w.closed:
                with contextlib.suppress(Exception):
                    await w.close()
        active_ws_set.clear()

    app = web.Application(middlewares=[cors_middleware], client_max_size=8 * 1024 * 1024)
    app.on_shutdown.append(_close_daemon_ws)
    app.router.add_route("OPTIONS", "/{tail:.*}", lambda _r: web.Response(status=204))
    app.router.add_get("/health", handle_health)
    app.router.add_get("/local/bot-desktop/list", handle_list)
    app.router.add_get("/local/bot-desktop/info", handle_info)
    app.router.add_post("/local/bot-desktop/action", handle_action)
    app.router.add_get("/local/bot-desktop/frame", handle_frame)
    app.router.add_get("/local/bot-desktop/snapshot", handle_frame)
    app.router.add_post("/local/bot-desktop/input", handle_input)
    app.router.add_get("/local/bot-desktop/freefall", handle_freefall_get)
    app.router.add_post("/local/bot-desktop/freefall", handle_freefall_post)
    app.router.add_get("/local/bot-desktop/ws", handle_ws)
    return app


def main() -> None:
    import argparse
    from aiohttp import web

    parser = argparse.ArgumentParser(description="AGUI Dual-Host Per-Bot Virtual Desktop Daemon")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=DEFAULT_DAEMON_PORT)
    args = parser.parse_args()
    app = build_daemon_app()
    web.run_app(app, host=args.host, port=args.port, print=None, access_log=None)


if __name__ == "__main__":
    main()
