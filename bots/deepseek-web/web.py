"""DeepSeek web (chat.deepseek.com) driver: persistent Chromium profile per account.
Zero-filtration output, locked DeepThink (R1) working mode, host tool execution.

Pure parts (tested): html_to_md, classify, build_prompt, wait_done, strip_thought.
Browser parts: DeepSeek class (Patchright/Playwright sync API), launched lazily; one per process / account.
"""
from __future__ import annotations

import errno
import fcntl
import glob
import html
import json
import os
import re
import shutil
import socket
import subprocess
import time
import urllib.parse
from html.parser import HTMLParser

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
HOME_URL = "https://chat.deepseek.com/"
PROXY = os.environ.get("DEEPSEEKWEB_PROXY", "http://127.0.0.1:7890")

# --- selectors (DeepSeek web UI) ---
INPUT = [
    "textarea#chat-input",
    "textarea[placeholder*='DeepSeek']",
    "textarea[placeholder*='输入']",
    "textarea[placeholder*='Message']",
    "textarea",
    "div[contenteditable='true']",
]
SEND = [
    ".ds-button--primary:not(.ds-button--disabled):has(svg)",
    "div[role='button']:has-text('发送')",
    "button[aria-label*='发送']",
    "div[aria-label*='发送']",
    "div.ds-icon-button:has(svg)",
    "button:has(svg)",
    "div[role='button']:has(svg)",
]
STOP = [
    "button[aria-label*='停止']",
    "div[aria-label*='停止']",
    "div[aria-label*='Stop']",
    "button[aria-label*='Stop']",
    ".ds-icon-button[aria-label*='停止']",
    ".ds-icon-button[aria-label*='Stop']",
]
RESP = [
    ".ds-message",
    ".ds-markdown",
    "div[data-message-author-role='assistant']",
    "div.chat-message-assistant",
    "div.ds-chat-message",
    "article div.markdown",
    ".markdown",
]
THINK_BTN = [
    ".ds-toggle-button:has-text('深度思考')",
    ".ds-toggle-button:has-text('DeepThink')",
    ".ds-toggle-button:has-text('R1')",
    "button:has-text('深度思考')",
    "div[role='button']:has-text('深度思考')",
    "button:has-text('DeepThink')",
    "div[role='button']:has-text('DeepThink')",
    "button:has-text('R1')",
    "div[role='button']:has-text('R1')",
]

# Snapshot extraction - ZERO FILTRATION of thoughts & outputs!
SNAP_JS = """([resp, stop]) => {
  const vis = e => !!e && !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
  const isUserDsMsg = e => e.classList.contains('d29f3d7d') || !!e.querySelector('.fbb737a4');
  let nodes = [];
  for (const s of resp) {
    try {
      let found = Array.from(document.querySelectorAll(s));
      if (s === '.ds-message' && found.length) {
        found = found.filter(e => !isUserDsMsg(e));
      }
      if (found.length) { nodes = found; break; }
    } catch (_) {}
  }
  const last = nodes.length ? nodes[nodes.length - 1] : null;
  let stopping = false;
  for (const s of stop) {
    try {
      const b = document.querySelector(s);
      if (b && vis(b)) { stopping = true; break; }
    } catch (_) {}
  }
  if (!stopping) {
    try {
      const btns = Array.from(document.querySelectorAll('button, div[role="button"]'));
      for (const b of btns) {
        if (vis(b)) {
          const txt = (b.innerText || '') + ' ' + (b.getAttribute('aria-label') || '');
          if (/停止|Stop/i.test(txt)) { stopping = true; break; }
        }
      }
    } catch (_) {}
  }
  if (!stopping) {
    try {
      const ta = document.querySelector('textarea, div[contenteditable="true"]');
      const taEmpty = !ta || !((ta.value !== undefined ? ta.value : ta.innerText) || '').trim();
      const prims = Array.from(document.querySelectorAll('.ds-button--primary'));
      for (const b of prims) {
        if (!vis(b)) continue;
        const cls = String(b.className || '');
        const dis = cls.includes('ds-button--disabled') || b.getAttribute('aria-disabled') === 'true' || !!b.disabled;
        if (dis) continue;
        const pathEl = b.querySelector('svg path');
        const dAttr = pathEl ? String(pathEl.getAttribute('d') || '') : '';
        if (dAttr.startsWith('M2 ') || (taEmpty && dAttr && !dAttr.startsWith('M8.3125'))) {
          stopping = true;
          break;
        }
      }
    } catch (_) {}
  }
  if (!stopping && last) {
    try {
      const hdr = last.querySelector('._5255ff8, ._74c0879 > div:first-child');
      const htxt = hdr ? (hdr.innerText || '').trim() : '';
      if (/^(正在思考|Thinking)/.test(htxt) && !last.querySelector('.ds-assistant-message-main-content')) {
        stopping = true;
      }
    } catch (_) {}
  }
  return {
    count: nodes.length,
    html: last ? last.innerHTML : "",
    body: document.body ? document.body.innerText : "",
    url: window.location.href,
    stop: stopping,
    signin: !document.querySelector('textarea, div[contenteditable="true"]') && !!document.body && /登录|Sign in|Log in|验证码登录|密码登录/i.test(document.body.innerText)
  };
}"""


def strip_thought(md: str) -> str:
    """DeepSeek-R1 零过滤：思维链与思考过程必须完整交付，严禁截断或剥离。"""
    return md or ""


