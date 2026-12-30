"""Regression tests for:
1) Incidental @mentions after「你是队长」(without explicit team restriction) must NOT create THREAD_*_TEAM.json lock.
2) Explicit team clauses (e.g. 「团队成员为 @A」「请团结队员 @A @B」) DO lock THREAD_*_TEAM.json.
3) Captaincy handover on a genuinely locked thread keeps the outgoing captain in members and removes the new captain.
4) acp_common.thread_roster_line() recovers legacy locked files where captain != self_uid, never traps solo-lock in BC self-dispatch, and lists whole leishen team when unlocked & whole-team prompt is used.
"""
from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
BIN_DIR = TESTS_DIR.parent / "bin"


def _setup(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("OPENAB_HOME", str(tmp_path))
    if str(BIN_DIR) not in sys.path:
        sys.path.insert(0, str(BIN_DIR))
    (tmp_path / "workspace").mkdir(parents=True, exist_ok=True)
    (tmp_path / "state" / "progress").mkdir(parents=True, exist_ok=True)
    (tmp_path / "state" / "thread_rosters").mkdir(parents=True, exist_ok=True)
    (tmp_path / "rules").mkdir(parents=True, exist_ok=True)
    (tmp_path / "team" / "constitution").mkdir(parents=True, exist_ok=True)
    (tmp_path / "team" / "constitution" / "VICE_CAPTAIN").write_text("cursor\n", encoding="utf-8")
    (tmp_path / "rules" / "CAPTAIN").write_text("antigravity\n", encoding="utf-8")
    bots_cfg = [
        {"name": "cursor", "backend": "cursor", "token": "cursor", "bot_id": "U0CUR001"},
        {"name": "antigravity", "backend": "agy", "token": "agy", "bot_id": "U0AGY001"},
        {"name": "claude", "backend": "claude", "token": "claude", "bot_id": "U0CLD001"},
        {"name": "workbuddy", "backend": "workbuddy", "token": "workbuddy", "bot_id": "U0WB0001"},
        {"name": "geminiweb", "backend": "geminiweb", "token": "geminiweb", "bot_id": "U0GW0001"},
        {"name": "chatgptweb", "backend": "chatgptweb", "token": "chatgptweb", "bot_id": "U0CW0001"},
    ]
    (tmp_path / "bots.json").write_text(json.dumps(bots_cfg), encoding="utf-8")
    (tmp_path / "state" / "bot_ids.json").write_text(
        json.dumps({b["name"]: b["bot_id"] for b in bots_cfg}), encoding="utf-8"
    )
    (tmp_path / "rules" / "groups.json").write_text(
        json.dumps({"groups": {"leishen": {"members": [b["bot_id"] for b in bots_cfg]}}}),
        encoding="utf-8",
    )
    for mod in ("captains", "backchannel", "acp_common"):
        if mod in sys.modules:
            del sys.modules[mod]
    import captains, backchannel, acp_common
    importlib.reload(captains)
    importlib.reload(backchannel)
    importlib.reload(acp_common)
    return captains, backchannel, acp_common


def test_incidental_mention_after_captain_appoint_never_locks_team(tmp_path, monkeypatch):
    cap, bc, _ = _setup(tmp_path, monkeypatch)
    msg = "<@U0WB0001> 你是队长，请你帮我到think16主机上看下tps-robot测试方案，然后我看 <@U0AGY001> 已经总结好了，请你直接将结论给队长"
    assert bc.parse_temp_team(msg) == []
    cap.note_designation("1796609949.810449", msg, 1796610152.396739)
    assert not (tmp_path / "workspace" / "THREAD_1796609949_TEAM.json").exists()
    assert not (tmp_path / "state" / "thread_rosters" / "1796609949.json").exists()


def test_explicit_team_clause_still_locks_and_reconciles_on_handover(tmp_path, monkeypatch):
    cap, bc, ac = _setup(tmp_path, monkeypatch)
    msg1 = "<@U0WB0001> 你是队长，当前团队成员为 <@U0AGY001>"
    assert bc.parse_temp_team(msg1) == ["U0AGY001"]
    cap.note_designation("1797000001.100", msg1, 100.0)
    team_file = tmp_path / "workspace" / "THREAD_1797000001_TEAM.json"
    assert team_file.is_file()
    d1 = json.loads(team_file.read_text(encoding="utf-8"))
    assert d1["captain"]["user_id"] == "U0WB0001"
    assert [m["user_id"] for m in d1["members"]] == ["U0AGY001"]

    # Now human transfers captaincy to U0AGY001 (even with <@me> stripped via receiver_id) without re-naming members
    msg2 = "你是队长，继续推进"
    cap.note_designation("1797000001.100", msg2, 200.0, receiver_id="U0AGY001")
    d2 = json.loads(team_file.read_text(encoding="utf-8"))
    assert d2["captain"]["user_id"] == "U0AGY001"
    assert [m["user_id"] for m in d2["members"]] == ["U0WB0001"]
    roster_fast = json.loads((tmp_path / "state" / "thread_rosters" / "1797000001.json").read_text(encoding="utf-8"))
    assert roster_fast["leishen_local_bots"] == ["workbuddy"]

    ctx = {"channel_id": "C0TEST001", "thread_id": "1797000001.100", "receiver_id": "U0AGY001"}
    roster_text = ac.thread_roster_line(ctx)
    assert "U0WB0001" in roster_text and "0 名外部成员" not in roster_text


def test_legacy_unreconciled_lock_and_true_solo_lock_safety(tmp_path, monkeypatch):
    cap, bc, ac = _setup(tmp_path, monkeypatch)
    # 1) Legacy unreconciled file where captain=U0WB0001, members=[U0AGY001], now U0AGY001 runs thread_roster_line
    team_file = tmp_path / "workspace" / "THREAD_1797000002_TEAM.json"
    team_file.write_text(json.dumps({
        "thread_ts": "1797000002.100",
        "captain": {"name": "workbuddy", "user_id": "U0WB0001"},
        "members": [{"name": "antigravity", "user_id": "U0AGY001"}],
        "do_not_use_default_roster": True,
    }), encoding="utf-8")
    ctx = {"channel_id": "C0TEST001", "thread_id": "1797000002.100", "receiver_id": "U0AGY001"}
    line = ac.thread_roster_line(ctx)
    assert "U0WB0001" in line and "0 名外部成员" not in line

    # 2) Genuine solo lock (captain=U0AGY001, members=[U0AGY001]): warn against self-dispatch & do not phase-block human answer
    team_file_solo = tmp_path / "workspace" / "THREAD_1797000003_TEAM.json"
    team_file_solo.write_text(json.dumps({
        "thread_ts": "1797000003.100",
        "captain": {"name": "antigravity", "user_id": "U0AGY001"},
        "members": [{"name": "antigravity", "user_id": "U0AGY001"}],
        "do_not_use_default_roster": True,
    }), encoding="utf-8")
    cap.record("1797000003.100", "antigravity", "human", 100.0)
    monkeypatch.setenv("OPENAB_USER_TEXT", "请你带领你的团队成员分析")
    ctx_solo = {"channel_id": "C0TEST001", "thread_id": "1797000003.100", "receiver_id": "U0AGY001"}
    solo_line = ac.thread_roster_line(ctx_solo)
    assert "严禁把分工子任务派发给自己" in solo_line
    assert ac._team_phase_blocks_human_answer(ctx_solo, "详细结论" * 200) is None


def test_unlocked_whole_team_prompt_shows_leishen_roster(tmp_path, monkeypatch):
    _, _, ac = _setup(tmp_path, monkeypatch)
    monkeypatch.setattr(ac, "slack_api", lambda *a, **kw: {"ok": True, "messages": [{"user": "U0WB0001", "text": "ok"}]})
    monkeypatch.setattr("captains.my_token", lambda: "xoxb-test")
    monkeypatch.setenv("OPENAB_USER_TEXT", "请你帮我带领你的团队成员帮我阅读一下方案，我需要你们每个人都去阅读一下")
    ctx = {"channel_id": "C0TEST001", "thread_id": "1797000004.100", "receiver_id": "U0AGY001"}
    line = ac.thread_roster_line(ctx)
    for uid in ("U0CUR001", "U0CLD001", "U0WB0001", "U0GW0001", "U0CW0001"):
        assert uid in line
    assert "U0AGY001" not in line
