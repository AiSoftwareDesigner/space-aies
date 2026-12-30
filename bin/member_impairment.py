#!/usr/bin/env python3
"""Detect stuck/canned member replies during BC collab; kick + reassign + trigger repairman.

管理员 2026-11-22：队长反复 @ 同一人却只有固定失败回执/无实质内容时，不得死等。
应把该成员移出本场 team_uids，把活改派给其余存活成员，并触发修理工旁路修复。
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

import acp_common as ac  # noqa: E402
import backchannel as bc  # noqa: E402
import captains as cap  # noqa: E402
import captain_succession as cs  # noqa: E402
import bc_substantive as bcs  # noqa: E402

LOG = ROOT / "logs" / "member_impairment.log"
STATE = ROOT / "state" / "member_impairment.json"

# Consecutive failed captain-pings before kick
FAIL_STRIKES = int(os.environ.get("MEMBER_IMPAIR_STRIKES", "3"))
# Lower threshold for explicit refusals (e.g. "理解不了、帮不上忙")
REFUSAL_STRIKES = int(os.environ.get("MEMBER_REFUSAL_STRIKES", "2"))
# Only look at pings at least this old (seconds) — give silent member time to answer
PING_GRACE_SEC = int(os.environ.get("MEMBER_IMPAIR_GRACE", "90"))
# Lookback window (seconds) for recently closed/takeover fields
TAKEOVER_LOOKBACK_SEC = int(os.environ.get("MEMBER_TAKEOVER_LOOKBACK", "7200"))
MAX_CHASES_PER_MEMBER = int(os.environ.get("MEMBER_MAX_CHASES", "2"))
MAX_KICKS_PER_FIELD = int(os.environ.get("MEMBER_MAX_KICKS", "2"))
MAX_FIELD_AGE_SEC = int(os.environ.get("MEMBER_MAX_FIELD_AGE_SEC", "21600"))
ACTIVE_PHASES = {
    "awaiting_breakdown",
    "awaiting_supplements",
    "awaiting_inclusions",
    "awaiting_finalize",
    "dispatching",
}

NOISE_RE = re.compile(
    r"收到，正在处理|进度见下方|hourglass|还在处理|读取失败|Request Timeout|执行异常|"
    r"本场辩论 bot 协作串|本场分工 bot 协作串|跟进（第一次）|跟进："
)
CANNED_RE = re.compile(
    r"not eligible for Antigravity|not currently available in your location|"
    r"地区资格|无可选账号|EGRESS_HARD_FAIL|共享出口|请过一两分钟在本线程再 @ 我一次|"
    r"请在本线程再 @ 我一次|请换个说法或稍后|模型容量紧张|网络暂不可用|"
    r"模型调用挂死|这一轮已停止|这一轮的模型调用挂死|（没有文字回复）|"
    r"Individual quota reached|RESOURCE_EXHAUSTED|invalid_grant|"
    r"当前出口地区资格未通过|正在切换账号|预备尝试|健康账号均在服务其他线程|"
    r"禁止连环\s*@|占用中，不抢占|本轮跳过",
    re.I,
)
REFUSAL_RE = re.compile(
    r"理解不了|帮不上忙|帮不了|爱莫能助|无法理解|无法完成|做不到|无能为力|"
    r"抱歉[，,]?\s*我无法|拒绝参与|无法提供实质|"
    r"cannot understand|can't understand|unable to help|cannot help|can't help|"
    r"cannot assist|verstehe nicht|kann.*nicht helfen|nicht verstehen",
    re.I,
)
INCOMPLETE_RE = re.compile(
    r"尚未完成逐行|尚未完成.*审查|仅.*源码骨架|只交了.*骨架|只是骨架|"
    r"不满足.*子任务|未完成实质|待后续逐行|暂未完成.*排查",
    re.I,
)
CAPTAIN_REJECT_RE = re.compile(
    r"逐条评估[:：]\s*不纳入|不计入有效签字|记为拒绝参与|零实质产出|"
    r"只交了.*骨架|不满足任一子任务|连续.*明确拒绝|全程未回复",
    re.I,
)
TAKEOVER_RE = re.compile(
    r"团队已功能性失效|队长单人接管|有效签字\s*0\s*人?"
)
PING_RE = re.compile(
    r"补充|没问题|催|请.*回复|请.*补充|请对照|征求|改派|接手|评审|审核|观点|定稿",
)
MENTION_RE = re.compile(r"<@([UW][A-Z0-9]+)(?:\|[^>]*)?>")


def log(msg: str) -> None:
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a", encoding="utf-8") as fh:
        fh.write(time.strftime("%F %T ") + msg + "\n")


def load_state() -> dict:
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except Exception:
        return {"fields": {}, "impaired": {}}


def save_state(st: dict) -> None:
    STATE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, STATE)


def uid_to_name(uid: str) -> str:
    for name, u in (cap.bot_ids() or {}).items():
        if u == uid:
            return cap.ALIASES.get(name, name)
    return uid


def name_to_uid(name: str) -> str:
    return (cap.bot_ids() or {}).get(cap.ALIASES.get(name, name), "")


def is_explicit_refusal(text: str) -> bool:
    cleaned = (text or "").strip()
    if not cleaned:
        return False
    if REFUSAL_RE.search(cleaned) and len(cleaned) < 400:
        return True
    return False


def is_skeleton_or_incomplete(text: str) -> bool:
    cleaned = (text or "").strip()
    if not cleaned:
        return False
    return bool(INCOMPLETE_RE.search(cleaned))


def is_canned_or_empty(text: str) -> bool:
    cleaned = (text or "").strip()
    if not cleaned:
        return True
    if cleaned in {"（没有文字回复）", ".", "·", "…", "收到", "好的", "ok", "OK"}:
        return True
    if is_explicit_refusal(cleaned) or is_skeleton_or_incomplete(cleaned):
        return True
    # Member deliverable markers win even if later lines look noisy
    if bcs.has_member_marker(cleaned):
        return False
    # Adapter fixed strings / egress recycle — not deliverables
    if bcs.is_system_or_adapter_noise(cleaned):
        return True
    for v in (getattr(ac, "FRIENDLY", {}) or {}).values():
        if cleaned.startswith(str(v)[:24]) or str(v)[:40] in cleaned:
            return True
    to = str(getattr(ac, "TIMEOUT_TEXT", "") or "")
    if to and (cleaned.startswith(to[:20]) or cleaned.startswith("⏱")):
        return True
    if cleaned.startswith(("⏳ 还在处理", "♻️ 上下文已满", "这一轮超时", "这一轮失败", "网络或服务暂时不可用")):
        return True
    if NOISE_RE.search(cleaned):
        return True
    if CANNED_RE.search(cleaned):
        return True
    # Very short non-supplement
    if len(cleaned) < 20 and not bcs.has_member_marker(cleaned):
        return True
    return False


def is_substantive(text: str) -> bool:
    """Use shared denoise helper so icon/bold/blank-prefix supplements count."""
    cleaned = (text or "").strip()
    if not cleaned:
        return False
    if is_explicit_refusal(cleaned) or is_skeleton_or_incomplete(cleaned):
        return False
    if bcs.has_member_marker(cleaned) and not bcs.is_captain_process(cleaned):
        return True
    if is_canned_or_empty(cleaned):
        return False
    return bcs.is_member_substantive(cleaned)


def fetch_replies(bc_ts: str, token: str, channel: str) -> list[dict]:
    try:
        r = ac.slack_api(
            token,
            "conversations.replies",
            {"channel": channel, "ts": bc_ts, "limit": 200},
            get=True,
        )
        return list(r.get("messages") or [])
    except Exception as exc:
        log(f"replies failed {bc_ts}: {exc!r}")
        return []


def _captain_rejected_member(timeline: list[dict], member_uid: str, member_name: str) -> float:
    """Return latest timestamp where captain/thread explicitly rejected member's output."""
    reject_ts = 0.0
    name_low = (member_name or "").lower()
    for m in timeline:
        if m["user"] == member_uid:
            continue
        txt = m["text"]
        if not CAPTAIN_REJECT_RE.search(txt):
            continue
        # Per-message @mention rejection (e.g. "完成 @gemini-web1-leishen / 逐条评估：不纳入")
        if member_uid in MENTION_RE.findall(txt):
            reject_ts = max(reject_ts, m["tsf"])
            continue
        # Line-level bullet rejection (e.g. "- chatgptweb: 只交了四部分源码骨架...")
        if name_low:
            for line in txt.splitlines():
                ll = line.lower()
                if name_low in ll and CAPTAIN_REJECT_RE.search(line):
                    reject_ts = max(reject_ts, m["tsf"])
    return reject_ts


