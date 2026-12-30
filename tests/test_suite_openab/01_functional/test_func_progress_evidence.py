import os
import sys
import time
import json
import pytest
from pathlib import Path

ROOT = Path("/home/ubuntu/openab-scheme1")
sys.path.insert(0, str(ROOT / "bin"))

import progress_bar as pb


def test_evidence_file_mtime_strictness(tmp_path):
    # 严格检验文件证据：文件存在且修改时间晚于任务开始时间
    task_start = time.time()
    step_file = tmp_path / "deliverable.md"
    
    # 1. 文件不存在 -> 核验失败
    step = {"name": "产物输出", "status": "done", "evidence": {"file": str(step_file)}}
    ok, why = pb.check_evidence(step, since=task_start, cache={})
    assert ok is False
    assert "不存在" in why or "missing" in why.lower()
    
    # 2. 存在但属于任务开始前的旧文件 -> 核验失败，防虚报
    step_file.write_text("old content")
    os.utime(step_file, (task_start - 100, task_start - 100))
    ok, why = pb.check_evidence(step, since=task_start, cache={})
    assert ok is False
    assert "未在任务开始后更新" in why
    
    # 3. 任务开始后的新文件 -> 核验成功
    os.utime(step_file, (task_start + 10, task_start + 10))
    ok, why = pb.check_evidence(step, since=task_start, cache={})
    assert ok is True


def test_evidence_cmd_exit_code():
    # 验证命令证据：退出码为 0 才计入完成
    step_pass = {"name": "单测通过", "status": "done", "evidence": {"cmd": "true"}}
    step_fail = {"name": "编译失败", "status": "done", "evidence": {"cmd": "false"}}
    
    ok_p, _ = pb.check_evidence(step_pass, since=time.time(), cache={})
    ok_f, _ = pb.check_evidence(step_fail, since=time.time(), cache={})
    
    assert ok_p is True
    assert ok_f is False


def test_progress_bar_render_and_percentage(tmp_path):
    t0 = time.time()
    steps = [
        {"name": "步骤1", "status": "done", "evidence": {"cmd": "true"}},
        {"name": "步骤2", "status": "done", "evidence": {"cmd": "true"}},
        {"name": "步骤3", "status": "doing"},
        {"name": "步骤4", "status": "todo"}
    ]
    plan = {"channel": "C123", "title": "全量验证", "steps": steps}
    
    text, _, pct, n = pb.render(plan, since=t0, cache={})
    assert pct == 50
    assert n == 2
    assert "50%（2/4 已核验）" in text
    
    # 全部完成时渲染 100% 与 完成图标
    steps[2].update(status="done", evidence={"cmd": "true"})
    steps[3].update(status="done", evidence={"cmd": "true"})
    text_done, _, pct_done, n_done = pb.render(plan, since=t0, cache={})
    assert pct_done == 100
    assert n_done == 4
    assert "✅ 完成" in text_done
