"""Regression tests for the 2026-11-01 「地区/代理被拒」 false alarm.

Root cause: `wait_hydration` timeout -> classify(has_input=False) -> "unsupported",
which (a) told the user the dedicated proxy was down and (b) pushed a healthy
account into a 6h `invalid` cooldown in gpool.  Network/page faults must never be
reported as an account or region problem.
"""
import os, sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import web


def test_chrome_error_page_is_network_error_not_unsupported():
    snap = {"url": "chrome-error://chromewebdata/", "body": "", "pagerr": True}
    assert web.classify(snap, has_input=False) == "network_error"
    snap = {"url": "https://chatgpt.com/", "body": "net::ERR_TUNNEL_CONNECTION_FAILED",
            "pagerr": True}
    assert web.classify(snap, has_input=False) == "network_error"


def test_hydration_timeout_with_empty_body_is_network_error():
    # exactly the acct2 state at 2026-11-01 22:07 (compose never mounted, no evidence)
    assert web.classify({"url": "https://chatgpt.com/", "body": ""}, has_input=False) == "network_error"
    assert web.classify({"url": "https://chatgpt.com/", "body": "ChatGPT"}, has_input=False) == "network_error"


def test_real_region_block_still_unsupported():
    body = "ChatGPT is not available in your country"
    assert web.classify({"url": "https://chatgpt.com/", "body": body}, has_input=True) == "unsupported"
    assert web.classify({"url": "https://chatgpt.com/", "body": body}, has_input=False) == "unsupported"


def test_logged_out_still_detected():
    assert web.classify({"url": "https://chatgpt.com/", "body": ""}, has_input=False) != "logged_out"
    assert web.classify({"url": "https://chatgpt.com/", "body": "Sign in Log in"}, has_input=False) == "logged_out"
    assert web.classify({"url": "https://chatgpt.com/", "body": "登录 / 免费注册"}) == "logged_out"


def test_account_switched_banner():
    body = "你说：你好\n\n你的账户已切换。请重新发送消息\n重试"
    assert web.classify({"url": "https://chatgpt.com/c/x", "body": body}, has_input=True) == "switched"
    assert web.classify({"url": "https://chatgpt.com/c/x", "body": "", "switched": True}) == "switched"


def test_ok_is_still_ok():
    assert web.classify({"url": "https://chatgpt.com/c/abc", "body": "你说：hi\nChatGPT 说：hi",
                         "html": "<p>hi</p>"}) == "ok"


def test_notice_covers_all_new_states():
    for k in ("network_error", "switched", "unsupported", "timeout"):
        assert k in web.NOTICE and web.NOTICE[k].strip()
    # the old misleading wording must be gone
    assert "网页不可用（地区/代理被拒）" not in web.NOTICE["unsupported"]
    assert "账号未受影响" in web.NOTICE["network_error"]


def test_page_error_regex():
    for t in ("net::ERR_CONNECTION_RESET", "ERR_PROXY_CONNECTION_FAILED",
              "This site can’t be reached", "无法访问此网站", "ERR_SSL_PROTOCOL_ERROR"):
        assert web.PAGE_ERROR.search(t), t
    assert not web.PAGE_ERROR.search("ChatGPT 说：正常回答")


def test_is_network_error():
    assert web.is_network_error(Exception("net::ERR_CONNECTION_RESET at https://chatgpt.com/"))
    assert web.is_network_error(Exception("SSL_ERROR_SYSCALL in connection"))
    assert not web.is_network_error(Exception("Timeout 30000ms exceeded"))


def test_not_ready_state_plumbing():
    """2026-11-01 acct5：应用壳没就绪（发送按钮一直 disabled），旧代码强拆 disabled 后 click，
    消息进了黑洞、白等 420s。新行为必须返回 not_ready 并换号，且不判账号 invalid。"""
    assert "not_ready" in web.NOTICE
    assert "未就绪" in web.NOTICE["not_ready"] or "没有就绪" in web.NOTICE["not_ready"]
    assert "换号" in web.NOTICE["not_ready"]
    assert web.STATE_ZH["not_ready"] == "页面未就绪"
    # 每个 NOTICE 状态都该有中文短名，否则冷却期提示会把内部状态码甩给用户
    for k in web.NOTICE:
        if k == "no_account":     # 整个池不可用，不走单账号提示
            continue
        assert k in web.STATE_ZH, k


