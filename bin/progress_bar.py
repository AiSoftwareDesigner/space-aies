#!/usr/bin/env python3
"""Captain progress bar: ONE Slack message per thread, edited in place (chat.update).

The captain of a thread writes workspace/PROGRESS_<thread_ts>.json at task start:
  {"channel": "C...", "title": "可选", "steps": [{"name": "起草", "status": "done|doing|todo"}, ...]}
and updates step status as work finishes. This watcher (openab-progress.service) polls,
posts the bar once as that thread's captain (captains.py decides who), then only edits
that same message, at most every THROTTLE seconds and only when the bar changed.
At 100% the bar shows ✅ 完成 and the thread is closed (no more edits).
  progress_bar.py            run forever
  progress_bar.py --once     one pass (tests)
  progress_bar.py render F   print the bar for a plan file (no Slack)
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import hashlib
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import acp_common as ac  # noqa: E402
import captains  # noqa: E402

ROOT = Path(os.environ.get("OPENAB_HOME") or Path(__file__).resolve().parents[1])
WS = ROOT / "workspace"
STATE = ROOT / "state" / "progress"
POLL = int(os.environ.get("PROGRESS_POLL", "10"))
THROTTLE = int(os.environ.get("PROGRESS_THROTTLE", "45"))
MAX_AGE = 24 * 3600
BUMP_AFTER = int(os.environ.get("PROGRESS_BUMP_AFTER", "6"))   # msgs below the bar before re-posting it at the bottom
BUMP_CHECK = int(os.environ.get("PROGRESS_BUMP_CHECK", "30"))  # seconds between thread scans per plan
REFRESH = int(os.environ.get("PROGRESS_REFRESH", "60"))       # re-render (clock/liveness) at least this often
REPORT_EVERY = int(os.environ.get("PROGRESS_REPORT_EVERY", "300"))  # skill A/B: every 5 min, in-place
STALL = int(os.environ.get("PROGRESS_STALL", "300"))           # no live turn + no activity this long -> stalled
WAKE_COOLDOWN = int(os.environ.get("PROGRESS_WAKE_COOLDOWN", "300"))  # 5 min between wakes -> max 15 min before escalate
MAX_WAKES = int(os.environ.get("PROGRESS_MAX_WAKES", "3"))     # per stall episode
MAX_TOTAL_WAKES = int(os.environ.get("PROGRESS_MAX_TOTAL_WAKES", "3"))  # cumulative wakes per human task
NO_HUMAN_PAUSE_SEC = int(os.environ.get("PROGRESS_NO_HUMAN_PAUSE_SEC", "43200"))  # auto-pause if human quiet 12h
MILESTONE_2H_SEC = int(os.environ.get("PROGRESS_2H_MILESTONE_SEC", "7200"))
# P3: bots that may @-wake a stalled captain. Current captain is ALWAYS excluded
# (self-poke is useless). chatgpt included so it can wake others when it is not captain.
WAKE_SENDER_CANDIDATES = ("claude", "antigravity", "chatgpt")
BUSY = ROOT / "state" / "busy"
WAIT_RE = re.compile(r"请管理员|等管理员|待管理员|等待管理员|静候管理员|管理员确认|管理员拍板|请您确认|是否同意|等你确认|等待确认|等待.*确认|等待.*审阅")
PLAN_WAIT_RE = re.compile(r"请管理员|等管理员|待管理员|等待管理员|静候管理员|管理员确认|管理员拍板|请您确认|是否同意|等你确认|等待确认|等待.*确认|等待.*审阅|本轮已结束|已结案归档|无新增回应|期限已到期|已逾.*无回应")
META_TITLE_RE = re.compile(r"^(?:收到，正在处理|cn:\s*:?wrench:?|wrench:|【修理工|【队长追问|【成员失能|【顺位接任|recycle:|本轮已结束|待补发答复)")


def _num_ts(val) -> float:
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val or "").strip()
    if not s:
        return 0.0
    try:
        return float(s)
    except ValueError:
        pass
    try:
        from datetime import datetime
        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except Exception:
        return 0.0


def _plan_waiting_reason(plan: dict | None, cur: str = "") -> str:
    if WAIT_RE.search(str(cur or "")):
        return "cur_waiting_human"
    if not isinstance(plan, dict):
        return ""
    title = str(plan.get("title") or "").strip()
    if title and META_TITLE_RE.search(title):
        return f"meta_title:{title[:24]}"
    if str(plan.get("deadline_status") or "").strip().lower() == "expired":
        return "deadline_expired"
    for fld in ("pending_next_send", "current_blocker", "title", "deadline_note"):
        val = str(plan.get(fld) or "")
        if val and PLAN_WAIT_RE.search(val):
            return f"plan_{fld}"
    non_done = [
        s for s in (plan.get("steps") or [])
        if isinstance(s, dict) and str(s.get("status") or "").strip().lower() not in DONE
    ]
    active_steps = [
        s for s in non_done
        if str(s.get("status") or "").strip().lower() in ("doing", "blocked", "waiting_human", "paused")
    ]
    if not active_steps and non_done:
        active_steps = [non_done[0]]
    for s in active_steps:
        for k in ("name", "blocker"):
            v = str(s.get(k) or "")
            if v and PLAN_WAIT_RE.search(v):
                return f"step_{k}"
        ev = s.get("evidence")
        if isinstance(ev, dict):
            note = str(ev.get("note") or "")
            if note and PLAN_WAIT_RE.search(note):
                return "step_note"
    return ""
ASK_RE = re.compile(r"进度|进展|到哪|第几|多少了|百分|progress|status", re.I)
CMD_TIMEOUT = int(os.environ.get("PROGRESS_CMD_TIMEOUT", "300"))
NAME_RE = re.compile(r"^PROGRESS_(\d{9,11}(?:\.\d+)?)\.json$")
DONE = ("done", "完成", "resolved", "ok", "✅")


AUTO_STUBS = ("执行新任务（真实步骤排查分析中）", "实施工程加固与代码修复", "全量自动化测试回归与验证")
AUTO_STUB_PREFIX = ("分析并执行新任务：",)


def _is_backchannel_channel(channel: str) -> bool:
    """Never post progress/hourglass into #bot-backchannel."""
    try:
        import backchannel as _bc
        bc_ch = str((_bc.load() or {}).get("channel_id") or "")
        return bool(bc_ch and channel and channel == bc_ch)
    except Exception:
        return False


def _is_stub(s) -> bool:
    """Placeholder rows the bar itself invented when a captain started a new turn without a plan."""
    if not isinstance(s, dict) or _claimed(s):
        return False
    nm = str(s.get("name") or "")
    return bool(s.get("stub")) or nm in AUTO_STUBS or nm.startswith(AUTO_STUB_PREFIX)


def settle_auto(path: Path, plan: dict, live, activity: float, now: float) -> bool:
    """An auto plan's placeholders never get evidence, so after the captain's turn ended the bar
    sat at e.g. 76% showing「⚠️ 停滞 / 队长未在执行」forever (and auto plans are never woken).
    Once no captain turn is live and the thread has been quiet STALL s, drop the placeholders
    so the bar closes as ✅ instead. Returns True if the plan file was rewritten."""
    if not plan.get("auto") or live is not False or not activity or now - activity < STALL:
        return False
    steps = [s for s in plan.get("steps") or [] if isinstance(s, dict)]
    keep = [s for s in steps if not _is_stub(s)]
    if len(keep) == len(steps):
        return False
    if not keep:
        # Do NOT fake 100% when the captain turn produced no claimed steps —
        # e.g. service restart killed an in-flight human @ before any Slack body.
        keep = [{
            "name": "待补发实质答复（回合中断，无可见正文）",
            "status": "pending",
            "evidence": [],
        }]
        plan["steps"] = keep
        plan["title"] = "待补发答复"
        path.write_text(json.dumps(plan, ensure_ascii=False, indent=1), encoding="utf-8")
        os.utime(path, (now - 1, now - 1))
        ac.log(f"progress settle {path.name}: empty turn — marked pending补发 instead of fake 100%")
        return True
    plan["steps"] = keep
    plan.pop("auto", None)
    plan["title"] = "本轮已结束"
    path.write_text(json.dumps(plan, ensure_ascii=False, indent=1), encoding="utf-8")
    os.utime(path, (now - 1, now - 1))          # not "newer than the bar" -> stays closed next pass
    ac.log(f"progress settle {path.name}: captain turn over, dropped {len(steps) - len(plan['steps'])} placeholder steps")
    return True


