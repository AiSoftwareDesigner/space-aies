#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_onboarding_sync.py - 员工培训记忆库与全员同步分发自动化测试
"""

import sys
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))


def test_onboarding_memory_file_integrity():
    onboarding_file = ROOT / "rules" / "ONBOARDING_MEMORY.md"
    assert onboarding_file.exists(), "ONBOARDING_MEMORY.md 必须存在"
    text = onboarding_file.read_text(encoding="utf-8")
    
    # 核心四大模块完备性
    assert "模块一：飞书知识库与文档连接体系" in text
    assert "模块二：全机 7 大 Bot 通道账号体系" in text
    assert "模块三：基础设施、网络拓扑与本地服务运维规程" in text
    assert "模块四：团队核心协同铁律与工作方式" in text

    # 飞书链接完备性
    assert "https://wiki.example.com/wiki/P96gw8z45iHbBqkeuv9cWVEfnyg" in text
    assert "https://wiki.example.com/wiki/Y0a1ww9qXiOlqMkAaWccYqu4nGh" in text
    assert "https://wiki.example.com/wiki/JmOhwJ2a2icWXVkT5vfc6NhDnGb" in text
    assert "https://wiki.example.com/wiki/Ooq8wQaPWiqxWRkSWkLcWntYnlH" in text


def test_acp_common_rules_block_injection(tmp_path):
    import acp_common
    block = acp_common.rules_block(ts="1792481706.383879", ws=tmp_path)
    assert "【全机员工培训记忆库（自动同步全员，每轮必读）】" in block
    assert "模块一：飞书知识库与文档连接体系" in block
    assert "https://wiki.example.com/wiki/P96gw8z45iHbBqkeuv9cWVEfnyg" in block


def test_sync_cli_execution():
    cmd = [sys.executable, str(ROOT / "bin" / "sync_onboarding.py"), "--check"]
    res = subprocess.run(cmd, capture_output=True, text=True)
    assert res.returncode == 0
    assert "员工培训记忆库核验通过" in res.stdout


def test_geminiweb_continued_session_injection():
    import importlib.util
    gweb_path = ROOT / "geminiweb" / "web.py"
    spec = importlib.util.spec_from_file_location("geminiweb_web_test", str(gweb_path))
    gweb = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gweb)
    thread = [
        {"user": "U111", "ts": "100.0", "text": "历史消息"},
        {"user": "U222", "ts": "200.0", "text": "最新问答"}
    ]
    prompt = gweb.build_prompt(thread, {}, "UBOT", since="150.0")
    assert "【全机员工培训记忆库（自动同步）】" in prompt
    assert "模块一：飞书知识库与文档连接体系" in prompt
