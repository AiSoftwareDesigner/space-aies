import hashlib
import json
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
for p in (str(ROOT / "ui"), str(ROOT / "bots/shared")):
    if p not in sys.path:
        sys.path.insert(0, p)

from Crypto.Cipher import AES  # type: ignore
from Crypto.Protocol.KDF import PBKDF2  # type: ignore

import google_sso_vault as GSV


def _make_chromium_db(db_path: Path, rows: list[tuple[str, str, str, bytes | None, int]], *, meta_v: int = 24) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(db_path))
    try:
        con.execute("CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT)")
        con.execute("INSERT INTO meta(key, value) VALUES('version', ?)", (str(meta_v),))
        con.execute(
            "CREATE TABLE cookies("
            "host_key TEXT, name TEXT, value TEXT, encrypted_value BLOB, path TEXT, "
            "expires_utc INTEGER, is_secure INTEGER, is_httponly INTEGER, samesite INTEGER)"
        )
        for host, name, val, enc, exp_utc in rows:
            con.execute(
                "INSERT INTO cookies VALUES(?,?,?,?,?,?,?,?,?)",
                (host, name, val, enc or b"", "/", exp_utc, 1, 1, 1),
            )
        con.commit()
    finally:
        con.close()


def _encrypt_cookie(host: str, plain: str, *, password: bytes = b"peanuts", prefix: bytes = b"v10", meta_v: int = 24) -> bytes:
    key = PBKDF2(password, b"saltysalt", 16, 1)
    body = (hashlib.sha256(host.encode("utf-8")).digest() if meta_v >= 24 else b"") + plain.encode("utf-8")
    pad = 16 - (len(body) % 16)
    padded = body + bytes([pad] * pad)
    ct = AES.new(key, AES.MODE_CBC, b" " * 16).encrypt(padded)
    return prefix + ct


