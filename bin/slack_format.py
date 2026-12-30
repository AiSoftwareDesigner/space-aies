#!/usr/bin/env python3
"""Normalize agent replies so OpenAB's Slack `markdown` block renders them well.

OpenAB 0.10 already posts every reply as Block Kit `{"type":"markdown"}` (standard
Markdown, split at 11,900 chars) with a mrkdwn `text` fallback. Problems came from
agents writing Slack *mrkdwn* (rules told them to): `*bold*` is italic in Markdown,
`_x_` next to CJK stays literal, `<url|text>` / `•` / indented tables don't parse,
mentions inside `#` headings render as `&lt;@U..&gt;`. This accepts BOTH mrkdwn and
Markdown and outputs plain standard Markdown. Pure function; no Slack calls.
"""
from __future__ import annotations

import re
import unicodedata

FENCE = re.compile(r"^\s*(```|~~~)")
INLINE_CODE = re.compile(r"(`+)(.+?)\1")
LINK = re.compile(r"<((?:https?|file|mailto):[^|>\s]+)\|([^>]+)>")
BARE = re.compile(r"<((?:https?|mailto):[^|>\s]+)>")
BOLD2 = re.compile(r"\*\*(?=\S)(.+?)(?<=\S)\*\*")
BOLD1 = re.compile(r"(?<![*A-Za-z0-9])\*(?=[^\s*])([^*\n]+?)(?<=[^\s*])\*(?![*A-Za-z0-9])")
ITAL = re.compile(r"(?<![A-Za-z0-9_/.-])_(?=[^\s_])([^_\n]+?)(?<=[^\s_])_(?![A-Za-z0-9_/.-])")
STRIKE = re.compile(r"(?<![~\w])~(?=\S)([^~\n]+?)(?<=\S)~(?![~\w])")
HEADING = re.compile(r"^(\s{0,3})(#{1,6})\s+(.*?)\s*#*\s*$")
BULLET = re.compile(r"^(\s*)[•◦▪●·]\s+")
LIST = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")
TABLE = re.compile(r"^\s*\|.*\|\s*$")
TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$")
MAX_HEADING = 3  # never a giant H1/H2
# A line that is only bold text (optionally 【】-wrapped, optional trailing colon), short,
# no mention/code/link: render it as a section header like Antigravity's replies.
PSEUDO_HEADING = re.compile(r"^\s*\*{1,2}\s*【?([^*`<>\[\]\n]{1,40}?)】?\s*\*{1,2}\s*[:：]?\s*$")
def captain_flag(text: str) -> str:
    """Prefix 🇨🇳 when this bot ($OPENAB_BOT) is the captain of the thread being answered
    (bin/captains.py: per-thread record, else rules/CAPTAIN). Outside a bot, nothing changes.
    HARD 2026-11-23: always pass OPENAB_THREAD_TS so BC replies do not inherit another thread's flag."""
    import os
    if not text:
        return text
    try:
        import captains
        ts = os.environ.get("OPENAB_THREAD_TS") or captains.current() or None
        return captains.flag(text, ts)
    except Exception:
        return text


def _protect(line: str, fn) -> str:
    """Apply fn with inline code spans swapped for opaque tokens, so emphasis may span
    code (`*see `x` here*`) while code content is never touched."""
    codes: list[str] = []

    def stash(m):
        codes.append(m.group(0))
        return f"\x05{len(codes) - 1}\x06"

    out = fn(INLINE_CODE.sub(stash, line))
    return re.sub(r"\x05(\d+)\x06", lambda m: codes[int(m.group(1))], out)


def _punct(ch: str) -> bool:
    if ch in "\x05\x06`":
        return True
    return unicodedata.category(ch)[0] in "PS"


def _pad(s: str, op: str, cl: str) -> str:
    """CommonMark flanking: `**` next to punctuation on the inside needs whitespace or
    punctuation on the outside. CJK text has neither, so add one space only there."""
    out = []
    for i, ch in enumerate(s):
        if ch == op and i + 1 < len(s) and _punct(s[i + 1]) and i > 0 \
                and not s[i - 1].isspace() and not _punct(s[i - 1]) and s[i - 1] not in (op, cl):
            out.append(" ")
        out.append(ch)
        if ch == cl and i > 0 and _punct(s[i - 1]) and i + 1 < len(s) \
                and not s[i + 1].isspace() and not _punct(s[i + 1]) and s[i + 1] not in (op, cl):
            out.append(" ")
    return "".join(out)


