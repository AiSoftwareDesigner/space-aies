#!/usr/bin/env python3
"""Gemini 回复「图文」出站整形（管理员 2026-10-19，线程 1792376047.541039）。

问题：Gemini 网页端的图都是 ASCII 字符画/Mermaid 源码，原样进 Slack 只是一坨代码块；网页 DOM 里代码块的
语言标签（Plaintext / C++ / Mermaid）漏成单独一行；slack_format.normalize 把标题/加粗写成 mrkdwn 的 *x*，
而我们发的是 Block Kit markdown 块（标准 Markdown），*x* 在那里是斜体，列表项之间的空行又把每项拆成单独列表。

做法（与 Antigravity 用 bin/slack_image_upload.py 发真图一致）：
  1. strip_lang_labels：代码块前单独一行的语言标签删掉，并记成该代码块的语言（Mermaid 才认得出来）。
  2. segments：把 ```mermaid、ASCII 字符画、以及正文里的 ![alt](url) 真图切出来；前两者渲染成 PNG，
     真图下载后上传（无头 Chromium 子进程跑，不碰 relay 线程里的 sync Playwright），
     按原位置「文字 -> 图 -> 文字」顺序发到线程。favicon 引用不上传。
  3. to_md_block：normalize 之后再转回标准 Markdown（*x* -> **x**，<url|t> -> [t](url)，紧凑列表）。
渲染失败时退回原代码块，绝不丢内容。
"""
from __future__ import annotations

import json, os, re, subprocess, sys, tempfile, unicodedata

HERE = os.path.dirname(os.path.realpath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))  # bots/<name> -> project root
OUT_DIR = os.path.join(ROOT, "workspace", "attachments")

LANGS = ("plaintext|plain text|text|txt|c\\+\\+|cpp|c|h|python|py|bash|shell|sh|zsh|console|json|yaml|yml|toml|ini|"
         "mermaid|code|diff|markdown|md|sql|javascript|js|typescript|ts|go|golang|rust|java|kotlin|cmake|makefile|"
         "xml|html|css|lua|ruby|perl|php|swift|dockerfile|log|代码段|代码")
LABEL = re.compile(r"^\s*(" + LANGS + r")\s*$", re.I)
FENCE = re.compile(r"^\s*(```|~~~)\s*([\w+#.-]*)\s*$")


def strip_lang_labels(md: str) -> str:
    lines, out, i, fence = (md or "").split("\n"), [], 0, False
    while i < len(lines):
        l = lines[i]
        fm = FENCE.match(l)
        if fm:
            fence = not fence
            out.append(l); i += 1; continue
        if not fence and LABEL.match(l):
            j = i + 1
            while j < len(lines) and not lines[j].strip():
                j += 1
            if j < len(lines):
                fm2 = FENCE.match(lines[j])
                if fm2:
                    lang = fm2.group(2) or l.strip().lower().replace(" ", "")
                    lang = {"plaintext": "text", "c++": "cpp"}.get(lang, lang)
                    out.append(fm2.group(1) + lang)
                    fence = True
                    i = j + 1
                    continue
        out.append(l); i += 1
    return "\n".join(out)


_BOX = re.compile(r"(\+[-=+]{3,}|[-=]{3,}\+|[┌┐└┘├┤┬┴┼─│═║╔╗╚╝▼▲►◄→←↓↑]|-->|==>|-+>|<-+|^\s*\|--|^\s*[|│]\s|"
                  r"^\s*v\s*$|^\s*\^\s*$|\|\s*$)")
CODE_LANGS = {"cpp", "c", "h", "python", "py", "bash", "sh", "shell", "zsh", "json", "yaml", "yml", "toml", "ini",
              "diff", "sql", "javascript", "js", "typescript", "ts", "go", "rust", "java", "kotlin", "cmake",
              "makefile", "xml", "html", "css", "lua", "ruby", "perl", "php", "swift", "dockerfile", "console", "log"}


def is_ascii_art(lang: str, code: str) -> bool:
    if (lang or "").lower() in CODE_LANGS:
        return False
    rows = [r for r in code.split("\n") if r.strip()]
    if len(rows) < 4:
        return False
    hits = sum(1 for r in rows if _BOX.search(r))
    return hits >= 3 and hits / len(rows) >= 0.35



