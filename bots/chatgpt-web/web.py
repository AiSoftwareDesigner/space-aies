"""ChatGPT web (chatgpt.com) driver: persistent Chromium profile per account, pure helpers testable without a browser.

Pure parts (tested): html_to_md, classify, build_prompt, wait_done (works on any object with .snapshot()).
Browser parts: ChatGPT class (Playwright sync API), launched lazily; one per process / account.
"""
from __future__ import annotations

import fcntl, hashlib, html, json, os, re, shutil, subprocess, time, urllib.parse
from html.parser import HTMLParser
from pathlib import Path

import sys
DIR = os.path.dirname(os.path.abspath(__file__))
_ROOT_DIR = os.path.abspath(os.path.join(DIR, "..", ".."))
_SHARED_DIR = os.path.join(_ROOT_DIR, "bots", "shared")
if _SHARED_DIR not in sys.path:
    sys.path.insert(0, _SHARED_DIR)
try:
    import google_web_sso as _gws
except Exception:
    _gws = None
HOME_URL = "https://chatgpt.com/"
PROXY = os.environ.get("CHATGPTWEB_PROXY", "http://127.0.0.1:7890")
BACKUP_PROXY = os.environ.get("CHATGPTWEB_BACKUP_PROXY", "http://127.0.0.1:7890")


def _norm_text(s: str) -> str:
    """归一化用于「输入框回声」比对：去掉空白/换行/零宽字符的差异。

    ProseMirror 会把 Shift+Enter 的换行渲染成段落，innerText 与原文的换行数并不一致
    （实测 want 2139 / got 2147），旧逻辑逐字比较会误判成「没打进去」，然后重打 3 遍
    2000+ 字，把一轮拖到超时（用户看到的就是「无响应」）。
    """
    return re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]+", "", s or "")


def is_network_error(exc: Exception) -> bool:
    """Detect whether an exception is a network/proxy infrastructure fault rather than an account-level fault.

    注意：不要把 TargetClosed / browser closed / socket hang up 算成线路故障——那是浏览器崩溃（多为 OOM），
    需要重建浏览器并换号；算成 network_error 会让 relay 直接终止换号级联（2026-11-01 23:39 实测）。
    """
    msg = str(exc).lower()
    return any(k in msg for k in (
        "err_connection_reset", "err_proxy_connection_failed", "err_connection_refused",
        "err_name_not_resolved", "err_timed_out", "err_connection_closed",
        "err_tunnel_connection_failed", "connection refused", "connection reset", "proxy error",
        "net::err_", "ssl_error", "ssl handshake", "err_cert", "err_empty_response",
        "econnreset", "etimedout", "econnrefused",
    ))


def _is_target_closed_error(exc: Exception | str) -> bool:
    msg = (str(exc) or "").lower()
    tname = type(exc).__name__.lower() if isinstance(exc, BaseException) else ""
    return (
        "targetclosed" in tname
        or "target page, context or browser has been closed" in msg
        or "browser has been closed" in msg
        or "context has been closed" in msg
        or "page has been closed" in msg
    )


def _is_navigation_timeout(exc: BaseException) -> bool:
    """Return True for Playwright navigation timeout errors (excluding closed-browser crashes)."""
    if _is_target_closed_error(exc):
        return False
    tname = type(exc).__name__.lower()
    msg = (str(exc) or "").lower()
    return "timeout" in tname or ("timeout" in msg and "exceeded" in msg)


def _loc_really_visible(loc) -> bool:
    try:
        if not loc.is_visible():
            return False
        bb = loc.bounding_box(timeout=1500)
        return bool(bb and bb.get("width", 0) > 0 and bb.get("height", 0) > 0)
    except Exception as exc:
        if _is_target_closed_error(exc):
            raise
        return False


def _cand_really_visible(loc) -> bool:
    if hasattr(loc, "bounding_box"):
        return _loc_really_visible(loc)
    try:
        return bool(loc.is_visible())
    except Exception as exc:
        if _is_target_closed_error(exc):
            raise
        return False


def is_disk_full_error(exc: Exception | str) -> bool:
    """Detect host-level disk exhaustion (ENOSPC) rather than an account/profile fault."""
    import errno
    if getattr(exc, "errno", None) == errno.ENOSPC:
        return True
    msg = str(exc).lower()
    return "enospc" in msg or "no space left on device" in msg


