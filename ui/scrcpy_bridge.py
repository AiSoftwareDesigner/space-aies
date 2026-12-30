"""Remote physical Android phone bridge over Tailscale ADB + scrcpy-server.

Supports Route 1 (zero custom app on phone):
1. Pair & connect Android 11+ Wireless Debugging or Tailscale TCP ADB targets.
2. Stream real-time H.264 frames from ``scrcpy-server`` decoded via ``ffmpeg``
   to MJPEG JPEGs for the Remote Desktop canvas, with automatic ``adb screencap``
   fallback when hardware H.264 encoding is unavailable.
3. Dispatch low-latency binary scrcpy control events (touch, drag, scroll, key,
   UTF-8 clipboard paste, display power, panel expand, rotation), falling back to
   ``adb shell input`` when no control socket is active.
"""

from __future__ import annotations

import hashlib
import io
import ipaddress
import json
import os
import re
import secrets
import shlex
import shutil
import socket
import struct
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import concurrent.futures

try:
    from PIL import Image
except Exception:  # pragma: no cover - optional in minimal test envs
    Image = None  # type: ignore[assignment]

PHONES_REL = Path("data/remote_phones.json")
TAILSCALE_APK_DIR = Path("/data/android/apk")
TAILSCALE_APK_LATEST = TAILSCALE_APK_DIR / "tailscale-android-latest.apk"
TAILSCALE_APK_URL = "https://pkgs.tailscale.com/stable/tailscale-android-universal-1.106.7.apk"
TAILSCALE_ANDROID_PKG = "com.tailscale.ipn"
LOCAL_PHONE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")
HOSTNAME_RE = re.compile(r"^[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?(?:\.[a-zA-Z0-9](?:[a-z0-9A-Z-]{0,61}[a-zA-Z0-9])?)*\.?$")
PAIR_CODE_RE = re.compile(r"^\d{6}$")

# Scrcpy control message types (v3 / v4 / v5)
CTRL_INJECT_KEYCODE = 0
CTRL_INJECT_TEXT = 1
CTRL_INJECT_TOUCH_EVENT = 2
CTRL_INJECT_SCROLL_EVENT = 3
CTRL_EXPAND_NOTIFICATION_PANEL = 5
CTRL_EXPAND_SETTINGS_PANEL = 6
CTRL_COLLAPSE_PANELS = 7
CTRL_GET_CLIPBOARD = 8
CTRL_SET_CLIPBOARD = 9
CTRL_SET_DISPLAY_POWER = 10
CTRL_ROTATE_DEVICE = 11

ACTION_DOWN = 0
ACTION_UP = 1
ACTION_MOVE = 2

DISPLAY_POWER_OFF = 0
DISPLAY_POWER_ON = 1

INJECT_TEXT_MAX_BYTES = 300
SCRCPY_SERVER_REMOTE_PATH = "/data/local/tmp/scrcpy-server.jar"
ACCESS_UNIT_DELIMITER = b"\x00\x00\x00\x01\x09\xf0"
MAX_JPEG_BUFFER_BYTES = 10 * 1024 * 1024
SESSION_IDLE_TIMEOUT_SEC = 90.0
SCRCPY_RETRY_COOLDOWN_SEC = 20.0

# Android KeyEvent codes mapped from Web browser KeyboardEvent.key / UI actions
BROWSER_KEY_TO_ANDROID_KEYCODE: dict[str, int] = {
    "Home": 3,
    "Back": 4,
    "Escape": 4,
    "VolumeUp": 24,
    "VolumeDown": 25,
    "Power": 26,
    "Tab": 61,
    " ": 62,
    "Space": 62,
    "Enter": 66,
    "Return": 66,
    "Backspace": 67,
    "BackSpace": 67,
    "Delete": 112,
    "Menu": 82,
    "AppSwitch": 187,
    "Recents": 187,
    "ArrowUp": 19,
    "ArrowDown": 20,
    "ArrowLeft": 21,
    "ArrowRight": 22,
    "PageUp": 92,
    "PageDown": 93,
    "Wake": 224,
    "WakeUp": 224,
    "Sleep": 223,
}

_REGISTRY_LOCK = threading.Lock()
_SESSIONS_LOCK = threading.Lock()
_SESSIONS: dict[str, "_ScrcpySession"] = {}
_SCRCPY_FAILURES: dict[str, tuple[float, str]] = {}
_CLIPBOARD_SEQ = 100
_REAPER_STARTED = False


# ---------------------------------------------------------------------------
# Binary Wire Serialization & Stream Parsers
# ---------------------------------------------------------------------------

def _float_to_u16_fp(val: float) -> int:
    clamped = max(0.0, min(float(val), 1.0))
    return min(int(round(clamped * 65536)), 65535)


def _float_to_i16_fp(val: float) -> int:
    clamped = max(-1.0, min(float(val), 1.0))
    return max(-32768, min(int(round(clamped * 32768)), 32767))


def serialize_inject_keycode(action: int, keycode: int, repeat: int = 0, meta_state: int = 0) -> bytes:
    return struct.pack(">BBiii", CTRL_INJECT_KEYCODE, int(action) & 0xFF, int(keycode), int(repeat), int(meta_state))


def serialize_inject_text(text: str) -> bytes:
    raw = str(text or "").encode("utf-8")
    if len(raw) > INJECT_TEXT_MAX_BYTES:
        raise ValueError(f"Text too long ({len(raw)} > {INJECT_TEXT_MAX_BYTES} bytes)")
    return struct.pack(">BI", CTRL_INJECT_TEXT, len(raw)) + raw


def serialize_inject_touch(
    action: int,
    pointer_id: int,
    x: int,
    y: int,
    screen_width: int,
    screen_height: int,
    pressure: float = 1.0,
    action_button: int = 0,
    buttons: int = 0,
) -> bytes:
    sw = max(1, min(int(screen_width), 65535))
    sh = max(1, min(int(screen_height), 65535))
    px = max(0, min(int(x), sw))
    py = max(0, min(int(y), sh))
    return struct.pack(
        ">BBQiiHHHII",
        CTRL_INJECT_TOUCH_EVENT,
        int(action) & 0xFF,
        int(pointer_id) & 0xFFFFFFFFFFFFFFFF,
        px,
        py,
        sw,
        sh,
        _float_to_u16_fp(pressure),
        int(action_button) & 0xFFFFFFFF,
        int(buttons) & 0xFFFFFFFF,
    )


def serialize_inject_scroll(
    x: int,
    y: int,
    screen_width: int,
    screen_height: int,
    h_scroll: float,
    v_scroll: float,
    buttons: int = 0,
) -> bytes:
    sw = max(1, min(int(screen_width), 65535))
    sh = max(1, min(int(screen_height), 65535))
    px = max(0, min(int(x), sw))
    py = max(0, min(int(y), sh))
    h_norm = max(-1.0, min(float(h_scroll) / 16.0, 1.0))
    v_norm = max(-1.0, min(float(v_scroll) / 16.0, 1.0))
    return struct.pack(
        ">BiiHHhhI",
        CTRL_INJECT_SCROLL_EVENT,
        px,
        py,
        sw,
        sh,
        _float_to_i16_fp(h_norm),
        _float_to_i16_fp(v_norm),
        int(buttons) & 0xFFFFFFFF,
    )


def serialize_set_display_power(on: bool) -> bytes:
    return struct.pack(">BB", CTRL_SET_DISPLAY_POWER, DISPLAY_POWER_ON if on else DISPLAY_POWER_OFF)


def serialize_set_clipboard(sequence: int, text: str, paste: bool = False) -> bytes:
    raw = str(text or "").encode("utf-8")
    max_clip = (1 << 18) - 5
    if len(raw) > max_clip:
        raw = raw[:max_clip]
    return struct.pack(">BQBI", CTRL_SET_CLIPBOARD, int(sequence) & 0xFFFFFFFFFFFFFFFF, 1 if paste else 0, len(raw)) + raw


def serialize_rotate_device() -> bytes:
    return bytes((CTRL_ROTATE_DEVICE,))


def serialize_expand_notification_panel() -> bytes:
    return bytes((CTRL_EXPAND_NOTIFICATION_PANEL,))


def serialize_expand_settings_panel() -> bytes:
    return bytes((CTRL_EXPAND_SETTINGS_PANEL,))


def serialize_collapse_panels() -> bytes:
    return bytes((CTRL_COLLAPSE_PANELS,))


def parse_version_tuple(ver_str: str) -> tuple[int, int, int]:
    nums = [int(x) for x in re.findall(r"\d+", str(ver_str or ""))[:3]]
    while len(nums) < 3:
        nums.append(0)
    return nums[0], nums[1], nums[2]


class ScrcpyPacketParser:
    """Stateful parser for scrcpy v3/v4/v5 framed video stream."""

    def __init__(self, version: str = "5.2") -> None:
        major = parse_version_tuple(version)[0]
        self.layout = "v4" if major >= 4 else "v3"
        self.meta_size = 80 if self.layout == "v4" else 76
        self.width_offset = 72 if self.layout == "v4" else 68
        self.height_offset = 76 if self.layout == "v4" else 72
        self._meta_buf = bytearray()
        self.meta_parsed = False
        self.device_name = ""
        self.width = 0
        self.height = 0
        self._pkt_buf = bytearray()

    def feed(self, chunk: bytes) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        if not chunk:
            return events

        if not self.meta_parsed:
            self._meta_buf.extend(chunk)
            if len(self._meta_buf) < self.meta_size:
                return events
            meta_bytes = bytes(self._meta_buf[: self.meta_size])
            overflow = bytes(self._meta_buf[self.meta_size :])
            self._meta_buf.clear()
            self.meta_parsed = True
            self.device_name = meta_bytes[:64].split(b"\x00", 1)[0].decode("utf-8", errors="replace").strip()
            self.width, self.height = struct.unpack_from(">II", meta_bytes, self.width_offset)
            events.append({"kind": "meta", "device_name": self.device_name, "width": self.width, "height": self.height})
            if overflow:
                self._pkt_buf.extend(overflow)
        else:
            self._pkt_buf.extend(chunk)

        pos = 0
        buf = self._pkt_buf
        total = len(buf)
        while total - pos >= 12:
            first = buf[pos]
            if self.layout == "v4" and (first & 0x80) != 0:
                w, h = struct.unpack_from(">II", buf, pos + 4)
                pos += 12
                self.width, self.height = w, h
                events.append({"kind": "session", "width": w, "height": h})
                continue

            payload_size = struct.unpack_from(">I", buf, pos + 8)[0]
            end = pos + 12 + payload_size
            if end > total:
                break
            payload = bytes(buf[pos + 12 : end])
            if self.layout == "v4":
                is_config = (first & 0x40) != 0
                is_key = (first & 0x20) != 0
            else:
                is_config = (first & 0x80) != 0
                is_key = (first & 0x40) != 0
            pos = end
            if is_config:
                events.append({"kind": "config", "data": payload})
            else:
                events.append({"kind": "media", "data": payload, "key_frame": is_key})

        if pos > 0:
            del self._pkt_buf[:pos]
        return events


class JpegFrameExtractor:
    """Extracts complete JPEG frames (SOI 0xFFD8 .. EOI 0xFFD9) from ffmpeg image2pipe."""

    def __init__(self) -> None:
        self._buf = bytearray()

    def feed(self, chunk: bytes) -> list[bytes]:
        if not chunk:
            return []
        self._buf.extend(chunk)
        if len(self._buf) > MAX_JPEG_BUFFER_BYTES:
            self._buf.clear()
            return []

        frames: list[bytes] = []
        soi = self._buf.find(b"\xff\xd8")
        if soi == -1:
            if len(self._buf) > 1:
                del self._buf[:-1]
            return []
        if soi > 0:
            del self._buf[:soi]

        while len(self._buf) >= 4:
            eoi = self._buf.find(b"\xff\xd9", 2)
            if eoi == -1:
                break
            frames.append(bytes(self._buf[: eoi + 2]))
            del self._buf[: eoi + 2]
            next_soi = self._buf.find(b"\xff\xd8")
            if next_soi == -1:
                if len(self._buf) > 1:
                    del self._buf[:-1]
                break
            if next_soi > 0:
                del self._buf[:next_soi]
        return frames


# ---------------------------------------------------------------------------
# Environment & Validation Helpers
# ---------------------------------------------------------------------------

def _android_env() -> dict[str, str]:
    env = dict(os.environ)
    path_cur = env.get("PATH") or ""
    extra_bins = [str(Path.home() / ".local/bin"), "/usr/bin", "/bin"]
    parts = [p for p in path_cur.split(":") if p]
    for b in reversed(extra_bins):
        if b not in parts:
            parts.insert(0, b)
    env["PATH"] = ":".join(parts)
    adbkey = Path.home() / ".android/adbkey"
    if adbkey.is_file() and not env.get("ADB_VENDOR_KEYS"):
        env["ADB_VENDOR_KEYS"] = str(adbkey)
    return env


