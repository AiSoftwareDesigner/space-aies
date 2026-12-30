#!/usr/bin/env python3
"""Unit tests for minimal Redroid lifecycle and Mobile Chrome session import."""
from __future__ import annotations

import json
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


class TestRedroidMobileChromeHelpers(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tmpdir.name)
        (self.root / "runtime/state").mkdir(parents=True, exist_ok=True)
        (self.root / "bots/google-media/profiles/acct1").mkdir(parents=True, exist_ok=True)
        (self.root / "bots/google-media/profiles/acct1.email").write_text("demo.user@gmail.com\n", encoding="utf-8")

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_pick_online_android_serial_prefers_redroid_and_reconnects(self):
        calls = []

        def fake_list(_adb):
            calls.append("list")
            if len(calls) == 1:
                return []
            return [{"serial": pools.DEFAULT_REDROID_SERIAL, "state": "device"}]

        with mock.patch.object(pools, "_list_adb_devices_sync", side_effect=fake_list), \
             mock.patch.object(pools, "_redroid_container_state_sync", return_value={"exists": True, "running": True, "cid": "abc", "memory_mb": 700, "anon_mb": 420}), \
             mock.patch.object(pools, "_run_adb_sync", return_value=(0, "connected")) as m_adb:
            serial, state, _ = pools._pick_online_android_serial("/usr/bin/adb")
            self.assertEqual(serial, pools.DEFAULT_REDROID_SERIAL)
            self.assertEqual(state, "device")
            self.assertTrue(any("connect" in c[0][1] for c in m_adb.call_args_list))


    def test_pick_online_android_serial_ignores_foreign_probe_when_redroid_stopped(self):
        with mock.patch.object(pools, "_list_adb_devices_sync", return_value=[{"serial": "127.0.0.1:15558", "state": "device"}]),              mock.patch.object(pools, "_redroid_container_state_sync", return_value={"exists": True, "running": False, "cid": "", "memory_mb": 0, "anon_mb": 0}):
            serial, state, _ = pools._pick_online_android_serial("/usr/bin/adb")
            self.assertEqual(serial, "")
            self.assertEqual(state, "offline")

    def test_pick_online_android_serial_ignores_foreign_loopback_when_redroid_absent(self):
        with mock.patch.object(pools, "_list_adb_devices_sync", return_value=[{"serial": "127.0.0.1:15558", "state": "device"}]), \
             mock.patch.object(pools, "_redroid_container_state_sync", return_value={"exists": False, "running": False, "cid": "", "memory_mb": 0, "anon_mb": 0}):
            serial, state, _ = pools._pick_online_android_serial("/usr/bin/adb")
            self.assertEqual(serial, "")
            self.assertEqual(state, "offline")


    def test_android_cdp_inject_prefers_fresh_tab_and_closes_stale_tabs(self):
        opened_urls = []
        sent_cmds = []

        class _FakeResp:
            def __init__(self, payload: bytes):
                self._payload = payload
            def read(self):
                return self._payload
            def close(self):
                pass

        class _FakeOpener:
            def open(self, url_or_req, timeout=4.0):
                u = url_or_req if isinstance(url_or_req, str) else url_or_req.full_url
                opened_urls.append(u)
                if u.endswith("/json/list"):
                    return _FakeResp(json.dumps([
                        {"id": "0", "type": "page", "url": "https://myaccount.google.com/", "webSocketDebuggerUrl": "ws://127.0.0.1:1/devtools/page/0"},
                    ]).encode("utf-8"))
                if "/json/new?" in u:
                    return _FakeResp(json.dumps({
                        "id": "99", "type": "page", "url": "about:blank", "webSocketDebuggerUrl": "ws://127.0.0.1:1/devtools/page/99",
                    }).encode("utf-8"))
                return _FakeResp(b"Target is closing")

        class _FakeSock:
            def __enter__(self):
                return self
            def __exit__(self, *_a):
                return False
            def sendall(self, _data):
                pass
            def recv(self, _n):
                return b"HTTP/1.1 101 Switching Protocols\r\n\r\n"

        def _fake_adb(_adb, args, timeout=6.0):
            if "cat /proc/net/unix" in " ".join(args):
                return 0, "@chrome_devtools_remote"
            return 0, ""

        def _fake_ws(_sock, cmds):
            sent_cmds.extend(cmds)
            return [{} for _ in cmds]

        with mock.patch.object(pools, "_run_adb_sync", side_effect=_fake_adb),              mock.patch("urllib.request.build_opener", return_value=_FakeOpener()),              mock.patch("socket.create_connection", return_value=_FakeSock()),              mock.patch.object(pools, "_cdp_ws_send_and_recv", side_effect=_fake_ws):
            cnt = pools._android_cdp_inject_and_navigate(
                "/usr/bin/adb",
                "127.0.0.1:15556",
                [{"name": "SID", "value": "v", "domain": ".google.com"}],
                "https://myaccount.google.com/",
            )
        self.assertEqual(cnt, 1)
        self.assertTrue(any("/json/new?about:blank" in u for u in opened_urls))
        self.assertTrue(any("/json/close/0" in u for u in opened_urls))
        methods = [m for m, _ in sent_cmds]
        self.assertEqual(methods, ["Network.clearBrowserCookies", "Network.setCookies", "Page.bringToFront", "Page.navigate"])

    def test_android_recovery_launch_and_stop_redroid(self):
        env_info = {
            "sdk_root": "",
            "emulator_bin": "",
            "adb_bin": "/usr/bin/adb",
            "docker_bin": "/usr/bin/docker",
            "redroid_container": pools.DEFAULT_REDROID_CONTAINER,
            "redroid_image": pools.DEFAULT_REDROID_IMAGE,
            "redroid_serial": pools.DEFAULT_REDROID_SERIAL,
            "redroid_ready": True,
            "avd_dir": str(self.root / "avd"),
            "avds": [],
            "default_avd": pools.DEFAULT_REDROID_CONTAINER,
            "apk_cached": "",
            "chrome_apk_cached": "/data/android/apk/x64_VanillaChromium.apk",
            "gmail_apk_cached": "/data/android/apk/Gmail.apk",
        }
        offline_status = {
            "ok": True, "backend": "redroid", "device_serial": pools.DEFAULT_REDROID_SERIAL,
            "device_state": "offline", "emulator_online": False, "boot_completed": False,
            "proxy_wired": False, "numberify_installed": False, "chrome_installed": False,
        }
        online_status = {
            "ok": True, "backend": "redroid", "device_serial": pools.DEFAULT_REDROID_SERIAL,
            "device_state": "device", "emulator_online": True, "boot_completed": True,
            "proxy_wired": True, "numberify_installed": False, "chrome_installed": True,
            "memory_mb": 680, "anon_mb": 420,
        }
        run_cmds = []

        def fake_subproc(cmd, **_kwargs):
            run_cmds.append(cmd)
            cp = mock.MagicMock()
            cp.returncode = 0
            cp.stdout = ""
            cp.stderr = ""
            return cp

        with mock.patch.object(pools, "_discover_android_env", return_value=env_info), \
             mock.patch.object(pools, "android_recovery_status", side_effect=[offline_status, online_status, online_status, offline_status]), \
             mock.patch.object(pools, "_ensure_binder_loaded_sync") as m_binder, \
             mock.patch.object(pools, "_redroid_container_state_sync", side_effect=[{"exists": False, "running": False}, {"exists": True, "running": True}]), \
             mock.patch.object(pools, "_prepare_redroid_post_boot_sync", return_value="") as m_prep, \
             mock.patch.object(pools, "_wire_emulator_clash_proxy_sync", return_value=(True, "127.0.0.1:7890")), \
             mock.patch.object(pools, "_run_adb_sync", return_value=(0, "")), \
             mock.patch.object(pools.subprocess, "run", side_effect=fake_subproc):
            res = pools.android_recovery_launch(self.root, wait_boot=True, install_numberify=False)
            self.assertTrue(res["ok"])
            self.assertTrue(res["started_new"])
            m_binder.assert_called_once()
            m_prep.assert_called_once()
            docker_run = next(c for c in run_cmds if "run" in c)
            self.assertIn(pools.DEFAULT_REDROID_IMAGE, docker_run)
            self.assertIn(f"--memory={pools.DEFAULT_REDROID_MEM_LIMIT}", docker_run)

            stop_res = pools.android_recovery_stop(self.root)
            self.assertTrue(stop_res["ok"])
            self.assertTrue(stop_res["stopped"])
            self.assertTrue(any("stop" in c for c in run_cmds))

    def test_android_import_account_session_injects_vault_cookies_and_pinned_proxy(self):
        fake_cookies = [
            {"name": "SID", "value": "sid123", "domain": ".google.com", "path": "/", "secure": True, "httpOnly": False},
            {"name": "__Secure-1PSID", "value": "psid123", "domain": ".google.com", "path": "/", "secure": True, "httpOnly": True},
        ]
        online_status = {
            "ok": True, "backend": "redroid", "device_serial": pools.DEFAULT_REDROID_SERIAL,
            "device_state": "device", "emulator_online": True, "boot_completed": True,
            "proxy_wired": True, "chrome_installed": True, "numberify_installed": False,
        }
        with mock.patch.object(pools.gsv, "load_master_vault_cookies", return_value=(fake_cookies, {"valid_auth": True})), \
             mock.patch.object(pools.gsv, "resolve_pinned_proxy", return_value={"proxy_port": 17949}), \
             mock.patch.object(pools, "_tcp_listening", return_value=True), \
             mock.patch.object(pools, "android_recovery_status", return_value=online_status), \
             mock.patch.object(pools, "_discover_android_env", return_value={"adb_bin": "/usr/bin/adb"}), \
             mock.patch.object(pools, "_wire_emulator_clash_proxy_sync", return_value=(True, "127.0.0.1:17949")) as m_wire, \
             mock.patch.object(pools, "_android_cdp_inject_and_navigate", return_value=2) as m_cdp:
            res = pools.android_import_account_session(
                self.root,
                pool="google-media",
                account="acct1",
                target_url="https://myaccount.google.com/?hl=en",
            )
            self.assertTrue(res["ok"])
            self.assertEqual(res["email"], "demouser@gmail.com")
            self.assertEqual(res["proxy_port"], 17949)
            self.assertEqual(res["cookie_count"], 2)
            m_wire.assert_called_once_with("/usr/bin/adb", pools.DEFAULT_REDROID_SERIAL, proxy_port=17949, root=self.root)
            m_cdp.assert_called_once()
            sess_file = self.root / "runtime/state/android_chrome_session.json"
            self.assertTrue(sess_file.is_file())
            saved = json.loads(sess_file.read_text(encoding="utf-8"))
            self.assertEqual(saved["email"], "demouser@gmail.com")
            self.assertEqual(saved["proxy_port"], 17949)

    def test_adb_packages_contains_avoids_gms_gmail_substring_collision(self):
        out = "package:com.google.android.gms\npackage:com.google.android.gsf\npackage:org.chromium.chrome\n"
        self.assertTrue(pools._adb_packages_contains(out, pools.GMS_PACKAGE))
        self.assertFalse(pools._adb_packages_contains(out, pools.GMAIL_PACKAGE))
        self.assertTrue(pools._adb_packages_contains(out + "package:com.google.android.gm\n", pools.GMAIL_PACKAGE))

    def test_android_recovery_launch_app_gmail_and_add_google_account(self):
        online_status = {
            "ok": True,
            "backend": "redroid",
            "device_serial": pools.DEFAULT_REDROID_SERIAL,
            "device_state": "device",
            "emulator_online": True,
            "boot_completed": True,
            "proxy_wired": True,
            "chrome_installed": True,
            "gms_installed": True,
            "gmail_installed": True,
            "numberify_installed": False,
        }
        with mock.patch.object(pools.gsv, "resolve_pinned_proxy", return_value={"proxy_port": 17949}),              mock.patch.object(pools, "_tcp_listening", return_value=True),              mock.patch.object(pools, "android_recovery_status", return_value=online_status),              mock.patch.object(pools, "_discover_android_env", return_value={"adb_bin": "/usr/bin/adb"}),              mock.patch.object(pools, "_wire_emulator_clash_proxy_sync", return_value=(True, "tproxy->127.0.0.1:17949")) as m_wire,              mock.patch.object(pools, "_run_adb_sync", return_value=(0, "Starting")) as m_adb:
            r1 = pools.android_recovery_launch_app(self.root, app="gmail", pool="google-media", account="acct1")
            self.assertTrue(r1["ok"])
            self.assertEqual(r1["proxy_port"], 17949)
            m_wire.assert_called_with("/usr/bin/adb", pools.DEFAULT_REDROID_SERIAL, proxy_port=17949, root=self.root)
            self.assertIn(pools.GMAIL_PACKAGE, " ".join(m_adb.call_args[0][1]))

            r2 = pools.android_recovery_launch_app(self.root, app="add_google_account", pool="google-media", account="acct1")
            self.assertTrue(r2["ok"])
            self.assertIn("AccountIntroActivity", " ".join(m_adb.call_args[0][1]))



    def test_resolve_mobile_target_url_covers_all_platforms(self):
        self.assertEqual(pools._resolve_mobile_target_url("google-media", "kaggle", ""), "https://www.kaggle.com/settings/account")
        self.assertEqual(pools._resolve_mobile_target_url("google-media", "colab", ""), "https://colab.research.google.com/?hl=en")
        self.assertEqual(pools._resolve_mobile_target_url("google-media", "flow", ""), "https://labs.google/fx/tools/flow")
        self.assertEqual(pools._resolve_mobile_target_url("claude", "", ""), "https://claude.ai/")
        self.assertEqual(pools._resolve_mobile_target_url("cursor", "", ""), "https://cursor.com/dashboard")
        self.assertEqual(pools._resolve_mobile_target_url("aistudio", "", ""), "https://aistudio.google.com/apikey")
        self.assertEqual(pools._resolve_mobile_target_url("onemin", "", ""), "https://app.1min.ai/")
        self.assertEqual(pools._resolve_mobile_target_url("email", "", ""), "https://mail.google.com/mail/u/0/#inbox")
        self.assertEqual(
            pools._resolve_mobile_target_url("claude", "claude", "", live_url="https://claude.ai/chat/123"),
            "https://claude.ai/chat/123",
        )

    def test_import_captures_live_desktop_cdp_solidifies_vault_and_restores(self):
        online_status = {
            "ok": True, "backend": "redroid", "device_serial": pools.DEFAULT_REDROID_SERIAL,
            "device_state": "device", "emulator_online": True, "boot_completed": True,
            "proxy_wired": True, "chrome_installed": True, "gms_installed": True,
            "gmail_installed": True, "numberify_installed": False, "clash_port": 17949,
        }
        claude_prof = self.root / "bots/claude/profiles/emms"
        claude_prof.mkdir(parents=True, exist_ok=True)
        (self.root / "bots/claude/profiles/emms.email").write_text("emms@gmail.com\n", encoding="utf-8")

        live_cap = {
            "cookies": [{"name": "sessionKey", "value": "sk-ant-1", "domain": ".claude.ai", "path": "/", "secure": True, "httpOnly": True}],
            "origins": [{"origin": "https://claude.ai", "localStorage": [{"name": "org_id", "value": "org123"}]}],
            "current_url": "https://claude.ai/new",
        }
        fake_flow = {
            "flow_id": "flow-claude-emms-1",
            "pool": "claude",
            "account": "emms",
            "email": "emms@gmail.com",
            "platform": "claude",
            "target_url": "https://claude.ai/",
            "current_url": "https://claude.ai/new",
            "cdp_port": 49123,
            "proxy_url": "http://127.0.0.1:17949",
            "profile_dir": str(claude_prof),
            "cloned_readonly": False,
            "state": "needs_human",
            "_torn_down": False,
        }

        import desktop_login_flow as dlf  # type: ignore
        with mock.patch.dict(dlf._FLOWS, {"flow-claude-emms-1": fake_flow}, clear=False), \
             mock.patch.object(pools, "_extract_cdp_cookies_and_origins", return_value=live_cap), \
             mock.patch.object(pools, "_tcp_listening", return_value=True), \
             mock.patch.object(pools, "android_recovery_status", return_value=online_status), \
             mock.patch.object(pools, "_discover_android_env", return_value={"adb_bin": "/usr/bin/adb"}), \
             mock.patch.object(pools, "_wire_emulator_clash_proxy_sync", return_value=(True, "tproxy->127.0.0.1:17949")), \
             mock.patch.object(pools, "_android_cdp_inject_and_navigate", return_value=1) as m_inj:
            res = pools.android_import_account_session(self.root, pool="claude", account="emms")
            self.assertTrue(res["ok"])
            self.assertTrue(res["solidified"])
            self.assertTrue(res["from_live_cdp"])
            self.assertEqual(res["target_url"], "https://claude.ai/new")
            self.assertEqual(res["origin_count"], 1)
            # Host storage_state.json also solidified from live CDP
            sf = claude_prof / "storage_state.json"
            self.assertTrue(sf.is_file())
            # Domain-preserving replace used instead of full wipe
            self.assertFalse(m_inj.call_args.kwargs["clear_all"])
            self.assertIn("claude.ai", m_inj.call_args.kwargs["replace_domains"])

            # Mobile emulator vault persisted cleanly
            idx = pools._load_mobile_vault_index(self.root)
            self.assertEqual(idx["active_key"], res["key"])
            slot = pools._load_mobile_vault_slot(self.root, res["key"])
            self.assertEqual(slot["origins"][0]["localStorage"][0]["value"], "org123")

            # Restore from solidified vault works seamlessly
            res_rest = pools.android_restore_mobile_session(self.root, key=res["key"])
            self.assertTrue(res_rest["ok"])
            self.assertTrue(res_rest["solidified"])
            self.assertEqual(res_rest["target_url"], "https://claude.ai/new")

    def test_capture_mobile_session_solidifies_phone_state_and_host(self):
        online_status = {
            "ok": True, "backend": "redroid", "device_serial": pools.DEFAULT_REDROID_SERIAL,
            "device_state": "device", "emulator_online": True, "boot_completed": True,
            "proxy_wired": True, "chrome_installed": True, "clash_port": 17949,
        }
        prof = self.root / "bots/deepseek-web/profiles/acct1"
        prof.mkdir(parents=True, exist_ok=True)
        phone_cap = {
            "cookies": [{"name": "ds_sess", "value": "v1", "domain": ".deepseek.com", "path": "/", "secure": True}],
            "origins": [{"origin": "https://chat.deepseek.com", "localStorage": [{"name": "userToken", "value": "tok1"}]}],
            "current_url": "https://chat.deepseek.com/",
        }
        with mock.patch.object(pools, "android_recovery_status", return_value=online_status), \
             mock.patch.object(pools, "_discover_android_env", return_value={"adb_bin": "/usr/bin/adb"}), \
             mock.patch.object(pools, "_run_adb_sync", return_value=(0, "ok")), \
             mock.patch.object(pools, "_extract_cdp_cookies_and_origins", return_value=phone_cap):
            cap_res = pools.android_capture_mobile_session(self.root, pool="deepseek-web", account="acct1")
            self.assertTrue(cap_res["ok"])
            self.assertTrue(cap_res["solidified"])
            self.assertTrue(cap_res["synced_host"])
            self.assertTrue((prof / "storage_state.json").is_file())
            self.assertEqual(cap_res["origin_count"], 1)

