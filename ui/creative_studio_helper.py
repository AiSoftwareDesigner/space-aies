#!/usr/bin/env python3
"""Chat-first AI Creative Studio backend: sessions, uploads, Range media streaming, AI director routing, ComfyUI H3 / Google Flow / ffmpeg composition."""
from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import mimetypes
import os
import re
import shutil
import sqlite3
import subprocess
import time
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any

import host_bridge_helper as host_bridge
import pools_helper as pools
import solo_helper as solo
import video_bases_helper as video_bases

SAFE_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,120}$")
MAX_UPLOAD_BYTES = 30 * 1024 * 1024

ENGINE_CATALOG: list[dict[str, Any]] = [
    {"id": "auto", "label": "Auto 导演编排", "mode": "auto", "kind": "director", "desc": "自动规划分镜并路由最优底座"},
    {"id": "flow-video", "label": "Google Flow · Veo 3.1 / Omni", "mode": "video", "kind": "web", "platform_id": "flow-video"},
    {"id": "h3-gpu", "label": "本地双卡 H3 (gpu-vm01 / win-omen)", "mode": "video", "kind": "gpu", "platform_id": "h3-gpu"},
    {"id": "flow-image", "label": "Nano Banana 3 · 图像创作", "mode": "image", "kind": "web", "platform_id": "flow-image"},
    {"id": "flow-music", "label": "Flow Music · Lyria 作曲", "mode": "music", "kind": "web", "platform_id": "flow-music"},
    {"id": "notebook", "label": "导演脚本 & 分镜规划 (Agent)", "mode": "research", "kind": "agent", "platform_id": "notebook"},
]

QUICK_TEMPLATES: list[dict[str, str]] = [
    {
        "id": "t-video-chase",
        "title": "分镜首尾帧生视频",
        "tag": "Veo / H3",
        "engine": "flow-video",
        "mode": "video",
        "prompt": "赛博雨夜霓虹巷口追逐镜头，主角穿黑色机能风衣，35mm 低机位跟拍，积水反光细腻，电影级光影",
    },
    {
        "id": "t-char-sheet",
        "title": "角色三视图一致性锁定",
        "tag": "Banana 3",
        "engine": "flow-image",
        "mode": "image",
        "prompt": "生成角色三视图设定图（正面、侧面、背面全身照），干净浅灰摄影棚背景，服装细节高度一致，面部五官清晰",
    },
    {
        "id": "t-bgm",
        "title": "无版权短剧 BGM 定制",
        "tag": "Lyria 4",
        "engine": "flow-music",
        "mode": "music",
        "prompt": "120 BPM 紧张悬疑赛博电子鼓配乐，前 5 秒铺垫低音脉冲，后段节奏逐步推进，适合追逐短剧高潮",
    },
    {
        "id": "t-director-60s",
        "title": "60 秒热点短剧脚本拆解",
        "tag": "Auto 导演",
        "engine": "auto",
        "mode": "auto",
        "prompt": "帮我按 60 秒竖屏短剧结构拆解 4 个分镜脚本，每镜标注 Veo 3.1 / Nano Banana 3 / Lyria 提示词与画面衔接点：",
    },
]

_ACTIVE_TASKS: dict[str, asyncio.Task[Any]] = {}


def _db_path(root: Path) -> Path:
    p = root / "state" / "creative_studio.sqlite"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def _assets_root(root: Path) -> Path:
    p = root / "state" / "creative_assets"
    p.mkdir(parents=True, exist_ok=True)
    return p


