"""Account-pool verdict / soft-auth tests for bots/chatgpt and bots/chatgpt-codex.

Run:  cd /tmp/agc-snapshot && python3 -m unittest tests.test_pool_verdict -v

Each pool.py is loaded by path under a temp HOME / OPENAB_HOME. The pool derives every
path from its own directory (not from env), so DIR / CONFIG / STATUS / STATUS_ECS /
MISREPORT_AUDIT / HOMES / LOGIN_AUTH are redirected into a temp dir per test, the ECS
fetch is replaced by a fake, and any subprocess call fails the test. No real state and
no network are touched.
"""
from __future__ import annotations

import importlib.util
import os
import shutil
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
POOL_FILES = {
    "chatgpt": ROOT / "bots" / "chatgpt" / "pool.py",
    "chatgpt-codex": ROOT / "bots" / "chatgpt-codex" / "pool.py",
}
SIDE_LANE = ROOT / "bots" / "chatgpt-codex" / "side_lane.py"
POOLS: dict = {}
_ENV = None
_TMP_HOME = ""


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    keep = sys.dont_write_bytecode
    sys.dont_write_bytecode = True  # no __pycache__ next to the production files
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.dont_write_bytecode = keep
    return mod


def setUpModule():
    global _ENV, _TMP_HOME
    _TMP_HOME = tempfile.mkdtemp(prefix="pool-verdict-home-")
    _ENV = mock.patch.dict(os.environ, {
        "HOME": _TMP_HOME,
        "OPENAB_HOME": _TMP_HOME,
        "BOTS_REAL_HOME": _TMP_HOME,
        "CHATGPT_POOL_HOST": "ecs.invalid",
    })
    _ENV.start()
    os.environ.pop("CHATGPT_POOL_PROXY", None)  # "direct" would mean "we are the ECS"
    for key, path in POOL_FILES.items():
        POOLS[key] = _load("pool_verdict_" + key.replace("-", "_"), path)


def tearDownModule():
    POOLS.clear()
    _ENV.stop()
    shutil.rmtree(_TMP_HOME, ignore_errors=True)


HEALTHY = {"state": "ok", "until": 0, "detail": ""}  # last_ok is filled in per test
DEAD = {"state": "invalid", "until": 4102444800, "detail": "refresh_token_invalidated"}

# Definitive credential death: must be 'invalid' before and after the change.
DEFINITIVE = [
    "invalid_grant",
    '{"error":{"code":"token_revoked"}}',
    "Your refresh token has been revoked",
    "token expired",
    "refresh_token_invalidated: session has ended",
    "refresh_token_reused",
    "account_deactivated",
    "Not logged in. Run codex login",
    "401 Invalid API key",
    "Your session has ended",
    "401 Unauthorized: refresh_token_invalidated",
]
# Bare 401 / unauthorized with no definitive marker: soft (verdict 'rate').
SOFT = [
    "401 Unauthorized",
    "HTTP Error 401: Unauthorized",
    "unexpected status 401 Unauthorized: ",
    '{"error":{"message":"Unauthorized"}}',
    "UNAUTHENTICATED",
    "authentication failed",
    "codex 没有文字回复 Reconnecting... 2/5 401 unauthorized",
]
ROUTING_401 = "workspace routing discovery unauthorized (401)"
# Captured from the unmodified code; must not change.
UNCHANGED = [
    ("You've hit your usage limit. try again at Nov 20th, 2026 11:27 AM.", "quota"),
    ("usage limit reached", "quota"),
    ("quota limit reached", "quota"),
    ("rate_limit_reached", "quota"),
    ("insufficient_quota", "quota"),
    ("You are out of credits", "quota"),
    ("429 Too Many Requests", "rate"),
    ("rate limit exceeded", "rate"),
    ("too many requests, slow down", "rate"),
    ("Selected model is at capacity. Please try a different model.", "capacity"),
    ("model_not_found", "capacity"),
    ("error running remote compact task", "capacity"),
    ("at capacity, usage limit reached", "capacity"),
    (ROUTING_401, "rate"),
    ("workspace routing discovery failed", ""),
    ("workspace routing discovery timed out", ""),
    ("ECONNRESET", ""),
    ("codex 没有文字回复 Reconnecting... 2/5", ""),
    ("timeout", ""),
    ("", ""),
]


