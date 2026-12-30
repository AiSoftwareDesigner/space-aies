#!/usr/bin/env python3
"""Regression test for recursive prefix accumulation and emoji truncation in backchannel titles."""
import unittest
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))

from backchannel import _strip_forward_prefix, _one_line


class TestBackchannelPrefixAndTruncate(unittest.TestCase):
    def test_strip_recursive_prefixes(self):
        # Case 1: Exact bug report string
        sample1 = "cn: 本场队长： 原消息串：原消息串 任务场标题：主机 control-node-01。 :white_c"
        cleaned1 = _strip_forward_prefix(sample1)
        self.assertEqual(cleaned1, "主机 control-node-01。")

        # Case 2: Slack raw format with emoji and user mention
        sample2 = ":cn: 本场队长：<@U0EXAMPLE001> 原消息串：原消息串 任务场标题：主机 control-node-01。 :white_check_mark:"
        cleaned2 = _strip_forward_prefix(sample2)
        self.assertEqual(cleaned2, "主机 control-node-01。 :white_check_mark:")

        # Case 3: Multiple nesting
        sample3 = "原消息串：本场队长： 原消息串：原消息串 议题场标题：测试议题"
        cleaned3 = _strip_forward_prefix(sample3)
        self.assertEqual(cleaned3, "测试议题")

    def test_one_line_truncation_no_broken_emoji(self):
        # Text ending with an emoji that gets cut off by character limit
        text = "排查系统核心稳定性问题与真实网络物理链路门禁测试 :white_check_mark:"
        # Set limit to cut right through :white_check_mark:
        cut_point = text.index(":white_check") + 8  # cuts to ':white_ch'
        res = _one_line(text, limit=cut_point)
        # Should not end with dangling colon or half-emoji
        self.assertFalse(res.endswith(":white_ch"))
        self.assertFalse(res.endswith(":"))
        self.assertTrue(res.endswith("门禁测试"))

    def test_idempotent_stripping(self):
        text = "🇨🇳 本场队长： 原消息串：原消息串 任务场标题：排障任务"
        first = _strip_forward_prefix(text)
        second = _strip_forward_prefix(first)
        self.assertEqual(first, second)
        self.assertEqual(first, "排障任务")


if __name__ == "__main__":
    unittest.main()
