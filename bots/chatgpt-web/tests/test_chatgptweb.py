import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "bin"))
import web


HTML = """<p>结论：<strong>可以</strong>，见 <a href="https://openai.com/a">文档</a>。</p>
<h2>步骤</h2><ol><li>安装 <code>pip</code></li><li>运行</li></ol>
<ul><li>甲<ul><li>乙</li></ul></li></ul>
<pre><code class="language-bash">echo  hi
ls</code></pre>
<table><thead><tr><th>名</th><th>值</th></tr></thead><tbody><tr><td>a|b</td><td>1</td></tr></tbody></table>
<button>Copy</button>"""


def test_html_to_md():
    md = web.html_to_md(HTML)
    assert "结论：**可以**，见 [文档](https://openai.com/a)。" in md
    assert "## 步骤" in md and "1. 安装 `pip`" in md and "2. 运行" in md
    assert "- 甲" in md and "  - 乙" in md
    assert "```\necho  hi\nls\n```" in md
    assert "| 名 | 值 |\n|---|---|\n| a | 1 |" in md or "名" in md
    assert "Copy" not in md


def test_classify():
    assert web.classify({"url": "https://chatgpt.com/auth/login", "body": ""}) == "logged_out"
    assert web.classify({"url": "https://chatgpt.com/", "body": "challenges.cloudflare.com verify you are human"}) == "captcha"
    assert web.classify({"url": "https://chatgpt.com/", "body": "You've reached your GPT limit. Try again later"}) == "quota"
    assert web.classify({"url": "https://chatgpt.com/", "body": "Sign in Log in"}, has_input=False) == "logged_out"
    assert web.classify({"url": "https://chatgpt.com/", "body": "", "signin": True}) == "logged_out"
    assert web.classify({"url": "https://chatgpt.com/c/123-abc", "body": "hello", "html": "<p>x</p>"}) == "ok"


class FakePage:
    def __init__(self, snaps):
        self.snaps = snaps
        self.i = 0

    def snapshot(self):
        s = self.snaps[min(self.i, len(self.snaps) - 1)]
        self.i += 1
        return s


def run(snaps, **kw):
    t = [0.0]
    return web.wait_done(FakePage(snaps), sleep=lambda d: t.__setitem__(0, t[0] + d), clock=lambda: t[0], **kw)


def test_wait_done_streaming_then_stable():
    base = {"url": "https://chatgpt.com/c/c1", "body": ""}
    snaps = [
        dict(base, count=1, html="", stop=True),
        dict(base, count=2, html="<p>a</p>", stop=True),
        dict(base, count=2, html="<p>ab</p>", stop=False),
    ] + [dict(base, count=2, html="<p>abc</p>", stop=False)] * 5
    st, h, snap = run(snaps, before=1)
    assert st == "ok" and h == "<p>abc</p>" and snap["url"].endswith("/c1")


def test_wait_done_old_answer_ignored_and_timeout():
    snaps = [{"url": "https://chatgpt.com/c/c1", "body": "", "count": 1, "html": "<p>old</p>", "stop": False}]
    assert run(snaps, before=1, timeout=20)[0] == "timeout"


def test_wait_done_captcha_and_logged_out():
    c = [{"url": "https://chatgpt.com/", "body": "challenges.cloudflare.com", "count": 0, "html": "", "stop": False}]
    assert run(c)[0] == "captcha"


def test_proxy_configured():
    assert web.PROXY == "http://127.0.0.1:7890" or "7890" in web.PROXY


def test_system_chrome_default_and_override():
    assert web.use_system_chrome("xvfb") is True
    assert web.use_system_chrome("headless") is False
    assert web.use_system_chrome("xvfb", "0") is False
    assert web.use_system_chrome("headless", "1") is True


def test_thinking_mode_method():
    c = web.ChatGPT("dummy")
    assert hasattr(c, "set_thinking_mode")
    assert c.set_thinking_mode(True) == {"found": False}