class PoolCase(unittest.TestCase):
    """Both pools, each redirected into its own temp dir, with a fake ECS."""

    def setUp(self):
        self.td = tempfile.mkdtemp(prefix="pool-verdict-")
        self.addCleanup(shutil.rmtree, self.td, True)
        self.spawned = []
        guard = mock.patch("subprocess.run", side_effect=self._spawn)
        guard.start()
        self.addCleanup(guard.stop)
        self.fetches = {}
        for key, P in POOLS.items():
            root = os.path.join(self.td, key)
            P.DIR = root
            P.CONFIG = os.path.join(root, "config.json")
            P.STATUS = os.path.join(root, "state", "accounts-status.json")
            P.STATUS_ECS = os.path.join(root, "state", "ecs-status.json")
            P.MISREPORT_AUDIT = os.path.join(root, "state", "keepalive", "status_misreport_audit.log")
            P.HOMES = os.path.join(root, "homes")
            P.LOGIN_AUTH = os.path.join(root, "login", "auth.json")
            P._HANDOFF_BLOCK_LOGGED = False
            P.save_config({
                "accounts": [{"name": "acct1", "enabled": True}, {"name": "acct2", "enabled": True}],
                "strategy": "sticky",
                "handoff": False,
                "quota_cooldown_min": 180,
                "invalid_cooldown_min": 360,
            })
            for name in ("acct1", "acct2"):
                os.makedirs(P.home(name), exist_ok=True)
                with open(os.path.join(P.home(name), "auth.json"), "w", encoding="utf-8") as f:
                    f.write("{}")
            self.fetches[key] = []
            self.set_ecs(P, key, None)

    def _spawn(self, *args, **kwargs):
        self.spawned.append(args)
        raise AssertionError(f"pool test must not spawn a process: {args!r}")

    def tearDown(self):
        self.assertEqual(self.spawned, [], "a pool code path tried to run ssh/scp")

    def set_ecs(self, P, key, row, fail=False):
        """Fake ECS: row=None → ECS has no entry for acct1; fail=True → fetch fails."""
        log = self.fetches[key]

        def fetch(force=False):
            # What the local row looked like when ECS was asked (order check).
            log.append(((P.read_status().get("accounts") or {}).get("acct1") or {}).get("state"))
            if fail:
                P._ECS_STATUS_CACHE = {"ts": time.time(), "data": None, "err": "scp failed (fake)"}
                return {}
            data = {"accounts": {"acct1": dict(row)} if row else {}}
            P._ECS_STATUS_CACHE = {"ts": time.time(), "data": data, "err": ""}
            return data

        P._ECS_STATUS_CACHE = {"ts": 0.0, "data": None, "err": ""}
        P.fetch_ecs_accounts_status = fetch

    def row(self, P, name="acct1"):
        return (P.read_status().get("accounts") or {}).get(name) or {}

    def each(self):
        for key, P in POOLS.items():
            with self.subTest(pool=key):
                yield key, P


