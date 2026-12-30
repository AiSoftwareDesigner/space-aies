#!/usr/bin/env python3
"""grokbot Socket Mode relay: forwards @-mentions to a Grok Bot webhook (per-app exclusive account pool, see pool.py / accounts.py).

  relay.py [--app main|pro1|...]   one process per Slack app (unit openab-grokbot / openab-grokbot@<app>)
The webhook payload carries "app" (and "bot_user") so the routine replies with
`send_reply.py --app <app>`.
"""
import argparse, asyncio, json, logging, os, queue, re, time, collections, fcntl, threading
from concurrent.futures import ThreadPoolExecutor
import websockets
import slackapi as S
import pool
import memory

def get_onboarding_memory() -> str:
    onboarding_file = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "rules", "ONBOARDING_MEMORY.md")
    if os.path.exists(onboarding_file):
        try:
            with open(onboarding_file, "r", encoding="utf-8") as f:
                return f.read().strip()
        except Exception:
            pass
    return ""


def _inflight_paths():
    p = os.environ.get("OPENAB_INFLIGHT_FILE") or os.path.join(S.DIR, "state", "inflight.json")
    return p, p + ".lock"

def _load_inflight_locked(lock_f):
    inf_file, _ = _inflight_paths()
    if os.path.exists(inf_file):
        try:
            with open(inf_file, "r") as f:
                return json.load(f)
        except Exception:
            return {}
    return {}

def _save_inflight_locked(inf):
    inf_file, _ = _inflight_paths()
    os.makedirs(os.path.dirname(inf_file), exist_ok=True)
    tmp = inf_file + f".tmp.{os.getpid()}"
    with open(tmp, "w") as f:
        json.dump(inf, f, indent=1)
    os.replace(tmp, inf_file)

def record_inflight(ts, ch, thread_ts, user, used, app, payload=None):
    inf_file, lock_file = _inflight_paths()
    os.makedirs(os.path.dirname(lock_file), exist_ok=True)
    with open(lock_file, "w") as lock_f:
        fcntl.flock(lock_f, fcntl.LOCK_EX)
        try:
            inf = _load_inflight_locked(lock_f)
            key = f"{app}:{ts}"
            inf[key] = {
                "channel": ch,
                "thread_ts": thread_ts,
                "user": user,
                "dispatched_at": time.time(),
                "acct": used,
                "app": app,
                "ts": ts,
                "payload": payload,
                "retry_count": 0,
            }
            _save_inflight_locked(inf)
        finally:
            fcntl.flock(lock_f, fcntl.LOCK_UN)


def cleanup_inflight_by_thread(app, ch, thread_ts, rep_ts=None):
    """Find and remove any inflight task matching (app, ch, thread_ts) under flock."""
    inf_file, lock_file = _inflight_paths()
    if not os.path.exists(inf_file):
        return None
    cleaned_item = None
    os.makedirs(os.path.dirname(lock_file), exist_ok=True)
    with open(lock_file, "w") as lock_f:
        fcntl.flock(lock_f, fcntl.LOCK_EX)
        try:
            inf = _load_inflight_locked(lock_f)
            for k in list(inf.keys()):
                item = inf[k]
                task_app = item.get("app") or (k.split(":", 1)[0] if ":" in k else "main")
                if task_app == app and item.get("channel") == ch:
                    if item.get("thread_ts") == thread_ts or item.get("ts") == thread_ts:
                        task_ts = float(item.get("ts", 0)) if item.get("ts") else 0.0
                        if rep_ts is None or task_ts <= float(rep_ts):
                            cleaned_item = inf.pop(k)
            if cleaned_item:
                _save_inflight_locked(inf)
        finally:
            fcntl.flock(lock_f, fcntl.LOCK_UN)
    return cleaned_item


DIR = S.DIR
ap = argparse.ArgumentParser()
ap.add_argument("--app", default=os.environ.get("GROKBOT_APP", "main"))
APP = ap.parse_args().app if __name__ == "__main__" else "main"
LOGFILE = os.path.join(DIR, "relay.log") if APP == "main" else os.path.join(S.app_dir(APP), "relay.log")
os.makedirs(os.path.dirname(LOGFILE), exist_ok=True)
logging.basicConfig(filename=LOGFILE, level=logging.INFO,
                    format="%(asctime)s %(levelname)s [" + APP + "] %(message)s")
