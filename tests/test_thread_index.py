"""Thread directory: naming, default names, status, render, change-only canvas writes, adapter skip."""
import json, sys, time
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
import thread_index as ti
import acp_common as ac


def test_parse_and_default_name():
    assert ti.parse_name("<@U0EXAMPLE013> 命名：QA_DISPLAY 二轮") == "QA_DISPLAY 二轮"
    assert ti.parse_name("命名:  解码测试 ") == "解码测试"
    assert ti.parse_name("帮我命名：x 的函数") == ""
    assert ti.default_name("<@U1> <@U2> 我们现在需要使用同样的方法对测试例QA") == "我们现在需要使用同样的方法对测…"


def test_set_name_newest_wins(tmp_path, monkeypatch):
    monkeypatch.setattr(ti, "NAMES", tmp_path / "names.json")
    assert ti.set_name("C1", "1.0", "A", "10.0")
    assert not ti.set_name("C1", "1.0", "old", "5.0")
    assert ti.set_name("C1", "1.0", "B", "20.0")
    assert json.loads((tmp_path / "names.json").read_text())["C1:1.0"]["name"] == "B"


def test_status(tmp_path, monkeypatch):
    monkeypatch.setattr(ti, "ROOT", tmp_path)
    (tmp_path / "state/progress").mkdir(parents=True); (tmp_path / "state/debate").mkdir()
    (tmp_path / "state/progress/1.json").write_text(json.dumps({"key": "x ▓▓ 40%（2/5） 🟢 执行中 当前：y"}))
    assert ti.status("1") == "🟢 执行中 40%"
    (tmp_path / "state/debate/1.json").write_text(json.dumps({"participants": ["cursor", "claude"],
                                                              "signatures": {"cursor": {}, "claude": {}}}))
    assert ti.status("1") == "🟢 执行中 40%"          # 签字没绑定当前任务 -> 不显示已签字
    (tmp_path / "workspace").mkdir(exist_ok=True)
    (tmp_path / "workspace/PROGRESS_1.json").write_text(json.dumps({"title": "T"}))
    (tmp_path / "state/debate/1.json").write_text(json.dumps({"participants": ["cursor", "claude"],
                                                              "signatures": {"cursor": {"task": "T"}, "claude": {"task": "T"}}}))
    assert ti.status("1") == "✅ 已签字"
    # 当有成员（如未配置驱动的 geminiweb）缺席时，法定人数排除缺席者，其余全签仍应判定已签字
    (tmp_path / "state/debate/1.json").write_text(json.dumps({
        "participants": ["cursor", "claude", "geminiweb"],
        "signatures": {"cursor": {"task": "T"}, "claude": {"task": "T"}},
        "absent": {"geminiweb": {"active": True, "why": "驱动未就绪"}}
    }))
    assert ti.signed("1") is True
    (tmp_path / "workspace/PROGRESS_1.json").write_text(json.dumps({"title": "T", "turn": "2"}))
    (tmp_path / "state/debate/1.json").write_text(json.dumps({"participants": ["cursor", "claude"],
                                                              "signatures": {"cursor": {"task": "T", "task_turn": "1"},
                                                                             "claude": {"task": "T", "task_turn": "1"}}}))
    assert ti.status("1") != "✅ 已签字"             # same title, different task turn
    (tmp_path / "state/debate/1.json").write_text(json.dumps({"absent": {"claude": {"active": True}}}))
    assert ti.status("1").startswith("⚠️ 缺席")
    assert ti.status("2") == "—"


def test_render_sorted_and_escaped():
    rows = [{"ts": "1", "name": "a|b", "captain": "🇨🇳 Cursor", "status": "⏸", "last": 1792000000, "link": "https://x/p1"},
            {"ts": "2", "name": "新", "captain": "🇨🇳 Claude", "status": "—", "last": 1792100000, "link": "https://x/p2"}]
    md = ti.render(rows)
    lines = [l for l in md.splitlines() if l.startswith("| ") and "---" not in l][1:]
    assert lines[0].startswith("| 新 ") and "a｜b" in lines[1] and "[打开](https://x/p1)" in lines[1]