def _find_adb() -> str:
    env = _android_env()
    for candidate in (
        env.get("ADB_PATH") or "",
        shutil.which("adb", path=env.get("PATH")) or "",
        "/usr/bin/adb",
        "/data/android/bin/adb",
        "/data/android/platform-tools/adb",
    ):
        if candidate and Path(candidate).is_file():
            return str(candidate)
    return ""


def _find_ffmpeg() -> str:
    env = _android_env()
    for candidate in (
        env.get("FFMPEG_PATH") or "",
        shutil.which("ffmpeg", path=env.get("PATH")) or "",
        "/usr/bin/ffmpeg",
    ):
        if candidate and Path(candidate).is_file():
            return str(candidate)
    return ""


def _find_scrcpy_server() -> tuple[str, str]:
    env = _android_env()
    ver = str(env.get("SCRCPY_SERVER_VERSION") or "").strip()
    server_path = ""
    for candidate in (
        env.get("SCRCPY_SERVER_PATH") or "",
        str(Path.home() / ".local/bin/scrcpy-server"),
        "/data/android/bin/scrcpy-v5.2/scrcpy-server",
        "/usr/share/scrcpy/scrcpy-server",
    ):
        if candidate and Path(candidate).is_file():
            server_path = str(candidate)
            break
    if not ver:
        scrcpy_bin = shutil.which("scrcpy", path=env.get("PATH")) or "/data/android/bin/scrcpy-v5.2/scrcpy"
        if scrcpy_bin and Path(scrcpy_bin).is_file():
            try:
                cp = subprocess.run([scrcpy_bin, "--version"], env=env, capture_output=True, text=True, timeout=3.0)
                m = re.search(r"scrcpy\s+(\d+\.\d+(?:\.\d+)?)", (cp.stdout or "") + (cp.stderr or ""))
                if m:
                    ver = m.group(1)
            except Exception:
                pass
    if not ver and "scrcpy-v" in server_path:
        m = re.search(r"scrcpy-v(\d+\.\d+(?:\.\d+)?)", server_path)
        if m:
            ver = m.group(1)
    return server_path, (ver or "5.2")


def _run_adb(adb_bin: str, args: list[str], *, timeout: float = 10.0, stdin_text: str | None = None) -> tuple[int, str]:
    try:
        cp = subprocess.run(
            [adb_bin, *args],
            env=_android_env(),
            input=stdin_text,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        out = "\n".join(x for x in ((cp.stdout or "").strip(), (cp.stderr or "").strip()) if x)
        return cp.returncode, out
    except subprocess.TimeoutExpired:
        return 124, f"adb {' '.join(args)} timed out after {timeout}s"
    except Exception as exc:
        return 1, str(exc)


def _list_adb_devices(adb_bin: str) -> list[dict[str, str]]:
    if not adb_bin:
        return []
    rc, out = _run_adb(adb_bin, ["devices", "-l"], timeout=5.0)
    if rc != 0:
        return []
    items: list[dict[str, str]] = []
    for raw in out.splitlines():
        line = raw.strip()
        if not line or line.startswith("List of devices") or line.startswith("*"):
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        serial = parts[0]
        state = parts[1]
        meta: dict[str, str] = {"serial": serial, "state": state}
        for tok in parts[2:]:
            if ":" in tok:
                k, v = tok.split(":", 1)
                meta[k] = v
        items.append(meta)
    return items


def validate_host(host: Any) -> str:
    h = str(host or "").strip()
    if not h or len(h) > 253 or any(c in h for c in " \t\r\n/\\:@;\"'$`&|<>()"):
        raise ValueError("Invalid Tailscale IP or hostname")
    try:
        ipaddress.ip_address(h)
        return h
    except ValueError:
        pass
    h_clean = h.rstrip(".")
    if not HOSTNAME_RE.match(h_clean):
        raise ValueError(f"Invalid hostname: {h}")
    return h_clean


def validate_port(port: Any, *, field_name: str = "port") -> int:
    try:
        p = int(str(port).strip())
    except Exception as exc:
        raise ValueError(f"Invalid {field_name}: {port}") from exc
    if p < 1 or p > 65535:
        raise ValueError(f"{field_name} out of range (1..65535): {p}")
    return p


def validate_pair_code(code: Any) -> str:
    c = re.sub(r"[\s-]+", "", str(code or "").strip())
    if not PAIR_CODE_RE.match(c):
        raise ValueError("配对码必须是 6 位数字")
    return c


def sanitize_phone_id(raw_id: Any) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "_", str(raw_id or "").strip().lower()).strip("_-")
    if len(cleaned) > 48:
        cleaned = cleaned[:48].rstrip("_-")
    if not cleaned or not LOCAL_PHONE_ID_RE.match(cleaned):
        raise ValueError(f"Invalid phone id: {raw_id}")
    return cleaned


def normalize_phone_target(target: str) -> str:
    raw = str(target or "").strip()
    low = raw.lower()
    if not low.startswith("phone:"):
        raise ValueError(f"Not a phone target: {target}")
    pid = sanitize_phone_id(raw.split(":", 1)[1])
    return f"phone:{pid}"


# ---------------------------------------------------------------------------
# Registry Persistence
# ---------------------------------------------------------------------------

def _phones_path(root: Path) -> Path:
    return Path(root) / PHONES_REL


def _load_registry(root: Path) -> dict[str, dict[str, Any]]:
    p = _phones_path(root)
    with _REGISTRY_LOCK:
        if not p.is_file():
            return {}
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            return {}
        phones = data.get("phones") if isinstance(data, dict) else None
        if not isinstance(phones, dict):
            return {}
        out: dict[str, dict[str, Any]] = {}
        for k, v in phones.items():
            if isinstance(v, dict) and (v.get("serial") or (v.get("host") and v.get("port"))):
                try:
                    pid = sanitize_phone_id(v.get("id") or k)
                except ValueError:
                    continue
                item = dict(v)
                item["id"] = pid
                item["target"] = f"phone:{pid}"
                out[pid] = item
        return out


def _save_registry(root: Path, phones: dict[str, dict[str, Any]]) -> None:
    p = _phones_path(root)
    with _REGISTRY_LOCK:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".json.tmp")
        payload = {"version": 1, "updated_at": time.time(), "phones": phones}
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(p)


def get_registered_serials(root: Path) -> set[str]:
    phones = _load_registry(root)
    serials: set[str] = set()
    for entry in phones.values():
        s = str(entry.get("serial") or "").strip()
        if s:
            serials.add(s)
        h = str(entry.get("host") or "").strip()
        p = str(entry.get("port") or "").strip()
        if h and p:
            serials.add(f"{h}:{p}")
    return serials


def _is_remote_phone_adb_serial(serial: str, reg_serials: set[str]) -> bool:
    s = str(serial or "").strip()
    if not s or s.startswith("127.0.0.1:") or s.startswith("emulator-"):
        return False
    if s in reg_serials:
        return True
    if ":" in s:
        return True
    return False


def _find_tailscale_apk() -> Path | None:
    if TAILSCALE_APK_LATEST.is_file() and TAILSCALE_APK_LATEST.stat().st_size > 1_000_000:
        return TAILSCALE_APK_LATEST
    if TAILSCALE_APK_DIR.is_dir():
        cands = sorted(TAILSCALE_APK_DIR.glob("tailscale-android-*.apk"), reverse=True)
        for c in cands:
            if c.is_file() and c.stat().st_size > 1_000_000:
                return c
    return None


def get_tailscale_account_info() -> dict[str, Any]:
    apk_p = _find_tailscale_apk()
    apk_size_mb = round(apk_p.stat().st_size / (1024 * 1024), 1) if apk_p else 0.0
    info: dict[str, Any] = {
        "login_name": "",
        "display_name": "",
        "tailnet": "",
        "self_ip": "",
        "apk_ready": bool(apk_p),
        "apk_path": str(apk_p) if apk_p else "",
        "apk_size_mb": apk_size_mb,
        "apk_url": TAILSCALE_APK_URL,
    }
    ts_bin = shutil.which("tailscale") or str(Path.home() / ".local/bin/tailscale")
    if not ts_bin or not Path(ts_bin).is_file():
        return info
    try:
        cp = subprocess.run([ts_bin, "status", "--json"], env=_android_env(), capture_output=True, text=True, timeout=2.5)
        if cp.returncode == 0 and cp.stdout.strip():
            data = json.loads(cp.stdout)
            self_node = data.get("Self") or {}
            ips = self_node.get("TailscaleIPs") or []
            info["self_ip"] = str(ips[0]) if ips else ""
            uid = self_node.get("UserID")
            users = data.get("User") or {}
            user_obj = users.get(str(uid)) if uid is not None else {}
            if not isinstance(user_obj, dict) and users:
                user_obj = next((u for u in users.values() if isinstance(u, dict)), {})
            info["login_name"] = str((user_obj or {}).get("LoginName") or "")
            info["display_name"] = str((user_obj or {}).get("DisplayName") or "")
            ct = data.get("CurrentTailnet") or {}
            info["tailnet"] = str(ct.get("Name") or info["login_name"] or "")
    except Exception:
        pass
    return info


# ---------------------------------------------------------------------------
# LAN mDNS + Subnet + USB Auto-Discovery
# ---------------------------------------------------------------------------

def _build_mdns_ptr_query(service_names: list[str]) -> bytes:
    hdr = struct.pack(">HHHHHH", 0, 0, len(service_names), 0, 0, 0)
    body = bytearray()
    for name in service_names:
        for label in name.strip(".").split("."):
            lb = label.encode("utf-8")
            body.append(len(lb))
            body.extend(lb)
        body.append(0)
        body.extend(struct.pack(">HH", 12, 1))
    return hdr + bytes(body)


def _read_dns_name(pkt: bytes, off: int) -> tuple[str, int]:
    labels: list[str] = []
    seen: set[int] = set()
    cur = off
    jumped = False
    end_off = off
    total = len(pkt)
    while cur < total:
        if cur in seen:
            break
        seen.add(cur)
        ln = pkt[cur]
        if ln == 0:
            if not jumped:
                end_off = cur + 1
            break
        if (ln & 0xC0) == 0xC0:
            if cur + 1 >= total:
                break
            ptr = ((ln & 0x3F) << 8) | pkt[cur + 1]
            if not jumped:
                end_off = cur + 2
            jumped = True
            cur = ptr
            continue
        cur += 1
        labels.append(pkt[cur : cur + ln].decode("utf-8", errors="replace"))
        cur += ln
    return ".".join(labels), (end_off if jumped else min(cur + 1, total))


def parse_mdns_adb_records(pkt: bytes, src_ip: str = "") -> list[dict[str, Any]]:
    if len(pkt) < 12:
        return []
    qd, an, ns, ar = struct.unpack_from(">HHHH", pkt, 4)
    pos = 12
    for _ in range(qd):
        if pos >= len(pkt):
            return []
        _, pos = _read_dns_name(pkt, pos)
        pos += 4

    records: list[dict[str, Any]] = []
    for _ in range(an + ns + ar):
        if pos >= len(pkt):
            break
        name, pos = _read_dns_name(pkt, pos)
        if pos + 10 > len(pkt):
            break
        rtype, _rclass, _ttl, rdlen = struct.unpack_from(">HHIH", pkt, pos)
        pos += 10
        rdata_off = pos
        pos = min(len(pkt), pos + rdlen)
        if rtype == 12:  # PTR
            target, _ = _read_dns_name(pkt, rdata_off)
            records.append({"type": "PTR", "name": name.lower(), "target": target, "src_ip": src_ip})
        elif rtype == 33 and rdata_off + 6 <= pos:  # SRV
            _prio, _wt, port = struct.unpack_from(">HHH", pkt, rdata_off)
            target, _ = _read_dns_name(pkt, rdata_off + 6)
            records.append({"type": "SRV", "name": name, "target_host": target.rstrip("."), "port": int(port), "src_ip": src_ip})
        elif rtype == 1 and rdlen == 4 and rdata_off + 4 <= pos:  # A
            ipv4 = socket.inet_ntoa(pkt[rdata_off : rdata_off + 4])
            records.append({"type": "A", "name": name.rstrip("."), "ip": ipv4, "src_ip": src_ip})
    return records


def _local_lan_subnets() -> list[tuple[str, str, ipaddress.IPv4Network]]:
    nets: list[tuple[str, str, ipaddress.IPv4Network]] = []
    try:
        cp = subprocess.run(["ip", "-4", "-j", "addr", "show", "up"], capture_output=True, text=True, timeout=2.5)
        if cp.returncode == 0 and cp.stdout.strip():
            ifaces = json.loads(cp.stdout)
            for iface in ifaces:
                ifname = str(iface.get("ifname") or "")
                if not ifname or ifname in ("lo", "tailscale0", "docker0") or ifname.startswith(("br-", "veth", "virbr")):
                    continue
                for ai in iface.get("addr_info") or []:
                    if ai.get("family") != "inet":
                        continue
                    ip_s = str(ai.get("local") or "")
                    plen = int(ai.get("prefixlen") or 24)
                    if not ip_s:
                        continue
                    ip_obj = ipaddress.IPv4Address(ip_s)
                    if ip_obj.is_loopback or ip_obj in ipaddress.IPv4Network("100.64.0.0/10"):
                        continue
                    if not ip_obj.is_private:
                        continue
                    net = ipaddress.IPv4Network(f"{ip_s}/{max(24, plen)}", strict=False)
                    nets.append((ifname, ip_s, net))
    except Exception:
        pass
    return nets