class TestGoogleSSOVault(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.root = Path(self._td.name)

    def tearDown(self):
        self._td.cleanup()

    def test_v10_and_v11_decryption_and_anon_shell_detection(self):
        fut_utc = int((time.time() + 86400 * 30 + GSV.EPOCH_OFFSET) * 1e6)
        v10_sid = _encrypt_cookie(".google.com", "sid_secret_123", password=b"peanuts", prefix=b"v10")
        v11_1psid = _encrypt_cookie(".google.com", "1psid_secret_456", password=b"mock-keyring-secret", prefix=b"v11")
        v10_reg = _encrypt_cookie(".google.com.sg", "reg_sid_789", password=b"peanuts", prefix=b"v10")
        v10_nid = _encrypt_cookie(".google.com", "nid_anon_only", password=b"peanuts", prefix=b"v10")

        prof = self.root / "bots/gemini-web/profiles/acct1"
        _make_chromium_db(
            prof / "Default/Cookies",
            [
                (".google.com", "SID", "", v10_sid, fut_utc),
                (".google.com", "__Secure-1PSID", "", v11_1psid, fut_utc),
                (".google.com.sg", "SID", "", v10_reg, fut_utc),
            ],
        )
        # Mock secretstorage key discovery via _chromium_decrypt_keys
        with mock.patch.object(
            GSV,
            "_chromium_decrypt_keys",
            return_value=[
                PBKDF2(b"mock-keyring-secret", b"saltysalt", 16, 1),
                PBKDF2(b"peanuts", b"saltysalt", 16, 1),
            ],
        ):
            cookies, stats = GSV.extract_cookies_from_sqlite_db(prof, domain_filter=GSV.is_google_domain)
        self.assertEqual(stats["decrypted"], 3)
        self.assertEqual(stats["prefixes"], ["v10", "v11"])
        self.assertTrue(GSV.profile_has_valid_google_auth(prof))
        by_key = {(c["name"], c["domain"]): c["value"] for c in cookies}
        self.assertEqual(by_key[("SID", ".google.com")], "sid_secret_123")
        self.assertEqual(by_key[("__Secure-1PSID", ".google.com")], "1psid_secret_456")
        self.assertEqual(by_key[("SID", ".google.com.sg")], "reg_sid_789")

        # Anonymous shell DB (only NID) MUST NOT count as valid Google auth & SHOULD be quarantined
        shell = self.root / "bots/gemini-web/profiles/acct2"
        _make_chromium_db(shell / "Default/Cookies", [(".google.com", "NID", "", v10_nid, fut_utc)])
        (self.root / "bots/gemini-web/profiles/acct2.chrome").write_text("Default\n", encoding="utf-8")
        self.assertFalse(GSV.profile_has_valid_google_auth(shell))
        qres = GSV.quarantine_anonymous_shells(self.root, pools=("gemini-web",))
        self.assertEqual(qres["cleaned_count"], 1)
        self.assertFalse((shell / "Default/Cookies").exists())
        self.assertFalse((self.root / "bots/gemini-web/profiles/acct2.chrome").exists())

        # ChatGPT shell with anon Google NID + valid OpenAI next-auth token must NOT be deleted!
        cg_shell = self.root / "bots/chatgpt-web/profiles/acct2"
        v10_oai = _encrypt_cookie("chatgpt.com", "tok_live_abc", password=b"peanuts", prefix=b"v10")
        _make_chromium_db(
            cg_shell / "Default/Cookies",
            [
                (".google.com", "NID", "", v10_nid, fut_utc),
                ("chatgpt.com", "__Secure-next-auth.session-token", "", v10_oai, fut_utc),
            ],
        )
        qres2 = GSV.quarantine_anonymous_shells(self.root, pools=("chatgpt-web",))
        self.assertEqual(qres2["cleaned_count"], 0)
        self.assertTrue((cg_shell / "Default/Cookies").is_file())

    def test_pinned_proxy_and_bidirectional_vault_fanout(self):
        manifest = self.root / "manifest.json"
        manifest.write_text(
            json.dumps({
                "accounts": {
                    "alice01": {"slug": "alice01", "email": "alice.01@gmail.com", "proxy_port": 17903, "proxy_node": "SG-01"},
                }
            }),
            encoding="utf-8",
        )
        # Reuses manifest proxy port for normalized Gmail address
        p_alice = GSV.resolve_pinned_proxy(
            self.root, "Alice01+tag@gmail.com", vault_manifest_path=manifest, available_ports=[17903, 17920, 17921]
        )
        self.assertEqual(p_alice["proxy_port"], 17903)
        self.assertEqual(p_alice["proxy_url"], "http://127.0.0.1:17903")

        # Auto-assigns unique Clash port avoiding manifest + pinned
        p_bob = GSV.resolve_pinned_proxy(
            self.root, "bob99@gmail.com", vault_manifest_path=manifest, available_ports=[17903, 17920]
        )
        self.assertEqual(p_bob["proxy_port"], 17920)
        self.assertEqual(p_bob["source"], "clash_slot_auto")

        # Prepare web bot configs for bidirectional fanout + preserve chatgpt token
        for pool in ("gemini-web", "google-web", "chatgpt-web", "deepseek-web"):
            cpath = self.root / "bots" / pool / "config.json"
            cpath.parent.mkdir(parents=True, exist_ok=True)
            cpath.write_text(
                json.dumps({"accounts": [{"name": "acct1", "email": "bob99@gmail.com", "enabled": True}]}),
                encoding="utf-8",
            )
        cg_prof = self.root / "bots/chatgpt-web/profiles/acct1"
        cg_prof.mkdir(parents=True, exist_ok=True)
        fut = int(time.time() + 86400 * 90)
        (cg_prof / "storage_state.json").write_text(
            json.dumps({
                "cookies": [
                    {
                        "name": "__Secure-next-auth.session-token",
                        "value": "keep_me_alive",
                        "domain": "chatgpt.com",
                        "path": "/",
                        "secure": True,
                        "httpOnly": True,
                        "sameSite": "Lax",
                        "expires": fut,
                    }
                ],
                "origins": [],
            }),
            encoding="utf-8",
        )
        # Mock vault manifest global during fanout proxy resolve
        with mock.patch.dict("os.environ", {"AIGC_VAULT_MANIFEST": str(manifest)}):
            res = GSV.record_google_sso_success(
                self.root,
                "bob99@gmail.com",
                source_pool="gmail",
                cookies=[
                    {"name": "SID", "value": "bob_sid", "domain": ".google.com", "path": "/", "secure": True, "httpOnly": False, "sameSite": "Lax", "expires": fut},
                    {"name": "__Secure-1PSID", "value": "bob_1psid", "domain": ".google.com", "path": "/", "secure": True, "httpOnly": True, "sameSite": "None", "expires": fut},
                ],
                verified_ok=True,
                propagate=True,
                flush_sqlite=False,
            )
        self.assertTrue(res["ok"])
        synced_pools = {row["pool"] for row in res["fanout"]["synced"]}
        self.assertEqual(synced_pools, {"gemini-web", "google-web", "chatgpt-web", "deepseek-web"})

        # Verify chatgpt-web preserved next-auth cookie AND received Google SID
        cg_st = json.loads((cg_prof / "storage_state.json").read_text(encoding="utf-8"))
        cg_names = {c["name"] for c in cg_st["cookies"]}
        self.assertIn("__Secure-next-auth.session-token", cg_names)
        self.assertIn("SID", cg_names)
        self.assertIn("__Secure-1PSID", cg_names)

        # Verify config.json received pinned proxy_port 17920
        gm_cfg = json.loads((self.root / "bots/gemini-web/config.json").read_text(encoding="utf-8"))
        self.assertEqual(gm_cfg["accounts"][0]["proxy_port"], 17920)

        # Verify 4-factor Permanence Seal
        seal = GSV.compute_seal_status(self.root, "bob99@gmail.com", gmail_sess_record={"status": "logged_in"})
        self.assertTrue(seal["permanently_sealed"])
        self.assertEqual(seal["seal_level"], "sealed")
        self.assertEqual(seal["seal_label"], "已永久固化")
        self.assertEqual(seal["pinned_proxy_port"], 17920)
        self.assertEqual(len(seal["propagated_pools"]), 4)



    def test_v10_bundle_snapshot_and_restore_preserves_app_cookies(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "state/email_web_profiles/gmail/demov10"
            (src / "Default/Network").mkdir(parents=True, exist_ok=True)
            (src / "Default/Cache").mkdir(parents=True, exist_ok=True)
            (src / "Default/Cache/big.bin").write_bytes(b"Z" * 1024)
            (src / "Local State").write_text('{"os_crypt":{}}', encoding="utf-8")
            (src / "Default/Web Data").write_bytes(b"webdata")
            (src / "Default/Account Web Data").write_bytes(b"acctwebdata")
            GSV._write_v10_sqlite_fallback(src, [
                {"name": "SID", "value": "sid-v10-1", "domain": ".google.com", "path": "/", "expires": int(time.time()) + 86400, "httpOnly": True, "secure": True, "sameSite": "Lax"}
            ])
            snap = GSV.snapshot_v10_profile_bundle(root, "demo.v10@gmail.com", src)
            self.assertTrue(snap["ok"])
            bdir = GSV.v10_bundle_dir(root, "demo.v10@gmail.com")
            self.assertTrue((bdir / "Default/Web Data").is_file())
            self.assertFalse((bdir / "Default/Cache").exists())

            (root / "bots/chatgpt-web").mkdir(parents=True, exist_ok=True)
            (root / "bots/chatgpt-web/config.json").write_text(
                json.dumps({"accounts": [{"name": "acct_c1", "email": "demov10@gmail.com", "enabled": True}]}),
                encoding="utf-8",
            )
            dst = root / "bots/chatgpt-web/profiles/acct_c1"
            (dst / "Default").mkdir(parents=True, exist_ok=True)
            GSV._write_v10_sqlite_fallback(dst, [
                {"name": "__Secure-next-auth.session-token", "value": "keep-oai", "domain": ".chatgpt.com", "path": "/", "expires": int(time.time()) + 86400, "httpOnly": True, "secure": True, "sameSite": "Lax"}
            ])
            fan = GSV.fanout_google_sso_to_pools(
                root,
                "demov10@gmail.com",
                google_cookies=[{"name": "SID", "value": "sid-v10-1", "domain": ".google.com", "path": "/", "expires": int(time.time()) + 86400, "httpOnly": True, "secure": True, "sameSite": "Lax"}],
                target_pools=("chatgpt-web",),
                overwrite_existing=True,
                flush_sqlite=False,
            )
            self.assertTrue(fan["ok"])
            self.assertTrue(fan["synced"][0]["bundle_restored"])
            self.assertGreaterEqual(fan["synced"][0]["preserved_app_cookies"], 1)


    def test_seal_job_and_import_sealed_gmails_and_non_clobber_guard(self):
        import email_directory as ED
        import pools_helper as PH
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            canon = "sealeduser@gmail.com"
            old_ck = [{"name": "SID", "value": "old-thinkbook-sid", "domain": ".google.com", "path": "/", "expires": int(time.time()) + 86400, "httpOnly": True, "secure": True, "sameSite": "Lax"}]
            fresh_ck = [
                {"name": "SID", "value": "fresh-server-sid", "domain": ".google.com", "path": "/", "expires": int(time.time()) + 86400, "httpOnly": True, "secure": True, "sameSite": "Lax"},
                {"name": "__Secure-1PSID", "value": "fresh-server-1psid", "domain": ".google.com", "path": "/", "expires": int(time.time()) + 86400, "httpOnly": True, "secure": True, "sameSite": "Lax"},
            ]

            # Pre-seed an already permanently sealed, live Vault session
            GSV.save_master_vault_cookies(root, canon, fresh_ck, source="manual_server_seal")
            gdir = ED._gmail_profile_dir(root, canon)
            gdir.mkdir(parents=True, exist_ok=True)
            GSV.inject_plaintext_cookies_v10(gdir, fresh_ck, flush_sqlite=False)
            GSV.snapshot_v10_profile_bundle(root, canon, gdir)
            ED._save_gmail_session_record(root, canon, {
                "email": canon,
                "status": "logged_in",
                "last_ok_at": int(time.time()),
                "last_keepalive_at": int(time.time()),
            })
            # Write explicit pinned live-port proxy meta to satisfy seal status
            GSV._atomic_write_json(GSV.pinned_proxy_path(root, canon), {
                "email": canon, "slug": GSV.canonical_email(canon)[0].replace("@", "_at_"), "proxy_port": 17901,
                "proxy_url": "http://127.0.0.1:17901", "proxy_node": "US-1",
            })

            # Importing older ThinkBook Chrome cookies WITHOUT force_overwrite must NOT clobber fresh_server_sid
            res = ED.batch_import_local_chrome_google_accounts(root, {"accounts": [{
                "email": canon,
                "profile": "Profile 10",
                "google_cookies": old_ck,
                "app_cookies": {},
            }]}, verify_online=False, propagate_pools=False, clean_shells=False, force_overwrite=False)
            self.assertEqual(res["imported_count"], 1)
            cur_ck, _ = GSV.load_master_vault_cookies(root, canon)
            sid_vals = {c["value"] for c in cur_ck if c.get("name") == "SID"}
            self.assertIn("fresh-server-sid", sid_vals)
            self.assertNotIn("old-thinkbook-sid", sid_vals)

            # import_sealed_gmails_to_pool should import sealed Gmail into google-web without requiring Chrome subprocess in tempdir
            (root / "bots/google-web").mkdir(parents=True, exist_ok=True)
            (root / "bots/google-web/config.json").write_text(json.dumps({"accounts": []}), encoding="utf-8")
            imp_job = PH.start_import_sealed_gmails_job(root, "google-web", {"only_sealed": True, "verify_online": False})
            deadline = time.time() + 10.0
            while time.time() < deadline:
                snap = PH.get_import_sealed_gmails_job(imp_job["job"]["job_id"])
                if snap and (snap.get("job") or snap)["status"] != "running":
                    break
                time.sleep(0.1)
            sj = snap.get("job") or snap
            self.assertEqual(sj["status"], "done")
            self.assertGreaterEqual(sj["ok_count"], 1)


    def test_write_v10_sqlite_handles_chrome_v130_20col_not_null_schema(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as td:
            pdir = Path(td) / "prof_v130"
            (pdir / "Default").mkdir(parents=True, exist_ok=True)
            db = pdir / "Default/Cookies"
            con = sqlite3.connect(str(db))
            con.execute(
                "CREATE TABLE cookies("
                "creation_utc INTEGER NOT NULL, host_key TEXT NOT NULL, top_frame_site_key TEXT NOT NULL, "
                "name TEXT NOT NULL, value TEXT NOT NULL, encrypted_value BLOB NOT NULL, "
                "path TEXT NOT NULL, expires_utc INTEGER NOT NULL, is_secure INTEGER NOT NULL, "
                "is_httponly INTEGER NOT NULL, last_access_utc INTEGER NOT NULL, has_expires INTEGER NOT NULL, "
                "is_persistent INTEGER NOT NULL, priority INTEGER NOT NULL, samesite INTEGER NOT NULL, "
                "source_scheme INTEGER NOT NULL, source_port INTEGER NOT NULL, last_update_utc INTEGER NOT NULL, "
                "source_type INTEGER NOT NULL, has_cross_site_ancestor INTEGER NOT NULL)"
            )
            con.commit()
            con.close()
            ok = GSV._write_v10_sqlite_fallback(pdir, [
                {"name": "SID", "value": "sid-20col-1", "domain": ".google.com", "path": "/", "expires": int(time.time()) + 86400, "httpOnly": True, "secure": True, "sameSite": "Lax"}
            ])
            self.assertTrue(ok)
            dec, _ = GSV.extract_profile_cookies_plaintext(pdir)
            self.assertTrue(any(c.get("name") == "SID" and c.get("value") == "sid-20col-1" for c in dec))


    def test_sidecar_email_discovery_deepseek_import_and_chatgpt_guest_reject(self):
        import importlib.util
        import pools_helper as PH
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            canon = "sidecar@gmail.com"
            fut = int(time.time()) + 86400
            ck = [{"name": "SID", "value": "sid-sc-1", "domain": ".google.com", "path": "/", "expires": fut, "httpOnly": True, "secure": True, "sameSite": "Lax"}]
            GSV.save_master_vault_cookies(root, canon, ck, source="test")
            (root / "state/email_web_profiles/gmail/sidecar").mkdir(parents=True, exist_ok=True)
            GSV.inject_plaintext_cookies_v10(root / "state/email_web_profiles/gmail/sidecar", ck, flush_sqlite=False)
            GSV.snapshot_v10_profile_bundle(root, canon, root / "state/email_web_profiles/gmail/sidecar")
            GSV._atomic_write_json(GSV.pinned_proxy_path(root, canon), {
                "email": canon, "slug": "sidecar", "proxy_port": 17901, "proxy_url": "http://127.0.0.1:17901", "proxy_node": "US-1"
            })

            # Sidecar .email lookup even when config.json email is empty
            (root / "bots/gemini-web/profiles").mkdir(parents=True, exist_ok=True)
            (root / "bots/gemini-web/config.json").write_text(json.dumps({"accounts": [{"name": "acct22", "email": "", "enabled": True}]}), encoding="utf-8")
            (root / "bots/gemini-web/profiles/acct22.email").write_text(canon + "\n", encoding="utf-8")
            matched = GSV._find_pool_accounts_for_email(root, canon, pools=("gemini-web",))
            self.assertEqual([x["name"] for x in matched["gemini-web"]], ["acct22"])

            # deepseek-web must NOT be skipped in import_sealed_gmails_to_pool
            (root / "bots/deepseek-web").mkdir(parents=True, exist_ok=True)
            (root / "bots/deepseek-web/config.json").write_text(json.dumps({"accounts": []}), encoding="utf-8")
            ds_res = PH.import_sealed_gmails_to_pool(root, "deepseek-web", only_sealed=False, include_staged=True, emails=[canon], verify_online=False)
            self.assertTrue(ds_res["ok"])
            self.assertEqual(ds_res["processed_count"], 1)
            self.assertEqual(ds_res["results"][0]["state"], "ok")

        # Verify _verify_chatgpt_me rejects guest ua- user IDs
        spec = importlib.util.spec_from_file_location("cgpt_lg_test", str(ROOT / "bots/chatgpt-web/login_google.py"))
        cgpt_lg = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cgpt_lg)

        class FakeLoc:
            def __init__(self, visible=True): self._v = visible
            @property
            def first(self): return self
            def wait_for(self, **kw):
                if not self._v: raise RuntimeError("not visible")
            def count(self): return 1 if self._v else 0
            def is_visible(self): return self._v

        class FakePage:
            url = "https://chatgpt.com/"
            def inner_text(self, sel): return "ChatGPT"
            def locator(self, sel):
                return FakeLoc(visible=("PromptTextarea" in sel or "prompt-textarea" in sel or "ProseMirror" in sel))
            def evaluate(self, js, arg=None):
                if "fetch('/backend-api/me'" in js:
                    return {"id": "ua-f1ec7d40-3990-461a-aab7-5b6504007b67", "email": None}
                return {"url": "https://chatgpt.com/", "count": 0, "html": "", "text": "", "stop": False, "signin": False, "body": "ChatGPT"}

        self.assertIsNone(cgpt_lg._verify_chatgpt_me(FakePage(), wait_sec=0.2))



    def test_sealed_proxy_preserved_killpg_and_bridge_cooldown_clear(self):
        import subprocess
        from unittest import mock
        import pools_helper as PH

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            canon = "sealedpin@gmail.com"
            GSV._atomic_write_json(GSV.pinned_proxy_path(root, canon), {
                "email": canon, "slug": "sealedpin", "proxy_port": 17902, "proxy_url": "http://127.0.0.1:17902", "proxy_node": "JP-AWS"
            })
            GSV._atomic_write_json(GSV.seal_manifest_path(root, canon), {
                "email": canon, "has_master_sid": True, "last_verified_ok": True
            })
            # Even if port 17902 is cloud JP, verified sealed account keeps it when check_geo=False is ok
            with mock.patch.object(GSV, "probe_clash_proxy_port", return_value={"ok": True, "country": "", "port": 17902}) as mp:
                out = GSV.ensure_live_proxy_for_email(root, canon, prefer_us=True, check_connectivity=True)
            self.assertEqual(out["proxy_port"], 17902)
            mp.assert_called()

            # Bridge cooldowns.json must also be cleaned by clear_pool_slot_cooldown & update_pool_account_state("ok")
            (root / "bots/google-web/state").mkdir(parents=True, exist_ok=True)
            (root / "bots/google-web/state/accounts-status.json").write_text(
                json.dumps({"accounts": {"acct11": {"state": "unsupported", "until": 9999999999}}}),
                encoding="utf-8",
            )
            (root / "mcp-bridge/state-google").mkdir(parents=True, exist_ok=True)
            (root / "mcp-bridge/state-google/cooldowns.json").write_text(
                json.dumps({"acct11": {"state": "unsupported", "until": 9999999999}}),
                encoding="utf-8",
            )
            PH.update_pool_account_state(root, "google-web", "acct11", "ok", detail="recovered", until=0)
            cd_after = json.loads((root / "mcp-bridge/state-google/cooldowns.json").read_text(encoding="utf-8"))
            self.assertNotIn("acct11", cd_after)

            # _run_pool_slot_check must kill entire process group via os.killpg on TimeoutExpired
            (root / "bots/chatgpt-web").mkdir(parents=True, exist_ok=True)
            (root / "bots/chatgpt-web/accounts.py").write_text("# stub\n", encoding="utf-8")
            fake_proc = mock.MagicMock()
            fake_proc.pid = 43210
            fake_proc.communicate.side_effect = [subprocess.TimeoutExpired("cmd", 1), ("", "")]
            with mock.patch.object(PH.subprocess, "Popen", return_value=fake_proc):
                with mock.patch.object(PH.os, "killpg") as mkill:
                    ok, st, _ = PH._run_pool_slot_check(root, "chatgpt-web", "acct13", timeout_sec=1)
            self.assertFalse(ok)
            self.assertEqual(st, "timeout")
            mkill.assert_called_once()



    def test_handoff_auto_resumes_after_captcha_clears(self) -> None:
        import sys as _sys
        shared_dir = str(Path(__file__).resolve().parents[2] / "bots/shared")
        if shared_dir not in _sys.path:
            _sys.path.insert(0, shared_dir)
        import google_web_sso as GWS

        class _FakeLoc:
            def __init__(self, vis: bool):
                self._vis = vis
            @property
            def first(self):
                return self
            def count(self):
                return 1 if self._vis else 0
            def is_visible(self, timeout=None):
                return self._vis

        class _FakePage:
            def __init__(self):
                self.url = "https://accounts.google.com/v3/signin/challenge/recaptcha"
                self.state_step = "captcha"
                self.closed = False
            def is_closed(self):
                return self.closed
            def title(self):
                return "Verify it's you"
            def inner_text(self, sel):
                if self.state_step == "captcha":
                    return "Verify it's you\nConfirm you're not a robot"
                if self.state_step == "pwd":
                    return "Verify it's you\nEnter your password"
                return "Gemini chat"
            def locator(self, sel):
                if "password" in sel and self.state_step == "pwd":
                    return _FakeLoc(True)
                return _FakeLoc(False)
            def wait_for_timeout(self, ms):
                # Simulate user clicking through CAPTCHA on poll tick
                if self.state_step == "captcha":
                    self.state_step = "pwd"
                    self.url = "https://accounts.google.com/v3/signin/challenge/pwd"

        pg = _FakePage()
        # Inject visible_locator mock so Challenge vs Password screen classification is exact
        orig_vis = GWS.visible_locator
        try:
            GWS.visible_locator = lambda p, sel, timeout_ms=1200: (_FakeLoc(True) if ("password" in sel and p.state_step == "pwd") else None)
            self.assertTrue(GWS.is_human_challenge_active(pg))
            pg.state_step = "pwd"
            pg.url = "https://accounts.google.com/v3/signin/challenge/pwd"
            self.assertFalse(GWS.is_human_challenge_active(pg))
            self.assertTrue(GWS.has_automatable_google_step(pg, {"email": "u@gmail.com", "password": "pw1"}, {}))

            # Reset to captcha, then test full run_google_oauth_with_handoff resume
            pg.state_step = "captcha"
            pg.url = "https://accounts.google.com/v3/signin/challenge/recaptcha"
            calls = []
            def _fake_step(page, acct, creds, **kw):
                calls.append(page.state_step)
                if page.state_step == "captcha":
                    return False, 4, "needs_human_verification: captcha"
                page.state_step = "ready"
                page.url = "https://gemini.google.com/app"
                return True, 0, "ready"

            with mock.patch.object(GWS, "step_google_oauth", side_effect=_fake_step):
                ok, rc, detail = GWS.run_google_oauth_with_handoff(
                    pg,
                    "acct1",
                    {"email": "u@gmail.com", "password": "pw1"},
                    root=Path(tempfile.gettempdir()),
                    timeout_sec=10,
                    wait_manual=True,
                    is_target_ready=lambda p: p.state_step == "ready",
                    disp=":98",
                )
            self.assertTrue(ok)
            self.assertEqual(rc, 0)
            self.assertEqual(calls, ["captcha", "pwd"])
        finally:
            GWS.visible_locator = orig_vis

    def test_oaidid_rejected_deepseek_localstorage_media_enrichment_and_proxy_rebalance(self) -> None:
        import pools_helper as PH
        with tempfile.TemporaryDirectory() as td, mock.patch.dict("os.environ", {"AIGC_VAULT_MANIFEST": str(Path(td) / "empty_manifest.json")}):
            root = Path(td)
            fut = int(time.time()) + 86400
            canon = "demopro01@gmail.com"
            old_ck = [{"name": "SID", "value": "sid-old-1", "domain": ".google.com", "path": "/", "expires": fut, "httpOnly": True, "secure": True, "sameSite": "Lax"}]
            fresh_ck = [{"name": "SID", "value": "sid-fresh-2", "domain": ".google.com", "path": "/", "expires": fut, "httpOnly": True, "secure": True, "sameSite": "Lax"}]

            # 1. chatgpt-web & kaggle must NOT treat anonymous device/session cookies as logged-in auth
            cgpt_p = root / "bots/chatgpt-web/profiles/acct12"
            (cgpt_p / "Default").mkdir(parents=True, exist_ok=True)
            GSV._write_v10_sqlite_fallback(cgpt_p, [{"name": "oai-did", "value": "anon-dev", "domain": ".chatgpt.com", "path": "/", "expires": fut}])
            self.assertFalse(GSV._profile_has_any_app_auth(cgpt_p, "chatgpt-web"))
            GSV._write_v10_sqlite_fallback(cgpt_p, [{"name": "__Secure-next-auth.session-token", "value": "real-sess", "domain": ".chatgpt.com", "path": "/", "expires": fut}])
            self.assertTrue(GSV._profile_has_any_app_auth(cgpt_p, "chatgpt-web"))

            ka_p = root / "bots/google-media/profiles/anon_ka"
            (ka_p / "Default").mkdir(parents=True, exist_ok=True)
            GSV._write_v10_sqlite_fallback(ka_p, [{"name": "ka_sessionid", "value": "anon-ka", "domain": "www.kaggle.com", "path": "/", "expires": fut}])
            self.assertFalse(GSV.profile_has_kaggle_auth(ka_p))
            GSV._write_v10_sqlite_fallback(ka_p, [{"name": "__Host-KAGGLEID", "value": "real-ka", "domain": "www.kaggle.com", "path": "/", "expires": fut}])
            self.assertTrue(GSV.profile_has_kaggle_auth(ka_p))

            # 2. deepseek-web localStorage userToken must be detected AND preserved during import_sealed_gmails_to_pool
            GSV.save_master_vault_cookies(root, canon, old_ck, source="seed")
            gm_p = root / "state/email_web_profiles/gmail/demo_pro01"
            gm_p.mkdir(parents=True, exist_ok=True)
            GSV.inject_plaintext_cookies_v10(gm_p, old_ck, flush_sqlite=False)
            GSV.snapshot_v10_profile_bundle(root, canon, gm_p)
            GSV._atomic_write_json(GSV.pinned_proxy_path(root, canon), {"email": canon, "slug": "demo_pro01", "proxy_port": 17901, "proxy_url": "http://127.0.0.1:17901", "proxy_node": "slot1"})
            ds_p = root / "bots/deepseek-web/profiles/acct12"
            ds_p.mkdir(parents=True, exist_ok=True)
            (root / "bots/deepseek-web/config.json").write_text(json.dumps({"accounts": [{"name": "acct12", "email": canon, "enabled": True}]}), encoding="utf-8")
            (ds_p / "storage_state.json").write_text(json.dumps({
                "cookies": [],
                "origins": [{"origin": "https://chat.deepseek.com", "localStorage": [{"name": "userToken", "value": "ds-jwt-123"}]}],
            }), encoding="utf-8")
            self.assertTrue(GSV._profile_has_any_app_auth(ds_p, "deepseek-web"))
            with mock.patch("email_directory.list_email_directory", return_value={"ok": True, "emails": [{"canonical_email": canon, "display_email": canon, "provider": "gmail", "gmail_session": {"seal_level": "sealed", "seal_checks": {"master_sid": True, "plaintext_state": True}}}]}):
                ds_res = PH.import_sealed_gmails_to_pool(root, "deepseek-web", only_sealed=False, include_staged=True, emails=[canon], verify_online=False)
            self.assertTrue(ds_res["ok"])
            preserved_sf = json.loads((ds_p / "storage_state.json").read_text(encoding="utf-8"))
            self.assertEqual(len(preserved_sf["origins"]), 1)

            # 3. fanout_google_sso_to_pools must refresh SQLite even with existing v10_bundle AND clear google-media cooldown
            (root / "bots/google-media/state").mkdir(parents=True, exist_ok=True)
            (root / "bots/google-media/config.json").write_text(json.dumps({"accounts": [{"name": "demo_pro01", "email": canon, "enabled": True}]}), encoding="utf-8")
            (root / "bots/google-media/state/accounts-status.json").write_text(json.dumps({
                "accounts": {"demo_pro01": {"state": "invalid", "until": int(time.time()) + 3600, "detail": "synced gmail pending verify"}}
            }), encoding="utf-8")
            (root / "state/kaggle_tokens").mkdir(parents=True, exist_ok=True)
            (root / "state/kaggle_tokens/demo_pro01.json").write_text(json.dumps({
                "slot": "demo_pro01", "email": canon, "username": "demo_kaggle_01", "has_token": True
            }), encoding="utf-8")
            fan = GSV.fanout_google_sso_to_pools(root, canon, google_cookies=fresh_ck, target_pools=("google-media",), overwrite_existing=True, flush_sqlite=False)
            self.assertTrue(fan["ok"])
            gm_ck_after, _ = GSV.extract_profile_cookies_plaintext(root / "bots/google-media/profiles/demo_pro01")
            self.assertTrue(any(c.get("name") == "SID" and c.get("value") == "sid-fresh-2" for c in gm_ck_after))
            gm_st_after = json.loads((root / "bots/google-media/state/accounts-status.json").read_text(encoding="utf-8"))
            self.assertEqual(gm_st_after["accounts"]["demo_pro01"]["state"], "ok")

            # 4. read_pool_detail('google-media') must expose sso_anchor, media_domains, quota.media_quotas, and 9 shared_models
            gm_detail = PH.read_pool_detail(root, "google-media", probe=False, include_seal=True)
            row = gm_detail["accounts"][0]
            self.assertIn("sso_anchor", row)
            self.assertEqual(row["plan"], "Pro")
            self.assertTrue(row["media_locks"]["kaggle_api_token"])
            self.assertEqual(row["media_locks"]["kaggle_username"], "demo_kaggle_01")
            self.assertGreaterEqual(len(row["media_domains"]), 6)
            self.assertTrue(row["quota"]["has_usage_data"])
            self.assertGreaterEqual(len(row["quota"]["media_quotas"]), 6)
            self.assertGreaterEqual(len(gm_detail["extra"]["shared_models"]["models"]), 9)

            # 5. rebalance_duplicate_pinned_proxies separates colliding accounts onto unused ports
            with tempfile.TemporaryDirectory() as td_reb:
                rroot = Path(td_reb)
                canon2 = "otheruser@gmail.com"
                GSV.save_master_vault_cookies(rroot, canon, fresh_ck, source="test")
                GSV.save_master_vault_cookies(rroot, canon2, fresh_ck, source="test")
                GSV._atomic_write_json(GSV.pinned_proxy_path(rroot, canon), {"email": canon, "slug": "demo_pro01", "proxy_port": 17901, "proxy_url": "http://127.0.0.1:17901", "proxy_node": "slot1", "pinned_at": int(time.time())})
                GSV._atomic_write_json(GSV.pinned_proxy_path(rroot, canon2), {"email": canon2, "slug": "otheruser", "proxy_port": 17901, "proxy_url": "http://127.0.0.1:17901", "proxy_node": "slot1", "pinned_at": int(time.time()) + 5})
                reb = GSV.rebalance_duplicate_pinned_proxies(rroot, check_connectivity=False)
                self.assertTrue(reb["ok"])
                self.assertEqual(reb["reassigned_count"], 1)
                p1 = GSV.resolve_pinned_proxy(rroot, canon, auto_assign=False)["proxy_port"]
                p2 = GSV.resolve_pinned_proxy(rroot, canon2, auto_assign=False)["proxy_port"]
                self.assertNotEqual(p1, p2)



    def test_aim_mode_node_filtering_and_googleweb_direct_udm50_and_proxy_cache(self) -> None:
        import importlib.util
        from unittest import mock

        # 1. Verify Mihomo-resolved blocked US/SG nodes are rejected for check_ai_mode=True
        self.assertTrue(GSV._is_node_aim_blocked("🇺🇸美国08-0.1倍 | 电信联通移动推荐"))
        self.assertTrue(GSV._is_node_aim_blocked("🇺🇸美国圣何塞03 | 三网推荐"))
        self.assertFalse(GSV._is_node_aim_blocked("🇺🇸美国圣何塞05 | 三网推荐"))
        self.assertEqual(GSV._node_country_hint("🇸🇬新加坡 | 高速专线-hy2"), "SG")
        self.assertEqual(GSV._node_country_hint("🇺🇸美国01-0.1倍 | 电信联通移动推荐"), "US")

        # probe_clash_proxy_port must mark SG node ai_mode_ok=False when check_ai_mode=True
        GSV._PROXY_HEALTH_CACHE.pop(17913, None)
        with mock.patch.object(GSV, "_load_clash_port_node_map", return_value={17913: "🇸🇬新加坡 | 高速专线-hy2"}),              mock.patch.object(GSV.socket, "create_connection"),              mock.patch("urllib.request.build_opener") as m_op:
            resp_204 = mock.MagicMock()
            resp_204.status = 204
            resp_204.__enter__ = lambda s: s
            resp_204.__exit__ = lambda s, *a: None
            m_op.return_value.open.return_value = resp_204
            st_sg = GSV.probe_clash_proxy_port(17913, check_geo=False, check_ai_mode=True)
        self.assertFalse(st_sg["ai_mode_ok"])

        # 2. Verify google-web open(None) goes straight to udm=50&hl=en&gl=us (not GOOGLE_HOME) and respects bad proxy cache
        web_path = Path(__file__).resolve().parents[2] / "bots/google-web/web.py"
        spec = importlib.util.spec_from_file_location("test_gw_web_mod", str(web_path))
        gw_web = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gw_web)
        self.assertIn("udm=50", gw_web.HOME_URL)
        self.assertIn("gl=us", gw_web.HOME_URL)

        class _FakeLoc:
            def __init__(self, vis: bool):
                self._vis = vis
            def count(self):
                return 1 if self._vis else 0
            @property
            def first(self):
                return self
            @property
            def last(self):
                return self
            def is_visible(self):
                return self._vis
            def click(self, **kw):
                pass

        class _FakePage:
            def __init__(self):
                self.url = "about:blank"
                self.gotos = []
            def goto(self, u, **kw):
                self.gotos.append(u)
                self.url = u
            def locator(self, sel):
                return _FakeLoc(vis=("textarea" in sel))
            def evaluate(self, js, arg=None):
                return {"url": self.url, "count": 0, "html": "", "text": "", "stop": False, "signin": False, "complete": True, "body": "Hi Diana"}

        class _FakeCtx:
            def cookies(self):
                return []

        drv = gw_web.GoogleAI("acct_test", mode="xvfb")
        drv.ctx = _FakeCtx()
        drv.page = _FakePage()
        drv.active_proxy = "http://127.0.0.1:17910"
        st, _box, _snap = drv.open(None)
        self.assertEqual(st, "ok")
        self.assertEqual(drv.page.gotos, [gw_web.GOOGLE_NCR, gw_web.HOME_URL])


if __name__ == "__main__":
    unittest.main()


def test_scrub_duplicate_google_cookies_sqlite(tmp_path):
    import sqlite3
    prof = tmp_path / "prof"
    db = prof / "Default" / "Cookies"
    db.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(db))
    con.execute(
        "CREATE TABLE cookies("
        "creation_utc INTEGER NOT NULL, host_key TEXT NOT NULL, "
        "top_frame_site_key TEXT NOT NULL DEFAULT '', name TEXT NOT NULL, value TEXT NOT NULL DEFAULT '', "
        "encrypted_value BLOB NOT NULL DEFAULT X'', path TEXT NOT NULL DEFAULT '/', "
        "expires_utc INTEGER NOT NULL DEFAULT 0, is_secure INTEGER NOT NULL DEFAULT 0, "
        "is_httponly INTEGER NOT NULL DEFAULT 0, last_access_utc INTEGER NOT NULL DEFAULT 0, "
        "has_expires INTEGER NOT NULL DEFAULT 1, is_persistent INTEGER NOT NULL DEFAULT 1, "
        "priority INTEGER NOT NULL DEFAULT 1, samesite INTEGER NOT NULL DEFAULT 1, "
        "source_scheme INTEGER NOT NULL DEFAULT 2, source_port INTEGER NOT NULL DEFAULT 443, "
        "last_update_utc INTEGER NOT NULL DEFAULT 0, source_type INTEGER NOT NULL DEFAULT 0, "
        "has_cross_site_ancestor INTEGER NOT NULL DEFAULT 0)"
    )
    # Older ancestor=0 stale SID + newer ancestor=1 live SID
    con.execute(
        "INSERT INTO cookies(creation_utc, host_key, name, path, encrypted_value, has_cross_site_ancestor) VALUES(?, ?, ?, ?, ?, ?)",
        (1000, ".google.com", "SID", "/", b"old_dead", 0),
    )
    con.execute(
        "INSERT INTO cookies(creation_utc, host_key, name, path, encrypted_value, has_cross_site_ancestor) VALUES(?, ?, ?, ?, ?, ?)",
        (2000, ".google.com", "SID", "/", b"new_live", 1),
    )
    # Also keep single row untouched
    con.execute(
        "INSERT INTO cookies(creation_utc, host_key, name, path, encrypted_value, has_cross_site_ancestor) VALUES(?, ?, ?, ?, ?, ?)",
        (1500, ".google.com", "NID", "/", b"nid_val", 1),
    )
    con.commit()
    con.close()

    import google_sso_vault as gsv
    removed = gsv.scrub_duplicate_google_cookies_sqlite(prof)
    assert removed == 1
    con = sqlite3.connect(str(db))
    rows = con.execute("SELECT name, creation_utc, encrypted_value, has_cross_site_ancestor FROM cookies ORDER BY name").fetchall()
    con.close()
    assert rows == [("NID", 1500, b"nid_val", 1), ("SID", 2000, b"new_live", 1)]