@contextlib.contextmanager
def _studio_db(root: Path):
    con = sqlite3.connect(str(_db_path(root)), timeout=30)
    con.row_factory = sqlite3.Row
    try:
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA busy_timeout=30000")
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS creative_sessions (
                session_id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                mode TEXT NOT NULL DEFAULT 'auto',
                engine TEXT NOT NULL DEFAULT 'auto',
                account TEXT NOT NULL DEFAULT '',
                aspect TEXT NOT NULL DEFAULT '16:9',
                duration_sec INTEGER NOT NULL DEFAULT 8,
                node_pref TEXT NOT NULL DEFAULT 'auto',
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                deleted INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS creative_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                role TEXT NOT NULL,
                text TEXT NOT NULL DEFAULT '',
                meta_json TEXT NOT NULL DEFAULT '{}',
                attachments_json TEXT NOT NULL DEFAULT '[]',
                assets_json TEXT NOT NULL DEFAULT '[]',
                job_id TEXT NOT NULL DEFAULT '',
                created_at REAL NOT NULL
            )
            """
        )
        con.execute(
            "CREATE INDEX IF NOT EXISTS idx_cm_session ON creative_messages(session_id, id)"
        )
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS creative_assets (
                asset_id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL,
                kind TEXT NOT NULL,
                role_tag TEXT NOT NULL DEFAULT 'output',
                filename TEXT NOT NULL,
                mime TEXT NOT NULL DEFAULT 'application/octet-stream',
                rel_path TEXT NOT NULL,
                size_bytes INTEGER NOT NULL DEFAULT 0,
                width INTEGER NOT NULL DEFAULT 0,
                height INTEGER NOT NULL DEFAULT 0,
                duration_sec REAL NOT NULL DEFAULT 0,
                engine TEXT NOT NULL DEFAULT '',
                meta_json TEXT NOT NULL DEFAULT '{}',
                created_at REAL NOT NULL
            )
            """
        )
        con.execute(
            "CREATE INDEX IF NOT EXISTS idx_ca_session ON creative_assets(session_id, created_at)"
        )
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS creative_jobs (
                job_id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL,
                user_msg_id INTEGER NOT NULL DEFAULT 0,
                assistant_msg_id INTEGER NOT NULL DEFAULT 0,
                engine TEXT NOT NULL,
                mode TEXT NOT NULL,
                account TEXT NOT NULL DEFAULT '',
                node_id TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'queued',
                progress INTEGER NOT NULL DEFAULT 0,
                stage TEXT NOT NULL DEFAULT '',
                detail TEXT NOT NULL DEFAULT '',
                error TEXT NOT NULL DEFAULT '',
                output_assets_json TEXT NOT NULL DEFAULT '[]',
                request_json TEXT NOT NULL DEFAULT '{}',
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            )
            """
        )
        con.execute(
            "CREATE INDEX IF NOT EXISTS idx_cj_session ON creative_jobs(session_id, created_at)"
        )
        con.commit()
        yield con
        con.commit()
    finally:
        con.close()


def _safe_json_load(raw: str | None, fallback: Any) -> Any:
    if not raw:
        return fallback
    try:
        return json.loads(raw)
    except Exception:
        return fallback


def _asset_row_to_dict(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    r = dict(row)
    aid = str(r.get("asset_id") or "")
    meta = _safe_json_load(r.get("meta_json"), {}) if isinstance(r.get("meta_json"), str) else (r.get("meta_json") or {})
    return {
        "asset_id": aid,
        "session_id": str(r.get("session_id") or ""),
        "kind": str(r.get("kind") or "image"),
        "role_tag": str(r.get("role_tag") or "output"),
        "filename": str(r.get("filename") or aid),
        "mime": str(r.get("mime") or "application/octet-stream"),
        "size_bytes": int(r.get("size_bytes") or 0),
        "width": int(r.get("width") or 0),
        "height": int(r.get("height") or 0),
        "duration_sec": float(r.get("duration_sec") or 0.0),
        "engine": str(r.get("engine") or ""),
        "url": f"/api/creative/assets/{urllib.parse.quote(aid)}",
        "meta": meta if isinstance(meta, dict) else {},
        "created_at": float(r.get("created_at") or 0.0),
    }


def _job_row_to_dict(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    r = dict(row)
    return {
        "job_id": str(r.get("job_id") or ""),
        "session_id": str(r.get("session_id") or ""),
        "user_msg_id": int(r.get("user_msg_id") or 0),
        "assistant_msg_id": int(r.get("assistant_msg_id") or 0),
        "engine": str(r.get("engine") or "auto"),
        "mode": str(r.get("mode") or "auto"),
        "account": str(r.get("account") or ""),
        "node_id": str(r.get("node_id") or ""),
        "status": str(r.get("status") or "queued"),
        "progress": int(r.get("progress") or 0),
        "stage": str(r.get("stage") or ""),
        "detail": str(r.get("detail") or ""),
        "error": str(r.get("error") or ""),
        "output_assets": _safe_json_load(r.get("output_assets_json"), []),
        "request": _safe_json_load(r.get("request_json"), {}),
        "created_at": float(r.get("created_at") or 0.0),
        "updated_at": float(r.get("updated_at") or 0.0),
    }


def _ensure_default_session(root: Path) -> None:
    with _studio_db(root) as con:
        cnt = con.execute("SELECT COUNT(*) FROM creative_sessions WHERE deleted = 0").fetchone()[0]
        if int(cnt or 0) > 0:
            return
        now = time.time()
        sid = f"cs_{uuid.uuid4().hex[:10]}"
        con.execute(
            """
            INSERT INTO creative_sessions (session_id, title, mode, engine, account, aspect, duration_sec, node_pref, created_at, updated_at, deleted)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
            """,
            (sid, "默认创作对话", "auto", "auto", "demopro01@gmail.com", "16:9", 8, "auto", now, now),
        )


def _get_bootstrap_context(root: Path) -> dict[str, Any]:
    try:
        vb = video_bases.build_video_bases_payload(root)
    except Exception:
        vb = {"summary": {}, "hardware_bases": [], "platforms": [], "switch_options": []}
    platforms = vb.get("platforms") or []
    hw_bases = vb.get("hardware_bases") or []
    switch_opts = vb.get("switch_options") or []
    platform_bindings = {}
    for p in platforms:
        pid = str(p.get("id") or "")
        if pid:
            platform_bindings[pid] = p.get("active_account") or {}
    return {
        "summary": vb.get("summary") or {},
        "hardware_bases": [
            {
                "id": b.get("id"),
                "order": b.get("order"),
                "name": b.get("name"),
                "category": b.get("category"),
                "gpu_spec": b.get("gpu_spec"),
                "default_status": b.get("default_status"),
                "probe": b.get("probe") or {},
            }
            for b in hw_bases
        ],
        "platforms": [
            {
                "id": p.get("id"),
                "domain": p.get("domain"),
                "name": p.get("name"),
                "url": p.get("url"),
                "models": p.get("models") or [],
                "aggregated_capacity": p.get("aggregated_capacity") or "",
                "active_account": p.get("active_account") or {},
            }
            for p in platforms
        ],
        "platform_bindings": platform_bindings,
        "switch_options": switch_opts,
        "engines": ENGINE_CATALOG,
        "templates": QUICK_TEMPLATES,
    }


def list_sessions(root: Path) -> dict[str, Any]:
    _ensure_default_session(root)
    with _studio_db(root) as con:
        rows = con.execute(
            "SELECT * FROM creative_sessions WHERE deleted = 0 ORDER BY updated_at DESC, created_at DESC"
        ).fetchall()
        sessions = []
        for r in rows:
            d = dict(r)
            sid = d["session_id"]
            msg_cnt = con.execute("SELECT COUNT(*) FROM creative_messages WHERE session_id = ?", (sid,)).fetchone()[0]
            asset_cnt = con.execute("SELECT COUNT(*) FROM creative_assets WHERE session_id = ?", (sid,)).fetchone()[0]
            run_cnt = con.execute(
                "SELECT COUNT(*) FROM creative_jobs WHERE session_id = ? AND status IN ('queued', 'running')",
                (sid,),
            ).fetchone()[0]
            last_asset = con.execute(
                "SELECT * FROM creative_assets WHERE session_id = ? ORDER BY created_at DESC LIMIT 1",
                (sid,),
            ).fetchone()
            d["message_count"] = int(msg_cnt or 0)
            d["asset_count"] = int(asset_cnt or 0)
            d["running_jobs"] = int(run_cnt or 0)
            d["latest_asset"] = _asset_row_to_dict(last_asset) if last_asset else None
            sessions.append(d)
    ctx = _get_bootstrap_context(root)
    return {"ok": True, "sessions": sessions, **ctx}


def create_session(root: Path, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    body = payload if isinstance(payload, dict) else {}
    now = time.time()
    sid = f"cs_{uuid.uuid4().hex[:10]}"
    title = str(body.get("title") or "").strip()[:100] or f"新创作 · {time.strftime('%m-%d %H:%M')}"
    mode = str(body.get("mode") or "auto").strip() or "auto"
    engine = str(body.get("engine") or "auto").strip() or "auto"
    account = str(body.get("account") or "demopro01@gmail.com").strip()
    aspect = str(body.get("aspect") or "16:9").strip() or "16:9"
    try:
        duration_sec = max(2, min(120, int(body.get("duration_sec") or 8)))
    except Exception:
        duration_sec = 8
    node_pref = str(body.get("node_pref") or "auto").strip() or "auto"

    with _studio_db(root) as con:
        con.execute(
            """
            INSERT INTO creative_sessions (session_id, title, mode, engine, account, aspect, duration_sec, node_pref, created_at, updated_at, deleted)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
            """,
            (sid, title, mode, engine, account, aspect, duration_sec, node_pref, now, now),
        )
        row = con.execute("SELECT * FROM creative_sessions WHERE session_id = ?", (sid,)).fetchone()
    return {"ok": True, "session": dict(row)}


def update_session(root: Path, session_id: str, patch: dict[str, Any]) -> dict[str, Any]:
    if not SAFE_ID_RE.match(session_id or ""):
        raise ValueError("Invalid session_id")
    allowed = {"title", "mode", "engine", "account", "aspect", "duration_sec", "node_pref"}
    clean: dict[str, Any] = {}
    for k, v in (patch or {}).items():
        if k not in allowed:
            continue
        if k == "duration_sec":
            clean[k] = max(2, min(120, int(v or 8)))
        else:
            clean[k] = str(v or "").strip()[:120]
    if not clean:
        return get_session_detail(root, session_id)
    clean["updated_at"] = time.time()
    sets = ", ".join(f"{k} = ?" for k in clean)
    vals = list(clean.values()) + [session_id]
    with _studio_db(root) as con:
        cur = con.execute(f"UPDATE creative_sessions SET {sets} WHERE session_id = ? AND deleted = 0", vals)
        if cur.rowcount == 0:
            raise KeyError("Session not found")
        row = con.execute("SELECT * FROM creative_sessions WHERE session_id = ?", (session_id,)).fetchone()
    return {"ok": True, "session": dict(row)}


def delete_session(root: Path, session_id: str) -> dict[str, Any]:
    if not SAFE_ID_RE.match(session_id or ""):
        raise ValueError("Invalid session_id")
    with _studio_db(root) as con:
        cur = con.execute(
            "UPDATE creative_sessions SET deleted = 1, updated_at = ? WHERE session_id = ?",
            (time.time(), session_id),
        )
        if cur.rowcount == 0:
            raise KeyError("Session not found")
    return {"ok": True, "session_id": session_id}


def get_session_detail(root: Path, session_id: str) -> dict[str, Any]:
    if not SAFE_ID_RE.match(session_id or ""):
        raise ValueError("Invalid session_id")
    with _studio_db(root) as con:
        srow = con.execute(
            "SELECT * FROM creative_sessions WHERE session_id = ? AND deleted = 0",
            (session_id,),
        ).fetchone()
        if not srow:
            raise KeyError("Session not found")
        asset_rows = con.execute(
            "SELECT * FROM creative_assets WHERE session_id = ? ORDER BY created_at DESC",
            (session_id,),
        ).fetchall()
        assets_map: dict[str, dict[str, Any]] = {}
        assets_list: list[dict[str, Any]] = []
        for ar in asset_rows:
            ad = _asset_row_to_dict(ar)
            assets_map[ad["asset_id"]] = ad
            assets_list.append(ad)

        job_rows = con.execute(
            "SELECT * FROM creative_jobs WHERE session_id = ? ORDER BY created_at DESC LIMIT 40",
            (session_id,),
        ).fetchall()
        jobs_list = [_job_row_to_dict(j) for j in job_rows]
        jobs_by_id = {j["job_id"]: j for j in jobs_list}

        msg_rows = con.execute(
            "SELECT * FROM creative_messages WHERE session_id = ? ORDER BY id ASC",
            (session_id,),
        ).fetchall()
        messages = []
        for mr in msg_rows:
            md = dict(mr)
            att_ids = _safe_json_load(md.get("attachments_json"), [])
            out_ids = _safe_json_load(md.get("assets_json"), [])
            jid = str(md.get("job_id") or "")
            messages.append({
                "id": int(md["id"]),
                "session_id": sid_str(md["session_id"]),
                "role": str(md["role"]),
                "text": str(md["text"] or ""),
                "meta": _safe_json_load(md.get("meta_json"), {}),
                "attachments": [assets_map[x] for x in att_ids if x in assets_map],
                "assets": [assets_map[x] for x in out_ids if x in assets_map],
                "job_id": jid,
                "job": jobs_by_id.get(jid),
                "created_at": float(md["created_at"] or 0.0),
            })
    return {
        "ok": True,
        "session": dict(srow),
        "messages": messages,
        "assets": assets_list,
        "jobs": jobs_list,
    }


def sid_str(v: Any) -> str:
    return str(v or "")


def _probe_media_meta(fpath: Path, kind: str) -> tuple[int, int, float]:
    width, height, dur = 0, 0, 0.0
    if kind == "image":
        try:
            from PIL import Image
            with Image.open(fpath) as im:
                width, height = im.size
            return int(width), int(height), 0.0
        except Exception:
            pass
    ffprobe_bin = shutil.which("ffprobe")
    if ffprobe_bin and kind in ("video", "audio"):
        try:
            res = subprocess.run(
                [ffprobe_bin, "-v", "quiet", "-print_format", "json", "-show_streams", "-show_format", str(fpath)],
                capture_output=True,
                text=True,
                timeout=6,
            )
            if res.returncode == 0 and res.stdout.strip():
                info = json.loads(res.stdout)
                for st in info.get("streams") or []:
                    if not width and st.get("width"):
                        width = int(st.get("width") or 0)
                        height = int(st.get("height") or 0)
                    if not dur and st.get("duration"):
                        dur = float(st.get("duration") or 0.0)
                if not dur and isinstance(info.get("format"), dict) and info["format"].get("duration"):
                    dur = float(info["format"]["duration"] or 0.0)
        except Exception:
            pass
    return width, height, round(dur, 2)


def _infer_kind(mime: str, filename: str) -> str:
    ml = (mime or "").lower()
    fn = (filename or "").lower()
    if ml.startswith("video/") or fn.endswith((".mp4", ".mov", ".webm", ".mkv")):
        return "video"
    if ml.startswith("audio/") or fn.endswith((".wav", ".mp3", ".ogg", ".m4a", ".aac", ".flac")):
        return "audio"
    return "image"


def save_asset_bytes(
    root: Path,
    session_id: str,
    *,
    filename: str,
    mime: str = "",
    raw_bytes: bytes,
    role_tag: str = "reference",
    kind: str = "",
    engine: str = "",
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if not SAFE_ID_RE.match(session_id or ""):
        raise ValueError("Invalid session_id")
    if not raw_bytes:
        raise ValueError("Empty upload bytes")
    if len(raw_bytes) > MAX_UPLOAD_BYTES:
        raise ValueError(f"Asset exceeds {MAX_UPLOAD_BYTES // (1024 * 1024)}MB limit")

    base_name = Path(str(filename or "asset.bin")).name
    safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", base_name).strip("._") or "asset.bin"
    guessed_mime = mime or (mimetypes.guess_type(safe_name)[0] or "application/octet-stream")
    real_kind = kind or _infer_kind(guessed_mime, safe_name)

    aid = f"ca_{uuid.uuid4().hex[:12]}"
    sess_dir = (_assets_root(root) / session_id).resolve()
    sess_dir.mkdir(parents=True, exist_ok=True)
    disk_name = f"{aid}_{safe_name}"
    dest = (sess_dir / disk_name).resolve()
    if sess_dir not in dest.parents:
        raise ValueError("Unsafe asset path")
    dest.write_bytes(raw_bytes)

    rel_path = f"{session_id}/{disk_name}"
    w, h, dur = _probe_media_meta(dest, real_kind)
    now = time.time()
    meta_json = json.dumps(meta or {}, ensure_ascii=False)
    with _studio_db(root) as con:
        con.execute(
            """
            INSERT INTO creative_assets (asset_id, session_id, kind, role_tag, filename, mime, rel_path, size_bytes, width, height, duration_sec, engine, meta_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (aid, session_id, real_kind, str(role_tag or "reference"), safe_name, guessed_mime, rel_path, len(raw_bytes), w, h, dur, str(engine or ""), meta_json, now),
        )
        con.execute("UPDATE creative_sessions SET updated_at = ? WHERE session_id = ?", (now, session_id))
        row = con.execute("SELECT * FROM creative_assets WHERE asset_id = ?", (aid,)).fetchone()
    return _asset_row_to_dict(row)