def bar(pct: int, width: int = 10) -> str:
    full = min(width, int(pct * width / 100 + 0.5))
    return "▓" * full + "░" * (width - full)


def _claimed(step: dict) -> bool:
    return str(step.get("status", "")).strip().lower() in DONE


def _evidence_list(step: dict) -> list[dict]:
    ev = step.get("evidence")
    if isinstance(ev, dict):
        return [ev]
    return [e for e in ev if isinstance(e, dict)] if isinstance(ev, list) else []


def check_evidence(step: dict, since: float, cache: dict) -> tuple[bool, str]:
    """A claimed-done step counts only if EVERY declared evidence item verifies:
    file: exists and modified after the plan started; cmd: exits 0 (cached per plan
    revision); git: repo has uncommitted changes or commits since the plan started.
    No evidence declared -> unverifiable -> stays in progress."""
    items = _evidence_list(step)
    if not items:
        return False, "未声明证据"
    for ev in items:
        if ev.get("file"):
            p = Path(str(ev["file"]))
            try:
                if p.stat().st_mtime < since - 1:
                    return False, f"文件未在任务开始后更新：{p}"
            except OSError:
                return False, f"文件不存在：{p}"
        elif ev.get("cmd"):
            key = f"{step.get('name')}|{ev['cmd']}|{cache.get('_rev')}"
            if key not in cache:
                try:
                    r = subprocess.run(str(ev["cmd"]), shell=True, cwd=str(WS), capture_output=True,
                                       timeout=CMD_TIMEOUT, stdin=subprocess.DEVNULL)
                    cache[key] = r.returncode
                except subprocess.TimeoutExpired:
                    cache[key] = -1
            if cache[key] != 0:
                return False, f"命令未通过（rc={cache[key]}）：{ev['cmd']}"
        elif ev.get("git"):
            repo = str(ev["git"])
            dirty = subprocess.run(["git", "-C", repo, "status", "--porcelain"], capture_output=True, text=True)
            new = subprocess.run(["git", "-C", repo, "log", f"--since=@{int(since)}", "--oneline"],
                                 capture_output=True, text=True)
            if dirty.returncode != 0 or not (dirty.stdout.strip() or new.stdout.strip()):
                return False, f"git 无改动：{repo}"
        else:
            return False, "证据格式不认识"
    return True, ""


def evaluate(plan: dict, since: float, cache: dict) -> list[tuple[dict, bool, str]]:
    steps = [s for s in plan.get("steps") or [] if isinstance(s, dict) and s.get("name")]
    out = []
    for s in steps:
        ok, why = check_evidence(s, since, cache) if _claimed(s) else (False, "")
        out.append((s, ok, why))
    return out


def short_status(total: int, done: int, pct: int, live, absent: str, activity: float, now: float,
                 signed: bool = False, waiting_human: bool = False) -> str:
    if signed:
        return "✅ 已签字"
    if total and done == total:
        return "✅ 完成"
    if absent:
        return "⚠️ 队长缺席"
    if live:
        return f"🟢 执行中 {pct}%"
    if waiting_human:
        return f"⏸ 等待审阅 {pct}%"
    if live is False and activity and (now or time.time()) - activity >= STALL:
        return f"⚠️ 停滞 {pct}%"
    return f"⏸ {pct}%"


def is_bar(text: str) -> bool:
    """A progress-bar / thread-name message (not a captain answer)."""
    t = str(text or "")
    return t.startswith(("📌", ":pushpin:")) or "任务进度" in t[:200]


def thread_title(ts: str, st: dict, api=ac.slack_api) -> tuple[str, bool]:
    """(name, signed) from the same source as thread_index (thread_names.json, else first 15 chars of root)."""
    try:
        import thread_index as ti
    except ImportError:
        return "", False
    ch = st.get("channel") or ""
    rec = ti.load(ti.NAMES).get(f"{ch}:{ts}") or {}
    name = rec.get("name") or ""
    if not name and ch:
        tok = _bot_token(st["bot"]) if st.get("bot") else captain_token(ts)[1]
        if "root_text" not in st and tok:
            r = api(tok, "conversations.replies", {"channel": ch, "ts": ts, "limit": 1}, get=True)
            msgs = r.get("messages") or [] if r.get("ok") else []
            if r.get("ok"):
                st["root_text"] = (msgs[0].get("text") or "") if msgs else ""
        name = ti.default_name(st.get("root_text") or "") if "root_text" in st else ""
    return name, ti.signed(ts)


def _hm(at) -> str:
    try:
        return time.strftime("%H:%M", time.localtime(float(at))) if at else ""
    except (TypeError, ValueError):
        return ""


def checklist(rows, sub: dict | None, events: list | None, auto: bool, done_at: dict | None,
              current: str = "") -> list[str]:
    """One row per step: ✅ verified · ☑️ claimed-but-unverified · 🔄 doing · ⬜ not started (italic = grey).
    Auto plans (captain wrote no plan) list the real finished actions from the activity log instead."""
    out = []
    if auto:
        # keep the steps finished before this new turn: ✅ done rows first, ⬜ not-started rows, then live events
        for s, ok, _ in rows:
            if _claimed(s):
                t = (done_at or {}).get(s["name"])
                out.append(f"✅ {s['name']}" + (f"  `{_hm(t)}`" if t else ""))
        ev = [e for e in events or [] if isinstance(e, dict) and e.get("text")]
        for e in ev[-8:]:
            out.append(f"▫️ _{e['text']}_" + (f"  `{_hm(e.get('at'))}`" if e.get("at") else ""))
        if len(ev) > 8:
            out.insert(0, f"_…前面还有 {len(ev) - 8} 项动态_")
        todo = [s for s, ok, _ in rows if not _claimed(s) and str(s.get("status", "")).strip().lower() != "doing"]
        name = next((s["name"] for s, ok, _ in rows if not _claimed(s) and str(s.get("status", "")).strip().lower() == "doing"), "")
        out.append(f"🔄 *{name or '规划步骤中'}*" + (f"（正在：{current}）" if current else "（实时动态见上）" if ev else ""))
        for s in todo:
            out.append(f"⬜ _{s['name']}_")
        return out
    for s, ok, why in rows:
        nm = s["name"]
        if ok:
            t = (done_at or {}).get(nm)
            out.append(f"✅ {nm}" + (f"  `{_hm(t)}`" if t else ""))
        elif _claimed(s):
            out.append(f"☑️ {nm}  _待核验：{why}_")
        elif str(s.get("status", "")).strip().lower() == "doing":
            extra = f"（{sub[nm]}）" if sub and nm in sub else ""
            out.append(f"🔄 *{nm}*{extra}")
            ev = [e for e in events or [] if isinstance(e, dict) and e.get("text")]
            if current:
                out.append(f"      ↳ 正在：{current}")
            for e in ev[-3:]:
                out.append(f"      ↳ ✓ {e['text']}  `{_hm(e.get('at'))}`")
        else:
            out.append(f"⬜ _{nm}_")
    return out


def render(plan: dict, clock: str | None = None, since: float = 0.0, cache: dict | None = None,
           activity: float = 0.0, live: bool | None = None, now: float = 0.0,
           sub: dict | None = None, absent: str = "", name: str = "", signed: bool = False,
           events: list | None = None, done_at: dict | None = None, current: str = "") -> tuple[str, str, int, int]:
    """Returns (text, key-without-update-clock, pct, verified). Percent = VERIFIED steps only.
    Layout: header line, status/heartbeat line, then a checklist (one row per step)."""
    rows = evaluate(plan, since, {} if cache is None else cache)
    total = len(rows)
    done = sum(1 for _, ok, _ in rows if ok)
    pct = int(done * 100 / total) if total else 0
    auto = bool(plan.get("auto"))
    title = str(plan.get("title") or "").strip()
    count = f"{done}/{total} 已核验"
    head = f"🇨🇳 任务进度{('（' + title + '）') if title else ''}  {bar(pct)} {pct}%（{count}）"
    cur_step = next((s["name"] for s, ok, _ in rows if not ok and str(s.get("status", "")).strip().lower() == "doing"), "")
    waiting_human = bool(WAIT_RE.search(cur_step))
    if total and done == total:
        state = "✅ 完成"
    elif live is None:
        state = "⏸ 等待队长"
    elif absent:
        state = f"⚠️ 队长缺席（{absent}，watchdog 重启中）"
    elif live:
        state = "🟢 执行中"
    elif waiting_human:
        state = "⏸ 等待管理员审阅"
    elif activity and ((now or time.time()) - activity) >= STALL:
        state = f"⚠️ 队长未在执行（已停 {int(((now or time.time()) - activity) // 60)} 分钟）"
    else:
        state = "⏸ 本轮已结束"
    if activity and done < total:
        state += f" · 最近活动 {time.strftime('%H:%M:%S', time.localtime(activity))}"
    if cur_step and cur_step != "规划步骤中":
        state += f" · 当前：{cur_step}"
    pending = [s["name"] for s, ok, _ in rows if _claimed(s) and not ok]
    if pending:
        state += f" · 待核验：{'、'.join(pending)}"
    show = current if live or str(current).startswith("已完成") else ""
    lines = [head, state] + checklist(rows, sub, events, auto, done_at, show)
    key = "\n".join(lines)
    if name:
        key = f"📌 {name}｜{short_status(total, done, pct, live, absent, activity, now, signed, waiting_human=waiting_human)}\n{key}"
    clock = clock or time.strftime("%H:%M:%S")
    return f"{key}\n_💓 心跳 {clock}（每 {REFRESH} 秒刷新）_", key, pct, done