def test_propagate_never_washes_unlogged_chatgpt_or_gemini_captcha(tmp_path):
    from unittest import mock
    import google_sso_vault as gsv

    root = tmp_path / "aigc"
    manifest = tmp_path / "vault/manifest.json"
    (root / "bots/chatgpt-web/profiles/acct12").mkdir(parents=True, exist_ok=True)
    (root / "bots/chatgpt-web/state").mkdir(parents=True, exist_ok=True)
    (root / "bots/gemini-web/profiles/acct22").mkdir(parents=True, exist_ok=True)
    (root / "bots/gemini-web/state").mkdir(parents=True, exist_ok=True)

    email = "wash.test@gmail.com"
    fut = int(time.time() + 86400 * 30)
    (root / "bots/chatgpt-web/config.json").write_text(
        json.dumps({"accounts": [{"name": "acct12", "email": email, "enabled": True}]}), encoding="utf-8"
    )
    (root / "bots/chatgpt-web/state/accounts-status.json").write_text(
        json.dumps({"accounts": {"acct12": {"state": "logged_out", "until": 0, "detail": "logged_out"}}}),
        encoding="utf-8",
    )
    # Plant ONLY anonymous chatgpt.com cookies (no __Secure-next-auth.session-token)
    (root / "bots/chatgpt-web/profiles/acct12/storage_state.json").write_text(
        json.dumps({
            "cookies": [
                {"name": "cf_clearance", "value": "cf1", "domain": ".chatgpt.com", "path": "/", "expires": fut},
                {"name": "__Host-next-auth.csrf-token", "value": "csrf", "domain": "chatgpt.com", "path": "/", "expires": fut},
            ],
            "origins": [],
        }),
        encoding="utf-8",
    )

    (root / "bots/gemini-web/config.json").write_text(
        json.dumps({"accounts": [{"name": "acct22", "email": email, "enabled": True}]}), encoding="utf-8"
    )
    (root / "bots/gemini-web/state/accounts-status.json").write_text(
        json.dumps({"accounts": {"acct22": {"state": "captcha", "until": fut, "detail": "captcha"}}}),
        encoding="utf-8",
    )

    with mock.patch.dict("os.environ", {"AIGC_VAULT_MANIFEST": str(manifest)}):
        res = gsv.fanout_google_sso_to_pools(
            root,
            email,
            google_cookies=[
                {"name": "SID", "value": "s1", "domain": ".google.com", "path": "/", "secure": True, "httpOnly": False, "expires": fut},
                {"name": "__Secure-1PSID", "value": "p1", "domain": ".google.com", "path": "/", "secure": True, "httpOnly": True, "expires": fut},
            ],
            flush_sqlite=False,
        )
    assert res["ok"]
    cg_st = json.loads((root / "bots/chatgpt-web/state/accounts-status.json").read_text(encoding="utf-8"))
    gm_st = json.loads((root / "bots/gemini-web/state/accounts-status.json").read_text(encoding="utf-8"))
    assert cg_st["accounts"]["acct12"]["state"] == "logged_out"
    assert gm_st["accounts"]["acct22"]["state"] == "captcha"



