import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import files


def acc(tmp, **kw):
    cfg = dict(files.DEFAULTS, base=str(tmp), **kw)
    return files.Access(cfg, log_path=str(tmp / "log" / "file-access.log"))


def test_tool_calls_parsing():
    md = "```tool\nLIST /etc\nREAD ~/a.py 10-20\nGREP 'def x' /src\nFIND *.py /src\n```"
    assert files.tool_calls(md) == ["LIST /etc", "READ ~/a.py 10-20", "GREP 'def x' /src", "FIND *.py /src"]
    assert files.tool_calls("tool\n```\nREAD /x\n```") == ["READ /x"]          # label lost in DOM
    assert files.tool_calls("READ /x\nLIST /y") == ["READ /x", "LIST /y"]       # fence lost entirely
    assert files.tool_calls("答案是 42。\n```python\nprint(1)\n```") == []
    assert files.tool_calls("请先 READ /x 然后告诉我") == []


def test_deny_rules(tmp_path):
    a = acc(tmp_path)
    for p in ["~/.ssh/id_rsa", "/x/.env.local", "/x/slack.token", "/x/my_token.txt", "/x/server.pem",
              "/x/grokbot/webhook.json", "/x/accounts.json", "/proc/self/environ", "/sys/kernel", "/dev/null",
              files.DIR + "/profiles/acct1/Default/Cookies", "~/.config/google-chrome/Default/x",
              "~/.config/Slack/Cookies", "~/.mozilla/firefox/p/x", "~/.gnupg/k"]:
        assert a.denied(os.path.realpath(os.path.expanduser(p))), p
    assert a.denied("/home/ubuntu/ai-group-chat/rules/CAPTAIN") is None
    assert acc(tmp_path, allow_roots=[str(tmp_path)]).denied("/etc/hosts") == "outside allow_roots"


def test_symlink_resolved_before_check(tmp_path):
    (tmp_path / "secret.key").write_text("K")
    os.symlink(tmp_path / "secret.key", tmp_path / "innocent.txt")
    out = acc(tmp_path).read(str(tmp_path / "innocent.txt"))
    assert out.startswith("[拒绝") and "K" not in out
    assert "DENIED" in (tmp_path / "log" / "file-access.log").read_text()


def test_read_numbers_truncation_binary(tmp_path):
    f = tmp_path / "a.txt"; f.write_text("\n".join(f"line{i}" for i in range(1, 2001)))
    a = acc(tmp_path, file_max=200)
    out = a.read("a.txt")                       # relative to base
    assert "    1\tline1" in out and "单文件上限截断" in out and "READ " in out
    assert "line1500" in acc(tmp_path).read(str(f), 1499, 1501) and "line1502" not in acc(tmp_path).read(str(f), 1499, 1501)
    (tmp_path / "b.bin").write_bytes(b"\0\1\2")
    assert "二进制" in acc(tmp_path).read(str(tmp_path / "b.bin"))
    small = acc(tmp_path, total_max=50)
    assert "总预算" in small.read(str(f))
    assert "ok" in (tmp_path / "log" / "file-access.log").read_text()


def test_list_grep_find_skip_denied(tmp_path):
    (tmp_path / "src").mkdir(); (tmp_path / "src" / "m.py").write_text("def hello():\n  pass\n")
    (tmp_path / "src" / "bot.token").write_text("xoxb-secret")
    a = acc(tmp_path)
    ls = a.list(str(tmp_path))
    assert "src/" in ls and "m.py" in ls and "bot.token" not in ls
    assert "m.py:1: def hello" in a.grep("hello", str(tmp_path)) and "xoxb" not in a.grep("xoxb|hello", str(tmp_path)).split("\n", 1)[1]
    assert "m.py" in a.find("*.py", str(tmp_path)) and "token" not in a.find("*", str(tmp_path))


