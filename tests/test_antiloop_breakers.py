"""Offline regression tests for anti-loop and anti-debate circuit breakers."""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))

import acp_common as ac  # noqa: E402
import backchannel as bc  # noqa: E402
import member_impairment as mi  # noqa: E402
import progress_bar as pb  # noqa: E402


def test_progress_bar_wake_does_not_reset_on_silent_activity_and_caps_total(tmp_path, monkeypatch):
    ws, state = tmp_path / "ws", tmp_path / "state"
    ws.mkdir()
    state.mkdir()
    monkeypatch.setattr(pb, "WS", ws)
    monkeypatch.setattr(pb, "STATE", state)
    monkeypatch.setattr(pb, "MAX_WAKES", 2)
    monkeypatch.setattr(pb, "MAX_TOTAL_WAKES", 2)
    monkeypatch.setattr(pb, "WAKE_COOLDOWN", 0)
    monkeypatch.setattr(pb, "STALL", 60)
    monkeypatch.setattr(pb, "NO_HUMAN_PAUSE_SEC", 99999999)
    monkeypatch.setattr(pb, "handover", lambda ts, st, now, api: False)
    monkeypatch.setattr(pb, "captain_token", lambda ts: ("cursor", "tok"))
    monkeypatch.setattr(pb, "captain_live", lambda ts, bot: (False, 0.0))
    monkeypatch.setattr(pb, "captain_absent", lambda ts, bot: "")
    monkeypatch.setattr(pb, "sub_progress", lambda plan, st, now: ({}, 0.0))
    monkeypatch.setattr(pb, "thread_title", lambda ts, st, api: ("", False))
    monkeypatch.setattr(pb, "buried", lambda st, now, api: "")
    monkeypatch.setattr(pb.captains, "bot_ids", lambda: {"cursor": "UCUR", "claude": "UCL"})
    monkeypatch.setattr(pb.captains, "bots", lambda: [
        {"name": "cursor", "token": "cursor", "display": "Cursor"},
        {"name": "claude", "token": "claude", "display": "Claude"},
    ])
    monkeypatch.setattr(pb.captains, "_token", lambda p: "tok")

    ts = "1795000001.1"
    pf = ws / f"PROGRESS_{ts}.json"
    pf.write_text(json.dumps({
        "channel": "C1",
        "title": "普通进行中任务",
        "steps": [{"name": "继续核对脚本", "status": "doing"}],
    }), encoding="utf-8")

    now0 = 1795000500.0
    (state / f"activity_{ts}.json").write_text(json.dumps({"at": now0 - 120, "events": []}), encoding="utf-8")
    (state / f"{ts}.json").write_text(json.dumps({"bot": "cursor", "channel": "C1", "msg_ts": "9.1", "started": now0 - 200}), encoding="utf-8")

    wakes_sent = []
    def api(token, method, payload, get=False):
        if get:
            return {"ok": True, "messages": [{"ts": str(now0 - 300), "user": "UHUMAN", "text": "开始干活"}]}
        if method == "chat.postMessage" and "进度条检测到本线程队长已停" in str(payload.get("text") or ""):
            wakes_sent.append(payload)
        return {"ok": True, "ts": "11.22"}

    pb.step(pf, now0, api)
    assert len(wakes_sent) == 1

    # Simulate the silent wake turn updating activity 15s later (the exact loop trigger!)
    (state / f"activity_{ts}.json").write_text(json.dumps({"at": now0 + 15, "events": []}), encoding="utf-8")
    pb.step(pf, now0 + 100, api)
    assert len(wakes_sent) == 2

    st_saved = json.loads((state / f"{ts}.json").read_text(encoding="utf-8"))
    assert st_saved["total_wakes"] == 2
    assert st_saved["auto_paused"] is True

    # Even if activity updates again inside guard window, never wake again!
    (state / f"activity_{ts}.json").write_text(json.dumps({"at": now0 + 120, "events": []}), encoding="utf-8")
    pb.step(pf, now0 + 250, api)
    assert len(wakes_sent) == 2


def test_progress_bar_detects_plan_waiting_human_and_expired_deadline(tmp_path, monkeypatch):
    ws, state = tmp_path / "ws", tmp_path / "state"
    ws.mkdir()
    state.mkdir()
    monkeypatch.setattr(pb, "WS", ws)
    monkeypatch.setattr(pb, "STATE", state)
    monkeypatch.setattr(pb, "STALL", 10)
    monkeypatch.setattr(pb, "handover", lambda ts, st, now, api: False)
    monkeypatch.setattr(pb, "captain_token", lambda ts: ("cursor", "tok"))
    monkeypatch.setattr(pb, "captain_live", lambda ts, bot: (False, 0.0))
    monkeypatch.setattr(pb, "captain_absent", lambda ts, bot: "")
    monkeypatch.setattr(pb, "sub_progress", lambda plan, st, now: ({}, 0.0))
    monkeypatch.setattr(pb, "thread_title", lambda ts, st, api: ("", False))
    monkeypatch.setattr(pb, "buried", lambda st, now, api: "")

    ts = "1793072023.953769"
    pf = ws / f"PROGRESS_{ts}.json"
    pf.write_text(json.dumps({
        "channel": "C0EXAMPLE005",
        "title": "QA_SYS 测试集规划与用例设计",
        "deadline_status": "expired",
        "pending_next_send": "请管理员与队长拍板选项 A 或选项 B",
        "steps": [{"name": "组内对抗辩论与法定签字", "status": "doing"}],
    }), encoding="utf-8")
    now0 = 1795770000.0
    (state / f"activity_{ts}.json").write_text(json.dumps({"at": now0 - 600, "events": []}), encoding="utf-8")
    (state / f"{ts}.json").write_text(json.dumps({"bot": "antigravity", "channel": "C0EXAMPLE005", "msg_ts": "9.1", "started": now0 - 3600}), encoding="utf-8")

    posted = []
    def api(token, method, payload, get=False):
        if get:
            return {"ok": True, "messages": []}
        posted.append((method, payload))
        return {"ok": True, "ts": "12.34"}

    pb.step(pf, now0, api)
    assert not any("进度条检测到本线程队长已停" in str(p[1].get("text") or "") for p in posted)
    st_saved = json.loads((state / f"{ts}.json").read_text(encoding="utf-8"))
    assert st_saved["waiting_human"] is True
    assert pb._plan_is_recent_or_active(pf, now0) is False


