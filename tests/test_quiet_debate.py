import json, os, subprocess, sys, tempfile, textwrap
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
import acp_common as ac

IDS = {"U0EXAMPLE018": "ChatGPT", "U0EXAMPLE016": "Claude"}

def test_quiet_swallows_bot_addressed():
    assert ac.quiet_slack("<@U0EXAMPLE018> 请审核 #3", IDS) == ac.DUP_MARKER
    assert ac.quiet_slack("🇨🇳 **<@U0EXAMPLE016>** 你看", IDS) == ac.DUP_MARKER
    assert ac.quiet_slack("@Claude-think16 请签字", IDS) == ac.DUP_MARKER

def test_quiet_keeps_human_reply_and_depings():
    out = ac.quiet_slack("<@UHUMAN1> 结论如下，参考 <@U0EXAMPLE016> 的意见", IDS)
    assert out.startswith("<@UHUMAN1>") and "@Claude" in out and "<@U0EXAMPLE016>" not in out
    assert ac.quiet_slack("Claude 说得对", IDS) == "Claude 说得对"
    # short bot-to-bot chatter (no human addressed) is still dropped
    assert ac.quiet_slack("参考 <@U0EXAMPLE016> 的意见，请你复核", IDS) == ac.DUP_MARKER
    assert ac.quiet_slack("请 @Claude-think16 复核 #2", IDS) == ac.DUP_MARKER

def test_classify_ignores_codex_noise():
    err = "codex 没有文字回复 ... ERROR codex_core: failed to load skill /x/SKILL.md: invalid name"
    assert ac.classify(err) == "other"
    assert ac.classify("prompt is too long") == "context"
    assert ac.classify("failed to resume session") == "context"

def run_debate(args, env_extra, home):
    env = {k: v for k, v in os.environ.items() if k not in ("OPENAB_DEBATE", "OPENAB_SELF", "OPENAB_BOT")}
    env.update(OPENAB_HOME=str(home), **env_extra)
    me = env.get("OPENAB_SELF") or ""
    ts = next((a for a in args if __import__("re").fullmatch(r"\d{9,11}(\.\d+)?", a)), "")
    if me and ts:
        import json as _json
        store = Path(home) / "state" / "captains.json"
        try:
            data = _json.loads(store.read_text()) if store.exists() else {}
        except Exception:
            data = {}
        data.setdefault(ts.split(".", 1)[0], {"user_id": "", "name": me, "source": "auto", "msg_ts": 1})
        store.parent.mkdir(parents=True, exist_ok=True)
        store.write_text(_json.dumps(data))
    return subprocess.run([sys.executable, str(ROOT / "bin/debate.py"), *args], env=env, capture_output=True, text=True)

def make_home(tmp):
    home = Path(tmp)
    (home / "workspace").mkdir(); (home / "rules").mkdir(); (home / "state").mkdir()
    (home / "rules/CAPTAIN").write_text("cursor\n")
    fake = home / "fake.py"
    # reply is chosen by the file <home>/mode (and per-bot override <home>/mode_<bot>); prompt saved for inspection
    fake.write_text(textwrap.dedent("""\
        #!/usr/bin/env python3
        import sys, pathlib
        bot = sys.argv[1]; home = pathlib.Path(__file__).parent
        prompt = sys.stdin.read(); dest = home / f"prompt_{bot}.txt"; dest.write_text((dest.read_text() if dest.exists() else "") + prompt)
        mode = (home / f"mode_{bot}") if (home / f"mode_{bot}").exists() else (home / "mode")
        mode = mode.read_text().strip() if mode.exists() else "sign"
        other = "Claude" if bot != "claude" else "ChatGPT"
        R = {
          "review": f"ISSUE: {bot} 发现 a.py:10 未判空。挡住主闭环：空指针使主路径无法交付\\nISSUE: {bot} 发现 b.cpp:20 返回值被吞。挡住主闭环：失败被当成成功",
          "lazy": "认可，没有问题",
          "noissue": "NO-ISSUE: 逐行核验了 /tmp/x/a.py:1-80 与 `pytest -q` 输出 5 passed，未发现与草案不符之处",
          "cross": f"CHALLENGE #1 @{other}: a.py:10 实际在 a.py:8 已判空\\nACCEPT #2: 复核 b.cpp:20 属实",
          "accept": "ACCEPT #1: 复核 a.py:8 已判空\\nACCEPT #2: 复核 b.cpp:20\\nACCEPT #3: 复核 a.py:10\\nACCEPT #4: 复核 b.cpp:20",
          "same": "EVIDENCE #1: 见 a.py:10 原文",
          "silent": "我还是坚持原观点",
          "sign": "✅ 签字\\n核验：重新打开 /tmp/x/a.py:8 与 b.cpp:20 确认与结论一致\\n认可 #1",
          "signbare": "✅ 签字\\n认可 #1",
          "reject": "ISSUE: 新问题 c.py:3。挡住主闭环：未核项会被签字放过",
        }
        print(R[mode].replace("\\\\n", "\\n"))
        """)); fake.chmod(0o755)
    return home, fake

