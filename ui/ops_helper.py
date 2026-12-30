#!/usr/bin/env python3
"""Host, systemd service fleet, concurrency, orchestration, DSH/MCP, rules, and log helpers."""
from __future__ import annotations

import asyncio
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from pools_helper import WEB_BRIDGE_META, fetch_local_json, load_json, redact_obj

ALLOWED_SERVICES: list[dict[str, str]] = [
    # Slack Bots
    {"unit": "aigroupchat-agy.service", "group": "bots", "label": "Antigravity (agy)", "log": "logs/agy-adapter.log"},
    {"unit": "aigroupchat-claude.service", "group": "bots", "label": "Claude-leishen", "log": "logs/claude-adapter.log"},
    {"unit": "aigroupchat-cursor.service", "group": "bots", "label": "Cursor-leishen", "log": "logs/cursor-adapter.log"},
    {"unit": "openab-chatgpt-codex-new.service", "group": "bots", "label": "ChatGPT-Codex-New", "log": "logs/chatgpt-codex-new-adapter.log"},
    {"unit": "openab-workbuddy.service", "group": "bots", "label": "WorkBuddy-leisheng", "log": "logs/workbuddy-adapter.log"},
    {"unit": "aigroupchat-web@chatgpt-web1.service", "group": "bots", "label": "ChatGPT-Web1", "log": "chatgptweb/logs/relay.log"},
    {"unit": "aigroupchat-geminiweb@gemini-web1.service", "group": "bots", "label": "Gemini-Web1", "log": "geminiweb/logs/relay.log"},
    # Gateways & Bridges
    {"unit": "wb-gateway.service", "group": "gateways", "label": "WorkBuddy API Gateway (:8046)", "log": ""},
    {"unit": "chatgpt-mcp-bridge.service", "group": "gateways", "label": "ChatGPT Web MCP (:8795)", "log": "logs/bridge/chatgpt.log"},
    {"unit": "gemini-mcp-bridge.service", "group": "gateways", "label": "Gemini Web MCP (:8796)", "log": "logs/bridge/gemini.log"},
    {"unit": "deepseek-mcp-bridge.service", "group": "gateways", "label": "DeepSeek Web MCP (:8797)", "log": "logs/bridge/deepseek.log"},
    {"unit": "google-mcp-bridge.service", "group": "gateways", "label": "Google AI Mode MCP (:8798)", "log": "logs/bridge/google.log"},
    {"unit": "openab-dsh-gateway.service", "group": "gateways", "label": "DSH Gateway (:8791)", "log": "logs/gateway/audit.jsonl"},
    {"unit": "openab-dsh-tools.service", "group": "gateways", "label": "DSH Zero-LLM Tools (:8792)", "log": ""},
    {"unit": "openab-preview-http-18080.service", "group": "gateways", "label": "Preview HTTP (:18080)", "log": ""},
    {"unit": "easytier-mesh.service", "group": "gateways", "label": "EasyTier Domestic TCP Mesh (:15890)", "log": ""},
    {"unit": "aigroupchat-ui.service", "group": "gateways", "label": "AI Group Chat UI (:8090)", "log": ""},
    # Orchestration & Self-Heal
    {"unit": "openab-progress.service", "group": "orchestration", "label": "A/B Dual-Slot Progress Bar", "log": ""},
    {"unit": "openab-agy-side-ingress.service", "group": "orchestration", "label": "Agy Side Ingress (16 slots)", "log": ""},
    {"unit": "openab-broadcast-fanout.service", "group": "orchestration", "label": "Broadcast Fanout (@all)", "log": ""},
    {"unit": "repairman.service", "group": "selfheal", "label": "Repairman Health Oneshot", "log": "logs/repairman.log"},
    {"unit": "repairman.timer", "group": "selfheal", "label": "Repairman Timer", "log": "logs/repairman.log"},
    {"unit": "captain-succession.service", "group": "selfheal", "label": "Captain Succession Check", "log": "logs/captain_succession.log"},
    {"unit": "captain-succession.timer", "group": "selfheal", "label": "Captain Succession Timer", "log": "logs/captain_succession.log"},
    {"unit": "agy-egress-heal.service", "group": "selfheal", "label": "Agy Egress Self-Heal", "log": "logs/agy-egress-heal.log"},
    {"unit": "aigroupchat-cursor-orphan-reaper.timer", "group": "selfheal", "label": "Cursor Orphan Reaper Timer", "log": "logs/cursor_orphan_watchdog.log"},
    {"unit": "openab-memory-sync.timer", "group": "selfheal", "label": "Thread Memory Sync Timer", "log": ""},
]
SERVICE_BY_UNIT = {item["unit"]: item for item in ALLOWED_SERVICES}

LOG_SOURCES: dict[str, Path] = {
    item["log"]: Path(item["log"]) for item in ALLOWED_SERVICES if item["log"]
}
LOG_SOURCES.update({
    "logs/member_impairment.log": Path("logs/member_impairment.log"),
    "logs/watchdog.log": Path("logs/watchdog.log"),
    "logs/chatgpt-adapter.log": Path("logs/chatgpt-adapter.log"),
})

CURATED_RULES: dict[str, str] = {
    "SYSTEM_ARCHITECTURE": "rules/SYSTEM_ARCHITECTURE.md",
    "TEAM_RULES": "rules/TEAM_RULES.md",
    "BOTS": "rules/BOTS.md",
    "CORE": "rules/CORE.md",
    "CAPTAIN_MEMORY": "rules/CAPTAIN_MEMORY.md",
    "CAPTAIN_QA": "rules/CAPTAIN_BOT_QA_EXPERT.md",
    "BOTS_JSON": "bots.json",
    "GROUPS_JSON": "team/constitution/groups.json",
}

THREAD_TS_RE = re.compile(r"^[0-9]{8,14}(?:\.[0-9]{1,8})?$")
LEDGER_NAME_RE = {
    "debate": re.compile(r"^DEBATE_[A-Za-z0-9_.-]+\.md$"),
    "collab": re.compile(r"^COLLAB_[A-Za-z0-9_.-]+\.md$"),
    "memory": re.compile(r"^THREAD_[A-Za-z0-9_.-]+_MEMORY\.md$"),
}


_HOST_NET_CACHE: dict[str, Any] = {"ts": 0.0, "root": "", "ts_ip": "", "mesh_brief": {"mesh_provider": "tailscale", "mesh_label": "Tailscale", "mesh_ip": ""}}


