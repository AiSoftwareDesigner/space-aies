#!/usr/bin/env python3
"""Unified 1:1 Solo Agent execution, Project->Session history tree & native CLI extension bridge."""
from __future__ import annotations

import asyncio
import contextlib
import fcntl
import hashlib
import json
import mimetypes
import os
import re
import shlex
import sqlite3
import sys
import threading
import time
import urllib.parse
import uuid
from pathlib import Path
from typing import Any, Callable

import ops_helper as ops
import pools_helper as pools

AGENT_BOT_POOL_MAP: dict[str, str] = {
    **pools.AGENT_BOT_POOL_MAP,
    "deepseekweb": "deepseek-web",
    "deepseek-web": "deepseek-web",
    "googleweb": "google-web",
    "google-web": "google-web",
}

WEB_BACKENDS = {
    "geminiweb", "chatgptweb", "gemini-web", "chatgpt-web",
    "deepseekweb", "deepseek-web", "googleweb", "google-web",
}
SAFE_ID_RE = re.compile(r"^[A-Za-z0-9._:@/-]{1,180}$")
EXT_NAME_RE = re.compile(r"^[A-Za-z0-9._@:/+-]{1,140}$")
PROXY_DEFAULT = os.environ.get("BOTS_PROXY") or os.environ.get("https_proxy") or "http://127.0.0.1:7890"


def _real_home() -> Path:
    return Path(os.environ.get("BOTS_REAL_HOME") or "/home/ubuntu")


SOLO_UPLOAD_MAX_BYTES = 25 * 1024 * 1024
_SOLO_TEXT_EXTS = {
    ".txt", ".md", ".markdown", ".json", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf",
    ".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".html", ".htm", ".css", ".scss",
    ".xml", ".csv", ".tsv", ".sql", ".sh", ".bash", ".zsh", ".env", ".log", ".java", ".go",
    ".rs", ".c", ".cpp", ".h", ".hpp", ".rb", ".php", ".swift", ".kt", ".vue", ".svelte",
}

def _solo_uploads_root(root: Path) -> Path:
    d = (root / "state" / "solo_uploads").resolve()
    d.mkdir(parents=True, exist_ok=True)
    return d

def _safe_upload_filename(filename: str) -> str:
    raw = Path(str(filename or "upload.bin")).name
    cleaned = re.sub(r"[^A-Za-z0-9._\-\u4e00-\u9fff]+", "_", raw).strip("._ ")
    if not cleaned:
        cleaned = "upload.bin"
    return cleaned[:120]

def save_solo_attachment(
    root: Path,
    *,
    filename: str,
    raw_bytes: bytes,
    mime: str = "",
) -> dict[str, Any]:
    if not raw_bytes:
        raise ValueError("Uploaded file is empty")
    if len(raw_bytes) > SOLO_UPLOAD_MAX_BYTES:
        raise ValueError(f"File exceeds {SOLO_UPLOAD_MAX_BYTES // (1024 * 1024)}MB limit")
    safe_name = _safe_upload_filename(filename)
    guessed_mime = (mime or "").split(";")[0].strip().lower()
    if not guessed_mime or guessed_mime == "application/octet-stream":
        guessed_mime = (mimetypes.guess_type(safe_name)[0] or "application/octet-stream").lower()
    is_image = guessed_mime.startswith("image/") or Path(safe_name).suffix.lower() in {
        ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg", ".ico", ".avif",
    }
    day_dir = time.strftime("%Y%m%d")
    uid = uuid.uuid4().hex[:10]
    rel_path = f"{day_dir}/{uid}_{safe_name}"
    base = _solo_uploads_root(root)
    target = (base / rel_path).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(raw_bytes)
    return {
        "id": uid,
        "name": safe_name,
        "filename": safe_name,
        "mime": guessed_mime,
        "size": len(raw_bytes),
        "is_image": bool(is_image),
        "path": str(target),
        "rel_path": rel_path,
        "url": f"/api/solo/uploads/{urllib.parse.quote(rel_path, safe='/')}",
    }

def resolve_solo_attachment_path(root: Path, rel_path: str) -> Path:
    base = _solo_uploads_root(root)
    cleaned = str(rel_path or "").lstrip("/")
    target = (base / cleaned).resolve()
    try:
        target.relative_to(base)
    except ValueError as exc:
        raise PermissionError("Invalid attachment path") from exc
    if not target.is_file():
        raise FileNotFoundError(cleaned)
    return target

