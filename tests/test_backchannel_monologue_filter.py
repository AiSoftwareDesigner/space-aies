#!/usr/bin/env python3
"""Regression test for backchannel bot monologue filtering and anti-nesting gate."""
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))

import backchannel as bc


class TestBackchannelMonologueFilter(unittest.TestCase):
    def test_is_process_nest_text_monologue_detection(self):
        # The exact bug report string
        sample_bug = "我先读取团队协作流程，按本线程的“补充项”要求只做范围评估，不提前展开排查或修复。 :white_check_mark:"
        self.assertTrue(bc.is_process_nest_text(sample_bug))

        # Monologue variations
        self.assertTrue(bc.is_process_nest_text("我先查看代码逻辑"))
        self.assertTrue(bc.is_process_nest_text("我先分析日志根因"))
        self.assertTrue(bc.is_process_nest_text("我先评估改动影响面"))
        self.assertTrue(bc.is_process_nest_text("按本线程的“补充项”要求"))
        self.assertTrue(bc.is_process_nest_text("只做范围评估，不提前展开排查或修复"))
        self.assertTrue(bc.is_process_nest_text("待纳入"))
        self.assertTrue(bc.is_process_nest_text("遵循规范"))
        self.assertTrue(bc.is_process_nest_text("补充建议：在入口增加门禁"))

    def test_is_process_nest_text_preserves_human_topics(self):
        # Genuine human instructions must not be blocked
        self.assertFalse(bc.is_process_nest_text("请排查 backchannel.ensure_open 捕获独白为标题的缺陷"))
        self.assertFalse(bc.is_process_nest_text("修复分布式调度器死锁并完成回归验证"))
        self.assertFalse(bc.is_process_nest_text("分析内存泄漏与性能瓶颈"))
        self.assertFalse(bc.is_process_nest_text("优化双机协同通信延迟"))

    def test_emoji_cleaning_in_safe_title(self):
        # In ensure_open, trailing and leading Slack emojis should be stripped cleanly
        text = "排查系统核心稳定性问题 :white_check_mark:"
        cleaned = bc.re.sub(r'(?:\s*:[a-zA-Z0-9_\-+]+:)+$', '', text).strip()
        self.assertEqual(cleaned, "排查系统核心稳定性问题")

        text_multi = ":cn: :warning: 主机 control-node-01。 :white_check_mark:"
        cleaned2 = bc.re.sub(r'(?:\s*:[a-zA-Z0-9_\-+]+:)+$', '', text_multi).strip()
        cleaned2 = bc.re.sub(r'^(?::[a-zA-Z0-9_\-+]+:\s*)+', '', cleaned2).strip()
        self.assertEqual(cleaned2, "主机 control-node-01。")

    @mock.patch("backchannel.origin_thread_name")
    @mock.patch("backchannel.token_for", return_value="xoxb-mock")
    @mock.patch("backchannel.refresh_directory", return_value={"link": "https://dir", "thread_ts": "99.1"})
    @mock.patch("backchannel._announce_in_human", return_value="101.1")
    @mock.patch("backchannel.load")
    @mock.patch("backchannel.save")
    @mock.patch("backchannel.post")
    def test_ensure_open_recovers_human_title_on_monologue(self, mock_post, mock_save, mock_load, mock_ann, mock_ref, mock_token, mock_origin):
        mock_load.return_value = {"threads": {}, "directories": {}, "channel_id": "C_BC"}
        mock_post.return_value = {"ok": True, "ts": "12345.678"}
        mock_origin.return_value = "排查与修复 backchannel 独白标题缺陷"

        # Pass monologue as title
        monologue_title = "我先读取团队协作流程，按本线程的“补充项”要求只做范围评估，不提前展开排查或修复。 :white_check_mark:"
        opened = bc.ensure_open(
            origin_channel="C_TEST",
            origin_ts="1795449697.100",
            kind="分工",
            title=monologue_title,
            human_text=monologue_title,
            instant_breakdown=False
        )

        self.assertTrue(opened["ok"])
        # Should have recovered real human title from origin thread!
        self.assertEqual(opened["title"], "排查与修复 backchannel 独白标题缺陷")
        self.assertGreaterEqual(mock_origin.call_count, 1)


if __name__ == "__main__":
    unittest.main()