def analyze_member(msgs: list[dict], member_uid: str, now: float, member_name: str = "") -> dict:
    """Count consecutive failed pings aimed at member_uid with no substantive reply."""
    timeline = []
    for m in msgs:
        ts = str(m.get("ts") or "")
        try:
            tsf = float(ts)
        except ValueError:
            continue
        timeline.append({
            "ts": ts,
            "tsf": tsf,
            "user": m.get("user") or "",
            "text": (m.get("text") or "").strip(),
            "bot_id": (m.get("bot_id") or ""),
        })
    if not timeline:
        return {
            "failed_pings": 0,
            "consecutive_failed": 0,
            "refusal_count": 0,
            "captain_rejected": False,
            "substantive_ever": False,
            "pings": 0,
            "samples": [],
        }

    pings = []
    for m in timeline:
        if m["user"] == member_uid:
            continue
        if member_uid not in MENTION_RE.findall(m["text"]):
            continue
        if PING_RE.search(m["text"]) or len(m["text"]) < 500:
            pings.append(m)

    captain_reject_ts = _captain_rejected_member(timeline, member_uid, member_name)
    last_substantive_ts = 0.0
    for m in timeline:
        if m["user"] == member_uid and m["tsf"] > captain_reject_ts and is_substantive(m["text"]):
            last_substantive_ts = max(last_substantive_ts, m["tsf"])

    failed = []
    ready_pings = []
    for i, ping in enumerate(pings):
        start = ping["tsf"]
        end = pings[i + 1]["tsf"] if i + 1 < len(pings) else now + 1
        replies = [
            m for m in timeline
            if m["user"] == member_uid and start < m["tsf"] < end
        ]
        # Only wait for grace if member hasn't replied yet; if they already replied with refusal/canned, count immediately.
        if now - ping["tsf"] < PING_GRACE_SEC and not replies:
            continue
        ready_pings.append((ping, replies))
        if any(m["tsf"] > captain_reject_ts and is_substantive(m["text"]) for m in replies):
            continue
        if last_substantive_ts > start:
            continue
        sample = (replies[-1]["text"][:120] if replies else "(no reply)")
        is_refusal = any(is_explicit_refusal(m["text"]) for m in replies)
        failed.append({
            "ping_ts": ping["ts"],
            "sample": sample,
            "n_replies": len(replies),
            "is_refusal": is_refusal,
        })

    consec = 0
    refusal_count = 0
    for i in range(len(ready_pings) - 1, -1, -1):
        ping, replies = ready_pings[i]
        start = ping["tsf"]
        if any(m["tsf"] > captain_reject_ts and is_substantive(m["text"]) for m in replies) or last_substantive_ts > start:
            break
        consec += 1
        if any(is_explicit_refusal(m["text"]) for m in replies):
            refusal_count += 1

    return {
        "failed_pings": len(failed),
        "consecutive_failed": consec,
        "refusal_count": refusal_count,
        "captain_rejected": captain_reject_ts > 0,
        "substantive_ever": last_substantive_ts > 0,
        "pings": len(pings),
        "samples": [f["sample"] for f in failed[-3:]],
    }


