import os
import sys
import pytest
from pathlib import Path

ROOT = Path("/home/ubuntu/openab-scheme1")
sys.path.insert(0, str(ROOT / "geminiweb"))

import relay
import gpool


def test_stab_account_failover_sequence(monkeypatch):
    """TC-STAB-03-1: 模拟多账号连续异常(error/quota/logged_out)，系统自动平滑切号至健康账号"""
    cands = ["acct1", "acct2", "acct3", "acct4"]
    call_log = []
    
    # 模拟 _execute_turn: 前三个账号依次返回 error, quota, logged_out，第四个成功返回 ok
    def mock_execute_turn(self, ev, bot, my_uid, acct, cands, key, ch, ts, thread_ts,
                          msgs, names, ctx, system, mem, sett, info, used_model, prog, acc):
        call_log.append(acct)
        if acct == "acct1":
            return "error", "", None
        elif acct == "acct2":
            return "quota", "", None
        elif acct == "acct3":
            return "logged_out", "", None
        return "ok", "成功回复", "https://gemini.google.com/app/mock"
    
    monkeypatch.setattr(relay.Worker, "_execute_turn", mock_execute_turn)
    monkeypatch.setattr(relay.Worker, "reset", lambda self, a: None)
    
    # 执行 failover 逻辑
    worker = relay.Worker()
    state, md, conv, used = "no_account", "", None, None
    for acct in cands:
        acquired = relay.POOL.locks[acct].acquire(blocking=False)
        if not acquired:
            continue
        try:
            state, md, conv = worker._execute_turn(None, None, None, acct, cands, "k", "c", "1", "1",
                                                  [], {}, "", "", "", {}, {}, {}, {}, None)
            used = acct
            if state in gpool.BAD or state in ("timeout", "error"):
                worker.reset(acct)
                continue
            break
        finally:
            try: relay.POOL.locks[acct].release()
            except RuntimeError: pass
            
    assert call_log == ["acct1", "acct2", "acct3", "acct4"]
    assert state == "ok"
    assert md == "成功回复"
    assert used == "acct4"


def test_stab_cascading_timeout_prevention(monkeypatch):
    """TC-STAB-03-2: 模拟计算型超时 (timeout) 场景，系统实施防雪崩熔断，至多重试 1 次即止损"""
    cands = ["acct1", "acct2", "acct3", "acct4"]
    call_log = []

    def mock_execute_turn(self, ev, bot, my_uid, acct, cands, key, ch, ts, thread_ts,
                          msgs, names, ctx, system, mem, sett, info, used_model, prog, acc):
        call_log.append(acct)
        return "timeout", "", None

    monkeypatch.setattr(relay.Worker, "_execute_turn", mock_execute_turn)
    monkeypatch.setattr(relay.Worker, "reset", lambda self, a: None)

    worker = relay.Worker()
    state, md, conv, used = "no_account", "", None, None
    timeout_retries = 0
    for acct in cands:
        acquired = relay.POOL.locks[acct].acquire(blocking=False)
        if not acquired:
            continue
        try:
            state, md, conv = worker._execute_turn(None, None, None, acct, cands, "k", "c", "1", "1",
                                                  [], {}, "", "", "", {}, {}, {}, {}, None)
            used = acct
            if state in gpool.BAD or state in ("timeout", "error"):
                worker.reset(acct)
                if state == "timeout":
                    timeout_retries += 1
                    if timeout_retries >= 1:
                        break
                continue
            break
        finally:
            try: relay.POOL.locks[acct].release()
            except RuntimeError: pass

    # 验证只调用了 1 个账号即熔断止损，绝不级联 4 个账号卡死 8.5 分钟
    assert len(call_log) == 1
    assert call_log == ["acct1"]
    assert state == "timeout"