def _scan_adb_mdns(local_ips: list[str], *, timeout_sec: float = 1.6) -> list[dict[str, Any]]:
    queries = ["_adb-tls-connect._tcp.local", "_adb-tls-pairing._tcp.local", "_adb._tcp.local"]
    q_pkt = _build_mdns_ptr_query(queries)
    socks: list[socket.socket] = []
    bind_ips = local_ips or [""]
    for lip in bind_ips[:3]:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
            except Exception:
                pass
            sock.bind(("", 5353))
            iface_bytes = socket.inet_aton(lip) if lip else struct.pack("=I", socket.INADDR_ANY)
            mreq = socket.inet_aton("224.0.0.251") + iface_bytes
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
            if lip:
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, iface_bytes)
            sock.settimeout(0.25)
            sock.sendto(q_pkt, ("224.0.0.251", 5353))
            socks.append(sock)
        except Exception:
            try:
                sock.close()
            except Exception:
                pass

    raw_records: list[dict[str, Any]] = []
    deadline = time.monotonic() + max(0.4, min(float(timeout_sec), 4.0))
    while socks and time.monotonic() < deadline:
        for s in list(socks):
            try:
                pkt, addr = s.recvfrom(4096)
                raw_records.extend(parse_mdns_adb_records(pkt, addr[0]))
            except socket.timeout:
                continue
            except Exception:
                continue
    for s in socks:
        try:
            s.close()
        except Exception:
            pass

    a_map: dict[str, str] = {}
    ptr_instances: dict[str, str] = {}
    for rec in raw_records:
        if rec["type"] == "A" and rec.get("ip"):
            a_map[rec["name"].lower()] = rec["ip"]
        elif rec["type"] == "PTR":
            ptr_name = rec.get("name") or ""
            tgt = rec.get("target") or ""
            if "_adb-tls-pairing._tcp" in ptr_name:
                ptr_instances[tgt.lower()] = "pairing"
            elif "_adb-tls-connect._tcp" in ptr_name:
                ptr_instances[tgt.lower()] = "connect"
            elif "_adb._tcp" in ptr_name:
                ptr_instances[tgt.lower()] = "adb"

    by_ip: dict[str, dict[str, Any]] = {}
    for rec in raw_records:
        if rec["type"] != "SRV":
            continue
        srv_name_low = str(rec.get("name") or "").lower()
        kind = ptr_instances.get(srv_name_low, "")
        if not kind:
            if "_adb-tls-pairing._tcp" in srv_name_low:
                kind = "pairing"
            elif "_adb-tls-connect._tcp" in srv_name_low:
                kind = "connect"
            elif "_adb._tcp" in srv_name_low:
                kind = "adb"
            else:
                continue
        host_name = str(rec.get("target_host") or "")
        ip = a_map.get(host_name.lower()) or str(rec.get("src_ip") or "")
        port = int(rec.get("port") or 0)
        if not ip or port <= 0:
            continue
        slot = by_ip.setdefault(
            ip,
            {
                "host": ip,
                "mdns_name": host_name,
                "connect_port": None,
                "pair_port": None,
                "tcp5555_open": False,
                "usb_serial": "",
                "source": "mdns",
                "label": host_name.replace(".local", "") or ip,
                "model": "",
                "android_version": "",
            },
        )
        if host_name and not slot["mdns_name"]:
            slot["mdns_name"] = host_name
        if kind == "pairing":
            slot["pair_port"] = port
        else:
            slot["connect_port"] = port
    return list(by_ip.values())


def _scan_lan_tcp_5555(nets: list[tuple[str, str, ipaddress.IPv4Network]], *, timeout: float = 0.25) -> list[str]:
    candidates: list[str] = []
    self_ips = {ip for _, ip, _ in nets}
    for _ifn, _lip, net in nets[:2]:
        for host in list(net.hosts())[:254]:
            hs = str(host)
            if hs not in self_ips:
                candidates.append(hs)
    if not candidates:
        return []

    def _probe(ip: str) -> str | None:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(timeout)
        try:
            return ip if s.connect_ex((ip, 5555)) == 0 else None
        except Exception:
            return None
        finally:
            try:
                s.close()
            except Exception:
                pass

    hits: list[str] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=64) as ex:
        for res in ex.map(_probe, candidates):
            if res:
                hits.append(res)
    return hits


def _probe_usb_wlan_ip(adb_bin: str, serial: str) -> str:
    rc, out = _run_adb(adb_bin, ["-s", serial, "shell", "ip", "-4", "addr", "show", "wlan0"], timeout=3.0)
    if rc == 0 and out:
        m = re.search(r"inet\s+(\d+\.\d+\.\d+\.\d+)/", out)
        if m:
            return m.group(1)
    rc2, out2 = _run_adb(adb_bin, ["-s", serial, "shell", "ip", "route", "get", "1.1.1.1"], timeout=3.0)
    if rc2 == 0 and out2:
        m2 = re.search(r"src\s+(\d+\.\d+\.\d+\.\d+)", out2)
        if m2:
            return m2.group(1)
    return ""


def _probe_tailscale_installed(adb_bin: str, serial: str) -> bool:
    rc, out = _run_adb(adb_bin, ["-s", serial, "shell", "pm", "path", TAILSCALE_ANDROID_PKG], timeout=3.0)
    return rc == 0 and "package:" in out


_PHONE_USB_VENDORS = {
    "12d1": "华为/荣耀",
    "18d1": "Google Pixel",
    "2717": "小米/红米",
    "22d9": "OPPO/一加/realme",
    "2d95": "vivo/iQOO",
    "04e8": "Samsung",
    "05c6": "Qualcomm/Android",
    "0e8d": "MediaTek/Android",
    "1949": "Amazon/Android",
    "2a70": "OnePlus",
    "1782": "Spreadtrum/Android",
}


def _discover_thinkbook_usb_phones(root: Path) -> dict[str, Any]:
    """Query ThinkBook USB ADB devices & phone-like USB descriptors via DSH Gateway :8791."""
    if str(root).startswith("/tmp"):
        return {"ok": False, "devices": [], "usb_warnings": []}
    try:
        import host_bridge_helper as hb  # type: ignore

        code = r"""
import json, os, re, shutil, subprocess
from pathlib import Path

path_parts = [
    str(Path.home() / ".local/bin"),
    str(Path.home() / "Android/Sdk/platform-tools"),
    str(Path.home() / ".local/share/platform-tools"),
    "/usr/bin",
    "/bin",
]
env = dict(os.environ)
env["PATH"] = ":".join(path_parts + [env.get("PATH", "")])
adb_bin = shutil.which("adb", path=env["PATH"]) or ""
devices = []
if adb_bin:
    cp = subprocess.run([adb_bin, "devices", "-l"], env=env, capture_output=True, text=True, timeout=4.0)
    for line in (cp.stdout or "").splitlines():
        s = line.strip()
        if not s or s.startswith("List of devices") or s.startswith("*"):
            continue
        parts = s.split()
        if len(parts) < 2:
            continue
        serial, state = parts[0], parts[1]
        if ":" in serial or serial.startswith("emulator-"):
            continue
        meta = {"serial": serial, "state": state}
        for tok in parts[2:]:
            if ":" in tok:
                k, v = tok.split(":", 1)
                meta[k] = v
        wlan_ip = ""
        model = meta.get("model", "")
        aver = ""
        ts_inst = False
        if state == "device":
            r_m = subprocess.run([adb_bin, "-s", serial, "shell", "getprop", "ro.product.model"], env=env, capture_output=True, text=True, timeout=2.5)
            if r_m.returncode == 0 and r_m.stdout.strip():
                model = r_m.stdout.strip().splitlines()[-1]
            r_v = subprocess.run([adb_bin, "-s", serial, "shell", "getprop", "ro.build.version.release"], env=env, capture_output=True, text=True, timeout=2.5)
            if r_v.returncode == 0 and r_v.stdout.strip():
                aver = r_v.stdout.strip().splitlines()[-1]
            r_ip = subprocess.run([adb_bin, "-s", serial, "shell", "ip", "-4", "addr", "show", "wlan0"], env=env, capture_output=True, text=True, timeout=2.5)
            m_ip = re.search(r"inet\s+(\d+\.\d+\.\d+\.\d+)/", r_ip.stdout or "")
            if m_ip:
                wlan_ip = m_ip.group(1)
            r_ts = subprocess.run([adb_bin, "-s", serial, "shell", "pm", "path", "com.tailscale.ipn"], env=env, capture_output=True, text=True, timeout=2.5)
            ts_inst = (r_ts.returncode == 0 and "package:" in (r_ts.stdout or ""))
        devices.append({
            "serial": serial, "state": state, "model": model,
            "android_version": aver, "wlan_ip": wlan_ip, "tailscale_installed": ts_inst,
        })

usb_phones = []
if not devices:
    r_usb = subprocess.run(["lsusb"], capture_output=True, text=True, timeout=3.0)
    for line in (r_usb.stdout or "").splitlines():
        m = re.search(r"ID\s+([0-9a-fA-F]{4}):([0-9a-fA-F]{4})\s+(.*)$", line)
        if not m:
            continue
        vid, pid, desc = m.group(1).lower(), m.group(2).lower(), m.group(3).strip()
        if "receiver" in desc.lower() or "bluetooth" in desc.lower() or "hub" in desc.lower():
            continue
        usb_phones.append({"vid": vid, "pid": pid, "desc": desc})
print(json.dumps({"ok": True, "devices": devices, "usb_raw": usb_phones}, ensure_ascii=False))
"""
        res = hb._run_thinkbook_py(code, timeout_sec=10.0)
        return res if isinstance(res, dict) else {"ok": False, "devices": [], "usb_raw": []}
    except Exception:
        return {"ok": False, "devices": [], "usb_raw": []}


def bridge_thinkbook_usb_action(root: Path, *, serial: str, action: str, alias: str = "") -> dict[str, Any]:
    """Use DSH Gateway -> ThinkBook USB ADB to enable tcpip 5555 or push/install Tailscale APK."""
    clean_serial = _validate_usb_serial(serial)
    act = str(action or "").strip().lower()
    import host_bridge_helper as hb  # type: ignore

    if act == "install_tailscale":
        apk = _ensure_tailscale_apk()
        ts_acct = get_tailscale_account_info()
        code = """
import base64, json, os, shutil, subprocess, sys
from pathlib import Path
args = json.loads(base64.b64decode(sys.argv[1]).decode("utf-8"))
serial = args["serial"]
apk_remote = args["apk_remote"]
path_parts = [str(Path.home() / ".local/bin"), str(Path.home() / "Android/Sdk/platform-tools"), "/usr/bin", "/bin"]
env = dict(os.environ)
env["PATH"] = ":".join(path_parts + [env.get("PATH", "")])
adb_bin = shutil.which("adb", path=env["PATH"])
if not adb_bin:
    raise RuntimeError("ThinkBook 未找到 adb")
local_apk = Path("/tmp/tailscale.apk")
if not local_apk.is_file() or local_apk.stat().st_size < 1_000_000:
    cp_scp = subprocess.run(["scp", "-o", "ConnectTimeout=8", "-o", "BatchMode=yes", f"leishen:{apk_remote}", str(local_apk)], capture_output=True, text=True, timeout=60.0)
    if cp_scp.returncode != 0:
        raise RuntimeError("从 leishen 同步 Tailscale APK 到 ThinkBook 失败: " + (cp_scp.stderr or cp_scp.stdout))
r_st = subprocess.run([adb_bin, "-s", serial, "get-state"], env=env, capture_output=True, text=True, timeout=4.0)
if r_st.returncode != 0 or r_st.stdout.strip() != "device":
    raise RuntimeError(f"ThinkBook USB 手机 {serial} 未在线或未解锁授权 ADB")
r_pm = subprocess.run([adb_bin, "-s", serial, "shell", "pm", "path", "com.tailscale.ipn"], env=env, capture_output=True, text=True, timeout=4.0)
already = r_pm.returncode == 0 and "package:" in (r_pm.stdout or "")
inst_now = False
out_in = ""
if not already:
    r_in = subprocess.run([adb_bin, "-s", serial, "install", "-r", "-g", str(local_apk)], env=env, capture_output=True, text=True, timeout=90.0)
    out_in = (r_in.stdout or "") + (r_in.stderr or "")
    if r_in.returncode != 0 or "success" not in out_in.lower():
        raise RuntimeError("ThinkBook USB 安装失败（请在手机解锁并确认安装权限）: " + out_in.strip())
    inst_now = True
subprocess.run([adb_bin, "-s", serial, "shell", "monkey", "-p", "com.tailscale.ipn", "-c", "android.intent.category.LAUNCHER", "1"], env=env, capture_output=True, text=True, timeout=5.0)
print(json.dumps({"ok": True, "already_installed": already, "installed_now": inst_now, "launched": True}))
"""
        res = hb._run_thinkbook_py(code, payload={"serial": clean_serial, "apk_remote": str(apk)}, timeout_sec=110.0)
        acct_hint = ts_acct.get("login_name") or "demoultra@gmail.com"
        return {
            "ok": bool(res.get("ok")),
            "serial": clean_serial,
            "host_node": "thinkbook",
            "installed_now": bool(res.get("installed_now")),
            "launched": bool(res.get("launched")),
            "tailscale_account": ts_acct,
            "message": f"已通过 ThinkBook USB 自动{'安装并' if res.get('installed_now') else ''}打开手机 Tailscale，请在手机点 Sign in 登录 {acct_hint}",
        }

    if act == "enable_wireless":
        code = r"""
import base64, json, os, re, shutil, subprocess, sys
from pathlib import Path
args = json.loads(base64.b64decode(sys.argv[1]).decode("utf-8"))
serial = args["serial"]
path_parts = [str(Path.home() / ".local/bin"), str(Path.home() / "Android/Sdk/platform-tools"), "/usr/bin", "/bin"]
env = dict(os.environ)
env["PATH"] = ":".join(path_parts + [env.get("PATH", "")])
adb_bin = shutil.which("adb", path=env["PATH"])
if not adb_bin:
    raise RuntimeError("ThinkBook 未找到 adb")
r_ip = subprocess.run([adb_bin, "-s", serial, "shell", "ip", "-4", "addr", "show", "wlan0"], env=env, capture_output=True, text=True, timeout=4.0)
m = re.search(r"inet\s+(\d+\.\d+\.\d+\.\d+)/", r_ip.stdout or "")
wlan_ip = m.group(1) if m else ""
if not wlan_ip:
    raise RuntimeError("手机未连上 Wi-Fi，无法转为无线调试")
r_tc = subprocess.run([adb_bin, "-s", serial, "tcpip", "5555"], env=env, capture_output=True, text=True, timeout=8.0)
if r_tc.returncode != 0:
    raise RuntimeError("adb tcpip 5555 失败: " + (r_tc.stderr or r_tc.stdout))
print(json.dumps({"ok": True, "wlan_ip": wlan_ip}))
"""
        res = hb._run_thinkbook_py(code, payload={"serial": clean_serial}, timeout_sec=15.0)
        wlan_ip = str(res.get("wlan_ip") or "")
        if not wlan_ip:
            raise RuntimeError("未能获取手机 Wi-Fi IP")
        time.sleep(1.5)
        return connect_remote_phone(root, host=wlan_ip, port=5555, alias=alias, switch_tcpip=False)

    raise ValueError(f"Unsupported ThinkBook USB action: {action}")