def load(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def plan_start_time(plan: dict, path: Path, fallback: float) -> float:
    """Resolve a numeric task start; turn IDs are identifiers and may be non-numeric."""
    for value in (plan.get("started_at"), plan.get("turn")):
        try:
            if value not in (None, ""):
                return float(value)
        except (TypeError, ValueError):
            continue
    try:
        return path.stat().st_mtime
    except OSError:
        return fallback


def save(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def captain_token(ts: str) -> tuple[str, str]:
    """(bot name, token) of this thread's captain if it is a bot on this machine."""
    rec = captains.captain(ts) or {}
    name = str(rec.get("name") or "").lower()
    name = captains.ALIASES.get(name, name)
    uid = rec.get("user_id") or ""
    for b in captains.bots():
        if b["name"] == name or (uid and captains.bot_ids().get(b["name"]) == uid):
            return b["name"], captains._token(b["token"])
    return "", ""


def _pid_alive(pid) -> bool:
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, ValueError, TypeError):
        return False


def captain_live(ts: str, bot: str) -> tuple[bool, float]:
    """(a captain turn is running in this thread now, its marker mtime). Adapters write
    state/busy/<captain uid>_<ts>.json at turn start and refresh it while working."""
    uid = captains.bot_ids().get(bot) or ""
    f = BUSY / f"{uid}_{ts}.json"
    if not uid or not f.exists():
        return False, 0.0
    try:
        data = json.loads(f.read_text())
        if data.get("webhook"):
            return (time.time() - float(data.get("at") or 0) < float(data.get("ttl") or 600)), f.stat().st_mtime
        return _pid_alive(data.get("pid")), f.stat().st_mtime
    except (OSError, ValueError):
        return False, 0.0


def captain_absent(ts: str, bot: str) -> str:
    """'' if fine; else why the captain is absent.

    队长缺席专指掉线（watchdog healthy is False），由 watchdog 重启。
    辩论台账 absent.active 是辩论缺席，不得冒充队长缺席（TEAM_RULES）。
    """
    try:
        rec = (json.loads((ROOT / "state" / "watchdog.json").read_text()).get("bots") or {}).get(bot) or {}
    except (OSError, ValueError):
        rec = {}
    if rec and rec.get("healthy") is False:
        return "掉线"
    return ""


def _mtime(path: str) -> float:
    try:
        return Path(path).stat().st_mtime
    except OSError:
        return 0.0


def sub_progress(plan: dict, st: dict, now: float) -> tuple[dict, float]:
    """Live sub-progress for long steps: step "count": {"cmd": "prints N"} | {"glob": "pat"} |
    {"file": path, "pattern": regex}, optional "total". Also returns newest mtime of
    watched files (step "watch": [paths], evidence files, count files) as an activity signal."""
    out, newest = {}, 0.0
    prev = st.setdefault("counts", {})
    for s in plan.get("steps") or []:
        if not isinstance(s, dict) or not s.get("name"):
            continue
        for w in (s.get("watch") or []) if isinstance(s.get("watch"), list) else [s.get("watch")] if s.get("watch") else []:
            newest = max(newest, _mtime(str(w)))
        for ev in _evidence_list(s):
            if ev.get("file"):
                newest = max(newest, _mtime(str(ev["file"])))
        c = s.get("count")
        if not isinstance(c, dict) or _claimed(s):
            continue
        n = None
        try:
            if c.get("cmd"):
                r = subprocess.run(str(c["cmd"]), shell=True, cwd=str(WS), capture_output=True, text=True,
                                   timeout=30, stdin=subprocess.DEVNULL)
                m = re.search(r"\d+", r.stdout or "")
                n = int(m.group()) if m else None
            elif c.get("glob"):
                n = len(list(Path("/").glob(str(c["glob"]).lstrip("/"))))
            elif c.get("file"):
                newest = max(newest, _mtime(str(c["file"])))
                txt = Path(str(c["file"])).read_text(encoding="utf-8", errors="ignore")
                n = len(re.findall(str(c.get("pattern") or r"(?m)^.+$"), txt))
        except (OSError, subprocess.TimeoutExpired, re.error):
            n = None
        if n is None:
            continue
        p = prev.get(s["name"]) or {}
        if p.get("n") != n:
            prev[s["name"]] = {"n": n, "at": now}
            if p:
                newest = max(newest, now)
        total = c.get("total")
        out[s["name"]] = f"{n}/{total}" if total else str(n)
    return out, newest


def pick_wake_sender(cap: str, bots=None):
    """First local bot in WAKE_SENDER_CANDIDATES that is not the current captain.

    Never returns the captain (self-poke is a no-op). Returns None when the only
    candidate would be the captain or none of the candidates are configured.
    """
    bots = list(bots if bots is not None else captains.bots())
    by_name = {b["name"]: b for b in bots}
    for name in WAKE_SENDER_CANDIDATES:
        if name == cap:
            continue
        if name in by_name:
            return by_name[name]
    return None


def wake_captain(ts: str, st: dict, cur: str, idle_min: int, api=ac.slack_api, plan: dict | None = None) -> str:
    """One mention of the captain from another local bot so its adapter starts a turn.
    Never mentions humans; at most MAX_WAKES per stall and MAX_TOTAL_WAKES per human turn.
    Sender pool = WAKE_SENDER_CANDIDATES minus current captain (P3; includes chatgpt)."""
    if st.get("auto_paused"):
        return ""
    if int(st.get("total_wakes") or 0) >= MAX_TOTAL_WAKES:
        st["auto_paused"] = True
        st["auto_pause_reason"] = "max_total_wakes"
        return ""
    wait_why = _plan_waiting_reason(plan, cur)
    if wait_why:
        st["waiting_human"] = True
        ac.log(f"progress wake {ts}: skip waiting_human ({wait_why})")
        return ""
    cap = st["bot"]
    uid = captains.bot_ids().get(cap) or ""
    sender = pick_wake_sender(cap)
    if not uid:
        return ""
    if not sender:
        ac.log(
            f"progress wake {ts}: skip — no sender left after excluding captain={cap} "
            f"(candidates={list(WAKE_SENDER_CANDIDATES)})"
        )
        return ""
    token = captains._token(sender["token"])
    r = api(token, "conversations.replies", {"channel": st["channel"], "ts": ts, "limit": 200}, get=True)
    msgs = r.get("messages") or [] if r.get("ok") else []
    is_wake = lambda t: "⏰ 进度条检测到本线程队长已停" in str(t or "")
    last = next((m for m in reversed(msgs) if not is_bar(m.get("text")) and not is_wake(m.get("text"))), {})
    if last and not last.get("bot_id") and last.get("user") not in set(captains.bot_ids().values()):
        # 管理员 spoke last: normally openab dispatches. But if side lane already failed for
        # recent human @s in this thread, that dispatch is dead — still wake the captain.
        side_failed_recent = False
        try:
            uid = captains.bot_ids().get(cap) or ""
            side_path = ROOT / "state" / "side" / f"{uid}_{ts}.json"
            data = ac.load_json(side_path) if side_path.exists() else {}
            now = time.time()
            for rec in (data.values() if isinstance(data, dict) else []):
                if not isinstance(rec, dict) or rec.get("status") != "failed":
                    continue
                if now - float(rec.get("ended") or rec.get("at") or 0) > 3600:
                    continue
                side_failed_recent = True
                break
        except Exception:
            side_failed_recent = False
        human_age = (now - float(last.get("ts") or 0)) if last.get("ts") else 0.0
        if not side_failed_recent and human_age < STALL:
            return ""                                  # 管理员刚发言 (<STALL): 等 OpenAB 先正常调度
    bot_uid_set = set(captains.bot_ids().values())
    last_human = next((m for m in reversed(msgs) if not m.get("bot_id") and m.get("user") not in bot_uid_set), {})
    human_ts = float(last_human.get("ts") or 0) if last_human else 0.0
    if human_ts > float(st.get("last_human_seen") or 0) and human_ts > float(st.get("wake_at") or 0):
        st["last_human_seen"] = human_ts
        st["wakes"] = 0
        st["total_wakes"] = 0
        st["auto_paused"] = False
        st["auto_pause_reason"] = ""
    root_ts = float(ts.split(".", 1)[0]) if ts and ts.split(".", 1)[0].isdigit() else 0.0
    anchor_human = max(human_ts, root_ts)
    prior_wakes = max(int(st.get("total_wakes") or 0), int(st.get("wakes") or 0))
    if anchor_human and (time.time() - anchor_human) > NO_HUMAN_PAUSE_SEC and prior_wakes >= 1:
        st["auto_paused"] = True
        st["auto_pause_reason"] = "no_human_12h"
        ac.log(f"progress wake {ts}: auto-paused (no human msg for >{NO_HUMAN_PAUSE_SEC}s)")
        return ""
    if _plan_waiting_reason(plan, cur) or (last.get("user") == uid and WAIT_RE.search(str(last.get("text") or "")[-400:])):
        st["waiting_human"] = True               # captain is waiting on 管理员: do not poke it
        return ""
    st["waiting_human"] = False
    text = (f"<@{uid}> ⏰ 进度条检测到本线程队长已停 {idle_min} 分钟，任务未完成（当前步骤：{cur}）。"
            f"请按 workspace/PROGRESS_{ts}.json 继续执行当前步骤，边做边更新文件。本轮回复不会发到 Slack，不要提这条唤醒。")
    r = api(token, "chat.postMessage", {"channel": st["channel"], "thread_ts": ts, "text": text})
    if not r.get("ok"):
        ac.log(f"progress wake {ts} failed: {r.get('error')}")
        return ""
    ac.log(f"progress wake {ts}: captain {cap} idle {idle_min} min (via {sender['name']})")
    return r.get("ts") or "x"


def buried(st: dict, now: float, api=ac.slack_api) -> str:
    """Why the bar should be re-posted at the bottom of the thread, or "".
    The bar is edited in place. Only re-post when BUMP_AFTER messages have piled up under it.
    Never bump on human ask or ack — human progress queries get clean textual reports,
    not a raw progress bar dump right below the question."""
    flag = STATE / f"bump_{st.get('thread_ts')}"
    if flag.exists():
        try:
            flag.unlink()
        except OSError:
            pass
    if now - float(st.get("scan_at") or 0) < BUMP_CHECK:
        return ""
    st["scan_at"] = now
    if not st.get("bot"):
        return ""
    token = captains._token(next(b["token"] for b in captains.bots() if b["name"] == st["bot"]))
    r = api(token, "conversations.replies", {"channel": st["channel"], "ts": st["thread_ts"],
                                              "oldest": st["msg_ts"], "inclusive": "false", "limit": 200}, get=True)
    if not r.get("ok"):
        return ""
    below = [m for m in r.get("messages") or [] if float(m.get("ts") or 0) > float(st["msg_ts"])]
    return "deep" if len(below) >= BUMP_AFTER else ""


def _bot_token(name: str) -> str:
    b = next((b for b in captains.bots() if b["name"] == name), None)
    return captains._token(b["token"]) if b else ""


def _periodic_progress_text(plan: dict, results: list[tuple[dict, bool, str]], current: str,
                            live, activity: float, now: float,
                            previous_snapshot: str = "") -> tuple[str, str]:
    """Build the skill's user-visible progress block from verified plan facts only."""
    steps = [s for s in plan.get("steps") or [] if isinstance(s, dict) and s.get("name")]
    verified = [s["name"] for s, ok, _ in results if ok]
    pending = [(s["name"], s.get("status", "todo"), why)
               for s, ok, why in results if not ok]
    doing = next((s["name"] for s in steps if str(s.get("status", "")).lower() == "doing"), "")
    if doing:
        pos = next((i for i, s in enumerate(steps, 1) if s["name"] == doing), 0)
        run_state = "队长回合活跃" if live else "队长回合未运行"
        stage = f"辩论已结束，进入实施：子任务 {pos}/{len(steps)}，{doing}；{run_state}"
        working = (f"{doing}；当前动态：{current}" if current else
                   f"{doing}；{run_state}，尚无本步骤执行动态")
    elif pending:
        nxt = pending[0][0]
        pos = next((i for i, s in enumerate(steps, 1) if s["name"] == nxt), 0)
        stage = f"停留：待处理子任务 {pos}/{len(steps)}，{nxt}"
        working = "没有人在做" if live is False else f"当前步骤：{nxt}"
    else:
        stage, working = "停留：所有步骤均已核验", "没有人在做"
    done_text = "、".join(verified) if verified else "无已核验完成项"
    pending_text = "；".join(f"{name}（{why or status}）" for name, status, why in pending) or "无"
    blocker = str(plan.get("current_blocker") or "").strip()
    unverified = [f"{s['name']}（{why}）" for s, ok, why in results if _claimed(s) and not ok]
    problem = blocker or ("；".join(unverified) if unverified else "无已记录阻塞")
    snapshot_obj = {
        "steps": [(s.get("name"), s.get("status"), ok, why) for s, ok, why in results],
    }
    snapshot = hashlib.sha256(json.dumps(snapshot_obj, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    last_activity = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(activity)) if activity else "未知"
    deadline = plan.get("deadline_at")
    deadline_text = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(deadline))) if deadline else "未设置"
    if previous_snapshot == "__INCOMPARABLE__":
        delta = f"已建立本版对比基准；不把旧版快照差异算作进展；最近记录活动 {last_activity}"
    elif previous_snapshot and snapshot != previous_snapshot:
        delta = f"步骤状态或验收证据状态有可核对变化；最近记录活动 {last_activity}"
    elif not previous_snapshot:
        delta = f"首次进度记录；最近记录活动 {last_activity}；原截止时间 {deadline_text}"
    else:
        delta = f"无新增实质进展；最近记录活动 {last_activity}；原截止时间 {deadline_text}"
    text = ("进度：\n\n"
            f":round_pushpin: *阶段：* {stage}\n\n"
            f":white_check_mark: *已完成：* {done_text}\n\n"
            f":hourglass_flowing_sand: *未完成：* {pending_text}\n\n"
            f":hammer_and_wrench: *正在做：* {working}\n\n"
            f":warning: *问题：* {problem}\n\n"
            f":sparkles: *比上一拍新增：* {delta}")
    return text, snapshot


