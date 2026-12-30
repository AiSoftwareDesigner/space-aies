import os
import sys
import json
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


def test_gate1_anchor_focus_and_level(mock_debate_env):
    ts = "1792999001.100"
    debate.append(ts, "GrokBot限流与服务恢复测试")
    res = debate.cmd_focus(ts, "核心主矛盾：必须准确识别分钟级限流与恢复轮询", level="mid")
    assert res == 0
    side = debate.load_side(ts)
    assert side["focus"] == "核心主矛盾：必须准确识别分钟级限流与恢复轮询"
    assert side["gate_level"] == "mid"
    md_content = (mock_debate_env / f"workspace/DEBATE_{ts}.md").read_text()
    assert "主矛盾锁定" in md_content
    assert "中（mid）" in md_content


def test_gate2_trivial_dismiss(mock_debate_env):
    ts = "1792999002.200"
    debate.append(ts, "次要细节当庭驳回审查")
    side = debate.load_side(ts)
    n = debate.add_issue(side, "cursor", "ISSUE: daily window 词边界未严格断词，存在微观拼接瑕疵")
    debate.save_side(ts, side)
    
    # 队长执行四道门门二：非主矛盾次要细节驳回
    ret = debate.cmd_dismiss(ts, n, "属于边缘字符串微观拼接，不改变60s重置的核心执行决定", evidence="pool.py:122")
    assert ret == 0
    
    side_after = debate.load_side(ts)
    issue_rec = debate._issues(side_after)[str(n)]
    assert issue_rec["status"] == "resolved"
    assert "非主矛盾次要细节" in issue_rec["resolution"]
    md = (mock_debate_env / f"workspace/DEBATE_{ts}.md").read_text()
    assert "四道门机制：非主矛盾次要细节关闭" in md


def test_gate3_blocker_verification_sideline_evidence(mock_debate_env):
    ts = "1792999003.300"
    debate.append(ts, "阻断因果举证审查")
    side = debate.load_side(ts)
    n = debate.add_issue(side, "chatgpt", "ISSUE: 变量命名建议改为 rate_limit_duration")
    debate.save_side(ts, side)
    
    # 无证据时 sideline 拒绝
    with pytest.raises(SystemExit) as exc:
        debate.cmd_sideline(ts, n, "纯属命名风格差异", evidence="")
    assert "需附证据" in str(exc.value)
    
    # 附具体证据时通过
    ret = debate.cmd_sideline(ts, n, "纯属命名风格，不影响运行时行为", evidence="pool.py:120 变量仅在局部作用域消费")
    assert ret == 0
    side_after = debate.load_side(ts)
    assert debate._issues(side_after)[str(n)]["status"] == "resolved"


def test_gate4_deadlock_clause_and_force_ruling(mock_debate_env):
    ts = "1792999004.400"
    debate.append(ts, "僵局与证据收束终局判决")
    side = debate.load_side(ts)
    n = debate.add_issue(side, "claude", "ISSUE: 重试等待时间参数")
    debate.save_side(ts, side)
    
    # 未满足连续2轮无新证据与双方>=2证据时，拒绝普通 rule (返回3)
    ret_fail = debate.cmd_rule(ts, n, "裁决采纳60秒", evidence="relay.py:50")
    assert ret_fail == 3
    
    # 模拟 high 级别与 quiet 满足时的终局判决
    side = debate.load_side(ts)
    side["gate_level"] = "high"
    it = debate._issues(side)[str(n)]
    it["quiet"] = 2
    debate.save_side(ts, side)
    
    ret = debate.cmd_rule(ts, n, "四道门极速终审判决", evidence="relay.py:50 经过压测实测达标")
    assert ret == 0
    side_after = debate.load_side(ts)
    assert debate._issues(side_after)[str(n)]["status"] == "resolved"


def test_signature_rules_and_invalidation(mock_debate_env):
    ts = "1792999005.500"
    debate.append(ts, "签字规程校验")
    
    # 缺少核验行 -> 签字无效
    reply_invalid = "✅ 签字\n直接认可，方案非常好！"
    assert debate.is_signature(reply_invalid)
    assert not debate.has_verification(reply_invalid)
    
    # 包含规范核验行 -> 签字有效
    reply_valid = "✅ 签字\n核验：/home/ubuntu/openab-scheme1/bin/debate.py 运行 pytest 100% 通过\n方案无死角"
    assert debate.is_signature(reply_valid)
    assert debate.has_verification(reply_valid)