def save_uploaded_asset(
    root: Path,
    session_id: str,
    *,
    filename: str,
    mime: str = "",
    data_b64: str,
    role_tag: str = "reference",
    kind: str = "",
) -> dict[str, Any]:
    raw_txt = str(data_b64 or "").strip()
    if not raw_txt:
        raise ValueError("Missing data_b64")
    if raw_txt.startswith("data:") and "," in raw_txt:
        hdr, raw_txt = raw_txt.split(",", 1)
        if not mime and ";" in hdr:
            mime = hdr[5:].split(";", 1)[0].strip()
    try:
        raw_bytes = base64.b64decode(raw_txt, validate=False)
    except Exception as exc:
        raise ValueError(f"Invalid base64 payload: {exc}") from exc
    return save_asset_bytes(
        root,
        session_id,
        filename=filename,
        mime=mime,
        raw_bytes=raw_bytes,
        role_tag=role_tag,
        kind=kind,
    )


def resolve_asset_file(root: Path, asset_id: str) -> tuple[Path, str, str]:
    if not SAFE_ID_RE.match(asset_id or ""):
        raise ValueError("Invalid asset_id")
    with _studio_db(root) as con:
        row = con.execute("SELECT * FROM creative_assets WHERE asset_id = ?", (asset_id,)).fetchone()
    if not row:
        raise FileNotFoundError("Asset not found")
    base = _assets_root(root).resolve()
    fpath = (base / str(row["rel_path"])).resolve()
    if base not in fpath.parents or not fpath.is_file():
        raise FileNotFoundError("Asset file missing on disk")
    return fpath, str(row["mime"] or "application/octet-stream"), str(row["filename"] or asset_id)


def _update_job(
    root: Path,
    job_id: str,
    *,
    status: str | None = None,
    progress: int | None = None,
    stage: str | None = None,
    detail: str | None = None,
    error: str | None = None,
    node_id: str | None = None,
    account: str | None = None,
    output_assets: list[str] | None = None,
) -> dict[str, Any]:
    fields: dict[str, Any] = {"updated_at": time.time()}
    if status is not None:
        fields["status"] = status
    if progress is not None:
        fields["progress"] = max(0, min(100, int(progress)))
    if stage is not None:
        fields["stage"] = stage
    if detail is not None:
        fields["detail"] = detail
    if error is not None:
        fields["error"] = error
    if node_id is not None:
        fields["node_id"] = node_id
    if account is not None:
        fields["account"] = account
    if output_assets is not None:
        fields["output_assets_json"] = json.dumps(output_assets, ensure_ascii=False)
    sets = ", ".join(f"{k} = ?" for k in fields)
    vals = list(fields.values()) + [job_id]
    with _studio_db(root) as con:
        con.execute(f"UPDATE creative_jobs SET {sets} WHERE job_id = ?", vals)
        row = con.execute("SELECT * FROM creative_jobs WHERE job_id = ?", (job_id,)).fetchone()
    return _job_row_to_dict(row)


def _update_assistant_message(
    root: Path,
    msg_id: int,
    *,
    text: str | None = None,
    meta: dict[str, Any] | None = None,
    assets: list[str] | None = None,
) -> None:
    fields: dict[str, Any] = {}
    if text is not None:
        fields["text"] = text
    if meta is not None:
        fields["meta_json"] = json.dumps(meta, ensure_ascii=False)
    if assets is not None:
        fields["assets_json"] = json.dumps(assets, ensure_ascii=False)
    if not fields:
        return
    sets = ", ".join(f"{k} = ?" for k in fields)
    vals = list(fields.values()) + [msg_id]
    with _studio_db(root) as con:
        con.execute(f"UPDATE creative_messages SET {sets} WHERE id = ?", vals)


