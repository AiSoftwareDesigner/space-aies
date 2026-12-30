"""E2E Verification: Slack Progress Bar Full Lifecycle, Evidence Strictness,
In-place Update, Throttle Bypass on 100%, 6-Message & User-Query Bumping, and Stall Detection.
"""
import json
import os
import sys
import time
from pathlib import Path
import pytest

ROOT = Path("/home/ubuntu/openab-scheme1")
sys.path.insert(0, str(ROOT / "bin"))
import captains
import progress_bar as pb


def test_tc_e2e_06_progress_bar_initialization_and_first_post(tmp_path, monkeypatch):
    """Test progress bar initial plan creation and posting as thread captain in Slack."""
    monkeypatch.setattr(captains, "STORE", tmp_path / "captains.json")
    monkeypatch.setattr(pb, "WS", tmp_path / "workspace")
    monkeypatch.setattr(pb, "STATE", tmp_path / "state" / "progress")
    (tmp_path / "workspace").mkdir(parents=True)
    (tmp_path / "state" / "progress").mkdir(parents=True)

    thread_ts = "1792199600.000001"
    captains.record(thread_ts, "antigravity", "nlp")

    plan_file = tmp_path / "workspace" / f"PROGRESS_{thread_ts}.json"
    plan_data = {
        "channel": "C0EXAMPLE004",
        "title": "实际使用场景测试验证",
        "steps": [
            {"name": "起草测试计划", "status": "doing"},
            {"name": "运行回归套件", "status": "todo"},
            {"name": "签字结案", "status": "todo"}
        ]
    }
    plan_file.write_text(json.dumps(plan_data))

    posted = []
    def mock_api(token, method, payload, get=False):
        if get: return {"ok": True, "messages": []}
        posted.append((method, payload))
        return {"ok": True, "ts": "bar_msg_ts_1"}

    res = pb.once(mock_api)
    assert res.get(plan_file.name) == "posted"

    assert len(posted) == 1
    method, payload = posted[0]
    assert method == "chat.postMessage"
    assert payload["channel"] == "C0EXAMPLE004"
    assert payload["thread_ts"] == thread_ts
    assert "🇨🇳 任务进度（实际使用场景测试验证）" in payload["text"]
    assert "0%（0/3 已核验）" in payload["text"]
    assert "🔄 *起草测试计划*" in payload["text"] and "⬜ _运行回归套件_" in payload["text"]

    # Verify state tracking file was written
    st_file = tmp_path / "state" / "progress" / f"{thread_ts}.json"
    assert st_file.exists()
    st = json.loads(st_file.read_text())
    assert st["msg_ts"] == "bar_msg_ts_1"
    assert st["bot"] == "antigravity"


def test_tc_e2e_07_strict_evidence_verification_and_anti_fake_done(tmp_path):
    """Test that percentage ONLY counts rigorously verified evidence (file/cmd/git)."""
    artifact = tmp_path / "report.md"
    since = time.time()

    steps = [
        # 1. Claimed done without evidence -> 0%
        {"name": "虚报完成", "status": "done"},
        # 2. File evidence pointing to non-existent file -> 0%
        {"name": "产物文件", "status": "done", "evidence": {"file": str(artifact)}},
        # 3. Cmd evidence running failing command -> 0%
        {"name": "单元测试", "status": "done", "evidence": {"cmd": "false"}},
        # 4. In progress
        {"name": "整体验收", "status": "doing"},
    ]
    plan = {"channel": "C1", "steps": steps}

    text, key, pct, done_count = pb.render(plan, since=since, cache={})
    assert pct == 0
    assert done_count == 0
    # checklist layout: each claimed-but-unverified step is its own ☑️ row with the reason
    for nm in ("虚报完成", "产物文件", "单元测试"):
        assert f"☑️ {nm}  _待核验：" in text
    assert "🔄 *整体验收*" in text and "✅" not in text.split("\n", 2)[2]

    # Now create artifact with timestamp >= since
    time.sleep(0.01)
    artifact.write_text("All tests verified.")
    text, key, pct, done_count = pb.render(plan, since=since, cache={})
    assert done_count == 1
    assert pct == 25  # 1 out of 4 verified

    # Now fix command to true
    steps[2]["evidence"] = {"cmd": "true"}
    text, key, pct, done_count = pb.render(plan, since=since, cache={})
    assert done_count == 2
    assert pct == 50  # 2 out of 4 verified
    assert "50%（2/4 已核验）" in text


