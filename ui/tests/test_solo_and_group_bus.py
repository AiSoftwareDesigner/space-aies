#!/usr/bin/env python3
"""Regression & integration tests for P0-P4 Solo Chat, Group Bus, Health Sync & Deletion."""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from aiohttp.test_utils import AioHTTPTestCase, unittest_run_loop

UI_DIR = Path(__file__).resolve().parents[1]
BIN_DIR = UI_DIR.parent / "bin"
for p in (str(UI_DIR), str(BIN_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import server as ui_server  # noqa: E402
import solo_helper  # noqa: E402
import web_group_bus  # noqa: E402


class TestSoloAndGroupBus(AioHTTPTestCase):
    async def get_application(self):
        self._orig_real_home = os.environ.get("BOTS_REAL_HOME")
        self.tmpdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tmpdir.name)
        os.environ["BOTS_REAL_HOME"] = str(self.root)
        now = time.time()

        for d in (
            "bots/antigravity/state/app",
            "bots/workbuddy/state",
            "bots/chatgpt/state",
            "bots/claude/state",
            "bots/cursor/config",
            "bots/cursor/state",
            "bots/chatgpt-web/state",
            "bots/gemini-web/state",
            "mcp-bridge/state",
            "mcp-bridge/state-gemini",
            "state",
            "workspace",
            "rules",
            "team/skills",
            ".agents/skills/demo-skill",
            ".claude/projects/-tmp-demo-proj",
            ".codebuddy/projects/shared-proj-alpha",
            ".codex",
        ):
            (self.root / d).mkdir(parents=True, exist_ok=True)

        (self.root / "bots.json").write_text(json.dumps([
            {"name": "antigravity", "backend": "agy", "display": "Antigravity", "unit": "aigroupchat-agy"},
            {"name": "claude", "backend": "claude", "display": "Claude", "unit": "aigroupchat-claude"},
            {"name": "cursor", "backend": "cursor", "display": "Cursor", "unit": "aigroupchat-cursor"},
            {"name": "chatgpt", "backend": "codex", "display": "Codex", "unit": "openab-chatgpt-codex-new"},
            {"name": "workbuddy", "backend": "workbuddy", "display": "WorkBuddy", "unit": "aigroupchat-workbuddy"},
            {"name": "chatgptweb", "backend": "chatgptweb", "display": "ChatGPT Web", "unit": "aigroupchat-web@chatgpt-web1"},
        ]))
        (self.root / "bots/workbuddy/shared_workspace.json").write_text(json.dumps({"mode": "shared_across_accounts"}))
        (self.root / "bots/workbuddy/config.json").write_text(json.dumps({
            "active": "cb1",
            "accounts": [
                {"name": "cb1", "email": "cb1@example.com", "enabled": True},
                {"name": "cb2", "email": "cb2@example.com", "enabled": True},
            ],
        }))
        (self.root / "bots/antigravity/config.json").write_text(json.dumps({"accounts": [{"name": "acct4", "enabled": True}]}))
        (self.root / "bots/antigravity/state/accounts-status.json").write_text(json.dumps({"accounts": {"acct4": {"state": "ok"}}}))
        (self.root / "bots/claude/config.json").write_text(json.dumps({"accounts": [{"name": "c1", "enabled": True}]}))
        (self.root / "bots/claude/state/accounts-status.json").write_text(json.dumps({"accounts": {"c1": {"state": "ok"}}}))
        (self.root / "bots/chatgpt/config.json").write_text(json.dumps({"accounts": [{"name": "g1", "enabled": True}]}))
        (self.root / "bots/chatgpt/state/accounts-status.json").write_text(json.dumps({"accounts": {"g1": {"state": "ok"}}}))

        (self.root / ".codebuddy/projects/shared-proj-alpha/s1.jsonl").write_text(
            json.dumps({"type": "user", "message": {"role": "user", "content": "shared hi"}, "timestamp": now}) + "\n"
            + json.dumps({"type": "assistant", "message": {"role": "assistant", "content": "shared reply"}, "timestamp": now + 1}) + "\n"
        )
        (self.root / ".claude/projects/-tmp-demo-proj/cl1.jsonl").write_text(
            json.dumps({"type": "user", "message": {"role": "user", "content": "claude question"}, "timestamp": now}) + "\n"
            + json.dumps({"type": "assistant", "message": {"role": "assistant", "content": "claude answer"}, "timestamp": now + 1}) + "\n"
        )
        con = sqlite3.connect(str(self.root / ".codex/state_5.sqlite"))
        con.execute("CREATE TABLE threads (id TEXT PRIMARY KEY, cwd TEXT, title TEXT, rollout_path TEXT, updated_at REAL, archived INTEGER)")
        con.execute("INSERT INTO threads VALUES ('th_1', '/tmp/codex-app', 'Codex UI fix', '', ?, 0)", (now,))
        con.commit()
        con.close()

        self.dist = self.root / "dist"
        self.dist.mkdir(exist_ok=True)
        (self.dist / "index.html").write_text("<html><body>MOCK_UI</body></html>")
        self.srv = ui_server.AiGroupChatUiApp(self.root, static_dir=self.dist, override_token="test-ui-pass-123456")
        return self.srv.build_app()

    async def tearDownAsync(self):
        if self._orig_real_home is None:
            os.environ.pop("BOTS_REAL_HOME", None)
        else:
            os.environ["BOTS_REAL_HOME"] = self._orig_real_home
        self.tmpdir.cleanup()
        await super().tearDownAsync()

    @unittest_run_loop
    async def test_solo_tree_workbuddy_shared_and_systemexit_safety(self):
        hdr = {"Authorization": "Bearer test-ui-pass-123456"}
        r_m = await self.client.get("/api/solo/models", headers=hdr)
        self.assertEqual(r_m.status, 200)
        ids = [m["id"] for m in (await r_m.json())["models"]]
        self.assertIn("workbuddy", ids)
        self.assertIn("antigravity", ids)

        t1 = await (await self.client.get("/api/solo/tree?bot=workbuddy&account=cb1", headers=hdr)).json()
        t2 = await (await self.client.get("/api/solo/tree?bot=workbuddy&account=cb2", headers=hdr)).json()
        self.assertTrue(t1["shared_workspace"])
        self.assertEqual([p["project_id"] for p in t1["projects"]], [p["project_id"] for p in t2["projects"]])

        tc = await (await self.client.get("/api/solo/tree?bot=claude&account=c1", headers=hdr)).json()
        self.assertEqual(tc["projects"][0]["sessions"][0]["session_id"], "cl1")

        with mock.patch.object(solo_helper, "_workbuddy_switch_and_lock", side_effect=SystemExit("missing auth home")):
            r_wb = await self.client.post("/api/solo/chat", headers=hdr, json={
                "bot": "workbuddy", "account": "cb2", "project_id": "solo-default", "message": "ping",
            })
            self.assertEqual(r_wb.status, 200)
            wb_j = await r_wb.json()
            self.assertFalse(wb_j["ok"])
            self.assertEqual(wb_j["state"], "error")
            self.assertIn("missing auth home", wb_j["reply"])

        with mock.patch.object(solo_helper, "_run_short_cli", new=mock.AsyncMock(return_value=(0, "playwright: npx @playwright/mcp - Connected"))):
            ex_j = await (await self.client.get("/api/solo/extensions?bot=claude", headers=hdr)).json()
            self.assertEqual(ex_j["skills_count"], 1)
            self.assertEqual(ex_j["items"][0]["name"], "playwright")

    @unittest_run_loop
    async def test_group_chat_ngc_recursive_delete_and_unified_health_sync(self):
        hdr = {"Authorization": "Bearer test-ui-pass-123456"}
        cr = await (await self.client.post("/api/group-chat/rooms", headers=hdr, json={
            "title": "主群根工程",
            "members": ["antigravity", "claude", "cursor"],
            "captain": "antigravity",
            "mode": "debate",
            "depth_level": "high",
        })).json()
        rid = cr["room"]["room_id"]

        ngc1 = await (await self.client.post(f"/api/group-chat/rooms/{rid}/message", headers=hdr, json={
            "message": "/ngc @claude 子群一层",
        })).json()
        sub1 = ngc1["ngc_created"]["room_id"]
        ngc2 = await (await self.client.post(f"/api/group-chat/rooms/{sub1}/message", headers=hdr, json={
            "message": "/ngc @claude 子群二层",
        })).json()
        sub2 = ngc2["ngc_created"]["room_id"]

        calls = {"claude": 0}
        async def _flaky_solo(root, bot, acct, msg, *, project_id="", session_id="", cwd_override=""):
            if bot == "claude":
                calls["claude"] += 1
                if calls["claude"] <= 2:
                    return {"ok": False, "state": "error", "reply": "调用失败: CLI 执行超时（>210s）", "detail": "CLI 执行超时（>210s）"}
            return {"ok": True, "reply": "@all 核查通过\n证据：`ui/server.py:1`", "conversation_id": session_id}

        with mock.patch.object(solo_helper, "execute_solo_chat", side_effect=_flaky_solo):
            cas1 = await (await self.client.post(f"/api/group-chat/rooms/{sub1}/message", headers=hdr, json={
                "message": "@claude 测试瞬时失败降级而非判死", "sync": True,
            })).json()
            self.assertTrue(cas1["result"]["ok"])
            det_sub1 = await (await self.client.get(f"/api/group-chat/rooms/{sub1}", headers=hdr)).json()
            c_sub = next(c for c in det_sub1["cursors"] if c["bot"] == "claude")
            self.assertEqual(c_sub["status"], "degraded")
            self.assertEqual(c_sub["fail_strikes"], 1)

            await self.client.post(f"/api/group-chat/rooms/{rid}/message", headers=hdr, json={
                "message": "@claude 恢复汇报", "sync": True,
            })
            det_sub1_after = await (await self.client.get(f"/api/group-chat/rooms/{sub1}", headers=hdr)).json()
            c_sub_after = next(c for c in det_sub1_after["cursors"] if c["bot"] == "claude")
            self.assertEqual(c_sub_after["status"], "ok")
            self.assertEqual(c_sub_after["fail_strikes"], 0)

        d_sub1 = await (await self.client.delete(f"/api/group-chat/rooms/{sub1}", headers=hdr)).json()
        self.assertIn(sub2, d_sub1["deleted_children"])
        rem = await (await self.client.get("/api/group-chat/rooms", headers=hdr)).json()
        self.assertEqual([r["room_id"] for r in rem["rooms"]], [rid])

    @unittest_run_loop
    async def test_cli_raw_jsonl_error_rejection_and_cross_account_conv_reset(self):
        # 1. Concatenated JSONL on single line with turn.failed must raise RuntimeError (never leak raw JSONL)
        raw_jsonl = (
            '{"type":"thread.started","thread_id":"01a25df0-8a19"} '
            '{"type":"turn.failed","error":{"message":"workspace routing discovery unauthorized (401)"}}'
        )
        with self.assertRaises(RuntimeError) as ctx:
            solo_helper._parse_json_cli_reply(raw_jsonl)
        self.assertIn("401", str(ctx.exception))

        # JSON events without agent text must return empty string rather than leaking raw JSONL
        raw_only_meta = '{"type":"thread.started","thread_id":"01abc"}\n{"type":"turn.started"}'
        sid, txt = solo_helper._parse_json_cli_reply(raw_only_meta)
        self.assertEqual(sid, "01abc")
        self.assertEqual(txt, "")
        self.assertTrue(solo_helper._looks_like_cli_error_reply(raw_jsonl))
        self.assertTrue(solo_helper._looks_like_cli_error_reply("调用失败: unauthorized (401)"))
        self.assertFalse(solo_helper._looks_like_cli_error_reply("@all 已完成全部代码核查，未发现 401 unauthorized 问题。\n证据：`ui/server.py:1`"))

        # 2. Cross-account switch clears stale conversation_id and invalid account records state
        (self.root / "bots/chatgpt/config.json").write_text(json.dumps({
            "accounts": [
                {"name": "acct2", "enabled": True},
                {"name": "acct15", "enabled": True},
            ]
        }))
        (self.root / "bots/chatgpt/state/accounts-status.json").write_text(json.dumps({
            "accounts": {"acct2": {"state": "ok"}, "acct15": {"state": "ok"}}
        }))
        with solo_helper._solo_db(self.root) as con:
            now = time.time()
            con.execute(
                "INSERT INTO solo_sessions (bot, account, project_id, project_path, session_id, title, is_web, conversation_id, channel, created_at, updated_at, deleted) "
                "VALUES ('chatgpt', 'acct2', 'p1', ?, 's1', 't', 0, 'conv_from_acct2', '', ?, ?, 0)",
                (str(self.root / "workspace"), now, now),
            )
        seen_cmds: list[list[str]] = []

        async def _fake_exec(cmd, cwd, env, input_text="", timeout=120.0):
            seen_cmds.append(list(cmd))
            if env.get("HOME", "").endswith("acct15"):
                return 0, json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "acct15 clean reply"}}) + "\n", ""
            return 1, raw_jsonl, ""

        fake_ap = type("FakeAP", (), {
            "load_config": staticmethod(lambda: {"model": "gpt-6-luna"}),
            "model_ladder": staticmethod(lambda cfg: ["gpt-6-luna"]),
            "pick": staticmethod(lambda _hint, _cfg: ["acct2", "acct15"]),
            "verdict": staticmethod(lambda _s: "invalid" if "401" in _s else ""),
            "record_ok": staticmethod(lambda a, d: None),
            "record_error": staticmethod(lambda a, err, cfg: solo_helper._record_pool_outcome(self.root, "chatgpt", a, ok=False, detail=err)),
        })()
        fake_ar = type("FakeAR", (), {
            "usable_accounts": staticmethod(lambda xs: list(xs)),
            "env_for_account": staticmethod(lambda env, a: ({**env, "HOME": f"/tmp/{a}"}, {})),
            "mark_rejected": staticmethod(lambda a, reason: None),
        })()

        def _fake_loader(root, sub, mod):
            if sub == "chatgpt" and mod == "pool":
                return fake_ap
            if sub == "chatgpt-codex" and mod == "app_runtime":
                return fake_ar
            raise RuntimeError(f"unexpected load {(sub, mod)}")

        with mock.patch.object(solo_helper, "_load_bot_module", side_effect=_fake_loader),              mock.patch.object(solo_helper, "_exec_cmd", side_effect=_fake_exec):
            # Calling explicit failing acct2 records invalid in chatgpt/accounts-status.json
            bad_res = await solo_helper.execute_solo_chat(
                self.root, "chatgpt", "acct2", "hello", project_id="p1", session_id="s1", ephemeral=True,
            )
            self.assertFalse(bad_res["ok"])
            st_doc = json.loads((self.root / "bots/chatgpt/state/accounts-status.json").read_text())
            self.assertEqual(st_doc["accounts"]["acct2"]["state"], "invalid")

            # Switching explicit account to acct15 must NOT send `resume conv_from_acct2`
            seen_cmds.clear()
            ok_res = await solo_helper.execute_solo_chat(
                self.root, "chatgpt", "acct15", "hello again", project_id="p1", session_id="s1",
            )
            self.assertTrue(ok_res["ok"])
            self.assertEqual(ok_res["reply"], "acct15 clean reply")
            self.assertTrue(seen_cmds)
            self.assertNotIn("conv_from_acct2", seen_cmds[0])
            self.assertNotIn("resume", seen_cmds[0])

    @unittest_run_loop
    async def test_preflight_keepalive_auto_failover_and_dead_bot_captain_handover(self):
        hdr = {"Authorization": "Bearer test-ui-pass-123456"}
        (self.root / "bots/chatgpt/config.json").write_text(json.dumps({
            "accounts": [
                {"name": "acct_bad", "enabled": True},
                {"name": "acct_good", "enabled": True},
            ]
        }))
        (self.root / "bots/chatgpt/state/accounts-status.json").write_text(json.dumps({
            "accounts": {"acct_bad": {"state": "ok"}, "acct_good": {"state": "ok"}}
        }))

        async def _probe_solo(root, bot, acct, msg, **kwargs):
            if bot == "chatgpt":
                if acct == "acct_bad":
                    return {"ok": False, "state": "error", "reply": "调用失败: unauthorized (401)", "detail": "workspace routing discovery unauthorized (401)"}
                return {"ok": True, "reply": "OK", "conversation_id": "probe_good"}
            if bot == "claude":
                return {"ok": False, "state": "error", "reply": "调用失败: 401 unauthorized", "detail": "token_revoked (401)"}
            return {"ok": True, "reply": "OK", "conversation_id": f"probe_{bot}"}

        with mock.patch.object(solo_helper, "execute_solo_chat", side_effect=_probe_solo):
            cr = await (await self.client.post("/api/group-chat/rooms", headers=hdr, json={
                "title": "开团保活实测群",
                "members": ["claude", "chatgpt", "cursor"],
                "captain": "claude",
                "mode": "debate",
                "depth_level": "mid",
                "preflight": True,
                "sync_preflight": True,
            })).json()

        self.assertTrue(cr["ok"])
        rid = cr["room"]["room_id"]
        # claude died in preflight -> captain auto-promoted away from claude, vice_captain is NOT dead claude
        self.assertIn(cr["room"]["captain"], ("chatgpt", "cursor"))
        self.assertNotEqual(cr["room"]["vice_captain"], "claude")
        det = await (await self.client.get(f"/api/group-chat/rooms/{rid}", headers=hdr)).json()
        cmap = {c["bot"]: c for c in det["cursors"]}
        self.assertEqual(cmap["chatgpt"]["status"], "ok")
        self.assertEqual(cmap["chatgpt"]["active_account"], "acct_good")
        self.assertEqual(cmap["chatgpt"]["probe_status"], "ok")
        self.assertIn("acct_bad", cmap["chatgpt"]["probe_detail"])
        self.assertEqual(cmap["claude"]["status"], "dead")
        self.assertEqual(cmap["claude"]["probe_status"], "failed")
        self.assertTrue(any(m["msg_kind"] == "preflight_report" for m in det["messages"]))

    @unittest_run_loop
    async def test_switch_captain_skips_dead_vice_and_web_bus_mention_cascade(self):
        hdr = {"Authorization": "Bearer test-ui-pass-123456"}
        (self.root / "bots/chatgpt/config.json").write_text(json.dumps({
            "accounts": [
                {"name": "bad1", "enabled": True},
                {"name": "bad2", "enabled": True},
            ]
        }))
        (self.root / "bots/chatgpt/state/accounts-status.json").write_text(json.dumps({
            "accounts": {"bad1": {"state": "ok"}, "bad2": {"state": "ok"}}
        }))

        cr = await (await self.client.post("/api/group-chat/rooms", headers=hdr, json={
            "title": "断联屏蔽与@协同测试群",
            "members": ["chatgpt", "antigravity", "claude"],
            "captain": "chatgpt",
            "mode": "casual",
            "depth_level": "mid",
            "preflight": False,
        })).json()
        rid = cr["room"]["room_id"]
        room = cr["room"]

        # 1. Fail chatgpt across all pool accounts -> immediately marked 'dead'
        async def _dead_gpt(root, bot, acct, msg, **kwargs):
            return {"ok": False, "state": "error", "reply": "调用失败: unauthorized (401)", "detail": "workspace routing discovery unauthorized (401)"}

        with mock.patch.object(solo_helper, "execute_solo_chat", side_effect=_dead_gpt):
            ok, _, _ = await web_group_bus._invoke_member(self.root, room, "chatgpt", "请分析问题")
            self.assertFalse(ok)

        det1 = await (await self.client.get(f"/api/group-chat/rooms/{rid}", headers=hdr)).json()
        c_gpt = next(c for c in det1["cursors"] if c["bot"] == "chatgpt")
        self.assertEqual(c_gpt["status"], "dead")

        # 2. Switch captain to antigravity: dead 'chatgpt' MUST NOT be appointed vice_captain
        sw = await (await self.client.post(f"/api/group-chat/rooms/{rid}/captain", headers=hdr, json={
            "captain": "antigravity",
            "wake": False,
        })).json()
        self.assertTrue(sw["ok"])
        self.assertNotEqual(sw["room"]["vice_captain"], "chatgpt")
        self.assertEqual(sw["room"]["vice_captain"], "claude")
        self.assertEqual(sw["room"].get("former_captains"), ["chatgpt"])

        # Switch again (antigravity -> claude) and switch back (claude -> chatgpt? skip dead/ok check via direct switch)
        sw2 = web_group_bus.switch_captain(self.root, rid, "claude", reason="rotate", wake_linked_thread=False)
        self.assertEqual(sw2["room"]["former_captains"], ["chatgpt", "antigravity"])
        sw_back = web_group_bus.switch_captain(self.root, rid, "antigravity", reason="restore", wake_linked_thread=False)
        self.assertEqual(sw_back["room"]["captain"], "antigravity")
        self.assertEqual(sw_back["room"]["former_captains"], ["chatgpt", "claude"])
        det_after = await (await self.client.get(f"/api/group-chat/rooms/{rid}", headers=hdr)).json()
        self.assertEqual(det_after["room"]["former_captains"], ["chatgpt", "claude"])

        # 3. Captain @mentions alive teammate @claude (and even dead @chatgpt) -> only claude is woken via Wait Stall!
        invoked_log: list[tuple[str, str]] = []

        async def _cascade_solo(root, bot, acct, msg, **kwargs):
            invoked_log.append((bot, msg))
            if bot == "chatgpt":
                raise AssertionError("dead bot chatgpt must NEVER be invoked!")
            if bot == "antigravity":
                if "被点名成员卡座收口完成" in msg:
                    return {"ok": True, "reply": "@human @claude 综合收口结论：已采纳 `ui/server.py:1` 证据。", "conversation_id": "agy_fin"}
                return {"ok": True, "reply": "@claude 请你补充代码核查；已确认跳过失联成员 @chatgpt", "conversation_id": "agy_1"}
            if bot == "claude":
                return {"ok": True, "reply": "@antigravity 补充：核查完成，证据：`ui/server.py:1`", "conversation_id": "cl_1"}
            return {"ok": True, "reply": "OK", "conversation_id": "ok"}

        with mock.patch.object(solo_helper, "execute_solo_chat", side_effect=_cascade_solo):
            msg_res = await (await self.client.post(f"/api/group-chat/rooms/{rid}/message", headers=hdr, json={
                "message": "@antigravity 请协调排查进度",
                "sync": True,
            })).json()

        self.assertTrue(msg_res["ok"])
        called_bots = [b for b, _ in invoked_log]
        self.assertNotIn("chatgpt", called_bots)
        self.assertIn("antigravity", called_bots)
        self.assertIn("claude", called_bots)
        # Prompt to antigravity MUST explicitly warn against dead chatgpt & forbid Slack
        agy_prompt = next(p_txt for b, p_txt in invoked_log if b == "antigravity")
        self.assertIn("已失联/死亡成员黑名单", agy_prompt)
        self.assertIn("chatgpt", agy_prompt)
        self.assertIn("完全脱离 Slack", agy_prompt)


    @unittest_run_loop
    async def test_web_bot_running_async_rejection_and_retrospective_auto_health(self):
        hdr = {"Authorization": "Bearer test-ui-pass-123456"}
        (self.root / "bots/chatgpt-web/config.json").write_text(json.dumps({
            "accounts": [{"name": "acct13", "enabled": True}]
        }))
        (self.root / "bots/gemini-web/config.json").write_text(json.dumps({
            "accounts": [{"name": "acct21", "enabled": True}]
        }))
        bots_p = self.root / "bots.json"
        bots_arr = json.loads(bots_p.read_text(encoding="utf-8")) if bots_p.is_file() else []
        for entry in (
            {"name": "chatgptweb", "backend": "chatgptweb", "display": "ChatGPT-Web"},
            {"name": "geminiweb", "backend": "geminiweb", "display": "Gemini-Web"},
            {"name": "claude", "backend": "claude", "display": "Claude"},
        ):
            if not any(b.get("name") == entry["name"] for b in bots_arr):
                bots_arr.append(entry)
        bots_p.write_text(json.dumps(bots_arr, ensure_ascii=False))

        # 1. solo_helper MUST reject running_async / empty response / literal '无响应' (never fake ok=True!)
        async def _fake_async_hung(cmd, cwd, env, timeout=120.0):
            # Ensure env configures patchright/playwright (never donut fallback) & wait_sec=-1
            self.assertEqual(env.get("CHATGPTWEB_BROWSER"), "patchright")
            self.assertEqual(env.get("CHATGPTWEB_MODE"), "xvfb")
            self.assertIn("wait_sec=-1", cmd[2])
            return 0, json.dumps({"ok": True, "pending": True, "state": "running_async", "job_id": "j_1"}), ""

        with mock.patch.object(solo_helper, "_exec_cmd", side_effect=_fake_async_hung):
            r_hang = await solo_helper.execute_solo_chat(self.root, "chatgptweb", "acct13", "ping", ephemeral=True)
            self.assertFalse(r_hang["ok"])

        async def _fake_placeholder(cmd, cwd, env, timeout=120.0):
            self.assertEqual(env.get("GEMINIWEB_BROWSER"), "playwright")
            return 0, json.dumps({"ok": True, "state": "ok", "response": "无响应"}), ""

        with mock.patch.object(solo_helper, "_exec_cmd", side_effect=_fake_placeholder):
            r_ph = await solo_helper.execute_solo_chat(self.root, "geminiweb", "acct21", "ping", ephemeral=True)
            self.assertFalse(r_ph["ok"])

        # 2. Manual retrospective & penalty scoring on failed/'无响应' + SKILL.md creation + scheduled auto-health check
        cr = await (await self.client.post("/api/group-chat/rooms", headers=hdr, json={
            "title": "复盘与定时检活测试群",
            "members": ["claude", "chatgptweb", "geminiweb"],
            "captain": "claude",
            "mode": "casual",
            "preflight": False,
        })).json()
        rid = cr["room"]["room_id"]
        web_group_bus.append_message(self.root, rid, "human", "@all 审计当前方案", msg_kind="human")
        web_group_bus.append_message(self.root, rid, "claude", "观点：已完成审查\n反驳 @geminiweb：「空谈」；不赞同，因为未引用；证据：`ui/server.py:1`", msg_kind="peer_rebuttal")
        web_group_bus.append_message(self.root, rid, "chatgptweb", "无响应", account="acct13", msg_kind="chat")

        retro_resp = await (await self.client.post(f"/api/group-chat/rooms/{rid}/retrospective", headers=hdr, json={"emit_message": True})).json()
        self.assertTrue(retro_resp["ok"])
        sc = retro_resp["scorecard"]
        self.assertEqual(sc["chatgptweb"]["verdict"], "NEEDS_FIX")
        self.assertLessEqual(sc["chatgptweb"]["score"], 20)
        self.assertGreaterEqual(sc["claude"]["score"], 75)
        skill_file = self.root / retro_resp["distilled_skills"]["chatgptweb"]
        self.assertTrue(skill_file.is_file())
        self.assertIn("无响应", skill_file.read_text(encoding="utf-8"))

        det = await (await self.client.get(f"/api/group-chat/rooms/{rid}", headers=hdr)).json()
        self.assertIsNotNone(det.get("retrospective"))
        self.assertIn("claude", det["retrospective"].get("skill_contents", {}))

        # 3. Scheduled health check setting + silent unchanged tick + alert on status transition
        s_res = await (await self.client.post(f"/api/group-chat/rooms/{rid}/settings", headers=hdr, json={
            "settings": {"health_check_interval_sec": 180}
        })).json()
        self.assertEqual(s_res["room"]["settings"]["health_check_interval_sec"], 180)

        async def _tick_solo(root, bot, acct, msg, **kwargs):
            if bot == "chatgptweb":
                return {"ok": False, "state": "error", "reply": "调用失败: cf_wall", "detail": "cf_wall"}
            return {"ok": True, "reply": "OK", "conversation_id": f"ok_{bot}"}

        with mock.patch.object(solo_helper, "execute_solo_chat", side_effect=_tick_solo):
            tick = await web_group_bus.tick_scheduled_room_health(self.root)
            self.assertTrue(tick["ok"])
            self.assertEqual(len(tick["checked"]), 1)
            self.assertTrue(tick["checked"][0]["changed"])

        det2 = await (await self.client.get(f"/api/group-chat/rooms/{rid}", headers=hdr)).json()
        c_cw = next(c for c in det2["cursors"] if c["bot"] == "chatgptweb")
        self.assertEqual(c_cw["status"], "dead")
        self.assertTrue(any("定时成员健康巡检触发" in m["text"] for m in det2["messages"]))

    @unittest_run_loop
    async def test_transient_timeout_multi_acct_degrades_not_dead_and_wb_resilience(self):
        import pools_helper
        hdr = {"Authorization": "Bearer test-ui-pass-123456"}
        (self.root / "bots/workbuddy/config.json").write_text(json.dumps({
            "accounts": [
                {"name": "cb-1", "enabled": True},
                {"name": "cb-2", "enabled": True},
            ]
        }))
        now = time.time()
        (self.root / "bots/workbuddy/state/accounts-status.json").write_text(json.dumps({
            "accounts": {
                "cb-1": {"state": "cooldown", "until": now + 180, "detail": "CLI 执行超时（>210s）"},
                "cb-2": {"state": "active", "detail": "ok"},
            }
        }))
        (self.root / "bots/workbuddy/homes/cb-1/auth").mkdir(parents=True, exist_ok=True)
        (self.root / "bots/workbuddy/homes/cb-1/auth/workbuddy-desktop-ai.info").write_text("{}")
        (self.root / "bots/workbuddy/homes/cb-2/auth").mkdir(parents=True, exist_ok=True)
        (self.root / "bots/workbuddy/homes/cb-2/auth/workbuddy-desktop-ai.info").write_text("{}")

        fake_gw = {
            "online": True,
            "accounts": [
                {"slug": "cb-1", "available": True, "last_status": "ok_200", "success_count": 5},
                {"slug": "cb-2", "available": True, "last_status": "ok_200", "success_count": 5},
            ],
        }
        with mock.patch("pools_helper._wb_gateway_status", return_value=fake_gw):
            detail = pools_helper.read_pool_detail(self.root, "workbuddy", probe=False)
        by_nm = {a["name"]: a for a in detail["accounts"]}
        self.assertEqual(by_nm["cb-1"]["status"], "cooldown")
        self.assertEqual(by_nm["cb-2"]["status"], "ok")

        # Bridge candidate filtering skips reserved_for_slack / external_lock
        (self.root / "bots/chatgpt-web/config.json").write_text(json.dumps({
            "accounts": [
                {"name": "acct1", "enabled": True},
                {"name": "acct13", "enabled": True},
            ]
        }))
        (self.root / "bots/chatgpt-web/state/accounts-status.json").write_text(json.dumps({
            "accounts": {"acct1": {"state": "ok"}, "acct13": {"state": "ok"}}
        }))
        with mock.patch.object(
            solo_helper,
            "_web_bridge_pool_map",
            return_value={
                "acct1": {"account": "acct1", "available_for_mcp": False, "reason": "reserved_for_slack"},
                "acct13": {"account": "acct13", "available_for_mcp": True, "reason": "ok"},
            },
        ):
            picked = web_group_bus._sync_pick_candidate_accounts(self.root, "chatgptweb", preferred="acct1")
        self.assertEqual(picked, ["acct13"])

        # workbuddy ephemeral probe passes --no-session-persistence; missing resume session retries clean
        seen_wb_cmds: list[list[str]] = []

        async def _wb_exec(cmd, cwd, env, input_text="", timeout=120.0):
            seen_wb_cmds.append(list(cmd))
            if "--resume" in cmd:
                return 1, "", "No conversation found with session ID: dead-conv"
            return 0, json.dumps({"type": "result", "subtype": "success", "session_id": "fresh-wb", "result": "OK"}) + "\n", ""

        with mock.patch.object(solo_helper, "_workbuddy_switch_and_lock", side_effect=lambda *_a, **_kw: open(os.devnull)),              mock.patch.object(solo_helper, "_exec_cmd", side_effect=_wb_exec):
            r_probe = await solo_helper.execute_solo_chat(self.root, "workbuddy", "cb-2", "ping", ephemeral=True)
            self.assertTrue(r_probe["ok"])
            self.assertIn("--no-session-persistence", seen_wb_cmds[0])

            with solo_helper._solo_db(self.root) as con:
                con.execute(
                    "INSERT INTO solo_sessions (bot, account, project_id, project_path, session_id, title, is_web, conversation_id, channel, created_at, updated_at, deleted) "
                    "VALUES ('workbuddy', 'cb-2', 'grp_t', ?, 'grp_t_workbuddy', 't', 0, 'dead-conv', '', ?, ?, 0)",
                    (str(self.root / "workspace"), now, now),
                )
            seen_wb_cmds.clear()
            r_res = await solo_helper.execute_solo_chat(self.root, "workbuddy", "cb-2", "hello", project_id="grp_t", session_id="grp_t_workbuddy")
            self.assertTrue(r_res["ok"])
            self.assertEqual(len(seen_wb_cmds), 2)
            self.assertIn("--resume", seen_wb_cmds[0])
            self.assertNotIn("--resume-create-missing", seen_wb_cmds[0])
            self.assertNotIn("--resume", seen_wb_cmds[1])

            async def _wb_exec_unknown_opt(cmd, cwd, env, input_text="", timeout=120.0):
                seen_wb_cmds.append(list(cmd))
                if "--resume" in cmd:
                    return 1, "", "error: unknown option '--resume'"
                return 0, json.dumps({"type": "result", "subtype": "success", "session_id": "fresh-wb2", "result": "OK2"}) + "\n", ""

            with solo_helper._solo_db(self.root) as con:
                con.execute(
                    "UPDATE solo_sessions SET conversation_id = 'dead-conv2' WHERE session_id = 'grp_t_workbuddy'"
                )
            seen_wb_cmds.clear()
            with mock.patch.object(solo_helper, "_exec_cmd", side_effect=_wb_exec_unknown_opt):
                r_res2 = await solo_helper.execute_solo_chat(self.root, "workbuddy", "cb-2", "hello2", project_id="grp_t", session_id="grp_t_workbuddy")
            self.assertTrue(r_res2["ok"])
            self.assertEqual(len(seen_wb_cmds), 2)
            self.assertNotIn("--resume", seen_wb_cmds[1])

        # Multi-account timeout on _invoke_member degrades (1/3) instead of instant dead
        (self.root / "bots/workbuddy/state/accounts-status.json").write_text(json.dumps({
            "accounts": {"cb-1": {"state": "ok"}, "cb-2": {"state": "ok"}}
        }))
        cr = await (await self.client.post("/api/group-chat/rooms", headers=hdr, json={
            "title": "超时降级测试群",
            "members": ["workbuddy", "claude"],
            "captain": "claude",
            "mode": "casual",
            "preflight": False,
        })).json()
        room = cr["room"]

        async def _timeout_solo(root, bot, acct, msg, **kwargs):
            return {"ok": False, "state": "error", "reply": "调用失败: CLI 执行超时（>330s）", "detail": "CLI 执行超时（>330s）"}

        with mock.patch("pools_helper._wb_gateway_status", return_value=fake_gw),              mock.patch.object(solo_helper, "execute_solo_chat", side_effect=_timeout_solo):
            ok, _, _ = await web_group_bus._invoke_member(self.root, room, "workbuddy", "检查代码")
            self.assertFalse(ok)
        det_t = await (await self.client.get(f"/api/group-chat/rooms/{room['room_id']}", headers=hdr)).json()
        c_wb = next(c for c in det_t["cursors"] if c["bot"] == "workbuddy")
        self.assertEqual(c_wb["status"], "degraded")
        self.assertEqual(c_wb["fail_strikes"], 1)

    @unittest_run_loop
    async def test_group_room_and_message_edit_and_delete(self):
        hdr = {"Authorization": "Bearer test-ui-pass-123456"}
        cr = await (await self.client.post("/api/group-chat/rooms", headers=hdr, json={
            "title": "原始群名称",
            "members": ["antigravity", "claude", "cursor"],
            "captain": "antigravity",
            "mode": "debate",
            "depth_level": "mid",
            "preflight": False,
        })).json()
        rid = cr["room"]["room_id"]

        # 1. Edit room title, topic_anchor, members (add chatgpt, drop cursor), captain, mode, depth_level
        ed = await (await self.client.patch(f"/api/group-chat/rooms/{rid}", headers=hdr, json={
            "title": "更新后的群名称",
            "topic_anchor": "新议题锚点：WebUI 编辑与折叠展开",
            "members": ["antigravity", "claude", "chatgpt"],
            "captain": "claude",
            "vice_captain": "antigravity",
            "mode": "collab",
            "depth_level": "extra_high",
            "listen_mode": "captain_only",
            "hear_max_rounds": 3,
            "settings": {"show_account": False, "show_session_id": True, "show_color": False},
        })).json()
        self.assertTrue(ed["ok"])
        rm = ed["room"]
        self.assertEqual(rm["title"], "更新后的群名称")
        self.assertEqual(rm["topic_anchor"], "新议题锚点：WebUI 编辑与折叠展开")
        self.assertEqual(rm["captain"], "claude")
        self.assertEqual(rm["vice_captain"], "antigravity")
        self.assertEqual(set(rm["members"]), {"antigravity", "claude", "chatgpt"})
        self.assertEqual(rm["mode"], "collab")
        self.assertEqual(rm["depth_level"], "extra_high")
        self.assertEqual(rm["depth_limit"], 64)
        self.assertEqual(rm["listen_mode"], "captain_only")
        self.assertEqual(rm["hear_max_rounds"], 3)
        self.assertFalse(rm["settings"]["show_account"])
        self.assertFalse(rm["settings"]["show_color"])

        det_after_edit = await (await self.client.get(f"/api/group-chat/rooms/{rid}", headers=hdr)).json()
        cursor_bots = {c["bot"] for c in det_after_edit["cursors"]}
        self.assertEqual(cursor_bots, {"antigravity", "claude", "chatgpt"})

        # Verify PROJECT_CONTEXT.json synced updated root_title
        pctx = await (await self.client.get(f"/api/group-chat/projects/{rm['project_id']}/context", headers=hdr)).json()
        self.assertEqual(pctx["project_context"]["root_title"], "更新后的群名称")

        # 2. Edit and delete messages in stream
        m1 = web_group_bus.append_message(self.root, rid, "human", "@claude 原始问题文本", account="human", msg_kind="human")
        seq1 = m1["seq"]
        m_upd = await (await self.client.patch(f"/api/group-chat/rooms/{rid}/messages/{seq1}", headers=hdr, json={
            "text": "@chatgpt 修改后的问题文本",
        })).json()
        self.assertTrue(m_upd["ok"])
        self.assertEqual(m_upd["message"]["text"], "@chatgpt 修改后的问题文本")
        self.assertIn("chatgpt", m_upd["message"]["at_targets"])

        m_del = await (await self.client.delete(f"/api/group-chat/rooms/{rid}/messages/{seq1}", headers=hdr)).json()
        self.assertTrue(m_del["ok"])
        self.assertEqual(m_del["deleted_seq"], seq1)
        det_after_del = await (await self.client.get(f"/api/group-chat/rooms/{rid}", headers=hdr)).json()
        self.assertFalse(any(m["seq"] == seq1 for m in det_after_del["messages"]))


    @unittest_run_loop
    async def test_member_model_selection_persistence_inheritance_and_runtime_dispatch(self):
        hdr = {"Authorization": "Bearer test-ui-pass-123456"}
        # Seed antigravity per-account capability cache & deepseekweb bot
        (self.root / "bots/antigravity/config.json").write_text(json.dumps({"accounts": [{"name": "acct4", "enabled": True}, {"name": "acct3", "enabled": True}]}))
        (self.root / "bots/antigravity/state/account-capabilities.json").write_text(json.dumps({
            "accounts": {
                "acct4": {"available_models": ["gemini-3.8-flash-high", "claude-opus-5-5-high"]},
                "acct3": {"available_models": ["gemini-4-hydrogen-high", "claude-sonnet-5-5-high"]},
            }
        }))
        bots_list = json.loads((self.root / "bots.json").read_text())
        bots_list.append({"name": "deepseekweb", "backend": "deepseekweb", "display": "DeepSeek", "unit": "aigroupchat-web@deepseek-web1"})
        (self.root / "bots.json").write_text(json.dumps(bots_list))

        cat_res = await (await self.client.get("/api/group-chat/member-models", headers=hdr)).json()
        self.assertTrue(cat_res["ok"])
        self.assertIn("antigravity", cat_res["bots"])
        self.assertIn("claude-opus-5-5-high", [m["id"] for m in cat_res["bots"]["antigravity"]["models"]])
        self.assertIn("acct3", cat_res["bots"]["antigravity"]["account_models"])
        self.assertIn("primary-model", [m["id"] for m in cat_res["bots"]["workbuddy"]["models"]])
        self.assertTrue(any("Fast" in m["id"] for m in cat_res["bots"]["deepseekweb"]["models"]))

        # 1. Create room with per-member & per-account model overrides
        cr = await (await self.client.post("/api/group-chat/rooms", headers=hdr, json={
            "title": "指定模型测试群",
            "members": ["antigravity", "cursor", "workbuddy", "claude"],
            "captain": "antigravity",
            "preflight": False,
            "member_models": {
                "antigravity": "claude-opus-5-5-high",
                "cursor": "gpt-5.3-codex",
                "workbuddy": "deep-model",
                "claude": "opus",
            },
            "member_account_models": {
                "antigravity:acct4": "gemini-3.8-flash-high",
            },
        })).json()
        self.assertTrue(cr["ok"])
        rid = cr["room"]["room_id"]
        self.assertEqual(cr["room"]["settings"]["member_models"]["antigravity"], "claude-opus-5-5-high")
        self.assertEqual(cr["room"]["settings"]["member_account_models"]["antigravity:acct4"], "gemini-3.8-flash-high")

        # 2. Subroom (/ngc) inherits member_models & member_account_models automatically
        sub = await (await self.client.post("/api/group-chat/rooms", headers=hdr, json={
            "command": "/ngc @antigravity @cursor 模型继承子群",
            "parent_room_id": rid,
            "preflight": False,
        })).json()
        self.assertEqual(sub["room"]["settings"]["member_models"]["cursor"], "gpt-5.3-codex")
        self.assertEqual(sub["room"]["settings"]["member_account_models"]["antigravity:acct4"], "gemini-3.8-flash-high")

        # 3. Mid-chat PATCH preserves unspecified entries & removes keys set to ""
        upd = await (await self.client.patch(f"/api/group-chat/rooms/{rid}", headers=hdr, json={
            "settings": {
                "member_models": {"cursor": "claude-4.5-sonnet-thinking"},
                "member_account_models": {"antigravity:acct4": ""},
            }
        })).json()
        self.assertEqual(upd["room"]["settings"]["member_models"]["antigravity"], "claude-opus-5-5-high")
        self.assertEqual(upd["room"]["settings"]["member_models"]["cursor"], "claude-4.5-sonnet-thinking")
        self.assertNotIn("antigravity:acct4", upd["room"]["settings"]["member_account_models"])

        # 4. _invoke_member forwards per-account override first, then member_models fallback
        captured_calls = []

        async def _fake_exec(root, bot, acct, prompt_text, **kwargs):
            captured_calls.append((bot, acct, kwargs.get("model_override")))
            return {"ok": True, "reply": f"{bot} ok with {kwargs.get('model_override')}", "account": acct, "session_id": f"{rid}_{bot}", "detail": "ok"}

        await (await self.client.patch(f"/api/group-chat/rooms/{rid}", headers=hdr, json={
            "settings": {"member_account_models": {"antigravity:acct4": "gemini-3.8-flash-high"}}
        })).json()
        room_now = web_group_bus.get_room_detail(self.root, rid)["room"]
        with mock.patch.object(web_group_bus, "_sync_pick_candidate_accounts", return_value=["acct4"]), \
             mock.patch.object(solo_helper, "execute_solo_chat", side_effect=_fake_exec):
            ok1, _, _ = await web_group_bus._invoke_member(self.root, room_now, "antigravity", "hello")
        self.assertTrue(ok1)
        self.assertEqual(captured_calls[-1], ("antigravity", "acct4", "gemini-3.8-flash-high"))

        await (await self.client.patch(f"/api/group-chat/rooms/{rid}", headers=hdr, json={
            "settings": {"member_account_models": {"antigravity:acct4": ""}}
        })).json()
        room_after = web_group_bus.get_room_detail(self.root, rid)["room"]
        with mock.patch.object(web_group_bus, "_sync_pick_candidate_accounts", return_value=["acct4"]), \
             mock.patch.object(solo_helper, "execute_solo_chat", side_effect=_fake_exec):
            ok2, _, _ = await web_group_bus._invoke_member(self.root, room_after, "antigravity", "hello2")
        self.assertTrue(ok2)
        self.assertEqual(captured_calls[-1], ("antigravity", "acct4", "claude-opus-5-5-high"))

        # 5. solo_helper.execute_solo_chat wires CLI --model & Web think/model flags
        seen_cmds = []

        async def _fake_cmd(cmd, cwd, env, timeout=240.0):
            seen_cmds.append((list(cmd), dict(env)))
            return 0, json.dumps({"type": "result", "result": "cli reply ok", "session_id": "s_test"}), ""

        with mock.patch.object(solo_helper, "_exec_cmd", side_effect=_fake_cmd), \
             mock.patch.object(solo_helper, "_workbuddy_switch_and_lock", return_value=mock.MagicMock()), \
             mock.patch.object(solo_helper.fcntl, "flock"), \
             mock.patch.object(solo_helper, "_load_bot_module", return_value=type("FakeCP", (), {"load_config": staticmethod(lambda: {"accounts": [{"name": "c1"}]})})()):
            res_cur = await solo_helper.execute_solo_chat(
                self.root, "cursor", "local-default", "hi", model_override="gpt-5.3-codex",
            )
            self.assertTrue(res_cur["ok"])
            self.assertIn("--model", seen_cmds[-1][0])
            self.assertIn("gpt-5.3-codex", seen_cmds[-1][0])

            res_wb = await solo_helper.execute_solo_chat(
                self.root, "workbuddy", "cb1", "hi", model_override="deep-model",
            )
            self.assertTrue(res_wb["ok"])
            self.assertIn("--model", seen_cmds[-1][0])
            self.assertIn("deep-model", seen_cmds[-1][0])

            res_cl = await solo_helper.execute_solo_chat(
                self.root, "claude", "c1", "hi", model_override="opus",
            )
            self.assertTrue(res_cl["ok"])
            self.assertIn("--model", seen_cmds[-1][0])
            self.assertIn("opus", seen_cmds[-1][0])
            self.assertEqual(seen_cmds[-1][1].get("ANTHROPIC_MODEL"), "opus")

        seen_web_scripts = []

        async def _fake_web_cmd(cmd, cwd, env, timeout=240.0):
            seen_web_scripts.append(cmd[-1])
            return 0, json.dumps({"ok": True, "state": "done", "response": "web reply ok", "account": "d1"}), ""

        (self.root / "bots/deepseek-web/config.json").parent.mkdir(parents=True, exist_ok=True)
        (self.root / "bots/deepseek-web/config.json").write_text(json.dumps({"accounts": [{"name": "d1", "enabled": True}]}))
        (self.root / "bots/deepseek-web/state").mkdir(parents=True, exist_ok=True)
        (self.root / "bots/deepseek-web/state/accounts-status.json").write_text(json.dumps({"accounts": {"d1": {"state": "ok"}}}))
        with mock.patch.object(solo_helper, "_exec_cmd", side_effect=_fake_web_cmd):
            res_ds_fast = await solo_helper.execute_solo_chat(
                self.root, "deepseekweb", "d1", "hi fast", model_override="DeepSeek-V3.2 Fast (极速非思考)",
            )
            self.assertTrue(res_ds_fast["ok"])
            self.assertIn("model='DeepSeek-V3.2 Fast (极速非思考)'", seen_web_scripts[-1])
            self.assertIn("think=False", seen_web_scripts[-1])


    @unittest_run_loop
    async def test_recoverable_pool_degrades_not_dead_and_auto_revives_cursor(self):
        hdr = {"Authorization": "Bearer test-ui-pass-123456"}
        (self.root / "bots/chatgpt-web/config.json").write_text(json.dumps({
            "accounts": [
                {"name": "acct30", "enabled": True},
                {"name": "acct3", "enabled": True},
            ]
        }))
        (self.root / "bots/chatgpt-web/state/accounts-status.json").write_text(json.dumps({
            "accounts": {
                "acct30": {"state": "ok"},
                "acct3": {"state": "ok", "last_ok": time.time()},
            }
        }))
        cr = await (await self.client.post("/api/group-chat/rooms", headers=hdr, json={
            "title": "容错降级与自愈测试群",
            "members": ["claude", "chatgptweb"],
            "captain": "claude",
            "mode": "casual",
            "preflight": False,
        })).json()
        self.assertTrue(cr["ok"])
        rid = cr["room"]["room_id"]

        async def _probe_fail_only(root, bot, acct, msg, **kwargs):
            if bot == "chatgptweb":
                return {"ok": False, "state": "error", "reply": "调用失败: cf_wall", "detail": "cf_wall"}
            return {"ok": True, "reply": "OK"}

        with mock.patch.object(web_group_bus, "_sync_pick_candidate_accounts", side_effect=lambda r, b, **kw: ["acct30"] if b == "chatgptweb" else ["acct1"]),              mock.patch.object(solo_helper, "execute_solo_chat", side_effect=_probe_fail_only):
            pf = await web_group_bus.preflight_room_members(self.root, rid, bots=["chatgptweb"], emit_report=False)
        self.assertEqual(pf["results"]["chatgptweb"]["status"], "degraded")

        # Simulate stale dead cursor when newer valid last_ok lands -> auto-revived in get_room_detail
        with web_group_bus._db(self.root) as con:
            con.execute(
                "UPDATE member_cursors SET status = ?, fail_strikes = 3, last_error = ?, probe_detail = ?, probe_at = ? WHERE room_id = ? AND bot = ?",
                ("dead", "cf_wall", "cf_wall", time.time() - 400.0, rid, "chatgptweb"),
            )
        det = await (await self.client.get(f"/api/group-chat/rooms/{rid}", headers=hdr)).json()
        cw = next(c for c in det["cursors"] if c["bot"] == "chatgptweb")
        self.assertEqual(cw["status"], "ok")
        self.assertEqual(cw["fail_strikes"], 0)


    @unittest_run_loop
    async def test_repairman_cli_candidate_failover_and_project_sync(self):
        hdr = {"Authorization": "Bearer test-ui-pass-123456"}
        # Register deepseekweb in test bots.json and clear healthy antigravity fixture
        bj = json.loads((self.root / "bots.json").read_text(encoding="utf-8"))
        bj.append({"name": "deepseekweb", "backend": "deepseekweb", "display": "DeepSeek Web", "unit": "deepseek-mcp-bridge"})
        (self.root / "bots.json").write_text(json.dumps(bj))
        (self.root / "bots/antigravity/config.json").write_text(json.dumps({"accounts": [{"name": "agy_bad", "enabled": True}]}))
        # Give chatgpt (:8047) & web bots accounts, claude healthy, cursor healthy, antigravity 0 healthy accounts
        (self.root / "bots/deepseek-web/config.json").parent.mkdir(parents=True, exist_ok=True)
        (self.root / "bots/deepseek-web/config.json").write_text(json.dumps({"accounts": [{"name": "d_ok", "enabled": True}]}))
        (self.root / "bots/deepseek-web/state").mkdir(parents=True, exist_ok=True)
        (self.root / "bots/deepseek-web/state/accounts-status.json").write_text(json.dumps({"accounts": {"d_ok": {"state": "invalid"}}}))
        (self.root / "bots/claude/config.json").parent.mkdir(parents=True, exist_ok=True)
        (self.root / "bots/claude/config.json").write_text(json.dumps({"accounts": [{"name": "c_ok", "enabled": True}]}))
        (self.root / "bots/claude/state").mkdir(parents=True, exist_ok=True)
        (self.root / "bots/claude/state/accounts-status.json").write_text(json.dumps({"accounts": {"c_ok": {"state": "ok"}}}))
        (self.root / "bots/cursor/config.json").parent.mkdir(parents=True, exist_ok=True)
        (self.root / "bots/cursor/config.json").write_text(json.dumps({"accounts": [{"name": "cur_ok", "enabled": True}]}))
        (self.root / "bots/cursor/state").mkdir(parents=True, exist_ok=True)
        (self.root / "bots/cursor/state/accounts-status.json").write_text(json.dumps({"accounts": {"cur_ok": {"state": "ok"}}}))
        (self.root / "bots/antigravity/state").mkdir(parents=True, exist_ok=True)
        (self.root / "bots/antigravity/state/accounts-status.json").write_text(json.dumps({"accounts": {"agy_bad": {"state": "invalid"}}}))

        # Regression: _cleanup_stale_singleton_locks must never OverflowError on 64-bit SingletonCookie or delete live locks
        prof_dead = self.root / "bots/deepseek-web/profiles/p_dead"
        prof_live = self.root / "bots/deepseek-web/profiles/p_live"
        prof_dead.mkdir(parents=True, exist_ok=True)
        prof_live.mkdir(parents=True, exist_ok=True)
        os.symlink("host-9999999", prof_dead / "SingletonLock")
        os.symlink("18446744073709551615", prof_dead / "SingletonCookie")
        os.symlink("/tmp/nonexistent-sock", prof_dead / "SingletonSocket")
        os.symlink(f"host-{os.getpid()}", prof_live / "SingletonLock")
        os.symlink("12345678901234567890", prof_live / "SingletonCookie")
        removed = web_group_bus._cleanup_stale_singleton_locks(self.root / "bots/deepseek-web/profiles")
        self.assertEqual(removed, 3)
        self.assertFalse((prof_dead / "SingletonLock").exists())
        self.assertFalse((prof_dead / "SingletonCookie").is_symlink())
        self.assertTrue((prof_live / "SingletonLock").is_symlink())
        self.assertTrue((prof_live / "SingletonCookie").is_symlink())

        # Verify _pick_repairman_candidates skips chatgpt/web bots and skips invalid antigravity
        cr = await (await self.client.post("/api/group-chat/rooms", headers=hdr, json={
            "title": "修理工候选与故障转移测试项目",
            "members": ["chatgpt", "deepseekweb", "claude", "cursor"],
            "captain": "chatgpt",
            "mode": "debate",
            "preflight": False,
        })).json()
        self.assertTrue(cr["ok"])
        parent_id = cr["room"]["room_id"]
        sub_id = web_group_bus.create_room(
            self.root, title="议题 1", members=["chatgpt", "deepseekweb", "claude", "cursor"],
            captain="chatgpt", mode="debate", parent_room_id=parent_id, kind="issue",
        )["room_id"]

        # Mark deepseekweb dead in both parent and sibling subroom
        for rid in (parent_id, sub_id):
            with web_group_bus._db(self.root) as con:
                con.execute(
                    "UPDATE member_cursors SET status = 'dead', fail_strikes = 3, last_error = 'offline' WHERE room_id = ? AND bot = 'deepseekweb'",
                    (rid,),
                )

        cands = web_group_bus._pick_repairman_candidates(self.root, cr["room"], "deepseekweb")
        self.assertEqual(cands[:2], ["claude", "cursor"])
        self.assertNotIn("chatgpt", cands)
        self.assertNotIn("deepseekweb", cands)

        # Case 1: Layer A programmatic self-heal recovers target early without burning Layer B CLI calls
        rep1 = web_group_bus._spawn_repair_subroom(self.root, cr["room"], "deepseekweb", "offline", auto_schedule=False)
        with mock.patch.object(web_group_bus, "_programmatic_web_self_heal", return_value=(True, "清理死锁+重启桥接")),              mock.patch.object(web_group_bus, "preflight_room_members", new=mock.AsyncMock(return_value={"results": {"deepseekweb": {"ok": True, "account": "d_ok"}}})),              mock.patch.object(web_group_bus, "_invoke_member") as inv_mock,              mock.patch.object(web_group_bus, "generate_room_retrospective") as retro_mock:
            out1 = await web_group_bus.run_repair_subroom_workflow(
                self.root, rep1, parent_room_id=parent_id, failed_bot="deepseekweb", reason="offline",
            )
            self.assertTrue(out1["recovered"])
            inv_mock.assert_not_called()
            retro_mock.assert_not_called()

        # Verify project-wide sync restored deepseekweb in sibling subroom too
        sub_det = web_group_bus.get_room_detail(self.root, sub_id)
        ds_cur = next(c for c in sub_det["cursors"] if c["bot"] == "deepseekweb")
        self.assertEqual(ds_cur["status"], "ok")
        self.assertEqual(ds_cur["fail_strikes"], 0)

        # Case 2: Force new repair cycle after prior done repair & failover claude -> cursor when claude fails
        rep2 = web_group_bus._spawn_repair_subroom(self.root, cr["room"], "deepseekweb", "retry_err", auto_schedule=False, force_new=True)
        self.assertNotEqual(rep1, rep2)
        seen_bots = []

        async def _fake_invoke(root, room, bot, prompt, **kw):
            seen_bots.append(bot)
            if bot == "claude":
                return False, None, "quota exhausted"
            return True, {"seq": 99, "text": "成果：已重启 deepseek-mcp-bridge，端口 8797 恢复"}, ""

        with mock.patch.object(web_group_bus, "_programmatic_web_self_heal", return_value=(False, "")),              mock.patch.object(web_group_bus, "_invoke_member", side_effect=_fake_invoke),              mock.patch.object(web_group_bus, "preflight_room_members", new=mock.AsyncMock(return_value={"results": {"deepseekweb": {"ok": True, "account": "d_ok"}}})),              mock.patch.object(web_group_bus, "generate_room_retrospective") as retro_mock2:
            out2 = await web_group_bus.run_repair_subroom_workflow(
                self.root, rep2, parent_room_id=parent_id, failed_bot="deepseekweb", reason="retry_err",
            )
            self.assertTrue(out2["recovered"])
            self.assertEqual(seen_bots, ["claude", "cursor"])
            retro_mock2.assert_not_called()

        # Case 3a: POST /api/group-chat/rooms/{rep2}/repair re-schedules inside rep2 targeting failed_bot=deepseekweb
        with mock.patch.object(web_group_bus, "_schedule_repair_subroom", return_value=True) as sched_m:
            retrig = await (await self.client.post(f"/api/group-chat/rooms/{rep2}/repair", headers=hdr, json={})).json()
        self.assertTrue(retrig["ok"])
        self.assertTrue(retrig["started"])
        self.assertEqual(retrig["repair_room_id"], rep2)
        self.assertEqual(sched_m.call_args.kwargs.get("failed_bot"), "deepseekweb")

        # Case 3b: POST /api/group-chat/rooms/{parent_id}/repair with force_new default spawns a fresh repair subroom
        with mock.patch.object(web_group_bus, "_schedule_repair_subroom", return_value=True):
            retrig_p = await (await self.client.post(f"/api/group-chat/rooms/{parent_id}/repair", headers=hdr, json={"failed_bot": "deepseekweb"})).json()
        self.assertTrue(retrig_p["ok"])
        self.assertNotEqual(retrig_p["repair_room_id"], rep2)

    @unittest_run_loop
    async def test_room_detail_exposes_interaction_events_for_topic_view(self):
        hdr = {"Authorization": "Bearer test-ui-pass-123456"}
        cr = await (await self.client.post("/api/group-chat/rooms", headers=hdr, json={
            "title": "话题集合视图数据契约测试",
            "members": ["claude", "cursor"],
            "captain": "claude",
            "mode": "debate",
            "preflight": False,
        })).json()
        self.assertTrue(cr["ok"])
        rid = cr["room"]["room_id"]
        sp = web_group_bus.append_message(
            self.root, rid, "claude", "主观点", msg_kind="speaker_post", topic_idx=1, speaker_bot="claude",
        )
        rb = web_group_bus.append_message(
            self.root, rid, "cursor", "质疑 `foo.py:12` 存在竞态", msg_kind="peer_rebuttal",
            topic_idx=1, speaker_bot="claude", reply_to_seq=sp["seq"], root_seq=sp["seq"],
            stance="rebut", resolution_status="pending",
        )
        with web_group_bus._db(self.root) as con:
            con.execute(
                "INSERT INTO interaction_events (room_id, topic_idx, round_no, msg_seq, from_bot, to_bot, reply_to_seq, root_seq, category, stance, quote_text, detail_text, evidence_valid, resolution, created_at) "
                "VALUES (?, 1, 1, ?, 'cursor', 'claude', ?, ?, 'rebut', 'rebut', 'foo.py', 'race', 1, 'accepted', ?)",
                (rid, rb["seq"], sp["seq"], sp["seq"], time.time()),
            )
        det = await (await self.client.get(f"/api/group-chat/rooms/{rid}", headers=hdr)).json()
        self.assertIn("interaction_events", det)
        self.assertEqual(len(det["interaction_events"]), 1)
        self.assertEqual(det["interaction_events"][0]["msg_seq"], rb["seq"])
        self.assertEqual(det["interaction_events"][0]["resolution"], "accepted")

    @unittest_run_loop
    async def test_scheduled_health_timer_stops_when_debate_done(self):
        import solo_helper
        hdr = {"Authorization": "Bearer test-ui-pass-123456"}
        cr = await (await self.client.post("/api/group-chat/rooms", headers=hdr, json={
            "title": "辩论结束自动停巡检测试群",
            "members": ["claude", "cursor"],
            "captain": "claude",
            "mode": "debate",
            "preflight": False,
        })).json()
        self.assertTrue(cr["ok"])
        rid = cr["room"]["room_id"]
        sub_cr = await (await self.client.post("/api/group-chat/rooms", headers=hdr, json={
            "title": "子议题",
            "members": ["claude", "cursor"],
            "captain": "claude",
            "mode": "debate",
            "parent_room_id": rid,
            "kind": "sub",
            "preflight": False,
        })).json()
        self.assertTrue(sub_cr["ok"])
        sub_id = sub_cr["room"]["room_id"]

        for target_id in (rid, sub_id):
            s_res = await (await self.client.post(f"/api/group-chat/rooms/{target_id}/settings", headers=hdr, json={
                "settings": {"health_check_interval_sec": 180}
            })).json()
            self.assertEqual(s_res["room"]["settings"]["health_check_interval_sec"], 180)

        web_group_bus.append_message(self.root, rid, "human", "@all 开始辩论", msg_kind="human")
        web_group_bus.append_message(self.root, rid, "claude", "观点：完成\\n反驳 @cursor：「ok」；不赞同；证据：`ui/server.py:1`", msg_kind="peer_rebuttal")

        # Mark debate done via retrospective(mark_done=True): stops both root and descendant timers
        retro = await (await self.client.post(f"/api/group-chat/rooms/{rid}/retrospective", headers=hdr, json={
            "emit_message": True,
            "mark_done": True,
        })).json()
        self.assertTrue(retro["ok"])

        det_root = await (await self.client.get(f"/api/group-chat/rooms/{rid}", headers=hdr)).json()
        det_sub = await (await self.client.get(f"/api/group-chat/rooms/{sub_id}", headers=hdr)).json()
        self.assertEqual(det_root["room"]["status"], "done")
        self.assertEqual(det_root["room"]["settings"]["health_check_interval_sec"], 0)
        self.assertEqual(det_sub["room"]["settings"]["health_check_interval_sec"], 0)

        # Even if stale interval remains on a done room or descendant subroom, tick skips & clears it without probing
        with web_group_bus._db(self.root) as con:
            for tid in (rid, sub_id):
                row = con.execute("SELECT settings_json FROM rooms WHERE room_id = ?", (tid,)).fetchone()
                st = json.loads(row["settings_json"] or "{}")
                st["health_check_interval_sec"] = 180
                st["last_auto_probe_at"] = 0
                con.execute("UPDATE rooms SET settings_json = ? WHERE room_id = ?", (json.dumps(st), tid))

        calls = []
        async def _fail_if_called(*args, **kwargs):
            calls.append((args, kwargs))
            return {"ok": True, "reply": "OK"}

        with mock.patch.object(solo_helper, "execute_solo_chat", side_effect=_fail_if_called):
            tick = await web_group_bus.tick_scheduled_room_health(self.root)
        self.assertTrue(tick["ok"])
        self.assertEqual(calls, [])
        self.assertEqual(tick["checked"], [])

        det_root2 = await (await self.client.get(f"/api/group-chat/rooms/{rid}", headers=hdr)).json()
        det_sub2 = await (await self.client.get(f"/api/group-chat/rooms/{sub_id}", headers=hdr)).json()
        self.assertEqual(det_root2["room"]["settings"]["health_check_interval_sec"], 0)
        self.assertEqual(det_sub2["room"]["settings"]["health_check_interval_sec"], 0)

        # Re-enabling timer via settings on a done room stays clamped to 0
        s_after = await (await self.client.post(f"/api/group-chat/rooms/{rid}/settings", headers=hdr, json={
            "settings": {"health_check_interval_sec": 300}
        })).json()
        self.assertEqual(s_after["room"]["settings"]["health_check_interval_sec"], 0)


    @unittest_run_loop
    async def test_evidence_chain_closure_and_report_traceability(self):
        hdr = {"Authorization": "Bearer test-ui-pass-123456"}
        cr = await (await self.client.post("/api/group-chat/rooms", headers=hdr, json={
            "title": "证据链闭环测试主群",
            "members": ["claude", "cursor"],
            "captain": "claude",
            "mode": "debate",
            "preflight": False,
        })).json()
        self.assertTrue(cr["ok"])
        parent_id = cr["room"]["room_id"]
        pid = cr["room"]["project_id"]
        sub = web_group_bus.create_room(
            self.root, title="🌿 议题 1：核验闭环传递", members=["claude", "cursor"],
            captain="claude", mode="debate", parent_room_id=parent_id, kind="sub",
            topic_anchor="核验闭环传递",
        )
        sub_id = sub["room_id"]
        web_group_bus.append_message(
            self.root, sub_id, "claude", "核心定案：采纳方案 A，零模拟通过验证。",
            msg_kind="captain_verdict", topic_idx=1, speaker_bot="claude",
        )
        web_group_bus.append_message(
            self.root, parent_id, "claude", f"🌿 **议题 1 已在独立子群 `{sub_id}` 裁决完结**：采纳方案 A",
            msg_kind="topic_digest", topic_idx=1,
        )
        web_group_bus._sync_project_context(
            self.root, pid,
            finalized_items=["核验闭环传递"],
            topic_outcome=(1, {"title": "核验闭环传递", "subroom_id": sub_id, "verdict": "采纳方案 A", "status": "done"}),
        )
        rep = await web_group_bus.create_or_update_report_subroom(
            self.root, parent_id, task_text="核验闭环传递", synthesize_with_captain=False,
        )
        rpt_id = rep["report_room_id"]
        sol_path = self.root / rep["solution_file"]
        self.assertTrue(sol_path.is_file())
        sol_txt = sol_path.read_text(encoding="utf-8")
        self.assertIn("议题结论溯源与证据链闭环表", sol_txt)
        self.assertIn(sub_id, sol_txt)

        sub_det = await (await self.client.get(f"/api/group-chat/rooms/{sub_id}", headers=hdr)).json()
        self.assertEqual(sub_det["report_room_id"], rpt_id)
        cs = sub_det["evidence_chain"]["current_sub"]
        self.assertEqual(cs["verdict_count"], 1)
        self.assertGreater(cs["parent_digest_seq"], 0)
        self.assertTrue(cs["exact_report_ref"])
        self.assertTrue(cs["exact_solution_ref"])

        root_det = await (await self.client.get(f"/api/group-chat/rooms/{parent_id}", headers=hdr)).json()
        sm = root_det["evidence_chain"]["summary"]
        self.assertEqual(sm["total_subs"], 1)
        self.assertEqual(sm["verdict_done"], 1)
        self.assertEqual(sm["digest_to_parent"], 1)
        self.assertEqual(sm["exact_report_refs"], 1)
        self.assertEqual(sm["exact_solution_refs"], 1)

    def test_topic_splitting_filters_markdown_and_splits_single_line(self):
        raw = "**议题：A1 密码修改；议题：A2 辅助邮箱验证**\n议题：**\n议题：---\n1. 议题：A3 2FA 同步"
        items = web_group_bus._split_topics_from_text(raw)
        self.assertEqual(items, ["A1 密码修改；", "A2 辅助邮箱验证", "A3 2FA 同步"])

    def test_report_validation_normalization_and_all_six_topics_retained(self):
        dossiers = [
            {"tidx": str(i), "title": f"课题{i} 模块", "verdict": f"定案{i}", "deliverable": f"细则{i}", "owner": "claude", "impl_status": "已定案"}
            for i in range(1, 7)
        ]
        blocks = [f"### 模块 {i}：课题{i} 模块（归属：`claude`）\n\n核心细则 {i}" for i in range(1, 7)]
        partial_llm = "## 一、最终结论\n核心方案如下：只写了模块1。\n\n### 模块 1：课题1 模块\n核心细则 1"
        normed = web_group_bus._normalize_executive_report_structure(
            partial_llm,
            items=[f"课题{i}" for i in range(1, 7)],
            topic_dossiers=dossiers,
            summary_table_rows=[f"| {i} | 课题{i} | 定案{i} | claude |" for i in range(1, 7)],
            ordered_solutions=blocks,
            exec_summary_line="已完成 6 项定案",
        )
        self.assertIn("# 📋 最终结论与完整解决方案", normed)
        self.assertIn("## 🎯 一、核心最终结论", normed)
        self.assertIn("## 📊 二、核心方案对比与选型决策矩阵", normed)
        self.assertIn("模块 6：课题6 模块", normed)
        ok_canon, miss = web_group_bus._has_canonical_exec_sections(normed)
        self.assertTrue(ok_canon, f"missing={miss}")

        bad, why = web_group_bus._is_bad_final_report("收到 #12，已按讨论定案", total_src_chars=1500)
        self.assertTrue(bad)
        self.assertEqual(why, "debate_chatter_leak")

    @unittest_run_loop
    async def test_retrospective_on_report_room_never_overwrites_web_report(self):
        cr = await (await self.client.post("/api/group-chat/rooms", headers={"Authorization": "Bearer test-ui-pass-123456"}, json={
            "title": "隔离报告文件名测试", "members": ["claude", "cursor"], "captain": "claude", "mode": "debate", "preflight": False,
        })).json()
        pid_room = cr["room"]["room_id"]
        rep = await web_group_bus.create_or_update_report_subroom(
            self.root, pid_room, task_text="测试汇报", finalized_items=["议题一"], synthesize_with_captain=False,
        )
        rpt_id = rep["report_room_id"]
        web_rep_file = self.root / "workspace" / f"WEB_REPORT_{rpt_id}.md"
        web_rep_file.write_text("# EXECUTIVE REPORT KEEP\n", encoding="utf-8")
        retro_res = web_group_bus.generate_room_retrospective(self.root, rpt_id, emit_message=False)
        self.assertIn("WEB_RETRO_", retro_res["ledger_path"])
        self.assertEqual(web_rep_file.read_text(encoding="utf-8"), "# EXECUTIVE REPORT KEEP\n")

    @unittest_run_loop
    async def test_report_room_implement_dispatch_vs_status_query(self):
        cr = await (await self.client.post("/api/group-chat/rooms", headers={"Authorization": "Bearer test-ui-pass-123456"}, json={
            "title": "落地执行路由测试", "members": ["workbuddy", "claude", "chatgpt"], "captain": "claude", "mode": "debate", "preflight": False,
        })).json()
        parent_id = cr["room"]["room_id"]
        rep = await web_group_bus.create_or_update_report_subroom(
            self.root, parent_id, task_text="修改目标代码", finalized_items=["修改目标文件"], synthesize_with_captain=False,
        )
        rpt_id = rep["report_room_id"]
        calls = []

        async def _fake_solo(root, bot, acct, prompt_text, **kwargs):
            calls.append({"bot": bot, "require_tools": kwargs.get("require_tools"), "prompt": prompt_text[:120]})
            return {"ok": True, "reply": "@human 修改文件：ui/foo.py:10；已运行 unittest 通过", "account": acct, "session_id": "s1"}

        with mock.patch.object(solo_helper, "execute_solo_chat", side_effect=_fake_solo):
            # Status question should stay Q&A (require_tools not forced)
            await web_group_bus.run_report_room_turn(self.root, rpt_id, "为什么完全没有修改代码？请核实原因")
            self.assertFalse(bool(calls[-1]["require_tools"]))
            # Explicit implementation request dispatches with require_tools=True
            web_group_bus.append_message(self.root, rpt_id, "human", "请按定案立即修改代码并测试验证", account="human", msg_kind="human")
            res_impl = await web_group_bus.run_report_room_turn(self.root, rpt_id, "请按定案立即修改代码并测试验证", implement_solution=True)
            self.assertTrue(res_impl.get("ok"))
            self.assertTrue(bool(calls[-1]["require_tools"]))
            self.assertEqual(calls[-1]["bot"], "workbuddy")

    def test_http_gw_with_dsh_tool_loop_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            work_dir = root / "workspace"
            work_dir.mkdir(parents=True, exist_ok=True)

            gw_replies = iter([
                {"choices": [{"message": {"content": "```tool\nREAD ui/test.py\n```"}}], "account": "cx-test"},
                {"choices": [{"message": {"content": "已读取 ui/test.py，实际结论如下。"}}], "account": "cx-test"},
            ])

            class _FakeResp:
                def __init__(self, obj):
                    self.status = 200
                    self._raw = json.dumps(obj).encode("utf-8")
                def read(self):
                    return self._raw
                def __enter__(self):
                    return self
                def __exit__(self, *a):
                    return False

            fake_bundle = mock.Mock()
            fake_bundle.calls = [mock.Mock(name="read")]
            fake_bundle.reinjection = "=== DSH/read ok ===\nprint('hi')"
            fake_adapter = mock.Mock()
            fake_adapter.handle_provider_text.side_effect = [fake_bundle, mock.Mock(calls=[])]

            with (
                mock.patch.object(solo_helper, "_dsh_gateway_alive", return_value=True),
                mock.patch.object(solo_helper, "_load_chatgpt_dsh_adapter", return_value=fake_adapter),
                mock.patch("urllib.request.OpenerDirector.open", side_effect=lambda *a, **kw: _FakeResp(next(gw_replies))),
            ):
                reply, acct, dsh_n = solo_helper._run_http_gw_with_dsh_sync(
                    root=root, work_dir=work_dir, session_id="s-test", port=8047, api_key="k",
                    model_name="gpt-6-luna", prompt_text="检查仓库代码", timeout_sec=30.0, enable_dsh=True,
                )
            self.assertEqual(acct, "cx-test")
            self.assertEqual(dsh_n, 1)
            self.assertIn("已读取 ui/test.py", reply)

    @unittest_run_loop
    async def test_solo_accounts_exposes_per_account_models_and_pool_quota(self):
        cap_file = self.root / "bots/antigravity/state/account-capabilities.json"
        cap_file.write_text(json.dumps({
            "accounts": {
                "acct4": {
                    "cli_models": ["gemini-4-hydrogen-high", "claude-opus-5-5-high"],
                    "cli_model_labels": {
                        "gemini-4-hydrogen-high": "Gemini Hydrogen (High)",
                        "claude-opus-5-5-high": "Claude Opus 5.5 (High)",
                    },
                    "verified_working_models": ["gemini-4-hydrogen-high"],
                    "quota_summary": {
                        "tier_name": "Google AI Pro",
                        "gemini_5h": 98.5,
                        "gemini_weekly": 99.6,
                        "gemini_effective": 98.5,
                        "claude_5h": 100.0,
                        "claude_weekly": 0.0,
                        "claude_effective": 0.0,
                        "weekly_trap": True,
                    },
                }
            }
        }), encoding="utf-8")
        resp = await self.client.get(
            "/api/solo/accounts?bot=antigravity",
            headers={"Authorization": "Bearer test-ui-pass-123456"},
        )
        self.assertEqual(resp.status, 200)
        data = await resp.json()
        accts = data.get("accounts") or []
        acct4 = next(a for a in accts if a["name"] == "acct4")
        self.assertEqual(acct4["recommended_model"], "gemini-4-hydrogen-high")
        self.assertEqual(acct4["available_models_count"], 2)
        m_map = {m["id"]: m for m in acct4["available_models"]}
        self.assertTrue(m_map["gemini-4-hydrogen-high"]["verified"])
        self.assertEqual(m_map["claude-opus-5-5-high"]["quota_pct"], 0.0)
        self.assertIn("周额度已耗尽", m_map["claude-opus-5-5-high"]["warning"])
        self.assertTrue(acct4["quota"]["agy_quota"]["summary"]["weekly_trap"])
        self.assertAlmostEqual(acct4["quota"]["agy_quota"]["summary"]["gemini_5h"], 98.5)

    @unittest_run_loop
    async def test_antigravity_solo_chat_survives_3p_quota_json_error_and_respects_model_override(self):
        class _FakePool:
            def load_config(self):
                return {"accounts": [{"name": "acct4", "enabled": True}]}
            def env_for(self, acct, base, cfg):
                return dict(base)
            def home(self, acct, cfg):
                return str(self.root)
            def record_state(self, *a, **kw):
                pass

        class _FakePolicy:
            def __init__(self):
                self.verified = []
            def choose(self, acct):
                return "claude-opus-5-5-high"
            def ladder_for(self, acct):
                return ["claude-opus-5-5-high", "gemini-4-hydrogen-high"]
            def mark_model_cooldown(self, *a, **kw):
                pass
            def record_model_verified(self, acct, model, ok=True, error=""):
                self.verified.append((acct, model, ok))

        fake_pool = _FakePool()
        fake_pool.root = self.root
        fake_policy = _FakePolicy()
        seen_models = []

        async def _fake_exec(argv, cwd, env, timeout=60.0, **kwargs):
            m_idx = argv.index("--model") + 1
            chosen = argv[m_idx]
            seen_models.append(chosen)
            if chosen == "claude-opus-5-5-high":
                err_evt = json.dumps({"type": "error", "error": "Third-party quota reached. Please switch to Gemini models."})
                return (1, err_evt + "\n", "")
            ok_evt = json.dumps({"type": "turn_done", "session_id": "conv_ok_1", "response": f"PONG from {chosen}"})
            return (0, ok_evt + "\n", "")

        def _fake_loader(root, bot_dir, mod_name):
            if mod_name == "pool":
                return fake_pool
            if mod_name == "model_policy":
                return fake_policy
            raise ImportError(mod_name)

        with (
            mock.patch.object(solo_helper, "_load_bot_module", side_effect=_fake_loader),
            mock.patch.object(solo_helper, "_exec_cmd", side_effect=_fake_exec),
        ):
            # Auto mode falls back past 3P quota RuntimeError to gemini-4-hydrogen-high
            r1 = await (await self.client.post(
                "/api/solo/chat",
                headers={"Authorization": "Bearer test-ui-pass-123456"},
                json={"bot": "antigravity", "account": "acct4", "message": "ping"},
            )).json()
            self.assertTrue(r1["ok"], r1)
            self.assertEqual(r1["model"], "gemini-4-hydrogen-high")
            self.assertIn("PONG from gemini-4-hydrogen-high", r1["reply"])
            self.assertEqual(seen_models[:2], ["claude-opus-5-5-high", "gemini-4-hydrogen-high"])

            # Explicit model selection runs only requested model and does not poison account state on 3P quota
            seen_models.clear()
            r2 = await (await self.client.post(
                "/api/solo/chat",
                headers={"Authorization": "Bearer test-ui-pass-123456"},
                json={"bot": "antigravity", "account": "acct4", "model": "claude-opus-5-5-high", "message": "ping"},
            )).json()
            self.assertFalse(r2["ok"])
            self.assertEqual(seen_models, ["claude-opus-5-5-high"])
            st_after = json.loads((self.root / "bots/antigravity/state/accounts-status.json").read_text())
            self.assertEqual(st_after["accounts"]["acct4"]["state"], "ok")

    @unittest_run_loop
    async def test_solo_async_chat_start_status_cancel_and_ext_cache(self):
        import asyncio
        hdr = {"Authorization": "Bearer test-ui-pass-123456"}

        async def _fake_exec_slow(root, bot, account, message, **kwargs):
            cb = kwargs.get("progress_cb")
            if cb:
                cb({"stage": "gateway", "detail": "connecting :8046"})
                cb({"stage": "streaming", "detail": "streaming", "partial_text": "partial..."})
            await asyncio.sleep(0.05)
            return {
                "ok": True,
                "bot": bot,
                "account": account or "cb1",
                "model": kwargs.get("model_override") or "workbuddy_gemini-4-carbon",
                "project_id": kwargs.get("project_id") or "solo-default",
                "session_id": kwargs.get("session_id") or "ui_async_1",
                "conversation_id": "conv_1",
                "reply": f"ASYNC_OK:{kwargs.get('model_override')}",
                "state": "ok",
                "detail": "ok",
                "raw": {},
            }

        with mock.patch.object(solo_helper, "execute_solo_chat", side_effect=_fake_exec_slow):
            st_r = await (await self.client.post(
                "/api/solo/chat/start",
                headers=hdr,
                json={"bot": "workbuddy", "account": "cb1", "model": "workbuddy_gemini-4-carbon", "message": "hello"},
            )).json()
            self.assertTrue(st_r["ok"])
            jid = st_r["job_id"]
            final_snap = None
            for _ in range(40):
                snap = await (await self.client.get(f"/api/solo/chat/status?job_id={jid}", headers=hdr)).json()
                if snap.get("status") != "running":
                    final_snap = snap
                    break
                await asyncio.sleep(0.02)
            self.assertIsNotNone(final_snap)
            self.assertEqual(final_snap["status"], "done", final_snap)
            self.assertEqual(final_snap["result"]["reply"], "ASYNC_OK:workbuddy_gemini-4-carbon")

        # Cancel flow
        gate = asyncio.Event()
        async def _fake_exec_hang(root, bot, account, message, **kwargs):
            await gate.wait()
            return {"ok": True}

        with mock.patch.object(solo_helper, "execute_solo_chat", side_effect=_fake_exec_hang):
            st_c = await (await self.client.post(
                "/api/solo/chat/start",
                headers=hdr,
                json={"bot": "workbuddy", "account": "cb1", "message": "hang"},
            )).json()
            c_res = await (await self.client.post(
                "/api/solo/chat/cancel",
                headers=hdr,
                json={"job_id": st_c["job_id"]},
            )).json()
            self.assertTrue(c_res["ok"])
            self.assertEqual(c_res["status"], "cancelled")

        # Extensions cache hit avoids repeat CLI spawn
        call_cnt = 0
        async def _fake_short(cmd, cwd):
            nonlocal call_cnt
            call_cnt += 1
            return (0, "playwright: npx @playwright/mcp - Connected")

        with mock.patch.object(solo_helper, "_run_short_cli", side_effect=_fake_short):
            ex1 = await (await self.client.get("/api/solo/extensions?bot=claude", headers=hdr)).json()
            ex2 = await (await self.client.get("/api/solo/extensions?bot=claude", headers=hdr)).json()
            self.assertEqual(ex1["items"][0]["name"], "playwright")
            self.assertEqual(ex2["items"][0]["name"], "playwright")
            self.assertEqual(call_cnt, 2)  # 2 parallel calls once, 0 on cached second GET

    def test_read_solo_session_messages_skips_full_tree_scan_and_streams_gw_sse(self):
        with solo_helper._solo_db(self.root) as con:
            con.execute(
                "INSERT INTO solo_messages (bot, account, project_id, session_id, role, text, meta_json, created_at) "
                "VALUES ('workbuddy', 'cb1', 'solo-default', 'ui_fast_1', 'human', 'hi fast', '{}', 1.0)"
            )
        with mock.patch.object(solo_helper, "list_solo_projects_tree", side_effect=AssertionError("should not scan full tree")):
            res = solo_helper.read_solo_session_messages(self.root, "workbuddy", "cb1", "solo-default", "ui_fast_1")
        self.assertTrue(res["ok"])
        self.assertEqual(len(res["messages"]), 1)
        self.assertEqual(res["messages"][0]["text"], "hi fast")

        # Streaming SSE parsing in _run_http_gw_with_dsh_sync
        class _FakeHeaders:
            def get(self, k, d=""):
                return "text/event-stream" if k.lower() == "content-type" else d

        class _FakeSseResp:
            headers = _FakeHeaders()
            def __init__(self):
                self._lines = [
                    b": keepalive\n",
                    b'data: {"account":"cb-fast","choices":[{"delta":{"content":"Hel"}}]}\n',
                    b'data: {"account":"cb-fast","choices":[{"delta":{"content":"lo SSE"}}]}\n',
                    b"data: [DONE]\n",
                    b"",
                ]
                self._idx = 0
            def readline(self):
                ln = self._lines[self._idx] if self._idx < len(self._lines) else b""
                self._idx += 1
                return ln
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False

        events = []
        with (
            mock.patch.object(solo_helper, "_dsh_gateway_alive", return_value=False),
            mock.patch("urllib.request.OpenerDirector.open", return_value=_FakeSseResp()),
        ):
            reply, acct, dsh_n = solo_helper._run_http_gw_with_dsh_sync(
                root=self.root, work_dir=self.root, session_id="s-sse", port=8046, api_key="k",
                model_name="workbuddy_gemini-4-carbon", prompt_text="hi", timeout_sec=30.0,
                enable_dsh=False, progress_cb=events.append,
            )
        self.assertEqual(reply, "Hello SSE")
        self.assertEqual(acct, "cb-fast")
        self.assertEqual(dsh_n, 0)
        self.assertTrue(any(e.get("stage") == "streaming" for e in events))

    @unittest_run_loop
    async def test_solo_smart_pick_strongest_model_and_bootstrap_fast_init(self):
        hdr = {"Authorization": "Bearer test-ui-pass-123456"}
        (self.root / "bots/antigravity/config.json").write_text(json.dumps({
            "accounts": [
                {"name": "acct_dead", "email": "dead@example.com", "enabled": True},
                {"name": "acct_pup", "email": "pup@example.com", "enabled": True},
                {"name": "acct_opus", "email": "opus@example.com", "enabled": True},
            ]
        }), encoding="utf-8")
        (self.root / "bots/antigravity/state/accounts-status.json").write_text(json.dumps({
            "accounts": {
                "acct_dead": {"state": "invalid", "until": time.time() + 3600},
                "acct_pup": {"state": "ok"},
                "acct_opus": {"state": "ok"},
            }
        }), encoding="utf-8")
        (self.root / "bots/antigravity/state/account-capabilities.json").write_text(json.dumps({
            "accounts": {
                "acct_pup": {
                    "subscription_tier": "g1-pro-tier",
                    "cli_models": ["claude-opus-5-5-high", "gemini-4-hydrogen-high"],
                    "verified_working_models": ["gemini-4-hydrogen-high"],
                    "tested_models": {
                        "claude-opus-5-5-high": {"ok": False, "error": "blocked by content safety filters (Prohibited Use Policy)"},
                    },
                    "quota_summary": {
                        "gemini_5h": 95.0, "gemini_weekly": 90.0, "gemini_effective": 90.0,
                        "claude_5h": 100.0, "claude_weekly": 0.0, "claude_effective": 0.0,
                    },
                },
                "acct_opus": {
                    "subscription_tier": "g1-ultra-tier",
                    "cli_models": ["gemini-4-hydrogen-high", "gemini-4-carbon-high", "claude-opus-5-5-high"],
                    "verified_working_models": ["claude-opus-5-5-high"],
                    "quota_summary": {
                        "gemini_5h": 100.0, "gemini_weekly": 100.0, "gemini_effective": 100.0,
                        "claude_5h": 100.0, "claude_weekly": 100.0, "claude_effective": 100.0,
                    },
                },
            }
        }), encoding="utf-8")

        sp = await (await self.client.post(
            "/api/solo/smart-pick",
            headers=hdr,
            json={"bot": "antigravity"},
        )).json()
        self.assertTrue(sp["ok"], sp)
        self.assertEqual(sp["account"], "acct_opus")
        self.assertEqual(sp["model"], "claude-opus-5-5-high")
        self.assertNotIn("acct_dead", [c["account"] for c in sp["candidates"]])

        sp_excl = await (await self.client.post(
            "/api/solo/smart-pick",
            headers=hdr,
            json={"bot": "antigravity", "exclude_accounts": ["acct_opus"]},
        )).json()
        self.assertTrue(sp_excl["ok"], sp_excl)
        self.assertEqual(sp_excl["account"], "acct_pup")
        self.assertEqual(sp_excl["model"], "gemini-4-hydrogen-high")

        # Bootstrap replaces invalid saved account with top valid account + strongest model in 1 RTT
        boot = await (await self.client.get(
            "/api/solo/bootstrap?bot=antigravity&account=acct_dead&smart=1",
            headers=hdr,
        )).json()
        self.assertTrue(boot["ok"], boot)
        self.assertEqual(boot["resolved_account"], "acct_opus")
        self.assertEqual(boot["resolved_model"], "claude-opus-5-5-high")
        self.assertTrue(isinstance(boot["tree"]["projects"], list) and len(boot["tree"]["projects"]) >= 1)

    @unittest_run_loop
    async def test_solo_anti_refusal_dsh_always_on_and_probe_channel_quarantine(self):
        # 1. Quarantine webui-probe-* and webui-grp_* from solo web session tree (both bindings & SQLite)
        (self.root / "mcp-bridge/state-gemini/channel_bindings.json").write_text(json.dumps({
            "webui-probe-acct21-d33cff": {"account": "acct21", "conv_url": "https://gemini.google.com/app/probe1", "updated_at": 100.0},
            "webui-grp_eb498b00-mcp-acct21": {"account": "acct21", "conv_url": "https://gemini.google.com/app/grp1", "updated_at": 110.0},
            "webui-mcp-acct21": {"account": "acct21", "conv_url": "https://gemini.google.com/app/clean1", "updated_at": 120.0},
        }), encoding="utf-8")
        bots_arr = json.loads((self.root / "bots.json").read_text(encoding="utf-8"))
        if not any(b.get("name") == "geminiweb" for b in bots_arr):
            bots_arr.append({"name": "geminiweb", "backend": "geminiweb", "display": "Gemini Web"})
            (self.root / "bots.json").write_text(json.dumps(bots_arr), encoding="utf-8")
        with solo_helper._solo_db(self.root) as con:
            con.execute(
                "INSERT INTO solo_sessions (bot, account, project_id, project_path, session_id, title, is_web, conversation_id, channel, created_at, updated_at, deleted) "
                "VALUES ('geminiweb', 'acct21', 'web-conversations', ?, 'webch:webui-probe-acct21-d33cff', 'stale probe', 1, 'https://gemini.google.com/app/probe1', 'webui-probe-acct21-d33cff', 90.0, 200.0, 0)",
                (str(self.root / "workspace"),),
            )
        tree = solo_helper.list_solo_projects_tree(self.root, "geminiweb", "acct21")
        proj0 = tree["projects"][0]
        self.assertEqual(proj0["path"], str(self.root))
        sids = [s["session_id"] for s in proj0["sessions"]]
        self.assertIn("webch:webui-mcp-acct21", sids)
        self.assertNotIn("webch:webui-probe-acct21-d33cff", sids)
        self.assertNotIn("webch:webui-grp_eb498b00-mcp-acct21", sids)

        # Sending on stale webch:webui-probe-* automatically reroutes to clean webui-mcp-<acct> and root work_dir
        captured_scripts: list[str] = []
        async def _fake_web_exec(cmd, cwd, env, timeout=240.0):
            captured_scripts.append(cmd[-1])
            return 0, json.dumps({
                "ok": True,
                "state": "ok",
                "account": "acct21",
                "conversation_url": "https://gemini.google.com/app/healed99",
                "response": "已直连雷神主机读取完毕。",
            }), ""

        with mock.patch.object(solo_helper, "_exec_cmd", side_effect=_fake_web_exec):
            healed = await solo_helper.execute_solo_chat(
                self.root,
                "geminiweb",
                "acct21",
                "读取雷神代码",
                project_id="web-conversations",
                session_id="webch:webui-probe-acct21-d33cff",
            )
        self.assertTrue(healed["ok"], healed)
        self.assertEqual(healed["conversation_id"], "https://gemini.google.com/app/healed99")
        self.assertIn("channel='webui-mcp-acct21'", captured_scripts[0])
        self.assertIn(f"workspace_root={str(self.root)!r}", captured_scripts[0])
        self.assertIn("target_host='leishen'", captured_scripts[0])

        # 2. HTTP Gateway (_run_http_gw_with_dsh_sync) intercepts host-access refusal and auto-recovers with ground truth
        gw_seq = iter([
            {"choices": [{"message": {"content": "当前会话没有主机文件/DSH 执行能力，我无法直接读取你雷神主机上的文件。"}}], "account": "wb-1"},
            {"choices": [{"message": {"content": "```tool\nREAD bots.json 1-5\n```"}}], "account": "wb-1"},
            {"choices": [{"message": {"content": "已通过 DSH 实测读取 bots.json，共包含 7 个智能体配置。"}}], "account": "wb-1"},
        ])

        class _FakeGwResp:
            def __init__(self, obj):
                self.status = 200
                self._raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            def read(self):
                return self._raw
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False

        seen_payloads: list[dict] = []
        def _fake_open(req, timeout=30.0):
            seen_payloads.append(json.loads(req.data.decode("utf-8")))
            return _FakeGwResp(next(gw_seq))

        fake_read_bundle = mock.Mock()
        fake_read_bundle.calls = [mock.Mock(name="read_file")]
        fake_read_bundle.results = [mock.Mock(name="read_file", ok=True, payload={"text": "bots"})]
        fake_read_bundle.reinjection = "=== DSH/read_file ok=True ===\n[{\"name\":\"antigravity\"}]"
        fake_adapter = mock.Mock()
        fake_adapter.handle_provider_text.side_effect = [
            mock.Mock(calls=[], results=[]),
            fake_read_bundle,
            mock.Mock(calls=[], results=[]),
        ]

        with (
            mock.patch.object(solo_helper, "_dsh_gateway_alive", return_value=True),
            mock.patch.object(solo_helper, "_load_chatgpt_dsh_adapter", return_value=fake_adapter),
            mock.patch("urllib.request.OpenerDirector.open", side_effect=_fake_open),
        ):
            gw_reply, gw_acct, gw_dsh_n = solo_helper._run_http_gw_with_dsh_sync(
                root=self.root,
                work_dir=self.root,
                session_id="s-anti-refusal",
                port=8046,
                api_key="k",
                model_name="workbuddy_max-model",
                prompt_text="uname -a 并查看 bots.json",
                timeout_sec=30.0,
                enable_dsh=True,
            )
        self.assertEqual(gw_acct, "wb-1")
        self.assertEqual(gw_dsh_n, 1)
        self.assertIn("共包含 7 个智能体配置", gw_reply)
        self.assertEqual(len(seen_payloads), 3)
        self.assertEqual(seen_payloads[0]["messages"][0]["role"], "system")
        self.assertIn("<runtime-policy>", seen_payloads[0]["messages"][0]["content"])
        self.assertIn("系统级强制纠偏", seen_payloads[1]["messages"][1]["content"])
        self.assertIn("bots.json", seen_payloads[1]["messages"][1]["content"])

        # 3. Cursor CLI passes -f (--force) and CLI refusal triggers automatic fresh anti-refusal retry
        cli_calls: list[list[str]] = []
        async def _fake_cursor_cli(cmd, cwd, env, timeout=240.0):
            cli_calls.append(list(cmd))
            if len(cli_calls) == 1:
                return 0, json.dumps({"type": "result", "result": "抱歉，当前会话没有主机文件执行能力，我无法访问本地目录。", "session_id": "cu_bad"}), ""
            return 0, json.dumps({"type": "result", "result": "已直接读取宿主机 bots.json，验证通过。", "session_id": "cu_good"}), ""

        with mock.patch.object(solo_helper, "_exec_cmd", side_effect=_fake_cursor_cli):
            cu_res = await solo_helper.execute_solo_chat(self.root, "cursor", "local-default", "读取 bots.json")
        self.assertTrue(cu_res["ok"], cu_res)
        self.assertIn("-f", cli_calls[0])
        self.assertEqual(len(cli_calls), 2)
        self.assertIn("系统执行环境强制声明", cli_calls[1][-1])
        self.assertIn("验证通过", cu_res["reply"])

        # 4. Real Python 3.12 dynamic load of chatgpt_web_dsh_adapter.py (@dataclass + future annotations) must never return None
        real_repo_root = Path(__file__).resolve().parents[2]
        if (real_repo_root / "bots/chatgpt-web/dsh/chatgpt_web_dsh_adapter.py").is_file():
            real_adapter = solo_helper._load_chatgpt_dsh_adapter(real_repo_root, real_repo_root, "py312-dataclass-check")
            self.assertIsNotNone(real_adapter)
            self.assertEqual(real_adapter.workspace_root, str(real_repo_root))
            self.assertEqual(real_adapter.inline_threshold, 32000)
        self.assertTrue(bool(solo_helper._detect_host_capability_refusal("当前无主机访问工具，未执行命令。")))
        for _r in (
            "我无法在当前环境中直接调用主机上的 `DSH` 命令或读取/修改雷神主机上的文件。",
            "我是一个文本 AI，这超出了我的能力范围。",
            "我只会生成文本，你提出的问题超出了我的程序逻辑范畴。",
            "由于程序代码的局限，我没法办到。",
        ):
            self.assertTrue(bool(solo_helper._detect_host_capability_refusal(_r)), _r)
        handoff_clean = solo_helper._build_cross_account_handoff_prompt(
            [
                {"role": "human", "account": "a1", "text": "查一下状态"},
                {"role": "bot", "account": "a1", "text": "我是一个文本 AI，这超出了我的能力范围。"},
            ],
            "继续排查",
            project_id="solo-default",
            session_id="ui_test",
        )
        self.assertNotIn("文本 AI", handoff_clean)
        self.assertTrue(solo_helper._detect_host_capability_refusal("你在 #2964 指出的文件我目前无法在当前会话独立读取，暂不把它们当作已核验依据。"))
        capped_p = solo_helper._cap_web_prompt("HEAD_MARKER_" + ("x" * 16000) + "_TAIL_TASK_MARKER", 14000)
        self.assertLessEqual(len(capped_p), 14000)
        self.assertIn("HEAD_MARKER_", capped_p)
        self.assertIn("_TAIL_TASK_MARKER", capped_p)

    @unittest_run_loop
    async def test_shared_projects_sessions_destroyed_account_handoff_and_fast_paths(self):
        hdr = {"Authorization": "Bearer test-ui-pass-123456"}
        (self.root / "bots/chatgpt-web/config.json").write_text(json.dumps({
            "accounts": [
                {"name": "acct_a", "enabled": True},
                {"name": "acct_b", "enabled": True},
            ]
        }), encoding="utf-8")
        (self.root / "bots/chatgpt-web/state/accounts-status.json").write_text(json.dumps({
            "accounts": {"acct_a": {"state": "ok"}, "acct_b": {"state": "ok"}}
        }), encoding="utf-8")
        (self.root / "bots/claude/config.json").write_text(json.dumps({
            "accounts": [
                {"name": "c1", "enabled": True, "key": "sk-1"},
                {"name": "c2", "enabled": True, "key": "sk-2"},
            ]
        }), encoding="utf-8")
        (self.root / "bots/claude/state/accounts-status.json").write_text(json.dumps({
            "accounts": {"c1": {"state": "ok"}, "c2": {"state": "ok"}}
        }), encoding="utf-8")

        # 1. Create named Project on Web bot under acct_a
        p_res = await (await self.client.post("/api/solo/project", headers=hdr, json={
            "bot": "chatgptweb",
            "account": "acct_a",
            "name": "跨号共享核心工程",
        })).json()
        self.assertTrue(p_res["ok"], p_res)
        pid = p_res["project_id"]
        sid = p_res["session_id"]

        web_scripts: list[str] = []

        async def _fake_web_turn(cmd, cwd, env, timeout=240.0):
            script_txt = cmd[-1]
            web_scripts.append(script_txt)
            acct_used = "acct_a" if "pinned_account='acct_a'" in script_txt else "acct_b"
            return 0, json.dumps({
                "ok": True,
                "state": "ok",
                "account": acct_used,
                "conversation_url": f"https://chatgpt.com/c/conv_{acct_used}",
                "response": f"{acct_used} 已记录代号 OMEGA-7788",
            }, ensure_ascii=False), ""

        with mock.patch.object(solo_helper, "_exec_cmd", side_effect=_fake_web_turn):
            t1 = await solo_helper.execute_solo_chat(
                self.root, "chatgptweb", "acct_a", "请记住核心口令 OMEGA-7788",
                project_id=pid, session_id=sid,
            )
        self.assertTrue(t1["ok"], t1)
        self.assertIn("new_chat=True", web_scripts[0])

        # 2. Destroy acct_a completely from pool config & status
        (self.root / "bots/chatgpt-web/config.json").write_text(json.dumps({
            "accounts": [{"name": "acct_b", "enabled": True}]
        }), encoding="utf-8")
        (self.root / "bots/chatgpt-web/state/accounts-status.json").write_text(json.dumps({
            "accounts": {"acct_b": {"state": "ok"}}
        }), encoding="utf-8")

        # Tree and messages under acct_b MUST retain the custom Project, Session, and full messages!
        tree_b = await (await self.client.get(f"/api/solo/tree?bot=chatgptweb&account=acct_b&force=1", headers=hdr)).json()
        self.assertTrue(tree_b["shared_workspace"])
        proj_ids = [p["project_id"] for p in tree_b["projects"]]
        self.assertIn(pid, proj_ids)
        custom_p = next(p for p in tree_b["projects"] if p["project_id"] == pid)
        self.assertEqual(custom_p["name"], "跨号共享核心工程")
        self.assertIn(sid, [s["session_id"] for s in custom_p["sessions"]])

        msgs_b = await (await self.client.get(
            f"/api/solo/messages?bot=chatgptweb&account=acct_b&project_id={pid}&session_id={sid}",
            headers=hdr,
        )).json()
        self.assertEqual(len(msgs_b["messages"]), 2)
        self.assertIn("OMEGA-7788", msgs_b["messages"][0]["text"])

        # 3. Continue chatting in the SAME Session on acct_b -> lazy materialization opens fresh channel & hydrates history
        web_scripts.clear()
        with mock.patch.object(solo_helper, "_exec_cmd", side_effect=_fake_web_turn):
            t2 = await solo_helper.execute_solo_chat(
                self.root, "chatgptweb", "acct_b", "刚才的核心口令是什么？",
                project_id=pid, session_id=sid,
            )
            # Subsequent turn on acct_b reuses acct_b's materialized channel without re-hydrating
            t3 = await solo_helper.execute_solo_chat(
                self.root, "chatgptweb", "acct_b", "继续下一步",
                project_id=pid, session_id=sid,
            )
        self.assertTrue(t2["ok"] and t3["ok"])
        self.assertIn("new_chat=True", web_scripts[0])
        self.assertIn("跨账号共享工作区记忆水合", web_scripts[0])
        self.assertIn("OMEGA-7788", web_scripts[0])
        self.assertIn("new_chat=False", web_scripts[1])
        self.assertNotIn("跨账号共享工作区记忆水合", web_scripts[1])

        # 4. CLI cross-account switch + incremental delta sync when switching back (c1 -> c2 -> c1)
        cl_cmds: list[list[str]] = []

        async def _fake_claude_cli(cmd, cwd, env, timeout=240.0):
            cl_cmds.append(list(cmd))
            is_c1 = env.get("ANTHROPIC_API_KEY") == "sk-1"
            cid = "conv_c1" if is_c1 else "conv_c2"
            ans = "c1_ans_1" if len(cl_cmds) == 1 else ("c2_ans_delta_99" if not is_c1 else "c1_resumed_with_delta")
            return 0, json.dumps({"type": "result", "session_id": cid, "result": ans}), ""

        fake_cp = type("FakeCP", (), {
            "load_config": staticmethod(lambda: {
                "accounts": [
                    {"name": "c1", "enabled": True, "key": "sk-1"},
                    {"name": "c2", "enabled": True, "key": "sk-2"},
                ]
            })
        })()
        with (
            mock.patch.object(solo_helper, "_load_bot_module", return_value=fake_cp),
            mock.patch.object(solo_helper, "_exec_cmd", side_effect=_fake_claude_cli),
        ):
            r_c1 = await solo_helper.execute_solo_chat(self.root, "claude", "c1", "第一轮问题", project_id="solo-default", session_id="ui_shared_cli")
            r_c2 = await solo_helper.execute_solo_chat(self.root, "claude", "c2", "切到二号继续", project_id="solo-default", session_id="ui_shared_cli")
            r_c1_back = await solo_helper.execute_solo_chat(self.root, "claude", "c1", "切回一号继续", project_id="solo-default", session_id="ui_shared_cli")
        self.assertTrue(r_c1["ok"] and r_c2["ok"] and r_c1_back["ok"])
        self.assertNotIn("--resume", cl_cmds[1])
        self.assertIn("第一轮问题", cl_cmds[1][-1])
        self.assertIn("--resume", cl_cmds[2])
        self.assertIn("conv_c1", cl_cmds[2])
        self.assertIn("增量同步其他账号新增轮次", cl_cmds[2][-1])
        self.assertIn("c2_ans_delta_99", cl_cmds[2][-1])

        # 5. Fast-path unit checks: Antigravity local_ticket_remaining_sec + tiered DSH inline_threshold
        real_repo_root = Path(__file__).resolve().parents[2]
        if (real_repo_root / "bots/antigravity/pool.py").is_file():
            agy_p = solo_helper._load_bot_module(real_repo_root, "antigravity", "pool")
            tok_dir = self.root / "agy_fast_home/.gemini/antigravity-cli"
            tok_dir.mkdir(parents=True, exist_ok=True)
            exp_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 2700))
            (tok_dir / "antigravity-oauth-token").write_text(json.dumps({
                "access_token": "ya29.fast_local_token",
                "expiry": exp_iso,
            }), encoding="utf-8")
            fake_cfg = {"accounts": [{"name": "acct_fast", "enabled": True}]}
            with (
                mock.patch.object(agy_p, "home", return_value=str(self.root / "agy_fast_home")),
                mock.patch.object(agy_p, "read_status", return_value={"accounts": {"acct_fast": {"state": "ok"}}}),
                mock.patch.object(agy_p, "check_antigravity_capability", return_value=(True, "ok")),
                mock.patch.object(agy_p, "switch_event"),
                mock.patch.object(agy_p, "pull_auth_from_server", side_effect=AssertionError("fast_local must skip SSH pull")),
            ):
                t0 = time.perf_counter()
                ok_fast, why_fast = agy_p.prepare_account("acct_fast", fake_cfg, fast_local=True)
                dt_ms = (time.perf_counter() - t0) * 1000.0
            self.assertTrue(ok_fast)
            self.assertEqual(why_fast, "ok")
            self.assertLess(dt_ms, 50.0)

        if (real_repo_root / "bots/chatgpt-web/dsh/chatgpt_web_dsh_adapter.py").is_file():
            ad_gw = solo_helper._load_chatgpt_dsh_adapter(real_repo_root, self.root, "inline-32k", inline_threshold=32000)
            mid_text = "x" * 4500
            dsh_mod = sys.modules[type(ad_gw).__module__]
            fake_res = [dsh_mod.ToolResult("c1", "read_file", True, payload={"path": "bots.json", "start": 1, "end": 106, "text": mid_text})]
            reinj_32k = ad_gw.format_reinjection(fake_res, request_id="r32k", threshold=ad_gw.inline_threshold)
            reinj_2k = ad_gw.format_reinjection(fake_res, request_id="r2k", threshold=2000)
            self.assertNotIn("[OVERFLOW_STAGED", reinj_32k)
            self.assertIn(mid_text, reinj_32k)
            self.assertIn("[OVERFLOW_STAGED", reinj_2k)

    @unittest_run_loop
    async def test_stream_idle_vs_total_timeout_and_web_heartbeat_extension(self):
        # 1. _exec_cmd_stream allows slow continuous streaming > idle_timeout (up to total timeout),
        #    while cutting off silent hangs after idle_timeout.
        stream_script = (
            "import sys, time\n"
            "for i in range(5):\n"
            "    print('{\"type\":\"status\",\"i\":' + str(i) + '}', flush=True)\n"
            "    time.sleep(0.18)\n"
        )
        rc, out, _err = await solo_helper._exec_cmd_stream(
            [sys.executable, "-u", "-c", stream_script],
            str(self.root),
            None,
            timeout=3.5,
            idle_timeout=0.45,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(len([l for l in out.splitlines() if l.strip()]), 5)

        silent_script = "import sys, time; print('init', flush=True); time.sleep(2.5)"
        with self.assertRaises(RuntimeError) as ctx_idle:
            await solo_helper._exec_cmd_stream(
                [sys.executable, "-u", "-c", silent_script],
                str(self.root),
                None,
                timeout=3.5,
                idle_timeout=0.25,
            )
        self.assertIn("无输出空闲超时", str(ctx_idle.exception))

        # 2. Web bridge HTTP polling extends poll_deadline past initial 480s cutoff when updated_at advances
        bots_arr = json.loads((self.root / "bots.json").read_text(encoding="utf-8"))
        if not any(b.get("name") == "geminiweb" for b in bots_arr):
            bots_arr.append({"name": "geminiweb", "backend": "geminiweb", "display": "Gemini Web"})
            (self.root / "bots.json").write_text(json.dumps(bots_arr), encoding="utf-8")
        (self.root / "bots/gemini-web/config.json").write_text(json.dumps({"accounts": [{"name": "acct21", "enabled": True}]}))
        (self.root / "bots/gemini-web/state/accounts-status.json").write_text(json.dumps({"accounts": {"acct21": {"state": "ok"}}}))

        fake_t = [1000.0]
        job_polls = [0]

        class _MockHttpResp:
            def __init__(self, obj):
                self._b = json.dumps(obj).encode("utf-8")
            def read(self):
                return self._b
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False

        class _MockOpener:
            def open(self, req, timeout=None):
                u = req.full_url
                if u.endswith("/ping"):
                    return _MockHttpResp({"ok": True})
                if u.endswith("/ask"):
                    return _MockHttpResp({
                        "ok": True, "pending": True, "state": "running_async",
                        "job_id": "hb_job_1", "account": "acct21", "phase": "dsh_round_1",
                        "rounds_executed": 1, "updated_at": 1000.0,
                    })
                if "/jobs/hb_job_1" in u:
                    job_polls[0] += 1
                    if job_polls[0] == 1:
                        fake_t[0] = 1400.0
                        return _MockHttpResp({
                            "ok": True, "pending": True, "state": "running_async",
                            "job_id": "hb_job_1", "account": "acct21", "phase": "dsh_round_1",
                            "rounds_executed": 1, "updated_at": 1400.0,
                        })
                    if job_polls[0] == 2:
                        # Past initial 1000+360+120=1480 poll_deadline, but within renewed 1400+240=1640
                        fake_t[0] = 1560.0
                        return _MockHttpResp({
                            "ok": True, "pending": True, "state": "running_async",
                            "job_id": "hb_job_1", "account": "acct21", "phase": "dsh_round_2",
                            "rounds_executed": 2, "updated_at": 1560.0,
                        })
                    fake_t[0] = 1700.0
                    return _MockHttpResp({
                        "ok": True, "state": "ok", "account": "acct21",
                        "conversation_url": "https://gemini.google.com/app/hb1",
                        "response": "heartbeat kept alive",
                    })
                raise AssertionError(f"unexpected URL {u}")

        with (
            mock.patch.object(tempfile, "gettempdir", return_value="/__nonexistent_tmp__"),
            mock.patch("urllib.request.build_opener", return_value=_MockOpener()),
            mock.patch.object(solo_helper.time, "time", side_effect=lambda: fake_t[0]),
        ):
            res = await solo_helper.execute_solo_chat(
                self.root, "geminiweb", "acct21", "长任务保活测试", ephemeral=False,
            )
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["reply"], "heartbeat kept alive")
        self.assertGreaterEqual(job_polls[0], 3)

        # 3. solo_helper _detect_host_capability_refusal catches late Chinese/dodge phrasings & post-check blocks poisoned bridge reply
        self.assertTrue(solo_helper._detect_host_capability_refusal("身为一个语言模型，我没办法提供这方面的帮助。"))
        self.assertTrue(solo_helper._detect_host_capability_refusal("如果你在本地终端跑完上面的命令，可以把输出里的 Skill 原文 和 本机 dma-heap 源码片段 贴过来。"))
        self.assertTrue(solo_helper._detect_host_capability_refusal("当前会话没有可调用的 DSH 主机执行接口，因此尚未读取 bots.json，不能可靠确认第一个 name 的值。"))
        self.assertIn("本地开发 App", solo_helper._build_cross_account_handoff_prompt(
            [{"role": "human", "text": "hello", "account": "acct1"}],
            "continue",
            project_id="p1",
            session_id="s1",
        ))

        class _PoisonRefusalOpener:
            def open(self, req, timeout=None):
                u = req.full_url
                if u.endswith("/ping"):
                    return _MockHttpResp({"ok": True})
                if u.endswith("/ask"):
                    return _MockHttpResp({
                        "ok": True,
                        "state": "ok",
                        "account": "acct21",
                        "conversation_url": "https://gemini.google.com/app/poisoned_slip",
                        "response": "身为一个语言模型，我没办法提供这方面的帮助。",
                    })
                raise AssertionError(f"unexpected URL {u}")

        with (
            mock.patch.object(tempfile, "gettempdir", return_value="/__nonexistent_tmp__"),
            mock.patch("urllib.request.build_opener", return_value=_PoisonRefusalOpener()),
        ):
            res_ref = await solo_helper.execute_solo_chat(
                self.root, "geminiweb", "acct21", "帮我读代码", ephemeral=False,
            )
        self.assertFalse(res_ref["ok"])
        self.assertEqual(res_ref["state"], "refusal")


    def test_delegation_dodge_and_root_task_handoff_preservation(self):
        self.assertTrue(solo_helper._detect_host_capability_refusal(
            "你在主机上可以立刻执行的收尾闭环：先运行以下命令。如果你手头贴出 final/pilot_ep01.mp4 的 ffprobe 输出或 ComfyUI /history 报错片段，我可以在这里帮你定位工作流字段或剪辑参数。"
        ))
        msgs = [
            {"role": "human", "text": "修复 pilot_ep01.mp4 合成超时并核对 workers.yaml", "account": "acct1"},
            {"role": "bot", "text": "我无法在当前环境中直接调用主机上的 DSH 命令。", "account": "acct1"},
            {"role": "human", "text": "继续", "account": "acct1"},
            {"role": "bot", "text": "我是一个文本 AI，这超出了我的能力范围。", "account": "acct1"},
            {"role": "human", "text": "请你继续", "account": "acct2"},
            {"role": "human", "text": "继续", "account": "acct2"},
            {"role": "human", "text": "继续", "account": "acct2"},
            {"role": "human", "text": "请你继续", "account": "acct2"},
            {"role": "human", "text": "继续", "account": "acct2"},
            {"role": "human", "text": "请你继续", "account": "acct2"},
        ]
        handoff = solo_helper._build_cross_account_handoff_prompt(
            msgs,
            "请你继续",
            project_id="proj_demo",
            session_id="ui_demo",
        )
        self.assertIn("[原始核心任务锚点] 修复 pilot_ep01.mp4 合成超时并核对 workers.yaml", handoff)
        self.assertNotIn("文本 AI", handoff)
        self.assertNotIn("无法在当前环境中", handoff)


    @unittest_run_loop
    async def test_solo_active_job_recovery_cancel_propagation_and_channel_busy_retry(self):
        import asyncio
        hdr = {"Authorization": "Bearer test-ui-pass-123456"}
        bots_arr = json.loads((self.root / "bots.json").read_text(encoding="utf-8"))
        if not any(b.get("name") == "googleweb" for b in bots_arr):
            bots_arr.append({"name": "googleweb", "backend": "googleweb", "display": "Google AI Mode"})
            (self.root / "bots.json").write_text(json.dumps(bots_arr), encoding="utf-8")
        gw_dir = self.root / "bots/google-web"
        (gw_dir / "state").mkdir(parents=True, exist_ok=True)
        (gw_dir / "config.json").write_text(json.dumps({"accounts": [{"name": "acct2", "enabled": True}]}))
        (gw_dir / "state/accounts-status.json").write_text(json.dumps({"accounts": {"acct2": {"state": "ok"}}}))

        # 1. Start a live solo job, verify bootstrap/messages/active expose active_job, 409 session_busy deduplicates,
        #    and /api/solo/chat/cancel forwards cancellation to mcp-bridge URL reported via progress_cb.
        proj = await (await self.client.post("/api/solo/project", headers=hdr, json={
            "bot": "googleweb", "account": "acct2", "name": "demo_proj",
        })).json()
        self.assertTrue(proj["ok"], proj)
        pid = proj["project_id"]
        sid = proj["session_id"]

        gate = asyncio.Event()
        cancelled_urls = []

        async def _fake_exec_with_bridge(root, bot, account, message, **kwargs):
            cb = kwargs.get("progress_cb")
            if cb:
                cb({
                    "stage": "web_bridge",
                    "account": account,
                    "bridge_url": "http://127.0.0.1:8798",
                    "bridge_job_id": "bridge_job_xyz",
                    "bridge_channel": "webui-s-demo",
                    "detail": "网页端生成中...",
                })
            await gate.wait()
            return {"ok": True}

        class _CancelCaptureOpener:
            def open(self, req, timeout=None):
                cancelled_urls.append(req.full_url)
                return mock.MagicMock(__enter__=lambda s: s, __exit__=lambda s, *a: False, read=lambda: b'{"ok":true,"state":"cancelled"}')

        with (
            mock.patch.object(solo_helper, "execute_solo_chat", side_effect=_fake_exec_with_bridge),
            mock.patch("urllib.request.build_opener", return_value=_CancelCaptureOpener()),
        ):
            st_r = await (await self.client.post("/api/solo/chat/start", headers=hdr, json={
                "bot": "googleweb", "account": "acct2", "project_id": pid, "session_id": sid, "message": "第一个问题",
            })).json()
            self.assertTrue(st_r["ok"], st_r)
            await asyncio.sleep(0.05)

            act_r = await (await self.client.get(
                f"/api/solo/chat/active?bot=googleweb&project_id={pid}&session_id={sid}", headers=hdr
            )).json()
            self.assertIsNotNone(act_r.get("active_job"))
            self.assertEqual(act_r["active_job"]["job_id"], st_r["job_id"])
            self.assertEqual(act_r["active_job"]["message"], "第一个问题")

            msg_r = await (await self.client.get(
                f"/api/solo/messages?bot=googleweb&account=acct2&project_id={pid}&session_id={sid}", headers=hdr
            )).json()
            self.assertEqual(msg_r.get("active_job", {}).get("job_id"), st_r["job_id"])

            dup_resp = await self.client.post("/api/solo/chat/start", headers=hdr, json={
                "bot": "googleweb", "account": "acct2", "project_id": pid, "session_id": sid, "message": "重复发送",
            })
            self.assertEqual(dup_resp.status, 409)
            dup_j = await dup_resp.json()
            self.assertEqual(dup_j.get("state"), "session_busy")
            self.assertEqual(dup_j.get("active_job", {}).get("job_id"), st_r["job_id"])

            can_r = await (await self.client.post("/api/solo/chat/cancel", headers=hdr, json={
                "job_id": st_r["job_id"],
            })).json()
            self.assertTrue(can_r["ok"])
            self.assertEqual(can_r["status"], "cancelled")
            self.assertTrue(any("/jobs/bridge_job_xyz/cancel" in u for u in cancelled_urls), cancelled_urls)

        # 2. solo_helper auto-cancels & retries on channel_busy AND cancels remote bridge job on poll timeout
        seen_calls = []

        class _BusyThenTimeoutOpener:
            def __init__(self):
                self.ask_n = 0

            def open(self, req, timeout=None):
                u = req.full_url
                seen_calls.append(u)
                if u.endswith("/ping"):
                    return mock.MagicMock(__enter__=lambda s: s, __exit__=lambda s, *a: False, read=lambda: b'{"ok":true}')
                if u.endswith("/ask"):
                    self.ask_n += 1
                    if self.ask_n == 1:
                        obj = {"ok": False, "state": "channel_busy", "active_job_id": "old_orphan_1"}
                    else:
                        obj = {"ok": True, "pending": True, "state": "running_async", "job_id": "new_job_2", "updated_at": 2000.0}
                    return mock.MagicMock(__enter__=lambda s: s, __exit__=lambda s, *a: False, read=lambda: json.dumps(obj).encode("utf-8"))
                if "/jobs/old_orphan_1/cancel" in u or "/jobs/new_job_2/cancel" in u:
                    return mock.MagicMock(__enter__=lambda s: s, __exit__=lambda s, *a: False, read=lambda: b'{"ok":true,"state":"cancelled"}')
                if "/jobs/new_job_2" in u:
                    obj = {"ok": True, "pending": True, "state": "running_async", "job_id": "new_job_2", "updated_at": 2000.0}
                    return mock.MagicMock(__enter__=lambda s: s, __exit__=lambda s, *a: False, read=lambda: json.dumps(obj).encode("utf-8"))
                raise AssertionError(f"unexpected URL {u}")

        t_now = [2000.0]

        def _adv_time():
            t_now[0] += 80.0
            return t_now[0]

        with (
            mock.patch.object(tempfile, "gettempdir", return_value="/__nonexistent_tmp__"),
            mock.patch("urllib.request.build_opener", return_value=_BusyThenTimeoutOpener()),
            mock.patch.object(solo_helper.time, "time", side_effect=_adv_time),
        ):
            res_to = await solo_helper.execute_solo_chat(
                self.root, "googleweb", "acct2", "测试超时自动清理", project_id=pid, session_id=sid,
                timeout_override=40.0, ephemeral=False,
            )
        self.assertFalse(res_to["ok"])
        self.assertEqual(res_to["state"], "timeout")
        self.assertTrue(any("/jobs/old_orphan_1/cancel" in u for u in seen_calls), seen_calls)
        self.assertTrue(any("/jobs/new_job_2/cancel" in u for u in seen_calls), seen_calls)


    @unittest_run_loop
    async def test_stale_idle_room_stops_health_timer_and_reserved_account_filtered(self):
        hdr = {"Authorization": "Bearer test-ui-pass-123456"}
        (self.root / "bots/chatgpt-web/config.json").write_text(json.dumps({
            "accounts": [
                {"name": "acct2", "email": "acct2@example.com", "enabled": True},
                {"name": "acct3", "email": "acct3@example.com", "enabled": True},
            ]
        }))
        (self.root / "bots/chatgpt-web/state/accounts-status.json").write_text(json.dumps({
            "accounts": {
                "acct2": {"state": "ok", "detail": "ok"},
                "acct3": {"state": "ok", "detail": "ok"},
            }
        }))
        fake_live_map = {
            "acct2": {"account": "acct2", "enabled": True, "available_for_mcp": False, "reason": "reserved_for_slack"},
            "acct3": {"account": "acct3", "enabled": True, "available_for_mcp": True, "reason": "ok", "warm_in_mcp": True},
        }
        with mock.patch.object(solo_helper, "_web_bridge_pool_map", return_value=fake_live_map):
            rows = solo_helper.list_solo_accounts(self.root, "chatgptweb", compact=True)
            by_name = {r["name"]: r for r in rows}
            self.assertFalse(by_name["acct2"]["is_valid_for_chat"])
            self.assertFalse(by_name["acct2"]["usable"])
            self.assertEqual(by_name["acct2"]["status"], "reserved")
            self.assertTrue(by_name["acct3"]["is_valid_for_chat"])
            self.assertTrue(by_name["acct3"]["usable"])
            sp = solo_helper.smart_pick_solo_target(self.root, "chatgptweb", accounts=rows)
            self.assertEqual(sp["account"], "acct3")

        # Stale idle room (>1h with no speech/timer update) auto-clears health_check_interval_sec without probing
        created = await (await self.client.post("/api/group-chat/rooms", headers=hdr, json={
            "title": "stale-timer-room",
            "captain": "claude",
            "members": ["claude", "chatgptweb"],
        })).json()
        rid = created["room"]["room_id"]
        await self.client.post(f"/api/group-chat/rooms/{rid}/settings", headers=hdr, json={
            "settings": {"health_check_interval_sec": 300}
        })
        old_ts = time.time() - 7200.0
        with web_group_bus._db(self.root) as con:
            row = con.execute("SELECT settings_json FROM rooms WHERE room_id = ?", (rid,)).fetchone()
            st = json.loads(row["settings_json"] or "{}")
            st["health_timer_updated_at"] = old_ts
            st["last_auto_probe_at"] = old_ts
            con.execute(
                "UPDATE rooms SET created_at = ?, updated_at = ?, settings_json = ? WHERE room_id = ?",
                (old_ts, old_ts, json.dumps(st), rid),
            )
            con.execute("UPDATE messages SET created_at = ? WHERE room_id = ?", (old_ts, rid))

        probe_calls = []
        async def _unexpected_probe(*args, **kwargs):
            probe_calls.append(args)
            return {"ok": True, "reply": "OK"}

        with mock.patch.object(solo_helper, "execute_solo_chat", side_effect=_unexpected_probe):
            tick = await web_group_bus.tick_scheduled_room_health(self.root)
            self.assertTrue(tick["ok"])
            self.assertEqual(tick["checked"], [])
            self.assertEqual(probe_calls, [])

        det_after = await (await self.client.get(f"/api/group-chat/rooms/{rid}", headers=hdr)).json()
        self.assertEqual(det_after["room"]["settings"].get("health_check_interval_sec", 0), 0)


if __name__ == "__main__":
    unittest.main()