def periodic_progress(ts: str, plan: dict, st: dict, channel: str, bot_name: str,
                      results: list[tuple[dict, bool, str]], current: str, live,
                      activity: float, now: float, api=ac.slack_api) -> str:
    """A/B dual-slot progress (captain-progress skill): at most TWO Slack messages, edited in place.

    Never flood the thread with a new「进度：」post every few minutes. After slots exist,
    only chat.update. While waiting on the human with no snapshot change, stay silent.
    """
    if plan.get("auto") or plan.get("blocked_reported") or st.get("closed") or st.get("auto_paused") or st.get("waiting_human") or _plan_waiting_reason(plan):
        return "skip"
    if not any(not ok for _, ok, _ in results):
        return "skip"
    last_report = st.get("last_progress_report") or {}
    previous = str(last_report.get("snapshot") or "")
    if previous and last_report.get("snapshot_version") != 2:
        previous = "__INCOMPARABLE__"
    text, snapshot = _periodic_progress_text(plan, results, current, live, activity, now, previous)
    if st.get("pending_progress_report"):
        return "pending-error"
    last_sent = float(st.get("progress_report_at") or st.get("started") or now)
    if now - last_sent < REPORT_EVERY:
        return "not-due"
    # Waiting for human + no material change → do not spam「无新增实质进展」
    waiting = bool(st.get("waiting_human") or plan.get("waiting_human"))
    if not waiting:
        doing = next((s for s in (plan.get("steps") or []) if isinstance(s, dict)
                      and str(s.get("status", "")).lower() == "doing"), None)
        name = str((doing or {}).get("name") or "")
        if WAIT_RE.search(name) or WAIT_RE.search(text):
            waiting = True
            st["waiting_human"] = True
    if waiting and previous and snapshot == previous:
        st["progress_report_at"] = now  # advance clock so we don't busy-loop
        save(STATE / f"{ts}.json", st)
        return "silent-wait"
    if not bot_name or not channel:
        return "no-captain"
    token = _bot_token(bot_name)
    if not token:
        return "no-token"

    ab = st.setdefault("ab", {})
    attempt = {"text": text, "snapshot": snapshot, "attempted_at": now, "thread_ts": ts}
    st["pending_progress_report"] = attempt
    save(STATE / f"{ts}.json", st)

    def _update(msg_ts: str, body: str) -> dict:
        return api(token, "chat.update", {"channel": channel, "ts": msg_ts, "text": body})

    def _post(body: str) -> dict:
        return api(token, "chat.postMessage", {"channel": channel, "thread_ts": ts, "text": body})

    a_ts = str(ab.get("a_ts") or "")
    b_ts = str(ab.get("b_ts") or "")
    prev_b = str(ab.get("b_text") or last_report.get("text") or "")

    # Bootstrap / rotate per ab-slots.md — never create a 3rd progress message.
    if not b_ts:
        r = _post("【B·本拍】\n" + text)
        if not r.get("ok") or not r.get("ts"):
            error = str(r.get("error") or "Slack returned no message timestamp")
            attempt["error"] = error
            st["pending_progress_report"] = attempt
            save(STATE / f"{ts}.json", st)
            ac.log(f"progress report {ts} failed: {error}")
            return "send-error"
        ab.update(b_ts=r["ts"], b_text=text)
    elif not a_ts:
        # Promote current B → A (in place), create B once.
        a_body = "【A·上一拍】\n" + (prev_b or text)
        ur = _update(b_ts, a_body)
        if not ur.get("ok"):
            attempt["error"] = str(ur.get("error") or "chat.update A failed")
            st["pending_progress_report"] = attempt
            save(STATE / f"{ts}.json", st)
            return "send-error"
        ab.update(a_ts=b_ts, a_text=prev_b or text)
        r = _post("【B·本拍】\n" + text)
        if not r.get("ok") or not r.get("ts"):
            error = str(r.get("error") or "Slack returned no message timestamp")
            attempt["error"] = error
            st["pending_progress_report"] = attempt
            save(STATE / f"{ts}.json", st)
            ac.log(f"progress report {ts} failed: {error}")
            return "send-error"
        ab.update(b_ts=r["ts"], b_text=text)
    else:
        # Steady state: only chat.update on the two slots.
        if prev_b:
            ur_a = _update(a_ts, "【A·上一拍】\n" + prev_b)
            if not ur_a.get("ok"):
                attempt["error"] = str(ur_a.get("error") or "chat.update A failed")
                st["pending_progress_report"] = attempt
                save(STATE / f"{ts}.json", st)
                return "send-error"
            ab["a_text"] = prev_b
        ur_b = _update(b_ts, "【B·本拍】\n" + text)
        if not ur_b.get("ok"):
            attempt["error"] = str(ur_b.get("error") or "chat.update B failed")
            st["pending_progress_report"] = attempt
            save(STATE / f"{ts}.json", st)
            return "send-error"
        ab["b_text"] = text

    st["ab"] = ab
    st["last_progress_report"] = {"ts": ab.get("b_ts"), "at": now, "snapshot": snapshot,
                                   "snapshot_version": 2, "text": text,
                                   "a_ts": ab.get("a_ts"), "b_ts": ab.get("b_ts")}
    st["progress_report_at"] = now
    st.pop("pending_progress_report", None)
    save(STATE / f"{ts}.json", st)
    ac.log(f"progress report {ts} ab-updated a={ab.get('a_ts')} b={ab.get('b_ts')}")
    return "reported"


