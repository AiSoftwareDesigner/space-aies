"""Minimal Slack Web API helper (stdlib only; honors HTTPS_PROXY env).

2026-11-01 加固：本机到 Slack 的 TLS 偶发 UNEXPECTED_EOF（专线抖动），旧实现 3 次重试
一口气打完就会把已经生成好的回复整条丢掉（relay 里 `job crashed`）。现在：
- 指数退避 + 抖动，最多 6 次；
- 代理打满仍失败时，最后一次改走直连（直连偶尔可用，作为兜底）；
- 全部失败才抛异常，让上层（relay）记日志/重发。
"""
import json, os, random, time, urllib.request, urllib.parse

DIR = os.path.dirname(os.path.abspath(__file__))
PROXY = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy") or "http://127.0.0.1:7890"

def _make_opener(use_proxy: bool):
    if use_proxy and PROXY:
        return urllib.request.build_opener(urllib.request.ProxyHandler({"http": PROXY, "https": PROXY}))
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))

_opener = _make_opener(True)
_direct_opener = None

def read_secret(name):
    p = os.path.join(DIR, name)
    try:
        with open(p) as f:
            v = f.read().strip()
        return v or None
    except FileNotFoundError:
        return None

def call(method, token, params=None, form=True, timeout=30, attempts=6):
    """Slack Web API 调用。

    2026-11-02: 统一改走 form-encoded。之前默认 JSON body 时：
    - `conversations.replies` 直接返回 invalid_arguments（Slack 对 JSON body 的 ts/channel 解析失败），
      导致 relay 拿不到消息串历史上下文；
    - 部分方法（pins/history 上限）行为也不一致。
    Slack 官方全部方法都支持 form-encoded，这里默认 form=True（参数里的 dict/list 会自动 json.dumps）。
    """
    url = "https://slack.com/api/" + method
    headers = {"Authorization": "Bearer " + token}
    payload = {}
    for k, v in (params or {}).items():
        if v is None:
            continue
        payload[k] = json.dumps(v) if isinstance(v, (dict, list, tuple)) else (
            ("true" if v else "false") if isinstance(v, bool) else v)
    data = urllib.parse.urlencode(payload).encode()
    headers["Content-Type"] = "application/x-www-form-urlencoded"
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    global _direct_opener
    last = None
    for attempt in range(max(1, attempts)):
        use_direct = attempt == attempts - 1   # 最后一次换直连兜底
        opener = _opener
        if use_direct:
            if _direct_opener is None:
                _direct_opener = _make_opener(False)
            opener = _direct_opener
        try:
            with opener.open(req, timeout=timeout) as r:
                return json.loads(r.read().decode())
        except Exception as e:
            last = e
            if attempt >= attempts - 1:
                break
            delay = min(6.0, 0.8 * (2 ** attempt)) + random.uniform(0, 0.4)
            time.sleep(delay)
    raise last

def post_json(url, payload, headers, timeout=30):
    h = {"Content-Type": "application/json"}
    h.update(headers)
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers=h, method="POST")
    with _opener.open(req, timeout=timeout) as r:
        return r.status, r.read(500).decode(errors="replace")


import re as _re


def app_token(name, kind):
    """apps/<name>/{app,bot}.token (kind = app | bot)."""
    if not _re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,30}", name or ""):
        raise ValueError("bad app name")
    return read_secret(os.path.join("apps", name, kind + ".token"))

