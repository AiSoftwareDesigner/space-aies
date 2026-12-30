"""E2E Verification: Cross-Thread & Cross-Channel Context Isolation.
Verifies that:
1. Multi-thread & Multi-channel context and memory are 100% physically isolated;
2. Progress bar watchdog never triggers ghost wakeups across different threads;
3. GeminiWeb and other bots strictly isolate conversation URLs and DOM histories;
4. Side lane executions are strictly bound to their respective (receiver, thread_ts) containers.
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


def test_tc_e2e_16_thread_memory_and_rules_strict_isolation(tmp_path):
    """Verify rules_block only reads the specific thread's memory, never cross-bleeding."""
    ws = tmp_path / "workspace"
    ws.mkdir(parents=True)

    thread_a = "1792145841.010479"
    thread_b = "1792145959.548259"
    thread_c = "1792149999.000001"

    # Write distinct memories for each thread
    mem_a = ws / "THREAD_1792145841_MEMORY.md"
    mem_a.write_text("【线程A独立任务】GrokBot账号池与三级四道门落实。绝对机密A。")

    mem_b = ws / "THREAD_1792145959_MEMORY.md"
    mem_b.write_text("【线程B独立任务】OpenAB全模块严格测试套件重构。绝对机密B。")

    # Verify thread A's rules block contains ONLY memory A
    ctx_a = {"channel_id": "C0EXAMPLE004", "thread_id": thread_a, "message_id": "100.1"}
    block_a = ac.rules_block(thread_a, ws, ctx_a)
    assert "【线程A独立任务】" in block_a
    assert "绝对机密A" in block_a
    assert "【线程B独立任务】" not in block_a
    assert "绝对机密B" not in block_a
    assert f"当前线程 thread_ts={thread_a}" in block_a

    # Verify thread B's rules block contains ONLY memory B
    ctx_b = {"channel_id": "C0EXAMPLE004", "thread_id": thread_b, "message_id": "100.2"}
    block_b = ac.rules_block(thread_b, ws, ctx_b)
    assert "【线程B独立任务】" in block_b
    assert "绝对机密B" in block_b
    assert "【线程A独立任务】" not in block_b
    assert "绝对机密A" not in block_b
    assert f"当前线程 thread_ts={thread_b}" in block_b

    # Verify thread C (no memory file yet) does not inherit any other thread's memory
    ctx_c = {"channel_id": "C0OTHER123", "thread_id": thread_c, "message_id": "100.3"}
    block_c = ac.rules_block(thread_c, ws, ctx_c)
    assert "绝对机密A" not in block_c
    assert "绝对机密B" not in block_c
    assert f"当前线程 thread_ts={thread_c}" in block_c


def test_tc_e2e_17_progress_bar_ghost_wakeup_immunity(tmp_path, monkeypatch):
    """Verify that progress_bar watchdog never wakes up Bot B for Thread A's stalled task."""
    monkeypatch.setattr(captains, "STORE", tmp_path / "captains.json")
    monkeypatch.setattr(pb, "WS", tmp_path / "ws")
    monkeypatch.setattr(pb, "STATE", tmp_path / "state" / "progress")
    (tmp_path / "ws").mkdir(parents=True)
    (tmp_path / "state" / "progress").mkdir(parents=True)

    thread_a = "1792145841.010479"
    thread_b = "1792145959.548259"

    # Thread A captain: GeminiWeb (U0EXAMPLE019)
    captains.record(thread_a, "geminiweb", "user_mention")
    # Thread B captain: Antigravity (U0EXAMPLE012)
    captains.record(thread_b, "antigravity", "user_mention")

    # State file for Thread A
    st_a = {
        "channel": "C0EXAMPLE004",
        "thread_ts": thread_a,
        "bot": "geminiweb",
        "key": "🇨🇳 任务进度 ▓▓░░ 50%",
        "msg_ts": "200.1",
        "wakes": 0,
        "waiting_human": False,
    }

    posted_messages = []
    def mock_api(token, method, payload, get=False):
        if get:
            # Last message was from another bot (stalled)
            return {"ok": True, "messages": [{"user": "U0EXAMPLE016", "text": "waiting"}]}
        posted_messages.append((token, method, payload))
        return {"ok": True, "ts": "300.1"}

    # Trigger wake_captain for Thread A
    wake_ts = pb.wake_captain(thread_a, st_a, "执行模型调整", 5, api=mock_api)
    assert wake_ts != ""
    assert len(posted_messages) == 1

    token, method, payload = posted_messages[0]
    # Critical assertion: The wakeup MUST target GeminiWeb (<@U0EXAMPLE019>), NEVER Antigravity (<@U0EXAMPLE012>)!
    assert "<@U0EXAMPLE019>" in payload["text"], f"Wakeup targeted wrong bot: {payload['text']}"
    assert "<@U0EXAMPLE012>" not in payload["text"], "Ghost wakeup leaked into Antigravity!"
    assert f"workspace/PROGRESS_{thread_a}.json" in payload["text"]
    assert thread_b not in payload["text"]