def kick_and_reassign(entry: dict, dead_uid: str, why: str, analysis: dict) -> dict:
    """Remove member from team_uids, announce, trigger repairman, ping remaining."""
    data = bc.load()
    origin = entry.get("origin_ts") or ""
    bc_ts = entry.get("thread_ts") or ""
    channel = data.get("channel_id") or "C0EXAMPLE001"
    dead_name = uid_to_name(dead_uid)
    # Never soft-kick the designated captain — that inverts roles and stalls the main field.
    try:
        des = (cap.designated(origin) or {}).get("name") or ""
        if des and dead_name == des:
            log(f"REFUSE kick captain {dead_name} on soft impairment; captain keeps seat")
            return {"ok": False, "refused": "captain", "new_team": list(entry.get("team_uids") or [])}
    except Exception as exc:
        log(f"captain kick guard failed: {exc!r}")

    # Update entry team_uids
    team = list(entry.get("team_uids") or [])
    if not team:
        try:
            team = bc.effective_team_uids(entry, "")
        except Exception:
            team = []
    new_team = [u for u in team if u and u != dead_uid]
    entry["team_uids"] = new_team
    impaired = list(entry.get("impaired") or [])
    impaired.append({
        "uid": dead_uid,
        "name": dead_name,
        "why": why,
        "at": time.strftime("%F %T"),
        "consecutive_failed": analysis.get("consecutive_failed"),
        "samples": analysis.get("samples") or [],
    })
    entry["impaired"] = impaired[-10:]

    # Persist into backchannel store (scan all keys so composite keys like origin:msg_ts are updated too)
    threads = data.setdefault("threads", {})
    for items in threads.values():
        if not isinstance(items, list):
            continue
        for it in items:
            if isinstance(it, dict) and it.get("thread_ts") == bc_ts:
                it["team_uids"] = new_team
                it["impaired"] = entry["impaired"]
    bc.save(data)

    # Captain token for posting
    captain = ""
    try:
        rec = cap.designated(origin) or {}
        captain = rec.get("name") or entry.get("by") or "cursor"
    except Exception:
        captain = entry.get("by") or "cursor"
    tok = ""
    try:
        tok = cs.token_for_bot(captain) or bc.token_for(captain)
    except Exception:
        tok = bc.token_for(captain)

    remain_mentions = " ".join(f"<@{u}>" for u in new_team)
    body = (
        f"【成员失能·踢出改派】<@{dead_uid}>（{dead_name}）连续 "
        f"{analysis.get('consecutive_failed')} 次被催促仍无实质回复"
        f"（多为固定失败回执/空回）。\n"
        f"样本：{'; | '.join((analysis.get('samples') or ['(none)'])[:2])}\n"
        f"已移出本场 team_uids。本场按少一人继续。\n"
        f"请其余成员 {remain_mentions or '(无剩余成员)'} 立刻接手其未完成项"
        f"（补充 / 审核 / 派活），禁止再死等 <@{dead_uid}>。\n"
        f"已触发修理工旁路修复 {dead_name}。"
    )
    posted = False
    try:
        r = ac.slack_api(
            tok,
            "chat.postMessage",
            {"channel": channel, "thread_ts": bc_ts, "text": body, "unfurl_links": False},
        )
        posted = bool(r.get("ok"))
    except Exception as exc:
        log(f"kick announce failed: {exc!r}")
        # fallback via cs.post_as
        try:
            posted = cs.post_as(captain, channel, body, bc_ts)
        except Exception as exc2:
            log(f"kick announce post_as failed: {exc2!r}")

    # Trigger repairman open job
    repair = {}
    try:
        import repairman as rm
        st = rm.load_state()
        rep = st.get("repairman") or rm.pick_repairman(rm.scan_alive(), st)
        if rep:
            repair = rm.open_repair_job(entry, dead_name, rep, why)
            key = f"{origin}|{dead_name}"
            jobs = st.setdefault("jobs", {})
            jobs[key] = {
                "status": "open",
                "origin": origin,
                "dead": dead_name,
                "why": why,
                "repairman": rep,
                "repair_bc": (repair.get("opened") or {}).get("thread_ts"),
                "repair_link": (repair.get("opened") or {}).get("link"),
                "opened_at": time.strftime("%F %T"),
                "source": "member_impairment",
            }
            st["repairman"] = rep
            rm.save_state(st)
    except Exception as exc:
        log(f"trigger repairman failed: {exc!r}")

    # Ledger
    try:
        stem = str(origin).split(".", 1)[0]
        path = ROOT / "workspace" / f"COLLAB_{stem}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(
                f"\n## 成员失能踢出 {time.strftime('%F %T')}\n"
                f"- dead: {dead_name} ({dead_uid})\n"
                f"- why: {why}\n"
                f"- remaining: {new_team}\n"
                f"- repair: {(repair.get('opened') or {}).get('link')}\n"
            )
    except Exception:
        pass

    return {
        "ok": True,
        "posted": posted,
        "new_team": new_team,
        "repair": {
            "bc": (repair.get("opened") or {}).get("thread_ts"),
            "link": (repair.get("opened") or {}).get("link"),
        },
    }


