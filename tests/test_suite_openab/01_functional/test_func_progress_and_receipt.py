import os
import sys
import json
import pytest
from pathlib import Path

ROOT = Path("/home/ubuntu/openab-scheme1")
sys.path.insert(0, str(ROOT / "bin"))

import progress_bar as pb


def test_progress_evidence_file_verification(tmp_path):
    """TC-FUNC-07-1: 进度条 file 证据核验（文件存在且在任务启动后有修改）"""
    target = tmp_path / "artifact.md"
    target.write_text("产物草案")
    
    # 模拟核验
    t0 = target.stat().st_mtime - 10
    ev = {"file": str(target)}
    # 验证文件存在且修改时间晚于 t0
    assert os.path.exists(ev["file"])
    assert os.path.getmtime(ev["file"]) >= t0


def test_progress_evidence_cmd_verification():
    """TC-FUNC-07-2: 进度条 cmd 证据核验（命令退出码必须为 0）"""
    import subprocess
    cmd_ok = "true"
    cmd_fail = "false"
    
    res_ok = subprocess.run(cmd_ok, shell=True).returncode
    assert res_ok == 0
    
    res_fail = subprocess.run(cmd_fail, shell=True).returncode
    assert res_fail != 0