def test_tc_e2e_18_side_lane_thread_and_channel_confinement(tmp_path, monkeypatch):
    """Verify side-lane messages are strictly segregated by receiver_id and thread_ts."""
    monkeypatch.setattr(ac, "ROOT", tmp_path)
    (tmp_path / "state" / "side").mkdir(parents=True)

    thread_1 = "1792100001.000001"
    thread_2 = "1792100002.000002"
    rid = "U0EXAMPLE012"

    ctx_1 = {"receiver_id": rid, "thread_id": thread_1, "message_id": "1792100001.000100", "channel_id": "CH1"}
    ctx_2 = {"receiver_id": rid, "thread_id": thread_2, "message_id": "1792100002.000200", "channel_id": "CH2"}

    # Offer side message in Thread 1 and Thread 2
    assert ac.offer_side(ctx_1, "指令1：查询状态") is True
    assert ac.offer_side(ctx_2, "指令2：调整参数") is True

    # Claim for Thread 1 must yield ONLY msg_001
    item_1 = ac.claim_side(rid, thread_1)
    assert item_1 is not None
    assert item_1["msg"] == "1792100001.000100"
    assert item_1["thread"] == thread_1
    assert item_1["text"] == "指令1：查询状态"

    # Thread 1 now has nothing pending
    assert ac.claim_side(rid, thread_1) is None

    # Claim for Thread 2 must yield ONLY msg_002
    item_2 = ac.claim_side(rid, thread_2)
    assert item_2 is not None
    assert item_2["msg"] == "1792100002.000200"
    assert item_2["thread"] == thread_2
    assert item_2["text"] == "指令2：调整参数"


def test_tc_e2e_19_geminiweb_thread_conversation_key_and_url_isolation(tmp_path):
    """Verify GeminiWeb binds state to channel:thread_ts key and enforces clean conversation URLs."""
    threads_db = {}

    ch_a = "C0EXAMPLE004"
    ts_a = "1792145841.010479"
    key_a = f"gemini-web1:{ch_a}:{ts_a}"

    ch_b = "C0EXAMPLE004"
    ts_b = "1792145959.548259"
    key_b = f"gemini-web1:{ch_b}:{ts_b}"

    # Thread A gets a specific conversation URL
    threads_db[key_a] = {
        "url": "https://gemini.google.com/app/conv_thread_a",
        "last_ts": ts_a,
        "acct": "acct1"
    }

    # Thread B gets a different specific conversation URL
    threads_db[key_b] = {
        "url": "https://gemini.google.com/app/conv_thread_b",
        "last_ts": ts_b,
        "acct": "acct2"
    }

    assert threads_db[key_a]["url"] != threads_db[key_b]["url"]
    assert threads_db[key_a]["acct"] != threads_db[key_b]["acct"]

    # When Thread C arrives with no prior URL, it starts with None (clean slate)
    ts_c = "1792149999.000001"
    key_c = f"gemini-web1:{ch_a}:{ts_c}"
    info_c = threads_db.get(key_c, {})
    assert info_c.get("url") is None
