"""grokbot: app token routing, manifests, send_reply --app (pool tests: test_accounts.py)."""
import io, json, logging, os, sys, time, urllib.error
from pathlib import Path
D = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(D))
import pool
import slackapi as S

log = logging.getLogger("t")


def write(p, data):
    p.write_text(json.dumps(data)); os.utime(p, (time.time() + 1, time.time() + 1)) if False else None


def err(code, body=b""):
    return urllib.error.HTTPError("u", code, "x", {}, io.BytesIO(body))






def test_app_routing(tmp_path, monkeypatch):
    monkeypatch.setattr(S, "DIR", str(tmp_path))
    (tmp_path / "grokbot-bot.token").write_text("xoxb-main")
    (tmp_path / "apps/pro1").mkdir(parents=True); (tmp_path / "apps/pro1/bot.token").write_text("xoxb-pro1")
    assert S.app_token("main", "bot") == "xoxb-main" and S.app_token("pro1", "bot") == "xoxb-pro1"
    assert S.app_token("pro2", "bot") is None
    assert S.app_webhook("pro1") == str(tmp_path / "webhook.json")
    (tmp_path / "apps/pro1/webhook.json").write_text("{}")
    assert S.app_webhook("pro1") == str(tmp_path / "apps/pro1/webhook.json")
    try:
        S.app_dir("../x"); assert False
    except ValueError:
        pass


def test_manifests():
    for n in ("pro1", "pro2", "pro3"):
        m = json.loads((D / f"manifests/slack-manifest-grokbot-{n}.json").read_text())
        assert m["display_information"]["name"] .startswith(f"grokbot-{n}") and m["settings"]["socket_mode_enabled"]
        assert {"app_mentions:read", "chat:write", "reactions:write", "channels:history", "groups:history",
                "users:read"} <= set(m["oauth_config"]["scopes"]["bot"])
        assert "app_mention" in m["settings"]["event_subscriptions"]["bot_events"]


def test_send_reply_dry_run_app():
    import subprocess
    r = subprocess.run([sys.executable, str(D / "send_reply.py"), "--app", "pro2", "--channel", "C1", "--thread_ts", "1.0",
                        "--dry-run"], input="hi", capture_output=True, text=True)
    assert r.returncode == 0 and "app=pro2" in r.stdout


def test_record_inflight_and_isolation(tmp_path, monkeypatch):
    import relay
    inf_file = tmp_path / "inflight.json"
    monkeypatch.setenv("OPENAB_INFLIGHT_FILE", str(inf_file))
    relay.record_inflight(ts="100.1", ch="C1", thread_ts="100.0", user="U1", used="acct1", app="pro1")
    assert inf_file.exists()
    d = json.loads(inf_file.read_text())
    assert "pro1:100.1" in d
    assert d["pro1:100.1"]["app"] == "pro1"
    assert d["pro1:100.1"]["channel"] == "C1"


def test_same_message_multi_app_no_overwrite(tmp_path, monkeypatch):
    import relay
    inf_file = tmp_path / "inflight.json"
    monkeypatch.setenv("OPENAB_INFLIGHT_FILE", str(inf_file))
    # Two apps receive the same Slack event ts="100.1"
    relay.record_inflight(ts="100.1", ch="C1", thread_ts="100.0", user="U1", used="acct1", app="pro1")
    relay.record_inflight(ts="100.1", ch="C1", thread_ts="100.0", user="U1", used="acct2", app="pro2")
    d = json.loads(inf_file.read_text())
    # Both tasks must exist simultaneously without overwriting each other
    assert "pro1:100.1" in d
    assert "pro2:100.1" in d
    assert d["pro1:100.1"]["acct"] == "acct1"
    assert d["pro2:100.1"]["acct"] == "acct2"


def test_inflight_watchdog_multi_app_isolation_no_duplicate(tmp_path, monkeypatch):
    import asyncio, relay
    inf_file = tmp_path / "inflight.json"
    monkeypatch.setenv("OPENAB_INFLIGHT_FILE", str(inf_file))
    now = time.time()
    monkeypatch.setenv("GROKBOT_INFLIGHT_TIMEOUT", "180")
    # Task 1: pro1
    # Task 2: main
    # Task 3: legacy unassigned (None)
    data = {
        "pro1:100.1": {"channel": "C1", "thread_ts": "100.0", "dispatched_at": now - 200, "app": "pro1", "ts": "100.1"},
        "main:100.2": {"channel": "C1", "thread_ts": "100.0", "dispatched_at": now - 200, "app": "main", "ts": "100.2"},
        "100.3": {"channel": "C1", "thread_ts": "100.0", "dispatched_at": now - 200, "app": None, "ts": "100.3"},
    }
    inf_file.write_text(json.dumps(data))

    posted = []
    def fake_call(method, token, payload=None, form=False):
        if method == "chat.postMessage":
            posted.append((token, payload))
            return {"ok": True, "ts": "alert.1"}
        return {"ok": True}
    monkeypatch.setattr(S, "call", fake_call)
    monkeypatch.setattr(S, "app_token", lambda app, kind: f"xoxb-{app}")

    # 1. Run check as pro2: should ignore all tasks (none belongs to pro2)
    monkeypatch.setattr(relay, "APP", "pro2")
    asyncio.run(relay.check_inflight_once(now=now))
    assert len(posted) == 0

    # 2. Run check as pro1: should only process pro1:100.1
    monkeypatch.setattr(relay, "APP", "pro1")
    asyncio.run(relay.check_inflight_once(now=now))
    assert len(posted) == 1
    assert posted[0][0] == "xoxb-pro1"
    assert "超时" in posted[0][1]["text"]

    # pro1:100.1 should now be purged because timeout triggered
    d = json.loads(inf_file.read_text())
    assert "pro1:100.1" not in d
    assert "main:100.2" in d
    assert "100.3" in d

    # 3. Run check as main: should process main:100.2 and legacy 100.3
    monkeypatch.setattr(relay, "APP", "main")
    asyncio.run(relay.check_inflight_once(now=now))
    assert len(posted) == 3
    assert posted[1][0] == "xoxb-main"
    assert posted[2][0] == "xoxb-main"

    d = json.loads(inf_file.read_text())
    assert len(d) == 0


