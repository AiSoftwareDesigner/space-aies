#!/usr/bin/env python3
"""Account pool manager CLI for google-web."""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import subprocess
import sys
import time

DIR = os.path.dirname(os.path.abspath(__file__))
if DIR not in sys.path:
    sys.path.insert(0, DIR)

import gpool as P  # noqa: E402
import sync_from_gemini as S  # noqa: E402


def busy(acct: str) -> bool:
    for fn in (f"{acct}.lock", f"{acct}.turn.lock"):
        lp = os.path.join(P.DIR, "profiles", fn)
        if not os.path.exists(lp):
            continue
        try:
            with open(lp, "r+", encoding="utf-8") as f:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(f, fcntl.LOCK_UN)
        except BlockingIOError:
            return True
        except OSError:
            pass
    return False


def cmd_status(c: dict) -> int:
    P.refresh_table(c)
    rows = P.rows(c)
    for r in rows:
        print(f"{r['account']:12s} {r.get('email','-'):32s} state={r.get('state','-'):12s} profile={'Y' if r.get('profile') else 'N'}")
    return 0


def cmd_check(acct: str, c: dict) -> int:
    r = subprocess.run([sys.executable, os.path.join(DIR, "googleweb.py"), "check", acct])
    if r.returncode == 0:
        with P._locked() as st:
            st["accounts"].setdefault(acct, {}).update(state="ok", until=0, detail="checked", last_ok=time.time())
    elif r.returncode == 3:
        P.record("-", acct, "logged_out", "health check", c=c)
    else:
        P.record("-", acct, "check-failed", c=c)
    P.refresh_table(c)
    return r.returncode


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    p_chk = sub.add_parser("check"); p_chk.add_argument("acct")
    sub.add_parser("health")
    p_rst = sub.add_parser("reset"); p_rst.add_argument("acct")
    p_en = sub.add_parser("enable"); p_en.add_argument("acct")
    p_dis = sub.add_parser("disable"); p_dis.add_argument("acct")
    p_sync = sub.add_parser("sync-gemini"); p_sync.add_argument("--overwrite", action="store_true")
    args = ap.parse_args()
    c = P.load_config()
    if args.cmd == "status":
        return cmd_status(c)
    if args.cmd == "check":
        return cmd_check(args.acct, c)
    if args.cmd == "health":
        rc_all = 0
        for a in c.get("accounts", []):
            if not a.get("enabled", True) or busy(a["name"]):
                continue
            rc = cmd_check(a["name"], c)
            if rc != 0:
                rc_all = 1
        return rc_all
    if args.cmd == "reset":
        with P._locked() as st:
            st["accounts"][args.acct] = {"state": "ok", "until": 0, "detail": "reset", "last_ok": time.time()}
        return 0
    if args.cmd in ("enable", "disable"):
        for a in c.get("accounts", []):
            if a.get("name") == args.acct:
                a["enabled"] = (args.cmd == "enable")
        P.save_config(c)
        return 0
    if args.cmd == "sync-gemini":
        print(json.dumps(S.sync_from_gemini(overwrite_profiles=args.overwrite), ensure_ascii=False))
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
