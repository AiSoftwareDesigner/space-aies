import asyncio
import io
import json
import os
import runpy
import sys
import time
from unittest.mock import MagicMock

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "grokbot"))

# Ensure grokbot's own modules are loaded (prevent namespace collision with geminiweb)
if "relay" in sys.modules and "grokbot" not in getattr(sys.modules["relay"], "__file__", ""):
    del sys.modules["relay"]
if "memory" in sys.modules and "grokbot" not in getattr(sys.modules["memory"], "__file__", ""):
    del sys.modules["memory"]

import memory  # noqa: E402
import relay  # noqa: E402
import slackapi as S  # noqa: E402


@pytest.mark.asyncio
async def test_watchdog_alert_and_purge(tmp_path, monkeypatch):
    """Directly execute production relay.inflight_watchdog() to verify alert and purge."""
    inflight_file = tmp_path / "test_inflight.json"

    # Set up expired task (> 180s)
    task_data = {
        "1792999999.111111": {
            "dispatched_at": time.time() - 200,
            "channel": "C_TEST_CHANNEL",
            "thread_ts": "1792999999.000000"
        }
    }
    inflight_file.write_text(json.dumps(task_data))

    monkeypatch.setenv("GROKBOT_INFLIGHT_TIMEOUT", "180")
    monkeypatch.setenv("OPENAB_INFLIGHT_FILE", str(inflight_file))
    mock_call = MagicMock(return_value={"ok": True})
    monkeypatch.setattr(relay.S, "call", mock_call)
    monkeypatch.setattr(relay.S, "app_token", MagicMock(return_value="xoxb-mock-token"))

    # Mock asyncio.sleep to run 1 iteration of production relay.inflight_watchdog() then exit
    sleep_count = 0

    async def fake_sleep(sec):
        nonlocal sleep_count
        sleep_count += 1
        if sleep_count > 1:
            raise asyncio.CancelledError()

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    try:
        await relay.inflight_watchdog()
    except asyncio.CancelledError:
        pass

    # Verify production watchdog invoked S.call with chat.postMessage and the warning message
    mock_call.assert_called_once_with(
        "chat.postMessage",
        "xoxb-mock-token",
        {
            "channel": "C_TEST_CHANNEL",
            "thread_ts": "1792999999.000000",
            "text": "⚠️ Grok-Bot 任务处理超时（云端 Webhook 执行超过 180 秒无回调响应，已触发超时熔断）"
        }
    )

    # Verify production watchdog purged expired task from isolated inflight file
    with open(str(inflight_file), "r") as f:
        remaining = json.load(f)
    assert remaining == {}


def test_send_reply_callback_purge(tmp_path, monkeypatch):
    """Directly execute production send_reply.py in complete isolation from live state."""
    send_reply_path = os.path.join(ROOT, "grokbot", "send_reply.py")
    inflight_file = tmp_path / "test_send_reply_inflight.json"
    ts = "test_verify_send_reply_purge"

    # Set up isolated task in temporary file (zero impact on production state)
    with open(str(inflight_file), "w") as f:
        json.dump({ts: {"dispatched_at": time.time(), "channel": "C123"}}, f)

    monkeypatch.setenv("OPENAB_INFLIGHT_FILE", str(inflight_file))

    # Mock S.call, S.app_token, memory, progress_template
    monkeypatch.setattr(S, "app_token", lambda *args, **kwargs: "xoxb-mock-token")
    monkeypatch.setattr(S, "call", lambda method, *args, **kwargs: {"ok": True, "ts": "123.456", "user_id": "U123"})
    monkeypatch.setattr(memory, "append", MagicMock())

    # Mock sys.argv and sys.stdin
    monkeypatch.setattr(sys, "argv", ["send_reply.py", "--channel", "C123", "--thread_ts", "123.456", "--ts", ts])
    monkeypatch.setattr("sys.stdin", io.StringIO("test reply message"))

    # Directly execute production grokbot/send_reply.py
    runpy.run_path(send_reply_path, run_name="__main__")

    # Verify task was purged by production send_reply.py from isolated file
    with open(str(inflight_file), "r") as f:
        inf = json.load(f)
    assert ts not in inf


@pytest.mark.asyncio
async def test_watchdog_api_failure_retains_task(tmp_path, monkeypatch):
    """Directly execute production relay.inflight_watchdog() to verify task is retained when postMessage fails."""
    inflight_file = tmp_path / "test_inflight_fail.json"
    ts = "1792999999.222222"

    task_data = {
        ts: {
            "dispatched_at": time.time() - 200,
            "channel": "C_TEST_FAIL",
            "thread_ts": "1792999999.000000"
        }
    }
    inflight_file.write_text(json.dumps(task_data))

    monkeypatch.setenv("GROKBOT_INFLIGHT_TIMEOUT", "180")
    monkeypatch.setenv("OPENAB_INFLIGHT_FILE", str(inflight_file))
    # Mock API failure: Slack returns ok: False with rate limit error
    mock_call = MagicMock(return_value={"ok": False, "error": "ratelimited"})
    monkeypatch.setattr(relay.S, "call", mock_call)
    monkeypatch.setattr(relay.S, "app_token", MagicMock(return_value="xoxb-mock-token"))

    sleep_count = 0

    async def fake_sleep(sec):
        nonlocal sleep_count
        sleep_count += 1
        if sleep_count > 1:
            raise asyncio.CancelledError()

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    try:
        await relay.inflight_watchdog()
    except asyncio.CancelledError:
        pass

    # Verify task is NOT purged, but retained with alert_fail_count incremented
    with open(str(inflight_file), "r") as f:
        remaining = json.load(f)
    assert ts in remaining
    assert remaining[ts]["alert_fail_count"] == 1


@pytest.mark.asyncio
async def test_watchdog_api_failure_exhaustion_preserves_task(tmp_path, monkeypatch):
    """Directly execute production relay.inflight_watchdog() over 5 failed iterations to verify preservation."""
    inflight_file = tmp_path / "test_inflight_exhaustion.json"
    ts = "1792999999.333333"

    # Start with task already failed 4 times
    task_data = {
        ts: {
            "dispatched_at": time.time() - 200,
            "channel": "C_TEST_EXHAUST",
            "thread_ts": "1792999999.000000",
            "alert_fail_count": 4
        }
    }
    inflight_file.write_text(json.dumps(task_data))

    monkeypatch.setenv("GROKBOT_INFLIGHT_TIMEOUT", "180")
    monkeypatch.setenv("OPENAB_INFLIGHT_FILE", str(inflight_file))
    mock_call = MagicMock(return_value={"ok": False, "error": "ratelimited"})
    monkeypatch.setattr(relay.S, "call", mock_call)
    monkeypatch.setattr(relay.S, "app_token", MagicMock(return_value="xoxb-mock-token"))

    sleep_count = 0

    async def fake_sleep(sec):
        nonlocal sleep_count
        sleep_count += 1
        if sleep_count > 1:
            raise asyncio.CancelledError()

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    try:
        await relay.inflight_watchdog()
    except asyncio.CancelledError:
        pass

    # Verify task is NOT purged, but preserved in observable alert_failed state
    with open(str(inflight_file), "r") as f:
        remaining = json.load(f)
    assert ts in remaining
    assert remaining[ts]["alert_fail_count"] == 5
    assert remaining[ts]["status"] == "alert_failed"
    assert remaining[ts]["alert_exhausted"] is True


