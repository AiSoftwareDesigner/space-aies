import os
import sys
import time
import pytest
from pathlib import Path

ROOT = Path("/home/ubuntu/openab-scheme1")
sys.path.insert(0, str(ROOT / "geminiweb"))

import gpool


def test_perf_account_candidate_selection_throughput():
    """TC-PERF-03-1: 账号池选择候选账号吞吐压测，1000次平均耗时 < 1ms"""
    t0 = time.perf_counter()
    iterations = 1000
    for _ in range(iterations):
        cands = gpool.candidates("gemini-web1")
        assert len(cands) >= 1
    elapsed = time.perf_counter() - t0
    avg_ms = (elapsed / iterations) * 1000.0
    assert avg_ms < 1.0, f"Account candidate selection too slow: {avg_ms:.3f}ms"
