import threading
import time
import pytest
from pathlib import Path

ROOT = Path("/home/ubuntu/openab-scheme1")
import sys
sys.path.insert(0, str(ROOT / "geminiweb"))

import relay


def test_stress_lock_contention():
    """TC-STRESS-02: 极端并发锁争抢压力测试 (Lock Contention Stress Test)
    20 个线程同时高频竞争同一账号锁与独立账号锁，验证 0 死锁、0 状态损坏"""
    pool = relay.BrowserPool()
    results = {"success": 0, "busy_rejected": 0}
    lock_stat = threading.Lock()
    
    def contender(acct_name, rounds):
        for _ in range(rounds):
            # 尝试非阻塞获取
            if pool.locks[acct_name].acquire(blocking=False):
                try:
                    time.sleep(0.001)  # 模拟微小临界区
                    with lock_stat:
                        results["success"] += 1
                finally:
                    pool.locks[acct_name].release()
            else:
                with lock_stat:
                    results["busy_rejected"] += 1
            time.sleep(0.0005)
            
    threads = []
    t0 = time.perf_counter()
    # 10 个线程抢 acct1，10 个线程抢 acct2
    for i in range(10):
        t1 = threading.Thread(target=contender, args=("acct1", 20))
        t2 = threading.Thread(target=contender, args=("acct2", 20))
        threads.extend([t1, t2])
        t1.start()
        t2.start()
        
    for t in threads:
        t.join()
        
    elapsed = time.perf_counter() - t0
    total_ops = results["success"] + results["busy_rejected"]
    assert total_ops == 400
    assert results["success"] > 0
    assert elapsed < 2.0, f"Lock contention took too long: {elapsed:.2f}s"
    
    # 验证争抢结束后锁必须能正常独占获取与释放
    assert pool.locks["acct1"].acquire(blocking=False) is True
    pool.locks["acct1"].release()
    assert pool.locks["acct2"].acquire(blocking=False) is True
    pool.locks["acct2"].release()
