#!/usr/bin/env python3
"""ACP boot shim — permanent stdin owner; ACK handshake before heavy import."""
from __future__ import annotations

import json
import os
import queue
import select
import sys
import threading
import time
import uuid
from pathlib import Path

INIT_RESULT = {
    "protocolVersion": 1,
    "agentInfo": {"name": "cursor-acp", "version": "0.1.0"},
    "agentCapabilities": {
        "loadSession": True,
        "mcpCapabilities": {"http": True, "sse": True},
        "promptCapabilities": {"audio": False, "embeddedContext": False, "image": True},
        "sessionCapabilities": {"list": {}},
    },
    "authMethods": [{
        "id": "cursor_login",
        "name": "Cursor Login",
        "description": "Authenticate using existing Cursor login credentials. Run agent login first if not logged in.",
    }],
}

UPSTREAM_Q: "queue.Queue[dict | None]" = queue.Queue()
INIT_DONE = threading.Event()
NEW_DONE = threading.Event()
LOAD_DONE = threading.Event()
STDOUT_LOCK = threading.Lock()


def _log(msg: str) -> None:
    sys.stderr.write(f"cursor-boot: {msg}\n")
    sys.stderr.flush()


def write_up(obj: dict) -> None:
    with STDOUT_LOCK:
        sys.stdout.buffer.write((json.dumps(obj, ensure_ascii=False) + "\n").encode())
        sys.stdout.buffer.flush()


def _reader() -> None:
    """Permanent stdin owner. Must NEVER stop ACKing initialize while fd is open.

    If this thread dies while OpenAB keeps the connection, OpenAB re-sends
    initialize every ~30s, posts Slack Timeout waiting for initialize, and
    never logs spawning agent — that was the 18:20-18:33 outage pattern.
    """
    while True:
        try:
            ready, _, _ = select.select([sys.stdin], [], [], 0.2)
        except (ValueError, OSError) as exc:
            _log(f"stdin select end: {exc!r}")
            UPSTREAM_Q.put(None)
            break
        except Exception as exc:
            _log(f"stdin select transient: {exc!r}")
            time.sleep(0.05)
            continue
        if not ready:
            continue
        try:
            line = sys.stdin.readline()
        except Exception as exc:
            _log(f"stdin readline transient: {exc!r}")
            time.sleep(0.05)
            continue
        if not line:
            _log("stdin EOF")
            UPSTREAM_Q.put(None)
            break
        stripped = line.strip()
        if not stripped:
            continue
        try:
            msg = json.loads(stripped)
        except json.JSONDecodeError as exc:
            _log(f"bad json: {exc!r}")
            continue
        try:
            method = msg.get("method")
            if method == "initialize":
                rid = msg.get("id")
                if rid is not None:
                    write_up({"jsonrpc": "2.0", "id": rid, "result": dict(INIT_RESULT)})
                msg = dict(msg)
                msg["_boot_acked"] = True
                INIT_DONE.set()
                _log("EARLY_INIT_ACK")
                UPSTREAM_Q.put(msg)
                continue
            if method == "session/new":
                rid = msg.get("id")
                openab_sid = uuid.uuid4().hex
                if rid is not None:
                    write_up({"jsonrpc": "2.0", "id": rid, "result": {"sessionId": openab_sid}})
                msg = dict(msg)
                msg["_boot_acked"] = True
                msg["_boot_session_id"] = openab_sid
                NEW_DONE.set()
                _log(f"EARLY_SESSION_NEW_ACK sid={openab_sid}")
                UPSTREAM_Q.put(msg)
                continue
            if method == "session/load":
                rid = msg.get("id")
                if rid is not None:
                    write_up({"jsonrpc": "2.0", "id": rid, "result": {}})
                msg = dict(msg)
                msg["_boot_acked"] = True
                LOAD_DONE.set()
                _log("EARLY_SESSION_LOAD_ACK")
                UPSTREAM_Q.put(msg)
                continue
            UPSTREAM_Q.put(msg)
        except Exception as exc:
            _log(f"boot dispatch error (still alive): {exc!r}")
            continue


def main() -> None:
    try:
        sys.stdout.reconfigure(line_buffering=True)  # type: ignore[attr-defined]
    except Exception:
        pass

    sys.modules.setdefault("cursor_acp_boot", sys.modules[__name__])

    t0 = time.monotonic()
    threading.Thread(target=_reader, daemon=True, name="boot-stdin").start()

    if not INIT_DONE.wait(timeout=15.0):
        _log(f"init ACK wait expired after {time.monotonic()-t0:.3f}s")
    else:
        # OpenAB sends session/new or session/load immediately after initialize.
        # Wait here (GIL released) so the reader can ACK before heavy import.
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            if NEW_DONE.is_set() or LOAD_DONE.is_set():
                break
            time.sleep(0.01)
        _log(
            f"handshake ready in {time.monotonic()-t0:.3f}s "
            f"new={NEW_DONE.is_set()} load={LOAD_DONE.is_set()}; loading adapter"
        )

    os.environ["CURSOR_BOOT_QUEUE"] = "1"
    os.environ["CURSOR_EARLY_INIT_DONE"] = "1" if INIT_DONE.is_set() else "0"

    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import cursor_acp_retry as retry
    retry.main()


if __name__ == "__main__":
    main()