def setmode(home, mode, bot=None):
    (home / (f"mode_{bot}" if bot else "mode")).write_text(mode)
    if not bot:
        for f in home.glob("mode_*"):
            f.unlink()

def side(home, ts):
    return json.loads((home / f"state/debate/{ts}.json").read_text())

def test_full_adversarial_flow_and_reset():
    with tempfile.TemporaryDirectory() as tmp:
        home, fake = make_home(tmp)
        env = {"DEBATE_FAKE": str(fake), "OPENAB_SELF": "cursor"}
        ts = "1792000000.123456"; B = ["--bots", "claude,chatgpt"]
        # sign is refused before blind review + cross-exam
        setmode(home, "sign")
        r = run_debate(["sign", ts, *B], env, home); assert r.returncode == 4 and "盲审" in r.stdout
        # a captain conclusion already in the ledger must NOT leak into the blind prompt
        (home / "workspace").joinpath(f"DEBATE_{ts}.md").write_text("# x\n队长结论：SECRET_CAPTAIN_VIEW\n")
        setmode(home, "review")
        r = run_debate(["review", ts, "审查草案", *B, "--artifacts", "/tmp/x/a.py"], env, home); assert r.returncode == 0, r.stdout + r.stderr
        p = (home / "prompt_claude.txt").read_text()
        assert "SECRET_CAPTAIN_VIEW" not in p and "独立盲审" in p and "/tmp/x/a.py" in p
        assert len(side(home, ts)["issues"]) == 4
        assert "唱反调" in (home / "prompt_claude.txt").read_text() + (home / "prompt_chatgpt.txt").read_text()
        # cross-exam: each must challenge another bot
        setmode(home, "cross")
        assert run_debate(["cross", ts, "互相质询", *B], env, home).returncode == 0
        assert "SECRET_CAPTAIN_VIEW" in (home / "prompt_claude.txt").read_text()  # non-blind phases see the ledger
        # captain cannot rule: no deadlock yet
        r = run_debate(["rule", ts, "1", "驳回", "--evidence", "a.py:8"], env, home); assert r.returncode == 3, r.stdout
        # open issues block signing
        setmode(home, "sign")
        r = run_debate(["sign", ts, *B], env, home); assert r.returncode == 4 and "仍 open" in r.stdout
        # raisers accept -> resolved
        setmode(home, "accept")
        run_debate(["round", ts, "请提出者确认", *B], env, home)
        st = side(home, ts)["issues"]; assert all(it["status"] == "resolved" for it in st.values()), st
        # signature without a verification line is invalid and resets
        setmode(home, "signbare")
        assert run_debate(["sign", ts, *B], env, home).returncode == 2
        setmode(home, "sign")
        assert run_debate(["sign", ts, *B], env, home).returncode == 0
        assert run_debate(["selfsign", ts, "认可 #1"], env, home).returncode != 0  # no 核验 line
        assert run_debate(["selfsign", ts, "认可 #1\n核验：复跑 `pytest -q tests` 全部通过"], env, home).returncode == 0
        out = run_debate(["signatures", ts], env, home)
        assert out.returncode == 0, out.stdout
        for n in ("Cursor", "Claude", "ChatGPT"):
            assert f"{n}-think16 ✅ 签字" in out.stdout
        led = home / f"workspace/DEBATE_{ts}.md"
        led.write_text(led.read_text() + "\n- SIGN Antigravity ✅ 签字 2026-10-15 00:00:00 UTC+8 sha=0000000000000000\n")
        assert "Antigravity" not in run_debate(["signatures", ts], env, home).stdout
        # a new issue during signing resets everything and blocks re-signing until it is resolved
        setmode(home, "reject", "chatgpt")
        assert run_debate(["sign", ts, *B], env, home).returncode == 2
        out = run_debate(["signatures", ts], env, home)
        assert out.returncode == 1 and "✅" not in out.stdout
        setmode(home, "sign")
        assert run_debate(["sign", ts, *B], env, home).returncode == 4