def disk_free_mb(path: str = "/tmp") -> int:
    import shutil
    try:
        return int(shutil.disk_usage(path).free // (1024 * 1024))
    except Exception:
        return -1


def cleanup_stale_browser_tmp(min_age_sec: int = 1800) -> int:
    """Remove old unreferenced Chromium/Playwright temp dirs in /tmp to relieve ENOSPC."""
    import shutil, subprocess, time
    try:
        proc_out = subprocess.check_output(["ps", "-eo", "args"], text=True, timeout=5)
    except Exception:
        return 0
    prefixes = (
        "playwright-artifacts-",
        "playwright_chromiumdev_profile-",
        "com.google.Chrome.",
        ".org.chromium.Chromium.",
        "org.chromium.Chromium.",
    )
    now = time.time()
    removed = 0
    try:
        entries = list(os.scandir("/tmp"))
    except Exception:
        return 0
    for ent in entries:
        name = ent.name
        if not name.startswith(prefixes):
            continue
        full = ent.path
        try:
            if ent.is_symlink() or not ent.is_dir(follow_symlinks=False):
                continue
            st = os.lstat(full)
            if (now - st.st_mtime) < min_age_sec:
                continue
        except Exception:
            continue
        if name in proc_out or full in proc_out:
            continue
        try:
            shutil.rmtree(full, ignore_errors=True)
            removed += 1
        except Exception:
            pass
    return removed

# --- selectors (ChatGPT web UI) ---
INPUT = [
    "div[contenteditable='true'].ProseMirror",
    "div[contenteditable='true']#prompt-textarea",
    "div[contenteditable='true']",
    "div#prompt-textarea",
    "textarea#prompt-textarea",
    "textarea#pending-home-input",
    "#pending-home-input",
    "textarea[placeholder*='ChatGPT']",
    "textarea[aria-label*='ChatGPT']",
    "textarea",
]
SEND = [
    "button[data-testid='send-button']",
    "button[aria-label*='发送']",
    "button[aria-label*='Send' i]",
    "button[aria-label*='Submit' i]",
    "button[type='submit']",
]

_COMPOSER_TURN_ANCESTOR = 'main [data-testid^="conversation-turn"], article, [data-message-author-role]'

_COMPOSER_DOM_JS = r'''
const _cgVis = (e) => !!e && !!(e.offsetWidth || e.offsetHeight || (e.getClientRects && e.getClientRects().length));
const _cgInTurn = (e) => !!(e && e.closest && e.closest('main [data-testid^="conversation-turn"], article, [data-message-author-role]'));
const _cgFindComposer = () => {
  const sels = [
    'form div[contenteditable="true"].ProseMirror',
    'form div#prompt-textarea[contenteditable="true"]',
    'div[contenteditable="true"].ProseMirror',
    'div#prompt-textarea[contenteditable="true"]',
    'div#prompt-textarea',
    'textarea#prompt-textarea',
    '#pending-home-input',
    '[contenteditable="true"]',
    'textarea',
  ];
  for (const s of sels) {
    const nodes = Array.from(document.querySelectorAll(s));
    for (let i = nodes.length - 1; i >= 0; i--) {
      const el = nodes[i];
      if (!_cgVis(el) || _cgInTurn(el)) continue;
      return el;
    }
  }
  return null;
};
const _cgFindSendBtn = (comp) => {
  const box = (comp && comp.closest && (comp.closest('form') || comp.closest('#thread-bottom') || comp.closest('[data-testid*="composer"]'))) || null;
  const scopes = box ? [box, document] : [document];
  const btnSels = [
    "button[data-testid='send-button']",
    "button[aria-label*='发送']",
    "button[aria-label*='Send' i]",
    "button[aria-label*='Submit' i]",
    "button[type='submit']",
  ];
  for (const root of scopes) {
    for (const bs of btnSels) {
      const btns = Array.from(root.querySelectorAll(bs));
      for (let i = btns.length - 1; i >= 0; i--) {
        const b = btns[i];
        if (_cgInTurn(b) || !_cgVis(b)) continue;
        return b;
      }
    }
  }
  return null;
};
'''.strip()


def _composer_js(body: str) -> str:
    return f"() => {{\n{_COMPOSER_DOM_JS}\n{body}\n}}"


def _composer_js_arg(arg_name: str, body: str) -> str:
    return f"({arg_name}) => {{\n{_COMPOSER_DOM_JS}\n{body}\n}}"
STOP = [
    "button[data-testid='stop-button']",
    "button[aria-label*='Stop']",
    "button[aria-label*='停止']",
]
RESP = [
    "[data-markdown-text-style='assistant-message']",
    "[data-content-search-unit-key*='assistant']",
    "[data-chatgpt-search-unit-key*='assistant']",
    "div[data-markdown-copy='contents']",
    "article div[data-message-author-role='assistant'] .markdown",
    "div[data-message-author-role='assistant'] .markdown",
    "article div[data-message-author-role='assistant']",
    "[data-message-author-role='assistant']",
]

# --- 模型选择（管理员 2026-11-02：必须用最高级的模型）---
MODEL_SWITCH = [
    "[data-testid='model-switcher-dropdown-button']",
    "button[aria-haspopup='menu']",
    "button[aria-haspopup='listbox']",
    "button[aria-label*='模型']",
    "button[aria-label*='Model']",
]
MENU_ITEM = ("[role='menuitemradio'], [role='menuitem'], [role='option'], "
             "[role='menu'] button, [role='listbox'] button, [data-testid*='model-switcher'] button")
# 不可选（免费号看到但点不了）的标记
MODEL_LOCKED = re.compile(r"(升级|upgrade|plus 专属|需要 plus|unavailable|不可用|即将推出|coming soon)", re.I)
# 模型强弱：先按家族定档，再按 pro / thinking 加分，mini / nano 减分
_MODEL_FAMILY = (
    (r"gpt[- ]?5(?:\.\d+)?[- ]?(?:pro|thinking|high|思考)", 96),
    (r"gpt[- ]?5(?:\.\d+)?", 88),
    (r"o3[- ]?pro", 84),
    (r"o4[- ]?mini", 62),
    (r"o3", 74),
    (r"gpt[- ]?4\.5", 55),
    (r"gpt[- ]?4\.1", 50),
    (r"gpt[- ]?4o", 45),
    (r"gpt[- ]?4", 35),
)


def model_score(name: str) -> int:
    """名字越强分越高；返回 0 表示不认识（当兜底候选）。"""
    s = (name or "").strip()
    if not s:
        return 0
    low = s.lower()
    base = 0
    for pat, sc in _MODEL_FAMILY:
        if re.search(pat, low):
            base = max(base, sc)
    if not base:
        if re.search(r"(自动|auto|default|默认)", low):
            base = 10
        else:
            base = 5
    if re.search(r"(pro|max)\b", low):
        base += 12
    if re.search(r"(thinking|思考|high|高)", low):
        base += 8
    if re.search(r"(mini|小|轻)", low):
        base -= 25
    if re.search(r"(nano|tiny)", low):
        base -= 35
    if re.search(r"(instant|fast|快速)", low):
        base -= 12
    return base


def pick_best_model(names, want: str | None = None) -> str | None:
    """从页面给出的可选项里挑最合适的模型名。`want` 命中就用它（用户显式指定）。"""
    opts = [n for n in (names or []) if n and not MODEL_LOCKED.search(n)]
    if not opts:
        return None
    if want:
        w = want.strip().lower()
        for n in opts:
            if n.strip().lower() == w:
                return n
        for n in opts:
            if w and w in n.strip().lower():
                return n
        for n in opts:
            if n.strip().lower() in w:
                return n
    return max(opts, key=lambda n: (model_score(n), len(n)))

SNAP_JS = """([resp, stop]) => {
  const vis = e => !!e && !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
  let nodes = [];
  for (const s of resp) { nodes = Array.from(document.querySelectorAll(s)); if (nodes.length) break; }
  const last = nodes.length ? nodes[nodes.length - 1] : null;
  let stopping = false;
  for (const s of stop) { for (const e of document.querySelectorAll(s)) if (vis(e)) stopping = true; }
  let html = "";
  let thoughtLen = 0;
  if (last) {
    try {
      const turnRoot = last.closest('article, [data-testid^="conversation-turn"]') || last;
      turnRoot.querySelectorAll('[data-testid*="thought"], [data-testid*="action"], .code-execution-output, .tool-execution-container').forEach(e => {
        thoughtLen += ((e.innerText || e.textContent || "").length);
      });
    } catch (_) {}
    const clone = last.cloneNode(true);
    const junkSelectors = [
      '.code-execution-output',
      'mat-expansion-panel',
      '[data-testid*="thought"]',
      '[data-testid*="action"]',
      'pre.command-output',
      '.tool-execution-container',
      'pre button',
      'button[data-testid*="copy" i]',
      'button[aria-label*="复制" i]',
      'button[aria-label*="copy" i]',
      '.sr-only'
    ];
    junkSelectors.forEach(s => {
      clone.querySelectorAll(s).forEach(e => e.remove());
    });
    html = clone.innerHTML;
  }
  const collectVisibleText = (excludeSel, maxLen) => {
    if (!document.body) return "";
    try {
      const parts = [];
      let total = 0;
      let prevBlock = null;
      const blockSel = 'p, div, li, h1, h2, h3, h4, h5, h6, tr, section, article, blockquote';
      const walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
      let n;
      while ((n = walk.nextNode())) {
        const raw = n.nodeValue || "";
        const v = raw.trim();
        if (!v) continue;
        const el = n.parentElement;
        if (!el || !vis(el)) continue;
        if (el.closest('script, style, noscript, template')) continue;
        if (excludeSel && el.closest(excludeSel)) continue;
        const blk = el.closest(blockSel);
        const txt = raw.replace(/\\s+/g, " ");
        if (parts.length && blk !== prevBlock) parts.push("\\n");
        parts.push(txt);
        prevBlock = blk;
        total += v.length + 1;
        if (maxLen && total >= maxLen) break;
      }
      return parts.join("").trim().slice(0, maxLen || 4000);
    } catch (_) {
      return document.body.innerText || "";
    }
  };
  const composerInputSel = '#prompt-textarea, textarea#prompt-textarea, div#prompt-textarea, div[contenteditable="true"].ProseMirror, #pending-home-input';
  const chromeSel = 'nav, aside, ' + composerInputSel;
  const bodyText = collectVisibleText(chromeSel, 4000);
  const outerBodyText = collectVisibleText(chromeSel + ', [data-message-author-role], article, [data-testid^="conversation-turn"]', 4000);
  const bannerText = Array.from(document.querySelectorAll('#thread-bottom-container, #thread-bottom, form aside, main aside, [role="alert"], [role="status"]'))
    .map(el => {
      try {
        const c = el.cloneNode(true);
        c.querySelectorAll(composerInputSel + ', [data-message-author-role], article, [data-testid^="conversation-turn"]').forEach(x => x.remove());
        return c.innerText || '';
      } catch (_) {
        return el.innerText || '';
      }
    })
    .filter(Boolean)
    .join(' ')
    .slice(0, 2000);
  const userCount = document.querySelectorAll('[data-message-author-role="user"]').length;
  const nonUserBody = (() => {
    try {
      const b = document.body.cloneNode(true);
      b.querySelectorAll('[data-message-author-role="user"], ' + chromeSel).forEach(e => e.remove());
      return b.innerText || "";
    } catch (_) {
      return bodyText;
    }
  })();
  const tailText = nonUserBody.slice(-1500);
  const hasComposer = !!document.querySelector('textarea#prompt-textarea, div#prompt-textarea[contenteditable="true"], div[contenteditable="true"].ProseMirror');
  const genImgCount = Array.from(document.querySelectorAll('main img')).filter(im => {
    const s = im.currentSrc || im.src || '';
    if (!s || /google[.]com[/]s2[/]favicons|[/]favicon|avatar/i.test(s)) return false;
    return (im.naturalWidth >= 128 && im.naturalHeight >= 128)
        || !!im.closest('[data-testid="generated-image-gallery"], [data-testid="generated-image-preview"]');
  }).length;
  return {
    url: location.href,
    count: nodes.length,
    user_count: userCount,
    gen_img_count: genImgCount,
    html: html,
    thought_len: thoughtLen,
    stop: stopping,
    signin: !!document.querySelector('a[href*="/auth/login"], button[data-testid="login-button"]'),
    switched: /(你的账户已切换|账户已切换|account has been switched|Please resend your message|请重新发送消息)/i.test(tailText),
    pagerr: (location.href.startsWith('chrome-error') || !!document.querySelector('#main-frame-error')),
    has_composer: hasComposer,
    cf_challenge: !!(document.querySelector('iframe[src*="challenges.cloudflare"], iframe[src*="turnstile"], #challenge-form, #cf-challenge-running, [name="cf-turnstile-response"]') || /^just a moment/i.test(document.title || "")),
    limit: /(升级即可使用高级模型|You.?ve reached your limit|limit will reset|upgrade to Plus)/i.test(tailText) || (!hasComposer && /你正在使用 ChatGPT 免费版/i.test(tailText)),
    body: bodyText.slice(0, 4000),
    outer_body: outerBodyText.slice(0, 4000),
    banner: bannerText
  };
}"""


THOUGHT_HEAD = re.compile(r"^\s*(?:🫧\s*|:bubbles:\s*)?(?:thoughts?|thinking\b|思考)[:：]?\s*", re.I)


def strip_thought(md: str) -> str:
    """Drop leaked thinking preamble or thoughts, return clean response text."""
    s = re.sub(r"^\{:thought[\s\S]*?\}\]?\s*", "", md or "").strip()
    m = THOUGHT_HEAD.match(s)
    if not m:
        return s or (md or "")
    body = s[m.end():]
    return body.strip() or s


# ---------------- HTML -> Markdown ----------------
_UI_CODE_CHROME_RE = re.compile(
    r"^(?:复制代码|代码段|代码|copy code|copy|code snippet|run code|running|edit|copied|已复制|运行代码|运行|编辑)$",
    re.I,
)
_LANG_TAG_RE = re.compile(r"\b(?:language|lang)-([a-zA-Z0-9_+#.-]+)", re.I)
_LANG_WORD_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9_+#.-]{0,19}$")
_CODE_BLOCK_CLS_RE = re.compile(r"\b(?:language-|lang-|hljs\b|whitespace-pre\b|cm-content\b)", re.I)
_SKIP_TAGS = {"script", "style", "button", "mat-icon", "svg"}


def _clean_pre_chrome_tokens(parts: list[str]) -> tuple[str, list[str]]:
    """Drop toolbar copy labels from pre header/footer and return (lang_hint, remaining_lines)."""
    lines = [ln.strip() for ln in "".join(parts).splitlines() if ln.strip()]
    kept: list[str] = []
    lang_hint = ""
    for ln in lines:
        if _UI_CODE_CHROME_RE.fullmatch(ln):
            continue
        if not lang_hint and not kept and _LANG_WORD_RE.fullmatch(ln):
            lang_hint = ln
            continue
        kept.append(ln)
    return lang_hint, kept


class _MD(HTMLParser):
    BLOCK = {"p", "div", "section", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "table", "ul", "ol", "pre", "hr"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self.lists, self.pre, self.href = [], [], 0, []
        self.row, self.cell, self.table, self.quote = None, None, None, 0
        self.images = []
        self._skip_stack: list[str] = []
        # Buffered <pre> state isolates code from header chrome and inline emphasis mangling.
        self._pre_head: list[str] = []
        self._pre_code: list[str] = []
        self._pre_tail: list[str] = []
        self._pre_in_code = False
        self._pre_seen_code = False
        self._pre_code_cls = ""
        # Buffered non-<pre> <code> captures multi-line/tool code cards that lack an outer <pre>.
        self._code_buf: list[str] | None = None
        self._code_cls = ""

    def w(self, s):
        if self._skip_stack:
            return
        if self.pre > 0:
            if self._pre_in_code:
                self._pre_code.append(s)
            elif self._pre_seen_code:
                self._pre_tail.append(s)
            else:
                self._pre_head.append(s)
            return
        if self._code_buf is not None:
            self._code_buf.append(s)
            return
        if self.cell is not None:
            self.cell.append(s)
        else:
            self.out.append(s)

    def nl(self, n=1):
        if self._skip_stack or self.pre > 0 or self._code_buf is not None or self.cell is not None:
            return
        cur = "".join(self.out[-3:])
        have = len(cur) - len(cur.rstrip("\n"))
        if self.out and have < n:
            self.out.append("\n" * (n - have))

    def _pop_preceding_code_header(self) -> tuple[str, bool]:
        """Strip adjacent UI copy/language header tokens right before a non-<pre> block <code>."""
        dropped_chrome = False
        # Trim trailing whitespace items first
        while self.out and not self.out[-1].strip():
            self.out.pop()
        while self.out:
            raw_last = self.out[-1]
            # Split last entry by line so we only inspect the immediately preceding standalone line.
            if "\n" in raw_last:
                prefix, _, tail = raw_last.rpartition("\n")
                t = tail.strip()
                if not t:
                    self.out[-1] = prefix
                    continue
                if _UI_CODE_CHROME_RE.fullmatch(t):
                    self.out[-1] = prefix
                    dropped_chrome = True
                    continue
                break
            t = raw_last.strip()
            if _UI_CODE_CHROME_RE.fullmatch(t):
                self.out.pop()
                while self.out and not self.out[-1].strip():
                    self.out.pop()
                dropped_chrome = True
                continue
            break
        while self.out and not self.out[-1].strip():
            self.out.pop()
        if not self.out:
            return "", dropped_chrome
        last_item = self.out[-1]
        prefix, sep, tail = last_item.rpartition("\n") if "\n" in last_item else ("", "", last_item)
        cand = tail.strip()
        if cand and _LANG_WORD_RE.fullmatch(cand) and cand.lower() in (
            "tool", "dsh", "bash", "shell", "sh", "zsh", "python", "py", "json", "yaml", "yml",
            "c", "cpp", "rust", "go", "java", "javascript", "js", "typescript", "ts", "sql",
            "text", "plaintext", "txt", "markdown", "md", "diff", "patch", "html", "css",
        ):
            if sep:
                self.out[-1] = prefix
            else:
                self.out.pop()
            while self.out and not self.out[-1].strip():
                self.out.pop()
            return cand, dropped_chrome
        return "", dropped_chrome

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in _SKIP_TAGS:
            self._skip_stack.append(tag)
            return
        if self._skip_stack:
            return
        if tag == "pre":
            if self.pre == 0:
                self.nl(2)
                self._pre_head, self._pre_code, self._pre_tail = [], [], []
                self._pre_in_code = False
                self._pre_seen_code = False
                self._pre_code_cls = ""
            self.pre += 1
            return
        if self.pre > 0:
            if tag == "code":
                self._pre_in_code = True
                self._pre_seen_code = True
                self._pre_code_cls = a.get("class") or ""
            elif tag == "br":
                self.w("\n")
            elif tag in ("div", "p", "li"):
                buf = self._pre_code if self._pre_in_code else (self._pre_tail if self._pre_seen_code else self._pre_head)
                if buf and not buf[-1].endswith("\n"):
                    buf.append("\n")
            return
        if self._code_buf is not None:
            if tag == "br":
                self._code_buf.append("\n")
            elif tag in ("div", "p") and self._code_buf and not self._code_buf[-1].endswith("\n"):
                self._code_buf.append("\n")
            return
        if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self.nl(2); self.w("#" * min(int(tag[1]), 3) + " ")
        elif tag == "p":
            if not (self.lists and re.search(r"(?:^|\n)[ ]*(?:\d+\.|-) $", "".join(self.out[-3:]))):
                self.nl(2 if not self.lists else 1)
            if self.quote: self.w("> ")
        elif tag == "br":
            self.w("\n")
        elif tag in ("strong", "b"):
            self.w("**")
        elif tag in ("em", "i"):
            self.w("_")
        elif tag == "code":
            self._code_buf = []
            self._code_cls = a.get("class") or ""
        elif tag in ("ul", "ol"):
            if not self.lists: self.nl(2)
            self.lists.append([tag, 0])
        elif tag == "li":
            self.nl(1)
            d = len(self.lists) - 1 if self.lists else 0
            if self.lists and self.lists[-1][0] == "ol":
                self.lists[-1][1] += 1; self.w("  " * d + f"{self.lists[-1][1]}. ")
            else:
                self.w("  " * d + "- ")
        elif tag == "a":
            self.href.append(a.get("href") or ""); self.w("[")
        elif tag == "img":
            src = a.get("src") or ""
            alt = a.get("alt") or "image"
            if src:
                self.images.append({"src": src, "alt": alt})
                self.w(f"![{alt}]({src})")
                self.nl(1)
        elif tag == "blockquote":
            self.nl(2); self.quote += 1
        elif tag == "table":
            self.nl(2); self.table = []
        elif tag == "tr":
            self.row = []
        elif tag in ("td", "th"):
            self.cell = []
        elif tag == "hr":
            self.nl(2); self.w("---"); self.nl(2)

    def handle_endtag(self, tag):
        if self._skip_stack:
            if tag == self._skip_stack[-1]:
                self._skip_stack.pop()
            elif tag in self._skip_stack:
                while self._skip_stack and self._skip_stack[-1] != tag:
                    self._skip_stack.pop()
                if self._skip_stack:
                    self._skip_stack.pop()
            return
        if tag == "pre" and self.pre > 0:
            self.pre -= 1
            if self.pre > 0:
                return
            head_lang, head_lines = _clean_pre_chrome_tokens(self._pre_head)
            _, tail_lines = _clean_pre_chrome_tokens(self._pre_tail)
            cls_m = _LANG_TAG_RE.search(self._pre_code_cls or "")
            cls_lang = cls_m.group(1) if cls_m else ""
            if self._pre_seen_code:
                raw_body = "".join(self._pre_code)
                if tail_lines:
                    raw_body = (raw_body.rstrip("\n") + "\n" + "\n".join(tail_lines)) if raw_body.strip() else "\n".join(tail_lines)
                if head_lines:
                    raw_body = "\n".join(head_lines) + ("\n" + raw_body if raw_body else "")
            else:
                raw_body = "".join(self._pre_head)
                if _UI_CODE_CHROME_RE.fullmatch(raw_body.strip()):
                    raw_body = ""
            # Drop completely empty UI code cards (e.g. standalone trailing empty ``` rendered as 代码).
            if not raw_body.strip() and not (cls_lang and cls_lang.lower() in ("tool", "dsh")):
                self._pre_head, self._pre_code, self._pre_tail = [], [], []
                self._pre_in_code = self._pre_seen_code = False
                self._pre_code_cls = ""
                return
            fence_lang = ""
            if cls_lang.lower() in ("tool", "dsh") or head_lang.lower() in ("tool", "dsh"):
                fence_lang = "tool"
            elif head_lang:
                fence_lang = head_lang.lower()
            body_clean = raw_body.strip("\n")
            self.nl(2)
            self.out.append(f"```{fence_lang}\n{body_clean}\n```" if body_clean else f"```{fence_lang}\n```")
            self.nl(2)
            self._pre_head, self._pre_code, self._pre_tail = [], [], []
            self._pre_in_code = self._pre_seen_code = False
            self._pre_code_cls = ""
            return
        if self.pre > 0:
            if tag == "code":
                self._pre_in_code = False
            elif tag in ("div", "p") and not self._pre_in_code:
                buf = self._pre_tail if self._pre_seen_code else self._pre_head
                if buf and not buf[-1].endswith("\n"):
                    buf.append("\n")
            return
        if self._code_buf is not None:
            if tag != "code":
                return
            body = "".join(self._code_buf)
            cls = self._code_cls
            self._code_buf = None
            self._code_cls = ""
            cls_m = _LANG_TAG_RE.search(cls or "")
            cls_lang = cls_m.group(1) if cls_m else ""
            is_tool_cls = cls_lang.lower() in ("tool", "dsh")
            has_block_cls = bool(_CODE_BLOCK_CLS_RE.search(cls or ""))
            # Only inspect preceding chrome/lang header outside table cells when this could be a block or empty card.
            if self.cell is None and (
                not body.strip()
                or "\n" in body
                or has_block_cls
                or any((self.out and (x in (self.out[-1] or "").lower())) for x in ("tool", "dsh", "代码", "copy"))
            ):
                hdr_lang, dropped_chrome = self._pop_preceding_code_header()
            else:
                hdr_lang, dropped_chrome = "", False
            if self.cell is not None and not body.strip():
                self.w("``")
                return
            if not body.strip():
                if dropped_chrome or hdr_lang or has_block_cls:
                    return
                self.w("``")
                return
            if "\n" in body or is_tool_cls or hdr_lang:
                fence_lang = "tool" if (is_tool_cls or hdr_lang.lower() in ("tool", "dsh")) else (hdr_lang.lower() or cls_lang.lower())
                body_clean = body.strip("\n")
                self.nl(2)
                self.w(f"```{fence_lang}\n{body_clean}\n```")
                self.nl(2)
            else:
                self.w(f"`{body}`")
            return
        if tag in ("h1", "h2", "h3", "h4", "h5", "h6", "p"):
            self.nl(1 if self.lists else 2)
        elif tag in ("strong", "b"):
            self.w("**")
        elif tag in ("em", "i"):
            self.w("_")
        elif tag in ("ul", "ol"):
            if self.lists: self.lists.pop()
            if not self.lists: self.nl(2)
        elif tag == "a":
            href = self.href.pop() if self.href else ""
            self.w(f"]({href})" if href else "]")
        elif tag == "blockquote":
            self.quote = max(0, self.quote - 1); self.nl(2)
        elif tag in ("td", "th") and self.cell is not None:
            c = "".join(self.cell).strip().replace("\n", " ")
            if self.row is not None: self.row.append(c)
            self.cell = None
        elif tag == "tr" and self.row is not None:
            if self.table is not None: self.table.append(self.row)
            self.row = None
        elif tag == "table" and self.table is not None:
            rows = self.table
            self.table = None
            if not rows:
                return
            cols = max(len(r) for r in rows)
            padded = [r + [""] * (cols - len(r)) for r in rows]
            self.w("| " + " | ".join(padded[0]) + " |\n")
            self.w("| " + " | ".join(["---"] * cols) + " |\n")
            for r in padded[1:]:
                self.w("| " + " | ".join(r) + " |\n")
            self.nl(2)

    def handle_data(self, data):
        self.w(data)


def html_to_md(src: str) -> str:
    """Convert HTML snippet to Markdown, preserving lists/code/tables and stripping code-card chrome."""
    if not src:
        return ""
    p = _MD()
    p.feed(src)
    p.close()
    text = "".join(p.out).strip()
    return re.sub(r"\n{3,}", "\n\n", text)


def _attachments_dir() -> str:
    """Return shared workspace/attachments dir regardless of symlink path."""
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
    return os.path.join(root, "workspace", "attachments")


def _save_captured_image_bytes(raw: bytes, ctype: str = "", attach_dir: str = "") -> str | None:
    """Validate and atomically save captured browser image bytes to workspace/attachments."""
    if not raw or len(raw) < 4096:
        return None
    ext = ""
    if raw[:8] == b"\x89PNG\r\n\x1a\n":
        ext = ".png"
    elif raw[:3] == b"\xff\xd8\xff":
        ext = ".jpg"
    elif raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        ext = ".webp"
    elif raw[:6] in (b"GIF87a", b"GIF89a"):
        ext = ".gif"
    else:
        ct = (ctype or "").split(";")[0].strip().lower()
        ext = {"image/png": ".png", "image/jpeg": ".jpg", "image/jpg": ".jpg", "image/webp": ".webp", "image/gif": ".gif"}.get(ct, ".png")
    out_dir = attach_dir or _attachments_dir()
    os.makedirs(out_dir, exist_ok=True)
    name = "cgw_" + hashlib.sha1(raw).hexdigest()[:16] + ext
    dst = os.path.join(out_dir, name)
    if not os.path.exists(dst):
        tmp = dst + f".tmp.{os.getpid()}"
        with open(tmp, "wb") as f:
            f.write(raw)
        os.replace(tmp, dst)
    return dst


def merge_captured_images(md: str, captured: list[tuple[str, str, str]]) -> str:
    """Replace blob/remote srcs with local PNG paths or prepend gallery images to response md."""
    if not captured:
        return md or ""
    text = (md or "").strip()
    extra = []
    for src, alt, local_path in captured:
        if not local_path:
            continue
        safe_alt = (alt or "生成图片").replace("[", "(").replace("]", ")")
        if src and src in text:
            text = text.replace(src, local_path)
        elif local_path not in text:
            extra.append(f"![{safe_alt}]({local_path})")
    if extra:
        prefix = "\n\n".join(extra)
        return f"{prefix}\n\n{text}" if text else prefix
    return text


def _safe_attach_filename(name: str, fallback: str = "attachment.bin") -> str:
    """Sanitize a suggested download filename for local disk + markdown attachment markers."""
    base = os.path.basename((name or "").replace("\\", "/").strip())
    cleaned = re.sub(r"[\x00-\x1f/\\<>:\"|?*\[\]()\s]+", "_", base).strip("._ ")
    if not cleaned or cleaned in (".", ".."):
        cleaned = fallback
    if len(cleaned) > 120:
        stem, ext = os.path.splitext(cleaned)
        cleaned = stem[: max(1, 120 - len(ext))] + ext
    return cleaned


def merge_captured_files(md: str, captured: list[tuple[str, str]]) -> str:
    """Append local file attachment markers (📎 [filename](/abs/path)) to response md."""
    if not captured:
        return md or ""
    text = (md or "").strip()
    lines = []
    for fname, local_path in captured:
        if not local_path or local_path in text:
            continue
        safe_name = _safe_attach_filename(fname, fallback=os.path.basename(local_path) or "attachment.bin")
        marker = f"📎 [{safe_name}]({local_path})"
        if marker not in lines:
            lines.append(marker)
    if not lines:
        return text
    suffix = "\n".join(lines)
    return f"{text}\n\n{suffix}" if text else suffix


# ---------------- page state ----------------
LOGGED_OUT = re.compile(r"(/auth/login|accounts\.google\.com|signin|Log in|Sign up|登录|注册)", re.I)
# 登出落地页正文标志（2026-11-01 修「假绿」）：旧 classify 只看 URL 与 signin 选择器，
# 中文语境的登出首页（只有「登录 / 免费注册」按钮、无 a[href*="/auth/login"]）会被误判成 ok，
# 导致掉登录的号被 check 记成健康、被 candidates() 拉进候选，线上真发消息时才失败并打出 6h 冷却。
# 这里只认登出落地页独有的 CTA 文案；已登录页侧栏是「免费版」，不会命中。
LOGGED_OUT_BODY = re.compile(
    r"(免费注册|登录以获取|登录以使用|登录后可|获取为你量身定制|"
    r"登录会话已过期|请重新登录以继续|您的账户.*?请重新登录|"
    r"Sign up for free|Log in to get answers|Get responses tailored|"
    r"Session expired|Your session has expired|Please log in again)", re.I)
CAPTCHA = re.compile(r"(challenges\.cloudflare\.com|verify you are human|just a moment|recaptcha|not a robot|人机验证|验证码|验证您是真人|Checking your browser)", re.I)
QUOTA = re.compile(r"(You've reached your (usage |message |GPT )?limit|too many requests|rate limit|"
                   r"hourly limit|已达到.{0,8}(上限|限额|限制)|(使用|用量|次数)(上限|限额)|稍后再试|"
                   r"try again later|limit resets)", re.I)
UNSUPPORTED = re.compile(r"(not available in your country|unsupported (region|country)|不支持.{0,6}(国家|地区)|"
                         r"browser or app may not be secure|此浏览器或应用可能不安全|Access denied|403 Forbidden)", re.I)
# 免费额度/模型限制的「升级」墙（2026-11-01：新前端用它替代正文，旧代码只当成超时）
LIMIT = re.compile(r"(升级即可使用高级模型|你正在使用 ChatGPT 免费版|You.?ve reached your limit|"
                   r"limit will reset|upgrade to Plus|升级至 Plus)", re.I)
TURN_MARK = re.compile(r"(You said|我说|你说|您说)", re.I)
CONV_ERROR = re.compile(r"(无法加载此回复|Unable to load conversation|Failed to load response|Something went wrong|An error occurred|Conversation not found)", re.I)
CONTEXT_FULL = re.compile(
    r"(聊天上下文已用完|本次对话已达到长度上限|对话已达到最大长度|"
    r"You.?ve reached the maximum length for this conversation|"
    r"This conversation has reached its maximum length|"
    r"You.?ve reached the length limit for this chat|"
    r"Conversation length limit reached)",
    re.I,
)
# 网络/代理层故障（不是账号问题、更不是「地区被拒」）。2026-11-01 事故根因：
# wait_hydration 超时后 classify(has_input=False) 直接返回 unsupported，把 acct2 好号打入
# 6 小时 invalid 冷却，同时给用户报了错误的「请检查专线代理」。
PAGE_ERROR = re.compile(
    r"(net::ERR_|ERR_CONNECTION_RESET|ERR_CONNECTION_CLOSED|ERR_CONNECTION_REFUSED|"
    r"ERR_PROXY_CONNECTION_FAILED|ERR_TUNNEL_CONNECTION_FAILED|ERR_NAME_NOT_RESOLVED|"
    r"ERR_TIMED_OUT|ERR_EMPTY_RESPONSE|ERR_SSL|ERR_CERT|ERR_INTERNET_DISCONNECTED|"
    r"ERR_NETWORK_CHANGED|ERR_HTTP2|ERR_FAILED|"
    r"This site (can['’]?t|can not) be reached|无法访问此网站|该网页无法正常运作|检查网络连接|DNS_PROBE)", re.I)
SWITCHED = re.compile(r"(你的账户已切换|账户已切换|account has been switched|Please resend your message|请重新发送消息)", re.I)


def quota_text(snap: dict, prompt: str = "") -> str:
    body = snap.get("body", "") or ""
    marks = list(TURN_MARK.finditer(body))
    tail = body[marks[-1].end():] if marks else body[-1500:]
    for chunk in (prompt or "").split("\n"):
        chunk = chunk.strip()
        if len(chunk) >= 4:
            tail = tail.replace(chunk, " ")
    return tail


STRONG_CAPTCHA = re.compile(r"(challenges\.cloudflare\.com|checking your browser|cf-turnstile|verify you are human\s+to\s+continue)", re.I)


def _strip_prompt_echo(text: str, prompt: str) -> str:
    out = text or ""
    for chunk in (prompt or "").split("\n"):
        c = chunk.strip()
        if len(c) >= 4:
            out = out.replace(c, " ")
    return out


def classify(snap: dict, has_input: bool = True, prompt: str = "") -> str:
    """ok | logged_out | captcha | quota | unsupported | conv_error | context_full | network_error | switched."""
    url, body = snap.get("url", ""), snap.get("body", "") or ""
    captcha_body = _strip_prompt_echo(snap["outer_body"] if "outer_body" in snap else body, prompt)
    # 浏览器网络错误页优先：这是线路问题，绝不能算到账号头上（2026-11-01 事故）
    if snap.get("pagerr") or PAGE_ERROR.search(url):
        return "network_error"
    if snap.get("cf_challenge") or CAPTCHA.search(url) or STRONG_CAPTCHA.search(captcha_body):
        return "captcha"
    if CAPTCHA.search(captcha_body):
        active_conv = bool(snap.get("has_composer") or snap.get("count") or re.search(r"/c/[0-9a-f-]+", url, re.I))
        if not active_conv or "outer_body" not in snap:
            return "captcha"
    if LOGGED_OUT.search(url) or snap.get("signin"):
        return "logged_out"
    if LOGGED_OUT_BODY.search(body):
        return "logged_out"   # 中文/英文登出落地页（旧实现只认 URL → 假绿根因）
    if UNSUPPORTED.search(body):
        return "unsupported"
    if SWITCHED.search(body) or snap.get("switched"):
        return "switched"
    if CONV_ERROR.search(body):
        return "conv_error"
    # 会话上下文耗尽横幅位于 #thread-bottom / aside，长会话下会被 chromeSel 与 4000 字截断过滤，优先检查 banner
    banner = snap.get("banner", "") or ""
    if CONTEXT_FULL.search(banner) or CONTEXT_FULL.search(captcha_body):
        return "context_full"
    qtail = quota_text(snap)
    if snap.get("limit") or (not has_input and LIMIT.search(qtail)):
        return "quota"
    if not has_input:
        if re.search(r"(Sign in|Log in|登录|注册)", body):
            return "logged_out"
        return "network_error"
    if QUOTA.search(qtail):
        return "quota"
    return "ok"


NOTICE = {
    "logged_out": "⚠️ ChatGPT 网页账号未登录/登录已失效，请运行 `chatgptweb/login.sh {acct}` 重新登录。",
    "captcha": "⚠️ ChatGPT 网页出现 Cloudflare 人机验证，请运行 `chatgptweb/login.sh {acct}` 手动完成验证。",
    "quota": "⚠️ ChatGPT 账号额度/模型受限（页面提示升级，免费版已无法回答），已自动换号；请补充有额度的账号或升级。",
    "unsupported": "⚠️ ChatGPT 页面提示地区/代理被拒（Cloudflare 地区限制），请确认专线代理 127.0.0.1:7890 的出口地区，并对该账号重新走一次 `chatgptweb/login.sh {acct}`。",
    "network_error": "⚠️ ChatGPT 线路抖动（页面/代理握手失败），**账号未受影响**，已自动重试仍未成功，本条请稍后再 @ 我。",
    "cf_wall": "⚠️ ChatGPT 网页被 Cloudflare 拦住了（停在「请稍候 / Verify you are human」），代理是通的，账号没有坏。当前出口过不了这个验证，所以这条没法回答。换一个能过验证的节点，或在桌面浏览器里点一次验证后再 @ 我。",
    "switched": "⚠️ ChatGPT 页面提示「账户已切换，请重新发送」，已自动重试仍未成功，本条请稍后再 @ 我。",
    "not_ready": "⚠️ ChatGPT 页面没有就绪（应用壳/发送按钮一直处于 disabled 状态），已自动换号重试，本条请稍后再 @ 我。",
    "timeout": "⚠️ ChatGPT 网页长时间无响应，本条未能回答，请稍后再 @ 我。",
    "conv_error": "⚠️ ChatGPT 会话加载异常，已自动重置会话，请重试。",
    "context_full": "⚠️ ChatGPT 当前对话上下文已用完，已自动切换新对话。",
    "refusal": "⚠️ ChatGPT 触发内容审查/安全模板拒答，本条未能直接回答。",
    "error": "⚠️ ChatGPT 网页服务执行异常，已记录日志并自动转交。",
    "no_account": "⚠️ 没有可用的 ChatGPT 账号（都在冷却或需要登录），请运行 `chatgptweb/accounts.py status` 查看。",
}

# 冷却期内重复故障时的短提示用中文，别把内部状态码甩给用户
STATE_ZH = {
    "logged_out": "账号未登录", "captcha": "人机验证", "quota": "额度用完",
    "unsupported": "页面提示地区被拒", "network_error": "线路抖动",
    "cf_wall": "Cloudflare 人机验证",
    "switched": "页面提示账户切换", "not_ready": "页面未就绪",
    "timeout": "长时间无响应", "conv_error": "会话加载异常", "context_full": "对话上下文已用完",
    "refusal": "内容拒答", "error": "网页服务异常",
}


def _wait_done_init(timeout=120, stable=2, interval=0.35, before=0, before_html="", clock=time.monotonic,
                    prompt="", noop_secs=60, before_user=None, before_imgs=0):
    now_t = clock()
    return {
        "t0": now_t,
        "timeout": timeout,
        "stable": stable,
        "interval": interval,
        "before": before,
        "before_html": before_html or "",
        "clock": clock,
        "prompt": prompt,
        "noop_secs": noop_secs,
        "before_user": before_user,
        "before_imgs": before_imgs,
        "last": None,
        "last_thought_len": 0,
        "saw_thought_growth": False,
        "last_growth_at": now_t,
        "last_stop_at": None,
        "max_stream_grace": min(180.0, max(30.0, float(timeout or 0) * 0.5)) if float(timeout or 0) >= 30.0 else 0.0,
        "same": 0,
        "seen_new": False,
        "seen_generating": False,
        "snap": {},
    }


def wait_done_step(page, s):
    """Single non-sleeping poll step for wait_done / cooperative multi-tab polling."""
    clock = s["clock"]
    now_t = clock()
    if now_t - s["t0"] >= s["timeout"]:
        prev_snap = s.get("snap") or {}
        last_stop_at = s.get("last_stop_at")
        stop_recently = bool(prev_snap.get("stop")) or (last_stop_at is not None and (now_t - float(last_stop_at)) < 8.0)
        active_stream_ok = (
            float(s.get("max_stream_grace") or 0.0) > 0
            and (bool(s.get("seen_new")) or bool(s.get("saw_thought_growth")))
            and stop_recently
            and (now_t - float(s.get("last_growth_at") or s["t0"])) < 25.0
            and (now_t - s["t0"]) < (float(s["timeout"]) + float(s["max_stream_grace"]))
        )
        if not active_stream_ok:
            return "timeout", "", s["snap"]
    snap = page.snapshot()
    s["snap"] = snap
    st = classify(snap, prompt=s.get("prompt", ""))
    if st in ("captcha", "logged_out", "unsupported", "network_error", "switched", "context_full"):
        return st, "", snap
    curr_html = snap.get("html") or ""
    thought_len = int(snap.get("thought_len") or 0)
    if thought_len > 0 and thought_len != int(s.get("last_thought_len") or 0):
        s["saw_thought_growth"] = True
        s["seen_generating"] = True
        s["last_growth_at"] = clock()
    s["last_thought_len"] = thought_len
    prev_html_key = s["last"][0] if isinstance(s["last"], tuple) else s["last"]
    if curr_html and curr_html != prev_html_key:
        s["last_growth_at"] = clock()
    curr_text = html_to_md(curr_html).strip()
    if SWITCHED.search(snap.get("body") or "") or snap.get("switched"):
        return "switched", "", snap
    if CONV_ERROR.search(curr_text):
        return "conv_error", "", snap
    if snap.get("stop"):
        s["seen_generating"] = True
        s["last_stop_at"] = clock()
    cur_uc = snap.get("user_count")
    before_user = s["before_user"]
    before_imgs = s["before_imgs"]
    before_html = s["before_html"]
    user_advanced = (before_user is None) or (cur_uc is None) or (cur_uc > before_user)
    has_new_img = (snap.get("gen_img_count") or 0) > (before_imgs or 0)
    if (((snap.get("count", 0) > s["before"] and curr_text) or (before_html and curr_html and curr_html != before_html and curr_text) or has_new_img)) and (user_advanced or s["seen_generating"] or has_new_img):
        s["seen_new"] = True
    lim_scope = (snap["outer_body"] if "outer_body" in snap else (snap.get("body") or ""))
    lim_m = LIMIT.search(lim_scope or "")
    if lim_m and snap.get("has_composer") and lim_m.group(0) == "你正在使用 ChatGPT 免费版":
        lim_m = None
    if snap.get("limit") or lim_m:
        # 免费额度/模型限制的「升级」墙：正文被顶掉，绝不能再空等 420s（2026-11-01）
        return "quota", "", snap
    if QUOTA.search(quota_text(snap, s["prompt"])):
        return "quota", "", snap
    if s["seen_new"] and not snap.get("stop") and ((curr_text and curr_html != before_html) or has_new_img):
        stable_key = (curr_html, snap.get("gen_img_count") or 0)
        s["same"] = s["same"] + 1 if stable_key == s["last"] else 0
        if s["same"] >= s["stable"]:
            return "ok", curr_html, snap
    elapsed = int(clock() - s["t0"])
    if (not s["seen_new"]) and (not s["seen_generating"]) and elapsed >= int(s["noop_secs"] or 60):
        if getattr(page, "log", None):
            page.log.warning("wait_done: send_noop_suspect elapsed=%ds count=%d html_len=%d (no reply and no stop btn)",
                             elapsed, snap.get("count", 0), len(curr_html))
        return "timeout", "", snap
    if getattr(page, "log", None) and elapsed % 15 == 0 and elapsed > 0 and s["same"] == 0:
        page.log.info("wait_done: elapsed=%ds count=%d stop=%s html_len=%d seen_new=%s seen_gen=%s",
                      elapsed, snap.get("count", 0), snap.get("stop", False), len(curr_html), s["seen_new"], s["seen_generating"])
    s["last"] = (curr_html, snap.get("gen_img_count") or 0)
    return None


def wait_done(page, timeout=120, stable=2, interval=0.35, before=0, before_html="", sleep=time.sleep, clock=time.monotonic, prompt="", noop_secs=60, before_user=None, before_imgs=0):
    """Wait until a new response exists (count > before or html != before_html), the stop button is gone and the
    text did not change for `stable` polls.
    Returns (state, html, snap).
    If polling loop finishes without stabilizing, returns 'timeout'.
    Early-abort: if no new assistant content appears and no stop indicator within noop_secs, return 'timeout'."""
    s = _wait_done_init(
        timeout=timeout, stable=stable, interval=interval, before=before, before_html=before_html,
        clock=clock, prompt=prompt, noop_secs=noop_secs, before_user=before_user, before_imgs=before_imgs,
    )
    while True:
        res = wait_done_step(page, s)
        if res is not None:
            return res
        sleep(interval)


def get_rules() -> str:
    base_rules = ("（团队约定：用中文回答，结论先行、简洁具体；只回答本 Slack 线程的问题；"
                  "不冒充其他人或 bot；需要表格时用 Markdown 表格。"
                  "首句直接给结论，不要自我介绍、不写过程独白，不要输出英文思考过程（thought），正文直接用中文 Markdown。"
                  "【全权限已开·严禁推诿】：管理员已为你全开本机全盘所有读写执行权限（allow_roots: [\"/\"]），严禁推诿让人类或其他 bot 执行！"
                  "当需要查看/阅读代码、检索文件、执行命令或修改文件时，严禁输出「无法读取本机源码」、「需由 Antigravity 实机读取」或找其他 bot，"
                  "必须立刻在回复的第一行输出 ```tool 代码块调用 READ/LIST/GREP/FIND/RUN/WRITE/REPLACE 工具亲自执行，等待系统回显结果后再输出最终结论。）")
    onboarding_file = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "rules", "ONBOARDING_MEMORY.md")
    if os.path.exists(onboarding_file):
        try:
            with open(onboarding_file, "r", encoding="utf-8") as f:
                mem = f.read().strip()
            if mem:
                # Stress/fill path: full onboarding (~10k) always trips skip-fill (>=4k).
                # Keep a short digest; sticky /c/ URL already carries thread context.
                clip = 900
                mem_clip = mem if len(mem) <= clip else (mem[:clip].rstrip() + "…")
                return f"{base_rules}\n\n【全机员工培训记忆库（自动同步）】\n{mem_clip}"
        except Exception:
            pass
    return base_rules


RULES = get_rules()


def is_system_noise(t: str) -> bool:
    if not t:
        return True
    if "任务进度" in t or "PROGRESS_" in t or ":pushpin:" in t or "bot问题检查修复专家" in t:
        return True
    if re.search(r"^(?:@[^\n]{1,40}\s+)?收到，正在处理", t) or "进度见下方进度条" in t or "正在继续处理，稍后补上回复" in t or "正在读取本机文件" in t or "刚才 ChatGPT 重启打断" in t:
        return True
    return False


def build_prompt(thread: list[dict], names: dict, my_uid: str, since: str | None = None, rules: str | None = None, max_chars: int = 6000) -> str:
    """Format thread history into a single prompt for ChatGPT, filtering noise and bounding token/character length."""
    if rules is None:
        rules = get_rules()
    def clean(t):
        t = re.sub(r"<@[A-Z0-9]+>", lambda m: "@" + names.get(m.group(0)[2:-1], m.group(0)[2:-1]), t or "")
        t = re.sub(r"^[ ]*:[a-z0-9_+-]+:[ ]*", "", t).strip()
        t = re.sub(
            r"^\s*(?:🇨🇳[ \t]*)?(?:@[^📌🔀✅\n]{1,40}[ \t]+)?(?:✅[ \t]*完成[ \t]+@[^📌🔀\n]{1,40}[ \t]*·[ \t]*)?(?:📌|🔀)[ \t]*\*{0,2}(?:主路|旁路)\*{0,2}[^\n]*(?:\n+|$)",
            "",
            t,
        ).strip()
        return t

    items = []
    for m in thread:
        ts = str(m.get("ts", ""))
        if since and ts <= since:
            continue
        txt = clean(m.get("text", ""))
        if not txt or is_system_noise(txt):
            continue
        u = m.get("user") or ""
        role = "我" if u == my_uid else ("人类" if u.startswith("U") and u not in names else names.get(u, u))
        items.append(f"{role}: {txt}")

    if not items and thread:
        txt = clean(thread[-1].get("text", ""))
        if txt:
            items = [txt]

    if items:
        total = sum(len(x) + 2 for x in items)
        if total > max_chars and len(items) > 1:
            root = items[0]
            budget = max(500, max_chars - len(root) - 50)
            recent = []
            cur = 0
            for item in reversed(items[1:]):
                if cur + len(item) + 2 > budget:
                    break
                recent.append(item)
                cur += len(item) + 2
            recent.reverse()
            items = [root, "...[中间较早对话已省略]..."] + recent if recent else [root]

    body = "\n\n".join(items)
    return f"{rules}\n\n{body}" if rules else body


def use_donut_browser() -> bool:
    """Default runtime is Donut CDP profiles (chatgptweb_donut_profiles/acctN).
    Set CHATGPTWEB_BROWSER=playwright|profiles|chrome|legacy to fall back to
    Playwright launch_persistent_context on profiles/acctN + system Chrome.
    """
    try:
        from donut_runtime import browser_mode
        return browser_mode() == "donut"
    except Exception:
        v = (os.environ.get("CHATGPTWEB_BROWSER") or "donut").strip().lower()
        return v not in {"patchright", "playwright", "profiles", "chrome", "system", "legacy"}


def profile_dir(acct: str) -> str:
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,30}", acct or ""):
        raise ValueError(f"bad account name: {acct!r}")
    base = os.environ.get("CHATGPTWEB_PROFILES_DIR") or os.path.join(DIR, "profiles")
    return os.path.join(base, acct)


