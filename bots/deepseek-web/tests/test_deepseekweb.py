import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "bin"))
import web
import models

HTML = """<p>结论：<strong>可以使用 DeepSeek-R1</strong>，见 <a href="https://chat.deepseek.com/">官网</a>。</p>
<div class="ds-reasoning-content">思考：用户询问模型核心能力，需要先分析系统架构并给出完整推导。</div>
<h2>步骤</h2><ol><li>分析 <code>DOM</code></li><li>锁死 R1 深度思考</li></ol>
<ul><li>优势<ul><li>完整思维链</li></ul></li></ul>
<pre><code class="language-python">print("Hello DeepSeek-R1")</code></pre>
<table><thead><tr><th>模块</th><th>状态</th></tr></thead><tbody><tr><td>R1</td><td>激活</td></tr></tbody></table>
<button>Copy</button>"""


def test_html_to_md_with_thinking():
    md = web.html_to_md(HTML)
    assert "结论：**可以使用 DeepSeek-R1**" in md
    assert "思考：用户询问模型核心能力" in md
    assert "DeepSeek-R1 思考过程" in md  # Zero-filtration: thinking block is explicitly preserved
    assert "## 步骤" in md and "1. 分析 `DOM`" in md
    assert "```\nprint(\"Hello DeepSeek-R1\")\n```" in md
    assert "Copy" not in md


def test_strip_thought_zero_filtration():
    # Zero filtration requirement: strip_thought must be a no-op that returns text unchanged
    thought_sample = "> 💭 **DeepSeek-R1 思考过程**：\n> 这里是长达2000字的深度推理过程...\n\n最终结论如下："
    assert web.strip_thought(thought_sample) == thought_sample


def test_snap_js_no_dom_deletion():
    # Zero filtration requirement: SNAP_JS must not delete any DOM nodes
    assert "junkSelectors" not in web.SNAP_JS
    assert ".remove()" not in web.SNAP_JS


def test_classify():
    assert web.classify({"url": "https://chat.deepseek.com/sign_in", "body": ""}) == "logged_out"
    assert web.classify({"url": "https://chat.deepseek.com/sign_in", "body": "验证码登录 密码登录"}) == "logged_out"
    assert web.classify({"url": "https://chat.deepseek.com/", "body": "challenges.cloudflare.com verify you are human"}) == "captcha"
    assert web.classify({"url": "https://chat.deepseek.com/", "body": "You've reached your R1 limit. 服务器繁忙"}) == "quota"
    assert web.classify({"url": "https://chat.deepseek.com/", "body": "Sign in Log in 登录"}, has_input=False) == "logged_out"
    assert web.classify({"url": "https://chat.deepseek.com/chat/123-abc", "body": "hello", "html": "<p>x</p>"}) == "ok"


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
    base = {"url": "https://chat.deepseek.com/chat/c1", "body": ""}
    snaps = [
        dict(base, count=1, html="", stop=True),
        dict(base, count=2, html="<p>a</p>", stop=True),
        dict(base, count=2, html="<p>ab</p>", stop=False),
    ] + [dict(base, count=2, html="<p>abc</p>", stop=False)] * 5
    st, h, snap = run(snaps, before=1)
    assert st == "ok" and h == "<p>abc</p>" and snap["url"].endswith("/c1")


def test_models_locked_to_r1():
    res = models.select(None, "anything", "high")
    assert res["model"] == "DeepSeek-R1 (深度思考)"
    assert models.match_model("test", []) == "DeepSeek-R1 (深度思考)"
    assert models.top_model([]) == "DeepSeek-R1 (深度思考)"


def test_thinking_mode_strict_check():
    c = web.DeepSeek("dummy")
    assert hasattr(c, "set_thinking_mode")
    assert c.set_thinking_mode(True) == {"found": False}
    # When strict=True, aborts without page
    try:
        c.set_thinking_mode(True, strict=True)
        assert False, "Should have raised RuntimeError"
    except RuntimeError:
        pass


def test_html_to_md_ds_think_content_and_katex():
    sample = (
        '<div class="e1675d8b ds-think-content"><div class="ds-markdown">'
        '<p class="ds-markdown-paragraph">推导根号2无理数</p></div></div>'
        '<div class="ds-markdown ds-assistant-message-main-content">'
        '<p>结果：<span class="katex"><span class="katex-mathml"><math><semantics>'
        '<mrow><msqrt><mn>2</mn></msqrt></mrow>'
        r'<annotation encoding="application/x-tex">\sqrt{2}</annotation>'
        '</semantics></math></span><span class="katex-html" aria-hidden="true"><span>2</span></span></span></p>'
        '</div>'
    )
    md = web.html_to_md(sample)
    assert "DeepSeek-R1 思考过程" in md
    assert "推导根号2无理数" in md
    assert "$\\sqrt{2}$" in md
    assert "2</span>" not in md


def test_snap_js_filters_user_bubble_and_detects_primary_stop():
    assert "d29f3d7d" in web.SNAP_JS
    assert "fbb737a4" in web.SNAP_JS
    assert "ds-button--primary" in web.SNAP_JS
    assert "ds-button--disabled" in web.SNAP_JS