def test_blind_review_rejects_rubber_stamp():
    with tempfile.TemporaryDirectory() as tmp:
        home, fake = make_home(tmp)
        env = {"DEBATE_FAKE": str(fake), "OPENAB_SELF": "cursor"}
        ts = "1792000001.1"
        setmode(home, "lazy"); setmode(home, "noissue", "chatgpt")
        r = run_debate(["review", ts, "审查", "--bots", "claude,chatgpt"], env, home)
        assert r.returncode == 3
        rv = side(home, ts)["review"]
        assert rv["chatgpt"] == "ok" and rv["claude"].startswith("不合格")
        assert "补充" in (home / f"workspace/DEBATE_{ts}.md").read_text()  # one corrective re-ask, no loop

def test_deadlock_ruling_needs_two_evidence_each_and_two_quiet_rounds():
    with tempfile.TemporaryDirectory() as tmp:
        home, fake = make_home(tmp)
        env = {"DEBATE_FAKE": str(fake), "OPENAB_SELF": "cursor"}
        ts = "1792000002.1"; B = ["--bots", "claude"]
        setmode(home, "review")
        run_debate(["review", ts, "审查", *B], env, home)  # claude raises #1 #2
        rule = lambda: run_debate(["rule", ts, "1", "驳回", "--evidence", "a.py:8 已判空"], env, home)
        # captain rebuts twice with distinct evidence; claude adds one more distinct piece
        assert run_debate(["issue", ts, "evidence", "1", "a.py:8 已判空"], env, home).returncode == 0
        assert run_debate(["issue", ts, "evidence", "1", "a.py:8 已判空"], env, home).returncode == 1  # duplicate
        run_debate(["issue", ts, "evidence", "1", "`git blame a.py` 显示 8 行早于 10 行"], env, home)
        setmode(home, "same")
        run_debate(["round", ts, "继续 #1", *B], env, home)  # claude: new evidence (1st time this text)
        assert rule().returncode == 3  # quiet rounds not reached
        run_debate(["round", ts, "继续 #1", *B], env, home)  # same text again -> not new
        assert rule().returncode == 3
        run_debate(["round", ts, "继续 #1", *B], env, home)
        r = rule(); assert r.returncode == 0, r.stdout
        assert side(home, ts)["issues"]["1"]["status"] == "resolved"
        assert side(home, ts)["no_content"] if "no_content" in side(home, ts) else True

def test_members_cannot_drive_or_selfsign_inside_debate():
    with tempfile.TemporaryDirectory() as tmp:
        home, fake = make_home(tmp)
        r = run_debate(["selfsign", "1792000000.1", "x"], {"OPENAB_DEBATE": "1", "OPENAB_SELF": "claude"}, home)
        assert r.returncode != 0
        r = run_debate(["selfsign", "1792000000.1", "x"], {"OPENAB_SELF": ""}, home)
        assert r.returncode != 0

def test_off_mainline_issue_is_refused_and_sideline_closes():
    with tempfile.TemporaryDirectory() as tmp:
        home, fake = make_home(tmp)
        env = {"DEBATE_FAKE": str(fake), "OPENAB_SELF": "cursor"}
        ts = "1792000003.1"
        r = run_debate(["issue", ts, "add", "用词应改成「闭环」，见 a.py:10"], env, home)
        assert r.returncode == 2 and "不入账" in r.stdout
        assert side(home, ts).get("issues", {}) == {}
        r = run_debate(["issue", ts, "add", "a.py:10 未判空。挡住主闭环：主路径会崩"], env, home)
        assert r.returncode == 0, r.stdout
        assert run_debate(["focus", ts, "决定 a.py:10 的空指针是否挡住交付"], env, home).returncode == 0
        r = run_debate(["sideline", ts, "1", "听完之后交付决定不变", "--evidence", "a.py:10 仍是同一处空指针"], env, home)
        assert r.returncode == 0, r.stdout
        assert side(home, ts)["issues"]["1"]["status"] == "resolved"
        assert "非主矛盾" in side(home, ts)["issues"]["1"]["resolution"]

def test_gate_level_defaults_mid_and_switches():
    with tempfile.TemporaryDirectory() as tmp:
        home, fake = make_home(tmp)
        env = {"DEBATE_FAKE": str(fake), "OPENAB_SELF": "cursor"}
        ts = "1792000004.1"
        off = ["issue", ts, "add", "只是换个说法，见 a.py:10"]
        r = run_debate(off, env, home)
        assert r.returncode == 2 and side(home, ts).get("issues", {}) == {}
        assert run_debate(["level", ts, "低"], env, home).returncode == 0
        assert side(home, ts)["gate_level"] == "low"
        assert run_debate(off, env, home).returncode == 0
        assert run_debate(["level", ts, "high"], env, home).returncode == 0
        r = run_debate(["issue", ts, "add", "a.py:10 未判空。挡住主闭环：交付停住"], env, home)
        assert r.returncode == 2 and "物理阻碍" in r.stdout
        r = run_debate(["issue", ts, "add", "a.py:10 未判空会崩溃。挡住主闭环：主路径退出码非 0"], env, home)
        assert r.returncode == 0, r.stdout
        r = run_debate(["review", ts, "审查", "--bots", "claude"], env, home)
        assert r.returncode == 2 and "focus" in r.stdout
        assert run_debate(["focus", ts, "决定空指针是否挡住交付"], env, home).returncode == 0