log = logging.getLogger("relay")
SEEN = collections.OrderedDict()
IDLE = 60

# 并发处理：不同线程并行，同一线程严格 FIFO 串行
_SIDE_CAP = 16
_EXECUTOR = ThreadPoolExecutor(max_workers=int(os.environ.get("GROKBOT_MAX_WORKERS", "64")))
_THREAD_INFLIGHT: dict[str, int] = {}
_THREAD_QUEUES: dict[str, queue.Queue] = {}
_THREAD_ACTIVE: set[str] = set()
_QUEUES_LOCK = threading.Lock()

_GROUP_CALL = None


def _group_call(ev):
    """分组呼叫（broadcast_fanout.py 代发的 @组名）-> 当作原发言人的消息处理；其它 bot 消息仍忽略。"""
    global _GROUP_CALL
    import re as _re
    m = _re.search(r"〔分组呼叫·[^｜〕]*｜(U[A-Z0-9]+)〕", ev.get("text", ""))
    if not m:
        return None
    if _GROUP_CALL is None:
        uids = set()
        try:
            home = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")  # bots/grok -> project root
            uids |= {b.get("bot_id") for b in json.load(open(os.path.join(home, "bots.json")))}
            g = json.load(open(os.path.join(home, "bot-groups.json")))
            uids |= {v.get("uid") for v in (g.get("members") or {}).values()}
            rg = json.load(open(os.path.join(home, "rules", "groups.json")))
            for grp in rg.get("groups", {}).values():
                uids |= set(grp.get("members", []))
        except Exception:
            pass
        _GROUP_CALL = uids
    if ev.get("user") not in _GROUP_CALL:
        return None
    ev = dict(ev, user=m.group(1)); ev.pop("bot_id", None); ev.pop("bot_profile", None)
    return ev


def _is_progress_message(text):
    if not text:
        return False
    if "收到，正在处理" in text or "Grok-Bot 正在深度分析与检索中" in text or "Grok-Bot 任务处理超时" in text:
        return True
    if text.startswith("⏳ Grok-Bot") or text.startswith(":hourglass_flowing_sand: Grok-Bot") or text.startswith(":hourglass: Grok-Bot"):
        return True
    if text.startswith("⚠️ Grok-Bot") or text.startswith(":warning: Grok-Bot"):
        return True
    if ("任务进度" in text or text.startswith("📌") or text.startswith(":pushpin:")) and re.search(r"[▓░]{3,}", text):
        return True
    return False


def handle_self_reply(ev, bot, my_uid, my_bot_id=None):
    if ev.get("type") != "message":
        return
    is_self = False
    if my_uid and ev.get("user") == my_uid:
        is_self = True
    elif my_bot_id and ev.get("bot_id") == my_bot_id:
        is_self = True
    elif ev.get("subtype") == "bot_message" and my_uid and ev.get("user") == my_uid:
        is_self = True
    if not is_self:
        return

    text = (ev.get("text") or "").strip()
    if _is_progress_message(text):
        return

    ch = ev.get("channel")
    tts = ev.get("thread_ts")
    if not ch or not tts:
        return

    cleaned_item = cleanup_inflight_by_thread(APP, ch, tts, ev.get("ts"))
    if not cleaned_item:
        return

    log.info("direct slack reply detected for app=%s ch=%s tts=%s, closed inflight", APP, ch, tts)
    try:
        memory.append(APP, tts, "bot", text, ev.get("ts"))
    except Exception as e:
        log.warning("memory append failed on direct reply: %s", e)

    orig_ts = cleaned_item.get("ts")
    if orig_ts and bot:
        try:
            S.call("reactions.remove", bot, {"channel": ch, "timestamp": orig_ts, "name": "eyes"})
            S.call("reactions.add", bot, {"channel": ch, "timestamp": orig_ts, "name": "white_check_mark"})
        except Exception as e:
            log.warning("reactions update failed on direct reply: %s", e)

    try:
        import progress_template as PT
        import captains
        PT.mark_live(my_uid, tts, False)
        if my_uid and (captains.captain(tts) or {}).get("user_id") == my_uid:
            PT.write(ch, tts, "", "done", LOGFILE)
            PT.take_bar(tts, "grokbot", reopen=False)
    except Exception as e:
        log.warning("progress cleanup failed on direct reply: %s", e)


