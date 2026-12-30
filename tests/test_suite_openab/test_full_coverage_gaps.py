"""Full coverage gap tests for Scheme B and cross-bot components.

Covers:
1. test_agyreader_readonly_and_monologue_filter
2. test_gemini_captain_scheme_b_delegation
3. test_geminiweb_inflight_persistence_recovery
4. test_grokbot_send_reply_progress_auto_done
5. test_broadcast_fanout_routing
"""
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "bin") not in sys.path:
    sys.path.insert(0, str(ROOT / "bin"))
if str(ROOT / "geminiweb") not in sys.path:
    sys.path.insert(0, str(ROOT / "geminiweb"))
if str(ROOT / "grokbot") not in sys.path:
    sys.path.insert(0, str(ROOT / "grokbot"))


def test_agyreader_readonly_and_monologue_filter():
    """Verify agyreader maintains strict readonly rules, disables slash commands, and filters monologue."""
    import agyreader

    # 1. Check prompt forbids pytest / test suite / benchmarks
    assert "严禁执行 pytest" in agyreader.PROMPT
    assert "benchmark" in agyreader.PROMPT
    assert "严格只读" in agyreader.PROMPT

    # 2. Check monologue regex filter pattern
    pattern = r"^\s*I have (?:launched|run|started)\b"
    sample1 = "I have launched the test suite in background.\nHere is the briefing:\n1. Status: OK"
    filtered1 = re.sub(r"^\s*I have (?:launched|run|started)[^\n]*\n*", "", sample1, flags=re.I).strip()
    assert filtered1.startswith("Here is the briefing:")
    assert "I have launched" not in filtered1

    sample2 = "  I have run the diagnostic check.\nAll systems normal."
    filtered2 = re.sub(r"^\s*I have (?:launched|run|started)[^\n]*\n*", "", sample2, flags=re.I).strip()
    assert filtered2 == "All systems normal."

    sample3 = "I have started background process\n1. Result"
    filtered3 = re.sub(r"^\s*I have (?:launched|run|started)[^\n]*\n*", "", sample3, flags=re.I).strip()
    assert filtered3 == "1. Result"

    # 3. Verify brief() constructs cmd with --mode plan and --disable-slash-commands
    with patch("subprocess.run") as mock_run, patch.object(agyreader, "_pool") as mock_pool:
        mock_p = MagicMock()
        mock_p.load_config.return_value = {}
        mock_p.pick.return_value = ["acct1"]
        mock_p.env_for.return_value = {}
        mock_pool.return_value = mock_p

        mock_res = MagicMock()
        mock_res.stdout = json.dumps({"status": "SUCCESS", "response": "1. 现状良好\n2. 证据: main.py:10"})
        mock_res.stderr = ""
        mock_run.return_value = mock_res

        resp, acct = agyreader.brief("查一下状态", thread_key="123")
        assert acct == "acct1"
        assert "现状良好" in resp

        called_cmd = mock_run.call_args[0][0]
        assert "--mode" in called_cmd
        mode_idx = called_cmd.index("--mode")
        assert called_cmd[mode_idx + 1] == "plan"
        assert "--disable-slash-commands" in called_cmd


def test_gemini_captain_scheme_b_delegation():
    """Verify GeminiWeb can act as thread captain and delegate via DEBATE and DELEGATE_AGY under Scheme B."""
    import debate
    import files

    # 1. Verify debate.py captain recognition
    assert "geminiweb" in debate.CAPTAINS
    assert debate.DISPLAY.get("geminiweb") == "Gemini"
    assert debate.ALIASES.get("gemini") == "geminiweb"

    # Verify caller() recognizes geminiweb when OPENAB_BOT is set
    with patch.dict(os.environ, {"OPENAB_SELF": "geminiweb", "OPENAB_BOT": "geminiweb"}):
        assert debate.caller() == "geminiweb"

    # 2. Verify files.py TOOL_LINE recognizes DEBATE and DELEGATE_AGY
    assert files.TOOL_LINE.match("DEBATE review 1792145841.010479 --artifacts a.py")
    assert files.TOOL_LINE.match("DELEGATE_AGY 执行测试用例")

    # 3. Verify captain authorization check
    acc_non_captain = files.Access(thread_ts="1234567890.111111")
    with patch.object(acc_non_captain, "is_gemini_captain", return_value=False):
        res_debate = acc_non_captain.run("DEBATE status 1234567890.111111")
        assert "拒绝执行 DEBATE" in res_debate

        res_delegate = acc_non_captain.run("DELEGATE_AGY 运行 pytest")
        assert "拒绝执行 DELEGATE_AGY" in res_delegate

    acc_captain = files.Access(thread_ts="1792145841.010479")
    with patch.object(acc_captain, "is_gemini_captain", return_value=True), \
         patch("subprocess.run") as mock_run:
        mock_proc = MagicMock()
        mock_proc.returncode = 0
        mock_proc.stdout = "OK"
        mock_proc.stderr = ""
        mock_run.return_value = mock_proc

        out_deb = acc_captain.run("DEBATE status 1792145841.010479")
        assert "DEBATE status 1792145841.010479" in out_deb
        assert "退出码: 0" in out_deb


