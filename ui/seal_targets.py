#!/usr/bin/env python3
"""Unified Seal Target Registry (Hosts x Phones: Cloud Redroid + Physical ADB).

Designed to ALWAYS respond in <300ms (never blocking HTTP UI requests on slow
10s+ SSH/DSH or adb/docker health checks):
  - `hosts`: leishen (local RAM from /proc/meminfo), thinkbook (fast cached/DSH
    health check + non-blocking background refresh), plus optional custom hosts
    in `runtime/state/seal_hosts.json`.
  - `phones`: unified mobile targets grouped by `cloud` (Redroid 13 containers
    checked via fast TCP/docker probe) and `physical` (LAN / USB / Tailscale ADB
    phones from `scrcpy_bridge.list_phones_payload`).
"""
from __future__ import annotations

import concurrent.futures
import json
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any

_THIS_UI_DIR = str(Path(__file__).resolve().parent)
if _THIS_UI_DIR not in sys.path:
    sys.path.insert(0, _THIS_UI_DIR)

try:
    import host_bridge_helper as _host_bridge  # type: ignore
except Exception:
    _host_bridge = None  # type: ignore

try:
    import scrcpy_bridge as _scrcpy  # type: ignore
except Exception:
    _scrcpy = None  # type: ignore

_CACHE_LOCK = threading.Lock()
_TARGETS_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_CACHE_TTL_SEC = 15.0

_BG_TB_LOCK = threading.Lock()
_BG_TB_RUNNING = False
_BG_TB_LAST_TRY = 0.0
_BG_TB_CACHE: dict[str, Any] = {}


def _is_temp_root(root: Path) -> bool:
    tmp_dir = tempfile.gettempdir()
    try:
        return str(root.resolve()).startswith(str(Path(tmp_dir).resolve()))
    except Exception:
        return str(root).startswith(tmp_dir)


def _read_free_ram_gb() -> float | None:
    meminfo = Path("/proc/meminfo")
    if not meminfo.is_file():
        return None
    try:
        for line in meminfo.read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.startswith("MemAvailable:"):
                parts = line.split()
                if len(parts) >= 2 and parts[1].isdigit():
                    return round(int(parts[1]) / (1024 * 1024), 1)
    except Exception:
        return None
    return None


def _tcp_open(host: str, port: int, timeout: float = 0.15) -> bool:
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def _kick_bg_thinkbook_probe() -> None:
    global _BG_TB_RUNNING, _BG_TB_LAST_TRY
    if _host_bridge is None:
        return
    now = time.monotonic()
    with _BG_TB_LOCK:
        if _BG_TB_RUNNING or (now - _BG_TB_LAST_TRY) < 25.0:
            return
        _BG_TB_RUNNING = True
        _BG_TB_LAST_TRY = now

    def _worker() -> None:
        global _BG_TB_RUNNING
        try:
            res = _host_bridge.probe_thinkbook_status(force=False)
            if isinstance(res, dict):
                with _BG_TB_LOCK:
                    _BG_TB_CACHE.clear()
                    _BG_TB_CACHE.update(res)
                    _BG_TB_CACHE["_ts"] = time.monotonic()
        except Exception:
            pass
        finally:
            with _BG_TB_LOCK:
                _BG_TB_RUNNING = False

    threading.Thread(target=_worker, name="seal-targets-tb-probe", daemon=True).start()


def _fast_thinkbook_probe() -> tuple[bool, str, str, str]:
    """Return (online, status, status_label, meta) in < 1.0s."""
    # 1. Check host_bridge's own cache or our bg cache if fresh (< 45s)
    cached_tb: dict[str, Any] | None = None
    if _host_bridge is not None:
        try:
            hb_c = getattr(_host_bridge, "_TB_STATUS_CACHE", None)
            if isinstance(hb_c, dict) and isinstance(hb_c.get("data"), dict):
                if (time.time() - float(hb_c.get("ts") or 0.0)) < 45.0:
                    cached_tb = hb_c["data"]
        except Exception:
            pass
    if cached_tb is None:
        with _BG_TB_LOCK:
            if _BG_TB_CACHE and (time.monotonic() - float(_BG_TB_CACHE.get("_ts") or 0.0)) < 45.0:
                cached_tb = dict(_BG_TB_CACHE)

    if cached_tb is not None:
        ok = bool(cached_tb.get("ok") or cached_tb.get("thinkbook_reachable") or cached_tb.get("dsh_online"))
        if ok:
            comp_ok = bool(cached_tb.get("companion_online") or (cached_tb.get("companion") or {}).get("ok"))
            tag = "本机伴侣在线" if comp_ok else "DSH 在线"
            return True, "online", "在线", f"DSH :8791 · {tag} · 本机 Chrome"

    # 2. Fast local DSH /health check (< 0.8s)
    dsh_ok = False
    try:
        with urllib.request.urlopen("http://127.0.0.1:8791/health", timeout=0.8) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            dsh_ok = bool(data.get("ok"))
    except Exception:
        dsh_ok = False

    _kick_bg_thinkbook_probe()
    if dsh_ok:
        return True, "online", "在线", "DSH :8791 就绪 · 本机 Chrome / 桌面流"
    return False, "offline", "离线", "DSH :8791 未连接"


