#!/usr/bin/env python3
"""CLI runner for google-web (check <acct> | ask <acct> <prompt>)."""
from __future__ import annotations

import os
import sys

DIR = os.path.dirname(os.path.abspath(__file__))
if DIR not in sys.path:
    sys.path.insert(0, DIR)

import web as W  # noqa: E402


def main() -> int:
    if len(sys.argv) < 3:
        print("usage: googleweb.py check <acct> | ask <acct> <prompt>", file=sys.stderr)
        return 2
    cmd, acct = sys.argv[1], sys.argv[2]
    drv = W.GoogleAI(acct).start(headful=False)
    try:
        if cmd == "check":
            st, _box, _snap = drv.open(None)
            print(f"{acct}: {st}")
            if st == "ok":
                return 0
            if st in ("logged_out", "unsupported", "captcha"):
                return 3
            return 1
        if cmd == "ask":
            prompt = " ".join(sys.argv[3:]) or "Hello"
            st, md, conv = drv.ask(prompt, timeout=120)
            print(f"[{st}] {conv or ''}\n{md}")
            return 0 if st == "ok" else 1
        print(f"unknown cmd: {cmd}", file=sys.stderr)
        return 2
    finally:
        drv.close()


if __name__ == "__main__":
    raise SystemExit(main())
