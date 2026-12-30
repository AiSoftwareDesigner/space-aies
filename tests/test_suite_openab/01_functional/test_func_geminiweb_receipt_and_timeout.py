import os
import sys
import json
import pytest
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path("/home/ubuntu/openab-scheme1")
sys.path.insert(0, str(ROOT / "geminiweb"))
sys.path.insert(0, str(ROOT / "bin"))

import web
import relay


def test_geminiweb_wait_done_timeout_never_ok():
    """TC-FUNC-08-1: wait_done 超时绝不能返回 ok，防止将旧 DOM 内容伪造为回答成功"""
    mock_page = MagicMock()
    # 模拟网页中存在内容（count=1 > before=0），但未达到 stable 判定即超时
    mock_page.snapshot.return_value = {
        "url": "https://gemini.google.com/app/123",
        "count": 1,
        "html": "<p>Old response from hours ago</p>",
        "stop": False,
        "body": "Some body text",
    }
    st, html, snap = web.wait_done(mock_page, timeout=0.05, stable=5, interval=0.01, before=0)
    assert st == "timeout"
    assert html == ""  # 杜绝泄漏旧内容


def test_geminiweb_ask_timeout_does_not_convert_partial_to_ok(monkeypatch):
    """TC-FUNC-08-2: ask() 在超时时不将 partial 包装为 ok，直接透传非 ok 状态"""
    g = web.Gemini("test_acct")
    g.page = MagicMock()
    monkeypatch.setattr(g, "_first", lambda sels, timeout=1000: MagicMock())
    monkeypatch.setattr(g, "open", lambda url: ("ok", MagicMock(), {"count": 1}))
    monkeypatch.setattr(g, "snapshot", lambda: {"count": 1})
    monkeypatch.setattr(web, "wait_done", lambda *args, **kwargs: ("timeout", "", {"url": "https://gemini.google.com/app/123"}))

    st, md, conv = g.ask("hello prompt")
    assert st == "timeout"
    assert md == ""


def test_geminiweb_relay_instant_receipt_and_summarize():
    """TC-FUNC-08-3: relay 收到人类提问时能够正确提取摘要并生成即时回执"""
    raw = "<@U0EXAMPLE019> 你帮我看下当前主机上的grok bot app所有保存的账号"
    s = relay.summarize(raw, limit=20)
    assert "你帮我看下当前主机" in s
    assert len(s) <= 22  # 含省略号

    # 短指令无需省略号
    assert relay.summarize("<@U0EXAMPLE019> 查看状态") == "查看状态"


def test_geminiweb_relay_progress_lifecycle(tmp_path, monkeypatch):
    """TC-FUNC-08-4: 队长模式下 PROGRESS 文件创建、doing 状态与 done 状态闭环以及进度条反锁"""
    ws_dir = tmp_path / "workspace"
    st_dir = tmp_path / "state" / "progress"
    ws_dir.mkdir(parents=True)
    st_dir.mkdir(parents=True)

    thread_ts = "1792199999.000001"
    ch = "C_TEST"

    import progress_template as PT
    monkeypatch.setattr(PT, "ROOT", str(tmp_path))
    monkeypatch.setattr(relay.subprocess, "Popen", lambda *args, **kwargs: MagicMock())

    # 预设一个已关闭且达到最大 bump 的进度状态
    state_file = st_dir / f"{thread_ts}.json"
    state_file.write_text(json.dumps({"closed": True, "closed_bumps": 3}))

    # 1. 触发 doing 状态
    relay.init_or_update_progress(ch, thread_ts, "测试任务", status="doing")
    
    prog_file = ws_dir / f"PROGRESS_{thread_ts}.json"
    assert prog_file.exists()
    pdata = json.loads(prog_file.read_text())
    assert pdata["title"] == "测试任务"
    assert pdata["steps"][0]["status"] == "done"
    assert pdata["steps"][1]["status"] == "doing"
    assert pdata["steps"][2]["status"] == "todo"

    # 验证原 closed 状态已被自动解锁，重置 closed_bumps
    sdata = json.loads(state_file.read_text())
    assert sdata["closed"] is False
    assert sdata["closed_bumps"] == 0

    # 2. 触发 done 状态闭环
    relay.init_or_update_progress(ch, thread_ts, "测试任务", status="done")
    pdata_done = json.loads(prog_file.read_text())
    assert pdata_done["steps"][1]["status"] == "done"
    assert pdata_done["steps"][2]["status"] == "done"
    sdata_done = json.loads(state_file.read_text())
    assert sdata_done["closed"] is True


def test_geminiweb_open_in_session_no_reload():
    """TC-FUNC-08-5: 多轮对话在同一会话URL时不重复触发 page.goto 重新加载，杜绝上下文丢失与重连卡死"""
    g = web.Gemini("test_acct")
    g.page = MagicMock()
    g.page.url = "https://gemini.google.com/app/test_conv_123"
    
    # 模拟 snapshot 与 _first
    g._first = MagicMock(return_value=MagicMock())
    g.snapshot = MagicMock(return_value={"count": 2})

    # 当传入相同 URL 时，严禁调用 page.goto
    st, box, snap = g.open("https://gemini.google.com/app/test_conv_123")
    assert g.page.goto.call_count == 0

    # 当传入不同 URL 时，必须调用 page.goto
    st, box, snap = g.open("https://gemini.google.com/app/different_conv_456")
    assert g.page.goto.call_count == 1


def test_geminiweb_input_selectors_safe():
    """TC-FUNC-08-6: INPUT 选择器彻底剔除通用 textarea，防止匹配隐式无响应元素导致 30s 假死"""
    assert "textarea" not in web.INPUT
    assert any("contenteditable" in sel for sel in web.INPUT)


def test_geminiweb_refusal_extended_detection():
    """TC-FUNC-08-7: 扩展拒答词检测，能够精准捕获模型程序局限类放弃回答幻觉"""
    import files
    refusal_1 = "由于程序代码的局限，我没法办到。"
    refusal_2 = "由于程序局限，我无法办到。"
    refusal_3 = "我只是一个语言模型，无法提供此帮助"
    normal_answer = "根据代码第 12 行，该参数为 120s。"

    assert files.is_refusal(refusal_1) is True
    assert files.is_refusal(refusal_2) is True
    assert files.is_refusal(refusal_3) is True
    assert files.is_refusal(normal_answer) is False

