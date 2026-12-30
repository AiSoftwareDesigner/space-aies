import json, os, sys, tempfile, time
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
import progress_bar as pb


def plan(steps):
    return {"channel": "C1", "steps": steps}


def test_percentage_counts_only_verified_evidence(tmp_path):
    art = tmp_path / "out.md"
    steps = [
        {"name": "无证据声称完成", "status": "done"},
        {"name": "文件", "status": "done", "evidence": {"file": str(art)}},
        {"name": "测试", "status": "done", "evidence": {"cmd": "false"}},
        {"name": "收尾", "status": "doing"},
    ]
    since = time.time()
    text, _, pct, n = pb.render(plan(steps), clock="15:00", since=since, cache={})
    assert (pct, n) == (0, 0) and "待核验：无证据声称完成、文件、测试" in text
    art.write_text("x")                                 # artifact now really exists
    _, _, pct, n = pb.render(plan(steps), since=since, cache={})
    assert (pct, n) == (25, 1)
    steps[2]["evidence"] = {"cmd": "true"}              # test command now passes
    text, _, pct, n = pb.render(plan(steps), since=since, cache={})
    assert (pct, n) == (50, 2) and "▓▓▓▓▓░░░░░ 50%（2/4 已核验）" in text
    old = tmp_path / "old.md"; old.write_text("x"); os.utime(old, (since - 100, since - 100))
    _, _, _, n = pb.render(plan([{"name": "旧文件", "status": "done", "evidence": {"file": str(old)}}]), since=since, cache={})
    assert n == 0                                        # file older than the task does not count


def test_render_done_and_activity():
    t = time.time()
    p = plan([{"name": "a", "status": "done", "evidence": {"cmd": "true"}}, {"name": "b", "status": "doing"}])
    text, _, _, _ = pb.render(p, since=t, cache={}, activity=t)
    assert "当前：b" in text and "最近活动" in text and text.startswith("🇨🇳 任务进度")
    p["steps"][1].update(status="done", evidence={"cmd": "true"})
    text, _, pct, _ = pb.render(p, since=t, cache={})
    assert pct == 100 and "✅ 完成" in text


def test_new_task_resets_closed_bar_and_previous_completion(tmp_path, monkeypatch):
    ws, state = tmp_path / "ws", tmp_path / "state"
    ws.mkdir(); state.mkdir()
    monkeypatch.setattr(pb, "WS", ws)
    monkeypatch.setattr(pb, "STATE", state)
    monkeypatch.setattr(pb, "handover", lambda ts, st, now, api: False)
    monkeypatch.setattr(pb, "captain_token", lambda ts: ("cursor", "tok"))
    monkeypatch.setattr(pb, "captain_live", lambda ts, bot: (False, 0.0))
    monkeypatch.setattr(pb, "captain_absent", lambda ts, bot: "")
    monkeypatch.setattr(pb, "sub_progress", lambda plan, st, now: ({}, 0.0))
    monkeypatch.setattr(pb, "thread_title", lambda ts, st, api: ("", False))
    monkeypatch.setattr(pb, "buried", lambda st, now, api: "")
    plan_file = ws / "PROGRESS_1792000000.9.json"
    plan_file.write_text(json.dumps({"channel": "C1", "title": "新任务", "turn": "2", "started_at": 2,
                                     "steps": [{"name": "排查", "status": "doing"}]}))
    state.mkdir(exist_ok=True)
    (state / "1792000000.9.json").write_text(json.dumps({
        "turn": "1", "task_title": "旧任务", "started": 1, "closed": True, "closed_bumps": 3,
        "done_at": {"旧步骤": 1}, "counts": {"旧统计": 2}, "channel": "C1",
    }))
    posted = []
    def api(token, method, payload, get=False):
        if get:
            return {"ok": True, "messages": []}
        posted.append((method, payload))
        return {"ok": True, "ts": "33.44"}
    assert pb.step(plan_file, 10, api) == "posted"
    current = json.loads((state / "1792000000.9.json").read_text())
    assert current["turn"] == "2" and current["task_title"] == "新任务"
    assert current["closed"] is False and current["done_at"] == {} and current["counts"] == {}
    assert posted and posted[0][1]["thread_ts"] == "1792000000.9"