class UnchangedBehaviourTest(PoolCase):
    """Written first, against the unmodified code. Must stay green."""

    def test_quota_rate_capacity_verdicts(self):
        for _, P in self.each():
            for text, want in UNCHANGED:
                self.assertEqual(P.verdict(text), want, text)

    def test_definitive_markers_are_invalid(self):
        for _, P in self.each():
            for text in DEFINITIVE:
                self.assertEqual(P.verdict(text), "invalid", text)

    def test_record_error_cooldowns(self):
        for key, P in self.each():
            now = time.time()
            self.assertEqual(P.record_error("acct1", "usage limit reached"), "quota")
            info = self.row(P)
            self.assertEqual(info["state"], "quota")
            self.assertAlmostEqual(info["until"] - now, 180 * 60, delta=5)
            self.assertEqual(P.pick("t"), ["acct2"])

            self.assertEqual(P.record_error("acct2", "429 Too Many Requests"), "rate")
            info = self.row(P, "acct2")
            self.assertEqual(info["state"], "rate")
            self.assertAlmostEqual(info["until"] - now, 60, delta=5)

            self.assertEqual(P.record_error("acct2", "Selected model is at capacity."), "capacity")
            info = self.row(P, "acct2")
            self.assertEqual((info["state"], info["until"]), ("ok", 0))

            self.assertEqual(P.record_error("acct2", "ECONNRESET"), "transient")
            info = self.row(P, "acct2")
            self.assertEqual(info["state"], "transient")
            self.assertAlmostEqual(info["until"] - now, 30, delta=5)

            # Routing-discovery 401 with the caller's own cooldown: a short pause, not invalid.
            self.assertEqual(P.record_error("acct2", ROUTING_401, cooldown_min=2), "rate")
            info = self.row(P, "acct2")
            self.assertEqual(info["state"], "rate")
            self.assertAlmostEqual(info["until"] - now, 120, delta=5)
            self.assertEqual(self.fetches[key], [], "none of these may ask ECS")

    def test_confirmed_rt_death_stays_invalid_when_ecs_is_only_stale_healthy(self):
        for key, P in self.each():
            self.set_ecs(P, key, dict(HEALTHY, last_ok=time.time() - 99999))
            now = time.time()
            self.assertEqual(P.record_error("acct1", "refresh_token_invalidated session has ended"), "invalid")
            info = self.row(P)
            self.assertEqual(info["state"], "invalid")
            self.assertAlmostEqual(info["until"] - now, 360 * 60, delta=5)
            self.assertFalse(P.is_available("acct1", P.read_status(), now + 400 * 60))

    def test_auth_json_check_differs_between_the_pools(self):
        """chatgpt pulls a missing auth.json after pick(); codex-new cannot (no pull on use)."""
        for P in POOLS.values():
            os.remove(os.path.join(P.home("acct1"), "auth.json"))
        st = {"accounts": {}}
        self.assertTrue(POOLS["chatgpt"].is_available("acct1", st, time.time()))
        self.assertFalse(POOLS["chatgpt-codex"].is_available("acct1", st, time.time()))


class SoftAuthVerdictTest(PoolCase):
    def test_bare_401_is_soft_not_invalid(self):
        for _, P in self.each():
            for text in SOFT:
                self.assertEqual(P.verdict(text), "rate", text)
                self.assertTrue(P.soft_auth(text), text)

    def test_soft_auth_flag_is_only_for_bare_auth_errors(self):
        for _, P in self.each():
            for text in DEFINITIVE + [ROUTING_401] + [t for t, _ in UNCHANGED]:
                self.assertFalse(P.soft_auth(text), text)

    def test_both_pools_agree_on_20_samples(self):
        table = [(t, "invalid") for t in DEFINITIVE[:7]] + [(t, "rate") for t in SOFT[:5]] + [
            (ROUTING_401, "rate"),
            ("usage limit reached", "quota"),
            ("insufficient_quota", "quota"),
            ("429 Too Many Requests", "rate"),
            ("Selected model is at capacity.", "capacity"),
            ("model_not_found", "capacity"),
            ("workspace routing discovery failed", ""),
            ("ECONNRESET", ""),
        ]
        self.assertEqual(len(table), 20)
        a, b = POOLS["chatgpt"], POOLS["chatgpt-codex"]
        for text, want in table:
            self.assertEqual(a.verdict(text), b.verdict(text), text)
            self.assertEqual(a.verdict(text), want, text)


