"""E2E Verification: Slack Task Dispatch, Immediate Receipt, Queued Tasks,
Duplicate Merging, Multi-thread Isolation, and Quiet Mode Enforcement.
"""
import json
import os
import sys
import time
from pathlib import Path
import pytest

ROOT = Path("/home/ubuntu/openab-scheme1")
sys.path.insert(0, str(ROOT / "bin"))
import acp_common as ac
import captains
import progress_bar as pb


def test_tc_e2e_01_slack_task_dispatch_and_instant_receipt(tmp_path, monkeypatch):
    """Test receiving a task in Slack and posting the immediate receipt with 🇨🇳 and bump."""
    monkeypatch.setattr(ac, "ROOT", tmp_path)
    monkeypatch.setattr(ac, "ACKS", tmp_path / "state" / "acks.json")
    monkeypatch.setattr(ac, "TURNS", tmp_path / "state" / "turns")
    monkeypatch.setattr(ac, "WAKE_TURN", False)
    monkeypatch.setattr(captains, "STORE", tmp_path / "state" / "captains.json")

    thread_ts = "1792199111.123456"
    captains.record(thread_ts, "antigravity", "test")

    posted = []
    def mock_api(token, method, payload, get=False):
        posted.append((method, payload))
        return {"ok": True, "ts": "msg_ack_ts_1"}

    ctx = {
        "sender_id": "U0EXAMPLE015",  # Luo
        "receiver_id": "U0EXAMPLE012", # Antigravity
        "channel_id": "C0EXAMPLE004",
        "thread_id": thread_ts,
        "message_id": "1792199115.000001",
        "is_bot": False,
    }
    task_text = "<@U0EXAMPLE012> 请帮我基于实际使用的角度设计测试例，并在slack中发送任务看看？"

    # Dispatch task
    receipt = ac.ack_human("xoxb-fake", ctx, task_text, api=mock_api, wait=True, captain=True)

    # 1. Verification of receipt content
    assert receipt.startswith("🇨🇳 <@U0EXAMPLE015> 收到，正在处理「请帮我基于实际使用的角度设计测试例")
    assert "进度见下方进度条" in receipt

    # 2. Slack API postMessage called
    assert len(posted) == 1
    method, payload = posted[0]
    assert method == "chat.postMessage"
    assert payload["channel"] == "C0EXAMPLE004"
    assert payload["thread_ts"] == thread_ts
    assert payload["text"] == receipt

    # 3. Bump request flag created for progress bar
    bump_file = tmp_path / "state" / "progress" / f"bump_{thread_ts}"
    assert bump_file.exists()

    # 4. Dedup: same message id is not acked twice
    repeat_receipt = ac.ack_human("xoxb-fake", ctx, task_text, api=mock_api, wait=True, captain=True)
    assert repeat_receipt == ""
    assert len(posted) == 1


def test_tc_e2e_02_queued_tasks_concurrent_dispatch(tmp_path, monkeypatch):
    """Test when bot is already running a task, a new incoming task gets the queued ack without blocking."""
    monkeypatch.setattr(ac, "ROOT", tmp_path)
    monkeypatch.setattr(ac, "ACKS", tmp_path / "state" / "acks.json")
    monkeypatch.setattr(ac, "TURNS", tmp_path / "state" / "turns")
    monkeypatch.setattr(ac, "WAKE_TURN", False)

    thread_ts = "1792199222.123456"
    rid = "U0EXAMPLE012"

    # Task 1 starts running
    started_ts = 1792199222.0
    ctx1 = {"sender_id": "UHUMAN", "receiver_id": rid, "channel_id": "C0EXAMPLE004", "thread_id": thread_ts, "message_id": "1792199222.100000"}
    ac.remember_turn(ctx1, "任务一：执行功能回归测试")
    turn_rec = json.loads((tmp_path / "state" / "turns" / f"{rid}_{thread_ts}.json").read_text())
    assert turn_rec["msg"] == "1792199222.100000"
    assert turn_rec["ended"] == 0

    # Task 2 arrives from human while Task 1 is still running
    msg2_ts = f"{turn_rec['started'] + 2:.6f}"
    ctx2 = {"sender_id": "UHUMAN", "receiver_id": rid, "channel_id": "C0EXAMPLE004", "thread_id": thread_ts, "message_id": msg2_ts}
    task2_text = "<@U0EXAMPLE012> 另外再设计一下性能压测"

    # duplicate_of check must return False because text is different
    is_dup = ac.duplicate_of(turn_rec, msg2_ts, task2_text, alive=True)
    assert is_dup is False

    # Dispatch Task 2 with queued=True
    posted = []
    mock_api = lambda tok, m, p, get=False: posted.append((m, p)) or {"ok": True}
    q_ack = ac.ack_human("xoxb-fake", ctx2, task2_text, queued=True, captain=True, api=mock_api, wait=True)

    assert "这条已同时交给模型，不等当前回合结束；能先完成的会先回复" in q_ack
    assert "另外再设计一下性能压测" in q_ack
    assert q_ack.startswith("🇨🇳 <@UHUMAN>")


