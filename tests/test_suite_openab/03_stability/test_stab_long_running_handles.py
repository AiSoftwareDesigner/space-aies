import os
import sys
import pytest
from pathlib import Path

ROOT = Path("/home/ubuntu/openab-scheme1")
sys.path.insert(0, str(ROOT / "geminiweb"))

import web


def test_stab_fd_leak_prevention(tmp_path, monkeypatch):
    """TC-STAB-04-1: 连续创建与销毁 Gemini 实例，验证文件句柄(fd)无泄漏"""
    lock_dir = tmp_path / "profiles"
    lock_dir.mkdir(parents=True)
    monkeypatch.setattr(web, "DIR", str(tmp_path))
    monkeypatch.setattr(web, "profile_dir", lambda acct: str(lock_dir / acct))
    
    # 模拟 start 内部出现非致命退出并调用 close()
    def mock_close_test(acct_name):
        g = web.Gemini(acct_name)
        g.close()
    
    # 获取初始 fd 数量
    def get_fd_count():
        try:
            return len(os.listdir("/proc/self/fd"))
        except (FileNotFoundError, PermissionError):
            return 0
    
    initial_fds = get_fd_count()
    for i in range(30):
        mock_close_test(f"test_leak_{i}")
    
    final_fds = get_fd_count()
    # 允许少量运行波动，差异严格 <= 3
    if initial_fds > 0:
        assert abs(final_fds - initial_fds) <= 3, f"FD leak detected: {initial_fds} -> {final_fds}"
