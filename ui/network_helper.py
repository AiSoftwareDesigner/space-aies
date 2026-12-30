#!/usr/bin/env python3
"""Pluggable Multi-Provider Network Mesh Manager for AI Group Chat.

Supports:
- Tailscale (builtin WireGuard + DERP inspection & NAT diagnostics)
- EasyTier (zero-root userspace TCP/WebSocket/QUIC mesh for UDP-blocked & CGNAT networks, x86_64/aarch64/armv7)
- Headscale / Custom Domestic DERP (Docker Compose + ACL derpMap generator)
- ZeroTier One (custom Moon & network script generator)
- WireGuard / FRP TCPMux tunnel
- User-registered custom SD-WAN / overlay plugins
"""
from __future__ import annotations

import getpass
import hashlib
import json
import os
import platform
import re
import secrets
import shutil
import socket
import struct
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any

STATE_REL = "state/network_mesh.json"
PLUGINS_DIR_REL = "state/network_plugins"
PEER_PROFILES_CONFIG_REL = "config/network_peers.json"
EASYTIER_VERSION = os.environ.get("AGUI_EASYTIER_VERSION", "v2.2.4")
EASYTIER_RPC_ADDR = os.environ.get("AGUI_EASYTIER_RPC", "127.0.0.1:15888")
EASYTIER_DEFAULT_SOCKS = int(os.environ.get("AGUI_EASYTIER_SOCKS_PORT", "15890"))
DEFAULT_PUBLIC_EASYTIER_PEER = os.environ.get("AGUI_EASYTIER_BOOTSTRAP_PEERS", "tcp://public.easytier.cn:11010")

DERP_META: dict[str, dict[str, Any]] = {
    "tok": {"city": "Tokyo · 东京", "country": "JP", "foreign": True},
    "hkg": {"city": "Hong Kong · 香港", "country": "HK", "foreign": True},
    "sin": {"city": "Singapore · 新加坡", "country": "SG", "foreign": True},
    "nue": {"city": "Nuremberg · 纽伦堡", "country": "DE", "foreign": True},
    "fra": {"city": "Frankfurt · 法兰克福", "country": "DE", "foreign": True},
    "lax": {"city": "Los Angeles · 洛杉矶", "country": "US", "foreign": True},
    "sfo": {"city": "San Francisco · 旧金山", "country": "US", "foreign": True},
    "sea": {"city": "Seattle · 西雅图", "country": "US", "foreign": True},
    "den": {"city": "Denver · 丹佛", "country": "US", "foreign": True},
    "dfw": {"city": "Dallas · 达拉斯", "country": "US", "foreign": True},
    "ord": {"city": "Chicago · 芝加哥", "country": "US", "foreign": True},
    "nyc": {"city": "New York · 纽约", "country": "US", "foreign": True},
    "iad": {"city": "Ashburn · 阿什本", "country": "US", "foreign": True},
    "mia": {"city": "Miami · 迈阿密", "country": "US", "foreign": True},
    "lhr": {"city": "London · 伦敦", "country": "GB", "foreign": True},
    "par": {"city": "Paris · 巴黎", "country": "FR", "foreign": True},
    "ams": {"city": "Amsterdam · 阿姆斯特丹", "country": "NL", "foreign": True},
    "syd": {"city": "Sydney · 悉尼", "country": "AU", "foreign": True},
    "sha": {"city": "Shanghai · 上海自建", "country": "CN", "foreign": False},
    "bjs": {"city": "Beijing · 北京自建", "country": "CN", "foreign": False},
    "can": {"city": "Guangzhou · 广州自建", "country": "CN", "foreign": False},
}

BUILTIN_PROVIDERS: list[dict[str, Any]] = [
    {
        "id": "tailscale",
        "name": "Tailscale",
        "short_label": "Tailscale",
        "category": "builtin",
        "tagline": "WireGuard 零配置 Mesh VPN（内置基础组网底座）",
        "protocols": ["WireGuard UDP", "DERP HTTPS TCP/443"],
        "china_relay_note": "官方在中国大陆境内无公共 DERP 节点；当企业防火墙封锁出站 UDP 或两端处于对称型 NAT 时，流量会回退至海外 DERP 中继（通常 200~500ms）。",
        "supports_tcp_punch": False,
        "builtin": True,
        "binaries": ["tailscale", "{home}/.local/bin/tailscale"],
        "service_unit": "tailscaled.service",
        "config_schema": [
            {"key": "login_server", "label": "自定义协调服 (Headscale URL，留空用官方)", "placeholder": "https://headscale.example.com"},
            {"key": "custom_derp_url", "label": "自建 DERP 节点地址 / 说明", "placeholder": "https://derp.example.com:8443"},
            {"key": "accept_routes", "label": "接收子网路由 (--accept-routes)", "type": "boolean", "default": True},
        ],
        "install_guide": "若宿主已安装 Tailscale 并登录（`tailscale up`），面板将自动读取实时组网节点与 DERP 链路状态。",
    },
    {
        "id": "easytier",
        "name": "EasyTier（抗 UDP 封锁 TCP 异地组网插件）",
        "short_label": "EasyTier",
        "category": "plugin",
        "tagline": "去中心化异地组网 · 原生支持免 root 用户态 TCP 隧道、子网代理 (-n) 与低延迟中继/打洞",
        "protocols": ["TCP 直连/中继", "子网路由 (-n)", "用户态 SOCKS5 (:15890)", "WebSocket / QUIC"],
        "china_relay_note": "针对企业网禁 UDP 与家庭宽带 CGNAT 场景优化：支持纯 TCP 穿透与同网段节点一跳借道，自动为每个部署实例生成独立网络名与随机密钥（x86_64 / ARM64 自适应）。",
        "supports_tcp_punch": True,
        "builtin": False,
        "binaries": ["{plugin_dir}/easytier-core", "{home}/.local/bin/easytier-core", "easytier-core"],
        "cli_binaries": ["{plugin_dir}/easytier-cli", "{home}/.local/bin/easytier-cli", "easytier-cli"],
        "service_unit": "easytier-mesh.service",
        "install_kind": "easytier_release",
        "config_schema": [
            {"key": "network_name", "label": "虚拟网络名称 (--network-name)", "placeholder": "aigc-mesh-xxxx"},
            {"key": "network_secret", "label": "网络共享密钥 (--network-secret)", "placeholder": "自动生成高强度密钥"},
            {"key": "ipv4", "label": "主控虚拟 IPv4 (-i)", "placeholder": "10.144.144.1", "default": "10.144.144.1"},
            {"key": "peers", "label": "引导/中继节点 (--peers，支持 tcp://域名或IP:11010)", "placeholder": "tcp://public.easytier.cn:11010", "default": "tcp://public.easytier.cn:11010"},
            {"key": "proxy_cidrs", "label": "导出本机局域网子网 (-n，同网设备免装直达)", "placeholder": "192.168.1.10/32"},
            {"key": "socks5_port", "label": "本地用户态 SOCKS5 接入端口 (--socks5)", "placeholder": "15890", "default": "15890"},
        ],
        "install_guide": "无需 sudo/root 权限：插件自动按当前 CPU 架构下载二进制并以用户态 systemd 服务 (`easytier-mesh.service`, `--no-tun --use-smoltcp`) 运行；其他节点支持 SSH 一键下发或单行脚本接入。",
    },
    {
        "id": "headscale-derp",
        "name": "Headscale / 自建低延迟 DERP 插件",
        "short_label": "自建DERP",
        "category": "plugin",
        "tagline": "保留现有 Tailscale 客户端，将中继切至自有云服务器（15~30ms 专线体验）",
        "protocols": ["DERP TLS TCP/443", "STUN UDP/3478"],
        "china_relay_note": "在任意公网轻量云部署 derper 容器并写入 Tailscale ACL derpMap（RegionID >= 900），即使客户端网络封禁 UDP 也能走就近 TCP 443/8443 转发。",
        "supports_tcp_punch": True,
        "builtin": False,
        "binaries": ["derper", "{plugin_dir}/derper"],
        "install_kind": "derper_manifest",
        "config_schema": [
            {"key": "derp_hostname", "label": "自建 DERP 域名或公网 IP", "placeholder": "derp.example.com 或 203.0.113.10"},
            {"key": "derp_port", "label": "HTTPS / TLS 端口 (推荐 443 或 8443)", "placeholder": "8443", "default": "8443"},
            {"key": "stun_port", "label": "STUN UDP 端口", "placeholder": "3478", "default": "3478"},
            {"key": "region_id", "label": "自定义 Region ID (>=900)", "placeholder": "901", "default": "901"},
        ],
        "install_guide": "保存参数后自动生成云主机 Docker Compose 部署文件与 Tailscale ACL `derpMap` JSON 配置。",
    },
    {
        "id": "zerotier",
        "name": "ZeroTier One",
        "short_label": "ZeroTier",
        "category": "plugin",
        "tagline": "二层虚拟以太网 SD-WAN · 支持自建 Moon 中继节点加速",
        "protocols": ["ZeroTier VL1 UDP/9993", "TCP Fallback Relay", "Custom Moon"],
        "china_relay_note": "默认 Planet 根节点位于海外，跨运营商环境建议配合自有云主机搭建 Moon 节点（`zerotier-cli orbit <moon_id>`）。",
        "supports_tcp_punch": True,
        "builtin": False,
        "binaries": ["zerotier-cli", "/usr/sbin/zerotier-cli"],
        "install_kind": "apt_or_script",
        "config_schema": [
            {"key": "network_id", "label": "16 位 Network ID", "placeholder": "8056c2e21c000001"},
            {"key": "moon_id", "label": "自建 Moon 节点 ID (可选)", "placeholder": "000000deadbeef00"},
        ],
        "install_guide": "支持检测系统 `zerotier-cli` 服务并自动生成入网与 Moon 挂载脚本。",
    },
    {
        "id": "wireguard-frp",
        "name": "WireGuard / FRP 直连隧道插件",
        "short_label": "WG / FRP",
        "category": "plugin",
        "tagline": "原生内核态 WireGuard 点对点直连 + FRP TCPMux 端口穿透",
        "protocols": ["WireGuard UDP", "FRP TCPMux / QUIC"],
        "china_relay_note": "配合任意公网 VPS 运行 frps TCP 多路复用，可将控制台 :8090 与桥接端口安全暴露或定向穿透，完全不受对称 NAT 与 UDP 封锁限制。",
        "supports_tcp_punch": True,
        "builtin": False,
        "binaries": ["{plugin_dir}/frpc", "{home}/.local/bin/frpc", "frpc", "wg"],
        "install_kind": "frpc_release",
        "config_schema": [
            {"key": "server_addr", "label": "FRP / WG 服务端公网 IP 或域名", "placeholder": "frp.example.com", "default": ""},
            {"key": "server_port", "label": "FRP 服务端口", "placeholder": "7000", "default": "7000"},
            {"key": "auth_token", "label": "认证 Token", "placeholder": "自动或手动填写共享密钥"},
            {"key": "expose_ports", "label": "映射本地端口列表", "placeholder": "8090,8795-8798", "default": "8090"},
        ],
        "install_guide": "支持一键生成标准 `frpc-ui.toml` 配置文件并对远端中继服务器端口进行连通性探测。",
    },
]

_JOBS_LOCK = threading.Lock()
_INSTALL_JOBS: dict[str, dict[str, Any]] = {}
_NETCHECK_CACHE: dict[str, Any] = {"ts": 0.0, "data": None}


def _is_temp_test_root(root: Path) -> bool:
    try:
        return str(root.resolve()).startswith(str(Path(tempfile.gettempdir()).resolve()))
    except Exception:
        return False


def _state_path(root: Path) -> Path:
    return root / STATE_REL


def _plugins_dir(root: Path) -> Path:
    p = root / PLUGINS_DIR_REL
    p.mkdir(parents=True, exist_ok=True)
    return p


def sh_quote(s: str) -> str:
    return "'" + str(s).replace("'", "'\"'\"'") + "'"


def easytier_arch_slug(machine: str | None = None) -> str:
    m = (machine or platform.machine() or "x86_64").strip().lower()
    if m in ("x86_64", "amd64"):
        return "x86_64"
    if m in ("aarch64", "arm64"):
        return "aarch64"
    if m.startswith("armv7") or m == "armhf":
        return "armv7"
    return "x86_64"


def _read_local_ipv4_interfaces() -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    try:
        r = subprocess.run(["ip", "-j", "-4", "addr", "show"], capture_output=True, text=True, timeout=2.0)
        if r.returncode == 0 and r.stdout.strip():
            for iface in json.loads(r.stdout):
                ifname = str(iface.get("ifname") or "")
                if ifname in ("lo", "docker0", "Meta") or ifname.startswith(("br-", "veth", "tailscale", "tun", "wg")):
                    continue
                for ai in iface.get("addr_info") or []:
                    local_ip = str(ai.get("local") or "")
                    if local_ip and not local_ip.startswith("127.") and not local_ip.startswith("169.254."):
                        out.append({"ifname": ifname, "ip": local_ip, "prefixlen": str(ai.get("prefixlen") or "")})
    except Exception:
        pass
    return out


def _detect_primary_lan_ip() -> str:
    ifaces = _read_local_ipv4_interfaces()
    if ifaces:
        return ifaces[0]["ip"]
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("223.5.5.5", 80))
        ip = s.getsockname()[0]
        s.close()
        if ip and not ip.startswith(("127.", "198.18.", "100.")):
            return ip
    except Exception:
        pass
    return ""


def _generate_default_easytier_cfg(root: Path) -> dict[str, Any]:
    """Generate unique per-installation EasyTier credentials (no shared hardcoded secrets across open-source users)."""
    seed_hash = hashlib.sha256(f"{socket.gethostname()}:{root}".encode("utf-8")).hexdigest()
    short_id = seed_hash[:6]
    lan_ip = "" if _is_temp_test_root(root) else _detect_primary_lan_ip()
    return {
        "network_name": f"aigc-mesh-{short_id}",
        "network_secret": secrets.token_urlsafe(16) if not _is_temp_test_root(root) else f"test-secret-{short_id}",
        "ipv4": "10.144.144.1",
        "peers": DEFAULT_PUBLIC_EASYTIER_PEER,
        "proxy_cidrs": f"{lan_ip}/32" if lan_ip else "",
        "socks5_port": str(EASYTIER_DEFAULT_SOCKS),
    }