def _acct_viewport(acct: str) -> dict:
    choices = (
        {"width": 1280, "height": 860},
        {"width": 1366, "height": 880},
        {"width": 1440, "height": 900},
        {"width": 1400, "height": 860},
        {"width": 1280, "height": 920},
    )
    idx = int(hashlib.sha256((acct or "").encode("utf-8")).hexdigest()[:8], 16) % len(choices)
    return choices[idx]


def _quarantine_sync_data(pdir: str, log=None) -> bool:
    """Quarantine corrupted Default/Sync Data LevelDB that causes Chrome 145 SIGTRAP (--disable-sync is active anyway)."""
    sd = os.path.join(pdir, "Default", "Sync Data")
    if not os.path.exists(sd):
        return False
    import shutil
    dst = os.path.join(pdir, "Default", "Sync Data.bak-sigtrap")
    try:
        if os.path.exists(dst):
            shutil.rmtree(dst, ignore_errors=True)
        shutil.move(sd, dst)
        if log:
            log.warning("quarantined Default/Sync Data -> %s", dst)
        return True
    except Exception as e:
        if log:
            log.warning("quarantine Sync Data failed: %s", e)
        return False


def _desktop_session_holds_profile(pdir: str, live_pid: int | None = None) -> tuple[bool, str]:
    import fcntl as _fcntl
    agui_lk = os.path.join(pdir, ".agui_login.lock")
    if os.path.exists(agui_lk):
        try:
            with open(agui_lk, "r+", encoding="utf-8") as _lf:
                _fcntl.flock(_lf.fileno(), _fcntl.LOCK_EX | _fcntl.LOCK_NB)
                _fcntl.flock(_lf.fileno(), _fcntl.LOCK_UN)
        except BlockingIOError:
            return True, ".agui_login.lock"
        except OSError:
            pass
    if live_pid is not None and os.path.exists(f"/proc/{live_pid}"):
        try:
            cmd_b = open(f"/proc/{live_pid}/cmdline", "rb").read()
        except OSError:
            cmd_b = b""
        try:
            env_parts = set(open(f"/proc/{live_pid}/environ", "rb").read().split(b"\x00"))
        except OSError:
            env_parts = set()
        if any(p.startswith(b"DISPLAY=:") and (p == b"DISPLAY=:98" or p == b"DISPLAY=:0" or (p[9:].isdigit() and 220 <= int(p[9:]) <= 239)) for p in env_parts) or (b"--remote-debugging-port=" in cmd_b and b"--headless" not in cmd_b):
            return True, f"interactive_pid={live_pid}"
    return False, ""


def _safe_clean_singleton(pdir: str, log=None) -> None:
    """Remove stale Chromium Singleton locks without SIGKILLing live SQLite writers or :98 desktop sessions."""
    slock = os.path.join(pdir, "SingletonLock")
    live_pid = None
    if os.path.islink(slock):
        try:
            target = os.readlink(slock)
            m = re.search(r"-(\d+)$", target)
            if m and os.path.exists(f"/proc/{m.group(1)}"):
                pid_c = int(m.group(1))
                try:
                    argv = open(f"/proc/{pid_c}/cmdline", "rb").read()
                except OSError:
                    argv = b""
                if f"--user-data-dir={os.path.realpath(pdir)}".encode() in argv or f"--user-data-dir={pdir}".encode() in argv or not argv:
                    live_pid = pid_c
        except OSError:
            pass
    _busy_desk, _busy_why = _desktop_session_holds_profile(pdir, live_pid)
    if _busy_desk:
        raise RuntimeError(f"profile {os.path.basename(pdir)} busy in interactive desktop session ({_busy_why})")
    if _gws is not None and hasattr(_gws, "assert_profile_not_agui_locked"):
        _gws.assert_profile_not_agui_locked(pdir, live_pid=live_pid, log=log)
    if live_pid is not None:
        try:
            subprocess.run(["pkill", "-TERM", "-f", "--", f"--user-data-dir={pdir}"], check=False)
            for _ in range(15):
                if not os.path.exists(f"/proc/{live_pid}"):
                    break
                time.sleep(0.2)
            if os.path.exists(f"/proc/{live_pid}"):
                subprocess.run(["pkill", "-KILL", "-f", "--", f"--user-data-dir={pdir}"], check=False)
                time.sleep(0.3)
        except Exception as e:
            if log: log.warning("stop stale chrome pid=%s failed: %s", live_pid, e)
    for lock_name in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
        lock_file = os.path.join(pdir, lock_name)
        if os.path.lexists(lock_file):
            try:
                os.unlink(lock_file)
            except Exception as e:
                if log: log.warning("pre-clean lock %s failed: %s", lock_file, e)


def chrome_path() -> str | None:
    for c in ("/opt/google/chrome/chrome", "/usr/bin/google-chrome", "/usr/bin/chromium-browser", "/usr/bin/chromium"):
        if os.path.exists(c):
            return c
    return None


def use_system_chrome(mode: str, setting: str | None = None) -> bool:
    """Use installed Chrome for headed sessions unless explicitly disabled."""
    if setting is None:
        setting = os.environ.get("CHATGPTWEB_USE_CHROME", "")
    setting = setting.strip().lower()
    if setting in {"0", "false", "no", "off"}:
        return False
    if setting in {"1", "true", "yes", "on"}:
        return True
    return mode in ("xvfb", "headful")


def get_mode(acct: str) -> str:
    forced = os.environ.get("CHATGPTWEB_MODE")
    if forced:
        return forced.strip().lower()
    return "headless"


