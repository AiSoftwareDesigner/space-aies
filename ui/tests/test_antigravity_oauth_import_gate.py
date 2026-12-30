from __future__ import annotations
import time

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

UI_DIR = Path(__file__).resolve().parent.parent
if str(UI_DIR) not in sys.path:
    sys.path.insert(0, str(UI_DIR))

import desktop_login_flow as dlf  # noqa: E402
import pools_helper as ph  # noqa: E402
import google_sso_vault as gsv  # noqa: E402


class TestAntigravityOAuthImportGate(unittest.TestCase):
    def _seed_vault_gmail(self, root: Path, email: str = "demo.agy@gmail.com") -> None:
        (root / "bots/antigravity").mkdir(parents=True, exist_ok=True)
        (root / "bots/antigravity/config.json").write_text(
            json.dumps({"accounts": []}), encoding="utf-8"
        )
        cookies = [
            {
                "name": "SID",
                "value": "dummy-sid-value",
                "domain": ".google.com",
                "path": "/",
                "httpOnly": True,
                "secure": True,
                "sameSite": "Lax",
            },
            {
                "name": "HSID",
                "value": "dummy-hsid-value",
                "domain": ".google.com",
                "path": "/",
                "httpOnly": True,
                "secure": False,
                "sameSite": "Lax",
            },
            {
                "name": "__Secure-1PSID",
                "value": "dummy-1psid-value",
                "domain": ".google.com",
                "path": "/",
                "httpOnly": True,
                "secure": True,
                "sameSite": "Lax",
            },
        ]
        mpath = gsv.master_state_path(root, email)
        mpath.parent.mkdir(parents=True, exist_ok=True)
        mpath.write_text(json.dumps({"cookies": cookies, "origins": []}), encoding="utf-8")

    def test_verify_online_false_routes_to_leishen_desktop_oauth_not_thinkbook(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._seed_vault_gmail(root)
            with (
                mock.patch.object(
                    ph,
                    "_run_antigravity_desktop_oauth_import",
                    return_value=(False, "captcha", "reCAPTCHA blocked on :98"),
                ) as m_dlf,
                mock.patch.object(
                    ph,
                    "_run_pool_slot_oauth_login",
                    side_effect=AssertionError("Antigravity import must never invoke legacy auto_add_and_seed/ThinkBook SSH"),
                ),
            ):
                res = ph.import_sealed_gmails_to_pool(
                    root,
                    "antigravity",
                    emails=["demo.agy@gmail.com"],
                    verify_online=False,
                    auto_login_gmail=False,
                    interactive_handoff=False,
                )
            self.assertEqual(m_dlf.call_count, 1)
            self.assertEqual(res["ok_count"], 0)
            self.assertEqual(res["failed_count"], 1)
            self.assertEqual(res["results"][0]["state"], "captcha")
            cfg = json.loads((root / "bots/antigravity/config.json").read_text(encoding="utf-8"))
            self.assertEqual(cfg["accounts"], [])
            self.assertFalse((root / "bots/antigravity/profiles/acct1_view").exists())
            self.assertFalse((root / "bots/antigravity/profiles/acct1.email").exists())

    def test_oauth_ok_without_refresh_token_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._seed_vault_gmail(root)
            with mock.patch.object(
                ph,
                "_run_antigravity_desktop_oauth_import",
                return_value=(True, "ok", "claimed ok without token"),
            ):
                res = ph.import_sealed_gmails_to_pool(
                    root,
                    "antigravity",
                    emails=["demo.agy@gmail.com"],
                    verify_online=False,
                    auto_login_gmail=False,
                    interactive_handoff=False,
                )
            self.assertEqual(res["ok_count"], 0)
            self.assertEqual(res["failed_count"], 1)
            self.assertEqual(res["results"][0]["state"], "missing_oauth_token")
            cfg = json.loads((root / "bots/antigravity/config.json").read_text(encoding="utf-8"))
            self.assertEqual(cfg["accounts"], [])

    def test_oauth_ok_with_valid_refresh_token_commits_account(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._seed_vault_gmail(root)

            def _write_token(r, slot, email, **kw):
                tp = r / "bots/antigravity/homes" / slot / ".gemini/antigravity-cli/antigravity-oauth-token"
                tp.parent.mkdir(parents=True, exist_ok=True)
                tp.write_text(
                    json.dumps({
                        "token": {
                            "access_token": "ya29.test-access",
                            "refresh_token": ("1//0g-" + "test-refresh-token-abcdefghijklmnopqrstuvwxyz"),
                            "token_type": "Bearer",
                        },
                        "id_token_email": email,
                        "oauth_client_key": "antigravity_enterprise",
                    }),
                    encoding="utf-8",
                )
                return True, "ok", "oauth token & cloudcode ok"

            with mock.patch.object(ph, "_run_antigravity_desktop_oauth_import", side_effect=_write_token):
                res = ph.import_sealed_gmails_to_pool(
                    root,
                    "antigravity",
                    emails=["demo.agy@gmail.com"],
                    verify_online=False,
                    auto_login_gmail=False,
                    interactive_handoff=False,
                )
            self.assertEqual(res["ok_count"], 1)
            self.assertEqual(res["failed_count"], 0)
            cfg = json.loads((root / "bots/antigravity/config.json").read_text(encoding="utf-8"))
            self.assertEqual(len(cfg["accounts"]), 1)
            self.assertEqual(cfg["accounts"][0]["email"], "demoagy@gmail.com")
            self.assertEqual(cfg["accounts"][0]["mode"], "home")

    def test_desktop_oauth_wrapper_streams_logs_triggers_handoff_and_verifies(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._seed_vault_gmail(root)
            fid = "flow-antigravity-acct1-test01"
            handoff_events = []
            logged = []

            def _fake_start(r, payload, *, pools_mod=None):
                self.assertEqual(payload["pool"], "antigravity")
                self.assertEqual(payload["platform"], "antigravity")
                self.assertEqual(payload["client_type"], "enterprise")
                with dlf._FLOW_LOCK:
                    dlf._FLOWS[fid] = {
                        "flow_id": fid,
                        "pool": "antigravity",
                        "account": payload["account"],
                        "email": payload["email"],
                        "platform": "antigravity",
                        "state": "needs_human",
                        "human_reason_code": "manual_login",
                        "human_banner": "Google 已退出账号，请在 :98 登录",
                        "verify_detail": "",
                        "error": "",
                        "oauth_status": "waiting_oauth",
                        "logs": ["[t] 启动 :98 Chrome 并打开 OAuth 授权页"],
                        "_torn_down": False,
                    }
                return {"ok": True, "flow": dlf._public_flow(dlf._FLOWS[fid])}

            def _fake_action(r, flow_id, body, *, pools_mod=None):
                if body.get("kind") == "verify_now":
                    tp = root / "bots/antigravity/homes/acct1/.gemini/antigravity-cli/antigravity-oauth-token"
                    tp.parent.mkdir(parents=True, exist_ok=True)
                    tp.write_text(json.dumps({"token": {"refresh_token": ("1//0g-" + "valid-rt-token-1234567890")}}), encoding="utf-8")
                    with dlf._FLOW_LOCK:
                        dlf._FLOWS[fid]["state"] = "verified"
                        dlf._FLOWS[fid]["verify_detail"] = "enterprise OAuth verified"
                        dlf._FLOWS[fid]["_torn_down"] = True
                    return {"ok": True, "flow": dlf._public_flow(dlf._FLOWS[fid])}
                return {"ok": True}

            try:
                with (
                    mock.patch.object(dlf, "start_login_flow", side_effect=_fake_start),
                    mock.patch.object(dlf, "action_login_flow", side_effect=_fake_action),
                    mock.patch.object(ph, "ensure_recovery_display"),
                ):
                    ph._SEALED_IMPORT_JOBS["job-test-handoff"] = {
                        "job_id": "job-test-handoff",
                        "status": "running",
                        "handoff_required": False,
                        "handoff_source": "",
                        "_root_dir": root,
                    }

                    def _on_hf(info):
                        handoff_events.append(dict(info))
                        j = ph._SEALED_IMPORT_JOBS["job-test-handoff"]
                        j["handoff_required"] = bool(info.get("waiting_human"))
                        if info.get("handoff_source") is not None:
                            j["handoff_source"] = str(info.get("handoff_source"))
                        if info.get("login_flow_id") is not None:
                            j["_active_login_flow_id"] = str(info.get("login_flow_id"))
                        if info.get("waiting_human") and info.get("handoff_phase") == "waiting_human":
                            ph.execute_import_sealed_gmails_handoff_action("job-test-handoff", {"kind": "complete"})

                    ok, st, det = ph._run_antigravity_desktop_oauth_import(
                        root,
                        "acct1",
                        "demo.agy@gmail.com",
                        interactive_handoff=True,
                        handoff_cb=_on_hf,
                        job_id="job-test-handoff",
                        log_fn=logged.append,
                    )
                self.assertTrue(ok)
                self.assertEqual(st, "ok")
                self.assertIn("verified", det)
                self.assertTrue(any(e.get("login_flow_id") == fid for e in handoff_events))
                self.assertTrue(any("启动 :98 Chrome" in x for x in logged))
            finally:
                with dlf._FLOW_LOCK:
                    dlf._FLOWS.pop(fid, None)
                ph._SEALED_IMPORT_JOBS.pop("job-test-handoff", None)


class TestWorkBuddyOAuthImportGate(unittest.TestCase):
    def _seed_vault_gmail(self, root: Path, email: str = "demo.wb@gmail.com") -> None:
        (root / "bots/workbuddy").mkdir(parents=True, exist_ok=True)
        (root / "bots/workbuddy/config.json").write_text(
            json.dumps({"accounts": []}), encoding="utf-8"
        )
        cookies = [
            {"name": "SID", "value": "dummy-sid", "domain": ".google.com", "path": "/", "httpOnly": True, "secure": True, "sameSite": "Lax"},
            {"name": "HSID", "value": "dummy-hsid", "domain": ".google.com", "path": "/", "httpOnly": True, "secure": False, "sameSite": "Lax"},
            {"name": "__Secure-1PSID", "value": "dummy-1psid", "domain": ".google.com", "path": "/", "httpOnly": True, "secure": True, "sameSite": "Lax"},
        ]
        mpath = gsv.master_state_path(root, email)
        mpath.parent.mkdir(parents=True, exist_ok=True)
        mpath.write_text(json.dumps({"cookies": cookies, "origins": []}), encoding="utf-8")

    def test_singleton_lock_without_token_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._seed_vault_gmail(root)
            with mock.patch.object(gsv, "_active_chrome_owns_profile", return_value=True):
                res = ph.import_sealed_gmails_to_pool(
                    root,
                    "workbuddy",
                    emails=["demo.wb@gmail.com"],
                    verify_online=False,
                    auto_login_gmail=False,
                    interactive_handoff=False,
                )
                ok_c, st_c, _ = ph._run_pool_slot_check(root, "workbuddy", "cb-demowb")
                ok_l, st_l, _ = ph._run_pool_slot_oauth_login(root, "workbuddy", "cb-demowb", "demo.wb@gmail.com")
            self.assertEqual(res["ok_count"], 0)
            self.assertEqual(res["results"][0]["state"], "profile_locked")
            self.assertFalse(ok_c)
            self.assertEqual(st_c, "profile_locked")
            self.assertFalse(ok_l)
            self.assertEqual(st_l, "profile_locked")
            cfg = json.loads((root / "bots/workbuddy/config.json").read_text(encoding="utf-8"))
            self.assertEqual(cfg["accounts"], [])

    def test_oauth_ok_without_workbuddy_token_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._seed_vault_gmail(root)
            with mock.patch.object(ph, "_run_pool_slot_oauth_login", return_value=(True, "ok", "claimed ok")):
                res = ph.import_sealed_gmails_to_pool(
                    root,
                    "workbuddy",
                    emails=["demo.wb@gmail.com"],
                    verify_online=False,
                    auto_login_gmail=False,
                    interactive_handoff=False,
                )
            self.assertEqual(res["ok_count"], 0)
            self.assertEqual(res["results"][0]["state"], "missing_token")
            cfg = json.loads((root / "bots/workbuddy/config.json").read_text(encoding="utf-8"))
            self.assertEqual(cfg["accounts"], [])

    def test_oauth_ok_with_valid_workbuddy_token_commits_account(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._seed_vault_gmail(root)

            def _write_wb_tok(r, pool, slot, email, **kw):
                tp = r / "bots/workbuddy/homes" / slot / "auth/workbuddy-desktop-ai.info"
                tp.parent.mkdir(parents=True, exist_ok=True)
                tp.write_text(
                    json.dumps({
                        "auth": {
                            "accessToken": "wb-access-token-placeholder-0123456789abcdef",
                            "refreshToken": "wb-refresh-token-placeholder-0123456789abcdef",
                        },
                        "account": {"email": email, "uid": "u-1"},
                    }),
                    encoding="utf-8",
                )
                return True, "ok", "wb oauth ok"

            with mock.patch.object(ph, "_run_pool_slot_oauth_login", side_effect=_write_wb_tok):
                res = ph.import_sealed_gmails_to_pool(
                    root,
                    "workbuddy",
                    emails=["demo.wb@gmail.com"],
                    verify_online=False,
                    auto_login_gmail=False,
                    interactive_handoff=False,
                )
            self.assertEqual(res["ok_count"], 1)
            cfg = json.loads((root / "bots/workbuddy/config.json").read_text(encoding="utf-8"))
            self.assertEqual(len(cfg["accounts"]), 1)
            self.assertEqual(cfg["accounts"][0]["email"], "demowb@gmail.com")

    def test_retry_uncommitted_slot_with_emails_and_slot_only_no_missing_email(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            email = "demosync01@gmail.com"
            self._seed_vault_gmail(root, email)

            # 1. Initial import fails -> defer_commit cleans up config.json & .email marker
            with mock.patch.object(ph, "_run_pool_slot_oauth_login", return_value=(False, "timeout", "timed out")):
                res1 = ph.import_sealed_gmails_to_pool(
                    root,
                    "workbuddy",
                    emails=[email],
                    verify_online=False,
                    auto_login_gmail=False,
                    interactive_handoff=False,
                )
            self.assertEqual(res1["ok_count"], 0)
            self.assertEqual(res1["results"][0]["slot"], "cb-demosync01")
            self.assertFalse((root / "bots/workbuddy/profiles/cb-demosync01.email").exists())
            cfg1 = json.loads((root / "bots/workbuddy/config.json").read_text(encoding="utf-8"))
            self.assertEqual(cfg1["accounts"], [])

            def _write_wb_tok(r, pool, slot, em_in, **kw):
                tp_tok = r / "bots/workbuddy/homes" / slot / "auth/workbuddy-desktop-ai.info"
                tp_tok.parent.mkdir(parents=True, exist_ok=True)
                tp_tok.write_text(
                    json.dumps({
                        "auth": {
                            "accessToken": "wb-access-token-placeholder-0123456789abcdef",
                            "refreshToken": "wb-refresh-token-placeholder-0123456789abcdef",
                        },
                        "account": {"email": em_in, "uid": "u-566"},
                    }),
                    encoding="utf-8",
                )
                return True, "ok", "wb oauth ok"

            # 2a. Retry passing ONLY slot (legacy/API caller) resolves email from Vault/Directory without missing_email
            with (
                mock.patch.object(ph, "_run_pool_slot_check", return_value=(False, "missing_token", "missing")),
                mock.patch.object(ph, "_run_pool_slot_oauth_login", side_effect=_write_wb_tok),
            ):
                res2 = ph.import_sealed_gmails_to_pool(
                    root,
                    "workbuddy",
                    accounts=["cb-demosync01"],
                    verify_online=False,
                    auto_login_gmail=False,
                    interactive_handoff=False,
                )
            self.assertEqual(res2["ok_count"], 1)
            self.assertEqual(res2["results"][0]["state"], "ok")
            self.assertEqual(res2["results"][0]["email"], email)

            # 2b. Reset config/token and verify retry passing BOTH slot + explicit email (even unsealed/unlisted) works
            (root / "bots/workbuddy/config.json").write_text(json.dumps({"accounts": []}), encoding="utf-8")
            (root / "bots/workbuddy/homes/cb-demosync01/auth/workbuddy-desktop-ai.info").unlink()
            unlisted = "demoretry01@gmail.com"
            self._seed_vault_gmail(root, unlisted)
            with (
                mock.patch.object(ph, "_run_pool_slot_check", return_value=(False, "missing_token", "missing")),
                mock.patch.object(ph, "_run_pool_slot_oauth_login", side_effect=_write_wb_tok),
            ):
                res3 = ph.import_sealed_gmails_to_pool(
                    root,
                    "workbuddy",
                    accounts=["cb-demoretry01"],
                    emails=[unlisted],
                    verify_online=False,
                    auto_login_gmail=False,
                    interactive_handoff=False,
                )
            self.assertEqual(res3["ok_count"], 1)
            self.assertEqual(res3["results"][0]["state"], "ok")
            self.assertEqual(res3["results"][0]["email"], unlisted)




class TestConfigPreservationAndSameEmailDedupe(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_upsert_pool_config_account_locked_never_clobbers_concurrent_entries(self) -> None:
        cfg_p = self.root / "bots/antigravity/config.json"
        ph.atomic_save_json(cfg_p, {
            "accounts": [
                {"name": "acct1", "email": "first@gmail.com", "enabled": True, "mode": "home"},
                {"name": "acct37", "email": "demoimport01@gmail.com", "enabled": True, "mode": "home"},
            ]
        })
        ph._upsert_pool_config_account_locked(
            cfg_p,
            {"name": "demowb01", "email": "demowb01@gmail.com", "enabled": True, "mode": "home"},
            canon_email="demowb01@gmail.com",
        )
        saved = ph.load_json(cfg_p, {})
        names = [a["name"] for a in saved.get("accounts") or []]
        self.assertEqual(names, ["acct1", "acct37", "demowb01"])

    def test_import_sealed_gmails_skips_existing_persisted_same_email_even_under_quota(self) -> None:
        # Prepare a sealed Gmail in vault
        em = "demoimport01@gmail.com"
        vdir = ph.gsv.vault_account_dir(self.root, em)
        vdir.mkdir(parents=True, exist_ok=True)
        now = int(time.time())
        cks = [
            {"name": "SID", "value": "sid_1", "domain": ".google.com", "path": "/", "expires": now + 86400 * 90},
            {"name": "__Secure-1PSID", "value": "psid_1", "domain": ".google.com", "path": "/", "expires": now + 86400 * 90},
            {"name": "__Secure-3PSID", "value": "3psid_1", "domain": ".google.com", "path": "/", "expires": now + 86400 * 90},
            {"name": "LSID", "value": "lsid_1", "domain": "accounts.google.com", "path": "/", "expires": now + 86400 * 90},
        ]
        ph.gsv.save_master_vault_cookies(self.root, em, cks, source="test", verified_ok=True)
        (ph.gsv.v10_bundle_dir(self.root, em) / "Default").mkdir(parents=True, exist_ok=True)
        ph.atomic_save_json(self.root / "state/email_gmail_sessions.json", {
            "sessions": {
                em: {"status": "logged_in", "seal_level": "sealed", "permanently_sealed": True, "last_verified_at": now}
            }
        })
        ph.atomic_save_json(self.root / "state/google_sso_proxy_map.json", {
            "bindings": {em: {"proxy_port": 17948, "proxy_node": "US-01"}}
        })

        # Existing Antigravity slot acct37 with valid refresh_token in 'quota' state (temporarily rate-limited, NOT logged out)
        ph.atomic_save_json(self.root / "bots/antigravity/config.json", {
            "accounts": [{"name": "acct37", "email": em, "enabled": True, "mode": "home"}]
        })
        tok_p = self.root / "bots/antigravity/homes/acct37/.gemini/antigravity-cli/antigravity-oauth-token"
        tok_p.parent.mkdir(parents=True, exist_ok=True)
        ph.atomic_save_json(tok_p, {"id_token_email": em, "token": {"access_token": "ya29.test", "refresh_token": "1//rt_valid"}})
        ph.atomic_save_json(self.root / "bots/antigravity/state/accounts-status.json", {
            "accounts": {"acct37": {"state": "quota", "detail": "Weekly limit reached"}}
        })
        ph.atomic_save_json(self.root / "bots/antigravity/state/account-capabilities.json", {
            "accounts": {"acct37": {"email": em, "subscription_tier": "g1-pro-tier", "account_ineligible": False}}
        })

        with mock.patch.object(ph, "_run_antigravity_desktop_oauth_import") as m_oauth:
            res = ph.import_sealed_gmails_to_pool(self.root, "antigravity", emails=[em], only_sealed=True)
            m_oauth.assert_not_called()
        self.assertEqual(res["ok_count"], 1)
        self.assertTrue(res["results"][0].get("skipped_existing"))
        self.assertEqual(res["results"][0]["slot"], "acct37")

    def test_onboard_skips_already_persisted_same_email_and_unsealed(self) -> None:
        sealed_em = "demowb01@gmail.com"
        unsealed_em = "notsealed999@gmail.com"
        now = int(time.time())
        cks = [
            {"name": "SID", "value": "sid_h", "domain": ".google.com", "path": "/", "expires": now + 86400 * 90},
            {"name": "__Secure-1PSID", "value": "psid_h", "domain": ".google.com", "path": "/", "expires": now + 86400 * 90},
            {"name": "__Secure-3PSID", "value": "3psid_h", "domain": ".google.com", "path": "/", "expires": now + 86400 * 90},
            {"name": "LSID", "value": "lsid_h", "domain": "accounts.google.com", "path": "/", "expires": now + 86400 * 90},
        ]
        ph.gsv.save_master_vault_cookies(self.root, sealed_em, cks, source="test", verified_ok=True)
        bdef = ph.gsv.v10_bundle_dir(self.root, sealed_em) / "Default"
        bdef.mkdir(parents=True, exist_ok=True)
        ph.gsv._write_v10_sqlite_fallback(ph.gsv.v10_bundle_dir(self.root, sealed_em), cks)
        ph.atomic_save_json(self.root / "state/google_sso_proxy_map.json", {
            "bindings": {sealed_em: {"proxy_port": 17949, "proxy_node": "US-02"}}
        })
        ph.atomic_save_json(self.root / "state/email_gmail_sessions.json", {
            "sessions": {
                sealed_em: {"status": "logged_in", "seal_level": "sealed", "permanently_sealed": True, "last_verified_at": now},
                unsealed_em: {"status": "needs_refresh", "seal_level": "unsealed", "permanently_sealed": False},
            }
        })
        ph.atomic_save_json(self.root / "state/ui_credentials.json", {
            "accounts": {
                sealed_em: {"email": sealed_em, "password": "RealPassword123!"},
                unsealed_em: {"email": unsealed_em, "password": "RealPassword456!"},
            }
        })

        # WorkBuddy already has persisted token for demowb01 (in cooldown state)
        wb_info = self.root / "bots/workbuddy/homes/cb-demowb01/auth/workbuddy-desktop-ai.info"
        wb_info.parent.mkdir(parents=True, exist_ok=True)
        wb_info.write_text(json.dumps({"auth": {"accessToken": "at_wb_" + "x" * 60, "refreshToken": "rt_wb"}, "user": {"email": sealed_em}}), encoding="utf-8")
        ph.atomic_save_json(self.root / "bots/workbuddy/config.json", {
            "accounts": [{"name": "cb-demowb01", "email": sealed_em, "enabled": True, "mode": "home"}]
        })
        ph.atomic_save_json(self.root / "bots/workbuddy/state/accounts-status.json", {
            "accounts": {"cb-demowb01": {"state": "cooldown", "detail": "rate limited"}}
        })

        with mock.patch.object(ph, "import_sealed_gmails_to_pool") as m_imp:
            res = ph.onboard_gmails_to_google_platforms(
                self.root,
                emails=[sealed_em, unsealed_em],
                platforms=["workbuddy"],
                only_sealed=True,
                include_staged=False,
            )
            m_imp.assert_not_called()
        self.assertEqual(res["emails_count"], 1)
        self.assertEqual(res["ok_count"], 1)
        self.assertEqual(res["results"][0]["slot"], "cb-demowb01")


class TestProfileLockReclaimAndJobErrorFormatting(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "bots/antigravity").mkdir(parents=True, exist_ok=True)
        (self.root / "bots/antigravity/config.json").write_text(json.dumps({"accounts": []}), encoding="utf-8")

    def tearDown(self) -> None:
        dlf._reset_flows_for_tests()
        with ph._OPEN_DESKTOP_LOCK:
            ph._OPEN_DESKTOP_SESSIONS.clear()
        self._tmp.cleanup()

    def _seed_sealed_gmail(self, email: str = "demoimport02@gmail.com") -> None:
        cookies = [
            {"name": "SID", "value": "dummy-sid", "domain": ".google.com", "path": "/", "httpOnly": True, "secure": True, "sameSite": "Lax"},
            {"name": "HSID", "value": "dummy-hsid", "domain": ".google.com", "path": "/", "httpOnly": True, "secure": False, "sameSite": "Lax"},
            {"name": "__Secure-1PSID", "value": "dummy-1psid", "domain": ".google.com", "path": "/", "httpOnly": True, "secure": True, "sameSite": "Lax"},
        ]
        mpath = gsv.master_state_path(self.root, email)
        mpath.parent.mkdir(parents=True, exist_ok=True)
        mpath.write_text(json.dumps({"cookies": cookies, "origins": []}), encoding="utf-8")

    def test_orphaned_chrome_on_agy_view_is_auto_reclaimed_when_missing_token(self) -> None:
        email = "demoimport02@gmail.com"
        self._seed_sealed_gmail(email)
        pdir = self.root / "bots/antigravity/profiles/demoimport02_view"
        pdir.mkdir(parents=True, exist_ok=True)
        (pdir / "SingletonLock").symlink_to("control-node-01-428328")

        locked = [True]

        def _fake_owns(pd: Path) -> bool:
            return locked[0] and Path(pd) == pdir

        def _fake_find_pids(pd: Path, **_kw) -> list[int]:
            return [428328] if locked[0] and Path(pd) == pdir else []

        def _fake_term(pd: Path, **_kw) -> list[int]:
            if Path(pd) == pdir:
                locked[0] = False
                return [428328]
            return []

        def _write_token(r, slot, em_in, **kw):
            tp = r / "bots/antigravity/homes" / slot / ".gemini/antigravity-cli/antigravity-oauth-token"
            tp.parent.mkdir(parents=True, exist_ok=True)
            tp.write_text(
                json.dumps({
                    "token": {"access_token": "ya29.test", "refresh_token": ("1//0g-" + "test-refresh-token-1234567890")},
                    "id_token_email": em_in,
                    "oauth_client_key": "antigravity_enterprise",
                }),
                encoding="utf-8",
            )
            return True, "ok", "oauth ok"

        with (
            mock.patch.object(gsv, "_active_chrome_owns_profile", side_effect=_fake_owns),
            mock.patch.object(gsv, "find_chrome_pids_owning_profile", side_effect=_fake_find_pids),
            mock.patch.object(gsv, "terminate_chrome_owning_profile", side_effect=_fake_term) as m_term,
            mock.patch.object(ph, "_run_antigravity_desktop_oauth_import", side_effect=_write_token),
        ):
            res = ph.import_sealed_gmails_to_pool(
                self.root,
                "antigravity",
                emails=[email],
                verify_online=False,
                auto_login_gmail=False,
                interactive_handoff=False,
            )

        self.assertEqual(m_term.call_count, 1)
        self.assertEqual(res["ok_count"], 1)
        self.assertEqual(res["failed_count"], 0)
        self.assertFalse((pdir / "SingletonLock").is_symlink())

    def test_viewer_chrome_closed_while_active_login_flow_protects_profile(self) -> None:
        pdir = self.root / "bots/antigravity/profiles/demoimport02_view"
        pdir.mkdir(parents=True, exist_ok=True)
        viewer_proc = mock.Mock()
        viewer_proc.poll.return_value = None
        with ph._OPEN_DESKTOP_LOCK:
            ph._OPEN_DESKTOP_SESSIONS["open-agy-viewer"] = {
                "session_id": "open-agy-viewer",
                "pool": "antigravity",
                "account": "demoimport02",
                "cloned_readonly": False,
                "source_profile_dir": str(pdir),
                "launch_profile_dir": str(pdir),
                "_proc": viewer_proc,
            }
        with mock.patch.object(gsv, "find_chrome_pids_owning_profile", return_value=[]):
            reclaimed = ph._reclaim_non_daemon_oauth_profile_chrome(self.root, "antigravity", "demoimport02", pdir, reclaim_viewer=True)
        self.assertTrue(reclaimed)
        viewer_proc.terminate.assert_called_once()
        with ph._OPEN_DESKTOP_LOCK:
            self.assertNotIn("open-agy-viewer", ph._OPEN_DESKTOP_SESSIONS)

        # Now simulate an active desktop_login_flow that already owns a running session
        flow_proc = mock.Mock()
        flow_proc.poll.return_value = None
        with ph._OPEN_DESKTOP_LOCK:
            ph._OPEN_DESKTOP_SESSIONS["open-agy-live-flow"] = {
                "session_id": "open-agy-live-flow",
                "pool": "antigravity",
                "account": "demoimport02",
                "login_flow_id": "flow-agy-live",
                "cloned_readonly": False,
                "source_profile_dir": str(pdir),
                "launch_profile_dir": str(pdir),
                "_proc": flow_proc,
            }
        with dlf._FLOW_LOCK:
            dlf._FLOWS["flow-agy-live"] = {
                "flow_id": "flow-agy-live",
                "pool": "antigravity",
                "account": "demoimport02",
                "state": "needs_human",
                "session_id": "open-agy-live-flow",
                "pid": 54321,
                "profile_dir": str(pdir),
                "_torn_down": False,
            }
        with mock.patch.object(gsv, "find_chrome_pids_owning_profile", return_value=[54321]):
            reclaimed_live = ph._reclaim_non_daemon_oauth_profile_chrome(self.root, "antigravity", "demoimport02", pdir, reclaim_viewer=True)
        self.assertFalse(reclaimed_live)
        flow_proc.terminate.assert_not_called()

    def test_err_agg_dedups_slot_prefix_and_cancel_all_active_jobs_closes_sessions(self) -> None:
        fake_res = {
            "ok_count": 0,
            "failed_count": 1,
            "processed_count": 1,
            "results": [{
                "slot": "demoimport02",
                "email": "demoimport02@gmail.com",
                "ok": False,
                "state": "profile_locked",
                "detail": "demoimport02: 浏览器窗口正在占用配置目录，且缺少有效 antigravity OAuth 凭据",
            }],
        }
        with mock.patch.object(ph, "import_sealed_gmails_to_pool", return_value=fake_res):
            started = ph.start_import_sealed_gmails_job(self.root, "antigravity", {"emails": ["demoimport02@gmail.com"]})
            jid = started["job"]["job_id"]
            deadline = time.time() + 5.0
            snap = started["job"]
            while time.time() < deadline:
                snap = ph.get_import_sealed_gmails_job(jid)["job"]
                if snap.get("status") != "running":
                    break
                time.sleep(0.05)
        self.assertEqual(snap["status"], "done")
        self.assertEqual(snap["error"], "demoimport02: 浏览器窗口正在占用配置目录，且缺少有效 antigravity OAuth 凭据")
        self.assertNotIn("demoimport02: demoimport02:", snap["error"])

        # Test cancel_all_active_jobs tears down open sessions & login flows
        pdir = self.root / "bots/antigravity/profiles/demoimport02_view"
        pdir.mkdir(parents=True, exist_ok=True)
        proc_v = mock.Mock()
        proc_v.poll.return_value = None
        proc_f = mock.Mock()
        proc_f.poll.return_value = None
        with ph._OPEN_DESKTOP_LOCK:
            ph._OPEN_DESKTOP_SESSIONS["sess-viewer"] = {
                "session_id": "sess-viewer",
                "pool": "antigravity",
                "account": "acct_v",
                "cloned_readonly": False,
                "launch_profile_dir": str(pdir),
                "_proc": proc_v,
            }
            ph._OPEN_DESKTOP_SESSIONS["sess-flow"] = {
                "session_id": "sess-flow",
                "pool": "antigravity",
                "account": "demoimport02",
                "cloned_readonly": False,
                "launch_profile_dir": str(pdir),
                "_proc": proc_f,
            }
        with dlf._FLOW_LOCK:
            dlf._FLOWS["flow-shutdown"] = {
                "flow_id": "flow-shutdown",
                "pool": "antigravity",
                "account": "demoimport02",
                "state": "needs_human",
                "session_id": "sess-flow",
                "profile_dir": str(pdir),
                "logs": [],
                "_cancel_event": dlf.threading.Event(),
                "_verify_now_event": dlf.threading.Event(),
                "_torn_down": False,
            }
        counts = ph.cancel_all_active_jobs(self.root)
        self.assertEqual(counts["desktop_flows"], 1)
        self.assertEqual(counts["desktop_sessions"], 1)
        proc_f.terminate.assert_called_once()
        proc_v.terminate.assert_called_once()
        self.assertEqual(dlf._FLOWS["flow-shutdown"]["state"], "cancelled")


if __name__ == "__main__":
    unittest.main()
