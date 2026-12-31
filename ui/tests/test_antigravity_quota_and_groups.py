#!/usr/bin/env python3
"""Unit & integration tests for Antigravity concurrent quota refresh and business groups."""
from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest import mock

from aiohttp.test_utils import AioHTTPTestCase, unittest_run_loop

UI_DIR = Path(__file__).resolve().parents[1]
if str(UI_DIR) not in sys.path:
    sys.path.insert(0, str(UI_DIR))

import antigravity_plus as agy_plus  # noqa: E402
import pools_helper as pools  # noqa: E402
import server as ui_server  # noqa: E402


class TestAntigravityQuotaAndGroups(AioHTTPTestCase):
    async def get_application(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tmpdir.name)
        for sub in ("state", "rules", "logs", "workspace", "bots/antigravity/state"):
            (self.root / sub).mkdir(parents=True, exist_ok=True)
        (self.root / "bots/antigravity/config.json").write_text(
            json.dumps({
                "accounts": [
                    {"name": "acct1", "email": "a1@example.com", "enabled": True, "mode": "home"},
                    {"name": "acct2", "email": "a2@example.com", "enabled": False, "mode": "home"},
                    {"name": "acct3", "email": "a3@example.com", "enabled": True, "mode": "home"},
                ]
            }),
            encoding="utf-8",
        )
        self.gw = ui_server.AiGroupChatUiApp(self.root, require_auth=False, trust_local=True)
        return self.gw.build_app()

    async def tearDownAsync(self):
        await super().tearDownAsync()
        self.tmpdir.cleanup()

    @unittest_run_loop
    async def test_group_crud_assign_and_delete_including_non_config(self):
        # Create group
        r = await self.client.request("POST", "/api/pools/antigravity/groups", json={"action": "upsert", "name": "g2g"})
        self.assertEqual(r.status, 200)
        data = await r.json()
        self.assertEqual([g["name"] for g in data["groups"]], ["g2g"])

        # Assign multiple accounts (including a synthetic/cockpit account not in config.json)
        r2 = await self.client.request(
            "POST",
            "/api/pools/antigravity/groups",
            json={"action": "assign", "group": "g2g", "accounts": ["acct1", "acct3", "cockpit_xyz"]},
        )
        self.assertEqual(r2.status, 200)
        d2 = await r2.json()
        self.assertEqual(d2["updated_accounts"], 3)
        self.assertEqual(d2["groups"][0]["count"], 3)
        self.assertEqual(agy_plus.load_account_group_map(self.root), {"cockpit_xyz": "g2g"})

        # Rename group
        r3 = await self.client.request(
            "POST",
            "/api/pools/antigravity/groups",
            json={"action": "rename", "old_name": "g2g", "new_name": "主力-Pro"},
        )
        self.assertEqual(r3.status, 200)
        d3 = await r3.json()
        self.assertEqual([g["name"] for g in d3["groups"]], ["主力-Pro"])
        self.assertEqual(d3["groups"][0]["count"], 3)
        self.assertEqual(agy_plus.load_account_group_map(self.root), {"cockpit_xyz": "主力-Pro"})

        # Delete group clears both config accounts and account_groups map
        r4 = await self.client.request(
            "POST",
            "/api/pools/antigravity/groups",
            json={"action": "delete", "name": "主力-Pro"},
        )
        self.assertEqual(r4.status, 200)
        d4 = await r4.json()
        self.assertEqual(d4["groups"], [])
        self.assertEqual(d4["cleared_accounts"], 3)
        self.assertEqual(agy_plus.load_account_group_map(self.root), {})

    @unittest_run_loop
    async def test_concurrent_quota_refresh_async_job_and_force_all(self):
        active_now = 0
        max_seen = 0
        lock = threading.Lock()
        seen_accts = []

        def fake_probe(root, bot_dir, acct_cfg, st_rec, prev_cap, *, proxy_url, cockpit_token=None, skip_ecs_refresh=False, probe_cli_models=None):
            nonlocal active_now, max_seen
            with lock:
                active_now += 1
                max_seen = max(max_seen, active_now)
                seen_accts.append(acct_cfg["name"])
            time.sleep(0.08)
            with lock:
                active_now -= 1
            return {
                "account": acct_cfg["name"],
                "email": acct_cfg.get("email", ""),
                "ok": True,
                "cap": {
                    "email": acct_cfg.get("email", ""),
                    "quota_groups": [{"id": "gemini", "name": "Gemini Models", "windows": [{"period": "5h", "percentage": 95.0}]}],
                    "quota_summary": {"gemini_5h": 95.0, "gemini_weekly": 99.0, "gemini_effective": 95.0},
                    "quota_updated_at": time.time(),
                },
                "subscription_tier": "g1-pro-tier",
                "quota_summary": {"gemini_5h": 95.0, "gemini_weekly": 99.0, "gemini_effective": 95.0},
                "error_code": "",
                "error_message": "",
                "validation_url": "",
                "appeal_url": "",
            }

        with (
            mock.patch.object(pools, "_probe_single_antigravity_quota", side_effect=fake_probe),
            mock.patch.object(pools, "_batch_sync_antigravity_ecs_tokens", return_value=False),
            mock.patch.object(pools, "_load_host_companion", return_value=None),
        ):
            r = await self.client.request(
                "POST",
                "/api/pools/antigravity/quotas/refresh",
                json={"async": True, "force_all": True, "concurrency": 12},
            )
            self.assertEqual(r.status, 200)
            start_data = await r.json()
            self.assertTrue(start_data["async"])
            job_id = start_data["job_id"]

            final = start_data
            for _ in range(40):
                st_r = await self.client.request("GET", f"/api/pools/antigravity/quotas/refresh/{job_id}")
                self.assertEqual(st_r.status, 200)
                final = await st_r.json()
                if final["status"] != "running":
                    break
                await asyncio.sleep(0.05)

            self.assertEqual(final["status"], "done")
            self.assertEqual(final["completed"], 3)
            self.assertEqual(final["ok_count"], 3)
            self.assertEqual(sorted(seen_accts), ["acct1", "acct2", "acct3"])
            self.assertGreaterEqual(max_seen, 2)

    def _seed_pro4_pool(self):
        cfg = {
            "accounts": [
                {"name": "acct_fake2", "email": "fake2@example.com", "enabled": True, "mode": "home"},
                {"name": "acct_std4", "email": "std4@example.com", "enabled": True, "mode": "home"},
                {"name": "acct_ultra", "email": "ultra@example.com", "enabled": True, "mode": "home"},
                {"name": "acct_low_exp", "email": "lowexp@example.com", "enabled": True, "mode": "home"},
                {"name": "acct_full_pro", "email": "fullpro@example.com", "enabled": True, "mode": "home"},
                {"name": "acct_mid_pro", "email": "midpro@example.com", "enabled": True, "mode": "home"},
            ]
        }
        (self.root / "bots/antigravity/config.json").write_text(json.dumps(cfg), encoding="utf-8")
        for a in cfg["accounts"]:
            td = self.root / "bots/antigravity/homes" / a["name"] / ".gemini/antigravity-cli"
            td.mkdir(parents=True, exist_ok=True)
            (td / "antigravity-oauth-token").write_text(json.dumps({"token": {"access_token": "at"}}), encoding="utf-8")
        now = time.time()
        caps = {
            "accounts": {
                "acct_fake2": {
                    "subscription_tier": "g1-pro-tier",
                    "quota_summary": {"gemini_5h": 100.0, "gemini_weekly": 99.0, "gemini_weekly_reset_at": now + 3600},
                },
                "acct_std4": {
                    "subscription_tier": "standard-tier",
                    "quota_summary": {"gemini_5h": 100.0, "gemini_weekly": 100.0, "claude_5h": 100.0, "claude_weekly": 100.0, "has_claude": True},
                },
                "acct_ultra": {
                    "subscription_tier": "g1-ultra-tier",
                    "quota_summary": {"gemini_5h": 95.0, "gemini_weekly": 95.0, "claude_5h": 100.0, "claude_weekly": 95.0, "has_claude": True},
                },
                "acct_low_exp": {
                    "subscription_tier": "g1-pro-tier",
                    "quota_summary": {
                        "gemini_5h": 100.0, "gemini_weekly": 12.0, "gemini_weekly_reset_at": now + 1800,
                        "claude_5h": 100.0, "claude_weekly": 20.0, "claude_weekly_reset_at": now + 1800,
                        "has_claude": True,
                    },
                },
                "acct_full_pro": {
                    "subscription_tier": "g1-pro-tier",
                    "quota_summary": {
                        "gemini_5h": 100.0, "gemini_weekly": 100.0, "gemini_weekly_reset_at": now + 6 * 86400,
                        "claude_5h": 100.0, "claude_weekly": 100.0, "has_claude": True,
                    },
                },
                "acct_mid_pro": {
                    "subscription_tier": "g1-pro-tier",
                    "quota_summary": {
                        "gemini_5h": 80.0, "gemini_weekly": 60.0,
                        "claude_5h": 90.0, "claude_weekly": 70.0, "has_claude": True,
                    },
                },
            }
        }
        (self.root / "bots/antigravity/state/account-capabilities.json").write_text(json.dumps(caps), encoding="utf-8")

    @unittest_run_loop
    async def test_pro4_fullness_ranking_and_zero_threshold(self):
        self._seed_pro4_pool()
        ranked = agy_plus.rank_smart_candidates(self.root)
        cand_names = [c["account"] for c in ranked["candidates"]]
        self.assertEqual(cand_names, ["acct_full_pro", "acct_mid_pro", "acct_low_exp"])
        skipped = {s["account"]: s["reason"] for s in ranked["skipped"]}
        self.assertEqual(skipped["acct_fake2"], "missing_4_quota_lines")
        self.assertEqual(skipped["acct_std4"], "non_paid_tier:standard-tier")
        self.assertEqual(skipped["acct_ultra"], "ultra_excluded:g1-ultra-tier")

        # Zero threshold must allow 0% 5h when weekly_trap=False and threshold=0.0 (not fallback to 10.0)
        cap_doc = json.loads((self.root / "bots/antigravity/state/account-capabilities.json").read_text())
        cap_doc["accounts"]["acct_mid_pro"]["quota_summary"]["gemini_5h"] = 0.0
        (self.root / "bots/antigravity/state/account-capabilities.json").write_text(json.dumps(cap_doc), encoding="utf-8")
        r0 = agy_plus.rank_smart_candidates(
            self.root,
            override_policy={"gemini_5h_threshold": 0.0, "claude_5h_threshold": 0.0, "block_weekly_trap": False},
        )
        self.assertIn("acct_mid_pro", [c["account"] for c in r0["candidates"]])

    @unittest_run_loop
    async def test_auto_switch_check_keep_and_refresh_all_switch_with_fallback(self):
        self._seed_pro4_pool()
        refresh_calls = []

        def fake_refresh(root, *, account="", scope="", accounts=None, **kwargs):
            refresh_calls.append((account, scope, tuple(sorted(accounts or []))))
            return {"ok": True, "probed": 1, "updated": 0}

        with (
            mock.patch.object(pools, "refresh_antigravity_quotas", side_effect=fake_refresh),
            mock.patch.object(
                pools,
                "switch_pool_account",
                side_effect=[
                    {"ok": False, "needs_oauth_login": True, "account": "acct_full_pro", "error": "revoked"},
                    {"ok": True, "mode": "client_bundle", "account": "acct_mid_pro", "bundle": {"app": "antigravity", "email": "midpro@example.com"}},
                ],
            ) as sw_mock,
        ):
            # 1. Healthy Pro 4-line stays put and only refreshes active account
            r_keep = await self.client.request(
                "POST",
                "/api/pools/antigravity/auto-switch/check",
                json={"active_email": "fullpro@example.com"},
            )
            self.assertEqual(r_keep.status, 200)
            d_keep = await r_keep.json()
            self.assertEqual(d_keep["action"], "keep")
            self.assertFalse(d_keep["refreshed_all"])
            self.assertEqual(refresh_calls, [("acct_full_pro", "", ())])

            # 2a. Healthy active Ultra/Standard/Cooldown account that STILL HAS QUOTA must be KEPT (never kicked off mid-work)
            refresh_calls.clear()
            r_keep_ultra = await self.client.request(
                "POST",
                "/api/pools/antigravity/auto-switch/check",
                json={"active_email": "ultra@example.com", "target": "client", "reload_mode": "hot"},
            )
            self.assertEqual(r_keep_ultra.status, 200)
            d_ku = await r_keep_ultra.json()
            self.assertEqual(d_ku["action"], "keep")
            self.assertEqual(refresh_calls, [("acct_ultra", "", ())])

            # 2b. Only when active account quota ACTUALLY drops below threshold does auto-switch refresh candidates & switch (with fallback)
            refresh_calls.clear()
            cap_p = self.root / "bots/antigravity/state/account-capabilities.json"
            cap_doc = json.loads(cap_p.read_text(encoding="utf-8"))
            cap_doc["accounts"]["acct_ultra"]["quota_summary"]["gemini_5h"] = 3.0
            cap_p.write_text(json.dumps(cap_doc), encoding="utf-8")
            r_sw = await self.client.request(
                "POST",
                "/api/pools/antigravity/auto-switch/check",
                json={"active_email": "ultra@example.com", "target": "client", "reload_mode": "hot"},
            )
            self.assertEqual(r_sw.status, 200)
            d_sw = await r_sw.json()
            self.assertEqual(d_sw["action"], "switch")
            self.assertTrue(d_sw["refreshed_all"])
            self.assertEqual(refresh_calls, [("acct_ultra", "", ()), ("", "", ("acct_full_pro", "acct_low_exp", "acct_mid_pro"))])
            self.assertEqual(d_sw["recommended"]["account"], "acct_mid_pro")
            self.assertEqual(sw_mock.call_count, 2)

            # 3. Report & status endpoints work
            r_rep = await self.client.request(
                "POST",
                "/api/pools/antigravity/auto-switch/report",
                json={"daemon_state": "idle", "active_email": "midpro@example.com", "last_action": "switched"},
            )
            self.assertEqual(r_rep.status, 200)
            r_st = await self.client.request("GET", "/api/pools/antigravity/auto-switch/status")
            self.assertEqual(r_st.status, 200)
            d_st = await r_st.json()
            self.assertEqual(d_st["status"]["active_email"], "midpro@example.com")

    @unittest_run_loop
    async def test_dead_and_blocked_groups_excluded_everywhere(self):
        self._seed_pro4_pool()
        cfg_p = self.root / "bots/antigravity/config.json"
        cfg = json.loads(cfg_p.read_text())
        for a in cfg["accounts"]:
            if a["name"] == "acct_full_pro":
                a["group"] = "dead账号"
            elif a["name"] == "acct_mid_pro":
                a.pop("group", None)  # Simulate acct19: empty in config.json, dead账号 only in antigravity_groups.json
            elif a["name"] == "acct_low_exp":
                a["group"] = "需要修复"
        cfg_p.write_text(json.dumps(cfg), encoding="utf-8")
        (self.root / "bots/antigravity/state/antigravity_groups.json").write_text(
            json.dumps({
                "groups": [
                    {"id": "g_own", "name": "自己的账号", "order": 0},
                    {"id": "g_fix", "name": "需要修复", "order": 1},
                    {"id": "g_dead", "name": "dead账号", "order": 2},
                ],
                "account_groups": {"acct_mid_pro": "dead账号"},
            }),
            encoding="utf-8",
        )

        # 1. load_groups must count acct_mid_pro even when group is only in account_groups map
        grps = {g["name"]: g["count"] for g in agy_plus.load_groups(self.root)}
        self.assertEqual(grps["dead账号"], 2)
        self.assertEqual(grps["需要修复"], 1)

        # 2. Evaluate & rank must block both config-level dead账号, map-level dead账号 (acct_mid_pro), and 需要修复
        ev_mid = agy_plus.evaluate_account_against_policy(self.root, account="acct_mid_pro")
        self.assertFalse(ev_mid["ok"])
        self.assertEqual(ev_mid["reason"], "blocked_group:dead账号")

        ranked_none = agy_plus.rank_smart_candidates(self.root)
        self.assertIsNone(ranked_none["recommended"])
        self.assertEqual(ranked_none["candidates"], [])
        skip_map = {s["account"]: s["reason"] for s in ranked_none["skipped"]}
        self.assertEqual(skip_map["acct_full_pro"], "blocked_group:dead账号")
        self.assertEqual(skip_map["acct_mid_pro"], "blocked_group:dead账号")
        self.assertEqual(skip_map["acct_low_exp"], "blocked_group:需要修复")

        # 3. API smart-pick must return recommended=None and must not call switch_pool_account
        with mock.patch.object(pools, "switch_pool_account") as sw_mock:
            resp = await self.client.request(
                "POST",
                "/api/pools/antigravity/smart-pick",
                json={"apply_switch": True, "target": "client"},
            )
            self.assertEqual(resp.status, 200, await resp.text())
            data = await resp.json()
            self.assertIsNone(data["recommended"])
            sw_mock.assert_not_called()

        # 4. Moving one Pro account out to 自己的账号 allows it, while a custom "DeadBackup" group is still auto-blocked
        cfg["accounts"].append({"name": "acct_other_dead", "email": "odead@example.com", "enabled": True, "mode": "home", "group": "DeadBackup"})
        for a in cfg["accounts"]:
            if a["name"] == "acct_low_exp":
                a["group"] = "自己的账号"
        cfg_p.write_text(json.dumps(cfg), encoding="utf-8")
        cap_p = self.root / "bots/antigravity/state/account-capabilities.json"
        cap_doc = json.loads(cap_p.read_text())
        cap_doc["accounts"]["acct_other_dead"] = dict(cap_doc["accounts"]["acct_full_pro"])
        cap_doc["accounts"]["acct_other_dead"]["email"] = "odead@example.com"
        cap_p.write_text(json.dumps(cap_doc), encoding="utf-8")
        tok_p = self.root / "bots/antigravity/homes/acct_other_dead/.gemini/antigravity-cli/antigravity-oauth-token"
        tok_p.parent.mkdir(parents=True, exist_ok=True)
        tok_p.write_text("{}", encoding="utf-8")

        ranked_one = agy_plus.rank_smart_candidates(self.root)
        self.assertEqual([c["account"] for c in ranked_one["candidates"]], ["acct_low_exp"])
        self.assertEqual(dict((s["account"], s["reason"]) for s in ranked_one["skipped"])["acct_other_dead"], "blocked_group:DeadBackup")

        # 5. Wakeup batch run must skip dead账号 and 需要修复 automatically
        woken = []
        with mock.patch.object(
            agy_plus,
            "_wakeup_one_account",
            side_effect=lambda r, nm, pr, **kw: woken.append(nm) or {"account": nm, "ok": True, "trigger": "manual", "ts": 1, "duration_ms": 1, "reply": "OK"},
        ):
            agy_plus.save_automation_config(self.root, {"wakeup_policy": {"on_5h_reset_idle": False, "min_weekly_pct": 0.0}})
            w_res = agy_plus.run_wakeup(self.root, trigger="manual")
            self.assertEqual(w_res["triggered"], 4)
            self.assertEqual(sorted(woken), ["acct_fake2", "acct_low_exp", "acct_std4", "acct_ultra"])
            self.assertNotIn("acct_full_pro", woken)
            self.assertNotIn("acct_mid_pro", woken)
            self.assertNotIn("acct_other_dead", woken)

        # 6. Solo Chat smart scoring must also reject dead账号 / 需要修复
        import solo_helper as solo
        ok_dead, _sc, why_dead = solo._evaluate_account_smart_score(
            "antigravity",
            {"name": "acct_mid_pro", "status": "ok", "usable": True, "enabled": True, "custom_group": "dead账号", "quota": {}},
        )
        self.assertFalse(ok_dead)
        self.assertIn("dead账号", why_dead)

    @unittest_run_loop
    async def test_allowed_groups_selection_and_auto_switch(self):
        self._seed_pro4_pool()
        cfg_p = self.root / "bots/antigravity/config.json"
        cfg = json.loads(cfg_p.read_text())
        for a in cfg["accounts"]:
            if a["name"] == "acct_full_pro":
                a["group"] = "g2g"
            elif a["name"] == "acct_mid_pro":
                a["group"] = "自己的账号"
            elif a["name"] == "acct_low_exp":
                a.pop("group", None)  # ungrouped
        cfg_p.write_text(json.dumps(cfg), encoding="utf-8")

        # 1. Restrict smart-pick candidates strictly to 自己的账号 -> picks acct_mid_pro, filters out g2g & ungrouped
        agy_plus.save_automation_config(self.root, {"router_policy": {"allowed_groups": ["自己的账号"]}})
        r1 = agy_plus.rank_smart_candidates(self.root)
        self.assertEqual([c["account"] for c in r1["candidates"]], ["acct_mid_pro"])
        skip_map = {s["account"]: s["reason"] for s in r1["skipped"]}
        self.assertEqual(skip_map["acct_full_pro"], "group_filtered:g2g")
        self.assertEqual(skip_map["acct_low_exp"], "group_filtered:未分组")

        # 2. Restrict to __ungrouped__ -> picks acct_low_exp only
        r_ug = agy_plus.rank_smart_candidates(self.root, override_policy={"allowed_groups": ["__ungrouped__"]})
        self.assertEqual([c["account"] for c in r_ug["candidates"]], ["acct_low_exp"])

        # 3. auto-switch keeps a healthy non-dead active account (acct_full_pro in g2g) until its quota drops,
        #    and on force_switch picks strictly from allowed_groups (自己的账号 -> acct_mid_pro)
        with (
            mock.patch.object(pools, "refresh_antigravity_quotas", return_value={"ok": True}),
            mock.patch.object(
                pools,
                "switch_pool_account",
                return_value={"ok": True, "mode": "client_bundle", "account": "acct_mid_pro", "bundle": {"app": "antigravity", "email": "midpro@example.com"}},
            ) as sw_mock,
        ):
            r_keep = await self.client.request(
                "POST",
                "/api/pools/antigravity/auto-switch/check",
                json={"active_email": "fullpro@example.com"},
            )
            self.assertEqual(r_keep.status, 200)
            self.assertEqual((await r_keep.json())["action"], "keep")

            r_sw = await self.client.request(
                "POST",
                "/api/pools/antigravity/auto-switch/check",
                json={"active_email": "fullpro@example.com", "force_switch": True, "target": "client"},
            )
            self.assertEqual(r_sw.status, 200)
            d_sw = await r_sw.json()
            self.assertEqual(d_sw["action"], "switch")
            self.assertEqual(d_sw["recommended"]["account"], "acct_mid_pro")
            sw_mock.assert_called_once()

    @unittest_run_loop
    async def test_active_account_kept_on_tier_mismatch_cooldown_and_transient_eof(self):
        self._seed_pro4_pool()
        # 1. Simulate acct_std4 (mislabeled standard-tier) + active cooldown + transient INELIGIBLE w/ positive quota:
        #    active_keep_only MUST KEEP it as long as quota is above threshold!
        st_p = self.root / "bots/antigravity/state/accounts-status.json"
        st_p.write_text(json.dumps({"accounts": {"acct_std4": {"state": "cooldown", "until": time.time() + 120}}}), encoding="utf-8")
        cap_p = self.root / "bots/antigravity/state/account-capabilities.json"
        cap_doc = json.loads(cap_p.read_text(encoding="utf-8"))
        cap_doc["accounts"]["acct_std4"]["quota_error_code"] = "INELIGIBLE"
        cap_doc["accounts"]["acct_std4"]["account_ineligible"] = True
        cap_p.write_text(json.dumps(cap_doc), encoding="utf-8")

        with (
            mock.patch.object(pools, "refresh_antigravity_quotas", return_value={"ok": True}),
            mock.patch.object(pools, "switch_pool_account") as sw_mock,
        ):
            r = await self.client.request(
                "POST",
                "/api/pools/antigravity/auto-switch/check",
                json={"active_email": "std4@example.com"},
            )
            self.assertEqual(r.status, 200)
            data = await r.json()
            self.assertEqual(data["action"], "keep")
            sw_mock.assert_not_called()

        # 2. _infer_agy_subscription_tier recognizes g1-pro-tier when allowedTiers=["standard-tier"] omits paidTier
        #    but cli_models + quota_groups both confirm Claude+Gemini Pro 4-line access
        tier = pools._infer_agy_subscription_tier(
            {"allowedTiers": [{"id": "standard-tier"}]},
            ["gemini-3.1-pro-low", "gemini-2.5-pro"],
            [{"id": "gemini"}, {"id": "claude"}],
            cli_models=["gemini-4-neon-high", "claude-opus-5-5-high"],
        )
        self.assertEqual(tier, "g1-pro-tier")

        # 3. Transient network EOF in eligibility check must map to CLI_TRANSIENT, NOT INELIGIBLE
        code, _msg, _url = pools._parse_agy_cli_error("Error: Eligibility check failed: Post \"https://daily-cloudcode-pa.googleapis.com/v1internal:fetchUserInfo\": EOF")
        self.assertEqual(code, "CLI_TRANSIENT")

    @unittest_run_loop
    async def test_smart_pick_refreshes_first_rejects_stale_and_detects_shared_clusters(self):
        self._seed_pro4_pool()
        now = time.time()
        cap_p = self.root / "bots/antigravity/state/account-capabilities.json"
        cap_doc = json.loads(cap_p.read_text(encoding="utf-8"))
        # Give acct_full_pro and acct_mid_pro identical reset timestamps (shared Google One family cluster)
        for nm in ("acct_full_pro", "acct_mid_pro"):
            cap_doc["accounts"][nm]["quota_updated_at"] = now
            cap_doc["accounts"][nm]["quota_summary"].update({
                "gemini_5h_reset_at": int(now + 14400),
                "gemini_weekly_reset_at": int(now + 5 * 86400),
                "claude_weekly_reset_at": int(now + 2 * 86400),
            })
        cap_doc["accounts"]["acct_low_exp"]["quota_updated_at"] = now
        cap_p.write_text(json.dumps(cap_doc), encoding="utf-8")

        # Shared cluster detection + read_pool_detail annotation
        clusters = agy_plus.detect_shared_quota_clusters(cap_doc["accounts"])
        self.assertEqual(clusters["acct_full_pro"], ["acct_mid_pro"])
        self.assertEqual(clusters["acct_mid_pro"], ["acct_full_pro"])
        detail = pools.read_pool_detail(self.root, "antigravity", probe=False, lite=True)
        row_map = {r["name"]: r for r in detail["accounts"]}
        self.assertEqual(row_map["acct_full_pro"]["quota"]["agy_quota"]["shared_quota_peers"], ["acct_mid_pro"])

        # Excluding acct_full_pro also skips its shared-quota twin acct_mid_pro
        r_ex = agy_plus.rank_smart_candidates(self.root, exclude_accounts=["acct_full_pro"])
        self.assertEqual([c["account"] for c in r_ex["candidates"]], ["acct_low_exp"])
        self.assertEqual(dict((s["account"], s["reason"]) for s in r_ex["skipped"])["acct_mid_pro"], "shared_quota_peer:acct_full_pro")

        # smart-pick with apply_switch=True MUST refresh before picking and reject stale/0% accounts
        refreshed = []

        def fake_refresh_before_pick(root, *, accounts=None, **kw):
            refreshed.append(tuple(sorted(accounts or [])))
            cd = json.loads(cap_p.read_text(encoding="utf-8"))
            # Simulate acct_full_pro refreshing as stale (timeout) and acct_mid_pro dropping to 0%
            cd["accounts"]["acct_full_pro"]["quota_stale"] = True
            cd["accounts"]["acct_full_pro"]["quota_stale_reason"] = "CLI_TIMEOUT"
            cd["accounts"]["acct_mid_pro"]["quota_summary"]["gemini_5h"] = 0.0
            cd["accounts"]["acct_low_exp"]["quota_stale"] = False
            cd["accounts"]["acct_low_exp"]["quota_updated_at"] = time.time()
            cap_p.write_text(json.dumps(cd), encoding="utf-8")
            return {"ok": True, "probed": len(accounts or []), "updated": len(accounts or [])}

        with (
            mock.patch.object(pools, "refresh_antigravity_quotas", side_effect=fake_refresh_before_pick),
            mock.patch.object(
                pools,
                "switch_pool_account",
                return_value={"ok": True, "mode": "client_bundle", "account": "acct_low_exp", "bundle": {"app": "antigravity", "email": "lowexp@example.com"}},
            ) as sw_mock,
        ):
            resp = await self.client.request(
                "POST",
                "/api/pools/antigravity/smart-pick",
                json={"apply_switch": True, "target": "client"},
            )
            self.assertEqual(resp.status, 200, await resp.text())
            body = await resp.json()
            self.assertEqual(len(refreshed), 1)
            self.assertEqual(set(refreshed[0]), {"acct_full_pro", "acct_mid_pro", "acct_low_exp"})
            self.assertEqual(body["recommended"]["account"], "acct_low_exp")
            sw_mock.assert_called_once()
            self.assertEqual(sw_mock.call_args.args[2], "acct_low_exp")

    @unittest_run_loop
    async def test_single_account_batch_refresh_watchdog_stale_dedup_and_pg_kill(self):
        # 1. Process-group runner must NOT hang when child spawns a lingering grandchild keeping FDs open,
        #    and must reap the process group on both early JSON return and timeout.
        with tempfile.TemporaryDirectory() as td:
            pid_file = Path(td) / "bg_child.pid"
            child_script = "\n".join([
                "import json, subprocess, sys, time",
                "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])",
                f"open({str(pid_file)!r}, 'w').write(str(p.pid))",
                "print(json.dumps({'status': 'SUCCESS', 'command': {'data': {'groups': []}}}), flush=True)",
                "time.sleep(5)",
            ])
            t0 = time.monotonic()
            rc, out_s, _err_s = pools._run_agy_cli_isolated(
                [sys.executable, "-c", child_script],
                env={},
                cwd=td,
                timeout_sec=10.0,
                early_usage_json=True,
            )
            elapsed = time.monotonic() - t0
            self.assertEqual(rc, 0)
            self.assertIn("SUCCESS", out_s)
            self.assertLess(elapsed, 3.0)
            bg_pid = int(pid_file.read_text().strip())
            time.sleep(0.1)
            alive = True
            try:
                import os as _os
                _os.kill(bg_pid, 0)
            except ProcessLookupError:
                alive = False
            self.assertFalse(alive, "background child process group should be killed")

            with self.assertRaises(pools.subprocess.TimeoutExpired):
                pools._run_agy_cli_isolated(
                    [sys.executable, "-c", "import time; time.sleep(10)"],
                    env={},
                    cwd=td,
                    timeout_sec=1.0,
                )

        # 2. Tailscale / pull-route comes before dead public IP in _ordered_ecs_ssh_hosts
        bdir = self.root / "bots/antigravity"
        (bdir / "state/pull-route").write_text("100.64.0.14\n", encoding="utf-8")
        hosts = pools._ordered_ecs_ssh_hosts(bdir)
        self.assertEqual(hosts[0], "100.64.0.14")
        self.assertIn("203.0.113.10", hosts)

        # 3. Single-account batch refresh (`0/1` path) completes cleanly
        def fast_single_probe(root, bot_dir, acct_cfg, st_rec, prev_cap, *, proxy_url, cockpit_token=None, skip_ecs_refresh=False, probe_cli_models=None):
            return {
                "account": acct_cfg["name"],
                "email": acct_cfg.get("email", ""),
                "ok": True,
                "cap": {
                    "email": acct_cfg.get("email", ""),
                    "quota_groups": [{"id": "gemini", "name": "Gemini Models", "windows": [{"period": "5h", "percentage": 88.0}]}],
                    "quota_summary": {"gemini_5h": 88.0, "gemini_weekly": 90.0, "gemini_effective": 88.0},
                    "quota_updated_at": time.time(),
                },
                "subscription_tier": "g1-pro-tier",
                "quota_summary": {"gemini_5h": 88.0, "gemini_weekly": 90.0, "gemini_effective": 88.0},
                "error_code": "",
                "error_message": "",
                "validation_url": "",
                "appeal_url": "",
            }

        with (
            mock.patch.object(pools, "_probe_single_antigravity_quota", side_effect=fast_single_probe),
            mock.patch.object(pools, "_batch_sync_antigravity_ecs_tokens", return_value=False),
            mock.patch.object(pools, "_load_host_companion", return_value=None),
        ):
            r = await self.client.request(
                "POST",
                "/api/pools/antigravity/quotas/refresh",
                json={"async": True, "force_all": True, "concurrency": 12, "accounts": ["acct1"]},
            )
            self.assertEqual(r.status, 200)
            st = await r.json()
            jid = st["job_id"]
            for _ in range(30):
                sr = await self.client.request("GET", f"/api/pools/antigravity/quotas/refresh/{jid}")
                st = await sr.json()
                if st["status"] != "running":
                    break
                await asyncio.sleep(0.05)
            self.assertEqual(st["status"], "done")
            self.assertEqual(st["completed"], 1)
            self.assertEqual(st["ok_count"], 1)

        # 4. Stalled running job (`completed=0`, elapsed>55s) must be superseded, NOT endlessly reused, and cancel works
        release_evt = threading.Event()

        def slow_probe(root, bot_dir, acct_cfg, st_rec, prev_cap, *, proxy_url, cockpit_token=None, skip_ecs_refresh=False, probe_cli_models=None):
            release_evt.wait(timeout=2.0)
            return fast_single_probe(root, bot_dir, acct_cfg, st_rec, prev_cap, proxy_url=proxy_url)

        try:
            with (
                mock.patch.object(pools, "_probe_single_antigravity_quota", side_effect=slow_probe),
                mock.patch.object(pools, "_batch_sync_antigravity_ecs_tokens", return_value=False),
                mock.patch.object(pools, "_load_host_companion", return_value=None),
            ):
                r1 = await self.client.request(
                    "POST",
                    "/api/pools/antigravity/quotas/refresh",
                    json={"async": True, "force_all": True, "accounts": ["acct1"]},
                )
                d1 = await r1.json()
                jid1 = d1["job_id"]
                self.gw._agy_quota_jobs[jid1]["started_at"] -= 60.0
                self.gw._agy_quota_jobs[jid1]["_last_progress_at"] -= 60.0
                r2 = await self.client.request(
                    "POST",
                    "/api/pools/antigravity/quotas/refresh",
                    json={"async": True, "force_all": True, "accounts": ["acct1"]},
                )
                d2 = await r2.json()
                self.assertNotEqual(d2["job_id"], jid1)
                self.assertFalse(bool(d2.get("reused")))
                self.assertEqual(self.gw._agy_quota_jobs[jid1]["status"], "error")
                rcanc = await self.client.request("POST", f"/api/pools/antigravity/quotas/refresh/{d2['job_id']}/cancel")
                self.assertEqual(rcanc.status, 200)
                dcanc = await rcanc.json()
                self.assertEqual(dcanc["status"], "error")
        finally:
            release_evt.set()

        # 5. refresh_antigravity_quotas overall timeout_sec returns cleanly with PROBE_TIMEOUT instead of hanging
        hang_evt = threading.Event()
        try:
            with (
                mock.patch.object(pools, "_probe_single_antigravity_quota", side_effect=lambda *a, **k: (hang_evt.wait(timeout=2.0), fast_single_probe(*a, **k))[1]),
                mock.patch.object(pools, "_batch_sync_antigravity_ecs_tokens", return_value=False),
                mock.patch.object(pools, "_load_host_companion", return_value=None),
            ):
                tout_res = pools.refresh_antigravity_quotas(self.root, accounts=["acct1"], timeout_sec=0.25)
                self.assertEqual(tout_res["failed"], 1)
                self.assertEqual(tout_res["results"][0]["error_code"], "PROBE_TIMEOUT")
        finally:
            hang_evt.set()

