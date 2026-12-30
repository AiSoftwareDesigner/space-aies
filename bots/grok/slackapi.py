"""Minimal Slack Web API helper (stdlib only; honors HTTPS_PROXY env)."""
import json, os, urllib.request, urllib.parse

DIR = os.path.dirname(os.path.abspath(__file__))
PROXY = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy") or "http://127.0.0.1:7890"
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({"http": PROXY, "https": PROXY}))

def read_secret(name):
    p = os.path.join(DIR, name)
    try:
        with open(p) as f:
            v = f.read().strip()
        return v or None
    except FileNotFoundError:
        return None

def call(method, token, params=None, form=False, timeout=30):
    url = "https://slack.com/api/" + method
    headers = {"Authorization": "Bearer " + token}
    if form:
        data = urllib.parse.urlencode(params or {}).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    else:
        data = json.dumps(params or {}).encode()
        headers["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    with _opener.open(req, timeout=timeout) as r:
        return json.loads(r.read().decode())

def post_json(url, payload, headers, timeout=30):
    h = {"Content-Type": "application/json"}
    h.update(headers)
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers=h, method="POST")
    with _opener.open(req, timeout=timeout) as r:
        return r.status, r.read(500).decode(errors="replace")


# ---------- multiple Slack apps ----------
# main  -> grokbot/grokbot-{app,bot}.token (as before), webhook grokbot/webhook.json
# other -> grokbot/apps/<name>/{app,bot}.token, webhook apps/<name>/webhook.json if present else the shared one
import re as _re


def app_dir(name="main"):
    if not _re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,30}", name or ""):
        raise ValueError("bad app name: %r" % name)
    return DIR if name == "main" else os.path.join(DIR, "apps", name)


def app_token(name, kind):
    """kind = 'app' | 'bot'."""
    if name == "main":
        return read_secret("grokbot-%s.token" % kind) or read_secret(os.path.join("apps", "main", kind + ".token"))
    return read_secret(os.path.join("apps", name, kind + ".token"))


def app_webhook(name):
    own = os.path.join(app_dir(name), "webhook.json")
    return own if name != "main" and os.path.exists(own) else os.path.join(DIR, "webhook.json")