def post_captain_chase(entry: dict, member_uid: str, strike: int, reason: str) -> bool:
    """Captain actively chases a silent or timed-out member in BC."""
    data = bc.load()
    channel = data.get("channel_id") or "C0EXAMPLE001"
    bc_ts = entry.get("thread_ts") or ""
    origin = entry.get("origin_ts") or ""
    member_name = uid_to_name(member_uid)
    
    captain = ""
    try:
        rec = cap.designated(origin) or {}
        captain = rec.get("name") or entry.get("by") or "antigravity"
    except Exception:
        captain = entry.get("by") or "antigravity"
    tok = ""
    try:
        tok = cs.token_for_bot(captain) or bc.token_for(captain)
    except Exception:
        tok = bc.token_for(captain)

    sample_note = f"（此前状态：`{reason[:80]}`）" if reason and reason != "(no reply)" else "（此前未收到任何实质回复）"
    body = (
        f"<@{member_uid}> 【队长追问·催办】（第 {strike} 次追问）针对本场拆分子任务，"
        f"尚未收到你的实质补充意见或「没问题」{sample_note}。\n"
        f"请立即按拆分清单回复「补充：…」或「没问题」！"
    )
    posted = False
    try:
        r = ac.slack_api(
            tok,
            "chat.postMessage",
            {"channel": channel, "thread_ts": bc_ts, "text": body, "unfurl_links": False},
        )
        posted = bool(r.get("ok"))
        if posted:
            log(f"CHASE posted: origin={origin} bc={bc_ts} target={member_name} strike={strike}")
    except Exception as exc:
        log(f"CHASE post failed: {exc!r}")
        try:
            posted = cs.post_as(captain, channel, body, bc_ts)
        except Exception as exc2:
            log(f"CHASE post_as failed: {exc2!r}")
    return posted


