#!/usr/bin/env python3
"""Unit & HTTP integration tests for X account pool plugin and dual-target sealing."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from aiohttp.test_utils import AioHTTPTestCase, TestClient, TestServer

UI_DIR = Path(__file__).resolve().parents[1]
if str(UI_DIR) not in sys.path:
    sys.path.insert(0, str(UI_DIR))

import platform_plugins as pp  # noqa: E402
import pools_helper as pools  # noqa: E402
import seal_targets  # noqa: E402
import server as ui_server  # noqa: E402
import x_account_pool as x_pool  # noqa: E402


class TestXAccountPoolUnit(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "bots").mkdir(parents=True, exist_ok=True)
        (self.root / "runtime" / "state").mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        with x_pool._X_SEAL_LOCK:
            x_pool._X_SEAL_SESSIONS.clear()
        self._tmp.cleanup()

    def test_plugin_and_pool_registration(self) -> None:
        self.assertIn("x", pp.PLATFORM_PLUGIN_ORDER)
        self.assertIn("x", pp.CORE_BUILTIN_IDS)
        self.assertIn("x", pp.DEFAULT_MANIFESTS)
        self.assertEqual(pp.DEFAULT_MANIFESTS["x"]["category"], "media")

        self.assertIn("x", pools.POOL_ORDER)
        self.assertIn("x", pools.POOL_META)
        self.assertIn("x", pools.ACCOUNT_MANAGE_POOLS)
        self.assertIn("x", pools.SAFE_POLICY_FIELDS)
        self.assertIn("x", pools.LOGIN_METHODS)

    def test_seal_targets_structure(self) -> None:
        # Add a custom host in seal_hosts.json to verify extensibility
        (self.root / "runtime" / "state" / "seal_hosts.json").write_text(
            json.dumps({"hosts": [{"id": "gpu-vm01", "name": "GPU VM01", "online": True}]}),
            encoding="utf-8",
        )
        res = seal_targets.list_seal_targets(self.root, force=True)
        self.assertTrue(res["ok"])
        host_ids = [h["id"] for h in res["hosts"]]
        self.assertIn("leishen", host_ids)
        self.assertIn("thinkbook", host_ids)
        self.assertIn("gpu-vm01", host_ids)

        phone_ids = [p["id"] for p in res["phones"]]
        self.assertIn("cloud:isolated", phone_ids)
        self.assertIn("cloud:minimal", phone_ids)
        self.assertTrue(all(p["group"] in ("cloud", "physical") for p in res["phones"]))

    def test_add_sources_masking_reveal_export_and_delete(self) -> None:
        # Empty pool should work cleanly
        empty_det = pools.read_pool_detail(self.root, "x")
        self.assertEqual(empty_det["pool"], "x")
        self.assertEqual(empty_det["summary"]["total"], 0)

        # 1. Token import -> auto-sealed to leishen host
        r_tok = x_pool.add_x_account(
            self.root,
            handle="@alice_ai",
            email="alice@gmail.com",
            source="token_import",
            auth_token="tok_alice_secret_123456",
            ct0="ct0_alice_xyz",
            proxy_port=17932,
            proxy_node="US01",
        )
        self.assertTrue(r_tok["ok"])
        nm_alice = r_tok["account"]
        self.assertEqual(r_tok["entry"]["host_sealed_count"], 1)
        self.assertEqual(r_tok["entry"]["seals"]["hosts"]["leishen"]["status"], "sealed")

        # 2. Password + 2FA -> unsealed initially, secret masked in detail/credentials
        r_pw = x_pool.add_x_account(
            self.root,
            handle="@bob_growth",
            email="bob@gmail.com",
            source="password_2fa",
            password="super_secret_password!",
            totp_secret="JBSWY3DPEHPK3PXP",
            proxy_port=17955,
        )
        nm_bob = r_pw["account"]
        det = pools.read_pool_detail(self.root, "x")
        self.assertEqual(det["summary"]["total"], 2)
        self.assertEqual(det["summary"]["sealed_hosts"], 1)
        self.assertEqual(det["summary"]["unsealed"], 1)

        det_json = json.dumps(det)
        self.assertNotIn("tok_alice_secret_123456", det_json)
        self.assertNotIn("super_secret_password!", det_json)
        self.assertNotIn("JBSWY3DPEHPK3PXP", det_json)

        creds = pools.get_account_credentials(self.root, "x", nm_bob)
        self.assertTrue(creds["has_password"])
        self.assertTrue(creds["has_totp"])
        self.assertEqual(len(creds["totp"]["code"]), 6)

        rev = pools.reveal_account_password(self.root, "x", nm_bob)
        self.assertEqual(rev["password"], "super_secret_password!")
        self.assertEqual(rev["totp_secret"], "JBSWY3DPEHPK3PXP")

        exp = x_pool.export_x_account_session(self.root, nm_alice)
        self.assertEqual(exp["auth_token"], "tok_alice_secret_123456")
        self.assertEqual(exp["ct0"], "ct0_alice_xyz")
        self.assertEqual(exp["proxy_port"], 17932)

        # Delete
        dres = pools.delete_pool_account(self.root, "x", nm_bob, purge=True)
        self.assertTrue(dres["ok"])
        self.assertEqual(pools.read_pool_detail(self.root, "x")["summary"]["total"], 1)

    def test_dual_target_host_verify_gate_and_cloud_phone_auto_sleep(self) -> None:
        r_add = x_pool.add_x_account(
            self.root,
            handle="@claire_dev",
            email="claire@gmail.com",
            source="gmail_sso",
            proxy_port=17941,
            proxy_node="JP02",
        )
        nm = r_add["account"]

        # Host seal: complete without auth_token must fail with needs_login=True
        st_h = x_pool.start_x_seal_session(self.root, nm, target_kind="host", target_id="leishen")
        self.assertTrue(st_h["ok"])
        sid_h = st_h["session"]["session_id"]
        self.assertEqual(st_h["session"]["proxy_port"], 17941)

        comp_fail = x_pool.complete_x_seal_session(self.root, sid_h)
        self.assertFalse(comp_fail["ok"])
        self.assertTrue(comp_fail["needs_login"])

        # Simulate login cookie written to storage_state.json
        prof = self.root / "bots" / "x" / "profiles" / nm
        prof.mkdir(parents=True, exist_ok=True)
        (prof / "storage_state.json").write_text(
            json.dumps({"cookies": [{"name": "auth_token", "value": "live_tok_999", "domain": ".x.com", "path": "/"}]}),
            encoding="utf-8",
        )
        comp_ok = x_pool.complete_x_seal_session(self.root, sid_h)
        self.assertTrue(comp_ok["ok"])
        self.assertEqual(comp_ok["account"]["host_sealed_count"], 1)
        self.assertIsNone(comp_ok["account"]["active_lock"])

        # Cloud isolated phone seal with mocked social_mobile launch/snapshot/stop -> sealed_cold
        with (
            mock.patch.object(x_pool.social_mobile, "launch_social_slot", return_value={"adb_serial": "127.0.0.1:15601", "launched_app": False}),
            mock.patch.object(x_pool.social_mobile, "snapshot_social_slot", return_value={"ok": True, "snapshot": {"snapshot_mb": 42.5}}),
            mock.patch.object(x_pool.social_mobile, "stop_social_slot", return_value={"ok": True, "state": "stopped"}) as m_stop,
        ):
            st_p = x_pool.start_x_seal_session(self.root, nm, target_kind="phone", target_id="cloud:isolated", auto_sleep_cloud=True)
            self.assertTrue(st_p["ok"])
            sid_p = st_p["session"]["session_id"]
            self.assertEqual(st_p["session"]["proxy_port"], 17941)  # same proxy enforced!
            self.assertTrue(st_p["session"]["viewer_target"].startswith("emulator:"))

            comp_p = x_pool.complete_x_seal_session(self.root, sid_p, auto_sleep_cloud=True)
            self.assertTrue(comp_p["ok"])
            m_stop.assert_called_once()
            self.assertEqual(comp_p["account"]["seals"]["phones"]["cloud:isolated"]["status"], "sealed_cold")
            self.assertTrue(comp_p["account"]["dual_sealed"])

        # Cancel path clears active lock
        st_c = x_pool.start_x_seal_session(self.root, nm, target_kind="host", target_id="leishen")
        sid_c = st_c["session"]["session_id"]
        x_pool.cancel_x_seal_session(self.root, sid_c)
        det = pools.read_pool_detail(self.root, "x")
        self.assertIsNone(det["accounts"][0]["active_lock"])



    def test_import_sealed_gmails_uses_list_email_directory_and_dedupes(self) -> None:
        fake_dir = {
            "emails": [
                {
                    "canonical_email": "aliceone@gmail.com",
                    "display_email": "Alice.One@gmail.com",
                    "provider": "gmail",
                    "gmail_session": {"seal_level": "sealed", "pinned_proxy_port": 17932, "pinned_proxy_node": "US01"},
                },
                {
                    "canonical_email": "bobunsealed@gmail.com",
                    "display_email": "bobunsealed@gmail.com",
                    "provider": "gmail",
                    "gmail_session": {"seal_level": "unsealed", "pinned_proxy_port": 0},
                },
            ]
        }
        import email_directory as _ed
        with mock.patch.object(_ed, "list_email_directory", return_value=fake_dir):
            res1 = x_pool.import_sealed_gmails_to_x_pool(self.root)
            self.assertTrue(res1["ok"])
            self.assertEqual(res1["imported_count"], 1)
            self.assertEqual(res1["skipped_count"], 0)
            det = pools.read_pool_detail(self.root, "x")
            self.assertEqual(det["accounts"][0]["proxy_port"], 17932)
            # Second call should skip canonical duplicate
            res2 = x_pool.import_sealed_gmails_to_x_pool(self.root)
            self.assertEqual(res2["imported_count"], 0)
            self.assertEqual(res2["skipped_count"], 1)

    def test_email_directory_phone_seal_start_and_complete(self) -> None:
        import email_directory as _ed
        r_start = _ed.start_gmail_phone_seal(self.root, "Alice.One@gmail.com", target_id="cloud:isolated")
        self.assertTrue(r_start["ok"])
        self.assertEqual(r_start["mode"], "isolated")
        self.assertTrue(r_start["target"].startswith("emulator:"))
        slot_id = r_start["slot_id"]

        with (
            mock.patch.object(x_pool.social_mobile, "snapshot_social_slot", return_value={"ok": True, "snapshot": {"snapshot_mb": 30.2}}),
            mock.patch.object(x_pool.social_mobile, "stop_social_slot", return_value={"ok": True}) as m_stop,
        ):
            r_comp = _ed.complete_gmail_phone_seal(
                self.root,
                "Alice.One@gmail.com",
                target_id="cloud:isolated",
                slot_id=slot_id,
                auto_sleep_cloud=True,
            )
            self.assertTrue(r_comp["ok"])
            m_stop.assert_called_once()
            self.assertEqual(r_comp["phone_seal"]["status"], "sealed_cold")
            saved = _ed._load_gmail_sessions(self.root).get("aliceone@gmail.com") or {}
            self.assertEqual(saved["phone_seals"]["cloud:isolated"]["status"], "sealed_cold")


class TestXAccountPoolHTTP(AioHTTPTestCase):
    async def get_application(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        for p in pools.POOL_ORDER:
            (self.root / "bots" / p / "profiles").mkdir(parents=True, exist_ok=True)
            (self.root / "bots" / p / "state").mkdir(parents=True, exist_ok=True)
            (self.root / "bots" / p / "config.json").write_text('{"accounts": []}', encoding="utf-8")
        (self.root / "runtime" / "state").mkdir(parents=True, exist_ok=True)
        (self.root / "state").mkdir(parents=True, exist_ok=True)
        (self.root / "workspace").mkdir(parents=True, exist_ok=True)
        self.dist = self.root / "dist"
        self.dist.mkdir()
        (self.dist / "index.html").write_text("<html>MOCK_UI</html>", encoding="utf-8")
        self.app_inst = ui_server.AiGroupChatUiApp(self.root, static_dir=self.dist, override_token="test-ui-pass-123456")
        return self.app_inst.build_app()

    async def tearDownAsync(self):
        with x_pool._X_SEAL_LOCK:
            x_pool._X_SEAL_SESSIONS.clear()
        self._tmp.cleanup()
        await super().tearDownAsync()

    async def test_x_http_routes_end_to_end(self):
        hdr = {"Authorization": "Bearer test-ui-pass-123456"}
        r_st = await self.client.get("/api/seal-targets", headers=hdr)
        self.assertEqual(r_st.status, 200)
        d_st = await r_st.json()
        self.assertTrue(d_st["ok"])
        self.assertTrue(any(h["id"] == "leishen" for h in d_st["hosts"]))
        self.assertTrue(any(p["id"] == "cloud:isolated" for p in d_st["phones"]))

        r_pl = await self.client.get("/api/platform-plugins", headers=hdr)
        self.assertEqual(r_pl.status, 200)
        d_pl = await r_pl.json()
        self.assertTrue(any(p["id"] == "x" and p["installed"] for p in d_pl["plugins"]))

        r_add = await self.client.post("/api/pools/x/accounts", headers=hdr, json={
            "handle": "@http_x_user",
            "email": "httpx@gmail.com",
            "source": "token_import",
            "auth_token": "tok_http_abc",
            "ct0": "ct0_http_xyz",
            "proxy_port": 17960,
        })
        self.assertEqual(r_add.status, 200)
        d_add = await r_add.json()
        acct = d_add["account"]

        r_det = await self.client.get("/api/pools/x", headers=hdr)
        self.assertEqual(r_det.status, 200)
        d_det = await r_det.json()
        self.assertEqual(d_det["pool"], "x")
        self.assertEqual(d_det["summary"]["sealed_hosts"], 1)

        r_start = await self.client.post("/api/pools/x/seal-session/start", headers=hdr, json={
            "account": acct,
            "target_kind": "host",
            "target_id": "leishen",
        })
        self.assertEqual(r_start.status, 200)
        sid = (await r_start.json())["session"]["session_id"]

        r_comp = await self.client.post(f"/api/pools/x/seal-session/{sid}/complete", headers=hdr, json={"force_record": False})
        self.assertEqual(r_comp.status, 200)
        self.assertTrue((await r_comp.json())["ok"])

        r_exp = await self.client.post(f"/api/pools/x/account/{acct}/export-session", headers=hdr, json={})
        self.assertEqual(r_exp.status, 200)
        d_exp = await r_exp.json()
        self.assertEqual(d_exp["auth_token"], "tok_http_abc")


        r_ps = await self.client.post("/api/emails/gmail/seal-phone/start", headers=hdr, json={
            "email": "httpx@gmail.com",
            "target_id": "cloud:minimal",
        })
        self.assertEqual(r_ps.status, 200)
        self.assertEqual((await r_ps.json())["target"], "emulator")

        r_pc = await self.client.post("/api/emails/gmail/seal-phone/complete", headers=hdr, json={
            "email": "httpx@gmail.com",
            "target_id": "cloud:minimal",
        })
        self.assertEqual(r_pc.status, 200)
        self.assertEqual((await r_pc.json())["phone_seal"]["status"], "sealed")

        r_del = await self.client.delete(f"/api/pools/x/account/{acct}", headers=hdr, json={"purge": True})
        self.assertEqual(r_del.status, 200)
        self.assertTrue((await r_del.json())["deleted"])


    async def test_gms_phone_sealer_classifier_and_http_lifecycle(self):
        import mobile_gms_sealer as gms
        from unittest import mock

        # 1. STRICT CAPTCHA guard must pause without emitting any tap coordinates
        captcha_xml = '''<?xml version="1.0" encoding="UTF-8"?>
        <hierarchy rotation="0">
          <node text="Verify it’s you" package="com.google.android.gms" class="android.widget.TextView" bounds="[40,180][500,240]" />
          <node text="I'm not a robot" package="com.google.android.gms" class="android.widget.CheckBox" clickable="true" bounds="[60,420][320,480]" />
          <node text="reCAPTCHA" package="com.google.android.gms" class="android.widget.TextView" bounds="[360,420][480,480]" />
          <node text="NEXT" package="com.google.android.gms" class="android.widget.Button" clickable="true" bounds="[378,798][510,870]" />
        </hierarchy>'''
        c_cap = gms.parse_and_classify_gms_xml(captcha_xml, "alice@gmail.com")
        self.assertEqual(c_cap["screen"], "captcha")
        self.assertTrue(c_cap["needs_human"])
        self.assertEqual(c_cap["pause_reason"], "captcha")
        self.assertNotIn("btn_center", c_cap)

        # 2. Email, Password, TOTP, and Consent screens
        email_xml = '''<hierarchy>
          <node text="Sign in" package="com.google.android.gms" class="android.widget.TextView" bounds="[40,120][300,180]" />
          <node text="" content-desc="Email or phone" package="com.google.android.gms" class="android.widget.EditText" enabled="true" bounds="[40,300][500,380]" />
          <node text="Forgot email?" package="com.google.android.gms" class="android.widget.Button" clickable="true" bounds="[40,400][220,450]" />
          <node text="NEXT" package="com.google.android.gms" class="android.widget.Button" clickable="true" enabled="true" bounds="[380,800][500,860]" />
        </hierarchy>'''
        c_em = gms.parse_and_classify_gms_xml(email_xml, "alice@gmail.com")
        self.assertEqual(c_em["screen"], "email")
        self.assertEqual(c_em["edit_center"], (270, 340))
        self.assertEqual(c_em["next_center"], (440, 830))

        pw_xml = '''<hierarchy>
          <node text="Welcome" package="com.google.android.gms" class="android.widget.TextView" bounds="[40,120][300,180]" />
          <node text="" package="com.google.android.gms" class="android.widget.EditText" password="true" enabled="true" bounds="[40,300][500,380]" />
          <node text="NEXT" package="com.google.android.gms" class="android.widget.Button" clickable="true" enabled="true" bounds="[380,800][500,860]" />
        </hierarchy>'''
        c_pw = gms.parse_and_classify_gms_xml(pw_xml, "alice@gmail.com")
        self.assertEqual(c_pw["screen"], "password")

        agree_xml = '''<hierarchy>
          <node text="Welcome to your new account" package="com.google.android.gms" class="android.widget.TextView" bounds="[40,120][480,180]" />
          <node text="I agree" package="com.google.android.gms" class="android.widget.Button" clickable="true" enabled="true" bounds="[360,800][500,860]" />
        </hierarchy>'''
        c_ag = gms.parse_and_classify_gms_xml(agree_xml, "alice@gmail.com")
        self.assertEqual(c_ag["screen"], "consent_agree")
        self.assertEqual(c_ag["btn_center"], (430, 830))

        # 3. AccountManager dumpsys parser (must drop masked placeholders like xxxxxxxxxxx@xxxxx.xxx)
        fake_dumpsys = (
            "Accounts: 2\n"
            "  Account {name=Alice.Verify@gmail.com, type=com.google}\n"
            "  Account {name=xxxxxxxxxxx@xxxxx.xxx, type=com.google}\n"
        )
        with mock.patch.object(gms, "_adb_shell", return_value=(0, fake_dumpsys)):
            bound = gms.inspect_device_gms_accounts("adb", "127.0.0.1:15622")
            self.assertEqual(bound, ["aliceverify@gmail.com"])
            self.assertTrue(gms.is_email_gms_bound("adb", "127.0.0.1:15622", "alice.verify@gmail.com"))

        # 4. HTTP lifecycle: start -> job status -> complete_now (GMS bound + cold sleep) -> wake-phone
        hdr = {"Authorization": "Bearer test-ui-pass-123456"}
        r_s = await self.client.post("/api/emails/gmail/seal-phone/start", headers=hdr, json={
            "email": "Alice.Verify@gmail.com",
            "target_id": "cloud:isolated",
            "auto_sleep_cloud": True,
        })
        self.assertEqual(r_s.status, 200)
        d_s = await r_s.json()
        self.assertTrue(d_s["ok"])
        job_id = d_s["job_id"]
        self.assertTrue(job_id.startswith("gms_"))

        r_j = await self.client.get(f"/api/emails/gmail/seal-phone/job/{job_id}", headers=hdr)
        self.assertEqual(r_j.status, 200)
        self.assertEqual((await r_j.json())["job"]["email"], "aliceverify@gmail.com")

        with (
            mock.patch.object(x_pool.social_mobile, "snapshot_social_slot", return_value={"ok": True, "snapshot": {"snapshot_mb": 42.5}}),
            mock.patch.object(x_pool.social_mobile, "stop_social_slot", return_value={"ok": True}) as m_stop,
        ):
            r_act = await self.client.post(
                f"/api/emails/gmail/seal-phone/job/{job_id}/action",
                headers=hdr,
                json={"action": "complete_now", "gms_bound": True, "auto_sleep_cloud": True},
            )
            self.assertEqual(r_act.status, 200)
            d_act = await r_act.json()
            self.assertTrue(d_act["ok"])
            self.assertTrue(d_act["gms_bound"])
            self.assertEqual(d_act["seal_tier"], "gms_system")
            self.assertEqual(d_act["phone_seal"]["status"], "sealed_cold")
            self.assertFalse(d_act["phone_seal"]["can_receive_google_prompt"])
            self.assertEqual(d_act["phone_seal"]["gms_accounts"], [])
            m_stop.assert_called_once()

        r_wake = await self.client.post("/api/emails/gmail/wake-phone", headers=hdr, json={
            "email": "Alice.Verify@gmail.com",
            "target_id": "cloud:isolated",
        })
        self.assertEqual(r_wake.status, 200)
        d_wake = await r_wake.json()
        self.assertTrue(d_wake["ok"])
        self.assertTrue(d_wake["gms_bound"])
        self.assertEqual(d_wake["job"]["phase"], "awake_verify")


    async def test_phone_qr_scanner_decode_and_http_endpoint(self):
        import base64, io
        import qrcode
        import phone_qr_scanner as qr

        # Generate a crisp QR code image in memory
        img = qrcode.make("https://example.com/verify?code=12345")
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        raw_png = buf.getvalue()

        decoded = qr.decode_qr_from_bytes(raw_png)
        self.assertEqual(len(decoded), 1)
        self.assertEqual(decoded[0]["text"], "https://example.com/verify?code=12345")
        self.assertEqual(decoded[0]["kind"], "url")
        self.assertTrue(decoded[0]["auto_openable"])

        # HTTP endpoint test (decode_and_save + auto)
        hdr = {"Authorization": "Bearer test-ui-pass-123456"}
        b64 = "data:image/png;base64," + base64.b64encode(raw_png).decode("ascii")
        r_dec = await self.client.post("/api/pools/remote-desktop/phone-qr", headers=hdr, json={
            "target": "emulator:gmail_test",
            "mode": "decode_and_save",
            "image_base64": b64,
            "filename": "login_qr.png",
        })
        self.assertEqual(r_dec.status, 200)
        d_dec = await r_dec.json()
        self.assertTrue(d_dec["ok"])
        self.assertTrue(d_dec["saved_to_gallery"])
        self.assertEqual(d_dec["primary"]["text"], "https://example.com/verify?code=12345")

        r_auto = await self.client.post("/api/pools/remote-desktop/phone-qr", headers=hdr, json={
            "target": "emulator:gmail_test",
            "mode": "auto",
            "image_base64": b64,
            "filename": "login_qr.png",
        })
        self.assertEqual(r_auto.status, 200)
        d_auto = await r_auto.json()
        self.assertTrue(d_auto["ok"])
        self.assertTrue(d_auto["opened"])


if __name__ == "__main__":
    unittest.main()
