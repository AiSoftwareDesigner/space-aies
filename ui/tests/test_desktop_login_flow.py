#!/usr/bin/env python3
"""Unit & integration tests for unified 5-step remote-desktop auto-login state machine."""
from __future__ import annotations

import json
import os
import stat
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from aiohttp.test_utils import AioHTTPTestCase

UI_DIR = Path(__file__).resolve().parent.parent
if str(UI_DIR) not in sys.path:
    sys.path.insert(0, str(UI_DIR))

import desktop_login_flow as dlf  # noqa: E402
import pools_helper as pools  # noqa: E402
import server as ui_server  # noqa: E402
import video_bases_helper as vb  # noqa: E402


class TestButtonMatching(unittest.TestCase):
    def test_never_matches_close_or_destructive(self) -> None:
        for bad in (
            "Close",
            "close",
            "Close modal",
            "OK, Close",
            "close dialog",
            "关闭",
            "关闭弹窗",
            "Cancel",
            "Sign out",
            "Delete account",
            "Fechar",
            "Verify phone",
            "Send code",
        ):
            self.assertTrue(dlf.is_forbidden_button_text(bad), bad)
            self.assertFalse(dlf.is_exact_consent_button(bad), bad)
            self.assertFalse(dlf.is_exact_sso_button(bad), bad)

    def test_exact_consent_and_multilang_onboarding(self) -> None:
        for ok in (
            "OK, Got it.",
            "Next",
            "Continue",
            "Avançar",
            "Concluir",
            "Continuar",
            "Agree",
            "I agree",
            "Accept all",
            "同意",
            "继续",
            "下一步",
        ):
            self.assertTrue(dlf.is_exact_consent_button(ok), ok)
        for partial in ("Continue with something weird", "Next page results", "Agree to delete"):
            self.assertFalse(dlf.is_exact_consent_button(partial), partial)

    def test_exact_sso_buttons(self) -> None:
        for ok in (
            "Sign in with Google",
            "Continue with Google",
            "Fazer login com o Google",
            "使用 Google 账号登录",
        ):
            self.assertTrue(dlf.is_exact_sso_button(ok), ok)
        self.assertFalse(dlf.is_exact_sso_button("Google"))
        self.assertFalse(dlf.is_exact_sso_button("Sign in with Google and close"))


class TestPlatformEvaluatorsAndGates(unittest.TestCase):
    def test_kaggle_page_state_unverified_vs_verified(self) -> None:
        unv = dlf.evaluate_kaggle_page_state(
            "https://www.kaggle.com/settings/account",
            "Kaggle: Settings",
            "Phone verification | Your account is not verified. Verifying your account with a phone number allows you to do more.",
        )
        self.assertEqual(unv["status"], "verified")
        self.assertFalse(unv["phone_verified"])
        self.assertTrue(unv["logged_in"])

        hdr_only = dlf.evaluate_kaggle_page_state(
            "https://www.kaggle.com/settings/account",
            "Kaggle: Settings",
            "Account | Phone verification | Change email",
        )
        self.assertEqual(hdr_only["status"], "verified")
        self.assertFalse(hdr_only["phone_verified"])

        ver = dlf.evaluate_kaggle_page_state(
            "https://www.kaggle.com/settings/account",
            "Settings | Kaggle",
            "Phone verification | Verified | Identity verification | You've verified your identity using Persona | Kaggle GPU | 01:53 / 30 hrs",
        )
        self.assertEqual(ver["status"], "verified")
        self.assertTrue(ver["phone_verified"])

        persona_only = dlf.evaluate_kaggle_page_state(
            "https://www.kaggle.com/settings/account",
            "Settings | Kaggle",
            "Phone verification | Your account is not verified. | Identity verification | You've verified your identity using Persona",
        )
        self.assertEqual(persona_only["status"], "verified")
        self.assertFalse(persona_only["phone_verified"])

        hydrating = dlf.evaluate_kaggle_page_state(
            "https://www.kaggle.com/settings/account",
            "Settings | Kaggle",
            "Kaggle uses cookies from Google | OK, Got it.",
        )
        self.assertEqual(hydrating["status"], "loading_settings")
        self.assertFalse(hydrating["phone_verified"])

        login = dlf.evaluate_kaggle_page_state(
            "https://www.kaggle.com/account/login?returnUrl=%2Fsettings%2Faccount",
            "Kaggle: Login",
            "Sign In | Sign in with Google | OK, Got it.",
        )
        self.assertEqual(login["status"], "needs_login")
        self.assertFalse(login["logged_in"])

        banned = dlf.evaluate_kaggle_page_state(
            "https://www.kaggle.com/account/login?phase=startSignInTab&messageId=bannedL",
            "Kaggle: Your Home for Data Science",
            "Account unavailable | error | Your account has been suspended or banned.",
        )
        self.assertEqual(banned["status"], "banned")
        self.assertTrue(banned["banned"])
        self.assertFalse(banned["phone_verified"])
        rc_b, banner_b = dlf.classify_human_gate(
            "kaggle",
            "https://www.kaggle.com/account/login?phase=startSignInTab&messageId=bannedL",
            "Kaggle",
            "Your account has been suspended or banned.",
        )
        self.assertEqual(rc_b, "account_banned")
        self.assertIn("封禁", banner_b)

    def test_colab_page_state(self) -> None:
        ok = dlf.evaluate_colab_page_state(
            "https://colab.research.google.com/?hl=en",
            "Google Colab",
            "Welcome to Colab | New notebook | Examples",
            has_google_cookie=True,
        )
        self.assertEqual(ok["status"], "verified")
        self.assertTrue(ok["logged_in"])

        no_ck = dlf.evaluate_colab_page_state(
            "https://colab.research.google.com/?hl=en",
            "Google Colab",
            "New notebook",
            has_google_cookie=False,
        )
        self.assertEqual(no_ck["status"], "needs_login")

        sso = dlf.evaluate_colab_page_state(
            "https://accounts.google.com/v3/signin/identifier",
            "Sign in",
            "Sign in",
            has_google_cookie=False,
        )
        self.assertEqual(sso["status"], "needs_login")

    def test_human_gate_classification(self) -> None:
        rc, msg = dlf.classify_human_gate(
            "kaggle",
            "https://www.kaggle.com/settings/account",
            "Settings",
            "Your account is not verified. Phone verification",
        )
        self.assertIsNone(rc)
        self.assertEqual(msg, "")

        rc, _ = dlf.classify_human_gate(
            "colab",
            "https://accounts.google.com/v3/signin/challenge/totp",
            "Google",
            "2-Step Verification",
            has_visible_totp=True,
            pause_on_2fa=True,
        )
        self.assertEqual(rc, "two_factor")

        rc, _ = dlf.classify_human_gate(
            "kaggle",
            "https://www.kaggle.com/account/login",
            "Just a moment...",
            "Verify you are human",
            has_visible_captcha=True,
        )
        self.assertEqual(rc, "captcha")

        rc, _ = dlf.classify_human_gate(
            "colab",
            "https://accounts.google.com/v3/signin/challenge/pwd",
            "Google",
            "Enter your password",
            has_visible_password=True,
            has_creds_password=True,
        )
        self.assertIsNone(rc)

        rc, _ = dlf.classify_human_gate(
            "colab",
            "https://accounts.google.com/v3/signin/challenge/pwd",
            "Google",
            "Enter your password",
            has_visible_password=True,
            has_creds_password=False,
        )
        self.assertEqual(rc, "manual_login")


