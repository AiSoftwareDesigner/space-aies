#!/usr/bin/env python3
"""Slack Image Upload & Mermaid Renderer.

Renders Mermaid code into crisp PNG images via headless Chromium (Playwright)
and uploads them to Slack threads as native image cards via Slack external upload API
(files.getUploadURLExternal -> PUT -> files.completeUploadExternal).
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import sys
import tempfile
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ATTACHMENTS_DIR = ROOT / "workspace" / "attachments"
ATTACHMENTS_DIR.mkdir(parents=True, exist_ok=True)


def get_bot_token(bot_name: str = "agy") -> str:
    """Read bot token from root directory."""
    token_file = ROOT / f"{bot_name}-bot.token"
    if token_file.exists():
        return token_file.read_text(encoding="utf-8").strip()
    # Fallback to agy-bot.token
    agy_tok = ROOT / "agy-bot.token"
    if agy_tok.exists():
        return agy_tok.read_text(encoding="utf-8").strip()
    return ""


def render_mermaid_to_png(mermaid_code: str, output_path: str | Path | None = None) -> str:
    """Render Mermaid syntax string to a PNG file using headless Chromium."""
    from playwright.sync_api import sync_playwright

    if not output_path:
        tmp = tempfile.NamedTemporaryFile(suffix=".png", dir=str(ATTACHMENTS_DIR), delete=False)
        output_path = tmp.name
        tmp.close()

    output_path = str(output_path)

    _lm = next((m for m in ('/home/ubuntu/ai-group-chat/bots/gemini-web/bin/mermaid.min.js', '/home/ubuntu/ai-group-chat/bots/chatgpt-web/bin/mermaid.min.js') if os.path.exists(m)), None)
    _mmd_head = '' if _lm else '<script src="https://cdn.jsdelivr.net/npm/mermaid@10/dist/mermaid.min.js"></script>'
    html_content = f"""<!DOCTYPE html>
<html>
<head>
    <meta charset="utf-8">
    {_mmd_head}
    <style>
        body {{
            background-color: #ffffff;
            margin: 0;
            padding: 24px;
            font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
            display: inline-block;
        }}
        #container {{
            display: inline-block;
            background: #ffffff;
            padding: 16px;
            border-radius: 8px;
            border: 1px solid #d0d7de;
            box-shadow: 0 1px 3px rgba(0,0,0,0.06);
        }}
    </style>
</head>
<body>
    <div id="container">
        <pre class="mermaid">
{mermaid_code}
        </pre>
    </div>
    <script>
        mermaid.initialize({{
            startOnLoad: true,
            theme: "default",
            flowchart: {{ useMaxWidth: false, htmlLabels: true }}
        }});
    </script>
