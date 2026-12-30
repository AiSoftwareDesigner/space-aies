#!/usr/bin/env python3
"""读取一批 Chrome profile 里「当前登录的 Google 账号」，用于跨机同步后的账号映射。

原理：带会话 cookie 打开 accounts.google.com/ListAccounts?json=standard，Google 会返回
当前浏览器里所有已登录账号（email + gaia id），不依赖 Gemini UI 的懒惰头像。
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import time

CHROME = "/usr/bin/google-chrome"
LIST_ACCOUNTS = ("https://accounts.google.com/ListAccounts"
                 "?gpsia=1&source=ChromiumBrowser&json=standard")


def identify(profile: str, proxy: str = "", port: int = 0, timeout: int = 45) -> dict:
    if not port:
        port = 9500 + (abs(hash(profile)) % 400)
    args = [CHROME, "--headless=new", "--no-sandbox", "--disable-gpu",
            "--no-first-run", "--no-default-browser-check",
            f"--remote-debugging-port={port}", "--remote-allow-origins=*", f"--user-data-dir={profile}"]
    if proxy:
        args.append(f"--proxy-server={proxy}")
    p = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        import urllib.request
        deadline = time.time() + timeout
        ws = None
        while time.time() < deadline:
            try:
                j = json.loads(urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/json/list", timeout=3).read())
                tgt = next((t for t in j if t.get("type") == "page"), None)
                if tgt:
                    ws = tgt["webSocketDebuggerUrl"]
                    break
            except Exception:
                pass
            time.sleep(0.5)
        if not ws:
            return {"error": "no-devtools"}
        # 用 CDP 打开 ListAccounts 并取 body
        import websocket  # type: ignore
        w = websocket.create_connection(ws, timeout=20)
        mid = [0]

        def send(method, **params):
            mid[0] += 1
            w.send(json.dumps({"id": mid[0], "method": method, "params": params}))
            while True:
                msg = json.loads(w.recv())
                if msg.get("id") == mid[0]:
                    return msg

        send("Page.enable")
        send("Page.navigate", url=LIST_ACCOUNTS)
        time.sleep(6)
        r = send("Runtime.evaluate", expression="document.body ? document.body.innerText : ''",
                 returnByValue=True)
        txt = ((r.get("result") or {}).get("result") or {}).get("value") or ""
        w.close()
        m = re.search(r"\{.*\}", txt, re.S)
        out = {"raw": txt[:300]}
        if m:
            try:
                data = json.loads(m.group(0))
                accts = data.get("account") or []
                out["accounts"] = [{"email": a.get("account") or a.get("email"),
                                    "name": a.get("name"), "signed_in": a.get("signed_in", True)}
                                   for a in accts]
                out["emails"] = [a.get("account") or a.get("email") for a in accts]
            except Exception as e:
                out["parse_error"] = str(e)
        return out
    finally:
        try:
            p.terminate()
            p.wait(timeout=8)
        except Exception:
            try:
                p.kill()
            except Exception:
                pass


if __name__ == "__main__":
    proxy = os.environ.get("GEMINIWEB_PROXY", "http://127.0.0.1:7891")
    names = sys.argv[1:]
    res = {}
    for n in names:
        prof = n if os.path.isabs(n) else os.path.join("profiles_peer", n)
        r = identify(os.path.abspath(prof), proxy)
        res[os.path.basename(prof)] = r
        print(f"{os.path.basename(prof):10} -> {r.get('emails') or r.get('error') or r.get('raw', '')[:80]}", flush=True)
    json.dump(res, open("state/peer_identify.json", "w"), ensure_ascii=False, indent=1)
