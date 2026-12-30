"""Google Search AI Mode (google.com/search?udm=50) Playwright driver."""
from __future__ import annotations

import fcntl
import html
import json
import os
import re
import shutil
import socket
import subprocess
import time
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
HOME_URL = "https://www.google.com/search?udm=50&hl=en&gl=us"
GOOGLE_HOME = "https://www.google.com/?hl=en&gl=us"
GOOGLE_NCR = "https://www.google.com/ncr"
PROXY = os.environ.get("GOOGLEWEB_PROXY", "http://127.0.0.1:7890")
BACKUP_PROXY = os.environ.get("GOOGLEWEB_BACKUP_PROXY", "http://127.0.0.1:7890")
DEFAULT_US_PROXY_PORTS = (17910, 17948, 17949, 17916, 17953, 17901, 17902, 17903, 17904, 17905)


_US_GEO_CACHE_FILE = "/tmp/googleweb_us_proxy_cache.json"
DEFAULT_US_FALLBACK_PORTS = (
    17901, 17910, 17916, 17944, 17948, 17949, 17953, 17955,
    17902, 17903, 17904, 17905, 17906, 17907, 17909, 17911, 17912, 17914,
    17917, 17918, 17924, 17926, 17927, 17928, 17929, 17959,
)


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


def _is_network_error(exc: Exception | str) -> bool:
    if _is_target_closed_error(exc):
        return False
    msg = (str(exc) or "").lower()
    return any(k in msg for k in (
        "err_connection_", "err_proxy_", "err_name_not_resolved", "err_timed_out",
        "err_tunnel_connection_failed", "err_empty_response", "err_cert", "err_ssl",
        "net::err_", "connection refused", "connection reset", "proxy error",
        "ssl_error", "ssl handshake", "econnreset", "etimedout", "econnrefused",
    ))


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


def _mark_proxy_port_bad(port_or_url: int | str, status: str) -> None:
    try:
        pnum = int(str(port_or_url).rsplit(":", 1)[-1]) if ":" in str(port_or_url) else int(port_or_url)
    except Exception:
        return
    cache: dict = {}
    try:
        if os.path.isfile(_US_GEO_CACHE_FILE):
            cache = json.load(open(_US_GEO_CACHE_FILE, encoding="utf-8"))
    except Exception:
        cache = {}
    cache[str(pnum)] = {"ts": time.time(), "cc": str(status or "BAD")}
    try:
        with open(_US_GEO_CACHE_FILE + ".tmp", "w", encoding="utf-8") as fh:
            json.dump(cache, fh)
        os.replace(_US_GEO_CACHE_FILE + ".tmp", _US_GEO_CACHE_FILE)
    except Exception:
        pass


def _port_country_cached(port: int, timeout: float = 2.5) -> str:
    now = time.time()
    cache: dict = {}
    try:
        if os.path.isfile(_US_GEO_CACHE_FILE):
            cache = json.load(open(_US_GEO_CACHE_FILE, encoding="utf-8"))
    except Exception:
        cache = {}
    ent = cache.get(str(port))
    if isinstance(ent, dict) and (now - float(ent.get("ts") or 0)) < 300.0 and ent.get("cc"):
        cc_c = str(ent["cc"])
        if cc_c != "ERR":
            return cc_c
    gsv_mod = getattr(_gws, "gsv", None) if _gws is not None else None
    if gsv_mod is not None:
        try:
            st = gsv_mod.probe_clash_proxy_port(port, timeout=timeout, check_geo=True, check_ai_mode=True)
            if not st.get("ok"):
                cc = "DEAD"
            elif not st.get("ai_mode_ok", True):
                cc = "UNSUP"
            else:
                cc = str(st.get("country") or "OK").upper()
        except Exception:
            cc = "ERR"
    else:
        cc = "ERR"
        try:
            import urllib.request as _ur
            with socket.create_connection(("127.0.0.1", port), timeout=0.35):
                pass
            ph = _ur.ProxyHandler({"http": f"http://127.0.0.1:{port}", "https": f"http://127.0.0.1:{port}"})
            op = _ur.build_opener(ph)
            with op.open("http://www.gstatic.com/generate_204", timeout=timeout) as r:
                if r.status in (200, 204):
                    cc = "OK"
        except Exception:
            cc = "DEAD"
    cache[str(port)] = {"ts": now, "cc": cc}
    try:
        with open(_US_GEO_CACHE_FILE + ".tmp", "w", encoding="utf-8") as fh:
            json.dump(cache, fh)
        os.replace(_US_GEO_CACHE_FILE + ".tmp", _US_GEO_CACHE_FILE)
    except Exception:
        pass
    return cc


def _proxy_for_account(acct: str) -> str:
    """Resolve pinned per-account proxy if alive & AI-Mode clean; else pick deterministic clean US Clash port."""
    explicit = (os.environ.get("GOOGLEWEB_PROXY") or "").strip()
    if _gws is not None and (not explicit or explicit.rstrip("/") == "http://127.0.0.1:7890"):
        from pathlib import Path as _Path
        pinned = _gws.resolve_proxy_for_pool_account(_Path(_ROOT_DIR), "google-web", acct, fallback_proxy="")
        if pinned:
            try:
                pnum = int(pinned.rsplit(":", 1)[-1])
                cc = _port_country_cached(pnum)
                if cc in ("US", "JP", "OK"):
                    return pinned
            except Exception:
                return pinned
    raw_ports = (os.environ.get("GOOGLEWEB_PROXY_PORTS") or "").strip()
    use_slots = bool(raw_ports) or not explicit or explicit.rstrip("/") == "http://127.0.0.1:7890"
    if not use_slots and explicit:
        return explicit
    ports: list[int] = []
    if raw_ports:
        for part in raw_ports.split(","):
            s = part.strip()
            if s.isdigit():
                ports.append(int(s))
    for fp in DEFAULT_US_FALLBACK_PORTS:
        if fp not in ports:
            ports.append(fp)
    us_live: list[int] = []
    any_live: list[int] = []
    for pt in ports:
        try:
            with socket.create_connection(("127.0.0.1", pt), timeout=0.25):
                cc = _port_country_cached(pt)
                if cc == "US":
                    us_live.append(pt)
                elif cc in ("JP", "OK"):
                    any_live.append(pt)
        except OSError:
            pass
    pool_pick = us_live or any_live
    if pool_pick:
        idx = sum(ord(ch) for ch in (acct or "")) % len(pool_pick)
        return f"http://127.0.0.1:{pool_pick[idx]}"
    return explicit or PROXY or BACKUP_PROXY

