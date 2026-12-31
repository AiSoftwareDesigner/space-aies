#!/usr/bin/env python3
"""Isolated Multi-Account Social Mobile Pool powered by Redroid + OverlayFS + cgroup.freeze + Transparent Proxy."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

_THIS_UI_DIR = str(Path(__file__).resolve().parent)
if _THIS_UI_DIR not in sys.path:
    sys.path.insert(0, _THIS_UI_DIR)
_SHARED_BOTS_DIR = str(Path(__file__).resolve().parent.parent / "bots/shared")
if _SHARED_BOTS_DIR not in sys.path:
    sys.path.insert(0, _SHARED_BOTS_DIR)

import google_sso_vault as gsv  # noqa: E402

POOL_NAME = "social-mobile"
DEFAULT_SOCIAL_IMAGE = os.environ.get("AGUI_SOCIAL_IMAGE") or "redroid-lite-gms:13.0.0_64only"
DEFAULT_SOCIAL_MEM_LIMIT = os.environ.get("AGUI_SOCIAL_MEM_LIMIT") or "1536m"
DEFAULT_SOCIAL_MEM_LIMIT_MB = 1536
DEFAULT_MAX_HOT = int(os.environ.get("AGUI_SOCIAL_MAX_HOT") or 3)
DEFAULT_MAX_WARM = int(os.environ.get("AGUI_SOCIAL_MAX_WARM") or 12)
SOCIAL_ADB_PORT_START = 15601
SOCIAL_ADB_PORT_END = 15699
CONTAINER_PREFIX = "agui-social-"
SIDECAR_PREFIX = "agui-net-"
DEFAULT_TPROXY_BIN = Path("/data/android/bin/agui-tproxy")
DEFAULT_PROD_DATA_ROOT = Path("/data/android/social_mobile")
DEFAULT_PROD_BASE_DIR = Path("/data/android/social_base")

_SOCIAL_OP_LOCK = threading.RLock()

SOCIAL_PLATFORMS: dict[str, dict[str, Any]] = {
    "tiktok": {
        "id": "tiktok",
        "label": "TikTok",
        "package": "com.zhiliaoapp.musically",
        "login_url": "https://www.tiktok.com/login",
        "apk_candidates": [
            "/data/android/apk/tiktok_splits",
            "/data/android/apk/TikTok.xapk",
            "/data/android/apk/TikTok.apk",
            "/home/ubuntu/apks/TikTok.apk",
            "/home/ubuntu/apks/tiktok.apk",
        ],
    },
    "instagram": {
        "id": "instagram",
        "label": "Instagram",
        "package": "com.instagram.android",
        "login_url": "https://www.instagram.com/accounts/login/",
        "apk_candidates": [
            "/data/android/apk/instagram_splits",
            "/data/android/apk/Instagram.xapk",
            "/data/android/apk/Instagram.apk",
        ],
    },
    "facebook": {
        "id": "facebook",
        "label": "Facebook",
        "package": "com.facebook.katana",
        "login_url": "https://www.facebook.com/",
        "apk_candidates": [
            "/data/android/apk/facebook_splits",
            "/data/android/apk/Facebook.apk",
        ],
    },
    "x": {
        "id": "x",
        "label": "X (Twitter)",
        "package": "com.twitter.android",
        "login_url": "https://x.com/i/flow/login",
        "apk_candidates": [
            "/data/android/apk/x_splits",
            "/data/android/apk/X.xapk",
            "/data/android/apk/X.apk",
            "/data/android/apk/Twitter.apk",
        ],
    },
    "xiaohongshu": {
        "id": "xiaohongshu",
        "label": "小红书",
        "package": "com.xingin.xhs",
        "login_url": "https://www.xiaohongshu.com/",
        "apk_candidates": [
            "/data/android/apk/xhs_splits",
            "/data/android/apk/xiaohongshu.xapk",
            "/data/android/apk/Xiaohongshu.xapk",
            "/home/ubuntu/apks/xhs_splits",
        ],
    },
    "douyin": {
        "id": "douyin",
        "label": "抖音",
        "package": "com.ss.android.ugc.aweme",
        "login_url": "https://creator.douyin.com/",
        "apk_candidates": [
            "/data/android/apk/douyin.apk",
            "/home/ubuntu/apks/douyin.apk",
        ],
    },
    "youtube": {
        "id": "youtube",
        "label": "YouTube",
        "package": "com.google.android.youtube",
        "login_url": "https://accounts.google.com/",
        "apk_candidates": [
            "/data/android/apk/YouTube.apk",
            "/data/android/apk/youtube.apk",
        ],
    },
    "reddit": {
        "id": "reddit",
        "label": "Reddit",
        "package": "com.reddit.frontpage",
        "login_url": "https://www.reddit.com/login/",
        "apk_candidates": [
            "/data/android/apk/Reddit.apk",
            "/data/android/apk/reddit.apk",
        ],
    },
    "multi": {
        "id": "multi",
        "label": "通用手机 (Chrome/多App)",
        "package": "org.chromium.chrome",
        "login_url": "https://www.google.com/",
        "apk_candidates": [
            "/data/android/apk/x64_VanillaChromium.apk",
        ],
    },
}

DEVICE_TEMPLATES: dict[str, dict[str, str]] = {
    "samsung_s23u": {
        "id": "samsung_s23u",
        "label": "Samsung Galaxy S23 Ultra",
        "brand": "samsung",
        "manufacturer": "samsung",
        "model": "SM-S918B",
        "device": "dm3q",
    },
    "samsung_s21u": {
        "id": "samsung_s21u",
        "label": "Samsung Galaxy S21 Ultra",
        "brand": "samsung",
        "manufacturer": "samsung",
        "model": "SM-G998B",
        "device": "p3s",
    },
    "pixel_8_pro": {
        "id": "pixel_8_pro",
        "label": "Google Pixel 8 Pro",
        "brand": "google",
        "manufacturer": "Google",
        "model": "Pixel_8_Pro",
        "device": "husky",
    },
    "xiaomi_13_pro": {
        "id": "xiaomi_13_pro",
        "label": "Xiaomi 13 Pro",
        "brand": "Xiaomi",
        "manufacturer": "Xiaomi",
        "model": "2210132G",
        "device": "nuwa",
    },
    "oneplus_11": {
        "id": "oneplus_11",
        "label": "OnePlus 11 5G",
        "brand": "OnePlus",
        "manufacturer": "OnePlus",
        "model": "CPH2449",
        "device": "OP594DL1",
    },
}

_DEBLOAT_PACKAGES = (
    "com.android.camera2",
    "com.android.gallery3d",
    "com.android.music",
    "com.android.musicfx",
    "com.android.calendar",
    "com.android.deskclock",
    "com.android.quicksearchbox",
    "com.android.printspooler",
    "com.android.wallpaper.livepicker",
    "com.android.dreams.basic",
    "com.android.dreams.phototable",
    "com.android.traceur",
    "com.android.egg",
    "com.android.bluetooth",
    "com.android.nfc",
    "com.android.backupconfirm",
    "com.android.adservices.api",
    "com.android.ondevicepersonalization.services",
    "com.android.companiondevicemanager",
    "com.android.browser",
)


def _is_temp_root(root: Path) -> bool:
    try:
        return str(root.resolve()).startswith(str(Path(tempfile.gettempdir()).resolve()))
    except Exception:
        return str(root).startswith("/tmp")


def social_data_root(root: Path) -> Path:
    env_val = str(os.environ.get("SOCIAL_MOBILE_DATA_ROOT") or "").strip()
    if env_val:
        return Path(env_val)
    if _is_temp_root(root):
        return root / "runtime/social_mobile"
    return DEFAULT_PROD_DATA_ROOT


def golden_base_dir(root: Path) -> Path:
    env_val = str(os.environ.get("SOCIAL_MOBILE_BASE_DIR") or "").strip()
    if env_val:
        return Path(env_val)
    if _is_temp_root(root):
        return root / "runtime/social_mobile_base"
    return DEFAULT_PROD_BASE_DIR


def vault_root_dir(root: Path) -> Path:
    return root / "state/social_mobile_vault"


def pool_bot_dir(root: Path) -> Path:
    return root / "bots" / POOL_NAME


def pool_config_path(root: Path) -> Path:
    return pool_bot_dir(root) / "config.json"


def pool_status_path(root: Path) -> Path:
    return pool_bot_dir(root) / "state/accounts-status.json"


def pool_policy_path(root: Path) -> Path:
    return pool_bot_dir(root) / "policy.json"


def _load_json(path: Path, default: Any) -> Any:
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _atomic_save_json(path: Path, data: Any, mode: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        if mode is not None:
            os.chmod(tmp_name, mode)
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except Exception:
                pass


def _sanitize_slot_id(raw: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9_-]+", "_", str(raw or "").strip().lower()).strip("_-")
    if not s:
        s = f"social_{int(time.time())}"
    return s[:48]


def _container_name(slot_id: str) -> str:
    return f"{CONTAINER_PREFIX}{_sanitize_slot_id(slot_id)}"


def _sidecar_name(slot_id: str) -> str:
    return f"{SIDECAR_PREFIX}{_sanitize_slot_id(slot_id)}"


def _slot_dir(root: Path, slot_id: str) -> Path:
    return social_data_root(root) / "slots" / _sanitize_slot_id(slot_id)


def _slot_vault_dir(root: Path, slot_id: str) -> Path:
    return vault_root_dir(root) / _sanitize_slot_id(slot_id)


def _socks_dir(root: Path) -> Path:
    return social_data_root(root) / "socks"


def _adb_bin() -> str:
    for cand in (
        os.environ.get("ANDROID_SDK_ROOT") or "",
        os.environ.get("ANDROID_HOME") or "",
        "/data/android/home-Android/Sdk",
        str(Path.home() / "Android/Sdk"),
    ):
        if cand:
            p = Path(cand) / "platform-tools/adb"
            if p.is_file():
                return str(p)
    return shutil.which("adb") or ""


def _docker_bin() -> str:
    return shutil.which("docker") or ""


def _run_adb(adb_bin: str, args: list[str], timeout: float = 12.0) -> tuple[int, str]:
    if not adb_bin:
        return 127, "adb not found"
    env = dict(os.environ)
    adbkey = Path.home() / ".android/adbkey"
    if adbkey.is_file() and not env.get("ADB_VENDOR_KEYS"):
        env["ADB_VENDOR_KEYS"] = str(adbkey)
    try:
        cp = subprocess.run([adb_bin, *args], capture_output=True, text=True, env=env, timeout=timeout)
        out = ((cp.stdout or "") + "\n" + (cp.stderr or "")).strip()
        return cp.returncode, out
    except subprocess.TimeoutExpired:
        return 124, "adb timeout"
    except Exception as exc:
        return -1, str(exc)


def _tcp_listening(host: str, port: int, timeout: float = 0.4) -> bool:
    if int(port or 0) <= 0:
        return False
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def load_social_policy(root: Path) -> dict[str, Any]:
    raw = _load_json(pool_policy_path(root), {})
    if not isinstance(raw, dict):
        raw = {}
    return {
        "max_hot": max(1, min(int(raw.get("max_hot") or DEFAULT_MAX_HOT), 12)),
        "max_warm": max(1, min(int(raw.get("max_warm") or DEFAULT_MAX_WARM), 40)),
        "gpu_mode": str(raw.get("gpu_mode") or "host"),
        "width": int(raw.get("width") or 540),
        "height": int(raw.get("height") or 960),
        "dpi": int(raw.get("dpi") or 240),
        "fps": int(raw.get("fps") or 15),
        "mem_limit": str(raw.get("mem_limit") or DEFAULT_SOCIAL_MEM_LIMIT),
    }


def save_social_policy(root: Path, updates: dict[str, Any]) -> dict[str, Any]:
    cur = load_social_policy(root)
    for k in ("max_hot", "max_warm", "width", "height", "dpi", "fps"):
        if k in updates and updates[k] not in (None, ""):
            cur[k] = int(updates[k])
    if "gpu_mode" in updates and updates["gpu_mode"] in ("host", "guest", "auto"):
        cur["gpu_mode"] = str(updates["gpu_mode"])
    if "mem_limit" in updates and str(updates["mem_limit"]).strip():
        cur["mem_limit"] = str(updates["mem_limit"]).strip()
    cur["max_hot"] = max(1, min(cur["max_hot"], 12))
    cur["max_warm"] = max(1, min(cur["max_warm"], 40))
    _atomic_save_json(pool_policy_path(root), cur)
    return cur


def generate_device_profile(slot_id: str, template_id: str = "") -> dict[str, str]:
    keys = list(DEVICE_TEMPLATES.keys())
    digest = hashlib.sha256(slot_id.encode("utf-8")).hexdigest()
    chosen_key = template_id if template_id in DEVICE_TEMPLATES else keys[int(digest[:8], 16) % len(keys)]
    tpl = DEVICE_TEMPLATES[chosen_key]
    prefix = "R5CW" if tpl["brand"].lower() == "samsung" else ("3A" if tpl["brand"].lower() == "google" else "8X")
    serial = f"{prefix}{digest[8:18].upper()}"
    android_id = digest[18:34].lower()
    return {
        "template": chosen_key,
        "template_label": tpl["label"],
        "brand": tpl["brand"],
        "manufacturer": tpl["manufacturer"],
        "model": tpl["model"],
        "device": tpl["device"],
        "serialno": serial,
        "android_id": android_id,
    }


_CLONED_BASE_SSAID = "a18f416ff86aa11f"


def _derive_slot_android_id(slot_id: str, serial: str = "") -> str:
    seed = f"agui-ssaid:{slot_id}:{serial}".encode("utf-8")
    return hashlib.sha256(seed).hexdigest()[:16]


def _ensure_device_profile(root: Path, slot_id: str, template_id: str = "") -> dict[str, str]:
    vp = _slot_vault_dir(root, slot_id) / "device_profile.json"
    existing = _load_json(vp, {})
    if isinstance(existing, dict) and existing.get("serialno") and existing.get("model"):
        if not template_id or template_id == existing.get("template"):
            return {str(k): str(v) for k, v in existing.items()}
    prof = generate_device_profile(slot_id, template_id)
    _atomic_save_json(vp, prof, mode=0o600)
    return prof


def _load_config(root: Path) -> dict[str, Any]:
    cfg = _load_json(pool_config_path(root), {})
    if not isinstance(cfg, dict):
        cfg = {}
    if not isinstance(cfg.get("accounts"), list):
        cfg["accounts"] = []
    return cfg


def _save_config(root: Path, cfg: dict[str, Any]) -> None:
    _atomic_save_json(pool_config_path(root), cfg)


def _load_status_doc(root: Path) -> dict[str, Any]:
    doc = _load_json(pool_status_path(root), {})
    if not isinstance(doc, dict):
        doc = {}
    if not isinstance(doc.get("accounts"), dict):
        doc["accounts"] = {}
    return doc


def _save_status_doc(root: Path, doc: dict[str, Any]) -> None:
    _atomic_save_json(pool_status_path(root), doc)


def _allocate_adb_port(cfg: dict[str, Any], preferred: int = 0) -> int:
    used = {int(a.get("adb_port") or 0) for a in (cfg.get("accounts") or []) if isinstance(a, dict)}
    if SOCIAL_ADB_PORT_START <= int(preferred or 0) <= SOCIAL_ADB_PORT_END and int(preferred) not in used:
        return int(preferred)
    for port in range(SOCIAL_ADB_PORT_START, SOCIAL_ADB_PORT_END + 1):
        if port not in used:
            return port
    raise RuntimeError(f"社交手机 ADB 端口段 ({SOCIAL_ADB_PORT_START}-{SOCIAL_ADB_PORT_END}) 已分配满")


def _allocate_proxy_port(
    root: Path,
    cfg: dict[str, Any],
    *,
    email: str = "",
    preferred_port: int = 0,
    preferred_node: str = "",
) -> tuple[int, str]:
    live_ports = gsv._listening_clash_ports()
    node_map = gsv._load_clash_port_node_map()
    if preferred_port > 0 and (not live_ports or preferred_port in live_ports):
        return int(preferred_port), preferred_node or node_map.get(int(preferred_port), f"acct-slot-{int(preferred_port) - 17900}")

    canon_em, _ = gsv.canonical_email(email)
    if canon_em:
        pin = gsv.resolve_pinned_proxy(root, canon_em, auto_assign=False)
        pp = int(pin.get("proxy_port") or 0)
        if pp > 0 and (not live_ports or pp in live_ports):
            return pp, str(pin.get("proxy_node") or node_map.get(pp, ""))

    social_used = {int(a.get("proxy_port") or 0) for a in (cfg.get("accounts") or []) if isinstance(a, dict)}
    all_claimed = set(gsv._all_claimed_proxy_ports(root)) | social_used
    candidates = live_ports or list(range(gsv.CLASH_SLOT_PORT_START, gsv.CLASH_SLOT_PORT_END + 1))

    if preferred_node:
        matched = [p for p in candidates if node_map.get(p) == preferred_node]
        free_m = [p for p in matched if p not in all_claimed]
        if free_m or matched:
            chosen = int((free_m or matched)[0])
            return chosen, preferred_node

    free_all = [p for p in candidates if p not in all_claimed]
    if free_all:
        chosen = int(free_all[0])
        return chosen, node_map.get(chosen, f"acct-slot-{chosen - 17900}")

    free_social = [p for p in candidates if p not in social_used]
    if free_social:
        chosen = int(free_social[0])
        return chosen, node_map.get(chosen, f"acct-slot-{chosen - 17900}")

    chosen = int(candidates[0]) if candidates else 7890
    return chosen, node_map.get(chosen, "default")


def probe_proxy_exit_ip(proxy_port: int, timeout: float = 4.0) -> str:
    if int(proxy_port or 0) <= 0 or not _tcp_listening("127.0.0.1", int(proxy_port)):
        return ""
    try:
        handler = urllib.request.ProxyHandler({
            "http": f"http://127.0.0.1:{int(proxy_port)}",
            "https": f"http://127.0.0.1:{int(proxy_port)}",
        })
        opener = urllib.request.build_opener(handler)
        with opener.open("http://api.ipify.org", timeout=timeout) as resp:
            txt = resp.read().decode("utf-8", errors="ignore").strip()
            if re.fullmatch(r"\d{1,3}(?:\.\d{1,3}){3}", txt):
                return txt
    except Exception:
        pass
    return ""


def _inspect_container_sync(docker_bin: str, cname: str) -> dict[str, Any]:
    empty = {"exists": False, "running": False, "paused": False, "status": "stopped", "pid": 0, "cid": "", "memory_mb": 0, "anon_mb": 0}
    if not docker_bin:
        return empty
    try:
        cp = subprocess.run(
            [docker_bin, "inspect", cname, "--format", "{{.State.Status}} {{.State.Running}} {{.State.Paused}} {{.State.Pid}} {{.Id}}"],
            capture_output=True,
            text=True,
            timeout=5.0,
        )
        if cp.returncode != 0:
            return empty
        parts = (cp.stdout or "").strip().split()
        if len(parts) < 5:
            return empty
        status_str = parts[0].lower()
        running = parts[1].lower() == "true"
        paused = parts[2].lower() == "true"
        pid = int(parts[3] or 0)
        cid = parts[4]
        mem_mb = 0
        anon_mb = 0
        if (running or paused) and cid:
            cg = Path(f"/sys/fs/cgroup/system.slice/docker-{cid}.scope")
            mc = cg / "memory.current"
            ms = cg / "memory.stat"
            if mc.is_file():
                try:
                    mem_mb = round(int(mc.read_text(encoding="utf-8").strip()) / (1024 * 1024))
                except Exception:
                    pass
            if ms.is_file():
                try:
                    for ln in ms.read_text(encoding="utf-8").splitlines():
                        if ln.startswith("anon "):
                            anon_mb = round(int(ln.split()[1]) / (1024 * 1024))
                            break
                except Exception:
                    pass
        norm_state = "paused" if paused else ("running" if running else "stopped")
        return {
            "exists": True,
            "running": running and not paused,
            "paused": paused,
            "status": norm_state,
            "pid": pid,
            "cid": cid,
            "memory_mb": mem_mb,
            "anon_mb": anon_mb,
        }
    except Exception:
        return empty


def _dir_size_mb(path: Path) -> float:
    if not path.exists():
        return 0.0
    try:
        cp = subprocess.run(["du", "-sb", str(path)], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=4.0)
        if cp.stdout:
            b = int(cp.stdout.strip().split()[0])
            return round(b / (1024 * 1024), 1)
    except Exception:
        pass
    total = 0
    for root_dir, _dirs, files in os.walk(path):
        for fn in files:
            try:
                total += (Path(root_dir) / fn).stat().st_size
            except Exception:
                pass
    return round(total / (1024 * 1024), 1)


def _load_snapshot_meta(root: Path, slot_id: str) -> dict[str, Any]:
    vdir = _slot_vault_dir(root, slot_id)
    meta = _load_json(vdir / "snapshot_meta.json", {})
    if not isinstance(meta, dict):
        meta = {}
    tar_path = vdir / "snapshot.tar.gz"
    meta["snapshot_exists"] = tar_path.is_file()
    if tar_path.is_file():
        meta["snapshot_mb"] = round(tar_path.stat().st_size / (1024 * 1024), 1)
    else:
        meta["snapshot_mb"] = 0.0
    return meta


def load_social_credentials(root: Path, acct_name: str) -> dict[str, Any]:
    doc = _load_json(_slot_vault_dir(root, acct_name) / "credentials.json", {})
    return doc if isinstance(doc, dict) else {}


def update_social_credentials(root: Path, acct_name: str, creds: dict[str, Any]) -> dict[str, Any]:
    sid = _sanitize_slot_id(acct_name)
    cur = load_social_credentials(root, sid)
    for k in ("email", "phone", "handle", "username", "password", "totp_secret", "recovery_email", "cookies_json", "note"):
        if k in creds and creds[k] is not None:
            cur[k] = str(creds[k]).strip()
    cur["updated_at"] = int(time.time())
    _atomic_save_json(_slot_vault_dir(root, sid) / "credentials.json", cur, mode=0o600)
    return cur


def update_social_account_credentials(root: Path, acct_name: str, body: dict[str, Any]) -> dict[str, Any]:
    with _SOCIAL_OP_LOCK:
        cfg = _load_config(root)
        sid = _sanitize_slot_id(acct_name)
        entry = next((a for a in (cfg.get("accounts") or []) if isinstance(a, dict) and _sanitize_slot_id(a.get("name", "")) == sid), None)
        if not entry:
            raise ValueError(f"账号 {acct_name} 不存在")
        for k in ("email", "phone", "handle", "note"):
            if k in body and body[k] is not None:
                entry[k] = str(body[k]).strip()
        _save_config(root, cfg)
        saved = update_social_credentials(root, sid, body)
        return {
            "ok": True,
            "account": entry["name"],
            "email": entry.get("email") or "",
            "phone": entry.get("phone") or "",
            "handle": entry.get("handle") or "",
            "has_password": bool(saved.get("password")),
            "has_totp": bool(saved.get("totp_secret")),
        }


def _ensure_binder_loaded(docker_bin: str) -> None:
    try:
        mods = Path("/proc/modules").read_text(encoding="utf-8", errors="ignore")
        if any(ln.startswith("binder_linux") for ln in mods.splitlines()):
            return
    except Exception:
        pass
    lb = Path("/home/ubuntu/redroid/load-binder.sh")
    if lb.is_file():
        cp = subprocess.run(["bash", str(lb)], capture_output=True, text=True, timeout=30)
        if cp.returncode == 0:
            return
    cp = subprocess.run(
        [
            docker_bin, "run", "--rm", "--privileged", "--pid=host", "-v", "/:/host",
            "alpine:3.20", "chroot", "/host", "modprobe", "binder_linux", "devices=binder,hwbinder,vndbinder",
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    if cp.returncode != 0:
        raise RuntimeError(f"加载 binder_linux 失败: {(cp.stderr or cp.stdout or '').strip()}")


def ensure_golden_base(root: Path, *, wait_sec: float = 55.0) -> dict[str, Any]:
    base_dir = golden_base_dir(root)
    if (base_dir / "system").is_dir() and (base_dir / "data").is_dir():
        return {"ok": True, "created": False, "base_dir": str(base_dir)}

    docker_bin = _docker_bin()
    adb_bin = _adb_bin()
    if not docker_bin or not adb_bin:
        raise RuntimeError("初始化 Golden Base 需要 docker 与 adb")

    _ensure_binder_loaded(docker_bin)
    base_dir.mkdir(parents=True, exist_ok=True)
    init_cname = "agui-social-base-init"
    init_port = 15599
    subprocess.run([docker_bin, "rm", "-f", init_cname], capture_output=True, timeout=10)
    policy = load_social_policy(root)
    cmd = [
        docker_bin, "run", "-d",
        "--name", init_cname,
        "--privileged",
        f"--memory={policy['mem_limit']}",
        "-v", f"{base_dir}:/data",
        "-p", f"127.0.0.1:{init_port}:5555",
        DEFAULT_SOCIAL_IMAGE,
        "androidboot.use_memfd=1",
        f"androidboot.redroid_gpu_mode={policy['gpu_mode']}",
        f"androidboot.redroid_width={policy['width']}",
        f"androidboot.redroid_height={policy['height']}",
        f"androidboot.redroid_dpi={policy['dpi']}",
        f"androidboot.redroid_fps={policy['fps']}",
        "ro.product.cpu.abilist=x86_64,arm64-v8a",
        "ro.product.cpu.abilist64=x86_64,arm64-v8a",
        "ro.dalvik.vm.isa.arm64=x86_64",
        "ro.enable.native.bridge.exec=1",
    ]
    cp = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    if cp.returncode != 0:
        raise RuntimeError(f"初始化 Golden Base 容器失败: {(cp.stderr or cp.stdout or '').strip()}")

    try:
        serial = f"127.0.0.1:{init_port}"
        deadline = time.time() + max(20.0, float(wait_sec))
        while time.time() < deadline:
            _run_adb(adb_bin, ["connect", serial], timeout=4.0)
            rc_b, out_b = _run_adb(adb_bin, ["-s", serial, "shell", "getprop", "sys.boot_completed"], timeout=4.0)
            if rc_b == 0 and out_b.strip() == "1":
                break
            time.sleep(1.2)
        time.sleep(4.0)
        _run_adb(adb_bin, ["-s", serial, "root"], timeout=6.0)
        time.sleep(0.5)
        _run_adb(adb_bin, ["connect", serial], timeout=4.0)
        disable_cmd = "; ".join(f"pm disable-user --user 0 {pkg} >/dev/null 2>&1 || true" for pkg in _DEBLOAT_PACKAGES)
        _run_adb(adb_bin, ["-s", serial, "shell", f"{disable_cmd}; settings put global device_provisioned 1; settings put secure user_setup_complete 1; settings put system screen_off_timeout 1800000; sync"], timeout=25.0)
        capk = Path("/data/android/apk/x64_VanillaChromium.apk")
        if capk.is_file():
            _run_adb(adb_bin, ["-s", serial, "install", "-r", "-g", str(capk)], timeout=90.0)
        _run_adb(adb_bin, ["-s", serial, "shell", "sync"], timeout=8.0)
    finally:
        subprocess.run([docker_bin, "stop", "-t", "8", init_cname], capture_output=True, timeout=20)
        subprocess.run([docker_bin, "rm", "-f", init_cname], capture_output=True, timeout=10)
        _run_adb(adb_bin, ["disconnect", f"127.0.0.1:{init_port}"], timeout=4.0)
    return {"ok": True, "created": True, "base_dir": str(base_dir)}


def _mount_slot_overlay(root: Path, slot_id: str, docker_bin: str) -> Path:
    sdir = _slot_dir(root, slot_id)
    upper = sdir / "upper"
    work = sdir / "work"
    merged = sdir / "merged"
    base_dir = golden_base_dir(root)
    upper.mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)
    merged.mkdir(parents=True, exist_ok=True)

    cmd = (
        f"mountpoint -q {shlex.quote(str(merged))} || "
        f"mount -t overlay overlay -o lowerdir={shlex.quote(str(base_dir))},"
        f"upperdir={shlex.quote(str(upper))},workdir={shlex.quote(str(work))} {shlex.quote(str(merged))}"
    )
    cp = subprocess.run(
        [docker_bin, "run", "--rm", "--privileged", "--pid=host", "alpine:3.20", "nsenter", "-t", "1", "-m", "--", "sh", "-c", cmd],
        capture_output=True,
        text=True,
        timeout=25,
    )
    if cp.returncode != 0:
        raise RuntimeError(f"挂载 OverlayFS 失败: {(cp.stderr or cp.stdout or '').strip()}")
    return merged


def _unmount_slot_overlay(root: Path, slot_id: str, docker_bin: str) -> None:
    merged = _slot_dir(root, slot_id) / "merged"
    if not merged.exists():
        return
    cmd = f"if mountpoint -q {shlex.quote(str(merged))}; then umount -l {shlex.quote(str(merged))}; fi"
    subprocess.run(
        [docker_bin, "run", "--rm", "--privileged", "--pid=host", "alpine:3.20", "nsenter", "-t", "1", "-m", "--", "sh", "-c", cmd],
        capture_output=True,
        text=True,
        timeout=20,
    )


def _relay_container_name(slot_id: str) -> str:
    return f"agui-relay-{_sanitize_slot_id(slot_id)}"


def _stop_slot_tproxy(root: Path, slot_id: str, docker_bin: str) -> None:
    sc_name = _sidecar_name(slot_id)
    rl_name = _relay_container_name(slot_id)
    if docker_bin:
        subprocess.run([docker_bin, "rm", "-f", sc_name, rl_name], capture_output=True, timeout=15)
    sdir = _socks_dir(root)
    pid_file = sdir / f"{_sanitize_slot_id(slot_id)}.pid"
    sock_file = sdir / f"{_sanitize_slot_id(slot_id)}.sock"
    if pid_file.is_file():
        try:
            pid = int(pid_file.read_text(encoding="utf-8").strip() or 0)
            if pid > 0:
                os.kill(pid, 15)
        except Exception:
            pass
        try:
            pid_file.unlink()
        except Exception:
            pass
    if sock_file.exists():
        try:
            sock_file.unlink()
        except Exception:
            pass


def _start_slot_tproxy(root: Path, slot_id: str, container_pid: int, proxy_port: int, docker_bin: str) -> tuple[bool, str]:
    if int(proxy_port or 0) <= 0 or container_pid <= 0:
        return False, "invalid proxy_port or container_pid"
    if not DEFAULT_TPROXY_BIN.is_file():
        return False, f"missing {DEFAULT_TPROXY_BIN}"
    if not _tcp_listening("127.0.0.1", int(proxy_port)):
        return False, f"Clash port :{proxy_port} not listening"

    _stop_slot_tproxy(root, slot_id, docker_bin)
    sdir = _socks_dir(root)
    sdir.mkdir(parents=True, exist_ok=True)
    sid = _sanitize_slot_id(slot_id)
    sock_file = sdir / f"{sid}.sock"
    pid_file = sdir / f"{sid}.pid"
    rl_name = _relay_container_name(sid)

    # Run host-side relay in an isolated Docker --network host container so UI service restarts never kill it.
    cp_rl = subprocess.run(
        [
            docker_bin, "run", "-d", "--name", rl_name,
            "--network", "host", "--restart", "no",
            "-v", "/:/host",
            "alpine:3.20", "chroot", "/host",
            str(DEFAULT_TPROXY_BIN), "relay", "--sock", str(sock_file), "--target", f"127.0.0.1:{int(proxy_port)}",
        ],
        capture_output=True,
        text=True,
        timeout=20,
    )
    if cp_rl.returncode != 0:
        return False, f"relay container failed: {(cp_rl.stderr or cp_rl.stdout or '').strip()}"

    deadline = time.time() + 5.0
    while time.time() < deadline and not sock_file.exists():
        time.sleep(0.05)
    if not sock_file.exists():
        return False, "agui-tproxy relay socket did not come up"
    try:
        pid_file.unlink(missing_ok=True)
    except Exception:
        pass

    sc_name = _sidecar_name(slot_id)
    netns_sh = (
        f"modprobe -a nft_chain_nat nft_nat nft_redir nft_reject nft_reject_inet nft_reject_ipv4 2>/dev/null || true; "
        f"sysctl -qw net.ipv4.conf.all.route_localnet=1 2>/dev/null || true; "
        f"nft delete table ip agui 2>/dev/null || true; "
        f"nft delete table inet agui_filter 2>/dev/null || true; "
        f"nft delete table ip6 agui6 2>/dev/null || true; "
        f"nft add table ip agui && "
        f"nft add chain ip agui out '{{ type nat hook output priority dstnat ; }}' && "
        f"nft add rule ip agui out udp dport 53 redirect to :1053 && "
        f"nft add rule ip agui out tcp dport 53 redirect to :1053 && "
        f"nft add rule ip agui out ip daddr 0.0.0.0/8 return && "
        f"nft add rule ip agui out ip daddr 10.0.0.0/8 return && "
        f"nft add rule ip agui out ip daddr 127.0.0.0/8 return && "
        f"nft add rule ip agui out ip daddr 169.254.0.0/16 return && "
        f"nft add rule ip agui out ip daddr 172.16.0.0/12 return && "
        f"nft add rule ip agui out ip daddr 192.168.0.0/16 return && "
        f"nft add rule ip agui out ip daddr 224.0.0.0/4 return && "
        f"nft add rule ip agui out tcp dport 1-65535 redirect to :12345 && "
        f"nft add table inet agui_filter && "
        f"nft add chain inet agui_filter out '{{ type filter hook output priority filter ; }}' && "
        f"nft add rule inet agui_filter out ip daddr 127.0.0.0/8 accept && "
        f"nft add rule inet agui_filter out ip daddr 172.16.0.0/12 accept && "
        f"(nft add rule inet agui_filter out udp dport 443 reject with icmp type port-unreachable 2>/dev/null || nft add rule inet agui_filter out udp dport 443 drop) && "
        f"nft add table ip6 agui6 && "
        f"nft add chain ip6 agui6 out '{{ type filter hook output priority filter ; }}' && "
        f"nft add rule ip6 agui6 out ip6 daddr ::1 accept && "
        f"nft add rule ip6 agui6 out drop && "
        f"exec {shlex.quote(str(DEFAULT_TPROXY_BIN))} netns --sock {shlex.quote(str(sock_file))} --dns-upstream 1.1.1.1:53"
    )
    cp = subprocess.run(
        [
            docker_bin, "run", "-d", "--name", sc_name,
            "--privileged", "--pid=host", "--restart", "no",
            "-v", "/:/host",
            "alpine:3.20", "chroot", "/host", "nsenter", "-t", str(container_pid), "-n",
            "sh", "-c", netns_sh,
        ],
        capture_output=True,
        text=True,
        timeout=20,
    )
    if cp.returncode != 0:
        return False, f"sidecar failed: {(cp.stderr or cp.stdout or '').strip()}"
    time.sleep(0.4)
    sc_st = _inspect_container_sync(docker_bin, sc_name)
    if not sc_st["running"]:
        lg = subprocess.run([docker_bin, "logs", sc_name], capture_output=True, text=True, timeout=5)
        err_tail = ((lg.stdout or "") + "\n" + (lg.stderr or "")).strip()[:300]
        return False, f"sidecar exited ({sc_st['status']}): {err_tail}"
    return True, f"tproxy->127.0.0.1:{int(proxy_port)}"


def _launch_android_app(adb_bin: str, serial: str, pkg: str) -> bool:
    if not pkg:
        return False
    rc_act, out_act = _run_adb(adb_bin, ["-s", serial, "shell", "cmd", "package", "resolve-activity", "--brief", pkg], timeout=8.0)
    if rc_act == 0 and out_act:
        comp = out_act.strip().splitlines()[-1].strip()
        if "/" in comp:
            rc_am, _ = _run_adb(adb_bin, ["-s", serial, "shell", "am", "start", "-n", comp], timeout=10.0)
            if rc_am == 0:
                return True
    rc_m, out_m = _run_adb(adb_bin, ["-s", serial, "shell", "monkey", "-p", pkg, "-c", "android.intent.category.LAUNCHER", "1"], timeout=12.0)
    return rc_m == 0 or "Events injected:" in (out_m or "")


def _resolve_apk_files_for_platform(platform: str, explicit_path: str = "") -> list[str]:
    if explicit_path:
        p = Path(explicit_path)
        if p.is_dir():
            apks = sorted(str(x) for x in p.glob("*.apk"))
            apks.sort(key=lambda fn: (0 if "base" in Path(fn).name or Path(fn).name.startswith("com.") else 1, fn))
            return apks
        if p.is_file():
            return [str(p)]
        raise FileNotFoundError(f"APK 路径不存在: {explicit_path}")

    pmeta = SOCIAL_PLATFORMS.get(platform) or {}
    cands = [Path(x) for x in (pmeta.get("apk_candidates") or [])]
    for c in cands:
        if c.is_dir():
            apks = sorted(str(x) for x in c.glob("*.apk"))
            if apks:
                apks.sort(key=lambda fn: (0 if "base" in Path(fn).name or Path(fn).name.startswith("com.") else 1, fn))
                return apks
        elif c.is_file():
            files = [str(c)]
            for sp in (pmeta.get("extra_splits") or []):
                if Path(sp).is_file():
                    files.append(sp)
            return files
    return []


def install_apk_or_xapk_sync(adb_bin: str, serial: str, sources: list[str]) -> tuple[bool, str]:
    if not sources:
        return False, "未找到可用的 APK/XAPK 安装包缓存"
    primary = Path(sources[0])
    if primary.suffix.lower() == ".xapk" or (primary.suffix.lower() == ".apk" and _is_bundle_zip(primary)):
        with tempfile.TemporaryDirectory(prefix="agui-social-xapk-") as tmpd:
            tmp_dir = Path(tmpd)
            apk_files: list[str] = []
            with zipfile.ZipFile(primary, "r") as zf:
                names = sorted(n for n in zf.namelist() if n.endswith(".apk"))
                names.sort(key=lambda fn: (1 if "config." in Path(fn).name else 0, fn))
                for fn in names:
                    target = tmp_dir / Path(fn).name
                    with zf.open(fn) as src_f, target.open("wb") as dst_f:
                        shutil.copyfileobj(src_f, dst_f)
                    apk_files.append(str(target))
            if not apk_files:
                return False, "安装包内未包含 .apk"
            if len(apk_files) == 1:
                rc, out = _run_adb(adb_bin, ["-s", serial, "install", "-r", "-g", apk_files[0]], timeout=120.0)
            else:
                rc, out = _run_adb(adb_bin, ["-s", serial, "install-multiple", "-r", "-g", *apk_files], timeout=150.0)
            return rc == 0, out or ("installed" if rc == 0 else f"rc={rc}")

    if len(sources) == 1:
        rc, out = _run_adb(adb_bin, ["-s", serial, "install", "-r", "-g", sources[0]], timeout=120.0)
        return rc == 0, out or ("installed" if rc == 0 else f"rc={rc}")

    rc, out = _run_adb(adb_bin, ["-s", serial, "install-multiple", "-r", "-g", *sources], timeout=150.0)
    if rc != 0 and len(sources) > 1:
        rc2, out2 = _run_adb(adb_bin, ["-s", serial, "install", "-r", "-g", sources[0]], timeout=120.0)
        if rc2 == 0:
            return True, out2 or "installed base"
    return rc == 0, out or ("installed" if rc == 0 else f"rc={rc}")


def _is_bundle_zip(path: Path) -> bool:
    try:
        with zipfile.ZipFile(path, "r") as zf:
            names = zf.namelist()
            return "AndroidManifest.xml" not in names and any(n.endswith(".apk") for n in names)
    except Exception:
        return False


def _enforce_hot_warm_budget(root: Path, *, keep_slot: str = "") -> list[str]:
    cfg = _load_config(root)
    policy = load_social_policy(root)
    docker_bin = _docker_bin()
    if not docker_bin:
        return []
    actions: list[str] = []
    hot_list: list[tuple[int, str]] = []
    warm_list: list[tuple[int, str]] = []

    for acct in cfg.get("accounts") or []:
        if not isinstance(acct, dict) or not acct.get("name"):
            continue
        sid = _sanitize_slot_id(acct["name"])
        if sid == _sanitize_slot_id(keep_slot):
            continue
        st = _inspect_container_sync(docker_bin, _container_name(sid))
        ts = int(acct.get("last_active_at") or acct.get("updated_at") or 0)
        if st["running"]:
            hot_list.append((ts, sid))
        elif st["paused"]:
            warm_list.append((ts, sid))

    max_hot_others = max(0, policy["max_hot"] - (1 if keep_slot else 0))
    hot_list.sort(key=lambda x: x[0])
    while len(hot_list) > max_hot_others:
        _ts, victim = hot_list.pop(0)
        try:
            subprocess.run([docker_bin, "pause", _container_name(victim)], capture_output=True, timeout=15)
            warm_list.append((int(time.time()), victim))
            actions.append(f"auto_frozen:{victim}")
        except Exception:
            pass

    warm_list.sort(key=lambda x: x[0])
    while len(warm_list) > policy["max_warm"]:
        _ts, victim = warm_list.pop(0)
        try:
            stop_social_slot(root, victim)
            actions.append(f"auto_archived:{victim}")
        except Exception:
            pass
    return actions


def _record_slot_activity(root: Path, slot_id: str, **updates: Any) -> None:
    cfg = _load_config(root)
    sid = _sanitize_slot_id(slot_id)
    changed = False
    for a in cfg.get("accounts") or []:
        if isinstance(a, dict) and _sanitize_slot_id(a.get("name", "")) == sid:
            for k, v in updates.items():
                if v is not None:
                    a[k] = v
            changed = True
            break
    if changed:
        _save_config(root, cfg)


def _update_slot_status(root: Path, slot_id: str, *, state: str, detail: str = "", **extra: Any) -> None:
    st_doc = _load_status_doc(root)
    sid = _sanitize_slot_id(slot_id)
    rec = st_doc["accounts"].setdefault(sid, {})
    rec["state"] = state
    if detail:
        rec["detail"] = detail
    rec["updated_at"] = int(time.time())
    if state == "ok":
        rec["last_ok"] = int(time.time())
    for k, v in extra.items():
        if v is not None:
            rec[k] = v
    _save_status_doc(root, st_doc)


def _resolve_slot_chrome_login_url(platform: str, explicit_url: str = "") -> str:
    req = str(explicit_url or "").strip()
    if req.startswith(("http://", "https://")):
        return req
    plat = str(platform or "multi").strip().lower()
    if plat == "youtube":
        return "https://m.youtube.com/"
    if plat == "multi":
        return "https://myaccount.google.com/?hl=zh"
    return str((SOCIAL_PLATFORMS.get(plat) or {}).get("login_url") or "https://myaccount.google.com/?hl=zh")


def _inject_sealed_gmail_cookies_to_slot(
    root: Path,
    adb_bin: str,
    serial: str,
    sid: str,
    entry: dict[str, Any],
    *,
    target_url: str = "",
    clear_others: bool = False,
) -> dict[str, Any]:
    creds = load_social_credentials(root, sid)
    raw_email = str(entry.get("email") or creds.get("email") or "").strip()
    canon_em, _ = gsv.canonical_email(raw_email)
    if not canon_em or "@" not in canon_em:
        raise RuntimeError(f"社媒槽位 {entry.get('name') or sid} 未绑定有效的 Gmail 邮箱")

    cookies, vault_meta = gsv.load_master_vault_cookies(root, canon_em)
    if not cookies:
        raise RuntimeError(f"邮箱 {canon_em} 在 Master Vault 中暂无已固化的 Google Cookie，请先在邮箱总账完成固化")

    chrome_pkg = "org.chromium.chrome"
    rc_pkg, out_pkg = _run_adb(adb_bin, ["-s", serial, "shell", "pm", "list", "packages", chrome_pkg], timeout=6.0)
    if rc_pkg != 0 or chrome_pkg not in (out_pkg or ""):
        capk = Path("/data/android/apk/x64_VanillaChromium.apk")
        if not capk.is_file():
            raise RuntimeError("隔离手机尚未安装 Chromium (org.chromium.chrome)，且未找到 x64_VanillaChromium.apk")
        ok_inst, out_inst = install_apk_or_xapk_sync(adb_bin, serial, [str(capk)])
        if not ok_inst:
            raise RuntimeError(f"安装手机 Chromium 失败: {out_inst}")

    plat = str(entry.get("platform") or "multi").strip().lower()
    norm_url = _resolve_slot_chrome_login_url(plat, target_url)
    origins = vault_meta.get("origins") if isinstance(vault_meta, dict) and isinstance(vault_meta.get("origins"), list) else None
    replace_domains = sorted({str(c.get("domain") or "").lstrip(".").lower() for c in cookies if c.get("domain")})

    import pools_helper as _ph  # lazy import avoids circular dependency with pools_helper
    injected_count = _ph._android_cdp_inject_and_navigate(
        adb_bin,
        serial,
        cookies,
        norm_url,
        origins=origins,
        replace_domains=(None if clear_others else replace_domains),
        clear_all=bool(clear_others),
    )

    now_ts = int(time.time())
    with _SOCIAL_OP_LOCK:
        cfg = _load_config(root)
        for a in cfg.get("accounts") or []:
            if isinstance(a, dict) and _sanitize_slot_id(a.get("name", "")) == sid:
                a["gmail_source"] = str(a.get("gmail_source") or "sealed_vault")
                a["sealed_gmail_canonical"] = canon_em
                a["gmail_pending_inject"] = False
                a["gmail_injected"] = True
                a["gmail_injected_at"] = now_ts
                a["gmail_cookie_count"] = int(injected_count or len(cookies))
                break
        _save_config(root, cfg)

    proxy_port = int(entry.get("proxy_port") or 0)
    _record_slot_activity(
        root,
        sid,
        last_active_at=now_ts,
        gmail_injected=True,
        gmail_injected_at=now_ts,
        gmail_cookie_count=int(injected_count or len(cookies)),
    )
    _update_slot_status(
        root,
        sid,
        state="ok",
        detail=f"已注入固化 Gmail ({injected_count} Cookie) · :{proxy_port}",
        container_state="running",
        adb_serial=serial,
    )
    return {
        "injected": True,
        "email": canon_em,
        "cookie_count": int(injected_count or len(cookies)),
        "target_url": norm_url,
    }


def launch_social_slot(
    root: Path,
    acct_name: str,
    *,
    install_app: bool = True,
    open_app: bool = True,
    auto_inject_gmail: bool = True,
    wait_sec: float = 90.0,
) -> dict[str, Any]:
    with _SOCIAL_OP_LOCK:
        cfg = _load_config(root)
        sid = _sanitize_slot_id(acct_name)
        entry = next((a for a in (cfg.get("accounts") or []) if isinstance(a, dict) and _sanitize_slot_id(a.get("name", "")) == sid), None)
        if not entry:
            raise ValueError(f"社交媒体账号 '{acct_name}' 不存在")

        docker_bin = _docker_bin()
        adb_bin = _adb_bin()
        if not docker_bin or not adb_bin:
            raise RuntimeError("启动隔离手机失败：服务器缺少 docker 或 adb")

        cname = _container_name(sid)
        adb_port = int(entry.get("adb_port") or _allocate_adb_port(cfg))
        proxy_port = int(entry.get("proxy_port") or 0)
        if proxy_port <= 0:
            proxy_port, proxy_node = _allocate_proxy_port(root, cfg, email=str(entry.get("email") or ""))
            entry["proxy_port"] = proxy_port
            entry["proxy_node"] = proxy_node
        if int(entry.get("adb_port") or 0) != adb_port:
            entry["adb_port"] = adb_port
        _save_config(root, cfg)

        serial = f"127.0.0.1:{adb_port}"
        dev_prof = _ensure_device_profile(root, sid, str(entry.get("device_template") or ""))
        policy = load_social_policy(root)
        budget_actions = _enforce_hot_warm_budget(root, keep_slot=sid)

        cstate = _inspect_container_sync(docker_bin, cname)
        resumed_from_freeze = False
        started_cold = False

        if cstate["paused"]:
            cp = subprocess.run([docker_bin, "unpause", cname], capture_output=True, text=True, timeout=15)
            if cp.returncode != 0:
                raise RuntimeError(f"解冻容器 {cname} 失败: {(cp.stderr or cp.stdout or '').strip()}")
            resumed_from_freeze = True
            cstate = _inspect_container_sync(docker_bin, cname)
            sc_state = _inspect_container_sync(docker_bin, _sidecar_name(sid))
            if not sc_state["running"] and cstate["pid"] > 0:
                ok_tp, msg_tp = _start_slot_tproxy(root, sid, cstate["pid"], proxy_port, docker_bin)
                if not ok_tp:
                    raise RuntimeError(f"透明代理启动失败: {msg_tp}")
        elif not cstate["running"]:
            if cstate["exists"]:
                subprocess.run([docker_bin, "rm", "-f", cname], capture_output=True, timeout=10)
            ensure_golden_base(root)
            _ensure_binder_loaded(docker_bin)
            merged_dir = _mount_slot_overlay(root, sid, docker_bin)
            cmd = [
                docker_bin, "run", "-d",
                "--name", cname,
                "--privileged",
                f"--memory={policy['mem_limit']}",
                "--restart", "no",
                "-v", f"{merged_dir}:/data",
                "-p", f"127.0.0.1:{adb_port}:5555",
                DEFAULT_SOCIAL_IMAGE,
                "androidboot.use_memfd=1",
                f"androidboot.redroid_gpu_mode={policy['gpu_mode']}",
                f"androidboot.redroid_width={policy['width']}",
                f"androidboot.redroid_height={policy['height']}",
                f"androidboot.redroid_dpi={policy['dpi']}",
                f"androidboot.redroid_fps={policy['fps']}",
                f"androidboot.serialno={dev_prof['serialno']}",
                f"ro.product.brand={dev_prof['brand'].replace(' ', '_')}",
                f"ro.product.manufacturer={dev_prof['manufacturer'].replace(' ', '_')}",
                f"ro.product.model={dev_prof['model'].replace(' ', '_')}",
                f"ro.product.device={dev_prof['device'].replace(' ', '_')}",
                "ro.product.cpu.abilist=x86_64,arm64-v8a",
                "ro.product.cpu.abilist64=x86_64,arm64-v8a",
                "ro.dalvik.vm.isa.arm64=x86_64",
                "ro.enable.native.bridge.exec=1",
            ]
            cp = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            if cp.returncode != 0:
                raise RuntimeError(f"启动社媒隔离容器 {cname} 失败: {(cp.stderr or cp.stdout or '').strip()}")
            started_cold = True
            cstate = _inspect_container_sync(docker_bin, cname)
            ok_tp, msg_tp = _start_slot_tproxy(root, sid, cstate["pid"], proxy_port, docker_bin)
            if not ok_tp:
                raise RuntimeError(f"透明代理启动失败: {msg_tp}")

            deadline = time.time() + max(10.0, float(wait_sec))
            boot_ok = False
            while time.time() < deadline:
                _run_adb(adb_bin, ["connect", serial], timeout=4.0)
                rc_b, out_b = _run_adb(adb_bin, ["-s", serial, "shell", "getprop", "sys.boot_completed"], timeout=4.0)
                if rc_b == 0 and out_b.strip() == "1":
                    boot_ok = True
                    break
                time.sleep(1.0)
            if not boot_ok:
                raise RuntimeError(f"社媒隔离容器 {cname} 启动超时未完成引导")

            _run_adb(adb_bin, ["-s", serial, "root"], timeout=6.0)
            time.sleep(0.4)
            _run_adb(adb_bin, ["connect", serial], timeout=4.0)
            _run_adb(adb_bin, ["-s", serial, "shell", "settings put global http_proxy 127.0.0.1:7890; settings put system screen_off_timeout 1800000; svc power stayon true; pm disable-user --user 0 org.chromium.webview_shell >/dev/null 2>&1 || true; input keyevent 224; wm dismiss-keyguard"], timeout=10.0)
            if not entry.get("sealed"):
                rc_aid, out_aid = _run_adb(adb_bin, ["-s", serial, "shell", "settings get secure android_id"], timeout=5.0)
                cur_aid = (out_aid or "").strip().lower() if rc_aid == 0 else ""
                if not cur_aid or cur_aid in ("null", _CLONED_BASE_SSAID):
                    new_aid = _derive_slot_android_id(sid, str(dev_prof.get("serial") or ""))
                    _run_adb(adb_bin, ["-s", serial, "shell", f"settings put secure android_id {new_aid}"], timeout=5.0)

        _run_adb(adb_bin, ["connect", serial], timeout=4.0)
        platform = str(entry.get("platform") or "multi").strip().lower()
        target_pkg = str(entry.get("package") or (SOCIAL_PLATFORMS.get(platform) or {}).get("package") or "").strip()
        install_msg = ""
        if install_app and target_pkg:
            rc_p, out_p = _run_adb(adb_bin, ["-s", serial, "shell", "pm", "list", "packages", target_pkg], timeout=6.0)
            if rc_p != 0 or target_pkg not in (out_p or ""):
                apk_sources = _resolve_apk_files_for_platform(platform)
                if apk_sources:
                    ok_i, out_i = install_apk_or_xapk_sync(adb_bin, serial, apk_sources)
                    install_msg = f"installed ({Path(apk_sources[0]).name})" if ok_i else f"install_failed: {out_i}"
                else:
                    install_msg = f"apk_not_cached ({target_pkg})"

        gmail_inject_res: dict[str, Any] = {}
        snap_meta = _load_snapshot_meta(root, sid)
        if (
            auto_inject_gmail
            and entry.get("gmail_pending_inject")
            and not entry.get("gmail_injected")
            and not snap_meta.get("snapshot_exists")
        ):
            try:
                gmail_inject_res = _inject_sealed_gmail_cookies_to_slot(root, adb_bin, serial, sid, entry)
                cfg = _load_config(root)
                entry = next((a for a in (cfg.get("accounts") or []) if isinstance(a, dict) and _sanitize_slot_id(a.get("name", "")) == sid), entry)
            except Exception as exc:
                gmail_inject_res = {"injected": False, "warning": str(exc)}

        launched_app = False
        if open_app and target_pkg:
            if target_pkg == "org.chromium.chrome" and gmail_inject_res.get("injected"):
                launched_app = True
            else:
                rc_p2, out_p2 = _run_adb(adb_bin, ["-s", serial, "shell", "pm", "list", "packages", target_pkg], timeout=6.0)
                if rc_p2 == 0 and target_pkg in (out_p2 or ""):
                    launched_app = _launch_android_app(adb_bin, serial, target_pkg)
                elif gmail_inject_res.get("injected"):
                    launched_app = True

        _record_slot_activity(root, sid, last_active_at=int(time.time()))
        status_det = f"{'解冻就绪' if resumed_from_freeze else ('热启就绪' if started_cold else '运行中')} · :{proxy_port}"
        if gmail_inject_res.get("injected"):
            status_det = f"已注入固化 Gmail ({gmail_inject_res.get('cookie_count', 0)} Cookie) · :{proxy_port}"
        elif gmail_inject_res.get("warning"):
            status_det = f"{status_det} · Gmail注入待重试"
        _update_slot_status(
            root,
            sid,
            state="ok",
            detail=status_det,
            container_state="running",
            adb_serial=serial,
            install_msg=install_msg,
        )
        return {
            "ok": True,
            "account": entry["name"],
            "slot_id": sid,
            "container_name": cname,
            "adb_serial": serial,
            "proxy_port": proxy_port,
            "resumed_from_freeze": resumed_from_freeze,
            "started_cold": started_cold,
            "install_msg": install_msg,
            "launched_app": launched_app,
            "gmail_injected": bool(gmail_inject_res.get("injected")),
            "gmail_cookie_count": int(gmail_inject_res.get("cookie_count") or 0),
            "gmail_inject_warning": str(gmail_inject_res.get("warning") or ""),
            "budget_actions": budget_actions,
            "container": _inspect_container_sync(docker_bin, cname),
        }


def freeze_social_slot(root: Path, acct_name: str) -> dict[str, Any]:
    with _SOCIAL_OP_LOCK:
        sid = _sanitize_slot_id(acct_name)
        docker_bin = _docker_bin()
        if not docker_bin:
            raise RuntimeError("docker 不可用")
        cname = _container_name(sid)
        cstate = _inspect_container_sync(docker_bin, cname)
        if not cstate["exists"]:
            return {"ok": True, "account": acct_name, "slot_id": sid, "state": "stopped", "message": "容器尚未启动，当前已为 0MB 冷态"}
        if cstate["paused"]:
            return {"ok": True, "account": acct_name, "slot_id": sid, "state": "paused", "message": "容器已在冻结保活状态 (0% CPU)"}
        adb_bin = _adb_bin()
        if adb_bin:
            _run_adb(adb_bin, ["-s", f"127.0.0.1:{_get_slot_adb_port(root, sid)}", "shell", "sync"], timeout=5.0)
        cp = subprocess.run([docker_bin, "pause", cname], capture_output=True, text=True, timeout=15)
        if cp.returncode != 0:
            raise RuntimeError(f"冻结容器失败: {(cp.stderr or cp.stdout or '').strip()}")
        _update_slot_status(root, sid, state="ok", detail="温态冻结保活 (0% CPU · 毫秒秒醒)", container_state="paused")
        return {"ok": True, "account": acct_name, "slot_id": sid, "state": "paused", "container": _inspect_container_sync(docker_bin, cname)}


def unfreeze_social_slot(root: Path, acct_name: str, *, open_app: bool = False) -> dict[str, Any]:
    return launch_social_slot(root, acct_name, install_app=False, open_app=open_app)


def stop_social_slot(root: Path, acct_name: str) -> dict[str, Any]:
    with _SOCIAL_OP_LOCK:
        sid = _sanitize_slot_id(acct_name)
        docker_bin = _docker_bin()
        adb_bin = _adb_bin()
        cname = _container_name(sid)
        cstate = _inspect_container_sync(docker_bin, cname)
        if cstate["paused"] and docker_bin:
            subprocess.run([docker_bin, "unpause", cname], capture_output=True, timeout=10)
        if adb_bin and (cstate["running"] or cstate["paused"]):
            port = _get_slot_adb_port(root, sid)
            if port > 0:
                _run_adb(adb_bin, ["-s", f"127.0.0.1:{port}", "shell", "sync"], timeout=5.0)
                _run_adb(adb_bin, ["disconnect", f"127.0.0.1:{port}"], timeout=3.0)
        _stop_slot_tproxy(root, sid, docker_bin)
        if docker_bin and cstate["exists"]:
            subprocess.run([docker_bin, "stop", "-t", "6", cname], capture_output=True, timeout=15)
            subprocess.run([docker_bin, "rm", "-f", cname], capture_output=True, timeout=10)
        if docker_bin:
            _unmount_slot_overlay(root, sid, docker_bin)
        _update_slot_status(root, sid, state="ok", detail="冷态已归档 (0MB 内存 · OverlayFS 增量固化在盘)", container_state="stopped")
        return {"ok": True, "account": acct_name, "slot_id": sid, "state": "stopped"}


def freeze_all_social_slots(root: Path) -> dict[str, Any]:
    cfg = _load_config(root)
    frozen: list[str] = []
    for a in cfg.get("accounts") or []:
        if not isinstance(a, dict) or not a.get("name"):
            continue
        sid = _sanitize_slot_id(a["name"])
        st = _inspect_container_sync(_docker_bin(), _container_name(sid))
        if st["running"]:
            freeze_social_slot(root, a["name"])
            frozen.append(a["name"])
    return {"ok": True, "frozen": frozen, "count": len(frozen)}


def snapshot_social_slot(root: Path, acct_name: str) -> dict[str, Any]:
    with _SOCIAL_OP_LOCK:
        sid = _sanitize_slot_id(acct_name)
        sdir = _slot_dir(root, sid)
        upper = sdir / "upper"
        if not upper.is_dir():
            raise RuntimeError(f"账号 {acct_name} 尚未初始化手机沙盒层，请先启动一次并登录")

        docker_bin = _docker_bin()
        if not docker_bin:
            raise RuntimeError("docker 不可用")

        cname = _container_name(sid)
        cstate = _inspect_container_sync(docker_bin, cname)
        was_running = cstate["running"]
        if was_running:
            adb_bin = _adb_bin()
            if adb_bin:
                _run_adb(adb_bin, ["-s", f"127.0.0.1:{_get_slot_adb_port(root, sid)}", "shell", "sync"], timeout=6.0)
            subprocess.run([docker_bin, "pause", cname], capture_output=True, timeout=15)

        vdir = _slot_vault_dir(root, sid)
        vdir.mkdir(parents=True, exist_ok=True)
        tar_path = vdir / "snapshot.tar.gz"
        tmp_tar = vdir / ".snapshot.tar.gz.tmp"
        try:
            cp = subprocess.run(
                [
                    docker_bin, "run", "--rm", "--privileged", "--pid=host", "-v", "/:/host",
                    "alpine:3.20", "chroot", "/host", "sh", "-c",
                    'tar --numeric-owner -C "$1" -czf "$2" . && chown "$3:$4" "$2" && chmod 600 "$2"',
                    "sh", str(upper), str(tmp_tar), str(os.getuid()), str(os.getgid()),
                ],
                capture_output=True,
                text=True,
                timeout=120,
            )
            if cp.returncode != 0:
                raise RuntimeError(f"打包固化快照失败: {(cp.stderr or cp.stdout or '').strip()}")
            os.chmod(tmp_tar, 0o600)
            os.replace(tmp_tar, tar_path)
            meta = {
                "slot_id": sid,
                "snapshot_at": int(time.time()),
                "snapshot_mb": round(tar_path.stat().st_size / (1024 * 1024), 1),
                "upper_mb": _dir_size_mb(upper),
                "sealed": True,
                "includes": ["app_data", "keystore", "ssaid", "gms_state"],
            }
            _atomic_save_json(vdir / "snapshot_meta.json", meta, mode=0o600)
            _record_slot_activity(root, sid, sealed=True, last_snapshot_at=meta["snapshot_at"])
            _update_slot_status(root, sid, state="ok", detail=f"已永久固化快照 ({meta['snapshot_mb']}MB)")
        finally:
            if tmp_tar.exists():
                try:
                    tmp_tar.unlink()
                except Exception:
                    pass
            if was_running:
                subprocess.run([docker_bin, "unpause", cname], capture_output=True, timeout=15)

        return {"ok": True, "account": acct_name, "slot_id": sid, "snapshot": meta}


def restore_social_slot(root: Path, acct_name: str) -> dict[str, Any]:
    with _SOCIAL_OP_LOCK:
        sid = _sanitize_slot_id(acct_name)
        vdir = _slot_vault_dir(root, sid)
        tar_path = vdir / "snapshot.tar.gz"
        if not tar_path.is_file():
            raise RuntimeError(f"账号 {acct_name} 尚未生成固化快照")
        docker_bin = _docker_bin()
        if not docker_bin:
            raise RuntimeError("docker 不可用")
        stop_social_slot(root, sid)
        upper = _slot_dir(root, sid) / "upper"
        work = _slot_dir(root, sid) / "work"
        upper.mkdir(parents=True, exist_ok=True)
        work.mkdir(parents=True, exist_ok=True)
        cmd = (
            f"rm -rf {shlex.quote(str(upper))}/* {shlex.quote(str(upper))}/.[!.]* {shlex.quote(str(work))}/* 2>/dev/null || true; "
            f"tar --numeric-owner -C {shlex.quote(str(upper))} -xzf {shlex.quote(str(tar_path))}"
        )
        cp = subprocess.run(
            [docker_bin, "run", "--rm", "--privileged", "--pid=host", "-v", "/:/host", "alpine:3.20", "chroot", "/host", "sh", "-c", cmd],
            capture_output=True,
            text=True,
            timeout=120,
        )
        if cp.returncode != 0:
            raise RuntimeError(f"还原固化快照失败: {(cp.stderr or cp.stdout or '').strip()}")
        _update_slot_status(root, sid, state="ok", detail="已无损还原固化快照（含 Keystore/SSAID/登录态）")
        return {"ok": True, "account": acct_name, "slot_id": sid, "restored": True}


def install_social_app(root: Path, acct_name: str, *, apk_path: str = "", package: str = "") -> dict[str, Any]:
    launch_res = launch_social_slot(root, acct_name, install_app=False, open_app=False)
    sid = launch_res["slot_id"]
    serial = launch_res["adb_serial"]
    adb_bin = _adb_bin()
    cfg = _load_config(root)
    entry = next((a for a in (cfg.get("accounts") or []) if isinstance(a, dict) and _sanitize_slot_id(a.get("name", "")) == sid), {})
    platform = str(entry.get("platform") or "multi").strip().lower()
    sources = _resolve_apk_files_for_platform(platform, explicit_path=apk_path)
    if not sources:
        raise RuntimeError(f"未找到 {platform} 的 APK 安装包，请传入本地 APK/XAPK 路径")
    ok, msg = install_apk_or_xapk_sync(adb_bin, serial, sources)
    if not ok:
        raise RuntimeError(f"安装应用失败: {msg}")
    pkg = package or str(entry.get("package") or (SOCIAL_PLATFORMS.get(platform) or {}).get("package") or "").strip()
    if pkg:
        _launch_android_app(adb_bin, serial, pkg)
    return {"ok": True, "account": acct_name, "slot_id": sid, "installed": [Path(s).name for s in sources], "output": msg}


def check_social_slot_health(root: Path, acct_name: str) -> dict[str, Any]:
    cfg = _load_config(root)
    sid = _sanitize_slot_id(acct_name)
    entry = next((a for a in (cfg.get("accounts") or []) if isinstance(a, dict) and _sanitize_slot_id(a.get("name", "")) == sid), None)
    if not entry:
        raise ValueError(f"账号 {acct_name} 不存在")
    docker_bin = _docker_bin()
    adb_bin = _adb_bin()
    cname = _container_name(sid)
    cstate = _inspect_container_sync(docker_bin, cname)
    proxy_port = int(entry.get("proxy_port") or 0)
    exit_ip = probe_proxy_exit_ip(proxy_port)

    app_installed = False
    app_data_kb = 0
    container_exit_ip = ""
    if cstate["running"] and adb_bin:
        serial = f"127.0.0.1:{int(entry.get('adb_port') or 0)}"
        _run_adb(adb_bin, ["connect", serial], timeout=4.0)
        pkg = str(entry.get("package") or (SOCIAL_PLATFORMS.get(str(entry.get("platform") or ""), {}) or {}).get("package") or "").strip()
        if pkg:
            rc_p, out_p = _run_adb(adb_bin, ["-s", serial, "shell", "pm", "list", "packages", pkg], timeout=5.0)
            app_installed = rc_p == 0 and pkg in (out_p or "")
            if app_installed:
                rc_du, out_du = _run_adb(adb_bin, ["-s", serial, "shell", f"du -sk /data/data/{shlex.quote(pkg)} 2>/dev/null || echo 0"], timeout=5.0)
                if rc_du == 0 and out_du:
                    try:
                        app_data_kb = int(out_du.strip().split()[0])
                    except Exception:
                        pass
        sc_ok = _inspect_container_sync(docker_bin, _sidecar_name(sid)).get("running", False)
        if sc_ok:
            container_exit_ip = exit_ip

    state = "ok" if (proxy_port > 0 and _tcp_listening("127.0.0.1", proxy_port)) else "limited"
    detail = f"容器 {cstate['status']} · 节点 :{proxy_port}({exit_ip or '待检测'})"
    if app_installed:
        detail += f" · App数据 {round(app_data_kb / 1024, 1)}MB"
    _update_slot_status(root, sid, state=state, detail=detail, exit_ip=exit_ip, app_installed=app_installed, app_data_kb=app_data_kb)
    return {
        "ok": True,
        "account": entry["name"],
        "state": state,
        "container": cstate,
        "proxy_port": proxy_port,
        "exit_ip": exit_ip or container_exit_ip,
        "app_installed": app_installed,
        "app_data_kb": app_data_kb,
        "detail": detail,
    }


def rebind_social_proxy(root: Path, acct_name: str, *, proxy_port: int = 0, proxy_node: str = "") -> dict[str, Any]:
    with _SOCIAL_OP_LOCK:
        cfg = _load_config(root)
        sid = _sanitize_slot_id(acct_name)
        entry = next((a for a in (cfg.get("accounts") or []) if isinstance(a, dict) and _sanitize_slot_id(a.get("name", "")) == sid), None)
        if not entry:
            raise ValueError(f"账号 {acct_name} 不存在")
        new_port, new_node = _allocate_proxy_port(
            root,
            cfg,
            email=str(entry.get("email") or ""),
            preferred_port=int(proxy_port or 0),
            preferred_node=proxy_node,
        )
        entry["proxy_port"] = new_port
        entry["proxy_node"] = new_node
        _save_config(root, cfg)

        docker_bin = _docker_bin()
        cstate = _inspect_container_sync(docker_bin, _container_name(sid))
        if (cstate["running"] or cstate["paused"]) and cstate["pid"] > 0:
            _start_slot_tproxy(root, sid, cstate["pid"], new_port, docker_bin)
        exit_ip = probe_proxy_exit_ip(new_port)
        _update_slot_status(root, sid, state="ok", detail=f"已绑定专属端口 :{new_port} ({exit_ip or new_node})", exit_ip=exit_ip)
        return {"ok": True, "account": entry["name"], "proxy_port": new_port, "proxy_node": new_node, "exit_ip": exit_ip}


def _get_slot_adb_port(root: Path, slot_id: str) -> int:
    cfg = _load_config(root)
    sid = _sanitize_slot_id(slot_id)
    for a in cfg.get("accounts") or []:
        if isinstance(a, dict) and _sanitize_slot_id(a.get("name", "")) == sid:
            return int(a.get("adb_port") or 0)
    return 0


def add_social_account(
    root: Path,
    *,
    name: str = "",
    platform: str = "tiktok",
    handle: str = "",
    email: str = "",
    phone: str = "",
    password: str = "",
    totp_secret: str = "",
    note: str = "",
    proxy_port: int = 0,
    proxy_node: str = "",
    device_template: str = "",
    custom_package: str = "",
) -> dict[str, Any]:
    with _SOCIAL_OP_LOCK:
        cfg = _load_config(root)
        plat = str(platform or "tiktok").strip().lower()
        if plat not in SOCIAL_PLATFORMS:
            plat = "multi"
        pmeta = SOCIAL_PLATFORMS[plat]

        seed = str(name or handle or email or phone or f"{plat}_{len(cfg['accounts']) + 1}").strip()
        if not name:
            base_slug = _sanitize_slot_id(f"{plat}_{seed.split('@', 1)[0]}")
            cand = base_slug
            existing_ids = {_sanitize_slot_id(a.get("name", "")) for a in cfg["accounts"] if isinstance(a, dict)}
            idx = 2
            while cand in existing_ids:
                cand = _sanitize_slot_id(f"{base_slug}_{idx}")
                idx += 1
            acct_name = cand
        else:
            acct_name = _sanitize_slot_id(name)

        existing = next((a for a in cfg["accounts"] if isinstance(a, dict) and _sanitize_slot_id(a.get("name", "")) == acct_name), None)
        if existing:
            raise ValueError(f"社媒账号槽位 '{acct_name}' 已存在")

        adb_port = _allocate_adb_port(cfg)
        alloc_port, alloc_node = _allocate_proxy_port(
            root, cfg, email=email, preferred_port=int(proxy_port or 0), preferred_node=proxy_node
        )
        dev_prof = _ensure_device_profile(root, acct_name, device_template)

        pkg = str(custom_package or pmeta["package"]).strip()
        entry: dict[str, Any] = {
            "name": acct_name,
            "enabled": True,
            "platform": plat,
            "platform_label": pmeta["label"],
            "package": pkg,
            "handle": str(handle or "").strip(),
            "email": str(email or "").strip(),
            "phone": str(phone or "").strip(),
            "note": str(note or f"{pmeta['label']} 手机隔离槽位").strip(),
            "adb_port": adb_port,
            "proxy_port": alloc_port,
            "proxy_node": alloc_node,
            "device_template": dev_prof["template"],
            "device_model": dev_prof["model"],
            "device_serial": dev_prof["serialno"],
            "created_at": int(time.time()),
            "sealed": False,
        }
        cfg["accounts"].append(entry)
        _save_config(root, cfg)

        # Pre-create OverlayFS directories
        sdir = _slot_dir(root, acct_name)
        (sdir / "upper").mkdir(parents=True, exist_ok=True)
        (sdir / "work").mkdir(parents=True, exist_ok=True)
        (sdir / "merged").mkdir(parents=True, exist_ok=True)

        if any(str(x or "").strip() for x in (email, phone, handle, password, totp_secret)):
            update_social_credentials(root, acct_name, {
                "email": email,
                "phone": phone,
                "handle": handle,
                "password": password,
                "totp_secret": totp_secret,
                "note": entry["note"],
            })

        _update_slot_status(
            root,
            acct_name,
            state="ok",
            detail=f"隔离槽位已就绪 · 端口 :{alloc_port} · 机型 {dev_prof['model']}",
            container_state="stopped",
        )
        return {"ok": True, "account": entry, "device_profile": dev_prof}


def delete_social_account(root: Path, acct_name: str, *, purge: bool = False) -> dict[str, Any]:
    with _SOCIAL_OP_LOCK:
        sid = _sanitize_slot_id(acct_name)
        stop_social_slot(root, sid)
        cfg = _load_config(root)
        before = len(cfg["accounts"])
        cfg["accounts"] = [a for a in cfg["accounts"] if not (isinstance(a, dict) and _sanitize_slot_id(a.get("name", "")) == sid)]
        if len(cfg["accounts"]) == before:
            raise ValueError(f"账号 {acct_name} 不存在")
        _save_config(root, cfg)

        st_doc = _load_status_doc(root)
        st_doc["accounts"].pop(sid, None)
        _save_status_doc(root, st_doc)

        if purge:
            docker_bin = _docker_bin()
            sdir = _slot_dir(root, sid)
            if sdir.exists():
                if docker_bin:
                    subprocess.run(
                        [docker_bin, "run", "--rm", "--privileged", "--pid=host", "-v", "/:/host", "alpine:3.20", "chroot", "/host", "rm", "-rf", str(sdir)],
                        capture_output=True,
                        timeout=30,
                    )
                shutil.rmtree(sdir, ignore_errors=True)
            shutil.rmtree(_slot_vault_dir(root, sid), ignore_errors=True)
        return {"ok": True, "deleted": acct_name, "purged": purge}


def inject_social_slot_gmail(
    root: Path,
    acct_name: str,
    *,
    target_url: str = "",
    clear_others: bool = False,
) -> dict[str, Any]:
    with _SOCIAL_OP_LOCK:
        launch_res = launch_social_slot(
            root,
            acct_name,
            install_app=False,
            open_app=False,
            auto_inject_gmail=False,
        )
        sid = launch_res["slot_id"]
        serial = launch_res["adb_serial"]
        adb_bin = _adb_bin()
        if not adb_bin:
            raise RuntimeError("服务器缺少 adb")
        cfg = _load_config(root)
        entry = next((a for a in (cfg.get("accounts") or []) if isinstance(a, dict) and _sanitize_slot_id(a.get("name", "")) == sid), None)
        if not entry:
            raise ValueError(f"社交媒体账号 '{acct_name}' 不存在")
        inj = _inject_sealed_gmail_cookies_to_slot(
            root,
            adb_bin,
            serial,
            sid,
            entry,
            target_url=target_url,
            clear_others=clear_others,
        )
        return {
            "ok": True,
            "account": entry["name"],
            "slot_id": sid,
            "adb_serial": serial,
            "proxy_port": int(entry.get("proxy_port") or launch_res.get("proxy_port") or 0),
            **inj,
        }


def mutate_social_account(root: Path, acct_name: str, action: str) -> dict[str, Any]:
    act = str(action or "").strip().lower()
    if act in ("launch", "start", "open"):
        return launch_social_slot(root, acct_name, install_app=True, open_app=True)
    if act in ("inject_gmail", "inject-gmail"):
        return inject_social_slot_gmail(root, acct_name)
    if act in ("freeze", "pause"):
        return freeze_social_slot(root, acct_name)
    if act in ("unfreeze", "unpause", "resume"):
        return unfreeze_social_slot(root, acct_name, open_app=True)
    if act in ("stop", "archive"):
        return stop_social_slot(root, acct_name)
    if act == "snapshot":
        return snapshot_social_slot(root, acct_name)
    if act == "restore":
        return restore_social_slot(root, acct_name)
    if act in ("check", "probe", "reset"):
        return check_social_slot_health(root, acct_name)
    if act == "disable":
        cfg = _load_config(root)
        sid = _sanitize_slot_id(acct_name)
        for a in cfg["accounts"]:
            if isinstance(a, dict) and _sanitize_slot_id(a.get("name", "")) == sid:
                a["enabled"] = False
        _save_config(root, cfg)
        stop_social_slot(root, sid)
        return {"ok": True, "account": acct_name, "enabled": False}
    if act == "enable":
        cfg = _load_config(root)
        sid = _sanitize_slot_id(acct_name)
        for a in cfg["accounts"]:
            if isinstance(a, dict) and _sanitize_slot_id(a.get("name", "")) == sid:
                a["enabled"] = True
        _save_config(root, cfg)
        return {"ok": True, "account": acct_name, "enabled": True}
    raise ValueError(f"Unsupported social-mobile action: {action}")


def read_social_pool_detail(
    root: Path,
    *,
    probe: bool = True,
    lite: bool = False,
    include_seal: bool = True,
) -> dict[str, Any]:
    cfg = _load_config(root)
    st_doc = _load_status_doc(root)
    st_accts = st_doc.get("accounts") or {}
    policy = load_social_policy(root)
    docker_bin = _docker_bin()
    base_ready = (golden_base_dir(root) / "system").is_dir()

    rows: list[dict[str, Any]] = []
    hot_count = 0
    warm_count = 0
    cold_count = 0
    total_mem_mb = 0
    total_disk_mb = 0.0
    sealed_count = 0

    for a in cfg.get("accounts") or []:
        if not isinstance(a, dict) or not a.get("name"):
            continue
        name = str(a["name"])
        sid = _sanitize_slot_id(name)
        enabled = bool(a.get("enabled", True))
        rec_st = st_accts.get(sid) or {}
        cstate = _inspect_container_sync(docker_bin, _container_name(sid)) if not lite else {
            "exists": False, "running": False, "paused": False, "status": str(rec_st.get("container_state") or "stopped"), "memory_mb": 0, "anon_mb": 0,
        }
        if cstate["running"]:
            hot_count += 1
        elif cstate["paused"]:
            warm_count += 1
        else:
            cold_count += 1
        total_mem_mb += int(cstate.get("memory_mb") or 0)

        snap = _load_snapshot_meta(root, sid) if (include_seal and not lite) else {"snapshot_exists": bool(a.get("sealed")), "snapshot_mb": 0.0}
        upper_mb = _dir_size_mb(_slot_dir(root, sid) / "upper") if not lite else 0.0
        total_disk_mb += upper_mb

        creds = load_social_credentials(root, sid) if not lite else {}
        dev_prof = _load_json(_slot_vault_dir(root, sid) / "device_profile.json", {})
        if not isinstance(dev_prof, dict):
            dev_prof = {}

        is_sealed = bool(snap.get("snapshot_exists") or a.get("sealed"))
        if is_sealed:
            sealed_count += 1

        proxy_port = int(a.get("proxy_port") or 0)
        proxy_live = _tcp_listening("127.0.0.1", proxy_port) if (probe and not lite and proxy_port > 0) else (proxy_port > 0)
        if not enabled:
            row_status = "disabled"
        elif cstate["running"] or cstate["paused"] or is_sealed or upper_mb > 0.1 or proxy_live:
            row_status = "ok"
        else:
            row_status = "needs_relogin"

        plat = str(a.get("platform") or "multi")
        pmeta = SOCIAL_PLATFORMS.get(plat) or SOCIAL_PLATFORMS["multi"]
        detail_txt = str(rec_st.get("detail") or "")
        if cstate["running"]:
            detail_txt = f"热态在线 · {cstate['anon_mb'] or cstate['memory_mb']}MB · 端口 :{proxy_port}"
        elif cstate["paused"]:
            detail_txt = f"温态冻结 (0% CPU · {cstate['anon_mb'] or cstate['memory_mb']}MB) · 端口 :{proxy_port}"
        elif not detail_txt:
            detail_txt = f"冷态固化 (0MB 内存 · 增量 {upper_mb}MB) · 端口 :{proxy_port}"

        row_group = "disabled" if not enabled else ("valid" if row_status == "ok" else "invalid")
        dev_model = str(a.get("device_model") or dev_prof.get("model") or "SM-S918B")
        rows.append({
            "name": name,
            "slot_id": sid,
            "enabled": enabled,
            "usable": enabled and row_status == "ok",
            "status": row_status,
            "group": row_group,
            "mode": "redroid+overlayfs",
            "plan": str(a.get("platform_label") or pmeta["label"]),
            "model": dev_model,
            "email": str(a.get("email") or creds.get("email") or "-"),
            "phone": str(a.get("phone") or creds.get("phone") or ""),
            "handle": str(a.get("handle") or creds.get("handle") or ""),
            "platform": plat,
            "platform_label": str(a.get("platform_label") or pmeta["label"]),
            "package": str(a.get("package") or pmeta["package"]),
            "adb_port": int(a.get("adb_port") or 0),
            "adb_serial": f"127.0.0.1:{int(a.get('adb_port') or 0)}" if a.get("adb_port") else "",
            "proxy_port": proxy_port,
            "proxy_node": str(a.get("proxy_node") or ""),
            "exit_ip": str(rec_st.get("exit_ip") or ""),
            "container_name": _container_name(sid),
            "container_state": cstate["status"],
            "memory_mb": int(cstate.get("memory_mb") or 0),
            "anon_mb": int(cstate.get("anon_mb") or 0),
            "upper_mb": upper_mb,
            "device_model": str(a.get("device_model") or dev_prof.get("model") or "SM-S918B"),
            "device_brand": str(dev_prof.get("brand") or "samsung"),
            "device_serial": str(a.get("device_serial") or dev_prof.get("serialno") or ""),
            "sealed": is_sealed,
            "snapshot_mb": float(snap.get("snapshot_mb") or 0.0),
            "last_snapshot_at": int(snap.get("snapshot_at") or a.get("last_snapshot_at") or 0),
            "has_password": bool(creds.get("password")),
            "has_totp": bool(creds.get("totp_secret")),
            "gmail_source": str(a.get("gmail_source") or ""),
            "sealed_gmail_canonical": str(a.get("sealed_gmail_canonical") or ""),
            "gmail_injected": bool(a.get("gmail_injected")),
            "gmail_pending_inject": bool(a.get("gmail_pending_inject")),
            "gmail_cookie_count": int(a.get("gmail_cookie_count") or 0),
            "gmail_injected_at": int(a.get("gmail_injected_at") or 0),
            "detail": detail_txt,
            "note": str(a.get("note") or ""),
            "last_ok": int(rec_st.get("last_ok") or a.get("last_active_at") or 0),
            "remote_target": f"emulator:{sid}",
        })

    ok_cnt = sum(1 for r in rows if r["status"] == "ok" and r["enabled"])
    disabled_cnt = sum(1 for r in rows if not r["enabled"])
    invalid_cnt = max(0, len(rows) - ok_cnt - disabled_cnt)
    summary = {
        "total": len(rows),
        "ok": ok_cnt,
        "valid": ok_cnt,
        "cooldown": 0,
        "limited": 0,
        "invalid": invalid_cnt,
        "invalid_group": invalid_cnt,
        "disabled": disabled_cnt,
        "usable": ok_cnt,
    }
    _sm_active = next((r["name"] for r in rows if r.get("container_state") == "running"), "")
    for _r in rows:
        _is_run = _r.get("container_state") == "running"
        _r["server_active"] = _is_run
        _r["active"] = bool(_sm_active and _r.get("name") == _sm_active)
    return {
        "pool": POOL_NAME,
        "label": "社交媒体手机池 (Redroid 隔离)",
        "kind": "mobile+overlay",
        "unit": "docker-redroid",
        "active": _sm_active,
        "summary": summary,
        "policy": policy,
        "editable_policy_fields": ["max_hot", "max_warm", "gpu_mode", "fps"],
        "forbidden_cmds": [],
        "accounts": rows,
        "extra": {
            "social_runtime": {
                "base_ready": base_ready,
                "base_dir": str(golden_base_dir(root)),
                "image": DEFAULT_SOCIAL_IMAGE,
                "tproxy_ready": DEFAULT_TPROXY_BIN.is_file(),
                "hot_count": hot_count,
                "warm_count": warm_count,
                "cold_count": cold_count,
                "sealed_count": sealed_count,
                "total_mem_mb": total_mem_mb,
                "total_disk_mb": round(total_disk_mb, 1),
                "max_hot": policy["max_hot"],
                "max_warm": policy["max_warm"],
                "gpu_mode": policy["gpu_mode"],
            },
            "platforms": [
                {
                    "id": pid,
                    "label": meta["label"],
                    "package": meta["package"],
                    "apk_cached": bool(_resolve_apk_files_for_platform(pid)),
                }
                for pid, meta in SOCIAL_PLATFORMS.items()
            ],
            "device_templates": list(DEVICE_TEMPLATES.values()),
        },
    }


def resolve_slot_adb_serial(root: Path, target_or_slot: str) -> tuple[str, str, dict[str, Any]]:
    raw = str(target_or_slot or "").strip()
    if raw.startswith("emulator:"):
        raw = raw.split(":", 1)[1].strip()
    sid = _sanitize_slot_id(raw)
    cfg = _load_config(root)
    entry = next((a for a in (cfg.get("accounts") or []) if isinstance(a, dict) and _sanitize_slot_id(a.get("name", "")) == sid), None)
    if not entry:
        raise RuntimeError(f"未找到社媒手机槽位: {raw}")
    adb_port = int(entry.get("adb_port") or 0)
    if adb_port <= 0:
        raise RuntimeError(f"社媒手机槽位 {raw} 未分配 ADB 端口")
    serial = f"127.0.0.1:{adb_port}"
    return serial, sid, entry


def list_active_emulator_targets(root: Path) -> list[dict[str, Any]]:
    cfg = _load_config(root)
    docker_bin = _docker_bin()
    out: list[dict[str, Any]] = []
    for a in cfg.get("accounts") or []:
        if not isinstance(a, dict) or not a.get("name"):
            continue
        sid = _sanitize_slot_id(a["name"])
        cstate = _inspect_container_sync(docker_bin, _container_name(sid))
        if cstate["running"] or cstate["paused"]:
            out.append({
                "target": f"emulator:{sid}",
                "slot_id": sid,
                "name": a["name"],
                "platform": a.get("platform") or "multi",
                "platform_label": a.get("platform_label") or "",
                "handle": a.get("handle") or "",
                "proxy_port": int(a.get("proxy_port") or 0),
                "adb_port": int(a.get("adb_port") or 0),
                "container_state": cstate["status"],
                "memory_mb": int(cstate.get("memory_mb") or 0),
            })
    return out


def discover_local_social_accounts(root: Path) -> dict[str, Any]:
    """Scan local scattered social account configs for one-click onboarding into isolated social-mobile slots."""
    home = Path.home()
    found: list[dict[str, Any]] = []
    cfg = _load_config(root)
    existing_keys = {
        (str(a.get("platform") or ""), str(a.get("handle") or a.get("email") or a.get("name") or "").lower())
        for a in (cfg.get("accounts") or [])
        if isinstance(a, dict)
    }

    def _add_item(plat: str, handle: str, email: str = "", phone: str = "", password: str = "", source: str = "") -> None:
        key = (plat, str(handle or email).lower())
        found.append({
            "platform": plat,
            "platform_label": (SOCIAL_PLATFORMS.get(plat) or {}).get("label", plat),
            "handle": handle,
            "email": email,
            "phone": phone,
            "has_password": bool(password),
            "password": password,
            "source": source,
            "already_imported": key in existing_keys,
        })

    # 1. ~/.tiktok-accounts/accounts.json
    tt_p = home / ".tiktok-accounts/accounts.json"
    if tt_p.is_file():
        doc = _load_json(tt_p, {})
        items = doc.get("accounts") if isinstance(doc, dict) else (doc if isinstance(doc, list) else [])
        for it in (items or []):
            if isinstance(it, dict):
                _add_item("tiktok", str(it.get("username") or it.get("handle") or it.get("name") or ""), str(it.get("email") or ""), str(it.get("phone") or ""), str(it.get("password") or ""), "~/.tiktok-accounts")

    # 2. ~/.douyin-accounts/accounts.json
    dy_p = home / ".douyin-accounts/accounts.json"
    if dy_p.is_file():
        doc = _load_json(dy_p, {})
        items = doc.get("accounts") if isinstance(doc, dict) else (doc if isinstance(doc, list) else [])
        for it in (items or []):
            if isinstance(it, dict):
                _add_item("douyin", str(it.get("nickname") or it.get("username") or it.get("name") or ""), "", str(it.get("phone") or ""), "", "~/.douyin-accounts")

    # 3. ~/.x-auto-publish/accounts.json
    x_p = home / ".x-auto-publish/accounts.json"
    if x_p.is_file():
        doc = _load_json(x_p, {})
        items = doc.get("accounts") if isinstance(doc, dict) else (doc if isinstance(doc, list) else [])
        for it in (items or []):
            if isinstance(it, dict):
                _add_item("x", str(it.get("username") or it.get("handle") or it.get("name") or ""), str(it.get("email") or ""), "", str(it.get("password") or ""), "~/.x-auto-publish")

    # 4. ~/.ai-social-mcp profile directories
    asm_dir = home / ".ai-social-mcp"
    if asm_dir.is_dir():
        for sub in sorted(asm_dir.iterdir()):
            if sub.is_dir() and sub.name.endswith("-profile"):
                plat_raw = sub.name[:-8].lower()
                plat_map = {"x": "x", "xhs": "xiaohongshu", "xiaohongshu": "xiaohongshu", "douyin": "douyin", "reddit": "reddit", "youtube": "youtube"}
                plat = plat_map.get(plat_raw, "multi")
                _add_item(plat, f"{plat_raw}_chrome", "", "", "", f"~/.ai-social-mcp/{sub.name}")

    safe_items = []
    for it in found:
        copy_it = dict(it)
        copy_it.pop("password", None)
        safe_items.append(copy_it)
    return {"ok": True, "items": safe_items, "raw_items": found, "count": len(safe_items)}


def import_local_social_accounts(root: Path, selections: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    disc = discover_local_social_accounts(root)
    raw = disc["raw_items"]
    wanted = selections if selections else [x for x in raw if not x.get("already_imported")]
    imported: list[str] = []
    skipped: list[str] = []
    for w in wanted:
        plat = str(w.get("platform") or "multi")
        handle = str(w.get("handle") or "").strip()
        email = str(w.get("email") or "").strip()
        match = next((r for r in raw if r["platform"] == plat and (r["handle"] == handle or (email and r["email"] == email))), None)
        pw = str(w.get("password") or (match or {}).get("password") or "")
        ph = str(w.get("phone") or (match or {}).get("phone") or "")
        src = str(w.get("source") or (match or {}).get("source") or "local_import")
        try:
            res = add_social_account(
                root,
                platform=plat,
                handle=handle,
                email=email,
                phone=ph,
                password=pw,
                note=f"导入自 {src}",
            )
            imported.append(res["account"]["name"])
        except ValueError:
            skipped.append(f"{plat}:{handle or email}")
    return {"ok": True, "imported": imported, "skipped": skipped, "count": len(imported)}

def import_sealed_gmails_to_social_pool(
    root: Path,
    *,
    emails: list[str] | None = None,
    accounts: list[str] | None = None,
    platform: str = "youtube",
    device_template: str = "",
    custom_package: str = "",
    only_sealed: bool = True,
    launch_and_inject: bool = False,
    skip_existing: bool = True,
) -> dict[str, Any]:
    """Import sealed Gmail accounts from Email Directory / Master Vault into isolated social-mobile slots."""
    plat = str(platform or "youtube").strip().lower()
    if plat not in SOCIAL_PLATFORMS:
        plat = "multi"
    pmeta = SOCIAL_PLATFORMS[plat]
    in_tmp = _is_temp_root(root)

    gmail_rows: dict[str, dict[str, Any]] = {}
    try:
        import email_directory as _ed  # type: ignore
        ed_res = _ed.list_email_directory(root, scope="all")
        for row in ed_res.get("emails") or []:
            if not isinstance(row, dict) or row.get("provider") != "gmail":
                continue
            ce = str(row.get("canonical_email") or "").strip().lower()
            if ce:
                gmail_rows[ce] = row
    except Exception:
        pass
    try:
        for vsum in gsv.list_vault_accounts_summary(root):
            em = str(vsum.get("email") or vsum.get("canonical_email") or "").strip().lower()
            if "@" not in em:
                continue
            ce, _ = gsv.canonical_email(em)
            if ce and ce not in gmail_rows:
                gmail_rows[ce] = {"canonical_email": ce, "display_email": em, "provider": "gmail", "gmail_session": vsum}
    except Exception:
        pass

    requested_list = [str(e).strip() for e in (emails or []) if str(e).strip() and "@" in str(e)]
    if requested_list:
        candidate_emails: list[tuple[str, str]] = []
        seen_ce: set[str] = set()
        for raw_e in requested_list:
            ce, _ = gsv.canonical_email(raw_e)
            if not ce or ce in seen_ce:
                continue
            seen_ce.add(ce)
            row = gmail_rows.get(ce) or {}
            disp = str(row.get("display_email") or raw_e).strip()
            candidate_emails.append((ce, disp))
    else:
        candidate_emails = []
        for ce, row in sorted(gmail_rows.items()):
            seal = row.get("gmail_session") or row.get("seal_status") or {}
            lvl = str(seal.get("seal_level") or seal.get("level") or "")
            if only_sealed and lvl != "sealed":
                cks_probe, _ = gsv.load_master_vault_cookies(root, ce)
                if not (cks_probe and gsv.summarize_google_cookies(cks_probe).get("valid_auth")):
                    continue
            candidate_emails.append((ce, str(row.get("display_email") or ce).strip()))

    target_slots = [str(x).strip() for x in (accounts or []) if str(x).strip()]

    try:
        import cred_lookup as _cl  # type: ignore
    except Exception:
        _cl = None

    def _lookup_creds(ce: str) -> dict[str, Any]:
        out: dict[str, Any] = {}
        if _cl is not None:
            try:
                res_c = _cl.load_credentials_for_account(root, email=ce)
                if isinstance(res_c, dict):
                    out.update(res_c)
            except Exception:
                pass
        return out

    def _resolve_proxy(ce: str) -> tuple[int, str]:
        prefer_us = plat in ("youtube", "reddit", "x", "tiktok", "instagram", "facebook", "multi")
        try:
            pin = gsv.ensure_live_proxy_for_email(root, ce, prefer_us=prefer_us, check_connectivity=(not in_tmp))
            pp = int(pin.get("proxy_port") or 0)
            pn = str(pin.get("proxy_node") or "")
            if pp > 0:
                return pp, pn
        except Exception:
            pass
        try:
            pin2 = gsv.resolve_pinned_proxy(root, ce, auto_assign=False)
            pp2 = int(pin2.get("proxy_port") or 0)
            pn2 = str(pin2.get("proxy_node") or "")
            if pp2 > 0:
                return pp2, pn2
        except Exception:
            pass
        return 0, ""

    imported: list[str] = []
    skipped: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    injected: list[str] = []
    results: list[dict[str, Any]] = []

    if len(target_slots) == 1 and len(candidate_emails) == 1:
        slot_raw = target_slots[0]
        ce, disp_em = candidate_emails[0]
        row_meta = gmail_rows.get(ce) or {}
        seal = row_meta.get("gmail_session") or row_meta.get("seal_status") or {}
        lvl = str(seal.get("seal_level") or seal.get("level") or "")
        cks, _vault_meta = gsv.load_master_vault_cookies(root, ce)
        has_auth_cks = bool(cks and gsv.summarize_google_cookies(cks).get("valid_auth"))
        if only_sealed and lvl != "sealed" and not has_auth_cks:
            msg = f"邮箱 {disp_em} 尚未永久固化且 Master Vault 无有效 Google 会话"
            failed.append({"email": ce, "slot": slot_raw, "reason": msg})
            return {"ok": True, "platform": plat, "platform_label": pmeta["label"], "imported": [], "skipped": [], "failed": failed, "injected": [], "count": 0, "results": failed}
        pp, pn = _resolve_proxy(ce)
        cr = _lookup_creds(ce)
        sid = _sanitize_slot_id(slot_raw)
        with _SOCIAL_OP_LOCK:
            cfg = _load_config(root)
            entry = next((a for a in (cfg.get("accounts") or []) if isinstance(a, dict) and _sanitize_slot_id(a.get("name", "")) == sid), None)
            if not entry:
                raise ValueError(f"社交媒体槽位 '{slot_raw}' 不存在")
            if pp <= 0:
                pp, pn = _allocate_proxy_port(root, cfg, email=disp_em)
            entry["email"] = disp_em
            entry["proxy_port"] = pp
            if pn:
                entry["proxy_node"] = pn
            entry["gmail_source"] = "sealed_vault"
            entry["sealed_gmail_canonical"] = ce
            entry["gmail_pending_inject"] = bool(cks)
            entry["gmail_injected"] = False
            entry["gmail_cookie_count"] = len(cks)
            _save_config(root, cfg)
            update_social_credentials(root, sid, {
                "email": disp_em,
                "phone": str(cr.get("phone") or row_meta.get("phone") or ""),
                "password": str(cr.get("password") or ""),
                "totp_secret": str(cr.get("totp_secret") or ""),
                "recovery_email": str(cr.get("recovery_email") or ""),
            })
            _update_slot_status(
                root,
                sid,
                state="ok",
                detail=f"已绑定固化 Gmail ({len(cks)} Cookie · 端口 :{pp} · 待启动注入)",
            )
            imported.append(entry["name"])
            row_res = {"ok": True, "email": ce, "slot": entry["name"], "platform": plat, "proxy_port": pp, "cookie_count": len(cks), "injected": False}
            if launch_and_inject:
                try:
                    lres = launch_social_slot(root, entry["name"], install_app=True, open_app=True, auto_inject_gmail=True)
                    if lres.get("gmail_injected"):
                        injected.append(entry["name"])
                        row_res["injected"] = True
                except Exception as exc:
                    row_res["inject_error"] = str(exc)
            results.append(row_res)
        return {
            "ok": True,
            "platform": plat,
            "platform_label": pmeta["label"],
            "imported": imported,
            "skipped": skipped,
            "failed": failed,
            "injected": injected,
            "count": len(imported),
            "results": results,
        }

    for ce, disp_em in candidate_emails:
        cfg_cur = _load_config(root)
        existing_same = None
        for a in cfg_cur.get("accounts") or []:
            if not isinstance(a, dict) or not a.get("name"):
                continue
            if str(a.get("platform") or "").strip().lower() != plat:
                continue
            a_em = str(a.get("email") or a.get("sealed_gmail_canonical") or "").strip()
            a_ce, _ = gsv.canonical_email(a_em)
            if a_ce and a_ce == ce:
                existing_same = a
                break
        if existing_same is not None and skip_existing:
            msg = f"该平台 ({pmeta['label']}) 已存在该邮箱槽位: {existing_same['name']}"
            skipped.append({"email": ce, "slot": existing_same["name"], "reason": msg})
            results.append({"ok": True, "skipped": True, "email": ce, "slot": existing_same["name"], "platform": plat, "reason": msg})
            continue

        row_meta = gmail_rows.get(ce) or {}
        seal = row_meta.get("gmail_session") or row_meta.get("seal_status") or {}
        lvl = str(seal.get("seal_level") or seal.get("level") or "")
        cks, _vault_meta = gsv.load_master_vault_cookies(root, ce)
        has_auth_cks = bool(cks and gsv.summarize_google_cookies(cks).get("valid_auth"))
        if only_sealed and lvl != "sealed" and not has_auth_cks:
            msg = f"邮箱 {disp_em} 尚未永久固化且 Master Vault 无有效 Google 会话"
            failed.append({"email": ce, "reason": msg})
            results.append({"ok": False, "email": ce, "platform": plat, "reason": msg})
            continue

        cr = _lookup_creds(ce)
        pp, pn = _resolve_proxy(ce)
        try:
            add_res = add_social_account(
                root,
                platform=plat,
                handle=disp_em.split("@", 1)[0],
                email=disp_em,
                phone=str(cr.get("phone") or row_meta.get("phone") or ""),
                password=str(cr.get("password") or ""),
                totp_secret=str(cr.get("totp_secret") or ""),
                note=f"导入自已固化 Gmail ({disp_em})",
                proxy_port=pp,
                proxy_node=pn,
                device_template=device_template,
                custom_package=custom_package,
            )
            acct_entry = add_res["account"]
            acct_name = acct_entry["name"]
            sid = _sanitize_slot_id(acct_name)
            if cr.get("recovery_email"):
                update_social_credentials(root, sid, {"recovery_email": str(cr["recovery_email"])})
            with _SOCIAL_OP_LOCK:
                cfg2 = _load_config(root)
                for a in cfg2.get("accounts") or []:
                    if isinstance(a, dict) and _sanitize_slot_id(a.get("name", "")) == sid:
                        a["gmail_source"] = "sealed_vault"
                        a["sealed_gmail_canonical"] = ce
                        a["gmail_pending_inject"] = bool(cks)
                        a["gmail_injected"] = False
                        a["gmail_cookie_count"] = len(cks)
                        break
                _save_config(root, cfg2)
            actual_port = int(acct_entry.get("proxy_port") or pp or 0)
            _update_slot_status(
                root,
                sid,
                state="ok",
                detail=(f"已绑定固化 Gmail ({len(cks)} Cookie · 端口 :{actual_port} · 待启动注入)" if cks else f"已绑定固化 Gmail (端口 :{actual_port})"),
                container_state="stopped",
            )
            imported.append(acct_name)
            row_res: dict[str, Any] = {
                "ok": True,
                "email": ce,
                "slot": acct_name,
                "platform": plat,
                "proxy_port": actual_port,
                "cookie_count": len(cks),
                "injected": False,
            }
            if launch_and_inject:
                try:
                    lres = launch_social_slot(root, acct_name, install_app=True, open_app=True, auto_inject_gmail=True)
                    if lres.get("gmail_injected"):
                        injected.append(acct_name)
                        row_res["injected"] = True
                    elif lres.get("gmail_inject_warning"):
                        row_res["inject_error"] = lres["gmail_inject_warning"]
                except Exception as exc:
                    row_res["inject_error"] = str(exc)
            results.append(row_res)
        except Exception as exc:
            failed.append({"email": ce, "reason": str(exc)})
            results.append({"ok": False, "email": ce, "platform": plat, "reason": str(exc)})

    return {
        "ok": True,
        "platform": plat,
        "platform_label": pmeta["label"],
        "imported": imported,
        "skipped": skipped,
        "failed": failed,
        "injected": injected,
        "count": len(imported),
        "results": results,
    }