def test_tc_e2e_03_duplicate_task_merge_prevention(tmp_path, monkeypatch):
    """Test duplicate message sent by human is recognized, merged, and does not rerun."""
    monkeypatch.setattr(ac, "ROOT", tmp_path)
    monkeypatch.setattr(ac, "ACKS", tmp_path / "state" / "acks.json")
    monkeypatch.setattr(ac, "TURNS", tmp_path / "state" / "turns")
    monkeypatch.setattr(ac, "WAKE_TURN", False)

    thread_ts = "1792199333.123456"
    rid = "U0EXAMPLE012"
    ctx1 = {"sender_id": "UHUMAN", "receiver_id": rid, "channel_id": "C0EXAMPLE004", "thread_id": thread_ts, "message_id": "1792199333.100000"}
    task_text = "<@U0EXAMPLE012> 帮我检查一下日志"

    ac.remember_turn(ctx1, task_text)
    turn_rec = json.loads((tmp_path / "state" / "turns" / f"{rid}_{thread_ts}.json").read_text())

    # Human sends identical task again while it is running
    dup_ts = f"{turn_rec['started'] + 2:.6f}"
    is_dup = ac.duplicate_of(turn_rec, dup_ts, task_text + "  ", alive=True)
    assert is_dup is True

    # Ack for duplicate gives clear merger notice
    dup_ack = ac.ack_text(ctx1, task_text, captain=True, dup=True)
    assert "已在处理上一条相同指令" in dup_ack
    assert dup_ack.startswith("🇨🇳 <@UHUMAN>")


def test_tc_e2e_04_thread_context_and_memory_isolation(tmp_path, monkeypatch):
    """Test that two simultaneous Slack threads have totally isolated captains, memories, and progress."""
    monkeypatch.setattr(captains, "STORE", tmp_path / "state" / "captains.json")
    monkeypatch.setattr(pb, "WS", tmp_path / "workspace")
    monkeypatch.setattr(pb, "STATE", tmp_path / "state" / "progress")
    (tmp_path / "workspace").mkdir(parents=True)
    (tmp_path / "state" / "progress").mkdir(parents=True)

    ts_a = "1792199444.111111"
    ts_b = "1792199555.222222"

    # Thread A: Captain is Antigravity
    captains.record(ts_a, "antigravity", "nlp")
    # Thread B: Captain is Cursor
    captains.record(ts_b, "cursor", "nlp")

    assert captains.captain(ts_a)["name"] == "antigravity"
    assert captains.captain(ts_b)["name"] == "cursor"
    assert captains.is_me(ts_a, "antigravity") is True
    assert captains.is_me(ts_a, "cursor") is False
    assert captains.is_me(ts_b, "cursor") is True
    assert captains.is_me(ts_b, "antigravity") is False

    # Thread A progress plan
    plan_a = tmp_path / "workspace" / f"PROGRESS_{ts_a}.json"
    plan_a.write_text(json.dumps({
        "channel": "C1", "title": "线程A任务",
        "steps": [{"name": "A-1", "status": "doing"}]
    }))

    # Thread B progress plan
    plan_b = tmp_path / "workspace" / f"PROGRESS_{ts_b}.json"
    plan_b.write_text(json.dumps({
        "channel": "C2", "title": "线程B任务",
        "steps": [{"name": "B-1", "status": "doing"}, {"name": "B-2", "status": "todo"}]
    }))

    # Post both and verify isolation
    calls = []
    def mock_api(token, method, payload, get=False):
        if get: return {"ok": True, "messages": []}
        calls.append((token, method, payload))
        return {"ok": True, "ts": "posted_ts"}

    res = pb.once(mock_api)
    assert res.get(plan_a.name) == "posted"
    assert res.get(plan_b.name) == "posted"

    # Verify each posted with its own captain's token
    token_a = pb.captain_token(ts_a)[1]
    token_b = pb.captain_token(ts_b)[1]
    assert token_a != token_b

    call_a = next(c for c in calls if c[2]["thread_ts"] == ts_a)
    call_b = next(c for c in calls if c[2]["thread_ts"] == ts_b)
    assert call_a[0] == token_a and "线程A任务" in call_a[2]["text"]
    assert call_b[0] == token_b and "线程B任务" in call_b[2]["text"]


def test_tc_e2e_05_slack_quiet_mode_internal_message_interception():
    """Test Slack Quiet Mode: bot-to-bot internal messages are strictly intercepted."""
    bot_ids = {
        "U0EXAMPLE018": "ChatGPT",
        "U0EXAMPLE016": "Claude",
        "U0EXAMPLE013": "Cursor",
        "U0EXAMPLE012": "Antigravity"
    }

    # Internal bot addressing must be suppressed to DUP_MARKER
    assert ac.quiet_slack("<@U0EXAMPLE018> 请你审核我的产物", bot_ids) == ac.DUP_MARKER
    assert ac.quiet_slack("🇨🇳 <@U0EXAMPLE016> 请对 #2 进行交叉质询", bot_ids) == ac.DUP_MARKER
    assert ac.quiet_slack("@Cursor 请签字", bot_ids) == ac.DUP_MARKER

    # Human responses must be kept and mentions de-pinged
    human_reply = "<@UHUMAN> 报告管理员，已完成全部核验，组内达成一致。"
    assert ac.quiet_slack(human_reply, bot_ids) == human_reply
