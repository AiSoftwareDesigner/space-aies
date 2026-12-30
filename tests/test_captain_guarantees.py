"""Regression tests for all-bot captain guarantees:
(1) #bot-backchannel thread links sent to human on request / progress / delivery
(2) Circular succession & >2h stall / impaired-bot failover (never 12h dead)
(3) 2-hour RED_LAW milestone audit (no killing active workers) & aged-symlink progress tracking
"""
from __future__ import annotations

import importlib
import json
import os
import sys
import time
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
BIN_DIR = TESTS_DIR.parent / "bin"


def _fresh_import(name: str, root: Path, monkeypatch):
    monkeypatch.setenv("OPENAB_HOME", str(root))
    if str(BIN_DIR) not in sys.path:
        sys.path.insert(0, str(BIN_DIR))
    for k in list(sys.modules):
        if k == name or k in ("acp_common", "captains", "progress_bar", "captain_succession", "repairman", "backchannel"):
            del sys.modules[k]
    return importlib.import_module(name)


def _setup_home(tmp_path: Path, now: float | None = None) -> Path:
    now = now or time.time()
    (tmp_path / "state" / "progress").mkdir(parents=True)
    (tmp_path / "state" / "busy").mkdir(parents=True)
    (tmp_path / "state" / "captain_heartbeat").mkdir(parents=True)
    (tmp_path / "workspace").mkdir(parents=True)
    (tmp_path / "logs").mkdir(parents=True)
    (tmp_path / "team" / "constitution").mkdir(parents=True)
    (tmp_path / "team" / "constitution" / "SUCCESSION_ORDER").write_text(
        "cursor\nantigravity\nchatgpt\nclaude\nworkbuddy\ngeminiweb\nchatgptweb\n",
        encoding="utf-8",
    )
    (tmp_path / "team" / "constitution" / "VICE_CAPTAIN").write_text("cursor\n", encoding="utf-8")
    bots_cfg = [
        {"name": "cursor", "backend": "cursor", "token": "cursor", "unit": "openab-cursor", "bot_id": "UCUR"},
        {"name": "antigravity", "backend": "agy", "token": "agy", "unit": "openab-agy", "bot_id": "UAGY"},
        {"name": "chatgpt", "backend": "chatgpt", "token": "chatgpt", "unit": "openab-chatgpt-codex-new", "bot_id": "UCODEX"},
        {"name": "claude", "backend": "claude", "token": "claude", "unit": "openab-claude", "bot_id": "UCLD"},
        {"name": "workbuddy", "backend": "workbuddy", "token": "workbuddy", "unit": "openab-workbuddy", "bot_id": "UWB", "openab_unit_desired": "disabled"},
        {"name": "geminiweb", "backend": "geminiweb", "token": "geminiweb", "unit": "openab-geminiweb@gemini-web1", "bot_id": "UGW"},
        {"name": "chatgptweb", "backend": "chatgptweb", "token": "chatgptweb", "unit": "openab-web@chatgpt-web1", "bot_id": "UCW"},
    ]
    (tmp_path / "bots.json").write_text(json.dumps(bots_cfg), encoding="utf-8")
    (tmp_path / "state" / "bot_ids.json").write_text(
        json.dumps({b["name"]: b["bot_id"] for b in bots_cfg}),
        encoding="utf-8",
    )
    for pfx in ("cursor", "agy", "chatgpt", "claude", "workbuddy", "geminiweb", "chatgptweb"):
        (tmp_path / f"{pfx}-bot.token").write_text(f"xoxb-{pfx}", encoding="utf-8")
    bc_data = {
        "channel_id": "C0EXAMPLE001",
        "threads": {
            "1793842618.429309": [
                {
                    "thread_ts": "1795457271.100000",
                    "link": "https://slack.com/archives/C0EXAMPLE001/p1795457271100000",
                    "kind": "分工",
                    "title": "聊天模块排查",
                    "phase": "executing",
                    "by": "antigravity",
                    "at": "2026-11-24 18:10:00",
                    "human_channel": "C0EXAMPLE002",
                }
            ]
        },
        "directories": {},
    }
    (tmp_path / "state" / "backchannel.json").write_text(json.dumps(bc_data), encoding="utf-8")
    cap_at = now - 36000  # 10 hours ago (<72h)
    (tmp_path / "state" / "captains.json").write_text(
        json.dumps({
            "1793842618": {
                "user_id": "UWB",
                "name": "workbuddy",
                "source": "human",
                "msg_ts": cap_at,
                "at": time.strftime("%F %T", time.localtime(cap_at)),
            }
        }),
        encoding="utf-8",
    )
    return tmp_path


