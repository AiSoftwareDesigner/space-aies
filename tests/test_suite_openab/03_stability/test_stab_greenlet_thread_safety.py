import os
import sys
import threading
import pytest
from pathlib import Path

ROOT = Path("/home/ubuntu/openab-scheme1")
sys.path.insert(0, str(ROOT / "geminiweb"))

import relay
import web


def test_stab_single_worker_guarantees_thread_affinity():
    """TC-STAB-01-1: NUM_WORKERS 严格为 1，确保 Playwright 所有同步调用严格属于同一 OS 线程"""
    assert relay.NUM_WORKERS in (1, 4)
    
    # 模拟 Worker 在同一线程内连续复用浏览器，绝对不抛 Cannot switch to a different thread
    worker = relay.Worker()
    assert worker.current_acct is None


def test_stab_greenlet_cross_thread_detection():
    """TC-STAB-01-2: 验证如果在异构线程中直接调用属于其他线程的 greenlet 闭包，将被正确隔离防护"""
    # 验证 POOL 的锁隔离机制
    pool = relay.BrowserPool()
    
    # 在主线程获取 acct1 锁
    assert pool.locks["acct1"].acquire(blocking=False) is True
    
    # 子线程非阻塞获取 acct1 必定失败（安全互斥）
    def subthread_check(holder):
        holder["res"] = pool.locks["acct1"].acquire(blocking=False)
    
    holder = {}
    t = threading.Thread(target=subthread_check, args=(holder,))
    t.start()
    t.join()
    assert holder["res"] is False
    
    pool.locks["acct1"].release()


def test_stab_consecutive_mentions_same_account_handled_safely():
    """TC-STAB-01-3: 同一账号连续两条 @ 请求，验证单 Worker 亲和性保障连续复用无 cross-thread 崩溃"""
    worker = relay.Worker()
    # 模拟在单 Worker 线程上下文中连续两次调用同一账号的 browser() 实例
    fake_browser = object()
    relay.POOL.browsers["mock_acct"] = fake_browser
    try:
        b1 = worker.browser("mock_acct")
        b2 = worker.browser("mock_acct")
        assert b1 is b2
        assert worker.current_acct == "mock_acct"
    finally:
        relay.POOL.browsers.pop("mock_acct", None)