def test_post_once_then_update_in_place(monkeypatch, tmp_path):
    ws, st = tmp_path / "ws", tmp_path / "st"
    ws.mkdir()
    monkeypatch.setattr(pb, "WS", ws); monkeypatch.setattr(pb, "STATE", st)
    monkeypatch.setattr(pb, "captain_token", lambda ts: ("cursor", "tok"))
    monkeypatch.setattr(pb.captains, "_token", lambda p: "tok")
    calls = []
    def api(token, method, payload, get=False):
        if get:  # read-only calls (conversations.replies) are not posts
            return {"ok": True, "messages": []}
        calls.append((method, payload)); return {"ok": True, "ts": "111.222"}
    f = ws / "PROGRESS_1792000000.5.json"
    ev = {"cmd": "true"}
    f.write_text(json.dumps(plan([{"name": "a", "status": "doing"}, {"name": "b", "status": "todo"}])))
    assert pb.once(api) == {f.name: "posted"}
    assert pb.once(api) == {f.name: "same"}
    f.write_text(json.dumps(plan([{"name": "a", "status": "done", "evidence": ev}, {"name": "b", "status": "doing"}])))
    assert pb.once(api) == {f.name: "throttled"}
    assert json.loads((st / "1792000000.5.json").read_text())["verified"] == 1
    monkeypatch.setattr(pb, "THROTTLE", 0)
    assert pb.once(api) == {f.name: "updated"}
    f.write_text(json.dumps(plan([{"name": "a", "status": "done", "evidence": ev}, {"name": "b", "status": "done", "evidence": ev}])))
    monkeypatch.setattr(pb, "THROTTLE", 9999)
    assert pb.once(api) == {f.name: "updated"}   # 100% bypasses throttle
    assert pb.once(api) == {f.name: "skip"}      # closed
    assert [c[0] for c in calls] == ["chat.postMessage", "chat.update", "chat.update"]
    assert all(c[1].get("ts") == "111.222" for c in calls[1:])
    assert "✅ 完成" in calls[-1][1]["text"]


def test_periodic_progress_posts_visible_six_line_update_and_records_receipt(monkeypatch, tmp_path):
    state = tmp_path / "state"
    monkeypatch.setattr(pb, "STATE", state)
    monkeypatch.setattr(pb, "REPORT_EVERY", 180)
    monkeypatch.setattr(pb, "_bot_token", lambda name: "captain-token")
    posts = []
    def api(token, method, payload):
        posts.append((token, method, payload))
        return {"ok": True, "ts": "55.66"}
    plan = {"steps": [
        {"name": "收集材料", "status": "done"},
        {"name": "发布定稿清单", "status": "doing"},
        {"name": "生成交付", "status": "todo"},
    ]}
    results = [(plan["steps"][0], True, ""), (plan["steps"][1], False, ""),
               (plan["steps"][2], False, "")]
    st = {"started": 1000}
    assert pb.periodic_progress("1792000000.5", plan, st, "C1", "chatgpt", results,
                                "发布定稿清单", True, 1170, 1179, api) == "not-due"
    assert pb.periodic_progress("1792000000.5", plan, st, "C1", "chatgpt", results,
                                "发布定稿清单", True, 1170, 1180, api) == "reported"
    assert len(posts) == 1 and posts[0][1] == "chat.postMessage"
    assert posts[0][2]["thread_ts"] == "1792000000.5"
    body = posts[0][2]["text"]
    for label in ("进度：", "*阶段：*", "*已完成：*", "*未完成：*", "*正在做：*", "*问题：*", "*比上一拍新增：*"):
        assert label in body
    assert st["last_progress_report"]["ts"] == "55.66"
    assert st["progress_report_at"] == 1180
    assert "pending_progress_report" not in st


def test_periodic_progress_keeps_failed_delivery_pending_without_retry(monkeypatch, tmp_path):
    state = tmp_path / "state"
    monkeypatch.setattr(pb, "STATE", state)
    monkeypatch.setattr(pb, "REPORT_EVERY", 180)
    monkeypatch.setattr(pb, "_bot_token", lambda name: "captain-token")
    calls = []
    def api(token, method, payload):
        calls.append(method)
        return {"ok": False, "error": "ratelimited"}
    plan = {"steps": [{"name": "执行", "status": "doing"}]}
    results = [(plan["steps"][0], False, "")]
    st = {"started": 1}
    assert pb.periodic_progress("1792000000.5", plan, st, "C1", "chatgpt", results,
                                "执行", True, 100, 200, api) == "send-error"
    assert pb.periodic_progress("1792000000.5", plan, st, "C1", "chatgpt", results,
                                "执行", True, 100, 400, api) == "pending-error"
    assert calls == ["chat.postMessage"]
    assert st["pending_progress_report"]["error"] == "ratelimited"


def test_periodic_progress_reports_recorded_blocker_and_does_not_claim_execution(monkeypatch, tmp_path):
    state = tmp_path / "state"
    monkeypatch.setattr(pb, "STATE", state)
    monkeypatch.setattr(pb, "REPORT_EVERY", 180)
    monkeypatch.setattr(pb, "_bot_token", lambda name: "captain-token")
    posts = []
    def api(token, method, payload):
        posts.append(payload["text"])
        return {"ok": True, "ts": "77.88"}
    plan = {"current_blocker": "KeyError: 'DISPLAY'", "steps": [
        {"name": "发布定稿清单", "status": "doing"},
        {"name": "补制成片", "status": "todo"},
    ]}
    results = [(s, False, "") for s in plan["steps"]]
    st = {"started": 1}
    assert pb.periodic_progress("1792000000.5", plan, st, "C1", "chatgpt", results,
                                "", True, 100, 200, api) == "reported"
    assert "KeyError: 'DISPLAY'" in posts[0]
    assert "队长回合活跃" in posts[0]
    assert "尚无本步骤执行动态" in posts[0]
    assert "队长正在执行" not in posts[0]