@contextlib.contextmanager
def _step_lock(ts: str):
    """Serialize per-thread progress updates across daemon and --once callers."""
    try:
        STATE.mkdir(parents=True, exist_ok=True)
        fh = open(STATE / f".lock_{ts}", "a+", encoding="utf-8")
    except OSError:
        yield
        return
    try:
        fcntl.flock(fh, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fh, fcntl.LOCK_UN)
        except OSError:
            pass
        fh.close()


def _reset_state_on_handover(ts: str, st: dict, new_bot: str, now: float,
                             plan: dict | None = None, plan_path: Path | None = None) -> tuple[dict, str]:
    """Clear previous captain's stale AB/progress/activity state on captain change."""
    for k in ("ab", "msg_ts_a", "msg_ts_b", "text_a", "text_b", "last_rotate_at",
              "last_progress_report", "pending_progress_report", "escalate_to_deputy",
              "waiting_human", "bumped"):
        st.pop(k, None)
    st.update(done_at={}, counts={}, wakes=0, wake_at=0, closed=False, closed_bumps=0, started=now)
    for stale in (STATE / f"escalate_{ts}.json", STATE / f"handover_{ts}.json"):
        try:
            if stale.exists():
                stale.unlink()
        except OSError:
            pass
    # Archive/clear old captain's activity events before handover timestamp
    act_path = STATE / f"activity_{ts}.json"
    if act_path.exists():
        try:
            act = load(act_path)
            events = [e for e in (act.get("events") or [])
                      if isinstance(e, dict) and float(e.get("at") or 0) >= now - 1]
            cur = act.get("current") if isinstance(act.get("current"), dict) else {}
            if float(cur.get("at") or 0) < now - 1:
                cur = {}
            save(act_path, {"at": now, "events": events, "current": cur})
        except (OSError, ValueError, TypeError):
            pass
    if isinstance(plan, dict) and plan_path is not None:
        title = str(plan.get("title") or "").strip()
        if plan.get("auto") or title in ("待补发答复", "本轮已结束", ""):
            plan.update({
                "title": "新队长接任执行中",
                "started_at": now,
                "turn": str(now),
                "auto": True,
                "closed": False,
                "steps": [{"name": f"新队长（{new_bot}）接管续跑", "status": "doing", "stub": True}],
            })
            try:
                save(plan_path, plan)
                os.utime(plan_path, (now, now))
            except OSError:
                pass
            st["turn"] = str(now)
            st["task_title"] = plan["title"]
    if isinstance(plan, dict) and plan.get("steps"):
        name, signed = thread_title(ts, st)
        _, key, _, _ = render(plan, since=now, cache={}, activity=now, live=True,
                              now=now, name=name, signed=signed)
        return plan or {}, key
    return plan or {}, "🇨🇳 任务进度"


def handover(ts: str, st: dict, now: float, api=ac.slack_api) -> bool:
    """Thread captain changed -> reset stale old-captain state and move bar to new captain."""
    if _is_backchannel_channel(str(st.get("channel") or "")):
        return False
    if not st.get("msg_ts"):
        return False
    old_bot = str(st.get("bot") or "")
    ho_flag = STATE / f"handover_{ts}.json"
    new, token = captain_token(ts)
    if not token or not new or new == old_bot:
        if ho_flag.exists():
            try:
                ho_flag.unlink()
            except OSError:
                pass
        return False
    plan_path = WS / f"PROGRESS_{ts}.json"
    plan = load(plan_path) if plan_path.exists() else None
    if st.get("closed") and not ho_flag.exists():
        if not (isinstance(plan, dict) and (plan.get("auto") or plan.get("title") in ("待补发答复", "本轮已结束"))):
            return False
    old_msg_ts = st["msg_ts"]
    _, key = _reset_state_on_handover(ts, st, new, now, plan=plan, plan_path=plan_path if plan_path.exists() else None)
    if ho_flag.exists():
        try:
            ho_flag.unlink()
        except OSError:
            pass
    text = f"{key}\n_💓 心跳 {time.strftime('%H:%M:%S')}（每 {REFRESH} 秒刷新）_"
    r = api(token, "chat.postMessage", {"channel": st["channel"], "thread_ts": ts, "text": text})
    if not r.get("ok"):
        ac.log(f"progress handover {ts} post failed ({r.get('error')}); still sync bot {old_bot}->{new}")
        st.update(bot=new, key=key, at=now, closed_bumps=0)
        return True
    old_tok = _bot_token(old_bot) if old_bot else ""
    if old_tok:
        api(old_tok, "chat.delete", {"channel": st["channel"], "ts": old_msg_ts})
    ac.log(f"progress handover {ts}: {old_bot} -> {new} ({old_msg_ts} -> {r.get('ts')})")
    st.update(bot=new, msg_ts=r.get("ts"), key=key, at=now, closed_bumps=0)
    return True