def _load_static_peer_profiles_file(root: Path) -> dict[str, dict[str, str]]:
    fp = root / PEER_PROFILES_CONFIG_REL
    if not fp.is_file():
        return {}
    try:
        raw = json.loads(fp.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return {str(k): v for k, v in raw.items() if isinstance(v, dict)}
    except Exception:
        pass
    return {}


def get_peer_profiles(root: Path, state: dict[str, Any] | None = None) -> dict[str, dict[str, str]]:
    st = state if isinstance(state, dict) else load_network_state(root)
    merged = _load_static_peer_profiles_file(root)
    runtime_profiles = st.get("peer_profiles")
    if isinstance(runtime_profiles, dict):
        for k, v in runtime_profiles.items():
            if isinstance(v, dict):
                merged[str(k)] = {**(merged.get(str(k)) or {}), **{str(pk): str(pv) for pk, pv in v.items() if pv is not None}}
    # Legacy peer_notes compatibility
    notes = st.get("peer_notes")
    if isinstance(notes, dict):
        for k, note_val in notes.items():
            if note_val:
                merged.setdefault(str(k), {})["note"] = str(note_val)
    return merged


def lookup_peer_profile(profiles: dict[str, dict[str, str]], *keys: str) -> dict[str, str]:
    for k in keys:
        ks = str(k or "").strip()
        if not ks:
            continue
        if ks in profiles:
            return profiles[ks]
        ks_low = ks.lower()
        for pk, pv in profiles.items():
            if pk.lower() == ks_low or str(pv.get("name") or "").lower() == ks_low:
                return pv
    return {}


def upsert_peer_profile(root: Path, payload: dict[str, Any]) -> dict[str, Any]:
    """Allow users to customize host alias, role, LAN IP hint, SSH user, probe port, and notes from the WebUI."""
    key = str(payload.get("key") or "").strip()
    if not key or len(key) > 128:
        raise ValueError("缺少节点标识 key（IP 或主机名）")
    st = load_network_state(root)
    profiles = st.setdefault("peer_profiles", {})
    if payload.get("delete"):
        profiles.pop(key, None)
    else:
        clean: dict[str, str] = {}
        for field in ("name", "role", "lan_hint", "probe_port", "ssh_user", "note"):
            if field in payload:
                val = str(payload.get(field) or "").strip()
                if val:
                    clean[field] = val
        if clean:
            profiles[key] = {**(profiles.get(key) or {}), **clean}
            # Also index by lan_hint if provided so cross-provider views match automatically
            if clean.get("lan_hint") and clean["lan_hint"] != key:
                profiles.setdefault(clean["lan_hint"], {**clean})
        else:
            profiles.pop(key, None)
    save_network_state(root, st)
    return build_network_payload(root, include_netcheck=False)


def load_network_state(root: Path) -> dict[str, Any]:
    p = _state_path(root)
    gen_et = _generate_default_easytier_cfg(root)
    default: dict[str, Any] = {
        "active_provider": "tailscale",
        "providers_config": {
            "tailscale": {"accept_routes": True, "login_server": "", "custom_derp_url": ""},
            "easytier": gen_et,
        },
        "installed_plugins": {},
        "custom_plugins": [],
        "peer_profiles": {},
        "peer_notes": {},
        "updated_at": 0,
    }
    if not p.exists():
        # Persist generated random mesh secret on real deployments so subsequent reads stay stable
        if not _is_temp_test_root(root) and root.exists():
            try:
                save_network_state(root, default)
            except Exception:
                pass
        return default
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            for k, v in default.items():
                raw.setdefault(k, v)
            et_cfg = raw.setdefault("providers_config", {}).setdefault("easytier", {})
            for dk, dv in gen_et.items():
                if not et_cfg.get(dk) and dv:
                    et_cfg[dk] = dv
            return raw
    except Exception:
        pass
    return default


def save_network_state(root: Path, data: dict[str, Any]) -> dict[str, Any]:
    p = _state_path(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    data["updated_at"] = int(time.time())
    tmp = p.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, p)
    return data


def _find_tailscale_cmd() -> list[str]:
    home = Path.home()
    local_sock = home / ".local" / "share" / "tailscale" / "tailscaled.sock"
    local_bin = home / ".local" / "bin" / "tailscale.bin"
    local_wrapper = home / ".local" / "bin" / "tailscale"
    if local_bin.exists() and local_sock.exists():
        return [str(local_bin), f"--socket={local_sock}"]
    if local_wrapper.exists():
        return [str(local_wrapper)]
    which_ts = shutil.which("tailscale")
    return [which_ts] if which_ts else ["tailscale"]


def _resolve_binary_list(root: Path, pid: str, candidates: list[str]) -> str:
    pdir = _plugins_dir(root) / pid
    home_str = str(Path.home())
    for cand in candidates:
        expanded = str(cand).replace("{plugin_dir}", str(pdir)).replace("{home}", home_str)
        if "/" in expanded:
            fp = Path(expanded)
            if fp.is_file() and os.access(fp, os.X_OK):
                return str(fp)
        else:
            found = shutil.which(expanded)
            if found:
                return found
    return ""


def _resolve_provider_binary(root: Path, provider_def: dict[str, Any]) -> str:
    return _resolve_binary_list(root, str(provider_def.get("id") or ""), list(provider_def.get("binaries") or []))


def _resolve_easytier_cli(root: Path) -> str:
    pdef = next((x for x in BUILTIN_PROVIDERS if x["id"] == "easytier"), {})
    return _resolve_binary_list(root, "easytier", list(pdef.get("cli_binaries") or ["easytier-cli"]))


def _parse_human_bytes(val: str) -> int:
    s = str(val or "").strip()
    if not s or s == "-":
        return 0
    m = re.match(r"^([0-9.]+)\s*([KMGTP]?i?B)$", s, re.IGNORECASE)
    if not m:
        return int(float(s)) if s.replace(".", "", 1).isdigit() else 0
    num = float(m.group(1))
    unit = m.group(2).upper()
    mult = {
        "B": 1,
        "KB": 1024, "KIB": 1024,
        "MB": 1024**2, "MIB": 1024**2,
        "GB": 1024**3, "GIB": 1024**3,
        "TB": 1024**4, "TIB": 1024**4,
    }.get(unit, 1)
    return int(num * mult)


_ET_HEADER_ALIASES = {
    "lat(ms)": "lat_ms",
    "loss": "loss_rate",
    "rx": "rx_bytes",
    "tx": "tx_bytes",
    "tunnel": "tunnel_proto",
    "nat": "nat_type",
}


def _split_table_pipe_line(raw_ln: str) -> list[str] | None:
    ln = raw_ln.strip()
    for sep in ("│", "|"):
        if ln.startswith(sep) and ln.endswith(sep) and len(ln) > 2:
            cells = [c.strip() for c in ln.strip(sep).split(sep)]
            if all((not c) or set(c) <= {"-", "=", "+", ":"} for c in cells):
                return None
            return cells
    return None


def _parse_box_table(text: str) -> list[dict[str, str]]:
    """Parse both Unicode (`│`) and ASCII (`|`) CLI tables emitted by easytier-cli v2.2 ~ v2.7+."""
    rows: list[list[str]] = []
    for raw_ln in (text or "").splitlines():
        cells = _split_table_pipe_line(raw_ln)
        if cells is not None:
            rows.append(cells)
    if len(rows) < 2:
        return []
    headers = [_ET_HEADER_ALIASES.get(h.lower(), h.lower()) for h in rows[0]]
    out: list[dict[str, str]] = []
    for r in rows[1:]:
        if len(r) != len(headers):
            continue
        row_dict = dict(zip(headers, r))
        if out and not row_dict.get("hostname") and not row_dict.get("ipv4") and not row_dict.get("cost") and row_dict.get("proxy_cidrs"):
            prev_cidrs = out[-1].get("proxy_cidrs") or ""
            out[-1]["proxy_cidrs"] = f"{prev_cidrs},{row_dict['proxy_cidrs']}".strip(",")
            continue
        out.append(row_dict)
    return out


def _parse_box_kv(text: str) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for raw_ln in (text or "").splitlines():
        cells = _split_table_pipe_line(raw_ln)
        if cells and len(cells) >= 2 and cells[0]:
            out.setdefault(cells[0], []).append(cells[1])
    return out


def _derp_info(code: str) -> dict[str, Any]:
    c = str(code or "").strip().lower()
    if not c:
        return {"code": "", "city": "未知", "country": "", "foreign": False}
    meta = DERP_META.get(c)
    if meta:
        return {"code": c, **meta}
    return {"code": c, "city": f"DERP ({c.upper()})", "country": "", "foreign": c not in ("sha", "bjs", "can", "cn")}


def _parse_iso_ts(val: str | None) -> int:
    s = str(val or "").strip()
    if not s or s.startswith("0001-01-01"):
        return 0
    try:
        from datetime import datetime
        s_clean = re.sub(r"\.(\d{6})\d+", r".\1", s.replace("Z", "+00:00"))
        return int(datetime.fromisoformat(s_clean).timestamp())
    except Exception:
        return 0


def read_active_mesh_brief(root: Path) -> dict[str, str]:
    """Fast helper for sidebar host metrics (`App.jsx` bottom-left Host/Mesh IP display)."""
    st = load_network_state(root)
    active_id = str(st.get("active_provider") or "tailscale")
    cfgs = st.get("providers_config") if isinstance(st.get("providers_config"), dict) else {}
    pdefs = {p["id"]: p for p in [*BUILTIN_PROVIDERS, *(st.get("custom_plugins") or [])] if isinstance(p, dict) and p.get("id")}
    pdef = pdefs.get(active_id) or BUILTIN_PROVIDERS[0]
    label = str(pdef.get("short_label") or pdef.get("name") or active_id).split("（")[0].strip()

    ip_val = ""
    if active_id == "easytier":
        cli = _resolve_easytier_cli(root)
        if cli and not _is_temp_test_root(root):
            try:
                rj = subprocess.run([cli, "-p", EASYTIER_RPC_ADDR, "-o", "json", "node"], capture_output=True, text=True, timeout=1.5)
                if rj.returncode == 0 and rj.stdout.strip().startswith("{"):
                    nj = json.loads(rj.stdout)
                    vip = str(nj.get("ipv4_addr") or "").split("/")[0].strip()
                    if vip:
                        ip_val = vip
                else:
                    r = subprocess.run([cli, "-p", EASYTIER_RPC_ADDR, "node"], capture_output=True, text=True, timeout=1.5)
                    if r.returncode == 0:
                        kv = _parse_box_kv(r.stdout)
                        vip = (kv.get("Virtual IP") or [""])[0].split("/")[0].strip()
                        if vip:
                            ip_val = vip
            except Exception:
                pass
        if not ip_val:
            ip_val = str((cfgs.get("easytier") or {}).get("ipv4") or "10.144.144.1")
    elif active_id == "tailscale":
        try:
            r = subprocess.run([*_find_tailscale_cmd(), "ip", "-4"], capture_output=True, text=True, timeout=1.5)
            if r.returncode == 0 and r.stdout.strip():
                ip_val = r.stdout.strip().splitlines()[0]
        except Exception:
            pass
    elif active_id == "headscale-derp":
        cfg = cfgs.get("headscale-derp") or {}
        ip_val = str(cfg.get("derp_hostname") or "待配置自建DERP")
    elif active_id == "zerotier":
        cfg = cfgs.get("zerotier") or {}
        ip_val = str(cfg.get("network_id") or "待加入网络")
    elif active_id == "wireguard-frp":
        cfg = cfgs.get("wireguard-frp") or {}
        ip_val = str(cfg.get("server_addr") or "待配置FRP")
    else:
        cfg = cfgs.get(active_id) or {}
        ip_val = str(cfg.get("virtual_ip") or cfg.get("endpoint") or "-")

    return {
        "mesh_provider": active_id,
        "mesh_label": label,
        "mesh_ip": ip_val,
    }


def reconcile_easytier_service(root: Path, cfg: dict[str, Any], action: str = "ensure") -> dict[str, Any]:
    """Write/update `~/.config/systemd/user/easytier-mesh.service` and start/restart/stop it without root."""
    if _is_temp_test_root(root):
        return {"ok": True, "skipped": "temp_test_root", "running": False}
    core_bin = _resolve_provider_binary(root, next(p for p in BUILTIN_PROVIDERS if p["id"] == "easytier"))
    if not core_bin:
        return {"ok": False, "error": "EasyTier 二进制尚未安装，请先点击一键安装插件", "running": False}

    unit_dir = Path.home() / ".config" / "systemd" / "user"
    unit_dir.mkdir(parents=True, exist_ok=True)
    unit_path = unit_dir / "easytier-mesh.service"

    if action == "stop":
        subprocess.run(["systemctl", "--user", "stop", "easytier-mesh.service"], capture_output=True, text=True, timeout=6)
        return {"ok": True, "running": False}

    defaults = _generate_default_easytier_cfg(root)
    net_name = str(cfg.get("network_name") or defaults["network_name"]).strip()
    secret = str(cfg.get("network_secret") or defaults["network_secret"]).strip()
    ipv4 = str(cfg.get("ipv4") or "10.144.144.1").strip()
    socks_port = int(str(cfg.get("socks5_port") or EASYTIER_DEFAULT_SOCKS).strip() or EASYTIER_DEFAULT_SOCKS)
    peers = [x.strip() for x in re.split(r"[,;\s]+", str(cfg.get("peers") or DEFAULT_PUBLIC_EASYTIER_PEER)) if x.strip()]
    cidrs = [x.strip() for x in re.split(r"[,;\s]+", str(cfg.get("proxy_cidrs") or "")) if x.strip()]

    cmd_parts = [
        core_bin,
        "--no-tun",
        "--use-smoltcp",
        "-i", ipv4,
        *[item for c in cidrs for item in ("-n", c)],
        "--network-name", net_name,
        "--network-secret", secret,
        *[item for p in peers for item in ("-p", p)],
        "--default-protocol", "tcp",
        "--disable-udp-hole-punching",
        "--latency-first",
        "--multi-thread",
        "-l", "tcp://0.0.0.0:11010",
        "-r", EASYTIER_RPC_ADDR,
        "--socks5", str(socks_port),
    ]
    exec_line = " ".join(cmd_parts)
    unit_content = (
        "[Unit]\n"
        f"Description=EasyTier Userspace TCP Mesh ({ipv4} + SOCKS5 :{socks_port})\n"
        "After=network-online.target\n"
        "Wants=network-online.target\n\n"
        "[Service]\n"
        "Type=simple\n"
        f"ExecStart={exec_line}\n"
        "Restart=always\n"
        "RestartSec=3\n\n"
        "[Install]\n"
        "WantedBy=default.target\n"
    )
    changed = (not unit_path.exists()) or (unit_path.read_text(encoding="utf-8", errors="ignore") != unit_content)
    if changed:
        unit_path.write_text(unit_content, encoding="utf-8")
        subprocess.run(["systemctl", "--user", "daemon-reload"], capture_output=True, text=True, timeout=5)

    is_act = subprocess.run(["systemctl", "--user", "is-active", "easytier-mesh.service"], capture_output=True, text=True, timeout=3)
    currently_running = is_act.returncode == 0 and is_act.stdout.strip() == "active"

    if action == "restart" or (changed and currently_running):
        subprocess.run(["systemctl", "--user", "enable", "easytier-mesh.service"], capture_output=True, text=True, timeout=5)
        subprocess.run(["systemctl", "--user", "restart", "easytier-mesh.service"], capture_output=True, text=True, timeout=8)
        time.sleep(1.5)
    elif not currently_running:
        subprocess.run(["systemctl", "--user", "enable", "--now", "easytier-mesh.service"], capture_output=True, text=True, timeout=8)
        time.sleep(1.5)

    chk = subprocess.run(["systemctl", "--user", "is-active", "easytier-mesh.service"], capture_output=True, text=True, timeout=3)
    return {"ok": chk.returncode == 0, "running": chk.returncode == 0, "unit": str(unit_path)}


def control_provider_daemon(root: Path, provider_id: str, action: str) -> dict[str, Any]:
    pid = str(provider_id or "").strip().lower()
    act = str(action or "restart").strip().lower()
    if act not in ("start", "stop", "restart"):
        raise ValueError(f"不支持的守护进程操作: {act}")
    st = load_network_state(root)
    cfg = ((st.get("providers_config") or {}).get(pid)) or {}
    if pid == "easytier":
        res = reconcile_easytier_service(root, cfg, action="ensure" if act == "start" else act)
        return {"ok": bool(res.get("ok", True)), "result": res, **build_network_payload(root, include_netcheck=False)}
    raise ValueError(f"组网驱动 `{pid}` 不支持免密用户态启停，请使用配置抽屉中的系统脚本执行")


def read_tailscale_topology(root: Path, *, include_netcheck: bool = False) -> dict[str, Any]:
    ts_cmd = _find_tailscale_cmd()
    state = load_network_state(root)
    profiles = get_peer_profiles(root, state)
    local_ifaces = _read_local_ipv4_interfaces()
    self_lan_ip = local_ifaces[0]["ip"] if local_ifaces else ""

    raw_status: dict[str, Any] = {}
    err_msg = ""
    try:
        r = subprocess.run([*ts_cmd, "status", "--json"], capture_output=True, text=True, timeout=3.5)
        if r.returncode == 0 and r.stdout.strip():
            raw_status = json.loads(r.stdout)
        else:
            err_msg = (r.stderr or r.stdout or f"tailscale exited {r.returncode}").strip()
    except Exception as exc:
        err_msg = str(exc)

    if not raw_status:
        return {
            "provider_id": "tailscale",
            "provider_name": "Tailscale",
            "available": False,
            "running": False,
            "backend_state": "Unavailable",
            "error": err_msg or "tailscale status unavailable",
            "self_node": None,
            "peers": [],
            "nodes": [],
            "summary": {
                "total_nodes": 0, "online_nodes": 0, "online_peers": 0, "offline_peers": 0,
                "direct_peers": 0, "domestic_relay_peers": 0, "derp_relay_peers": 0, "foreign_relay_peers": 0,
            },
            "diagnosis": [],
            "netcheck": None,
        }

    backend_state = str(raw_status.get("BackendState") or "Unknown")
    magic_suffix = str(raw_status.get("MagicDNSSuffix") or "").strip(".")
    self_raw = raw_status.get("Self") or {}
    peers_map = raw_status.get("Peer") or {}

    def _format_node(node: dict[str, Any], *, is_self: bool = False) -> dict[str, Any]:
        ips = [str(x) for x in (node.get("TailscaleIPs") or [])]
        ipv4 = next((ip for ip in ips if "." in ip), ips[0] if ips else "")
        ipv6 = next((ip for ip in ips if ":" in ip), "")
        relay_code = str(node.get("Relay") or "")
        derp = _derp_info(relay_code)
        cur_addr = str(node.get("CurAddr") or "").strip()
        peer_relay = str(node.get("PeerRelay") or "").strip()
        online = True if is_self else bool(node.get("Online"))
        active = bool(node.get("Active"))

        if is_self:
            conn_mode = "self"
            conn_label = "本机主控节点"
        elif not online:
            conn_mode = "offline"
            conn_label = "离线"
        elif cur_addr:
            conn_mode = "direct"
            conn_label = f"P2P 直连 ({cur_addr})"
        elif peer_relay:
            conn_mode = "peer_relay"
            conn_label = f"节点中继 ({peer_relay})"
        else:
            conn_mode = "derp_foreign" if derp["foreign"] else "derp_cn"
            conn_label = f"{'海外 ' if derp['foreign'] else '自建 '}DERP 中继 · {derp['city']}"

        raw_host = str(node.get("HostName") or "")
        dns_name = str(node.get("DNSName") or "").rstrip(".")
        short_dns = dns_name.split(".")[0] if dns_name else ""
        prof = lookup_peer_profile(profiles, ipv4, raw_host, short_dns)

        display_name = prof.get("name") or raw_host or short_dns or ipv4
        if not prof.get("name") and short_dns and short_dns.lower() != raw_host.lower():
            display_name = f"{raw_host} ({short_dns})"

        cur_ip_only = cur_addr.rsplit(":", 1)[0] if (cur_addr and ":" in cur_addr and not cur_addr.startswith("[")) else ""
        lan_hint = prof.get("lan_hint") or (self_lan_ip if is_self else (cur_ip_only if cur_ip_only.startswith(("192.168.", "10.", "172.")) else ""))

        return {
            "id": str(node.get("ID") or ipv4),
            "profile_key": ipv4 or raw_host,
            "provider": "tailscale",
            "is_self": is_self,
            "hostname": raw_host,
            "display_name": display_name,
            "dns_name": dns_name,
            "os": str(node.get("OS") or ""),
            "ipv4": ipv4,
            "ipv6": ipv6,
            "tailscale_ips": ips,
            "online": online,
            "active": active,
            "conn_mode": conn_mode,
            "conn_label": conn_label,
            "cur_addr": cur_addr,
            "addrs": [str(a) for a in (node.get("Addrs") or [])],
            "relay_code": relay_code,
            "relay_city": derp["city"],
            "relay_foreign": bool(derp["foreign"]),
            "endpoint_summary": f"DERP: {derp['city']} ({relay_code})" if relay_code else "-",
            "endpoint_detail": (f"Endpoint: {cur_addr}" if cur_addr else (f"Endpoints: {node.get('Addrs')[0]}" if is_self and node.get("Addrs") else "")),
            "rx_bytes": int(node.get("RxBytes") or 0),
            "tx_bytes": int(node.get("TxBytes") or 0),
            "live_rtt_ms": None,
            "probe_target": ipv4,
            "probe_port": prof.get("probe_port") or ("8090" if is_self else "22"),
            "ssh_user": prof.get("ssh_user") or getpass.getuser(),
            "last_seen": _parse_iso_ts(node.get("LastSeen")),
            "last_handshake": _parse_iso_ts(node.get("LastHandshake")),
            "exit_node": bool(node.get("ExitNode")),
            "role": prof.get("role") or ("控制面主控宿主" if is_self else "Tailscale 组网成员"),
            "lan_hint": lan_hint,
            "note": prof.get("note") or "",
        }

    self_node = _format_node(self_raw, is_self=True)
    peers_list = [_format_node(p, is_self=False) for p in peers_map.values() if isinstance(p, dict)]
    peers_list.sort(key=lambda x: (not x["online"], x["conn_mode"] != "direct", x["display_name"].lower()))

    all_nodes = [self_node, *peers_list]
    online_peers = [p for p in peers_list if p["online"]]
    direct_peers = [p for p in online_peers if p["conn_mode"] == "direct"]
    derp_peers = [p for p in online_peers if p["conn_mode"].startswith("derp")]
    foreign_derp_peers = [p for p in online_peers if p["conn_mode"] == "derp_foreign"]
    cn_derp_peers = [p for p in online_peers if p["conn_mode"] == "derp_cn"]

    netcheck_data = _NETCHECK_CACHE.get("data")
    if include_netcheck:
        netcheck_data = run_tailscale_netcheck()

    diagnosis = _build_tailscale_diagnosis(self_node, peers_list, netcheck_data)
    tailnet_name = str((raw_status.get("CurrentTailnet") or {}).get("Name") or magic_suffix)

    return {
        "provider_id": "tailscale",
        "provider_name": "Tailscale",
        "available": True,
        "running": backend_state == "Running",
        "backend_state": backend_state,
        "magic_dns_suffix": magic_suffix,
        "tailnet_name": tailnet_name,
        "network_label": f"Tailnet: {tailnet_name or '-'}",
        "self_virtual_ip": self_node["ipv4"],
        "transport_headline": (netcheck_data or {}).get("nearest_derp") or self_node["relay_city"] or "待探测",
        "transport_sub": (
            f"UDP: {'通' if netcheck_data.get('udp') else '受限'} · IPv6: {'有' if netcheck_data.get('ipv6') else '无'} · 对称NAT: {'是' if netcheck_data.get('mapping_varies_by_dest_ip') else '否'}"
            if isinstance(netcheck_data, dict) and netcheck_data.get("ok")
            else "点击「运行 NAT 与链路深度探测」实测各区域 DERP 延迟"
        ),
        "version": str(raw_status.get("Version") or ""),
        "local_interfaces": local_ifaces,
        "self_node": self_node,
        "peers": peers_list,
        "nodes": all_nodes,
        "summary": {
            "total_nodes": len(all_nodes),
            "online_nodes": 1 + len(online_peers),
            "online_peers": len(online_peers),
            "offline_peers": len(peers_list) - len(online_peers),
            "direct_peers": len(direct_peers),
            "domestic_relay_peers": len(cn_derp_peers),
            "derp_relay_peers": len(derp_peers),
            "foreign_relay_peers": len(foreign_derp_peers),
        },
        "diagnosis": diagnosis,
        "netcheck": netcheck_data,
        "join_command": "tailscale up --accept-routes",
    }


def _query_easytier_rpc(cli_bin: str) -> tuple[bool, dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    """Query EasyTier RPC via `-o json` first (v2.3~v2.7+), falling back to ASCII/Unicode table parsing."""
    try:
        rnj = subprocess.run([cli_bin, "-p", EASYTIER_RPC_ADDR, "-o", "json", "node"], capture_output=True, text=True, timeout=2.5)
        if rnj.returncode == 0 and rnj.stdout.strip().startswith("{"):
            node_json = json.loads(rnj.stdout)
            rpj = subprocess.run([cli_bin, "-p", EASYTIER_RPC_ADDR, "-o", "json", "peer"], capture_output=True, text=True, timeout=2.5)
            rrj = subprocess.run([cli_bin, "-p", EASYTIER_RPC_ADDR, "-o", "json", "route", "list"], capture_output=True, text=True, timeout=2.5)
            peer_rows = json.loads(rpj.stdout) if (rpj.returncode == 0 and rpj.stdout.strip().startswith("[")) else []
            route_rows = json.loads(rrj.stdout) if (rrj.returncode == 0 and rrj.stdout.strip().startswith("[")) else []
            stun = node_json.get("stun_info") or {}
            node_meta = {
                "virtual_ip": str(node_json.get("ipv4_addr") or "").split("/")[0].strip(),
                "hostname": str(node_json.get("hostname") or socket.gethostname()),
                "proxy_cidrs": [str(c) for c in (node_json.get("proxy_cidrs") or [])],
                "udp_nat": str(stun.get("udp_nat_type") or ""),
                "tcp_nat": str(stun.get("tcp_nat_type") or ""),
                "pub_ips": [str(x) for x in (stun.get("public_ip") or []) if x],
            }
            return True, node_meta, peer_rows, route_rows
    except Exception:
        pass

    try:
        rn = subprocess.run([cli_bin, "-p", EASYTIER_RPC_ADDR, "node"], capture_output=True, text=True, timeout=2.5)
        if rn.returncode == 0 and "Virtual IP" in rn.stdout:
            node_kv = _parse_box_kv(rn.stdout)
            rp = subprocess.run([cli_bin, "-p", EASYTIER_RPC_ADDR, "peer"], capture_output=True, text=True, timeout=2.5)
            rr = subprocess.run([cli_bin, "-p", EASYTIER_RPC_ADDR, "route", "list"], capture_output=True, text=True, timeout=2.5)
            peer_rows = _parse_box_table(rp.stdout if rp.returncode == 0 else "")
            route_rows = _parse_box_table(rr.stdout if rr.returncode == 0 else "")
            node_meta = {
                "virtual_ip": (node_kv.get("Virtual IP") or [""])[0].split("/")[0].strip(),
                "hostname": (node_kv.get("Hostname") or [socket.gethostname()])[0],
                "proxy_cidrs": [x.strip() for x in ",".join(node_kv.get("Proxy CIDRs") or []).split(",") if x.strip()],
                "udp_nat": (node_kv.get("UDP Stun Type") or [""])[0].strip(),
                "tcp_nat": "",
                "pub_ips": [x for x in [*(node_kv.get("Public IPv4") or []), *(node_kv.get("Public IPv6") or [])] if x and x != "-"],
            }
            return True, node_meta, peer_rows, route_rows
    except Exception:
        pass
    return False, {}, [], []


def build_join_commands(root: Path) -> dict[str, str]:
    """Generate copy-pasteable one-liners for joining worker nodes or starting a local :8090 UI accelerator."""
    st = load_network_state(root)
    cfg = ((st.get("providers_config") or {}).get("easytier")) or _generate_default_easytier_cfg(root)
    net_name = str(cfg.get("network_name") or "")
    secret = str(cfg.get("network_secret") or "")
    self_vip = str(cfg.get("ipv4") or "10.144.144.1")
    peers_cfg = str(cfg.get("peers") or DEFAULT_PUBLIC_EASYTIER_PEER)
    peer_list = [x.strip() for x in re.split(r"[,;\s]+", peers_cfg) if x.strip()]
    peer_flags = " ".join(f"-p {sh_quote(x)}" for x in peer_list)

    local_ifaces = _read_local_ipv4_interfaces()
    self_lan = local_ifaces[0]["ip"] if local_ifaces else self_vip
    ts_ip = ""
    try:
        r = subprocess.run([*_find_tailscale_cmd(), "ip", "-4"], capture_output=True, text=True, timeout=1.0)
        if r.returncode == 0 and r.stdout.strip():
            ts_ip = r.stdout.strip().splitlines()[0]
    except Exception:
        pass

    raw_cli = (
        f"easytier-core --no-tun --use-smoltcp -d --network-name {sh_quote(net_name)} "
        f"--network-secret {sh_quote(secret)} {peer_flags} --default-protocol tcp "
        "--disable-udp-hole-punching --latency-first --multi-thread --socks5 15890"
    )
    peer_csv = ",".join(peer_list)
    worker_script_cmd = (
        f"bash scripts/join-mesh.sh --network-name {sh_quote(net_name)} "
        f"--network-secret {sh_quote(secret)} --peers {sh_quote(peer_csv)}"
    )
    client_accel_cmd = (
        f"{worker_script_cmd} --enable-ui-proxy --remote-host {sh_quote(self_lan)}"
        + (f" --tailscale-host {sh_quote(ts_ip)}" if ts_ip else "")
    )
    return {
        "raw_easytier": raw_cli,
        "worker_join": worker_script_cmd,
        "client_ui_accel": client_accel_cmd,
    }


def render_standalone_join_shell_script(root: Path, *, enable_ui_proxy: bool = False) -> str:
    """Render a self-contained zero-dependency bash installer via `GET /api/network/join-script`."""
    st = load_network_state(root)
    cfg = ((st.get("providers_config") or {}).get("easytier")) or _generate_default_easytier_cfg(root)
    net_name = str(cfg.get("network_name") or "")
    secret = str(cfg.get("network_secret") or "")
    peers_cfg = str(cfg.get("peers") or DEFAULT_PUBLIC_EASYTIER_PEER)
    peer_list = [x.strip() for x in re.split(r"[,;\s]+", peers_cfg) if x.strip()]
    peer_args = " ".join(f"-p {sh_quote(x)}" for x in peer_list)
    local_ifaces = _read_local_ipv4_interfaces()
    master_target = local_ifaces[0]["ip"] if local_ifaces else str(cfg.get("ipv4") or "10.144.144.1")

    return f"""#!/usr/bin/env bash
# Auto-generated AI Group Chat EasyTier Mesh Join Script (x86_64 / aarch64 / armv7, no root required)
set -euo pipefail

ET_VER="{EASYTIER_VERSION}"
BIN_DIR="$HOME/.local/bin"
UNIT_DIR="$HOME/.config/systemd/user"
mkdir -p "$BIN_DIR" "$UNIT_DIR"

ARCH_RAW="$(uname -m)"
case "$ARCH_RAW" in
  x86_64|amd64) ARCH="x86_64" ;;
  aarch64|arm64) ARCH="aarch64" ;;
  armv7*|armhf) ARCH="armv7" ;;
  *) echo "Unsupported CPU architecture: $ARCH_RAW" >&2; exit 1 ;;
esac

if [ ! -x "$BIN_DIR/easytier-core" ]; then
  TMP_ZIP="$(mktemp /tmp/easytier-XXXXXX.zip)"
  URL1="https://ghfast.top/https://github.com/EasyTier/EasyTier/releases/download/${{ET_VER}}/easytier-linux-${{ARCH}}-${{ET_VER}}.zip"
  URL2="https://github.com/EasyTier/EasyTier/releases/download/${{ET_VER}}/easytier-linux-${{ARCH}}-${{ET_VER}}.zip"
  echo "[mesh-join] Downloading EasyTier (${{ARCH}} ${{ET_VER}})..."
  curl -fL --connect-timeout 8 -m 60 -o "$TMP_ZIP" "$URL1" || curl -fL --connect-timeout 8 -m 60 -o "$TMP_ZIP" "$URL2"
  python3 - "$TMP_ZIP" "$BIN_DIR" <<'PYEOF'
import os, pathlib, sys, zipfile
zf_path, out_dir = sys.argv[1], pathlib.Path(sys.argv[2])
with zipfile.ZipFile(zf_path, "r") as zf:
    for m in zf.namelist():
        name = os.path.basename(m)
        if name in ("easytier-core", "easytier-cli"):
            dst = out_dir / name
            dst.write_bytes(zf.read(m))
            os.chmod(dst, 0o755)
PYEOF
  rm -f "$TMP_ZIP"
fi

LAN_IP="$(ip -4 route get 223.5.5.5 2>/dev/null | awk '{{for(i=1;i<=NF;i++) if($i=="src") print $(i+1)}}' | head -n1 || true)"
CIDR_ARG=""
if [ -n "$LAN_IP" ]; then
  CIDR_ARG="-n ${{LAN_IP}}/32"
fi

cat > "$UNIT_DIR/easytier-mesh.service" <<EOF
[Unit]
Description=AI Group Chat EasyTier Userspace Mesh
After=network-online.target

[Service]
Type=simple
ExecStart=$BIN_DIR/easytier-core --no-tun --use-smoltcp -d $CIDR_ARG --network-name {net_name} --network-secret {secret} {peer_args} --default-protocol tcp --disable-udp-hole-punching --latency-first --multi-thread -l tcp://0.0.0.0:11010 -r 127.0.0.1:15888 --socks5 15890
Restart=always
RestartSec=3

[Install]
WantedBy=default.target
EOF

systemctl --user daemon-reload
systemctl --user enable --now easytier-mesh.service
echo "[mesh-join] Joined mesh '{net_name}'! Local SOCKS5 endpoint: 127.0.0.1:15890 (master={master_target}:8090)"
""" + (
        f'echo "[mesh-join] Tip: run python3 scripts/client_ui_proxy.py --remote-host {master_target} for local http://127.0.0.1:8090 acceleration."\n'
        if enable_ui_proxy else ""
    )


def read_easytier_topology(root: Path, ts_topo: dict[str, Any] | None = None) -> dict[str, Any]:
    """Inspect live EasyTier daemon and reconcile with full cluster host inventory so no host ever disappears."""
    st = load_network_state(root)
    profiles = get_peer_profiles(root, st)
    cfg = ((st.get("providers_config") or {}).get("easytier")) or _generate_default_easytier_cfg(root)
    net_name = str(cfg.get("network_name") or "")
    self_cfg_ip = str(cfg.get("ipv4") or "10.144.144.1")
    peers_cfg = str(cfg.get("peers") or DEFAULT_PUBLIC_EASYTIER_PEER)
    socks_port = int(str(cfg.get("socks5_port") or EASYTIER_DEFAULT_SOCKS) or EASYTIER_DEFAULT_SOCKS)
    join_cmds = build_join_commands(root)
    join_cmd = join_cmds["raw_easytier"]

    cli_bin = _resolve_easytier_cli(root)
    rpc_ok = False
    node_meta: dict[str, Any] = {}
    peer_rows: list[dict[str, Any]] = []
    route_rows: list[dict[str, Any]] = []
    if cli_bin and not _is_temp_test_root(root):
        rpc_ok, node_meta, peer_rows, route_rows = _query_easytier_rpc(cli_bin)

    if not rpc_ok:
        return {
            "provider_id": "easytier",
            "provider_name": "EasyTier",
            "available": bool(cli_bin),
            "running": False,
            "backend_state": "Stopped",
            "network_label": f"Mesh: {net_name} (守护进程未启动)",
            "self_virtual_ip": self_cfg_ip,
            "transport_headline": "待启动 EasyTier 服务",
            "transport_sub": f"目标引导节点: {peers_cfg}",
            "nodes": [],
            "summary": {
                "total_nodes": 0, "online_nodes": 0, "online_peers": 0, "offline_peers": 0,
                "direct_peers": 0, "domestic_relay_peers": 0, "derp_relay_peers": 0, "foreign_relay_peers": 0,
            },
            "diagnosis": [
                {
                    "severity": "warning",
                    "code": "EASYTIER_DAEMON_STOPPED",
                    "title": "EasyTier 已被选为当前组网方案，但本地守护进程尚未启动",
                    "detail": f"配置虚拟 IP 为 {self_cfg_ip}，网络名 {net_name}。点击下方 EasyTier 卡片上的「启动服务」或「一键安装插件」即可拉起用户态 TCP 组网守护进程。",
                    "fix": f"其他节点入网命令：{join_cmds['worker_join']}",
                }
            ],
            "join_command": join_cmd,
            "join_commands": join_cmds,
        }

    self_vip = node_meta.get("virtual_ip") or self_cfg_ip
    udp_nat = node_meta.get("udp_nat") or ""
    tcp_nat = node_meta.get("tcp_nat") or ""
    pub_ips = node_meta.get("pub_ips") or []
    local_ifaces = _read_local_ipv4_interfaces()
    self_lan_ip = local_ifaces[0]["ip"] if local_ifaces else ""

    route_by_host: dict[str, dict[str, Any]] = {}
    for rr in route_rows:
        h = str(rr.get("hostname") or "")
        if h:
            route_by_host[h] = rr

    nodes: list[dict[str, Any]] = []
    seen_lan_ips: set[str] = set()
    seen_hostnames: set[str] = set()
    anchor_rtt_ms: float | None = None
    cluster_rtts: list[float] = []

    for idx, pr in enumerate(peer_rows):
        vip_cidr = str(pr.get("ipv4") or pr.get("cidr") or "")
        vip = vip_cidr.split("/")[0].strip()
        raw_hname = str(pr.get("hostname") or vip or f"peer-{idx}")
        cost = str(pr.get("cost") or "")
        lat_str = str(pr.get("lat_ms") or "").replace("%", "").strip()
        lat_ms = round(float(lat_str), 1) if lat_str.replace(".", "", 1).isdigit() else None
        loss_str = str(pr.get("loss_rate") or "0")
        proto = str(pr.get("tunnel_proto") or "tcp").strip("-") or "tcp"
        nat_t = str(pr.get("nat_type") or "Unknown")
        rx_b = _parse_human_bytes(str(pr.get("rx_bytes") or ""))
        tx_b = _parse_human_bytes(str(pr.get("tx_bytes") or ""))
        ver = str(pr.get("version") or "")
        is_self = cost.lower() == "local"
        is_public_anchor = raw_hname.startswith("PublicServer_") or (not vip and cost.lower() == "p2p")

        r_info = route_by_host.get(raw_hname) or {}
        raw_pcidrs = str(r_info.get("proxy_cidrs") or "")
        if is_self and not raw_pcidrs:
            raw_pcidrs = ",".join(node_meta.get("proxy_cidrs") or [str(cfg.get("proxy_cidrs") or "")])
        proxy_cidrs = [c.split("/")[0].strip() for c in raw_pcidrs.split(",") if c.strip()]

        prof = lookup_peer_profile(profiles, vip, raw_hname, *(proxy_cidrs[:1]))
        display_hname = prof.get("name") or raw_hname
        seen_hostnames.add(raw_hname.lower())
        seen_hostnames.add(display_hname.lower().split(" ")[0])

        lan_ip = prof.get("lan_hint") or (proxy_cidrs[0] if proxy_cidrs else (self_lan_ip if is_self else ""))
        for pc in proxy_cidrs:
            if pc == lan_ip:
                seen_lan_ips.add(pc)
        if lan_ip:
            seen_lan_ips.add(lan_ip)

        path_lat = r_info.get("path_latency_lat_first") or r_info.get("path_latency")
        eff_rtt = float(path_lat) if (isinstance(path_lat, (int, float)) and path_lat > 0) else lat_ms
        next_hop = str(r_info.get("next_hop_hostname_lat_first") or r_info.get("next_hop_hostname") or "")

        if is_self:
            conn_mode = "self"
            conn_label = f"本机主控 · 已装 EasyTier (SOCKS5 :{socks_port})"
        elif cost.lower() == "p2p":
            conn_mode = "direct"
            conn_label = f"TCP P2P 直连 ({proto.upper()} · {eff_rtt or '-'}ms)"
            if is_public_anchor and eff_rtt is not None:
                anchor_rtt_ms = eff_rtt
            elif not is_public_anchor and eff_rtt is not None:
                cluster_rtts.append(eff_rtt)
        elif next_hop and not next_hop.startswith("PublicServer_") and next_hop not in ("DIRECT", "Local", "-"):
            conn_mode = "private_hop"
            conn_label = f"私网一跳直连 (经同网 {next_hop} · 零公网中转)"
            if eff_rtt is not None:
                cluster_rtts.append(eff_rtt)
        else:
            conn_mode = "domestic_relay"
            conn_label = f"TCP 节点中转 (经 {next_hop or '引导锚点'} · 零海外 DERP)"
            if eff_rtt is not None and eff_rtt < 200:
                cluster_rtts.append(eff_rtt)

        probe_port = prof.get("probe_port") or ("8090" if is_self else "22")
        probe_target = (
            f"{peers_cfg.split('://')[-1].split(',')[0].strip()}"
            if is_public_anchor
            else (f"{lan_ip}:{probe_port}" if lan_ip else (f"{vip}:{probe_port}" if vip else ""))
        )
        nat_disp = f"{udp_nat}{' / TCP:' + tcp_nat if tcp_nat else ''}" if (is_self and udp_nat) else nat_t
        anchor_ip_disp = peers_cfg.split("://")[-1].split(",")[0].split(":")[0] if is_public_anchor else "-"

        nodes.append({
            "id": str(pr.get("id") or vip or raw_hname),
            "profile_key": vip or raw_hname,
            "provider": "easytier",
            "is_self": is_self,
            "is_anchor": is_public_anchor,
            "hostname": display_hname,
            "display_name": f"公共 TCP 引导锚点 ({raw_hname})" if is_public_anchor else display_hname,
            "os": "linux",
            "ipv4": vip or anchor_ip_disp,
            "ipv6": next((x for x in pub_ips if ":" in x), "") if is_self else "",
            "online": True,
            "active": True,
            "join_kind": "anchor" if is_public_anchor else "native_agent",
            "conn_mode": conn_mode,
            "conn_label": conn_label,
            "relay_foreign": False,
            "endpoint_summary": f"协议: {proto.upper()} · NAT: {nat_disp}",
            "endpoint_detail": (
                f"导出子网: {', '.join(proxy_cidrs)}"
                if proxy_cidrs
                else (f"丢包率: {loss_str} · v{ver}" if ver else "")
            ),
            "rx_bytes": rx_b,
            "tx_bytes": tx_b,
            "live_rtt_ms": eff_rtt,
            "probe_target": probe_target,
            "probe_port": probe_port,
            "ssh_user": prof.get("ssh_user") or getpass.getuser(),
            "role": "TCP 握手引导与保底中转锚点" if is_public_anchor else (prof.get("role") or ("控制面主控宿主" if is_self else "EasyTier 组网主机")),
            "lan_hint": lan_ip,
            "note": prof.get("note") or "",
        })

    # Second pass: add LAN subnet-proxied devices (-n CIDR) that require zero software installation
    all_exported_subnets: list[tuple[str, str, str, float | None]] = []
    for n_item in list(nodes):
        ed = n_item.get("endpoint_detail") or ""
        if ed.startswith("导出子网:"):
            for sub_ip in [x.strip() for x in ed.replace("导出子网:", "").split(",") if x.strip()]:
                all_exported_subnets.append((sub_ip, n_item["hostname"], n_item["ipv4"], n_item.get("live_rtt_ms")))

    for sub_ip, gw_host, gw_vip, gw_rtt in all_exported_subnets:
        if sub_ip in seen_lan_ips:
            continue
        sub_prof = lookup_peer_profile(profiles, sub_ip)
        seen_lan_ips.add(sub_ip)
        sub_name = sub_prof.get("name") or f"子网设备 ({sub_ip})"
        seen_hostnames.add(sub_name.lower().split(" ")[0])
        sub_port = sub_prof.get("probe_port") or "22"
        nodes.append({
            "id": f"subnet-{sub_ip}",
            "profile_key": sub_ip,
            "provider": "easytier",
            "is_self": False,
            "is_anchor": False,
            "hostname": sub_name,
            "display_name": sub_name,
            "os": "windows" if ("win" in sub_name.lower() or "windows" in str(sub_prof.get("role") or "").lower()) else "lan-host",
            "ipv4": sub_ip,
            "ipv6": "",
            "online": True,
            "active": True,
            "join_kind": "subnet_proxy",
            "conn_mode": "subnet_proxy",
            "conn_label": f"免装客户端 · 子网直达 (经 {gw_host})",
            "relay_foreign": False,
            "endpoint_summary": f"EasyTier 子网路由 (-n {sub_ip}/32)",
            "endpoint_detail": f"由同网段 {gw_host} ({gw_vip}) 代理转发 · 免装服务",
            "rx_bytes": 0,
            "tx_bytes": 0,
            "live_rtt_ms": gw_rtt,
            "probe_target": f"{sub_ip}:{sub_port}",
            "probe_port": sub_port,
            "ssh_user": sub_prof.get("ssh_user") or getpass.getuser(),
            "role": sub_prof.get("role") or "局域网子网路由设备",
            "lan_hint": sub_ip,
            "note": sub_prof.get("note") or f"通过 {gw_host} 导出的局域网子网设备",
        })

    # Third pass: merge remaining Tailscale cluster hosts so switching providers never hides registered machines
    unjoined_online_names: list[str] = []
    offline_cluster_names: list[str] = []
    if ts_topo and isinstance(ts_topo.get("peers"), list):
        for tp in ts_topo["peers"]:
            t_lan = str(tp.get("lan_hint") or "")
            t_ip = str(tp.get("ipv4") or "")
            t_hn = str(tp.get("hostname") or "").lower()
            t_disp = str(tp.get("display_name") or t_hn or t_ip)
            if (t_lan and t_lan in seen_lan_ips) or (t_hn and t_hn in seen_hostnames):
                continue
            prof = lookup_peer_profile(profiles, t_ip, t_hn, t_lan)
            ssh_user = prof.get("ssh_user") or getpass.getuser()
            ts_online = bool(tp.get("online"))
            if ts_online:
                unjoined_online_names.append(t_disp)
            else:
                offline_cluster_names.append(t_disp)
            nodes.append({
                "id": f"cluster-{t_ip or t_hn}",
                "profile_key": t_ip or t_hn,
                "provider": "easytier",
                "is_self": False,
                "is_anchor": False,
                "hostname": t_hn or t_disp,
                "display_name": prof.get("name") or t_disp,
                "os": str(tp.get("os") or "linux"),
                "ipv4": f"待分配 (TS: {t_ip})" if t_ip else "待接入",
                "ipv6": "",
                "online": False,
                "ts_online": ts_online,
                "active": False,
                "join_kind": "unjoined",
                "conn_mode": "unjoined_online" if ts_online else "offline",
                "conn_label": "在线但未装 EasyTier · 可一键下发" if ts_online else "原集群主机离线 · 开机后可下发",
                "relay_foreign": False,
                "endpoint_summary": f"原 Tailscale IP: {t_ip}" if t_ip else "-",
                "endpoint_detail": "点击右侧「一键下发入网」自动远程安装" if ts_online else "设备当前不在线 (Tailscale 亦离线)",
                "rx_bytes": 0,
                "tx_bytes": 0,
                "live_rtt_ms": None,
                "probe_target": "",
                "probe_port": prof.get("probe_port") or "22",
                "ssh_user": ssh_user,
                "deploy_ssh_target": f"{ssh_user}@{t_ip}" if t_ip else "",
                "role": prof.get("role") or tp.get("role") or "集群登记主机",
                "lan_hint": t_lan,
                "note": prof.get("note") or tp.get("note") or "",
            })

    def _sort_key(item: dict[str, Any]) -> tuple[int, str]:
        if item.get("is_self"):
            return (0, "")
        if item.get("online") and not item.get("is_anchor"):
            return (1, str(item.get("ipv4") or ""))
        if item.get("is_anchor"):
            return (2, "")
        if item.get("conn_mode") == "unjoined_online":
            return (3, str(item.get("display_name") or ""))
        return (4, str(item.get("display_name") or ""))

    nodes.sort(key=_sort_key)

    online_nodes_list = [n for n in nodes if n["online"]]
    online_peers = [n for n in online_nodes_list if not n["is_self"]]
    offline_nodes_cnt = len(nodes) - len(online_nodes_list)
    direct_cnt = sum(1 for n in online_peers if n["conn_mode"] in ("direct", "private_hop"))
    dom_relay_cnt = sum(1 for n in online_peers if n["conn_mode"] in ("domestic_relay", "subnet_proxy"))

    best_peer_txt = f"{min(cluster_rtts)}ms" if cluster_rtts else (f"{anchor_rtt_ms}ms" if anchor_rtt_ms is not None else "运行中")
    has_v6 = any(":" in x for x in pub_ips)

    diagnosis = [
        {
            "severity": "ok",
            "code": "EASYTIER_CLUSTER_MESH_READY",
            "title": f"EasyTier TCP 组网运行中（在线 {len(online_nodes_list)}/{len(nodes)} 节点 · 最快跨网延迟 {best_peer_txt} · 0 海外 DERP）",
            "detail": (
                f"虚拟网 `{net_name}`（本机 `{self_vip}`，本地 SOCKS5 `127.0.0.1:{socks_port}`）已激活。"
                f"宿主 NAT 检测为 `{udp_nat or 'PortRestricted'}{' / TCP:' + tcp_nat if tcp_nat else ''}`"
                f"{'，具备公网 IPv6 直连能力' if has_v6 else ''}。"
                + (f" 原集群离线主机（{', '.join(offline_cluster_names)}）已保留在下方节点列表中。" if offline_cluster_names else "")
            ),
            "fix": (
                f"发现 {len(unjoined_online_names)} 台在线主机尚未安装 EasyTier（{', '.join(unjoined_online_names)}），点击对应行「一键下发入网」即可。"
                if unjoined_online_names
                else "点击右上角「子节点一键接入指南」可复制单行脚本，10 秒内接入新算力节点或开启本地浏览器加速代理。"
            ),
        },
        {
            "severity": "info",
            "code": "MULTI_HOST_ONBOARDING_GUIDE",
            "title": "多主机组网与免安装子网路由规则",
            "detail": (
                "① **跨网独立主机**（云服务器、异地办公机/GPU 机）：通过面板「SSH 远程下发」或运行仓库 `scripts/join-mesh.sh` 免 root 启动用户态服务（自动适配 x86_64 / ARM64）；"
                "② **同局域网内设备无需安装**：只要在已入网节点的「导出本机局域网子网 (-n)」中填入该设备的局域网 IP（`/32` 或 `/24`），全网即可直接路由访问。"
            ),
            "fix": "点击任意节点右侧的「备注」按钮可随时自定义该主机的显示名称、角色标签、局域网 IP 与默认 SSH 用户名。",
        },
    ]

    return {
        "provider_id": "easytier",
        "provider_name": "EasyTier",
        "available": True,
        "running": True,
        "backend_state": "Running",
        "network_label": f"Mesh: {net_name} ({self_vip}/24)",
        "self_virtual_ip": self_vip,
        "transport_headline": f"TCP 组网 ({best_peer_txt})",
        "transport_sub": f"NAT: {udp_nat or 'PortRestricted'}{'/' + tcp_nat if tcp_nat else ''} · 0 跨境绕行",
        "nodes": nodes,
        "unjoined_hosts": unjoined_online_names,
        "summary": {
            "total_nodes": len(nodes),
            "online_nodes": len(online_nodes_list),
            "online_peers": len(online_peers),
            "offline_peers": offline_nodes_cnt,
            "direct_peers": direct_cnt,
            "domestic_relay_peers": dom_relay_cnt,
            "derp_relay_peers": 0,
            "foreign_relay_peers": 0,
        },
        "diagnosis": diagnosis,
        "join_command": join_cmd,
        "join_commands": join_cmds,
    }


def _read_other_provider_topology(root: Path, provider_def: dict[str, Any], ts_topo: dict[str, Any]) -> dict[str, Any]:
    pid = str(provider_def["id"])
    st = load_network_state(root)
    cfg = ((st.get("providers_config") or {}).get(pid)) or {}
    pname = str(provider_def.get("short_label") or provider_def.get("name") or pid)
    local_ifaces = _read_local_ipv4_interfaces()
    self_lan_ip = local_ifaces[0]["ip"] if local_ifaces else ""

    if pid == "headscale-derp":
        dhost = str(cfg.get("derp_hostname") or "").strip()
        dport = str(cfg.get("derp_port") or "8443").strip()
        rid = str(cfg.get("region_id") or "901").strip()
        configured = bool(dhost and dhost != "derp.example.com")
        nodes = list(ts_topo.get("nodes") or [])
        cn_nodes = [n for n in nodes if not n.get("is_self") and n.get("online") and not n.get("relay_foreign")]
        foreign_nodes = [n for n in nodes if not n.get("is_self") and n.get("online") and n.get("relay_foreign")]
        return {
            "provider_id": pid,
            "provider_name": pname,
            "available": True,
            "running": bool(ts_topo.get("running")),
            "backend_state": "Configured" if configured else "PendingDERP",
            "network_label": f"Custom DERP Region #{rid}: {dhost or '待填写云主机 IP/域名'}:{dport}",
            "self_virtual_ip": ts_topo.get("self_virtual_ip") or "-",
            "transport_headline": f"自建 DERP #{rid}" if configured else "待配置 DERP 地址",
            "transport_sub": f"目标端点: {dhost or '未配置'}:{dport} · 基于 Tailscale 客户端",
            "nodes": nodes,
            "summary": ts_topo.get("summary") or {},
            "diagnosis": [
                {
                    "severity": "ok" if (configured and not foreign_nodes) else "warning",
                    "code": "CUSTOM_DERP_STATUS",
                    "title": (
                        f"自建 DERP 方案已激活（目标 {dhost}:{dport} · Region {rid}）"
                        if configured
                        else "已切换至「自建 DERP 方案」，请在配置中填写云服务器地址并同步 Tailscale ACL"
                    ),
                    "detail": (
                        f"当前仍有 {len(foreign_nodes)} 台在线节点使用官方海外 DERP；将插件生成的 `tailscale-acl-derpmap.json` 写入 Tailscale Admin Console → Access Controls 后即可切流。"
                        if foreign_nodes
                        else f"当前在线节点中已有 {len(cn_nodes)} 台处于自建/直连路径。"
                    ),
                    "fix": "点击下方「Headscale / 自建低延迟 DERP 插件 → 配置与清单」可一键复制 Docker Compose 与 ACL derpMap JSON。",
                }
            ],
            "join_command": "tailscale netcheck",
        }

    if pid == "wireguard-frp":
        s_addr = str(cfg.get("server_addr") or "frp.example.com").strip()
        s_port = int(str(cfg.get("server_port") or "7000").strip() or "7000")
        ports_txt = str(cfg.get("expose_ports") or "8090").strip()
        frp_running = False
        if not _is_temp_test_root(root):
            pr = subprocess.run(["pgrep", "-f", "frpc"], capture_output=True, text=True, timeout=1.0)
            frp_running = pr.returncode == 0
        nodes = [
            {
                "id": "frp-self",
                "profile_key": "frp-self",
                "provider": pid,
                "is_self": True,
                "hostname": socket.gethostname(),
                "display_name": f"{socket.gethostname()} (frpc 客户端)",
                "os": "linux",
                "ipv4": "127.0.0.1",
                "online": True,
                "conn_mode": "self",
                "conn_label": f"暴露端口: {ports_txt}",
                "relay_foreign": False,
                "endpoint_summary": f"frpc {'运行中' if frp_running else '待启动'}",
                "endpoint_detail": "transport.tcpMux = true",
                "rx_bytes": 0,
                "tx_bytes": 0,
                "live_rtt_ms": None,
                "probe_target": f"{s_addr}:{s_port}",
                "role": "内网穿透服务源宿主",
                "lan_hint": self_lan_ip,
                "note": "映射本地控制台与服务端口至公网服务器",
            },
            {
                "id": "frp-server",
                "profile_key": s_addr,
                "provider": pid,
                "is_self": False,
                "hostname": s_addr,
                "display_name": f"FRP / WG 中继服务端 ({s_addr})",
                "os": "linux",
                "ipv4": s_addr,
                "online": frp_running,
                "conn_mode": "direct" if frp_running else "offline",
                "conn_label": f"TCP 端口 :{s_port} ({'已连接' if frp_running else '待连接 frps'})",
                "relay_foreign": False,
                "endpoint_summary": f"Endpoint: {s_addr}:{s_port}",
                "endpoint_detail": f"远程映射端口: {ports_txt}",
                "rx_bytes": 0,
                "tx_bytes": 0,
                "live_rtt_ms": None,
                "probe_target": f"{s_addr}:{s_port}",
                "role": "公网 FRP / WireGuard 锚点服务器",
                "lan_hint": s_addr,
                "note": "点击右侧测速可检测该公网服务器端口可达性",
            },
        ]
        return {
            "provider_id": pid,
            "provider_name": pname,
            "available": True,
            "running": frp_running,
            "backend_state": "Running" if frp_running else "Configured",
            "network_label": f"FRP Server: {s_addr}:{s_port} (暴露 {ports_txt})",
            "self_virtual_ip": s_addr,
            "transport_headline": f"FRP TCP :{s_port}",
            "transport_sub": f"frpc 状态: {'运行中' if frp_running else '待启动（已生成 frpc-ui.toml）'}",
            "nodes": nodes,
            "summary": {
                "total_nodes": 2, "online_nodes": 2 if frp_running else 1, "online_peers": 1 if frp_running else 0,
                "offline_peers": 0 if frp_running else 1, "direct_peers": 1 if frp_running else 0,
                "domestic_relay_peers": 0, "derp_relay_peers": 0, "foreign_relay_peers": 0,
            },
            "diagnosis": [
                {
                    "severity": "ok" if frp_running else "info",
                    "code": "WG_FRP_MODE",
                    "title": f"已切换至 WireGuard / FRP 隧道方案（服务端 {s_addr}:{s_port}）",
                    "detail": "FRP 采用纯 TCP 多路复用 (`tcpMux = true`)，可穿透封锁 UDP 的企业防火墙。确保远端 VPS 已启动 `frps` 后，在本机运行插件目录中的 `frpc -c frpc-ui.toml` 即可生效。",
                    "fix": "若无自有公网 VPS，推荐直接切换至「EasyTier 插件」免服务器组建虚拟局域网。",
                }
            ],
            "join_command": f"frpc -c {_plugins_dir(root) / pid / 'frpc-ui.toml'}",
        }

    nid = str(cfg.get("network_id") or cfg.get("endpoint") or "未配置").strip()
    vip = str(cfg.get("virtual_ip") or nid or "-")
    bin_p = _resolve_provider_binary(root, provider_def)
    return {
        "provider_id": pid,
        "provider_name": pname,
        "available": bool(bin_p),
        "running": bool(bin_p),
        "backend_state": "Ready" if bin_p else "Configured",
        "network_label": f"{pname} 网络: {nid}",
        "self_virtual_ip": vip,
        "transport_headline": pname,
        "transport_sub": f"驱动二进制: {bin_p or '待执行安装脚本'}",
        "nodes": [
            {
                "id": f"{pid}-self",
                "profile_key": f"{pid}-self",
                "provider": pid,
                "is_self": True,
                "hostname": socket.gethostname(),
                "display_name": f"{socket.gethostname()} ({pname})",
                "os": "linux",
                "ipv4": vip,
                "online": True,
                "conn_mode": "self",
                "conn_label": f"当前首选组网驱动: {pname}",
                "relay_foreign": False,
                "endpoint_summary": f"网络标识: {nid}",
                "endpoint_detail": f"bin: {bin_p or 'manifest-only'}",
                "rx_bytes": 0,
                "tx_bytes": 0,
                "live_rtt_ms": None,
                "probe_target": "",
                "role": "当前控制面宿主",
                "lan_hint": self_lan_ip,
                "note": provider_def.get("tagline") or "",
            }
        ],
        "summary": {
            "total_nodes": 1, "online_nodes": 1, "online_peers": 0, "offline_peers": 0,
            "direct_peers": 0, "domestic_relay_peers": 0, "derp_relay_peers": 0, "foreign_relay_peers": 0,
        },
        "diagnosis": [
            {
                "severity": "info",
                "code": f"{pid.upper()}_ACTIVE",
                "title": f"当前已切换至「{pname}」组网方案",
                "detail": f"插件目录已就绪（网络/端点参数: `{nid}`）。点击下方卡片「配置与清单」可查看或修改入网脚本与启动参数。",
                "fix": "如需免 root 即开即用的 TCP 异地组网，可随时切换至「EasyTier 插件」。",
            }
        ],
        "join_command": str(provider_def.get("install_script_preview") or ""),
    }


def run_tailscale_netcheck() -> dict[str, Any]:
    ts_cmd = _find_tailscale_cmd()
    t0 = time.time()
    try:
        r = subprocess.run([*ts_cmd, "netcheck", "--format=json"], capture_output=True, text=True, timeout=10.0)
        if r.returncode == 0 and r.stdout.strip().startswith("{"):
            raw = json.loads(r.stdout)
            lat_map = raw.get("RegionLatency") or {}
            DERP_REGION_NAMES = {
                1: ("nyc", "New York City"), 2: ("sfo", "San Francisco"), 3: ("sin", "Singapore"),
                4: ("fra", "Frankfurt"), 5: ("syd", "Sydney"), 6: ("blr", "Bangalore"),
                7: ("tok", "Tokyo"), 8: ("lhr", "London"), 9: ("dfw", "Dallas"),
                10: ("sea", "Seattle"), 11: ("sao", "São Paulo"), 12: ("ord", "Chicago"),
                13: ("den", "Denver"), 14: ("ams", "Amsterdam"), 15: ("jnb", "Johannesburg"),
                16: ("mia", "Miami"), 17: ("lax", "Los Angeles"), 18: ("par", "Paris"),
                19: ("mad", "Madrid"), 20: ("hkg", "Hong Kong"), 21: ("tor", "Toronto"),
                22: ("waw", "Warsaw"), 23: ("dbi", "Dubai"), 24: ("hon", "Honolulu"),
                25: ("nai", "Nairobi"), 26: ("nue", "Nuremberg"), 27: ("hel", "Helsinki"),
                28: ("iad", "Ashburn"),
            }
            derp_latencies = []
            for rid, ns in lat_map.items():
                ms = round(float(ns) / 1e6, 1) if float(ns) > 10000 else round(float(ns), 1)
                rid_int = int(rid) if str(rid).isdigit() else 0
                code, rname = DERP_REGION_NAMES.get(rid_int, (f"r{rid}", f"Region #{rid}"))
                derp_latencies.append({
                    "region": str(rid),
                    "code": code,
                    "name": rname,
                    "ms": ms,
                    "foreign": rid_int < 900 and code not in ("sha", "bjs", "can"),
                })
            derp_latencies.sort(key=lambda x: x["ms"])
            pref_id = raw.get("PreferredDERP")
            pref_code, pref_name = DERP_REGION_NAMES.get(int(pref_id) if str(pref_id).isdigit() else 0, ("", str(pref_id or "")))
            parsed = {
                "ok": True,
                "udp": bool(raw.get("UDP")),
                "ipv4": bool(raw.get("IPv4")),
                "ipv6": bool(raw.get("IPv6")),
                "global_v4": str(raw.get("GlobalV4") or ""),
                "global_v6": str(raw.get("GlobalV6") or ""),
                "mapping_varies_by_dest_ip": raw.get("MappingVariesByDestIP"),
                "hair_pinning": raw.get("HairPinning"),
                "port_mapping": ", ".join([k for k in ("UPnP", "PMP", "PCP") if raw.get(k) is True]) or "未启用/不支持",
                "preferred_derp": pref_id,
                "nearest_derp": f"{pref_name} ({pref_code})" if pref_code else (derp_latencies[0]["name"] if derp_latencies else ""),
                "derp_latencies": derp_latencies[:10],
                "checked_at": int(time.time()),
                "elapsed_ms": round((time.time() - t0) * 1000, 1),
            }
            _NETCHECK_CACHE["ts"] = time.time()
            _NETCHECK_CACHE["data"] = parsed
            return parsed
    except Exception:
        pass

    try:
        r = subprocess.run([*ts_cmd, "netcheck"], capture_output=True, text=True, timeout=10.0)
        txt = (r.stdout or "") + "\n" + (r.stderr or "")
        def _extract(pat: str) -> str:
            m = re.search(pat, txt)
            return m.group(1).strip() if m else ""
        lats: list[dict[str, Any]] = []
        for m in re.finditer(r"-\s+([a-z]{3}):\s+([0-9.]+)ms\s+\(([^)]+)\)", txt):
            code = m.group(1)
            lats.append({
                "code": code,
                "ms": float(m.group(2)),
                "name": m.group(3),
                "foreign": _derp_info(code)["foreign"],
            })
        parsed = {
            "ok": r.returncode == 0,
            "udp": _extract(r"\*\s*UDP:\s*(\S+)").lower() == "true",
            "global_v4": _extract(r"\*\s*IPv4:\s*yes,\s*(\S+)"),
            "global_v6": _extract(r"\*\s*IPv6:\s*yes,\s*(\S+)"),
            "ipv6": "IPv6: yes" in txt,
            "mapping_varies_by_dest_ip": _extract(r"\*\s*MappingVariesByDestIP:\s*(\S+)").lower() == "true",
            "port_mapping": _extract(r"\*\s*PortMapping:\s*(.*)"),
            "nearest_derp": _extract(r"\*\s*Nearest DERP:\s*(.*)"),
            "derp_latencies": lats[:10],
            "checked_at": int(time.time()),
            "elapsed_ms": round((time.time() - t0) * 1000, 1),
        }
        _NETCHECK_CACHE["ts"] = time.time()
        _NETCHECK_CACHE["data"] = parsed
        return parsed
    except Exception as exc:
        return {"ok": False, "error": str(exc), "checked_at": int(time.time())}


def _build_tailscale_diagnosis(
    self_node: dict[str, Any],
    peers: list[dict[str, Any]],
    netcheck: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    foreign_peers = [p for p in peers if p["online"] and p["conn_mode"] == "derp_foreign"]
    self_derp = _derp_info(self_node.get("relay_code") or "")

    if self_derp["foreign"] or foreign_peers:
        affected = "、".join(f"{p['display_name']}({p['relay_code'].upper()})" for p in foreign_peers[:5]) or self_node["display_name"]
        items.append({
            "severity": "warning",
            "code": "FOREIGN_DERP_RELAY",
            "title": f"检测到海外 DERP 中继绕行（当前宿主 HomeDERP: {self_node.get('relay_city')}）",
            "detail": (
                f"Tailscale 官方在中国大陆无公共 DERP 服务器。当前未能建立 UDP P2P 直连的节点（{affected}）"
                "正通过海外 HTTPS TCP/443 中继转发，往返延迟显著升高。"
            ),
            "fix": "在下方插件中心一键安装并切换至「EasyTier 插件」（原生支持 TCP 组网与就近节点穿透），或使用「Headscale / 自建低延迟 DERP 插件」。",
        })

    if netcheck and isinstance(netcheck, dict) and netcheck.get("ok"):
        nat_sym = bool(netcheck.get("mapping_varies_by_dest_ip"))
        udp_ok = bool(netcheck.get("udp"))
        v6_ok = bool(netcheck.get("ipv6"))
        items.append({
            "severity": "warning" if (nat_sym or not udp_ok) else "info",
            "code": "NAT_AND_UDP_CAPABILITY",
            "title": f"宿主网络特征：UDP {'可达' if udp_ok else '受阻'} · {'对称型 NAT' if nat_sym else '锥形 NAT'} · IPv6 {'已就绪' if v6_ok else '未就绪'}",
            "detail": (
                f"实测公网出口 `{netcheck.get('global_v4') or '未知'}`，端口映射 `{netcheck.get('port_mapping') or '无'}`。"
                "若对端位于企业防火墙（禁出站 UDP）或双端均为 CGNAT/对称型 NAT，纯 UDP STUN 打洞无法穿透。"
            ),
            "fix": "当两端处于同一物理局域网时可直接通过局域网 IP 零延迟访问；跨网 UDP 受阻时建议启用支持 TCP 协议的组网插件。",
        })
    else:
        items.append({
            "severity": "info",
            "code": "UDP_HOLE_PUNCH_GUIDE",
            "title": "UDP 打洞直连条件说明",
            "detail": "WireGuard P2P 打洞要求至少一端具备锥形 NAT（或公网 IPv6 / UPnP 端口映射），且双方网络防火墙放行出站 UDP 流量（若开启全局代理 TUN 需排除组网进程）。",
            "fix": "点击右上角「运行 NAT 与链路深度探测」可实测当前宿主 NAT 类型与全球中继延迟。",
        })
    return items


def _socks5_tcp_ping(socks_port: int, host: str, port: int, timeout: float = 3.0) -> tuple[bool, float, str]:
    t0 = time.monotonic()
    s = socket.create_connection(("127.0.0.1", socks_port), timeout=1.0)
    s.settimeout(timeout)
    try:
        s.sendall(b"\x05\x01\x00")
        if s.recv(2) != b"\x05\x00":
            return False, 0.0, "SOCKS5 handshake failed"
        try:
            addr_b = b"\x01" + socket.inet_aton(host)
        except OSError:
            hb = host.encode("ascii")
            addr_b = b"\x03" + bytes([len(hb)]) + hb
        s.sendall(b"\x05\x01\x00" + addr_b + struct.pack("!H", port))
        rep = s.recv(10)
        if len(rep) < 2 or rep[1] != 0:
            return False, 0.0, f"SOCKS5 connect code={rep[1] if len(rep) > 1 else 'EOF'}"
        rtt_ms = round((time.monotonic() - t0) * 1000.0, 1)
        return True, rtt_ms, f"EasyTier TCP 数据面 (:{socks_port})"
    finally:
        s.close()


def ping_mesh_peer(target: str, count: int = 2, provider_id: str = "tailscale", root: Path | None = None) -> dict[str, Any]:
    target = str(target or "").strip()
    if not target or not re.match(r"^[A-Za-z0-9._:-]{1,128}$", target):
        raise ValueError("目标地址格式非法")
    count = max(1, min(int(count or 2), 4))
    pid = str(provider_id or "tailscale").strip().lower()
    t0 = time.time()

    host_only = target
    explicit_port: int | None = None
    if ":" in target and not target.startswith("["):
        h_part, p_part = target.rsplit(":", 1)
        if p_part.isdigit():
            host_only = h_part
            explicit_port = int(p_part)

    profiles = get_peer_profiles(root) if root is not None else {}
    prof = lookup_peer_profile(profiles, host_only)

    if pid == "easytier":
        socks_port = EASYTIER_DEFAULT_SOCKS
        if root is not None:
            st = load_network_state(root)
            socks_port = int(str(((st.get("providers_config") or {}).get("easytier") or {}).get("socks5_port") or EASYTIER_DEFAULT_SOCKS))

        probe_port = explicit_port or int(prof.get("probe_port") or 22)
        pongs: list[dict[str, Any]] = []

        if probe_port == 11010:
            for _ in range(count):
                st_t = time.monotonic()
                try:
                    sk = socket.create_connection((host_only, probe_port), timeout=2.5)
                    sk.close()
                    ms = round((time.monotonic() - st_t) * 1000.0, 1)
                    pongs.append({"peer": host_only, "ip": target, "via": "TCP P2P 直连锚点", "is_direct": True, "rtt_ms": ms})
                except Exception:
                    pass
        else:
            connect_host = prof.get("lan_hint") if (host_only.startswith("10.144.") and prof.get("lan_hint")) else host_only
            for _ in range(count):
                try:
                    ok, ms, via_lbl = _socks5_tcp_ping(socks_port, connect_host, probe_port, timeout=3.0)
                    if ok:
                        pongs.append({"peer": host_only, "ip": f"{connect_host}:{probe_port}", "via": via_lbl, "is_direct": True, "rtt_ms": ms})
                except Exception:
                    pass

        if pongs:
            best = min(pongs, key=lambda x: x["rtt_ms"])
            return {
                "ok": True,
                "method": "easytier_tcp_probe",
                "provider_id": "easytier",
                "target": target,
                "direct_established": True,
                "foreign_routed": False,
                "best_via": best["via"],
                "best_rtt_ms": best["rtt_ms"],
                "pongs": pongs,
                "elapsed_ms": round((time.time() - t0) * 1000, 1),
            }

    if explicit_port is not None and pid != "tailscale":
        pongs = []
        for _ in range(count):
            st_t = time.monotonic()
            try:
                sk = socket.create_connection((host_only, explicit_port), timeout=2.5)
                sk.close()
                pongs.append({
                    "peer": host_only, "ip": target, "via": f"TCP :{explicit_port}",
                    "is_direct": True, "rtt_ms": round((time.monotonic() - st_t) * 1000.0, 1),
                })
            except Exception:
                pass
        if pongs:
            best = min(pongs, key=lambda x: x["rtt_ms"])
            return {
                "ok": True, "method": "tcp_connect", "provider_id": pid, "target": target,
                "direct_established": True, "best_via": best["via"], "best_rtt_ms": best["rtt_ms"], "pongs": pongs,
            }

    raw_out = ""
    if pid in ("tailscale", "headscale-derp") and (host_only.startswith("100.") or not re.match(r"^\d+\.\d+\.\d+\.\d+$", host_only)):
        ts_cmd = _find_tailscale_cmd()
        try:
            r = subprocess.run(
                [*ts_cmd, "ping", "--c", str(count), "--timeout", "2s", host_only],
                capture_output=True,
                text=True,
                timeout=count * 2.8 + 1.5,
            )
            raw_out = ((r.stdout or "") + "\n" + (r.stderr or "")).strip()
            pongs = []
            for m in re.finditer(r"pong from\s+(\S+)\s+\(([^)]+)\)\s+via\s+(\S+)\s+in\s+([0-9.]+)(ms|s)", raw_out):
                val = float(m.group(4)) * (1000.0 if m.group(5) == "s" else 1.0)
                via = m.group(3)
                pongs.append({
                    "peer": m.group(1),
                    "ip": m.group(2),
                    "via": via,
                    "is_direct": not via.upper().startswith("DERP("),
                    "rtt_ms": round(val, 1),
                })
            if pongs:
                best = min(pongs, key=lambda x: x["rtt_ms"])
                return {
                    "ok": True,
                    "method": "tailscale_ping",
                    "provider_id": pid,
                    "target": target,
                    "direct_established": any(x["is_direct"] for x in pongs),
                    "foreign_routed": best["via"].upper().startswith("DERP("),
                    "best_via": best["via"],
                    "best_rtt_ms": best["rtt_ms"],
                    "pongs": pongs,
                    "raw": raw_out,
                    "elapsed_ms": round((time.time() - t0) * 1000, 1),
                }
        except Exception as exc:
            raw_out = str(exc)

    try:
        r2 = subprocess.run(
            ["ping", "-c", str(count), "-W", "2", host_only],
            capture_output=True,
            text=True,
            timeout=count * 2.5 + 1.0,
        )
        txt = ((r2.stdout or "") + "\n" + (r2.stderr or "")).strip()
        rtts = [float(m.group(1)) for m in re.finditer(r"time=([0-9.]+)\s*ms", txt)]
        if rtts:
            return {
                "ok": True,
                "method": "icmp_ping",
                "provider_id": pid,
                "target": target,
                "direct_established": True,
                "best_via": "物理/LAN ICMP 直连",
                "best_rtt_ms": round(min(rtts), 1),
                "pongs": [{"peer": host_only, "ip": host_only, "via": "LAN ICMP", "is_direct": True, "rtt_ms": round(v, 1)} for v in rtts],
                "raw": txt,
                "elapsed_ms": round((time.time() - t0) * 1000, 1),
            }
        return {"ok": False, "target": target, "error": txt or raw_out or "不可达", "raw": txt or raw_out}
    except Exception as exc:
        return {"ok": False, "target": target, "error": str(exc), "raw": raw_out}


def list_network_providers(root: Path) -> list[dict[str, Any]]:
    state = load_network_state(root)
    active_id = str(state.get("active_provider") or "tailscale")
    cfgs = state.get("providers_config") if isinstance(state.get("providers_config"), dict) else {}
    installed_meta = state.get("installed_plugins") if isinstance(state.get("installed_plugins"), dict) else {}
    custom_plugins = state.get("custom_plugins") if isinstance(state.get("custom_plugins"), list) else []

    out: list[dict[str, Any]] = []
    for pdef in [*BUILTIN_PROVIDERS, *custom_plugins]:
        pid = str(pdef.get("id") or "")
        if not pid:
            continue
        bin_path = _resolve_provider_binary(root, pdef)
        plugin_meta = installed_meta.get(pid) if isinstance(installed_meta.get(pid), dict) else {}
        pdir = _plugins_dir(root) / pid
        manifest_file = pdir / "manifest.json"
        is_installed = bool(pdef.get("builtin")) or bool(bin_path) or bool(plugin_meta.get("installed")) or manifest_file.exists()

        running = False
        version = str(plugin_meta.get("version") or "")
        if pid == "tailscale":
            running = bool(bin_path)
        elif pid == "easytier" and bin_path and not _is_temp_test_root(root):
            try:
                pr = subprocess.run(["pgrep", "-f", "easytier-core"], capture_output=True, text=True, timeout=1.0)
                running = pr.returncode == 0
                if not version:
                    vr = subprocess.run([bin_path, "--version"], capture_output=True, text=True, timeout=1.5)
                    version = (vr.stdout or vr.stderr or "").strip().splitlines()[0] if (vr.stdout or vr.stderr) else ""
            except Exception:
                pass
        elif pid == "zerotier" and bin_path and not _is_temp_test_root(root):
            try:
                pr = subprocess.run(["pgrep", "-f", "zerotier-one"], capture_output=True, text=True, timeout=1.0)
                running = pr.returncode == 0
            except Exception:
                pass

        artifacts: list[dict[str, str]] = []
        if pdir.is_dir():
            for fp in sorted(pdir.glob("*")):
                if fp.is_file() and fp.suffix in (".json", ".toml", ".yaml", ".yml", ".conf", ".sh", ".md"):
                    try:
                        artifacts.append({"name": fp.name, "path": str(fp), "preview": fp.read_text(encoding="utf-8", errors="replace")[:4000]})
                    except Exception:
                        pass

        out.append({
            **pdef,
            "installed": is_installed,
            "active": pid == active_id,
            "running": running,
            "binary_path": bin_path,
            "version": version,
            "config": cfgs.get(pid) or {},
            "plugin_dir": str(pdir),
            "artifacts": artifacts,
            "installed_at": plugin_meta.get("installed_at") or 0,
        })
    return out


def _render_plugin_artifacts(root: Path, provider_id: str, cfg: dict[str, Any]) -> list[str]:
    pdir = _plugins_dir(root) / provider_id
    pdir.mkdir(parents=True, exist_ok=True)
    written: list[str] = []

    if provider_id == "headscale-derp":
        host = str(cfg.get("derp_hostname") or "derp.example.com").strip()
        dport = int(str(cfg.get("derp_port") or "8443").strip() or "8443")
        sport = int(str(cfg.get("stun_port") or "3478").strip() or "3478")
        rid = int(str(cfg.get("region_id") or "901").strip() or "901")
        is_ip = bool(re.match(r"^\d+\.\d+\.\d+\.\d+$", host))
        compose = (
            "services:\n"
            "  derper:\n"
            "    image: fredliang/derper:latest\n"
            "    container_name: tailscale-derper-custom\n"
            "    restart: always\n"
            "    ports:\n"
            f"      - \"{dport}:{dport}/tcp\"\n"
            f"      - \"{sport}:{sport}/udp\"\n"
            "    environment:\n"
            f"      - DERP_DOMAIN={host}\n"
            f"      - DERP_ADDR=:{dport}\n"
            f"      - DERP_STUN_PORT={sport}\n"
            f"      - DERP_CERT_MODE={'manual' if is_ip else 'letsencrypt'}\n"
            "      - DERP_VERIFY_CLIENTS=false\n"
        )
        acl_derpmap = {
            "derpMap": {
                "OmitDefaultRegions": False,
                "Regions": {
                    str(rid): {
                        "RegionID": rid,
                        "RegionCode": "sha",
                        "RegionName": "Custom Low-Latency DERP",
                        "Nodes": [
                            {
                                "Name": f"{rid}a",
                                "RegionID": rid,
                                "HostName": host,
                                **({"IPv4": host, "InsecureForTests": True} if is_ip else {}),
                                "DERPPort": dport,
                                "STUNPort": sport,
                            }
                        ],
                    }
                },
            }
        }
        f1 = pdir / "docker-compose.derper.yml"
        f2 = pdir / "tailscale-acl-derpmap.json"
        f1.write_text(compose, encoding="utf-8")
        f2.write_text(json.dumps(acl_derpmap, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        written.extend([str(f1), str(f2)])

    elif provider_id == "easytier":
        defaults = _generate_default_easytier_cfg(root)
        net_name = str(cfg.get("network_name") or defaults["network_name"]).strip()
        secret = str(cfg.get("network_secret") or defaults["network_secret"]).strip()
        ipv4 = str(cfg.get("ipv4") or "10.144.144.1").strip()
        socks_port = str(cfg.get("socks5_port") or EASYTIER_DEFAULT_SOCKS).strip()
        peers_raw = [x.strip() for x in re.split(r"[,;\s]+", str(cfg.get("peers") or DEFAULT_PUBLIC_EASYTIER_PEER)) if x.strip()]
        cidrs_raw = [x.strip() for x in re.split(r"[,;\s]+", str(cfg.get("proxy_cidrs") or "")) if x.strip()]
        bin_p = pdir / "easytier-core"
        exec_bin = str(bin_p) if bin_p.exists() else "easytier-core"
        peer_flags = " ".join(f"-p {sh_quote(x)}" for x in peers_raw)
        cidr_flags = " ".join(f"-n {sh_quote(x)}" for x in cidrs_raw)
        start_sh = (
            "#!/usr/bin/env bash\n"
            "# EasyTier Userspace TCP Mesh Launcher (no root required)\n"
            "set -euo pipefail\n"
            f"exec {exec_bin} --no-tun --use-smoltcp -i {sh_quote(ipv4)} {cidr_flags} "
            f"--network-name {sh_quote(net_name)} --network-secret {sh_quote(secret)} "
            f"{peer_flags} --default-protocol tcp --disable-udp-hole-punching --latency-first "
            f"--multi-thread -l tcp://0.0.0.0:11010 -r 127.0.0.1:15888 --socks5 {sh_quote(socks_port)}\n"
        )
        f1 = pdir / "start-easytier-mesh.sh"
        f1.write_text(start_sh, encoding="utf-8")
        os.chmod(f1, 0o700)
        written.append(str(f1))

    elif provider_id == "wireguard-frp":
        s_addr = str(cfg.get("server_addr") or "frp.example.com").strip()
        s_port = int(str(cfg.get("server_port") or "7000").strip() or "7000")
        tok = str(cfg.get("auth_token") or secrets.token_urlsafe(12)).strip()
        toml_txt = (
            f'serverAddr = "{s_addr}"\n'
            f"serverPort = {s_port}\n"
            'transport.protocol = "tcp"\n'
            "transport.tcpMux = true\n"
            f'auth.token = "{tok}"\n\n'
            "[[proxies]]\n"
            'name = "aigroupchat-webui-8090"\n'
            'type = "tcp"\n'
            'localIP = "127.0.0.1"\n'
            "localPort = 8090\n"
            "remotePort = 18090\n"
        )
        f1 = pdir / "frpc-ui.toml"
        f1.write_text(toml_txt, encoding="utf-8")
        os.chmod(f1, 0o600)
        written.append(str(f1))

    elif provider_id == "zerotier":
        nid = str(cfg.get("network_id") or "<YOUR_16_DIGIT_NETWORK_ID>").strip()
        mid = str(cfg.get("moon_id") or "").strip()
        sh_txt = (
            "#!/usr/bin/env bash\nset -euo pipefail\n"
            "command -v zerotier-cli >/dev/null || curl -s https://install.zerotier.com | sudo bash\n"
            f"sudo zerotier-cli join {sh_quote(nid)}\n"
            + (f"sudo zerotier-cli orbit {sh_quote(mid)} {sh_quote(mid)}\n" if mid else "")
        )
        f1 = pdir / "join-zerotier.sh"
        f1.write_text(sh_txt, encoding="utf-8")
        os.chmod(f1, 0o755)
        written.append(str(f1))

    manifest = pdir / "manifest.json"
    manifest.write_text(
        json.dumps({"provider_id": provider_id, "updated_at": int(time.time()), "artifacts": written}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return written


def _local_port_up(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.4):
            return True
    except OSError:
        return False


def start_plugin_install_job(root: Path, provider_id: str, config: dict[str, Any] | None = None) -> dict[str, Any]:
    provider_id = str(provider_id or "").strip().lower()
    state = load_network_state(root)
    all_defs = {p["id"]: p for p in [*BUILTIN_PROVIDERS, *(state.get("custom_plugins") or [])] if isinstance(p, dict) and p.get("id")}
    if provider_id not in all_defs:
        raise ValueError(f"未知组网插件: {provider_id}")
    pdef = all_defs[provider_id]

    if isinstance(config, dict) and config:
        state.setdefault("providers_config", {})[provider_id] = {
            **(state.get("providers_config", {}).get(provider_id) or {}),
            **config,
        }
        save_network_state(root, state)

    job_id = "netpkg_" + uuid.uuid4().hex[:12]
    job = {
        "job_id": job_id,
        "provider_id": provider_id,
        "state": "running",
        "logs": [f"[{time.strftime('%H:%M:%S')}] 开始准备安装组网插件: {pdef.get('name')} ({provider_id})"],
        "started_at": time.time(),
        "finished_at": None,
        "error": "",
    }
    with _JOBS_LOCK:
        _INSTALL_JOBS[job_id] = job

    def _worker() -> None:
        pdir = _plugins_dir(root) / provider_id
        pdir.mkdir(parents=True, exist_ok=True)

        def _append(line: str) -> None:
            with _JOBS_LOCK:
                job["logs"].append(f"[{time.strftime('%H:%M:%S')}] {line}")

        try:
            st = load_network_state(root)
            cfg = (st.get("providers_config") or {}).get(provider_id) or {}
            kind = str(pdef.get("install_kind") or "manifest_only")
            version_str = "v1.0-plugin"

            if kind == "easytier_release":
                arch = easytier_arch_slug()
                _append(f"正在检测本机 CPU 架构 ({arch} Linux) 与 EasyTier 可执行文件...")
                existing = _resolve_provider_binary(root, pdef)
                if existing:
                    _append(f"检测到已就绪可执行文件: {existing}")
                    version_str = EASYTIER_VERSION
                else:
                    urls = [
                        f"https://ghfast.top/https://github.com/EasyTier/EasyTier/releases/download/{EASYTIER_VERSION}/easytier-linux-{arch}-{EASYTIER_VERSION}.zip",
                        f"https://github.com/EasyTier/EasyTier/releases/download/{EASYTIER_VERSION}/easytier-linux-{arch}-{EASYTIER_VERSION}.zip",
                    ]
                    zip_dest = pdir / "easytier.zip"
                    downloaded = False
                    for u in urls:
                        _append(f"尝试下载: {u}")
                        cmd = ["curl", "-fL", "--connect-timeout", "8", "-m", "45", "-o", str(zip_dest), u]
                        if "github.com" in u and "ghfast" not in u and _local_port_up(7890):
                            cmd = ["curl", "-x", "http://127.0.0.1:7890", "-fL", "--connect-timeout", "8", "-m", "45", "-o", str(zip_dest), u]
                        r = subprocess.run(cmd, capture_output=True, text=True, timeout=55)
                        if r.returncode == 0 and zip_dest.exists() and zip_dest.stat().st_size > 100_000:
                            downloaded = True
                            _append(f"下载成功 ({round(zip_dest.stat().st_size / 1048576, 2)} MB)，正在解压...")
                            break
                    if downloaded:
                        import zipfile
                        with zipfile.ZipFile(zip_dest, "r") as zf:
                            for member in zf.namelist():
                                base = Path(member).name
                                if base in ("easytier-core", "easytier-cli", "easytier-web"):
                                    target_fp = pdir / base
                                    target_fp.write_bytes(zf.read(member))
                                    os.chmod(target_fp, 0o755)
                                    _append(f"已部署二进制: {target_fp}")
                        zip_dest.unlink(missing_ok=True)
                        version_str = EASYTIER_VERSION
                    else:
                        _append("外网直拉超时，已降级生成离线启动脚本配置。")
                        version_str = "launcher-ready"

            written = _render_plugin_artifacts(root, provider_id, cfg)
            for wf in written:
                _append(f"已生成组网配置文件: {wf}")

            if provider_id == "easytier" and _resolve_provider_binary(root, pdef):
                _append("正在同步并启动用户态 systemd 服务 easytier-mesh.service...")
                svc_res = reconcile_easytier_service(root, cfg, action="ensure")
                _append(f"easytier-mesh.service 状态: {'active (运行中)' if svc_res.get('running') else svc_res}")

            st = load_network_state(root)
            st.setdefault("installed_plugins", {})[provider_id] = {
                "installed": True,
                "version": version_str,
                "installed_at": int(time.time()),
            }
            save_network_state(root, st)
            _append("插件安装与服务就绪。")
            with _JOBS_LOCK:
                job["state"] = "succeeded"
                job["finished_at"] = time.time()
        except Exception as exc:
            _append(f"安装异常: {exc}")
            with _JOBS_LOCK:
                job["state"] = "failed"
                job["error"] = str(exc)
                job["finished_at"] = time.time()

    threading.Thread(target=_worker, daemon=True).start()
    return dict(job)


def get_plugin_install_job(job_id: str) -> dict[str, Any]:
    with _JOBS_LOCK:
        job = _INSTALL_JOBS.get(job_id)
        if not job:
            raise KeyError(f"未找到安装任务: {job_id}")
        return {**job, "logs": list(job["logs"])}


def register_custom_plugin(root: Path, payload: dict[str, Any]) -> dict[str, Any]:
    raw_id = re.sub(r"[^a-z0-9_-]", "-", str(payload.get("id") or payload.get("name") or "").strip().lower()).strip("-")
    if not raw_id or len(raw_id) < 2:
        raise ValueError("插件 ID 不能为空（需至少 2 位字母/数字）")
    name = str(payload.get("name") or raw_id).strip()
    tagline = str(payload.get("tagline") or "用户自定义扩展组网插件").strip()
    binary = str(payload.get("binary") or raw_id).strip()
    install_cmd = str(payload.get("install_cmd") or "").strip()
    protocols = [x.strip() for x in str(payload.get("protocols") or "Custom Overlay").split(",") if x.strip()]

    st = load_network_state(root)
    existing_ids = {p["id"] for p in [*BUILTIN_PROVIDERS, *(st.get("custom_plugins") or [])]}
    if raw_id in existing_ids:
        raise ValueError(f"插件 ID `{raw_id}` 已存在")

    entry = {
        "id": raw_id,
        "name": name,
        "short_label": name[:12],
        "category": "custom",
        "tagline": tagline,
        "protocols": protocols or ["Custom Mesh"],
        "china_relay_note": str(payload.get("china_relay_note") or "用户自定义组网驱动插件。"),
        "supports_tcp_punch": True,
        "builtin": False,
        "binaries": [binary, f"{{plugin_dir}}/{Path(binary).name}"],
        "install_kind": "custom_manifest",
        "install_script_preview": install_cmd,
        "config_schema": [
            {"key": "endpoint", "label": "服务端 / 中继 Endpoint", "placeholder": "tcp://relay.example.com:11010"},
            {"key": "virtual_ip", "label": "本机虚拟网段 IP", "placeholder": "10.88.0.1"},
            {"key": "extra_args", "label": "启动附加参数", "placeholder": "--token xxx"},
        ],
        "install_guide": install_cmd or "自定义插件配置保存后落盘至 state/network_plugins/ 目录。",
    }
    st.setdefault("custom_plugins", []).append(entry)
    st.setdefault("installed_plugins", {})[raw_id] = {"installed": True, "version": "custom", "installed_at": int(time.time())}
    pdir = _plugins_dir(root) / raw_id
    pdir.mkdir(parents=True, exist_ok=True)
    if install_cmd:
        sh_fp = pdir / "custom-plugin.sh"
        sh_fp.write_text(f"#!/usr/bin/env bash\nset -euo pipefail\n{install_cmd}\n", encoding="utf-8")
        os.chmod(sh_fp, 0o700)
    (pdir / "manifest.json").write_text(json.dumps(entry, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    save_network_state(root, st)
    return entry


def uninstall_plugin(root: Path, provider_id: str) -> dict[str, Any]:
    provider_id = str(provider_id or "").strip().lower()
    if provider_id == "tailscale":
        raise ValueError("Tailscale 为系统内置基础组网底座，不可卸载")
    if provider_id == "easytier" and not _is_temp_test_root(root):
        reconcile_easytier_service(root, {}, action="stop")
    st = load_network_state(root)
    (st.get("installed_plugins") or {}).pop(provider_id, None)
    st["custom_plugins"] = [p for p in (st.get("custom_plugins") or []) if p.get("id") != provider_id]
    if st.get("active_provider") == provider_id:
        st["active_provider"] = "tailscale"
    pdir = _plugins_dir(root) / provider_id
    if pdir.exists():
        shutil.rmtree(pdir, ignore_errors=True)
    save_network_state(root, st)
    return {"ok": True, "active_provider": st["active_provider"]}


def switch_or_configure_provider(root: Path, payload: dict[str, Any]) -> dict[str, Any]:
    provider_id = str(payload.get("provider_id") or "").strip().lower()
    if not provider_id:
        raise ValueError("缺少 provider_id")
    st = load_network_state(root)
    valid_ids = {p["id"] for p in [*BUILTIN_PROVIDERS, *(st.get("custom_plugins") or [])]}
    if provider_id not in valid_ids:
        raise ValueError(f"未知的组网方式: {provider_id}")

    cur_cfg = ((st.get("providers_config") or {}).get(provider_id) or {}).copy()
    cfg_updated = False
    if isinstance(payload.get("config"), dict):
        cur_cfg.update(payload["config"])
        st.setdefault("providers_config", {})[provider_id] = cur_cfg
        _render_plugin_artifacts(root, provider_id, cur_cfg)
        cfg_updated = True

    if payload.get("set_active", True):
        st["active_provider"] = provider_id

    if isinstance(payload.get("peer_notes"), dict):
        notes = st.get("peer_notes") if isinstance(st.get("peer_notes"), dict) else {}
        for k, v in payload["peer_notes"].items():
            notes[str(k)] = str(v)
        st["peer_notes"] = notes

    save_network_state(root, st)

    if provider_id == "easytier" and (payload.get("set_active", True) or cfg_updated):
        reconcile_easytier_service(root, cur_cfg, action="restart" if cfg_updated else "ensure")

    return build_network_payload(root, include_netcheck=False)


def start_peer_deploy_job(root: Path, payload: dict[str, Any]) -> dict[str, Any]:
    """One-click remote SSH deployment of EasyTier daemon onto another cluster Linux machine (x86_64/aarch64/armv7)."""
    ssh_target = str(payload.get("ssh_target") or "").strip()
    if not ssh_target or not re.match(r"^[A-Za-z0-9._-]+@[A-Za-z0-9._-]+(?::\d+)?$", ssh_target):
        raise ValueError("请提供合法的 SSH 目标（例如 user@192.168.1.50 或 root@203.0.113.10:22）")
    virtual_ip = str(payload.get("virtual_ip") or "").strip()
    if virtual_ip and not re.match(r"^10\.\d+\.\d+\.\d+$", virtual_ip):
        raise ValueError("虚拟 IP 需为 10.x.x.x 格式（留空则自动使用 -d DHCP 分配）")

    st = load_network_state(root)
    cfg = ((st.get("providers_config") or {}).get("easytier")) or _generate_default_easytier_cfg(root)
    pdir = _plugins_dir(root) / "easytier"
    core_fp = pdir / "easytier-core"
    cli_fp = pdir / "easytier-cli"
    local_arch = easytier_arch_slug()

    job_id = "etpeer_" + uuid.uuid4().hex[:10]
    job = {
        "job_id": job_id,
        "provider_id": "easytier",
        "state": "running",
        "logs": [f"[{time.strftime('%H:%M:%S')}] 开始向远程主机 {ssh_target} 一键部署 EasyTier 守护进程..."],
        "started_at": time.time(),
        "finished_at": None,
        "error": "",
    }
    with _JOBS_LOCK:
        _INSTALL_JOBS[job_id] = job

    def _worker() -> None:
        def _append(msg: str) -> None:
            with _JOBS_LOCK:
                job["logs"].append(f"[{time.strftime('%H:%M:%S')}] {msg}")

        try:
            user_host, _, port_str = ssh_target.partition(":")
            ssh_port = port_str if port_str.isdigit() else "22"
            ssh_base = ["ssh", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=accept-new", "-o", "ConnectTimeout=10", "-p", ssh_port, user_host]
            scp_base = ["scp", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=accept-new", "-o", "ConnectTimeout=10", "-P", ssh_port]

            _append("1/3 检测目标主机 SSH 连通性与 CPU 架构...")
            r1 = subprocess.run([*ssh_base, "uname -m && mkdir -p ~/.local/bin ~/.config/systemd/user"], capture_output=True, text=True, timeout=15)
            if r1.returncode != 0:
                raise RuntimeError(f"SSH 连接失败: {(r1.stderr or r1.stdout).strip()}")
            remote_arch = easytier_arch_slug(r1.stdout.strip().splitlines()[0] if r1.stdout.strip() else "x86_64")
            _append(f"目标架构: {remote_arch}")

            if remote_arch == local_arch and core_fp.is_file():
                _append(f"2/3 架构一致 ({remote_arch})，直接通过 SCP 秒传本地缓存二进制...")
                bins = [str(core_fp)] + ([str(cli_fp)] if cli_fp.is_file() else [])
                r2 = subprocess.run([*scp_base, *bins, f"{user_host}:~/.local/bin/"], capture_output=True, text=True, timeout=90)
                if r2.returncode != 0:
                    raise RuntimeError(f"SCP 传输失败: {(r2.stderr or r2.stdout).strip()}")
            else:
                _append(f"2/3 目标为异构架构 ({remote_arch})，正在远端直接拉取对应发行包...")
                dl_cmd = (
                    f"TMPZ=$(mktemp /tmp/et-XXXX.zip) && "
                    f"(curl -fL --connect-timeout 8 -m 60 -o \"$TMPZ\" https://ghfast.top/https://github.com/EasyTier/EasyTier/releases/download/{EASYTIER_VERSION}/easytier-linux-{remote_arch}-{EASYTIER_VERSION}.zip || "
                    f"curl -fL --connect-timeout 8 -m 60 -o \"$TMPZ\" https://github.com/EasyTier/EasyTier/releases/download/{EASYTIER_VERSION}/easytier-linux-{remote_arch}-{EASYTIER_VERSION}.zip) && "
                    "python3 -c \"import zipfile,os,sys; z=zipfile.ZipFile(sys.argv[1]); [open(os.path.expanduser('~/.local/bin/'+os.path.basename(m)),'wb').write(z.read(m)) for m in z.namelist() if os.path.basename(m) in ('easytier-core','easytier-cli')]\" \"$TMPZ\" && rm -f \"$TMPZ\""
                )
                r2 = subprocess.run([*ssh_base, dl_cmd], capture_output=True, text=True, timeout=90)
                if r2.returncode != 0:
                    raise RuntimeError(f"远端拉取二进制失败: {(r2.stderr or r2.stdout).strip()}")

            ip_flag = f"-i {sh_quote(virtual_ip)}" if virtual_ip else "-d"
            net_name = str(cfg.get("network_name") or "")
            secret = str(cfg.get("network_secret") or "")
            peers_raw = [x.strip() for x in re.split(r"[,;\s]+", str(cfg.get("peers") or DEFAULT_PUBLIC_EASYTIER_PEER)) if x.strip()]
            peer_flags = " ".join(f"-p {sh_quote(x)}" for x in peers_raw)
            remote_setup = (
                "chmod +x ~/.local/bin/easytier-core ~/.local/bin/easytier-cli 2>/dev/null || true\n"
                "cat > ~/.config/systemd/user/easytier-mesh.service <<'UNIT'\n"
                "[Unit]\n"
                "Description=AI Group Chat EasyTier Userspace Mesh\n"
                "After=network-online.target\n\n"
                "[Service]\n"
                "Type=simple\n"
                f"ExecStart=%h/.local/bin/easytier-core --no-tun --use-smoltcp {ip_flag} "
                f"--network-name {net_name} --network-secret {secret} {peer_flags} "
                "--default-protocol tcp --disable-udp-hole-punching --latency-first --multi-thread "
                "-l tcp://0.0.0.0:11010 -r 127.0.0.1:15888 --socks5 15890\n"
                "Restart=always\n"
                "RestartSec=3\n\n"
                "[Install]\n"
                "WantedBy=default.target\n"
                "UNIT\n"
                "systemctl --user daemon-reload && systemctl --user enable --now easytier-mesh.service && sleep 2 && systemctl --user is-active easytier-mesh.service"
            )
            _append("3/3 注册并启动远程 systemd 用户服务 easytier-mesh.service...")
            r3 = subprocess.run([*ssh_base, remote_setup], capture_output=True, text=True, timeout=25)
            if r3.returncode != 0:
                raise RuntimeError(f"远程启动失败: {(r3.stderr or r3.stdout).strip()}")
            _append(f"远程主机入网成功，服务状态: {r3.stdout.strip()}")
            with _JOBS_LOCK:
                job["state"] = "succeeded"
                job["finished_at"] = time.time()
        except Exception as exc:
            _append(f"远程下发失败: {exc}")
            with _JOBS_LOCK:
                job["state"] = "failed"
                job["error"] = str(exc)
                job["finished_at"] = time.time()

    threading.Thread(target=_worker, daemon=True).start()
    return dict(job)


def build_network_payload(root: Path, *, include_netcheck: bool = False) -> dict[str, Any]:
    st = load_network_state(root)
    active_id = str(st.get("active_provider") or "tailscale")
    ts_topo = read_tailscale_topology(root, include_netcheck=include_netcheck)
    providers = list_network_providers(root)

    if active_id == "tailscale":
        active_topo = ts_topo
    elif active_id == "easytier":
        active_topo = read_easytier_topology(root, ts_topo=ts_topo)
    else:
        pdef = next((p for p in providers if p["id"] == active_id), providers[0])
        active_topo = _read_other_provider_topology(root, pdef, ts_topo)

    return {
        "ok": True,
        "ts": int(time.time()),
        "active_provider": active_id,
        "active_topology": active_topo,
        "tailscale": ts_topo,
        "providers": providers,
        "join_commands": build_join_commands(root),
    }
