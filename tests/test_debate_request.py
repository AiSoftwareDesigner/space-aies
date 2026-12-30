#!/usr/bin/env python3
"""debate_mode.request_kind: a debate/collab starts only when the human sentence asks for it."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
import debate_mode as d  # noqa: E402

CASES = [
    ("请你们辩论一下这个方案", "debate"),
    ("开启辩论", "debate"),
    ("组织一场辩论，题目是 X", "debate"),
    ("<@U0AAAAAAAA> <@U0BBBBBBBB> 大家辩论：要不要上 Rust", "debate"),
    ("辩论一下", "debate"),
    ("帮我组织团队辩论这个架构", "debate"),
    ("来一场审判辩论", "debate"),
    ("上次辩论没结论，这次请重新辩论一下", "debate"),
    ("这个方案行不行？请大家辩论一下", "debate"),
    ("要不要开启辩论？", ""),
    ("这个问题需要大家辩论吗", ""),
    ("昨天的辩论结论发我", ""),
    ("你们刚才辩论的结果发我", ""),
    ("辩论引擎修好了", ""),
    ("辩论过程中断了，帮我查原因", ""),
    ("辩论为什么卡住了", ""),
    ("关闭辩论", ""),
    ("不要辩论，直接做", ""),
    ("辩论级别 高", ""),
    ("帮我查下这个问题", ""),
    ("请帮我找一下代码里的 bug", ""),
    ("你看下这个方案", ""),
    ("呼叫团队成员汇报", ""),
    ("团队里谁有空？", ""),
    ("你是队长，请你的团队成员每个人都去阅读下/data目录下examplecorp workshop-debain/packages/libdec24目录下的代码，阅读好了之后所有人来跟我汇报一下", "collab"),
    ("请团队成员各自去阅读一下这个项目的源码，读完后汇报", "collab"),
    ("团队现在汇报一下进度", ""),
    ("〔辩论引擎〕<@U0AAAAAAAA> 请开始辩论发言", ""),
    ("【团队辩论合作】请大家辩论一下", ""),
    ("请你们团队解决这个问题", "collab"),
    ("联合你的团队一起把这个做了", "collab"),
    ("每个人看下代码帮我找到问题", "collab"),
    ("大家分别检查一下这个实现有什么问题", "collab"),
    ("交给团队", "collab"),
    ("你们看过这个代码了吗？", ""),
]


class RequestKind(unittest.TestCase):
    def test_table(self):
        for text, want in CASES:
            with self.subTest(text=text):
                self.assertEqual(d.request_kind(text), want)

    def test_authorizes_is_request_kind(self):
        for text, want in CASES:
            self.assertEqual(d.authorizes(text), bool(want), text)


if __name__ == "__main__":
    unittest.main()