IMG_MD = re.compile(r"!\[([^\]]*)\]\((https?://[^)\s]+|data:image/[^)\s]+|/(?!/)[^)\s]+\.(?:png|jpe?g|gif|webp))\)", re.I)
ATTACH_MD = re.compile(r"📎\s*\[([^\]]+)\]\((/(?!/)[^)\s]+)\)")
_MEDIA_OR_ATTACH_MD = re.compile(
    r"!\[([^\]]*)\]\((https?://[^)\s]+|data:image/[^)\s]+|/(?!/)[^)\s]+\.(?:png|jpe?g|gif|webp))\)"
    r"|📎\s*\[([^\]]+)\]\((/(?!/)[^)\s]+)\)",
    re.I,
)
SKIP_IMG = re.compile(r"(?:/favicon|/favicons\b|google\.com/s2/favicons)", re.I)
MIN_IMAGE_BYTES = 4096  # drop favicons / 1x1 trackers after download


def _split_remote_images(text: str):
    """Split markdown images and local attachment markers out of a text block."""
    out, last = [], 0
    for m in _MEDIA_OR_ATTACH_MD.finditer(text or ""):
        if m.group(2) is not None:
            url = m.group(2)
            alt = (m.group(1) or "图").strip() or "图"
            if SKIP_IMG.search(url):
                continue  # keep original markdown in the surrounding text
            kind = "local" if url.startswith("/") else "remote"
        else:
            url = m.group(4)
            alt = (m.group(3) or os.path.basename(url) or "附件").strip()
            kind = "local_file"
        before = text[last:m.start()]
        if before.strip():
            out.append(("text", before))
        out.append((kind, url, alt))
        last = m.end()
    rest = text[last:]
    if rest.strip():
        out.append(("text", rest))
    return out


def segments(md: str):
    """[('text', str) | ('mermaid'|'ascii', code, caption) | ('remote', url, alt)] in order."""
    lines, segs, buf, i = (md or "").split("\n"), [], [], 0
    while i < len(lines):
        fm = FENCE.match(lines[i])
        if not fm:
            buf.append(lines[i]); i += 1; continue
        j = i + 1
        while j < len(lines) and not FENCE.match(lines[j]):
            j += 1
        code = "\n".join(lines[i + 1:j]).strip("\n")
        lang = (fm.group(2) or "").lower()
        kind = "mermaid" if lang == "mermaid" or re.match(
            r"^\s*(graph|flowchart|sequenceDiagram|classDiagram|stateDiagram|gantt|mindmap|timeline)\b", code) else (
            "ascii" if is_ascii_art(lang, code) else None)
        if kind:
            cap = caption_from(buf)
            if buf and "\n".join(buf).strip():
                segs.append(("text", "\n".join(buf)))
            buf = []
            segs.append((kind, code, cap))
        else:
            buf.extend(lines[i:j + 1])
        i = j + 1
    if "\n".join(buf).strip():
        segs.append(("text", "\n".join(buf)))
    expanded = []
    for seg in segs:
        if seg[0] != "text":
            expanded.append(seg)
            continue
        parts = _split_remote_images(seg[1])
        if parts:
            expanded.extend(parts)
        elif seg[1].strip():
            expanded.append(seg)
    return expanded

HEAD_LINE = re.compile(r"^\s*(?:#{1,6}\s+|\*{1,2})(.{2,60}?)\**\s*[:：]?\s*$")


def caption_from(buf):
    """最近的小标题（代码块里的不算），没有就用「示意图」。"""
    fence, last = False, ""
    for l in buf:
        if FENCE.match(l):
            fence = not fence; continue
        if not fence:
            m = HEAD_LINE.match(l)
            if m:
                last = re.sub(r"[*_`#]+|:[a-z0-9_+-]+:", "", m.group(1))
                last = "".join(c for c in last if unicodedata.category(c) not in ("So", "Cf", "Mn")).strip(" ：:")
    return last or "示意图"


# ---------- normalize 之后：mrkdwn -> 标准 Markdown（Block Kit markdown 块） ----------
INLINE_CODE = re.compile(r"(`+)(.+?)\1")
B1 = re.compile(r"(?<![*A-Za-z0-9])\*(?=[^\s*])([^*\n]+?)(?<=[^\s*])\*(?![*A-Za-z0-9])")
SLINK = re.compile(r"<((?:https?|file|mailto):[^|>\s]+)\|([^>]+)>")
LISTL = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")


def _punct(ch):
    return ch in "\x05\x06`" or unicodedata.category(ch)[0] in "PS"


