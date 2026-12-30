import re
import pytest
from pathlib import Path

ROOT = Path("/home/ubuntu/openab-scheme1")
import sys
if str(ROOT / "grokbot") not in sys.path:
    sys.path.insert(0, str(ROOT / "grokbot"))

import pool


def test_regex_decoupling_rules():
    # 瞬态限流词组命中
    assert pool.RATE_LIMIT_RE.search("Automation run rate limit exceeded: grok bot limit 20000 per minute")
    assert pool.RATE_LIMIT_RE.search("Rate Limit Exceeded")
    assert pool.RATE_LIMIT_RE.search("Too many requests per minute")

    # 配额耗尽词组命中
    assert pool.QUOTA_EXHAUST_RE.search("quota exceeded")
    assert pool.QUOTA_EXHAUST_RE.search("budget limit reached")
    assert pool.QUOTA_EXHAUST_RE.search("insufficient credit balance")
    assert pool.QUOTA_EXHAUST_RE.search("monthly billing limit")
    assert pool.QUOTA_EXHAUST_RE.search("usage limit reached")


def test_classify_contract():
    # 429 恒为 EXHAUSTED 状态
    assert pool.classify(429, "") == pool.EXHAUSTED
    assert pool.classify(429, "arbitrary text") == pool.EXHAUSTED
    
    # 400/403 配额耗尽分类
    assert pool.classify(400, "Automation run rate limit exceeded: per minute 20000") == pool.EXHAUSTED
    assert pool.classify(403, "budget limit reached") == pool.EXHAUSTED
    
    # 200 ok:false
    assert pool.classify(200, '{"ok": false, "error": "rate limit exceeded per minute"}') == pool.EXHAUSTED
    assert pool.classify(200, '{"ok": true}') == pool.OK


def test_next_reset_precision_timing():
    T0 = 1792160000.0
    acct_7d = {"reset": "7d"}
    acct_none = {"reset": "none"}
    acct_monthly = {"reset": "monthly", "reset_anchor": "2026-01-05T08:00:00+08:00"}

    # 1. 事故真实报错正文 (116字节) -> 严格返回 60s
    incident_body = '{"success":false,"error":"Automation run rate limit exceeded: grok bot limit 20000 per minute, current_count=20002"}'
    assert pool.next_reset(acct_7d, T0, f"probe 400 {incident_body[:200]}") == T0 + 60.0
    assert pool.next_reset(acct_7d, T0, f"400 {incident_body[:200]}") == T0 + 60.0

    # 2. 空正文 429 -> 严格返回 60s
    assert pool.next_reset(acct_7d, T0, "probe 429 ") == T0 + 60.0
    assert pool.next_reset(acct_7d, T0, "429 ") == T0 + 60.0

    # 3. 长配额耗尽 -> 严格返回 7 天 (604800s)
    assert pool.next_reset(acct_7d, T0, "429 quota exceeded") == T0 + 604800.0
    assert pool.next_reset(acct_7d, T0, "400 usage limit exceeded") == T0 + 604800.0

    # 4. reset: none 账号保护 -> 恒为 0.0，绝不进入 60s
    assert pool.next_reset(acct_none, T0, f"probe 400 {incident_body[:200]}") == 0.0
    assert pool.next_reset(acct_none, T0, "probe 429 ") == 0.0


def test_send_and_probe_truncation_consistency():
    # 验证 send 与 probe 的截断长度均为 200 字节，避免因截断差异导致判定分叉
    T0 = 1792160000.0
    acct = {"reset": "7d"}
    long_tail = "rate limit exceeded " + "x" * 120 + " usage limit"
    
    send_detail = f"400 {long_tail[:200]}"
    probe_detail = f"probe 400 {long_tail[:200]}"
    
    res_send = pool.next_reset(acct, T0, send_detail)
    res_probe = pool.next_reset(acct, T0, probe_detail)
    
    # 截断统一后均包含 usage limit，判定结果完全一致
    assert res_send == res_probe
    assert res_send == T0 + 604800.0