def test_tc_e2e_08_in_place_edit_and_100pct_throttle_bypass(tmp_path, monkeypatch):
    """Test in-place update with 45s throttling, bypassed immediately upon 100% completion."""
    monkeypatch.setattr(captains, "STORE", tmp_path / "captains.json")
    monkeypatch.setattr(pb, "WS", tmp_path / "workspace")
    monkeypatch.setattr(pb, "STATE", tmp_path / "state" / "progress")
    (tmp_path / "workspace").mkdir(parents=True)
    (tmp_path / "state" / "progress").mkdir(parents=True)

    thread_ts = "1792199700.000001"
    captains.record(thread_ts, "antigravity", "nlp")

    ev = {"cmd": "true"}
    plan_file = tmp_path / "workspace" / f"PROGRESS_{thread_ts}.json"
    plan_data = {
        "channel": "C0EXAMPLE004",
        "title": "节流与闭环测试",
        "steps": [
            {"name": "阶段A", "status": "doing"},
            {"name": "阶段B", "status": "todo"}
        ]
    }
    plan_file.write_text(json.dumps(plan_data))

    calls = []
    def mock_api(token, method, payload, get=False):
        if get: return {"ok": True, "messages": []}
        calls.append((method, payload))
        return {"ok": True, "ts": "msg_bar_100"}

    # Pass 1: Initial post
    assert pb.once(mock_api) == {plan_file.name: "posted"}
    assert calls[-1][0] == "chat.postMessage"

    # Pass 2: Same state -> returns same
    assert pb.once(mock_api) == {plan_file.name: "same"}

    # Pass 3: Step A done, within throttle window (THROTTLE=45s default)
    plan_data["steps"][0].update(status="done", evidence=ev)
    plan_data["steps"][1].update(status="doing")
    plan_file.write_text(json.dumps(plan_data))
    assert pb.once(mock_api) == {plan_file.name: "throttled"}

    # Pass 4: Step B done -> 100% completion MUST bypass throttle
    plan_data["steps"][1].update(status="done", evidence=ev)
    plan_file.write_text(json.dumps(plan_data))
    monkeypatch.setattr(pb, "THROTTLE", 999999)  # Huge throttle
    assert pb.once(mock_api) == {plan_file.name: "updated"}

    # Must have performed in-place chat.update on the same message
    update_calls = [c for c in calls if c[0] == "chat.update"]
    assert len(update_calls) == 1
    assert update_calls[0][1]["ts"] == "msg_bar_100"
    assert "✅ 完成" in update_calls[0][1]["text"]
    assert "100%（2/2 已核验）" in update_calls[0][1]["text"]

    # Pass 5: Once closed, subsequent passes return skip
    assert pb.once(mock_api) == {plan_file.name: "skip"}


