#!/usr/bin/env python3
"""RED_LAW §4: a thread nobody was named in is led by the default captain (Antigravity);
a human designation replaces it at once."""
import importlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

BIN = Path(__file__).resolve().parents[1] / "bin"
sys.path.insert(0, str(BIN))
TS = "1795000000.000100"


class DefaultCaptain(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        (self.home / "state").mkdir()
        (self.home / "team" / "constitution").mkdir(parents=True)
        (self.home / "team" / "constitution" / "DEFAULT_CAPTAIN").write_text("antigravity\n")
        for name in ("antigravity", "cursor", "claude"):
            (self.home / f"{name}.toml").write_text("")
        (self.home / "state" / "bot_ids.json").write_text(json.dumps(
            {"antigravity": "U0EXAMPLE001", "cursor": "U0CURSOR001", "claude": "U0CLAUDE001"}))
        self.old = {k: os.environ.get(k) for k in ("OPENAB_HOME", "OPENAB_BOT", "OPENAB_STATE_FILE")}
        os.environ["OPENAB_HOME"] = str(self.home)
        os.environ.pop("OPENAB_BOT", None)
        os.environ.pop("OPENAB_STATE_FILE", None)
        import captains
        self.c = importlib.reload(captains)

    def tearDown(self):
        for k, v in self.old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def test_unnamed_thread_is_led_by_antigravity(self):
        c = self.c
        self.assertEqual(c.captain(TS).get("name"), "antigravity")
        self.assertEqual(c.captain(TS).get("user_id"), "U0EXAMPLE001")
        self.assertTrue(c.is_me(TS, "antigravity"))
        self.assertTrue(c.is_me(TS, "agy"))
        self.assertFalse(c.is_me(TS, "cursor"))
        self.assertEqual(c.designated(TS), {})
        self.assertIn("默认队长", c.rules_line(TS))
        self.assertNotIn("还没有", c.rules_line(TS))

    def test_flag_follows_the_captain(self):
        c = self.c
        self.assertTrue(c.flag("你好", TS, "antigravity").startswith(c.FLAG))
        self.assertFalse(c.flag("你好", TS, "cursor").startswith(c.FLAG))

    def test_human_designation_replaces_default_at_once(self):
        c = self.c
        self.assertTrue(c.record(TS, "cursor", "auto"))
        self.assertEqual(c.captain(TS).get("name"), "cursor")
        self.assertTrue(c.is_me(TS, "cursor"))
        self.assertFalse(c.is_me(TS, "antigravity"))
        self.assertFalse(c.flag("你好", TS, "antigravity").startswith(c.FLAG))

    def test_ensure_default_writes_record_but_never_overrides_a_human(self):
        c = self.c
        rec = c.ensure_default_captain(TS, "debate-engine")
        self.assertEqual(rec.get("name"), "antigravity")
        self.assertEqual(c.designated(TS).get("name"), "antigravity")
        other = "1795000001.000100"
        c.record(other, "claude", "auto")
        self.assertEqual(c.ensure_default_captain(other, "debate-engine").get("name"), "claude")

    def test_no_text_says_there_is_no_default(self):
        root = BIN.parent
        for rel in ("team/skills/team-debate-collab/SKILL.md", "team/skills/captain-progress/SKILL.md",
                    "team/constitution/BOTS.md", "docs/TARGET_DIR_LAYOUT.md", "bin/captains.py"):
            text = (root / rel).read_text(encoding="utf-8")
            for bad in ("没有默认队长", "不默认任何人", "本串没有点名就没有队长", "任何默认 bot", "是否废除「默认队长名」"):
                self.assertNotIn(bad, text, f"{rel}: {bad}")


if __name__ == "__main__":
    unittest.main()