INPUT = [
    "textarea.ITIRGe:visible",
    "textarea[placeholder*='Ask']:visible",
    "textarea[placeholder*='问']:visible",
    "textarea:visible",
    "div[contenteditable='true']:visible",
]
SEND = [
    "button[aria-label='Send']:visible",
    "button[aria-label*='发送']:visible",
    "button[aria-label*='提交']:visible",
    "button.OEueve:visible",
]
STOP = [
    "button[aria-label*='Stop']:visible",
    "button[aria-label*='停止']:visible",
    "[data-xid='aim-mars-turn-root'] [data-complete='false']",
]
RESP = [
    "[data-xid='aim-mars-turn-root'] div[data-container-id='5']",
    "[data-xid='aim-mars-turn-root'] div[data-container-id='main-col']",
    "[data-xid='aim-mars-turn-root'] div.pWvJNd",
    "div[data-xid='VpUvz']",
    "div[data-container-id='main-col']",
    "[data-xid='aim-mars-turn-root'] div.n6owBd",
]

SNAP_JS = r"""([resp, stop]) => {
  const vis = e => !!e && !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
  const isUiChrome = txt => {
    const t = (txt || "").trim();
    if (!t) return true;
    if (/^#?\s*Shared\b/i.test(t) && /Manage your favorites/i.test(t) && t.length < 220) return true;
    if (/^(Show all\s*Show less|Manage your favorites|\d+\s*files?)$/i.test(t)) return true;
    return false;
  };
  let nodes = [];
  for (const s of resp) {
    try {
      const found = Array.from(document.querySelectorAll(s)).filter(e => {
        const t = (e.innerText || "").trim();
        return t.length > 0 && !isUiChrome(t);
      });
      if (found.length) { nodes = found; break; }
    } catch (_) {}
  }
  const last = nodes.length ? nodes[nodes.length - 1] : null;
  let stopping = false;
  for (const s of stop) {
    try {
      for (const e of document.querySelectorAll(s)) {
        if (s.includes("data-complete") || vis(e)) { stopping = true; break; }
      }
      if (stopping) break;
    } catch (_) {}
  }
  const bodyTxt = document.body ? document.body.innerText : "";
  if (!stopping && /AI Mode is thinking|正在思考/i.test(bodyTxt)) {
    stopping = true;
  }
  const signinBtn = !!document.querySelector(
    'a[href*="accounts.google.com/ServiceLogin"], a[href*="accounts.google.com/v3/signin"]'
  );
  return {
    url: location.href,
    count: nodes.length,
    html: last ? last.innerHTML : "",
    text: last ? (last.innerText || "").trim() : "",
    stop: stopping,
    signin: signinBtn,
    complete: last ? (last.getAttribute("data-complete") === "true" || !stopping) : false,
    body: bodyTxt.slice(0, 4000),
  };
}"""

CAPTCHA = re.compile(
    r"(/sorry/|unusual traffic|异常流量|recaptcha|not a robot|不是自动程序|验证您是真人)",
    re.I,
)
UNSUPPORTED = re.compile(
    r"(AI Mode is not currently available|目前无法使用 AI 模式|not currently available on your device or account)",
    re.I,
)
QUOTA = re.compile(
    r"(you.?ve reached|limit reached|too many requests|quota exceeded|rate limit|已达上限|请求过多|请稍后再试)",
    re.I,
)