def test_once_writes_only_on_change_and_reacts_to_naming(tmp_path, monkeypatch):
    monkeypatch.setattr(ti, "STATE", tmp_path / "idx.json"); monkeypatch.setattr(ti, "NAMES", tmp_path / "names.json")
    monkeypatch.setattr(ti, "PIN_STATE", tmp_path / "pin.json")
    monkeypatch.setattr(ti, "PAUSE", 0); monkeypatch.setattr(ti, "token", lambda: "xoxb")
    monkeypatch.setattr(ti, "OUTPUT", "pin")
    monkeypatch.setattr(ti, "captain_cell", lambda ts: "🇨🇳 Cursor"); monkeypatch.setattr(ti, "status", lambda ts: "⏸")
    monkeypatch.setattr(ti, "chatgpt_accounts_table", lambda: None)
    monkeypatch.setattr(ti.captains, "bot_ids", lambda refresh=False: {"cursor": "UCUR"})
    monkeypatch.setenv("THREAD_INDEX_CHANNELS", "C0EXAMPLE004")
    calls = []
    def call(tok, method, p, get=False):
        calls.append(method)
        if method == "auth.test": return {"ok": True, "url": "https://w.slack.com/"}
        if method == "conversations.history":
            return {"ok": True, "messages": [{"ts": "1792000000.1", "text": "<@UCUR> 根消息很长很长很长很长很长很长", "reply_count": 2,
                                              "latest_reply": "1792000100.1"}, {"ts": "1792000050.1", "text": "no replies"}]}
        if method == "conversations.replies":
            return {"ok": True, "messages": [{"ts": "1792000100.1", "user": "UHUMAN", "text": "命名：解码二轮"},
                                             {"ts": "1792000090.1", "user": "UCUR", "bot_id": "B", "text": "命名：bot不算"}]}
        if method == "chat.postMessage":
            if p.get("blocks"):
                # directory pin: keep Canvas columns 名字|打开|队长|状态|最后更新
                tables = [b for b in p["blocks"] if b.get("type") == "table"]
                assert tables and [c.get("text") for c in tables[0]["rows"][0]] == ["名字", "打开", "队长", "状态", "最后更新"]
                assert any("解码二轮" in str(c) for c in tables[0]["rows"][1])
                return {"ok": True, "ts": "1792000999.1"}
            return {"ok": True, "ts": "1792000300.1"}  # 📌 本串 pin inside the thread
        if method == "pins.add":
            return {"ok": True}
        return {"ok": True}
    assert ti.once(call=call) == {"C0EXAMPLE004": "pin:created 1 rows"}
    assert calls.count("reactions.add") == 1
    assert sum(1 for m in calls if m == "chat.postMessage") >= 1
    calls.clear()
    assert ti.once(call=call) == {"C0EXAMPLE004": "same 1 rows"}
    assert "conversations.replies" not in calls and "chat.update" not in calls   # unchanged -> no reads/writes


def test_render_blocks_matches_canvas_columns():
    rows = [{"ts": "1", "name": "解码二轮", "captain": "🇨🇳 Cursor", "status": "🟢 执行中 10%",
             "last": 1792000000, "link": "https://x/p1", "new": 2, "visit": 1}]
    text, blocks = ti.render_blocks(rows, accounts=[{"account": "main", "apps": "main", "state": "🟢 正常",
                                                     "today": 1, "last_ok": "10-27 12:00"}])
    assert "📂 群聊目录" in text
    tables = [b for b in blocks if b["type"] == "table"]
    assert [c["text"] for c in tables[0]["rows"][0]] == ["名字", "打开", "队长", "状态", "最后更新"]
    assert tables[0]["rows"][1][1]["elements"][0]["elements"][0]["text"] == "打开"
    assert tables[0]["rows"][1][1]["elements"][0]["elements"][0]["url"] == "https://x/p1"
    assert "🔴 新 2" in tables[0]["rows"][1][0]["text"]
    assert [c["text"] for c in tables[1]["rows"][0]] == ["账号", "应用", "状态", "今日轮次", "最近成功"]


