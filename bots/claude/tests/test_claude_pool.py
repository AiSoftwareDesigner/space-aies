"""Offline tests for Claude account pool."""
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
import pool as P


class ClaudePoolTest(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.mkdtemp()
        P.CONFIG = os.path.join(self.td, "config.json")
        P.STATUS = os.path.join(self.td, "accounts-status.json")
        self.cfg = {
            "accounts": [
                {"name": "acct1", "user": "User1", "key": "key1", "enabled": True},
                {"name": "acct2", "user": "User2", "key": "key2", "enabled": True},
            ],
            "strategy": "balance",
            "quota_cooldown_min": 10,
            "invalid_cooldown_min": 20
        }
        P.save_config(self.cfg)

    def test_verdict(self):
        self.assertEqual(P.verdict("rate limit exceeded (429)"), "rate")
        self.assertEqual(P.verdict("quota exhausted or insufficient credit"), "quota")
        self.assertEqual(P.verdict("authentication failed 401"), "invalid")
        self.assertEqual(P.verdict("some random error"), "")

    def test_pick_and_balance(self):
        # Initial candidates
        cands = P.candidates(self.cfg)
        self.assertEqual(cands, ["acct1", "acct2"])

        # Pick without thread
        a1 = P.pick("thread1", self.cfg)
        self.assertEqual(a1["name"], "acct1")

        # Record OK on acct1
        P.record_ok("acct1", self.cfg)

        # Thread stickiness: thread1 still gets acct1
        a1_stick = P.pick("thread1", self.cfg)
        self.assertEqual(a1_stick["name"], "acct1")

        # New thread gets acct2 because acct1 has higher recent score
        a2 = P.pick("thread2", self.cfg)
        self.assertEqual(a2["name"], "acct2")

    def test_cooldown_failover(self):
        # Trigger quota cooldown on acct1
        P.record_error("acct1", "insufficient credit", self.cfg)
        st = P.read_status()
        self.assertEqual(st["accounts"]["acct1"]["state"], "quota_cooldown")
        self.assertGreater(st["accounts"]["acct1"]["until"], time.time())

        # Thread1 was assigned to acct1, but acct1 is now in cooldown, should failover to acct2
        a = P.pick("thread1", self.cfg)
        self.assertEqual(a["name"], "acct2")


if __name__ == "__main__":
    unittest.main()