class _MD(HTMLParser):
    BLOCK = {"p", "div", "section", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "table", "ul", "ol", "pre", "hr"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self.lists, self.pre, self.href = [], [], 0, []
        self.row, self.cell, self.table, self.quote = None, None, None, 0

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
            self.nl(2 if not self.lists else 1)
            if self.quote:
                self.w("> ")
        elif tag == "br":
            self.w("\n")
        elif tag in ("strong", "b"):
            self.w("**")
        elif tag in ("em", "i"):
            self.w("*")
        elif tag == "code":
            if not self.pre:
                self.w("`")
        elif tag == "pre":
            self.nl(2); self.w("```\n"); self.pre += 1
        elif tag == "ul":
            self.nl(1); self.lists.append(("ul", 0))
        elif tag == "ol":
            self.nl(1); self.lists.append(("ol", 0))
        elif tag == "li":
            self.nl(1)
            if self.lists:
                kind, n = self.lists[-1]
                self.lists[-1] = (kind, n + 1)
                self.w("  " * (len(self.lists) - 1) + (f"{n+1}. " if kind == "ol" else "- "))
            else:
                self.w("- ")
        elif tag == "blockquote":
            self.nl(2); self.quote += 1
        elif tag == "a":
            self.href.append(a.get("href", ""))
            self.w("[")
        elif tag == "hr":
            self.nl(2); self.w("---"); self.nl(2)
        elif tag == "table":
            self.nl(2); self.table = []
        elif tag == "tr" and self.table is not None:
            self.row = []
        elif tag in ("th", "td") and self.row is not None:
            self.cell = []

    def handle_endtag(self, tag):
        if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self.nl(2)
        elif tag in ("strong", "b"):
            self.w("**")
        elif tag in ("em", "i"):
            self.w("*")
        elif tag == "code":
            if not self.pre:
                self.w("`")
        elif tag == "pre":
            self.pre = max(0, self.pre - 1)
            if not "".join(self.out[-2:]).endswith("\n"):
                self.w("\n")
            self.w("```"); self.nl(2)
        elif tag in ("ul", "ol"):
            if self.lists:
                self.lists.pop()
            self.nl(2)
        elif tag == "blockquote":
            self.quote = max(0, self.quote - 1); self.nl(2)
        elif tag == "a":
            href = self.href.pop() if self.href else ""
            if href and not href.startswith("javascript:"):
                self.w(f"]({href})")
            else:
                self.w("]")
        elif tag in ("th", "td") and self.cell is not None:
            self.row.append(re.sub(r"\s+", " ", "".join(self.cell)).strip())
            self.cell = None
        elif tag == "tr" and self.row is not None:
            self.table.append(self.row); self.row = None
        elif tag == "table" and self.table is not None:
            for idx, r in enumerate(self.table):
                self.w("| " + " | ".join(r) + " |\n")
                if idx == 0:
                    self.w("| " + " | ".join("---" for _ in r) + " |\n")
            self.table = None; self.nl(2)

    def handle_data(self, data):
        if data:
            self.w(html.unescape(data))


def html_to_md(src: str) -> str:
    if not src:
        return ""
    # Drop hidden metadata/attribution script blobs if any
    cleaned = re.sub(r"<(script|style|noscript)[^>]*>.*?</\1>", "", src, flags=re.S | re.I)
    p = _MD()
    p.feed(cleaned)
    p.close()
    md = re.sub(r"\[Highlight (?:start|end)\]\s*", "", "".join(p.out))
    md = re.sub(r"\n{3,}", "\n\n", md).strip()
    md = re.sub(
        r"Use code with caution\.(?:Copy code(?: text to clipboard)?\.?\s*)?"
        r"(?:Copied to clipboard)?(?:Failed to copy(?: to clipboard)?\.?\s*(?:Try again later\.?)?)?"
        r"(?:Copied)?(?:Failed to copy)?(?:Copy)?",
        "",
        md,
    )
    for trailer in (
        "AI can make mistakes, so double-check responses",
        "AI 可能会出错，请核查重要信息",
        "Try without personalization",
        "ShareGood responseBad response",
        "CopyShareGood responseBad response",
        "Good responseBad response",
        "About this responseAbout your location",
        "Saved timeClearHelpfulComprehensive",
        "Copied to clipboardFailed to copy",
        "Copied to clipboard",
    ):
        idx = md.find(trailer)
        if idx != -1:
            md = md[:idx].rstrip()
    return md.strip()


def classify(snap: dict, has_input: bool = True) -> str:
    url = (snap or {}).get("url") or ""
    body = (snap or {}).get("body") or ""
    if CAPTCHA.search(url) or CAPTCHA.search(body):
        return "captcha"
    if "accounts.google.com" in url or (snap or {}).get("signin"):
        return "logged_out"
    if UNSUPPORTED.search(body) and not has_input:
        return "unsupported"
    if QUOTA.search(body) and not (snap or {}).get("text"):
        return "quota"
    if not has_input:
        return "transient"
    return "ok"


def _is_google_ui_chrome(txt: str) -> bool:
    t = (txt or "").strip()
    if not t:
        return True
    tl = re.sub(r"\s+", " ", t.lower())
    if "shared" in tl and "0 files" in tl and "manage your favorites" in tl and len(t) < 220:
        return True
    if tl in ("show allshow lessmanage your favorites", "show all show less manage your favorites", "manage your favorites"):
        return True
    return False


_THINKING_PLACEHOLDER_RE = re.compile(r"^(?:ai mode is thinking|正在思考)[\.…\s]*$", re.I)


def _norm_msg_sig(txt: str) -> str:
    """Normalize bubble text so minor UI chrome/whitespace changes don't look like a new turn."""
    s = html_to_md(txt) if "<" in (txt or "") and ">" in (txt or "") else str(txt or "")
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _wait_done_init(
    timeout=300,
    stable=2,
    interval=0.4,
    before=0,
    clock=time.monotonic,
    prompt="",
    pre_html="",
    pre_txt="",
):
    now_t = clock()
    no_start_cap = max(35.0, float(os.environ.get("GOOGLEWEB_NO_START_SEC", "90") or 90)) if float(timeout or 0) >= 60.0 else 0.0
    return {
        "t0": now_t,
        "timeout": float(timeout or 300),
        "stable": int(stable or 2),
        "interval": float(interval or 0.4),
        "before": int(before or 0),
        "clock": clock,
        "prompt": prompt or "",
        "pre_html": pre_html or "",
        "pre_txt": pre_txt or "",
        "pre_sig": _norm_msg_sig(pre_txt or pre_html or ""),
        "last_html": pre_html or "",
        "last_txt": pre_txt or "",
        "last_sig": _norm_msg_sig(pre_txt or pre_html or ""),
        "last_growth_at": now_t,
        "last_stop_at": None,
        "max_stream_grace": min(180.0, max(30.0, float(timeout or 0) * 0.5)) if float(timeout or 0) >= 30.0 else 0.0,
        "no_start_cap": no_start_cap,
        "stuck_spin_cap": max(no_start_cap + 15.0, float(os.environ.get("GOOGLEWEB_STUCK_SPIN_SEC", "105") or 105)) if no_start_cap > 0 else 0.0,
        "phantom_stop_sec": max(25.0, float(os.environ.get("GOOGLEWEB_PHANTOM_STOP_SEC", "45") or 45)),
        "unchanged": 0,
        "saw_change": False,
        "snap": {},
    }


def _is_non_stale_new_turn(cur_cnt: int, cur_txt: str, cur_html: str, cur_sig: str, s: dict) -> bool:
    if not cur_txt or _is_google_ui_chrome(cur_txt) or _THINKING_PLACEHOLDER_RE.match(cur_txt.strip()):
        return False
    before = int(s["before"] or 0)
    pre_sig = s["pre_sig"]
    pre_html = s["pre_html"]
    if cur_cnt > before:
        # Even if before==0 due to late DOM hydration, reject exact match to pre_sig unless pre_sig is empty.
        if pre_sig and cur_sig == pre_sig:
            return False
        return True
    if not cur_sig or cur_sig == pre_sig:
        return False
    if cur_html == pre_html:
        return False
    if not pre_sig:
        return len(cur_sig) >= 4
    # Require genuine textual divergence (not tiny badge/link flicker on the previous turn)
    return cur_sig[:60] != pre_sig[:60] or abs(len(cur_sig) - len(pre_sig)) >= 12


def wait_done_step(driver, s: dict):
    """Single non-sleeping poll step for wait_done / cooperative multi-tab polling."""
    clock = s["clock"]
    now_t = clock()
    snap = s["snap"]
    if now_t - s["t0"] >= s["timeout"]:
        stop_recently = s["last_stop_at"] is not None and (now_t - float(s["last_stop_at"])) < 8.0
        active_stream_ok = (
            float(s["max_stream_grace"]) > 0
            and s["saw_change"]
            and stop_recently
            and (now_t - float(s["last_growth_at"])) < 25.0
            and (now_t - s["t0"]) < (float(s["timeout"]) + float(s["max_stream_grace"]))
        )
        if not active_stream_ok:
            fin_snap = driver.snapshot()
            fin_cnt = int(fin_snap.get("count") or 0)
            fin_txt = fin_snap.get("text") or ""
            fin_html = fin_snap.get("html") or ""
            fin_sig = _norm_msg_sig(fin_txt or fin_html)
            # Only accept on timeout boundary if a genuinely NEW, complete reply just settled.
            if (
                s["saw_change"]
                and not fin_snap.get("stop")
                and fin_snap.get("complete", True)
                and _is_non_stale_new_turn(fin_cnt, fin_txt, fin_html, fin_sig, s)
            ):
                return "ok", fin_html or fin_txt, fin_snap
            return "timeout", "", fin_snap

    snap = driver.snapshot()
    s["snap"] = snap
    st = classify(snap, has_input=True)
    if st in ("captcha", "logged_out"):
        return st, "", snap
    body = snap.get("body") or ""
    if "Refresh page" in body or "刷新页面" in body:
        return "transient", "", snap
    cur_cnt = int(snap.get("count") or 0)
    cur_html = snap.get("html") or ""
    cur_txt = snap.get("text") or ""
    if cur_txt and _is_google_ui_chrome(cur_txt):
        cur_cnt = int(s["before"] or 0)
        cur_html = ""
        cur_txt = ""
    cur_sig = _norm_msg_sig(cur_txt or cur_html)
    stopping = bool(snap.get("stop"))
    if not s["saw_change"] and not stopping and any(
        err_tok in body for err_tok in ("Something went wrong", "An error occurred", "There was an error", "出了点问题", "发生错误")
    ):
        return "transient", "", snap
    if s["no_start_cap"] > 0 and not s["saw_change"] and (
        (not stopping and (now_t - s["t0"]) >= s["no_start_cap"])
        or (stopping and s["stuck_spin_cap"] > 0 and (now_t - s["t0"]) >= s["stuck_spin_cap"])
    ):
        return "timeout", "", snap
    if stopping:
        s["last_stop_at"] = now_t
    content_grew = bool(
        (cur_html and cur_html != s["last_html"])
        or (cur_sig and cur_sig != s["last_sig"])
    )
    if content_grew:
        s["last_growth_at"] = now_t

    non_stale_new = _is_non_stale_new_turn(cur_cnt, cur_txt, cur_html, cur_sig, s)
    if not s["saw_change"] and non_stale_new:
        s["unchanged"] = 0
        s["saw_change"] = True
        s["last_growth_at"] = now_t
    elif s["saw_change"] and cur_sig and cur_sig != s["last_sig"]:
        s["last_growth_at"] = now_t

    if s["saw_change"] and not stopping and cur_txt and not _THINKING_PLACEHOLDER_RE.match(cur_txt.strip()):
        if not s["pre_sig"] or cur_sig != s["pre_sig"] or cur_cnt > int(s["before"] or 0):
            if cur_html == s["last_html"] and snap.get("complete", True):
                s["unchanged"] += 1
                if s["unchanged"] >= s["stable"]:
                    return "ok", cur_html or cur_txt, snap
            else:
                s["unchanged"] = 0
    elif (
        s["saw_change"]
        and stopping
        and non_stale_new
        and len(cur_html) >= 40
        and cur_html == s["last_html"]
        and (now_t - float(s["last_growth_at"])) >= s["phantom_stop_sec"]
    ):
        return "ok", cur_html or cur_txt, snap

    s["last_html"] = cur_html
    s["last_txt"] = cur_txt
    s["last_sig"] = cur_sig
    return None


def wait_done(driver, timeout=300, stable=2, interval=0.4, before=0, sleep=time.sleep, clock=time.monotonic, prompt="", pre_html="", pre_txt="", cancel_event=None):
    s = _wait_done_init(
        timeout=timeout, stable=stable, interval=interval, before=before,
        clock=clock, prompt=prompt, pre_html=pre_html, pre_txt=pre_txt,
    )
    while True:
        if cancel_event is not None and cancel_event.is_set():
            return "cancelled", "", s.get("snap") or {}
        res = wait_done_step(driver, s)
        if res is not None:
            return res
        sleep(interval)


def profile_dir(acct: str) -> str:
    return os.path.join(DIR, "profiles", acct)


def chrome_path() -> str | None:
    for c in ("/opt/google/chrome/chrome", "/usr/bin/google-chrome", "/usr/bin/chromium-browser", "/usr/bin/chromium"):
        if os.path.exists(c):
            return c
    return None


def clear_stale_profile_locks(pdir: str) -> None:
    import fcntl as _fcntl
    agui_lk = os.path.join(pdir, ".agui_login.lock")
    if os.path.exists(agui_lk):
        try:
            with open(agui_lk, "r+", encoding="utf-8") as _lf:
                _fcntl.flock(_lf.fileno(), _fcntl.LOCK_EX | _fcntl.LOCK_NB)
                _fcntl.flock(_lf.fileno(), _fcntl.LOCK_UN)
        except BlockingIOError:
            raise RuntimeError(f"profile {os.path.basename(pdir)} busy in interactive desktop session (.agui_login.lock)")
        except OSError:
            pass
    sl = os.path.join(pdir, "SingletonLock")
    if os.path.islink(sl):
        try:
            m = re.search(r"-(\d+)$", os.readlink(sl))
            if m and os.path.exists(f"/proc/{m.group(1)}"):
                argv = open(f"/proc/{m.group(1)}/cmdline", "rb").read()
                if f"--user-data-dir={os.path.realpath(pdir)}".encode() in argv or f"--user-data-dir={pdir}".encode() in argv:
                    raise RuntimeError(f"profile {os.path.basename(pdir)} busy in active Chrome process (pid={m.group(1)})")
        except RuntimeError:
            raise
        except OSError:
            pass
    for fn in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
        p = os.path.join(pdir, fn)
        if os.path.lexists(p):
            try:
                os.unlink(p)
            except OSError:
                pass


def get_mode(acct: str) -> str:
    env_m = (os.environ.get("GOOGLEWEB_MODE") or "").strip().lower()
    if env_m in ("xvfb", "headless", "headful"):
        return env_m
    return "xvfb" if (os.environ.get("DISPLAY") or shutil.which("Xvfb")) else "headless"


def launch_xvfb(start_num: int, max_tries: int = 20):
    for i in range(max_tries):
        num = start_num + i
        disp = f":{num}"
        sock_path = f"/tmp/.X11-unix/X{num}"
        lock_path = f"/tmp/.X{num}-lock"
        if os.path.exists(lock_path):
            try:
                pid_str = open(lock_path, encoding="utf-8").read().strip()
                if pid_str.isdigit() and not os.path.exists(f"/proc/{pid_str}"):
                    os.unlink(lock_path)
                    if os.path.exists(sock_path):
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
            while time.monotonic() - t0 < 3.0:
                if proc.poll() is not None:
                    break
                if os.path.exists(sock_path):
                    return proc, disp, num
                time.sleep(0.15)
            if proc.poll() is None:
                proc.terminate()
        except Exception:
            pass
    return None, os.environ.get("DISPLAY", ":0"), None


class GoogleAI:
    """Google Search AI Mode (udm=50) persistent Chrome driver."""

    def __init__(self, acct: str, mode: str | None = None, log=None):
        self.acct = acct
        self.mode = mode or get_mode(acct)
        self.log = log
        self.pw = self.ctx = self.page = self.xvfb = None
        self.disp_num = None
        self.lockf = None
        self.active_proxy = ""
        self.last: dict = {}
        self._busy_tabs: set[str] = set()
        self._tab_pages: dict[str, object] = {}

    def start(self, headful: bool = False):
        try:
            from patchright.sync_api import sync_playwright
            using_patchright = True
        except ImportError:
            from playwright.sync_api import sync_playwright
            using_patchright = False

        pdir = profile_dir(self.acct)
        os.makedirs(pdir, mode=0o700, exist_ok=True)
        if _gws is not None and hasattr(_gws, "assert_profile_not_agui_locked"):
            _gws.assert_profile_not_agui_locked(pdir)
        self.lockf = open(os.path.join(DIR, "profiles", self.acct + ".lock"), "a", encoding="utf-8")
        fcntl.flock(self.lockf, fcntl.LOCK_EX)
        try:
            clear_stale_profile_locks(pdir)
            env = dict(os.environ)
            uid = os.getuid()
            if not env.get("XDG_RUNTIME_DIR") and os.path.isdir(f"/run/user/{uid}"):
                env["XDG_RUNTIME_DIR"] = f"/run/user/{uid}"
            if not env.get("DBUS_SESSION_BUS_ADDRESS") and os.path.exists(f"/run/user/{uid}/bus"):
                env["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path=/run/user/{uid}/bus"
            if headful:
                env.setdefault("DISPLAY", ":0")
            headless = (not headful) and (self.mode == "headless")
            if (not headful) and self.mode == "xvfb":
                base_disp = 190 + (sum(map(ord, self.acct)) % 40)
                self.xvfb, disp, self.disp_num = launch_xvfb(base_disp)
                env["DISPLAY"] = disp
            self.pw = sync_playwright().start()
            args = [
                "--disable-blink-features=AutomationControlled",
                "--no-first-run",
                "--password-store=basic",
                "--use-mock-keychain",
                "--no-sandbox",
                "--profile-directory=Default",
                "--disable-features=BoundSessionCredentials",
            ]
            if headless:
                args.append("--headless=new")
            active_proxy = _proxy_for_account(self.acct)
            self.active_proxy = active_proxy
            _vault_seed_cookies = []
            if _gws is not None:
                from pathlib import Path as _Path
                try:
                    import google_sso_vault as _gsv_mod
                    _gsv_mod.scrub_duplicate_google_cookies_sqlite(_Path(pdir))
                except Exception:
                    pass
                _vault_seed_cookies = _gws.prepare_v10_profile_cookies(
                    _Path(_ROOT_DIR), "google-web", self.acct, _Path(pdir), proxy_url=active_proxy
                )
            kw = dict(
                user_data_dir=pdir,
                headless=headless,
                env=env,
                locale="zh-CN",
                viewport={"width": 1366, "height": 900},
                args=args,
                ignore_default_args=["--enable-automation"],
                timeout=45000,
            )
            if active_proxy and active_proxy.lower() not in ("none", "direct", "off"):
                kw["proxy"] = {"server": active_proxy, "bypass": "127.0.0.1,localhost"}
                env["HTTP_PROXY"] = active_proxy
                env["HTTPS_PROXY"] = active_proxy
            cpath = chrome_path()
            if cpath:
                kw["executable_path"] = cpath
            self.ctx = self.pw.chromium.launch_persistent_context(**kw)
            if _vault_seed_cookies:
                try:
                    self.ctx.add_cookies(_vault_seed_cookies)
                except Exception:
                    pass
            sf = os.path.join(pdir, "storage_state.json")
            if os.path.isfile(sf):
                try:
                    now_ts_sf = time.time()
                    fresh_names_sf = {
                        c.get("name") for c in (self.ctx.cookies() or [])
                        if "google." in str(c.get("domain") or "")
                        and (float(c.get("expires") or 0) <= 0 or float(c.get("expires") or 0) > now_ts_sf + 300)
                    }
                    if not ({"SID", "__Secure-1PSID", "__Secure-3PSID"} <= fresh_names_sf):
                        cs = json.load(open(sf, encoding="utf-8")).get("cookies") or []
                        if cs:
                            self.ctx.add_cookies(cs)
                except Exception:
                    pass
            if _gws is not None and hasattr(_gws, "trim_startup_extra_pages"):
                _gws.trim_startup_extra_pages(self.ctx, max_keep=1)
            self.page = self.ctx.pages[0] if self.ctx.pages else self.ctx.new_page()
            if not using_patchright:
                self.ctx.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined})")
            return self
        except Exception:
            self.close()
            raise

    def _sync_rotated_google_to_vault(self, reason: str = "google_web") -> None:
        if self.ctx is None or _gws is None or getattr(_gws, "gsv", None) is None:
            return
        now = time.monotonic()
        last_sync = float(getattr(self, "_last_vault_checkin_ts", 0.0) or 0.0)
        if reason != "close" and (now - last_sync) < 15.0:
            return
        try:
            from pathlib import Path as _Path
            em = _gws.resolve_account_email_hint(_Path(_ROOT_DIR), "google-web", self.acct)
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
                _Path(_ROOT_DIR),
                em,
                cks,
                source=f"pool:google-web:{reason}",
                verified_inbox=False,
            )
            self._last_psidts_fp = psidts_fp
            self._last_vault_checkin_ts = now
        except Exception:
            pass

    def close(self) -> None:
        try:
            self._sync_rotated_google_to_vault("close")
        except Exception:
            pass
        for fn in (lambda: self.ctx and self.ctx.close(), lambda: self.pw and self.pw.stop()):
            try:
                fn()
            except Exception:
                pass
        if self.xvfb:
            try:
                self.xvfb.terminate()
                self.xvfb.wait(timeout=2)
            except Exception:
                try:
                    self.xvfb.kill()
                except Exception:
                    pass
            self.xvfb = None
        if self.disp_num is not None:
            for p in (f"/tmp/.X11-unix/X{self.disp_num}", f"/tmp/.X{self.disp_num}-lock"):
                if os.path.exists(p):
                    try:
                        os.unlink(p)
                    except Exception:
                        pass
            self.disp_num = None
        self.pw = self.ctx = self.page = None
        if self.lockf:
            try:
                fcntl.flock(self.lockf, fcntl.LOCK_UN)
                self.lockf.close()
            except Exception:
                pass
            self.lockf = None

    def snapshot(self) -> dict:
        for _ in range(5):
            try:
                if not self.page or (hasattr(self.page, "is_closed") and self.page.is_closed()):
                    raise RuntimeError("Target page, context or browser has been closed")
                return self.page.evaluate(SNAP_JS, [RESP, STOP])
            except Exception as exc:
                if _is_target_closed_error(exc):
                    raise
                msg = str(exc)
                if "Execution context was destroyed" in msg or "Cannot find context" in msg or "navigation" in msg.lower():
                    time.sleep(0.4)
                    continue
                raise
        return {"url": getattr(self.page, "url", "") or "", "count": 0, "html": "", "text": "", "stop": True, "signin": False, "complete": False, "body": ""}

    def _first(self, sels, timeout=15000):
        t0 = time.monotonic()
        # Pair each selector with a :visible-stripped fallback to avoid Playwright's
        # trailing 0x0 duplicate textarea quirk (count=1, first_vis=True, last_vis=False).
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
            time.sleep(0.35)
        return None

    def _select_model(self, model: str) -> None:
        want = (model or "").strip().lower()
        if not want or want in ("default", "google", "google-web", "googleweb"):
            return
        try:
            btn = self._first(["button[aria-label*='select a model']:visible", "button[aria-label*='模型']:visible"], timeout=2500)
            if not btn:
                return
            btn.click(timeout=2000)
            time.sleep(0.4)
            items = self.page.locator("[role='menuitemradio']:visible")
            for i in range(items.count()):
                txt = (items.nth(i).inner_text() or "").strip()
                if want in txt.lower():
                    items.nth(i).click(timeout=2000)
                    time.sleep(0.3)
                    return
            self.page.keyboard.press("Escape")
        except Exception:
            pass

    def _has_root_auth_cookies(self) -> bool:
        try:
            cks = self.ctx.cookies() if self.ctx else []
            now_ts = time.time()
            names = {
                str(c.get("name") or "")
                for c in cks
                if ".google." in str(c.get("domain") or "")
                and (float(c.get("expires") or 0) <= 0 or float(c.get("expires") or 0) > now_ts + 60)
            }
            return "SID" in names and ("__Secure-1PSID" in names or "__Secure-3PSID" in names)
        except Exception:
            return False

    def open(self, url=None):
        try:
            if url:
                cur = (getattr(self.page, "url", "") or "").rstrip("/")
                if cur != url.rstrip("/"):
                    self.page.goto(url, wait_until="domcontentloaded", timeout=45000)
                    time.sleep(1.5)
            else:
                # Lock www.google.com (.ncr) even from about:blank so HK/JP-flagged IPs cannot hijack to .google.com.hk
                cur_u = getattr(self.page, "url", "") or ""
                if not cur_u.startswith("https://www.google.com/"):
                    try:
                        self.page.goto(GOOGLE_NCR, wait_until="domcontentloaded", timeout=25000)
                        time.sleep(0.5)
                    except Exception:
                        pass
                self.page.goto(HOME_URL, wait_until="domcontentloaded", timeout=45000)
                time.sleep(1.8)
                landed_u = (getattr(self.page, "url", "") or "").lower()
                if landed_u.startswith("https://www.google.com.") or landed_u.startswith("https://www.google.co."):
                    try:
                        self.page.goto(GOOGLE_NCR, wait_until="domcontentloaded", timeout=25000)
                        time.sleep(0.5)
                        self.page.goto(HOME_URL, wait_until="domcontentloaded", timeout=45000)
                        time.sleep(1.8)
                    except Exception:
                        pass
        except Exception as exc:
            if _is_target_closed_error(exc):
                raise
            if self.active_proxy and _is_network_error(exc):
                _mark_proxy_port_bad(self.active_proxy, "DEAD")
            return "transient", None, {"url": getattr(self.page, "url", "") or "", "count": 0, "html": "", "text": "", "stop": False, "signin": False, "complete": False, "body": ""}

        for sel in ("button:has-text('Got it'):visible", "button:has-text('Not now'):visible", "button:has-text('Refresh page'):visible"):
            try:
                loc = self.page.locator(sel)
                if loc.count() and loc.first.is_visible():
                    loc.first.click(timeout=2000)
                    time.sleep(1.0)
            except Exception:
                pass

        box = self._first(INPUT, timeout=15000)
        snap = self.snapshot()
        st = classify(snap, has_input=box is not None)
        # Cold-start hydration fallback: if root Google SID cookies exist yet udm=50 rendered Sign in, warm 1 hop via Gmail/CheckCookie
        if (not url) and st == "logged_out" and self._has_root_auth_cookies():
            try:
                self.page.goto("https://mail.google.com/mail/u/0/", wait_until="domcontentloaded", timeout=20000)
                time.sleep(1.8)
                cur_after = (getattr(self.page, "url", "") or "").lower()
                if "mail.google.com/mail" in cur_after and "accounts.google.com" not in cur_after:
                    self.page.goto(HOME_URL, wait_until="domcontentloaded", timeout=35000)
                    time.sleep(1.8)
                    box = self._first(INPUT, timeout=10000)
                    snap = self.snapshot()
                    st = classify(snap, has_input=box is not None)
                else:
                    self.page.goto(HOME_URL, wait_until="domcontentloaded", timeout=25000)
                    time.sleep(1.2)
                    box = self._first(INPUT, timeout=6000)
                    snap = self.snapshot()
                    st = classify(snap, has_input=box is not None)
            except Exception:
                pass
        if st in ("unsupported", "quota") and self.active_proxy:
            _mark_proxy_port_bad(self.active_proxy, "UNSUP" if st == "unsupported" else "429")
        if st == "ok":
            self._sync_rotated_google_to_vault("open")
        return st, box, snap

    def _use_tab(self, tab_key=None):
        if not tab_key or self.ctx is None:
            return
        pg = self._tab_pages.get(tab_key)
        try:
            if pg is not None and not pg.is_closed():
                self.page = pg
                return
        except Exception:
            pass
        if len(self._tab_pages) == 0 and self.page is not None:
            try:
                if not self.page.is_closed():
                    self._tab_pages[tab_key] = self.page
                    return
            except Exception:
                pass
        pg = self.ctx.new_page()
        self._tab_pages[tab_key] = pg
        self.page = pg

    def _hydrate_existing_snap(self, snap: dict, max_wait: float = 2.6) -> dict:
        """Wait briefly for SPA DOM turns to hydrate when resuming a non-empty conversation URL."""
        cur = snap
        t0 = time.monotonic()
        last_cnt = int(cur.get("count") or 0)
        last_len = len(cur.get("html") or "")
        stable_ticks = 0
        while (time.monotonic() - t0) < max_wait:
            cur_cnt = int(cur.get("count") or 0)
            cur_len = len(cur.get("html") or "")
            if cur_cnt > 0 and not cur.get("stop") and cur_cnt == last_cnt and cur_len == last_len:
                stable_ticks += 1
                if stable_ticks >= 2:
                    break
            else:
                stable_ticks = 0
            last_cnt, last_len = cur_cnt, cur_len
            time.sleep(0.35)
            cur = self.snapshot()
        return cur

    def _prepare_and_send(self, prompt, url=None, timeout=180, fresh_prefix="", model=None, level=None, tab_key=None):
        self._use_tab(tab_key)
        self.last = {"fresh": False, "model": model or ""}
        st, box, snap = self.open(url)
        fresh = not url
        if st != "ok" and url:
            st, box, snap = self.open(None)
            fresh = True
        if st != "ok":
            return (st, "", None), None
        self.last["fresh"] = fresh

        if fresh and fresh_prefix:
            prompt = fresh_prefix + "\n\n" + prompt

        if model:
            self._select_model(model)

        if not fresh and url:
            self._hydrate_existing_snap(snap)

        pre_snap = self.snapshot()
        before = int(pre_snap.get("count") or 0)
        pre_html = pre_snap.get("html") or ""
        pre_txt = pre_snap.get("text") or ""
        before_url = pre_snap.get("url") or (getattr(self.page, "url", "") or "")
        box = self._first(INPUT, timeout=8000) or box
        if not box:
            return ("transient", "", None), None

        box.click(timeout=5000)
        for _idx in range(0, len(prompt), 4000):
            self.page.keyboard.insert_text(prompt[_idx : _idx + 4000])
            if _idx + 4000 < len(prompt):
                time.sleep(0.06)
        time.sleep(0.35)

        def _read_input_state():
            try:
                return self.page.evaluate(r"""([inpSels, respSels, stopSels, beforeCnt, beforeUrl]) => {
                  const vis = e => !!e && !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
                  let boxVal = "";
                  for (const s of inpSels) {
                    const clean = s.replace(/:visible/g, "").trim();
                    try {
                      for (const el of document.querySelectorAll(clean)) {
                        if (vis(el)) {
                          const v = ("value" in el && typeof el.value === "string") ? el.value : (el.innerText || "");
                          if ((v || "").trim().length >= boxVal.length) boxVal = (v || "").trim();
                        }
                      }
                    } catch (_) {}
                  }
                  let count = 0;
                  for (const s of respSels) {
                    try {
                      const n = document.querySelectorAll(s);
                      if (n.length) { count = n.length; break; }
                    } catch (_) {}
                  }
                  let stop = false;
                  for (const s of stopSels) {
                    try {
                      for (const e of document.querySelectorAll(s)) {
                        if (s.includes("data-complete") || vis(e)) { stop = true; break; }
                      }
                      if (stop) break;
                    } catch (_) {}
                  }
                  if (!stop && document.body && /AI Mode is thinking|正在思考/i.test(document.body.innerText || "")) stop = true;
                  return {
                    empty: !boxVal,
                    input_len: boxVal.length,
                    stop,
                    grew: count > (beforeCnt || 0),
                    url_changed: (location.href || "") !== (beforeUrl || ""),
                  };
                }""", [INPUT, RESP, STOP, before, before_url])
            except Exception:
                return {"empty": False, "input_len": 1, "stop": False, "grew": False, "url_changed": False}

        # Verify Send/Enter actually submitted rather than leaving a large prompt stuck in textarea.
        sent = False
        for attempt in range(3):
            sb = self._first(SEND, timeout=1800)
            if sb is not None and sb.is_enabled():
                try:
                    sb.click(timeout=4000)
                except Exception:
                    try:
                        self.page.evaluate("b => b.click()", sb)
                    except Exception:
                        self.page.keyboard.press("Enter")
            else:
                try:
                    box.focus()
                except Exception:
                    pass
                self.page.keyboard.press("Enter")
            t_v = time.monotonic()
            while time.monotonic() - t_v < 1.25:
                stt = _read_input_state()
                if stt.get("empty") or stt.get("stop") or stt.get("grew") or stt.get("url_changed"):
                    sent = True
                    break
                time.sleep(0.18)
            if sent:
                break
            time.sleep(0.25)

        if not sent:
            stt_fin = _read_input_state()
            if stt_fin.get("input_len", 0) > 0 and not stt_fin.get("stop") and not stt_fin.get("grew"):
                if self.log:
                    self.log.warning("google-web send unconfirmed after 3 attempts (input_len=%s)", stt_fin.get("input_len"))
                return ("transient", "", before_url or url), None

        return None, {
            "tab_key": tab_key,
            "prompt": prompt,
            "timeout": timeout,
            "before": before,
            "pre_html": pre_html,
            "pre_txt": pre_txt,
            "last_meta": dict(self.last),
            "url": url,
        }

    def _finalize_reply(self, state: dict, st: str, h: str, snap: dict):
        cur_url = (snap or {}).get("url") or ""
        conv = cur_url if ("udm=50" in cur_url and ("mstk=" in cur_url or "q=" in cur_url or "mtid=" in cur_url)) else None
        if st != "ok":
            return (st, "", conv)
        self._sync_rotated_google_to_vault("ask")
        md = html_to_md(h)
        if not (md or "").strip():
            return ("transient", "", conv)
        return ("ok", md, conv)

    def start_turn(self, prompt, url=None, timeout=180, fresh_prefix="", model=None, level=None, tab_key=None):
        """Start a non-blocking Google AI turn on `tab_key` and return (early_4tuple_or_None, turn_state)."""
        if tab_key:
            self._busy_tabs.add(tab_key)
        try:
            early, state = self._prepare_and_send(
                prompt, url=url, timeout=timeout, fresh_prefix=fresh_prefix,
                model=model, level=level, tab_key=tab_key,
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
            timeout=timeout, before=state["before"], prompt=state["prompt"],
            pre_html=state["pre_html"], pre_txt=state["pre_txt"],
        )
        state["poll_interval"] = 0.4
        return None, state

    def poll_turn(self, state: dict):
        """Run one non-blocking poll step for `state`; return None while generating, or 4-tuple on completion."""
        tab_key = state.get("tab_key")
        self._use_tab(tab_key)
        self.last = state["last_meta"]
        res = wait_done_step(self, state["wd"])
        if res is None:
            return None
        st, h, snap = res
        out = self._finalize_reply(state, st, h, snap)
        self.last = state["last_meta"]
        if tab_key:
            self._busy_tabs.discard(tab_key)
        return out[0], out[1], out[2], dict(state["last_meta"])

    def finish_turn(self, state: dict, abort: bool = False):
        if isinstance(state, dict):
            tab_key = state.get("tab_key")
            if abort and self.page is not None:
                try:
                    self._use_tab(tab_key)
                    if not self.page.is_closed():
                        sb_stop = self._first(STOP[:2], timeout=600)
                        if sb_stop is not None:
                            sb_stop.click(timeout=800)
                except Exception:
                    pass
            if tab_key:
                self._busy_tabs.discard(tab_key)

    def ask(self, prompt, url=None, timeout=180, fresh_prefix="", model=None, level=None, tab_key=None):
        early, state = self._prepare_and_send(
            prompt, url=url, timeout=timeout, fresh_prefix=fresh_prefix,
            model=model, level=level, tab_key=tab_key,
        )
        if early is not None:
            return early
        st, h, snap = wait_done(
            self, timeout=timeout, before=state["before"], prompt=state["prompt"],
            pre_html=state["pre_html"], pre_txt=state["pre_txt"],
        )
        return self._finalize_reply(state, st, h, snap)


ChatGPT = GoogleAI
Gemini = GoogleAI