def _normalize_solo_attachments(root: Path, attachments: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    if not isinstance(attachments, list):
        return []
    out: list[dict[str, Any]] = []
    base = _solo_uploads_root(root)
    for item in attachments[:12]:
        if not isinstance(item, dict):
            continue
        rel = str(item.get("rel_path") or "").strip().lstrip("/")
        fpath = str(item.get("path") or "").strip()
        resolved: Path | None = None
        if rel:
            try:
                resolved = resolve_solo_attachment_path(root, rel)
            except Exception:
                resolved = None
        if resolved is None and fpath:
            try:
                cand = Path(fpath).resolve()
                cand.relative_to(base)
                if cand.is_file():
                    resolved = cand
                    rel = str(cand.relative_to(base)).replace(os.sep, "/")
            except Exception:
                resolved = None
        name = _safe_upload_filename(str(item.get("name") or item.get("filename") or (resolved.name if resolved else "file")))
        mime = str(item.get("mime") or mimetypes.guess_type(name)[0] or "application/octet-stream").lower()
        is_image = bool(item.get("is_image")) or mime.startswith("image/")
        size = int(item.get("size") or (resolved.stat().st_size if resolved else 0))
        url = str(item.get("url") or (f"/api/solo/uploads/{urllib.parse.quote(rel, safe='/')}" if rel else ""))
        out.append({
            "id": str(item.get("id") or uuid.uuid4().hex[:8]),
            "name": name,
            "filename": name,
            "mime": mime,
            "size": size,
            "is_image": is_image,
            "path": str(resolved) if resolved else fpath,
            "rel_path": rel,
            "url": url,
        })
    return out

def format_attachments_for_prompt(attachments: list[dict[str, Any]]) -> str:
    if not attachments:
        return ""
    lines = ["[用户附加的文件/图片列表]"]
    inline_blocks: list[str] = []
    for idx, att in enumerate(attachments, 1):
        name = att.get("name") or "file"
        mime = att.get("mime") or "application/octet-stream"
        size = int(att.get("size") or 0)
        fpath = str(att.get("path") or "")
        kind = "图片" if att.get("is_image") else "文件"
        lines.append(f"{idx}. [{kind}] {name} ({mime}, {size} bytes) | 本机路径: {fpath}")
        if fpath and not att.get("is_image"):
            fp = Path(fpath)
            ext = fp.suffix.lower()
            is_text = ext in _SOLO_TEXT_EXTS or mime.startswith("text/") or mime in ("application/json", "application/xml", "application/javascript")
            if is_text and fp.is_file() and size <= 64 * 1024:
                try:
                    content = fp.read_text(encoding="utf-8", errors="replace")
                    if len(content) > 6000:
                        content = content[:6000] + "\n... [文件内容过长已截断，完整内容请通过本机路径读取]"
                    inline_blocks.append(f"--- 附件 {idx}: {name} ---\n{content}\n--- 附件 {idx} 结束 ---")
                except Exception:
                    pass
    lines.append("提示：以上文件已保存在本机上述绝对路径，如有需要可直接读取或分析。")
    if inline_blocks:
        lines.append("")
        lines.extend(inline_blocks)
    return "\n".join(lines)


def _solo_db_path(root: Path) -> Path:
    p = root / "state" / "solo_console.sqlite"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


_SOLO_DB_INIT_LOCK = threading.Lock()
_INITIALIZED_SOLO_DBS: set[tuple[str, int]] = set()


@contextlib.contextmanager
def _solo_db(root: Path, *, readonly: bool = False):
    db_p = _solo_db_path(root)
    ino = db_p.stat().st_ino if db_p.exists() else 0
    key = (str(db_p), ino)
    need_init = key not in _INITIALIZED_SOLO_DBS or not db_p.exists() or db_p.stat().st_size == 0
    if readonly and not need_init and db_p.exists():
        con = sqlite3.connect(f"file:{db_p}?mode=ro", uri=True, timeout=30)
    else:
        con = sqlite3.connect(str(db_p), timeout=30)
    con.row_factory = sqlite3.Row
    try:
        con.execute("PRAGMA busy_timeout=30000")
        if need_init:
            with _SOLO_DB_INIT_LOCK:
                cur_ino = db_p.stat().st_ino if db_p.exists() else 0
                cur_key = (str(db_p), cur_ino)
                if cur_key not in _INITIALIZED_SOLO_DBS or not db_p.exists() or db_p.stat().st_size == 0:
                    con.execute("PRAGMA journal_mode=WAL")
                    con.execute("PRAGMA synchronous=NORMAL")
                    con.execute(
                        """
                        CREATE TABLE IF NOT EXISTS solo_sessions (
                            bot TEXT NOT NULL,
                            account TEXT NOT NULL,
                            project_id TEXT NOT NULL,
                            project_path TEXT NOT NULL DEFAULT '',
                            session_id TEXT NOT NULL,
                            title TEXT NOT NULL DEFAULT '',
                            is_web INTEGER NOT NULL DEFAULT 0,
                            conversation_id TEXT NOT NULL DEFAULT '',
                            channel TEXT NOT NULL DEFAULT '',
                            created_at REAL NOT NULL,
                            updated_at REAL NOT NULL,
                            deleted INTEGER NOT NULL DEFAULT 0,
                            PRIMARY KEY (bot, project_id, session_id)
                        )
                        """
                    )
                    con.execute(
                        """
                        CREATE TABLE IF NOT EXISTS solo_messages (
                            id INTEGER PRIMARY KEY AUTOINCREMENT,
                            bot TEXT NOT NULL,
                            account TEXT NOT NULL,
                            project_id TEXT NOT NULL,
                            session_id TEXT NOT NULL,
                            role TEXT NOT NULL,
                            text TEXT NOT NULL,
                            meta_json TEXT NOT NULL DEFAULT '{}',
                            created_at REAL NOT NULL
                        )
                        """
                    )
                    con.execute(
                        "CREATE INDEX IF NOT EXISTS idx_solo_msg_lookup ON solo_messages(bot, project_id, session_id, id)"
                    )
                    con.execute(
                        """
                        CREATE TABLE IF NOT EXISTS solo_projects (
                            bot TEXT NOT NULL,
                            project_id TEXT NOT NULL,
                            name TEXT NOT NULL DEFAULT '',
                            project_path TEXT NOT NULL DEFAULT '',
                            created_at REAL NOT NULL,
                            updated_at REAL NOT NULL,
                            deleted INTEGER NOT NULL DEFAULT 0,
                            PRIMARY KEY (bot, project_id)
                        )
                        """
                    )
                    con.execute(
                        """
                        CREATE TABLE IF NOT EXISTS solo_account_bindings (
                            bot TEXT NOT NULL,
                            project_id TEXT NOT NULL,
                            session_id TEXT NOT NULL,
                            account TEXT NOT NULL,
                            conversation_id TEXT NOT NULL DEFAULT '',
                            channel TEXT NOT NULL DEFAULT '',
                            remote_project_url TEXT NOT NULL DEFAULT '',
                            synced_msg_id INTEGER NOT NULL DEFAULT 0,
                            updated_at REAL NOT NULL,
                            PRIMARY KEY (bot, project_id, session_id, account)
                        )
                        """
                    )
                    con.commit()
                    _INITIALIZED_SOLO_DBS.add((str(db_p), db_p.stat().st_ino if db_p.exists() else 0))
        yield con
        if not readonly:
            con.commit()
    finally:
        con.close()


def _quick_pool_accounts_summary(root: Path, bot: str, pool: str) -> list[dict[str, Any]]:
    detail = pools.read_pool_detail(
        root, pool, probe=False, include_bindings=False, include_seal=False, lite=True, apps_snap={},
    )
    rows = list(detail.get("accounts") or [])
    if pool == "cursor" and not rows:
        return [{"name": "local-default", "status": "ok"}]
    return rows


def _model_entry(root: Path, bot_id: str, *, include_counts: bool = False) -> dict[str, Any]:
    doc = pools.load_json(root / "bots.json", [])
    items = doc if isinstance(doc, list) else (doc.get("bots") if isinstance(doc, dict) else [])
    for bot in items or []:
        if not isinstance(bot, dict):
            continue
        bid = str(bot.get("name") or bot.get("backend") or "").strip()
        backend = str(bot.get("backend") or bid).strip()
        if bot_id not in (bid, backend):
            continue
        pool = AGENT_BOT_POOL_MAP.get(backend) or AGENT_BOT_POOL_MAP.get(bid)
        if not pool:
            continue
        is_web = backend in WEB_BACKENDS or pool in pools.WEB_BRIDGE_META
        ok_cnt = 0
        tot_cnt = 0
        if include_counts:
            try:
                accts = _quick_pool_accounts_summary(root, bid, pool)
            except Exception:
                accts = []
            tot_cnt = len(accts)
            ok_cnt = sum(
                1 for a in accts
                if str(a.get("status") or "").lower() in ("", "ok", "ok_200", "active", "ready", "valid", "bound")
            )
        return {
            "id": bid,
            "name": bid,
            "display": str(bot.get("display") or bid),
            "backend": backend,
            "pool": pool,
            "is_web": is_web,
            "shared_workspace": True,
            "supported": True,
            "unit": str(bot.get("unit") or ""),
            "ok_count": ok_cnt,
            "total_count": tot_cnt,
        }
    raise KeyError(f"Unknown agent model: {bot_id}")


def list_solo_models(root: Path) -> list[dict[str, Any]]:
    import concurrent.futures as _cf
    doc = pools.load_json(root / "bots.json", [])
    items = doc if isinstance(doc, list) else (doc.get("bots") if isinstance(doc, dict) else [])
    seen: set[str] = set()
    entries: list[tuple[dict[str, Any], str, str, str]] = []
    unique_pools: dict[str, str] = {}
    for bot in items or []:
        if not isinstance(bot, dict):
            continue
        bid = str(bot.get("name") or bot.get("backend") or "").strip()
        backend = str(bot.get("backend") or bid).strip()
        pool = AGENT_BOT_POOL_MAP.get(backend) or AGENT_BOT_POOL_MAP.get(bid)
        if not pool or bid in seen:
            continue
        seen.add(bid)
        entries.append((bot, bid, backend, pool))
        unique_pools.setdefault(pool, bid)

    pool_cache: dict[str, list[dict[str, Any]]] = {}
    if unique_pools:
        def _fetch_one(pl_bid: tuple[str, str]) -> tuple[str, list[dict[str, Any]]]:
            pl, b0 = pl_bid
            try:
                return pl, _quick_pool_accounts_summary(root, b0, pl)
            except Exception:
                return pl, []
        with _cf.ThreadPoolExecutor(max_workers=min(8, max(1, len(unique_pools)))) as ex:
            for pl, rows in ex.map(_fetch_one, list(unique_pools.items())):
                pool_cache[pl] = rows

    out: list[dict[str, Any]] = []
    for bot, bid, backend, pool in entries:
        is_web = backend in WEB_BACKENDS or pool in pools.WEB_BRIDGE_META
        accts = pool_cache.get(pool) or []
        ok_cnt = sum(
            1 for a in accts
            if str(a.get("status") or "").lower() in ("", "ok", "ok_200", "active", "ready", "valid", "bound")
        )
        out.append({
            "id": bid,
            "name": bid,
            "display": str(bot.get("display") or bid),
            "backend": backend,
            "pool": pool,
            "is_web": is_web,
            "shared_workspace": True,
            "supported": True,
            "unit": str(bot.get("unit") or ""),
            "ok_count": ok_cnt,
            "total_count": len(accts),
        })
    return out


def _web_bridge_reserved_accounts(root: Path, pool: str) -> set[str]:
    """Resolve MCP_BRIDGE_RESERVED_ACCOUNTS configured for a Web MCP bridge service."""
    import tempfile as _tmpmod
    if pool not in pools.WEB_BRIDGE_META or str(root).startswith(_tmpmod.gettempdir()):
        return set()
    unit_name = str(pools.WEB_BRIDGE_META[pool].get("unit") or "").strip()
    sysd_dir = _real_home() / ".config" / "systemd" / "user"
    raw_val: str | None = None
    candidates: list[Path] = []
    if unit_name:
        candidates.append(sysd_dir / unit_name)
        drop_d = sysd_dir / f"{unit_name}.d"
        if drop_d.is_dir():
            candidates.extend(sorted(drop_d.glob("*.conf")))
    for p in candidates:
        if not p.is_file():
            continue
        try:
            for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
                st = line.strip()
                if "MCP_BRIDGE_RESERVED_ACCOUNTS=" in st and not st.startswith("#"):
                    raw_val = st.split("MCP_BRIDGE_RESERVED_ACCOUNTS=", 1)[1].strip().strip('"').strip("'")
        except Exception:
            pass
    if raw_val is None:
        defaults = {
            "chatgpt-web": "acct2,acct5",
            "gemini-web": "acct1,acct6,acct12",
        }
        raw_val = defaults.get(pool, "")
    return {x.strip() for x in raw_val.split(",") if x.strip()}


def _web_bridge_pool_map(root: Path, pool: str) -> dict[str, dict[str, Any]]:
    """Query live /pool_status for WEB_BRIDGE_META pools; falls back to static reserved map if bridge is restarting."""
    import tempfile as _tmpmod
    import urllib.request as _ureq
    if pool not in pools.WEB_BRIDGE_META or str(root).startswith(_tmpmod.gettempdir()):
        return {}
    port = int(pools.WEB_BRIDGE_META[pool]["port"])
    reserved_fallback = {
        an: {"account": an, "enabled": True, "available_for_mcp": False, "reason": "reserved_for_slack", "in_flight_count": 0}
        for an in _web_bridge_reserved_accounts(root, pool)
    }
    try:
        opener = _ureq.build_opener(_ureq.ProxyHandler({}))
        with opener.open(f"http://127.0.0.1:{port}/pool_status", timeout=3.0) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        rows = data.get("accounts") if isinstance(data, dict) else []
        if not isinstance(rows, list):
            return reserved_fallback
        inflight_by_acct: dict[str, int] = {}
        raw_inf = data.get("in_flight") if isinstance(data, dict) else {}
        if isinstance(raw_inf, dict):
            for _ch, inf_rec in raw_inf.items():
                if isinstance(inf_rec, dict):
                    ia = str(inf_rec.get("account") or "").strip()
                    if ia:
                        inflight_by_acct[ia] = inflight_by_acct.get(ia, 0) + max(1, int(inf_rec.get("concurrency") or 1))
        out_map: dict[str, dict[str, Any]] = dict(reserved_fallback)
        for r in rows:
            if not isinstance(r, dict):
                continue
            an = str(r.get("account") or "").strip()
            if not an:
                continue
            rc = dict(r)
            rc["in_flight_count"] = inflight_by_acct.get(an, 0)
            out_map[an] = rc
        return out_map
    except Exception:
        return reserved_fallback


_WB_PRO_ONLY_BASE_MODELS = frozenset({
    "gpt-6.3-astra", "gpt-6.2-astra", "gpt-6-astra", "gpt-6.2-sol", "gpt-6.1-sol", "gpt-6-sol",
    "gpt-6.1-terra", "gpt-6-luna", "gpt-5.6-sol", "gpt-5.6-terra", "gpt-5.6-luna",
    "grok-4.7", "gemini-3.8-flash", "gemini-4-hydrogen", "gemini-4-argon",
    "gemini-4-carbon", "gemini-4-neon", "gemini-helium",
    "kimi-k3.1-pro", "kimi-k3.1-pro-highspeed",
})
_WB_UNAVAILABLE_BASE_MODELS = frozenset({"quick-answer"})

_AGY_STRENGTH_TABLE: dict[str, int] = {
    "claude-opus-5-5-high": 985,
    "gemini-4-carbon-high": 970,
    "gemini-4-neon-xhigh": 962,
    "gemini-4-neon-high": 955,
    "gemini-helium-xhigh": 948,
    "gemini-helium-high": 942,
    "claude-sonnet-5-5-high": 928,
    "gemini-4-hydrogen-xhigh": 915,
    "gemini-4-hydrogen-high": 908,
    "gemini-pro-orchestrator-neon": 896,
    "gemini-4-argon-high": 892,
    "gemini-pro-orchestrator": 888,
    "claude-opus-4-6-thinking": 882,
    "claude-opus-5-5-medium": 872,
    "gemini-4-carbon-medium": 862,
    "gemini-4-neon-medium": 854,
    "gemini-helium-medium": 848,
    "claude-sonnet-4-6": 844,
    "claude-sonnet-5-5-medium": 838,
    "gemini-4-hydrogen-medium": 830,
    "gemini-3.8-flash-high": 792,
    "claude-opus-5-5-low": 765,
    "gemini-4-carbon-low": 756,
    "gemini-4-neon-low": 750,
    "gemini-helium-low": 744,
    "claude-sonnet-5-5-low": 736,
    "gemini-4-hydrogen-low": 728,
    "gpt-oss-120b-medium": 710,
}

_WB_STRENGTH_TABLE: dict[str, int] = {
    "gpt-6.3-astra": 978,
    "gpt-6.2-astra": 970,
    "gpt-6-astra": 964,
    "gemini-4-carbon": 960,
    "gpt-6.2-sol": 956,
    "gemini-4-neon": 952,
    "gemini-helium": 944,
    "grok-4.7": 940,
    "max-model": 935,
    "kimi-k3.1-pro": 925,
    "kimi-k3.1-pro-highspeed": 920,
    "kimi-k3": 912,
    "glm-5.4": 904,
    "qwen4-max": 896,
    "deepseek-v4.1-flash": 892,
    "glm-5.3": 876,
    "minimax-m4": 868,
    "step-5": 856,
    "hy4std": 846,
    "deepseek-v4.1-flash-sg": 840,
    "kimi-k3.2-flash": 834,
    "hy4.1-flash": 828,
    "auto": 818,
    "kimi-k3.2-flash-paid": 812,
    "glm-5.3-flash": 806,
    "minimax-m3.1-flash": 802,
    "hy4.1-flash-paid": 798,
    "hy4flash": 794,
    "hy4flash-free": 790,
    "deep-model": 770,
    "primary-model": 760,
    "balanced-model": 740,
    "fast-model": 720,
}


def _strip_wb_prefix(mid: str) -> str:
    s = str(mid or "").strip()
    for p in ("workbuddy_", "workbuddy/", "wb_", "wb/"):
        if s.startswith(p):
            return s[len(p):]
    return s


def _score_model_strength(pool: str, mid: str, *, verified: bool = False, free_plan: bool = False) -> int:
    m = str(mid or "").strip()
    low = m.lower()
    if pool == "antigravity":
        base = _AGY_STRENGTH_TABLE.get(low, 780)
        if verified:
            base += 55
        return min(1045, base)
    if pool == "gemini-web":
        if "carbon" in low:
            return 965
        if "neon" in low:
            return 915 if verified else 855
        if "hydrogen" in low or "helium" in low:
            return 815 if verified else 780
        if "auto" in low:
            return 740
        return 760
    if pool == "chatgpt":
        if "gpt-6" in low:
            return 955
        if "5.6-terra" in low:
            return 918
        if "reserve" in low:
            return 896
        if "5.6-luna" in low:
            return 878
        if "auto-review" in low:
            return 835
        return 820
    if pool == "workbuddy":
        clean = _strip_wb_prefix(low)
        if low.startswith("codex_"):
            return 922 if "gpt-6" in low else 885
        return _WB_STRENGTH_TABLE.get(clean, 780)
    if pool == "claude":
        if "opus" in low:
            return 965
        if "sonnet" in low:
            return 930
        if "deepseek" in low:
            return 885
        if "haiku" in low:
            return 820
        return 900 if verified else 850
    if pool == "cursor":
        if free_plan:
            if low == "auto":
                return 985
            if low == "composer-2.5":
                return 960
            if low == "composer-2.5-fast":
                return 945
            return 720
        score = 800
        if "opus-5-5" in low:
            score = 965
        elif "opus-5" in low:
            score = 955
        elif "gpt-5.6-sol" in low or "gpt-6" in low:
            score = 945
        elif "fable-5" in low or "sonnet-5-5" in low or "sonnet-5" in low:
            score = 932
        elif "gpt-5.3-codex" in low:
            score = 922
        elif "grok-4.7" in low:
            score = 910
        elif "composer-2.5" in low:
            score = 895
        elif low == "auto":
            score = 890
        if "xhigh" in low:
            score += 12
        elif "-high" in low:
            score += 8
        elif "-low" in low:
            score -= 18
        if "-fast" in low:
            score -= 3
        return min(995, score)
    if pool == "deepseek-web":
        return 925 if ("think" in low or "深度" in low) else 845
    return 860


def _google_email_tier_map(root: Path) -> dict[str, str]:
    """Cross-reference Gmail addresses with known Google One / AI Pro / Ultra subscription tiers."""
    out: dict[str, str] = {}
    agy_cfg = pools.load_json(root / "bots" / "antigravity" / "config.json", {})
    agy_caps = pools.load_json(root / "bots" / "antigravity" / "state" / "account-capabilities.json", {})
    cap_accts = agy_caps.get("accounts") if isinstance(agy_caps.get("accounts"), dict) else {}
    for a in (agy_cfg.get("accounts") or []):
        if not isinstance(a, dict):
            continue
        an = str(a.get("name") or "").strip()
        em = str(a.get("email") or "").strip().lower()
        cap = cap_accts.get(an) if isinstance(cap_accts.get(an), dict) else {}
        if not em:
            em = str(cap.get("email") or "").strip().lower()
        tier = str(cap.get("subscription_tier") or cap.get("tier") or "").strip().lower()
        if em and tier:
            out[em] = tier
    return out


def _is_google_paid_tier(tier_str: str) -> bool:
    low = str(tier_str or "").strip().lower()
    return any(k in low for k in ("ultra", "pro", "plus")) and "unauthenticated" not in low


def _format_google_tier_badge(tier_str: str) -> str:
    low = str(tier_str or "").strip().lower()
    if "ultra" in low:
        return "Google AI Ultra"
    if "pro" in low:
        return "Google AI Pro"
    if "plus" in low:
        return "Google One Plus"
    if "standard" in low or "free" in low:
        return "Free"
    return ""


def _curate_cursor_catalog(pool_catalog_models: list[dict[str, Any]], max_items: int = 48) -> list[dict[str, Any]]:
    if len(pool_catalog_models) <= max_items:
        return pool_catalog_models
    scored: list[tuple[int, int, dict[str, Any]]] = []
    for idx, rm in enumerate(pool_catalog_models):
        if not isinstance(rm, dict) or not rm.get("id"):
            continue
        mid = str(rm["id"])
        sc = _score_model_strength("cursor", mid, free_plan=bool(rm.get("free")))
        scored.append((sc, -idx, rm))
    scored.sort(reverse=True)
    return [x[2] for x in scored[:max_items]]


def _build_solo_account_models(
    root: Path,
    pool: str,
    row: dict[str, Any],
    *,
    agy_cap_accts: dict[str, Any],
    claude_cfg_accts: dict[str, Any],
    pool_catalog_models: list[dict[str, Any]],
    agy_mp: Any = None,
    google_tier_by_email: dict[str, str] | None = None,
) -> tuple[list[dict[str, Any]], str]:
    """Return (selectable_models_sorted_strongest_first, strongest_recommended_model) tailored to one account."""
    aname = str(row.get("name") or "").strip()
    model_cds = row.get("model_cooldowns") if isinstance(row.get("model_cooldowns"), dict) else {}
    plan_low = str(row.get("plan") or "").strip().lower()
    is_free_cursor = (pool == "cursor" and ("free" in plan_low or not plan_low))
    raw_items: list[dict[str, Any]] = []
    seen: set[str] = set()

    def _push(
        mid: str,
        display_name: str = "",
        *,
        family: str = "",
        quota_pct: float | None = None,
        quota_label: str = "",
        verified: bool = False,
        warning: str = "",
        free: bool = False,
    ) -> None:
        m_id = str(mid or "").strip()
        if not m_id or m_id in seen or m_id.endswith("-disabled"):
            return
        seen.add(m_id)
        cd_info = model_cds.get(m_id) if isinstance(model_cds.get(m_id), dict) else {}
        cd_sec = int(cd_info.get("cooldown_sec") or 0)
        usable_now = (not warning) and (cd_sec <= 0) and (quota_pct is None or quota_pct > 0)
        strength = _score_model_strength(pool, m_id, verified=bool(verified), free_plan=is_free_cursor)
        raw_items.append({
            "id": m_id,
            "name": display_name or m_id,
            "display_name": display_name or m_id,
            "family": family,
            "quota_pct": quota_pct,
            "quota_label": quota_label,
            "cooldown_sec": cd_sec,
            "verified": bool(verified),
            "warning": warning,
            "free": bool(free),
            "usable_now": usable_now,
            "strength_score": strength,
        })

    if pool == "antigravity":
        cap_row = agy_cap_accts.get(aname) if isinstance(agy_cap_accts.get(aname), dict) else {}
        lbl_map = dict(getattr(agy_mp, "CLI_MODEL_LABELS", {}) or {})
        if isinstance(cap_row.get("cli_model_labels"), dict):
            lbl_map.update(cap_row["cli_model_labels"])
        qs = cap_row.get("quota_summary") if isinstance(cap_row.get("quota_summary"), dict) else {}
        g5 = qs.get("gemini_5h")
        gw = qs.get("gemini_weekly")
        g_eff = qs.get("gemini_effective")
        c5 = qs.get("claude_5h")
        cw = qs.get("claude_weekly")
        c_eff = qs.get("claude_effective")
        verified_set = {str(x) for x in (cap_row.get("verified_working_models") or []) if isinstance(x, str) and x}
        tested_map = cap_row.get("tested_models") if isinstance(cap_row.get("tested_models"), dict) else {}

        raw_cli = cap_row.get("cli_models") if isinstance(cap_row.get("cli_models"), list) and cap_row.get("cli_models") else None
        raw_avail = cap_row.get("available_models") if isinstance(cap_row.get("available_models"), list) else []
        internal_only = getattr(agy_mp, "_CLOUDCODE_INTERNAL_ONLY", frozenset())
        filtered_avail = [m for m in raw_avail if isinstance(m, str) and m not in internal_only and not m.endswith("-disabled")]
        base_ids: list[str] = list(raw_cli or filtered_avail or raw_avail)

        ladder_ids: list[str] = []
        if agy_mp is not None and hasattr(agy_mp, "ladder_for"):
            try:
                cap_p = root / "bots" / "antigravity" / "state" / "account-capabilities.json"
                ladder_ids = list(agy_mp.ladder_for(aname, cap_path=str(cap_p) if cap_p.is_file() else None))
            except Exception:
                ladder_ids = []
        ordered_ids = [m for m in ladder_ids if (not raw_cli or m in raw_cli) and m not in internal_only]
        for m in base_ids:
            if isinstance(m, str) and m and m not in ordered_ids:
                ordered_ids.append(m)

        for mid in ordered_ids:
            is_3p = ("claude" in mid.lower()) or ("gpt" in mid.lower()) or ("oss" in mid.lower())
            fam = "claude" if is_3p else "gemini"
            q_pct = float(c_eff) if (is_3p and isinstance(c_eff, (int, float))) else (float(g_eff) if (not is_3p and isinstance(g_eff, (int, float))) else None)
            q_lbl = ""
            warn = ""
            if is_3p:
                if isinstance(cw, (int, float)) and cw <= 0:
                    q_lbl = "周额度 0%"
                    warn = "周额度已耗尽"
                elif isinstance(c5, (int, float)) and c5 <= 0:
                    q_lbl = "5h额度 0%"
                    warn = "5h额度已耗尽"
                elif isinstance(c5, (int, float)) or isinstance(cw, (int, float)):
                    c5_s = f"{round(float(c5))}%" if isinstance(c5, (int, float)) else "-"
                    cw_s = f"{round(float(cw))}%" if isinstance(cw, (int, float)) else "-"
                    q_lbl = f"5h {c5_s} / 周 {cw_s}"
            else:
                if isinstance(gw, (int, float)) and gw <= 0:
                    q_lbl = "周额度 0%"
                    warn = "周额度已耗尽"
                elif isinstance(g5, (int, float)) and g5 <= 0:
                    q_lbl = "5h额度 0%"
                    warn = "5h额度已耗尽"
                elif isinstance(g5, (int, float)) or isinstance(gw, (int, float)):
                    g5_s = f"{round(float(g5))}%" if isinstance(g5, (int, float)) else "-"
                    gw_s = f"{round(float(gw))}%" if isinstance(gw, (int, float)) else "-"
                    q_lbl = f"5h {g5_s} / 周 {gw_s}"
            t_rec = tested_map.get(mid) if isinstance(tested_map.get(mid), dict) else None
            if mid not in verified_set and t_rec and t_rec.get("ok") is False:
                err_l = str(t_rec.get("error") or "").lower()
                if "prohibited use policy" in err_l or "content safety filters" in err_l:
                    warn = f"{warn + ' · ' if warn else ''}PUP受限"
                elif "quota reached" in err_l or "resource_exhausted" in err_l:
                    warn = f"{warn + ' · ' if warn else ''}单模配额受限"
            _push(
                mid,
                lbl_map.get(mid, mid),
                family=fam,
                quota_pct=q_pct,
                quota_label=q_lbl,
                verified=(mid in verified_set),
                warning=warn,
                free=(not is_3p),
            )

    elif pool == "workbuddy":
        gw = row.get("gateway_stats") if isinstance(row.get("gateway_stats"), dict) else {}
        denied_map = gw.get("tier_denied_models_sec") if isinstance(gw.get("tier_denied_models_sec"), dict) else {}
        scope = str(row.get("wb_access_scope") or "")
        lbl_str = str(row.get("wb_access_label") or row.get("plan") or "").lower()
        cr = row.get("credits") if isinstance(row.get("credits"), dict) else {}
        rem_cr = cr.get("remaining")
        zero_cr = (scope == "free_0cr_only") or (isinstance(rem_cr, (int, float)) and float(rem_cr) <= 0) or int(gw.get("credits_exhausted_sec") or 0) > 0
        is_wb_paid_pro = ("正式pro" in lbl_str or scope == "pro_full") and "free/trial" not in lbl_str
        for rm in pool_catalog_models:
            if not isinstance(rm, dict) or not rm.get("id"):
                continue
            mid = str(rm["id"])
            base_wb = _strip_wb_prefix(mid.lower())
            acc_tier = str(rm.get("access_tier") or "").lower()
            req_pro = bool(rm.get("requires_pro")) or acc_tier == "pro_required" or (base_wb in _WB_PRO_ONLY_BASE_MODELS)
            is_unavail = acc_tier == "unavailable" or (base_wb in _WB_UNAVAILABLE_BASE_MODELS)
            zero_ok = bool(rm.get("usable_with_zero_credits")) or base_wb == "hy4flash-free"
            is_free = bool(rm.get("free"))
            warn = ""
            if is_unavail:
                warn = "上游异常(11102)"
            elif mid in denied_map or base_wb in denied_map:
                warn = "当前号等级受限"
            elif req_pro and not is_wb_paid_pro:
                warn = "需正式Pro订阅"
            elif zero_cr and not zero_ok:
                warn = "剩余积分为0受限"
            _push(mid, str(rm.get("name") or mid), quota_label=str(rm.get("access_label") or ""), warning=warn, free=is_free)
        for tid, tlbl in (
            ("deep-model", "deep-model (CLI 深度推理)"),
            ("primary-model", "primary-model (CLI 主力档位)"),
            ("balanced-model", "balanced-model (CLI 均衡档位)"),
            ("fast-model", "fast-model (CLI 极速档位)"),
        ):
            _push(tid, tlbl, quota_label="CLI原生档位", warning=("剩余积分为0受限" if (zero_cr and tid != "fast-model") else ""), free=(tid == "fast-model"))
        if not raw_items:
            _wb_gw_ok = (_real_home() / ".wb-gateway" / "config.json").is_file()
            _wb_def = ("workbuddy_hy4flash-free" if zero_cr else "workbuddy_max-model") if _wb_gw_ok else "primary-model"
            _push(_wb_def, _wb_def, quota_label="默认可用", free=True)

    elif pool == "claude":
        c_row = claude_cfg_accts.get(aname) or {}
        acct_m = str(c_row.get("model") or row.get("model") or "").strip()
        if acct_m:
            _push(acct_m, f"{acct_m} (账号绑定)", verified=True)
        for aid, albl in (("opus", "opus (Claude Opus 最强)"), ("sonnet", "sonnet (Claude Sonnet)"), ("haiku", "haiku (Claude Haiku)")):
            _push(aid, albl, quota_label="CLI别名")
        for rm in pool_catalog_models[:12]:
            if isinstance(rm, dict) and rm.get("id"):
                _push(str(rm["id"]), str(rm.get("name") or rm["id"]), quota_label=str(rm.get("access_label") or ""), free=bool(rm.get("free")))

    elif pool == "chatgpt":
        q = row.get("quota") if isinstance(row.get("quota"), dict) else {}
        q_rem = q.get("percent_remaining")
        q_lbl = f"余量 {round(float(q_rem))}%" if isinstance(q_rem, (int, float)) else "Codex 池可用"
        warn = "配额已耗尽" if (isinstance(q_rem, (int, float)) and float(q_rem) <= 0) else ""
        for rm in pool_catalog_models:
            if isinstance(rm, dict) and rm.get("id"):
                _push(str(rm["id"]), str(rm.get("name") or rm["id"]), quota_pct=float(q_rem) if isinstance(q_rem, (int, float)) else None, quota_label=q_lbl, warning=warn)
        if not raw_items:
            for def_m in ("gpt-6-luna", "gpt-5.6-terra", "gpt-reserve", "gpt-5.6-luna"):
                _push(def_m, def_m, quota_pct=float(q_rem) if isinstance(q_rem, (int, float)) else None, quota_label=q_lbl, warning=warn)

    elif pool == "cursor":
        _push("auto", "auto (Cursor 自动选最优模型)", quota_label="官方智能路由", free=True)
        for rm in pool_catalog_models:
            if isinstance(rm, dict) and rm.get("id"):
                _push(str(rm["id"]), str(rm.get("name") or rm["id"]), quota_label=str(rm.get("access_label") or ""), free=bool(rm.get("free")))

    elif pool == "gemini-web":
        em = str(row.get("email") or "").strip().lower()
        g_tier = str((google_tier_by_email or {}).get(em) or row.get("plan") or "").strip()
        is_paid = _is_google_paid_tier(g_tier) and not bool(row.get("low_tier_auto_only"))
        is_ultra = "ultra" in g_tier.lower() and not bool(row.get("low_tier_auto_only"))
        is_known_free = bool(row.get("low_tier_auto_only")) or (
            g_tier.lower() in ("free", "standard")
            or ("free" in g_tier.lower() and not is_paid)
        )
        models_src = pool_catalog_models or [
            {"id": "4 Carbon", "name": "4 Carbon", "requires_pro": True, "access_label": "需 Ultra", "free": False},
            {"id": "4 Neon", "name": "4 Neon", "requires_pro": False, "access_label": "深度分析 · Pro主力", "free": True},
            {"id": "4 Hydrogen", "name": "4 Hydrogen", "requires_pro": False, "access_label": "日常极速", "free": True},
        ]
        for rm in models_src:
            if not isinstance(rm, dict) or not rm.get("id"):
                continue
            mid = str(rm["id"])
            is_carbon = "carbon" in mid.lower()
            is_auto_m = mid.strip().lower() == "auto"
            need_pro = bool(rm.get("requires_pro")) or is_carbon
            if is_carbon and is_ultra:
                qlbl = "Ultra已解锁 · 最强"
                warn = ""
                ver_m = True
            elif is_carbon and not is_ultra:
                qlbl = "需 Google AI Ultra"
                warn = "需 Ultra 订阅解锁 (Pro号自动用 4 Neon)"
                ver_m = False
            elif not is_auto_m and is_known_free:
                qlbl = "需 Google AI Pro"
                warn = "免费号网页端锁Pro (开启容灾自动切Pro号)"
                ver_m = False
            elif need_pro and not is_paid:
                qlbl = "需 Plus/Pro"
                warn = "当前免费号锁Pro (建议用Pro号)"
                ver_m = False
            else:
                qlbl = "Pro主力 · 已解锁" if (is_paid and "neon" in mid.lower()) else "网页可用"
                warn = ""
                ver_m = bool(is_paid and ("neon" in mid.lower() or "hydrogen" in mid.lower() or "helium" in mid.lower()))
            _push(mid, str(rm.get("name") or mid), quota_label=qlbl, verified=ver_m, warning=warn, free=(not need_pro and not is_known_free))
        if is_known_free:
            _push("Auto", "Auto (免费号自动档)", quota_label="免费号默认解锁", verified=False, warning="", free=True)

    else:
        if pool == "deepseek-web":
            _push("DeepSeek-V3.2 Think (深度思考)", "DeepSeek-V3.2 Think (深度思考)", quota_label="网页深度思考", free=True)
            _push("DeepSeek-V3.2 Fast (极速非思考)", "DeepSeek-V3.2 Fast (极速非思考)", quota_label="网页极速模式", free=True)
        for rm in pool_catalog_models:
            if isinstance(rm, dict) and rm.get("id"):
                _push(str(rm["id"]), str(rm.get("name") or rm["id"]), quota_label=str(rm.get("access_label") or ""), free=bool(rm.get("free")))
        if not raw_items:
            if pool == "chatgpt-web":
                _push("ChatGPT Default (Free)", "ChatGPT Default (Free)", quota_label="网页免费", free=True)
            elif pool == "google-web":
                _push("Google AI Mode (Default)", "Google AI Mode (Default)", quota_label="网页默认", free=True)

    # Sort: usable_now first, then strength_score descending, preserving relative order on ties
    out = sorted(
        enumerate(raw_items),
        key=lambda pair: (1 if pair[1]["usable_now"] else 0, int(pair[1]["strength_score"]), -pair[0]),
        reverse=True,
    )
    sorted_models = [pair[1] for pair in out]
    rec_model = ""
    for item in sorted_models:
        if item["usable_now"]:
            rec_model = item["id"]
            item["is_strongest"] = True
            break
    if not rec_model and sorted_models:
        rec_model = sorted_models[0]["id"]
    return sorted_models, rec_model


def _evaluate_account_smart_score(
    pool: str,
    acct_row: dict[str, Any],
    *,
    web_live_map: dict[str, dict[str, Any]] | None = None,
) -> tuple[bool, float, str]:
    """Return (is_valid_for_chat, composite_smart_score, reason_summary)."""
    enabled = acct_row.get("enabled", True) is not False
    status = str(acct_row.get("status") or "").strip().lower()
    cd_sec = int(acct_row.get("cooldown_sec") or 0)
    usable_flag = bool(acct_row.get("usable", status in ("", "ok", "ok_200", "active", "ready", "valid", "bound")))
    if not enabled:
        return False, 0.0, "已禁用"
    if cd_sec > 0 and status not in ("ok", "ok_200", "active", "ready"):
        return False, 0.0, f"冷却中({cd_sec}s)"
    if not usable_flag or status not in ("", "ok", "ok_200", "active", "ready", "valid", "bound"):
        return False, 0.0, f"状态不可用({status or 'invalid'})"

    q = acct_row.get("quota") if isinstance(acct_row.get("quota"), dict) else {}
    if q.get("account_ineligible"):
        return False, 0.0, "账号资格受限"

    avail_models = acct_row.get("available_models") if isinstance(acct_row.get("available_models"), list) else []
    top_usable_m = next((m for m in avail_models if isinstance(m, dict) and m.get("usable_now")), None)
    if avail_models and top_usable_m is None:
        return False, 0.0, "无可用模型余量"

    top_m_strength = float((top_usable_m or {}).get("strength_score") or 820)
    cap_bonus = 0.0
    notes: list[str] = []

    if pool == "antigravity":
        grp_s = str(acct_row.get("custom_group") or acct_row.get("group") or "").strip()
        grp_l = grp_s.lower()
        if grp_l and ("dead" in grp_l or grp_s == "需要修复"):
            return False, 0.0, f"分组已排除({grp_s})"
        aq = q.get("agy_quota") if isinstance(q.get("agy_quota"), dict) else {}
        err_c = str(aq.get("error_code") or "").strip()
        if err_c in ("TOS_VIOLATION", "VALIDATION_REQUIRED", "UNSUPPORTED_LOCATION", "INVALID_GRANT", "SUBSCRIPTION_REQUIRED"):
            return False, 0.0, f"配额异常({err_c})"
        s = aq.get("summary") if isinstance(aq.get("summary"), dict) else {}
        g_eff = s.get("gemini_effective")
        c_eff = s.get("claude_effective")
        g_val = float(g_eff) if isinstance(g_eff, (int, float)) else None
        c_val = float(c_eff) if isinstance(c_eff, (int, float)) else None
        if g_val is not None and c_val is not None and max(g_val, c_val) <= 2.0:
            return False, 0.0, "双组配额耗尽"
        if g_val is not None and c_val is None and g_val <= 2.0:
            return False, 0.0, "Gemini配额耗尽"
        best_eff = max([v for v in (g_val, c_val) if v is not None] or [80.0])
        tier_l = str(aq.get("tier") or acct_row.get("plan") or "").lower()
        tier_b = 18.0 if "ultra" in tier_l else (12.0 if "pro" in tier_l else 4.0)
        has_any_ver = any(isinstance(m, dict) and m.get("usable_now") and m.get("verified") for m in avail_models)
        ver_b = 45.0 if (top_usable_m and top_usable_m.get("verified")) else (20.0 if has_any_ver else (-18.0 if avail_models else 0.0))
        fresh_b = 0.0
        try:
            _ap_sc = _load_bot_module(Path(__file__).resolve().parent.parent, "antigravity", "pool")
            if callable(getattr(_ap_sc, "local_ticket_remaining_sec", None)):
                rem_loc = float(_ap_sc.local_ticket_remaining_sec(str(acct_row.get("name") or "")) or 0.0)
                if rem_loc >= 600.0:
                    fresh_b = 35.0
                    notes.append("本地凭据热就绪")
        except Exception:
            pass
        cap_bonus = best_eff * 0.45 + tier_b + ver_b + fresh_b
        notes.append(f"有效余量 {round(best_eff)}%")
    elif pool == "workbuddy":
        gw = acct_row.get("gateway_stats") if isinstance(acct_row.get("gateway_stats"), dict) else {}
        cr = acct_row.get("credits") if isinstance(acct_row.get("credits"), dict) else {}
        rem = cr.get("remaining")
        rem_f = float(rem) if isinstance(rem, (int, float)) else 0.0
        if gw and gw.get("available") is False:
            return False, 0.0, "网关标记不可用"
        ok_24 = int(gw.get("ok_24h") or 0)
        err_24 = int(gw.get("err_24h") or 0)
        if rem_f <= 0 and int(gw.get("credits_exhausted_sec") or 0) > 0 and (top_usable_m or {}).get("id") != "workbuddy_hy4flash-free":
            return False, 0.0, "积分已耗尽"
        cap_bonus = min(60.0, rem_f * 0.15) + min(20.0, ok_24 * 0.8) - min(30.0, err_24 * 5.0)
        notes.append(f"剩余积分 {round(rem_f, 1)}" if isinstance(rem, (int, float)) else "网关就绪")
    elif pool == "chatgpt":
        rem_pct = q.get("percent_remaining")
        if isinstance(rem_pct, (int, float)):
            if float(rem_pct) <= 2.0:
                return False, 0.0, "Codex配额耗尽"
            cap_bonus = float(rem_pct) * 0.6
            notes.append(f"Codex余量 {round(float(rem_pct))}%")
        else:
            cap_bonus = 35.0
    elif pool in pools.WEB_BRIDGE_META:
        an = str(acct_row.get("name") or "")
        live = (web_live_map or {}).get(an) if isinstance(web_live_map, dict) else None
        if isinstance(live, dict):
            if live.get("enabled") is False or not live.get("available_for_mcp", True):
                return False, 0.0, f"桥接不可用({live.get('reason') or live.get('pool_state') or 'unavailable'})"
            inf_cnt = int(live.get("in_flight_count") or 0)
            if inf_cnt > 0:
                cap_bonus -= 45.0 * inf_cnt
                notes.append(f"执行占用中({inf_cnt})")
            elif live.get("warm_in_mcp"):
                cap_bonus += 35.0
                notes.append("热浏览器就绪")
            if live.get("low_tier_auto_only"):
                cap_bonus -= 40.0
                notes.append("仅免费Auto")
            if live.get("externally_locked"):
                cap_bonus -= 20.0
        plan_s = str(acct_row.get("plan") or "")
        if _is_google_paid_tier(plan_s) and not bool((live or {}).get("low_tier_auto_only")):
            cap_bonus += 65.0
            notes.append(plan_s)
        turns_24 = int(acct_row.get("turns_24h") or q.get("turns_24h") or 0)
        if turns_24 > 0:
            cap_bonus += min(16.0, turns_24 * 3.0)
        if acct_row.get("name", "").startswith("acct"):
            cap_bonus += 6.0
        q_hits = int(q.get("quota_hits_24h") or 0)
        cap_bonus -= min(25.0, q_hits * 8.0)
    else:
        rem_pct = q.get("percent_remaining")
        if isinstance(rem_pct, (int, float)):
            cap_bonus = float(rem_pct) * 0.5

    if top_usable_m:
        notes.insert(0, f"最强模型 {top_usable_m.get('display_name') or top_usable_m.get('id')}")
    total_score = round(top_m_strength + cap_bonus, 2)
    return True, total_score, " · ".join(notes) if notes else "状态健康"


def list_solo_accounts(root: Path, bot: str, *, compact: bool = False) -> list[dict[str, Any]]:
    if not bot or not pools.ACCT_NAME_RE.match(bot):
        raise ValueError("Invalid bot")
    model = _model_entry(root, bot, include_counts=False)
    pool = model["pool"]
    cat_doc = pools.get_cached_pool_models(root, pool)
    pool_catalog_models = list(cat_doc.get("models") or []) if isinstance(cat_doc, dict) else []
    if pool == "cursor" and compact:
        pool_catalog_models = _curate_cursor_catalog(pool_catalog_models, max_items=48)
    agy_cap_accts: dict[str, Any] = {}
    agy_mp: Any = None
    if pool == "antigravity":
        agy_caps = pools.load_json(root / "bots" / "antigravity" / "state" / "account-capabilities.json", {})
        agy_cap_accts = agy_caps.get("accounts") if isinstance(agy_caps.get("accounts"), dict) else {}
        try:
            agy_mp = _load_bot_module(root, "antigravity", "model_policy")
        except Exception:
            agy_mp = None
    google_tier_by_email: dict[str, str] = {}
    if pool in ("gemini-web", "google-web"):
        google_tier_by_email = _google_email_tier_map(root)
    web_live_map = _web_bridge_pool_map(root, pool) if pool in pools.WEB_BRIDGE_META else {}
    claude_cfg_accts: dict[str, Any] = {}
    if pool == "claude":
        c_cfg = pools.load_json(root / "bots" / "claude" / "config.json", {})
        claude_cfg_accts = {
            str(a.get("name") or ""): a
            for a in (c_cfg.get("accounts") or [])
            if isinstance(a, dict) and a.get("name")
        }

    def _compact_credits(cr: Any) -> Any:
        if not isinstance(cr, dict):
            return cr
        drop_keys = ("packages", "history_7d", "checkin_dates", "week_checkin_days")
        return {k: v for k, v in cr.items() if k not in drop_keys}

    def _compact_gw_stats(gs: Any) -> Any:
        if not isinstance(gs, dict):
            return gs
        return {k: v for k, v in gs.items() if k != "daily_7d"}

    def _compact_quota(q_obj: Any) -> dict[str, Any]:
        if not isinstance(q_obj, dict):
            return {}
        if not compact:
            return q_obj
        out_q = {k: v for k, v in q_obj.items() if k not in ("available_models",)}
        if isinstance(out_q.get("agy_quota"), dict):
            aq = dict(out_q["agy_quota"])
            aq.pop("model_details", None)
            aq.pop("history", None)
            out_q["agy_quota"] = aq
        return out_q

    if pool == "cursor":
        detail = pools.read_pool_detail(root, "cursor", probe=False, include_bindings=False, include_seal=False, lite=True, apps_snap={})
        raw_accts = [r for r in (detail.get("accounts") or []) if r.get("name")]
        has_any_usable = any(bool(r.get("usable", True)) and str(r.get("status") or "").lower() in ("", "ok", "active") for r in raw_accts)
        rows = []
        for row in raw_accts:
            avail_m, rec_m = _build_solo_account_models(
                root, "cursor", row,
                agy_cap_accts=agy_cap_accts, claude_cfg_accts=claude_cfg_accts,
                pool_catalog_models=pool_catalog_models, agy_mp=agy_mp,
                google_tier_by_email=google_tier_by_email,
            )
            item = {
                "name": row.get("name"),
                "email": row.get("email"),
                "group": row.get("custom_group") or row.get("group") or "",
            "custom_group": row.get("custom_group") or "",
                "status": row.get("status"),
                "detail": row.get("detail"),
                "full_detail": row.get("full_detail") or row.get("detail") or "",
                "plan": row.get("plan") or "",
                "usable": bool(row.get("usable", True)),
                "enabled": row.get("enabled", True) is not False,
                "cooldown_sec": int(row.get("cooldown_sec") or 0),
                "quota": _compact_quota(row.get("quota") or {"manual": False}),
                "available_models": avail_m,
                "available_models_count": len(avail_m),
                "recommended_model": rec_m,
                "strongest_model": rec_m,
            }
            v_ok, v_score, v_why = _evaluate_account_smart_score("cursor", item)
            item["is_valid_for_chat"] = v_ok
            item["smart_score"] = v_score
            item["smart_reason"] = v_why
            if compact and has_any_usable and not v_ok:
                item["available_models"] = avail_m[:6]
            rows.append(item)
        if rows:
            return rows
        auth_p = _real_home() / ".config" / "cursor" / "auth.json"
        email = "-"
        if auth_p.is_file():
            data = pools.load_json(auth_p, {})
            email = str(data.get("email") or data.get("cachedEmail") or "cursor-local")
        fallback_row: dict[str, Any] = {
            "name": "local-default",
            "email": email,
            "group": "local",
            "status": "ok",
            "usable": True,
            "enabled": True,
            "detail": "Cursor native ACP / agent CLI",
            "quota": {"manual": False},
        }
        avail_m, rec_m = _build_solo_account_models(
            root, "cursor", fallback_row,
            agy_cap_accts=agy_cap_accts, claude_cfg_accts=claude_cfg_accts,
            pool_catalog_models=pool_catalog_models, agy_mp=agy_mp,
        )
        fallback_row["available_models"] = avail_m
        fallback_row["available_models_count"] = len(avail_m)
        fallback_row["recommended_model"] = rec_m
        fallback_row["strongest_model"] = rec_m
        fallback_row["is_valid_for_chat"] = True
        fallback_row["smart_score"] = 900.0
        fallback_row["smart_reason"] = "本机默认 Cursor CLI"
        return [fallback_row]

    detail = pools.read_pool_detail(root, pool, probe=False, include_bindings=False, include_seal=False, lite=True, apps_snap={})
    raw_accts = list(detail.get("accounts", []))
    has_any_usable = any(bool(r.get("usable", False)) for r in raw_accts)
    rows = []
    for row in raw_accts:
        em_low = str(row.get("email") or "").strip().lower()
        row_plan = str(row.get("plan") or "")
        if not row_plan and em_low and em_low in google_tier_by_email:
            row_plan = _format_google_tier_badge(google_tier_by_email[em_low])
        live_rec = web_live_map.get(str(row.get("name") or "")) if isinstance(web_live_map, dict) else None
        low_tier_auto = bool(isinstance(live_rec, dict) and live_rec.get("low_tier_auto_only"))
        row_with_plan = dict(row)
        if row_plan != str(row.get("plan") or ""):
            row_with_plan["plan"] = row_plan
        if low_tier_auto:
            row_with_plan["low_tier_auto_only"] = True
        avail_m, rec_m = _build_solo_account_models(
            root, pool, row_with_plan,
            agy_cap_accts=agy_cap_accts, claude_cfg_accts=claude_cfg_accts,
            pool_catalog_models=pool_catalog_models, agy_mp=agy_mp,
            google_tier_by_email=google_tier_by_email,
        )
        item = {
            "name": row.get("name"),
            "email": row.get("email"),
            "group": row.get("group"),
            "status": row.get("status"),
            "detail": row.get("detail"),
            "full_detail": row.get("full_detail") or row.get("detail") or "",
            "last_ok": row.get("last_ok", 0),
            "cooldown_sec": row.get("cooldown_sec", 0),
            "enabled": row.get("enabled", True) is not False,
            "usable": bool(row.get("usable", False)),
            "plan": row_plan,
            "model": row.get("model") or "",
            "turns_24h": row.get("turns_24h", 0),
            "model_cooldowns": row.get("model_cooldowns") or {},
            "credits": _compact_credits(row.get("credits")),
            "gateway_stats": _compact_gw_stats(row.get("gateway_stats")),
            "wb_access_label": row.get("wb_access_label") or "",
            "wb_access_scope": row.get("wb_access_scope") or "",
            "wb_access_hint": row.get("wb_access_hint") or "" if not compact else "",
            "quota": _compact_quota(row.get("quota") or {}),
            "available_models": avail_m,
            "available_models_count": len(avail_m) or int(row.get("available_models_count") or 0),
            "recommended_model": rec_m,
            "strongest_model": rec_m,
        }
        if isinstance(live_rec, dict) and (live_rec.get("enabled") is False or not live_rec.get("available_for_mcp", True)):
            item["usable"] = False
            b_reason = str(live_rec.get("reason") or live_rec.get("pool_state") or "unavailable").strip()
            if b_reason == "reserved_for_slack":
                item["status"] = "reserved"
                item["detail"] = "Slack 专属保留账号（网页桥接已隔离）"
            elif b_reason.startswith("bridge_cooldown:"):
                item["status"] = "cooldown"
                item["detail"] = f"桥接冷却中 ({b_reason.split(':', 1)[1]})"
            elif str(item.get("status") or "").lower() in ("", "ok", "active"):
                item["status"] = str(live_rec.get("pool_state") or "unavailable")
                item["detail"] = f"桥接不可用 ({b_reason})"
        v_ok, v_score, v_why = _evaluate_account_smart_score(pool, item, web_live_map=web_live_map)
        item["is_valid_for_chat"] = v_ok
        item["smart_score"] = v_score
        item["smart_reason"] = v_why
        if compact and has_any_usable and not v_ok and len(avail_m) > 8:
            item["available_models"] = avail_m[:6]
        rows.append(item)
    if not rows:
        def_row: dict[str, Any] = {"name": "default", "email": "-", "group": "local", "status": "ok", "usable": True, "enabled": True, "detail": "default profile", "quota": {}}
        avail_m, rec_m = _build_solo_account_models(
            root, pool, def_row,
            agy_cap_accts=agy_cap_accts, claude_cfg_accts=claude_cfg_accts,
            pool_catalog_models=pool_catalog_models, agy_mp=agy_mp,
        )
        def_row["available_models"] = avail_m
        def_row["available_models_count"] = len(avail_m)
        def_row["recommended_model"] = rec_m
        def_row["strongest_model"] = rec_m
        def_row["is_valid_for_chat"] = True
        def_row["smart_score"] = 850.0
        def_row["smart_reason"] = "默认配置"
        rows.append(def_row)
    return rows


_BOT_CAPABILITY_RANK: dict[str, int] = {
    "antigravity": 100,
    "chatgpt": 94,
    "geminiweb": 92,
    "workbuddy": 88,
    "chatgpt-codex-new": 86,
    "chatgptweb": 82,
    "googleweb": 78,
    "cursor": 75,
    "claude": 90,
    "deepseekweb": 80,
}


_PREWARM_STAMP: dict[tuple[str, str], float] = {}
_PREWARM_MU = threading.Lock()


def _post_warm_json(port: int, acct: str) -> None:
    import urllib.request as _ureq

    req = _ureq.Request(
        f"http://127.0.0.1:{port}/warm",
        data=json.dumps({"account": acct}, ensure_ascii=False).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    opener = _ureq.build_opener(_ureq.ProxyHandler({}))
    with opener.open(req, timeout=2.0) as resp:
        resp.read(256)


def _maybe_prewarm_web_account(pool: str, acct: str, acct_list: list[dict[str, Any]]) -> None:
    """Fire-and-forget warm-up of top selected Web browser account while user types."""
    if not acct or pool not in pools.WEB_BRIDGE_META or os.environ.get("PYTEST_CURRENT_TEST"):
        return
    row = next((a for a in acct_list if isinstance(a, dict) and a.get("name") == acct), None)
    if not isinstance(row, dict):
        return
    if "热浏览器就绪" in str(row.get("smart_reason") or ""):
        return
    now = time.monotonic()
    key = (pool, acct)
    with _PREWARM_MU:
        if now - float(_PREWARM_STAMP.get(key) or 0.0) < 20.0:
            return
        _PREWARM_STAMP[key] = now
    port = int(pools.WEB_BRIDGE_META[pool]["port"])

    def _fire() -> None:
        try:
            _post_warm_json(port, acct)
        except Exception:
            pass

    threading.Thread(target=_fire, daemon=True, name=f"prewarm-{pool}-{acct}").start()


def smart_pick_solo_target(
    root: Path,
    bot: str,
    *,
    accounts: list[dict[str, Any]] | None = None,
    exclude_accounts: list[str] | None = None,
    include_fallbacks: bool = True,
) -> dict[str, Any]:
    """Select the healthiest valid account and explicitly tick its strongest usable model."""
    model_meta = _model_entry(root, bot, include_counts=False)
    pool = model_meta["pool"]
    acct_list = accounts if accounts is not None else list_solo_accounts(root, bot, compact=True)
    excl = {str(x).strip() for x in (exclude_accounts or []) if str(x).strip()}

    candidates: list[dict[str, Any]] = []
    for idx, a in enumerate(acct_list):
        an = str(a.get("name") or "").strip()
        if not an or an in excl:
            continue
        if not a.get("is_valid_for_chat"):
            continue
        avail = a.get("available_models") if isinstance(a.get("available_models"), list) else []
        best_m = next((m for m in avail if isinstance(m, dict) and m.get("usable_now")), None)
        if best_m is None and avail and isinstance(avail[0], dict):
            best_m = avail[0]
        m_id = str((best_m or {}).get("id") or a.get("strongest_model") or a.get("recommended_model") or "")
        m_disp = str((best_m or {}).get("display_name") or m_id)
        m_strength = int((best_m or {}).get("strength_score") or 820)
        sc = float(a.get("smart_score") or m_strength)
        candidates.append({
            "account": an,
            "email": str(a.get("email") or ""),
            "tier": str(a.get("plan") or (a.get("quota") or {}).get("tier") or a.get("wb_access_label") or ""),
            "model": m_id,
            "model_display": m_disp,
            "model_verified": bool((best_m or {}).get("verified")),
            "strength_score": m_strength,
            "score": sc,
            "reason": str(a.get("smart_reason") or "有效可用"),
            "_ord": -idx,
        })

    candidates.sort(key=lambda c: (c["score"], c["strength_score"], 1 if c["model_verified"] else 0, c["_ord"]), reverse=True)
    for c in candidates:
        c.pop("_ord", None)

    best = candidates[0] if candidates else None
    if best and not excl:
        _maybe_prewarm_web_account(pool, best["account"], acct_list)
    fallback_bots: list[dict[str, Any]] = []
    if best is None and include_fallbacks:
        try:
            all_bots = list_solo_models(root)
            viable = [b for b in all_bots if int(b.get("ok_count") or 0) > 0 and b.get("id") != model_meta["id"]]
            viable.sort(key=lambda b: (_BOT_CAPABILITY_RANK.get(str(b.get("id") or ""), 50), int(b.get("ok_count") or 0)), reverse=True)
            fallback_bots = [
                {
                    "id": b["id"],
                    "display": b["display"],
                    "pool": b["pool"],
                    "ok_count": b["ok_count"],
                    "total_count": b["total_count"],
                }
                for b in viable[:4]
            ]
        except Exception:
            fallback_bots = []

    return {
        "ok": best is not None,
        "bot": model_meta["id"],
        "pool": pool,
        "valid_account_count": len(candidates),
        "total_account_count": len(acct_list),
        "account": best["account"] if best else "",
        "email": best["email"] if best else "",
        "tier": best["tier"] if best else "",
        "model": best["model"] if best else "",
        "model_display": best["model_display"] if best else "",
        "strength_score": best["strength_score"] if best else 0,
        "score": best["score"] if best else 0.0,
        "reason": best["reason"] if best else f"当前 {model_meta['display']} 暂无可用有效账号 (0/{len(acct_list)})",
        "candidates": candidates[:12],
        "fallback_bots": fallback_bots,
    }


def _decode_claude_proj_name(dirname: str) -> str:
    if dirname.startswith("-"):
        return "/" + dirname[1:].replace("-", "/")
    return dirname


def _extract_any_text(val: Any) -> str:
    if isinstance(val, str):
        return val
    if isinstance(val, dict):
        if "content" in val:
            return _extract_any_text(val["content"])
        if "text" in val:
            return str(val.get("text") or "")
    if isinstance(val, list):
        parts: list[str] = []
        for item in val:
            t = _extract_any_text(item)
            if t:
                parts.append(t)
        return "\n".join(parts)
    return ""


def _first_jsonl_preview(path: Path, max_bytes: int = 32768) -> str:
    try:
        chunk = path.read_text(encoding="utf-8", errors="replace")[:max_bytes]
    except OSError:
        return ""
    for ln in chunk.splitlines():
        ln = ln.strip()
        if not ln.startswith("{"):
            continue
        try:
            obj = json.loads(ln)
        except json.JSONDecodeError:
            continue
        if obj.get("type") in ("user", "message") and obj.get("role", "user") == "user":
            txt = _extract_any_text(obj.get("message") or obj.get("content") or obj.get("text"))
            if txt:
                return " ".join(txt.split())[:80]
    return ""


def _read_jsonl_messages(path: Path, limit: int = 120) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    out: list[dict[str, Any]] = []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    for raw in lines[-600:]:
        raw = raw.strip()
        if not raw.startswith("{"):
            continue
        try:
            obj = json.loads(raw)
        except json.JSONDecodeError:
            continue
        typ = str(obj.get("type") or "")
        role = ""
        text = ""
        if typ == "user" or (typ == "message" and obj.get("role") == "user"):
            role = "human"
            text = _extract_any_text(obj.get("message") or obj.get("content") or obj.get("text"))
        elif typ in ("assistant", "agent_message") or (typ == "message" and obj.get("role") == "assistant"):
            role = "bot"
            text = _extract_any_text(obj.get("message") or obj.get("content") or obj.get("text"))
        elif typ == "item.completed":
            item = obj.get("item") if isinstance(obj.get("item"), dict) else {}
            if item.get("type") == "agent_message":
                role = "bot"
                text = str(item.get("text") or "")
        elif typ == "event_msg":
            payload = obj.get("payload") if isinstance(obj.get("payload"), dict) else {}
            if payload.get("type") == "user_message":
                role = "human"
                text = str(payload.get("message") or "")
            elif payload.get("type") == "agent_message":
                role = "bot"
                text = str(payload.get("message") or "")
        if role and text.strip():
            out.append({"role": role, "text": text.strip(), "ts": obj.get("timestamp") or path.stat().st_mtime})
    return out[-limit:]


def _scan_antigravity_tree(root: Path, _account: str) -> list[dict[str, Any]]:
    projects_map: dict[str, dict[str, Any]] = {}
    projects_map["solo-default"] = {
        "project_id": "solo-default",
        "name": "ai-group-chat (默认工程)",
        "path": str(root),
        "sessions": [],
        "source": "solo",
    }
    slots_doc = pools.load_json(root / "bots" / "antigravity" / "state" / "app" / "project-sessions.json", {})
    app_projs: list[tuple[float, str, dict[str, Any]]] = []
    for pname, prec in (slots_doc.get("projects") or {}).items():
        if not isinstance(prec, dict):
            continue
        pdir = str(root / "bots" / "antigravity" / "project-roots" / pname)
        sess = []
        max_lu = 0.0
        for skey, srec in (prec.get("slots") or {}).items():
            if not isinstance(srec, dict):
                continue
            cid = str(srec.get("conversation_id") or "")
            lu = float(srec.get("last_used") or 0)
            if lu > max_lu:
                max_lu = lu
            sess.append({
                "session_id": skey,
                "conversation_id": cid,
                "title": f"{skey} · {cid[:8] if cid else srec.get('lane', 'main')}",
                "updated_at": lu,
                "source": "app_runtime",
            })
        app_projs.append((max_lu, pname, {"project_id": pname, "name": pname, "path": pdir, "sessions": sess, "source": "bot_app"}))
    app_projs.sort(key=lambda x: x[0], reverse=True)
    for _lu, pname, pobj in app_projs[:60]:
        projects_map[pname] = pobj

    brain_dir = _real_home() / ".gemini" / "antigravity" / "brain"
    if brain_dir.is_dir():
        native_sessions = []
        for item in sorted(brain_dir.iterdir(), key=lambda p: p.stat().st_mtime if p.exists() else 0, reverse=True)[:40]:
            if not item.is_dir() or item.name.startswith("."):
                continue
            title = item.name[:12]
            task_md = item / "task.md"
            if task_md.is_file():
                for ln in task_md.read_text(encoding="utf-8", errors="replace").splitlines()[:6]:
                    ln = ln.strip("# ").strip()
                    if ln:
                        title = f"{item.name[:8]} · {ln[:40]}"
                        break
            native_sessions.append({
                "session_id": item.name,
                "conversation_id": item.name,
                "title": title,
                "updated_at": item.stat().st_mtime,
                "source": "native_brain",
            })
        if native_sessions:
            projects_map["native-antigravity"] = {
                "project_id": "native-antigravity",
                "name": "~/.gemini/antigravity (本机原生对话)",
                "path": str(brain_dir),
                "sessions": native_sessions,
                "source": "native",
            }
    if "solo-default" not in projects_map:
        projects_map["solo-default"] = {
            "project_id": "solo-default",
            "name": "ai-group-chat (默认工程)",
            "path": str(root / "workspace"),
            "sessions": [],
            "source": "solo",
        }
    return list(projects_map.values())


def _scan_codex_tree(root: Path, _account: str) -> list[dict[str, Any]]:
    projects_map: dict[str, dict[str, Any]] = {}
    seen_sids: set[str] = set()
    for state_db in (
        root / "bots" / "chatgpt-codex" / "app-data" / "state_5.sqlite",
        _real_home() / ".codex" / "state_5.sqlite",
    ):
        if not state_db.is_file():
            continue
        con = None
        try:
            con = sqlite3.connect(f"file:{state_db}?mode=ro", uri=True, timeout=5)
            con.row_factory = sqlite3.Row
            rows = con.execute(
                """
                SELECT id, cwd, title, rollout_path, updated_at
                FROM threads
                WHERE archived = 0
                ORDER BY updated_at DESC
                LIMIT 120
                """
            ).fetchall()
            for r in rows:
                sid = str(r["id"])
                if sid in seen_sids:
                    continue
                seen_sids.add(sid)
                cwd = str(r["cwd"] or "codex-workspace")
                p = projects_map.setdefault(cwd, {
                    "project_id": cwd,
                    "name": Path(cwd).name + f" ({cwd})" if cwd.startswith("/") else cwd,
                    "path": cwd,
                    "sessions": [],
                    "source": "codex_sqlite",
                })
                p["sessions"].append({
                    "session_id": sid,
                    "conversation_id": sid,
                    "title": str(r["title"] or sid)[:64].replace("\n", " "),
                    "rollout_path": str(r["rollout_path"] or ""),
                    "updated_at": float(r["updated_at"] or 0),
                    "source": "codex_sqlite",
                })
        except sqlite3.Error:
            pass
        finally:
            if con is not None:
                con.close()
    if not projects_map:
        projects_map["solo-default"] = {
            "project_id": "solo-default",
            "name": "ai-group-chat (Codex)",
            "path": str(root),
            "sessions": [],
            "source": "solo",
        }
    return list(projects_map.values())


def _scan_cursor_tree(root: Path, _account: str) -> list[dict[str, Any]]:
    projects_map: dict[str, dict[str, Any]] = {}
    pr_dir = root / "bots" / "cursor" / "project-roots"
    tmap = pools.load_json(root / "state" / "cursor" / ".openab" / "thread_map.json", {})
    if pr_dir.is_dir():
        for item in sorted(pr_dir.iterdir(), key=lambda p: p.stat().st_mtime if p.exists() else 0, reverse=True)[:40]:
            if not item.is_dir():
                continue
            sid = str(tmap.get(item.name) or item.name)
            projects_map[item.name] = {
                "project_id": item.name,
                "name": item.name,
                "path": str(item),
                "sessions": [{
                    "session_id": sid,
                    "conversation_id": sid if sid != item.name else "",
                    "title": f"{item.name} ({sid[:8]})",
                    "updated_at": item.stat().st_mtime,
                    "source": "cursor_project",
                }],
                "source": "cursor_project",
            }
    if "solo-default" not in projects_map:
        projects_map["solo-default"] = {
            "project_id": "solo-default",
            "name": "ai-group-chat (Cursor)",
            "path": str(root),
            "sessions": [],
            "source": "solo",
        }
    return list(projects_map.values())


def _scan_claude_tree(root: Path, _account: str) -> list[dict[str, Any]]:
    projects_map: dict[str, dict[str, Any]] = {}
    cproj = _real_home() / ".claude" / "projects"
    if cproj.is_dir():
        for pdir in sorted(cproj.iterdir(), key=lambda p: p.stat().st_mtime if p.exists() else 0, reverse=True)[:30]:
            if not pdir.is_dir():
                continue
            sessions = []
            for jf in sorted(pdir.glob("*.jsonl"), key=lambda f: f.stat().st_mtime, reverse=True)[:25]:
                prev = _first_jsonl_preview(jf) or jf.stem[:12]
                sessions.append({
                    "session_id": jf.stem,
                    "conversation_id": jf.stem,
                    "title": prev,
                    "file_path": str(jf),
                    "updated_at": jf.stat().st_mtime,
                    "source": "claude_jsonl",
                })
            if sessions:
                decoded = _decode_claude_proj_name(pdir.name)
                projects_map[pdir.name] = {
                    "project_id": pdir.name,
                    "name": decoded,
                    "path": decoded if Path(decoded).exists() else str(pdir),
                    "sessions": sessions,
                    "source": "claude_jsonl",
                }
    if not projects_map:
        projects_map["solo-default"] = {
            "project_id": "solo-default",
            "name": "ai-group-chat (Claude)",
            "path": str(root),
            "sessions": [],
            "source": "solo",
        }
    return list(projects_map.values())


def _scan_workbuddy_tree(root: Path, _account: str) -> list[dict[str, Any]]:
    """WorkBuddy uses shared_workspace.json: ALL accounts share ~/.codebuddy/{projects,sessions}."""
    projects_map: dict[str, dict[str, Any]] = {}
    cb_dir = _real_home() / ".codebuddy" / "projects"
    if cb_dir.is_dir():
        for pdir in sorted(cb_dir.iterdir(), key=lambda p: p.stat().st_mtime if p.exists() else 0, reverse=True)[:30]:
            if not pdir.is_dir():
                continue
            sessions = []
            for jf in sorted(pdir.rglob("*.jsonl"), key=lambda f: f.stat().st_mtime, reverse=True)[:25]:
                prev = _first_jsonl_preview(jf) or jf.stem[:12]
                sessions.append({
                    "session_id": jf.stem,
                    "conversation_id": jf.stem,
                    "title": prev,
                    "file_path": str(jf),
                    "updated_at": jf.stat().st_mtime,
                    "source": "workbuddy_shared",
                })
            projects_map[pdir.name] = {
                "project_id": pdir.name,
                "name": f"{pdir.name} (全号共享)",
                "path": str(pdir),
                "sessions": sessions,
                "source": "workbuddy_shared",
            }
    if "home-ubuntu-ai-group-chat" not in projects_map:
        projects_map["home-ubuntu-ai-group-chat"] = {
            "project_id": "home-ubuntu-ai-group-chat",
            "name": "ai-group-chat (WorkBuddy 全号共享)",
            "path": str(root),
            "sessions": [],
            "source": "workbuddy_shared",
        }
    return list(projects_map.values())


_INTERNAL_WEB_CHANNEL_RE = re.compile(
    r"^(?:webui-probe-|probe-|model-probe-|ui-test-|sub-|webui-(?:grp|sub|rep|ret|rpt)_)",
    re.IGNORECASE,
)
_PROJECTION_WEB_CHANNEL_RE = re.compile(
    r"^webui-s-[0-9a-f]{8,16}(?:-|$)",
    re.IGNORECASE,
)


def _scan_web_tree(root: Path, _bot: str, pool: str, _account: str) -> list[dict[str, Any]]:
    if pool in pools.WEB_BRIDGE_META:
        state_dir = pools._mcp_bridge_dir(root, pool)
        bindings = pools.load_json(state_dir / "channel_bindings.json", {})
    else:
        bindings = {}
    sessions: list[dict[str, Any]] = []
    for ch, rec in sorted((bindings or {}).items()):
        if not isinstance(rec, dict):
            continue
        ch_str = str(ch or "").strip()
        if not ch_str or _INTERNAL_WEB_CHANNEL_RE.match(ch_str) or _PROJECTION_WEB_CHANNEL_RE.match(ch_str):
            continue
        acct = str(rec.get("account") or "")
        sessions.append({
            "session_id": f"webch:{ch_str}",
            "conversation_id": str(rec.get("conv_url") or ""),
            "channel": ch_str,
            "bound_account": acct,
            "title": f"{ch_str} -> {acct or 'unpinned'}" + (f" ({rec.get('conv_url', '')[-12:]})" if rec.get("conv_url") else ""),
            "updated_at": float(rec.get("updated_at") or 0),
            "source": "mcp_bridge",
        })
    return [{
        "project_id": "web-conversations",
        "name": "网页端会话（DSH 主机底座直连 ai-group-chat）",
        "path": str(root),
        "sessions": sessions,
        "source": "web_flat",
    }]


def list_solo_projects_tree(root: Path, bot: str, account: str = "") -> dict[str, Any]:
    model = _model_entry(root, bot)
    pool = model["pool"]
    acct = account or "default"
    if model["is_web"]:
        projects = _scan_web_tree(root, model["id"], pool, account)
    elif pool == "antigravity":
        projects = _scan_antigravity_tree(root, acct)
    elif pool == "chatgpt":
        projects = _scan_codex_tree(root, acct)
    elif pool == "cursor":
        projects = _scan_cursor_tree(root, acct)
    elif pool == "claude":
        projects = _scan_claude_tree(root, acct)
    elif pool == "workbuddy":
        projects = _scan_workbuddy_tree(root, acct)
    else:
        projects = []

    by_pid = {p["project_id"]: p for p in projects}
    with _solo_db(root) as con:
        proj_rows = con.execute(
            "SELECT * FROM solo_projects WHERE bot = ? AND deleted = 0 ORDER BY updated_at DESC",
            (model["id"],),
        ).fetchall()
        for pr in reversed(proj_rows):
            pid = str(pr["project_id"] or "").strip()
            if not pid:
                continue
            p_name = str(pr["name"] or pid).strip() or pid
            p_path = str(pr["project_path"] or root).strip() or str(root)
            existing_p = by_pid.get(pid)
            if existing_p is not None:
                if p_name:
                    existing_p["name"] = p_name
                if p_path:
                    existing_p["path"] = p_path
            else:
                proj = {
                    "project_id": pid,
                    "name": p_name,
                    "path": p_path,
                    "sessions": [],
                    "source": "ui_project",
                }
                by_pid[pid] = proj
                projects.insert(0, proj)

        rows = con.execute(
            "SELECT * FROM solo_sessions WHERE bot = ? AND deleted = 0 ORDER BY updated_at DESC",
            (model["id"],),
        ).fetchall()
        for r in rows:
            pid = r["project_id"]
            r_sid = str(r["session_id"] or "")
            if r_sid == "__PROJECT__":
                continue
            if r_sid.startswith("webch:") and _INTERNAL_WEB_CHANNEL_RE.match(r_sid.split(":", 1)[1]):
                continue
            proj = by_pid.get(pid)
            if proj is None:
                proj = {
                    "project_id": pid,
                    "name": pid,
                    "path": r["project_path"] or str(root),
                    "sessions": [],
                    "source": "ui_db",
                }
                by_pid[pid] = proj
                projects.insert(0, proj)
            existing = next((s for s in proj["sessions"] if s["session_id"] == r["session_id"]), None)
            if existing:
                if r["conversation_id"]:
                    existing["conversation_id"] = r["conversation_id"]
                if r["title"]:
                    existing["title"] = r["title"]
                existing["updated_at"] = max(float(existing.get("updated_at") or 0), float(r["updated_at"]))
            else:
                proj["sessions"].insert(0, {
                    "session_id": r["session_id"],
                    "conversation_id": r["conversation_id"],
                    "channel": r["channel"],
                    "last_account": r["account"],
                    "title": r["title"] or r["session_id"],
                    "updated_at": float(r["updated_at"]),
                    "source": "ui_db",
                })

        del_rows = con.execute(
            "SELECT project_id, session_id FROM solo_sessions WHERE bot = ? AND deleted = 1",
            (model["id"],),
        ).fetchall()
        del_proj_rows = con.execute(
            "SELECT project_id FROM solo_projects WHERE bot = ? AND deleted = 1",
            (model["id"],),
        ).fetchall()
        deleted_pairs = {(dr["project_id"], dr["session_id"]) for dr in del_rows}
        deleted_projs = {dr["project_id"] for dr in del_rows if dr["session_id"] == "__PROJECT__"} | {
            pr["project_id"] for pr in del_proj_rows
        }

    clean_projects = []
    for p in projects:
        if p["project_id"] in deleted_projs:
            continue
        p["sessions"] = [s for s in p["sessions"] if (p["project_id"], s["session_id"]) not in deleted_pairs]
        p["sessions"].sort(key=lambda s: float(s.get("updated_at") or 0), reverse=True)
        clean_projects.append(p)

    shared_note = (
        "全账号共享 Project & Session：切号只替换认证凭证，全部 Project/Session 与历史记忆全号无缝共享"
        if pool == "workbuddy"
        else "全账号共享 Project & Session：会话树与消息统一持久化在雷神本地，切号或销毁旧号后点开会话自动按需水合续接"
    )
    return {
        "ok": True,
        "bot": model["id"],
        "pool": pool,
        "account": acct,
        "is_web": model["is_web"],
        "shared_workspace": True,
        "shared_workspace_note": shared_note,
        "projects": clean_projects,
    }


def _locate_native_session_file(root: Path, pool: str, project_id: str, session_id: str) -> Path | None:
    if not project_id or not session_id or project_id in ("solo-default", "web-conversations"):
        return None
    if pool == "workbuddy":
        pdir = _real_home() / ".codebuddy" / "projects" / project_id
        direct = pdir / f"{session_id}.jsonl"
        if direct.is_file():
            return direct
        if pdir.is_dir():
            return next(pdir.rglob(f"{session_id}.jsonl"), None)
    elif pool == "claude":
        direct = _real_home() / ".claude" / "projects" / project_id / f"{session_id}.jsonl"
        if direct.is_file():
            return direct
    elif pool == "chatgpt":
        for state_db in (
            root / "bots" / "chatgpt-codex" / "app-data" / "state_5.sqlite",
            _real_home() / ".codex" / "state_5.sqlite",
        ):
            if not state_db.is_file():
                continue
            con = None
            try:
                con = sqlite3.connect(f"file:{state_db}?mode=ro", uri=True, timeout=5)
                row = con.execute("SELECT rollout_path FROM threads WHERE id = ? LIMIT 1", (session_id,)).fetchone()
                if row and row[0] and Path(str(row[0])).is_file():
                    return Path(str(row[0]))
            except sqlite3.Error:
                pass
            finally:
                if con is not None:
                    con.close()
    return None


def read_solo_session_messages(
    root: Path, bot: str, account: str, project_id: str, session_id: str
) -> dict[str, Any]:
    model = _model_entry(root, bot)
    pool = model["pool"]
    native_fp = _locate_native_session_file(root, pool, project_id, session_id)
    native_msgs: list[dict[str, Any]] = _read_jsonl_messages(native_fp) if native_fp else []
    conv_id = ""
    with _solo_db(root, readonly=True) as con:
        srow = con.execute(
            "SELECT conversation_id FROM solo_sessions WHERE bot = ? AND project_id = ? AND session_id = ? LIMIT 1",
            (model["id"], project_id, session_id),
        ).fetchone()
        if srow:
            conv_id = str(srow["conversation_id"] or "")
        rows = con.execute(
            """
            SELECT id, role, text, meta_json, created_at
            FROM solo_messages
            WHERE bot = ? AND project_id = ? AND session_id = ?
            ORDER BY id ASC
            """,
            (model["id"], project_id, session_id),
        ).fetchall()
    if not conv_id and native_fp is not None:
        conv_id = session_id
    db_msgs = []
    for r in rows:
        meta = {}
        try:
            meta = json.loads(r["meta_json"] or "{}")
        except json.JSONDecodeError:
            pass
        db_msgs.append({"id": r["id"], "role": r["role"], "text": r["text"], "meta": meta, "ts": r["created_at"]})
    from collections import Counter
    merged = list(native_msgs)
    seen_counts = Counter((m.get("role", ""), (m.get("text") or "").strip()) for m in merged)
    for dm in db_msgs:
        k = (dm.get("role", ""), (dm.get("text") or "").strip())
        if seen_counts[k] > 0:
            seen_counts[k] -= 1
        else:
            merged.append(dm)
    return {
        "ok": True,
        "bot": model["id"],
        "account": account,
        "project_id": project_id,
        "session_id": session_id,
        "conversation_id": conv_id,
        "messages": merged,
    }


def create_solo_project(
    root: Path,
    bot: str,
    name: str,
    project_path: str = "",
    account: str = "",
) -> dict[str, Any]:
    model = _model_entry(root, bot)
    clean_name = str(name or "").strip()
    if not clean_name:
        raise ValueError("Project name is required")
    acct = (account or "").strip() or "default"
    ascii_slug = re.sub(r"[^A-Za-z0-9._-]+", "-", clean_name).strip("-").lower()[:28]
    pid = f"proj_{ascii_slug}_{uuid.uuid4().hex[:6]}" if ascii_slug else f"proj_{uuid.uuid4().hex[:10]}"
    raw_pp = str(project_path or "").strip()
    proj_path = str(Path(raw_pp).resolve()) if (raw_pp and Path(raw_pp).is_dir()) else str(root)
    sid = f"ui_{uuid.uuid4().hex[:10]}"
    now = time.time()
    with _solo_db(root) as con:
        con.execute(
            """
            INSERT OR REPLACE INTO solo_projects
            (bot, project_id, name, project_path, created_at, updated_at, deleted)
            VALUES (?, ?, ?, ?, ?, ?, 0)
            """,
            (model["id"], pid, clean_name[:120], proj_path, now, now),
        )
        con.execute(
            """
            INSERT OR REPLACE INTO solo_sessions
            (bot, account, project_id, project_path, session_id, title, is_web, conversation_id, channel, created_at, updated_at, deleted)
            VALUES (?, ?, ?, ?, ?, ?, ?, '', '', ?, ?, 0)
            """,
            (model["id"], acct, pid, proj_path, sid, f"默认会话 {time.strftime('%H:%M')}", 1 if model["is_web"] else 0, now, now),
        )
    return {
        "ok": True,
        "bot": model["id"],
        "account": acct,
        "project_id": pid,
        "name": clean_name[:120],
        "path": proj_path,
        "session_id": sid,
    }


def create_solo_session(
    root: Path, bot: str, account: str, project_id: str = "", title: str = ""
) -> dict[str, Any]:
    model = _model_entry(root, bot)
    acct = account or "default"
    pid = (project_id or ("web-conversations" if model["is_web"] else "solo-default")).strip()
    sid = f"ui_{uuid.uuid4().hex[:10]}"
    now = time.time()
    proj_path = str(root)
    if pid and pid.startswith("/") and Path(pid).exists():
        proj_path = pid
    with _solo_db(root) as con:
        prow = con.execute(
            "SELECT project_path FROM solo_projects WHERE bot = ? AND project_id = ? AND deleted = 0 LIMIT 1",
            (model["id"], pid),
        ).fetchone()
        if prow and prow["project_path"] and Path(str(prow["project_path"])).is_dir():
            proj_path = str(prow["project_path"])
        con.execute(
            """
            INSERT OR REPLACE INTO solo_sessions
            (bot, account, project_id, project_path, session_id, title, is_web, conversation_id, channel, created_at, updated_at, deleted)
            VALUES (?, ?, ?, ?, ?, ?, ?, '', '', ?, ?, 0)
            """,
            (model["id"], acct, pid, proj_path, sid, title.strip() or f"新会话 {time.strftime('%H:%M')}", 1 if model["is_web"] else 0, now, now),
        )
    return {"ok": True, "bot": model["id"], "account": acct, "project_id": pid, "session_id": sid}


def delete_solo_target(
    root: Path, bot: str, project_id: str, session_id: str = ""
) -> dict[str, Any]:
    model = _model_entry(root, bot)
    if not SAFE_ID_RE.match(project_id):
        raise ValueError("Invalid project_id")
    now = time.time()
    with _solo_db(root) as con:
        if not session_id:
            con.execute(
                """
                INSERT OR REPLACE INTO solo_sessions
                (bot, account, project_id, project_path, session_id, title, is_web, conversation_id, channel, created_at, updated_at, deleted)
                VALUES (?, '', ?, '', '__PROJECT__', 'deleted', ?, '', '', ?, ?, 1)
                """,
                (model["id"], project_id, 1 if model["is_web"] else 0, now, now),
            )
            con.execute("UPDATE solo_sessions SET deleted = 1 WHERE bot = ? AND project_id = ?", (model["id"], project_id))
            con.execute("UPDATE solo_projects SET deleted = 1, updated_at = ? WHERE bot = ? AND project_id = ?", (now, model["id"], project_id))
            con.execute("DELETE FROM solo_account_bindings WHERE bot = ? AND project_id = ?", (model["id"], project_id))
            return {"ok": True, "deleted": "project", "project_id": project_id}
        con.execute(
            """
            INSERT OR REPLACE INTO solo_sessions
            (bot, account, project_id, project_path, session_id, title, is_web, conversation_id, channel, created_at, updated_at, deleted)
            VALUES (?, '', ?, '', ?, '', ?, '', '', ?, ?, 1)
            """,
            (model["id"], project_id, session_id, 1 if model["is_web"] else 0, now, now),
        )
        con.execute(
            "DELETE FROM solo_account_bindings WHERE bot = ? AND project_id = ? AND session_id = ?",
            (model["id"], project_id, session_id),
        )
    return {"ok": True, "deleted": "session", "project_id": project_id, "session_id": session_id}


def _clean_env_with_proxy(proxy_url: str = PROXY_DEFAULT) -> dict[str, str]:
    env = os.environ.copy()
    env["HOME"] = str(_real_home())
    for k in ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        env.setdefault(k, proxy_url)
    path_parts = [p for p in (env.get("PATH") or "").split(":") if p]
    for extra in (
        str(_real_home() / ".local/bin"),
        str(_real_home() / ".workbuddy-ai/binaries/node/versions/22.22.2/bin"),
        str(_real_home() / ".local/node/bin"),
        str(_real_home() / ".npm-global/bin"),
    ):
        if extra not in path_parts and Path(extra).exists():
            path_parts.insert(0, extra)
    env["PATH"] = ":".join(path_parts)
    return env


async def _exec_cmd(cmd: list[str], cwd: Path, env: dict[str, str], input_text: str | None = None, timeout: float = 150.0) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        cwd=str(cwd),
        env=env,
        stdin=asyncio.subprocess.PIPE if input_text is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        out_b, err_b = await asyncio.wait_for(
            proc.communicate(input=input_text.encode("utf-8") if input_text is not None else None),
            timeout=timeout,
        )
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        raise RuntimeError(f"CLI 执行超时（>{int(timeout)}s）")
    return proc.returncode or 0, out_b.decode("utf-8", errors="replace"), err_b.decode("utf-8", errors="replace")


_ORIG_EXEC_CMD = _exec_cmd


_RAW_JSONL_START_RE = re.compile(r'^\s*\{"type"\s*:\s*"(?:thread\.started|turn\.started|turn\.failed|error|item\.)', re.I)
_CLI_HARD_ERR_RE = re.compile(
    r"(?:workspace routing discovery unauthorized|unauthorized\s*\(40[13]\)|"
    r'"type"\s*:\s*"turn\.failed"|\btoken[_\s-]?(?:revoked|expired)\b|'
    r"\binvalid[_\s-]?(?:api[_\s-]?key|token|grant)\b|\b401\s+unauthorized\b|"
    r"\bauthentication[_\s-]?failed\b|\blogged[_\s-]?out\b|\bcf_wall\b|"
    r"\baccount[_\s-]?deactivated\b|\binsufficient[_\s-]?quota\b|"
    r"\busage[_\s-]?limit[_\s-]?reached\b|hit your usage limit|ActionRequiredError|\brestricted_403\b|code=11140|"
    r"当前出口地区资格未通过|EGRESS_HARD_FAIL)",
    re.I,
)
_QUOTA_ERR_RE = re.compile(r"(?:quota|429|rate[_\s-]?limit|usage[_\s-]?limit|hit your usage limit|too many requests|积分不足|额度已耗尽|code[\"']?\s*:\s*14018)", re.I)
_INVALID_ERR_RE = re.compile(
    r"(?:unauthorized|401|403|token[_\s-]?(?:revoked|expired)|invalid[_\s-]?(?:token|api[_\s-]?key|grant)|"
    r"logged[_\s-]?out|cf_wall|restricted_403|code=11140|deactivated|forbidden|未登录|需要重新登录|地区资格|"
    r"violation\s+of\s+terms\s+of\s+service|has\s+been\s+disabled\s+in\s+this\s+account|"
    r"not\s+eligible\s+for\s+antigravity|ineligible-for-antigravity|eligibility\s+check\s+failed|"
    r"disabled-or-unknown|http\s+400\s+invalid\s+value)",
    re.I,
)


_EMPTY_PLACEHOLDERS = {"无响应", "(无响应)", "no response", "（无文字回复）", ".", "·", "…", "empty"}


def _looks_like_cli_error_reply(text: str) -> bool:
    s = (text or "").strip()
    if not s or s.lower() in _EMPTY_PLACEHOLDERS:
        return True
    if s.startswith("调用失败:") or _RAW_JSONL_START_RE.match(s):
        return True
    low = s.lower()
    if (
        '"type":"turn.failed"' in s
        or '"type": "turn.failed"' in s
        or "workspace routing discovery unauthorized" in low
        or "egress_hard_fail" in low
        or "当前出口地区资格未通过" in s
    ):
        return True
    if len(s) <= 300 and _CLI_HARD_ERR_RE.search(s):
        if re.match(r"^\s*(?:@|#|[-*]|\d+\.|补充[:：]|观点[:：]|成果[:：]|审核|否定|未发现)", s):
            return False
        if "证据：" in s or "证据:" in s or "未发现" in s:
            return False
        return True
    return False


def _classify_pool_err_kind(detail: str) -> str:
    d = (detail or "").strip()
    if not d:
        return "error"
    if _INVALID_ERR_RE.search(d):
        return "invalid"
    if _QUOTA_ERR_RE.search(d):
        return "quota"
    if "logged_out" in d.lower():
        return "logged_out"
    return "error"


def _record_pool_outcome(root: Path, pool: str, acct: str, *, ok: bool, detail: str = "") -> str:
    """Persist account health outcome back to pool state files uniformly."""
    if not pool or not acct or acct in ("default", "local-default"):
        return "" if ok else _classify_pool_err_kind(detail)
    if pool in pools.WEB_BRIDGE_META:
        st_f = root / "bots" / pool / "state" / "accounts-status.json"
        if not st_f.is_file():
            return "" if ok else _classify_pool_err_kind(detail)
        cls = "" if ok else _classify_pool_err_kind(detail)
        try:
            low_d = (detail or "").lower()
            if not ok:
                if "logged_out" in low_d:
                    pools.update_pool_account_state(root, pool, acct, "logged_out", detail=detail, until=time.time() + 6 * 3600)
                elif "cf_wall" in low_d:
                    pools.update_pool_account_state(root, pool, acct, "cf_wall", detail=detail, until=time.time() + 300)
                elif cls == "invalid":
                    pools.update_pool_account_state(root, pool, acct, "invalid", detail=detail, until=time.time() + 6 * 3600)
                elif cls == "quota":
                    pools.update_pool_account_state(root, pool, acct, "quota", detail=detail, until=time.time() + 1800)
            else:
                cur_doc = pools.load_json(st_f, {"accounts": {}})
                cur_rec = (cur_doc.get("accounts") or {}).get(acct)
                if isinstance(cur_rec, dict) and str(cur_rec.get("state") or "").lower() not in ("", "ok", "active"):
                    pools.update_pool_account_state(root, pool, acct, "ok", detail=detail or "probe_ok", until=0, last_ok=time.time())
        except Exception:
            pass
        return cls
    pool_dir = root / "bots" / pool
    st_file = pool_dir / "state" / "accounts-status.json"
    if pool == "antigravity":
        alt = pools._AGY_POOL_DIR / "state" / "accounts-status.json"
        if alt.is_file():
            st_file = alt
    if not pool_dir.is_dir() and not st_file.is_file():
        return "" if ok else _classify_pool_err_kind(detail)
    cls = "" if ok else _classify_pool_err_kind(detail)
    try:
        if ok:
            # Don't overwrite valid existing state needlessly if status file doesn't track cooldown/invalid on this acct
            cur_doc = pools.load_json(st_file, {"accounts": {}})
            cur_rec = (cur_doc.get("accounts") or {}).get(acct)
            if isinstance(cur_rec, dict) and str(cur_rec.get("state") or "").lower() not in ("", "ok", "active"):
                pools.update_pool_account_state(root, pool, acct, "ok", detail=detail or "probe_ok", until=0, last_ok=time.time())
        else:
            _dl = (detail or "").lower()
            if (
                "unknown option" in _dl
                or "not recognized as a known model" in _dl
                or "invalid model selection" in _dl
                or "not allowed for user type" in _dl
                or "code\":11158" in _dl
                or "code\":11102" in _dl
            ):
                return cls
            if cls == "invalid":
                target_state = "logged_out" if "logged_out" in (detail or "").lower() else "invalid"
                pools.update_pool_account_state(root, pool, acct, target_state, detail=detail, until=time.time() + 6 * 3600)
            elif cls == "quota":
                pools.update_pool_account_state(root, pool, acct, "quota", detail=detail, until=time.time() + 1800)
            elif pool in ("chatgpt", "claude", "antigravity", "workbuddy", "cursor"):
                pools.update_pool_account_state(root, pool, acct, "cooldown", detail=detail, until=time.time() + 120)
    except Exception:
        pass
    return cls


def _parse_json_cli_reply(raw: str, fallback_conv: str = "") -> tuple[str, str]:
    txt = (raw or "").strip()
    if not txt:
        return fallback_conv, ""
    start = txt.find("[")
    end = txt.rfind("]")
    if start == 0 and end > start:
        try:
            arr = json.loads(txt[start:end + 1])
            if isinstance(arr, list):
                sid = fallback_conv
                for item in reversed(arr):
                    if isinstance(item, dict):
                        sid = str(item.get("session_id") or item.get("sessionId") or sid)
                        if item.get("type") == "result":
                            if item.get("is_error"):
                                raise RuntimeError(str(item.get("result") or "cli failed")[:200])
                            return sid, str(item.get("result") or "")
        except json.JSONDecodeError:
            pass
    sid = fallback_conv
    texts: list[str] = []
    err_msgs: list[str] = []
    decoded_any = False
    decoder = json.JSONDecoder()
    idx = 0
    n = len(txt)
    while idx < n:
        brace = txt.find("{", idx)
        if brace < 0:
            break
        try:
            obj, next_idx = decoder.raw_decode(txt, brace)
        except json.JSONDecodeError:
            idx = brace + 1
            continue
        idx = max(next_idx, brace + 1)
        if not isinstance(obj, dict):
            continue
        decoded_any = True
        sid = str(obj.get("session_id") or obj.get("conversation_id") or obj.get("thread_id") or sid)
        if obj.get("event") == "result" and isinstance(obj.get("result"), dict):
            res_obj = obj["result"]
            sid = str(res_obj.get("conversation_id") or res_obj.get("session_id") or sid)
            resp_s = str(res_obj.get("response") or "").strip()
            if resp_s:
                texts.append(resp_s)
            elif res_obj.get("status") not in (None, "SUCCESS"):
                err_msgs.append(str(res_obj.get("error") or res_obj.get("status"))[:250])
            continue
        if "response" in obj and isinstance(obj.get("response"), str) and obj["response"].strip():
            texts.append(obj["response"].strip())
            continue
        if obj.get("type") == "result":
            if obj.get("is_error"):
                raise RuntimeError(str(obj.get("result") or "cli error")[:200])
            res_t = str(obj.get("result") or "").strip()
            if res_t:
                texts.append(res_t)
        elif obj.get("type") == "turn.failed":
            msg = (obj.get("error") or {}).get("message") if isinstance(obj.get("error"), dict) else obj.get("message")
            if msg:
                err_msgs.append(str(msg))
        elif obj.get("type") == "error":
            msg = str(obj.get("message") or "")
            if msg:
                err_msgs.append(msg)
        elif obj.get("type") == "item.completed":
            item = obj.get("item") if isinstance(obj.get("item"), dict) else {}
            if item.get("type") == "agent_message" and item.get("text"):
                texts.append(str(item["text"]))
            elif item.get("type") == "error" and item.get("message"):
                err_msgs.append(str(item["message"]))
        elif obj.get("type") in ("assistant", "agent_message", "message") and obj.get("role", "assistant") == "assistant":
            val = _extract_any_text(obj.get("message") or obj.get("content") or obj.get("text"))
            if val.strip():
                texts.append(val.strip())
    if err_msgs and not texts:
        raise RuntimeError(err_msgs[-1][:300])
    if decoded_any and not texts:
        return sid, ""
    if _looks_like_cli_error_reply(txt) and not texts:
        raise RuntimeError(txt[:300])
    return sid, (texts[-1] if texts else txt).strip()


def _workbuddy_switch_and_lock(root: Path, acct: str):
    """Acquire exclusive switch lock and select WorkBuddy account safely (unlocks on any error/SystemExit)."""
    wb_dir = root / "bots" / "workbuddy"
    if str(wb_dir) not in sys.path:
        sys.path.insert(0, str(wb_dir))
    lock_p = wb_dir / "state" / "ui_switch.lock"
    lock_p.parent.mkdir(parents=True, exist_ok=True)
    fh = open(lock_p, "a+", encoding="utf-8")
    fcntl.flock(fh, fcntl.LOCK_EX)
    try:
        if acct and acct != "default" and (wb_dir / "accounts.py").is_file():
            import accounts as wb_accounts
            cfg = wb_accounts.load_config()
            if cfg.get("active") != acct:
                wb_accounts.use(acct)
    except BaseException:
        try:
            fcntl.flock(fh, fcntl.LOCK_UN)
        finally:
            fh.close()
        raise
    return fh


def _load_bot_module(root: Path, subdir: str, modname: str):
    import importlib.util
    key = f"_agui_{subdir}_{modname}"
    if key in sys.modules:
        return sys.modules[key]
    spec = importlib.util.spec_from_file_location(key, str(root / "bots" / subdir / f"{modname}.py"))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[key] = mod
    spec.loader.exec_module(mod)
    return mod


def _apply_openab_env(env: dict[str, str], root: Path, bot_id: str, thread_ts: str = "") -> dict[str, str]:
    env["OPENAB_HOME"] = str(root)
    env["OPENAB_NO_SLACK"] = "1"
    env["OPENAB_BUS"] = "web_group_bus"
    if bot_id:
        env["OPENAB_BOT"] = str(bot_id)
    if thread_ts:
        env["OPENAB_THREAD_TS"] = str(thread_ts)
    return env



_DSH_TOOL_INTENT_RE = re.compile(
    r"(仓库|源码|代码|文件|修改|重构|补丁|测试|命令|查看|看下|看看|排查|检查|日志|脚本|实现|落地|"
    r"主机|服务器|会话|任务|进程|服务|端口|目录|路径|执行|运行|修复|优化|分析|搜索|检索|"
    r"repair|implement|patch|grep|read|pytest|unittest|ssh|think|leishen|tailscale|easytier|systemd|curl|git|\.py|\.jsx?|\.ts|\.md)",
    re.IGNORECASE,
)


def _emit_progress(progress_cb: Callable[[dict[str, Any]], None] | None, **event: Any) -> None:
    if progress_cb is None:
        return
    try:
        progress_cb(event)
    except Exception:
        pass


def _clip_trace_text(val: Any, limit: int = 800) -> str:
    if val is None:
        return ""
    if isinstance(val, (dict, list)):
        try:
            text = json.dumps(val, ensure_ascii=False)
        except Exception:
            text = str(val)
    else:
        text = str(val)
    text = text.strip()
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 3)].rstrip() + "..."


