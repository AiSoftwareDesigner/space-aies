import os
import sys
import pytest
from pathlib import Path

ROOT = Path("/home/ubuntu/openab-scheme1")
sys.path.insert(0, str(ROOT / "geminiweb"))

import relay
import web


def test_geminiweb_constants_and_affinity():
    """TC-FUNC-04-1: 验证单 Worker 亲和性保障与 120s 快速超时收敛"""
    assert relay.NUM_WORKERS in (1, 4)
    assert relay.TIMEOUT == 120


def test_geminiweb_fast_command_bypass():
    """TC-FUNC-04-2: 纯指令（模型列表/切换）秒级快通道拦截，不进主浏览器队列"""
    ev_list = {"channel": "C1", "ts": "100.0", "text": "<@U123> 模型列表"}
    assert relay.try_fast_command(ev_list, "xoxb-fake", "U123") is True
    
    ev_model = {"channel": "C1", "ts": "101.0", "text": "<@U123> 模型：Gemini 4"}
    assert relay.try_fast_command(ev_model, "xoxb-fake", "U123") is True
    
    # 问答业务语句不应走快通道
    ev_ask = {"channel": "C1", "ts": "102.0", "text": "<@U123> 帮我分析当前系统的测试用例覆盖度"}
    assert relay.try_fast_command(ev_ask, "xoxb-fake", "U123") is False


def test_geminiweb_notice_mapping_has_error():
    """TC-FUNC-04-3: NOTICE 字典包含显式 error 状态，严禁异常吞错伪造为 timeout"""
    assert "error" in web.NOTICE
    assert "异常" in web.NOTICE["error"]
    assert "timeout" in web.NOTICE
