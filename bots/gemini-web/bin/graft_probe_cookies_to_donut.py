#!/usr/bin/env python3
"""Graft cookies from probe/sessions into geminiweb_donut_profiles/<acct>/profile via Wayfern CDP.

Does not print cookie values. Usage:
  graft_probe_cookies_to_donut.py acct4 [--port 9604] [--keep-open] [--state PATH]
"""
from __future__ import annotations
import argparse, json, os, subprocess, sys, time
from pathlib import Path

DIR = Path(__file__).resolve().parents[1]
DONUT = DIR / "geminiweb_donut_profiles"
PROBES = DIR / "profiles"
SESSIONS = DIR / "sessions"
WAYFERN = Path.home() / ".local/share/DonutBrowser/binaries/wayfern/156.0.8078.81/chrome"
PROXY = os.environ.get("GEMINIWEB_PROXY", "http://127.0.0.1:7890")

SESSION_MARKERS = (
    "SID",
    "HSID",
    "SSID",
    "__Secure-1PSID",
    "__Secure-3PSID",
    "SAPISID",
    "APISID",
)


def has_google_session(cookies: list) -> bool:
    names = {(c.get("name") or "") for c in cookies}
    # Prefer strong markers; require at least one PSID/SID family name
    strong = {"__Secure-1PSID", "__Secure-3PSID", "SID", "SSID", "HSID"}
    return bool(names & strong)


def load_cookies(acct: str, state: Path | None) -> list:
    candidates = []
    if state is not None:
        candidates.append(state)
    candidates.append(Path(f"/tmp/{acct}_probe_storage_state.json"))
    candidates.append(SESSIONS / f"{acct}.json")
    for cand in candidates:
        if cand.exists():
            data = json.loads(cand.read_text())
            cookies = data.get("cookies") or []
            if has_google_session(cookies):
                print(f"using_state {cand} cookies {len(cookies)}")
                return cookies
            print(f"skip_state_no_session_markers {cand} cookies {len(cookies)}")
    # Playwright export from probe
    probe = PROBES / acct
    if not probe.is_dir():
        raise SystemExit(f"missing probe {probe}")
    out = Path(f"/tmp/{acct}_probe_storage_state.json")
    print("exporting from probe", probe)
    py = DIR / ".venv-pw/bin/python"
    if not py.exists():
        py = Path("/home/ubuntu/ai-group-chat/chatgptweb/.venv-pw/bin/python")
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
        page.goto("https://gemini.google.com/", timeout=45000); page.wait_for_timeout(1500)
    except Exception as e:
        print("WARN", type(e).__name__)
    ctx.storage_state(path=out); ctx.close()