def test_dynamic_six_bots_and_unready_absent_fallback():
    import debate
    # 1. Verify dynamic load of all 6 bots from bots.json
    assert "geminiweb" in debate.BOTS and "grokbot" in debate.BOTS
    assert len(debate.BOTS) >= 6
    assert debate.DISPLAY.get("geminiweb") == "Gemini"
    assert debate.DISPLAY.get("grokbot") == "Grok"

    # 2. Verify unready ACP driver results in explicit ABSENT without crashing
    res = debate._safe_call("geminiweb", "test prompt")
    assert res.startswith(debate.ABSENT) and "本地无头 ACP 驱动未就绪" in res

    res_grok = debate._safe_call("grokbot", "test prompt")
    assert res_grok.startswith(debate.ABSENT) and "本地无头 ACP 驱动未就绪" in res_grok


def test_safe_call_probes_after_first_minute_and_caps_total(monkeypatch):
    import debate
    import importlib
    importlib.reload(debate)
    calls, health = [], []
    def call(bot, text, timeout):
        calls.append(timeout)
        if len(calls) == 1:
            raise subprocess.TimeoutExpired("fake-acp", timeout)
        return "NO-ISSUE: checked artifact and command output show the main path is sound"
    monkeypatch.setattr(debate, "call_bot", call)
    monkeypatch.setattr(debate, "check_member_health", lambda bot: health.append(bot) or (True, "online"))
    monkeypatch.setattr(debate, "CHECK_ONLINE_SEC", 60)
    monkeypatch.setattr(debate, "ANSWER_GRACE_SEC", 180)
    monkeypatch.setattr(debate, "MEMBER_SEC", 240)
    reply = debate._safe_call("claude", "review")
    assert reply.startswith("NO-ISSUE:")
    assert calls[0] == 60 and 1 <= calls[1] <= 180
    assert health == ["claude"]


def test_bot_ack_is_not_a_task_but_structured_group_call_is():
    ctx = {"sender_id": "UBOT", "receiver_id": "U0EXAMPLE018", "is_bot": True}
    assert not ac.addressed_to(ctx, "收到，正在处理「检查代码」；进度见下方进度条")
    assert ac.addressed_to(ctx, "〔分组呼叫·think16｜UBOT〕\n请检查本地代码")
    # 管理员 2026-10-19：派活回报放行（带 ✅ 完成 / ⚠️ 卡住 / 🔍 待审核 且 @ 了当前 bot）
    assert ac.addressed_to(ctx, "<@U0EXAMPLE018> ✅ 完成\n已生成审计报告")
    assert ac.addressed_to(ctx, "<@U0EXAMPLE018> ⚠️ 卡住\n无法读取文件")
    assert not ac.addressed_to(ctx, "<@UOTHER> ✅ 完成\n与我无关")


def test_internal_debate_dispatch_bypasses_slack_mention_filter(monkeypatch):
    monkeypatch.setenv("OPENAB_DEBATE", "1")
    # debate.py's local ACP prompt has no Slack sender_context by design.
    assert not ac.not_addressed("claude", "【组内辩论】thread_ts=1792000000.1\nNO-ISSUE: inspect files")


def test_progress_line_does_not_inject_stale_task_cache(tmp_path, monkeypatch):
    root = tmp_path
    (root / "bin").mkdir(); (root / "workspace").mkdir(); (root / "state/progress").mkdir(parents=True)
    monkeypatch.setattr(ac, "__file__", str(root / "bin/acp_common.py"))
    (root / "workspace/PROGRESS_1792000000.8.json").write_text(json.dumps(
        {"title": "当前任务", "turn": "2", "steps": []}))
    (root / "state/progress/1792000000.8.json").write_text(json.dumps(
        {"msg_ts": "1.2", "channel": "C1", "turn": "1", "key": "旧任务 66%"}))
    line = ac.progress_line("1792000000.8")
    assert "旧任务" not in line and "66%" not in line and "当前任务" in line