def read_host_metrics(root: Path) -> dict[str, Any]:
    load = [0.0, 0.0, 0.0]
    try:
        parts = Path("/proc/loadavg").read_text().split()[:3]
        load = [float(x) for x in parts]
    except Exception:
        pass

    mem_total_kb = mem_avail_kb = 0
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemTotal:"):
                mem_total_kb = int(line.split()[1])
            elif line.startswith("MemAvailable:"):
                mem_avail_kb = int(line.split()[1])
    except Exception:
        pass

    uptime_sec = 0
    try:
        uptime_sec = int(float(Path("/proc/uptime").read_text().split()[0]))
    except Exception:
        pass

    du_root = shutil.disk_usage("/")
    du_app = shutil.disk_usage(root if root.exists() else "/")
    clash_up = False
    try:
        with socket.create_connection(("127.0.0.1", 7890), timeout=0.08):
            clash_up = True
    except OSError:
        clash_up = False

    now_m = time.monotonic()
    root_s = str(root)
    if _HOST_NET_CACHE["root"] == root_s and (now_m - float(_HOST_NET_CACHE["ts"])) < 60.0:
        ts_ip = str(_HOST_NET_CACHE["ts_ip"])
        mesh_brief = dict(_HOST_NET_CACHE["mesh_brief"])
    else:
        ts_ip = ""
        try:
            r = subprocess.run(["tailscale", "ip", "-4"], capture_output=True, text=True, timeout=1.5)
            if r.returncode == 0 and r.stdout.strip():
                ts_ip = r.stdout.strip().splitlines()[0]
        except Exception:
            pass

        mesh_brief = {"mesh_provider": "tailscale", "mesh_label": "Tailscale", "mesh_ip": ts_ip}
        try:
            import network_helper as _nh
            mb = _nh.read_active_mesh_brief(root)
            if isinstance(mb, dict) and mb.get("mesh_label"):
                mesh_brief = {
                    "mesh_provider": str(mb.get("mesh_provider") or "tailscale"),
                    "mesh_label": str(mb.get("mesh_label") or "Tailscale"),
                    "mesh_ip": str(mb.get("mesh_ip") or ts_ip),
                }
        except Exception:
            pass
        _HOST_NET_CACHE["ts"] = now_m
        _HOST_NET_CACHE["root"] = root_s
        _HOST_NET_CACHE["ts_ip"] = ts_ip
        _HOST_NET_CACHE["mesh_brief"] = dict(mesh_brief)

    return {
        "hostname": socket.gethostname(),
        "tailscale_ip": ts_ip,
        **mesh_brief,
        "uptime_sec": uptime_sec,
        "loadavg": load,
        "cpu_count": os.cpu_count() or 1,
        "mem_total_mb": mem_total_kb // 1024,
        "mem_used_mb": max(0, (mem_total_kb - mem_avail_kb) // 1024),
        "disk_root_free_gb": round(du_root.free / (1024**3), 1),
        "disk_root_total_gb": round(du_root.total / (1024**3), 1),
        "disk_app_free_gb": round(du_app.free / (1024**3), 1),
        "clash_7890_up": clash_up,
    }


def _systemctl_show_many(units: list[str]) -> dict[str, dict[str, Any]]:
    if not units:
        return {}
    props = "Id,LoadState,ActiveState,SubState,UnitFileState,MainPID,MemoryCurrent,NRestarts,ActiveEnterTimestamp"
    try:
        res = subprocess.run(
            ["systemctl", "--user", "show", "--property=" + props, *units],
            capture_output=True,
            text=True,
            timeout=5,
        )
    except Exception:
        return {}
    if res.returncode not in (0, 1) and not res.stdout.strip():
        return {}
    parsed: dict[str, dict[str, Any]] = {}
    for block in res.stdout.strip().split("\n\n"):
        row: dict[str, str] = {}
        for line in block.splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                row[k] = v
        uid = row.get("Id")
        if not uid:
            continue
        mem_raw = row.get("MemoryCurrent") or ""
        mem_mb = 0.0
        if mem_raw.isdigit():
            val = int(mem_raw)
            if val < (1 << 60):
                mem_mb = round(val / (1024 * 1024), 1)
        parsed[uid] = {
            "load_state": row.get("LoadState", "unknown"),
            "active_state": row.get("ActiveState", "unknown"),
            "sub_state": row.get("SubState", "unknown"),
            "unit_file_state": row.get("UnitFileState", ""),
            "pid": int(row["MainPID"]) if (row.get("MainPID") or "").isdigit() else 0,
            "memory_mb": mem_mb,
            "restarts": int(row["NRestarts"]) if (row.get("NRestarts") or "").isdigit() else 0,
            "active_since": row.get("ActiveEnterTimestamp", ""),
        }
    return parsed


def list_services(root: Path) -> list[dict[str, Any]]:
    units = [item["unit"] for item in ALLOWED_SERVICES]
    sys_info = _systemctl_show_many(units)
    bots_cfg = {b.get("unit"): b for b in (load_json(root / "bots.json", []) or []) if isinstance(b, dict)}
    out = []
    for item in ALLOWED_SERVICES:
        u = item["unit"]
        st = sys_info.get(u, {})
        short = u.removesuffix(".service")
        bot_meta = bots_cfg.get(short) or bots_cfg.get(u) or {}
        log_path = root / item["log"] if item["log"] else None
        out.append({
            "unit": u,
            "group": item["group"],
            "label": item["label"],
            "log_file": item["log"] if (log_path and log_path.is_file()) else "",
            "bot_id": bot_meta.get("bot_id", ""),
            "backend": bot_meta.get("backend", ""),
            "role": bot_meta.get("role", ""),
            "active": st.get("active_state") == "active",
            "active_state": st.get("active_state", "unknown"),
            "sub_state": st.get("sub_state", "unknown"),
            "unit_file_state": st.get("unit_file_state", ""),
            "pid": st.get("pid", 0),
            "memory_mb": st.get("memory_mb", 0.0),
            "restarts": st.get("restarts", 0),
            "active_since": st.get("active_since", ""),
        })
    return out


async def control_service(unit: str, action: str) -> dict[str, Any]:
    if unit not in SERVICE_BY_UNIT:
        raise ValueError(f"Service not in allowlist: {unit}")
    if action not in ("start", "stop", "restart", "enable", "disable"):
        raise ValueError(f"Invalid service action: {action}")
    if unit == "aigroupchat-ui.service" and action in ("stop", "disable"):
        raise PermissionError("Cannot stop or disable aigroupchat-ui.service from inside the UI")
    proc = await asyncio.create_subprocess_exec(
        "systemctl", "--user", action, unit,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    out, _ = await asyncio.wait_for(proc.communicate(), timeout=20.0)
    return {
        "ok": proc.returncode == 0,
        "unit": unit,
        "action": action,
        "rc": proc.returncode,
        "output": out.decode("utf-8", errors="replace").strip(),
    }


async def run_bot_health_probe(root: Path, thread_ts: str = "") -> dict[str, Any]:
    script = root / "bin/bot_health.py"
    if not script.is_file():
        return {"ok": False, "error": "bin/bot_health.py not found", "bots": []}
    cmd = [sys.executable, str(script)]
    if thread_ts and THREAD_TS_RE.match(thread_ts):
        cmd.extend(["all", "--thread", thread_ts, "--json"])
    else:
        cmd.extend(["all", "--json"])
    env = os.environ.copy()
    env["OPENAB_HOME"] = str(root)
    proc = await asyncio.create_subprocess_exec(
        *cmd, cwd=str(root), env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    out, err = await asyncio.wait_for(proc.communicate(), timeout=35.0)
    raw = out.decode("utf-8", errors="replace").strip()
    try:
        rows = json.loads(raw)
        return {"ok": True, "bots": rows if isinstance(rows, list) else [rows]}
    except Exception:
        return {"ok": False, "error": err.decode("utf-8", errors="replace") or raw, "bots": []}


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _scan_lock_dir(dirpath: Path, kind: str, now: float) -> dict[str, Any]:
    active: list[dict[str, Any]] = []
    stale_files: list[str] = []
    zombie: list[dict[str, Any]] = []
    if not dirpath.is_dir():
        return {"active": active, "zombie": zombie, "stale_count": 0, "stale_files": []}
    for p in sorted(dirpath.iterdir()):
        if not p.is_file() or p.name.endswith(".lock"):
            continue
        if ".stale-" in p.name:
            stale_files.append(p.name)
            continue
        if not p.name.endswith(".json"):
            continue
        rec = load_json(p, {})
        pid = int(rec.get("pid") or 0) if isinstance(rec, dict) else 0
        since = float(rec.get("since") or rec.get("started_at") or p.stat().st_mtime) if isinstance(rec, dict) else p.stat().st_mtime
        age_sec = max(0, int(now - since))
        alive = _pid_alive(pid) if pid else False
        entry = {
            "kind": kind,
            "file": p.name,
            "thread_ts": str(rec.get("thread_ts") or "") if isinstance(rec, dict) else "",
            "bot": str(rec.get("bot") or rec.get("uid") or "") if isinstance(rec, dict) else "",
            "pid": pid,
            "pid_alive": alive,
            "age_sec": age_sec,
            "zombie": (not alive) or age_sec > 7500,
        }
        if entry["zombie"]:
            zombie.append(entry)
        else:
            active.append(entry)
    return {
        "active": active,
        "zombie": zombie,
        "stale_count": len(stale_files),
        "stale_files": stale_files[:50],
    }


def cleanup_stale_locks(root: Path, include_zombies: bool = True) -> dict[str, Any]:
    now = time.time()
    removed_stale = 0
    removed_zombie = 0
    for sub in ("busy", "side"):
        d = root / "state" / sub
        if not d.is_dir():
            continue
        for p in list(d.iterdir()):
            if not p.is_file() or p.name.endswith(".lock"):
                continue
            if ".stale-" in p.name:
                p.unlink(missing_ok=True)
                removed_stale += 1
            elif include_zombies and p.name.endswith(".json"):
                rec = load_json(p, {})
                pid = int(rec.get("pid") or 0) if isinstance(rec, dict) else 0
                since = float(rec.get("since") or p.stat().st_mtime) if isinstance(rec, dict) else p.stat().st_mtime
                if (pid and not _pid_alive(pid)) or (now - since > 7500 and not pid):
                    p.unlink(missing_ok=True)
                    removed_zombie += 1
    return {"ok": True, "removed_stale": removed_stale, "removed_zombie": removed_zombie}


def _thread_name_map(root: Path) -> dict[str, str]:
    raw = load_json(root / "state/thread_names.json", {})
    out: dict[str, str] = {}
    if isinstance(raw, dict):
        for k, v in raw.items():
            ts = str(k).split(":", 1)[-1]
            ts_int = ts.split(".", 1)[0]
            nm = str(v.get("name") or "") if isinstance(v, dict) else str(v)
            if nm:
                out[ts] = nm
                out[ts_int] = nm
    return out


def _read_first_token(path: Path) -> str:
    try:
        for ln in path.read_text(encoding="utf-8").splitlines():
            s = ln.split("#", 1)[0].strip()
            if s:
                return s.split()[0]
    except (OSError, IndexError):
        pass
    return ""


def _read_role_file(root: Path, paths: tuple[Path, ...], fallback: str = "") -> str:
    cands = [p for p in paths if p.is_file() and _read_first_token(p)]
    cands.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return _read_first_token(cands[0]) if cands else fallback


def _available_bots_from_root(root: Path) -> list[str]:
    doc = load_json(root / "bots.json", [])
    items = doc if isinstance(doc, list) else (doc.get("bots") if isinstance(doc, dict) else [])
    names: list[str] = []
    for b in items or []:
        if isinstance(b, dict):
            nm = str(b.get("name") or "").strip()
            if nm and nm not in names:
                names.append(nm)
    return names or ["antigravity", "cursor", "claude", "chatgpt", "geminiweb", "chatgptweb", "deepseekweb", "googleweb", "workbuddy"]


def read_orchestration(root: Path, query: str = "") -> dict[str, Any]:
    now = time.time()
    names = _thread_name_map(root)
    captains_raw = load_json(root / "state/captains.json", {})
    debate_mode_raw = load_json(root / "state/debate_mode.json", {})
    default_captain = _read_role_file(
        root,
        (root / "rules/CAPTAIN", root / "team/constitution/DEFAULT_CAPTAIN"),
        fallback="antigravity",
    )
    vice_captain = _read_role_file(
        root,
        (root / "team/constitution/VICE_CAPTAIN", root / "rules/VICE_CAPTAIN"),
        fallback="",
    )

    threads_seen: dict[str, dict[str, Any]] = {}
    if isinstance(captains_raw, dict):
        for ts, rec in captains_raw.items():
            if not isinstance(rec, dict):
                continue
            if rec.get("kind") == "web_group" or not THREAD_TS_RE.match(str(ts)):
                continue
            threads_seen[ts] = {
                "thread_ts": ts,
                "name": names.get(ts) or names.get(ts.split(".", 1)[0]) or "",
                "captain": rec.get("name") or rec.get("user_id") or default_captain,
                "captain_source": rec.get("source") or "",
                "captain_at": rec.get("at") or "",
                "msg_ts": float(rec.get("msg_ts") or 0),
                "debate_enabled": False,
                "debate_level": "mid",
            }
    if isinstance(debate_mode_raw, dict):
        for ts, rec in debate_mode_raw.items():
            if not isinstance(rec, dict) or not THREAD_TS_RE.match(str(ts)):
                continue
            row = threads_seen.setdefault(ts, {
                "thread_ts": ts,
                "name": names.get(ts) or "",
                "captain": default_captain,
                "captain_source": "default",
                "captain_at": "",
                "msg_ts": float(rec.get("msg_ts") or 0),
                "debate_enabled": False,
                "debate_level": "mid",
            })
            row["debate_enabled"] = bool(rec.get("enabled", row.get("debate_enabled")))
            row["debate_level"] = str(rec.get("level") or row.get("debate_level") or "mid")
            row["msg_ts"] = max(row["msg_ts"], float(rec.get("msg_ts") or 0))

    q = query.strip().lower()
    thread_rows = sorted(threads_seen.values(), key=lambda x: x["msg_ts"], reverse=True)
    if q:
        thread_rows = [
            r for r in thread_rows
            if q in r["thread_ts"].lower() or q in r["name"].lower() or q in str(r["captain"]).lower()
        ]

    # Debates, collabs, memories
    ws = root / "workspace"
    debate_state_dir = root / "state/debate"
    debate_state_map: dict[str, dict[str, Any]] = {}
    if debate_state_dir.is_dir():
        for p in debate_state_dir.glob("*.json"):
            d = load_json(p, {})
            if isinstance(d, dict) and d.get("thread_ts"):
                debate_state_map[str(d["thread_ts"])] = d
                debate_state_map[p.stem.split(".", 1)[0]] = d

    debates = []
    if ws.is_dir():
        for p in sorted(ws.glob("DEBATE_*.md"), key=lambda x: x.stat().st_mtime, reverse=True)[:50]:
            ts = p.stem.removeprefix("DEBATE_")
            st = debate_state_map.get(ts) or debate_state_map.get(ts.split(".", 1)[0]) or {}
            issues = st.get("issues") or []
            open_cnt = sum(1 for i in issues if isinstance(i, dict) and i.get("status") != "resolved")
            debates.append({
                "filename": p.name,
                "thread_ts": ts,
                "name": names.get(ts) or names.get(ts.split(".", 1)[0]) or "",
                "mtime": int(p.stat().st_mtime),
                "size_kb": round(p.stat().st_size / 1024, 1),
                "participants": st.get("participants") or [],
                "signatures_count": len(st.get("signatures") or {}),
                "issues_total": len(issues),
                "issues_open": open_cnt,
            })

    collabs = []
    memories = []
    if ws.is_dir():
        for p in sorted(ws.glob("COLLAB_*.md"), key=lambda x: x.stat().st_mtime, reverse=True)[:50]:
            ts = p.stem.removeprefix("COLLAB_")
            collabs.append({
                "filename": p.name,
                "thread_ts": ts,
                "name": names.get(ts) or names.get(ts.split(".", 1)[0]) or "",
                "mtime": int(p.stat().st_mtime),
                "size_kb": round(p.stat().st_size / 1024, 1),
            })
        for p in sorted(ws.glob("THREAD_*_MEMORY.md"), key=lambda x: x.stat().st_mtime, reverse=True)[:50]:
            ts = p.stem.removeprefix("THREAD_").removesuffix("_MEMORY")
            memories.append({
                "filename": p.name,
                "thread_ts": ts,
                "name": names.get(ts) or names.get(ts.split(".", 1)[0]) or "",
                "mtime": int(p.stat().st_mtime),
                "size_kb": round(p.stat().st_size / 1024, 1),
            })

    busy_scan = _scan_lock_dir(root / "state/busy", "busy", now)
    side_scan = _scan_lock_dir(root / "state/side", "side", now)
    repairman = load_json(root / "state/repairman.json", {})
    succession = load_json(root / "state/captain_succession.json", {})
    watchdog = load_json(root / "state/watchdog.json", {})
    vhost = load_json(root / "state/vhost_placement.json", {})

    group_rooms: list[dict[str, Any]] = []
    try:
        bin_dir = str(Path(__file__).resolve().parents[1] / "bin")
        if bin_dir not in sys.path:
            sys.path.insert(0, bin_dir)
        import web_group_bus as _wgb
        if (root / "state" / "web_group_bus.sqlite").is_file():
            group_rooms = _wgb.list_rooms(root)
    except Exception:
        group_rooms = []

    return {
        "default_captain": default_captain,
        "vice_captain": vice_captain,
        "available_bots": _available_bots_from_root(root),
        "group_rooms": group_rooms,
        "limits": {"max_thread_concurrency": 64, "max_side_concurrency": 16},
        "concurrency": {"busy": busy_scan, "side": side_scan},
        "threads_total": len(threads_seen),
        "threads": thread_rows[:80],
        "debates_total": len(list(ws.glob("DEBATE_*.md"))) if ws.is_dir() else 0,
        "collabs_total": len(list(ws.glob("COLLAB_*.md"))) if ws.is_dir() else 0,
        "memories_total": len(list(ws.glob("THREAD_*_MEMORY.md"))) if ws.is_dir() else 0,
        "debates": debates,
        "collabs": collabs,
        "memories": memories,
        "repairman": repairman,
        "succession_count": len(succession.get("threads") or {}) if isinstance(succession, dict) else 0,
        "watchdog": watchdog,
        "vhost_placement": vhost,
    }


def read_ledger_content(root: Path, kind: str, filename: str, max_chars: int = 80000) -> dict[str, Any]:
    pat = LEDGER_NAME_RE.get(kind)
    if not pat or not pat.match(filename):
        raise ValueError("Invalid ledger kind or filename")
    path = root / "workspace" / filename
    if not path.is_file():
        raise FileNotFoundError(filename)
    txt = path.read_text(encoding="utf-8", errors="replace")
    truncated = len(txt) > max_chars
    if truncated:
        txt = txt[-max_chars:]
    return {"filename": filename, "kind": kind, "truncated": truncated, "content": txt}


def _resolve_captains_script(root: Path) -> Path:
    for p in (root / "bin/captains.py", Path(__file__).resolve().parents[1] / "bin/captains.py"):
        if p.is_file():
            return p
    raise FileNotFoundError("bin/captains.py not found")


def _write_role_files(paths: tuple[Path, ...], bot: str) -> None:
    val = bot.strip() + "\n"
    for p in paths:
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_suffix(".tmp")
            tmp.write_text(val, encoding="utf-8")
            os.replace(tmp, p)
        except OSError:
            pass


async def set_thread_captain(
    root: Path,
    thread_ts: str,
    bot: str,
    action: str = "set",
    *,
    wake: bool = True,
    reason: str = "",
) -> dict[str, Any]:
    if action in ("set_default", "set_vice"):
        if not re.match(r"^[A-Za-z0-9._-]{1,40}$", bot):
            raise ValueError("Invalid bot name")
        if action == "set_default":
            _write_role_files((root / "rules/CAPTAIN", root / "team/constitution/DEFAULT_CAPTAIN"), bot)
            return {"ok": True, "action": action, "default_captain": bot, "output": f"default captain = {bot}"}
        _write_role_files((root / "team/constitution/VICE_CAPTAIN", root / "rules/VICE_CAPTAIN"), bot)
        return {"ok": True, "action": action, "vice_captain": bot, "output": f"vice captain = {bot}"}

    # Allow routing web_group_bus room IDs directly if passed to /api/captains
    if re.match(r"^(?:grp|sub|rep)_[A-Za-z0-9_-]+$", thread_ts or ""):
        if action != "set":
            raise ValueError("Group room only supports action=set")
        if not re.match(r"^[A-Za-z0-9._-]{1,40}$", bot):
            raise ValueError("Invalid bot name")
        bin_dir = str(Path(__file__).resolve().parents[1] / "bin")
        if bin_dir not in sys.path:
            sys.path.insert(0, bin_dir)
        import web_group_bus as _wgb
        res = await asyncio.to_thread(_wgb.switch_captain, root, thread_ts, bot, reason=reason or "orchestration_tab", source="webui")
        return {"ok": True, "room": res.get("room"), "output": f"room {thread_ts} captain = {bot}"}

    if not THREAD_TS_RE.match(thread_ts):
        raise ValueError("Invalid thread_ts")
    script = _resolve_captains_script(root)
    env = os.environ.copy()
    env["OPENAB_HOME"] = str(root)

    if action == "set":
        if not re.match(r"^[A-Za-z0-9._-]{1,40}$", bot):
            raise ValueError("Invalid bot name")
        cmd = [sys.executable, str(script), "handover", bot, thread_ts]
        if wake:
            cmd.append("--wake")
        if reason:
            cmd.extend(["--reason", reason[:160]])
        proc = await asyncio.create_subprocess_exec(*cmd, cwd=str(root), env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=20.0)
        out_txt = out.decode("utf-8", errors="replace").strip()
        # Backward compatibility if root/bin/captains.py is an older version without 'handover'
        if proc.returncode != 0 and "usage" in out_txt.lower():
            cmd = [sys.executable, str(script), "set", bot, thread_ts]
            proc = await asyncio.create_subprocess_exec(*cmd, cwd=str(root), env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
            out, _ = await asyncio.wait_for(proc.communicate(), timeout=15.0)
            out_txt = out.decode("utf-8", errors="replace").strip()
        # Propagate to any web_group_bus room linked to this Slack thread_ts
        try:
            bin_dir = str(Path(__file__).resolve().parents[1] / "bin")
            if bin_dir not in sys.path:
                sys.path.insert(0, bin_dir)
            import web_group_bus as _wgb
            if (root / "state" / "web_group_bus.sqlite").is_file():
                for rm in await asyncio.to_thread(_wgb.list_rooms, root):
                    if str((rm.get("settings") or {}).get("linked_thread_ts") or "") == thread_ts and rm.get("captain") != bot:
                        await asyncio.to_thread(_wgb.switch_captain, root, rm["room_id"], bot, reason=f"sync_thread:{thread_ts}", source="thread_sync")
        except Exception:
            pass
        return {"ok": proc.returncode == 0, "output": out_txt}
    if action == "clear":
        cmd = [sys.executable, str(script), "clear", thread_ts]
        proc = await asyncio.create_subprocess_exec(*cmd, cwd=str(root), env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=15.0)
        return {"ok": proc.returncode == 0, "output": out.decode("utf-8", errors="replace").strip()}
    raise ValueError("action must be set, clear, set_default, or set_vice")


async def set_thread_debate_mode(root: Path, thread_ts: str, enabled: bool, level: str = "mid") -> dict[str, Any]:
    if not THREAD_TS_RE.match(thread_ts):
        raise ValueError("Invalid thread_ts")
    if level not in ("low", "mid", "high"):
        raise ValueError("level must be low|mid|high")
    script = root / "bin/debate_mode.py"
    if not script.is_file():
        raise FileNotFoundError("bin/debate_mode.py not found")
    cmd = [sys.executable, str(script), "set", thread_ts, "on" if enabled else "off", "--level", level]
    env = os.environ.copy()
    env["OPENAB_HOME"] = str(root)
    proc = await asyncio.create_subprocess_exec(*cmd, cwd=str(root), env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    out, _ = await asyncio.wait_for(proc.communicate(), timeout=15.0)
    return {"ok": proc.returncode == 0, "output": out.decode("utf-8", errors="replace").strip()}


def read_bridges_overview(root: Path, *, compact_urls: bool = True) -> dict[str, Any]:
    import concurrent.futures

    wb_cfg = load_json(Path.home() / ".wb-gateway/config.json", {})
    wb_port = int(wb_cfg.get("port") or 8046)
    wb_key = str(wb_cfg.get("api_key") or "")

    targets: list[tuple[str, str, dict[str, str], float]] = [
        ("dsh_t", "http://127.0.0.1:8792/health", {}, 0.9),
        ("dsh_g", "http://127.0.0.1:8791/health", {}, 0.9),
        ("wb", f"http://127.0.0.1:{wb_port}/status", {"Authorization": f"Bearer {wb_key}"} if wb_key else {}, 1.0),
    ]
    for pool_name, meta in WEB_BRIDGE_META.items():
        targets.append((pool_name, f"http://127.0.0.1:{int(meta['port'])}/health", {}, 0.9))

    def _probe_one(item: tuple[str, str, dict[str, str], float]) -> tuple[str, bool, dict[str, Any]]:
        k, url, hdrs, tout = item
        ok, data = fetch_local_json(url, headers=hdrs or None, timeout=tout)
        return k, ok, data

    probe_res: dict[str, tuple[bool, dict[str, Any]]] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(targets)) as ex:
        for k, ok, data in ex.map(_probe_one, targets):
            probe_res[k] = (ok, data)

    dsh_t_ok, dsh_t = probe_res.get("dsh_t", (False, {}))
    dsh_g_ok, dsh_g = probe_res.get("dsh_g", (False, {}))
    wb_ok, wb_status = probe_res.get("wb", (False, {}))

    from pools_helper import _mcp_bridge_dir, enrich_channel_bindings, read_pool_detail

    def _pool_account_options(pool_name: str) -> list[dict[str, Any]]:
        try:
            detail = read_pool_detail(root, pool_name, probe=False, include_bindings=False, include_seal=False, lite=True, apps_snap={})
            return [
                {
                    "name": a.get("name") or "",
                    "email": a.get("email") or "-",
                    "status": a.get("status") or "unknown",
                    "enabled": bool(a.get("enabled", True)),
                }
                for a in (detail.get("accounts") or [])
                if a.get("name")
            ]
        except Exception:
            return []

    out: dict[str, Any] = {
        "dsh_tools": {"online": dsh_t_ok, "port": 8792, "health": dsh_t},
        "dsh_gateway": {"online": dsh_g_ok, "port": 8791, "health": dsh_g},
        "wb_gateway": {"online": wb_ok, "port": wb_port, "status": wb_status},
        "preview_servers": [
            {"name": "Preview HTTP", "port": 18080, "root": "/vhost/workspace/workspace"},
            {"name": "Workspace HTTP", "port": 8088, "root": str(root / "workspace")},
        ],
    }
    for pool_name, meta in WEB_BRIDGE_META.items():
        port = int(meta["port"])
        b_ok, b_health = probe_res.get(pool_name, (False, {}))
        bdir = _mcp_bridge_dir(root, pool_name)
        acct_opts = _pool_account_options(pool_name)
        out[meta["overview_key"]] = {
            "online": b_ok,
            "port": port,
            "provider": meta["provider"],
            "pool": pool_name,
            "label": meta["label"],
            "health": b_health,
            "bindings": enrich_channel_bindings(
                root,
                load_json(bdir / "channel_bindings.json", {}),
                acct_opts,
                compact_urls=compact_urls,
            ),
            "accounts": acct_opts,
            "cooldowns": load_json(bdir / "cooldowns.json", {}),
            "sessions_count": len(load_json(bdir / "mcp_sessions.json", {})),
        }
    return redact_obj(out)


def read_rules_index(root: Path, doc_id: str = "") -> dict[str, Any]:
    if not doc_id:
        docs = []
        for k, rel in CURATED_RULES.items():
            p = root / rel
            docs.append({
                "id": k,
                "path": rel,
                "exists": p.is_file(),
                "size_kb": round(p.stat().st_size / 1024, 1) if p.is_file() else 0.0,
            })
        return {"docs": docs}
    rel = CURATED_RULES.get(doc_id)
    if not rel:
        raise KeyError(f"Unknown rule doc: {doc_id}")
    p = root / rel
    if not p.is_file():
        raise FileNotFoundError(rel)
    return {"id": doc_id, "path": rel, "content": p.read_text(encoding="utf-8", errors="replace")}


async def read_logs(root: Path, source: str, lines: int = 120, query: str = "") -> dict[str, Any]:
    lines = max(20, min(500, int(lines)))
    text_lines: list[str] = []
    if source.startswith("unit:"):
        unit = source.removeprefix("unit:")
        if unit not in SERVICE_BY_UNIT:
            raise ValueError("Invalid unit")
        proc = await asyncio.create_subprocess_exec(
            "journalctl", "--user", "-u", unit, "-n", str(lines), "--no-pager",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        )
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=10.0)
        text_lines = out.decode("utf-8", errors="replace").splitlines()
    elif source.startswith("file:"):
        rel = source.removeprefix("file:")
        if rel not in LOG_SOURCES:
            raise ValueError("Invalid log file")
        p = root / LOG_SOURCES[rel]
        if p.is_file():
            with p.open("rb") as fh:
                fh.seek(0, os.SEEK_END)
                size = fh.tell()
                fh.seek(max(0, size - 256 * 1024))
                raw = fh.read().decode("utf-8", errors="replace")
            text_lines = raw.splitlines()[-lines:]
    else:
        raise ValueError("source must start with unit: or file:")

    if query.strip():
        q = query.strip().lower()
        text_lines = [ln for ln in text_lines if q in ln.lower()]
    return {"source": source, "count": len(text_lines), "lines": text_lines}

# ---------------------------------------------------------------------------
# DSH base (:8792 zero-LLM tool runtime + :8791 execution gateway)
# ---------------------------------------------------------------------------
DSH_TOOLS_DIR = "dsh-tools-daemon"
DSH_TOOLS_UNIT = "openab-dsh-tools.service"
DSH_GATEWAY_UNIT = "openab-dsh-gateway.service"
_DSH_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,63}$")


def _dsh_tools_dir(root: Path) -> Path:
    return root / DSH_TOOLS_DIR


def _dsh_custom_servers(root: Path) -> list[dict[str, Any]]:
    doc = load_json(_dsh_tools_dir(root) / "mcp_servers.json", {"servers": []})
    servers = doc.get("servers") if isinstance(doc, dict) else doc
    return [s for s in (servers or []) if isinstance(s, dict) and s.get("serverName")]


def read_dsh_base(root: Path) -> dict[str, Any]:
    ok, health = fetch_local_json("http://127.0.0.1:8792/health", timeout=2.0)
    health = health if isinstance(health, dict) else {}
    gw_ok, gw_health = fetch_local_json("http://127.0.0.1:8791/health", timeout=2.0)
    tools_ok, tools = fetch_local_json("http://127.0.0.1:8792/tools", timeout=3.0)

    by_server: dict[str, list[str]] = {}
    builtin: list[str] = []
    tool_items = tools.get("tools") if isinstance(tools, dict) else tools
    for t in (tool_items or []):
        name = str(t.get("name") if isinstance(t, dict) else t)
        if not name:
            continue
        m = re.match(r"^mcp__([^_]+(?:[_-][^_]+)*?)__(.+)$", name)
        if m:
            by_server.setdefault(m.group(1), []).append(m.group(2))
        elif "__" not in name:
            builtin.append(name)

    health_mcp = health.get("mcp_servers") if isinstance(health.get("mcp_servers"), dict) else {}
    custom = _dsh_custom_servers(root)
    custom_names = {str(s.get("serverName")) for s in custom}
    builtin_tools = health.get("builtin_tools") or builtin

    servers = []
    for sname in sorted(set(health_mcp) | set(by_server) | custom_names):
        cfg = next((s for s in custom if str(s.get("serverName")) == sname), None)
        tools_list = sorted(by_server.get(sname) or [])
        servers.append({
            "server": sname,
            "source": "custom" if sname in custom_names else "builtin",
            "tool_count": int(health_mcp.get(sname) or len(tools_list)),
            "tools": tools_list[:80],
            "online": (int(health_mcp.get(sname) or 0) > 0) or (sname in by_server),
            "config": redact_obj(cfg) if cfg else None,
        })

    return redact_obj({
        "tools": {
            "online": bool(ok),
            "port": 8792,
            "service": health.get("service"),
            "dsh_pkg": health.get("dsh_pkg"),
            "node": health.get("node"),
            "tools_count": health.get("tools_count") or (len(tool_items or [])),
            "builtin_count": health.get("builtin_count") or len(builtin_tools),
            "builtin_tools": builtin_tools,
            "tools_list_ok": bool(tools_ok),
        },
        "gateway": {"online": bool(gw_ok), "port": 8791, "health": gw_health},
        "mcp_servers": servers,
        "config_path": str(_dsh_tools_dir(root) / "mcp_servers.json"),
        "restart_unit": DSH_TOOLS_UNIT,
        "can_install": _dsh_tools_dir(root).is_dir(),
    })


def _normalize_mcp_entry(body: dict[str, Any]) -> dict[str, Any]:
    name = str(body.get("serverName") or body.get("name") or "").strip()
    if not _DSH_NAME_RE.match(name):
        raise ValueError("serverName 必须是 1-64 位小写字母/数字/_.- 且以字母或数字开头")
    command = str(body.get("command") or "").strip()
    if not command or " " in command:
        raise ValueError("command 必须是可执行文件路径/名称（不带空格和参数，参数请填 args）")
    raw_args = body.get("args")
    if isinstance(raw_args, str):
        args = [a for a in re.split(r"\s+", raw_args.strip()) if a]
    elif isinstance(raw_args, list):
        args = [str(a) for a in raw_args]
    else:
        args = []
    env_raw = body.get("env")
    env: dict[str, str] = {}
    if isinstance(env_raw, dict):
        for k, v in env_raw.items():
            k = str(k).strip()
            if k:
                env[k] = str(v)
    entry: dict[str, Any] = {"serverName": name, "command": command, "args": args}
    if env:
        entry["env"] = env
    return entry


async def install_dsh_mcp(root: Path, body: dict[str, Any]) -> dict[str, Any]:
    """Append an MCP server to mcp_servers.json, restart the tool runtime, verify.

    The restart makes :8792 briefly unavailable (typically 2-6s).
    """
    ddir = _dsh_tools_dir(root)
    if not ddir.is_dir():
        raise FileNotFoundError(str(ddir))
    entry = _normalize_mcp_entry(body)
    path = ddir / "mcp_servers.json"
    doc = load_json(path, {"servers": []})
    servers = doc.get("servers") if isinstance(doc, dict) else doc
    servers = [s for s in (servers or []) if isinstance(s, dict)]
    if any(str(s.get("serverName")) == entry["serverName"] for s in servers):
        raise ValueError(f"MCP server '{entry['serverName']}' 已存在，请先删除或换名")
    # Reject names that clash with the hard-coded defaults in server.mjs.
    _, health = fetch_local_json("http://127.0.0.1:8792/health", timeout=1.5)
    existing_builtin = (health or {}).get("mcp_servers") or {} if isinstance(health, dict) else {}
    if entry["serverName"] in existing_builtin:
        raise ValueError(f"'{entry['serverName']}' 与内置 MCP server 同名，会被去重忽略，请换名")

    servers.append(entry)
    _atomic_write_json(path, {"servers": servers})

    t0 = time.time()
    proc = await asyncio.create_subprocess_exec(
        "systemctl", "--user", "restart", DSH_TOOLS_UNIT,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
    )
    out, _ = await asyncio.wait_for(proc.communicate(), timeout=25.0)

    recovered = False
    waited = 0.0
    while waited < 30.0:
        await asyncio.sleep(1.0)
        waited += 1.0
        ok, h = fetch_local_json("http://127.0.0.1:8792/health", timeout=1.5)
        if ok and isinstance(h, dict) and entry["serverName"] in (h.get("mcp_servers") or {}):
            recovered = True
            break
    return {
        "ok": bool(recovered),
        "installed": entry["serverName"],
        "restart_rc": proc.returncode,
        "restart_output": out.decode("utf-8", errors="replace").strip()[-800:],
        "downtime_sec": round(time.time() - t0, 1),
        "verified": recovered,
        "config_path": str(path),
    }


async def uninstall_dsh_mcp(root: Path, name: str) -> dict[str, Any]:
    name = str(name or "").strip()
    path = _dsh_tools_dir(root) / "mcp_servers.json"
    doc = load_json(path, {"servers": []})
    servers = doc.get("servers") if isinstance(doc, dict) else doc
    servers = [s for s in (servers or []) if isinstance(s, dict)]
    kept = [s for s in servers if str(s.get("serverName")) != name]
    if len(kept) == len(servers):
        raise KeyError(f"mcp server not found: {name}")
    _atomic_write_json(path, {"servers": kept})
    proc = await asyncio.create_subprocess_exec(
        "systemctl", "--user", "restart", DSH_TOOLS_UNIT,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
    )
    out, _ = await asyncio.wait_for(proc.communicate(), timeout=25.0)
    t0 = time.time()
    recovered = False
    still_loaded = True
    waited = 0.0
    while waited < 30.0:
        await asyncio.sleep(1.0)
        waited += 1.0
        ok, h = fetch_local_json("http://127.0.0.1:8792/health", timeout=1.5)
        if ok and isinstance(h, dict):
            recovered = True
            loaded = h.get("mcp_servers") or {}
            still_loaded = name in loaded
            if not still_loaded:
                break
    return {"ok": bool(recovered and not still_loaded), "removed": name,
            "verified": bool(recovered and not still_loaded),
            "downtime_sec": round(time.time() - t0, 1),
            "restart_rc": proc.returncode,
            "restart_output": out.decode("utf-8", errors="replace").strip()[-800:]}


def _atomic_write_json(path: Path, data: Any) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def plan_dsh_mcp(root: Path, body: dict[str, Any]) -> dict[str, Any]:
    """Dry-run: show what would change + the commands, without executing."""
    entry = _normalize_mcp_entry(body)
    path = _dsh_tools_dir(root) / "mcp_servers.json"
    doc = load_json(path, {"servers": []})
    servers = doc.get("servers") if isinstance(doc, dict) else doc
    servers = [s for s in (servers or []) if isinstance(s, dict)]
    clash = any(str(s.get("serverName")) == entry["serverName"] for s in servers)
    after = servers + [entry]
    return {
        "ok": True,
        "entry": redact_obj(entry),
        "clash": clash,
        "before_count": len(servers),
        "after_count": len(after),
        "config_path": str(path),
        "diff_preview": json.dumps({"servers": after}, ensure_ascii=False, indent=2),
        "commands": [
            f"# 1) 写入 {path}",
            f"# 2) systemctl --user restart {DSH_TOOLS_UNIT}",
            "# 3) curl -s localhost:8792/health  # 校验 mcp_servers 里出现新名字",
        ],
    }


# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# DSH MCP marketplace (official registry + awesome-mcp-servers community list)
# ---------------------------------------------------------------------------
DSH_MARKET_CACHE_REL = "state/dsh_marketplace_cache.json"
DSH_MARKET_ICON_REL = "state/dsh_market_icons.json"
DSH_MARKET_TTL_SEC = 6 * 3600
DSH_MARKET_ICON_TTL_SEC = 14 * 24 * 3600
DSH_MARKET_ICON_MAX = 260
DSH_MARKET_NPX = "/home/ubuntu/.local/share/fnm/node-versions/v24.23.0/installation/bin/npx"
DSH_MARKET_REGISTRY_URL = "https://registry.modelcontextprotocol.io/v0/servers?limit=100"
DSH_MARKET_AWESOME_URL = "https://raw.githubusercontent.com/punkpeye/awesome-mcp-servers/main/README.md"
_DSH_MARKET_KEY_RE = re.compile(
    r"api[_ -]?key|token|credential|password|secret|sign[ -]?up|subscription|paid|license|bearer|oauth|auth",
    re.I,
)
_DSH_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^)]+)\)")
_DSH_BACKTICK_RE = re.compile(r"`([^`]+)`")
_DSH_AWESOME_HEAD_RE = re.compile(r'^###\s*(.*?)\s*<a name="([^"]+)"')
_DSH_AWESOME_LANG_ICONS = {
    "🐍": "Python", "📇": "TypeScript", "🏎️": "Go", "🦀": "Rust", "☕": "Java",
    "💎": "Ruby", "🎯": "C#", "🦕": "Deno", "☁️": "Cloud", "🏠": "Local",
    "🍎": "macOS", "🪟": "Windows", "🐧": "Linux", "📟": "Embedded",
}
_DSH_GLAMA_RE = re.compile(
    r"\[!\[[^\]]*\]\(https://glama\.ai/mcp/servers/([^/)]+/[^/)]+)/badges/score\.svg\)\]"
    r"\((https://glama\.ai/mcp/servers/[^)]+)\)"
)
# Category slug -> (中文名, emoji fallback, default English display name)
DSH_MARKET_CATEGORIES: dict[str, tuple[str, str, str]] = {
    "aggregators": ("聚合器", "🔗", "Aggregators"),
    "aerospace-and-astrodynamics": ("航空航天", "🚀", "Aerospace"),
    "agreements--coordination": ("协议与协作", "🤝", "Agreements & Coordination"),
    "accessibility": ("无障碍", "♿", "Accessibility"),
    "art-and-culture": ("艺术与文化", "🎨", "Art & Culture"),
    "architecture-and-design": ("建筑与设计", "📐", "Architecture & Design"),
    "bio": ("生物医药", "🧬", "Biology & Medicine"),
    "browser-automation": ("浏览器自动化", "🌐", "Browser Automation"),
    "cloud-platforms": ("云平台", "☁️", "Cloud Platforms"),
    "code-execution": ("代码执行", "👨‍💻", "Code Execution"),
    "coding-agents": ("编码智能体", "🤖", "Coding Agents"),
    "command-line": ("命令行", "🖥️", "Command Line"),
    "communication": ("通讯协作", "💬", "Communication"),
    "conversational-ai": ("对话式 AI", "🗣️", "Conversational AI"),
    "cryptography": ("密码学", "🔑", "Cryptography"),
    "customer-data-platforms": ("客户数据平台", "👤", "Customer Data"),
    "databases": ("数据库", "🗄️", "Databases"),
    "data-platforms": ("数据平台", "📊", "Data Platforms"),
    "delivery": ("物流配送", "🚚", "Delivery"),
    "developer-tools": ("开发者工具", "🛠️", "Developer Tools"),
    "data-science-tools": ("数据科学", "🧮", "Data Science"),
    "data-visualization": ("数据可视化", "📈", "Data Visualization"),
    "embedded-system": ("嵌入式系统", "📟", "Embedded System"),
    "education": ("教育", "🎓", "Education"),
    "e-commerce": ("电商", "🛒", "E-Commerce"),
    "environment-and-nature": ("环境与自然", "🌳", "Environment & Nature"),
    "file-systems": ("文件系统", "📂", "File Systems"),
    "finance--fintech": ("金融科技", "💰", "Finance & Fintech"),
    "gaming": ("游戏", "🎮", "Gaming"),
    "health-and-wellness": ("健康医疗", "🏥", "Health & Wellness"),
    "home-automation": ("智能家居", "🏠", "Home Automation"),
    "identity": ("身份认证", "🪪", "Identity"),
    "industrial--iot": ("工业与 IoT", "🏭", "Industrial & IoT"),
    "knowledge--memory": ("知识与记忆", "🧠", "Knowledge & Memory"),
    "legal": ("法律", "⚖️", "Legal"),
    "location-services": ("位置服务", "🗺️", "Location Services"),
    "marketing": ("市场营销", "🎯", "Marketing"),
    "monitoring": ("监控告警", "📊", "Monitoring"),
    "multimedia-process": ("多媒体处理", "🎥", "Multimedia"),
    "os-automation": ("系统自动化", "🖥️", "OS Automation"),
    "podcasts": ("播客", "🎙️", "Podcasts"),
    "product-management": ("产品管理", "📋", "Product Management"),
    "real-estate": ("房地产", "🏠", "Real Estate"),
    "research": ("科研", "🔬", "Research"),
    "RAG": ("RAG 检索增强", "🔎", "RAG"),
    "search": ("搜索与抓取", "🔎", "Search & Extraction"),
    "jobs": ("招聘求职", "💼", "Jobs"),
    "security": ("安全", "🔒", "Security"),
    "social-media": ("社交媒体", "🌐", "Social Media"),
    "spirituality-and-esoterica": ("玄学灵性", "🔮", "Spirituality"),
    "sports": ("体育", "🏃", "Sports"),
    "support-and-service-management": ("客服与工单", "🎧", "Support & Service"),
    "translation-services": ("翻译", "🌎", "Translation"),
    "text-to-speech": ("文本转语音", "🎧", "Text-to-Speech"),
    "speech-to-text": ("语音转文本", "🎙️", "Speech-to-Text"),
    "travel-and-transportation": ("出行交通", "🚆", "Travel & Transport"),
    "version-control": ("版本控制", "🔄", "Version Control"),
    "workplace-and-productivity": ("办公效率", "🏢", "Workplace & Productivity"),
    "other-tools-and-integrations": ("其他工具", "🧩", "Other Tools"),
    "other": ("其他", "🧩", "Other"),
}
# Official registry has no category; infer from name/description keywords.
# Order matters: first match wins.
_DSH_CATEGORY_KEYWORDS: list[tuple[str, tuple[str, ...]]] = [
    ("finance--fintech", ("finance", "fintech", "stock", "trading", "payment", "crypto", "banking", "invoice", "billing", "price", "accounting")),
    ("databases", ("database", "sql", "postgres", "mysql", "sqlite", "mongodb", "redis", "clickhouse", "snowflake", "bigquery", "duckdb", "vector db")),
    ("knowledge--memory", ("memory", "knowledge base", "knowledge graph", "rag", "embedding", "notes", "wiki", "second brain")),
    ("search", ("search", "scrape", "crawl", "web fetch", "serp", "extraction", "index")),
    ("security", ("security", "vulnerability", "pentest", "cve", "secret scan", "audit")),
    ("communication", ("slack", "discord", "telegram", "email", "sms", "whatsapp", "teams", "chat", "notification")),
    ("developer-tools", ("git", "github", "gitlab", "ci/cd", "docker", "kubernetes", "npm", "code", "devops", "ide", "sdk", "lint")),
    ("browser-automation", ("browser", "playwright", "puppeteer", "selenium", "chrome", "web automation")),
    ("cloud-platforms", ("aws", "azure", "gcp", "cloudflare", "vercel", "serverless", "s3", "kubernetes", "cloud")),
    ("file-systems", ("file", "filesystem", "storage", "drive", "dropbox", "s3", "ftp", "local files")),
    ("data-visualization", ("chart", "dashboard", "visualization", "plot", "graph render")),
    ("data-platforms", ("data platform", "etl", "airflow", "warehouse", "pipeline", "dataset")),
    ("multimedia-process", ("image", "video", "audio", "pdf", "ffmpeg", "ocr", "media", "photo", "music")),
    ("monitoring", ("monitor", "logging", "observability", "metrics", "alert", "tracing", "sentry", "prometheus")),
    ("marketing", ("marketing", "seo", "ads", "campaign", "crm", "email marketing", "social post")),
    ("workplace-and-productivity", ("notion", "jira", "confluence", "trello", "asana", "linear", "calendar", "todo", "productivity", "docs")),
    ("location-services", ("map", "geo", "location", "weather", "route", "places")),
    ("travel-and-transportation", ("travel", "flight", "hotel", "train", "transport", "booking")),
    ("e-commerce", ("shopify", "e-commerce", "ecommerce", "product listing", "cart", "order")),
    ("education", ("education", "course", "tutor", "learning", "quiz")),
    ("health-and-wellness", ("health", "medical", "fitness", "wellness", "clinic")),
    ("gaming", ("game", "gaming", "unity", "steam", "minecraft")),
    ("social-media", ("twitter", "x.com", "mastodon", "reddit", "linkedin", "instagram", "tiktok", "bluesky")),
    ("aggregators", ("aggregator", "gateway", "proxy", "multi-server", "router", "all-in-one")),
    ("code-execution", ("sandbox", "code execution", "run code", "interpreter", "repl")),
    ("command-line", ("shell", "terminal", "cli", "command line", "bash")),
    ("version-control", ("version control", "git history", "pull request", "merge request")),
    ("research", ("research", "arxiv", "paper", "academic", "scholar")),
    ("legal", ("legal", "law", "contract", "compliance", "gdpr")),
    ("real-estate", ("real estate", "property", "housing")),
    ("jobs", ("job", "recruit", "hiring", "resume")),
    ("translation-services", ("translate", "translation", "i18n", "localization")),
]
# Lightweight zh localisation of common description phrases. Purely local, no LLM.
_DSH_ZH_PHRASES: list[tuple[str, str]] = [
    ("web scraping", "网页抓取"), ("scraping", "抓取"), ("crawling", "爬取"),
    ("search engine", "搜索引擎"), ("semantic search", "语义搜索"),
    ("vector database", "向量数据库"), ("vector db", "向量库"),
    ("knowledge base", "知识库"), ("knowledge graph", "知识图谱"),
    ("file system", "文件系统"), ("filesystem", "文件系统"),
    ("browser automation", "浏览器自动化"), ("automation", "自动化"),
    ("code execution", "代码执行"), ("sandbox", "沙箱"),
    ("database", "数据库"), ("spreadsheet", "电子表格"),
    ("image generation", "图像生成"), ("video", "视频"), ("audio", "音频"),
    ("transcription", "转录"), ("translation", "翻译"), ("summarize", "总结"),
    ("summarization", "摘要"), ("embedding", "向量嵌入"), ("embeddings", "向量嵌入"),
    ("workflow", "工作流"), ("workflows", "工作流"), ("pipeline", "流水线"),
    ("monitoring", "监控"), ("observability", "可观测性"), ("logging", "日志"),
    ("metrics", "指标"), ("deployment", "部署"), ("repository", "仓库"),
    ("documentation", "文档"), ("documents", "文档"), ("documents and", "文档与"),
    ("notifications", "通知"), ("messaging", "消息"), ("email", "邮件"),
    ("calendar", "日历"), ("payments", "支付"), ("payment", "支付"),
    ("crypto", "加密货币"), ("blockchain", "区块链"), ("wallet", "钱包"),
    ("blockchain", "区块链"), ("security", "安全"), ("vulnerability", "漏洞"),
    ("scanner", "扫描器"), ("compliance", "合规"), ("analytics", "分析"),
    ("dashboard", "仪表盘"), ("charts", "图表"), ("visualization", "可视化"),
    ("financial", "金融"), ("stock", "股票"), ("stocks", "股票"), ("market data", "行情数据"),
    ("weather", "天气"), ("maps", "地图"), ("location", "位置"),
    ("travel", "出行"), ("flights", "航班"), ("e-commerce", "电商"),
    ("shopping", "购物"), ("products", "商品"), ("customer", "客户"),
    ("customers", "客户"), ("crm", "客户管理"), ("support", "支持"),
    ("tickets", "工单"), ("project management", "项目管理"), ("tasks", "任务"),
    ("notes", "笔记"), ("productivity", "效率"), ("collaboration", "协作"),
    ("access", "访问"), ("query", "查询"), ("queries", "查询"), ("records", "记录"),
    ("real-time", "实时"), ("local", "本地"), ("remote", "远程"),
    ("server", "服务端"), ("client", "客户端"), ("tool", "工具"), ("tools", "工具"),
    ("integration", "集成"), ("integrations", "集成"), ("platform", "平台"),
    ("services", "服务"), ("service", "服务"), ("provider", "提供商"),
    ("management", "管理"), ("analysis", "分析"), ("data", "数据"),
    ("models", "模型"), ("model", "模型"), ("agents", "智能体"), ("agent", "智能体"),
    ("context", "上下文"), ("memory", "记忆"), ("prompt", "提示词"),
    ("conversational", "对话式"), ("language", "语言"), ("natural language", "自然语言"),
]
_DSH_ZH_BIGRAMS: dict[str, str] = {
    "网页": "网页", "抓取": "抓取", "搜索": "搜索", "数据": "数据", "文件": "文件",
    "系统": "系统", "代码": "代码", "执行": "执行", "数据库": "数据库", "文档": "文档",
    "图像": "图像", "视频": "视频", "音频": "音频", "翻译": "翻译", "摘要": "摘要",
    "模型": "模型", "智能": "智能", "上下文": "上下文", "记忆": "记忆", "工作": "工作",
    "流程": "流程", "监控": "监控", "日志": "日志", "指标": "指标", "部署": "部署",
    "仓库": "仓库", "通知": "通知", "消息": "消息", "邮件": "邮件", "日历": "日历",
    "支付": "支付", "加密": "加密", "区块": "区块", "钱包": "钱包", "安全": "安全",
    "漏洞": "漏洞", "扫描": "扫描", "合规": "合规", "分析": "分析", "仪表": "仪表",
    "图表": "图表", "可视": "可视", "金融": "金融", "股票": "股票", "行情": "行情",
    "天气": "天气", "地图": "地图", "位置": "位置", "出行": "出行", "航班": "航班",
    "电商": "电商", "购物": "购物", "商品": "商品", "客户": "客户", "支持": "支持",
    "工单": "工单", "项目": "项目", "任务": "任务", "笔记": "笔记", "效率": "效率",
    "协作": "协作", "访问": "访问", "查询": "查询", "记录": "记录", "实时": "实时",
    "本地": "本地", "远程": "远程", "服务": "服务", "工具": "工具", "集成": "集成",
    "平台": "平台", "管理": "管理", "提供": "提供", "商": "商", "用于": "用于",
    "通过": "通过", "支持": "支持", "可以": "可以", "以及": "以及", "并且": "并且",
    "的": "的", "和": "和", "与": "与", "或": "或", "在": "在", "为": "为",
}


