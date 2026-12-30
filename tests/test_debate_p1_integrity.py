#!/usr/bin/env python3
"""P1 debate integrity: JSON权威签字、phase 租约、abort、RESET 归档、假 ts。"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))


class DebateP1Integrity(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "workspace").mkdir()
        (self.root / "state" / "debate").mkdir(parents=True)
        (self.root / "rules").mkdir()
        (self.root / "rules" / "CAPTAIN").write_text("claude\n", encoding="utf-8")
        # minimal bots.json so debate imports
        bots = {
            "bots": ["claude", "agy", "chatgpt", "grokbot"],
            "captains": ["claude", "agy", "chatgpt", "grokbot"],
            "display": {"claude": "Claude", "antigravity": "AGY", "chatgpt": "ChatGPT", "grokbot": "Grok"},
        }
        # debate.py loads bots.json with its own shape — mirror production if present
        prod = ROOT / "bots.json"
        if prod.exists():
            (self.root / "bots.json").write_text(prod.read_text(encoding="utf-8"), encoding="utf-8")
        else:
            (self.root / "bots.json").write_text(json.dumps(bots), encoding="utf-8")

        self.env = {
            "OPENAB_HOME": str(self.root),
            "OPENAB_BOT": "claude",
            "OPENAB_SELF": "claude",
        }
        self._patchers = [
            mock.patch.dict(os.environ, self.env, clear=False),
        ]
        for p in self._patchers:
            p.start()

        # re-import debate against temp ROOT
        if "debate" in sys.modules:
            del sys.modules["debate"]
        import debate as d
        # force paths (module already read OPENAB_HOME at import)
        d.ROOT = self.root
        d.WS = self.root / "workspace"
        d.STATE = self.root / "state" / "debate"
        self.d = d
        self.ts = "9999999999.p1test"  # fake ts

    def tearDown(self):
        for p in self._patchers:
            p.stop()
        if "debate" in sys.modules:
            del sys.modules["debate"]
        self.tmp.cleanup()

    def _seed_side(self, **extra):
        side = self.d._default_side(self.ts)
        side["participants"] = ["claude", "antigravity", "chatgpt"]
        side["task"] = "t1"
        side["task_key"] = "t1\x1f"
        side.update(extra)
        self.d.save_side(self.ts, side)
        return side

    def test_handwritten_md_sign_ignored(self):
        """手写 md SIGN 不计入 verified；仅 JSON 权威。"""
        side = self._seed_side()
        # forge markdown SIGN without JSON
        led = self.d.ledger(self.ts)
        led.write_text(
            f"# 组内辩论台账 thread_ts={self.ts}\n\n"
            f"{self.d.SIGN_HEADER}\n"
            f"- SIGN Antigravity ✅ 签字 2026-10-27 12:00:00 UTC+8 sha=aaaaaaaaaaaaaaaa\n",
            encoding="utf-8",
        )
        ok, missing = self.d.verified(self.ts)
        self.assertEqual(ok, [])
        self.assertIn("Antigravity", missing)

    def test_json_sign_counts_without_md(self):
        # current_task/turn come from PROGRESS_*.json (absent → ""); signatures must match that
        side = self._seed_side(signatures={
            "antigravity": {"at": "2026-10-27 12:00:00 UTC+8", "sha": "bbbbbbbbbbbbbbbb",
                    "reply": "✅ 签字", "task": "", "task_turn": ""},
        })
        # no md SIGN lines
        ok, missing = self.d.verified(self.ts)
        self.assertEqual(ok, [("Antigravity", "2026-10-27 12:00:00 UTC+8")])
        self.assertIn("Claude", missing)
        self.assertIn("ChatGPT", missing)

    def test_begin_phase_writes_in_progress(self):
        self._seed_side()
        pid = self.d.begin_phase(self.ts, "review", "claude", ["antigravity", "chatgpt"])
        side = self.d.load_side(self.ts)
        self.assertTrue(side["phase"]["active"])
        self.assertEqual(side["phase"]["id"], pid)
        self.assertEqual(side["review"]["antigravity"], self.d.PHASE_IN_PROGRESS)
        self.assertEqual(side["review"]["chatgpt"], self.d.PHASE_IN_PROGRESS)

    def test_second_phase_refused(self):
        self._seed_side()
        self.d.begin_phase(self.ts, "review", "claude", ["antigravity"])
        with self.assertRaises(SystemExit) as cm:
            self.d.begin_phase(self.ts, "cross", "claude", ["antigravity"])
        self.assertIn("已有进行中的", str(cm.exception))

    def test_captain_change_aborts_old(self):
        self._seed_side()
        # fake a live phase with a dead pid so we don't kill ourselves; use dead pid + active
        # For captain-change path we need live pid — use our own pid but then abort kills US.
        # Instead: plant active phase with dead pid, then begin with new captain should stale-abort
        # first (dead path), not captain-change path. So plant live child process.
        import subprocess
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            side = self.d.load_side(self.ts)
            side["phase"] = {
                "active": True, "id": "oldphase", "pid": child.pid,
                "kind": "review", "captain": "antigravity", "bots": ["chatgpt"],
                "started_at": self.d.now(),
            }
            side["review"] = {"chatgpt": self.d.PHASE_IN_PROGRESS}
            self.d.save_side(self.ts, side)
            new_id = self.d.begin_phase(self.ts, "review", "claude", ["chatgpt"])
            side2 = self.d.load_side(self.ts)
            self.assertEqual(side2["phase"]["id"], new_id)
            self.assertEqual(side2["phase"]["captain"], "claude")
            # old slot was aborted then new 进行中 written
            self.assertEqual(side2["review"]["chatgpt"], self.d.PHASE_IN_PROGRESS)
            # child should have been SIGTERM'd
            time.sleep(0.2)
            self.assertNotEqual(child.poll(), None)
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()

    def test_abort_writes_aborted_not_null(self):
        self._seed_side()
        self.d.begin_phase(self.ts, "cross", "claude", ["antigravity", "chatgpt"])
        rc = self.d.cmd_abort(self.ts, "test abort")
        self.assertEqual(rc, 0)
        side = self.d.load_side(self.ts)
        self.assertFalse(side["phase"].get("active"))
        self.assertEqual(side["cross"]["antigravity"], self.d.PHASE_ABORTED)
        self.assertEqual(side["cross"]["chatgpt"], self.d.PHASE_ABORTED)
        self.assertIsNotNone(side["phase"].get("aborted_at"))
        self.assertNotEqual(side["cross"]["antigravity"], None)

    def test_finish_phase_discard_after_abort(self):
        self._seed_side()
        pid = self.d.begin_phase(self.ts, "review", "claude", ["antigravity"])
        self.d.cmd_abort(self.ts, "discard me")
        snap = self.d.load_side(self.ts)
        snap["review"]["antigravity"] = "ok"
        out = self.d.finish_phase(self.ts, pid, snap)
        self.assertIsNone(out)
        side = self.d.load_side(self.ts)
        self.assertEqual(side["review"]["antigravity"], self.d.PHASE_ABORTED)

    def test_archive_on_focus_reset(self):
        self._seed_side(task="old", task_key="old\x1f")
        led = self.d.ledger(self.ts)
        led.write_text(
            f"# 组内辩论台账 thread_ts={self.ts}\n\n"
            f"### R1 独立盲审\n\nold scary content\n"
            f"{self.d.SIGN_HEADER}\n- SIGN Antigravity ✅ 签字 2026-01-01 00:00:00 UTC+8 sha=cccccccccccccccc\n",
            encoding="utf-8",
        )
        # mock current_task to new task to trigger RESET
        with mock.patch.object(self.d, "current_task", return_value="new-task"), \
             mock.patch.object(self.d, "current_task_turn", return_value=""):
            rc = self.d.cmd_focus(self.ts, "主矛盾X")
        self.assertEqual(rc, 0)
        body = led.read_text(encoding="utf-8")
        self.assertNotIn("old scary content", body)
        self.assertIn("RESET", body)
        arch = self.root / "workspace" / f"DEBATE_{self.ts}_archive.md"
        self.assertTrue(arch.exists())
        self.assertIn("old scary content", arch.read_text(encoding="utf-8"))
        side = self.d.load_side(self.ts)
        self.assertEqual(side.get("signatures"), {})
        self.assertEqual(side.get("review"), {})

    def test_flock_serializes_save(self):
        self._seed_side()
        errors = []

        def worker(n):
            try:
                for i in range(20):
                    with self.d._flock(self.ts):
                        side = self.d._load_side_unlocked(self.ts)
                        side["rounds"] = int(side.get("rounds") or 0) + 1
                        self.d._save_side_unlocked(self.ts, side)
            except Exception as e:
                errors.append(e)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        side = self.d.load_side(self.ts)
        self.assertEqual(side["rounds"], 80)


if __name__ == "__main__":
    unittest.main()
