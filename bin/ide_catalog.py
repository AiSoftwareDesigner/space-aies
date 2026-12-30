#!/usr/bin/env python3
"""Index local Cursor and Antigravity IDE chats for the Slack bots."""

import hashlib
import json
import os
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

HOME = Path("/home/ubuntu")
CURSOR_CHATS = HOME / ".cursor" / "chats"
AGY_META = HOME / ".gemini" / "antigravity-cli" / "cache" / "conversation_metadata.json"
AGY_DIRS = [
    HOME / ".gemini" / "antigravity" / "conversations",
    HOME / ".gemini" / "antigravity-cli" / "conversations",
    HOME / ".gemini" / "antigravity-ide" / "conversations",
]
SKIP_DIRS = {
    ".git", "node_modules", ".cache", "Cache", ".venv", "venv",
    "dist", "target", "proc", "sys", "tmp",
}
GENERIC_TITLES = {"", "New Agent", "(无标题)", "未命名"}


def _md5_workspaces():
    wanted = {p.name for p in CURSOR_CHATS.iterdir() if p.is_dir()} if CURSOR_CHATS.exists() else set()
    found = {}
    if not wanted:
        return found
    for root, dirs, _files in os.walk(HOME):
        depth = root.count("/")
        if depth > 7:
            dirs.clear()
            continue
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")]
        digest = hashlib.md5(root.encode()).hexdigest()
        if digest in wanted:
            found[digest] = root
            if len(found) == len(wanted):
                break
    return found


def _cursor_preview(db: Path) -> str:
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    except sqlite3.Error:
        return ""
    try:
        for (data,) in con.execute("select data from blobs"):
            if not data or b'"role":"user"' not in data[:100]:
                continue
            try:
                obj = json.loads(data)
            except json.JSONDecodeError:
                continue
            content = obj.get("content")
            if isinstance(content, list):
                text = "\n".join(
                    part.get("text") or ""
                    for part in content
                    if isinstance(part, dict)
                )
            else:
                text = str(content or "")
            match = re.search(r"<user_query>\s*(.*?)\s*</user_query>", text, re.S)
            if match:
                text = match.group(1)
            if "<user_info>" in text and "<user_query>" not in text:
                continue
            text = " ".join(text.split())
            if text:
                return text[:140]
    finally:
        con.close()
    return ""


def _cursor_meta(db: Path) -> dict:
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        row = con.execute("select value from meta where key='0'").fetchone()
    finally:
        con.close()
    if not row:
        return {}
    raw = row[0]
    if isinstance(raw, bytes):
        raw = raw.decode()
    try:
        text = bytes.fromhex(raw).decode()
    except ValueError:
        text = raw
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {}


def cursor_chats(workspaces: dict) -> list:
    rows = []
    if not CURSOR_CHATS.exists():
        return rows
    for folder in CURSOR_CHATS.iterdir():
        if not folder.is_dir():
            continue
        for db in folder.glob("*/store.db"):
            meta = _cursor_meta(db)
            created = meta.get("createdAt")
            when = ""
            if isinstance(created, (int, float)) and created > 0:
                when = datetime.fromtimestamp(created / 1000, timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M")
            title = (meta.get("name") or "").strip() or "New Agent"
            preview = _cursor_preview(db)
            rows.append({
                "source": "cursor",
                "id": db.parent.name,
                "title": title,
                "preview": preview,
                "workspace": workspaces.get(folder.name, ""),
                "updated": when,
                "mtime": db.stat().st_mtime,
            })
    rows.sort(key=lambda item: item["mtime"], reverse=True)
    return rows


def agy_chats() -> list:
    rows = []
    seen = set()
    if AGY_META.exists():
        try:
            meta = json.loads(AGY_META.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            meta = {}
        for cid, item in (meta.get("conversations") or {}).items():
            summary = (item or {}).get("summary") or {}
            uris = summary.get("WorkspaceURIs") or []
            workspace = ""
            if uris:
                workspace = str(uris[0]).removeprefix("file://")
            updated = summary.get("UpdatedAt") or item.get("last_modified_time") or ""
            rows.append({
                "source": "antigravity",
                "id": cid,
                "title": (summary.get("Title") or "").strip() or "(无标题)",
                "preview": " ".join(str(summary.get("Preview") or "").split())[:140],
                "workspace": workspace,
                "updated": str(updated)[:16].replace("T", " "),
                "mtime": 0,
            })
            seen.add(cid)
    for folder in AGY_DIRS:
        if not folder.exists():
            continue
        for db in folder.glob("*.db"):
            if db.stem in seen:
                continue
            rows.append({
                "source": "antigravity",
                "id": db.stem,
                "title": "(无标题)",
                "preview": "",
                "workspace": "",
                "updated": datetime.fromtimestamp(db.stat().st_mtime).strftime("%Y-%m-%d %H:%M"),
                "mtime": db.stat().st_mtime,
            })
    rows.sort(key=lambda item: item.get("updated") or "", reverse=True)
    return rows


def load_chats() -> list:
    workspaces = _md5_workspaces()
    return agy_chats() + cursor_chats(workspaces)


def render(chats: list) -> str:
    lines = ["本地 IDE 对话目录（Slack 里的 bot 可以查看并接上）", ""]
    for item in chats:
        label = item["title"] if item["title"] not in GENERIC_TITLES else (item["preview"][:40] or item["title"])
        lines.append(
            f"- [{item['source']}] {item['updated']} {label} | 编号 {item['id']} | 项目 {item['workspace'] or '未记录'}"
        )
        if item["preview"]:
            lines.append(f"  摘录: {item['preview']}")
    return "\n".join(lines)


def visible_text(text: str) -> str:
    if "</sender_context>" in text:
        text = text.split("</sender_context>", 1)[1]
    return text.strip()


def classify(text: str, bot_source: str, chats: list) -> tuple:
    """Return (action, chat). action is list, resume, foreign, or chat."""
    raw = visible_text(text)
    matched = None
    for item in chats:
        if item["id"] and item["id"] in raw:
            matched = item
            break
    if matched is None:
        for item in chats:
            title = item["title"]
            if title in GENERIC_TITLES or len(title) < 4:
                continue
            if title in raw:
                matched = item
                break
    wants_list = ("对话" in raw) and any(word in raw for word in ("列出", "有哪些", "哪些", "目录", "能看到", "看看"))
    wants_resume = any(word in raw for word in ("接上", "继续", "接着", "沿用"))
    if matched and matched["source"] == bot_source and (wants_resume or item_explicit(raw, matched)):
        return "resume", matched
    if matched and matched["source"] != bot_source:
        return "foreign", matched
    if wants_list and not wants_resume:
        return "list", None
    if wants_resume and matched is None:
        own = [item for item in chats if item["source"] == bot_source]
        if own and any(word in raw for word in ("最近", "上一条", "最新")):
            return "resume", own[0]
        return "list", None
    return "chat", None


def item_explicit(raw: str, item: dict) -> bool:
    return item["id"] in raw or (item["title"] not in GENERIC_TITLES and item["title"] in raw)


def foreign_reply(item: dict) -> str:
    other = "ubuntu-think-16-Antigravity-Bot" if item["source"] == "antigravity" else "ubuntu-think-16-Cursor-Bot"
    return (
        f"这段是 {item['source']} 的对话「{item['title']}」，编号 {item['id']}。\n"
        f"摘录: {item['preview'] or '（没有摘录）'}\n"
        f"要接上并继续做，请在本频道 @{other} ，消息里带上这个编号。"
    )


if __name__ == "__main__":
    chats = load_chats()
    print(render(chats))
    print(f"\n# {len(chats)} chats")
