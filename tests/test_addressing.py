"""管理员 2026-10-22：消息里每一个 <@bot> 都要回答。回执样式的人类消息不算新消息。
"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
import addressing as A
import thread_index as TI

U = {"UG", "UK", "UC", "UA"}


def test_stripped_own_mention_still_answers():
    import acp_common as ac
    text = "你帮我看下 <@UK> 为什么没回复"
    ctx = {"sender_id": "UHUMAN", "receiver_id": "UG", "is_bot": False,
           "thread_id": "1.1", "channel_id": "C1", "message_id": "2.2"}
    assert ac.addressed_to(ctx, text)
    assert not ac.addressed_to(dict(ctx, sender_id="UG", is_bot=True), text)


def test_every_mention_answers():
    t = "<@UG> 你帮我看下 <@UK> 是否支持多个消息串？"
    assert A.addressed(t, "UG", U) and A.addressed(t, "UK", U)
    assert not A.addressed(t, "UA", U)


def test_lead_cluster_assist_tail_group():
    assert A.addressed("<@UG> <@UC> 你们俩看看", "UC", U)
    assert A.addressed("<@UG> @Antigravity-think16 <@UC> 你们俩看看", "UC", U)
    assert A.addressed("<@UG> @Gemini @Cursor <@UC> 共同排查", "UC", U)
    assert A.addressed("<@UG> 你的分工请 <@UC> 协助完成", "UC", U)
    assert A.addressed("<@UC> 你去看下队长，<@UA>", "UA", U)
    assert A.addressed("〔分组呼叫·全部｜U1〕 <@UC> 报道", "UC", U)
    assert A.addressed("<@UG> 然后审核 <@UA> 和 <@UC> 的消息机制", "UA", U)
    assert A.addressed("<@UG> 然后审核 <@UA> 和 <@UC> 的消息机制", "UC", U)


def test_delegation_and_proxy_addressing():
    # 指令转交与代理受众扩展：让/指挥/去跟/协同/控制/交给/安排/叫/由
    assert A.addressed("<@UG> 你去指挥 <@UA> 执行", "UA", U)
    assert A.addressed("<@UG> 我不是让你跟雷神电脑的 <@UA> 去沟通吗，它能直接控制雷神电脑，你指挥它就行了", "UA", U)
    assert A.addressed("<@UG> 协同 <@UC> 一起排查", "UC", U)
    assert A.addressed("<@UG> 由 <@UA> 控制雷神电脑", "UA", U)
    assert A.addressed("<@UG> 把这个任务交给 <@UK>", "UK", U)
    assert A.addressed("<@UG> 安排 <@UA> 去沟通", "UA", U)
    assert A.addressed("<@UG> 叫 <@UA> 去执行", "UA", U)


def test_negated_mention_still_addressed():
    # 2026-10-22：只要出现 <@uid> 就要回答，否定句也不例外。
    assert A.addressed("<@UG> 不要让 <@UA> 执行", "UA", U)
    assert A.addressed("<@UG> 别指挥 <@UA> 去做", "UA", U)
    assert A.addressed("<@UG> 无需协同 <@UC>", "UC", U)
    assert A.addressed("<@UG> 别叫 <@UK>", "UK", U)


def test_human_sent_ack_ignored():
    u = {}
    TI.track_unread(u, {"ts": "1.0", "user": "UMIA", "text": "hi"}, "1.0", set())
    TI.track_unread(u, {"ts": "2.0", "user": "UBOT", "text": "答案"}, "1.0", {"UBOT"})
    TI.track_unread(u, {"ts": "3.0", "user": "UMIA", "text": "<@UMIA> 收到，正在处理「x」；进度见下方进度条。"}, "1.0", set())
    assert u["human"] == "1.0" and TI.unread_count(u) == 1
