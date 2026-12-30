"""Gemini web (gemini.google.com) driver: persistent Chromium profile per account, pure helpers testable without a browser.

Pure parts (tested): html_to_md, classify, build_prompt, wait_done (works on any object with .snapshot()).
Browser parts: Gemini class (Playwright sync API), launched lazily; one per process / account.
"""
from __future__ import annotations

import fcntl, hashlib, html, json, os, re, shutil, subprocess, time
from html.parser import HTMLParser

DIR = os.path.dirname(os.path.abspath(__file__))
import sys
from pathlib import Path
_ROOT_DIR = os.path.abspath(os.path.join(DIR, "..", ".."))
_SHARED_DIR = os.path.join(_ROOT_DIR, "bots", "shared")
if _SHARED_DIR not in sys.path:
    sys.path.insert(0, _SHARED_DIR)
try:
    import google_web_sso as _gws
except Exception:
    _gws = None
HOME_URL = "https://gemini.google.com/app"
PROXY = os.environ.get("GEMINIWEB_PROXY", "http://127.0.0.1:7890")
BACKUP_PROXY = os.environ.get("GEMINIWEB_BACKUP_PROXY", "http://127.0.0.1:10809")


def use_donut_browser() -> bool:
    """Donut CDP when GEMINIWEB_BROWSER=donut; else Playwright profiles.

    The helper lives in the untracked deployment module donut_runtime.py.
    Import failure must not flip a Playwright host onto Donut.
    """
    try:
        from donut_runtime import browser_mode
        return browser_mode() == "donut"
    except Exception:
        v = (os.environ.get("GEMINIWEB_BROWSER") or "playwright").strip().lower()
        return v not in {"patchright", "playwright", "profiles", "chrome", "system", "legacy", ""}


# --- selectors (several fallbacks; Gemini UI changes and may be Chinese) ---
INPUT = ["rich-textarea div.ql-editor[contenteditable='true']", "div.ql-editor[contenteditable='true']",
         "div[contenteditable='true'][role='textbox']"]
SEND = ["button[data-test-id='send-button']", "button[aria-label='发送消息']", "button.send-button",
        "button[aria-label*='Send']", "button[aria-label*='Enviar']", "button[aria-label*='Kirim']",
        "button[aria-label*='Envoyer']", "button[aria-label*='Senden']", "button[aria-label*='发送']",
        "button[aria-label='发送']", "button.mat-mdc-icon-button:has(mat-icon[fonticon='arrow_upward'])"]
STOP = ["button[data-test-id='stop-button']", "button[aria-label*='停止']", "button[aria-label*='Stop']",
        "button[aria-label*='Parar']", "button[aria-label*='Hentikan']",
        "button[aria-label*='Arrêter']", "button.stop", "mat-icon[fonticon='stop']"]
RESP = ["model-response message-content .markdown", "model-response .markdown", "message-content .markdown",
        ".model-response-text", "[data-model-response-turn-id]"]

SNAP_JS = """([resp, stop]) => {
  const vis = e => !!e && !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
  let nodes = [];
  for (const s of resp) { nodes = Array.from(document.querySelectorAll(s)); if (nodes.length) break; }
  const last = nodes.length ? nodes[nodes.length - 1] : null;
  let stopping = false;
  for (const s of stop) { for (const e of document.querySelectorAll(s)) if (vis(e)) stopping = true; }
  let thoughtLen = 0;
  try {
    const scope = (last && (last.closest('model-response, [data-model-response-turn-id]') || last.parentElement)) || document;
    const tEls = scope.querySelectorAll('model-thoughts, [data-test-id*="thought"], .thoughts-container, mat-expansion-panel');
    tEls.forEach(e => { thoughtLen += ((e.innerText || e.textContent || "").length); });
  } catch (_) {}
  return {url: location.href, count: nodes.length, html: last ? last.innerHTML : "",
          thought_len: thoughtLen,
          stop: stopping,
          signin: !!document.querySelector('a[href*="accounts.google.com/ServiceLogin"], a[href*="accounts.google.com/v3/signin"]') && ![...document.querySelectorAll('a[aria-label*="Google"], button[aria-label*="Google"]')].some(e => (e.getAttribute('aria-label')||'').includes('@')),
          body: (document.body ? document.body.innerText : "").slice(0, 4000)};
}"""


