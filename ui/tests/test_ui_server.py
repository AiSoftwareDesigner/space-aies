#!/usr/bin/env python3
"""Offline unit + integration tests for AI Group Chat Management UI backend."""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from aiohttp.test_utils import AioHTTPTestCase, TestClient, TestServer, unittest_run_loop

UI_DIR = Path(__file__).resolve().parents[1]
if str(UI_DIR) not in sys.path:
    sys.path.insert(0, str(UI_DIR))

import pools_helper as pools  # noqa: E402
import server as ui_server  # noqa: E402
import solo_helper as solo  # noqa: E402


class TestAiGroupChatUiBackend(AioHTTPTestCase):
    async def get_application(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tmpdir.name)
        now = time.time()

        # Populate mock ai-group-chat layout
        for d in (
            "bots/antigravity/state",
            "bots/workbuddy/state",
            "bots/chatgpt/state",
            "bots/claude/state",
            "bots/cursor/config",
            "bots/cursor/state/app",
            "bots/chatgpt-web/state",
            "bots/gemini-web/state",
            "bots/deepseek-web/state",
            "bots/google-web/state",
            "mcp-bridge/state",
            "mcp-bridge/state-gemini",
            "mcp-bridge/state-deepseek",
            "mcp-bridge/state-google",
            "state/busy",
            "state/side",
            "state/debate",
            "workspace",
            "rules",
            "team/constitution",
            "logs",
            "bin",
        ):
            (self.root / d).mkdir(parents=True, exist_ok=True)

        (self.root / "rules/CAPTAIN").write_text("antigravity\n")
        (self.root / "rules/VICE_CAPTAIN").write_text("cursor\n")
        (self.root / "rules/TEAM_RULES.md").write_text("# Team Rules\n")
        (self.root / "rules/SYSTEM_ARCHITECTURE.md").write_text("# Architecture\n")
        (self.root / "bots.json").write_text(json.dumps([
            {"name": "antigravity", "backend": "agy", "display": "Antigravity", "unit": "aigroupchat-agy", "bot_id": "U01", "role": "captain"},
            {"name": "claude", "backend": "claude", "display": "Claude", "unit": "aigroupchat-claude", "bot_id": "U02", "role": "member"},
        ]))

        (self.root / "bots/claude/config.json").write_text(json.dumps({
            "strategy": "balance",
            "quota_cooldown_min": 60,
            "invalid_cooldown_min": 360,
            "cooling_minutes": 30,
            "accounts": [
                {"name": "acct1", "user": "owner", "key": ("sk-secret-" + "value-12345678"), "base_url": "https://example.com", "model": "deepseek-v4.1-flash", "enabled": True},
            ],
        }))
        (self.root / "bots/claude/state/accounts-status.json").write_text(json.dumps({
            "accounts": {"acct1": {"state": "cooldown", "until": now + 300, "detail": "rate limit"}},
        }))
        (self.root / "bots/antigravity/config.json").write_text(json.dumps({
            "accounts": [{"name": "acct1", "enabled": True, "email": "a1@gmail.com"}],
        }))
        (self.root / "bots/antigravity/state/accounts-status.json").write_text(json.dumps({
            "accounts": {"acct1": {"state": "ok", "until": 0, "last_ok": now}},
        }))
        (self.root / "bots/workbuddy/config.json").write_text(json.dumps({
            "pool": "default", "strategy": "balance",
            "accounts": [{"name": "cb-1", "enabled": True, "email": "wb@gmail.com"}],
        }))
        (self.root / "bots/chatgpt/config.json").write_text(json.dumps({
            "strategy": "round_robin", "model": "gpt-5", "quota_cooldown_min": 180,
            "accounts": [{"name": "acct1", "enabled": True, "email": "gpt@icloud.com", "plan": "free"}],
        }))
        (self.root / "bots/chatgpt-web/config.json").write_text(json.dumps({
            "prefer_accounts": ["acct13"], "quota_cooldown_min": 120,
            "accounts": [{"name": "acct13", "enabled": True, "email": "cw@gmail.com"}],
        }))
        (self.root / "mcp-bridge/state/cooldowns.json").write_text(json.dumps({
            "acct13": {"state": "quota", "until": now + 600, "detail": "limit"},
        }))
        (self.root / "mcp-bridge/state/channel_bindings.json").write_text(json.dumps({
            "gpt-1": {"account": "acct13", "updated_at": now},
        }))
        (self.root / "bots/gemini-web/config.json").write_text(json.dumps({
            "strategy": "balance", "account_max_tier": "pro",
            "accounts": [{"name": "acct4", "enabled": True, "email": "gw@gmail.com"}],
        }))
        (self.root / "bots/deepseek-web/config.json").write_text(json.dumps({
            "accounts": [{"name": "acct11", "enabled": False, "email": "ds@gmail.com"}],
        }))
        (self.root / "bots/cursor/config/cursor.toml").write_text("max_sessions = 64\nsession_ttl_hours = 12\n")
        (self.root / "bots/cursor/state/app/project-sessions.json").write_text(json.dumps({
            "1796000000": {"workspace": "/tmp/proj", "session_id": "s1"},
        }))

        # Stale & dead-PID busy locks
        (self.root / "state/busy/U01_1796000000.json.stale-1").write_text("{}")
        (self.root / "state/busy/U01_1796000001.json").write_text(json.dumps({"pid": 99999999, "since": now - 10, "thread_ts": "1796000001"}))
        (self.root / "state/captains.json").write_text(json.dumps({
            "1796000000": {"name": "cursor", "user_id": "U0C8", "source": "human", "msg_ts": now, "at": "2026-12-07 16:00:00"},
        }))
        (self.root / "state/debate_mode.json").write_text(json.dumps({
            "1796000000": {"enabled": True, "level": "high", "msg_ts": now},
        }))
        (self.root / "state/thread_names.json").write_text(json.dumps({
            "C1:1796000000.123": {"name": "测试任务线程"},
        }))
        (self.root / "workspace/DEBATE_1796000000.md").write_text("# Debate ledger\ncontent\n")
        (self.root / "logs/repairman.log").write_text("2026-12-07 16:00:00 ok line\n2026-12-07 16:00:01 error line\n")

        self.dist = self.root / "dist"
        self.dist.mkdir()
        (self.dist / "index.html").write_text("<html><body>MOCK_UI</body></html>")

        self.app_inst = ui_server.AiGroupChatUiApp(self.root, static_dir=self.dist, override_token="test-ui-pass-123456")
        self._patch_fetch = mock.patch("pools_helper.fetch_local_json", return_value=(False, {"error": "mocked-offline"}))
        self._patch_fetch.start()
        self._patch_fetch2 = mock.patch("ops_helper.fetch_local_json", return_value=(False, {"error": "mocked-offline"}))
        self._patch_fetch2.start()
        return self.app_inst.build_app()

    async def tearDownAsync(self) -> None:
        pools_helper = ui_server.pools
        pools_helper.reset_workbuddy_oauth()
        self._patch_fetch.stop()
        self._patch_fetch2.stop()
        self.tmpdir.cleanup()
        await super().tearDownAsync()

    @unittest_run_loop
    async def test_auth_flow_and_secret_redaction(self):
        # Unauthenticated API blocked, health allowed
        r_h = await self.client.get("/health")
        self.assertEqual(r_h.status, 200)
        r_unauth = await self.client.get("/api/overview")
        self.assertEqual(r_unauth.status, 401)

        # Bad token fails
        r_bad = await self.client.post("/api/auth/login", json={"token": "wrong"})
        self.assertEqual(r_bad.status, 401)

        # Login sets session cookie and grants access
        r_ok = await self.client.post("/api/auth/login", json={"token": "test-ui-pass-123456"})
        self.assertEqual(r_ok.status, 200)
        self.assertIn(ui_server.COOKIE_NAME, r_ok.cookies)

        r_pool = await self.client.get("/api/pools/claude")
        self.assertEqual(r_pool.status, 200)
        pdata = await r_pool.json()
        self.assertEqual(pdata["accounts"][0]["status"], "cooldown")
        self.assertEqual(pdata["accounts"][0]["has_key_masked"], "sk-s...5678")
        self.assertNotIn(("sk-secret-" + "value-12345678"), json.dumps(pdata))

    @unittest_run_loop
    async def test_pool_mutations_and_forbidden_agy_check(self):
        hdr = {"Authorization": "Bearer test-ui-pass-123456"}

        # Forbidden agy check must reject 403
        r_forbid = await self.client.post("/api/pools/antigravity/account/acct1/action", headers=hdr, json={"action": "check"})
        self.assertEqual(r_forbid.status, 403)

        # Clear cooldown on chatgpt-web clears mcp-bridge cooldown too
        r_rst = await self.client.post("/api/pools/chatgpt-web/account/acct13/action", headers=hdr, json={"action": "reset"})
        self.assertEqual(r_rst.status, 200)
        r_cw = await self.client.get("/api/pools/chatgpt-web", headers=hdr)
        self.assertEqual((await r_cw.json())["accounts"][0]["status"], "ok")

        # Disable account via config toggle
        r_dis = await self.client.post("/api/pools/chatgpt-web/account/acct13/action", headers=hdr, json={"action": "disable"})
        self.assertEqual(r_dis.status, 200)
        r_cw2 = await self.client.get("/api/pools/chatgpt-web", headers=hdr)
        self.assertEqual((await r_cw2.json())["accounts"][0]["status"], "disabled")

        # Policy update
        r_pol = await self.client.post("/api/pools/chatgpt/settings", headers=hdr, json={"strategy": "sticky", "quota_cooldown_min": 90})
        self.assertEqual(r_pol.status, 200)
        r_gpt = await self.client.get("/api/pools/chatgpt", headers=hdr)
        self.assertEqual((await r_gpt.json())["policy"]["strategy"], "sticky")

        # Unbind MCP channel
        r_ub = await self.client.post("/api/bridges/chatgpt/unbind", headers=hdr, json={"channel": "gpt-1"})
        self.assertEqual(r_ub.status, 200)
        self.assertTrue((await r_ub.json())["removed"])

    @unittest_run_loop
    async def test_orchestration_cleanup_ledgers_logs_and_service_guard(self):
        hdr = {"Authorization": "Bearer test-ui-pass-123456"}

        r_orch = await self.client.get("/api/orchestration", headers=hdr)
        self.assertEqual(r_orch.status, 200)
        odata = await r_orch.json()
        self.assertEqual(odata["threads"][0]["name"], "测试任务线程")
        self.assertEqual(odata["concurrency"]["busy"]["stale_count"], 1)
        self.assertEqual(len(odata["concurrency"]["busy"]["zombie"]), 1)

        # Clean up stale + dead PID zombie locks
        r_clean = await self.client.post("/api/concurrency/cleanup", headers=hdr, json={"include_zombies": True})
        self.assertEqual(r_clean.status, 200)
        cdata = await r_clean.json()
        self.assertEqual(cdata["removed_stale"], 1)
        self.assertEqual(cdata["removed_zombie"], 1)

        # Read debate ledger & forbid traversal
        r_led = await self.client.get("/api/ledgers/debate/DEBATE_1796000000.md", headers=hdr)
        self.assertEqual(r_led.status, 200)
        self.assertIn("Debate ledger", (await r_led.json())["content"])
        r_bad = await self.client.get("/api/ledgers/debate/../../etc/passwd", headers=hdr)
        self.assertEqual(r_bad.status, 404)
        r_bad2 = await self.client.get("/api/ledgers/debate/DEBATE_bad/..%2Ffoo.md", headers=hdr)
        self.assertEqual(r_bad2.status, 404)
        r_bad3 = await self.client.get("/api/ledgers/debate/not_a_debate.txt", headers=hdr)
        self.assertEqual(r_bad3.status, 400)

        # Overview + bridges + rules endpoints
        r_ov = await self.client.get("/api/overview", headers=hdr)
        self.assertEqual(r_ov.status, 200)
        ov_data = await r_ov.json()
        self.assertEqual(ov_data["pools_summary"]["pools_count"], len(pools.POOL_ORDER))
        r_rules = await self.client.get("/api/rules?doc=TEAM_RULES", headers=hdr)
        self.assertEqual(r_rules.status, 200)
        self.assertIn("Team Rules", (await r_rules.json())["content"])

        # Read log file tail with filter
        r_log = await self.client.get("/api/logs?source=file:logs/repairman.log&q=error", headers=hdr)
        self.assertEqual(r_log.status, 200)
        self.assertEqual((await r_log.json())["lines"], ["2026-12-07 16:00:01 error line"])

        # Self-protection against stopping UI service
        r_self = await self.client.post("/api/services/aigroupchat-ui.service/action", headers=hdr, json={"action": "stop"})
        self.assertEqual(r_self.status, 403)

        # SPA served cleanly
        r_spa = await self.client.get("/")
        self.assertEqual(r_spa.status, 200)
        self.assertIn("MOCK_UI", await r_spa.text())

    async def test_email_steward_overview_and_http_routes(self):
        hdr = {"Authorization": "Bearer test-ui-pass-123456"}
        r_ov = await self.client.get("/api/overview", headers=hdr)
        self.assertEqual(r_ov.status, 200)
        ov_data = await r_ov.json()
        self.assertIn("email_steward", ov_data)
        self.assertIn("gmail_keepalive", ov_data["email_steward"])
        self.assertIn("config", ov_data["email_steward"])

        r_st_sum = await self.client.get("/api/emails/steward/summary", headers=hdr)
        self.assertEqual(r_st_sum.status, 200)
        self.assertTrue((await r_st_sum.json())["ok"])
        with mock.patch("email_directory.tick_gmail_keepalive", return_value={"ok": True, "sealed_total": 1, "gmail_total": 1, "http_promoted": 1, "harvest_imported": 0, "harvest_local_imported": 0, "checked": 0, "logged_in": 0}):
            r_st_run = await self.client.post("/api/emails/steward/run", headers=hdr, json={"force": True})
            self.assertEqual(r_st_run.status, 200)
            st_job_id = (await r_st_run.json())["job"]["job_id"]
            st_cur = None
            for _ in range(40):
                r_st_get = await self.client.get(f"/api/emails/steward/status/{st_job_id}", headers=hdr)
                self.assertEqual(r_st_get.status, 200)
                st_cur = (await r_st_get.json())["job"]
                if st_cur["status"] != "running":
                    break
                await asyncio.sleep(0.02)
            self.assertEqual(st_cur["status"], "done")
        r_st_404 = await self.client.get("/api/emails/steward/status/steward-nonexistent", headers=hdr)
        self.assertEqual(r_st_404.status, 404)


    async def test_p0_bind_sort_and_pool_enrichment(self):
        hdr = {"Authorization": "Bearer test-ui-pass-123456"}
        cg_dir = self.root / "bots/chatgpt-web"
        (cg_dir / "state").mkdir(parents=True, exist_ok=True)
        (self.root / "state").mkdir(parents=True, exist_ok=True)
        (self.root / "mcp-bridge/state").mkdir(parents=True, exist_ok=True)

        long_err = "logged_out periodic_health_check: " + ("detail_segment_" * 20)
        (cg_dir / "config.json").write_text(json.dumps({
            "accounts": [
                {"name": "acct10", "email": "ten@example.com", "enabled": True},
                {"name": "acct2", "email": "", "enabled": True},
                {"name": "acct1", "email": "one@example.com", "enabled": True},
            ]
        }), encoding="utf-8")
        (cg_dir / "state/accounts-status.json").write_text(json.dumps({
            "accounts": {
                "acct1": {"status": "ok", "last_ok": 1796600100},
                "acct2": {"status": "invalid", "detail": long_err, "last_error_ts": 1796600200},
                "acct10": {"status": "ok", "last_ok": 1796600300},
            }
        }), encoding="utf-8")
        (self.root / "state/vault_manifest.json").write_text(json.dumps({
            "accounts": [
                {"slug": "acct2", "email": "two@example.com", "wb_slot": "wb2", "proxy_port": 10802}
            ]
        }), encoding="utf-8")
        (self.root / "mcp-bridge/state/channel_bindings.json").write_text(json.dumps({
            "aliyun-ecs-audit": {"account": "acct10", "updated_at": 100},
            "gpt-10": {"account": "acct1", "updated_at": 200},
            "wb-gpt-1": {"account": "acct2", "updated_at": 300},
            "gpt-2": {"account": "acct1", "updated_at": 400},
            "cursor-gpt-2": {"account": "acct10", "updated_at": 500},
            "gpt-1": {"account": "acct1", "updated_at": 600},
        }), encoding="utf-8")

        # 1. Natural sorting of accounts & grouped natural sorting of channel_bindings + vault enrichment
        r_pool = await self.client.get("/api/pools/chatgpt-web", headers=hdr)
        self.assertEqual(r_pool.status, 200)
        pdata = await r_pool.json()
        self.assertEqual([a["name"] for a in pdata["accounts"]], ["acct1", "acct2", "acct10"])
        acct1, acct2, _ = pdata["accounts"]
        self.assertEqual(acct2["email"], "two@example.com")
        self.assertEqual(acct2["proxy_port"], 10802)
        self.assertEqual(acct2["wb_slot"], "wb2")
        self.assertEqual(acct2["full_detail"], long_err)
        self.assertGreater(len(acct2["full_detail"]), len(acct2["detail"]))
        self.assertEqual(acct2["last_error_ts"], 1796600200)
        self.assertEqual(acct1["last_ok"], 1796600100)
        self.assertEqual(acct1["bound_channels"], ["gpt-1", "gpt-2", "gpt-10"])
        self.assertEqual(
            list(pdata["extra"]["channel_bindings"].keys()),
            ["gpt-1", "gpt-2", "gpt-10", "cursor-gpt-2", "wb-gpt-1", "aliyun-ecs-audit"],
        )

        # 2. Add new binding & rebind via POST /api/bridges/{provider}/bind + validation
        r_bind = await self.client.post(
            "/api/bridges/chatgpt/bind",
            headers=hdr,
            json={"channel": "gpt-3", "account": "acct2", "conv_url": "https://chatgpt.com/c/demo-1"},
        )
        self.assertEqual(r_bind.status, 200)
        bdata = await r_bind.json()
        self.assertTrue(bdata["ok"])
        self.assertFalse(bdata["replaced"])
        self.assertEqual(bdata["account"], "acct2")

        r_rebind = await self.client.post(
            "/api/bridges/chatgpt/bind",
            headers=hdr,
            json={"channel": "gpt-3", "account": "acct10"},
        )
        self.assertEqual(r_rebind.status, 200)
        rbdata = await r_rebind.json()
        self.assertTrue(rbdata["replaced"])
        self.assertEqual(rbdata["account"], "acct10")

        r_bad_acct = await self.client.post(
            "/api/bridges/chatgpt/bind",
            headers=hdr,
            json={"channel": "gpt-9", "account": "acct999"},
        )
        self.assertEqual(r_bad_acct.status, 400)

        r_bad_ch = await self.client.post(
            "/api/bridges/chatgpt/bind",
            headers=hdr,
            json={"channel": "bad channel/!", "account": "acct1"},
        )
        self.assertEqual(r_bad_ch.status, 400)

        # 3. /api/bridges returns sorted bindings & account options with status/email
        r_br = await self.client.get("/api/bridges", headers=hdr)
        self.assertEqual(r_br.status, 200)
        br = await r_br.json()
        self.assertEqual(
            list(br["chatgpt_mcp"]["bindings"].keys()),
            ["gpt-1", "gpt-2", "gpt-3", "gpt-10", "cursor-gpt-2", "wb-gpt-1", "aliyun-ecs-audit"],
        )
        self.assertEqual([a["name"] for a in br["chatgpt_mcp"]["accounts"]], ["acct1", "acct2", "acct10"])
        self.assertEqual(br["chatgpt_mcp"]["accounts"][1]["email"], "two@example.com")

    async def test_mcp_channel_client_grouping_email_and_room_enrichment(self):
        import sqlite3
        hdr = {"Authorization": "Bearer test-ui-pass-123456"}
        cg_dir = self.root / "bots/chatgpt-web"
        (cg_dir / "state").mkdir(parents=True, exist_ok=True)
        (self.root / "state").mkdir(parents=True, exist_ok=True)
        (self.root / "mcp-bridge/state").mkdir(parents=True, exist_ok=True)

        (cg_dir / "config.json").write_text(json.dumps({
            "accounts": [
                {"name": "acct1", "email": "alpha@gmail.com", "enabled": True},
                {"name": "acct2", "email": "beta@gmail.com", "enabled": True},
            ]
        }), encoding="utf-8")
        (cg_dir / "state/accounts-status.json").write_text(json.dumps({
            "accounts": {"acct1": {"status": "ok"}, "acct2": {"status": "ok"}}
        }), encoding="utf-8")

        con = sqlite3.connect(str(self.root / "state/web_group_bus.sqlite"))
        con.execute("CREATE TABLE rooms (room_id TEXT PRIMARY KEY, title TEXT)")
        con.execute("INSERT INTO rooms (room_id, title) VALUES (?, ?)", ("grp_ef1a341e", "产品评审讨论组"))
        con.commit()
        con.close()

        (self.root / "mcp-bridge/state/channel_bindings.json").write_text(json.dumps({
            "aliyun-ecs-audit": {"account": "acct1", "updated_at": 100},
            "chatgpt-4": {"account": "acct2", "updated_at": 110},
            "webui-probe-acct1-abcdef": {"account": "acct1", "updated_at": 120},
            "webui-grp_ef1a341e-mcp-acct2": {"account": "acct2", "updated_at": 130},
            "webui-mcp-acct1": {"account": "acct1", "updated_at": 140},
            "vscode-mcp-1": {"account": "acct2", "updated_at": 150},
            "wb-mcp-1": {"account": "acct1", "updated_at": 160},
            "codex-mcp-1": {"account": "acct2", "updated_at": 170},
            "cursor-mcp-2": {"account": "acct1", "updated_at": 180},
            "agy-mcp-1": {"account": "acct2", "updated_at": 190},
        }), encoding="utf-8")

        r_pool = await self.client.get("/api/pools/chatgpt-web", headers=hdr)
        self.assertEqual(r_pool.status, 200)
        pdata = await r_pool.json()
        cbs = pdata["extra"]["channel_bindings"]
        self.assertEqual(
            list(cbs.keys()),
            [
                "agy-mcp-1",
                "cursor-mcp-2",
                "codex-mcp-1",
                "wb-mcp-1",
                "vscode-mcp-1",
                "webui-mcp-acct1",
                "webui-grp_ef1a341e-mcp-acct2",
                "webui-probe-acct1-abcdef",
                "aliyun-ecs-audit",
                "chatgpt-4",
            ],
        )
        self.assertEqual(cbs["agy-mcp-1"]["client_id"], "agy")
        self.assertFalse(cbs["agy-mcp-1"]["is_legacy"])
        self.assertEqual(cbs["agy-mcp-1"]["account_email"], "beta@gmail.com")
        self.assertEqual(cbs["cursor-mcp-2"]["client_label"], "Cursor")
        self.assertEqual(cbs["codex-mcp-1"]["client_label"], "Codex")
        self.assertEqual(cbs["wb-mcp-1"]["client_label"], "WorkBuddy AI")
        self.assertEqual(cbs["vscode-mcp-1"]["client_label"], "VS Code")
        self.assertEqual(cbs["webui-mcp-acct1"]["client_id"], "webui_solo")
        self.assertEqual(cbs["webui-grp_ef1a341e-mcp-acct2"]["client_id"], "webui_group")
        self.assertEqual(cbs["webui-grp_ef1a341e-mcp-acct2"]["room_id"], "grp_ef1a341e")
        self.assertEqual(cbs["webui-grp_ef1a341e-mcp-acct2"]["room_title"], "产品评审讨论组")
        self.assertEqual(cbs["chatgpt-4"]["client_id"], "custom")
        self.assertTrue(cbs["chatgpt-4"]["is_legacy"])

        acct2_row = next(a for a in pdata["accounts"] if a["name"] == "acct2")
        grp_det = next(d for d in acct2_row["bound_channel_details"] if d["channel"] == "webui-grp_ef1a341e-mcp-acct2")
        self.assertEqual(grp_det["room_title"], "产品评审讨论组")

        r_br = await self.client.get("/api/bridges", headers=hdr)
        self.assertEqual(r_br.status, 200)
        br = await r_br.json()
        self.assertEqual(br["chatgpt_mcp"]["bindings"]["codex-mcp-1"]["account_email"], "beta@gmail.com")
        self.assertEqual(br["chatgpt_mcp"]["bindings"]["webui-grp_ef1a341e-mcp-acct2"]["room_title"], "产品评审讨论组")

    async def test_p1_relogin_async_lock_logs_redaction_and_guards(self):
        import asyncio
        from unittest import mock
        import pools_helper as pools

        pools.reset_relogin_jobs()
        hdr = {"Authorization": "Bearer test-ui-pass-123456"}
        cg_dir = self.root / "bots/chatgpt-web"
        (cg_dir / "state").mkdir(parents=True, exist_ok=True)
        (cg_dir / "config.json").write_text(json.dumps({
            "accounts": [
                {"name": "acct2", "email": "two@example.com", "enabled": True},
            ]
        }), encoding="utf-8")
        (cg_dir / "login_google.py").write_text("# mock\n", encoding="utf-8")

        gate = asyncio.Event()

        class FakeStdout:
            def __init__(self, lines, wait_gate=None):
                self._lines = list(lines)
                self._gate = wait_gate

            async def readline(self):
                if self._gate is not None:
                    await self._gate.wait()
                    self._gate = None
                if not self._lines:
                    return b""
                return self._lines.pop(0).encode("utf-8")

        class FakeProc:
            def __init__(self, lines, rc=0, wait_gate=None):
                self.stdout = FakeStdout(lines, wait_gate=wait_gate)
                self._rc = rc

            async def wait(self):
                return self._rc

        # 1. Start relogin + concurrent 409 lock + log secret redaction
        async def fake_spawn_ok(cmd, cwd, env):
            return FakeProc(
                [
                    "step 1: password=mySuperSecretPass999\n",
                    "step 2: Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.abcdef123456\n",
                    ("step 3: token=" + "xoxb-" + "1234567890-secretval ok\n"),
                ],
                rc=0,
                wait_gate=gate,
            )

        with mock.patch.object(pools, "_spawn_relogin_process", side_effect=fake_spawn_ok):
            r1 = await self.client.post(
                "/api/pools/chatgpt-web/account/acct2/relogin",
                headers=hdr,
                json={"mode": "auto"},
            )
            self.assertEqual(r1.status, 200)
            j1 = (await r1.json())["job"]
            self.assertEqual(j1["status"], "running")
            job_id = j1["job_id"]

            # Concurrent second relogin on same (pool, acct) must return 409
            r_dup = await self.client.post(
                "/api/pools/chatgpt-web/account/acct2/relogin",
                headers=hdr,
                json={"mode": "auto"},
            )
            self.assertEqual(r_dup.status, 409)
            dup_body = await r_dup.json()
            self.assertEqual(dup_body["active_job_id"], job_id)

            # Release process & poll until completion
            gate.set()
            final_job = None
            for _ in range(30):
                r_poll = await self.client.get(f"/api/pools/chatgpt-web/relogin/{job_id}", headers=hdr)
                self.assertEqual(r_poll.status, 200)
                final_job = (await r_poll.json())["job"]
                if final_job["status"] != "running":
                    break
                await asyncio.sleep(0.02)

            self.assertIsNotNone(final_job)
            self.assertEqual(final_job["status"], "succeeded")
            self.assertEqual(final_job["exit_code"], 0)
            joined = "\n".join(final_job["log_lines"])
            self.assertNotIn("mySuperSecretPass999", joined)
            self.assertNotIn("eyJhbGciOiJIUzI1NiJ9", joined)
            self.assertNotIn(("xoxb-" + "1234567890-secretval"), joined)
            self.assertIn("***REDACTED***", joined)

            # List recent jobs for pool
            r_list = await self.client.get("/api/pools/chatgpt-web/relogin", headers=hdr)
            self.assertEqual(r_list.status, 200)
            self.assertTrue(any(j["job_id"] == job_id for j in (await r_list.json())["jobs"]))

        # 2. Captcha/manual signal -> needs_manual status + hint
        async def fake_spawn_manual(cmd, cwd, env):
            return FakeProc(["Cloudflare captcha verification required\n"], rc=1)

        with mock.patch.object(pools, "_spawn_relogin_process", side_effect=fake_spawn_manual):
            r2 = await self.client.post(
                "/api/pools/chatgpt-web/account/acct2/relogin",
                headers=hdr,
                json={"mode": "auto"},
            )
            self.assertEqual(r2.status, 200)
            jid2 = (await r2.json())["job"]["job_id"]
            job2 = None
            for _ in range(30):
                rp = await self.client.get(f"/api/pools/chatgpt-web/relogin/{jid2}", headers=hdr)
                job2 = (await rp.json())["job"]
                if job2["status"] != "running":
                    break
                await asyncio.sleep(0.02)
            self.assertEqual(job2["status"], "needs_manual")
            self.assertTrue(bool(job2["needs_manual_hint"]))

        # 2b. [HANDOFF_REQUIRED] flips handoff_required=True while running, and /cancel terminates cleanly
        class _HandoffStdout:
            def __init__(self):
                self._gate = asyncio.Event()
                self._sent = False
                self._killed = False
            async def readline(self):
                if not self._sent:
                    self._sent = True
                    return b"[acct2] [HANDOFF_REQUIRED] target=recovery display=:98 reason=about-you\n"
                await self._gate.wait()
                return b""
        class _HandoffProc:
            def __init__(self):
                self.stdout = _HandoffStdout()
                self.returncode = None
            def terminate(self):
                self.returncode = -15
                self.stdout._gate.set()
            async def wait(self):
                await self.stdout._gate.wait()
                return self.returncode if self.returncode is not None else 0

        async def fake_spawn_handoff(cmd, cwd, env):
            return _HandoffProc()

        with mock.patch.object(pools, "_spawn_relogin_process", side_effect=fake_spawn_handoff):
            r_ho = await self.client.post("/api/pools/chatgpt-web/account/acct2/relogin", headers=hdr, json={"mode": "auto"})
            self.assertEqual(r_ho.status, 200)
            jid_ho = (await r_ho.json())["job"]["job_id"]
            ho_job = None
            for _ in range(30):
                rp = await self.client.get(f"/api/pools/chatgpt-web/relogin/{jid_ho}", headers=hdr)
                ho_job = (await rp.json())["job"]
                if ho_job.get("handoff_required"):
                    break
                await asyncio.sleep(0.02)
            self.assertTrue(ho_job["handoff_required"])
            self.assertEqual(ho_job["status"], "running")
            self.assertEqual(ho_job["handoff_target"], "recovery")
            self.assertIn("about-you", ho_job["handoff_reason"])
            rcan = await self.client.post(f"/api/pools/chatgpt-web/relogin/{jid_ho}/cancel", headers=hdr, json={})
            self.assertEqual(rcan.status, 200)
            for _ in range(30):
                rp = await self.client.get(f"/api/pools/chatgpt-web/relogin/{jid_ho}", headers=hdr)
                ho_end = (await rp.json())["job"]
                if ho_end["status"] != "running":
                    break
                await asyncio.sleep(0.02)
            self.assertFalse(ho_end["handoff_required"])

        # 3. Validation guards: unknown pool, missing cursor account, missing web account, bad mode
        r_unk = await self.client.post("/api/pools/unknown-pool/account/acct1/relogin", headers=hdr, json={"mode": "auto"})
        self.assertEqual(r_unk.status, 400)
        r_cur = await self.client.post("/api/pools/cursor/account/acct1/relogin", headers=hdr, json={"mode": "auto"})
        self.assertEqual(r_cur.status, 400)
        r_miss = await self.client.post("/api/pools/chatgpt-web/account/acct999/relogin", headers=hdr, json={"mode": "auto"})
        self.assertEqual(r_miss.status, 400)
        r_mode = await self.client.post("/api/pools/chatgpt-web/account/acct2/relogin", headers=hdr, json={"mode": "weird"})
        self.assertEqual(r_mode.status, 400)

        # 4. Antigravity relogin uses relogin-safe.sh and NEVER invokes check/health
        agy_cmd, _, _ = pools.resolve_relogin_command(self.root, "antigravity", "acct1", mode="auto")
        self.assertIn("relogin-safe.sh", " ".join(agy_cmd))
        self.assertNotIn("check", agy_cmd)
        self.assertNotIn("health", agy_cmd)

    @unittest_run_loop
    async def test_workbuddy_truthful_classification_and_gateway_sync(self):
        from unittest import mock

        hdr = {"Authorization": "Bearer test-ui-pass-123456"}
        wb_dir = self.root / "bots/workbuddy"
        (wb_dir / "state").mkdir(parents=True, exist_ok=True)
        (wb_dir / "homes/cb-ok/auth").mkdir(parents=True, exist_ok=True)
        (wb_dir / "homes/cb-ok/auth/workbuddy-desktop-ai.info").write_text("{}", encoding="utf-8")
        (wb_dir / "homes/cb-empty").mkdir(parents=True, exist_ok=True)  # no workbuddy-desktop-ai.info

        (wb_dir / "config.json").write_text(json.dumps({
            "pool": "codebuddy",
            "strategy": "sticky",
            "active": "cb-ok",
            "accounts": [
                {"name": "cb-ok", "enabled": True, "email": "ok@gmail.com"},
                {"name": "cb-banned", "enabled": True, "email": "banned@gmail.com"},
                {"name": "cb-pending", "enabled": True, "email": "pending@gmail.com"},
                {"name": "cb-captcha", "enabled": True, "email": "captcha@gmail.com"},
                {"name": "cb-blocked", "enabled": True, "email": "blocked@gmail.com"},
                {"name": "cb-empty", "enabled": True, "email": "empty@gmail.com"},
                {"name": "cb-stale403", "enabled": True, "email": "stale403@gmail.com"},
            ],
        }), encoding="utf-8")
        (wb_dir / "state/accounts-status.json").write_text(json.dumps({
            "accounts": {
                "cb-ok": {"state": "auth_403_illegal", "detail": "403 probed 2026-11-26"},
                "cb-banned": {"state": "ok", "until": 0},
                "cb-pending": {"state": "pending_desktop_token", "detail": "Agent CDP/chrome flaky; no desktop token"},
                "cb-captcha": {"state": "awaiting_recaptcha", "detail": "Agent Google SSO hit reCAPTCHA"},
                "cb-blocked": {"state": "blocked", "detail": "no password in creds; SMS required"},
                "cb-empty": {},
                "cb-stale403": {"state": "auth_403_illegal", "detail": "403 code=11140 probed 2026-11-26"},
            }
        }), encoding="utf-8")

        fake_gw = {
            "online": True,
            "default_model": "deepseek-v4.1-flash",
            "fallback_model": "hy4flash-free",
            "accounts": [
                {
                    "slug": "ok",
                    "uid": "uid-ok",
                    "email": "ok***@gmail.com",
                    "source": "vault:ok",
                    "available": True,
                    "cooldown_remaining_sec": 0,
                    "model_cooldowns_sec": {"deepseek-v4.1-flash": 95},
                    "last_status": "ok_200",
                    "last_error": "",
                    "success_count": 42,
                    "error_count": 3,
                },
                {
                    "slug": "banned",
                    "uid": "uid-ban",
                    "email": "ban***@gmail.com",
                    "source": "vault:banned",
                    "available": False,
                    "cooldown_remaining_sec": 3600,
                    "model_cooldowns_sec": {},
                    "last_status": "restricted_403",
                    "last_error": "HTTP 403: code=11140 request illegal",
                    "success_count": 0,
                    "error_count": 2,
                },
                {
                    "slug": "extra-gw",
                    "uid": "uid-extra",
                    "email": "ext***@gmail.com",
                    "source": "cockpit:extra",
                    "available": True,
                    "cooldown_remaining_sec": 0,
                    "model_cooldowns_sec": {},
                    "last_status": "ok_200",
                    "last_error": "",
                    "success_count": 5,
                    "error_count": 0,
                },
                {
                    "slug": "stale403",
                    "uid": "uid-stale403",
                    "email": "st***@gmail.com",
                    "source": "vault:stale403",
                    "available": True,
                    "cooldown_remaining_sec": 0,
                    "model_cooldowns_sec": {},
                    "last_status": "ready",
                    "last_error": "",
                    "success_count": 0,
                    "error_count": 0,
                },
            ],
        }

        with mock.patch("pools_helper._wb_gateway_status", return_value=fake_gw):
            r_wb = await self.client.get("/api/pools/workbuddy", headers=hdr)
            self.assertEqual(r_wb.status, 200)
            wb_data = await r_wb.json()

        by_name = {a["name"]: a for a in wb_data["accounts"]}
        self.assertEqual(wb_data["summary"]["total"], 8)
        self.assertEqual(wb_data["summary"]["ok"], 2)  # cb-ok & cb-extra-gw ONLY
        self.assertEqual(wb_data["summary"]["invalid"], 6)  # banned + pending + captcha + blocked + empty + stale403

        # Live :8046 overrides stale Nov-26 auth_403_illegal for cb-ok and stale ok for cb-banned
        self.assertEqual(by_name["cb-ok"]["group"], "valid")
        self.assertEqual(by_name["cb-ok"]["gateway_stats"]["success_count"], 42)
        self.assertEqual(by_name["cb-ok"]["model_cooldowns"]["deepseek-v4.1-flash"]["cooldown_sec"], 95)
        self.assertNotIn("2026-11-26", by_name["cb-ok"]["detail"])

        self.assertEqual(by_name["cb-banned"]["group"], "invalid")
        self.assertEqual(by_name["cb-banned"]["status"], "restricted_403")
        self.assertIn("11140", by_name["cb-banned"]["detail"])

        # Untouched :8046 ready (success=0) must NOT whitewash historical auth_403_illegal
        self.assertEqual(by_name["cb-stale403"]["group"], "invalid")
        self.assertEqual(by_name["cb-stale403"]["status"], "auth_403_illegal")
        self.assertIn("[待探测]", by_name["cb-stale403"]["detail"])

        # Never logged in slots must NEVER show as ok/valid
        for bad_slot, expected_status in (
            ("cb-pending", "pending_desktop_token"),
            ("cb-captcha", "awaiting_recaptcha"),
            ("cb-blocked", "blocked"),
            ("cb-empty", "missing_token"),
        ):
            self.assertEqual(by_name[bad_slot]["group"], "invalid")
            self.assertEqual(by_name[bad_slot]["status"], expected_status)
            self.assertFalse(by_name[bad_slot]["has_token"])

        self.assertIn("cb-extra-gw", by_name)
        self.assertEqual(by_name["cb-extra-gw"]["group"], "valid")

    @unittest_run_loop
    async def test_p1b_workbuddy_expired_cli_cooldown_cleared_by_live_gateway(self):
        hdr = {"Authorization": "Bearer test-ui-pass-123456"}
        wb_dir = self.root / "bots/workbuddy"
        (wb_dir / "state").mkdir(parents=True, exist_ok=True)
        (wb_dir / "config.json").write_text(json.dumps({
            "active": "cb-bawf",
            "accounts": [{"name": "cb-bawf", "enabled": True, "email": "bawf@gmail.com"}],
        }), encoding="utf-8")
        (wb_dir / "state/accounts-status.json").write_text(json.dumps({
            "accounts": {
                "cb-bawf": {
                    "state": "cooldown",
                    "detail": "error: unknown option '--resume-create-missing'\n",
                    "until": int(time.time()) - 120,
                    "cooldown_until": int(time.time()) - 120,
                },
            }
        }), encoding="utf-8")
        fake_gw = {
            "online": True,
            "port": 8046,
            "default_model": "deepseek-v4.1-flash",
            "fallback_model": "hy4flash-free",
            "accounts": [{
                "slug": "bawf",
                "uid": "uid-bawf",
                "email": "baw***@gmail.com",
                "source": "vault:bawf",
                "available": True,
                "cooldown_remaining_sec": 0,
                "model_cooldowns_sec": {},
                "last_status": "ok_200",
                "last_error": "",
                "success_count": 326,
                "error_count": 0,
            }],
        }
        with mock.patch("pools_helper._wb_gateway_status", return_value=fake_gw):
            r_wb = await self.client.get("/api/pools/workbuddy", headers=hdr)
            self.assertEqual(r_wb.status, 200)
            wb_data = await r_wb.json()
        row = wb_data["accounts"][0]
        self.assertEqual(row["status"], "ok")
        self.assertNotIn("unknown option", row["detail"])
        self.assertIn("网关 :8046 实时可用", row["detail"])
        self.assertIsNone(row["quota"]["until"])

    @unittest_run_loop
    async def test_p2_credentials_redaction_totp_and_reveal_audit(self):
        import pools_helper as pools

        hdr = {"Authorization": "Bearer test-ui-pass-123456"}
        # Pure Python RFC 6238 official test vector check: Base32("12345678901234567890") at t=59 -> 287082 (6-digit mod of 94287082)
        totp_vec = pools.compute_totp("GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ", now=59.0)
        self.assertTrue(totp_vec["available"])
        self.assertEqual(totp_vec["code"], "287082")
        self.assertEqual(totp_vec["remaining_sec"], 1)

        secret_seed = "JBSWY3DPEHPK3PXP"
        secret_pw = "MyUnitTestPass!#99"
        # Populate workspace matrix with dotted Gmail address
        (self.root / "workspace/NOTION_ACCOUNTS_MATRIX.json").write_text(json.dumps({
            "acct1": {
                "email": "demo.acct02@gmail.com",
                "raw_email": "demo.acct02@gmail.com",
                "password": secret_pw,
                "2fa_key": secret_seed,
                "recovery_email": "rec@example.com",
            }
        }), encoding="utf-8")
        (self.root / "bots/gemini-web/config.json").write_text(json.dumps({
            "accounts": [
                {"name": "acct1", "email": "demoacct02@gmail.com", "enabled": True},
                {"name": "acct_nocred", "email": "none@gmail.com", "enabled": True},
            ]
        }), encoding="utf-8")

        # 1. List endpoint exposes boolean capabilities only, never plaintext password or TOTP secret
        r_pool = await self.client.get("/api/pools/gemini-web", headers=hdr)
        self.assertEqual(r_pool.status, 200)
        pool_raw = await r_pool.text()
        self.assertNotIn(secret_pw, pool_raw)
        self.assertNotIn(secret_seed, pool_raw)
        pdata = json.loads(pool_raw)
        a1 = next(x for x in pdata["accounts"] if x["name"] == "acct1")
        self.assertTrue(a1["has_password"])
        self.assertTrue(a1["has_totp"])
        self.assertEqual(a1["username"], "demo.acct02@gmail.com")

        # 2. Cross-pool collision guard: antigravity/acct1 has a different email (a1@gmail.com), must NOT inherit gemini-web/acct1 creds
        r_agy_c = await self.client.get("/api/pools/antigravity/account/acct1/credentials", headers=hdr)
        self.assertEqual(r_agy_c.status, 200)
        agy_c = await r_agy_c.json()
        self.assertFalse(agy_c["has_password"])
        self.assertFalse(agy_c["has_totp"])

        # 3. GET credentials returns backend TOTP code & masked password without leaking password or secret seed
        r_cred = await self.client.get("/api/pools/gemini-web/account/acct1/credentials", headers=hdr)
        self.assertEqual(r_cred.status, 200)
        cred_raw = await r_cred.text()
        self.assertNotIn(secret_pw, cred_raw)
        self.assertNotIn(secret_seed, cred_raw)
        cred = json.loads(cred_raw)
        self.assertTrue(cred["has_password"])
        self.assertTrue(cred["has_totp"])
        self.assertRegex(cred["totp"]["code"], r"^\d{6}$")
        self.assertGreaterEqual(cred["totp"]["remaining_sec"], 1)
        self.assertLessEqual(cred["totp"]["remaining_sec"], 30)
        self.assertEqual(cred["recovery_email"], "rec@example.com")

        # 4. POST reveal returns password explicitly and records audit without leaking password
        r_rev = await self.client.post("/api/pools/gemini-web/account/acct1/credentials/reveal", headers=hdr, json={})
        self.assertEqual(r_rev.status, 200)
        rev = await r_rev.json()
        self.assertEqual(rev["password"], secret_pw)
        self.assertNotIn(secret_seed, json.dumps(rev))
        audit_txt = (self.root / "state/ui_credentials_audit.jsonl").read_text(encoding="utf-8")
        self.assertIn("reveal_password", audit_txt)
        self.assertNotIn(secret_pw, audit_txt)
        self.assertNotIn(secret_seed, audit_txt)

        # 5. Missing creds hint + empty reveal 404
        r_none = await self.client.get("/api/pools/gemini-web/account/acct_nocred/credentials", headers=hdr)
        self.assertEqual(r_none.status, 200)
        self.assertTrue(bool((await r_none.json())["hint"]))
        r_none_rev = await self.client.post("/api/pools/gemini-web/account/acct_nocred/credentials/reveal", headers=hdr, json={})
        self.assertEqual(r_none_rev.status, 404)

    @unittest_run_loop
    async def test_workbuddy_import_session_and_desktop_exclusive_lock(self):
        hdr = {"Authorization": "Bearer test-ui-pass-123456"}
        future_exp = int((time.time() + 86400 * 30) * 1000)
        info_payload = {
            "account": {"uid": "uid-wb-ext-9", "nickname": "extwb9@gmail.com"},
            "auth": {"accessToken": "eyJ-secret-demo-token", "expiresAt": future_exp},
        }
        r_imp = await self.client.post(
            "/api/pools/workbuddy/import-session",
            headers=hdr,
            json={"email": "extwb9@gmail.com", "info_json": json.dumps(info_payload)},
        )
        self.assertEqual(r_imp.status, 200)
        imp = await r_imp.json()
        self.assertTrue(imp["ok"])
        acct_name = imp["account"]

        # Checkout for desktop app with direct_apply=True returns full auto-apply bundle and locks shared pool
        r_chk = await self.client.post(
            f"/api/pools/workbuddy/account/{acct_name}/desktop-checkout",
            headers=hdr,
            json={"desktop_host": "ThinkBook-Office", "direct_apply": True},
        )
        self.assertEqual(r_chk.status, 200)
        chk = await r_chk.json()
        self.assertTrue(chk["desktop_exclusive"])
        self.assertFalse(chk["enabled"])
        self.assertEqual(chk["app"], "workbuddy")
        self.assertEqual(chk["email"], "extwb9@gmail.com")
        self.assertEqual(chk["info_json"]["auth"]["accessToken"], "eyJ-secret-demo-token")
        self.assertTrue(chk["device_id"])
        self.assertIn("workbuddy-desktop-ai.info", chk["sh_script"])
        self.assertIn("CodeBuddyExtension", chk["ps_script"])

        # Pool listing shows disabled + paused_desktop_exclusive + desktop_host
        with mock.patch("pools_helper._wb_gateway_status", return_value={"online": False, "accounts": [], "models": [], "models_count": 0}):
            r_list = await self.client.get("/api/pools/workbuddy", headers=hdr)
        self.assertEqual(r_list.status, 200)
        row = next(a for a in (await r_list.json())["accounts"] if a["name"] == acct_name)
        self.assertTrue(row["desktop_exclusive"])
        self.assertEqual(row["desktop_host"], "ThinkBook-Office")
        self.assertEqual(row["status"], "paused_desktop_exclusive")
        self.assertEqual(row["group"], "disabled")
        self.assertFalse(row["enabled"])

        # Raw enable must be blocked (403) while desktop_exclusive is active
        r_en = await self.client.post(
            f"/api/pools/workbuddy/account/{acct_name}/action",
            headers=hdr,
            json={"action": "enable"},
        )
        self.assertEqual(r_en.status, 403)

        # Download bundle tar.gz must succeed and contain scripts without leaking outside
        r_tar = await self.client.get(f"/api/pools/workbuddy/account/{acct_name}/desktop-bundle.tar.gz", headers=hdr)
        self.assertEqual(r_tar.status, 200)
        tar_raw = await r_tar.read()
        self.assertGreater(len(tar_raw), 200)

        # Release returns account back to valid pool
        r_rel = await self.client.post(
            f"/api/pools/workbuddy/account/{acct_name}/desktop-release",
            headers=hdr,
            json={"probe": False},
        )
        self.assertEqual(r_rel.status, 200)
        rel = await r_rel.json()
        self.assertFalse(rel["desktop_exclusive"])
        self.assertTrue(rel["enabled"])

        with mock.patch("pools_helper._wb_gateway_status", return_value={"online": False, "accounts": [], "models": [], "models_count": 0}):
            r_list2 = await self.client.get("/api/pools/workbuddy", headers=hdr)
        row2 = next(a for a in (await r_list2.json())["accounts"] if a["name"] == acct_name)
        self.assertFalse(row2["desktop_exclusive"])
        self.assertTrue(row2["enabled"])
        self.assertEqual(row2["group"], "valid")

    @unittest_run_loop
    async def test_workbuddy_browser_oauth_jump_and_cancel(self):
        hdr = {"Authorization": "Bearer test-ui-pass-123456"}
        wb_dir = self.root / "bots/workbuddy"
        (wb_dir / "state").mkdir(parents=True, exist_ok=True)
        (wb_dir / "config.json").write_text(json.dumps({"accounts": []}), encoding="utf-8")
        (wb_dir / "state/accounts-status.json").write_text(json.dumps({"accounts": {}}), encoding="utf-8")

        def fake_http_json(method, path, *, proxy_port=0, body=None, headers=None, timeout=18.0):
            if path.startswith("/v2/plugin/auth/state"):
                return 200, {
                    "code": 0,
                    "data": {
                        "state": "st-jump-991",
                        "authUrl": "https://www.workbuddy.ai/login?platform=workbuddy-ai&state=st-jump-991",
                    },
                }
            if path.startswith("/v2/plugin/auth/token"):
                return 200, {
                    "code": 0,
                    "data": {
                        "accessToken": "eyJ-oauth-jump-secret",
                        "expiresIn": 3600,
                    },
                }
            if path == "/v2/plugin/account":
                return 200, {"code": 0, "data": {"uid": "uid-oauth-991", "nickname": "oauth991@gmail.com"}}
            if path == "/v2/plugin/accounts":
                return 200, {"code": 0, "data": {"accounts": [{"uid": "uid-oauth-991", "nickname": "oauth991@gmail.com"}]}}
            return 404, {}

        # 1. Start OAuth with blank email -> immediate authUrl & auto-discovery capture
        with mock.patch("pools_helper._wb_oauth_http_json", side_effect=fake_http_json):
            r_start = await self.client.post("/api/pools/workbuddy/oauth/start", headers=hdr, json={})
            self.assertEqual(r_start.status, 200)
            st = await r_start.json()
            self.assertTrue(st["ok"])
            sid = st["session"]["session_id"]
            self.assertEqual(
                st["session"]["auth_url"],
                "https://www.workbuddy.ai/login?platform=workbuddy-ai&state=st-jump-991",
            )
            sess_data = st["session"]
            for _ in range(30):
                await asyncio.sleep(0.05)
                r_poll = await self.client.get(f"/api/pools/workbuddy/oauth/{sid}", headers=hdr)
                self.assertEqual(r_poll.status, 200)
                sess_data = (await r_poll.json())["session"]
                if sess_data["status"] != "waiting":
                    break
            self.assertEqual(sess_data["status"], "succeeded")
            self.assertEqual(sess_data["email"], "oauth991@gmail.com")
            self.assertEqual(sess_data["account"], "cb-oauth991")
            self.assertEqual(sess_data["import_mode"], "added_new")
            self.assertFalse(sess_data["existed_before"])
            self.assertFalse(sess_data["was_valid_before"])
            self.assertFalse(sess_data["target_mismatch"])
            self.assertNotIn("eyJ-oauth-jump-secret", json.dumps(sess_data))

        # Account was written into pool and valid
        with mock.patch("pools_helper._wb_gateway_status", return_value={"online": False, "accounts": [], "models": [], "models_count": 0}):
            r_list = await self.client.get("/api/pools/workbuddy", headers=hdr)
        self.assertEqual(r_list.status, 200)
        names = [a["name"] for a in (await r_list.json())["accounts"]]
        self.assertIn("cb-oauth991", names)

        # Latest session persists across refresh until dismissed
        r_lat = await self.client.get("/api/pools/workbuddy/oauth/latest", headers=hdr)
        self.assertEqual(r_lat.status, 200)
        self.assertEqual(((await r_lat.json()).get("session") or {}).get("session_id"), sid)

        r_dis = await self.client.post(f"/api/pools/workbuddy/oauth/{sid}/dismiss", headers=hdr, json={})
        self.assertEqual(r_dis.status, 200)
        r_lat2 = await self.client.get("/api/pools/workbuddy/oauth/latest", headers=hdr)
        self.assertIsNone((await r_lat2.json()).get("session"))

        # 1b. Clicking Add New when browser cookies already hold valid cb-oauth991 reports refreshed_valid (not added_new)
        with mock.patch("pools_helper._wb_oauth_http_json", side_effect=fake_http_json):
            r_ref = await self.client.post("/api/pools/workbuddy/oauth/start", headers=hdr, json={})
            self.assertEqual(r_ref.status, 200)
            sid_ref = (await r_ref.json())["session"]["session_id"]
            ref_data = {}
            for _ in range(30):
                await asyncio.sleep(0.05)
                ref_data = (await (await self.client.get(f"/api/pools/workbuddy/oauth/{sid_ref}", headers=hdr)).json())["session"]
                if ref_data["status"] != "waiting":
                    break
            self.assertEqual(ref_data["status"], "succeeded")
            self.assertEqual(ref_data["account"], "cb-oauth991")
            self.assertEqual(ref_data["import_mode"], "refreshed_valid")
            self.assertTrue(ref_data["existed_before"])
            self.assertTrue(ref_data["was_valid_before"])
            self.assertFalse(ref_data["target_mismatch"])
            await self.client.post(f"/api/pools/workbuddy/oauth/{sid_ref}/dismiss", headers=hdr, json={})

        # 1c. Targeted relogin capturing a different account sets target_mismatch=True
        with mock.patch("pools_helper._wb_oauth_http_json", side_effect=fake_http_json):
            r_mis = await self.client.post(
                "/api/pools/workbuddy/oauth/start",
                headers=hdr,
                json={"account": "cb-targetother", "email": "targetother@gmail.com"},
            )
            self.assertEqual(r_mis.status, 200)
            sid_mis = (await r_mis.json())["session"]["session_id"]
            mis_data = {}
            for _ in range(30):
                await asyncio.sleep(0.05)
                mis_data = (await (await self.client.get(f"/api/pools/workbuddy/oauth/{sid_mis}", headers=hdr)).json())["session"]
                if mis_data["status"] != "waiting":
                    break
            self.assertEqual(mis_data["status"], "succeeded")
            self.assertEqual(mis_data["account"], "cb-oauth991")
            self.assertTrue(mis_data["target_mismatch"])
            await self.client.post(f"/api/pools/workbuddy/oauth/{sid_mis}/dismiss", headers=hdr, json={})

        # Re-adding existing workbuddy email must reuse canonical slot instead of creating acct1
        r_readd = await self.client.post(
            "/api/pools/workbuddy/accounts",
            headers=hdr,
            json={"email": "oauth991@gmail.com"},
        )
        self.assertEqual(r_readd.status, 200)
        readd = await r_readd.json()
        self.assertTrue(readd.get("reused"))
        self.assertEqual(readd.get("account"), "cb-oauth991")

        # 2. Honest probe_failed status when captured OAuth account hits 403/11140 upstream
        with mock.patch("pools_helper._wb_oauth_http_json", side_effect=fake_http_json), \
             mock.patch("pools_helper.import_workbuddy_session", return_value={
                 "ok": True,
                 "healthy": False,
                 "probe_state": "restricted_403",
                 "probe_detail": "403 code=11140 restricted",
                 "account": "cb-oauth991",
                 "email": "oauth991@gmail.com",
                 "proxy_port": 17909,
                 "proxy_node": "JP",
                 "output": "probe=restricted_403",
             }):
            r_pf = await self.client.post("/api/pools/workbuddy/oauth/start", headers=hdr, json={})
            self.assertEqual(r_pf.status, 200)
            sid_pf = (await r_pf.json())["session"]["session_id"]
            pf_data = {}
            for _ in range(30):
                await asyncio.sleep(0.05)
                pf_data = (await (await self.client.get(f"/api/pools/workbuddy/oauth/{sid_pf}", headers=hdr)).json())["session"]
                if pf_data["status"] != "waiting":
                    break
            self.assertEqual(pf_data["status"], "probe_failed")
            self.assertEqual(pf_data["probe_state"], "restricted_403")
            self.assertIn("11140", pf_data["error"])

        # 3. Explicit cancel flow while waiting for login
        def fake_pending(method, path, *, proxy_port=0, body=None, headers=None, timeout=18.0):
            if path.startswith("/v2/plugin/auth/state"):
                return 200, {"code": 0, "data": {"state": "st-cancel-2", "authUrl": "https://www.workbuddy.ai/login?state=st-cancel-2"}}
            return 200, {"code": 0, "data": {}}

        with mock.patch("pools_helper._wb_oauth_http_json", side_effect=fake_pending):
            r_s2 = await self.client.post("/api/pools/workbuddy/oauth/start", headers=hdr, json={"email": "wait@gmail.com"})
            self.assertEqual(r_s2.status, 200)
            sid2 = (await r_s2.json())["session"]["session_id"]
            r_can = await self.client.post(f"/api/pools/workbuddy/oauth/{sid2}/cancel", headers=hdr, json={})
            self.assertEqual(r_can.status, 200)
            self.assertEqual((await r_can.json())["session"]["status"], "cancelled")

    async def test_trust_local_and_no_auth_modes(self):
        # Test _is_trusted_peer boundaries directly (no X-Forwarded-For spoofing allowed)
        self.assertTrue(ui_server._is_trusted_peer("127.0.0.1"))
        self.assertTrue(ui_server._is_trusted_peer("::1"))
        self.assertTrue(ui_server._is_trusted_peer("192.168.1.20"))
        self.assertTrue(ui_server._is_trusted_peer("100.64.0.14"))
        self.assertTrue(ui_server._is_trusted_peer("::ffff:100.64.0.10"))
        self.assertFalse(ui_server._is_trusted_peer("8.8.8.8"))
        self.assertFalse(ui_server._is_trusted_peer(""))

        # With trust_local=True, loopback client bypasses login without token
        app_tl = ui_server.AiGroupChatUiApp(self.root, static_dir=self.dist, override_token="test-ui-pass-123456", trust_local=True)
        # Simulated trusted vs untrusted requests
        class _FakeReq:
            def __init__(self, remote, headers=None):
                self.remote = remote
                self.headers = headers or {}
                self.cookies = {}

        self.assertFalse(app_tl._auth_required_for_request(_FakeReq("127.0.0.1")))
        self.assertFalse(app_tl._auth_required_for_request(_FakeReq("100.64.0.14")))
        self.assertTrue(app_tl._auth_required_for_request(_FakeReq("8.8.8.8", {"X-Forwarded-For": "127.0.0.1"})))

        # With require_auth=False, even external IP has auth_required=False
        app_open = ui_server.AiGroupChatUiApp(self.root, static_dir=self.dist, override_token="test-ui-pass-123456", require_auth=False)
        self.assertFalse(app_open._auth_required_for_request(_FakeReq("8.8.8.8")))
        self.assertTrue(app_open._is_authenticated(_FakeReq("8.8.8.8")))

        # Live TestServer HTTP check on trust_local=True
        from aiohttp.test_utils import TestClient, TestServer
        srv = TestServer(app_tl.build_app())
        await srv.start_server()
        try:
            cli = TestClient(srv)
            await cli.start_server()
            try:
                r_sess = await cli.get("/api/auth/session")
                self.assertEqual(r_sess.status, 200)
                sdata = await r_sess.json()
                self.assertTrue(sdata["authenticated"])
                self.assertFalse(sdata["auth_required"])

                r_pools = await cli.get("/api/pools")
                self.assertEqual(r_pools.status, 200)
            finally:
                await cli.close()
        finally:
            await srv.close()

    async def test_workbuddy_credits_parse_refresh_and_checkin(self):
        import pools_helper as ph

        # 1. Exact decimal parser test against live WorkBuddy get-user-resource structure
        res_sample = {
            "code": 0,
            "data": {
                "Response": {
                    "ProTrialStatus": 0,
                    "Data": {
                        "TotalCount": 8,
                        "TotalDosage": 309,
                        "Accounts": [
                            {
                                "PackageCode": "TCACA_code_035_ArVxJcGDsm",
                                "PackageName": "Free Plan Subscription",
                                "Status": 0,
                                "CapacitySizePrecise": "100",
                                "CapacityRemainPrecise": "100",
                                "CapacityUsedPrecise": "0",
                                "CycleCapacitySizePrecise": "100",
                                "CycleCapacityRemainPrecise": "100",
                                "CycleCapacityUsedPrecise": "0",
                                "CycleStartTime": "2026-12-01 00:00:00",
                                "CycleEndTime": "2026-12-31 23:59:59",
                                "AccountAttributes": [],
                            },
                            {
                                "PackageCode": "TCACA_code_007_nzdH5h4Nl0",
                                "PackageName": "Bonus Pack",
                                "Status": 0,
                                "CapacitySizePrecise": "30",
                                "CapacityRemainPrecise": "29.89",
                                "CapacityUsedPrecise": "0.11",
                                "CycleCapacitySizePrecise": "30",
                                "CycleCapacityRemainPrecise": "29.89",
                                "CycleCapacityUsedPrecise": "0.11",
                                "CycleStartTime": "2026-11-25 05:32:37",
                                "CycleEndTime": "2026-12-25 05:32:36",
                                "AccountAttributes": [{"Key": "grantSource", "Value": "daily_active_reward"}],
                            },
                            {
                                "PackageCode": "TCACA_code_007_nzdH5h4Nl0",
                                "PackageName": "Bonus Pack",
                                "Status": 0,
                                "CapacitySizePrecise": "30",
                                "CapacityRemainPrecise": "30",
                                "CapacityUsedPrecise": "0",
                                "CycleCapacitySizePrecise": "30",
                                "CycleCapacityRemainPrecise": "30",
                                "CycleCapacityUsedPrecise": "0",
                                "CycleStartTime": "2026-12-08 06:22:54",
                                "CycleEndTime": "2027-01-07 06:22:53",
                                "AccountAttributes": [{"Key": "grantSource", "Value": "daily_active_reward"}],
                            },
                            {
                                # Inactive/expired status != 0 must be ignored
                                "PackageCode": "TCACA_code_006_DbXS0lrypC",
                                "PackageName": "Bonus Pack",
                                "Status": 2,
                                "CapacitySizePrecise": "250",
                                "CapacityRemainPrecise": "250",
                                "CapacityUsedPrecise": "0",
                            },
                        ],
                    },
                }
            },
        }
        parsed = ph._wb_parse_user_resources(
            res_sample,
            payment_doc={"code": 0, "data": {"paymentType": "free"}},
            checkin_doc={"code": 0, "data": {"active": False, "today_checked_in": False, "daily_credit": 100, "streak_days": 0}},
            notify_doc={"code": 0, "data": {"dosageNotifyCode": "NORMAL"}},
        )
        self.assertEqual(parsed["total"], 160.0)
        self.assertEqual(parsed["remaining"], 159.89)
        self.assertEqual(parsed["used"], 0.11)
        self.assertEqual(parsed["tier"], "Free")
        self.assertEqual(parsed["plan_base_total"], 100.0)
        self.assertEqual(parsed["daily_reward_count"], 2)
        self.assertEqual(parsed["daily_reward_remaining"], 59.89)
        self.assertEqual(parsed["last_reward_at"], "2026-12-08 06:22:54")
        self.assertEqual(parsed["next_reset_str"], "2026-12-25 05:32")

        # 2. Setup WorkBuddy pool accounts with vault manifest + isolated tokens/proxies
        hdr = {"Authorization": "Bearer test-ui-pass-123456"}
        vault_dir = self.root / "vault"
        (vault_dir / "accounts").mkdir(parents=True, exist_ok=True)
        (self.root / "bots/workbuddy/homes/cb-wb1/auth").mkdir(parents=True, exist_ok=True)
        (self.root / "bots/workbuddy/homes/cb-wb1/auth/workbuddy-desktop-ai.info").write_text(json.dumps({
            "auth": {"accessToken": "wb-secret-tok-1", "domain": "www.workbuddy.ai"},
            "account": {"uid": "uid-wb1", "nickname": "wb1@gmail.com"},
        }))
        (self.root / "bots/workbuddy/homes/cb-wblock/auth").mkdir(parents=True, exist_ok=True)
        (self.root / "bots/workbuddy/homes/cb-wblock/auth/workbuddy-desktop-ai.info").write_text(json.dumps({
            "auth": {"accessToken": "wb-secret-tok-lock", "domain": "www.workbuddy.ai"},
            "account": {"uid": "uid-wblock", "nickname": "wblock@gmail.com"},
        }))
        (self.root / "bots/workbuddy/config.json").write_text(json.dumps({
            "pool": "codebuddy",
            "strategy": "sticky",
            "accounts": [
                {"name": "cb-wb1", "slug": "wb1", "email": "wb1@gmail.com", "enabled": True, "proxy_port": 17903, "instance_id": "dev-wb1"},
                {"name": "cb-wblock", "slug": "wblock", "email": "wblock@gmail.com", "enabled": True, "desktop_exclusive": True, "proxy_port": 17904, "instance_id": "dev-wblock"},
                {"name": "cb-wbban", "slug": "wbban", "email": "wbban@gmail.com", "enabled": True, "proxy_port": 17905},
            ],
        }))
        (self.root / "bots/workbuddy/state/accounts-status.json").write_text(json.dumps({
            "accounts": {
                "cb-wb1": {"state": "ok", "last_ok": time.time()},
                "cb-wblock": {"state": "disabled", "detail": "desktop locked"},
                "cb-wbban": {"state": "invalid", "detail": "403 restricted"},
            }
        }))
        (vault_dir / "manifest.json").write_text(json.dumps({
            "accounts": {
                "wb1": {"slug": "wb1", "email": "wb1@gmail.com", "wb_slot": "cb-wb1", "proxy_port": 17903, "probe_state": "ok_200"},
                "wblock": {"slug": "wblock", "email": "wblock@gmail.com", "wb_slot": "cb-wblock", "proxy_port": 17904, "desktop_exclusive": True, "probe_state": "ok_200"},
                "wbban": {"slug": "wbban", "email": "wbban@gmail.com", "wb_slot": "cb-wbban", "proxy_port": 17905, "probe_state": "restricted_403"},
            }
        }))

        seen_calls = []
        state_box = {"claimed": False}

        def fake_billing(method, path, *, token, uid, instance_id="", proxy_port=0, body=None, domain="www.workbuddy.ai", timeout=15.0):
            seen_calls.append((path, proxy_port, instance_id, uid))
            assert proxy_port == 17903, f"expected only isolated port 17903, got {proxy_port}"
            if path == "/v2/billing/meter/get-user-resource":
                accts = list(res_sample["data"]["Response"]["Data"]["Accounts"])
                if state_box["claimed"]:
                    accts.append({
                        "PackageCode": "TCACA_code_007_nzdH5h4Nl0",
                        "PackageName": "Bonus Pack",
                        "Status": 0,
                        "CapacitySizePrecise": "100",
                        "CapacityRemainPrecise": "100",
                        "CapacityUsedPrecise": "0",
                        "CycleStartTime": "2026-12-09 08:30:00",
                        "CycleEndTime": "2027-01-09 08:30:00",
                        "AccountAttributes": [{"Key": "grantSource", "Value": "daily_checkin"}],
                    })
                return 200, {"code": 0, "data": {"Response": {"ProTrialStatus": 0, "Data": {"Accounts": accts}}}}
            if path == "/v2/billing/meter/get-payment-type":
                return 200, {"code": 0, "data": {"paymentType": "trial"}}
            if path == "/v2/billing/meter/get-dosage-notify":
                return 200, {"code": 0, "data": {}}
            if path == "/v2/billing/meter/checkin-activity-status":
                return 200, {"code": 0, "data": {"active": True, "today_checked_in": state_box["claimed"], "daily_credit": 100, "streak_days": 1}}
            if path == "/v2/billing/meter/daily-checkin":
                state_box["claimed"] = True
                return 200, {"code": 0, "msg": "ok", "data": {"credit": 100}}
            raise AssertionError(f"Unexpected path: {path}")

        with mock.patch("pools_helper._wb_billing_http_json", side_effect=fake_billing), \
             mock.patch("pools_helper._wb_gateway_status", return_value={"online": False, "accounts": [], "models": [], "models_count": 0}):
            r_ref = await self.client.post("/api/pools/workbuddy/credits/refresh", headers=hdr, json={})
            self.assertEqual(r_ref.status, 200)
            ref_d = await r_ref.json()
            self.assertTrue(ref_d["ok"])
            self.assertEqual(ref_d["refreshed"], 1)
            self.assertEqual(ref_d["skipped"]["desktop_exclusive"], 1)
            self.assertEqual(ref_d["skipped"]["restricted"], 1)
            self.assertEqual(ref_d["total_remaining"], 159.89)

            r_det = await self.client.get("/api/pools/workbuddy", headers=hdr)
            self.assertEqual(r_det.status, 200)
            det = await r_det.json()
            wb1_row = next(a for a in det["accounts"] if a["name"] == "cb-wb1")
            self.assertEqual(wb1_row["plan"], "Trial (体验Pro)")
            self.assertEqual(wb1_row["credits"]["remaining"], 159.89)
            self.assertEqual(wb1_row["quota"]["source"], "workbuddy-billing")
            self.assertEqual(wb1_row["quota"]["remaining"], 159.89)
            self.assertEqual(det["extra"]["workbuddy_credits"]["valid_remaining"], 159.89)
            self.assertEqual(det["extra"]["workbuddy_credits"]["daily_rewards_count"], 2)

            # Active check-in claims +100
            r_ci = await self.client.post("/api/pools/workbuddy/checkin", headers=hdr, json={"active_poke": False})
            self.assertEqual(r_ci.status, 200)
            ci_d = await r_ci.json()
            self.assertEqual(ci_d["checked_in"], 1)
            self.assertEqual(ci_d["rewards_delta"], 100.0)
            self.assertEqual(ci_d["accounts"][0]["status"], "checked_in")
            self.assertEqual(ci_d["accounts"][0]["delta"], 100.0)

        # Case B: activity inactive (code=10001) + active_poke verification
        state_box["claimed"] = False
        poke_calls = []

        def fake_inactive(method, path, *, token, uid, instance_id="", proxy_port=0, body=None, domain="www.workbuddy.ai", timeout=15.0):
            if path == "/v2/billing/meter/checkin-activity-status":
                return 200, {"code": 0, "data": {"active": False, "today_checked_in": False, "daily_credit": 100}}
            if path == "/v2/billing/meter/daily-checkin":
                return 400, {"code": 10001, "msg": "签到活动未开启或已过期"}
            return fake_billing(method, path, token=token, uid=uid, instance_id=instance_id, proxy_port=proxy_port, body=body, domain=domain, timeout=timeout)

        def fake_poke(*, token, uid, instance_id="", proxy_port=0, domain="www.workbuddy.ai", timeout=15.0):
            poke_calls.append((uid, proxy_port))
            return 200, "HTTP 200"

        with mock.patch("pools_helper._wb_billing_http_json", side_effect=fake_inactive), \
             mock.patch("pools_helper._wb_active_chat_poke", side_effect=fake_poke):
            r_ci2 = await self.client.post("/api/pools/workbuddy/checkin", headers=hdr, json={"active_poke": True})
            self.assertEqual(r_ci2.status, 200)
            ci2 = await r_ci2.json()
            self.assertEqual(ci2["activity_inactive"], 1)
            self.assertEqual(ci2["poked"], 1)
            self.assertEqual(ci2["rewards_delta"], 0.0)
            self.assertEqual(poke_calls, [("uid-wb1", 17903)])

        # Save check-in schedule config
        r_cfg = await self.client.post(
            "/api/pools/workbuddy/checkin/config",
            headers=hdr,
            json={"enabled": True, "time": "09:15", "active_poke": False},
        )
        self.assertEqual(r_cfg.status, 200)
        cfg_d = (await r_cfg.json())["checkin_config"]
        self.assertTrue(cfg_d["enabled"])
        self.assertEqual(cfg_d["hour"], 9)
        self.assertEqual(cfg_d["minute"], 15)
        self.assertFalse(cfg_d["active_poke"])

        with mock.patch("pools_helper._wb_gateway_status", return_value={"online": False, "accounts": [], "models": [], "models_count": 0}):
            r_det2 = await self.client.get("/api/pools/workbuddy", headers=hdr)
        det2 = await r_det2.json()
        self.assertEqual(det2["extra"]["workbuddy_credits"]["checkin_config"]["hour"], 9)
        self.assertGreaterEqual(len(det2["extra"]["workbuddy_credits"]["checkin_history"]["runs"]), 2)

    async def test_google_qr_verify_error_detection_and_android_recovery(self):
        """Google QR/MO-SMS error classification, relogin detection, and Android recovery APIs."""
        import asyncio
        from unittest import mock
        import pools_helper as pools

        hdr = {"Authorization": "Bearer test-ui-pass-123456"}

        # 1. Direct classification on Chinese & English Google QR challenge messages
        zh_msg = "验证您的信息后才能继续：使用您的手机扫描二维码，或在浏览器中输入 g.co/verify/GMNETSjz。"
        meta_zh = pools.classify_login_error(zh_msg, pool="antigravity")
        self.assertEqual(meta_zh["error_code"], "google_qr_verify")
        self.assertEqual(meta_zh["verify_url"], "https://g.co/verify/GMNETSjz")
        self.assertEqual(meta_zh["recommended_action"], "android_qr_sms")

        en_msg = "Verify it's you before continuing - Send this message without editing to 244444"
        meta_en = pools.classify_login_error(en_msg, pool="antigravity")
        self.assertEqual(meta_en["error_code"], "google_qr_verify")
        self.assertEqual(meta_en["recommended_action"], "android_qr_sms")

        # 2. Relogin job captures google_qr_verify + verify_url from stdout
        pools.reset_relogin_jobs()

        class _FakeQRProc:
            def __init__(self):
                self._lines = [
                    b"Opening Google OAuth for antigravity...\n",
                    "页面提示: 验证您的信息后才能继续，请访问 g.co/verify/GMNETSjz 扫码发短信\n".encode("utf-8"),
                ]
                self.stdout = self

            async def readline(self):
                if self._lines:
                    return self._lines.pop(0)
                return b""

            async def wait(self):
                return 2

        async def fake_spawn_qr(cmd, cwd, env):
            return _FakeQRProc()

        with mock.patch.object(pools, "_spawn_relogin_process", side_effect=fake_spawn_qr):
            r_start = await self.client.post(
                "/api/pools/antigravity/account/acct1/relogin",
                headers=hdr,
                json={"mode": "auto"},
            )
            self.assertEqual(r_start.status, 200)
            jid = (await r_start.json())["job"]["job_id"]
            job = None
            for _ in range(30):
                rp = await self.client.get(f"/api/pools/antigravity/relogin/{jid}", headers=hdr)
                job = (await rp.json())["job"]
                if job["status"] != "running":
                    break
                await asyncio.sleep(0.05)
            self.assertEqual(job["status"], "needs_manual")
            self.assertEqual(job["error_code"], "google_qr_verify")
            self.assertEqual(job["verify_url"], "https://g.co/verify/GMNETSjz")
            self.assertEqual(job["recommended_action"], "android_qr_sms")

        # 3. Android recovery status & open-verify routes
        fake_status = {
            "ok": True,
            "sdk_ready": True,
            "adb_ready": True,
            "avd_name": "Pixel_7_API_34",
            "avds": ["Pixel_7_API_34"],
            "device_serial": "emulator-5554",
            "device_state": "device",
            "emulator_online": True,
            "boot_completed": True,
            "clash_port": 7890,
            "clash_listening": True,
            "emulator_http_proxy": "127.0.0.1:7890",
            "proxy_wired": True,
            "numberify_package": "com.numberify",
            "numberify_installed": True,
            "numberify_apk_cached": True,
            "systemd_unit": "android-emulator-pixel7",
        }
        with mock.patch.object(pools, "android_recovery_status", return_value=fake_status):
            r_st = await self.client.get("/api/pools/android-recovery/status", headers=hdr)
            self.assertEqual(r_st.status, 200)
            st_d = await r_st.json()
            self.assertTrue(st_d["emulator_online"])
            self.assertTrue(st_d["proxy_wired"])
            self.assertTrue(st_d["numberify_installed"])

        with mock.patch.object(pools, "android_recovery_status", return_value=fake_status), \
             mock.patch.object(pools, "_wire_emulator_clash_proxy_sync", return_value=(True, "127.0.0.1:7890")), \
             mock.patch.object(pools, "_run_adb_sync", return_value=(0, "Starting: Intent { act=android.intent.action.VIEW }")):
            r_ov = await self.client.post(
                "/api/pools/android-recovery/open-verify",
                headers=hdr,
                json={"verify_url": "g.co/verify/GMNETSjz", "pool": "antigravity", "account": "acct1"},
            )
            self.assertEqual(r_ov.status, 200)
            ov_d = await r_ov.json()
            self.assertEqual(ov_d["verify_url"], "https://g.co/verify/GMNETSjz")
            self.assertTrue(ov_d["proxy_ok"])

        # 4. Mechanism 1: QR downgrade status, Automa dual-extension launch & workflow JSON
        fake_qr_env = {
            "browser_bin": "/usr/bin/chromium",
            "is_snap": False,
            "extension_dir": "/tmp/google-qr-sms-helper",
            "repo_extension_dir": "/tmp/google-qr-sms-helper",
            "automa_dir": "/tmp/automa",
            "repo_automa_dir": "/tmp/automa",
        }
        with mock.patch.object(pools, "_discover_qr_downgrade_env", return_value=fake_qr_env), \
             mock.patch.object(pools, "_tcp_listening", return_value=True):
            r_qs = await self.client.get("/api/pools/qr-downgrade/status", headers=hdr)
            self.assertEqual(r_qs.status, 200)
            qs_d = await r_qs.json()
            self.assertTrue(qs_d["extension_ready"])
            self.assertTrue(qs_d["automa_ready"])
            self.assertTrue(qs_d["browser_ready"])
            self.assertTrue(qs_d["clash_listening"])

        r_wf = await self.client.get("/api/pools/qr-downgrade/automa-workflow", headers=hdr)
        self.assertEqual(r_wf.status, 200)
        wf_d = await r_wf.json()
        self.assertEqual(wf_d["version"], "1.30.02")
        self.assertGreaterEqual(len(wf_d["drawflow"]["nodes"]), 15)
        self.assertGreaterEqual(len(wf_d["drawflow"]["edges"]), 15)

        spawned_cmds = []

        def fake_spawn_browser(cmd, env):
            spawned_cmds.append(cmd)
            return 43210

        with mock.patch.object(pools, "_discover_qr_downgrade_env", return_value=fake_qr_env), \
             mock.patch.object(pools, "_tcp_listening", return_value=True), \
             mock.patch.object(pools, "ensure_recovery_display", return_value={"ok": True, "display": ":98", "started_new": False}), \
             mock.patch.object(pools, "_spawn_qr_downgrade_browser", side_effect=fake_spawn_browser):
            r_ql = await self.client.post(
                "/api/pools/qr-downgrade/launch",
                headers=hdr,
                json={"pool": "antigravity", "account": "acct1", "open_herosms": True, "open_automa": True},
            )
            self.assertEqual(r_ql.status, 200)
            ql_d = await r_ql.json()
            self.assertEqual(ql_d["pid"], 43210)
            self.assertEqual(ql_d["display"], ":98")
            self.assertIn(pools.CLOUD_SHELL_VERIFY_URL, ql_d["opened_urls"])
            self.assertIn(pools.HEROSMS_PURCHASES_URL, ql_d["opened_urls"])
            self.assertTrue(any("chrome-extension://" in u for u in ql_d["opened_urls"]))
            self.assertTrue(any("--load-extension=/tmp/google-qr-sms-helper,/tmp/automa" in arg for arg in spawned_cmds[0]))
            self.assertTrue(Path(ql_d["workflow_path"]).is_file())

        # 5. Interactive remote desktop info, snapshot, input & WebSocket streaming
        fake_frame = {
            "jpeg": b"\xff\xd8\xff\xe0FAKEJPEG",
            "width": 1440,
            "height": 900,
            "device_width": 1440,
            "device_height": 900,
            "target": "recovery",
        }
        with mock.patch.object(pools, "capture_remote_frame", return_value=fake_frame):
            r_snap = await self.client.get("/api/pools/remote-desktop/snapshot?target=recovery", headers=hdr)
            self.assertEqual(r_snap.status, 200)
            self.assertEqual(r_snap.headers.get("Content-Type"), "image/jpeg")
            self.assertEqual(r_snap.headers.get("X-Desktop-Width"), "1440")
            self.assertEqual(await r_snap.read(), b"\xff\xd8\xff\xe0FAKEJPEG")

        dispatched = []

        def fake_dispatch(root, target, event):
            dispatched.append((target, event))
            return {"ok": True, "target": target, "action": event.get("type")}

        with mock.patch.object(pools, "dispatch_remote_input", side_effect=fake_dispatch):
            r_inp = await self.client.post(
                "/api/pools/remote-desktop/input",
                headers=hdr,
                json={"target": "recovery", "event": {"type": "click", "x": 120, "y": 340}},
            )
            self.assertEqual(r_inp.status, 200)
            self.assertEqual(dispatched[0][0], "recovery")
            self.assertEqual(dispatched[0][1]["x"], 120)

        with mock.patch.object(pools, "capture_remote_frame", return_value=fake_frame), \
             mock.patch.object(pools, "dispatch_remote_input", side_effect=fake_dispatch):
            async with self.client.ws_connect("/api/pools/remote-desktop/ws?target=recovery", headers=hdr) as ws:
                msg_meta = await ws.receive_json(timeout=3.0)
                self.assertEqual(msg_meta["type"], "meta")
                self.assertEqual(msg_meta["width"], 1440)
                msg_bytes = await ws.receive_bytes(timeout=3.0)
                self.assertEqual(msg_bytes, b"\xff\xd8\xff\xe0FAKEJPEG")
                await ws.send_json({"type": "key", "key": "Enter"})
                await asyncio.sleep(0.1)
                self.assertTrue(any(ev.get("key") == "Enter" for _, ev in dispatched))


    @unittest_run_loop
    async def test_four_web_bridges_google_sync_and_standalone_routing(self):
        import ops_helper as ops
        import pools_helper as pools
        import solo_helper as solo

        hdr = {"Authorization": "Bearer test-ui-pass-123456"}

        # 1. Zero Slack coupling for DeepSeek & Google; 4 standalone bridges registered
        units = [row["unit"] for row in ops.ALLOWED_SERVICES]
        self.assertIn("deepseek-mcp-bridge.service", units)
        self.assertIn("google-mcp-bridge.service", units)
        self.assertNotIn("aigroupchat-deepseekweb@deepseek-web1.service", units)
        self.assertEqual(set(pools.WEB_BRIDGE_META.keys()), {"chatgpt-web", "gemini-web", "deepseek-web", "google-web"})

        # 2. Seed bots & pool configs for deepseek-web and google-web
        (self.root / "bots/deepseek-web/config.json").write_text(json.dumps({
            "accounts": [{"name": "acct12", "enabled": True, "email": "ds@example.com"}],
        }))
        (self.root / "bots/google-web/config.json").write_text(json.dumps({
            "accounts": [{"name": "acct21", "enabled": True, "email": "gg@example.com"}],
        }))
        (self.root / "bots.json").write_text(json.dumps([
            {"name": "deepseekweb", "backend": "deepseekweb", "display": "DeepSeek-Web", "unit": "deepseek-mcp-bridge.service"},
            {"name": "googleweb", "backend": "googleweb", "display": "Google-AI-Mode", "unit": "google-mcp-bridge.service"},
        ]))

        # 3. HTTP bind/unbind on deepseek (:8797) and google (:8798) + /api/bridges overview
        r_b1 = await self.client.post("/api/bridges/deepseek/bind", headers=hdr, json={
            "channel": "ds-1", "account": "acct12", "conv_url": "https://chat.deepseek.com/a/chat/s/1",
        })
        self.assertEqual(r_b1.status, 200)
        self.assertTrue((await r_b1.json())["ok"])

        r_b2 = await self.client.post("/api/bridges/google/bind", headers=hdr, json={
            "channel": "google-1", "account": "acct21", "conv_url": "https://www.google.com/search?udm=50&mtid=1",
        })
        self.assertEqual(r_b2.status, 200)
        self.assertTrue((await r_b2.json())["ok"])

        with mock.patch.object(ops, "fetch_local_json", return_value=(False, {})):
            r_br = await self.client.get("/api/bridges", headers=hdr)
            self.assertEqual(r_br.status, 200)
            br_d = await r_br.json()
            self.assertEqual(br_d["deepseek_mcp"]["port"], 8797)
            self.assertEqual(br_d["google_mcp"]["port"], 8798)
            self.assertIn("ds-1", br_d["deepseek_mcp"]["bindings"])
            self.assertIn("google-1", br_d["google_mcp"]["bindings"])

        r_ub = await self.client.post("/api/bridges/google/unbind", headers=hdr, json={"channel": "google-1"})
        self.assertEqual(r_ub.status, 200)
        self.assertTrue((await r_ub.json())["removed"])

        # 4. /api/pools/google-web/sync-from-gemini & /import-session for deepseek-web & google-web
        with mock.patch.object(pools, "sync_google_web_from_gemini", return_value={"ok": True, "added": 2, "cloned_profiles": 2}):
            r_sy = await self.client.post("/api/pools/google-web/sync-from-gemini", headers=hdr, json={"overwrite": False})
            self.assertEqual(r_sy.status, 200)
            self.assertEqual((await r_sy.json())["added"], 2)

        for pname in ("deepseek-web", "google-web"):
            r_imp = await self.client.post(f"/api/pools/{pname}/import-session", headers=hdr, json={
                "email": f"{pname}@example.com",
                "account": "acct99",
                "info_json": {"google_cookies": [{"name": "SID", "value": "v1", "domain": ".example.com"}]},
            })
            self.assertEqual(r_imp.status, 200)
            self.assertTrue((await r_imp.json())["ok"])
            self.assertTrue((self.root / "bots" / pname / "profiles/acct99/storage_state.json").is_file())

        # 5. solo_helper routes deepseekweb & googleweb via mcp-bridge/bridge_logic (no Slack / legacy bypass)
        ds_tree = solo._scan_web_tree(self.root, "deepseekweb", "deepseek-web", "acct12")
        self.assertTrue(any(s["session_id"] == "webch:ds-1" for proj in ds_tree for s in (proj.get("sessions") or [])))

        captured_envs = []

        async def _fake_exec(cmd, cwd, env, timeout=120.0):
            captured_envs.append((env.get("MCP_BRIDGE_PROVIDER"), env.get("MCP_BRIDGE_STATE_DIR")))
            return 0, json.dumps({"ok": True, "state": "ok", "response": "42", "conv_url": "https://example.com/c/1"}), ""

        with mock.patch.object(solo, "_exec_cmd", side_effect=_fake_exec):
            r_ds = await solo.execute_solo_chat(self.root, "deepseekweb", "acct12", "hi", session_id="webch:ds-1")
            r_gg = await solo.execute_solo_chat(self.root, "googleweb", "acct21", "hi", session_id="webch:google-1")
            self.assertTrue(r_ds["ok"])
            self.assertTrue(r_gg["ok"])
            self.assertEqual(captured_envs[0], ("deepseek", str(self.root / "mcp-bridge/state-deepseek")))
            self.assertEqual(captured_envs[1], ("google", str(self.root / "mcp-bridge/state-google")))

    @unittest_run_loop
    async def test_android_automation_xapk_remote_input_and_local_web_login_script(self):
        import ast as _ast
        import os as _os
        import tempfile as _tf
        import zipfile as _zf
        import pools_helper as pools

        hdr = {"Authorization": "Bearer test-ui-pass-123456"}

        # 1. Local web login script download returns valid Python containing target pool URL & import endpoint
        for pname in ("chatgpt-web", "gemini-web"):
            r_sc = await self.client.get(f"/api/pools/{pname}/local-login-script", headers=hdr)
            self.assertEqual(r_sc.status, 200)
            sc_text = await r_sc.text()
            _ast.parse(sc_text)
            self.assertIn(f'POOL = "{pname}"', sc_text)
            self.assertIn("/api/pools/{POOL}/import-session", sc_text)

        # 2. Import Cookie-Editor array (expirationDate & no_restriction) normalizes & calls persistent injector
        cookie_arr = [
            {"name": "__Secure-1PSID", "value": "tok123", "domain": ".google.com", "expirationDate": 1893456000, "sameSite": "no_restriction"}
        ]
        with mock.patch.dict(_os.environ, {"AGUI_FORCE_COOKIE_INJECT": "1"}), \
             mock.patch.object(pools, "_inject_cookies_into_persistent_profile", return_value=(True, "injected 1 cookies via playwright")) as m_inj:
            r_imp = await self.client.post("/api/pools/gemini-web/import-session", headers=hdr, json={
                "email": "local-user@gmail.com",
                "info_json": cookie_arr,
                "note": "ThinkBook Chrome",
            })
            self.assertEqual(r_imp.status, 200)
            d_imp = await r_imp.json()
            self.assertTrue(d_imp["ok"])
            self.assertTrue(d_imp["injected_browser"])
            m_inj.assert_called_once()
            slot = d_imp["account"]
            saved = json.loads((self.root / "bots/gemini-web/profiles" / slot / "storage_state.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["cookies"][0]["sameSite"], "None")
            self.assertEqual((self.root / "bots/gemini-web/profiles" / f"{slot}.email").read_text(encoding="utf-8").strip(), "local-user@gmail.com")

        # 3. XAPK installer unpacks split APKs cleanly & invokes adb install-multiple
        with _tf.TemporaryDirectory() as td:
            xapk = Path(td) / "com.numberify.xapk"
            with _zf.ZipFile(xapk, "w") as zf:
                zf.writestr("manifest.json", json.dumps({
                    "split_apks": [{"file": "com.numberify.apk"}, {"file": "config.arm64_v8a.apk"}, {"file": "config.fr.apk"}]
                }))
                zf.writestr("com.numberify.apk", b"APK0")
                zf.writestr("config.arm64_v8a.apk", b"APK1")
                zf.writestr("config.fr.apk", b"APK2")
            adb_calls = []
            def _fake_adb(adb_bin, args, timeout=12.0):
                adb_calls.append(args)
                if "ro.product.cpu.abilist" in args:
                    return 0, "x86_64,arm64-v8a"
                return 0, "Success"
            with mock.patch.object(pools, "_run_adb_sync", side_effect=_fake_adb):
                ok_x, _out_x = pools._install_numberify_xapk_sync("/usr/bin/adb", "emulator-5554", str(xapk))
                self.assertTrue(ok_x)
                inst_cmd = next(c for c in adb_calls if "install-multiple" in c)
                self.assertIn("--abi", inst_cmd)
                self.assertIn("arm64-v8a", inst_cmd)
                self.assertTrue(any(a.endswith("com.numberify.apk") for a in inst_cmd))
                self.assertTrue(any(a.endswith("config.arm64_v8a.apk") for a in inst_cmd))
                self.assertFalse(any(a.endswith("config.fr.apk") for a in inst_cmd))

        # 4. Android auto-step route + ADB shell-safe URL typing & non-ASCII clear error
        with mock.patch.object(pools, "_list_adb_devices_sync", return_value=[{"serial": "emulator-5554", "state": "device"}]), \
             mock.patch.object(pools, "_run_adb_sync", return_value=(0, "")) as m_adb:
            res_ok = pools.dispatch_remote_input(self.root, "emulator", {"type": "type", "text": "https://g.co/verify/abc?x=1&y=2"})
            self.assertTrue(res_ok["ok"])
            self.assertIn("'https://g.co/verify/abc?x=1&y=2'", m_adb.call_args[0][1][-1])
            res_cn = pools.dispatch_remote_input(self.root, "emulator", {"type": "type", "text": "你好"})
            self.assertFalse(res_cn["ok"])
            self.assertIn("ASCII", res_cn["error"])

        with mock.patch.object(pools, "android_recovery_auto_step", return_value={"ok": True, "steps": [{"step": "boot_wire_install"}], "detected_phones": ["+14155550199"], "status": {"emulator_online": True, "numberify_installed": True}}):
            r_au = await self.client.post("/api/pools/android-recovery/auto-step", headers=hdr, json={"verify_url": "g.co/verify/GMNETSjz"})
            self.assertEqual(r_au.status, 200)
            au_d = await r_au.json()
            self.assertTrue(au_d["ok"])
            self.assertEqual(au_d["detected_phones"], ["+14155550199"])

        # 5. X11 local IME Chinese paste_text + coordinate scaling + WS set_options + Codex 8047 status + browser-bridge zip
        with mock.patch.object(pools, "_x11_socket_ready", return_value=True), \
             mock.patch.object(pools, "_x11_set_clipboard", return_value=True) as m_clip, \
             mock.patch.object(pools, "_xtest_tap_key", return_value=True) as m_key, \
             mock.patch.object(pools, "_xtest_pointer", return_value=True) as m_ptr:
            res_paste = pools.dispatch_remote_input(self.root, "recovery", {"type": "paste_text", "text": "中文输入法测试"})
            self.assertTrue(res_paste["ok"])
            self.assertEqual(res_paste["fast"], "clipboard")
            m_clip.assert_called_once_with(":98", "中文输入法测试")
            m_key.assert_called_with(":98", "ctrl+v")

            res_scaled = pools.dispatch_remote_input(
                self.root,
                "recovery",
                {"type": "click", "x": 540, "y": 450, "stream_width": 1080, "stream_height": 900, "device_width": 1440, "device_height": 900},
            )
            self.assertTrue(res_scaled["ok"])
            self.assertEqual(res_scaled["x"], 720)
            m_ptr.assert_called()

        dispatched_ws = []
        fake_frame = {"jpeg": b"\xff\xd8\xff\xe0FAKEJPEG", "width": 1080, "height": 675, "device_width": 1440, "device_height": 900, "raw_hash": "h1"}
        with mock.patch.object(pools, "capture_remote_frame", return_value=fake_frame), \
             mock.patch.object(pools, "dispatch_remote_input", side_effect=lambda r, t, ev: (dispatched_ws.append((t, ev)) or {"ok": True})):
            async with self.client.ws_connect("/api/pools/remote-desktop/ws?target=recovery&scale=0.75&quality=56", headers=hdr) as ws:
                meta = await ws.receive_json(timeout=3.0)
                self.assertEqual(meta["width"], 1080)
                jb = await ws.receive_bytes(timeout=3.0)
                self.assertEqual(jb, b"\xff\xd8\xff\xe0FAKEJPEG")
                await ws.send_json({"type": "set_options", "quality": 82, "scale": 1.0})
                await ws.send_json({"type": "paste_text", "text": "本地拼音输入"})
                await asyncio.sleep(0.1)
                self.assertTrue(any(ev.get("type") == "paste_text" and ev.get("text") == "本地拼音输入" for _, ev in dispatched_ws))

        import tempfile as _tf2
        with _tf2.TemporaryDirectory() as cdir:
            cpath = Path(cdir)
            (cpath / "config.json").write_text(json.dumps({"port": 8047, "api_key": ("sk-codex-" + "1234567890abcd"), "default_model": "gpt-6-luna"}))
            def _fake_json(url, headers=None, timeout=2.0):
                if url.endswith("/status"):
                    return True, {"mode": "master", "vacant_slots": [], "accounts": [{"account": "a1", "usable": True}]}
                if url.endswith("/v1/models"):
                    return True, {"data": [{"id": "gpt-6-luna", "description": "Default", "context_window": 272000}]}
                return False, {}
            with mock.patch.object(pools, "fetch_local_json", side_effect=_fake_json):
                cg = pools._codex_gateway_status(cpath)
                self.assertTrue(cg["online"])
                self.assertEqual(cg["usable_count"], 1)
                self.assertEqual(cg["models_count"], 1)
                self.assertEqual(cg["api_key_masked"], "sk-c...abcd")

        with mock.patch.object(ui_server.host_bridge, "build_extension_zip_bytes", return_value=b"PK\x03\x04ZIP"):
            r_zip = await self.client.get("/api/bootstrap/browser-bridge-extension.zip", headers=hdr)
            self.assertEqual(r_zip.status, 200)
            self.assertEqual(await r_zip.read(), b"PK\x03\x04ZIP")

        # 6. Verify real contiguous raw_hash + unchanged skip in _grab_x11_jpeg & _grab_emulator_jpeg
        class _FakeShot:
            size = (16, 16)
            bgra = bytes([120, 130, 140, 255] * (16 * 16))
        class _FakeMSS:
            monitors = [{"left": 0, "top": 0, "width": 16, "height": 16}, {"left": 0, "top": 0, "width": 16, "height": 16}]
            def grab(self, _mon):
                return _FakeShot()
        with mock.patch.object(pools, "_x11_socket_ready", return_value=True), \
             mock.patch.object(pools, "_get_mss_instance", return_value=_FakeMSS()):
            f1 = pools._grab_x11_jpeg(":98", quality=68, scale=1.0, prev_hash="")
            self.assertFalse(f1["unchanged"])
            self.assertGreater(len(f1["jpeg"]), 20)
            f2 = pools._grab_x11_jpeg(":98", quality=68, scale=1.0, prev_hash=f1["raw_hash"])
            self.assertTrue(f2["unchanged"])
            self.assertEqual(f2["jpeg"], b"")

    async def test_gateway_api_and_workbuddy_tier_summary(self):
        import tempfile as _tf
        import pools_helper as pools
        with _tf.TemporaryDirectory() as td:
            root = Path(td)
            wb_bot = root / "bots/workbuddy"
            (wb_bot / "state").mkdir(parents=True)
            (wb_bot / "config.json").write_text(json.dumps({
                "accounts": [
                    {"name": "cb-free0", "email": "free0@example.com", "enabled": True, "plan": "Free"},
                    {"name": "cb-trialok", "email": "trialok@example.com", "enabled": True, "plan": "Trial (体验Pro)"},
                    {"name": "cb-banned", "email": "banned@example.com", "enabled": True, "plan": "Free"},
                ]
            }))
            (wb_bot / "state/accounts_state.json").write_text(json.dumps({
                "accounts": {
                    "cb-free0": {"status": "ok"},
                    "cb-trialok": {"status": "ok"},
                    "cb-banned": {"status": "restricted_403"},
                }
            }))
            (wb_bot / "state/credits_cache.json").write_text(json.dumps({
                "version": 1,
                "accounts": {
                    "free0": {"ok": True, "tier": "Free", "total": 370.0, "remaining": 0.0, "used": 370.0},
                    "trialok": {"ok": True, "tier": "Trial (体验Pro)", "total": 350.0, "remaining": 280.0, "used": 70.0},
                }
            }))
            wb_dir = root / "wb_gw"
            cx_dir = root / "cx_gw"
            wb_dir.mkdir()
            cx_dir.mkdir()
            (wb_dir / "config.json").write_text(json.dumps({"port": 8046, "api_key": ("sk-wb-" + "8200000000003493")}))
            (wb_dir / "tunnel_url.txt").write_text("https://demo.trycloudflare.com\n")
            (cx_dir / "config.json").write_text(json.dumps({"port": 8047, "api_key": "sk-cx-111122223333"}))

            def _fake_fetch(url, headers=None, timeout=2.0):
                if ":8046/status" in url:
                    return True, {
                        "default_model": "deepseek-v4.1-flash",
                        "fallback_model": "hy4flash-free",
                        "worker_mode": "sandbox_node",
                        "accounts": [
                            {"slug": "free0", "available": True, "last_status": "ok_200"},
                            {"slug": "trialok", "available": True, "last_status": "ok_200"},
                            {"slug": "banned", "available": False, "last_status": "restricted_403"},
                        ],
                    }
                if ":8046/routing" in url:
                    return True, {
                        "workbuddy_tier_counts": {"free_0cr": 1, "free_zero_rate": 1, "credits": 12, "pro_required": 16, "unavailable": 1},
                        "rules": [{"pattern": "workbuddy_<model>", "pool": "workbuddy", "desc": "test"}],
                        "routes": [
                            {
                                "client_model": "workbuddy_hy4flash-free", "upstream_model": "hy4flash-free",
                                "pool": "workbuddy", "credits": "x0.00", "requires_pro": False,
                                "access_tier": "free_0cr", "usable_with_zero_credits": True, "usable_with_free_credits": True,
                            },
                            {
                                "client_model": "codex_gpt-6-luna", "upstream_model": "gpt-6-luna",
                                "pool": "codex", "credits": "codex-pool", "requires_pro": False,
                                "access_tier": "codex_pool",
                            },
                        ],
                        "exposed_models": [
                            {"id": "workbuddy_hy4flash-free", "upstream_model": "hy4flash-free", "owned_by": "workbuddy-pool", "access_tier": "free_0cr", "credits": "x0.00"},
                            {"id": "workbuddy_gpt-6-luna", "upstream_model": "gpt-6-luna", "owned_by": "workbuddy-pool", "access_tier": "pro_required", "requires_pro": True, "credits": "x0.07"},
                            {"id": "codex_gpt-6-luna", "upstream_model": "gpt-6-luna", "owned_by": "codex-pool", "access_tier": "codex_pool", "credits": "codex-pool"},
                        ],
                    }
                if ":8047/status" in url:
                    return True, {"mode": "master", "vacant_slots": [], "accounts": [{"account": "acct1", "usable": True}]}
                if ":8047/v1/models" in url:
                    return True, {"data": [{"id": "gpt-6-luna", "description": "Default", "context_window": 272000}]}
                return False, {}

            with mock.patch.object(pools, "fetch_local_json", side_effect=_fake_fetch):
                gw_st = pools._wb_gateway_status(wb_dir)
                self.assertEqual(len(gw_st["models"]), 2)  # excludes codex-pool item
                self.assertEqual(gw_st["api_key_masked"], "sk-wb-82...3493")

                payload = pools.build_gateway_payload(root, wb_dir=wb_dir, codex_dir=cx_dir)
                self.assertTrue(payload["ok"])
                self.assertEqual(payload["tunnel_url"], "https://demo.trycloudflare.com")
                self.assertEqual(payload["pools"]["workbuddy"]["available"], 2)
                self.assertEqual(payload["pools"]["codex"]["available"], 1)
                tiers = payload["workbuddy_account_tiers"]
                self.assertEqual(tiers["free_accounts"], 1)
                self.assertEqual(tiers["trial_accounts"], 1)
                self.assertEqual(tiers["pro_paid_accounts"], 0)
                self.assertEqual(tiers["accounts_with_credits"], 1)
                self.assertEqual(tiers["accounts_zero_credits"], 1)
                self.assertEqual(tiers["restricted_accounts"], 1)

                with mock.patch.object(pools, "_wb_gateway_status", return_value=gw_st):
                    det = pools.read_pool_detail(root, "workbuddy", probe=True)
                    by_name = {a["name"]: a for a in det["accounts"]}
                    self.assertEqual(by_name["cb-free0"]["wb_access_scope"], "free_0cr_only")
                    self.assertEqual(by_name["cb-trialok"]["wb_access_scope"], "free_and_credits")
                    self.assertEqual(by_name["cb-banned"]["wb_access_scope"], "disabled_or_restricted")
                    self.assertEqual(det["extra"]["workbuddy_tier_summary"]["pro_paid_accounts"], 0)

            with mock.patch.object(pools, "build_gateway_payload", return_value={"ok": True, "unified_port": 8046, "routes": [], "pools": {}}):
                hdr = {"Authorization": "Bearer test-ui-pass-123456"}
                resp = await self.client.get("/api/gateway", headers=hdr)
                self.assertEqual(resp.status, 200)
                j = await resp.json()
                self.assertTrue(j["ok"])
                self.assertEqual(j["unified_port"], 8046)

    async def test_free_pool_claude_cursor_and_chatgpt_wham_quotas(self):
        import io
        import urllib.error
        import pools_helper as pools

        hdr = {"Authorization": "Bearer test-ui-pass-123456"}

        # Seed onemin, aistudio, and claude accounts
        om_dir = self.root / "bots/onemin"
        (om_dir / "state/tokens").mkdir(parents=True, exist_ok=True)
        (om_dir / "config.json").write_text(json.dumps({
            "pool": "onemin",
            "accounts": [{"name": "om_u1", "email": "u1@gmail.com", "enabled": True, "proxy_port": 17949}],
        }))
        (om_dir / "state/tokens/om_u1.json").write_text(json.dumps({
            "account": "om_u1", "email": "u1@gmail.com", "jwt_token": "Bearer fake-jwt", "api_key": "fake-ak-1234567890", "proxy_port": 17949,
        }))

        ais_dir = self.root / "bots/aistudio"
        (ais_dir / "state/tokens").mkdir(parents=True, exist_ok=True)
        (ais_dir / "config.json").write_text(json.dumps({
            "pool": "aistudio",
            "accounts": [{"name": "ais_u1", "email": "a1@gmail.com", "enabled": True, "proxy_port": 17901}],
        }))
        (ais_dir / "state/tokens/ais_u1.json").write_text(json.dumps({
            "account": "ais_u1", "email": "a1@gmail.com", "api_key": ("AIzaSy" + "FakeKey000000000000000000001"), "proxy_port": 17901,
        }))

        cl_dir = self.root / "bots/claude"
        (cl_dir / "state").mkdir(parents=True, exist_ok=True)
        (cl_dir / "config.json").write_text(json.dumps({
            "pool": "claude",
            "accounts": [
                {"name": "cl_exp", "base_url": "https://card.nassaapi.xyz", "key": "sk-exp-1", "enabled": True},
                {"name": "cl_ok", "base_url": "https://relay.example.com", "key": "sk-ok-1", "enabled": True},
            ],
        }))

        class _FakeResp:
            def __init__(self, status: int, obj: dict):
                self.status = status
                self._b = json.dumps(obj).encode("utf-8")
            def read(self, *_a):
                return self._b
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False

        class _FakeOpener:
            def open(self, req, timeout=10.0):
                url = req.full_url
                if "1min.ai/_api/users" in url:
                    return _FakeResp(200, {
                        "user": {
                            "teams": [{
                                "usedCredit": 150000,
                                "team": {"credit": 115000, "name": "U1 Team", "dataRegion": "US", "subscription": {"plan": "FREE", "status": "active"}},
                            }]
                        }
                    })
                if "generativelanguage.googleapis.com" in url:
                    return _FakeResp(200, {"models": [{"name": "models/gemini-2.5-flash"}, {"name": "models/gemini-3.5-flash"}]})
                if "card.nassaapi.xyz/v1/models" in url:
                    raise urllib.error.HTTPError(url, 403, "Forbidden", {}, io.BytesIO(json.dumps({"error": {"message": "卡密已过期"}}).encode("utf-8")))
                if "relay.example.com/v1/models" in url:
                    return _FakeResp(200, {"data": [{"id": "claude-opus-4-6"}]})
                if "relay.example.com/v1/dashboard/billing/subscription" in url:
                    return _FakeResp(200, {"hard_limit_usd": 25.0})
                raise AssertionError(f"Unexpected URL in test: {url}")

        with mock.patch.object(pools.urllib.request, "build_opener", return_value=_FakeOpener()):
            r_om = await self.client.post("/api/pools/onemin/credits/refresh", headers=hdr, json={})
            self.assertEqual(r_om.status, 200)
            om_res = await r_om.json()
            self.assertTrue(om_res["ok"])
            self.assertEqual(om_res["total_remaining"], 115000)
            self.assertEqual(om_res["total_capacity"], 265000)

            r_ais = await self.client.post("/api/pools/aistudio/credits/refresh", headers=hdr, json={})
            self.assertEqual(r_ais.status, 200)
            ais_res = await r_ais.json()
            self.assertTrue(ais_res["accounts"][0]["api_key_valid"])
            self.assertEqual(ais_res["accounts"][0]["live_models_count"], 2)

            r_cl = await self.client.post("/api/pools/claude/credits/refresh", headers=hdr, json={})
            self.assertEqual(r_cl.status, 200)
            cl_res = await r_cl.json()
            self.assertEqual(cl_res["valid_keys"], 1)
            self.assertEqual(cl_res["expired_keys"], 1)

        det_om = await (await self.client.get("/api/pools/onemin?probe=0", headers=hdr)).json()
        om_row = next(a for a in det_om["accounts"] if a["name"] == "om_u1")
        self.assertEqual(om_row["quota"]["source"], "free-pool-credits")
        self.assertEqual(om_row["quota"]["remaining"], 115000.0)
        self.assertEqual(om_row["quota"]["total"], 265000.0)
        self.assertIn("115,000", det_om["extra"]["pool_quota_summary"]["headline"])

        det_cl = await (await self.client.get("/api/pools/claude?probe=0", headers=hdr)).json()
        cl_rows = {a["name"]: a for a in det_cl["accounts"]}
        self.assertEqual(cl_rows["cl_exp"]["quota"]["quota_status"], "expired")
        self.assertEqual(cl_rows["cl_ok"]["quota"]["quota_status"], "valid")
        self.assertEqual(cl_rows["cl_ok"]["quota"]["total"], 25.0)

        pls_doc = await (await self.client.get("/api/free-plugins", headers=hdr)).json()
        pls_by_id = {p["id"]: p for p in pls_doc["plugins"]}
        self.assertEqual(pls_by_id["onemin"]["credits_summary"]["total_remaining"], 115000)
        self.assertEqual(len(pls_by_id["onemin"]["model_quotas"]), 19)
        self.assertFalse(pls_by_id["onemin"]["web_only"])
        self.assertTrue(pls_by_id["onemin"]["gateway_api_supported"])
        self.assertFalse(pls_by_id["onemin"]["has_desktop_app"])
        for web_pid in ("zemith", "parallax", "overchat"):
            self.assertTrue(pls_by_id[web_pid]["web_only"])
            self.assertFalse(pls_by_id[web_pid]["gateway_api_supported"])
            self.assertFalse(pls_by_id[web_pid]["has_desktop_app"])
            self.assertIn("仅限网页", pls_by_id[web_pid]["scheduling_badge"])

        # Verify Cursor Cockpit usage normalization and chatgpt-wham secondary window preservation
        fake_hc = mock.Mock()
        fake_hc.list_cockpit_accounts.return_value = [{
            "id": "cursor_test1",
            "email": "cu@outlook.com",
            "membership_type": "free",
            "subscription_status": "unpaid",
            "usage_updated_at": 1798340000,
            "quota_query_last_error": "HTTP 401",
            "cursor_usage_raw": {
                "billingCycleEnd": "1798900000000",
                "individualUsage": {"plan": {"totalPercentUsed": 52.5, "apiPercentUsed": 10, "autoPercentUsed": 100, "breakdown": {"bonus": 105}}},
            },
        }]
        fake_hc.inspect_all_local_apps.return_value = {"apps": {}}
        with mock.patch.object(pools, "_load_host_companion", return_value=fake_hc):
            cur_det = pools._summarize_cursor_pool(self.root, apps_snap={})
            c_row = next(a for a in cur_det["accounts"] if a["name"] == "cursor_test1")
            self.assertEqual(c_row["quota"]["source"], "cursor-cockpit")
            self.assertEqual(c_row["quota"]["percent_used"], 52.5)
            self.assertEqual(c_row["quota"]["cursor_usage"]["bonus_spend"], 105)

        nq = pools.normalize_quota(
            None,
            {},
            {},
            {},
            cx_quota_doc={
                "plan_type": "free",
                "allowed": False,
                "limit_reached": True,
                "primary_window": {"used_percent": 100.0, "limit_window_seconds": 604800, "reset_at": 1799000000},
                "secondary_window": {"used_percent": 25.0, "limit_window_seconds": 18000, "reset_at": 1798360000},
            },
        )
        self.assertEqual(nq["source"], "chatgpt-wham")
        self.assertEqual(nq["chatgpt_wham"]["secondary_window"]["used_percent"], 25.0)

    async def test_gateway_route_editing_batch_and_runtime_dispatch(self):
        import importlib.util
        import tempfile as _tf
        import pools_helper as pools

        wb_spec = importlib.util.spec_from_file_location("wb_gateway_mod", "/tmp/leishen_gw_edit/wb_gateway.py" if Path("/tmp/leishen_gw_edit/wb_gateway.py").is_file() else "/home/ubuntu/.local/bin/wb_gateway.py")
        wb_mod = importlib.util.module_from_spec(wb_spec)
        sys.modules["wb_gateway_mod"] = wb_mod
        wb_spec.loader.exec_module(wb_mod)

        with _tf.TemporaryDirectory() as td:
            root = Path(td)
            (root / "bots/workbuddy/state").mkdir(parents=True)
            wb_dir = root / "wb_gw"
            cx_dir = root / "cx_gw"
            wb_dir.mkdir()
            cx_dir.mkdir()
            wb_cfg_path = wb_dir / "config.json"
            wb_cfg_path.write_text(json.dumps({"port": 8046, "api_key": "sk-wb-test1234567890", "codex_upstream_url": "http://127.0.0.1:8047"}))
            (cx_dir / "config.json").write_text(json.dumps({"port": 8047, "api_key": "sk-cx-test"}))

            gw_app = wb_mod.WorkBuddyGatewayApp(
                json.loads(wb_cfg_path.read_text()),
                config_path=wb_cfg_path,
                state_path=wb_dir / "state.json",
            )
            gw_app._models_cache = gw_app._baseline_catalog()
            gw_app._models_cache_ts = 1.0

            def _status_from_app():
                routing = gw_app._compose_routing_entries(gw_app._models_cache)
                return {
                    "online": True,
                    "port": 8046,
                    "tunnel_url": "",
                    "api_key_masked": "sk-wb-te...7890",
                    "default_model": "deepseek-v4.1-flash",
                    "fallback_model": "hy4flash-free",
                    "worker_mode": "sandbox_node",
                    "accounts": [],
                    "models": [m for m in routing["exposed_models"] if m.get("pool") != "codex"],
                    "all_models": routing["exposed_models"],
                    "models_count": len([m for m in routing["exposed_models"] if m.get("pool") != "codex"]),
                    "routes": routing["routes"],
                    "rules": [],
                    "upstream_catalog": routing["upstream_catalog"],
                    "workbuddy_tier_counts": routing["workbuddy_tier_counts"],
                }

            def _sync_reload(cfg_arg):
                gw_app._maybe_reload_cfg(force=True)
                return (True, "")

            with mock.patch.object(pools, "_wb_gateway_status", side_effect=lambda **_kw: _status_from_app()), \
                 mock.patch.object(pools, "_codex_gateway_status", return_value={"online": True, "port": 8047, "models": [], "models_count": 0, "accounts": [], "usable_count": 0}), \
                 mock.patch.object(pools, "_reload_wb_gateway_routes", side_effect=_sync_reload):
                # 1. Override workbuddy_gpt-6-luna -> codex / gpt-6-luna (keeping client name)
                res1 = pools.update_gateway_routes(
                    root,
                    {
                        "action": "save_row",
                        "route_kind": "builtin",
                        "route_key": "workbuddy_gpt-6-luna",
                        "client_model": "workbuddy_gpt-6-luna",
                        "pool": "codex",
                        "upstream_model": "gpt-6-luna",
                        "enabled": True,
                    },
                    wb_dir=wb_dir,
                    codex_dir=cx_dir,
                )
                self.assertTrue(res1["saved"])
                d1 = gw_app._resolve_gateway_route("workbuddy_gpt-6-luna")
                self.assertEqual(d1["action"], "codex")
                self.assertEqual(d1["upstream_model"], "gpt-6-luna")

                # 2. Add custom alias claude-sonnet-4-5 -> workbuddy / deepseek-v4.1-flash
                pools.update_gateway_routes(
                    root,
                    {
                        "action": "save_row",
                        "route_kind": "custom",
                        "client_model": "claude-sonnet-4-5",
                        "pool": "workbuddy",
                        "upstream_model": "deepseek-v4.1-flash",
                        "enabled": True,
                        "note": "alias test",
                    },
                    wb_dir=wb_dir,
                    codex_dir=cx_dir,
                )
                d2 = gw_app._resolve_gateway_route("claude-sonnet-4-5")
                self.assertEqual(d2["action"], "workbuddy")
                self.assertEqual(d2["upstream_model"], "deepseek-v4.1-flash")

                # 3. Duplicate active client_model must fail validation
                with self.assertRaises(ValueError):
                    pools.update_gateway_routes(
                        root,
                        {
                            "action": "save_row",
                            "route_kind": "custom",
                            "client_model": "claude-sonnet-4-5",
                            "pool": "codex",
                            "upstream_model": "gpt-6-luna",
                            "enabled": True,
                        },
                        wb_dir=wb_dir,
                        codex_dir=cx_dir,
                    )

                # 4. Batch remap + batch rename prefix + batch disable
                pools.update_gateway_routes(
                    root,
                    {
                        "action": "batch",
                        "op": "set_target",
                        "pool": "codex",
                        "upstream_model": "gpt-5.6-terra",
                        "items": [
                            {"route_kind": "builtin", "route_key": "workbuddy_grok-4.7"},
                            {"route_kind": "builtin", "route_key": "workbuddy_gemini-3.8-flash"},
                        ],
                    },
                    wb_dir=wb_dir,
                    codex_dir=cx_dir,
                )
                self.assertEqual(gw_app._resolve_gateway_route("workbuddy_grok-4.7")["action"], "codex")
                self.assertEqual(gw_app._resolve_gateway_route("workbuddy_grok-4.7")["upstream_model"], "gpt-5.6-terra")

                pools.update_gateway_routes(
                    root,
                    {
                        "action": "batch",
                        "op": "rename_prefix",
                        "find_prefix": "workbuddy_",
                        "replace_prefix": "custom_",
                        "items": [{"route_kind": "builtin", "route_key": "workbuddy_grok-4.7"}],
                    },
                    wb_dir=wb_dir,
                    codex_dir=cx_dir,
                )
                self.assertEqual(gw_app._resolve_gateway_route("custom_grok-4.7")["upstream_model"], "gpt-5.6-terra")

                pools.update_gateway_routes(
                    root,
                    {
                        "action": "batch",
                        "op": "set_enabled",
                        "enabled": False,
                        "items": [{"route_kind": "builtin", "route_key": "workbuddy_grok-4.7"}],
                    },
                    wb_dir=wb_dir,
                    codex_dir=cx_dir,
                )
                d_dis = gw_app._resolve_gateway_route("custom_grok-4.7")
                self.assertEqual(d_dis["action"], "disabled")
                exposed_ids = {m["id"] for m in gw_app._compose_routing_entries(gw_app._models_cache)["exposed_models"]}
                self.assertNotIn("custom_grok-4.7", exposed_ids)
                self.assertIn("claude-sonnet-4-5", exposed_ids)

                # 4b. set_only_enabled exposes ONLY checked items and disables all others
                pools.update_gateway_routes(
                    root,
                    {
                        "action": "batch",
                        "op": "set_only_enabled",
                        "items": [
                            {"route_kind": "builtin", "route_key": "workbuddy_hy4flash-free"},
                            {"route_kind": "builtin", "route_key": "codex_gpt-6-luna"},
                        ],
                    },
                    wb_dir=wb_dir,
                    codex_dir=cx_dir,
                )
                gw_app._maybe_reload_cfg(force=True)
                exposed_only = {m["id"] for m in gw_app._compose_routing_entries(gw_app._models_cache)["exposed_models"]}
                self.assertEqual(exposed_only, {"workbuddy_hy4flash-free", "codex_gpt-6-luna"})

            # 5. Server POST /api/gateway/routes validation 400 and 200
            hdr = {"Authorization": "Bearer test-ui-pass-123456"}
            with mock.patch.object(pools, "update_gateway_routes", side_effect=ValueError("dup name")):
                bad = await self.client.post("/api/gateway/routes", headers=hdr, json={"action": "save_row"})
                self.assertEqual(bad.status, 400)
            with mock.patch.object(pools, "update_gateway_routes", return_value={"ok": True, "saved": True, "routes": []}):
                good = await self.client.post("/api/gateway/routes", headers=hdr, json={"action": "save_row"})
                self.assertEqual(good.status, 200)

            # 6. Server POST /api/gateway/clients/sync & rename_prefix warning
            with mock.patch.object(pools, "sync_gateway_clients", return_value={"ok": True, "leishen": {"ok": True}, "thinkbook": {"ok": True}}) as m_sync:
                sync_resp = await self.client.post("/api/gateway/clients/sync", headers=hdr, json={})
                self.assertEqual(sync_resp.status, 200)
                sync_body = await sync_resp.json()
                self.assertTrue(sync_body["ok"])
                m_sync.assert_called_once()

            with mock.patch.object(pools, "discover_gateway_clients", return_value={"ok": True, "hosts": [], "clients": [], "catalog_summary": {"enabled_count": 46}}) as m_disc:
                disc_resp = await self.client.get("/api/gateway/clients/discover?include_disabled=1", headers=hdr)
                self.assertEqual(disc_resp.status, 200)
                disc_body = await disc_resp.json()
                self.assertTrue(disc_body["ok"])
                self.assertEqual(disc_body["catalog_summary"]["enabled_count"], 46)
                self.assertTrue(m_disc.call_args.kwargs.get("include_disabled"))

            with mock.patch.object(pools, "sync_gateway_clients", return_value={"ok": True, "results_by_host": {"thinkbook": {"ok": True}}}) as m_sel:
                sel_resp = await self.client.post("/api/gateway/clients/sync", headers=hdr, json={"targets": [{"host_id": "thinkbook", "client_id": "cursor"}], "include_disabled": True})
                self.assertEqual(sel_resp.status, 200)
                sel_body = await sel_resp.json()
                self.assertTrue(sel_body["ok"])
                self.assertEqual(m_sel.call_args.kwargs.get("targets"), [{"host_id": "thinkbook", "client_id": "cursor"}])
                self.assertTrue(m_sel.call_args.kwargs.get("include_disabled"))

    @unittest_run_loop
    async def test_dual_host_account_switching_all_pools_and_cursor_import(self):
        import io
        import sqlite3
        import tarfile
        from unittest import mock

        hdr = {"Authorization": "Bearer test-ui-pass-123456"}
        home_dir = self.root / "_mock_server_home"
        home_dir.mkdir(parents=True, exist_ok=True)
        # Pre-seed server Cursor ItemTable row to prove 51GB-style surgical update preserves existing keys
        cu_db = home_dir / ".config/Cursor/User/globalStorage/state.vscdb"
        cu_db.parent.mkdir(parents=True, exist_ok=True)
        c_init = sqlite3.connect(str(cu_db))
        c_init.execute("CREATE TABLE ItemTable (key TEXT UNIQUE ON CONFLICT REPLACE, value BLOB)")
        c_init.execute("INSERT INTO ItemTable VALUES ('keep.cursor.key', 'intact')")
        c_init.commit()
        c_init.close()
        ag_db = home_dir / ".config/Antigravity/User/globalStorage/state.vscdb"
        ag_db.parent.mkdir(parents=True, exist_ok=True)
        a_init = sqlite3.connect(str(ag_db))
        a_init.execute("CREATE TABLE ItemTable (key TEXT UNIQUE ON CONFLICT REPLACE, value BLOB)")
        a_init.commit()
        a_init.close()

        # Prepare credentials across all pools
        wb_dir = self.root / "bots/workbuddy/homes/acct2/auth"
        wb_dir.mkdir(parents=True, exist_ok=True)
        (wb_dir / "workbuddy-desktop-ai.info").write_text(
            json.dumps({"auth": {"accessToken": "wb-tok-2"}, "account": {"uid": "uid-2", "nickname": "wb2@example.com"}}),
            encoding="utf-8",
        )
        (self.root / "bots/workbuddy/config.json").write_text(
            json.dumps({"accounts": [{"name": "acct2", "email": "wb2@example.com", "enabled": True, "proxy_port": 17992}]}),
            encoding="utf-8",
        )

        cx_dir = self.root / "bots/chatgpt/homes/acct9"
        cx_dir.mkdir(parents=True, exist_ok=True)
        (cx_dir / "auth.json").write_text(
            json.dumps({"auth_mode": "chatgpt", "OPENAI_API_KEY": None, "tokens": {"access_token": "cx-tok-9", "account_id": "org-9"}}),
            encoding="utf-8",
        )
        (self.root / "bots/chatgpt/config.json").write_text(
            json.dumps({"accounts": [{"name": "acct9", "email": "cx9@example.com", "enabled": True, "account_id": "org-9"}]}),
            encoding="utf-8",
        )

        (self.root / "bots/claude/config.json").write_text(
            json.dumps({"accounts": [{"name": "acct2", "user": "alice", "email": "cl2@example.com", "key": "sk-cl-secret-2", "base_url": "https://card.nassaapi.xyz", "model": "deepseek-v4.1-flash", "enabled": True}]}),
            encoding="utf-8",
        )

        ag_home = self.root / "bots/antigravity/homes/acct3/.gemini/antigravity-cli"
        ag_home.mkdir(parents=True, exist_ok=True)
        (ag_home / "antigravity-oauth-token").write_text(
            json.dumps({"auth_method": "oauth", "id_token_email": "ag3@example.com", "token": {"access_token": "ya29.ag3", "refresh_token": "1//ag3", "token_type": "Bearer", "expires_in": 3600}}),
            encoding="utf-8",
        )
        (self.root / "bots/antigravity/config.json").write_text(
            json.dumps({"accounts": [{"name": "acct3", "email": "ag3@example.com", "enabled": True}]}),
            encoding="utf-8",
        )

        web_prof = self.root / "bots/chatgpt-web/profiles/acct2"
        web_prof.mkdir(parents=True, exist_ok=True)
        (web_prof / "storage_state.json").write_text(
            json.dumps({"cookies": [{"name": "__Secure-next-auth.session-token", "value": "web-tok-2", "domain": ".chatgpt.com", "path": "/"}], "origins": []}),
            encoding="utf-8",
        )
        (self.root / "bots/chatgpt-web/config.json").write_text(
            json.dumps({"accounts": [{"name": "acct2", "email": "cw2@example.com", "enabled": True}]}),
            encoding="utf-8",
        )

        hc = pools._load_host_companion()
        self.assertIsNotNone(hc)
        with mock.patch("pathlib.Path.home", return_value=home_dir), mock.patch.dict(
            os.environ,
            {
                "CODEX_HOME": str(home_dir / ".codex"),
                "CLAUDE_CONFIG_DIR": str(home_dir / ".claude"),
                "XDG_CONFIG_HOME": str(home_dir / ".config"),
                "XDG_DATA_HOME": str(home_dir / ".local/share"),
            },
        ), mock.patch.object(hc, "_find_matching_pids", return_value=([], [])):
            # 1. Import Cursor account + inspect merged cursor pool (keeps acp_projects)
            r_imp = await self.client.post(
                "/api/pools/cursor/import-session",
                headers=hdr,
                json={"email": "cu1@outlook.com", "info_json": {"accessToken": "cu-acc-1", "refreshToken": "cu-ref-1", "membership_type": "ultra"}},
            )
            self.assertEqual(r_imp.status, 200)
            imp_j = await r_imp.json()
            cu_slot = imp_j["account"]

            r_cu_pool = await self.client.get("/api/pools/cursor", headers=hdr)
            self.assertEqual(r_cu_pool.status, 200)
            cu_pool_j = await r_cu_pool.json()
            self.assertTrue(any(a["name"] == cu_slot for a in cu_pool_j["accounts"]))
            self.assertTrue(len(cu_pool_j["extra"]["acp_projects"]) >= 1)

            # 2. Switch ALL pools onto SERVER target
            for p_name, a_name in (
                ("workbuddy", "acct2"),
                ("chatgpt", "acct9"),
                ("claude", "acct2"),
                ("antigravity", "acct3"),
                ("cursor", cu_slot),
                ("chatgpt-web", "acct2"),
            ):
                sw = await self.client.post(
                    f"/api/pools/{p_name}/account/{a_name}/switch",
                    headers=hdr,
                    json={"target": "server", "surface": "both", "restart": False},
                )
                self.assertEqual(sw.status, 200, f"failed server switch on {p_name}/{a_name}")
                sw_j = await sw.json()
                self.assertTrue(sw_j["ok"])

            # Verify files on mock server home were written cleanly and non-auth DB keys survived
            self.assertTrue((home_dir / ".codex/auth.json").is_file())
            self.assertTrue((home_dir / ".claude/settings.json").is_file())
            self.assertTrue((home_dir / ".gemini/antigravity-cli/antigravity-oauth-token").is_file())
            self.assertTrue((home_dir / ".config/cursor/auth.json").is_file())
            c_chk = sqlite3.connect(str(cu_db))
            cu_rows = dict(c_chk.execute("SELECT key, value FROM ItemTable").fetchall())
            c_chk.close()
            self.assertEqual(cu_rows["keep.cursor.key"], "intact")
            self.assertEqual(cu_rows["cursorAuth/cachedEmail"], "cu1@outlook.com")

            # 3. GET /api/pools/active-targets reflects all switched active accounts
            at_res = await self.client.get("/api/pools/active-targets", headers=hdr)
            self.assertEqual(at_res.status, 200)
            at_j = await at_res.json()
            self.assertEqual(at_j["apps"]["antigravity"]["email"], "ag3@example.com")
            self.assertEqual(at_j["apps"]["cursor"]["email"], "cu1@outlook.com")
            self.assertEqual(at_j["targets"]["chatgpt-web"]["active_account"], "acct2")

            # 4. Client bundle mode + WorkBuddy desktop_exclusive lock + ThinkBook DSH relay
            cli_sw = await self.client.post(
                "/api/pools/chatgpt-web/account/acct2/switch",
                headers=hdr,
                json={"target": "client", "open_tab": True},
            )
            self.assertEqual(cli_sw.status, 200)
            cli_j = await cli_sw.json()
            self.assertEqual(cli_j["mode"], "client_bundle")
            self.assertEqual(cli_j["bundle"]["cookies"][0]["value"], "web-tok-2")

            wb_cli = await self.client.post(
                "/api/pools/workbuddy/account/acct2/switch",
                headers=hdr,
                json={"target": "client", "desktop_exclusive": True, "desktop_host": "ThinkBook-Unit"},
            )
            self.assertEqual(wb_cli.status, 200)
            wb_j = await wb_cli.json()
            self.assertTrue(wb_j["desktop_exclusive"])
            self.assertEqual(wb_j["bundle"]["proxy_port"], 17992)

            with mock.patch("server.host_bridge.dsh_thinkbook_apply_switch", return_value={"ok": True, "app": "cursor", "hostname": "ThinkBook"}) as m_dsh:
                dsh_sw = await self.client.post(
                    f"/api/pools/cursor/account/{cu_slot}/switch",
                    headers=hdr,
                    json={"target": "thinkbook_dsh"},
                )
                self.assertEqual(dsh_sw.status, 200)
                self.assertEqual(m_dsh.call_args[0][0]["email"], "cu1@outlook.com")

    @unittest_run_loop
    async def test_all_9_pools_add_parse_and_keepalive_persistence(self):
        from unittest import mock
        import cred_lookup

        hdr = {"Authorization": "Bearer test-ui-pass-123456"}

        # Ensure all 9 pool config roots exist in mock workspace
        for p_name in (
            "gemini-web", "deepseek-web", "google-web",
        ):
            pdir = self.root / "bots" / p_name
            (pdir / "state").mkdir(parents=True, exist_ok=True)
            (pdir / "config.json").write_text(json.dumps({"accounts": []}), encoding="utf-8")
            (pdir / "state/accounts-status.json").write_text(json.dumps({"accounts": {}}), encoding="utf-8")
        (self.root / "bots/chatgpt/config.json").write_text(json.dumps({"accounts": []}), encoding="utf-8")
        (self.root / "bots/chatgpt/state").mkdir(parents=True, exist_ok=True)
        (self.root / "bots/chatgpt/state/accounts-status.json").write_text(json.dumps({"accounts": {}}), encoding="utf-8")
        (self.root / "mcp-bridge/state-deepseek").mkdir(parents=True, exist_ok=True)

        # 1. Quick-line parser handles Google 5-part, Cursor 3-part, and Cursor SessionToken
        r_p1 = await self.client.post(
            "/api/pools/parse-account-line",
            headers=hdr,
            json={"line": "gnew1@gmail.com----GPass!99----JBSWY3DPEHPK3PXP----rec1@outlook.com----+14155550123"},
        )
        self.assertEqual(r_p1.status, 200)
        p1 = (await r_p1.json())["parsed"]
        self.assertEqual(p1["email"], "gnew1@gmail.com")
        self.assertEqual(p1["password"], "GPass!99")
        self.assertEqual(p1["totp_secret"], "JBSWY3DPEHPK3PXP")
        self.assertEqual(p1["recovery_email"], "rec1@outlook.com")
        self.assertEqual(p1["recovery_sms"], "+14155550123")

        r_p2 = await self.client.post(
            "/api/pools/parse-account-line",
            headers=hdr,
            json={"line": "cuauto@outlook.com----MailPw88----CursorPw99"},
        )
        p2 = (await r_p2.json())["parsed"]
        self.assertEqual(p2["email"], "cuauto@outlook.com")
        self.assertEqual(p2["email_password"], "MailPw88")
        self.assertEqual(p2["cursor_password"], "CursorPw99")

        # 2. Add across ALL 9 pools and check cred persistence + non-leakage
        # 2a. Claude API Key + duplicate key warning
        r_cl = await self.client.post(
            "/api/pools/claude/accounts",
            headers=hdr,
            json={
                "name": "cl_dup",
                "user": "tester",
                "api_key": ("sk-secret-" + "value-12345678"),
                "base_url": "https://relay.example.com",
                "model": "claude-sonnet-4-6",
            },
        )
        self.assertEqual(r_cl.status, 200)
        cl_j = await r_cl.json()
        self.assertEqual(cl_j["account"], "cl_dup")
        self.assertTrue(any("共享相同 API Key" in w for w in cl_j["warnings"]))

        # 2b. Cursor via WorkosCursorSessionToken -> creates both accounts/ and XDG homes/
        cur_sess = "user_01TESTABC::eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ1c2VyXzAxVEVTVEFCQyJ9.sig"
        r_cu = await self.client.post(
            "/api/pools/cursor/accounts",
            headers=hdr,
            json={"email": "curtok@outlook.com", "session_token": cur_sess},
        )
        self.assertEqual(r_cu.status, 200)
        cu_j = await r_cu.json()
        cu_slot = cu_j["account"]
        self.assertTrue((self.root / f"bots/cursor/accounts/{cu_slot}/auth.json").is_file())
        self.assertTrue((self.root / f"bots/cursor/homes/{cu_slot}/cursor/auth.json").is_file())
        self.assertTrue((self.root / f"bots/cursor/homes/{cu_slot}/cursor/meta.json").is_file())
        xdg_auth = json.loads((self.root / f"bots/cursor/homes/{cu_slot}/cursor/auth.json").read_text())
        self.assertTrue(xdg_auth["accessToken"].startswith("eyJhbGciOiJIUzI1NiJ9"))

        # Verify solo.list_solo_accounts surfaces pooled cursor accounts
        bots_doc = json.loads((self.root / "bots.json").read_text(encoding="utf-8"))
        bots_doc.append({"name": "cursor", "backend": "cursor", "display": "Cursor"})
        (self.root / "bots.json").write_text(json.dumps(bots_doc), encoding="utf-8")
        cu_solo = solo.list_solo_accounts(self.root, "cursor")
        self.assertTrue(any(a["name"] == cu_slot for a in cu_solo))

        # 2c. ChatGPT -> golden config.toml + .sandbox_migration created in homes/<slot>
        r_cg = await self.client.post(
            "/api/pools/chatgpt/accounts",
            headers=hdr,
            json={"quick_line": "cgnew@gmail.com----CgSecret!1----JBSWY3DPEHPK3PXP"},
        )
        self.assertEqual(r_cg.status, 200)
        cg_acct = (await r_cg.json())["account"]
        self.assertTrue((self.root / f"bots/chatgpt/homes/{cg_acct}/config.toml").is_file())
        self.assertTrue((self.root / f"bots/chatgpt/homes/{cg_acct}/.sandbox_migration").is_file())
        loaded_cg = cred_lookup.load_credentials_for_account(self.root, pool="chatgpt", acct=cg_acct)
        self.assertEqual(loaded_cg["password"], "CgSecret!1")
        self.assertEqual(loaded_cg["totp_secret"], "JBSWY3DPEHPK3PXP")

        # 2d. WorkBuddy / Antigravity / all 4 web pools with credential persistence
        for wp in ("workbuddy", "antigravity", "chatgpt-web", "gemini-web", "deepseek-web", "google-web"):
            r_w = await self.client.post(
                f"/api/pools/{wp}/accounts",
                headers=hdr,
                json={
                    "email": f"{wp.replace('-', '')}_new@gmail.com",
                    "password": f"Pw_{wp}_99",
                    "totp_secret": "JBSWY3DPEHPK3PXP",
                },
            )
            self.assertEqual(r_w.status, 200, f"failed add on {wp}")
            rj = await r_w.json()
            self.assertTrue(rj["creds_saved"])
            self.assertTrue(rj["login_supported"])
            self.assertNotIn("Pw_", json.dumps(rj))

        # Verify secret redaction in relogin audit log
        audit_txt = (self.root / "state/ui_relogin_audit.jsonl").read_text(encoding="utf-8")
        self.assertNotIn("GPass!99", audit_txt)
        self.assertNotIn("CgSecret!1", audit_txt)
        self.assertNotIn("Pw_workbuddy_99", audit_txt)

        # 3. Web pool relogin completion clears mcp-bridge cooldown automatically
        (self.root / "mcp-bridge/state-deepseek/cooldowns.json").write_text(
            json.dumps({"deepseekweb_new": {"until": time.time() + 600, "reason": "logged_out"}}),
            encoding="utf-8",
        )
        class _FakeProc:
            def __init__(self, lines, rc=0):
                self._lines = [l.encode("utf-8") for l in lines]
                self._rc = rc
                self.stdout = self
            async def readline(self):
                return self._lines.pop(0) if self._lines else b""
            async def wait(self):
                return self._rc
        async def fake_ok_spawn(cmd, cwd, env):
            return _FakeProc(["login verified OK\n"], rc=0)

        # Resolve commands work across claude / cursor / deepseek-web / google-web / antigravity
        for check_pool, check_acct in (
            ("claude", "cl_dup"),
            ("cursor", cu_slot),
            ("chatgpt", cg_acct),
            ("antigravity", "acct1"),
            ("gemini-web", "geminiweb_new"),
            ("deepseek-web", "deepseekweb_new"),
            ("google-web", "googleweb_new"),
        ):
            cmd, _, _ = pools.resolve_relogin_command(self.root, check_pool, check_acct, mode="auto")
            self.assertTrue(len(cmd) >= 2)

        pools.reset_relogin_jobs()
        with mock.patch.object(pools, "_spawn_relogin_process", side_effect=fake_ok_spawn):
            rl = await self.client.post(
                "/api/pools/deepseek-web/account/deepseekweb_new/login",
                headers=hdr,
                json={"mode": "auto"},
            )
            self.assertEqual(rl.status, 200)
            jid = (await rl.json())["job"]["job_id"]
            for _ in range(30):
                st_r = await self.client.get(f"/api/pools/deepseek-web/relogin/{jid}", headers=hdr)
                jb = (await st_r.json())["job"]
                if jb["status"] != "running":
                    break
                await asyncio.sleep(0.02)
            self.assertEqual(jb["status"], "succeeded")
        cds_after = json.loads((self.root / "mcp-bridge/state-deepseek/cooldowns.json").read_text())
        self.assertNotIn("deepseekweb_new", cds_after)

        # 4. Verify standalone cursor pool/accounts CLI works against same isolated layout
        import shutil as _shutil
        ui_scripts = Path(__file__).resolve().parent.parent / "bot_scripts"
        cu_dir = self.root / "bots/cursor"
        _shutil.copy2(ui_scripts / "cursor_pool.py", cu_dir / "pool.py")
        _shutil.copy2(ui_scripts / "cursor_accounts.py", cu_dir / "accounts.py")
        proc_st = subprocess.run(
            [sys.executable, str(cu_dir / "accounts.py"), "status"],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc_st.returncode, 0, proc_st.stderr)
        self.assertIn(cu_slot, proc_st.stdout)
        proc_use = subprocess.run(
            [sys.executable, str(cu_dir / "accounts.py"), "use", cu_slot],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc_use.returncode, 0, proc_use.stderr)
        self.assertEqual(json.loads((cu_dir / "config.json").read_text())["active"], cu_slot)

    async def test_chatgpt_web_sync_from_gmails_and_login_helpers(self):
        import importlib.util
        import re as _re
        import pools_helper as pools

        hdr = {"Authorization": "Bearer test-ui-pass-123456"}

        # Seed email credentials directory with Gmail (dotted + googlemail), Outlook, and iCloud
        (self.root / "state/ui_credentials.json").write_text(json.dumps({
            "accounts": {
                "newone@gmail.com": {"raw_email": "new.one@gmail.com", "password": "Pw1", "totp_secret": "JBSWY3DPEHPK3PXP"},
                "alreadycw@gmail.com": {"raw_email": "alreadycw@googlemail.com", "password": "Pw2"},
                "verylong_gmail_account_prefix_1234567890@gmail.com": {"raw_email": "verylong_gmail_account_prefix_1234567890@gmail.com", "password": "Pw3"},
                "outlookuser@outlook.com": {"raw_email": "outlookuser@outlook.com", "password": "PwO"},
                "iclouduser@icloud.com": {"raw_email": "iclouduser@icloud.com", "password": "PwI"},
            }
        }), encoding="utf-8")

        # Existing chatgpt-web has cw@gmail.com (acct13) and alreadycw@googlemail.com (acct12)
        (self.root / "bots/chatgpt-web/config.json").write_text(json.dumps({
            "accounts": [
                {"name": "acct13", "enabled": True, "email": "cw@gmail.com"},
                {"name": "acct12", "enabled": True, "email": "alreadycw@googlemail.com"},
            ]
        }), encoding="utf-8")
        # Existing cookie on acct13 must never be overwritten
        (self.root / "bots/chatgpt-web/profiles/acct13/Default").mkdir(parents=True, exist_ok=True)
        (self.root / "bots/chatgpt-web/profiles/acct13/Default/Cookies").write_bytes(b"existing-chatgpt-cookie")

        # Healthy gemini-web profile for new.one@gmail.com
        (self.root / "bots/gemini-web/config.json").write_text(json.dumps({
            "accounts": [
                {"name": "acct4", "enabled": True, "email": "gw@gmail.com"},
                {"name": "acct_gm", "enabled": True, "email": "new.one@gmail.com"},
            ]
        }), encoding="utf-8")
        (self.root / "bots/gemini-web/state/accounts-status.json").write_text(json.dumps({
            "accounts": {"acct_gm": {"state": "ok", "until": 0}},
        }), encoding="utf-8")
        (self.root / "bots/gemini-web/profiles/acct_gm/Default").mkdir(parents=True, exist_ok=True)
        (self.root / "bots/gemini-web/profiles/acct_gm/Default/Cookies").write_bytes(b"google-sso-cookie-bytes")

        # 1. Sync Gmail accounts into chatgpt-web
        r_sync = await self.client.post("/api/pools/chatgpt-web/sync-from-emails", headers=hdr, json={"clone_profiles": True})
        self.assertEqual(r_sync.status, 200)
        res = await r_sync.json()
        self.assertTrue(res["ok"])
        # Expected new Gmails: gw@gmail.com (from gemini-web), new.one@gmail.com, verylong..., a1@gmail.com, wb@gmail.com (not outlook/icloud, not duplicate alreadycw/cw)
        self.assertGreaterEqual(res["added"], 3)
        self.assertEqual(res["existing"], 2)
        self.assertGreaterEqual(res["cloned_profiles"], 1)

        cg_cfg = json.loads((self.root / "bots/chatgpt-web/config.json").read_text(encoding="utf-8"))
        names = [a["name"] for a in cg_cfg["accounts"]]
        emails_low = [str(a.get("email") or "").lower() for a in cg_cfg["accounts"]]
        self.assertNotIn("outlookuser@outlook.com", emails_low)
        self.assertNotIn("iclouduser@icloud.com", emails_low)
        self.assertEqual(sum(1 for e in emails_low if "alreadycw@" in e), 1)
        for nm in names:
            self.assertRegex(nm, _re.compile(r"^[a-z0-9][a-z0-9_-]{0,30}$"))

        # Existing acct13 cookie preserved
        self.assertEqual((self.root / "bots/chatgpt-web/profiles/acct13/Default/Cookies").read_bytes(), b"existing-chatgpt-cookie")

        # Cloned Google SSO profile for new.one@gmail.com
        new_one_slot = next(a["name"] for a in cg_cfg["accounts"] if a.get("email") == "new.one@gmail.com")
        self.assertEqual(
            (self.root / f"bots/chatgpt-web/profiles/{new_one_slot}/Default/Cookies").read_bytes(),
            b"google-sso-cookie-bytes",
        )
        self.assertEqual(
            (self.root / f"bots/chatgpt-web/profiles/{new_one_slot}.email").read_text(encoding="utf-8").strip(),
            "new.one@gmail.com",
        )

        # 2. Idempotent second sync adds 0
        r_sync2 = await self.client.post("/api/pools/chatgpt-web/sync-from-emails", headers=hdr, json={"clone_profiles": True})
        self.assertEqual(r_sync2.status, 200)
        res2 = await r_sync2.json()
        self.assertEqual(res2["added"], 0)

        # 3. Relogin command works even when email is absent in config.json + error classifications
        (self.root / "bots/chatgpt-web/login_google.py").write_text("# mock\n", encoding="utf-8")
        (self.root / "bots/chatgpt-web/login.sh").write_text("#!/bin/bash\n", encoding="utf-8")
        cg_cfg["accounts"].append({"name": "noemail_slot", "enabled": True})
        (self.root / "bots/chatgpt-web/config.json").write_text(json.dumps(cg_cfg), encoding="utf-8")
        cmd_auto, _, _ = pools.resolve_relogin_command(self.root, "chatgpt-web", "noemail_slot", mode="auto")
        self.assertIn("login_google.py", " ".join(cmd_auto))
        cmd_int, _, _ = pools.resolve_relogin_command(self.root, "chatgpt-web", new_one_slot, mode="interactive")
        self.assertIn("login.sh", " ".join(cmd_int))
        self.assertIn("new.one@gmail.com", cmd_int)

        self.assertEqual(pools.classify_login_error("wrong password or Google account not found")["error_code"], "wrong_password")
        self.assertEqual(pools.classify_login_error("auth.openai.com/about-you requires manual")["error_code"], "about_you_required")
        self.assertEqual(pools.classify_login_error("needs_human_verification: Cloudflare / reCAPTCHA")["error_code"], "recaptcha_challenge")

        # 4. Verify chatgpt_web_auto_login helpers offline (credential resolution & Google cookie discovery)
        lg_path = Path(__file__).resolve().parent.parent / "bot_scripts/chatgpt_web_auto_login.py"
        (self.root / "bots/chatgpt-web/gpool.py").write_text("def load_config(): return {}\n", encoding="utf-8")
        (self.root / "bots/chatgpt-web/web.py").write_text(
            "import re\nLOGGED_OUT_BODY=re.compile(r'Log in')\nRESP=[]\nSTOP=[]\nSNAP_JS=''\n"
            "def chrome_path(): return ''\ndef classify(s, has_input=True): return 'ok'\ndef _safe_clean_singleton(p): pass\n",
            encoding="utf-8",
        )
        import shutil as _sh
        (self.root / "bots/shared").mkdir(parents=True, exist_ok=True)
        _sh.copy2(Path(__file__).resolve().parent.parent / "cred_lookup.py", self.root / "bots/shared/cred_lookup.py")
        _sh.copy2(lg_path, self.root / "bots/chatgpt-web/login_google_mod.py")
        spec = importlib.util.spec_from_file_location("test_chatgpt_lg", str(self.root / "bots/chatgpt-web/login_google_mod.py"))
        mod = importlib.util.module_from_spec(spec)
        assert spec and spec.loader
        spec.loader.exec_module(mod)
        resolved = mod.resolve_credentials(new_one_slot, "new.one@gmail.com", root=self.root)
        self.assertEqual(resolved["password"], "Pw1")
        self.assertEqual(len(mod.compute_totp(resolved["totp_secret"])), 6)
        srcs = mod._discover_google_cookie_sources("new.one@gmail.com", "Default", root=self.root)
        self.assertTrue(any(lbl == "gemini-web/acct_gm" for lbl, _ in srcs))


    @unittest_run_loop
    async def test_import_sealed_gmails_http_handoff_and_cancel(self):
        import asyncio as _asyncio
        hdr = {"Authorization": "Bearer test-ui-pass-123456"}
        def _fake_imp(_root, pool, **kw):
            cb = kw.get("handoff_cb")
            ev = kw.get("cancel_event")
            if cb:
                cb({
                    "waiting_human": True,
                    "handoff_phase": "waiting_human",
                    "target": "recovery",
                    "display": ":98",
                    "account": "acct2",
                    "email": "u2@gmail.com",
                    "reason": "Google SSO 触发 hCaptcha",
                })
            for _ in range(40):
                if ev and ev.is_set():
                    break
                time.sleep(0.03)
            if cb:
                cb({"waiting_human": False, "handoff_phase": "done"})
            return {"ok": True, "pool": pool, "processed_count": 1, "ok_count": 0, "failed_count": 1, "results": [{"slot": "acct2", "email": "u2@gmail.com", "ok": False, "state": "cancelled", "detail": "cancelled"}]}

        with mock.patch.object(pools, "import_sealed_gmails_to_pool", side_effect=_fake_imp):
            sr = await self.client.post("/api/pools/deepseek-web/import-sealed-gmails", headers=hdr, json={"accounts": ["acct2"], "interactive_handoff": True, "async_job": True})
            self.assertEqual(sr.status, 200)
            jid = (await sr.json())["job"]["job_id"]
            j = None
            for _ in range(30):
                await _asyncio.sleep(0.04)
                gr = await self.client.get(f"/api/pools/deepseek-web/import-sealed-gmails/{jid}", headers=hdr)
                j = (await gr.json())["job"]
                if j.get("handoff_required"):
                    break
            self.assertTrue(j and j["handoff_required"])
            self.assertEqual(j["handoff_account"], "acct2")
            cr = await self.client.post(f"/api/pools/deepseek-web/import-sealed-gmails/{jid}/cancel", headers=hdr, json={})
            self.assertEqual(cr.status, 200)
            for _ in range(30):
                await _asyncio.sleep(0.04)
                gr2 = await self.client.get(f"/api/pools/deepseek-web/import-sealed-gmails/{jid}", headers=hdr)
                j2 = (await gr2.json())["job"]
                if j2["status"] != "running":
                    break
            self.assertEqual(j2["status"], "cancelled")
            self.assertFalse(j2["handoff_required"])


    @unittest_run_loop
    async def test_import_sealed_gmails_failed_items_and_challenge_screenshot_endpoint(self):
        import asyncio as _asyncio
        hdr = {"Authorization": "Bearer test-ui-pass-123456"}
        shot_file = Path("/tmp/ut_acct1_deepseek_challenge.png")
        shot_file.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 16)
        try:
            def _fake_imp(_root, pool, **kw):
                item_cb = kw.get("item_cb")
                prog_cb = kw.get("progress_cb")
                row = {
                    "slot": "acct1",
                    "email": "u1@gmail.com",
                    "ok": False,
                    "state": "needs_human_verification",
                    "detail": f"Google SSO 触发 hCaptcha (screenshot={shot_file})",
                    "challenge_screenshot": str(shot_file),
                    "proxy_port": 17904,
                }
                if callable(item_cb):
                    item_cb(row)
                if callable(prog_cb):
                    prog_cb(1, 1, False, "acct1")
                return {"ok": True, "pool": pool, "processed_count": 1, "ok_count": 0, "failed_count": 1, "results": [row]}

            with mock.patch.object(pools, "import_sealed_gmails_to_pool", side_effect=_fake_imp):
                sr = await self.client.post("/api/pools/deepseek-web/import-sealed-gmails", headers=hdr, json={"accounts": ["acct1"], "async_job": True})
                self.assertEqual(sr.status, 200)
                jid = (await sr.json())["job"]["job_id"]
                j = None
                for _ in range(30):
                    await _asyncio.sleep(0.03)
                    gr = await self.client.get(f"/api/pools/deepseek-web/import-sealed-gmails/{jid}", headers=hdr)
                    j = (await gr.json())["job"]
                    if j["status"] != "running":
                        break
                self.assertIsNotNone(j)
                self.assertEqual(j["ok_count"], 0)
                self.assertEqual(j["failed_count"], 1)
                self.assertEqual(j["error_count"], 1)
                self.assertTrue(j["error"])
                self.assertEqual(len(j["failed_items"]), 1)
                self.assertEqual(j["failed_items"][0]["challenge_screenshot"], str(shot_file))

            # Allowed challenge PNG returns 200; arbitrary paths are rejected with 403
            r_ok = await self.client.get(f"/api/pools/challenge-screenshot?path={shot_file}", headers=hdr)
            self.assertEqual(r_ok.status, 200)
            r_bad = await self.client.get("/api/pools/challenge-screenshot?path=/etc/passwd", headers=hdr)
            self.assertEqual(r_bad.status, 403)
        finally:
            shot_file.unlink(missing_ok=True)

    @unittest_run_loop
    async def test_recovery_handoff_status_and_preempt_http_api(self):
        import asyncio as _asyncio
        import threading as _threading
        pools.reset_recovery_handoff_coordinator(max_slots=1)
        hdr = {"Authorization": "Bearer test-ui-pass-123456"}
        order = []
        holder_entered = _threading.Event()
        release_third = _threading.Event()

        def _holder_worker():
            # Simulate job_a holding :98, yielding on preempt, and re-queueing cleanly
            requeued = False
            while True:
                with pools.acquire_recovery_handoff_slot(
                    job_id="job-a",
                    job_kind="import_sealed_gmails",
                    pool="chatgpt-web",
                    account="acct_front",
                    email="front@gmail.com",
                    reason="等待 Cloudflare 过盾",
                    requeued=requeued,
                ) as ctx:
                    order.append("a_enter" if not requeued else "a_reenter")
                    ctx.update(handoff_phase="waiting_human")
                    if not requeued:
                        holder_entered.set()
                        ctx.preempt_event.wait(timeout=4.0)
                        if ctx.preempt_event.is_set():
                            order.append("a_yield")
                            requeued = True
                            continue
                    else:
                        order.append("a_done")
                    break

        t_a = _threading.Thread(target=_holder_worker, daemon=True)
        t_a.start()
        self.assertTrue(holder_entered.wait(timeout=2.0))

        waiter_b_entered = _threading.Event()
        waiter_c_entered = _threading.Event()

        def _waiter(jid, acct, ev):
            with pools.acquire_recovery_handoff_slot(
                job_id=jid,
                job_kind="relogin",
                pool="chatgpt-web",
                account=acct,
                email=f"{acct}@gmail.com",
                reason="等待排队",
                on_wait=lambda: ev.set(),
            ):
                order.append(f"{jid}_run")
                if jid == "job-c":
                    release_third.wait(timeout=2.0)

        t_b = _threading.Thread(target=_waiter, args=("job-b", "acct_b", waiter_b_entered), daemon=True)
        t_b.start()
        self.assertTrue(waiter_b_entered.wait(timeout=2.0))
        await _asyncio.sleep(0.05)

        t_c = _threading.Thread(target=_waiter, args=("job-c", "acct_c", waiter_c_entered), daemon=True)
        t_c.start()
        self.assertTrue(waiter_c_entered.wait(timeout=2.0))
        await _asyncio.sleep(0.05)

        # 1. Status endpoint exposes holder identity + full ordered queue + my_position
        st_resp = await self.client.get("/api/pools/recovery-handoff/status?job_id=job-c", headers=hdr)
        self.assertEqual(st_resp.status, 200)
        st_data = await st_resp.json()
        self.assertEqual(st_data["holder"]["account"], "acct_front")
        self.assertEqual(st_data["holder"]["email"], "front@gmail.com")
        self.assertEqual(st_data["holder"]["job_kind_label"], "导入固化 Gmail")
        self.assertEqual(st_data["my_position"], 2)
        self.assertEqual([q["job_id"] for q in st_data["queue"]], ["job-b", "job-c"])

        # 2. Invalid mode -> 400
        bad_resp = await self.client.post("/api/pools/recovery-handoff/preempt", headers=hdr, json={"job_id": "job-c", "mode": "bogus"})
        self.assertEqual(bad_resp.status, 400)

        # 3. job-c preempts job-a and jumps ahead of job-b
        pr_resp = await self.client.post("/api/pools/recovery-handoff/preempt", headers=hdr, json={"job_id": "job-c", "mode": "preempt"})
        self.assertEqual(pr_resp.status, 200)
        pr_data = await pr_resp.json()
        self.assertTrue(pr_data["promoted"])
        self.assertEqual(pr_data["holder"]["account"], "acct_front")

        # Give job-c a moment to acquire :98 while holding release_third
        await _asyncio.sleep(0.15)
        st_mid = await (await self.client.get("/api/pools/recovery-handoff/status?job_id=job-c", headers=hdr)).json()
        self.assertEqual(st_mid["holder"]["job_id"], "job-c")
        self.assertEqual(st_mid["my_position"], 0)
        release_third.set()

        for thr in (t_c, t_b, t_a):
            thr.join(timeout=4.0)
        # job-c MUST run right after job-a yields, BEFORE job-b, and job-a re-enters cleanly!
        self.assertEqual(order, ["a_enter", "a_yield", "job-c_run", "job-b_run", "a_reenter", "a_done"])
        pools.reset_recovery_handoff_coordinator()
    @unittest_run_loop
    async def test_gemini_web_relogin_verify_dsh_and_authuser_reset(self):
        import os as _os
        import pools_helper as pools
        import host_bridge_helper as hb

        hdr = {"Authorization": "Bearer test-ui-pass-123456"}
        gw_dir = self.root / "bots/gemini-web"
        (gw_dir / "profiles/acct3/Default").mkdir(parents=True, exist_ok=True)
        (gw_dir / "profiles/acct3/Default/Cookies").write_bytes(b"stale-dirty-cookies")
        (gw_dir / "profiles/acct3.authuser").write_text("3\n", encoding="utf-8")
        (gw_dir / "profiles/acct3.chrome").write_text("Chrome 99\n", encoding="utf-8")
        (gw_dir / "auto_login_google.py").write_text("# mock\n", encoding="utf-8")
        (gw_dir / "login.sh").write_text("#!/bin/bash\n", encoding="utf-8")
        (gw_dir / "config.json").write_text(json.dumps({
            "accounts": [{"name": "acct3", "email": "demoacct01@gmail.com", "enabled": True}]
        }), encoding="utf-8")
        (gw_dir / "state").mkdir(parents=True, exist_ok=True)
        (gw_dir / "state/accounts-status.json").write_text(json.dumps({"accounts": {
            "acct3": {"state": "ok", "until": 0, "detail": "old", "last_ok": 1700000000}
        }}), encoding="utf-8")
        bridge_dir = self.root / "mcp-bridge/state-gemini"
        bridge_dir.mkdir(parents=True, exist_ok=True)
        (bridge_dir / "cooldowns.json").write_text(json.dumps({"acct3": {"until": 9999999999, "state": "logged_out"}}), encoding="utf-8")

        cmd_int, _, _ = pools.resolve_relogin_command(self.root, "gemini-web", "acct3", mode="interactive")
        self.assertIn("login.sh", " ".join(cmd_int))
        self.assertIn("demoacct01@gmail.com", cmd_int)
        cmd_auto, _, _ = pools.resolve_relogin_command(self.root, "gemini-web", "acct3", mode="auto")
        self.assertIn("auto_login_google.py", " ".join(cmd_auto))
        self.assertIn("demoacct01@gmail.com", cmd_auto)
        cls_miss = pools.classify_login_error("missing_password for acct3")
        self.assertEqual(cls_miss["error_code"], "manual_login_required")
        self.assertEqual(cls_miss["recommended_action"], "interactive_login")

        cookie_arr = [{"name": "__Secure-1PSID", "value": "tok1", "domain": ".google.com", "sameSite": "None"}]
        with mock.patch.dict(_os.environ, {"AGUI_FORCE_COOKIE_INJECT": "1", "AGUI_FORCE_SESSION_VERIFY": "1"}), \
             mock.patch.object(pools, "_inject_cookies_into_persistent_profile", return_value=(True, "injected 1 cookies")), \
             mock.patch.object(pools, "_verify_imported_web_session", return_value=(False, "logged_out", "signin=1")):
            r_fail = await self.client.post("/api/pools/gemini-web/import-session", headers=hdr, json={
                "account": "acct3",
                "email": "demoacct01@gmail.com",
                "info_json": cookie_arr,
            })
            self.assertEqual(r_fail.status, 200)
            d_fail = await r_fail.json()
            self.assertTrue(d_fail["ok"])
            self.assertIs(d_fail["verified"], False)
            self.assertEqual(d_fail["state"], "logged_out")

        self.assertEqual((gw_dir / "profiles/acct3.authuser").read_text(encoding="utf-8").strip(), "0")
        self.assertFalse((gw_dir / "profiles/acct3.chrome").exists())
        self.assertFalse((gw_dir / "profiles/acct3/Default/Cookies").exists())
        st_fail = json.loads((gw_dir / "state/accounts-status.json").read_text(encoding="utf-8"))["accounts"]["acct3"]
        self.assertEqual(st_fail["state"], "logged_out")
        self.assertEqual(st_fail["until"], 0)
        self.assertNotIn("manual reset via UI", st_fail["detail"])
        self.assertNotIn("acct3", json.loads((bridge_dir / "cooldowns.json").read_text(encoding="utf-8")))

        with mock.patch.dict(_os.environ, {"AGUI_FORCE_COOKIE_INJECT": "1", "AGUI_FORCE_SESSION_VERIFY": "1"}), \
             mock.patch.object(pools, "_inject_cookies_into_persistent_profile", return_value=(True, "injected 1 cookies")), \
             mock.patch.object(pools, "_verify_imported_web_session", return_value=(True, "ok", "checked")):
            r_ok = await self.client.post("/api/pools/gemini-web/import-session", headers=hdr, json={
                "account": "acct3",
                "email": "demoacct01@gmail.com",
                "info_json": cookie_arr,
            })
            self.assertEqual(r_ok.status, 200)
            d_ok = await r_ok.json()
            self.assertIs(d_ok["verified"], True)
            self.assertEqual(d_ok["state"], "ok")
        st_ok = json.loads((gw_dir / "state/accounts-status.json").read_text(encoding="utf-8"))["accounts"]["acct3"]
        self.assertEqual(st_ok["state"], "ok")
        self.assertIn("verified", st_ok["detail"])

        with mock.patch.object(hb, "dsh_thinkbook_web_login_status", return_value={"ok": True, "job": {"job_id": "j1", "status": "waiting"}}) as m_st, \
             mock.patch.object(hb, "dsh_thinkbook_web_login_capture", return_value={"ok": True, "captured": True}) as m_cap, \
             mock.patch.object(hb, "dsh_thinkbook_web_login_cancel", return_value={"ok": True, "cancelled": True}) as m_can:
            rs = await self.client.get("/api/local-host/web-login-status/j1", headers=hdr)
            rc = await self.client.post("/api/local-host/web-login-capture/j1", headers=hdr)
            rx = await self.client.post("/api/local-host/web-login-cancel/j1", headers=hdr)
            self.assertEqual(rs.status, 200)
            self.assertEqual(rc.status, 200)
            self.assertEqual(rx.status, 200)
            m_st.assert_called_once_with("j1")
            m_cap.assert_called_once_with("j1")
            m_can.assert_called_once_with("j1")


    async def test_google_sso_vault_batch_import_seal_cleanup_and_sync_from_gemini(self):
        import sqlite3
        from unittest import mock

        r_auth = await self.client.post("/api/auth/login", json={"token": "test-ui-pass-123456"})
        self.assertEqual(r_auth.status, 200)
        headers = {}

        # 1. Plant anonymous NID-only shell DB + .chrome v11 marker in gemini-web and google-web
        for pname in ("gemini-web", "google-web"):
            (self.root / f"bots/{pname}/config.json").write_text(
                json.dumps({"accounts": [{"name": "acct_demo", "email": "demo.seal@gmail.com", "enabled": True}]}),
                encoding="utf-8",
            )
            (self.root / f"bots/{pname}/state/accounts-status.json").write_text(
                json.dumps({"accounts": {"acct_demo": {"state": "logged_out"}}}),
                encoding="utf-8",
            )
            prof = self.root / f"bots/{pname}/profiles/acct_demo"
            (prof / "Default").mkdir(parents=True, exist_ok=True)
            (self.root / f"bots/{pname}/profiles/acct_demo.chrome").write_text("Default\n", encoding="utf-8")
            con = sqlite3.connect(str(prof / "Default/Cookies"))
            con.execute("CREATE TABLE cookies (host_key TEXT, name TEXT, value TEXT)")
            con.execute("INSERT INTO cookies VALUES ('.google.com', 'NID', 'anon-shell-only')")
            con.commit()
            con.close()

        # 2. Batch import harvested Chrome accounts via HTTP /api/emails/gmail/batch-import
        exp_ts = int(time.time()) + 86400 * 60
        payload = {
            "accounts": [
                {
                    "email": "demo.seal@gmail.com",
                    "profile": "Profile 2",
                    "cookies": [
                        {"name": "SID", "value": "sid-demo-1", "domain": ".google.com", "path": "/", "expires": exp_ts, "httpOnly": True, "secure": True, "sameSite": "Lax"},
                        {"name": "__Secure-1PSID", "value": "psid-demo-1", "domain": ".google.com", "path": "/", "expires": exp_ts, "httpOnly": True, "secure": True, "sameSite": "Lax"},
                    ],
                    "app_cookies_by_pool": {
                        "chatgpt-web": [
                            {"name": "__Secure-next-auth.session-token", "value": "oai-tok-1", "domain": ".chatgpt.com", "path": "/", "expires": exp_ts, "httpOnly": True, "secure": True, "sameSite": "Lax"}
                        ]
                    },
                }
            ],
            "verify_online": False,
            "propagate_pools": True,
            "clean_shells": True,
        }
        r_imp = await self.client.post("/api/emails/gmail/batch-import", json=payload, headers=headers)
        self.assertEqual(r_imp.status, 200)
        d_imp = await r_imp.json()
        self.assertTrue(d_imp["ok"])
        self.assertEqual(d_imp["imported_count"], 1)
        # .chrome v11 marker must be purged by Master Vault write & fanout
        self.assertFalse((self.root / "bots/gemini-web/profiles/acct_demo.chrome").exists())

        # 3. Verify GET /api/pools/gemini-web exposes sso_anchor & pinned proxy
        r_pool = await self.client.get("/api/pools/gemini-web", headers=headers)
        self.assertEqual(r_pool.status, 200)
        d_pool = await r_pool.json()
        row = next(a for a in d_pool["accounts"] if a["name"] == "acct_demo")
        self.assertIn("sso_anchor", row)
        self.assertTrue(row["sso_anchor"]["seal_checks"]["root_sid"])
        self.assertTrue(row["sso_anchor"]["seal_checks"]["plaintext_state"])

        # 4. Verify POST /api/pools/{pool}/cleanup-shells cleans an explicit new anon shell
        (self.root / "bots/google-web/profiles/acct_anon/Default").mkdir(parents=True, exist_ok=True)
        con2 = sqlite3.connect(str(self.root / "bots/google-web/profiles/acct_anon/Default/Cookies"))
        con2.execute("CREATE TABLE cookies (host_key TEXT, name TEXT, value TEXT)")
        con2.execute("INSERT INTO cookies VALUES ('.google.com', 'AEC', 'anon-aec')")
        con2.commit()
        con2.close()
        r_clean = await self.client.post("/api/pools/google-web/cleanup-shells", json={}, headers=headers)
        self.assertEqual(r_clean.status, 200)
        d_clean = await r_clean.json()
        self.assertTrue(d_clean["ok"])
        self.assertFalse((self.root / "bots/google-web/profiles/acct_anon/Default/Cookies").exists())

        # 5. Verify POST /api/emails/gmail/seal-and-sync upgrades seal checklist cleanly when verify passes
        with mock.patch("email_directory._chrome_available", return_value=True), mock.patch(
            "email_directory.keepalive_gmail_account",
            return_value={"ok": True, "logged_in": True, "status": "logged_in", "unread_count": 3},
        ):
            r_seal = await self.client.post(
                "/api/emails/gmail/seal-and-sync",
                json={"emails": ["demoseal@gmail.com"], "verify_online": True, "propagate_pools": True},
                headers=headers,
            )
            self.assertEqual(r_seal.status, 200)
            d_seal = await r_seal.json()
            self.assertTrue(d_seal["ok"])
            self.assertGreaterEqual(d_seal["processed_count"], 1)

        # 6. Verify bots/google-web/sync_from_gemini.py converts plaintext without raw SQLite copy or .chrome markers
        import importlib.util
        sg_path = Path(__file__).resolve().parents[2] / "bots/google-web/sync_from_gemini.py"
        spec = importlib.util.spec_from_file_location("test_sync_from_gemini_mod", sg_path)
        sg_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sg_mod)
        src_p = self.root / "bots/gemini-web/profiles/acct_demo"
        dst_p = self.root / "bots/google-web/profiles/acct_cloned"
        with mock.patch.object(sg_mod, "ROOT", self.root), mock.patch.object(sg_mod, "GDIR", self.root / "bots/google-web"), mock.patch.object(sg_mod, "GMDIR", self.root / "bots/gemini-web"):
            ok_clone = sg_mod._clone_profile(src_p, dst_p, email="demoseal@gmail.com")
        self.assertTrue(ok_clone)
        self.assertTrue((dst_p / "storage_state.json").is_file())
        self.assertFalse((dst_p.parent / f"{dst_p.name}.chrome").exists())


    @unittest_run_loop
    async def test_provider_ban_api_and_pool_email_sync(self):
        import pools_helper as pools  # type: ignore

        hdr = {"Authorization": "Bearer test-ui-pass-123456"}
        with (
            mock.patch.object(pools, "_sync_wb_enabled_flag", return_value=None),
            mock.patch.object(pools, "_load_vault_index", return_value={}),
            mock.patch.object(pools, "_wb_gateway_status", return_value={"online": False, "accounts": []}),
        ):
            r_ban = await self.client.post(
                "/api/pools/workbuddy/provider-ban",
                headers=hdr,
                json={"email": "wb@gmail.com", "account": "cb-1", "banned": True, "reason": "账号访问受限"},
            )
            self.assertEqual(r_ban.status, 200)
            bjson = await r_ban.json()
            self.assertTrue(bjson["ok"])
            self.assertTrue(bjson["banned"])
            self.assertEqual(bjson["email"], "wb@gmail.com")

            rp = await self.client.get("/api/pools/workbuddy?force=1", headers=hdr)
            self.assertEqual(rp.status, 200)
            pdoc = await rp.json()
            row1 = next(a for a in pdoc["accounts"] if a["name"] == "cb-1")
            self.assertTrue(row1["provider_banned"])
            self.assertEqual(row1["status"], "provider_banned")
            self.assertEqual(row1["group"], "disabled")
            self.assertFalse(row1["usable"])

            re_dir = await self.client.get("/api/emails?scope=all", headers=hdr)
            self.assertEqual(re_dir.status, 200)
            edoc = await re_dir.json()
            erow = next(r for r in edoc["emails"] if r["canonical_email"] == "wb@gmail.com")
            self.assertTrue((erow.get("provider_bans") or {}).get("workbuddy", {}).get("banned"))

            with self.assertRaises(PermissionError):
                await pools.mutate_pool_account(self.root, "workbuddy", "cb-1", "enable")

            r_unban = await self.client.post(
                "/api/pools/workbuddy/provider-ban",
                headers=hdr,
                json={"email": "wb@gmail.com", "account": "cb-1", "banned": False},
            )
            self.assertEqual(r_unban.status, 200)
            ujson = await r_unban.json()
            self.assertTrue(ujson["ok"])
            self.assertFalse(ujson["banned"])
            self.assertIsNone(pools.get_provider_ban(self.root, "workbuddy", email="wb@gmail.com", slot="cb-1"))

    @unittest_run_loop
    async def test_import_sealed_gmails_ban_and_next_continues_batch_and_auto_skips(self):
        import asyncio as _asyncio
        import pools_helper as pools  # type: ignore

        hdr = {"Authorization": "Bearer test-ui-pass-123456"}
        (self.root / "bots/workbuddy/profiles").mkdir(parents=True, exist_ok=True)
        (self.root / "bots/workbuddy/config.json").write_text(
            json.dumps({
                "accounts": [
                    {"name": "acct1", "enabled": True, "email": "u1@gmail.com"},
                    {"name": "acct2", "enabled": True, "email": "u2@gmail.com"},
                ]
            }),
            encoding="utf-8",
        )
        (self.root / "bots/workbuddy/state/accounts-status.json").write_text(
            json.dumps({"accounts": {}}),
            encoding="utf-8",
        )
        fake_ed_rows = {
            "emails": [
                {"canonical_email": "u1@gmail.com", "display_email": "u1@gmail.com", "provider": "gmail", "gmail_session": {"seal_level": "sealed"}},
                {"canonical_email": "u2@gmail.com", "display_email": "u2@gmail.com", "provider": "gmail", "gmail_session": {"seal_level": "sealed"}},
            ]
        }

        calls = []

        def _fake_oauth(_root, pool, slot, email, **kw):
            headful = bool(kw.get("headful"))
            calls.append((slot, email, headful))
            if not headful:
                return False, "needs_human_verification", "paused"
            cancel_ev = kw.get("cancel_event")
            cb = kw.get("handoff_cb")
            if slot == "acct1":
                if callable(cb):
                    cb({"waiting_human": True, "handoff_phase": "waiting_human", "account": slot, "email": email, "reason": "请确认授权"})
                for _ in range(120):
                    if cancel_ev is not None and cancel_ev.is_set():
                        return False, "cancelled", "user skipped"
                    time.sleep(0.02)
                return False, "timeout", "timed out"
            return True, "ok", "workbuddy oauth ok"

        def _fake_has_cred(_root, _pool, slot):
            return slot == "acct2"

        with (
            mock.patch("email_directory.list_email_directory", return_value=fake_ed_rows),
            mock.patch("google_sso_vault.load_master_vault_cookies", return_value=([{"name": "SID", "value": "x", "domain": ".google.com"}], {})),
            mock.patch("google_sso_vault.summarize_google_cookies", return_value={"valid_auth": True}),
            mock.patch("google_sso_vault.ensure_live_proxy_for_email", return_value={"proxy_port": 17910, "proxy_node": "n1", "proxy_url": "http://127.0.0.1:17910"}),
            mock.patch("google_sso_vault.restore_v10_profile_bundle", return_value=True),
            mock.patch("google_sso_vault.scrub_duplicate_google_cookies_sqlite"),
            mock.patch("google_sso_vault.record_google_sso_success"),
            mock.patch("google_sso_vault.wean_third_party_profile_google_cookies"),
            mock.patch.object(pools, "_sync_wb_enabled_flag", return_value=None),
            mock.patch.object(pools, "_sync_wb_vault_account_to_bot", return_value={}),
            mock.patch.object(pools, "_run_pool_slot_check", return_value=(False, "missing_token", "missing")),
            mock.patch.object(pools, "_run_pool_slot_oauth_login", side_effect=_fake_oauth),
            mock.patch.object(pools, "_has_valid_pool_oauth_credential", side_effect=_fake_has_cred),
            mock.patch.object(pools, "_has_valid_workbuddy_token", side_effect=lambda _r, s: s == "acct2"),
            mock.patch.object(pools, "ensure_recovery_display", return_value={"ok": True}),
        ):
            sr = await self.client.post(
                "/api/pools/workbuddy/import-sealed-gmails",
                headers=hdr,
                json={"emails": ["u1@gmail.com", "u2@gmail.com"], "interactive_handoff": True, "async_job": True},
            )
            self.assertEqual(sr.status, 200)
            jid = (await sr.json())["job"]["job_id"]

            j_wait = None
            for _ in range(60):
                await _asyncio.sleep(0.04)
                gr = await self.client.get(f"/api/pools/workbuddy/import-sealed-gmails/{jid}", headers=hdr)
                j_wait = (await gr.json())["job"]
                if j_wait.get("handoff_required") and j_wait.get("handoff_account") == "acct1":
                    break
            self.assertTrue(j_wait and j_wait["handoff_required"])
            self.assertEqual(j_wait["handoff_account"], "acct1")

            hr = await self.client.post(
                f"/api/pools/workbuddy/import-sealed-gmails/{jid}/handoff-action",
                headers=hdr,
                json={"kind": "ban_and_next", "reason": "工作台限制"},
            )
            self.assertEqual(hr.status, 200)
            hjson = await hr.json()
            self.assertTrue(hjson["ok"])
            self.assertTrue(hjson["provider_banned"])

            j_done = None
            for _ in range(80):
                await _asyncio.sleep(0.05)
                gr2 = await self.client.get(f"/api/pools/workbuddy/import-sealed-gmails/{jid}", headers=hdr)
                j_done = (await gr2.json())["job"]
                if j_done["status"] != "running":
                    break
            self.assertIsNotNone(j_done)
            self.assertEqual(j_done["status"], "done")
            self.assertEqual(j_done["ok_count"], 1)
            self.assertEqual(j_done["failed_count"], 1)
            res_rows = j_done["result"]["results"]
            self.assertEqual(len(res_rows), 2)
            self.assertEqual(res_rows[0]["email"], "u1@gmail.com")
            self.assertEqual(res_rows[0]["state"], "provider_banned")
            self.assertTrue(res_rows[0]["provider_banned"])
            self.assertEqual(res_rows[1]["email"], "u2@gmail.com")
            self.assertTrue(res_rows[1]["ok"])
            self.assertIsNotNone(pools.get_provider_ban(self.root, "workbuddy", email="u1@gmail.com", slot="acct1"))

            calls.clear()
            res2 = pools.import_sealed_gmails_to_pool(
                self.root,
                "workbuddy",
                emails=["u1@gmail.com", "u2@gmail.com"],
                interactive_handoff=False,
            )
            self.assertEqual(res2["results"][0]["state"], "provider_banned")
            self.assertTrue(res2["results"][0]["skipped_banned"])
            self.assertEqual(res2["results"][1]["ok"], True)
            self.assertFalse(any(c[0] == "acct1" for c in calls))

    @unittest_run_loop
    async def test_import_sealed_gmails_ban_and_next_defer_commit_new_account_and_queued(self):
        import asyncio as _asyncio
        import pools_helper as pools  # type: ignore

        hdr = {"Authorization": "Bearer test-ui-pass-123456"}
        (self.root / "bots/workbuddy/profiles").mkdir(parents=True, exist_ok=True)
        (self.root / "bots/workbuddy/config.json").write_text(json.dumps({"accounts": []}), encoding="utf-8")
        (self.root / "bots/workbuddy/state/accounts-status.json").write_text(json.dumps({"accounts": {}}), encoding="utf-8")
        fake_ed_rows = {
            "emails": [
                {"canonical_email": "newbad@gmail.com", "display_email": "newbad@gmail.com", "provider": "gmail", "gmail_session": {"seal_level": "sealed"}},
                {"canonical_email": "newgood@gmail.com", "display_email": "newgood@gmail.com", "provider": "gmail", "gmail_session": {"seal_level": "sealed"}},
            ]
        }

        def _fake_oauth(_root, pool, slot, email, **kw):
            cancel_ev = kw.get("cancel_event")
            if email == "newbad@gmail.com":
                # Simulate getting interrupted while headless (before :98 handoff even opens)
                for _ in range(120):
                    if cancel_ev is not None and cancel_ev.is_set():
                        return False, "cancelled", "user skipped headless"
                    time.sleep(0.02)
                return False, "timeout", "timed out"
            return True, "ok", "workbuddy oauth ok"

        with (
            mock.patch("email_directory.list_email_directory", return_value=fake_ed_rows),
            mock.patch("google_sso_vault.load_master_vault_cookies", return_value=([{"name": "SID", "value": "x", "domain": ".google.com"}], {})),
            mock.patch("google_sso_vault.summarize_google_cookies", return_value={"valid_auth": True}),
            mock.patch("google_sso_vault.ensure_live_proxy_for_email", return_value={"proxy_port": 17911, "proxy_node": "n2", "proxy_url": "http://127.0.0.1:17911"}),
            mock.patch("google_sso_vault.restore_v10_profile_bundle", return_value=True),
            mock.patch("google_sso_vault.scrub_duplicate_google_cookies_sqlite"),
            mock.patch("google_sso_vault.record_google_sso_success"),
            mock.patch("google_sso_vault.wean_third_party_profile_google_cookies"),
            mock.patch.object(pools, "_sync_wb_enabled_flag", return_value=None),
            mock.patch.object(pools, "_sync_wb_vault_account_to_bot", return_value={}),
            mock.patch.object(pools, "_run_pool_slot_check", return_value=(False, "missing_token", "missing")),
            mock.patch.object(pools, "_run_pool_slot_oauth_login", side_effect=_fake_oauth),
            mock.patch.object(pools, "_has_valid_pool_oauth_credential", side_effect=lambda _r, _p, s: "newgood" in s),
        ):
            sr = await self.client.post(
                "/api/pools/workbuddy/import-sealed-gmails",
                headers=hdr,
                json={"emails": ["newbad@gmail.com", "newgood@gmail.com"], "interactive_handoff": True, "async_job": True},
            )
            self.assertEqual(sr.status, 200)
            jid = (await sr.json())["job"]["job_id"]

            # Wait until job enters newbad@gmail.com (headless, handoff_required=False)
            for _ in range(60):
                await _asyncio.sleep(0.03)
                gr = await self.client.get(f"/api/pools/workbuddy/import-sealed-gmails/{jid}", headers=hdr)
                j_cur = (await gr.json())["job"]
                if j_cur.get("current_email") == "newbad@gmail.com":
                    break
            await _asyncio.sleep(0.05)

            hr = await self.client.post(
                f"/api/pools/workbuddy/import-sealed-gmails/{jid}/handoff-action",
                headers=hdr,
                json={"kind": "ban_and_next", "reason": "服务商风控封禁"},
            )
            self.assertEqual(hr.status, 200)
            self.assertTrue((await hr.json())["provider_banned"])

            j_done = None
            for _ in range(80):
                await _asyncio.sleep(0.05)
                gr2 = await self.client.get(f"/api/pools/workbuddy/import-sealed-gmails/{jid}", headers=hdr)
                j_done = (await gr2.json())["job"]
                if j_done["status"] != "running":
                    break
            self.assertEqual(j_done["status"], "done")
            self.assertEqual(j_done["ok_count"], 1)
            self.assertEqual(j_done["failed_count"], 1)
            cfg_after = json.loads((self.root / "bots/workbuddy/config.json").read_text(encoding="utf-8"))
            cfg_emails = {a.get("email") for a in cfg_after.get("accounts", [])}
            self.assertNotIn("newbad@gmail.com", cfg_emails)
            self.assertIn("newgood@gmail.com", cfg_emails)
            self.assertIsNotNone(pools.get_provider_ban(self.root, "workbuddy", email="newbad@gmail.com"))