def discover_lan_phones(root: Path, *, timeout_sec: float = 1.6, scan_5555: bool = True) -> dict[str, Any]:
    adb_bin = _find_adb()
    nets = _local_lan_subnets()
    local_ips = [lip for _, lip, _ in nets]
    reg = _load_registry(root)
    reg_serials = {str(v.get("serial") or "").strip() for v in reg.values()}

    discovered_map: dict[str, dict[str, Any]] = {}
    usb_warnings: list[str] = []

    # 1. USB physical devices currently plugged into this server
    if adb_bin:
        for dev in _list_adb_devices(adb_bin):
            serial = str(dev.get("serial") or "").strip()
            if not serial or serial.startswith("127.0.0.1:") or serial.startswith("emulator:") or serial.startswith("emulator-") or ":" in serial:
                continue
            online = dev.get("state") == "device"
            props = _probe_device_props(adb_bin, serial) if online else {}
            wlan_ip = _probe_usb_wlan_ip(adb_bin, serial) if online else ""
            ts_inst = _probe_tailscale_installed(adb_bin, serial) if online else False
            model = str(props.get("model") or dev.get("model") or serial)
            discovered_map[f"usb:{serial}"] = {
                "key": f"usb:{serial}",
                "kind": "usb",
                "host": wlan_ip or serial,
                "wlan_ip": wlan_ip,
                "usb_serial": serial,
                "connect_port": None,
                "pair_port": None,
                "tcp5555_open": False,
                "label": model,
                "model": model,
                "android_version": str(props.get("android_version") or ""),
                "adb_state": str(dev.get("state") or "offline"),
                "online": online,
                "already_saved": serial in reg_serials,
                "tailscale_installed": ts_inst,
            }

    # 1b. USB physical devices plugged into ThinkBook host (via DSH Gateway)
    tb_usb = _discover_thinkbook_usb_phones(root)
    for dev in tb_usb.get("devices") or []:
        serial = str(dev.get("serial") or "").strip()
        if not serial:
            continue
        wlan_ip = str(dev.get("wlan_ip") or "")
        model = str(dev.get("model") or serial)
        discovered_map[f"tb_usb:{serial}"] = {
            "key": f"tb_usb:{serial}",
            "kind": "usb",
            "host_node": "thinkbook",
            "host": wlan_ip or serial,
            "wlan_ip": wlan_ip,
            "usb_serial": serial,
            "connect_port": None,
            "pair_port": None,
            "tcp5555_open": False,
            "label": f"{model} (ThinkBook USB)",
            "model": model,
            "android_version": str(dev.get("android_version") or ""),
            "adb_state": str(dev.get("state") or "offline"),
            "online": dev.get("state") == "device",
            "already_saved": bool(wlan_ip and f"{wlan_ip}:5555" in reg_serials),
            "tailscale_installed": bool(dev.get("tailscale_installed")),
        }
    if not (tb_usb.get("devices") or []):
        for raw_u in tb_usb.get("usb_raw") or []:
            vid = str(raw_u.get("vid") or "").lower()
            desc = str(raw_u.get("desc") or "")
            if vid in _PHONE_USB_VENDORS or "huawei" in desc.lower() or "xiaomi" in desc.lower() or "android" in desc.lower():
                brand = _PHONE_USB_VENDORS.get(vid, "Android")
                usb_warnings.append(
                    f"检测到 ThinkBook USB 已接入 {brand} 手机（{desc}），但未露出 ADB 调试接口："
                    "请在手机「开发者选项」开启「USB 调试」与「仅充电模式下允许 ADB 调试」，并在通知栏切换 USB 模式后点确定授权，再重新扫描。"
                )

    # 2. mDNS Wireless Debugging broadcasts (_adb-tls-connect / _adb-tls-pairing / _adb)
    mdns_hits = _scan_adb_mdns(local_ips, timeout_sec=timeout_sec)
    for item in mdns_hits:
        ip = item["host"]
        discovered_map[f"lan:{ip}"] = {
            "key": f"lan:{ip}",
            "kind": "wireless_mdns",
            "host": ip,
            "wlan_ip": ip,
            "usb_serial": "",
            "connect_port": item.get("connect_port"),
            "pair_port": item.get("pair_port"),
            "tcp5555_open": False,
            "label": item.get("label") or ip,
            "model": item.get("model") or "",
            "android_version": "",
            "adb_state": "mdns",
            "online": bool(item.get("connect_port")),
            "already_saved": bool(item.get("connect_port") and f"{ip}:{item['connect_port']}" in reg_serials),
            "tailscale_installed": False,
        }

    # 3. Fast LAN TCP 5555 sweep for legacy/already-tcpip phones
    if scan_5555 and nets:
        for ip in _scan_lan_tcp_5555(nets):
            k = f"lan:{ip}"
            if k in discovered_map:
                discovered_map[k]["tcp5555_open"] = True
                if not discovered_map[k].get("connect_port"):
                    discovered_map[k]["connect_port"] = 5555
                discovered_map[k]["online"] = True
            else:
                discovered_map[k] = {
                    "key": k,
                    "kind": "lan_tcp5555",
                    "host": ip,
                    "wlan_ip": ip,
                    "usb_serial": "",
                    "connect_port": 5555,
                    "pair_port": None,
                    "tcp5555_open": True,
                    "label": ip,
                    "model": "",
                    "android_version": "",
                    "adb_state": "port5555",
                    "online": True,
                    "already_saved": f"{ip}:5555" in reg_serials,
                    "tailscale_installed": False,
                }

    items = list(discovered_map.values())
    items.sort(key=lambda x: (0 if x["kind"] == "usb" else (1 if x.get("connect_port") else 2), str(x["host"])))
    return {
        "ok": True,
        "lan_subnets": [{"iface": ifn, "local_ip": lip, "cidr": str(net)} for ifn, lip, net in nets],
        "discovered": items,
        "usb_warnings": usb_warnings,
        "tailscale_account": get_tailscale_account_info(),
    }


def _discover_tailscale_peers(root: Path) -> list[dict[str, Any]]:
    try:
        import network_helper  # type: ignore

        topo = network_helper.read_tailscale_topology(Path(root), include_netcheck=False)
        peers = topo.get("peers") or []
    except Exception:
        peers = []

    out: list[dict[str, Any]] = []
    for p in peers:
        if not isinstance(p, dict):
            continue
        os_name = str(p.get("os") or "").strip()
        ipv4 = str(p.get("ipv4") or "").strip()
        if not ipv4:
            continue
        is_android = os_name.lower() == "android"
        out.append(
            {
                "id": str(p.get("id") or ""),
                "hostname": str(p.get("hostname") or ""),
                "display_name": str(p.get("display_name") or p.get("hostname") or ipv4),
                "os": os_name,
                "is_android": is_android,
                "ipv4": ipv4,
                "online": bool(p.get("online")),
                "conn_mode": str(p.get("conn_mode") or ""),
                "conn_label": str(p.get("conn_label") or ""),
                "relay_city": str(p.get("relay_city") or ""),
            }
        )
    out.sort(key=lambda item: (0 if item["is_android"] else 1, 0 if item["online"] else 1, item["display_name"].lower()))
    return out


def _read_dsh_scrcpy_status(root: Path) -> dict[str, Any]:
    configured = False
    for dsh_cfg in (
        Path(root) / "dsh-tools-daemon/mcp_servers.json",
        Path(root).parent / "dsh-tools-daemon/mcp_servers.json",
    ):
        if not dsh_cfg.is_file():
            continue
        try:
            data = json.loads(dsh_cfg.read_text(encoding="utf-8"))
            srvs = data.get("servers") if isinstance(data, dict) else data
            if isinstance(srvs, list):
                configured = any(
                    isinstance(item, dict) and str(item.get("serverName") or item.get("name") or "") == "scrcpy"
                    for item in srvs
                )
            elif isinstance(srvs, dict):
                configured = bool(srvs.get("scrcpy"))
            if configured:
                break
        except Exception:
            continue
    return {
        "configured": configured,
        "server_name": "scrcpy",
        "dsh_endpoint": "http://127.0.0.1:8792",
    }


def _probe_device_props(adb_bin: str, serial: str) -> dict[str, Any]:
    model = ""
    android_ver = ""
    screen_w = 0
    screen_h = 0
    rc_m, out_m = _run_adb(adb_bin, ["-s", serial, "shell", "getprop", "ro.product.model"], timeout=4.0)
    if rc_m == 0 and out_m:
        model = out_m.splitlines()[-1].strip()
    rc_v, out_v = _run_adb(adb_bin, ["-s", serial, "shell", "getprop", "ro.build.version.release"], timeout=4.0)
    if rc_v == 0 and out_v:
        android_ver = out_v.splitlines()[-1].strip()
    rc_s, out_s = _run_adb(adb_bin, ["-s", serial, "shell", "wm", "size"], timeout=4.0)
    if rc_s == 0 and out_s:
        m = re.findall(r"(\d+)\s*x\s*(\d+)", out_s)
        if m:
            screen_w = int(m[-1][0])
            screen_h = int(m[-1][1])
    return {
        "model": model,
        "android_version": android_ver,
        "screen_width": screen_w,
        "screen_height": screen_h,
    }


# ---------------------------------------------------------------------------
# Phone Discovery, Pairing, Connecting, & Actions
# ---------------------------------------------------------------------------

