#!/usr/bin/env python3
"""Restart cursor OpenAB when Slack initialize-timeout spam has no ACP spawn (orphan waiter)."""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from pathlib import Path

ROOT = Path(os.environ.get("OPENAB_HOME", "/home/ubuntu/ai-group-chat"))
STATE = ROOT / "state" / "cursor_orphan_watchdog.json"
LOG = ROOT / "logs" / "cursor_orphan_watchdog.log"
COOLDOWN = int(os.environ.get("CURSOR_ORPHAN_RESTART_COOLDOWN", "600"))
WINDOW = int(os.environ.get("CURSOR_ORPHAN_WINDOW", "180"))
ECHO_MIN = int(os.environ.get("CURSOR_ORPHAN_ECHO_MIN", "3"))


def log(msg: str) -> None:
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(time.strftime("%F %T ") + msg + "\n")


def journal(since: str) -> str:
    try:
        return subprocess.check_output(
            [
                "journalctl",
                "--user",
                "-u",
                "aigroupchat-cursor",
                "--since",
                since,
                "--no-pager",
                "-o",
                "short-iso",
            ],
            text=True,
            errors="replace",
        )
    except Exception as e:
        log(f"journal failed: {e!r}")
        return ""


def main() -> int:
    text = journal(f"{WINDOW} seconds ago")
    echoes = len(re.findall(r"Timeout waiting for initialize", text))
    spawns = len(re.findall(r"spawning agent", text))
    if echoes < ECHO_MIN or spawns > 0:
        log(f"ok echoes={echoes} spawns={spawns} (no action)")
        return 0
    last = 0.0
    try:
        last = float(json.loads(STATE.read_text()).get("last_restart") or 0)
    except Exception:
        pass
    now = time.time()
    if now - last < COOLDOWN:
        log(f"orphan spam echoes={echoes} spawns={spawns} but cooldown")
        return 0
    log(f"ORPHAN_SPAM echoes={echoes} spawns={spawns} -> restart aigroupchat-cursor")
    subprocess.run(["pkill", "-9", "-f", "cursor_acp_boot.py"], check=False)
    subprocess.run(["systemctl", "--user", "restart", "aigroupchat-cursor"], check=False)
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps({"last_restart": now, "echoes": echoes}), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
