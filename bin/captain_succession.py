#!/usr/bin/env python3
"""队长顺位继承监视器（防误判版）。

铁律：宁可晚交接，不可误杀「真在干活」的队长；但队长软罢工必须交给副队长续跑。

硬死提拔（hard_dead）须同时满足：
  1) captain_verdict.hard_dead
  2) 连续 CONFIRM_STRIKES 拍（默认 5≈5 分钟）
  3) 冷却期内未提拔过
  4) 下一位 unit+socket 双活

软停摆提拔（soft_stall → 副队长接任）——2026-11-22 闭环补洞：
  - 进度条已耗尽唤醒 / 心跳过期且 progress 无实质活动超过 SOFT_STALL_SEC
  - 或队长持续「换号重试」噪声而无主场推进
  - 连续 SOFT_CONFIRM_STRIKES 拍后，按 SUCCESSION_ORDER 提拔下一位（副队长）
  - 禁止：auth.test 绿就永远不交权（那会让额度空转卡死主场 3 小时）

SUSPECT（硬死未满拍）只记日志；SOFT_STALL 满拍则 inaugurate。
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(os.environ.get("OPENAB_HOME") or Path(__file__).resolve().parents[1])
sys.path.insert(0, str(ROOT / "bin"))

import backchannel as bc  # noqa: E402
import captains as cap  # noqa: E402

LOG = ROOT / "logs" / "captain_succession.log"
STATE = ROOT / "state" / "captain_succession.json"
DEAD_SEC = int(os.environ.get("CAPTAIN_DEAD_SEC", "180"))  # heartbeat advisory window
SOCKET_FAIL_SEC = int(os.environ.get("CAPTAIN_SOCKET_DEAD_SEC", "120"))
PROMOTE_COOLDOWN = int(os.environ.get("CAPTAIN_PROMOTE_COOLDOWN", "600"))  # 10 min
# 连续多少拍 hard_dead 才允许提拔（每拍≈1 分钟）——防误判核心
CONFIRM_STRIKES = int(os.environ.get("CAPTAIN_CONFIRM_STRIKES", "5"))
# 1=启用（默认）；0=紧急才关（单拍可提拔，危险）
SAFE_MODE = os.environ.get("CAPTAIN_SUCCESSION_SAFE", "1") != "0"
# Soft stall → deputy (vice-captain) takeover
SOFT_STALL_SEC = int(os.environ.get("CAPTAIN_SOFT_STALL_SEC", "1200"))  # 20 min — 防止等待慢成员时误杀真在干活的队长
SOFT_CONFIRM_STRIKES = int(os.environ.get("CAPTAIN_SOFT_CONFIRM_STRIKES", "3"))  # ~3 min confirm
PROGRESS_STATE = ROOT / "state" / "progress"

# bots.json unit field is authoritative; fallback map for old names
UNIT_FALLBACK = {
    "antigravity": "aigroupchat-agy",
    "cursor": "aigroupchat-cursor",
    "claude": "aigroupchat-claude",
    "chatgpt": "openab-chatgpt-codex-new",
    "chatgpt-codex-new": "openab-chatgpt-codex-new",
    "workbuddy": "openab-workbuddy",
    "geminiweb": "aigroupchat-geminiweb@gemini-web1",
    "chatgptweb": "aigroupchat-web@chatgpt-web1",
}

# NOTE: debate skill sets phase=finalized when 定稿清单 is posted.
# That is NOT mission-complete (sign / report / delivery may remain).
# Succession must keep watching until truly terminal phases.
DONE_PHASES = {
    "done", "closed", "cancelled", "complete", "aborted", "superseded", "archived",
    "已关闭", "已取消", "任务结束", "已替代",
}
CHECKLIST_PHASES = {
    "finalized", "定稿完成", "已定稿",
}


def log(msg: str) -> None:
    LOG.parent.mkdir(parents=True, exist_ok=True)
    line = time.strftime("%F %T ") + (msg or "")[:500] + "\n"
    with open(LOG, "a", encoding="utf-8") as fh:
        fh.write(line)
    # soft rotate
    try:
        if LOG.stat().st_size > 2_000_000:
            bak = LOG.with_suffix(".log.1")
            LOG.replace(bak)
    except OSError:
        pass


def sh(*args: str, timeout: int = 30) -> str:
    try:
        r = subprocess.run(args, capture_output=True, timeout=timeout)
        return (r.stdout or b"").decode("utf-8", "replace").strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""


def load_state() -> dict:
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"threads": {}}


def save_state(st: dict) -> None:
    STATE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, STATE)


def unit_for(bot: str) -> str:
    """Prefer a unit that is actually active; bots.json can lag renames."""
    bot = cap.ALIASES.get(bot, bot)
    cands = []
    for b in cap.bots():
        if b.get("name") == bot and b.get("unit"):
            cands.append(str(b["unit"]))
    fb = UNIT_FALLBACK.get(bot, "")
    if fb and fb not in cands:
        cands.append(fb)
    for u in cands:
        if u and sh("systemctl", "--user", "is-active", u) == "active":
            return u
    return cands[0] if cands else ""


def unit_active(bot: str) -> bool:
    bot = cap.ALIASES.get(bot, bot)
    cands = []
    for b in cap.bots():
        if b.get("name") == bot and b.get("unit"):
            cands.append(str(b["unit"]))
    fb = UNIT_FALLBACK.get(bot, "")
    if fb:
        cands.append(fb)
    for u in cands:
        if u and sh("systemctl", "--user", "is-active", u) == "active":
            return True
    return False


def socket_alive(bot: str) -> bool:
    """Recent journal: prefer grep hits only (never dump full DEBUG journal)."""
    u = unit_for(bot)
    if not u:
        return False
    # Only matched lines, last N — keeps log/CPU tiny
    out = sh(
        "journalctl", "--user", "-u", u, "--since", f"{SOCKET_FAIL_SEC + 60} seconds ago",
        "--no-pager", "-n", "80", "-g",
        "Slack Socket Mode connected|failed to get Socket Mode URL|Socket Mode connect timed out",
        timeout=45,
    )
    if not out:
        return unit_active(bot)
    lines = [ln for ln in out.splitlines() if ln.strip()][-40:]
    connected = [i for i, ln in enumerate(lines) if "Slack Socket Mode connected" in ln]
    fails = [i for i, ln in enumerate(lines) if "failed to get Socket Mode URL" in ln or "Socket Mode connect timed out" in ln]
    if len(fails) >= 3 and (not connected or fails[-1] > connected[-1]):
        return False
    return True


def heartbeat_fresh(ts: str, bot: str) -> bool:
    hb = cap.read_heartbeat(ts)
    if not hb:
        return False
    if cap.ALIASES.get(str(hb.get("bot") or ""), "") != cap.ALIASES.get(bot, bot):
        return False
    age = time.time() - float(hb.get("epoch") or 0)
    return age <= DEAD_SEC


def token_for_bot(bot: str) -> str:
    b = next((x for x in cap.bots() if x["name"] == bot), None)
    prefix = (b or {}).get("token") or bot
    try:
        return (ROOT / f"{prefix}-bot.token").read_text(encoding="utf-8").strip()
    except OSError:
        try:
            return bc.token_for(bot)
        except SystemExit:
            # bc.token_for calls sys.exit on miss; must not abort repairman/succession scans
            return ""
        except Exception:
            return ""


def slack_auth_ok(bot: str) -> bool:
    """Third signal: bot token can talk to Slack API → not 'dead', even if journal noisy."""
    tok = token_for_bot(bot)
    if not tok:
        return False
    try:
        import acp_common as ac
        r = ac.slack_api(tok, "auth.test", {}, get=True)
        return bool(r.get("ok"))
    except Exception:
        return False


def captain_verdict(ts: str, bot: str) -> dict:
    """Structured health. hard_dead=True only when safe to consider for strike counting.

    soft issues (heartbeat stale alone) NEVER set hard_dead.
    """
    unit_ok = unit_active(bot)
    sock_ok = socket_alive(bot) if unit_ok else False
    auth_ok = slack_auth_ok(bot) if unit_ok else False
    hb_ok = heartbeat_fresh(ts, bot)
    reasons = []
    if not unit_ok:
        reasons.append("unit_inactive")
    if unit_ok and not sock_ok:
        reasons.append("socket_dead")
    if unit_ok and not auth_ok:
        reasons.append("auth_fail")
    if not hb_ok:
        reasons.append("heartbeat_stale_or_missing")

    # Dual-signal hard death:
    #  - unit down, OR
    #  - (socket dead AND auth fail) while unit up
    # Heartbeat alone is NEVER hard_dead.
    hard = False
    if not unit_ok:
        hard = True
    elif (not sock_ok) and (not auth_ok):
        hard = True
    # If auth still works, treat as alive even when journal looks bad (anti false-kill)
    if unit_ok and auth_ok:
        hard = False
        if "socket_dead" in reasons:
            reasons.append("socket_suspect_but_auth_ok")

    return {
        "alive": not hard,
        "hard_dead": hard,
        "unit_ok": unit_ok,
        "sock_ok": sock_ok,
        "auth_ok": auth_ok,
        "hb_ok": hb_ok,
        "why": "+".join(reasons) if reasons else "ok",
    }


def captain_alive(ts: str, bot: str) -> tuple[bool, str]:
    v = captain_verdict(ts, bot)
    return (not v["hard_dead"]), v["why"]


def _progress_stall_signal(origin: str, field: dict) -> dict:
    """Read progress_bar state: exhausted wakes / stale activity / escalate flag."""
    out = {"exhausted": False, "activity_age": None, "wakes": 0, "escalate": False, "bc_ts": ""}
    bc_ts = str(field.get("bc_ts") or field.get("thread_ts") or "")
    out["bc_ts"] = bc_ts
    candidates = []
    if bc_ts:
        candidates.append(bc_ts)
        candidates.append(bc_ts.split(".", 1)[0])
    candidates.append(str(origin))
    candidates.append(str(origin).split(".", 1)[0])
    now = time.time()
    for key in candidates:
        p = PROGRESS_STATE / f"{key}.json"
        if not p.exists():
            # also try full slack ts files in state/progress
            continue
        try:
            st = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        wakes = int(st.get("wakes") or 0)
        out["wakes"] = max(out["wakes"], wakes)
        if wakes >= int(os.environ.get("PROGRESS_MAX_WAKES", "3")):
            out["exhausted"] = True
        if st.get("escalate_to_deputy") or st.get("escalate"):
            out["escalate"] = True
        act_path = PROGRESS_STATE / f"activity_{key}.json"
        try:
            act = json.loads(act_path.read_text(encoding="utf-8"))
            age = now - float(act.get("at") or 0)
            if out["activity_age"] is None or age < out["activity_age"]:
                out["activity_age"] = age
        except (OSError, ValueError):
            pass
        # escalate marker file written by progress_bar
        esc = PROGRESS_STATE / f"escalate_{key}.json"
        if esc.exists():
            out["escalate"] = True
    # heartbeat age
    try:
        hb = cap.read_heartbeat(origin) or {}
        if hb.get("epoch"):
            out["hb_age"] = now - float(hb["epoch"])
        else:
            out["hb_age"] = None
    except Exception:
        out["hb_age"] = None
    return out


def _origin_keys(origin: str, field: dict) -> list[str]:
    out = []
    for k in (
        str(origin or ""),
        str(origin or "").split(".", 1)[0],
        str(field.get("bc_ts") or field.get("thread_ts") or ""),
    ):
        if k and k not in out:
            out.append(k)
    return out


def _origin_last_epoch(origin: str, field: dict) -> float:
    """Latest evidence epoch across PROGRESS, state, THREAD memory, escalate, and captains.json."""
    latest = 0.0
    for key in _origin_keys(origin, field):
        for cand in (
            ROOT / "workspace" / f"PROGRESS_{key}.json",
            PROGRESS_STATE / f"{key}.json",
            PROGRESS_STATE / f"activity_{key}.json",
            PROGRESS_STATE / f"escalate_{key}.json",
            ROOT / "workspace" / f"THREAD_{key}_MEMORY.md",
        ):
            try:
                if cand.exists():
                    latest = max(latest, cand.stat().st_mtime)
            except OSError:
                continue
        st_f = PROGRESS_STATE / f"{key}.json"
        if st_f.exists():
            try:
                sj = json.loads(st_f.read_text(encoding="utf-8"))
                latest = max(latest, float(sj.get("at") or 0), float(sj.get("wake_at") or 0))
            except (OSError, ValueError, TypeError):
                pass
    try:
        for rec in (cap.designated(origin), cap.captain(origin)):
            if not isinstance(rec, dict):
                continue
            if str(rec.get("source") or "").startswith("succession:"):
                continue
            if rec.get("msg_ts"):
                try:
                    latest = max(latest, float(rec["msg_ts"]))
                except (TypeError, ValueError):
                    pass
            cat = rec.get("at")
            if isinstance(cat, (int, float)):
                latest = max(latest, float(cat))
            elif isinstance(cat, str) and cat.strip():
                try:
                    latest = max(latest, time.mktime(time.strptime(cat.strip()[:19], "%Y-%m-%d %H:%M:%S")))
                except ValueError:
                    pass
    except Exception:
        pass
    return latest


def _recent_origin_activity(origin: str, field: dict, max_age: float = 259200.0) -> bool:
    """True if origin has PROGRESS/memory/state/captain activity within max_age seconds (default 72h)."""
    ep = _origin_last_epoch(origin, field)
    return bool(ep and (time.time() - ep) <= max_age)


def _bot_disabled_in_cfg(bot: str) -> bool:
    canon = cap.ALIASES.get(bot, bot)
    if unit_active(canon):
        return False
    for b in cap.bots():
        if b.get("name") == canon:
            return str(b.get("openab_unit_desired") or "").lower() == "disabled"
    return False


_ADAPTER_ERR_MARKERS = (
    "502", "econnrefused", "暂无可用账号", "额度/冷却", "地区资格未通过",
    "turn failed", "rate limit", "etimedout", "401 unauthorized", "quota",
)
_ADAPTER_OK_MARKERS = ("turn_done", "finished ok", "replied ok", "completed successfully")


def _has_adapter_failure(bot: str, max_age: float = 300.0) -> bool:
    """True if bot's recent adapter log (<max_age) ended with a fatal API/proxy/quota error."""
    canon = cap.ALIASES.get(bot, bot)
    tokens = {canon, bot}
    for b in cap.bots():
        if b.get("name") == canon and b.get("token"):
            tokens.add(str(b["token"]))
    if canon == "chatgpt":
        tokens.update(("codex", "chatgpt-codex-new"))
    elif canon == "antigravity":
        tokens.add("agy")
    logs_dir = ROOT / "logs"
    if not logs_dir.is_dir():
        return False
    now = time.time()
    for p in logs_dir.iterdir():
        if not p.is_file() or not p.name.endswith(".log"):
            continue
        lname = p.name.lower()
        if "adapter" not in lname and "acp" not in lname:
            continue
        if not any(t.lower() in lname for t in tokens if t):
            continue
        try:
            st = p.stat()
        except OSError:
            continue
        if now - st.st_mtime > max_age:
            continue
        try:
            with p.open("rb") as f:
                if st.st_size > 8192:
                    f.seek(-8192, os.SEEK_END)
                tail = f.read().decode("utf-8", "ignore").splitlines()[-25:]
        except OSError:
            continue
        saw_err = False
        for line in tail:
            low = line.lower()
            if any(m in low for m in _ADAPTER_OK_MARKERS):
                saw_err = False
            if any(m in low for m in _ADAPTER_ERR_MARKERS):
                saw_err = True
        if saw_err:
            return True
    return False


