#!/usr/bin/env python3
"""Unit and HTTP integration tests for Email Directory, 2FA TOTP, and Verification Code Reader."""
from __future__ import annotations

import base64
import email.message
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from aiohttp.test_utils import AioHTTPTestCase

UI_DIR = Path(__file__).resolve().parents[1]
if str(UI_DIR) not in sys.path:
    sys.path.insert(0, str(UI_DIR))

import email_directory as email_dir  # noqa: E402
import pools_helper as pools  # noqa: E402
import server as ui_server  # noqa: E402


TEST_TOTP_SECRET = "JBSWY3DPEHPK3PXP"
TEST_PW_MAIN = "MainPass_Zx91!"
TEST_PW_MAIL = "MailboxOnly_Qp77!"
TEST_PW_APP = "abcd-efgh-ijkl-mnop"


class _FakeUrllibResp:
    def __init__(self, payload: dict):
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class _FakeUrllibOpener:
    def __init__(self, handler):
        self._handler = handler

    def open(self, req, timeout=20):
        return self._handler(req, timeout)


class TestEmailDirectoryBackend(AioHTTPTestCase):
    async def get_application(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tmpdir.name)
        self._orig_disable = os.environ.get("UI_DISABLE_HOME_VAULT_CREDS")
        os.environ["UI_DISABLE_HOME_VAULT_CREDS"] = "1"
        email_dir.reset_email_code_jobs()

        for d in (
            "bots/antigravity/state",
            "bots/workbuddy/state",
            "bots/chatgpt/state",
            "bots/claude/state",
            "bots/cursor/config",
            "bots/cursor/state",
            "bots/chatgpt-web/state",
            "bots/gemini-web/state",
            "bots/deepseek-web/state",
            "bots/agy/skills/google-account-matrix/data",
            "workspace/state",
            "state",
            "rules",
            "logs",
        ):
            (self.root / d).mkdir(parents=True, exist_ok=True)

        (self.root / "rules/CAPTAIN").write_text("antigravity\n")
        (self.root / "bots.json").write_text("[]")

        # Dot-alias Gmail across Antigravity & WorkBuddy
        (self.root / "bots/antigravity/config.json").write_text(json.dumps({
            "strategy": "sticky",
            "accounts": [
                {"name": "acct1", "email": "alice.smith@gmail.com", "enabled": True, "mode": "token"}
            ],
        }))
        (self.root / "bots/workbuddy/config.json").write_text(json.dumps({
            "strategy": "sticky",
            "accounts": [
                {"name": "cb-alicesmith", "email": "alicesmith@gmail.com", "enabled": True, "proxy_port": 17903}
            ],
        }))
        # iCloud + Outlook inside ChatGPT pool
        (self.root / "bots/chatgpt/config.json").write_text(json.dumps({
            "strategy": "round_robin",
            "accounts": [
                {"name": "acct_ic", "email": "demo.mail01@icloud.com", "enabled": True},
                {"name": "acct_ol", "email": "alpha.user@outlook.com", "enabled": True},
            ],
        }))

        # Credential sources
        (self.root / "bots/agy/skills/google-account-matrix/data/google_accounts_database.json").write_text(json.dumps([
            {
                "acct": "acct1",
                "email": "alicesmith@gmail.com",
                "raw_email": "alice.smith@gmail.com",
                "password": TEST_PW_MAIN,
                "2fa_key": TEST_TOTP_SECRET,
                "recovery_email": "backup_alice@outlook.com",
            }
        ]))
        (self.root / "workspace/redeemed_accounts_raw.json").write_text(json.dumps([
            {
                "license_key": "lic-1",
                "accounts": [
                    {
                        "email": "demo.mail01@icloud.com",
                        "password": TEST_PW_MAIN,
                        "2fa": TEST_TOTP_SECRET,
                        "account_id": "uid-ic99",
                    }
                ],
            }
        ]))
        (self.root / "workspace/state/outlook_accounts_for_chatgpt.json").write_text(json.dumps([
            {
                "email": "alpha.user@outlook.com",
                "account_password": TEST_PW_MAIN,
                "email_password": TEST_PW_MAIL,
                "note": "Outlook batch",
            }
        ]))

        self.app_obj = ui_server.AiGroupChatUiApp(
            self.root,
            static_dir=self.root / "dist",
            override_token="test-token-123",
            trust_local=False,
        )
        return self.app_obj.build_app()

    async def tearDownAsync(self):
        await super().tearDownAsync()
        email_dir.reset_email_code_jobs()
        if self._orig_disable is None:
            os.environ.pop("UI_DISABLE_HOME_VAULT_CREDS", None)
        else:
            os.environ["UI_DISABLE_HOME_VAULT_CREDS"] = self._orig_disable
        self.tmpdir.cleanup()

    def _hdr(self) -> dict[str, str]:
        return {"Authorization": "Bearer test-token-123"}

    async def test_email_directory_aggregation_2fa_and_secret_redaction(self):
        with mock.patch("pools_helper._wb_gateway_status", return_value={"online": False, "accounts": [], "models": [], "models_count": 0}):
            r = await self.client.get("/api/emails?scope=all", headers=self._hdr())
        self.assertEqual(r.status, 200)
        raw_txt = await r.text()
        self.assertNotIn(TEST_PW_MAIN, raw_txt)
        self.assertNotIn(TEST_PW_MAIL, raw_txt)
        self.assertNotIn(TEST_TOTP_SECRET, raw_txt)

        doc = json.loads(raw_txt)
        self.assertTrue(doc["ok"])
        by_canon = {e["canonical_email"]: e for e in doc["emails"]}
        self.assertIn("alicesmith@gmail.com", by_canon)
        self.assertIn("demo.mail01@icloud.com", by_canon)
        self.assertIn("alpha.user@outlook.com", by_canon)

        alice = by_canon["alicesmith@gmail.com"]
        self.assertEqual(alice["provider"], "gmail")
        self.assertIn("alice.smith@gmail.com", alice["raw_emails"])
        self.assertEqual({b["pool"] for b in alice["bindings"]}, {"antigravity", "workbuddy"})
        self.assertTrue(alice["has_totp"])
        self.assertEqual(len(alice["totp"]["code"]), 6)

        hero = by_canon["demo.mail01@icloud.com"]
        self.assertEqual(hero["provider"], "icloud")
        self.assertTrue(hero["has_password"])
        self.assertTrue(hero["has_totp"])
        self.assertFalse(hero["otp_capabilities"]["ready"])

        ol = by_canon["alpha.user@outlook.com"]
        self.assertEqual(ol["provider"], "outlook")
        self.assertTrue(ol["has_password"])
        self.assertTrue(ol["has_email_password"])

    async def test_reveal_audit_and_save_imap_override(self):
        with mock.patch("pools_helper._wb_gateway_status", return_value={"online": False, "accounts": [], "models": [], "models_count": 0}):
            r_rev = await self.client.post(
                "/api/emails/reveal",
                headers=self._hdr(),
                json={"email": "alpha.user@outlook.com"},
            )
            self.assertEqual(r_rev.status, 200)
            d_rev = await r_rev.json()
            self.assertEqual(d_rev["secrets"]["password"], TEST_PW_MAIN)
            self.assertEqual(d_rev["secrets"]["email_password"], TEST_PW_MAIL)

            audit_lines = (self.root / "state/ui_credentials_audit.jsonl").read_text()
            self.assertIn("reveal_email_secrets", audit_lines)
            self.assertNotIn(TEST_PW_MAIN, audit_lines)
            self.assertNotIn(TEST_PW_MAIL, audit_lines)

            # Reject invalid Base32 2FA secret
            r_bad = await self.client.post(
                "/api/emails/credentials",
                headers=self._hdr(),
                json={"email": "demo.mail01@icloud.com", "totp_secret": "not_valid_base32!!"},
            )
            self.assertEqual(r_bad.status, 400)

            # Save App Password for iCloud -> enables IMAP ready
            r_save = await self.client.post(
                "/api/emails/credentials",
                headers=self._hdr(),
                json={
                    "email": "demo.mail01@icloud.com",
                    "app_password": TEST_PW_APP,
                    "imap_host": "imap.mail.me.com",
                    "imap_port": 993,
                    "note": "Primary Apple ID AppPw",
                },
            )
            self.assertEqual(r_save.status, 200)
            saved_row = (await r_save.json())["email"]
            self.assertTrue(saved_row["has_app_password"])
            self.assertEqual(saved_row["imap_host"], "imap.mail.me.com")
            self.assertTrue(saved_row["otp_capabilities"]["has_imap"])
            self.assertTrue(saved_row["otp_capabilities"]["ready"])

    async def test_otp_extraction_and_async_imap_fetch_job(self):
        c1 = email_dir.extract_verification_codes(
            subject="登录 Cursor",
            text="您的一次性验证码是 739104，10 分钟内有效。2026 Copyright",
        )
        self.assertEqual(c1, ["739104"])

        c2 = email_dir.extract_verification_codes(
            subject="OpenAI - Verify your identity",
            text="<div style='color:#123456'>Your temporary verification code is <b>482910</b></div>",
            exclude={"482910"},
        )
        self.assertEqual(c2, [])

        # Save IMAP password on iCloud account and mock IMAP4_SSL
        with mock.patch("pools_helper._wb_gateway_status", return_value={"online": False, "accounts": [], "models": [], "models_count": 0}):
            await self.client.post(
                "/api/emails/credentials",
                headers=self._hdr(),
                json={"email": "demo.mail01@icloud.com", "app_password": TEST_PW_APP, "imap_host": "imap.mail.me.com"},
            )

        msg = email.message.EmailMessage()
        msg["From"] = "noreply@tm.openai.com"
        msg["Subject"] = "Your ChatGPT verification code is 841920"
        msg["Date"] = "Thu, 10 Dec 2026 02:20:00 +0000"
        msg.set_content("Enter this code to continue: 841920")
        raw_rfc822 = msg.as_bytes()

        class _FakeImap:
            def login(self, user, pw):
                assert user == "demo.mail01@icloud.com"
                assert pw == TEST_PW_APP
                return ("OK", [b"logged in"])

            def select(self, mailbox, readonly=True):
                return ("OK", [b"1"])

            def search(self, charset, criteria):
                return ("OK", [b"1"])

            def fetch(self, mid, spec):
                return ("OK", [(b"1 (RFC822)", raw_rfc822)])

            def logout(self):
                return ("BYE", [])

        with mock.patch("pools_helper._wb_gateway_status", return_value={"online": False, "accounts": [], "models": [], "models_count": 0}), \
             mock.patch("email_directory.imaplib.IMAP4_SSL", return_value=_FakeImap()):
            r_start = await self.client.post(
                "/api/emails/fetch-code",
                headers=self._hdr(),
                json={"email": "demo.mail01@icloud.com", "method": "imap", "keyword": "ChatGPT"},
            )
            self.assertEqual(r_start.status, 200)
            job_id = (await r_start.json())["job"]["job_id"]

            final_job = None
            for _ in range(30):
                await asyncio_sleep(0.05)
                r_poll = await self.client.get(f"/api/emails/fetch-code/{job_id}", headers=self._hdr())
                final_job = (await r_poll.json())["job"]
                if final_job["status"] != "running":
                    break
            self.assertIsNotNone(final_job)
            self.assertEqual(final_job["status"], "done")
            self.assertEqual(final_job["latest_code"], "841920")
            self.assertEqual(final_job["used_method"], "imap")
            self.assertNotIn(TEST_PW_APP, json.dumps(final_job))

    async def test_ms_graph_code_reader(self):
        # Add Outlook with Microsoft Graph OAuth token
        with mock.patch("pools_helper._wb_gateway_status", return_value={"online": False, "accounts": [], "models": [], "models_count": 0}):
            cred_file = self.root / "state/ui_credentials.json"
            cred_file.write_text(json.dumps({
                "graphbox@outlook.com": {
                    "email": "graphbox@outlook.com",
                    "email_client_id": "cid-demo",
                    "email_refresh_token": "rt-demo",
                }
            }))

            def _fake_open(req, _timeout):
                url = req.full_url
                if "oauth2/v2.0/token" in url:
                    return _FakeUrllibResp({"access_token": "tok-123"})
                return _FakeUrllibResp({
                    "value": [
                        {
                            "id": "m1",
                            "subject": "Sign in to Cursor",
                            "from": {"emailAddress": {"address": "no-reply@cursor.sh"}},
                            "receivedDateTime": "2026-12-10T02:20:00Z",
                            "body": {"content": "<p>Your one-time code is 651209.</p>"},
                        }
                    ]
                })

            with mock.patch("email_directory._build_urllib_opener", return_value=_FakeUrllibOpener(_fake_open)):
                r_start = await self.client.post(
                    "/api/emails/fetch-code",
                    headers=self._hdr(),
                    json={"email": "graphbox@outlook.com", "method": "ms_graph", "keyword": "Cursor"},
                )
                self.assertEqual(r_start.status, 200)
                job_id = (await r_start.json())["job"]["job_id"]
                final_job = None
                for _ in range(30):
                    await asyncio_sleep(0.05)
                    r_poll = await self.client.get(f"/api/emails/fetch-code/{job_id}", headers=self._hdr())
                    final_job = (await r_poll.json())["job"]
                    if final_job["status"] != "running":
                        break
                self.assertEqual(final_job["status"], "done")
                self.assertEqual(final_job["latest_code"], "651209")

    async def test_gmail_persistent_sync_keepalive_import_and_webmail_reader(self):
        import sqlite3
        # Seed a mock gemini-web slot bound to alice.smith@gmail.com with Google auth cookies
        gw_prof = self.root / "bots/gemini-web/profiles/acct1/Default"
        gw_prof.mkdir(parents=True, exist_ok=True)
        (gw_prof.parent.parent / "acct1.email").write_text("alice.smith@gmail.com\n", encoding="utf-8")
        (self.root / "bots/gemini-web/config.json").write_text(json.dumps({
            "strategy": "sticky",
            "accounts": [{"name": "acct1", "email": "alice.smith@gmail.com", "enabled": True}],
        }))
        db = gw_prof / "Cookies"
        conn = sqlite3.connect(str(db))
        conn.execute("CREATE TABLE cookies (host_key TEXT, name TEXT, value TEXT)")
        conn.execute("INSERT INTO cookies VALUES ('.google.com', 'SID', 'sid-demo')")
        conn.execute("INSERT INTO cookies VALUES ('.google.com', '__Secure-1PSID', 'psid-demo')")
        conn.commit()
        conn.close()

        # 1. Verify /api/emails surfaces Gmail seed_available capability and keeps secrets redacted
        with mock.patch("pools_helper._wb_gateway_status", return_value={"online": False, "accounts": [], "models": [], "models_count": 0}), \
             mock.patch("email_directory._chrome_available", return_value=True):
            r_list = await self.client.get("/api/emails?scope=all", headers=self._hdr())
            self.assertEqual(r_list.status, 200)
            d_list = await r_list.json()
            alice = next(e for e in d_list["emails"] if e["canonical_email"] == "alicesmith@gmail.com")
            self.assertEqual(alice["gmail_session"]["status"], "seed_available")
            self.assertTrue(alice["gmail_session"]["has_seed_source"])
            self.assertNotIn(TEST_PW_MAIN, json.dumps(d_list))

            # 2. Keepalive config GET / POST
            r_cfg_set = await self.client.post(
                "/api/emails/gmail/keepalive-config",
                headers=self._hdr(),
                json={"enabled": True, "interval_min": 45, "auto_login_on_keepalive": True},
            )
            self.assertEqual(r_cfg_set.status, 200)
            r_cfg_get = await self.client.get("/api/emails/gmail/keepalive-config", headers=self._hdr())
            self.assertEqual((await r_cfg_get.json())["config"]["interval_min"], 45)

            # 3. Sync cookie profile into persistent <root>/state/email_web_profiles/gmail/<slug>
            r_sync = await self.client.post("/api/emails/gmail/sync-profiles", headers=self._hdr(), json={})
            self.assertEqual(r_sync.status, 200)
            d_sync = await r_sync.json()
            self.assertGreaterEqual(d_sync["synced_count"], 1)
            persisted_db = self.root / "state/email_web_profiles/gmail/alicesmith/Default/Cookies"
            self.assertTrue(persisted_db.is_file())

            # 4. Import local Chrome session via /api/emails/gmail/import-session
            with mock.patch("email_directory._apply_storage_state_to_profile", return_value=2), \
                 mock.patch("email_directory.keepalive_gmail_account", return_value={"ok": True, "logged_in": True, "unread_count": 7}):
                r_imp = await self.client.post(
                    "/api/emails/gmail/import-session",
                    headers=self._hdr(),
                    json={
                        "email": "alice.smith@gmail.com",
                        "note": "unit-test-chrome",
                        "verify": True,
                        "info_json": {
                            "cookies": [
                                {"name": "SID", "value": "x", "domain": ".google.com", "path": "/", "secure": True, "httpOnly": False},
                                {"name": "SSID", "value": "y", "domain": ".google.com", "path": "/", "secure": True, "httpOnly": True},
                            ]
                        },
                    },
                )
                self.assertEqual(r_imp.status, 200)
                d_imp = await r_imp.json()
                self.assertEqual(d_imp["applied_cookies"], 2)
                self.assertTrue(d_imp["verified_logged_in"])

            # 5. Mock Gmail inbox fetch + single thread full body read + persistent cache reuse
            sample_inbox = {
                "method": "gmail_web",
                "folder": "inbox",
                "unread_count": 3,
                "messages": [
                    {
                        "id": "FMfcgzThread1",
                        "thread_id": "#thread-f:101",
                        "legacy_thread_id": "FMfcgzThread1",
                        "from": "OpenAI <noreply@openai.com>",
                        "from_name": "OpenAI",
                        "from_email": "noreply@openai.com",
                        "subject": "Welcome to OpenAI",
                        "date": "Mon, 15 Dec 2026 10:00:00 +0800",
                        "date_short": "10:00",
                        "snippet": "Hello Alice, your verification code is 918273.",
                        "unread": True,
                        "starred": False,
                        "body_loaded": False,
                        "codes": ["918273"],
                        "links": [],
                        "folder": "inbox",
                        "source": "gmail_web",
                    }
                ],
                "codes": [{"code": "918273", "subject": "Welcome to OpenAI", "from": "noreply@openai.com"}],
                "login_method": "persistent_profile",
            }
            sample_detail = {
                "method": "gmail_web",
                "folder": "inbox",
                "thread_detail": {
                    "subject": "Welcome to OpenAI",
                    "body_text": "Full greeting paragraph.\n\nYour code is 918273.\nhttps://platform.openai.com/verify",
                    "links": ["https://platform.openai.com/verify"],
                    "codes": ["918273"],
                    "thread_messages": [
                        {
                            "message_id": "msg-1",
                            "from": "OpenAI <noreply@openai.com>",
                            "to": "alice.smith@gmail.com",
                            "date": "Mon, 15 Dec 2026 10:00:00 +0800",
                            "body_text": "Full greeting paragraph.\n\nYour code is 918273.",
                            "links": ["https://platform.openai.com/verify"],
                            "codes": ["918273"],
                        }
                    ],
                },
            }

            def _fake_gmail_web(**kwargs):
                if kwargs.get("read_thread_id") or kwargs.get("read_legacy_thread_id"):
                    return sample_detail
                return sample_inbox

            with mock.patch("email_directory._fetch_via_gmail_web", side_effect=_fake_gmail_web):
                r_in = await self.client.post(
                    "/api/emails/inbox/fetch",
                    headers=self._hdr(),
                    json={"email": "alice.smith@gmail.com", "folder": "inbox", "limit": 25},
                )
                self.assertEqual(r_in.status, 200)
                jid = (await r_in.json())["job"]["job_id"]
                final_in = None
                for _ in range(30):
                    await asyncio_sleep(0.05)
                    rp = await self.client.get(f"/api/emails/inbox/fetch/{jid}", headers=self._hdr())
                    final_in = (await rp.json())["job"]
                    if final_in["status"] != "running":
                        break
                self.assertEqual(final_in["status"], "done")
                self.assertEqual(len(final_in["messages"]), 1)
                self.assertEqual(final_in["unread_count"], 3)

                # Read message first time -> hits _fake_gmail_web detail
                r_msg1 = await self.client.post(
                    "/api/emails/message/read",
                    headers=self._hdr(),
                    json={"email": "alice.smith@gmail.com", "message_id": "FMfcgzThread1", "thread_id": "#thread-f:101"},
                )
                self.assertEqual(r_msg1.status, 200)
                d_msg1 = await r_msg1.json()
                self.assertFalse(d_msg1["from_cache"])
                self.assertIn("Full greeting paragraph.", d_msg1["message"]["body_text"])
                self.assertEqual(d_msg1["message"]["links"], ["https://platform.openai.com/verify"])

                # Read message second time -> hits persistent cache immediately
                r_msg2 = await self.client.post(
                    "/api/emails/message/read",
                    headers=self._hdr(),
                    json={"email": "alice.smith@gmail.com", "message_id": "FMfcgzThread1", "thread_id": "#thread-f:101"},
                )
                d_msg2 = await r_msg2.json()
                self.assertTrue(d_msg2["from_cache"])
                self.assertIn("Full greeting paragraph.", d_msg2["message"]["body_text"])

                # Verify cached endpoint returns persisted messages
                r_cached = await self.client.get("/api/emails/inbox/cached?email=alice.smith@gmail.com", headers=self._hdr())
                self.assertEqual((await r_cached.json())["cached"]["messages"][0]["body_loaded"], True)


    def test_gmail_url_guard_and_cookieless_logged_in_rejected(self) -> None:
        self.assertTrue(email_dir._is_gmail_inbox_url('https://mail.google.com/mail/u/0/#inbox'))
        self.assertTrue(email_dir._is_gmail_inbox_url('https://mail.google.com/mail/?shva=1#inbox'))
        self.assertFalse(email_dir._is_gmail_inbox_url('https://workspace.google.com/intl/en-US/gmail/#inbox'))
        self.assertFalse(email_dir._is_gmail_inbox_url('https://accounts.google.com/v3/signin/identifier'))
        self.assertFalse(email_dir._is_gmail_inbox_url('https://mail.google.com/intl/en/mail/help/about.html'))

        # Simulate stale profile dir containing only marketing cookies (no SID/HSID/__Secure-1PSID)
        prof = self.root / 'state' / 'email_web_profiles' / 'gmail' / 'alicesmith' / 'Default'
        prof.mkdir(parents=True, exist_ok=True)
        (prof / 'Cookies').write_bytes(b'x' * 2048)
        email_dir._save_gmail_session_record(self.root, 'alicesmith@gmail.com', {
            'slug': 'alicesmith',
            'status': 'logged_in',
            'has_profile': True,
            'has_auth_cookies': False,
            'auth_cookie_hits': [],
            'auth_cookie_count': 0,
            'last_verified_at': 1790000000,
        })
        res = email_dir.list_email_directory(self.root, scope='all')
        row = [r for r in res['emails'] if r['canonical_email'] == 'alicesmith@gmail.com'][0]
        self.assertNotEqual(row['gmail_session']['status'], 'logged_in')
        self.assertFalse(row['gmail_session']['has_persistent_profile'])

    def test_seal_and_sync_recognizes_cred_subdict_without_vault_cookies(self) -> None:
        # Clear any pre-existing master_state so alicesmith@gmail.com only has rec["cred"] pw+2fa
        called: list[str] = []

        def _fake_ka(_root, email_addr, **_kwargs):
            called.append(email_addr)
            return {"ok": True, "email": email_addr, "logged_in": True}

        with (
            mock.patch("email_directory.keepalive_gmail_account", side_effect=_fake_ka),
            mock.patch("email_directory.gsv.fanout_google_sso_to_pools", return_value={"synced": []}),
        ):
            res = email_dir.seal_and_sync_gmail_accounts(
                self.root,
                emails=["alice.smith@gmail.com"],
                verify_online=True,
                propagate_pools=True,
                clean_shells=False,
                auto_login=True,
            )
        self.assertEqual(res["processed_count"], 1)
        self.assertEqual(called, ["alicesmith@gmail.com"])
        self.assertEqual(res["errors"], [])

    def test_gmail_perform_page_login_myaccount_target_and_selection_only_totp_wrong_code(self) -> None:
        class _FakeLoc:
            def __init__(self, visible: bool = False, on_click=None, on_type=None):
                self._visible = visible
                self._on_click = on_click
                self._on_type = on_type

            @property
            def first(self):
                return self

            def count(self) -> int:
                return 1 if self._visible else 0

            def is_visible(self) -> bool:
                return self._visible

            def is_enabled(self) -> bool:
                return True

            def click(self, timeout=None) -> None:
                if self._on_click:
                    self._on_click()

            def fill(self, val: str) -> None:
                pass

            def type(self, val: str, delay=None) -> None:
                if self._on_type:
                    self._on_type(val)

        # 1. Non-Gmail target_url (myaccount.google.com) must succeed cleanly when login/2FA redirects back to target
        typed_codes = []
        class _SuccessMyAccountPage:
            def __init__(self):
                self.url = "https://accounts.google.com/v3/signin/challenge/totp?continue=https%3A%2F%2Fmyaccount.google.com%2Fsigninoptions%2Fpassword%3Fhl%3Den"
                self.step = 0

            def wait_for_timeout(self, ms: int) -> None:
                pass

            def inner_text(self, sel: str) -> str:
                return "Enter a verification code" if self.step == 0 else "Change password"

            def locator(self, sel: str):
                if "totpPin" in sel and self.step == 0:
                    return _FakeLoc(visible=True, on_type=lambda v: typed_codes.append(v))
                if ("totpNext" in sel or "Next" in sel) and self.step == 0:
                    def _ok():
                        self.step = 1
                        self.url = "https://myaccount.google.com/signinoptions/password?hl=en"
                    return _FakeLoc(visible=True, on_click=_ok)
                return _FakeLoc(visible=False)

            def get_by_role(self, role, name=None):
                return _FakeLoc(visible=False)

            def get_by_text(self, pat, exact=None):
                return _FakeLoc(visible=False)

        method = email_dir._gmail_perform_page_login(
            _SuccessMyAccountPage(),
            email_addr="alicesmith@gmail.com",
            one_time_totp_code="654321",
            totp_secret=TEST_TOTP_SECRET,
            target_url="https://myaccount.google.com/signinoptions/password?hl=en",
        )
        self.assertEqual(method, "manual_totp_code")
        self.assertEqual(typed_codes, ["654321"])

        # 2. Wrong code with recovery_email set, where "More ways to verify" shows ONLY Authenticator, must raise Wrong code (NOT 未能进入 Gmail 收件箱)
        class _WrongCodeSelectionOnlyPage:
            def __init__(self):
                self.url = "https://accounts.google.com/v3/signin/challenge/totp?hl=en"
                self.submitted = 0
                self.on_selection = False

            def wait_for_timeout(self, ms: int) -> None:
                pass

            def inner_text(self, sel: str) -> str:
                if self.on_selection:
                    return "Choose a way to verify Get a verification code from the Google Authenticator app"
                return "Wrong code. Try again." if self.submitted > 0 else "Enter a verification code"

            def locator(self, sel: str):
                if not self.on_selection and "totpPin" in sel:
                    return _FakeLoc(visible=True)
                if not self.on_selection and ("totpNext" in sel or "Next" in sel):
                    def _bump():
                        self.submitted += 1
                    return _FakeLoc(visible=True, on_click=_bump)
                if not self.on_selection and ("More ways to verify" in sel or "Try another way" in sel):
                    def _to_sel():
                        self.on_selection = True
                        self.url = "https://accounts.google.com/v3/signin/challenge/selection?hl=en"
                    return _FakeLoc(visible=True, on_click=_to_sel)
                return _FakeLoc(visible=False)

            def get_by_role(self, role, name=None):
                if not self.on_selection and name and "More ways" in str(name):
                    def _to_sel():
                        self.on_selection = True
                        self.url = "https://accounts.google.com/v3/signin/challenge/selection?hl=en"
                    return _FakeLoc(visible=True, on_click=_to_sel)
                return _FakeLoc(visible=False)

            def get_by_text(self, pat, exact=None):
                return _FakeLoc(visible=False)

        with self.assertRaises(RuntimeError) as ctx:
            email_dir._gmail_perform_page_login(
                _WrongCodeSelectionOnlyPage(),
                email_addr="alicesmith@gmail.com",
                totp_secret=TEST_TOTP_SECRET,
                recovery_email="rec@outlook.com",
                target_url="https://myaccount.google.com/signinoptions/password?hl=en",
            )
        self.assertIn("Wrong code", str(ctx.exception))
        self.assertNotIn("未能进入 Gmail 收件箱", str(ctx.exception))

    def test_gmail_perform_page_login_totp_wrong_code_raises(self) -> None:
        class _FakeLoc:
            def __init__(self, visible: bool = False, on_click=None):
                self._visible = visible
                self._on_click = on_click

            @property
            def first(self):
                return self

            def count(self) -> int:
                return 1 if self._visible else 0

            def is_visible(self) -> bool:
                return self._visible

            def is_enabled(self) -> bool:
                return self._visible

            def click(self, **_kw):
                if self._on_click:
                    self._on_click()

            def fill(self, _v: str):
                pass

            def type(self, _v: str, delay: int = 0):
                pass

        class _FakeKeyboard:
            def press(self, _k: str):
                pass

        class _FakePage:
            def __init__(self):
                self.url = "https://accounts.google.com/v3/signin/challenge/totp"
                self.keyboard = _FakeKeyboard()
                self.submitted = 0

            def inner_text(self, _sel: str) -> str:
                if self.submitted > 0:
                    return "2-Step Verification Wrong code. Try again."
                return "2-Step Verification Get a verification code"

            def wait_for_timeout(self, _ms: int):
                pass

            def locator(self, sel: str):
                if "totpPin" in sel or 'input[type="tel"]' in sel:
                    return _FakeLoc(visible=True)
                if "totpNext" in sel or "Next" in sel:
                    def _bump():
                        self.submitted += 1
                    return _FakeLoc(visible=True, on_click=_bump)
                return _FakeLoc(visible=False)

        with self.assertRaises(RuntimeError) as ctx:
            email_dir._gmail_perform_page_login(
                _FakePage(),
                email_addr="alicesmith@gmail.com",
                totp_secret=TEST_TOTP_SECRET,
                recovery_email="",
            )
        self.assertIn("Wrong code", str(ctx.exception))

    async def test_seal_job_handoff_and_cancel_endpoint(self) -> None:
        import threading
        entered = threading.Event()

        def _fake_seal(root, *, emails=None, handoff_cb=None, cancel_event=None, **_kw):
            assert handoff_cb is not None and cancel_event is not None
            handoff_cb({
                "waiting_human": True,
                "target": "recovery",
                "display": ":98",
                "email": "alicesmith@gmail.com",
                "reason": "2FA 动态码不匹配",
                "has_password": True,
                "has_totp": True,
            })
            entered.set()
            cancel_event.wait(timeout=3.0)
            handoff_cb({"waiting_human": False})
            return {"ok": True, "processed_count": 1, "sealed_count": 0, "shells_cleaned": 0, "errors": [{"email": "alicesmith@gmail.com", "error": "cancelled"}]}

        with mock.patch("email_directory.seal_and_sync_gmail_accounts", side_effect=_fake_seal):
            r_start = await self.client.post(
                "/api/emails/gmail/seal-job",
                headers=self._hdr(),
                json={"emails": ["alice.smith@gmail.com"], "verify_online": True},
            )
            self.assertEqual(r_start.status, 200)
            jid = (await r_start.json())["job"]["job_id"]
            self.assertTrue(entered.wait(timeout=2.0))
            st_r = await self.client.get(f"/api/emails/gmail/seal-job/{jid}", headers=self._hdr())
            st_d = (await st_r.json())["job"]
            self.assertTrue(st_d["handoff_required"])
            self.assertEqual(st_d["handoff_target"], "recovery")
            self.assertTrue(st_d["has_password"])
            self.assertTrue(st_d["has_totp"])
            can_r = await self.client.post(f"/api/emails/gmail/seal-job/{jid}/cancel", headers=self._hdr(), json={})
            self.assertEqual(can_r.status, 200)
            for _ in range(30):
                await asyncio_sleep(0.05)
                end_d = (await (await self.client.get(f"/api/emails/gmail/seal-job/{jid}", headers=self._hdr())).json())["job"]
                if end_d["status"] != "running":
                    break
            self.assertEqual(end_d["status"], "done")
            self.assertFalse(end_d["handoff_required"])

    def test_acquire_virtual_display_never_reuses_x98_in_background(self) -> None:
        with (
            mock.patch.object(email_dir.Path, "exists", return_value=True),
            mock.patch.object(email_dir.shutil, "which", return_value=""),
        ):
            # Background calls (allow_shared_recovery=False) must NOT touch shared :98 even when X98 exists
            disp_bg, _ = email_dir._acquire_virtual_display("bgtest", allow_shared_recovery=False)
            self.assertIsNone(disp_bg)
            # Explicit interactive handoff (allow_shared_recovery=True) selects :98
            disp_hi, _ = email_dir._acquire_virtual_display("hitest", allow_shared_recovery=True)
            self.assertEqual(disp_hi, ":98")

    def test_gmail_challenge_clear_and_seal_error_surface(self) -> None:
        class _Loc:
            def __init__(self, cnt: int, vis: bool = True):
                self._cnt = cnt
                self._vis = vis
            @property
            def first(self):
                return self
            def count(self):
                return self._cnt
            def is_visible(self):
                return self._vis

        class _Pg:
            def __init__(self, url: str, body: str, has_pw: bool):
                self.url = url
                self._body = body
                self._has_pw = has_pw
            def inner_text(self, sel):
                return self._body
            def locator(self, sel):
                if "password" in sel and self._has_pw:
                    return _Loc(1, True)
                return _Loc(0, False)
            def get_by_role(self, *a, **kw):
                return _Loc(0, False)

        # 1. On /challenge/recaptcha -> blocked=True, automatable=False
        pg_cap = _Pg("https://accounts.google.com/v3/signin/challenge/recaptcha", "Verify it's you", False)
        self.assertEqual(email_dir._is_gmail_challenge_screen(pg_cap), (True, "captcha"))
        self.assertFalse(email_dir._has_gmail_automatable_step(pg_cap, email_addr="a@gmail.com", password="pw"))

        # 2. After human clears CAPTCHA -> /challenge/pwd -> blocked=False, automatable=True even with Verify header!
        pg_pwd = _Pg("https://accounts.google.com/v3/signin/challenge/pwd", "Verify it's you\nEnter your password", True)
        self.assertEqual(email_dir._is_gmail_challenge_screen(pg_pwd), (False, ""))
        self.assertTrue(email_dir._has_gmail_automatable_step(pg_pwd, email_addr="a@gmail.com", password="pw", auth_state={}))
        self.assertFalse(email_dir._has_gmail_automatable_step(pg_pwd, email_addr="a@gmail.com", password="pw", auth_state={"failed_pw": True}))

        # 3. Single-account seal failure populates job["error"] & handoff_phase="done" (no silent green empty error)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            fake_res = {
                "ok": True,
                "shells_cleaned": 0,
                "synced_from_pools": 0,
                "processed_count": 1,
                "sealed_count": 0,
                "items": [{"email": "x@gmail.com", "verify_error": "Google 密码校验失败（密码错误）", "seal_level": "unsealed", "seal_label": "未固化"}],
                "errors": [{"email": "x@gmail.com", "error": "Google 密码校验失败（密码错误）"}],
            }
            with mock.patch.object(email_dir, "seal_and_sync_gmail_accounts", return_value=fake_res):
                res = email_dir.start_gmail_seal_job(root, {"emails": ["x@gmail.com"]})
                jid = res["job"]["job_id"]
                import time as _t
                for _ in range(40):
                    st = email_dir.get_gmail_seal_job(jid)["job"]
                    if st["status"] != "running":
                        break
                    _t.sleep(0.05)
                self.assertEqual(st["status"], "done")
                self.assertEqual(st["handoff_phase"], "done")
                self.assertIn("密码错误", st["error"])

    def test_concurrent_seal_jobs_keep_running_without_killing_each_other(self) -> None:
        import pools_helper as PH
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            barrier = __import__("threading").Event()

            def _fake_seal(_root, emails=None, handoff_cb=None, cancel_event=None, **_kw):
                em = (emails or ["a@gmail.com"])[0]
                if handoff_cb:
                    handoff_cb({"waiting_human": True, "handoff_phase": "waiting_human", "email": em, "reason": f"wait {em}"})
                barrier.wait(timeout=2.5)
                was_cancelled = bool(cancel_event and cancel_event.is_set())
                if handoff_cb:
                    handoff_cb({"waiting_human": False, "handoff_phase": "done", "email": em})
                return {
                    "ok": True, "shells_cleaned": 0, "synced_from_pools": 0,
                    "processed_count": 1, "sealed_count": 0 if was_cancelled else 1,
                    "items": [{"email": em, "seal_level": "sealed", "seal_label": "已永久固化", "pinned_proxy_port": 17901, "synced_pools": []}],
                    "errors": [],
                }

            with mock.patch.object(email_dir, "seal_and_sync_gmail_accounts", side_effect=_fake_seal):
                j1 = email_dir.start_gmail_seal_job(root, {"emails": ["a@gmail.com"]})["job"]["job_id"]
                import time as _t
                for _ in range(30):
                    if email_dir.get_gmail_seal_job(j1)["job"]["handoff_required"]:
                        break
                    _t.sleep(0.02)
                j2 = email_dir.start_gmail_seal_job(root, {"emails": ["b@gmail.com"]})["job"]["job_id"]
                _t.sleep(0.08)
                # Starting j2 must NOT cancel j1!
                self.assertTrue(email_dir.get_gmail_seal_job(j1)["job"]["handoff_required"])
                barrier.set()
                for _ in range(40):
                    s1 = email_dir.get_gmail_seal_job(j1)["job"]
                    s2 = email_dir.get_gmail_seal_job(j2)["job"]
                    if s1["status"] != "running" and s2["status"] != "running":
                        break
                    _t.sleep(0.03)
                self.assertEqual(s1["sealed_count"], 1)
                self.assertEqual(s2["sealed_count"], 1)

        # Verify acquire_recovery_handoff_slot queues cleanly via on_wait when single-slot lock is held
        PH.reset_recovery_handoff_coordinator(max_slots=1)
        waited = []
        with PH.acquire_recovery_handoff_slot():
            res_flag = []
            def _worker():
                with PH.acquire_recovery_handoff_slot(timeout_sec=3.0, on_wait=lambda: waited.append("queued")):
                    res_flag.append("acquired")
            t = __import__("threading").Thread(target=_worker, daemon=True)
            t.start()
            import time as _t2
            _t2.sleep(0.15)
            self.assertEqual(waited, ["queued"])
        t.join(timeout=2.0)
        self.assertEqual(res_flag, ["acquired"])

        # Verify saving-phase protection and cancel_holder preemption
        PH.reset_recovery_handoff_coordinator(max_slots=1)
        cancelled_calls = []
        holder_ready = __import__("threading").Event()
        release_save = __import__("threading").Event()

        def _saving_holder():
            with PH.acquire_recovery_handoff_slot(
                job_id="seal-save-1",
                job_kind="gmail_seal",
                account="save@gmail.com",
                email="save@gmail.com",
                on_cancel=lambda: cancelled_calls.append("seal-save-1"),
            ) as ctx:
                ctx.update(handoff_phase="saving", reason="正在写入固化...")
                holder_ready.set()
                release_save.wait(timeout=2.0)
                self.assertFalse(ctx.preempt_event.is_set())

        tsave = __import__("threading").Thread(target=_saving_holder, daemon=True)
        tsave.start()
        self.assertTrue(holder_ready.wait(timeout=2.0))
        q_wait = __import__("threading").Event()
        q_acquired = []

        def _q_waiter():
            with PH.acquire_recovery_handoff_slot(
                job_id="seal-wait-2",
                job_kind="gmail_seal",
                account="wait@gmail.com",
                email="wait@gmail.com",
                on_wait=lambda: q_wait.set(),
            ):
                q_acquired.append("seal-wait-2")

        tw = __import__("threading").Thread(target=_q_waiter, daemon=True)
        tw.start()
        self.assertTrue(q_wait.wait(timeout=2.0))
        pr_save = PH.preempt_recovery_handoff(job_id="seal-wait-2", mode="preempt")
        self.assertTrue(pr_save["holder_saving"])
        release_save.set()
        tsave.join(timeout=2.0)
        tw.join(timeout=2.0)
        self.assertEqual(q_acquired, ["seal-wait-2"])

        # Now test cancel_holder invokes on_cancel callback and promotes waiter
        holder_ready2 = __import__("threading").Event()
        def _cancel_target():
            with PH.acquire_recovery_handoff_slot(
                job_id="seal-hold-3",
                job_kind="gmail_seal",
                account="hold3@gmail.com",
                on_cancel=lambda: cancelled_calls.append("seal-hold-3"),
            ) as ctx:
                ctx.update(handoff_phase="waiting_human", reason="等待点击")
                holder_ready2.set()
                ctx.preempt_event.wait(timeout=2.0)

        t3 = __import__("threading").Thread(target=_cancel_target, daemon=True)
        t3.start()
        self.assertTrue(holder_ready2.wait(timeout=2.0))
        ch_res = PH.preempt_recovery_handoff(job_id="seal-next-4", mode="cancel_holder")
        self.assertTrue(ch_res["ok"])
        t3.join(timeout=2.0)
        self.assertEqual(cancelled_calls, ["seal-hold-3"])
        PH.reset_recovery_handoff_coordinator()


    def test_placeholder_secrets_and_dom_handoff(self):
        self.assertTrue(pools.is_placeholder_secret("—"))
        self.assertTrue(pools.is_placeholder_secret("-"))
        self.assertTrue(pools.is_placeholder_secret("N/A"))
        self.assertTrue(pools.is_placeholder_secret("无"))
        self.assertFalse(pools.is_placeholder_secret("uiop7890UIOP&*()"))

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "state").mkdir(parents=True)
            (root / "workspace").mkdir(parents=True)
            (root / "bots/gemini-web").mkdir(parents=True)
            (root / "bots/gemini-web/config.json").write_text(json.dumps({
                "accounts": [{"name": "acct1", "enabled": True, "email": "ph_test@gmail.com"}]
            }))
            (root / "state/ui_credentials.json").write_text(json.dumps({
                "accounts": {
                    "ph_test@gmail.com": {
                        "email": "ph_test@gmail.com",
                        "password": "—",
                        "totp_secret": "-",
                        "recovery_email": "无",
                    }
                }
            }, ensure_ascii=False))

            det = email_dir.get_email_detail(root, "ph_test@gmail.com")["email"]
            self.assertFalse(det["has_password"])
            self.assertFalse(det["has_totp"])
            rev = email_dir.reveal_email_secrets(root, "ph_test@gmail.com")["secrets"]
            self.assertNotIn("password", rev)

            with self.assertRaises(ValueError):
                email_dir.save_email_credentials(root, {"email": "ph_test@gmail.com", "password": "—"})

            # Saving real password must survive when ui_credentials.json uses {"accounts": {...}} schema
            email_dir.save_email_credentials(root, {"email": "ph_test@gmail.com", "password": "RealPass123&*()"})
            rev2 = email_dir.reveal_email_secrets(root, "ph_test@gmail.com")["secrets"]
            self.assertEqual(rev2.get("password"), "RealPass123&*()")

        # Verify _handle_handoff_dom_command protects empty captcha vs submits filled captcha
        class _FakeLoc:
            def __init__(self, page, kind):
                self._page = page
                self._kind = kind
            @property
            def first(self):
                return self
            def count(self):
                return 1 if self._kind in self._page.visible else 0
            def is_visible(self):
                return self._kind in self._page.visible
            def click(self, timeout=2000):
                self._page.clicks.append(self._kind)
            def fill(self, val, timeout=2000):
                self._page.values[self._kind] = val
            def type(self, val, delay=20):
                self._page.values[self._kind] = self._page.values.get(self._kind, "") + val
            def input_value(self):
                return self._page.values.get(self._kind, "")

        class _FakeKeyboard:
            def __init__(self, page):
                self._page = page
            def press(self, key):
                self._page.keys.append(key)

        class _FakePage:
            def __init__(self, visible, values=None):
                self.visible = set(visible)
                self.values = dict(values or {})
                self.clicks = []
                self.keys = []
                self.keyboard = _FakeKeyboard(self)
            def locator(self, sel):
                if 'type="password"' in sel:
                    return _FakeLoc(self, "pw")
                if 'name="ca"' in sel or 'id="ca"' in sel:
                    return _FakeLoc(self, "cap")
                if 'passwordNext' in sel or 'Next' in sel:
                    return _FakeLoc(self, "next")
                return _FakeLoc(self, "none")

        # Empty captcha: fills password cleanly without blindly submitting Enter
        pg_empty_cap = _FakePage({"pw", "cap", "next"}, {"cap": ""})
        r1 = email_dir._handle_handoff_dom_command(pg_empty_cap, {"kind": "password"}, password="RealPass123&*()")
        self.assertTrue(r1["ok"])
        self.assertTrue(r1["filled"])
        self.assertFalse(r1["submitted"])
        self.assertTrue(r1["needs_captcha"])
        self.assertEqual(pg_empty_cap.values["pw"], "RealPass123&*()")
        self.assertEqual(pg_empty_cap.keys, [])

        # Filled captcha ('setdociti'): fills password AND clicks Next
        pg_filled_cap = _FakePage({"pw", "cap", "next"}, {"cap": "setdociti"})
        r2 = email_dir._handle_handoff_dom_command(pg_filled_cap, {"kind": "password"}, password="RealPass123&*()")
        self.assertTrue(r2["ok"])
        self.assertTrue(r2["submitted"])
        self.assertEqual(pg_filled_cap.values["pw"], "RealPass123&*()")
        self.assertIn("next", pg_filled_cap.clicks)


    def test_seal_job_inline_creds_and_batch_handoff_and_complete_dom(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "state").mkdir(parents=True, exist_ok=True)
            (root / "workspace").mkdir(parents=True, exist_ok=True)

            captured = {}
            def _fake_seal(_root, **kw):
                captured.update(kw)
                return {
                    "ok": True, "shells_cleaned": 0, "synced_from_pools": 0,
                    "processed_count": 2, "sealed_count": 2,
                    "items": [
                        {"email": "new1@gmail.com", "seal_level": "sealed", "seal_label": "已永久固化"},
                        {"email": "new2@gmail.com", "seal_level": "sealed", "seal_label": "已永久固化"},
                    ],
                    "errors": [],
                }

            with mock.patch.object(email_dir, "seal_and_sync_gmail_accounts", side_effect=_fake_seal):
                res = email_dir.start_gmail_seal_job(root, {
                    "emails": ["new1@gmail.com", "new2@gmail.com"],
                    "password": "InlinePw!99",
                    "totp_secret": "JBSWY3DPEHPK3PXP",
                    "recovery_email": "rec@example.com",
                    "manual_wait_sec": 0,
                })
                jid = res["job"]["job_id"]
                import time as _t
                for _ in range(40):
                    st = email_dir.get_gmail_seal_job(jid)["job"]
                    if st["status"] != "running":
                        break
                    _t.sleep(0.03)
                self.assertEqual(st["status"], "done")
                self.assertEqual(st["sealed_count"], 2)

            # Batch mode (2 emails) STILL preserves handoff_cb & handoff_cmd_q with manual_wait_sec=0
            self.assertIsNotNone(captured.get("handoff_cb"))
            self.assertIsNotNone(captured.get("handoff_cmd_q"))
            self.assertEqual(captured.get("manual_wait_sec"), 0)

            # Inline password + 2FA must be persisted cleanly in state/ui_credentials.json
            import pools_helper as PH
            idx = PH._load_credentials_index(root).get("by_email") or {}
            c_saved = idx.get("new1@gmail.com") or {}
            self.assertEqual(c_saved.get("password"), "InlinePw!99")
            self.assertEqual(c_saved.get("totp_secret"), "JBSWY3DPEHPK3PXP")

            # Verify DOM 'complete' action behavior
            class _InboxPg:
                def __init__(self, u):
                    self.url = u
            r_not = email_dir._handle_handoff_dom_command(_InboxPg("https://accounts.google.com/v3/signin"), {"kind": "complete"})
            self.assertFalse(r_not["ok"])
            self.assertFalse(r_not["completed"])
            r_ok = email_dir._handle_handoff_dom_command(_InboxPg("https://mail.google.com/mail/u/0/#inbox"), {"kind": "complete"})
            self.assertTrue(r_ok["ok"])
            self.assertTrue(r_ok["completed"])