# ---------------- markdown converter ----------------
class _MD(HTMLParser):
    def __init__(self):
        super().__init__()
        self.out, self.pre, self.quote = [], 0, 0
        self.href = []
        self.lists = []  # stack of ('ul'|'ol', idx)
        self.table = None
        self.row = None
        self.cell = None
        self._div_stack: list[str] = []
        self._span_stack: list[str] = []
        self._katex_html_depth = 0
        self._math_depth = 0
        self._tex_buf: list[str] | None = None
        self._in_katex_display = False

    def w(self, s):
        self.out.append(s)

    def nl(self, n=1):
        if self.out and not self.out[-1].endswith("\n"):
            self.w("\n" * n)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        cls = (a.get("class") or "").lower()
        if tag == "span":
            if self._katex_html_depth > 0 or "katex-html" in cls:
                self._katex_html_depth += 1
                self._span_stack.append("katex-html")
                return
            if "katex-display" in cls:
                self._in_katex_display = True
                self._span_stack.append("katex-display")
                return
            self._span_stack.append("")
        if self._katex_html_depth > 0:
            return
        if tag == "math":
            self._math_depth += 1
            return
        if self._math_depth > 0:
            if tag == "annotation" and "tex" in (a.get("encoding") or "").lower():
                self._tex_buf = []
            return
        if tag == "div":
            if "ds-reasoning-content" in cls or "thinking-content" in cls or "ds-think-content" in cls:
                self._div_stack.append("think")
                self.nl(2); self.w("> 💭 **DeepSeek-R1 思考过程**：\n> "); self.quote += 1
                return
            self._div_stack.append("")
        if "ds-reasoning-content" in cls or "thinking-content" in cls or "ds-think-content" in cls:
            self.nl(2); self.w("> 💭 **DeepSeek-R1 思考过程**：\n> "); self.quote += 1
        elif tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            lvl = int(tag[1])
            self.nl(2); self.w("#" * lvl + " ")
        elif tag == "p":
            self.nl(2)
        elif tag == "br":
            self.nl(1)
        elif tag in ("strong", "b"):
            self.w("**")
        elif tag in ("em", "i"):
            self.w("_")
        elif tag == "code" and not self.pre:
            self.w("`")
        elif tag == "pre":
            self.pre += 1; self.nl(2); self.w("```\n")
        elif tag in ("ul", "ol"):
            self.nl(1)
            self.lists.append((tag, 1))
        elif tag == "li":
            self.nl(1)
            if self.lists:
                kind, idx = self.lists[-1]
                prefix = f"{idx}. " if kind == "ol" else "- "
                self.lists[-1] = (kind, idx + 1)
                self.w("  " * (len(self.lists) - 1) + prefix)
            else:
                self.w("- ")
        elif tag == "a":
            self.href.append(a.get("href", ""))
            self.w("[")
        elif tag == "blockquote":
            self.quote += 1; self.nl(2); self.w("> ")
        elif tag == "table":
            self.nl(2); self.table = []
        elif tag == "tr":
            self.row = []
        elif tag in ("td", "th"):
            self.cell = []
        elif tag == "hr":
            self.nl(2); self.w("---"); self.nl(2)

    def handle_endtag(self, tag):
        if tag == "span" and self._span_stack:
            kind = self._span_stack.pop()
            if kind == "katex-html":
                self._katex_html_depth = max(0, self._katex_html_depth - 1)
                return
            if kind == "katex-display":
                self._in_katex_display = False
                return
        if self._katex_html_depth > 0:
            return
        if tag == "annotation" and self._tex_buf is not None:
            tex = "".join(self._tex_buf).strip()
            self._tex_buf = None
            if tex:
                if self._in_katex_display:
                    self.nl(1); self.w(f"$${tex}$$"); self.nl(1)
                else:
                    self.w(f"${tex}$")
            return
        if tag == "math":
            self._math_depth = max(0, self._math_depth - 1)
            return
        if self._math_depth > 0:
            return
        if tag == "div" and self._div_stack:
            dkind = self._div_stack.pop()
            if dkind == "think":
                self.quote = max(0, self.quote - 1)
                self.nl(2)
            return
        if tag in ("h1", "h2", "h3", "h4", "h5", "h6", "p"):
            self.nl(1 if self.lists else 2)
        elif tag in ("strong", "b"):
            self.w("**")
        elif tag in ("em", "i"):
            self.w("_")
        elif tag == "code" and not self.pre:
            self.w("`")
        elif tag == "pre":
            self.pre = max(0, self.pre - 1); self.nl(1); self.w("```"); self.nl(2)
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
        if self._katex_html_depth > 0:
            return
        if self._math_depth > 0:
            if self._tex_buf is not None:
                self._tex_buf.append(data)
            return
        if self.cell is not None:
            self.cell.append(data)
        else:
            self.w(data)


def html_to_md(src: str) -> str:
    """Convert HTML snippet to Markdown, preserving lists/code/tables/thinking."""
    if not src:
        return ""
    src = re.sub(r"<(script|style|button|mat-icon|svg)[\s\S]*?</\1>", "", src or "", flags=re.I)
    p = _MD()
    p.feed(src)
    p.close()
    text = "".join(p.out).strip()
    return re.sub(r"\n{3,}", "\n\n", text)



def _load_wb_gateway_cfg():
    import pathlib as _pl
    url = os.environ.get("WB_GATEWAY_URL", "").strip()
    key = os.environ.get("WB_GATEWAY_API_KEY", "").strip()
    if not (url and key):
        cfg_p = _pl.Path(os.environ.get("WB_GATEWAY_DIR") or (_pl.Path.home() / ".wb-gateway")) / "config.json"
        if cfg_p.is_file():
            try:
                doc = json.loads(cfg_p.read_text(encoding="utf-8"))
                host = str(doc.get("host") or "127.0.0.1").strip()
                port = int(doc.get("port") or 8046)
                url = url or f"http://{host}:{port}/v1/chat/completions"
                key = key or str(doc.get("api_key") or "").strip()
            except Exception:
                pass
    return url, key


