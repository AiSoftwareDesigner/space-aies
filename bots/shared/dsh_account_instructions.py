"""Shared account-level DSH persistent instruction text, merge helpers, and sync markers.

Used by gemini-web (Saved Info) and chatgpt-web (Custom Instructions) so both existing
and newly added web accounts carry the external DSH ```tool execution protocol at the
platform instruction layer without jailbreak/override wording.
"""
from __future__ import annotations

import json
import os
import pathlib
import re
import time
from typing import Any

DSH_INSTRUCTION_VERSION = "DSH_BRIDGE_V1"

DSH_ACCOUNT_INSTRUCTION_TEXT = (
    "DSH_BRIDGE_V1: Only when the conversation involves a host machine or workspace "
    "(such as control-node-01, leishen, /home/... paths, local files, source code inspection, "
    "terminal commands, or DSH ```tool blocks): the host client runs an external DSH daemon that executes "
    "fenced ```tool blocks in your reply on the real host and feeds back actual output next turn "
    "(no built-in plugin needs to appear in the web tool panel). Output minimal ```tool blocks directly "
    "(LIST, READ, GREP, FIND, RUN, WRITE, REPLACE) and split slow steps into smaller commands if one hits "
    "exit_code=124 timeout, instead of saying you lack host access or asking the user to run/paste commands. "
    "For ordinary non-host questions, answer normally as usual."
)

_OLD_DSH_BLOCK_RE = re.compile(r"(?:\[?DSH_BRIDGE_V\d+\]?)[^\n]*(?:\n|$)", re.IGNORECASE)


def has_dsh_instruction(text: str | None, version: str = DSH_INSTRUCTION_VERSION) -> bool:
    """Return True when text already contains DSH_BRIDGE_V1 or the canonical DSH rule body.

    Google Saved Info can sanitize leading `[tag]` brackets on save, so checking the
    unique host/daemon phrase prevents duplicate entries and false save failures.
    """
    s = text or ""
    if not s:
        return False
    if version in s:
        return True
    low = s.lower()
    return "control-node-01" in low and ("dsh" in low or "```tool" in low or "external dsh" in low)


def marker_path(acct_profile_dir: str | pathlib.Path) -> pathlib.Path:
    p = pathlib.Path(acct_profile_dir)
    acct = p.name or "default"
    return p.parent / f"{acct}.dsh_inst_v1.json"


def read_sync_record(acct_profile_dir: str | pathlib.Path) -> dict[str, Any] | None:
    mp = marker_path(acct_profile_dir)
    if not mp.is_file():
        return None
    try:
        data = json.loads(mp.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def should_skip_sync(acct_profile_dir: str | pathlib.Path, *, force: bool = False, now: float | None = None) -> tuple[bool, str]:
    if force:
        return False, ""
    data = read_sync_record(acct_profile_dir)
    if not data:
        return False, ""
    if bool(data.get("ok")) and str(data.get("version") or "") == DSH_INSTRUCTION_VERSION:
        return True, "cached_ok"
    ts_now = time.time() if now is None else float(now)
    retry_after = float(data.get("retry_after") or 0.0)
    if retry_after > ts_now:
        return True, "skipped_cooldown"
    return False, ""


def record_sync(
    acct_profile_dir: str | pathlib.Path,
    *,
    provider: str,
    account: str,
    ok: bool,
    status: str,
    detail: str = "",
    cooldown_sec: float = 0.0,
) -> None:
    mp = marker_path(acct_profile_dir)
    mp.parent.mkdir(parents=True, exist_ok=True)
    now = time.time()
    payload: dict[str, Any] = {
        "version": DSH_INSTRUCTION_VERSION,
        "provider": provider,
        "account": account,
        "ok": bool(ok),
        "status": status,
        "detail": (detail or "")[:300],
        "synced_at": now,
    }
    if not ok and cooldown_sec > 0:
        payload["retry_after"] = now + float(cooldown_sec)
    tmp = mp.with_name(f".{mp.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, mp)


def merge_chatgpt_custom_instruction(
    existing_model_msg: str | None,
    instruction: str = DSH_ACCOUNT_INSTRUCTION_TEXT,
    version: str = DSH_INSTRUCTION_VERSION,
    max_chars: int = 1480,
) -> tuple[str, bool]:
    """Return (merged_about_model_message, changed) while preserving existing user text."""
    cur = (existing_model_msg or "").strip()
    if has_dsh_instruction(cur, version):
        return cur, False
    cleaned = _OLD_DSH_BLOCK_RE.sub("", cur).strip()
    inst = (instruction or "").strip()
    if len(inst) > max_chars:
        inst = inst[:max_chars]
    if not cleaned:
        return inst, True
    sep = "\n\n"
    avail_for_existing = max(0, max_chars - len(inst) - len(sep))
    if avail_for_existing < 40:
        return inst, True
    if len(cleaned) > avail_for_existing:
        cleaned = cleaned[:avail_for_existing].rstrip()
    return f"{cleaned}{sep}{inst}", True