</body>
</html>"""

    chrome_bin = next((c for c in (os.environ.get('CHROME_BIN'), '/opt/google/chrome/chrome', '/usr/bin/chromium') if c and os.path.exists(c)), None)
    kw = {'headless': True, 'args': ['--no-sandbox', '--disable-gpu', '--disable-dev-shm-usage']}
    if chrome_bin:
        kw['executable_path'] = chrome_bin
    with sync_playwright() as p:
        browser = p.chromium.launch(**kw)
        # device_scale_factor=2 produces retina crisp text in Slack
        page = browser.new_page(device_scale_factor=2)
        page.set_content(html_content, wait_until="load")
        if _lm:
            page.add_script_tag(path=_lm)
            page.evaluate("async () => { mermaid.initialize({startOnLoad:false,theme:'default',flowchart:{useMaxWidth:false,htmlLabels:true}}); await mermaid.run(); }")
        container = page.locator("#container")
        container.screenshot(path=output_path)
        browser.close()

    return output_path


def _urlopen_routes(req_factory, timeout: int = 30):
    """Open URL trying configured/local proxy first, then direct fallback."""
    proxies: list[str] = []
    for key in ("https_proxy", "HTTPS_PROXY", "http_proxy", "HTTP_PROXY"):
        val = os.environ.get(key) or ""
        if val and val not in proxies:
            proxies.append(val)
    if "http://127.0.0.1:7890" not in proxies:
        proxies.append("http://127.0.0.1:7890")
    proxies.append("")
    last_exc: Exception | None = None
    for proxy in proxies:
        try:
            handler = urllib.request.ProxyHandler({"http": proxy, "https": proxy}) if proxy else urllib.request.ProxyHandler({})
            opener = urllib.request.build_opener(handler)
            return opener.open(req_factory(), timeout=timeout)
        except Exception as exc:
            last_exc = exc
            continue
    raise last_exc or RuntimeError("urlopen failed")


def upload_image_to_slack(
    token: str,
    channel: str,
    thread_ts: str,
    file_path: str | Path,
    title: str = "",
    comment: str = "",
) -> dict:
    """Upload image or document file to Slack thread using files.getUploadURLExternal API."""
    path = Path(file_path)
    if not path.exists():
        return {"ok": False, "error": f"file not found: {file_path}"}

    file_size = path.stat().st_size
    if file_size <= 0:
        return {"ok": False, "error": f"file empty: {file_path}"}
    filename = path.name

    # Step 1: get upload URL
    params = urllib.parse.urlencode({"filename": filename, "length": file_size}).encode("utf-8")
    with _urlopen_routes(
        lambda: urllib.request.Request(
            "https://slack.com/api/files.getUploadURLExternal",
            data=params,
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/x-www-form-urlencoded"},
        )
    ) as resp:
        res1 = json.loads(resp.read().decode("utf-8"))

    if not res1.get("ok"):
        return res1

    upload_url = res1["upload_url"]
    file_id = res1["file_id"]

    # Step 2: POST/PUT file binary
    data_bytes = path.read_bytes()
    with _urlopen_routes(
        lambda: urllib.request.Request(
            upload_url,
            data=data_bytes,
            headers={"Content-Type": "application/octet-stream"},
        ),
        timeout=60,
    ) as resp2:
        if resp2.status not in (200, 204):
            return {"ok": False, "error": f"binary upload failed with status {resp2.status}"}

    # Step 3: complete upload
    complete_payload = {
        "files": [{"id": file_id, "title": title or filename}],
        "channel_id": channel,
        "thread_ts": thread_ts,
    }
    if comment:
        complete_payload["initial_comment"] = comment

    with _urlopen_routes(
        lambda: urllib.request.Request(
            "https://slack.com/api/files.completeUploadExternal",
            data=json.dumps(complete_payload).encode("utf-8"),
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=utf-8"},
        )
    ) as resp3:
        res3 = json.loads(resp3.read().decode("utf-8"))

    return res3


upload_file_to_slack = upload_image_to_slack



IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp"}
_MAX_IMAGES = 4
_MAX_BYTES = 20 * 1024 * 1024
_IMG_MD = re.compile(
    r"!\[([^\]]*)\]\((https?://[^)\s]+|data:image/[^)\s]+|/(?!/)[^)\s]+\.(?:png|jpe?g|gif|webp))\)",
    re.I,
)
_BARE_IMG = re.compile(
    r"(?<![\w/`])(/(?:[\w.+@-]+/)+[\w.+@-]+\.(?:png|jpe?g|gif|webp))(?![\w/])",
    re.I,
)


def _fence_mask(text: str) -> str:
    """Same length as text, with fenced code replaced by spaces so image scans skip it."""
    lines, fenced, out = text.split("\n"), False, []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            fenced = not fenced
            out.append(" " * len(line))
            continue
        out.append(" " * len(line) if fenced else line)
    return "\n".join(out)


def _is_image_magic(raw: bytes) -> bool:
    return (
        raw.startswith(b"\x89PNG\r\n\x1a\n")
        or raw.startswith(b"\xff\xd8\xff")
        or raw.startswith((b"GIF87a", b"GIF89a"))
        or (raw.startswith(b"RIFF") and raw[8:12] == b"WEBP")
    )


def _ext_for(raw: bytes, header: str = "") -> str:
    h = header.lower()
    if "jpeg" in h or "jpg" in h or raw.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if "gif" in h or raw.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    if "webp" in h or (raw.startswith(b"RIFF") and len(raw) >= 12 and raw[8:12] == b"WEBP"):
        return ".webp"
    return ".png"


def _local_image(path: str) -> Path | None:
    if not path.startswith(("/tmp/", "/home/", "/vhost/", "/opt/")) or ".." in path:
        return None
    if Path(path).suffix.lower() not in IMAGE_EXTS:
        return None
    p = Path(path)
    try:
        if not p.is_file():
            return None
        size = p.stat().st_size
    except OSError:
        return None
    if size < 32 or size > _MAX_BYTES:
        return None
    return p


def _save_bytes(raw: bytes, ext: str) -> Path | None:
    if not raw or len(raw) < 32 or len(raw) > _MAX_BYTES:
        return None
    if not _is_image_magic(raw):
        return None
    name = hashlib.sha1(raw).hexdigest()[:16] + ext
    dest = ATTACHMENTS_DIR / name
    if not dest.exists():
        dest.write_bytes(raw)
    return dest


def _download_http(url: str) -> bytes | None:
    if re.search(r"favicon", url, re.I):
        return None
    proxies: list[str] = []
    for key in ("https_proxy", "HTTPS_PROXY", "http_proxy", "HTTP_PROXY"):
        val = os.environ.get(key) or ""
        if val and val not in proxies:
            proxies.append(val)
    if "http://127.0.0.1:7890" not in proxies:
        proxies.append("http://127.0.0.1:7890")
    proxies.append("")
    for proxy in proxies:
        try:
            handler = urllib.request.ProxyHandler({"http": proxy, "https": proxy}) if proxy else urllib.request.ProxyHandler({})
            opener = urllib.request.build_opener(handler)
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 AI-Group-Chat/1.0"})
            with opener.open(req, timeout=30) as resp:
                raw = resp.read(_MAX_BYTES + 1)
                ctype = (resp.headers.get("Content-Type") or "").lower()
            if len(raw) < 4096 or len(raw) > _MAX_BYTES:
                continue
            if "image/" not in ctype and not _is_image_magic(raw):
                continue
            return raw
        except Exception:
            continue
    return None


def _materialize(target: str) -> Path | None:
    if target.startswith("data:image"):
        header, _, b64 = target.partition(",")
        if not b64:
            return None
        try:
            raw = base64.b64decode(b64)
        except Exception:
            return None
        return _save_bytes(raw, _ext_for(raw, header))
    if target.startswith("/"):
        return _local_image(target)
    if target.startswith(("http://", "https://")):
        raw = _download_http(target)
        if not raw:
            return None
        return _save_bytes(raw, _ext_for(raw))
    return None


def image_block_markdown(block: dict) -> str:
    """Turn an image content block into markdown the uploader understands."""
    alt = str(block.get("alt") or block.get("title") or "图").replace("]", "").strip() or "图"
    source = block.get("source") if isinstance(block.get("source"), dict) else {}
    data = block.get("data") or source.get("data") or ""
    mime = str(block.get("mimeType") or block.get("mime_type") or source.get("media_type") or "")
    if isinstance(data, str) and len(data) > 80:
        path = _materialize(f"data:{mime or 'image/png'};base64,{data}" if not str(data).startswith("data:") else data)
        # data may already be raw base64, not a data URL
        if path is None and not str(data).startswith("data:"):
            try:
                raw = base64.b64decode(data)
            except Exception:
                raw = b""
            path = _save_bytes(raw, _ext_for(raw, mime))
        if path is not None:
            return f"![{alt}]({path})"
    url = ""
    image_url = block.get("image_url")
    if isinstance(image_url, dict):
        url = str(image_url.get("url") or "")
    elif isinstance(image_url, str):
        url = image_url
    url = url or str(block.get("url") or block.get("uri") or source.get("url") or block.get("path") or "")
    if url.startswith("file://"):
        url = url[7:]
    if url.startswith(("http://", "https://", "/", "data:image")):
        return f"![{alt}]({url})"
    return ""


def content_to_text(value) -> str:
    """Text of a model content value, keeping image blocks as markdown."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "\n".join(part for part in (content_to_text(item) for item in value) if part)
    if isinstance(value, dict):
        kind = str(value.get("type") or "").lower()
        if kind in ("image", "image_url", "input_image", "output_image"):
            return image_block_markdown(value)
        if value.get("text"):
            return str(value.get("text") or "")
        nested = value.get("content")
        if nested is not None and nested is not value:
            return content_to_text(nested)
    return ""


