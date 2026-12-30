#!/usr/bin/env python3
"""Claude-leishen 线程记忆 → 总记忆文件 提炼同步器。

用法:
    python3 claude/memory_sync.py            # 增量同步（默认）
    python3 claude/memory_sync.py --force    # 全量重建
    python3 claude/memory_sync.py --dry-run  # 只打印不落盘

机制:
    - 源: workspace/THREAD_<ts>_MEMORY.md（每个 Slack 消息串一份，零碎）
    - 汇: claude/CLAUDE_MEMORY.md 中 AUTO-EXTRACT 标记区间（总记忆库）
    - 清单: claude/state/memory_sync_manifest.json（mtime+size 判断是否变化）
    - 热插拔: 总记忆文件自包含，拷贝到目标机 <repo>/claude/ 即可继承
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]  # bots/<name>/file.py -> project root
WS = ROOT / "workspace"
MEM = ROOT / "claude" / "CLAUDE_MEMORY.md"
STATE = ROOT / "claude" / "state" / "memory_sync_manifest.json"

START = "<!-- AUTO-EXTRACT:START -->"
END = "<!-- AUTO-EXTRACT:END -->"

CLAUDE_IDS = ("U0EXAMPLE004", "U0EXAMPLE016")
MENTION_RE = re.compile(r"claude|" + "|".join(CLAUDE_IDS), re.I)
KEY_HINTS = ("🔴", "✅", "❌", "⚠️", "根因", "结论", "铁律", "禁止", "必须", "闭环",
             "PASS", "FAIL", "教训", "定论", "签字", "判定", "红线")
CH_RE = re.compile(r"频道[^\n]{0,12}?[`「]?(C[0-9A-Z]{6,})")
CAP_RE = re.compile(r"队长[^\n]{0,20}?([A-Za-z][\w-]*)(?:-leishen|-think16)?")
BULLET_RE = re.compile(r"^\s*(?:[-*•]\s+|\d+\.\s+)(.+)$")
HEAD_RE = re.compile(r"^#{1,3}\s+(.+)$")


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
            if t:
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
    """ts(整数) -> channel，来自 state/thread_index.json。"""
    out = {}
    try:
        idx = json.loads((ROOT / "state" / "thread_index.json").read_text(encoding="utf-8"))
        for ch, node in (idx.get("by_channel") or {}).items():
            for ts in (node.get("seen") or {}):
                out[str(ts).split(".")[0]] = ch
    except Exception:
        pass
    return out


def digest(p: Path, cmap: dict | None = None) -> dict:
    text = read(p)
    m = re.match(r"THREAD_(\d+)_MEMORY\.md$", p.name)
    ts = m.group(1) if m else p.stem
    ch = CH_RE.search(text)
    if not ch and cmap:
        c = cmap.get(ts)
        if c:
            class _M:
                def __init__(self, g): self._g = g
                def group(self, _=1): return self._g
            ch = _M(c)
    cap = CAP_RE.search(text)
    return {
        "ts": ts,
        "file": str(p.relative_to(ROOT)),
        "title": title_of(text, ts),
        "channel": ch.group(1) if ch else "-",
        "captain": cap.group(1) if cap else "-",
        "lines": text.count("\n") + 1,
        "bytes": len(text.encode("utf-8")),
        "claude": bool(MENTION_RE.search(text)),
        "points": key_points(text) if MENTION_RE.search(text) else [],
    }


def build_block(items: list[dict], stamp: str) -> str:
    mine = [d for d in items if d["claude"]]
    others = [d for d in items if not d["claude"]]
    L = [START, "", "## 六、线程记忆提炼索引（自动同步，勿手改）", "",
         f"> 源目录 `workspace/THREAD_*_MEMORY.md` ｜ 扫描 {len(items)} 份 ｜ "
         f"Claude 参与 {len(mine)} 份 ｜ 最近同步 {stamp}", "",
         "### A. Claude-leishen 参与的线程（提炼要点）", ""]
    for d in sorted(mine, key=lambda x: x["ts"], reverse=True):
        L.append(f"**`{d['ts']}` · {d['title']}**")
        L.append(f"- 频道 `{d['channel']}` ｜ {d['lines']} 行 ｜ 文件 `{d['file']}`")
        for p in d["points"]:
            L.append(f"  - {p}")
        L.append("")
    L += ["### B. 其余线程索引（未直接点名 Claude，保留可追溯入口）", ""]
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


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    files = sorted(WS.glob("THREAD_*_MEMORY.md"))
    cmap = channel_map()
    items = [digest(p, cmap) for p in files]

    manifest = {}
    if STATE.exists() and not a.force:
        try:
            manifest = json.loads(STATE.read_text(encoding="utf-8"))
        except Exception:
            manifest = {}
    changed = []
    for d in items:
        key = d["file"]
        sig = hashlib.sha1(f"{d['bytes']}:{d['lines']}:{d['title']}".encode()).hexdigest()[:12]
        prev = (manifest.get("files") or {}).get(key, {}).get("sig")
        if prev != sig:
            changed.append(key)
        manifest.setdefault("files", {})[key] = {
            "sig": sig, "ts": d["ts"], "title": d["title"],
            "claude": d["claude"], "bytes": d["bytes"],
        }

    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    block = build_block(items, stamp)

    if a.dry_run:
        print(block[:2000])
        print(f"...[dry-run] files={len(items)} claude={sum(d['claude'] for d in items)} changed={len(changed)}")
        return 0

    old = read(MEM)
    MEM.write_text(merge(old, block), encoding="utf-8")
    manifest["last_run"] = stamp
    manifest["scanned"] = len(items)
    manifest["claude_threads"] = sum(d["claude"] for d in items)
    STATE.write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[{stamp}] synced files={len(items)} claude={manifest['claude_threads']} changed={len(changed)} -> {MEM}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