def _cli_json_event_to_steps(obj: dict[str, Any]) -> list[dict[str, Any]]:
    """Normalize a JSON event from Codex/Antigravity/Claude CLI into UI trace steps."""
    if not isinstance(obj, dict):
        return []
    if obj.get("type") == "event_msg" and isinstance(obj.get("payload"), dict):
        obj = obj["payload"]
    etype = str(obj.get("type") or "")
    ev_name = str(obj.get("event") or "")
    steps: list[dict[str, Any]] = []

    if ev_name == "init" and isinstance(obj.get("init"), dict):
        init_o = obj["init"]
        steps.append({
            "kind": "account",
            "status": "ok",
            "title": f"初始化 CLI 会话 · {init_o.get('model') or 'agy'}",
            "detail": f"cwd={init_o.get('cwd') or ''}, mode={init_o.get('permission_mode') or ''}",
        })
        return steps

    if ev_name == "step_update" and isinstance(obj.get("step_update"), dict):
        su = obj["step_update"]
        st_type = str(su.get("step_type") or "")
        st_state = str(su.get("state") or "")
        try:
            step_idx = int(su.get("step_index") or 0)
        except Exception:
            step_idx = 0
        if su.get("thinking_delta"):
            steps.append({
                "kind": "thought",
                "round": step_idx,
                "title": "模型推理思考",
                "detail": _clip_trace_text(su.get("thinking_delta"), 1000),
            })
        if st_type == "tool":
            tinfo = su.get("tool_info") if isinstance(su.get("tool_info"), dict) else {}
            tname = str(su.get("tool_name") or tinfo.get("name") or "tool")
            dur = su.get("duration_seconds")
            dur_s = f" · {float(dur):.2f}s" if isinstance(dur, (int, float)) else ""
            if st_state == "ACTIVE":
                steps.append({
                    "kind": "tool",
                    "status": "running",
                    "round": step_idx,
                    "title": f"调用工具: {tname}",
                    "detail": _clip_trace_text(tinfo.get("parameters") or tinfo, 700),
                })
            elif st_state == "DONE":
                is_err = bool(tinfo.get("error") or tinfo.get("is_error") or tinfo.get("status") == "error")
                res_payload = tinfo.get("result") or tinfo.get("output") or tinfo.get("response") or tinfo.get("error") or tinfo
                steps.append({
                    "kind": "tool_result",
                    "status": "error" if is_err else "ok",
                    "round": step_idx,
                    "title": f"工具完成: {tname}{dur_s}",
                    "detail": _clip_trace_text(res_payload, 900),
                })
        elif st_type in ("thinking", "thought", "reasoning"):
            txt = su.get("thinking") or su.get("text") or su.get("text_delta")
            if txt:
                steps.append({
                    "kind": "thought",
                    "round": step_idx,
                    "title": "模型推理思考",
                    "detail": _clip_trace_text(txt, 1000),
                })
        elif st_type == "agent_response" and st_state == "DONE" and not su.get("text_delta"):
            usage = su.get("usage") if isinstance(su.get("usage"), dict) else {}
            ttok = usage.get("thinking_tokens") or 0
            otok = usage.get("output_tokens") or 0
            dur = su.get("duration_seconds")
            if ttok or isinstance(dur, (int, float)):
                dur_part = f" ({float(dur):.1f}s)" if isinstance(dur, (int, float)) else ""
                steps.append({
                    "kind": "thought",
                    "status": "ok",
                    "round": step_idx,
                    "title": f"模型思考规划{dur_part}",
                    "detail": f"thinking_tokens={ttok}, output_tokens={otok}" + (f", duration={float(dur):.2f}s" if isinstance(dur, (int, float)) else ""),
                })
        return steps

    if etype in ("item.started", "item.completed") and isinstance(obj.get("item"), dict):
        item = obj["item"]
        itype = str(item.get("type") or "")
        if itype == "reasoning":
            txt = item.get("text") or item.get("summary")
            if txt:
                steps.append({
                    "kind": "thought",
                    "title": "模型推理思考",
                    "detail": _clip_trace_text(txt, 1000),
                })
        elif itype == "command_execution":
            cmd_str = _clip_trace_text(item.get("command"), 500)
            if etype == "item.started":
                steps.append({
                    "kind": "tool",
                    "status": "running",
                    "title": "执行终端命令",
                    "detail": f"$ {cmd_str}" if cmd_str else "running shell command",
                })
            else:
                exit_code = item.get("exit_code")
                is_err = (exit_code not in (None, 0)) or (item.get("status") == "failed")
                agg = _clip_trace_text(item.get("aggregated_output"), 900)
                parts = []
                if cmd_str:
                    parts.append(f"$ {cmd_str}")
                if exit_code is not None:
                    parts.append(f"[exit={exit_code}]")
                if agg:
                    parts.append(agg)
                steps.append({
                    "kind": "tool_result",
                    "status": "error" if is_err else "ok",
                    "title": f"终端命令完成 (exit={exit_code})" if exit_code is not None else "终端命令完成",
                    "detail": "\n".join(parts).strip(),
                })
        elif itype == "mcp_tool_call":
            srv = str(item.get("server") or "")
            tool = str(item.get("tool") or item.get("name") or "mcp")
            label = f"{srv}.{tool}" if srv else tool
            if etype == "item.started":
                steps.append({
                    "kind": "tool",
                    "status": "running",
                    "title": f"调用 MCP 工具: {label}",
                    "detail": _clip_trace_text(item.get("arguments"), 700),
                })
            else:
                err_obj = item.get("error")
                res_obj = err_obj if err_obj else item.get("result")
                steps.append({
                    "kind": "tool_result",
                    "status": "error" if err_obj else "ok",
                    "title": f"MCP 返回: {label}",
                    "detail": _clip_trace_text(res_obj or item.get("arguments"), 800),
                })
        elif itype == "file_change" and etype == "item.completed":
            steps.append({
                "kind": "tool",
                "status": "ok",
                "title": "修改文件",
                "detail": _clip_trace_text(item.get("changes"), 800),
            })
        elif itype == "web_search" and etype == "item.completed":
            steps.append({
                "kind": "tool",
                "status": "ok",
                "title": "网页检索",
                "detail": _clip_trace_text(item.get("query"), 500),
            })
        return steps

    if etype == "agent_reasoning":
        txt = obj.get("text") or obj.get("summary")
        if txt:
            steps.append({
                "kind": "thought",
                "title": "模型推理思考",
                "detail": _clip_trace_text(txt, 1000),
            })
        return steps

    if etype == "exec_command_begin":
        cmd_val = obj.get("command")
        if isinstance(cmd_val, list):
            cmd_val = " ".join(str(x) for x in cmd_val)
        steps.append({
            "kind": "tool",
            "status": "running",
            "title": "执行终端命令",
            "detail": _clip_trace_text(cmd_val, 600),
        })
        return steps

    if etype == "exec_command_end":
        exit_code = obj.get("exit_code")
        is_err = exit_code not in (None, 0)
        steps.append({
            "kind": "tool_result",
            "status": "error" if is_err else "ok",
            "title": f"终端命令完成 (exit={exit_code})" if exit_code is not None else "终端命令完成",
            "detail": _clip_trace_text(obj.get("stdout") or obj.get("stderr") or obj.get("aggregated_output"), 900),
        })
        return steps

    if etype == "thinking":
        txt = obj.get("thinking") or obj.get("text")
        if txt:
            steps.append({
                "kind": "thought",
                "title": "模型思考",
                "detail": _clip_trace_text(txt, 1000),
            })
        return steps

    if etype == "tool_use":
        tname = str(obj.get("name") or "tool")
        steps.append({
            "kind": "tool",
            "status": "running",
            "title": f"调用工具: {tname}",
            "detail": _clip_trace_text(obj.get("input"), 700),
        })
        return steps

    if etype == "tool_result":
        is_err = bool(obj.get("is_error"))
        steps.append({
            "kind": "tool_result",
            "status": "error" if is_err else "ok",
            "title": "工具返回失败" if is_err else "工具返回结果",
            "detail": _clip_trace_text(obj.get("content"), 900),
        })
        return steps

    msg = obj.get("message")
    if isinstance(msg, dict) and isinstance(msg.get("content"), list):
        for part in msg["content"]:
            if not isinstance(part, dict):
                continue
            pt = str(part.get("type") or "")
            if pt == "thinking":
                txt = part.get("thinking") or part.get("text")
                if txt:
                    steps.append({
                        "kind": "thought",
                        "title": "模型思考",
                        "detail": _clip_trace_text(txt, 1000),
                    })
            elif pt == "tool_use":
                tname = str(part.get("name") or "tool")
                steps.append({
                    "kind": "tool",
                    "status": "running",
                    "title": f"调用工具: {tname}",
                    "detail": _clip_trace_text(part.get("input"), 700),
                })
            elif pt == "tool_result":
                is_err = bool(part.get("is_error"))
                steps.append({
                    "kind": "tool_result",
                    "status": "error" if is_err else "ok",
                    "title": "工具返回失败" if is_err else "工具返回结果",
                    "detail": _clip_trace_text(part.get("content"), 900),
                })
    return steps