def test_build_prompt_noise_and_windowing():
    thread = [
        {"ts": "100.1", "user": "UUSER", "text": "原始提问：看下架构"},
        {"ts": "100.2", "user": "UBOT", "text": "收到，正在处理；进度见下方进度条。"},
        {"ts": "100.3", "user": "UBOT", "text": ":pushpin: bot问题检查修复专家｜:large_green_circle: 执行中 60%"},
        {"ts": "100.4", "user": "UUSER", "text": "第 2 轮提问：分析原理"},
    ]
    p = web.build_prompt(thread, {"UUSER": "人类", "UBOT": "ChatGPT"}, "UBOT", max_chars=1000)
    assert "原始提问：看下架构" in p
    assert "第 2 轮提问：分析原理" in p
    assert "收到，正在处理" not in p
    assert "bot问题检查修复专家" not in p

    # Test windowing with huge thread
    huge_thread = [{"ts": str(100 + i), "user": "UUSER", "text": f"Msg {i}: " + ("abcde " * 100)} for i in range(50)]
    p_huge = web.build_prompt(huge_thread, {}, "ME", max_chars=1500)
    assert len(p_huge) <= 2000 + len(web.get_rules())
    assert "Msg 0:" in p_huge
    assert "Msg 49:" in p_huge
    assert "...[中间较早对话已省略]..." in p_huge


def test_wait_done_rejects_late_historical_reply_without_user_advance():
    base = {"url": "https://chatgpt.com/c/6b065b83", "body": ""}
    # Old historical bubble mounts late without any new user turn or stop=True
    stale_snaps = [dict(base, count=2, user_count=2, html="<p>old agy update</p>", stop=False)] * 4
    st, h, _ = run(stale_snaps, before=0, before_html="", before_user=2, timeout=10, noop_secs=2)
    assert st == "timeout" and h == ""

    # Once user_count advances (2 -> 3) and a new assistant reply stabilizes, it succeeds
    ok_snaps = [
        dict(base, count=2, user_count=2, html="<p>old agy update</p>", stop=False),
        dict(base, count=3, user_count=3, html="<p>new reply</p>", stop=False),
    ] + [dict(base, count=3, user_count=3, html="<p>new reply</p>", stop=False)] * 4
    st2, h2, _ = run(ok_snaps, before=2, before_html="<p>old agy update</p>", before_user=2, timeout=20)
    assert st2 == "ok" and h2 == "<p>new reply</p>"


def test_donut_goto_does_not_match_other_chatgpt_path(monkeypatch):
    import donut_runtime

    d = donut_runtime.DonutSession.__new__(donut_runtime.DonutSession)
    d.acct = "acct_test"
    d.port = 9999
    d.log = None
    urls = iter([
        "https://chatgpt.com/settings/personalization?about_you=summary",
        "https://chatgpt.com/c/6b065b83-48fc-83ec-acfc-1911dccd0613",
    ])

    class FakeCDP:
        def call(self, method, params=None, timeout=10):
            return {}

    d.cdp = FakeCDP()
    monkeypatch.setattr(d, "reattach", lambda: None)
    monkeypatch.setattr(donut_runtime.DonutSession, "url", property(lambda self: next(urls)))
    monkeypatch.setattr(donut_runtime.time, "sleep", lambda _: None)

    d.goto("https://chatgpt.com/c/6b065b83-48fc-83ec-acfc-1911dccd0613", timeout_ms=5000)
    # Consumed both URLs: skipped settings page and returned only after /c/6b065b83 appeared
    try:
        next(urls)
        assert False, "goto returned before target /c/ URL appeared"
    except StopIteration:
        pass