class TestRedroidUiRoutes(AioHTTPTestCase):
    async def get_application(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tmpdir.name)
        for d in ("bots", "state", "logs", "rules", "team/constitution", "workspace", "bin"):
            (self.root / d).mkdir(parents=True, exist_ok=True)
        (self.root / "bots.json").write_text("[]", encoding="utf-8")
        self.dist = self.root / "dist"
        self.dist.mkdir()
        (self.dist / "index.html").write_text("<html></html>", encoding="utf-8")
        self.app_inst = ui_server.AiGroupChatUiApp(self.root, static_dir=self.dist, override_token="test-token-123")
        return self.app_inst.build_app()

    async def tearDownAsync(self) -> None:
        self.tmpdir.cleanup()
        await super().tearDownAsync()

    @unittest_run_loop
    async def test_android_stop_and_import_session_routes(self):
        hdr = {"Authorization": "Bearer test-token-123"}
        with mock.patch.object(pools, "android_recovery_stop", return_value={"ok": True, "stopped": True, "status": {"emulator_online": False}}) as m_stop:
            r_stop = await self.client.post("/api/pools/android-recovery/stop", headers=hdr, json={"proxy_port": 7890})
            self.assertEqual(r_stop.status, 200)
            d_stop = await r_stop.json()
            self.assertTrue(d_stop["stopped"])
            m_stop.assert_called_once()

        with mock.patch.object(pools, "android_import_account_session", return_value={"ok": True, "email": "u@gmail.com", "proxy_port": 17948, "cookie_count": 55, "status": {"emulator_online": True}}) as m_imp:
            r_imp = await self.client.post(
                "/api/pools/android-recovery/import-session",
                headers=hdr,
                json={"pool": "google-media", "account": "acct1", "url": "https://myaccount.google.com/"},
            )
            self.assertEqual(r_imp.status, 200)
            d_imp = await r_imp.json()
            self.assertEqual(d_imp["email"], "u@gmail.com")
            self.assertEqual(d_imp["cookie_count"], 55)
            m_imp.assert_called_once()

        with mock.patch.object(pools, "android_recovery_launch_app", return_value={"ok": True, "app": "gmail", "proxy_port": 17949, "status": {"emulator_online": True, "gms_installed": True, "gmail_installed": True}}) as m_app:
            r_app = await self.client.post(
                "/api/pools/android-recovery/launch-app",
                headers=hdr,
                json={"app": "gmail", "pool": "google-media", "account": "acct1"},
            )
            self.assertEqual(r_app.status, 200)
            d_app = await r_app.json()
            self.assertEqual(d_app["app"], "gmail")
            self.assertEqual(d_app["proxy_port"], 17949)
            m_app.assert_called_once()

        with mock.patch.object(pools, "android_restore_mobile_session", return_value={"ok": True, "key": "claude__emms", "solidified": True, "status": {"emulator_online": True}}) as m_res, \
             mock.patch.object(pools, "android_capture_mobile_session", return_value={"ok": True, "key": "deepseek-web__acct1", "solidified": True, "cookie_count": 3, "status": {"emulator_online": True}}) as m_cap:
            r_res = await self.client.post("/api/pools/android-recovery/restore-session", headers=hdr, json={"key": "claude__emms"})
            self.assertEqual(r_res.status, 200)
            self.assertEqual((await r_res.json())["key"], "claude__emms")
            m_res.assert_called_once()

            r_cap = await self.client.post("/api/pools/android-recovery/capture-session", headers=hdr, json={"pool": "deepseek-web", "account": "acct1"})
            self.assertEqual(r_cap.status, 200)
            self.assertEqual((await r_cap.json())["cookie_count"], 3)
            m_cap.assert_called_once()

if __name__ == "__main__":
    unittest.main()