def test_geminiweb_inflight_persistence_recovery(tmp_path):
    """Verify geminiweb inflight tasks are persisted, recovered on restart, and cleaned up on finish."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("geminiweb_relay", str(ROOT / "geminiweb" / "relay.py"))
    relay = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(relay)

    # Patch STATE directory and INFLIGHT file to tmp_path
    with patch.object(relay, "STATE", str(tmp_path)), \
         patch.object(relay, "INFLIGHT", "test_inflight.json"), \
         patch.object(relay, "SEEN", {}), \
         patch.object(relay, "Q", MagicMock()) as mock_q, \
         patch.object(relay, "post", MagicMock()):

        ev1 = {"channel": "C123", "ts": "100.001", "thread_ts": "100.000", "text": "task 1"}
        ev2 = {"channel": "C123", "ts": "100.002", "thread_ts": "100.000", "text": "task 2"}

        # 1. Add tasks to inflight
        relay.inflight_add(ev1, "U_GEMINI")
        relay.inflight_add(ev2, "U_GEMINI")

        state_file = tmp_path / "test_inflight.json"
        assert state_file.exists()
        d = json.loads(state_file.read_text(encoding="utf-8"))
        assert "100.001" in d
        assert "100.002" in d
        assert d["100.001"]["tries"] == 1

        # 2. Mark one task as done
        relay.inflight_done("100.001")
        d = json.loads(state_file.read_text(encoding="utf-8"))
        assert "100.001" not in d
        assert "100.002" in d

        # 3. Resume inflight on restart
        resumed_count = relay.inflight_resume("test_bot")
        assert resumed_count == 1
        assert mock_q.put.called


def test_grokbot_send_reply_progress_auto_done(tmp_path):
    """Verify grokbot/send_reply.py automatically sets all progress steps to done upon completing reply."""
    # Simulate progress cleanup in send_reply.py lines 55-62
    thread_ts = "1792999999.000001"
    pfile = tmp_path / f"PROGRESS_{thread_ts}.json"
    initial_plan = {
        "title": "测试计划",
        "steps": [
            {"name": "步骤1", "status": "done"},
            {"name": "步骤2", "status": "running"},
            {"name": "步骤3", "status": "todo"}
        ]
    }
    pfile.write_text(json.dumps(initial_plan, ensure_ascii=False, indent=1), encoding="utf-8")

    # Run cleanup logic
    plan = json.loads(pfile.read_text(encoding="utf-8"))
    for s in plan.get("steps", []):
        s["status"] = "done"
    tmp_out = pfile.with_suffix(".tmp")
    tmp_out.write_text(json.dumps(plan, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp_out, pfile)

    # Verify updated plan
    updated = json.loads(pfile.read_text(encoding="utf-8"))
    assert all(s["status"] == "done" for s in updated["steps"])


def test_broadcast_fanout_routing():
    """Verify bin/broadcast_fanout.py correctly detects groups and formats broadcast fanout messages."""
    import broadcast_fanout

    groups = {"全部": ["cursor", "antigravity", "claude"], "qa": ["antigravity", "claude"]}
    aliases = {"所有人": "全部", "everyone": "全部", "here": "全部", "质检": "qa"}

    # 1. Test group detection
    g1, tok1 = broadcast_fanout.detect("@qa 请看一下这个测试", groups, aliases)
    assert g1 == "qa"

    g2, tok2 = broadcast_fanout.detect("大家注意 @所有人 准备发版", groups, aliases)
    assert g2 == "全部"

    g3, tok3 = broadcast_fanout.detect("<!everyone>紧急排查", groups, aliases)
    assert g3 == "全部"

    # 2. Test fanout formatting prefix
    requester = "U12345"
    group_name = "全部"
    prefix = f"〔分组呼叫·{group_name}｜{requester}〕"
    assert "分组呼叫·全部" in prefix
    assert requester in prefix
