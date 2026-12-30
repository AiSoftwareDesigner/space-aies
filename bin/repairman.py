#!/usr/bin/env python3
"""Repairman: alive roster + succession + open repair BC when a teammate dies mid-field."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(os.environ.get("OPENAB_HOME") or Path(__file__).resolve().parents[1])
sys.path.insert(0, str(Path(__file__).resolve().parent))

import backchannel as bc  # noqa: E402
import captains as cap  # noqa: E402
import captain_succession as cs  # noqa: E402

LOG = ROOT / "logs" / "repairman.log"
STATE = ROOT / "state" / "repairman.json"
ORDER_FILE = ROOT / "team" / "constitution" / "REPAIRMAN_ORDER"
ACTIVE_PHASES = {
    "awaiting_breakdown",
    "awaiting_supplements",
    "awaiting_inclusions",
    "awaiting_finalize",
    "dispatching",
}


def log(msg: str) -> None:
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a", encoding="utf-8") as fh:
        fh.write(time.strftime("%F %T ") + msg + "\n")


def load_state() -> dict:
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except Exception:
        return {"alive": [], "repairman": "", "jobs": {}, "history": []}


def save_state(st: dict) -> None:
    STATE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, STATE)


def repairman_order() -> list[str]:
    names: list[str] = []
    try:
        for line in ORDER_FILE.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            names.append(cap.ALIASES.get(line, line))
    except Exception:
        names = ["cursor", "antigravity", "chatgpt", "claude"]
    return names


def scan_alive() -> list[dict]:
    out = []
    seen = set()
    universe = []
    for n in repairman_order() + list(cap.succession_order()):
        n = cap.ALIASES.get(n, n)
        if n in seen:
            continue
        seen.add(n)
        universe.append(n)
    for name in universe:
        try:
            unit_ok = bool(cs.unit_active(name))
        except Exception:
            unit_ok = False
        try:
            sock_ok = bool(cs.socket_alive(name))
        except Exception:
            sock_ok = False
        auth_ok = False
        try:
            # token missing must NOT abort the whole repairman tick
            tok = ""
            try:
                tok = cs.token_for_bot(name) or ""
            except SystemExit:
                tok = ""
            except Exception:
                tok = ""
            if tok:
                auth_ok = bool(cs.slack_auth_ok(name))
        except SystemExit:
            auth_ok = False
        except Exception:
            auth_ok = False
        soft = bool(unit_ok and sock_ok)
        alive = bool(soft and auth_ok)
        out.append({
            "name": name,
            "uid": (cap.bot_ids() or {}).get(name, ""),
            "unit_ok": unit_ok,
            "socket_ok": sock_ok,
            "auth_ok": auth_ok,
            "alive": alive,
            "soft_alive": soft,
        })
    return out


def pick_repairman(alive_rows: list[dict], st: dict) -> str:
    hard = [r["name"] for r in alive_rows if r.get("alive")]
    soft = [r["name"] for r in alive_rows if r.get("soft_alive")]
    pool = hard or soft
    if not pool:
        return ""
    cur = st.get("repairman") or ""
    if cur in pool:
        return cur
    for name in repairman_order():
        if name in pool:
            return name
    return pool[0]


def bot_hard_dead(name: str) -> tuple[bool, str]:
    """Only unit/socket death counts for repair. Missing token while process up != dead."""
    try:
        unit_ok = bool(cs.unit_active(name))
    except Exception:
        unit_ok = False
    try:
        sock_ok = bool(cs.socket_alive(name))
    except Exception:
        sock_ok = False
    if not unit_ok:
        try:
            u = cs.unit_for(name)
            u_state = (cs.sh("systemctl", "--user", "is-active", u) or "").strip() if u else ""
            if u_state in ("activating", "reloading"):
                return False, f"unit_{u_state}"
        except Exception:
            pass
        return True, "unit_inactive"
    if not sock_ok:
        return True, "socket_down"
    # Process is up — do not open repair just because auth.test/token missing
    try:
        v = cs.captain_verdict("0", name)
        if v.get("hard_dead") and "token" not in str(v.get("why") or "").lower():
            # still respect real hard_dead from succession, except pure token gaps
            why = str(v.get("why") or "hard_dead")
            if "invalid_auth" in why or "token" in why:
                return False, f"soft:{why}"
            return True, why
    except SystemExit:
        return False, "token_missing_but_process_up"
    except Exception:
        pass
    return False, "ok"


def uid_to_name(uid: str) -> str:
    for name, u in (cap.bot_ids() or {}).items():
        if u == uid:
            return cap.ALIASES.get(name, name)
    return ""


def field_team_names(entry: dict) -> list[str]:
    try:
        uids = bc.effective_team_uids(entry, "")
    except Exception:
        uids = list(entry.get("team_uids") or [])
    names = []
    for uid in uids:
        n = uid_to_name(uid)
        if n:
            names.append(n)
    return names



def detect_roster(team_uids: list[str] | None = None) -> dict:
    """Detect-only health for a team (or full repairman universe). Does NOT open repair BC.

    Returns:
      alive_names / dead_names / soft_only / rows / team_uids_alive
    """
    rows = scan_alive()
    by_name = {r["name"]: r for r in rows}
    by_uid = {r.get("uid"): r for r in rows if r.get("uid")}
    wanted_names: list[str] = []
    if team_uids:
        for uid in team_uids:
            r = by_uid.get(uid)
            if r:
                wanted_names.append(r["name"])
            else:
                # unknown uid — keep as unresolved dead
                wanted_names.append(uid)
    else:
        wanted_names = [r["name"] for r in rows]

    alive, dead, soft_only = [], [], []
    detail = []
    for name in wanted_names:
        r = by_name.get(name)
        if not r:
            dead.append(name)
            detail.append({"name": name, "status": "unknown", "why": "not_in_scan"})
            continue
        hard, why = bot_hard_dead(name)
        status = "alive" if r.get("alive") else ("soft" if r.get("soft_alive") else "dead")
        if hard:
            status = "dead"
            why = why or "hard_dead"
        if status == "alive":
            alive.append(name)
        elif status == "soft":
            soft_only.append(name)
            # soft (process up, auth flaky) — treat as usable for continuation unless hard_dead
            if not hard:
                alive.append(name)
        else:
            dead.append(name)
        detail.append({
            "name": name,
            "uid": r.get("uid"),
            "status": status if not hard else "dead",
            "why": why,
            "unit_ok": r.get("unit_ok"),
            "socket_ok": r.get("socket_ok"),
            "auth_ok": r.get("auth_ok"),
        })
    # dedupe alive preserving order
    seen = set()
    alive_names = []
    for n in alive:
        if n not in seen:
            seen.add(n)
            alive_names.append(n)
    uids_alive = []
    for n in alive_names:
        uid = (by_name.get(n) or {}).get("uid") or ""
        if uid:
            uids_alive.append(uid)
    return {
        "alive_names": alive_names,
        "dead_names": list(dict.fromkeys(dead)),
        "soft_only": list(dict.fromkeys(soft_only)),
        "rows": detail,
        "team_uids_alive": uids_alive,
        "checked_at": time.strftime("%F %T"),
    }


def open_repair_job(entry: dict, dead_bot: str, repairman: str, why: str) -> dict:
    """Open a SIDE repair BC. Never impersonate captain / never copy main roster.

    Hard rules (2026-11-22):
    - Captain owns the main-field team and main BC. Repairman is a side worker.
    - Repair BC team_uids = repairman ONLY (optionally + designated captain for notify).
    - No instant_breakdown / no「当前团队成员为 @全员」— that inverted roles and made
      Cursor look like it was assembling a temp team as captain.
    - Cap concurrent open repair jobs (MAX_OPEN_REPAIR_JOBS).
    """
    origin = entry.get("origin_ts") or ""
    human_ch = ""
    try:
        data = bc.load() or {}
        d = (data.get("directories") or {}).get(origin) or {}
        if not d:
            d = (data.get("directories") or {}).get(str(origin).split(".", 1)[0]) or {}
        human_ch = d.get("origin_channel") or ""
    except Exception:
        human_ch = ""
    human_ch = human_ch or os.environ.get("HUMAN_CHANNEL", "C0EXAMPLE002")

    # Refuse role inversion: do not open repair-for-captain unless hard-dead unit.
    try:
        designated = (cap.designated(origin) or {}).get("name") or ""
    except Exception:
        designated = ""
    if designated and dead_bot == designated:
        hard, hard_why = bot_hard_dead(dead_bot)
        if not hard:
            log(f"REFUSE repair-for-captain {dead_bot}: soft impairment only ({why}); captain keeps main field")
            return {"opened": {}, "team_uids": [], "human_channel": human_ch, "refused": "captain_soft"}

    # Pure token/quota transients do not need a repair BC while process is up;
    # member_impairment causes (no_substantive_after_ / explicit_refusal / skeleton_incomplete / captain_rejected)
    # DO open a silent side repair BC (no human channel spam).
    soft_noise = (
        str(why or "").startswith("token_missing")
        or "quota" in str(why or "").lower()
    )
    if soft_noise:
        hard, hard_why = bot_hard_dead(dead_bot)
        if not hard:
            log(f"REFUSE soft-repair BC dead={dead_bot} why={why} (hard={hard_why}); no human spam")
            return {"opened": {}, "team_uids": [], "human_channel": human_ch, "refused": "soft_noise"}

    if dead_bot == repairman:
        log(f"REFUSE self-repair job dead={dead_bot}")
        return {"opened": {}, "team_uids": [], "human_channel": human_ch, "refused": "self"}

    # Cap storm: at most one open repair job per origin, and MAX globally.
    try:
        st = load_state()
        jobs = st.get("jobs") or {}
        open_jobs = [j for j in jobs.values() if j.get("status") == "open" and j.get("repair_bc")]
        if any(j.get("origin") == origin and j.get("dead") == dead_bot for j in open_jobs):
            log(f"skip duplicate open repair origin={origin} dead={dead_bot}")
            return {"opened": {}, "team_uids": [], "human_channel": human_ch, "refused": "duplicate"}
        max_open = int(os.environ.get("MAX_OPEN_REPAIR_JOBS", "2"))
        if len(open_jobs) >= max_open:
            log(f"REFUSE new repair: already {len(open_jobs)} open (max={max_open}); captain priority")
            return {"opened": {}, "team_uids": [], "human_channel": human_ch, "refused": "cap"}
    except Exception as exc:
        log(f"open-job cap check failed: {exc!r}")

    dead_uid = (cap.bot_ids() or {}).get(dead_bot, "")
    rep_uid = (cap.bot_ids() or {}).get(repairman, "")
    cap_uid = (cap.bot_ids() or {}).get(designated, "") if designated else ""
    # Repair roster = repairman only (+ captain uid for one-line notify, NOT a temp team).
    team_uids = [u for u in [rep_uid] if u]

    old_link = entry.get("link") or entry.get("thread_ts") or ""
    title = f"【修理工·{repairman}】修复 {dead_bot}（{why}）"[:80]
    seed_lines = [
        f"【修理工旁路·非队长场】bot `{dead_bot}` 不工作（`{why}`）。",
        f"原协作串：{old_link}",
        f"现任修理工：{repairman}（仅此人执行修理；禁止在本串召集临时全员团队）",
        f"现任队长：{designated or '(见 rules/CAPTAIN)'}——主场任务与主场 team_uids 仍由队长负责，本串不得抢班。",
        "修理工只做：1) 根因 2) 修复/热备/明确不可用 3) 在原协作串回报。",
        "禁止：开场拆分征集全员补充、议题式签字、把本串当成队长 BC。",
    ]
    if rep_uid:
        seed_lines.append(f"修理工：<@{rep_uid}>（只 @ 修理工本人）")
    if cap_uid and cap_uid != rep_uid:
        seed_lines.append(f"知会队长：<@{cap_uid}>（仅知会，不改主场编制）")
    seed = "\n".join(seed_lines)
    opened = bc.ensure_open(
        human_ch,
        origin,
        "交接",
        title,
        bot=repairman,
        force_new=True,
        human_text=seed,
        instant_breakdown=False,  # CRITICAL: no captain-style 拆分/全员征集
        team_uids=team_uids,
    ) or {}

    new_bc = opened.get("thread_ts") or ""
    new_link = opened.get("link") or ""
    if new_bc and rep_uid:
        brief = (
            f"<@{rep_uid}> 【修理工旁路】`{dead_bot}` 失联（`{why}`）。"
            f"你是修理工，不是队长。本修理会话：<{new_link}>。\n"
            f"独自排查修复；修好后回原协作串一行回报。禁止在本串 @ 全员组临时队、禁止开辩论/征集补充。"
        )
        try:
            # Prefer captain (or another alive) to wake repairman — never let optics say repairman captains.
            sender = designated if designated and designated != repairman else repairman
            for r in scan_alive():
                if r.get("soft_alive") and r["name"] == designated:
                    sender = designated
                    break
            cs.post_as(sender, (bc.load() or {}).get("channel_id") or "C0EXAMPLE001", brief, new_bc)
        except Exception as exc:
            log(f"wake repairman failed: {exc!r}")
        # 管理员：修理开场禁止往人类串发任何链接。只在 BC 内干活；
        # 人类若需旁路链接，只能出现在队长编号回执的「2)」里。
        log(f"repair opened silently (no human tip) dead={dead_bot} link={new_link}")
    return {"opened": opened, "team_uids": team_uids, "human_channel": human_ch}


def scan_fields_for_dead(st: dict, repairman: str) -> list[dict]:
    jobs = st.setdefault("jobs", {})
    actions: list[dict] = []
    try:
        fields = cs.active_fields()
    except Exception as exc:
        log(f"active_fields failed: {exc!r}")
        return actions
    seen_origins = set()
    for f in fields:
        origin = f.get("origin_ts") or ""
        if not origin or origin in seen_origins or "." not in str(origin):
            continue
        seen_origins.add(origin)
        phase = f.get("phase") or ""
        if phase not in ACTIVE_PHASES:
            continue
        entry = bc.lookup(origin) or {}
        if not entry:
            continue
        names = field_team_names(entry)
        if not names and not bc.load_thread_team_lock("", origin) and hasattr(bc, "leishen_uids"):
            for uid in bc.leishen_uids():
                n = uid_to_name(uid)
                if n:
                    names.append(n)
        local_universe = {r["name"] for r in (st.get("alive") or []) if r.get("name")}
        for dead in names:
            if dead == repairman:
                continue
            if local_universe and dead not in local_universe:
                continue
            hard, why = bot_hard_dead(dead)
            if not hard:
                continue
            key = f"{origin}|{dead}"
            job = jobs.get(key) or {}
            if job.get("status") == "open" and job.get("repair_bc"):
                continue
            if not repairman:
                log(f"dead {dead} but no repairman alive")
                continue
            log(f"OPEN repair origin={origin} dead={dead} why={why} repairman={repairman}")
            result = open_repair_job(entry, dead, repairman, why)
            opened_ts = (result.get("opened") or {}).get("thread_ts")
            if opened_ts:
                jobs[key] = {
                    "status": "open",
                    "origin": origin,
                    "dead": dead,
                    "why": why,
                    "repairman": repairman,
                    "repair_bc": opened_ts,
                    "repair_link": (result.get("opened") or {}).get("link"),
                    "opened_at": time.strftime("%F %T"),
                }
                actions.append(jobs[key])
                return actions
    return actions


def _ensure_captain_succession_guard() -> None:
    """Self-heal captain-succession.timer and run captain_succession if state went stale (>150s)."""
    try:
        en = subprocess.run(
            ["systemctl", "--user", "is-enabled", "captain-succession.timer"],
            capture_output=True, text=True, timeout=10,
        ).stdout.strip()
        if en in ("enabled", "linked"):
            act = subprocess.run(
                ["systemctl", "--user", "is-active", "captain-succession.timer"],
                capture_output=True, text=True, timeout=10,
            ).stdout.strip()
            if act != "active":
                subprocess.run(
                    ["systemctl", "--user", "start", "captain-succession.timer"],
                    capture_output=True, text=True, timeout=15,
                )
                log(f"restarted captain-succession.timer (was {act or 'inactive'})")
    except Exception as exc:
        log(f"captain-succession.timer check failed: {exc!r}")
    try:
        cs_state = ROOT / "state" / "captain_succession.json"
        stale = (not cs_state.exists()) or (time.time() - cs_state.stat().st_mtime > 150)
        if stale:
            import captain_succession as cs
            cs.main()
            log("ran captain_succession.main() fallback (state stale)")
    except Exception as exc:
        log(f"captain_succession fallback failed: {exc!r}")


def main() -> int:
    os.environ.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    st = load_state()
    try:
        alive_rows = scan_alive()
    except SystemExit as exc:
        log(f"scan_alive aborted: {exc}")
        alive_rows = []
    st["alive"] = alive_rows
    st["alive_names"] = [r["name"] for r in alive_rows if r.get("soft_alive")]
    st["checked_at"] = time.strftime("%F %T")

    prev = st.get("repairman") or ""
    rep = pick_repairman(alive_rows, st)
    if rep and rep != prev:
        log(f"repairman succession: {prev or '-'} -> {rep}")
        st.setdefault("history", []).append({
            "at": time.strftime("%F %T"),
            "from": prev,
            "to": rep,
            "reason": "alive_pick",
        })
    st["repairman"] = rep

    if not st["alive_names"]:
        log("ALL_DEAD: no soft-alive bots; cannot repair")
        _ensure_captain_succession_guard()
        save_state(st)
        return 0

    actions = scan_fields_for_dead(st, rep)
    st["last_actions"] = actions

    # Member impairment: canned/no-substantive replies → kick + reassign + repair
    try:
        import member_impairment as mi
        mi_actions = []
        # run impairment scan inside same timer tick
        code = mi.main()
        st_mi = mi.load_state()
        mi_actions = st_mi.get("last_actions") or []
        st["member_impairment_actions"] = mi_actions
        if mi_actions:
            log(f"member_impairment actions={len(mi_actions)}")
    except Exception as exc:
        log(f"member_impairment failed: {exc!r}")

    # Ensure captain succession stays alive even if systemd timer drops
    _ensure_captain_succession_guard()
    save_state(st)
    log(f"ok repairman={rep} alive={st['alive_names']} actions={len(actions)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