def list_phones_payload(root: Path, *, include_tailscale: bool = True) -> dict[str, Any]:
    adb_bin = _find_adb()
    ffmpeg_bin = _find_ffmpeg()
    scrcpy_server, scrcpy_ver = _find_scrcpy_server()
    reg = _load_registry(root)
    reg_serials = {str(v.get("serial") or "").strip() for v in reg.values()}
    adb_devs = _list_adb_devices(adb_bin)
    adb_by_serial = {d["serial"]: d for d in adb_devs}
    ts_peers = _discover_tailscale_peers(root) if include_tailscale else []
    ts_by_ip = {p["ipv4"]: p for p in ts_peers}

    phones: list[dict[str, Any]] = []
    seen_serials: set[str] = set()

    with _SESSIONS_LOCK:
        active_sessions = {k: s.status_snapshot() for k, s in _SESSIONS.items()}
        fail_info = dict(_SCRCPY_FAILURES)

    for pid, entry in reg.items():
        serial = str(entry.get("serial") or f"{entry.get('host')}:{entry.get('port')}")
        seen_serials.add(serial)
        dev_info = adb_by_serial.get(serial, {})
        state = str(dev_info.get("state") or "offline")
        online = state == "device"
        sess = active_sessions.get(serial) or {}
        fail = fail_info.get(serial)
        ts_peer = ts_by_ip.get(str(entry.get("host") or ""))
        phones.append(
            {
                "id": pid,
                "target": f"phone:{pid}",
                "label": str(entry.get("label") or entry.get("model") or pid),
                "host": str(entry.get("host") or ""),
                "port": int(entry.get("port") or (0 if ":" not in serial else 5555)),
                "is_usb": ":" not in serial,
                "serial": serial,
                "model": str(entry.get("model") or dev_info.get("model") or ""),
                "android_version": str(entry.get("android_version") or ""),
                "screen_width": int(sess.get("device_width") or entry.get("screen_width") or 0),
                "screen_height": int(sess.get("device_height") or entry.get("screen_height") or 0),
                "online": online,
                "adb_state": state,
                "saved": True,
                "stream_backend": "scrcpy" if sess.get("video_ready") else ("adb" if online else "offline"),
                "scrcpy_active": bool(sess.get("running")),
                "fps": float(sess.get("fps") or 0.0),
                "scrcpy_error": str(sess.get("error") or (fail[1] if fail else "")),
                "tailscale": ts_peer,
                "last_connected_at": entry.get("last_connected_at"),
            }
        )

    for dev in adb_devs:
        serial = dev["serial"]
        if serial in seen_serials or not _is_remote_phone_adb_serial(serial, reg_serials):
            continue
        host, _, port_s = serial.rpartition(":")
        pid = sanitize_phone_id(serial.replace(":", "_").replace(".", "_"))
        online = dev.get("state") == "device"
        sess = active_sessions.get(serial) or {}
        phones.append(
            {
                "id": pid,
                "target": f"phone:{pid}",
                "label": str(dev.get("model") or serial),
                "host": host or serial,
                "port": int(port_s) if port_s.isdigit() else 5555,
                "serial": serial,
                "model": str(dev.get("model") or ""),
                "android_version": "",
                "screen_width": int(sess.get("device_width") or 0),
                "screen_height": int(sess.get("device_height") or 0),
                "online": online,
                "adb_state": str(dev.get("state") or "offline"),
                "saved": False,
                "stream_backend": "scrcpy" if sess.get("video_ready") else ("adb" if online else "offline"),
                "scrcpy_active": bool(sess.get("running")),
                "fps": float(sess.get("fps") or 0.0),
                "scrcpy_error": str(sess.get("error") or ""),
                "tailscale": ts_by_ip.get(host),
                "last_connected_at": None,
            }
        )

    phones.sort(key=lambda item: (0 if item["online"] else 1, 0 if item["saved"] else 1, item["label"].lower()))
    return {
        "ok": True,
        "adb_available": bool(adb_bin),
        "ffmpeg_available": bool(ffmpeg_bin),
        "scrcpy_available": bool(scrcpy_server),
        "scrcpy_server_path": scrcpy_server,
        "scrcpy_version": scrcpy_ver,
        "phones": phones,
        "tailscale_peers": ts_peers,
        "tailscale_account": get_tailscale_account_info(),
        "dsh_scrcpy_mcp": _read_dsh_scrcpy_status(root),
    }


def list_active_phone_targets(root: Path) -> list[dict[str, Any]]:
    payload = list_phones_payload(root, include_tailscale=False)
    out: list[dict[str, Any]] = []
    for p in payload.get("phones") or []:
        out.append(
            {
                "target": p["target"],
                "id": p["id"],
                "label": p["label"],
                "serial": p["serial"],
                "host": p["host"],
                "port": p["port"],
                "model": p["model"],
                "online": bool(p["online"]),
                "adb_state": p["adb_state"],
                "stream_backend": p["stream_backend"],
                "fps": p["fps"],
            }
        )
    return out


def pair_remote_phone(root: Path, *, host: Any, port: Any, pairing_code: Any) -> dict[str, Any]:
    adb_bin = _find_adb()
    if not adb_bin:
        raise RuntimeError("服务器未安装 adb")
    clean_host = validate_host(host)
    clean_port = validate_port(port, field_name="pair_port")
    clean_code = validate_pair_code(pairing_code)

    rc, out = _run_adb(adb_bin, ["pair", f"{clean_host}:{clean_port}", clean_code], timeout=15.0)
    low = out.lower()
    if rc != 0 or "failed" in low or "error:" in low:
        hint = out or f"adb pair failed (rc={rc})"
        if "protocol fault" in low or "connection refused" in low:
            hint = f"{hint}（请确认手机与服务器 Tailscale 均为在线、配对端口与 6 位配对码未过期）"
        return {"ok": False, "host": clean_host, "port": clean_port, "error": hint, "output": out}
    return {
        "ok": True,
        "host": clean_host,
        "port": clean_port,
        "output": out or f"Successfully paired with {clean_host}:{clean_port}",
    }


def _validate_usb_serial(serial: Any) -> str:
    s = str(serial or "").strip()
    if not s or len(s) > 64 or not re.match(r"^[a-zA-Z0-9._-]+$", s):
        raise ValueError(f"Invalid USB serial: {serial}")
    return s


def connect_remote_phone(
    root: Path,
    *,
    host: Any = "",
    port: Any = 5555,
    serial_override: Any = "",
    alias: str = "",
    switch_tcpip: bool = False,
) -> dict[str, Any]:
    adb_bin = _find_adb()
    if not adb_bin:
        raise RuntimeError("服务器未安装 adb")
    raw_serial = str(serial_override or "").strip()
    is_usb = bool(raw_serial and ":" not in raw_serial)
    if is_usb:
        serial = _validate_usb_serial(raw_serial)
        clean_host = ""
        clean_port = 0
        rc, out = 0, f"USB connected {serial}"
    else:
        if not host and raw_serial and ":" in raw_serial:
            host, _, port = raw_serial.rpartition(":")
        clean_host = validate_host(host)
        clean_port = validate_port(port, field_name="port")
        serial = f"{clean_host}:{clean_port}"
        rc, out = _run_adb(adb_bin, ["connect", serial], timeout=12.0)
    rc_state, out_state = _run_adb(adb_bin, ["-s", serial, "get-state"], timeout=4.0)
    dev_state = out_state.strip().splitlines()[-1] if out_state.strip() else ""
    if rc_state != 0 or dev_state != "device":
        devs = {d["serial"]: d.get("state", "") for d in _list_adb_devices(adb_bin)}
        dev_state = devs.get(serial, dev_state or "offline")
        if dev_state == "unauthorized":
            return {
                "ok": False,
                "serial": serial,
                "adb_state": "unauthorized",
                "error": f"设备 {serial} 等待授权：请在手机弹窗勾选「始终允许」并点击确定后再点一次连接",
                "output": out,
            }
        if rc != 0 or dev_state != "device":
            return {
                "ok": False,
                "serial": serial,
                "adb_state": dev_state or "offline",
                "error": out or f"无法连接 {serial} (state={dev_state or 'offline'})",
                "output": out,
            }

    final_port = clean_port
    tcpip_note = ""
    if is_usb:
        wlan_ip = _probe_usb_wlan_ip(adb_bin, serial)
        if switch_tcpip:
            rc_tc, out_tc = _run_adb(adb_bin, ["-s", serial, "tcpip", "5555"], timeout=8.0)
            if rc_tc == 0 and wlan_ip:
                time.sleep(1.2)
                new_serial = f"{wlan_ip}:5555"
                _run_adb(adb_bin, ["connect", new_serial], timeout=10.0)
                rc_s2, out_s2 = _run_adb(adb_bin, ["-s", new_serial, "get-state"], timeout=4.0)
                if rc_s2 == 0 and out_s2.strip() == "device":
                    serial = new_serial
                    clean_host = wlan_ip
                    final_port = 5555
                    is_usb = False
                    tcpip_note = f"已通过 USB 开启无线调试 {new_serial}，可拔掉数据线继续使用"
                else:
                    tcpip_note = f"已开启 tcpip 5555，但暂未连上 {new_serial}，先保持 USB 直连"
            else:
                tcpip_note = f"未开启无线调试（{out_tc or '无WLAN IP'}），保持 USB 直连"
        elif wlan_ip:
            clean_host = wlan_ip
    elif switch_tcpip and clean_port != 5555:
        rc_tc, out_tc = _run_adb(adb_bin, ["-s", serial, "tcpip", "5555"], timeout=8.0)
        if rc_tc == 0:
            time.sleep(1.2)
            new_serial = f"{clean_host}:5555"
            _run_adb(adb_bin, ["connect", new_serial], timeout=10.0)
            rc_s2, out_s2 = _run_adb(adb_bin, ["-s", new_serial, "get-state"], timeout=4.0)
            if rc_s2 == 0 and out_s2.strip() == "device":
                _run_adb(adb_bin, ["disconnect", serial], timeout=4.0)
                serial = new_serial
                final_port = 5555
                tcpip_note = "已切换固定 5555 端口（下次重启前有效）"
            else:
                tcpip_note = f"已尝试 tcpip 5555，暂继续使用原端口 {clean_port}"
        else:
            tcpip_note = f"tcpip 5555 未生效（{out_tc}），继续使用原端口 {clean_port}"

    props = _probe_device_props(adb_bin, serial)
    reg = _load_registry(root)

    existing_id = ""
    if alias.strip():
        existing_id = sanitize_phone_id(alias)
    else:
        for pid_k, item_v in reg.items():
            if str(item_v.get("host") or "") == clean_host and int(item_v.get("port") or 0) == final_port:
                existing_id = pid_k
                break
        if not existing_id:
            for pid_k, item_v in reg.items():
                if str(item_v.get("host") or "") == clean_host:
                    existing_id = pid_k
                    break
        if not existing_id:
            base = props.get("model") or clean_host or serial
            suffix = clean_host.split(".")[-1] if clean_host else serial[-6:]
            existing_id = sanitize_phone_id(f"{base}_{suffix}")

    now = time.time()
    prev_entry = reg.get(existing_id) or {}
    label = alias.strip() or str(prev_entry.get("label") or props.get("model") or clean_host or serial)
    entry = {
        "id": existing_id,
        "target": f"phone:{existing_id}",
        "label": label,
        "host": clean_host,
        "port": final_port,
        "serial": serial,
        "model": props.get("model") or str(prev_entry.get("model") or ""),
        "android_version": props.get("android_version") or str(prev_entry.get("android_version") or ""),
        "screen_width": int(props.get("screen_width") or prev_entry.get("screen_width") or 0),
        "screen_height": int(props.get("screen_height") or prev_entry.get("screen_height") or 0),
        "created_at": prev_entry.get("created_at") or now,
        "last_connected_at": now,
    }
    reg[existing_id] = entry
    _save_registry(root, reg)

    with _SESSIONS_LOCK:
        _SCRCPY_FAILURES.pop(serial, None)

    return {
        "ok": True,
        "phone": entry,
        "target": entry["target"],
        "serial": serial,
        "note": tcpip_note,
        "output": out,
    }


def _find_phone_entry(root: Path, phone_id_or_target: str) -> dict[str, Any]:
    raw = str(phone_id_or_target or "").strip()
    pid = sanitize_phone_id(raw.split(":", 1)[1] if raw.lower().startswith("phone:") else raw)
    reg = _load_registry(root)
    if pid in reg:
        return reg[pid]
    payload = list_phones_payload(root, include_tailscale=False)
    for item in payload.get("phones") or []:
        if item["id"] == pid:
            return item
    raise ValueError(f"Unknown phone target: {phone_id_or_target}")


def resolve_phone_target_serial(root: Path, target: str) -> tuple[str, str, dict[str, Any]]:
    adb_bin = _find_adb()
    if not adb_bin:
        raise RuntimeError("服务器未安装 adb")
    t = normalize_phone_target(target)
    entry = _find_phone_entry(root, t)
    serial = str(entry.get("serial") or f"{entry['host']}:{entry['port']}")
    rc, out = _run_adb(adb_bin, ["-s", serial, "get-state"], timeout=3.0)
    if rc != 0 or out.strip() != "device":
        _run_adb(adb_bin, ["connect", serial], timeout=5.0)
        rc, out = _run_adb(adb_bin, ["-s", serial, "get-state"], timeout=3.0)
    if rc != 0 or out.strip() != "device":
        raise RuntimeError(f"手机 {entry.get('label') or serial} 未在线（请检查 Tailscale 在线状态与无线调试）")
    return adb_bin, serial, entry


def _stop_session(serial: str) -> None:
    with _SESSIONS_LOCK:
        sess = _SESSIONS.pop(serial, None)
        _SCRCPY_FAILURES.pop(serial, None)
    if sess is not None:
        sess.stop()


def close_all_sessions() -> None:
    with _SESSIONS_LOCK:
        items = list(_SESSIONS.values())
        _SESSIONS.clear()
        _SCRCPY_FAILURES.clear()
    for sess in items:
        try:
            sess.stop()
        except Exception:
            pass


