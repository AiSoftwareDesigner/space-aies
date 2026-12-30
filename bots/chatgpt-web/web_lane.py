"""Slack-thread lane: main session vs explicit named/BC bypass sessions.

No longer diverts main turns into random old bypass slots based on depth > 4.
  - Regular human thread messages -> main (serialized on the thread's Project main /c).
  - #bot-backchannel threads -> bypass bound 1:1 to bc:<bc_thread_ts> under human origin Project.
  - Explicit human bypass markers (旁路[名], [旁路:名], 旁路：..., 开旁路...) -> bypass
    bound 1:1 to user label (or auto-assigned 旁路1, 旁路2...).
"""
from __future__ import annotations

import re
import threading
import time

THRESHOLD = 999999  # retained only for backward-compat imports
BACKCHANNEL_CH = "C0EXAMPLE001"

_lock = threading.Lock()
_depth: dict[str, int] = {}
_leases: dict[str, set[str]] = {}
_cv = threading.Condition(_lock)

_QUOTE_LINE = re.compile(r"^\s*(?:&gt;|>)")
_BRACKET_NAMED = re.compile(r"(?:(?:【|\[|\(|「)\s*旁路\s*[:：\-]?\s*|旁路\s*(?:【|\[|\(|「))([^\]】\)\n」]{1,28})\s*(?:】|\]|\)|」)")
_PLAIN_NAMED = re.compile(r"(?:^|[\s，,。！!])旁路\s*([#a-zA-Z0-9_-]{1,24}|[0-9]+)(?=\s*[:：\s，,])")
_EXPLICIT_BYPASS_CMD = re.compile(
    r"(?:(?:^|[\s，,。！!])旁路\s*[:：]|(?:新开|开个?|走|启用|进|开启|创建|使用|切到|切换)旁路(?:模式)?)"
)


def parse_bypass(text: str, ch: str = "", thread_ts: str = "", backchannel_ch: str = BACKCHANNEL_CH) -> tuple[str, str]:
    """Return (lane_mode, bypass_label). Empty label means auto-assign 旁路1/2..."""
    if ch and ch == backchannel_ch:
        stem = str(thread_ts or "").split(".")[0]
        return "bypass", f"BC-{stem[-6:]}" if stem else "BC"

    lines = [l for l in (text or "").splitlines() if not _QUOTE_LINE.match(l)]
    body = re.sub(r"<@[A-Z0-9]+>", " ", "\n".join(lines)).strip()
    if not body:
        return "main", ""

    m = _BRACKET_NAMED.search(body)
    if m:
        lbl = re.sub(r"\s+", " ", m.group(1)).strip().lstrip("#")
        if lbl:
            return "bypass", lbl[:28]

    m2 = re.search(r"#(旁路\d+)\b", body)
    if m2:
        return "bypass", m2.group(1)

    m3 = _PLAIN_NAMED.search(body)
    if m3:
        raw = m3.group(1).strip().lstrip("#")
        if raw.isdigit():
            return "bypass", f"旁路{raw}"
        if raw.lower() not in ("模式",):
            return "bypass", raw[:24]

    if re.search(r"(?:继续|回到|切回)\s*(旁路\d+)", body):
        m4 = re.search(r"(旁路\d+)", body)
        if m4:
            return "bypass", m4.group(1)

    if _EXPLICIT_BYPASS_CMD.search(body):
        return "bypass", ""

    return "main", ""


def enter(key: str, text: str = "", ch: str = "", thread_ts: str = "") -> str:
    """Track active count and decide main vs bypass explicitly."""
    with _lock:
        _depth[key] = _depth.get(key, 0) + 1
    mode, _ = parse_bypass(text, ch=ch, thread_ts=thread_ts)
    return mode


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


def acquire_slot(project_key: str, acct: str, slot_id: str, timeout: float = 600.0) -> None:
    """Serialize concurrent turns targeting the exact same 1:1 bypass slot."""
    lk_key = f"{project_key}:{acct}"
    deadline = time.time() + max(1.0, timeout)
    with _cv:
        while True:
            busy = _leases.setdefault(lk_key, set())
            if slot_id not in busy:
                busy.add(slot_id)
                return
            remaining = deadline - time.time()
            if remaining <= 0:
                raise TimeoutError(f"bypass slot busy key={project_key} acct={acct} slot={slot_id}")
            _cv.wait(timeout=min(2.0, remaining))


def release_slot(project_key: str, acct: str, slot_id: str) -> None:
    if not slot_id:
        return
    lk_key = f"{project_key}:{acct}"
    with _cv:
        busy = _leases.get(lk_key)
        if busy:
            busy.discard(slot_id)
            if not busy:
                _leases.pop(lk_key, None)
        _cv.notify_all()


# Backwards-compatibility wrappers
def acquire_bypass(key: str, acct: str, rec: dict, token: str, timeout: float = 600.0):
    return None, None


def release_bypass(key: str, acct: str, slot_id: str, token: str | None = None) -> None:
    release_slot(key, acct, slot_id)


def bundle_url(key: str, acct: str) -> str:
    return ""


def set_bundle_url(key: str, acct: str, url: str) -> None:
    return None