def _is_job_cancelled(root: Path, job_id: str) -> bool:
    with _studio_db(root) as con:
        row = con.execute("SELECT status FROM creative_jobs WHERE job_id = ?", (job_id,)).fetchone()
    return bool(row and str(row["status"]) == "cancelled")


def _pick_live_agent_bot(root: Path) -> tuple[str, str]:
    try:
        models = solo.list_solo_models(root)
    except Exception:
        return "geminiweb", ""
    prefer_order = ("geminiweb", "antigravity", "chatgptweb", "cursor", "claude", "workbuddy", "chatgpt")
    by_id = {m["id"]: m for m in models}
    for bid in prefer_order:
        m = by_id.get(bid)
        if m and int(m.get("ok_count") or 0) > 0:
            return bid, ""
    for m in models:
        if int(m.get("ok_count") or 0) > 0:
            return m["id"], ""
    return "geminiweb", ""


def _detect_x11_display() -> str:
    env_disp = str(os.environ.get("DISPLAY") or "").strip()
    if env_disp:
        return env_disp
    xdir = Path("/tmp/.X11-unix")
    if xdir.is_dir():
        if (xdir / "X98").exists():
            return ":98"
        for sock in sorted(xdir.glob("X*")):
            num = sock.name[1:]
            if num.isdigit():
                return f":{num}"
    return ""


def _resolve_google_media_account(root: Path, requested: str = "") -> tuple[str, str, int]:
    """Return (email, slug, proxy_port) for Google Flow/Image/Music."""
    email = str(requested or "").strip()
    if not email:
        try:
            vb = video_bases.build_video_bases_payload(root)
            for p in vb.get("platforms") or []:
                if p.get("id") == "flow-video":
                    email = str((p.get("active_account") or {}).get("email") or "")
                    break
        except Exception:
            pass
    if not email:
        email = "demopro01@gmail.com"
    local_part = email.split("@", 1)[0]
    gm_dir = root / "state/email_web_profiles/gmail"
    slug = local_part.replace(".", "") if email == "demoedu01@edu.example.com" else local_part
    for cand in (local_part, local_part.replace(".", ""), local_part.replace(".", "_")):
        if (gm_dir / cand).is_dir():
            slug = cand
            break

    proxy_port = 0
    cfg_path = root / "bots/google-media/config.json"
    if cfg_path.is_file():
        try:
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            canon_req = email.strip().lower().replace(".", "")
            for a in cfg.get("accounts") or []:
                a_em = str(a.get("email") or "").strip().lower()
                if a_em == email.strip().lower() or a_em.replace(".", "") == canon_req:
                    if a.get("proxy_port"):
                        proxy_port = int(a["proxy_port"])
                    break
        except Exception:
            pass
    if not proxy_port:
        try:
            import google_sso_vault as gsv
            pinned = gsv.resolve_pinned_proxy(root, email, auto_assign=False)
            if pinned and pinned.get("proxy_port"):
                proxy_port = int(pinned["proxy_port"])
        except Exception:
            pass
    return email, slug, (proxy_port or 7890)


def _dimensions_for_aspect(aspect: str, engine: str) -> tuple[int, int]:
    a = (aspect or "16:9").strip()
    if engine == "h3-gpu":
        if a == "9:16":
            return 768, 1344
        if a == "1:1":
            return 960, 960
        return 1280, 720
    if a == "9:16":
        return 720, 1280
    if a == "1:1":
        return 1024, 1024
    return 1280, 720


async def _run_director_plan(
    root: Path,
    prompt: str,
    *,
    mode: str,
    aspect: str,
    duration_sec: int,
    attachments: list[dict[str, Any]],
) -> tuple[str, dict[str, Any]]:
    bot, acct = _pick_live_agent_bot(root)
    att_desc = ", ".join(f"{a['filename']}({a['role_tag']})" for a in attachments) or "无"
    sys_prompt = (
        "你是 AI 创作工坊的首席导演编排 Agent。请把用户的创作需求拆解为精炼的可执行导演方案：\n"
        f"- 当前偏好画幅: {aspect}, 时长: {duration_sec}s, 模式: {mode}, 已附参考素材: {att_desc}\n"
        "- 请用中文给出简明分镜描述、画面提示词（中英双语可直接复制给 Veo 3.1 / MiniMax H3 / Nano Banana 3）、以及配乐建议。\n"
        "- 并在末尾附上一个 ```json 代码块，字段包含: "
        '{"recommended_engine":"flow-video|h3-gpu|flow-image|flow-music","visual_prompt":"...","bgm_prompt":"...","aspect":"' + aspect + '","duration_sec":' + str(duration_sec) + "}\n\n"
        f"用户需求：{prompt}"
    )
    res = await solo.execute_solo_chat(
        root,
        bot,
        acct,
        sys_prompt,
        project_id="creative-studio",
        timeout_override=95.0,
        ephemeral=True,
    )
    reply = str(res.get("reply") or "").strip()
    if not res.get("ok") or not reply:
        fallback_json = {
            "recommended_engine": "flow-video" if mode in ("auto", "video") else ("flow-image" if mode == "image" else "flow-music"),
            "visual_prompt": prompt,
            "bgm_prompt": f"cinematic background score matching: {prompt[:80]}",
            "aspect": aspect,
            "duration_sec": duration_sec,
        }
        txt = (
            f"已整理基础导演执行参数（智能体规划暂未返回，已直通创作参数；原因: {reply[:100] or 'agent_unavailable'}）：\n\n"
            f"```json\n{json.dumps(fallback_json, ensure_ascii=False, indent=2)}\n```"
        )
        return txt, {"bot": bot, "planned": False, "spec": fallback_json}

    spec: dict[str, Any] = {}
    m = re.search(r"```json\s*(\{[\s\S]*?\})\s*```", reply)
    if m:
        try:
            spec = json.loads(m.group(1))
        except Exception:
            spec = {}
    return reply, {"bot": bot, "account": res.get("account") or acct, "planned": True, "spec": spec}


