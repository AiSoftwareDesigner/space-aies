"""2026-11-02 管理员三条要求的回归测试：

(1) 主机文件系统工具通道（换号时工具结果要带过去，不能白读）
(2) 一个 Slack 线程 = 一个网页会话（同一账号续聊只发新消息，不再每条消息新开对话）
(3) 用能用的最强模型 + 换号不丢记忆（会话按账号存，换号用本地 memory 补开场）
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import convs
import files
import gpool
import memory
import web


# ---------- (2) 线程 ↔ 会话 ----------
def test_conv_sticks_to_one_url_per_account():
    rec = convs.update({}, "acct4", "https://chatgpt.com/c/aaa", "100")
    assert convs.entry(rec, "acct4") == ("https://chatgpt.com/c/aaa", "100")
    # 同一账号下一轮：还是同一条会话
    rec = convs.update(rec, "acct4", "https://chatgpt.com/c/aaa", "200")
    assert convs.entry(rec, "acct4") == ("https://chatgpt.com/c/aaa", "200")
    assert rec["convs"]["acct4"]["turns"] == 2
    # 另一个号没有这条会话 → 需要新开 + 本地记忆
    assert convs.entry(rec, "acct5") == (None, None)


def test_conv_failure_does_not_wipe_the_thread():
    rec = convs.update({}, "acct4", "https://chatgpt.com/c/aaa", "100")
    # 额度用完：不推进 last_ts、不丢会话（旧实现会把 url 清空 → 每条消息一个新对话）
    rec = convs.update(rec, "acct4", None, "200", ok=False)
    assert convs.entry(rec, "acct4") == ("https://chatgpt.com/c/aaa", "100")


def test_legacy_threads_json_migrates():
    legacy = {"url": "https://chatgpt.com/c/old", "last_ts": "50", "acct": "acct4"}
    assert convs.entry(legacy, "acct4") == ("https://chatgpt.com/c/old", "50")
    assert convs.entry(legacy, "acct6") == (None, None)
    rec = convs.update(dict(legacy), "acct5", "https://chatgpt.com/c/new", "80")
    assert convs.entry(rec, "acct4")[0].endswith("/old")   # 老会话还在
    assert convs.entry(rec, "acct5")[0].endswith("/new")


def test_switch_account_keeps_both_convs():
    rec = convs.update({}, "acct4", "https://chatgpt.com/c/a4", "100")
    rec = convs.update(rec, "acct5", "https://chatgpt.com/c/a5", "200")
    assert set(convs.known(rec)) == {"acct4", "acct5"}
    assert convs.summary(rec).count(":") == 2
    rec = convs.drop(rec, "acct5")
    assert "acct5" not in convs.known(rec) and "acct4" in convs.known(rec)


def test_same_thread_prompt_only_sends_new_messages(tmp_path):
    thread = [
        {"ts": "100.0", "user": "U1", "text": "第一条问题"},
        {"ts": "101.0", "user": "UBOT", "text": "第一条回答"},
        {"ts": "200.0", "user": "U1", "text": "第二条问题"},
    ]
    p = web.build_prompt(thread, {}, "UBOT", since="101.0", rules="")
    assert "第二条问题" in p and "第一条问题" not in p


def test_local_memory_seed_carries_history(tmp_path):
    p = memory.path("chatgpt-web1", "C1", "123.4", base=str(tmp_path))
    memory.add(p, "user", "我叫管理员，在做 ai-group-chat", ts="1")
    memory.add(p, "gemini", "记住了", acct="acct4")
    seed = memory.seed(p)
    assert "ai-group-chat" in seed and "换了新的 ChatGPT 会话" in seed
    assert len(seed) <= 6000


# ---------- (3) 最强模型 ----------
def test_pick_best_model_prefers_highest():
    opts = ["自动", "GPT-5 mini", "GPT-4o", "GPT-5.1", "GPT-5.1 Thinking"]
    assert web.pick_best_model(opts) == "GPT-5.1 Thinking"
    assert web.pick_best_model(opts, "4o") == "GPT-4o"


def test_locked_models_are_not_chosen():
    opts = ["自动", "升级至 Plus 解锁 GPT-5 Pro", "GPT-5 mini"]
    assert web.pick_best_model(opts) == "GPT-5 mini"


def test_model_scores_order():
    assert web.model_score("GPT-5.1 Pro") > web.model_score("GPT-5.1")
    assert web.model_score("GPT-5.1") > web.model_score("GPT-5 mini")
    assert web.model_score("o3") > web.model_score("GPT-4o")
    assert web.model_score("自动") > 0


def test_pool_prefers_paid_accounts(tmp_path):
    cfg = {"accounts": [{"name": "free1", "enabled": True}, {"name": "plus1", "enabled": True}],
           "bindings": {"app": ["free1", "plus1"]}, "shared": [], "apps": {}, "strategy": "balance"}
    path = str(tmp_path / "status.json")
    st = {"accounts": {"free1": {"state": "ok", "turns": []}, "plus1": {"state": "ok", "turns": []}},
          "assignments": {}}
    with open(path, "w") as f:
        json.dump(st, f)
    gpool.record_plan("free1", "free", path=path)
    gpool.record_plan("plus1", "plus", path=path)
    order = gpool.pick("app", None, c=cfg, st=json.load(open(path)), now=1000)
    assert order[0] == "plus1", order


# ---------- (1) 工具通道换号续跑 ----------
class FakeAcc:
    cfg = {"max_rounds": 3, "time_budget": 60, "round_max": 2000, "retry_max": 2000}

    def __init__(self):
        self.reads = []

    def run(self, cmd):
        self.reads.append(cmd)
        return "文件内容：hello"


def test_files_agent_carry_survives_account_switch():
    acc = FakeAcc()
    calls = []

    def ask_quota(prompt, url):
        # 第一个号：读了 1 个文件后额度用完
        calls.append((prompt, url))
        if len(calls) == 1:
            return "ok", "```tool\nREAD /tmp/a.txt\n```", "https://chatgpt.com/c/old"
        return "quota", "", "https://chatgpt.com/c/old"

    carry = {}
    st, md, conv, rounds, seen = files.agent(ask_quota, "问题", None, acc, carry=carry)
    assert st == "quota" and carry.get("text") and "hello" in carry["text"]
    assert carry["seen"] and "/tmp/a.txt" in carry["seen"][0]

    def ask_new(prompt, url):
        calls.append((prompt, url))
        return "ok", "答案：hello", "https://chatgpt.com/c/new"

    st2, md2, conv2, rounds2, seen2 = files.agent(ask_new, "问题\n\n[换号续跑]\n" + carry["text"], None, acc)
    assert st2 == "ok" and "hello" in md2
    assert conv2 == "https://chatgpt.com/c/new"