data=json.load(open(out)); names=[c.get("name") for c in data.get("cookies",[])]
markers=("SID","HSID","SSID","__Secure-1PSID","__Secure-3PSID")
assert any(n in markers for n in names), "no google session cookie names"
print("exported", out, "cookies", len(names))
'''
    subprocess.check_call([str(py), "-c", code, str(probe), str(out), PROXY])
    data = json.loads(out.read_text())
    cookies = data.get("cookies") or []
    if not has_google_session(cookies):
        raise SystemExit("export lacks google session markers")
    return cookies


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("acct")
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--keep-open", action="store_true")
    ap.add_argument("--state", default="")
    args = ap.parse_args()
    acct = args.acct
    port = args.port or (9600 + int("".join(ch for ch in acct if ch.isdigit()) or "99"))
    ud = DONUT / acct / "profile"
    if not ud.is_dir():
        print("missing donut profile", ud, file=sys.stderr)
        return 1
    state = Path(args.state) if args.state else None
    cookies = load_cookies(acct, state)
    for lock in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
        p = ud / lock
        if p.exists() or p.is_symlink():
            try:
                p.unlink()
            except OSError:
                pass
    subprocess.call(["fuser", "-k", f"{port}/tcp"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    env = os.environ.copy()
    env.setdefault("DISPLAY", ":0")
    env.setdefault("XAUTHORITY", "/run/user/1000/gdm/Xauthority")
    log = f"/tmp/donut_gemini_{acct}_graft.log"
    if not WAYFERN.exists():
        print("missing wayfern", WAYFERN, file=sys.stderr)
        return 5
    cmd = [
        str(WAYFERN), "--no-sandbox", "--disable-dev-shm-usage", "--ozone-platform=x11",
        f"--remote-debugging-port={port}", "--remote-debugging-address=127.0.0.1", "--remote-allow-origins=*",
        f"--user-data-dir={ud}", "--no-first-run", "--no-default-browser-check",
        "--hide-crash-restore-bubble", "--password-store=basic", "--use-mock-keychain",
        f"--wayfern-profile-label=geminiweb-{acct}", f"--proxy-server={PROXY}", "about:blank",
    ]
    subprocess.Popen(cmd, stdout=open(log, "w"), stderr=subprocess.STDOUT, env=env)
    import urllib.request
    try:
        import websocket
    except ModuleNotFoundError:
        print("need python3-websocket", file=sys.stderr)
        return 6
    for _ in range(40):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=1).read()
            break
        except Exception:
            time.sleep(0.5)
    else:
        print("cdp timeout", file=sys.stderr)
        return 4
    page = None
    for _ in range(30):
        tabs = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list").read())
        pages = [t for t in tabs if t.get("type") == "page"]
        if pages:
            page = pages[0]
            break
        time.sleep(0.5)
    if page is None:
        # open a blank target
        try:
            urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{port}/json/new?about:blank", method="PUT"), timeout=5)
        except Exception:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/json/new?about:blank", timeout=5)
        time.sleep(1)
        tabs = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list").read())
        pages = [t for t in tabs if t.get("type") == "page"]
        if not pages:
            print("no page targets", file=sys.stderr); return 7
        page = pages[0]
    ws = websocket.create_connection(page["webSocketDebuggerUrl"], timeout=30)
    seq = 0

    def call(method, params=None, timeout=30):
        nonlocal seq
        seq += 1
        ws.send(json.dumps({"id": seq, "method": method, **({"params": params} if params is not None else {})}))
        end = time.time() + timeout
        while time.time() < end:
            r = json.loads(ws.recv())
            if r.get("id") == seq:
                if "error" in r:
                    raise RuntimeError(r["error"])
                return r.get("result", {})
        raise TimeoutError(method)

    call("Network.enable")
    ok = fail = 0
    for c in cookies:
        params = {
            "name": c["name"],
            "value": c["value"],
            "domain": c.get("domain") or ".google.com",
            "path": c.get("path") or "/",
            "secure": bool(c.get("secure", False)),
            "httpOnly": bool(c.get("httpOnly", False)),
        }
        exp = c.get("expires")
        if exp in (None, -1) and c.get("expirationDate") not in (None, -1):
            exp = c.get("expirationDate")
        if exp not in (None, -1):
            params["expires"] = exp
        ss = c.get("sameSite")
        if isinstance(ss, str) and ss.lower() in ("strict", "lax", "none"):
            params["sameSite"] = ss[:1].upper() + ss[1:].lower() if ss.lower() != "none" else "None"
            if params["sameSite"] == "Strict":
                params["sameSite"] = "Strict"
            elif params["sameSite"] == "Lax":
                params["sameSite"] = "Lax"
        if ss in ("Strict", "Lax", "None"):
            params["sameSite"] = ss
        try:
            call("Network.setCookie", params)
            ok += 1
        except Exception:
            fail += 1
    # Persist session into Donut profile; graft helper only — cold-start acceptance must not rely on this navigate.
    call("Page.navigate", {"url": "https://gemini.google.com/"})
    marker_names = sorted({c.get("name") for c in cookies if (c.get("name") or "") in SESSION_MARKERS or str(c.get("name") or "").startswith("__Secure-1PSID")})
    print(json.dumps({
        "acct": acct,
        "set_ok": ok,
        "set_fail": fail,
        "port": port,
        "keep_open": args.keep_open,
        "session_marker_names": marker_names,
    }, ensure_ascii=False))
    if not args.keep_open:
        time.sleep(4)
        try:
            call("Browser.close")
        except Exception:
            pass
        time.sleep(1)
        subprocess.call(["pkill", "-f", f"user-data-dir={ud}"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    ws.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
