import asyncio
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from aiohttp import WSMsgType
from aiohttp.test_utils import AioHTTPTestCase, unittest_run_loop

ROOT = Path(__file__).resolve().parents[2]
UI_DIR = ROOT / "ui"
SHARED_DIR = ROOT / "bots" / "shared"
for p in (str(UI_DIR), str(SHARED_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import pools_helper as pools  # type: ignore
import google_web_sso as gsv  # type: ignore
import server as ui_server  # type: ignore


class MultiVdeskIsolationUnitTests(unittest.TestCase):
    def setUp(self) -> None:
        pools.reset_recovery_handoff_coordinator(max_slots=4)

    def tearDown(self) -> None:
        pools.reset_recovery_handoff_coordinator()

    def test_concurrent_multi_vdesk_distinct_displays_no_queue(self) -> None:
        waited: list[str] = []
        ctxs = []
        with mock.patch.object(pools, "_ensure_xvfb_display", return_value=(True, None)),              mock.patch.object(pools, "_teardown_xvfb_display"),              mock.patch.object(pools, "_cleanup_stale_x11_socket", return_value=True):
            with pools.acquire_recovery_handoff_slot(
                job_id="j-agy", pool="antigravity", account="acctA",
                resource_key="/tmp/prof-agy-a", on_wait=lambda: waited.append("agy"),
            ) as c1, pools.acquire_recovery_handoff_slot(
                job_id="j-wb", pool="workbuddy", account="acctB",
                resource_key="/tmp/prof-wb-b", on_wait=lambda: waited.append("wb"),
            ) as c2, pools.acquire_recovery_handoff_slot(
                job_id="j-gm", pool="gmail", account="acctC",
                resource_key="/tmp/prof-gm-c", on_wait=lambda: waited.append("gm"),
            ) as c3:
                ctxs = [c1, c2, c3]
                self.assertEqual(waited, [])
                displays = {c.display for c in ctxs}
                targets = {c.target for c in ctxs}
                self.assertEqual(len(displays), 3)
                self.assertEqual(len(targets), 3)
                for c in ctxs:
                    self.assertTrue(c.target.startswith(f"vdesk:{c.display[1:]}:"))
                snap = pools.get_recovery_handoff_snapshot(include_x98_windows=False)
                self.assertEqual(snap["active_count"], 3)
                self.assertEqual(snap["max_slots"], 4)
                self.assertEqual(len(snap["holders"]), 3)
                self.assertEqual(len(pools.list_active_vdesk_targets()), 3)
        self.assertEqual(pools.list_active_vdesk_targets(), [])

    def test_same_resource_key_serializes_no_profile_crosstalk(self) -> None:
        with mock.patch.object(pools, "_ensure_xvfb_display", return_value=(True, None)),              mock.patch.object(pools, "_teardown_xvfb_display"),              mock.patch.object(pools, "_cleanup_stale_x11_socket", return_value=True):
            waited_same = threading.Event()
            same_entered = threading.Event()
            release_first = threading.Event()
            order: list[str] = []

            def _first():
                with pools.acquire_recovery_handoff_slot(
                    job_id="j-1", pool="workbuddy", account="acct11",
                    resource_key="/tmp/same-prof",
                ):
                    order.append("first_enter")
                    release_first.wait(timeout=3.0)
                    order.append("first_exit")

            def _same_second():
                with pools.acquire_recovery_handoff_slot(
                    job_id="j-2", pool="workbuddy", account="acct11",
                    resource_key="/tmp/same-prof",
                    on_wait=lambda: waited_same.set(),
                ):
                    same_entered.set()
                    order.append("second_same_enter")

            t1 = threading.Thread(target=_first, daemon=True)
            t1.start()
            import time
            time.sleep(0.08)
            t2 = threading.Thread(target=_same_second, daemon=True)
            t2.start()
            self.assertTrue(waited_same.wait(timeout=2.0))
            self.assertFalse(same_entered.is_set())

            # Different profile must STILL acquire concurrently without waiting!
            diff_waited = []
            with pools.acquire_recovery_handoff_slot(
                job_id="j-3", pool="antigravity", account="nairavas057",
                resource_key="/tmp/diff-prof",
                on_wait=lambda: diff_waited.append("blocked"),
            ) as c3:
                self.assertEqual(diff_waited, [])
                self.assertTrue(c3.target.startswith("vdesk:"))
                snap = pools.get_recovery_handoff_snapshot(for_job_id="j-2", include_x98_windows=False)
                self.assertEqual(snap["wait_reason"], "profile_busy")
                self.assertEqual(snap["holder"]["job_id"], "j-1")

            release_first.set()
            t1.join(timeout=2.0)
            t2.join(timeout=2.0)
            self.assertTrue(same_entered.is_set())
            self.assertEqual(order, ["first_enter", "first_exit", "second_same_enter"])

    def test_vdesk_stale_and_reused_display_token_fails_closed(self) -> None:
        with mock.patch.object(pools, "_ensure_xvfb_display", return_value=(True, None)),              mock.patch.object(pools, "_teardown_xvfb_display"),              mock.patch.object(pools, "_cleanup_stale_x11_socket", return_value=True):
            with pools.acquire_recovery_handoff_slot(
                job_id="job-a", pool="workbuddy", account="acctA", resource_key="/tmp/a",
            ) as ctx_a:
                tok_a = ctx_a.target
                disp_a = ctx_a.display

            # Same display gets reused by Job B with a brand-new lease token
            with pools.acquire_recovery_handoff_slot(
                job_id="job-b", pool="antigravity", account="acctB", resource_key="/tmp/b",
            ) as ctx_b:
                self.assertEqual(ctx_b.display, disp_a)
                self.assertNotEqual(ctx_b.target, tok_a)

                # Old token MUST fail closed on capture & input without touching X11!
                with mock.patch.object(pools, "_grab_x11_jpeg") as m_grab:
                    with self.assertRaises(RuntimeError):
                        pools.capture_remote_frame(ROOT, tok_a)
                    m_grab.assert_not_called()

                with mock.patch.object(pools, "_xtest_pointer") as m_ptr:
                    with self.assertRaises(RuntimeError):
                        pools.dispatch_remote_input(ROOT, tok_a, {"type": "click", "x": 10, "y": 10})
                    m_ptr.assert_not_called()

                info_stale = pools.remote_desktop_info(ROOT, target=tok_a)
                self.assertFalse(info_stale["ok"])
                self.assertTrue(info_stale.get("lease_expired"))

                # New token resolves properly
                resolved_d, owner = pools._resolve_x11_target_display(ctx_b.target, require_active_lease=True)
                self.assertEqual(resolved_d, ctx_b.display)
                self.assertEqual(owner["job_id"], "job-b")

    def test_child_handoff_stdout_cannot_hijack_leased_vdesk(self) -> None:
        class _FakeProc:
            def __init__(self):
                import io
                self.pid = 999999
                self.returncode = 0
                self.stdout = io.StringIO(
                    "[acct1] [HANDOFF_REQUIRED] target=display0 display=:0 reason=fake-hijack\n"
                )
            def wait(self, timeout=None):
                return 0
            def poll(self):
                return 0

        events = []
        with tempfile.TemporaryDirectory() as td:
            tr = Path(td)
            bot_bin = tr / "bots" / "workbuddy" / "bin"
            bot_bin.mkdir(parents=True)
            (bot_bin / "gmail_oauth_login.py").write_text("# stub\n", encoding="utf-8")
            with mock.patch.object(pools, "_ensure_xvfb_display", return_value=(True, None)),                  mock.patch.object(pools, "_teardown_xvfb_display"),                  mock.patch.object(pools, "_cleanup_stale_x11_socket", return_value=True),                  mock.patch.object(pools.subprocess, "Popen", return_value=_FakeProc()),                  mock.patch.object(pools, "_focus_pid_x11_window"):
                with pools.acquire_recovery_handoff_slot(
                    job_id="j-wb", pool="workbuddy", account="acct1", resource_key="/tmp/wb1",
                ) as ctx:
                    pools._run_pool_slot_oauth_login(
                        tr, "workbuddy", "acct1", "a@gmail.com",
                        headful=True, wait_manual=True, display=ctx.display,
                        handoff_cb=lambda info: events.append(info),
                        slot_ctx=ctx,
                    )
                    req_ev = [e for e in events if e.get("handoff_phase") == "waiting_human"]
                    self.assertTrue(req_ev)
                    self.assertEqual(req_ev[0]["target"], ctx.target)
                    self.assertEqual(req_ev[0]["display"], ctx.display)

    def test_google_web_sso_guards_vdesk_displays(self) -> None:
        fake_env = b"PATH=/usr/bin\x00DISPLAY=:221\x00HOME=/home/ubuntu\x00"
        with mock.patch("builtins.open", mock.mock_open(read_data=fake_env)):
            with self.assertRaises(RuntimeError) as cm:
                gsv.assert_profile_not_agui_locked("/tmp/some-prof", live_pid=424242)
            self.assertIn(":221", str(cm.exception))


class MultiVdeskHttpAndWsTests(AioHTTPTestCase):
    async def get_application(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "state").mkdir(parents=True, exist_ok=True)
        self.token = "test-secret-token"
        self.srv = ui_server.AiGroupChatUiApp(self.root, override_token=self.token, trust_local=True)
        return self.srv.build_app()

    async def tearDownAsync(self):
        pools.reset_recovery_handoff_coordinator()
        self._tmp.cleanup()
        await super().tearDownAsync()

    @unittest_run_loop
    async def test_snapshot_input_and_ws_fail_closed_and_block_mismatch(self):
        pools.reset_recovery_handoff_coordinator(max_slots=4)
        hdr = {"Authorization": f"Bearer {self.token}"}
        stale = "vdesk:220:deadbeef1234"

        # 1. Snapshot returns 409 (never falls back to :98)
        r_snap = await self.client.get(f"/api/pools/remote-desktop/snapshot?target={stale}", headers=hdr)
        self.assertEqual(r_snap.status, 409)
        j_snap = await r_snap.json()
        self.assertTrue(j_snap.get("lease_expired"))

        # 2. Input returns 409
        r_inp = await self.client.post(
            "/api/pools/remote-desktop/input",
            headers=hdr,
            json={"target": stale, "event": {"type": "click", "x": 5, "y": 5}},
        )
        self.assertEqual(r_inp.status, 409)

        # 3. WS with expired lease sends lease_invalid error immediately
        async with self.client.ws_connect(f"/api/pools/remote-desktop/ws?target={stale}", headers=hdr) as ws:
            msg = await asyncio.wait_for(ws.receive(), timeout=2.0)
            self.assertEqual(msg.type, WSMsgType.TEXT)
            data = json.loads(msg.data)
            self.assertEqual(data.get("type"), "error")
            self.assertEqual(data.get("code"), "lease_invalid")

        # 4. Active WS blocks input whose target mismatches connection target
        with mock.patch.object(pools, "_ensure_xvfb_display", return_value=(True, None)),              mock.patch.object(pools, "_teardown_xvfb_display"),              mock.patch.object(pools, "_cleanup_stale_x11_socket", return_value=True),              mock.patch.object(pools, "capture_remote_frame", return_value={
                 "unchanged": False, "raw_hash": "h1", "jpeg": b"\xff\xd8\xff\xd9",
                 "width": 100, "height": 100, "device_width": 100, "device_height": 100,
                 "display": ":220",
             }),              mock.patch.object(pools, "dispatch_remote_input") as m_disp:
            with pools.acquire_recovery_handoff_slot(
                job_id="ws-j1", pool="workbuddy", account="acct1", resource_key="/tmp/ws1",
            ) as ctx:
                async with self.client.ws_connect(f"/api/pools/remote-desktop/ws?target={ctx.target}", headers=hdr) as ws:
                    # Send mismatched target input
                    await ws.send_json({
                        "type": "click",
                        "target": "vdesk:221:aaaaaaaaaaaa",
                        "x": 10,
                        "y": 10,
                    })
                    got_mismatch = False
                    for _ in range(5):
                        m = await asyncio.wait_for(ws.receive(), timeout=2.0)
                        if m.type == WSMsgType.TEXT:
                            d = json.loads(m.data)
                            if d.get("type") == "input_error" and d.get("code") == "target_mismatch":
                                got_mismatch = True
                                break
                    self.assertTrue(got_mismatch)
                    m_disp.assert_not_called()



class MultiVdeskRegressionTests(unittest.TestCase):
    def setUp(self) -> None:
        pools.reset_recovery_handoff_coordinator(max_slots=4)

    def tearDown(self) -> None:
        pools.reset_recovery_handoff_coordinator()

    def test_antigravity_resuming_keeps_vdesk_target_never_jumps_x98(self) -> None:
        import desktop_login_flow as dlf  # type: ignore

        events: list[dict] = []
        states = iter([
            {"flow": {"flow_id": "f-agy-1", "state": "needs_human", "human_reason_code": "two_factor", "human_banner": "请填 2FA", "logs": []}},
            {"flow": {"flow_id": "f-agy-1", "state": "verifying", "human_reason_code": "", "human_banner": "", "logs": []}},
            {"flow": {"flow_id": "f-agy-1", "state": "verified", "oauth_status": "ok", "logs": []}},
        ])

        def _fake_get(_fid):
            return next(states)

        with tempfile.TemporaryDirectory() as td:
            tr = Path(td)
            (tr / "bots/antigravity/profiles/m_view").mkdir(parents=True, exist_ok=True)
            with mock.patch.object(pools, "_ensure_xvfb_display", return_value=(True, None)),                  mock.patch.object(pools, "_teardown_xvfb_display"),                  mock.patch.object(pools, "_cleanup_stale_x11_socket", return_value=True),                  mock.patch.object(pools, "_has_valid_antigravity_oauth_token", return_value=True),                  mock.patch.object(pools, "_reclaim_non_daemon_oauth_profile_chrome"),                  mock.patch.object(pools.gsv, "_active_chrome_owns_profile", return_value=False),                  mock.patch.object(dlf, "start_login_flow", return_value={"flow": {"flow_id": "f-agy-1"}}) as m_start,                  mock.patch.object(dlf, "get_login_flow", side_effect=_fake_get),                  mock.patch.object(pools.time, "sleep"):
                ok, st, _msg = pools._run_antigravity_desktop_oauth_import(
                    tr, "m", "m@gmail.com",
                    interactive_handoff=True,
                    handoff_cb=lambda ev: events.append(dict(ev)),
                    job_id="agy-reg-1",
                )
            self.assertTrue(ok)
            self.assertEqual(st, "ok")
            start_payload = m_start.call_args.args[1]
            self.assertTrue(start_payload["target"].startswith("vdesk:"))
            waiting = [e for e in events if e.get("handoff_phase") == "waiting_human"]
            resuming = [e for e in events if e.get("handoff_phase") == "resuming"]
            self.assertTrue(waiting)
            self.assertTrue(resuming)
            for ev in waiting + resuming:
                self.assertEqual(ev["target"], start_payload["target"])
                self.assertEqual(ev["display"], start_payload["display"])
                self.assertNotEqual(ev["target"], "recovery")
                self.assertNotEqual(ev["display"], ":98")

    def test_workbuddy_fetch_auth_state_retries_direct_on_proxy_failure(self) -> None:
        import importlib.util

        wb_path = ROOT / "bots/workbuddy/bin/gmail_oauth_login.py"
        spec = importlib.util.spec_from_file_location("test_wb_oauth_mod", str(wb_path))
        wb_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(wb_mod)

        seen: list[tuple[str, str]] = []

        def _fake_http(url, headers, timeout=20.0, *, method="GET", body=None, proxy_mode="default", proxy_url=""):
            seen.append((url, proxy_mode))
            if proxy_mode in ("default", "explicit"):
                return 0, {"_error": "URLError: proxy busy"}
            if "workbuddy.ai" in url and proxy_mode == "direct":
                return 0, {"_error": "TimeoutError: blip"}
            if "codebuddy.ai" in url and proxy_mode == "direct":
                return 200, {"code": 0, "data": {"state": "st-1", "authUrl": "https://www.codebuddy.ai/login"}}
            return 0, {}

        with mock.patch.object(wb_mod, "_http_json", side_effect=_fake_http):
            data = wb_mod._fetch_auth_state(proxy_url="http://127.0.0.1:17999")
        self.assertEqual(data["state"], "st-1")
        self.assertTrue(any(pm == "direct" for _, pm in seen))

    def test_real_two_concurrent_xvfb_capture_and_clean_teardown(self) -> None:
        import shutil
        if not shutil.which("Xvfb"):
            self.skipTest("Xvfb not installed")
        with pools.acquire_recovery_handoff_slot(
            job_id="real-1", pool="antigravity", account="a1", resource_key="/tmp/real-a1",
        ) as c1, pools.acquire_recovery_handoff_slot(
            job_id="real-2", pool="workbuddy", account="b2", resource_key="/tmp/real-b2",
        ) as c2:
            d1, d2 = c1.display, c2.display
            t1, t2 = c1.target, c2.target
            self.assertNotEqual(d1, d2)
            self.assertNotEqual(t1, t2)
            self.assertTrue(Path(f"/tmp/.X11-unix/X{d1[1:]}").exists())
            self.assertTrue(Path(f"/tmp/.X11-unix/X{d2[1:]}").exists())

            results: dict[str, dict] = {}
            errors: list[Exception] = []

            def _grab(name: str, tgt: str) -> None:
                try:
                    results[name] = pools.capture_remote_frame(ROOT, tgt, quality=60, scale=0.5)
                except Exception as exc:
                    errors.append(exc)

            th1 = threading.Thread(target=_grab, args=("c1", t1))
            th2 = threading.Thread(target=_grab, args=("c2", t2))
            th1.start()
            th2.start()
            th1.join(timeout=8.0)
            th2.join(timeout=8.0)
            self.assertEqual(errors, [])
            self.assertEqual(results["c1"]["display"], d1)
            self.assertEqual(results["c1"]["target"], t1)
            self.assertTrue(results["c1"]["jpeg"].startswith(b"\xff\xd8"))
            self.assertEqual(results["c2"]["display"], d2)
            self.assertEqual(results["c2"]["target"], t2)
            self.assertTrue(results["c2"]["jpeg"].startswith(b"\xff\xd8"))

        # Clean teardown verified: both sockets must be gone!
        self.assertFalse(Path(f"/tmp/.X11-unix/X{d1[1:]}").exists())
        self.assertFalse(Path(f"/tmp/.X11-unix/X{d2[1:]}").exists())


class ImportJobAutoReclaimTests(unittest.TestCase):
    def setUp(self) -> None:
        with pools._SEALED_IMPORT_LOCK:
            pools._SEALED_IMPORT_JOBS.clear()

    def tearDown(self) -> None:
        with pools._SEALED_IMPORT_LOCK:
            pools._SEALED_IMPORT_JOBS.clear()

    def test_reimport_same_account_auto_reclaims_stale_job_without_touching_other_account(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tr = Path(td)
            (tr / "bots/antigravity/profiles/acctA_view").mkdir(parents=True, exist_ok=True)
            (tr / "bots/antigravity/profiles/acctB_view").mkdir(parents=True, exist_ok=True)
            (tr / "bots/antigravity/config.json").write_text(
                json.dumps({"accounts": [
                    {"name": "acctA", "email": "a@gmail.com"},
                    {"name": "acctB", "email": "b@gmail.com"},
                ]}),
                encoding="utf-8",
            )
            ev_a = threading.Event()
            ev_b = threading.Event()
            with pools._SEALED_IMPORT_LOCK:
                pools._SEALED_IMPORT_JOBS["old-a"] = {
                    "job_id": "old-a", "pool": "antigravity", "status": "running",
                    "accounts": ["acctA"], "emails": ["a@gmail.com"],
                    "current_account": "acctA", "handoff_account": "acctA",
                    "current_email": "a@gmail.com", "handoff_email": "a@gmail.com",
                    "handoff_phase": "waiting_human", "handoff_target": "vdesk:220:aaaaaaaaaaaa",
                    "started_at": 100, "logs": [], "failed_items": [],
                    "_cancel_event": ev_a, "_item_ctrl": {}, "_proc_holder": {}, "_root_dir": tr,
                }
                pools._SEALED_IMPORT_JOBS["old-b"] = {
                    "job_id": "old-b", "pool": "antigravity", "status": "running",
                    "accounts": ["acctB"], "emails": ["b@gmail.com"],
                    "current_account": "acctB", "handoff_account": "acctB",
                    "current_email": "b@gmail.com", "handoff_email": "b@gmail.com",
                    "handoff_phase": "waiting_human", "handoff_target": "vdesk:221:bbbbbbbbbbbb",
                    "started_at": 101, "logs": [], "failed_items": [],
                    "_cancel_event": ev_b, "_item_ctrl": {}, "_proc_holder": {}, "_root_dir": tr,
                }

            def _fake_cancel(jid: str):
                with pools._SEALED_IMPORT_LOCK:
                    j = pools._SEALED_IMPORT_JOBS[jid]
                    j["_cancel_event"].set()
                    j["status"] = "cancelled"
                return {"ok": True, "job": {"job_id": jid, "status": "cancelled"}}

            with mock.patch.object(pools, "cancel_import_sealed_gmails_job", side_effect=_fake_cancel) as m_cancel,                  mock.patch.object(pools, "import_sealed_gmails_to_pool", return_value={"ok_count": 0, "failed_count": 0, "processed_count": 0, "results": []}),                  mock.patch.object(pools.gsv, "_active_chrome_owns_profile", return_value=False):
                res = pools.start_import_sealed_gmails_job(
                    tr, "antigravity", {"accounts": ["acctA"], "emails": ["a@gmail.com"], "verify_online": False},
                )
            self.assertEqual(res.get("replaced_jobs"), ["old-a"])
            m_cancel.assert_called_once_with("old-a")
            self.assertTrue(ev_a.is_set())
            self.assertFalse(ev_b.is_set())
            with pools._SEALED_IMPORT_LOCK:
                self.assertEqual(pools._SEALED_IMPORT_JOBS["old-b"]["status"], "running")


class ImportJobActiveRouteTests(AioHTTPTestCase):
    async def get_application(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "state").mkdir(parents=True, exist_ok=True)
        self.token = "test-secret-token"
        self.srv = ui_server.AiGroupChatUiApp(self.root, override_token=self.token, trust_local=True)
        return self.srv.build_app()

    async def tearDownAsync(self):
        with pools._SEALED_IMPORT_LOCK:
            pools._SEALED_IMPORT_JOBS.clear()
        self._tmp.cleanup()
        await super().tearDownAsync()

    @unittest_run_loop
    async def test_list_active_import_jobs_http_endpoint(self):
        hdr = {"Authorization": f"Bearer {self.token}"}
        with pools._SEALED_IMPORT_LOCK:
            pools._SEALED_IMPORT_JOBS["act-1"] = {
                "job_id": "act-1", "pool": "antigravity", "status": "running",
                "accounts": ["acct1"], "emails": ["u1@gmail.com"],
                "handoff_required": True, "handoff_phase": "waiting_human",
                "handoff_target": "vdesk:220:111111111111", "handoff_display": ":220",
                "handoff_deadline_at": 0, "started_at": 200, "logs": ["hi"], "failed_items": [],
            }
            pools._SEALED_IMPORT_JOBS["done-1"] = {
                "job_id": "done-1", "pool": "antigravity", "status": "done",
                "accounts": ["acct2"], "emails": ["u2@gmail.com"],
                "started_at": 150, "logs": [], "failed_items": [],
            }
            pools._SEALED_IMPORT_JOBS["other-pool"] = {
                "job_id": "other-pool", "pool": "workbuddy", "status": "running",
                "accounts": ["acct3"], "emails": ["u3@gmail.com"],
                "started_at": 210, "logs": [], "failed_items": [],
            }
        resp = await self.client.get("/api/pools/antigravity/import-sealed-gmails/active", headers=hdr)
        self.assertEqual(resp.status, 200)
        data = await resp.json()
        self.assertTrue(data["ok"])
        self.assertEqual([j["job_id"] for j in data["jobs"]], ["act-1"])

if __name__ == "__main__":
    unittest.main()
