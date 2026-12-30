"""Regression tests for preventing non-captain bots from substituting captain reports via ACK/side lanes."""
import json
import sys
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
import acp_common as ac  # noqa: E402

BOTS = {"antigravity": "UAGY", "geminiweb": "UGEM"}


def _setup(tmp_path, monkeypatch, is_cap=False):
    (tmp_path / "state/progress").mkdir(parents=True)
    (tmp_path / "state/bot_ids.json").write_text(json.dumps(BOTS), encoding="utf-8")
    monkeypatch.setattr(ac, "ROOT", tmp_path)
    monkeypatch.setattr(ac, "ACKS", tmp_path / "state/acks.json")
    monkeypatch.setattr(ac, "TURNS", tmp_path / "state/turns")
    monkeypatch.setattr(ac, "WAKE_TURN", False)
    monkeypatch.setattr(ac, "_is_captain", lambda ts: is_cap)
    import captains
    monkeypatch.setattr(captains, "ROOT", tmp_path)
    posted = []
    api = lambda tok, method, p, get=False: posted.append((method, p)) or {"ok": True, "ts": "1"}
    return posted, api


def test_captain_bot_report_mentioning_member_does_not_trigger_ack(tmp_path, monkeypatch):
    posted, api = _setup(tmp_path, monkeypatch, is_cap=False)
    import captains
    monkeypatch.setattr(captains, "captain", lambda ts: {"user_id": "UGEM", "name": "geminiweb"})
    monkeypatch.setattr(captains, "is_me", lambda ts, me=None: False)

    ctx = {
        "sender_id": "UGEM",
        "channel_id": "C0EXAMPLE002",
        "thread_id": "1795534061.232309",
        "message_id": "1795594254.103709",
        "receiver_id": "UAGY",
        "is_bot": True,
    }
    gemini_report = "回复 16:07 的消息「队长，你现在是什么进度了呢」已由副队长 <@UAGY> 接单修改"
    assert ac.ack_human("xoxb", ctx, gemini_report, api=api, wait=True) == ""
    assert ac.ack_text(ctx, gemini_report, captain=False) == ""
    assert posted == []


def test_human_asking_captain_progress_does_not_trigger_member_report(tmp_path, monkeypatch):
    posted, api = _setup(tmp_path, monkeypatch, is_cap=False)
    ctx = {
        "sender_id": "UHUMAN",
        "channel_id": "C0EXAMPLE002",
        "thread_id": "1795534061.232309",
        "message_id": "1795594300.000100",
        "receiver_id": "UAGY",
        "is_bot": False,
    }
    assert ac.ack_human("xoxb", ctx, "队长，你现在是什么进度了呢", api=api, wait=True) == ""
    assert posted == []


def test_human_explicitly_calling_member_bot_progress_still_works(tmp_path, monkeypatch):
    posted, api = _setup(tmp_path, monkeypatch, is_cap=False)
    import captains
    monkeypatch.setattr(captains, "bots", lambda: [{"name": "antigravity", "bot_id": "UAGY"}])
    monkeypatch.setattr(captains, "is_me", lambda ts, me=None: False)
    ctx = {
        "sender_id": "UHUMAN",
        "channel_id": "C0EXAMPLE002",
        "thread_id": "1795534061.232309",
        "message_id": "1795594350.000200",
        "receiver_id": "UAGY",
        "is_bot": False,
    }
    fake_report = "【Antigravity 组员汇报】当前正在执行本子任务，整体已完成 1/2 项核验。"
    with mock.patch.object(ac, "fast_progress_report", return_value=fake_report):
        out = ac.ack_human("xoxb", ctx, "你现在做到哪了，进度如何", api=api, wait=True)
    assert "Antigravity 组员汇报" in out
    assert len(posted) == 1


def test_quiet_slack_depings_bot_uid_in_human_channel(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch, is_cap=True)
    import captains
    monkeypatch.setattr(captains, "is_me", lambda ts, me=None: True)
    ctx = {
        "sender_id": "UHUMAN",
        "channel_id": "C0EXAMPLE002",
        "thread_id": "1795534061.232309",
        "receiver_id": "UGEM",
        "is_bot": False,
    }
    out = ac.quiet_slack("<@UHUMAN> 已由副队长 <@UAGY> 接单修改底层脚本", ctx=ctx)
    assert "<@UAGY>" not in out
    assert "<@U0EXAMPLE001>" not in out
    assert "@Antigravity" in out or "@antigravity" in out