def test_adapter_skips_pure_naming(tmp_path, monkeypatch):
    (tmp_path / "state").mkdir(); (tmp_path / "state/bot_ids.json").write_text(json.dumps({"cursor": "UCUR"}))
    monkeypatch.setattr(ac, "ROOT", tmp_path); monkeypatch.setattr(ti, "NAMES", tmp_path / "names.json")
    monkeypatch.setattr(ti, "ROOT", tmp_path); monkeypatch.setattr(ti.captains, "_token", lambda t: "xoxb")
    monkeypatch.setattr(ac, "mark_answered", lambda b, ids: None); monkeypatch.setattr(ac, "bot_token", lambda f: "xoxb")
    sent = []
    api = lambda tok, m, p, get=False: sent.append((m, p)) or {"ok": True}
    ctx = {"sender_id": "UHUMAN", "channel_id": "C0EXAMPLE004", "thread_id": "1792000000.1",
           "message_id": "1792000200.1", "receiver_id": "UCUR", "is_bot": False}
    raw = f"<sender_context>{json.dumps(ctx)}</sender_context>\n<@UCUR> 命名：解码二轮"
    assert ac.naming_only("cursor", "cursor-bot.token", raw, api=api)
    assert sent[0] == ("reactions.add", {"channel": "C0EXAMPLE004", "timestamp": "1792000200.1", "name": "white_check_mark"})
    assert sent[1][0] == "chat.postMessage" and sent[1][1]["text"] == "📌 本串：解码二轮" and len(sent) == 2  # no bar -> one pin msg
    assert json.loads((tmp_path / "names.json").read_text())["C0EXAMPLE004:1792000000.1"]["name"] == "解码二轮"
    assert not ac.naming_only("cursor", "cursor-bot.token", raw.replace("命名：解码二轮", "帮我看下日志"), api=api)
    assert ac.ack_human("xoxb", ctx, "<@UCUR> 命名：x", api=api, wait=True) == ""   # no ack for naming


def test_links_open_thread_pane():
    url = ti.link("https://w.slack.com", "C0EXAMPLE004", "1792000000.100000", "1792000100.200000")
    assert url == "https://w.slack.com/archives/C0EXAMPLE004/p1792000100200000?thread_ts=1792000000.100000&cid=C0EXAMPLE004"
    calls = []
    def call(tok, m, p, get=False):
        calls.append(m)
        return {"ok": True, "permalink": f"https://w.slack.com/archives/C1/p{p['message_ts'].replace('.', '')}?thread_ts=1.0&cid=C1"}
    cache = {}
    root = {"ts": "1.0", "latest_reply": "2.5"}
    u = ti.thread_link("x", "https://w.slack.com", "C1", root, cache, call)
    assert "thread_ts=1.0" in u and calls == ["chat.getPermalink"]
    assert ti.thread_link("x", "https://w.slack.com", "C1", root, cache, call) == u and len(calls) == 1  # cached
    bad = lambda *a, **k: {"ok": False}
    assert "thread_ts=9.0&cid=C1" in ti.thread_link("x", "https://w.slack.com", "C1", {"ts": "9.0", "latest_reply": "9.5"}, {}, bad)


def test_bar_first_line_has_name():
    import progress_bar as pb
    p = {"steps": [{"name": "a", "status": "doing"}, {"name": "b"}]}
    text, key, *_ = pb.render(p, since=0, cache={}, activity=time.time(), live=True, now=time.time(), name="解码二轮")
    assert text.splitlines()[0] == "📌 解码二轮｜🟢 执行中 0%" and "任务进度" in text.splitlines()[1]
    assert pb.is_bar(text) and pb.is_bar(":pushpin: x") and not pb.is_bar("管理员，结论如下")
    _, k2, *_ = pb.render(p, since=0, cache={}, name="新名")
    assert k2 != key                                               # rename -> bar re-rendered
    assert ac.quiet_slack("📌 本串：解码二轮", {"UCUR": "Cursor"}) == "📌 本串：解码二轮"


def test_show_name_pin_message_posted_once_then_edited(tmp_path, monkeypatch):
    monkeypatch.setattr(ti, "ROOT", tmp_path); monkeypatch.setattr(ti, "NAMES", tmp_path / "names.json")
    (tmp_path / "workspace").mkdir()
    monkeypatch.setattr(ti.captains, "_token", lambda t: "xoxb")
    calls = []
    call = lambda tok, m, p, get=False: calls.append((m, p)) or {"ok": True, "ts": "1792000300.1"}
    ti.set_name("C1", "1.0", "A", "5.0")
    assert ti.show_name("C1", "1.0", "A", "cursor", call=call) == "posted"
    ti.set_name("C1", "1.0", "B", "6.0")
    assert json.loads((tmp_path / "names.json").read_text())["C1:1.0"]["pin_ts"] == "1792000300.1"  # kept on rename
    assert ti.show_name("C1", "1.0", "B", "cursor", call=call) == "edited"
    assert [m for m, _ in calls] == ["chat.postMessage", "chat.update"] and calls[1][1]["text"] == "📌 本串：B"
    # thread with a progress bar: no extra message, bar asked to re-render + bump
    (tmp_path / "workspace/PROGRESS_2.0.json").write_text("{}")
    monkeypatch.setattr(ac, "ROOT", tmp_path)
    assert ti.show_name("C1", "2.0", "X", call=call) == "bar" and (tmp_path / "state/progress/bump_2.0").exists()