class SoftAuthRecordErrorTest(PoolCase):
    def soft_pause(self, P):
        return P.SOFT_AUTH_COOLDOWN_MIN * 60

    def assert_short(self, P, since):
        info = self.row(P)
        self.assertEqual(info["state"], "rate")
        self.assertAlmostEqual(info["until"] - since, self.soft_pause(P), delta=5)
        self.assertLessEqual(self.soft_pause(P), 10 * 60)

    def assert_locked(self, P, since):
        info = self.row(P)
        self.assertEqual(info["state"], "invalid")
        self.assertAlmostEqual(info["until"] - since, 360 * 60, delta=5)

    def test_soft_failure_switches_now_and_comes_back_after_short_cooldown(self):
        for key, P in self.each():
            now = time.time()
            self.assertEqual(P.record_error("acct1", "401 Unauthorized"), "rate")
            self.assert_short(P, now)
            st = P.read_status()
            self.assertFalse(P.is_available("acct1", st, now))
            self.assertEqual(P.pick("t", now=now), ["acct2"])
            later = now + self.soft_pause(P) + 1
            self.assertTrue(P.is_available("acct1", st, later))
            self.assertIn("acct1", P.pick("t", now=later))
            self.assertEqual(self.fetches[key], [], "one soft failure must not ask ECS")

    def test_three_in_a_row_escalate_when_ecs_says_unhealthy(self):
        for key, P in self.each():
            self.set_ecs(P, key, DEAD)
            self.assertEqual(P.record_error("acct1", "401 Unauthorized"), "rate")
            self.assertEqual(P.record_error("acct1", "401 Unauthorized"), "rate")
            self.assertEqual(self.fetches[key], [])
            now = time.time()
            self.assertEqual(P.record_error("acct1", "401 Unauthorized"), "invalid")
            self.assert_locked(P, now)
            # ECS was asked while the local row was still the short pause, i.e. before the lock.
            self.assertEqual(self.fetches[key][0], "rate")

    def test_three_in_a_row_escalate_when_ecs_does_not_know_the_account(self):
        for key, P in self.each():
            self.set_ecs(P, key, None)
            for _ in range(2):
                P.record_error("acct1", "401 Unauthorized")
            now = time.time()
            self.assertEqual(P.record_error("acct1", "401 Unauthorized"), "invalid")
            self.assert_locked(P, now)

    def test_three_in_a_row_do_not_escalate_when_ecs_says_healthy(self):
        for key, P in self.each():
            self.set_ecs(P, key, dict(HEALTHY, last_ok=time.time()))
            for _ in range(4):
                now = time.time()
                self.assertEqual(P.record_error("acct1", "401 Unauthorized"), "rate")
                self.assert_short(P, now)
            self.assertTrue(self.fetches[key], "the 3rd failure must ask ECS")
            self.assertTrue(P.is_available("acct1", P.read_status(), now + self.soft_pause(P) + 1))

    def test_three_in_a_row_do_not_escalate_when_ecs_fetch_fails(self):
        for key, P in self.each():
            self.set_ecs(P, key, None, fail=True)
            for _ in range(3):
                now = time.time()
                self.assertEqual(P.record_error("acct1", "401 Unauthorized"), "rate")
            self.assert_short(P, now)
            self.assertTrue(self.fetches[key])

    def test_success_in_between_resets_the_streak(self):
        for key, P in self.each():
            self.set_ecs(P, key, DEAD)
            P.record_error("acct1", "401 Unauthorized")
            P.record_error("acct1", "401 Unauthorized")
            P.record_ok("acct1")
            self.assertEqual(P.record_error("acct1", "401 Unauthorized"), "rate")
            self.assertEqual(self.fetches[key], [])

    def test_failures_older_than_the_window_do_not_count(self):
        for key, P in self.each():
            self.set_ecs(P, key, DEAD)
            P.record_error("acct1", "401 Unauthorized")
            P.record_error("acct1", "401 Unauthorized")
            with P._locked_status() as st:
                info = st["accounts"]["acct1"]
                fails = [k for k, v in info.items() if isinstance(v, list) and k != "turns"]
                self.assertEqual(len(fails), 1, info)
                info[fails[0]] = [t - P.SOFT_AUTH_WINDOW_SEC - 60 for t in info[fails[0]]]
            self.assertEqual(P.record_error("acct1", "401 Unauthorized"), "rate")
            self.assertEqual(self.fetches[key], [])

    def test_definitive_marker_is_not_locked_for_hours_when_ecs_says_healthy(self):
        for key, P in self.each():
            self.set_ecs(P, key, dict(HEALTHY, last_ok=time.time()))
            now = time.time()
            self.assertEqual(P.record_error("acct1", "Not logged in. Run codex login"), "rate")
            self.assert_short(P, now)
            self.assertEqual(self.fetches[key], [None], "ECS is asked before anything is written")

    def test_definitive_marker_gets_short_cooldown_when_ecs_fetch_fails(self):
        for key, P in self.each():
            self.set_ecs(P, key, None, fail=True)
            now = time.time()
            self.assertEqual(P.record_error("acct1", "401 Invalid API key"), "invalid")
            info = self.row(P)
            self.assertEqual(info["state"], "invalid")
            self.assertAlmostEqual(info["until"] - now, self.soft_pause(P), delta=5)
            self.assertTrue(P.is_available("acct1", P.read_status(), now + self.soft_pause(P) + 1))

    def test_definitive_marker_is_locked_when_ecs_agrees(self):
        for key, P in self.each():
            self.set_ecs(P, key, DEAD)
            now = time.time()
            self.assertEqual(P.record_error("acct1", "Not logged in. Run codex login"), "invalid")
            self.assert_locked(P, now)
            self.assertEqual(self.fetches[key][0], None, "ECS is asked before invalid is written")