def deliver_reply_images(text: str, token: str, channel: str, thread_ts: str, log=None) -> str:
    """Upload markdown / local images into the Slack thread. Leave the original mark if upload fails."""
    if not text or not token or not channel or not thread_ts:
        return text
    masked = _fence_mask(text)
    spans: list[tuple[int, int, str, str]] = []
    for match in _IMG_MD.finditer(masked):
        alt = (match.group(1) or "图").strip() or "图"
        spans.append((match.start(), match.end(), alt, match.group(2)))
    occupied = [(a, b) for a, b, *_ in spans]
    for match in _BARE_IMG.finditer(masked):
        a, b = match.span()
        if any(not (b <= x or a >= y) for x, y in occupied):
            continue
        spans.append((a, b, Path(match.group(1)).name, match.group(1)))
    if not spans:
        return text
    spans.sort(key=lambda item: item[0])
    replacements: list[tuple[int, int, str]] = []
    uploaded = 0
    seen: set[str] = set()
    for start, end, alt, target in spans:
        if uploaded >= _MAX_IMAGES:
            break
        path = _materialize(target)
        if path is None:
            if log:
                log(f"image left in text (not uploaded): {target[:180]}")
            continue
        key = str(path.resolve())
        if key in seen:
            replacements.append((start, end, f"（图：{alt}）"))
            continue
        result = upload_image_to_slack(token, channel, thread_ts, path, title=alt[:120])
        if not result.get("ok"):
            if log:
                log(f"image upload failed: {result.get('error')} {target[:180]}")
            continue
        seen.add(key)
        replacements.append((start, end, f"（图：{alt}）"))
        uploaded += 1
        if log:
            log(f"image uploaded {path.name} -> {channel} {thread_ts}")
    if not replacements:
        return text
    out = text
    for start, end, label in reversed(replacements):
        out = out[:start] + label + out[end:]
    return out