def _dsh_market_cache_path(root: Path) -> Path:
    return root / DSH_MARKET_CACHE_REL


def _dsh_market_icon_cache_path(root: Path) -> Path:
    return root / DSH_MARKET_ICON_REL


def _dsh_market_http(url: str, timeout: float = 15.0) -> str:
    """Fetch text via stdlib urllib, with curl as a fallback for SSL quirks."""
    req = urllib.request.Request(url, headers={"User-Agent": "aigroupchat-ui/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8", errors="replace")
    except Exception:
        proc = subprocess.run(
            ["curl", "-fsSL", "--max-time", str(int(timeout) + 5), "-A", "aigroupchat-ui/1.0", url],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout + 10,
        )
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr.decode("utf-8", errors="replace")[-400:] or "curl failed")
        return proc.stdout.decode("utf-8", errors="replace")


def _dsh_market_http_bytes(url: str, timeout: float = 15.0) -> bytes:
    """Fetch bytes (for icon images), with curl fallback."""
    req = urllib.request.Request(url, headers={"User-Agent": "aigroupchat-ui/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()
    except Exception:
        proc = subprocess.run(
            ["curl", "-fsSL", "--max-time", str(int(timeout) + 5), "-A", "aigroupchat-ui/1.0", url],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout + 10,
        )
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr.decode("utf-8", errors="replace")[-400:] or "curl failed")
        return proc.stdout


def _dsh_market_server_name(name: str) -> str:
    slug = re.sub(r"[^a-z0-9_.-]+", "-", str(name or "").lower()).strip("-._")
    slug = slug[:64]
    if not slug or not re.match(r"^[a-z0-9]", slug):
        slug = "mcp-" + slug
    return slug[:64]


def _dsh_market_install_from_cmd(cmd: str, server_name: str) -> dict[str, Any] | None:
    """Convert an `npx -y ...` command from the README into install_body."""
    try:
        parts = shlex.split(str(cmd or "").strip())
    except ValueError:
        return None
    if len(parts) < 2 or parts[0] != "npx":
        return None
    args = parts[1:]
    # Placeholder arguments (setup <client>, etc.) need user input; do not auto-install.
    if any(a in {"<client>", "<token>", "<api-key>"} or ("<" in a and ">" in a) for a in args):
        return None
    return {
        "serverName": server_name,
        "command": DSH_MARKET_NPX,
        "args": args,
        "env": {},
    }


def _dsh_market_category(slug: str) -> dict[str, Any]:
    key = slug if slug in DSH_MARKET_CATEGORIES else "other"
    zh, icon, en = DSH_MARKET_CATEGORIES[key]
    return {"key": key, "zh": zh, "en": en, "icon": icon}


def _dsh_market_infer_category(text: str) -> dict[str, Any]:
    low = " " + str(text or "").lower() + " "
    for slug, kws in _DSH_CATEGORY_KEYWORDS:
        if any(k in low for k in kws):
            return _dsh_market_category(slug)
    return _dsh_market_category("other")


def _dsh_market_zh(description: str, limit: int = 220) -> str:
    """Very small offline keyword localisation: keeps tech terms, translates common nouns."""
    text = str(description or "").strip()
    if not text:
        return ""
    out = text
    for en, zh in _DSH_ZH_PHRASES:
        out = re.sub(r"(?<![A-Za-z])" + re.escape(en) + r"(?![A-Za-z])", zh, out, flags=re.I)
    # Translate leftover English word clusters word-by-word using a tiny dictionary;
    # unknown words are kept as-is so the meaning is never invented.
    for en, zh in _DSH_ZH_WORDS:
        out = re.sub(r"(?<![A-Za-z])" + re.escape(en) + r"(?![A-Za-z])", zh, out, flags=re.I)
    out = re.sub(r"\s+", " ", out).strip()
    return out[:limit]


_DSH_ZH_WORDS: list[tuple[str, str]] = [
    ("add", "添加"), ("delete", "删除"), ("create", "创建"), ("list", "列出"),
    ("get", "获取"), ("fetch", "获取"), ("send", "发送"), ("read", "读取"),
    ("write", "写入"), ("edit", "编辑"), ("update", "更新"), ("manage", "管理"),
    ("run", "运行"), ("execute", "执行"), ("convert", "转换"), ("generate", "生成"),
    ("upload", "上传"), ("download", "下载"), ("sync", "同步"), ("export", "导出"),
    ("import", "导入"), ("analyze", "分析"), ("track", "跟踪"), ("watch", "监视"),
    ("check", "检查"), ("validate", "校验"), ("test", "测试"), ("build", "构建"),
    ("hosted", "托管"), ("hosting", "托管"), ("open source", "开源"),
    ("official", "官方"), ("community", "社区"), ("free", "免费"),
    ("requires", "需要"), ("support", "支持"), ("supports", "支持"),
    ("based on", "基于"), ("for", "用于"), ("with", "带"), ("and", "和"),
    ("the", ""), ("a", ""), ("an", ""), ("of", "的"), ("to", "到"),
    ("in", "在"), ("on", "在"), ("your", "你的"), ("all", "所有"),
    ("any", "任意"), ("multiple", "多个"), ("custom", "自定义"),
    ("files", "文件"), ("file", "文件"), ("folders", "文件夹"),
    ("images", "图片"), ("image", "图片"), ("videos", "视频"),
    ("text", "文本"), ("string", "字符串"), ("numbers", "数字"),
    ("records", "记录"), ("rows", "行"), ("columns", "列"), ("table", "表"),
    ("tables", "表"), ("schema", "模式"), ("index", "索引"), ("indexes", "索引"),
    ("queries", "查询"), ("query", "查询"), ("results", "结果"),
    ("users", "用户"), ("user", "用户"), ("teams", "团队"), ("team", "团队"),
    ("projects", "项目"), ("project", "项目"), ("issues", "问题"), ("issue", "问题"),
    ("messages", "消息"), ("message", "消息"), ("channels", "频道"),
    ("threads", "主题"), ("posts", "帖子"), ("comments", "评论"),
    ("repos", "仓库"), ("repo", "仓库"), ("repositories", "仓库"),
    ("commits", "提交"), ("branches", "分支"), ("pulls", "拉取请求"),
    ("merge", "合并"), ("release", "发布"), ("releases", "发布"),
    ("docs", "文档"), ("pages", "页面"), ("blocks", "块"), ("databases", "数据库"),
    ("servers", "服务"), ("server", "服务"), ("client", "客户端"),
    ("api", "API"), ("apis", "API"), ("sdk", "SDK"), ("mcp", "MCP"),
    ("ai", "AI"), ("llm", "LLM"), ("nlp", "NLP"), ("ocr", "OCR"),
    ("json", "JSON"), ("yaml", "YAML"), ("csv", "CSV"), ("pdf", "PDF"),
    ("url", "URL"), ("http", "HTTP"), ("https", "HTTPS"), ("web", "网页"),
    ("internet", "互联网"), ("network", "网络"), ("online", "在线"),
    ("offline", "离线"), ("cloud", "云"), ("desktop", "桌面"),
    ("mobile", "移动端"), ("fast", "快速"), ("simple", "简单"),
    ("easy", "易用"), ("powerful", "强大"), ("modern", "现代"),
    ("secure", "安全"), ("private", "私有"), ("public", "公开"),
    ("search", "搜索"), ("find", "查找"), ("filter", "过滤"), ("sort", "排序"),
    ("show", "展示"), ("display", "展示"), ("view", "查看"), ("preview", "预览"),
    ("open", "打开"), ("close", "关闭"), ("start", "启动"), ("stop", "停止"),
    ("deploy", "部署"), ("install", "安装"), ("config", "配置"), ("configure", "配置"),
    ("settings", "设置"), ("options", "选项"), ("features", "功能"), ("feature", "功能"),
]


DSH_MARKET_STAR_REL = "state/dsh_market_stars.json"
DSH_MARKET_STAR_TTL_SEC = 7 * 24 * 3600
DSH_MARKET_STAR_MAX = 260
DSH_MARKET_STAR_BUDGET_SEC = 20.0
_DSH_GLAMA_DESC_STARS_RE = re.compile(r"([0-9][0-9,]*)\s*(?:GitHub|GH)\s*stars", re.I)
_DSH_GLAMA_DESC_TOOLS_RE = re.compile(r"([0-9][0-9,]*)\s*tools\b")
_DSH_GLAMA_DESC_RATE_RE = re.compile(r"(?:tool definitions|maintenance)\s+rated\s+([A-F])")


def _dsh_market_glama_stats(url: str) -> dict[str, Any]:
    """Read a Glama score badge SVG and pull the human-readable stats it embeds.

    The badge <desc> contains e.g. "40,474 GitHub stars, 25 tools, maintenance rated A".
    This is Glama's own published summary, so it needs no GitHub API token and no
    per-repo GitHub calls. Failures are swallowed (return {}) so the market still works.
    """
    if not url.startswith("https://glama.ai/"):
        return {}
    raw = ""
    for attempt in range(2):
        try:
            raw = _dsh_market_http(url + "/badges/score.svg", timeout=8.0)
            if raw:
                break
        except Exception:
            raw = ""
        time.sleep(0.6)
    if not raw:
        return {}
    m = re.search(r"<desc>(.*?)</desc>", raw, re.S | re.I)
    desc = m.group(1) if m else raw
    out: dict[str, Any] = {}
    sm = _DSH_GLAMA_DESC_STARS_RE.search(desc)
    if sm:
        try:
            out["github_stars"] = int(sm.group(1).replace(",", ""))
        except Exception:
            pass
    tm = _DSH_GLAMA_DESC_TOOLS_RE.search(desc)
    if tm:
        try:
            out["tools"] = int(tm.group(1).replace(",", ""))
        except Exception:
            pass
    grades = _DSH_GLAMA_DESC_RATE_RE.findall(desc)
    if grades:
        out["grade"] = grades[0].upper()
    return out


def _dsh_market_stars(it: dict[str, Any], stats: dict[str, Any] | None = None) -> dict[str, Any]:
    """1-5 stars blended from Glama stats + real GitHub star count + our usability signals.

    No GitHub API is used. Glama already publishes GitHub stars inside its badge, which
    we cache for a week, so this never hits GitHub rate limits.
    """
    stats = stats or {}
    gh = stats.get("github_stars")
    glama_score = it.get("glama_score")
    base = 2.0
    if isinstance(gh, int) and gh >= 0:
        # log scale: 0 -> 0, 10 -> ~1.5, 100 -> ~2.6, 1k -> ~3.6, 10k -> ~4.6, 40k -> 5
        import math
        base = 2.0 + min(3.0, math.log10(gh + 1) / 1.0 * 0.62)
        base = max(1.0, min(5.0, base))
    elif isinstance(glama_score, (int, float)):
        base = max(1.0, min(5.0, float(glama_score) / 20.0))
    adj = 0.0
    grade = str(stats.get("grade") or "").upper()
    if grade in ("A", "B"):
        adj += 0.3
    elif grade == "F":
        adj -= 0.5
    if it.get("installable") and not it.get("requires_config"):
        adj += 0.3
    if it.get("repo"):
        adj += 0.15
    if it.get("requires_config"):
        adj -= 0.2
    total = max(1.0, min(5.0, base + adj))
    if isinstance(gh, int) or grade:
        source = "glama-stats"
    elif isinstance(glama_score, (int, float)):
        source = "glama-score"
    else:
        source = "usability"
    return {
        "score": round(total, 1),
        "glama_score": glama_score,
        "github_stars": gh if isinstance(gh, int) else None,
        "tools": stats.get("tools"),
        "grade": grade or None,
        "source": source,
    }


_DSH_MARKET_BG_KEY = "__background__"


def _dsh_market_fetch_glama_stats(root: Path, items: list[dict[str, Any]],
                                  _skip_cache_read: bool = False) -> dict[str, dict[str, Any]]:
    """Fetch Glama badge stats for entries that carry a glama_url, with a 7-day cache.

    Concurrency is capped and total work is bounded by DSH_MARKET_STAR_MAX so a cold
    refresh stays fast; the rest fill in on later refreshes.
    """
    path = root / DSH_MARKET_STAR_REL
    cache: dict[str, Any] = {}
    if path.is_file():
        try:
            cache = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            cache = {}
    entries = cache.get("entries") if isinstance(cache.get("entries"), dict) else {}
    now = time.time()

    def _cached(url: str) -> dict[str, Any] | None:
        if _skip_cache_read:
            return None
        hit = entries.get(url)
        if not isinstance(hit, dict):
            return None
        stats = hit.get("stats")
        ttl = DSH_MARKET_STAR_TTL_SEC if stats else 600
        if now - float(hit.get("fetched_at") or 0) < ttl:
            return stats or {}
        return None

    out: dict[str, dict[str, Any]] = {}
    todo: list[str] = []
    for it in items:
        url = str(it.get("glama_url") or "").strip()
        if not url:
            continue
        hit = _cached(url)
        if hit is not None:
            out[url] = hit
        elif url not in todo:
            todo.append(url)

    if not out and not _skip_cache_read:
        import threading
        # Cold cache: answer immediately with usability scores, fill stars in background.
        pending = todo[:DSH_MARKET_STAR_MAX]

        def _bg() -> None:
            try:
                _dsh_market_fetch_glama_stats(root, [{"glama_url": u} for u in pending],
                                              _skip_cache_read=True)
            except Exception:
                pass

        threading.Thread(target=_bg, daemon=True).start()
        return {_DSH_MARKET_BG_KEY: True}

    todo = todo[:DSH_MARKET_STAR_MAX]
    if todo:
        import threading
        from concurrent.futures import ThreadPoolExecutor
        deadline = time.time() + DSH_MARKET_STAR_BUDGET_SEC
        lock = threading.Lock()

        def _work(u: str):
            if time.time() > deadline:
                return u, None
            return u, _dsh_market_glama_stats(u)

        with ThreadPoolExecutor(max_workers=10) as pool:
            futures = [pool.submit(_work, u) for u in todo]
            for f in futures:
                try:
                    url, stats = f.result(timeout=max(1.0, deadline - time.time() + 10))
                except Exception:
                    continue
                if stats is None:
                    continue
                with lock:
                    out[url] = stats
                    # Cache successes for a week; cache empty results briefly so a
                    # transient SSL hiccup does not pin "no data" for 7 days.
                    entries[url] = {"stats": stats, "fetched_at": time.time()}
        if _skip_cache_read and path.is_file():
            try:
                fresh = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(fresh.get("entries"), dict):
                    entries = {**fresh["entries"], **entries}
            except Exception:
                pass
        cache["entries"] = entries
        cache["updated_at"] = time.time()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            _atomic_write_json(path, cache)
        except Exception:
            pass
        if _skip_cache_read:
            return out
    return out


def _dsh_market_icon_entry(root: Path, icon_url: str) -> str:
    """Download + cache an icon; return local API path (or '' on failure)."""
    url = str(icon_url or "").strip()
    if not url.startswith(("http://", "https://")):
        return ""
    cache_path = _dsh_market_icon_cache_path(root)
    cache: dict[str, Any] = {}
    if cache_path.is_file():
        try:
            cache = json.loads(cache_path.read_text(encoding="utf-8"))
        except Exception:
            cache = {}
    icons = cache.get("icons") if isinstance(cache.get("icons"), dict) else {}
    key = str(abs(hash(url)))
    hit = icons.get(key)
    now = time.time()
    if isinstance(hit, dict) and hit.get("path") and now - float(hit.get("fetched_at") or 0) < DSH_MARKET_ICON_TTL_SEC:
        return str(hit["path"])
    if len(icons) >= DSH_MARKET_ICON_MAX and key not in icons:
        return ""
    try:
        raw = _dsh_market_http_bytes(url, timeout=10.0)
        if not raw or len(raw) > 512 * 1024:
            return ""
        ext = ".png"
        mime = "image/png"
        if raw[:3] == b"\xff\xd8\xff":
            ext, mime = ".jpg", "image/jpeg"
        elif raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
            ext, mime = ".webp", "image/webp"
        elif raw[:4] == b"<svg" or raw[:5] == b"<?xml" and b"<svg" in raw[:400]:
            ext, mime = ".svg", "image/svg+xml"
        elif raw[:3] == b"GIF":
            ext, mime = ".gif", "image/gif"
        elif raw[:4] != b"\x89PNG":
            return ""
        fname = f"icon-{key}{ext}"
        out_dir = root / "ui" / "frontend" / "dist" / "market-icons"
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / fname).write_bytes(raw)
        rel = f"market-icons/{fname}"
        icons[key] = {"url": url, "path": rel, "mime": mime, "fetched_at": now}
        cache["icons"] = icons
        cache["updated_at"] = now
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write_json(cache_path, cache)
        return rel
    except Exception:
        return ""


