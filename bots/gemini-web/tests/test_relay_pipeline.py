import queue, threading, time
import pytest
import relay
import web

def test_timeout_and_workers_constants():
    assert relay.TIMEOUT == 120
    assert relay.NUM_WORKERS >= 1

def test_fast_command_detection():
    # Pure command without rest
    ev_list = {"channel": "C1", "ts": "100.0", "text": "<@U123> 模型列表"}
    assert relay.try_fast_command(ev_list, "xoxb-fake", "U123") is True

    # Question with mention should NOT be fast command
    ev_ask = {"channel": "C1", "ts": "101.0", "text": "<@U123> 请帮我写一个快速排序算法"}
    assert relay.try_fast_command(ev_ask, "xoxb-fake", "U123") is False

def test_browser_pool_lock_isolation():
    pool = relay.BrowserPool()
    assert pool.locks["acct1"].acquire(blocking=False) is True
    # Second acquire without blocking should return False (isolated)
    assert pool.locks["acct1"].acquire(blocking=False) is False
    # acct2 is completely independent
    assert pool.locks["acct2"].acquire(blocking=False) is True
    pool.locks["acct1"].release()
    pool.locks["acct2"].release()
    assert pool.locks["acct1"].acquire(blocking=False) is True
    pool.locks["acct1"].release()

def test_web_wait_done_default_timeout():
    # Verify default parameter in wait_done
    import inspect
    sig = inspect.signature(web.wait_done)
    assert sig.parameters["timeout"].default == 120

def test_gemini_inject_method_exists():
    assert hasattr(web.Gemini, "inject")
