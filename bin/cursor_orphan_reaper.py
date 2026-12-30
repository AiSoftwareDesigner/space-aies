#!/usr/bin/env python3
"""Reap orphan Cursor ACP trees (PPID=1) left after OpenAB abandon/timeout.

Kills node index.js --trust acp whose parent is init, plus their MCP children,
but never touches processes still parented by aigroupchat-cursor / openab.
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import time


MARKER = "index.js --trust acp"
WS_HINT = "ai-group-chat"


def _ps() -> list[tuple[int, int, str]]:
    out = subprocess.check_output(
        ["ps", "-eo", "pid=,ppid=,args="], text=True, errors="replace"
    )
    rows = []
    for line in out.splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split(None, 2)
        if len(parts) < 3:
            continue
        try:
            pid, ppid = int(parts[0]), int(parts[1])
        except ValueError:
            continue
        rows.append((pid, ppid, parts[2]))
    return rows


def _children(rows, root: int) -> list[int]:
    by_parent: dict[int, list[int]] = {}
    for pid, ppid, _ in rows:
        by_parent.setdefault(ppid, []).append(pid)
    found = []
    stack = [root]
    while stack:
        cur = stack.pop()
        for c in by_parent.get(cur, []):
            found.append(c)
            stack.append(c)
    return found


def main() -> int:
    dry = "--dry-run" in sys.argv
    rows = _ps()
    orphans = [
        (pid, cmd)
        for pid, ppid, cmd in rows
        if ppid == 1 and MARKER in cmd and (WS_HINT in cmd or "cursor-agent" in cmd or "--trust acp" in cmd)
    ]
    if not orphans:
        print("cursor-orphan-reaper: none")
        return 0
    killed = []
    for pid, cmd in orphans:
        tree = [pid] + _children(rows, pid)
        print(f"orphan pid={pid} tree={tree} cmd={cmd[:120]}")
        if dry:
            continue
        # SIGTERM whole tree bottom-up then root
        for t in reversed(tree):
            try:
                os.kill(t, signal.SIGTERM)
            except ProcessLookupError:
                pass
        time.sleep(2)
        for t in reversed(tree):
            try:
                os.kill(t, signal.SIGKILL)
            except ProcessLookupError:
                pass
        killed.append(pid)
    print(f"cursor-orphan-reaper: killed={killed}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