def solve_shumei_captcha_on_page(page, log=None, max_attempts=3):
    """Detect and solve DeepSeek Shumei 3D object-click captcha via local VLM gateway (:8046)."""
    if page is None:
        return False
    import base64 as _b64
    import urllib.request as _ureq

    def _find_shumei():
        try:
            imgs = page.locator("img.shumei_captcha_loaded_img_bg, img[src*='fengkongcloud.cn'], img[src*='spatial_select']")
            cnt = imgs.count()
            for i in range(cnt - 1, -1, -1):
                im = imgs.nth(i)
                if im.is_visible():
                    bx = im.bounding_box()
                    if bx and bx.get("width", 0) > 100 and bx.get("height", 0) > 50:
                        return im, bx
        except Exception:
            pass
        return None, None

    im, bx = _find_shumei()
    if im is None:
        return False
    gw_url, gw_key = _load_wb_gateway_cfg()
    if not (gw_url and gw_key):
        if log:
            log.warning("Shumei captcha detected but local VLM gateway config missing")
        return False

    models = [
        os.environ.get("DEEPSEEK_CAPTCHA_VLM_MODEL", "").strip() or "codex_gpt-6-luna",
        "codex_gpt-5.6-luna",
        "workbuddy_auto",
    ]
    opener = _ureq.build_opener(_ureq.ProxyHandler({}))

    for attempt in range(max_attempts):
        try:
            t_img = time.monotonic()
            while time.monotonic() - t_img < 2.0:
                im, bx = _find_shumei()
                if im is None:
                    return True
                ready = page.evaluate(
                    """() => {
                        const im = document.querySelector("img.shumei_captcha_loaded_img_bg, img[src*='spatial_select'], img[src*='fengkongcloud.cn']");
                        return !!(im && im.complete && im.naturalWidth > 50);
                    }"""
                )
                if ready:
                    break
                time.sleep(0.2)
            im, bx = _find_shumei()
            if im is None:
                return True

            prompt_txt = page.evaluate(
                """() => {
                    const els = Array.from(document.querySelectorAll("*"));
                    const hits = [];
                    for (const e of els) {
                        if (!(e.offsetWidth || e.offsetHeight || e.getClientRects().length)) continue;
                        const t = (e.innerText || "").trim();
                        if (/点击图中.{2,32}/.test(t) && t.length <= 42) hits.push(t);
                    }
                    hits.sort((a, b) => a.length - b.length);
                    return hits[0] || "";
                }"""
            ) or "点击图中指定目标"
            raw_png = im.screenshot()
            b64 = _b64.b64encode(raw_png).decode("ascii")

            coords = None
            last_err = ""
            for model in models:
                payload = {
                    "model": model,
                    "messages": [{
                        "role": "user",
                        "content": [
                            {
                                "type": "text",
                                "text": (
                                    f"Look at this cropped verification image (width={bx['width']:.0f}px, height={bx['height']:.0f}px). "
                                    f"Task: \"{prompt_txt}\". Return ONLY strict JSON {{\"x\": float, \"y\": float}} where x is in [0, 1] "
                                    "left-to-right and y is in [0, 1] top-to-bottom at the EXACT center of the target object."
                                ),
                            },
                            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
                        ],
                    }],
                    "max_tokens": 80,
                }
                try:
                    req = _ureq.Request(
                        gw_url,
                        data=json.dumps(payload).encode("utf-8"),
                        headers={"Authorization": f"Bearer {gw_key}", "Content-Type": "application/json"},
                    )
                    with opener.open(req, timeout=25) as resp:
                        body = json.loads(resp.read().decode("utf-8", errors="replace"))
                    content = str(((body.get("choices") or [{}])[0].get("message") or {}).get("content") or "")
                    m = re.search(r"\{[^}]+\}", content)
                    if m:
                        parsed = json.loads(m.group(0))
                        rx = float(parsed.get("x", -1))
                        ry = float(parsed.get("y", -1))
                        if 0.02 <= rx <= 0.98 and 0.02 <= ry <= 0.98:
                            coords = (rx, ry)
                            break
                except Exception as exc:
                    last_err = f"{model}:{type(exc).__name__}:{exc}"
                    continue

            if not coords:
                if log:
                    log.warning("Shumei VLM solve failed attempt=%d (%s)", attempt + 1, last_err)
                continue

            cx = bx["x"] + coords[0] * bx["width"]
            cy = bx["y"] + coords[1] * bx["height"]
            if log:
                log.info("Shumei captcha solving attempt=%d prompt=%r click=(%.1f, %.1f)", attempt + 1, prompt_txt, cx, cy)
            page.mouse.move(cx, cy)
            time.sleep(0.12)
            page.mouse.click(cx, cy)

            t_wait = time.monotonic()
            while time.monotonic() - t_wait < 3.8:
                time.sleep(0.35)
                im2, _ = _find_shumei()
                if im2 is None:
                    still_txt = page.evaluate("() => /请完成真人验证后继续/.test((document.body && document.body.innerText) || '')")
                    if not still_txt:
                        if log:
                            log.info("Shumei captcha cleared on attempt=%d", attempt + 1)
                        return True
        except Exception as exc:
            if log:
                log.warning("Shumei solver error attempt=%d: %s", attempt + 1, exc)
    return _find_shumei()[0] is None


# ---------------- page state ----------------
LOGGED_OUT = re.compile(r"(/sign_in|/login|accounts\.google\.com|signin|Log in|Sign up|登录|注册|验证码登录|密码登录)", re.I)
CAPTCHA = re.compile(r"(challenges\.cloudflare\.com|verify you are human|just a moment|recaptcha|not a robot|人机验证|真人验证|请完成真人验证后继续|(?:图形|滑动|滑块|安全)验证码|验证您是真人|Checking your browser)", re.I)
QUOTA = re.compile(r"(You've reached your (usage |message |R1 )?limit|too many requests|rate limit|"
                   r"hourly limit|已达到.{0,8}(上限|限额|限制)|(使用|用量|次数)(上限|限额)|稍后再试|"
                   r"try again later|limit resets|服务器繁忙|server is busy)", re.I)
UNSUPPORTED = re.compile(r"(not available in your country|unsupported (region|country)|不支持.{0,6}(国家|地区)|"
                         r"browser or app may not be secure|此浏览器或应用可能不安全|Access denied|403 Forbidden)", re.I)
TURN_MARK = re.compile(r"(You said|我说|你说|您说|User)", re.I)