def test_collect_freshest_google_cookies_and_profile_normalization(tmp_path):
    import google_sso_vault as gsv
    root = tmp_path
    now = int(time.time())
    old_exp = now + 100_000
    fresh_exp = now + 9_000_000
    email = "FreshestTest@gmail.com"
    manifest = root / "state/aigc_seal_manifest.json"
    (root / "state/email_web_profiles/gmail/freshesttest/Default").mkdir(parents=True, exist_ok=True)
    (root / "bots/google-web/profiles/acct21/Default").mkdir(parents=True, exist_ok=True)
    (root / "bots/gemini-web/profiles/acct21/Default").mkdir(parents=True, exist_ok=True)
    (root / "bots/google-web/config.json").write_text(
        json.dumps({"accounts": [{"name": "acct21", "email": email, "enabled": True}]}),
        encoding="utf-8",
    )
    (root / "bots/gemini-web/config.json").write_text(
        json.dumps({"accounts": [{"name": "acct21", "email": email, "enabled": True}]}),
        encoding="utf-8",
    )

    with mock.patch.dict("os.environ", {"AIGC_VAULT_MANIFEST": str(manifest)}):
        # Seed Master Vault with SID + old __Secure-1PSIDTS
        gsv.save_master_vault_cookies(
            root,
            email,
            [
                {"name": "SID", "value": "sid-master", "domain": ".google.com", "path": "/", "secure": False, "httpOnly": False, "expires": fresh_exp},
                {"name": "__Secure-1PSID", "value": "p1-master", "domain": ".google.com", "path": "/", "secure": True, "httpOnly": True, "expires": fresh_exp},
                {"name": "__Secure-1PSIDTS", "value": "old-ts", "domain": ".google.com", "path": "/", "secure": True, "httpOnly": True, "expires": old_exp},
            ],
            source="test_master",
            verified_ok=True,
        )
        # Seed newer rotated __Secure-1PSIDTS in google-web live profile
        (root / "bots/google-web/profiles/acct21/storage_state.json").write_text(
            json.dumps({
                "cookies": [
                    {"name": "SID", "value": "sid-master", "domain": ".google.com", "path": "/", "secure": False, "httpOnly": False, "expires": fresh_exp},
                    {"name": "__Secure-1PSIDTS", "value": "rotated-fresh-ts", "domain": ".google.com", "path": "/", "secure": True, "httpOnly": True, "expires": fresh_exp},
                ],
                "origins": [],
            }),
            encoding="utf-8",
        )
        merged, meta = gsv.collect_freshest_google_cookies(root, email)
        by_name = {c["name"]: c for c in merged}
        assert by_name["__Secure-1PSIDTS"]["value"] == "rotated-fresh-ts"
        assert "pool:google-web/acct21" in (meta.get("newest_psidts_source") or "")

        # Merge into older gmail profile dir (even with Preferences broken JSON)
        gdir = gsv.gmail_profile_dir(root, email)
        prefs = gdir / "Default/Preferences"
        prefs.write_text("{corrupt-json", encoding="utf-8")
        (gdir / "storage_state.json").write_text(
            json.dumps({
                "cookies": [
                    {"name": "SID", "value": "sid-master", "domain": ".google.com", "path": "/", "secure": False, "httpOnly": False, "expires": fresh_exp},
                    {"name": "__Secure-1PSIDTS", "value": "old-ts", "domain": ".google.com", "path": "/", "secure": True, "httpOnly": True, "expires": old_exp},
                ],
                "origins": [],
            }),
            encoding="utf-8",
        )
        mres = gsv.merge_freshest_google_cookies_into_profile(root, email, gdir, flush_sqlite=False)
        assert mres.get("ok") and mres.get("updated")
        nres = gsv.normalize_chrome_profile_for_launch(gdir, clean_locks=True, reset_crash_state=True)
        assert nres.get("ok") and nres.get("prefs_fixed")
        pdoc = json.loads(prefs.read_text(encoding="utf-8"))
        assert pdoc["profile"]["exit_type"] == "Normal"
        assert pdoc["profile"]["exited_cleanly"] is True

        # Verify record_google_sso_success fanout preserves master_vault __Secure-1PSIDTS even when g_extracted omits it
        rec_res = gsv.record_google_sso_success(
            root,
            email,
            source_pool="google-web",
            cookies=[
                {"name": "SID", "value": "sid-master", "domain": ".google.com", "path": "/", "secure": False, "httpOnly": False, "expires": fresh_exp + 100},
                {"name": "__Secure-1PSID", "value": "p1-master", "domain": ".google.com", "path": "/", "secure": True, "httpOnly": True, "expires": fresh_exp + 100},
            ],
            verified_ok=True,
            propagate=True,
            flush_sqlite=False,
        )
        assert rec_res.get("ok")
        gm_ss = json.loads((root / "bots/gemini-web/profiles/acct21/storage_state.json").read_text(encoding="utf-8"))
        gm_names = {c["name"]: c["value"] for c in gm_ss.get("cookies") or []}
        assert "__Secure-1PSIDTS" in gm_names


