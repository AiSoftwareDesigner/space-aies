"""Immediate ack on human @, bar bump request, duplicate-instruction merge, queued-message ack."""
import json, os, sys, time
from types import SimpleNamespace
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
import acp_common as ac

BOTS = {"antigravity": "UAGY", "claude": "UCLA"}
MSG = "<@UAGY> 当前的结论我不认可，你们签字的地方重新开始再做一次"


def home(tmp_path, monkeypatch):
    (tmp_path / "state/progress").mkdir(parents=True)
    (tmp_path / "state/bot_ids.json").write_text(json.dumps(BOTS))
    monkeypatch.setattr(ac, "ROOT", tmp_path)
    monkeypatch.setattr(ac, "ACKS", tmp_path / "state/acks.json")
    monkeypatch.setattr(ac, "TURNS", tmp_path / "state/turns")
    monkeypatch.setattr(ac, "WAKE_TURN", False)
    monkeypatch.setattr(ac, "_is_captain", lambda ts: True)
    posted = []
    api = lambda tok, method, p, get=False: posted.append((method, p)) or {"ok": True, "ts": "1"}
    return posted, api


def ctx(msg_ts, sender="UHUMAN", is_bot=False):
    return {"sender_id": sender, "channel_id": "C0EXAMPLE004", "thread_id": "1791967710.338609",
            "message_id": msg_ts, "receiver_id": "UAGY", "is_bot": is_bot}


def test_ack_once_per_message_and_passes_quiet(tmp_path, monkeypatch):
    posted, api = home(tmp_path, monkeypatch)
    out = ac.ack_human("xoxb", ctx("1792060263.460289"), MSG, api=api, wait=True)
    assert out.startswith("🇨🇳 <@UHUMAN> 收到，正在处理「当前的结论我不认可") and "进度见下方进度条" in out
    assert ac.quiet_slack(out, {"UAGY": "Antigravity"}) == out          # addressed to the human -> kept
    assert ac.ack_human("xoxb", ctx("1792060263.460289"), MSG, api=api, wait=True) == ""  # deduped
    assert len(posted) == 1 and posted[0][1]["thread_ts"] == "1791967710.338609"
    assert (tmp_path / "state/progress/bump_1791967710.338609").exists()  # bar asked to move down


def test_no_ack_for_bots_or_wake(tmp_path, monkeypatch):
    posted, api = home(tmp_path, monkeypatch)
    assert ac.ack_human("xoxb", ctx("1.1", sender="UCLA"), MSG, api=api, wait=True) == ""
    assert ac.ack_human("xoxb", ctx("1.2", is_bot=True), MSG, api=api, wait=True) == ""
    monkeypatch.setattr(ac, "WAKE_TURN", True)
    assert ac.ack_human("xoxb", ctx("1.3"), MSG, api=api, wait=True) == ""
    assert posted == []


def test_duplicate_of_pure():
    prev = {"msg": "100.0", "text": ac.visible(MSG), "started": 101.0, "ended": 0}
    assert ac.duplicate_of(prev, "200.0", MSG + " ", alive=True)
    assert not ac.duplicate_of(prev, "200.0", "<@UAGY> 换个任务：整理日志", alive=True)
    assert not ac.duplicate_of(prev, "100.0", MSG, alive=True)                 # same message
    done = dict(prev, ended=150.0)
    assert not ac.duplicate_of(done, "200.0", MSG, alive=False)               # arrived after it finished
    assert ac.duplicate_of(done, "140.0", MSG, alive=False)                   # arrived while it ran (queued)


def test_merge_duplicate_acks_and_skips(tmp_path, monkeypatch):
    posted, api = home(tmp_path, monkeypatch)
    monkeypatch.setattr(ac, "slack_api", api)
    monkeypatch.setattr(ac, "bot_token", lambda f: "xoxb")
    monkeypatch.setattr(ac, "mark_answered", lambda b, ids: None)
    first = f"<sender_context>{json.dumps(ctx('1792060263.460289'))}</sender_context>\n{MSG}"
    ac.sender_context(first)
    ac.remember_turn(ctx("1792060263.460289"), ac.LAST_TEXT)
    rec = json.loads((tmp_path / "state/turns/UAGY_1791967710.338609.json").read_text())
    rec["pid"] = os.getppid(); (tmp_path / "state/turns/UAGY_1791967710.338609.json").write_text(json.dumps(rec))
    second = f"<sender_context>{json.dumps(ctx(f'{time.time():.6f}'))}</sender_context>\n{MSG}"
    assert ac.merge_duplicate("agy", "agy-bot.token", second)
    time.sleep(0.3)
    assert any("已在处理上一条相同指令" in p.get("text", "") for m, p in posted if m == "chat.postMessage")
    other = f"<sender_context>{json.dumps(ctx(f'{time.time():.6f}'))}</sender_context>\n<@UAGY> 另一个新任务：看日志"
    assert not ac.merge_duplicate("agy", "agy-bot.token", other)


