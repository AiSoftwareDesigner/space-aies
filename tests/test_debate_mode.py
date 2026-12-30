"""Debate switch / level / captain-only / task-bound signatures (管理员 2026-10-17)."""
import importlib, json, os, sys
from pathlib import Path
import pytest

BIN = Path(__file__).resolve().parents[1] / "bin"
sys.path.insert(0, str(BIN))


@pytest.fixture()
def home(tmp_path, monkeypatch):
    (tmp_path / "state" / "debate").mkdir(parents=True)
    (tmp_path / "workspace").mkdir()
    (tmp_path / "rules").mkdir()
    (tmp_path / "rules" / "CAPTAIN").write_text("cursor")
    monkeypatch.setenv("OPENAB_HOME", str(tmp_path))
    import debate_mode
    importlib.reload(debate_mode)
    return tmp_path, debate_mode


@pytest.mark.parametrize("text,want", [
    ("<@U1> 这个任务关闭辩论，直接修", {"enabled": False}),
    ("不走辩论", {"enabled": False}),
    ("辩论关", {"enabled": False}),
    ("开启辩论，辩论级别 高", {"enabled": True, "level": "high"}),
    ("辩论强度：低", {"level": "low"}),
    ("是否要开启审判辩论机制，指定关闭就不走这个", {}),
    ("辩论开始了吗", {}),
])
def test_parse(home, text, want):
    assert home[1].parse(text) == want


@pytest.mark.parametrize("text", [
    "请问你是什么模型，你是队长，然后你现在对当前消息串画布这个项目进行讨论，每个人看下代码帮我找到问题，开始",
    "大家一起审查代码并指出问题",
    "请你们分别检查这个实现，找出 bug",
])
def test_authorizes_explicit_team_code_review(home, text):
    assert home[1].authorizes(text) is True


@pytest.mark.parametrize("text", [
    "每个人看下代码了吗？",
    "有人问团队辩论怎么开启？",
    "请分析代码，但不要辩论",
])
def test_authorizes_does_not_treat_question_or_explicit_off_as_review(home, text):
    assert home[1].authorizes(text) is False


def test_default_on_mid_and_newest_wins(home):
    _, dm = home
    assert dm.get("1.1")["enabled"] is False and dm.level("1.1") == "mid"
    dm.scan_messages("1.1", [{"ts": "10", "text": "关闭辩论"}, {"ts": "20", "text": "开启辩论 辩论级别 高"},
                             {"ts": "30", "user": "UBOT", "text": "关闭辩论"}], {"UBOT"})
    assert dm.enabled("1.1") and dm.level("1.1") == "high"
    dm.record("1.1", {"enabled": False}, 5)  # older message never overrides newer
    assert dm.enabled("1.1")


def test_rules_line(home):
    _, dm = home
    assert "你不是本线程队长" in dm.rules_line("2.2", captain=False)
    assert "你是本线程唯一的队长" in dm.rules_line("2.2", captain=True)
    dm.record("2.2", {"enabled": False}, 1)
    assert "已关闭辩论" in dm.rules_line("2.2", captain=True)


def _debate(home, monkeypatch, bot=""):
    monkeypatch.delenv("OPENAB_DEBATE", raising=False)
    monkeypatch.setenv("OPENAB_BOT", bot) if bot else monkeypatch.delenv("OPENAB_BOT", raising=False)
    monkeypatch.delenv("OPENAB_SELF", raising=False)
    import debate
    importlib.reload(debate)
    monkeypatch.setattr(debate, "captain_of", lambda ts: "cursor")
    return debate


def test_debate_refused_when_off(home, monkeypatch, capsys):
    _, dm = home
    dm.record("1792000000.1", {"enabled": False}, 1)
    d = _debate(home, monkeypatch, "cursor")
    assert d.main(["review", "1792000000.1", "x"]) == 5
    assert "已关闭辩论" in capsys.readouterr().out


def test_debate_refused_for_non_captain(home, monkeypatch, capsys):
    d = _debate(home, monkeypatch, "claude")
    assert d.main(["review", "1792000000.2", "x"]) == 5
    assert "不是本线程队长" in capsys.readouterr().out


def test_review_refuses_empty_roster(home, monkeypatch):
    d = _debate(home, monkeypatch, "cursor")
    monkeypatch.setenv("OPENAB_USER_TEXT", "大家一起审查代码并指出问题")
    monkeypatch.setattr(d, "select_members", lambda ts, spec, me: [])
    with pytest.raises(SystemExit, match="没有可调用的审查成员"):
        d.main(["review", "1792000000.8", "独立审查"])


def test_low_level_skips_cross(home, monkeypatch):
    _, dm = home
    d = _debate(home, monkeypatch, "cursor")
    side = {"thread_ts": "1792000000.3", "review": {"claude": "ok"}, "cross": {}, "issues": {}}
    assert any("交叉质询" in x for x in d.sign_blockers(side, ["claude"]))
    dm.record("1792000000.3", {"level": "low"}, 1)
    assert d.sign_blockers(side, ["claude"]) == []


