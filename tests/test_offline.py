"""Offline handling: down unit, stale busy marker, missed mention, absent debate member."""
import json, os, subprocess, sys, textwrap, time
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
import openab_watchdog as wd
import missed_mentions as mm
import progress_bar as pb


def _wd_home(tmp_path, monkeypatch, active="inactive"):
    (tmp_path / "state/busy").mkdir(parents=True)
    (tmp_path / "logs").mkdir()
    (tmp_path / "state/bot_ids.json").write_text(json.dumps({"cursor": "UCUR", "claude": "UCLA"}))
    monkeypatch.setattr(wd, "ROOT", tmp_path); monkeypatch.setattr(wd, "STATE_PATH", tmp_path / "state/watchdog.json")
    monkeypatch.setattr(wd, "LOG", tmp_path / "logs/watchdog.log"); monkeypatch.setattr(wd, "BUSY", tmp_path / "state/busy")
    monkeypatch.setattr(wd, "BOTS", {"cursor": "cursor", "claude": "claude"}); monkeypatch.setattr(wd, "HELPERS", [])
    calls = []
    def sh(*a):
        calls.append(a)
        if a[1:3] == ("--user", "is-enabled"): return "enabled"
        if a[1:3] == ("--user", "is-active"): return active if a[3] == "openab-claude" else "active"
        return ""
    monkeypatch.setattr(wd, "sh", sh)
    monkeypatch.setattr(wd, "journal", lambda u, since="-2h": [(time.time() - 60, "INFO Slack Socket Mode connected")])
    monkeypatch.setattr(wd, "auth_check", lambda b: ("ok", "U"))
    monkeypatch.setattr(wd, "active_since", lambda u: 1000.0)
    monkeypatch.setattr(wd, "zombies", lambda u: [])
    return calls


def restarts(calls):
    return [c[3] for c in calls if c[1:3] == ("--user", "restart")]


def test_down_unit_restart_backoff_and_critical(tmp_path, monkeypatch):
    calls = _wd_home(tmp_path, monkeypatch)
    wd.main()
    assert restarts(calls) == ["openab-claude"]
    wd.main()                                     # backoff: no immediate second restart
    assert restarts(calls) == ["openab-claude"]
    st = json.loads((tmp_path / "state/watchdog.json").read_text())
    st["bots"]["claude"]["restarts"] = [time.time() - 3000, time.time() - 2000, time.time() - 1000]
    (tmp_path / "state/watchdog.json").write_text(json.dumps(st))
    wd.main()
    assert restarts(calls) == ["openab-claude"]
    assert "CRITICAL claude" in (tmp_path / "logs/watchdog.log").read_text()
    assert json.loads((tmp_path / "state/watchdog.json").read_text())["bots"]["claude"]["healthy"] is False


def test_recovery_records_outage(tmp_path, monkeypatch):
    calls = _wd_home(tmp_path, monkeypatch)
    monkeypatch.setitem(sys.modules, "missed_mentions", type(sys)("mm_stub"))
    sys.modules["missed_mentions"].process = lambda st: st.__setitem__("scanned", list(st["outages"]))
    wd.main()
    calls.clear()
    monkeypatch.setattr(wd, "sh", lambda *a: "enabled" if a[2] == "is-enabled" else "active")
    wd.main()
    st = json.loads((tmp_path / "state/watchdog.json").read_text())
    assert st["bots"]["claude"]["healthy"] and st["scanned"][0]["bot"] == "claude"


def test_socket_verdict():
    now = 10000.0
    assert wd.socket_verdict([(now - 50, "Slack Socket Mode connected")], now)[0] == "ok"
    down = [(now - 900, "Slack Socket Mode connected"), (now - 600, "ERROR websocket disconnected")]
    assert wd.socket_verdict(down, now)[0] == "down"
    loop = [(now - 30 * i, "connecting to Slack Socket Mode url=x") for i in range(8)]
    assert wd.socket_verdict(loop, now)[0] == "loop"


def test_stale_busy_marker(tmp_path, monkeypatch):
    calls = _wd_home(tmp_path, monkeypatch, active="active")
    dead = tmp_path / "state/busy/UCLA_1792000000.1.json"
    dead.write_text(json.dumps({"pid": 999999, "since": time.time()}))
    hung = tmp_path / "state/busy/UCUR_1792000000.2.json"
    hung.write_text(json.dumps({"pid": os.getpid(), "since": time.time() - 9000}))
    wd.main()
    assert not dead.exists()                      # orphan cleaned
    assert restarts(calls) == ["openab-cursor"]   # hung turn past hard cap -> restart
    assert "orphan busy marker" in (tmp_path / "logs/watchdog.log").read_text()