def scan_field(entry: dict, st: dict) -> list[dict]:
    actions = []
    origin = entry.get("origin_ts") or ""
    bc_ts = entry.get("thread_ts") or ""
    phase = entry.get("phase") or ""
    title = str(entry.get("title") or "")
    # Repair BCs are side-quests; never run captain-style kick/reassign inside them.
    if "修理工" in title or title.startswith("【修理工"):
        return actions
    if phase not in ACTIVE_PHASES or not bc_ts:
        return actions
    now_chk = time.time()
    created_f = float(entry.get("created_at") or (str(bc_ts).split(".", 1)[0] if str(bc_ts).split(".", 1)[0].isdigit() else 0) or 0)
    if created_f and MAX_FIELD_AGE_SEC > 0 and (now_chk - created_f) > MAX_FIELD_AGE_SEC:
        return actions
    field_pre = st.setdefault("fields", {}).setdefault(bc_ts, {"members": {}})
    cur_kicks = int(field_pre.get("kick_count") or len(entry.get("impaired") or []))
    if MAX_KICKS_PER_FIELD > 0 and cur_kicks >= MAX_KICKS_PER_FIELD:
        log(f"SKIP_KICK_CAP bc={bc_ts} kick_count={cur_kicks}")
        return actions
    already = {x.get("uid") for x in (entry.get("impaired") or [])}
    team = list(entry.get("team_uids") or [])
    if not team:
        try:
            team = bc.effective_team_uids(entry, "")
        except Exception:
            team = []
    if not team:
        return actions

    data = bc.load()
    channel = data.get("channel_id") or "C0EXAMPLE001"
    token = ""
    try:
        token = bc.token_for(entry.get("by") or "cursor")
    except Exception:
        token = ""
    if not token:
        try:
            token = cs.token_for_bot("cursor")
        except Exception:
            return actions

    msgs = fetch_replies(bc_ts, token, channel)
    if not msgs:
        return actions
    now = time.time()
    field_st = st.setdefault("fields", {}).setdefault(bc_ts, {"members": {}})

    impaired_st = st.setdefault("impaired", {})
    for uid in team:
        if uid in already or f"{bc_ts}|{uid}" in impaired_st:
            continue
        name = uid_to_name(uid)
        # Don't kick soft-alive-missing-token web bots that were never pinged
        analysis = analyze_member(msgs, uid, now, member_name=name)
        field_st["members"][uid] = {
            "name": name,
            "analysis": analysis,
            "checked_at": time.strftime("%F %T"),
        }
        consec = int(analysis.get("consecutive_failed") or 0)
        refusals = int(analysis.get("refusal_count") or 0)
        cap_rej = bool(analysis.get("captain_rejected"))
        if consec <= 0 and not cap_rej:
            continue
        if analysis.get("substantive_ever"):
            continue

        should_kick = (
            cap_rej
            or refusals >= REFUSAL_STRIKES
            or (consec >= FAIL_STRIKES and int(analysis.get("pings") or 0) >= FAIL_STRIKES)
        )
        if not should_kick:
            last_chase = field_st.get(f"chase_{uid}") or 0
            chase_counts = field_st.setdefault("chase_counts", {})
            c_cnt = int(chase_counts.get(uid) or 0)
            if c_cnt >= MAX_CHASES_PER_MEMBER:
                continue
            if consec > 0 and now - float(last_chase) >= PING_GRACE_SEC:
                sample = (analysis.get("samples") or ["(no reply)"])[-1]
                if post_captain_chase(entry, uid, consec, sample):
                    field_st[f"chase_{uid}"] = now
                    chase_counts[uid] = c_cnt + 1
                    actions.append({"action": "chase", "uid": uid, "strike": consec, "target": name})
            continue

        if cap_rej:
            why = f"captain_rejected_after_{consec}_pings"
        elif refusals >= REFUSAL_STRIKES:
            why = f"explicit_refusal_after_{refusals}_pings"
        else:
            why = f"no_substantive_after_{consec}_pings"
        log(f"IMPAIR origin={origin} bc={bc_ts} uid={uid} name={name} {why} samples={analysis.get('samples')}")
        result = kick_and_reassign(entry, uid, why, analysis)
        field_st["kick_count"] = int(field_st.get("kick_count") or 0) + 1
        rec_imp = {
            "at": time.strftime("%F %T"),
            "name": name,
            "why": why,
            "bc_ts": bc_ts,
            "result": result,
        }
        impaired_st[f"{bc_ts}|{uid}"] = rec_imp
        impaired_st[f"{origin}|{uid}"] = rec_imp
        actions.append({"uid": uid, "name": name, "why": why, "result": result})
        # one kick per field per tick
        break
    return actions