def _progress_fresh(origin: str, field: dict, max_age: float = 7200.0) -> bool:
    """PROGRESS/activity touched within max_age seconds (default 2h)."""
    now = time.time()
    for key in _origin_keys(origin, field):
        for cand in (
            ROOT / "workspace" / f"PROGRESS_{key}.json",
            PROGRESS_STATE / f"{key}.json",
            PROGRESS_STATE / f"activity_{key}.json",
        ):
            try:
                if cand.exists() and (now - cand.stat().st_mtime) <= max_age:
                    return True
            except OSError:
                continue
    return False


def _has_open_progress(origin: str, field: dict) -> bool:
    """True if workspace/state PROGRESS still has doing/todo/blocked steps."""
    for key in _origin_keys(origin, field):
        for cand in (
            ROOT / "workspace" / f"PROGRESS_{key}.json",
            PROGRESS_STATE / f"{key}.json",
        ):
            if not cand.exists():
                continue
            try:
                pj = json.loads(cand.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if pj.get("closed"):
                return False
            steps = pj.get("steps") or []
            if any(
                str(s.get("status", "")).lower() in ("doing", "todo", "blocked", "pending")
                for s in steps
                if isinstance(s, dict)
            ):
                return True
    return False


def soft_stall_verdict(origin: str, bot: str, field: dict, hard: dict) -> dict:
    """Captain unit/auth may be green while duty is struck (quota thrash / no progress).

    soft_dead=True only for live duty stalls. Never mass-promote archive threads.
    """
    if hard.get("hard_dead"):
        return {"soft_dead": False, "why": "hard_path", "signal": {}}
    title = str(field.get("title") or "")
    phase = str(field.get("phase") or "")
    if "修理工" in title or title.startswith("【修理工"):
        return {"soft_dead": False, "why": "skip_repair_bc", "signal": {}}
    if phase in DONE_PHASES:
        return {"soft_dead": False, "why": "phase_done", "signal": {}}

    sig = _progress_stall_signal(origin, field)
    reasons = []
    hb_age = sig.get("hb_age")
    act_age = sig.get("activity_age")
    if hb_age is None or (isinstance(hb_age, (int, float)) and hb_age >= SOFT_STALL_SEC):
        reasons.append("heartbeat_stale")
    if isinstance(act_age, (int, float)) and act_age >= SOFT_STALL_SEC:
        reasons.append("progress_idle")
    elif act_age is None:
        reasons.append("progress_missing")
    if sig.get("exhausted"):
        reasons.append("progress_wakes_exhausted")
    if sig.get("escalate"):
        reasons.append("progress_escalate_flag")
    adapter_err = _has_adapter_failure(bot)
    if adapter_err:
        reasons.append("adapter_error")
    if _bot_disabled_in_cfg(bot):
        reasons.append("unit_disabled")

    soft = False
    open_prog = _has_open_progress(origin, field)
    archive_sec = float(os.environ.get("CAPTAIN_ARCHIVE_MAX_AGE", "86400"))  # 24h
    recent_act = _recent_origin_activity(origin, field, max_age=archive_sec)
    # Only skip as archive if NO activity (PROGRESS/memory/captain) within archive_sec AND no escalate.
    if open_prog and not recent_act and not sig.get("escalate") and not sig.get("exhausted"):
        return {"soft_dead": False, "why": "progress_stale_archive", "signal": sig}
    recently_active = isinstance(act_age, (int, float)) and float(act_age) < SOFT_STALL_SEC
    if recently_active:
        soft = False
    elif sig.get("exhausted"):
        soft = bool(open_prog and recent_act)
    elif sig.get("escalate"):
        soft = bool(open_prog and recent_act and "heartbeat_stale" in reasons)
    elif open_prog and recent_act and "heartbeat_stale" in reasons and (
        "progress_idle" in reasons or "progress_missing" in reasons
    ):
        if act_age is None or (isinstance(act_age, (int, float)) and float(act_age) >= SOFT_STALL_SEC):
            soft = True

    return {
        "soft_dead": soft,
        "why": "+".join(reasons) if reasons else "ok",
        "signal": sig,
    }


def active_fields() -> list[dict]:
    data = bc.load() or {}
    out = []
    all_threads = data.get("threads") or {}
    bc_channel_id = str(data.get("channel_id") or "")
    all_bc_thread_ts = {
        str(x.get("thread_ts") or "")
        for items in all_threads.values()
        for x in (items or [])
        if isinstance(x, dict) and x.get("thread_ts")
    }
    compound_stems = {
        str(k).split(":", 1)[0].split(".", 1)[0]
        for k in all_threads
        if ":" in str(k) and ".bak" not in str(k)
    }
    dotted_stems = {
        str(k).split(":", 1)[0].split(".", 1)[0]
        for k in all_threads
        if "." in str(k).split(":", 1)[0] and ".bak" not in str(k)
    }
    for origin, items in all_threads.items():
        if not items:
            continue
        origin_s = str(origin or "").strip()
        if ".bak" in origin_s:
            continue
        if ":" not in origin_s:
            stem = origin_s.split(".", 1)[0]
            if stem in compound_stems:
                continue
            if "." not in origin_s and stem in dotted_stems:
                continue
        # Prefer newest NON-repair captain field. Repair BCs share origin_ts and
        # used to steal succession handoffs (wrong 3 repair subtasks as "议题").
        cands = [x for x in items if isinstance(x, dict) and x.get("thread_ts")]
        main = None
        if ":" not in origin_s:
            try:
                main = bc.lookup_main_field(origin)
            except Exception:
                main = None
        if main and main.get("thread_ts"):
            it = main
        else:
            non_repair = []
            for x in cands:
                title = str(x.get("title") or "")
                if "修理工" in title or title.startswith("【修理工"):
                    continue
                non_repair.append(x)
            pool_cands = non_repair or cands
            it = sorted(pool_cands, key=lambda x: (str(x.get("at") or ""), str(x.get("thread_ts") or "")))[-1] if pool_cands else None
        if not isinstance(it, dict):
            continue
        phase = str(it.get("phase") or "")
        if phase in DONE_PHASES:
            continue
        # finalized(=定稿清单) is not terminal if PROGRESS still has open steps
        if phase in CHECKLIST_PHASES:
            origin_s = str(origin)
            still_open = False
            for key in (origin_s, origin_s.split(".", 1)[0], str(it.get("thread_ts") or "")):
                if not key:
                    continue
                for cand in (
                    ROOT / "workspace" / f"PROGRESS_{key}.json",
                    PROGRESS_STATE / f"{key}.json",
                ):
                    if not cand.exists():
                        continue
                    try:
                        pj = json.loads(cand.read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        continue
                    steps = pj.get("steps") or []
                    if any(
                        str(s.get("status", "")).lower()
                        in ("doing", "todo", "blocked", "pending")
                        for s in steps
                        if isinstance(s, dict)
                    ):
                        still_open = True
                        break
                if still_open:
                    break
            if not still_open:
                continue
        if not re.fullmatch(r"\d{10}(?:\.\d+)?(?::\d{10}(?:\.\d+)?)?", str(origin or "").strip()):
            continue
        if not it.get("thread_ts"):
            continue
        title = str(it.get("title") or "")
        if any(x in title for x in ("修理工", "自测", "非队长场", "打靶", "独立测试串")):
            continue
        out.append({
            "origin_ts": origin,
            "bc_ts": it.get("thread_ts"),
            "phase": phase,
            "link": it.get("link") or it.get("permalink") or "",
            "channel_id": (data.get("channel_id") or ""),
            "human_channel": it.get("human_channel") or "",
            "title": title,
            "breakdown": list(it.get("breakdown") or []),
            "team_uids": list(it.get("team_uids") or []),
        })
    # Also recover open active PROGRESS threads missing an active non-superseded BC
    # (e.g., manual captain never opened BC, or all old BCs were marked superseded).
    seen_origins = {str(x.get("origin_ts") or "") for x in out}
    archive_sec = float(os.environ.get("CAPTAIN_ARCHIVE_MAX_AGE", "259200"))  # 72h
    ws_dir = ROOT / "workspace"
    if ws_dir.is_dir():
        for ppath in sorted(ws_dir.glob("PROGRESS_*.json")):
            origin = ppath.stem[len("PROGRESS_"):]
            if not origin or origin in seen_origins or "." not in origin or ".bak" in origin:
                continue
            if origin in all_bc_thread_ts or origin.split(".", 1)[0] in compound_stems:
                continue
            try:
                pj = json.loads(ppath.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(pj, dict) or pj.get("auto") or pj.get("template"):
                continue
            pj_title = str(pj.get("title") or "")
            if any(x in pj_title for x in ("修理工", "非队长场", "自测", "打靶", "独立测试串")) or pj_title.startswith("wrench:"):
                continue
            if bc_channel_id and str(pj.get("channel") or "") == bc_channel_id:
                continue
            steps = pj.get("steps") or []
            if not any(
                str(s.get("status", "")).lower() in ("doing", "todo", "blocked", "pending")
                for s in steps if isinstance(s, dict)
            ):
                continue
            st_file = PROGRESS_STATE / f"{origin}.json"
            sj = {}
            if st_file.exists():
                try:
                    sj = json.loads(st_file.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    sj = {}
            if sj.get("closed"):
                continue
            try:
                if (time.time() - ppath.stat().st_mtime) > archive_sec and float(sj.get("at") or 0) < (time.time() - archive_sec):
                    continue
            except OSError:
                pass
            if not _recent_origin_activity(origin, {"thread_ts": origin}, max_age=archive_sec):
                continue
            # If BC already marked DONE_PHASES on this origin, respect closed phase.
            bc_items = (data.get("threads") or {}).get(origin) or []
            last_non_rep = next(
                (x for x in reversed(bc_items) if isinstance(x, dict) and "修理工" not in str(x.get("title") or "")),
                {},
            )
            if str(last_non_rep.get("phase") or "") in DONE_PHASES and not last_non_rep.get("superseded_at"):
                continue
            human_ch = str(pj.get("channel") or sj.get("channel") or last_non_rep.get("human_channel") or "")
            out.append({
                "origin_ts": origin,
                "bc_ts": str(last_non_rep.get("thread_ts") or origin),
                "phase": "executing",
                "link": str(last_non_rep.get("link") or last_non_rep.get("permalink") or ""),
                "channel_id": str(data.get("channel_id") or ""),
                "human_channel": human_ch,
                "title": str(pj.get("title") or last_non_rep.get("title") or f"线程 {origin}"),
                "breakdown": list(last_non_rep.get("breakdown") or []),
                "team_uids": list(last_non_rep.get("team_uids") or []),
                "synthetic_from_progress": True,
            })
            seen_origins.add(origin)

    # If multiple compound tasks exist under one parent thread, keep only the newest active task
    newest_compound = {}
    for x in out:
        orig = str(x.get("origin_ts") or "")
        if ":" in orig:
            par, tms = orig.split(":", 1)
            try:
                tval = float(tms)
            except ValueError:
                tval = 0.0
            if par not in newest_compound or tval > newest_compound[par][0]:
                newest_compound[par] = (tval, orig)
    out = [
        x for x in out
        if ":" not in str(x.get("origin_ts") or "")
        or newest_compound.get(str(x.get("origin_ts")).split(":", 1)[0], (0.0, ""))[1] == str(x.get("origin_ts"))
    ]
    # newest first; keep fields active within 14d (with <=72h origin activity for >36h threads)
    now = time.time()
    trimmed = []
    for x in out:
        origin = str(x.get("origin_ts") or "")
        try:
            bc_ts = float(str(x.get("bc_ts") or "0").split(".")[0])
        except ValueError:
            bc_ts = 0.0
        recency = max(bc_ts, _origin_last_epoch(origin, x))
        if recency <= 1_000_000_000 or (now - recency) > 14 * 86400:
            continue
        age_bc = now - bc_ts if bc_ts > 1_000_000_000 else 10**9
        if age_bc > 24 * 3600 or x.get("phase") in CHECKLIST_PHASES:
            sig_act = (_progress_stall_signal(origin, x) or {}).get("activity_age")
            if sig_act is None or float(sig_act) > 43200:
                if age_bc > 24 * 3600:
                    continue
            continue
        x["_recency"] = recency
        trimmed.append(x)
    trimmed.sort(key=lambda x: float(x.get("_recency") or 0), reverse=True)
    return trimmed[:12]


def post_as(bot: str, channel: str, text: str, thread_ts: str = "") -> bool:
    tok = ""
    b = next((x for x in cap.bots() if x["name"] == bot), None)
    prefix = (b or {}).get("token") or bot
    try:
        tok = (ROOT / f"{prefix}-bot.token").read_text(encoding="utf-8").strip()
    except OSError:
        try:
            import acp_common as ac
            tok = ac.token_for(bot) if hasattr(ac, "token_for") else ""
        except Exception:
            tok = ""
    if not tok:
        # try bc.token_for
        try:
            tok = bc.token_for(bot)
        except Exception:
            return False
    payload = {"channel": channel, "text": text, "unfurl_links": False}
    if thread_ts:
        ts_s = str(thread_ts).strip().split(":", 1)[0]
        try:
            bc_ch = str((bc.load() or {}).get("channel_id") or "")
        except Exception:
            bc_ch = ""
        if channel and channel != bc_ch:
            if not re.fullmatch(r"\d{10}\.\d+", ts_s):
                log(f"post_as skipped: bogus human thread_ts={ts_s} ch={channel}")
                return False
            try:
                import acp_common as ac
                chk = ac.slack_api(tok, "conversations.replies", {"channel": channel, "ts": ts_s, "limit": 1}, get=True)
                msgs = (chk or {}).get("messages") or []
                root = msgs[0] if (msgs and isinstance(msgs[0], dict)) else {}
                if (not (chk or {}).get("ok")) or (not msgs) or root.get("subtype") == "tombstone" or root.get("text") == "This message was deleted.":
                    log(f"post_as skipped: missing/deleted human parent thread_ts={ts_s} ch={channel}")
                    return False
            except Exception as exc:
                log(f"post_as parent check failed thread_ts={ts_s} ch={channel}: {exc!r}")
                return False
        payload["thread_ts"] = ts_s
    try:
        import acp_common as ac
        r = ac.slack_api(tok, "chat.postMessage", payload)
        return bool(r.get("ok"))
    except Exception as exc:
        log(f"post_as failed bot={bot}: {exc!r}")
        return False


def phase_action(phase: str) -> str:
    return {
        "awaiting_supplements": "立刻向未回复成员原生@催「补充：」或「没问题」；有补充则写纳入/不纳入；齐了就出定稿清单。",
        "awaiting_breakdown": "立刻发出≥2条队长拆分（子任务），征求补充。",
        "awaiting_inclusions": "对已有补充逐条纳入/不纳入并写理由。",
        "awaiting_finalize": "发出定稿清单，确认后派活。",
        "dispatching": "按定稿派活并跟踪成员回执。",
    }.get(phase, "读台账后按当前阶段推进到下一步，禁止只回执不干活。")


def resolve_human_channel(field: dict, origin: str) -> str:
    """Human origin channel (never the BC channel)."""
    human_ch = (field.get("human_channel") or "").strip()
    try:
        data = bc.load() or {}
        entry = bc.lookup(origin) or {}
        human_ch = human_ch or (entry.get("human_channel") or "")
        d = (data.get("directories") or {}).get(origin) or {}
        if not d:
            d = (data.get("directories") or {}).get(str(origin).split(".", 1)[0]) or {}
        oc = (d.get("origin_channel") or "").strip()
        # Prefer directory origin_channel when entry wrongly stored BC channel
        bc_ch = (data.get("channel_id") or field.get("channel_id") or "").strip()
        if oc and oc != bc_ch:
            human_ch = oc
        if not human_ch:
            human_ch = oc
    except Exception:
        pass
    return human_ch or os.environ.get("HUMAN_CHANNEL", "C0EXAMPLE002")


def _progress_snapshot(bc_ts: str, origin: str = "") -> dict:
    """Best-effort done/next from progress state + breakdown."""
    out = {"pct": "", "done": [], "next": [], "activity": ""}
    keys = []
    for raw in (bc_ts, origin):
        if not raw:
            continue
        keys.append(str(raw))
        keys.append(str(raw).split(".", 1)[0])
    for key in keys:
        p = PROGRESS_STATE / f"{key}.json"
        if not p.is_file():
            continue
        try:
            st = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        out["pct"] = str(st.get("pct") or st.get("percent") or st.get("progress") or "")
        for k in ("done", "completed", "finished"):
            if isinstance(st.get(k), list):
                out["done"] = [str(x)[:80] for x in st[k][:5]]
                break
        for k in ("next", "todo", "pending"):
            if isinstance(st.get(k), list):
                out["next"] = [str(x)[:80] for x in st[k][:5]]
                break
        out["activity"] = str(st.get("last_activity") or st.get("detail") or "")[:120]
        if out["done"] or out["next"] or out["pct"]:
            break
    return out


def list_open_repair_links(origin: str) -> list[dict]:
    """Open repair BC links for this human origin (side quests only)."""
    out = []
    try:
        data = bc.load() or {}
        items = []
        for key in (origin, str(origin).split(".", 1)[0]):
            items.extend(data.get("threads", {}).get(key) or [])
        seen = set()
        for it in items:
            if not isinstance(it, dict):
                continue
            title = str(it.get("title") or "")
            link = str(it.get("link") or "")
            ts = str(it.get("thread_ts") or "")
            if "修理工" not in title:
                continue
            if ts in seen:
                continue
            seen.add(ts)
            out.append({"title": title[:80], "link": link, "thread_ts": ts})
    except Exception:
        pass
    out.sort(key=lambda x: float(str(x.get("thread_ts") or "0").split(".")[0]), reverse=True)
    return out[:5]


def format_captain_inauguration_tip(
    *,
    new_bot: str,
    old_bot: str,
    why: str,
    new_link: str,
    old_link: str,
    phase: str,
    breakdown: list,
    team_uids: list,
    origin: str,
    new_bc: str,
    repair_links: list[dict] | None = None,
) -> str:
    """人类串唯一就职首条：新队长身份 + 编号链接 + 锁定议题 + 进度。"""
    new_uid = cap.bot_ids().get(new_bot, "")
    at = f"<@{new_uid}>" if new_uid else new_bot
    repairs = repair_links if repair_links is not None else list_open_repair_links(origin)
    snap = _progress_snapshot(new_bc or "", origin)
    lines = [
        f"{at} 🇨🇳【新任队长就职回执】我是 `{new_bot}`，接替上一任队长 `{old_bot}`（原因：`{why}`）。",
        "下面链接按序号点开；1=主题主场，2=修理旁路（可无）。",
        "",
        f"1) 新任队长主场协作串（主题讨论·频道 #bot-backchannel，与人类串不同）：<{new_link or '(开场失败)'}>",
    ]
    if repairs:
        for i, r in enumerate(repairs[:3], 1):
            tag = "2)" if i == 1 else f"2.{i})"
            lines.append(
                f"{tag} 修理工旁路串（非主题·只修 bot）：<{r.get('link') or r.get('thread_ts')}>"
                f" — {r.get('title') or ''}"
            )
    else:
        lines.append("2) 修理工旁路串：本场暂未触发（无）")
    if old_link and old_link != new_link:
        lines.append(f"3) 上一任主场旧串（只读对照）：<{old_link}>")
    lines.append("")
    lines.append("【接替议题·锁定·禁止跑题到修理】")
    if breakdown:
        for i, b in enumerate(list(breakdown)[:6], 1):
            lines.append(f"  议题{i}：{b}")
    else:
        lines.append("  （旧场 breakdown 缺失——先读主场台账，禁止自拟修理题）")
    lines.append("")
    if snap.get("done"):
        lines.append("【已完成】")
        for x in snap["done"]:
            lines.append(f"  - {x}")
    else:
        lines.append("【已完成】接任瞬间尚未核完；以主场协作串进度条为准。")
    lines.append("【接下来】" + phase_action(phase))
    if snap.get("next"):
        for x in snap["next"]:
            lines.append(f"  - {x}")
    if team_uids:
        lines.append("【团队】" + " ".join(f"<@{u}>" for u in team_uids))
    lines.append(f"【阶段】`{phase}` · 过程写主场协作串；人类串只留本回执与编号链接。")
    return "\n".join(lines)


def resume_brief(field: dict, old_bot: str, new_bot: str, why: str) -> str:
    origin = field["origin_ts"]
    bc_ts = field["bc_ts"]
    phase = field["phase"]
    link = field["link"]
    new_uid = cap.bot_ids().get(new_bot, "")
    old_uid = cap.bot_ids().get(old_bot, "")
    at_new = f"<@{new_uid}>" if new_uid else new_bot
    stem = str(bc_ts).split(".")[0]
    old_stem = str(field.get("old_bc_ts") or bc_ts).split(".")[0]
    team_uids = list(field.get("team_uids") or [])
    if team_uids:
        team_line = "当前团队成员（必须沿用，禁止擅自换人）： " + " ".join(f"<@{u}>" for u in team_uids) + "\n"
    else:
        team_line = "当前团队成员：见开场首行 @（必须与上一任队长一致）。\n"
    # HARD LOCK: previous captain topics — never substitute repairman subtasks
    breakdown = list(field.get("breakdown") or [])
    title = str(field.get("title") or "").strip()
    if not breakdown:
        try:
            main = bc.lookup_main_field(origin) or {}
            breakdown = list(main.get("breakdown") or [])
            title = title or str(main.get("title") or "")
        except Exception:
            pass
    topic_lines = []
    if title:
        topic_lines.append(f"主场标题（锁定）：{title[:80]}")
    if breakdown:
        topic_lines.append("上一任队长议题/子任务（必须原样继承，禁止改题到修理工旁路）：")
        for i, b in enumerate(breakdown[:8], 1):
            topic_lines.append(f"  {i}. {b}")
    else:
        topic_lines.append("上一任议题未写入 field.breakdown —— 先读主场 PROGRESS/COLLAB 再续，禁止自开修理议题。")
    topic_block = "\n".join(topic_lines) + "\n"
    return (
        f"{at_new} 【顺位继承·新队长开场】原队长 {old_bot}"
        + (f"（<@{old_uid}>）" if old_uid else "")
        + f" 已判定失联（`{why}`）。你现在是**新任队长/副队长驱动**，必须续跑主场，禁止只确认不干活。\n"
        f"主场协作串：<{link or bc_ts}> · origin=`{origin}` · 阶段=`{phase}`\n"
        f"{topic_block}"
        f"{team_line}"
        f"铁律：修理工串（标题含「修理工」）是旁路，不是交接主场；禁止把 unit/socket 修复子任务当成人类主任务议题。\n"
        f"旧场台账（只读）：`workspace/COLLAB_{old_stem}.md` / `THREAD_{old_stem}_MEMORY.md` / "
        f"`PROGRESS_{field.get('old_bc_ts') or bc_ts}.json`。\n"
        f"本回合立刻做：{phase_action(phase)} —— 且必须围绕上方锁定议题。\n"
        f"规则：第一行原生@要回应的人；**禁止再 @ 已失联的原队长**（会死等）；"
        f"过程写本协作串；人类串只留短回执/链接；写心跳。"
    )


def pick_wake_sender(exclude: str, *, also_exclude: list[str] | None = None) -> str:
    """Another living bot to @-mention the new captain (OpenAB only wakes on real @).

    Prefer locked-team / non-impaired peers. Never prefer a soft-stalled previous captain
    just because it is first in a hardcoded list (that caused @AGY 死等 after succession).
    """
    ex = {cap.ALIASES.get(exclude, exclude)}
    for n in (also_exclude or []):
        if n:
            ex.add(cap.ALIASES.get(n, n))
    # Prefer statutory vice, then cursor/chatgpt/claude — AGY last (often 0-account soft stall)
    order = ["cursor", "chatgpt", "claude", "workbuddy", "geminiweb", "antigravity"]
    for name in order:
        if name in ex:
            continue
        if unit_active(name) and socket_alive(name):
            return name
    for name in order:
        if name not in ex and unit_active(name):
            return name
    return ""



def inaugurate_successor(field: dict, old_bot: str, new_bot: str, why: str) -> dict:
    """新队长正式就职：新开 BC + 人类串发链接 + 强制@续跑。

    管理员：顺位后是新队长，要按队长开场节奏来（不是只在旧串里挂名）。
    """
    origin = field.get("origin_ts") or ""
    old_bc = field.get("bc_ts") or ""
    old_link = field.get("link") or ""
    old_phase = field.get("phase") or "awaiting_supplements"
    entry = {}
    try:
        # CRITICAL: never seed inauguration from a repair BC that shares origin_ts
        entry = bc.lookup_main_field(origin) or {}
        if not entry:
            entry = bc.lookup(origin) or bc.lookup(old_bc) or {}
        if entry and getattr(bc, "is_repair_bc", lambda _e: False)(entry):
            log(f"inaugurate refused repair entry ts={entry.get('thread_ts')}; clearing")
            entry = {}
    except Exception:
        entry = {}
    # Prefer breakdown carried on field (from active_fields main pick)
    breakdown = list(field.get("breakdown") or entry.get("breakdown") or [])
    kind = str(entry.get("kind") or "分工")
    if kind not in getattr(bc, "KINDS", {"分工": 1, "辩论": 1, "议题": 1, "交接": 1}):
        kind = "分工"
    if kind == "交接":
        kind = "分工"  # succession main field is captain duty, not repair 交接
    old_title = (str(field.get("title") or entry.get("title") or "团队任务")).strip().replace("\n", " ")[:50]
    # Strip repair prefix if any leaked
    if "修理工" in old_title:
        old_title = "主场续跑（顺位接任）"
    human_ch = resolve_human_channel(field, origin)
    bc_ch = ""
    try:
        bc_ch = str((bc.load() or {}).get("channel_id") or "")
    except Exception:
        bc_ch = ""
    bc_ch = bc_ch or field.get("channel_id") or "C0EXAMPLE001"

    seed_lines = [
        f"【顺位接任·主场锁定】原队长 {old_bot} 失联（{why}）。新队长 {new_bot} 接任。",
        f"主场旧串：{old_link or old_bc} · 旧阶段：{old_phase}",
        f"主场标题：{old_title}",
        "议题锁定（必须原样继承；禁止改成修理工 unit/socket 子任务）：",
    ]
    if breakdown:
        for i, b in enumerate(breakdown, 1):
            seed_lines.append(f"{i}. {b}")
    else:
        ht = (entry.get("human_text") or old_title or "").strip()
        if ht and "修理工" not in ht:
            seed_lines.append(ht[:1500])
        else:
            seed_lines.append("（旧场 breakdown 缺失——先读主场 PROGRESS/COLLAB 再续，禁止自拟修理题）")
    seed_lines.append(
        "交接铁律：只续主场人类任务；修理工旁路另场处理；禁止推倒重来；人类串只发链接与短回执。"
    )
    # CRITICAL: carry previous captain's team roster (管理员 2026-11-22)
    tok_new = token_for_bot(new_bot) or ""
    team_uids = []
    try:
        # Prefer THREAD_*_TEAM.json lock over poisoned entry.team_uids / alive-scan seeds
        team_uids = bc.effective_team_uids(entry, tok_new)
        locked = bc.locked_team_uids(
            str(entry.get("thread_ts") or ""),
            str(entry.get("origin_ts") or ""),
        )
        if locked:
            team_uids = list(locked)
            log(f"inaugurate using TEAM.json lock n={len(team_uids)} (no uninvited expansion)")
    except Exception as exc:
        log(f"effective_team_uids failed: {exc!r}")
        team_uids = list(entry.get("team_uids") or [])
    try:
        clause = bc.format_team_clause(team_uids)
    except Exception:
        clause = ("当前团队成员为 " + " ".join(f"<@{u}>" for u in team_uids)) if team_uids else ""
    if clause:
        seed_lines.append(clause)
    log(f"inaugurate team_uids={team_uids} n={len(team_uids)}")
    # Member status from old field + repairman detect-only (no repair open)
    old_impaired = list(entry.get("impaired") or [])
    impaired_uids = {x.get("uid") for x in old_impaired if isinstance(x, dict) and x.get("uid")}
    detect = {}
    try:
        import repairman as rm
        detect = rm.detect_roster(team_uids)
        log(f"inaugurate detect alive={detect.get('alive_names')} dead={detect.get('dead_names')}")
    except Exception as exc:
        log(f"inaugurate detect_roster failed: {exc!r}")
        detect = {}
    dead_uids = set(impaired_uids)
    for row in detect.get("rows") or []:
        if row.get("status") == "dead" and row.get("uid"):
            dead_uids.add(row["uid"])
    # FILTER only — never replace designated team with machine-wide alive scan
    working_uids = [u for u in team_uids if u and u not in dead_uids]
    if not working_uids:
        # Keep designated team even if all soft-dead; do NOT invent leishen-alive roster
        working_uids = list(team_uids)
        log("inaugurate: all designated members dead/impaired — keep lock, do not expand")
    team_uids = working_uids
    try:
        clause = bc.format_team_clause(team_uids)
    except Exception:
        clause = ("当前团队成员为 " + " ".join(f"<@{u}>" for u in team_uids)) if team_uids else ""
    status_lines = ["【成员状态交接】"]
    for row in detect.get("rows") or []:
        status_lines.append(f"- {row.get('name')}: {row.get('status')} ({row.get('why')})")
    for x in old_impaired:
        status_lines.append(f"- impaired:{x.get('name') or x.get('uid')}: {x.get('why')}")
    seed_lines = [ln for ln in seed_lines if not str(ln).startswith("当前团队成员为 ")]
    if clause:
        seed_lines.append(clause)
    seed_lines.extend(status_lines[:20])
    seed = "\n".join(seed_lines)
    log(f"inaugurate working_uids={team_uids} n={len(team_uids)} impaired={len(impaired_uids)}")
    seed = "\n".join(seed_lines)
    title = f"【顺位接任·{new_bot}】{old_title}"[:80]

    opened = {}
    try:
        opened = bc.ensure_open(
            human_ch,
            origin,
            kind,
            title,
            bot=new_bot,
            force_new=True,
            human_text=seed,
            instant_breakdown=True,
            team_uids=team_uids,
        ) or {}
    except Exception as exc:
        log(f"inaugurate ensure_open failed: {exc!r}")
        opened = {"ok": False, "error": repr(exc)}

    new_bc = str(opened.get("thread_ts") or "")
    new_link = str(opened.get("link") or "")
    new_phase = str(opened.get("phase") or old_phase)

    # Old BC pointer (so members see handoff)
    if field.get("channel_id") and old_bc and new_link:
        post_as(
            new_bot,
            field.get("channel_id"),
            f"🇨🇳 顺位接任移交：原队长 `{old_bot}` 失联。新队长协作串（请转场）：<{new_link}>",
            old_bc,
        )

    # Human-facing captain tip — ONLY from new captain, numbered links
    tip = format_captain_inauguration_tip(
        new_bot=new_bot,
        old_bot=old_bot,
        why=why,
        new_link=new_link,
        old_link=old_link,
        phase=new_phase,
        breakdown=breakdown,
        team_uids=team_uids,
        origin=origin,
        new_bc=new_bc,
    )
    if human_ch and origin:
        ok_h = post_as(new_bot, human_ch, tip, origin)
        if not ok_h:
            sender = pick_wake_sender(new_bot) or new_bot
            ok_h = post_as(sender, human_ch, tip, origin)
        log(f"inaugurate human tip ok={ok_h} ch={human_ch} origin={origin}")

    # Wake new captain inside the NEW BC with captain-first brief
    new_field = dict(field)
    new_field.update({
        "bc_ts": new_bc or old_bc,
        "link": new_link or old_link,
        "channel_id": bc_ch,
        "phase": new_phase,
        "human_channel": human_ch,
        "old_bc_ts": old_bc,
        "old_link": old_link,
        "team_uids": team_uids,
    })
    wake = wake_successor_to_resume(new_field, old_bot, new_bot, why)

    # Ledger note
    try:
        stem = str(origin).split(".", 1)[0]
        note = (
            f"\n## 顺位接任 {time.strftime('%F %T')}\n"
            f"- from: {old_bot}\n- to: {new_bot}\n- why: {why}\n"
            f"- old_bc: {old_bc} {old_link}\n"
            f"- new_bc: {new_bc} {new_link}\n"
            f"- phase: {old_phase} -> {new_phase}\n"
        )
        for name in (f"COLLAB_{stem}.md", f"COLLAB_{str(new_bc).split('.')[0]}.md"):
            path = ROOT / "workspace" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as fh:
                fh.write(note)
    except Exception as exc:
        log(f"inaugurate ledger note failed: {exc!r}")

    return {"ok": bool(opened.get("ok") or new_bc), "opened": opened, "wake": wake, "human_channel": human_ch}


WAKE_RATE_PATH = ROOT / "state" / "captain_wake_rate.json"
WAKE_MIN_INTERVAL = int(os.environ.get("CAPTAIN_WAKE_MIN_INTERVAL", "120"))


def _wake_rate_ok(bot: str) -> bool:
    """Prevent succession from @-storming the same bot (Cursor init timeouts)."""
    try:
        st = json.loads(WAKE_RATE_PATH.read_text(encoding="utf-8")) if WAKE_RATE_PATH.exists() else {}
    except (OSError, ValueError):
        st = {}
    last = float((st.get(bot) or {}).get("at") or 0)
    if time.time() - last < WAKE_MIN_INTERVAL:
        log(f"wake rate-limit skip bot={bot} dt={time.time()-last:.0f}s<{WAKE_MIN_INTERVAL}")
        return False
    st[bot] = {"at": time.time()}
    try:
        WAKE_RATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        WAKE_RATE_PATH.write_text(json.dumps(st), encoding="utf-8")
    except OSError:
        pass
    return True


def wake_successor_to_resume(field: dict, old_bot: str, new_bot: str, why: str) -> dict:
    """继承后强制唤醒：由其他 bot 在协作串/人类串 @ 新队长，触发 OpenAB 开跑续做。

    不用进度条 WAKE_MARK（那种回复不出 Slack）。这里要新队长真干活、真回帖。
    """
    if not _wake_rate_ok(new_bot):
        return {"ok": False, "sender": "", "bc": False, "human": False, "rate_limited": True}
    new_uid = cap.bot_ids().get(new_bot, "")
    if not new_uid:
        log(f"wake skip: no uid for {new_bot}")
        return {"ok": False, "error": "no_uid"}
    sender = pick_wake_sender(new_bot, also_exclude=[old_bot])
    if not sender:
        # last resort: post as new captain itself still helps humans see order, but may not self-dispatch
        sender = new_bot
        log(f"wake: no peer sender; posting as {new_bot} (may not self-trigger)")
    brief = resume_brief(field, old_bot, new_bot, why)
    # Ensure first line starts with native @ new captain
    if not brief.lstrip().startswith(f"<@{new_uid}>"):
        brief = f"<@{new_uid}> " + brief.lstrip()

    bc_ch = field.get("channel_id") or ""
    bc_ts = field.get("bc_ts") or ""
    ok_bc = False
    if bc_ch and bc_ts:
        ok_bc = post_as(sender, bc_ch, brief, bc_ts)
        log(f"wake BC via={sender} ok={ok_bc} -> {new_bot} ts={bc_ts}")

    # human origin tip + @ new captain so human thread also dispatches if needed
    human_ch = field.get("human_channel") or ""
    origin = field.get("origin_ts") or ""
    try:
        data = bc.load() or {}
        entry = bc.lookup(origin) or {}
        human_ch = human_ch or entry.get("human_channel") or entry.get("channel") or ""
        if not human_ch:
            d = (data.get("directories") or {}).get(origin) or {}
            human_ch = d.get("human_channel") or d.get("channel_id") or ""
    except Exception:
        pass
    if not human_ch:
        human_ch = os.environ.get("HUMAN_CHANNEL", "C0EXAMPLE002")
    # Human tip owned by inaugurate_successor (numbered). Wake only @ in BC.
    ok_h = False
    log(f"wake human skipped (inaugurate owns human tip) ch={human_ch} origin={origin}")

    # seed heartbeat so monitor knows acting captain
    try:
        cap.write_heartbeat(origin, phase=field.get("phase") or "", detail=f"wake:{why}", bot=new_bot)
    except Exception:
        pass
    return {"ok": bool(ok_bc or ok_h), "sender": sender, "bc": ok_bc, "human": ok_h}



def promote_field(field: dict, st: dict) -> None:
    origin = field["origin_ts"]
    rec = cap.designated(origin) or cap.captain(origin, allow_default=True)
    old = cap.ALIASES.get((rec or {}).get("name") or "", (rec or {}).get("name") or "")
    if not old:
        old = (cap.default().get("name") or "antigravity")
    verdict = captain_verdict(origin, old)
    th = st.setdefault("threads", {}).setdefault(origin, {})
    th["captain"] = old
    th["last_verdict"] = verdict
    th["last_check"] = time.strftime("%F %T")

    soft = soft_stall_verdict(origin, old, field, verdict)
    th["last_soft"] = soft

    if not verdict["hard_dead"] and not soft.get("soft_dead"):
        # truly healthy / working — reset both strike chains
        th["strikes"] = 0
        th["soft_strikes"] = 0
        th["suspect_since"] = ""
        th["soft_suspect_since"] = ""
        th["last_ok"] = time.strftime("%F %T")
        return

    # Choose path: hard_dead preferred; else soft_stall → deputy
    if verdict["hard_dead"]:
        strikes = int(th.get("strikes") or 0) + 1
        th["strikes"] = strikes
        th["last_why"] = verdict["why"]
        if not th.get("suspect_since"):
            th["suspect_since"] = time.strftime("%F %T")
        need = CONFIRM_STRIKES if SAFE_MODE else 1
        log(f"SUSPECT origin={origin} bot={old} why={verdict['why']} strikes={strikes}/{need} safe={SAFE_MODE}")
        if strikes < need:
            return
        why = verdict["why"]
        promote_reason = f"hard:{why}"
    else:
        # soft stall path (vice-captain failover)
        sstrikes = int(th.get("soft_strikes") or 0) + 1
        th["soft_strikes"] = sstrikes
        th["last_why"] = soft.get("why") or "soft_stall"
        if not th.get("soft_suspect_since"):
            th["soft_suspect_since"] = time.strftime("%F %T")
        need = SOFT_CONFIRM_STRIKES if SAFE_MODE else 1
        # Only genuine exhausted wakes accelerate confirmation; never accelerate on adapter_error alone
        if soft.get("signal", {}).get("exhausted"):
            need = min(need, 2)
        log(
            f"SOFT_STALL origin={origin} bot={old} why={soft.get('why')} "
            f"soft_strikes={sstrikes}/{need} sig={soft.get('signal')}"
        )
        if sstrikes < need:
            return
        why = f"soft_stall:{soft.get('why')}"
        promote_reason = why

    last_promo = float(th.get("last_promote_epoch") or 0)
    if time.time() - last_promo < PROMOTE_COOLDOWN:
        log(f"skip promote {origin}: cooldown")
        return

    # already promoted recently to someone alive?
    cur = cap.designated(origin)
    cur_name = cap.ALIASES.get((cur or {}).get("name") or "", "")
    if cur_name and cur_name != old:
        a2, _ = captain_alive(origin, cur_name)
        if a2:
            th["strikes"] = 0
            th["soft_strikes"] = 0
            return

    # why / promote_reason set in hard/soft branches above
    log(f"CONFIRM promote origin={origin} bot={old} why={why}")
    candidates = cap.next_successors(old)
    # Soft stall: prefer statutory vice-captain first (VICE_CAPTAIN), then succession order
    try:
        vice = ""
        for p in (ROOT / "team" / "constitution" / "VICE_CAPTAIN", ROOT / "rules" / "VICE_CAPTAIN"):
            if p.is_file():
                for line in p.read_text(encoding="utf-8").splitlines():
                    line = line.strip()
                    if line and not line.startswith("#"):
                        vice = cap.ALIASES.get(line, line)
                        break
            if vice:
                break
        if vice and vice != old and not verdict.get("hard_dead"):
            candidates = [vice] + [c for c in candidates if c != vice]
            log(f"soft_stall prefer vice={vice} candidates={candidates[:4]}")
        elif vice == old:
            log(f"soft_stall vice={vice} is current captain; skip self-loop")
    except Exception as exc:
        log(f"vice prefer failed: {exc!r}")
    candidates = [c for c in candidates if c and c != old]
    live_cands = []
    for idx, cand in enumerate(candidates):
        ok, cwhy = captain_alive(origin, cand)
        # for successors without heartbeat yet, unit+socket enough
        if unit_active(cand) and socket_alive(cand):
            score = (
                1 if _bot_disabled_in_cfg(cand) else 0,
                1 if _has_adapter_failure(cand) else 0,
                idx,
            )
            live_cands.append((score, cand, cwhy))
        else:
            log(f"  skip {cand}: {cwhy}")
    live_cands.sort(key=lambda item: item[0])
    chosen = live_cands[0][1] if live_cands else ""
    if chosen and live_cands[0][0][:2] != (0, 0):
        log(f"  warn fallback impaired/disabled candidate {chosen}: score={live_cands[0][0]}")
    if not chosen:
        msg = (
            f"：warning: 顺位继承失败：队长 `{old}` 已死（`{why}`），"
            f"SUCCESSION_ORDER 内后续 bot 全部不可用。请人类介入。"
        )
        # post with any living token
        poster = next((n for n in cap.succession_order() if unit_active(n)), old)
        ch = field.get("channel_id") or ""
        if ch and field.get("bc_ts"):
            post_as(poster, ch, msg, field["bc_ts"])
        log(f"ALL_DEAD origin={origin}")
        th["all_dead"] = True
        th["last_why"] = why
        return

    new_rec = cap.promote_successor(origin, chosen, reason=promote_reason)
    log(f"promoted {origin}: {old} -> {chosen} rec={new_rec}")
    th["last_promote_epoch"] = time.time()
    th["from"] = old
    th["to"] = chosen
    th["why"] = why
    # HARD: never @ previous captains again in this origin (会死等)
    try:
        old_uid = str((cap.bot_ids() or {}).get(old) or "")
        prev_uids = [str(u) for u in (th.get("do_not_at_uids") or []) if u]
        prev_names = [str(n) for n in (th.get("do_not_at_names") or []) if n]
        if old_uid and old_uid not in prev_uids:
            prev_uids.append(old_uid)
        if old and old not in prev_names:
            prev_names.append(old)
        th["do_not_at_uids"] = prev_uids
        th["do_not_at_names"] = prev_names
    except Exception as exc:
        log(f"do_not_at record failed: {exc!r}")
    th["all_dead"] = False
    th["strikes"] = 0
    th["soft_strikes"] = 0
    th["suspect_since"] = ""
    th["soft_suspect_since"] = ""

    # 新队长就职：新开协作串 + 人类串发链接 + @强制续跑（禁止只在旧串挂名）
    inaug = inaugurate_successor(field, old, chosen, why)
    th["inaugurate"] = {
        "ok": inaug.get("ok"),
        "new_bc": (inaug.get("opened") or {}).get("thread_ts"),
        "new_link": (inaug.get("opened") or {}).get("link"),
        "human_channel": inaug.get("human_channel"),
        "wake": inaug.get("wake"),
    }
    th["wake"] = inaug.get("wake")
    log(f"inaugurate result origin={origin} {th['inaugurate']}")


def main() -> int:
    os.environ.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    lock_path = ROOT / "state" / "captain_succession.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_fh = open(lock_path, "a", encoding="utf-8")
    try:
        fcntl.flock(lock_fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        log("skip run: another captain_succession instance holds lock")
        return 0
    st = load_state()
    fields = active_fields()
    log(f"scan fields={len(fields)}")
    for f in fields:
        try:
            promote_field(f, st)
        except Exception as exc:
            log(f"error origin={f.get('origin_ts')}: {exc!r}")
    save_state(st)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
