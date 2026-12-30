#!/usr/bin/env python3
"""列出 grokbot / gemini 各 Slack app 是否已有 files:read（语音下载用）。没有的会回退借 Antigravity 的 token。"""
import json, os, urllib.request
BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APPS = [("grokbot-think16", "grokbot/grokbot-bot.token", "A0C90CYCJCX"), ("grokbot-pro1", "grokbot/apps/pro1/bot.token", "A0C9KTL722Z"),
        ("grokbot-pro2", "grokbot/apps/pro2/bot.token", "A0C9P9AU1BQ"), ("grokbot-pro3", "grokbot/apps/pro3/bot.token", "A0C99TBFSLX"),
        ("gemini-web1", "geminiweb/apps/gemini-web1/bot.token", "A0CAKUH52PJ")]
for name, f, app in APPS:
    t = open(os.path.join(BASE, f)).read().strip()
    with urllib.request.urlopen(urllib.request.Request("https://slack.com/api/auth.test", headers={"Authorization": "Bearer " + t}), timeout=15) as r:
        ok = "files:read" in (r.headers.get("x-oauth-scopes") or "")
    print(("✅" if ok else "❌"), name, "" if ok else f"https://api.slack.com/apps/{app}/oauth")