_REPORT_RE = re.compile(r"(✅|⚠️|⚠|🔍|:white_check_mark:|:warning:|:mag:|完成|卡住|待审核)")


def _bot_report(ev, my_uid):
    """管理员 2026-10-19：组员 bot 做完/卡住/待审核时 @ 队长 grokbot，必须能叫醒 grokbot。
    只放行第一～三行带 ✅/⚠️/🔍 状态的回报；进度条、「收到，正在处理」照旧忽略，避免 bot 互相刷屏。"""
    text = ev.get("text", "") or ""
    if not my_uid or f"<@{my_uid}>" not in text or ev.get("user") == my_uid:
        return None
    head = "\n".join(text.strip().splitlines()[:3])
    head = re.sub(r"<@U[A-Z0-9]+(?:\|[^>]*)?>", "", head)
    if "还在处理" in head or "正在处理" in head or not _REPORT_RE.search(head):
        return None
    log.info("bot report accepted from %s ts=%s", ev.get("user"), ev.get("ts"))
    ev = dict(ev); ev.pop("bot_id", None); ev.pop("bot_profile", None)
    return ev


def handle(ev, bot, my_uid, my_bot_id=None):
    if ev.get("type") == "message":
        handle_self_reply(ev, bot, my_uid, my_bot_id)
        return
    if ev.get("type") == "app_mention" and ev.get("bot_id") and not ev.get("subtype"):
        gc = _group_call(ev) or _bot_report(ev, my_uid)
        if gc:
            ev = gc
        else:
            # 允许其他 Bot（如队长派活或实机测试）@ 本 bot，严格防循环风暴（管理员 2026-11-03 规则 14）
            u = ev.get("user")
            txt = ev.get("text", "")
            if u != my_uid and my_uid and f"<@{my_uid}>" in txt:
                # 排除自身循环、进度条、回执与系统通知
                if not (txt.startswith("收到，正在处理") or "任务进度" in txt or "PROGRESS_" in txt or txt.startswith("🇨🇳 收到")):
                    ev = dict(ev)
                    ev.pop("bot_id", None)
                    ev.pop("bot_profile", None)
    if ev.get("type") != "app_mention" or ev.get("bot_id") or ev.get("subtype"):
        return

    # 检查分组呼叫：如果 @ 了本 bot 所属的分组，当作 @ 本 bot 处理
    is_group_mention = False
    if my_uid:
        try:
            import sys as _sys
            _sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "bin"))
            import group_mention_handler
            if group_mention_handler.check(ev.get("text", ""), my_uid):
                is_group_mention = True
                log.info("group mention detected for uid=%s ts=%s", my_uid, ev.get("ts"))
        except Exception as e:
            log.warning("group mention check failed: %s", e)

    if my_uid and not is_group_mention and f"<@{my_uid}>" not in ev.get("text", ""):
        return
    try:  # 只是被「提到」（前面已 @ 了别的 bot）不接单；分组呼叫 / 「@我 协助」照常
        import sys as _sys
        _sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "bin"))
        import addressing
        if not addressing.addressed(ev.get("text", ""), my_uid):
            log.info("not addressed (mentioned in passing) ts=%s", ev.get("ts")); return
    except Exception as e:
        log.warning("addressing check failed: %s", e)
    ts = ev.get("ts"); ch = ev.get("channel")
    if ts in SEEN:
        return
    SEEN[ts] = 1
    while len(SEEN) > 2000: SEEN.popitem(last=False)
    try:  # 语音自动转文字（本机 openab-stt，免费离线）；失败原样继续
        import sys as _sys
        _sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "bin"))
        import voice_stt
        ev = voice_stt.enrich(ev, bot, log)
    except Exception as e: log.warning("voice stt hook failed: %s", e)
    try:  # 附件/图片自动下载至本机工作区，并在 text 和 files 中注入路径
        import slack_attachment
        ev = slack_attachment.enrich(ev, bot, log)
    except Exception as e: log.warning("slack attachment hook failed: %s", e)
    thread_ts = ev.get("thread_ts") or ts
    log.info("mention ch=%s ts=%s user=%s", ch, ts, ev.get("user"))
    is_cap = False
    try:  # 人类点名队长 -> 立刻写 captains.json（以前 grokbot 从不记，旗子和进度条都跟错人）
        import sys as _sys
        _sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "bin"))
        import captains
        rec = captains.note_designation(thread_ts, ev.get("text", ""), ts)
        if rec: log.info("captain %s -> %s", thread_ts, rec.get("name"))
        cap = captains.captain(thread_ts) or {}
        is_cap = cap.get("user_id") == my_uid or cap.get("name") in ("grokbot", "grok")
        if is_cap:  # 统一模板（bin/progress_template.py）：与 Gemini 同一套标题/步骤；每轮新 turn；执行中写 busy 标记
            import progress_template as PT
            PT.mark_live(my_uid, thread_ts, True, app=APP)
            PT.write(ch, thread_ts, PT.title_of(ev.get("text", "")), "doing", LOGFILE)
            PT.take_bar(thread_ts, "grokbot", reopen=True)
    except Exception as e: log.warning("captain progress handling failed: %s", e)
    try: S.call("reactions.add", bot, {"channel": ch, "timestamp": ts, "name": "eyes"})
    except Exception as e: log.warning("reaction failed: %s", e)
    user_mention = f"<@{ev.get('user')}> " if ev.get("user") else ""
    try:
        # 回执与 Antigravity/Cursor/Gemini 统一：「🇨🇳 @人 收到，正在处理「摘要」；进度见下方进度条。」
        import progress_template as PT
        ack_text = f"{'🇨🇳 ' if is_cap else ''}{user_mention}收到，正在处理「{PT.title_of(ev.get('text', ''))}」；进度见下方进度条。"
        S.call("chat.postMessage", bot, {"channel": ch, "thread_ts": thread_ts, "text": ack_text})
    except Exception as e:
        log.warning("text ack failed: %s", e)
    try:
        import sys as _sys
        _sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "bin"))
        import acp_common as _ac
        called = _ac.relay_call(bot, ch, thread_ts, my_uid, ev.get("user") or "", ev.get("text") or "", from_bot=bool(ev.get("bot_id")))
        if called:
            S.call("chat.postMessage", bot, {"channel": ch, "thread_ts": thread_ts, "text": called})
            log.info("captain call posted, model skipped")
            return
    except Exception as e:
        log.warning("captain call hook failed: %s", e)
    thread = []
    try:
        r = S.call("conversations.replies", bot, {"channel": ch, "ts": thread_ts, "limit": 50}, form=True)
        thread = [{"user": m.get("user") or m.get("bot_id"), "ts": m.get("ts"), "text": m.get("text", "")}
                  for m in r.get("messages", [])][-20:]
        if not r.get("ok"): log.warning("replies error: %s", r.get("error"))
    except Exception as e: log.warning("replies failed: %s", e)
    try:
        for m in thread:
            if m.get("ts") and m.get("user") and m.get("user") != my_uid and not str(m.get("user")).startswith("B"):
                memory.append(APP, thread_ts, "human", m.get("text"), m["ts"], m.get("user"))
        memory.append(APP, thread_ts, "human", ev.get("text", ""), ts, ev.get("user"))
        mem = memory.compact(memory.load(APP, thread_ts), cap=int(os.environ.get("GROKBOT_PAYLOAD_MEMORY_CAP", "3000")))
    except Exception as e:
        log.warning("memory failed: %s", e); mem = ""
    payload = {"app": APP, "channel": ch, "thread_ts": thread_ts, "ts": ts, "user": ev.get("user"), "bot_user": my_uid,
               "bot_token": bot,
               "text": ev.get("text", ""),
               "files": ev.get("attachment_files") or [],
               "reply_with": f"send_reply.py --app {APP} --channel {ch} --thread_ts {thread_ts} --ts {ts}",
               "memory_file": memory.path(APP, thread_ts),
               "onboarding_memory": get_onboarding_memory(),
               # 路由字段放最前、记忆放最后：webhook 唤醒只显示正文前约 4KB，以前 memory 在最前把 channel/text 挤掉，整条被当成测试丢弃
               "memory": mem,
               "thread": [dict(m, text=(m.get("text") or "")[:300]) for m in thread[-8:]]}
    used = None
    max_retries = int(os.environ.get("GROKBOT_SEND_RETRIES", "3"))
    for attempt in range(1, max_retries + 1):
        try:
            used = pool.send(APP, payload, S.post_json, log)
            if used:
                break
        except Exception as e:
            log.warning("pool.send attempt %d exception: %s", attempt, e)
        if attempt < max_retries:
            backoff = attempt * 2
            log.info("pool.send attempt %d failed for ts=%s, retrying in %ds...", attempt, ts, backoff)
            time.sleep(backoff)

    if not used:
        log.error("webhook gave up ts=%s after %d attempts", ts, max_retries)
        try:  # 明确告知失败与重试情况，杜绝静默吞消息
            S.call("chat.postMessage", bot, {"channel": ch, "thread_ts": thread_ts,
                   "text": f"{user_mention}⚠️ 这条没能交给后台：Grok 账号池调用失败（额度用完或网络异常，已自动重试 {max_retries} 次仍未成功）。"
                           "额度恢复或网络稳定后会自动可用，请稍后在本线程再 @ 我一次。"})
        except Exception as e:
            log.warning("give-up notice failed: %s", e)
    else:
        log.info("task dispatched to grok pool account=%s ts=%s", used, ts)
        try:
            record_inflight(ts, ch, thread_ts, ev.get("user"), used, APP, payload=payload)
        except Exception as e:
            log.warning("record inflight failed: %s", e)