_VHOST_WORKSPACE_ROOT = Path(os.environ.get("OPENAB_VHOST_WORKSPACE", "/vhost/workspace"))
_REPORT_FILE_RE = re.compile(
    r"(?:file://)?("
    r"/vhost/workspace/[^\s`'\"><()|]+\.(?:md|html|htm|pdf|csv|txt)"
    r"|/home/ubuntu/ai-group-chat/(?:workspace|threads/artifacts)/[^\s`'\"><()|]+\.(?:md|html|htm|pdf|csv|txt)"
    r"|(?:workspace|threads/artifacts)/[^\s`'\"><()|]+\.(?:md|html|htm|pdf|csv|txt)"
    r")",
    re.I,
)
_SKIP_REPORT_NAMES = re.compile(r"^(?:THREAD_\d+_MEMORY\.md|PROGRESS_.*\.json)$", re.I)


def _resolve_deliverable(rel_path: str) -> Path | None:
    if not rel_path or ".." in rel_path:
        return None
    allowed_roots = [ROOT.resolve()]
    if _VHOST_WORKSPACE_ROOT.exists():
        allowed_roots.append(_VHOST_WORKSPACE_ROOT.resolve())
    candidates: list[Path] = []
    if rel_path.startswith("/vhost/workspace/"):
        sub = rel_path[len("/vhost/workspace/"):].lstrip("/")
        candidates.append(_VHOST_WORKSPACE_ROOT / sub)
    elif rel_path.startswith("/home/ubuntu/ai-group-chat/"):
        sub = rel_path[len("/home/ubuntu/ai-group-chat/"):].lstrip("/")
        candidates.append(ROOT / sub)
    else:
        sub = rel_path.lstrip("/")
        candidates.append(ROOT / sub)
        candidates.append(_VHOST_WORKSPACE_ROOT / sub)
    p: Path | None = None
    for cand in candidates:
        resolved = cand.resolve()
        if any(_is_under(resolved, root) for root in allowed_roots):
            if resolved.is_file():
                p = resolved
                break
    if p is None or _SKIP_REPORT_NAMES.match(p.name):
        return None
    try:
        sz = p.stat().st_size
    except OSError:
        return None
    if sz <= 0 or sz > _MAX_BYTES:
        return None
    return p