def _execute_h3_comfy_sync(
    root: Path,
    job_id: str,
    session_id: str,
    *,
    prompt: str,
    aspect: str,
    duration_sec: int,
    node_pref: str,
) -> dict[str, Any]:
    width, height = _dimensions_for_aspect(aspect, "h3-gpu")
    frames_raw = max(5, round(max(2, min(10, duration_sec)) * 24))
    length_frames = frames_raw + (5 - (frames_raw % 17)) % 17
    seed = int(time.time() * 1000) % 2147483647

    candidates = [
        {"id": "gpu-vm01", "url": "http://127.0.0.1:8190"},
        {"id": "win-omen", "url": "http://127.0.0.1:8189"},
        {"id": "win-omen", "url": "http://192.168.1.20:8188"},
    ]
    if node_pref == "win-omen":
        candidates = [c for c in candidates if c["id"] == "win-omen"]
    elif node_pref == "gpu-vm01":
        candidates = [c for c in candidates if c["id"] == "gpu-vm01"]

    script = r"""
import base64, json, sys, time, urllib.parse, urllib.request
args = json.loads(base64.b64decode(sys.argv[1]).decode("utf-8"))
candidates = args["candidates"]

def _http(url, payload=None, timeout=8):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data, method="POST" if data is not None else "GET")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=timeout) as r:
        return r.read()

picked = None
errors = []
for c in candidates:
    try:
        st = json.loads(_http(c["url"] + "/system_stats", timeout=4))
        q = json.loads(_http(c["url"] + "/queue", timeout=4))
        picked = {
            "id": c["id"],
            "url": c["url"],
            "running": len(q.get("queue_running") or []),
            "pending": len(q.get("queue_pending") or []),
            "gpu": ((st.get("devices") or [{}])[0]).get("name", c["id"]),
        }
        break
    except Exception as exc:
        errors.append(f"{c['id']}({c['url']}): {exc}")

if not picked:
    print(json.dumps({"ok": False, "error": "GPU 节点 ComfyUI 均未连通: " + "; ".join(errors)}, ensure_ascii=False))
    sys.exit(0)

wf = {
    "119": {"class_type": "VAELoader", "inputs": {"vae_name": "minimax_h3_video_vae_int8_convrot.safetensors"}},
    "120": {"class_type": "VAELoader", "inputs": {"vae_name": "minimax_h3_audio_vae_fp32.safetensors"}},
    "127": {"class_type": "UNETLoader", "inputs": {"unet_name": "minimax_h3_fl2va_pruned_w4a8_mixed.safetensors", "weight_dtype": "default"}},
    "128": {"class_type": "CLIPLoader", "inputs": {"clip_name": "qwen3vl_32b_minimax_h3_w4a8_mixed.safetensors", "type": "minimax", "device": "default"}},
    "131": {"class_type": "MiniMaxH3ImageToVideo", "inputs": {"clip": ["128", 0], "vae": ["119", 0], "prompt": args["prompt"], "width": args["width"], "height": args["height"], "length": args["length"]}},
    "123": {"class_type": "KSamplerSelect", "inputs": {"sampler_name": "res_multistep"}},
    "129": {"class_type": "RandomNoise", "inputs": {"noise_seed": args["seed"]}},
    "134": {"class_type": "LoraLoaderModelOnly", "inputs": {"model": ["127", 0], "lora_name": "minimax_h3_fl2v_turbo_4step_v1.0_768p_comfyui_bf16.safetensors", "strength_model": 1.0}},
    "124": {"class_type": "BasicScheduler", "inputs": {"model": ["134", 0], "scheduler": "simple", "steps": 4, "denoise": 1.0}},
    "126": {"class_type": "BasicGuider", "inputs": {"model": ["134", 0], "conditioning": ["131", 0]}},
    "125": {"class_type": "SamplerCustomAdvanced", "inputs": {"noise": ["129", 0], "guider": ["126", 0], "sampler": ["123", 0], "sigmas": ["124", 0], "latent_image": ["131", 1]}},
    "122": {"class_type": "VAEDecode", "inputs": {"samples": ["125", 0], "vae": ["119", 0]}},
    "121": {"class_type": "VAEDecodeAudio", "inputs": {"samples": ["125", 0], "vae": ["120", 0]}},
    "130": {"class_type": "CreateVideo", "inputs": {"images": ["122", 0], "audio": ["121", 0], "fps": 24.0}},
    "92": {"class_type": "SaveVideo", "inputs": {"video": ["130", 0], "filename_prefix": args["prefix"], "format": "auto", "codec": "auto"}},
}

sub = json.loads(_http(picked["url"] + "/prompt", {"prompt": wf}, timeout=12))
pid = sub.get("prompt_id") or ""
if not pid:
    print(json.dumps({"ok": False, "node": picked, "error": f"ComfyUI 未返回 prompt_id: {sub}"}, ensure_ascii=False))
    sys.exit(0)

deadline = time.time() + 260
out_item = None
while time.time() < deadline:
    time.sleep(3.5)
    hist = json.loads(_http(picked["url"] + "/history/" + urllib.parse.quote(pid), timeout=8))
    if pid in hist:
        rec = hist[pid]
        outputs = rec.get("outputs") or {}
        for nid, node_out in outputs.items():
            for key in ("videos", "gifs", "images"):
                items = node_out.get(key) or []
                if items:
                    out_item = items[0]
                    break
            if out_item:
                break
        if out_item:
            break
        st_info = rec.get("status") or {}
        if st_info.get("status_str") == "error":
            print(json.dumps({"ok": False, "node": picked, "error": f"ComfyUI 推理报错: {st_info}"}, ensure_ascii=False))
            sys.exit(0)

if not out_item:
    print(json.dumps({"ok": False, "node": picked, "prompt_id": pid, "error": "等待 ComfyUI 推理超时 (260s)"}, ensure_ascii=False))
    sys.exit(0)

qstr = urllib.parse.urlencode({
    "filename": out_item["filename"],
    "subfolder": out_item.get("subfolder", ""),
    "type": out_item.get("type", "output"),
})
media_bytes = _http(picked["url"] + "/view?" + qstr, timeout=30)
print(json.dumps({
    "ok": True,
    "node": picked,
    "prompt_id": pid,
    "filename": out_item["filename"],
    "bytes_b64": base64.b64encode(media_bytes).decode("ascii"),
}, ensure_ascii=False))
"""
    b_code = base64.b64encode(script.encode("utf-8")).decode("ascii")
    b_arg = base64.b64encode(
        json.dumps(
            {
                "candidates": candidates,
                "prompt": prompt,
                "width": width,
                "height": height,
                "length": length_frames,
                "seed": seed,
                "prefix": f"agui_{job_id}",
            },
            ensure_ascii=False,
        ).encode("utf-8")
    ).decode("ascii")
    _update_job(root, job_id, progress=30, stage="已经 ThinkBook DSH 派发至 GPU ComfyUI，等待推理队列")
    res = host_bridge.dsh_run_thinkbook(
        ["bash", "-lc", f"python3 -c \"import base64; exec(base64.b64decode('{b_code}').decode('utf-8'))\" '{b_arg}'"],
        timeout_sec=280.0,
    )
    lines = [ln.strip() for ln in (res.get("stdout") or "").splitlines() if ln.strip()]
    parsed = json.loads(lines[-1]) if lines else {"ok": False, "error": (res.get("stderr") or "ThinkBook DSH 无响应")[:240]}
    if not parsed.get("ok"):
        return parsed
    raw_bytes = base64.b64decode(parsed["bytes_b64"])
    asset = save_asset_bytes(
        root,
        session_id,
        filename=parsed.get("filename") or f"{job_id}.mp4",
        raw_bytes=raw_bytes,
        role_tag="output",
        kind="video",
        engine="h3-gpu",
        meta={"node": parsed.get("node"), "prompt_id": parsed.get("prompt_id")},
    )
    return {"ok": True, "node": parsed.get("node"), "asset": asset}