def test_compute_seal_status_honors_revoked_reason_and_proxy_balances_load():
    from unittest import mock

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        canon = "revoked1@gmail.com"
        now = time.time()
        GSV.save_master_vault_cookies(
            root,
            canon,
            [
                {"name": "SID", "value": "s1", "domain": ".google.com", "path": "/", "secure": False, "httpOnly": False, "expires": now + 86400},
                {"name": "__Secure-1PSID", "value": "p1", "domain": ".google.com", "path": "/", "secure": True, "httpOnly": True, "expires": now + 86400},
            ],
            source="pool:gmail",
            proxy_port=17920,
            proxy_node="US-Test",
            verified_ok=True,
        )
        # Simulate stale last_verified_ok=True + non-empty revoked_reason (as found on demoimport01)
        sm_p = GSV.seal_manifest_path(root, canon)
        sm_doc = json.loads(sm_p.read_text(encoding="utf-8"))
        sm_doc["last_verified_ok"] = True
        sm_doc["revoked_reason"] = "live_probe_mail_redir_ServiceLogin"
        sm_p.write_text(json.dumps(sm_doc), encoding="utf-8")

        seal = GSV.compute_seal_status(root, canon, gmail_sess_record={"status": "logged_in"})
        assert not seal["permanently_sealed"]
        assert seal["seal_level"] != "sealed"
        assert not seal["seal_checks"]["live_verified"]
        assert any("live_probe_mail_redir_ServiceLogin" in r for r in seal["seal_reasons"])

        # Verify ensure_live_proxy_for_email balances across least-loaded ports when prefer_us=False
        for idx, pt in enumerate((17910, 17910, 17910, 17911), 1):
            em_i = f"occ{idx}@gmail.com"
            GSV._atomic_write_json(GSV.pinned_proxy_path(root, em_i), {"email": em_i, "proxy_port": pt, "proxy_url": f"http://127.0.0.1:{pt}", "proxy_node": "US"})
        new_em = "freshbal@gmail.com"
        GSV._atomic_write_json(GSV.pinned_proxy_path(root, new_em), {"email": new_em, "proxy_port": 17999, "proxy_url": "http://127.0.0.1:17999", "proxy_node": "Dead"})
        def _fake_probe(p, **_kw):
            if p == 17999:
                return {"ok": False, "country": "", "port": p, "ai_mode_ok": False, "is_cloud": False}
            return {"ok": True, "country": "US", "port": p, "ai_mode_ok": (p == 17910), "is_cloud": False}
        with mock.patch.object(GSV, "_listening_clash_ports", return_value=[17910, 17911, 17912]),              mock.patch.object(GSV, "probe_clash_proxy_port", side_effect=_fake_probe),              mock.patch.object(GSV, "_load_clash_port_node_map", return_value={17910: "US-A", 17911: "US-B", 17912: "美国01-住宅"}):
            out = GSV.ensure_live_proxy_for_email(root, new_em, prefer_us=False, check_connectivity=True)
        assert out["proxy_port"] == 17912, f"expected unused clean port 17912, got {out}"