# --- End TestAntigravityQuotaAndGroups hangfix ---

    @unittest_run_loop
    async def test_strict_7d_usage_time_and_quota_ratio_attribution(self):
        self._seed_pro4_pool()
        now = 1_800_000_000
        cut7d = now - 7 * 86400

        # Configure business groups: acct_full_pro & acct_mid_pro in g2g (shared family cluster), acct_low_exp in 自己的账号
        cfg = {
            "accounts": [
                {"name": "acct_full_pro", "email": "fullpro@example.com", "enabled": True, "mode": "home", "group": "g2g"},
                {"name": "acct_mid_pro", "email": "midpro@example.com", "enabled": True, "mode": "home", "group": "g2g"},
                {"name": "acct_low_exp", "email": "lowexp@example.com", "enabled": True, "mode": "home", "group": "自己的账号"},
            ]
        }
        (self.root / "bots/antigravity/config.json").write_text(json.dumps(cfg), encoding="utf-8")

        gw_rst = now + 4 * 86400
        cw_rst = now + 3 * 86400
        g5_rst = now + 10800
        caps = {
            "accounts": {
                "acct_full_pro": {
                    "enabled": True,
                    "subscription_tier": "g1-pro-tier",
                    "quota_updated_at": now - 300,
                    "quota_summary": {
                        "gemini_5h": 70.0, "gemini_weekly": 60.0,
                        "gemini_5h_reset_at": g5_rst, "gemini_weekly_reset_at": gw_rst,
                        "claude_5h": 100.0, "claude_weekly": 80.0, "claude_weekly_reset_at": cw_rst,
                        "has_claude": True,
                    },
                },
                "acct_mid_pro": {
                    "enabled": True,
                    "subscription_tier": "g1-pro-tier",
                    "quota_updated_at": now - 300,
                    "quota_summary": {
                        "gemini_5h": 70.0, "gemini_weekly": 60.0,
                        "gemini_5h_reset_at": g5_rst, "gemini_weekly_reset_at": gw_rst,
                        "claude_5h": 100.0, "claude_weekly": 80.0, "claude_weekly_reset_at": cw_rst,
                        "has_claude": True,
                    },
                },
                "acct_low_exp": {
                    "enabled": True,
                    "subscription_tier": "g1-pro-tier",
                    "quota_updated_at": now - 100,
                    "quota_summary": {
                        "gemini_5h": 80.0, "gemini_weekly": 85.0,
                        "gemini_5h_reset_at": now + 7200, "gemini_weekly_reset_at": now + 2 * 86400,
                        "claude_5h": 100.0, "claude_weekly": 90.0, "claude_weekly_reset_at": now + 2 * 86400,
                        "has_claude": True,
                    },
                },
            }
        }
        (self.root / "bots/antigravity/state/account-capabilities.json").write_text(json.dumps(caps), encoding="utf-8")

        # Seed switch-history:
        # 1) 10 days ago -> acct_mid_pro (strictly before 7d, switched away 8 days ago -> 0s in 7d!)
        # 2) 7d + 2h ago -> acct_full_pro (crosses 7d boundary! Only time >= cut7d counts: 3h inside 7d)
        # 3) cut7d + 3h -> acct_low_exp for 1h (until cut7d + 4h), then stays until now - 2h
        # 4) now - 2h -> acct_full_pro until now (2h)
        sw_items = [
            {"id": "sw4", "ts": now - 7200, "account": "acct_full_pro", "target": "client", "trigger": "auto_guard:429", "ok": True},
            {"id": "sw3", "ts": cut7d + 3 * 3600, "account": "acct_low_exp", "target": "client", "trigger": "manual", "ok": True},
            {"id": "sw2", "ts": cut7d - 2 * 3600, "account": "acct_full_pro", "target": "client", "trigger": "manual", "ok": True},
            {"id": "sw1", "ts": now - 10 * 86400, "account": "acct_mid_pro", "target": "client", "trigger": "manual", "ok": True},
        ]
        (self.root / "bots/antigravity/state/switch-history.json").write_text(
            json.dumps({"updated_at": now, "items": sw_items}),
            encoding="utf-8",
        )

        # Seed quota-history:
        # - 9 days ago drop on acct_mid_pro (must be ignored: outside 7d)
        # - Inside [now - 7200, now] while acct_full_pro is mounted: both acct_full_pro and twin acct_mid_pro drop 25% GW;
        #   acct_full_pro gets my_gw_used_pct=25%, acct_mid_pro gets peer_gw_used_pct=25% & my_gw_used_pct=0%!
        # - External drop on acct_full_pro when acct_low_exp was mounted (now - 86400): 15% GW -> goes to ext_gw_used_pct!
        # - Drop on acct_low_exp while mounted: 15% GW, 10% CW -> my_used_pct_7d = 15%
        qh = {
            "updated_at": now,
            "accounts": {
                "acct_full_pro": [
                    {"ts": now - 90000, "g5": 100.0, "gw": 100.0, "c5": 100.0, "cw": 100.0, "gw_r": gw_rst, "cw_r": cw_rst},
                    {"ts": now - 86400, "g5": 80.0, "gw": 85.0, "c5": 100.0, "cw": 100.0, "gw_r": gw_rst, "cw_r": cw_rst},
                    {"ts": now - 7000, "g5": 100.0, "gw": 85.0, "c5": 100.0, "cw": 100.0, "gw_r": gw_rst, "cw_r": cw_rst},
                    {"ts": now - 1800, "g5": 50.0, "gw": 60.0, "c5": 100.0, "cw": 80.0, "gw_r": gw_rst, "cw_r": cw_rst},
                ],
                "acct_mid_pro": [
                    {"ts": now - 9 * 86400, "g5": 100.0, "gw": 100.0, "c5": 100.0, "cw": 100.0, "gw_r": gw_rst, "cw_r": cw_rst},
                    {"ts": now - 8 * 86400, "g5": 10.0, "gw": 50.0, "c5": 100.0, "cw": 100.0, "gw_r": gw_rst, "cw_r": cw_rst},
                    {"ts": now - 7000, "g5": 100.0, "gw": 85.0, "c5": 100.0, "cw": 100.0, "gw_r": gw_rst, "cw_r": cw_rst},
                    {"ts": now - 1800, "g5": 50.0, "gw": 60.0, "c5": 100.0, "cw": 80.0, "gw_r": gw_rst, "cw_r": cw_rst},
                ],
                "acct_low_exp": [
                    {"ts": now - 50000, "g5": 100.0, "gw": 100.0, "c5": 100.0, "cw": 100.0},
                    {"ts": now - 40000, "g5": 60.0, "gw": 85.0, "c5": 100.0, "cw": 90.0},
                ],
            },
        }
        (self.root / "bots/antigravity/state/quota-history.json").write_text(json.dumps(qh), encoding="utf-8")

        detail = pools.read_pool_detail(self.root, "antigravity", probe=False, lite=False)
        # Re-run with deterministic `now` directly to check exact second math
        u_res = agy_plus.compute_antigravity_usage_7d(self.root, now_ts=now)
        u_full = u_res["accounts"]["acct_full_pro"]
        u_mid = u_res["accounts"]["acct_mid_pro"]
        u_low = u_res["accounts"]["acct_low_exp"]

        # acct_mid_pro had switch 10d ago & peer drop -> 0s mounted in 7d, used_in_7d=False!
        self.assertFalse(u_mid["used_in_7d"])
        self.assertEqual(u_mid["mounted_sec_7d"], 0)
        self.assertEqual(u_mid["used_pct_7d"], 0.0)
        self.assertEqual(u_mid["peer_gw_used_pct"], 25.0)

        # acct_full_pro: 3h clipped at start of 7d + 2h at end of 7d = 5h (18000s), 1 switch inside 7d
        self.assertTrue(u_full["used_in_7d"])
        self.assertEqual(u_full["mounted_sec_7d"], 5 * 3600)
        self.assertEqual(u_full["switches_7d"], 1)
        self.assertEqual(u_full["my_gw_used_pct"], 25.0)
        self.assertEqual(u_full["my_cw_used_pct"], 20.0)
        self.assertEqual(u_full["ext_gw_used_pct"], 15.0)
        self.assertEqual(u_full["used_pct_7d"], 25.0)

        # acct_low_exp: 7d - 5h mounted, 15% GW used
        self.assertTrue(u_low["used_in_7d"])
        self.assertEqual(u_low["mounted_sec_7d"], 7 * 86400 - 5 * 3600)
        self.assertEqual(u_low["used_pct_7d"], 15.0)

        # Quota share: 25 / (25 + 15) = 62.5% vs 37.5%
        self.assertAlmostEqual(u_full["quota_share_pct_7d"], 62.5, places=1)
        self.assertAlmostEqual(u_low["quota_share_pct_7d"], 37.5, places=1)
        self.assertEqual(u_res["summary"]["used_accounts_7d"], 2)
        self.assertIn("usage_7d_summary", detail["extra"])
        self.assertTrue(all("usage_7d" in r for r in detail["accounts"]))

        # Also verify Web Bridge 7d usage ignores synthetic webui-probe-* channels and excludes >7d events
        (self.root / "bots/chatgpt-web/state").mkdir(parents=True, exist_ok=True)
        (self.root / "bots/chatgpt-web/config.json").write_text(
            json.dumps({
                "accounts": [
                    {"name": "w1", "email": "w1@example.com", "enabled": True},
                    {"name": "w2", "email": "w2@example.com", "enabled": True},
                ]
            }),
            encoding="utf-8",
        )
        now_real = int(time.time())
        events = [
            {"ts": now_real - 9 * 86400, "pool": "chatgpt-web", "kind": "call_start", "channel": "agy-mcp-1", "account": "w2"},
            {"ts": now_real - 9 * 86400 + 40, "pool": "chatgpt-web", "kind": "call_ok", "channel": "agy-mcp-1", "account": "w2"},
            {"ts": now_real - 3600, "pool": "chatgpt-web", "kind": "call_start", "channel": "webui-probe-w2-abc", "account": "w2"},
            {"ts": now_real - 3590, "pool": "chatgpt-web", "kind": "call_ok", "channel": "webui-probe-w2-abc", "account": "w2"},
            {"ts": now_real - 1800, "pool": "chatgpt-web", "kind": "call_start", "channel": "agy-mcp-1", "account": "w1"},
            {"ts": now_real - 1680, "pool": "chatgpt-web", "kind": "call_ok", "channel": "agy-mcp-1", "account": "w1"},
        ]
        (self.root / "state/account-events.jsonl").write_text(
            "\n".join(json.dumps(e) for e in events) + "\n",
            encoding="utf-8",
        )
        wb_det = pools.read_pool_detail(self.root, "chatgpt-web", probe=False, lite=False)
        wb_rows = {r["name"]: r["usage_7d"] for r in wb_det["accounts"]}
        self.assertTrue(wb_rows["w1"]["used_in_7d"])
        self.assertEqual(wb_rows["w1"]["calls_7d"], 1)
        self.assertEqual(wb_rows["w1"]["active_sec_7d"], 120)
        self.assertEqual(wb_rows["w1"]["quota_share_pct_7d"], 100.0)
        self.assertFalse(wb_rows["w2"]["used_in_7d"])
        self.assertEqual(wb_rows["w2"]["calls_7d"], 0)

    @unittest_run_loop
    async def test_auto_switch_exhausted_active_with_zero_threshold_and_live_quotas_override(self):
        self._seed_pro4_pool()
        cap_p = self.root / "bots/antigravity/state/account-capabilities.json"
        cap_doc = json.loads(cap_p.read_text(encoding="utf-8"))
        # Simulate user setting 5h threshold=0, while active account hits 0% -> active_keep_only must still trigger switch
        cap_doc["accounts"]["acct_full_pro"]["quota_summary"]["gemini_5h"] = 0.0
        cap_p.write_text(json.dumps(cap_doc), encoding="utf-8")
        ev = agy_plus.evaluate_account_against_policy(
            self.root,
            account="acct_full_pro",
            family="gemini",
            override_policy={"gemini_5h_threshold": 0.0, "gemini_weekly_threshold": 0.0},
            active_keep_only=True,
        )
        self.assertFalse(ev["ok"])

        # Simulate stale server cache (100%) on acct_mid_pro, but ThinkBook LS live_quotas reports exhausted=True,
        # and no candidates qualify -> action=none_available with daemon_state=none_available & live_quotas persisted.
        cap_doc["accounts"]["acct_mid_pro"]["quota_summary"]["gemini_5h"] = 100.0
        cap_p.write_text(json.dumps(cap_doc), encoding="utf-8")
        agy_plus.save_automation_config(self.root, {"router_policy": {"family": "gemini", "allowed_groups": ["__none__"]}})
        with (
            mock.patch.object(pools, "refresh_antigravity_quotas", return_value={"ok": True, "ok_count": 1}),
            mock.patch.object(pools, "switch_pool_account") as sw_mock,
        ):
            r = await self.client.request(
                "POST",
                "/api/pools/antigravity/auto-switch/check",
                json={
                    "active_email": "midpro@example.com",
                    "dry_run": False,
                    "live_quotas": {
                        "reachable": True,
                        "email": "midpro@example.com",
                        "exhausted": True,
                        "below_threshold": True,
                        "detail": "gemini_5h=0.0%<10.0%",
                        "gemini": {"present": True, "pct": 0.0},
                    },
                },
            )
            self.assertEqual(r.status, 200)
            d = await r.json()
            self.assertEqual(d["action"], "none_available")
            self.assertIn("live_ide_", d["reason"])
            sw_mock.assert_not_called()
            st = agy_plus.load_auto_switch_status(self.root)
            self.assertEqual(st["daemon_state"], "none_available")
            self.assertEqual(st["live_quotas"]["gemini"]["pct"], 0.0)


    @unittest_run_loop
    async def test_overview_cache_key_isolation_and_read_executor_saturation(self):
        import concurrent.futures

        # 1. Unrelated prefix invalidation ("pool:antigravity") must NOT drop in-flight "overview" cache write
        gate1 = asyncio.Event()
        started1 = asyncio.Event()

        async def _compute_v1():
            started1.set()
            await gate1.wait()
            return {"version": 1}

        self.gw.invalidate_read_cache("overview")
        t1 = asyncio.create_task(self.gw._cached_fetch("overview", 10.0, _compute_v1))
        await started1.wait()
        self.gw.invalidate_read_cache("pool:antigravity")
        gate1.set()
        res1 = await t1
        self.assertEqual(res1["version"], 1)
        self.assertIn("overview", self.gw._read_cache)
        self.assertEqual(self.gw._read_cache["overview"][1]["version"], 1)

        # 2. Same-key invalidation ("overview") must detach stale in-flight task and serve fresh v3
        gate2 = asyncio.Event()
        started2 = asyncio.Event()

        async def _compute_stale():
            started2.set()
            await gate2.wait()
            return {"version": 2}

        async def _compute_fresh():
            return {"version": 3}

        self.gw.invalidate_read_cache("overview")
        t_stale = asyncio.create_task(self.gw._cached_fetch("overview", 10.0, _compute_stale))
        await started2.wait()
        self.gw.invalidate_read_cache("overview")
        res_fresh = await self.gw._cached_fetch("overview", 10.0, _compute_fresh)
        self.assertEqual(res_fresh["version"], 3)
        gate2.set()
        await t_stale
        self.assertEqual(self.gw._read_cache["overview"][1]["version"], 3)

        # 3. Dedicated _read_executor must respond fast even when default asyncio.to_thread executor is saturated
        loop = asyncio.get_running_loop()
        orig_default_ex = getattr(loop, "_default_executor", None)
        tiny_ex = concurrent.futures.ThreadPoolExecutor(max_workers=2, thread_name_prefix="test-tiny-def")
        release_ev = threading.Event()
        both_blocked = threading.Barrier(3)

        def _hog():
            both_blocked.wait(timeout=5.0)
            release_ev.wait(timeout=5.0)

        loop._default_executor = tiny_ex
        try:
            f1 = tiny_ex.submit(_hog)
            f2 = tiny_ex.submit(_hog)
            await asyncio.get_running_loop().run_in_executor(self.gw._read_executor, both_blocked.wait, 5.0)
            with (
                mock.patch.object(ui_server.ops, "read_bridges_overview", return_value={}),
                mock.patch.object(ui_server.ops, "list_services", return_value=[]),
            ):
                t0 = time.monotonic()
                r_ov = await self.client.request("GET", "/api/overview?force=1")
                r_pool = await self.client.request("GET", "/api/pools/antigravity?force=1")
                dt = time.monotonic() - t0
                self.assertEqual(r_ov.status, 200)
                self.assertEqual(r_pool.status, 200)
                self.assertLess(dt, 2.5, f"overview+pool blocked on saturated default executor ({dt:.2f}s)")
        finally:
            release_ev.set()
            loop._default_executor = orig_default_ex
            tiny_ex.shutdown(wait=True)


    @unittest_run_loop
    async def test_please_sign_in_not_invalid_grant_and_stale_retry_plus_reset_wakeup(self):
        # 1. Transient "please sign in" from agy CLI must map to CLI_TRANSIENT, NOT INVALID_GRANT
        c1, _, _ = pools._parse_agy_cli_error("Error: failed to fetch usage: please sign in")
        c2, _, _ = pools._parse_agy_cli_error("oauth2: cannot fetch token: 400 Bad Request {\"error\": \"invalid_grant\"}")
        self.assertEqual(c1, "CLI_TRANSIENT")
        self.assertEqual(c2, "INVALID_GRANT")

        # 2. A healthy-status account with a prior false cap["quota_error_code"] == "INVALID_GRANT" (without oauth_refresh_dead)
        #    MUST still be selected by select_smart_refresh_accounts so it can self-heal!
        self._seed_pro4_pool()
        now = time.time()
        cap_p = self.root / "bots/antigravity/state/account-capabilities.json"
        cap_doc = json.loads(cap_p.read_text(encoding="utf-8"))
        cap_doc["accounts"]["acct_full_pro"]["quota_error_code"] = "INVALID_GRANT"
        cap_doc["accounts"]["acct_full_pro"]["quota_updated_at"] = now - 60
        # Make acct_mid_pro a recently-probed 0% account resetting in 2 hours, and acct_low_exp past its reset timestamp
        cap_doc["accounts"]["acct_mid_pro"]["quota_summary"]["gemini_5h"] = 0.0
        cap_doc["accounts"]["acct_mid_pro"]["quota_summary"]["gemini_5h_reset_at"] = int(now + 7200)
        cap_doc["accounts"]["acct_mid_pro"]["quota_updated_at"] = now - 30
        cap_doc["accounts"]["acct_low_exp"]["quota_summary"]["gemini_5h"] = 0.0
        cap_doc["accounts"]["acct_low_exp"]["quota_summary"]["gemini_5h_reset_at"] = int(now - 5)
        cap_doc["accounts"]["acct_low_exp"]["quota_updated_at"] = now - 120
        cap_p.write_text(json.dumps(cap_doc), encoding="utf-8")

        agy_plus.save_automation_config(self.root, {"router_policy": {"family": "gemini"}})
        rec_targets = agy_plus.select_smart_refresh_accounts(self.root, skip_fresh_unreset_zero=True)
        self.assertIn("acct_full_pro", rec_targets)
        self.assertIn("acct_low_exp", rec_targets)
        self.assertEqual(rec_targets[0], "acct_low_exp")  # due-for-reset prioritized #1
        self.assertNotIn("acct_mid_pro", rec_targets)     # freshly-confirmed 0% (resets in 2h) skipped during 60s recovery

        rst_info = agy_plus.compute_next_pool_reset_info(self.root)
        self.assertIn("acct_low_exp", rst_info["due_now_accounts"])
        self.assertEqual(rst_info["next_reset_account"], "acct_mid_pro")
        self.assertEqual(rst_info["next_reset_at"], int(now + 7200))

        # 3. auto-switch/check must do a 2nd-chance retry on stale_quota candidates before returning none_available
        refresh_calls = []

        def _fake_refresh_with_2nd_chance(root, *, account="", accounts=None, **kw):
            refresh_calls.append((account, list(accounts or [])))
            cd = json.loads(cap_p.read_text(encoding="utf-8"))
            if len(refresh_calls) == 1:
                # 1st batch: acct_full_pro hits transient CLI_TIMEOUT -> quota_stale=True; others are 0%
                cd["accounts"]["acct_full_pro"].pop("quota_error_code", None)
                cd["accounts"]["acct_full_pro"]["quota_stale"] = True
                cd["accounts"]["acct_full_pro"]["quota_stale_reason"] = "CLI_TIMEOUT"
                cd["accounts"]["acct_low_exp"]["quota_summary"]["gemini_5h"] = 0.0
                cd["accounts"]["acct_low_exp"]["quota_summary"]["gemini_5h_reset_at"] = int(now + 3600)
            else:
                # 2nd-chance low-concurrency retry: acct_full_pro refreshes cleanly at 100%!
                cd["accounts"]["acct_full_pro"]["quota_stale"] = False
                cd["accounts"]["acct_full_pro"].pop("quota_stale_reason", None)
                cd["accounts"]["acct_full_pro"]["quota_summary"]["gemini_5h"] = 100.0
                cd["accounts"]["acct_full_pro"]["quota_updated_at"] = time.time()
            cap_p.write_text(json.dumps(cd), encoding="utf-8")
            return {"ok": True, "ok_count": 1}

        with (
            mock.patch.object(pools, "refresh_antigravity_quotas", side_effect=_fake_refresh_with_2nd_chance),
            mock.patch.object(
                pools,
                "switch_pool_account",
                return_value={"ok": True, "mode": "client_bundle", "account": "acct_full_pro", "bundle": {"app": "antigravity", "email": "fullpro@example.com"}},
            ) as sw_mock,
        ):
            r = await self.client.request(
                "POST",
                "/api/pools/antigravity/auto-switch/check",
                json={"active_email": "midpro@example.com", "force_switch": True, "dry_run": False, "reason": "pool_recovery:quota_error"},
            )
            self.assertEqual(r.status, 200)
            d = await r.json()
            self.assertEqual(d["action"], "switch")
            self.assertEqual(d["current_account"], "acct_full_pro")
            self.assertEqual(len(refresh_calls), 2)
            self.assertEqual(refresh_calls[1][1], ["acct_full_pro"])
            sw_mock.assert_called_once()

# --- End TestAntigravityQuotaAndGroups uisimplify ---
