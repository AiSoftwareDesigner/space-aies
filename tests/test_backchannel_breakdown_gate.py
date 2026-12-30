#!/usr/bin/env python3
"""Hard gate: captain must split >=2 topics/tasks before solicit/finalize."""
import importlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))


class BreakdownGateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "state").mkdir()
        (self.root / "workspace").mkdir()
        (self.root / "bin").mkdir()
        (self.root / "rules").mkdir()
        (self.root / "rules" / "groups.json").write_text(
            json.dumps({"groups": {"leishen": {"members": ["U1", "U2", "U3"]}}}),
            encoding="utf-8",
        )
        os.environ["OPENAB_HOME"] = str(self.root)
        # fresh import
        for mod in ("backchannel", "acp_common", "captains"):
            sys.modules.pop(mod, None)
        # minimal stubs if captains/acp pull heavy — import backchannel after stubbing
        self.acp = mock.MagicMock()
        self.acp.slack_api.return_value = {"ok": True, "user_id": "U1", "ts": "111.1", "channel": "CBC"}
        sys.modules["acp_common"] = self.acp
        cap = mock.MagicMock()
        cap.my_name.return_value = "antigravity"
        cap.bot_ids.return_value = {"antigravity": "U1", "cursor": "U2", "claude": "U3"}
        cap.is_me.return_value = True
        sys.modules["captains"] = cap
        # load source file directly
        import importlib.util
        path = ROOT / "bin" / "backchannel.py"
        spec = importlib.util.spec_from_file_location("backchannel", path)
        self.bc = importlib.util.module_from_spec(spec)
        # Point ROOT inside module after load by patching
        spec.loader.exec_module(self.bc)
        self.bc.ROOT = self.root
        self.bc.STATE = self.root / "state" / "backchannel.json"
        self.bc.WS = self.root / "workspace"
        self.bc.ac = self.acp
        self.bc.captains = cap
        # stub post/link
        self._n = 0
        def fake_post(token, text, thread_ts="", **kwargs):
            self._n += 1
            return {"ok": True, "ts": f"200.0{self._n}"}
        self.bc.post = fake_post
        self.bc.link = lambda token, ts: f"https://slack/archives/CBC/p{ts.replace('.', '')}"
        self.bc.token_for = lambda bot="": "xoxb-test"
        self.bc.leishen_mentions = lambda token: "<@U2> <@U3>"
        self.bc.origin_thread_name = lambda *a, **k: "web-bot升级改造"
        self.bc.refresh_directory = lambda *a, **k: {"link": "https://dir", "thread_ts": "99.1"}
        self.bc._announce_in_human = lambda *a, **k: "101.1"

    def tearDown(self):
        self.tmp.cleanup()

    def test_opener_has_no_solicit(self):
        body = self.bc.opener_text("t", "C", "1.1", "分工", "人类原话标题", {"link": "https://dir"})
        self.assertIn("awaiting_breakdown", body)
        self.assertNotIn("请在本消息串回复", body)
        self.assertNotIn("整段「没问题」", body)

    def test_parse_and_phase_machine(self):
        opened = self.bc.ensure_open("C HUM", "1795.1", "分工", "寻找更好方案", bot="antigravity", instant_breakdown=False)
        self.assertTrue(opened["ok"])
        self.assertEqual(opened["phase"], "awaiting_breakdown")
        self.assertNotIn("请在本消息串回复", opened.get("title", ""))
        bc_ts = opened["thread_ts"]
        # solicit before breakdown blocked
        gate = self.bc.gate_bc_post(bc_ts, "请在本消息串回复「补充：」或整段「没问题」。", is_captain=True)
        self.assertFalse(gate["ok"])
        # short breakdown blocked
        bad = self.bc.post_breakdown(bc_ts, "议题：只有一条")
        self.assertFalse(bad["ok"])
        # good breakdown
        good = self.bc.post_breakdown(
            bc_ts,
            "议题：评估 JS 注入发送\n议题：评估浏览器插件通道\n子任务：对比现有 Playwright 方案",
        )
        self.assertTrue(good["ok"])
        self.assertEqual(good["phase"], "awaiting_supplements")
        self.assertGreaterEqual(len(good["breakdown"]), 2)
        self.assertEqual(self.bc.phase_of(bc_ts), "awaiting_supplements")
        # finalize ok
        fin = self.bc.mark_finalized(bc_ts, "定稿清单：\n1. ...")
        self.assertTrue(fin["ok"])
        self.assertEqual(fin["phase"], "finalized")

    def test_finalize_before_breakdown_fails(self):
        opened = self.bc.ensure_open("C", "1795.2", "辩论", "要辩论", bot="antigravity", instant_breakdown=False)
        fin = self.bc.mark_finalized(opened["thread_ts"], "定稿清单：x")
        self.assertFalse(fin["ok"])


    def test_ensure_thread_link_appends_thread_ts_and_cid(self):
        raw = "https://bots-qfe4712.slack.com/archives/C0EXAMPLE001/p1796023957143509"
        fixed = self.bc.ensure_thread_link(raw, "1796023957.143509", "C0EXAMPLE001")
        self.assertEqual(
            fixed,
            "https://bots-qfe4712.slack.com/archives/C0EXAMPLE001/p1796023957143509?thread_ts=1796023957.143509&cid=C0EXAMPLE001",
        )
        self.assertEqual(self.bc.ensure_thread_link(fixed, "1796023957.143509", "C0EXAMPLE001"), fixed)

    def test_opener_mentions_unites_leishen_team_without_explicit_subset(self):
        ask = "<@U1> 你是队长，请你联合你的团队成员帮我解决下面的问题，我需要你们团队展开合作，并进行辩论："
        self.assertEqual(self.bc.opener_mentions("t", human_text=ask), "<@U2> <@U3>")
        restricted = "<@U1> 你是队长，当前团队成员为 幽灵成员"
        self.assertEqual(self.bc.opener_mentions("t", human_text=restricted), "")


if __name__ == "__main__":
    unittest.main()
