#!/usr/bin/env python3
"""Re-mention a bot that was @'d and has not substantively replied.

Cursor posts a task with <@U...>. If that user has no real thread reply after
15 minutes, post one reminder in the same thread. Only ONE reminder per mention. No reminder while the bot is busy
(state/busy marker) or after it posted a timeout/failure notice.
"""

from __future__ import annotations

import json
import re
import time
import urllib.parse
import urllib.request
from pathlib import Path

HOME = Path("/home/ubuntu/ai-group-chat")
TOKEN = (HOME / "cursor-bot.token").read_text(encoding="utf-8").strip()
STATE_PATH = HOME / "mention-followup-state.json"
SELF_ID = "U0EXAMPLE013"
CHANNELS = ["C0EXAMPLE004"]
# 已退出，禁止再 @。提醒脚本也不得把旧消息里的点名重发一遍。
SKIP_USER_IDS = {"U0EXAMPLE018"}
MENTION_RE = re.compile(r"<@([A-Z0-9]+)>")
FIRST_NUDGE_SEC = 15 * 60
MAX_NUDGES = 1  # never ping the same mention more than once
BUSY_DIR = HOME / "state" / "busy"
BUSY_STALE_SEC = 15 * 60
# Adapter notices: progress (bot still working), timeout / failure / fresh-session.
PROGRESS_PREFIXES = ("⏳ 还在处理",)
STOP_PREFIXES = ("⏱ 这一轮超过", "⏱ 这一轮已停止", "♻️ 上下文已满", "这一轮超时", "这一轮失败", "网络或服务暂时不可用",
                 "这条线程的会话出了问题", "这一轮处理失败")
MAX_AGE_SEC = 3 * 3600
EMPTY_REPLIES = {
    "（没有文字回复）",
    "这一轮超时了。请再 @ 我一次。",
}