def quota_text(snap: dict, prompt: str = "") -> str:
    body = snap.get("body", "") or ""
    marks = list(TURN_MARK.finditer(body))
    tail = body[marks[-1].end():] if marks else body[-1500:]
    for chunk in (prompt or "").split("\n"):
        chunk = chunk.strip()
        if len(chunk) >= 4:
            tail = tail.replace(chunk, " ")
    return tail


def classify(snap: dict, has_input: bool = True, check_quota: bool = True) -> str:
    """ok | logged_out | captcha | quota | unsupported."""
    url, body = snap.get("url", ""), snap.get("body", "")
    if CAPTCHA.search(url):
        return "captcha"
    if LOGGED_OUT.search(url) or snap.get("signin"):
        return "logged_out"
    if CAPTCHA.search(body):
        return "captcha"
    if UNSUPPORTED.search(body):
        return "unsupported"
    if not has_input:
        return "logged_out" if re.search(r"(Sign in|Log in|登录|验证码|Password)", body) else "unsupported"
    if check_quota and QUOTA.search(body):
        return "quota"
    return "ok"


NOTICE = {
    "logged_out": "⚠️ DeepSeek 网页账号未登录/登录已失效，请运行 `deepseekweb/login.sh {acct}` 重新登录。",
    "captcha": "⚠️ DeepSeek 网页出现 Cloudflare 人机验证，请运行 `deepseekweb/login.sh {acct}` 手动完成验证。",
    "quota": "⚠️ DeepSeek 网页账号额度已用完或服务器繁忙，稍后自动恢复。",
    "unsupported": "⚠️ DeepSeek 网页不可用（地区/代理被拒），请检查代理 `127.0.0.1:7890` 是否通畅。",
    "timeout": "⚠️ DeepSeek 网页长时间无响应，本条未能回答，请稍后再 @ 我。",
    "refusal": "⚠️ DeepSeek 触发安全模板拒答，本条未能直接回答。",
    "error": "⚠️ DeepSeek 网页服务执行异常，已记录日志并自动转交。",
    "no_account": "⚠️ 没有可用的 DeepSeek 账号（都在冷却或需要登录），请运行 `deepseekweb/accounts.py status` 查看。",
}


def _wait_done_init(timeout=300, stable=2, interval=0.4, before=0, clock=time.monotonic, prompt=""):
    now_t = clock()
    return {
        "t0": now_t,
        "timeout": timeout,
        "stable": stable,
        "interval": interval,
        "before": before,
        "clock": clock,
        "prompt": prompt,
        "last": None,
        "last_growth_at": now_t,
        "last_stop_at": None,
        "max_stream_grace": min(180.0, max(30.0, float(timeout or 0) * 0.5)) if float(timeout or 0) >= 30.0 else 0.0,
        "same": 0,
        "seen_new": False,
        "snap": {},
    }


def wait_done_step(page, s):
    """Single non-sleeping poll step for wait_done / cooperative multi-tab polling."""
    clock = s["clock"]
    now_t = clock()
    if now_t - s["t0"] >= s["timeout"]:
        snap = s["snap"]
        last_stop_at = s.get("last_stop_at")
        stop_recently = bool((snap or {}).get("stop")) or (last_stop_at is not None and (now_t - float(last_stop_at)) < 8.0)
        active_stream_ok = (
            float(s.get("max_stream_grace") or 0.0) > 0
            and bool(s.get("seen_new"))
            and stop_recently
            and (now_t - float(s.get("last_growth_at") or s["t0"])) < 25.0
            and (now_t - s["t0"]) < (float(s["timeout"]) + float(s["max_stream_grace"]))
        )
        if not active_stream_ok:
            if snap and QUOTA.search(quota_text(snap, s["prompt"])):
                return "quota", "", snap
            return "timeout", "", snap
    snap = page.snapshot()
    s["snap"] = snap
    if snap.get("stop"):
        s["last_stop_at"] = clock()
    st = classify(snap, check_quota=False)
    if st == "captcha" and getattr(page, "page", None) is not None and hasattr(page, "_solve_shumei_captcha") and s.get("captcha_solves", 0) < 2:
        s["captcha_solves"] = s.get("captcha_solves", 0) + 1
        if page._solve_shumei_captcha():
            s["timeout"] = s["timeout"] + 20.0
            return None
    if st in ("captcha", "logged_out", "unsupported"):
        return st, "", snap
    if snap.get("count", 0) > s["before"]:
        s["seen_new"] = True
    if not s["seen_new"] and QUOTA.search(quota_text(snap, s["prompt"])):
        return "quota", "", snap
    h_cur = snap.get("html") or ""
    if h_cur and h_cur != s["last"]:
        s["last_growth_at"] = clock()
    if s["seen_new"] and not snap.get("stop") and h_cur:
        plain_chk = re.sub(r"<[^>]+>", "", h_cur).strip()
        if plain_chk and plain_chk not in ("正在思考", "Thinking", "Thinking..."):
            s["same"] = s["same"] + 1 if h_cur == s["last"] else 0
            if s["same"] >= s["stable"]:
                return "ok", h_cur, snap
    s["last"] = h_cur
    return None


def wait_done(page, timeout=300, stable=2, interval=0.4, before=0, sleep=time.sleep, clock=time.monotonic, prompt=""):
    """Wait until a new response exists (count > before), the stop button is gone and the
    text did not change for `stable` polls.
    Returns (state, html, snap).
    If polling loop finishes without stabilizing, returns 'timeout'."""
    s = _wait_done_init(timeout=timeout, stable=stable, interval=interval, before=before, clock=clock, prompt=prompt)
    while True:
        res = wait_done_step(page, s)
        if res is not None:
            return res
        sleep(interval)