class TestPoolModelsRealTimeProbe(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        for d in (
            "state",
            "bots/antigravity/homes/acct13/.gemini/antigravity-cli",
            "bots/antigravity/homes/acct4/.gemini/antigravity-cli",
            "bots/antigravity/state",
            "bots/workbuddy/state",
            "bots/chatgpt/state",
            "bots/claude/state",
            "bots/cursor/state",
            "mcp-bridge/state",
            "mcp-bridge/state-gemini",
            "mcp-bridge/state-deepseek",
            "mcp-bridge/state-google",
            "dist",
        ):
            (self.root / d).mkdir(parents=True, exist_ok=True)
        (self.root / "dist/index.html").write_text("<html><body>ok</body></html>")
        (self.root / "bots/workbuddy/config.json").write_text(json.dumps({"accounts": []}))
        (self.root / "bots/chatgpt/config.json").write_text(json.dumps({
            "model": "gpt-6-luna",
            "model_ladder": ["gpt-6-luna", "gpt-5.6-terra"],
            "accounts": [],
        }))
        (self.root / "bots/antigravity/config.json").write_text(json.dumps({
            "accounts": [
                {"name": "acct13", "enabled": True, "mode": "isolated"},
                {"name": "acct4", "enabled": True, "mode": "isolated"},
            ]
        }))
        (self.root / "bots/antigravity/state/accounts-status.json").write_text(json.dumps({
            "accounts": {"acct13": {"state": "ok"}, "acct4": {"state": "ok"}}
        }))
        (self.root / "bots/antigravity/state/account-capabilities.json").write_text(json.dumps({
            "accounts": {"acct13": {"verified_working_models": ["claude-opus-4-6-thinking"]}}
        }))
        (self.root / "bots/antigravity/homes/acct13/.gemini/antigravity-cli/antigravity-oauth-token").write_text(
            json.dumps({"token": {"access_token": "ya29.test-acct13"}})
        )
        (self.root / "bots/antigravity/homes/acct4/.gemini/antigravity-cli/antigravity-oauth-token").write_text(
            json.dumps({"token": {"access_token": "ya29.test-acct4"}})
        )
        (self.root / "bots/claude/config.json").write_text(json.dumps({
            "accounts": [
                {"name": "acct1", "base_url": "https://relay.invalid", "key": "sk-test", "model": "claude-sonnet-4-6", "enabled": True}
            ]
        }))
        (self.root / "bots/cursor/config.json").write_text(json.dumps({"accounts": []}))
        self.wb_dir = self.root / ".wb-gw"
        self.cx_dir = self.root / ".cx-gw"
        self.wb_dir.mkdir(parents=True, exist_ok=True)
        self.cx_dir.mkdir(parents=True, exist_ok=True)
        (self.wb_dir / "config.json").write_text(json.dumps({"port": 8046, "api_key": "wbk"}))
        (self.cx_dir / "config.json").write_text(json.dumps({"port": 8047, "api_key": "cxk"}))

    async def asyncTearDown(self):
        self.tmp.cleanup()

    async def test_workbuddy_probe_tracks_new_and_free_models(self):
        phase = {"n": 1}

        def fake_post(url, payload=None, headers=None, timeout=25.0):
            if "/admin/models/refresh" in url and ":8046" in url:
                return True, {"ok": True, "probe": {"account": "cb-1", "added_models": ["gpt-6.3-astra"] if phase["n"] == 2 else []}}
            return False, {"error": "unexpected"}

        def fake_wb_status(wb_dir=None):
            models = [
                {"id": "hy4flash-free", "upstream_model": "hy4flash-free", "access_tier": "free_0cr", "usable_with_zero_credits": True, "credits": "0x"},
                {"id": "deepseek-v4.1-flash", "upstream_model": "deepseek-v4.1-flash", "access_tier": "free_zero_rate", "usable_with_free_credits": True, "credits": "x0.00"},
            ]
            if phase["n"] == 2:
                models.append({"id": "gpt-6.3-astra", "upstream_model": "gpt-6.3-astra", "access_tier": "pro_required", "requires_pro": True, "credits": "1x"})
            return {"online": True, "port": 8046, "models": models, "workbuddy_tier_counts": {"free_0cr": 1}}

        with mock.patch.object(pools, "_post_local_json", side_effect=fake_post), mock.patch.object(
            pools, "_wb_gateway_status", side_effect=fake_wb_status
        ):
            r1 = pools.probe_pool_models(self.root, "workbuddy", wb_dir=self.wb_dir)
            self.assertTrue(r1["ok"])
            self.assertEqual(r1["models_count"], 2)
            self.assertEqual(r1["free_count"], 2)
            self.assertEqual(r1["added_models"], [])

            phase["n"] = 2
            r2 = pools.probe_pool_models(self.root, "workbuddy", wb_dir=self.wb_dir)
            self.assertTrue(r2["ok"])
            self.assertEqual(r2["models_count"], 3)
            self.assertEqual(r2["added_models"], ["gpt-6.3-astra"])
            self.assertTrue(r2["gateway_synced"])
            astra = next(m for m in r2["models"] if m["id"] == "gpt-6.3-astra")
            self.assertTrue(astra["is_new"])

    async def test_codex_probe_cascades_wb_and_updates_chatgpt_config(self):
        posts = []

        def fake_post(url, payload=None, headers=None, timeout=25.0):
            posts.append(url)
            return True, {"ok": True, "probe": {"account": "acct100", "added_models": ["gpt-6-codex-new"]}}

        def fake_cx_status(codex_dir=None):
            return {
                "online": True,
                "port": 8047,
                "models": [
                    {"id": "gpt-6-luna", "context_window": 272000},
                    {"id": "gpt-6-codex-new", "context_window": 272000},
                ],
            }

        with mock.patch.object(pools, "_post_local_json", side_effect=fake_post), mock.patch.object(
            pools, "_codex_gateway_status", side_effect=fake_cx_status
        ):
            res = pools.probe_pool_models(self.root, "chatgpt", codex_dir=self.cx_dir, wb_dir=self.wb_dir)
        self.assertTrue(res["ok"])
        self.assertEqual(res["added_models"], ["gpt-6-codex-new"])
        self.assertIn(":8046 wb-gateway", res["gateway_targets"])
        self.assertTrue(any(":8047/admin/models/refresh" in u for u in posts))
        self.assertTrue(any(":8046/admin/models/refresh" in u for u in posts))
        cfg = json.loads((self.root / "bots/chatgpt/config.json").read_text())
        self.assertEqual(cfg["model"], "gpt-6-luna")
        self.assertEqual(cfg["discovered_models"], ["gpt-6-luna", "gpt-6-codex-new"])

    async def test_antigravity_probe_uses_cloudcode_api_not_agy_check(self):
        class _FakeResp:
            def __init__(self, payload):
                self._raw = json.dumps(payload).encode("utf-8")
            def read(self):
                return self._raw
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False

        class _FakeOpener:
            def open(self, req, timeout=15.0):
                auth = req.headers.get("Authorization", "")
                if "acct13" in auth:
                    return _FakeResp({"models": {
                        "gemini-4-hydrogen-sonar": {"displayName": "Gemini 4 Hydrogen Sonar", "quotaInfo": {"remainingFraction": 1.0}},
                        "claude-opus-5-5-high": {"displayName": "Claude Opus 5.5 High", "quotaInfo": {"remainingFraction": 0.9}},
                    }})
                return _FakeResp({"models": {
                    "gemini-4-hydrogen-sonar": {"displayName": "Gemini 4 Hydrogen Sonar", "quotaInfo": {"remainingFraction": 0.5}},
                    "claude-opus-5-5-high-disabled": {"displayName": "Claude Opus 5.5 High", "quotaInfo": {}},
                }})

        with mock.patch("urllib.request.build_opener", return_value=_FakeOpener()), mock.patch.object(
            pools, "fetch_local_json", return_value=(False, {})
        ), mock.patch("subprocess.run") as sub_mock:
            res = pools.probe_pool_models(self.root, "antigravity")
            sub_mock.assert_not_called()

        self.assertTrue(res["ok"])
        self.assertGreaterEqual(res["free_count"], 1)
        cap = json.loads((self.root / "bots/antigravity/state/account-capabilities.json").read_text())
        self.assertIn("claude-opus-5-5-high", cap["accounts"]["acct13"]["available_models"])
        self.assertEqual(cap["accounts"]["acct13"]["verified_working_models"], ["claude-opus-4-6-thinking"])
        self.assertIn("claude-opus-5-5-high-disabled", cap["accounts"]["acct4"]["disabled_models"])

    async def test_cursor_and_claude_and_web_http_routes(self):
        fake_cursor_out = "Available models\nauto - Auto (current, default)\ngrok-4.7-fast - Grok 4.7 Low Fast\u200b (free)\nclaude-opus-5-5 - Claude 5.5 Opus\n"
        fake_proc = mock.Mock(returncode=0, stdout=fake_cursor_out, stderr="")
        fake_cursor_bin = self.root / "cursor-agent"
        fake_cursor_bin.write_text("#!/bin/sh\n")

        with mock.patch.dict(os.environ, {"CURSOR_AGENT_BIN": str(fake_cursor_bin)}), mock.patch(
            "subprocess.run", return_value=fake_proc
        ):
            cur = pools.probe_pool_models(self.root, "cursor")
        self.assertTrue(cur["ok"])
        self.assertEqual([m["id"] for m in cur["models"]], ["auto", "grok-4.7-fast", "claude-opus-5-5"])
        self.assertEqual(cur["free_count"], 2)
        self.assertTrue(all("\u200b" not in m["name"] for m in cur["models"]))

        app_inst = ui_server.AiGroupChatUiApp(self.root, static_dir=self.root / "dist", override_token="tok", require_auth=False)
        client = TestClient(TestServer(app_inst.build_app()))
        await client.start_server()
        try:
            def fake_post(url, payload=None, headers=None, timeout=25.0):
                if ":8796/models/probe" in url:
                    return True, {"ok": True, "account": "acct21", "models": [{"name": "4 Neon", "locked": False}, {"name": "Deep Think", "locked": True}]}
                if ":8046/admin/models/refresh" in url or ":8047/admin/models/refresh" in url:
                    return True, {"ok": True, "probe": {"account": "cb-1", "added_models": ["gpt-6.3-astra"]}}
                return False, {"error": "offline"}

            with mock.patch.object(pools, "_post_local_json", side_effect=fake_post):
                resp = await client.post("/api/pools/gemini-web/models/probe", json={})
                self.assertEqual(resp.status, 200)
                data = await resp.json()
                self.assertTrue(data["ok"])
                self.assertEqual(data["free_count"], 1)
                self.assertEqual(data["models_count"], 2)

                bad = await client.post("/api/pools/not_a_pool/models/probe", json={})
                self.assertEqual(bad.status, 400)

                gw_resp = await client.post("/api/gateway/models/refresh", json={"pool": "all"})
                self.assertEqual(gw_resp.status, 200)
                gw_data = await gw_resp.json()
                self.assertIn("models_probe", gw_data)
        finally:
            await client.close()

        class _ClaudeResp:
            def __init__(self, payload):
                self._raw = json.dumps(payload).encode("utf-8")
            def read(self):
                return self._raw
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False

        class _ClaudeOpener:
            def open(self, req, timeout=10.0):
                return _ClaudeResp({"data": [{"id": "claude-sonnet-4-6-free", "display_name": "Sonnet Free"}]})

        with mock.patch("urllib.request.build_opener", return_value=_ClaudeOpener()), mock.patch.object(
            pools, "_post_local_json", return_value=(False, {"error": "offline"})
        ), mock.patch.object(pools, "fetch_local_json", return_value=(False, {})):
            cl_res = pools.probe_pool_models(self.root, "claude")
            self.assertTrue(cl_res["ok"])
            self.assertTrue(any(m["id"] == "claude-sonnet-4-6-free" and m["free"] for m in cl_res["models"]))

        cached = pools.get_cached_pool_models(self.root, "gemini-web")
        self.assertEqual(cached["models_count"], 2)
        self.assertFalse(cached["probed"])

    async def test_deepseek_relogin_error_classification_noise_collapse_and_bloat_prune(self):
        import asyncio as _aio
        import sys as _sys
        import pools_helper as pools

        c_hcap = pools.classify_login_error("needs_human_verification: Google SSO 触发 hCaptcha")
        self.assertEqual(c_hcap["error_code"], "recaptcha_challenge")
        self.assertEqual(c_hcap["recommended_action"], "interactive_login")

        c_tls = pools.classify_login_error(
            "[pid=1185981][err] [1186023:1186040:ERROR:net/socket/ssl_client_socket_impl.cc:918] handshake failed; returned -1, SSL error code 1, net_error -100"
        )
        self.assertEqual(c_tls["error_code"], "proxy_tls_error")
        self.assertEqual(c_tls["recommended_action"], "heal_proxy")

        c_to = pools.classify_login_error("Timeout 60000ms exceeded during launch_persistent_context")
        self.assertEqual(c_to["error_code"], "chrome_launch_timeout")

        c_pw = pools.classify_login_error("[acct3] wrong_password: 账号或密码不匹配")
        self.assertEqual(c_pw["error_code"], "wrong_password")
        self.assertEqual(c_pw["recommended_action"], "update_credentials")

        bot_shared = Path(__file__).resolve().parent.parent.parent / "bots/shared"
        if str(bot_shared) not in _sys.path:
            _sys.path.insert(0, str(bot_shared))
        import google_web_sso as gws

        prof = self.root / "bots/deepseek-web/profiles/acct_prune"
        (prof / "BrowserMetrics").mkdir(parents=True, exist_ok=True)
        (prof / "BrowserMetrics/BrowserMetrics-1.pma").write_bytes(b"x" * 64)
        (prof / "Crashpad/reports").mkdir(parents=True, exist_ok=True)
        (prof / "Crashpad/reports/dump.dmp").write_bytes(b"d")
        (prof / "Default/Local Storage").mkdir(parents=True, exist_ok=True)
        (prof / "Default/Cookies").write_bytes(b"keep-cookie")
        removed = gws.prune_chrome_profile_bloat(prof)
        self.assertGreaterEqual(removed, 2)
        self.assertFalse((prof / "BrowserMetrics").exists())
        self.assertFalse((prof / "Crashpad/reports").exists())
        self.assertTrue((prof / "Default/Cookies").is_file())
        self.assertTrue((prof / "Default/Local Storage").is_dir())

        ds_dir = self.root / "bots/deepseek-web"
        (ds_dir / "login.sh").write_text("#!/bin/bash\n", encoding="utf-8")
        (ds_dir / "config.json").write_text(
            json.dumps({"accounts": [{"name": "acct1", "email": "demoacct01@gmail.com", "enabled": True}]}),
            encoding="utf-8",
        )
        cmd_int, _, _ = pools.resolve_relogin_command(self.root, "deepseek-web", "acct1", mode="interactive")
        self.assertIn("login.sh", " ".join(cmd_int))
        self.assertIn("demoacct01@gmail.com", cmd_int)

        (ds_dir / "auto_login.py").write_text("# mock\n", encoding="utf-8")

        class _FakeStdout:
            def __init__(self, lines):
                self._lines = list(lines)
            async def readline(self):
                if not self._lines:
                    return b""
                return self._lines.pop(0).encode("utf-8")

        class _FakeProc:
            def __init__(self, lines, rc):
                self.stdout = _FakeStdout(lines)
                self._rc = rc
            async def wait(self):
                return self._rc

        fake_lines = [
            "[pid=1][err] [1:1:ERROR:net/socket/ssl_client_socket_impl.cc:918] handshake failed; returned -1, SSL error code 1, net_error -100\n"
            for _ in range(15)
        ] + ["[acct1] needs_human_verification: Google SSO 触发 hCaptcha\n"]

        async def _fake_spawn(cmd, cwd, env):
            return _FakeProc(fake_lines, rc=4)

        mgr = pools._ReloginManager()
        try:
            with mock.patch.object(pools, "_spawn_relogin_process", side_effect=_fake_spawn):
                started = await mgr.start(self.root, "deepseek-web", "acct1", mode="auto")
                jid = started["job"]["job_id"]
                for _ in range(50):
                    cur = mgr.get_job("deepseek-web", jid)
                    if cur and cur["status"] != "running":
                        break
                    await _aio.sleep(0.02)
                done = mgr.get_job("deepseek-web", jid)
        finally:
            mgr.reset()
        assert done is not None
        self.assertEqual(done["status"], "needs_manual")
        self.assertEqual(done["exit_code"], 4)
        self.assertEqual(done["error_code"], "recaptcha_challenge")
        joined = "\n".join(done["log_lines"])
        self.assertIn("已折叠 13 条重复 Chromium 底层网络/SSL 日志", joined)
        self.assertIn("Google SSO 触发 hCaptcha", joined)


class TestCodexIsolationAndQuotaClassification(unittest.TestCase):
    def test_chatgpt_pool_quota_cooldown_classification(self):
        now = time.time()
        self.assertEqual(pools.classify_account_group({"enabled": True, "status": "pool_quota_cooldown", "cooldown_sec": 0}), "limited")
        self.assertEqual(pools.classify_account_group({"enabled": True, "status": "quota", "cooldown_sec": 3600}), "limited")
        self.assertEqual(pools.classify_account_group({"enabled": True, "status": "invalid", "cooldown_sec": 0}), "invalid")
        q = pools.normalize_quota(None, {}, {}, {}, cx_quota_doc={"plan_type": "free", "primary_window": {"used_percent": 100.0, "reset_at": int(now + 7200)}})
        self.assertEqual(q["percent_used"], 100.0)
        self.assertEqual(q["percent_remaining"], 0.0)
        self.assertEqual(q["source"], "chatgpt-wham")
        self.assertEqual(q["until"], int(now + 7200))

    def test_bus_skips_quota_cooldown_accounts_for_preflight(self):
        bin_dir = str(UI_DIR.parent / "bin")
        if bin_dir not in sys.path:
            sys.path.insert(0, bin_dir)
        import web_group_bus as wgb
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            fake_accts = [
                {"name": "acct15", "email": "a@example.com", "group": "limited", "status": "quota", "detail": "usage_limit_reached"},
                {"name": "acct101", "email": "b@example.com", "group": "invalid", "status": "invalid", "detail": "token_revoked"},
            ]
            with mock.patch.object(solo, "list_solo_accounts", return_value=fake_accts),                  mock.patch.object(solo, "_model_entry", return_value={"pool": "chatgpt", "is_web": False}):
                cands = wgb._sync_pick_candidate_accounts(root, "chatgpt", preferred="acct15")
            self.assertEqual(cands, [])


class TestReloginHandoffPhase(unittest.TestCase):
    def test_relogin_handoff_resumed_phase_tracking(self) -> None:
        mgr = pools._ReloginManager()
        job = {
            "job_id": "j1", "pool": "gemini-web", "account": "acct1", "mode": "auto",
            "status": "running", "exit_code": None, "started_at": time.time(), "finished_at": None,
            "log_lines": [], "needs_manual_hint": "", "command_preview": "cmd",
            "error_code": "", "error_title": "", "verify_url": "", "recommended_action": "",
            "handoff_required": True, "handoff_target": "recovery", "handoff_display": ":98",
            "handoff_reason": "need captcha", "handoff_email": "a@gmail.com",
            "handoff_phase": "resuming", "had_handoff": True,
        }
        ser = mgr._serialize(job)
        self.assertEqual(ser["handoff_phase"], "resuming")
        self.assertTrue(ser["had_handoff"])

    def test_import_sealed_gmails_escalates_headless_challenge_to_x98_handoff(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "bots/deepseek-web/profiles").mkdir(parents=True, exist_ok=True)
            (root / "bots/deepseek-web/config.json").write_text(
                __import__("json").dumps({"accounts": [{"name": "acct2", "email": "u2@gmail.com", "enabled": True}]}),
                encoding="utf-8",
            )
            fake_rows = {"emails": [{"canonical_email": "u2@gmail.com", "display_email": "u2@gmail.com", "provider": "gmail", "gmail_session": {"seal_level": "sealed"}}]}
            import google_sso_vault as gsv
            calls = []
            def _fake_oauth(*a, **kw):
                calls.append(bool(kw.get("headful")))
                if not kw.get("headful"):
                    return False, "needs_human_verification", "Google SSO 触发 hCaptcha"
                if callable(kw.get("handoff_cb")):
                    kw["handoff_cb"]({"waiting_human": True, "handoff_phase": "waiting_human", "target": "recovery", "display": ":98", "account": "acct2", "email": "u2@gmail.com", "reason": "hCaptcha"})
                return True, "ok", "logged in after handoff"
            h_events = []
            with (
                mock.patch("email_directory.list_email_directory", return_value=fake_rows),
                mock.patch.object(gsv, "list_vault_accounts_summary", return_value=[]),
                mock.patch.object(gsv, "load_master_vault_cookies", return_value=([{"name": "__Secure-1PSID", "value": "x", "domain": ".google.com"}], {})),
                mock.patch.object(gsv, "summarize_google_cookies", return_value={"valid_auth": True}),
                mock.patch.object(gsv, "ensure_live_proxy_for_email", return_value={"proxy_port": 17934, "proxy_node": "n", "proxy_url": "http://127.0.0.1:17934"}),
                mock.patch.object(gsv, "restore_v10_profile_bundle", return_value=False),
                mock.patch.object(gsv, "inject_plaintext_cookies_v10"),
                mock.patch.object(gsv, "_profile_has_any_app_auth", return_value=False),
                mock.patch.object(gsv, "record_google_sso_success", return_value={"ok": True}),
                mock.patch.object(pools, "ensure_recovery_display"),
                mock.patch.object(pools.tempfile, "gettempdir", return_value="/not_temp_unit_root"),
                mock.patch.object(pools, "_run_pool_slot_oauth_login", side_effect=_fake_oauth),
            ):
                res = pools.import_sealed_gmails_to_pool(
                    root,
                    "deepseek-web",
                    accounts=["acct2"],
                    verify_online=True,
                    interactive_handoff=True,
                    handoff_cb=lambda ev: h_events.append(ev),
                )
            self.assertEqual(calls, [False, True])
            self.assertEqual(res["ok_count"], 1)
            self.assertTrue(any(e.get("waiting_human") and e.get("handoff_phase") == "waiting_human" for e in h_events))

    def test_import_sealed_gmails_preempt_requeues_without_error(self):
        import threading as _threading
        pools.reset_recovery_handoff_coordinator(max_slots=1)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "bots/deepseek-web/profiles").mkdir(parents=True, exist_ok=True)
            (root / "bots/deepseek-web/config.json").write_text(
                json.dumps({"accounts": [{"name": "acct2", "email": "u2@gmail.com", "enabled": True}]}),
                encoding="utf-8",
            )
            fake_rows = {"emails": [{"canonical_email": "u2@gmail.com", "display_email": "u2@gmail.com", "provider": "gmail", "gmail_session": {"seal_level": "sealed"}}]}
            import google_sso_vault as gsv
            attempts = []
            entered_first_handoff = _threading.Event()

            def _fake_oauth(*a, **kw):
                is_headful = bool(kw.get("headful"))
                attempts.append(is_headful)
                if not is_headful:
                    return False, "needs_human_verification", "Google SSO 触发 hCaptcha"
                pe = kw.get("preempt_event")
                if len(attempts) == 2:
                    entered_first_handoff.set()
                    self.assertTrue(pe.wait(timeout=3.0))
                    return False, "preempted", "已让出 :98 给插队任务"
                return True, "ok", "logged in after requeue"

            h_events = []
            res_holder = {}

            def _run_imp():
                with (
                    mock.patch("email_directory.list_email_directory", return_value=fake_rows),
                    mock.patch.object(gsv, "list_vault_accounts_summary", return_value=[]),
                    mock.patch.object(gsv, "load_master_vault_cookies", return_value=([{"name": "__Secure-1PSID", "value": "x", "domain": ".google.com"}], {})),
                    mock.patch.object(gsv, "summarize_google_cookies", return_value={"valid_auth": True}),
                    mock.patch.object(gsv, "ensure_live_proxy_for_email", return_value={"proxy_port": 17934, "proxy_node": "n", "proxy_url": "http://127.0.0.1:17934"}),
                    mock.patch.object(gsv, "restore_v10_profile_bundle", return_value=False),
                    mock.patch.object(gsv, "inject_plaintext_cookies_v10"),
                    mock.patch.object(gsv, "_profile_has_any_app_auth", return_value=False),
                    mock.patch.object(gsv, "record_google_sso_success", return_value={"ok": True}),
                    mock.patch.object(pools, "ensure_recovery_display"),
                    mock.patch.object(pools.tempfile, "gettempdir", return_value="/not_temp_unit_root"),
                    mock.patch.object(pools, "_run_pool_slot_oauth_login", side_effect=_fake_oauth),
                ):
                    res_holder["res"] = pools.import_sealed_gmails_to_pool(
                        root,
                        "deepseek-web",
                        accounts=["acct2"],
                        verify_online=True,
                        interactive_handoff=True,
                        job_id="imp-preempt-1",
                        handoff_cb=lambda ev: h_events.append(ev),
                    )

            t_imp = _threading.Thread(target=_run_imp, daemon=True)
            t_imp.start()
            self.assertTrue(entered_first_handoff.wait(timeout=3.0))

            # Simulate job-jump preempting imp-preempt-1
            jumper_done = _threading.Event()
            def _jumper():
                with pools.acquire_recovery_handoff_slot(job_id="jumper-1", job_kind="relogin", account="acct9", email="a9@gmail.com"):
                    jumper_done.set()

            t_j = _threading.Thread(target=_jumper, daemon=True)
            t_j.start()
            time.sleep(0.08)
            p_res = pools.preempt_recovery_handoff(job_id="jumper-1", mode="preempt")
            self.assertTrue(p_res["ok"])
            self.assertTrue(jumper_done.wait(timeout=3.0))
            t_j.join(timeout=2.0)
            t_imp.join(timeout=5.0)
            self.assertEqual(res_holder["res"]["ok_count"], 1)
            self.assertEqual(attempts, [False, True, True])
            self.assertTrue(any(e.get("handoff_phase") == "queued" for e in h_events))
        pools.reset_recovery_handoff_coordinator()


    def test_import_sealed_gmails_zero_targets_populates_error(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "bots/deepseek-web/profiles").mkdir(parents=True, exist_ok=True)
            (root / "bots/deepseek-web/config.json").write_text('{"accounts": []}', encoding="utf-8")
            import google_sso_vault as gsv
            with (
                mock.patch("email_directory.list_email_directory", return_value={"emails": []}),
                mock.patch.object(gsv, "list_vault_accounts_summary", return_value=[]),
            ):
                started = pools.start_import_sealed_gmails_job(root, "deepseek-web", {"verify_online": True})
                jid = started["job"]["job_id"]
                snap = None
                for _ in range(30):
                    snap = pools.get_import_sealed_gmails_job(jid)["job"]
                    if snap["status"] != "running":
                        break
                    time.sleep(0.03)
            self.assertIsNotNone(snap)
            self.assertEqual(snap["done_count"], 0)
            self.assertIn("未找到", snap["error"])

    def test_deepseek_auto_login_wait_manual_preserves_google_sso_challenge_and_resumes(self):
        import importlib.util
        ds_script = UI_DIR.parent / "bots/deepseek-web/auto_login.py"
        spec = importlib.util.spec_from_file_location("ds_auto_login_test", str(ds_script))
        ds_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ds_mod)

        class _FakePage:
            def __init__(self):
                self.url = "https://chat.deepseek.com/sign_in"
                self.ready = False
                self.challenge_active = True
            def is_closed(self):
                return False
            def goto(self, url, **_kw):
                self.url = url
            def wait_for_timeout(self, _ms):
                # Once hCaptcha clears, user has finished dragging slider
                self.challenge_active = False
            def evaluate(self, _expr):
                return "DIV"

        pg = _FakePage()
        class _FakeCtx:
            def __init__(self, p):
                self.pages = [p]
            def add_cookies(self, _c): pass
            def new_page(self): return pg
            def close(self): pass

        class _FakePW:
            def __enter__(self): return self
            def __exit__(self, *a): return False

        sso_calls = []
        pw_calls = []
        def _fake_sso(ctx, page, acct, creds, **_kw):
            sso_calls.append(len(sso_calls))
            if len(sso_calls) == 1:
                return False, 4, "needs_human_verification: Google SSO 触发 hCaptcha", page
            pg.ready = True
            pg.url = "https://chat.deepseek.com/"
            return True, 0, "ready", page

        def _fake_pw(*a, **kw):
            pw_calls.append(1)
            return False, "wrong_password"

        with (
            mock.patch.object(ds_mod, "load_credentials_for_account", return_value={"email": "u@gmail.com", "raw_email": "u@gmail.com", "password": "secret-gmail-pw"}),
            mock.patch.object(ds_mod, "_resolve_login_proxies", return_value=[("http://127.0.0.1:17904", "test")]),
            mock.patch.object(ds_mod, "_seed_google_cookies_for_deepseek", return_value=[]),
            mock.patch.object(ds_mod, "launch_xvfb_or_env", return_value=({"DISPLAY": ":98"}, False, None)),
            mock.patch.object(ds_mod, "stop_xvfb"),
            mock.patch.object(ds_mod, "build_chrome_context", return_value=_FakeCtx(pg)),
            mock.patch.object(ds_mod, "_wait_waf_settle", return_value=(True, "rendered")),
            mock.patch.object(ds_mod, "_any_page_ready", side_effect=lambda c: pg if pg.ready else None),
            mock.patch.object(ds_mod, "_detect_challenge", side_effect=lambda p: "hCaptcha" if pg.challenge_active else ""),
            mock.patch.object(ds_mod, "visible_locator", return_value=object()),
            mock.patch.object(ds_mod, "_try_google_sso_flow", side_effect=_fake_sso),
            mock.patch.object(ds_mod, "_try_password_login", side_effect=_fake_pw),
            mock.patch.object(ds_mod, "_mark_ok"),
            mock.patch("patchright.sync_api.sync_playwright", return_value=_FakePW()),
        ):
            rc = ds_mod.auto_login("acct1", "u@gmail.com", headful=True, wait_manual=True, timeout_sec=10)

        self.assertEqual(rc, 0)
        self.assertEqual(pw_calls, [])
        self.assertEqual(len(sso_calls), 2)

    def test_codex_gateway_pool_fallback_surfaces_invalid_and_bus_zero_token_preflight(self) -> None:
        bin_dir = str(UI_DIR.parent / "bin")
        if bin_dir not in sys.path:
            sys.path.insert(0, bin_dir)
        import web_group_bus as wgb

        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "aigc"
            fake_home = Path(td) / "home"
            (root / "bots/chatgpt/state").mkdir(parents=True)
            (root / "state").mkdir(parents=True)
            (root / "workspace").mkdir(parents=True)
            (root / "bots/chatgpt/config.json").write_text(json.dumps({
                "strategy": "balance",
                "accounts": [{"name": "acct15", "enabled": False, "email": "a15@example.com", "note": "[isolated-to-leishen-gw]"}],
            }))
            gw_dir = fake_home / ".codex-gateway"
            pool_dir = gw_dir / "pool"
            (pool_dir / "state").mkdir(parents=True)
            (gw_dir / "config.json").write_text(json.dumps({"port": 8047, "chatgpt_pool_dir": str(pool_dir)}))
            (pool_dir / "config.json").write_text(json.dumps({
                "accounts": [
                    {"name": "acct15", "email": "a15@example.com", "plan": "free", "enabled": True},
                    {"name": "acct104", "email": "a104@outlook.com", "plan": "free", "enabled": True},
                ]
            }))
            (pool_dir / "state/accounts-status.json").write_text(json.dumps({
                "accounts": {
                    "acct15": {"state": "quota", "until": time.time() + 3600, "detail": "usage_limit_reached"},
                    "acct104": {"state": "invalid", "until": time.time() + 86400, "detail": "token_revoked"},
                }
            }))
            with mock.patch("pathlib.Path.home", return_value=fake_home), mock.patch.object(
                pools, "_codex_gateway_status", return_value={"online": True, "port": 8047, "usable_count": 0, "accounts": [], "models": [], "models_count": 0}
            ):
                detail = pools.read_pool_detail(root, "chatgpt", probe=True, include_seal=False)
            by_name = {r["name"]: r for r in detail["accounts"]}
            self.assertIn("acct104", by_name)
            self.assertEqual(by_name["acct104"]["status"], "invalid")
            self.assertEqual(detail["summary"]["total"], 2)

            room_res = wgb.create_room(root, title="t", members=["chatgpt"], captain="chatgpt")
            room_id = (room_res.get("room") or {}).get("room_id") or room_res["room_id"]
            called_solo = []
            async def _fake_solo(*a, **kw):
                called_solo.append(a)
                return {"ok": True, "reply": "OK"}
            async def _run_pf():
                with mock.patch.object(
                    solo, "list_solo_accounts", return_value=[{"name": "acct104", "group": "valid", "status": "ok"}]
                ), mock.patch.object(
                    solo, "_model_entry", return_value={"pool": "chatgpt", "is_web": False}
                ), mock.patch.object(
                    pools, "_codex_gateway_status", return_value={"online": True, "usable_count": 1, "accounts": [{"account": "acct104", "usable": True}]}
                ), mock.patch.object(wgb, "_call_solo_compat", side_effect=_fake_solo):
                    return await wgb.preflight_room_members(root, room_id, bots=["chatgpt"], emit_report=False)
            pf_out = asyncio.run(_run_pf())
            self.assertEqual(called_solo, [])
            self.assertTrue(pf_out["results"]["chatgpt"]["ok"])
            self.assertEqual(pf_out["results"]["chatgpt"]["account"], "acct104")




