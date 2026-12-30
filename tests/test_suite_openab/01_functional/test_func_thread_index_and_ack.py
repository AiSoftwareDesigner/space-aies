import json
import sys
import time
import pytest
from pathlib import Path

ROOT = Path("/home/ubuntu/openab-scheme1")
sys.path.insert(0, str(ROOT / "bin"))

import thread_index as ti


def test_thread_naming_command_parsing():
    # 验证人类指令「命名：xxx」提取
    assert ti.parse_name("<@U0EXAMPLE012> 命名：GeminiWeb流转优化测试") == "GeminiWeb流转优化测试"
    assert ti.parse_name("命名:   GrokBot限流恢复闭环  ") == "GrokBot限流恢复闭环"
    # 普通问句中包含命名二字不误判
    assert ti.parse_name("请帮我给这个变量命名：timeout_sec") == ""


def test_thread_name_versioning_newest_wins(tmp_path, monkeypatch):
    monkeypatch.setattr(ti, "NAMES", tmp_path / "thread_names.json")
    # 第一次命名
    assert ti.set_name("C123", "1792001.0", "初版任务名称", "10.0") is True
    # 乱序旧消息到达，不覆盖新名字
    assert ti.set_name("C123", "1792001.0", "过期的旧名字", "5.0") is False
    # 最新命令到达，成功覆盖
    assert ti.set_name("C123", "1792001.0", "终版确认名称", "20.0") is True
    
    saved = json.loads((tmp_path / "thread_names.json").read_text())
    assert saved["C123:1792001.0"]["name"] == "终版确认名称"


def test_canvas_markdown_table_structure_and_escaping():
    rows = [
        {"ts": "100.1", "name": "任务A|管道测试", "captain": "🇨🇳 Antigravity", "status": "🟢 执行中 80%", "last": 1792160000, "link": "https://slack/p1"},
        {"ts": "200.2", "name": "任务B", "captain": "🇨🇳 Cursor", "status": "✅ 已签字", "last": 1792165000, "link": "https://slack/p2"}
    ]
    md = ti.render(rows)
    
    # 必须包含 Markdown 表头规范
    assert "| 名字 | 打开 | 队长 | 状态 | 最后更新 |" in md
    assert "| --- | --- | --- | --- | --- |" in md
    # 竖线必须被转义为全角 ｜ 避免表格结构破坏
    assert "任务A｜管道测试" in md
    # 包含队长标识与直达超链接
    assert "🇨🇳 Antigravity" in md
    assert "[打开](https://slack/p1)" in md