def phone_action(root: Path, phone_id: str, action: str, **kwargs: Any) -> dict[str, Any]:
    adb_bin = _find_adb()
    if not adb_bin:
        raise RuntimeError("服务器未安装 adb")
    pid = sanitize_phone_id(phone_id)
    entry = _find_phone_entry(root, pid)
    serial = str(entry.get("serial") or f"{entry['host']}:{entry['port']}")
    act = str(action or "").strip().lower()

    if act == "reconnect":
        return connect_remote_phone(
            root,
            host=entry.get("host") or "",
            port=entry.get("port") or 5555,
            serial_override=serial if ":" not in serial else "",
            alias=str(entry.get("label") or pid),
            switch_tcpip=bool(kwargs.get("switch_tcpip")),
        )

    if act == "tcpip":
        _stop_session(serial)
        return connect_remote_phone(
            root,
            host=entry["host"],
            port=entry["port"],
            alias=str(entry.get("label") or pid),
            switch_tcpip=True,
        )

    if act == "reset_stream":
        _stop_session(serial)
        sess = _ensure_scrcpy_session(adb_bin, serial, force=True)
        return {
            "ok": bool(sess and sess.video_ready),
            "target": f"phone:{pid}",
            "serial": serial,
            "stream_backend": "scrcpy" if (sess and sess.video_ready) else "adb",
            "error": sess.last_error if (sess and not sess.video_ready) else "",
        }

    if act in ("screen_off", "screen_on"):
        want_on = (act == "screen_on")
        with _SESSIONS_LOCK:
            sess = _SESSIONS.get(serial)
        if sess and sess.is_control_ready():
            ok = sess.send_control(serialize_set_display_power(want_on))
            if ok:
                return {"ok": True, "target": f"phone:{pid}", "action": act, "transport": "scrcpy"}
        kc = "224" if want_on else "26"
        rc, out = _run_adb(adb_bin, ["-s", serial, "shell", "input", "keyevent", kc], timeout=5.0)
        return {"ok": rc == 0, "target": f"phone:{pid}", "action": act, "transport": "adb", "output": out}

    if act in ("rotate", "expand_notifications", "collapse_panels"):
        msg_bytes = {
            "rotate": serialize_rotate_device(),
            "expand_notifications": serialize_expand_notification_panel(),
            "collapse_panels": serialize_collapse_panels(),
        }[act]
        sess = _ensure_scrcpy_session(adb_bin, serial)
        if sess and sess.is_control_ready() and sess.send_control(msg_bytes):
            return {"ok": True, "target": f"phone:{pid}", "action": act, "transport": "scrcpy"}
        if act == "expand_notifications":
            rc, out = _run_adb(adb_bin, ["-s", serial, "shell", "cmd", "statusbar", "expand-notifications"], timeout=5.0)
            return {"ok": rc == 0, "target": f"phone:{pid}", "action": act, "transport": "adb", "output": out}
        if act == "collapse_panels":
            rc, out = _run_adb(adb_bin, ["-s", serial, "shell", "cmd", "statusbar", "collapse"], timeout=5.0)
            return {"ok": rc == 0, "target": f"phone:{pid}", "action": act, "transport": "adb", "output": out}
        return {"ok": False, "target": f"phone:{pid}", "action": act, "error": "需要活动 scrcpy 控制连接"}

    if act == "disconnect":
        _stop_session(serial)
        rc, out = _run_adb(adb_bin, ["disconnect", serial], timeout=6.0)
        return {"ok": rc == 0, "target": f"phone:{pid}", "action": "disconnect", "serial": serial, "output": out}

    if act == "remove":
        _stop_session(serial)
        _run_adb(adb_bin, ["disconnect", serial], timeout=5.0)
        reg = _load_registry(root)
        reg.pop(pid, None)
        _save_registry(root, reg)
        return {"ok": True, "target": f"phone:{pid}", "action": "remove", "serial": serial}

    if act == "install_tailscale":
        return install_tailscale_on_phone(
            root,
            target_or_serial=f"phone:{pid}",
            force_reinstall=bool(kwargs.get("force_reinstall")),
            launch=True,
        )

    if act == "enable_wireless":
        _stop_session(serial)
        wlan_ip = _probe_usb_wlan_ip(adb_bin, serial) if ":" not in serial else str(entry.get("host") or "")
        return connect_remote_phone(
            root,
            host=wlan_ip,
            port=entry.get("port") or 5555,
            serial_override=serial if ":" not in serial else "",
            alias=str(entry.get("label") or pid),
            switch_tcpip=True,
        )

    raise ValueError(f"Unknown phone action: {action}")


def _ensure_tailscale_apk() -> Path:
    apk = _find_tailscale_apk()
    if apk is not None:
        return apk
    TAILSCALE_APK_DIR.mkdir(parents=True, exist_ok=True)
    tmp_path = TAILSCALE_APK_DIR / "tailscale-android-universal-1.106.7.apk.tmp"
    dst_path = TAILSCALE_APK_DIR / "tailscale-android-universal-1.106.7.apk"
    env = dict(_android_env())
    # Use local clash/mihomo proxy if present on 127.0.0.1:7890
    if not env.get("https_proxy") and not env.get("HTTPS_PROXY"):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(0.3)
        try:
            if s.connect_ex(("127.0.0.1", 7890)) == 0:
                env["https_proxy"] = "http://127.0.0.1:7890"
        finally:
            s.close()
    cp = subprocess.run(
        ["curl", "-fsSL", "-C", "-", "--max-time", "240", "-o", str(tmp_path), TAILSCALE_APK_URL],
        env=env,
        capture_output=True,
        text=True,
        timeout=250.0,
    )
    if cp.returncode != 0 or not tmp_path.is_file() or tmp_path.stat().st_size < 1_000_000:
        raise RuntimeError(f"下载 Tailscale Android APK 失败: {(cp.stderr or cp.stdout or '').strip()}")
    if tmp_path.read_bytes()[:4] != b"PK\x03\x04":
        tmp_path.unlink(missing_ok=True)
        raise RuntimeError("下载的 Tailscale APK 文件头损坏，请重试")
    tmp_path.replace(dst_path)
    try:
        if TAILSCALE_APK_LATEST.exists() or TAILSCALE_APK_LATEST.is_symlink():
            TAILSCALE_APK_LATEST.unlink()
        TAILSCALE_APK_LATEST.symlink_to(dst_path)
    except Exception:
        pass
    return dst_path


def install_tailscale_on_phone(
    root: Path,
    *,
    target_or_serial: str,
    force_reinstall: bool = False,
    launch: bool = True,
) -> dict[str, Any]:
    adb_bin = _find_adb()
    if not adb_bin:
        raise RuntimeError("服务器未安装 adb")
    raw = str(target_or_serial or "").strip()
    if raw.lower().startswith("phone:"):
        _, serial, _entry = resolve_phone_target_serial(root, raw)
        resolved_target = normalize_phone_target(raw)
    elif ":" in raw:
        h, _, p_str = raw.rpartition(":")
        clean_h = validate_host(h)
        clean_p = validate_port(p_str, field_name="port")
        serial = f"{clean_h}:{clean_p}"
        _run_adb(adb_bin, ["connect", serial], timeout=8.0)
        resolved_target = ""
    else:
        serial = _validate_usb_serial(raw)
        resolved_target = ""

    rc_st, out_st = _run_adb(adb_bin, ["-s", serial, "get-state"], timeout=4.0)
    if rc_st != 0 or out_st.strip() != "device":
        raise RuntimeError(f"手机 {serial} 未在线或未授权，请先允许调试后再自动安装 Tailscale")

    already = _probe_tailscale_installed(adb_bin, serial)
    installed_now = False
    install_output = ""
    if force_reinstall or not already:
        apk_path = _ensure_tailscale_apk()
        rc_in, out_in = _run_adb(adb_bin, ["-s", serial, "install", "-r", "-g", str(apk_path)], timeout=95.0)
        if rc_in != 0 or ("Success" not in out_in and "success" not in out_in.lower()):
            rc_in, out_in = _run_adb(adb_bin, ["-s", serial, "install", "-r", str(apk_path)], timeout=95.0)
        if rc_in != 0 or ("Success" not in out_in and "success" not in out_in.lower()):
            raise RuntimeError(f"adb install Tailscale 失败: {out_in}")
        installed_now = True
        install_output = out_in

    launched = False
    if launch:
        rc_l, _ = _run_adb(
            adb_bin,
            ["-s", serial, "shell", "monkey", "-p", TAILSCALE_ANDROID_PKG, "-c", "android.intent.category.LAUNCHER", "1"],
            timeout=6.0,
        )
        launched = rc_l == 0
        if not launched:
            rc_l2, _ = _run_adb(
                adb_bin,
                ["-s", serial, "shell", "am", "start", "-n", f"{TAILSCALE_ANDROID_PKG}/{TAILSCALE_ANDROID_PKG}.MainActivity"],
                timeout=6.0,
            )
            launched = rc_l2 == 0

    ts_acct = get_tailscale_account_info()
    acct_hint = ts_acct.get("login_name") or ts_acct.get("tailnet") or "与服务器相同的 Tailscale 账号"
    return {
        "ok": True,
        "serial": serial,
        "target": resolved_target,
        "already_installed": already,
        "installed_now": installed_now,
        "launched": launched,
        "output": install_output,
        "tailscale_account": ts_acct,
        "message": (
            f"已{'更新安装并' if installed_now else ''}打开手机端 Tailscale App，"
            f"请在手机屏幕（或网页实时画面）点击 Sign in 登录 {acct_hint}"
        ),
    }


# ---------------------------------------------------------------------------
# scrcpy-server Streaming Session
# ---------------------------------------------------------------------------

def _pick_free_local_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _connect_with_retry(port: int, *, timeout: float = 6.0, expect_dummy: bool = False) -> tuple[socket.socket, bytes]:
    deadline = time.monotonic() + timeout
    last_err: Exception | None = None
    while time.monotonic() < deadline:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.settimeout(max(0.5, min(2.0, deadline - time.monotonic())))
            sock.connect(("127.0.0.1", port))
            if expect_dummy:
                sock.settimeout(max(0.5, min(3.0, deadline - time.monotonic())))
                first = sock.recv(4096)
                if not first:
                    sock.close()
                    time.sleep(0.1)
                    continue
                return sock, first[1:]
            return sock, b""
        except Exception as exc:
            last_err = exc
            try:
                sock.close()
            except Exception:
                pass
            time.sleep(0.1)
    raise RuntimeError(f"scrcpy socket connect failed on port {port}: {last_err}")