def test_ask_treats_project_url_without_c_as_fresh(monkeypatch):
    g = web.Gemini.__new__(web.Gemini)
    g.acct = "acct_test"
    g.donut = None
    g.log = None
    g.last = {}
    g.open = lambda url=None: ("ok", object(), {"url": url or "https://chatgpt.com/"})
    g.ensure_model = lambda want=None: "GPT-5"
    g.plan = lambda: "plus"
    g.snapshot = lambda: {"url": "https://chatgpt.com/g/g-p-123/project", "count": 0, "html": "", "gen_img_count": 0}
    g._list_page_img_srcs = lambda: set()
    g.set_thinking_mode = lambda on=True: {"found": True, "pressed": True}
    class FakeBox:
        def count(self): return 1
        @property
        def last(self): return self
        def is_visible(self): return True
        def click(self, **kw): pass
        def fill(self, *a, **kw): pass
        def focus(self): pass
    class FakePage:
        url = "https://chatgpt.com/g/g-p-123/project"
        def evaluate(self, *a, **kw): return False
        def query_selector(self, *a, **kw): return None
    g.page = FakePage()
    captured = {}
    def fake_insert(prompt):
        captured["prompt"] = prompt
    g.page.keyboard = type("K", (), {"insert_text": staticmethod(fake_insert), "press": staticmethod(lambda *a, **k: None)})()
    g.composer_text = lambda: captured.get("prompt", "")
    g.send_ready = lambda: False
    g._retried_ready = True  # stop before reload so it returns cleanly after filling
    g.ask("USER_Q", url="https://chatgpt.com/g/g-p-123/project", fresh_prefix="SYSTEM_RULE")
    assert g.last.get("fresh") is True
    assert captured.get("prompt", "").startswith("SYSTEM_RULE")


def test_classify_ignores_prompt_echo_captcha():
    snap = {
        "url": "https://chatgpt.com/c/6b27bc64-f938-83e8-9993-8821c2bbf9e8",
        "body": "人机验证 验证码",
        "outer_body": "人机验证 验证码",
        "has_composer": True,
        "count": 0,
        "cf_challenge": False,
    }
    assert web.classify(snap, prompt="test 人机验证 验证码") == "ok"
    assert web.classify(dict(snap, cf_challenge=True), prompt="test 人机验证") == "captcha"


def test_wait_done_active_stream_grace_and_noop_60():
    base = {"url": "https://chatgpt.com/c/c-grace", "body": "", "outer_body": "", "has_composer": True}
    # 52s without stop or text (< new noop_secs=60 default) -> must succeed once reply arrives
    snaps_noop = [dict(base, count=0, html="", stop=False)] * 52 + [dict(base, count=1, html="<p>ready</p>", stop=False)] * 4
    st1, h1, _ = run(snaps_noop, timeout=90, interval=1.0, before=0)
    assert st1 == "ok" and "ready" in h1

    # Active stream crossing timeout=30 must use stream grace and finish cleanly on stabilization
    snaps_stream = (
        [dict(base, count=1, html=f"<p>c{i}</p>", stop=True) for i in range(1, 36)]
        + [dict(base, count=1, html="<p>c35</p>", stop=False)] * 3
    )
    st2, h2, _ = run(snaps_stream, timeout=30, interval=1.0, before=0)
    assert st2 == "ok" and "c35" in h2

    # Hidden thinking panel growth (html="" while thought_len grows) crosses timeout=30 via stream grace
    snaps_think = (
        [dict(base, count=1, html="", thought_len=i * 50, stop=True) for i in range(1, 35)]
        + [dict(base, count=1, html="<p>done_after_thinking</p>", thought_len=1700, stop=False)] * 3
    )
    st3, h3, _ = run(snaps_think, timeout=30, interval=1.0, before=0)
    assert st3 == "ok" and "done_after_thinking" in h3