def test_progress_bump_flag_and_queued_ack(tmp_path, monkeypatch):
    posted, api = home(tmp_path, monkeypatch)
    import progress_bar as pb
    monkeypatch.setattr(pb, "STATE", tmp_path / "state/progress"); monkeypatch.setattr(pb, "BUSY", tmp_path / "state/busy")
    monkeypatch.setattr(pb, "WS", tmp_path)
    (tmp_path / "state/progress/bump_9.5").write_text("1")
    assert pb.buried({"thread_ts": "9.5", "msg_ts": "1"}, time.time(), api) == "ack"
    assert not (tmp_path / "state/progress/bump_9.5").exists()
    # queued: agy busy on MSG (msg 100); human repeats it at 200 and asks something else at 300
    (tmp_path / "state/busy").mkdir()
    (tmp_path / "state/busy/UAGY_1791967710.338609.json").write_text(json.dumps(
        {"pid": os.getpid(), "since": time.time(), "msg": "1792060100.000000", "text": ac.visible(MSG)}))
    (tmp_path / "state/progress/1791967710.338609.json").write_text(json.dumps({"channel": "C0EXAMPLE004"}))
    monkeypatch.setattr(pb.captains, "bot_ids", lambda refresh=False: BOTS)
    monkeypatch.setattr(pb, "_bot_token", lambda n: "xoxb")
    monkeypatch.setattr(pb, "captain_token", lambda ts: ("antigravity", "xoxb"))
    msgs = [{"ts": "1792060200.000000", "user": "UHUMAN", "text": MSG},
            {"ts": "1792060300.000000", "user": "UHUMAN", "text": "<@UAGY> 另外把日志也整理一下"},
            {"ts": "1792060310.000000", "user": "UCLA", "bot_id": "B", "text": "<@UAGY> bot"}]
    api2 = lambda tok, method, p, get=False: {"ok": True, "messages": msgs} if method == "conversations.replies" \
        else posted.append((method, p)) or {"ok": True}
    pb._ACK_SCAN.clear()
    assert pb.ack_queued(time.time(), api2) == 2
    texts = [p["text"] for m, p in posted if m == "chat.postMessage"]
    assert "已在处理上一条相同指令" in texts[0] and "不等当前回合结束" in texts[1]
    side = json.loads((tmp_path / "state/side/UAGY_1791967710.338609.json").read_text())
    assert "1792060300.000000" in side and side["1792060300.000000"]["status"] == "pending"
    assert all(t.startswith("🇨🇳 <@UHUMAN>") for t in texts)
    pb._ACK_SCAN.clear()
    assert pb.ack_queued(time.time(), api2) == 0                               # deduped


def test_side_lane_posts_then_skips(tmp_path, monkeypatch):
    monkeypatch.setattr(ac, "ROOT", tmp_path)
    ctx = {"sender_id": "UHUMAN", "channel_id": "C0EXAMPLE004", "thread_id": "1791967710.338609",
           "message_id": "1792060300.000000", "receiver_id": "UAGY", "is_bot": False}
    assert ac.offer_side(ctx, "<@UAGY> 另外把日志也整理一下")
    assert ac.side_skip(["1792060300.000000"]) is False          # pending is handed to the normal path
    assert ac.claim_side("UAGY", "1791967710.338609") is None    # stolen, not claimed twice
    assert ac.offer_side(ctx, "<@UAGY> 再看一眼") is False        # same message id is not queued twice
    ctx2 = dict(ctx, message_id="1792060400.000000")
    assert ac.offer_side(ctx2, "<@UAGY> 这条要先回")
    item = ac.claim_side("UAGY", "1791967710.338609")
    assert item and item["status"] == "running" and item["msg"] == "1792060400.000000"
    posted = []
    monkeypatch.setattr(ac, "run_side_model", lambda token_file, row: "旁路先回复完毕")
    monkeypatch.setattr(ac, "post_side_reply", lambda token, channel, ts, text: posted.append(text) or True)
    monkeypatch.setattr(ac, "mark_answered", lambda bot, ids: None)
    ac.deliver_side("cursor-bot.token", "xoxb", item)
    assert posted == ["旁路先回复完毕"]
    assert ac.side_skip(["1792060400.000000"]) is True


def test_chatgpt_side_lane_uses_app_pool_and_rotates_accounts(tmp_path, monkeypatch):
    (tmp_path / "workspace").mkdir()
    (tmp_path / "rules").mkdir()
    (tmp_path / "state/side/prompts").mkdir(parents=True)
    monkeypatch.setattr(ac, "ROOT", tmp_path)
    monkeypatch.setattr(ac, "apply_proxy", lambda env, bot: env)
    monkeypatch.setenv("BOTS_REAL_HOME", str(tmp_path))
    events = []
    fake_pool = SimpleNamespace(
        adopt_current_login=lambda: "",
        load_config=lambda: {"accounts": [{"name": "acct1"}, {"name": "acct2"}]},
        pick=lambda thread, cfg=None: ["acct1", "acct2"],
        home=lambda name: f"/pool/{name}",
        verdict=lambda text: "quota" if "usage limit" in text else "",
        record_error=lambda name, why: events.append(("error", name, why)),
        record_ok=lambda name, thread: events.append(("ok", name, thread)),
    )
    monkeypatch.setitem(sys.modules, "pool", fake_pool)
    calls = []
    def run(cmd, cwd, env, capture_output, text, timeout, start_new_session):
        calls.append((cmd, env.copy(), timeout))
        if env.get("CHATGPT_ACCOUNT_NAME") == "acct1":
            return SimpleNamespace(returncode=1, stdout="", stderr="usage limit")
        return SimpleNamespace(returncode=0, stdout='{"type":"result","text":"检查完成"}', stderr="")
    monkeypatch.setattr(ac.subprocess, "run", run)
    reply = ac.run_side_model("chatgpt-bot.token", {
        "receiver_id": "U0EXAMPLE018", "msg": "10.1", "channel": "C1", "thread": "10.0",
        "sender_id": "UHUMAN", "text": "检查当前任务",
    })
    assert reply == "检查完成"
    assert [c[1].get("CHATGPT_ACCOUNT_NAME") for c in calls] == ["acct1", "acct2"]
    assert all("--json" in c[0] for c in calls)
    assert events[0][0:2] == ("error", "acct1") and events[1] == ("ok", "acct2", "10.0")