def test_backchannel_receipt_loop_and_budget_freeze(monkeypatch):
    monkeypatch.setenv("BC_MAX_TOTAL_POSTS", "24")
    entry = {
        "thread_ts": "1795531277.996649",
        "origin_ts": "1795531200.1",
        "kind": "分工",
        "title": "t",
        "phase": bc.PHASE_AWAITING_SUPPLEMENTS,
        "breakdown": ["a", "b"],
        "post_count": 3,
    }
    data = {"channel_id": "CBC", "threads": {"1795531200.1": [entry]}}
    with mock.patch.object(bc, "load", return_value=data):
        g_loop = bc.gate_bc_post("1795531277.996649", "<@U1> 状态回执，与我的核对一致，无新增工程指令", is_captain=False)
        assert g_loop["ok"] is False and g_loop["error"] == "bc_receipt_loop_forbidden"

        entry["post_count"] = 24
        g_cap = bc.gate_bc_post("1795531277.996649", "<@U1> 补充：再说一句", is_captain=False)
        assert g_cap["ok"] is False and g_cap["error"] == "bc_budget_exhausted"
        assert entry["phase"] == "frozen_budget"


def test_member_impairment_chase_and_kick_caps(monkeypatch):
    monkeypatch.setattr(mi, "MAX_CHASES_PER_MEMBER", 2)
    monkeypatch.setattr(mi, "MAX_KICKS_PER_FIELD", 2)
    monkeypatch.setattr(mi, "PING_GRACE_SEC", 0)
    monkeypatch.setattr(mi, "MAX_FIELD_AGE_SEC", 99999999)
    monkeypatch.setattr(mi, "uid_to_name", lambda u: "gemini")
    monkeypatch.setattr(mi, "fetch_replies", lambda *a, **k: [{"ts": "1.0", "text": "x"}])
    monkeypatch.setattr(mi, "analyze_member", lambda *a, **k: {
        "consecutive_failed": 1, "pings": 1, "refusal_count": 0,
        "captain_rejected": False, "substantive_ever": False, "samples": ["timeout"],
    })
    chased = []
    monkeypatch.setattr(mi, "post_captain_chase", lambda *a, **k: chased.append(1) or True)

    entry = {
        "origin_ts": "1795676200.1",
        "thread_ts": f"{time.time():.6f}",
        "phase": "awaiting_supplements",
        "title": "正常辩论",
        "team_uids": ["U_GEM"],
        "created_at": time.time(),
        "by": "cursor",
    }
    st = {}
    with mock.patch.object(mi.bc, "load", return_value={"channel_id": "CBC"}), mock.patch.object(mi.bc, "token_for", return_value="tok"):
        mi.scan_field(entry, st)
        mi.scan_field(entry, st)
        mi.scan_field(entry, st)  # 3rd chase must be blocked!
    assert len(chased) == 2

    # Already 2 kicks -> skip
    entry["impaired"] = [{"uid": "U1"}, {"uid": "U2"}]
    assert mi.scan_field(entry, st) == []


def test_acp_common_receipt_and_bot_thread_budget(tmp_path, monkeypatch):
    monkeypatch.setattr(ac, "ROOT", tmp_path)
    monkeypatch.setattr(ac, "THREAD_BOT_TURN_CAP", 3)
    (tmp_path / "state").mkdir(parents=True, exist_ok=True)

    assert ac.is_receipt("<@U1> 核查回执：无新增工程指令，与我的核对一致") is True
    assert ac.is_ledger_echo_confirm("本串维持 A/B 待管理员裁决，无新增问题") is True

    bot_ctx = {"sender_id": "U_BOT1", "receiver_id": "U_BOT2", "is_bot": True, "thread_id": "1795999000.1"}
    human_ctx = {"sender_id": "U_HUMAN", "receiver_id": "U_BOT2", "is_bot": False, "thread_id": "1795999000.1"}

    assert ac.addressed_to(bot_ctx, "<@U_BOT2> 请核查这段真实改动 /home/ubuntu/ai-group-chat/bin/pool.py") is True
    assert ac.addressed_to(bot_ctx, "<@U_BOT2> 第二轮真实技术讨论 /home/ubuntu/ai-group-chat/bin/pool.py") is True
    assert ac.addressed_to(bot_ctx, "<@U_BOT2> 第三轮真实技术讨论 /home/ubuntu/ai-group-chat/bin/pool.py") is True
    # 4th consecutive bot turn without human -> blocked!
    assert ac.addressed_to(bot_ctx, "<@U_BOT2> 第四轮继续讨论") is False

    # Human speaks -> resets budget!
    assert ac.addressed_to(human_ctx, "管理员拍板：继续做") is True
    assert ac.addressed_to(bot_ctx, "<@U_BOT2> 收到人类指示继续做") is True