# ---------------- HTML -> Markdown ----------------
class _MD(HTMLParser):
    BLOCK = {"p", "div", "section", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "table", "ul", "ol", "pre", "hr"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self.lists, self.pre, self.href = [], [], 0, []
        self.row, self.cell, self.table, self.quote = None, None, None, 0
        self.images = []

    def w(self, s):
        if self.cell is not None:
            self.cell.append(s)
        else:
            self.out.append(s)

    def nl(self, n=1):
        if self.cell is not None:
            return
        cur = "".join(self.out[-3:])
        have = len(cur) - len(cur.rstrip("\n"))
        if self.out and have < n:
            self.out.append("\n" * (n - have))

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self.nl(2); self.w("#" * min(int(tag[1]), 3) + " ")
        elif tag == "p":
            # <li><p>: keep the text on the "1. " / "- " marker line (管理员 2026-10-17：编号后断行)
            if not (self.lists and re.search(r"(?:^|\n)[ ]*(?:\d+\.|-) $", "".join(self.out[-3:]))):
                self.nl(2 if not self.lists else 1)
            if self.quote: self.w("> ")
        elif tag == "br":
            self.w("\n")
        elif tag in ("strong", "b"):
            self.w("**")
        elif tag in ("em", "i"):
            self.w("_")
        elif tag == "code" and not self.pre:
            self.w("`")
        elif tag == "pre":
            self.nl(2); self.pre += 1; self.w("```\n")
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
        elif tag in ("td", "th"):
            if self.row is not None and self.cell is not None:
                self.row.append("".join(self.cell).strip().replace("|", "\\|").replace("\n", " "))
            self.cell = None
        elif tag == "tr":
            if self.table is not None and self.row is not None:
                self.table.append(self.row)
            self.row = None
        elif tag == "table":
            rows = self.table or []
            if rows:
                n = max(len(r) for r in rows)
                rows = [r + [""] * (n - len(r)) for r in rows]
                lines = ["| " + " | ".join(rows[0]) + " |", "|" + "---|" * n]
                lines += ["| " + " | ".join(r) + " |" for r in rows[1:]]
                self.out.append("\n".join(lines))
            self.table = None; self.nl(2)

    def handle_data(self, data):
        if self.table is not None and self.cell is None:
            return
        if not self.pre:
            data = re.sub(r"\s+", " ", data)
            if not "".join(self.out[-1:]).strip() and data == " ":
                return
        self.w(data)


def html_to_md(src: str) -> str:
    src = re.sub(r"<(script|style|button|mat-icon|svg)[\s\S]*?</\1>", "", src or "", flags=re.I)
    p = _MD(); p.feed(src); p.close()
    text = "".join(p.out)
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return html.unescape(text).strip()


# Gemini (4 Argon 等) 有时把思考过程当正文输出：开头「🫧thought …」或「:bubbles:思考：…」，正文常从第一个 ### 标题开始
THOUGHT_HEAD = re.compile(r"^\s*(?:🫧\s*|:bubbles:\s*)?(?:thoughts?|thinking\b|思考)[:：]?\s*", re.I)
_ANS_HEAD = re.compile(r"(?:^|\n)#{1,3}[ \t]+(?![`'\"]).*[\u4e00-\u9fff]")
_CJK = re.compile(r"[\u4e00-\u9fff]")


def strip_thought(md: str) -> str:
    """Drop a leaked thinking preamble ({:thought…} or 🫧thought … or 🫧思考：…); return md unchanged when there is none."""
    s = re.sub(r"^\{:thought[\s\S]*?\}\]?\s*", "", md or "").strip()
    m = THOUGHT_HEAD.match(s)
    if not m:
        return s or (md or "")
    body = s[m.end():]
    if "]]>" in body:
        body = body.split("]]>", 1)[1].strip()
    h = _ANS_HEAD.search(body)
    if h:
        return body[h.start():].strip()
    div = re.search(r"\n\s*(?:---+|===+)\s*\n", body)
    if div:
        return body[div.end():].strip()
    return ""


# ---------------- page state ----------------
LOGGED_OUT = re.compile(r"(accounts\.google\.com|myaccount\.google\.com/(?:restrictions|disabled)|ServiceLogin|signin)", re.I)
CAPTCHA = re.compile(r"(/sorry/|unusual traffic|异常流量|recaptcha|not a robot|不是自动程序|验证您是真人)", re.I)
# Usage-limit banners (EN / ZH / VI). Generic "try again later" alone is NOT enough: it must sit next to a
# limit word. Only matched against page text the user did not write (prompt echo, sidebar titles and the
# thinking stream are excluded, see quota_text) and only while Gemini is not generating.
QUOTA = re.compile(r"(reached your (daily |usage |message )?limit|(usage|daily|message) limit|limit resets|"
                   r"limit.{0,40}try again later|已达到.{0,8}(上限|限额|限制)|(使用|用量|次数)(上限|限额)|额度已用|"
                   r"đã (đạt|dùng hết).{0,20}(giới hạn|hạn mức)|giới hạn (sử dụng|sử dụng hằng ngày|tin nhắn)|"
                   r"hạn mức.{0,30}(đặt lại|thử lại sau))", re.I)
# A limit that names a model (e.g. "limit for 4 Argon", "giới hạn cho mô hình") -> switch model, not account.
MODEL_LIMIT = re.compile(r"(\bmodel\b|模型|mô hình|Argon|\bPro\b|Flash|Ultra|Thinking|Deep Think)", re.I)
STRICT = re.compile(r"(you('ve| have) reached your (daily |usage |message )?limit|已达到.{0,8}(上限|限额)|"
                    r"bạn đã (đạt|dùng hết).{0,20}(giới hạn|hạn mức))", re.I)
TURN_MARK = re.compile(r"(You said|Bạn đã nói|你说|您说)", re.I)


def quota_text(snap: dict, prompt: str = "") -> str:
    """Body text that may carry a limit banner: after the last user-turn marker (drops sidebar titles and
    older turns), with the echoed prompt removed."""
    body = snap.get("body", "") or ""
    marks = list(TURN_MARK.finditer(body))
    tail = body[marks[-1].end():] if marks else body[-1500:]
    for chunk in (prompt or "").split("\n"):
        chunk = chunk.strip()
        if len(chunk) >= 4:
            tail = tail.replace(chunk, " ")
    return tail


def limit_kind(snap: dict, prompt: str = "") -> str | None:
    """None | "quota" (account) | "model_limit" (only the selected model is capped)."""
    if snap.get("stop"):
        return None
    txt = quota_text(snap, prompt)
    if snap.get("html"):
        # a response exists: a real limit reply is a short message that STARTS with the banner; an answer that
        # merely discusses limits (or quotes these words) must not count
        resp = html_to_md(snap["html"]).strip()
        m = STRICT.search(resp[:200]) if len(resp) < 400 else None
    else:
        m = QUOTA.search(txt)
    if not m:
        return None
    txt = resp if snap.get("html") else txt
    around = txt[max(0, m.start() - 120):m.end() + 160]
    return "model_limit" if MODEL_LIMIT.search(around) else "quota"


UNSUPPORTED = re.compile(r"(isn.t (currently )?(supported|available) in your (country|region)|"
                         r"不支持.{0,6}(国家|地区)|browser or app may not be secure|此浏览器或应用可能不安全)", re.I)


def classify(snap: dict, has_input: bool = True) -> str:
    """ok | logged_out | captcha | quota | unsupported."""
    url, body = snap.get("url", ""), snap.get("body", "")
    if CAPTCHA.search(url) or CAPTCHA.search(body):
        return "captcha"
    if LOGGED_OUT.search(url) or snap.get("signin"):
        return "logged_out"  # anonymous Gemini works too, but we only use the signed-in account
    if UNSUPPORTED.search(body):
        # Only treat as unsupported if on /app. Root gemini.google.com has static marketing text that matches UNSUPPORTED.
        if "/app" in url or snap.get("composer") or snap.get("stop"):
            return "unsupported"
    if not has_input:
        # Missing composer is transient (hydration / wrong tab / notebooks UI), not a geo ban.
        # Mapping that to unsupported used to mark warm Donut accounts invalid for hours.
        if re.search(r"(Sign in|登录)", body) or snap.get("signin"):
            return "logged_out"
        return "error"
    if not snap.get("html") and limit_kind(snap):
        return "quota"
    return "ok"


EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
NOTICE = {"busy": "⚠️ Gemini 浏览器或账号正忙，本条等待已到上限；未关闭其他任务，请稍后重试。",
          "logged_out": "⚠️ Gemini 网页账号未登录/登录已失效，请在桌面双击「Gemini 添加账号」或运行 `geminiweb/login.sh {acct}` 重新登录（已自动切到其他健康账号）。",
          "captcha": "⚠️ Gemini 网页出现人机验证，请运行 `geminiweb/login.sh {acct}` 手动完成验证。",
          "quota": "⚠️ Gemini 网页账号额度已用完，稍后自动恢复。",
          "unsupported": "⚠️ Gemini 网页不可用（地区/浏览器被拒），请检查代理或运行 `geminiweb/login.sh {acct}`。",
          "timeout": "⚠️ Gemini 网页长时间无响应，本条未能回答，请稍后再 @ 我。",
          "refusal": "⚠️ Gemini 触发内容审查/安全模板拒答（已尝试脱敏重试与切号均未解决），本条未能直接回答，请调整提问或提供更小范围的文件。",
          "error": "⚠️ Gemini 网页服务执行异常，已记录日志并自动转交。",
          "unrelated": "⚠️ 本轮没有拿到针对你这个问题的回答（规则同步回执或上一轮旧回复已丢弃），请再 @ 我一次。",
          "model": "⚠️ Gemini 模型/强度没能按设置切换（{extra}），本条照常回答。发 `模型列表` 查看可选项。",
          "no_account": "⚠️ 没有可用的 Gemini 账号（都在冷却或需要登录），请运行 `geminiweb/accounts.py status` 查看。"}


def _wait_done_init(timeout=120, stable=2, interval=0.35, before=0, clock=time.monotonic,
                    prompt="", pre_html="", idle_after_stop=40, no_start_grace=45, stop_no_text_grace=None):
    pre_html = pre_html or ""
    if stop_no_text_grace is None:
        env_grace = os.environ.get("GEMINIWEB_STOP_NO_TEXT_GRACE", "").strip()
        if env_grace.isdigit() and int(env_grace) > 0:
            stop_no_text_grace = int(env_grace)
        else:
            t_val = float(timeout or 120)
            stop_no_text_grace = (
                max(120, min(int(t_val * 0.75), 240))
                if len(prompt or "") >= 500
                else max(90, min(int(t_val * 0.65), 180))
            )
    now_t = clock()
    return {
        "t0": now_t,
        "timeout": timeout,
        "stable": stable,
        "interval": interval,
        "before": before,
        "clock": clock,
        "prompt": prompt,
        "pre_html": pre_html,
        "baseline_html": pre_html,
        "idle_after_stop": idle_after_stop,
        "no_start_grace": no_start_grace,
        "stop_no_text_grace": stop_no_text_grace,
        "last": None,
        "last_thought_len": 0,
        "saw_thought_growth": False,
        "last_growth_at": now_t,
        "last_stop_at": None,
        "max_stream_grace": min(180.0, max(30.0, float(timeout or 0) * 0.5)) if float(timeout or 0) >= 30.0 else 0.0,
        "same": 0,
        "seen_new": False,
        "snap": {},
        "hits": 0,
        "polls": 0,
        "saw_stop": False,
        "idle_since": None,
        "stop_no_text_since": None,
    }


def wait_done_step(page, s):
    """Single non-sleeping poll step for wait_done / cooperative multi-tab polling."""
    clock = s["clock"]
    now_t = clock()
    snap = s["snap"]
    seen_new = s["seen_new"]
    if now_t - s["t0"] >= s["timeout"]:
        last_stop_at = s.get("last_stop_at")
        stop_recently = bool(snap.get("stop")) or (last_stop_at is not None and (now_t - float(last_stop_at)) < 8.0)
        active_stream_ok = (
            float(s.get("max_stream_grace") or 0.0) > 0
            and (seen_new or bool(s.get("saw_thought_growth")))
            and stop_recently
            and (now_t - float(s.get("last_growth_at") or s["t0"])) < 25.0
            and (now_t - s["t0"]) < (float(s["timeout"]) + float(s["max_stream_grace"]))
        )
        if not active_stream_ok:
            return ("partial" if seen_new and snap.get("html") else "timeout"), (snap.get("html", "") if seen_new else ""), snap
    snap = page.snapshot()
    s["snap"] = snap
    s["polls"] += 1
    st = classify(snap)
    if st in ("captcha", "logged_out"):
        return st, "", snap
    html = snap.get("html") or ""
    thought_len = int(snap.get("thought_len") or 0)
    thought_grew = thought_len > 0 and thought_len != int(s.get("last_thought_len") or 0)
    s["last_thought_len"] = thought_len
    if thought_grew:
        s["saw_thought_growth"] = True
        s["last_growth_at"] = clock()
    if html and html != s["last"]:
        s["last_growth_at"] = clock()
    if snap.get("count", 0) > s["before"]:
        s["seen_new"] = True
    # Same-node rewrite: count stuck, HTML changed after send / vs pre_html.
    if html and not snap.get("stop"):
        if s["baseline_html"] and html != s["baseline_html"] and abs(len(html) - len(s["baseline_html"])) >= 40:
            s["seen_new"] = True
        elif s["pre_html"] and html != s["pre_html"] and abs(len(html) - len(s["pre_html"])) >= 40:
            s["seen_new"] = True
    if s["polls"] == 1 and html and not s["baseline_html"]:
        s["baseline_html"] = html
    kind = limit_kind(dict(snap, html=html if s["seen_new"] else ""), s["prompt"])
    s["hits"] = s["hits"] + 1 if kind else 0
    if kind and s["hits"] >= 2 and clock() - s["t0"] > 3:
        return kind, "", snap
    if s["seen_new"] and not snap.get("stop") and html:
        s["same"] = s["same"] + 1 if html == s["last"] else 0
        if s["same"] >= s["stable"]:
            return "ok", html, snap
    if snap.get("stop"):
        s["saw_stop"] = True
        s["last_stop_at"] = clock()
        s["idle_since"] = None
        if (
            s["seen_new"]
            and html
            and len(html) >= 40
            and html == s["last"]
            and not thought_grew
            and (clock() - float(s.get("last_growth_at") or s["t0"])) >= 45.0
        ):
            log = getattr(page, "log", None)
            if log:
                log.info(
                    "wait_done phantom-stop settled after %.0fs (count=%s html=%d)",
                    clock() - float(s.get("last_growth_at") or s["t0"]), snap.get("count"), len(html),
                )
            return "ok", html, snap
        has_fresh_html = bool(s["seen_new"] or (html and html != s["baseline_html"]) or thought_grew)
        if has_fresh_html:
            s["stop_no_text_since"] = None
        else:
            if s["stop_no_text_since"] is None:
                s["stop_no_text_since"] = clock()
            st_grace = float(s.get("stop_no_text_grace") or 28)
            if (not s["seen_new"]) and (not html) and (not s["saw_thought_growth"]) and thought_len == 0:
                dead_spin_cap = float(os.environ.get("GEMINIWEB_DEAD_SPIN_GRACE", "95") or 95)
                if dead_spin_cap > 0:
                    st_grace = min(st_grace, dead_spin_cap)
            if st_grace > 0 and (clock() - s["stop_no_text_since"]) >= st_grace:
                log = getattr(page, "log", None)
                if log:
                    log.warning(
                        "wait_done early-timeout (stop-stuck idle=%.0fs count=%s html=%d seen_new=%s)",
                        clock() - s["stop_no_text_since"], snap.get("count"), len(html), s["seen_new"],
                    )
                return "timeout", "", snap
    elif s["seen_new"]:
        s["idle_since"] = None
        s["stop_no_text_since"] = None
    else:
        s["stop_no_text_since"] = None
        if html != s["last"] or s["idle_since"] is None:
            s["idle_since"] = clock()
        else:
            grace = s["idle_after_stop"] if s["saw_stop"] else s["no_start_grace"]
            if grace > 0 and (clock() - s["idle_since"]) >= grace:
                log = getattr(page, "log", None)
                if log:
                    log.warning(
                        "wait_done early-timeout (saw_stop=%s idle=%.0fs count=%s html=%d seen_new=%s)",
                        s["saw_stop"], clock() - s["idle_since"], snap.get("count"), len(html), s["seen_new"],
                    )
                return "timeout", "", snap
    s["last"] = html
    elapsed = clock() - s["t0"]
    interval = s["interval"]
    if s["polls"] == 1 or int(elapsed) // 30 != int(elapsed - interval) // 30:
        log = getattr(page, "log", None)
        if log:
            log.info("wait_done t=%.0fs polls=%d count=%s stop=%s html=%d seen_new=%s",
                     elapsed, s["polls"], snap.get("count"), snap.get("stop"),
                     len(html), s["seen_new"])
    return None


def wait_done(page, timeout=120, stable=2, interval=0.35, before=0, sleep=time.sleep, clock=time.monotonic,
              prompt="", pre_html="", idle_after_stop=40, no_start_grace=45, stop_no_text_grace=None):
    """Wait until a new response exists, stop is gone, and HTML is stable.

    Donut/AX often keeps `count` flat while the same node is rewritten. Treat a
    meaningful HTML change vs pre_html (and vs the first post-send snapshot) as
    seen_new so we do not sit for the full timeout after a real reply.
    Conversely, when Gemini stops generating (stop=False) with no new reply node
    and completely frozen DOM for `idle_after_stop` seconds (or never starts for
    `no_start_grace` seconds), break early as timeout so relay can fail over.
    """
    s = _wait_done_init(
        timeout=timeout, stable=stable, interval=interval, before=before, clock=clock,
        prompt=prompt, pre_html=pre_html, idle_after_stop=idle_after_stop,
        no_start_grace=no_start_grace, stop_no_text_grace=stop_no_text_grace,
    )
    while True:
        res = wait_done_step(page, s)
        if res is not None:
            return res
        snap = s["snap"]
        html_len = len(s["last"] or "")
        sleep(max(interval, 3.0 if html_len > 20000 or snap.get("stop") else interval))


def get_antigravity_uid() -> str:
    """Dynamically resolve the Antigravity Bot UID for the current machine."""
    uid = os.environ.get("ANTIGRAVITY_UID")
    if uid:
        return uid
    root = os.path.dirname(DIR)
    # 1. Try reading bots.json in OPENAB_HOME
    try:
        bots_path = os.path.join(root, "bots.json")
        if os.path.isfile(bots_path):
            with open(bots_path, "r", encoding="utf-8") as f:
                bots = json.load(f)
            for b in bots:
                if b.get("name") in ("antigravity", "agy") or b.get("backend") == "agy":
                    if b.get("bot_id"):
                        return b["bot_id"]
    except Exception:
        pass
    # 2. Try reading state/bot_ids.json
    try:
        ids_path = os.path.join(root, "state", "bot_ids.json")
        if os.path.isfile(ids_path):
            with open(ids_path, "r", encoding="utf-8") as f:
                ids_data = json.load(f)
            if "antigravity" in ids_data:
                return ids_data["antigravity"]
            if "agy" in ids_data:
                return ids_data["agy"]
    except Exception:
        pass
    return "U0EXAMPLE012"


def get_rules() -> str:
    """Short always-on chat rules.

    Full ONBOARDING_MEMORY.md is imported once per Donut account via Gemini
    Settings → 将记忆导入 (see relay ensure_onboarding_memory), NOT pasted into
    every composer turn.
    """
    agy_uid = get_antigravity_uid()
    return ("（团队约定：用中文回答，结论先行、简洁具体；只回答本 Slack 线程的问题；"
            "不冒充其他人或 bot；需要表格时用 Markdown 表格。"
            "首句直接给结论，不要自我介绍、不写过程独白，不要输出英文思考过程（thought），正文直接用中文 Markdown。"
            "需要运行命令、执行脚本或修改文件时，严禁推给人类手动操作：优先用自己的 RUN / WRITE / REPLACE 工具直接做；"
            "需要运行命令、执行脚本或修改文件时，严禁推给人类手动操作，也严禁推给其他 bot 协助执行，必须由你自身调用 DSH Gateway（```tool）直接执行；"
            "\n【在编成员法定呼叫原生语法（开会/讨论/向同事提问必须使用带尖括号的原生语法，严禁写纯文本）】\n"
            "• ChatGPT-Web (chatgpt-web1-leishen): <@U0EXAMPLE006>\n"
            "• ChatGPT-Codex (CLI / ChatGPT-leishen): <@U0EXAMPLE002>\n"
            "• Cursor-leishen: <@U0EXAMPLE003>\n"
            "• Claude-leishen: <@U0EXAMPLE004>\n"
            "• Antigravity-leishen: <@U0EXAMPLE001>\n"
            "• Grok-leishen: <@U0EXAMPLE014>\n"
            "【队长组织讨论铁律】管理员要求队长组织讨论时，绝对不允许队长自己草拟方案；必须使用上述原生语法逐一点名组员提交方案，或者直接调用 DEBATE/RUN 命令行拉起组内讨论！"
            "【记忆】全机员工培训记忆库已通过「将记忆导入 Gemini」写入本账号记忆；按记忆执行，勿要求用户重述。）")



RULES = None  # resolved via get_rules() each turn; no full-onboarding cache

_PROMPT_LIMIT = 20000
_CLIP_NOTE = "…[培训记忆过长，已截断；下面这条是本轮必须回答的用户问题]…"


def _fit_prompt(rules: str, context: str, question: str, limit: int = _PROMPT_LIMIT) -> str:
    """Fit rules + context + the current ask into `limit`.

    The historical `join[:limit]` cut from the front, so once ONBOARDING_MEMORY
    passed 20000 characters the Slack question at the end was deleted and the
    model only saw a rules dump. Keep the question, then recent context, and
    clip the rules prefix to whatever room is left.
    """
    rules = (rules or "").strip()
    context = (context or "").strip()
    question = (question or "").strip()

    def join(rule, ctx, ask):
        return "\n\n".join(p for p in (rule, ctx, ask) if p)

    if not question:
        return join(rules, context, "")[:limit]
    if len(question) >= limit:
        return question[-limit:]
    sep = 2
    room = limit - len(question) - sep
    ctx = context
    if len(ctx) > room:
        ctx = ctx[-room:].lstrip()
    room_for_rules = room - (len(ctx) + sep if ctx else 0)
    rule = rules
    if rule and room_for_rules <= 0:
        rule = ""
    elif rule and len(rule) > room_for_rules:
        note = _CLIP_NOTE
        if room_for_rules > len(note) + 24:
            rule = rule[: room_for_rules - len(note) - 1].rstrip() + "\n" + note
        else:
            rule = rule[:room_for_rules].rstrip()
    out = join(rule, ctx, question)
    if len(out) <= limit and out.endswith(question):
        return out
    overflow = len(out) - limit
    if rule and overflow > 0 and len(rule) > overflow:
        rule = rule[:-overflow].rstrip()
        out = join(rule, ctx, question)
    if len(out) <= limit and question in out:
        return out
    out = join("", ctx, question)
    if len(out) > limit:
        keep_ctx = limit - len(question) - sep
        ctx = ctx[-keep_ctx:].lstrip() if keep_ctx > 0 else ""
        out = join("", ctx, question)
    if len(out) > limit or question not in out:
        return question[-limit:]
    return out


def is_standalone_rule_sync(user_text: str) -> bool:
    """True when this Slack turn has no human ask (empty or only a mention).

    A rules-sync receipt is a valid reply only for that turn. Any other text
    is a user request, even if it quotes the training memory.
    """
    t = re.sub(r"<@[A-Z0-9]+>", " ", user_text or "")
    return re.sub(r"\s+", "", t) == ""


_RULE_REQUEST = ("ONBOARDING", "培训记忆", "全量规则", "规则同步", "系统同步", "员工培训记忆")


def is_rule_sync_ack(text: str) -> bool:
    """Receipt that says this input contained only system rules and no task.

    Mentioning ONBOARDING, INFO, or 「全量规则已同步」 is not itself this receipt.
    The signal is the claim that no business request was present.
    """
    t = text or ""
    no_task = ("未检测到具体业务任务" in t or "仅包含系统同步规则" in t or "当前输入仅包含" in t)
    return bool(no_task and ("规则" in t or "同步" in t or "ONBOARDING" in t))


def user_asked_for_rules(user_text: str) -> bool:
    """Standalone sync, or the human asked for the training memory / a rules sync."""
    if is_standalone_rule_sync(user_text):
        return True
    return any(k in (user_text or "") for k in _RULE_REQUEST)


def associate_answer(user_text: str, reply: str, prior_reply: str | None = None, same_node: bool = False) -> str | None:
    """Text to publish for this user turn, or None if it must not be posted.

    same_node means the assistant DOM node is still the pre-send node. A new
    node whose text matches the previous answer (5+7 asked twice, both say 12)
    is a real turn and is kept. prior_reply is not turn identity and is not compared.
    A no-task rules receipt is dropped only when this turn asked for something else.
    """
    del prior_reply  # kept so older callers do not break; equality is not identity
    reply_s = (reply or "").strip()
    if not reply_s:
        return None
    if same_node:
        return None
    if is_rule_sync_ack(reply_s) and not user_asked_for_rules(user_text):
        return None
    return reply_s


def previous_reply(records) -> str:
    """Last stored Gemini reply in this Slack thread, if any."""
    for rec in reversed(list(records or [])):
        if isinstance(rec, dict) and rec.get("role") == "gemini" and (rec.get("text") or "").strip():
            return rec["text"]
    return ""


def generation_baseline(early: int, pre_send: int) -> int:
    """Count already on the page before this send.

    The first snapshot often runs while older turns are still painting. Using
    that lower count makes wait_done treat the already-visible reply as new.
    """
    return max(int(early or 0), int(pre_send or 0))


def _same_reply_md(a_html: str, b_html: str) -> bool:
    """Return True when two reply HTML snapshots render to the same normalized text."""
    a_html = a_html or ""
    b_html = b_html or ""
    if a_html == b_html:
        return True
    ma = " ".join((html_to_md(a_html) or "").split())
    mb = " ".join((html_to_md(b_html) or "").split())
    if ma or mb:
        return bool(ma and mb and ma == mb)
    return False


def current_reply(pre_html: str, state: str, html: str, pre_count: int | None = None,
                  count: int | None = None) -> tuple[str, str]:
    """Drop a completion that is still the same assistant node as before send.

    Markup equality is not identity. A new node (count increased) may repeat the
    same text, and that turn is kept. Without a count, identical markup or
    identical normalized reply text stays treated as the pre-send node.
    """
    if state != "ok":
        return state, html or ""
    if pre_count is not None and count is not None and int(count) > int(pre_count):
        return state, html or ""
    if not pre_html:
        return state, html or ""
    if html == pre_html or _same_reply_md(pre_html, html or ""):
        return "timeout", ""
    return state, html or ""


def build_prompt(thread: list[dict], names: dict, my_uid: str, since: str | None = None, rules: str | None = None) -> str:
    """thread: Slack messages oldest first ({user,ts,text}). since: last ts already sent to this
    Gemini conversation (only newer messages are included then)."""
    if rules is None:
        rules = get_rules()
    def clean(t):
        t = re.sub(r"<@([A-Z0-9]+)>", lambda m: "@" + names.get(m.group(1), m.group(1)), t or "")
        t = re.sub(r"<(https?://[^|>]+)\|([^>]+)>", r"\2 (\1)", t)
        return re.sub(r"<(https?://[^>]+)>", r"\1", t).replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")
    msgs = [m for m in thread if not since or float(m.get("ts", 0)) > float(since)]
    if not msgs:
        return ""
    *ctx, cur = msgs
    who = lambda m: "你(Gemini)" if m.get("user") == my_uid else names.get(m.get("user"), m.get("user") or "?")
    # 管理员 2026-11-03: 续聊模式下依然强制保留核心规则与在编成员 Slack 原生 ID 映射表，杜绝规则与队长权限失忆
    ctx = [m for m in ctx if m.get("user") != my_uid][-15:]
    context = ""
    if ctx:
        context = (("Slack 线程新消息：" if since else "Slack 线程上下文：") + "\n" +
                   "\n".join(f"{who(m)}: {clean(m.get('text'))[:1500]}" for m in ctx))
    question = f"{who(cur)} 问你：{clean(cur.get('text'))}"
    return _fit_prompt(rules or "", context, question)


# ---------------- browser ----------------
def chrome_path() -> str | None:
    for c in ("/opt/google/chrome/chrome", "/usr/bin/google-chrome", "/usr/bin/chromium-browser", "/usr/bin/chromium"):
        if os.path.exists(c):
            return c
    return shutil.which("google-chrome") or None


def profile_dir(acct):
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,30}", acct or ""):
        raise ValueError("bad account name")
    base = os.environ.get("GEMINIWEB_PROFILES_DIR") or os.path.join(DIR, "profiles")
    return os.path.join(base, acct)