def slack(method: str, payload: dict) -> dict:
    data = urllib.parse.urlencode(payload, doseq=True).encode()
    request = urllib.request.Request(
        "https://slack.com/api/" + method,
        data=data,
        method="POST",
        headers={
            "Authorization": "Bearer " + TOKEN,
            "Content-Type": "application/x-www-form-urlencoded",
        },
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        body = json.loads(response.read().decode())
    if not body.get("ok"):
        raise RuntimeError(f"{method} {body.get('error')}")
    return body


def load_state() -> dict:
    if STATE_PATH.exists():
        try:
            data = json.loads(STATE_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                data.setdefault("nudges", {})
                data.setdefault("bots", {})
                return data
        except json.JSONDecodeError:
            pass
    return {"nudges": {}, "bots": {}}


def save_state(state: dict) -> None:
    # Drop nudges older than a day so the file stays small.
    cutoff = time.time() - 86400
    state["nudges"] = {
        key: value
        for key, value in state["nudges"].items()
        if float(value.get("at") or 0) >= cutoff
    }
    STATE_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def is_bot(state: dict, user_id: str) -> bool:
    cached = state["bots"].get(user_id)
    if isinstance(cached, bool):
        return cached
    info = slack("users.info", {"user": user_id})
    flag = bool((info.get("user") or {}).get("is_bot"))
    state["bots"][user_id] = flag
    return flag


def substantive(text: str) -> bool:
    cleaned = (text or "").strip()
    if not cleaned or cleaned in EMPTY_REPLIES:
        return False
    if cleaned.startswith("这一轮超时") or cleaned.startswith("这一轮失败"):
        return False
    # Adapter progress / timeout / recovery notes are not answers.
    if cleaned.startswith(PROGRESS_PREFIXES + STOP_PREFIXES):
        return False
    if cleaned.startswith("跟进："):
        return False
    return len(cleaned) >= 12


def bot_texts_after(messages: list, user_id: str, after_ts: str) -> list[str]:
    after = float(after_ts)
    out = []
    for message in messages or []:
        if message.get("user") != user_id:
            continue
        try:
            posted = float(message.get("ts") or 0)
        except ValueError:
            continue
        if posted > after:
            out.append((message.get("text") or "").strip())
    return out


def is_busy(user_id: str, thread_ts: str, now: float, busy_dir: Path = BUSY_DIR) -> bool:
    """Adapter (acp_common.Turn) writes state/busy/<bot uid>_<thread_ts>.json while a turn runs."""
    path = busy_dir / f"{user_id}_{thread_ts}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    if now - float(data.get("since") or 0) > BUSY_STALE_SEC:
        return False
    pid = int(data.get("pid") or 0)
    return pid > 0 and Path(f"/proc/{pid}").exists()


def decide(prior: int, texts_after: list[str], busy: bool, age: float) -> str:
    """Pure decision. Returns nudge | wait | close:<why>."""
    if prior >= MAX_NUDGES:
        return "close:max"
    if age < FIRST_NUDGE_SEC:
        return "wait"
    if any(substantive(t) for t in texts_after):
        return "close:replied"
    if busy:
        return "wait"
    last = texts_after[-1] if texts_after else ""
    if last.startswith(PROGRESS_PREFIXES):
        return "wait"
    if last.startswith(STOP_PREFIXES):
        # Timed out / failed: the bot already told the human how to continue.
        # Re-pinging would just re-run a 10-minute job.
        return "close:notice"
    return "nudge"


def reminder(user_id: str, original: str, nth: int) -> str:
    snippet = MENTION_RE.sub("", original or "")
    snippet = " ".join(snippet.split())
    if len(snippet) > 180:
        snippet = snippet[:180] + "…"
    return (
        f"<@{user_id}> 跟进（第一次）：你被 @ 之后超过 15 分钟没有实质回复。\n"
        f"原任务：{snippet}\n"
        "请直接在本线程回复。超时或「没有文字回复」不算回复。"
    )


def scan_channel(state: dict, channel: str, now: float) -> int:
    history = slack("conversations.history", {"channel": channel, "limit": 30})
    sent = 0
    roots = []
    for message in history.get("messages") or []:
        roots.append(message)
        if not message.get("reply_count"):
            continue
        replies = slack(
            "conversations.replies",
            {"channel": channel, "ts": message["ts"], "limit": 200},
        )
        roots.extend(replies.get("messages") or [])

    seen = set()
    latest: dict[tuple[str, str], dict] = {}
    for message in roots:
        ts = str(message.get("ts") or "")
        if not ts or ts in seen or message.get("user") != SELF_ID:
            continue
        seen.add(ts)
        text = message.get("text") or ""
        if text.startswith("跟进：") or "跟进（第一次）" in text or "跟进（第二次）" in text or "跟进（补发）" in text:
            continue
        try:
            posted = float(ts)
        except ValueError:
            continue
        age = now - posted
        if age > MAX_AGE_SEC:
            continue
        thread_ts = str(message.get("thread_ts") or ts)
        for user_id in dict.fromkeys(MENTION_RE.findall(text)):
            if user_id == SELF_ID or user_id in SKIP_USER_IDS:
                continue
            slot = latest.get((thread_ts, user_id))
            if slot is None or posted > slot["posted"]:
                latest[(thread_ts, user_id)] = {
                    "ts": ts,
                    "posted": posted,
                    "age": age,
                    "text": text,
                    "thread_ts": thread_ts,
                }

    for (thread_ts, user_id), slot in latest.items():
        if not is_bot(state, user_id):
            continue
        ts = slot["ts"]
        key = f"{channel}:{thread_ts}:{user_id}:{ts}"
        prior = int((state["nudges"].get(key) or {}).get("count") or 0)
        if prior >= MAX_NUDGES or slot["age"] < FIRST_NUDGE_SEC:
            continue
        replies = slack("conversations.replies", {"channel": channel, "ts": thread_ts, "limit": 200})
        texts = bot_texts_after(replies.get("messages") or [], user_id, ts)
        verdict = decide(prior, texts, is_busy(user_id, thread_ts, now), slot["age"])
        if verdict == "wait":
            continue
        if verdict.startswith("close:"):
            state["nudges"][key] = {"count": MAX_NUDGES, "at": now, "closed": verdict[6:]}
            continue
        slack(
            "chat.postMessage",
            {
                "channel": channel,
                "thread_ts": thread_ts,
                "text": reminder(user_id, slot["text"], prior + 1),
                "unfurl_links": "false",
                "unfurl_media": "false",
            },
        )
        state["nudges"][key] = {"count": prior + 1, "at": now}
        sent += 1
        print(f"nudged {user_id} on {ts} #{prior + 1}", flush=True)
    return sent


# ---------- missed mentions after an outage (queued by openab_watchdog / missed_mentions.py) ----------
MISSED_QUEUE = HOME / "state" / "missed-mentions.json"
WATCHDOG_STATE = HOME / "state" / "watchdog.json"
MISSED_MAX_AGE = 6 * 3600
LOCAL_TOKENS = {"cursor": "cursor", "claude": "claude", "antigravity": "agy", "chatgpt": "chatgpt"}


def missed_text(item: dict) -> str:
    snippet = " ".join(MENTION_RE.sub("", item.get("text") or "").split())
    if len(snippet) > 180:
        snippet = snippet[:180] + "…"
    return (f"<@{item['uid']}> 跟进（补发）：你离线期间这条 @ 没有收到回复。\n"
            f"原消息（<@{item.get('user')}>）：{snippet}\n请直接在本线程回复。")


def missed_decide(item: dict, healthy: bool, busy: bool, replied: bool, now: float) -> str:
    """Pure. -> post | wait | close:<why>. Each queued mention is re-dispatched at most once."""
    if item.get("status") != "pending":
        return "close:done"
    if item.get("uid") in SKIP_USER_IDS:
        return "close:skip"
    if now - float(item.get("ts") or 0) > MISSED_MAX_AGE:
        return "close:old"
    if replied:
        return "close:replied"
    if not healthy or busy:
        return "wait"
    return "post"


def dispatch_missed(now: float, api=None) -> int:
    import sys
    sys.path.insert(0, str(HOME / "bin"))
    import acp_common as ac
    api = api or ac.slack_api
    try:
        q = json.loads(MISSED_QUEUE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0
    try:
        wd = json.loads(WATCHDOG_STATE.read_text(encoding="utf-8")).get("bots") or {}
    except (OSError, ValueError):
        wd = {}
    sent = 0
    for key, item in (q.get("items") or {}).items():
        if item.get("status") != "pending":
            continue
        bot, uid = item.get("bot"), item.get("uid")
        tts = item.get("thread_ts") or item.get("ts")
        own = (HOME / f"{LOCAL_TOKENS.get(bot, bot)}-bot.token").read_text().strip()
        r = api(own, "conversations.replies", {"channel": item["channel"], "ts": tts, "oldest": item["ts"], "limit": 200}, True)
        if not r.get("ok"):
            continue  # cannot verify -> do not post
        msgs = r.get("messages") or []
        import missed_mentions as mm
        replied = mm.answered(item, msgs, uid)  # acks / queued acks / progress do NOT count
        verdict = missed_decide(item, bool((wd.get(bot) or {}).get("healthy")), is_busy(uid, tts, now), replied, now)
        if verdict == "wait":
            continue
        if verdict.startswith("close:"):
            item.update(status=verdict[6:], closed_at=now)
            continue
        sender = next(b for b in ("cursor", "claude", "antigravity") if b != bot)
        tok = (HOME / f"{LOCAL_TOKENS[sender]}-bot.token").read_text().strip()
        res = api(tok, "chat.postMessage", {"channel": item["channel"], "thread_ts": tts, "text": missed_text(item),
                                            "unfurl_links": False, "unfurl_media": False})
        item.update(status="dispatched" if res.get("ok") else "failed", closed_at=now, via=sender,
                    error=res.get("error") or "")
        sent += 1 if res.get("ok") else 0
        print(f"missed re-dispatch {bot} {key} -> {item['status']}", flush=True)
    tmp = MISSED_QUEUE.with_suffix(".tmp")
    tmp.write_text(json.dumps(q, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(MISSED_QUEUE)
    return sent


def main() -> None:
    state = load_state()
    now = time.time()
    total = 0
    for channel in CHANNELS:
        total += scan_channel(state, channel, now)
    save_state(state)
    try:
        total += dispatch_missed(now)
    except Exception as exc:  # noqa: BLE001
        print(f"missed dispatch error: {type(exc).__name__}: {exc}", flush=True)
    print(f"done sent={total}", flush=True)


if __name__ == "__main__":
    main()
