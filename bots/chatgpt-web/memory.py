"""Local per-thread memory, independent of any Google account.

state/memory/<app>_<channel>_<thread_ts>.jsonl, one JSON per line:
  {"t": epoch, "role": "user"|"gemini"|"files", "text": str, "acct": str, "model": str}
seed() builds a compact preamble for a FRESH Gemini conversation (new account, lost/invalid URL):
earlier turns summarized (first line, clipped), last N turns verbatim, files read; size-capped.
"""
from __future__ import annotations

import json, os, re, time

DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "state", "memory")


def path(app, ch, thread_ts, base=None):
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", f"{app}_{ch}_{thread_ts}")
    return os.path.join(base or DIR, safe + ".jsonl")


def add(p, role, text, **kw):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    rec = {"t": round(time.time(), 3), "role": role, "text": text if isinstance(text, str) else json.dumps(text, ensure_ascii=False)}
    rec.update({k: v for k, v in kw.items() if v})
    with open(p, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def load(p):
    out = []
    try:
        for line in open(p, encoding="utf-8"):
            try: out.append(json.loads(line))
            except ValueError: pass
    except FileNotFoundError:
        pass
    return out


def _clip(s, n):
    s = (s or "").strip()
    return s if len(s) <= n else s[:n].rstrip() + "…"





def isolation_payload(thread_ts: str = "", total_cap: int = 4500) -> str:
    """Account-wide ChatGPT Memory must name ONLY the current Slack thread.

    Multiple Slack threads share one ChatGPT account. Leaving another thread's
    handoff in Settings→Memory makes a brand-new chat answer the wrong thread
    (串台事故 2026-11-11: 新串「版本发布」读了 COLLAB_1794210124).
    """
    mark = f"thread_ts={thread_ts}" if thread_ts else "thread_ts=unknown"
    text = (
        f"当前唯一服务的 Slack 消息串是 {mark}。"
        "只回答这一条消息串的问题。"
        "禁止引用、续写、读取其他 thread_ts 的 COLLAB_/PROGRESS_/THREAD_*_MEMORY 或任务产物。"
        "若用户问题本身不含旧串上下文，不得自行联想其他消息串。"
    )
    return text[:total_cap]


def import_payload(p, total_cap=4500, thread_ts="") -> str:
    """Text for ChatGPT Memory summary → About You correction. The field allows 5000 characters."""
    recs = load(p)
    turns = [r for r in recs if r.get("role") in ("user", "chatgpt", "gemini", "deepseek", "google") and (r.get("text") or "").strip()]
    files = [r.get("text") or "" for r in recs if r.get("role") == "files" and (r.get("text") or "").strip()]
    if not turns and not files:
        return ""
    who = {"user": "用户", "chatgpt": "ChatGPT", "gemini": "Gemini", "deepseek": "DeepSeek", "google": "Google AI"}
    lines = [f"{who.get(r['role'], r['role'])}：{r['text'].strip()}" for r in turns]
    mark = f"thread_ts={thread_ts}" if thread_ts else "thread_ts=unknown"
    header = (
        f"换号续接标记 {mark}。把下面内容记入记忆，下一次对话必须沿用，不要让用户重述。\n"
        f"隔离铁律：你当前只服务 {mark}；禁止引用其他 thread_ts 的文件或任务。\n"
    )
    footer = ""
    body = "\n\n".join(lines)
    if files:
        body += "\n\n本线程读过或写过的文件：\n" + "\n".join(files[-8:])
    text = header + body + footer
    if len(text) <= total_cap:
        return text
    kept = []
    used = len(header) + 40
    for piece in reversed(lines):
        if used + len(piece) + 2 > total_cap:
            break
        kept.append(piece)
        used += len(piece) + 2
    kept.reverse()
    return header + "\n\n".join(kept)


def handoff(p, total_cap=80000) -> str:
    """Full thread transcript for an account switch. No one-line summaries."""
    recs = load(p)
    turns = [r for r in recs if r.get("role") in ("user", "gemini", "chatgpt", "deepseek", "google") and (r.get("text") or "").strip()]
    files = [r.get("text") or "" for r in recs if r.get("role") == "files" and (r.get("text") or "").strip()]
    if not turns and not files:
        return ""
    who = {"user": "用户", "gemini": "你", "chatgpt": "你", "deepseek": "你", "google": "你"}
    header = (
        "[换号续接] 上一个网页账号额度用尽或已切换。下面是这条 Slack 消息串已经发生的全部对话，"
        "这就是你的上下文、记忆和环境。禁止要求用户重述，禁止说你看不到上文。接着最后一条往下处理。\n"
        f"完整记录文件：{p}\n"
    )
    lines = [f"{who.get(r['role'], r['role'])}：{r['text'].strip()}" for r in turns]
    body = "\n\n".join(lines)
    if files:
        body += "\n\n本线程读过或写过的文件：\n" + "\n".join(files)
    text = header + "\n" + body
    if len(text) <= total_cap:
        return text
    kept = []
    used = len(header) + 120
    for piece in reversed(lines):
        if used + len(piece) + 2 > total_cap:
            break
        kept.append(piece)
        used += len(piece) + 2
    kept.reverse()
    omitted = len(lines) - len(kept)
    note = ""
    if omitted:
        note = f"（更早的 {omitted} 轮全文仍在 {p}，这一页放不下。回答前必须先读这个文件，禁止跳过。）\n\n"
    return header + "\n" + note + "\n\n".join(kept)


def seed(p, last_turns=6, verbatim_cap=1800, summary_cap=160, total_cap=6000) -> str:
    recs = load(p)
    turns = [r for r in recs if r.get("role") in ("user", "gemini", "chatgpt", "deepseek", "google")]
    if not turns:
        return ""
    files = []
    for r in recs:
        if r.get("role") == "files":
            for f in json.loads(r["text"]) if r["text"].startswith("[") else [r["text"]]:
                if f not in files: files.append(f)
    who = {"user": "用户", "gemini": "你(Gemini)", "chatgpt": "你(ChatGPT)", "deepseek": "你(DeepSeek)", "google": "你(Google AI)"}
    old, recent = turns[:-last_turns * 2], turns[-last_turns * 2:]
    parts = ["[本地记忆] 这是同一个 Slack 线程之前的对话（换了新的 ChatGPT 会话，下面是本地保存的记录，请据此接着回答）："]
    if old:
        parts.append("较早的对话摘要：\n" + "\n".join(
            f"- {who[r['role']]}: {_clip(r['text'].splitlines()[0] if r['text'] else '', summary_cap)}" for r in old))
    parts.append("最近的对话原文：\n" + "\n\n".join(f"{who[r['role']]}：{_clip(r['text'], verbatim_cap)}" for r in recent))
    if files:
        parts.append("之前读过的本机文件：" + "、".join(files[-30:]))
    text = "\n\n".join(parts)
    while len(text) > total_cap and old:          # drop oldest summaries first
        old = old[1:]
        parts[1] = "较早的对话摘要：\n" + "\n".join(
            f"- {who[r['role']]}: {_clip(r['text'].splitlines()[0] if r['text'] else '', summary_cap)}" for r in old)
        text = "\n\n".join(parts)
    return text[:total_cap]
