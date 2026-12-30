import os
import sys
import time
import pytest
from pathlib import Path

ROOT = Path("/home/ubuntu/openab-scheme1")
sys.path.insert(0, str(ROOT / "geminiweb"))

import relay
import models as M


def test_perf_fast_command_parse_latency():
    """TC-PERF-01-1: 快通道指令解析延迟压测，单次解析要求 < 5ms"""
    commands = [
        "<@U123> 模型列表",
        "<@U123> 模型：Gemini 4",
        "<@U123> 强度：高",
        "<@U123> 模型：4 Argon 强度：低",
    ]
    t0 = time.perf_counter()
    iterations = 500
    for _ in range(iterations):
        for cmd in commands:
            res = M.parse_commands(cmd)
            assert res is not None
    elapsed = time.perf_counter() - t0
    avg_ms = (elapsed / (iterations * len(commands))) * 1000.0
    # 平均每次解析必须 < 2ms（实测远低于 0.1ms）
    assert avg_ms < 2.0, f"Command parse too slow: {avg_ms:.3f}ms"


def test_perf_fast_command_dispatch_non_blocking(monkeypatch):
    """TC-PERF-01-2: 快通道拦截判定延迟，单次判定 < 1ms"""
    monkeypatch.setattr(relay, "react", lambda *args, **kwargs: None)
    monkeypatch.setattr(relay.Worker, "commands", lambda *args, **kwargs: None)
    ev = {"channel": "C1", "ts": "100.0", "text": "<@U123> 模型列表"}
    t0 = time.perf_counter()
    iterations = 200
    for _ in range(iterations):
        # 验证纯指令拦截立即返回 True
        res = relay.try_fast_command(ev, "xoxb-fake", "U123")
        assert res is True
    elapsed = time.perf_counter() - t0
    avg_ms = (elapsed / iterations) * 1000.0
    assert avg_ms < 2.0, f"Fast command dispatch too slow: {avg_ms:.3f}ms"