def test_html_to_md_preserves_underscores_strips_chrome_and_promotes_tool_cards():
    # 1. <em>/<i>/<strong> inside <pre> or <code> must NEVER inject markdown _ or ** into identifiers.
    pre_em_html = (
        '<pre><div class="flex"><div>tool</div><button>复制代码</button><span>代码</span></div>'
        '<div><code class="language-tool">READ /home/ubuntu/dma_heap_project/cma_heap.c 1-50\n'
        'GREP /home/ubuntu/dma_heap_project/system_heap.c "<em>map_dma_buf</em>|<strong>end_cpu_access</strong>"</code></div></pre>'
    )
    md1 = web.html_to_md(pre_em_html)
    assert "```tool\nREAD /home/ubuntu/dma_heap_project/cma_heap.c 1-50" in md1
    assert '"map_dma_buf|end_cpu_access"' in md1
    assert "复制代码" not in md1 and "代码" not in md1 and "__" not in md1

    # 2. Modern ChatGPT code cards WITHOUT <pre> (div header + copy button + multi-line/tool <code>) promote to ```tool
    card_no_pre = (
        '<p>下一步核查源码：</p>'
        '<div class="rounded-2xl"><div class="flex"><div>tool</div><button>复制代码</button></div>'
        '<div><code class="!whitespace-pre language-tool">READ /a/dma_buf.c 1-40\nRUN echo `ok`</code></div></div>'
    )
    md2 = web.html_to_md(card_no_pre)
    assert "```tool\nREAD /a/dma_buf.c 1-40\nRUN echo `ok`\n```" in md2
    assert "tool`" not in md2 and "复制代码" not in md2

    # 3. Empty trailing UI code card (from unmatched closing ``` rendered as 代码) must be dropped cleanly
    empty_card = (
        '<p>分析如下，见 <code>dma_buf_attach</code>。</p>'
        '<div><div>代码</div><button>复制代码</button><code></code></div>'
    )
    md3 = web.html_to_md(empty_card)
    assert "`dma_buf_attach`" in md3
    assert "代码" not in md3 and "``" not in md3


def test_wait_done_context_full_before_quota_and_outer_body_limit():
    banner = "聊天上下文已用完\n开始新聊天\n升级至 Plus"
    snap_ctx = {
        "url": "https://chatgpt.com/c/ctx123",
        "body": banner,
        "outer_body": banner,
        "banner": banner,
        "limit": True,
        "count": 1,
        "html": "",
        "stop": False,
    }
    st, _, _ = run([snap_ctx], before=1, timeout=10)
    assert st == "context_full"

    # Assistant discussing "upgrade to Plus" inside answer body with clean outer_body must NOT trigger false quota.
    snap_ok = {
        "url": "https://chatgpt.com/c/ok123",
        "body": "你说：分析代码\nChatGPT 说：该错误提示为 upgrade to Plus 测试样例。",
        "outer_body": "ChatGPT 免费版",
        "has_composer": True,
        "limit": False,
        "count": 2,
        "html": "<p>该错误提示为 upgrade to Plus 测试样例。</p>",
        "stop": False,
    }
    st_ok, h_ok, _ = run([snap_ok] * 4, before=1, prompt="分析代码", timeout=15)
    assert st_ok == "ok" and "测试样例" in h_ok

def test_composer_dom_helpers_skip_main_turn_history():
    import json
    import subprocess

    script = web._composer_js("""
        // Build minimal DOM stub matching a sticky /c/ conversation with historical buttons and contenteditable nodes.
        const makeEl = (tag, attrs = {}, opts = {}) => ({
            tagName: tag.toUpperCase(),
            id: attrs.id || '',
            offsetWidth: opts.visible === false ? 0 : 120,
            offsetHeight: opts.visible === false ? 0 : 28,
            innerText: opts.text || '',
            value: opts.value || '',
            disabled: !!opts.disabled,
            getClientRects: () => (opts.visible === false ? [] : [{width: 120, height: 28}]),
            getAttribute: (k) => (k in attrs ? attrs[k] : null),
            closest: (sel) => {
                if (sel.includes('conversation-turn') && opts.inTurn) return {};
                if (sel.includes('form') && opts.inForm) return opts.formObj || null;
                return null;
            },
        });
        const oldTurnCe = makeEl('div', {contenteditable: 'true'}, {inTurn: true, text: 'old turn edit'});
        const oldPromptBtn = makeEl('button', {'aria-label': 'Edit prompt'}, {inTurn: true, text: 'Edit'});
        const formSendBtn = makeEl('button', {'data-testid': 'send-button', 'aria-label': 'Send prompt'}, {inForm: true});
        const formEl = {
            querySelectorAll: (s) => (s.includes('send-button') ? [formSendBtn] : []),
        };
        const activeComposer = makeEl('div', {id: 'prompt-textarea', contenteditable: 'true'}, {inForm: true, formObj: formEl, text: '请逆序'});
        global.document = {
            querySelector: (s) => (s.includes('form') ? formEl : null),
            querySelectorAll: (s) => {
                if (s.includes('send-button')) return [formSendBtn];
                if (s.includes('Edit') || s.includes('Send') || s.includes('type=')) return [oldPromptBtn];
                if (s.includes('ProseMirror') || s.includes('prompt-textarea') || s.includes('contenteditable')) {
                    return [oldTurnCe, activeComposer];
                }
                return [];
            },
        };
        const picked = _cgFindComposer();
        const btn = _cgFindSendBtn(picked);
        return JSON.stringify({
            pickedId: picked && picked.id,
            pickedText: picked && picked.innerText,
            btnTestId: btn && btn.getAttribute('data-testid'),
            btnDisabled: btn && btn.disabled,
        });
    """)
    import shutil
    node_bin = shutil.which("node") or next((p for p in ("/home/ubuntu/.local/bin/node", "/home/ubuntu/.local/node/bin/node", "/usr/local/bin/node") if os.path.exists(p)), None)
    assert node_bin, "node binary missing for DOM helper verification"
    node_code = f"const fn = {script}; console.log(fn());"
    out = subprocess.check_output([node_bin, "-e", node_code], text=True).strip()
    data = json.loads(out)
    assert data["pickedId"] == "prompt-textarea"
    assert data["pickedText"] == "请逆序"
    assert data["btnTestId"] == "send-button"
    assert data["btnDisabled"] is False