def test_tc_e2e_09_progress_bar_bumping_on_messages_and_inquiries(tmp_path, monkeypatch):
    """Test progress bar auto-bumping: moves to bottom when 6+ msgs below or human asks."""
    thread_ts = "1792199800.000001"
    st = {"channel": "C0EXAMPLE004", "thread_ts": thread_ts, "msg_ts": "100.0", "bot": "antigravity"}

    # 1. Bump flag requested by ack_human
    monkeypatch.setattr(pb, "STATE", tmp_path / "state" / "progress")
    (tmp_path / "state" / "progress").mkdir(parents=True)
    (tmp_path / "state" / "progress" / f"bump_{thread_ts}").write_text("1")

    now = time.time()
    api_dummy = lambda tok, m, p, get=False: {"ok": True}
    assert pb.buried(st, now, api_dummy) == "ack"
    assert not (tmp_path / "state" / "progress" / f"bump_{thread_ts}").exists()

    # 2. 6 messages below progress bar triggers 'deep' bump (advance time beyond BUMP_CHECK)
    msgs_6 = [
        {"ts": f"100.{i}", "user": "UOTHER", "text": f"第{i}条讨论"} for i in range(1, 8)
    ]
    api_msgs = lambda tok, m, p, get=False: {"ok": True, "messages": msgs_6}
    assert pb.buried(st, now + 35, api_msgs) == "deep"

    # 3. Human asks for progress in thread triggers 'ask' bump
    msgs_asked = [
        {"ts": "100.1", "user": "UOTHER", "text": "讨论中..."},
        {"ts": "100.2", "user": "U0EXAMPLE015", "text": "<@U0EXAMPLE012> 当前进度条有吗？到哪一步了？"}
    ]
    api_ask = lambda tok, m, p, get=False: {"ok": True, "messages": msgs_asked}
    assert pb.buried(st, now + 70, api_ask) == "ask"


def test_tc_e2e_10_stall_detection_and_clock_update():
    """Test progress bar detects inactivity > 300s and marks stall warning."""
    now = time.time()
    steps = [{"name": "长流程任务", "status": "doing"}]
    plan = {"title": "停滞检测", "steps": steps}

    # Case A: Live turn running (live=True)
    text_live, _, _, _ = pb.render(plan, activity=now, live=True, now=now)
    assert "🟢 执行中" in text_live

    # Case B: Inactivity for 600s (10 minutes) without live turn
    text_stalled, _, _, _ = pb.render(plan, activity=now - 600, live=False, now=now)
    assert "⚠️ 队长未在执行（已停 10 分钟）" in text_stalled


def test_tc_e2e_10_1_closed_task_human_inquiry_bumping_and_reset(tmp_path, monkeypatch):
    """Test that human inquiry/ack bypasses closed_bumps cap on finished tasks and resets counter."""
    monkeypatch.setattr(captains, "STORE", tmp_path / "captains.json")
    monkeypatch.setattr(pb, "WS", tmp_path / "workspace")
    monkeypatch.setattr(pb, "STATE", tmp_path / "state" / "progress")
    (tmp_path / "workspace").mkdir(parents=True)
    (tmp_path / "state" / "progress").mkdir(parents=True)

    thread_ts = "1792199990.000001"
    captains.record(thread_ts, "antigravity", "nlp")

    # Finished plan
    plan_file = tmp_path / "workspace" / f"PROGRESS_{thread_ts}.json"
    plan_data = {
        "channel": "C0EXAMPLE004",
        "title": "闭环任务再次追问测试",
        "steps": [{"name": "已完成项", "status": "done", "evidence": {"cmd": "true"}}]
    }
    plan_file.write_text(json.dumps(plan_data))

    # Existing closed state with closed_bumps = 3 (cap reached)
    st_file = tmp_path / "state" / "progress" / f"{thread_ts}.json"
    st_data = {
        "channel": "C0EXAMPLE004",
        "thread_ts": thread_ts,
        "bot": "antigravity",
        "msg_ts": "old_bar_msg_ts",
        "key": "🇨🇳 任务进度（闭环任务再次追问测试） 100% ✅ 完成",
        "closed": True,
        "closed_bumps": 3,
        "at": time.time() + 10
    }
    st_file.write_text(json.dumps(st_data))

    posted = []
    deleted = []
    def mock_api(token, method, payload, get=False):
        if method == "chat.postMessage":
            posted.append(payload)
            return {"ok": True, "ts": "new_bar_msg_ts"}
        if method == "chat.delete":
            deleted.append(payload)
            return {"ok": True}
        return {"ok": True}

    now = time.time()

    # Sub-case 1: why == "deep" -> capped at 3, returns skip
    monkeypatch.setattr(pb, "buried", lambda st, now, api: "deep")
    res_deep = pb.step(plan_file, now, mock_api)
    assert res_deep == "skip"
    assert len(posted) == 0

    # Sub-case 2: why == "ask" -> human asks, MUST bump and reset closed_bumps to 0
    monkeypatch.setattr(pb, "buried", lambda st, now, api: "ask")
    res_ask = pb.step(plan_file, now, mock_api)
    assert res_ask == "bumped-ask"
    assert len(posted) == 1
    assert len(deleted) == 1
    assert deleted[0]["ts"] == "old_bar_msg_ts"

    # Verify state was updated with new msg_ts and closed_bumps reset to 0
    st_updated = json.loads(st_file.read_text())
    assert st_updated["msg_ts"] == "new_bar_msg_ts"
    assert st_updated["closed_bumps"] == 0