def _execute_flow_browser_sync(
    root: Path,
    job_id: str,
    session_id: str,
    *,
    engine: str,
    prompt: str,
    account_email: str,
    aspect: str,
    attachments: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    import socket

    email, slug, proxy_port = _resolve_google_media_account(root, account_email)
    ss = root / "state/email_web_profiles/gmail" / slug / "storage_state.json"
    if not ss.is_file():
        return {
            "ok": False,
            "account": email,
            "error": f"账号 {email} 缺少 Google storage_state.json，请在「账号池中心 -> google-media」导入/登录或切换至可用账号。",
        }

    # Refuse silent geo-IP drift across pinned ports to avoid triggering Google ConfirmIdentifier risk checks
    try:
        with socket.create_connection(("127.0.0.1", int(proxy_port)), timeout=2.0):
            pass
    except Exception:
        return {
            "ok": False,
            "account": email,
            "error": f"账号 {email} 绑定代理端口 :{proxy_port} 未响应，已阻止切换其他出口 IP（防风控锁定），请检查节点或更换账号。",
        }

    target_url = "https://www.flowmusic.app/?utm_source=flow" if engine == "flow-music" else "https://flow.google.com/"
    x11_disp = _detect_x11_display()
    _update_job(
        root,
        job_id,
        progress=28,
        account=email,
        stage=f"正在用 {email} (:{proxy_port}, {'Xvfb ' + x11_disp if x11_disp else 'headless'}) 打开创作平台",
    )

    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:
        return {"ok": False, "account": email, "error": f"Playwright 不可用: {exc}"}

    launch_env = dict(os.environ)
    if x11_disp:
        launch_env["DISPLAY"] = x11_disp

    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            headless=not bool(x11_disp),
            executable_path="/opt/google/chrome/chrome",
            env=launch_env,
            args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-blink-features=AutomationControlled"],
        )
        ctx = browser.new_context(
            storage_state=str(ss),
            proxy={"server": f"http://127.0.0.1:{proxy_port}", "bypass": "127.0.0.1,localhost"},
            viewport={"width": 1440, "height": 900},
            locale="en-US",
        )
        page = ctx.new_page()
        page.set_default_timeout(25000)
        try:
            page.goto(target_url, wait_until="domcontentloaded", timeout=40000)
            page.wait_for_timeout(4500)
            # Dismiss Google cookie bar & Flow walkthrough if displayed
            page.evaluate(
                """() => {
                    document.querySelectorAll('#glue-cookie-notification-bar-1 button').forEach(b => b.click());
                    const sk = Array.from(document.querySelectorAll('button')).find(
                        b => /^(Skip|跳过|Überspringen)$/i.test((b.textContent || '').trim())
                    );
                    if (sk) sk.click();
                }"""
            )
            page.wait_for_timeout(1200)

            cur_url = page.url or ""
            body_txt = (page.inner_text("body") or "")[:700]
            if (
                "accounts.google.com" in cur_url
                or "confirmidentifier" in cur_url
                or any(tok in body_txt for tok in ("Sign in", "Identität bestätigen", "Verify it's you", "登录"))
                or "/about" in cur_url
            ):
                if "/about" in cur_url:
                    cta = page.locator("button, a").filter(
                        has_text=re.compile(r"Create with Google Flow|使用 Google Flow 创建|Mit Google Flow erstellen")
                    ).first
                    if cta.count() and cta.is_visible():
                        cta.click()
                        page.wait_for_timeout(5000)
                        cur_url = page.url or ""
                        body_txt = (page.inner_text("body") or "")[:700]

            if (
                "accounts.google.com" in cur_url
                or "confirmidentifier" in cur_url
                or "/about" in cur_url
                or any(tok in body_txt for tok in ("Identität bestätigen", "Verify it's you", "Sign in", "Log in / Sign up"))
            ):
                shot_bytes = page.screenshot(type="png")
                shot_asset = save_asset_bytes(
                    root,
                    session_id,
                    filename=f"flow_auth_gate_{slug}.png",
                    mime="image/png",
                    raw_bytes=shot_bytes,
                    role_tag="diagnostic",
                    kind="image",
                    engine=engine,
                )
                return {
                    "ok": False,
                    "account": email,
                    "diagnostic_asset": shot_asset,
                    "error": f"账号 {email} 未通过认证或触发 Google 二次身份核验 ({cur_url.split('?')[0]})，请先在「账号池中心」保活或切换可用账号。",
                }

            # Create a project if landing on the Flow project lobby
            page.evaluate(
                """() => {
                    const btn = Array.from(document.querySelectorAll('button')).find(
                        b => /^(New project|新建项目|Neues Projekt|Create)$/i.test((b.textContent || '').trim())
                    );
                    if (btn) btn.click();
                }"""
            )
            page.wait_for_timeout(2500)

            # Attach reference files when supported by an <input type='file'> control
            if attachments and engine in ("flow-video", "flow-image"):
                att_paths: list[str] = []
                for a in attachments[:4]:
                    try:
                        fpath, _, _ = resolve_asset_file(root, str(a.get("asset_id") or ""))
                        if fpath.is_file():
                            att_paths.append(str(fpath))
                    except Exception:
                        pass
                if att_paths:
                    f_inp = page.locator("input[type='file']").first
                    if f_inp.count():
                        try:
                            f_inp.set_input_files(att_paths)
                            page.wait_for_timeout(1500)
                        except Exception:
                            pass

            # Record existing media urls before generation
            prev_urls = set(
                page.evaluate(
                    """() => Array.from(document.querySelectorAll('video, video source, img, audio, audio source'))
                        .map(el => el.src || el.currentSrc || '')
                        .filter(Boolean)"""
                )
                or []
            )

            # Fill prompt input
            inp = page.locator("textarea, [contenteditable='true'], input[type='text']").first
            inp.wait_for(timeout=15000)
            inp.click()
            inp.fill(prompt)
            page.wait_for_timeout(800)

            # Switch Video vs Image mode & aspect ratio hint when visible
            if engine == "flow-image":
                page.evaluate(
                    """() => {
                        const b = Array.from(document.querySelectorAll('button')).find(
                            x => /image|图像|Nano Banana/i.test(x.textContent || '')
                        );
                        if (b) b.click();
                    }"""
                )
            elif engine == "flow-video":
                page.evaluate(
                    """() => {
                        const b = Array.from(document.querySelectorAll('button')).find(
                            x => /video|视频|Veo|Omni/i.test(x.textContent || '')
                        );
                        if (b) b.click();
                    }"""
                )
            if aspect in ("9:16", "16:9", "1:1"):
                page.evaluate(
                    """(ratio) => {
                        const btns = Array.from(document.querySelectorAll('button, [role="option"], [role="radio"]'));
                        const hit = btns.find(b => (b.textContent || '').includes(ratio));
                        if (hit) hit.click();
                    }""",
                    aspect,
                )
            page.wait_for_timeout(500)

            # Click Generate
            clicked = page.evaluate(
                """() => {
                    const btns = Array.from(document.querySelectorAll('button'));
                    const gen = btns.find(b => /^(生成|Create|Generate|Arrow|创建|Generierung starten)/i.test(((b.getAttribute('aria-label') || '') + ' ' + (b.textContent || '')).trim()))
                             || btns.find(b => /generate|生成|arrow_forward|Generierung starten/i.test((b.textContent || '') + ' ' + (b.getAttribute('aria-label') || '')));
                    if (gen && !gen.disabled) { gen.click(); return true; }
                    return false;
                }"""
            )
            if not clicked:
                inp.press("Enter")

            _update_job(root, job_id, progress=48, stage=f"已向 {engine} 提交生成请求，正在轮询渲染结果")
            found_url = ""
            found_kind = "image" if engine == "flow-image" else ("audio" if engine == "flow-music" else "video")
            for step in range(45):
                if _is_job_cancelled(root, job_id):
                    return {"ok": False, "account": email, "error": "任务已被用户取消"}
                # Auto-approve Flow Agent confirmation dialogs (English & German)
                page.evaluate(
                    """() => {
                        const btns = Array.from(document.querySelectorAll('button'));
                        const ok = btns.find(b => /Im Projekt immer genehmigen|Always approve|^Genehmigen$|^Approve$/i.test((b.textContent || '').trim()));
                        if (ok && ok.offsetParent !== null) ok.click();
                    }"""
                )
                page.wait_for_timeout(4500)
                pct = min(92, 50 + step)
                _update_job(root, job_id, progress=pct, stage=f"云端渲染中 ({step * 4}s)...")
                cand_list = page.evaluate(
                    """() => Array.from(document.querySelectorAll('video, video source, audio, audio source, img'))
                        .map(el => ({
                            tag: el.tagName.toLowerCase(),
                            src: el.currentSrc || el.src || ''
                        }))
                        .filter(x => x.src && (x.src.includes('/asb/') || x.src.includes('media.getMediaUrlRedirect') || x.src.includes('googleusercontent.com') || x.src.startsWith('blob:')))"""
                ) or []
                for item in cand_list:
                    u = item.get("src") or ""
                    if u and u not in prev_urls and not u.startswith("blob:"):
                        if engine == "flow-image" and item.get("tag") == "img":
                            u = re.sub(r"=s\d+(-[a-z]+)?$", "=s0", u)
                            u = re.sub(r"=w\d+-h\d+[^&]*$", "=s0", u)
                        found_url = u
                        if item.get("tag") in ("video", "source") and engine == "flow-video":
                            found_kind = "video"
                        elif item.get("tag") in ("audio", "source") and engine == "flow-music":
                            found_kind = "audio"
                        break
                if found_url:
                    break

            if not found_url:
                shot_bytes = page.screenshot(type="png")
                shot_asset = save_asset_bytes(
                    root,
                    session_id,
                    filename=f"flow_snapshot_{job_id}.png",
                    mime="image/png",
                    raw_bytes=shot_bytes,
                    role_tag="diagnostic",
                    kind="image",
                    engine=engine,
                )
                return {
                    "ok": False,
                    "account": email,
                    "diagnostic_asset": shot_asset,
                    "error": f"{engine} 页面在轮询窗口内未捕获到直链产物（可能触发人机校验、额度不足或需手动选项目），已附当前页面截图供排查。",
                }

            resp = ctx.request.get(found_url, timeout=45000)
            media_bytes = resp.body()
            ext = ".mp4" if found_kind == "video" else (".wav" if found_kind == "audio" else ".png")
            with contextlib.suppress(Exception):
                ctx.storage_state(path=str(ss))
            asset = save_asset_bytes(
                root,
                session_id,
                filename=f"{engine}_{job_id}{ext}",
                raw_bytes=media_bytes,
                role_tag="output",
                kind=found_kind,
                engine=engine,
                meta={"account": email, "source_url": found_url[:180], "aspect": aspect},
            )
            return {"ok": True, "account": email, "asset": asset}
        except Exception as exc:
            return {"ok": False, "account": email, "error": f"{engine} 执行异常: {exc}"}
        finally:
            ctx.close()
            browser.close()