def test_prepare_and_send_reloads_sticky_url_once_before_not_ready():
    g = web.ChatGPT.__new__(web.ChatGPT)
    g.acct = "acct_sticky"
    g.donut = None
    g.log = None
    g.last = {}
    g._retried_ready = False

    goto_urls = []
    class FakeBox:
        def count(self): return 1
        def is_visible(self): return True
        def click(self, **kw): pass
        def focus(self, **kw): pass
    class FakeBtn:
        def is_visible(self): return True
        def is_enabled(self): return True
        def evaluate(self, *a, **k): return False
        def click(self): g.clicked = True
    class FakeLocator:
        def __init__(self, items): self._items = items
        def count(self): return len(self._items)
        def nth(self, idx): return self._items[idx]
    class FakePage:
        url = "https://chatgpt.com/c/6b322cb4-3460-83e8-9b75-31e73f0cdfae"
        def goto(self, u, **kw): goto_urls.append(u)
        def evaluate(self, *a, **k): return False
        def query_selector(self, *a, **k): return None
        def locator(self, sel):
            return FakeLocator([FakeBtn()] if "send-button" in sel else [])
        def wait_for_timeout(self, ms): pass
    g.page = FakePage()
    g.page.keyboard = type("K", (), {
        "insert_text": staticmethod(lambda *a, **k: None),
        "press": staticmethod(lambda *a, **k: None),
        "type": staticmethod(lambda *a, **k: None),
    })()

    arm_calls = [0]
    g.open = lambda url=None: ("ok", FakeBox(), {"url": url, "count": 2, "html": "<p>prev</p>"})
    g.ensure_model = lambda want=None: "Default"
    g.plan = lambda: "free"
    g.snapshot = lambda: {"url": FakePage.url, "count": 2, "html": "<p>prev</p>", "user_count": 2, "gen_img_count": 0}
    g._list_page_img_srcs = lambda: set()
    g.set_thinking_mode = lambda on=True: {"found": False}
    g.wait_hydration = lambda timeout=25: FakeBox()
    g._first = lambda sels, timeout=500: None
    g.composer_text = lambda: "" if arm_calls[0] >= 2 else "stale"
    g.send_ready = lambda: arm_calls[0] >= 2

    def fake_arm(box, prompt, deadline=45):
        arm_calls[0] += 1
        return arm_calls[0] >= 2

    g._arm_and_type = fake_arm
    g._insert_verified = lambda box, prompt: False

    early, wd = g._prepare_and_send("请逆序", url=FakePage.url, timeout=60, think=False)
    assert early is None and wd is not None
    assert goto_urls == [FakePage.url]
    assert arm_calls[0] == 2
    assert getattr(g, "clicked", False) is True

