"""Local per-thread memory for ChatGPT/Codex, independent of any CODEX_HOME account.

Mirrors agy/memory.py so account switches (balance / failover) can seed a fresh
Codex session with the same Slack thread's prior turns.

state/memory/<app>_<channel>_<thread_ts>.jsonl, one JSON per line:
  {"t": epoch, "role": "user"|"chatgpt"|"files", "text": str, "acct": str, "model": str}
seed() builds a compact preamble for a FRESH Codex conversation.
"""
from __future__ import annotations

import json
import os
import re
import time

DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "state", "memory")


def path(app, ch, thread_ts, base=None):
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", f"{app}_{ch}_{thread_ts}")
    return os.path.join(base or DIR, safe + ".jsonl")


def add(p, role, text, **kw):
    os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
    rec = {
        "t": round(time.time(), 3),
        "role": role,
        "text": text if isinstance(text, str) else json.dumps(text, ensure_ascii=False),
    }
    rec.update({k: v for k, v in kw.items() if v})
    with open(p, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def load(p):
    out = []
    try:
        for line in open(p, encoding="utf-8"):
            try:
                out.append(json.loads(line))
            except ValueError:
                pass
    except FileNotFoundError:
        pass
    return out


def _clip(s, n):
    s = (s or "").strip()
    return s if len(s) <= n else s[:n].rstrip() + "…"


def seed(p, last_turns=6, verbatim_cap=2500, summary_cap=160, total_cap=12000) -> str:
    recs = load(p)
    turns = [r for r in recs if r.get("role") in ("user", "chatgpt")]
    if not turns:
        return ""
    files = []
    for r in recs:
        if r.get("role") == "files":
            for f in json.loads(r["text"]) if r["text"].startswith("[") else [r["text"]]:
                if f not in files:
                    files.append(f)
    who = {"user": "用户", "chatgpt": "你(ChatGPT)"}
    old, recent = turns[:-last_turns * 2], turns[-last_turns * 2:]
    parts = [
        "[本地记忆] 这是同一个 Slack 线程之前的对话（换了新的 ChatGPT/Codex 会话或账号，"
        "下面是本地保存的记录，只作背景。要回答的是这次新送来的那一条，不要改去完成旧任务）："
    ]
    if old:
        parts.append(
            "较早的对话摘要：\n"
            + "\n".join(
                f"- {who[r['role']]}: {_clip(r['text'].splitlines()[0] if r['text'] else '', summary_cap)}"
                for r in old
            )
        )
    parts.append(
        "最近的对话原文：\n"
        + "\n\n".join(f"{who[r['role']]}：{_clip(r['text'], verbatim_cap)}" for r in recent)
    )
    if files:
        parts.append("之前读过的本机文件：" + "、".join(files[-30:]))
    text = "\n\n".join(parts)
    while len(text) > total_cap and old:
        old = old[1:]
        parts[1] = "较早的对话摘要：\n" + "\n".join(
            f"- {who[r['role']]}: {_clip(r['text'].splitlines()[0] if r['text'] else '', summary_cap)}"
            for r in old
        )
        text = "\n\n".join(parts)
    return text[:total_cap]