def test_wait_done_ignores_quota_words_in_prompt_and_reply():
    base = {"url": "https://chat.deepseek.com/a/chat/s/abc", "body": "User: rate limit\n服务器繁忙也是正常关键词"}
    snaps = [
        dict(base, count=1, html="<p>关于 rate limit 和服务器繁忙的说明</p>", stop=True),
        dict(base, count=1, html="<p>关于 rate limit 和服务器繁忙的说明</p>", stop=False),
        dict(base, count=1, html="<p>关于 rate limit 和服务器繁忙的说明</p>", stop=False),
        dict(base, count=1, html="<p>关于 rate limit 和服务器繁忙的说明</p>", stop=False),
    ]
    st, h, _ = run(snaps, before=0, prompt="rate limit\n服务器繁忙")
    assert st == "ok" and "rate limit" in h


def test_solve_shumei_captcha_on_page_clicks_and_clears(monkeypatch):
    import json
    import urllib.request

    clicks = []
    moves = []

    class FakeLoc:
        def __init__(self, visible_ref):
            self._vis = visible_ref

        def count(self):
            return 1 if self._vis["open"] else 0

        def nth(self, idx):
            return self

        def is_visible(self):
            return self._vis["open"]

        def bounding_box(self):
            return {"x": 100.0, "y": 200.0, "width": 300.0, "height": 150.0}

        def screenshot(self):
            return b"fake-png-bytes"

    class FakeMouse:
        def __init__(self, vis):
            self._vis = vis

        def move(self, x, y):
            moves.append((round(x, 1), round(y, 1)))

        def click(self, x, y):
            clicks.append((round(x, 1), round(y, 1)))
            self._vis["open"] = False

    class FakePage:
        def __init__(self):
            self._vis = {"open": True}
            self.mouse = FakeMouse(self._vis)

        def locator(self, sel):
            return FakeLoc(self._vis)

        def evaluate(self, script):
            if "naturalWidth" in script:
                return True
            if "innerText" in script and "点击图中" in script:
                return "点击图中最小的红色球体"
            if "请完成真人验证后继续" in script:
                return self._vis["open"]
            return False

    class FakeResp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return json.dumps({"choices": [{"message": {"content": '{"x": 0.5, "y": 0.4}'}}]}).encode("utf-8")

    class FakeOpener:
        def open(self, req, timeout=25):
            return FakeResp()

    monkeypatch.setattr(web, "_load_wb_gateway_cfg", lambda: ("http://127.0.0.1:8046/v1/chat/completions", "sk-test"))
    monkeypatch.setattr(urllib.request, "build_opener", lambda *a, **kw: FakeOpener())
    monkeypatch.setattr(web.time, "sleep", lambda d: None)

    page = FakePage()
    assert web.solve_shumei_captcha_on_page(page, max_attempts=1) is True
    assert moves == [(250.0, 260.0)]
    assert clicks == [(250.0, 260.0)]


def test_auto_login_helpers_and_email_otp_guard(tmp_path):
    import auto_login as al

    class _Loc:
        def __init__(self, vis=False, cnt=0):
            self._vis = vis
            self._cnt = cnt
        @property
        def first(self):
            return self
        def wait_for(self, state="visible", timeout=1000):
            if not self._vis:
                raise RuntimeError("not visible")
        def is_visible(self, timeout=200):
            return self._vis
        def count(self):
            return self._cnt
        def nth(self, idx):
            return self
        def bounding_box(self):
            return {"x": 0, "y": 0, "width": 320, "height": 420}

    class _FakePage:
        def __init__(self, url, body, has_hcaptcha=False, has_email_input=False, has_otp_ctrl=False):
            self.url = url
            self._body = body
            self._hcap = has_hcaptcha
            self._email = has_email_input
            self._otp = has_otp_ctrl
        def inner_text(self, sel="body", timeout=3000):
            return self._body
        def locator(self, sel):
            if "hcaptcha.com" in sel:
                return _Loc(vis=self._hcap, cnt=1 if self._hcap else 0)
            if "发送验证码" in sel or "Send code" in sel or "code" in sel:
                return _Loc(vis=self._otp, cnt=1 if self._otp else 0)
            if "邮箱" in sel or "mail" in sel:
                return _Loc(vis=self._email, cnt=1 if self._email else 0)
            return _Loc(vis=False, cnt=0)

    cn_sms_page = _FakePage("https://chat.deepseek.com/sign_in", "+86 请输入手机号 请输入验证码 发送验证码", has_email_input=False, has_otp_ctrl=True)
    assert al._has_email_otp_ui(cn_sms_page) is False

    pw_only_page = _FakePage("https://chat.deepseek.com/sign_in", "使用 Google 账号登录", has_email_input=True, has_otp_ctrl=False)
    assert al._has_email_otp_ui(pw_only_page) is False

    email_page = _FakePage("https://chat.deepseek.com/sign_in", "请输入邮箱 请输入验证码", has_email_input=True, has_otp_ctrl=True)
    assert al._has_email_otp_ui(email_page) is True

    hcap_page = _FakePage("https://chat.deepseek.com/sign_in", "Sign in", has_hcaptcha=True)
    assert al._detect_challenge(hcap_page) == "hCaptcha"

    long_err = RuntimeError("Timeout 60000ms exceeded.\nCall log:\n - [pid=1][err] ssl_client_socket_impl")
    summary = al._summarize_exc(long_err)
    assert "\n" not in summary and "Timeout 60000ms exceeded" in summary


