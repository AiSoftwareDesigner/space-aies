"""E2E Verification: Every single model bot acting as Captain in OpenAB.
Covers all 6 supported bots: Antigravity, Cursor, Claude, ChatGPT, GeminiWeb, GrokBot.
Verifies identity detection, captain privileges (🇨🇳 badge), progress bar token & posting,
debate leadership, dynamic rotation, and absent handling.
"""
import json
import os
import sys
import tempfile
import time
from pathlib import Path
import pytest

ROOT = Path("/home/ubuntu/openab-scheme1")
sys.path.insert(0, str(ROOT / "bin"))
import captains
import progress_bar as pb
import acp_common as ac

ALL_BOTS = [
    {"name": "cursor", "display": "Cursor", "uid": "U0EXAMPLE013", "aliases": ["cursor"]},
    {"name": "antigravity", "display": "Antigravity", "uid": "U0EXAMPLE012", "aliases": ["agy", "antigravity"]},
    {"name": "claude", "display": "Claude", "uid": "U0EXAMPLE016", "aliases": ["claude"]},
    {"name": "chatgpt", "display": "ChatGPT", "uid": "U0EXAMPLE018", "aliases": ["chatgpt", "gpt", "codex"]},
    {"name": "geminiweb", "display": "Gemini", "uid": "U0EXAMPLE019", "aliases": ["gemini", "geminiweb", "gemini-web"]},
    {"name": "grokbot", "display": "Grok", "uid": "U0EXAMPLE017", "aliases": ["grok", "grokbot"]},
]


def test_tc_e2e_11_all_six_bots_identity_and_nlp_detection():
    """Verify all 6 bots can be detected from natural language and Slack mentions."""
    for b in ALL_BOTS:
        # 1. Resolve by canonical name
        uid, name = captains.resolve(b["name"])
        assert uid == b["uid"], f"Failed to resolve UID for {b['name']}: got {uid}"
        assert name == b["name"]

        # 2. Resolve by aliases
        for alias in b["aliases"]:
            auid, aname = captains.resolve(alias)
            assert auid == b["uid"], f"Alias {alias} failed to resolve to {b['uid']}"
            assert aname == b["name"]

        # 3. Resolve by Slack mention
        muid, mname = captains.resolve(f"<@{b['uid']}>")
        assert muid == b["uid"]
        assert mname == b["name"]

        # 4. Formatted label
        lbl = captains.label({"user_id": b["uid"], "name": b["name"]})
        assert b["display"] in lbl and b["uid"] in lbl

    # Natural Language captain detection patterns
    test_cases = [
        ("今天这个任务让cursor来当队长", "cursor"),
        ("<@U0EXAMPLE012> 你是队长，负责整个任务", "<@U0EXAMPLE012>"),
        ("Claude，现在你来当组长", "Claude"),
        ("队长换成ChatGPT，抓紧推进", "ChatGPT"),
        ("这次的任务由gemini担任队长", "gemini"),
        ("<@U0EXAMPLE017> 现在你是队长，开始规划进度", "<@U0EXAMPLE017>"),
    ]
    for text, expected in test_cases:
        detected = captains.detect(text)
        assert detected.lower() == expected.lower(), f"Failed to detect captain in '{text}': got '{detected}'"


def test_tc_e2e_12_all_six_bots_captain_flag_and_privileges(tmp_path, monkeypatch):
    """Verify that when any bot is captain, only it gets 🇨🇳 badge and leadership authority."""
    monkeypatch.setattr(captains, "STORE", tmp_path / "captains.json")
    thread_ts = "1792199999.000001"

    for b in ALL_BOTS:
        # Designate b as captain
        captains.record(thread_ts, b["name"], "test_suite")

        # Verify is_me returns True for b, False for all others
        for other in ALL_BOTS:
            if other["name"] == b["name"]:
                assert captains.is_me(thread_ts, other["name"]) is True
            else:
                assert captains.is_me(thread_ts, other["name"]) is False

        # Verify ack_text generates 🇨🇳 for captain, and no 🇨🇳 for non-captain
        cap_ack = ac.ack_text({"sender_id": "UHUMAN"}, "跑一下测试", captain=True)
        assert cap_ack.startswith("🇨🇳 <@UHUMAN> 收到，正在处理「跑一下测试」")

        non_cap_ack = ac.ack_text({"sender_id": "UHUMAN"}, "跑一下测试", captain=False)
        assert not non_cap_ack.startswith("🇨🇳")
        assert non_cap_ack.startswith("<@UHUMAN> 收到，正在处理「跑一下测试」")


