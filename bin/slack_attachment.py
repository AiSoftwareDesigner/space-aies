#!/usr/bin/env python3
"""Slack attachments helper: download image/file attachments to workspace/attachments,
and enrich event text or prompt text with local file paths for all bots.
"""
import base64
import hashlib
import json
import os
import re
import sys
from pathlib import Path

DIR = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(DIR)
WORKSPACE_ATTACHMENTS = os.path.join(ROOT, "workspace", "attachments")
os.makedirs(WORKSPACE_ATTACHMENTS, exist_ok=True)

sys.path.insert(0, DIR)
try:
    import voice_stt
except Exception:
    voice_stt = None

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tiff", ".svg"}


def is_image(f: dict) -> bool:
    mt = str(f.get("mimetype") or "").lower()
    if mt.startswith("image/"):
        return True
    ft = str(f.get("filetype") or "").lower()
    if ft in ("png", "jpg", "jpeg", "gif", "webp", "bmp", "tiff", "svg"):
        return True
    name = str(f.get("name") or "").lower()
    return any(name.endswith(ext) for ext in IMAGE_EXTS)


def safe_filename(name: str, ts: str, ext_fallback: str = ".bin") -> str:
    clean = re.sub(r"[^\w\.-]", "_", name or "")
    if not clean:
        clean = f"file{ext_fallback}"
    return f"{ts}_{clean}"


def download_attachments(ev: dict, bot_token: str = "", log=None) -> list[dict]:
    """Download any file attachments in ev to workspace/attachments/."""
    if not voice_stt:
        if log:
            log.warning("voice_stt module not available for downloading attachments")
        return []

    try:
        files = voice_stt._files(ev, bot_token)
    except Exception as e:
        if log:
            log.warning("failed to fetch files from Slack: %s", e)
        return []

    if not files:
        return []

    ts = str(ev.get("ts") or ev.get("message_id") or "att")
    out = []

    for f in files:
        # Skip Slack audio files handled by voice_stt
        if voice_stt.is_audio(f):
            continue

        url = f.get("url_private_download") or f.get("url_private")
        if not url:
            continue

        name = f.get("name") or "attachment.bin"
        filename = safe_filename(name, ts)
        target = os.path.join(WORKSPACE_ATTACHMENTS, filename)

        if not os.path.exists(target) or os.path.getsize(target) == 0:
            try:
                data = voice_stt._download(url, bot_token)
                if data:
                    with open(target, "wb") as fh:
                        fh.write(data)
                    if log:
                        log.info("downloaded attachment %s -> %s (%d bytes)", name, target, len(data))
            except Exception as e:
                if log:
                    log.warning("failed to download attachment %s: %s", name, e)
                continue

        if os.path.exists(target) and os.path.getsize(target) > 0:
            sz = os.path.getsize(target)
            img = is_image(f)
            dims = ""
            if img:
                try:
                    from PIL import Image
                    with Image.open(target) as im:
                        dims = f"{im.width}x{im.height}"
                except Exception:
                    pass

            out.append({
                "id": f.get("id"),
                "name": name,
                "path": target,
                "size": sz,
                "mimetype": f.get("mimetype"),
                "is_image": img,
                "dims": dims,
                "url": url,
            })

    return out


def enrich(ev: dict, bot_token: str = "", log=None) -> dict:
    """Enrich Slack event dict with downloaded attachment paths."""
    downloaded = download_attachments(ev, bot_token, log=log)
    if not downloaded:
        return ev

    ev = dict(ev)
    ev["attachment_files"] = downloaded

    lines = ["\n\n【用户上传附件/图片（已自动下载至本机工作区）】"]
    for d in downloaded:
        dim_str = f"，分辨率: {d['dims']}" if d.get("dims") else ""
        type_str = "图片" if d.get("is_image") else "文件"
        lines.append(f"- 附件{type_str}: `{d['path']}` (原名: `{d['name']}`，大小: {d['size']} 字节{dim_str})")
    lines.append("提示：附件已就绪，请直接使用相关工具读取、查看或分析该文件。")

    addition = "\n".join(lines)
    ev["text"] = (ev.get("text") or "").rstrip() + addition
    return ev


def extract_acp_images_and_download(params: dict, log=None) -> tuple[str, list[str]]:
    """Parse MCP/ACP prompt blocks. If RawImageContent / base64 image blocks exist,
    save them to workspace/attachments and return text + paths.
    """
    parts = []
    saved_paths = []
    blocks = params.get("prompt") or []

    for block in blocks:
        if isinstance(block, str):
            parts.append(block)
        elif isinstance(block, dict):
            b_type = block.get("type")
            if b_type == "text":
                parts.append(block.get("text") or "")
            elif b_type in ("image", "image_url"):
                # Handle base64 data
                raw_b64 = block.get("data")
                if not raw_b64 and isinstance(block.get("source"), dict):
                    raw_b64 = block["source"].get("data")
                if raw_b64:
                    try:
                        raw_bytes = base64.b64decode(raw_b64)
                        h = hashlib.sha256(raw_bytes).hexdigest()[:12]
                        ext = ".png"
                        mime = str(block.get("mimeType") or (block.get("source") or {}).get("media_type") or "").lower()
                        if "jpeg" in mime or "jpg" in mime:
                            ext = ".jpg"
                        elif "webp" in mime:
                            ext = ".webp"
                        target = os.path.join(WORKSPACE_ATTACHMENTS, f"acp_image_{h}{ext}")
                        if not os.path.exists(target):
                            with open(target, "wb") as fh:
                                fh.write(raw_bytes)
                        saved_paths.append(target)
                        parts.append(f"\n【附件图片已保存至】: `{target}`\n")
                    except Exception as e:
                        if log:
                            log.warning("failed to decode ACP base64 image: %s", e)
            elif b_type == "resource":
                res = block.get("resource") or {}
                uri = res.get("uri") or ""
                if uri:
                    parts.append(f"\n【关联资源】: {uri}\n")
                if res.get("text"):
                    parts.append(res["text"])

    return "\n".join(parts).strip(), saved_paths


def check_and_download_ctx(ctx: dict, bot_token: str = "", log=None) -> str:
    """For ACP adapters: check if Slack message in ctx had attachments, download and return text block."""
    ch = ctx.get("channel_id") or ctx.get("channel")
    msg_id = ctx.get("message_id") or ctx.get("ts")
    if not ch or not msg_id:
        return ""

    ev = {"channel": ch, "ts": msg_id, "thread_ts": ctx.get("thread_ts") or msg_id}
    downloaded = download_attachments(ev, bot_token, log=log)
    if not downloaded:
        return ""

    lines = ["\n\n【用户上传附件/图片（已自动下载至本机工作区）】"]
    for d in downloaded:
        dim_str = f"，分辨率: {d['dims']}" if d.get("dims") else ""
        type_str = "图片" if d.get("is_image") else "文件"
        lines.append(f"- 附件{type_str}: `{d['path']}` (原名: `{d['name']}`，大小: {d['size']} 字节{dim_str})")
    lines.append("提示：附件已就绪，请直接使用工具读取或查看该文件。")
    return "\n".join(lines)
