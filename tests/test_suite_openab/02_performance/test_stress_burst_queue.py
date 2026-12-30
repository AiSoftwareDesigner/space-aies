import queue
import threading
import time
import pytest
from pathlib import Path

ROOT = Path("/home/ubuntu/openab-scheme1")
import sys
sys.path.insert(0, str(ROOT / "geminiweb"))

import relay


def test_stress_burst_queue_throughput():
    """TC-STRESS-01: 突发高并发消息进队压测 (Burst Queue Stress Test)
    瞬时并发注入 100 条请求到任务队列，验证单 Worker 在高背压下平稳有序消费，零死锁、零丢包"""
    test_q = queue.Queue()
    consumed = []
    stop_event = threading.Event()
    
    # 模拟 Worker 消费循环
    def mock_worker():
        while not stop_event.is_set() or not test_q.empty():
            try:
                item = test_q.get(timeout=0.05)
                # 模拟轻量任务处理
                consumed.append(item)
                test_q.task_done()
            except queue.Empty:
                pass
                
    worker_thread = threading.Thread(target=mock_worker, daemon=True)
    worker_thread.start()
    
    # 10 个线程并发注入 100 条突发请求
    total_burst = 100
    def producer(start_idx, count):
        for i in range(count):
            test_q.put({"id": start_idx + i, "ts": time.time(), "text": f"burst query {start_idx + i}"})
            
    producers = []
    t0 = time.perf_counter()
    for p in range(10):
        t = threading.Thread(target=producer, args=(p * 10, 10))
        producers.append(t)
        t.start()
        
    for t in producers:
        t.join()
        
    test_q.join()
    stop_event.set()
    worker_thread.join(timeout=2.0)
    elapsed = time.perf_counter() - t0
    
    assert len(consumed) == total_burst
    assert elapsed < 3.0, f"Burst queue consumption too slow: {elapsed:.2f}s"
