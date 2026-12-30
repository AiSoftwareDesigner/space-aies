import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "bin"))
import web


HTML = """<p>结论：<strong>可以</strong>，见 <a href="https://x.io/a">文档</a>。</p>
<h2>步骤</h2><ol><li>安装 <code>pip</code></li><li>运行</li></ol>
<ul><li>甲<ul><li>乙</li></ul></li></ul>
<pre><code class="language-bash">echo  hi
ls</code></pre>
<table><thead><tr><th>名</th><th>值</th></tr></thead><tbody><tr><td>a|b</td><td>1</td></tr></tbody></table>
<button>Copy</button>"""


def test_html_to_md():
    md = web.html_to_md(HTML)
    assert "结论：**可以**，见 [文档](https://x.io/a)。" in md
    assert "## 步骤" in md and "1. 安装 `pip`" in md and "2. 运行" in md
    assert "- 甲" in md and "  - 乙" in md
    assert "```\necho  hi\nls\n```" in md
    assert "| 名 | 值 |\n|---|---|\n| a\\|b | 1 |" in md
    assert "Copy" not in md


def test_md_through_slack_format():
    import slack_format as F
    out = F.normalize(web.html_to_md("<h1>大标题</h1><p><strong>粗</strong> 文</p>"))
    assert "大标题" in out and ("*粗*" in out or "**粗**" in out)


def test_classify():
    assert web.classify({"url": "https://accounts.google.com/v3/signin", "body": ""}) == "logged_out"
    assert web.classify({"url": "https://www.google.com/sorry/index", "body": ""}) == "captcha"
    assert web.classify({"url": "https://gemini.google.com/app", "body": "You've reached your limit. Try again later"}) == "quota"
    assert web.classify({"url": "https://gemini.google.com/app", "body": "Sign in 登录"}, has_input=False) == "logged_out"
    assert web.classify({"url": "https://gemini.google.com/app", "body": "", "signin": True}) == "logged_out"
    assert web.classify({"url": "https://gemini.google.com/app", "body": "Gemini"}, has_input=False) == "error"
    assert web.classify({"url": "https://gemini.google.com/app/abc", "body": "hello", "html": "<p>x</p>"}) == "ok"


class FakePage:
    def __init__(self, snaps): self.snaps = snaps; self.i = 0
    def snapshot(self):
        s = self.snaps[min(self.i, len(self.snaps) - 1)]; self.i += 1; return s


def run(snaps, **kw):
    t = [0.0]
    return web.wait_done(FakePage(snaps), sleep=lambda d: t.__setitem__(0, t[0] + d), clock=lambda: t[0], **kw)


def test_wait_done_streaming_then_stable():
    base = {"url": "https://gemini.google.com/app/c1", "body": ""}
    snaps = [dict(base, count=1, html="", stop=True), dict(base, count=2, html="<p>a</p>", stop=True),
             dict(base, count=2, html="<p>ab</p>", stop=False)] + [dict(base, count=2, html="<p>abc</p>", stop=False)] * 5
    st, h, snap = run(snaps, before=1)
    assert st == "ok" and h == "<p>abc</p>" and snap["url"].endswith("/c1")


def test_wait_done_old_answer_ignored_and_timeout():
    snaps = [{"url": "https://gemini.google.com/app/c1", "body": "", "count": 1, "html": "<p>old</p>", "stop": False}]
    assert run(snaps, before=1, timeout=20)[0] == "timeout"


def test_wait_done_partial_and_captcha():
    s = [{"url": "https://gemini.google.com/app", "body": "", "count": 1, "html": "<p>x</p>", "stop": True}]
    assert run(s, before=0, timeout=10)[0] == "partial"
    c = [{"url": "https://www.google.com/sorry/x", "body": "", "count": 0, "html": "", "stop": False}]
    assert run(c)[0] == "captcha"


def test_build_prompt():
    thread = [{"user": "UMIA", "ts": "1.0", "text": "背景 <https://a.b|链接>"},
              {"user": "UBOT", "ts": "2.0", "text": "旧答"},
              {"user": "UMIA", "ts": "3.0", "text": "<@UBOT> 总结一下"}]
    p = web.build_prompt(thread, {"UMIA": "Mia", "UBOT": "Gemini"}, "UBOT")
    assert p.startswith("（团队约定") and "Mia: 背景 链接 (https://a.b)" in p and "旧答" not in p
    assert p.endswith("Mia 问你：@Gemini 总结一下")
    p2 = web.build_prompt(thread, {"UMIA": "Mia"}, "UBOT", since="2.0")
    assert "团队约定" not in p2 and "背景" not in p2 and "总结一下" in p2