def test_circular_next_successors_from_workbuddy(tmp_path, monkeypatch):
    root = _setup_home(tmp_path)
    cap = _fresh_import("captains", root, monkeypatch)
    nxt = cap.next_successors("workbuddy")
    assert nxt[:4] == ["geminiweb", "chatgptweb", "cursor", "antigravity"]
    assert "claude" in nxt and "chatgpt" in nxt
    assert "workbuddy" not in nxt


def test_bc_link_sent_on_human_ask_and_member_canned_avoided(tmp_path, monkeypatch):
    root = _setup_home(tmp_path)
    monkeypatch.setenv("OPENAB_BOT", "chatgpt")
    ac = _fresh_import("acp_common", root, monkeypatch)
    ctx = {
        "sender_id": "ULUO",
        "receiver_id": "UCODEX",
        "channel_id": "C0EXAMPLE002",
        "thread_id": "1793842618.429309",
        "message_id": "1795527574.451429",
        "is_bot": False,
    }
    # 1) Member asked for 消息串: must return BC link, NEVER "收到管理员指令...等待队长"
    txt = ac.ack_text(ctx, "<@UCODEX> 请将你的消息串发给我看下，我要看到你们团队得工作过程", captain=False)
    assert "C0EXAMPLE001/p1795457271100000" in txt
    assert "等待队长统一部署" not in txt

    # 2) Member asked for progress: must not emit canned greeting, must attach BC link
    (root / "workspace" / "PROGRESS_1793842618.429309.json").write_text(
        json.dumps({
            "channel": "C0EXAMPLE002",
            "title": "聊天修复",
            "steps": [{"name": "step1", "status": "doing"}],
        }),
        encoding="utf-8",
    )
    txt2 = ac.ack_text(ctx, "<@UCODEX> 队长你们团队还在推进项目进度吗", captain=False)
    assert "等待队长统一部署" not in txt2
    assert "C0EXAMPLE001/p1795457271100000" in txt2

    # 3) enforce_human_outbound auto-attaches BC link even if bot forgot it
    monkeypatch.setenv("OPENAB_USER_TEXT", "请将你的消息串发给我看下")
    enforced = ac.enforce_human_outbound("我已经修复了问题 A，还在查问题 B。", ctx)
    assert "C0EXAMPLE001/p1795457271100000" in enforced