def launch_xvfb(start_num: int, max_tries: int = 15):
    """Launch Xvfb with stale socket cleanup and port retry."""
    for i in range(max_tries):
        num = start_num + i
        disp = f":{num}"
        sock_path = f"/tmp/.X11-unix/X{num}"
        lock_path = f"/tmp/.X{num}-lock"
        if os.path.exists(lock_path):
            try:
                with open(lock_path, "r") as f:
                    pid_str = f.read().strip()
                if pid_str.isdigit() and not os.path.exists(f"/proc/{pid_str}"):
                    os.unlink(lock_path)
                    if os.path.exists(sock_path):
                        os.unlink(sock_path)
            except Exception:
                pass
        if os.path.exists(sock_path) and not os.path.exists(lock_path):
            try:
                os.unlink(sock_path)
            except Exception:
                pass
        try:
            proc = subprocess.Popen(
                ["Xvfb", disp, "-screen", "0", "1366x900x24", "-nolisten", "tcp"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL
            )
            t0 = time.monotonic()
            while time.monotonic() - t0 < 3.0:
                if proc.poll() is not None:
                    break
                if os.path.exists(sock_path):
                    return proc, disp, num
                time.sleep(0.15)
            if proc.poll() is None:
                proc.terminate()
                try: proc.wait(timeout=1)
                except Exception: proc.kill()
        except Exception:
            pass
    return None, os.environ.get("DISPLAY", ":0"), None


class ChatGPT:
    """ChatGPT Web driver using Playwright."""
    donut = None

    def __init__(self, acct, mode=None, log=None, proxy=None):
        self.acct = acct
        self.mode = mode or get_mode(acct)
        self.log = log
        self._explicit_proxy = bool(proxy)
        self.proxy = proxy or PROXY
        self.active_proxy = self.proxy
        self.pw = self.ctx = self.page = self.xvfb = None
        self.disp_num = None
        self.lockf = None
        self.applied = {}
        self.last = {}
        self._model_at = 0.0
        self._model_cur = ""
        self._cached_plan = ""
        self._armed_conv_urls = set()
        self._retried_ready = False
        self._tabs = {}
        self._tab_order = []
        self._busy_tabs = set()
        self.donut = None          # donut_runtime.DonutSession when CHATGPTWEB_BROWSER=donut
        self.donut_port = None
        self._use_donut = use_donut_browser()

    def _use_tab(self, tab_key=None):
        """Bind self.page to the dedicated tab for `tab_key` when running with a Playwright context."""
        if not tab_key or self.ctx is None:
            return self.page
        p = self._tabs.get(tab_key)
        if p is not None:
            try:
                if not p.is_closed():
                    if tab_key in self._tab_order:
                        self._tab_order.remove(tab_key)
                    self._tab_order.append(tab_key)
                    self.page = p
                    return p
            except Exception:
                pass
            self._tabs.pop(tab_key, None)
        if tab_key in self._tab_order:
            self._tab_order.remove(tab_key)
        assigned = {id(pg) for pg in self._tabs.values()}
        if self.page is not None and id(self.page) not in assigned:
            try:
                if not self.page.is_closed():
                    self._tabs[tab_key] = self.page
                    self._tab_order.append(tab_key)
                    return self.page
            except Exception:
                pass
        max_tabs = max(2, int(os.environ.get("MCP_BRIDGE_MAX_TABS_PER_BROWSER", "8")))
        while len(self._tabs) >= max_tabs and self._tab_order:
            evict_key = next((k for k in self._tab_order if k != tab_key and k not in self._busy_tabs), None)
            if evict_key is None:
                break
            self._tab_order.remove(evict_key)
            old_p = self._tabs.pop(evict_key, None)
            if old_p is not None and len(self._tabs) >= 1:
                try:
                    if not old_p.is_closed():
                        old_p.close()
                except Exception:
                    pass
        p = self.ctx.new_page()
        self._tabs[tab_key] = p
        self._tab_order.append(tab_key)
        self.page = p
        return p

    def start(self, headful=False):
        # Default: attach to persistent Donut/Wayfern CDP (login cookies already there).
        # Fallback: Playwright + system Chrome on profiles/acctN when CHATGPTWEB_BROWSER=playwright.
        self._use_donut = use_donut_browser()
        if self._use_donut and not headful:
            return self._start_donut()
        try:
            from patchright.sync_api import sync_playwright
            using_patchright = True
        except ImportError:
            from playwright.sync_api import sync_playwright
            using_patchright = False
        pdir = profile_dir(self.acct)
        os.makedirs(pdir, mode=0o700, exist_ok=True)
        if _gws is not None and hasattr(_gws, "assert_profile_not_agui_locked"):
            _gws.assert_profile_not_agui_locked(pdir, log=self.log)
        lock_root = os.path.dirname(pdir)
        os.makedirs(lock_root, mode=0o700, exist_ok=True)
        self.lockf = open(os.path.join(lock_root, self.acct + ".lock"), "w")
        fcntl.flock(self.lockf, fcntl.LOCK_EX)
        try:
            env = dict(os.environ)
            if headful:
                env.setdefault("DISPLAY", ":0")
                env.setdefault("XAUTHORITY", "/run/user/1000/gdm/Xauthority")
            headless = not headful and self.mode == "headless"
            if not headful and self.mode == "xvfb":
                base_disp = 110 + (sum(map(ord, self.acct)) % 40)
                self.xvfb, disp, self.disp_num = launch_xvfb(base_disp)
                env["DISPLAY"] = disp
                env.pop("XAUTHORITY", None)
            self.pw = sync_playwright().start()
            chrome_args = [
                "--disable-blink-features=AutomationControlled",
                "--password-store=basic",
                "--use-mock-keychain",
                "--no-first-run",
                "--no-default-browser-check",
                "--hide-crash-restore-bubble",
                "--no-sandbox",
                "--disable-dev-shm-usage",
                "--disable-gpu",
                "--enable-unsafe-swiftshader",
                "--disable-features=BoundSessionCredentials",
            ]
            ignore_args = ["--enable-automation"]
            if headful or os.environ.get("CHATGPTWEB_ALLOW_EXTENSIONS", "").strip().lower() in ("1", "true", "yes"):
                ignore_args.append("--disable-extensions")
            kw = dict(
                user_data_dir=pdir,
                headless=headless,
                env=env,
                locale="zh-CN",
                viewport=_acct_viewport(self.acct),
                args=chrome_args,
                ignore_default_args=ignore_args,
            )
            # Use configured CHATGPTWEB_PROXY (:7890) when it passes the 9KB full-MTU probe; otherwise auto-resolve a verified full-MTU port.
            active_proxy = self.proxy or PROXY
            use_slot_proxy = os.environ.get("CHATGPTWEB_USE_PINNED_SLOT_PROXY", "").strip().lower() in ("1", "true", "yes")
            if _gws is not None and not self._explicit_proxy:
                if not active_proxy or use_slot_proxy or not _gws._is_proxy_alive_cached(active_proxy, pool="chatgpt-web"):
                    resolved_px = _gws.resolve_proxy_for_pool_account(
                        Path(_ROOT_DIR), "chatgpt-web", self.acct, fallback_proxy=active_proxy or "http://127.0.0.1:7890"
                    )
                    if resolved_px:
                        active_proxy = resolved_px
            self.active_proxy = active_proxy
            _vault_seed_cookies = []
            if _gws is not None:
                _vault_seed_cookies = _gws.prepare_v10_profile_cookies(
                    Path(_ROOT_DIR), "chatgpt-web", self.acct, Path(pdir), proxy_url=active_proxy or ""
                )
            if active_proxy:
                kw["proxy"] = {"server": active_proxy, "bypass": "127.0.0.1,localhost"}
            if (using_patchright or use_system_chrome(self.mode)) and chrome_path():
                kw["executable_path"] = chrome_path()
            _safe_clean_singleton(pdir, log=self.log)
            kw.setdefault("timeout", 45000)
            try:
                self.ctx = self.pw.chromium.launch_persistent_context(**kw)
            except Exception as launch_exc:
                if is_disk_full_error(launch_exc):
                    cleaned = cleanup_stale_browser_tmp(min_age_sec=600)
                    if self.log:
                        self.log.warning(
                            "launch_persistent_context hit ENOSPC (cleaned=%d, free_mb=%d): %s",
                            cleaned, disk_free_mb("/tmp"), launch_exc,
                        )
                    _safe_clean_singleton(pdir, log=self.log)
                    try:
                        self.ctx = self.pw.chromium.launch_persistent_context(**kw)
                    except Exception as retry_exc:
                        if is_disk_full_error(retry_exc):
                            raise RuntimeError(
                                f"ENOSPC: disk full launching browser (/tmp free {disk_free_mb('/tmp')}MB): {retry_exc}"
                            ) from retry_exc
                        raise
                elif _quarantine_sync_data(pdir, log=self.log):
                    _safe_clean_singleton(pdir, log=self.log)
                    self.ctx = self.pw.chromium.launch_persistent_context(**kw)
                else:
                    raise launch_exc
            if self.log:
                self.log.info("browser engine=%s chrome=%s acct=%s ud=%s", "patchright" if using_patchright else "playwright", kw.get("executable_path", "bundled"), self.acct, pdir)
            if _vault_seed_cookies:
                try:
                    existing_names = {c.get("name") for c in (self.ctx.cookies() or []) if "google." in str(c.get("domain") or "")}
                    if not ({"SID", "__Secure-1PSID", "__Secure-3PSID"} & existing_names):
                        self.ctx.add_cookies(_vault_seed_cookies)
                except Exception:
                    pass
            if _gws is not None and hasattr(_gws, "trim_startup_extra_pages"):
                _gws.trim_startup_extra_pages(self.ctx, max_keep=1)
            self.page = self.ctx.pages[0] if self.ctx.pages else self.ctx.new_page()
            # CF clearance graft (same egress): only fill in missing chatgpt.com cookies.
            try:
                graft = os.environ.get("CHATGPTWEB_GRAFT_CF", "")
                if graft and os.path.exists(graft):
                    have = {c.get("name") for c in self.ctx.cookies() if "chatgpt.com" in (c.get("domain") or "")}
                    if "cf_clearance" not in have:
                        import json as _json
                        seeds = _json.load(open(graft))
                        seeds = [c for c in seeds if "chatgpt.com" in (c.get("domain") or "")]
                        if seeds:
                            self.ctx.add_cookies(seeds)
                            if self.log: self.log.info("CF graft %d cookies -> %s", len(seeds), self.acct)
            except Exception as e:
                if self.log: self.log.warning("CF graft failed: %s", e)
            return self
        except Exception:
            self.close()
            raise

    def close(self):
        self._cached_plan = ""
        if hasattr(self, "_armed_conv_urls"):
            self._armed_conv_urls.clear()
        if self.donut is not None:
            try:
                self.donut.close()
            except Exception:
                pass
            self.donut = None
            # Leave Wayfern/Donut running so the next ask reuses the same profile.
            self.page = self.ctx = self.pw = None
            if self.lockf:
                try:
                    fcntl.flock(self.lockf, fcntl.LOCK_UN)
                    self.lockf.close()
                except Exception:
                    pass
                self.lockf = None
            return
        import signal, threading
        _pdir_kill = profile_dir(self.acct)
        _xvfb_kill = self.xvfb
        def _force_kill_hung():
            _sl = os.path.join(_pdir_kill, "SingletonLock")
            try:
                _tgt = os.readlink(_sl) if os.path.islink(_sl) else ""
                _m = re.search(r"-(\d+)$", _tgt)
                if _m and int(_m.group(1)) != os.getpid():
                    os.kill(int(_m.group(1)), signal.SIGKILL)
            except Exception:
                pass
            _needle = f"--user-data-dir={_pdir_kill}"
            try:
                for _ent in os.scandir("/proc"):
                    if not _ent.name.isdigit() or int(_ent.name) == os.getpid():
                        continue
                    try:
                        _cmd = Path(_ent.path, "cmdline").read_bytes().replace(b"\x00", b" ").decode("utf-8", "ignore")
                        if _needle in _cmd:
                            os.kill(int(_ent.name), signal.SIGKILL)
                    except Exception:
                        pass
            except Exception:
                pass
            if _xvfb_kill is not None:
                try:
                    _xvfb_kill.kill()
                except Exception:
                    pass
        _watchdog = threading.Timer(float(os.environ.get("CHATGPTWEB_CLOSE_TIMEOUT_SEC", "4.0")), _force_kill_hung)
        _watchdog.daemon = True
        _watchdog.start()
        try:
            for f in (lambda: self.ctx and self.ctx.close(),
                      lambda: self.pw and self.pw.stop()):
                try: f()
                except Exception: pass
        finally:
            _watchdog.cancel()
        if self.xvfb:
            try:
                self.xvfb.terminate()
                self.xvfb.wait(timeout=2)
            except Exception:
                try: self.xvfb.kill()
                except Exception: pass
            self.xvfb = None
        if self.disp_num is not None:
            for p in (f"/tmp/.X11-unix/X{self.disp_num}", f"/tmp/.X{self.disp_num}-lock"):
                if os.path.exists(p):
                    try: os.unlink(p)
                    except Exception: pass
            self.disp_num = None
        self.pw = self.ctx = self.page = None
        self._tabs.clear()
        self._tab_order.clear()
        self._busy_tabs.clear()
        pdir = profile_dir(self.acct)
        slock = os.path.join(pdir, "SingletonLock")
        if os.path.islink(slock) or os.path.exists(slock):
            try: os.unlink(slock)
            except Exception: pass
        if self.lockf:
            try:
                fcntl.flock(self.lockf, fcntl.LOCK_UN)
                self.lockf.close()
            except Exception: pass
            self.lockf = None

    def snapshot(self):
        if self.donut is not None:
            return self.donut.snapshot()
        return self.page.evaluate(SNAP_JS, [RESP, STOP])

    def page_error(self) -> str:
        """Return a short description of a browser-level network error page, or '' when the page is fine."""
        try:
            if self.donut is not None:
                url = self.donut.url or ""
                if url.startswith("chrome-error://") or "chromewebdata" in url:
                    return "chrome_error_page:%s" % url[:60]
                body = self.donut.body_text(600)
                m = re.search(r"net::ERR_[A-Z_]+|ERR_[A-Z_]+|This site can'?t be reached|无法访问此网站|该网页无法正常运作", body)
                return m.group(0) if m else ""
            url = getattr(self.page, "url", "") or ""
            if url.startswith("chrome-error://") or "chromewebdata" in url:
                return "chrome_error_page:%s" % url[:60]
            flags = self.page.evaluate("""() => {
                const body = document.body ? document.body.innerText.slice(0, 600) : '';
                const m = body.match(/net::ERR_[A-Z_]+|ERR_[A-Z_]+|This site can'?t be reached|无法访问此网站|该网页无法正常运作/);
                return {err: !!document.querySelector('#main-frame-error'), text: m ? m[0] : ''};
            }""")
            if flags.get("err"):
                return "chrome_error_page:%s" % (flags.get("text") or "main-frame-error")
            return flags.get("text") or ""
        except Exception:
            return ""

    def click_retry(self) -> bool:
        """Click the in-page 重试/Retry button (账户已切换 / Something went wrong 的自愈入口)."""
        if not self.page:
            return False
        for sel in ("button:has-text('重试')", "button:has-text('Retry')", "button:has-text('Try again')",
                    "[data-testid='retry-button']", "[data-testid*='retry']"):
            try:
                loc = self.page.locator(sel)
                n = loc.count()
                for i in range(n - 1, max(-1, n - 4), -1):
                    el = loc.nth(i)
                    try:
                        if el.is_visible() and el.is_enabled():
                            el.click(timeout=4000)
                            if self.log: self.log.info("clicked 重试 via %s", sel)
                            return True
                    except Exception:
                        continue
            except Exception:
                continue
        return False

    def _focus_composer(self, box=None) -> None:
        if box is not None:
            try:
                box.click(timeout=1500, force=True)
            except Exception:
                pass
            try:
                box.focus(timeout=2000)
            except Exception:
                pass
        try:
            self.page.evaluate(_composer_js("""
                const el = _cgFindComposer();
                if (el) { el.focus(); }
            """))
        except Exception:
            pass

    def _wake_composer_events(self) -> None:
        try:
            self.page.evaluate(_composer_js("""
                const el = _cgFindComposer();
                if (!el) return;
                el.dispatchEvent(new Event('input', { bubbles: true }));
                el.dispatchEvent(new Event('change', { bubbles: true }));
                el.dispatchEvent(new InputEvent('input', { bubbles: true, inputType: 'insertText' }));
            """))
        except Exception:
            pass

    def composer_text(self) -> str:
        """Current text left in the compose box (empty means the prompt really left the composer)."""
        try:
            return (self.page.evaluate(_composer_js("""
                const el = _cgFindComposer();
                return ((el && (el.innerText || el.value)) || '').trim();
            """)) or "")
        except Exception:
            return ""

    def send_ready(self) -> bool:
        """Composer holds text AND the send button is actually enabled (app shell finished hydrating)."""
        try:
            return bool(self.page.evaluate(_composer_js("""
                const el = _cgFindComposer();
                const txt = ((el && (el.innerText || el.value)) || '').trim();
                const b = _cgFindSendBtn(el);
                const enabled = !!(b && !b.disabled && b.getAttribute('aria-disabled') !== 'true');
                return !!(txt && enabled);
            """)))
        except Exception:
            return False

    _send_ready = send_ready   # 兼容旧调用名

    def _arm_and_type(self, box, prompt, deadline=30):
        """新版 ChatGPT 前端（2026-11-02 Codex 应用壳）输入链路。

        两个硬约束（实测 acct2/acct4/acct5/acct6）：
          1. `fill()` / `insert_text()` 只改 DOM，编辑器（ProseMirror）文档状态仍是空的 →
             发送按钮永远 disabled，强拆 disabled 点下去也不会提交，整轮白等到超时；
          2. 应用壳启动完成前（约 10s），真键盘输入也进不了编辑器状态。
        做法：用 1 个字符真敲探测「可输入窗口」，探针用 Ctrl+A/Backspace 清掉，
        再真键盘敲全文；最后校验正文长度是否一致。返回 composer 是否就绪。
        """
        try:
            old_ui = bool(self.page.evaluate(_composer_js("""
                const el = _cgFindComposer();
                return !!(el && (el.tagName === 'TEXTAREA' || el.id === 'pending-home-input'));
            """)))
            if old_ui:
                # 老前端（textarea / pending-home-input）用 fill 就能点亮发送按钮，别浪费时间探针
                return False
        except Exception:
            pass
        cur_conv_url = (getattr(self.page, "url", "") or "").split("?", 1)[0].rstrip("/")
        armed_set = getattr(self, "_armed_conv_urls", None)
        if armed_set is None:
            armed_set = set()
            self._armed_conv_urls = armed_set
        armed_key = (id(self.page), cur_conv_url)
        if prompt and "/c/" in cur_conv_url and armed_key in armed_set:
            t0_fast = time.monotonic()
            if self._insert_verified(box, prompt) and self.send_ready():
                if self.log:
                    self.log.info("kbd_insert fast-armed done (len=%d in %.2fs)", len(prompt), time.monotonic() - t0_fast)
                return True
            armed_set.discard(armed_key)
        t_end = time.monotonic() + deadline
        armed = False
        while time.monotonic() < t_end:
            try:
                cur_probe = (self.composer_text() or "").strip()
                if not cur_probe:
                    self._focus_composer(box)
                    self.page.keyboard.type("x", delay=5)
                    time.sleep(0.3)
                else:
                    self._wake_composer_events()
                    time.sleep(0.2)
                if self.send_ready():
                    armed = True
                    break
                self._clear_composer()
            except Exception:
                pass
            time.sleep(0.6)
        if not armed:
            if self.log: self.log.warning("composer never armed within %ds", deadline)
            self._clear_composer()
            return False
        self._clear_composer()
        if not prompt:
            return True
        t0 = time.monotonic()
        if self._insert_verified(box, prompt):
            if "/c/" in cur_conv_url:
                armed_set.add(armed_key)
            if self.log:
                self.log.info("kbd_insert done (len=%d in %.1fs)", len(prompt), time.monotonic() - t0)
            return True
        if self._type_verified(prompt) if len(prompt) <= 1500 else False:
            ok_ready = self.send_ready()
            if ok_ready and "/c/" in cur_conv_url:
                armed_set.add(armed_key)
            if self.log:
                self.log.info("kbd_type done (len=%d in %.1fs)", len(prompt), time.monotonic() - t0)
            return ok_ready
        if self.log:
            self.log.warning("kbd_type could not keep text intact (composer=%d chars)", len(self.composer_text() or ""))
        return False

    def _composer_matches(self, want: str) -> bool:
        """Compare composer content to want with bounded tolerance and strict truncation/double-paste guards."""
        got = (self.composer_text() or "").strip()
        want = (want or "").strip()
        if not want:
            return not got
        if got == want:
            return True
        ng, nw = _norm_text(got), _norm_text(want)
        if not nw:
            return bool(got)
        if ng == nw:
            return True
        tol = max(3, min(80, int(len(nw) * 0.01)))
        if abs(len(ng) - len(nw)) <= tol and len(ng) <= int(len(nw) * 1.1) + 3:
            if len(nw) <= 40 or (ng[:16] == nw[:16] and ng[-16:] == nw[-16:]):
                return True
        return False

    def _paste_chunks(self, want: str) -> bool:
        paste_chunk_size = 4500
        for idx in range(0, len(want), paste_chunk_size):
            chunk = want[idx : idx + paste_chunk_size]
            ok_chunk = self.page.evaluate(
                _composer_js_arg("arg", """
                    const {text, toEnd} = arg;
                    const el = _cgFindComposer();
                    if (!el) return false;
                    el.focus();
                    if (toEnd && el.isContentEditable) {
                        const sel = window.getSelection();
                        const range = document.createRange();
                        range.selectNodeContents(el);
                        range.collapse(false);
                        sel.removeAllRanges();
                        sel.addRange(range);
                    }
                    const dt = new DataTransfer();
                    dt.setData('text/plain', text);
                    const ev = new ClipboardEvent('paste', { bubbles: true, cancelable: true, clipboardData: dt });
                    el.dispatchEvent(ev);
                    return true;
                """),
                {"text": chunk, "toEnd": idx > 0},
            )
            if not ok_chunk:
                return False
            if idx + paste_chunk_size < len(want):
                time.sleep(0.08)
        return True

    def _wake_after_insert(self, want: str) -> bool:
        if not self._composer_matches(want):
            return False
        if self.send_ready():
            return True
        self._wake_composer_events()
        time.sleep(0.15)
        if self._composer_matches(want) and self.send_ready():
            return True
        self.page.keyboard.press("End")
        self.page.keyboard.type(" ", delay=5)
        self.page.keyboard.press("Backspace")
        time.sleep(0.2)
        return bool(self._composer_matches(want) and self.send_ready())

    def _insert_verified(self, box, prompt: str) -> bool:
        """Fast atomic CDP insert_text path after ProseMirror is armed."""
        want = (prompt or "").strip()
        if not want:
            return True
        if not self._clear_composer():
            return False
        try:
            self._focus_composer(box)
            # Fast synthetic clipboard paste avoids 40-80s keystroke latency on >400 char DSH prompts.
            # Chunk <= 4500 chars per paste event so ChatGPT Web never auto-converts >10k pastes into an attachment.
            if len(want) > 400:
                try:
                    if self._paste_chunks(want):
                        time.sleep(0.3)
                        if self._wake_after_insert(want):
                            return True
                except Exception:
                    pass
                self._clear_composer()
                self._focus_composer(box)
            # Chunked insert_text avoids ProseMirror cursor drift and >10k stalls.
            ins_chunk_size = 4500
            for idx in range(0, len(want), ins_chunk_size):
                self.page.keyboard.insert_text(want[idx : idx + ins_chunk_size])
                if idx + ins_chunk_size < len(want):
                    time.sleep(0.08)
            time.sleep(0.2)
            if self._wake_after_insert(want):
                return True
            if len(want) <= 400:
                self._clear_composer()
                self._focus_composer(box)
                try:
                    if self._paste_chunks(want):
                        time.sleep(0.25)
                        if self._wake_after_insert(want):
                            return True
                except Exception:
                    pass
            if self.log:
                got_len = len((self.composer_text() or "").strip())
                self.log.warning(
                    "kbd_insert mismatch/not_ready (want=%d got=%d send_ready=%s)",
                    len(want), got_len, self.send_ready(),
                )
        except Exception as e:
            if self.log:
                self.log.warning("kbd_insert failed: %s", e)
        self._clear_composer()
        return False

    def _clear_composer(self) -> bool:
        """清空输入框，并确认真的空了。

        2026-11-02 实测事故：重打前 Control+a 没选中全部（焦点在 ProseMirror 段落里），
        Backspace 只删了一段，第二次 typing 直接把正文变成两倍（want 2139 → got 3997），
        如果这时候发出去就是重复一遍 prompt。这里清空后必须读回空串，否则用 JS 硬清。
        """
        try:
            if not (self.composer_text() or "").strip():
                return True
        except Exception:
            pass
        try:
            self.page.evaluate(_composer_js("""
                const el = _cgFindComposer();
                if (el) { el.focus(); }
            """))
            self.page.keyboard.press("Control+a")
            self.page.keyboard.press("Backspace")
        except Exception:
            pass
        time.sleep(0.25)
        if not (self.composer_text() or "").strip():
            return True
        try:
            self.page.evaluate(_composer_js("""
                const el = _cgFindComposer();
                if (!el) return;
                if (el.tagName === 'TEXTAREA') { el.value = ''; }
                else { el.innerHTML = '<p><br></p>'; }
                el.dispatchEvent(new InputEvent('input', {bubbles: true, inputType: 'deleteContentBackward'}));
                el.dispatchEvent(new Event('change', {bubbles: true}));
            """))
            time.sleep(0.3)
        except Exception:
            pass
        return not (self.composer_text() or "").strip()

    def _type_verified(self, prompt, attempts=3):
        """真键盘把正文敲进编辑器，并校验长度。

        坑（2026-11-02 实测）：`keyboard.type` 遇到换行会按 Enter → 编辑器把前半段直接发出去，
        正文丢一半（want 2120 got 349）。所以按行切分，行间用 Shift+Enter 换行。
        delay=0 在长文本下也会丢字，逐级放慢。
        """
        want = (prompt or "").strip()
        # Never spend 5-15+ minutes running char-by-char delay=12/15ms loops on huge prompts.
        plans = ((0, 0, 0),) if len(want) > 800 else ((0, 0, 0), (12, 0, 0), (15, 300, 0.15))
        lines = want.split("\n")
        for delay, chunk, pause in plans[:attempts]:
            if not self._clear_composer():
                if self.log: self.log.warning("composer not empty before typing; will try anyway")
            try:
                for idx, line in enumerate(lines):
                    if line:
                        if chunk:
                            for i in range(0, len(line), chunk):
                                self.page.keyboard.type(line[i:i + chunk], delay=delay)
                                time.sleep(pause)
                        else:
                            self.page.keyboard.type(line, delay=delay)
                    if idx < len(lines) - 1:
                        self.page.keyboard.press("Shift+Enter")
                time.sleep(0.5)
            except Exception as e:
                if self.log: self.log.warning("typing plan (delay=%d chunk=%d) failed: %s", delay, chunk, e)
                continue
            got = (self.composer_text() or "").strip()
            ng, nw = _norm_text(got), _norm_text(want)
            if self._composer_matches(want):
                if ng != nw and self.log:
                    self.log.info("accepting near-identical composer text (%d/%d chars)", len(ng), len(nw))
                return True
            if self.log:
                self.log.warning("typed text mismatch (want %d chars, got %d, delay=%d chunk=%d)",
                                 len(want), len(got), delay, chunk)
        return False

    def _first(self, sels, timeout=15000):
        t0 = time.monotonic()
        expanded: list[str] = []
        for s in sels:
            if s not in expanded:
                expanded.append(s)
        for s in sels:
            stripped = s.replace(":visible", "").strip()
            if stripped and stripped not in expanded:
                expanded.append(stripped)
        while (time.monotonic() - t0) * 1000 < timeout:
            if not self.page or (hasattr(self.page, "is_closed") and self.page.is_closed()):
                raise RuntimeError("Target page, context or browser has been closed")
            for s in expanded:
                try:
                    loc = self.page.locator(s)
                    cnt = loc.count()
                    for idx in range(cnt - 1, -1, -1):
                        cand = loc.nth(idx)
                        if _loc_really_visible(cand):
                            return cand
                except Exception as exc:
                    if _is_target_closed_error(exc):
                        raise
            time.sleep(0.4)
        return None

    def set_thinking_mode(self, enabled=True):
        """Ensure ChatGPT thinking mode (brain icon) is enabled (管理员需求)."""
        if not self.page:
            return {"found": False}
        try:
            return self.page.evaluate("""(target) => {
                const btns = Array.from(document.querySelectorAll('button'));
                const thinkBtn = btns.find(b => {
                    const hasBrain = !!b.querySelector('svg use[href*="brain"], svg use[*|href*="brain"]');
                    const txt = (b.innerText || '').trim();
                    const aria = (b.getAttribute('aria-label') || '').trim();
                    return hasBrain || txt === '思考' || aria === '思考' || txt === 'Think' || aria === 'Think'
                        || txt === 'Thinking' || aria === 'Thinking';
                });
                if (!thinkBtn) return {found: false};
                const isPressed = thinkBtn.getAttribute('aria-pressed') === 'true';
                let clicked = false;
                if (target !== null && isPressed !== target) {
                    thinkBtn.click();
                    clicked = true;
                }
                return {found: true, pressed: thinkBtn.getAttribute('aria-pressed') === 'true', clicked};
            }""", enabled)
        except Exception as e:
            if self.log: self.log.warning("set_thinking_mode error: %s", e)
            return {"found": False, "error": str(e)}

    def plan(self) -> str:
        """当前账号档位：free / plus / pro / team（判断不了返回 ''）。"""
        cached = getattr(self, "_cached_plan", "")
        if cached:
            return cached
        try:
            body = self.page.evaluate("() => (document.body ? document.body.innerText : '')") or ""
        except Exception:
            return ""
        # 免费号正文里也会出现「升级至 Plus」，所以先判「免费版」
        tier = ""
        if re.search(r"(免费版|Free plan|Free trial|免费方案)", body):
            tier = "free"
        elif re.search(r"\bPro\b", body):
            tier = "pro"
        elif re.search(r"\bPlus\b", body):
            tier = "plus"
        elif re.search(r"\bTeam\b", body):
            tier = "team"
        if tier:
            self._cached_plan = tier
        return tier

    def _model_menu_items(self):
        return self.page.evaluate("""(sel) => {
            const vis = e => !!e && !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
            return Array.from(document.querySelectorAll(sel)).filter(vis).map((e, i) => {
                const txt = (e.innerText || '').trim().replace(/\\s+/g, ' ');
                return {i, t: txt.slice(0, 80),
                        d: e.getAttribute('aria-disabled') === 'true' || e.disabled === true,
                        checked: e.getAttribute('aria-checked') || e.getAttribute('aria-selected') || ''};
            }).filter(x => x.t);
        }""", MENU_ITEM)

    def ensure_model(self, want: str | None = None, level: str | None = None, force: bool = False):
        """确保用当前账号能用的最强模型（管理员 2026-11-02 要求）。

        做法：点开顶部模型下拉 → 枚举可选项 → 按 model_score 挑最高 → 点它 → 回读确认。
        免费号上被锁的项（带「升级」字样 / aria-disabled）直接排除；找不到下拉就安静跳过，
        绝不因为选模型把整轮搞挂。结果缓存 30 分钟（每个浏览器会话只做一次）。
        """
        now = time.time()
        if want and self._model_cur and want.strip().lower() in self._model_cur.lower():
            return self._model_cur
        if not force and self._model_at and now - self._model_at < 1800 and not want:
            return self._model_cur
        try:
            opened = self.page.evaluate("""(sels) => {
                const vis = e => !!e && !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
                const modelish = t => /(^|\\s)(chatgpt|gpt|o3|o4|自动|auto|模型|model)([\\s\\d.\\-]|$)/i.test(t);
                const cands = [];
                for (const s of sels) for (const e of document.querySelectorAll(s)) cands.push(e);
                const scored = cands.map(e => {
                    const r = e.getBoundingClientRect();
                    const t = (e.innerText || '').trim().replace(/\\s+/g, ' ');
                    const a = (e.getAttribute('aria-label') || '');
                    let sc = 0;
                    if (e.matches("[data-testid='model-switcher-dropdown-button']")) sc += 100;
                    if (/(模型|model)/i.test(a)) sc += 70;
                    else if (/(模型|model|gpt)/i.test(t)) sc += 60;
                    else if (modelish(t) && t.length <= 40) sc += 40;
                    // 位置只用来在「确实是模型按钮」的候选之间排序，绝不单独构成候选
                    if (sc > 0 && r.top >= 0 && r.top < 260) sc += 5;
                    if (sc > 0 && r.top > window.innerHeight * 0.55) sc += 3;
                    if (e.tagName !== 'BUTTON') sc -= 50;
                    return {e, sc, t};
                }).filter(x => x.sc > 0 && vis(x.e)).sort((a, b) => b.sc - a.sc);
                if (!scored.length) return null;
                const best = scored[0];
                best.e.click();
                return best.t.slice(0, 60);
            }""", MODEL_SWITCH)
            if not opened:
                if self.log: self.log.info("model switcher not found; keeping account default")
                self._model_at = now
                return ""
            time.sleep(0.9)
            items = self._model_menu_items()
            if not items:
                # 有些版本下拉是 div+button 结构，换宽松选择器再试一次
                items = self.page.evaluate("""() => {
                    const vis = e => !!e && !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
                    return Array.from(document.querySelectorAll('[role="menu"] *, [role="dialog"] *, [role="listbox"] *'))
                        .filter(e => /^(BUTTON|A|DIV|LI)$/.test(e.tagName) && vis(e) && (e.innerText || '').trim().length < 120)
                        .map((e, i) => ({i, t: (e.innerText || '').trim().replace(/\\s+/g, ' ').slice(0, 80),
                                         d: e.getAttribute('aria-disabled') === 'true' || e.disabled === true,
                                         checked: e.getAttribute('aria-checked') || ''}))
                        .filter(x => x.t && x.t.length > 1)
                        .slice(0, 60);
                }""")
            usable = [x for x in items if not x["d"] and not MODEL_LOCKED.search(x["t"])
                      and (model_score(x["t"]) > 5 or re.search(r"(gpt|o\d|chatgpt|模型)", x["t"], re.I))]
            if not usable:
                self.page.keyboard.press("Escape")
                if self.log:
                    self.log.warning("model menu has no usable option (items=%s); keeping default",
                                     [x["t"][:24] for x in items][:8])
                self._model_at = now
                return ""
            names = [x["t"] for x in usable]
            chosen = pick_best_model(names, want)
            if not chosen:
                self.page.keyboard.press("Escape")
                return ""
            target = next(x for x in usable if x["t"] == chosen)
            self.page.evaluate("""(args) => {
                const [sel, idx] = args;
                const vis = e => !!e && !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
                const items = Array.from(document.querySelectorAll(sel)).filter(vis);
                const e = items[idx];
                if (e) e.click();
            }""", [MENU_ITEM, target["i"]])
            time.sleep(0.7)
            self._model_cur = chosen.split("\n")[0].split(" / ")[0].strip()
            self._model_at = time.time()
            if self.log:
                self.log.info("model selected: %r (want=%r, candidates=%s)",
                              self._model_cur, want, [n[:28] for n in names][:6])
            return self._model_cur
        except Exception as e:
            if self.log: self.log.warning("ensure_model failed: %s", e)
            self._model_at = now
            return ""

    def wait_hydration(self, timeout=25):
        """Wait until input field mounts and async conversation loading finishes.
        - On home page ('https://chatgpt.com/'): input is textarea#pending-home-input.
        - On conversation page ('https://chatgpt.com/c/...'): input is ProseMirror div[contenteditable='true'].
        """
        if self.donut is not None:
            from donut_runtime import DonutBox
            t0 = time.monotonic()
            while time.monotonic() - t0 < timeout:
                try:
                    if self.donut.has_composer():
                        return DonutBox()
                except Exception:
                    try:
                        self.donut.reattach()
                    except Exception:
                        pass
                time.sleep(0.4)
            if self.log:
                self.log.warning("wait_hydration(donut) timed out after %ds", timeout)
            return None
        if not self.page or (hasattr(self.page, "is_closed") and self.page.is_closed()):
            return None
        t0 = time.monotonic()
        last_dbg = 0.0
        while time.monotonic() - t0 < timeout:
            if hasattr(self.page, "is_closed") and self.page.is_closed():
                if self.log:
                    self.log.warning("wait_hydration aborting immediately: page is closed")
                return None
            now_m = time.monotonic()
            try:
                res = self.page.evaluate("""() => {
                    const vis = e => !!e && (e.offsetWidth > 0 || e.offsetHeight > 0 || e.getClientRects().length > 0);
                    if (document.querySelector('#pending-conversation-input')) {
                        return { ready: false, reason: 'pending_conv' };
                    }
                    const ceAll = Array.from(document.querySelectorAll('div[contenteditable="true"].ProseMirror, div#prompt-textarea[contenteditable="true"], div[contenteditable="true"]'));
                    for (const ce of ceAll) {
                        if (vis(ce) && !ce.closest('main [data-testid^="conversation-turn"], article, [data-message-author-role]')) {
                            return { ready: true, mode: 'prosemirror' };
                        }
                    }
                    if (document.querySelector('#pending-home-input')) {
                        return { ready: false, reason: 'pending_home' };
                    }
                    const bodyTxt = document.body ? document.body.innerText : '';
                    const loading = /正在加载个人资料|Loading profile/i.test(bodyTxt);
                    const ta = document.querySelector('textarea#prompt-textarea');
                    if (ta && vis(ta) && !loading) {
                        return { ready: true, mode: 'textarea' };
                    }
                    return { ready: false, reason: loading ? 'loading_profile' : 'no_input', url: location.href, title: document.title, ins: Array.from(document.querySelectorAll('textarea, [contenteditable]')).map(e => ({t: e.tagName, id: e.id, ce: e.getAttribute('contenteditable'), w: e.offsetWidth, h: e.offsetHeight})), body: bodyTxt.slice(0, 120) };
                }""")
                if res.get("ready"):
                    mode = res.get("mode")
                    if mode == "textarea":
                        loc = self.page.locator("textarea#prompt-textarea")
                        if loc.count() and loc.first.is_visible():
                            return loc.first
                    else:
                        for ce_sel in (
                            "form div#prompt-textarea[contenteditable='true']",
                            "form div[contenteditable='true'].ProseMirror",
                            "div#prompt-textarea[contenteditable='true']",
                            "div[contenteditable='true'].ProseMirror",
                            "div[contenteditable='true']",
                        ):
                            loc = self.page.locator(ce_sel)
                            n = loc.count()
                            for idx in range(n - 1, -1, -1):
                                cand = loc.nth(idx)
                                if not _cand_really_visible(cand):
                                    continue
                                if hasattr(cand, "evaluate"):
                                    try:
                                        if cand.evaluate(f"e => !!(e.closest && e.closest({_COMPOSER_TURN_ANCESTOR!r}))"):
                                            continue
                                    except Exception:
                                        pass
                                return cand
                if self.log and (now_m - last_dbg) >= 5.0:
                    last_dbg = now_m
                    self.log.info("wait_hydration poll elapsed=%.1fs res=%s", now_m - t0, res)
                if (now_m - t0) >= 5.0 and res.get("reason") == "no_input":
                    b_head = res.get("body") or ""
                    u_cur = res.get("url") or ""
                    t_cur = res.get("title") or ""
                    if (now_m - t0) >= 8.0 and re.search(
                        r"请稍候|请验证您是真人|just a moment|verify you are human|checking your browser",
                        t_cur,
                        re.I,
                    ):
                        if self.log:
                            self.log.warning("wait_hydration breaking early on cf interstitial title=%r (elapsed=%.1fs)", t_cur, now_m - t0)
                        return None
                    if LOGGED_OUT.search(u_cur) or LOGGED_OUT_BODY.search(b_head):
                        if self.log:
                            self.log.info("wait_hydration breaking early on logged_out shell (elapsed=%.1fs)", now_m - t0)
                        return None
            except Exception as e:
                if _is_target_closed_error(e):
                    if self.log:
                        self.log.warning("wait_hydration aborting immediately on closed target (elapsed=%.1fs): %s", now_m - t0, e)
                    return None
                if self.log and (now_m - last_dbg) >= 5.0:
                    last_dbg = now_m
                    self.log.warning("wait_hydration eval err=%.1fs: %s", now_m - t0, e)
            time.sleep(0.6)
        if self.log:
            self.log.warning("wait_hydration timed out after %ds; returning None", timeout)
        return None

    def _cf_interstitial_title(self) -> str:
        """Cloudflare challenge title. The widget lives in a closed shadow root, so body text is empty."""
        try:
            title = self.page.title() or ""
        except Exception:
            return ""
        if re.search(r"请稍候|请验证您是真人|just a moment|verify you are human|checking your browser", title, re.I):
            return title
        return ""

    def open(self, url=None):
        if self.donut is not None:
            return self._open_donut(url)
        target = url or HOME_URL
        # Compare page URL to target even when url is None (new chat -> home).
        # Old `url and` forced a second Page.goto after every turn (~30-60s).
        cur = (getattr(self.page, "url", "") or "").rstrip("/")
        already_there = bool(self.page and cur and cur == target.rstrip("/"))
        # Fresh non-Project session (url=None) must never reuse an old /c/ or /g/ URL.
        if url is None and ("/c/" in cur or "/g/" in cur):
            already_there = False
        goto_ms = int(os.environ.get("CHATGPTWEB_GOTO_TIMEOUT_MS", "30000"))
        goto_wait = os.environ.get("CHATGPTWEB_WAIT_UNTIL", "commit")
        if not already_there:
            if hasattr(self, "_armed_conv_urls") and self.page is not None:
                pid_cur = id(self.page)
                self._armed_conv_urls = {k for k in self._armed_conv_urls if k[0] != pid_cur}
            net_fail = None
            for attempt in range(1, 4):
                try:
                    self.page.goto(target, wait_until=goto_wait, timeout=goto_ms)
                    net_fail = None
                    break
                except Exception as e:
                    is_nav_to = _is_navigation_timeout(e)
                    if not (is_network_error(e) or is_nav_to):
                        raise
                    net_fail = e
                    if is_nav_to and attempt >= 2:
                        break
                    if attempt < 3:
                        time.sleep(1.5)
            alt_proxy = BACKUP_PROXY
            if net_fail is not None and _gws is not None:
                try:
                    _gws.invalidate_proxy_cache(self.active_proxy or "")
                    alt_proxy = _gws._pick_healthy_fallback_proxy(
                        BACKUP_PROXY, pool="chatgpt-web", exclude_proxy=(self.active_proxy or "")
                    ) or BACKUP_PROXY
                except Exception:
                    alt_proxy = BACKUP_PROXY
            if net_fail is not None and self.active_proxy != alt_proxy and alt_proxy:
                if self.log:
                    self.log.warning("primary proxy %s failed (%s), switching to backup proxy %s",
                                     self.active_proxy, net_fail, alt_proxy)
                self.close()
                self._explicit_proxy = True
                self.proxy = alt_proxy
                self.start()
                try:
                    self.page.goto(target, wait_until=goto_wait, timeout=goto_ms)
                    net_fail = None
                except Exception as e2:
                    if not (is_network_error(e2) or _is_navigation_timeout(e2)):
                        raise
                    net_fail = e2
            if net_fail is not None:
                # 2026-11-01：代理/线路全断时不要抛异常冒泡（旧行为会让整个 job 崩掉、连提示都不发），
                # 统一返回 network_error，由 relay 计一次「不计罚」失败并给用户正确的文案。
                if self.log:
                    self.log.warning("goto failed (network, all proxies): %s: %s",
                                     type(net_fail).__name__, str(net_fail)[:200])
                return "network_error", None, {"url": target, "body": "", "pagerr": True}
        hy_total = int(os.environ.get("CHATGPTWEB_HYDRATION_TIMEOUT", "45"))
        box = self.wait_hydration(timeout=min(20, hy_total))
        # 标题停在「请稍候 / Just a moment」时正文是空的，旧逻辑会把它当成线路抖动，
        # 再空等两轮 reload（每轮 30-60s），Slack 上像没回复。这是全账号共用的出口问题，
        # 不能记成 captcha（那会把号打进 6 小时 invalid）。
        cf_title = self._cf_interstitial_title()
        if box is None and cf_title:
            if self.log:
                self.log.warning("cloudflare interstitial title=%r; skip reloads", cf_title)
            return "cf_wall", None, {"url": getattr(self.page, "url", "") or target, "body": "", "title": cf_title}
        if box is None:
            try:
                snap0 = self.snapshot()
                if classify(snap0, has_input=False) == "logged_out":
                    snap_url = (snap0.get("url") or "").lower()
                    snap_body = (snap0.get("body") or "").lower()
                    hard_logged_out = (
                        "/auth/login" in snap_url
                        or "auth.openai.com" in snap_url
                        or "accounts.google.com" in snap_url
                        or "登录会话已过期" in snap_body
                        or "session expired" in snap_body
                        or "session has expired" in snap_body
                        or "please log in again" in snap_body
                    )
                    if not hard_logged_out:
                        if self.log:
                            self.log.warning("soft logged_out signal on %s; waiting extra hydration", snap_url or target)
                        extra_box = self.wait_hydration(timeout=min(12, max(5, hy_total - 20)))
                        if extra_box is not None:
                            box = extra_box
                        else:
                            snap0 = self.snapshot()
                    if box is None and classify(snap0, has_input=False) == "logged_out":
                        if self.log:
                            self.log.warning("logged_out page detected after initial hydration; skip reloads")
                        return "logged_out", None, snap0
            except Exception:
                pass
        if box is None:
            remain = hy_total - 20
            if remain > 0:
                box = self.wait_hydration(timeout=remain)
        # 2026-11-01 事故修复：TLS 抖动 / CF 拦截会让 compose 一直挂不上去，
        # 旧代码此时直接返回 unsupported。这里先做「重新 goto + 再等 hydration」，
        # 把可自愈的线路抖动救回来；仍然失败才按实际证据分类（多为 network_error）。
        if box is None:
            if not self.page or (hasattr(self.page, "is_closed") and self.page.is_closed()):
                raise RuntimeError("Target page, context or browser has been closed")
            cf_title2 = self._cf_interstitial_title()
            if cf_title2:
                if self.log:
                    self.log.warning("cloudflare interstitial title=%r before reload loop; skip reloads", cf_title2)
                return "cf_wall", None, {"url": getattr(self.page, "url", "") or target, "body": "", "title": cf_title2}
            err = self.page_error()
            net_retry_fail = None
            for attempt in range(2):
                if self.log:
                    self.log.warning("compose missing after goto (net_err=%r, try %d/2); reloading page", err, attempt + 1)
                time.sleep(1.5 + attempt)
                try:
                    self.page.goto(target, wait_until=goto_wait, timeout=goto_ms)
                    net_retry_fail = None
                except Exception as e:
                    if _is_target_closed_error(e):
                        raise
                    if self.log: self.log.warning("re-goto failed: %s: %s", type(e).__name__, str(e)[:200])
                    if is_network_error(e) or "Timeout" in type(e).__name__:
                        net_retry_fail = e
                        continue
                    time.sleep(1.0)
                box = self.wait_hydration(timeout=int(os.environ.get("CHATGPTWEB_HYDRATION_RETRY_TIMEOUT", "25")))
                if box is not None:
                    if self.log: self.log.info("compose recovered after re-goto (attempt %d)", attempt + 1)
                    break
                cf_title3 = self._cf_interstitial_title()
                if cf_title3:
                    return "cf_wall", None, {"url": getattr(self.page, "url", "") or target, "body": "", "title": cf_title3}
                err = self.page_error() or err
            if box is None and net_retry_fail is not None:
                if self.log:
                    self.log.warning("compose retries aborted after navigation timeout/network error")
                return "network_error", None, {"url": target, "body": "", "pagerr": True}
            if box is None and self.log:
                self.log.warning("compose still missing after retries (net_err=%r)", err)
        try:
            popup = self.page.query_selector("button:has-text('Got it'), button:has-text('好的'), button:has-text('继续')")
            if popup and popup.is_visible():
                popup.click()
        except Exception:
            pass
        self.set_thinking_mode(True)
        snap = self.snapshot()
        if url and ("/c/" in url or "/g/" in url) and not snap.get("signin"):
            prev_cnt, prev_h = snap.get("count", 0), snap.get("html") or ""
            settle_end = time.monotonic() + float(os.environ.get("CHATGPTWEB_HISTORY_SETTLE_SEC", "6.0"))
            while time.monotonic() < settle_end:
                time.sleep(0.4)
                s = self.snapshot()
                cnt, h = s.get("count", 0), s.get("html") or ""
                snap = s
                if cnt > 0 and h and cnt == prev_cnt and h == prev_h:
                    break
                prev_cnt, prev_h = cnt, h
        return classify(snap, has_input=box is not None), box, snap



    def new_chat_in_project(self, project_url: str) -> str:
        """Open a Project and start a new chat inside it. Prefer returning /c/xxx.

        ChatGPT often stays on the project URL until the first send; callers must
        persist the /c URL returned by ask() afterwards.
        """
        project_url = (project_url or "").strip()
        if not project_url:
            return ""
        if self.donut is None:
            if not self.page:
                return ""
            try:
                st, _box, _snap = self.open(project_url)
                if st != "ok":
                    if self.log:
                        self.log.warning("new_chat_in_project open st=%s url=%s", st, project_url[-40:])
                    return ""
                cur = (self.page.url or "").rstrip("/")
                # Note: Never click global sidebar "New chat" — it exits the Project URL back to "/".
                # Navigating to project_url already opens a fresh blank composer scoped to this Project;
                # only if current URL somehow landed on an existing /c/ do we re-open project_url.
                if "/c/" in cur and ("/project" in project_url or "/g/g-p-" in project_url):
                    self.page.goto(project_url, wait_until=os.environ.get("CHATGPTWEB_WAIT_UNTIL", "commit"), timeout=45000)
                    self.wait_hydration(timeout=20)
                    cur = (self.page.url or "").rstrip("/")
                if "/c/" in cur and "/g/" in cur:
                    return cur
                return project_url if ("/project" in cur or "/g/g-p-" in cur) else ""
            except Exception as e:
                if self.log:
                    self.log.warning("new_chat_in_project failed: %s", type(e).__name__)
                return ""
        d = self.donut
        try:
            st, box, snap = self.open(project_url)
            if st != "ok":
                if self.log:
                    self.log.warning("new_chat_in_project open st=%s url=%s", st, project_url[-40:])
                return ""
            clicked = False
            for label in ("New chat", "新聊天", "新對話"):
                try:
                    if d.click_ax(label, want_roles=("button", "link")):
                        clicked = True
                        break
                except Exception:
                    pass
            if not clicked:
                # Composer on project page can still accept a fresh turn.
                if self.log:
                    self.log.info("new_chat_in_project: New chat control missing; using project composer")
            else:
                time.sleep(0.8)
            cur = (d.url or "").rstrip("/")
            if "/c/" in cur:
                return cur
            return project_url
        except Exception as e:
            if self.log:
                self.log.warning("new_chat_in_project failed: %s", type(e).__name__)
            return ""


    def ensure_bundle(self, title: str, *, allow_reuse_by_title: bool = True) -> str:
        """Open or create a ChatGPT project. Empty string if the controls are not on the page."""
        title = re.sub(r"\s+", " ", (title or "slack-thread")).strip()[:60] or "slack-thread"
        try:
            if self.donut is None:
                if not self.page:
                    return ""
                st, _box, _snap = self.open(None)
                if st != "ok":
                    if self.log:
                        self.log.warning("ensure_bundle open home failed st=%s", st)
                    return ""
                # Ensure sidebar is expanded if collapsed (needed for Project controls).
                new_btn_sels = (
                    "button[data-app-action-sidebar-project-create]",
                    "button[aria-label='添加新项目']",
                    "button[aria-label='Add new project']",
                    "button[aria-label*='添加新项目']",
                    "button[aria-label*='Add new project' i]",
                    "button[aria-label*='新项目']",
                    "button[aria-label*='New project' i]",
                    "[data-testid*='new-project' i]",
                    "button:has-text('Add new project')",
                    "button:has-text('New project')",
                    "button:has-text('新建项目')",
                    "button:has-text('添加新项目')",
                    "[role='menuitem']:has-text('New project')",
                    "[role='menuitem']:has-text('新建项目')",
                )
                has_ctrl = self._first(list(new_btn_sels) + ["button:has-text('项目')", "button:has-text('Projects')"], timeout=3500)
                if has_ctrl is None:
                    for sb_sel in (
                        "button[data-testid='open-sidebar-button']",
                        "button[aria-label*='打开侧边栏']",
                        "button[aria-label*='展开侧边栏']",
                        "button[aria-label*='Open sidebar' i]",
                        "button[aria-label*='Show sidebar' i]",
                    ):
                        try:
                            sbloc = self.page.locator(sb_sel)
                            if sbloc.count() and sbloc.first.is_visible():
                                sbloc.first.click(timeout=2500)
                                time.sleep(0.8)
                                break
                        except Exception:
                            pass
                if allow_reuse_by_title:
                    try:
                        existing = self.page.locator(f"a[href*='/project']:has-text({title!r}), a[href*='/g/g-p-']:has-text({title!r})")
                        if existing.count() and existing.first.is_visible():
                            existing.first.click(timeout=4000)
                            time.sleep(0.8)
                            u = self.page.url or ""
                            if "/project" in u or "/g/g-p-" in u:
                                return u
                    except Exception:
                        pass
                def _dialog_name_ready() -> bool:
                    try:
                        return bool(self.page.evaluate("""() => {
                            const inp = document.querySelector("input[name='project-name'], [role='dialog'][data-state='open'] input[type='text'], [role='dialog'] input[type='text']");
                            if (!inp) return false;
                            const dlg = inp.closest('[role="dialog"]');
                            if (dlg && dlg.getAttribute('data-state') === 'closed') return false;
                            const st = getComputedStyle(inp);
                            return st.display !== 'none' && st.visibility !== 'hidden' && (inp.offsetWidth > 0 || inp.offsetHeight > 0);
                        }"""))
                    except Exception:
                        return False

                def _try_open_new_project_dialog() -> bool:
                    if _dialog_name_ready():
                        return True
                    for sel in new_btn_sels:
                        try:
                            loc = self.page.locator(sel)
                            if loc.count() and loc.first.is_visible():
                                # ChatGPT sidebar "+" sits at the clipped edge of sidebar scroll where main pane
                                # can intercept mouse clicks; focus + Enter triggers React action deterministically.
                                try:
                                    loc.first.scroll_into_view_if_needed(timeout=1500)
                                except Exception:
                                    pass
                                try:
                                    loc.first.focus(timeout=1500)
                                    self.page.keyboard.press("Enter")
                                except Exception:
                                    try:
                                        loc.first.click(timeout=2000)
                                    except Exception:
                                        loc.first.click(force=True, timeout=2000)
                                t_dlg = time.monotonic()
                                while time.monotonic() - t_dlg < 2.5:
                                    if _dialog_name_ready():
                                        if self.log:
                                            self.log.info("ensure_bundle opened dialog via %s", sel)
                                        return True
                                    time.sleep(0.2)
                        except Exception as e:
                            if self.log:
                                self.log.info("ensure_bundle candidate %s err=%s", sel, type(e).__name__)
                    return False

                opened_new = _try_open_new_project_dialog()
                if not opened_new:
                    # Only click Projects toggle if it was collapsed (aria-expanded='false')
                    for psel in ("button[aria-expanded='false']:has-text('项目')", "button[aria-expanded='false']:has-text('Projects')"):
                        try:
                            ploc = self.page.locator(psel)
                            if ploc.count() and ploc.first.is_visible():
                                ploc.first.click(timeout=2500)
                                time.sleep(0.6)
                                break
                        except Exception:
                            pass
                    opened_new = _try_open_new_project_dialog()
                if not opened_new:
                    if self.log:
                        self.log.warning("project button missing url=%s", self.page.url)
                    return ""
                try:
                    name_list = None
                    for nsel in ("input[name='project-name']", "[role='dialog'] input[type='text']", "[role='dialog'] input"):
                        cand = self.page.locator(nsel)
                        if cand.count():
                            name_list = cand
                            break
                    if not name_list:
                        if self.log:
                            self.log.warning("project name field missing url=%s", self.page.url)
                        try: self.page.keyboard.press("Escape")
                        except Exception: pass
                        return ""
                    time.sleep(0.35)
                    name_box = name_list.last
                    try:
                        name_box.fill(title, force=True, timeout=4000)
                    except Exception:
                        pass
                    try:
                        cur_val = (name_box.input_value(timeout=1500) or "").strip()
                    except Exception:
                        cur_val = ""
                    if cur_val != title.strip():
                        try:
                            name_box.focus(timeout=2000)
                        except Exception:
                            self.page.evaluate("""() => {
                                const inp = document.querySelector("input[name='project-name'], [role='dialog'] input[type='text']");
                                if (inp) inp.focus();
                            }""")
                        self.page.keyboard.press("Control+A")
                        self.page.keyboard.type(title)
                    btn_list = None
                    for bsel in (
                        "[role='dialog'] button[type='submit']",
                        "[role='dialog'] button:has-text('Create project')",
                        "[role='dialog'] button:has-text('创建项目')",
                    ):
                        cand = self.page.locator(bsel)
                        if cand.count():
                            btn_list = cand
                            break
                    if not btn_list:
                        if self.log:
                            self.log.warning("project confirm missing url=%s", self.page.url)
                        try: self.page.keyboard.press("Escape")
                        except Exception: pass
                        return ""
                    create_btn = btn_list.last
                    try:
                        if self.log:
                            self.log.info("project modal submit state cur_val=%r disabled=%s txt=%r box=%s",
                                          name_box.input_value(timeout=1000), create_btn.is_disabled(),
                                          (create_btn.inner_text() or "").strip(), create_btn.bounding_box())
                    except Exception:
                        pass
                    for _w in range(6):
                        try:
                            if not create_btn.is_disabled():
                                break
                        except Exception:
                            break
                        time.sleep(0.2)
                    clicked_ok = False
                    for how in ("click", "force", "enter", "js"):
                        try:
                            if how == "click":
                                create_btn.click(timeout=3500)
                            elif how == "force":
                                create_btn.click(force=True, timeout=2500)
                            elif how == "enter":
                                name_box.focus(timeout=1500)
                                self.page.keyboard.press("Enter")
                            else:
                                create_btn.evaluate("el => el.click()")
                            clicked_ok = True
                            break
                        except Exception as ce:
                            if self.log:
                                self.log.info("project create %s err=%s", how, type(ce).__name__)
                    if not clicked_ok and self.log:
                        self.log.warning("project create click all failed")
                    t_wait = time.monotonic()
                    while time.monotonic() - t_wait < 20.0:
                        try:
                            u = self.page.evaluate("() => location.href") or self.page.url or ""
                        except Exception:
                            u = self.page.url or ""
                        if "/project" in u or "/g/g-p-" in u:
                            return u
                        try:
                            self.page.wait_for_timeout(300)
                        except Exception:
                            time.sleep(0.3)
                    try:
                        u = self.page.evaluate("() => location.href") or self.page.url or ""
                    except Exception:
                        u = self.page.url or ""
                    if "/project" in u or "/g/g-p-" in u:
                        return u
                    if self.log:
                        self.log.warning("project create did not navigate url=%s", u)
                    try: self.page.keyboard.press("Escape")
                    except Exception: pass
                    return ""
                except Exception:
                    try: self.page.keyboard.press("Escape")
                    except Exception: pass
                    raise
            d = self.donut
            if d.click_ax(title, ("link", "button")):
                url = d.url or ""
                if "/project" in url or "/g/g-p-" in url:
                    return url
            if not d.click_ax("Add new project", ("button", "link", "menuitem")):
                d.click_ax("Projects", ("button", "link"))
                if not d.click_ax("Add new project", ("button", "link", "menuitem")):
                    if self.log:
                        self.log.warning("project button missing url=%s", d.url)
                    return ""
            if not d.click_ax("Project name", ("textbox", "text field")):
                if self.log:
                    self.log.warning("project name field missing url=%s", d.url)
                return ""
            d.clear_and_type(title)
            if not d.click_ax("Create project", ("button",)):
                if self.log:
                    self.log.warning("project confirm missing url=%s", d.url)
                return ""
            return d.url or ""
        except Exception as e:
            if self.log:
                self.log.warning("ensure_bundle failed: %s", type(e).__name__)
            return ""


    def import_memory(self, text: str) -> bool:
        """Settings → Personalization → Memory summary → About You correction → Submit.

        ChatGPT keeps Submit disabled until the correction box has React-visible input.
        Success = button enabled → click → button disabled again and typed text cleared.
        Do not require raw thread_ts to survive in the rewritten summary.
        """
        text = (text or "").strip()
        if not text:
            return False
        if self.donut is None:
            return self._import_memory_playwright(text)
        from donut_runtime import _nm, _role
        d = self.donut
        token = ""
        for part in text.split():
            if part.startswith("thread_ts="):
                token = part.strip("。")
                break
        if token and f"线程编号 {token}" not in text:
            text = (
                f"请记住本协作线程编号 {token}，换号后必须按同一线程继续，不要让用户重述。\n\n"
                + text
            )

        def ax_names():
            out = []
            for n in d.ax_nodes():
                if n.get("ignored"):
                    continue
                role = (_role(n) or "").lower()
                name = (_nm(n) or "").strip()
                if name:
                    out.append((role, name))
            return out

        def page_blob():
            blob = " ".join(n for _, n in ax_names())
            try:
                blob += " " + (d.body_text(8000) or "")
            except Exception:
                pass
            return blob

        def box_name():
            for role, name in ax_names():
                if role in ("textbox", "text field") and (
                    "correction" in name.lower() or "更正" in name or "Ask or update" in name
                ):
                    return name
            return ""

        def submit_node():
            for n in d.ax_nodes():
                if n.get("ignored"):
                    continue
                role = (_role(n) or "").lower()
                name = (_nm(n) or "").strip()
                if role != "button":
                    continue
                low = name.lower()
                if name == "Submit About You correction" or (
                    "submit" in low and "about you" in low
                ) or ("提交" in name and "更正" in name):
                    return n
            return None

        def ax_disabled(node):
            if not node:
                return None
            for p in node.get("properties") or []:
                if p.get("name") == "disabled":
                    v = p.get("value")
                    if isinstance(v, dict):
                        v = v.get("value")
                    return bool(v)
            return False

        def looks_logged_out(blob: str, url: str) -> bool:
            u = (url or "").lower()
            b = (blob or "").lower()
            return ("/auth/login" in u) or ("sign in" in b and "personalization" not in b)

        def still_visible(snippet: str) -> bool:
            if not snippet:
                return False
            return snippet in page_blob()

        try:
            d.goto("https://chatgpt.com/settings/personalization?about_you=summary")
        except Exception as e:
            if self.log:
                self.log.warning("memory import goto failed: %s", e)
            return False

        name = ""
        deadline = time.time() + 60
        while time.time() < deadline and not name:
            blob = page_blob()
            if looks_logged_out(blob, d.url):
                if self.log:
                    self.log.warning("memory import blocked by login wall url=%s", d.url)
                return False
            if "Loading personalization" in blob:
                time.sleep(0.8)
                continue
            name = box_name()
            if not name:
                d.click_ax("Manage", ("button", "link"))
                d.click_ax("Memory summary", ("button", "link"))
                time.sleep(0.7)
        if not name:
            if self.log:
                self.log.warning("memory import correction box missing url=%s", d.url)
            return False

        if not d.click_ax(name, ("textbox", "text field")):
            return False
        try:
            body = text[:4300]
            if token and token not in body[-240:]:
                body = (body[:4100].rstrip() + f"\n\n续接标记 {token}\n")[:4500]
            d.clear_and_type(body)
        except Exception as e:
            if self.log:
                self.log.warning("memory import type failed: %s", e)
            return False

        snippet = (token or body[-36:]).strip()
        enabled_deadline = time.time() + 15
        sub = None
        while time.time() < enabled_deadline:
            sub = submit_node()
            if sub is not None and ax_disabled(sub) is False:
                break
            d.click_ax(name, ("textbox", "text field"))
            try:
                d.cdp.call("Input.insertText", {"text": " "})
                d.cdp.call(
                    "Input.dispatchKeyEvent",
                    {
                        "type": "keyDown",
                        "key": "Backspace",
                        "code": "Backspace",
                        "windowsVirtualKeyCode": 8,
                    },
                )
                d.cdp.call(
                    "Input.dispatchKeyEvent",
                    {
                        "type": "keyUp",
                        "key": "Backspace",
                        "code": "Backspace",
                        "windowsVirtualKeyCode": 8,
                    },
                )
            except Exception:
                pass
            time.sleep(0.4)
        else:
            if self.log:
                self.log.warning(
                    "memory import submit stayed disabled (React did not see input) url=%s",
                    d.url,
                )
            return False

        label = (_nm(sub) or "Submit About You correction").strip()
        if not d.click_ax(label, ("button",)):
            if self.log:
                self.log.warning("memory import submit click failed url=%s", d.url)
            return False

        def updated_stamp(blob: str) -> str:
            m = re.search(
                r"(Updated (?:just now|a few seconds ago|\d+\s+(?:seconds?|minutes?|hours?|days?)\s+ago)|刚刚更新|\d+\s*分钟前|\d+\s*小时前)",
                blob or "",
                re.I,
            )
            return m.group(1) if m else ""

        before_stamp = updated_stamp(page_blob())
        end = time.time() + 30
        saw_disabled = False
        saw_blank_stamp = False
        while time.time() < end:
            sub = submit_node()
            dis = ax_disabled(sub) if sub is not None else True
            visible = still_visible(snippet)
            if dis is True:
                saw_disabled = True
            if saw_disabled and not visible:
                if self.log:
                    self.log.info(
                        "memory import accepted by UI (submit disabled, text cleared)"
                    )
                return True
            blob = page_blob()
            stamp_now = updated_stamp(blob)
            if not stamp_now:
                saw_blank_stamp = True
            if re.search(
                r"Updated just now|Updated a few seconds ago|刚刚更新", blob or "", re.I
            ):
                return True
            if stamp_now and before_stamp and stamp_now != before_stamp:
                if self.log:
                    self.log.info(
                        "memory import accepted by stamp change before=%r after=%r",
                        before_stamp, stamp_now,
                    )
                return True
            time.sleep(0.5)

        # Recovery: reload personalization summary once (UI often clears stamp transiently).
        try:
            d.goto("https://chatgpt.com/settings/personalization?about_you=summary")
            time.sleep(1.2)
        except Exception:
            pass
        blob = page_blob()
        after_stamp = updated_stamp(blob)
        if re.search(r"Updated just now|Updated a few seconds ago|刚刚更新", blob or "", re.I):
            return True
        if after_stamp and before_stamp and after_stamp != before_stamp:
            if self.log:
                self.log.info(
                    "memory import accepted after reload stamp before=%r after=%r",
                    before_stamp, after_stamp,
                )
            return True
        # Soft-accept: submit was enabled+clicked, page still logged-in, stamp blanked then returned.
        if saw_disabled and after_stamp and not looks_logged_out(blob, d.url):
            if self.log:
                self.log.info(
                    "memory import soft-accepted (clicked+logged-in+stamp present) stamp=%r",
                    after_stamp,
                )
            return True
        if saw_blank_stamp and after_stamp and not looks_logged_out(blob, d.url):
            if self.log:
                self.log.info(
                    "memory import soft-accepted (saw blank stamp then recovered) stamp=%r",
                    after_stamp,
                )
            return True

        if self.log:
            self.log.warning(
                "memory import submit did not clear correction box disabled=%r still_visible=%s before=%r after=%r url=%s",
                ax_disabled(submit_node()),
                still_visible(snippet),
                before_stamp,
                after_stamp,
                d.url,
            )
        return False

    def _import_memory_playwright(self, text: str) -> bool:
        if not self.page:
            return False
        token = ""
        for part in text.split():
            if part.startswith("thread_ts="):
                token = part.strip("。")
                break
        if token and f"线程编号 {token}" not in text:
            text = f"请记住本协作线程编号 {token}，换号后必须按同一线程继续，不要让用户重述。\n\n" + text
        try:
            self.page.goto("https://chatgpt.com/settings/personalization?about_you=summary", wait_until="domcontentloaded", timeout=45000)
        except Exception as e:
            if self.log: self.log.warning("memory import goto failed: %s", e)
            return False
        box = None
        deadline = time.time() + 45
        box_sels = [
            "textarea[aria-label*='correction' i]", "textarea[placeholder*='correction' i]",
            "textarea[placeholder*='Ask or update' i]", "textarea[placeholder*='更正']",
            "textarea[aria-label*='更正']", "[role='dialog'] textarea", "main textarea",
        ]
        while time.time() < deadline and box is None:
            url_now = (self.page.url or "").lower()
            body_now = ""
            try:
                body_now = self.page.evaluate("() => document.body ? document.body.innerText : ''") or ""
            except Exception:
                pass
            if "/auth/login" in url_now or ("sign in" in body_now.lower() and "personalization" not in body_now.lower()):
                if self.log: self.log.warning("memory import blocked by login wall url=%s", self.page.url)
                return False
            if "Loading personalization" in body_now:
                time.sleep(0.6)
                continue
            box = self._first(box_sels, timeout=1500)
            if box is None:
                for expand in ("button:has-text('Manage')", "button:has-text('Memory summary')", "button:has-text('管理')", "button:has-text('记忆摘要')"):
                    try:
                        loc = self.page.locator(expand)
                        if loc.count() and loc.first.is_visible():
                            loc.first.click(timeout=2000)
                            time.sleep(0.5)
                    except Exception:
                        pass
                time.sleep(0.5)
        if box is None:
            if self.log: self.log.warning("memory import correction box missing url=%s", self.page.url)
            return False
        body = text[:4300]
        if token and token not in body[-240:]:
            body = (body[:4100].rstrip() + f"\n\n续接标记 {token}\n")[:4500]
        try:
            box.click(timeout=3000)
            box.fill(body)
            box.press("End")
            self.page.keyboard.type(" ")
            self.page.keyboard.press("Backspace")
        except Exception as e:
            if self.log: self.log.warning("memory import type failed: %s", e)
            return False
        sub_sels = [
            "button:has-text('Submit About You correction')",
            "button:has-text('提交关于你的更正')", "button:has-text('提交更正')",
            "button:has-text('Submit')", "button:has-text('提交')",
        ]
        sub = None
        t_sub = time.time() + 12
        while time.time() < t_sub:
            cand = self._first(sub_sels, timeout=1000)
            if cand is not None and cand.is_enabled():
                sub = cand
                break
            time.sleep(0.3)
        if sub is None:
            if self.log: self.log.warning("memory import submit stayed disabled url=%s", self.page.url)
            return False
        sub.click(timeout=4000)
        snippet = (token or body[-36:]).strip()
        end = time.time() + 25
        saw_disabled = False
        while time.time() < end:
            try:
                cur_val = (box.input_value() or "").strip()
            except Exception:
                cur_val = ""
            try:
                dis = not sub.is_enabled()
            except Exception:
                dis = True
            if dis:
                saw_disabled = True
            if saw_disabled and snippet not in cur_val:
                if self.log: self.log.info("memory import accepted by UI (playwright)")
                return True
            try:
                bt = self.page.evaluate("() => document.body ? document.body.innerText : ''") or ""
                if re.search(r"Updated just now|Updated a few seconds ago|刚刚更新", bt, re.I):
                    return True
            except Exception:
                pass
            time.sleep(0.4)
        return False

    def ensure_dsh_instructions(self, force: bool = False) -> dict:
        """Ensure account-level ChatGPT Custom Instructions carry the calm DSH ```tool rule once per profile."""
        import dsh_account_instructions as _dai

        pdir = profile_dir(self.acct)
        skip, skip_reason = _dai.should_skip_sync(pdir, force=force)
        if skip:
            return {"ok": skip_reason == "cached_ok", "status": skip_reason}
        if self.donut is not None or self.page is None:
            return {"ok": False, "status": "playwright_required"}

        p = self.page
        ver_tag = _dai.DSH_INSTRUCTION_VERSION
        rule_text = _dai.DSH_ACCOUNT_INSTRUCTION_TEXT
        try:
            cur_u = str(p.url or "")
            if "chatgpt.com" not in cur_u.lower():
                p.goto(HOME_URL, wait_until="domcontentloaded", timeout=45000)
            get_res = None
            for attempt in range(6):
                if attempt > 0:
                    time.sleep(2.0)
                get_res = p.evaluate("""async () => {
                    try {
                        const sr = await fetch("/api/auth/session", {credentials: "include"});
                        if (!sr.ok) return {ok: false, status: "session_" + sr.status, transient: sr.status >= 500 || sr.status === 429};
                        const sj = await sr.json();
                        if (!sj || !sj.accessToken) return {ok: false, status: "logged_out", transient: true};
                        const hdrs = {"Authorization": "Bearer " + sj.accessToken};
                        const gr = await fetch("/backend-api/user_system_messages", {credentials: "include", headers: hdrs});
                        if (!gr.ok) return {ok: false, status: "get_" + gr.status, transient: gr.status === 401 || gr.status >= 500 || gr.status === 429};
                        const cur = await gr.json();
                        return {ok: true, token: sj.accessToken, cur: cur};
                    } catch (e) {
                        return {ok: false, status: "js_err", error: String(e), transient: true};
                    }
                }""")
                if isinstance(get_res, dict) and (get_res.get("ok") or not get_res.get("transient")):
                    break
            if not isinstance(get_res, dict) or not get_res.get("ok"):
                st = str((get_res or {}).get("status") or "error")
                _dai.record_sync(
                    pdir,
                    provider="chatgpt",
                    account=self.acct,
                    ok=False,
                    status=st,
                    detail=str((get_res or {}).get("error") or ""),
                    cooldown_sec=3600.0 if st in ("logged_out", "session_401", "session_403") else 1800.0,
                )
                return {"ok": False, "status": st}

            cur = get_res.get("cur") or {}
            merged, changed = _dai.merge_chatgpt_custom_instruction(cur.get("about_model_message"), rule_text, ver_tag)
            if not changed and bool(cur.get("enabled")):
                _dai.record_sync(pdir, provider="chatgpt", account=self.acct, ok=True, status="already_present")
                return {"ok": True, "status": "already_present"}

            payload = {
                "about_user_message": str(cur.get("about_user_message") or ""),
                "about_model_message": merged,
                "name_user_message": str(cur.get("name_user_message") or ""),
                "role_user_message": str(cur.get("role_user_message") or ""),
                "traits_model_message": str(cur.get("traits_model_message") or ""),
                "other_user_message": str(cur.get("other_user_message") or ""),
                "enabled": True,
                "traits_enabled": True,
            }
            post_res = p.evaluate("""async ([token, payload, verTag]) => {
                const hdrs = {
                    "Content-Type": "application/json",
                    "Authorization": "Bearer " + token,
                };
                const pr = await fetch("/backend-api/user_system_messages", {
                    method: "POST",
                    credentials: "include",
                    headers: hdrs,
                    body: JSON.stringify(payload),
                });
                if (!pr.ok) {
                    return {ok: false, status: "post_" + pr.status, body: (await pr.text()).slice(0, 300)};
                }
                const gr = await fetch("/backend-api/user_system_messages", {credentials: "include", headers: {"Authorization": "Bearer " + token}});
                const after = gr.ok ? await gr.json() : {};
                const afterMsg = String(after.about_model_message || "").toLowerCase();
                const ok = gr.ok && (afterMsg.includes(verTag.toLowerCase()) || afterMsg.includes("control-node-01")) && !!after.enabled;
                return {ok: ok, status: ok ? "synced" : "verify_failed"};
            }""", [get_res["token"], payload, ver_tag])

            ok_final = bool(isinstance(post_res, dict) and post_res.get("ok"))
            st_final = str((post_res or {}).get("status") or "error")
            _dai.record_sync(
                pdir,
                provider="chatgpt",
                account=self.acct,
                ok=ok_final,
                status=st_final,
                detail=str((post_res or {}).get("body") or ""),
                cooldown_sec=0.0 if ok_final else 1800.0,
            )
            return {"ok": ok_final, "status": st_final}
        except Exception as e:
            _dai.record_sync(
                pdir,
                provider="chatgpt",
                account=self.acct,
                ok=False,
                status="error",
                detail=f"{type(e).__name__}: {e}",
                cooldown_sec=1800.0,
            )
            if self.log:
                self.log.warning("ensure_dsh_instructions failed acct=%s: %s", self.acct, e)
            return {"ok": False, "status": "error", "error": str(e)}

    def _list_page_img_srcs(self) -> set[str]:
        """Return non-empty src strings currently present in <main> images before sending."""
        if not self.page or self.donut is not None:
            return set()
        try:
            srcs = self.page.evaluate("""() => Array.from(document.querySelectorAll('main img'))
                .map(i => i.currentSrc || i.src || '').filter(Boolean)""")
            return set(srcs or [])
        except Exception:
            return set()

    def _capture_turn_images(self, before_srcs: set[str] | None = None, wait_sec: float = 8.0) -> list[tuple[str, str, str]]:
        """Capture generated images in the latest assistant turn directly inside the browser."""
        if not self.page or self.donut is not None:
            return []
        before_list = list(before_srcs or [])
        t_end = time.monotonic() + max(1.0, wait_sec)
        cands = []
        while True:
            try:
                res = self.page.evaluate("""([resp, beforeList]) => {
                    const beforeSet = new Set(beforeList || []);
                    let nodes = [];
                    for (const s of resp) {
                        nodes = Array.from(document.querySelectorAll(s));
                        if (nodes.length) break;
                    }
                    const lastMsg = nodes.length ? nodes[nodes.length - 1] : null;
                    const turnWrapper = lastMsg
                        ? lastMsg.closest('[data-talvt-turn-state], [data-testid^="conversation-turn"], article')
                        : null;
                    const turnRoot = turnWrapper || lastMsg;
                    const pool = [];
                    const seen = new Set();
                    const pushEl = (im) => {
                        if (im.closest('[data-message-author-role="user"]')) return;
                        const s = im.currentSrc || im.src || '';
                        if (!s || seen.has(s)) return;
                        if (/google[.]com[/]s2[/]favicons|[/]favicon\\b|avatar/i.test(s)) return;
                        seen.add(s);
                        pool.push(im);
                    };
                    if (turnRoot) {
                        turnRoot.querySelectorAll('img').forEach(pushEl);
                    }
                    if (!turnWrapper) {
                        document.querySelectorAll('main img').forEach(im => {
                            const s = im.currentSrc || im.src || '';
                            if (s && !beforeSet.has(s)) pushEl(im);
                        });
                    }
                    let pending = false;
                    const ready = [];
                    for (const im of pool) {
                        const s = im.currentSrc || im.src || '';
                        const inGallery = !!im.closest('[data-testid="generated-image-gallery"], [data-testid="generated-image-preview"]');
                        const isGen = inGallery || s.startsWith('blob:') || /oaiusercontent|estuary/i.test(s);
                        if (!im.complete || im.naturalWidth === 0) {
                            if (isGen) pending = true;
                            continue;
                        }
                        if ((im.naturalWidth >= 128 && im.naturalHeight >= 128) || inGallery) {
                            ready.push({src: s, alt: im.alt || '已生成图像'});
                        }
                    }
                    return {pending, ready};
                }""", [RESP, before_list])
                cands = (res or {}).get("ready") or []
                if not (res or {}).get("pending") or time.monotonic() >= t_end:
                    break
            except Exception as e:
                if self.log:
                    self.log.warning("capture_turn_images dom probe failed: %s", e)
                break
            time.sleep(0.5)
        if not cands:
            return []
        saved = []
        import base64 as _b64
        for item in cands[:4]:
            src = item.get("src") or ""
            alt = item.get("alt") or "已生成图像"
            raw, ctype = b"", ""
            try:
                if src.startswith("data:image/"):
                    hdr, _, payload = src.partition(",")
                    if payload:
                        raw = _b64.b64decode(payload)
                        ctype = hdr.split(";")[0][5:]
                else:
                    got = self.page.evaluate("""async (u) => {
                        const r = await fetch(u);
                        if (!r.ok) throw new Error('http_' + r.status);
                        const blob = await r.blob();
                        const ab = await blob.arrayBuffer();
                        const bytes = new Uint8Array(ab);
                        let bin = '';
                        const chunk = 0x8000;
                        for (let i = 0; i < bytes.length; i += chunk) {
                            bin += String.fromCharCode.apply(null, bytes.subarray(i, i + chunk));
                        }
                        return {type: blob.type || '', b64: btoa(bin)};
                    }""", src)
                    if got and got.get("b64"):
                        raw = _b64.b64decode(got["b64"])
                        ctype = got.get("type") or ""
            except Exception as e:
                if self.log:
                    self.log.warning("in-page image fetch failed src=%s: %s", src[:80], e)
            if not raw and src.startswith("http") and self.ctx is not None:
                try:
                    resp = self.ctx.request.get(src, timeout=20000)
                    if resp.ok:
                        raw = resp.body()
                        ctype = (resp.headers or {}).get("content-type", "")
                except Exception as e2:
                    if self.log:
                        self.log.warning("ctx.request image fetch failed src=%s: %s", src[:80], e2)
            local_path = _save_captured_image_bytes(raw, ctype=ctype)
            if local_path:
                saved.append((src, alt, local_path))
                if self.log:
                    self.log.info("captured turn image bytes=%d alt=%s path=%s", len(raw), alt, local_path)
        return saved

    def _capture_turn_files(self, wait_sec: float = 3.0) -> list[tuple[str, str]]:
        """Trigger and save downloadable generated artifacts in the latest assistant turn."""
        if not self.page or self.donut is not None:
            return []
        js_find_or_click = """([resp, clickIdx]) => {
            let nodes = [];
            for (const s of resp) {
                nodes = Array.from(document.querySelectorAll(s));
                if (nodes.length) break;
            }
            const lastMsg = nodes.length ? nodes[nodes.length - 1] : null;
            const turnRoot = lastMsg
                ? (lastMsg.closest('[data-talvt-turn-state], [data-testid^="conversation-turn"], article') || lastMsg)
                : null;
            if (!turnRoot) return {busy: false, items: [], clicked: false};
            const busy = !!turnRoot.querySelector('[aria-busy="true"]');
            const matched = [];
            const items = [];
            const els = turnRoot.querySelectorAll('button[aria-label*="下载"], button[aria-label*="Download" i], a[download]');
            for (const el of els) {
                if (el.closest('[data-message-author-role="user"]')) continue;
                if (el.closest('[data-testid="generated-image-gallery"], [data-testid="generated-image-preview"]')) continue;
                if (el.disabled || el.getAttribute('aria-disabled') === 'true' || el.getAttribute('aria-busy') === 'true') continue;
                const lbl = (el.getAttribute('aria-label') || el.textContent || '').trim();
                if (/下载(?:此)?图|download\\s+(?:this\\s+)?image/i.test(lbl)) continue;
                const idx = matched.length;
                matched.push(el);
                const row = el.closest('[class*="resource-row"], [data-testid*="artifact"]');
                const hint = row ? (row.innerText || '').trim().slice(0, 120) : lbl;
                items.push({idx, label: lbl, hint});
            }
            if (typeof clickIdx === 'number' && clickIdx >= 0 && clickIdx < matched.length) {
                matched[clickIdx].click();
                return {busy, items, clicked: true};
            }
            return {busy, items, clicked: false};
        }"""
        t_end = time.monotonic() + max(0.5, wait_sec)
        items = []
        while True:
            try:
                res = self.page.evaluate(js_find_or_click, [RESP, -1]) or {}
                items = res.get("items") or []
                if not res.get("busy") or time.monotonic() >= t_end:
                    break
            except Exception as e:
                if self.log:
                    self.log.warning("capture_turn_files dom probe failed: %s", e)
                return []
            time.sleep(0.4)
        if not items:
            return []
        saved: list[tuple[str, str]] = []
        seen_hashes: set[str] = set()
        out_root = _attachments_dir()
        os.makedirs(out_root, exist_ok=True)
        for item in items[:6]:
            idx = int(item.get("idx", 0))
            tmp_path = os.path.join(out_root, f".tmp_dl_{os.getpid()}_{idx}_{int(time.time() * 1000)}")
            try:
                with self.page.expect_download(timeout=18000) as dl_info:
                    clk = self.page.evaluate(js_find_or_click, [RESP, idx]) or {}
                    if not clk.get("clicked"):
                        raise RuntimeError(f"download button idx={idx} vanished")
                dl = dl_info.value
                dl.save_as(tmp_path)
                with open(tmp_path, "rb") as f:
                    raw = f.read()
                if not raw:
                    continue
                h10 = hashlib.sha1(raw).hexdigest()[:10]
                if h10 in seen_hashes:
                    continue
                seen_hashes.add(h10)
                fname = _safe_attach_filename(dl.suggested_filename or f"attachment_{idx}.bin")
                sub_dir = os.path.join(out_root, "cgw_" + h10)
                os.makedirs(sub_dir, exist_ok=True)
                dst = os.path.join(sub_dir, fname)
                if os.path.exists(dst):
                    try:
                        os.remove(tmp_path)
                    except OSError:
                        pass
                else:
                    os.replace(tmp_path, dst)
                saved.append((fname, dst))
                if self.log:
                    self.log.info("captured turn file name=%s bytes=%d path=%s", fname, len(raw), dst)
            except Exception as e:
                if self.log:
                    self.log.warning("capture_turn_files idx=%d label=%s failed: %s", idx, item.get("label"), e)
            finally:
                if os.path.exists(tmp_path):
                    try:
                        os.remove(tmp_path)
                    except OSError:
                        pass
        return saved

    def _apply_prompt_cap(self, prompt: str, *, fresh: bool = False, is_donut: bool = False) -> str:
        """Apply CHATGPTWEB_PROMPT_CAP once so neither Playwright nor Donut blows ChatGPT composer limits."""
        cap = int(os.environ.get("CHATGPTWEB_PROMPT_CAP", "14000"))
        if not prompt or len(prompt) <= cap:
            return prompt
        if getattr(self, "log", None):
            self.log.warning(
                "%sprompt truncated %d -> %d (fresh=%s)",
                "donut " if is_donut else "",
                len(prompt),
                cap,
                fresh,
            )
        head_len = min(2500, max(400, cap // 5))
        marker = "\n\n[...已省略过长换号上下文，完整记录在本机 memory jsonl...]\n\n"
        tail_len = max(400, cap - head_len - len(marker))
        return prompt[:head_len] + marker + prompt[-tail_len:]

    def _prepare_and_send(self, prompt, url=None, timeout=120, fresh_prefix="", model=None, level=None, think=True, tab_key=None):
        self._use_tab(tab_key)
        if tab_key and self.page is not None and hasattr(self.page, "bring_to_front"):
            try:
                self.page.bring_to_front()
            except Exception:
                pass
        self.last = {"fresh": False}
        st, box, snap = self.open(url)
        fresh = (not url) or ("/c/" not in str(url))
        if st in ("network_error", "cf_wall") and not (snap or {}).get("body"):
            # 线路全断，或 Cloudflare 拦截页（正文为空）：不要再空等 hydration
            if self.log: self.log.warning("open returned %s (empty body); fast-fail turn", st)
            return (st, "", None), None
        if st != "ok" and url:
            # Cold pool / post-OOM: sticky URL often loads before compose hydrates
            # (_first INPUT miss -> classify unsupported). Wait+retry same URL
            # before abandoning to a new chat (sticky conv loss, 2026-10-27 stress).
            if st in ("unsupported", "error", "network_error") and not (snap or {}).get("signin"):
                if self.log:
                    self.log.warning(
                        "sticky open st=%s url=%s; waiting compose hydration before fresh fallback",
                        st, url,
                    )
                t_hyd = time.monotonic()
                while time.monotonic() - t_hyd < 25:
                    box = self.wait_hydration(timeout=10)
                    if box:
                        try:
                            self.set_thinking_mode(True)
                        except Exception:
                            pass
                        snap = self.snapshot()
                        st = classify(snap, has_input=True)
                        if st == "ok":
                            break
                    time.sleep(0.5)
            if st in ("quota", "logged_out", "captcha", "cf_wall"):
                if self.log:
                    self.log.warning("sticky open blocked by %s; returning for account failover", st)
                return (st, "", None), None
            if st != "ok":
                if self.log:
                    self.log.warning("sticky url abandoned st=%s; starting fresh with local memory", st)
                st, box, snap = self.open(None)
                fresh = True
        if st != "ok":
            return (st, "", None), None
        self.last["fresh"] = fresh
        if url and "/c/" in url and not fresh:
            want_id = url.rstrip("/").rsplit("/", 1)[-1]
            cur_u = (getattr(self.page, "url", "") or "").rstrip("/")
            got_id = cur_u.rsplit("/", 1)[-1] if "/c/" in cur_u else ""
            if want_id and got_id and want_id != got_id:
                if self.log: self.log.error("sticky_url_mismatch want=%s got=%s; re-goto", want_id[:12], got_id[:12])
                st2, box2, snap2 = self.open(url)
                if st2 != "ok":
                    return ("conv_error", "", None), None
                st, box, snap = st2, box2, snap2
                cur_u = (getattr(self.page, "url", "") or "").rstrip("/")
                got_id = cur_u.rsplit("/", 1)[-1] if "/c/" in cur_u else ""
                if want_id and got_id and want_id != got_id:
                    return ("conv_error", "", None), None
        # 管理员 2026-11-02：必须用当前账号能用的最强模型。每个浏览器会话只选一次（30 分钟缓存）；
        # 用户在 Slack 里显式「模型：xxx」时按用户要求选。选不到就沿用账号默认，不阻断整轮。
        want_model = model if (model and not re.match(r"^\s*(default|默认|自动|auto)\s*$", model, re.I)) else None
        try:
            self.last["model"] = self.ensure_model(want=want_model)
        except Exception as e:
            if self.log: self.log.warning("ensure_model skipped: %s", e)
        try:
            self.last["plan"] = self.plan()
        except Exception:
            pass

        if fresh and fresh_prefix:
            prompt = fresh_prefix + "\n\n" + prompt
        prompt = self._apply_prompt_cap(prompt, fresh=fresh)

        if url and "/c/" in str(url) and not fresh:
            t_wait = time.monotonic()
            while time.monotonic() - t_wait < 5:
                curr_snap = self.snapshot()
                if curr_snap.get("count", 0) > 0:
                    break
                time.sleep(0.5)

        # Baseline count, HTML, and image set before sending
        snap_before = self.snapshot()
        before = snap_before.get("count", 0)
        before_html = snap_before.get("html") or ""
        before_user = snap_before.get("user_count")
        before_imgs = snap_before.get("gen_img_count", 0)
        before_img_srcs = self._list_page_img_srcs()

        # Ensure thinking mode (brain icon) is active (管理员需求)
        th = None
        if think:
            th = self.set_thinking_mode(True)
            if self.log and isinstance(th, dict):
                self.log.info("thinking mode: found=%s pressed=%s model=%s",
                              th.get("found"), th.get("pressed"), th.get("txt") or "")
            if isinstance(th, dict) and th.get("clicked"):
                time.sleep(0.25)

        box_ready = False
        if box:
            try:
                cnt_b = box.count()
                for idx_b in range(cnt_b - 1, -1, -1):
                    if _loc_really_visible(box.nth(idx_b)):
                        box = box.nth(idx_b)
                        box_ready = True
                        break
            except Exception as exc_b:
                if _is_target_closed_error(exc_b):
                    raise
                box_ready = False
        if not box_ready:
            box = self.wait_hydration(timeout=12) or box
        if not box:
            if self.log: self.log.warning("no compose input after hydration wait")
            return ("error", "", None), None
        self._focus_composer(box)

        # ProseMirror: prefer Playwright fill() so composer/Send binding enables reliably.
        # keyboard.insert_text can paint glyphs while Send stays a no-op (same class as Gemini Quill, 2026-10-27).
        # Under memory pressure, fill() on ~10k+ prompts routinely burns 75s then fails; skip straight to
        # InputEvent for large prompts (still confirm send_ready). Small prompts keep fill(force=True).
        filled = False
        fill_how = None
        # 两套前端行为完全不同（2026-11-02 实测）：
        #   老前端（textarea#prompt-textarea / #pending-home-input）：fill() 可用，发送按钮虽 disabled
        #     但 JS 强拆后点击确实能提交（历史一直这么跑）；
        #   新前端（Codex 应用壳，无 textarea）：fill/insert_text 只改 DOM，编辑器状态为空 →
        #     发送按钮永远 disabled，强拆点击会把消息发进黑洞，必须真键盘输入。
        new_ui = False
        try:
            new_ui = not bool(self.page.evaluate(_composer_js("""
                const el = _cgFindComposer();
                return !!(el && (el.tagName === 'TEXTAREA' || el.id === 'pending-home-input'));
            """)))
        except Exception:
            new_ui = False
        if prompt and new_ui:
            try:
                if self._arm_and_type(box, prompt, deadline=45):
                    filled, fill_how = True, "kbd_type"
                elif self._insert_verified(box, prompt):
                    filled, fill_how = True, "insert_text"
                if not filled and not getattr(self, "_retried_ready", False):
                    self._retried_ready = True
                    try:
                        cur = (getattr(self.page, "url", "") or url or HOME_URL)
                        if self.log:
                            self.log.warning("new-UI composer never armed on %s; reloading once before not_ready", cur)
                        self.page.goto(cur, wait_until=os.environ.get("CHATGPTWEB_WAIT_UNTIL", "commit"),
                                       timeout=int(os.environ.get("CHATGPTWEB_GOTO_TIMEOUT_MS", "60000")))
                        box2 = self.wait_hydration(timeout=25)
                        if box2:
                            box = box2
                            if self._arm_and_type(box, prompt, deadline=30):
                                filled, fill_how = True, "kbd_type"
                            elif self._insert_verified(box, prompt):
                                filled, fill_how = True, "insert_text"
                    except Exception as e_reload:
                        if self.log:
                            self.log.warning("new-UI same-url reload failed: %s", e_reload)
                    finally:
                        self._retried_ready = False
                if not filled:
                    if self.log:
                        self.log.warning("new-UI composer never armed; aborting turn as not_ready (no ghost send)")
                    return ("not_ready", "", None), None
            except Exception as e:
                if self.log: self.log.warning("kbd_type path failed (%s); falling back to fill", e)
        skip_fill = filled
        try:
            if skip_fill:
                raise StopIteration
            # dismiss common ChatGPT tip/consent overlays that steal pointer/focus before typing
            try:
                for sel in (
                    "button:has-text('Got it')",
                    "button:has-text('好的')",
                    "button:has-text('继续')",
                    "button:has-text('Close')",
                    "button:has-text('关闭')",
                    "[data-testid='modal-close']",
                ):
                    btn = self.page.query_selector(sel)
                    if btn and btn.is_visible():
                        btn.click(timeout=800, force=True)
            except Exception:
                pass
            plen = len(prompt or '')
            # 大 prompt（含 rules 后常态 10k+）：`fill()` 在高负载下经常 75s 超时；
            # 纯 JS 改 DOM（InputEvent）只是「innerText 看起来有字」，React/ProseMirror 状态没变，
            # 发出去的往往是空句/残句（2026-11-02 A 轮实测只回了「收到。」）。
            # CDP `insert_text` 走真实输入事件，既快又能让 React 状态同步 —— 大 prompt 首选。
            if plen >= 7000:
                try:
                    box.click(timeout=2500, force=True)
                except Exception:
                    pass
                try:
                    self.page.keyboard.insert_text(prompt)
                    self.page.keyboard.press("End")
                    got = self.composer_text() or ""
                    if len(_norm_text(got)) >= len(_norm_text(prompt)) * 0.92:
                        filled, fill_how = True, "insert_text"
                        if self.log:
                            self.log.info("compose filled via insert_text (%d chars)", plen)
                    elif self.log:
                        self.log.warning("insert_text incomplete (%d/%d chars); falling back to fill",
                                         len(got), plen)
                except Exception as e3:
                    if self.log: self.log.warning("insert_text failed (%s)", e3)
                if filled:
                    raise StopIteration
            fill_ms = min(35_000, max(18_000, 10_000 + plen * 3))
            box.fill(prompt, force=True, timeout=fill_ms)
            filled = True
            fill_how = "fill"
            # Immediately wake React / ProseMirror to update editor state and enable send button
            try:
                box.focus()
                self.page.keyboard.press("Space")
                self.page.keyboard.press("Backspace")
                self._wake_composer_events()
            except Exception:
                pass
        except StopIteration:
            pass
        except Exception as e:
            if self.log: self.log.warning("compose fill failed (%s); trying InputEvent/execCommand", e)
            try:
                ok = self.page.evaluate(_composer_js_arg("text", """
                  const el = _cgFindComposer();
                  if (!el) return false;
                  el.focus();
                  if (el.tagName === 'TEXTAREA' || el.tagName === 'INPUT') {
                    const proto = Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, 'value')
                      || Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value');
                    if (proto && proto.set) proto.set.call(el, text); else el.value = text;
                    el.dispatchEvent(new Event('input', { bubbles: true }));
                    el.dispatchEvent(new Event('change', { bubbles: true }));
                    return !!(el.value || '').trim();
                  }
                  try {
                    document.execCommand('selectAll', false, null);
                    document.execCommand('insertText', false, text);
                  } catch (_) {}
                  const cur = (el.innerText || '').trim();
                  if (!cur) {
                    el.textContent = text;
                    el.dispatchEvent(new InputEvent('beforeinput', { bubbles: true, cancelable: true, inputType: 'insertText', data: text }));
                    el.dispatchEvent(new InputEvent('input', { bubbles: true, inputType: 'insertText', data: text }));
                  }
                  el.dispatchEvent(new Event('input', { bubbles: true }));
                  el.dispatchEvent(new Event('change', { bubbles: true }));
                  return !!(el.innerText || '').trim();
                """), prompt)
                if ok:
                    filled = True
                    fill_how = "inputevent"
            except Exception as e2:
                if self.log: self.log.warning("compose InputEvent failed (%s)", e2)

        if not filled:
            # Space/Backspace wake only as fallback after fill / InputEvent fail
            try:
                self.page.keyboard.insert_text(prompt)
                fill_how = "insert_text"
                self.page.keyboard.press("Space")
                self.page.keyboard.press("Backspace")
                self._wake_composer_events()
            except Exception:
                pass

        time.sleep(0.35)
        ready = self.send_ready() if new_ui else True   # 老前端的 disabled 按钮强拆后能提交，不做就绪门禁
        if not ready:
            # 探针/重敲都没点亮（账号侧应用壳异常）：给页面一次 reload 机会，仍不行就快速换号，
            # 绝不在这里空转 420s（2026-11-02 acct5 实测）。
            try:
                self.page.keyboard.press("End")
                self.page.keyboard.press("Space")
                self.page.keyboard.press("Backspace")
            except Exception:
                pass
            time.sleep(0.6)
            ready = self.send_ready()
        if not ready and not getattr(self, "_retried_ready", False):
            self._retried_ready = True
            if getattr(self, "log", None):
                self.log.warning("send stays disabled (app shell not ready); reloading once")
            try:
                cur = (self.page.url or HOME_URL)
                self.page.goto(cur, wait_until=os.environ.get("CHATGPTWEB_WAIT_UNTIL", "commit"),
                               timeout=int(os.environ.get("CHATGPTWEB_GOTO_TIMEOUT_MS", "60000")))
                box = self.wait_hydration(timeout=25)
                if box:
                    self._arm_and_type(box, prompt, deadline=20) or self._insert_verified(box, prompt)
                    time.sleep(0.5)
                    ready = self._send_ready()
            except Exception as e:
                if getattr(self, "log", None): self.log.warning("ready-reload failed: %s", e)
        if not ready:
            if getattr(self, "log", None):
                self.log.warning("send never became ready (composer=%r); aborting turn as not_ready",
                                 (self.composer_text() or "")[:40])
            self._retried_ready = False
            return ("not_ready", "", None), None
        self._retried_ready = False
        if self.log:
            self.log.info("compose filled=%s how=%s send_ready=%s", filled or fill_how == "insert_text", fill_how, ready)

        # Re-verify thinking mode before sending only when a toggle button exists on this UI
        if think and (not isinstance(th, dict) or th.get("found")):
            self.set_thinking_mode(True)

        btn = None
        t_btn = time.monotonic()
        while time.monotonic() - t_btn < 3.0:
            try:
                for sel in SEND:
                    loc = self.page.locator(sel)
                    for idx in range(loc.count() - 1, -1, -1):
                        cand = loc.nth(idx)
                        if not _cand_really_visible(cand) or not cand.is_enabled():
                            continue
                        if hasattr(cand, "evaluate"):
                            try:
                                if cand.evaluate(f"e => !!(e.closest && e.closest({_COMPOSER_TURN_ANCESTOR!r}))"):
                                    continue
                            except Exception:
                                pass
                        btn = cand
                        break
                    if btn is not None:
                        break
                if btn is not None:
                    break
            except Exception:
                pass
            time.sleep(0.25)

        if getattr(self, "log", None):
            self.log.info("sending prompt (len=%d chars, fresh=%s)...", len(prompt), fresh)
        sent = False
        if btn is not None and btn.is_enabled():
            btn.click()
            sent = True
            if getattr(self, "log", None): self.log.info("send button clicked directly")
        else:
            if not new_ui:
                # 老前端：发送按钮长期 disabled 是常态，强拆 disabled 后点击是真能提交的（历史一直如此）。
                try:
                    sent = bool(self.page.evaluate(_composer_js("""
                        const el = _cgFindComposer();
                        if (el) el.focus();
                        const b = _cgFindSendBtn(el);
                        if (!b) return false;
                        b.removeAttribute('disabled'); b.removeAttribute('aria-disabled'); b.disabled = false;
                        b.click();
                        return true;
                    """)))
                    if sent and getattr(self, "log", None):
                        self.log.info("send button clicked via page evaluate (legacy UI)")
                except Exception:
                    sent = False
            if not sent:
                # 新前端：真键盘已经点亮编辑器，Enter 就是它的提交通道
                try:
                    box.focus()
                except Exception:
                    pass
                self.page.keyboard.press("Enter")
                sent = True
                if getattr(self, "log", None): self.log.info("pressed Enter to submit (no enabled send button)")

        # 提交确认：按钮偶发「点了没反应」，旧实现要白等 45s send_noop 才发现（2026-11-02 acct6 实测）。
        # 这里 3 秒内看输入框有没有清空；还留着就直接 Enter 再提交一次。
        if sent:
            t_send = time.monotonic()
            cleared = False
            while time.monotonic() - t_send < 3.0:
                if not (self.composer_text() or "").strip():
                    cleared = True
                    break
                time.sleep(0.4)
            if not cleared:
                still = (self.composer_text() or "").strip()
                if still and self._first(STOP, 500) is None:
                    if getattr(self, "log", None):
                        self.log.warning("send click was a no-op; composer still holds %d chars -> Enter fallback", len(still))
                    try:
                        box.focus(timeout=4000)
                        self.page.keyboard.press("Enter")
                        time.sleep(0.8)
                    except Exception as e:
                        if getattr(self, "log", None):
                            self.log.warning("Enter fallback failed: %s", e)
                        try:   # 焦点拿不到（页面已切到会话视图 = 其实发出去了）时直接敲回车
                            self.page.keyboard.press("Enter")
                        except Exception:
                            pass

        return None, {
            "tab_key": tab_key,
            "prompt": prompt,
            "timeout": timeout,
            "before": before,
            "before_html": before_html,
            "before_user": before_user,
            "before_imgs": before_imgs,
            "before_img_srcs": before_img_srcs,
            "last_meta": dict(self.last),
            "recover": 0,
            "noop_retried": False,
        }

    def _trigger_switched_recovery(self, prompt, timeout, tab_key=None):
        """Run one click_retry or reload+resend cycle and return (next_wd_kwargs_or_None)."""
        self._use_tab(tab_key)
        if tab_key and self.page is not None and hasattr(self.page, "bring_to_front"):
            try:
                self.page.bring_to_front()
            except Exception:
                pass
        if self.click_retry():
            base = self.snapshot()
            return dict(
                timeout=max(90, timeout // 2),
                before=base.get("count", 0),
                before_html=base.get("html") or "",
                prompt=prompt,
                before_user=base.get("user_count"),
                before_imgs=base.get("gen_img_count", 0),
            )
        try:
            self.page.reload(wait_until="commit", timeout=30000)
        except Exception as e:
            if getattr(self, "log", None): self.log.warning("reload failed: %s", e)
        box2 = self.wait_hydration(timeout=20)
        if not box2:
            return None
        try:
            box2.click(timeout=3000, force=True)
            box2.fill(prompt, force=True, timeout=20000)
            time.sleep(0.5)
            b2 = self._first(SEND, 3000)
            if b2 and b2.is_enabled():
                b2.click()
            else:
                box2.focus()
                self.page.keyboard.press("Enter")
            base = self.snapshot()
            return dict(
                timeout=timeout,
                before=base.get("count", 0),
                before_html=base.get("html") or "",
                prompt=prompt,
                before_user=base.get("user_count"),
                before_imgs=base.get("gen_img_count", 0),
            )
        except Exception as e:
            if getattr(self, "log", None): self.log.warning("resend after reload failed: %s", e)
            return None

    def _trigger_noop_resend(self, state):
        """Re-click Send once after wait_done timeout if composer still holds the prompt."""
        tab_key = state.get("tab_key")
        self._use_tab(tab_key)
        if tab_key and self.page is not None and hasattr(self.page, "bring_to_front"):
            try:
                self.page.bring_to_front()
            except Exception:
                pass
        prompt = state["prompt"]
        still = self.composer_text()
        if still and (prompt.strip()[:40] in still or still.strip() == prompt.strip()):
            if getattr(self, "log", None):
                self.log.warning("wait_done timeout; composer still holds prompt -> resend (send-noop recovery)")
            try:
                b2 = self._first(SEND, 2000)
                if b2 and b2.is_enabled():
                    b2.click()
                    if getattr(self, "log", None):
                        self.log.info("send button re-clicked after noop timeout")
                else:
                    self.page.keyboard.press("Control+Enter")
                    if getattr(self, "log", None):
                        self.log.info("Control+Enter after noop timeout")
            except Exception as e:
                if getattr(self, "log", None):
                    self.log.warning("send resend failed: %s", e)
            return True
        if getattr(self, "log", None):
            self.log.warning("wait_done timeout but composer is empty -> already sent, skip duplicate resend")
        return False

    def _finalize_reply(self, state, st, h, snap):
        cur_url = snap.get("url") or ""
        conv = cur_url if ("/c/" in cur_url or "/g/" in cur_url) else None
        if st != "ok":
            return st, "", conv
        md = html_to_md(h)
        try:
            captured_imgs = self._capture_turn_images(before_srcs=state["before_img_srcs"])
            if captured_imgs:
                md = merge_captured_images(md, captured_imgs)
        except Exception as e:
            if self.log:
                self.log.warning("capture_turn_images failed: %s", e)
        try:
            captured_files = self._capture_turn_files()
            if captured_files:
                md = merge_captured_files(md, captured_files)
        except Exception as e:
            if self.log:
                self.log.warning("capture_turn_files failed: %s", e)
        return st, md, conv

    def start_turn(self, prompt, url=None, timeout=120, fresh_prefix="", model=None, level=None, think=True, tab_key=None):
        """Start a non-blocking ChatGPT turn on `tab_key` and return (early_4tuple_or_None, turn_state)."""
        if self.donut is not None:
            st, md, conv = self._ask_donut(prompt, url=url, timeout=timeout, fresh_prefix=fresh_prefix,
                                          model=model, level=level, think=think)
            return (st, md, conv, dict(self.last)), None
        if tab_key:
            self._busy_tabs.add(tab_key)
        try:
            early, state = self._prepare_and_send(
                prompt, url=url, timeout=timeout, fresh_prefix=fresh_prefix,
                model=model, level=level, think=think, tab_key=tab_key,
            )
        except Exception:
            if tab_key:
                self._busy_tabs.discard(tab_key)
            raise
        if early is not None:
            if tab_key:
                self._busy_tabs.discard(tab_key)
            return (early[0], early[1], early[2], dict(self.last)), None
        state["wd"] = _wait_done_init(
            timeout=timeout, before=state["before"], before_html=state["before_html"],
            prompt=state["prompt"], before_user=state["before_user"], before_imgs=state["before_imgs"],
        )
        state["poll_interval"] = 0.35
        return None, state

    def poll_turn(self, state):
        """Run one non-blocking poll step for `state`; return None while still generating, or 4-tuple on completion."""
        tab_key = state.get("tab_key")
        self._use_tab(tab_key)
        self.last = state["last_meta"]
        res = wait_done_step(self, state["wd"])
        if res is None:
            return None
        st, h, snap = res
        if st in ("switched", "conv_error") and state["recover"] < 2:
            state["recover"] += 1
            if getattr(self, "log", None):
                self.log.warning("state=%s; attempting in-page recovery %d/2", st, state["recover"])
            kw = self._trigger_switched_recovery(state["prompt"], state["timeout"], tab_key=tab_key)
            if kw is not None:
                state["wd"] = _wait_done_init(**kw)
                return None
        if st == "timeout" and not state["noop_retried"]:
            state["noop_retried"] = True
            if self._trigger_noop_resend(state):
                state["wd"] = _wait_done_init(
                    timeout=state["timeout"], before=state["before"], before_html=state["before_html"],
                    prompt=state["prompt"], before_user=state["before_user"], before_imgs=state["before_imgs"],
                )
                return None
        out = self._finalize_reply(state, st, h, snap)
        self.last = state["last_meta"]
        if tab_key:
            self._busy_tabs.discard(tab_key)
        return out[0], out[1], out[2], dict(state["last_meta"])

    def finish_turn(self, state):
        if isinstance(state, dict) and state.get("tab_key"):
            self._busy_tabs.discard(state["tab_key"])

    def ask(self, prompt, url=None, timeout=120, fresh_prefix="", model=None, level=None, think=True, tab_key=None):
        """Send prompt to ChatGPT and return (state, markdown, conversation_url)."""
        if self.donut is not None:
            return self._ask_donut(prompt, url=url, timeout=timeout, fresh_prefix=fresh_prefix,
                                  model=model, level=level, think=think)
        early, state = self._prepare_and_send(
            prompt, url=url, timeout=timeout, fresh_prefix=fresh_prefix,
            model=model, level=level, think=think, tab_key=tab_key,
        )
        if early is not None:
            return early
        st, h, snap = wait_done(
            self, timeout=timeout, before=state["before"], before_html=state["before_html"],
            prompt=state["prompt"], before_user=state["before_user"], before_imgs=state["before_imgs"],
        )
        # 「你的账户已切换，请重新发送消息」/「Something went wrong」是网页端可自愈状态：
        # 旧代码只会一直等到 420s 超时（2026-11-01 acct6 事故）。这里点页面上的「重试」，
        # 或重载会话后再发一次，最多 2 轮。
        recover = 0
        while st in ("switched", "conv_error") and recover < 2:
            recover += 1
            if getattr(self, "log", None):
                self.log.warning("state=%s; attempting in-page recovery %d/2", st, recover)
            kw = self._trigger_switched_recovery(state["prompt"], timeout, tab_key=tab_key)
            if kw is None:
                break
            st, h, snap = wait_done(self, **kw)
            if st == "ok":
                break
        # Under memory pressure / shifted account the Send click can be a no-op: the composer keeps the
        # text and no bubble is added. Only re-send when the prompt really is still sitting in the box —
        # otherwise we would post the same question twice (2026-11-01 23:14 实测重复发送)。
        if st == "timeout" and self._trigger_noop_resend(state):
            st, h, snap = wait_done(
                self, timeout=timeout, before=state["before"], before_html=state["before_html"],
                prompt=state["prompt"], before_user=state["before_user"], before_imgs=state["before_imgs"],
            )
        return self._finalize_reply(state, st, h, snap)



    # ---- Donut / Wayfern CDP runtime (default) ---------------------------------
    def _start_donut(self):
        """Ensure one Wayfern per acct (chatgptweb_donut_profiles) and attach via raw CDP."""
        from donut_runtime import DonutSession, ensure_donut, donut_user_data_dir
        os.makedirs(os.path.join(DIR, "profiles"), mode=0o700, exist_ok=True)
        self.lockf = open(os.path.join(DIR, "profiles", self.acct + ".lock"), "w")
        fcntl.flock(self.lockf, fcntl.LOCK_EX)
        try:
            # Prefer the real desktop display Donut was logged in on (not xvfb).
            os.environ.setdefault("DISPLAY", ":0")
            os.environ.setdefault("XAUTHORITY", "/run/user/1000/gdm/Xauthority")
            port = ensure_donut(self.acct, log=self.log)
            self.donut_port = port
            self.donut = DonutSession(self.acct, port, log=self.log)
            # Expose donut as page-like so getattr(self.page, "url") / title() keep working.
            self.page = self.donut
            self.ctx = self.pw = None
            if self.log:
                self.log.info(
                    "donut runtime attached acct=%s port=%s ud=%s",
                    self.acct, port, donut_user_data_dir(self.acct),
                )
            return self
        except Exception:
            self.close()
            raise

    def _cf_title_donut(self) -> str:
        try:
            title = self.donut.title() if self.donut else ""
        except Exception:
            return ""
        if re.search(r"请稍候|请验证您是真人|just a moment|verify you are human|checking your browser", title, re.I):
            return title
        return ""

    def _open_donut(self, url=None):
        from donut_runtime import DonutBox
        target = url or HOME_URL
        d = self.donut
        cur = (d.url or "").rstrip("/")
        already_there = bool(cur and cur == target.rstrip("/"))
        goto_ms = int(os.environ.get("CHATGPTWEB_GOTO_TIMEOUT_MS", "60000"))
        # Fresh turn (url is None): force a New chat so we do not type into the
        # previously open /c/xxx that belonged to another Slack thread.
        if url is None:
            clicked = False
            for label in ("New chat", "新聊天", "新對話"):
                try:
                    if d.click_ax(label, want_roles=("button", "link")):
                        clicked = True
                        if self.log:
                            self.log.info("donut_new_chat_clicked label=%s", label)
                        break
                except Exception:
                    pass
            if clicked:
                time.sleep(0.6)
                cur = (d.url or "").rstrip("/")
                already_there = bool(cur and cur == target.rstrip("/"))
        if not already_there:
            try:
                d.goto(target, timeout_ms=goto_ms)
            except Exception as e:
                if self.log:
                    self.log.warning("donut goto failed: %s: %s", type(e).__name__, str(e)[:200])
                if is_network_error(e):
                    return "network_error", None, {"url": target, "body": "", "pagerr": True}
                raise
        box = self.wait_hydration(timeout=min(12, int(os.environ.get("CHATGPTWEB_HYDRATION_TIMEOUT", "25"))))
        cf_title = self._cf_title_donut()
        if box is None and cf_title:
            if self.log:
                self.log.warning("cloudflare interstitial (donut) title=%r; skip reloads", cf_title)
            return "cf_wall", None, {"url": d.url or target, "body": "", "title": cf_title}
        if box is None:
            remain = int(os.environ.get("CHATGPTWEB_HYDRATION_TIMEOUT", "25")) - 12
            if remain > 0:
                box = self.wait_hydration(timeout=remain)
        if box is None:
            err = self.page_error()
            for attempt in range(2):
                if self.log:
                    self.log.warning("donut compose missing (net_err=%r, try %d/2); re-goto", err, attempt + 1)
                time.sleep(1.5 + attempt)
                try:
                    d.goto(target, timeout_ms=goto_ms)
                except Exception as e:
                    if self.log:
                        self.log.warning("donut re-goto failed: %s", e)
                box = self.wait_hydration(timeout=int(os.environ.get("CHATGPTWEB_HYDRATION_RETRY_TIMEOUT", "15")))
                if box is not None:
                    break
                err = self.page_error() or err
            if box is None and self.log:
                self.log.warning("donut compose still missing after retries (net_err=%r)", err)
        for label in ("Got it", "好的", "继续", "Close", "关闭"):
            try:
                if d.click_ax(label, want_roles=("button",)):
                    break
            except Exception:
                pass
        snap = self.snapshot()
        if url and ("/c/" in url or "/g/" in url) and not snap.get("signin"):
            # Existing conversation: wait briefly for historical bubbles to mount & stabilize
            # so snap_before captures the real last assistant reply instead of an empty DOM.
            prev_cnt, prev_h = snap.get("count", 0), snap.get("html") or ""
            settle_end = time.monotonic() + float(os.environ.get("CHATGPTWEB_HISTORY_SETTLE_SEC", "6.0"))
            while time.monotonic() < settle_end:
                time.sleep(0.4)
                s = self.snapshot()
                cnt, h = s.get("count", 0), s.get("html") or ""
                snap = s
                if cnt > 0 and h and cnt == prev_cnt and h == prev_h:
                    break
                prev_cnt, prev_h = cnt, h
        return classify(snap, has_input=box is not None), box or (DonutBox() if snap and not snap.get("signin") else None), snap

    def _ask_donut(self, prompt, url=None, timeout=120, fresh_prefix="", model=None, level=None, think=True):
        """Donut CDP ask path: no Runtime.evaluate (Wayfern blocks it without paid plan)."""
        self.last = {"fresh": False}
        st, box, snap = self._open_donut(url)
        fresh = (not url) or ("/c/" not in str(url))
        if st in ("network_error", "cf_wall") and not (snap or {}).get("body"):
            if self.log:
                self.log.warning("donut open returned %s (empty body); fast-fail turn", st)
            return st, "", None
        if st != "ok" and url:
            if st in ("unsupported", "error", "network_error") and not (snap or {}).get("signin"):
                t_hyd = time.monotonic()
                while time.monotonic() - t_hyd < 25:
                    box = self.wait_hydration(timeout=10)
                    if box:
                        snap = self.snapshot()
                        st = classify(snap, has_input=True)
                        if st == "ok":
                            break
                    time.sleep(0.5)
            if st != "ok":
                if self.log:
                    self.log.warning("donut sticky url abandoned st=%s; starting fresh", st)
                st, box, snap = self._open_donut(None)
                fresh = True
        if st != "ok":
            return st, "", None
        self.last["fresh"] = fresh
        # Sticky session must stay on the remembered /c; never type into another chat.
        if url and "/c/" in url:
            want = url.rstrip("/").rsplit("/", 1)[-1]
            cur = (self.donut.url or "").rstrip("/")
            got = cur.rsplit("/", 1)[-1] if "/c/" in cur else ""
            if want and got and want != got:
                if self.log:
                    self.log.error("sticky_url_mismatch want=%s got=%s; re-goto", want[:12], got[:12])
                st2, box2, snap2 = self._open_donut(url)
                if st2 != "ok":
                    return "conv_error", "", None
                st, box, snap = st2, box2, snap2
                cur = (self.donut.url or "").rstrip("/")
                got = cur.rsplit("/", 1)[-1] if "/c/" in cur else ""
                if want and got and want != got:
                    if self.log:
                        self.log.error("sticky_url_mismatch persist want=%s got=%s", want[:12], got[:12])
                    return "conv_error", "", None
        # Model picker / thinking toggle need evaluate or fragile AX; skip for Donut path.
        self.last["model"] = model or "(donut-default)"
        if fresh and fresh_prefix:
            prompt = fresh_prefix + "\n\n" + prompt
        prompt = self._apply_prompt_cap(prompt, fresh=fresh, is_donut=True)
        snap_before = self.snapshot()
        before = snap_before.get("count", 0)
        before_html = snap_before.get("html") or ""
        before_user = snap_before.get("user_count")
        d = self.donut
        if not box:
            box = self.wait_hydration(timeout=12)
        if not box and not d.has_composer():
            if self.log:
                self.log.warning("donut: no compose input after hydration wait")
            return "error", "", None
        if not d.focus_composer():
            if self.log:
                self.log.warning("donut: could not focus composer")
            return "not_ready", "", None
        time.sleep(0.3)
        try:
            d.clear_and_type(prompt or "")
        except Exception as e:
            if self.log:
                self.log.warning("donut type failed: %s", e)
            return "not_ready", "", None
        time.sleep(0.4)
        # Pre-send Donut composer readback (not Playwright composer_text).
        typed = ""
        try:
            typed = (d.composer_text() or "").strip()
        except Exception as e:
            if self.log:
                self.log.warning("donut composer_text failed: %s", e)
            typed = ""
        if prompt and not typed:
            if self.log:
                self.log.warning("donut composer empty after type; abort send as not_ready (anti ghost)")
            return "not_ready", "", None
        if self.log:
            self.log.info(
                "donut sending prompt (len=%d chars, fresh=%s, composer=%d)...",
                len(prompt or ""),
                fresh,
                len(typed),
            )
        try:
            sent_ok = d.click_send()
        except Exception as e:
            if self.log:
                self.log.warning("donut send failed: %s", e)
            return "not_ready", "", None
        if not sent_ok and self.log:
            # Enter-only / no AX-CSS hit: keystroke is not DELIVERED; wait_done must see a new bubble.
            self.log.warning("donut click_send returned False; treating as unconfirmed until bubble/count advances")
        # Confirm composer actually cleared after send; if still populated, retry click_send once.
        if prompt:
            for _ in range(5):
                time.sleep(0.35)
                try:
                    if not (d.composer_text() or "").strip():
                        break
                except Exception:
                    break
            else:
                if self.log:
                    self.log.warning("donut composer still populated after send; retrying click_send")
                try:
                    d.click_send()
                except Exception:
                    pass
        st, h, snap = wait_done(self, timeout=timeout, before=before, before_html=before_html, prompt=prompt, before_user=before_user, before_imgs=before_imgs)
        recover = 0
        while st in ("switched", "conv_error") and recover < 2:
            recover += 1
            if self.log:
                self.log.warning("donut state=%s; recovery %d/2", st, recover)
            try:
                d.goto(url or HOME_URL, timeout_ms=30000)
            except Exception as e:
                if self.log:
                    self.log.warning("donut recovery goto failed: %s", e)
                break
            box2 = self.wait_hydration(timeout=20)
            if not box2 and not d.has_composer():
                break
            if not d.focus_composer():
                break
            try:
                d.clear_and_type(prompt or "")
                sent_ok = d.click_send()
                if not sent_ok and self.log:
                    self.log.warning("donut resend click_send=False; require bubble confirm")
            except Exception as e:
                if self.log:
                    self.log.warning("donut resend failed: %s", e)
                break
            base = self.snapshot()
            st, h, snap = wait_done(self, timeout=timeout, before=base.get("count", 0),
                                    before_html=base.get("html") or "", prompt=prompt,
                                    before_user=base.get("user_count"))
        if st == "timeout":
            try:
                sent_ok = d.click_send()
                if not sent_ok and self.log:
                    self.log.warning("donut timeout-retry click_send=False; require bubble confirm")
            except Exception:
                pass
            st, h, snap = wait_done(self, timeout=max(60, timeout // 2), before=before,
                                    before_html=before_html, prompt=prompt, noop_secs=45,
                                    before_user=before_user)
        cur_url = (snap or {}).get("url") or ""
        conv = cur_url if ("/c/" in cur_url or "/g/" in cur_url) else None
        if st != "ok":
            return st, "", conv
        md = html_to_md(h)
        return st, md, conv


Gemini = ChatGPT