def scan_recent_takeover_fields(st: dict) -> list[dict]:
    """Catch recently closed/takeover fields where captain declared team failure."""
    actions = []
    data = bc.load() or {}
    channel = data.get("channel_id") or "C0EXAMPLE001"
    now = time.time()
    seen_bc = set()
    for origin_key, items in (data.get("threads") or {}).items():
        if not isinstance(items, list):
            continue
        for entry in items:
            bc_ts = entry.get("thread_ts") or ""
            origin = entry.get("origin_ts") or str(origin_key)
            phase = entry.get("phase") or ""
            title = str(entry.get("title") or "")
            if not bc_ts or bc_ts in seen_bc or "." not in str(origin):
                continue
            seen_bc.add(bc_ts)
            if "修理工" in title or title.startswith("【修理工"):
                continue
            if phase in ACTIVE_PHASES:
                continue
            updated_at = float(entry.get("updated_at") or entry.get("created_at") or 0)
            if updated_at <= 0 or (now - updated_at) > TAKEOVER_LOOKBACK_SEC:
                continue
            token = ""
            try:
                token = bc.token_for(entry.get("by") or "cursor")
            except Exception:
                token = ""
            if not token:
                try:
                    token = cs.token_for_bot("cursor")
                except Exception:
                    continue
            msgs = fetch_replies(bc_ts, token, channel)
            if not msgs:
                continue
            has_takeover = any(TAKEOVER_RE.search((m.get("text") or "")) for m in msgs)
            if not has_takeover:
                continue
            already = {x.get("uid") for x in (entry.get("impaired") or [])}
            impaired_st = st.setdefault("impaired", {})
            team = list(entry.get("team_uids") or [])
            if not team:
                try:
                    team = bc.effective_team_uids(entry, "")
                except Exception:
                    team = []
            try:
                des = (cap.designated(origin) or {}).get("name") or ""
            except Exception:
                des = ""
            for uid in team:
                if uid in already or f"{origin}|{uid}" in impaired_st:
                    continue
                name = uid_to_name(uid)
                if des and name == des:
                    continue
                analysis = analyze_member(msgs, uid, now, member_name=name)
                if analysis.get("substantive_ever"):
                    continue
                if not (
                    analysis.get("captain_rejected")
                    or int(analysis.get("refusal_count") or 0) >= 1
                    or int(analysis.get("consecutive_failed") or 0) >= REFUSAL_STRIKES
                ):
                    continue
                why = (
                    "takeover_captain_rejected"
                    if analysis.get("captain_rejected")
                    else "takeover_explicit_refusal"
                    if int(analysis.get("refusal_count") or 0) >= 1
                    else f"takeover_no_substantive_{analysis.get('consecutive_failed')}"
                )
                try:
                    import repairman as rm
                    rm_st = rm.load_state()
                    rep = rm_st.get("repairman") or rm.pick_repairman(rm.scan_alive(), rm_st)
                    if rep:
                        repair = rm.open_repair_job(entry, name, rep, why)
                        opened_ts = (repair.get("opened") or {}).get("thread_ts")
                        if opened_ts:
                            rm_st.setdefault("jobs", {})[f"{origin}|{name}"] = {
                                "status": "open",
                                "origin": origin,
                                "dead": name,
                                "why": why,
                                "repairman": rep,
                                "repair_bc": opened_ts,
                                "repair_link": (repair.get("opened") or {}).get("link"),
                                "opened_at": time.strftime("%F %T"),
                                "source": "takeover_postmortem",
                            }
                            rm_st["repairman"] = rep
                            rm.save_state(rm_st)
                        impaired_st[f"{origin}|{uid}"] = {
                            "at": time.strftime("%F %T"),
                            "name": name,
                            "why": why,
                            "repair_bc": opened_ts,
                        }
                        actions.append({"action": "takeover_repair", "uid": uid, "name": name, "why": why, "repair_bc": opened_ts})
                        log(f"TAKEOVER_REPAIR origin={origin} bc={bc_ts} name={name} why={why} repair_bc={opened_ts}")
                except Exception as exc:
                    log(f"takeover repairman failed {name}: {exc!r}")
    return actions