def mode_file(acct):
    return os.path.join(profile_dir(acct), "..", acct + ".mode")


def home_url(acct) -> str:
    """Gemini start page for this account: /u/N/app when the session holds several Google accounts."""
    try:
        n = int(open(os.path.join(DIR, "profiles", acct + ".authuser")).read().strip())
    except (OSError, ValueError):
        n = 0
    return HOME_URL if n <= 0 else f"https://gemini.google.com/u/{n}/app"


def get_mode(acct):
    forced = os.environ.get("GEMINIWEB_MODE")
    if forced:
        return forced.strip().lower()
    try:
        saved = open(mode_file(acct)).read().strip()
        if saved:
            return saved
    except FileNotFoundError:
        pass
    return "xvfb" if (os.environ.get("DISPLAY") or shutil.which("Xvfb")) else "headless"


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


def launch_xvfb(start_num: int, max_tries: int = 30):
    """Launch Xvfb with stale lock/temp-lock/socket cleanup and active-server skip."""
    for i in range(max_tries):
        num = start_num + i
        disp = f":{num}"
        sock_path = f"/tmp/.X11-unix/X{num}"
        lock_path = f"/tmp/.X{num}-lock"
        tx_path = f"/tmp/.tX{num}-lock"
        if os.path.exists(lock_path):
            try:
                with open(lock_path, "r") as f:
                    pid_str = f.read().strip()
                if pid_str.isdigit() and os.path.exists(f"/proc/{pid_str}"):
                    continue
                if pid_str.isdigit():
                    os.unlink(lock_path)
                    if os.path.exists(sock_path):
                        os.unlink(sock_path)
                    if os.path.exists(tx_path):
                        os.unlink(tx_path)
            except Exception:
                continue
        if os.path.exists(tx_path) and not os.path.exists(lock_path):
            try:
                if time.time() - os.path.getmtime(tx_path) > 5.0:
                    os.unlink(tx_path)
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
                stderr=subprocess.DEVNULL,
            )
            t0 = time.monotonic()
            while time.monotonic() - t0 < 4.0:
                if proc.poll() is not None:
                    break
                if os.path.exists(sock_path) and os.path.exists(lock_path):
                    return proc, disp, num
                time.sleep(0.15)
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=1)
                except Exception:
                    proc.kill()
            if os.path.exists(tx_path) and not os.path.exists(lock_path):
                try:
                    os.unlink(tx_path)
                except Exception:
                    pass
        except Exception:
            pass
    return None, os.environ.get("DISPLAY", ":0"), None


