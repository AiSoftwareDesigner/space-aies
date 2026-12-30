import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from aiohttp.test_utils import AioHTTPTestCase, unittest_run_loop

ROOT_DIR = Path(__file__).resolve().parents[2]
UI_DIR = ROOT_DIR / "ui"
for p in (str(UI_DIR), str(ROOT_DIR / "bots" / "shared")):
    if p not in sys.path:
        sys.path.insert(0, p)

import email_directory as email_dir  # noqa: E402
import gmail_account_ops as gmail_ops  # noqa: E402
import pools_helper as pools  # noqa: E402
import server as ui_server  # noqa: E402


class TestGmailAccountOpsAndHardening(AioHTTPTestCase):
    async def get_application(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        for d in ("state", "bots", "workspace", "bin", "ui/frontend/dist"):
            (self.root / d).mkdir(parents=True, exist_ok=True)
        (self.root / "ui/frontend/dist/index.html").write_text("<html></html>", encoding="utf-8")
        srv = ui_server.AiGroupChatUiApp(self.root, static_dir=self.root / "ui/frontend/dist", override_token="test-ui-pass-123456")
        return srv.build_app()

    async def tearDownAsync(self):
        self._tmp.cleanup()
        await super().tearDownAsync()

    def test_atomic_save_0600_and_no_plaintext_bak_for_credentials(self):
        cred_path = self.root / "state/ui_credentials.json"
        email_dir.save_email_credentials(self.root, {
            "email": "alice@gmail.com",
            "password": "OldPass!12345",
            "totp_secret": "JBSWY3DPEHPK3PXP",
            "recovery_email": "oldrec@outlook.com",
        })
        email_dir.save_email_credentials(self.root, {
            "email": "alice@gmail.com",
            "password": "NewPass!67890",
            "password_alt": "OldPass!12345",
            "totp_secret": "KRUGS4ZANFZSAYJA",
            "totp_secret_old": "JBSWY3DPEHPK3PXP",
            "recovery_email": "newrec@outlook.com",
        })
        self.assertTrue(cred_path.is_file())
        self.assertFalse(cred_path.with_name("ui_credentials.json.bak-ui").exists())
        mode = stat.S_IMODE(os.stat(cred_path).st_mode)
        self.assertEqual(mode, 0o600)
        det = email_dir.get_email_detail(self.root, "alice@gmail.com")["email"]
        self.assertEqual(det["recovery_email"], "newrec@outlook.com")
        self.assertTrue(det["has_password_alt"])
        self.assertTrue(det["totp"]["available"])
        self.assertEqual(det["totp"]["code"], pools.compute_totp("KRUGS4ZANFZSAYJA")["code"])

    def test_cdp_identity_fail_closed_on_mismatch(self):
        with mock.patch.object(pools, "_cdp_json_targets", return_value=[
            {"url": "https://mail.google.com/mail/u/0/#inbox", "title": "Inbox (1) - bob@gmail.com - Gmail"}
        ]):
            res = gmail_ops.verify_gmail_cdp_identity(44556, "alice@gmail.com")
        self.assertEqual(res["status"], "account_mismatch")
        self.assertFalse(res["matched"])
        self.assertEqual(res["verified_email"], "bob@gmail.com")

        # Desktop sync must refuse mismatch / unverified states
        synced = pools._sync_verified_desktop_session_state(self.root, {
            "pool": "email",
            "account": "alice",
            "canonical_email": "alice@gmail.com",
            "login_hint": "page_ready",
            "identity_status": "account_mismatch",
            "current_url": "https://mail.google.com/mail/u/0/#inbox",
            "cdp_port": 0,
        })
        self.assertFalse(synced)

        with mock.patch.object(pools, "_cdp_json_targets", return_value=[
            {"url": "https://mail.google.com/mail/u/0/#inbox", "title": "Inbox (2) - alice@gmail.com - Gmail"}
        ]):
            res_ok = gmail_ops.verify_gmail_cdp_identity(44556, "alice@gmail.com")
        self.assertEqual(res_ok["status"], "session_ok")
        self.assertTrue(res_ok["matched"])

    def test_run_gmail_account_ops_read_write_readback_and_sync(self):
        email_dir.save_email_credentials(self.root, {
            "email": "alice@gmail.com",
            "password": "InitPassword!1",
            "totp_secret": "JBSWY3DPEHPK3PXP",
            "recovery_email": "before@outlook.com",
        })
        fake_page = mock.MagicMock()
        fake_ctx = mock.MagicMock()
        fake_ctx.pages = [fake_page]
        fake_ctx.storage_state.return_value = {"cookies": [], "origins": []}
        fake_pw_inst = mock.MagicMock()
        fake_pw_inst.chromium.launch_persistent_context.return_value = fake_ctx
        fake_pw_cm = mock.MagicMock()
        fake_pw_cm.__enter__.return_value = fake_pw_inst
        fake_pw_cm.__exit__.return_value = False

        with (
            mock.patch.object(pools, "_resolve_chrome_binary", return_value="/opt/google/chrome/chrome"),
            mock.patch.object(pools, "_x11_socket_ready", return_value=False),
            mock.patch("gmail_account_ops.gsv.terminate_chrome_owning_profile", return_value=[]),
            mock.patch("gmail_account_ops.gsv.merge_freshest_google_cookies_into_profile", return_value={"ok": True}),
            mock.patch("gmail_account_ops.gsv.record_google_sso_success", return_value={"ok": True}),
            mock.patch("gmail_account_ops.verify_gmail_page_identity", return_value={"status": "session_ok", "matched": True, "verified_email": "alice@gmail.com"}),
            mock.patch("gmail_account_ops._op_change_password", return_value=(True, "", {"new_password": "RotatedPass!999"})),
            mock.patch("gmail_account_ops._op_change_recovery_email", return_value=(True, "", {"new_recovery_email": "after@outlook.com"})),
            mock.patch("gmail_account_ops._op_rotate_2fa", return_value=(True, "", {"new_totp_secret": "KRUGS4ZANFZSAYJA"})),
            mock.patch("patchright.sync_api.sync_playwright", return_value=fake_pw_cm, create=True),
        ):
            res = gmail_ops.run_gmail_account_ops_sync(self.root, {
                "email": "alice@gmail.com",
                "op": "batch_update",
                "new_password": "RotatedPass!999",
                "new_recovery_email": "after@outlook.com",
                "rotate_2fa": True,
            })

        self.assertTrue(res["ok"])
        self.assertTrue(res["remote_verified"])
        self.assertEqual(res["changed_fields"], ["password", "recovery_email", "totp_secret"])
        sec = email_dir.reveal_email_secrets(self.root, "alice@gmail.com")["secrets"]
        self.assertEqual(sec["password"], "RotatedPass!999")
        self.assertEqual(sec["password_alt"], "InitPassword!1")
        self.assertEqual(sec["totp_secret"], "KRUGS4ZANFZSAYJA")
        self.assertEqual(res["detail"]["email"]["recovery_email"], "after@outlook.com")
        self.assertEqual(res["detail"]["email"]["totp"]["code"], pools.compute_totp("KRUGS4ZANFZSAYJA")["code"])

    def test_run_gmail_account_ops_aborts_on_identity_mismatch(self):
        email_dir.save_email_credentials(self.root, {
            "email": "alice@gmail.com",
            "password": "KeepOriginal!1",
            "recovery_email": "keep@outlook.com",
        })
        fake_page = mock.MagicMock()
        fake_ctx = mock.MagicMock()
        fake_ctx.pages = [fake_page]
        fake_pw_inst = mock.MagicMock()
        fake_pw_inst.chromium.launch_persistent_context.return_value = fake_ctx
        fake_pw_cm = mock.MagicMock()
        fake_pw_cm.__enter__.return_value = fake_pw_inst
        fake_pw_cm.__exit__.return_value = False

        with (
            mock.patch.object(pools, "_resolve_chrome_binary", return_value="/opt/google/chrome/chrome"),
            mock.patch.object(pools, "_x11_socket_ready", return_value=False),
            mock.patch("gmail_account_ops.gsv.terminate_chrome_owning_profile", return_value=[]),
            mock.patch("gmail_account_ops.gsv.merge_freshest_google_cookies_into_profile", return_value={"ok": True}),
            mock.patch("gmail_account_ops.verify_gmail_page_identity", return_value={
                "status": "account_mismatch", "matched": False, "verified_email": "intruder@gmail.com", "error": "mismatch"
            }),
            mock.patch("patchright.sync_api.sync_playwright", return_value=fake_pw_cm, create=True),
        ):
            res = gmail_ops.run_gmail_account_ops_sync(self.root, {
                "email": "alice@gmail.com",
                "op": "change_password",
                "new_password": "ShouldNeverSave!999",
            })

        self.assertFalse(res["ok"])
        sec = email_dir.reveal_email_secrets(self.root, "alice@gmail.com")["secrets"]
        self.assertEqual(sec["password"], "KeepOriginal!1")

    @unittest_run_loop
    async def test_api_gmail_account_ops_routes(self):
        hdr = {"Authorization": "Bearer test-ui-pass-123456"}
        with mock.patch.object(gmail_ops, "run_gmail_account_ops_sync", return_value={
            "ok": True, "changed_fields": ["password"], "remote_verified": True, "detail": None, "identity": {"status": "session_ok"}
        }):
            r1 = await self.client.post("/api/emails/gmail/account-ops", headers=hdr, json={
                "email": "alice@gmail.com", "op": "change_password", "new_password": "StrongPass!123"
            })
            self.assertEqual(r1.status, 200)
            j1 = await r1.json()
            self.assertTrue(j1["ok"])
            jid = j1["job_id"]
            # Wait briefly for daemon worker thread
            import asyncio
            for _ in range(20):
                r2 = await self.client.get(f"/api/emails/gmail/account-ops/{jid}", headers=hdr)
                j2 = await r2.json()
                if j2["status"] != "running":
                    break
                await asyncio.sleep(0.05)
            self.assertEqual(j2["status"], "succeeded")
            self.assertTrue(j2["remote_verified"])


    def test_proxy_preflight_and_failover_rotation_on_goto_timeout(self):
        email_dir.save_email_credentials(self.root, {
            "email": "alice@gmail.com",
            "password": "InitPassword!1",
            "recovery_email": "before@outlook.com",
        })
        seen_proxies = []
        fake_page_fail = mock.MagicMock()
        fake_page_fail.goto.side_effect = RuntimeError('Page.goto: Timeout 35000ms exceeded. Call log: - navigating to "https://myaccount.google.com/personal-info?hl=en"')
        fake_ctx_fail = mock.MagicMock()
        fake_ctx_fail.pages = [fake_page_fail]

        fake_page_ok = mock.MagicMock()
        fake_ctx_ok = mock.MagicMock()
        fake_ctx_ok.pages = [fake_page_ok]
        fake_ctx_ok.storage_state.return_value = {"cookies": [], "origins": []}

        def _launch_side(**kw):
            seen_proxies.append((kw.get("proxy") or {}).get("server"))
            return fake_ctx_fail if len(seen_proxies) == 1 else fake_ctx_ok

        fake_pw_inst = mock.MagicMock()
        fake_pw_inst.chromium.launch_persistent_context.side_effect = _launch_side
        fake_pw_cm = mock.MagicMock()
        fake_pw_cm.__enter__.return_value = fake_pw_inst
        fake_pw_cm.__exit__.return_value = False

        ensure_calls = []

        def _fake_ensure(_root, _em, **kw):
            ensure_calls.append(dict(kw))
            return {"proxy_port": 17915, "proxy_url": "http://127.0.0.1:17915", "proxy_node": "US-Working"}

        with (
            mock.patch.object(email_dir, "_pick_proxy_url", return_value="http://127.0.0.1:17959"),
            mock.patch.object(email_dir, "_port_listening", return_value=True),
            mock.patch.object(email_dir, "_acquire_virtual_display", return_value=(None, None)),
            mock.patch.object(gmail_ops.tempfile, "gettempdir", return_value="/not_this_tmp_prefix"),
            mock.patch.object(gmail_ops, "_preflight_myaccount_proxy", return_value=True),
            mock.patch.object(gmail_ops.gsv, "ensure_live_proxy_for_email", side_effect=_fake_ensure),
            mock.patch.object(pools, "_resolve_chrome_binary", return_value="/opt/google/chrome/chrome"),
            mock.patch.object(pools, "_x11_socket_ready", return_value=False),
            mock.patch("gmail_account_ops.gsv.terminate_chrome_owning_profile", return_value=[]),
            mock.patch("gmail_account_ops.gsv.merge_freshest_google_cookies_into_profile", return_value={"ok": True}),
            mock.patch("gmail_account_ops.gsv.record_google_sso_success", return_value={"ok": True}),
            mock.patch("gmail_account_ops.verify_gmail_page_identity", return_value={"status": "session_ok", "matched": True, "verified_email": "alice@gmail.com"}),
            mock.patch("patchright.sync_api.sync_playwright", return_value=fake_pw_cm, create=True),
        ):
            res = gmail_ops.run_gmail_account_ops_sync(self.root, {
                "email": "alice@gmail.com",
                "op": "verify_session",
            })

        self.assertTrue(res["ok"])
        self.assertEqual(seen_proxies, ["http://127.0.0.1:17959", "http://127.0.0.1:17915"])
        self.assertEqual(len(ensure_calls), 1)
        self.assertIn(17959, ensure_calls[0]["exclude_ports"])
        self.assertTrue(ensure_calls[0]["force_probe"])

    def test_preflight_myaccount_proxy_sends_padded_header_and_catches_timeouts(self):
        seen_headers = []

        def _fake_opener(_ph):
            op = mock.MagicMock()

            def _open(req, timeout=4.5):
                seen_headers.append(dict(req.header_items()))
                resp = mock.MagicMock()
                resp.status = 200
                resp.__enter__ = lambda s: s
                resp.__exit__ = lambda s, *a: None
                return resp

            op.open.side_effect = _open
            return op

        with mock.patch("gmail_account_ops.urllib.request.build_opener", side_effect=_fake_opener):
            ok = gmail_ops._preflight_myaccount_proxy("http://127.0.0.1:17915", timeout=2.0)
        self.assertTrue(ok)
        self.assertTrue(len(seen_headers[0].get("X-proxy-probe-pad", "")) >= 2000)

        with mock.patch("gmail_account_ops.urllib.request.build_opener", side_effect=TimeoutError("timed out")):
            bad = gmail_ops._preflight_myaccount_proxy("http://127.0.0.1:17959", timeout=1.0)
        self.assertFalse(bad)

    def test_complete_google_reauth_catches_runtime_error_and_passes_return_url(self):
        pg = mock.MagicMock()
        pg.url = "https://accounts.google.com/v3/signin/challenge/pwd"
        with (
            mock.patch.object(email_dir, "_is_gmail_challenge_screen", return_value=(False, "")),
            mock.patch.object(email_dir, "_gmail_perform_page_login", side_effect=RuntimeError("Google 密码校验失败（密码错误）")) as m_login,
        ):
            ok, err = gmail_ops._complete_google_reauth_if_needed(
                pg,
                email_addr="alice@gmail.com",
                password="bad",
                return_url="https://myaccount.google.com/signinoptions/password?hl=en",
            )
        self.assertFalse(ok)
        self.assertIn("密码错误", err)
        self.assertEqual(m_login.call_args.kwargs.get("target_url"), "https://myaccount.google.com/signinoptions/password?hl=en")


    def test_wrong_code_sets_needs_manual_and_manual_url(self):
        email_dir.save_email_credentials(self.root, {
            "email": "alice@gmail.com",
            "password": "InitPassword!1",
            "recovery_email": "before@outlook.com",
        })
        fake_page = mock.MagicMock()
        fake_ctx = mock.MagicMock()
        fake_ctx.pages = [fake_page]
        fake_pw_inst = mock.MagicMock()
        fake_pw_inst.chromium.launch_persistent_context.return_value = fake_ctx
        fake_pw_cm = mock.MagicMock()
        fake_pw_cm.__enter__.return_value = fake_pw_inst
        fake_pw_cm.__exit__.return_value = False

        with (
            mock.patch.object(pools, "_resolve_chrome_binary", return_value="/opt/google/chrome/chrome"),
            mock.patch.object(pools, "_x11_socket_ready", return_value=False),
            mock.patch("gmail_account_ops.gsv.terminate_chrome_owning_profile", return_value=[]),
            mock.patch("gmail_account_ops.gsv.merge_freshest_google_cookies_into_profile", return_value={"ok": True}),
            mock.patch("gmail_account_ops.verify_gmail_page_identity", return_value={"status": "session_ok", "matched": True, "verified_email": "alice@gmail.com"}),
            mock.patch("gmail_account_ops._op_change_password", return_value=(False, "Google 2FA 验证码被拒（Wrong code：库内 TOTP 密钥与账号不匹配）", {})),
            mock.patch("patchright.sync_api.sync_playwright", return_value=fake_pw_cm, create=True),
        ):
            res = gmail_ops.run_gmail_account_ops_sync(self.root, {
                "email": "alice@gmail.com",
                "op": "batch_update",
                "new_password": "NewPassword!999",
            })

        self.assertFalse(res["ok"])
        self.assertTrue(res["needs_manual"])
        self.assertEqual(res["manual_url"], "https://myaccount.google.com/signinoptions/password?hl=en")
        self.assertIn("Wrong code", res["error"])

    def test_partial_batch_commit_and_supplied_totp_secret_persistence(self):
        email_dir.save_email_credentials(self.root, {
            "email": "alice@gmail.com",
            "password": "InitPassword!1",
            "totp_secret": "JBSWY3DPEHPK3PXP",
            "recovery_email": "before@outlook.com",
        })
        fake_page = mock.MagicMock()
        fake_ctx = mock.MagicMock()
        fake_ctx.pages = [fake_page]
        fake_ctx.storage_state.return_value = {"cookies": [], "origins": []}
        fake_pw_inst = mock.MagicMock()
        fake_pw_inst.chromium.launch_persistent_context.return_value = fake_ctx
        fake_pw_cm = mock.MagicMock()
        fake_pw_cm.__enter__.return_value = fake_pw_inst
        fake_pw_cm.__exit__.return_value = False

        with (
            mock.patch.object(pools, "_resolve_chrome_binary", return_value="/opt/google/chrome/chrome"),
            mock.patch.object(pools, "_x11_socket_ready", return_value=False),
            mock.patch("gmail_account_ops.gsv.terminate_chrome_owning_profile", return_value=[]),
            mock.patch("gmail_account_ops.gsv.merge_freshest_google_cookies_into_profile", return_value={"ok": True}),
            mock.patch("gmail_account_ops.gsv.record_google_sso_success", return_value={"ok": True}),
            mock.patch("gmail_account_ops.verify_gmail_page_identity", return_value={"status": "session_ok", "matched": True, "verified_email": "alice@gmail.com"}),
            mock.patch("gmail_account_ops._op_change_password", return_value=(True, "", {"new_password": "PartialSaved!123"})),
            mock.patch("gmail_account_ops._op_change_recovery_email", return_value=(False, "awaiting_verification:need otp", {"pending_recovery_email": "next@gmail.com"})),
            mock.patch("patchright.sync_api.sync_playwright", return_value=fake_pw_cm, create=True),
        ):
            res = gmail_ops.run_gmail_account_ops_sync(self.root, {
                "email": "alice@gmail.com",
                "op": "batch_update",
                "new_password": "PartialSaved!123",
                "new_recovery_email": "next@gmail.com",
            })

        self.assertFalse(res["ok"])
        self.assertTrue(res["awaiting_verification"])
        self.assertEqual(res["changed_fields"], ["password"])
        sec = email_dir.reveal_email_secrets(self.root, "alice@gmail.com")["secrets"]
        self.assertEqual(sec["password"], "PartialSaved!123")
        self.assertEqual(sec["password_alt"], "InitPassword!1")

        # Also verify current_totp_secret gets persisted when op succeeds
        with (
            mock.patch.object(pools, "_resolve_chrome_binary", return_value="/opt/google/chrome/chrome"),
            mock.patch.object(pools, "_x11_socket_ready", return_value=False),
            mock.patch("gmail_account_ops.gsv.terminate_chrome_owning_profile", return_value=[]),
            mock.patch("gmail_account_ops.gsv.merge_freshest_google_cookies_into_profile", return_value={"ok": True}),
            mock.patch("gmail_account_ops.gsv.record_google_sso_success", return_value={"ok": True}),
            mock.patch("gmail_account_ops.verify_gmail_page_identity", return_value={"status": "session_ok", "matched": True, "verified_email": "alice@gmail.com"}),
            mock.patch("gmail_account_ops._complete_google_reauth_if_needed", return_value=(True, "")),
            mock.patch("gmail_account_ops._goto_myaccount"),
            mock.patch("gmail_account_ops._click_first_visible", return_value=True),
            mock.patch("patchright.sync_api.sync_playwright", return_value=fake_pw_cm, create=True),
        ):
            fake_page.inner_text.return_value = "Your password was changed"
            fake_page.locator.return_value.count.return_value = 2
            res2 = gmail_ops.run_gmail_account_ops_sync(self.root, {
                "email": "alice@gmail.com",
                "op": "change_password",
                "new_password": "FinalPassword!456",
                "current_totp_secret": "KRUGS4ZANFZSAYJA",
            })
        self.assertTrue(res2["ok"])
        sec2 = email_dir.reveal_email_secrets(self.root, "alice@gmail.com")["secrets"]
        self.assertEqual(sec2["totp_secret"], "KRUGS4ZANFZSAYJA")

    def test_mid_op_proxy_rotation_retries_when_signinoptions_drops(self):
        email_dir.save_email_credentials(self.root, {
            "email": "alice@gmail.com",
            "password": "InitPassword!1",
        })
        seen_proxies = []
        fake_page_ok = mock.MagicMock()
        fake_ctx_fail = mock.MagicMock()
        fake_ctx_fail.pages = [mock.MagicMock()]
        fake_ctx_ok = mock.MagicMock()
        fake_ctx_ok.pages = [fake_page_ok]
        fake_ctx_ok.storage_state.return_value = {"cookies": [], "origins": []}

        def _launch(**kw):
            seen_proxies.append((kw.get("proxy") or {}).get("server"))
            return fake_ctx_fail if len(seen_proxies) == 1 else fake_ctx_ok

        fake_pw_inst = mock.MagicMock()
        fake_pw_inst.chromium.launch_persistent_context.side_effect = _launch
        fake_pw_cm = mock.MagicMock()
        fake_pw_cm.__enter__.return_value = fake_pw_inst
        fake_pw_cm.__exit__.return_value = False

        op_calls = [0]
        def _fake_pw_op(*args, **kwargs):
            op_calls[0] += 1
            if op_calls[0] == 1:
                raise RuntimeError("Page.goto: net::ERR_CONNECTION_CLOSED at https://myaccount.google.com/signinoptions/password?hl=en")
            return (True, "", {"new_password": "HealedPassword!1"})

        with (
            mock.patch.object(email_dir, "_pick_proxy_url", return_value="http://127.0.0.1:17955"),
            mock.patch.object(email_dir, "_port_listening", return_value=True),
            mock.patch.object(email_dir, "_acquire_virtual_display", return_value=(None, None)),
            mock.patch.object(gmail_ops.tempfile, "gettempdir", return_value="/not_this_tmp_prefix"),
            mock.patch.object(gmail_ops, "_preflight_myaccount_proxy", return_value=True),
            mock.patch.object(gmail_ops.gsv, "ensure_live_proxy_for_email", return_value={"proxy_port": 17940, "proxy_node": "SG-HY2"}),
            mock.patch.object(pools, "_resolve_chrome_binary", return_value="/opt/google/chrome/chrome"),
            mock.patch.object(pools, "_x11_socket_ready", return_value=False),
            mock.patch("gmail_account_ops.gsv.terminate_chrome_owning_profile", return_value=[]),
            mock.patch("gmail_account_ops.gsv.merge_freshest_google_cookies_into_profile", return_value={"ok": True}),
            mock.patch("gmail_account_ops.gsv.record_google_sso_success", return_value={"ok": True}),
            mock.patch("gmail_account_ops.verify_gmail_page_identity", return_value={"status": "session_ok", "matched": True, "verified_email": "alice@gmail.com"}),
            mock.patch("gmail_account_ops._op_change_password", side_effect=_fake_pw_op),
            mock.patch("patchright.sync_api.sync_playwright", return_value=fake_pw_cm, create=True),
        ):
            res = gmail_ops.run_gmail_account_ops_sync(self.root, {
                "email": "alice@gmail.com",
                "op": "change_password",
                "new_password": "HealedPassword!1",
            })

        self.assertTrue(res["ok"])
        self.assertEqual(seen_proxies, ["http://127.0.0.1:17955", "http://127.0.0.1:17940"])


    def test_safe_base32_extractor_ignores_english_ui_prose(self):
        prose_items = [
            {"tag": "div", "text": "Enter setup key or scan barcode in your Google Authenticator app", "leaf": True},
            {"tag": "div", "text": "Make sure time based is selected and tap Add", "leaf": True},
            {"tag": "span", "text": "Your email address demopro01@gmail.com", "leaf": True},
        ]
        self.assertEqual(gmail_ops._extract_authenticator_base32_from_items(prose_items), "")

        spaced_items = prose_items + [
            {"tag": "div", "text": "1. Enter your email and this key (spaces don't matter): jbsw y3dp ehpk 3pxp krug s4za nfzs ayja", "leaf": True},
        ]
        self.assertEqual(
            gmail_ops._extract_authenticator_base32_from_items(spaced_items),
            "JBSWY3DPEHPK3PXPKRUGS4ZANFZSAYJA",
        )

        strong_alpha_items = prose_items + [
            {"tag": "strong", "text": "abcdefghijklmnop qrstuvwxyzabcdef", "leaf": True},
        ]
        self.assertEqual(
            gmail_ops._extract_authenticator_base32_from_items(strong_alpha_items),
            "ABCDEFGHIJKLMNOPQRSTUVWXYZABCDEF",
        )

    def test_batch_update_rotates_2fa_before_password_and_recovery(self):
        email_dir.save_email_credentials(self.root, {
            "email": "alice@gmail.com",
            "password": "InitPassword!1",
            "totp_secret": "JBSWY3DPEHPK3PXP",
            "recovery_email": "before@outlook.com",
        })
        call_order = []
        seen_totp_in_pw = []
        fake_page = mock.MagicMock()
        fake_ctx = mock.MagicMock()
        fake_ctx.pages = [fake_page]
        fake_ctx.storage_state.return_value = {"cookies": [], "origins": []}
        fake_pw_inst = mock.MagicMock()
        fake_pw_inst.chromium.launch_persistent_context.return_value = fake_ctx
        fake_pw_cm = mock.MagicMock()
        fake_pw_cm.__enter__.return_value = fake_pw_inst
        fake_pw_cm.__exit__.return_value = False

        def _fake_rot(*args, **kwargs):
            call_order.append("rotate_2fa")
            return True, "", {"new_totp_secret": "KRUGS4ZANFZSAYJA"}

        def _fake_pw(*args, **kwargs):
            call_order.append("change_password")
            seen_totp_in_pw.append(kwargs["creds"].get("totp_secret"))
            return True, "", {"new_password": "NewPassword!888"}

        def _fake_rec(*args, **kwargs):
            call_order.append("change_recovery_email")
            return True, "", {"new_recovery_email": "after@gmail.com"}

        with (
            mock.patch.object(pools, "_resolve_chrome_binary", return_value="/opt/google/chrome/chrome"),
            mock.patch.object(pools, "_x11_socket_ready", return_value=False),
            mock.patch("gmail_account_ops.gsv.terminate_chrome_owning_profile", return_value=[]),
            mock.patch("gmail_account_ops.gsv.merge_freshest_google_cookies_into_profile", return_value={"ok": True}),
            mock.patch("gmail_account_ops.gsv.record_google_sso_success", return_value={"ok": True}),
            mock.patch("gmail_account_ops.verify_gmail_page_identity", return_value={"status": "session_ok", "matched": True, "verified_email": "alice@gmail.com"}),
            mock.patch("gmail_account_ops._op_rotate_2fa", side_effect=_fake_rot),
            mock.patch("gmail_account_ops._op_change_password", side_effect=_fake_pw),
            mock.patch("gmail_account_ops._op_change_recovery_email", side_effect=_fake_rec),
            mock.patch("patchright.sync_api.sync_playwright", return_value=fake_pw_cm, create=True),
        ):
            res = gmail_ops.run_gmail_account_ops_sync(self.root, {
                "email": "alice@gmail.com",
                "op": "batch_update",
                "new_password": "NewPassword!888",
                "new_recovery_email": "after@gmail.com",
                "rotate_2fa": True,
            })

        self.assertTrue(res["ok"])
        self.assertEqual(call_order, ["rotate_2fa", "change_password", "change_recovery_email"])
        self.assertEqual(seen_totp_in_pw, ["KRUGS4ZANFZSAYJA"])
        self.assertEqual(res["changed_fields"], ["password", "recovery_email", "totp_secret"])

    @unittest_run_loop
    async def test_interactive_waiting_input_and_live_code_submission_api(self):
        import asyncio as _aio
        import queue as _q
        import threading as _th

        email_dir.save_email_credentials(self.root, {
            "email": "alice@gmail.com",
            "password": "InitPassword!1",
            "totp_secret": "JBSWY3DPEHPK3PXP",
        })

        fake_page = mock.MagicMock()
        url_holder = {"url": "https://accounts.google.com/v3/signin/challenge/totp"}
        type(fake_page).url = mock.PropertyMock(side_effect=lambda: url_holder["url"])

        fake_totp_box = mock.MagicMock()
        fake_totp_box.count.return_value = 1
        fake_totp_box.is_visible.return_value = True

        def _on_type(val, **kw):
            if val == "654321":
                url_holder["url"] = "https://myaccount.google.com/signinoptions/password?hl=en"

        fake_totp_box.type.side_effect = _on_type

        fake_pw_box = mock.MagicMock()
        fake_pw_box.count.return_value = 0

        def _loc(sel):
            m = mock.MagicMock()
            if "totpPin" in sel or 'type="tel"' in sel:
                m.count.return_value = 1
                m.first = fake_totp_box
                return m
            m.count.return_value = 0
            m.first = fake_pw_box
            return m

        fake_page.locator.side_effect = _loc

        job_obj = {
            "job_id": "gops_testwait01",
            "email": "alice@gmail.com",
            "op": "change_password",
            "status": "running",
            "logs": [],
            "_input_q": _q.Queue(),
            "_cancel_ev": _th.Event(),
        }
        with gmail_ops._ACCOUNT_OPS_LOCK:
            gmail_ops._ACCOUNT_OP_JOBS["gops_testwait01"] = job_obj

        interactive_ctx = {
            "enabled": True,
            "job": job_obj,
            "root": self.root,
            "display": ":98",
            "input_q": job_obj["_input_q"],
            "cancel_ev": job_obj["_cancel_ev"],
            "manual_wait_sec": 30.0,
            "totp_mismatch": False,
        }
        creds_ref = {"password": "InitPassword!1", "totp_secret": "JBSWY3DPEHPK3PXP"}

        def _run_reauth():
            with (
                mock.patch.object(email_dir, "_is_gmail_challenge_screen", return_value=(False, "")),
                mock.patch.object(email_dir, "_gmail_perform_page_login", side_effect=RuntimeError("Google 2FA 验证码被拒（Wrong code）")),
            ):
                return gmail_ops._complete_google_reauth_if_needed(
                    fake_page,
                    email_addr="alice@gmail.com",
                    password="InitPassword!1",
                    totp_secret="JBSWY3DPEHPK3PXP",
                    return_url="https://myaccount.google.com/signinoptions/password?hl=en",
                    creds_ref=creds_ref,
                    interactive_ctx=interactive_ctx,
                    log_fn=lambda s: None,
                )

        fut = _aio.get_running_loop().run_in_executor(None, _run_reauth)
        for _ in range(30):
            await _aio.sleep(0.05)
            st = gmail_ops.get_gmail_account_op_status("gops_testwait01")
            if st["status"] == "waiting_input":
                break

        st = gmail_ops.get_gmail_account_op_status("gops_testwait01")
        self.assertEqual(st["status"], "waiting_input")
        self.assertTrue(st["totp_mismatch"])

        # Submit live 6-digit code over the HTTP route
        resp = await self.client.post(
            "/api/emails/gmail/account-ops/gops_testwait01/input",
            headers={"Authorization": "Bearer test-ui-pass-123456"},
            json={"input": "654 321"},
        )
        self.assertEqual(resp.status, 200)
        body = await resp.json()
        self.assertTrue(body["ok"])

        ok_reauth, err_reauth = await fut
        self.assertTrue(ok_reauth)
        self.assertEqual(err_reauth, "")
        self.assertEqual(creds_ref.get("_last_used_totp_code"), "654321")


if __name__ == "__main__":
    unittest.main()