def test_inflight_watchdog_atomic_dedup_and_cleanup(tmp_path, monkeypatch):
    import asyncio, relay, subprocess
    inf_file = tmp_path / "inflight.json"
    monkeypatch.setenv("OPENAB_INFLIGHT_FILE", str(inf_file))
    now = time.time()
    data = {
        "main:200.1": {"channel": "C2", "thread_ts": "200.0", "dispatched_at": now - 200, "app": "main", "alerted": True}
    }
    inf_file.write_text(json.dumps(data))

    posted = []
    def fake_call(method, token, payload=None, form=False):
        if method == "chat.postMessage":
            posted.append(payload)
            return {"ok": True}
        return {"ok": True}
    monkeypatch.setattr(S, "call", fake_call)
    monkeypatch.setattr(S, "app_token", lambda app, kind: "xoxb-main")
    monkeypatch.setattr(relay, "APP", "main")

    # Since already alerted=True, no new alert should be sent!
    asyncio.run(relay.check_inflight_once(now=now))
    assert len(posted) == 0

    # Test send_reply locked cleanup with composite key
    # Pre-populate pro1:200.1 and pro2:200.1
    inf_file.write_text(json.dumps({
        "pro1:200.1": {"channel": "C2", "thread_ts": "200.0", "app": "pro1"},
        "pro2:200.1": {"channel": "C2", "thread_ts": "200.0", "app": "pro2"},
    }))
    # Run send_reply cleanup for pro1
    import send_reply
    send_reply.cleanup_inflight("pro1", "200.1")
    d = json.loads(inf_file.read_text())
    assert "pro1:200.1" not in d
    assert "pro2:200.1" in d


def test_watchdog_heartbeats_and_default_timeout(tmp_path, monkeypatch):
    import asyncio, relay
    inf_file = tmp_path / "inflight.json"
    monkeypatch.setenv("OPENAB_INFLIGHT_FILE", str(inf_file))
    monkeypatch.delenv("GROKBOT_INFLIGHT_TIMEOUT", raising=False)
    monkeypatch.setattr(relay, "APP", "main")
    monkeypatch.setattr(S, "app_token", lambda app, kind: "xoxb-test")

    now = time.time()
    # 1. Task dispatched 70s ago: should trigger 60s heartbeat
    inf_file.write_text(json.dumps({
        "main:300.1": {"channel": "C3", "thread_ts": "300.0", "dispatched_at": now - 70, "app": "main", "ts": "300.1"}
    }))
    posted = []
    monkeypatch.setattr(S, "call", lambda m, tok, p=None, form=False: posted.append(p) or {"ok": True})
    asyncio.run(relay.check_inflight_once(now=now))
    assert len(posted) == 1
    assert "1 分钟" in posted[0]["text"]
    d = json.loads(inf_file.read_text())
    assert d["main:300.1"]["heartbeat_60"] is True

    # Running check again immediately: should not duplicate 60s heartbeat
    posted.clear()
    asyncio.run(relay.check_inflight_once(now=now))
    assert len(posted) == 0

    # 2. Time advances to 350s: should trigger 300s (5 min) heartbeat
    posted.clear()
    asyncio.run(relay.check_inflight_once(now=now + 280))
    assert len(posted) == 1
    assert "5 分钟" in posted[0]["text"]
    d = json.loads(inf_file.read_text())
    assert d["main:300.1"]["heartbeat_300"] is True

    # 3. Time advances to 650s: default timeout (600s) reached, should trigger timeout alert
    posted.clear()
    asyncio.run(relay.check_inflight_once(now=now + 650))
    assert len(posted) == 1
    assert "超时" in posted[0]["text"]
    d = json.loads(inf_file.read_text())
    assert "main:300.1" not in d


