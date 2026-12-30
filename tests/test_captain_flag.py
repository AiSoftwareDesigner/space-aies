"""管理员 2026-10-17：同一线程多个 bot 带 🇨🇳。旗子只由 captains.json 决定，点名立即生效。"""
import sys, importlib
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))


def _cap(tmp_path, monkeypatch):
    import captains
    importlib.reload(captains)
    monkeypatch.setattr(captains, "STORE", tmp_path / "captains.json")
    monkeypatch.setattr(captains, "bot_ids", lambda refresh=False: {"antigravity": "U0TAGY001", "geminiweb": "U0TGEM001", "grokbot": "U0TGRK001"})
    return captains


def test_non_captain_flag_stripped(tmp_path, monkeypatch):
    c = _cap(tmp_path, monkeypatch)
    c.record("100.1", "<@U0TGEM001>", "auto", 1.0)
    assert c.flag(":cn: 我是 Antigravity", "100.1", "antigravity") == "我是 Antigravity"
    assert c.flag("🇨🇳 🇨🇳 hi", "100.1", "antigravity") == "hi"
    assert c.flag("hi", "100.1", "geminiweb") == "🇨🇳 hi"
    assert c.flag(":cn: hi", "100.1", "geminiweb") == "🇨🇳 hi"   # 恰好一面


def test_designation_takes_effect_before_ack(tmp_path, monkeypatch):
    c = _cap(tmp_path, monkeypatch)
    c.record("100.1", "<@U0TAGY001>", "auto", 1.0)
    c.note_designation("100.1", "<@U0TGRK001> 你来做队长，然后帮我审核", "2.0")
    assert c.is_me("100.1", "grokbot") and not c.is_me("100.1", "antigravity")
    assert c.note_designation("100.1", "随便聊聊", "3.0") is None
    c.note_designation("100.1", "<@U0TAGY001> 你作为队长", "1.5")       # 旧消息不覆盖新点名
    assert c.is_me("100.1", "grokbot")


def test_live_check_catches_two_flags(monkeypatch):
    import live_check, captains
    monkeypatch.setattr(captains, "bot_ids", lambda refresh=False: {"antigravity": "U0TAGY001", "geminiweb": "U0TGEM001"})
    monkeypatch.setattr(captains, "default", lambda: {"user_id": "U0TAGY001"})
    msgs = [{"ts": "1.0", "user": "U0THUM001", "text": "<@U0TGEM001> 你作为队长，看下报告"},
            {"ts": "2.0", "user": "U0TGEM001", "text": "🇨🇳 收到"},
            {"ts": "3.0", "user": "U0TAGY001", "text": ":cn: 我是 Antigravity"},
            {"ts": "4.0", "user": "U0TAGY001", "text": "我是 Antigravity，引用 :cn: 任务进度 不算"}]
    bad = live_check.flag_check(msgs)
    assert [b["bot"] for b in bad] == ["antigravity"] and bad[0]["captain"] == "geminiweb"


def test_quoted_designation_ignored(tmp_path, monkeypatch):
    """管理员 2026-10-17：粘贴/引用的旧消息里的「你是队长」不算点名。"""
    c = _cap(tmp_path, monkeypatch)
    pasted = ("<@U0TGRK001> 你帮我看下这个 gemini，从来没有成功对话超过3次的\n*Project Maintainer*  [中午 12:21]\n"
              "<@U0TGEM001> 请你帮我重新执行一次review测试例，你是队长，然后你可以阅读一下当前对话历史\n")
    assert c.detect(pasted) == ""
    assert c.detect("<@U0TGRK001> 看下这个\n[下午 12:45]\n<@U0TGEM001> 你是队长") == ""
    assert c.detect("<@U0TGRK001> 看下\n&gt; <@U0TGEM001> 你是队长\n&gt; 好的") == ""
    assert c.detect("<@U0TGRK001> 看下\n> <@U0TGEM001> 你是队长") == ""
    # 自己写的点名照常生效（引用在后面也不影响前面的点名）
    assert c.detect("<@U0TGEM001> 你是队长，然后看下历史") == "<@U0TGEM001>"
    assert c.detect("<@U0TGRK001> 你来做队长\n*Project Maintainer*  [中午 12:21]\n<@U0TGEM001> 你是队长") == "<@U0TGRK001>"
    assert c.detect("队长是 <@U0TAGY001>，[12:30] 前做完") == "<@U0TAGY001>"


def test_stripped_self_mention_uses_receiver(tmp_path, monkeypatch):
    """OpenAB 剥掉 <@me> 后正文只剩「你是队长」：必须用 receiver_id 落盘，且禁止写死某 bot。"""
    c = _cap(tmp_path, monkeypatch)
    assert c.detect("你是队长") == ""
    assert c.detect("你是队长", receiver_id="U0TGRK001") == "<@U0TGRK001>"
    assert c.detect("你来做队长，开始干活", receiver_id="U0TGEM001") == "<@U0TGEM001>"
    # 正文仍带 mention 时优先用正文，不盲信 receiver
    assert c.detect("<@U0TAGY001> 你是队长", receiver_id="U0TGRK001") == "<@U0TAGY001>"
    rec = c.note_designation("1793072023.953769", "你是队长", "1793072023.953769", receiver_id="U0TGRK001")
    assert rec and rec["user_id"] == "U0TGRK001" and rec["name"] == "grokbot"
    assert c.is_me("1793072023.953769", "grokbot")
    # 换点名：另一个 receiver
    c.note_designation("1793072023.953769", "你现在是队长", "1793072100.1", receiver_id="U0TGEM001")
    assert c.is_me("1793072023.953769", "geminiweb") and not c.is_me("1793072023.953769", "grokbot")