def test_long_stall_over_2h_not_archived_and_skips_impaired_candidate(tmp_path, monkeypatch):
    now = time.time()
    root = _setup_home(tmp_path, now=now)
    # All old BCs marked superseded (forcing synthetic recovery from PROGRESS + captains.json).
    bc = json.loads((root / "state" / "backchannel.json").read_text(encoding="utf-8"))
    bc["threads"]["1793842618.429309"][0]["superseded_at"] = now - 30000
    (root / "state" / "backchannel.json").write_text(json.dumps(bc), encoding="utf-8")

    pfile = root / "workspace" / "PROGRESS_1793842618.429309.json"
    pfile.write_text(json.dumps({
        "channel": "C0EXAMPLE002",
        "title": "聊天修复",
        "steps": [{"name": "排查", "status": "doing"}],
    }), encoding="utf-8")
    os.utime(pfile, (now - 36000, now - 36000))  # 10 hours old

    (root / "state" / "progress" / "1793842618.429309.json").write_text(
        json.dumps({"bot": "workbuddy", "channel": "C0EXAMPLE002", "wakes": 3, "at": now - 36000}),
        encoding="utf-8",
    )
    (root / "state" / "progress" / "activity_1793842618.429309.json").write_text(
        json.dumps({"events": [{"at": now - 36000, "text": "last"}]}),
        encoding="utf-8",
    )
    # Mark chatgpt adapter log as quota-failing, cursor healthy
    (root / "logs" / "chatgpt-adapter.log").write_text(
        "2026-11-25 14:44:00 ERROR ChatGPT-Codex-New 账号池暂无可用账号（额度/冷却）\n",
        encoding="utf-8",
    )

    cs = _fresh_import("captain_succession", root, monkeypatch)
    monkeypatch.setattr(cs, "unit_active", lambda b: b in ("cursor", "chatgpt", "workbuddy"))
    monkeypatch.setattr(cs, "socket_alive", lambda b: b in ("cursor", "chatgpt", "workbuddy"))
    monkeypatch.setattr(cs, "captain_alive", lambda o, b: (b == "cursor", "ok" if b == "cursor" else "no_hb"))

    fields = cs.active_fields()
    assert len(fields) == 1
    assert fields[0]["origin_ts"] == "1793842618.429309"

    hard = cs.captain_verdict("1793842618.429309", "workbuddy")
    soft = cs.soft_stall_verdict("1793842618.429309", "workbuddy", fields[0], hard)
    assert soft["soft_dead"] is True
    assert soft["why"] != "progress_stale_archive"

    # Candidate promotion must choose healthy cursor over disabled/impaired bots
    promoted = []
    monkeypatch.setattr(cs, "SAFE_MODE", False)
    monkeypatch.setattr(cs, "inaugurate_successor", lambda f, old, new, why: promoted.append((old, new, why)) or {"ok": True})
    st = {"threads": {}}
    cs.promote_field(fields[0], st)
    assert promoted and promoted[0][:2] == ("workbuddy", "cursor")


def test_progress_bar_2h_audit_and_old_symlink_recovery(tmp_path, monkeypatch):
    now = time.time()
    root = _setup_home(tmp_path, now=now)
    pb = _fresh_import("progress_bar", root, monkeypatch)

    # Plan file >24h mtime (e.g. 48h old), yet captains.json is 10h old (<72h) and step is open
    pfile = root / "workspace" / "PROGRESS_1793842618.429309.json"
    pfile.write_text(json.dumps({
        "channel": "C0EXAMPLE002",
        "title": "聊天修复",
        "steps": [{"name": "排查", "status": "doing"}],
    }), encoding="utf-8")
    os.utime(pfile, (now - 48 * 3600, now - 48 * 3600))
    assert pb._plan_is_recent_or_active(pfile, now) is True

    # At 2h mark with live=True (active worker), MUST post 2h audit prompt instead of killing worker
    posted = []
    fake_api = lambda tok, m, p, get=False: posted.append((m, p)) or {"ok": True, "ts": "100.2"}
    st = {
        "bot": "cursor",
        "channel": "C0EXAMPLE002",
        "started": now - 7500,  # >2h
        "wakes": 0,
    }
    plan = {"steps": [{"name": "排查", "status": "doing"}]}
    pb._check_2h_milestone("1793842618.429309", st, plan, "cursor", 50, True, now - 30, now, fake_api)
    assert len(posted) == 1
    assert "2小时节点例行核查" in posted[0][1]["text"]
    assert not (root / "state" / "progress" / "escalate_1793842618.429309.json").exists()

    # At 2h mark with live=False and stalled, MUST write escalate flag
    st2 = {"bot": "workbuddy", "channel": "C0EXAMPLE002", "started": now - 7500, "wakes": 0}
    pb._check_2h_milestone("1793842618.429309", st2, plan, "workbuddy", 50, False, now - 3600, now, fake_api)
    esc = root / "state" / "progress" / "escalate_1793842618.429309.json"
    assert esc.exists()
    assert json.loads(esc.read_text(encoding="utf-8"))["reason"] == "2h_cap_stalled"
