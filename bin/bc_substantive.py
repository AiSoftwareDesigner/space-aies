#!/usr/bin/env python3
"""Shared BC reply substantive detection (denoise + first substantive line).

Used by member_impairment / report_honesty_check / backchannel so first-line
markers like「补充：」「没问题」are not missed when prefixed by emoji, bold,
empty lines, host prefixes, or status badges.
"""
from __future__ import annotations

import re

# Captain process / 催办 / 征求 — must NOT count even if body contains「补充：」
CAPTAIN_PROCESS = re.compile(
    r"【队长追问|【队长征求补充|【队长拆分|定稿清单|"
    r"请立即按拆分清单回复|尚未收到你的实质补充|对照以上清单回复|"
    r"有实质内容即受理|未回≠同意|定稿前禁止派活|"
    r"【成员失能·踢出改派】|已触发修理工旁路"
)

NOISE = re.compile(
    r"收到，正在处理|进度见下方|hourglass|还在处理|读取失败|Request Timeout|执行异常|调用失败:|^(?:无响应|未收到响应)$|"
    r"Falling back from WebSockets|Reconnecting\.\.\.\s*[45]/5|"
    r"本场辩论 bot 协作串|本场分工 bot 协作串|跟进（第一次）|跟进："
)

# Adapter / egress / recycle / raw CLI error notices — not member deliverables
SYSTEM_NOISE = re.compile(
    r"当前出口地区资格未通过|已自动触发后台出口智能自愈|自动切换到 acct|"
    r"Antigravity 账号 acct\d+ 地区资格|请稍候数秒后重试|"
    r"not eligible for Antigravity|EGRESS_HARD_FAIL|共享出口被 Google|"
    r"workspace routing discovery unauthorized|unauthorized\s*\(40[13]\)|"
    r'"type"\s*:\s*"turn\.failed"|"type"\s*:\s*"thread\.started"|token_revoked',
    re.I,
)

# Leading adornments to strip from a line before marker match
_LINE_PREFIX = re.compile(
    r"^(?:"
    r":[a-z0-9_+-]+:\s*|"  # slack emoji shortcodes
    r"[\U0001F300-\U0001FAFF\u2600-\u27BF\uFE0F]+\s*|"  # emoji
    r"🇨🇳\s*|"
    r"\*+|"  # leading bold asterisks
    r"#+\s*|"  # markdown headings
    r"[*_`~]+\s*"
    r")+"
)

_AT = re.compile(r"^(?:<@[UW][A-Z0-9]+(?:\|[^>]*)?>\s*)+")
_STATUS = re.compile(r"^(?:✅|⚠️|🔍|🟢|🟡|🔴)\s*(?:完成|卡住|待审核|PASS\s*/\s*响应确认)?\s*")

# Member deliverable markers (after denoise)
MEMBER_MARK = re.compile(
    r"^(?:补充[:：]|观点[:：]|成果[:：]|理解[:：]|没问题\b|否定表|"
    r"反驳\s*@|审核\s*@|接受\s*@|不接受\s*@|核验[:：]|纳入|不纳入)"
)

# Quoted late-reply headers & lane badges wrapped around quoted chase text
_QUOTE_HEADER_RE = re.compile(
    r"(?m)^(?:<@[UW][A-Z0-9]+(?:\|[^>]*)?>\s*)*"
    r"↩️\s*\*?回复\s+\d{1,2}:\d{2}(?:\s+的消息)?\*?\s*(?:「[^」\n]*」|（语音）)?[ \t]*"
)
_INLINE_QUOTE_RE = re.compile(
    r"↩️\s*\*?回复\s+\d{1,2}:\d{2}(?:\s+的消息)?\*?\s*(?:「[^」]*」|（语音）)?"
)
_LANE_BADGE_LINE_RE = re.compile(
    r"(?m)^(?:<@[UW][A-Z0-9]+(?:\|[^>]*)?>\s*)*(?:📌|🔀)\s*\*?(?:主路|旁路)\*?[^\n]*(?:\n|$)"
)


def strip_quote_wrappers(text: str) -> str:
    """Strip relay late-reply quote blocks (e.g. ↩️ *回复 HH:MM 的消息*「...」) & lane badges.

    Prevents CAPTAIN_PROCESS from matching inside quoted chase text when a member replies
    after >120s with actual substantive content (e.g. '没问题' / '补充：...').
    """
    s = text or ""
    if not s:
        return ""
    s = _LANE_BADGE_LINE_RE.sub("", s)
    s = _QUOTE_HEADER_RE.sub("", s)
    s = _INLINE_QUOTE_RE.sub("", s)
    return s.strip()