def _inline(s: str) -> str:
    s = s.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")
    s = re.sub(r"(?<!!)\[([^\]]+)\]\(<?([^>)]+)>?\)", r"<\2|\1>", s)
    s = BARE.sub(r"\1", s)
    s = BOLD2.sub(r"*\1*", s)   # Slack mrkdwn uses *bold*
    s = ITAL.sub(lambda m: "\x03" + m.group(1) + "\x04", s)    # _italic_
    s = STRIKE.sub(r"~~\1~~", s)
    s = _pad(s, "\x03", "\x04")
    return s.replace("\x03", "_").replace("\x04", "_")


def normalize(text: str, captain: bool = True) -> str:
    if not text or not text.strip():
        return text
    text = text.replace("\r\n", "\n")
    lines = text.split("\n")
    out: list[str] = []
    in_fence = False
    for raw in lines:
        if FENCE.match(raw) and raw.count("```") + raw.count("~~~") == 1:
            # fences must start at column 0 on their own line
            if not in_fence and out and out[-1].strip():
                out.append("")
            out.append(raw.strip() if not in_fence else raw.strip())
            in_fence = not in_fence
            continue
        if in_fence:
            out.append(raw)
            continue
        line = raw.rstrip()
        line = BULLET.sub(lambda m: m.group(1) + "- ", line)
        ph = PSEUDO_HEADING.match(line)
        if ph:  # a bold-only line is a section title -> *Header*
            line = "*" + ph.group(1).strip().rstrip(":：").strip() + "*"
        h = HEADING.match(line)
        if h:
            title = h.group(3)
            title = title.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")
            line = "*" + _protect(title, _inline).replace("**", "").strip("* \t") + "*"
            if out and out[-1].strip():
                out.append("")
            out.append(line)
            continue
        if TABLE.match(line) or (TABLE_SEP.match(line) and out and TABLE.match(out[-1])):
            line = line.strip()
            if out and out[-1].strip() and not TABLE.match(out[-1]):
                out.append("")
            out.append(_protect(line, _inline))
            continue
        if out and TABLE.match(out[-1]) and line.strip():
            out.append("")
        if LIST.match(line) and out and out[-1].strip() and not LIST.match(out[-1]) \
                and not out[-1].startswith(" "):
            out.append("")  # Markdown needs a blank line before a list after a paragraph
        out.append(_protect(line, _inline))
    if in_fence:
        out.append("```")
    result = "\n".join(out)
    # Ensure Slack native mrkdwn rendering:
    # 1. Links: convert markdown [text](url) -> <url|text>
    result = re.sub(r"(?<!!)\[([^\]]+)\]\(<?([^>)]+)>?\)", r"<\2|\1>", result)
    # 2. Headings: Slack has no #/###; convert markdown headers to bold line *header*
    result = re.sub(r"(?m)^#{1,6}\s+(.+)$", r"*\1*", result)
    # 3. Bold: Slack mrkdwn uses *bold*, not **bold**
    result = re.sub(r"\*\*([^*]+)\*\*", r"*\1*", result)
    # 4. Clean linebreaks: eliminate <br> and <br/>
    result = re.sub(r"(?i)&lt;br\s*/?&gt;|<br\s*/?>", "\n", result)
    # 5. Clean dividers: convert markdown horizontal rules --- to an empty line
    result = re.sub(r"(?m)^-{3,}\s*$", "", result)
    result = re.sub(r"\n{3,}", "\n\n", result)
    result = result.strip("\n")
    return captain_flag(result) if captain else result


def split_for_slack(text: str, limit: int = 11000) -> list[str]:
    """Split on paragraph boundaries, keeping fences balanced and repeating a table
    header on continuation. OpenAB splits at 11,900 itself; this lets us cut cleanly
    first so no table/fence is cut mid-way."""
    if len(text) <= limit:
        return [text]
    parts, cur, fence, header = [], [], False, None
    size = 0
    for line in text.split("\n"):
        if FENCE.match(line):
            fence = not fence
        if TABLE.match(line):
            header = header or line
        elif not TABLE_SEP.match(line):
            header = None if not fence else header
        if size + len(line) + 1 > limit and cur:
            if fence:
                cur.append("```")
            parts.append("\n".join(cur))
            cur, size = (["```"] if fence else []), 0
            if header and TABLE.match(line):
                cur += [header, re.sub(r"[^|]", "-", header).replace("|-", "|-")]
        cur.append(line)
        size += len(line) + 1
    if cur:
        parts.append("\n".join(cur))
    return parts


if __name__ == "__main__":
    import sys
    print(normalize(sys.stdin.read()))