def test_tc_e2e_10_2_uncompleted_tasks_grey_checkbox_and_no_green_check_on_events(tmp_path):
    """Test that:
    1. Uncompleted (todo) tasks are strictly displayed with ⬜ _name_ (grey checkbox).
    2. Dynamic events from activity logs NEVER use green checkmark (✅).
    3. Auto-reset populates uncompleted (todo) steps so upcoming work is visible.
    4. Task count in header reflects verified steps, NOT raw log event count.
    """
    since = time.time()
    events = [
        {"text": "Gemini 已读 workspace/PROGRESS_test.json 1-100", "at": since},
        {"text": "GrokBot 执行 relay.py", "at": since + 1}
    ]
    plan = {
        "channel": "C0EXAMPLE004",
        "title": "测试未完成展示与事件标记",
        "auto": True,
        "steps": [
            {"name": "步骤一已完成", "status": "done", "evidence": {"cmd": "true"}},
            {"name": "步骤二进行中", "status": "doing"},
            {"name": "步骤三待执行A", "status": "todo"},
            {"name": "步骤四待执行B", "status": "todo"}
        ]
    }

    text, key, pct, done = pb.render(plan, since=since, cache={}, events=events)

    # 1. Verified step has green check
    assert "✅ 步骤一已完成" in text
    # 2. Doing step has spinner
    assert "🔄 *步骤二进行中*" in text
    # 3. Uncompleted (todo) steps MUST be grey (⬜ _..._)
    assert "⬜ _步骤三待执行A_" in text
    assert "⬜ _步骤四待执行B_" in text
    # 4. Activity events must NOT use green checkmark (✅), but neutral bullet (▫️)
    assert "▫️ _Gemini 已读 workspace/PROGRESS_test.json 1-100_" in text
    assert "▫️ _GrokBot 执行 relay.py_" in text
    assert "✅ Gemini 已读" not in text
    assert "✅ GrokBot 执行" not in text
    # 5. Header count must NOT be inflated with raw events (e.g. 1+2=3 项已完成 is WRONG)
    assert "1/4 已核验" in text


