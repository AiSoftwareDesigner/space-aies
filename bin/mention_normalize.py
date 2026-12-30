#!/usr/bin/env python3
"""Force Slack-native mentions. Plain @Name / truncated <@U…> never notify anyone.

管理员 2026-11-20：bot↔bot 必须原生 <@USER_ID>，字体点亮才算 @ 成功。
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Canonical leishen roster (uid must be full Slack user id)
CANON = {
    "antigravity": "U0EXAMPLE001",
    "agy": "U0EXAMPLE001",
    "chatgpt": "U0EXAMPLE002",
    "chatgpt-codex-new": "U0EXAMPLE002",
    "chatgptweb": "U0EXAMPLE006",
    "chatgpt-web": "U0EXAMPLE006",
    "cursor": "U0EXAMPLE003",
    "claude": "U0EXAMPLE004",
    "geminiweb": "U0EXAMPLE005",
    "gemini": "U0EXAMPLE005",
    "gemini-web": "U0EXAMPLE005",
    "grokbot": "U0EXAMPLE014",
    "grok": "U0EXAMPLE014",
    "deepseekweb": "U0EXAMPLE008",
    "deepseek": "U0EXAMPLE008",
    "workbuddy": "U0EXAMPLE007",
}

# Display / Slack name aliases -> canon key
ALIASES = {
    "antigravity": "antigravity",
    "antigravity-leishen": "antigravity",
    "antigravity-think16": "antigravity",  # only if same machine intent; keep separate uid below
    "agy": "antigravity",
    "chatgpt": "chatgpt",
    "chatgpt-leishen": "chatgpt",
    "chatgpt-codex-new": "chatgpt",
    "chatgpt-codex": "chatgpt",
    "chatgptweb": "chatgptweb",
    "chatgpt-web": "chatgptweb",
    "chatgpt-web1": "chatgptweb",
    "cursor": "cursor",
    "cursor-leishen": "cursor",
    "claude": "claude",
    "claude-leishen": "claude",
    "gemini": "geminiweb",
    "geminiweb": "geminiweb",
    "gemini-web": "geminiweb",
    "gemini-leishen": "geminiweb",
    "grok": "grokbot",
    "grokbot": "grokbot",
    "grok-leishen": "grokbot",
    "deepseek": "deepseekweb",
    "deepseekweb": "deepseekweb",
    "workbuddy": "workbuddy",
    "workbuddy-leishen": "workbuddy",
}

# think16 bots (different UIDs) — only match explicit -think16 suffix
THINK16 = {
    "antigravity-think16": "U0EXAMPLE012",
    "chatgpt-think16": "U0EXAMPLE018",
    "cursor-think16": "U0EXAMPLE013",
    "gemini-think16": "U0EXAMPLE019",
    "grokbot-think16": "U0EXAMPLE017",
}

_NATIVE = re.compile(r"<@([UW][A-Z0-9]+)(?:\|[^>]*)?>")
_PLAIN = re.compile(
    r"(?<![<\w])@("
    r"Antigravity-think16|ChatGPT-think16|Cursor-think16|Gemini-think16|Grokbot-think16|"
    r"Antigravity-leishen|ChatGPT-leishen|Cursor-leishen|Claude-leishen|Gemini-leishen|Grok-leishen|WorkBuddy-leishen|"
    r"ChatGPT-Codex-New|ChatGPT-Web|Gemini-Web|DeepSeek-Web|"
    r"Antigravity|ChatGPT|Cursor|Claude|Gemini|Grokbot|Grok|WorkBuddy|DeepSeek|"
    r"antigravity|chatgptweb|chatgpt|cursor|claude|geminiweb|gemini|grokbot|grok|workbuddy|deepseekweb|deepseek"
    r")\b"
)


def _roster() -> dict[str, str]:
    """Merge CANON with live captains.bot_ids / state/bot_ids.json when available."""
    out = dict(CANON)
    try:
        import captains
        for name, uid in (captains.bot_ids() or {}).items():
            if name and uid:
                out[str(name).lower()] = str(uid)
    except Exception:
        pass
    try:
        import json
        p = ROOT / "state" / "bot_ids.json"
        if p.is_file():
            for name, uid in json.loads(p.read_text(encoding="utf-8")).items():
                if name and uid and isinstance(uid, str) and uid.startswith("U"):
                    out[str(name).lower()] = uid
    except Exception:
        pass
    out.update(THINK16)
    return out


def _resolve_name(name: str, roster: dict[str, str]) -> str:
    raw = (name or "").strip()
    key = raw.lower()
    if key in THINK16:
        return THINK16[key]
    if key in roster and key in ("antigravity-think16", "chatgpt-think16", "cursor-think16", "gemini-think16", "grokbot-think16"):
        return roster[key]
    # alias table
    canon = ALIASES.get(key) or ALIASES.get(key.replace("_", "-"))
    if canon and canon in roster:
        return roster[canon]
    if key in roster:
        return roster[key]
    # fuzzy: antigravity-leishen already in aliases
    return ""


def repair_truncated_uids(text: str, roster: dict[str, str] | None = None) -> str:
    """Expand <@U0EXAMPLE020> -> <@U0EXAMPLE001> when uniquely prefix-matched."""
    roster = roster or _roster()
    uids = sorted({u for u in roster.values() if u.startswith("U")}, key=len, reverse=True)

    def fix(m: re.Match) -> str:
        uid = m.group(1)
        if len(uid) >= 11:
            return m.group(0)
        hits = [u for u in uids if u.startswith(uid)]
        if len(hits) == 1:
            return f"<@{hits[0]}>"
        return m.group(0)

    return _NATIVE.sub(fix, text or "")


def plain_at_to_native(text: str) -> str:
    """@Antigravity / @Cursor-leishen -> <@U…>."""
    if not text or "@" not in text:
        return text or ""
    roster = _roster()

    def repl(m: re.Match) -> str:
        uid = _resolve_name(m.group(1), roster)
        return f"<@{uid}>" if uid else m.group(0)

    return _PLAIN.sub(repl, text)


def normalize_mentions(text: str) -> str:
    """Idempotent: plain→native, repair truncated, keep already-native."""
    if not text:
        return text or ""
    # unescape accidental HTML
    text = text.replace("&lt;@", "<@").replace("&gt;", ">")
    text = plain_at_to_native(text)
    text = repair_truncated_uids(text)
    return text


def has_native_mention(text: str) -> bool:
    return bool(_NATIVE.search(text or ""))


if __name__ == "__main__":
    samples = [
        "@Antigravity 补充：x",
        "@Antigravity-leishen hi",
        "<@U0EXAMPLE020> truncated",
        "<@U0EXAMPLE001> already",
        "@Cursor 请审",
        "no mention",
    ]
    for s in samples:
        print(repr(s), "=>", repr(normalize_mentions(s)))
