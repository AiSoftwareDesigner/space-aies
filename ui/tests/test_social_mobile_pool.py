#!/usr/bin/env python3
"""Unit and HTTP API tests for the isolated social-mobile Redroid pool."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from aiohttp.test_utils import AioHTTPTestCase, unittest_run_loop

UI_DIR = Path(__file__).resolve().parents[1]
if str(UI_DIR) not in sys.path:
    sys.path.insert(0, str(UI_DIR))

import pools_helper as pools  # noqa: E402
import server as ui_server  # noqa: E402
import social_mobile_pool as sm  # noqa: E402


class TestSocialMobileCore(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.root = Path(self._td.name)
        for p in pools.POOL_ORDER:
            (self.root / "bots" / p / "profiles").mkdir(parents=True, exist_ok=True)
            (self.root / "bots" / p / "state").mkdir(parents=True, exist_ok=True)
            (self.root / "bots" / p / "config.json").write_text('{"accounts": []}', encoding="utf-8")
        (self.root / "bots/social-mobile/state/accounts-status.json").write_text('{"accounts": {}}', encoding="utf-8")
        (self.root / "state").mkdir(parents=True, exist_ok=True)
        (self.root / "workspace").mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        self._td.cleanup()

    def test_pool_registration_and_fingerprint_isolation(self) -> None:
        self.assertIn("social-mobile", pools.POOL_ORDER)
        self.assertIn("social-mobile", pools.POOL_META)
        self.assertIn("social-mobile", pools.ACCOUNT_MANAGE_POOLS)
        self.assertIn("social-mobile", pools.SAFE_POLICY_FIELDS)

        p1 = sm.generate_device_profile("slot_one")
        p1_again = sm.generate_device_profile("slot_one")
        p2 = sm.generate_device_profile("slot_two")
        p3 = sm.generate_device_profile("slot_three", "pixel_8_pro")
        self.assertEqual(p1, p1_again)
        self.assertNotEqual(p1["serialno"], p2["serialno"])
        self.assertNotEqual(p1["android_id"], p2["android_id"])
        self.assertEqual(p3["brand"], "google")
        self.assertEqual(p3["model"], "Pixel_8_Pro")

    def test_add_account_ports_credentials_and_detail(self) -> None:
        with (
            mock.patch.object(sm.gsv, "_listening_clash_ports", return_value=[17921, 17922, 17923]),
            mock.patch.object(sm.gsv, "_load_clash_port_node_map", return_value={17921: "US-1", 17922: "JP-1", 17923: "SG-1"}),
            mock.patch.object(sm.gsv, "_all_claimed_proxy_ports", return_value={17921}),
            mock.patch.object(sm, "_tcp_listening", return_value=True),
        ):
            r1 = pools.add_pool_account(
                self.root,
                "social-mobile",
                email="alice@gmail.com",
                name="tk_alice",
                platform="tiktok",
                handle="@alice_tok",
                phone="+14155550101",
                password="SecretPass!1",
                totp_secret="JBSWY3DPEHPK3PXP",
                device_template="samsung_s23u",
            )
            r2 = pools.add_pool_account(
                self.root,
                "social-mobile",
                email="bob@gmail.com",
                name="ig_bob",
                platform="instagram",
                handle="@bob_ig",
                device_template="pixel_8_pro",
            )

            self.assertEqual(r1["account"]["adb_port"], 15601)
            self.assertEqual(r2["account"]["adb_port"], 15602)
            # 17921 is claimed globally, so r1 takes 17922 and r2 takes 17923
            self.assertEqual(r1["account"]["proxy_port"], 17922)
            self.assertEqual(r2["account"]["proxy_port"], 17923)
            self.assertNotEqual(r1["device_profile"]["serialno"], r2["device_profile"]["serialno"])

            sdir1 = sm._slot_dir(self.root, "tk_alice")
            self.assertTrue((sdir1 / "upper").is_dir())
            self.assertTrue((sdir1 / "work").is_dir())
            self.assertTrue((sdir1 / "merged").is_dir())

            creds = pools.get_account_credentials(self.root, "social-mobile", "tk_alice")
            self.assertTrue(creds["has_password"])
            self.assertTrue(creds["has_totp"])
            self.assertEqual(len(creds["totp"]["code"]), 6)
            revealed = pools.reveal_account_password(self.root, "social-mobile", "tk_alice")
            self.assertEqual(revealed["password"], "SecretPass!1")

            detail = pools.read_pool_detail(self.root, "social-mobile", probe=True)
            self.assertEqual(detail["summary"]["total"], 2)
            self.assertEqual(detail["summary"]["ok"], 2)
            row1 = next(x for x in detail["accounts"] if x["name"] == "tk_alice")
            self.assertEqual(row1["group"], "valid")
            self.assertEqual(row1["plan"], "TikTok")
            self.assertEqual(row1["model"], "SM-S918B")
            self.assertEqual(row1["remote_target"], "emulator:tk_alice")

            all_pools = pools.list_all_pools(self.root, summary_only=True)
            self.assertTrue(any(p["pool"] == "social-mobile" for p in all_pools))

    def test_hot_warm_cold_lru_budget_and_snapshot_restore(self) -> None:
        with (
            mock.patch.object(sm.gsv, "_listening_clash_ports", return_value=[17931, 17932, 17933]),
            mock.patch.object(sm.gsv, "_load_clash_port_node_map", return_value={}),
            mock.patch.object(sm.gsv, "_all_claimed_proxy_ports", return_value=set()),
        ):
            for idx, nm in enumerate(("slot_a", "slot_b", "slot_c"), start=1):
                pools.add_pool_account(self.root, "social-mobile", name=nm, platform="tiktok", handle=f"@{nm}")
                sm._record_slot_activity(self.root, nm, last_active_at=1000 + idx * 10)

        sm.save_social_policy(self.root, {"max_hot": 2, "max_warm": 1})
        state_map = {
            "agui-social-slot_a": {"exists": True, "running": True, "paused": False, "status": "running", "pid": 101, "cid": "c1", "memory_mb": 400, "anon_mb": 300},
            "agui-social-slot_b": {"exists": True, "running": True, "paused": False, "status": "running", "pid": 102, "cid": "c2", "memory_mb": 420, "anon_mb": 320},
            "agui-social-slot_c": {"exists": False, "running": False, "paused": False, "status": "stopped", "pid": 0, "cid": "", "memory_mb": 0, "anon_mb": 0},
        }
        docker_calls: list[list[str]] = []

        def fake_subproc_run(cmd, **_kw):
            docker_calls.append(list(cmd))
            if len(cmd) >= 2 and cmd[1] == "pause":
                cname = cmd[2]
                state_map[cname].update({"running": False, "paused": True, "status": "paused"})
            elif len(cmd) >= 2 and cmd[1] == "unpause":
                cname = cmd[2]
                state_map[cname].update({"running": True, "paused": False, "status": "running"})
            elif len(cmd) >= 2 and cmd[1] == "run" and "--name" in cmd:
                nm_idx = cmd.index("--name") + 1
                cname = cmd[nm_idx]
                if cname.startswith("agui-social-"):
                    state_map[cname] = {"exists": True, "running": True, "paused": False, "status": "running", "pid": 103, "cid": "c3", "memory_mb": 450, "anon_mb": 350}
            elif any("tar" in str(x) for x in cmd) and any(str(x).endswith(".snapshot.tar.gz.tmp") for x in cmd):
                # Create empty dummy tar file when snapshot runs
                for tok in cmd:
                    if str(tok).endswith(".snapshot.tar.gz.tmp"):
                        Path(tok).write_bytes(b"fake-tar-gz")
            return mock.MagicMock(returncode=0, stdout="", stderr="")

        base_dir = sm.golden_base_dir(self.root)
        (base_dir / "system").mkdir(parents=True, exist_ok=True)
        (base_dir / "data").mkdir(parents=True, exist_ok=True)

        with (
            mock.patch.object(sm, "_docker_bin", return_value="/usr/bin/docker"),
            mock.patch.object(sm, "_adb_bin", return_value="/usr/bin/adb"),
            mock.patch.object(sm, "_inspect_container_sync", side_effect=lambda _d, cn: dict(state_map.get(cn, {"exists": False, "running": False, "paused": False, "status": "stopped", "pid": 0, "cid": "", "memory_mb": 0, "anon_mb": 0}))),
            mock.patch.object(sm, "_mount_slot_overlay", side_effect=lambda r, sid, _d: sm._slot_dir(r, sid) / "merged"),
            mock.patch.object(sm, "_unmount_slot_overlay"),
            mock.patch.object(sm, "_ensure_binder_loaded"),
            mock.patch.object(sm, "_start_slot_tproxy", return_value=(True, "ok")),
            mock.patch.object(sm, "_stop_slot_tproxy"),
            mock.patch.object(sm, "_run_adb", return_value=(0, "1")),
            mock.patch("subprocess.run", side_effect=fake_subproc_run),
        ):
            # Launch slot_c -> slot_a is oldest active -> auto-frozen (warm = 1)
            res_c = sm.launch_social_slot(self.root, "slot_c", install_app=False, open_app=False)
            self.assertTrue(res_c["ok"])
            self.assertIn("auto_frozen:slot_a", res_c["budget_actions"])
            self.assertEqual(state_map["agui-social-slot_a"]["status"], "paused")

            # Add slot_d so launching slot_d auto-freezes slot_b, exceeding max_warm=1 and archiving slot_a
            sm._record_slot_activity(self.root, "slot_b", last_active_at=1020)
            sm._record_slot_activity(self.root, "slot_a", last_active_at=900)
            sm._record_slot_activity(self.root, "slot_c", last_active_at=1050)
            with (
                mock.patch.object(sm.gsv, "_listening_clash_ports", return_value=[17934]),
                mock.patch.object(sm.gsv, "_load_clash_port_node_map", return_value={}),
                mock.patch.object(sm.gsv, "_all_claimed_proxy_ports", return_value=set()),
            ):
                pools.add_pool_account(self.root, "social-mobile", name="slot_d", platform="instagram", handle="@slot_d")
            sm._record_slot_activity(self.root, "slot_d", last_active_at=1060)

            res_d = sm.launch_social_slot(self.root, "slot_d", install_app=False, open_app=False)
            self.assertTrue(res_d["ok"])
            self.assertIn("auto_frozen:slot_b", res_d["budget_actions"])
            self.assertIn("auto_archived:slot_a", res_d["budget_actions"])

            snap = sm.snapshot_social_slot(self.root, "slot_c")
            self.assertTrue(snap["ok"])
            self.assertTrue((sm._slot_vault_dir(self.root, "slot_c") / "snapshot.tar.gz").is_file())
            rst = sm.restore_social_slot(self.root, "slot_c")
            self.assertTrue(rst["restored"])

            del_res = pools.delete_pool_account(self.root, "social-mobile", "slot_c", purge=True)
            self.assertTrue(del_res["purged"])
            self.assertFalse(sm._slot_vault_dir(self.root, "slot_c").exists())

    def test_multi_device_remote_target_routing(self) -> None:
        self.assertEqual(pools._normalize_remote_target("emulator:tk_one"), "emulator:tk_one")
        self.assertEqual(pools._normalize_remote_target("EMULATOR"), "emulator")
        with self.assertRaises(ValueError):
            pools._normalize_remote_target("emulator:")
        with self.assertRaises(ValueError):
            pools._normalize_remote_target("bogus")

        with (
            mock.patch.object(sm.gsv, "_listening_clash_ports", return_value=[17941]),
            mock.patch.object(sm.gsv, "_load_clash_port_node_map", return_value={17941: "UK-1"}),
            mock.patch.object(sm.gsv, "_all_claimed_proxy_ports", return_value=set()),
        ):
            pools.add_pool_account(self.root, "social-mobile", name="xhs_one", platform="xiaohongshu", handle="@xhs1")

        adb_calls: list[list[str]] = []

        def fake_adb_sync(_bin, args, **_kw):
            adb_calls.append(list(args))
            if "get-state" in args:
                return 0, "device"
            return 0, "ok"

        with (
            mock.patch.object(pools, "_discover_android_env", return_value={"adb_bin": "/usr/bin/adb"}),
            mock.patch.object(pools, "_run_adb_sync", side_effect=fake_adb_sync),
        ):
            inp = pools.dispatch_remote_input(
                self.root,
                "emulator:xhs_one",
                {"type": "swipe", "x1": 100, "y1": 500, "x2": 100, "y2": 200, "stream_width": 540, "stream_height": 960, "device_width": 540, "device_height": 960},
            )
            self.assertTrue(inp["ok"])
            self.assertEqual(inp["action"], "swipe")
            self.assertTrue(any(args[:2] == ["-s", "127.0.0.1:15601"] for args in adb_calls))

    def test_import_sealed_gmails_and_auto_inject_on_launch(self) -> None:
        fake_cookies = [
            {"name": "SID", "value": "sid123", "domain": ".google.com", "path": "/", "secure": True},
            {"name": "HSID", "value": "hsid123", "domain": ".google.com", "path": "/", "secure": True},
        ]
        fake_ed = {
            "emails": [
                {"canonical_email": "alicesealed@gmail.com", "display_email": "alice.sealed@gmail.com", "provider": "gmail", "gmail_session": {"seal_level": "sealed"}},
                {"canonical_email": "bobunsealed@gmail.com", "display_email": "bob.unsealed@gmail.com", "provider": "gmail", "gmail_session": {"seal_level": "unsealed"}},
            ]
        }

        def fake_load_cookies(_root, email):
            if "alice" in email:
                return list(fake_cookies), {"email": "alicesealed@gmail.com", "origins": []}
            return [], {}

        def fake_creds(_root, *, email="", **_kw):
            if "alice" in email:
                return {"password": "AlicePass!99", "totp_secret": "JBSWY3DPEHPK3PXP", "recovery_email": "rec@example.com"}
            return {}

        import email_directory as ed  # noqa: E402
        import cred_lookup as cl  # noqa: E402

        with (
            mock.patch.object(ed, "list_email_directory", return_value=fake_ed),
            mock.patch.object(sm.gsv, "load_master_vault_cookies", side_effect=fake_load_cookies),
            mock.patch.object(sm.gsv, "summarize_google_cookies", side_effect=lambda cks: {"valid_auth": bool(cks)}),
            mock.patch.object(sm.gsv, "ensure_live_proxy_for_email", return_value={"proxy_port": 17941, "proxy_node": "US-Node-1"}),
            mock.patch.object(sm.gsv, "_listening_clash_ports", return_value=[17941, 17942]),
            mock.patch.object(sm.gsv, "_load_clash_port_node_map", return_value={17941: "US-Node-1", 17942: "JP-Node-2"}),
            mock.patch.object(sm.gsv, "_all_claimed_proxy_ports", return_value=set()),
            mock.patch.object(sm, "_tcp_listening", return_value=True),
            mock.patch.object(cl, "load_credentials_for_account", side_effect=fake_creds),
        ):
            res1 = sm.import_sealed_gmails_to_social_pool(
                self.root,
                emails=["alice.sealed@gmail.com", "bob.unsealed@gmail.com"],
                platform="youtube",
                only_sealed=True,
                launch_and_inject=False,
            )
            self.assertTrue(res1["ok"])
            self.assertEqual(res1["count"], 1)
            self.assertEqual(len(res1["failed"]), 1)
            yt_slot = res1["imported"][0]

            # Dedup on same platform
            res_dup = sm.import_sealed_gmails_to_social_pool(
                self.root,
                emails=["alice.sealed@gmail.com"],
                platform="youtube",
                only_sealed=True,
            )
            self.assertEqual(res_dup["count"], 0)
            self.assertEqual(len(res_dup["skipped"]), 1)

            # Reuse same sealed Gmail on another isolated platform slot
            res2 = sm.import_sealed_gmails_to_social_pool(
                self.root,
                emails=["alice.sealed@gmail.com"],
                platform="reddit",
                only_sealed=True,
            )
            self.assertEqual(res2["count"], 1)
            rd_slot = res2["imported"][0]
            self.assertNotEqual(yt_slot, rd_slot)

            det = sm.read_social_pool_detail(self.root, probe=True)
            yt_row = next(x for x in det["accounts"] if x["name"] == yt_slot)
            self.assertEqual(yt_row["proxy_port"], 17941)
            self.assertTrue(yt_row["gmail_pending_inject"])
            self.assertFalse(yt_row["gmail_injected"])
            self.assertTrue(yt_row["has_password"])
            self.assertTrue(yt_row["has_totp"])

            # Launch slot should auto-inject sealed Gmail cookies into mobile Chromium
            base_dir = sm.golden_base_dir(self.root)
            (base_dir / "system").mkdir(parents=True, exist_ok=True)
            (base_dir / "data").mkdir(parents=True, exist_ok=True)
            state_map = {
                f"agui-social-{yt_slot}": {"exists": False, "running": False, "paused": False, "status": "stopped", "pid": 0, "cid": "", "memory_mb": 0, "anon_mb": 0}
            }

            def fake_run(cmd, **_kw):
                if len(cmd) >= 2 and cmd[1] == "run" and "--name" in cmd:
                    cname = cmd[cmd.index("--name") + 1]
                    if cname.startswith("agui-social-"):
                        state_map[cname] = {"exists": True, "running": True, "paused": False, "status": "running", "pid": 202, "cid": "c202", "memory_mb": 300, "anon_mb": 200}
                return mock.MagicMock(returncode=0, stdout="", stderr="")

            def fake_adb(_adb, args, **_kw):
                if args[2:4] == ["shell", "getprop"]:
                    return 0, "1"
                if args[2:5] == ["shell", "pm", "list"]:
                    return 0, "package:org.chromium.chrome"
                return 0, ""

            with (
                mock.patch.object(sm, "_docker_bin", return_value="/usr/bin/docker"),
                mock.patch.object(sm, "_adb_bin", return_value="/usr/bin/adb"),
                mock.patch.object(sm, "_inspect_container_sync", side_effect=lambda _d, cn: dict(state_map.get(cn, {"exists": False, "running": False, "paused": False, "status": "stopped", "pid": 0, "cid": "", "memory_mb": 0, "anon_mb": 0}))),
                mock.patch.object(sm, "_ensure_binder_loaded"),
                mock.patch.object(sm, "_mount_slot_overlay", return_value=sm._slot_dir(self.root, yt_slot) / "merged"),
                mock.patch.object(sm, "_start_slot_tproxy", return_value=(True, "tproxy->127.0.0.1:17941")),
                mock.patch.object(sm.subprocess, "run", side_effect=fake_run),
                mock.patch.object(sm, "_run_adb", side_effect=fake_adb),
                mock.patch.object(pools, "_android_cdp_inject_and_navigate", return_value=2) as m_cdp,
            ):
                lres = sm.launch_social_slot(self.root, yt_slot, install_app=True, open_app=True)
                self.assertTrue(lres["gmail_injected"])
                self.assertEqual(lres["gmail_cookie_count"], 2)
                m_cdp.assert_called_once()
                self.assertEqual(m_cdp.call_args[0][3], "https://m.youtube.com/")

                det2 = sm.read_social_pool_detail(self.root, probe=True)
                yt_row2 = next(x for x in det2["accounts"] if x["name"] == yt_slot)
                self.assertTrue(yt_row2["gmail_injected"])
                self.assertFalse(yt_row2["gmail_pending_inject"])

                # Manual re-inject call
                inj = sm.inject_social_slot_gmail(self.root, yt_slot, target_url="https://studio.youtube.com/")
                self.assertTrue(inj["ok"])
                self.assertEqual(inj["target_url"], "https://studio.youtube.com/")


class TestSocialMobileHttpApi(AioHTTPTestCase):
    async def get_application(self):
        self._td = tempfile.TemporaryDirectory()
        self.root = Path(self._td.name)
        for p in pools.POOL_ORDER:
            (self.root / "bots" / p / "profiles").mkdir(parents=True, exist_ok=True)
            (self.root / "bots" / p / "state").mkdir(parents=True, exist_ok=True)
            (self.root / "bots" / p / "config.json").write_text('{"accounts": []}', encoding="utf-8")
        (self.root / "bots/social-mobile/state/accounts-status.json").write_text('{"accounts": {}}', encoding="utf-8")
        (self.root / "state").mkdir(parents=True, exist_ok=True)
        (self.root / "workspace").mkdir(parents=True, exist_ok=True)
        self.dist = self.root / "dist"
        self.dist.mkdir()
        (self.dist / "index.html").write_text("<html><body>MOCK_UI</body></html>")
        self.app_inst = ui_server.AiGroupChatUiApp(self.root, static_dir=self.dist, override_token="test-ui-pass-123456")
        return self.app_inst.build_app()

    async def tearDownAsync(self) -> None:
        self._td.cleanup()
        await super().tearDownAsync()

    @unittest_run_loop
    async def test_social_mobile_http_lifecycle(self) -> None:
        r_login = await self.client.post("/api/auth/login", json={"token": "test-ui-pass-123456"})
        self.assertEqual(r_login.status, 200)
        with (
            mock.patch.object(sm.gsv, "_listening_clash_ports", return_value=[17951, 17952]),
            mock.patch.object(sm.gsv, "_load_clash_port_node_map", return_value={17951: "SG-A", 17952: "US-B"}),
            mock.patch.object(sm.gsv, "_all_claimed_proxy_ports", return_value=set()),
            mock.patch.object(sm, "_tcp_listening", return_value=True),
        ):
            r_add = await self.client.post("/api/pools/social-mobile/accounts", json={
                "platform": "instagram",
                "handle": "@brand_ig",
                "phone": "+12025550199",
                "device_template": "pixel_8_pro",
                "password": "IgPassword!9",
            })
            self.assertEqual(r_add.status, 200)
            d_add = await r_add.json()
            self.assertTrue(d_add["ok"])
            acct_name = d_add["account"]["name"]

            r_det = await self.client.get("/api/pools/social-mobile")
            self.assertEqual(r_det.status, 200)
            d_det = await r_det.json()
            self.assertEqual(d_det["pool"], "social-mobile")
            self.assertEqual(len(d_det["accounts"]), 1)
            self.assertIn("social_runtime", d_det["extra"])

            r_ov = await self.client.get("/api/overview")
            self.assertEqual(r_ov.status, 200)
            d_ov = await r_ov.json()
            self.assertTrue(any(p["pool"] == "social-mobile" for p in d_ov["pools"]))

            r_upd = await self.client.post(f"/api/pools/social-mobile/account/{acct_name}/credentials-update", json={
                "email": "brand@example.com",
                "totp_secret": "JBSWY3DPEHPK3PXP",
            })
            self.assertEqual(r_upd.status, 200)
            d_upd = await r_upd.json()
            self.assertTrue(d_upd["has_totp"])

            r_set = await self.client.post("/api/pools/social-mobile/settings", json={"max_hot": 4, "max_warm": 10})
            self.assertEqual(r_set.status, 200)
            d_set = await r_set.json()
            self.assertEqual(d_set["policy"]["max_hot"], 4)

            with mock.patch.object(sm, "launch_social_slot", return_value={
                "ok": True, "account": acct_name, "slot_id": acct_name, "container_name": f"agui-social-{acct_name}",
                "adb_serial": "127.0.0.1:15601", "proxy_port": 17951, "resumed_from_freeze": False,
            }):
                r_open = await self.client.post(f"/api/pools/social-mobile/account/{acct_name}/open", json={})
                self.assertEqual(r_open.status, 200)
                d_open = await r_open.json()
                self.assertEqual(d_open["target"], f"emulator:{acct_name}")

            with mock.patch.object(sm, "list_active_emulator_targets", return_value=[{"target": f"emulator:{acct_name}", "name": acct_name, "container_state": "running"}]):
                r_info = await self.client.get("/api/pools/remote-desktop/info?target=recovery")
                self.assertEqual(r_info.status, 200)
                d_info = await r_info.json()
                self.assertEqual(len(d_info["emulator_targets"]), 1)

            r_del = await self.client.delete(f"/api/pools/social-mobile/account/{acct_name}", json={"purge": True})
            self.assertEqual(r_del.status, 200)

    @unittest_run_loop
    async def test_social_mobile_import_sealed_gmails_http(self) -> None:
        r_login = await self.client.post("/api/auth/login", json={"token": "test-ui-pass-123456"})
        self.assertEqual(r_login.status, 200)
        with mock.patch.object(
            sm,
            "import_sealed_gmails_to_social_pool",
            return_value={
                "ok": True,
                "platform": "youtube",
                "platform_label": "YouTube",
                "imported": ["youtube_alice"],
                "skipped": [],
                "failed": [],
                "injected": [],
                "count": 1,
                "results": [],
            },
        ) as m_imp:
            r_imp = await self.client.post("/api/pools/social-mobile/import-sealed-gmails", json={
                "emails": ["alice@gmail.com"],
                "platform": "youtube",
                "launch_and_inject": False,
            })
            self.assertEqual(r_imp.status, 200)
            d_imp = await r_imp.json()
            self.assertEqual(d_imp["count"], 1)
            m_imp.assert_called_once()

        with mock.patch.object(
            sm,
            "inject_social_slot_gmail",
            return_value={"ok": True, "account": "youtube_alice", "cookie_count": 50, "proxy_port": 17941},
        ) as m_inj:
            r_inj = await self.client.post("/api/pools/social-mobile/account/youtube_alice/inject-gmail", json={})
            self.assertEqual(r_inj.status, 200)
            d_inj = await r_inj.json()
            self.assertTrue(d_inj["ok"])
            self.assertEqual(d_inj["cookie_count"], 50)
            m_inj.assert_called_once()


if __name__ == "__main__":
    unittest.main()
