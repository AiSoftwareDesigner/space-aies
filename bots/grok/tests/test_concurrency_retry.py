import asyncio
import json
import sys
import threading
import time
from pathlib import Path
import pytest

D = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(D))

import relay
import slackapi as S
import pool

def test_same_thread_fifo_ordering(monkeypatch):
    """Verify that multiple events in the same thread execute in strict FIFO order."""
    execution_order = []
    lock = threading.Lock()

    def mock_handle(ev, bot, my_uid, my_bot_id=None):
        time.sleep(0.05)
        with lock:
            execution_order.append(ev.get("msg_id"))

    monkeypatch.setattr(relay, "handle", mock_handle)

    # Submit 5 events to the same thread_ts
    thread_ts = "100.0"
    for i in range(5):
        ev = {"type": "app_mention", "thread_ts": thread_ts, "msg_id": i}
        relay._handle_with_queue(ev, "bot_token", "U_BOT", "B_BOT")

    # Wait for completion
    timeout = time.time() + 3.0
    while time.time() < timeout:
        with relay._QUEUES_LOCK:
            if thread_ts not in relay._THREAD_ACTIVE:
                break
        time.sleep(0.05)

    assert execution_order == [0, 1, 2, 3, 4], f"Expected FIFO order [0, 1, 2, 3, 4], got {execution_order}"


def test_cross_thread_parallel_execution(monkeypatch):
    """Verify that events in different threads run in parallel."""
    started = {}
    completed = {}
    lock = threading.Lock()

    def mock_handle(ev, bot, my_uid, my_bot_id=None):
        tts = ev.get("thread_ts")
        with lock:
            started[tts] = time.time()
        time.sleep(0.2)
        with lock:
            completed[tts] = time.time()

    monkeypatch.setattr(relay, "handle", mock_handle)

    t1, t2 = "thread_A", "thread_B"
    relay._handle_with_queue({"type": "app_mention", "thread_ts": t1}, "bot", "U_BOT", "B_BOT")
    relay._handle_with_queue({"type": "app_mention", "thread_ts": t2}, "bot", "U_BOT", "B_BOT")

    timeout = time.time() + 3.0
    while time.time() < timeout:
        with relay._QUEUES_LOCK:
            if t1 not in relay._THREAD_ACTIVE and t2 not in relay._THREAD_ACTIVE:
                break
        time.sleep(0.05)

    assert t1 in started and t2 in started
    # If executed in parallel, started[t2] will be well before completed[t1]
    overlap = min(completed[t1], completed[t2]) - max(started[t1], started[t2])
    assert overlap > 0.05, f"Expected threads to run in parallel with overlap, but overlap was {overlap}"


def test_pool_send_retry_success(tmp_path, monkeypatch):
    """Verify that pool.send retries on failure and succeeds."""
    inf_file = tmp_path / "inflight.json"
    monkeypatch.setenv("OPENAB_INFLIGHT_FILE", str(inf_file))
    monkeypatch.setenv("GROKBOT_SEND_RETRIES", "3")
    monkeypatch.setattr(relay, "APP", "main")
    monkeypatch.setattr(S, "call", lambda m, tok, p=None, form=False: {"ok": True})
    monkeypatch.setattr(time, "sleep", lambda s: None)  # speed up retries
    relay.SEEN.clear()

    attempts = 0
    def mock_send(app, payload, poster, logger):
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            return None
        return "acct-success"

    monkeypatch.setattr(pool, "send", mock_send)

    ev = {
        "type": "app_mention",
        "user": "U_USER",
        "channel": "C1",
        "thread_ts": "555.0",
        "ts": "555.1",
        "text": "<@U_BOT> test retry"
    }

    relay.handle(ev, "xoxb-test", my_uid="U_BOT", my_bot_id="B_BOT")

    assert attempts == 3
    d = json.loads(inf_file.read_text())
    assert "main:555.1" in d
    assert d["main:555.1"]["acct"] == "acct-success"


def test_inflight_timeout_auto_retry(tmp_path, monkeypatch):
    """Verify that inflight timeout auto-retries dispatch before alerting."""
    inf_file = tmp_path / "inflight.json"
    monkeypatch.setenv("OPENAB_INFLIGHT_FILE", str(inf_file))
    monkeypatch.setenv("GROKBOT_INFLIGHT_TIMEOUT", "60")
    monkeypatch.setattr(relay, "APP", "main")

    now = time.time()
    data = {
        "main:600.1": {
            "channel": "C1",
            "thread_ts": "600.0",
            "dispatched_at": now - 100,
            "app": "main",
            "ts": "600.1",
            "payload": {"test": "payload"},
            "retry_count": 0,
        }
    }
    inf_file.write_text(json.dumps(data))

    posted = []
    monkeypatch.setattr(S, "call", lambda m, tok, p=None, form=False: posted.append(p) or {"ok": True})
    monkeypatch.setattr(S, "app_token", lambda app, kind: "xoxb-test")

    redisp_called = 0
    def mock_send(app, payload, poster, logger):
        nonlocal redisp_called
        redisp_called += 1
        return "acct-retry"

    monkeypatch.setattr(pool, "send", mock_send)

    # First check: should auto-retry instead of alerting
    asyncio.run(relay.check_inflight_once(now=now))
    assert redisp_called == 1
    assert len(posted) == 0  # no timeout alert sent yet

    d = json.loads(inf_file.read_text())
    assert "main:600.1" in d
    assert d["main:600.1"]["retry_count"] == 1
    assert d["main:600.1"]["acct"] == "acct-retry"