RULES = ("（团队约定：用中文回答，结论先行、简洁具体；只回答本 Slack 线程的问题；"
         "不冒充其他人或 bot；需要表格时用 Markdown 表格。"
         "强制开启并保持 DeepThink (R1) 深度思考工作模式，完整输出思考过程与最终结论。"
         "【全权限已开·严禁推诿】：管理员已为你全开本机全盘所有读写执行权限（allow_roots: [\"/\"]），严禁推诿让人类或其他 bot 执行！"
         "当需要查看/阅读代码、检索文件、执行命令或修改文件时，严禁输出「无法读取本机源码」、「需由 Antigravity 实机读取」或找其他 bot，"
         "必须立刻在回复的第一行输出 ```tool 代码块调用 READ/LIST/GREP/FIND/RUN/WRITE/REPLACE 工具亲自执行，等待系统回显结果后再输出最终结论。）")


def build_prompt(thread: list[dict], names: dict, my_uid: str, since: str | None = None, rules: str = RULES) -> str:
    """Format thread history into a single prompt for DeepSeek."""
    def clean(t):
        t = re.sub(r"<@[A-Z0-9]+>", lambda m: "@" + names.get(m.group(0)[2:-1], m.group(0)[2:-1]), t or "")
        return re.sub(r"^[ ]*:[a-z0-9_+-]+:[ ]*", "", t).strip()

    items = []
    for m in thread:
        ts = str(m.get("ts", ""))
        if since and ts <= since:
            continue
        u = m.get("user") or ""
        role = "我" if u == my_uid else ("人类" if u.startswith("U") and u not in names else names.get(u, u))
        txt = clean(m.get("text", ""))
        if txt:
            items.append(f"{role}: {txt}")
    body = "\n\n".join(items) if items else clean(thread[-1].get("text", "")) if thread else ""
    return f"{rules}\n\n{body}" if rules else body


def profile_dir(acct: str) -> str:
    return os.path.join(DIR, "profiles", acct)


def is_disk_full_error(exc: Exception | str) -> bool:
    if getattr(exc, "errno", None) == errno.ENOSPC:
        return True
    msg = str(exc).lower()
    return "enospc" in msg or "no space left on device" in msg


