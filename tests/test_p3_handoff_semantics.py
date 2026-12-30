"""P3: captain-change debate abort hook + TEAM_RULES 换队只停辩论驱动."""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))


def test_team_rules_handoff_stops_debate_not_all_work():
    text = (ROOT / "rules" / "TEAM_RULES.md").read_text(encoding="utf-8")
    assert "换队长只停辩论驱动" in text
    assert "禁止" in text and ("一切任务全停" in text or "全停" in text)
    assert "debate.py" in text
    assert "PROGRESS" in text
    # Must NOT tell bots to stop all engineering on captain change (Cursor-style)
    assert "换队语义（只停辩论驱动" in text


def test_captains_rules_line_mentions_debate_only(monkeypatch, tmp_path):
    import captains
    store = tmp_path / "captains.json"
    monkeypatch.setattr(captains, "STORE", store)
    store.write_text(json.dumps({
        "1792000099": {"user_id": "U1", "name": "claude", "source": "manual",
                       "msg_ts": 1.0, "at": "2026-01-01 00:00:00"}
    }))
    line = captains.rules_line("1792000099.0")
    assert "只停止驱动辩论" in line or "debate.py" in line
    assert "全停" in line  # warns against 全停 interpretation


def test_record_aborts_debate_on_captain_change(monkeypatch, tmp_path):
    import captains
    store = tmp_path / "captains.json"
    monkeypatch.setattr(captains, "STORE", store)
    store.write_text(json.dumps({
        "1792000088": {"user_id": "UOLD", "name": "claude", "source": "manual",
                       "msg_ts": 1.0, "at": "2026-01-01 00:00:00"}
    }))
    calls = []
    def fake_abort(ts, old, new):
        calls.append((ts, old, new))
    monkeypatch.setattr(captains, "_abort_debate_on_captain_change", fake_abort)
    # Same captain reaffirm — no abort
    captains.record("1792000088.0", "claude", "manual", msg_ts=2.0)
    assert calls == []
    # Real change — abort once
    captains.record("1792000088.0", "chatgpt", "manual", msg_ts=3.0)
    assert calls == [("1792000088.0", "claude", "chatgpt")]
    # First designation (no prior) — no abort
    calls.clear()
    captains.record("1792000077.0", "antigravity", "manual", msg_ts=1.0)
    assert calls == []


def test_abort_hook_calls_cmd_abort_directly(monkeypatch, tmp_path):
    """Hook must call debate.cmd_abort (bypass CLI mode_block), not subprocess."""
    import captains
    import types
    seen = []
    fake = types.ModuleType("debate")
    fake.cmd_abort = lambda ts, reason="": seen.append((ts, reason)) or 0
    monkeypatch.setitem(sys.modules, "debate", fake)
    captains._abort_debate_on_captain_change("1792000066.1", "claude", "chatgpt")
    assert seen and seen[0][0] == "1792000066.1"
    assert "claude" in seen[0][1] and "chatgpt" in seen[0][1]