def _bold(s):
    codes = []
    s = INLINE_CODE.sub(lambda m: codes.append(m.group(0)) or f"\x05{len(codes) - 1}\x06", s)
    s = B1.sub(lambda m: "\x01" + m.group(1) + "\x02", s)
    out = []
    for k, ch in enumerate(s):   # CommonMark 边界：** 内侧是标点、外侧是汉字时补一个空格
        if ch == "\x01" and k + 1 < len(s) and _punct(s[k + 1]) and k > 0 and not s[k - 1].isspace() \
                and not _punct(s[k - 1]):
            out.append(" ")
        out.append(ch)
        if ch == "\x02" and k > 0 and _punct(s[k - 1]) and k + 1 < len(s) and not s[k + 1].isspace() \
                and not _punct(s[k + 1]):
            out.append(" ")
    s = "".join(out).replace("\x01", "**").replace("\x02", "**")
    s = SLINK.sub(lambda m: f"[{m.group(2)}]({m.group(1)})", s)
    return re.sub(r"\x05(\d+)\x06", lambda m: codes[int(m.group(1))], s)


def to_md_block(text: str) -> str:
    lines, out, fence = (text or "").split("\n"), [], False
    for l in lines:
        if FENCE.match(l):
            fence = not fence; out.append(l); continue
        if fence:
            out.append(l); continue
        if LISTL.match(l) and len(out) >= 2 and not out[-1].strip() and LISTL.match(out[-2]):
            out.pop()   # 列表项之间的空行会把每项拆成独立列表（间距大、编号断），收紧
        out.append(_bold(l))
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip("\n")


# ---------- 渲染（子进程） ----------
HTML = """<!DOCTYPE html><html><head><meta charset="utf-8">{head}<style>
body{{margin:0;padding:20px;background:#fff;display:inline-block;
font-family:"Noto Sans CJK SC","Noto Sans CJK TC","Noto Sans",sans-serif}}
#c{{display:inline-block;background:#fff;padding:18px 22px;border:1px solid #d0d7de;border-radius:10px;
box-shadow:0 1px 3px rgba(0,0,0,.06)}}
pre.a{{margin:0;font:15px/1.45 "Noto Sans Mono CJK SC","Noto Sans Mono CJK TC","DejaVu Sans Mono",monospace;color:#1f2328}}
.cap{{font:600 15px "Noto Sans CJK SC",sans-serif;color:#57606a;margin:0 0 10px}}
</style></head><body><div id="c">{body}</div>{tail}</body></html>"""


def _local_mermaid_path():
    for p in (os.path.join(os.path.dirname(os.path.abspath(__file__)), "bin", "mermaid.min.js"), os.path.join(ROOT, "bin", "mermaid.min.js"), "/usr/share/javascript/mermaid/mermaid.min.js"):
        if os.path.exists(p):
            return p
    return None


def _mermaid_js():
    p = _local_mermaid_path()
    if p:
        return ""
    return '<script src="https://cdn.jsdelivr.net/npm/mermaid@10/dist/mermaid.min.js"></script>'


def _quote_mermaid_labels(src_code: str) -> str:
    # Quote unquoted [...] node labels that contain Mermaid-special punctuation (e.g. ->, (), :, ;)
    def _repl_sq(m):
        prefix, inner = m.group(1), m.group(2)
        if not inner or inner.startswith(("'", "\"", "[")):
            return m.group(0)
        if any(ch in inner for ch in ("->", "=>", "::", "(", ")", "&", ";", "<", ">", ":")):
            safe = inner.replace("\"", "'")
            return f'{prefix}["{safe}"]'
        return m.group(0)
    return re.sub(r"(\b[A-Za-z0-9_]+)\[([^\[\]\n]+)\]", _repl_sq, src_code)