def _handle_with_queue(ev, bot, my_uid, my_bot_id):
    """Different Slack threads run together. One thread runs at most _SIDE_CAP at once."""
    thread_ts = ev.get("thread_ts") or ev.get("ts") or "default"
    spawn = False
    with _QUEUES_LOCK:
        q = _THREAD_QUEUES.setdefault(thread_ts, queue.Queue())
        q.put((ev, bot, my_uid, my_bot_id))
        inflight = _THREAD_INFLIGHT.get(thread_ts, 0)
        if inflight < _SIDE_CAP:
            _THREAD_INFLIGHT[thread_ts] = inflight + 1
            _THREAD_ACTIVE.add(thread_ts)
            spawn = True
    if spawn:
        try:
            _EXECUTOR.submit(_thread_worker, thread_ts)
        except Exception as e:
            log.warning("side spawn failed thread %s: %s", thread_ts, e)
            with _QUEUES_LOCK:
                left = _THREAD_INFLIGHT.get(thread_ts, 1) - 1
                if left <= 0:
                    _THREAD_INFLIGHT.pop(thread_ts, None)
                    _THREAD_ACTIVE.discard(thread_ts)
                else:
                    _THREAD_INFLIGHT[thread_ts] = left


def _thread_worker(thread_ts):
    """Pull this thread's queue until it is empty. Exceptions stay in this worker."""
    try:
        while True:
            with _QUEUES_LOCK:
                q = _THREAD_QUEUES.get(thread_ts)
                if q is None or q.empty():
                    left = _THREAD_INFLIGHT.get(thread_ts, 1) - 1
                    if left <= 0:
                        _THREAD_INFLIGHT.pop(thread_ts, None)
                        _THREAD_ACTIVE.discard(thread_ts)
                        if q is not None and q.empty():
                            _THREAD_QUEUES.pop(thread_ts, None)
                    else:
                        _THREAD_INFLIGHT[thread_ts] = left
                    return
                ev, bot, my_uid, my_bot_id = q.get_nowait()
            try:
                handle(ev, bot, my_uid, my_bot_id)
            except Exception as e:
                log.warning("handle failed for thread %s: %s", thread_ts, e)
            finally:
                try:
                    q.task_done()
                except Exception as e:
                    log.warning("task_done failed thread %s: %s", thread_ts, e)
    except Exception as e:
        log.warning("thread worker crashed %s: %s", thread_ts, e)
        with _QUEUES_LOCK:
            left = _THREAD_INFLIGHT.get(thread_ts, 1) - 1
            if left <= 0:
                _THREAD_INFLIGHT.pop(thread_ts, None)
                _THREAD_ACTIVE.discard(thread_ts)
            else:
                _THREAD_INFLIGHT[thread_ts] = left