def step(path: Path, now: float, api=ac.slack_api) -> str:
    m = NAME_RE.match(path.name)
    if not m:
        return "skip"
    ts = m.group(1)
    with _step_lock(ts):
        return _step_locked(path, ts, now, api)


def _write_escalate(ts: str, st: dict, idle_min: int, reason: str) -> None:
    st["escalate_to_deputy"] = True
    try:
        esc = STATE / f"escalate_{ts}.json"
        if not esc.exists():
            esc.write_text(json.dumps({
                "thread_ts": ts,
                "at": time.time(),
                "wakes": int(st.get("wakes") or 0),
                "idle_min": idle_min,
                "reason": reason,
            }, ensure_ascii=False), encoding="utf-8")
            ac.log(f"progress escalate_to_deputy {ts} reason={reason} wakes={st.get('wakes')}")
    except OSError as exc:
        ac.log(f"progress escalate write failed: {exc!r}")


def _check_2h_milestone(ts: str, st: dict, plan: dict, cap_bot: str, pct: int,
                        live, activity: float, now: float, api) -> None:
    """RED_LAW 2h cap audit: never kill active workers, but ALWAYS check & notify at 2h (or escalate if stalled)."""
    if pct >= 100 or plan.get("auto") or st.get("waiting_human") or plan.get("waiting_human"):
        return
    started = float(st.get("started") or 0)
    if st.get("auto_paused") or st.get("waiting_human") or _plan_waiting_reason(plan):
        return
    if not started or (now - started) < MILESTONE_2H_SEC:
        return
    last_2h = float(st.get("milestone_2h_at") or 0)
    if now - last_2h < MILESTONE_2H_SEC:
        return
    st["milestone_2h_at"] = now
    if live is False and (not activity or now - activity >= STALL):
        _write_escalate(ts, st, int((now - (activity or started)) // 60), "2h_cap_stalled")
        return
    # Captain is live — trigger peer check-in prompt in BC (or thread) per RED_LAW section 2 rule 2-3
    sender = pick_wake_sender(cap_bot)
    uid = captains.bot_ids().get(cap_bot) or ""
    if not (sender and uid):
        return
    tok = captains._token(sender["token"])
    target_ch, target_ts = st["channel"], ts
    try:
        import backchannel as _bc
        entry = _bc.lookup_main_field(ts) or _bc.lookup(ts) or {}
        if entry.get("thread_ts"):
            target_ch = str((_bc.load() or {}).get("channel_id") or "") or target_ch
            target_ts = str(entry.get("thread_ts"))
    except Exception:
        pass
    msg = (
        f"<@{uid}> ⏱️ 【2小时节点例行核查（RED_LAW）】本任务已持续超过 {int((now - started) // 3600)} 小时且尚未结案。"
        "请队长立即逐一检查各协同 bot 是否在真实推进还是空转（仍在真干活的绝不强杀，空转/死机立即接管或替换），"
        "并立即在人类主线程向管理员发送一条正式工作汇报（不是进度条：需写明结论、签字/卡点、产物路径、已用时长及有无成员空转）。"
    )
    api(tok, "chat.postMessage", {"channel": target_ch, "thread_ts": target_ts, "text": msg, "unfurl_links": False})
    ac.log(f"progress 2h milestone check-in sent {ts} cap={cap_bot} target={target_ch}:{target_ts}")


def _step_locked(path: Path, ts: str, now: float, api=ac.slack_api) -> str:
    plan = load(path)
    channel = str(plan.get("channel") or "")
    st_path = STATE / f"{ts}.json"
    st = load(st_path)
    if not channel or not plan.get("steps"):
        return "skip"
    if _is_backchannel_channel(channel):
        ac.log(f"progress skip BC channel {channel} ts={ts}")
        return "skip-bc"
    moved = handover(ts, st, now, api)
    if moved:
        save(st_path, st)
        return "handover"
    task_turn = str(plan.get("turn") or plan.get("started_at") or "")
    task_title = str(plan.get("title") or "")
    old_title = str(st.get("task_title") or "")
    if not old_title and st.get("key"):
        m_title = re.search(r"任务进度（([^）]+)）", str(st.get("key") or ""))
        if m_title:
            old_title = m_title.group(1).strip()
    changed_task = bool((task_turn and st.get("turn") and task_turn != str(st.get("turn")))
                        or (task_title and old_title and task_title != old_title)
                        or (_num_ts(plan.get("started_at")) > max(_num_ts(st.get("started")), _num_ts(st.get("wake_at")))))
    if changed_task:
        st.update(turn=task_turn, task_title=task_title,
                  started=plan_start_time(plan, path, now),
                  done_at={}, counts={}, closed=False, closed_bumps=0, wakes=0, wake_at=0,
                  total_wakes=0, auto_paused=False, auto_pause_reason="", waiting_human=False)
    elif task_turn:
        st["turn"] = task_turn
    if task_title:
        st["task_title"] = task_title
    all_done = all(_claimed(x) for x in plan.get("steps") or [] if isinstance(x, dict))
    if st.get("closed") and (not all_done or path.stat().st_mtime > float(st.get("at") or 0)):
        st["closed"] = False                       # plan updated or has incomplete steps -> reopen
        st["closed_bumps"] = 0
    cap_bot = st.get("bot") or captain_token(ts)[0]
    live, marker = captain_live(ts, cap_bot) if cap_bot else (False, 0.0)
    should_reopen_closed = False
    if st.get("closed") and live and all_done and path.stat().st_mtime <= marker:
        try:
            uid = captains.bot_ids().get(cap_bot) or ""
            bf = BUSY / f"{uid}_{ts}.json"
            bdata = load(bf) if (uid and bf.exists()) else {}
            btext = str(bdata.get("text") or "")
            is_prog_q = bool(re.search(r"进度|汇报|进展|完成情况|status|progress", btext, re.I)) and not re.search(r"团队\s*(?:一起|共同)|开启辩论|开始辩论|联合", btext)
            if not bdata.get("wake") and btext and not is_prog_q:
                import debate_mode as _dm
                if _dm.authorizes(btext):
                    should_reopen_closed = True
        except Exception:
            should_reopen_closed = False
    if should_reopen_closed:
        # Captain is actively running a brand-new authorized task while plan is still in old finished state -> auto-reset
        now_q = time.time()
        plan["title"] = "本问执行中"
        plan["auto"] = True
        plan["started_at"] = now_q
        plan["turn"] = str(now_q)
        plan["steps"] = [{"name": "执行本问（子任务规划中）", "status": "doing", "stub": True}]
        path.write_text(json.dumps(plan, ensure_ascii=False, indent=1), encoding="utf-8")
        st["closed"] = False
        st["closed_bumps"] = 0
        st["done_at"] = {}
        st["counts"] = {}
        st["started"] = now_q
        st["turn"] = str(now_q)
        st["task_title"] = "本问执行中"
    if st.get("closed"):
        # finished bar: no edits, but keep it visible at the bottom while the thread goes on
        st.setdefault("thread_ts", ts)
        if st.get("msg_ts") and st.get("bot"):   # ...except the「📌 name｜status」line after a rename
            name, signed = thread_title(ts, st, api)
            body = "\n".join(l for l in str(st.get("key") or "").split("\n") if not l.startswith("📌"))
            want = f"📌 {name}｜{'✅ 已签字' if signed else '✅ 完成'}\n{body}" if name else body
            if body and want != st.get("key"):
                r = api(_bot_token(st["bot"]), "chat.update", {"channel": st["channel"], "ts": st["msg_ts"],
                                                               "text": f"{want}\n_💓 心跳 {time.strftime('%H:%M:%S')}_"})
                if r.get("ok"):
                    st["key"] = want
        # 已完成的一问留在原处。不要把上一问的打勾清单挪到后面的新消息下面。
        save(st_path, st)
        return "skip"
    if task_turn and task_turn != str(st.get("turn")):
        # 模板 bot（Gemini/Grok）每条新指令一轮：清掉上一轮的完成时间和动态，免得显示上一轮的时间
        st.update(turn=task_turn, started=plan_start_time(plan, path, now), done_at={}, counts={})
    if not st.get("started"):
        st["started"] = plan_start_time(plan, path, now)
    cache = st.setdefault("cmd_cache", {})
    rev = str(path.stat().st_mtime)
    if cache.get("_rev") != rev:
        cache.clear()
        cache["_rev"] = rev
    activity = float(load(STATE / f"activity_{ts}.json").get("at") or 0)
    live = None
    sub: dict = {}
    absent = ""
    cap_bot = st.get("bot") or captain_token(ts)[0]
    if cap_bot:
        live, marker = captain_live(ts, cap_bot)
        sub, files = sub_progress(plan, st, now)
        # Agent liveness and plan-file writes are not substantive work. Use only
        # recorded tool activity and watched artifact writes for progress/stall timing.
        activity = max(activity, files)
        absent = "" if live else captain_absent(ts, cap_bot)
        settle_auto(path, plan, live, activity, now)
    st.setdefault("channel", channel)
    name, signed = thread_title(ts, st, api)
    act = load(STATE / f"activity_{ts}.json")
    events = act.get("events") or []
    cur_act = act.get("current") if isinstance(act.get("current"), dict) else {}
    current = str(cur_act.get("text") or "") if now - float(cur_act.get("at") or 0) < 900 else ""
    events = [e for e in events if isinstance(e, dict) and float(e.get("at") or 0) >= float(st["started"]) - 1]
    done_at = st.setdefault("done_at", {})
    results = evaluate(plan, st["started"], cache)
    for _s, _ok, _ in results:
        if _ok and _s["name"] not in done_at:
            done_at[_s["name"]] = now
    text, key, pct, verified = render(plan, since=st["started"], cache=cache, activity=activity,
                                      live=live, now=now, sub=sub, absent=absent, name=name, signed=signed,
                                      events=events, done_at=done_at, current=current)
    wait_why = _plan_waiting_reason(plan)
    if wait_why:
        st["waiting_human"] = True
        if wait_why.startswith("meta_title:") or "本轮已结束" in str(plan.get("title") or ""):
            st["auto_paused"] = True
            st["auto_pause_reason"] = wait_why
    # stalled: no captain turn, step not done, quiet for STALL -> wake the captain (strictly bounded)
    if (
        not wait_why
        and not st.get("auto_paused")
        and live is False
        and absent != "掉线"
        and pct < 100
        and not plan.get("auto")
        and activity
        and now - activity >= STALL
    ):
        wake_guard_sec = float(os.environ.get("PROGRESS_WAKE_ACTIVITY_GUARD_SEC", "1800"))
        # Do NOT reset wakes if activity only moved inside the silent wake turn window itself!
        if (
            float(st.get("wake_at") or 0)
            and activity > float(st.get("wake_at") or 0) + wake_guard_sec
            and int(st.get("total_wakes") or 0) < MAX_TOTAL_WAKES
        ):
            st["wakes"] = 0
        if (
            int(st.get("wakes") or 0) < MAX_WAKES
            and int(st.get("total_wakes") or 0) < MAX_TOTAL_WAKES
            and now - float(st.get("wake_at") or 0) >= WAKE_COOLDOWN
        ):
            cur = next((s["name"] for s in plan.get("steps", []) if str(s.get("status", "")).strip().lower() == "doing"), "")
            if not cur:
                m = re.search(r"🔄 \*([^*]+)\*", key)
                cur = m.group(1) if m else ""
            if st.get("msg_ts") and wake_captain(ts, st, cur, int((now - activity) // 60), api, plan=plan):
                st["wake_at"] = now
                st["wakes"] = int(st.get("wakes") or 0) + 1
                st["total_wakes"] = int(st.get("total_wakes") or 0) + 1
                if int(st.get("total_wakes") or 0) >= MAX_TOTAL_WAKES:
                    st["auto_paused"] = True
                    st["auto_pause_reason"] = "max_total_wakes"
                if int(st.get("wakes") or 0) >= MAX_WAKES:
                    # Closed loop: progress bar alone cannot finish — hand to deputy succession.
                    _write_escalate(ts, st, int((now - activity) // 60), "progress_wakes_exhausted")
        elif int(st.get("wakes") or 0) >= MAX_WAKES or int(st.get("total_wakes") or 0) >= MAX_TOTAL_WAKES:
            st["auto_paused"] = True
            _write_escalate(ts, st, int((now - activity) // 60), "progress_wakes_exhausted")
    elif live is False and absent == "掉线" and pct < 100 and not plan.get("auto") and activity and now - activity >= STALL:
        _write_escalate(ts, st, int((now - activity) // 60), "captain_offline")
    _check_2h_milestone(ts, st, plan, cap_bot, pct, live, activity, now, api)
    report_result = periodic_progress(ts, plan, st, channel, cap_bot, results, current,
                                      live, activity, now, api)
    if report_result not in ("not-due", "skip"):
        ac.log(f"progress report {ts}: {report_result}")
    st["verified"] = verified
    save(st_path, st)
    if st.get("msg_ts"):
        st.setdefault("thread_ts", ts)
        why = buried(st, now, api)
        save(st_path, st)
        if why:
            token = captains._token(next(b["token"] for b in captains.bots() if b["name"] == st["bot"]))
            r = api(token, "chat.postMessage", {"channel": st["channel"], "thread_ts": ts, "text": text})
            if not r.get("ok"):
                ac.log(f"progress bump {ts} failed: {r.get('error')}")
                return "error"
            old = st["msg_ts"]
            api(token, "chat.delete", {"channel": st["channel"], "ts": old})  # own bot message; one bar per thread
            st.update(msg_ts=r.get("ts"), key=key, at=now, closed=pct >= 100, bumped=why)
            save(st_path, st)
            ac.log(f"progress bump {ts} ({why}): {old} -> {st['msg_ts']}")
            return "bumped-" + why
        stale = now - float(st.get("at") or 0) >= REFRESH
        if key == st.get("key") and not stale:
            return "same"
        if pct < 100 and key != st.get("key") and now - float(st.get("at") or 0) < THROTTLE:
            return "throttled"
        token = captains._token(next(b["token"] for b in captains.bots() if b["name"] == st["bot"]))
        r = api(token, "chat.update", {"channel": st["channel"], "ts": st["msg_ts"], "text": text})
        if not r.get("ok"):
            ac.log(f"progress update {ts} failed: {r.get('error')}")
            return "error"
        st.update(key=key, at=now, closed=pct >= 100)
        save(st_path, st)
        return "updated"
    bot, token = captain_token(ts)
    if not token:
        return "no-captain"
    if _is_backchannel_channel(channel):
        ac.log(f"progress skip BC channel {channel} ts={ts}")
        return "skip-bc"
    r = api(token, "chat.postMessage", {"channel": channel, "thread_ts": ts, "text": text})
    if not r.get("ok"):
        ac.log(f"progress post {ts} failed: {r.get('error')}")
        return "error"
    st.update(bot=bot, channel=channel, thread_ts=ts, msg_ts=r.get("ts"), key=key, at=now, closed=pct >= 100)
    save(st_path, st)
    return "posted"


def preempt_wake(marker: Path, mk: dict, msg: dict) -> None:
    """The running turn is a progress wake (reply off Slack) and a human just @-mentioned the bot:
    drop the .preempt flag; acp_common.Turn sees it within one tick, kills the CLI call and ends the
    turn, so OpenAB dispatches the queued human message right away instead of after the wake."""
    flag = marker.with_suffix(".preempt")
    if flag.exists():
        return
    try:
        flag.write_text(json.dumps({"by": msg.get("user"), "msg": msg.get("ts"), "at": time.time()}), encoding="utf-8")
        ac.log(f"progress: human {msg.get('user')} mentioned during wake turn {marker.stem}; preempting the wake")
    except OSError as exc:
        ac.log(f"progress: preempt failed: {exc!r}")


_ACK_SCAN: dict = {}
_SIDE_WORKERS: dict = {}
ACK_EVERY = int(os.environ.get("PROGRESS_ACK_EVERY", "15"))


def ack_queued(now: float, api=ac.slack_api, launch_workers: bool = True) -> int:
    """A human @s a bot that is busy in that thread: OpenAB queues the message until the running turn
    ends, so the adapter's own ack would come late. Ack it here within ~ACK_EVERY s (same text and
    dedupe as acp_common.ack_human; near-identical to the running instruction -> '已在处理上一条相同指令')."""
    ids = captains.bot_ids()
    by_uid = {uid: name for name, uid in ids.items()}
    sent = 0
    for f in BUSY.glob("*_*.json"):
        uid, _, ts = f.stem.partition("_")
        try:
            mk = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if uid not in by_uid or not mk.get("msg") or not _pid_alive(mk.get("pid")):
            continue
        if now - _ACK_SCAN.get(f.name, 0) < ACK_EVERY:
            continue
        _ACK_SCAN[f.name] = now
        st = load(STATE / f"{ts}.json")
        channel = mk.get("channel") or st.get("channel") or load(WS / f"PROGRESS_{ts}.json").get("channel")
        # Older live Turns lack channel metadata; consult the shared project plan read-only.
        if not channel and os.environ.get("PROGRESS_CHANNEL_ROOT"):
            channel = load(Path(os.environ["PROGRESS_CHANNEL_ROOT"]) / "workspace" / f"PROGRESS_{ts}.json").get("channel")
        token = _bot_token(by_uid[uid])
        if not (channel and token):
            continue
        r = api(token, "conversations.replies", {"channel": channel, "ts": ts, "oldest": mk["msg"],
                                                  "inclusive": "false", "limit": 100}, get=True)
        for m in (r.get("messages") or []) if r.get("ok") else []:
            text = m.get("text") or ""
            if float(m.get("ts") or 0) <= float(mk["msg"]) or f"<@{uid}>" not in text:
                continue
            if m.get("bot_id") or m.get("user") in by_uid:
                continue
            ctx = {"sender_id": m.get("user"), "channel_id": channel, "thread_id": ts, "message_id": m["ts"],
                   "receiver_id": uid, "is_bot": False}
            if not ac.addressed_to(ctx, text):
                continue  # only mentioned in passing: no ack, no side lane
            if mk.get("wake"):
                preempt_wake(f, mk, m)  # a human outranks an internal wake turn: stop it so openab runs this
            # 管理员 2026-11-20：团队/辩论不问合并；僵死 busy（pid 死）也不合并。
            busy_text = mk.get("text") or ""
            pid = int(mk.get("pid") or 0)
            busy_alive = pid > 0 and Path(f"/proc/{pid}").exists() and not mk.get("ended")
            team_ask = bool(re.search(
                r"团队|辩论|分工|联合|协作|审判|拓宽思路|帮我寻找|一起解决|你们团队",
                text or "",
            ))
            dup = bool(busy_alive and not team_ask and ac.similar(busy_text, text))
            offered = False
            if not dup and not mk.get("wake") and (launch_workers or mk.get("channel")):
                try:
                    offered = ac.offer_side(ctx, text)
                except Exception as exc:
                    ac.log(f"offer_side: {exc!r}")
            if ac.ack_human(token, ctx, text, dup=dup, api=api, wait=True, queued=offered,
                            captain=captain_token(ts)[0] == by_uid[uid]):
                sent += 1
                if st.get("closed"):
                    st["closed"] = False
                    st["closed_bumps"] = 0
                    plan_path = WS / f"PROGRESS_{ts}.json"
                    if plan_path.exists():
                        try:
                            pdata = json.loads(plan_path.read_text(encoding="utf-8"))
                            psteps = pdata.get("steps") or []
                            if all(_claimed(s) for s in psteps if isinstance(s, dict)):
                                now_q = time.time()
                                q = " ".join((text or "").split())[:24]
                                pdata["title"] = "本问执行中"
                                pdata["auto"] = True
                                pdata["started_at"] = now_q
                                pdata["turn"] = str(now_q)
                                pdata["steps"] = [{"name": f"执行本问：{q}" if q else "执行本问（子任务规划中）", "status": "doing", "stub": True}]
                                st["done_at"] = {}
                                st["counts"] = {}
                                st["started"] = now_q
                                st["turn"] = str(now_q)
                                st["task_title"] = "本问执行中"
                                plan_path.write_text(json.dumps(pdata, ensure_ascii=False, indent=1), encoding="utf-8")
                        except Exception:
                            pass
                    save(STATE / f"{ts}.json", st)
            if offered and launch_workers and not os.environ.get("PYTEST_CURRENT_TEST"):
                try:
                    active = _SIDE_WORKERS.get(uid)
                    if active and active.is_alive():
                        continue
                    item = ac.claim_side(uid, ts)
                    if item:
                        b_name = by_uid.get(uid, "")
                        binfo = next((b for b in captains.bots() if b["name"] == b_name), None)
                        tok_file = f"{binfo['token']}-bot.token" if binfo else f"{b_name}-bot.token"
                        t = threading.Thread(
                            target=ac.deliver_side,
                            args=(tok_file, token, item),
                            daemon=True,
                            name=f"side-{uid}-{item.get('msg')}",
                        )
                        _SIDE_WORKERS[uid] = t
                        t.start()
                except Exception as exc:
                    ac.log(f"side worker error: {exc!r}")
    return sent


def _plan_is_recent_or_active(path: Path, now: float) -> bool:
    """Keep monitoring PROGRESS plans modified within MAX_AGE OR with recent activity/open steps."""
    m = NAME_RE.match(path.name)
    if not m:
        return False
    ts = m.group(1)
    st = load(STATE / f"{ts}.json")
    plan = load(path)
    if st.get("auto_paused"):
        task_turn = str((plan or {}).get("turn") or (plan or {}).get("started_at") or "")
        task_title = str((plan or {}).get("title") or "")
        st_turn = str(st.get("turn") or "")
        st_title = str(st.get("task_title") or "")
        task_changed = bool(
            (task_turn and st_turn and task_turn != st_turn)
            or (task_title and st_title and task_title != st_title)
            or (
                isinstance(plan, dict)
                and _num_ts(plan.get("started_at")) > max(_num_ts(st.get("started")), _num_ts(st.get("wake_at")))
            )
        )
        if not task_changed:
            return False
    if _plan_waiting_reason(plan):
        return False
    try:
        if now - path.stat().st_mtime <= MAX_AGE or now - path.lstat().st_mtime <= MAX_AGE:
            return True
    except OSError:
        return False
    open_max = float(os.environ.get("PROGRESS_OPEN_MAX_AGE", "259200"))  # 72h for active/stalled plans
    if st.get("closed"):
        return False
    recent_at = 0.0
    # Exclude THREAD_*_MEMORY.md & state/{ts}.json mtime so wake-only writes don't keep dead threads alive.
    for p in (STATE / f"activity_{ts}.json", STATE / f"escalate_{ts}.json"):
        try:
            recent_at = max(recent_at, p.stat().st_mtime)
        except OSError:
            pass
    try:
        cap = captains.designated(ts) or captains.captain(ts)
        if isinstance(cap, dict):
            mts = float(cap.get("msg_ts") or 0)
            if mts:
                recent_at = max(recent_at, mts)
            cat = cap.get("at")
            if isinstance(cat, (int, float)):
                recent_at = max(recent_at, float(cat))
            elif isinstance(cat, str) and cat.strip():
                try:
                    recent_at = max(recent_at, time.mktime(time.strptime(cat.strip()[:19], "%Y-%m-%d %H:%M:%S")))
                except ValueError:
                    pass
    except Exception:
        pass
    if not recent_at or now - recent_at > open_max:
        return False
    steps = plan.get("steps") if isinstance(plan, dict) else None
    if not steps or plan.get("auto"):
        return False
    return any(str(s.get("status", "")).strip().lower() != "done" for s in steps if isinstance(s, dict))


def once(api=ac.slack_api) -> dict:
    out = {}
    now = time.time()
    try:
        ack_queued(now, api)
    except Exception as exc:  # noqa: BLE001
        ac.log(f"progress ack_queued: {exc!r}")
    for path in sorted(WS.glob("PROGRESS_*.json")):
        if not _plan_is_recent_or_active(path, now):
            continue
        try:
            out[path.name] = step(path, now, api)
        except Exception as exc:  # one bad plan must not stop the others
            ac.log(f"progress {path.name}: {exc!r}")
            out[path.name] = "error"
    return out


def main(argv: list[str]) -> int:
    if argv[:1] == ["--ingress-only"]:
        # Dedicated deployment-root watcher: no progress posts and no extra model worker.
        ac.log(f"side ingress started root={ROOT} busy={BUSY} slots={ac.SIDE_SLOTS}")
        while True:
            try:
                ack_queued(time.time(), launch_workers=False)
            except Exception as exc:
                ac.log(f"side ingress error: {exc!r}")
            time.sleep(POLL)
    if argv[:1] == ["render"]:
        print(render(load(Path(argv[1])), cache={})[0])
        return 0
    if argv[:1] == ["--once"]:
        print(json.dumps(once(), ensure_ascii=False))
        return 0
    while True:
        once()
        time.sleep(POLL)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
