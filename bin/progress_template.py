#!/usr/bin/env python3
"""统一进度条模板（管理员 2026-10-17：所有 bot 进度条要统一，以 Antigravity 的为准）。

ACP 类 bot（Antigravity / Cursor / Claude / ChatGPT）自己写真实计划；Gemini-web 和 GrokBot 这类
webhook/网页 bot 写不了，就统一用这里的同一套三步模板，保证：
  * 标题只写任务本身（不再带「队长 Grok：」之类前缀，🇨🇳 已经表示队长）；
  * 三步名字所有 bot 一样；
  * 每轮新指令带新的 turn/started_at，进度条据此清掉上一轮的完成时间（以前会显示上一轮的 12:58）；
  * 执行期间写 state/busy 标记，进度条显示「🟢 执行中」，不再在干活时显示「⏸ 本轮已结束」。
只用标准库，relay 进程可直接 import。"""
import json, os, re, time

ROOT = os.environ.get("OPENAB_HOME") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STEPS = ("接收并解析指令", "执行任务", "整理结果并汇报")
LIVE_TTL = 1800          # 单轮最长按 30 分钟算；正常结束时会立即清掉


def title_of(text: str, limit: int = 24) -> str:
    body = " ".join(re.sub(r"<@[A-Z0-9]+>", "", text or "").split())
    first = re.split(r"[。！？!?\n]", body, maxsplit=1)[0].strip(" ，,：:") or body
    return (first[:limit] + ("…" if len(first) > limit else "")) or "处理指令"


def _path(ts: str) -> str:
    return os.path.join(ROOT, "workspace", f"PROGRESS_{ts}.json")


def write(channel: str, ts: str, title: str, phase: str, evidence: str, reason: str = "") -> dict:
    """phase: doing | done | failed. doing 开新一轮；done/failed 沿用本轮 turn 和标题。"""
    p = _path(ts)
    turn = time.time()
    if phase != "doing":
        try:
            old = json.load(open(p, encoding="utf-8"))
            if old.get("template"):
                turn = float(old.get("turn") or turn)
                title = old.get("title") or title
        except (OSError, ValueError, TypeError):
            pass
    # 证据用计划文件本身（每次写入都会刷新）：以前用 relay.log，pro 应用的日志不一定在本轮更新，进度条会卡在「待核验」
    ev = {"file": p}
    last = STEPS[2] if phase != "failed" else f"汇报失败（{reason or 'error'}），未回答，请重新 @"
    plan = {"channel": channel, "title": title or "处理指令", "turn": turn, "started_at": turn,
            "template": True,
            "steps": [{"name": STEPS[0], "status": "done", "evidence": ev},
                      {"name": STEPS[1], "status": "doing" if phase == "doing" else "done", "evidence": ev},
                      {"name": last, "status": "done" if phase == "done" else "todo", "evidence": ev}]}
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p + ".tmp", "w", encoding="utf-8") as f:
        json.dump(plan, f, ensure_ascii=False, indent=1)
    os.replace(p + ".tmp", p)
    return plan


def take_bar(ts: str, bot: str, reopen: bool) -> None:
    """进度条跟随本轮队长；reopen=True 重新打开，False 收尾。"""
    st_file = os.path.join(ROOT, "state", "progress", f"{ts}.json")
    if not os.path.exists(st_file):
        return
    try:
        st = json.load(open(st_file, encoding="utf-8"))
        st.update(bot=bot, closed=not reopen, closed_bumps=0)
        with open(st_file + ".tmp", "w", encoding="utf-8") as f:
            json.dump(st, f, ensure_ascii=False, indent=1)
        os.replace(st_file + ".tmp", st_file)
    except (OSError, ValueError):
        pass


def mark_live(uid: str, ts: str, on: bool, app: str = "") -> None:
    if not uid:
        return
    f = os.path.join(ROOT, "state", "busy", f"{uid}_{ts}.json")
    try:
        if on:
            os.makedirs(os.path.dirname(f), exist_ok=True)
            with open(f, "w", encoding="utf-8") as fh:
                json.dump({"pid": os.getpid(), "app": app, "at": time.time(), "webhook": True, "ttl": LIVE_TTL}, fh)
        elif os.path.exists(f):
            os.remove(f)
    except OSError:
        pass