class Gemini:
    def __init__(self, acct, mode=None, log=None):
        self.acct, self.mode, self.log = acct, mode or get_mode(acct), log
        self.pw = self.ctx = self.page = self.xvfb = None
        self.lockf = None
        self.applied, self.last = {}, {}
        self._tabs = {}
        self._tab_order = []
        self._busy_tabs = set()
        self.donut = None
        self.donut_port = None
        self._donut_lease = None
        self._donut_active = False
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
        fcntl.flock(self.lockf, fcntl.LOCK_EX)  # one browser per account (serialize across processes)
        try:
            env = dict(os.environ)
            if headful:
                env.setdefault("DISPLAY", ":0")
                env.setdefault("XAUTHORITY", "/run/user/1000/gdm/Xauthority")
            headless = not headful and self.mode == "headless"
            if not headful and self.mode == "xvfb":
                base_disp = 160 + (sum(map(ord, self.acct)) % 40)
                self.xvfb, disp, _ = launch_xvfb(base_disp)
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
                locale="zh-CN",
                viewport=_acct_viewport(self.acct),
                args=chrome_args,
                ignore_default_args=["--enable-automation"],
            )
            # Unified v10 profile preparation + Master Vault seed lookup + pinned Clash proxy
            explicit_env_proxy = (os.environ.get("GEMINIWEB_PROXY") or "").strip()
            active_proxy = (explicit_env_proxy or os.environ.get("GEMINIWEB_BACKUP_PROXY") or PROXY or "").strip()
            if _gws is not None and (not explicit_env_proxy or explicit_env_proxy.rstrip("/") == "http://127.0.0.1:7890"):
                active_proxy = _gws.resolve_proxy_for_pool_account(
                    Path(_ROOT_DIR), "gemini-web", self.acct, fallback_proxy=active_proxy
                )
            _vault_seed_cookies = []
            if _gws is not None:
                _vault_seed_cookies = _gws.prepare_v10_profile_cookies(
                    Path(_ROOT_DIR), "gemini-web", self.acct, Path(pdir), proxy_url=active_proxy
                )
            if active_proxy and active_proxy.lower() not in ("none", "direct", "off"):
                kw["proxy"] = {"server": active_proxy, "bypass": "127.0.0.1,localhost"}
            cbin = chrome_path()
            if cbin:
                kw["executable_path"] = cbin
            _safe_clean_singleton(pdir, log=self.log)
            kw.setdefault("timeout", 45000)
            try:
                self.ctx = self.pw.chromium.launch_persistent_context(**kw)
            except Exception:
                if _quarantine_sync_data(pdir, log=self.log):
                    _safe_clean_singleton(pdir, log=self.log)
                    self.ctx = self.pw.chromium.launch_persistent_context(**kw)
                else:
                    raise
            if self.log:
                self.log.info("browser engine=%s chrome=%s acct=%s ud=%s mode=%s",
                              "patchright" if using_patchright else "playwright",
                              kw.get("executable_path", "bundled"), self.acct, pdir, self.mode)
            if _vault_seed_cookies:
                try:
                    self.ctx.add_cookies(_vault_seed_cookies)
                except Exception:
                    pass
            if _gws is not None and hasattr(_gws, "trim_startup_extra_pages"):
                _gws.trim_startup_extra_pages(self.ctx, max_keep=1)
            self.page = self.ctx.pages[0] if self.ctx.pages else self.ctx.new_page()
            self._seed()
            return self
        except Exception:
            self.close()
            raise

    def _seed(self):
        """Fresh machine: no cookies in this profile yet but a portable export sessions/<acct>.json exists
        (synced from the skill repo) -> inject it once. Marker profiles/<acct>.seeded prevents re-seeding."""
        sess = os.path.join(DIR, "sessions", self.acct + ".json")
        mark = os.path.join(DIR, "profiles", self.acct + ".seeded")
        if not os.path.exists(sess) or os.path.exists(mark):
            return
        try:
            if any(c.get("name") == "__Secure-1PSID" for c in self.ctx.cookies("https://gemini.google.com")):
                open(mark, "w").write("had-session\n"); return
            d = json.load(open(sess))
            self.ctx.add_cookies(d["cookies"])
            au = os.path.join(DIR, "profiles", self.acct + ".authuser")
            if d.get("authuser") and not os.path.exists(au):
                open(au, "w").write(f"{d['authuser']}\n")
            open(mark, "w").write(f"seeded {time.time():.0f}\n")
            if self.log: self.log.info("seeded %s from sessions/%s.json (%d cookies)", self.acct, self.acct, len(d["cookies"]))
        except Exception as e:  # noqa: BLE001
            if self.log: self.log.warning("seed %s failed: %s", self.acct, e)

    def _sync_rotated_google_to_vault(self, reason: str = "gemini_web") -> None:
        if self.ctx is None or _gws is None or getattr(_gws, "gsv", None) is None:
            return
        now = time.monotonic()
        last_sync = float(getattr(self, "_last_vault_checkin_ts", 0.0) or 0.0)
        if reason != "close" and (now - last_sync) < 15.0:
            return
        try:
            em = _gws.resolve_account_email_hint(Path(_ROOT_DIR), "gemini-web", self.acct)
            if not em or "@" not in em:
                return
            cks = self.ctx.cookies() or []
            psidts_fp = "|".join(
                sorted(f"{c.get('domain')}:{c.get('name')}={c.get('value')}" for c in cks if c.get("name") in ("SID", "__Secure-1PSIDTS", "__Secure-3PSIDTS"))
            )
            if reason != "close" and psidts_fp and psidts_fp == getattr(self, "_last_psidts_fp", ""):
                self._last_vault_checkin_ts = now
                return
            _gws.gsv.checkin_rotated_google_cookies(
                Path(_ROOT_DIR),
                em,
                cks,
                source=f"pool:gemini-web:{reason}",
                verified_inbox=False,
            )
            self._last_psidts_fp = psidts_fp
            self._last_vault_checkin_ts = now
        except Exception:
            pass

    def close(self):
        try:
            self._sync_rotated_google_to_vault("close")
        except Exception:
            pass
        if self._donut_active:
            try:
                if self.donut is not None:
                    self.donut.close()
            finally:
                self.donut = None
                self.page = self.ctx = self.pw = None
                if self._donut_lease is not None:
                    self._donut_lease.close()
                    self._donut_lease = None
                self._donut_active = False
            return
        import signal, threading
        from pathlib import Path as _Path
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
                        _cmd = _Path(_ent.path, "cmdline").read_bytes().replace(b"\x00", b" ").decode("utf-8", "ignore")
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
        _watchdog = threading.Timer(float(os.environ.get("GEMINIWEB_CLOSE_TIMEOUT_SEC", "4.0")), _force_kill_hung)
        _watchdog.daemon = True
        _watchdog.start()
        try:
            for f in (lambda: self.ctx and self.ctx.close(),
                      lambda: self.pw and self.pw.stop(),
                      lambda: self.xvfb and self.xvfb.terminate()):
                try: f()
                except Exception: pass
        finally:
            _watchdog.cancel()
        self.pw = self.ctx = self.page = self.xvfb = None
        self._tabs.clear()
        self._tab_order.clear()
        self._busy_tabs.clear()
        _sl = os.path.join(_pdir_kill, "SingletonLock")
        if os.path.islink(_sl) or os.path.exists(_sl):
            try: os.unlink(_sl)
            except Exception: pass
        if self.lockf:
            try:
                fcntl.flock(self.lockf, fcntl.LOCK_UN)
                self.lockf.close()
            except Exception: pass
            self.lockf = None

    def dump(self, tag, snap):
        """Keep the page text + screenshot of a limit detection for later diagnosis."""
        try:
            d = os.path.join(DIR, "state", "limits"); os.makedirs(d, exist_ok=True)
            base = os.path.join(d, time.strftime("%Y%m%d-%H%M%S") + f"-{self.acct}-{tag}")
            with open(base + ".txt", "w") as f:
                f.write(json.dumps({k: snap.get(k) for k in ("url", "count", "stop", "body")}, ensure_ascii=False, indent=1))
            if self.donut is None:
                self.page.screenshot(path=base + ".png")
        except Exception:
            pass

    def snapshot(self):
        if getattr(self, "donut", None) is not None:
            return self.donut.snapshot()
        return self.page.evaluate(SNAP_JS, [RESP, STOP])

    def _first(self, sels, timeout=15000, bail_auth=False):
        from models import loc_visible
        t0 = time.monotonic()
        expanded = []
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
            if bail_auth:
                cur_u = getattr(self.page, "url", "") or ""
                if LOGGED_OUT.search(cur_u) or CAPTCHA.search(cur_u):
                    return None
            for s in expanded:
                try:
                    loc = self.page.locator(s)
                    cnt = loc.count()
                    if cnt and hasattr(loc, "nth"):
                        for i in range(cnt - 1, -1, -1):
                            cand = loc.nth(i)
                            if loc_visible(cand):
                                return cand
                except Exception as exc:
                    if "has been closed" in str(exc).lower() or "targetclosed" in type(exc).__name__.lower():
                        raise
            time.sleep(0.4)
        return None

    def email(self) -> str:
        """Signed-in Google address from the account button (aria-label "Google 账号：Name (x@y)")."""
        try:
            txt = self.page.evaluate("""() => [...document.querySelectorAll('[aria-label*="@"], img[alt*="@"]')]
                .map(e => (e.getAttribute('aria-label') || '') + ' ' + (e.getAttribute('alt') || '')).join(' ')""")
        except Exception:
            return ""
        m = EMAIL.search(txt or "")
        return m.group(0).lower() if m else ""

    def open(self, url=None):
        if self.donut is not None:
            return self._open_donut(url)
        target = url or home_url(self.acct)
        # Compare page URL to target even when url is None (new chat -> home).
        # Old `url and` forced a second Page.goto after every tier probe (~30-60s).
        cur = (getattr(self.page, "url", "") or "").rstrip("/")
        already_there = bool(self.page and cur and cur == target.rstrip("/"))
        # Fast SPA New Chat when warm browser is on an existing /app/<id> conversation and url is None.
        if (
            not already_there
            and url is None
            and self.page is not None
            and cur.startswith("https://gemini.google.com/app/")
        ):
            try:
                clicked_spa = bool(self.page.evaluate("""() => {
                    const cands = [
                      'button[data-test-id="new-chat-button"]',
                      'a[data-test-id="new-chat-button"]',
                      'a[href="/app"]',
                      'a[aria-label*="发起新对话"]',
                      'button[aria-label*="发起新对话"]',
                      'a[aria-label*="New chat"]',
                      'button[aria-label*="New chat"]',
                      'button[aria-label*="新对话"]',
                    ];
                    for (const sel of cands) {
                      for (const el of document.querySelectorAll(sel)) {
                        if (el && (el.offsetWidth || el.offsetHeight)) {
                          el.click();
                          return true;
                        }
                      }
                    }
                    return false;
                }"""))
                if clicked_spa:
                    t_spa = time.monotonic()
                    while time.monotonic() - t_spa < 1.6:
                        cur_spa = (getattr(self.page, "url", "") or "").rstrip("/")
                        resp_cnt = int(self.page.evaluate(
                            "() => document.querySelectorAll('model-response, message-content .markdown, [data-model-response-turn-id]').length"
                        ) or 0)
                        if cur_spa == target.rstrip("/") and resp_cnt == 0:
                            already_there = True
                            break
                        time.sleep(0.15)
            except Exception:
                pass
        if not already_there:
            goto_ms = int(os.environ.get("GEMINIWEB_GOTO_TIMEOUT_MS", "35000"))
            try:
                self.page.goto(target, wait_until="domcontentloaded", timeout=goto_ms)
            except Exception as exc:
                if "Timeout" not in type(exc).__name__ and "timeout" not in str(exc).lower():
                    raise
                if self.log:
                    self.log.warning("open goto timed out once (%s); retrying/checking hydration", str(exc)[:120])
                try:
                    self.page.goto(target, wait_until="domcontentloaded", timeout=goto_ms)
                except Exception:
                    pass
        hyd_ms = int(os.environ.get("GEMINIWEB_HYDRATION_TIMEOUT", "25")) * 1000
        box = self._first(INPUT, hyd_ms, bail_auth=True)
        snap = self.snapshot()
        st = classify(snap, has_input=box is not None)
        if st == "logged_out" and "/app" in (snap.get("url") or "") and not LOGGED_OUT.search(snap.get("url") or ""):
            time.sleep(2.0)
            snap = self.snapshot()
            st = classify(snap, has_input=box is not None)
        if st == "ok":
            self._sync_rotated_google_to_vault("open")
        return st, box, snap

    def inject(self, prompt: str) -> bool:
        """Inject prompt into input box and press enter/send while generating or idle."""
        try:
            box = self._first(INPUT, 5000)
            if not box:
                return False
            try:
                box.click(timeout=5000, force=True)
            except Exception:
                try:
                    self.page.evaluate("() => { const el = document.querySelector('rich-textarea div.ql-editor, div.ql-editor, [contenteditable=\"true\"]'); if (el) el.focus(); }")
                except Exception:
                    pass
            # Quill/Angular only accepts Playwright fill() as a real value change;
            # keyboard.insert_text paints text but Send stays a no-op (2026-10-27).
            try:
                box.fill(prompt, force=True)
            except Exception:
                self.page.keyboard.insert_text(prompt)
            btn = self._first(SEND, 3000)
            if btn and btn.is_enabled():
                btn.click(timeout=3000, force=True)
            else:
                self.page.keyboard.press("Enter")
            return True
        except Exception as e:
            if self.log: self.log.warning("inject prompt failed: %s", e)
            return False



    def ensure_bundle(self, title: str) -> str:
        """Open or create a Gemini notebook. Empty string if the controls are not on the page."""
        title = (title or "slack-thread")[:80]
        try:
            if self.donut is None:
                if self.log:
                    self.log.warning("notebook create needs the donut browser")
                return ""
            d = self.donut
            if not d.click_ax("新建笔记本", ("link", "button", "menuitem")):
                if self.log:
                    self.log.warning("notebook button missing url=%s", d.url)
                return ""
            if "splash" in (d.url or ""):
                d.click_ax("开始使用", ("button", "link"))
            if not d.click_ax("笔记本名称", ("textbox", "text field")):
                if self.log:
                    self.log.warning("notebook name field missing url=%s", d.url)
                return ""
            d.clear_and_type(title)
            if not d.click_ax("创建笔记本", ("button",)):
                if self.log:
                    self.log.warning("notebook confirm missing url=%s", d.url)
                return ""
            return d.url or ""
        except Exception as e:
            if self.log:
                self.log.warning("ensure_bundle failed: %s", type(e).__name__)
            return ""


    def import_memory(self, text: str) -> str:
        """Gemini has no native /import page; return empty immediately."""
        return ""

    def ensure_dsh_instructions(self, force: bool = False) -> dict:
        """Ensure account-level Gemini Saved Info contains the calm DSH ```tool rule once per profile."""
        import dsh_account_instructions as _dai

        pdir = profile_dir(self.acct)
        skip, skip_reason = _dai.should_skip_sync(pdir, force=force)
        if skip:
            return {"ok": skip_reason == "cached_ok", "status": skip_reason}
        if self.donut is not None or self.page is None:
            return {"ok": False, "status": "playwright_required"}

        p = self.page
        prev_url = ""
        try:
            prev_url = str(p.url or "")
        except Exception:
            prev_url = ""

        rule_text = _dai.DSH_ACCOUNT_INSTRUCTION_TEXT
        ver_tag = _dai.DSH_INSTRUCTION_VERSION
        try:
            p.goto("https://gemini.google.com/saved-info", wait_until="domcontentloaded", timeout=45000)
            ready = False
            for _ in range(30):
                cur_u = str(p.url or "")
                if LOGGED_OUT.search(cur_u):
                    _dai.record_sync(
                        pdir,
                        provider="gemini",
                        account=self.acct,
                        ok=False,
                        status="restricted_or_logged_out",
                        detail=cur_u,
                        cooldown_sec=3600,
                    )
                    return {"ok": False, "status": "restricted_or_logged_out", "url": cur_u}
                try:
                    txt = p.evaluate("() => document.body ? document.body.innerText : ''") or ""
                except Exception:
                    txt = ""
                try:
                    has_dom_ready = p.locator("button.create-memory-button, .memory-text, [role=switch]").count() > 0
                except Exception:
                    has_dom_ready = False
                if (
                    has_dom_ready
                    or ver_tag in txt
                    or "Your instructions for Gemini" in txt
                    or "你向 Gemini 提供的指令" in txt
                    or "haven't asked Gemini" in txt
                    or "还没有要求 Gemini" in txt
                ):
                    ready = True
                    break
                time.sleep(0.5)

            if not ready:
                _dai.record_sync(
                    pdir,
                    provider="gemini",
                    account=self.acct,
                    ok=False,
                    status="page_not_ready",
                    detail=str(p.url or ""),
                    cooldown_sec=1800,
                )
                return {"ok": False, "status": "page_not_ready", "url": str(p.url or "")}

            # Allow existing .memory-text entries to populate after page header renders.
            for _ in range(6):
                try:
                    txt = p.evaluate("() => document.body ? document.body.innerText : ''") or ""
                    if ver_tag in txt:
                        break
                    if p.locator(".memory-text").count() > 0 or "haven't asked Gemini" in txt or "还没有要求 Gemini" in txt:
                        time.sleep(0.6)
                        break
                except Exception:
                    pass
                time.sleep(0.5)

            # Ensure Saved Info toggle switch is ON if visible.
            try:
                sw = p.locator("[role=switch]").first
                if sw.count() and sw.get_attribute("aria-checked") == "false":
                    sw.click(timeout=3000)
                    time.sleep(0.8)
            except Exception:
                pass

            body_now = p.evaluate("() => document.body ? document.body.innerText : ''") or ""
            if _dai.has_dsh_instruction(body_now, ver_tag):
                _dai.record_sync(pdir, provider="gemini", account=self.acct, ok=True, status="already_present")
                return {"ok": True, "status": "already_present"}

            if "登录即可保存活动记录" in body_now or "Sign in to save" in body_now:
                _dai.record_sync(
                    pdir,
                    provider="gemini",
                    account=self.acct,
                    ok=False,
                    status="restricted_or_logged_out",
                    detail="saved_info_login_required",
                    cooldown_sec=3600,
                )
                return {"ok": False, "status": "restricted_or_logged_out", "url": str(p.url or "")}

            add_btn = p.locator("button.create-memory-button, button:has-text('Add'), button:has-text('添加')").first
            if add_btn.count() == 0:
                _dai.record_sync(
                    pdir,
                    provider="gemini",
                    account=self.acct,
                    ok=False,
                    status="unsupported_no_add_button",
                    detail=str(p.url or ""),
                    cooldown_sec=86400,
                )
                return {"ok": False, "status": "unsupported_no_add_button"}
            if add_btn.is_disabled():
                _dai.record_sync(
                    pdir,
                    provider="gemini",
                    account=self.acct,
                    ok=False,
                    status="add_button_disabled",
                    detail=body_now[-240:],
                    cooldown_sec=3600,
                )
                return {"ok": False, "status": "add_button_disabled"}

            add_btn.click(timeout=5000)
            time.sleep(0.6)
            ta = p.locator("textarea.edit-memory-input, [role=dialog] textarea, mat-dialog-container textarea").first
            ta.wait_for(state="visible", timeout=5000)
            ta.click(timeout=3000)
            ta.fill(rule_text)
            ta.press("End")
            p.keyboard.type(" ")
            p.keyboard.press("Backspace")
            time.sleep(0.3)

            sub = p.locator(
                "[role=dialog] button:has-text('Submit'), [role=dialog] button:has-text('提交'), "
                "mat-dialog-container button:has-text('Submit'), mat-dialog-container button:has-text('提交')"
            ).first
            for _ in range(12):
                if sub.count() and not sub.is_disabled():
                    break
                time.sleep(0.25)
            if not sub.count() or sub.is_disabled():
                _dai.record_sync(
                    pdir,
                    provider="gemini",
                    account=self.acct,
                    ok=False,
                    status="submit_disabled",
                    cooldown_sec=3600,
                )
                return {"ok": False, "status": "submit_disabled"}

            sub.click(timeout=5000)
            saved_ui = False
            for _ in range(24):
                time.sleep(0.5)
                dlg_cnt = p.locator("[role=dialog], mat-dialog-container").count()
                body_chk = p.evaluate("() => document.body ? document.body.innerText : ''") or ""
                if dlg_cnt == 0 and (_dai.has_dsh_instruction(body_chk, ver_tag) or "Info saved" in body_chk or "已保存信息" in body_chk):
                    saved_ui = True
                    break

            if not saved_ui:
                _dai.record_sync(
                    pdir,
                    provider="gemini",
                    account=self.acct,
                    ok=False,
                    status="save_not_confirmed",
                    cooldown_sec=1800,
                )
                return {"ok": False, "status": "save_not_confirmed"}

            # Confirm persistence on fresh reload of /saved-info.
            p.goto("https://gemini.google.com/saved-info", wait_until="domcontentloaded", timeout=45000)
            persisted = False
            for _ in range(24):
                body_rel = p.evaluate("() => document.body ? document.body.innerText : ''") or ""
                if _dai.has_dsh_instruction(body_rel, ver_tag):
                    persisted = True
                    break
                time.sleep(0.5)

            _dai.record_sync(
                pdir,
                provider="gemini",
                account=self.acct,
                ok=persisted,
                status="synced" if persisted else "reload_not_persisted",
                cooldown_sec=0.0 if persisted else 1800.0,
            )
            return {"ok": persisted, "status": "synced" if persisted else "reload_not_persisted"}
        except Exception as e:
            _dai.record_sync(
                pdir,
                provider="gemini",
                account=self.acct,
                ok=False,
                status="error",
                detail=f"{type(e).__name__}: {e}",
                cooldown_sec=1800.0,
            )
            if self.log:
                self.log.warning("ensure_dsh_instructions failed acct=%s: %s", self.acct, e)
            return {"ok": False, "status": "error", "error": str(e)}
        finally:
            try:
                back = prev_url if ("gemini.google.com" in prev_url and "/saved-info" not in prev_url) else HOME_URL
                p.goto(back, wait_until="domcontentloaded", timeout=25000)
            except Exception:
                pass

    @staticmethod
    def _is_weak_tier(label: str | None) -> bool:
        s = (label or "").strip().lower()
        if not s:
            return True
        if any(k in s for k in ("carbon", "argon", "ultra", "neon", "hydrogen", "helium", "pro", "thinking", "深度", "推理", "碳", "氖", "氢", "氦", "氩", "专业")):
            return False
        return bool(re.search(r"\b(auto|fast|lite|flash-lite|rapid)\b|自动|快速|快捷|手电筒", s))

    def _prepare_and_send(self, prompt, url=None, timeout=120, fresh_prefix="", model=None, level=None, tab_key=None, allow_weak_fallback=True):
        import models as M
        self._use_tab(tab_key)
        if tab_key and self.page is not None and hasattr(self.page, "bring_to_front"):
            try:
                self.page.bring_to_front()
            except Exception:
                pass
        self.last = {"fresh": False, "select": None}
        raw_prompt = prompt
        st, box, snap = self.open(url)
        fresh = not url
        if st != "ok" and url:  # stale / foreign conversation -> new chat
            st, box, snap = self.open(None); fresh = True
        if st != "ok":
            return (st, "", None), None
        self.last["fresh"] = fresh
        self.last["task"] = getattr(self, "_task", None)
        try:
            import tiers as _T0
            _T0.dismiss_overlays(self.page, log=self.log)
        except Exception:
            pass
        want = (model, level)
        if (model or level) and (fresh or self.applied.get(url) != want):
            sel = M.select(self.page, model, level, log=self.log)
            if not sel.get("ok") and "not offered" not in sel.get("note", "") and sel.get("note") != "no model picker":
                time.sleep(1.0)
                sel = M.select(self.page, model, level, log=self.log)
            self.last["select"] = sel
            if not sel.get("ok"):
                if sel.get("note") == "no model picker":
                    assumed_model = "Auto" if fresh else (model or "Auto")
                    sel = {"ok": True, "model": assumed_model, "level": level, "models": [], "levels": [], "assumed": True, "note": "no-picker-default"}
                    self.last["select"] = sel
                    if self.log:
                        self.log.info("model picker absent in current Gemini UI; proceeding with %s (requested=%s fresh=%s)", assumed_model, model, fresh)
                elif "not offered" in (sel.get("note") or ""):
                    fb = M.top_model(sel.get("models") or [])
                    reject_weak = bool(not allow_weak_fallback and model and not self._is_weak_tier(model) and self._is_weak_tier(fb))
                    if fb and fb != model and not reject_weak:
                        sel_fb = M.select(self.page, fb, level, log=self.log)
                        if sel_fb.get("ok"):
                            sel = sel_fb
                            self.last["select"] = sel
                    elif reject_weak and self.log:
                        self.log.warning("rejecting weak fallback %s when requested=%s (allow_weak_fallback=False); triggering account failover", fb, model)
                if not sel.get("ok"):
                    if self.log: self.log.warning("model select failed for %s (actual %s, note=%s); aborting send",
                                                  model, sel.get("model"), sel.get("note"))
                    return ("model_select_failed", "", None), None
            box = self._first(INPUT, 10000) or box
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
        # Dismiss 任务-consent / tip overlays that swallow clicks (2026-10-26 Gemini UI).
        try:
            import tiers as _T
            _T.dismiss_overlays(self.page, log=self.log)
        except Exception:
            pass
        # Wait for the compose editor only. New Gemini UI hides Send until text is present,
        # so waiting for the send button here burned ~25s and still timed out (2026-10-27).
        t_hyd = time.monotonic()
        while time.monotonic() - t_hyd < 15:
            try:
                hyd = self.page.evaluate("""() => {
                  const ed = document.querySelector('rich-textarea div.ql-editor, div.ql-editor, [contenteditable="true"]');
                  return !!(ed && ed.getBoundingClientRect().width > 0);
                }""")
            except Exception:
                hyd = False
            if hyd:
                break
            time.sleep(0.4)
        box = self._first(INPUT, 10000) or box
        if not box:
            if self.log: self.log.warning("no compose input after hydration wait")
            return ("error", "", None), None
        # Quill/Angular: only Playwright fill() registers as a real value change.
        # keyboard.insert_text paints glyphs but Send/Enter are no-ops (repro 2026-10-27).
        # discovery-card overlays steal pointer events; dismiss again right before typing.
        try:
            import tiers as _T2
            _T2.dismiss_overlays(self.page, log=self.log)
        except Exception:
            pass
        try:
            box.click(timeout=3000, force=True)
        except Exception:
            try:
                self.page.evaluate("() => { const el = document.querySelector('rich-textarea div.ql-editor, div.ql-editor, [contenteditable=\"true\"]'); if (el) el.focus(); }")
            except Exception:
                pass
        filled = False
        try:
            box.fill(prompt, force=True)
            filled = True
        except Exception as e:
            if self.log: self.log.warning("compose fill failed (%s); falling back to insert_text", e)
            try:
                self.page.keyboard.insert_text(prompt)
            except Exception:
                pass
        time.sleep(0.08)
        # After text exists, wait briefly for the Send button to enable.
        t_send = time.monotonic()
        while time.monotonic() - t_send < 8:
            try:
                ready = self.page.evaluate("""() => {
                  const ed = document.querySelector('rich-textarea div.ql-editor, div.ql-editor, [contenteditable="true"]');
                  const txt = (ed && ed.innerText || '').trim();
                  const send = [...document.querySelectorAll('button')].find(b => {
                    const al = b.getAttribute('aria-label') || '';
                    const dt = b.getAttribute('data-test-id') || '';
                    const mi = b.querySelector('mat-icon');
                    const icon = ((mi && mi.getAttribute && mi.getAttribute('fonticon')) || (mi && mi.textContent) || '').trim();
                    return (dt === 'send-button' || b.classList.contains('send-button') || /发送|Send|Enviar|Kirim|Envoyer|Senden/i.test(al) || icon === 'arrow_upward' || icon === 'send')
                      && !b.disabled
                      && b.getAttribute('aria-disabled') !== 'true'
                      && b.getBoundingClientRect().width > 0;
                  });
                  return !!(txt && send);
                }""")
            except Exception:
                ready = False
            if ready:
                break
            time.sleep(0.3)
        if self.log:
            self.log.info("compose filled=%s send_ready=%s", filled, bool(ready) if 'ready' in dir() else None)

        def _click_send():
            btn = None
            t_btn = time.monotonic()
            while time.monotonic() - t_btn < 8:
                b = self._first(SEND, 1500)
                if b is not None and b.is_enabled():
                    btn = b
                    break
                time.sleep(0.3)
            if btn is not None:
                try:
                    btn.click(timeout=3000, force=True)
                    return "pw"
                except Exception:
                    try:
                        self.page.evaluate("b => b.click()", btn)
                        return "js-handle"
                    except Exception:
                        pass
            try:
                clicked = self.page.evaluate("""() => {
                  const all = [...document.querySelectorAll('button')];
                  let b = all.find(x => x.getAttribute('data-test-id') === 'send-button' && !x.disabled
                    && x.getAttribute('aria-disabled') !== 'true' && x.getBoundingClientRect().width > 0);
                  if (!b) b = all.find(x => ((x.getAttribute('aria-label') || '') === '发送' || (x.getAttribute('aria-label') || '') === '发送消息') && !x.disabled
                    && x.getAttribute('aria-disabled') !== 'true' && x.getBoundingClientRect().width > 0);
                  if (!b) b = all.find(x => (x.getAttribute('aria-label') || '').includes('发送') && !x.disabled);
                  if (!b) b = all.find(x => ((x.querySelector('mat-icon')||{}).getAttribute?.('fonticon')==='arrow_upward') && !x.disabled);
                  if (!b) b = all.find(x => /send|arrow_upward/i.test(((x.querySelector('mat-icon')||{}).textContent||'').trim()) && !x.disabled);
                  if (!b) b = all.find(x => /send|enviar|kirim|envoyer|senden/i.test(x.getAttribute('aria-label')||'') && !x.disabled);
                  if (!b) return false;
                  // MouseEvent beats element.click() for Angular Material in 2026-10 UI.
                  b.dispatchEvent(new MouseEvent('click', {bubbles:true, cancelable:true, view:window}));
                  return true;
                }""")
                if clicked:
                    return "js-query"
            except Exception:
                pass
            try:
                self.page.keyboard.press("Enter")
                return "enter"
            except Exception:
                return "fail"

        def _resp_count():
            try:
                return int(self.page.evaluate("""(resp) => {
                  for (const s of resp) {
                    const n = document.querySelectorAll(s); if (n.length) return n.length;
                  }
                  return 0;
                }""", RESP) or 0)
            except Exception:
                return 0

        pre_html = ""
        try:
            pre_html = self.snapshot().get("html") or ""
        except Exception:
            pre_html = ""
        before_count = _resp_count()
        before_url = ''
        try:
            before_url = self.page.url or ''
        except Exception:
            before_url = ''

        def _send_took():
            try:
                return self.page.evaluate(r"""([beforeCount, resp]) => {
                  const ed = document.querySelector('rich-textarea div.ql-editor, div.ql-editor, [contenteditable="true"]');
                  const txt = (ed && ed.innerText || '').trim();
                  const stop = [...document.querySelectorAll('button')].some(b =>
                    b.getAttribute('data-test-id') === 'stop-button' || /停止|Stop|Parar|Arrêter|Hentikan/i.test(b.getAttribute('aria-label')||'')
                  );
                  let count = 0;
                  for (const s of resp) {
                    const n = document.querySelectorAll(s); if (n.length) { count = n.length; break; }
                  }
                  const url = location.href || '';
                  const newConv = /\/app\/[a-f0-9]{8,}/i.test(url);
                  return {empty: !txt || txt === '\n', stop, count, newConv, grew: count > (beforeCount||0)};
                }""", [before_count, RESP])
            except Exception:
                return {"empty": False, "stop": False, "grew": False, "newConv": False}

        sent = False
        how = None
        for attempt in range(4):
            if attempt >= 1:
                try:
                    js_clicked = bool(self.page.evaluate("""() => {
                      const all = [...document.querySelectorAll('button')];
                      const b = all.find(x => x.getAttribute('data-test-id') === 'send-button' && !x.disabled)
                        || all.find(x => ((x.getAttribute('aria-label') || '') === '发送' || (x.getAttribute('aria-label') || '') === '发送消息') && !x.disabled)
                        || all.find(x => ((x.querySelector('mat-icon')||{}).getAttribute?.('fonticon')==='arrow_upward') && !x.disabled)
                        || all.find(x => /send|enviar|kirim|envoyer|senden|发送/i.test(x.getAttribute('aria-label')||'') && !x.disabled);
                      if (!b) return false;
                      b.dispatchEvent(new MouseEvent('click', {bubbles:true, cancelable:true, view:window}));
                      return true;
                    }"""))
                    if js_clicked and attempt == 1:
                        how = "js-event"
                    else:
                        self.page.keyboard.press("Enter")
                        how = "enter-forced"
                except Exception:
                    how = _click_send()
            else:
                how = _click_send()
            t_v = time.monotonic()
            while time.monotonic() - t_v < 1.1:
                stt = _send_took()
                url_now = ''
                try:
                    url_now = self.page.url or ''
                except Exception:
                    pass
                url_changed = bool(before_url) and url_now and url_now != before_url and '/app/' in url_now
                if stt.get("stop") or stt.get("empty") or stt.get("grew") or stt.get("newConv") or url_changed:
                    sent = True
                    break
                time.sleep(0.15)
            if sent:
                break
            if self.log:
                self.log.info("send not confirmed attempt=%s how=%s; retry", attempt + 1, how)
            try:
                import tiers as _T3
                _T3.dismiss_overlays(self.page, log=self.log)
            except Exception:
                pass
            time.sleep(0.2)
        if self.log:
            self.log.info("send confirmed=%s how=%s", sent, how)
        if not sent:
            # Dump for diagnosis when live Slack still fails after this fix.
            try:
                self.dump("send-unconfirmed", self.snapshot())
            except Exception:
                pass
        baseline = generation_baseline(before, before_count)
        return None, {
            "tab_key": tab_key,
            "raw_prompt": raw_prompt,
            "prompt": prompt,
            "timeout": timeout,
            "fresh_prefix": fresh_prefix,
            "model": model,
            "level": level,
            "want": want,
            "last_meta": dict(self.last),
            "pre_html": pre_html,
            "baseline": baseline,
            "fb": getattr(self, "_fb", False),
        }

    def _next_fallback_model(self, state):
        import models as M
        import tiers as T
        last_meta = state["last_meta"]
        cur = (last_meta.get("select") or {}).get("model") or state["model"]
        opts = (last_meta.get("select") or {}).get("models") or []
        # Cursor Issue #2: fallback must never go below 3.8 Flash (strictly 4 Argon -> 3.8 Flash, never Pro or Lite)
        allowed = [o for o in T.ordered(opts) if T.ver(o) >= 3.8]
        canon_cur = M.match_model(cur or "", allowed)
        nxt = None
        if canon_cur in allowed:
            idx = allowed.index(canon_cur)
            if idx + 1 < len(allowed):
                nxt = allowed[idx + 1]
        if nxt and (state.get("_limit_st") == "model_limit" or M.match_model(state["model"] or "", opts) == M.top_model(opts)):
            return cur, nxt
        return cur, None

    def _finalize_reply(self, state, st, h, snap):
        post_count = (snap or {}).get("count")
        new_node = post_count is not None and state.get("baseline") is not None and int(post_count) > int(state["baseline"])
        if st == "partial" and h and (new_node or h != state["pre_html"]):
            st = "ok"
        st, h = current_reply(state["pre_html"], st, h, pre_count=state["baseline"], count=post_count)
        if st in ("quota", "model_limit"):
            self.dump(st, snap)
        state["_limit_st"] = st
        if st in ("quota", "model_limit") and not state["fb"]:
            cur, nxt = self._next_fallback_model(state)
            if nxt:
                return ("__fallback__", cur, nxt), h, snap
        if st != "ok":
            conv_err = snap.get("url") if "/app/" in (snap.get("url") or "") else None
            return (st, "", conv_err), h, snap
        md = html_to_md(h)
        conv = snap.get("url") if "/app/" in (snap.get("url") or "") else None
        sel_meta = (state.get("last_meta") or {}).get("select") or {}
        actual_sel_model = sel_meta.get("model") or state["model"]
        actual_sel_level = sel_meta.get("level") if sel_meta.get("level") is not None else state["level"]
        if conv and (actual_sel_model or actual_sel_level):
            self.applied[conv] = (actual_sel_model, actual_sel_level)
        return (st, md, conv), h, snap

    def start_turn(self, prompt, url=None, timeout=120, fresh_prefix="", model=None, level=None, tab_key=None, allow_weak_fallback=True):
        """Start a non-blocking Gemini turn on `tab_key` and return (early_4tuple_or_None, turn_state)."""
        if getattr(self, "donut", None) is not None:
            st, md, conv = self._ask_donut(prompt, url=url, timeout=timeout, fresh_prefix=fresh_prefix, model=model, level=level)
            return (st, md, conv, dict(self.last)), None
        if tab_key:
            self._busy_tabs.add(tab_key)
        try:
            early, state = self._prepare_and_send(
                prompt, url=url, timeout=timeout, fresh_prefix=fresh_prefix, model=model, level=level,
                tab_key=tab_key, allow_weak_fallback=allow_weak_fallback,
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
            timeout=timeout, before=state["baseline"], prompt=state["prompt"], pre_html=state["pre_html"]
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
        out, h, snap = self._finalize_reply(state, st, h, snap)
        if out[0] == "__fallback__":
            _, cur, nxt = out
            if self.log:
                self.log.warning("model %s hit its limit (%s); retrying with %s", cur, state.get("_limit_st"), nxt)
            self._fb = True
            try:
                early, new_state = self._prepare_and_send(
                    state["raw_prompt"], None, state["timeout"], state["fresh_prefix"], nxt, state["level"], tab_key=tab_key
                )
            finally:
                self._fb = False
            if early is not None:
                if tab_key:
                    self._busy_tabs.discard(tab_key)
                return early[0], early[1], early[2], dict(self.last)
            new_state["fb"] = True
            new_state["fb_from"] = cur
            new_state["fb_to"] = nxt
            new_state["wd"] = _wait_done_init(
                timeout=new_state["timeout"], before=new_state["baseline"],
                prompt=new_state["prompt"], pre_html=new_state["pre_html"],
            )
            new_state["poll_interval"] = state.get("poll_interval", 0.35)
            state.clear()
            state.update(new_state)
            return None
        if out[0] == "ok":
            self._sync_rotated_google_to_vault("poll_turn")
        if out[0] == "ok" and state.get("fb_to"):
            state["last_meta"]["fallback"] = {"from": state.get("fb_from"), "to": state.get("fb_to")}
        self.last = state["last_meta"]
        if tab_key:
            self._busy_tabs.discard(tab_key)
        return out[0], out[1], out[2], dict(state["last_meta"])

    def finish_turn(self, state):
        if isinstance(state, dict) and state.get("tab_key"):
            self._busy_tabs.discard(state["tab_key"])

    def ask(self, prompt, url=None, timeout=120, fresh_prefix="", model=None, level=None, tab_key=None, allow_weak_fallback=True):
        """Returns (state, markdown, conversation_url). self.last = {"fresh": bool, "select": dict|None}.
        fresh_prefix is prepended only when this turn starts a NEW Gemini conversation (no url, or the
        url no longer opens). model/level are selected in the picker (verified) for new conversations and
        whenever they differ from what was last applied to this conversation."""
        if getattr(self, "donut", None) is not None:
            return self._ask_donut(prompt, url=url, timeout=timeout, fresh_prefix=fresh_prefix, model=model, level=level)
        early, state = self._prepare_and_send(
            prompt, url=url, timeout=timeout, fresh_prefix=fresh_prefix, model=model, level=level,
            tab_key=tab_key, allow_weak_fallback=allow_weak_fallback,
        )
        if early is not None:
            return early
        st, h, snap = wait_done(self, timeout=timeout, before=state["baseline"], prompt=state["prompt"], pre_html=state["pre_html"])
        out, _, _ = self._finalize_reply(state, st, h, snap)
        if out[0] == "__fallback__":
            _, cur, nxt = out
            if self.log:
                self.log.warning("model %s hit its limit (%s); retrying with %s", cur, state.get("_limit_st"), nxt)
            self._fb = True
            try:
                r = self.ask(state["raw_prompt"], None, timeout, fresh_prefix, nxt, level, tab_key=tab_key)
            finally:
                self._fb = False
            if r[0] == "ok":
                self.last["fallback"] = {"from": cur, "to": nxt}
            return r
        if out[0] == "ok":
            self._sync_rotated_google_to_vault("ask")
        return out

    def wait_hydration(self, timeout=25):
        if getattr(self, "donut", None) is not None:
            from donut_runtime import DonutBox
            t0 = time.monotonic()
            last_redir = 0.0
            redirs = 0
            while time.monotonic() - t0 < timeout:
                try:
                    if self.donut.has_composer():
                        return DonutBox()
                    cur_u = self.donut.url or ""
                    if redirs < 2 and "/app" not in cur_u and "gemini.google.com" in cur_u and (time.monotonic() - last_redir) >= 6.0:
                        redirs += 1
                        last_redir = time.monotonic()
                        target_app = home_url(getattr(self, "acct", None) or "")
                        if self.log:
                            self.log.info("landing page detected (%s); navigating to %s", cur_u, target_app)
                        self.donut.goto(target_app)
                except Exception:
                    try:
                        self.donut.reattach()
                    except Exception:
                        pass
                time.sleep(0.4)
            if self.log:
                self.log.warning("wait_hydration(donut) timed out after %ds", timeout)
            return None
        return None

    def _start_donut(self):
        from donut_runtime import DonutSession, DonutLease, ensure_donut
        self._donut_active = True
        self._donut_lease = DonutLease(self.acct, log=self.log)
        try:
            port = ensure_donut(self.acct, log=self.log, lease=self._donut_lease)
            self.donut_port = port
            self.donut = DonutSession(self.acct, port, log=self.log)
            self.page = self.donut
            if self.log:
                self.log.info("donut attached acct=%s port=%s url=%s title=%s",
                              self.acct, port, self.donut.url, self.donut.title())
            return self
        except Exception:
            self.close()
            raise

    def _open_donut(self, url=None):
        from donut_runtime import DonutBox
        target = url or home_url(self.acct)
        d = self.donut
        goto_ms = int(os.environ.get("GEMINIWEB_GOTO_TIMEOUT_MS", "60000"))
        cur = (d.url or "").rstrip("/")
        already_there = bool(cur and cur == target.rstrip("/"))
        if not already_there:
            try:
                d.goto(target, timeout_ms=goto_ms)
            except Exception as e:
                if self.log:
                    self.log.warning("donut goto failed: %s: %s", type(e).__name__, str(e)[:200])
        box = self.wait_hydration(timeout=min(20, int(os.environ.get("GEMINIWEB_HYDRATION_TIMEOUT", "25"))))
        if box is None or "notebooks/" in ((d.url or "").lower()):
            # Notebooks create UI has no chat composer; bounce back to /app.
            try:
                bounce = home_url(self.acct) if "notebooks/" in ((d.url or "").lower()) else target
                d.goto(bounce, timeout_ms=goto_ms)
            except Exception:
                pass
            box = self.wait_hydration(timeout=15)
        for label in ("Got it", "好的", "继续", "Close", "关闭", "No thanks", "Not now"):
            try:
                if d.click_ax(label, want_roles=("button",)):
                    break
            except Exception:
                pass
        snap = self.snapshot()
        st = classify(snap, has_input=box is not None)
        return st, box, snap

    def _ask_donut(self, prompt, url=None, timeout=120, fresh_prefix="", model=None, level=None):
        """Donut send path used in production (GEMINIWEB_BROWSER=donut).

        fresh=False leaves `prompt` unchanged. The response baseline is taken
        after typing and immediately before send: an earlier count lets history
        that paints during a long insert look like this turn's generation.
        """
        self.last = {"fresh": False, "model": model or "(donut-default)", "select": None}
        st, box, snap = self._open_donut(url)
        fresh = not url
        if st != "ok" and url:
            if self.log:
                self.log.warning("donut sticky url abandoned st=%s; starting fresh", st)
            st, box, snap = self._open_donut(None)
            fresh = True
        if st != "ok":
            return st, "", None
        self.last["fresh"] = fresh
        if fresh and fresh_prefix:
            prompt = fresh_prefix + "\n\n" + prompt
        early = self.snapshot()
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
            return ("logged_out" if (snap or {}).get("signin") else "error"), "", None
        time.sleep(0.3)
        try:
            d.clear_and_type(prompt or "")
        except Exception as e:
            if self.log:
                self.log.warning("donut type failed: %s", e)
            return "error", "", None
        time.sleep(0.4)
        typed = ""
        try:
            typed = d.composer_text() or ""
        except Exception:
            typed = ""
        need = min(32, max(8, len(prompt or "") // 30))
        if (prompt or "") and len(typed.strip()) < need:
            if self.log:
                self.log.warning("donut composer weak after type (got=%d need>=%d prompt=%d); retry once",
                                 len(typed.strip()), need, len(prompt or ""))
            try:
                d.focus_composer()
                d.clear_and_type(prompt or "")
                time.sleep(0.5)
                typed = d.composer_text() or ""
            except Exception as e:
                if self.log:
                    self.log.warning("donut type retry failed: %s", e)
            if len(typed.strip()) < need:
                if self.log:
                    self.log.warning("donut composer still empty/weak after retry; aborting ask")
                return "error", "", None
        pre = self.snapshot()
        before = generation_baseline(early.get("count", 0), pre.get("count", 0))
        pre_html = pre.get("html") or ""
        if self.log:
            self.log.info("donut sending prompt (len=%d chars, fresh=%s, composer=%d)...",
                          len(prompt or ""), fresh, len(typed.strip()))
        try:
            sent = d.click_send()
        except Exception as e:
            if self.log:
                self.log.warning("donut send failed: %s", e)
            return "error", "", None
        if sent is False and self.log:
            self.log.warning("donut click_send returned False")
        # Light post-send probe: poll up to 15s for stop button or composer clear (large prompts over proxy can take 5-10s)
        stop0 = False
        left = -1
        for poll_i in range(30):
            time.sleep(0.5)
            try:
                stop0 = bool(d.stop_visible())
            except Exception:
                stop0 = False
            try:
                left = len((d.composer_text() or "").strip())
            except Exception:
                left = -1
            if stop0 or (left >= 0 and left < need):
                break
            if poll_i in (6, 14) and left >= need:
                try:
                    d.click_send()
                except Exception:
                    pass
        if self.log:
            self.log.info("donut post-send stop=%s composer_left=%s; waiting reply timeout=%ss",
                          stop0, left, timeout)
        if not stop0 and left >= need:
            # Send likely no-op (Quill still holds full prompt).
            if self.log:
                self.log.warning("donut send looks like no-op (composer still full, no stop); aborting ask")
            return "error", "", None
        st, h, snap = wait_done(self, timeout=timeout, before=before, prompt=prompt or "", pre_html=pre_html)
        post_count = (snap or {}).get("count")
        st, h = current_reply(pre_html, st, h, pre_count=before, count=post_count)
        cur_url = (snap or {}).get("url") or ""
        conv = cur_url if ("/app" in cur_url or "/u/" in cur_url) else None
        new_node = post_count is not None and int(post_count) > int(before or 0)
        if st == "partial" and h and (new_node or h != pre_html):
            st = "ok"
        elif st == "partial":
            st, h = "timeout", ""
        # Donut/AX: reply may replace the same node (count stuck) while HTML changes.
        # Reject DOM attribute noise on an unchanged stale reply node so timeout failover runs cleanly.
        if st == "timeout":
            snap2 = self.snapshot() or {}
            h2 = snap2.get("html") or ""
            cnt2 = snap2.get("count")
            grew2 = cnt2 is not None and int(cnt2) > int(before or 0)
            if h2 and h2 != pre_html and not snap2.get("stop") and not snap2.get("signin"):
                cur_url2 = (snap2.get("url") or "")
                has_app_id = bool(re.search(r"/app/[0-9a-fA-F-]{8,}", cur_url2))
                md_probe = html_to_md(h2) if h2 else ""
                if not grew2 and pre_html and _same_reply_md(pre_html, h2):
                    if self.log:
                        self.log.warning(
                            "donut timeout html change rejected as stale identical reply (pre=%d post=%d md=%d)",
                            len(pre_html or ""), len(h2), len(md_probe))
                elif not md_probe.strip():
                    if self.log:
                        self.log.warning("donut timeout html change rejected as empty markdown (post=%d)", len(h2))
                # Page-shell dumps often jump to huge HTML without a real conversation id.
                elif (len(md_probe) >= 12000 or (len(h2) >= 20000 and len(pre_html or "") < 500)) and not has_app_id:
                    if self.log:
                        self.log.warning(
                            "donut timeout html change rejected as page dump (pre=%d post=%d md=%d url=%s)",
                            len(pre_html or ""), len(h2), len(md_probe), cur_url2)
                else:
                    if self.log:
                        self.log.info("donut timeout recovered via html change (pre=%d post=%d)",
                                      len(pre_html or ""), len(h2))
                    st, h, snap = "ok", h2, snap2
                    cur_url = cur_url2 or cur_url
                    conv = cur_url if ("/app" in cur_url or "/u/" in cur_url) else conv
        if st in ("quota", "model_limit") and snap:
            self.dump(st, snap)
        if st not in ("ok",):
            return st, "", conv
        md = html_to_md(h) if h else ""
        return st, md, conv
