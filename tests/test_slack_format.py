#!/usr/bin/env python3
"""bin/slack_format.py emits standard Markdown, the format Slack's `markdown` block renders.

Each expectation below was checked against the live workspace on 2026-11-20 by posting
the normalized text as a `markdown` block and reading back the blocks Slack produced
(bold run, header block, table block, divider, link)."""
import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
os.environ.pop("OPENAB_BOT", None)          # no captain flag: this tests formatting only
import slack_format as sf  # noqa: E402


class Emphasis(unittest.TestCase):
    def test_double_star_bold_is_kept(self):
        self.assertEqual(sf.normalize("**结论：**通过"), "**结论：**通过")

    def test_mrkdwn_single_star_becomes_bold_not_italic(self):
        self.assertEqual(sf.normalize("这是 *重点* 内容"), "这是 **重点** 内容")

    def test_arithmetic_stars_untouched(self):
        self.assertEqual(sf.normalize("面积 = 2 * 3 * 4"), "面积 = 2 * 3 * 4")
        self.assertEqual(sf.normalize("a*b*c"), "a*b*c")

    def test_triple_star_does_not_nest(self):
        self.assertEqual(sf.normalize("***很重要***"), "**很重要**")

    def test_ascii_punct_inside_bold_gets_outer_space(self):
        self.assertEqual(sf.normalize("前文**(括号)**后文"), "前文 **(括号)** 后文")
        self.assertEqual(sf.normalize("前文**结论:**后文"), "前文**结论:** 后文")
        self.assertEqual(sf.normalize("前文**90%**后文"), "前文**90%** 后文")

    def test_cjk_punct_inside_bold_needs_no_space(self):
        self.assertEqual(sf.normalize("前文**（全角）**后文"), "前文**（全角）**后文")
        self.assertEqual(sf.normalize("他说**「原话」**然后"), "他说**「原话」**然后")

    def test_code_inside_bold_is_padded_and_untouched(self):
        self.assertEqual(sf.normalize("前文**`a*b*c`**后文"), "前文 **`a*b*c`** 后文")

    def test_inline_code_content_untouched(self):
        self.assertEqual(sf.normalize("运行 `ls *.py` 和 `a_b_c`"), "运行 `ls *.py` 和 `a_b_c`")

    def test_single_tilde_becomes_strike(self):
        self.assertEqual(sf.normalize("这个 ~作废~ 了"), "这个 ~~作废~~ 了")

    def test_mentions_survive(self):
        self.assertEqual(sf.normalize("<@U0ABC123> 请看 <#C0DEF456|频道> <!here>"),
                         "<@U0ABC123> 请看 <#C0DEF456|频道> <!here>")
        self.assertEqual(sf.normalize("&lt;@U0ABC123&gt; 请看"), "<@U0ABC123> 请看")


class Blocks(unittest.TestCase):
    def test_heading_kept_as_heading(self):
        self.assertEqual(sf.normalize("# 总结\n正文"), "### 总结\n\n正文")
        self.assertEqual(sf.normalize("正文\n## **二、证据**\n正文"), "正文\n\n### 二、证据\n\n正文")

    def test_heading_with_mention_or_link_becomes_bold_line(self):
        self.assertEqual(sf.normalize("## 负责人 <@U0ABC123>"), "**负责人 <@U0ABC123>**")
        self.assertEqual(sf.normalize("## 见 [文档](https://a.b/c)"), "**见 [文档](https://a.b/c)**")

    def test_table_stays_a_table_with_blank_line_before(self):
        src = "紧贴上一行\n| 需求 | 现状 |\n|---|---|\n| 64 并发 | 16 |"
        self.assertEqual(sf.normalize(src), "紧贴上一行\n\n| 需求 | 现状 |\n|---|---|\n| 64 并发 | 16 |")

    def test_long_cell_table_is_not_degraded(self):
        cell = "很长的说明" * 20
        out = sf.normalize(f"| 项 | 说明 |\n| --- | --- |\n| A | {cell} |")
        self.assertIn(f"| A | {cell} |", out)
        self.assertNotIn("•", out)

    def test_br_in_cell_does_not_break_row(self):
        out = sf.normalize("| 项 | 说明 |\n| --- | --- |\n| A | 第一行<br>第二行 |")
        self.assertIn("| A | 第一行 / 第二行 |", out)

    def test_br_outside_table_is_newline(self):
        self.assertEqual(sf.normalize("第一行<br>第二行"), "第一行\n第二行")

    def test_pipes_without_separator_row_are_left_alone(self):
        self.assertEqual(sf.normalize("| 只是一行带竖线的字 |"), "| 只是一行带竖线的字 |")

    def test_rule_kept_and_never_makes_a_setext_heading(self):
        self.assertEqual(sf.normalize("上一段\n---\n下一段"), "上一段\n\n---\n\n下一段")

    def test_links(self):
        self.assertEqual(sf.normalize("见 [文档](https://a.b/c)"), "见 [文档](https://a.b/c)")
        self.assertEqual(sf.normalize("见 <https://a.b/c|文档>"), "见 [文档](https://a.b/c)")
        self.assertEqual(sf.normalize("见 <https://a.b/c>"), "见 https://a.b/c")
        self.assertEqual(sf.normalize("![图](https://a.b/x.png)"), "[图](https://a.b/x.png)")

    def test_bullets_and_list_gap(self):
        self.assertEqual(sf.normalize("清单：\n• 一\n• 二"), "清单：\n\n- 一\n- 二")

    def test_code_fence_untouched(self):
        src = "说明\n```python\n# 不是标题\nx = a * b * c\ny = [1](2)  # **不加粗**\n```\n结束"
        out = sf.normalize(src)
        self.assertIn("```python\n# 不是标题\nx = a * b * c\ny = [1](2)  # **不加粗**\n```", out)

    def test_unclosed_fence_is_closed(self):
        self.assertEqual(sf.normalize("```\ncode"), "```\ncode\n```")

    def test_idempotent(self):
        src = ("# 标题\n**一、结论**\n前文**(括号)**后文，*单星*，<https://a.b|链接>\n\n"
               "| a | b |\n|---|---|\n| 1 | **x:**y |\n---\n- 列表\n```\ncode * x *\n```")
        once = sf.normalize(src)
        self.assertEqual(sf.normalize(once), once)


