#!/usr/bin/env python3
"""Graft Playwright-exported cookies from profiles/<acct> into chatgptweb_donut_profiles/<acct>/profile via Wayfern CDP.

Does not print cookie values. Usage:
  graft_probe_cookies_to_donut.py acct2 [--port 9502] [--keep-open]
"""
from __future__ import annotations
import argparse, json, os, shutil, subprocess, sys, time, tempfile
from pathlib import Path

DIR = Path(__file__).resolve().parents[1]
DONUT = DIR / "chatgptweb_donut_profiles"
PROBES = DIR / "profiles"
WAYFERN = Path.home() / ".local/share/DonutBrowser/binaries/wayfern/156.0.8078.81/chrome"
PROXY = os.environ.get("CHATGPTWEB_PROXY", "http://127.0.0.1:7890")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("acct")
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--keep-open", action="store_true")
    ap.add_argument("--state", default="")
    args = ap.parse_args()
    acct = args.acct
    port = args.port or (9500 + int("".join(ch for ch in acct if ch.isdigit()) or "99"))
    ud = DONUT / acct / "profile"
    probe = PROBES / acct
    if not ud.is_dir():
        print("missing donut profile", ud, file=sys.stderr); return 1
    state = Path(args.state) if args.state else Path(f"/tmp/{acct}_probe_storage_state.json")
    # export via playwright if needed
    if not state.exists():
        print("exporting from probe", probe)
        py = DIR / ".venv-pw/bin/python"
        if not py.exists():
            py = Path("/usr/bin/python3")
        code = r'''
import json,os,sys
from playwright.sync_api import sync_playwright
probe,out,proxy=sys.argv[1],sys.argv[2],sys.argv[3]
for lock in ("SingletonLock","SingletonCookie","SingletonSocket"):
    p=os.path.join(probe,lock)
    if os.path.exists(p) or os.path.islink(p):
        try: os.unlink(p)
        except OSError: pass
chrome="/opt/google/chrome/chrome"
kw=dict(user_data_dir=probe, headless=True, args=["--no-first-run","--no-sandbox","--disable-dev-shm-usage","--disable-gpu"], ignore_default_args=["--enable-automation"], timeout=60000, proxy={"server":proxy,"bypass":"127.0.0.1,localhost"}, executable_path=chrome)
with sync_playwright() as p:
    ctx=p.chromium.launch_persistent_context(**kw)
    page=ctx.pages[0] if ctx.pages else ctx.new_page()
    try:
        page.goto("https://chatgpt.com/", timeout=45000); page.wait_for_timeout(1500)
    except Exception as e:
        print("WARN", e)
    ctx.storage_state(path=out); ctx.close()
data=json.load(open(out)); names=[c.get("name") for c in data.get("cookies",[])]
assert any("session-token" in (n or "") for n in names), "no session-token"
print("exported", out, "cookies", len(names))
'''
        subprocess.check_call([str(py), "-c", code, str(probe), str(state), PROXY])
    data = json.loads(state.read_text())
    cookies = data.get("cookies") or []
    if not any("session-token" in (c.get("name") or "") for c in cookies):
        print("state lacks session-token", file=sys.stderr); return 3
    for lock in ("SingletonLock","SingletonCookie","SingletonSocket"):
        p = ud / lock
        if p.exists() or p.is_symlink():
            try: p.unlink()
            except OSError: pass
    subprocess.call(["fuser", "-k", f"{port}/tcp"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    env = os.environ.copy(); env.setdefault("DISPLAY", ":0")
    env.setdefault("XAUTHORITY", "/run/user/1000/gdm/Xauthority")
    log = f"/tmp/donut_{acct}_graft.log"
    cmd = [str(WAYFERN), "--no-sandbox", "--disable-dev-shm-usage", "--ozone-platform=x11",
           f"--remote-debugging-port={port}", "--remote-debugging-address=127.0.0.1", "--remote-allow-origins=*",
           f"--user-data-dir={ud}", "--no-first-run", "--no-default-browser-check",
           "--hide-crash-restore-bubble", "--password-store=basic", "--use-mock-keychain",
           f"--wayfern-profile-label=chatgptweb-{acct}", f"--proxy-server={PROXY}", "about:blank"]
    subprocess.Popen(cmd, stdout=open(log,"w"), stderr=subprocess.STDOUT, env=env)
    import urllib.request
    try:
        import websocket
    except ModuleNotFoundError:
        print('need python3-websocket (system python3)', file=sys.stderr); return 6
    for _ in range(40):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=1).read(); break
        except Exception:
            time.sleep(0.5)
    else:
        print("cdp timeout", file=sys.stderr); return 4
    tabs=json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list").read())
    page=next(t for t in tabs if t.get("type")=="page")
    ws=websocket.create_connection(page["webSocketDebuggerUrl"], timeout=30)
    seq=0
    def call(method, params=None, timeout=30):
        nonlocal seq
        seq += 1
        ws.send(json.dumps({"id":seq, "method":method, **({"params":params} if params is not None else {})}))
        end=time.time()+timeout
        while time.time()<end:
            r=json.loads(ws.recv())
            if r.get("id")==seq:
                if "error" in r: raise RuntimeError(r["error"])
                return r.get("result",{})
        raise TimeoutError(method)
    call("Network.enable")
    ok=fail=0
    for c in cookies:
        params={"name":c["name"],"value":c["value"],"domain":c.get("domain") or "chatgpt.com","path":c.get("path") or "/",
                "secure":bool(c.get("secure",False)),"httpOnly":bool(c.get("httpOnly",False))}
        if c.get("expires") not in (None,-1): params["expires"]=c["expires"]
        if c.get("sameSite") in ("Strict","Lax","None"): params["sameSite"]=c["sameSite"]
        try:
            call("Network.setCookie", params); ok+=1
        except Exception:
            fail+=1
    call("Page.navigate", {"url":"https://chatgpt.com/"})
    print(json.dumps({"acct":acct,"set_ok":ok,"set_fail":fail,"port":port,"keep_open":args.keep_open}, ensure_ascii=False))
    if not args.keep_open:
        time.sleep(3)
        try: call("Browser.close")
        except Exception:
            pass
        time.sleep(1)
        subprocess.call(["pkill","-f",f"user-data-dir={ud}"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    ws.close()
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
