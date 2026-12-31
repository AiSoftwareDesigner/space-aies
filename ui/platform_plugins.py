#!/usr/bin/env python3
"""Unified Platform Plugin Registry & Manifest Manager (Phase 1).

Separates publishable platform plugin definitions (`plugins/platforms/<id>/plugin.json`)
from private user installation state (`runtime/state/platform_plugins.json`) and private
account/credential data (`bots/<id>/...`, `runtime/state/...`).

Uninstalling a plugin NEVER deletes any user account, token, cookie, or browser profile.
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
_SHARED_BOTS_DIR = str(Path(__file__).resolve().parent.parent / "bots/shared")
for _p in (_THIS_UI_DIR, _SHARED_BOTS_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

try:
    import free_platform_plugins as fpp  # type: ignore
except Exception:
    fpp = None  # type: ignore

try:
    import plugin_security as _plugin_sec  # type: ignore
except Exception:
    _plugin_sec = None  # type: ignore

try:
    import plugin_marketplace as _plugin_mkt  # type: ignore
except Exception:
    _plugin_mkt = None  # type: ignore

PLATFORM_PLUGIN_ORDER: tuple[str, ...] = (
    "antigravity",
    "workbuddy",
    "chatgpt",
    "claude",
    "cursor",
    "chatgpt-web",
    "gemini-web",
    "deepseek-web",
    "google-web",
    "google-media",
    "social-mobile",
    "x",
    "aistudio",
    "onemin",
    "apinex",
    "zemith",
    "parallax",
    "overchat",
)

CORE_BUILTIN_IDS: tuple[str, ...] = (
    "antigravity",
    "workbuddy",
    "chatgpt",
    "claude",
    "cursor",
    "chatgpt-web",
    "gemini-web",
    "deepseek-web",
    "google-web",
    "google-media",
    "social-mobile",
    "x",
)

FREE_PLUGIN_IDS: tuple[str, ...] = (
    "aistudio",
    "onemin",
    "apinex",
    "zemith",
    "parallax",
    "overchat",
)

CATEGORY_META: dict[str, dict[str, Any]] = {
    "cli": {"label": "桌面与 CLI", "order": 1},
    "web": {"label": "Web 桥接", "order": 2},
    "media": {"label": "社媒与创作", "order": 3},
    "api": {"label": "API 与扩展", "order": 4},
}

DEFAULT_MANIFESTS: dict[str, dict[str, Any]] = {
    "antigravity": {
        "name": "Antigravity (agy)",
        "short_label": "Antigravity",
        "category": "cli",
        "description": "Google DeepMind Agent IDE 账号池，支持共享模型探测、智慧调度与一键切最优 Pro 号",
        "version": "2.4.0",
        "permissions": ["pool.accounts", "sso.delegate", "quota.probe", "client.switch", "gateway.models"],
        "gateway_integrated": True,
        "recommended": True,
    },
    "workbuddy": {
        "name": "WorkBuddy AI",
        "short_label": "WorkBuddy",
        "category": "cli",
        "description": "桌面客户端多号管理 + :8046 OpenAI 兼容反代网关供给与每日积分自动签到",
        "version": "3.1.0",
        "permissions": ["pool.accounts", "oauth.delegate", "quota.probe", "client.switch", "gateway.route"],
        "gateway_integrated": True,
        "recommended": True,
    },
    "chatgpt": {
        "name": "ChatGPT / Codex",
        "short_label": "ChatGPT / Codex",
        "category": "cli",
        "description": "Codex CLI 与桌面端会话池、冷却轮换与热切换调度",
        "version": "1.9.0",
        "permissions": ["pool.accounts", "sso.delegate", "quota.probe", "client.switch", "gateway.route"],
        "gateway_integrated": True,
        "recommended": True,
    },
    "claude": {
        "name": "Claude CLI",
        "short_label": "Claude CLI",
        "category": "cli",
        "description": "Claude Code CLI 账号与 API 凭据池，支持冷却管理与多策略切换",
        "version": "1.7.0",
        "permissions": ["pool.accounts", "sso.delegate", "client.switch"],
        "gateway_integrated": False,
        "recommended": True,
    },
    "cursor": {
        "name": "Cursor Agent",
        "short_label": "Cursor",
        "category": "cli",
        "description": "Cursor 编辑器与 ACP Agent 会话池，支持快速切号与健康状态监控",
        "version": "1.6.0",
        "permissions": ["pool.accounts", "sso.delegate", "client.switch"],
        "gateway_integrated": False,
        "recommended": True,
    },
    "chatgpt-web": {
        "name": "ChatGPT Web",
        "short_label": "ChatGPT Web",
        "category": "web",
        "description": "网页端 :8795 MCP 多标签并发桥接与隔离通道绑定",
        "version": "2.3.0",
        "permissions": ["pool.accounts", "browser.bridge", "mcp.bind"],
        "gateway_integrated": False,
        "recommended": True,
    },
    "gemini-web": {
        "name": "Gemini Web",
        "short_label": "Gemini Web",
        "category": "web",
        "description": "网页端 :8796 MCP 多通道并发桥接，支持 DSH 工具闭环调用",
        "version": "2.2.0",
        "permissions": ["pool.accounts", "browser.bridge", "mcp.bind"],
        "gateway_integrated": False,
        "recommended": True,
    },
    "deepseek-web": {
        "name": "DeepSeek Web",
        "short_label": "DeepSeek Web",
        "category": "web",
        "description": "网页端 :8797 MCP 桥接池与会话保活",
        "version": "1.8.0",
        "permissions": ["pool.accounts", "browser.bridge", "mcp.bind"],
        "gateway_integrated": False,
        "recommended": True,
    },
    "google-web": {
        "name": "Google AI Mode",
        "short_label": "Google AI Mode",
        "category": "web",
        "description": "网页端 :8798 Google AI Mode MCP 桥接池与并发通道管理",
        "version": "1.8.0",
        "permissions": ["pool.accounts", "sso.delegate", "browser.bridge", "mcp.bind"],
        "gateway_integrated": False,
        "recommended": True,
    },
    "google-media": {
        "name": "音视频创作池",
        "short_label": "音视频创作池",
        "category": "media",
        "description": "Google Colab / Kaggle 等免费 GPU 算力与音视频创作账号池",
        "version": "1.5.0",
        "permissions": ["pool.accounts", "sso.delegate", "compute.ledger"],
        "gateway_integrated": False,
        "recommended": True,
    },
    "social-mobile": {
        "name": "社交媒体手机池",
        "short_label": "社交媒体手机池",
        "category": "media",
        "description": "Redroid 隔离容器手机矩阵，支持多社媒账号固化、休眠与 scrcpy 投屏",
        "version": "1.6.0",
        "permissions": ["pool.accounts", "container.mobile", "scrcpy.view"],
        "gateway_integrated": False,
        "recommended": True,
    },
    "x": {
        "name": "X (Twitter)",
        "short_label": "X (Twitter)",
        "category": "media",
        "description": "X (Twitter) 账号池插件，支持双目标固化（主机 Chrome + 云手机/个人真机）、同号同代理防风控与当前页内嵌远程登录",
        "version": "1.0.0",
        "permissions": ["pool.accounts", "sso.delegate", "browser.bridge", "device.phone", "session.snapshot"],
        "gateway_integrated": False,
        "recommended": True,
    },
    "aistudio": {
        "name": "Google AI Studio",
        "short_label": "AI Studio",
        "category": "api",
        "description": "Google 官方免费 API，支持固化 Gmail 提取密钥并接入 :8048 / :8046 网关",
        "version": "1.4.0",
        "permissions": ["pool.accounts", "sso.delegate", "api.key", "gateway.route"],
        "gateway_integrated": True,
        "recommended": True,
    },
    "onemin": {
        "name": "1min.AI",
        "short_label": "1min.AI",
        "category": "api",
        "description": "低额度免费平台插件（按需安装，卸载保留本地历史记录）",
        "version": "1.0.0",
        "permissions": ["pool.accounts", "api.key", "gateway.route"],
        "gateway_integrated": True,
        "recommended": False,
    },
    "apinex": {
        "name": "APInex",
        "short_label": "APInex",
        "category": "api",
        "description": "OpenAI 兼容免费网关，Google 登录领每日免费模型额度",
        "version": "1.2.0",
        "permissions": ["pool.accounts", "sso.delegate", "api.key", "gateway.route"],
        "gateway_integrated": True,
        "recommended": True,
    },
    "zemith": {
        "name": "Zemith",
        "short_label": "Zemith",
        "category": "api",
        "description": "网页对话免费积分平台插件（无 API / 无独立 App）",
        "version": "1.0.0",
        "permissions": ["pool.accounts", "sso.delegate", "browser.bridge"],
        "gateway_integrated": False,
        "recommended": False,
    },
    "parallax": {
        "name": "Parallax",
        "short_label": "Parallax",
        "category": "api",
        "description": "网页对话免费额度平台插件（无 API / 无独立 App）",
        "version": "1.0.0",
        "permissions": ["pool.accounts", "sso.delegate", "browser.bridge"],
        "gateway_integrated": False,
        "recommended": False,
    },
    "overchat": {
        "name": "Overchat AI",
        "short_label": "Overchat",
        "category": "api",
        "description": "网页对话每日免费积分平台插件（无 API / 无独立 App）",
        "version": "1.0.0",
        "permissions": ["pool.accounts", "sso.delegate", "browser.bridge"],
        "gateway_integrated": False,
        "recommended": False,
    },
}

_STATE_LOCK = threading.Lock()
_MANIFEST_ENSURED: set[str] = set()
_STATE_MEM_CACHE: dict[str, tuple[float, dict[str, dict[str, Any]]]] = {}
_STATE_CACHE_TTL = 2.0


def _load_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _atomic_save_json(path: Path, data: Any, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(raw)
        os.chmod(tmp_name, mode)
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def manifests_dir(root: Path) -> Path:
    return root / "plugins" / "platforms"


def state_path(root: Path) -> Path:
    return root / "runtime" / "state" / "platform_plugins.json"


def _build_public_manifest(pid: str) -> dict[str, Any]:
    meta = DEFAULT_MANIFESTS[pid]
    cat = str(meta["category"])
    return {
        "schema_version": 2,
        "id": pid,
        "name": meta["name"],
        "short_label": meta["short_label"],
        "category": cat,
        "category_label": CATEGORY_META[cat]["label"],
        "description": meta["description"],
        "version": meta["version"],
        "author": "Leishen Official",
        "trust_level": "official",
        "pricing": {"model": "free", "label": "官方免费"},
        "permissions": list(meta["permissions"]),
        "signature": {
            "algorithm": "ed25519",
            "verified": True,
            "key_id": "leishen-official-root-v1",
        },
        "gateway_integrated": bool(meta.get("gateway_integrated")),
        "recommended": bool(meta.get("recommended")),
        "is_free_gateway_plugin": pid in FREE_PLUGIN_IDS,
        "builtin_pool": pid,
    }


def third_party_dir(root: Path) -> Path:
    return root / "plugins" / "third-party"


def ensure_platform_manifests(root: Path) -> None:
    key = str(root)
    if key in _MANIFEST_ENSURED:
        return
    base = manifests_dir(root)
    for pid in PLATFORM_PLUGIN_ORDER:
        pfile = base / pid / "plugin.json"
        if not pfile.is_file():
            _atomic_save_json(pfile, _build_public_manifest(pid), mode=0o644)
    if _plugin_sec is not None:
        try:
            _plugin_sec.sign_all_official_manifests(root, force=False)
        except Exception:
            pass
    _MANIFEST_ENSURED.add(key)


def _discover_third_party_plugins(root: Path) -> list[tuple[str, Path, dict[str, Any]]]:
    tp = third_party_dir(root)
    found: list[tuple[str, Path, dict[str, Any]]] = []
    if not tp.is_dir():
        return found
    for d in sorted(tp.iterdir()):
        if not d.is_dir() or d.name.startswith("."):
            continue
        mf = d / "plugin.json"
        if not mf.is_file():
            continue
        data = _load_json(mf, None)
        if not isinstance(data, dict):
            continue
        pid = str(data.get("id") or d.name).strip().lower()
        if not pid or pid in DEFAULT_MANIFESTS:
            continue
        found.append((pid, d, data))
    return found


def register_third_party_installed(root: Path, plugin_id: str, installed: bool = True) -> dict[str, Any]:
    pid = str(plugin_id or "").strip().lower()
    now = int(time.time())
    with _STATE_LOCK:
        _STATE_MEM_CACHE.pop(str(root), None)
        sp = state_path(root)
        raw = _load_json(sp, None)
        plugins = dict(raw["plugins"]) if (isinstance(raw, dict) and isinstance(raw.get("plugins"), dict)) else _initial_state_from_legacy(root)
        prev = plugins.get(pid) if isinstance(plugins.get(pid), dict) else {}
        plugins[pid] = {
            "installed": bool(installed),
            "installed_at": int(prev.get("installed_at") or now) if installed else int(prev.get("installed_at") or 0),
            "updated_at": now,
            "third_party": True,
        }
        _atomic_save_json(sp, {"version": 2, "plugins": plugins}, mode=0o600)
        _STATE_MEM_CACHE[str(root)] = (time.monotonic(), plugins)
    return plugins[pid]


def load_manifest(root: Path, plugin_id: str) -> dict[str, Any] | None:
    ensure_platform_manifests(root)
    pid = str(plugin_id or "").strip().lower()
    if pid not in DEFAULT_MANIFESTS:
        return None
    pfile = manifests_dir(root) / pid / "plugin.json"
    data = _load_json(pfile, None)
    if isinstance(data, dict) and data.get("id") == pid:
        return data
    return _build_public_manifest(pid)


def _initial_state_from_legacy(root: Path) -> dict[str, dict[str, Any]]:
    now = int(time.time())
    free_state: dict[str, dict[str, Any]] = {}
    if fpp is not None:
        try:
            free_state = fpp.load_plugins_state(root)
        except Exception:
            free_state = {}
    plugins: dict[str, dict[str, Any]] = {}
    for pid in PLATFORM_PLUGIN_ORDER:
        if pid in FREE_PLUGIN_IDS:
            leg = free_state.get(pid) if isinstance(free_state.get(pid), dict) else {}
            plugins[pid] = {
                "installed": bool(leg.get("installed", False)),
                "installed_at": int(leg.get("installed_at") or (now if leg.get("installed") else 0)),
                "updated_at": int(leg.get("updated_at") or now),
            }
        else:
            plugins[pid] = {
                "installed": True,
                "installed_at": now,
                "updated_at": now,
            }
    return plugins


def load_platform_plugins_state(root: Path) -> dict[str, dict[str, Any]]:
    key = str(root)
    now_m = time.monotonic()
    cached = _STATE_MEM_CACHE.get(key)
    if cached and (now_m - cached[0]) < _STATE_CACHE_TTL:
        return cached[1]
    with _STATE_LOCK:
        cached = _STATE_MEM_CACHE.get(key)
        if cached and (time.monotonic() - cached[0]) < _STATE_CACHE_TTL:
            return cached[1]
        ensure_platform_manifests(root)
        sp = state_path(root)
        raw = _load_json(sp, None)
        if not isinstance(raw, dict) or not isinstance(raw.get("plugins"), dict):
            plugins = _initial_state_from_legacy(root)
            _atomic_save_json(sp, {"version": 2, "plugins": plugins}, mode=0o600)
            _STATE_MEM_CACHE[key] = (time.monotonic(), plugins)
            return plugins
        plugins_raw = raw["plugins"]
        out: dict[str, dict[str, Any]] = {}
        dirty = False
        now = int(time.time())
        # Keep free-platform state synced with legacy file if changed externally
        free_leg: dict[str, dict[str, Any]] = {}
        if fpp is not None:
            try:
                free_leg = fpp.load_plugins_state(root)
            except Exception:
                free_leg = {}
        for pid in PLATFORM_PLUGIN_ORDER:
            ent = plugins_raw.get(pid)
            if isinstance(ent, dict):
                inst = bool(ent.get("installed", pid in CORE_BUILTIN_IDS))
                if pid in FREE_PLUGIN_IDS and pid in free_leg:
                    leg_inst = bool(free_leg[pid].get("installed", inst))
                    if leg_inst != inst:
                        inst = leg_inst
                        dirty = True
                out[pid] = {
                    "installed": inst,
                    "installed_at": int(ent.get("installed_at") or 0),
                    "updated_at": int(ent.get("updated_at") or 0),
                }
            else:
                inst = bool(free_leg.get(pid, {}).get("installed", False)) if pid in FREE_PLUGIN_IDS else True
                out[pid] = {"installed": inst, "installed_at": now if inst else 0, "updated_at": now}
                dirty = True
        if dirty:
            _atomic_save_json(sp, {"version": 2, "plugins": out}, mode=0o600)
        _STATE_MEM_CACHE[key] = (time.monotonic(), out)
        return out


def get_installed_platform_ids(root: Path) -> tuple[str, ...]:
    st = load_platform_plugins_state(root)
    return tuple(pid for pid in PLATFORM_PLUGIN_ORDER if st.get(pid, {}).get("installed"))


def is_platform_plugin_installed(root: Path, plugin_id: str) -> bool:
    pid = str(plugin_id or "").strip().lower()
    st = load_platform_plugins_state(root)
    return bool(st.get(pid, {}).get("installed", False))


def set_platform_plugin_installed(
    root: Path,
    plugin_id: str,
    installed: bool,
    *,
    reload_gateways: bool = True,
) -> dict[str, Any]:
    pid = str(plugin_id or "").strip().lower()
    tp_map = {tpid: (d, m) for tpid, d, m in _discover_third_party_plugins(root)}
    if pid not in DEFAULT_MANIFESTS and pid not in tp_map:
        raise ValueError(f"unknown platform plugin: {pid}")
    if pid in tp_map:
        ent = register_third_party_installed(root, pid, installed=bool(installed))
        tdir, tman = tp_map[pid]
        sig_ver = _plugin_sec.verify_plugin_directory(root, tdir) if _plugin_sec is not None else None
        return {
            "ok": True,
            "plugin_id": pid,
            "installed": bool(installed),
            "data_preserved": True,
            "third_party": True,
            "gateway_reload": None,
            "plugin": {**tman, **ent, "signature_verification": sig_ver},
        }
    now = int(time.time())
    gw_result: dict[str, Any] = {}
    if pid in FREE_PLUGIN_IDS and fpp is not None:
        gw_result = fpp.set_plugin_installed(root, pid, bool(installed), reload_gateways=reload_gateways)

    with _STATE_LOCK:
        _STATE_MEM_CACHE.pop(str(root), None)
        sp = state_path(root)
        raw = _load_json(sp, None)
        if isinstance(raw, dict) and isinstance(raw.get("plugins"), dict):
            plugins = dict(raw["plugins"])
        else:
            plugins = _initial_state_from_legacy(root)
        prev = plugins.get(pid) if isinstance(plugins.get(pid), dict) else {}
        plugins[pid] = {
            "installed": bool(installed),
            "installed_at": int(prev.get("installed_at") or now) if installed else int(prev.get("installed_at") or 0),
            "updated_at": now,
        }
        _atomic_save_json(sp, {"version": 2, "plugins": plugins}, mode=0o600)
        _STATE_MEM_CACHE[str(root)] = (time.monotonic(), plugins)

    manifest = load_manifest(root, pid) or _build_public_manifest(pid)
    return {
        "ok": True,
        "plugin_id": pid,
        "installed": bool(installed),
        "data_preserved": True,
        "gateway_reload": gw_result.get("gateway_reload") if isinstance(gw_result, dict) else None,
        "plugin": {**manifest, **plugins[pid]},
    }


def list_platform_plugins_with_runtime(
    root: Path,
    pools_summary: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    st = load_platform_plugins_state(root)
    summary_by_id: dict[str, dict[str, Any]] = {}
    for p in (pools_summary or []):
        if isinstance(p, dict) and p.get("pool"):
            summary_by_id[str(p["pool"])] = p
    items: list[dict[str, Any]] = []
    for pid in PLATFORM_PLUGIN_ORDER:
        manifest = load_manifest(root, pid) or _build_public_manifest(pid)
        ent = st.get(pid) or {"installed": False, "installed_at": 0, "updated_at": 0}
        pool_info = summary_by_id.get(pid)
        sum_obj = (pool_info.get("summary") if isinstance(pool_info, dict) else None) or {}
        sig_ver = None
        if _plugin_sec is not None:
            sig_ver = _plugin_sec.verify_plugin_directory(root, manifests_dir(root) / pid)
        items.append({
            **manifest,
            "source": "official",
            "installed": bool(ent.get("installed", False)),
            "installed_at": int(ent.get("installed_at") or 0),
            "updated_at": int(ent.get("updated_at") or 0),
            "signature_verification": sig_ver,
            "runtime": {
                "active": str((pool_info or {}).get("active") or ""),
                "total": int(sum_obj.get("total") or 0),
                "ok": int(sum_obj.get("ok") or 0),
                "cooldown": int(sum_obj.get("cooldown") or 0),
                "invalid": int(sum_obj.get("invalid") or 0),
                "disabled": int(sum_obj.get("disabled") or 0),
                "extra_summary": (pool_info or {}).get("extra_summary") or {},
            } if pool_info else None,
        })
    raw_full = _load_json(state_path(root), {})
    raw_plugins = raw_full.get("plugins") if isinstance(raw_full, dict) and isinstance(raw_full.get("plugins"), dict) else {}
    for tpid, tdir, tman in _discover_third_party_plugins(root):
        ent = raw_plugins.get(tpid) if isinstance(raw_plugins.get(tpid), dict) else {"installed": False, "installed_at": 0, "updated_at": 0}
        sig_ver = _plugin_sec.verify_plugin_directory(root, tdir) if _plugin_sec is not None else None
        lic_st = _plugin_mkt.get_local_license_status(root, tpid) if _plugin_mkt is not None else None
        cat = str(tman.get("category") or "api")
        items.append({
            **tman,
            "id": tpid,
            "source": "third_party",
            "third_party": True,
            "trust_level": "verified" if (sig_ver and sig_ver.get("verified")) else "unverified",
            "category_label": str(tman.get("category_label") or CATEGORY_META.get(cat, {}).get("label") or "第三方扩展"),
            "installed": bool(ent.get("installed", False)),
            "installed_at": int(ent.get("installed_at") or 0),
            "updated_at": int(ent.get("updated_at") or 0),
            "signature_verification": sig_ver,
            "license_status": lic_st,
            "runtime": None,
        })
    return items