def test_notice_texts_chinese_and_have_acct():
    for k in ("logged_out", "captcha", "unsupported"):
        assert "{acct}" in web.NOTICE[k]


def test_limit_detection_precise():
    side = "Gemini\nĐã đạt giới hạn sử dụng ý tưởng\nusage limit chat\nBạn đã nói "
    # limit words only in the sidebar / the echoed prompt / while generating -> not a limit
    assert web.limit_kind({"body": side + "hỏi về usage limit và 稍后再试\n\nhỏi về usage limit và 稍后再试\nArgon\nTrung bình"},
                          "hỏi về usage limit và 稍后再试") is None
    assert web.limit_kind({"body": "Bạn đã nói x\nYou've reached your limit. Try again later", "stop": True}) is None
    assert web.limit_kind({"body": "Bạn đã nói hi\n\nhi\nArgon\nTrung bình\nGemini là một AI và có thể mắc sai sót."}, "hi") is None
    # real banners
    assert web.limit_kind({"body": "You said hi\nYou've reached your limit. Try again later"}, "hi") == "quota"
    assert web.limit_kind({"body": "Bạn đã nói hi\nBạn đã đạt đến giới hạn sử dụng. Hạn mức sẽ đặt lại lúc 18:00"}, "hi") == "quota"
    assert web.limit_kind({"body": "Bạn đã nói hi\nBạn đã đạt giới hạn cho mô hình 4 Argon. Hãy thử 3.1 Pro"}, "hi") == "model_limit"
    assert web.limit_kind({"body": "You said hi\nYou've reached your limit for 4 Argon until 6 PM"}, "hi") == "model_limit"


def test_fallback_model():
    import models as M
    opts = ["3.5 Flash-Lite", "3.8 Flash", "3.1 Pro", "4 Argon"]
    assert M.fallback_model("4 Argon", opts) == "3.1 Pro"
    assert M.fallback_model("3.1 Pro", opts) is None   # only steps down to a Pro-class model


def test_answer_discussing_limits_is_ok():
    html = "<p>配额 (Quota)：资源额度。</p><p>usage limit：使用限制。</p><p>稍后再试 (Try again later)：触发限制时的提示。</p>"
    body = "Bạn đã nói 请解释 配额 usage limit\n\nGemini đã nói\n\n配额 usage limit 稍后再试 Try again later"
    assert web.limit_kind({"body": body, "html": html, "count": 1}, "请解释 配额 usage limit") is None
    assert web.limit_kind({"body": "x", "html": "<p>You've reached your limit for 4 Argon. Try again at 6 PM.</p>"}) == "model_limit"


def test_current_reply_drops_reformatted_identical_md_without_new_node():
    pre = "<p>这是上一轮已经发过的回答。</p>"
    same_md_diff_attr = "<p class=\"ng-star-inserted\">这是上一轮已经发过的回答。</p>"
    # Same count -> DOM attribute jitter on the same node must be treated as timeout, not ok
    assert web.current_reply(pre, "ok", same_md_diff_attr, pre_count=3, count=3) == ("timeout", "")
    # New node created -> identical reply text is preserved
    assert web.current_reply(pre, "ok", same_md_diff_attr, pre_count=3, count=4) == ("ok", same_md_diff_attr)


def test_wait_done_early_timeout_after_stop_disappears():
    base = {"url": "https://gemini.google.com/app/c1", "body": "", "count": 3}
    snaps = [
        dict(base, html="<p>old</p>", stop=True),
        dict(base, html="<p>old</p>", stop=False),
    ] + [dict(base, html="<p>old</p>", stop=False)] * 100
    t_clock = [0.0]
    st, h, _ = web.wait_done(
        FakePage(snaps),
        timeout=600,
        interval=1.5,
        before=3,
        pre_html="<p>old</p>",
        sleep=lambda d: t_clock.__setitem__(0, t_clock[0] + d),
        clock=lambda: t_clock[0],
        idle_after_stop=45,
        no_start_grace=90,
    )
    assert st == "timeout" and h == ""
    assert t_clock[0] < 60, f"expected early timeout well below 600s, got {t_clock[0]}"


