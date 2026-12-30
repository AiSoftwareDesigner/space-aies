#!/usr/bin/env python3
"""Missed @-mentions after a bot outage (READ-ONLY on Slack; never posts).

openab_watchdog.py records outage windows {bot, start, end} in state/watchdog.json. process() scans,
with the bot's own token, every channel the bot is in (users.conversations, conversations.history /
replies from start-2min to end+1min) for HUMAN messages that @-mention the bot and have no later
message or reaction from it. Hits are queued once (deduped by channel:ts:uid) in
state/missed-mentions.json; mention_followup.py re-dispatches each one at most once.
CLI: missed_mentions.py scan <bot> <start_unix> [<end_unix>]   (manual, read-only, prints hits)
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

ROOT = Path(os.environ.get("OPENAB_HOME") or Path(__file__).resolve().parents[1])
sys.path.insert(0, str(Path(__file__).resolve().parent))
QUEUE = ROOT / "state" / "missed-mentions.json"
LOG = ROOT / "logs" / "watchdog.log"
MAX_WINDOW = 6 * 3600
TOKEN_PREFIX = {"antigravity": "agy"}


def log(msg: str) -> None:
    LOG.parent.mkdir(exist_ok=True)
    with open(LOG, "a", encoding="utf-8") as fh:
        fh.write(time.strftime("%F %T ") + "missed: " + msg + "\n")


def _api(token: str, method: str, params: dict) -> dict:
    import acp_common as ac
    return ac.slack_api(token, method, params, get=True)


def bot_ids() -> dict:
    try:
        return json.loads((ROOT / "state" / "bot_ids.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def token_of(bot: str) -> str:
    try:
        return (ROOT / f"{TOKEN_PREFIX.get(bot, bot)}-bot.token").read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def load_queue() -> dict:
    try:
        q = json.loads(QUEUE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        q = {}
    q.setdefault("items", {})
    return q


def save_queue(q: dict) -> None:
    cutoff = time.time() - 3 * 86400
    q["items"] = {k: v for k, v in q["items"].items() if float(v.get("queued_at") or 0) >= cutoff}
    QUEUE.parent.mkdir(parents=True, exist_ok=True)
    tmp = QUEUE.with_suffix(".tmp")
    tmp.write_text(json.dumps(q, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, QUEUE)


def is_human(msg: dict, bot_uids: set) -> bool:
    uid = msg.get("user")
    if not uid:
        return False
    tts = msg.get("thread_ts")
    if tts:
        try:
            import captains
            cap = captains.captain(tts)
            if cap and cap.get("user_id") == uid:
                return msg.get("subtype") in (None, "thread_broadcast", "file_share")
        except Exception:
            pass
    return not msg.get("bot_id") and uid not in bot_uids \
        and msg.get("subtype") in (None, "thread_broadcast", "file_share")


# Bot messages that are NOT an answer: acks ("收到，…"), queued acks, progress notices/bars,
# "已阅读" tool traces, wake/stop/recovery notices. Only a real answer closes a mention.
NON_ANSWER_RE = re.compile(
    r"^(?::[a-z_]+:\s*)*(?:<@[A-Z0-9]+>\s*)?(?:收到[，,]|⏳|⏱|♻️|:mag_right:|🔎|已阅读|跟进[（(：:]|"
    r"这一轮(?:超时|失败|已停止|处理失败)|网络或服务暂时不可用|这条线程的会话出了问题)"
)
BAR_RE = re.compile(r"任务进度|▓|░|本轮已结束|进度见下方进度条")


def real_reply(text: str) -> bool:
    """True only for a substantive bot answer (not an ack / queued ack / progress / notice)."""
    t = (text or "").strip()
    if not t or NON_ANSWER_RE.search(t):
        return False
    if BAR_RE.search(t) and len(t) < 400:
        return False
    return len(t) >= 12


def answered(msg: dict, thread: list, uid: str) -> bool:
    # A reaction only means "received" (openab reacts on receipt) -> NOT an answer.
    t0 = float(msg["ts"])
    return any(m.get("user") == uid and float(m.get("ts") or 0) > t0 and real_reply(m.get("text") or "")
               for m in thread)


def find_missed(messages_by_thread: dict, uid: str, bot_uids: set, start: float, end: float) -> list[dict]:
    """Pure: {thread_ts: [messages]} -> human mentions of uid in [start,end] with no reply/reaction from uid."""
    out = []
    for tts, msgs in messages_by_thread.items():
        for m in msgs:
            try:
                t = float(m.get("ts") or 0)
            except ValueError:
                continue
            if not (start <= t <= end) or f"<@{uid}>" not in (m.get("text") or ""):
                continue
            if is_human(m, bot_uids) and not answered(m, msgs, uid):
                out.append({"ts": m["ts"], "thread_ts": tts, "user": m.get("user"), "text": m.get("text") or ""})
    return out


def scan(bot: str, start: float, end: float, api=_api) -> list[dict]:
    token, ids = token_of(bot), bot_ids()
    uid = ids.get(bot, "")
    if not (token and uid):
        return []
    start = max(start - 120, end - MAX_WINDOW)
    end = end + 60
    chans, cursor = [], ""
    while True:
        r = api(token, "users.conversations", {"types": "public_channel,private_channel", "limit": 200,
                                               "exclude_archived": "true", **({"cursor": cursor} if cursor else {})})
        if not r.get("ok"):
            log(f"{bot}: users.conversations {r.get('error')}")
            break
        chans += [c["id"] for c in r.get("channels") or []]
        cursor = (r.get("response_metadata") or {}).get("next_cursor") or ""
        if not cursor:
            break
    hits = []
    for ch in chans:
        # roots posted in the window + roots with thread activity in the window (look back 1 day for roots)
        h = api(token, "conversations.history", {"channel": ch, "oldest": f"{start - 86400:.6f}", "latest": f"{end:.6f}",
                                                 "limit": 200})
        if not h.get("ok"):
            log(f"{bot}: history {ch} {h.get('error')}")
            continue
        threads: dict = {}
        for m in h.get("messages") or []:
            threads.setdefault(m["ts"], [m])
            if m.get("reply_count") and float(m.get("latest_reply") or 0) >= start:
                rr = api(token, "conversations.replies", {"channel": ch, "ts": m["ts"], "oldest": f"{start:.6f}", "limit": 200})
                if rr.get("ok"):
                    threads[m["ts"]] = [m] + [x for x in rr.get("messages") or [] if x.get("ts") != m["ts"]]
        for hit in find_missed(threads, uid, set(ids.values()), start, end):
            hit.update(channel=ch, bot=bot, uid=uid)
            hits.append(hit)
    return hits


def enqueue(hits: list[dict], window: dict) -> int:
    q = load_queue()
    n = 0
    for h in hits:
        key = f"{h['channel']}:{h['ts']}:{h['uid']}"
        if key in q["items"]:
            continue
        q["items"][key] = {**h, "text": h["text"][:400], "status": "pending", "queued_at": time.time(),
                           "outage": [window["start"], window["end"]]}
        n += 1
    save_queue(q)
    return n


def process(st: dict, api=_api) -> None:
    """Scan outage windows whose bot is healthy now; drop processed windows from st."""
    keep = []
    for win in st.get("outages") or []:
        rec = (st.get("bots") or {}).get(win["bot"]) or {}
        if not rec.get("healthy"):
            keep.append(win)
            continue
        hits = scan(win["bot"], float(win["start"]), float(win["end"]), api)
        n = enqueue(hits, win)
        log(f"{win['bot']}: scanned outage {int(win['start'])}-{int(win['end'])}: {len(hits)} missed, {n} new queued")
    st["outages"] = keep


if __name__ == "__main__":
    if len(sys.argv) >= 4 and sys.argv[1] == "scan":
        end = float(sys.argv[4]) if len(sys.argv) > 4 else time.time()
        for h in scan(sys.argv[2], float(sys.argv[3]), end):
            print(json.dumps(h, ensure_ascii=False))
    else:
        print(__doc__)