class TestPersistenceAndLocking(unittest.TestCase):
    def setUp(self) -> None:
        dlf._reset_flows_for_tests()

    def test_persist_kaggle_preserves_token_and_mode_600(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            tok_dir = root / "state/kaggle_tokens"
            tok_dir.mkdir(parents=True)
            tf = tok_dir / "demo_pro01.json"
            tf.write_text(json.dumps({
                "slot": "demo_pro01",
                "email": "demo.pro01@gmail.com",
                "username": "demo_kaggle_01",
                "has_token": True,
                "token": "KGAT_FAKE_DO_NOT_LOG",
            }))
            os.chmod(tf, 0o600)

            res = dlf.persist_kaggle_verification(
                root,
                slot="demo_pro01",
                email="demo.pro01@gmail.com",
                phone_verified=True,
                api_ok=True,
                api_status=200,
                username="demo_kaggle_01",
            )
            self.assertTrue(res["phone_verified"])
            saved_tok = json.loads(tf.read_text())
            self.assertEqual(saved_tok["token"], "KGAT_FAKE_DO_NOT_LOG")
            self.assertTrue(saved_tok["phone_verified"])
            self.assertEqual(saved_tok["api_http_status"], 200)
            self.assertEqual(stat.S_IMODE(tf.stat().st_mode), 0o600)

            st = json.loads((root / "bots/google-media/state/accounts-status.json").read_text())
            self.assertTrue(st["accounts"]["demo_pro01"]["kaggle_phone_verified"])
            self.assertTrue(st["accounts"]["demo_pro01"]["kaggle_ok"])

            vbs = json.loads((root / "state/video_bases_state.json").read_text())
            self.assertTrue(vbs["accounts"]["demopro01@gmail.com"]["kaggle_phone_verified"])

            idx = vb._load_kaggle_tokens_index(root)
            prof = vb.build_media_account_profile(
                root,
                email="demo.pro01@gmail.com",
                slot="demo_pro01",
                st_rec=st["accounts"]["demo_pro01"],
                kaggle_tokens_idx=idx,
            )
            self.assertTrue(prof["locks"]["kaggle_phone_verified"])

            ban_res = dlf.persist_kaggle_verification(
                root,
                slot="demo_pro01",
                email="demo.pro01@gmail.com",
                phone_verified=False,
                api_ok=False,
                api_status=401,
                username="demo_kaggle_01",
                banned=True,
            )
            self.assertTrue(ban_res["banned"])
            self.assertFalse(ban_res["phone_verified"])
            idx_after = vb._load_kaggle_tokens_index(root)
            st_after = json.loads((root / "bots/google-media/state/accounts-status.json").read_text())
            vbs_after = json.loads((root / "state/video_bases_state.json").read_text())
            prof_after = vb.build_media_account_profile(
                root,
                email="demo.pro01@gmail.com",
                slot="demo_pro01",
                st_rec=st_after["accounts"]["demo_pro01"],
                manual_acct=vbs_after["accounts"]["demopro01@gmail.com"],
                kaggle_tokens_idx=idx_after,
            )
            self.assertTrue(prof_after["locks"]["kaggle_banned"])
            self.assertFalse(prof_after["locks"]["kaggle_phone_verified"])
            self.assertFalse(prof_after["locks"]["kaggle_locked"])

    def test_persist_colab_verification(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            res = dlf.persist_colab_verification(
                root,
                slot="demo_trial03",
                email="demotrial03@gmail.com",
                colab_url="https://colab.research.google.com/?hl=en",
                proxy_port=17903,
                logged_in=True,
            )
            self.assertTrue(res["colab_ok"])
            st = json.loads((root / "bots/google-media/state/accounts-status.json").read_text())
            self.assertTrue(st["accounts"]["demo_trial03"]["colab_ok"])
            vbs = json.loads((root / "state/video_bases_state.json").read_text())
            self.assertTrue(vbs["accounts"]["demotrial03@gmail.com"]["live_probe"]["colab_logged_in"])
            self.assertEqual(vbs["accounts"]["demotrial03@gmail.com"]["colab_status"], "verified_live_sso")

    def test_per_profile_mutex_blocks_concurrent_acquire(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            prof = Path(td) / "prof_a"
            _k, tlk, fd = dlf._acquire_profile_lock(prof)
            try:
                with self.assertRaises(RuntimeError):
                    dlf._acquire_profile_lock(prof)
            finally:
                dlf._release_profile_lock(tlk, fd)
            # Re-acquirable after release
            _k2, tlk2, fd2 = dlf._acquire_profile_lock(prof)
            dlf._release_profile_lock(tlk2, fd2)

    def test_resolve_slot_proxy_prefers_non_colliding_live_port(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "bots/google-media").mkdir(parents=True)
            (root / "bots/google-media/config.json").write_text(json.dumps({
                "accounts": [{"name": "slot1", "email": "slot1@gmail.com", "proxy_port": 17916}]
            }))
            with dlf._FLOW_LOCK:
                dlf._FLOWS["f1"] = {
                    "flow_id": "f1",
                    "status": "needs_human",
                    "state": "needs_human",
                    "proxy_url": "http://127.0.0.1:17916",
                }
            with mock.patch.object(dlf, "_port_listening", return_value=True), \
                 mock.patch.object(dlf.gsv, "resolve_pinned_proxy", return_value={"proxy_port": 17922}):
                pt, url = dlf.resolve_slot_proxy(root, "google-media", "slot1", "slot1@gmail.com")
                self.assertEqual(pt, 17922)
                self.assertEqual(url, "http://127.0.0.1:17922")

    def test_start_flow_and_cancel_teardown_releases_lock(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "bots/google-media").mkdir(parents=True)
            (root / "bots/google-media/config.json").write_text(json.dumps({
                "accounts": [{"name": "demo_slot", "email": "demo@gmail.com", "proxy_port": 17922}]
            }))
            fake_open = {
                "ok": True,
                "target": "recovery",
                "session": {
                    "session_id": "open-gm-demo-1",
                    "display": ":98",
                    "cdp_port": 0,
                    "pid": 999999,
                    "proxy_url": "http://127.0.0.1:17922",
                    "cloned_readonly": False,
                },
            }
            fake_worker = mock.Mock()
            with mock.patch.object(pools, "open_pool_account_on_desktop", return_value=fake_open), \
                 mock.patch.object(dlf, "resolve_slot_proxy", return_value=(17922, "http://127.0.0.1:17922")), \
                 mock.patch.object(dlf, "hydrate_kaggle_cookies_if_needed", return_value=False), \
                 mock.patch.object(dlf, "_run_flow_worker"), \
                 mock.patch.object(threading, "Thread", return_value=fake_worker):
                res = dlf.start_login_flow(
                    root,
                    {"pool": "google-media", "account": "demo_slot", "platform": "kaggle"},
                    pools_mod=pools,
                )
                self.assertTrue(res["ok"])
                fid = res["flow"]["flow_id"]
                self.assertEqual(res["flow"]["platform"], "kaggle")
                self.assertEqual(res["flow"]["state"], "starting_desktop")
                # Duplicate start attaches instead of duplicating
                res2 = dlf.start_login_flow(
                    root,
                    {"pool": "google-media", "account": "demo_slot", "platform": "kaggle"},
                    pools_mod=pools,
                )
                self.assertTrue(res2["attached"])
                self.assertEqual(res2["flow"]["flow_id"], fid)
                # Cancel tears down cleanly and frees lock
                cres = dlf.action_login_flow(root, fid, {"kind": "cancel"}, pools_mod=pools)
                self.assertTrue(cres["closed"])
                self.assertEqual(cres["flow"]["state"], "cancelled")
                prof = root / "bots/google-media/profiles/demo_slot"
                _k, tlk, fd = dlf._acquire_profile_lock(prof)
                dlf._release_profile_lock(tlk, fd)


class TestLoginFlowHttpRoutes(AioHTTPTestCase):
    async def get_application(self):
        dlf._reset_flows_for_tests()
        self.tmpdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tmpdir.name)
        (self.root / "bots/google-media/state").mkdir(parents=True, exist_ok=True)
        (self.root / "bots/google-media/config.json").write_text(json.dumps({
            "accounts": [{"name": "demo_pro01", "enabled": True, "email": "demo.pro01@gmail.com", "proxy_port": 17901}]
        }))
        (self.root / "bots/google-media/state/accounts-status.json").write_text(json.dumps({"accounts": {}}))
        (self.root / "state").mkdir(parents=True, exist_ok=True)
        dist = self.root / "dist"
        dist.mkdir(parents=True, exist_ok=True)
        (dist / "index.html").write_text("<html><body>MOCK_UI</body></html>")
        srv = ui_server.AiGroupChatUiApp(self.root, static_dir=dist, trust_local=True)
        return srv.build_app()

    async def tearDownAsync(self) -> None:
        dlf._reset_flows_for_tests()
        self.tmpdir.cleanup()
        await super().tearDownAsync()

    async def test_login_flow_http_start_list_get_action_and_errors(self):
        fake_open = {
            "ok": True,
            "target": "recovery",
            "session": {
                "session_id": "open-gm-bwm-http",
                "display": ":98",
                "cdp_port": 0,
                "pid": 999999,
                "proxy_url": "http://127.0.0.1:17901",
                "cloned_readonly": False,
            },
        }
        with mock.patch.object(pools, "open_pool_account_on_desktop", return_value=fake_open), \
             mock.patch.object(dlf, "resolve_slot_proxy", return_value=(17901, "http://127.0.0.1:17901")), \
             mock.patch.object(dlf, "hydrate_kaggle_cookies_if_needed", return_value=False), \
             mock.patch.object(dlf, "_start_janitor_if_needed"), \
             mock.patch.object(dlf, "_run_flow_worker"):
            r1 = await self.client.post(
                "/api/pools/remote-desktop/login-flow/start",
                json={"pool": "google-media", "account": "demo_pro01", "platform": "kaggle"},
            )
            self.assertEqual(r1.status, 200)
            d1 = await r1.json()
            self.assertTrue(d1["ok"])
            fid = d1["flow"]["flow_id"]

            r_list = await self.client.get("/api/pools/remote-desktop/login-flows")
            self.assertEqual(r_list.status, 200)
            d_list = await r_list.json()
            self.assertEqual(len(d_list["flows"]), 1)

            r_get = await self.client.get(f"/api/pools/remote-desktop/login-flows/{fid}")
            self.assertEqual(r_get.status, 200)

            r_pause = await self.client.post(
                f"/api/pools/remote-desktop/login-flows/{fid}/action",
                json={"kind": "pause"},
            )
            self.assertEqual(r_pause.status, 200)
            d_pause = await r_pause.json()
            self.assertEqual(d_pause["flow"]["state"], "needs_human")

            r_cancel = await self.client.post(
                f"/api/pools/remote-desktop/login-flows/{fid}/action",
                json={"kind": "cancel"},
            )
            self.assertEqual(r_cancel.status, 200)
            d_cancel = await r_cancel.json()
            self.assertEqual(d_cancel["flow"]["state"], "cancelled")

            r_404 = await self.client.get("/api/pools/remote-desktop/login-flows/nonexistent-flow")
            self.assertEqual(r_404.status, 404)


            r_400 = await self.client.post(
                "/api/pools/remote-desktop/login-flow/start",
                json={"pool": "google-media"},
            )
            self.assertEqual(r_400.status, 400)

    async def test_clear_finished_and_dismiss_login_flows(self):
        dlf._reset_flows_for_tests()
        with dlf._FLOW_LOCK:
            dlf._FLOWS["flow-active-1"] = {
                "flow_id": "flow-active-1",
                "pool": "google-media",
                "account": "act1",
                "platform": "kaggle",
                "state": "needs_human",
                "started_at": 100,
                "logs": [],
            }
            dlf._FLOWS["flow-verified-1"] = {
                "flow_id": "flow-verified-1",
                "pool": "google-media",
                "account": "ok1",
                "platform": "kaggle",
                "state": "verified",
                "started_at": 90,
                "logs": [],
            }
            dlf._FLOWS["flow-failed-1"] = {
                "flow_id": "flow-failed-1",
                "pool": "google-media",
                "account": "bad1",
                "platform": "kaggle",
                "state": "failed",
                "error": "banned",
                "started_at": 80,
                "logs": [],
            }

        r_bad_dismiss = await self.client.post(
            "/api/pools/remote-desktop/login-flows/flow-active-1/action",
            json={"kind": "dismiss"},
        )
        self.assertEqual(r_bad_dismiss.status, 400)

        r_ok_dismiss = await self.client.post(
            "/api/pools/remote-desktop/login-flows/flow-failed-1/action",
            json={"kind": "dismiss"},
        )
        self.assertEqual(r_ok_dismiss.status, 200)
        d_dismiss = await r_ok_dismiss.json()
        self.assertTrue(d_dismiss["dismissed"])

        r_clr = await self.client.post("/api/pools/remote-desktop/login-flows/clear-finished", json={})
        self.assertEqual(r_clr.status, 200)
        d_clr = await r_clr.json()
        self.assertEqual(d_clr["cleared"], 1)
        self.assertEqual([f["flow_id"] for f in d_clr["flows"]], ["flow-active-1"])

    async def test_open_account_reuses_loading_flow_and_unverified_session(self):
        fake_open = {
            "ok": True,
            "target": "recovery",
            "session": {
                "session_id": "open-gm-bwm-loading",
                "display": ":98",
                "cdp_port": 0,
                "pid": 999999,
                "proxy_url": "http://127.0.0.1:17901",
                "cloned_readonly": False,
            },
        }
        with mock.patch.object(pools, "open_pool_account_on_desktop", return_value=fake_open) as m_open, \
             mock.patch.object(pools, "_focus_pid_x11_window"), \
             mock.patch.object(dlf, "resolve_slot_proxy", return_value=(17901, "http://127.0.0.1:17901")), \
             mock.patch.object(dlf, "hydrate_kaggle_cookies_if_needed", return_value=False), \
             mock.patch.object(dlf, "_start_janitor_if_needed"), \
             mock.patch.object(dlf, "_run_flow_worker"):
            r1 = await self.client.post(
                "/api/pools/google-media/account/demo_pro01/open",
                json={"platform": "kaggle"},
            )
            self.assertEqual(r1.status, 200)
            d1 = await r1.json()
            fid = d1["flow"]["flow_id"]
            self.assertEqual(m_open.call_count, 1)

            # While still in starting_desktop / loading (not verified), clicking open again reuses active flow
            r2 = await self.client.post(
                "/api/pools/google-media/account/demo_pro01/open",
                json={"platform": "colab"},
            )
            self.assertEqual(r2.status, 200)
            d2 = await r2.json()
            self.assertTrue(d2["reused"])
            self.assertTrue(d2["attached"])
            self.assertEqual(d2["flow"]["flow_id"], fid)
            self.assertEqual(m_open.call_count, 1)

            await self.client.post(
                f"/api/pools/remote-desktop/login-flows/{fid}/action",
                json={"kind": "cancel"},
            )

        # Also test reusing an unverified alive open session (verified_open=False, login_hint="loading")
        fake_proc = mock.MagicMock()
        fake_proc.poll.return_value = None
        sid = "open-gm-bwm-raw-loading"
        with pools._OPEN_DESKTOP_LOCK:
            pools._OPEN_DESKTOP_SESSIONS[sid] = {
                "session_id": sid,
                "pool": "google-media",
                "account": "demo_pro01",
                "verified_open": False,
                "display": ":98",
                "pid": 999999,
                "cdp_port": 0,
                "target": "recovery",
                "started_at": 1000,
                "_proc": fake_proc,
            }
        try:
            with mock.patch.object(pools, "_focus_pid_x11_window"), \
                 mock.patch.object(dlf, "start_login_flow") as m_start:
                r3 = await self.client.post("/api/pools/google-media/account/demo_pro01/open", json={})
                self.assertEqual(r3.status, 200)
                d3 = await r3.json()
                self.assertTrue(d3["reused"])
                self.assertEqual(d3["session"]["login_hint"], "loading")
                m_start.assert_not_called()
        finally:
            with pools._OPEN_DESKTOP_LOCK:
                pools._OPEN_DESKTOP_SESSIONS.pop(sid, None)




class TestGmailWarmupTwoTabFlow(unittest.TestCase):
    def setUp(self) -> None:
        dlf._reset_flows_for_tests()

    def test_should_warm_gmail_first_routing(self) -> None:
        self.assertTrue(dlf.should_warm_gmail_first("google-media", "kaggle", "user@gmail.com"))
        self.assertTrue(dlf.should_warm_gmail_first("google-media", "colab", "user@gmail.com"))
        self.assertTrue(dlf.should_warm_gmail_first("google-media", "flow", "user@gmail.com"))
        self.assertFalse(dlf.should_warm_gmail_first("google-media", "kaggle", "user@gmail.com", {"skip_gmail_warmup": True}))
        self.assertFalse(dlf.should_warm_gmail_first("email", "email", "user@gmail.com"))
        self.assertTrue(dlf.should_warm_gmail_first("antigravity", "antigravity", "user@gmail.com"))
        self.assertTrue(dlf.should_warm_gmail_first("workbuddy", "workbuddy", "user@gmail.com"))
        self.assertTrue(dlf.should_warm_gmail_first("chatgpt-web", "chatgpt-web", "user@gmail.com"))
        self.assertTrue(dlf.should_warm_gmail_first("deepseek-web", "deepseek-web", "user@gmail.com"))
        self.assertFalse(dlf.should_warm_gmail_first("chatgpt", "chatgpt", "user@outlook.com"))
        self.assertFalse(dlf.should_warm_gmail_first("google-media", "kaggle", ""))

    def test_totp_gate_auto_fills_when_secret_present(self) -> None:
        rc_has, _ = dlf.classify_human_gate(
            "kaggle",
            "https://accounts.google.com/v3/signin/challenge/totp",
            "2-Step Verification",
            "Enter a verification code",
            has_visible_totp=True,
            has_creds_totp=True,
            pause_on_2fa=True,
        )
        self.assertIsNone(rc_has)

        rc_none, _ = dlf.classify_human_gate(
            "kaggle",
            "https://accounts.google.com/v3/signin/challenge/totp",
            "2-Step Verification",
            "Enter a verification code",
            has_visible_totp=True,
            has_creds_totp=False,
            pause_on_2fa=True,
        )
        self.assertEqual(rc_none, "two_factor")

    def test_start_kaggle_flow_launches_gmail_tab1_and_keeps_kaggle_target(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "bots/google-media").mkdir(parents=True)
            (root / "bots/google-media/config.json").write_text(json.dumps({
                "accounts": [{"name": "demo_slot", "email": "demo@gmail.com", "proxy_port": 17949}]
            }))
            captured: dict[str, object] = {}

            def _fake_open(r, pool, slot, payload):
                captured["pool"] = pool
                captured["slot"] = slot
                captured["payload"] = dict(payload)
                return {
                    "ok": True,
                    "target": "recovery",
                    "session": {
                        "session_id": "open-gm-demo-2tab",
                        "display": ":98",
                        "cdp_port": 0,
                        "pid": 999999,
                        "proxy_url": "http://127.0.0.1:17949",
                        "cloned_readonly": False,
                    },
                }

            fake_worker = mock.Mock()
            with mock.patch.object(pools, "open_pool_account_on_desktop", side_effect=_fake_open), \
                 mock.patch.object(dlf, "resolve_slot_proxy", return_value=(17949, "http://127.0.0.1:17949")), \
                 mock.patch.object(dlf, "hydrate_kaggle_cookies_if_needed", return_value=False), \
                 mock.patch.object(dlf, "_run_flow_worker"), \
                 mock.patch.object(threading, "Thread", return_value=fake_worker):
                res = dlf.start_login_flow(
                    root,
                    {"pool": "google-media", "account": "demo_slot", "platform": "kaggle"},
                    pools_mod=pools,
                )
                self.assertTrue(res["flow"]["gmail_warmup_enabled"])
                self.assertFalse(res["flow"]["gmail_warmup_done"])
                self.assertEqual(res["flow"]["target_url"], "https://www.kaggle.com/settings/account")
                self.assertTrue(str(captured["payload"]["url"]).startswith("https://mail.google.com/mail/u/"))
                self.assertEqual(captured["payload"]["proxy_url"], "http://127.0.0.1:17949")
                dlf.action_login_flow(root, res["flow"]["flow_id"], {"kind": "cancel"}, pools_mod=pools)

    def test_gmail_warmup_opens_tab2_and_pick_active_page_prefers_tab2(self) -> None:
        class _FakePage:
            def __init__(self, url: str, title_val: str = "", body_val: str = "") -> None:
                self.url = url
                self._title = title_val
                self._body = body_val
                self._closed = False
                self.brought = False

            def is_closed(self) -> bool:
                return self._closed

            def title(self) -> str:
                return self._title

            def inner_text(self, _sel: str) -> str:
                return self._body

            def goto(self, url: str, **_kw) -> None:
                self.url = url

            def bring_to_front(self) -> None:
                self.brought = True

        class _FakeCtx:
            def __init__(self, first_pg: _FakePage) -> None:
                self.pages = [first_pg]

            def cookies(self, _urls=None):
                return [{"name": "SID", "domain": ".google.com", "value": "sid_ok"}]

            def storage_state(self, path=None):
                if path:
                    Path(path).write_text(json.dumps({"cookies": self.cookies(), "origins": []}))

            def new_page(self) -> _FakePage:
                pg = _FakePage("about:blank")
                self.pages.append(pg)
                return pg

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            gmail_pg = _FakePage(
                "https://mail.google.com/mail/u/0/#inbox",
                title_val="Inbox - demo@gmail.com - Gmail",
                body_val="Compose Inbox Starred demo@gmail.com",
            )
            ctx = _FakeCtx(gmail_pg)
            flow = {
                "flow_id": "flow-kaggle-demo-123",
                "pool": "google-media",
                "account": "demo",
                "email": "demo@gmail.com",
                "platform": "kaggle",
                "platform_label": "Kaggle 手机验证 / 登录",
                "target_url": "https://www.kaggle.com/settings/account",
                "current_url": "https://mail.google.com/mail/u/0/#inbox",
                "gmail_warmup_enabled": True,
                "gmail_warmup_done": False,
                "display": ":98",
                "pid": 0,
                "profile_dir": str(root / "bots/google-media/profiles/demo"),
                "proxy_url": "http://127.0.0.1:17949",
                "logs": [],
                "_gmail_page": gmail_pg,
                "_target_page": None,
            }
            self.assertIs(dlf._pick_active_page(ctx, preferred_host="kaggle.com", flow=flow), gmail_pg)
            st = dlf._evaluate_gmail_warmup_page(ctx, gmail_pg, "demo@gmail.com", gmail_pg._body, gmail_pg._title)
            self.assertEqual(st["status"], "ready")

            with mock.patch.object(dlf, "_save_browser_state_and_google_sso", return_value={"cookies": [], "sealed_google": True}) as m_save, \
                 mock.patch.object(pools, "_focus_pid_x11_window"):
                tab2 = dlf._open_target_tab_after_gmail_warmup(root, flow, ctx, gmail_pg, pools_mod=pools)
                m_save.assert_called_once()
                self.assertTrue(m_save.call_args.kwargs.get("propagate"))
                self.assertTrue(m_save.call_args.kwargs.get("mark_gmail_logged_in"))
                self.assertTrue(flow["gmail_warmup_done"])
                self.assertEqual(len(ctx.pages), 2)
                self.assertEqual(tab2.url, "https://www.kaggle.com/settings/account")
                self.assertTrue(tab2.brought)
                self.assertIs(dlf._pick_active_page(ctx, preferred_host="kaggle.com", flow=flow), tab2)

    def test_save_master_vault_clears_stale_revoked_reason_when_verified(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            em = "demo@gmail.com"
            sm_p = dlf.gsv.seal_manifest_path(root, em)
            sm_p.parent.mkdir(parents=True, exist_ok=True)
            sm_p.write_text(json.dumps({"email": em, "last_verified_ok": False, "revoked_reason": "live_probe_mail_redir_ServiceLogin"}))
            dlf.gsv.save_master_vault_cookies(
                root,
                em,
                [{"name": "SID", "value": "abc", "domain": ".google.com", "path": "/", "secure": True, "httpOnly": False, "expires": 1900000000}],
                source="pool:gmail",
                verified_ok=True,
                pin_proxy=False,
            )
            sm_after = json.loads(sm_p.read_text())
            self.assertTrue(sm_after["last_verified_ok"])
            self.assertNotIn("revoked_reason", sm_after)


class TestFreePlatformAndKeepOpen(unittest.TestCase):
    def setUp(self) -> None:
        dlf._reset_flows_for_tests()

    def test_adapters_and_warmup_allowlist(self) -> None:
        self.assertEqual(dlf.PLATFORM_ADAPTERS["parallax"]["target_url"], "https://parallax.kr/signin")
        self.assertEqual(dlf.PLATFORM_ADAPTERS["onemin"]["target_url"], "https://app.1min.ai/")
        self.assertIn("google_account", dlf.PLATFORM_ADAPTERS)
        self.assertIn("google_account", dlf.GMAIL_WARMUP_FIRST_PLATFORMS)
        self.assertTrue(dlf.should_warm_gmail_first("antigravity", "google_account", "demo@gmail.com"))
        self.assertTrue(dlf.should_warm_gmail_first("onemin", "onemin", "demo@gmail.com"))
        self.assertIn("log in", dlf.PRE_LOGIN_BUTTON_EXACT)
        self.assertIn("sign in", dlf.PRE_LOGIN_BUTTON_EXACT)

    def test_infer_open_login_hint_never_false_ready_on_login_wall(self) -> None:
        import pools_helper as pools  # type: ignore
        self.assertEqual(
            pools._infer_open_login_hint(
                "onemin",
                "https://app.1min.ai/",
                "Home - 1minAI",
                "Home\nLog In\nSign Up\nLog in with Google",
            ),
            "logged_out",
        )
        self.assertEqual(
            pools._infer_open_login_hint(
                "onemin",
                "https://app.1min.ai/",
                "Home - 1minAI",
                "Home\nLog In\nSign Up",
            ),
            "logged_out",
        )
        self.assertEqual(
            pools._infer_open_login_hint(
                "onemin",
                "https://app.1min.ai/api",
                "API - 1minAI",
                "API Keys\nFree Credits\nLogout",
            ),
            "page_ready",
        )
        self.assertEqual(
            pools._infer_open_login_hint("parallax", "https://parallax.kr/signin", "Parallax"),
            "logged_out",
        )
        self.assertEqual(
            pools._infer_open_login_hint("parallax", "https://parallax.kr/", "Parallax", "My Plan\nLogout"),
            "page_ready",
        )
        self.assertEqual(
            pools._infer_open_login_hint("zemith", "https://www.zemith.com/app", "Zemith", "Welcome\nSign In\nExplore"),
            "logged_out",
        )
        self.assertEqual(
            pools._infer_open_login_hint("apinex", "https://apinex.bond/login", "APInex", "Checking session..."),
            "logged_out",
        )

    def test_free_platform_sso_page_state_evaluator(self) -> None:
        import free_platform_sso as fps  # type: ignore
        s1 = fps.evaluate_free_platform_page_state("onemin", "https://app.1min.ai/", "Home", "Log In\nSign Up", has_local_auth=True)
        self.assertFalse(s1["logged_in"])
        s2 = fps.evaluate_free_platform_page_state("onemin", "https://app.1min.ai/free-credits", "1minAI", "Free Credits\nDaily Bonus", has_local_auth=True)
        self.assertTrue(s2["logged_in"])
        s3 = fps.evaluate_free_platform_page_state("parallax", "https://parallax.kr/signup", "Parallax", "Continue with Google")
        self.assertFalse(s3["logged_in"])
        s4 = fps.evaluate_free_platform_page_state("apinex", "https://apinex.bond/overview", "APInex", "API Keys", has_local_auth=True)
        self.assertTrue(s4["logged_in"])

    def test_teardown_keep_open_preserves_verified_desktop_session(self) -> None:
        import pools_helper as pools  # type: ignore
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            pdir = root / "bots/onemin/profiles/demo"
            pdir.mkdir(parents=True)
            fake_proc = mock.MagicMock()
            fake_proc.poll.return_value = None
            sid = "open-onemin-demo-keep1"
            with pools._OPEN_DESKTOP_LOCK:
                pools._OPEN_DESKTOP_SESSIONS[sid] = {
                    "session_id": sid,
                    "pool": "onemin",
                    "account": "demo",
                    "verified_open": True,
                    "launch_profile_dir": str(pdir),
                    "_proc": fake_proc,
                }
            flow = {
                "flow_id": "flow-onemin-demo-keep1",
                "pool": "onemin",
                "account": "demo",
                "platform": "onemin",
                "session_id": sid,
                "profile_dir": str(pdir),
                "keep_open": True,
                "state": "verified",
                "logs": [],
            }
            try:
                dlf._teardown_flow(root, flow, pools_mod=pools, final_state="verified", reason="verified_keep_open", close_browser=False)
                self.assertEqual(flow["state"], "verified")
                with pools._OPEN_DESKTOP_LOCK:
                    self.assertIn(sid, pools._OPEN_DESKTOP_SESSIONS)
                fake_proc.terminate.assert_not_called()
            finally:
                with pools._OPEN_DESKTOP_LOCK:
                    pools._OPEN_DESKTOP_SESSIONS.pop(sid, None)

    def test_kaggle_username_sanitizer_and_finish_sso_state(self) -> None:
        for bad in ("benchmarks", "cookies", "arenas", "Terms", "@privacy", ""):
            self.assertEqual(dlf.clean_kaggle_username(bad), "")
            self.assertEqual(vb._clean_kaggle_username(bad), "")
        self.assertEqual(dlf.clean_kaggle_username("@demokg01"), "demokg01")
        self.assertEqual(dlf.clean_kaggle_username("demokg02user"), "demokg02user")

        reg = dlf.evaluate_kaggle_page_state(
            "https://www.kaggle.com/account/login?phase=FinishSSORegistration&returnUrl=%2Fsettings%2Faccount",
            "Kaggle",
            "Complete registration | Your profile URL | kaggle.com/ | Senja | Next",
        )
        self.assertEqual(reg["status"], "needs_registration")
        self.assertFalse(reg["banned"])

    def test_kaggle_401_token_not_conflated_with_ban_and_merges_logged_in_accounts(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            tok_dir = root / "state/kaggle_tokens"
            tok_dir.mkdir(parents=True)
            tf = tok_dir / "demokg01.json"
            tf.write_text(json.dumps({
                "slot": "demokg01",
                "email": "demokg01@gmail.com",
                "username": "benchmarks",
                "has_token": True,
                "token": "KGAT_FAKE_EXPIRED",
                "banned": False,
                "api_http_status": 401,
            }))
            # Stale AttributeError invalid record + real non-token logged-in Kaggle slots
            st_dir = root / "bots/google-media/state"
            st_dir.mkdir(parents=True)
            (st_dir / "accounts-status.json").write_text(json.dumps({
                "accounts": {
                    "demokg01": {
                        "state": "invalid",
                        "detail": "login_rc_1: AttributeError: module 'google_sso_vault' has no attribute '_canonical_email'",
                        "kaggle_ok": False,
                        "kaggle_banned": True,
                        "kaggle_username": "cookies",
                    },
                    "demokg02": {
                        "state": "ok",
                        "kaggle_ok": True,
                        "kaggle_banned": False,
                        "kaggle_phone_verified": False,
                        "kaggle_username": "demokg02user",
                    },
                }
            }))

            idx = vb._load_kaggle_tokens_index(root)
            self.assertFalse(idx[1]["demokg01"]["banned"])
            self.assertTrue(idx[1]["demokg01"]["token_expired_401"])
            self.assertEqual(idx[1]["demokg01"]["username"], "")

            res = dlf.persist_kaggle_verification(
                root,
                slot="demokg01",
                email="demokg01@gmail.com",
                phone_verified=False,
                logged_in=True,
                api_ok=False,
                api_status=401,
                username="demokg01",
                banned=False,
            )
            self.assertTrue(res["logged_in"])
            self.assertFalse(res["banned"])
            st_after = json.loads((st_dir / "accounts-status.json").read_text())
            frec = st_after["accounts"]["demokg01"]
            self.assertEqual(frec["state"], "ok")
            self.assertTrue(frec["kaggle_ok"])
            self.assertFalse(frec["kaggle_banned"])
            self.assertEqual(frec["kaggle_username"], "demokg01")
            self.assertNotIn("AttributeError", frec["detail"])

            vbs_after = json.loads((root / "state/video_bases_state.json").read_text())
            self.assertEqual(vbs_after["accounts"]["demokg01@gmail.com"]["kaggle_status"], "logged_in_ready")

            idx2 = vb._load_kaggle_tokens_index(root)
            mp = vb.build_media_account_profile(
                root,
                email="demokg01@gmail.com",
                slot="demokg01",
                st_rec=frec,
                kaggle_tokens_idx=idx2,
            )
            self.assertFalse(mp["locks"]["kaggle_banned"])
            self.assertTrue(mp["locks"]["kaggle_locked"])
            self.assertEqual(mp["locks"]["kaggle_username"], "demokg01")

            claimed, counts = vb._build_claimed_free_instances(root, gms=st_after["accounts"], rows=[])
            ids = {c["id"] for c in claimed}
            self.assertIn("kaggle-demokg01", ids)
            self.assertIn("kaggle-demokg02", ids)
            self.assertGreaterEqual(counts["kaggle_claimed"], 2)

    def test_desktop_session_sync_persists_kaggle_cookie_for_google_media(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            st_dir = root / "bots/google-media/state"
            st_dir.mkdir(parents=True)
            (st_dir / "accounts-status.json").write_text(json.dumps({
                "accounts": {
                    "demoimport02": {
                        "state": "ok",
                        "colab_ok": True,
                        "flow_ok": True,
                        "kaggle_ok": False,
                        "kaggle_banned": True,
                        "kaggle_username": "cookies",
                        "detail": "flow=ok / colab=ok",
                    }
                }
            }))
            ok_sync = pools._sync_verified_desktop_session_state(
                root,
                {
                    "pool": "google-media",
                    "account": "demoimport02",
                    "email": "demoimport02@gmail.com",
                    "canonical_email": "demoimport02@gmail.com",
                    "current_url": "https://www.kaggle.com/settings/account",
                    "login_hint": "page_ready",
                    "cookies": [
                        {"domain": "www.kaggle.com", "name": "__Host-KAGGLEID", "value": "tok"},
                        {"domain": ".google.com", "name": "SID", "value": "gsid"},
                    ],
                },
                force_page_ready=True,
                reason="桌面浏览器验证已保存",
            )
            self.assertTrue(ok_sync)
            st = json.loads((st_dir / "accounts-status.json").read_text())
            rec = st["accounts"]["demoimport02"]
            self.assertTrue(rec["kaggle_ok"])
            self.assertFalse(rec["kaggle_banned"])
            self.assertEqual(rec["kaggle_username"], "")


    def test_kaggle_registration_consent_and_proxy_check(self) -> None:
        self.assertTrue(dlf.is_exact_consent_button("Create account"))
        self.assertTrue(dlf.is_exact_consent_button("Create Kaggle account"))
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "bots/google-media").mkdir(parents=True)
            (root / "bots/google-media/config.json").write_text(json.dumps({
                "accounts": [{"name": "slot1", "email": "slot1@gmail.com", "proxy_port": 17949}]
            }))
            with mock.patch.object(dlf, "_port_listening", return_value=True),                  mock.patch.object(dlf.gsv, "resolve_pinned_proxy", return_value={"proxy_port": 17910}):
                pt, url = dlf.resolve_slot_proxy(root, "google-media", "slot1", "slot1@gmail.com", platform="kaggle")
                self.assertEqual(pt, 17949)
                self.assertEqual(url, "http://127.0.0.1:17949")




class TestLoginStatusFlashingAndLockParity(unittest.TestCase):
    def setUp(self) -> None:
        dlf._reset_flows_for_tests()

    def test_infer_open_login_hint_hydration_and_chinese_walls(self) -> None:
        self.assertEqual(
            pools._infer_open_login_hint(
                "chatgpt-web",
                "https://chatgpt.com/",
                "ChatGPT",
                "",
                require_hydrated_body=True,
            ),
            "loading",
        )
        self.assertEqual(
            pools._infer_open_login_hint(
                "chatgpt-web",
                "https://chatgpt.com/",
                "ChatGPT",
                "登录\n免费注册\n新聊天\n登录即可获取基于已保存聊天的回答",
                require_hydrated_body=True,
            ),
            "logged_out",
        )
        self.assertEqual(
            pools._infer_open_login_hint(
                "chatgpt-web",
                "https://chatgpt.com/",
                "请稍候…",
                "",
                require_hydrated_body=True,
            ),
            "challenge",
        )
        self.assertEqual(
            pools._infer_open_login_hint(
                "gemini-web",
                "https://gemini.google.com/app",
                "Gemini",
                "登录\n关于 Gemini",
                require_hydrated_body=True,
            ),
            "logged_out",
        )

    def test_gmail_warmup_waits_while_loading_and_rejects_bare_gmail_splash(self) -> None:
        class _FakePg:
            url = "https://mail.google.com/mail/u/0/#inbox"
        class _FakeCtx:
            def cookies(self, _u=None):
                return [{"name": "SID", "domain": ".google.com", "value": "sid1"}]
        st_loading = dlf._evaluate_gmail_warmup_page(
            _FakeCtx(),
            _FakePg(),
            "demo@gmail.com",
            "Loading Gmail... 正在加载",
            "Loading Gmail",
        )
        self.assertEqual(st_loading["status"], "loading")
        st_splash = dlf._evaluate_gmail_warmup_page(
            _FakeCtx(),
            _FakePg(),
            "demo@gmail.com",
            "Gmail\nInbox",
            "Gmail",
        )
        self.assertEqual(st_splash["status"], "loading")

    def test_verify_page_already_ok_chatgpt_account_verifies(self) -> None:
        class _FakePg:
            url = "https://chatgpt.com/"
            def title(self):
                return "ChatGPT"
            def evaluate(self, _js):
                return "新聊天\n随时可以开始。\nProject Maintainer"
            def locator(self, _sel):
                loc = mock.MagicMock()
                loc.first = loc
                loc.count.return_value = 0
                loc.is_visible.return_value = False
                return loc
        class _FakeCtx:
            def cookies(self, _u=None):
                return [{"name": "__Secure-next-auth.session-token", "domain": ".chatgpt.com", "value": "tok1"}]
            def storage_state(self, path=None):
                if path:
                    Path(path).write_text(json.dumps({"cookies": self.cookies(), "origins": []}))
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            st_dir = root / "bots/chatgpt-web/state"
            st_dir.mkdir(parents=True)
            prof_dir = root / "bots/chatgpt-web/profiles/acct3"
            prof_dir.mkdir(parents=True)
            (st_dir / "accounts-status.json").write_text(json.dumps({
                "accounts": {"acct3": {"state": "ok", "last_ok": 1700000000}}
            }))
            flow = {
                "flow_id": "flow-chatgpt-acct3-test",
                "pool": "chatgpt-web",
                "account": "acct3",
                "email": "demo@gmail.com",
                "platform": "chatgpt-web",
                "profile_dir": str(prof_dir),
                "proxy_url": "",
                "cdp_port": 0,
                "cloned_readonly": True,
                "logs": [],
            }
            res = dlf._verify_page(root, flow, _FakeCtx(), _FakePg(), pools_mod=pools, explicit_verify=False)
            self.assertTrue(res["verified"])
            self.assertEqual(res["status"], "verified")
            flow_rw = dict(flow, cloned_readonly=False)
            res_rw = dlf._verify_page(root, flow_rw, _FakeCtx(), _FakePg(), pools_mod=pools, explicit_verify=False)
            self.assertTrue(res_rw["verified"])
            self.assertTrue((prof_dir / "storage_state.json").is_file())
            class _LoggedOutBtnPg(_FakePg):
                def locator(self, sel):
                    loc = mock.MagicMock()
                    loc.first = loc
                    is_btn = "login-button" in sel
                    loc.count.return_value = 1 if is_btn else 0
                    loc.is_visible.return_value = is_btn
                    return loc
            res_btn = dlf._verify_page(root, flow_rw, _FakeCtx(), _LoggedOutBtnPg(), pools_mod=pools, explicit_verify=False)
            self.assertFalse(res_btn["verified"])
            self.assertEqual(res_btn["status"], "logged_out")

    def test_profile_lock_acquires_sibling_lock_and_transfers_on_keep_open(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            prof = root / "bots/chatgpt-web/profiles/acct8"
            prof.mkdir(parents=True)
            _k, tlk, fd = dlf._acquire_profile_lock(prof)
            self.assertTrue(pools._is_profile_flock_held(prof))
            fake_proc = mock.MagicMock()
            fake_proc.poll.return_value = None
            sid = "open-cgpt-acct8-keep"
            with pools._OPEN_DESKTOP_LOCK:
                pools._OPEN_DESKTOP_SESSIONS[sid] = {
                    "session_id": sid,
                    "pool": "chatgpt-web",
                    "account": "acct8",
                    "cloned_readonly": False,
                    "launch_profile_dir": str(prof),
                    "source_profile_dir": str(prof),
                    "_proc": fake_proc,
                }
            flow = {
                "flow_id": "flow-cgpt-acct8-keep",
                "pool": "chatgpt-web",
                "account": "acct8",
                "platform": "chatgpt-web",
                "session_id": sid,
                "profile_dir": str(prof),
                "keep_open": True,
                "_profile_tlock": tlk,
                "_profile_lock_fd": fd,
                "logs": [],
            }
            try:
                dlf._teardown_flow(root, flow, pools_mod=pools, final_state="verified", reason="verified_keep_open", close_browser=False)
                # Sibling acct8.lock must STILL be held while Chrome stays open on :98!
                self.assertTrue(pools._is_profile_flock_held(prof))
                pools.action_open_desktop_session(root, sid, {"kind": "close"})
                self.assertFalse(pools._is_profile_flock_held(prof))
            finally:
                with pools._OPEN_DESKTOP_LOCK:
                    s_left = pools._OPEN_DESKTOP_SESSIONS.pop(sid, None)
                if s_left:
                    pools._release_viewer_profile_locks(s_left)


    def test_focus_pid_x11_window_filters_tiny_utility_windows(self) -> None:
        calls: list[list[str]] = []

        def _fake_run(cmd, **_kw):
            calls.append(list(cmd))
            if len(cmd) >= 3 and cmd[1] == "search":
                return mock.Mock(returncode=0, stdout="1001\n1002\n1003\n", stderr="")
            if len(cmd) >= 3 and cmd[1] == "getwindowgeometry":
                wid = cmd[-1]
                if wid == "1001":
                    return mock.Mock(returncode=0, stdout="WIDTH=1\nHEIGHT=1\n", stderr="")
                if wid == "1002":
                    return mock.Mock(returncode=0, stdout="WIDTH=1420\nHEIGHT=880\n", stderr="")
                if wid == "1003":
                    return mock.Mock(returncode=0, stdout="WIDTH=10\nHEIGHT=10\n", stderr="")
            return mock.Mock(returncode=0, stdout="", stderr="")

        with (
            mock.patch.object(pools.shutil, "which", return_value="/usr/bin/xdotool"),
            mock.patch.object(pools, "_x11_socket_ready", return_value=True),
            mock.patch.object(pools.subprocess, "run", side_effect=_fake_run),
        ):
            ok = pools._focus_pid_x11_window(":98", 12345, profile_dir="/tmp/prof-acct8")
            self.assertTrue(ok)
            self.assertIn(["/usr/bin/xdotool", "windowraise", "1002"], calls)
            self.assertNotIn(["/usr/bin/xdotool", "windowraise", "1003"], calls)

    def test_latest_active_flow_guard_prevents_background_focus_hijack(self) -> None:
        with dlf._FLOW_LOCK:
            dlf._FLOWS["f_old"] = {
                "flow_id": "f_old",
                "display": ":98",
                "state": "needs_human",
                "started_at": 100,
                "last_activity_at": 100.0,
            }
            dlf._FLOWS["f_new"] = {
                "flow_id": "f_new",
                "display": ":98",
                "state": "auto_stepping",
                "started_at": 110,
                "last_activity_at": 110.0,
            }
            self.assertFalse(dlf._is_latest_active_flow_on_display(dlf._FLOWS["f_old"]))
            self.assertTrue(dlf._is_latest_active_flow_on_display(dlf._FLOWS["f_new"]))

    def test_chatgpt_verify_rejects_guest_and_email_mismatch_and_missing_cookie(self) -> None:
        class _FakeLoc:
            def count(self): return 0
        class _PgMismatch:
            url = "https://chatgpt.com/"
            def title(self): return "ChatGPT"
            def locator(self, _s): return _FakeLoc()
            def evaluate(self, js):
                if "/backend-api/me" in js:
                    return {"status": 200, "id": "user-1", "email": "demopro04@gmail.com"}
                return "ChatGPT"
        class _PgGuest:
            url = "https://chatgpt.com/"
            def title(self): return "ChatGPT"
            def locator(self, _s): return _FakeLoc()
            def evaluate(self, js):
                if "/backend-api/me" in js:
                    return {"status": 200, "id": "ua-guest-123", "email": ""}
                return "ChatGPT"
        class _CtxSess:
            def cookies(self, _u=None):
                return [{"name": "__Secure-next-auth.session-token", "domain": ".chatgpt.com", "value": "tok"}]
            def storage_state(self, path=None):
                pass
        class _CtxNoSess:
            def cookies(self, _u=None):
                return [{"name": "cf_clearance", "domain": ".chatgpt.com", "value": "cf"}]
            def storage_state(self, path=None):
                pass

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "bots/chatgpt-web/profiles/acct8").mkdir(parents=True)
            flow = {
                "flow_id": "f-mm",
                "pool": "chatgpt-web",
                "account": "acct8",
                "email": "demotrial04@gmail.com",
                "platform": "chatgpt-web",
                "profile_dir": str(root / "bots/chatgpt-web/profiles/acct8"),
                "proxy_url": "",
                "cdp_port": 0,
                "cloned_readonly": True,
                "logs": [],
            }
            r_no_ck = dlf._verify_page(root, flow, _CtxNoSess(), _PgMismatch(), pools_mod=pools, explicit_verify=True)
            self.assertFalse(r_no_ck["verified"])
            r_guest = dlf._verify_page(root, flow, _CtxSess(), _PgGuest(), pools_mod=pools, explicit_verify=False)
            self.assertFalse(r_guest["verified"])
            self.assertEqual(r_guest["status"], "guest_session")
            r_mm = dlf._verify_page(root, flow, _CtxSess(), _PgMismatch(), pools_mod=pools, explicit_verify=True)
            self.assertFalse(r_mm["verified"])
            self.assertEqual(r_mm["reason_code"], "account_mismatch")

    def test_resolve_account_email_hint_prefers_config_over_stale_sidecar(self) -> None:
        shared_dir = str(Path(__file__).resolve().parents[2] / "bots/shared")
        if shared_dir not in sys.path:
            sys.path.insert(0, shared_dir)
        import google_web_sso as gws

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "bots/chatgpt-web/profiles").mkdir(parents=True)
            (root / "bots/chatgpt-web/config.json").write_text(json.dumps({
                "accounts": [{"name": "acct21", "email": "demo.out01@outlook.com", "enabled": True}]
            }))
            (root / "bots/chatgpt-web/profiles/acct21.email").write_text("demopro02@gmail.com\n")
            self.assertEqual(
                gws.resolve_account_email_hint(root, "chatgpt-web", "acct21"),
                "demo.out01@outlook.com",
            )


    def test_cdp_trim_extra_startup_tabs_and_session_reconcile(self) -> None:
        import pools_helper as pools  # type: ignore

        fake_targets = [
            {"id": "t1", "type": "page", "url": "about:blank"},
            {"id": "t2", "type": "page", "url": "https://mail.google.com/mail/u/0/#inbox"},
            {"id": "t3", "type": "page", "url": "https://www.google.com/favicon.ico"},
            {"id": "t4", "type": "page", "url": "about:blank"},
        ]
        closed_urls: list[str] = []

        class _DummyResp:
            def __enter__(self):
                return self
            def __exit__(self, *_a):
                return False

        class _DummyOpener:
            def open(self, req, timeout=0.5):
                closed_urls.append(req.full_url)
                return _DummyResp()

        with (
            mock.patch.object(pools, "_cdp_json_targets", return_value=fake_targets),
            mock.patch("urllib.request.build_opener", return_value=_DummyOpener()),
        ):
            trimmed = pools._cdp_trim_extra_startup_tabs(37133, preferred_url="https://mail.google.com/mail/u/0/#inbox", max_keep=1)
        self.assertEqual(trimmed, 3)
        self.assertEqual(
            closed_urls,
            [
                "http://127.0.0.1:37133/json/close/t1",
                "http://127.0.0.1:37133/json/close/t3",
                "http://127.0.0.1:37133/json/close/t4",
            ],
        )

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "runtime").mkdir(parents=True)
            pools._OPEN_DESKTOP_SESSIONS.clear()
            fake_proc = mock.Mock()
            fake_proc.poll.return_value = None
            sess = {
                "session_id": "open-email-u1-abc123",
                "pool": "email",
                "account": "u1",
                "email": "u1@gmail.com",
                "cdp_port": 39999,
                "pid": 999999,
                "launch_profile_dir": str(root / "prof"),
                "started_at": 100,
                "_proc": fake_proc,
            }
            pools._register_open_desktop_session(root, sess["session_id"], sess)
            self.assertTrue((root / "runtime/open_desktop_sessions.json").is_file())
            pools._OPEN_DESKTOP_SESSIONS.clear()
            with (
                mock.patch.object(pools, "_desktop_session_proc_alive", return_value=True),
                mock.patch.object(pools, "_cdp_json_targets", return_value=[]),
            ):
                listed = pools.list_open_desktop_sessions(root)
            self.assertEqual(len(listed["sessions"]), 1)
            self.assertEqual(listed["sessions"][0]["session_id"], "open-email-u1-abc123")
            pools._OPEN_DESKTOP_SESSIONS.clear()

    def test_kaggle_verify_page_passes_without_phone_verification(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "bots/google-media/state").mkdir(parents=True)

            class _FakeKagglePage:
                url = "https://www.kaggle.com/settings/account"
                def title(self):
                    return "Settings | Kaggle"
                def evaluate(self, script, *args):
                    if "badList" in script:
                        return "demoimport01"
                    return "Settings | Account | Your email address | demoimport01@gmail.com | Your username | demoimport01 | Phone verification | Your account is not verified. | Phone verify | Your account is unverified"

            class _FakeCtx:
                def cookies(self):
                    return [{"domain": "www.kaggle.com", "name": "__Host-KAGGLEID", "value": "tok"}]

            flow = {
                "flow_id": "flow-kaggle-import01",
                "platform": "kaggle",
                "pool": "google-media",
                "account": "demoimport01",
                "email": "demoimport01@gmail.com",
                "proxy_url": "http://127.0.0.1:17914",
                "profile_dir": str(root / "bots/google-media/profiles/demoimport01"),
            }
            with mock.patch.object(dlf, "_save_browser_state_and_google_sso", return_value={"cookies": [], "sealed_google": True}):
                vres = dlf._verify_page(root, flow, _FakeCtx(), _FakeKagglePage(), pools_mod=pools, explicit_verify=True)
            self.assertTrue(vres["verified"])
            self.assertEqual(vres["status"], "verified")
            self.assertIn("demoimport01", vres["detail"])
            st = json.loads((root / "bots/google-media/state/accounts-status.json").read_text())
            self.assertTrue(st["accounts"]["demoimport01"]["kaggle_ok"])
            self.assertFalse(st["accounts"]["demoimport01"]["kaggle_phone_verified"])
            vbs = json.loads((root / "state/video_bases_state.json").read_text())
            self.assertEqual(vbs["accounts"]["demoimport01@gmail.com"]["kaggle_status"], "logged_in_ready")

            rows = [{
                "name": "demoimport01",
                "email": "demoimport01@gmail.com",
                "group": "valid",
                "provider_banned": False,
                "media_locks": {
                    "colab_locked": True,
                    "kaggle_locked": True,
                    "kaggle_phone_verified": False,
                    "kaggle_banned": False,
                    "kaggle_username": "demoimport01",
                },
            }]
            split = pools.build_google_media_split_summary(rows)
            self.assertEqual(split["kaggle"]["ok_total_count"], 1)
            self.assertEqual(split["kaggle"]["logged_in_no_sms_count"], 0)
            self.assertEqual(split["kaggle"]["needs_phone_accounts"], [])
            alerts = pools.build_pool_action_alerts(root, "google-media", rows=rows)
            kaggle_probs = [x for x in (alerts.get("problem_accounts") or []) if x.get("sub_platform") == "kaggle"]
            self.assertEqual(kaggle_probs, [])

    def test_banned_flow_failure_helper_and_teardown_preserves_error(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "bots/google-media/state").mkdir(parents=True)
            fake_proc = mock.MagicMock()
            fake_proc.poll.return_value = None
            sid = "open-gm-ban1"
            with pools._OPEN_DESKTOP_LOCK:
                pools._OPEN_DESKTOP_SESSIONS[sid] = {
                    "session_id": sid,
                    "pool": "google-media",
                    "account": "ban_acct",
                    "launch_profile_dir": str(root / "prof"),
                    "_proc": fake_proc,
                }
            flow = {
                "flow_id": "flow-kaggle-ban1",
                "platform": "kaggle",
                "pool": "google-media",
                "account": "ban_acct",
                "email": "ban_acct@gmail.com",
                "session_id": sid,
                "state": "auto_stepping",
                "logs": [],
            }
            try:
                dlf._prepare_banned_flow_failure(
                    root,
                    flow,
                    platform="kaggle",
                    slot="ban_acct",
                    email="ban_acct@gmail.com",
                    detail="Kaggle blocked",
                    persist_kaggle=True,
                )
                self.assertEqual(flow["failed_reason_code"], "account_banned")
                self.assertEqual(flow["error"], "Kaggle blocked")
                st = json.loads((root / "bots/google-media/state/accounts-status.json").read_text())
                self.assertTrue(st["accounts"]["ban_acct"]["kaggle_banned"])

                dlf._teardown_flow(root, flow, pools_mod=pools, final_state="failed", reason="account_banned", close_browser=True)
                self.assertEqual(flow["state"], "failed")
                self.assertEqual(flow["teardown_reason"], "account_banned")
                self.assertEqual(flow["error"], "Kaggle blocked")
                self.assertEqual(flow["failed_reason_code"], "account_banned")
                with pools._OPEN_DESKTOP_LOCK:
                    self.assertNotIn(sid, pools._OPEN_DESKTOP_SESSIONS)
            finally:
                with pools._OPEN_DESKTOP_LOCK:
                    pools._OPEN_DESKTOP_SESSIONS.pop(sid, None)


    def test_pending_hcaptcha_frame_and_deepseek_usertoken_auth_and_sso_cap(self) -> None:
        class _Fr:
            def __init__(self, url): self.url = url
        class _Pg:
            def __init__(self, frames, has_dom=False):
                self.frames = frames
                self._dom = has_dom
            def evaluate(self, _js): return self._dom

        self.assertTrue(dlf._has_pending_captcha_frame(_Pg([_Fr("https://newassets.hcaptcha.com/captcha/v1/abc")])))
        self.assertTrue(dlf._has_pending_captcha_frame(_Pg([], has_dom=True)))
        self.assertFalse(dlf._has_pending_captcha_frame(_Pg([_Fr("https://chat.deepseek.com/sign_in")], has_dom=False)))

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self.assertTrue(pools._desktop_session_has_auth(root, "deepseek-web", "acct1", cookies=[], local_storage={"userToken": "tok-123"}))
            self.assertFalse(pools._desktop_session_has_auth(root, "deepseek-web", "acct1", cookies=[{"name": "ds_session_id", "value": "x"}], local_storage={}))
            dlf_src = Path(dlf.__file__).read_text(encoding="utf-8")
            self.assertIn('sso_max_attempts = 1 if pool == "deepseek-web" else 2', dlf_src)
            self.assertIn("not _has_pending_captcha_frame(page)", dlf_src)

    def test_safe_checkbox_helper_and_disabled_turnstile_click(self) -> None:
        shared_dir = str(Path(__file__).resolve().parents[2] / "bots/shared")
        if shared_dir not in sys.path:
            sys.path.insert(0, shared_dir)
        import google_web_sso as gws  # type: ignore
        import free_platform_sso as fps  # type: ignore

        # Verify CAPTCHA / anti-bot / destructive checkboxes are strictly excluded
        self.assertTrue(gws.is_safe_checkbox_context("I agree to the Terms of Service and Privacy Policy"))
        self.assertTrue(gws.is_safe_checkbox_context("See, edit, configure, and delete your Google Cloud data"))
        self.assertFalse(gws.is_safe_checkbox_context("Verify you are human", frame_url="https://challenges.cloudflare.com/cdn-cgi/challenge-platform/"))
        self.assertFalse(gws.is_safe_checkbox_context("I'm not a robot", attr_text="g-recaptcha-checkbox"))
        self.assertFalse(gws.is_safe_checkbox_context("", frame_url="https://newassets.hcaptcha.com/captcha/v1/abc"))
        self.assertFalse(gws.is_safe_checkbox_context("请完成人机验证", attr_text="captcha-box"))
        self.assertFalse(gws.is_safe_checkbox_context("Permanently delete my account"))

        class _FakeCheckboxLoc:
            def __init__(self, cid: str, store: list[str], fail_check: bool = False):
                self._cid = cid
                self._store = store
                self._fail_check = fail_check
            @property
            def first(self):
                return self
            def check(self, timeout=1500):
                if self._fail_check:
                    raise RuntimeError("overlay intercepts pointer events")
                self._store.append(f"check:{self._cid}")
            def click(self, timeout=1500):
                self._store.append(f"click:{self._cid}")

        class _FakeFrame:
            def __init__(self, url: str, items: list[dict], store: list[str]):
                self.url = url
                self._items = items
                self._store = store
                self.marked: list[str] = []
            def evaluate(self, script, arg=None):
                if isinstance(arg, int):
                    return list(self._items)
                if isinstance(arg, str):
                    self.marked.append(arg)
                return None
            def locator(self, sel: str):
                cid = ""
                if '"' in sel:
                    cid = sel.split('"')[1]
                return _FakeCheckboxLoc(cid, self._store)

        class _FakePage:
            def __init__(self, frames):
                self.frames = frames

        actions: list[str] = []
        safe_frame = _FakeFrame(
            "https://apinex.bond/login",
            [
                {"cid": "tos-1", "is_input": True, "label": "I agree to Terms of Service", "attrs": "terms-cb", "has_captcha_iframe": False},
                {"cid": "bot-1", "is_input": True, "label": "Verify you are human", "attrs": "cf-turnstile", "has_captcha_iframe": True},
                {"cid": "bot-2", "is_input": False, "label": "I'm not a robot", "attrs": "h-captcha", "has_captcha_iframe": False},
            ],
            actions,
        )
        captcha_frame = _FakeFrame(
            "https://challenges.cloudflare.com/turnstile/v0/api.js",
            [{"cid": "cf-1", "is_input": True, "label": "Confirm", "attrs": "", "has_captcha_iframe": False}],
            actions,
        )
        pg = _FakePage([safe_frame, captcha_frame])
        res = gws.auto_check_safe_checkboxes(pg, max_clicks=6)
        self.assertEqual(res["checked"], 1)
        self.assertGreaterEqual(res["skipped_unsafe"], 3)
        self.assertEqual(actions, ["check:tos-1"])
        self.assertFalse(fps._try_gentle_turnstile_click(pg))

if __name__ == "__main__":
    unittest.main()
