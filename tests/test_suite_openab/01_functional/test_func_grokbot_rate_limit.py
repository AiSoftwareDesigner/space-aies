import os
import sys
import time
import pytest
from pathlib import Path

ROOT = Path("/home/ubuntu/openab-scheme1")
sys.path.insert(0, str(ROOT / "grokbot"))

import pool


def test_classify_and_next_reset_minute_limit():
    """TC-FUNC-03-1: 识别 Cursor Webhook 400 分钟级超限，60s 重置自愈而非 7 天"""
    body_minute = '{"error":"Automations run limit exceeded for the current minute","current_count":20002,"limit":20000}'
    verdict = pool.classify(400, body_minute)
    assert verdict == pool.EXHAUSTED
    
    t0 = 1792000000.0
    acct = {"name": "c1", "reset": "7d"}
    nr = pool.next_reset(acct, t0, detail="400: " + body_minute)
    assert nr == t0 + 60.0  # 核心断言：必须在 60 秒后重置，严禁锁死 7 天！


def test_classify_and_next_reset_real_quota():
    """TC-FUNC-03-2: 识别真正的周限额 (7d)，进入正常 7 天冷却"""
    body_quota = '{"error":"Monthly usage limit reached","code":"quota_exhausted"}'
    t0 = 1792000000.0
    acct = {"name": "c2", "reset": "7d"}
    nr = pool.next_reset(acct, t0, detail="400: " + body_quota)
    assert nr == t0 + 7 * 86400  # 真正的配额用尽进入 7 天冷却


def test_usable_auto_recovery():
    """TC-FUNC-03-3: 60s 冷却到期后 usable 自动转为 True"""
    cfg = {"accounts": [{"name": "c1", "enabled": True}]}
    now = time.time()
    
    # 刚超限（冷却中）
    st_cooling = {"accounts": {"c1": {"state": pool.EXHAUSTED, "next_reset": now + 50}}}
    assert pool.usable(cfg, st_cooling, "c1", now) is False
    
    # 冷却时间已过（自愈恢复）
    st_healed = {"accounts": {"c1": {"state": pool.EXHAUSTED, "next_reset": now - 5}}}
    assert pool.usable(cfg, st_healed, "c1", now) is True