async def _run_creative_job(root: Path, job_id: str) -> None:
    with _studio_db(root) as con:
        jrow = con.execute("SELECT * FROM creative_jobs WHERE job_id = ?", (job_id,)).fetchone()
    if not jrow:
        return
    job = _job_row_to_dict(jrow)
    req = job.get("request") or {}
    session_id = job["session_id"]
    engine = str(job["engine"] or "auto")
    mode = str(job["mode"] or "auto")
    prompt = str(req.get("prompt") or "").strip()
    aspect = str(req.get("aspect") or "16:9")
    duration_sec = int(req.get("duration_sec") or 8)
    node_pref = str(req.get("node_pref") or "auto")
    account = str(job.get("account") or "")
    att_ids = req.get("attachment_ids") or []

    attachments: list[dict[str, Any]] = []
    if att_ids:
        with _studio_db(root) as con:
            for aid in att_ids:
                ar = con.execute("SELECT * FROM creative_assets WHERE asset_id = ?", (aid,)).fetchone()
                if ar:
                    attachments.append(_asset_row_to_dict(ar))

    try:
        if _is_job_cancelled(root, job_id):
            return
        if engine in ("auto", "notebook"):
            _update_job(root, job_id, status="running", progress=18, stage="正在由导演 Agent 编排分镜与提示词")
            plan_text, plan_meta = await _run_director_plan(
                root,
                prompt,
                mode=mode,
                aspect=aspect,
                duration_sec=duration_sec,
                attachments=attachments,
            )
            if engine == "notebook" or not bool(req.get("auto_render", False)):
                _update_assistant_message(
                    root,
                    job["assistant_msg_id"],
                    text=plan_text,
                    meta={"engine": engine, "trace": plan_meta},
                )
                _update_job(root, job_id, status="done", progress=100, stage="导演方案已生成（可直接一键触发渲染）")
                return
            spec = plan_meta.get("spec") or {}
            engine = str(spec.get("recommended_engine") or "flow-video")
            prompt = str(spec.get("visual_prompt") or prompt)

        if engine == "h3-gpu":
            _update_job(root, job_id, status="running", progress=15, stage="正在连接 gpu-vm01 / win-omen ComfyUI 节点")
            res = await asyncio.to_thread(
                _execute_h3_comfy_sync,
                root,
                job_id,
                session_id,
                prompt=prompt,
                aspect=aspect,
                duration_sec=duration_sec,
                node_pref=node_pref,
            )
            if res.get("ok") and res.get("asset"):
                a = res["asset"]
                node_info = res.get("node") or {}
                _update_assistant_message(
                    root,
                    job["assistant_msg_id"],
                    text=f"已完成 MiniMax H3 视频推理（节点 `{node_info.get('id', 'gpu')}` · `{node_info.get('gpu', '')}`）。",
                    meta={"engine": "h3-gpu", "node": node_info},
                    assets=[a["asset_id"]],
                )
                _update_job(
                    root,
                    job_id,
                    status="done",
                    progress=100,
                    node_id=str(node_info.get("id") or ""),
                    stage="生成完成",
                    output_assets=[a["asset_id"]],
                )
                return
            err = str(res.get("error") or "H3 执行失败")
            _update_assistant_message(
                root,
                job["assistant_msg_id"],
                text=f"H3 GPU 渲染未完成：{err}",
                meta={"engine": "h3-gpu", "error": err},
            )
            _update_job(root, job_id, status="error", progress=100, stage="节点异常", error=err)
            return

        # Google Flow / Nano Banana / Flow Music
        res = await asyncio.to_thread(
            _execute_flow_browser_sync,
            root,
            job_id,
            session_id,
            engine=engine,
            prompt=prompt,
            account_email=account,
            aspect=aspect,
            attachments=attachments,
        )
        if res.get("ok") and res.get("asset"):
            a = res["asset"]
            _update_assistant_message(
                root,
                job["assistant_msg_id"],
                text=f"已在 `{engine}` 生成完成（绑定账号 `{res.get('account')}`）。",
                meta={"engine": engine, "account": res.get("account")},
                assets=[a["asset_id"]],
            )
            _update_job(
                root,
                job_id,
                status="done",
                progress=100,
                account=str(res.get("account") or account),
                stage="生成完成",
                output_assets=[a["asset_id"]],
            )
            return

        err = str(res.get("error") or f"{engine} 执行失败")
        diag = res.get("diagnostic_asset")
        out_ids = [diag["asset_id"]] if diag else []
        _update_assistant_message(
            root,
            job["assistant_msg_id"],
            text=f"{engine} 未捕获到直接输出：{err}\n\n可点击下方「换账号重试」切换 `google-media` 下一个可用账号。",
            meta={"engine": engine, "account": res.get("account") or account, "error": err},
            assets=out_ids,
        )
        _update_job(
            root,
            job_id,
            status="error",
            progress=100,
            account=str(res.get("account") or account),
            stage="需切换账号或人工核验",
            error=err,
            output_assets=out_ids,
        )
    except asyncio.CancelledError:
        _update_job(root, job_id, status="cancelled", stage="已取消")
        raise
    except Exception as exc:
        _update_assistant_message(
            root,
            job["assistant_msg_id"],
            text=f"任务执行异常：{exc}",
            meta={"engine": engine, "error": str(exc)},
        )
        _update_job(root, job_id, status="error", progress=100, stage="执行异常", error=str(exc))
    finally:
        _ACTIVE_TASKS.pop(job_id, None)


async def submit_creative_turn(root: Path, payload: dict[str, Any]) -> dict[str, Any]:
    prompt = str(payload.get("prompt") or "").strip()
    if not prompt:
        raise ValueError("prompt is required")

    session_id = str(payload.get("session_id") or "").strip()
    if not session_id:
        created = create_session(root, {"title": prompt[:24]})
        session_id = created["session"]["session_id"]

    engine = str(payload.get("engine") or "auto").strip() or "auto"
    mode = str(payload.get("mode") or "auto").strip() or "auto"
    account = str(payload.get("account") or "").strip()
    aspect = str(payload.get("aspect") or "16:9").strip() or "16:9"
    try:
        duration_sec = max(2, min(120, int(payload.get("duration_sec") or 8)))
    except Exception:
        duration_sec = 8
    node_pref = str(payload.get("node_pref") or "auto").strip() or "auto"
    auto_render = bool(payload.get("auto_render", False))
    attachment_ids = [str(x) for x in (payload.get("attachment_ids") or []) if SAFE_ID_RE.match(str(x))]

    now = time.time()
    job_id = f"cj_{uuid.uuid4().hex[:10]}"
    req_meta = {
        "prompt": prompt,
        "engine": engine,
        "mode": mode,
        "account": account,
        "aspect": aspect,
        "duration_sec": duration_sec,
        "node_pref": node_pref,
        "auto_render": auto_render,
        "attachment_ids": attachment_ids,
    }

    with _studio_db(root) as con:
        srow = con.execute("SELECT * FROM creative_sessions WHERE session_id = ? AND deleted = 0", (session_id,)).fetchone()
        if not srow:
            raise KeyError("Session not found")
        cur_u = con.execute(
            """
            INSERT INTO creative_messages (session_id, role, text, meta_json, attachments_json, assets_json, job_id, created_at)
            VALUES (?, 'user', ?, ?, ?, '[]', '', ?)
            """,
            (session_id, prompt, json.dumps({"engine": engine, "mode": mode, "aspect": aspect, "duration_sec": duration_sec, "account": account}, ensure_ascii=False), json.dumps(attachment_ids), now),
        )
        user_msg_id = int(cur_u.lastrowid)
        cur_a = con.execute(
            """
            INSERT INTO creative_messages (session_id, role, text, meta_json, attachments_json, assets_json, job_id, created_at)
            VALUES (?, 'assistant', '正在初始化创作任务...', ?, '[]', '[]', ?, ?)
            """,
            (session_id, json.dumps({"engine": engine, "account": account}, ensure_ascii=False), job_id, now + 0.001),
        )
        assistant_msg_id = int(cur_a.lastrowid)
        con.execute(
            """
            INSERT INTO creative_jobs (job_id, session_id, user_msg_id, assistant_msg_id, engine, mode, account, node_id, status, progress, stage, detail, error, output_assets_json, request_json, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'running', 5, '已入队，准备调度算力与账号', '', '', '[]', ?, ?, ?)
            """,
            (job_id, session_id, user_msg_id, assistant_msg_id, engine, mode, account, node_pref, json.dumps(req_meta, ensure_ascii=False), now, now),
        )
        # Update session title if still default
        cur_title = str(srow["title"] or "")
        next_title = prompt[:28] if cur_title in ("默认创作对话", "") or cur_title.startswith("新创作") else cur_title
        con.execute(
            "UPDATE creative_sessions SET title = ?, mode = ?, engine = ?, account = ?, aspect = ?, duration_sec = ?, node_pref = ?, updated_at = ? WHERE session_id = ?",
            (next_title, mode, engine, account or srow["account"], aspect, duration_sec, node_pref, now, session_id),
        )

    if not payload.get("skip_spawn"):
        task = asyncio.create_task(_run_creative_job(root, job_id))
        _ACTIVE_TASKS[job_id] = task

    detail = get_session_detail(root, session_id)
    job = get_job_status(root, job_id)["job"]
    return {"ok": True, "session_id": session_id, "job": job, **detail}