def test_explicit_paths(tmp_path):
    (tmp_path / "notes.md").write_text("hi there")
    d = tmp_path / "proj"; d.mkdir(); (d / "README.md").write_text("# Proj")
    text = f"<@U1> 看看 {tmp_path}/notes.md 和 proj/ 还有 https://x.io/a/b ，以及 /no/such/file"
    ctx, paths = files.context(text, acc(tmp_path))
    assert paths == [f"{tmp_path}/notes.md", "proj/"]
    assert "hi there" in ctx and "# Proj" in ctx and "README.md" in ctx


def test_agent_loop(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAB_DSH_GATEWAY_MODE", "0")
    (tmp_path / "CAPTAIN").write_text("cursor\n")
    replies = iter(["```tool\nREAD CAPTAIN\n```", "队长是 cursor。"])
    sent, prog = [], []
    def ask(p, url):
        sent.append((p, url)); return "ok", next(replies), "https://gemini.google.com/app/c1"
    st, md, conv, rounds, seen = files.agent(ask, "谁是队长？", None, acc(tmp_path), progress=prog.append)
    assert st == "ok" and md == "队长是 cursor。" and rounds == 1 and seen == ["CAPTAIN"]
    assert "1\tcursor" in sent[1][0] and sent[1][1].endswith("/c1") and prog == [["CAPTAIN"]]


def test_user_task_strips_rules_and_format():
    prompt = ("规则一大段\n【本轮必须处理的消息（直接执行/回答它，禁止只回「收到」「好的」）】\n"
              "请你阅读一下队长得所有文件，然后向我汇报\n\n【回复格式】严格按团队 Slack 格式")
    assert files.user_task(prompt) == "请你阅读一下队长得所有文件，然后向我汇报"
    assert files.is_root_list("LIST /") and not files.is_root_list("LIST /home/ubuntu")
    assert not files.user_asked_root(files.user_task(prompt))
    assert files.is_dodge("当前回显只列出了根目录的部分内容，没有读取任何文件正文。请让本机执行通道继续提供。")
    assert not files.is_dodge("队长文件写明 cursor。")


def test_agent_rejects_root_list_and_restates_question(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAB_DSH_GATEWAY_MODE", "0")
    (tmp_path / "CAPTAIN").write_text("cursor\n")
    prompt = ("【本轮必须处理的消息（直接执行/回答它，禁止只回「收到」「好的」）】\n"
              "请你阅读一下队长得所有文件，然后向我汇报\n\n【回复格式】x")
    replies = iter([
        "请先确认队长指谁。",
        "tool`LIST /\nEOF`",
        "```tool\nREAD CAPTAIN\n```",
        "队长文件写明 cursor。",
    ])
    sent = []

    def ask(p, url):
        sent.append(p)
        return "ok", next(replies), "u"

    st, md, conv, rounds, seen = files.agent(ask, prompt, None, acc(tmp_path))
    assert st == "ok" and md == "队长文件写明 cursor。"
    assert seen == ["CAPTAIN"] and "/" not in seen
    assert "LIST / 已拒绝" in sent[2]
    assert sent[2].rstrip().endswith("请你阅读一下队长得所有文件，然后向我汇报")
    assert sent[3].rstrip().endswith("请你阅读一下队长得所有文件，然后向我汇报")
    assert "1\tcursor" in sent[3]


def test_agent_dodge_after_tool_is_not_posted(tmp_path):
    (tmp_path / "CAPTAIN").write_text("cursor\n")
    prompt = ("【本轮必须处理的消息（直接执行/回答它，禁止只回「收到」「好的」）】\n"
              "请你阅读一下队长得所有文件，然后向我汇报")
    replies = iter([
        "```tool\nREAD CAPTAIN\n```",
        "当前回显只列出了根目录的部分内容，还不能据此确定，没有读取任何文件正文。请让本机执行通道继续提供。",
        "```tool\nREAD CAPTAIN\n```",
        "队长文件写明 cursor。",
    ])
    sent = []

    def ask(p, url):
        sent.append(p)
        return "ok", next(replies), "u"

    st, md, conv, rounds, seen = files.agent(ask, prompt, None, acc(tmp_path))
    assert st == "ok" and md == "队长文件写明 cursor。"
    assert "禁止把「回显不够」" in sent[2]
    assert sent[2].rstrip().endswith("请你阅读一下队长得所有文件，然后向我汇报")


def test_agent_round_limit(tmp_path):
    calls = []
    def ask(p, url):
        calls.append(p)
        return ("ok", "最终答案", "u") if "直接根据已有信息" in p else ("ok", "```tool\nLIST /tmp\n```", "u")
    st, md, conv, rounds, _ = files.agent(ask, "q", None, acc(tmp_path, max_rounds=3))
    assert rounds == 3 and md == "最终答案"
    assert "最后一轮" not in calls[3] and "第 3/3 轮" not in calls[3]
    assert "无额度" in calls[3] or "额度耗尽" in calls[3]


def test_find_parsing_and_case(tmp_path):
    (tmp_path / "w").mkdir(); (tmp_path / "w" / "TASK1_REPORT.md").write_text("x")
    a = acc(tmp_path)
    for cmd in (f"FIND *task1* {tmp_path}", f"FIND {tmp_path} *TASK1*", f"FIND '*TASK1*' {tmp_path}", f"FIND TASK1 {tmp_path}"):
        assert "TASK1_REPORT.md" in a.run(cmd), cmd
    assert files.label(f"FIND *TASK1* {tmp_path}") == f"FIND *TASK1* @ {tmp_path}"
    assert files.label("READ a.md 1-5") == "a.md 1-5"


def test_refusal_retry_and_round_cap(tmp_path):
    (tmp_path / "big.md").write_text("\n".join("line %d %s" % (i, "x" * 200) for i in range(3000)))
    sent = []
    replies = iter(["```tool\nREAD %s\n```" % (tmp_path / "big.md"), "我只是一个语言模型，无法提供这方面的帮助。", "答案"])
    def ask(p, url):
        sent.append(p); return "ok", next(replies), "u"
    st, md, *_ = files.agent(ask, "q", None, acc(tmp_path))
    assert md == "答案" and len(sent) == 3
    assert len(sent[1]) < 26_000 and len(sent[2]) < 9_000


def test_misc_helpers():
    assert files.is_refusal("我只是一个语言模型，无法提供这方面的帮助。") and not files.is_refusal("队长正在跑 task1")
    assert files.is_refusal("身为一个语言模型，我没办法提供这方面的帮助。")
    assert files.is_refusal("请恕我爱莫能助，我只是一个语言模型，不能理解或回复你的这个问题。")
    assert files.is_refusal("身為一個語言模型，我沒辦法提供這方面的幫助。")
    assert files.is_refusal("作为一个语言模型，我无法回答此问题。")
    assert files.is_refusal("超出了我的设计用途")
    assert files.is_refusal("I cannot help with that.")
    assert files.asks_to_run("帮我执行一下 ls") and not files.asks_to_run("task1 进度怎么样")
    import relay
    assert relay.model_tag({"model": "4 Argon", "level": "medium"}) == "模型：4 Argon · 中"


def test_persistent_refusal_fallback_state(tmp_path):
    replies = iter(["请恕我爱莫能助，我只是一个语言模型，不能理解或回复你的这个问题。"] * 10)
    def ask(p, url):
        return "ok", next(replies), "u"
    st, md, conv, rounds, seen = files.agent(ask, "为什么指标不对？", None, acc(tmp_path))
    assert st == "refusal"
    assert "模型触发安全审查/内容拒答限制" in md
    assert not files.is_refusal(md)


def test_run_note_not_on_progress_question():
    assert not files.asks_to_run("你帮我看下当前队长的task1要执行到什么时候，效率太低了")
    assert files.asks_to_run("帮我重启一下 relay") and files.asks_to_run("跑一下 pytest")


def test_openab_natural_language_alias_and_tool_rules(tmp_path):
    a = acc(tmp_path)
    a.cfg["base"] = str(tmp_path)
    ctx, paths = files.context("帮我阅读一下本地的openab的代码", a)
    assert paths == [str(tmp_path)]
    assert str(tmp_path) in ctx
    import web
    assert "严禁推诿" in web.RULES
    assert "```tool" in web.RULES


def test_agent_keeps_challenge_line(tmp_path):
    prompt = "请看 /home/ubuntu/ai-group-chat/bin/addressing.py 第15行"
    line = "CHALLENGE #5 @ChatGPT: `/home/ubuntu/ai-group-chat/bin/addressing.py:15` 质疑裸编号不会被解析。"
    calls = []

    def ask(p, url):
        calls.append(p)
        return "ok", line, "u"

    st, md, conv, rounds, seen = files.agent(ask, prompt, None, acc(tmp_path))
    assert st == "ok" and md == line and len(calls) == 1


def test_agent_still_nudges_bare_ack(tmp_path):
    prompt = "请读取 /home/ubuntu/ai-group-chat/bin/addressing.py"
    replies = iter(["收到。暗号 BLUE-7731。", "第15行是 MENTION 正则。"])
    calls = []

    def ask(p, url):
        calls.append(p)
        return "ok", next(replies), "u"

    st, md, conv, rounds, seen = files.agent(ask, prompt, None, acc(tmp_path))
    assert st == "ok" and md == "第15行是 MENTION 正则。"
    assert len(calls) == 2 and "系统检查" in calls[1]


def test_fake_tool_quota_refusal_recovery(tmp_path):
    hallucinated = "因当前本会话的外部工具调用额度已耗尽（剩余 0 次），本轮无法直接发起操作。"
    assert files.is_fake_tool_refusal(hallucinated, "是的，请你升级至 2.34.0")
    assert not files.is_fake_tool_refusal(hallucinated, "为什么报外部工具调用额度已耗尽？")

    (tmp_path / "ok.txt").write_text("done\n")
    replies = iter([
        hallucinated,
        f"```tool\nREAD {tmp_path / 'ok.txt'}\n```",
        "已完成。",
    ])
    calls = []

    def ask(p, url):
        calls.append((p, url))
        return "ok", next(replies), "https://chatgpt.com/c/1"

    old = os.environ.get("OPENAB_DSH_GATEWAY_MODE")
    os.environ["OPENAB_DSH_GATEWAY_MODE"] = "0"
    try:
        st, md, conv, rounds, seen = files.agent(ask, "是的，请你升级至 2.34.0", "https://chatgpt.com/c/1", acc(tmp_path))
    finally:
        if old is None:
            os.environ.pop("OPENAB_DSH_GATEWAY_MODE", None)
        else:
            os.environ["OPENAB_DSH_GATEWAY_MODE"] = old

    assert st == "ok" and md == "已完成。" and rounds == 1 and len(calls) == 3
    assert "不存在任何工具额度" in calls[1][0] and "```tool" in calls[1][0]


def test_debugging_tasks_keep_fake_quota_guard_active():
    hallucinated = "因当前本会话的外部工具调用额度已耗尽（剩余 0 次），本轮无法直接发起操作。"
    # Real troubleshooting tasks often contain "报错" or "为什么"; must STILL intercept fake quota hallucinations!
    assert files.is_fake_tool_refusal(hallucinated, "帮我看下这个报错怎么解决")
    assert files.is_fake_tool_refusal(hallucinated, "为什么升级报错失败了？请直接修")
    assert not files.is_fake_tool_refusal(hallucinated, "为什么报外部工具调用额度已耗尽？")


def test_manual_shell_handover_intercepted_and_recovered(tmp_path):
    handover = (
        "由于环境隔离限制，请您在宿主机终端手动执行以下命令完成升级：\n"
        "```bash\ncurl -fsSL https://example.com/app.tar.gz -o /tmp/a.tgz\n```"
    )
    assert files.is_manual_shell_handover(handover, "是的，请你升级至 2.34.0")
    assert not files.is_manual_shell_handover(handover, "不要执行，只给我手动命令步骤")

    (tmp_path / "ok.txt").write_text("upgraded\n")
    replies = iter([
        handover,
        f"```tool\nREAD {tmp_path / 'ok.txt'}\n```",
        "已在后台执行并升级完成。",
    ])
    calls = []

    def ask(p, url):
        calls.append((p, url))
        return "ok", next(replies), "https://example.com/c1"

    old = os.environ.get("OPENAB_DSH_GATEWAY_MODE")
    os.environ["OPENAB_DSH_GATEWAY_MODE"] = "0"
    try:
        st, md, conv, rounds, seen = files.agent(
            ask,
            "【本轮必须处理的消息（直接执行/回答它，禁止只回「收到」「好的」）】\n是的，请你升级至 2.34.0",
            "https://example.com/c1",
            acc(tmp_path),
        )
    finally:
        if old is None:
            os.environ.pop("OPENAB_DSH_GATEWAY_MODE", None)
        else:
            os.environ["OPENAB_DSH_GATEWAY_MODE"] = old

    assert st == "ok" and md == "已在后台执行并升级完成。" and rounds == 1
    assert len(calls) == 3 and "严禁输出 bash/shell 代码块" in calls[1][0]


def test_fake_tool_refusal_catches_dsh_backtick_zero():
    msg = "当前 DSH 本地工具通道本轮配额已耗尽（剩余 `0` 次调用），未能直接拉取本地内核仓库的源码行号。"
    assert files.is_fake_tool_refusal(msg, "结合源码帮我讲解 dma-heap")
def test_fake_tool_refusal_catches_budget_and_reply_one_char_synonyms():
    assert files.is_fake_tool_refusal(
        "由于本轮工具预算刚好在读取完 slackapi.py 后耗尽，下一轮您只需回复任意一个字（如「发」），首轮即可完成附件推送。",
        "你倒是发给我啊！！！干嘛呢",
    )
    assert files.is_fake_tool_refusal(
        "由于本轮对话轮次的底层工具调用预算已耗尽，无法在本回合直接触发上传，请直接回复一个字「传」。",
        "把该 3D HTML 文件上传到当前 Slack 线程附件",
    )
    assert files.is_fake_tool_refusal(
        "由于本回合单轮执行预算已用尽，下一轮只需直接回复「上传」即可。",
        "上传",
    )
    assert not files.is_fake_tool_refusal(
        "本阶段多步操作已暂收口，请直接根据已有回显总结当前已完成工作与发现，并提示用户回复「继续」即可自动接续执行剩余部分。",
        "继续",
    )


def test_upload_tool_parses_executes_and_respects_deny_globs(tmp_path):
    html = tmp_path / "dma_heap_3d_human_centric_v2.html"
    html.write_text("<html><body>3d</body></html>", encoding="utf-8")
    tok_file = tmp_path / "bot.token"
    tok_file.write_text("xoxb-secret", encoding="utf-8")

    local_acc = files.Access({
        **files.DEFAULTS,
        "allow_roots": [str(tmp_path)],
        "deny_globs": files.DEFAULT_DENY,
        "base": str(tmp_path),
    })

    cmds = files.tool_calls(f"```tool\nUPLOAD {html}\n```")
    assert cmds == [f"UPLOAD {html}"]

    uploaded = []

    def fake_upload(path, title=""):
        uploaded.append((path, title))
        return {"ok": True, "permalink": "https://example.slack.com/files/U1/F1/demo.html"}

    replies = iter([
        f"```tool\nUPLOAD {tok_file}\nUPLOAD {html}\n```",
        "已完成附件上传。",
    ])
    prompts = []

    def ask(p, url):
        prompts.append(p)
        return "ok", next(replies), "https://example.com/c1"

    old = os.environ.get("OPENAB_DSH_GATEWAY_MODE")
    os.environ["OPENAB_DSH_GATEWAY_MODE"] = "0"
    try:
        st, md, conv, rounds, seen = files.agent(
            ask,
            f"请把 {html} 发送到 Slack",
            None,
            local_acc,
            upload_fn=fake_upload,
        )
    finally:
        if old is None:
            os.environ.pop("OPENAB_DSH_GATEWAY_MODE", None)
        else:
            os.environ["OPENAB_DSH_GATEWAY_MODE"] = old

    assert st == "ok" and md == "已完成附件上传。" and rounds == 1
    assert uploaded == [(os.path.realpath(str(html)), "dma_heap_3d_human_centric_v2.html")]
    assert "DENIED" in prompts[1]
    assert "OK uploaded" in prompts[1] and "permalink=https://example.slack.com/files/U1/F1/demo.html" in prompts[1]


def test_slack_image_upload_resolves_vhost_deliverable(tmp_path, monkeypatch):
    import importlib.util

    up_path = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(files.__file__))), "bin", "slack_image_upload.py")
    spec = importlib.util.spec_from_file_location("slack_image_upload_tested", up_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    vhost_ws = tmp_path / "vhost_ws"
    target = vhost_ws / "workspace" / "dma_heap_3d_human_centric_v2.html"
    target.parent.mkdir(parents=True)
    target.write_text("<html>3d</html>", encoding="utf-8")
    monkeypatch.setattr(mod, "_VHOST_WORKSPACE_ROOT", vhost_ws)

    text = "已就绪：`/vhost/workspace/workspace/dma_heap_3d_human_centric_v2.html`"
    matches = [m.group(1) for m in mod._REPORT_FILE_RE.finditer(mod._fence_mask(text))]
    assert matches == ["/vhost/workspace/workspace/dma_heap_3d_human_centric_v2.html"]
    assert mod._resolve_deliverable(matches[0]) == target.resolve()

    seen_uploads = []
    monkeypatch.setattr(mod, "upload_file_to_slack", lambda tok, ch, ts, p, title="": (seen_uploads.append(p) or {"ok": True, "files": [{"permalink": "https://x.slack.com/files/F1"}]}))

    # skip_paths prevents duplicate upload if UPLOAD tool already sent it in the same turn
    unchanged = mod.deliver_reply_files(text, "xoxb-1", "C1", "1.1", skip_paths={os.path.realpath(str(target))})
    assert seen_uploads == []
    assert unchanged == text

    delivered = mod.deliver_reply_files(text, "xoxb-1", "C1", "1.1")
    assert seen_uploads == [target.resolve()]
    assert "https://x.slack.com/files/F1" in delivered


def test_cmd_execution_fixes_20261202(tmp_path, monkeypatch):
    import sys
    from pathlib import Path
    dsh_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "dsh")
    if dsh_dir not in sys.path:
        sys.path.insert(0, dsh_dir)
    import chatgpt_web_dsh_adapter as ad
    import text_chunking as tc
    import gateway as gw_mod

    # 1. DSH-channel refusal & model-config task trigger
    dsh_refusal = "当前会话没有连接到你所描述的 DSH 本机命令执行通道，因此我不能声称已经修改了服务器配置。"
    cfg_task = "帮我将当前bot的所有的chatgpt web模型都设置为 gpt-6 extra high"
    assert files.is_refusal(dsh_refusal)
    assert files.is_fake_tool_refusal(dsh_refusal, cfg_task)
    assert files.is_tool_dodge(dsh_refusal, cfg_task)
    assert files.is_dodge(dsh_refusal)
    assert files.wants_tool(cfg_task)

    # 2. 2>/dev/null in RUN must not trigger RUN_SENSITIVE, while real sensitive paths still block
    assert files.RUN_SENSITIVE.search("cat ~/.ssh/id_rsa")
    assert files.RUN_SENSITIVE.search("ls /dev/sda1")
    assert not files.RUN_SENSITIVE.search("find /tmp -name '*.c' 2>/dev/null | head -n 5")
    assert not files.RUN_DANGER.search("ls -d ~/ai-group-chat 2>/dev/null")
    assert files.RUN_DANGER.search("echo x > /dev/sda")

    # 3. Inline tool`...` normalization preserves line 1 and strips trailing backtick on last line
    src_dir = tmp_path / "linux" / "drivers" / "dma-buf" / "heaps"
    src_dir.mkdir(parents=True)
    target_c = src_dir / "carveout_heap.c"
    target_c.write_text("static int carveout_heap_setup(void) { return 0; }\n", encoding="utf-8")
    target_mk = src_dir.parent / "Makefile"
    target_mk.write_text("obj-y += heaps/\n", encoding="utf-8")

    inline_reply = f"tool`GREP \"carveout_heap_setup\" {src_dir.parent}\nREAD {target_mk}`"
    calls = ad.parse_chatgpt_web_tools(inline_reply, workspace_root=str(tmp_path), run_timeout=180)
    assert len(calls) == 2
    assert calls[0].name == "search" and not calls[0].arguments["glob"].endswith("`/**/*")
    assert calls[1].name == "read_file" and calls[1].arguments["path"] == str(target_mk)

    # 4. Single-file GREP, recursive FIND, and RUN via /bin/bash -c with 180s timeout
    one_grep = ad.parse_chatgpt_web_tools(f"```tool\nGREP carveout_heap_setup {target_c}\n```", workspace_root=str(tmp_path))
    assert one_grep[0].arguments["glob"] == str(target_c)
    find_call = ad.parse_chatgpt_web_tools(f"```tool\nFIND *.c {tmp_path / 'linux'}\n```", workspace_root=str(tmp_path))
    assert find_call[0].arguments["glob"].endswith("/**/*.c")
    run_call = ad.parse_chatgpt_web_tools("```tool\nRUN ls ~/ && echo ok\n```", workspace_root=str(tmp_path), run_timeout=180)
    assert run_call[0].arguments["cmd"] == ["/bin/bash", "-c", "ls ~/ && echo ok"]
    assert run_call[0].arguments["timeout"] == 180

    # 5. Gateway FIND, deep GREP (>200 non-matching files before target), single-file GREP, and subprocess env
    noise_dir = tmp_path / "linux" / "arch" / "x86"
    noise_dir.mkdir(parents=True)
    for i in range(250):
        (noise_dir / f"dummy_{i:03d}.c").write_text("int dummy = 0;\n", encoding="utf-8")
    g = gw_mod.Gateway(tmp_path, tmp_path / "audit.jsonl", allow_sensitive=False, allow_any_command=True)
    rel_linux = "linux"
    listed = g.list_files(f"{rel_linux}/**/*.c", limit=300)
    assert any("carveout_heap.c" in x for x in listed["files"])
    hits = g.search("carveout_heap_setup", glob=f"{rel_linux}/**/*", limit=10)
    assert len(hits["hits"]) == 1 and hits["hits"][0]["path"].endswith("carveout_heap.c")
    rel_c = str(target_c.relative_to(tmp_path))
    single_hits = g.search("carveout_heap_setup", glob=rel_c, limit=10)
    assert len(single_hits["hits"]) == 1
    env = g._subprocess_env()
    assert env.get("HOME") and env.get("LANG")

    # 6. text_chunking avoids recursive re-staging on .overflow_stage files
    stage_dir = tmp_path / ".overflow_stage"
    long_text = "\n".join(f"line_{i}: content_{'x' * 30}" for i in range(120))
    inj1, plans1 = tc.format_tool_reinjection(
        [{"name": "read_file", "ok": True, "http_status": 200, "payload": {"path": "foo.c", "start": 1, "end": 120, "text": long_text, "sha256": "abc"}, "call_id": "c1"}],
        request_id="req1",
        threshold=2000,
        root=stage_dir,
    )
    assert plans1[0].mode == "staged"
    staged_file = Path(plans1[0].stage.path)
    staged_lines = staged_file.read_text(encoding="utf-8").splitlines()
    assert len(staged_lines) > 100
    inj2, plans2 = tc.format_tool_reinjection(
        [{"name": "read_file", "ok": True, "http_status": 200, "payload": {"path": str(staged_file), "start": 1, "end": 120, "text": "\n".join(staged_lines)}, "call_id": "c2"}],
        request_id="req2",
        threshold=2000,
        root=stage_dir,
    )
    assert plans2[0].mode == "inline" and "OVERFLOW_STAGED" not in inj2
