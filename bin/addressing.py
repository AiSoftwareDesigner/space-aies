"""Who is a human @-message addressed to? (管理员 2026-10-22：我 @ 了谁，谁都要回答)

Rule: every bot whose Slack user id appears as <@U…> in the message is addressed,
wherever that mention sits in the sentence. A message with no bot mention, and a
group call (〔分组呼叫·…〕), is left alone (addressed() returns True) so existing
dispatch paths keep working.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MENTION = re.compile(r"<@(U[A-Z0-9]+)(?:\|[^>]*)?>")
PLAIN_AT = r"(?:@[a-zA-Z0-9_\-\u4e00-\u9fa5]+)"
JOINER = re.compile(rf"^(?:[\s,，、/&和及与跟+]|{PLAIN_AT})*$")
ASSIST = re.compile(r"^[\s,，:：]*(?:你|您)?\s*(?:也|来|也来|一起|帮忙|协助|配合|参与|帮我|帮着|负责|去沟通|去执行|去解决|去排查|直接操作)")

DELEGATE_VERBS = r"(?:让|指挥|去跟|协同|控制|交给|交由|安排|叫|由)"
NEGATION = re.compile(r"(?:不要|不用|别|不许|严禁|禁止|无需|不可|不能|没让)\s*" + DELEGATE_VERBS)
DELEGATE_PRE = re.compile(
    r"(?<![不别未无禁])" + DELEGATE_VERBS +
    r"[\s,，:：]*(?:[\u4e00-\u9fa5a-zA-Z0-9_-]{0,12}[\s,，:：]*)?$"
)
_CACHE: set | None = None


def is_delegated(s: str) -> bool:
    s = s.rstrip()
    if NEGATION.search(s):
        return False
    return bool(DELEGATE_PRE.search(s))


def bot_uids(refresh: bool = False) -> set:
    global _CACHE
    if _CACHE is not None and not refresh:
        return _CACHE
    uids: set = set()
    for f, pick in (("bots.json", lambda d: [b.get("bot_id") for b in d]),
                    ("state/bot_ids.json", lambda d: list(d.values())),
                    ("bot-groups.json", lambda d: [v.get("uid") for v in (d.get("members") or {}).values()])):
        try:
            uids |= {u for u in pick(json.loads((ROOT / f).read_text(encoding="utf-8"))) if u}
        except Exception:
            pass
    _CACHE = uids
    return uids


def addressees(text: str, uids: set | None = None) -> list[str]:
    """Every bot user id mentioned in this message ([] = no bot mentioned)."""
    uids = bot_uids() if uids is None else uids
    text = text or ""
    out: list[str] = []
    for m in MENTION.finditer(text):
        uid = m.group(1)
        if uid in uids and uid not in out:
            out.append(uid)
    return out


def addressed(text: str, my_uid: str, uids: set | None = None) -> bool:
    if not my_uid or "〔分组呼叫" in (text or ""):
        return True
    try:
        from . import group_mention_handler
        if group_mention_handler.check(text, my_uid):
            return True
    except Exception:
        try:
            import group_mention_handler
            if group_mention_handler.check(text, my_uid):
                return True
        except Exception:
            pass
    who = addressees(text, uids)
    return not who or my_uid in who
