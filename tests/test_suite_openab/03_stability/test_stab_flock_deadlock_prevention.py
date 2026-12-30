import os
import sys
import fcntl
import pytest
from pathlib import Path

ROOT = Path("/home/ubuntu/openab-scheme1")
sys.path.insert(0, str(ROOT / "geminiweb"))

import web


def test_stab_flock_deadlock_immunity(tmp_path, monkeypatch):
    """TC-STAB-02-1: 启动发生进程级异常时，flock 强制解锁，后续请求 100% 免疫死锁"""
    lock_dir = tmp_path / "profiles"
    lock_dir.mkdir(parents=True)
    monkeypatch.setattr(web, "DIR", str(tmp_path))
    monkeypatch.setattr(web, "profile_dir", lambda acct: str(lock_dir / acct))
    
    # 模拟启动抛出 ProcessSingleton / 致命异常
    def mock_broken_start(*args, **kwargs):
        raise RuntimeError("ProcessSingleton: profile in use")
    
    monkeypatch.setattr("playwright.sync_api.sync_playwright", mock_broken_start)
    
    # 连续 5 次遭遇启动崩溃
    for i in range(5):
        g = web.Gemini(f"acct_crash_{i}")
        with pytest.raises(RuntimeError):
            g.start()
        
        # 验证每次崩溃后锁文件都是 FREE 状态，毫无锁泄漏
        lf = lock_dir / f"acct_crash_{i}.lock"
        assert lf.exists()
        fd = open(lf, "w")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            fd.close()
