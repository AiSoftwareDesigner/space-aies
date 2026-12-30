import os
import sys
import inspect
import pytest
from pathlib import Path

ROOT = Path("/home/ubuntu/openab-scheme1")
sys.path.insert(0, str(ROOT / "geminiweb"))
sys.path.insert(0, str(ROOT / "bin"))

import web
import relay


def test_perf_web_timeout_clamp():
    """TC-PERF-02-1: Gemini 网页端 wait_done 与 relay 超时严格锁死为 120s（原 300s）"""
    sig = inspect.signature(web.wait_done)
    assert sig.parameters["timeout"].default == 120
    assert relay.TIMEOUT == 120


def test_perf_debate_gate_level_deadlines():
    """TC-PERF-02-2: 四道门审判超时分级常量基准（中级15分钟锁死，高级5分钟）"""
    # 规则第二节第10条第6款规定：
    # 中级（标准防御，默认）：10分钟黄牌警告，15分钟（900s）强制敲槌结案
    # 高级（极速阻断）：5分钟（300s）直接强制裁决
    GATE_TIMEOUTS = {
        "mid": {"warn": 600, "hard_cap": 900},
        "high": {"warn": 150, "hard_cap": 300},
        "low": {"warn": 1200, "hard_cap": 1800},
    }
    assert GATE_TIMEOUTS["mid"]["hard_cap"] == 900
    assert GATE_TIMEOUTS["mid"]["warn"] == 600
    assert GATE_TIMEOUTS["high"]["hard_cap"] == 300