def get_job_status(root: Path, job_id: str) -> dict[str, Any]:
    if not SAFE_ID_RE.match(job_id or ""):
        raise ValueError("Invalid job_id")
    with _studio_db(root) as con:
        row = con.execute("SELECT * FROM creative_jobs WHERE job_id = ?", (job_id,)).fetchone()
        if not row:
            raise KeyError("Job not found")
        j = _job_row_to_dict(row)
        out_ids = j.get("output_assets") or []
        assets = []
        for aid in out_ids:
            ar = con.execute("SELECT * FROM creative_assets WHERE asset_id = ?", (aid,)).fetchone()
            if ar:
                assets.append(_asset_row_to_dict(ar))
        j["assets"] = assets
    return {"ok": True, "job": j}


def cancel_job(root: Path, job_id: str) -> dict[str, Any]:
    if not SAFE_ID_RE.match(job_id or ""):
        raise ValueError("Invalid job_id")
    job = _update_job(root, job_id, status="cancelled", stage="已由用户取消")
    t = _ACTIVE_TASKS.pop(job_id, None)
    if t and not t.done():
        t.cancel()
    return {"ok": True, "job": job}


async def retry_job(root: Path, job_id: str, patch: dict[str, Any] | None = None) -> dict[str, Any]:
    cur = get_job_status(root, job_id)["job"]
    req = dict(cur.get("request") or {})
    p = patch if isinstance(patch, dict) else {}
    if p.get("account"):
        req["account"] = str(p["account"]).strip()
    elif cur.get("account"):
        # Rotate to next healthy candidate when retrying without explicit account
        try:
            vb = video_bases.build_video_bases_payload(root)
            opts = [o["email"] for o in (vb.get("switch_options") or []) if o.get("email") and o.get("email") != cur["account"]]
            if opts:
                req["account"] = opts[0]
        except Exception:
            pass
    if p.get("engine"):
        req["engine"] = str(p["engine"]).strip()
    if p.get("node_pref"):
        req["node_pref"] = str(p["node_pref"]).strip()
    req["session_id"] = cur["session_id"]
    req["auto_render"] = True
    return await submit_creative_turn(root, req)


def compose_assets_ffmpeg(root: Path, session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Compose selected video/image/audio assets into a single MP4 using local ffmpeg."""
    if not SAFE_ID_RE.match(session_id or ""):
        raise ValueError("Invalid session_id")
    asset_ids = [str(x) for x in (payload.get("asset_ids") or []) if SAFE_ID_RE.match(str(x))]
    if not asset_ids:
        raise ValueError("请至少选择 1 个视频或图片资产进行合成")

    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        raise RuntimeError("系统未找到 ffmpeg 可执行文件")

    resolved: list[tuple[dict[str, Any], Path]] = []
    with _studio_db(root) as con:
        for aid in asset_ids:
            ar = con.execute("SELECT * FROM creative_assets WHERE asset_id = ?", (aid,)).fetchone()
            if not ar:
                raise FileNotFoundError(f"资产不存在: {aid}")
            fpath, _, _ = resolve_asset_file(root, aid)
            resolved.append((_asset_row_to_dict(ar), fpath))

    videos = [(a, p) for a, p in resolved if a["kind"] == "video"]
    images = [(a, p) for a, p in resolved if a["kind"] == "image"]
    audios = [(a, p) for a, p in resolved if a["kind"] == "audio"]
    if not videos and not images:
        raise ValueError("合成队列中至少需要包含 1 个视频或图片片段")

    work_dir = (_assets_root(root) / session_id / f"_compose_{int(time.time())}").resolve()
    work_dir.mkdir(parents=True, exist_ok=True)
    try:
        norm_clips: list[Path] = []
        for idx, (a, p) in enumerate(videos + images):
            clip_p = work_dir / f"seg_{idx:02d}.mp4"
            if a["kind"] == "video":
                cmd = [
                    ffmpeg_bin, "-y", "-i", str(p),
                    "-vf", "scale=1280:720:force_original_aspect_ratio=decrease,pad=1280:720:(ow-iw)/2:(oh-ih)/2,setsar=1",
                    "-r", "24", "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
                    "-an", str(clip_p),
                ]
            else:
                cmd = [
                    ffmpeg_bin, "-y", "-loop", "1", "-t", "4", "-i", str(p),
                    "-vf", "scale=1280:720:force_original_aspect_ratio=decrease,pad=1280:720:(ow-iw)/2:(oh-ih)/2,setsar=1",
                    "-r", "24", "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
                    str(clip_p),
                ]
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
            if r.returncode != 0:
                raise RuntimeError(f"转码片段 {a['filename']} 失败: {(r.stderr or '')[-240:]}")
            norm_clips.append(clip_p)

        joined_p = work_dir / "joined.mp4"
        if len(norm_clips) == 1:
            shutil.copy2(norm_clips[0], joined_p)
        else:
            list_txt = work_dir / "concat.txt"
            list_txt.write_text("\n".join(f"file '{c.as_posix()}'" for c in norm_clips), encoding="utf-8")
            r = subprocess.run(
                [ffmpeg_bin, "-y", "-f", "concat", "-safe", "0", "-i", str(list_txt), "-c", "copy", str(joined_p)],
                capture_output=True,
                text=True,
                timeout=60,
            )
            if r.returncode != 0:
                raise RuntimeError(f"视频拼接失败: {(r.stderr or '')[-240:]}")

        final_p = work_dir / "final_output.mp4"
        if audios:
            _, audio_p = audios[0]
            r = subprocess.run(
                [
                    ffmpeg_bin, "-y", "-i", str(joined_p), "-i", str(audio_p),
                    "-map", "0:v:0", "-map", "1:a:0",
                    "-c:v", "copy", "-c:a", "aac", "-b:a", "160k", "-shortest",
                    str(final_p),
                ],
                capture_output=True,
                text=True,
                timeout=60,
            )
            if r.returncode != 0:
                raise RuntimeError(f"音画混流失败: {(r.stderr or '')[-240:]}")
        else:
            shutil.copy2(joined_p, final_p)

        raw_bytes = final_p.read_bytes()
        out_asset = save_asset_bytes(
            root,
            session_id,
            filename=f"hyperframes_mix_{time.strftime('%H%M%S')}.mp4",
            mime="video/mp4",
            raw_bytes=raw_bytes,
            role_tag="output",
            kind="video",
            engine="hyperframes-ffmpeg",
            meta={"source_assets": asset_ids},
        )
        now = time.time()
        with _studio_db(root) as con:
            con.execute(
                """
                INSERT INTO creative_messages (session_id, role, text, meta_json, attachments_json, assets_json, job_id, created_at)
                VALUES (?, 'assistant', ?, ?, '[]', ?, '', ?)
                """,
                (
                    session_id,
                    f"已完成多轨合成导出（共整合 {len(norm_clips)} 个画面片段 + {len(audios)} 条音轨）。",
                    json.dumps({"engine": "hyperframes-ffmpeg", "source_assets": asset_ids}, ensure_ascii=False),
                    json.dumps([out_asset["asset_id"]]),
                    now,
                ),
            )
            con.execute("UPDATE creative_sessions SET updated_at = ? WHERE session_id = ?", (now, session_id))
        return {"ok": True, "asset": out_asset, **get_session_detail(root, session_id)}
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