# Broader body search for impairment (history clear)
BODY_MARK = re.compile(
    r"补充[:：]|观点[:：]|成果[:：]|理解[:：]|没问题\b|否定表|"
    r"反驳\s*@|审核\s*@|接受\s*@|不接受\s*@|核验[:：]"
)


def denoise_line(line: str) -> str:
    """Strip adornments from one line; keep @mentions then status then body."""
    s = (line or "").strip()
    if not s:
        return ""
    # Drop pure markdown decoration lines
    if re.fullmatch(r"[*_`~\-|=#\s]+", s):
        return ""
    s = _LINE_PREFIX.sub("", s).strip()
    # Keep @mentions for require_at checks, but peel them for marker detection
    rest = _AT.sub("", s).strip()
    rest = _LINE_PREFIX.sub("", rest).strip()
    rest = _STATUS.sub("", rest).strip()
    rest = _LINE_PREFIX.sub("", rest).strip()
    return rest


def iter_content_lines(text: str) -> list[str]:
    """Non-empty content lines after stripping blank/decoration-only lines."""
    out = []
    for raw in (text or "").splitlines():
        cleaned = denoise_line(raw)
        if cleaned:
            out.append(cleaned)
    return out


def first_substantive_line(text: str) -> str:
    """First denoise'd content line (empty if none)."""
    lines = iter_content_lines(text)
    return lines[0] if lines else ""


def has_member_marker(text: str) -> bool:
    """True if any denoise'd line starts with a member deliverable marker."""
    cleaned = strip_quote_wrappers(text)
    if not cleaned:
        return False
    for line in iter_content_lines(cleaned):
        if MEMBER_MARK.search(line):
            return True
        # Also allow marker after remaining leading junk on same line
        peeled = denoise_line(line)
        if MEMBER_MARK.search(peeled):
            return True
    # Fallback: marker anywhere after full-text denoise join (prefixed blank lines)
    joined = "\n".join(iter_content_lines(cleaned))
    return bool(BODY_MARK.search(joined) and not CAPTAIN_PROCESS.search(cleaned))


def is_system_or_adapter_noise(text: str) -> bool:
    t = text or ""
    if NOISE.search(t) and not BODY_MARK.search(t):
        return True
    if SYSTEM_NOISE.search(t) and not has_member_marker(t):
        return True
    return False


def is_captain_process(text: str) -> bool:
    return bool(CAPTAIN_PROCESS.search(strip_quote_wrappers(text)))


def is_member_substantive(text: str) -> bool:
    """Shared substantive gate for honesty / impairment / bc gate."""
    t = (text or "").strip()
    if not t or t in {".", "·", "…", "收到", "好的", "ok", "OK"}:
        return False
    if is_captain_process(t):
        return False
    if is_system_or_adapter_noise(t):
        return False
    if has_member_marker(t):
        return True
    # Long non-noise member prose (impairment fallback)
    if len(t) >= 80 and not NOISE.search(t):
        return True
    return False


def looks_like_supplement_or_ok(text: str) -> bool:
    """Narrow check used by awaiting_supplements phase tracking."""
    cleaned = strip_quote_wrappers(text)
    if not cleaned or is_captain_process(cleaned):
        return False
    for line in iter_content_lines(cleaned):
        peeled = re.sub(r"^(?:[-•*]\s*|\*?意见结论\*?[:：]\s*)+", "", line).strip()
        if re.match(r"^(?:补充[:：]|没问题(?:\b|(?=[。，,！!）)」])))", peeled):
            return True
    if re.search(r"(?m)^\s*(?:<@[UW][A-Z0-9]+>\s+)*(?:✅\s*(?:完成|卡住|待审核)\s*)?补充[:：]", cleaned):
        return True
    if re.search(r"(?m)^\s*(?:<@[UW][A-Z0-9]+>\s+)*没问题\b", cleaned):
        return True
    # Catch structured OK confirmation like "答复为「没问题」" or "- 意见结论：没问题。"
    if re.search(r"(?:答复为[「『]?\s*没问题\s*[」』]?|意见结论\*?[:：]\s*没问题)", cleaned):
        return True
    return False