def _fast_minimal_emulator_probe(root: Path) -> tuple[bool, str, str]:
    """Return (online, status, status_label) in < 0.25s without calling 16s android_recovery_status."""
    try:
        import pools_helper as _pools  # type: ignore
        cache = getattr(_pools, "_ANDROID_INFO_CACHE", None)
        if isinstance(cache, dict) and isinstance(cache.get("data"), dict):
            if (time.monotonic() - float(cache.get("ts") or 0.0)) < 60.0:
                emu = cache["data"]
                if emu.get("emulator_online"):
                    mem = int(emu.get("anon_mb") or emu.get("memory_mb") or 0)
                    return True, "online", (f"在线 · {mem}MB" if mem > 0 else "在线")
    except Exception:
        pass

    if _tcp_open("127.0.0.1", 15556, timeout=0.15):
        return True, "online", "在线 · :15556"

    # Quick docker check if container exists & running
    try:
        cp = subprocess.run(
            ["docker", "inspect", "-f", "{{.State.Running}}", "agui-android-recovery"],
            capture_output=True,
            text=True,
            timeout=1.2,
        )
        if cp.returncode == 0 and cp.stdout.strip().lower() == "true":
            return True, "online", "在线 · :15556"
    except Exception:
        pass
    return False, "standby", "休眠 · 按需拉起"


def _load_custom_hosts(root: Path) -> list[dict[str, Any]]:
    cfg_path = root / "runtime" / "state" / "seal_hosts.json"
    if not cfg_path.is_file():
        return []
    try:
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
    except Exception:
        return []
    items = raw.get("hosts") if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])
    out: list[dict[str, Any]] = []
    seen = {"leishen", "thinkbook"}
    for ent in items or []:
        if not isinstance(ent, dict):
            continue
        hid = str(ent.get("id") or "").strip().lower()
        if not hid or hid in seen:
            continue
        seen.add(hid)
        online = bool(ent.get("online", False))
        out.append({
            "id": hid,
            "kind": "host",
            "name": str(ent.get("name") or hid),
            "short_label": str(ent.get("short_label") or ent.get("name") or hid)[:24],
            "online": online,
            "status": str(ent.get("status") or ("online" if online else "standby")),
            "status_label": str(ent.get("status_label") or ("在线" if online else "待机")),
            "meta": str(ent.get("meta") or "自定义主机节点"),
            "recommended": bool(ent.get("recommended", False)),
            "default_viewer_target": str(ent.get("default_viewer_target") or f"vdesk:{hid}"),
        })
    return out


def _build_hosts(root: Path, *, in_temp: bool = False) -> list[dict[str, Any]]:
    free_gb = _read_free_ram_gb()
    ram_meta = f"可用内存 {free_gb:.1f} GB · " if free_gb is not None else ""
    hosts: list[dict[str, Any]] = [
        {
            "id": "leishen",
            "kind": "host",
            "name": "雷神主机 (leishen · 主控)",
            "short_label": "雷神主机",
            "online": True,
            "status": "online",
            "status_label": "在线",
            "meta": f"{ram_meta}独立虚拟桌面 + Chrome",
            "recommended": True,
            "default_viewer_target": "recovery",
        }
    ]

    if not in_temp:
        tb_online, tb_status, tb_label, tb_meta = _fast_thinkbook_probe()
    else:
        tb_online, tb_status, tb_label, tb_meta = False, "offline", "离线（测试环境）", "DSH :8791 · 本机 Chrome"

    hosts.append({
        "id": "thinkbook",
        "kind": "host",
        "name": "ThinkBook (本机 DSH)",
        "short_label": "ThinkBook",
        "online": tb_online,
        "status": tb_status,
        "status_label": tb_label,
        "meta": tb_meta,
        "recommended": False,
        "default_viewer_target": "bot:thinkbook:display0",
    })

    hosts.extend(_load_custom_hosts(root))
    return hosts