def _dsh_market_parse_official(raw: str) -> list[dict[str, Any]]:
    doc = json.loads(raw)
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in (doc.get("servers") or []):
        s = entry.get("server") if isinstance(entry, dict) else None
        if not isinstance(s, dict):
            continue
        name = str(s.get("name") or "").strip()
        if not name or name in seen:
            continue
        seen.add(name)
        title = str(s.get("title") or name)
        desc = str(s.get("description") or "").strip()
        website = str(s.get("websiteUrl") or "").strip()
        repo = s.get("repository")
        repo_url = str(repo.get("url") if isinstance(repo, dict) else repo or "").strip()
        packages = [p for p in (s.get("packages") or []) if isinstance(p, dict)]
        npm_pkg = next((p for p in packages if str(p.get("registryType") or "").lower() == "npm"), None)
        remotes = [r for r in (s.get("remotes") or []) if isinstance(r, dict)]
        remote_url = str(remotes[0].get("url") if remotes else "").strip()
        icons = [i for i in (s.get("icons") or []) if isinstance(i, dict) and i.get("src")]
        icon_url = str(icons[0].get("src") or "").strip() if icons else ""

        installable = False
        requires_config = False
        reason = ""
        install_body = None
        command_display = ""
        npm_transport = npm_pkg.get("transport") if isinstance(npm_pkg, dict) else None
        if npm_pkg and isinstance(npm_transport, dict) and str(npm_transport.get("type") or "").lower() == "stdio":
            identifier = str(npm_pkg.get("identifier") or "").strip()
            if identifier:
                server_name = "registry-" + _dsh_market_server_name(name)
                command_display = f"npx -y {identifier}"
                install_body = {
                    "serverName": server_name,
                    "command": DSH_MARKET_NPX,
                    "args": ["-y", identifier],
                    "env": {},
                }
                installable = True
                requires_config = bool(_DSH_MARKET_KEY_RE.search(desc))
                if requires_config:
                    reason = "可能需要 API Key / 凭据，请查看项目文档"
        elif remote_url:
            command_display = remote_url
            reason = "远程 streamable-http 服务，当前 DSH 底座暂不一键挂载"
        else:
            reason = "当前注册项没有可直接安装的标准命令"

        items.append({
            "id": "registry-" + _dsh_market_server_name(name),
            "name": name,
            "title": title,
            "description": desc[:600],
            "description_zh": _dsh_market_zh(desc),
            "source": "official_registry",
            "source_url": "https://registry.modelcontextprotocol.io/",
            "website": website,
            "repo": repo_url,
            "remote_url": remote_url,
            "icon_url": icon_url,
            "category": _dsh_market_infer_category(f"{title} {name} {desc}"),
            "tags": [],
            "glama_score": None,
            "glama_url": "",
            "installable": installable,
            "requires_config": requires_config,
            "reason": reason,
            "command_display": command_display,
            "install_body": install_body,
        })
    return items