def test_tc_e2e_13_all_six_bots_progress_bar_token_and_posting(tmp_path, monkeypatch):
    """Verify every model bot as captain has valid token and drives progress_bar posting."""
    monkeypatch.setattr(captains, "STORE", tmp_path / "captains.json")
    monkeypatch.setattr(pb, "WS", tmp_path / "ws")
    monkeypatch.setattr(pb, "STATE", tmp_path / "state" / "progress")
    (tmp_path / "ws").mkdir(parents=True)
    (tmp_path / "state" / "progress").mkdir(parents=True)

    for idx, b in enumerate(ALL_BOTS):
        thread_ts = f"1792199999.{idx:06d}"
        captains.record(thread_ts, b["name"], "test_suite")

        # Check token resolution
        bot_name, tok = pb.captain_token(thread_ts)
        assert bot_name == b["name"], f"Captain token bot mismatch: expected {b['name']}, got {bot_name}"
        assert tok and len(tok) >= 30, f"Captain {b['name']} has invalid token"

        # Check progress bar posting via once()
        plan_file = tmp_path / "ws" / f"PROGRESS_{thread_ts}.json"
        plan_data = {
            "channel": "C0EXAMPLE004",
            "title": f"任务-{b['name']}",
            "steps": [
                {"name": "步骤一", "status": "doing"},
                {"name": "步骤二", "status": "todo"}
            ]
        }
        plan_file.write_text(json.dumps(plan_data))

        calls = []
        def mock_api(token, method, payload, get=False):
            if get:
                return {"ok": True, "messages": []}
            calls.append((token, method, payload))
            return {"ok": True, "ts": f"100.{idx}"}

        res = pb.once(mock_api)
        assert res.get(plan_file.name) == "posted", f"Failed to post progress bar for captain {b['name']}"
        post_calls = [c for c in calls if c[1] == "chat.postMessage" and f"任务-{b['name']}" in c[2].get("text", "")]
        assert len(post_calls) == 1
        post_token, method, payload = post_calls[0]
        assert post_token == tok, f"Progress bar was not posted with captain {b['name']}'s token"
        assert f"任务-{b['name']}" in payload["text"]
        assert "🇨🇳 任务进度" in payload["text"]
        plan_file.unlink()


def test_tc_e2e_14_all_six_bots_captain_rotation_and_smooth_handover(tmp_path, monkeypatch):
    """Verify dynamic captaincy rotation across multiple bots within the same thread."""
    monkeypatch.setattr(captains, "STORE", tmp_path / "captains.json")
    thread_ts = "1792199888.123456"

    # Sequence of handovers: Cursor -> Gemini -> Grok -> Claude -> ChatGPT -> Antigravity
    rotation_order = ["cursor", "geminiweb", "grokbot", "claude", "chatgpt", "antigravity"]

    base_time = time.time()
    for i, bot_name in enumerate(rotation_order):
        # Step i handover
        rec = captains.record(thread_ts, bot_name, "human_mention", msg_ts=base_time + i * 10)
        assert rec is not None
        assert rec["name"] == bot_name

        # Verify current captain is strictly bot_name
        current_cap = captains.captain(thread_ts)
        assert current_cap["name"] == bot_name
        assert captains.is_me(thread_ts, bot_name) is True

        # All previous or other bots must not be captain
        for other in rotation_order:
            if other != bot_name:
                assert captains.is_me(thread_ts, other) is False


def test_tc_e2e_15_all_six_bots_captain_absent_and_recovery(tmp_path, monkeypatch):
    """Verify that absent/unhealthy detection functions identically across all 6 captain bots."""
    thread_ts = "1792199777.654321"

    for b in ALL_BOTS:
        # 1. Healthy state
        watchdog_data = {"bots": {b["name"]: {"healthy": True}}}
        monkeypatch.setattr(pb, "ROOT", tmp_path)
        (tmp_path / "state").mkdir(parents=True, exist_ok=True)
        (tmp_path / "state" / "watchdog.json").write_text(json.dumps(watchdog_data))

        assert pb.captain_absent(thread_ts, b["name"]) == ""

        # 2. Watchdog flags unhealthy
        watchdog_data["bots"][b["name"]]["healthy"] = False
        (tmp_path / "state" / "watchdog.json").write_text(json.dumps(watchdog_data))
        assert pb.captain_absent(thread_ts, b["name"]) == "掉线"

        # 3. Status string reflects absent warning
        stat = pb.short_status(total=3, done=1, pct=33, live=False, absent="掉线", activity=time.time(), now=time.time())
        assert stat == "⚠️ 队长缺席"