def test_single_writer_lease_checkin_generation_purge_weaning_and_single_port():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        canon = "swvault@gmail.com"
        now = time.time()

        # 1. DBSC disable flag helper
        args0 = ["--no-sandbox", "--disable-features=TranslateUI"]
        args1 = GSV.ensure_dbsc_disabled_args(args0)
        assert any("BoundSessionCredentials" in a and "TranslateUI" in a for a in args1)
        assert GSV.DBSC_DISABLE_FEATURES_ARG in GSV.ensure_dbsc_disabled_args(["--no-sandbox"])

        # 2. Seed Generation 1 with regional .google.com.sg SID + old LSID + longer-expiry old 1PSIDTS
        GSV.save_master_vault_cookies(
            root,
            canon,
            [
                {"name": "SID", "value": "sid-gen1", "domain": ".google.com", "path": "/", "secure": True, "httpOnly": False, "expires": now + 90000},
                {"name": "__Secure-1PSID", "value": "p1-gen1", "domain": ".google.com", "path": "/", "secure": True, "httpOnly": True, "expires": now + 90000},
                {"name": "SID", "value": "sid-sg-gen1", "domain": ".google.com.sg", "path": "/", "secure": True, "httpOnly": False, "expires": now + 90000},
                {"name": "LSID", "value": "lsid-gen1", "domain": "accounts.google.com", "path": "/", "secure": True, "httpOnly": True, "expires": now + 90000},
                {"name": "__Secure-1PSIDTS", "value": "ts-gen1-old", "domain": ".google.com", "path": "/", "secure": True, "httpOnly": True, "expires": now + 86400},
            ],
            source="pool:gmail",
            proxy_port=17907,
            proxy_node="US-Fixed",
            verified_ok=True,
        )
        # Create v10_bundle directory so checkin updates it too
        bdef = GSV.v10_bundle_dir(root, canon) / "Default"
        bdef.mkdir(parents=True, exist_ok=True)
        cks_g1, _ = GSV.load_master_vault_cookies(root, canon)
        GSV._write_v10_sqlite_fallback(GSV.v10_bundle_dir(root, canon), cks_g1)

        # 3a. Anti-downgrade guard: stale older 1PSIDTS (expires < master - 30s) without verified_inbox MUST be rejected!
        ci_stale = GSV.checkin_rotated_google_cookies(
            root,
            canon,
            [
                {"name": "SID", "value": "sid-gen1", "domain": ".google.com", "path": "/", "secure": True, "httpOnly": False, "expires": now + 90000},
                {"name": "__Secure-1PSID", "value": "p1-gen1", "domain": ".google.com", "path": "/", "secure": True, "httpOnly": True, "expires": now + 90000},
                {"name": "__Secure-1PSIDTS", "value": "ts-gen1-stale-disk", "domain": ".google.com", "path": "/", "secure": True, "httpOnly": True, "expires": now + 3600},
            ],
            source="stale_disk",
        )
        assert ci_stale["ok"] and ci_stale["updated"] is False and ci_stale.get("skipped") == "older_than_master"

        # 3b. Newer rotated 1PSIDTS updates BOTH master_state & v10_bundle while preserving same-generation LSID!
        with GSV.google_session_lease(root, canon, holder="unit_test", timeout_sec=5.0) as lease:
            assert lease["acquired"] is True
            ci1 = GSV.checkin_rotated_google_cookies(
                root,
                canon,
                [
                    {"name": "SID", "value": "sid-gen1", "domain": ".google.com", "path": "/", "secure": True, "httpOnly": False, "expires": now + 90000},
                    {"name": "__Secure-1PSID", "value": "p1-gen1", "domain": ".google.com", "path": "/", "secure": True, "httpOnly": True, "expires": now + 90000},
                    {"name": "__Secure-1PSIDTS", "value": "ts-gen1-rotated-v2", "domain": ".google.com", "path": "/", "secure": True, "httpOnly": True, "expires": now + 87000},
                ],
                source="pool:gemini-web:ask",
            )
            assert ci1["ok"] and ci1["updated"]

        ms_after_rot, _ = GSV.load_master_vault_cookies(root, canon)
        ms_map = {(c["domain"], c["name"]): c["value"] for c in ms_after_rot}
        assert ms_map[(".google.com", "__Secure-1PSIDTS")] == "ts-gen1-rotated-v2"
        # Same-generation LSID preserved when non-accounts tab rotated 1PSIDTS
        assert ms_map[("accounts.google.com", "LSID")] == "lsid-gen1"
        v10_after_rot, _ = GSV.extract_profile_cookies_plaintext(GSV.v10_bundle_dir(root, canon))
        v10_map = {(c["domain"], c["name"]): c["value"] for c in v10_after_rot}
        assert v10_map[(".google.com", "__Secure-1PSIDTS")] == "ts-gen1-rotated-v2"

        # 4. Full Generation 2 login -> MUST purge stale Generation 1 LSID & regional .google.com.sg SID!
        GSV.save_master_vault_cookies(
            root,
            canon,
            [
                {"name": "SID", "value": "sid-gen2-fresh", "domain": ".google.com", "path": "/", "secure": True, "httpOnly": False, "expires": now + 95000},
                {"name": "__Secure-1PSID", "value": "p1-gen2-fresh", "domain": ".google.com", "path": "/", "secure": True, "httpOnly": True, "expires": now + 95000},
                {"name": "__Secure-1PSIDTS", "value": "ts-gen2-v1", "domain": ".google.com", "path": "/", "secure": True, "httpOnly": True, "expires": now + 3600},
            ],
            source="pool:gmail",
            verified_ok=True,
        )
        ms_g2, _ = GSV.load_master_vault_cookies(root, canon)
        g2_map = {(c["domain"], c["name"]): c["value"] for c in ms_g2}
        assert g2_map[(".google.com", "SID")] == "sid-gen2-fresh"
        assert (".google.com.sg", "SID") not in g2_map
        assert ("accounts.google.com", "LSID") not in g2_map

        # 5. Stale Generation-1 profile in deepseek-web MUST be ignored by collect_freshest_google_cookies,
        # while same-generation newer 1PSIDTS in gemini-web IS harvested by checkout_latest_google_cookies!
        for pool_n, acct_n, sid_v, ts_v, ts_exp in (
            ("deepseek-web", "ds_sw", "sid-gen1-STALE", "ts-stale-poison", now + 99999),
            ("gemini-web", "gm_sw", "sid-gen2-fresh", "ts-gen2-v3-newest", now + 7200),
        ):
            cfg_f = root / f"bots/{pool_n}/config.json"
            cfg_f.parent.mkdir(parents=True, exist_ok=True)
            cfg_f.write_text(json.dumps({"accounts": [{"name": acct_n, "email": canon, "proxy_port": 17999}]}), encoding="utf-8")
            pdir = root / f"bots/{pool_n}/profiles/{acct_n}"
            pdir.mkdir(parents=True, exist_ok=True)
            extra = (
                [{"name": "__Secure-next-auth.session-token", "value": "oai-ok", "domain": ".chatgpt.com", "path": "/", "secure": True, "httpOnly": True, "expires": now + 86400}]
                if pool_n == "chatgpt-web"
                else []
            )
            (pdir / "storage_state.json").write_text(
                json.dumps({
                    "cookies": [
                        {"name": "SID", "value": sid_v, "domain": ".google.com", "path": "/", "secure": True, "httpOnly": False, "expires": now + 95000},
                        {"name": "__Secure-1PSID", "value": "p1", "domain": ".google.com", "path": "/", "secure": True, "httpOnly": True, "expires": now + 95000},
                        {"name": "__Secure-1PSIDTS", "value": ts_v, "domain": ".google.com", "path": "/", "secure": True, "httpOnly": True, "expires": ts_exp},
                        *extra,
                    ],
                    "origins": [],
                }),
                encoding="utf-8",
            )

        checked_out = GSV.checkout_latest_google_cookies(root, canon)
        co_map = {(c["domain"], c["name"]): c["value"] for c in checked_out}
        assert co_map[(".google.com", "SID")] == "sid-gen2-fresh"
        assert co_map[(".google.com", "__Secure-1PSIDTS")] == "ts-gen2-v3-newest"

        # 6. OAuth weaning strips Google cookies from 3rd-party pool while preserving app cookies & checking in newer 1PSIDTS
        cg_cfg = root / "bots/chatgpt-web/config.json"
        cg_cfg.parent.mkdir(parents=True, exist_ok=True)
        cg_cfg.write_text(json.dumps({"accounts": [{"name": "cg_sw", "email": canon, "proxy_port": 17930}]}), encoding="utf-8")
        cg_pdir = root / "bots/chatgpt-web/profiles/cg_sw"
        GSV.inject_plaintext_cookies_v10(
            cg_pdir,
            [
                {"name": "SID", "value": "sid-gen2-fresh", "domain": ".google.com", "path": "/", "secure": True, "httpOnly": False, "expires": now + 95000},
                {"name": "__Secure-1PSID", "value": "p1-gen2-fresh", "domain": ".google.com", "path": "/", "secure": True, "httpOnly": True, "expires": now + 95000},
                {"name": "__Secure-1PSIDTS", "value": "ts-gen2-v4-from-oauth", "domain": ".google.com", "path": "/", "secure": True, "httpOnly": True, "expires": now + 8000},
            ],
            extra_app_cookies=[
                {"name": "__Secure-next-auth.session-token", "value": "oai-live-tok", "domain": ".chatgpt.com", "path": "/", "secure": True, "httpOnly": True, "expires": now + 86400},
            ],
            flush_sqlite=False,
        )
        import google_web_sso as GWS_SHARED
        class _LiveOAuthCtx:
            def __init__(self, cks):
                self._cks = list(cks)
            def cookies(self):
                return list(self._cks)
            def clear_cookies(self):
                self._cks = []
            def add_cookies(self, cks):
                self._cks.extend(cks)

        live_cks, _ = GSV.extract_profile_cookies_plaintext(cg_pdir)
        live_ctx = _LiveOAuthCtx(live_cks)
        wres = GSV.wean_third_party_profile_google_cookies(root, "chatgpt-web", cg_pdir, email=canon, ctx=live_ctx, source="oauth_wean:chatgpt-web")
        assert wres["checked_in_to_vault"] is True
        assert not any(GSV.is_google_domain(c["domain"]) for c in live_ctx.cookies())
        seeded = GWS_SHARED.prepare_v10_profile_cookies(root, "chatgpt-web", "cg_sw", cg_pdir, email_hint=canon)
        assert seeded == []
        cg_rem, _ = GSV.extract_profile_cookies_plaintext(cg_pdir)
        assert not any(GSV.is_google_domain(c["domain"]) for c in cg_rem)
        assert any(c["name"] == "__Secure-next-auth.session-token" for c in cg_rem)
        ms_after_wean, _ = GSV.load_master_vault_cookies(root, canon)
        assert {(c["domain"], c["name"]): c["value"] for c in ms_after_wean}[(".google.com", "__Secure-1PSIDTS")] == "ts-gen2-v4-from-oauth"

        # 7. Single proxy enforcement across ALL pools (including chatgpt-web & deepseek-web)
        enf = GSV.enforce_single_proxy_across_all_pools(root)
        assert enf["updated_count"] >= 2
        assert json.loads(cg_cfg.read_text())["accounts"][0]["proxy_port"] == 17907
        assert GWS_SHARED.resolve_proxy_for_pool_account(root, "chatgpt-web", "cg_sw", email_hint=canon) == "http://127.0.0.1:17907"