class _ScrcpySession:
    def __init__(self, adb_bin: str, serial: str, server_path: str, version: str, ffmpeg_bin: str) -> None:
        self.adb_bin = adb_bin
        self.serial = serial
        self.server_path = server_path
        self.version = version
        self.ffmpeg_bin = ffmpeg_bin

        self.scid = secrets.randbelow(0x7FFFFFFF) or 1
        self.port = _pick_free_local_port()
        self.running = False
        self.video_ready = False
        self.last_error = ""

        self.server_proc: subprocess.Popen[bytes] | None = None
        self.ffmpeg_proc: subprocess.Popen[bytes] | None = None
        self.video_sock: socket.socket | None = None
        self.control_sock: socket.socket | None = None

        self._lock = threading.Lock()
        self._control_lock = threading.Lock()
        self._ffmpeg_lock = threading.Lock()
        self._ready_event = threading.Event()
        self._stop_event = threading.Event()

        self._latest_jpeg = b""
        self._latest_hash = ""
        self._frame_seq = 0
        self.frame_width = 0
        self.frame_height = 0
        self.device_width = 0
        self.device_height = 0
        self.fps = 0.0
        self._last_frame_ts = 0.0
        self.last_access_ts = time.monotonic()

        self._parser = ScrcpyPacketParser(version=self.version)
        self._last_config_packet = b""
        self._threads: list[threading.Thread] = []

    def is_alive(self) -> bool:
        if self._stop_event.is_set() or not self.running:
            return False
        if self.server_proc and self.server_proc.poll() is not None:
            return False
        if self.video_sock is None:
            return False
        return True

    def is_control_ready(self) -> bool:
        return self.is_alive() and self.control_sock is not None

    def status_snapshot(self) -> dict[str, Any]:
        return {
            "running": self.is_alive(),
            "video_ready": self.video_ready and bool(self._latest_jpeg),
            "control_ready": self.is_control_ready(),
            "device_width": self.device_width,
            "device_height": self.device_height,
            "frame_width": self.frame_width,
            "frame_height": self.frame_height,
            "fps": round(self.fps, 1),
            "error": self.last_error,
        }

    def start(self, *, wait_first_frame_sec: float = 6.0) -> None:
        env = _android_env()
        rc_sz, out_sz = _run_adb(self.adb_bin, ["-s", self.serial, "shell", "wm", "size"], timeout=4.0)
        if rc_sz == 0 and out_sz:
            m = re.findall(r"(\d+)\s*x\s*(\d+)", out_sz)
            if m:
                self.device_width = int(m[-1][0])
                self.device_height = int(m[-1][1])

        rc_p, out_p = _run_adb(
            self.adb_bin,
            ["-s", self.serial, "push", self.server_path, SCRCPY_SERVER_REMOTE_PATH],
            timeout=25.0,
        )
        if rc_p != 0:
            raise RuntimeError(f"adb push scrcpy-server failed: {out_p}")

        sock_name = f"scrcpy_{self.scid:08x}"
        rc_f, out_f = _run_adb(
            self.adb_bin,
            ["-s", self.serial, "forward", f"tcp:{self.port}", f"localabstract:{sock_name}"],
            timeout=5.0,
        )
        if rc_f != 0:
            raise RuntimeError(f"adb forward failed: {out_f}")

        stream_meta_arg = (
            "send_stream_meta=true"
            if parse_version_tuple(self.version)[0] >= 4
            else "send_codec_meta=true"
        )
        server_args = [
            f"CLASSPATH={SCRCPY_SERVER_REMOTE_PATH}",
            "app_process",
            "/",
            "com.genymobile.scrcpy.Server",
            self.version,
            f"scid={self.scid:08x}",
            "log_level=error",
            "max_size=1024",
            "max_fps=30",
            "video_bit_rate=4000000",
            "tunnel_forward=true",
            "control=true",
            "audio=false",
            "video=true",
            "cleanup=true",
            "power_off_on_close=false",
            "clipboard_autosync=false",
            "downsize_on_error=false",
            "send_device_meta=true",
            "send_frame_meta=true",
            "send_dummy_byte=true",
            stream_meta_arg,
            "video_codec=h264",
        ]
        self.server_proc = subprocess.Popen(
            [self.adb_bin, "-s", self.serial, "shell", *server_args],
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        self.running = True

        try:
            vsock, initial = _connect_with_retry(self.port, timeout=7.0, expect_dummy=True)
            self.video_sock = vsock
            csock, _ = _connect_with_retry(self.port, timeout=5.0, expect_dummy=False)
            self.control_sock = csock

            meta_buf = bytearray(initial)
            vsock.settimeout(8.0)
            while len(meta_buf) < self._parser.meta_size:
                chunk = vsock.recv(4096)
                if not chunk:
                    raise EOFError("scrcpy server closed before sending device metadata")
                meta_buf.extend(chunk)
            events = self._parser.feed(bytes(meta_buf))
            for ev in events:
                if ev["kind"] == "meta":
                    self.frame_width = int(ev.get("width") or 0)
                    self.frame_height = int(ev.get("height") or 0)
                    self._orient_device_size(self.frame_width, self.frame_height)

            self._spawn_ffmpeg()
            for ev in events:
                if ev["kind"] == "config":
                    self._last_config_packet = ev["data"]
                    self._write_ffmpeg(ev["data"])
                elif ev["kind"] == "media":
                    self._write_ffmpeg(ev["data"])
                    self._write_ffmpeg(ACCESS_UNIT_DELIMITER)

            t_vid = threading.Thread(target=self._video_loop, name=f"scrcpy-vid-{self.serial}", daemon=True)
            t_vid.start()
            self._threads.append(t_vid)

            if self._ready_event.wait(timeout=wait_first_frame_sec):
                self.video_ready = True
            else:
                stderr_hint = self._read_server_stderr()
                raise RuntimeError(stderr_hint or "等待手机首帧画面超时（请确认屏幕未锁定/硬件编码器可用）")
        except Exception as exc:
            self.last_error = str(exc)
            self.stop()
            raise

    def _orient_device_size(self, fw: int, fh: int) -> None:
        if fw <= 0 or fh <= 0:
            return
        if self.device_width <= 0 or self.device_height <= 0:
            self.device_width, self.device_height = fw, fh
            return
        frame_land = fw > fh
        dev_land = self.device_width > self.device_height
        if frame_land != dev_land:
            self.device_width, self.device_height = self.device_height, self.device_width

    def _read_server_stderr(self) -> str:
        if not self.server_proc or not self.server_proc.stderr:
            return ""
        if self.server_proc.poll() is None:
            return ""
        try:
            err = self.server_proc.stderr.read(2048).decode("utf-8", errors="replace").strip()
            return err.splitlines()[-1] if err else ""
        except Exception:
            return ""

    def _spawn_ffmpeg(self) -> None:
        with self._ffmpeg_lock:
            self._close_ffmpeg_locked()
            proc = subprocess.Popen(
                [
                    self.ffmpeg_bin,
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-nostats",
                    "-probesize",
                    "1024",
                    "-flags",
                    "low_delay",
                    "-f",
                    "h264",
                    "-i",
                    "pipe:0",
                    "-threads",
                    "1",
                    "-f",
                    "image2pipe",
                    "-vcodec",
                    "mjpeg",
                    "-q:v",
                    "5",
                    "-flush_packets",
                    "1",
                    "pipe:1",
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            self.ffmpeg_proc = proc
            t_out = threading.Thread(
                target=self._ffmpeg_stdout_loop,
                args=(proc,),
                name=f"scrcpy-jpg-{self.serial}",
                daemon=True,
            )
            t_out.start()
            self._threads.append(t_out)

    def _close_ffmpeg_locked(self) -> None:
        proc = self.ffmpeg_proc
        self.ffmpeg_proc = None
        if proc is None:
            return
        try:
            if proc.stdin and not proc.stdin.closed:
                proc.stdin.close()
        except Exception:
            pass
        try:
            proc.terminate()
            proc.wait(timeout=1.0)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    def _write_ffmpeg(self, data: bytes) -> None:
        if not data:
            return
        with self._ffmpeg_lock:
            proc = self.ffmpeg_proc
            if proc is None or proc.stdin is None or proc.poll() is not None:
                return
            try:
                proc.stdin.write(data)
                proc.stdin.flush()
            except Exception:
                pass

    def _restart_ffmpeg_with_config(self) -> None:
        self._spawn_ffmpeg()
        if self._last_config_packet:
            self._write_ffmpeg(self._last_config_packet)

    def _video_loop(self) -> None:
        vsock = self.video_sock
        if vsock is None:
            return
        vsock.settimeout(2.0)
        try:
            while not self._stop_event.is_set():
                try:
                    chunk = vsock.recv(65536)
                except socket.timeout:
                    if self.server_proc and self.server_proc.poll() is not None:
                        break
                    continue
                if not chunk:
                    break
                for ev in self._parser.feed(chunk):
                    kind = ev["kind"]
                    if kind == "session":
                        w = int(ev.get("width") or 0)
                        h = int(ev.get("height") or 0)
                        if w > 0 and h > 0 and (w != self.frame_width or h != self.frame_height):
                            self.frame_width, self.frame_height = w, h
                            self._orient_device_size(w, h)
                            self._restart_ffmpeg_with_config()
                    elif kind == "config":
                        self._last_config_packet = ev["data"]
                        self._write_ffmpeg(ev["data"])
                    elif kind == "media":
                        self._write_ffmpeg(ev["data"])
                        self._write_ffmpeg(ACCESS_UNIT_DELIMITER)
        except Exception as exc:
            if not self._stop_event.is_set():
                self.last_error = str(exc)
        finally:
            self.running = False

    def _ffmpeg_stdout_loop(self, proc: subprocess.Popen[bytes]) -> None:
        extractor = JpegFrameExtractor()
        stdout = proc.stdout
        if stdout is None:
            return
        read1 = getattr(stdout, "read1", stdout.read)
        try:
            while not self._stop_event.is_set() and self.ffmpeg_proc is proc:
                chunk = read1(65536)
                if not chunk:
                    break
                frames = extractor.feed(chunk)
                if not frames:
                    continue
                latest = frames[-1]
                digest = hashlib.sha1(latest).hexdigest()[:16]
                now = time.monotonic()
                with self._lock:
                    self._latest_jpeg = latest
                    self._latest_hash = digest
                    self._frame_seq += len(frames)
                    if self._last_frame_ts > 0:
                        dt = max(0.005, now - self._last_frame_ts)
                        inst_fps = min(120.0, 1.0 / dt)
                        self.fps = inst_fps if self.fps <= 0 else (self.fps * 0.7 + inst_fps * 0.3)
                    self._last_frame_ts = now
                self.video_ready = True
                self._ready_event.set()
        except Exception:
            pass

    def snapshot(self, *, prev_hash: str = "") -> dict[str, Any]:
        self.last_access_ts = time.monotonic()
        with self._lock:
            h = self._latest_hash
            jpg = self._latest_jpeg
            fw = self.frame_width
            fh = self.frame_height
            dw = self.device_width or fw
            dh = self.device_height or fh
            fps = round(self.fps, 1)
        if not jpg:
            raise RuntimeError(self.last_error or "scrcpy 暂无可用视频帧")
        if prev_hash and h == prev_hash:
            return {
                "unchanged": True,
                "raw_hash": h,
                "jpeg": b"",
                "width": fw,
                "height": fh,
                "device_width": dw,
                "device_height": dh,
                "fps": fps,
            }
        return {
            "unchanged": False,
            "raw_hash": h,
            "jpeg": jpg,
            "width": fw,
            "height": fh,
            "device_width": dw,
            "device_height": dh,
            "fps": fps,
        }

    def send_control(self, payload: bytes) -> bool:
        if not payload or not self.is_control_ready():
            return False
        self.last_access_ts = time.monotonic()
        with self._control_lock:
            sock = self.control_sock
            if sock is None:
                return False
            try:
                sock.sendall(payload)
                return True
            except Exception as exc:
                self.last_error = str(exc)
                return False

    def stop(self) -> None:
        self._stop_event.set()
        self.running = False
        for sock_attr in ("control_sock", "video_sock"):
            s = getattr(self, sock_attr, None)
            setattr(self, sock_attr, None)
            if s is not None:
                try:
                    s.close()
                except Exception:
                    pass
        with self._ffmpeg_lock:
            self._close_ffmpeg_locked()
        proc = self.server_proc
        self.server_proc = None
        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=1.5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        try:
            _run_adb(self.adb_bin, ["-s", self.serial, "forward", "--remove", f"tcp:{self.port}"], timeout=2.5)
        except Exception:
            pass
        try:
            _run_adb(self.adb_bin, ["-s", self.serial, "shell", f"pkill -f 'scid={self.scid:08x}'"], timeout=2.5)
        except Exception:
            pass


def _reaper_loop() -> None:
    while True:
        time.sleep(15.0)
        now = time.monotonic()
        stale: list[tuple[str, _ScrcpySession]] = []
        with _SESSIONS_LOCK:
            for serial, sess in list(_SESSIONS.items()):
                if not sess.is_alive() or (now - sess.last_access_ts) > SESSION_IDLE_TIMEOUT_SEC:
                    stale.append((serial, sess))
                    _SESSIONS.pop(serial, None)
        for _serial, sess in stale:
            try:
                sess.stop()
            except Exception:
                pass


def _ensure_reaper() -> None:
    global _REAPER_STARTED
    if _REAPER_STARTED:
        return
    _REAPER_STARTED = True
    t = threading.Thread(target=_reaper_loop, name="scrcpy-session-reaper", daemon=True)
    t.start()


def _ensure_scrcpy_session(adb_bin: str, serial: str, *, force: bool = False) -> _ScrcpySession | None:
    _ensure_reaper()
    server_path, version = _find_scrcpy_server()
    ffmpeg_bin = _find_ffmpeg()
    if not server_path or not ffmpeg_bin:
        return None

    with _SESSIONS_LOCK:
        existing = _SESSIONS.get(serial)
        if existing and existing.is_alive() and existing.video_ready:
            existing.last_access_ts = time.monotonic()
            return existing
        if existing:
            _SESSIONS.pop(serial, None)
            try:
                existing.stop()
            except Exception:
                pass
        if not force:
            fail = _SCRCPY_FAILURES.get(serial)
            if fail and (time.monotonic() - fail[0]) < SCRCPY_RETRY_COOLDOWN_SEC:
                return None

    sess = _ScrcpySession(adb_bin, serial, server_path, version, ffmpeg_bin)
    try:
        sess.start(wait_first_frame_sec=6.0)
    except Exception as exc:
        with _SESSIONS_LOCK:
            _SCRCPY_FAILURES[serial] = (time.monotonic(), str(exc))
        return None

    with _SESSIONS_LOCK:
        old = _SESSIONS.get(serial)
        if old and old is not sess:
            old.stop()
        _SESSIONS[serial] = sess
        _SCRCPY_FAILURES.pop(serial, None)
    return sess


# ---------------------------------------------------------------------------
# Unified Frame Capture & Input Dispatch (called by pools_helper)
# ---------------------------------------------------------------------------

def _grab_phone_adb_jpeg(
    adb_bin: str,
    serial: str,
    target: str,
    *,
    quality: int = 68,
    scale: float = 1.0,
    prev_hash: str = "",
) -> dict[str, Any]:
    if Image is None:
        raise RuntimeError("Pillow 未安装，无法转换 adb screencap 图像")
    q = max(40, min(int(quality), 92))
    sc = max(0.5, min(float(scale or 1.0), 1.0))

    raw = subprocess.check_output(
        [adb_bin, "-s", serial, "exec-out", "screencap"],
        env=_android_env(),
        timeout=6.0,
    )
    if len(raw) >= 16:
        dw, dh = struct.unpack_from("<II", raw, 0)
        px_offset = 16 if len(raw) == 16 + dw * dh * 4 else (12 if len(raw) == 12 + dw * dh * 4 else 0)
        if dw > 0 and dh > 0 and px_offset > 0:
            img = Image.frombuffer("RGBA", (dw, dh), raw[px_offset:], "raw", "RGBA", 0, 1).convert("RGB")
        else:
            raw_png = subprocess.check_output([adb_bin, "-s", serial, "exec-out", "screencap", "-p"], env=_android_env(), timeout=6.0)
            img = Image.open(io.BytesIO(raw_png)).convert("RGB")
            dw, dh = img.size
    else:
        raw_png = subprocess.check_output([adb_bin, "-s", serial, "exec-out", "screencap", "-p"], env=_android_env(), timeout=6.0)
        img = Image.open(io.BytesIO(raw_png)).convert("RGB")
        dw, dh = img.size

    target_w = min(540, max(320, int(dw * sc)))
    if target_w < dw:
        target_h = max(1, int(round(dh * target_w / float(dw))))
        img = img.resize((target_w, target_h), Image.Resampling.BILINEAR)
    w, h = img.size

    small = img.resize((max(32, w // 4), max(32, h // 4)), Image.Resampling.BILINEAR).tobytes()
    state_hash = hashlib.sha1(small).hexdigest()[:16]
    if prev_hash and state_hash == prev_hash:
        return {
            "unchanged": True,
            "raw_hash": state_hash,
            "jpeg": b"",
            "width": w,
            "height": h,
            "device_width": dw,
            "device_height": dh,
            "target": target,
            "serial": serial,
            "stream_backend": "adb",
            "fps": 0.0,
        }

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=q)
    return {
        "unchanged": False,
        "raw_hash": state_hash,
        "jpeg": buf.getvalue(),
        "width": w,
        "height": h,
        "device_width": dw,
        "device_height": dh,
        "target": target,
        "serial": serial,
        "stream_backend": "adb",
        "fps": 0.0,
    }


def capture_phone_frame(
    root: Path,
    target: str,
    *,
    quality: int = 68,
    scale: float = 1.0,
    prev_hash: str = "",
) -> dict[str, Any]:
    t = normalize_phone_target(target)
    adb_bin, serial, _entry = resolve_phone_target_serial(root, t)

    sess = _ensure_scrcpy_session(adb_bin, serial)
    if sess is not None and sess.is_alive() and sess.video_ready:
        try:
            snap = sess.snapshot(prev_hash=prev_hash)
            snap["target"] = t
            snap["serial"] = serial
            snap["stream_backend"] = "scrcpy"
            return snap
        except Exception:
            pass

    frame = _grab_phone_adb_jpeg(adb_bin, serial, t, quality=quality, scale=scale, prev_hash=prev_hash)
    with _SESSIONS_LOCK:
        fail = _SCRCPY_FAILURES.get(serial)
    if fail:
        frame["scrcpy_error"] = fail[1]
    return frame


def dispatch_phone_input(root: Path, target: str, event: dict[str, Any]) -> dict[str, Any]:
    global _CLIPBOARD_SEQ
    t = normalize_phone_target(target)
    adb_bin, serial, _entry = resolve_phone_target_serial(root, t)
    ev_type = str(event.get("type") or "").strip().lower()
    if not ev_type:
        raise ValueError("Missing event type")

    with _SESSIONS_LOCK:
        sess = _SESSIONS.get(serial)
    has_ctrl = bool(sess and sess.is_control_ready())

    sw = max(1.0, float(event.get("stream_width") or (sess.frame_width if sess and sess.frame_width > 0 else 540)))
    sh = max(1.0, float(event.get("stream_height") or (sess.frame_height if sess and sess.frame_height > 0 else 960)))
    dw = max(1.0, float(event.get("device_width") or (sess.device_width if sess and sess.device_width > 0 else sw)))
    dh = max(1.0, float(event.get("device_height") or (sess.device_height if sess and sess.device_height > 0 else sh)))

    ctrl_w = int(round(sess.frame_width if (has_ctrl and sess and sess.frame_width > 0) else dw))
    ctrl_h = int(round(sess.frame_height if (has_ctrl and sess and sess.frame_height > 0) else dh))

    def _scale_to(vx: Any, vy: Any, max_w: int, max_h: int) -> tuple[int, int]:
        rx = max(0, min(int(round(float(vx or 0) * max_w / sw)), max(0, max_w - 1)))
        ry = max(0, min(int(round(float(vy or 0) * max_h / sh)), max(0, max_h - 1)))
        return rx, ry

    def _scale_dev(vx: Any, vy: Any) -> tuple[int, int]:
        return _scale_to(vx, vy, int(dw), int(dh))

    def _scale_ctrl(vx: Any, vy: Any) -> tuple[int, int]:
        return _scale_to(vx, vy, ctrl_w, ctrl_h)

    if has_ctrl and sess is not None:
        if ev_type in ("mousedown", "mousemove", "mouseup"):
            cx, cy = _scale_ctrl(event.get("x"), event.get("y"))
            act_map = {"mousedown": ACTION_DOWN, "mousemove": ACTION_MOVE, "mouseup": ACTION_UP}
            press = 0.0 if ev_type == "mouseup" else 1.0
            btns = 0 if ev_type == "mouseup" else 1
            ok = sess.send_control(
                serialize_inject_touch(act_map[ev_type], 1, cx, cy, ctrl_w, ctrl_h, pressure=press, action_button=btns, buttons=btns)
            )
            return {"ok": ok, "target": t, "action": ev_type, "x": cx, "y": cy, "transport": "scrcpy"}

        if ev_type in ("click", "dblclick"):
            cx, cy = _scale_ctrl(event.get("x"), event.get("y"))
            down = serialize_inject_touch(ACTION_DOWN, 1, cx, cy, ctrl_w, ctrl_h, pressure=1.0, action_button=1, buttons=1)
            up = serialize_inject_touch(ACTION_UP, 1, cx, cy, ctrl_w, ctrl_h, pressure=0.0, action_button=1, buttons=0)
            ok = sess.send_control(down) and sess.send_control(up)
            if ok and ev_type == "dblclick":
                time.sleep(0.05)
                ok = sess.send_control(down) and sess.send_control(up)
            return {"ok": ok, "target": t, "action": ev_type, "x": cx, "y": cy, "transport": "scrcpy"}

        if ev_type in ("drag", "swipe"):
            sx, sy = _scale_ctrl(event.get("x1"), event.get("y1"))
            ex, ey = _scale_ctrl(event.get("x2"), event.get("y2"))
            dur_ms = max(80, min(int(event.get("duration_ms") or 220), 1500))
            steps = max(4, min(14, dur_ms // 20))
            ok = sess.send_control(serialize_inject_touch(ACTION_DOWN, 1, sx, sy, ctrl_w, ctrl_h, 1.0, 1, 1))
            if ok:
                for i in range(1, steps):
                    frac = i / float(steps)
                    ix = int(round(sx + (ex - sx) * frac))
                    iy = int(round(sy + (ey - sy) * frac))
                    time.sleep(dur_ms / 1000.0 / steps)
                    sess.send_control(serialize_inject_touch(ACTION_MOVE, 1, ix, iy, ctrl_w, ctrl_h, 1.0, 0, 1))
                ok = sess.send_control(serialize_inject_touch(ACTION_UP, 1, ex, ey, ctrl_w, ctrl_h, 0.0, 1, 0))
            return {"ok": ok, "target": t, "action": "swipe", "transport": "scrcpy"}

        if ev_type == "wheel":
            cx, cy = _scale_ctrl(event.get("x") if event.get("x") is not None else sw / 2, event.get("y") if event.get("y") is not None else sh / 2)
            dy_delta = float(event.get("delta_y") or 0.0)
            v_scroll = -2.0 if dy_delta > 0 else (2.0 if dy_delta < 0 else 0.0)
            ok = sess.send_control(serialize_inject_scroll(cx, cy, ctrl_w, ctrl_h, 0.0, v_scroll))
            return {"ok": ok, "target": t, "action": "scroll", "transport": "scrcpy"}

        if ev_type == "key":
            kname = str(event.get("key") or "")
            if kname == "Rotate":
                ok = sess.send_control(serialize_rotate_device())
                return {"ok": ok, "target": t, "action": "rotate", "transport": "scrcpy"}
            if kname == "Notifications":
                ok = sess.send_control(serialize_expand_notification_panel())
                return {"ok": ok, "target": t, "action": "notifications", "transport": "scrcpy"}
            if kname == "CollapsePanels":
                ok = sess.send_control(serialize_collapse_panels())
                return {"ok": ok, "target": t, "action": "collapse_panels", "transport": "scrcpy"}
            if kname in ("ScreenOff", "ScreenOn"):
                ok = sess.send_control(serialize_set_display_power(kname == "ScreenOn"))
                return {"ok": ok, "target": t, "action": kname.lower(), "transport": "scrcpy"}

            kc = BROWSER_KEY_TO_ANDROID_KEYCODE.get(kname)
            if kc is not None:
                ok = sess.send_control(serialize_inject_keycode(ACTION_DOWN, kc)) and sess.send_control(
                    serialize_inject_keycode(ACTION_UP, kc)
                )
                return {"ok": ok, "target": t, "action": "keyevent", "keycode": kc, "transport": "scrcpy"}
            if len(kname) == 1 and 32 <= ord(kname) <= 126:
                ok = sess.send_control(serialize_inject_text(kname))
                return {"ok": ok, "target": t, "action": "char", "transport": "scrcpy"}
            return {"ok": False, "target": t, "error": f"Unsupported phone key: {kname}"}

        if ev_type in ("type", "paste_text"):
            txt = str(event.get("text") or "")
            if not txt:
                return {"ok": True, "target": t, "action": "noop"}
            is_ascii_short = all(32 <= ord(ch) <= 126 for ch in txt) and len(txt.encode("utf-8")) <= INJECT_TEXT_MAX_BYTES
            if is_ascii_short and ev_type == "type":
                ok = sess.send_control(serialize_inject_text(txt))
                return {"ok": ok, "target": t, "action": "text", "transport": "scrcpy"}
            _CLIPBOARD_SEQ += 1
            ok = sess.send_control(serialize_set_clipboard(_CLIPBOARD_SEQ, txt, paste=True))
            return {"ok": ok, "target": t, "action": "clipboard_paste", "transport": "scrcpy"}

    # Fallback: ADB shell input commands
    if ev_type in ("click", "dblclick"):
        dx, dy = _scale_dev(event.get("x"), event.get("y"))
        rc, out = _run_adb(adb_bin, ["-s", serial, "shell", "input", "tap", str(dx), str(dy)], timeout=6.0)
        return {"ok": rc == 0, "target": t, "action": "tap", "x": dx, "y": dy, "transport": "adb", "output": out}

    if ev_type in ("drag", "swipe"):
        x1, y1 = _scale_dev(event.get("x1"), event.get("y1"))
        x2, y2 = _scale_dev(event.get("x2"), event.get("y2"))
        dur = max(80, min(int(event.get("duration_ms") or 240), 1500))
        rc, out = _run_adb(adb_bin, ["-s", serial, "shell", "input", "swipe", str(x1), str(y1), str(x2), str(y2), str(dur)], timeout=6.0)
        return {"ok": rc == 0, "target": t, "action": "swipe", "transport": "adb", "output": out}

    if ev_type == "wheel":
        dy_delta = float(event.get("delta_y") or 0.0)
        cx = int(dw / 2)
        y_start = int(dh * 0.65) if dy_delta > 0 else int(dh * 0.35)
        y_end = int(dh * 0.35) if dy_delta > 0 else int(dh * 0.65)
        rc, out = _run_adb(adb_bin, ["-s", serial, "shell", "input", "swipe", str(cx), str(y_start), str(cx), str(y_end), "220"], timeout=6.0)
        return {"ok": rc == 0, "target": t, "action": "scroll", "transport": "adb", "output": out}

    if ev_type == "key":
        kname = str(event.get("key") or "")
        kc = BROWSER_KEY_TO_ANDROID_KEYCODE.get(kname)
        if kc is None:
            return {"ok": False, "target": t, "error": f"Unsupported Android key: {kname}"}
        rc, out = _run_adb(adb_bin, ["-s", serial, "shell", "input", "keyevent", str(kc)], timeout=6.0)
        return {"ok": rc == 0, "target": t, "action": "keyevent", "keycode": kc, "transport": "adb", "output": out}

    if ev_type in ("type", "paste_text"):
        txt = str(event.get("text") or "")
        if not txt:
            return {"ok": True, "target": t, "action": "noop"}
        if any(ord(ch) > 127 for ch in txt):
            return {"ok": False, "target": t, "action": "text", "error": "ADB 文本回退仅支持 ASCII；中文输入需活动 scrcpy 视频流"}
        quoted = shlex.quote(txt.replace(" ", "%s"))
        rc, out = _run_adb(adb_bin, ["-s", serial, "shell", f"input text {quoted}"], timeout=12.0)
        return {"ok": rc == 0, "target": t, "action": "text", "transport": "adb", "output": out}

    return {"ok": True, "target": t, "action": "ignored"}
