from __future__ import annotations

import importlib.util
import json
import pathlib
import sys
import tempfile
import time
import unittest

REPO = pathlib.Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("web_pool_health_check", str(REPO / "bin/web_pool_health_check.py"))
assert SPEC and SPEC.loader
wh = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(wh)


class TestWebPoolHealthCheck(unittest.TestCase):
    def test_should_probe_due_respects_skip_ok_and_active_cooldowns(self) -> None:
        now = 1_800_000_000.0
        cfg = {"name": "acct1", "enabled": True}

        # Healthy ok account skipped when skip_ok=True even if last_ok is very old
        due, why = wh._should_probe_due(cfg, {"state": "ok", "last_ok": now - 99999}, now, False, skip_ok=True)
        self.assertEqual((due, why), (False, "skip_ok"))

        # Unexpired cf_wall / logged_out until MUST NOT be bypassed before cooldown expires
        due2, why2 = wh._should_probe_due(
            cfg,
            {"state": "invalid", "detail": "cf_wall", "until": now + 3600, "last_error": now - 4000},
            now,
            False,
        )
        self.assertEqual((due2, why2), (False, "in_cooldown"))

        # Active bridge cooldown also blocks probing even if local accounts-status says ok
        due3, why3 = wh._should_probe_due(
            cfg,
            {"state": "ok", "until": 0, "last_ok": now - 5000},
            now,
            False,
            bridge_cd={"state": "logged_out", "until": now + 1800, "at": now - 100},
        )
        self.assertEqual((due3, why3), (False, "in_cooldown"))

        # Newer local ok supersedes older bridge cooldown
        due4, why4 = wh._should_probe_due(
            cfg,
            {"state": "ok", "until": 0, "last_ok": now - 10},
            now,
            False,
            bridge_cd={"state": "logged_out", "until": now + 1800, "at": now - 100},
        )
        self.assertEqual((due4, why4), (False, "fresh_ok"))

    def test_write_and_clear_bridge_cooldown_sync(self) -> None:
        orig_repo = wh.REPO
        try:
            with tempfile.TemporaryDirectory() as td:
                troot = pathlib.Path(td)
                (troot / "mcp-bridge/state").mkdir(parents=True)
                wh.REPO = troot
                wh._write_bridge_cooldown("chatgpt", "acct99", "cf_wall", "periodic_health_check:cf_wall", mins=360)
                cd_file = troot / "mcp-bridge/state/cooldowns.json"
                self.assertTrue(cd_file.is_file())
                data = json.loads(cd_file.read_text(encoding="utf-8"))
                self.assertEqual(data["acct99"]["state"], "cf_wall")
                self.assertEqual(data["acct99"]["detail"], "periodic_health_check:cf_wall")
                self.assertGreater(data["acct99"]["until"], time.time() + 350 * 60)

                wh._clear_bridge_cooldown("chatgpt", "acct99")
                data2 = json.loads(cd_file.read_text(encoding="utf-8"))
                self.assertNotIn("acct99", data2)
        finally:
            wh.REPO = orig_repo


if __name__ == "__main__":
    unittest.main(verbosity=2)