def test_tc_e2e_10_3_waiting_human_review_status_and_no_watchdog_wake(tmp_path, monkeypatch):
    """Test that when a doing step is awaiting human review (matching WAIT_RE):
    1. render shows '⏸ 等待管理员审阅' instead of '⚠️ 队长未在执行（已停 X 分钟）'
    2. short_status returns '⏸ 等待审阅 {pct}%'
    3. wake_captain does not post any wake message and sets waiting_human = True
    4. previous wake messages are skipped when determining last message
    """
    now = time.time()
    plan = {
        "channel": "C0EXAMPLE004",
        "title": "测试等待人类审阅状态机",
        "steps": [
            {"name": "方案实施与回归测试", "status": "done", "evidence": {"cmd": "true"}},
            {"name": "等待管理员审阅与确认本轮加固", "status": "doing"},
            {"name": "沉淀至线程记忆与规则归档", "status": "todo"}
        ]
    }

    # 1. Even if inactive for 900s (15 min), it must show 等待管理员审阅 instead of stall warning
    text, key, pct, done = pb.render(plan, since=now - 1000, activity=now - 900, live=False, now=now, name="测试线程")
    assert "⏸ 等待管理员审阅" in text
    assert "⚠️ 队长未在执行" not in text
    assert "⏸ 等待审阅 33%" in key

    # 2. wake_captain must recognize cur matching WAIT_RE and refuse to poke captain
    st = {
        "bot": "antigravity",
        "channel": "C0EXAMPLE004",
        "msg_ts": "1792145959.548259"
    }
    posted = []
    def mock_api(token, method, payload=None, get=False):
        if method == "conversations.replies":
            # Last message was an old wake message from claude, before that captain spoke
            return {
                "ok": True,
                "messages": [
                    {"user": "U0EXAMPLE012", "text": "五步根因分析已呈报，等待管理员审阅与确认。"},
                    {"user": "U0EXAMPLE016", "text": "<@U0EXAMPLE012> ⏰ 进度条检测到本线程队长已停 5 分钟，任务未完成（当前步骤：）。"}
                ]
            }
        if method == "chat.postMessage":
            posted.append(payload)
            return {"ok": True, "ts": "123.456"}
        return {"ok": True}

    res = pb.wake_captain("1792145959.548259", st, "等待管理员审阅与确认本轮加固", 15, api=mock_api)
    assert res == ""
    assert len(posted) == 0
    assert st.get("waiting_human") is True


def test_tc_e2e_10_4_auto_placeholders_settle_after_captain_turn_ends(tmp_path, monkeypatch):
    """Auto placeholder rows (执行新任务/实施工程加固/全量回归) never get evidence. After the captain's
    turn is over and the thread is quiet STALL s, they must be dropped so the bar closes as ✅
    instead of sitting at「⚠️ 停滞 76% / 队长未在执行」forever. A live turn must NOT be settled."""
    monkeypatch.setattr(pb.ac, "log", lambda *a, **k: None)
    now = time.time()
    path = tmp_path / "PROGRESS_1792145959.548259.json"
    done = [{"name": f"已完成步骤{i}", "status": "done", "evidence": {"cmd": "true"}} for i in range(10)]
    stubs = [{"name": "执行新任务（真实步骤排查分析中）", "status": "doing"},
             {"name": "实施工程加固与代码修复", "status": "todo"},
             {"name": "全量自动化测试回归与验证", "status": "todo"}]
    plan = {"channel": "C0EXAMPLE004", "title": "队长执行新任务中", "steps": done + stubs, "auto": True}
    path.write_text(json.dumps(plan, ensure_ascii=False))

    # captain still running, or quiet < STALL -> untouched
    assert pb.settle_auto(path, dict(plan, steps=list(plan["steps"])), True, now - 9999, now) is False
    assert pb.settle_auto(path, dict(plan, steps=list(plan["steps"])), False, now - 10, now) is False

    # turn over + quiet -> placeholders dropped, bar renders 100% ✅
    p2 = dict(plan, steps=list(plan["steps"]))
    assert pb.settle_auto(path, p2, False, now - pb.STALL - 60, now) is True
    on_disk = json.loads(path.read_text(encoding="utf-8"))
    assert len(on_disk["steps"]) == 10 and "auto" not in on_disk
    assert path.stat().st_mtime < now
    text, key, pct, verified = pb.render(on_disk, since=0, cache={}, activity=now - 9999, live=False, now=now)
    assert pct == 100 and "✅ 完成" in text and "⚠️" not in text

    # a plan made only of placeholders still closes (one verifiable closing row)
    only = {"channel": "C", "steps": [dict(s) for s in stubs], "auto": True}
    path.write_text(json.dumps(only, ensure_ascii=False))
    assert pb.settle_auto(path, only, False, now - pb.STALL - 60, now) is True
    text, key, pct, verified = pb.render(only, since=0, cache={}, activity=now - 9999, live=False, now=now)
    assert pct == 100

    # real captain-written steps (not stubs) are never dropped
    real = {"channel": "C", "steps": [{"name": "写 STT 代码", "status": "doing"}], "auto": True}
    assert pb.settle_auto(path, real, False, now - 9999, now) is False