def main() -> int:
    os.environ.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    st = load_state()
    actions_all = []
    try:
        fields = cs.active_fields()
    except Exception as exc:
        log(f"active_fields failed: {exc!r}")
        fields = []
    seen = set()
    for f in fields:
        origin = f.get("origin_ts") or ""
        bc_ts = f.get("bc_ts") or ""
        if not origin or "." not in str(origin) or bc_ts in seen:
            continue
        seen.add(bc_ts)
        entry = bc.lookup(origin) or bc.lookup(bc_ts) or {}
        if not entry:
            continue
        # prefer latest entry matching bc_ts
        if entry.get("thread_ts") and entry.get("thread_ts") != bc_ts:
            # find exact across all keys (including composite origin:msg_ts keys)
            data = bc.load()
            found_exact = None
            for items in (data.get("threads") or {}).values():
                if not isinstance(items, list):
                    continue
                for it in items:
                    if isinstance(it, dict) and it.get("thread_ts") == bc_ts:
                        found_exact = it
                        break
                if found_exact is not None:
                    entry = found_exact
                    break
        entry.setdefault("origin_ts", origin)
        entry.setdefault("thread_ts", bc_ts)
        entry.setdefault("phase", f.get("phase"))
        try:
            actions_all.extend(scan_field(entry, st))
        except Exception as exc:
            log(f"scan_field failed {bc_ts}: {exc!r}")
    try:
        actions_all.extend(scan_recent_takeover_fields(st))
    except Exception as exc:
        log(f"scan_recent_takeover_fields failed: {exc!r}")
    st["last_actions"] = actions_all
    st["checked_at"] = time.strftime("%F %T")
    save_state(st)
    log(f"ok actions={len(actions_all)} fields={len(seen)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
