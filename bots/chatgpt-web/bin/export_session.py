#!/usr/bin/env python3
"""Export ChatGPT-web session as Playwright storage_state.json (cookies + origins).

Usage: export_session.py <acct> [--out path]
Skips if profiles/<acct>.lock is held (relay busy).
"""
from __future__ import annotations
import argparse, fcntl, json, os, sys, time

DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, DIR)
import web
import accounts as A


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("acct")
    ap.add_argument("--out", default="")
    args = ap.parse_args()
    acct = args.acct
    if A.busy(acct):
        print(f"BUSY: profiles/{acct}.lock held — refuse export", file=sys.stderr)
        return 2
    out = args.out or os.path.join(DIR, "sessions", acct, "storage_state.json")
    os.makedirs(os.path.dirname(out), mode=0o700, exist_ok=True)
    c = web.ChatGPT(acct)
    try:
        c.start(headful=False)
        # touch chatgpt so cookie jar is warm
        try:
            c.page.goto(web.HOME_URL, timeout=int(os.environ.get("CHATGPTWEB_GOTO_TIMEOUT_MS", "25000")))
            c.page.wait_for_timeout(1500)
        except Exception as e:
            print(f"WARN goto: {e}", file=sys.stderr)
        c.ctx.storage_state(path=out)
    finally:
        c.close()
    data = json.load(open(out))
    cookies = data.get("cookies") or []
    names = {x.get("name") for x in cookies}
    has_st = any("session-token" in (n or "") for n in names)
    # chmod restrictive
    os.chmod(out, 0o600)
    meta = {
        "acct": acct,
        "exported_at": time.time(),
        "cookie_count": len(cookies),
        "has_session_token": has_st,
        "cookie_names": sorted(n for n in names if n),
    }
    meta_path = os.path.join(os.path.dirname(out), "meta.json")
    json.dump(meta, open(meta_path, "w"), ensure_ascii=False, indent=2)
    os.chmod(meta_path, 0o600)
    print(json.dumps(meta, ensure_ascii=False))
    if not has_st:
        print("FAIL: no session-token in export — refuse calling this a valid ticket", file=sys.stderr)
        return 3
    if len(cookies) < 3:
        print("FAIL: too few cookies", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