def test_direct_slack_self_reply_closes_inflight_and_writes_memory(tmp_path, monkeypatch):
    import relay
    inf_file = tmp_path / "inflight.json"
    monkeypatch.setenv("OPENAB_INFLIGHT_FILE", str(inf_file))
    monkeypatch.setattr(relay, "APP", "main")

    # Inflight task exists
    inf_file.write_text(json.dumps({
        "main:400.1": {"channel": "C_TEST", "thread_ts": "400.0", "dispatched_at": time.time(), "app": "main", "ts": "400.1"}
    }))

    recorded_memory = []
    import memory
    monkeypatch.setattr(memory, "append", lambda app, tts, role, text, ts: recorded_memory.append((app, tts, role, text, ts)))

    reactions = []
    monkeypatch.setattr(S, "call", lambda m, tok, p=None, form=False: reactions.append((m, p)) or {"ok": True})

    # Message from self (my_uid = U_BOT) in same channel and thread_ts
    ev = {
        "type": "message",
        "user": "U_BOT",
        "channel": "C_TEST",
        "thread_ts": "400.0",
        "text": "这是 Grok 直接调 Slack Web API 输出的回复内容",
        "ts": "400.5"
    }

    relay.handle(ev, "xoxb-test", my_uid="U_BOT", my_bot_id="B_BOT")

    # Inflight should be cleaned
    d = json.loads(inf_file.read_text())
    assert "main:400.1" not in d

    # Memory should be written
    assert len(recorded_memory) == 1
    assert recorded_memory[0] == ("main", "400.0", "bot", "这是 Grok 直接调 Slack Web API 输出的回复内容", "400.5")

    # Reaction eyes removed and white_check_mark added on original ts (400.1)
    rx_methods = [r[0] for r in reactions]
    assert "reactions.remove" in rx_methods
    assert "reactions.add" in rx_methods


def test_progress_bar_self_reply_does_not_close_inflight(tmp_path, monkeypatch):
    import relay
    inf_file = tmp_path / "inflight.json"
    monkeypatch.setenv("OPENAB_INFLIGHT_FILE", str(inf_file))
    monkeypatch.setattr(relay, "APP", "main")

    # Inflight task exists
    inf_file.write_text(json.dumps({
        "main:400.1": {"channel": "C_TEST", "thread_ts": "400.0", "dispatched_at": time.time(), "app": "main", "ts": "400.1"}
    }))

    recorded_memory = []
    import memory
    monkeypatch.setattr(memory, "append", lambda app, tts, role, text, ts: recorded_memory.append((app, tts, role, text, ts)))

    reactions = []
    monkeypatch.setattr(S, "call", lambda m, tok, p=None, form=False: reactions.append((m, p)) or {"ok": True})

    # Message from self that is a progress bar update
    ev_progress = {
        "type": "message",
        "user": "U_BOT",
        "channel": "C_TEST",
        "thread_ts": "400.0",
        "text": "🇨🇳 任务进度（执行中）  ▓▓▓▓▓▓▓░░░ 66%（2/3 已核验）",
        "ts": "400.3"
    }

    relay.handle(ev_progress, "xoxb-test", my_uid="U_BOT", my_bot_id="B_BOT")

    # Inflight must STILL EXIST!
    d = json.loads(inf_file.read_text())
    assert "main:400.1" in d, "Progress message must not close inflight"
    assert len(recorded_memory) == 0, "Progress message must not be appended to chat memory"
    assert len(reactions) == 0, "Progress message must not change reactions"

    # Message from self that is a 60s heartbeat with Slack emoji shortcode
    ev_hb = {
        "type": "message",
        "user": "U_BOT",
        "channel": "C_TEST",
        "thread_ts": "400.0",
        "text": ":hourglass_flowing_sand: Grok-Bot 正在深度分析与检索中（已处理 1 分钟），请稍候...",
        "ts": "400.4"
    }
    relay.handle(ev_hb, "xoxb-test", my_uid="U_BOT", my_bot_id="B_BOT")
    d2 = json.loads(inf_file.read_text())
    assert "main:400.1" in d2, "Heartbeat message must not close inflight"


def test_bot_token_in_dispatched_payload(tmp_path, monkeypatch):
    import relay
    monkeypatch.setenv("OPENAB_INFLIGHT_FILE", str(tmp_path / "inflight.json"))
    monkeypatch.setattr(relay, "APP", "pro1")
    monkeypatch.setattr(S, "call", lambda m, tok, p=None, form=False: {"ok": True, "messages": []})

    sent_payload = []
    import pool
    monkeypatch.setattr(pool, "send", lambda app, payload, poster, logger: sent_payload.append(payload) or "acct1")

    ev = {
        "type": "app_mention",
        "user": "U123",
        "channel": "C999",
        "thread_ts": "500.0",
        "ts": "500.1",
        "text": "<@U_BOT> hello grok"
    }

    relay.handle(ev, "xoxb-pro1-token", my_uid="U_BOT", my_bot_id="B_BOT")
    assert len(sent_payload) == 1
    p = sent_payload[0]
    assert p["app"] == "pro1"
    assert p["bot_token"] == "xoxb-pro1-token"
    assert p["channel"] == "C999"
    assert p["thread_ts"] == "500.0"
    assert "send_reply.py --app pro1" in p["reply_with"]

