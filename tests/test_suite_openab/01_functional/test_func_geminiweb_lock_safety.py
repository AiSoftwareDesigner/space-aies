import os
import sys
import fcntl
import pytest
from pathlib import Path

ROOT = Path("/home/ubuntu/openab-scheme1")
sys.path.insert(0, str(ROOT / "geminiweb"))

import web


def test_gemini_start_failure_releases_lock(tmp_path, monkeypatch):
    """TC-FUNC-05-1: 启动过程中遇 Chromium/Playwright 异常，必定安全释放 flock 锁"""
    lock_dir = tmp_path / "profiles"
    lock_dir.mkdir(parents=True)
    monkeypatch.setattr(web, "DIR", str(tmp_path))
    monkeypatch.setattr(web, "profile_dir", lambda acct: str(lock_dir / acct))
    
    g = web.Gemini("test_fail_acct")
    
    # 模拟在 Playwright 启动时抛出异常
    def mock_broken_start(*args, **kwargs):
        raise RuntimeError("Mock Playwright ProcessSingleton crash")
    
    monkeypatch.setattr("playwright.sync_api.sync_playwright", mock_broken_start)
    
    with pytest.raises(RuntimeError) as exc:
        g.start()
    assert "Mock Playwright" in str(exc.value)
    
    # 核心断言：异常后 lock 文件必须能够立即被其他进程获取（绝不死锁泄漏）
    lock_file = lock_dir / "test_fail_acct.lock"
    assert lock_file.exists()
    
    f = open(lock_file, "w")
    try:
        # 非阻塞获取锁成功，证明锁已被 release
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(f, fcntl.LOCK_UN)
    finally:
        f.close()


def test_pkill_user_data_dir_is_pattern_not_option(tmp_path, monkeypatch):
    """Singleton 清理必须把 --user-data-dir 交给 -f 模式，不能让 pkill 当成自己的选项。"""
    lock_dir = tmp_path / "profiles"
    acct_dir = lock_dir / "pkill_acct"
    acct_dir.mkdir(parents=True)
    (acct_dir / "SingletonLock").symlink_to("/tmp/no-such-chrome")
    monkeypatch.setattr(web, "DIR", str(tmp_path))
    monkeypatch.setattr(web, "profile_dir", lambda acct: str(acct_dir))
    calls = []

    def fake_run(argv, **kwargs):
        calls.append(list(argv))
        class R:
            returncode = 1
        return R()

    monkeypatch.setattr(web.subprocess, "run", fake_run)
    monkeypatch.setattr(web.time, "sleep", lambda *_a, **_k: None)

    class Ctx:
        def launch_persistent_context(self, **kw):
            raise RuntimeError("stop after pkill")

    class PW:
        chromium = Ctx()

        def stop(self):
            return None

    class SP:
        def start(self):
            return PW()

    monkeypatch.setattr("playwright.sync_api.sync_playwright", lambda: SP())
    g = web.Gemini("pkill_acct")
    with pytest.raises(RuntimeError):
        g.start()
    assert calls, "pkill was not invoked"
    argv = calls[0]
    assert argv[:4] == ["pkill", "-9", "-f", "--"]
    assert argv[4].startswith("--user-data-dir=")


def test_gemini_close_idempotent():
    """TC-FUNC-05-2: close() 多次调用幂等且安全"""
    g = web.Gemini("test_idem_acct")
    g.close()
    g.close()
    assert g.pw is None
    assert g.ctx is None
    assert g.lockf is None
