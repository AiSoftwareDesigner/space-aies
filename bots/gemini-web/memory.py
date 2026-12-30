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




def import_payload(p, total_cap=20000) -> str:
    """Text for Gemini's 将记忆导入 Gemini box. Newest turns kept if it is long."""
    recs = load(p)
    turns = [r for r in recs if r.get("role") in ("user", "gemini", "chatgpt") and (r.get("text") or "").strip()]
    files = [r.get("text") or "" for r in recs if r.get("role") == "files" and (r.get("text") or "").strip()]
    if not turns and not files:
        return ""
    who = {"user": "用户", "gemini": "Gemini", "chatgpt": "ChatGPT"}
    lines = [f"{who.get(r['role'], r['role'])}：{r['text'].strip()}" for r in turns]
    body = "\n\n".join(lines)
    if files:
        body += "\n\n本线程读过或写过的文件：\n" + "\n".join(files)
    header = (
        "4. Dated Events, Projects & Plans:\n"
        "The user is continuing one Slack thread after an account switch. "
        "The transcript below is the working context, memory, and environment.\n\n"
    )
    footer = (
        "\n\n5. Instructions:\n"
        "Continue from the last user message in the transcript. "
        "Do not ask the user to restate the context.\n\n"
        "导入来源：Gemini\n"
    )
    text = header + body + footer
    if len(text) <= total_cap:
        return text
    kept = []
    used = len(header) + len(footer) + 80
    for piece in reversed(lines):
        if used + len(piece) + 2 > total_cap:
            break
        kept.append(piece)
        used += len(piece) + 2
    kept.reverse()
    omitted = len(lines) - len(kept)
    note = f"（更早的 {omitted} 轮在本地记录 {p}。）\n\n" if omitted else ""
    return header + note + "\n\n".join(kept) + footer


def handoff(p, total_cap=80000) -> str:
    """Full thread transcript for an account switch. No one-line summaries."""
    recs = load(p)
    turns = [r for r in recs if r.get("role") in ("user", "gemini", "chatgpt") and (r.get("text") or "").strip()]
    files = [r.get("text") or "" for r in recs if r.get("role") == "files" and (r.get("text") or "").strip()]
    if not turns and not files:
        return ""
    who = {"user": "用户", "gemini": "你", "chatgpt": "你"}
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


def seed(p, last_turns=6, verbatim_cap=2500, summary_cap=160, total_cap=12000) -> str:
    recs = load(p)
    turns = [r for r in recs if r.get("role") in ("user", "gemini")]
    if not turns:
        return ""
    files = []
    for r in recs:
        if r.get("role") == "files":
            for f in json.loads(r["text"]) if r["text"].startswith("[") else [r["text"]]:
                if f not in files: files.append(f)
    who = {"user": "用户", "gemini": "你(Gemini)"}
    old, recent = turns[:-last_turns * 2], turns[-last_turns * 2:]
    parts = ["[本地记忆] 这是同一个 Slack 线程之前的对话（换了新的 Gemini 会话，下面是本地保存的记录，请据此接着回答）："]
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


def onboarding_file() -> str:
    """Canonical full-machine onboarding memory markdown."""
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "rules", "ONBOARDING_MEMORY.md")


def onboarding_payload(total_cap: int = 20000) -> str:
    """Text for Gemini Settings → 将记忆导入 Gemini (once per account).

    Prefer this native import over stuffing ONBOARDING into every chat composer.
    """
    path = os.path.realpath(onboarding_file())
    try:
        raw = open(path, encoding="utf-8").read().strip()
    except OSError:
        return ""
    if not raw:
        return ""
    header = (
        "【全机员工培训记忆库 · 法定导入】\n"
        f"来源文件：{path}\n"
        "这是雷神/OpenAB 全体 bot 的入职与工作指南。请写入本账号的 Gemini 记忆并在后续对话中遵守。"
        "不要要求用户重述；细节以本记忆为准。\n\n"
    )
    text = header + raw
    if len(text) <= total_cap:
        return text
    room = total_cap - len(header) - 80
    note = "\n\n…[培训记忆过长，已截断；完整原文仍在上述本机文件。]…\n"
    return header + raw[: max(0, room - len(note))].rstrip() + note


def onboarding_marker(acct: str, base: str | None = None) -> str:
    root = base or os.path.join(os.path.dirname(os.path.abspath(__file__)), "profiles")
    return os.path.join(root, f"{acct}.onboarding_imported")


def onboarding_needs_import(acct: str, base: str | None = None) -> bool:
    path = os.path.realpath(onboarding_file())
    try:
        st = os.stat(path)
        sig = f"{int(st.st_mtime)}:{st.st_size}"
    except OSError:
        return False
    marker = onboarding_marker(acct, base=base)
    try:
        cur = open(marker, encoding="utf-8").read().strip()
    except OSError:
        return True
    return cur != sig


def onboarding_mark_imported(acct: str, base: str | None = None) -> None:
    path = os.path.realpath(onboarding_file())
    try:
        st = os.stat(path)
        sig = f"{int(st.st_mtime)}:{st.st_size}"
    except OSError:
        return
    marker = onboarding_marker(acct, base=base)
    os.makedirs(os.path.dirname(marker), exist_ok=True)
    with open(marker, "w", encoding="utf-8") as f:
        f.write(sig + "\n")