def test_plan_start_time_tolerates_non_numeric_turn_id(tmp_path):
    p = tmp_path / "PROGRESS_1792000000.5.json"
    p.write_text("{}")
    started = pb.plan_start_time({"turn": "current-user-request"}, p, 123)
    assert started == p.stat().st_mtime


def test_pick_wake_sender_excludes_captain_includes_chatgpt(monkeypatch):
    """P3: pool = claude/antigravity/chatgpt minus current captain; never self."""
    bots = [
        {"name": "cursor", "token": "cursor", "display": "Cursor"},
        {"name": "antigravity", "token": "agy", "display": "Antigravity"},
        {"name": "claude", "token": "claude", "display": "Claude"},
        {"name": "chatgpt", "token": "chatgpt", "display": "ChatGPT"},
    ]
    monkeypatch.setattr(pb.captains, "bots", lambda: bots)
    # Prefer order: claude, antigravity, chatgpt
    s = pb.pick_wake_sender("cursor", bots)
    assert s and s["name"] == "claude"
    s = pb.pick_wake_sender("claude", bots)
    assert s and s["name"] == "antigravity"  # claude excluded → next
    s = pb.pick_wake_sender("antigravity", bots)
    assert s and s["name"] == "claude"  # still first non-cap
    s = pb.pick_wake_sender("chatgpt", bots)
    assert s and s["name"] == "claude"
    # Only captain left in candidates → None + would log in wake_captain
    lonely = [{"name": "claude", "token": "claude", "display": "Claude"}]
    assert pb.pick_wake_sender("claude", lonely) is None
    # chatgpt is in the candidate constant
    assert "chatgpt" in pb.WAKE_SENDER_CANDIDATES
    assert "claude" in pb.WAKE_SENDER_CANDIDATES
    assert "antigravity" in pb.WAKE_SENDER_CANDIDATES


def test_wake_captain_skips_when_only_captain_left(monkeypatch):
    """P3: if every candidate is the captain, wake_captain returns '' and does not post."""
    monkeypatch.setattr(pb.captains, "bot_ids", lambda: {"claude": "UCLAUDE"})
    monkeypatch.setattr(pb.captains, "bots", lambda: [{"name": "claude", "token": "claude", "display": "Claude"}])
    monkeypatch.setattr(pb, "WAKE_SENDER_CANDIDATES", ("claude",))
    logs = []
    monkeypatch.setattr(pb.ac, "log", lambda m: logs.append(m))
    posted = []
    def api(token, method, payload, get=False):
        posted.append((method, payload))
        return {"ok": True, "ts": "1.2"}
    st = {"bot": "claude", "channel": "C1", "wakes": 0, "wake_at": 0, "msg_ts": "1.0"}
    out = pb.wake_captain("1792000001.0", st, "doing", 30, api=api)
    assert out == ""
    assert posted == []
    assert any("skip" in m and "claude" in m for m in logs)


def test_wake_captain_uses_chatgpt_when_others_absent(monkeypatch):
    """P3: chatgpt can be the wake sender when it is not the captain."""
    monkeypatch.setattr(pb.captains, "bot_ids", lambda: {"claude": "UCLAUDE", "chatgpt": "UGPT"})
    monkeypatch.setattr(pb.captains, "bots", lambda: [
        {"name": "claude", "token": "claude", "display": "Claude"},
        {"name": "chatgpt", "token": "chatgpt", "display": "ChatGPT"},
    ])
    monkeypatch.setattr(pb, "WAKE_SENDER_CANDIDATES", ("chatgpt",))  # force chatgpt as only candidate
    monkeypatch.setattr(pb.captains, "_token", lambda p: "tok-gpt")
    monkeypatch.setattr(pb, "MAX_WAKES", 3)
    monkeypatch.setattr(pb, "WAKE_COOLDOWN", 0)
    posted = []
    def api(token, method, payload, get=False):
        posted.append((token, method, payload))
        return {"ok": True, "ts": "9.9"}
    st = {"bot": "claude", "channel": "C1", "wakes": 0, "wake_at": 0, "msg_ts": "1.0"}
    out = pb.wake_captain("1792000001.0", st, "doing", 30, api=api)
    assert out  # non-empty receipt
    posts = [c for c in posted if c[1] == "chat.postMessage"]
    assert posts and posts[0][0] == "tok-gpt"
    assert "<@UCLAUDE>" in posts[0][2]["text"]