def test_missed_mention_scan_and_dedupe(tmp_path, monkeypatch):
    (tmp_path / "state").mkdir()
    (tmp_path / "state/bot_ids.json").write_text(json.dumps({"claude": "UCLA", "cursor": "UCUR"}))
    (tmp_path / "claude-bot.token").write_text("xoxb-test")
    monkeypatch.setattr(mm, "ROOT", tmp_path); monkeypatch.setattr(mm, "QUEUE", tmp_path / "state/missed-mentions.json")
    monkeypatch.setattr(mm, "LOG", tmp_path / "log.txt")
    t = 1792000000.0
    root = {"ts": f"{t:.6f}", "user": "UHUMAN", "text": "hi", "reply_count": 3, "latest_reply": f"{t + 30:.6f}"}
    replies = [root,
               {"ts": f"{t + 10:.6f}", "user": "UHUMAN", "text": "<@UCLA> 看下这个"},          # missed
               {"ts": f"{t + 20:.6f}", "user": "UHUMAN", "text": "<@UCLA> 第二个",
                "reactions": [{"name": "eyes", "users": ["UCLA"]}]},   # reaction = received only, still missed
               {"ts": f"{t + 30:.6f}", "user": "UCUR", "bot_id": "B2", "text": "<@UCLA> bot ping"}]  # not human
    posted = []
    def api(tok, method, p):
        posted.append(method)
        if method == "users.conversations": return {"ok": True, "channels": [{"id": "C1"}]}
        if method == "conversations.history": return {"ok": True, "messages": [root]}
        if method == "conversations.replies": return {"ok": True, "messages": replies}
        raise AssertionError(method)
    hits = mm.scan("claude", t, t + 100, api)
    assert [h["ts"] for h in hits] == [f"{t + 10:.6f}", f"{t + 20:.6f}"]
    win = {"bot": "claude", "start": t, "end": t + 100}
    assert mm.enqueue(hits, win) == 2 and mm.enqueue(hits, win) == 0   # dedupe
    assert all(m.startswith(("users.", "conversations.")) for m in posted)  # read-only


def test_missed_dispatch_decision():
    import mention_followup as mf
    now = time.time()
    item = {"status": "pending", "uid": "UCLA", "ts": str(now - 60)}
    assert mf.missed_decide(item, healthy=False, busy=False, replied=False, now=now) == "wait"
    assert mf.missed_decide(item, True, True, False, now) == "wait"
    assert mf.missed_decide(item, True, False, True, now) == "close:replied"
    assert mf.missed_decide(item, True, False, False, now) == "post"
    assert mf.missed_decide({**item, "status": "dispatched"}, True, False, False, now) == "close:done"
    assert mf.missed_decide({**item, "uid": next(iter(mf.SKIP_USER_IDS))}, True, False, False, now) == "close:skip"
    assert "跟进（补发）" in mf.missed_text({**item, "text": "<@UCLA> 看下", "user": "UH"})


def test_absent_debate_member(tmp_path):
    home = tmp_path
    for d in ("workspace", "rules", "state"):
        (home / d).mkdir()
    (home / "rules/CAPTAIN").write_text("cursor\n")
    fake = home / "fake.py"
    fake.write_text(textwrap.dedent("""\
        #!/usr/bin/env python3
        import sys, time, pathlib
        bot = sys.argv[1]; sys.stdin.read()
        n = pathlib.Path(__file__).parent / f"calls_{bot}"; n.write_text(str(int(n.read_text() if n.exists() else 0) + 1))
        if bot == "chatgpt": time.sleep(5)
        print("ISSUE: a.py:10 未判空\\nISSUE: b.cpp:20 返回值被吞\\nCHALLENGE #1 @ChatGPT: a.py:8 已判空")
        """)); fake.chmod(0o755)
    env = {k: v for k, v in os.environ.items() if k not in ("OPENAB_DEBATE", "OPENAB_BOT")}
    env.update(OPENAB_HOME=str(home), DEBATE_FAKE=str(fake), OPENAB_SELF="cursor", DEBATE_MEMBER_SEC="1")
    ts = "1792000000.5"
    (home / "state/captains.json").write_text(json.dumps({"1792000000": {"user_id": "", "name": "cursor", "source": "auto", "msg_ts": 1}}))
    run = lambda *a: subprocess.run([sys.executable, str(ROOT / "bin/debate.py"), *a], env=env, capture_output=True, text=True)
    r = run("review", ts, "审查", "--bots", "claude,chatgpt")
    assert (home / "calls_chatgpt").read_text() == "2"               # one retry
    side = json.loads((home / f"state/debate/{ts}.json").read_text())
    assert side["absent"]["chatgpt"]["active"] and side["review"]["chatgpt"] == "缺席"
    assert "缺席 ChatGPT" in (home / f"workspace/DEBATE_{ts}.md").read_text()
    run("cross", ts, "质询", "--bots", "claude,chatgpt")
    r = run("sign", ts, "--bots", "claude,chatgpt")
    assert "ChatGPT 未完成" not in r.stdout                          # excluded from quorum
    r = run("signatures", ts)
    assert "ChatGPT-think16 ⚠️ 缺席" in r.stdout


def test_progress_bar_absent_captain():
    p = {"steps": [{"name": "a", "status": "doing"}, {"name": "b"}]}
    text, *_ = pb.render(p, since=0, cache={}, activity=time.time() - 900, live=False, now=time.time(), absent="掉线")
    assert "⚠️ 队长缺席（掉线" in text


def test_progress_bar_debate_absent_not_captain_absent(tmp_path, monkeypatch):
    """辩论台账 active 缺席但 watchdog 健康 → 进度条不得显示队长缺席。"""
    monkeypatch.setattr(pb, "ROOT", tmp_path)
    (tmp_path / "state" / "debate").mkdir(parents=True)
    (tmp_path / "state").mkdir(parents=True, exist_ok=True)
    ts = "1793072023.953769"
    bot = "antigravity"
    (tmp_path / "state" / "watchdog.json").write_text(
        json.dumps({"bots": {bot: {"healthy": True}}}), encoding="utf-8")
    (tmp_path / "state" / "debate" / f"{ts}.json").write_text(
        json.dumps({"absent": {bot: {"active": True, "why": "盲审超时"}}}), encoding="utf-8")
    assert pb.captain_absent(ts, bot) == ""
    (tmp_path / "state" / "watchdog.json").write_text(
        json.dumps({"bots": {bot: {"healthy": False}}}), encoding="utf-8")
    assert pb.captain_absent(ts, bot) == "掉线"
