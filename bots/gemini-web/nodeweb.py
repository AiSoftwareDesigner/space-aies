"""nodriver 同步 shim：把 nodriver 的异步浏览器包装成 Playwright 风格的同步 API。

背景（2026-11-01 实测）：Google 已封杀 Playwright 启动的 Chrome（强制 `--remote-debugging-pipe`
+ `Runtime.enable`），表现为：
  - 旧参数：`ERR_CONNECTION_CLOSED`
  - `connect_over_cdp` 端口模式：HTML 能下载但页面不渲染（composer 永远不存在）
nodriver 用真实 Chrome、不启用被检测的 CDP 域，可以正常打开 Gemini。

本模块提供 Graph/relay/web.py 需要的同步接口子集：
  page.evaluate(js[, arg]) / page.goto / page.locator / page.query_selector /
  page.inner_text / page.content / page.title / page.url / page.screenshot /
  page.keyboard.press / page.keyboard.insert_text /
  ctx.add_cookies / ctx.cookies(url) / ctx.pages / ctx.close
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import threading
import time

import nodriver as uc


class NodeError(RuntimeError):
    pass


def _unwrap(v):
    """nodriver 的 evaluate 对 object/array 返回 CDP RemoteObject 结构：
    [['k', {'type':'number','value':1}], ...] 或 {'type':'object','value':[...]}，
    这里递归还原成普通 Python 值，让上层像 Playwright 一样直接拿到 dict/list。"""
    if isinstance(v, list) and v and all(
            isinstance(i, (list, tuple)) and len(i) == 2 and isinstance(i[0], str)
            and isinstance(i[1], dict) and "type" in i[1] for i in v):
        return {k: _unwrap(x.get("value")) for k, x in v}
    if isinstance(v, dict) and "type" in v and "value" in v:
        return _unwrap(v["value"])
    if isinstance(v, list):
        return [_unwrap(i) for i in v]
    return v


def _chrome_bin():
    return os.environ.get("GEMINIWEB_CHROME_BIN") or shutil.which("google-chrome")


class _Loop:
    """一个常驻 asyncio 事件循环线程，所有 nodriver 调用都投递到这里执行。"""

    def __init__(self):
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self._run, name="nodriver-loop", daemon=True)
        self.thread.start()

    def _run(self):
        asyncio.set_event_loop(self.loop)
        self.loop.run_forever()

    def run(self, coro, timeout=120):
        fut = asyncio.run_coroutine_threadsafe(coro, self.loop)
        try:
            return fut.result(timeout)
        except TimeoutError:
            fut.cancel()
            raise NodeError("nodriver 调用超时")

    def stop(self):
        try:
            self.loop.call_soon_threadsafe(self.loop.stop)
        except Exception:
            pass


class Locator:
    """Playwright locator 的最小兼容层。"""

    def __init__(self, page, selector):
        self.page = page
        self.selector = selector
        self._index = None   # None = 未定位, -1 = last

    def _clone(self, index):
        n = Locator(self.page, self.selector)
        n._index = index
        return n

    @property
    def first(self):
        return self._clone(0)

    @property
    def last(self):
        return self._clone(-1)

    def count(self):
        js = "(sel)=>document.querySelectorAll(sel).length"
        return int(self.page.evaluate(js, self.selector) or 0)

    def _js(self, body):
        """对选中的元素执行 JS（body 里 e = element）。"""
        idx = self._index
        js = ("(a)=>{const els=document.querySelectorAll(a.sel);"
              "if(!els.length)return null;"
              f"const e=els[{'a.idx<0?els.length-1:a.idx' if idx is not None else 'els.length-1'}];"
              "if(!e)return null;" + body + "}")
        return self.page.evaluate(js, {"sel": self.selector, "idx": idx if idx is not None else -1})

    def is_visible(self):
        r = self._js("const b=e.getBoundingClientRect();return !!(e.offsetWidth||e.offsetHeight||b.width||b.height);")
        return bool(r)

    def is_enabled(self):
        r = self._js("return !(e.disabled || e.getAttribute('aria-disabled')==='true');")
        return bool(r)

    def inner_text(self):
        r = self._js("return (e.innerText||e.textContent||'');")
        return r or ""

    def click(self, timeout=None):
        ok = self._js("e.scrollIntoView({block:'center'}); e.click(); return true;")
        if not ok:
            raise NodeError(f"click: 找不到元素 {self.selector}")
        return True

    def fill(self, text):
        # React/Quill 受控输入：用原生 setter + input 事件
        js = """(a)=>{const els=document.querySelectorAll(a.sel); if(!els.length) return false;
const e=els[a.idx<0?els.length-1:a.idx]; if(!e) return false;
e.focus();
if (e.isContentEditable) {
  e.innerText = a.text;
} else {
  const proto = e.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
  const set = Object.getOwnPropertyDescriptor(proto, 'value').set;
  set.call(e, a.text);
}
e.dispatchEvent(new InputEvent('input', {bubbles: true, data: a.text, inputType: 'insertText'}));
e.dispatchEvent(new Event('change', {bubbles: true}));
return true;}"""
        ok = self.page.evaluate(js, {"sel": self.selector, "idx": self._index if self._index is not None else -1,
                                     "text": text})
        if not ok:
            raise NodeError(f"fill: 找不到元素 {self.selector}")
        return True

    def type(self, text, delay=20):
        return self.fill(text)

    def press(self, key):
        return self.page.keyboard.press(key)

    def screenshot(self, path):
        return self.page.screenshot(path)

    def get_attribute(self, name):
        return self._js(f"return e.getAttribute({json.dumps(name)});")


class Keyboard:
    def __init__(self, page):
        self.page = page

    def press(self, key):
        code_map = {"Enter": ("Enter", 13), "Escape": ("Escape", 27), "Tab": ("Tab", 9)}
        code, vk = code_map.get(key, (key, 0))
        self.page._run(self.page.tab.send(uc.cdp.input_.dispatch_key_event(
            type_="keyDown", key=code, code=code, windows_virtual_key_code=vk,
            native_virtual_key_code=vk)))
        self.page._run(self.page.tab.send(uc.cdp.input_.dispatch_key_event(
            type_="keyUp", key=code, code=code, windows_virtual_key_code=vk,
            native_virtual_key_code=vk)))
        return True

    def insert_text(self, text):
        # 优先真实键入（Quill 只认键盘事件）；长文本分段避免超时
        return self.page.evaluate(
            "(t)=>{const e=document.activeElement||document.querySelector('[contenteditable=true]');"
            "if(!e)return false;"
            "if(e.isContentEditable){document.execCommand('insertText',false,t);}"
            "else{const s=Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set;"
            "s.call(e,t);e.dispatchEvent(new InputEvent('input',{bubbles:true}));}"
            "return true;}", text)


class NodePage:
    def __init__(self, tab, ctx):
        self.tab = tab
        self._ctx = ctx

    # ---- 基础属性
    @property
    def url(self):
        try:
            return self._run(self.tab.evaluate("location.href")) or ""
        except Exception:
            return ""

    def title(self):
        try:
            return self._run(self.tab.evaluate("document.title")) or ""
        except Exception:
            return ""

    def content(self):
        try:
            return self._run(self.tab.get_content()) or ""
        except Exception:
            return ""

    def _run(self, coro, timeout=120):
        return self._ctx.loop.run(coro, timeout)

    # ---- JS 求值（支持 Playwright 的 evaluate(js, arg) 形式）
    def evaluate(self, js, arg=None):
        expr = f"({js})" if js.strip().startswith(("(", "()", "function", "async")) or "=>" in js.split("\n")[0] else js
        if arg is None:
            expr = f"{expr}()"
        else:
            expr = f"{expr}({json.dumps(arg, ensure_ascii=False)})"
        try:
            val = _unwrap(self._run(self.tab.evaluate(expr, await_promise=True)))
        except Exception as e:
            raise NodeError(f"evaluate 失败: {type(e).__name__}: {e}")
        # nodriver 在页面导航中把 JS 异常包成 ExceptionDetails 对象返回；上层大量 `val.get(...)`，
        # 这里统一降级成空 dict（falsy），避免 AttributeError 打断整个回复流程（2026-11-02）。
        if type(val).__name__ == "ExceptionDetails" or hasattr(val, "exceptionDetails"):
            return {}
        return val

    # ---- 导航
    def goto(self, url, wait_until=None, timeout=None):
        t = (timeout or 45000) / 1000.0
        try:
            self._run(self.tab.get(url), timeout=max(t, 30))
        except Exception as e:
            # nodriver 的 get 在网络慢时会抛，但页面常常已开始加载
            if "timeout" not in str(e).lower() and "TimeoutError" not in type(e).__name__:
                raise
        # 等文档可用
        end = time.time() + min(t, 45)
        while time.time() < end:
            try:
                ready = self._run(self.tab.evaluate("document.readyState"))
            except Exception:
                ready = None
            if ready in ("interactive", "complete"):
                return None
            time.sleep(0.5)
        return None

    # ---- 查询
    def locator(self, selector):
        return Locator(self, selector)

    def query_selector(self, selector):
        loc = Locator(self, selector)
        try:
            return loc if loc.count() else None
        except Exception:
            return None

    def query_selector_all(self, selector):
        n = Locator(self, selector).count()
        return [Locator(self, selector)._clone(i) for i in range(n)]

    def inner_text(self, selector):
        if selector in ("body",):
            try:
                return self._run(self.tab.evaluate("document.body?document.body.innerText:''")) or ""
            except Exception:
                return ""
        return Locator(self, selector).inner_text()

    def text_content(self, selector):
        return Locator(self, selector).inner_text()

    def screenshot(self, path, **kw):
        try:
            os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
            self._run(self.tab.save_screenshot(path), timeout=60)
            return True
        except Exception:
            return False

    @property
    def keyboard(self):
        return Keyboard(self)

    def wait_for_timeout(self, ms):
        time.sleep(ms / 1000.0)

    def close(self):
        try:
            self._run(self.tab.close(), timeout=30)
        except Exception:
            pass


class NodeContext:
    def __init__(self, browser, loop):
        self.browser = browser
        self.loop = loop
        self._pages = None

    @property
    def pages(self):
        try:
            tabs = list(self.browser.tabs)
        except Exception:
            tabs = []
        if not tabs:
            return []
        # 过滤掉内部页
        real = [t for t in tabs if not str(getattr(t, "url", "") or "").startswith(("chrome://", "devtools://"))]
        return [NodePage(t, self) for t in (real or tabs)]

    def new_page(self):
        async def _new():
            return await self.browser.get("about:blank", new_tab=True)
        tab = self.loop.run(_new(), 60)
        return NodePage(tab, self)

    def cookies(self, url=None):
        async def _get():
            return await self.browser.cookies.get_all()
        raw = self.loop.run(_get(), 60)
        out = []
        for c in raw or []:
            try:
                out.append({"name": c.name, "value": c.value, "domain": c.domain, "path": c.path or "/",
                            "expires": c.expires if c.expires is not None else -1,
                            "httpOnly": bool(c.http_only), "secure": bool(c.secure)})
            except Exception:
                continue
        return out

    def add_cookies(self, cookies):
        async def _set():
            for c in cookies or []:
                try:
                    await self.browser.cookies.set(
                        c["name"], c["value"],
                        domain=c.get("domain"), path=c.get("path") or "/",
                        secure=bool(c.get("secure")), http_only=bool(c.get("httpOnly")),
                        expires=c.get("expires") if (c.get("expires") or -1) > 0 else None,
                    )
                except TypeError:
                    # 老版本签名差异：逐个降级
                    try:
                        await self.browser.cookies.set(c["name"], c["value"])
                    except Exception:
                        pass
                except Exception:
                    pass
        self.loop.run(_set(), 120)

    def close(self):
        try:
            self.loop.run(self.browser.stop(), 30)
        except Exception:
            pass
        try:
            self.loop.stop()
        except Exception:
            pass


def launch(profile: str, headless=True, proxy=None, lang="zh-CN", chrome=None, extra_args=None) -> NodeContext:
    """在独立事件循环线程里启动真实 Chrome（nodriver），返回同步 Context。"""
    loop = _Loop()
    args = ["--no-first-run", "--no-default-browser-check", "--disable-gpu",
            "--disable-blink-features=AutomationControlled", f"--lang={lang}"]
    if headless:
        args.append("--headless=new")
    if proxy:
        args += [f"--proxy-server={proxy}", "--proxy-bypass-list=127.0.0.1,localhost"]
    if extra_args:
        args += extra_args
    for name in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
        p = os.path.join(profile, name)
        if os.path.islink(p) or os.path.exists(p):
            try:
                os.unlink(p)
            except OSError:
                pass

    async def _start():
        kw = dict(user_data_dir=profile, browser_args=args, headless=False, sandbox=False, lang=lang)
        return await uc.start(**kw)

    browser = loop.run(_start(), 120)
    return NodeContext(browser, loop)
