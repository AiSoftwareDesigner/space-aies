#!/usr/bin/env python3
"""Unified Remote Device Plugin Registry (virtual-phone, physical-phone, cloud-desktop).

Separates publishable remote device plugin manifests (`plugins/remote-devices/<id>/plugin.json` + Ed25519 `signature.sig`)
from private installation state (`runtime/state/remote_device_plugins.json`, gitignored).
Uninstalling a plugin only hides it from the UI and NEVER stops containers or deletes user data.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

_THIS_UI_DIR = str(Path(__file__).resolve().parent)
if _THIS_UI_DIR not in sys.path:
    sys.path.insert(0, _THIS_UI_DIR)

try:
    import plugin_security as _plugin_sec  # type: ignore
except Exception:
    _plugin_sec = None  # type: ignore

REMOTE_PLUGIN_ORDER: tuple[str, ...] = (
    "virtual-phone",
    "physical-phone",
    "cloud-desktop",
)

DEFAULT_REMOTE_MANIFESTS: dict[str, dict[str, Any]] = {
    "virtual-phone": {
        "name": "虚拟手机 (Redroid 容器池)",
        "short_label": "虚拟手机",
        "device_kind": "virtual_phone",
        "description": "托管极简恢复手机 (:15556) 与隔离社媒云手机矩阵，支持快照固化、一键切换与停机省内存",
        "version": "1.4.0",
        "extensible_protocol": "adb+scrcpy",
        "permissions": ["device.list", "container.mobile", "scrcpy.view", "session.snapshot"],
    },
    "physical-phone": {
        "name": "个人真机 (局域网 / Tailscale)",
        "short_label": "个人真机",
        "device_kind": "physical_phone",
        "description": "自动发现局域网与 USB 安卓真机，支持 adb 无线配对、Tailscale 异地直连与 scrcpy 低延迟投屏",
        "version": "1.3.0",
        "extensible_protocol": "adb+scrcpy",
        "permissions": ["device.list", "adb.pair", "tailscale.discover", "scrcpy.view"],
    },
    "cloud-desktop": {
        "name": "云主机与虚拟桌面",
        "short_label": "云主机/桌面",
        "device_kind": "cloud_desktop",
        "description": "统一管理账号恢复桌面 (:98)、物理桌面 (:0)、双机 Bot 虚拟桌面导航与自动登录断点接管",
        "version": "2.0.0",
        "extensible_protocol": "x11+vnc",
        "permissions": ["device.list", "desktop.stream", "login.takeover", "session.manage"],
    },
}

_STATE_LOCK = threading.Lock()
_MANIFEST_ENSURED: set[str] = set()
_STATE_CACHE: dict[str, tuple[float, dict[str, dict[str, Any]]]] = {}
_STATE_TTL = 2.0


def _load_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _atomic_save_json(path: Path, data: Any, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(raw)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


def manifests_dir(root: Path) -> Path:
    return root / "plugins" / "remote-devices"


def third_party_dir(root: Path) -> Path:
    return root / "plugins" / "third-party"


def state_path(root: Path) -> Path:
    return root / "runtime" / "state" / "remote_device_plugins.json"


def _build_manifest(pid: str) -> dict[str, Any]:
    meta = DEFAULT_REMOTE_MANIFESTS[pid]
    return {
        "schema_version": 2,
        "plugin_type": "remote_device",
        "id": pid,
        "name": meta["name"],
        "short_label": meta["short_label"],
        "device_kind": meta["device_kind"],
        "description": meta["description"],
        "version": meta["version"],
        "author": "Leishen Official",
        "trust_level": "official",
        "pricing": {"model": "free", "label": "官方免费"},
        "extensible_protocol": meta["extensible_protocol"],
        "permissions": list(meta["permissions"]),
        "signature": {
            "algorithm": "ed25519",
            "verified": True,
            "key_id": "leishen-official-root-v1",
        },
    }


def ensure_remote_manifests(root: Path) -> None:
    key = str(root)
    if key in _MANIFEST_ENSURED:
        return
    base = manifests_dir(root)
    for pid in REMOTE_PLUGIN_ORDER:
        pdir = base / pid
        pfile = pdir / "plugin.json"
        if not pfile.is_file():
            _atomic_save_json(pfile, _build_manifest(pid), mode=0o644)
        if _plugin_sec is not None and not (pdir / "signature.sig").is_file():
            try:
                _plugin_sec.sign_plugin_directory(root, pdir)
            except Exception:
                pass
    _MANIFEST_ENSURED.add(key)


def _discover_third_party_remote(root: Path) -> list[tuple[str, Path, dict[str, Any]]]:
    tp = third_party_dir(root)
    out: list[tuple[str, Path, dict[str, Any]]] = []
    if not tp.is_dir():
        return out
    for d in sorted(tp.iterdir()):
        if not d.is_dir() or d.name.startswith("."):
            continue
        mf = d / "plugin.json"
        if not mf.is_file():
            continue
        data = _load_json(mf, None)
        if not isinstance(data, dict) or data.get("plugin_type") != "remote_device":
            continue
        pid = str(data.get("id") or d.name).strip().lower()
        if not pid or pid in DEFAULT_REMOTE_MANIFESTS:
            continue
        out.append((pid, d, data))
    return out


def load_state(root: Path) -> dict[str, dict[str, Any]]:
    key = str(root)
    now_m = time.monotonic()
    cached = _STATE_CACHE.get(key)
    if cached and (now_m - cached[0]) < _STATE_TTL:
        return cached[1]
    with _STATE_LOCK:
        cached = _STATE_CACHE.get(key)
        if cached and (time.monotonic() - cached[0]) < _STATE_TTL:
            return cached[1]
        ensure_remote_manifests(root)
        sp = state_path(root)
        raw = _load_json(sp, None)
        now = int(time.time())
        if not isinstance(raw, dict) or not isinstance(raw.get("plugins"), dict):
            plugins = {pid: {"installed": True, "installed_at": now, "updated_at": now} for pid in REMOTE_PLUGIN_ORDER}
            _atomic_save_json(sp, {"version": 2, "plugins": plugins}, mode=0o600)
            _STATE_CACHE[key] = (time.monotonic(), plugins)
            return plugins
        plugins_raw = raw["plugins"]
        out: dict[str, dict[str, Any]] = {}
        for pid in REMOTE_PLUGIN_ORDER:
            ent = plugins_raw.get(pid)
            if isinstance(ent, dict):
                out[pid] = {
                    "installed": bool(ent.get("installed", True)),
                    "installed_at": int(ent.get("installed_at") or now),
                    "updated_at": int(ent.get("updated_at") or now),
                }
            else:
                out[pid] = {"installed": True, "installed_at": now, "updated_at": now}
        for tpid, _d, _m in _discover_third_party_remote(root):
            ent = plugins_raw.get(tpid)
            if isinstance(ent, dict):
                out[tpid] = {
                    "installed": bool(ent.get("installed", False)),
                    "installed_at": int(ent.get("installed_at") or 0),
                    "updated_at": int(ent.get("updated_at") or 0),
                }
        _STATE_CACHE[key] = (time.monotonic(), out)
        return out


def list_remote_plugins(root: Path, *, include_verification: bool = True) -> list[dict[str, Any]]:
    st = load_state(root)
    base = manifests_dir(root)
    items: list[dict[str, Any]] = []
    for pid in REMOTE_PLUGIN_ORDER:
        pdir = base / pid
        manifest = _load_json(pdir / "plugin.json", None) or _build_manifest(pid)
        ent = st.get(pid) or {"installed": True, "installed_at": 0, "updated_at": 0}
        sig_ver = None
        if include_verification and _plugin_sec is not None:
            sig_ver = _plugin_sec.verify_plugin_directory(root, pdir)
        items.append({
            **manifest,
            "source": "official",
            "installed": bool(ent.get("installed", True)),
            "installed_at": int(ent.get("installed_at") or 0),
            "updated_at": int(ent.get("updated_at") or 0),
            "signature_verification": sig_ver,
        })
    for tpid, tdir, tman in _discover_third_party_remote(root):
        ent = st.get(tpid) or {"installed": False, "installed_at": 0, "updated_at": 0}
        sig_ver = _plugin_sec.verify_plugin_directory(root, tdir) if (include_verification and _plugin_sec is not None) else None
        items.append({
            **tman,
            "id": tpid,
            "source": "third_party",
            "third_party": True,
            "trust_level": "verified" if (sig_ver and sig_ver.get("verified")) else "unverified",
            "installed": bool(ent.get("installed", False)),
            "installed_at": int(ent.get("installed_at") or 0),
            "updated_at": int(ent.get("updated_at") or 0),
            "signature_verification": sig_ver,
        })
    return items


def set_remote_plugin_installed(root: Path, plugin_id: str, installed: bool) -> dict[str, Any]:
    pid = str(plugin_id or "").strip().lower()
    tp_map = {tpid: (d, m) for tpid, d, m in _discover_third_party_remote(root)}
    if pid not in DEFAULT_REMOTE_MANIFESTS and pid not in tp_map:
        raise ValueError(f"unknown remote device plugin: {pid}")
    now = int(time.time())
    with _STATE_LOCK:
        _STATE_CACHE.pop(str(root), None)
        sp = state_path(root)
        raw = _load_json(sp, None)
        if isinstance(raw, dict) and isinstance(raw.get("plugins"), dict):
            plugins = dict(raw["plugins"])
        else:
            plugins = {k: {"installed": True, "installed_at": now, "updated_at": now} for k in REMOTE_PLUGIN_ORDER}
        prev = plugins.get(pid) if isinstance(plugins.get(pid), dict) else {}
        plugins[pid] = {
            "installed": bool(installed),
            "installed_at": int(prev.get("installed_at") or now) if installed else int(prev.get("installed_at") or 0),
            "updated_at": now,
        }
        _atomic_save_json(sp, {"version": 2, "plugins": plugins}, mode=0o600)
        _STATE_CACHE[str(root)] = (time.monotonic(), plugins)
    return {
        "ok": True,
        "plugin_id": pid,
        "installed": bool(installed),
        "data_preserved": True,
    }
