"""Slack-thread lane for the web bots.

depth <= 4: callers queue into the one web conversation already bound to the thread.
depth > 4: callers switch that thread to a ChatGPT Project or a Gemini Notebook.
Once switched, the thread stays on that lane so it does not flap back.
"""
from __future__ import annotations

import threading

THRESHOLD = 4

_lock = threading.Lock()
_depth: dict[str, int] = {}
_mode: dict[str, str] = {}
_bundle: dict[str, str] = {}


def enter(key: str) -> str:
    with _lock:
        n = _depth.get(key, 0) + 1
        _depth[key] = n
        mode = "bundle" if n > THRESHOLD else _mode.get(key, "same")
        if mode == "bundle":
            _mode[key] = "bundle"
        else:
            _mode.setdefault(key, "same")
        return _mode[key]


def leave(key: str) -> None:
    with _lock:
        n = _depth.get(key, 0) - 1
        if n <= 0:
            _depth.pop(key, None)
        else:
            _depth[key] = n


def depth(key: str) -> int:
    with _lock:
        return _depth.get(key, 0)


def bundle_url(key: str, acct: str) -> str:
    with _lock:
        return _bundle.get(f"{key}:{acct}", "")


def set_bundle_url(key: str, acct: str, url: str) -> None:
    if not url:
        return
    with _lock:
        _bundle[f"{key}:{acct}"] = url