def test_signed_bound_to_task(home, monkeypatch):
    root, dm = home
    import thread_index as ti
    importlib.reload(ti)
    monkeypatch.setattr(ti, "ROOT", root)
    ts = "1792000000.4"
    (root / "workspace" / f"PROGRESS_{ts}.json").write_text(json.dumps({"title": "新任务"}))
    dm.record(ts, {"enabled": True}, 1)
    side = {"participants": ["cursor"], "signatures": {"cursor": {"at": "x", "task": "旧任务"}}}
    (root / "state" / "debate" / f"{ts}.json").write_text(json.dumps(side))
    assert ti.signed(ts) is False            # old signature does not carry over
    side["signatures"]["cursor"]["task"] = "新任务"
    (root / "state" / "debate" / f"{ts}.json").write_text(json.dumps(side))
    assert ti.signed(ts) is True
    dm.record(ts, {"enabled": False}, 1)
    assert ti.signed(ts) is False            # debate off -> never 已签字


def test_verified_rejects_old_turn_signature(home, monkeypatch):
    root, _ = home
    d = _debate(home, monkeypatch, "cursor")
    ts = "1792000000.5"
    (root / "workspace" / f"PROGRESS_{ts}.json").write_text(json.dumps(
        {"title": "当前任务", "turn": "2"}))
    (root / "state" / "debate" / f"{ts}.json").write_text(json.dumps({
        "participants": ["cursor"],
        "signatures": {"cursor": {"at": "2026-10-20 10:00", "sha": "0123456789abcdef",
                                    "task": "当前任务", "task_turn": "1"}},
    }))
    (root / "workspace" / f"DEBATE_{ts}.md").write_text(
        "## 签字记录（bin/debate.py 自动写入，禁止手改）\n"
        "- SIGN Cursor ✅ 签字 2026-10-20 10:00 sha=0123456789abcdef\n")
    assert d.verified(ts) == ([], ["Cursor"])


def test_focus_archives_and_resets_previous_task_state(home, monkeypatch):
    root, _ = home
    d = _debate(home, monkeypatch, "cursor")
    ts = "1792000000.6"
    (root / "workspace" / f"PROGRESS_{ts}.json").write_text(json.dumps(
        {"title": "当前任务", "turn": "22"}))
    old = {"thread_ts": ts, "task": "旧任务", "task_key": "旧任务\x1f11",
           "focus": "旧锚点", "participants": ["cursor", "claude"],
           "signatures": {"claude": {"task": "旧任务", "task_turn": "11"}},
           "review": {"claude": "ok"}, "cross": {"claude": "ok"},
           "issues": {"1": {"raiser": "claude", "status": "resolved"}}, "next_id": 2,
           "rounds": 3, "absent": {"grokbot": {"active": True}}}
    (root / "state" / "debate" / f"{ts}.json").write_text(json.dumps(old))
    assert d.cmd_focus(ts, "当前任务要决定的主矛盾", "mid") == 0
    side = json.loads((root / "state" / "debate" / f"{ts}.json").read_text())
    assert side["task"] == "当前任务" and side["task_key"] == "当前任务\x1f22"
    assert side["signatures"] == {} and side["review"] == {} and side["cross"] == {}
    assert side["issues"] == {} and side["participants"] == [] and side["rounds"] == 0
    assert side["task_history"][-1]["task"] == "旧任务"
    assert "- RESET " in (root / "workspace" / f"DEBATE_{ts}.md").read_text()


def test_thread_team_blocks_default_roster(home, monkeypatch):
    root, _ = home
    (root / "state" / "bot_ids.json").write_text(json.dumps({
        "cursor": "U0EXAMPLE003",
        "chatgpt": "U0EXAMPLE002",
        "claude": "U0EXAMPLE004",
        "antigravity": "U0EXAMPLE001",
        "workbuddy": "U0EXAMPLE007",
    }))
    (root / "workspace" / "THREAD_1793842653_TEAM.json").write_text(json.dumps({
        "do_not_use_default_roster": True,
        "enforce_in_debate_py": True,
        "members": [
            {"name": "Antigravity-think16", "user_id": "U0EXAMPLE012", "host": "think16"},
            {"name": "Claude-leishen", "user_id": "U0EXAMPLE004", "host": "leishen"},
            {"name": "Cursor-leishen", "user_id": "U0EXAMPLE003", "host": "leishen"},
            {"name": "ChatGPT-leishen", "user_id": "U0EXAMPLE002", "host": "leishen"},
            {"name": "Gemini-think16", "user_id": "U0EXAMPLE019", "host": "think16"},
            {"name": "ChatGPT-Web1", "user_id": "U0EXAMPLE009", "host": "think16"},
        ],
    }))
    d = _debate(home, monkeypatch, "cursor")
    got = d.select_members("1793842653.672819", "", "cursor")
    assert got == ["claude", "chatgpt"]
    assert d.select_members("1792000000.9", "", "cursor") == ["antigravity", "claude", "chatgpt"]
    try:
        d.select_members("1793842653.672819", "antigravity", "cursor")
    except SystemExit as exc:
        assert "antigravity" in str(exc)
    else:
        raise AssertionError("default-roster bot was accepted")