def test_warm_sealed_gmail_first_and_for_oauth_login_checkout():
    import google_web_sso as GWS_SHARED
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        canon = "gmailfirst@gmail.com"
        now = time.time()
        GSV.save_master_vault_cookies(
            root,
            canon,
            [
                {"name": "SID", "value": "sid-gf1", "domain": ".google.com", "path": "/", "secure": True, "httpOnly": False, "expires": now + 90000},
                {"name": "__Secure-1PSID", "value": "p1-gf1", "domain": ".google.com", "path": "/", "secure": True, "httpOnly": True, "expires": now + 90000},
                {"name": "__Secure-1PSIDTS", "value": "ts-gf1-initial", "domain": ".google.com", "path": "/", "secure": True, "httpOnly": True, "expires": now + 3600},
            ],
            source="pool:gmail",
            proxy_port=17907,
            proxy_node="US-07",
            verified_ok=True,
            authuser=1,
        )
        bdef = GSV.v10_bundle_dir(root, canon) / "Default"
        bdef.mkdir(parents=True, exist_ok=True)
        cks0, _ = GSV.load_master_vault_cookies(root, canon)
        GSV._write_v10_sqlite_fallback(GSV.v10_bundle_dir(root, canon), cks0)

        # Profile already has app cookie; runtime (for_oauth_login=False) weans, whereas OAuth login (for_oauth_login=True) checks out sealed Google cookies!
        pdir = root / "bots/chatgpt-web/profiles/acct_gf"
        GSV.inject_plaintext_cookies_v10(
            pdir,
            [],
            extra_app_cookies=[
                {"name": "__Secure-next-auth.session-token", "value": "oai-old", "domain": ".chatgpt.com", "path": "/", "secure": True, "httpOnly": True, "expires": now + 86400},
            ],
            flush_sqlite=False,
        )
        assert GWS_SHARED.prepare_v10_profile_cookies(root, "chatgpt-web", "acct_gf", pdir, email_hint=canon, for_oauth_login=False) == []
        oauth_cks = GWS_SHARED.prepare_v10_profile_cookies(root, "chatgpt-web", "acct_gf", pdir, email_hint=canon, for_oauth_login=True)
        assert any(c["name"] == "SID" and c["value"] == "sid-gf1" for c in oauth_cks)

        # Fake Playwright Context & Page to verify Gmail-first warm-up checks in rotated 1PSIDTS immediately
        class _FakePage:
            def __init__(self, target_url: str, body: str):
                self.url = "about:blank"
                self.visited: list[str] = []
                self._target_url = target_url
                self._body = body

            def goto(self, u: str, **_kw):
                self.visited.append(u)
                self.url = self._target_url

            def wait_for_timeout(self, _ms: int):
                pass

            def inner_text(self, _sel: str):
                return self._body

        class _FakeCtx:
            def __init__(self, rotated_ts: str):
                self._ts = rotated_ts

            def cookies(self, _urls=None):
                return [
                    {"name": "SID", "value": "sid-gf1", "domain": ".google.com", "path": "/", "secure": True, "httpOnly": False, "expires": now + 90000},
                    {"name": "__Secure-1PSID", "value": "p1-gf1", "domain": ".google.com", "path": "/", "secure": True, "httpOnly": True, "expires": now + 90000},
                    {"name": "__Secure-1PSIDTS", "value": self._ts, "domain": ".google.com", "path": "/", "secure": True, "httpOnly": True, "expires": now + 7200},
                ]

        pg_ok = _FakePage("https://mail.google.com/mail/u/1/#inbox", "Inbox Primary Compose")
        ctx_ok = _FakeCtx("ts-gf1-rotated-by-gmail-warm")
        w_ok = GWS_SHARED.warm_sealed_gmail_in_context(root, ctx_ok, pg_ok, canon, pool="workbuddy", acct="cb-gf")
        assert w_ok["ok"] is True and w_ok["signed_out"] is False
        assert pg_ok.visited == ["https://mail.google.com/mail/u/1/#inbox"]
        ms_after, _ = GSV.load_master_vault_cookies(root, canon)
        assert {(c["domain"], c["name"]): c["value"] for c in ms_after}[(".google.com", "__Secure-1PSIDTS")] == "ts-gf1-rotated-by-gmail-warm"

        # Signed-out redirect revokes fake-green seal status immediately
        pg_dead = _FakePage("https://accounts.google.com/AccountChooser?continue=https://mail.google.com", "Signed out")
        w_dead = GWS_SHARED.warm_sealed_gmail_in_context(root, ctx_ok, pg_dead, canon, pool="workbuddy", acct="cb-gf")
        assert w_dead["ok"] is False and w_dead["signed_out"] is True
        st_dead = GSV.compute_seal_status(root, canon)
        assert st_dead["permanently_sealed"] is False and st_dead["seal_level"] != "sealed"