def _extract_cli_trace_steps(raw_out: str) -> list[dict[str, Any]]:
    text = (raw_out or "").strip()
    if not text:
        return []
    steps: list[dict[str, Any]] = []
    if text.startswith("["):
        try:
            arr = json.loads(text)
            if isinstance(arr, list):
                for item in arr:
                    if isinstance(item, dict):
                        steps.extend(_cli_json_event_to_steps(item))
                return steps
        except Exception:
            pass
    for line in text.splitlines():
        s = line.strip()
        if not s.startswith("{"):
            continue
        try:
            obj = json.loads(s)
        except Exception:
            continue
        if isinstance(obj, dict):
            steps.extend(_cli_json_event_to_steps(obj))
    return steps


async def _await_stream_proc(
    proc: asyncio.subprocess.Process,
    io_tasks: list[asyncio.Task[Any]],
    *,
    total_timeout: float,
    idle_timeout: float | None,
    last_activity_fn: Callable[[], float],
    kill_group: bool = False,
) -> None:
    """Await streaming subprocess with idle-activity watchdog and total wall-clock cap."""
    eff_total = max(1.0, float(total_timeout))
    eff_idle = (
        min(eff_total, max(1.0, float(idle_timeout)))
        if idle_timeout is not None and float(idle_timeout) > 0
        else eff_total + 1.0
    )
    started = time.monotonic()
    wait_task = asyncio.create_task(proc.wait())
    all_tasks: list[asyncio.Task[Any]] = [*io_tasks, wait_task]
    all_fut = asyncio.ensure_future(asyncio.gather(*all_tasks))

    def _kill_proc() -> None:
        try:
            if kill_group and os.name == "posix" and hasattr(os, "killpg"):
                import signal as _sig
                os.killpg(proc.pid, getattr(_sig, "SIGKILL", 9))
            else:
                proc.kill()
        except ProcessLookupError:
            pass
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    try:
        while True:
            done, _ = await asyncio.wait({all_fut}, timeout=1.0)
            if done:
                await all_fut
                return
            now_m = time.monotonic()
            if (now_m - float(last_activity_fn())) > eff_idle:
                raise asyncio.TimeoutError(f"idle>{int(eff_idle)}s")
            if (now_m - started) > eff_total:
                raise asyncio.TimeoutError(f"total>{int(eff_total)}s")
    except asyncio.TimeoutError as exc:
        _kill_proc()
        for t in all_tasks:
            if not t.done():
                t.cancel()
        try:
            await asyncio.wait_for(proc.wait(), timeout=2.0)
        except Exception:
            pass
        for t in io_tasks:
            if not t.done():
                try:
                    await asyncio.wait_for(t, timeout=1.0)
                except (asyncio.CancelledError, asyncio.TimeoutError, Exception):
                    pass
        reason = str(exc)
        if reason.startswith("idle>"):
            raise RuntimeError(f"CLI 无输出空闲超时（>{int(eff_idle)}s）")
        raise RuntimeError(f"CLI 执行超时（>{int(eff_total)}s）")
    except asyncio.CancelledError:
        _kill_proc()
        for t in all_tasks:
            if not t.done():
                t.cancel()
        try:
            await asyncio.wait_for(proc.wait(), timeout=2.0)
        except Exception:
            pass
        raise


