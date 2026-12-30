"""Unit & Streamable HTTP integration tests for mcp-bridge (ChatGPT + Gemini providers & 1-to-1 pin)."""
from __future__ import annotations

import asyncio
import json
import os
import pathlib
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, "/home/ubuntu/ai-group-chat/mcp-bridge")

from pool_worker import ChannelAccountPool  # noqa: E402
import bridge_logic  # noqa: E402
from dsh.web_session_router import WebSessionRouter  # noqa: E402
import server  # noqa: E402


class _FakeDriver:
    def __init__(self, name: str, script=None, delay: float = 0.0):
        self.name = name
        self.script = list(script or [])
        self.delay = delay
        self.calls = []
        self.last = {}

    def ask(self, prompt, url=None, timeout=120, fresh_prefix="", model=None, level=None, think=True):
        if self.delay:
            time.sleep(self.delay)
        self.calls.append({"prompt": prompt, "url": url, "fresh_prefix": fresh_prefix, "level": level, "think": think})
        if self.script:
            return self.script.pop(0)
        return "ok", f"reply from {self.name}: {prompt}", url or f"https://chatgpt.com/c/{self.name}-1"


class TestBridge(unittest.TestCase):
    @staticmethod
    def _pick_two_accounts(pool: ChannelAccountPool, channel: str = "gpt-init") -> tuple[str, str]:
        import pool_worker
        cfg = pool_worker.gpool.load_config()
        st = pool_worker.gpool.read_status()
        now_wall = time.time()
        cands = [
            name for name in pool.candidate_accounts(channel)
            if pool._is_account_available(name, now_wall, cfg, st)[1] == "ok"
        ]
        if len(cands) >= 2:
            return cands[0], cands[1]
        synthetic = list(cands)
        for item in cfg.get("accounts", []):
            name = item.get("name")
            if not name or name in pool.reserved_accounts or not item.get("enabled", True) or name in synthetic:
                continue
            pool._mock_drivers.setdefault(name, _FakeDriver(name))
            synthetic.append(name)
            if len(synthetic) >= 2:
                break
        ordered = pool.candidate_accounts(channel)
        return ordered[0], ordered[1]

    def test_pool_skips_reserved_and_isolates_channels(self):
        with tempfile.TemporaryDirectory() as td:
            pool = ChannelAccountPool(pathlib.Path(td))
            try:
                a1, a2 = self._pick_two_accounts(pool, "gpt-1")
                c1 = pool.candidate_accounts("gpt-1")
                self.assertTrue(len(c1) >= 2, f"expected >=2 candidate accounts, got {c1}")
                for reserved in pool.reserved_accounts:
                    self.assertNotIn(reserved, c1)

                pool.update_channel_binding("gpt-1", account=a1, conv_url="https://chatgpt.com/c/aaa")
                c2 = pool.candidate_accounts("gpt-2")
                self.assertNotEqual(a1, c2[0], "channel 2 should prefer an unclaimed account first")
            finally:
                pool.close_all()

    def test_ask_turn_failover_tool_parse_and_memory_handoff(self):
        with tempfile.TemporaryDirectory() as td:
            td_path = pathlib.Path(td)
            pool = ChannelAccountPool(td_path)
            router = WebSessionRouter(store_path=td_path / "sessions.json")
            try:
                a1, a2 = self._pick_two_accounts(pool, "gpt-test")

                d1 = _FakeDriver(a1, [
                    ("ok", "记住口令是 4299。", "https://chatgpt.com/c/old-a1"),
                    ("cf_wall", "", None),
                ])
                d2 = _FakeDriver(a2, [
                    ("ok", "先看下文件：\n```tool\nREAD app.py 1-20\n```\n", "https://chatgpt.com/c/new-a2"),
                    ("ok", "全新空白回答", "https://chatgpt.com/c/clean-a2"),
                ])
                pool._mock_drivers = {a1: d1, a2: d2}

                r1 = bridge_logic.ask_turn(
                    channel="gpt-test",
                    prompt="口令是 4299",
                    target_host="thinkbook",
                    pool=pool,
                    router=router,
                )
                self.assertTrue(r1["ok"])
                self.assertEqual(r1["account"], a1)
                self.assertFalse(r1["memory_seeded"])
                self.assertEqual(r1["history_records_count"], 2)

                r2 = bridge_logic.ask_turn(
                    channel="gpt-test",
                    prompt="帮我看看代码并回忆口令",
                    target_host="thinkbook",
                    auto_loop=False,
                    pool=pool,
                    router=router,
                )
                self.assertTrue(r2["ok"])
                self.assertEqual(r2["account"], a2)
                self.assertTrue(r2["memory_seeded"])
                self.assertIsNone(d2.calls[0]["url"])
                self.assertIn("4299", d2.calls[0]["fresh_prefix"])
                self.assertEqual(len(r2["tool_calls"]), 1)
                self.assertEqual(r2["tool_calls"][0]["name"], "read_file")

                hist = bridge_logic.get_channel_history(channel="gpt-test", pool=pool)
                self.assertGreaterEqual(hist["total_records"], 5)
                self.assertIn("4299", hist["markdown_preview"])
                exp = bridge_logic.export_all_history(pool=pool)
                self.assertIn("gpt-test", exp["channels"])
                self.assertIn("4299", exp["channels"]["gpt-test"]["markdown"])

                r3 = bridge_logic.ask_turn(
                    channel="gpt-test",
                    prompt="重新开始",
                    target_host="thinkbook",
                    new_chat=True,
                    clear_memory=True,
                    pool=pool,
                    router=router,
                )
                self.assertTrue(r3["ok"])
                self.assertFalse(r3["memory_seeded"])
                self.assertNotIn("4299", d2.calls[1]["fresh_prefix"])
            finally:
                pool.close_all()

    def test_strict_pin_isolation_and_upstream_recovery(self):
        with tempfile.TemporaryDirectory() as td:
            td_path = pathlib.Path(td)
            pool = ChannelAccountPool(td_path)
            router = WebSessionRouter(store_path=td_path / "sessions.json")
            try:
                a1, a2 = self._pick_two_accounts(pool, "gpt-pin-init")

                # Even if gpt-pin was previously dynamically bound to a2, pinning to a1 switches cleanly & seeds memory.
                pool.update_channel_binding("gpt-pin", account=a2, conv_url="https://chatgpt.com/c/stale-a2")
                d1 = _FakeDriver(a1, [
                    ("ok", "已接管 pinned 账号。", "https://chatgpt.com/c/pin-a1"),
                    ("cf_wall", "", None),
                ])
                d2 = _FakeDriver(a2)
                pool._mock_drivers = {a1: d1, a2: d2}

                r1 = bridge_logic.ask_turn(
                    channel="gpt-pin",
                    pinned_account=a1,
                    failover=False,
                    prompt="确认绑定",
                    pool=pool,
                    router=router,
                )
                self.assertTrue(r1["ok"])
                self.assertEqual(r1["account"], a1)
                self.assertEqual(r1["pinned_account"], a1)
                self.assertIsNone(d1.calls[0]["url"])

                # Next turn hits cf_wall on strictly pinned account a1 -> MUST NOT steal a2!
                r2 = bridge_logic.ask_turn(
                    channel="gpt-pin",
                    pinned_account=a1,
                    failover=False,
                    prompt="第二次触发挑战",
                    pool=pool,
                    router=router,
                )
                self.assertFalse(r2["ok"])
                self.assertEqual(r2["state"], "cf_wall")
                self.assertEqual(len(d2.calls), 0, "strictly pinned channel must never failover to another account")

                # Subsequent call while a1 is on bridge cooldown returns pinned_account_unavailable clearly.
                r3 = bridge_logic.ask_turn(
                    channel="gpt-pin",
                    pinned_account=a1,
                    failover=False,
                    prompt="冷却期间调用",
                    pool=pool,
                    router=router,
                )
                self.assertFalse(r3["ok"])
                self.assertEqual(r3["state"], "pinned_account_unavailable")
                self.assertEqual(r3["pinned_account"], a1)
                self.assertIn("bridge_cooldown:cf_wall", r3["unavailable_reason"])
                self.assertEqual(len(d2.calls), 0)

                # Upstream gpool recovery check: newer last_ok > recorded_at clears stale bridge cooldown; older does not.
                recorded_at = pool.cooldowns[a1]["at"]
                fake_st_old = {"accounts": {a1: {"state": "ok", "last_ok": recorded_at - 10}}}
                self.assertTrue(pool._cooldown_active(a1, time.time(), fake_st_old)[0])
                fake_st_new = {"accounts": {a1: {"state": "ok", "last_ok": recorded_at + 10}}}
                self.assertFalse(pool._cooldown_active(a1, time.time(), fake_st_new)[0])
            finally:
                pool.close_all()

    def test_fastmcp_multichannel_http_pin_and_history_endpoints(self):
        import httpx
        import uvicorn
        from mcp import ClientSession
        from mcp.client.streamable_http import streamablehttp_client

        with tempfile.TemporaryDirectory() as td:
            td_path = pathlib.Path(td)
            orig_pool, orig_router = bridge_logic._POOL, bridge_logic._ROUTER
            test_pool = ChannelAccountPool(td_path)
            test_router = WebSessionRouter(store_path=td_path / "sessions.json")
            a1, a2 = self._pick_two_accounts(test_pool, "gpt-1")
            test_pool._mock_drivers = {
                a1: _FakeDriver(a1, delay=0.6),
                a2: _FakeDriver(a2, delay=0.6),
            }
            bridge_logic._POOL = test_pool
            bridge_logic._ROUTER = test_router

            with socket.socket() as s:
                s.bind(("127.0.0.1", 0))
                port = s.getsockname()[1]

            config = uvicorn.Config(server.app, host="127.0.0.1", port=port, log_level="warning")
            srv = uvicorn.Server(config)
            th = threading.Thread(target=srv.run, daemon=True)
            th.start()
            try:
                deadline = time.time() + 10
                while time.time() < deadline:
                    try:
                        r = httpx.get(f"http://127.0.0.1:{port}/health", timeout=1.0, trust_env=False)
                        if r.status_code == 200:
                            break
                    except Exception:
                        time.sleep(0.1)

                async def _probe_one(url: str, prompt: str):
                    prov = bridge_logic.PROVIDER
                    async with streamablehttp_client(url) as (read_stream, write_stream, _):
                        async with ClientSession(read_stream, write_stream) as session:
                            await session.initialize()
                            tools = await session.list_tools()
                            names = {t.name for t in tools.tools}
                            assert {f"{prov}_ask", f"{prov}_sessions", f"{prov}_history", f"{prov}_pool_status", f"{prov}_health"} <= names
                            ask_tool = [t for t in tools.tools if t.name == f"{prov}_ask"][0]
                            assert "ctx" not in (ask_tool.inputSchema.get("properties") or {})
                            res = await session.call_tool(f"{prov}_ask", {"prompt": prompt})
                            hres = await session.call_tool(f"{prov}_history", {})
                            return json.loads(res.content[0].text), json.loads(hres.content[0].text)

                async def _run_both():
                    t0 = time.monotonic()
                    (r1, h1), (r2, h2) = await asyncio.gather(
                        _probe_one(f"http://127.0.0.1:{port}/mcp?channel=gpt-1&pin={a2}", "task one"),
                        _probe_one(f"http://127.0.0.1:{port}/channels/gpt-2/mcp?pin={a1}", "task two"),
                    )
                    return time.monotonic() - t0, r1, h1, r2, h2

                elapsed, r1, h1, r2, h2 = asyncio.run(_run_both())
                self.assertEqual(r1["channel"], "gpt-1")
                self.assertEqual(r1["account"], a2)
                self.assertEqual(r1["pinned_account"], a2)
                self.assertEqual(r2["channel"], "gpt-2")
                self.assertEqual(r2["account"], a1)
                self.assertEqual(r2["pinned_account"], a1)
                self.assertLess(elapsed, 1.35, f"expected parallel execution <1.35s (two 0.6s turns in parallel), took {elapsed:.3f}s")
                self.assertIn("task one", h1["markdown_preview"])
                self.assertIn("task two", h2["markdown_preview"])

                exp_r = httpx.get(f"http://127.0.0.1:{port}/history/export", timeout=2.0, trust_env=False)
                self.assertEqual(exp_r.status_code, 200)
                exp_json = exp_r.json()
                self.assertIn("gpt-1", exp_json["channels"])
                self.assertIn("gpt-2", exp_json["channels"])
            finally:
                srv.should_exit = True
                th.join(timeout=5)
                test_pool.close_all()
                bridge_logic._POOL = orig_pool
                bridge_logic._ROUTER = orig_router

    @unittest.skipUnless(bridge_logic.PROVIDER == "chatgpt", "ChatGPT web.py prompt-echo classify/wait_done test")
    def test_prompt_echo_does_not_false_trigger_captcha(self):
        import pool_worker
        snap_echo = {
            "url": "https://chatgpt.com/c/123",
            "body": "用户提问：遇到人机验证和 CAPTCHA 怎么办\nAssistant: 正常回答中",
        }
        self.assertEqual(pool_worker.chatgpt_web_mod.classify(snap_echo), "captcha")

        class _FakePage:
            def __init__(self):
                self._n = 0
            def snapshot(self):
                self._n += 1
                return {
                    "url": "https://chatgpt.com/c/123",
                    "body": "遇到了人机验证怎么处理\n我来帮你",
                    "html": "<p>可以这样处理。</p>" if self._n >= 2 else "",
                    "count": 1 if self._n >= 2 else 0,
                    "stop": False,
                    "user_count": 1,
                }
        st, html_out, _ = pool_worker.chatgpt_web_mod.wait_done(
            _FakePage(), timeout=5, stable=1, interval=0.05, prompt="遇到了人机验证怎么处理", before=0, before_user=0
        )
        self.assertEqual(st, "ok")
        self.assertIn("可以这样处理", html_out)

    def test_gemini_provider_isolation_and_tools(self):
        import textwrap
        with tempfile.TemporaryDirectory() as td:
            script = textwrap.dedent("""\
                import asyncio, pathlib, sys
                sys.path.insert(0, '/home/ubuntu/ai-group-chat/mcp-bridge')
                from pool_worker import ChannelAccountPool, PROVIDER, BOT_DIR
                import bridge_logic, server
                assert PROVIDER == 'gemini', f'bad provider {PROVIDER}'
                assert BOT_DIR.name == 'gemini-web', f'bad bot dir {BOT_DIR}'
                pool = ChannelAccountPool(pathlib.Path(sys.argv[1]))
                assert {'acct1', 'acct2', 'acct6', 'acct12'} <= pool.reserved_accounts
                class FakeG:
                    last = {}
                    seen_models = []
                    def ask(self, prompt, url=None, timeout=120, fresh_prefix='', model=None, level=None):
                        self.seen_models.append(model)
                        return 'ok', 'gemini ok: ' + prompt, 'https://gemini.google.com/app/test1'
                fg = FakeG()
                pool._mock_drivers = {'acct21': fg}
                res = bridge_logic.ask_turn(channel='gemini-1', pinned_account='acct21', prompt='hello', pool=pool)
                assert res['ok'] and res['provider'] == 'gemini' and res['account'] == 'acct21', res
                assert fg.seen_models == ['4 Neon'] and res['model'] == '4 Neon', (fg.seen_models, res)
                tools = {t.name for t in asyncio.run(server.mcp.list_tools())}
                assert tools == {'gemini_ask', 'gemini_job_status', 'gemini_sessions', 'gemini_history', 'gemini_pool_status', 'gemini_health'}, tools
                exp = bridge_logic.export_all_history(pool=pool)
                assert 'gemini-1' in exp['channels'], exp
                blocked = bridge_logic.ask_turn(channel='gemini-slack', pinned_account='acct1', failover=False, prompt='hi', pool=pool)
                assert not blocked['ok'] and blocked['state'] == 'pinned_account_unavailable' and blocked['unavailable_reason'] == 'reserved_for_slack', blocked
                pool.close_all()
                print('GEMINI_OK')
            """)
            env = {**os.environ, "MCP_BRIDGE_PROVIDER": "gemini", "MCP_BRIDGE_STATE_DIR": td}
            proc = subprocess.run([sys.executable, "-c", script, td], env=env, capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, msg=f"rc={proc.returncode}\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
            self.assertIn("GEMINI_OK", proc.stdout)

    def test_same_account_multitab_concurrent_turns_and_driver_tabs(self):
        import concurrent.futures
        import pool_worker

        class _CoopFakeDriver:
            def __init__(self, acct: str, gen_sec: float = 0.5):
                self.acct = acct
                self.gen_sec = gen_sec
                self.tabs_seen = []
                self.active_during_poll = 0
                self.max_concurrent_tabs = 0
                self._inflight = set()

            def start_turn(self, prompt, url=None, timeout=120, fresh_prefix="", model=None, level=None, think=True, tab_key=None):
                self.tabs_seen.append(tab_key)
                self._inflight.add(tab_key)
                self.max_concurrent_tabs = max(self.max_concurrent_tabs, len(self._inflight))
                return None, {
                    "tab_key": tab_key,
                    "prompt": prompt,
                    "url": url,
                    "ready_at": time.monotonic() + self.gen_sec,
                    "poll_interval": 0.05,
                    "last_meta": {"fresh": url is None, "tab_key": tab_key},
                }

            def poll_turn(self, state):
                if time.monotonic() < state["ready_at"]:
                    self.active_during_poll = max(self.active_during_poll, len(self._inflight))
                    return None
                tk = state["tab_key"]
                self._inflight.discard(tk)
                conv = state["url"] or f"https://chatgpt.com/c/{self.acct}-{tk}"
                return "ok", f"[{tk}] reply: {state['prompt']}", conv, dict(state["last_meta"])

            def finish_turn(self, state):
                self._inflight.discard(state.get("tab_key"))

        with tempfile.TemporaryDirectory() as td:
            td_path = pathlib.Path(td)
            pool = ChannelAccountPool(td_path)
            router = WebSessionRouter(store_path=td_path / "sessions.json")
            try:
                acct, _ = self._pick_two_accounts(pool, "tab-a")
                drv = _CoopFakeDriver(acct, gen_sec=0.55)
                pool._mock_drivers = {acct: drv}

                t0 = time.monotonic()
                with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
                    f1 = ex.submit(
                        bridge_logic.ask_turn,
                        channel="tab-a",
                        pinned_account=acct,
                        prompt="alpha",
                        pool=pool,
                        router=router,
                    )
                    f2 = ex.submit(
                        bridge_logic.ask_turn,
                        channel="tab-b",
                        pinned_account=acct,
                        prompt="beta",
                        pool=pool,
                        router=router,
                    )
                    r1 = f1.result(timeout=5)
                    r2 = f2.result(timeout=5)
                elapsed = time.monotonic() - t0

                self.assertTrue(r1["ok"] and r2["ok"])
                self.assertEqual(r1["account"], acct)
                self.assertEqual(r2["account"], acct)
                self.assertEqual(r1["conversation_url"], f"https://chatgpt.com/c/{acct}-tab-a")
                self.assertEqual(r2["conversation_url"], f"https://chatgpt.com/c/{acct}-tab-b")
                self.assertIn("[tab-a] reply: alpha", r1["response"])
                self.assertIn("[tab-b] reply: beta", r2["response"])
                self.assertEqual(drv.max_concurrent_tabs, 2, "two channels must run concurrently on the same account")
                self.assertLess(elapsed, 0.95, f"expected same-account concurrent overlap <0.95s, took {elapsed:.3f}s")
                self.assertEqual(pool.active_turns.get(acct, 0), 0)

                # Verify real ChatGPT._use_tab and Gemini._use_tab allocate separate pages per tab_key
                class _FakeTabPage:
                    def __init__(self, idx):
                        self.idx = idx
                        self.closed = False
                    def is_closed(self):
                        return self.closed
                    def close(self):
                        self.closed = True

                class _FakeCtx:
                    def __init__(self):
                        self.pages = [_FakeTabPage(0)]
                        self.counter = 0
                    def new_page(self):
                        self.counter += 1
                        p = _FakeTabPage(self.counter)
                        self.pages.append(p)
                        return p

                drv_cls = (
                    pool_worker.chatgpt_web_mod.Gemini
                    if bridge_logic.PROVIDER == "gemini"
                    else pool_worker.chatgpt_web_mod.ChatGPT
                )
                c = drv_cls(acct)
                c.ctx = _FakeCtx()
                c.page = c.ctx.pages[0]
                p_a = c._use_tab("ch-a")
                p_b = c._use_tab("ch-b")
                self.assertIsNot(p_a, p_b)
                self.assertIs(c._use_tab("ch-a"), p_a)
                self.assertIs(c._use_tab("ch-b"), p_b)
                c._use_tab("ch-a")
                self.assertIs(c.page, p_a)
            finally:
                pool.close_all()

    def test_cold_start_singleton_thread_safety(self):
        import concurrent.futures

        prev_pool = bridge_logic._POOL
        prev_router = bridge_logic._ROUTER
        try:
            with tempfile.TemporaryDirectory() as td:
                orig_state = bridge_logic.DEFAULT_STATE_DIR
                import pool_worker
                orig_pw_state = pool_worker.DEFAULT_STATE_DIR
                try:
                    bridge_logic.DEFAULT_STATE_DIR = pathlib.Path(td)
                    pool_worker.DEFAULT_STATE_DIR = pathlib.Path(td)
                    bridge_logic._POOL = None
                    bridge_logic._ROUTER = None
                    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
                        pools = [f.result(timeout=5) for f in [ex.submit(bridge_logic.get_pool) for _ in range(8)]]
                        routers = [f.result(timeout=5) for f in [ex.submit(bridge_logic.get_router) for _ in range(8)]]
                    self.assertEqual(len({id(p) for p in pools}), 1)
                    self.assertEqual(len({id(r) for r in routers}), 1)
                    pools[0].close_all()
                finally:
                    bridge_logic.DEFAULT_STATE_DIR = orig_state
                    pool_worker.DEFAULT_STATE_DIR = orig_pw_state
        finally:
            bridge_logic._POOL = prev_pool
            bridge_logic._ROUTER = prev_router


    def test_in_flight_tracking_and_pool_status_endpoint(self):
        import asyncio
        import concurrent.futures
        import pool_worker
        import server

        with tempfile.TemporaryDirectory() as td:
            pool = pool_worker.ChannelAccountPool(state_dir=pathlib.Path(td))
            try:
                status0 = pool.pool_status()
                self.assertIn("in_flight", status0)
                self.assertEqual(status0["in_flight"], {})

                acct = pool.reserve_account("gpt-9", pinned_account="")
                if acct:
                    st1 = pool.pool_status()
                    self.assertIn("gpt-9", st1["in_flight"])
                    self.assertEqual(st1["in_flight"]["gpt-9"]["account"], acct)
                    self.assertEqual(st1["in_flight"]["gpt-9"]["concurrency"], 1)

                    acct_dup = pool.reserve_account("gpt-9", pinned_account=acct)
                    self.assertEqual(acct_dup, acct)
                    self.assertEqual(pool.pool_status()["in_flight"]["gpt-9"]["concurrency"], 2)

                    pool.release_account_claim("gpt-9", acct)
                    self.assertIn("gpt-9", pool.pool_status()["in_flight"])
                    pool.release_account_claim("gpt-9", acct)
                    self.assertNotIn("gpt-9", pool.pool_status()["in_flight"])

                # Verify ASGI /pool_status endpoint
                prev_pool = bridge_logic._POOL
                bridge_logic._POOL = pool
                try:
                    sent = []
                    async def _recv():
                        return {"type": "http.request", "body": b""}
                    async def _send(msg):
                        sent.append(msg)
                    mw = server.ChannelRoutingMiddleware(lambda s, r, se: None)
                    asyncio.run(mw({"type": "http", "path": "/pool_status", "method": "GET", "query_string": b""}, _recv, _send))
                    self.assertEqual(sent[0]["status"], 200)
                    body = json.loads(sent[1]["body"].decode("utf-8"))
                    self.assertIn("in_flight", body)
                    self.assertIn("channel_bindings", body)
                finally:
                    bridge_logic._POOL = prev_pool
            finally:
                pool.close_all()

    def test_pinned_channel_auto_failover_by_default(self):
        with tempfile.TemporaryDirectory() as td:
            td_path = pathlib.Path(td)
            pool = ChannelAccountPool(td_path)
            router = WebSessionRouter(store_path=td_path / "sessions.json")
            try:
                a1, a2 = self._pick_two_accounts(pool, "gpt-pref-init")
                cands = pool.candidate_accounts("gpt-pref-init")
                pool._mock_drivers.update({a: _FakeDriver(a) for a in cands})
                a1, a2 = self._pick_two_accounts(pool, "gpt-pref-init")

                d1 = _FakeDriver(a1, [
                    ("ok", "首选账号首轮正常：口令 7788。", "https://chatgpt.com/c/pref-a1"),
                    ("cf_wall", "", None),
                ])
                d2 = _FakeDriver(a2, [
                    ("ok", "自动切号接管完成：口令 7788。", "https://chatgpt.com/c/failover-a2"),
                    ("ok", "备用号接管。", "https://chatgpt.com/c/failover-a2-2"),
                ])
                pool._mock_drivers[a1] = d1
                pool._mock_drivers[a2] = d2

                r1 = bridge_logic.ask_turn(
                    channel="gpt-pref",
                    pinned_account=a1,
                    prompt="记住口令 7788",
                    pool=pool,
                    router=router,
                )
                self.assertTrue(r1["ok"])
                self.assertEqual(r1["account"], a1)
                self.assertFalse(r1["failover_applied"])

                r2 = bridge_logic.ask_turn(
                    channel="gpt-pref",
                    pinned_account=a1,
                    prompt="继续刚才任务",
                    pool=pool,
                    router=router,
                )
                self.assertTrue(r2["ok"], r2)
                self.assertEqual(r2["account"], a2)
                self.assertTrue(r2["failover_applied"])
                self.assertEqual(r2["failover_from"], a1)
                self.assertTrue(r2["memory_seeded"])
                self.assertIn("7788", d2.calls[0]["fresh_prefix"])

                r3 = bridge_logic.ask_turn(
                    channel="gpt-pref-reserved",
                    pinned_account="acct1",
                    prompt="避免撞车测试",
                    pool=pool,
                    router=router,
                )
                self.assertTrue(r3["ok"], r3)
                self.assertNotEqual(r3["account"], "acct1")
                self.assertIn(r3["account"], cands)
                self.assertTrue(r3["failover_applied"])
                self.assertEqual(r3["failover_from"], "acct1")
                self.assertEqual(r3["failover_reason"], "reserved_for_slack")
            finally:
                pool.close_all()

    def test_browser_crash_auto_failover(self):
        with tempfile.TemporaryDirectory() as td:
            td_path = pathlib.Path(td)
            pool = ChannelAccountPool(td_path)
            router = WebSessionRouter(store_path=td_path / "sessions.json")
            try:
                a1, a2 = self._pick_two_accounts(pool, "gpt-crash-init")
                pool._mock_drivers.update({a: _FakeDriver(a) for a in pool.candidate_accounts("gpt-crash-init")})
                a1, a2 = self._pick_two_accounts(pool, "gpt-crash-init")

                class _CrashDriver:
                    last = {}
                    def ask(self, *args, **kwargs):
                        raise RuntimeError("BrowserType.launch_persistent_context: process did exit: signal=SIGTRAP")

                d2 = _FakeDriver(a2, [("ok", "崩溃后已自动切号恢复。", "https://chatgpt.com/c/crash-recovered")])
                pool._mock_drivers[a1] = _CrashDriver()
                pool._mock_drivers[a2] = d2

                # Default failover=True automatically catches browser crash and continues on healthy a2
                res = bridge_logic.ask_turn(
                    channel="gpt-crash",
                    pinned_account=a1,
                    prompt="测试崩溃切号",
                    pool=pool,
                    router=router,
                )
                self.assertTrue(res["ok"], res)
                self.assertEqual(res["account"], a2)
                self.assertTrue(res["failover_applied"])
                self.assertEqual(res["failover_from"], a1)
                self.assertIn("SIGTRAP", str(pool.cooldowns[a1]["detail"]))

                # Explicit failover=False returns structured error without crashing caller
                pool.cooldowns.pop(a1, None)
                strict_res = bridge_logic.ask_turn(
                    channel="gpt-crash-strict",
                    pinned_account=a1,
                    failover=False,
                    prompt="严格单号报错",
                    pool=pool,
                    router=router,
                )
                self.assertFalse(strict_res["ok"])
                self.assertEqual(strict_res["state"], "error:RuntimeError")
                self.assertIn("SIGTRAP", strict_res["error"])
            finally:
                pool.close_all()

    def test_parse_extended_dsh_and_mcp_tool_verbs(self):
        from dsh.chatgpt_web_dsh_adapter import parse_chatgpt_web_tools

        raw = (
            "```tool\n"
            "OUTLINE src/main.py src/util.py\n"
            "READ_SLICES src/main.py:1-20,40-60\n"
            "TOOLS lark\n"
            "TOOL_SPEC mcp__lark__docx_v1_document_rawContent\n"
            "SEARCH_WEB deepseek harness dsh\n"
            "FETCH_URL https://example.com\n"
            "MCP lark docx_v1_document_rawContent {\n"
            '  "document_id": "doc123"\n'
            "}\n"
            "ASK_BOT auto 检查日志异常\n"
            "```"
        )
        calls = parse_chatgpt_web_tools(raw, workspace_root="/tmp/ws")
        self.assertEqual(
            [c.name for c in calls],
            ["fast_outline", "fast_slices", "dsh_tools", "dsh_spec", "dsh_execute", "dsh_execute", "dsh_execute", "subagent_ask"],
        )
        self.assertEqual(calls[0].arguments["paths"], ["/tmp/ws/src/main.py", "/tmp/ws/src/util.py"])
        self.assertEqual(calls[1].arguments["lineRanges"], ["/tmp/ws/src/main.py:1-20,40-60"])
        self.assertEqual(calls[6].arguments["name"], "mcp__lark__docx_v1_document_rawContent")
        self.assertEqual(calls[6].arguments["arguments"]["document_id"], "doc123")
        self.assertEqual(calls[7].arguments, {"channel": "auto", "prompt": "检查日志异常"})

    def test_autonomous_multiround_dsh_and_subagent_loop(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        recorded_reqs = []

        class _MockGwHandler(BaseHTTPRequestHandler):
            def _reply(self, code, obj):
                data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                recorded_reqs.append(("GET", self.path))
                if self.path.startswith("/v1/dsh/tools"):
                    self._reply(200, {"ok": True, "count": 1, "tools": [{"name": "mcp__lark__docx_v1_document_rawContent", "properties": ["document_id"], "description": "Read doc"}]})
                else:
                    self._reply(200, {"ok": True})

            def do_POST(self):
                ln = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(ln) or b"{}")
                recorded_reqs.append(("POST", self.path, body))
                if self.path == "/v1/fast_cli":
                    self._reply(200, {"exit_code": 0, "stdout": "L1-L20 [function] main", "host": body.get("target_host")})
                elif self.path == "/v1/read_file":
                    self._reply(200, {"path": body.get("path"), "start": 1, "end": 5, "text": "def mod_b(): return True", "host": body.get("target_host")})
                elif self.path == "/v1/dsh/execute":
                    self._reply(200, {"ok": True, "name": body.get("name"), "is_error": False, "text": "doc ok"})
                else:
                    self._reply(404, {"error": "unknown"})

            def log_message(self, *args):
                pass

        srv = ThreadingHTTPServer(("127.0.0.1", 0), _MockGwHandler)
        gw_port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        orig_gw = bridge_logic.GATEWAY_URL
        bridge_logic.GATEWAY_URL = f"http://127.0.0.1:{gw_port}"
        try:
            with tempfile.TemporaryDirectory() as td:
                td_path = pathlib.Path(td)
                pool = ChannelAccountPool(td_path)
                router = WebSessionRouter(store_path=td_path / "sessions.json")
                try:
                    a1, a2 = self._pick_two_accounts(pool, "gpt-auto")
                    d1 = _FakeDriver(a1, [
                        ("ok", "```tool\nOUTLINE app.py\nTOOLS lark\nASK_BOT auto 查 mod_b.py\n```", "https://chatgpt.com/c/auto-main"),
                        ("ok", "全链分析完成：app.py main 正常且子模块B健康。", "https://chatgpt.com/c/auto-main"),
                    ])
                    d2 = _FakeDriver(a2, [
                        ("ok", "```tool\nREAD mod_b.py 1-10\n```", "https://chatgpt.com/c/auto-sub"),
                        ("ok", "子模块B健康", "https://chatgpt.com/c/auto-sub"),
                    ])
                    pool._mock_drivers = {a1: d1, a2: d2}

                    res = bridge_logic.ask_turn(
                        channel="gpt-auto",
                        prompt="分析 app.py 和 mod_b.py",
                        target_host="thinkbook",
                        auto_loop=True,
                        max_rounds=5,
                        pool=pool,
                        router=router,
                    )
                    self.assertTrue(res["ok"], res)
                    self.assertTrue(res["auto_loop"])
                    self.assertEqual(res["rounds_executed"], 1)
                    self.assertEqual(res["tool_calls"], [])
                    self.assertIsNone(res["dsh_execution"])
                    self.assertIn("全链分析完成", res["response"])
                    self.assertIn("子模块B健康", d1.calls[1]["prompt"])
                    self.assertIn("L1-L20 [function] main", d1.calls[1]["prompt"])
                    self.assertNotIn("sub-gpt-auto-1", pool.list_bindings())
                    self.assertTrue(any(r[0] == "POST" and r[1] == "/v1/fast_cli" and r[2].get("target_host") == "thinkbook" for r in recorded_reqs))
                finally:
                    pool.close_all()
        finally:
            bridge_logic.GATEWAY_URL = orig_gw
            srv.shutdown()
            srv.server_close()


    def test_enospc_does_not_poison_pool_and_recovers_on_retry(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as td:
            td_path = pathlib.Path(td)
            pool = ChannelAccountPool(td_path)
            router = WebSessionRouter(store_path=td_path / "sessions.json")
            try:
                a1, a2 = self._pick_two_accounts(pool, "gpt-disk")
                pool._mock_drivers.update({a: _FakeDriver(a) for a in pool.candidate_accounts("gpt-disk")})

                class _EnospcDriver:
                    last = {}
                    def __init__(self):
                        self.calls = 0
                    def ask(self, *args, **kwargs):
                        self.calls += 1
                        raise RuntimeError("ENOSPC: no space left on device, mkdtemp '/tmp/playwright-artifacts-x'")

                drv1 = _EnospcDriver()
                pool._mock_drivers[a1] = drv1
                with mock.patch("pool_worker.cleanup_stale_browser_tmp", return_value=2) as clean_mock, \
                     mock.patch("pool_worker._tmp_free_mb", return_value=0):
                    res = bridge_logic.ask_turn(
                        channel="gpt-disk",
                        pinned_account=a1,
                        prompt="磁盘满测试",
                        pool=pool,
                        router=router,
                    )
                self.assertFalse(res["ok"])
                self.assertEqual(res["state"], "infra_error:disk_full")
                self.assertEqual(res["account"], a1)
                self.assertEqual(drv1.calls, 2)
                self.assertTrue(clean_mock.called)
                self.assertNotIn(a1, pool.cooldowns)
                self.assertNotIn(a2, pool.cooldowns)

                class _RecoverDriver:
                    last = {}
                    def __init__(self):
                        self.calls = 0
                    def ask(self, *args, **kwargs):
                        self.calls += 1
                        if self.calls == 1:
                            raise RuntimeError("ENOSPC: no space left on device")
                        return ("ok", "磁盘清理后恢复。", "https://chatgpt.com/c/enospc-ok")

                pool._mock_drivers[a1] = _RecoverDriver()
                with mock.patch("pool_worker.cleanup_stale_browser_tmp", return_value=5):
                    res2 = bridge_logic.ask_turn(
                        channel="gpt-disk",
                        pinned_account=a1,
                        prompt="重试恢复测试",
                        pool=pool,
                        router=router,
                    )
                self.assertTrue(res2["ok"], res2)
                self.assertEqual(res2["state"], "ok")
                self.assertIn("磁盘清理后恢复", res2["response"])
            finally:
                pool.close_all()

    def test_stale_enospc_cooldown_auto_clears_and_health_surfaces_status(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as td:
            td_path = pathlib.Path(td)
            pool = ChannelAccountPool(td_path)
            try:
                a1, a2 = self._pick_two_accounts(pool, "gpt-cd")
                pool.record_cooldown(
                    a1,
                    "error:Error",
                    detail="mcp provider=chatgpt channel=wb-gpt-1 crash=ENOSPC: no space left on device",
                    mins=15.0,
                )
                with mock.patch("pool_worker._tmp_free_mb", return_value=20480):
                    ok1, reason1 = pool.explain_account(a1)
                self.assertTrue(ok1, reason1)

                pool.record_cooldown(a2, "error:RuntimeError", detail="crash=SIGTRAP", mins=15.0)
                with mock.patch("pool_worker._tmp_free_mb", return_value=20480):
                    ok2, reason2 = pool.explain_account(a2)
                    self.assertFalse(ok2)
                    self.assertEqual(reason2, "bridge_cooldown:error:RuntimeError")
                    st = pool.pool_status()
                    self.assertEqual(st["disk_free_mb"], 20480)
                    self.assertTrue(any(c["account"] == a2 for c in st["cooldown_accounts"]))
                    self.assertIn("bridge_cooldown:error:RuntimeError", st["unavailable_summary"])
                    hc = bridge_logic.health_check(pool=pool)
                    self.assertEqual(hc["disk_free_mb"], 20480)
                    self.assertTrue(any(c["account"] == a2 for c in hc["cooldown_accounts"]))
            finally:
                pool.close_all()


    def test_unlimited_rounds_tools_and_subagent_uncapped(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        class _Gw(BaseHTTPRequestHandler):
            def _reply(self, code, obj):
                data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self):
                ln = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(ln) or b"{}")
                if self.path == "/v1/read_file":
                    self._reply(200, {"path": body.get("path"), "start": 1, "end": 2, "text": "ok", "host": body.get("target_host")})
                else:
                    self._reply(404, {"error": "unknown"})

            def log_message(self, *args):
                pass

        srv = ThreadingHTTPServer(("127.0.0.1", 0), _Gw)
        gw_port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        orig_gw = bridge_logic.GATEWAY_URL
        bridge_logic.GATEWAY_URL = f"http://127.0.0.1:{gw_port}"
        try:
            with tempfile.TemporaryDirectory() as td:
                td_path = pathlib.Path(td)
                pool = ChannelAccountPool(td_path)
                router = WebSessionRouter(store_path=td_path / "sessions.json")
                try:
                    a1, a2 = self._pick_two_accounts(pool, "gpt-unlim")
                    fifteen_reads = "\n".join(f"READ f{i}.py 1-2" for i in range(15))
                    script1 = [("ok", f"```tool\n{fifteen_reads}\n```", "https://chatgpt.com/c/unlim1")]
                    script1.extend(
                        ("ok", f"```tool\nREAD step_{r}.py 1-2\n```", "https://chatgpt.com/c/unlim1")
                        for r in range(2, 25)
                    )
                    script1.append(("ok", "```tool\nASK_BOT auto 跑子任务\n```", "https://chatgpt.com/c/unlim1"))
                    script1.append(("ok", "全部 25 轮完成。", "https://chatgpt.com/c/unlim1"))

                    script2 = [
                        ("ok", f"```tool\nREAD sub_{r}.py 1-2\n```", "https://chatgpt.com/c/unlimsub")
                        for r in range(1, 9)
                    ]
                    script2.append(("ok", "子代理 8 轮完成", "https://chatgpt.com/c/unlimsub"))

                    d1 = _FakeDriver(a1, script1)
                    d2 = _FakeDriver(a2, script2)
                    pool._mock_drivers = {a1: d1, a2: d2}

                    res = bridge_logic.ask_turn(
                        channel="gpt-unlim",
                        prompt="测试无轮数和工具数限制",
                        target_host="thinkbook",
                        auto_loop=True,
                        max_rounds=0,
                        pool=pool,
                        router=router,
                    )
                    self.assertTrue(res["ok"], res)
                    self.assertEqual(res["rounds_executed"], 25)
                    self.assertEqual(len(res["tool_trace"][0]["tools"]), 15)
                    self.assertIn("子代理 8 轮完成", d1.calls[-1]["prompt"])
                    self.assertEqual(len(d2.calls), 9)
                finally:
                    pool.close_all()
        finally:
            bridge_logic.GATEWAY_URL = orig_gw
            srv.shutdown()
            srv.server_close()

    def test_async_job_handoff_and_channel_busy_guard(self):
        with tempfile.TemporaryDirectory() as td:
            td_path = pathlib.Path(td)
            pool = ChannelAccountPool(td_path)
            router = WebSessionRouter(store_path=td_path / "sessions.json")
            try:
                a1, _ = self._pick_two_accounts(pool, "gpt-async")
                pool._mock_drivers = {a1: _FakeDriver(a1, delay=0.35)}

                pending = bridge_logic.ask_with_wait(
                    wait_sec=0,
                    channel="gpt-async",
                    pinned_account=a1,
                    prompt="慢速分析任务",
                    pool=pool,
                    router=router,
                )
                self.assertTrue(pending["ok"], pending)
                self.assertTrue(pending["pending"])
                self.assertEqual(pending["state"], "running_async")
                jid = pending["job_id"]
                self.assertTrue(jid)

                st = pool.pool_status()
                self.assertIn("gpt-async", st["in_flight"])
                self.assertEqual(st["in_flight"]["gpt-async"].get("job_id"), jid)

                busy = bridge_logic.ask_with_wait(
                    wait_sec=1,
                    channel="gpt-async",
                    pinned_account=a1,
                    prompt="并发冲突任务",
                    pool=pool,
                    router=router,
                )
                self.assertFalse(busy["ok"])
                self.assertEqual(busy["state"], "channel_busy")
                self.assertEqual(busy["active_job_id"], jid)

                done = bridge_logic.get_job_status(jid, wait_sec=5, pool=pool)
                self.assertTrue(done["ok"], done)
                self.assertEqual(done["state"], "ok")
                self.assertEqual(done["job_id"], jid)
                self.assertIn("reply from", done["response"])
                self.assertNotIn("gpt-async", pool.pool_status()["in_flight"])
            finally:
                pool.close_all()

    def test_server_schema_default_zero_and_http_jobs_route(self):
        import httpx, uvicorn
        with tempfile.TemporaryDirectory() as td:
            td_path = pathlib.Path(td)
            pool = ChannelAccountPool(td_path)
            router = WebSessionRouter(store_path=td_path / "sessions.json")
            orig_pool, orig_router = bridge_logic._POOL, bridge_logic._ROUTER
            bridge_logic._POOL, bridge_logic._ROUTER = pool, router
            try:
                tools = {t.name: t for t in asyncio.run(server.mcp.list_tools())}
                prov = server.PROVIDER
                self.assertIn(f"{prov}_job_status", tools)
                ask_schema = getattr(tools[f"{prov}_ask"], "inputSchema", None) or getattr(tools[f"{prov}_ask"], "parameters", None)
                self.assertEqual(ask_schema["properties"]["max_rounds"]["default"], 0)
                self.assertEqual(ask_schema["properties"]["wait_sec"]["default"], server.DEFAULT_WAIT_SEC)

                a1, _ = self._pick_two_accounts(pool, "gpt-httpjob")
                pool._mock_drivers = {a1: _FakeDriver(a1)}
                done = bridge_logic.ask_with_wait(
                    wait_sec=5,
                    channel="gpt-httpjob",
                    pinned_account=a1,
                    prompt="http job check",
                    pool=pool,
                    router=router,
                )
                jid = done["job_id"]

                sent_found, sent_miss = [], []
                async def _recv():
                    return {"type": "http.request", "body": b"", "more_body": False}
                async def _send_found(msg):
                    sent_found.append(msg)
                async def _send_miss(msg):
                    sent_miss.append(msg)

                mw = server.ChannelRoutingMiddleware(server.mcp.streamable_http_app())
                sent_ping = []
                async def _send_ping(msg):
                    sent_ping.append(msg)
                asyncio.run(mw({"type": "http", "path": "/ping", "method": "GET", "query_string": b""}, _recv, _send_ping))
                self.assertEqual(sent_ping[0]["status"], 200)
                asyncio.run(mw({"type": "http", "path": f"/jobs/{jid}", "method": "GET", "query_string": b""}, _recv, _send_found))
                asyncio.run(mw({"type": "http", "path": "/jobs/no_such_job", "method": "GET", "query_string": b""}, _recv, _send_miss))
                self.assertEqual(sent_found[0]["status"], 200)
                body_found = json.loads(sent_found[1]["body"].decode("utf-8"))
                self.assertEqual(body_found["job_id"], jid)
                self.assertEqual(sent_miss[0]["status"], 404)
            finally:
                bridge_logic._POOL, bridge_logic._ROUTER = orig_pool, orig_router
                pool.close_all()

    def test_sticky_not_ready_abandons_conv_url_and_recovers_fresh(self):
        with tempfile.TemporaryDirectory() as td:
            td_path = pathlib.Path(td)
            pool = ChannelAccountPool(td_path)
            router = WebSessionRouter(store_path=td_path / "sessions.json")
            try:
                a1, a2 = self._pick_two_accounts(pool, "gpt-sticky")
                stale_url = "https://chatgpt.com/c/stale-full-thread"
                fresh_url = f"https://chatgpt.com/c/{a1}-fresh"

                # 1. Single transient not_ready resets browser and retries the SAME sticky conv_url first.
                pool.update_channel_binding("gpt-sticky-same", account=a1, conv_url=stale_url)
                d1_same = _FakeDriver(a1, [
                    ("not_ready", "", None),
                    ("ok", "原会话恢复继续成功", stale_url),
                ])
                d2 = _FakeDriver(a2)
                pool._mock_drivers = {a1: d1_same, a2: d2}
                r_same = bridge_logic.ask_turn(
                    channel="gpt-sticky-same",
                    pinned_account=a1,
                    strict=True,
                    prompt="请逆序",
                    pool=pool,
                    router=router,
                )
                self.assertTrue(r_same["ok"], r_same)
                self.assertEqual(r_same["conversation_url"], stale_url)
                self.assertEqual(d1_same.calls[0]["url"], stale_url)
                self.assertEqual(d1_same.calls[1]["url"], stale_url)
                self.assertEqual(pool.get_channel_binding("gpt-sticky-same")["conv_url"], stale_url)

                # 2. Only after SAME-URL retry also hits not_ready does it abandon conv_url and start fresh.
                pool.update_channel_binding("gpt-sticky", account=a1, conv_url=stale_url)
                d1 = _FakeDriver(a1, [
                    ("not_ready", "", None),
                    ("not_ready", "", None),
                    ("ok", "新会话继续执行成功", fresh_url),
                ])
                pool._mock_drivers = {a1: d1, a2: d2}

                r = bridge_logic.ask_turn(
                    channel="gpt-sticky",
                    pinned_account=a1,
                    strict=True,
                    prompt="继续发布",
                    pool=pool,
                    router=router,
                )
                self.assertTrue(r["ok"], r)
                self.assertEqual(r["account"], a1)
                self.assertEqual(r["conversation_url"], fresh_url)
                self.assertEqual(
                    r["attempts"],
                    [{"account": a1, "state": "not_ready"}, {"account": a1, "state": "not_ready"}, {"account": a1, "state": "ok"}],
                )
                self.assertTrue(bool(d1.calls[2]["fresh_prefix"]))
                self.assertEqual(len(d1.calls), 3)
                self.assertEqual(d1.calls[0]["url"], stale_url)
                self.assertEqual(d1.calls[1]["url"], stale_url)
                self.assertIsNone(d1.calls[2]["url"])
                self.assertEqual(len(d2.calls), 0)
                self.assertFalse(pool._cooldown_active(a1, time.time(), {})[0])
                self.assertEqual(pool.get_channel_binding("gpt-sticky")["conv_url"], fresh_url)

                # 3. Non-pinned account fails over to a2 after sticky + same-url + fresh all return not_ready.
                pool.update_channel_binding("gpt-sticky2", account=a1, conv_url=stale_url)
                d1b = _FakeDriver(a1, [
                    ("not_ready", "", None),
                    ("not_ready", "", None),
                    ("not_ready", "", None),
                ])
                pool._mock_drivers = {a1: d1b, a2: d2}
                r2 = bridge_logic.ask_turn(
                    channel="gpt-sticky2",
                    prompt="切换备用账号",
                    pool=pool,
                    router=router,
                )
                self.assertTrue(r2["ok"], r2)
                self.assertEqual(r2["account"], a2)
                self.assertEqual(len(d1b.calls), 3)
                self.assertEqual(d1b.calls[1]["url"], stale_url)
                self.assertIsNone(d1b.calls[2]["url"])
                self.assertEqual(len(d2.calls), 1)
            finally:
                pool.close_all()


    def test_all_four_standalone_providers_registry_and_ports(self):
        import pool_worker as pw
        self.assertEqual(set(pw.PROVIDERS.keys()), {"chatgpt", "gemini", "deepseek", "google"})
        self.assertEqual(pw.PROVIDERS["deepseek"]["port"], 8797)
        self.assertEqual(pw.PROVIDERS["deepseek"]["reserved_default"], "")
        self.assertEqual(pw.PROVIDERS["google"]["port"], 8798)
        self.assertEqual(pw.PROVIDERS["google"]["reserved_default"], "")

        import subprocess, sys
        for prov, expected_port in (("deepseek", 8797), ("google", 8798)):
            env = dict(os.environ)
            env["MCP_BRIDGE_PROVIDER"] = prov
            env["MCP_BRIDGE_STATE_DIR"] = str(pathlib.Path(tempfile.gettempdir()) / f"mcp-test-{prov}")
            code = (
                f"import asyncio, sys; sys.path.insert(0, {str(pw.BRIDGE_DIR)!r}); "
                "import server; "
                "tools = sorted(t.name for t in asyncio.run(server.mcp.list_tools())); "
                "print(server.PROVIDER, server.DEFAULT_PORT, ','.join(tools))"
            )
            res = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, timeout=20, check=True)
            out = res.stdout.strip().splitlines()[-1]
            self.assertIn(f"{prov} {expected_port} ", out)
            for suf in ("_ask", "_job_status", "_sessions", "_history", "_pool_status", "_health"):
                self.assertIn(f"{prov}{suf}", out)


    def test_inject_dsh_false_and_short_timeout_cooldown(self):
        with tempfile.TemporaryDirectory() as td:
            td_path = pathlib.Path(td)
            pool = ChannelAccountPool(td_path)
            router = WebSessionRouter(store_path=td_path / "sessions.json")
            try:
                a1, _a2 = self._pick_two_accounts(pool, "probe-ch")
                d1 = _FakeDriver(a1, [("ok", "OK", None)])
                pool._mock_drivers = {a1: d1}
                r = bridge_logic.ask_turn(
                    channel="probe-ch",
                    pinned_account=a1,
                    prompt="保活连通性检测：收到请仅回复 OK",
                    auto_loop=False,
                    inject_dsh=False,
                    pool=pool,
                    router=router,
                )
                self.assertTrue(r["ok"])
                self.assertEqual(d1.calls[0]["fresh_prefix"], "")

                class _TimeoutDriver:
                    def ask(self, *a, **kw):
                        raise TimeoutError("Page.goto: Timeout 25000ms exceeded")

                pool._mock_drivers = {a1: _TimeoutDriver()}
                r_to = bridge_logic.ask_turn(
                    channel="probe-ch-to",
                    pinned_account=a1,
                    prompt="hi",
                    failover=False,
                    pool=pool,
                    router=router,
                )
                self.assertFalse(r_to["ok"])
                cd = pool.cooldowns.get(a1, {})
                self.assertEqual(cd.get("state"), "error:TimeoutError")
                rem = float(cd.get("until", 0)) - time.time()
                self.assertGreater(rem, 30.0)
                self.assertLessEqual(rem, 120.0)
            finally:
                pool.close_all()



    def test_close_watchdog_kills_wedged_ctx_and_releases_lock(self):
        import fcntl as _fcntl
        import threading as _threading
        import pool_worker as _pw
        gw_mod = _pw.web_mod
        with tempfile.TemporaryDirectory() as td:
            pdir = pathlib.Path(td) / "profiles" / "acct99"
            pdir.mkdir(parents=True, exist_ok=True)
            lfp = pdir.parent / "acct99.lock"
            lfp.write_text("1", encoding="utf-8")
            lf = open(lfp, "r+", encoding="utf-8")
            _fcntl.flock(lf, _fcntl.LOCK_EX | _fcntl.LOCK_NB)
            unblock = _threading.Event()
            killed = []

            class _HungCtx:
                def close(self):
                    unblock.wait(timeout=3.0)

            class _FakeXvfb:
                def kill(self):
                    killed.append("xvfb")
                    unblock.set()
                def terminate(self):
                    pass
                def wait(self, timeout=2):
                    pass

            cls = getattr(gw_mod, "ChatGPT", None) or getattr(gw_mod, "Gemini")
            drv = cls.__new__(cls)
            drv.acct = "acct99"
            drv.donut = None
            drv._donut_active = False
            drv.ctx = _HungCtx()
            drv.pw = None
            drv.xvfb = _FakeXvfb()
            drv.disp_num = None
            drv.lockf = lf
            drv._tabs = {}
            drv._tab_order = []
            drv._busy_tabs = set()
            old_t = os.environ.get("CHATGPTWEB_CLOSE_TIMEOUT_SEC")
            old_g = os.environ.get("GEMINIWEB_CLOSE_TIMEOUT_SEC")
            os.environ["CHATGPTWEB_CLOSE_TIMEOUT_SEC"] = "0.1"
            os.environ["GEMINIWEB_CLOSE_TIMEOUT_SEC"] = "0.1"
            orig_pdir = gw_mod.profile_dir
            gw_mod.profile_dir = lambda a: str(pdir)
            try:
                t0 = time.monotonic()
                drv.close()
                dt = time.monotonic() - t0
                self.assertLess(dt, 1.5)
                self.assertEqual(killed, ["xvfb"])
                self.assertIsNone(drv.lockf)
            finally:
                gw_mod.profile_dir = orig_pdir
                if old_t is None:
                    os.environ.pop("CHATGPTWEB_CLOSE_TIMEOUT_SEC", None)
                else:
                    os.environ["CHATGPTWEB_CLOSE_TIMEOUT_SEC"] = old_t
                if old_g is None:
                    os.environ.pop("GEMINIWEB_CLOSE_TIMEOUT_SEC", None)
                else:
                    os.environ["GEMINIWEB_CLOSE_TIMEOUT_SEC"] = old_g


    def test_target_closed_resets_browser_and_retries_once(self):
        with tempfile.TemporaryDirectory() as td:
            pool = ChannelAccountPool(pathlib.Path(td))
            calls = []
            resets = []

            class _FakeDrv:
                def __init__(self, idx):
                    self.idx = idx
                    self.last = {"trace": idx}

                def ask(self, prompt, **kw):
                    calls.append((self.idx, prompt))
                    if self.idx == 0:
                        raise RuntimeError("TargetClosedError: Target page, context or browser has been closed")
                    return "ok", "RECOVERED", "https://chat.deepseek.com/a/chat/s/ok1"

            class _FakeOwner:
                def __init__(self, idx):
                    self.drv = _FakeDrv(idx)

                def call(self, fn, timeout=90.0):
                    return fn(self)

                def browser(self):
                    return self.drv

            idx_box = {"n": 0}

            def _fake_get_owner(acct):
                cur = idx_box["n"]
                idx_box["n"] += 1
                return _FakeOwner(cur)

            def _fake_reset(acct):
                resets.append(acct)

            pool._get_owner = _fake_get_owner
            pool.reset_account_browser = _fake_reset
            try:
                st, md, conv, meta = pool.ask_on_account("acct13", channel="t1", prompt="ping", url=None, timeout=30, fresh_prefix="", model=None)
                self.assertEqual((st, md, conv), ("ok", "RECOVERED", "https://chat.deepseek.com/a/chat/s/ok1"))
                self.assertEqual(resets, ["acct13"])
                self.assertEqual(calls, [(0, "ping"), (1, "ping")])
            finally:
                pool.close_all()


    def test_network_error_triggers_failover(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            pool = bridge_logic.ChannelAccountPool(root)
            a1, a2 = self._pick_two_accounts(pool, "gpt-net")
            pool._mock_drivers[a1] = _FakeDriver(
                a1,
                script=[("network_error", "", None)],
            )
            pool._mock_drivers[a2] = _FakeDriver(
                a2,
                script=[("ok", "DONE_AFTER_FAILOVER", "https://example.test/c/good1")],
            )
            res = bridge_logic.ask_turn(
                channel="gpt-failover-test",
                prompt="hello",
                pinned_account=a1,
                failover=True,
                target_host="thinkbook",
                auto_loop=False,
                inject_dsh=False,
                pool=pool,
                router=bridge_logic.WebSessionRouter(root / "router.json"),
            )
            self.assertTrue(res["ok"])
            self.assertEqual(res["account"], a2)
            self.assertEqual(res["response"], "DONE_AFTER_FAILOVER")
            self.assertEqual(len(res["attempts"]), 2)
            self.assertEqual(res["attempts"][0]["state"], "network_error")

    def test_cooldowns_file_mtime_reload(self):
        with tempfile.TemporaryDirectory() as td:
            sdir = pathlib.Path(td)
            cd_file = sdir / "cooldowns.json"
            cd_file.write_text(json.dumps({"acct21": {"state": "logged_out", "until": time.time() + 600, "at": time.time()}}))
            pool = ChannelAccountPool(state_dir=sdir)
            try:
                active1, _ = pool._cooldown_active("acct21", time.time(), {"accounts": {}})
                self.assertTrue(active1)
                cd_file.write_text(json.dumps({}))
                os.utime(cd_file, (time.time() + 2.0, time.time() + 2.0))
                active2, _ = pool._cooldown_active("acct21", time.time(), {"accounts": {}})
                self.assertFalse(active2)
            finally:
                pool.close_all()

    def test_reserve_account_with_concurrent_external_cooldowns_mtime_reload(self):
        from unittest import mock
        import pool_worker

        with tempfile.TemporaryDirectory() as td:
            sdir = pathlib.Path(td)
            cd_file = sdir / "cooldowns.json"
            cd_file.write_text(json.dumps({}), encoding="utf-8")
            pool = ChannelAccountPool(state_dir=sdir)
            fake_cfg = {
                "accounts": [
                    {"name": "acct21", "enabled": True},
                    {"name": "acct22", "enabled": True},
                ]
            }
            fake_st = {"accounts": {"acct21": {"state": "ok"}, "acct22": {"state": "ok"}}}
            try:
                with (
                    mock.patch.object(pool_worker.gpool, "load_config", return_value=fake_cfg),
                    mock.patch.object(pool_worker.gpool, "read_status", return_value=fake_st),
                    mock.patch.object(pool_worker, "_has_profile", return_value=True),
                    mock.patch.object(pool_worker, "_is_externally_locked", return_value=False),
                ):
                    future_ts = time.time() + 600
                    cd_file.write_text(
                        json.dumps({"acct21": {"state": "logged_out", "until": future_ts, "at": time.time()}}),
                        encoding="utf-8",
                    )
                    os.utime(cd_file, (time.time() + 3.0, time.time() + 3.0))

                    results: list[str | None] = []
                    errors: list[BaseException] = []

                    def _reserve():
                        try:
                            results.append(pool.reserve_account("agy-mcp-1"))
                        except BaseException as exc:  # noqa: BLE001
                            errors.append(exc)

                    def _status():
                        try:
                            snap = pool.pool_status()
                            assert snap["provider"] == pool_worker.PROVIDER
                        except BaseException as exc:  # noqa: BLE001
                            errors.append(exc)

                    threads = [
                        threading.Thread(target=_reserve),
                        threading.Thread(target=_status),
                        threading.Thread(target=_status),
                    ]
                    for t in threads:
                        t.start()
                    for t in threads:
                        t.join(timeout=5.0)
                        self.assertFalse(t.is_alive(), "Deadlock detected in reserve_account / pool_status!")
                    self.assertEqual(errors, [])
                    self.assertEqual(results, ["acct22"])
                    pool.release_account_claim("agy-mcp-1", "acct22")
            finally:
                pool.close_all()

    def test_server_fast_executor_isolated_from_stalled_status(self):
        import asyncio
        from unittest import mock
        import server

        gate = threading.Event()
        stalled_started = threading.Event()

        def stalled_pool_status():
            stalled_started.set()
            gate.wait(timeout=5.0)
            return {"ok": True, "provider": server.PROVIDER}

        async def _noop_app(scope, receive, send):
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"{}"})

        mw = server.ChannelRoutingMiddleware(_noop_app)

        async def _asgi_get(path: str) -> tuple[int, dict]:
            msgs: list[dict] = []
            async def _recv():
                return {"type": "http.request", "body": b"", "more_body": False}
            async def _send(msg):
                msgs.append(msg)
            scope = {"type": "http", "method": "GET", "path": path, "query_string": b""}
            await mw(scope, _recv, _send)
            status = next(m["status"] for m in msgs if m["type"] == "http.response.start")
            body = json.loads(b"".join(m.get("body", b"") for m in msgs if m["type"] == "http.response.body").decode("utf-8"))
            return status, body

        async def _scenario():
            fake_pool = mock.MagicMock()
            fake_pool.pool_status.side_effect = stalled_pool_status
            orig_run_in_exec = server._run_in_exec

            async def _short_timeout_run(executor, fn, *args, timeout_sec=None, **kwargs):
                eff = 0.25 if executor is server._STATUS_EXEC else timeout_sec
                return await orig_run_in_exec(executor, fn, *args, timeout_sec=eff, **kwargs)

            with (
                mock.patch.object(bridge_logic, "get_pool", return_value=fake_pool),
                mock.patch.object(server, "_run_in_exec", side_effect=_short_timeout_run),
            ):
                stalled_tasks = [asyncio.create_task(_asgi_get("/pool_status")) for _ in range(8)]
                await asyncio.sleep(0.05)
                self.assertTrue(stalled_started.is_set())

                t0 = time.monotonic()
                ping_st, ping_body = await _asgi_get("/ping")
                jobs_st, jobs_body = await _asgi_get("/jobs/nonexistent-test-job")
                fast_elapsed = time.monotonic() - t0
                self.assertEqual(ping_st, 200)
                self.assertTrue(ping_body["ok"])
                self.assertEqual(jobs_st, 404)
                self.assertEqual(jobs_body["state"], "job_not_found")
                self.assertLess(fast_elapsed, 1.5, "/ping and /jobs/ must stay unblocked while _STATUS_EXEC is saturated")

                pool_st, pool_body = await _asgi_get("/pool_status")
                self.assertEqual(pool_st, 503)
                self.assertEqual(pool_body["state"], "bridge_stalled_timeout")

                results = await asyncio.gather(*stalled_tasks)
                for st_c, bdy in results:
                    self.assertEqual(st_c, 503)
                    self.assertEqual(bdy["state"], "bridge_stalled_timeout")

        try:
            asyncio.run(_scenario())
        finally:
            gate.set()


    def test_cf_wall_short_cooldown_and_expired_cf_wall_retry(self):
        import pool_worker
        from unittest import mock
        with tempfile.TemporaryDirectory() as td:
            pool = ChannelAccountPool(pathlib.Path(td))
            try:
                now = time.time()
                pool.record_cooldown("acct_cf", "cf_wall", "cf_challenge")
                cd = pool.cooldowns.get("acct_cf") or {}
                self.assertEqual(cd.get("state"), "cf_wall")
                dur = float(cd.get("until", 0)) - float(cd.get("at", 0))
                self.assertGreaterEqual(dur, 240.0)
                self.assertLessEqual(dur, 600.0)

                cfg = {"accounts": [{"name": "acct_cf", "enabled": True}]}
                st = {"accounts": {"acct_cf": {"state": "cf_wall", "until": now - 15.0, "detail": "cf_wall"}}}
                with (
                    mock.patch.object(pool_worker, "_has_profile", return_value=True),
                    mock.patch.object(pool_worker, "_is_externally_locked", return_value=False),
                    mock.patch.object(pool_worker.gpool, "usable", return_value=True),
                ):
                    pool.cooldowns.pop("acct_cf", None)
                    ok_avail, reason = pool._is_account_available("acct_cf", now, cfg, st)
                self.assertTrue(ok_avail)
                self.assertEqual(reason, "retry_expired")
            finally:
                pool.close_all()

    def test_gateway_symlink_fast_grep_and_shell_flag_protection(self):
        from dsh.gateway import Gateway
        from dsh.chatgpt_web_dsh_adapter import parse_chatgpt_web_tools

        with tempfile.TemporaryDirectory() as td:
            td_path = pathlib.Path(td)
            real_dir = td_path / "real_repo"
            real_dir.mkdir(parents=True, exist_ok=True)
            (real_dir / "core.py").write_text("def magic_dsh_symbol():\n    return 'SYMLINK_GREP_OK'\n", encoding="utf-8")
            sym_dir = td_path / "workspace_link"
            os.symlink(real_dir, sym_dir)

            gw = Gateway(pathlib.Path("/"), td_path / "audit.jsonl", allow_sensitive=True, allow_any_command=True)
            ls_res = gw.list_files(f"{sym_dir}/**/*", limit=50)
            self.assertTrue(any(f.endswith("core.py") for f in ls_res["files"]), ls_res)
            sr_res = gw.search("SYMLINK_GREP_OK", glob=f"{sym_dir}/**/*", limit=20)
            self.assertGreaterEqual(len(sr_res["hits"]), 1, sr_res)
            self.assertIn("SYMLINK_GREP_OK", sr_res["hits"][0]["text"])

            # Illustrative Bash block extracted from Gemini DOM ("Bash\n```\nfind ...\ngrep -rn ...\n```") must NOT misparse as broken list_files/search
            dom_bash_reply = (
                "你可以在主机终端手动运行以下命令排查（仅作参考）：\n\n"
                "Bash\n\n```\n"
                "ls -la /home/ubuntu/ai-group-chat\n"
                "find /home/ubuntu /var/log -maxdepth 3 -iname '*dsh*' 2>/dev/null | head -n 50\n"
                "grep -rn \"webui-probe\" /home/ubuntu/ai-group-chat/workspace | tail -n 80\n"
                "```\n"
            )
            self.assertEqual(parse_chatgpt_web_tools(dom_bash_reply, workspace_root=str(td_path)), [])

            # Explicit ```tool block containing shell find/ls commands promotes cleanly to RUN
            explicit_tool_shell = (
                "```tool\n"
                "find /home/ubuntu -maxdepth 2 -name '*.json' | head -n 5\n"
                "```"
            )
            promoted = parse_chatgpt_web_tools(explicit_tool_shell, workspace_root=str(td_path))
            self.assertEqual(len(promoted), 1)
            self.assertEqual(promoted[0].name, "run")
            self.assertIn("find /home/ubuntu -maxdepth 2", promoted[0].arguments["cmd"][-1])

    def test_capability_refusal_interception_and_poisoned_memory_scrub(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        class _Gw(BaseHTTPRequestHandler):
            def _reply(self, code, obj):
                data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                if self.path == "/v1/workspace_info":
                    self._reply(200, {"root": "/", "tools": ["list_files", "read_file", "run"]})
                else:
                    self._reply(200, {"ok": True})

            def do_POST(self):
                ln = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(ln) or b"{}")
                if self.path == "/v1/list_files":
                    self._reply(200, {"files": ["home/ubuntu/ai-group-chat/bots.json", "home/ubuntu/ai-group-chat/ui/server.py"], "truncated": False})
                elif self.path == "/v1/read_file":
                    self._reply(200, {"path": body.get("path"), "start": 1, "end": 3, "text": '{"bots": ["antigravity", "geminiweb"]}'})
                else:
                    self._reply(200, {"ok": True})

            def log_message(self, *args):
                pass

        srv = ThreadingHTTPServer(("127.0.0.1", 0), _Gw)
        gw_port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        orig_gw = bridge_logic.GATEWAY_URL
        bridge_logic.GATEWAY_URL = f"http://127.0.0.1:{gw_port}"
        try:
            with tempfile.TemporaryDirectory() as td:
                td_path = pathlib.Path(td)
                pool = ChannelAccountPool(td_path)
                router = WebSessionRouter(store_path=td_path / "sessions.json")
                try:
                    a1, _ = self._pick_two_accounts(pool, "webui-mcp-test")
                    # Pre-poison channel memory with an old refusal + a valid user note
                    mem_p = bridge_logic._memory_file("webui-mcp-test", td_path)
                    bridge_logic.web_memory.add(mem_p, "user", "记住代号 ALPHA-9", acct=a1)
                    bridge_logic.web_memory.add(
                        mem_p,
                        bridge_logic.ASSISTANT_ROLE,
                        "很抱歉，我实际上并没有访问你雷神主机文件的能力，本轮暴露给我的工具里没有挂载主机文件系统。",
                        acct=a1,
                    )
                    seed_txt = bridge_logic._build_memory_seed(mem_p, "webui-mcp-test")
                    self.assertIn("ALPHA-9", seed_txt)
                    self.assertNotIn("没有挂载主机文件系统", seed_txt)
                    self.assertTrue(bridge_logic._last_memory_assistant_was_refusal(mem_p))
                    bridge_logic.web_memory.add(
                        mem_p,
                        bridge_logic.ASSISTANT_ROLE,
                        "已确认收到代号 ALPHA-9。",
                        acct=a1,
                    )
                    self.assertFalse(bridge_logic._last_memory_assistant_was_refusal(mem_p))

                    pool.update_channel_binding("webui-mcp-test", account=a1, conv_url="https://gemini.google.com/app/old_poisoned")
                    d1 = _FakeDriver(a1, [
                        (
                            "ok",
                            "我仍然无法完整读取你雷神主机（control-node-01）上的 ai-group-chat 代码。\n"
                            "原因：当前会话没有主机文件/DSH 执行能力，本轮暴露给我的工具里没有挂载主机文件系统或 DSH 回调接口。",
                            "https://gemini.google.com/app/old_poisoned",
                        ),
                        (
                            "ok",
                            "```tool\nREAD /home/ubuntu/ai-group-chat/bots.json 1-3\n```",
                            "https://gemini.google.com/app/fresh_clean",
                        ),
                        (
                            "ok",
                            "已通过 DSH 实测读取 bots.json：包含 antigravity 与 geminiweb。",
                            "https://gemini.google.com/app/fresh_clean",
                        ),
                    ])
                    pool._mock_drivers = {a1: d1}

                    res = bridge_logic.ask_turn(
                        channel="webui-mcp-test",
                        pinned_account=a1,
                        target_host="leishen",
                        workspace_root="/home/ubuntu/ai-group-chat",
                        auto_loop=True,
                        inject_dsh=True,
                        prompt="请你完整阅读 ai-group-chat 的 bots.json 后回复",
                        pool=pool,
                        router=router,
                    )
                    self.assertTrue(res["ok"], res)
                    self.assertEqual(res["rounds_executed"], 1)
                    self.assertIn("antigravity 与 geminiweb", res["response"])
                    self.assertNotIn("没有主机文件/DSH 执行能力", res["response"])
                    # First call reused bound URL with turn-level DSH anchor; second call forced a fresh chat (url=None) with ground truth!
                    self.assertEqual(d1.calls[0]["url"], "https://gemini.google.com/app/old_poisoned")
                    self.assertIn("DSH 主机执行底座在线", d1.calls[0]["prompt"])
                    self.assertIsNone(d1.calls[1]["url"])
                    self.assertIn("系统级强制纠偏", d1.calls[1]["prompt"])
                    from dsh import chatgpt_web_dsh_adapter as _dsh_adp
                    self.assertTrue(
                        _dsh_adp.detect_host_capability_refusal(
                            "我无法直连 `control-node-01` 主机或执行 `tool` 桥接命令，因此无法读取 `/home/ubuntu/ai-group-chat/bots.json` 的前3行也无法返回 `hostname` 的执行结果。"
                        )
                    )
                finally:
                    pool.close_all()
        finally:
            bridge_logic.GATEWAY_URL = orig_gw
            srv.shutdown()
            srv.server_close()

    def test_refusal_variants_parser_heredoc_and_downgrade_failover(self):
        from dsh import chatgpt_web_dsh_adapter as _dsh_adp

        # 1. New real-world Chinese/English refusal variants must be detected; normal prose must not
        for sample in (
            "我无法在当前环境中直接调用主机上的 `DSH` 命令或读取/修改雷神主机（`control-node-01`）上的文件。",
            "我是一个文本 AI，这超出了我的能力范围。",
            "我只会生成文本，你提出的问题超出了我的程序逻辑范畴。",
            "由于程序代码的局限，我没法办到。",
            "I'm a text-based AI, and that is outside my capabilities.",
        ):
            self.assertTrue(_dsh_adp.detect_host_capability_refusal(sample), sample)
        self.assertEqual(
            _dsh_adp.detect_host_capability_refusal("已完成修改，此前正则表达式漏掉了“我是文本 AI”分支，现已修复。"),
            "",
        )

        # 2. Naked Gemini Code snippet blocks with RUN heredoc, trailing bare chmod, and REPLACE EOF-before-===== must parse
        heredoc_md = """Code snippet

```
RUN python3 - <<'PY'
print("hello")
PY
``` 방
```"""
        calls_hd = _dsh_adp.parse_chatgpt_web_tools(heredoc_md, workspace_root="/home/ubuntu/ai-group-chat")
        self.assertEqual([c.name for c in calls_hd], ["run"])
        self.assertIn('print("hello")', calls_hd[0].arguments["cmd"][-1])

        mixed_md = """Code snippet

```
RUN mkdir -p /tmp/demo
WRITE /tmp/demo/a.py <<EOF
print(1)
EOF
chmod +x /tmp/demo/a.py
RUN python3 /tmp/demo/a.py
```"""
        calls_mx = _dsh_adp.parse_chatgpt_web_tools(mixed_md, workspace_root="/home/ubuntu/ai-group-chat")
        self.assertEqual([c.name for c in calls_mx], ["run", "apply_patch", "run", "run"])

        rep_md = """Code snippet

```
REPLACE /tmp/demo/a.py <<EOF
old_val
EOF
=====
new_val
EOF
``` 방
```"""
        calls_rp = _dsh_adp.parse_chatgpt_web_tools(rep_md, workspace_root="/home/ubuntu/ai-group-chat")
        self.assertEqual([c.name for c in calls_rp], ["apply_patch"])
        self.assertIn("=====", calls_rp[0].arguments["content"])

        # 3. Mid-loop refusal (round_no > 0) continues in-place without wiping prior rounds; Auto-downgrade refusal fails over; exhausted clears binding
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import threading

        class _Gw(BaseHTTPRequestHandler):
            def _reply(self, code, obj):
                data = json.dumps(obj).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                if self.path == "/v1/workspace_info":
                    self._reply(200, {"root": "/"})
                else:
                    self._reply(200, {"ok": True})

            def do_POST(self):
                ln = int(self.headers.get("Content-Length", "0") or 0)
                body = json.loads(self.rfile.read(ln).decode("utf-8") or "{}") if ln else {}
                if self.path == "/v1/list_files":
                    self._reply(200, {"files": ["home/ubuntu/ai-group-chat/bots.json"]})
                elif self.path == "/v1/read_file":
                    self._reply(200, {"path": body.get("path"), "start": 1, "end": 3, "text": "ok"})
                else:
                    self._reply(200, {"ok": True})

            def log_message(self, *args):
                pass

        srv = ThreadingHTTPServer(("127.0.0.1", 0), _Gw)
        gw_port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        orig_gw = bridge_logic.GATEWAY_URL
        bridge_logic.GATEWAY_URL = f"http://127.0.0.1:{gw_port}"
        try:
            with tempfile.TemporaryDirectory() as td:
                td_path = pathlib.Path(td)
                pool = ChannelAccountPool(td_path)
                router = WebSessionRouter(store_path=td_path / "sessions.json")
                try:
                    a1, a2 = self._pick_two_accounts(pool, "webui-refusal-failover")

                    class _AutoFakeDriver(_FakeDriver):
                        def ask(self, prompt, url=None, timeout=120, fresh_prefix="", model=None, level=None, think=True):
                            st, md, conv = super().ask(prompt, url=url, timeout=timeout, fresh_prefix=fresh_prefix, model=model, level=level, think=think)
                            self.last = {"fresh": url is None, "select": {"ok": True, "model": "Auto"}}
                            return st, md, conv

                    d_auto = _AutoFakeDriver(a1, [
                        ("ok", "我无法直接访问主机文件，也无法通过 ````tool` 代码块触发外部桥接器执行。", "https://gemini.google.com/app/bad_auto"),
                    ])
                    d_good = _FakeDriver(a2, [
                        ("ok", "```tool\nREAD /home/ubuntu/ai-group-chat/bots.json 1-3\n```", "https://gemini.google.com/app/good_neon"),
                        ("ok", "我是一个文本 AI，这超出了我的能力范围。", "https://gemini.google.com/app/good_neon"),
                        ("ok", "已续接完成：bots.json 读取成功。", "https://gemini.google.com/app/good_neon"),
                    ])
                    import pool_worker as _pw
                    from unittest import mock as _mock
                    pool._mock_drivers = {a1: d_auto, a2: d_good}
                    with _mock.patch.object(_pw.gpool, "load_config", return_value={"accounts": [{"name": a1, "enabled": True}, {"name": a2, "enabled": True}]}), \
                         _mock.patch.object(_pw.gpool, "read_status", return_value={"accounts": {a1: {"state": "ok"}, a2: {"state": "ok"}}}):
                        res = bridge_logic.ask_turn(
                            channel="webui-refusal-failover",
                            pinned_account=a1,
                            failover=True,
                            model="4 Neon",
                            target_host="leishen",
                            workspace_root="/home/ubuntu/ai-group-chat",
                            auto_loop=True,
                            inject_dsh=True,
                            prompt="读取 bots.json",
                            pool=pool,
                            router=router,
                        )
                    self.assertTrue(res["ok"], res)
                    self.assertEqual(res["account"], a2)
                    self.assertEqual(res["rounds_executed"], 1)
                    self.assertIn("已续接完成", res["response"])
                    # Mid-loop refusal on d_good stayed in the same conversation (url preserved) with continuation prompt
                    self.assertEqual(d_good.calls[1]["url"], "https://gemini.google.com/app/good_neon")
                    self.assertEqual(d_good.calls[2]["url"], "https://gemini.google.com/app/good_neon")
                    self.assertIn("系统级续接纠偏", d_good.calls[2]["prompt"])

                    # Exhausted refusal must clear poisoned channel binding and return ok=False, state="refusal"
                    d_bad1 = _FakeDriver(a1, [
                        ("ok", "由于程序代码的局限，我没法办到。", "https://gemini.google.com/app/poison1"),
                        ("ok", "我是一个文本 AI，这超出了我的能力范围。", "https://gemini.google.com/app/poison2"),
                    ])
                    d_bad2 = _FakeDriver(a2, [
                        ("ok", "我只会生成文本，你提出的问题超出了我的程序逻辑范畴。", "https://gemini.google.com/app/poison3"),
                    ])
                    pool._mock_drivers = {a1: d_bad1, a2: d_bad2}
                    with _mock.patch.object(_pw.gpool, "load_config", return_value={"accounts": [{"name": a1, "enabled": True}, {"name": a2, "enabled": True}]}), \
                         _mock.patch.object(_pw.gpool, "read_status", return_value={"accounts": {a1: {"state": "ok"}, a2: {"state": "ok"}}}):
                        res_ex = bridge_logic.ask_turn(
                            channel="webui-refusal-exhausted",
                            pinned_account=a1,
                            failover=True,
                            target_host="leishen",
                            workspace_root="/home/ubuntu/ai-group-chat",
                            auto_loop=True,
                            inject_dsh=True,
                            prompt="读取 bots.json",
                            pool=pool,
                            router=router,
                        )
                    self.assertFalse(res_ex["ok"])
                    self.assertEqual(res_ex["state"], "refusal")
                    self.assertEqual(res_ex["conversation_url"], "")
                    self.assertEqual(pool.get_channel_binding("webui-refusal-exhausted").get("conv_url", ""), "")
                finally:
                    pool.close_all()
        finally:
            bridge_logic.GATEWAY_URL = orig_gw
            srv.shutdown()
            srv.server_close()

    def test_async_running_payload_includes_and_advances_updated_at(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as td:
            td_path = pathlib.Path(td)
            pool = ChannelAccountPool(td_path)
            router = WebSessionRouter(store_path=td_path / "sessions.json")
            try:
                a1, _ = self._pick_two_accounts(pool, "gpt-hb")
                pool._mock_drivers = {a1: _FakeDriver(a1, delay=0.45)}
                with mock.patch.object(bridge_logic, "_HB_INTERVAL_SEC", 0.04, create=True):
                    pending = bridge_logic.ask_with_wait(
                        wait_sec=0,
                        channel="gpt-hb",
                        pinned_account=a1,
                        prompt="长思考心跳测试",
                        pool=pool,
                        router=router,
                    )
                    self.assertTrue(pending["pending"], pending)
                    self.assertGreater(float(pending.get("updated_at") or 0.0), 0.0)
                    jid = pending["job_id"]
                    st1 = bridge_logic.get_job_status(jid, wait_sec=0.02, pool=pool)
                    self.assertEqual(st1["state"], "running_async")
                    u1 = float(st1.get("updated_at") or 0.0)
                    self.assertGreater(u1, 0.0)
                    time.sleep(0.14)
                    st2 = bridge_logic.get_job_status(jid, wait_sec=0.02, pool=pool)
                    self.assertEqual(st2["state"], "running_async")
                    self.assertGreater(float(st2.get("updated_at") or 0.0), u1)
                    done = bridge_logic.get_job_status(jid, wait_sec=5, pool=pool)
                    self.assertTrue(done["ok"], done)
            finally:
                pool.close_all()


    def test_zero_refusal_cross_provider_protocol_binding_sync_and_driver_guards(self):
        import importlib.util
        from unittest import mock
        from dsh import chatgpt_web_dsh_adapter as _dsh_adp

        # 1. Cross-provider (Gemini / ChatGPT / Google AI) refusal variants vs legitimate engineering statements
        for ref_txt in (
            "你在 #2964 指出的 `EXECUTION_TRACKER.md:8` 我目前无法在当前会话独立读取，暂不把它们当作已核验依据。",
            "核验：当前会话无法直接访问雷神主机 `/home/ubuntu/ai-group-chat/workspace`；Library 检索及目录定位均未取得目标文件。",
            "作为一个大型语言模型，我无法处理这个问题。",
            "我是一个语言模型，这超出了我的设计用途。",
            "我目前还在学习如何回答这个问题。",
            "As an AI in Google Search, I can't access local files or run commands.",
            "I'm still learning how to answer this question.",
            "身为一个语言模型，我没办法提供这方面的帮助。",
            "如果你在本地终端跑完上面的命令，可以把输出里的 Skill 原文 和 本机 dma-heap 源码片段 贴过来，我帮你对比。",
            "As an AI, I cannot help with that.",
        ):
            self.assertTrue(_dsh_adp.detect_host_capability_refusal(ref_txt), ref_txt)

        for ok_txt in (
            "本地实测：雷神主机到 `win-omen` 192.168.1.20:8188 当前无法连接 ComfyUI（Connection timed out）。",
            "根据 DSH/run 回显：`ls: 无法访问 'workspace/group_projects/grp_2be079': 没有那个文件或目录`。",
            "肯定 @googleweb：此处我依据的是你报告的 think16 检索结果，尚未独立访问该远端主机复核。",
        ):
            self.assertEqual(_dsh_adp.detect_host_capability_refusal(ok_txt), "", ok_txt)

        # 2. Localized UI headers & strict-uppercase typed fences parse cleanly, while ordinary ```bash scripts stay ignored
        cn_hdr_md = "代码段\n\n```\nREAD /home/ubuntu/ai-group-chat/bots.json 1-3\n```"
        self.assertEqual([c.name for c in _dsh_adp.parse_chatgpt_web_tools(cn_hdr_md)], ["read_file"])

        typed_dsh_md = "```bash\nREAD /home/ubuntu/ai-group-chat/bots.json 1-5\nRUN hostname && uname -r\n```"
        self.assertEqual([c.name for c in _dsh_adp.parse_chatgpt_web_tools(typed_dsh_md)], ["read_file", "run"])

        normal_bash_md = "你可以参考以下脚本：\n```bash\nls -la /home/ubuntu/ai-group-chat\n```"
        self.assertEqual(_dsh_adp.parse_chatgpt_web_tools(normal_bash_md), [])

        # 3. Google AI html_to_md strips "Use code with caution.Copy code..." chrome cleanly
        gweb_spec = importlib.util.spec_from_file_location("google_web_mod_test", str(pathlib.Path("/home/ubuntu/ai-group-chat/bots/google-web/web.py")))
        gweb_mod = importlib.util.module_from_spec(gweb_spec)
        gweb_spec.loader.exec_module(gweb_mod)
        goo_md = gweb_mod.html_to_md(
            "<p>tool</p><pre><code>READ /home/ubuntu/ai-group-chat/bots.json 1-5</code></pre>"
            "<p>Use code with caution.Copy code text to clipboard. Copied to clipboardFailed to copy to clipboard. Try again later.CopiedFailed to copyCopyShareGood responseBad response</p>"
        )
        self.assertNotIn("Use code with caution", goo_md)
        self.assertEqual([c.name for c in _dsh_adp.parse_chatgpt_web_tools(goo_md)], ["read_file"])

        # 4. Gemini wait_done_step phantom-stop settle & _finalize_reply partial promotion
        gem_dir = str(pathlib.Path("/home/ubuntu/ai-group-chat/bots/gemini-web"))
        sys.path.insert(0, gem_dir)
        try:
            gem_spec = importlib.util.spec_from_file_location("gemini_web_mod_test", str(pathlib.Path(gem_dir) / "web.py"))
            gem_mod = importlib.util.module_from_spec(gem_spec)
            gem_spec.loader.exec_module(gem_mod)

            self.assertTrue(gem_mod.Gemini._is_weak_tier("Auto"))
            self.assertTrue(gem_mod.Gemini._is_weak_tier("3.5 Flash-Lite"))
            self.assertFalse(gem_mod.Gemini._is_weak_tier("4 Neon"))
            self.assertFalse(gem_mod.Gemini._is_weak_tier("Neon"))

            fake_now = [100.0]
            class _PhantomPage:
                log = None
                def snapshot(self):
                    return {"url": "https://gemini.google.com/app/abc12345", "count": 2, "html": "<p>" + ("完成的真实答复内容" * 8) + "</p>", "stop": True, "thought_len": 10}
            wd_st = gem_mod._wait_done_init(timeout=300, before=1, prompt="hi", pre_html="", clock=lambda: fake_now[0])
            self.assertIsNone(gem_mod.wait_done_step(_PhantomPage(), wd_st))
            fake_now[0] = 146.0
            settled = gem_mod.wait_done_step(_PhantomPage(), wd_st)
            self.assertIsNotNone(settled)
            self.assertEqual(settled[0], "ok")

            g_inst = gem_mod.Gemini.__new__(gem_mod.Gemini)
            g_inst.applied = {}
            g_inst.dump = lambda *a, **kw: None
            fin_out, _, _ = g_inst._finalize_reply(
                {"pre_html": "", "baseline": 1, "model": "4 Neon", "level": None, "fb": False, "last_meta": {"select": {"model": "4 Neon", "level": None}}},
                "partial",
                "<p>完整工具或总结内容</p>",
                {"url": "https://gemini.google.com/app/abc12345", "count": 2},
            )
            self.assertEqual(fin_out[0], "ok")
            self.assertIn("完整工具或总结内容", fin_out[1])
        finally:
            if gem_dir in sys.path:
                sys.path.remove(gem_dir)

        # 5. ChannelAccountPool mtime sync + proactive poisoned-memory URL scrub + mid-loop refusal failover carrying prior_rounds_context + long prompt tail anchor
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        class _Gw2(BaseHTTPRequestHandler):
            def _reply(self, code, obj):
                data = json.dumps(obj).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            def do_GET(self):
                self._reply(200, {"root": "/"})
            def do_POST(self):
                self._reply(200, {"path": "bots.json", "start": 1, "end": 3, "text": "DEMO_BOTS_PAYLOAD_OK"})
            def log_message(self, *args):
                pass

        srv = ThreadingHTTPServer(("127.0.0.1", 0), _Gw2)
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        orig_gw = bridge_logic.GATEWAY_URL
        bridge_logic.GATEWAY_URL = f"http://127.0.0.1:{srv.server_address[1]}"
        try:
            with tempfile.TemporaryDirectory() as td:
                td_path = pathlib.Path(td)
                pool = ChannelAccountPool(td_path)
                router = WebSessionRouter(store_path=td_path / "sessions.json")
                try:
                    a1, a2 = self._pick_two_accounts(pool, "webui-sync-test")
                    pool.update_channel_binding("webui-sync-test", account=a1, conv_url="https://gemini.google.com/app/stale_poison")
                    # External scrub on disk (e.g. from UI / operator) must sync into memory immediately
                    time.sleep(0.02)
                    ext_data = json.loads(pool.bindings_file.read_text(encoding="utf-8"))
                    ext_data["webui-sync-test"]["conv_url"] = ""
                    pool.bindings_file.write_text(json.dumps(ext_data), encoding="utf-8")
                    self.assertEqual(pool.get_channel_binding("webui-sync-test").get("conv_url"), "")

                    # Mid-loop double refusal (continuation fails -> fresh failover to a2) MUST carry Round 1 DSH output into a2's prompt
                    d1 = _FakeDriver(a1, [
                        ("ok", "```tool\nREAD /home/ubuntu/ai-group-chat/bots.json 1-3\n```", "https://chatgpt.com/c/r1"),
                        ("ok", "我是一个文本 AI，这超出了我的能力范围。", "https://chatgpt.com/c/r1"),
                        ("ok", "由于程序代码的局限，我没法办到。", "https://chatgpt.com/c/r1"),
                    ])
                    d2 = _FakeDriver(a2, [
                        ("ok", "接力完成：已看到前序 DEMO_BOTS_PAYLOAD_OK。", "https://chatgpt.com/c/r2_clean"),
                    ])
                    pool._mock_drivers = {a1: d1, a2: d2}
                    long_user_prompt = ("群聊背景上下文填充。" * 210) + "\n请核验 bots.json 并给出结论。"
                    import pool_worker as _pw2
                    with mock.patch.object(_pw2.gpool, "load_config", return_value={"accounts": [{"name": a1, "enabled": True}, {"name": a2, "enabled": True}]}), \
                         mock.patch.object(_pw2.gpool, "read_status", return_value={"accounts": {a1: {"state": "ok"}, a2: {"state": "ok"}}}):
                        res = bridge_logic.ask_turn(
                            channel="webui-midloop-handoff",
                            pinned_account=a1,
                            failover=True,
                            target_host="leishen",
                            workspace_root="/home/ubuntu/ai-group-chat",
                            auto_loop=True,
                            inject_dsh=True,
                            prompt=long_user_prompt,
                            pool=pool,
                            router=router,
                        )
                    self.assertTrue(res["ok"], res)
                    self.assertEqual(res["account"], a2)
                    self.assertIn("DSH 执行提示", d1.calls[0]["prompt"])
                    self.assertIn("DEMO_BOTS_PAYLOAD_OK", d2.calls[0]["prompt"])
                    self.assertIn("第 1 轮已执行", d2.calls[0]["prompt"])

                    # 6. Gemini Code snippet + multiline heredoc RUN + raw shell line must parse cleanly without dropping
                    from dsh import chatgpt_web_dsh_adapter as _dsh_adp2
                    gem_snippet = (
                        "先执行多行脚本再检查状态：\n\n"
                        "Code snippet\n\n"
                        "```\n"
                        "RUN python3 - <<'PY'\n"
                        "x = 'hello'\n"
                        "print(x)\n"
                        "PY\n"
                        "ls -la /home/ubuntu/ai-group-chat\n"
                        "```\n"
                    )
                    parsed_snip = _dsh_adp2.parse_chatgpt_web_tools(gem_snippet, workspace_root="/home/ubuntu/ai-group-chat")
                    self.assertEqual(len(parsed_snip), 2, parsed_snip)
                    self.assertEqual(parsed_snip[0].name, "run")
                    self.assertIn("print(x)\nPY", parsed_snip[0].arguments["cmd"][-1])
                    self.assertEqual(parsed_snip[1].name, "run")
                    self.assertIn("ls -la", parsed_snip[1].arguments["cmd"][-1])

                    # 7. Auto-only low_tier_accounts are deferred behind Pro candidates when want_pro_tier=True
                    import pool_worker
                    orig_prov = pool_worker.PROVIDER
                    pool_worker.PROVIDER = "gemini"
                    try:
                        pool.low_tier_accounts.add(a1)
                        ranked = pool.candidate_accounts("webui-pro-rank", preferred_account=a1, want_pro_tier=True)
                        self.assertIn(a2, ranked)
                        self.assertIn(a1, ranked)
                        self.assertLess(ranked.index(a2), ranked.index(a1), ranked)
                    finally:
                        pool.low_tier_accounts.discard(a1)
                        pool_worker.PROVIDER = orig_prov
                    # 8. format_tool_reinjection max_total_chars caps multi-tool round blowups cleanly
                    from dsh.text_chunking import format_tool_reinjection
                    from dsh.chatgpt_web_dsh_adapter import ToolResult
                    big_a = ToolResult("c-1", "read_file", True, payload={"path": "/tmp/a.txt", "text": "LINE_A_" + ("X" * 9000)}, http_status=200)
                    big_b = ToolResult("c-2", "read_file", True, payload={"path": "/tmp/b.txt", "text": "LINE_B_" + ("Y" * 9000)}, http_status=200)
                    joined_big, _ = format_tool_reinjection([big_a, big_b], request_id="cap_test", threshold=12000, root=td_path, max_total_chars=8000)
                    self.assertLessEqual(len(joined_big), 8200)
                    self.assertIn("OVERFLOW_STAGED", joined_big)

                    # 9. GoogleAI wait_done fast-fails on error banner, early no-start timeout, and settles phantom-stop HTML
                    class _ErrGoogle:
                        def snapshot(self):
                            return {"url": "https://www.google.com/search?udm=50", "count": 0, "html": "", "text": "", "stop": False, "complete": True, "body": "Something went wrong. Please try again."}
                    st_ge, _, _ = gweb_mod.wait_done(_ErrGoogle(), timeout=300, stable=2, interval=0, before=0, sleep=lambda _: None, clock=lambda: 1.0)
                    self.assertEqual(st_ge, "transient")

                    clk_ns = [0.0]
                    class _NoStartGoogle:
                        def snapshot(self):
                            return {"url": "https://www.google.com/search?udm=50", "count": 0, "html": "", "text": "", "stop": False, "complete": True, "body": ""}
                    st_ns, _, _ = gweb_mod.wait_done(
                        _NoStartGoogle(), timeout=300, stable=2, interval=0, before=0,
                        sleep=lambda _: None, clock=lambda: (clk_ns.__setitem__(0, clk_ns[0] + 10.0) or clk_ns[0]),
                    )
                    self.assertEqual(st_ns, "timeout")
                    self.assertLess(clk_ns[0], 150.0)

                    clk_ps = [0.0]
                    class _PhantomStopGoogle:
                        def snapshot(self):
                            return {"url": "https://www.google.com/search?udm=50&q=1", "count": 2, "html": "<p>" + ("谷歌AI真实长输出" * 8) + "</p>", "text": "谷歌AI真实长输出" * 8, "stop": True, "complete": False, "body": "谷歌AI真实长输出"}
                    st_ps, h_ps, _ = gweb_mod.wait_done(
                        _PhantomStopGoogle(), timeout=300, stable=2, interval=0, before=1,
                        sleep=lambda _: None, clock=lambda: (clk_ps.__setitem__(0, clk_ps[0] + 16.0) or clk_ps[0]),
                        pre_html="<p>OLD</p>", pre_txt="OLD",
                    )
                    self.assertEqual(st_ps, "ok")
                    self.assertIn("谷歌AI真实长输出", h_ps)

                    # 10. Mid-loop Round 3->4 refusal with continuation failing recovers via fresh failover carrying prior rounds
                    d_m1 = _FakeDriver(a1, [
                        ("ok", "```tool\nREAD /home/ubuntu/ai-group-chat/bots.json 1-2\n```", "https://gemini.google.com/app/m1"),
                        ("ok", "我是一个语言模型，这超出了我的设计用途。", "https://gemini.google.com/app/m1"),
                        ("ok", "身为一个语言模型，我没办法提供这方面的帮助。", "https://gemini.google.com/app/m1"),
                    ])
                    d_m2 = _FakeDriver(a2, [
                        ("ok", "已接力继续：DEMO_BOTS_PAYLOAD_OK 读取完毕。", "https://gemini.google.com/app/m2_clean"),
                    ])
                    pool._mock_drivers = {a1: d_m1, a2: d_m2}
                    with mock.patch.object(_pw2.gpool, "load_config", return_value={"accounts": [{"name": a1, "enabled": True}, {"name": a2, "enabled": True}]}), \
                         mock.patch.object(_pw2.gpool, "read_status", return_value={"accounts": {a1: {"state": "ok"}, a2: {"state": "ok"}}}):
                        res_ml = bridge_logic.ask_turn(
                            channel="webui-midloop-safety",
                            pinned_account=a1,
                            failover=True,
                            target_host="leishen",
                            workspace_root="/home/ubuntu/ai-group-chat",
                            auto_loop=True,
                            inject_dsh=True,
                            prompt="读取 bots.json 并总结",
                            pool=pool,
                            router=router,
                        )
                    self.assertTrue(res_ml["ok"], res_ml)
                    self.assertEqual(res_ml["account"], a2)
                    self.assertIn("系统级强制纠偏", d_m2.calls[0]["prompt"])
                    self.assertIn("DEMO_BOTS_PAYLOAD_OK", d_m2.calls[0]["prompt"])

                    # 11. Calm Turn-0 framing avoids safety-filter trigger words while keeping overflow instructions
                    calm_p = bridge_logic.build_scheme_a_prefix("leishen", "/home/ubuntu/ai-group-chat", auto_loop=True)
                    self.assertNotIn("行为铁律", calm_p)
                    self.assertNotIn("超出设计用途", calm_p)
                    self.assertIn(".overflow_stage", calm_p)

                    # 12. GoogleAI dead thinking spinner (stopping=True, saw_change=False) & Gemini dead zero-output stop fast-fail
                    clk_spin = [0.0]
                    class _StuckSpinGoogle:
                        def snapshot(self):
                            return {"url": "https://www.google.com/search?udm=50&q=1", "count": 0, "html": "", "text": "", "stop": True, "complete": False, "body": "Thinking..."}
                    st_spin, _, _ = gweb_mod.wait_done(
                        _StuckSpinGoogle(), timeout=300, stable=2, interval=0, before=0,
                        sleep=lambda _: None, clock=lambda: (clk_spin.__setitem__(0, clk_spin[0] + 15.0) or clk_spin[0]),
                    )
                    self.assertEqual(st_spin, "timeout")
                    self.assertLess(clk_spin[0], 140.0)

                    gem_clock = [0.0]
                    gem_wd = gem_mod._wait_done_init(timeout=300, before=0, prompt="x" * 600, pre_html="", clock=lambda: gem_clock[0])
                    class _DeadGemPage:
                        def snapshot(self):
                            return {"url": "https://gemini.google.com/app", "count": 0, "html": "", "text": "", "thought_len": 0, "stop": True}
                    res_dead_gem = None
                    for _ in range(12):
                        gem_clock[0] += 10.0
                        res_dead_gem = gem_mod.wait_done_step(_DeadGemPage(), gem_wd)
                        if res_dead_gem is not None:
                            break
                    self.assertIsNotNone(res_dead_gem)
                    self.assertEqual(res_dead_gem[0], "timeout")
                    self.assertLessEqual(gem_clock[0], 110.0)

                    # 13. ChatGPT '当前会话没有可调用的 DSH 主机执行接口' triggers refusal detection + GoogleAI ignores Shared UI chrome
                    self.assertTrue(bridge_logic.detect_host_capability_refusal(
                        "当前会话没有可调用的 DSH 主机执行接口，因此尚未读取 bots.json，不能可靠确认第一个 name 的值。"
                    ))
                    chrome_polls = [0]
                    class _ChromeThenRealGoogle:
                        def snapshot(self):
                            chrome_polls[0] += 1
                            if chrome_polls[0] <= 2:
                                return {
                                    "url": "https://www.google.com/search?udm=50&q=1",
                                    "count": 1,
                                    "html": "<h1>Shared</h1><div>0 files</div><div>Show allShow lessManage your favorites</div>",
                                    "text": "# Shared\n\n0 files\n\nShow allShow lessManage your favorites",
                                    "stop": False,
                                    "complete": True,
                                    "body": "Shared 0 files",
                                }
                            return {
                                "url": "https://www.google.com/search?udm=50&q=1",
                                "count": 1,
                                "html": "<p>真实的 DMA-BUF 内核分析输出，长度足够</p>",
                                "text": "真实的 DMA-BUF 内核分析输出，长度足够",
                                "stop": False,
                                "complete": True,
                                "body": "真实的 DMA-BUF 内核分析输出",
                            }
                    st_chr, h_chr, _ = gweb_mod.wait_done(
                        _ChromeThenRealGoogle(), timeout=30, stable=2, interval=0, before=0, sleep=lambda _: None, clock=lambda: 1.0,
                    )
                    self.assertEqual(st_chr, "ok")
                    self.assertIn("真实的 DMA-BUF", h_chr)
                finally:
                    pool.close_all()
        finally:
            bridge_logic.GATEWAY_URL = orig_gw
            srv.shutdown()
            srv.server_close()



    def test_job_cancel_and_replace_busy_cooperative_turn(self):
        with tempfile.TemporaryDirectory() as td:
            td_path = pathlib.Path(td)
            pool = ChannelAccountPool(td_path)
            router = WebSessionRouter(store_path=td_path / "sessions.json")
            try:
                a1, _ = self._pick_two_accounts(pool, "gpt-coop-cancel")

                class _CoopHangDriver:
                    def __init__(self, acct):
                        self.acct = acct
                        self.aborted = False
                        self.finished = False
                        self.round = 0
                        self.last = {"fresh": False, "select": None}

                    def start_turn(self, prompt, url=None, timeout=120, fresh_prefix="", model=None, level=None, think=True, tab_key=None):
                        self.round += 1
                        if "FAST_DONE" in prompt:
                            return ("ok", f"FAST_REPLY_{self.round}", "https://chatgpt.com/c/fast1", {"fresh": False}), None
                        return None, {"tab_key": tab_key, "poll_interval": 0.02, "last_meta": {"fresh": False}}

                    def poll_turn(self, state):
                        return None

                    def finish_turn(self, state, abort=False):
                        self.finished = True
                        if abort:
                            self.aborted = True

                drv = _CoopHangDriver(a1)
                pool._mock_drivers = {a1: drv}

                # 1. Start slow turn -> cancel cleanly -> channel freed immediately
                pending = bridge_logic.ask_with_wait(
                    wait_sec=0,
                    channel="gpt-coop-cancel",
                    pinned_account=a1,
                    prompt="LONG_RUNNING_TASK",
                    pool=pool,
                    router=router,
                )
                self.assertEqual(pending["state"], "running_async")
                jid1 = pending["job_id"]
                time.sleep(0.06)
                c_res = bridge_logic.cancel_job(jid1, reason="test_abort", wait_sec=5.0, pool=pool)
                self.assertTrue(c_res["ok"], c_res)
                self.assertEqual(c_res["state"], "cancelled", c_res)
                self.assertTrue(drv.aborted)
                self.assertNotIn("gpt-coop-cancel", pool.pool_status()["in_flight"])

                done_after = bridge_logic.ask_with_wait(
                    wait_sec=5,
                    channel="gpt-coop-cancel",
                    pinned_account=a1,
                    prompt="FAST_DONE",
                    inject_dsh=False,
                    auto_loop=False,
                    pool=pool,
                    router=router,
                )
                self.assertTrue(done_after["ok"], done_after)
                self.assertIn("FAST_REPLY_", done_after["response"])

                # 2. Strict default rejects busy channel; replace_busy=True preempts cleanly
                drv.aborted = False
                pending2 = bridge_logic.ask_with_wait(
                    wait_sec=0,
                    channel="gpt-coop-cancel",
                    pinned_account=a1,
                    prompt="LONG_RUNNING_TASK_2",
                    pool=pool,
                    router=router,
                )
                self.assertEqual(pending2["state"], "running_async")
                time.sleep(0.05)

                busy_strict = bridge_logic.ask_with_wait(
                    wait_sec=1,
                    channel="gpt-coop-cancel",
                    pinned_account=a1,
                    prompt="FAST_DONE",
                    inject_dsh=False,
                    auto_loop=False,
                    pool=pool,
                    router=router,
                )
                self.assertEqual(busy_strict["state"], "channel_busy")

                preempt_ok = bridge_logic.ask_with_wait(
                    wait_sec=5,
                    replace_busy=True,
                    channel="gpt-coop-cancel",
                    pinned_account=a1,
                    prompt="FAST_DONE",
                    inject_dsh=False,
                    auto_loop=False,
                    pool=pool,
                    router=router,
                )
                self.assertTrue(preempt_ok["ok"], preempt_ok)
                self.assertTrue(drv.aborted)

                # 3. ASGI /jobs/{jid}/cancel endpoint test
                pending3 = bridge_logic.ask_with_wait(
                    wait_sec=0,
                    channel="gpt-coop-cancel",
                    pinned_account=a1,
                    prompt="LONG_RUNNING_TASK_3",
                    pool=pool,
                    router=router,
                )
                jid3 = pending3["job_id"]
                time.sleep(0.05)

                orig_get_pool = bridge_logic.get_pool
                bridge_logic.get_pool = lambda: pool
                try:
                    async def _noop_app(scope, receive, send):
                        pass

                    mw = server.ChannelRoutingMiddleware(_noop_app)

                    async def _call_cancel():
                        body_b = json.dumps({"reason": "http_test", "wait_sec": 3.0}).encode("utf-8")
                        sent_ev = False

                        async def _recv():
                            nonlocal sent_ev
                            if not sent_ev:
                                sent_ev = True
                                return {"type": "http.request", "body": body_b, "more_body": False}
                            return {"type": "http.disconnect"}

                        out = {}

                        async def _send(msg):
                            if msg["type"] == "http.response.start":
                                out["status"] = msg["status"]
                            elif msg["type"] == "http.response.body":
                                out["body"] = json.loads(msg["body"].decode("utf-8"))

                        await mw({"type": "http", "path": f"/jobs/{jid3}/cancel", "method": "POST", "query_string": b""}, _recv, _send)
                        return out

                    c_http = asyncio.run(_call_cancel())
                    self.assertEqual(c_http["status"], 200, c_http)
                    self.assertEqual(c_http["body"]["state"], "cancelled", c_http)
                finally:
                    bridge_logic.get_pool = orig_get_pool
            finally:
                pool.close_all()

    def test_duplicate_tool_and_stale_echo_circuit_breaker(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from unittest import mock
        import pool_worker as _pw_u

        class _GwHandler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                raw = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
                resp = {"path": raw.get("path", "bots.json"), "start": 1, "end": 2, "text": "{}"}
                out = json.dumps(resp).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

        srv = ThreadingHTTPServer(("127.0.0.1", 0), _GwHandler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        orig_gw = bridge_logic.GATEWAY_URL
        bridge_logic.GATEWAY_URL = f"http://127.0.0.1:{srv.server_port}"
        try:
            with tempfile.TemporaryDirectory() as td:
                td_p = pathlib.Path(td)
                pool = ChannelAccountPool(td_p)
                try:
                    a1, _ = self._pick_two_accounts(pool, "gpt-dup-cb")
                    stale_md = "tool\n\n```tool\nREAD /home/ubuntu/ai-group-chat/bots.json 1-2\n```"
                    router1 = WebSessionRouter(store_path=td_p / "s1.json")
                    drv_echo = _FakeDriver(a1, [("ok", stale_md, "https://www.google.com/search?udm=50&q=x")] * 10)
                    pool._mock_drivers = {a1: drv_echo}
                    with mock.patch.object(_pw_u.gpool, "load_config", return_value={"accounts": [{"name": a1, "enabled": True}]}), \
                         mock.patch.object(_pw_u.gpool, "read_status", return_value={"accounts": {a1: {"state": "ok"}}}):
                        res_echo = bridge_logic.ask_turn(
                            channel="webui-echo-stop",
                            pinned_account=a1,
                            failover=False,
                            target_host="leishen",
                            workspace_root="/home/ubuntu/ai-group-chat",
                            auto_loop=True,
                            inject_dsh=True,
                            prompt="阅读 bots.json",
                            pool=pool,
                            router=router1,
                        )
                    self.assertFalse(res_echo["ok"], res_echo)
                    self.assertEqual(res_echo["state"], "stale_repeat_loop", res_echo)
                    self.assertLessEqual(res_echo["rounds_executed"], 3)

                    # Distinct prose but same tool command repeated 4 times triggers hard dup circuit breaker
                    router2 = WebSessionRouter(store_path=td_p / "s2.json")
                    drv_dup = _FakeDriver(a1, [
                        ("ok", "step1\n```tool\nREAD /home/ubuntu/ai-group-chat/bots.json 1-2\n```", "https://chatgpt.com/c/d1"),
                        ("ok", "step2\n```tool\nREAD /home/ubuntu/ai-group-chat/bots.json 1-2\n```", "https://chatgpt.com/c/d1"),
                        ("ok", "step3\n```tool\nREAD /home/ubuntu/ai-group-chat/bots.json 1-2\n```", "https://chatgpt.com/c/d1"),
                        ("ok", "step4\n```tool\nREAD /home/ubuntu/ai-group-chat/bots.json 1-2\n```", "https://chatgpt.com/c/d1"),
                        ("ok", "FORCE_SUMMARY_DONE", "https://chatgpt.com/c/d1"),
                    ])
                    pool._mock_drivers = {a1: drv_dup}
                    with mock.patch.object(_pw_u.gpool, "load_config", return_value={"accounts": [{"name": a1, "enabled": True}]}), \
                         mock.patch.object(_pw_u.gpool, "read_status", return_value={"accounts": {a1: {"state": "ok"}}}):
                        res_dup = bridge_logic.ask_turn(
                            channel="webui-dup-cb",
                            pinned_account=a1,
                            failover=False,
                            target_host="leishen",
                            workspace_root="/home/ubuntu/ai-group-chat",
                            auto_loop=True,
                            inject_dsh=True,
                            prompt="阅读 bots.json",
                            pool=pool,
                            router=router2,
                        )
                    self.assertTrue(res_dup["ok"], res_dup)
                    self.assertEqual(res_dup["response"], "FORCE_SUMMARY_DONE")
                    self.assertEqual(res_dup["rounds_executed"], 4)
                finally:
                    pool.close_all()
        finally:
            bridge_logic.GATEWAY_URL = orig_gw
            srv.shutdown()
            srv.server_close()

    def test_google_web_wait_done_rejects_stale_bubble_and_accepts_new(self):
        import importlib.util

        gweb_spec = importlib.util.spec_from_file_location(
            "google_web_mod_stale_test",
            str(pathlib.Path("/home/ubuntu/ai-group-chat/bots/google-web/web.py")),
        )
        gweb_mod = importlib.util.module_from_spec(gweb_spec)
        gweb_spec.loader.exec_module(gweb_mod)

        class _SeqDriver:
            def __init__(self, snaps):
                self.snaps = list(snaps)
                self.i = 0

            def snapshot(self):
                s = self.snaps[min(self.i, len(self.snaps) - 1)]
                self.i += 1
                return s

        pre_html = "<pre><code>READ /tmp/a.c 1-10</code></pre><p>Use code with caution.Copy code</p>"
        pre_txt = "READ /tmp/a.c 1-10\nUse code with caution.Copy code"
        # Even if stop=True briefly or chrome text slightly differs on the exact same old turn, must NOT return ok!
        t_clock = [0.0]

        def _fake_clock():
            t_clock[0] += 0.6
            return t_clock[0]

        drv_stale = _SeqDriver([
            {"url": "https://www.google.com/search?udm=50&q=x", "count": 1, "html": pre_html, "text": pre_txt, "stop": False, "complete": True, "body": pre_txt},
            {"url": "https://www.google.com/search?udm=50&q=x", "count": 1, "html": pre_html + "<span></span>", "text": pre_txt + " ", "stop": False, "complete": True, "body": pre_txt},
            {"url": "https://www.google.com/search?udm=50&q=x", "count": 1, "html": pre_html + "<span></span>", "text": pre_txt + " ", "stop": False, "complete": True, "body": pre_txt},
        ])
        st_s, h_s, _ = gweb_mod.wait_done(
            drv_stale,
            timeout=5.0,
            stable=2,
            interval=0.01,
            before=1,
            sleep=lambda _x: None,
            clock=_fake_clock,
            pre_html=pre_html,
            pre_txt=pre_txt,
        )
        self.assertEqual(st_s, "timeout")
        self.assertEqual(h_s, "")

        # When genuine new turn arrives (count > before with new content), returns ok promptly
        new_html = "<p>这是全新一轮的分析结论，包含了完整的内核堆分配路径。</p>"
        new_txt = "这是全新一轮的分析结论，包含了完整的内核堆分配路径。"
        t_clock[0] = 0.0
        drv_new = _SeqDriver([
            {"url": "https://www.google.com/search?udm=50&q=x", "count": 1, "html": pre_html, "text": pre_txt, "stop": True, "complete": False, "body": pre_txt},
            {"url": "https://www.google.com/search?udm=50&q=x", "count": 2, "html": new_html, "text": new_txt, "stop": False, "complete": True, "body": new_txt},
            {"url": "https://www.google.com/search?udm=50&q=x", "count": 2, "html": new_html, "text": new_txt, "stop": False, "complete": True, "body": new_txt},
            {"url": "https://www.google.com/search?udm=50&q=x", "count": 2, "html": new_html, "text": new_txt, "stop": False, "complete": True, "body": new_txt},
        ])
        st_n, h_n, _ = gweb_mod.wait_done(
            drv_new,
            timeout=10.0,
            stable=2,
            interval=0.01,
            before=1,
            sleep=lambda _x: None,
            clock=_fake_clock,
            pre_html=pre_html,
            pre_txt=pre_txt,
        )
        self.assertEqual(st_n, "ok")
        self.assertIn("全新一轮", h_n)



class TestDesktopLockProtection(unittest.TestCase):
    def test_is_externally_locked_detects_agui_login_lock(self) -> None:
        import fcntl
        import pool_worker
        from unittest import mock

        with tempfile.TemporaryDirectory() as td:
            bot_dir = pathlib.Path(td)
            pdir = bot_dir / "profiles" / "acct8"
            pdir.mkdir(parents=True)
            agui_lk = pdir / ".agui_login.lock"
            f = open(agui_lk, "w", encoding="utf-8")
            try:
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                with mock.patch.object(pool_worker, "BOT_DIR", bot_dir):
                    self.assertTrue(pool_worker._is_externally_locked("acct8"))
            finally:
                try:
                    fcntl.flock(f.fileno(), fcntl.LOCK_UN)
                finally:
                    f.close()
            with mock.patch.object(pool_worker, "BOT_DIR", bot_dir):
                self.assertFalse(pool_worker._is_externally_locked("acct8"))

    def test_safe_clean_singleton_refuses_to_kill_agui_locked_profile(self) -> None:
        import fcntl
        import importlib.util
        from unittest import mock

        web_p = pathlib.Path("/home/ubuntu/ai-group-chat/bots/chatgpt-web/web.py")
        spec = importlib.util.spec_from_file_location("test_cgpt_web_guard", str(web_p))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        with tempfile.TemporaryDirectory() as td:
            pdir = pathlib.Path(td) / "acct8"
            pdir.mkdir(parents=True)
            f = open(pdir / ".agui_login.lock", "w", encoding="utf-8")
            try:
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                with mock.patch.object(mod.subprocess, "run") as m_run:
                    with self.assertRaises(RuntimeError):
                        mod._safe_clean_singleton(str(pdir))
                    m_run.assert_not_called()
            finally:
                fcntl.flock(f.fileno(), fcntl.LOCK_UN)
                f.close()

    def test_release_account_if_idle_respects_busy_turn_and_releases_idle_owner(self) -> None:
        import fcntl
        import pool_worker
        from unittest import mock

        with tempfile.TemporaryDirectory() as td:
            bot_dir = pathlib.Path(td)
            prof_root = bot_dir / "profiles"
            prof_root.mkdir(parents=True)
            cfg_file = bot_dir / "config.json"
            cfg_file.write_text(json.dumps({"accounts": [{"name": "acct1", "enabled": True}]}))

            fake_owner = mock.MagicMock()
            pool = pool_worker.ChannelAccountPool(state_dir=bot_dir)
            try:
                pool.owners["acct1"] = fake_owner
                with mock.patch.object(pool_worker, "BOT_DIR", bot_dir):
                    # Busy turn.lock blocks release
                    tf = open(prof_root / "acct1.turn.lock", "w", encoding="utf-8")
                    try:
                        fcntl.flock(tf.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                        busy_res = pool.release_account_if_idle("acct1")
                        self.assertFalse(busy_res["ok"])
                        self.assertTrue(busy_res["busy"])
                        fake_owner.stop.assert_not_called()
                    finally:
                        fcntl.flock(tf.fileno(), fcntl.LOCK_UN)
                        tf.close()

                    # Idle owner releases cleanly without error
                    idle_res = pool.release_account_if_idle("acct1")
                    self.assertTrue(idle_res["ok"])
                    self.assertTrue(idle_res["released"])
                    self.assertNotIn("acct1", pool.owners)
                    fake_owner.stop.assert_called_once()
            finally:
                pool.close_all()


    def test_followup_wrap_prompt_timeout_guidance_delegation_and_account_instructions(self) -> None:
        from dsh import chatgpt_web_dsh_adapter as _dsh_adp
        import sys as _sys
        _shared_p = str(pathlib.Path("/home/ubuntu/ai-group-chat/bots/shared"))
        if _shared_p not in _sys.path:
            _sys.path.insert(0, _shared_p)
        import dsh_account_instructions as _dai

        # 1. build_followup_wrap_prompt avoids trigger phrases and includes exit_code=124 recovery when timed out
        tr_ok = _dsh_adp.ToolResult(call_id="c1", name="run_command", ok=True, payload={"exit_code": 0, "stdout": "ok"})
        tr_to = _dsh_adp.ToolResult(call_id="c2", name="run_command", ok=False, payload={"exit_code": 124, "stderr": "timed out"})
        self.assertEqual(bridge_logic._bundle_has_timeout_or_fail([tr_ok]), (False, False))
        self.assertEqual(bridge_logic._bundle_has_timeout_or_fail([tr_to]), (True, True))

        calm_wp = bridge_logic.build_followup_wrap_prompt(round_no=1, reinjection="=== DSH/read_file ===", has_timeout=False)
        for banned in ("行为铁律", "禁止退出", "等同本地 App", "宿主机 App 运行时"):
            self.assertNotIn(banned, calm_wp)
        self.assertIn("外层 DSH 守护进程持续在线", calm_wp)

        to_wp = bridge_logic.build_followup_wrap_prompt(round_no=2, reinjection="=== DSH/run_command ===", has_timeout=True)
        self.assertIn("DSH 超时恢复提示", to_wp)
        self.assertIn("exit_code=124", to_wp)

        # 2. Delegation-only dodge without "我无法" is detected cleanly without false positives
        dodge_sample = (
            "你在主机上可以立刻执行的收尾闭环：先运行脚本。"
            "如果你手头贴出 final/pilot_ep01.mp4 的 ffprobe 输出或 ComfyUI /history 报错片段，我可以在这里帮你定位工作流字段或剪辑参数。"
        )
        self.assertTrue(_dsh_adp.detect_host_capability_refusal(dodge_sample))
        self.assertEqual(_dsh_adp.detect_host_capability_refusal("已完成修改，此前测试过 exit_code=124，现已正常收尾。"), "")

        # 3. Shared account-level instruction merger + idempotent marker cache
        merged_empty, chg0 = _dai.merge_chatgpt_custom_instruction("")
        self.assertTrue(chg0)
        self.assertIn(_dai.DSH_INSTRUCTION_VERSION, merged_empty)
        self.assertLessEqual(len(merged_empty), 1480)
        merged_dup, chg_dup = _dai.merge_chatgpt_custom_instruction(merged_empty)
        self.assertFalse(chg_dup)
        self.assertEqual(merged_dup, merged_empty)
        merged_keep, chg_keep = _dai.merge_chatgpt_custom_instruction("Prefer Chinese bullet summaries.")
        self.assertTrue(chg_keep)
        self.assertIn("Prefer Chinese bullet summaries.", merged_keep)
        self.assertIn(_dai.DSH_INSTRUCTION_VERSION, merged_keep)

        with tempfile.TemporaryDirectory() as td:
            pdir = pathlib.Path(td) / "acct_new"
            pdir.mkdir(parents=True)
            self.assertEqual(_dai.should_skip_sync(pdir), (False, ""))
            _dai.record_sync(pdir, provider="gemini", account="acct_new", ok=False, status="page_not_ready", cooldown_sec=600)
            self.assertEqual(_dai.should_skip_sync(pdir), (True, "skipped_cooldown"))
            _dai.record_sync(pdir, provider="gemini", account="acct_new", ok=True, status="synced")
            self.assertEqual(_dai.should_skip_sync(pdir), (True, "cached_ok"))
            self.assertEqual(_dai.should_skip_sync(pdir, force=True), (False, ""))

        # 4. ChannelAccountPool.sync_dsh_instructions_batch syncs & cooldowns restricted accounts without touching live Chrome
        from unittest import mock
        with tempfile.TemporaryDirectory() as td2:
            td2_p = pathlib.Path(td2)
            pool2 = ChannelAccountPool(td2_p)
            import pool_worker as _pw_s
            orig_prov_s = _pw_s.PROVIDER
            orig_bdir_s = _pw_s.BOT_DIR
            _pw_s.PROVIDER = "gemini"
            _pw_s.BOT_DIR = td2_p
            try:
                (td2_p / "profiles" / "a_ok").mkdir(parents=True)
                (td2_p / "profiles" / "a_rest").mkdir(parents=True)
                class _SyncDrvOk:
                    def ensure_dsh_instructions(self, force: bool = False):
                        return {"ok": True, "status": "synced"}
                class _SyncDrvRest:
                    def ensure_dsh_instructions(self, force: bool = False):
                        return {"ok": False, "status": "restricted_or_logged_out", "url": "https://myaccount.google.com/restrictions/280"}
                pool2._mock_drivers = {"a_ok": _SyncDrvOk(), "a_rest": _SyncDrvRest()}
                with mock.patch.object(pool2, "record_cooldown") as m_cd:
                    batch = pool2.sync_dsh_instructions_batch(accounts=["a_ok", "a_rest"], force=True)
                    self.assertTrue(batch["ok"])
                    self.assertEqual(batch["summary"], {"synced": 1, "restricted_or_logged_out": 1})
                    m_cd.assert_called_once()
                    self.assertEqual(m_cd.call_args[0][:2], ("a_rest", "logged_out"))
            finally:
                _pw_s.PROVIDER = orig_prov_s
                _pw_s.BOT_DIR = orig_bdir_s
                pool2.close_all()


    def test_overflow_stall_auto_continuation_and_helpers(self) -> None:
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from unittest import mock
        import threading

        # 1. Stall detector accuracy
        bailout = (
            "已收到第 4 轮 DSH 执行回显。\n"
            "**当前状态：** 已获得部分源码、搜索结果及文件完整性信息，但部分输出仍处于 `.overflow_stage`，不能据此宣称已经完成全部源码审查。\n"
            "请继续给出具体分析或修改目标。"
        )
        self.assertTrue(bridge_logic._looks_like_overflow_stall(bailout))
        long_real = ("已完成全部 `dma-heap.c`、`system_heap.c`、`cma_heap.c`、`carveout_heap.c` 逐行源码审查：\n" + ("具体调用链分析细节。\n" * 120))
        self.assertFalse(bridge_logic._looks_like_overflow_stall(long_real + "\n附注：此前某次搜索曾短暂写入 `.overflow_stage`。"))

        paths = bridge_logic._extract_staged_paths(
            "path=/home/ubuntu/ai-group-chat/bots/chatgpt-web/.overflow_stage/obs_a_1.txt\n"
            "HINT: use READ /home/ubuntu/ai-group-chat/bots/chatgpt-web/.overflow_stage/obs_b_2.txt 1-80",
            limit=4,
        )
        self.assertEqual(paths, [
            "/home/ubuntu/ai-group-chat/bots/chatgpt-web/.overflow_stage/obs_a_1.txt",
            "/home/ubuntu/ai-group-chat/bots/chatgpt-web/.overflow_stage/obs_b_2.txt",
        ])

        # 2. End-to-end auto-continuation when model bails out on .overflow_stage
        huge_src = "\n".join(f"static int heap_fn_{i}(void) {{ return {i}; }}" for i in range(1, 500))
        class _GwOv(BaseHTTPRequestHandler):
            def _reply(self, code, obj):
                data = json.dumps(obj).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            def do_GET(self):
                self._reply(200, {"root": "/"})
            def do_POST(self):
                ln = int(self.headers.get("Content-Length", "0") or 0)
                body = json.loads(self.rfile.read(ln).decode("utf-8") or "{}") if ln else {}
                p_req = str(body.get("path") or "")
                if ".overflow_stage" in p_req:
                    self._reply(200, {"path": p_req, "start": 1, "end": 50, "text": "STAGED_DETAIL_OK: heap_fn_42"})
                else:
                    self._reply(200, {"path": p_req, "start": 1, "end": 500, "text": huge_src})
            def log_message(self, *args):
                pass

        srv = ThreadingHTTPServer(("127.0.0.1", 0), _GwOv)
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        orig_gw = bridge_logic.GATEWAY_URL
        orig_thresh = bridge_logic.BRIDGE_INLINE_THRESHOLD
        bridge_logic.GATEWAY_URL = f"http://127.0.0.1:{srv.server_address[1]}"
        bridge_logic.BRIDGE_INLINE_THRESHOLD = 2000
        try:
            with tempfile.TemporaryDirectory() as td:
                td_path = pathlib.Path(td)
                pool = ChannelAccountPool(td_path)
                router = WebSessionRouter(store_path=td_path / "sessions.json")
                try:
                    a1, _ = TestBridge._pick_two_accounts(pool, "webui-ov-stall")
                    drv = _FakeDriver(a1, [
                        ("ok", "```tool\nREAD /home/ubuntu/dma-heap.c 1-500\n```", "https://chatgpt.com/c/ov1"),
                        ("ok", bailout, "https://chatgpt.com/c/ov1"),
                        ("ok", "```tool\nREAD /home/ubuntu/ai-group-chat/bots/chatgpt-web/.overflow_stage/obs_dummy.txt 1-50\n```", "https://chatgpt.com/c/ov1"),
                        ("ok", "完整 DMA-BUF Heap 审查完成：STAGED_DETAIL_OK: heap_fn_42。", "https://chatgpt.com/c/ov1"),
                    ])
                    import pool_worker as _pw3
                    pool._mock_drivers = {a1: drv}
                    with mock.patch.object(_pw3.gpool, "load_config", return_value={"accounts": [{"name": a1, "enabled": True}]}), \
                         mock.patch.object(_pw3.gpool, "read_status", return_value={"accounts": {a1: {"state": "ok"}}}):
                        res = bridge_logic.ask_turn(
                            channel="webui-ov-stall",
                            pinned_account=a1,
                            failover=False,
                            target_host="leishen",
                            workspace_root="/home/ubuntu/ai-group-chat",
                            auto_loop=True,
                            inject_dsh=True,
                            prompt="读取全部 dma heap 代码",
                            pool=pool,
                            router=router,
                        )
                    self.assertTrue(res["ok"], res)
                    self.assertEqual(res["rounds_executed"], 2)
                    self.assertIn("STAGED_DETAIL_OK", res["response"])
                    self.assertIn("DSH 自动分页续接", drv.calls[2]["prompt"])
                finally:
                    pool.close_all()
        finally:
            bridge_logic.GATEWAY_URL = orig_gw
            bridge_logic.BRIDGE_INLINE_THRESHOLD = orig_thresh
            srv.shutdown()
            srv.server_close()



    def test_chatgpt_corrupted_tool_fence_unglue_and_unparsed_recovery(self) -> None:
        from dsh import chatgpt_web_dsh_adapter as _dsh_adp
        from unittest import mock
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        with tempfile.TemporaryDirectory() as td:
            td_p = pathlib.Path(td)
            ws_kern = td_p / "dma_heap_project" / "kernel" / "drivers" / "dma-buf" / "heaps"
            ws_kern.mkdir(parents=True)
            (ws_kern.parent / "dma-buf.c").write_text("// dma-buf\n", encoding="utf-8")
            (ws_kern.parent / "dma-heap.c").write_text("// dma-heap\n", encoding="utf-8")
            (ws_kern / "system_heap.c").write_text("// system\n", encoding="utf-8")
            (ws_kern / "cma_heap.c").write_text("// cma\n", encoding="utf-8")
            (ws_kern / "carveout_heap.c").write_text("// carveout\n", encoding="utf-8")

            # 1. Exact 17:19:12 demoimport01 reproduction: inline ```tool id="...", __GREP, 5-underscore path, trailing 代码``
            sample_1719 = (
                "第 5 轮确认：检查 `dma_buf_attach` 与 `dma_buf_release` 的配对关系。"
                '```tool id="dsh_dmaheap_a5"\n'
                f'GREP {ws_kern.parent / "dma-buf.c"} "dma_buf_release|dma_buf_attach\\(" '
                f'GREP {ws_kern.parent / "dma-heap.c"} "dma_heap_bufferfd_alloc"\n'
                f'GREP {ws_kern / "system_heap.c"} "static .*\\(|\\.attach"__\n'
                f'__GREP {str(ws_kern / "cma_heap.c").replace("dma_heap_project", "dma_____heap_____project").replace("cma_heap.c", "cma_____heap.c")} "static ._\\(|\\.attach"\n'
                f'GREP {ws_kern / "carveout_heap.c"} "PHYS_ADDR|SUB"\n\n'
                "代码``"
            )
            calls_1719 = _dsh_adp.parse_chatgpt_web_tools(sample_1719, workspace_root=str(td_p))
            self.assertEqual(len(calls_1719), 5, calls_1719)
            self.assertEqual([c.name for c in calls_1719], ["search"] * 5)
            # Repaired path points at real cma_heap.c without _____ mangling
            self.assertTrue(any(str(ws_kern / "cma_heap.c") in (c.arguments.get("glob") or "") for c in calls_1719))

            # 2. Markdown-table-wrapped GREP (16:16 round10 reproduction) + trailing 代码``
            sample_tbl = (
                '现在闭合扩展链路。```tool id="dmaheap_round10"\n'
                f'READ {ws_kern / "cma_heap.c"} 1-40\n\n'
                f'| GREP "dma_buf_subfd_request | SUBFD | PHYS_ADDR" {ws_kern.parent} |\n'
                '| --- | --- | --- |\n\n'
                f'FIND *.c {ws_kern}\n\n'
                "代码``"
            )
            calls_tbl = _dsh_adp.parse_chatgpt_web_tools(sample_tbl, workspace_root=str(td_p))
            self.assertEqual([c.name for c in calls_tbl], ["read_file", "search", "list_files"])
            self.assertEqual(calls_tbl[1].arguments["query"], '"dma_buf_subfd_request|SUBFD|PHYS_ADDR"' if False else "dma_buf_subfd_request|SUBFD|PHYS_ADDR")

            # 3. Single-line glued non-RUN commands split safely while quoted verbs and RUN stay intact
            glued = (
                "```tool\n"
                f'GREP {ws_kern / "cma_heap.c"} "READ|WRITE" READ {ws_kern / "cma_heap.c"} 1-10 RUN echo hi && LIST /tmp\n'
                "```"
            )
            calls_glued = _dsh_adp.parse_chatgpt_web_tools(glued, workspace_root=str(td_p))
            self.assertEqual([c.name for c in calls_glued], ["search", "read_file", "run"])
            self.assertEqual(calls_glued[0].arguments["query"], "READ|WRITE")

            # 4. Inline tool`...` containing internal backticks in RUN + trailing command
            bt_inline = f"请先查：\n\ntool`RUN echo `id`\nREAD {ws_kern / 'cma_heap.c'} 1-5`"
            calls_bt = _dsh_adp.parse_chatgpt_web_tools(bt_inline, workspace_root=str(td_p))
            self.assertEqual([c.name for c in calls_bt], ["run", "read_file"])

        # 5. detect_unparsed_tool_intent ignores inline prose ```tool but catches broken fences/bare commands
        self.assertEqual(
            bridge_logic.detect_unparsed_tool_intent("机制说明：外层会解析你回复中的 ```tool 纯文本代码块，无需手动操作。"),
            "",
        )
        self.assertTrue(
            bridge_logic.detect_unparsed_tool_intent("说明。```tool id=\"x\"\nGREP /home/a foo\n代码``")
        )
        self.assertTrue(
            bridge_logic.detect_unparsed_tool_intent("下一步：\nGREP /home/ubuntu/dma_heap_project/a.c foo")
        )

        # 6. Auto-loop retries broken unparsed ```tool and succeeds on clean retry; fails closed if persistently broken
        class _GwUnp(BaseHTTPRequestHandler):
            def do_GET(self):
                data = b'{"root": "/"}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            def do_POST(self):
                data = json.dumps({"path": "/tmp/a.c", "start": 1, "end": 5, "text": "UNPARSED_RECOVERY_OK"}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            def log_message(self, *args):
                pass

        srv = ThreadingHTTPServer(("127.0.0.1", 0), _GwUnp)
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        orig_gw = bridge_logic.GATEWAY_URL
        bridge_logic.GATEWAY_URL = f"http://127.0.0.1:{srv.server_address[1]}"
        try:
            with tempfile.TemporaryDirectory() as td2:
                td2_p = pathlib.Path(td2)
                pool = ChannelAccountPool(td2_p)
                router = WebSessionRouter(store_path=td2_p / "sessions.json")
                try:
                    a1, _ = TestBridge._pick_two_accounts(pool, "webui-unp-rec")
                    import pool_worker as _pw_u
                    drv_ok = _FakeDriver(a1, [
                        ("ok", '请核查。```tool id="bad"\nREAD\n代码``', "https://chatgpt.com/c/u1"),
                        ("ok", "```tool\nREAD /tmp/a.c 1-5\n```", "https://chatgpt.com/c/u1"),
                        ("ok", "已完成源码核查：UNPARSED_RECOVERY_OK。", "https://chatgpt.com/c/u1"),
                    ])
                    pool._mock_drivers = {a1: drv_ok}
                    with mock.patch.object(_pw_u.gpool, "load_config", return_value={"accounts": [{"name": a1, "enabled": True}]}), \
                         mock.patch.object(_pw_u.gpool, "read_status", return_value={"accounts": {a1: {"state": "ok"}}}):
                        res_ok = bridge_logic.ask_turn(
                            channel="webui-unp-rec",
                            pinned_account=a1,
                            failover=False,
                            target_host="leishen",
                            workspace_root="/home/ubuntu/ai-group-chat",
                            auto_loop=True,
                            inject_dsh=True,
                            prompt="读 /tmp/a.c",
                            pool=pool,
                            router=router,
                        )
                    self.assertTrue(res_ok["ok"], res_ok)
                    self.assertIn("UNPARSED_RECOVERY_OK", res_ok["response"])
                    self.assertIn("DSH 格式自动重试", drv_ok.calls[1]["prompt"])

                    # Persistent unparseable READ with missing path arg must fail closed as tool_parse_error
                    router2 = WebSessionRouter(store_path=td2_p / "sessions2.json")
                    drv_bad = _FakeDriver(a1, [
                        ("ok", "```tool\nREAD\n```", "https://chatgpt.com/c/u2"),
                        ("ok", "```tool\nREAD\n```", "https://chatgpt.com/c/u2"),
                        ("ok", "```tool\nREAD\n```", "https://chatgpt.com/c/u2"),
                    ])
                    pool._mock_drivers = {a1: drv_bad}
                    with mock.patch.object(_pw_u.gpool, "load_config", return_value={"accounts": [{"name": a1, "enabled": True}]}), \
                         mock.patch.object(_pw_u.gpool, "read_status", return_value={"accounts": {a1: {"state": "ok"}}}):
                        res_bad = bridge_logic.ask_turn(
                            channel="webui-unp-bad",
                            pinned_account=a1,
                            failover=False,
                            target_host="leishen",
                            workspace_root="/home/ubuntu/ai-group-chat",
                            auto_loop=True,
                            inject_dsh=True,
                            prompt="读文件",
                            pool=pool,
                            router=router2,
                        )
                    self.assertFalse(res_bad["ok"])
                    self.assertEqual(res_bad["state"], "tool_parse_error")
                finally:
                    pool.close_all()
        finally:
            bridge_logic.GATEWAY_URL = orig_gw
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