class TestPoolTruthAndStability(unittest.TestCase):
    def test_expired_cooldown_does_not_auto_resurrect_and_perm_errors_stay_invalid(self) -> None:
        now = time.time()
        st, rem, _ = pools._classify_account_state(
            {"name": "a1", "enabled": True},
            {"state": "cooldown", "until": now - 15, "detail": "rate limit"},
            now,
        )
        self.assertEqual(st, "cooldown")
        self.assertEqual(rem, 0)
        self.assertEqual(pools.classify_account_group({"enabled": True, "status": st, "cooldown_sec": rem}), "limited")

        st_q, rem_q, _ = pools._classify_account_state(
            {"name": "a2", "enabled": True},
            {"state": "quota", "until": now - 600, "detail": "Third-party quota reached."},
            now,
        )
        self.assertEqual(st_q, "quota")
        self.assertEqual(rem_q, 0)
        self.assertEqual(pools.classify_account_group({"enabled": True, "status": st_q, "cooldown_sec": rem_q}), "limited")

        for msg in (
            "This service has been disabled in this account for violation of Terms of Service.",
            "Eligibility check failed: Your current account is not eligible for Antigravity.",
            "Antigravity 账号 acct11 未就绪: http 400 Invalid Value",
        ):
            st_i, rem_i, _ = pools._classify_account_state(
                {"name": "a3", "enabled": True},
                {"state": "cooldown", "until": now - 30, "detail": msg},
                now,
            )
            self.assertEqual(st_i, "invalid")
            self.assertEqual(pools.classify_account_group({"enabled": True, "status": st_i, "cooldown_sec": rem_i}), "invalid")

    def test_bridge_cooldown_honors_newer_last_ok_and_blocks_expired_logged_out(self) -> None:
        now = time.time()
        # Newer last_ok supersedes older bridge cooldown
        st1, rem1, _ = pools._classify_account_state(
            {"name": "acct21", "enabled": True},
            {"state": "ok", "until": 0, "last_ok": now - 10},
            now,
            bridge_cd={"state": "logged_out", "until": now + 3600, "at": now - 600, "detail": "old err"},
        )
        self.assertEqual((st1, rem1), ("ok", 0))

        # Expired bridge logged_out without newer last_ok must stay invalid
        st2, rem2, _ = pools._classify_account_state(
            {"name": "acct22", "enabled": True},
            {"state": "ok", "until": 0, "last_ok": now - 900},
            now,
            bridge_cd={"state": "logged_out", "until": now - 30, "at": now - 600, "detail": "logged_out"},
        )
        self.assertEqual(st2, "logged_out")
        self.assertEqual(pools.classify_account_group({"enabled": True, "status": st2, "cooldown_sec": rem2}), "invalid")

    def test_codex_summary_only_matches_full_and_respects_disabled(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "aigc"
            fake_home = Path(td) / "home"
            (root / "bots/chatgpt/state").mkdir(parents=True)
            (root / "state").mkdir(parents=True)
            (root / "workspace").mkdir(parents=True)
            (root / "bots/chatgpt/config.json").write_text(json.dumps({
                "accounts": [
                    {"name": "acct104", "enabled": False, "email": "a104@outlook.com", "note": "[isolated-to-leishen-gw]"},
                    {"name": "acct105", "enabled": False, "email": "a105@outlook.com", "note": "[isolated-to-leishen-gw]"},
                ]
            }))
            gw_dir = fake_home / ".codex-gateway"
            pool_dir = gw_dir / "pool"
            (pool_dir / "state").mkdir(parents=True)
            (gw_dir / "config.json").write_text(json.dumps({"port": 8047, "chatgpt_pool_dir": str(pool_dir)}))
            (pool_dir / "config.json").write_text(json.dumps({
                "accounts": [
                    {"name": "acct104", "enabled": True, "email": "a104@outlook.com"},
                    {"name": "acct105", "enabled": False, "email": "a105@outlook.com"},
                ]
            }))
            (pool_dir / "state/accounts-status.json").write_text(json.dumps({
                "accounts": {
                    "acct104": {"state": "ok", "until": 0},
                    "acct105": {"state": "invalid", "until": time.time() + 86400, "detail": "account_deactivated"},
                }
            }))
            (gw_dir / "state.json").write_text(json.dumps({"accounts": {"acct104": {"state": "ok", "turns": 5}}}))
            snap = pools._codex_gateway_disk_snapshot(gw_dir)
            with mock.patch("pathlib.Path.home", return_value=fake_home), mock.patch.object(
                pools, "_codex_gateway_status", return_value=snap
            ):
                d_lite = pools.read_pool_detail(root, "chatgpt", probe=True, lite=True, include_seal=False)
                d_full = pools.read_pool_detail(root, "chatgpt", probe=True, lite=False, include_seal=False)
            self.assertEqual(d_lite["summary"], d_full["summary"])
            self.assertEqual(d_full["summary"]["ok"], 1)
            self.assertEqual(d_full["summary"]["disabled"], 1)

    def test_overview_summary_matches_pool_detail_parity(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "aigc"
            (root / "bots/gemini-web/state").mkdir(parents=True)
            (root / "state").mkdir(parents=True)
            (root / "workspace").mkdir(parents=True)
            now = int(time.time())
            (root / "bots/gemini-web/config.json").write_text(json.dumps({
                "accounts": [
                    {"name": "acct1", "enabled": True, "email": "g1@gmail.com"},
                    {"name": "acct2", "enabled": True, "email": "g2@gmail.com"},
                    {"name": "acct3", "enabled": True, "email": "g3@gmail.com"},
                    {"name": "acct4", "enabled": False, "email": "g4@gmail.com"},
                ]
            }))
            (root / "bots/gemini-web/state/accounts-status.json").write_text(json.dumps({
                "accounts": {
                    "acct1": {"state": "ok", "until": 0, "last_ok": now},
                    "acct2": {"state": "cooldown", "until": now - 10, "detail": "rate limit"},
                    "acct3": {"state": "invalid", "until": 0, "detail": "logged_out"},
                }
            }))
            all_pools = pools.list_all_pools(root, summary_only=True)
            gw = next(p for p in all_pools if p["pool"] == "gemini-web")
            detail = pools.read_pool_detail(root, "gemini-web", probe=True, lite=False, include_seal=False)
            self.assertEqual(gw["summary"], detail["summary"])
            self.assertEqual(gw["summary"]["ok"], 1)
            self.assertEqual(gw["summary"]["limited"], 1)
            self.assertEqual(gw["summary"]["invalid"], 1)
            self.assertEqual(gw["summary"]["disabled"], 1)


class TestUniversalGmailPoolImport(unittest.TestCase):
    def test_all_ten_pools_supported_with_unsealed_email_pw_2fa_and_dom_handoff(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for p in pools.POOL_ORDER:
                (root / "bots" / p / "profiles").mkdir(parents=True, exist_ok=True)
                (root / "bots" / p / "state").mkdir(parents=True, exist_ok=True)
                (root / "bots" / p / "config.json").write_text('{"accounts": []}', encoding="utf-8")
            (root / "state").mkdir(parents=True, exist_ok=True)
            (root / "workspace").mkdir(parents=True, exist_ok=True)

            # Verify shared indefinite wait helper never prematurely times out at 180s/240s when timeout <= 0
            shared_dir = Path(pools.__file__).resolve().parents[1] / "bots/shared"
            if str(shared_dir) not in sys.path:
                sys.path.insert(0, str(shared_dir))
            import google_web_sso as gws
            self.assertEqual(gws.effective_manual_wait_sec(0), 7200)
            self.assertEqual(gws.effective_manual_wait_sec(240), 240)

            import google_sso_vault as gsv
            # For CLI pool 'cursor' with an UNSEALED Gmail supplied with inline password + 2FA:
            # 1) inline creds persist, 2) pre-seal runs with manual_wait_sec=0, 3) headless failure escalates to wait_manual timeout=0 + DOM IPC
            preseal_calls = []
            oauth_calls = []

            sealed_state = {"done": False}
            def _fake_keepalive(_root, canon, **kw):
                preseal_calls.append((canon, kw.get("manual_wait_sec")))
                sealed_state["done"] = True
                return {"ok": True, "logged_in": True}

            def _fake_oauth(r, p, slot, em, **kw):
                oauth_calls.append((p, slot, em, kw.get("headful"), kw.get("wait_manual"), kw.get("timeout_sec"), kw.get("cmd_file_path")))
                if not kw.get("headful"):
                    return False, "needs_human_verification", "Cursor Cloudflare verify"
                return True, "ok", "cursor logged in"

            def _fake_load_vault(_r, _ce, **_kw):
                if sealed_state["done"]:
                    return [{"name": "SID", "value": "sealed_sid", "domain": ".google.com"}], {}
                return [], {}

            with (
                mock.patch("email_directory.list_email_directory", return_value={"emails": []}),
                mock.patch("email_directory.keepalive_gmail_account", side_effect=_fake_keepalive),
                mock.patch.object(gsv, "list_vault_accounts_summary", return_value=[]),
                mock.patch.object(gsv, "load_master_vault_cookies", side_effect=_fake_load_vault),
                mock.patch.object(gsv, "summarize_google_cookies", side_effect=lambda ck, **_kw: {"valid_auth": bool(ck), "has_root_sid": bool(ck), "max_exp": 0, "sid_names": [], "cookie_count": len(ck or [])}),
                mock.patch.object(gsv, "ensure_live_proxy_for_email", return_value={"proxy_port": 17911, "proxy_node": "n", "proxy_url": "http://127.0.0.1:17911"}),
                mock.patch.object(gsv, "restore_v10_profile_bundle", return_value=False),
                mock.patch.object(gsv, "inject_plaintext_cookies_v10"),
                mock.patch.object(gsv, "record_google_sso_success", return_value={"ok": True}),
                mock.patch.object(pools, "ensure_recovery_display"),
                mock.patch.object(pools, "_run_pool_slot_check", return_value=(False, "logged_out", "not logged in")),
                mock.patch.object(pools, "_run_pool_slot_oauth_login", side_effect=_fake_oauth),
                mock.patch.object(pools.tempfile, "gettempdir", return_value="/not_temp_unit_root"),
            ):
                job = pools.start_import_sealed_gmails_job(root, "cursor", {
                    "emails": ["freshcli@gmail.com"],
                    "password": "MyPassword99",
                    "totp_secret": "JBSWY3DPEHPK3PXP",
                    "verify_online": True,
                    "interactive_handoff": True,
                })["job"]
                jid = job["job_id"]
                snap = None
                for _ in range(50):
                    snap = pools.get_import_sealed_gmails_job(jid)["job"]
                    if snap["status"] != "running":
                        break
                    time.sleep(0.03)

            self.assertIsNotNone(snap)
            self.assertEqual(snap["status"], "done")
            self.assertEqual(snap["ok_count"], 1)
            self.assertEqual(preseal_calls, [("freshcli@gmail.com", 0)])
            self.assertEqual(len(oauth_calls), 2)
            # First attempt headless (75s), escalated handoff must have headful=True, wait_manual=True, timeout_sec=0 (no early auto-close!)
            self.assertEqual(oauth_calls[1][0], "cursor")
            self.assertTrue(oauth_calls[1][3])
            self.assertTrue(oauth_calls[1][4])
            self.assertEqual(oauth_calls[1][5], 0)
            self.assertIsNotNone(oauth_calls[1][6])

            # Check all 10 pools are accepted by _run_pool_slot_oauth_login dispatch (never returns unsupported pool)
            for p_name in pools.POOL_ORDER:
                with mock.patch("subprocess.Popen") as fake_popen:
                    fake_proc = mock.MagicMock()
                    fake_proc.stdout = iter([])
                    fake_proc.poll.return_value = 0
                    fake_proc.returncode = 0
                    fake_popen.return_value = fake_proc
                    if p_name == "chatgpt":
                        (root / "bots/chatgpt/bin").mkdir(parents=True, exist_ok=True)
                        (root / "bots/chatgpt/bin/auto_add_and_seed.py").write_text("#!/usr/bin/env python3\n", encoding="utf-8")
                    elif p_name == "workbuddy":
                        (root / "bots/workbuddy/bin").mkdir(parents=True, exist_ok=True)
                        (root / "bots/workbuddy/bin/gmail_oauth_login.py").write_text("#!/usr/bin/env python3\n", encoding="utf-8")
                    elif p_name == "antigravity":
                        (root / "bots/antigravity/bin").mkdir(parents=True, exist_ok=True)
                        (root / "bots/antigravity/bin/auto_add_and_seed.py").write_text("#!/usr/bin/env python3\n", encoding="utf-8")
                    elif p_name == "cursor":
                        (root / "bots/cursor/auto_login.py").write_text("#!/usr/bin/env python3\n", encoding="utf-8")
                    elif p_name == "claude":
                        (root / "bots/claude/claude_login.py").write_text("#!/usr/bin/env python3\n", encoding="utf-8")
                    elif p_name == "chatgpt-web":
                        (root / "bots/chatgpt-web/login_google.py").write_text("#!/usr/bin/env python3\n", encoding="utf-8")
                    elif p_name == "gemini-web":
                        (root / "bots/gemini-web/auto_login_google.py").write_text("#!/usr/bin/env python3\n", encoding="utf-8")
                    else:
                        (root / "bots" / p_name / "auto_login.py").write_text("#!/usr/bin/env python3\n", encoding="utf-8")
                    ok_d, st_d, _ = pools._run_pool_slot_oauth_login(root, p_name, "acct1", "u@gmail.com", headful=True, wait_manual=True, timeout_sec=0)
                    self.assertTrue(ok_d, f"{p_name} dispatch failed: {st_d}")
                    launched_cmd = fake_popen.call_args[0][0]
                    self.assertIn("--timeout", launched_cmd)
                    idx_t = launched_cmd.index("--timeout")
                    self.assertEqual(launched_cmd[idx_t + 1], "0")



    def test_import_handoff_cmd_ipc_complete_and_cancel_stops_loop(self):
        import threading
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_tmp = root / "_fake_tmp"
            fake_tmp.mkdir(parents=True, exist_ok=True)
            pools._SEALED_IMPORT_JOBS.clear()
            entered = threading.Event()
            release = threading.Event()
            processed_emails = []

            def _fake_oauth(r, p, slot, em, **kw):
                processed_emails.append(em)
                cmd_p = kw.get("cmd_file_path")
                if em == "u1@gmail.com" and kw.get("headful") and cmd_p:
                    entered.set()
                    dl = time.time() + 4.0
                    while time.time() < dl and not Path(cmd_p).is_file():
                        time.sleep(0.02)
                    if Path(cmd_p).is_file():
                        req = json.loads(Path(cmd_p).read_text(encoding="utf-8"))
                        Path(str(cmd_p) + ".resp").write_text(
                            json.dumps({"req_id": req.get("req_id"), "ok": True, "completed": True, "message": "ok"}),
                            encoding="utf-8",
                        )
                    release.wait(timeout=3.0)
                    return False, "cancelled", "user closed window"
                if not kw.get("headful"):
                    return False, "needs_human_verification", "verify"
                return True, "ok", "done"

            sealed_ck = [{"name": "SID", "value": "sealed_sid", "domain": ".google.com"}]
            with (
                mock.patch("email_directory.list_email_directory", return_value={"emails": [
                    {"canonical_email": "u1@gmail.com", "display_email": "u1@gmail.com", "provider": "gmail", "gmail_session": {"seal_level": "sealed", "seal_checks": {"master_sid": True}}},
                    {"canonical_email": "u2@gmail.com", "display_email": "u2@gmail.com", "provider": "gmail", "gmail_session": {"seal_level": "sealed", "seal_checks": {"master_sid": True}}},
                ]}),
                mock.patch("google_sso_vault.list_vault_accounts_summary", return_value=[]),
                mock.patch("google_sso_vault.load_master_vault_cookies", return_value=(sealed_ck, {})),
                mock.patch("google_sso_vault.summarize_google_cookies", return_value={"valid_auth": True, "has_root_sid": True, "max_exp": 0, "sid_names": ["SID"], "cookie_count": 1}),
                mock.patch("google_sso_vault.ensure_live_proxy_for_email", return_value={"proxy_port": 17911, "proxy_node": "n", "proxy_url": "http://127.0.0.1:17911"}),
                mock.patch("google_sso_vault.restore_v10_profile_bundle", return_value=False),
                mock.patch("google_sso_vault.inject_plaintext_cookies_v10"),
                mock.patch.object(pools, "ensure_recovery_display"),
                mock.patch.object(pools, "_run_pool_slot_check", return_value=(False, "logged_out", "offline")),
                mock.patch.object(pools, "_run_pool_slot_oauth_login", side_effect=_fake_oauth),
                mock.patch.object(pools.tempfile, "gettempdir", return_value=str(fake_tmp)),
            ):
                job = pools.start_import_sealed_gmails_job(root, "deepseek-web", {
                    "emails": ["u1@gmail.com", "u2@gmail.com"],
                    "verify_online": True,
                    "interactive_handoff": True,
                })["job"]
                jid = job["job_id"]
                self.assertTrue(entered.wait(timeout=3.5))
                act_res = pools.execute_import_sealed_gmails_handoff_action(jid, {"kind": "complete"})
                self.assertTrue(act_res.get("ok"), act_res)
                self.assertTrue(act_res.get("completed"), act_res)
                pools.cancel_import_sealed_gmails_job(jid)
                release.set()
                snap = None
                for _ in range(50):
                    snap = pools.get_import_sealed_gmails_job(jid)["job"]
                    if snap["status"] != "running":
                        break
                    time.sleep(0.03)
            self.assertEqual(snap["status"], "cancelled")
            self.assertNotIn("u2@gmail.com", processed_emails)

    def test_google_sso_vault_clean_proxy_and_import_pins_before_verify(self) -> None:
        import google_sso_vault as gsv  # type: ignore

        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "aigc"
            (root / "bots/google-web/state").mkdir(parents=True)
            (root / "state").mkdir(parents=True)
            (root / "workspace").mkdir(parents=True)
            (root / "bots/google-web/config.json").write_text(json.dumps({"accounts": []}), encoding="utf-8")

            fake_map = {
                17902: "🇯🇵AWS日本01 | 电信移动联通推荐",
                17910: "🇺🇸美国圣何塞05 | 三网推荐",
                17954: "🇺🇸美国圣何塞06 | 三网推荐",
            }
            with mock.patch.object(gsv, "_load_clash_port_node_map", return_value=fake_map),                  mock.patch.object(gsv, "_listening_clash_ports", return_value=[17902, 17910, 17954]):
                pin_auto = gsv.resolve_pinned_proxy(root, "freshuser@gmail.com", auto_assign=True)
                self.assertIn(pin_auto["proxy_port"], (17910, 17954))
                self.assertNotEqual(pin_auto["proxy_port"], 17902)

                pin_match = gsv.resolve_pinned_proxy(
                    root,
                    "freshuser@gmail.com",
                    auto_assign=True,
                    preferred_node="🇺🇸美国圣何塞06 | 三网推荐",
                )
                self.assertEqual(pin_match["proxy_port"], 17954)
                self.assertEqual(pin_match["proxy_node"], "🇺🇸美国圣何塞06 | 三网推荐")

            seen_cfg_during_verify: list[dict] = []

            def _fake_verify(rt: Path, pool: str, slot: str):
                cfg_now = json.loads((rt / "bots/google-web/config.json").read_text(encoding="utf-8"))
                row = next(a for a in cfg_now["accounts"] if a["name"] == slot)
                seen_cfg_during_verify.append(dict(row))
                return True, "ok", "checked"

            with mock.patch.dict("os.environ", {"AGUI_FORCE_SESSION_VERIFY": "1"}), \
                 mock.patch.object(gsv, "_load_clash_port_node_map", return_value=fake_map), \
                 mock.patch.object(gsv, "_listening_clash_ports", return_value=[17902, 17910, 17954]), \
                 mock.patch.object(pools, "_verify_imported_web_session", side_effect=_fake_verify):
                res = pools.import_pool_session(
                    root,
                    "google-web",
                    email="fresh2@gmail.com",
                    proxy_node="🇺🇸美国圣何塞05 | 三网推荐",
                    info_json={
                        "cookies": [
                            {"name": "SID", "value": "s1", "domain": ".google.com", "path": "/", "secure": True},
                            {"name": "__Secure-1PSID", "value": "p1", "domain": ".google.com", "path": "/", "secure": True},
                        ],
                        "origins": [
                            {"origin": "https://www.google.com", "localStorage": [{"name": "aim_test", "value": "ok"}]}
                        ],
                    },
                )
            self.assertTrue(res["ok"])
            self.assertTrue(seen_cfg_during_verify)
            self.assertEqual(seen_cfg_during_verify[0].get("proxy_port"), 17910)
            self.assertEqual(seen_cfg_during_verify[0].get("proxy_node"), "🇺🇸美国圣何塞05 | 三网推荐")
            master_doc = json.loads((root / "state/google_sso_vault/fresh2/master_state.json").read_text(encoding="utf-8"))
            self.assertEqual(len(master_doc.get("origins") or []), 1)
            self.assertEqual(master_doc["origins"][0]["origin"], "https://www.google.com")


    def test_universal_open_pool_account_and_remote_sessions(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pools._OPEN_DESKTOP_SESSIONS.clear()
            for p_name in pools.POOL_ORDER:
                bot_p = root / "bots" / p_name
                (bot_p / "profiles" / "acct1").mkdir(parents=True, exist_ok=True)
                cfg = {"accounts": [{"name": "acct1", "enabled": True, "email": f"{p_name}@gmail.com"}]}
                if p_name == "deepseek-web":
                    cfg["accounts"][0]["proxy_port"] = 7890
                (bot_p / "config.json").write_text(json.dumps(cfg), encoding="utf-8")

            launched_cmds = []
            fake_proc = mock.MagicMock()
            fake_proc.pid = 424242
            fake_proc.poll.return_value = None
            fake_proc.returncode = None

            with (
                mock.patch.object(pools, "ensure_recovery_display", return_value={"ok": True, "display": ":98"}),
                mock.patch.object(pools, "_resolve_chrome_binary", return_value="/opt/google/chrome/chrome"),
                mock.patch.object(pools, "_open_alloc_free_port", return_value=45123),
                mock.patch.object(pools, "_cdp_json_targets", return_value=[{"url": "https://chat.deepseek.com/sign_in", "title": "DeepSeek"}]),
                mock.patch.object(pools, "_focus_pid_x11_window", return_value=True),
                mock.patch("google_sso_vault.resolve_pinned_proxy", return_value={"proxy_url": "http://127.0.0.1:17903"}),
                mock.patch("google_sso_vault.load_master_vault_cookies", return_value=([], {})),
                mock.patch("google_sso_vault.inspect_chrome_cookies_summary", return_value={"has_db": False}),
                mock.patch("google_sso_vault._active_chrome_owns_profile", side_effect=lambda pd: "gemini-web" in str(pd)),
                mock.patch("subprocess.Popen", side_effect=lambda cmd, **_kw: launched_cmds.append(cmd) or fake_proc),
            ):
                # Test deepseek-web sets --lang=en-US and rejects :7890
                res_ds = pools.open_pool_account_on_desktop(root, "deepseek-web", "acct1")
                self.assertTrue(res_ds["ok"])
                self.assertFalse(res_ds["session"]["cloned_readonly"])
                cmd_ds = launched_cmds[-1]
                self.assertIn("--lang=en-US", cmd_ds)
                self.assertNotIn("--proxy-server=http://127.0.0.1:7890", cmd_ds)

                # Test locked profile uses readonly clone without touching bridge lock
                res_gm = pools.open_pool_account_on_desktop(root, "gemini-web", "acct1")
                self.assertTrue(res_gm["ok"])
                self.assertTrue(res_gm["session"]["cloned_readonly"])
                clone_dir = Path(res_gm["session"]["launch_profile_dir"])
                self.assertTrue(clone_dir.is_dir())

                # List active sessions
                listed = pools.list_open_desktop_sessions(root)
                self.assertEqual(len(listed["sessions"]), 2)

                # Close readonly clone cleans up clone dir
                sid_gm = res_gm["session"]["session_id"]
                cls_res = pools.action_open_desktop_session(root, sid_gm, {"kind": "close"})
                self.assertTrue(cls_res["closed"])
                self.assertFalse(clone_dir.exists())

                # Clean remaining session
                pools.action_open_desktop_session(root, res_ds["session"]["session_id"], {"kind": "close"})

    def test_cf_wall_limited_expired_recovers_and_desktop_close_sync(self):
        now = time.time()
        # Active cf_wall -> limited (NOT invalid)
        st_active, rem_active, _ = pools._classify_account_state(
            {"name": "a_cf", "enabled": True},
            {"state": "cf_wall", "until": now + 240, "detail": "cf_wall"},
            now,
        )
        self.assertEqual(st_active, "cf_wall")
        self.assertGreater(rem_active, 0)
        self.assertEqual(
            pools.classify_account_group({"enabled": True, "status": st_active, "cooldown_sec": rem_active}),
            "limited",
        )
        # Expired cf_wall stays limited (never fake ok/valid without real session verification)
        st_exp, rem_exp, _ = pools._classify_account_state(
            {"name": "a_cf", "enabled": True},
            {"state": "cf_wall", "until": now - 10, "detail": "cf_wall"},
            now,
        )
        self.assertEqual(st_exp, "cf_wall")
        self.assertEqual(rem_exp, 0)
        self.assertEqual(
            pools.classify_account_group({"enabled": True, "status": st_exp, "cooldown_sec": rem_exp}),
            "limited",
        )

        # Remote desktop close with page_ready + session cookie syncs invalid -> ok
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pools._OPEN_DESKTOP_SESSIONS.clear()
            (root / "bots/chatgpt-web/profiles/acct3").mkdir(parents=True, exist_ok=True)
            (root / "bots/chatgpt-web/state").mkdir(parents=True, exist_ok=True)
            (root / "bots/chatgpt-web/config.json").write_text(
                json.dumps({"accounts": [{"name": "acct3", "enabled": True, "email": "a3@gmail.com"}]}),
                encoding="utf-8",
            )
            (root / "bots/chatgpt-web/state/accounts-status.json").write_text(
                json.dumps({"accounts": {"acct3": {"state": "cf_wall", "until": now + 3600, "detail": "cf_wall"}}}),
                encoding="utf-8",
            )
            fake_proc = mock.MagicMock()
            fake_proc.pid = 515151
            fake_proc.poll.return_value = None
            fake_proc.returncode = None
            with (
                mock.patch.object(pools, "ensure_recovery_display", return_value={"ok": True, "display": ":98"}),
                mock.patch.object(pools, "_resolve_chrome_binary", return_value="/opt/google/chrome/chrome"),
                mock.patch.object(pools, "_open_alloc_free_port", return_value=45129),
                mock.patch.object(pools, "_cdp_json_targets", return_value=[{"url": "https://chatgpt.com/", "title": "ChatGPT"}]),
                mock.patch.object(pools, "_focus_pid_x11_window", return_value=True),
                mock.patch("google_sso_vault._profile_has_any_app_auth", return_value=True),
                mock.patch("google_sso_vault.resolve_pinned_proxy", return_value={"proxy_url": "http://127.0.0.1:17916"}),
                mock.patch("google_sso_vault.load_master_vault_cookies", return_value=([], {})),
                mock.patch("google_sso_vault.inspect_chrome_cookies_summary", return_value={"has_db": True}),
                mock.patch("google_sso_vault._active_chrome_owns_profile", return_value=False),
                mock.patch("subprocess.Popen", return_value=fake_proc),
            ):
                opened = pools.open_pool_account_on_desktop(root, "chatgpt-web", "acct3")
                self.assertTrue(opened["ok"])
                sid = opened["session"]["session_id"]
                pools.action_open_desktop_session(root, sid, {"kind": "close"})
            st_after = json.loads((root / "bots/chatgpt-web/state/accounts-status.json").read_text(encoding="utf-8"))
            self.assertEqual(st_after["accounts"]["acct3"]["state"], "ok")

            # Summary vs detail count parity on workbuddy with isolated fake gateway
            fake_home = Path(tmp) / "fake_home"
            (fake_home / ".wb-gateway").mkdir(parents=True, exist_ok=True)
            (fake_home / ".wb-gateway/config.json").write_text(json.dumps({"port": 8046}), encoding="utf-8")
            (root / "bots/workbuddy/state").mkdir(parents=True, exist_ok=True)
            (root / "bots/workbuddy/config.json").write_text(
                json.dumps({"accounts": [{"name": "wb1", "enabled": True}, {"name": "wb2", "enabled": True}]}),
                encoding="utf-8",
            )
            fake_wb = {
                "online": True, "port": 8046, "tunnel_url": "", "api_key_masked": "x",
                "accounts": [
                    {"slug": "wb1", "available": True, "last_status": "ok_200", "success_count": 3},
                    {"slug": "wb2", "available": False, "last_status": "invalid", "last_error": "token_revoked"},
                ],
                "models": [], "models_count": 0, "routes": [], "rules": [],
                "workbuddy_tier_counts": pools._wb_tier_counts_from_models([]),
            }
            with mock.patch.dict(os.environ, {"BOTS_REAL_HOME": str(fake_home)}), mock.patch.object(pools, "_wb_gateway_status", return_value=fake_wb):
                all_sum = {x["pool"]: x for x in pools.list_all_pools(root, summary_only=True)}
                wb_det = pools.read_pool_detail(root, "workbuddy", probe=True, include_seal=False)
            self.assertEqual(wb_det["summary"]["valid"], 1)
            self.assertEqual(all_sum["workbuddy"]["summary"]["valid"], wb_det["summary"]["valid"])
            self.assertEqual(all_sum["workbuddy"]["summary"]["total"], wb_det["summary"]["total"])

            # Web pool valid gate: chatgpt-web profile marked ok WITHOUT session-token must NOT count as valid in summary OR detail
            (root / "bots/chatgpt-web/profiles/acct_fake/Default").mkdir(parents=True, exist_ok=True)
            (root / "bots/chatgpt-web/profiles/acct_fake/storage_state.json").write_text(
                json.dumps({"cookies": [{"name": "cf_clearance", "value": "anon", "domain": ".chatgpt.com", "path": "/"}], "origins": []}),
                encoding="utf-8",
            )
            (root / "bots/chatgpt-web/config.json").write_text(
                json.dumps({"accounts": [{"name": "acct_fake", "enabled": True, "email": "fake@gmail.com", "proxy_port": 17916}]}),
                encoding="utf-8",
            )
            (root / "bots/chatgpt-web/state/accounts-status.json").write_text(
                json.dumps({"accounts": {"acct_fake": {"state": "ok", "until": 0, "detail": "synced_from_gmail_vault"}}}),
                encoding="utf-8",
            )
            with mock.patch("google_sso_vault._profile_has_any_app_auth", return_value=False):
                ov_fake = {x["pool"]: x for x in pools.list_all_pools(root, summary_only=True)}
                dt_fake = pools.read_pool_detail(root, "chatgpt-web", probe=True, lite=False, include_seal=False)
            self.assertEqual(ov_fake["chatgpt-web"]["summary"]["valid"], 0)
            self.assertEqual(dt_fake["summary"]["valid"], 0)
            self.assertEqual(dt_fake["accounts"][0]["status"], "logged_out")

            # _copy_readonly_profile_for_view preserves WAL + open_pool_account_on_desktop preserves config proxy_port
            (root / "bots/chatgpt-web/profiles/acct_real/Default").mkdir(parents=True, exist_ok=True)
            (root / "bots/chatgpt-web/profiles/acct_real/Default/Cookies").write_bytes(b"db")
            (root / "bots/chatgpt-web/profiles/acct_real/Default/Cookies-wal").write_bytes(b"wal")
            (root / "bots/chatgpt-web/config.json").write_text(
                json.dumps({"accounts": [{"name": "acct_real", "enabled": True, "email": "real@gmail.com", "proxy_port": 17920}]}),
                encoding="utf-8",
            )
            (root / "bots/chatgpt-web/state/accounts-status.json").write_text(json.dumps({"accounts": {}}), encoding="utf-8")
            launched_cmds = []
            with (
                mock.patch.object(pools, "ensure_recovery_display", return_value={"ok": True, "display": ":98"}),
                mock.patch.object(pools, "_resolve_chrome_binary", return_value="/opt/google/chrome/chrome"),
                mock.patch.object(pools, "_open_alloc_free_port", return_value=45133),
                mock.patch.object(pools, "_cdp_json_targets", return_value=[{"url": "https://chatgpt.com/", "title": "ChatGPT"}]),
                mock.patch.object(pools, "_focus_pid_x11_window", return_value=True),
                mock.patch("google_sso_vault.resolve_pinned_proxy", return_value={"proxy_url": "http://127.0.0.1:17910"}) as mock_pin,
                mock.patch("google_sso_vault.load_master_vault_cookies", return_value=([{"name": "SID", "value": "x", "domain": ".google.com"}], {})),
                mock.patch("google_sso_vault.inspect_chrome_cookies_summary", return_value={"has_db": True, "google_root_sid": False, "prefixes": ["v10"]}),
                mock.patch("google_sso_vault._profile_has_any_app_auth", return_value=True),
                mock.patch("google_sso_vault.inject_plaintext_cookies_v10") as mock_inj,
                mock.patch("google_sso_vault._active_chrome_owns_profile", return_value=True),
                mock.patch("subprocess.Popen", side_effect=lambda cmd, **_kw: launched_cmds.append(cmd) or fake_proc),
            ):
                opened_real = pools.open_pool_account_on_desktop(root, "chatgpt-web", "acct_real")
                view_p = Path(opened_real["session"]["launch_profile_dir"])
                self.assertTrue((view_p / "Default/Cookies-wal").is_file())
                self.assertIn("--proxy-server=http://127.0.0.1:17920", launched_cmds[-1])
                mock_pin.assert_not_called()
                mock_inj.assert_not_called()
                pools.action_open_desktop_session(root, opened_real["session"]["session_id"], {"kind": "close"})

    def test_open_email_on_desktop_hydrates_and_normalizes(self):
        import pools_helper as pools  # type: ignore

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "bots").mkdir(parents=True, exist_ok=True)
            (root / "state/email_web_profiles/gmail/sealeduser/Default").mkdir(parents=True, exist_ok=True)
            (root / "state/email_web_profiles/gmail/sealeduser/Default/Preferences").write_text(
                json.dumps({"profile": {"exit_type": "Crashed", "exited_cleanly": False}}),
                encoding="utf-8",
            )
            fake_proc = mock.Mock()
            fake_proc.pid = 77665
            fake_proc.poll.return_value = None
            launched_cmds = []
            fake_rec = (
                "sealeduser@gmail.com",
                {
                    "canonical_email": "sealeduser@gmail.com",
                    "slug": "sealeduser",
                    "provider": "gmail",
                    "vault": {"proxy_port": 17953},
                    "cred": {"password": "pw", "totp_secret": ""},
                },
                {},
            )
            with (
                mock.patch.object(pools, "ensure_recovery_display", return_value={"ok": True, "display": ":98"}),
                mock.patch.object(pools, "_resolve_chrome_binary", return_value="/opt/google/chrome/chrome"),
                mock.patch.object(pools, "_open_alloc_free_port", return_value=45199),
                mock.patch.object(
                    pools,
                    "_cdp_json_targets",
                    return_value=[{"url": "https://mail.google.com/mail/u/0/#inbox", "title": "Inbox - sealeduser@gmail.com"}],
                ),
                mock.patch.object(pools, "_focus_pid_x11_window", return_value=True),
                mock.patch("email_directory._resolve_email_record", return_value=fake_rec),
                mock.patch("email_directory._pick_proxy_url", return_value="http://127.0.0.1:17953"),
                mock.patch("email_directory._inspect_chrome_google_cookies", return_value={"has_cookies": True}),
                mock.patch("email_directory._save_gmail_session_record"),
                mock.patch("google_sso_vault.terminate_chrome_owning_profile", return_value=[]) as mock_term,
                mock.patch("google_sso_vault.merge_freshest_google_cookies_into_profile", return_value={"ok": True, "updated": True}) as mock_merge,
                mock.patch("google_sso_vault._active_chrome_owns_profile", return_value=False),
                mock.patch("subprocess.Popen", side_effect=lambda cmd, **_kw: launched_cmds.append(cmd) or fake_proc),
            ):
                res = pools.open_email_on_desktop(root, {"email": "sealeduser@gmail.com", "target": "recovery"})
                self.assertTrue(res.get("ok"))
                self.assertEqual(res["session"]["pool"], "email")
                self.assertEqual(res["session"]["email"], "sealeduser@gmail.com")
                self.assertEqual(res["session"]["login_hint"], "page_ready")
                mock_term.assert_called_once()
                mock_merge.assert_called_once()
                self.assertIn("--disable-session-crashed-bubble", launched_cmds[-1])
                self.assertIn("--proxy-server=http://127.0.0.1:17953", launched_cmds[-1])
                pdoc = json.loads((root / "state/email_web_profiles/gmail/sealeduser/Default/Preferences").read_text(encoding="utf-8"))
                self.assertEqual(pdoc["profile"]["exit_type"], "Normal")
                self.assertTrue(pdoc["profile"]["exited_cleanly"])
                pools.action_open_desktop_session(root, res["session"]["session_id"], {"kind": "close"})


    def test_x98_handoff_isolation_focus_and_hex_window_ids(self) -> None:
        import pools_helper as pools  # type: ignore

        pools.reset_recovery_handoff_coordinator(max_slots=1)
        xd_calls: list[list[str]] = []

        def _fake_subproc(cmd, **_kw):
            xd_calls.append(list(cmd))
            if len(cmd) >= 3 and cmd[1] == "search" and "--name" in cmd:
                return mock.Mock(returncode=0, stdout="14680067\n", stderr="")
            if len(cmd) >= 3 and cmd[1] == "getwindowname":
                return mock.Mock(returncode=0, stdout="Privacy Policy - Google Chrome\n", stderr="")
            if len(cmd) >= 3 and cmd[1] == "getwindowgeometry":
                return mock.Mock(returncode=0, stdout="WIDTH=1420\nHEIGHT=880\n", stderr="")
            return mock.Mock(returncode=0, stdout="", stderr="")

        try:
            with (
                mock.patch.object(pools.shutil, "which", side_effect=lambda name, **_kw: "/usr/bin/xdotool" if name == "xdotool" else None),
                mock.patch.object(pools, "_x11_socket_ready", return_value=True),
                mock.patch.object(pools.subprocess, "run", side_effect=_fake_subproc),
            ):
                wins = pools._list_x11_windows(":98")
                self.assertEqual(wins, [{"id": "0x00e00003", "title": "Privacy Policy - Google Chrome"}])

                with pools.acquire_recovery_handoff_slot(
                    job_id="iso-test-1",
                    job_kind="import_sealed_gmails",
                    pool="workbuddy",
                    account="cb-demosync01",
                    email="demosync01@gmail.com",
                    isolate_x98=True,
                ):
                    self.assertIn(["/usr/bin/xdotool", "windowunmap", "14680067"], xd_calls)
                self.assertIn(["/usr/bin/xdotool", "windowmap", "14680067"], xd_calls)

            # _focus_pid_x11_window must NOT blindly grab unrelated chrome windows when profile/pid doesn't match
            wrong_calls: list[list[str]] = []
            with (
                mock.patch.object(pools.shutil, "which", return_value="/usr/bin/xdotool"),
                mock.patch.object(pools, "_x11_socket_ready", return_value=True),
                mock.patch.object(pools, "_collect_proc_descendant_pids", return_value=[999999]),
                mock.patch.object(pools.subprocess, "run", side_effect=lambda cmd, **_kw: wrong_calls.append(list(cmd)) or mock.Mock(returncode=1, stdout="", stderr="")),
            ):
                ok_f = pools._focus_pid_x11_window(":98", 999999, profile_dir="/tmp/nonexistent-profile")
                self.assertFalse(ok_f)
                self.assertFalse(any("--class" in c and "chrome" in c for c in wrong_calls))
        finally:
            pools.reset_recovery_handoff_coordinator()

    def test_google_web_sso_challenge_dp_and_spanish_localization(self) -> None:
        shared_dir = str(Path(__file__).resolve().parents[2] / "bots/shared")
        if shared_dir not in sys.path:
            sys.path.insert(0, shared_dir)
        import google_web_sso as gws  # type: ignore

        class _FakeLoc:
            def __init__(self, visible: bool = False, text: str = "", clicks: list[str] | None = None, name: str = ""):
                self._vis = visible
                self._clicks = clicks
                self._name = name
            @property
            def first(self):
                return self
            def count(self):
                return 1 if self._vis else 0
            def is_visible(self, timeout=None):
                return self._vis
            def wait_for(self, state="visible", timeout=1200):
                if not self._vis:
                    raise TimeoutError("not visible")
            def click(self, timeout=2000):
                if self._clicks is not None:
                    self._clicks.append(self._name)

        class _FakePage:
            def __init__(self, url: str, body: str, buttons: dict[str, bool] | None = None):
                self.url = url
                self._body = body
                self._buttons = buttons or {}
                self.clicks: list[str] = []
                self.context = mock.Mock()
            def inner_text(self, sel, timeout=3000):
                return self._body
            def title(self):
                return "Acceso: Cuentas de Google"
            def locator(self, sel: str):
                for key, vis in self._buttons.items():
                    if key in sel and vis:
                        return _FakeLoc(visible=True, clicks=self.clicks, name=key)
                return _FakeLoc(visible=False)
            def wait_for_timeout(self, ms):
                pass

        dp_body = "Verifica que eres tú. Revisa tu POCO F6. Presiona Sí en la notificación. Más formas de verificación"
        pg_dp = _FakePage("https://accounts.google.com/v3/signin/challenge/dp?hl=es", dp_body)
        self.assertTrue(gws.is_human_challenge_active(pg_dp))
        self.assertFalse(gws.has_automatable_google_step(pg_dp, {"email": "demosync01@gmail.com"}, {}))

        ok, rc, det = gws.step_google_oauth(
            pg_dp,
            "cb-demosync01",
            {"email": "demosync01@gmail.com"},
            root=Path("/tmp"),
            timeout_sec=30,
            is_target_ready=lambda _p: False,
            pause_on_challenge=True,
        )
        self.assertFalse(ok)
        self.assertEqual(rc, 2)
        self.assertIn("google_qr_verify", det)


if __name__ == "__main__":
    unittest.main()