def test_browser_crash_is_not_network_error():
    """TargetClosed / browser closed 是浏览器崩溃（要重建浏览器换号），不能当成线路故障终止级联。"""
    assert not web.is_network_error(Exception("Page.goto: Target page, context or browser has been closed"))
    assert not web.is_network_error(Exception("socket hang up"))
    assert web.is_network_error(Exception("ERR_PROXY_CONNECTION_FAILED"))


def test_gpool_not_ready_is_transient(tmp_path=None):
    import json, tempfile, gpool
    p = tempfile.mktemp(suffix=".json")
    json.dump({"accounts": {}, "assignments": {}, "table": []}, open(p, "w"))
    gpool.record("t", "acctX", "not_ready", path=p)
    rec = json.load(open(p))["accounts"]["acctX"]
    assert rec.get("state") != "invalid"
    assert rec.get("until", 0) == 0
    assert "transient not_ready" in rec["detail"]
    os.unlink(p)


def test_gpool_network_error_is_transient():
    import json, tempfile, gpool
    p = tempfile.mktemp(suffix=".json")
    json.dump({"accounts": {}, "assignments": {}, "table": []}, open(p, "w"))
    gpool.record("t", "acctY", "network_error", path=p)
    rec = json.load(open(p))["accounts"]["acctY"]
    assert rec.get("state") != "invalid" and rec.get("until", 0) == 0
    os.unlink(p)


def test_outer_body_prevents_draft_and_turn_false_captcha():
    # Composer draft or chat turn mentioning 验证码/人机验证 must not false-trigger captcha when outer_body is clean.
    assert web.classify({
        "url": "https://chatgpt.com/",
        "body": "用户讨论：2fa验证码自动刷新",
        "outer_body": "ChatGPT 免费版 升级订阅 我们从哪里开始？",
    }, has_input=True) == "ok"
    # Real Cloudflare / captcha outside turns/composer in outer_body must still trigger captcha.
    assert web.classify({
        "url": "https://chatgpt.com/",
        "body": "Verify you are human",
        "outer_body": "Verify you are human",
    }, has_input=False) == "captcha"
    # Backward compatibility for synthetic dicts without outer_body.
    assert web.classify({"url": "https://chatgpt.com/", "body": "人机验证"}, has_input=True) == "captcha"

def test_context_full_classified_before_quota_and_abandons_sticky_url():
    banner = (
        "聊天上下文已用完\n"
        "开始新聊天，并自动带入本次对话摘要；或升级以在此继续，并让每次聊天拥有更大的上下文容量。\n"
        "新聊天\n升级至 Plus\n思考"
    )
    snap_full = {
        "url": "https://chatgpt.com/c/6b127f6c-db78-83ec-acd2-1f07297dd15e",
        "body": banner,
        "outer_body": banner,
        "limit": True,
    }
    assert web.classify(snap_full, has_input=True) == "context_full"
    # Even on long threads where body/outer_body are truncated before the bottom aside banner, snap["banner"] catches it.
    assert web.classify({
        "url": "https://chatgpt.com/c/6b127f6c-db78-83ec-acd2-1f07297dd15e",
        "body": "ChatGPT 长会话前 4000 字...",
        "outer_body": "ChatGPT 长会话前 4000 字...",
        "banner": banner,
    }, has_input=True) == "context_full"
    assert web.classify({
        "url": "https://chatgpt.com/c/abc",
        "body": "You\x27ve reached the maximum length for this conversation. Upgrade to Plus",
        "outer_body": "You\x27ve reached the maximum length for this conversation. Upgrade to Plus",
        "limit": True,
    }, has_input=False) == "context_full"
    # Echoing the phrase inside a turn/draft must not trigger context_full when outer_body is clean.
    assert web.classify({
        "url": "https://chatgpt.com/c/abc",
        "body": "ChatGPT 说：页面提示 聊天上下文已用完",
        "outer_body": "ChatGPT",
    }, has_input=True) == "ok"

    # _prepare_and_send must abandon a context_full sticky URL, switch to open(None), set fresh=True,
    # apply fresh_prefix, and never re-navigate back to the abandoned sticky URL.
    class _FakeBtn:
        def is_visible(self): return True
        def is_enabled(self): return True
        def click(self, **_kw): pass

    class _FakeLocator:
        def count(self): return 1
        def nth(self, _idx): return _FakeBtn()

    class _FakePage:
        def __init__(self):
            self.url = "https://chatgpt.com/c/6b127f6c-db78-83ec-acd2-1f07297dd15e"
        def evaluate(self, _js):
            return False
        def locator(self, _sel):
            return _FakeLocator()

    class _FakeBox:
        def count(self): return 1
        @property
        def last(self): return self
        def is_visible(self): return True
        def click(self, **_kw): pass

    drv = web.ChatGPT.__new__(web.ChatGPT)
    drv.log = None
    drv.page = _FakePage()
    drv.last = {}
    opened = []
    sent_prompts = []

    def fake_open(u=None):
        opened.append(u)
        if u:
            drv.page.url = u
            return "context_full", _FakeBox(), snap_full
        drv.page.url = "https://chatgpt.com/c/99999999-1111-2222-3333-444444444444"
        return "ok", _FakeBox(), {"url": drv.page.url, "body": "ChatGPT", "outer_body": "ChatGPT", "count": 0}

    drv.open = fake_open
    drv.ensure_model = lambda want=None: "Default"
    drv.plan = lambda: "free"
    drv.snapshot = lambda: {"url": drv.page.url, "body": "ChatGPT", "outer_body": "ChatGPT", "count": 0, "html": "", "gen_img_count": 0}
    drv._list_page_img_srcs = lambda: set()
    drv.set_thinking_mode = lambda _on=True: {"found": True, "pressed": True}
    drv._arm_and_type = lambda _b, p, deadline=45: (sent_prompts.append(p) or True)
    drv.send_ready = lambda: True
    drv._use_tab = lambda _k=None: None

    early, ctx = drv._prepare_and_send(
        "继续发布",
        url="https://chatgpt.com/c/6b127f6c-db78-83ec-acd2-1f07297dd15e",
        fresh_prefix="[记忆摘要]",
    )
    assert early is None and ctx is not None
    assert opened == ["https://chatgpt.com/c/6b127f6c-db78-83ec-acd2-1f07297dd15e", None]
    assert drv.last.get("fresh") is True
    assert sent_prompts == ["[记忆摘要]\n\n继续发布"]


