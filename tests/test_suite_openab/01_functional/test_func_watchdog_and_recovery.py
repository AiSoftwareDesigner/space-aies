import os
import sys
import json
import pytest
from pathlib import Path

ROOT = Path("/home/ubuntu/openab-scheme1")
sys.path.insert(0, str(ROOT / "bin"))

import openab_watchdog as wd


def test_watchdog_constants_and_units():
    """TC-FUNC-06-1: Watchdog 监护单元配置包含 gemini-web1 与各核心 bot"""
    assert "openab-geminiweb@gemini-web1" in wd.HELPERS
    assert "openab-progress" in wd.HELPERS
    assert wd.MAX_PER_HOUR == 3
    assert wd.BUSY_CAP == 7800


def test_watchdog_helper_ready_check(tmp_path, monkeypatch):
    """TC-FUNC-06-2: helper_ready 正确检查 tokens 存在性"""
    gemini_app_dir = tmp_path / "geminiweb" / "apps" / "gemini-web1"
    gemini_app_dir.mkdir(parents=True)
    monkeypatch.setattr(wd, "ROOT", tmp_path)
    
    # 缺少 tokens 时未就绪
    assert wd.helper_ready("openab-geminiweb@gemini-web1") is False
    
    # 补齐 tokens 时就绪
    (gemini_app_dir / "bot.token").write_text("xoxb-fake\n")
    (gemini_app_dir / "app.token").write_text("xapp-fake\n")
    assert wd.helper_ready("openab-geminiweb@gemini-web1") is True