def test_unread_counts_skip_housekeeping_and_eyes_clears():
    ti.MIA = "UMIA"
    bots = {"UCUR", "UAGY"}
    u = {}
    msgs = [{"ts": "10.0", "user": "UMIA", "text": "根"},
            {"ts": "11.0", "user": "UAGY", "bot_id": "B", "text": "回答一"},
            {"ts": "12.0", "user": "UMIA", "text": "<@UAGY> 再做一次"},
            {"ts": "13.0", "user": "UAGY", "bot_id": "B", "text": ":cn: <@UMIA> 收到，正在处理「再做一次」；进度见下方进度条。"},
            {"ts": "14.0", "user": "UAGY", "bot_id": "B", "text": ":pushpin: 显示测试｜🟢 执行中 25%\n:cn: 任务进度 ▓▓"},
            {"ts": "15.0", "user": "UAGY", "bot_id": "B", "text": "📌 本串：显示测试"},
            {"ts": "16.0", "user": "UAGY", "bot_id": "B", "text": "·"},
            {"ts": "17.0", "user": "UAGY", "bot_id": "B", "text": ":cn: 我是 Antigravity。结论如下…"},
            {"ts": "18.0", "user": "UCUR", "bot_id": "B2", "text": "Cursor 的复核意见"}]
    for m in msgs:
        ti.track_unread(u, m, "10.0", bots)
    assert ti.unread_count(u) == 2 and u["human"] == "12.0"
    ti.track_unread(u, msgs[-1], "10.0", bots)                     # re-read: no double count
    assert ti.unread_count(u) == 2
    call = lambda tok, m, p, get=False: {"ok": True, "message": {"reactions": [{"name": "eyes", "users": ["UAGY"]}]}}
    ti.check_eyes("x", "C1", u, bots, call)                        # a bot's 👀 does not clear
    assert ti.unread_count(u) == 2
    call = lambda tok, m, p, get=False: {"ok": True, "message": {"reactions": [{"name": "eyes", "users": ["UMIA"]}]}}
    ti.check_eyes("x", "C1", u, bots, call)
    assert ti.unread_count(u) == 0
    ti.track_unread(u, {"ts": "19.0", "user": "UAGY", "bot_id": "B", "text": "新补充"}, "10.0", bots)
    assert ti.unread_count(u) == 1                                 # new message after clearing


def test_render_visit_first_and_unread_flag():
    """最近访问置顶；无 new 不标 🔴；有 new 才标。"""
    rows = [
        {"ts": "1", "name": "旧访问但有新", "captain": "c", "status": "s", "last": 1792200000, "link": "l",
         "new": 3, "visit": 1792000000},
        {"ts": "2", "name": "刚访问", "captain": "c", "status": "s", "last": 1792100000, "link": "l",
         "new": 0, "visit": 1792100000},
        {"ts": "3", "name": "从未访问", "captain": "c", "status": "s", "last": 1792300000, "link": "l",
         "new": 0, "visit": 0},
    ]
    lines = [l for l in ti.render(rows).splitlines() if l.startswith("| ") and "---" not in l][1:]
    assert lines[0].startswith("| 刚访问") and "🔴" not in lines[0]
    assert lines[1].startswith("| 🔴 新 3 旧访问但有新")
    assert lines[2].startswith("| 从未访问")
    assert "最近访问" in ti.render(rows)


def test_baseline_unread_clears_history():
    u = {"human": "10.0", "after": ["11.0", "12.0", "13.0"], "cleared": ""}
    assert ti.unread_count(u) == 3
    ti.baseline_unread(u)
    assert ti.unread_count(u) == 0 and u["cleared"] == "13.0" and u["visit"] == 10.0
    ti.track_unread(u, {"ts": "14.0", "user": "UB", "bot_id": "B", "text": "新回复"}, "10.0", {"UB"})
    assert ti.unread_count(u) == 1
    ti.track_unread(u, {"ts": "15.0", "user": "UMIA", "text": "我看过了"}, "10.0", {"UB"})
    assert ti.unread_count(u) == 0 and u["visit"] == 15.0