def _render_main(kind, src, dst, caption):
    import html as H
    from playwright.sync_api import sync_playwright
    code = open(src, encoding="utf-8").read()
    cap = f'<div class="cap">{H.escape(caption)}</div>' if caption else ""
    local_mmd = _local_mermaid_path() if kind == "mermaid" else None

    def _build_html(mmd_code: str) -> str:
        if kind == "mermaid":
            head = "" if local_mmd else '<script src="https://cdn.jsdelivr.net/npm/mermaid@10/dist/mermaid.min.js"></script>'
            return HTML.format(head=head, body=cap + f'<pre class="mermaid">{H.escape(mmd_code)}</pre>', tail="")
        return HTML.format(head="", body=cap + f'<pre class="a">{H.escape(mmd_code)}</pre>',
                           tail='<script>document.body.dataset.ok=1</script>')

    chrome_bin = None
    for cand in (
        os.environ.get("CHROME_BIN"),
        os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"),
        "/opt/google/chrome/chrome",
        "/usr/bin/google-chrome",
        "/usr/bin/chromium",
        "/usr/bin/chromium-browser",
    ):
        if cand and os.path.exists(cand):
            chrome_bin = cand
            break

    proxy = os.environ.get("GEMINIWEB_PROXY") or os.environ.get("HTTPS_PROXY")
    launch_kw = {
        "headless": True,
        "args": ["--no-sandbox", "--disable-gpu", "--disable-dev-shm-usage"],
    }
    if chrome_bin:
        launch_kw["executable_path"] = chrome_bin
    if proxy:
        launch_kw["proxy"] = {"server": proxy}

    with sync_playwright() as p:
        b = p.chromium.launch(**launch_kw)
        pg = b.new_page(device_scale_factor=2, viewport={"width": 1600, "height": 900})

        def _try_render(mmd_code: str) -> str:
            pg.set_content(_build_html(mmd_code), wait_until="load", timeout=30000)
            if kind == "mermaid":
                if local_mmd:
                    pg.add_script_tag(path=local_mmd)
                res = pg.evaluate("""async () => {
                    try {
                        mermaid.initialize({startOnLoad:false, theme:"default",
                            flowchart:{useMaxWidth:false, htmlLabels:true},
                            sequence:{useMaxWidth:false}});
                        await mermaid.run();
                        return {ok: !!document.querySelector("#c svg"), err: ""};
                    } catch (e) {
                        return {ok: false, err: String(e)};
                    }
                }""")
                return "" if (res or {}).get("ok") else ((res or {}).get("err") or "no_svg")
            pg.wait_for_function("document.body.dataset.ok || document.body.dataset.err", timeout=30000)
            return pg.evaluate("document.body.dataset.err || ''")

        err = _try_render(code)
        if err and kind == "mermaid":
            fixed = _quote_mermaid_labels(code)
            if fixed != code:
                err = _try_render(fixed)
        if err or (kind == "mermaid" and not pg.locator("#c svg").count()):
            b.close(); print("render error:", err, file=sys.stderr); return 3
        pg.locator("#c").screenshot(path=dst)
        b.close()
    return 0


def render(kind, code, caption="", timeout=60):
    """-> png path or None."""
    os.makedirs(OUT_DIR, exist_ok=True)
    fd, src = tempfile.mkstemp(suffix=".txt", dir=OUT_DIR); os.close(fd)
    open(src, "w", encoding="utf-8").write(code)
    dst = src[:-4] + ".png"
    try:
        r = subprocess.run([sys.executable, os.path.abspath(__file__), "render", kind, src, dst, caption or ""],
                           capture_output=True, text=True, timeout=timeout)
        return dst if r.returncode == 0 and os.path.exists(dst) and os.path.getsize(dst) > 0 else None
    except Exception:
        return None
    finally:
        try: os.remove(src)
        except OSError: pass



def download_remote(url: str, timeout: int = 60):
    """Download a remote/data image to OUT_DIR. Returns path or None. Skips tiny files."""
    import base64, hashlib, mimetypes, urllib.request
    os.makedirs(OUT_DIR, exist_ok=True)
    try:
        if url.startswith("data:image"):
            header, _, b64 = url.partition(",")
            if not b64:
                return None
            raw = base64.b64decode(b64)
            ext = ".png"
            if "jpeg" in header or "jpg" in header:
                ext = ".jpg"
            elif "webp" in header:
                ext = ".webp"
            elif "gif" in header:
                ext = ".gif"
        else:
            proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy") or "http://127.0.0.1:7890"
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 AI-Group-Chat/1.0"})
            with opener.open(req, timeout=timeout) as resp:
                raw = resp.read()
                ctype = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if ctype.startswith("image/"):
                ext = mimetypes.guess_extension(ctype) or ".img"
                if ext == ".jpe":
                    ext = ".jpg"
            else:
                # still accept if body looks like an image and is large enough
                ext = ".img"
        if not raw or len(raw) < MIN_IMAGE_BYTES:
            return None
        name = hashlib.sha1(raw).hexdigest()[:16] + (ext if ext.startswith(".") else "." + ext)
        dst = os.path.join(OUT_DIR, name)
        with open(dst, "wb") as f:
            f.write(raw)
        return dst
    except Exception as e:
        print(f"download_remote failed: {type(e).__name__}: {e}", file=sys.stderr)
        return None



def upload(token, channel, thread_ts, path, title=""):
    sys.path.insert(0, os.path.join(ROOT, "bin"))
    import slack_image_upload as U
    return U.upload_image_to_slack(token, channel, thread_ts, path, title=title)


if __name__ == "__main__" and len(sys.argv) >= 6 and sys.argv[1] == "render":
    sys.exit(_render_main(sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5]))