async def run_once():
    app, bot = S.app_token(APP, "app"), S.app_token(APP, "bot")
    if not app or not bot:
        log.info("tokens missing; idling"); await asyncio.sleep(IDLE); return
    my_uid = None
    my_bot_id = None
    try:
        a = S.call("auth.test", bot); my_uid = a.get("user_id"); my_bot_id = a.get("bot_id")
        if not a.get("ok"): log.error("auth.test: %s", a.get("error"))
    except Exception as e: log.warning("auth.test failed: %s", e)
    r = S.call("apps.connections.open", app)
    if not r.get("ok"):
        log.error("connections.open: %s", r.get("error")); await asyncio.sleep(IDLE); return
    proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy") or S.PROXY
    async with websockets.connect(r["url"], proxy=proxy, max_size=None, ping_interval=15, ping_timeout=10, close_timeout=5) as ws:
        log.info("connected bot_uid=%s bot_id=%s", my_uid, my_bot_id)
        async for raw in ws:
            msg = json.loads(raw)
            if msg.get("envelope_id"):
                await ws.send(json.dumps({"envelope_id": msg["envelope_id"]}))
            if msg.get("type") == "disconnect":
                log.info("disconnect requested: %s", msg.get("reason")); return
            if msg.get("type") == "events_api":
                ev = msg.get("payload", {}).get("event", {})
                asyncio.get_running_loop().run_in_executor(_EXECUTOR, _handle_with_queue, ev, bot, my_uid, my_bot_id)