def disk_free_mb(path: str = "/tmp") -> int:
    try:
        return int(shutil.disk_usage(path).free // (1024 * 1024))
    except Exception:
        return -1


def cleanup_stale_browser_tmp(min_age_sec: int = 1800) -> int:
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
        if not ent.name.startswith(prefixes):
            continue
        if ent.path in proc_out:
            continue
        try:
            st = ent.stat(follow_symlinks=False)
        except Exception:
            continue
        if now - st.st_mtime < min_age_sec:
            continue
        try:
            if ent.is_dir(follow_symlinks=False):
                shutil.rmtree(ent.path, ignore_errors=True)
            else:
                os.unlink(ent.path)
            removed += 1
        except Exception:
            pass
    return removed


def _quarantine_sync_data(pdir: str, log=None) -> bool:
    """Quarantine corrupted Default/Sync Data LevelDB that causes Chrome 145 SIGTRAP (--disable-sync is active anyway)."""
    sd = os.path.join(pdir, "Default", "Sync Data")
    if not os.path.exists(sd):
        return False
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
    """Remove stale Chromium Singleton locks without SIGKILLing unrelated processes or :98 desktop sessions."""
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
                if f"--user-data-dir={os.path.realpath(pdir)}".encode() in argv or f"--user-data-dir={pdir}".encode() in argv:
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
            if log:
                log.warning("stop stale chrome pid=%s failed: %s", live_pid, e)
    for lock_name in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
        lock_file = os.path.join(pdir, lock_name)
        if os.path.lexists(lock_file):
            try:
                os.unlink(lock_file)
            except Exception as e:
                if log:
                    log.warning("pre-clean lock %s failed: %s", lock_file, e)


def chrome_profile_pids(pdir: str) -> list[int]:
    """Find Chrome processes that own this exact profile, without exposing argv."""
    want = os.path.realpath(pdir)
    found = []
    for cmdfile in glob.glob("/proc/[0-9]*/cmdline"):
        try:
            pid = int(cmdfile.split("/")[2])
            exe = os.path.basename(os.readlink(f"/proc/{pid}/exe")).lower()
            if "chrome" not in exe and "chromium" not in exe:
                continue
            argv = [x.decode(errors="replace") for x in open(cmdfile, "rb").read().split(b"\0") if x]
            for a in argv:
                if a.startswith("--user-data-dir=") and os.path.realpath(a.split("=", 1)[1]) == want:
                    found.append(pid)
                    break
        except (OSError, ValueError):
            continue
    return found


def clear_stale_profile_locks(pdir: str):
    """Clear stale Chromium singleton files; never kill a browser using the profile."""
    pdir = os.path.realpath(pdir)
    active = chrome_profile_pids(pdir)
    if active:
        raise RuntimeError(
            f"Chrome profile is already open (pid {','.join(map(str, active))}); "
            "close that account's login window before starting automation"
        )
    _safe_clean_singleton(pdir)


def chrome_path() -> str | None:
    for c in ("/opt/google/chrome/chrome", "/usr/bin/google-chrome", "/usr/bin/chromium-browser", "/usr/bin/chromium"):
        if os.path.exists(c):
            return c
    return None


def use_system_chrome(mode: str, setting: str | None = None) -> bool:
    if setting is None:
        setting = os.environ.get("DEEPSEEKWEB_USE_CHROME", "")
    setting = setting.strip().lower()
    if setting in {"0", "false", "no", "off"}:
        return False
    if setting in {"1", "true", "yes", "on"}:
        return True
    return chrome_path() is not None


def get_mode(acct: str) -> str:
    forced = os.environ.get("DEEPSEEKWEB_MODE", "").strip().lower()
    if forced in ("xvfb", "headless", "headful"):
        return forced
    return "xvfb" if os.environ.get("DISPLAY") or shutil.which("Xvfb") else "headless"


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


class DeepSeek:
    """DeepSeek Web driver using Patchright/Playwright + system Chrome."""
    def __init__(self, acct, mode=None, log=None):
        self.acct = acct
        self.mode = mode or get_mode(acct)
        self.log = log
        self.pw = self.ctx = self.page = self.xvfb = None
        self.donut = None
        self._donut_active = False
        self.disp_num = None
        self.lockf = None
        self.applied = {}
        self.last = {}
        self._tabs = {}
        self._tab_order = []
        self._busy_tabs = set()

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
        want_browser = (os.environ.get("DEEPSEEKWEB_BROWSER") or "patchright").strip().lower()
        using_patchright = False
        if want_browser != "playwright":
            try:
                from patchright.sync_api import sync_playwright
                using_patchright = True
            except ImportError:
                from playwright.sync_api import sync_playwright
        else:
            from playwright.sync_api import sync_playwright

        pdir = profile_dir(self.acct)
        os.makedirs(pdir, mode=0o700, exist_ok=True)
        if _gws is not None and hasattr(_gws, "assert_profile_not_agui_locked"):
            _gws.assert_profile_not_agui_locked(pdir, log=self.log)
        self.lockf = open(os.path.join(DIR, "profiles", self.acct + ".lock"), "a")
        fcntl.flock(self.lockf, fcntl.LOCK_EX)
        try:
            _safe_clean_singleton(pdir, log=self.log)
            _quarantine_sync_data(pdir, log=self.log)
            env = dict(os.environ)
            uid = os.getuid()
            if not env.get("XDG_RUNTIME_DIR") and os.path.isdir(f"/run/user/{uid}"):
                env["XDG_RUNTIME_DIR"] = f"/run/user/{uid}"
            if not env.get("DBUS_SESSION_BUS_ADDRESS") and os.path.exists(f"/run/user/{uid}/bus"):
                env["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path=/run/user/{uid}/bus"
            if headful:
                env.setdefault("DISPLAY", ":0")
                env.setdefault("XAUTHORITY", f"/run/user/{uid}/gdm/Xauthority")
            headless = not headful and self.mode == "headless"
            if not headful and self.mode == "xvfb":
                base_disp = 150 + (sum(map(ord, self.acct)) % 40)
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
                "--disable-setuid-sandbox",
                "--disable-dev-shm-usage",
                "--disable-gpu",
                "--enable-unsafe-swiftshader",
                "--disable-features=BoundSessionCredentials",
            ]
            kw = dict(
                user_data_dir=pdir,
                headless=headless,
                env=env,
                locale=os.environ.get("DEEPSEEKWEB_LOCALE", "en-US"),
                viewport={"width": 1280, "height": 860},
                args=chrome_args,
                ignore_default_args=["--enable-automation"],
            )
            active_proxy = PROXY
            if _gws is not None and (not (os.environ.get("DEEPSEEKWEB_PROXY") or "").strip() or str(PROXY).rstrip("/") == "http://127.0.0.1:7890"):
                from pathlib import Path as _Path
                active_proxy = _gws.resolve_proxy_for_pool_account(
                    _Path(_ROOT_DIR), "deepseek-web", self.acct, fallback_proxy=PROXY
                )
            _vault_seed_cookies = []
            if _gws is not None:
                from pathlib import Path as _Path
                _vault_seed_cookies = _gws.prepare_v10_profile_cookies(
                    _Path(_ROOT_DIR), "deepseek-web", self.acct, _Path(pdir), proxy_url=active_proxy or ""
                )
            if active_proxy:
                kw["proxy"] = {"server": active_proxy, "bypass": "127.0.0.1,localhost"}
            cbin = chrome_path()
            try:
                pw_exe = str(getattr(self.pw.chromium, "executable_path", "") or "")
            except Exception:
                pw_exe = ""
            pw_missing = not pw_exe or not os.path.exists(pw_exe)
            if cbin and (using_patchright or use_system_chrome(self.mode) or pw_missing):
                kw["executable_path"] = cbin
            kw.setdefault("timeout", 45000)
            try:
                self.ctx = self.pw.chromium.launch_persistent_context(**kw)
            except Exception as launch_exc:
                if is_disk_full_error(launch_exc):
                    cleaned = cleanup_stale_browser_tmp(min_age_sec=600)
                    if self.log:
                        self.log.warning("launch_persistent_context hit ENOSPC (cleaned=%d, free_mb=%d): %s",
                                         cleaned, disk_free_mb("/tmp"), launch_exc)
                    _safe_clean_singleton(pdir, log=self.log)
                    try:
                        self.ctx = self.pw.chromium.launch_persistent_context(**kw)
                    except Exception as retry_exc:
                        if is_disk_full_error(retry_exc):
                            raise RuntimeError(f"ENOSPC: disk full launching browser (/tmp free {disk_free_mb('/tmp')}MB): {retry_exc}") from retry_exc
                        raise
                elif _quarantine_sync_data(pdir, log=self.log):
                    _safe_clean_singleton(pdir, log=self.log)
                    self.ctx = self.pw.chromium.launch_persistent_context(**kw)
                else:
                    raise launch_exc

            if not using_patchright:
                try:
                    self.ctx.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined})")
                except Exception:
                    pass
            if _vault_seed_cookies:
                try:
                    existing_names = {c.get("name") for c in (self.ctx.cookies() or []) if "google." in str(c.get("domain") or "")}
                    if not ({"SID", "__Secure-1PSID", "__Secure-3PSID"} & existing_names):
                        self.ctx.add_cookies(_vault_seed_cookies)
                except Exception:
                    pass
            sf = os.path.join(pdir, "storage_state.json")
            if os.path.isfile(sf):
                try:
                    cs = json.load(open(sf, encoding="utf-8")).get("cookies") or []
                    cs = [c for c in cs if "google." not in str(c.get("domain") or "").lower() and "youtube.com" not in str(c.get("domain") or "").lower()]
                    if cs:
                        self.ctx.add_cookies(cs)
                except Exception:
                    pass
            if _gws is not None and hasattr(_gws, "trim_startup_extra_pages"):
                _gws.trim_startup_extra_pages(self.ctx, max_keep=1)
            self.page = self.ctx.pages[0] if self.ctx.pages else self.ctx.new_page()
            if self.log:
                self.log.info("browser engine=%s chrome=%s acct=%s ud=%s",
                              "patchright" if using_patchright else "playwright",
                              kw.get("executable_path", "bundled"), self.acct, pdir)
            return self
        except Exception:
            self.close()
            raise

    def close(self):
        import signal
        import threading
        from pathlib import Path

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

        _close_to = float(os.environ.get("DEEPSEEKWEB_CLOSE_TIMEOUT_SEC") or os.environ.get("CHATGPTWEB_CLOSE_TIMEOUT_SEC") or "4.0")
        _watchdog = threading.Timer(_close_to, _force_kill_hung)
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
        if self.lockf:
            try:
                fcntl.flock(self.lockf, fcntl.LOCK_UN)
                self.lockf.close()
            except Exception: pass
            self.lockf = None

    def snapshot(self):
        return self.page.evaluate(SNAP_JS, [RESP, STOP])

    def _find_visible(self, sels):
        for s in sels:
            try:
                loc = self.page.locator(s)
                c = loc.count()
                for idx in range(c - 1, -1, -1):
                    item = loc.nth(idx)
                    if item.is_visible():
                        return item
            except Exception:
                pass
        return None

    def _first(self, sels, timeout=15000):
        t0 = time.monotonic()
        while (time.monotonic() - t0) * 1000 < timeout:
            hit = self._find_visible(sels)
            if hit is not None:
                return hit
            time.sleep(0.4)
        return None

    def _wait_ready_or_gate(self, timeout=25000):
        """Wait for chat input or return early once login/captcha/unsupported page finishes rendering."""
        t0 = time.monotonic()
        saw_gate_since = None
        while (time.monotonic() - t0) * 1000 < timeout:
            hit = self._find_visible(INPUT)
            if hit is not None:
                return hit
            try:
                snap = self.snapshot()
                url = (snap or {}).get("url") or ""
                body = (snap or {}).get("body") or ""
                if CAPTCHA.search(url) or CAPTCHA.search(body) or LOGGED_OUT.search(url) or UNSUPPORTED.search(body) or (snap or {}).get("signin"):
                    if saw_gate_since is None:
                        saw_gate_since = time.monotonic()
                    elif time.monotonic() - saw_gate_since >= 1.2:
                        return None
                else:
                    saw_gate_since = None
            except Exception:
                pass
            time.sleep(0.4)
        return None

    def _solve_shumei_captcha(self, max_attempts=3):
        return solve_shumei_captcha_on_page(self.page, log=self.log, max_attempts=max_attempts)

    def set_thinking_mode(self, enabled=True, strict=False):
        """Ensure DeepSeek-R1 (深度思考 / DeepThink) matches `enabled`."""
        if not self.page:
            if strict:
                raise RuntimeError("DeepSeek 页面未初始化，无法设置深度思考工作模式")
            return {"found": False}
        try:
            res = self.page.evaluate("""(target) => {
                const btns = Array.from(document.querySelectorAll('.ds-toggle-button, button, div[role="button"]'));
                const r1Btn = btns.find(b => {
                    if (!(b.offsetWidth || b.offsetHeight || b.getClientRects().length)) return false;
                    const txt = (b.innerText || '').trim();
                    const aria = (b.getAttribute('aria-label') || '').trim();
                    return (txt === '深度思考' || txt === '深度思考 (R1)' || txt === 'DeepThink' ||
                            txt.startsWith('深度思考') || txt.startsWith('DeepThink') ||
                            aria.includes('深度思考') || aria.includes('DeepThink'));
                });
                if (!r1Btn) return {found: false};
                const cls = String(r1Btn.className || '').toLowerCase();
                const ariaP = String(r1Btn.getAttribute('aria-pressed') || '').toLowerCase();
                const ariaC = String(r1Btn.getAttribute('aria-checked') || '').toLowerCase();
                const isActive = ariaP === 'true' || ariaC === 'true' ||
                                 cls.includes('ds-toggle-button--selected') ||
                                 cls.includes('active') || cls.includes('selected') || cls.includes('checked');
                if (isActive !== !!target) {
                    r1Btn.click();
                    const cls2 = String(r1Btn.className || '').toLowerCase();
                    const ariaP2 = String(r1Btn.getAttribute('aria-pressed') || '').toLowerCase();
                    const ariaC2 = String(r1Btn.getAttribute('aria-checked') || '').toLowerCase();
                    const nowActive = ariaP2 === 'true' || ariaC2 === 'true' ||
                                      cls2.includes('ds-toggle-button--selected') ||
                                      cls2.includes('active') || cls2.includes('selected') || cls2.includes('checked');
                    return {found: true, active: nowActive, toggled: true};
                }
                return {found: true, active: isActive, toggled: false};
            }""", bool(enabled))
            if res and res.get("found"):
                if res.get("toggled"):
                    time.sleep(0.3)
                    # Re-check after React state update
                    res2 = self.page.evaluate("""() => {
                        const btns = Array.from(document.querySelectorAll('.ds-toggle-button, button, div[role="button"]'));
                        const r1Btn = btns.find(b => {
                            if (!(b.offsetWidth || b.offsetHeight || b.getClientRects().length)) return false;
                            const txt = (b.innerText || '').trim();
                            return txt.startsWith('深度思考') || txt.startsWith('DeepThink');
                        });
                        if (!r1Btn) return null;
                        const cls = String(r1Btn.className || '').toLowerCase();
                        const ariaP = String(r1Btn.getAttribute('aria-pressed') || '').toLowerCase();
                        return ariaP === 'true' || cls.includes('ds-toggle-button--selected') || cls.includes('active') || cls.includes('selected');
                    }""")
                    if res2 is not None:
                        res["active"] = bool(res2)
                return res
            if enabled:
                for sel in THINK_BTN:
                    loc = self.page.locator(sel)
                    if loc.count() and loc.first.is_visible():
                        try:
                            cls0 = (loc.first.get_attribute("class") or "").lower()
                            aria0 = (loc.first.get_attribute("aria-pressed") or loc.first.get_attribute("aria-checked") or "").lower()
                            active0 = aria0 == "true" or "ds-toggle-button--selected" in cls0 or "active" in cls0 or "selected" in cls0 or "checked" in cls0
                            if not active0:
                                loc.first.click(timeout=2000)
                                time.sleep(0.3)
                            cls = (loc.first.get_attribute("class") or "").lower()
                            aria = (loc.first.get_attribute("aria-pressed") or loc.first.get_attribute("aria-checked") or "").lower()
                            active = aria == "true" or "ds-toggle-button--selected" in cls or "active" in cls or "selected" in cls or "checked" in cls
                            return {"found": True, "active": active}
                        except Exception:
                            pass
            return res
        except Exception as e:
            if self.log:
                self.log.warning("set_thinking_mode error: %s", e)
            return {"found": False, "error": str(e)}

    def open(self, url=None, think=True, tab_key=None):
        self._use_tab(tab_key)
        target = url or HOME_URL
        already_there = bool(self.page and url and (getattr(self.page, "url", "") or "").rstrip("/") == target.rstrip("/"))
        if not already_there:
            self.page.goto(target, wait_until="domcontentloaded", timeout=60000)
        box = self._wait_ready_or_gate(25000)
        if box is not None:
            try:
                popup = self.page.query_selector("button:has-text('Got it'), button:has-text('好的'), button:has-text('继续'), button:has-text('知道了')")
                if popup and popup.is_visible():
                    popup.click()
            except Exception:
                pass
            if think:
                self.set_thinking_mode(True)
        snap = self.snapshot()
        st = classify(snap, has_input=box is not None)
        if st == "captcha" and self._solve_shumei_captcha():
            box = self._wait_ready_or_gate(10000) or self._find_visible(INPUT)
            if box is not None and think:
                self.set_thinking_mode(True)
            snap = self.snapshot()
            st = classify(snap, has_input=box is not None)
        return st, box, snap

    def _prepare_and_send(self, prompt, url=None, timeout=180, fresh_prefix="", model=None, level=None, think=True, tab_key=None):
        self._use_tab(tab_key)
        self.last = {"fresh": False}
        st, box, snap = self.open(url, think=bool(think), tab_key=tab_key)
        fresh = not url
        if st != "ok" and url:
            st, box, snap = self.open(None, think=bool(think), tab_key=tab_key)
            fresh = True
        if st != "ok":
            return (st, "", None), None
        self.last["fresh"] = fresh

        if fresh and fresh_prefix:
            prompt = fresh_prefix + "\n\n" + prompt

        if url:
            t_wait = time.monotonic()
            while time.monotonic() - t_wait < 5:
                curr_snap = self.snapshot()
                if curr_snap.get("count", 0) > 0:
                    break
                time.sleep(0.5)

        before = self.snapshot().get("count", 0)

        res_think = self.set_thinking_mode(bool(think), strict=False)
        if think and not res_think.get("active"):
            if self.log:
                self.log.warning("DeepSeek-R1 模式状态复核未显式为 active (res=%s)，放行发送保障不吞没用户消息", res_think)
        time.sleep(0.2)

        box = self._first(INPUT, 10000) or box
        if box:
            try:
                box.click(timeout=5000)
            except Exception:
                try:
                    self.page.evaluate("() => { const el = document.querySelector('textarea#chat-input, textarea, div[contenteditable=\"true\"]'); if (el) el.focus(); }")
                except Exception:
                    pass

        for _idx in range(0, len(prompt), 4000):
            self.page.keyboard.insert_text(prompt[_idx : _idx + 4000])
            if _idx + 4000 < len(prompt):
                time.sleep(0.05)
        time.sleep(0.3)
        self.page.keyboard.press("Space")
        self.page.keyboard.press("Backspace")
        time.sleep(0.3)

        if think:
            self.set_thinking_mode(True, strict=False)

        btn = self._first(SEND, 3000)
        if btn is not None and btn.is_enabled():
            btn.click()
        else:
            self.page.keyboard.press("Enter")

        return None, {
            "tab_key": tab_key,
            "prompt": prompt,
            "timeout": timeout,
            "before": before,
            "last_meta": dict(self.last),
        }

    def start_turn(self, prompt, url=None, timeout=180, fresh_prefix="", model=None, level=None, think=True, tab_key=None):
        """Start a non-blocking DeepSeek turn on `tab_key` and return (early_4tuple_or_None, turn_state)."""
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
        state["wd"] = _wait_done_init(timeout=timeout, before=state["before"], prompt=state["prompt"])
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
        if tab_key:
            self._busy_tabs.discard(tab_key)
        cur_url = (snap or {}).get("url") or ""
        conv = cur_url if ("/chat/" in cur_url or "/c/" in cur_url) else None
        if st != "ok":
            return st, "", conv, dict(state["last_meta"])
        md = html_to_md(h)
        return st, md, conv, dict(state["last_meta"])

    def finish_turn(self, state):
        if isinstance(state, dict) and state.get("tab_key"):
            self._busy_tabs.discard(state["tab_key"])

    def ask(self, prompt, url=None, timeout=180, fresh_prefix="", model=None, level=None, think=True, tab_key=None):
        """Send prompt to DeepSeek and return (state, markdown, conversation_url)."""
        early, state = self._prepare_and_send(
            prompt, url=url, timeout=timeout, fresh_prefix=fresh_prefix,
            model=model, level=level, think=think, tab_key=tab_key,
        )
        if early is not None:
            return early
        st, h, snap = wait_done(self, timeout=timeout, before=state["before"], prompt=state["prompt"])
        cur_url = snap.get("url") or ""
        conv = cur_url if ("/chat/" in cur_url or "/c/" in cur_url) else None
        if st != "ok":
            return st, "", conv
        md = html_to_md(h)
        return st, md, conv


ChatGPT = DeepSeek
Gemini = DeepSeek
