"""Offline tests for the ChatGPT app account pool (incl. P2 strategy/handoff)."""
import base64
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
import pool as P
import memory as M


def b64(obj) -> str:
    raw = json.dumps(obj, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def write_auth(path, email, plan="free", account_id="acc-1"):
    token = ".".join([
        b64({"alg": "none"}),
        b64({
            "email": email,
            "name": "Tester",
            "https://api.openai.com/auth": {
                "chatgpt_plan_type": plan,
                "chatgpt_account_id": account_id,
            },
        }),
        "sig",
    ])
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"auth_mode": "chatgpt", "tokens": {
            "id_token": token, "access_token": "secret-token", "account_id": account_id,
        }}, f)


class ChatGPTPoolTest(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.mkdtemp()
        P.CONFIG = os.path.join(self.td, "config.json")
        P.STATUS = os.path.join(self.td, "state", "accounts-status.json")
        P.HOMES = os.path.join(self.td, "homes")
        P.LOGIN_AUTH = os.path.join(self.td, "login", "auth.json")
        P._HANDOFF_BLOCK_LOGGED = False
        P.save_config({
            "accounts": [],
            "strategy": "balance",
            "handoff": True,
            "model": "gpt-6-luna",
            "reasoning": "max",
            "quota_cooldown_min": 10,
            "invalid_cooldown_min": 20,
        })

    def tearDown(self):
        shutil.rmtree(self.td, ignore_errors=True)

    def _two_accts(self):
        write_auth(P.LOGIN_AUTH, "a@example.com")
        P.adopt_current_login()
        write_auth(P.LOGIN_AUTH, "b@example.com", account_id="acc-b")
        P.adopt_current_login()

    def test_adopt_adds_then_refreshes_then_second_account(self):
        write_auth(P.LOGIN_AUTH, "a@example.com", account_id="acc-a")
        self.assertEqual(P.adopt_current_login(), "added acct1")
        cfg = P.load_config()
        self.assertEqual(cfg["accounts"][0]["email"], "a@example.com")
        self.assertEqual(cfg["accounts"][0]["plan"], "free")
        auth = json.load(open(os.path.join(P.home("acct1"), "auth.json"), encoding="utf-8"))
        self.assertEqual(auth["tokens"]["access_token"], "secret-token")
        self.assertNotIn("secret-token", json.dumps(cfg))
        self.assertIn('model = "gpt-6-luna"', open(os.path.join(P.home("acct1"), "config.toml"), encoding="utf-8").read())
        self.assertNotIn("apikey.fan", open(os.path.join(P.home("acct1"), "config.toml"), encoding="utf-8").read())

        os.remove(os.path.join(P.home("acct1"), "auth.json"))
        self.assertEqual(P.adopt_current_login(), "refreshed acct1")
        self.assertEqual(len(P.load_config()["accounts"]), 1)

        write_auth(P.LOGIN_AUTH, "b@example.com", plan="plus", account_id="acc-b")
        self.assertEqual(P.adopt_current_login(), "added acct2")
        self.assertEqual([a["email"] for a in P.load_config()["accounts"]], ["a@example.com", "b@example.com"])

    def test_pick_skips_quota(self):
        self._two_accts()
        names = P.pick("thread-1")
        self.assertEqual(set(names), {"acct1", "acct2"})
        self.assertEqual(P.record_error("acct1", "usage limit reached"), "quota")
        self.assertEqual(P.pick("thread-1"), ["acct2"])
        self.assertGreater(P.read_status()["accounts"]["acct1"]["until"], time.time())

    def test_sticky_pins_on_record_ok(self):
        self._two_accts()
        cfg = P.load_config()
        cfg["strategy"] = "sticky"
        P.save_config(cfg)
        P.record_ok("acct1", "thread-1")
        self.assertEqual(P.read_status()["threads"]["thread-1"], "acct1")
        self.assertEqual(P.pick("thread-1")[0], "acct1")

    def test_balance_with_handoff_does_not_pin(self):
        """P2: strategy=balance + handoff ready → record_ok must NOT write threads pin."""
        self._two_accts()
        self.assertTrue(P.handoff_ready())
        self.assertEqual(P.strategy_of(), "balance")
        P.record_ok("acct1", "thread-new")
        self.assertNotIn("thread-new", P.read_status().get("threads") or {})
        # Without pin, LRU prefers the less-used account next
        names = P.pick("thread-new")
        self.assertEqual(names[0], "acct2")  # acct1 just got a turn

    def test_balance_soft_prefers_legacy_pin(self):
        """Existing st.threads pin is soft preference under balance (migration)."""
        self._two_accts()
        # Simulate pre-P2 hard pin still in status
        with P._locked_status() as st:
            st.setdefault("threads", {})["legacy-t"] = "acct1"
        self.assertEqual(P.pick("legacy-t")[0], "acct1")
        # Soft: pin not required — if acct1 cools, fall through
        self.assertEqual(P.record_error("acct1", "usage limit reached"), "quota")
        self.assertEqual(P.pick("legacy-t"), ["acct2"])
        self.assertNotIn("legacy-t", P.read_status().get("threads") or {})

    def test_balance_blocked_keeps_hard_sticky(self):
        """Without handoff, balance must keep hard sticky + pin on record_ok."""
        self._two_accts()
        cfg = P.load_config()
        cfg["handoff"] = False
        P.save_config(cfg)
        self.assertFalse(P.handoff_ready())
        P.record_ok("acct1", "thread-1")
        self.assertEqual(P.read_status()["threads"]["thread-1"], "acct1")
        self.assertEqual(P.pick("thread-1")[0], "acct1")

    def test_exclude_homes_orders_free_first(self):
        self._two_accts()
        busy = [P.home("acct1")]
        names = P.pick("side", exclude_homes=busy)
        self.assertEqual(names[0], "acct2")
        self.assertIn("acct1", names)

    def test_official_retry_drops_the_thread_pin(self):
        self._two_accts()
        cfg = P.load_config()
        cfg["strategy"] = "sticky"
        P.save_config(cfg)
        P.record_ok("acct1", "thread-1")
        msg = "You've hit your usage limit. try again at Nov 20th, 2026 11:27 AM."
        self.assertEqual(P.record_error("acct1", msg), "quota")
        until = P.read_status()["accounts"]["acct1"]["until"]
        self.assertGreater(until, time.time() + 20 * 86400)
        self.assertEqual(P.pick("thread-1"), ["acct2"])
        self.assertNotIn("thread-1", P.read_status().get("threads") or {})

    def test_verdict(self):
        self.assertEqual(P.verdict("401 Invalid API key"), "invalid")
        self.assertEqual(P.verdict("usage limit reached"), "quota")
        self.assertEqual(P.verdict("429 too many requests"), "rate")

    def test_memory_seed_and_add(self):
        mem = M.path("chatgpt", "C1", "111.1", base=os.path.join(self.td, "mem"))
        M.add(mem, "user", "remember 42", acct="acct1")
        M.add(mem, "chatgpt", "ok 42", acct="acct1")
        seed = M.seed(mem)
        self.assertIn("remember 42", seed)
        self.assertIn("ok 42", seed)
        self.assertIn("[本地记忆]", seed)
        self.assertEqual(M.load(mem)[0]["role"], "user")


    def test_token_revoked_verdict_and_detail_signal(self):
        """token_revoked (underscore) must mark invalid; detail keeps signal first."""
        self.assertEqual(P.verdict("token_revoked"), "invalid")
        self.assertEqual(P.verdict('{"error":{"code":"token_revoked"}}'), "invalid")
        self.assertTrue(P.confirmed_auth_invalid("refresh_token_invalidated boom"))
        self.assertFalse(P.confirmed_auth_invalid("codex 没有文字回复 Reconnecting... 2/5"))
        # Simulate buried revoke behind reconnecting noise
        buried = (
            'codex 没有文字回复 {"type":"error","message":"Reconnecting... 2/5"}'
            + ("x" * 120)
            + " token_revoked unauthorized"
        )
        self.assertEqual(P.verdict(buried), "invalid")
        self.assertIn("token_revoked", P.auth_signal(buried).lower())
        st = {"accounts": {"dead": {"state": "invalid", "until": 0, "detail": "token_revoked"}}}
        self.assertFalse(P.is_available("dead", st, 0))
        st["accounts"]["soft"] = {"state": "invalid", "until": 0, "detail": "Reconnecting... 2/5"}
        self.assertTrue(P.is_available("soft", st, 0))

    def test_reconcile_soft_false_invalid_cleared(self):
        """local invalid soft (Reconnecting) + ECS healthy → cleared + audit."""
        self._two_accts()
        P.MISREPORT_AUDIT = os.path.join(self.td, "state", "keepalive", "status_misreport_audit.log")
        P.STATUS_ECS = os.path.join(self.td, "state", "ecs-status.json")
        os.makedirs(os.path.dirname(P.MISREPORT_AUDIT), exist_ok=True)
        # Pretend we are not on ECS
        self.assertFalse(P._on_ecs_authority())
        now = time.time()
        # Local soft false invalid
        with P._locked_status() as st:
            st["accounts"]["acct1"] = {
                "state": "invalid",
                "until": now + 3600,
                "detail": "codex 没有文字回复 Reconnecting... 2/5",
                "last_error": now - 10,
            }
        # ECS healthy snapshot (explicit ok + fresh last_ok)
        ecs = {
            "accounts": {
                "acct1": {"state": "ok", "until": 0, "detail": "", "last_ok": now},
                "acct2": {"state": "ok", "until": 0, "detail": "", "last_ok": now},
            }
        }
        with open(P.STATUS_ECS, "w", encoding="utf-8") as f:
            json.dump(ecs, f)
        P._ECS_STATUS_CACHE = {"ts": time.time(), "data": ecs, "err": ""}
        got = P.reconcile_status_with_ecs("acct1", caller="test.soft", force=True)
        self.assertEqual(got.get("acct1"), "cleared_local")
        info = P.read_status()["accounts"]["acct1"]
        self.assertEqual(info.get("state"), "ok")
        self.assertEqual(float(info.get("until") or 0), 0)
        audit = open(P.MISREPORT_AUDIT, encoding="utf-8").read()
        self.assertIn("cleared_local", audit)
        self.assertIn("acct1", audit)

    def test_reconcile_keeps_confirmed_rt_invalidate_on_stale_ecs(self):
        """Fresh local refresh_token_invalidated must NOT clear just because ECS looks empty-healthy."""
        self._two_accts()
        P.MISREPORT_AUDIT = os.path.join(self.td, "state", "keepalive", "status_misreport_audit.log")
        P.STATUS_ECS = os.path.join(self.td, "state", "ecs-status.json")
        os.makedirs(os.path.dirname(P.MISREPORT_AUDIT), exist_ok=True)
        now = time.time()
        with P._locked_status() as st:
            st["accounts"]["acct1"] = {
                "state": "invalid",
                "until": now + 3600,
                "detail": "refresh_token_invalidated: session has ended",
                "last_error": now,  # fresh
            }
        # ECS "healthy" but last_ok is OLD (stale vs local error)
        ecs = {
            "accounts": {
                "acct1": {"state": None, "until": None, "detail": None, "last_ok": now - 86400},
            }
        }
        with open(P.STATUS_ECS, "w", encoding="utf-8") as f:
            json.dump(ecs, f)
        P._ECS_STATUS_CACHE = {"ts": time.time(), "data": ecs, "err": ""}
        got = P.reconcile_status_with_ecs("acct1", caller="test.keep", force=True)
        self.assertEqual(got.get("acct1"), "kept_invalid")
        info = P.read_status()["accounts"]["acct1"]
        self.assertEqual(info.get("state"), "invalid")
        audit = open(P.MISREPORT_AUDIT, encoding="utf-8").read()
        self.assertIn("kept_invalid", audit)

    def test_record_error_writes_token_revoked_and_reconciles_soft(self):
        """record_error on soft false invalid auto-reconciles when ECS healthy."""
        self._two_accts()
        P.MISREPORT_AUDIT = os.path.join(self.td, "state", "keepalive", "status_misreport_audit.log")
        P.STATUS_ECS = os.path.join(self.td, "state", "ecs-status.json")
        os.makedirs(os.path.dirname(P.MISREPORT_AUDIT), exist_ok=True)
        now = time.time()
        ecs = {"accounts": {"acct1": {"state": "ok", "until": 0, "last_ok": now}}}
        with open(P.STATUS_ECS, "w", encoding="utf-8") as f:
            json.dump(ecs, f)
        P._ECS_STATUS_CACHE = {"ts": 0.0, "data": None, "err": ""}
        # Soft-looking message that still matches AUTH via buried 401 — signal first
        msg = "codex 没有文字回复 Reconnecting... 2/5 " + ("y" * 80) + " 401 unauthorized"
        # Monkey: force fetch to use file cache by setting cache after first write
        P._ECS_STATUS_CACHE = {"ts": time.time(), "data": ecs, "err": ""}
        kind = P.record_error("acct1", msg)
        self.assertEqual(kind, "invalid")
        info = P.read_status()["accounts"]["acct1"]
        # Soft (401 is AUTH but not CONFIRMED_AUTH_RE) + ECS healthy → should clear
        self.assertEqual(info.get("state"), "ok", info)
        self.assertIn("cleared_local", open(P.MISREPORT_AUDIT, encoding="utf-8").read())

    def test_record_error_keeps_confirmed_rt_without_fresh_ecs(self):
        self._two_accts()
        P.MISREPORT_AUDIT = os.path.join(self.td, "state", "keepalive", "status_misreport_audit.log")
        P.STATUS_ECS = os.path.join(self.td, "state", "ecs-status.json")
        os.makedirs(os.path.dirname(P.MISREPORT_AUDIT), exist_ok=True)
        now = time.time()
        ecs = {"accounts": {"acct1": {"state": "ok", "until": 0, "last_ok": now - 99999}}}
        with open(P.STATUS_ECS, "w", encoding="utf-8") as f:
            json.dump(ecs, f)
        P._ECS_STATUS_CACHE = {"ts": time.time(), "data": ecs, "err": ""}
        kind = P.record_error("acct1", "refresh_token_invalidated session has ended")
        self.assertEqual(kind, "invalid")
        info = P.read_status()["accounts"]["acct1"]
        self.assertEqual(info.get("state"), "invalid")
        self.assertIn("refresh_token_invalidated", info.get("detail") or "")



if __name__ == "__main__":
    unittest.main()