class NothingIsLost(unittest.TestCase):
    def test_long_reply_is_never_truncated(self):
        src = "\n\n".join(f"第 {i} 段：" + "内容各不相同" * 40 + str(i) for i in range(80))
        out = sf.normalize(src)
        self.assertGreater(len(out), 15000)
        for i in range(80):
            self.assertIn(f"第 {i} 段：", out)
        self.assertNotIn("已截断", out)

    def test_similar_but_different_paragraphs_both_kept(self):
        a = "【更正】第一版的数字是 64 并发，旁路 16 条，上限 90 秒。" * 4
        b = "【更正】第二版的数字是 32 并发，旁路 16 条，上限 90 秒。" * 4
        out = sf.normalize(a + "\n\n" + b)
        self.assertIn("64 并发", out)
        self.assertIn("32 并发", out)
        self.assertNotIn("已折叠", out)

    def test_exact_repeat_paragraph_dropped_once(self):
        p = "我完成了什么：改了三个文件，跑了全部测试，结果全过。" * 6
        out = sf.normalize(p + "\n\n中间一段\n\n" + p)
        self.assertEqual(out.count("我完成了什么"), 6)
        self.assertIn("中间一段", out)

    def test_dense_wall_gets_line_breaks_only(self):
        wall = "".join(f"这是第{i}句话，讲了一件具体的事情。" for i in range(12))
        out = sf.normalize(wall)
        self.assertIn("\n", out)
        self.assertEqual(out.replace("\n", ""), wall)

    def test_long_line_in_code_fence_not_broken(self):
        line = "。".join("句子内容很长很长很长很长" for _ in range(12))
        out = sf.normalize("```\n" + line + "\n```")
        self.assertIn(line, out)


class Split(unittest.TestCase):
    def test_short_text_single_part(self):
        self.assertEqual(sf.split_for_slack("abc", 100), ["abc"])

    def test_parts_fit_and_keep_everything(self):
        text = "\n".join(f"第 {i} 行 " + "字" * 50 for i in range(600))
        parts = sf.split_for_slack(text, 11900)
        self.assertGreater(len(parts), 1)
        self.assertTrue(all(len(p) <= 11900 for p in parts))
        self.assertEqual("\n".join(parts), text)

    def test_single_huge_line_is_cut_not_dropped(self):
        text = "字" * 30000
        parts = sf.split_for_slack(text, 11900)
        self.assertTrue(all(len(p) <= 11900 for p in parts))
        self.assertEqual("".join(parts), text)

    def test_fence_balanced_in_every_part(self):
        text = "前言\n```python\n" + "\n".join(f"x{i} = {i}" for i in range(3000)) + "\n```\n结尾"
        parts = sf.split_for_slack(text, 5000)
        self.assertGreater(len(parts), 1)
        for p in parts:
            self.assertEqual(p.count("```") % 2, 0, p[:80])
            self.assertLessEqual(len(p), 5000)
        self.assertTrue(parts[1].startswith("```python"))
        self.assertIn("x2999 = 2999", parts[-1])

    def test_table_header_repeated_on_continuation(self):
        rows = "\n".join(f"| {i} | 说明{i} " + "字" * 40 + " |" for i in range(300))
        parts = sf.split_for_slack("| 序号 | 说明 |\n| --- | --- |\n" + rows, 4000)
        self.assertGreater(len(parts), 1)
        for p in parts:
            self.assertTrue(p.startswith("| 序号 | 说明 |\n"), p[:60])
            self.assertRegex(p.split("\n")[1], r"^\|( --- \|)+$")
        self.assertEqual(sum(p.count("| 说明") for p in parts) - len(parts), 300)


if __name__ == "__main__":
    unittest.main()
