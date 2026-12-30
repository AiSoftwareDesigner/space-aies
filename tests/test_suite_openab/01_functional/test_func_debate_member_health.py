import os
import sys
import pytest
from pathlib import Path

ROOT = Path("/home/ubuntu/openab-scheme1")
sys.path.insert(0, str(ROOT / "bin"))

import debate


@pytest.fixture
def mock_debate_env(tmp_path, monkeypatch):
    home = tmp_path / "openab"
    for d in ("workspace", "rules", "state", "state/debate"):
        (home / d).mkdir(parents=True)
    (home / "rules/CAPTAIN").write_text("antigravity\n")
    monkeypatch.setenv("OPENAB_HOME", str(home))
    monkeypatch.setenv("OPENAB_SELF", "antigravity")
    monkeypatch.setattr(debate, "ROOT", home)
    monkeypatch.setattr(debate, "WS", home / "workspace")
    monkeypatch.setattr(debate, "STATE", home / "state" / "debate")
    return home


def test_member_absent_and_quorum_exclusion(mock_debate_env):
    """TC-FUNC-02-1: 组员超时/掉线记为缺席，法定人数自动剔除缺席成员"""
    ts = "1792999010.100"
    debate.append(ts, "组员在线健康探查与缺席剔除测试")
    side = debate.load_side(ts)
    
    # 模拟 claude 响应超时且首检异常 -> 判定缺席
    reply_absent = debate.ABSENT + "进程死锁，且网络连接失败）"
    debate.mark_absent(ts, side, "claude", "质询轮", reply_absent)
    debate.save_side(ts, side)
    
    side_after = debate.load_side(ts)
    absents = debate.absent_now(side_after)
    assert "claude" in absents
    assert side_after["absent"]["claude"]["active"] is True
    assert "进程死锁" in side_after["absent"]["claude"]["why"]
    
    md = (mock_debate_env / f"workspace/DEBATE_{ts}.md").read_text()
    assert "缺席 Claude" in md
    assert "本阶段不计入签字法定人数" in md


def test_member_recovery_and_present_restoration(mock_debate_env):
    """TC-FUNC-02-2: 缺席成员恢复后 mark_present 重新纳入法定人数"""
    ts = "1792999011.200"
    debate.append(ts, "组员恢复健康重返法定人数测试")
    side = debate.load_side(ts)
    
    debate.mark_absent(ts, side, "chatgpt", "盲审轮", debate.ABSENT + "临时限流）")
    assert "chatgpt" in debate.absent_now(side)
    
    # 组员下一轮健康恢复
    debate.mark_present(side, "chatgpt")
    debate.save_side(ts, side)
    
    side_after = debate.load_side(ts)
    assert "chatgpt" not in debate.absent_now(side_after)
    assert side_after["absent"]["chatgpt"]["active"] is False
    assert "returned" in side_after["absent"]["chatgpt"]