def _dsh_market_parse_awesome(raw: str) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    current_slug = "other"
    current_head = ""
    for raw_line in (raw or "").splitlines():
        line = raw_line.strip()
        head = _DSH_AWESOME_HEAD_RE.match(line)
        if head:
            current_head = head.group(1)
            current_slug = head.group(2)
            continue
        if line.startswith("## "):
            current_slug, current_head = "other", ""
            continue
        if not line.startswith("- [") or "]" not in line:
            continue
        link = _DSH_MD_LINK_RE.search(line)
        if not link:
            continue
        name = link.group(1).strip()
        repo = link.group(2).strip()
        if name in seen:
            continue
        seen.add(name)
        ticks = _DSH_BACKTICK_RE.findall(line)
        cmd = next((t.strip() for t in ticks if t.strip().startswith(("npx ", "uvx ", "uv "))), "")
        desc = line.split(" - ", 1)[1].strip() if " - " in line else ""
        desc = re.sub(r"`[^`]+`", "", desc).strip()
        desc = re.sub(r"\[!\[[^\]]*\]\([^)]*\)\]\([^)]*\)", "", desc).strip()
        desc = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", desc).strip()

        glama = _DSH_GLAMA_RE.search(line)
        glama_url = glama.group(2).strip() if glama else ""
        glama_score = None
        # README does not embed the numeric score; the badge image is rendered client-side.
        tags: list[str] = []
        for ch, tag in _DSH_AWESOME_LANG_ICONS.items():
            if ch in line.split(" - ", 1)[0]:
                tags.append(tag)
        tags = list(dict.fromkeys(tags))[:4]

        is_npx = cmd.startswith("npx")
        install_body = None
        reason = ""
        requires_config = False
        if is_npx:
            install_body = _dsh_market_install_from_cmd(cmd, _dsh_market_server_name(name))
            requires_config = bool(_DSH_MARKET_KEY_RE.search(desc))
            if not install_body:
                reason = "命令包含交互式占位参数，暂不支持一键安装"
            elif requires_config:
                reason = "可能需要 API Key / 凭据；安装后请按项目文档配置 env"
        elif cmd:
            reason = "需要 uvx / uv（Python），当前雷神未预装，暂不一键安装"
        else:
            reason = "仅提供仓库/官网链接，没有可直接挂载的 npx 命令"

        cat = _dsh_market_category(current_slug)
        if not cat.get("zh") or cat["key"] == "other":
            cat = _dsh_market_infer_category(f"{name} {desc}")
        items.append({
            "id": "awesome-" + _dsh_market_server_name(name),
            "name": name,
            "title": name,
            "description": desc[:600],
            "description_zh": _dsh_market_zh(desc),
            "source": "awesome_community",
            "source_url": "https://github.com/punkpeye/awesome-mcp-servers",
            "website": "",
            "repo": repo,
            "remote_url": "",
            "icon_url": "",
            "category": cat,
            "category_heading": current_head,
            "tags": tags,
            "glama_score": glama_score,
            "glama_url": glama_url,
            "installable": bool(install_body),
            "requires_config": requires_config,
            "reason": reason,
            "command_display": cmd,
            "install_body": install_body,
        })
    return items