async def check_inflight_once(now=None):
    """Scan state/inflight.json once, alert and purge expired tasks for current APP instance under flock."""
    inf_file, lock_file = _inflight_paths()
    timeout_sec = int(os.environ.get("GROKBOT_INFLIGHT_TIMEOUT", "420"))  # healthy p50≈83s; hangs never return
    if not os.path.exists(inf_file):
        return
    try:
        os.makedirs(os.path.dirname(lock_file), exist_ok=True)
        to_alert = []
        to_heartbeat = []
        updated = False
        with open(lock_file, "w") as lock_f:
            fcntl.flock(lock_f, fcntl.LOCK_EX)
            try:
                inf = _load_inflight_locked(lock_f)
                if now is None:
                    now = time.time()
                for key, item in list(inf.items()):
                    # 1. Ownership check: Only the owning APP process handles its own tasks
                    task_app = item.get("app") or (key.split(":", 1)[0] if ":" in key else None)
                    if task_app:
                        if task_app != APP:
                            continue
                    else:
                        # Backward compatibility: legacy tasks without 'app' handled by 'main' only
                        if APP != "main":
                            continue

                    # 2. Skip already alerted or exhausted tasks
                    if item.get("alerted") or item.get("alert_exhausted"):
                        continue

                    dispatched_at = item.get("dispatched_at", 0)
                    elapsed = now - dispatched_at
                    if elapsed > timeout_sec:
                        retry_count = item.get("retry_count", 0)
                        pl = item.get("payload")
                        prev = item.get("acct")
                        # Root cause: Cursor webhook HTTP 200 = wake only; send_reply is async.
                        # Blind same-account re-POST doubles load and rarely helps a stuck worker.
                        # Fail over ONCE to a different pool account; otherwise alert and stop.
                        if retry_count < 1 and pl:
                            log.info("inflight timeout after %ss for key=%s acct=%s; trying DIFFERENT pool account once...",
                                     timeout_sec, key, prev)
                            try:
                                if prev:
                                    try:
                                        cfg = pool.config(); accts = pool.by_name(cfg)
                                        if prev in accts:
                                            pool.record(prev, "transient", accts[prev],
                                                        detail=f"inflight no-callback {timeout_sec}s; failover", now=now)
                                    except Exception as ex:
                                        log.warning("failover mark prev failed: %s", ex)
                                redisp = pool.send(APP, pl, S.post_json, log)
                                if redisp and redisp != prev:
                                    item["dispatched_at"] = now
                                    item["retry_count"] = retry_count + 1
                                    item["acct"] = redisp
                                    item["heartbeat_60"] = False
                                    item["heartbeat_300"] = False
                                    item["failover_from"] = prev
                                    updated = True
                                    log.info("inflight failover dispatch ok key=%s %s -> %s", key, prev, redisp)
                                    continue
                                log.warning("inflight failover did not get a different account (got=%s); alerting", redisp)
                            except Exception as ex:
                                log.warning("inflight failover failed for key=%s: %s", key, ex)
                        item["alerted"] = True
                        to_alert.append((key, dict(item)))
                    elif elapsed >= min(180, timeout_sec * 0.6) and not item.get("heartbeat_300"):
                        item["heartbeat_300"] = True
                        item["heartbeat_60"] = True
                        to_heartbeat.append((key, dict(item), 300))
                    elif elapsed >= 60 and not item.get("heartbeat_60"):
                        item["heartbeat_60"] = True
                        to_heartbeat.append((key, dict(item), 60))

                if to_alert or to_heartbeat or updated:
                    _save_inflight_locked(inf)
            finally:
                fcntl.flock(lock_f, fcntl.LOCK_UN)

        bot = S.app_token(APP, "bot")
        for key, item, hb_sec in to_heartbeat:
            ch = item.get("channel")
            tts = item.get("thread_ts") or item.get("ts") or key.split(":", 1)[-1]
            mins = hb_sec // 60
            text = f"⏳ Grok-Bot 正在深度分析与检索中（已处理 {mins} 分钟），请稍候..."
            if bot and ch:
                try:
                    S.call("chat.postMessage", bot, {
                        "channel": ch, "thread_ts": tts,
                        "text": text
                    })
                    log.info("sent heartbeat %ss for key=%s", hb_sec, key)
                except Exception as ex:
                    log.warning("inflight heartbeat postMessage failed: %s", ex)

        for key, item in to_alert:
            ch = item.get("channel")
            tts = item.get("thread_ts") or item.get("ts") or key.split(":", 1)[-1]
            acct_name = item.get("acct")
            log.warning("inflight task timeout after %ss: key=%s ch=%s app=%s acct=%s", timeout_sec, key, ch, APP, acct_name)
            post_ok = False
            if bot and ch:
                try:
                    res = S.call("chat.postMessage", bot, {
                        "channel": ch, "thread_ts": tts,
                        "text": f"⚠️ Grok 云端自动化已接收但 {timeout_sec}s 内未回调 Slack（webhook 仅=唤醒成功）。已避免同账号盲目重试；若有备用账号会切换一次。请再 @ 我，或检查 Cursor Grok Bot 例程/限流。"
                    })
                    if isinstance(res, dict) and res.get("ok"):
                        post_ok = True
                    else:
                        err = res.get("error") if isinstance(res, dict) else res
                        log.warning("inflight watchdog postMessage error: %s", err)
                except Exception as ex:
                    log.warning("inflight watchdog postMessage failed: %s", ex)

            # Webhook already returned 200; no-callback is a Cursor automation hang, not a bad key.
            # Do not burn the account as transient — that empties the pool. Log only.
            if acct_name:
                log.warning("inflight watchdog timeout acct=%s (accepted earlier; no send_reply) — not marking transient",
                            acct_name)

            # 至多一次语义：发送成功即清理；若调用失败则保留并记录失败次数，达到5次后标记 alert_exhausted
            with open(lock_file, "w") as lock_f:
                fcntl.flock(lock_f, fcntl.LOCK_EX)
                try:
                    inf = _load_inflight_locked(lock_f)
                    if post_ok or not (bot and ch):
                        inf.pop(key, None)
                    else:
                        cur = inf.get(key, item)
                        cur["alert_fail_count"] = cur.get("alert_fail_count", 0) + 1
                        if cur["alert_fail_count"] >= 5:
                            cur["status"] = "alert_failed"
                            cur["alert_exhausted"] = True
                        inf[key] = cur
                    _save_inflight_locked(inf)
                finally:
                    fcntl.flock(lock_f, fcntl.LOCK_UN)
    except Exception as e:
        log.warning("inflight watchdog error: %s", e)

async def inflight_watchdog():
    """Timeout watchdog loop: scan state/inflight.json every 15s."""
    while True:
        await asyncio.sleep(15)
        await check_inflight_once()

async def main():
    log.info("relay starting app=%s", APP)
    asyncio.create_task(inflight_watchdog())
    delay = 1
    while True:
        try:
            await run_once(); delay = 1
        except Exception as e:
            log.warning("loop error: %s", type(e).__name__ + ": " + str(e)[:200])
            await asyncio.sleep(delay); delay = min(delay * 2, 60)

if __name__ == "__main__":
    asyncio.run(main())