def test_chatgpt_accounts_table_prefers_ecs(monkeypatch, tmp_path):
    monkeypatch.setattr(ti, "ROOT", tmp_path)
    (tmp_path / "chatgpt" / "state").mkdir(parents=True)
    (tmp_path / "chatgpt" / "state" / "accounts-status.json").write_text(json.dumps({
        "table": [{"account": "local-only", "state": "🔴 需登录", "email": "a@b.c", "last_ok": "-"}]
    }))
    class FakePool:
        @staticmethod
        def fetch_ecs_accounts_status(force=False):
            # Production ECS snapshot always carries `table`; display must prefer it over local 🔴.
            return {
                "accounts": {"acct1": {"state": "ok", "last_ok": 1}},
                "table": [{"account": "acct1", "state": "🟢 正常", "email": "e", "last_ok": "10-27 17:00", "today": 1}],
            }
        @staticmethod
        def merge_local_status_from_ecs(ecs, caller="x"):
            return []
        @staticmethod
        def reconcile_status_with_ecs(caller="x"):
            return {}
        @staticmethod
        def refresh_table():
            # Local refresh still wrongly red — canvas must NOT use this when ECS table exists.
            return [{"account": "acct1", "state": "🔴 额度用尽", "email": "e", "last_ok": "10-27 17:00", "today": 1}]
    import sys, types
    fake = types.ModuleType("pool")
    for k in ("fetch_ecs_accounts_status", "merge_local_status_from_ecs", "reconcile_status_with_ecs", "refresh_table"):
        setattr(fake, k, getattr(FakePool, k))
    monkeypatch.setitem(sys.modules, "pool", fake)
    monkeypatch.syspath_prepend(str(tmp_path / "chatgpt"))
    rows = ti.chatgpt_accounts_table()
    assert rows and any(r.get("account") == "acct1" and "🟢" in str(r.get("state")) for r in rows)
    assert any(r.get("account") == "local-only" for r in rows)  # ECS-missing local slot kept


def test_accounts_section_no_keys():
    table = [{"account": "main", "apps": "main,pro1", "shared": " (共享)", "state": "🟢 正常", "last_ok": "10-16 14:37",
              "last_error": "-"}]
    md = ti.render([], accounts=table)
    assert "## grokbot 账号" in md and "| main | main,pro1 (共享) | 🟢 正常 | 10-16 14:37 |" in md
    assert "## grokbot" not in ti.render([])


def test_columns_and_title():
    md = ti.render([{"ts": "1", "name": "n", "captain": "c", "status": "s", "last": 1792000000, "link": "L"}])
    assert "群聊目录" in md and "线程" not in md
    assert "| 名字 | 打开 | 队长 | 状态 | 最后更新 |" in md and "| n | [打开](L) | c |" in md


def test_any_mia_reaction_or_message_clears():
    ti.MIA = "UMIA"
    u = {"human": "1.0", "after": ["2.0", "3.0"], "cleared": ""}
    msgs = [{"ts": "2.0", "user": "UB", "bot_id": "B", "reactions": [{"name": "thumbsup", "users": ["UMIA"]}]},
            {"ts": "3.0", "user": "UB", "bot_id": "B"}]
    ti.check_eyes("x", "C", u, {"UB"}, lambda t, m, p, g=False: {"ok": True, "messages": msgs}, "1.0")
    assert ti.unread_count(u) == 0 and float(u.get("visit") or 0) >= 2.0
    u = {"human": "1.0", "after": ["2.0"], "cleared": ""}
    ti.check_eyes("x", "C", u, {"UB"}, lambda t, m, p, g=False: {"ok": True, "messages": [
        {"ts": "2.0", "user": "UB", "bot_id": "B", "reactions": [{"name": "eyes", "users": ["UB"]}]}]}, "1.0")
    assert ti.unread_count(u) == 1
    ti.check_eyes("x", "C", u, {"UB"}, lambda t, m, p, g=False: {"ok": True, "messages": [
        {"ts": "2.0", "user": "UB", "bot_id": "B"}, {"ts": "2.5", "user": "UMIA"}]}, "1.0")
    assert ti.unread_count(u) == 0 and u.get("visit") == 2.5