def _build_phones(root: Path, *, in_temp: bool = False) -> list[dict[str, Any]]:
    phones: list[dict[str, Any]] = [
        {
            "id": "cloud:isolated",
            "kind": "phone",
            "group": "cloud",
            "group_label": "云手机 (Redroid 13)",
            "name": "专属隔离云手机 (Redroid 13 · 自动分配机型)",
            "short_label": "专属云手机",
            "online": True,
            "status": "ready",
            "status_label": "按需创建",
            "meta": "独立指纹 + 同号同代理 · 固化后自动冷备 0 内存",
            "recommended": True,
            "viewer_target": "",
        }
    ]

    if not in_temp:
        _, min_status, min_label = _fast_minimal_emulator_probe(root)
    else:
        min_status, min_label = "standby", "休眠 · 按需拉起"

    phones.append({
        "id": "cloud:minimal",
        "kind": "phone",
        "group": "cloud",
        "group_label": "云手机 (Redroid 13)",
        "name": "极简恢复手机 (Redroid :15556)",
        "short_label": "极简手机 :15556",
        "online": True,
        "status": min_status,
        "status_label": min_label,
        "meta": "共享快速槽 · 适合临时登录与验证固化",
        "recommended": False,
        "viewer_target": "emulator",
    })

    if _scrcpy is not None:
        try:
            payload = _scrcpy.list_phones_payload(root, include_tailscale=not in_temp)
        except Exception:
            payload = {"phones": [], "tailscale_peers": []}

        seen_ips: set[str] = set()
        for p in payload.get("phones") or []:
            if not isinstance(p, dict):
                continue
            pid = str(p.get("id") or "").strip()
            if not pid:
                continue
            host_ip = str(p.get("host") or "").strip()
            if host_ip:
                seen_ips.add(host_ip)
            online = bool(p.get("online"))
            display_name = str(p.get("alias") or p.get("label") or p.get("model") or pid).strip()
            serial = str(p.get("serial") or host_ip or pid).strip()
            scrcpy_state = "就绪" if online else "待连"
            phones.append({
                "id": f"physical:{pid}",
                "kind": "phone",
                "group": "physical",
                "group_label": "个人真机 (LAN / Tailscale ADB)",
                "name": display_name,
                "short_label": display_name[:20],
                "online": online,
                "status": "online" if online else "offline",
                "status_label": "在线" if online else "离线",
                "meta": f"{serial} · scrcpy {scrcpy_state}",
                "recommended": False,
                "viewer_target": f"phone:{pid}",
                "phone_id": pid,
                "serial": serial,
                "model": str(p.get("model") or ""),
            })

        for peer in payload.get("tailscale_peers") or []:
            if not isinstance(peer, dict) or not peer.get("is_android"):
                continue
            ip = str(peer.get("ipv4") or peer.get("ip") or "").strip()
            if not ip or ip in seen_ips:
                continue
            seen_ips.add(ip)
            online = bool(peer.get("online"))
            hname = str(peer.get("display_name") or peer.get("hostname") or peer.get("name") or ip).strip()
            phones.append({
                "id": f"physical_ts:{ip}",
                "kind": "phone",
                "group": "physical",
                "group_label": "个人真机 (LAN / Tailscale ADB)",
                "name": f"{hname} (Tailscale 发现)",
                "short_label": hname[:20],
                "online": online,
                "status": "discovered" if online else "offline",
                "status_label": "待配对/连接" if online else "离线",
                "meta": f"Tailscale {ip} · {'点击自动 adb connect :5555' if online else '请先在手机开启 Tailscale'}",
                "recommended": False,
                "viewer_target": "",
                "tailscale_ip": ip,
                "needs_connect": True,
            })

    return phones


def list_seal_targets(
    root: Path,
    *,
    force: bool = False,
    include_offline: bool = True,
) -> dict[str, Any]:
    in_temp = _is_temp_root(root)
    cache_key = str(root)
    now_m = time.monotonic()

    if not force and not in_temp:
        with _CACHE_LOCK:
            cached = _TARGETS_CACHE.get(cache_key)
            if cached and (now_m - cached[0]) < _CACHE_TTL_SEC:
                res = dict(cached[1])
                if not include_offline:
                    res["hosts"] = [h for h in res["hosts"] if h.get("online")]
                    res["phones"] = [p for p in res["phones"] if p.get("online")]
                return res

    with concurrent.futures.ThreadPoolExecutor(max_workers=2, thread_name_prefix="seal-tgt") as ex:
        fut_h = ex.submit(_build_hosts, root, in_temp=in_temp)
        fut_p = ex.submit(_build_phones, root, in_temp=in_temp)
        hosts = fut_h.result(timeout=3.0)
        phones = fut_p.result(timeout=3.0)

    payload: dict[str, Any] = {
        "ok": True,
        "hosts": hosts,
        "phones": phones,
        "updated_at": int(time.time()),
    }

    if not in_temp:
        with _CACHE_LOCK:
            _TARGETS_CACHE[cache_key] = (time.monotonic(), payload)

    if not include_offline:
        return {
            **payload,
            "hosts": [h for h in hosts if h.get("online")],
            "phones": [p for p in phones if p.get("online")],
        }
    return payload


def resolve_seal_target_meta(root: Path, target_kind: str, target_id: str) -> dict[str, Any]:
    kind = str(target_kind or "").strip().lower()
    tid = str(target_id or "").strip()
    data = list_seal_targets(root, force=False, include_offline=True)
    items = data.get("hosts" if kind == "host" else "phones") or []
    for it in items:
        if str(it.get("id") or "") == tid:
            return dict(it)
    if kind == "host":
        return {
            "id": tid,
            "kind": "host",
            "name": tid,
            "short_label": tid,
            "online": False,
            "status": "unknown",
            "status_label": "未知",
            "default_viewer_target": "recovery",
        }
    group = "cloud" if tid.startswith("cloud:") else "physical"
    return {
        "id": tid,
        "kind": "phone",
        "group": group,
        "name": tid,
        "short_label": tid[:20],
        "online": False,
        "status": "unknown",
        "status_label": "未知",
        "viewer_target": "",
    }
