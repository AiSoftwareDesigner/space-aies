#!/usr/bin/env python3
"""本机资源卡。和队长规则文件里的「可呼叫的 bot」用同一份内容。"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

HOME = Path("/home/ubuntu/ai-group-chat")
BOT_IDS = HOME / "state" / "bot_ids.json"
CAPTAIN = HOME / "team" / "CAPTAIN_MEMORY.md"
STAMP = HOME / "state" / "skill_captain_read.json"
WS = HOME / "workspace"
START = "<!-- HOST_RESOURCES_START -->"
END = "<!-- HOST_RESOURCES_END -->"
TZ = timezone(timedelta(hours=8))
OTHER = ("think16", "gamepc")


def now() -> str:
    return datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S UTC+8")


def hostname() -> str:
    try:
        return Path("/etc/hostname").read_text(encoding="utf-8").strip() or "本机"
    except OSError:
        return "本机"


def suffix() -> str:
    try:
        return (HOME / "bot-suffix.txt").read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def load_ids() -> dict[str, str]:
    try:
        data = json.loads(BOT_IDS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {str(k): str(v) for k, v in data.items() if v}


def is_other(name: str) -> bool:
    low = name.lower()
    return any(mark in low for mark in OTHER)


def show(name: str) -> str:
    if is_other(name) or "-" in name:
        return name
    suf = suffix()
    return f"{name}-{suf}" if suf else name


def section_body() -> str:
    host = hostname()
    ids = load_ids()
    lines = [
        "## [可呼叫的 bot]",
        "",
        f"这一节和《团队辩论合作》skill 每一轮附上的资源卡是同一份，生成来源是 `{BOT_IDS}`。",
        "呼叫就是在 Slack 网页端发一条消息，并在里面写对方的 `<@用户号>`。这条消息由 Slack 云端送给被 @ 的 bot。",
        "所有 bot 都用这一种方式呼叫。雷神、ThinkBook、GamePC、网页版，都叫得到。不要分成这台机器叫得到、另一台机器叫不到。",
        f"下面这份名单是在 `{host}` 上读出来的。名单里的每一个人都能被这样 @ 到。",
        "",
        "可以呼叫：",
    ]
    for name, uid in ids.items():
        lines.append(f"- {show(name)}（短名 `{name}`，`<@{uid}>`）")
    if not ids:
        lines.append("- （名单是空的）")
    lines += [
        "",
        "呼叫时保留 `<@用户号>`。改成纯文字的 @，云端不会把这次呼叫送给他。",
        "开串消息里 @ 到谁，这场临时团队就是谁。没进开串 @ 的人，这场不算成员，但不是叫不到。",
        "这个文件其他章节里的盲审、交叉质询、CHALLENGE、15 分钟熔断，不覆盖《团队辩论合作》skill。",
        "",
    ]
    return "\n".join(lines)


def sync_captain_file() -> str:
    body = section_body()
    block = f"{START}\n{body}{END}\n"
    try:
        text = CAPTAIN.read_text(encoding="utf-8")
    except OSError:
        text = ""
    if START in text and END in text:
        pre, rest = text.split(START, 1)
        _, post = rest.split(END, 1)
        if post.startswith("\n"):
            post = post[1:]
        new = pre + block + post
    else:
        new = block + "\n" + text
    if new != text:
        CAPTAIN.parent.mkdir(parents=True, exist_ok=True)
        CAPTAIN.write_text(new, encoding="utf-8")
    return body


def card() -> str:
    return "【可呼叫的 bot，每轮都看】\n" + section_body()


def _load_stamp() -> dict:
    try:
        return json.loads(STAMP.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_stamp(data: dict) -> None:
    STAMP.parent.mkdir(parents=True, exist_ok=True)
    tmp = STAMP.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(STAMP)


def digest(body: str) -> str:
    return hashlib.sha256(body.encode("utf-8")).hexdigest()[:12]


def note_ledger(ts: str, dig: str, read_at: str) -> None:
    path = WS / f"DEBATE_{ts}.md"
    line = (
        f"队长文件已读：{CAPTAIN} 的「可呼叫的 bot」，内容戳 {dig}，{read_at}。"
        "同一消息串内容戳不变不再读。"
    )
    try:
        old = path.read_text(encoding="utf-8") if path.exists() else ""
    except OSError:
        return
    if not path.exists():
        return
    if "队长文件已读：" in old and dig in old:
        return
    with path.open("a", encoding="utf-8") as handle:
        handle.write(f"\n- {line}\n")


def clause(ts: str, include_file: bool = True) -> str:
    """每轮给资源卡。队长文件这一节每个消息串每一版只附上一次。"""
    body = sync_captain_file()
    head = card()
    dig = digest(body)
    key = ts or ""
    stamp = _load_stamp()
    rec = stamp.get(key) if key else None
    if include_file and key and (not rec or rec.get("hash") != dig):
        read_at = now()
        stamp[key] = {"hash": dig, "read_at": read_at, "path": str(CAPTAIN)}
        _save_stamp(stamp)
        note_ledger(key, dig, read_at)
        return (
            head
            + f"\n【本串阅读队长文件】这是本串这一版的第一次，只读上面「可呼叫的 bot」。"
            f"内容戳 {dig}。同一消息串这个戳不变，就不再读 `{CAPTAIN}`。\n"
        )
    if rec and rec.get("hash") == dig:
        return (
            head
            + f"\n本串已于 {rec.get('read_at')} 读过队长文件「可呼叫的 bot」（内容戳 {dig}）。"
            "这一轮不重复读。\n"
        )
    return head + "\n"


def ensure_ledger_stamp(ts: str) -> None:
    rec = _load_stamp().get(ts or "")
    if not rec:
        return
    note_ledger(ts, rec.get("hash") or "", rec.get("read_at") or "")