def test_intl_proxy_filtering_and_cn_domestic_detection():
    import auto_login as al
    import tempfile
    from pathlib import Path
    from unittest import mock

    class _MinPage:
        def __init__(self, body, has_g=False, frames=()):
            self._body = body
            self._has_g = has_g
            self.frames = frames
            self.url = "https://chat.deepseek.com/sign_in"

        def inner_text(self, *_a, **_kw):
            return self._body

        class _L:
            def __init__(self, vis):
                self._vis = vis
            @property
            def first(self):
                return self
            def wait_for(self, **_kw):
                if not self._vis:
                    raise RuntimeError("hidden")
            def count(self):
                return 1 if self._vis else 0

        def locator(self, sel):
            return self._L(self._has_g and "Google" in sel)

    cn_pg = _MinPage("+86 | Send code | Scan with Wechat to login", has_g=False)
    intl_pg = _MinPage("Log in | Log in with Google | Login with Apple", has_g=True)
    assert al._is_cn_domestic_deepseek(cn_pg) is True
    assert al._is_cn_domestic_deepseek(intl_pg) is False

    # Passing :7890 as explicit_proxy must NOT elevate shared rule port ahead of 179xx overseas nodes
    with tempfile.TemporaryDirectory() as td_dir:
        cands = al._collect_proxy_candidates(Path(td_dir), "acct_x", "u@gmail.com", explicit_proxy="http://127.0.0.1:7890")
        urls = [u for u, _ in cands]
        assert "http://127.0.0.1:7890" not in urls[:1] or not any("179" in u for u in urls)
        # No accidental background em_inp.fill during Gmail SSO challenge (static check)
        src = Path(al.__file__).read_text(encoding="utf-8")
        assert "if target_email and not is_gmail and not had_ds_sso_challenge" in src
        assert 'locale="en-US"' in src


def test_probe_rejects_cn_domestic_and_headless_sso_challenge_skips_password():
    import auto_login as al
    import contextlib
    from unittest import mock

    class _Resp:
        def __init__(self, status, body):
            self.status = status
            self._body = body.encode("utf-8")
        def read(self, n=-1):
            return self._body[:n] if n >= 0 else self._body
        def __enter__(self): return self
        def __exit__(self, *a): return False

    class _FakeOpener:
        def open(self, req, timeout=2.0):
            u = getattr(req, "full_url", str(req))
            if "accounts.google.com" in u:
                return _Resp(200, "")
            return _Resp(200, '<html><meta name="region" content="CN"><body>+86 Scan with Wechat</body></html>')

    with mock.patch("urllib.request.build_opener", return_value=_FakeOpener()):
        _, _, g_c, ds_c = al._probe_single_proxy(("http://127.0.0.1:7890", "test"))
    assert g_c == 200
    assert ds_c == 451

    class _FakePage:
        url = "https://chat.deepseek.com/sign_in"
        def is_closed(self): return False
        def goto(self, url, **_kw): self.url = url

    pg = _FakePage()
    class _FakeCtx:
        pages = [pg]
        def add_cookies(self, _c): pass
        def close(self): pass

    class _FakePW:
        def __enter__(self): return self
        def __exit__(self, *a): return False

    pw_calls = []
    with (
        mock.patch.object(al, "load_credentials_for_account", return_value={"email": "u@gmail.com", "raw_email": "u@gmail.com", "password": "pw"}),
        mock.patch.object(al, "_resolve_login_proxies", return_value=[("http://127.0.0.1:17905", "test")]),
        mock.patch.object(al, "_seed_google_cookies_for_deepseek", return_value=[]),
        mock.patch.object(al, "launch_xvfb_or_env", return_value=({"DISPLAY": ":99"}, True, None)),
        mock.patch.object(al, "stop_xvfb"),
        mock.patch.object(al, "build_chrome_context", return_value=_FakeCtx()),
        mock.patch.object(al, "_wait_waf_settle", return_value=(True, "rendered")),
        mock.patch.object(al, "_any_page_ready", return_value=None),
        mock.patch.object(al, "_try_google_sso_flow", return_value=(False, 4, "needs_human_verification: Google SSO 触发 hCaptcha", pg)),
        mock.patch.object(al, "_try_password_login", side_effect=lambda *a, **kw: pw_calls.append(1) or (False, "wrong_password")),
        mock.patch("patchright.sync_api.sync_playwright", return_value=_FakePW()),
    ):
        rc = al.auto_login("acct2", "u@gmail.com", headful=False, wait_manual=False, timeout_sec=10)
    assert rc == 4
    assert pw_calls == []
