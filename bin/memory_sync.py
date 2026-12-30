#!/usr/bin/env python3
"""通用「线程记忆 → 每 Bot 总记忆」提炼同步器。

用法:
    python3 bin/memory_sync.py --all              # 同步全部在编 bot（默认）
    python3 bin/memory_sync.py --bot workbuddy    # 只同步一个
    python3 bin/memory_sync.py --bot cursor --dry-run

机制:
    - 源: workspace/THREAD_<ts>_MEMORY.md（每个 Slack 消息串一份）
    - 汇: <botdir>/MEMORY.md 中的 AUTO-EXTRACT 区间（自动维护，勿手改）
    - 清单: state/memory_sync/<bot>.json（mtime+size 变化判断）
    - 缺失的 <botdir>/MEMORY.md 自动创建带标记的骨架

设计约束:
    - 只写标记区间内部，标记外的人工内容永不覆盖。
    - 判定「该线程属于本 bot」= 文中出现 bot 名 / 显示名 / Slack UID。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WS = ROOT / "workspace"
STATE = ROOT / "state" / "memory_sync"

START = "<!-- AUTO-EXTRACT:START -->"
END = "<!-- AUTO-EXTRACT:END -->"

# bot 名 -> 总记忆文件（相对 ROOT）。与现有历史布局保持一致，避免迁移丢数据。
DIRS = {
    "antigravity": "agy/MEMORY.md",
    "chatgpt": "chatgpt/CHATGPT_MEMORY.md",
    "claude": "claude/CLAUDE_MEMORY.md",
    "cursor": "bots/cursor/MEMORY.md",
    "geminiweb": "geminiweb/MEMORY.md",
    "chatgptweb": "chatgptweb/MEMORY.md",
    "grokbot": "grokbot/MEMORY.md",
    "deepseekweb": "deepseekweb/MEMORY.md",
    "workbuddy": "workbuddy/MEMORY.md",
}

KEY_HINTS = ("🔴", "✅", "❌", "⚠️", "根因", "结论", "铁律", "禁止", "必须", "闭环",
             "PASS", "FAIL", "教训", "定论", "签字", "判定", "红线")
BULLET_RE = re.compile(r"^\s*(?:[-*•]\s+|\d+\.\s+)(.+)$")
HEAD_RE = re.compile(r"^#{1,3}\s+(.+)$")
CH_RE = re.compile(r"频道[^\n]{0,12}?[`「]?(C[0-9A-Z]{6,})")


def clip(s: str, n: int = 150) -> str:
    s = re.sub(r"\s+", " ", s).strip()
    return s if len(s) <= n else s[: n - 1] + "…"


def read(p: Path) -> str:
    try:
        return p.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def title_of(text: str, fallback: str) -> str:
    for line in text.splitlines():
        m = HEAD_RE.match(line.strip())
        if m:
            t = m.group(1).strip()
            if t and not t.startswith("线程 "):
                return clip(t, 60)
    for line in text.splitlines():
        if line.strip():
            return clip(line.strip(), 60)
    return fallback


def key_points(text: str, limit: int = 8) -> list[str]:
    out, seen = [], set()
    for line in text.splitlines():
        m = BULLET_RE.match(line)
        if not m:
            continue
        body = clip(m.group(1), 150)
        if len(body) < 8 or body in seen:
            continue
        seen.add(body)
        out.append(body)
    hinted = [b for b in out if any(h in b for h in KEY_HINTS)]
    rest = [b for b in out if b not in hinted]
    return (hinted + rest)[:limit]


def channel_map() -> dict:
    out = {}
    try:
        idx = json.loads((ROOT / "state" / "thread_index.json").read_text(encoding="utf-8"))
        for ch, node in (idx.get("by_channel") or {}).items():
            for ts in (node.get("seen") or {}):
                out[str(ts).split(".")[0]] = ch
    except Exception:
        pass
    return out


def bots() -> dict:
    """bot 名 -> 匹配关键词列表。"""
    out = {}
    try:
        reg = json.loads((ROOT / "bots.json").read_text(encoding="utf-8"))
        for b in reg:
            name = str(b.get("name") or "").strip()
            if not name or name not in DIRS:
                continue
            keys = {name}
            for f in ("display", "bot_id"):
                v = str(b.get(f) or "").strip()
                if v:
                    keys.add(v)
            out[name] = sorted(keys)
    except Exception:
        pass
    for name in DIRS:
        out.setdefault(name, [name])
    return out


def matcher(keys: list[str]) -> re.Pattern:
    return re.compile("|".join(re.escape(k) for k in keys), re.I)


def digest(p: Path, cmap: dict, rx: re.Pattern) -> dict:
    text = read(p)
    m = re.match(r"THREAD_(\d+)_MEMORY\.md$", p.name)
    ts = m.group(1) if m else p.stem
    ch = CH_RE.search(text)
    if not ch and cmap.get(ts):
        class _M:
            def __init__(self, g): self._g = g
            def group(self, _=1): return self._g
        ch = _M(cmap[ts])
    mine = bool(rx.search(text))
    return {
        "ts": ts,
        "file": str(p.relative_to(ROOT)),
        "title": title_of(text, ts),
        "channel": ch.group(1) if ch else "-",
        "lines": text.count("\n") + 1,
        "bytes": len(text.encode("utf-8")),
        "mine": mine,
        "points": key_points(text) if mine else [],
    }


def skeleton(bot: str) -> str:
    return (
        f"# {bot} 总记忆文件（可热插拔）\n\n"
        "> **定位**：本 bot 跨线程、跨任务的长期记忆。\n"
        "> **热插拔**：本文件自包含，拷到任意主机的同路径即可继承。\n"
        "> **写入规则**：标记区间外人工维护；区间内由 `bin/memory_sync.py` 自动同步，勿手改。\n\n"
        "## 身份\n\n"
        f"- Bot：`{bot}`\n\n"
        f"{START}\n\n## 线程记忆提炼（自动同步，勿手改）\n\n- 尚未同步\n\n{END}\n"
    )


def build_block(bot: str, items: list[dict], stamp: str) -> str:
    mine = [d for d in items if d["mine"]]
    others = [d for d in items if not d["mine"]]
    captain_path = ROOT / "team" / "CAPTAIN_MEMORY.md"
    captain_text = read(captain_path)
    captain_points = key_points(captain_text, limit=16)
    captain_sig = hashlib.sha1(captain_text.encode("utf-8")).hexdigest()[:12] if captain_text else "missing"
    L = [START, "", "## 线程记忆提炼（自动同步，勿手改）", "",
         f"> 源目录 `workspace/THREAD_*_MEMORY.md` ｜ 扫描 {len(items)} 份 ｜ "
         f"{bot} 参与 {len(mine)} 份 ｜ 最近同步 {stamp}", "",
         "### 0. 队长共享记忆（定时提炼；源文件变更戳 " + captain_sig + ")", "",
         f"- 来源：`team/CAPTAIN_MEMORY.md`（完整文件仍以源文件为准）"]
    L.extend(f"- {p}" for p in captain_points)
    if not captain_points:
        L.append("- 源文件当前不可读或没有可提炼条目")
    L += ["", 
         f"### A. {bot} 参与的线程（提炼要点）", ""]
    if not mine:
        L.append("- 暂无")
    for d in sorted(mine, key=lambda x: x["ts"], reverse=True):
        L.append(f"**`{d['ts']}` · {d['title']}**")
        L.append(f"- 频道 `{d['channel']}` ｜ {d['lines']} 行 ｜ 文件 `{d['file']}`")
        for p in d["points"]:
            L.append(f"  - {p}")
        L.append("")
    L += ["### B. 其余线程索引（保留可追溯入口）", ""]
    for d in sorted(others, key=lambda x: x["ts"], reverse=True):
        L.append(f"- `{d['ts']}` · {d['title']} ｜ `{d['file']}`")
    L += ["", END, ""]
    return "\n".join(L)


def merge(mem_text: str, block: str) -> str:
    if START in mem_text and END in mem_text:
        head = mem_text.split(START)[0]
        tail = mem_text.split(END, 1)[1]
        return head + block + "\n" + tail.lstrip("\n")
    return mem_text.rstrip("\n") + "\n\n" + block


def sync_one(bot: str, items: list[dict], dry_run: bool) -> str:
    rel = DIRS[bot]
    mem = ROOT / rel
    if not mem.exists():
        if dry_run:
            return f"[dry-run] would create {rel}"
        mem.parent.mkdir(parents=True, exist_ok=True)
        mem.write_text(skeleton(bot), encoding="utf-8")

    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    block = build_block(bot, items, stamp)
    if dry_run:
        print(block[:1200])
        return f"[dry-run] {bot}: scanned={len(items)} mine={sum(d['mine'] for d in items)}"

    old = read(mem)
    mem.write_text(merge(old, block), encoding="utf-8")

    STATE.mkdir(parents=True, exist_ok=True)
    mf = STATE / f"{bot}.json"
    manifest = {}
    if mf.exists():
        try:
            manifest = json.loads(mf.read_text(encoding="utf-8"))
        except Exception:
            manifest = {}
    files = {}
    for d in items:
        files[d["file"]] = {
            "sig": hashlib.sha1(f"{d['bytes']}:{d['lines']}:{d['title']}".encode()).hexdigest()[:12],
            "ts": d["ts"], "title": d["title"], "mine": d["mine"],
        }
    manifest.update(last_run=stamp, scanned=len(items),
                    mine=sum(d["mine"] for d in items), files=files)
    mf.write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    return f"[{stamp}] {bot}: scanned={len(items)} mine={manifest['mine']} -> {rel}"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bot", action="append", default=[])
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    targets = list(DIRS) if (a.all or not a.bot) else a.bot
    unknown = [b for b in targets if b not in DIRS]
    if unknown:
        print(f"unknown bot(s): {', '.join(unknown)}; known: {', '.join(DIRS)}")
        return 2

    files = sorted(WS.glob("THREAD_*_MEMORY.md"))
    cmap = channel_map()
    reg = bots()
    for bot in targets:
        items = [digest(p, cmap, matcher(reg.get(bot, [bot]))) for p in files]
        print(sync_one(bot, items, a.dry_run))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