def _is_under(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def deliver_reply_files(
    text: str,
    token: str,
    channel: str,
    thread_ts: str,
    log=None,
    fallback_token: str = "",
    skip_paths: set[str] | None = None,
) -> str:
    """Auto-upload workspace deliverable files (.md/.html/.pdf/.csv/.txt) referenced in text."""
    if not text or not (token or fallback_token) or not channel or not thread_ts:
        return text
    masked = _fence_mask(text)
    candidates: list[tuple[str, Path]] = []
    seen: set[str] = {os.path.realpath(x) for x in (skip_paths or ()) if x}
    for match in _REPORT_FILE_RE.finditer(masked):
        rel = match.group(1)
        p = _resolve_deliverable(rel)
        if p is None:
            continue
        key = os.path.realpath(str(p))
        if key in seen:
            continue
        seen.add(key)
        candidates.append((rel, p))
        if len(candidates) >= _MAX_IMAGES:
            break
    if not candidates:
        return text
    # Skip auto-upload if reply already includes a Slack file permalink for that file
    existing_links = set(re.findall(r"https://[^\s|>]+\.slack\.com/files/[^\s|>]+", text))
    uploaded_lines: list[str] = []
    tokens = [t for t in (token, fallback_token) if t]
    for rel, path in candidates:
        if any(path.name.lower() in ln.lower() for ln in existing_links):
            continue
        res: dict = {}
        for tok in tokens:
            try:
                res = upload_file_to_slack(tok, channel, thread_ts, path, title=path.name)
            except Exception as exc:
                res = {"ok": False, "error": str(exc)}
            if res.get("ok"):
                break
            if log:
                log(f"file upload failed ({path.name}): {res.get('error')}")
        if not res.get("ok"):
            continue
        files = res.get("files") or []
        permalink = str((files[0] if files and isinstance(files[0], dict) else {}).get("permalink") or "")
        if log:
            log(f"file uploaded {path.name} -> {channel} {thread_ts} {permalink}")
        if permalink:
            uploaded_lines.append(f"- <{permalink}|{path.name}>（原路径：`{rel}`）")
        else:
            uploaded_lines.append(f"- 已上传 Slack 附件：`{path.name}`（原路径：`{rel}`）")
    if not uploaded_lines:
        return text
    return text.rstrip() + "\n\n📎 *Slack 附件（可直接点开查看/下载）：*\n" + "\n".join(uploaded_lines)



def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--thread-ts", required=True, help="Slack thread timestamp")
    parser.add_argument("--channel", default="C0EXAMPLE004", help="Slack channel ID")
    parser.add_argument("--bot", default="agy", help="Bot token name (agy, cursor, etc.)")
    parser.add_argument("--file", help="Path to existing image file to upload")
    parser.add_argument("--mermaid", help="Mermaid diagram code string to render and upload")
    parser.add_argument("--mermaid-file", help="Path to file containing Mermaid code")
    parser.add_argument("--title", default="", help="Image title in Slack")
    parser.add_argument("--comment", default="", help="Initial comment accompanying image")
    args = parser.parse_args(argv)

    token = get_bot_token(args.bot)
    if not token:
        print("error: bot token not found", file=sys.stderr)
        return 1

    img_path = args.file
    if args.mermaid or args.mermaid_file:
        code = args.mermaid or Path(args.mermaid_file).read_text(encoding="utf-8")
        out_name = ATTACHMENTS_DIR / f"{args.thread_ts}_diagram.png"
        print(f"Rendering Mermaid to {out_name}...")
        img_path = render_mermaid_to_png(code, out_name)

    if not img_path:
        print("error: neither --file nor --mermaid provided", file=sys.stderr)
        return 2

    print(f"Uploading {img_path} to Slack channel {args.channel} thread {args.thread_ts}...")
    res = upload_image_to_slack(
        token=token,
        channel=args.channel,
        thread_ts=args.thread_ts,
        file_path=img_path,
        title=args.title,
        comment=args.comment,
    )
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