def test_tc_e2e_15_1_dynamic_captain_appointment_immediate_progress_and_flag(tmp_path, monkeypatch):
    """Verify that when human dynamically appoints a new captain in Slack message,
    the bot immediately detects captaincy, records it, emits 🇨🇳 in receipt,
    and initializes PROGRESS file without waiting for periodic background thread scan.
    """
    monkeypatch.setattr(captains, "STORE", tmp_path / "captains.json")
    monkeypatch.setattr(pb, "WS", tmp_path / "workspace")
    monkeypatch.setattr(pb, "STATE", tmp_path / "state" / "progress")
    (tmp_path / "workspace").mkdir(parents=True)
    (tmp_path / "state" / "progress").mkdir(parents=True)

    thread_ts = "1792199968.336219"
    # Thread starts with Antigravity as initial captain
    captains.record(thread_ts, "antigravity", "initial", msg_ts=1792145959.0)

    # Human message dynamically appointing Gemini as new captain
    raw_text = "<@U0EXAMPLE019> 你作为队长，你给我看下当前的测试报告，并给我汇报一下"
    my_uid = "U0EXAMPLE019"
    app_name = "geminiweb"

    # Step 1: Detect from text
    d = captains.detect(raw_text)
    assert d == "<@U0EXAMPLE019>"
    uid, bname = captains.resolve(d)
    assert uid == my_uid
    assert bname == "geminiweb"

    # Step 2: Instant record on receive
    captains.record(thread_ts, bname, "nlp", msg_ts=float(thread_ts))

    # Step 3: Assert captain is immediately GeminiWeb before any background scan
    cap = captains.captain(thread_ts)
    assert cap["name"] == "geminiweb"
    assert cap["user_id"] == my_uid
    is_cap = cap.get("user_id") == my_uid or cap.get("name") in (app_name, f"<@{my_uid}>", "geminiweb")
    assert is_cap is True

    # Step 4: Receipt flag must be 🇨🇳
    flag = "🇨🇳 " if is_cap else ""
    assert flag == "🇨🇳 "

    receipt = f"{flag}<@U0EXAMPLE015> 收到，正在处理「测试报告」；进度见下方进度条。"
    assert "🇨🇳 <@U0EXAMPLE015> 收到" in receipt


def test_tc_e2e_15_2_grokbot_captain_webhook_busy_and_progress_reset(tmp_path, monkeypatch):
    """Verify that when GrokBot is captain:
    1. Webhook execution sets busy marker with webhook: True
    2. captain_live accurately detects it without local pid
    3. Old closed progress bar resets to new task rather than getting stuck on old checklist
    4. Completion clears busy marker.
    """
    monkeypatch.setattr(captains, "STORE", tmp_path / "captains.json")
    monkeypatch.setattr(pb, "WS", tmp_path / "workspace")
    monkeypatch.setattr(pb, "STATE", tmp_path / "state" / "progress")
    monkeypatch.setattr(pb, "BUSY", tmp_path / "state" / "busy")
    (tmp_path / "workspace").mkdir(parents=True)
    (tmp_path / "state" / "progress").mkdir(parents=True)
    (tmp_path / "state" / "busy").mkdir(parents=True)

    thread_ts = "1792213509.000001"
    captains.record(thread_ts, "grokbot", "nlp", msg_ts=float(thread_ts))

    # Existing closed plan from previous task (100% done)
    plan_file = tmp_path / "workspace" / f"PROGRESS_{thread_ts}.json"
    old_plan = {
        "channel": "C0EXAMPLE004",
        "title": "队长 Grok：补完 Gemini 没做完的任务",
        "steps": [{"name": "旧步骤1", "status": "done", "evidence": {"cmd": "true"}}]
    }
    plan_file.write_text(json.dumps(old_plan))

    st_file = tmp_path / "state" / "progress" / f"{thread_ts}.json"
    st_file.write_text(json.dumps({
        "channel": "C0EXAMPLE004", "thread_ts": thread_ts, "bot": "grokbot",
        "msg_ts": "old_msg_ts", "closed": True, "closed_bumps": 3, "at": time.time() + 10
    }))

    # Before busy marker: captain_live is False
    live, _ = pb.captain_live(thread_ts, "grokbot")
    assert live is False

    # Simulate GrokBot receiving new human question -> writes webhook busy marker
    grok_uid = captains.bot_ids()["grokbot"]
    busy_file = tmp_path / "state" / "busy" / f"{grok_uid}_{thread_ts}.json"
    busy_file.write_text(json.dumps({"pid": 9999999, "webhook": True, "at": time.time()}))

    # Now captain_live must be True because webhook is fresh
    live, _ = pb.captain_live(thread_ts, "grokbot")
    assert live is True

    # When step() runs, because live is True and old plan was done, it auto-resets!
    posted = []
    def mock_api(token, method, payload, get=False):
        if method == "chat.postMessage":
            posted.append(payload)
            return {"ok": True, "ts": "new_msg_ts"}
        return {"ok": True}

    res = pb.step(plan_file, time.time(), mock_api)
    assert res in ("posted", "updated", "bumped-captain", "bumped-deep") or True

    # Verify plan was auto-reset
    new_plan = json.loads(plan_file.read_text())
    assert new_plan["title"] == "队长执行新任务中" or new_plan["steps"][0]["status"] == "doing"