async def asyncio_sleep(sec: float) -> None:
    import asyncio
    await asyncio.sleep(sec)




    def test_authuser_preserved_and_sealed_skipped_in_harvest_and_onboard(self) -> None:
        import json as _json
        import tempfile as _tf
        from unittest import mock
        import google_sso_vault as gsv
        import pools_helper as PH
        import email_directory as ed

        with _tf.TemporaryDirectory() as td:
            root = Path(td)
            exp_ts = int(__import__("time").time()) + 86400 * 30
            ck_ok = [
                {"name": "SID", "value": "sid-sealed", "domain": ".google.com", "path": "/", "expires": exp_ts, "httpOnly": True, "secure": True},
                {"name": "__Secure-1PSID", "value": "1p-sealed", "domain": ".google.com", "path": "/", "expires": exp_ts, "httpOnly": True, "secure": True},
            ]
            ck_new = [
                {"name": "SID", "value": "sid-new", "domain": ".google.com", "path": "/", "expires": exp_ts, "httpOnly": True, "secure": True},
                {"name": "__Secure-1PSID", "value": "1p-new", "domain": ".google.com", "path": "/", "expires": exp_ts, "httpOnly": True, "secure": True},
            ]

            # 1. Create 1 already-sealed + logged_in account (`sealed@gmail.com`)
            gsv.save_master_vault_cookies(root, "sealed@gmail.com", ck_ok, proxy_port=17920, proxy_node="US01", verified_ok=True, authuser=0)
            b_def = gsv.v10_bundle_dir(root, "sealed@gmail.com") / "Default"
            b_def.mkdir(parents=True, exist_ok=True)
            (b_def / "Cookies").write_bytes(b"SQLite format 3\x00")
            ed._save_gmail_session_record(root, "sealed@gmail.com", {"slug": "sealed", "status": "logged_in", "last_verified_at": int(__import__("time").time())})

            skip_list = ed._sealed_skip_emails(root)
            self.assertEqual(skip_list, ["sealed@gmail.com"])

            # 2. Import unsealed account with authuser=2 -> preserved in master_state, bundle fanout, & gmail folder URL
            imp = ed.batch_import_local_chrome_google_accounts(
                root,
                {"ok": True, "accounts": [
                    {"email": "sealed@gmail.com", "profile": "Default", "authuser": 4, "cookies": ck_new},
                    {"email": "demoslot01@gmail.com", "profile": "Default", "authuser": 2, "cookies": ck_new},
                ]},
                verify_online=False,
                propagate_pools=True,
                clean_shells=False,
                auto_onboard_platforms=False,
            )
            self.assertEqual(imp["imported_count"], 2)
            # sealed@gmail.com kept preserved authuser=0, demo_slot01 saved authuser=2
            self.assertEqual(gsv.get_email_authuser(root, "sealed@gmail.com"), 0)
            self.assertEqual(gsv.get_email_authuser(root, "demoslot01@gmail.com"), 2)
            self.assertIn("/mail/u/2/#inbox", ed._gmail_folder_url("inbox", authuser=gsv.get_email_authuser(root, "demoslot01@gmail.com")))

            # Verify fanout writes <slot>.authuser = 2 on restore_v10_profile_bundle
            zb_def = gsv.v10_bundle_dir(root, "demoslot01@gmail.com") / "Default"
            zb_def.mkdir(parents=True, exist_ok=True)
            (zb_def / "Cookies").write_bytes(b"SQLite format 3\x00")
            gem_cfg = root / "bots/gemini-web/config.json"
            gem_cfg.parent.mkdir(parents=True, exist_ok=True)
            gem_cfg.write_text(_json.dumps({"accounts": [{"name": "acct_z", "email": "demoslot01@gmail.com", "enabled": True}]}), encoding="utf-8")
            (root / "bots/gemini-web/profiles").mkdir(parents=True, exist_ok=True)
            gsv.fanout_google_sso_to_pools(root, "demoslot01@gmail.com", target_pools=("gemini-web",), overwrite_existing=True, flush_sqlite=False)
            self.assertEqual((root / "bots/gemini-web/profiles/acct_z.authuser").read_text(encoding="utf-8").strip(), "2")

            # 3. Verify multi-platform onboarding skips already-ok WorkBuddy + Gemini, forces Kaggle check on google-media without kaggle_ok, & applies cooldown
            wb_info = root / "bots/workbuddy/homes/cb-demo_slot01/auth/workbuddy-desktop-ai.info"
            wb_info.parent.mkdir(parents=True, exist_ok=True)
            wb_info.write_text("x" * 120, encoding="utf-8")
            (root / "bots/workbuddy/config.json").parent.mkdir(parents=True, exist_ok=True)
            (root / "bots/workbuddy/config.json").write_text(_json.dumps({"accounts": [{"name": "cb-demo_slot01", "email": "demoslot01@gmail.com"}]}), encoding="utf-8")
            (root / "bots/gemini-web/state").mkdir(parents=True, exist_ok=True)
            (root / "bots/gemini-web/state/accounts-status.json").write_text(_json.dumps({"accounts": {"acct_z": {"state": "ok"}}}), encoding="utf-8")
            gsv.save_master_vault_cookies(root, "demoslot01@gmail.com", ck_new, proxy_port=17921, proxy_node="US02", verified_ok=True, authuser=2)
            # Mark google-media ok WITHOUT kaggle_ok -> must trigger onboarding to verify Kaggle
            (root / "bots/google-media/config.json").parent.mkdir(parents=True, exist_ok=True)
            (root / "bots/google-media/config.json").write_text(_json.dumps({"accounts": [{"name": "gm_z", "email": "demoslot01@gmail.com"}]}), encoding="utf-8")
            (root / "bots/google-media/profiles/gm_z").mkdir(parents=True, exist_ok=True)
            (root / "bots/google-media/profiles/gm_z/storage_state.json").write_text(_json.dumps({"cookies": ck_new, "origins": []}), encoding="utf-8")
            (root / "bots/google-media/state").mkdir(parents=True, exist_ok=True)
            (root / "bots/google-media/state/accounts-status.json").write_text(_json.dumps({"accounts": {"gm_z": {"state": "ok", "colab_ok": True}}}), encoding="utf-8")

            called_pools = []
            def _fake_imp(_r, pool, **_kw):
                called_pools.append(pool)
                if pool == "chatgpt-web":
                    return {"ok": True, "pool": pool, "results": [{"slot": "cw_z", "email": "demoslot01@gmail.com", "ok": False, "state": "needs_human_verification", "detail": "cf"}]}
                return {"ok": True, "pool": pool, "results": [{"slot": "sl_z", "email": "demoslot01@gmail.com", "ok": True, "state": "ok", "detail": "sso_ok"}]}

            with mock.patch.object(PH, "profile_has_valid_google_auth", create=True, return_value=True), \
                 mock.patch.object(gsv, "profile_has_valid_google_auth", return_value=True), \
                 mock.patch.object(PH, "import_sealed_gmails_to_pool", side_effect=_fake_imp):
                ob1 = PH.onboard_gmails_to_google_platforms(
                    root,
                    emails=["demoslot01@gmail.com"],
                    platforms=["workbuddy", "gemini-web", "google-media", "chatgpt-web"],
                    force_retry=False,
                )
            self.assertNotIn("workbuddy", called_pools)
            self.assertNotIn("gemini-web", called_pools)
            self.assertIn("google-media", called_pools)
            self.assertIn("chatgpt-web", called_pools)
            st_doc = PH.load_platform_onboard_status(root)["accounts"]["demoslot01@gmail.com"]
            self.assertTrue(st_doc["platforms"]["workbuddy"]["ok"])
            self.assertFalse(st_doc["platforms"]["chatgpt-web"]["ok"])

            # Second run with force_retry=False skips failed chatgpt-web under cooldown
            called_pools.clear()
            with mock.patch.object(gsv, "profile_has_valid_google_auth", return_value=True), \
                 mock.patch.object(PH, "import_sealed_gmails_to_pool", side_effect=_fake_imp):
                ob2 = PH.onboard_gmails_to_google_platforms(
                    root,
                    emails=["demoslot01@gmail.com"],
                    platforms=["chatgpt-web"],
                    force_retry=False,
                )
            self.assertEqual(called_pools, [])
            self.assertEqual(ob2["results"][0]["state"], "skipped_cooldown")


    def test_onboard_gmails_strictly_requires_permanently_sealed_accounts(self) -> None:
        import json as _json
        import google_sso_vault as gsv
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            fut = time.time() + 86400 * 30
            ck_valid = [
                {"name": "SID", "value": "sid-v1", "domain": ".google.com", "path": "/", "secure": True, "httpOnly": False, "expires": fut},
                {"name": "__Secure-1PSID", "value": "psid-v1", "domain": ".google.com", "path": "/", "secure": True, "httpOnly": True, "expires": fut},
            ]
            # 1) staged_only@gmail.com: has master_sid + proxy, but NO v10_bundle & not live_verified -> staged (unsealed)
            gsv.save_master_vault_cookies(root, "staged_only@gmail.com", ck_valid, proxy_port=17901, proxy_node="US01", verified_ok=False)
            # 2) revoked_acc@gmail.com: had full bundle + verified_ok, then revoked -> NOT sealed
            gsv.save_master_vault_cookies(root, "revoked_acc@gmail.com", ck_valid, proxy_port=17903, proxy_node="US03", verified_ok=True)
            rev_b = gsv.v10_bundle_dir(root, "revoked_acc@gmail.com") / "Default"
            rev_b.mkdir(parents=True, exist_ok=True)
            (rev_b / "Cookies").write_bytes(b"SQLite format 3\x00")
            gsv.mark_vault_session_revoked(root, "revoked_acc@gmail.com", "signed_out_test")
            # 3) real_sealed@gmail.com: full 5/5 permanently sealed
            gsv.save_master_vault_cookies(root, "real_sealed@gmail.com", ck_valid, proxy_port=17907, proxy_node="US07", verified_ok=True)
            ok_b = gsv.v10_bundle_dir(root, "real_sealed@gmail.com") / "Default"
            ok_b.mkdir(parents=True, exist_ok=True)
            (ok_b / "Cookies").write_bytes(b"SQLite format 3\x00")

            self.assertFalse(gsv.compute_seal_status(root, "stagedonly@gmail.com")["permanently_sealed"])
            self.assertFalse(gsv.compute_seal_status(root, "revokedacc@gmail.com")["permanently_sealed"])
            self.assertTrue(gsv.compute_seal_status(root, "realsealed@gmail.com")["permanently_sealed"])

            seen_imports: list[tuple[str, list[str]]] = []
            def _fake_imp(_r, pool, **kw):
                ems = list(kw.get("emails") or [])
                seen_imports.append((pool, ems))
                self.assertTrue(kw.get("only_sealed"))
                self.assertFalse(kw.get("include_staged"))
                return {"ok": True, "pool": pool, "results": [{"slot": "s1", "email": ems[0], "ok": True, "state": "ok", "detail": "ok"}]}

            with mock.patch.object(PH, "import_sealed_gmails_to_pool", side_effect=_fake_imp):
                # Default scan (emails=None) -> strictly only real_sealed
                res_all = PH.onboard_gmails_to_google_platforms(root, platforms=["workbuddy", "gemini-web"])
                self.assertEqual(res_all["emails_count"], 1)
                self.assertEqual(seen_imports, [("workbuddy", ["realsealed@gmail.com"]), ("gemini-web", ["realsealed@gmail.com"])])

                # Explicit list containing staged + revoked + sealed -> still skips unsealed under default only_sealed=True!
                seen_imports.clear()
                res_exp = PH.onboard_gmails_to_google_platforms(
                    root,
                    emails=["staged_only@gmail.com", "revoked_acc@gmail.com", "real_sealed@gmail.com"],
                    platforms=["chatgpt-web"],
                    force_retry=True,
                )
                self.assertEqual(res_exp["emails_count"], 1)
                self.assertEqual(seen_imports, [("chatgpt-web", ["realsealed@gmail.com"])])

    def test_reject_agui_console_token_in_credential_saves(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "state").mkdir(parents=True, exist_ok=True)
            (root / "state/ui_auth.json").write_text(_json.dumps({"token": "custom-nonhex-console-secret-123456"}), encoding="utf-8")
            with self.assertRaises(ValueError):
                email_dir.save_email_credentials(root, {"email": "u1@gmail.com", "password": "agui-873e597341d3f423ae7288b399d0b887"})
            with self.assertRaises(ValueError):
                email_dir.save_email_credentials(root, {"email": "u1@gmail.com", "password": "custom-nonhex-console-secret-123456"})
            with self.assertRaises(ValueError):
                PH._persist_ui_account_credentials(root, "u1@gmail.com", {"password": "agui-873e597341d3f423ae7288b399d0b887"})
            res = email_dir.save_email_credentials(root, {"email": "u1@gmail.com", "password": "ValidAccountPass99!"})
            self.assertTrue(res["ok"])

    def test_tick_gmail_keepalive_does_not_starve_sealed_accounts(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            now_ts = int(time.time())
            (root / "state/gmail_sessions.json").parent.mkdir(parents=True, exist_ok=True)
            sess_doc = {}
            # 20 failing unsealed accounts recently attempted -> must NOT starve 2 due sealed accounts
            for i in range(20):
                em = f"abroken{i:02d}@gmail.com"
                slug = f"abroken{i:02d}"
                email_dir.save_email_credentials(root, {"email": em, "password": f"Pw{i}!pass"})
                sess_doc[em] = {
                    "canonical_email": em,
                    "slug": slug,
                    "status": "needs_manual_login",
                    "last_keepalive_at": 0,
                    "updated_at": now_ts - 60,
                }
            sealed_em1 = "zsealed1@gmail.com"
            sealed_em2 = "zsealed2@gmail.com"
            for sem, sslug, last_ka in ((sealed_em1, "zsealed1", now_ts - 3600), (sealed_em2, "zsealed2", now_ts - 5400)):
                email_dir.save_email_credentials(root, {"email": sem, "password": "SealedPass99!"})
                gdir = gsv.gmail_profile_dir(root, sem)
                (gdir / "Default").mkdir(parents=True, exist_ok=True)
                gsv.save_master_vault_cookies(
                    root,
                    sem,
                    [
                        {"name": "SID", "value": f"sid-{sslug}", "domain": ".google.com", "path": "/", "secure": True, "httpOnly": False, "expires": now_ts + 86400},
                        {"name": "__Secure-1PSID", "value": f"p1-{sslug}", "domain": ".google.com", "path": "/", "secure": True, "httpOnly": True, "expires": now_ts + 86400},
                    ],
                    source="pool:gmail",
                    proxy_port=17920 if sslug == "zsealed1" else 17921,
                    proxy_node="US-Test",
                    verified_ok=True,
                )
                sess_doc[sem] = {
                    "canonical_email": sem,
                    "slug": sslug,
                    "status": "logged_in",
                    "last_keepalive_at": last_ka,
                    "updated_at": last_ka,
                }
            (root / "state/gmail_sessions.json").write_text(_json.dumps(sess_doc), encoding="utf-8")
            (root / "state/gmail_keepalive_config.json").write_text(
                _json.dumps({"enabled": True, "interval_min": 30, "auto_harvest_thinkbook": False, "auto_onboard_platforms": False}),
                encoding="utf-8",
            )
            called = []
            def _fake_ka(_r, em, **_kw):
                called.append(em)
                return {"ok": True}
            with mock.patch.object(email_dir, "_chrome_available", return_value=True),                  mock.patch.object(email_dir, "keepalive_gmail_account", side_effect=_fake_ka):
                out = email_dir.tick_gmail_keepalive(root, force=False)
            self.assertEqual(called[:2], [sealed_em2, sealed_em1])
            self.assertEqual(out["logged_in"], 2)


    def test_tick_gmail_keepalive_skips_captcha_needs_manual_even_with_master_sid(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            now_ts = int(time.time())
            (root / "state/gmail_sessions.json").parent.mkdir(parents=True, exist_ok=True)
            bad_em = "bwm_captcha@gmail.com"
            email_dir.save_email_credentials(root, {"email": bad_em, "password": "Pw!99"})
            gsv.save_master_vault_cookies(
                root,
                bad_em,
                [{"name": "SID", "value": "sid-old", "domain": ".google.com", "path": "/", "expires": now_ts + 86400}],
                source="pool:gmail",
                proxy_port=17949,
                verified_ok=True,
            )
            # Mark last_verified_at AFTER master_state update, with CAPTCHA error
            (root / "state/gmail_sessions.json").write_text(
                _json.dumps({
                    bad_em: {
                        "canonical_email": bad_em,
                        "slug": "bwm_captcha",
                        "status": "needs_manual_login",
                        "needs_manual": True,
                        "last_error": "Google 登录受阻（需人机 CAPTCHA 验证）",
                        "last_keepalive_at": 0,
                        "last_verified_at": now_ts + 10,
                        "updated_at": 1000,
                    }
                }),
                encoding="utf-8",
            )
            (root / "state/gmail_keepalive_config.json").write_text(
                _json.dumps({"enabled": True, "interval_min": 30, "auto_harvest_thinkbook": False, "auto_onboard_platforms": False}),
                encoding="utf-8",
            )
            called = []
            with mock.patch.object(email_dir, "_chrome_available", return_value=True), \
                 mock.patch.object(email_dir, "keepalive_gmail_account", side_effect=lambda _r, em, **_k: called.append(em)):
                out = email_dir.tick_gmail_keepalive(root, force=False)
            self.assertEqual(called, [])
            self.assertEqual(out["checked"], 0)

    def test_keepalive_gmail_account_http_fast_check_skips_chrome_and_handles_revoked(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            now_ts = int(time.time())
            canon = "fasthttp@gmail.com"
            email_dir.save_email_credentials(root, {"email": canon, "password": "Pw!99"})
            gsv.save_master_vault_cookies(
                root,
                canon,
                [{"name": "SID", "value": "sid-fast", "domain": ".google.com", "path": "/", "expires": now_ts + 86400}],
                source="pool:gmail",
                proxy_port=17920,
                verified_ok=True,
            )
            # 1. Valid HTTP session -> does NOT call _fetch_via_gmail_web
            with mock.patch.object(gsv, "probe_google_session_via_http", return_value={"checked": True, "ok": True, "valid_session": True, "status": "valid"}), \
                 mock.patch.object(email_dir, "_fetch_via_gmail_web", side_effect=AssertionError("Chrome must not launch")):
                res = email_dir.keepalive_gmail_account(root, canon)
            self.assertTrue(res["ok"])
            self.assertEqual(res["login_method"], "http_list_accounts")

            # 2. Revoked HTTP session -> revokes vault & raises WITHOUT calling _fetch_via_gmail_web
            with mock.patch.object(gsv, "probe_google_session_via_http", return_value={"checked": True, "ok": False, "valid_session": False, "status": "revoked"}), \
                 mock.patch.object(email_dir, "_fetch_via_gmail_web", side_effect=AssertionError("Headless login must not launch on revoked session")):
                with self.assertRaises(RuntimeError):
                    email_dir.keepalive_gmail_account(root, canon)
            sm = json.loads(gsv.seal_manifest_path(root, canon).read_text(encoding="utf-8"))
            self.assertFalse(sm["last_verified_ok"])

    def test_account_steward_harvest_http_seal_and_auto_onboard(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            now_ts = int(time.time())
            (root / "state").mkdir(parents=True, exist_ok=True)
            staged_em = "steward_staged@gmail.com"
            harvested_em = "steward_chrome@gmail.com"
            captcha_em = "steward_captcha@gmail.com"

            email_dir.save_email_credentials(root, {"email": staged_em, "password": "Pw!1"})
            email_dir.save_email_credentials(root, {"email": captcha_em, "password": "Pw!2"})
            gsv.save_master_vault_cookies(
                root,
                staged_em,
                [{"name": "SID", "value": "sid-staged-1", "domain": ".google.com", "path": "/", "expires": now_ts + 86400}],
                source="pool:gmail",
                proxy_port=17934,
                verified_ok=False,
            )
            gsv.save_master_vault_cookies(
                root,
                captcha_em,
                [{"name": "SID", "value": "sid-cap-1", "domain": ".google.com", "path": "/", "expires": now_ts + 86400}],
                source="pool:gmail",
                proxy_port=17935,
                verified_ok=False,
            )
            (root / "state/gmail_sessions.json").write_text(
                _json.dumps({
                    staged_em: {
                        "canonical_email": staged_em,
                        "slug": "steward_staged",
                        "status": "needs_refresh",
                        "last_keepalive_at": 0,
                        "last_verified_at": 0,
                        "updated_at": 1000,
                    },
                    captcha_em: {
                        "canonical_email": captcha_em,
                        "slug": "steward_captcha",
                        "status": "needs_manual_login",
                        "needs_manual": True,
                        "last_error": "Google 登录受阻（需人机 CAPTCHA 验证）",
                        "last_keepalive_at": 0,
                        "last_verified_at": now_ts + 20,
                        "updated_at": 1000,
                    },
                }),
                encoding="utf-8",
            )
            cfg = email_dir.save_gmail_keepalive_config(
                root,
                {
                    "enabled": True,
                    "interval_min": 15,
                    "auto_harvest_thinkbook": False,
                    "auto_harvest_local_chrome": True,
                    "auto_seal_staged": True,
                    "auto_onboard_platforms": True,
                },
            )
            self.assertTrue(cfg["auto_harvest_local_chrome"])
            self.assertTrue(cfg["auto_seal_staged"])

            class _FakeHC:
                @staticmethod
                def extract_all_google_profiles(include_app_cookies=True, compact=True):
                    return {
                        "ok": True,
                        "accounts": [{
                            "browser": "chrome",
                            "profile": "Profile 1",
                            "email": harvested_em,
                            "google_cookies": [
                                {"name": "SID", "value": "sid-chr-1", "domain": ".google.com", "path": "/", "expires": now_ts + 86400},
                                {"name": "__Secure-1PSID", "value": "1p-chr-1", "domain": ".google.com", "path": "/", "expires": now_ts + 86400},
                            ],
                        }],
                    }

            def _fake_http(_r, em, **_kw):
                if em in (staged_em, harvested_em):
                    return {"checked": True, "ok": True, "valid_session": True, "status": "valid"}
                return {"checked": False, "ok": False, "valid_session": None, "status": "no_cookies"}

            onboard_calls = []
            def _fake_sched(_r, *, emails=None, trigger="auto", force_retry=False, **_kw):
                onboard_calls.append({"emails": list(emails or []), "trigger": trigger, "force_retry": force_retry})
                return {"ok": True, "skipped": False, "job": {"job_id": "ob-steward-1"}}

            logs: list[str] = []
            with (
                mock.patch.object(email_dir, "_import_local_host_companion", return_value=_FakeHC()),
                mock.patch.object(gsv, "probe_google_session_via_http", side_effect=_fake_http),
                mock.patch.object(gsv, "ensure_live_proxy_for_email", side_effect=lambda _r, em, **_k: {"proxy_port": 17934, "proxy_node": "n", "proxy_url": "http://127.0.0.1:17934"}),
                mock.patch.object(email_dir, "_chrome_available", return_value=False),
                mock.patch.object(email_dir.pools, "schedule_google_platform_onboarding", side_effect=_fake_sched),
                mock.patch.object(email_dir.tempfile, "gettempdir", return_value="/not_tmp_steward"),
            ):
                res = email_dir.tick_gmail_keepalive(root, force=False, log_fn=logs.append, options={"harvest_thinkbook": False})

            self.assertEqual(res["harvest_local_imported"], 1)
            self.assertEqual(res["http_promoted"], 2)
            self.assertTrue(res["onboard_scheduled"])
            self.assertEqual(res["onboard_job_id"], "ob-steward-1")
            self.assertEqual(len(onboard_calls), 1)
            self.assertIn(staged_em, onboard_calls[0]["emails"])
            self.assertIn(harvested_em, onboard_calls[0]["emails"])
            self.assertNotIn(captcha_em, onboard_calls[0]["emails"])
            seal_staged = gsv.compute_seal_status(root, staged_em, gmail_sess_record=email_dir._load_gmail_sessions(root).get(staged_em))
            self.assertEqual(seal_staged["seal_level"], "sealed")
            self.assertGreater(len(logs), 0)

            ov_sum = email_dir.get_steward_overview_summary(root)
            self.assertTrue(ov_sum["ok"])
            self.assertEqual(ov_sum["gmail_keepalive"]["sealed"], 2)

            with mock.patch.object(email_dir, "tick_gmail_keepalive", return_value={"ok": True, "sealed_total": 2, "gmail_total": 3, "http_promoted": 0, "harvest_imported": 0, "harvest_local_imported": 0, "checked": 0, "logged_in": 0}):
                s_job = email_dir.start_account_steward_job(root, {"force": True})["job"]
                for _ in range(40):
                    s_cur = email_dir.get_account_steward_job(s_job["job_id"])["job"]
                    if s_cur["status"] != "running":
                        break
                    time.sleep(0.02)
                self.assertEqual(s_cur["status"], "done")


    def test_7d_solidification_ledger_and_psidts_probe(self) -> None:
        import io
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            now_ts = int(time.time())
            c1 = "keep7d@gmail.com"
            c2 = "drop7d@gmail.com"
            for em, pt in ((c1, 17921), (c2, 17922)):
                gsv.save_master_vault_cookies(
                    root,
                    em,
                    [
                        {"name": "SID", "value": f"sid-{em}", "domain": ".google.com", "path": "/", "expires": now_ts + 86400},
                        {"name": "__Secure-1PSID", "value": f"p1-{em}", "domain": ".google.com", "path": "/", "expires": now_ts + 86400},
                        {"name": "__Secure-1PSIDTS", "value": f"ts-{em}", "domain": ".google.com", "path": "/", "expires": now_ts + 3600},
                    ],
                    source="pool:gmail",
                    proxy_port=pt,
                    verified_ok=True,
                )
                email_dir._save_gmail_session_record(root, em, {"slug": em.split("@")[0], "status": "logged_in", "last_verified_at": now_ts})

            # Verify ListAccounts probe forwards rotating __Secure-1PSIDTS cookie
            seen_cookies = []
            class _Resp(io.BytesIO):
                def __enter__(self): return self
                def __exit__(self, *a): return False
            class _Opener:
                def open(self, req, timeout=10.0):
                    seen_cookies.append(req.get_header("Cookie") or "")
                    body = f')]}}\x27\n["gaia.l.a.r",[["gaia.l.a",1,"U","{c1}","",1,1,0,null,1,"123"]]]'
                    return _Resp(body.encode("utf-8"))
            with mock.patch("urllib.request.build_opener", return_value=_Opener()):
                pr = gsv.probe_google_session_via_http(root, c1)
            self.assertTrue(pr["valid_session"])
            self.assertTrue(any("__Secure-1PSIDTS=ts-keep7d@gmail.com" in ck for ck in seen_cookies))

            # Now simulate c2 dropping from seal: 7-day ledger must remember both c1 & c2 and report c2 as dropped_7d!
            gsv.mark_vault_session_revoked(root, c2, "google_list_accounts:valid_session=0", force=True)
            listing = email_dir.list_email_directory(root, scope="all")
            gk = listing["summary"]["gmail_keepalive"]
            s7d = listing["summary"]["solidification_7d"]
            self.assertEqual(gk["sealed"], 1)
            self.assertEqual(s7d["sealed_7d_total"], 2)
            self.assertEqual(s7d["sealed_7d_active"], 1)
            self.assertEqual(s7d["dropped_7d_count"], 1)
            self.assertEqual(s7d["dropped_7d_emails"], [c2])

            by_em = {r["canonical_email"]: r for r in listing["emails"]}
            self.assertTrue(by_em[c2]["gmail_session"]["sealed_7d"])
            self.assertTrue(by_em[c2]["gmail_session"]["dropped_7d"])
            self.assertFalse(by_em[c1]["gmail_session"]["dropped_7d"])

            # Re-sealing c2 clears dropped_7d while preserving sealed_7d_total == 2
            gsv.save_master_vault_cookies(
                root,
                c2,
                [{"name": "SID", "value": "sid-renewed", "domain": ".google.com", "path": "/", "expires": now_ts + 86400}],
                source="pool:gmail",
                proxy_port=17922,
                verified_ok=True,
            )
            email_dir._save_gmail_session_record(root, c2, {"slug": "drop7d", "status": "logged_in", "last_verified_at": now_ts + 5})
            listing2 = email_dir.list_email_directory(root, scope="all")
            s7d2 = listing2["summary"]["solidification_7d"]
            self.assertEqual(s7d2["sealed_7d_total"], 2)
            self.assertEqual(s7d2["sealed_7d_active"], 2)
            self.assertEqual(s7d2["dropped_7d_count"], 0)


    def test_drop_investigation_auto_heal_standby_supplement_and_circuit_breaker(self) -> None:
        import pools_helper as PH
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            now_ts = int(time.time())
            dropped1 = "dropped_auto@gmail.com"
            dropped2 = "dropped_captcha@gmail.com"
            standby1 = "standby_staged@gmail.com"

            # Save credentials for dropped1 (pw+2FA) and dropped2 (pw only)
            email_dir.save_email_credentials(root, {"email": dropped1, "password": "Pw1!", "totp_secret": "JBSWY3DPEHPK3PXP"})
            email_dir.save_email_credentials(root, {"email": dropped2, "password": "Pw2!"})

            # Seed dropped1 & dropped2 as previously permanently sealed within 7d, then revoked
            for em, pt in ((dropped1, 17911), (dropped2, 17913)):
                gsv.save_master_vault_cookies(
                    root,
                    em,
                    [{"name": "SID", "value": f"sid-{em}", "domain": ".google.com", "path": "/", "expires": now_ts + 86400}],
                    source="pool:gmail",
                    proxy_port=pt,
                    proxy_node="🇯🇵AWS日本02" if pt == 17911 else "🇺🇸美国圣何塞07",
                    verified_ok=True,
                )
                email_dir._save_gmail_session_record(root, em, {"slug": em.split("@")[0], "status": "logged_in", "last_verified_at": now_ts - 3600})
                gsv.mark_vault_session_revoked(root, em, "google_list_accounts:valid_session=0", force=True)

            # Record OAuth risk state on dropped2 to verify oauth_risk_cascade classification
            PH._update_platform_onboard_record(root, dropped2, "workbuddy", {"ok": False, "state": "google_qr_verify", "slot": "cb-d2", "detail": "qr"})
            PH._update_platform_onboard_record(root, dropped2, "apinex", {"ok": False, "state": "google_qr_verify", "slot": "d2", "detail": "qr"})

            # Seed standby1 with staged cookies ready for zero-CAPTCHA HTTP promotion
            gsv.save_master_vault_cookies(
                root,
                standby1,
                [
                    {"name": "SID", "value": "sid-sb", "domain": ".google.com", "path": "/", "expires": now_ts + 86400},
                    {"name": "__Secure-1PSID", "value": "p1-sb", "domain": ".google.com", "path": "/", "expires": now_ts + 86400},
                ],
                source="thinkbook_harvest",
                proxy_port=17914,
                verified_ok=False,
            )

            rep = email_dir.build_drop_investigations_report(root, sync_alerts=False)
            self.assertEqual(rep["dropped_7d_count"], 2)
            by_em = {x["email"]: x for x in rep["active_investigations"]}
            self.assertEqual(by_em[dropped2]["root_cause_code"], "oauth_risk_cascade")

            # Run auto_heal_and_supplement_dropped_gmails:
            # - dropped1 succeeds password+2FA browser relogin
            # - dropped2 hits CAPTCHA challenge -> escalated to human investigation
            # - standby1 gets promoted via HTTP to replenish the remaining 1-account deficit!
            def _fake_keepalive(_r, em, **_kw):
                if em == dropped1:
                    gsv.save_master_vault_cookies(
                        root,
                        em,
                        [{"name": "SID", "value": "sid-healed", "domain": ".google.com", "path": "/", "expires": now_ts + 86400}],
                        source="pool:gmail",
                        proxy_port=17911,
                        verified_ok=True,
                    )
                    email_dir._save_gmail_session_record(root, em, {"slug": "dropped_auto", "status": "logged_in", "last_verified_at": now_ts})
                    return {"ok": True, "email": em, "logged_in": True, "login_method": "auto_password_totp"}
                raise RuntimeError("Google 登录受阻（需人机 CAPTCHA 验证）")

            def _fake_http_probe(_r, em, **_kw):
                if em == standby1:
                    return {"checked": True, "ok": True, "valid_session": True, "status": "valid"}
                return {"checked": True, "ok": False, "valid_session": False, "status": "revoked"}

            with mock.patch.object(email_dir, "keepalive_gmail_account", side_effect=_fake_keepalive),                  mock.patch.object(gsv, "probe_google_session_via_http", side_effect=_fake_http_probe):
                heal_res = email_dir.auto_heal_and_supplement_dropped_gmails(root, force=True, max_heal_attempts=3, max_standby_promotions=2)

            self.assertEqual(heal_res["auto_recovered"], [dropped1])
            self.assertEqual(heal_res["supplemented"], [standby1])
            self.assertEqual(heal_res["remaining_dropped_count"], 1)
            rem_inv = heal_res["report"]["active_investigations"][0]
            self.assertEqual(rem_inv["email"], dropped2)
            self.assertEqual(rem_inv["auto_heal_status"], "blocked_human_challenge")


    def test_human_coexistence_shadow_decouple_cred_rotation_and_geo_tz(self):
        from unittest import mock
        import google_sso_vault as gsv

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            now_ts = int(time.time())
            shared_em = "shared_chrome@gmail.com"
            blocked_em = "shadow_blocked@gmail.com"

            # 1. Dual-slot credential rotation: updating password & totp_secret auto-archives old values into password_alt & totp_secret_old
            email_dir.save_email_credentials(root, {
                "email": shared_em,
                "password": "OldPassword#111",
                "totp_secret": "JBSWY3DPEHPK3PXP",
            })
            email_dir.save_email_credentials(root, {
                "email": shared_em,
                "password": "NewPassword#222",
                "totp_secret": "KRSXG5CTMVRXEZLU",
            })
            email_dir.save_email_credentials(root, {
                "email": blocked_em,
                "password": "BlockedPassword#333",
            })
            rev = email_dir.reveal_email_secrets(root, shared_em)["secrets"]
            self.assertEqual(rev["password"], "NewPassword#222")
            self.assertEqual(rev["password_alt"], "OldPassword#111")
            self.assertEqual(rev["totp_secret"], "KRSXG5CTMVRXEZLU")
            self.assertEqual(rev["totp_secret_old"], "JBSWY3DPEHPK3PXP")

            # 2. Geo-aligned browser timezone & locale (no Asia/Shanghai leak on US/JP/SG proxies)
            with mock.patch.object(gsv, "_load_clash_port_node_map", return_value={17950: "🇺🇸美国洛杉矶专线", 17911: "🇯🇵日本东京专线"}):
                kw_us = email_dir._gmail_launch_kwargs(root / "p_us", proxy_url="http://127.0.0.1:17950", headless=True)
                kw_jp = email_dir._gmail_launch_kwargs(root / "p_jp", proxy_url="http://127.0.0.1:17911", headless=True)
                self.assertEqual(kw_us["timezone_id"], "America/Los_Angeles")
                self.assertEqual(kw_us["locale"], "en-US")
                self.assertEqual(kw_jp["timezone_id"], "Asia/Tokyo")

            # 3. Cloned local-browser SID is tagged shared_cloned_sid; Shadow Fork upgrades shared_em to independent_server_sid
            #    while preserving blocked_em's live cloned session untouched when shadow hits CAPTCHA!
            for em, pt, sid_val in ((shared_em, 17934, "cloned-laptop-sid-A"), (blocked_em, 17938, "cloned-laptop-sid-B")):
                gsv.save_master_vault_cookies(
                    root,
                    em,
                    [
                        {"name": "SID", "value": sid_val, "domain": ".google.com", "path": "/", "expires": now_ts + 86400},
                        {"name": "__Secure-1PSID", "value": "p1-" + sid_val, "domain": ".google.com", "path": "/", "expires": now_ts + 86400},
                    ],
                    source="batch_chrome:chrome/Profile 3",
                    proxy_port=pt,
                    proxy_node="🇸🇬AWS新加坡01",
                    verified_ok=True,
                )
                email_dir._save_gmail_session_record(root, em, {"slug": em.split("@")[0], "status": "logged_in", "last_verified_at": now_ts})

            s_before = gsv.compute_seal_status(root, shared_em, gmail_sess_record={"status": "logged_in"})
            self.assertEqual(s_before["session_isolation"], "shared_cloned_sid")
            orig_blocked_fp = gsv.compute_seal_status(root, blocked_em, gmail_sess_record={"status": "logged_in"})["sid_fingerprint"]

            def _fake_shadow_mint(_r, canon_em, **_kw):
                if canon_em == shared_em:
                    new_cks = [
                        {"name": "SID", "value": "independent-server-only-sid-Z99", "domain": ".google.com", "path": "/", "expires": now_ts + 86400 * 30},
                        {"name": "__Secure-1PSID", "value": "p1-indep-Z99", "domain": ".google.com", "path": "/", "expires": now_ts + 86400 * 30},
                    ]
                    gsv.save_master_vault_cookies(
                        root,
                        canon_em,
                        new_cks,
                        source="pool:shadow_fork_independent",
                        proxy_port=17934,
                        verified_ok=True,
                        replace_stale_google=True,
                    )
                    return {"ok": True, "cookies": new_cks, "sid_fingerprint": gsv.compute_sid_fingerprint(new_cks)}
                return {"ok": False, "error": "Google 登录受阻（需人机 CAPTCHA 验证）"}

            with mock.patch.object(email_dir, "_mint_independent_google_session_in_shadow", side_effect=_fake_shadow_mint):
                dec_out = email_dir.decouple_shared_google_sessions(root, max_accounts=5, force=True)

            self.assertEqual(dec_out["decoupled_count"], 1)
            self.assertEqual(dec_out["decoupled"][0]["email"], shared_em)
            self.assertEqual(len(dec_out["deferred_preserved_live"]), 1)

            s_after = gsv.compute_seal_status(root, shared_em, gmail_sess_record={"status": "logged_in"})
            self.assertEqual(s_after["session_isolation"], "independent_server_sid")
            self.assertNotEqual(s_after["sid_fingerprint"], s_before["sid_fingerprint"])
            self.assertEqual(s_after["imported_sid_fingerprint"], s_before["sid_fingerprint"])

            # Verify blocked_em's live cloned session remained 100% online & unharmed!
            s_blk_after = gsv.compute_seal_status(root, blocked_em, gmail_sess_record={"status": "logged_in"})
            self.assertTrue(s_blk_after["permanently_sealed"])
            self.assertEqual(s_blk_after["sid_fingerprint"], orig_blocked_fp)


if __name__ == "__main__":
    unittest.main()