def test_probe_google_session_via_http_valid_and_revoked(tmp_path):
    from unittest import mock
    import io

    root = tmp_path
    canon = "validprobe@gmail.com"
    now = int(time.time())
    GSV.save_master_vault_cookies(
        root,
        canon,
        [
            {"name": "SID", "value": "sid-dot", "domain": ".google.com", "path": "/", "expires": now + 86400},
            {"name": "SID", "value": "sid-acc", "domain": "accounts.google.com", "path": "/", "expires": now + 86400},
            {"name": "__Secure-1PSID", "value": "p1-acc", "domain": ".google.com", "path": "/", "expires": now + 86400},
        ],
        source="pool:gmail",
        proxy_port=17922,
        verified_ok=True,
    )

    def _fake_opener_factory(payload_text: str):
        class _Resp(io.BytesIO):
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False
        class _Opener:
            def open(self, req, timeout=10.0):
                # Cookie header must dedupe SID preferring accounts.google.com
                ck = req.get_header("Cookie") or ""
                assert "SID=sid-acc" in ck
                assert "SID=sid-dot" not in ck
                return _Resp(payload_text.encode("utf-8"))
        return _Opener()

    valid_json = ')]}\'\n["gaia.l.a.r",[["gaia.l.a",1,"User","validprobe@gmail.com","",1,1,0,null,1,"123",null,null,null,null,1,"User"]]]'
    with mock.patch("urllib.request.build_opener", return_value=_fake_opener_factory(valid_json)):
        res_ok = GSV.probe_google_session_via_http(root, canon)
    assert res_ok["checked"] is True and res_ok["valid_session"] is True and res_ok["status"] == "valid"

    revoked_json = ')]}\'\n["gaia.l.a.r",[["gaia.l.a",1,"User","validprobe@googlemail.com","",1,1,0,null,0,"123",null,null,null,null,1,"User"]]]'
    with mock.patch("urllib.request.build_opener", return_value=_fake_opener_factory(revoked_json)):
        res_bad = GSV.probe_google_session_via_http(root, canon)
    assert res_bad["checked"] is True and res_bad["valid_session"] is False and res_bad["status"] == "revoked"


def test_rebalance_crowded_proxy_pins_preserves_verified_and_syncs_pools(tmp_path):
    from unittest import mock

    root = tmp_path
    now = int(time.time())
    # 1 verified_ok account on 17949 + 2 unverified accounts crammed on 17949
    for idx, (em, ver) in enumerate([
        ("keepok@gmail.com", True),
        ("crowd1@gmail.com", False),
        ("crowd2@gmail.com", False),
    ]):
        GSV.save_master_vault_cookies(
            root,
            em,
            [{"name": "SID", "value": f"sid-{idx}", "domain": ".google.com", "path": "/", "expires": now + 86400}],
            source="pool:gmail",
            proxy_port=17949,
            proxy_node="US-49",
            verified_ok=ver,
        )
    # Seed stale 17955 in bots/zemith/state/accounts-status.json for crowd1
    zdir = root / "bots/zemith"
    (zdir / "state").mkdir(parents=True)
    (zdir / "config.json").write_text(
        json.dumps({"pool": "zemith", "accounts": [{"name": "crowd_1", "email": "crowd1@gmail.com", "proxy_port": 17955}]}),
        encoding="utf-8",
    )
    (zdir / "state/accounts-status.json").write_text(
        json.dumps({"accounts": {"crowd_1": {"state": "invalid", "proxy_port": 17955}}}),
        encoding="utf-8",
    )

    node_map = {17949: "🇺🇸美国49", 17950: "🇺🇸美国50", 17951: "🇺🇸美国51"}
    with mock.patch.object(GSV, "_listening_clash_ports", return_value=[17949, 17950, 17951]), \
         mock.patch.object(GSV, "_load_clash_port_node_map", return_value=node_map):
        out = GSV.rebalance_crowded_proxy_pins(root, max_per_port=1, preserve_verified_ok=True)

    assert out["ok"] is True and out["moved"] == 2
    assert GSV.resolve_pinned_proxy(root, "keepok@gmail.com", auto_assign=False)["proxy_port"] == 17949
    p1 = GSV.resolve_pinned_proxy(root, "crowd1@gmail.com", auto_assign=False)["proxy_port"]
    p2 = GSV.resolve_pinned_proxy(root, "crowd2@gmail.com", auto_assign=False)["proxy_port"]
    assert {p1, p2} == {17950, 17951}
    z_cfg = json.loads((zdir / "config.json").read_text(encoding="utf-8"))
    z_st = json.loads((zdir / "state/accounts-status.json").read_text(encoding="utf-8"))
    assert z_cfg["accounts"][0]["proxy_port"] == p1
    assert z_st["accounts"]["crowd_1"]["proxy_port"] == p1



def test_normalize_chrome_profile_forces_restore_5_and_purges_sessions():
    import google_web_sso as gws

    with tempfile.TemporaryDirectory() as td:
        pdir = Path(td) / "prof_bloat"
        def_dir = pdir / "Default"
        sess_dir = def_dir / "Sessions"
        sess_dir.mkdir(parents=True)
        (sess_dir / "Tabs_12345").write_bytes(b"tabs" * 100)
        (sess_dir / "Session_67890").write_bytes(b"sess" * 100)
        (def_dir / "Current Tabs").write_bytes(b"legacy")
        (def_dir / "Cookies").write_bytes(b"keep-cookies")
        (def_dir / "Local Storage").mkdir(parents=True)
        (def_dir / "Local Storage" / "LOCK").write_text("keep", encoding="utf-8")
        (def_dir / "Preferences").write_text(
            json.dumps({
                "profile": {"exit_type": "Crashed", "exited_cleanly": False},
                "session": {"restore_on_startup": 1, "startup_urls": ["https://mail.google.com/"]},
            }),
            encoding="utf-8",
        )
        res = GSV.normalize_chrome_profile_for_launch(pdir, clean_locks=True, reset_crash_state=True)
        assert res["ok"] and res["prefs_fixed"] and res["sessions_purged"] >= 2
        pdoc = json.loads((def_dir / "Preferences").read_text(encoding="utf-8"))
        assert pdoc["session"]["restore_on_startup"] == 5
        assert "startup_urls" not in pdoc["session"]
        assert pdoc["profile"]["exit_type"] == "Normal"
        assert not sess_dir.exists()
        assert not (def_dir / "Current Tabs").exists()
        assert (def_dir / "Cookies").read_bytes() == b"keep-cookies"
        assert (def_dir / "Local Storage" / "LOCK").is_file()

        class _FakePg:
            def __init__(self, url):
                self.url = url
                self.closed = False
            def is_closed(self):
                return self.closed
            def close(self):
                self.closed = True

        class _FakeCtx:
            def __init__(self, pages):
                self.pages = pages

        p_blank1 = _FakePg("about:blank")
        p_real = _FakePg("https://gemini.google.com/app")
        p_blank2 = _FakePg("about:blank")
        p_dup = _FakePg("https://gemini.google.com/app")
        ctx = _FakeCtx([p_blank1, p_real, p_blank2, p_dup])
        assert gws.trim_startup_extra_pages(ctx, max_keep=1) == 3
        assert not p_real.closed and p_blank1.closed and p_blank2.closed and p_dup.closed


def test_probe_clash_sends_padded_https_headers_and_ensure_live_proxy_falls_back_from_broken_aim_nodes():
    import tempfile
    from unittest import mock
    import google_sso_vault as GSV

    seen_reqs = []
    GSV._PROXY_HEALTH_CACHE.pop(17959, None)
    with (
        mock.patch.object(GSV, "_load_clash_port_node_map", return_value={17959: "🇯🇵AWS日本01 | 电信移动联通推荐"}),
        mock.patch.object(GSV.socket, "create_connection"),
        mock.patch("urllib.request.build_opener") as m_op,
    ):
        def _open(req, timeout=2.5):
            if hasattr(req, "header_items"):
                seen_reqs.append((req.full_url, dict(req.header_items())))
            resp = mock.MagicMock()
            resp.status = 204
            resp.__enter__ = lambda s: s
            resp.__exit__ = lambda s, *a: None
            return resp
        m_op.return_value.open.side_effect = _open
        st = GSV.probe_clash_proxy_port(17959, check_geo=False, check_ai_mode=False, force_refresh=True)
    assert st["ok"] is True
    assert any(len(hdrs.get("X-proxy-probe-pad", "")) >= 2000 for _u, hdrs in seen_reqs), seen_reqs

    # When prefer_us=True and all non-AIM-blocked nodes fail connectivity, fallback must probe remaining ports
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        canon = "fallback_user@gmail.com"
        GSV._atomic_write_json(GSV.pinned_proxy_path(root, canon), {
            "email": canon, "slug": "fallback_user", "proxy_port": 17959, "proxy_url": "http://127.0.0.1:17959", "proxy_node": "🇯🇵AWS日本01"
        })
        def _fake_probe(p, **_kw):
            if p == 17915:
                return {"ok": True, "country": "US", "port": p, "node": "🇺🇸美国圣何塞03-0.1倍", "ai_mode_ok": False, "is_cloud": False}
            return {"ok": False, "country": "JP", "port": p, "node": "🇯🇵AWS日本01", "ai_mode_ok": False, "is_cloud": True}
        with (
            mock.patch.object(GSV, "_listening_clash_ports", return_value=[17959, 17915]),
            mock.patch.object(GSV, "_load_clash_port_node_map", return_value={17959: "🇯🇵AWS日本01 | 电信移动联通推荐", 17915: "🇺🇸美国圣何塞03-0.1倍"}),
            mock.patch.object(GSV, "probe_clash_proxy_port", side_effect=_fake_probe),
        ):
            out = GSV.ensure_live_proxy_for_email(root, canon, prefer_us=True, check_connectivity=True)
        assert out["proxy_port"] == 17915, f"expected fallback to working 17915, got {out}"