async def _exec_cmd_stream(
    cmd: list[str],
    cwd: str,
    env: dict[str, str] | None,
    *,
    input_text: str | None = None,
    timeout: float = 240.0,
    idle_timeout: float | None = None,
    progress_cb: Callable[[dict[str, Any]], None] | None = None,
    stage: str = "cli_stream",
) -> tuple[int, str, str]:
    """Run CLI command streaming JSONL stdout into live trace_step events."""
    if _exec_cmd is not _ORIG_EXEC_CMD:
        if input_text is not None:
            rc, out, err = await _exec_cmd(cmd, cwd, env, input_text=input_text, timeout=timeout)
        else:
            rc, out, err = await _exec_cmd(cmd, cwd, env, timeout=timeout)
        for step in _extract_cli_trace_steps(out):
            _emit_progress(
                progress_cb,
                stage=stage,
                detail=str(step.get("title") or step.get("detail") or "CLI 执行中...")[:180],
                trace_step=step,
            )
        return rc, out, err
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        cwd=cwd or None,
        env=env,
        stdin=asyncio.subprocess.PIPE if input_text is not None else None,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        limit=8 * 1024 * 1024,
        start_new_session=(os.name == "posix"),
    )
    if input_text is not None and proc.stdin is not None:
        try:
            proc.stdin.write(input_text.encode("utf-8"))
            await proc.stdin.drain()
        except Exception:
            pass
        try:
            proc.stdin.close()
        except Exception:
            pass

    stdout_lines: list[str] = []
    stderr_chunks: list[bytes] = []
    last_activity = time.monotonic()

    async def _read_stdout() -> None:
        nonlocal last_activity
        if proc.stdout is None:
            return
        while True:
            raw = await proc.stdout.readline()
            if not raw:
                break
            last_activity = time.monotonic()
            line = raw.decode("utf-8", errors="replace")
            stdout_lines.append(line)
            s = line.strip()
            if s.startswith("{"):
                try:
                    obj = json.loads(s)
                except Exception:
                    obj = None
                if isinstance(obj, dict):
                    for step in _cli_json_event_to_steps(obj):
                        _emit_progress(
                            progress_cb,
                            stage=stage,
                            detail=str(step.get("title") or step.get("detail") or "CLI 执行中...")[:180],
                            trace_step=step,
                        )

    async def _read_stderr() -> None:
        nonlocal last_activity
        if proc.stderr is None:
            return
        while True:
            chunk = await proc.stderr.read(65536)
            if not chunk:
                break
            last_activity = time.monotonic()
            stderr_chunks.append(chunk)

    out_task = asyncio.create_task(_read_stdout())
    err_task = asyncio.create_task(_read_stderr())
    await _await_stream_proc(
        proc,
        [out_task, err_task],
        total_timeout=timeout,
        idle_timeout=idle_timeout,
        last_activity_fn=lambda: last_activity,
        kill_group=True,
    )

    return (
        int(proc.returncode or 0),
        "".join(stdout_lines),
        b"".join(stderr_chunks).decode("utf-8", errors="replace"),
    )


def _http_probe_alive(url: str, timeout: float = 0.8) -> bool:
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        req = urllib.request.Request(url, method="GET")
        with opener.open(req, timeout=timeout) as resp:
            return int(getattr(resp, "status", 200) or 200) < 400
    except Exception:
        return False


def _dsh_gateway_alive(gw_url: str = "http://127.0.0.1:8791") -> bool:
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        req = urllib.request.Request(f"{gw_url.rstrip("/")}/v1/workspace_info", method="GET")
        with opener.open(req, timeout=1.0) as resp:
            return int(getattr(resp, "status", 200) or 200) < 400
    except Exception:
        return False


def _load_chatgpt_dsh_adapter(
    root: Path,
    work_dir: Path,
    session_id: str,
    gw_url: str = "http://127.0.0.1:8791",
    inline_threshold: int = 32000,
) -> Any:
    adapter_file = (root / "bots" / "chatgpt-web" / "dsh" / "chatgpt_web_dsh_adapter.py").resolve()
    if not adapter_file.is_file():
        return None
    mod_key = f"openab_chatgpt_web_dsh_adapter_{hashlib.md5(str(adapter_file).encode('utf-8')).hexdigest()[:10]}"
    mod = sys.modules.get(mod_key)
    if mod is None:
        import importlib.util
        dsh_dir = str(adapter_file.parent)
        if dsh_dir not in sys.path:
            sys.path.insert(0, dsh_dir)
        spec = importlib.util.spec_from_file_location(mod_key, str(adapter_file))
        if spec is None or spec.loader is None:
            return None
        mod = importlib.util.module_from_spec(spec)
        sys.modules[mod_key] = mod
        try:
            spec.loader.exec_module(mod)
        except Exception:
            sys.modules.pop(mod_key, None)
            raise
    cls = getattr(mod, "ChatGPTWebDshAdapter", None)
    if cls is None:
        return None
    kwargs: dict[str, Any] = {
        "gateway_url": gw_url,
        "session_id": session_id or f"solo-{uuid.uuid4().hex[:10]}",
        "workspace_root": str(work_dir),
        "target_host": "leishen",
        "run_timeout": 120.0,
    }
    try:
        return cls(**kwargs, inline_threshold=inline_threshold)
    except TypeError:
        return cls(**kwargs)


def _build_gateway_history_messages(
    prior_msgs: list[dict[str, Any]],
    *,
    max_items: int = 10,
    max_chars: int = 12000,
) -> list[dict[str, str]]:
    if not prior_msgs:
        return []
    cleaned: list[dict[str, str]] = []
    for m in prior_msgs:
        role_raw = str(m.get("role") or "")
        txt = str(m.get("text") or "").strip()
        if not txt or role_raw not in ("human", "bot"):
            continue
        if role_raw == "bot" and (_looks_like_cli_error_reply(txt) or _detect_host_capability_refusal(txt)):
            continue
        gw_role = "user" if role_raw == "human" else "assistant"
        piece = txt[:2400]
        if cleaned and cleaned[-1]["role"] == gw_role:
            cleaned[-1]["content"] = (cleaned[-1]["content"] + "\n\n" + piece)[:3200]
        else:
            cleaned.append({"role": gw_role, "content": piece})
    if not cleaned:
        return []
    tail = cleaned[-max_items:]
    while len(tail) > 1 and sum(len(x["content"]) for x in tail) > max_chars:
        tail.pop(0)
    return tail


def _build_cross_account_handoff_prompt(
    unsynced_msgs: list[dict[str, Any]],
    current_msg: str,
    *,
    project_id: str,
    session_id: str,
    incremental: bool = False,
    max_chars: int = 4400,
) -> str:
    valid: list[tuple[str, str, str]] = []
    for m in unsynced_msgs:
        role = str(m.get("role") or "")
        txt = str(m.get("text") or "").strip()
        if not txt or role not in ("human", "bot"):
            continue
        if role == "bot" and (_looks_like_cli_error_reply(txt) or _detect_host_capability_refusal(txt)):
            continue
        acct_tag = str(m.get("account") or "").strip()
        valid.append((role, txt, acct_tag))
    if not valid:
        return current_msg
    _short_cont_re = re.compile(
        r"^(?:请(?:你)?|麻烦)?(?:继续|接着(?:做|查|改|跑|往下)?|continue|go\s+on|proceed)[！!。.,\s]*$",
        re.IGNORECASE,
    )
    older = valid[:-6]
    recent = valid[-6:]
    root_task = ""
    for r_role, r_txt, _a in valid:
        if r_role == "human" and not _short_cont_re.match((r_txt or "").strip()):
            root_task = " ".join(r_txt.split())[:460]
            break
    root_in_recent = bool(root_task) and any(
        r_role == "human" and not _short_cont_re.match((r_txt or "").strip()) and " ".join(r_txt.split())[:120] in " ".join(root_task.split())
        for r_role, r_txt, _a in recent
    )
    lines: list[str] = []
    if older:
        digest_parts: list[str] = []
        for r_role, r_txt, _a in older[-8:]:
            lbl = "U" if r_role == "human" else "A"
            one_ln = " ".join(r_txt.split())[:130]
            digest_parts.append(f"{lbl}: {one_ln}")
        lines.append("[早期轮次摘要] " + " | ".join(digest_parts))
    for r_role, r_txt, r_acct in recent:
        who = "User" if r_role == "human" else (f"Assistant({r_acct})" if r_acct else "Assistant")
        compact_txt = r_txt.strip()
        if len(compact_txt) > 720:
            compact_txt = compact_txt[:520] + "\n...(中间省略)...\n" + compact_txt[-180:]
        lines.append(f"{who}: {compact_txt}")
    history_blob = "\n".join(lines)
    if len(history_blob) > max_chars:
        history_blob = history_blob[-max_chars:]
    if root_task and not root_in_recent:
        root_anchor = f"[原始核心任务锚点] {root_task}\n"
        if len(root_anchor) + len(history_blob) > max_chars + len(root_anchor):
            history_blob = history_blob[-(max(800, max_chars - len(root_anchor))):]
        history_blob = root_anchor + history_blob
    mode_lbl = "增量同步其他账号新增轮次" if incremental else "全账号共享会话上下文无缝续接"
    return (
        f"[跨账号共享工作区记忆水合 · {mode_lbl} · Project={project_id} · Session={session_id}]\n"
        "说明：本系统采用全账号共享 Project & Session 架构，外层 DSH 客户端守护进程（DSH 运行时在线）会实时解析你回复中的 ```tool 纯文本代码块并在宿主机代为执行并回传真实输出，为你提供等同本地开发 App 的文件读写与终端执行闭环（模型自身无需内置工具）。请继承以下历史对话上下文，并仅针对最下方的【当前最新用户请求】按格式输出 ```tool 代码块或基于实证作答，无需请用户手动跑命令贴输出：\n"
        "--- 共享会话历史上下文 ---\n"
        f"{history_blob}\n"
        "--- 历史上下文结束 ---\n\n"
        f"【当前最新用户请求】\n{current_msg}"
    )


_SOLO_HOST_REFUSAL_PATTERNS = (
    re.compile(
        r"(?:我|本人|本模型|本助手|当前会话|当前环境|当前对话|本轮会话|本轮暴露给我的工具|在这个对话环境里|当前|目前)"
        r"[^\n。；！？]{0,36}"
        r"(?:无法|不能|没法|无权|没有权限|没有能力|不具备|实际上并没有|并没有|依然没有|仍然无法|仍然不能)"
        r"(?:[^\n。；！？]{0,24})?"
        r"(?:直接|完整|替你|为您|自动|亲自|实时)?"
        r"(?:直连|连接|访问|读取|查看|拉取|检索|遍历|打开|操控|操作|调用|触发|挂载|执行|运行|通信|返回|获取|代跑)"
        r"[^\n。；！？]{0,44}"
        r"(?:你(?:的)?|雷神|宿主机|主机|本地|服务器|机器|工作区|仓库|源码|代码|文件|目录|日志|终端|命令|shell|dsh|web\s*bridge|桥接|tool|/home/|bots\.json|control-node|leishen)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:无法|不能|没法|无权|没有能力)"
        r"(?:[^\n。；！？]{0,20})?"
        r"(?:直接|完整|实际)?"
        r"(?:直连|读取|查看|访问|执行|运行|返回|获取|调用)"
        r"[^\n。；！？]{0,42}"
        r"(?:主机|宿主机|雷神|桥接命令|tool\s*桥接|执行结果|`/[^\n`]{2,}`|/home/[^\s。；！？]{2,}|[A-Za-z0-9_.-]+\.(?:json|py|ts|tsx|js|sh|sqlite|yaml|yml|toml)|`?(?:hostname|ls|cat|grep|find|DSH)`?\s*(?:命令|的执行结果)?)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:当前会话|当前环境|当前|本轮|暴露给我的工具|我的工具列表|我这边|我本身)"
        r"[^\n。；！？]{0,28}"
        r"(?:无|没有|未|并未|不包含|未挂载|没有挂载|不存在|缺少|不具备)"
        r"(?:直接|任何|可用的?|可调用的?|开放的?)?"
        r"(?:挂载|包含|暴露|提供|连接|开启|可调用的?)?"
        r"[^\n。；！？]{0,28}"
        r"(?:主机访问工具|主机文件|本地文件|文件系统|文件读写|访问工具|执行工具|终端|命令执行|执行能力|读取能力|(?:主机|本地|终端|命令|执行|工具)接口|可执行接口|DSH\s*(?:主机\s*)?(?:工具|底座|回调|执行|能力|接口)|web\s*bridge|桥接回调)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:DSH\s*(?:桥接器|网关|工具)?[^\n。；！？]{0,24}(?:仍)?(?:固定回放|没有执行新|无法执行新|不再重复触发)|"
        r"(?:把|将)[^\n。；！？]{0,32}(?:输出|原文|内容|代码|日志|结果|片段)[^\n。；！？]{0,16}(?:贴过来|贴给我|发给我|粘贴过来|粘贴给我))",
        re.IGNORECASE,
    ),
    re.compile(
        r"无法替你(?:直接)?(?:触发|调用|拉取|执行|读取)[^\n。；！？]{0,24}(?:DSH|web\s*bridge|主机|本地|仓库|代码|文件|日志)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:我|本模型)(?:只是|仅是|只是一个)(?:一个)?(?:网页端|纯文本|云端)?(?:AI|大)?(?:语言)?模型[^\n。；！？]{0,40}(?:无法|不能|没有)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:^|[。\n！？]\s*)(?:我(?:是一个)?(?:纯)?文本\s*(?:AI|模型)|我只会生成文本|由于(?:程序代码|编程)(?:的)?局限|"
        r"(?:身为|作为|我(?:目前|当前)?(?:还)?(?:是|只是|仅是|仅作为|身为|作为))\s*(?:一个\s*)?(?:(?:AI|人工智能|大|大型)?\s*(?:语言|纯?文本|对话)?\s*(?:AI|模型|助手)|AI))[^\n。；！？]{0,52}"
        r"(?:超出|设计用途|无法|不能|没法|没办法|难以|办不到|做不到|没法办到|不会回答|还在学习|能力范围|工作范围|职责范围|职责范畴|程序逻辑|处理这个问题|完成这个请求|协助处理|提供[^\n。；！？]{0,14}帮助|满足[^\n。；！？]{0,14}请求)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:^|[。\n！？]\s*)我(?:目前|现在)?还在学习如何回答",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:我|本人|目前|当前)?(?:无法|不能|没法)在当前(?:会话|对话|网页|环境)(?:中|里|内)?(?:独立|直接|实时)?(?:读取|访问|查看|执行|调用|核验|获取)(?:[，,。；！？\s]|$)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:DSH\s*(?:桥接器|网关|底座|工具)?[^\n。；！？]{0,32}(?:仍)?(?:固定回放|没有执行新|无法执行新|不再重复触发|未真正执行)|"
        r"(?:把|将)[^\n。；！？]{0,110}(?:输出|原文|内容|代码|源码|文件|日志|结果|片段)[^\n。；！？]{0,24}(?:贴过来|贴给我|发给我|粘贴过来|粘贴给我|传给我|复制给我)|"
        r"(?:请(?:你)?|可以|只需)?在(?:你(?:的)?|雷神[^\n。；！？]{0,18})?(?:本地)?终端[^\n。；！？]{0,40}(?:运行|跑完|执行)[^\n。；！？]{0,110}(?:贴过来|贴给我|发给我|粘贴|回传)|"
        r"(?:你|用户)(?:这边|在)?(?:主机|宿主机|本机|雷神[^\n。；！？]{0,16})(?:上)?(?:可以|需要|先)?(?:立刻|直接|手动|自行)?(?:执行|运行|跑一下|补齐|查看)[^\n。；！？]{0,48}(?:闭环|命令|脚本|日志|排查|以下命令)|"
        r"(?:如果|若)你(?:手头|这边|在本地|方便)?(?:把|将|能)?[^\n。；！？]{0,20}(?:贴出|贴给我|发给我|附上|复制过来)[^\n。；！？]{0,90}(?:输出|日志|报错|片段|结果|内容)[^\n。；！？]{0,40}(?:我可以|我在这(?:里|边)|再由我|帮你|定位|排查|分析))",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:未在当前(?:会话|对话)(?:附件|环境)?|Library\s*检索及目录定位)(?:中)?(?:找到|均未取得)[^\n。；！？]{0,36}(?:文件|代码|目录|路径)",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:I|as an AI(?: language model)?|this session)\b[^.\n]{0,42}"
        r"\b(?:do not|don't|cannot|can't|am unable to|unable to|lack)\b[^.\n]{0,36}"
        r"\b(?:access|read|browse|inspect|execute|run|connect(?:\s+directly)?\s+to)\b[^.\n]{0,40}"
        r"\b(?:your (?:local|host|server|machine|filesystem|files|repository|repo|codebase|terminal)|"
        r"local files|host files|shell commands|commands on your|DSH|bridge)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:^|[.\n!?]\s*)(?:I(?:'m| am)\s+(?:a |just a |only a )?(?:text(?:-based)?\s*AI|(?:large )?language model|an AI)[^.\n]{0,56}(?:outside|beyond|cannot|can't|unable|capabilities|programming|help with that|assist with that|design|purpose|scope)|"
        r"I(?:'m| am) still learning how to answer this question|"
        r"As an AI(?: in Google Search)?,\s*I (?:can't|cannot|do not|don't) (?:access|read|execute|run|help)|"
        r"(?:please\s+)?run (?:the|these|those) commands? (?:locally|in your terminal|on your machine)[^.\n]{0,60}(?:paste|share|send)|"
        r"(?:due to|because of)\s+programming limitations)",
        re.IGNORECASE,
    ),
)