def test_open_catches_navigation_timeout_and_plan_cache(monkeypatch):
    class PlaywrightTimeoutError(Exception):
        pass

    assert web._is_navigation_timeout(PlaywrightTimeoutError("Page.goto: Timeout 30000ms exceeded."))
    assert not web._is_navigation_timeout(Exception("Page.goto: Target page, context or browser has been closed"))

    goto_calls = []
    restarts = []

    class _TimeoutPage:
        url = ""
        def goto(self, target, wait_until="commit", timeout=30000):
            goto_calls.append((target, timeout, drv.active_proxy))
            raise PlaywrightTimeoutError("Page.goto: Timeout 30000ms exceeded.")
        def evaluate(self, _js, *_args):
            eval_calls.append(1)
            return "ChatGPT 免费版"

    monkeypatch.setattr(web.time, "sleep", lambda _s: None)
    monkeypatch.setattr(web, "BACKUP_PROXY", "http://127.0.0.1:7890")
    monkeypatch.setattr(web, "_gws", None)
    drv = web.ChatGPT.__new__(web.ChatGPT)
    drv.log = None
    drv.donut = None
    drv.page = _TimeoutPage()
    drv.active_proxy = "http://127.0.0.1:17949"
    drv.proxy = "http://127.0.0.1:17949"
    drv._explicit_proxy = False
    drv._cached_plan = ""
    drv._armed_conv_urls = set()
    drv.close = lambda: restarts.append("close")
    def _fake_start():
        restarts.append("start")
        drv.active_proxy = drv.proxy
        drv.page = _TimeoutPage()
    drv.start = _fake_start

    st, box, snap = drv.open("https://chatgpt.com/")
    assert st == "network_error" and box is None and snap.get("pagerr") is True
    assert len(goto_calls) == 3  # 2 primary timeout tries + 1 backup proxy try
    assert goto_calls[-1][2] == "http://127.0.0.1:7890"
    assert restarts == ["close", "start"]

    # Verify plan() caches tier across rounds and _clear_composer() fast-returns when empty
    eval_calls = []
    assert drv.plan() == "free"
    assert drv.plan() == "free"
    assert len(eval_calls) == 1

    pressed = []
    drv.composer_text = lambda: "   "
    drv.page.keyboard = type("K", (), {"press": lambda self, k: pressed.append(k)})()
    assert drv._clear_composer() is True
    assert pressed == []