def test_notice_returns_posted_flag_under_cooldown(monkeypatch):
    import relay
    posted = []
    store = {}
    monkeypatch.setattr(relay, "jload", lambda name: dict(store))
    monkeypatch.setattr(relay, "jsave", lambda name, data: store.update(data))
    monkeypatch.setattr(relay, "post", lambda bot, ch, ts, text: posted.append(text))
    assert relay.notice("bot", "C1", "100.0", "unrelated", "acct12") is True
    assert relay.notice("bot", "C1", "100.0", "unrelated", "acct12") is False
    assert len(posted) == 1


def test_donut_goto_waits_for_app_path():
    import donut_runtime as dr
    s = dr.DonutSession.__new__(dr.DonutSession)
    s.port = 9999
    s.log = None
    calls = []
    urls = iter(["https://gemini.google.com/u/0/", "https://gemini.google.com/u/0/", "https://gemini.google.com/app"])
    s.cdp = type("FakeCDP", (), {"call": lambda self, m, p=None, timeout=10: calls.append((m, p))})()
    s.reattach = lambda: None
    type(s).url = property(lambda self: next(urls, "https://gemini.google.com/app"))
    s.goto("https://gemini.google.com/app", timeout_ms=5000)
    assert any(m == "Page.navigate" for m, _ in calls)
    # After 2 landing URLs, must not exit until /app was observed
    assert next(urls, "done") == "done"


def test_open_donut_returns_none_box_when_hydration_fails():
    g = web.Gemini.__new__(web.Gemini)
    g.acct = "acct1"
    g.log = None
    g.donut = type("FakeDonut", (), {"url": "https://gemini.google.com/", "goto": lambda *a, **kw: None, "click_ax": lambda *a, **kw: False})()
    g.wait_hydration = lambda timeout=25: None
    g.snapshot = lambda: {"url": "https://gemini.google.com/", "body": "Gemini 目前不支持你所在的地区", "signin": False}
    st, box, _ = g._open_donut(None)
    assert st == "error" and box is None


def test_wait_done_stream_grace_and_stop_no_text_grace():
    base = {"url": "https://gemini.google.com/app/c1", "body": ""}
    # wait_done sleeps max(interval, 3.0s) whenever stop=True:
    # 13 ticks * 3s = 39s stop-stuck thinking (> old 28s abort)
    # + 11 ticks * 3s = 33s active streaming (reaches 72s > timeout=60s)
    # + 3 stable polls -> ok
    snaps = (
        [dict(base, count=1, html="", stop=True)] * 13
        + [dict(base, count=2, html=f"<p>part{i}</p>", stop=True) for i in range(1, 12)]
        + [dict(base, count=2, html="<p>part11</p>", stop=False)] * 3
    )
    t_clock = [0.0]
    st, h, _ = web.wait_done(
        FakePage(snaps),
        timeout=60,
        interval=1.0,
        before=1,
        prompt="长提示词测试 " * 80,
        sleep=lambda d: t_clock.__setitem__(0, t_clock[0] + d),
        clock=lambda: t_clock[0],
    )
    assert st == "ok" and "part11" in h
    assert t_clock[0] >= 70.0

    # Growing thought_len (hidden CoT panel) with empty html resets stop_no_text_since and triggers active_stream_ok past timeout
    snaps_cot = (
        [dict(base, count=1, html="", thought_len=i * 60, stop=True) for i in range(1, 25)]
        + [dict(base, count=2, html="<p>final_after_cot</p>", thought_len=1500, stop=False)] * 3
    )
    t_cot = [0.0]
    st_cot, h_cot, _ = web.wait_done(
        FakePage(snaps_cot),
        timeout=60,
        interval=1.0,
        before=1,
        stop_no_text_grace=20,
        sleep=lambda d: t_cot.__setitem__(0, t_cot[0] + d),
        clock=lambda: t_cot[0],
    )
    assert st_cot == "ok" and "final_after_cot" in h_cot
    assert t_cot[0] >= 70.0