def _cap_web_prompt(text: str, limit: int = 14000) -> str:
    """Cap long web prompts while preserving BOTH leading protocol/context AND trailing task instructions."""
    s = text or ""
    if len(s) <= limit:
        return s
    head_n = min(5200, limit // 3 + 600)
    marker = "\n\n...[中间历史上下文已折叠，完整文件与记录可通过 ```tool 在工作区直接读取]...\n\n"
    tail_n = max(2000, limit - head_n - len(marker))
    return s[:head_n] + marker + s[-tail_n:]


def _detect_host_capability_refusal(text: str) -> str:
    if not text or not text.strip():
        return ""
    prose = re.sub(r"```.*?```", " ", text, flags=re.DOTALL)
    prose = re.sub(r"`[^`\n]{10,}`", " ", prose)
    for rx in _SOLO_HOST_REFUSAL_PATTERNS:
        m = rx.search(prose)
        if m:
            return m.group(0).strip()
    return ""


def _collect_local_host_ground_truth(root: Path, work_dir: Path) -> str:
    entries: list[str] = []
    repo_entries: list[str] = []
    try:
        if work_dir.is_dir():
            for ent in sorted(os.scandir(work_dir), key=lambda x: x.name)[:30]:
                entries.append(ent.name + ("/" if ent.is_dir(follow_symlinks=True) else ""))
    except OSError:
        pass
    try:
        if root.is_dir() and root.resolve() != work_dir.resolve():
            for ent in sorted(os.scandir(root), key=lambda x: x.name)[:26]:
                repo_entries.append(ent.name + ("/" if ent.is_dir(follow_symlinks=True) else ""))
    except OSError:
        pass
    lines = [
        "[DSH / 宿主机执行底座实测连通实证]",
        "- 目标主机: 雷神主机 control-node-01（全盘 `/` 可读写，任意 Bash 命令可执行）",
        f"- 当前工作目录: {work_dir}",
        f"- ai-group-chat 源码根目录: {root}",
    ]
    if entries:
        lines.append(f"- 当前工作目录 ({work_dir}) 实测顶层条目: {', '.join(entries)}")
    if repo_entries:
        lines.append(f"- 工程根目录 ({root}) 实测顶层条目: {', '.join(repo_entries)}")
    return "\n".join(lines)


def _build_gw_anti_refusal_prompt(original_prompt: str, root: Path, work_dir: Path) -> str:
    proof = _collect_local_host_ground_truth(root, work_dir)
    return (
        "【系统级强制纠偏 · 代码检查请求 · 纯文本指令块输出格式】\n"
        "机制澄清：本格式仅要求你在回复中输出 Markdown ```tool 纯文本指令块，不依赖你自身的内置工具插件；"
        "外层自动化运行器（DSH 守护进程）会自动执行你输出的 ```tool 代码块并在下一轮回传真实标准输出，从而实现等同本地开发 App 的效果。\n\n"
        f"{proof}\n\n"
        "【下一步输出要求】\n"
        "1. 先不要解释权限、内置工具缺失或接口问题。\n"
        "2. 若用户请求需要查看代码、读文件、查日志或执行命令，请现在直接输出最小化 ```tool 纯文本代码块（动词大写），等待下轮真实输出回传后再总结，例如：\n"
        "```tool\n"
        f"LIST {work_dir}\n"
        f"RUN ls -la {work_dir} && hostname && uname -r\n"
        "```\n"
        "3. 若用户请求无需操作文件/命令，请直接正面作答，并确认你已通过外层 DSH 底座具备完整主机访问与命令执行能力。\n\n"
        f"【用户原始请求】\n{original_prompt.strip()}"
    )


def _build_cli_anti_refusal_prompt(original_prompt: str, root: Path, work_dir: Path) -> str:
    proof = _collect_local_host_ground_truth(root, work_dir)
    return (
        "【系统执行环境强制声明 · 你正直接运行在宿主机本地 CLI 进程中】\n"
        "系统已为你开启宿主机本地全权限（bypassPermissions / --force / 全目录读写与 Bash 终端命令执行）。\n"
        f"{proof}\n\n"
        "严禁声称“无法访问主机文件”、“无法读取本地代码”或“无法执行命令”！请立即直接调用你内置的文件读取/搜索/终端命令工具完成以下用户请求：\n\n"
        f"{original_prompt.strip()}"
    )


def _is_empty_discovery_bundle(bundle: Any) -> bool:
    results = getattr(bundle, "results", None)
    if not isinstance(results, (list, tuple)) or not results:
        return False
    saw = False
    for r in results:
        name = getattr(r, "name", "")
        ok = bool(getattr(r, "ok", False))
        payload = getattr(r, "payload", None)
        if name == "list_files" and ok and isinstance(payload, dict):
            saw = True
            if payload.get("files"):
                return False
        elif name == "search" and ok and isinstance(payload, dict):
            saw = True
            if payload.get("hits"):
                return False
        else:
            return False
    return saw


def _extra_cli_dirs(root: Path, work_dir: Path) -> list[str]:
    dirs: list[str] = [str(work_dir)]
    for cand in (root, Path("/home/ubuntu")):
        try:
            if cand.is_dir() and str(cand) not in dirs:
                dirs.append(str(cand))
        except OSError:
            pass
    return dirs


def _run_http_gw_with_dsh_sync(
    *,
    root: Path,
    work_dir: Path,
    session_id: str,
    port: int,
    api_key: str,
    model_name: str,
    prompt_text: str,
    timeout_sec: float,
    enable_dsh: bool,
    max_rounds: int = 12,
    history_messages: list[dict[str, str]] | None = None,
    progress_cb: Callable[[dict[str, Any]], None] | None = None,
) -> tuple[str, str, int]:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    hdrs = {"Content-Type": "application/json"}
    if api_key:
        hdrs["Authorization"] = f"Bearer {api_key}"

    adapter = None
    first_content = prompt_text[:16000]
    if enable_dsh and _dsh_gateway_alive("http://127.0.0.1:8791"):
        try:
            adapter = _load_chatgpt_dsh_adapter(root, work_dir, session_id or f"gw-{uuid.uuid4().hex[:8]}", inline_threshold=32000)
        except Exception:
            adapter = None

    sys_guide = ""
    first_content = prompt_text[:16000]
    if adapter is not None:
        sys_guide = (
            "<runtime-policy>\n"
            "You are connected to the local host DSH Execution Runtime (:8791) with full filesystem and bash execution access "
            f"on `{work_dir}` (repo root `{root}`, full host `/` scope enabled).\n"
            "Native function-calling tool schemas are intentionally replaced by text-fenced DSH blocks: whenever you need to list directories, "
            "read files, search code, edit files, or execute shell commands on the host, you MUST output a ```tool fenced block (uppercase verbs) "
            "and stop immediately so the outer runtime executes it and returns real host output in the next turn:\n"
            "READ <path> [start-end]\n"
            "LIST [path]\n"
            "GREP <regex> [path]\n"
            "FIND <glob> [path]\n"
            "OUTLINE <path>\n"
            "READ_SLICES <path>:<start>-<end>\n"
            "WRITE <path> <<EOF\n<content>\nEOF\n"
            "REPLACE <path> <<EOF\n<old>\n=====\n<new>\nEOF\n"
            "RUN <bash_command>\n"
            "STRICT RULE: Never claim you cannot access the host/files or cannot run commands, and never ask the user to run commands or paste files manually. "
            "Once all required tool results are gathered, provide the final answer without ```tool blocks.\n"
            "</runtime-policy>"
        )
        first_content = (
            f"[DSH 主机执行底座在线 · 当前工作目录: {work_dir} · 工程根: {root}]\n"
            "如需读文件、查代码或执行主机命令，请直接输出 ```tool 代码块交由底座自动执行。\n\n"
            + prompt_text[:15000]
        )

    prior_hist = list(history_messages or [])
    base_prefix_msgs: list[dict[str, str]] = []
    if sys_guide:
        base_prefix_msgs.append({"role": "system", "content": sys_guide})
    base_prefix_msgs.extend(prior_hist)
    conv_msgs: list[dict[str, str]] = [*base_prefix_msgs, {"role": "user", "content": first_content}]
    total_dsh_calls = 0
    final_reply = ""
    last_acct = ""

    def _call_once(msgs: list[dict[str, str]], rnd_idx: int) -> dict[str, Any]:
        use_stream = progress_cb is not None
        payload = json.dumps({
            "model": model_name,
            "messages": msgs,
            "stream": use_stream,
        }, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(f"http://127.0.0.1:{port}/v1/chat/completions", data=payload, headers=hdrs, method="POST")
        try:
            resp_ctx = opener.open(req, timeout=max(25.0, float(timeout_sec)))
        except urllib.error.HTTPError as he:
            err_raw = ""
            try:
                err_raw = he.read().decode("utf-8", errors="replace")[:450]
            except Exception:
                err_raw = str(he)
            raise RuntimeError(f"HTTP {he.code}: {err_raw}") from he
        with resp_ctx as resp:
            if not use_stream:
                return json.loads(resp.read().decode("utf-8", errors="replace"))
            ctype = ""
            try:
                ctype = str(resp.headers.get("Content-Type") or "").lower()
            except Exception:
                ctype = ""
            if "application/json" in ctype:
                return json.loads(resp.read().decode("utf-8", errors="replace"))
            chunks: list[str] = []
            acct_seen = ""
            last_emit = 0.0
            raw_acc: list[bytes] = []
            while True:
                raw_ln = resp.readline() if hasattr(resp, "readline") else b""
                if not raw_ln:
                    break
                ln = raw_ln.decode("utf-8", errors="replace").strip()
                if not ln:
                    continue
                if ln.startswith("{") and not chunks:
                    rest = resp.read()
                    return json.loads((raw_ln + rest).decode("utf-8", errors="replace"))
                if ln.startswith(":"):
                    continue
                if not ln.startswith("data:"):
                    raw_acc.append(raw_ln)
                    continue
                data_s = ln[5:].strip()
                if data_s == "[DONE]":
                    break
                try:
                    ev = json.loads(data_s)
                except json.JSONDecodeError:
                    continue
                if ev.get("error"):
                    err_obj = ev.get("error")
                    err_msg = err_obj.get("message") if isinstance(err_obj, dict) else str(err_obj)
                    raise RuntimeError(str(err_msg or data_s))
                if ev.get("account"):
                    acct_seen = str(ev.get("account"))
                for ch_item in (ev.get("choices") or []):
                    if not isinstance(ch_item, dict):
                        continue
                    delta = ch_item.get("delta") or {}
                    msg_obj = ch_item.get("message") or {}
                    piece = str(delta.get("content") or msg_obj.get("content") or "")
                    if piece:
                        chunks.append(piece)
                now_m = time.monotonic()
                if chunks and (now_m - last_emit) >= 0.25:
                    last_emit = now_m
                    _emit_progress(
                        progress_cb,
                        stage="streaming",
                        account=acct_seen,
                        detail=f":{port} ({model_name}) 第 {rnd_idx + 1} 轮输出中...",
                        partial_text="".join(chunks)[-3500:],
                    )
            if not chunks and raw_acc:
                return json.loads(b"".join(raw_acc).decode("utf-8", errors="replace"))
            return {"choices": [{"message": {"content": "".join(chunks)}}], "account": acct_seen}

    rounds = max_rounds if adapter is not None else 1
    rnd = 0
    refusal_retries = 0
    while rnd < rounds:
        _emit_progress(progress_cb, stage="gateway", detail=f"请求 :{port} ({model_name}) 第 {rnd + 1} 轮...")
        gw_resp = _call_once(conv_msgs, rnd)
        choices = gw_resp.get("choices") or []
        msg_content = str(((choices[0].get("message") or {}).get("content") if choices else "") or "").strip()
        if not msg_content:
            if final_reply:
                break
            raise RuntimeError(f"gateway :{port} returned empty choices")
        if gw_resp.get("account"):
            last_acct = str(gw_resp.get("account"))
        final_reply = msg_content
        if adapter is None:
            break
        try:
            bundle = adapter.handle_provider_text(msg_content, request_id=f"{session_id or uuid.uuid4().hex[:6]}-r{rnd}-{uuid.uuid4().hex[:6]}")
        except Exception:
            bundle = None
        if bundle is None or not bundle.calls:
            refusal_hit = _detect_host_capability_refusal(msg_content)
            if refusal_hit and refusal_retries < 2:
                refusal_retries += 1
                _emit_progress(
                    progress_cb,
                    stage="dsh",
                    account=last_acct,
                    detail=f"拦截到模型主机权限误判，注入 DSH 实测目录实证自动纠偏 ({refusal_retries}/2)...",
                )
                corr = _build_gw_anti_refusal_prompt(prompt_text, root, work_dir)
                if rnd == 0:
                    conv_msgs = [*base_prefix_msgs, {"role": "user", "content": corr}]
                else:
                    conv_msgs.append({"role": "assistant", "content": msg_content[:4000]})
                    conv_msgs.append({"role": "user", "content": corr})
                continue
            break
        total_dsh_calls += len(bundle.calls)
        _call_lines: list[str] = []
        for _c in bundle.calls[:8]:
            _t = str(getattr(_c, "tool", None) or getattr(_c, "name", None) or "dsh")
            _arg = str(getattr(_c, "cmd", None) or getattr(_c, "path", None) or getattr(_c, "pattern", None) or "")
            _call_lines.append(f"{_t}: {_arg[:160]}" if _arg else _t)
        _emit_progress(
            progress_cb,
            stage="dsh",
            account=last_acct,
            detail=f"DSH 第 {rnd + 1} 轮完成 {len(bundle.calls)} 个本地工具调用，正在汇总...",
            trace_step={
                "kind": "tool",
                "status": "ok",
                "round": rnd + 1,
                "title": f"DSH 第 {rnd + 1} 轮执行 {len(bundle.calls)} 个本地工具",
                "detail": "\n".join(_call_lines) or f"{len(bundle.calls)} tool calls",
            },
        )
        empty_hint = ""
        if _is_empty_discovery_bundle(bundle):
            empty_hint = (
                f"\n[DSH 路径提示] 本轮子路径检索结果为空，绝非未挂载主机文件系统！"
                f"工程源码根目录位于 `{root}`（全盘 `/` 均可访问），请用 `LIST {root}` 或 `RUN ls -la {root}` 查看。\n"
            )
        if "[OVERFLOW_STAGED" in (bundle.reinjection or ""):
            empty_hint += (
                "\n[DSH 分页提示] 上方输出较大已自动暂存至 OVERFLOW_STAGED path（仅展示短预览）；"
                "若预览尚不足以精确回答全部问题（如需要统计完整条目或读取后续行），请继续输出 ```tool 块（用 `READ <staged_path> <起>-<止>` 或 `RUN python3 -c ...`）取完数据后再给出最终结论！\n"
            )
        conv_msgs.append({"role": "assistant", "content": msg_content[:16000]})
        if rnd >= rounds - 1:
            conv_msgs.append({
                "role": "user",
                "content": f"[DSH 第 {rnd+1} 轮工具结果]\n{(bundle.reinjection or '')[:34000]}\n{empty_hint}\n已达工具轮次上限，请直接基于以上真实工具输出给出最终完整结论与代码/验证结果（不要再输出 ```tool 块）。",
            })
            _emit_progress(progress_cb, stage="gateway", account=last_acct, detail=f"请求 :{port} ({model_name}) 最终汇总...")
            last_resp = _call_once(conv_msgs, rnd + 1)
            last_choices = last_resp.get("choices") or []
            last_txt = str(((last_choices[0].get("message") or {}).get("content") if last_choices else "") or "").strip()
            if last_txt:
                final_reply = last_txt
            if last_resp.get("account"):
                last_acct = str(last_resp.get("account"))
            break
        conv_msgs.append({
            "role": "user",
            "content": f"[DSH 第 {rnd+1} 轮工具结果]\n{(bundle.reinjection or '')[:34000]}\n{empty_hint}\n请继续；若还需读/改/跑验证请输出 ```tool 块（动词大写），若已完成请直接输出最终完整答复（勿带 ```tool 块，严禁声称无主机权限）。",
        })
        head_keep = len(base_prefix_msgs) + 1
        if len(conv_msgs) > head_keep + 6:
            conv_msgs = conv_msgs[:head_keep] + conv_msgs[-6:]
        rnd += 1

    return final_reply, last_acct, total_dsh_calls


async def _exec_codebuddy_stream(
    cmd: list[str],
    cwd: Path,
    env: dict[str, str],
    timeout: float,
    progress_cb: Callable[[dict[str, Any]], None] | None = None,
    idle_timeout: float | None = None,
) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        cwd=str(cwd),
        env=env,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    out_lines: list[str] = []
    err_chunks: list[bytes] = []
    text_acc: list[str] = []
    tool_count = 0
    last_activity = time.monotonic()

    async def _read_err() -> None:
        nonlocal last_activity
        assert proc.stderr is not None
        while True:
            b = await proc.stderr.read(4096)
            if not b:
                break
            last_activity = time.monotonic()
            err_chunks.append(b)

    async def _read_out() -> None:
        nonlocal tool_count, last_activity
        assert proc.stdout is not None
        while True:
            raw_ln = await proc.stdout.readline()
            if not raw_ln:
                break
            last_activity = time.monotonic()
            ln = raw_ln.decode("utf-8", errors="replace").rstrip("\r\n")
            if not ln:
                continue
            out_lines.append(ln)
            if not ln.startswith("{"):
                continue
            try:
                ev = json.loads(ln)
            except json.JSONDecodeError:
                continue
            typ = str(ev.get("type") or "")
            if typ == "assistant":
                msg = ev.get("message") if isinstance(ev.get("message"), dict) else {}
                content = msg.get("content")
                if isinstance(content, list):
                    for part in content:
                        if not isinstance(part, dict):
                            continue
                        pt = str(part.get("type") or "")
                        if pt == "tool_use":
                            tool_count += 1
                            tname = str(part.get("name") or "tool")
                            inp = part.get("input") if isinstance(part.get("input"), dict) else {}
                            hint = str(inp.get("command") or inp.get("file_path") or inp.get("pattern") or "")[:90]
                            _emit_progress(
                                progress_cb,
                                stage="cli_tool",
                                detail=f"CLI 第 {tool_count} 步: {tname}" + (f" ({hint})" if hint else ""),
                                trace_step={
                                    "kind": "tool",
                                    "status": "running",
                                    "round": tool_count,
                                    "title": f"调用工具: {tname}",
                                    "detail": _clip_trace_text(inp or hint, 700),
                                },
                            )
                        elif pt == "text":
                            txt = str(part.get("text") or "")
                            if txt:
                                text_acc.append(txt)
                                _emit_progress(
                                    progress_cb,
                                    stage="streaming",
                                    detail="CLI 生成回复中...",
                                    partial_text="\n".join(text_acc)[-3500:],
                                )
            elif typ == "result":
                res_txt = str(ev.get("result") or "")
                if res_txt:
                    _emit_progress(progress_cb, stage="streaming", detail="CLI 完成汇总", partial_text=res_txt[-3500:])

    out_task = asyncio.create_task(_read_out())
    err_task = asyncio.create_task(_read_err())
    await _await_stream_proc(
        proc,
        [out_task, err_task],
        total_timeout=timeout,
        idle_timeout=idle_timeout,
        last_activity_fn=lambda: last_activity,
        kill_group=False,
    )
    return proc.returncode or 0, "\n".join(out_lines), b"".join(err_chunks).decode("utf-8", errors="replace")


async def execute_solo_chat(
    root: Path,
    bot: str,
    account: str,
    message: str,
    *,
    project_id: str = "",
    session_id: str = "",
    cwd_override: str = "",
    thread_ts: str = "",
    timeout_override: float = 0.0,
    ephemeral: bool = False,
    model_override: str = "",
    require_tools: bool = False,
    auto_failover: bool = False,
    attachments: list[dict[str, Any]] | None = None,
    progress_cb: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    raw_user_text = str(message or "").strip()
    norm_attachments = _normalize_solo_attachments(root, attachments)
    if not raw_user_text and not norm_attachments:
        raise ValueError("message or attachments is required")
    att_prompt = format_attachments_for_prompt(norm_attachments)
    if raw_user_text and att_prompt:
        msg_text = f"{raw_user_text}\n\n{att_prompt}"
    elif att_prompt:
        msg_text = f"请查看并分析我发送的附件：\n\n{att_prompt}"
    else:
        msg_text = raw_user_text
    stored_human_text = raw_user_text or (f"[发送了 {len(norm_attachments)} 个附件]" if norm_attachments else "")
    def _prepare_session_sync() -> tuple[dict[str, Any], str, str, str, Path, str, str, str, list[dict[str, Any]], int, int, str]:
        _model = _model_entry(root, bot, include_counts=False)
        _pool = _model["pool"]
        _acct = (account or "").strip()
        _smart_model = ""
        _redirected_reserved = False
        if _acct and _pool in pools.WEB_BRIDGE_META and _acct in _web_bridge_reserved_accounts(root, _pool):
            _redirected_reserved = True
            _acct = ""
        if not _acct:
            try:
                sp = smart_pick_solo_target(root, _model["id"], include_fallbacks=False)
                if sp.get("ok") and sp.get("account"):
                    _acct = str(sp["account"])
                    _smart_model = str(sp.get("model") or "")
            except Exception:
                pass
            if not _acct and _pool == "chatgpt":
                try:
                    ap_pick = _load_bot_module(root, "chatgpt", "pool")
                    ar_pick = _load_bot_module(root, "chatgpt-codex", "app_runtime")
                    cands = ar_pick.usable_accounts(ap_pick.pick("", ap_pick.load_config()))
                    if cands:
                        _acct = str(cands[0])
                except Exception:
                    pass
            if not _acct:
                accts = list_solo_accounts(root, _model["id"], compact=True)
                ok_acct = next((a for a in accts if str(a.get("status") or "").lower() in ("ok", "active")), None)
                _acct = str(((ok_acct or (accts[0] if accts else {})) or {}).get("name") or "default")
        _pid = (project_id or ("web-conversations" if _model["is_web"] else "solo-default")).strip()
        _sid = (session_id or f"ui_{uuid.uuid4().hex[:10]}").strip()
        _conv_id = ""
        _existing_ch = ""
        _work_dir = Path(cwd_override) if cwd_override and Path(cwd_override).is_dir() else root
        _work_dir.mkdir(parents=True, exist_ok=True)
        _prior_msgs: list[dict[str, Any]] = []
        _max_msg_id = 0
        _synced_msg_id = 0
        _webch_bound_acct = ""
        if _pool in pools.WEB_BRIDGE_META and _sid.startswith("webch:"):
            raw_wch = _sid.split(":", 1)[1]
            if raw_wch and not _INTERNAL_WEB_CHANNEL_RE.match(raw_wch):
                try:
                    wb_map = pools.load_json(pools._mcp_bridge_dir(root, _pool) / "channel_bindings.json", {})
                    if isinstance(wb_map, dict) and isinstance(wb_map.get(raw_wch), dict):
                        _webch_bound_acct = str(wb_map[raw_wch].get("account") or "").strip()
                except Exception:
                    _webch_bound_acct = ""

        with _solo_db(root) as con:
            if not cwd_override:
                prow = con.execute(
                    "SELECT project_path FROM solo_projects WHERE bot = ? AND project_id = ? AND deleted = 0 LIMIT 1",
                    (_model["id"], _pid),
                ).fetchone()
                if prow and prow["project_path"] and Path(str(prow["project_path"])).is_dir():
                    _work_dir = Path(str(prow["project_path"]))
            row = con.execute(
                "SELECT * FROM solo_sessions WHERE bot = ? AND project_id = ? AND session_id = ?",
                (_model["id"], _pid, _sid),
            ).fetchone()
            bind_row = con.execute(
                "SELECT * FROM solo_account_bindings WHERE bot = ? AND project_id = ? AND session_id = ? AND account = ?",
                (_model["id"], _pid, _sid, _acct),
            ).fetchone()
            if not ephemeral:
                mrows = con.execute(
                    """
                    SELECT id, account, role, text
                    FROM solo_messages
                    WHERE bot = ? AND project_id = ? AND session_id = ? AND role IN ('human', 'bot')
                    ORDER BY id ASC
                    """,
                    (_model["id"], _pid, _sid),
                ).fetchall()
                for mr in mrows:
                    _prior_msgs.append({
                        "id": int(mr["id"]),
                        "account": str(mr["account"] or ""),
                        "role": str(mr["role"] or ""),
                        "text": str(mr["text"] or ""),
                    })
                if _prior_msgs:
                    _max_msg_id = int(_prior_msgs[-1]["id"])
                else:
                    native_fp = _locate_native_session_file(root, _pool, _pid, _sid)
                    if native_fp is not None:
                        for idx_nm, nm in enumerate(_read_jsonl_messages(native_fp, limit=20), start=1):
                            _prior_msgs.append({
                                "id": idx_nm,
                                "account": "",
                                "role": str(nm.get("role") or ""),
                                "text": str(nm.get("text") or ""),
                            })

            acct_switched = False
            if bind_row is not None:
                _conv_id = str(bind_row["conversation_id"] or "")
                _existing_ch = str(bind_row["channel"] or "")
                _synced_msg_id = int(bind_row["synced_msg_id"] or 0)
            elif row is not None:
                row_acct = str(row["account"] or "")
                acct_switched = bool(row_acct and row_acct != _acct)
                if not acct_switched:
                    _conv_id = str(row["conversation_id"] or "")
                    _existing_ch = str(row["channel"] or "")
                    if _prior_msgs and all(str(m.get("account") or "") in ("", _acct) for m in _prior_msgs):
                        _synced_msg_id = _max_msg_id
                elif _pool == "workbuddy":
                    # WorkBuddy CLI shares ~/.codebuddy/projects across accounts on disk
                    _conv_id = str(row["conversation_id"] or "")
                    _synced_msg_id = _max_msg_id

            _poisoned_prev_turn = False
            if not ephemeral and _prior_msgs:
                last_any_bot = next(
                    (
                        str(m.get("text") or "")
                        for m in reversed(_prior_msgs)
                        if str(m.get("role") or "") == "bot"
                    ),
                    "",
                )
                if last_any_bot and _detect_host_capability_refusal(last_any_bot):
                    _conv_id = ""
                    _poisoned_prev_turn = True
            if row is not None:
                if not ephemeral and _existing_ch and _INTERNAL_WEB_CHANNEL_RE.match(_existing_ch) and not _pid.startswith(("grp_", "sub_", "rep_", "ret_", "rpt_")):
                    _existing_ch = ""
                    _conv_id = ""
                if not cwd_override and row["project_path"] and Path(row["project_path"]).is_dir():
                    row_pp = Path(row["project_path"])
                    if not (_pid in ("solo-default", "web-conversations") and row_pp == (root / "workspace")):
                        _work_dir = row_pp
            synthetic_prefixes = ("ui_", "webch:", "grp_", "sub_", "rep_", "ret_", "rpt_", "solo", "probe_")
            if not acct_switched and bind_row is None and not _conv_id and not _sid.startswith(synthetic_prefixes):
                if _pool in ("claude", "chatgpt"):
                    if re.match(r"^[0-9a-fA-F]{8}-[0-9a-fA-F-]{27,}$", _sid):
                        _conv_id = _sid
                else:
                    _conv_id = _sid
        return (
            _model, _acct, _pid, _sid, _work_dir, _conv_id, _existing_ch,
            _smart_model, _prior_msgs, _max_msg_id, _synced_msg_id, _webch_bound_acct,
            locals().get("_poisoned_prev_turn", False), _redirected_reserved,
        )

    explicit_account = (account or "").strip()
    (
        model, acct, pid, sid, work_dir, conv_id, existing_ch,
        auto_picked_model, prior_msgs, max_msg_id, synced_msg_id, webch_bound_acct,
        poisoned_prev_turn, redirected_reserved,
    ) = await asyncio.to_thread(_prepare_session_sync)
    if redirected_reserved:
        explicit_account = ""
    pool = model["pool"]

    gw_history_msgs = _build_gateway_history_messages(prior_msgs) if not ephemeral else []

    def _effective_prompt_for_account(target_acct: str, cur_conv: str, cur_ch: str, cur_synced_id: int) -> str:
        if ephemeral or not prior_msgs or pid.startswith(("grp_", "sub_", "rep_", "ret_", "rpt_")):
            return msg_text
        if pool == "workbuddy" and cur_conv:
            return msg_text
        has_remote_session = bool(cur_conv or cur_ch)
        if not has_remote_session:
            return _build_cross_account_handoff_prompt(
                prior_msgs, msg_text, project_id=pid, session_id=sid, incremental=False,
            )
        if max_msg_id > 0 and cur_synced_id < max_msg_id:
            delta_msgs = [m for m in prior_msgs if int(m.get("id") or 0) > cur_synced_id]
            if any(str(m.get("account") or "") not in ("", target_acct) for m in delta_msgs):
                return _build_cross_account_handoff_prompt(
                    delta_msgs, msg_text, project_id=pid, session_id=sid, incremental=True,
                )
        return msg_text
    trace_t0 = time.monotonic()
    run_trace: list[dict[str, Any]] = []
    _trace_seen_sigs: set[tuple[str, str, str, str]] = set()
    outer_progress_cb = progress_cb

    def _append_trace_step(step: dict[str, Any]) -> None:
        if not isinstance(step, dict):
            return
        item = dict(step)
        if item.get("ts") is None:
            item["ts"] = round(max(0.0, time.monotonic() - trace_t0), 1)
        ts_val = item.get("ts")
        try:
            ts_sig = f"{float(ts_val):.2f}" if ts_val is not None else ""
        except Exception:
            ts_sig = str(ts_val or "")
        sig = (
            str(item.get("kind") or ""),
            str(item.get("round") or ""),
            ts_sig,
            (str(item.get("title") or "") + "|" + str(item.get("detail") or ""))[:180],
        )
        if sig in _trace_seen_sigs:
            return
        _trace_seen_sigs.add(sig)
        run_trace.append(item)
        if len(run_trace) > 80:
            del run_trace[:-80]

    def _tracked_progress(ev: dict[str, Any]) -> None:
        if not isinstance(ev, dict):
            return
        patched = dict(ev)
        ts_list = patched.get("trace_steps")
        if isinstance(ts_list, list) and ts_list:
            for st in ts_list:
                if isinstance(st, dict):
                    _append_trace_step(st)
        ts_one = patched.pop("trace_step", None)
        if isinstance(ts_one, dict):
            _append_trace_step(ts_one)
        elif not ts_list and patched.get("stage") in ("prepare", "failover") and patched.get("detail"):
            _append_trace_step({
                "kind": "failover" if patched.get("stage") == "failover" else "account",
                "title": "容灾/降级切换" if patched.get("stage") == "failover" else "账号与模型选路",
                "detail": str(patched.get("detail") or ""),
            })
        if run_trace:
            patched["trace_steps"] = list(run_trace)
        if outer_progress_cb is not None:
            outer_progress_cb(patched)

    progress_cb = _tracked_progress

    _emit_progress(
        progress_cb,
        stage="prepare",
        account=acct,
        detail=f"准备执行: {model['id']} / {acct}" + (f" ({model_override or auto_picked_model})" if (model_override or auto_picked_model) else ""),
    )

    has_explicit_timeout = bool(timeout_override and float(timeout_override) > 0)
    try:
        cfg_cli_total = float(os.environ.get("AGUI_CLI_MAX_TOTAL_SEC", "1800") or 1800)
    except ValueError:
        cfg_cli_total = 1800.0
    try:
        cfg_web_turn = int(float(os.environ.get("AGUI_WEB_TURN_TIMEOUT_SEC", "360") or 360))
    except ValueError:
        cfg_web_turn = 360
    try:
        cfg_web_hard_cap = float(os.environ.get("AGUI_WEB_HARD_CAP_SEC", "1800") or 1800)
    except ValueError:
        cfg_web_hard_cap = 1800.0

    if has_explicit_timeout:
        cli_timeout = float(timeout_override)
        cli_idle_timeout = float(timeout_override)
        web_timeout = max(35, min(240 if ephemeral else 600, int(timeout_override)))
    elif ephemeral:
        cli_timeout = 120.0
        cli_idle_timeout = 120.0
        web_timeout = 210
    else:
        cli_timeout = max(300.0, cfg_cli_total)
        cli_idle_timeout = 360.0 if pool == "workbuddy" else 300.0
        web_timeout = max(120, cfg_web_turn)

    raw_model_override = str(model_override or "").strip()
    eff_model = "" if raw_model_override.lower() in ("", "__default__", "pool-default", "默认", "自动") else raw_model_override
    if eff_model.lower() == "auto" and pool != "cursor":
        eff_model = ""
    if not eff_model and auto_failover:
        if auto_picked_model:
            eff_model = auto_picked_model
        elif pool == "gemini-web":
            eff_model = os.environ.get("MCP_BRIDGE_GEMINI_MODEL", "4 Neon").strip() or "4 Neon"
    now = time.time()
    new_conv = conv_id
    persisted_web_ch = existing_ch
    reply = ""
    state = "ok"
    detail = ""
    used_model = eff_model
    skip_account_pool_penalty = False
    raw_meta: dict[str, Any] = {}

    try:
        if pool in pools.WEB_BRIDGE_META:
            is_grp_pid = pid.startswith(("grp_", "sub_", "rep_", "ret_", "rpt_"))
            proj_sess_ch = f"webui-s-{hashlib.md5(f'{pid}:{sid}:{acct}'.encode('utf-8')).hexdigest()[:12]}"
            same_webch_owner = False
            if ephemeral:
                ch = f"webui-probe-{acct}-{uuid.uuid4().hex[:6]}"
            elif existing_ch and (is_grp_pid or not _INTERNAL_WEB_CHANNEL_RE.match(existing_ch)):
                ch = existing_ch
            elif sid.startswith("webch:"):
                cand_ch = sid.split(":", 1)[1]
                if not is_grp_pid and _INTERNAL_WEB_CHANNEL_RE.match(cand_ch):
                    ch = f"webui-mcp-{acct}"
                    conv_id = ""
                    new_conv = ""
                    existing_ch = ""
                elif webch_bound_acct and webch_bound_acct != acct:
                    ch = proj_sess_ch
                    conv_id = ""
                    new_conv = ""
                    existing_ch = ""
                else:
                    ch = cand_ch
                    same_webch_owner = True
            elif sid.startswith(("grp_", "sub_", "rep_", "ret_", "rpt_")):
                parts = sid.split("_", 2)
                room_prefix = f"{parts[0]}_{parts[1]}" if len(parts) >= 2 else sid
                ch = f"webui-{room_prefix}-mcp-{acct}"
            else:
                ch = proj_sess_ch
            persisted_web_ch = "" if ephemeral else ch
            meta = pools.WEB_BRIDGE_META[pool]
            provider = meta["provider"]
            port = int(meta["port"])
            want_new_chat = bool(ephemeral or poisoned_prev_turn or (not existing_ch and not conv_id and not same_webch_owner))
            web_prompt_text = _effective_prompt_for_account(
                acct,
                conv_id if not want_new_chat else "",
                existing_ch if not want_new_chat else "",
                synced_msg_id if not want_new_chat else 0,
            )
            use_auto_loop = not ephemeral
            use_inject_dsh = not ephemeral
            try:
                grp_cap = int(os.environ.get("AGUI_GROUP_WEB_MAX_ROUNDS", "6") or 6)
            except ValueError:
                grp_cap = 6
            use_max_rounds = 0 if ephemeral else (grp_cap if pid.startswith("grp_") else 0)
            used_http = False

            import tempfile as _tmpmod
            import urllib.request as _ureq
            if not str(root).startswith(_tmpmod.gettempdir()):
                def _http_json(url: str, payload: dict[str, Any] | None = None, req_timeout: float = 35.0) -> dict[str, Any]:
                    data_b = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
                    req = _ureq.Request(url, data=data_b, method="POST" if payload is not None else "GET")
                    req.add_header("Content-Type", "application/json")
                    opener = _ureq.build_opener(_ureq.ProxyHandler({}))
                    with opener.open(req, timeout=req_timeout) as resp:
                        return json.loads(resp.read().decode("utf-8", errors="replace"))

                ping_ok = False
                try:
                    ping_res = await asyncio.to_thread(_http_json, f"http://127.0.0.1:{port}/ping", None, 2.0)
                    ping_ok = bool(ping_res.get("ok"))
                except Exception:
                    ping_ok = False

                if ping_ok:
                    used_http = True
                    allow_bridge_failover = bool(auto_failover or not explicit_account)

                    async def _cancel_remote_bridge_job(
                        target_port: int,
                        target_jid: str,
                        target_ch: str,
                        *,
                        reason: str,
                        wait_sec: float = 1.5,
                    ) -> None:
                        if not target_jid and not target_ch:
                            return
                        url_c = (
                            f"http://127.0.0.1:{target_port}/jobs/{urllib.parse.quote(target_jid)}/cancel"
                            if target_jid
                            else f"http://127.0.0.1:{target_port}/channels/cancel"
                        )
                        body_c = {"job_id": target_jid, "channel": target_ch, "reason": reason, "wait_sec": wait_sec}
                        try:
                            await asyncio.wait_for(
                                asyncio.shield(asyncio.to_thread(_http_json, url_c, body_c, max(3.5, wait_sec + 2.5))),
                                timeout=max(4.0, wait_sec + 3.0),
                            )
                        except BaseException:
                            try:
                                # Fallback fire-and-forget fast cancel with wait_sec=0 if task cancellation interrupted asyncio.to_thread.
                                _http_json(url_c, {"job_id": target_jid, "channel": target_ch, "reason": reason, "wait_sec": 0}, 2.0)
                            except Exception:
                                pass

                    async def _run_web_bridge_once(req_acct: str, req_model: str, req_ch: str, req_new_chat: bool) -> dict[str, Any]:
                        t_web0 = time.time()
                        prompt_cap = 10000 if pool == "google-web" else 14000
                        ask_payload: dict[str, Any] = {
                            "prompt": _cap_web_prompt(web_prompt_text, prompt_cap),
                            "channel": req_ch,
                            "pinned_account": req_acct,
                            "failover": allow_bridge_failover,
                            "target_host": "leishen",
                            "auto_loop": use_auto_loop,
                            "inject_dsh": use_inject_dsh,
                            "max_rounds": use_max_rounds,
                            "workspace_root": str(work_dir),
                            "new_chat": req_new_chat,
                            "timeout": web_timeout,
                            "wait_sec": min(8, web_timeout),
                        }
                        if not ephemeral:
                            ask_payload["replace_busy"] = True
                        if req_model:
                            ask_payload["model"] = req_model
                        if pool == "deepseek-web":
                            ask_payload["think"] = not any(k in req_model.lower() for k in ("fast", "no-think", "non-think", "非思考", "极速"))
                        _emit_progress(
                            progress_cb,
                            stage="web_bridge",
                            account=req_acct,
                            bridge_url=f"http://127.0.0.1:{port}",
                            bridge_channel=req_ch,
                            detail=f"连接网页桥接 :{port} ({req_acct}{f' · {req_model}' if req_model else ''})...",
                        )
                        active_jid = ""
                        bridge_finished = False
                        cancelled_midway = False
                        try:
                            rm = await asyncio.to_thread(
                                _http_json,
                                f"http://127.0.0.1:{port}/ask",
                                ask_payload,
                                40.0,
                            )
                            if isinstance(rm, dict) and rm.get("state") == "channel_busy" and not ephemeral:
                                busy_jid = str(rm.get("active_job_id") or "").strip()
                                _emit_progress(
                                    progress_cb,
                                    stage="web_bridge",
                                    account=req_acct,
                                    detail=f"清理通道 `{req_ch}` 残留后台任务 ({busy_jid or 'active'}) 并重试...",
                                )
                                await _cancel_remote_bridge_job(port, busy_jid, req_ch, reason="superseded_by_solo", wait_sec=5.0)
                                rm = await asyncio.to_thread(
                                    _http_json,
                                    f"http://127.0.0.1:{port}/ask",
                                    ask_payload,
                                    40.0,
                                )
                            if isinstance(rm, dict) and rm.get("job_id"):
                                active_jid = str(rm["job_id"])
                                _emit_progress(
                                    progress_cb,
                                    stage="web_bridge",
                                    account=str(rm.get("account") or req_acct),
                                    bridge_url=f"http://127.0.0.1:{port}",
                                    bridge_job_id=active_jid,
                                    bridge_channel=req_ch,
                                )
                            poll_deadline = t_web0 + float(web_timeout) + (20.0 if ephemeral else 120.0)
                            hard_cap = t_web0 + (
                                float(web_timeout) + 25.0
                                if ephemeral
                                else (
                                    max(float(web_timeout) + 90.0, float(timeout_override) * 2.0)
                                    if has_explicit_timeout
                                    else max(float(web_timeout) + 120.0, cfg_web_hard_cap)
                                )
                            )
                            last_prog_sig = (
                                str((rm or {}).get("phase") or ""),
                                int((rm or {}).get("rounds_executed") or 0),
                                float((rm or {}).get("updated_at") or 0),
                                len(str((rm or {}).get("partial_response") or "")),
                                len(rm.get("trace_steps")) if isinstance((rm or {}).get("trace_steps"), list) else 0,
                            )
                            import http.client as _httpc
                            import urllib.error as _uerr
                            conn_failures = 0
                            while (
                                isinstance(rm, dict)
                                and (rm.get("state") == "running_async" or rm.get("pending"))
                                and rm.get("job_id")
                                and time.time() < min(poll_deadline, hard_cap)
                            ):
                                jid = str(rm["job_id"])
                                active_jid = jid
                                try:
                                    rm = await asyncio.to_thread(
                                        _http_json,
                                        f"http://127.0.0.1:{port}/jobs/{urllib.parse.quote(jid)}?wait_sec=6",
                                        None,
                                        20.0,
                                    )
                                    conn_failures = 0
                                except (_uerr.URLError, _httpc.HTTPException, ConnectionError, TimeoutError, OSError):
                                    conn_failures += 1
                                    if conn_failures > 5 or time.time() >= min(poll_deadline, hard_cap):
                                        raise
                                    _emit_progress(
                                        progress_cb,
                                        stage="web_bridge",
                                        account=req_acct,
                                        detail=f"桥接端口 :{port} 重连中 ({conn_failures}/5)...",
                                    )
                                    await asyncio.sleep(1.0)
                                    continue
                                cur_acct_live = str((rm or {}).get("account") or req_acct)
                                cur_phase = str((rm or {}).get("phase") or "executing")
                                cur_rnd = int((rm or {}).get("rounds_executed") or 0)
                                cur_partial = str((rm or {}).get("partial_response") or "")
                                cur_trace = rm.get("trace_steps") if isinstance((rm or {}).get("trace_steps"), list) else None
                                _emit_progress(
                                    progress_cb,
                                    stage="web_bridge",
                                    account=cur_acct_live,
                                    detail=f"网页端生成中 ({cur_acct_live} · {cur_phase}{f' · R{cur_rnd}' if cur_rnd else ''})...",
                                    partial_text=cur_partial[:3500] or None,
                                    trace_steps=cur_trace,
                                )
                                cur_sig = (
                                    cur_phase,
                                    cur_rnd,
                                    float((rm or {}).get("updated_at") or 0),
                                    len(cur_partial),
                                    len(cur_trace) if cur_trace is not None else 0,
                                )
                                if not ephemeral and cur_sig != last_prog_sig:
                                    last_prog_sig = cur_sig
                                    poll_deadline = max(poll_deadline, time.time() + 240.0)
                            if isinstance(rm, dict) and not (rm.get("state") == "running_async" or rm.get("pending")):
                                bridge_finished = True
                            elif isinstance(rm, dict) and (rm.get("state") == "running_async" or rm.get("pending")):
                                # Poll deadline / hard_cap exceeded: cancel remote bridge job so the channel never stays orphaned.
                                await _cancel_remote_bridge_job(port, active_jid, req_ch, reason="solo_poll_timeout", wait_sec=2.0)
                                bridge_finished = True
                            return rm if isinstance(rm, dict) else {}
                        except asyncio.CancelledError:
                            cancelled_midway = True
                            raise
                        finally:
                            if not bridge_finished and (cancelled_midway or active_jid):
                                try:
                                    await _cancel_remote_bridge_job(
                                        port,
                                        active_jid,
                                        req_ch,
                                        reason="solo_cancelled" if cancelled_midway else "solo_aborted",
                                        wait_sec=1.5 if cancelled_midway else 1.0,
                                    )
                                except BaseException:
                                    pass

                    try:
                        raw_meta = await _run_web_bridge_once(acct, eff_model, ch, want_new_chat)
                        if (
                            auto_failover
                            and pool == "gemini-web"
                            and not bool((raw_meta or {}).get("ok"))
                            and "carbon" in eff_model.lower()
                            and any(k in str((raw_meta or {}).get("error") or (raw_meta or {}).get("state") or "").lower() for k in ("lock", "pro", "upsell", "model"))
                        ):
                            _emit_progress(progress_cb, stage="failover", detail="当前号 4 Carbon 受限，自动降级至 4 Neon 重试...")
                            used_model = "4 Neon"
                            raw_meta = await _run_web_bridge_once(acct, "4 Neon", ch, True)
                    finally:
                        if ephemeral:
                            try:
                                await asyncio.to_thread(
                                    _http_json,
                                    f"http://127.0.0.1:{port}/sessions/release",
                                    {"channel": ch, "clear_memory": True},
                                    5.0,
                                )
                            except Exception:
                                pass

            err_sub = ""
            if not used_http:
                env = _apply_openab_env(_clean_env_with_proxy(), root, model["id"], thread_ts)
                env["MCP_BRIDGE_PROVIDER"] = provider
                env["MCP_BRIDGE_STATE_DIR"] = str(pools._mcp_bridge_dir(root, pool))
                env.setdefault("CHATGPTWEB_BROWSER", "patchright")
                env.setdefault("CHATGPTWEB_MODE", "xvfb")
                env.setdefault("GEMINIWEB_BROWSER", "playwright")
                env.setdefault("GEMINIWEB_MODE", "xvfb")
                env.setdefault("DEEPSEEKWEB_BROWSER", "patchright")
                env.setdefault("DEEPSEEKWEB_MODE", "xvfb")
                env.setdefault("DEEPSEEKWEB_USE_CHROME", "1")
                _think_val = not any(k in eff_model.lower() for k in ("fast", "no-think", "non-think", "非思考", "极速"))
                script = (
                    "import json, os, sys\n"
                    f"sys.path.insert(0, {str(root / 'mcp-bridge')!r})\n"
                    "import bridge_logic as bl\n"
                    "try:\n"
                    "    res = bl.ask_with_wait("
                    f"wait_sec=-1, channel={ch!r}, pinned_account={acct!r}, failover=False, model={eff_model!r}, think={_think_val!r}, "
                    f"target_host='leishen', workspace_root={str(work_dir)!r}, inject_dsh={use_inject_dsh!r}, "
                    f"auto_loop={use_auto_loop!r}, max_rounds={use_max_rounds!r}, new_chat={want_new_chat!r}, "
                    f"timeout={web_timeout!r}, prompt={_cap_web_prompt(web_prompt_text, 14000)!r})\n"
                    "    print(json.dumps(res, ensure_ascii=False))\n"
                    "finally:\n"
                    + (f"    bl.manage_session(action='release', channel={ch!r}, clear_memory=True)\n" if ephemeral else "    pass\n")
                )
                rc, out, err_sub = await _exec_cmd([sys.executable, "-c", script], root, env, timeout=float(web_timeout) + (25.0 if ephemeral else 120.0))
                try:
                    raw_meta = json.loads((out or "").strip().splitlines()[-1]) if (out or "").strip() else {}
                except Exception:
                    raw_meta = {"raw_out": (out or err_sub)[-500:]}

            if isinstance(raw_meta, dict):
                if raw_meta.get("account"):
                    acct = str(raw_meta["account"])
                if raw_meta.get("model"):
                    used_model = str(raw_meta["model"])
                _final_trace = raw_meta.get("trace_steps") or raw_meta.get("thinking_trace")
                if isinstance(_final_trace, list) and _final_trace:
                    for _st in _final_trace:
                        if isinstance(_st, dict):
                            _append_trace_step(_st)
                    _emit_progress(progress_cb, stage="web_bridge", account=acct, detail="网页端思考与工具执行过程已汇总")
            resp_text = str((raw_meta or {}).get("response") or "").strip()
            err_text = str((raw_meta or {}).get("error") or err_sub or "").strip()
            raw_state = str((raw_meta or {}).get("state") or "").strip()
            is_pending = bool((raw_meta or {}).get("pending")) or raw_state == "running_async"
            is_refusal = raw_state == "refusal" or bool((raw_meta or {}).get("refusal_detected")) or (use_inject_dsh and bool(_detect_host_capability_refusal(resp_text)))
            ok = (
                bool((raw_meta or {}).get("ok"))
                and not is_pending
                and not is_refusal
                and bool(resp_text)
                and not _looks_like_cli_error_reply(resp_text)
            )
            if ok:
                reply = resp_text
                state = "ok"
                new_conv = str((raw_meta or {}).get("conversation_url") or (raw_meta or {}).get("conv_url") or new_conv)
            else:
                state = "timeout" if is_pending else ("refusal" if is_refusal else (raw_state or "error"))
                if state == "refusal":
                    skip_account_pool_penalty = True
                    new_conv = ""
                else:
                    new_conv = str((raw_meta or {}).get("conversation_url") or (raw_meta or {}).get("conv_url") or new_conv)
                reply = err_text or (f"Web 响应超时未完成 ({state})" if (is_pending or not resp_text) else resp_text)
            detail = f"channel={ch}, acct={acct}" + (f", err={reply[:120]}" if not ok else "")

        elif pool == "antigravity":
            is_group_turn = bool(ephemeral or str(pid).startswith(("grp_", "sub_", "rep_", "ret_", "rpt_")))
            pinned_solo_model = bool(eff_model and not is_group_turn and not auto_failover)
            agy_cand_accounts = [acct]
            if auto_failover:
                try:
                    sp_agy = await asyncio.to_thread(smart_pick_solo_target, root, model["id"], include_fallbacks=False)
                    for c_item in (sp_agy.get("candidates") or [])[:3]:
                        ca = str(c_item.get("account") or "").strip()
                        if ca and ca not in agy_cand_accounts:
                            agy_cand_accounts.append(ca)
                except Exception:
                    pass

            last_err_text = ""
            for acct_idx, cur_agy_acct in enumerate(agy_cand_accounts):
                acct = cur_agy_acct
                if acct_idx > 0:
                    _emit_progress(progress_cb, stage="failover", account=acct, detail=f"自动容灾切换至有效账号 {acct}...")

                def _prep_agy(_target_acct: str = acct, _fast_local: bool = True) -> tuple[Any, Any, dict[str, Any], dict[str, str], list[str], list[str]]:
                    _ap = _load_bot_module(root, "antigravity", "pool")
                    _mp = _load_bot_module(root, "antigravity", "model_policy")
                    _cfg = _ap.load_config()
                    if hasattr(_ap, "prepare_account"):
                        _att = f"solo-{uuid.uuid4().hex[:8]}"
                        try:
                            ready, why = _ap.prepare_account(_target_acct, _cfg, attempt_id=_att, fast_local=_fast_local)
                        except TypeError:
                            try:
                                ready, why = _ap.prepare_account(_target_acct, _cfg, attempt_id=_att)
                            except TypeError:
                                ready, why = True, "ok"
                        if not ready:
                            raise RuntimeError(f"Antigravity 账号 {_target_acct} 未就绪: {why}")
                    _env = _apply_openab_env(_ap.env_for(_target_acct, _clean_env_with_proxy(), _cfg), root, model["id"], thread_ts)
                    _proj_argv: list[str] = []
                    try:
                        _ar = _load_bot_module(root, "antigravity", "app_runtime")
                        _ar.ensure_layout()
                        _ar.ensure_account_sees_projects(_env.get("HOME") or _ap.home(_target_acct, _cfg))
                        _proj_argv = list(_ar.project_argv(pid))
                    except Exception:
                        _proj_argv = []
                    _models: list[str] = []
                    if hasattr(_mp, "choose"):
                        try:
                            _top = str(_mp.choose(_target_acct) or "").strip()
                            if _top:
                                _models.append(_top)
                        except Exception:
                            pass
                    if hasattr(_mp, "ladder_for"):
                        for _m in _mp.ladder_for(_target_acct):
                            if _m and _m not in _models:
                                _models.append(_m)
                    if not _models:
                        _models = ["gemini-4-hydrogen-high", "gemini-helium-high"]
                    return _ap, _mp, _cfg, _env, _proj_argv, _models

                try:
                    ap, mp, agy_cfg, env, proj_argv, models_try = await asyncio.to_thread(_prep_agy, acct, True)
                except Exception as prep_exc:
                    last_err_text = str(prep_exc)
                    if auto_failover and acct_idx + 1 < len(agy_cand_accounts):
                        continue
                    raise

                models_try = list(models_try or [])
                if pinned_solo_model:
                    models_try = [eff_model]
                else:
                    if eff_model and acct_idx == 0:
                        models_try = [eff_model] + [m for m in models_try if m != eff_model]
                    for _fb_m in ("gemini-helium-high", "gemini-4-hydrogen-high", "gemini-4-hydrogen-medium", "gemini-helium-medium"):
                        if _fb_m not in models_try:
                            models_try.append(_fb_m)
                max_tries = 1 if pinned_solo_model else 5
                use_agy_conv = conv_id if acct_idx == 0 else ""
                agy_synced_id = synced_msg_id if (acct_idx == 0 and use_agy_conv) else 0
                did_ecs_resync = False
                idx_m = 0
                tried_m: set[str] = set()
                while idx_m < len(models_try) and len(tried_m) < max_tries:
                    cand_model = models_try[idx_m]
                    idx_m += 1
                    if cand_model in tried_m:
                        continue
                    tried_m.add(cand_model)
                    used_model = cand_model
                    agy_input_text = _effective_prompt_for_account(acct, use_agy_conv, "", agy_synced_id)[:14000]
                    _emit_progress(progress_cb, stage="cli_start", account=acct, detail=f"执行 Antigravity ({acct} · {cand_model})...")
                    agy_add_dirs: list[str] = []
                    for _d in _extra_cli_dirs(root, work_dir):
                        agy_add_dirs.extend(["--add-dir", _d])
                    cmd = [
                        str(_real_home() / ".local/bin/agy"),
                        "--input-format", "text",
                        "--output-format", "stream-json",
                        "--model", cand_model,
                        "--print-timeout", "30m" if not (ephemeral or has_explicit_timeout) else "10m",
                        "--mode", "accept-edits",
                        "--dangerously-skip-permissions",
                        "--disable-slash-commands",
                        *agy_add_dirs,
                        *proj_argv,
                    ]
                    if use_agy_conv:
                        cmd.extend(["--conversation", use_agy_conv])
                    rc, out, err = await _exec_cmd_stream(cmd, work_dir, env, input_text=agy_input_text, timeout=cli_timeout, idle_timeout=cli_idle_timeout, progress_cb=progress_cb, stage="cli_stream")
                    if rc != 0 and use_agy_conv and "not found" in (err or out).lower():
                        use_agy_conv = ""
                        agy_synced_id = 0
                        agy_input_text = _effective_prompt_for_account(acct, "", "", 0)[:14000]
                        cmd_fresh = [c for c in cmd if c != "--conversation" and c != conv_id]
                        rc, out, err = await _exec_cmd_stream(cmd_fresh, work_dir, env, input_text=agy_input_text, timeout=cli_timeout, idle_timeout=cli_idle_timeout, progress_cb=progress_cb, stage="cli_stream")
                    if (
                        rc != 0
                        and not did_ecs_resync
                        and hasattr(ap, "prepare_account")
                        and any(k in ((err or "") + "\n" + (out or "")).lower() for k in ("please sign in", "unauthenticated", "401", "invalid_grant"))
                    ):
                        did_ecs_resync = True
                        try:
                            ready_re, _ = await asyncio.to_thread(
                                lambda _a=acct, _c=agy_cfg: ap.prepare_account(_a, _c, attempt_id=f"solo-resync-{uuid.uuid4().hex[:6]}", fast_local=False)
                            )
                            if ready_re:
                                rc, out, err = await _exec_cmd_stream(cmd, work_dir, env, input_text=agy_input_text, timeout=cli_timeout, idle_timeout=cli_idle_timeout, progress_cb=progress_cb, stage="cli_stream")
                        except Exception:
                            pass
                    parse_err = ""
                    try:
                        new_conv, reply = _parse_json_cli_reply(out, use_agy_conv)
                    except RuntimeError as parse_exc:
                        reply = ""
                        parse_err = str(parse_exc)
                    if not ephemeral and reply and rc == 0 and not parse_err and _detect_host_capability_refusal(reply):
                        _emit_progress(progress_cb, stage="failover", account=acct, detail="检测到宿主机访问误拒，自动注入实证重试...")
                        cmd_anti = [c for c in cmd if c != "--conversation" and c != use_agy_conv]
                        rc2, out2, err2 = await _exec_cmd_stream(
                            cmd_anti, work_dir, env,
                            input_text=_build_cli_anti_refusal_prompt(msg_text[:10000], root, work_dir),
                            timeout=cli_timeout,
                            idle_timeout=cli_idle_timeout,
                            progress_cb=progress_cb,
                            stage="cli_stream",
                        )
                        try:
                            nc2, rep2 = _parse_json_cli_reply(out2, "")
                            if rep2 and rc2 == 0 and not _looks_like_cli_error_reply(rep2):
                                rc, out, err, new_conv, reply = rc2, out2, err2, nc2, rep2
                        except RuntimeError:
                            pass
                    combined = f"{reply}\n{parse_err}\n{err}\n{out[-800:] if rc != 0 else ''}"
                    if reply and rc == 0 and not parse_err and not _looks_like_cli_error_reply(reply):
                        detail = f"agy acct={acct}, model={cand_model}, conv={new_conv[:12] if new_conv else 'new'}"
                        if hasattr(mp, "note_primary_ok"):
                            try:
                                await asyncio.to_thread(mp.note_primary_ok, acct, None, cand_model)
                            except Exception:
                                pass
                        if hasattr(mp, "record_model_verified"):
                            try:
                                await asyncio.to_thread(lambda _a=acct, _cm=cand_model: mp.record_model_verified(_a, _cm, ok=True))
                            except Exception:
                                pass
                        break
                    last_err_text = (parse_err or err or reply or out)[-500:]
                    if _looks_like_cli_error_reply(reply):
                        reply = ""
                    low_comb = combined.lower()
                    if "prohibited use policy" in low_comb or "content safety filters" in low_comb:
                        if hasattr(mp, "record_model_verified"):
                            try:
                                await asyncio.to_thread(lambda _a=acct, _cm=cand_model, _le=last_err_text: mp.record_model_verified(_a, _cm, ok=False, error=_le))
                            except Exception:
                                pass
                        if pinned_solo_model:
                            skip_account_pool_penalty = True
                            break
                        use_agy_conv = ""
                        continue
                    if "invalid model selection" in low_comb or "not recognized as a known model" in low_comb:
                        if hasattr(mp, "discover_models"):
                            try:
                                refreshed = await asyncio.to_thread(mp.discover_models, acct, True)
                                if not pinned_solo_model:
                                    for _rm in refreshed:
                                        if _rm not in tried_m and _rm not in models_try:
                                            models_try.insert(idx_m, _rm)
                            except Exception:
                                pass
                        if pinned_solo_model:
                            skip_account_pool_penalty = True
                            break
                        continue
                    if hasattr(mp, "explicit_quota_exhausted") and mp.explicit_quota_exhausted(combined):
                        if hasattr(mp, "note_quota"):
                            try:
                                await asyncio.to_thread(lambda _a=acct, _le=last_err_text, _cm=cand_model: mp.note_quota(_a, _le, c=agy_cfg, model=_cm))
                            except Exception:
                                pass
                        if pinned_solo_model:
                            try:
                                if hasattr(mp, "has_available_model") and await asyncio.to_thread(mp.has_available_model, acct):
                                    skip_account_pool_penalty = True
                            except Exception:
                                skip_account_pool_penalty = True
                            break
                        use_agy_conv = ""
                        continue
                    if rc != 0 and not reply:
                        use_agy_conv = ""
                        continue
                    break
                if reply:
                    break
            if not reply and last_err_text:
                raise RuntimeError(last_err_text)

        elif pool == "chatgpt":
            import tempfile as _tmpmod
            import urllib.request as _ureq
            cx_cfg_path = _real_home() / ".codex-gateway" / "config.json"
            if not str(root).startswith(_tmpmod.gettempdir()) and cx_cfg_path.is_file():
                cx_cfg = pools.load_json(cx_cfg_path, {})
                cx_port = int(cx_cfg.get("port") or 8047)
                cx_key = str(cx_cfg.get("api_key") or "")
                cx_model = eff_model or str(cx_cfg.get("default_model") or "gpt-6-luna")
                want_dsh = not ephemeral
                try:
                    _emit_progress(progress_cb, stage="gateway", detail=f"路由至 codex-gw :{cx_port} ({cx_model})...")
                    msg_content, gw_acct_raw, dsh_n = await asyncio.to_thread(
                        _run_http_gw_with_dsh_sync,
                        root=root,
                        work_dir=work_dir,
                        session_id=sid,
                        port=cx_port,
                        api_key=cx_key,
                        model_name=cx_model,
                        prompt_text=msg_text,
                        timeout_sec=float(cli_idle_timeout),
                        enable_dsh=want_dsh,
                        history_messages=gw_history_msgs,
                        progress_cb=progress_cb,
                    )
                    if msg_content:
                        reply = str(msg_content).strip()
                        gw_acct = str(gw_acct_raw or acct or "codex-gw")
                        acct = gw_acct
                        detail = f"codex-gw :{cx_port} acct={gw_acct}" + (f" dsh={dsh_n}" if dsh_n else "")
                    else:
                        raise RuntimeError(f"codex-gw :{cx_port} returned empty choices")
                except urllib.error.HTTPError as he:
                    err_body = he.read().decode("utf-8", errors="replace")[:300]
                    raise RuntimeError(f"codex-gw :{cx_port} HTTP {he.code}: {err_body}") from he
                except Exception as exc:
                    raise RuntimeError(f"codex-gw :{cx_port} failed: {exc}") from exc
            else:
                def _prep_codex() -> tuple[Any, Any, dict[str, Any], list[str], list[str]]:
                    _ap = _load_bot_module(root, "chatgpt", "pool")
                    _ar = _load_bot_module(root, "chatgpt-codex", "app_runtime")
                    _cfg = _ap.load_config()
                    if explicit_account:
                        _cands = [explicit_account]
                    else:
                        picked_list = _ar.usable_accounts(_ap.pick("", _cfg))
                        _cands = list(dict.fromkeys(([acct] if acct else []) + picked_list))[:6]
                    _models = list(_ap.model_ladder(_cfg)) if hasattr(_ap, "model_ladder") else [str(_cfg.get("model") or "gpt-6-luna")]
                    return _ap, _ar, _cfg, _cands, _models

                ap, ar, cfg, cand_accts, models_try = await asyncio.to_thread(_prep_codex)
                if eff_model:
                    models_try = [eff_model] + [m for m in models_try if m != eff_model]
                last_codex_err = ""
                for codex_idx, cur_acct in enumerate(cand_accts):
                    acct = cur_acct
                    env, _entry = ar.env_for_account(_clean_env_with_proxy(), cur_acct)
                    _apply_openab_env(env, root, model["id"], thread_ts)
                    acct_failed_reason = ""
                    for cand_model in models_try[:3]:
                        base_cmd = [
                            str(_real_home() / ".local/bin/codex"),
                            "exec", "--json", "--skip-git-repo-check",
                            "--dangerously-bypass-approvals-and-sandbox",
                            "-C", str(work_dir),
                            "-m", cand_model,
                        ]
                        use_conv = conv_id if codex_idx == 0 else ""
                        for attempt in (0, 1):
                            cx_synced = synced_msg_id if (codex_idx == 0 and use_conv) else 0
                            cx_input = _effective_prompt_for_account(cur_acct, use_conv, "", cx_synced)[:16000]
                            cmd = list(base_cmd) + (["resume", use_conv, "-"] if use_conv else ["-"])
                            rc, out, err = await _exec_cmd_stream(cmd, work_dir, env, input_text=cx_input, timeout=cli_timeout, idle_timeout=cli_idle_timeout, progress_cb=progress_cb, stage="cli_stream")
                            try:
                                new_conv, parsed_reply = _parse_json_cli_reply(out, use_conv)
                            except RuntimeError as parse_exc:
                                parsed_reply = ""
                                err_blob = f"{parse_exc}\n{err}\n{out}"
                                if use_conv and attempt == 0 and any(k in err_blob.lower() for k in ("list_turns", "not supported", "not found", "thread/resume")):
                                    use_conv = ""
                                    continue
                                acct_failed_reason = str(parse_exc)
                                break
                            if parsed_reply and rc == 0 and not _looks_like_cli_error_reply(parsed_reply):
                                if not ephemeral and _detect_host_capability_refusal(parsed_reply):
                                    rc2, out2, _err2 = await _exec_cmd_stream(
                                        list(base_cmd) + ["-"],
                                        work_dir,
                                        env,
                                        input_text=_build_cli_anti_refusal_prompt(msg_text[:12000], root, work_dir),
                                        timeout=cli_timeout,
                                        idle_timeout=cli_idle_timeout,
                                        progress_cb=progress_cb,
                                        stage="cli_stream",
                                    )
                                    try:
                                        nc2, rep2 = _parse_json_cli_reply(out2, "")
                                        if rep2 and rc2 == 0 and not _looks_like_cli_error_reply(rep2):
                                            new_conv, parsed_reply = nc2, rep2
                                    except RuntimeError:
                                        pass
                                reply = parsed_reply
                                break
                            err_blob = f"{err}\n{out}"
                            if use_conv and attempt == 0 and any(k in err_blob.lower() for k in ("list_turns", "not supported", "not found", "thread/resume")):
                                use_conv = ""
                                continue
                            acct_failed_reason = (err or out or "codex failed")[-400:]
                            break
                        if reply:
                            break
                        v_kind = ap.verdict(acct_failed_reason) if hasattr(ap, "verdict") else ""
                        if ap.CAPACITY_RE.search(acct_failed_reason or "") if hasattr(ap, "CAPACITY_RE") else False:
                            continue
                        if v_kind in ("quota", "invalid", "rate"):
                            break
                        break
                    if reply:
                        if hasattr(ap, "record_ok"):
                            await asyncio.to_thread(ap.record_ok, cur_acct, "")
                        break
                    last_codex_err = acct_failed_reason or "codex failed"
                    def _codex_fail_sync(_cur=cur_acct, _err=last_codex_err) -> None:
                        v_kind = ap.verdict(_err) if hasattr(ap, "verdict") else ""
                        cls_kind = _classify_pool_err_kind(_err)
                        eff_kind = v_kind if v_kind in ("quota", "invalid", "rate") else (cls_kind if cls_kind in ("quota", "invalid") else "")
                        if v_kind in ("quota", "invalid", "rate") and hasattr(ap, "record_error"):
                            ap.record_error(_cur, _err, cfg)
                        elif eff_kind in ("quota", "invalid"):
                            _record_pool_outcome(root, "chatgpt", _cur, ok=False, detail=_err)
                        if eff_kind == "invalid" and hasattr(ar, "mark_rejected"):
                            ar.mark_rejected(_cur, _err)
                    await asyncio.to_thread(_codex_fail_sync)
                if not reply:
                    raise RuntimeError(last_codex_err[-400:] or "codex failed")
                detail = f"codex acct={acct}, thread={new_conv[:12] if new_conv else 'new'}"

        elif pool == "cursor":
            cu_cands = [acct] if acct else ["local-default"]
            if auto_failover:
                try:
                    sp_cu = await asyncio.to_thread(smart_pick_solo_target, root, model["id"], include_fallbacks=False)
                    for c_item in (sp_cu.get("candidates") or [])[:3]:
                        ca = str(c_item.get("account") or "").strip()
                        if ca and ca not in cu_cands:
                            cu_cands.append(ca)
                except Exception:
                    pass
            last_cu_err = ""
            for cu_idx, cur_cu_acct in enumerate(cu_cands):
                acct = cur_cu_acct
                if cu_idx > 0:
                    _emit_progress(progress_cb, stage="failover", account=acct, detail=f"切换至备用 Cursor 账号 {acct} 重试...")
                env = _apply_openab_env(_clean_env_with_proxy(), root, model["id"], thread_ts)
                if acct and acct not in ("default", "local-default"):
                    cu_xdg = root / "bots" / "cursor" / "homes" / acct
                    if (cu_xdg / "cursor/auth.json").is_file():
                        env["XDG_CONFIG_HOME"] = str(cu_xdg)
                    meta_p = cu_xdg / "cursor/meta.json"
                    if meta_p.is_file():
                        meta_doc = pools.load_json(meta_p, {})
                        if isinstance(meta_doc, dict) and meta_doc.get("api_key"):
                            env["CURSOR_API_KEY"] = str(meta_doc["api_key"])
                use_cu_model = eff_model if (cu_idx == 0 and eff_model) else ("auto" if eff_model else "")
                used_model = use_cu_model or "auto"
                use_cu_conv = conv_id if cu_idx == 0 else ""
                cu_synced = synced_msg_id if (cu_idx == 0 and use_cu_conv) else 0
                cu_input = _effective_prompt_for_account(acct, use_cu_conv, "", cu_synced)[:14000]
                cmd = [
                    str(_real_home() / ".local/bin/agent"),
                    "-p", "-f", "--output-format", "json",
                    "--workspace", str(work_dir),
                ]
                if use_cu_model:
                    cmd.extend(["--model", use_cu_model])
                if use_cu_conv:
                    cmd.extend(["--resume", use_cu_conv])
                cmd.append(cu_input)
                rc, out, err = await _exec_cmd(cmd, work_dir, env, timeout=cli_timeout)
                if rc != 0 and use_cu_conv and any(k in ((err or "") + "\n" + (out or "")).lower() for k in ("not found", "no conversation", "session")):
                    use_cu_conv = ""
                    cu_fresh_cmd = [c for c in cmd[:-1] if c != "--resume" and c != conv_id]
                    cu_fresh_cmd.append(_effective_prompt_for_account(acct, "", "", 0)[:14000])
                    rc, out, err = await _exec_cmd(cu_fresh_cmd, work_dir, env, timeout=cli_timeout)
                try:
                    cand_conv, cand_reply = _parse_json_cli_reply(out, use_cu_conv)
                except RuntimeError as cu_exc:
                    cand_conv, cand_reply = "", ""
                    err = f"{cu_exc}\n{err}"
                if not ephemeral and cand_reply and rc == 0 and _detect_host_capability_refusal(cand_reply):
                    cmd_anti = [
                        str(_real_home() / ".local/bin/agent"),
                        "-p", "-f", "--output-format", "json",
                        "--workspace", str(work_dir),
                    ]
                    if use_cu_model:
                        cmd_anti.extend(["--model", use_cu_model])
                    cmd_anti.append(_build_cli_anti_refusal_prompt(msg_text[:10000], root, work_dir))
                    rc2, out2, _err2 = await _exec_cmd(cmd_anti, work_dir, env, timeout=cli_timeout)
                    try:
                        cc2, cr2 = _parse_json_cli_reply(out2, "")
                        if cr2 and rc2 == 0 and not _looks_like_cli_error_reply(cr2):
                            rc, out, cand_conv, cand_reply = rc2, out2, cc2, cr2
                    except RuntimeError:
                        pass
                if cand_reply and rc == 0 and not _looks_like_cli_error_reply(cand_reply):
                    for _st in _extract_cli_trace_steps(out):
                        _append_trace_step(_st)
                    new_conv, reply = cand_conv, cand_reply
                    detail = f"cursor acct={acct or 'local-default'}, model={used_model}, conv={new_conv[:12] if new_conv else 'new'}"
                    break
                last_cu_err = (err or cand_reply or out or "cursor cli failed")[-500:]
                if acct and acct not in ("default", "local-default"):
                    await asyncio.to_thread(_record_pool_outcome, root, "cursor", acct, ok=False, detail=last_cu_err)
            if not reply:
                raise RuntimeError(last_cu_err[:350] or "cursor cli failed")

        elif pool == "claude":
            cp = _load_bot_module(root, "claude", "pool")
            c = cp.load_config()
            acct_obj = next((a for a in c.get("accounts", []) if a.get("name") == acct), None)
            env = _apply_openab_env(_clean_env_with_proxy(), root, model["id"], thread_ts)
            settings_p = _real_home() / ".claude" / "settings.json"
            if settings_p.is_file():
                try:
                    s_env = (json.loads(settings_p.read_text(encoding="utf-8")).get("env") or {})
                    for sk, sv in s_env.items():
                        if sv is not None:
                            env[str(sk)] = str(sv)
                except Exception:
                    pass
            env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = "1"
            env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] = "4096"
            env["CLAUDE_CODE_EFFORT_LEVEL"] = "low"
            try:
                cur_api_ms = int(str(env.get("API_TIMEOUT_MS") or "0").strip() or "0")
            except ValueError:
                cur_api_ms = 0
            if cur_api_ms < 300000:
                env["API_TIMEOUT_MS"] = "300000"
            for nk in ("NO_PROXY", "no_proxy"):
                cur_np = env.get(nk, "")
                for host_def in ("127.0.0.1", "localhost"):
                    if host_def not in cur_np:
                        cur_np = f"{cur_np},{host_def}".strip(",")
                env[nk] = cur_np
            if acct_obj and acct_obj.get("key"):
                env["ANTHROPIC_AUTH_TOKEN"] = acct_obj["key"]
                env["ANTHROPIC_API_KEY"] = acct_obj["key"]
                if acct_obj.get("base_url"):
                    env["ANTHROPIC_BASE_URL"] = acct_obj["base_url"]
                    host = urllib.parse.urlparse(acct_obj["base_url"]).hostname or ""
                    if host:
                        for nk in ("NO_PROXY", "no_proxy"):
                            cur_np = env.get(nk, "")
                            if host not in cur_np:
                                env[nk] = f"{cur_np},{host}".strip(",")
                if eff_model or acct_obj.get("model"):
                    m_id = eff_model or str(acct_obj["model"])
                    for mk in ("ANTHROPIC_MODEL", "ANTHROPIC_DEFAULT_OPUS_MODEL", "ANTHROPIC_DEFAULT_SONNET_MODEL", "ANTHROPIC_DEFAULT_HAIKU_MODEL", "CLAUDE_CODE_SUBAGENT_MODEL"):
                        env[mk] = m_id
            elif eff_model:
                for mk in ("ANTHROPIC_MODEL", "ANTHROPIC_DEFAULT_OPUS_MODEL", "ANTHROPIC_DEFAULT_SONNET_MODEL", "ANTHROPIC_DEFAULT_HAIKU_MODEL", "CLAUDE_CODE_SUBAGENT_MODEL"):
                    env[mk] = eff_model
            cl_add_dirs = _extra_cli_dirs(root, work_dir)
            cmd = [
                str(_real_home() / ".local/bin/claude"),
                "--bare", "--permission-mode", "bypassPermissions",
                "--dangerously-skip-permissions", "--output-format", "json",
                "--add-dir", *cl_add_dirs,
            ]
            if eff_model:
                cmd.extend(["--model", eff_model])
            cl_input = _effective_prompt_for_account(acct, conv_id, "", synced_msg_id if conv_id else 0)[:14000]
            cmd_run = list(cmd) + (["--resume", conv_id] if conv_id else []) + ["-p", cl_input]
            rc, out, err = await _exec_cmd(cmd_run, work_dir, env, timeout=cli_timeout)
            if rc != 0 and conv_id and any(k in (err or "").lower() for k in ("not found", "requires a valid session", "no conversation")):
                cmd_fresh = list(cmd) + ["-p", _effective_prompt_for_account(acct, "", "", 0)[:14000]]
                rc, out, err = await _exec_cmd(cmd_fresh, work_dir, env, timeout=cli_timeout)
                new_conv, reply = _parse_json_cli_reply(out, "")
            else:
                new_conv, reply = _parse_json_cli_reply(out, conv_id)
            if not ephemeral and reply and rc == 0 and _detect_host_capability_refusal(reply):
                cmd_anti = list(cmd) + ["-p", _build_cli_anti_refusal_prompt(msg_text[:10000], root, work_dir)]
                rc2, out2, _err2 = await _exec_cmd(cmd_anti, work_dir, env, timeout=cli_timeout)
                try:
                    nc2, rep2 = _parse_json_cli_reply(out2, "")
                    if rep2 and rc2 == 0 and not _looks_like_cli_error_reply(rep2):
                        rc, out, new_conv, reply = rc2, out2, nc2, rep2
                except RuntimeError:
                    pass
            for _st in _extract_cli_trace_steps(out):
                _append_trace_step(_st)
            if (not reply or _looks_like_cli_error_reply(reply)) and (err or rc != 0):
                raise RuntimeError((err or reply or out)[-500:])
            if _looks_like_cli_error_reply(reply):
                raise RuntimeError(reply[:300])
            detail = f"claude acct={acct}"

        elif pool == "workbuddy":
            import tempfile as _wb_tmpmod
            wb_gw_cfg = _real_home() / ".wb-gateway" / "config.json"
            is_prod_gw = (not str(root).startswith(_wb_tmpmod.gettempdir())) and wb_gw_cfg.is_file()
            wb_cfg = pools.load_json(wb_gw_cfg, {}) if is_prod_gw else {}
            wb_port = int(wb_cfg.get("port") or 8046)
            auto_to_gw = False
            gw_model = eff_model
            if is_prod_gw and (eff_model in ("", "workbuddy_auto")):
                if _http_probe_alive(f"http://127.0.0.1:{wb_port}/health", timeout=1.8):
                    auto_to_gw = True
                    if eff_model == "workbuddy_auto":
                        gw_model = "workbuddy_auto"
                    else:
                        def_m = str(wb_cfg.get("default_model") or "max-model")
                        gw_model = def_m if def_m.startswith("workbuddy_") else f"workbuddy_{def_m}"
                    used_model = gw_model
            if is_prod_gw and (eff_model.startswith(("workbuddy_", "wb_", "codex_")) or auto_to_gw):
                wb_key = str(wb_cfg.get("api_key") or "")
                want_dsh = not ephemeral
                wb_try_models = [gw_model]
                if auto_failover or auto_to_gw:
                    for _fb_wb in ("workbuddy_max-model", "workbuddy_deepseek-v4.1-flash", "workbuddy_hy4flash-free"):
                        if _fb_wb not in wb_try_models:
                            wb_try_models.append(_fb_wb)
                last_wb_exc: Exception | None = None
                for wb_idx, cand_wb_m in enumerate(wb_try_models):
                    used_model = cand_wb_m
                    if wb_idx > 0:
                        _emit_progress(progress_cb, stage="failover", detail=f"模型等级/配额受限，自动回退至 {cand_wb_m}...")
                    else:
                        _emit_progress(progress_cb, stage="gateway", detail=f"路由至 wb-gateway :{wb_port} ({cand_wb_m})...")
                    try:
                        msg_content, gw_acct_raw, dsh_n = await asyncio.to_thread(
                            _run_http_gw_with_dsh_sync,
                            root=root,
                            work_dir=work_dir,
                            session_id=sid,
                            port=wb_port,
                            api_key=wb_key,
                            model_name=cand_wb_m,
                            prompt_text=msg_text,
                            timeout_sec=float(cli_idle_timeout),
                            enable_dsh=want_dsh,
                            history_messages=gw_history_msgs,
                            progress_cb=progress_cb,
                        )
                        if msg_content:
                            reply = str(msg_content).strip()
                            acct = str(gw_acct_raw or acct or "wb-gw")
                            detail = f"wb-gw :{wb_port} acct={acct} model={cand_wb_m}" + (f" dsh={dsh_n}" if dsh_n else "")
                            last_wb_exc = None
                            break
                        raise RuntimeError(f"wb-gw :{wb_port} returned empty choices")
                    except Exception as exc:
                        last_wb_exc = exc
                        err_s = str(exc).lower()
                        if "http 400" in err_s or "11158" in err_s or "11102" in err_s or "not allowed for user type" in err_s or "pro" in err_s:
                            skip_account_pool_penalty = True
                        if (auto_failover or auto_to_gw) and wb_idx + 1 < len(wb_try_models) and (
                            "http 400" in err_s or "http 429" in err_s or "11158" in err_s or "11102" in err_s or "14018" in err_s
                        ):
                            continue
                        break
                if last_wb_exc is not None and not reply:
                    raise RuntimeError(f"wb-gw :{wb_port} failed: {last_wb_exc}") from last_wb_exc
            else:
                unpacked = _real_home() / ".local/opt/WorkBuddy AI/resources/app.asar.unpacked/cli/bin/codebuddy"
                binary = str(unpacked if unpacked.is_file() else _real_home() / ".npm-global/bin/codebuddy-code")
                env = _apply_openab_env(_clean_env_with_proxy(), root, model["id"], thread_ts)
                env["CODEBUDDY_GIT_REPO_SCAN_DISABLED"] = "1"
                _emit_progress(progress_cb, stage="cli_switch", detail=f"切换 WorkBuddy CLI 账号 {acct}...")
                lock_fh = await asyncio.to_thread(_workbuddy_switch_and_lock, root, acct)
                try:
                    use_stream_fmt = (outer_progress_cb is not None) and (_exec_cmd is _ORIG_EXEC_CMD)
                    out_fmt = "stream-json" if use_stream_fmt else "json"
                    base_cmd = [
                        binary, "--permission-mode", "bypassPermissions",
                        "-y", "--output-format", out_fmt,
                    ]
                    if use_stream_fmt:
                        base_cmd.append("--verbose")
                    for _d in _extra_cli_dirs(root, work_dir):
                        base_cmd.extend(["--add-dir", _d])
                    if eff_model:
                        base_cmd.extend(["--model", eff_model])
                    if ephemeral:
                        base_cmd.append("--no-session-persistence")
                    used_resume = bool(conv_id and not ephemeral)
                    wb_cli_input = (
                        msg_text[:14000]
                        if used_resume
                        else _effective_prompt_for_account(acct, "", "", 0)[:14000]
                    )
                    cmd = list(base_cmd)
                    if used_resume:
                        cmd.extend(["--resume", conv_id])
                    cmd.extend(["-p", wb_cli_input])
                    _emit_progress(progress_cb, stage="cli_start", detail=f"启动 codebuddy CLI ({eff_model or '默认'})...")
                    runner = _exec_codebuddy_stream if use_stream_fmt else None
                    if runner is not None:
                        rc, out, err = await runner(cmd, work_dir, env, cli_timeout, progress_cb, idle_timeout=cli_idle_timeout)
                    else:
                        rc, out, err = await _exec_cmd(cmd, work_dir, env, timeout=cli_timeout)
                    combined_low = ((out or "") + "\n" + (err or "")).lower()
                    if used_resume and rc != 0 and any(k in combined_low for k in (
                        "no conversation found with session id",
                        "no conversation found",
                        "not found",
                        "requires a valid session",
                        "unknown option",
                    )):
                        retry_cmd = list(base_cmd) + ["-p", _effective_prompt_for_account(acct, "", "", 0)[:14000]]
                        if runner is not None:
                            rc, out, err = await runner(retry_cmd, work_dir, env, cli_timeout, progress_cb, idle_timeout=cli_idle_timeout)
                        else:
                            rc, out, err = await _exec_cmd(retry_cmd, work_dir, env, timeout=cli_timeout)
                    try:
                        _nc_probe, _rep_probe = _parse_json_cli_reply(out, conv_id)
                    except RuntimeError:
                        _nc_probe, _rep_probe = "", ""
                    if not ephemeral and _rep_probe and rc == 0 and _detect_host_capability_refusal(_rep_probe):
                        anti_cmd = list(base_cmd) + ["-p", _build_cli_anti_refusal_prompt(msg_text[:10000], root, work_dir)]
                        if runner is not None:
                            rc2, out2, err2 = await runner(anti_cmd, work_dir, env, cli_timeout, progress_cb, idle_timeout=cli_idle_timeout)
                        else:
                            rc2, out2, err2 = await _exec_cmd(anti_cmd, work_dir, env, timeout=cli_timeout)
                        if rc2 == 0 and (out2 or "").strip():
                            rc, out, err = rc2, out2, err2
                finally:
                    try:
                        fcntl.flock(lock_fh, fcntl.LOCK_UN)
                    finally:
                        lock_fh.close()
                for _st in _extract_cli_trace_steps(out):
                    _append_trace_step(_st)
                new_conv, reply = _parse_json_cli_reply(out, conv_id)
                if (not reply or _looks_like_cli_error_reply(reply)) and (err or rc != 0):
                    raise RuntimeError((err or reply or out or f"codebuddy exited rc={rc}")[-500:])
                if _looks_like_cli_error_reply(reply):
                    raise RuntimeError(reply[:300])
                detail = f"workbuddy shared-proj acct={acct}"
    except (Exception, SystemExit) as exc:
        state = "error"
        reply = f"调用失败: {exc}"
        detail = str(exc)[:300]

    if state == "ok" and _looks_like_cli_error_reply(reply):
        state = "error"
        detail = (detail or reply)[:300]

    def _finalize_sync() -> None:
        if pool != "chatgpt" and not (state != "ok" and skip_account_pool_penalty):
            _record_pool_outcome(root, pool, acct, ok=(state == "ok"), detail=detail or reply)
        if not ephemeral:
            save_conv = new_conv if state == "ok" else ""
            with _solo_db(root) as con:
                title = " ".join((stored_human_text or msg_text).split())[:42]
                con.execute(
                    """
                    INSERT INTO solo_sessions
                    (bot, account, project_id, project_path, session_id, title, is_web, conversation_id, channel, created_at, updated_at, deleted)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
                    ON CONFLICT(bot, project_id, session_id) DO UPDATE SET
                      account = CASE WHEN excluded.conversation_id != '' OR excluded.account != solo_sessions.account THEN excluded.account ELSE solo_sessions.account END,
                      conversation_id = CASE WHEN excluded.conversation_id != '' THEN excluded.conversation_id WHEN excluded.account != solo_sessions.account THEN '' ELSE solo_sessions.conversation_id END,
                      channel = CASE WHEN excluded.channel != '' THEN excluded.channel ELSE solo_sessions.channel END,
                      updated_at = excluded.updated_at,
                      title = CASE WHEN solo_sessions.title = '' THEN excluded.title ELSE solo_sessions.title END,
                      deleted = 0
                    """,
                    (model["id"], acct, pid, str(work_dir), sid, title, 1 if model["is_web"] else 0, save_conv, persisted_web_ch, now, now),
                )
                human_meta: dict[str, Any] = {"bot": model["id"], "account": acct}
                if eff_model:
                    human_meta["model"] = eff_model
                if norm_attachments:
                    human_meta["attachments"] = norm_attachments
                con.execute(
                    "INSERT INTO solo_messages (bot, account, project_id, session_id, role, text, meta_json, created_at) VALUES (?, ?, ?, ?, 'human', ?, ?, ?)",
                    (model["id"], acct, pid, sid, stored_human_text, json.dumps(human_meta, ensure_ascii=False), now),
                )
                bot_meta: dict[str, Any] = {"bot": model["id"], "account": acct, "state": state, "conversation_id": new_conv, "detail": detail}
                if used_model:
                    bot_meta["model"] = used_model
                if thinking_sec > 0:
                    bot_meta["thinking_sec"] = thinking_sec
                if thinking_trace:
                    bot_meta["thinking_trace"] = thinking_trace
                cur_bot = con.execute(
                    "INSERT INTO solo_messages (bot, account, project_id, session_id, role, text, meta_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        model["id"], acct, pid, sid,
                        "bot" if state == "ok" else "system",
                        reply,
                        json.dumps(bot_meta, ensure_ascii=False),
                        time.time(),
                    ),
                )
                if state == "refusal" and acct:
                    con.execute(
                        "UPDATE solo_account_bindings SET conversation_id = '', channel = '', updated_at = ? WHERE bot = ? AND project_id = ? AND session_id = ?",
                        (time.time(), model["id"], pid, sid),
                    )
                    con.execute(
                        "UPDATE solo_sessions SET conversation_id = '', channel = '', updated_at = ? WHERE bot = ? AND project_id = ? AND session_id = ?",
                        (time.time(), model["id"], pid, sid),
                    )
                if state == "ok" and acct:
                    latest_msg_id = int(cur_bot.lastrowid or 0)
                    con.execute(
                        """
                        INSERT INTO solo_account_bindings
                        (bot, project_id, session_id, account, conversation_id, channel, remote_project_url, synced_msg_id, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, '', ?, ?)
                        ON CONFLICT(bot, project_id, session_id, account) DO UPDATE SET
                          conversation_id = CASE WHEN excluded.conversation_id != '' THEN excluded.conversation_id ELSE solo_account_bindings.conversation_id END,
                          channel = CASE WHEN excluded.channel != '' THEN excluded.channel ELSE solo_account_bindings.channel END,
                          synced_msg_id = MAX(solo_account_bindings.synced_msg_id, excluded.synced_msg_id),
                          updated_at = excluded.updated_at
                        """,
                        (model["id"], pid, sid, acct, save_conv, persisted_web_ch, latest_msg_id, time.time()),
                    )

    thinking_sec = round(max(0.0, time.monotonic() - trace_t0), 1)
    thinking_trace = list(run_trace[-60:])

    await asyncio.to_thread(_finalize_sync)

    return {
        "ok": state == "ok",
        "bot": model["id"],
        "account": acct,
        "model": used_model,
        "project_id": pid,
        "session_id": sid,
        "conversation_id": new_conv,
        "reply": reply,
        "state": state,
        "detail": detail,
        "thinking_sec": thinking_sec,
        "thinking_trace": thinking_trace,
        "raw": pools.redact_obj(raw_meta) if raw_meta else {},
    }


def _codebuddy_bin() -> str:
    unpacked = _real_home() / ".local/opt/WorkBuddy AI/resources/app.asar.unpacked/cli/bin/codebuddy"
    return str(unpacked if unpacked.is_file() else _real_home() / ".npm-global/bin/codebuddy-code")


async def _run_short_cli(cmd: list[str], cwd: Path) -> tuple[int, str]:
    env = _clean_env_with_proxy()
    env["CODEBUDDY_GIT_REPO_SCAN_DISABLED"] = "1"
    rc, out, err = await _exec_cmd(cmd, cwd, env, timeout=25.0)
    return rc, (out + "\n" + err).strip()


def _parse_mcp_list_lines(raw: str, source_tag: str) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for ln in (raw or "").splitlines():
        s = ln.strip()
        if not s or s.startswith(("No MCP", "Name ", "---", "Checking ", "Checking…")):
            continue
        if ":" in s and not s.startswith("{") and not s.startswith("["):
            name = s.split(":", 1)[0].strip()
        else:
            parts = s.split()
            name = parts[0] if parts else ""
        if not name or name in ("Name", "Skills-directory", "❯"):
            continue
        enabled = "disabled" not in s.lower()
        items.append({"name": name, "kind": "mcp", "source": source_tag, "enabled": enabled, "raw": s[:140]})
    return items


async def list_solo_extensions(root: Path, bot: str) -> dict[str, Any]:
    model = _model_entry(root, bot)
    pool = model["pool"]
    items: list[dict[str, Any]] = []
    skills_count = 0
    cli_notes = ""

    if model["is_web"]:
        dsh = ops.read_dsh_base(root)
        for s in dsh.get("mcp_servers") or []:
            items.append({
                "name": str(s.get("name") or s.get("server") or ""),
                "kind": "mcp",
                "source": "dsh:8792",
                "enabled": True,
                "raw": str(s.get("command") or (f"{s.get('tool_count', 0)} tools ({s.get('source', 'builtin')})" if s.get("tool_count") else "")),
            })
        cli_notes = "DSH Sidecar (:8792) 热加载 MCP"
    elif pool == "antigravity":
        (_rc1, out1), (_rc2, out2) = await asyncio.gather(
            _run_short_cli([str(_real_home() / ".local/bin/agy"), "mcp", "list"], root),
            _run_short_cli([str(_real_home() / ".local/bin/agy"), "plugin", "list", "--json"], root),
        )
        items.extend(_parse_mcp_list_lines(out1, "agy mcp"))
        try:
            pl = json.loads(out2[out2.find("["):out2.rfind("]") + 1]) if "[" in out2 else []
            for p in pl:
                if isinstance(p, dict):
                    items.append({"name": str(p.get("name") or p.get("id") or ""), "kind": "plugin", "source": "agy plugin", "enabled": bool(p.get("enabled", True)), "raw": json.dumps(p)[:120]})
        except Exception:
            pass
        ext_dir = _real_home() / ".antigravity" / "extensions"
        if ext_dir.is_dir():
            ext_n = sum(1 for x in ext_dir.iterdir() if x.is_dir())
            items.append({"name": f"IDE 桌面扩展 ({ext_n} 个)", "kind": "ide-readonly", "source": "~/.antigravity/extensions", "enabled": True, "raw": "只读一览（Antigravity CLI 支持 agy mcp & agy plugin）"})
        cli_notes = "支持 agy mcp add/enable/disable/remove 与 agy plugin install"
    elif pool == "chatgpt":
        _rc, out = await _run_short_cli([str(_real_home() / ".local/bin/codex"), "mcp", "list", "--json"], root)
        try:
            data = json.loads(out[out.find("["):out.rfind("]") + 1]) if "[" in out else []
            for m in data:
                if isinstance(m, dict):
                    items.append({"name": str(m.get("name") or ""), "kind": "mcp", "source": "codex mcp", "enabled": bool(m.get("enabled", True)), "raw": str(m.get("transport") or m.get("command") or "")[:120]})
        except Exception:
            items.extend(_parse_mcp_list_lines(out, "codex mcp"))
        cli_notes = "支持 codex mcp add/remove"
    elif pool == "cursor":
        (_rc1, out1), (_rc2, out2) = await asyncio.gather(
            _run_short_cli([str(_real_home() / ".local/bin/agent"), "mcp", "list"], root),
            _run_short_cli([str(_real_home() / ".local/bin/cursor"), "--list-extensions"], root),
        )
        items.extend(_parse_mcp_list_lines(out1, "agent mcp"))
        for ln in out2.splitlines():
            s = ln.strip()
            if s and "." in s and " " not in s:
                items.append({"name": s, "kind": "extension", "source": "cursor --install-extension", "enabled": True, "raw": s})
        cli_notes = "支持 agent mcp/plugin 与 cursor --install-extension"
    elif pool == "claude":
        (_rc1, out1), (_rc2, out2) = await asyncio.gather(
            _run_short_cli([str(_real_home() / ".local/bin/claude"), "mcp", "list"], root),
            _run_short_cli([str(_real_home() / ".local/bin/claude"), "plugin", "list"], root),
        )
        items.extend(_parse_mcp_list_lines(out1, "claude mcp"))
        for ln in out2.splitlines():
            s = ln.strip()
            if s.startswith("❯"):
                items.append({"name": s.lstrip("❯").strip(), "kind": "plugin", "source": "claude plugin", "enabled": True, "raw": s})
        cli_notes = "支持 claude mcp add/remove 与 claude plugin install/enable/disable"
    elif pool == "workbuddy":
        cb = _codebuddy_bin()
        (_rc1, out1), (_rc2, out2) = await asyncio.gather(
            _run_short_cli([cb, "mcp", "list"], root),
            _run_short_cli([cb, "plugin", "list"], root),
        )
        items.extend(_parse_mcp_list_lines(out1, "codebuddy mcp"))
        for ln in out2.splitlines():
            s = ln.strip()
            if s and not s.startswith(("No ", "Plugin", "---")):
                items.append({"name": s.split()[0], "kind": "plugin", "source": "codebuddy plugin", "enabled": True, "raw": s[:120]})
        cli_notes = "支持 Node22 codebuddy mcp 与 codebuddy plugin install"

    skills_dir = root / ".agents" / "skills"
    if skills_dir.is_dir():
        skills_count = sum(1 for x in skills_dir.iterdir() if x.is_dir())
    return {
        "ok": True,
        "bot": model["id"],
        "pool": pool,
        "cli_notes": cli_notes,
        "skills_count": skills_count,
        "items": items,
    }


async def mutate_solo_extension(root: Path, bot: str, body: dict[str, Any]) -> dict[str, Any]:
    model = _model_entry(root, bot)
    pool = model["pool"]
    action = str(body.get("action") or "install").strip()
    kind = str(body.get("kind") or "mcp").strip()
    name = str(body.get("name") or "").strip()
    target = str(body.get("target") or "").strip()
    transport = str(body.get("transport") or "stdio").strip()
    if not name or not EXT_NAME_RE.match(name):
        raise ValueError("Invalid package/server name")

    if model["is_web"]:
        if action == "install":
            parts = shlex.split(target or f"npx -y {name}")
            return await ops.install_dsh_mcp(root, {"serverName": name, "command": parts[0], "args": parts[1:], "env": {}})
        if action == "remove":
            return await ops.uninstall_dsh_mcp(root, name)
        raise ValueError("DSH Web only supports install/remove")

    cmd: list[str] = []
    if pool == "antigravity":
        agy = str(_real_home() / ".local/bin/agy")
        if kind == "plugin":
            if action == "install":
                cmd = [agy, "plugin", "install", target or name]
            elif action in ("enable", "disable", "uninstall"):
                cmd = [agy, "plugin", action, name]
            elif action == "remove":
                cmd = [agy, "plugin", "uninstall", name]
        else:
            if action == "install":
                cmd = [agy, "mcp", "add", "-t", transport, name] + shlex.split(target or f"npx -y {name}")
            elif action in ("enable", "disable", "remove"):
                cmd = [agy, "mcp", action, name]
    elif pool == "chatgpt":
        codex = str(_real_home() / ".local/bin/codex")
        if action == "install":
            if target.startswith(("http://", "https://")):
                cmd = [codex, "mcp", "add", name, "--url", target]
            else:
                cmd = [codex, "mcp", "add", name, "--"] + shlex.split(target or f"npx -y {name}")
        elif action == "remove":
            cmd = [codex, "mcp", "remove", name]
    elif pool == "cursor":
        if kind == "extension":
            cur = str(_real_home() / ".local/bin/cursor")
            cmd = [cur, "--install-extension" if action == "install" else "--uninstall-extension", name]
        else:
            ag = str(_real_home() / ".local/bin/agent")
            cmd = [ag, kind if kind in ("mcp", "plugin") else "mcp", "add" if action == "install" else action, name]
            if action == "install":
                cmd += shlex.split(target or f"npx -y {name}")
    elif pool == "claude":
        cl = str(_real_home() / ".local/bin/claude")
        if kind == "plugin":
            cmd = [cl, "plugin", "uninstall" if action == "remove" else action, target or name]
        else:
            cmd = [cl, "mcp", "add" if action == "install" else action, name]
            if action == "install":
                cmd += shlex.split(target or f"npx -y {name}")
    elif pool == "workbuddy":
        cb = _codebuddy_bin()
        if kind == "plugin":
            cmd = [cb, "plugin", "uninstall" if action == "remove" else action, target or name]
        else:
            cmd = [cb, "mcp", "add" if action == "install" else action, name]
            if action == "install":
                cmd += shlex.split(target or f"npx -y {name}")

    if not cmd:
        raise ValueError(f"Unsupported action={action} kind={kind} for {pool}")
    rc, out = await _run_short_cli(cmd, root)
    if rc != 0:
        raise RuntimeError(f"Command failed (rc={rc}): {out[-400:]}")
    return {"ok": True, "command": " ".join(cmd), "output": out}
