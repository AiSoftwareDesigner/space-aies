#!/usr/bin/env python3
"""Scan ROOT /*-bot.token and /*-app.token against captains.bots().

Hard fail (exit 1): missing/broken/unreadable/too-short *-bot.token.
*-app.token is always reported; missing app token is WARN (exit still 0)
unless --require-app is set. Never prints token contents.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
import captains as cap  # noqa: E402


def check_one(path: Path, name: str, kind: str) -> tuple[str, bool]:
    """Return (line, is_hard_bad)."""
    if path.is_symlink() and not path.exists():
        return (f"BROKEN\t{kind}\t{name}\t{path}", True)
    if not path.exists():
        return (f"MISSING\t{kind}\t{name}\t{path}", True)
    try:
        n = len(path.read_text(encoding="utf-8").strip())
    except OSError as e:
        return (f"UNREADABLE\t{kind}\t{name}\t{path}\t{e}", True)
    if n < 20:
        return (f"TOO_SHORT\t{kind}\t{name}\t{path}\tlen={n}", True)
    return (f"OK\t{kind}\t{name}\tlen={n}", False)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--require-app",
        action="store_true",
        help="Treat missing *-app.token as hard failure",
    )
    args = ap.parse_args()

    ok: list[str] = []
    warn: list[str] = []
    bad: list[str] = []

    for b in cap.bots():
        name = b.get("name") or "?"
        prefix = b.get("token") or name

        bot_path = ROOT / f"{prefix}-bot.token"
        line, hard = check_one(bot_path, name, "bot")
        (bad if hard else ok).append(line)

        app_path = ROOT / f"{prefix}-app.token"
        line, hard = check_one(app_path, name, "app")
        if hard:
            if args.require_app:
                bad.append(line)
            else:
                warn.append(line.replace("MISSING", "WARN_ABSENT", 1).replace("BROKEN", "WARN_BROKEN", 1))
        else:
            ok.append(line)

    for line in ok:
        print(line)
    for line in warn:
        print(line)
    for line in bad:
        print(line)
    print(f"SUMMARY\tok={len(ok)}\twarn={len(warn)}\tbad={len(bad)}")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