def read_dsh_marketplace(root: Path, force: bool = False) -> dict[str, Any]:
    """Fetch (or read cached) MCP plugin marketplace data.

    Uses Python stdlib only. Never logs secrets. Falls back to a stale cache when
    the network fails. Only keyless stdio/npx entries are marked installable.
    """
    cache_path = _dsh_market_cache_path(root)
    cached: dict[str, Any] = {}
    if cache_path.is_file():
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
        except Exception:
            cached = {}
    now = time.time()
    if (not force and isinstance(cached, dict) and cached.get("ok")
            and now - float(cached.get("generated_at") or 0) < DSH_MARKET_TTL_SEC):
        return cached

    warnings: list[str] = []
    sources: list[dict[str, Any]] = []
    items: list[dict[str, Any]] = []
    cached_items = list(cached.get("items") or []) if isinstance(cached, dict) else []
    cached_sources = list(cached.get("sources") or []) if isinstance(cached, dict) else []
    cached_by_source: dict[str, list[dict[str, Any]]] = {}
    for item in cached_items:
        if isinstance(item, dict) and item.get("source"):
            cached_by_source.setdefault(str(item["source"]), []).append(item)

    def _restore_source(source_name: str, error: Exception) -> None:
        stale = cached_by_source.get(source_name) or []
        if stale:
            items.extend(stale)
            source_meta = next((s for s in cached_sources if isinstance(s, dict) and s.get("name") == source_name), None)
            if source_meta:
                sources.append(dict(source_meta))
            warnings.append(f"{source_name} 获取失败，使用上次缓存的 {len(stale)} 条: {type(error).__name__}")
        else:
            warnings.append(f"{source_name} 获取失败: {type(error).__name__}: {error}")

    try:
        official_raw = _dsh_market_http(DSH_MARKET_REGISTRY_URL, timeout=20.0)
        official_items = _dsh_market_parse_official(official_raw)
        items.extend(official_items)
        sources.append({"name": "official_registry", "url": DSH_MARKET_REGISTRY_URL, "count": len(official_items)})
    except Exception as e:
        _restore_source("official_registry", e)
    try:
        awesome_raw = _dsh_market_http(DSH_MARKET_AWESOME_URL, timeout=25.0)
        awesome_items = _dsh_market_parse_awesome(awesome_raw)
        items.extend(awesome_items)
        sources.append({"name": "awesome_community", "url": DSH_MARKET_AWESOME_URL, "count": len(awesome_items)})
    except Exception as e:
        _restore_source("awesome_community", e)

    if not items and isinstance(cached, dict) and cached.get("items"):
        result = dict(cached)
        result["warnings"] = warnings + list(cached.get("warnings") or [])
        return result

    # Actionable flag: anything the user can act on right now (install / fill env).
    for it in items:
        it["actionable"] = bool(it.get("installable") or it.get("requires_config"))
        # env_keys: let the UI build an editable form for "requires config" entries.
        keys: list[str] = []
        pats = it.get("env_keys") or []
        if isinstance(pats, list):
            keys = [str(k).strip() for k in pats if str(k).strip()]
        if not keys:
            env = (it.get("install_body") or {}).get("env") or {}
            if isinstance(env, dict):
                keys = [str(k) for k in env.keys()]
        if not keys and not it.get("requires_config") and any(("Key" in str(t)) for t in (it.get("tags") or [])):
            keys = ["API_KEY"]
        if not keys and it.get("requires_config"):
            text = " ".join(str(it.get(k) or "") for k in
                            ("description", "reason", "command_display", "remote_url"))
            for m in re.findall(r"\b([A-Z][A-Z0-9_]{2,}(?:_API_KEY|_TOKEN|_KEY|_SECRET|_URL|_ID))\b", text):
                if m not in keys:
                    keys.append(m)
            for m in re.findall(r"\b([A-Z][A-Z0-9]*_[A-Z0-9_]{2,})\b", text):
                if m not in keys and not m.startswith(("MCP_", "DSH_")):
                    keys.append(m)
            if not keys:
                keys = ["API_KEY"]
        it["env_keys"] = keys[:12]

    # Stars: real GitHub stars (via Glama badge text) + usability, then icons.
    # Stars refresh in the background: the API stays fast and each round fills in
    # more entries, so we never block the page for minutes on cold start.
    glama_stats = _dsh_market_fetch_glama_stats(root, items)
    if glama_stats.get(_DSH_MARKET_BG_KEY):
        warnings.append("星级数据正在后台刷新，稍后刷新页面即可看到更多评分")
    for it in items:
        url = str(it.get("glama_url") or "").strip()
        it["stars"] = _dsh_market_stars(it, glama_stats.get(url) if url else None)
    icon_budget = DSH_MARKET_ICON_MAX
    for it in items:
        if icon_budget <= 0:
            break
        if not it.get("icon_url"):
            continue
        local = _dsh_market_icon_entry(root, it["icon_url"])
        if local:
            it["icon"] = local
            icon_budget -= 1

    categories: dict[str, dict[str, Any]] = {}
    for it in items:
        cat = it.get("category") or _dsh_market_category("other")
        node = categories.setdefault(cat["key"], {
            "key": cat["key"], "zh": cat["zh"], "en": cat["en"], "icon": cat["icon"], "count": 0,
        })
        node["count"] += 1
    cat_list = sorted(categories.values(), key=lambda c: (-c["count"], c["key"]))

    result = {
        "ok": True,
        "generated_at": now,
        "sources": sources,
        "categories": cat_list,
        "items": items,
        "warnings": warnings,
    }
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write_json(cache_path, result)
    except Exception as e:
        warnings.append(f"缓存写入失败: {type(e).__name__}: {e}")
    return result