class SideLaneRoutingTest(PoolCase):
    """Side lane pauses a routing-discovery failure exactly like the main path."""

    def test_routing_unauthorized_uses_pool_cooldown(self):
        P = POOLS["chatgpt-codex"]
        runtime = types.ModuleType("app_runtime")
        runtime.allocate_session = lambda thread, lane="": {"session_key": "s", "conversation_id": "", "reused": False}
        runtime.ensure_thread_project = lambda thread, slot: {
            "created": False, "legacy_session_dropped": "", "root": self.td}
        runtime.with_reuse_prefix = lambda body, reused: body
        runtime.usable_accounts = lambda names: names
        runtime.run_slot = lambda timeout=0: mock.MagicMock()
        runtime.env_for_account = lambda env, name: (env, "")
        rejected = []
        runtime.mark_rejected = lambda name, why="": rejected.append(name)
        with mock.patch.dict(sys.modules, {"app_runtime": runtime, "pool": P}):
            lane = _load("pool_verdict_side_lane", SIDE_LANE)
        sys.path.remove(str(SIDE_LANE.parent))  # side_lane.py inserts its own dir
        errors = iter([
            '{"type":"turn.failed","error":{"message":"workspace routing discovery unauthorized"}}',
            '{"type":"turn.failed","error":{"message":"workspace routing discovery timed out"}}',
        ])
        logs = []

        def fake_run(cmd, **kw):
            return types.SimpleNamespace(stdout=next(errors), stderr="", returncode=1)

        now = time.time()
        with mock.patch.object(lane.subprocess, "run", fake_run), mock.patch.dict(os.environ):
            with self.assertRaises(RuntimeError):
                lane.run({"thread": "t1", "msg": "m1"}, "hi", {}, log=logs.append,
                         extract=lambda raw: "", side_wait=30)
        self.assertEqual(lane.ROUTING_RE.pattern.count("unauthorized"), 1)
        for name in ("acct1", "acct2"):
            info = self.row(P, name)
            self.assertNotEqual(info["state"], "invalid")
            self.assertAlmostEqual(info["until"] - now, P.ROUTING_COOLDOWN_MIN * 60, delta=5)
        self.assertEqual(rejected, [])
        paused = [line for line in logs if "paused" in line]
        self.assertEqual(len(paused), 2, logs)
        for line in paused:
            self.assertIn(f"paused {P.ROUTING_COOLDOWN_MIN} min", line)


if __name__ == "__main__":
    unittest.main(verbosity=2)
