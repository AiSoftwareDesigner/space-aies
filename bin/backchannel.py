#!/usr/bin/env python3
"""#bot-backchannel helper for the captain and members (bot-to-bot calls stay out of human threads).

  backchannel.py open <origin_channel> <origin_ts> <辩论|议题|分工|交接> "<标题>"   opener; prints thread ts + link
  backchannel.py breakdown <bc_thread_ts> "<拆分正文≥2条议题/子任务>"              captain posts split then solicits
  backchannel.py phase <origin_ts|bc_thread_ts>                                   print phase machine state
  backchannel.py say  <bc_thread_ts> "<text with <@U...>>"                        post into an opener thread (gated)
  backchannel.py read <bc_thread_ts> [--since <ts>]                               replies in that thread
  backchannel.py list <origin_ts>                                                 openers made for one human thread

Posts as the calling bot ($OPENAB_SELF / $OPENAB_BOT; --as <bot> to override).
A message counts as delivered only when Slack returns ok + ts; the script prints both.
Opener links are appended to the thread's ledger (DEBATE_ for 辩论/议题, COLLAB_ for 分工/交接).
"""
from __future__ import annotations

import argparse
import fcntl
import json
import shutil
import os
import re
import sys
import time
from pathlib import Path

ROOT = Path(os.environ.get("OPENAB_HOME") or Path(__file__).resolve().parents[1])
sys.path.insert(0, str(ROOT / "bin"))
import acp_common as ac  # noqa: E402
import captains  # noqa: E402
import bc_substantive as bcs  # noqa: E402

STATE = ROOT / "state" / "backchannel.json"
LOCK_FILE = STATE.parent / "backchannel.json.lock"
OPEN_LOCK_FILE = STATE.parent / "backchannel.open.lock"
WS = ROOT / "workspace"
KINDS = {"辩论": "DEBATE", "议题": "DEBATE", "分工": "COLLAB", "交接": "COLLAB"}


def load() -> dict:
    if STATE.is_file():
        try:
            text = STATE.read_text(encoding="utf-8").strip()
            if text:
                data = json.loads(text)
                if isinstance(data, dict) and ("threads" in data or "directories" in data):
                    return data
        except (json.JSONDecodeError, ValueError):
            try:
                shutil.copy2(STATE, STATE.parent / f"backchannel.json.bak-corrupt-{int(time.time())}")
            except OSError:
                pass
        except Exception:
            raise
    # Auto-recover from newest intact .bak* only if STATE missing, empty, or corrupted JSON
    try:
        baks = sorted(
            STATE.parent.glob("backchannel.json.bak*"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for bak in baks:
            try:
                t = bak.read_text(encoding="utf-8").strip()
                if t:
                    d = json.loads(t)
                    if isinstance(d, dict) and ("threads" in d or "directories" in d):
                        save(d)
                        return d
            except Exception:
                continue
    except Exception:
        pass
    return {}


def save(data: dict) -> None:
    if not isinstance(data, dict):
        return
    LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(LOCK_FILE, "a") as lock_fh:
        fcntl.flock(lock_fh, fcntl.LOCK_EX)
        try:
            pid = os.getpid()
            ns = time.time_ns()
            tmp = STATE.parent / f"backchannel.tmp.{pid}.{ns}"
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, STATE)
        finally:
            try:
                fcntl.flock(lock_fh, fcntl.LOCK_UN)
            except Exception:
                pass


def token_for(bot: str) -> str:
    bot = bot or os.environ.get("OPENAB_BOT") or os.environ.get("OPENAB_SELF") or ""
    if bot:
        os.environ["OPENAB_BOT"] = bot
        os.environ.pop("SLACK_BOT_TOKEN", None)
    tok = captains.my_token()
    if not tok:
        sys.exit(f"找不到 {bot or captains.my_name() or '当前 bot'} 的 Slack token")
    return tok


def channel_id() -> str:
    cid = load().get("channel_id", "")
    if not cid:
        sys.exit("state/backchannel.json 里没有 channel_id，先建 #bot-backchannel")
    return cid


def post(token: str, text: str, thread_ts: str = "", *, origin_ts: str = "") -> dict:
    try:
        import mention_normalize as mn
        text = mn.normalize_mentions(text)
    except Exception:
        pass
    try:
        import slack_format
        # Format only; flag applied below with explicit ts (BC → human origin).
        text = slack_format.normalize(text, captain=False)
    except TypeError:
        try:
            import slack_format
            text = slack_format.normalize(text, captain=False)
        except Exception:
            pass
    except Exception:
        pass
    # HARD RULE: captain posts in BC must wear 🇨🇳; resolve BC ts → human origin.
    try:
        flag_ts = thread_ts or origin_ts or captains.current() or ""
        text = captains.flag(text, flag_ts)
    except Exception:
        pass
    try:
        import mention_normalize as mn
        text = mn.normalize_mentions(text)
    except Exception:
        pass
    marker = "【更正：我不是本线程队长】"
    while (text or "").startswith(marker):
        text = text[len(marker):].lstrip()
    payload = {"channel": channel_id(), "text": text, "unfurl_links": False}
    if thread_ts:
        payload["thread_ts"] = thread_ts
    r = ac.slack_api(token, "chat.postMessage", payload)
    if not r.get("ok"):
        sys.exit(f"未送达：{r.get('error')}")
    return r


def ensure_thread_link(url: str, ts: str = "", ch: str = "") -> str:
    """Ensure Slack permalink carries ?thread_ts=...&cid=... so clicking opens the thread interior directly."""
    url = (url or "").strip()
    if not url or "thread_ts=" in url:
        return url
    ts = str(ts or "").strip()
    if not ts:
        m = re.search(r"/archives/([A-Z0-9]+)/p(\d{16,})", url)
        if m:
            if not ch:
                ch = m.group(1)
            digits = m.group(2)
            ts = f"{digits[:-6]}.{digits[-6:]}"
    ch = str(ch or channel_id() or "").strip()
    if not ts:
        return url
    sep = "&" if "?" in url else "?"
    if ch:
        return f"{url}{sep}thread_ts={ts}&cid={ch}"
    return f"{url}{sep}thread_ts={ts}"


def link(token: str, ts: str) -> str:
    ch = channel_id()
    r = ac.slack_api(token, "chat.getPermalink", {"channel": ch, "message_ts": ts}, get=True)
    url = r.get("permalink", "") if r.get("ok") else ""
    return ensure_thread_link(url, ts, ch)


def _children(data: dict, origin_ts: str) -> list:
    dir_ts = ((data.get("directories") or {}).get(origin_ts) or {}).get("thread_ts") or ""
    seen = {}
    for it in (data.get("threads") or {}).get(origin_ts) or []:
        ts = it.get("thread_ts") or ""
        if ts and ts != dir_ts:
            seen[ts] = it
    return list(seen.values())


def directory_text(origin_channel: str, origin_ts: str, children: list) -> str:
    lines = [
        "📁 目录",
        f"来源：{origin_channel}/{origin_ts}",
        "同一条人类消息串里的每一场，仍是下面自己的一条消息串。",
    ]
    if not children:
        lines.append("（还没有场次）")
    for i, c in enumerate(children, 1):
        lines.append(f"{i}. {c.get('kind')}｜{c.get('title')}｜{c.get('link') or c.get('thread_ts')}")
    return chr(10).join(lines)


def refresh_directory(token: str, data: dict, origin_channel: str, origin_ts: str) -> dict:
    data.setdefault("directories", {})
    children = _children(data, origin_ts)
    body = directory_text(origin_channel, origin_ts, children)
    cur = data["directories"].get(origin_ts) or {}
    if not cur.get("thread_ts"):
        r = post(token, body)
        url = link(token, r["ts"])
        cur = {"thread_ts": r["ts"], "link": url, "origin_channel": origin_channel}
        data["directories"][origin_ts] = cur
        save(data)
        return cur
    updated = ac.slack_api(token, "chat.update", {"channel": channel_id(), "ts": cur["thread_ts"], "text": body})
    if not updated.get("ok"):
        cur["update_error"] = updated.get("error")
    if not cur.get("link"):
        cur["link"] = link(token, cur["thread_ts"])
    data["directories"][origin_ts] = cur
    save(data)
    return cur




def is_repair_bc(entry: dict | None) -> bool:
    """Repairman side-quest BCs must never be treated as the captain main field."""
    if not isinstance(entry, dict):
        return False
    title = str(entry.get("title") or "")
    kind = str(entry.get("kind") or "")
    if "修理工" in title or title.startswith("【修理工"):
        return True
    if kind == "交接" and "修理" in title:
        return True
    # Generic repair breakdown fingerprint (3 unit/socket lines) without WebBot topics
    bd = entry.get("breakdown") or []
    if isinstance(bd, list) and bd:
        joined = " ".join(str(x) for x in bd)
        if "unit/socket" in joined and "网页发送" not in joined and "CDP" not in joined:
            if "失联" in joined or "归队" in joined or "unit_inactive" in joined:
                return True
    return False


def is_bc_thread(ts: str) -> bool:
    """True if ts is a genuine backchannel thread root, NEVER matching human origin_ts."""
    key = str(ts or "").strip()
    if not key:
        return False
    data = load()
    for bucket in (data.get("threads") or {}).values():
        for it in bucket or []:
            if isinstance(it, dict) and str(it.get("thread_ts") or "") == key:
                return True
    return False


def lookup(origin_ts: str) -> dict | None:
    """Newest opener for a human thread (full ts or stem), by wall-clock `at` then thread_ts.

    Also accepts a BC `thread_ts` (symmetry with `_find_entry`) so callers that
    pass the collaboration-thread ts do not get None / phase=unknown.

    NOTE: May return a repair BC if it is newest. Prefer lookup_main_field() for
    captain succession / duty continuity.
    """
    data = load()
    threads = data.get("threads") or {}
    origin_ts = str(origin_ts or "")
    stem = origin_ts.split(".", 1)[0]
    items = list(threads.get(origin_ts) or []) + list(threads.get(stem) or [])
    seen = {}
    for it in items:
        if not isinstance(it, dict):
            continue
        ts = it.get("thread_ts") or ""
        if ts:
            seen[ts] = it
    if not seen:
        # bc_thread_ts (or nested key): fall through to full scan
        return _find_entry(data, origin_ts)
    def _key(it: dict):
        return (str(it.get("at") or ""), str(it.get("thread_ts") or ""))
    return sorted(seen.values(), key=_key)[-1]


def lookup_main_field(origin_ts: str) -> dict | None:
    """Newest NON-repair opener for captain duty (succession / progress / resume).

    Skips 【修理工】 side-quests that share the same human origin_ts — those poisoned
    succession handoffs into repair subtasks (2026-11-22).
    """
    data = load()
    threads = data.get("threads") or {}
    origin_ts = str(origin_ts or "")
    stem = origin_ts.split(".", 1)[0]
    items = list(threads.get(origin_ts) or []) + list(threads.get(stem) or [])
    seen = {}
    for it in items:
        if not isinstance(it, dict):
            continue
        if is_repair_bc(it):
            continue
        ts = it.get("thread_ts") or ""
        if ts:
            seen[ts] = it
    if not seen:
        return None
    def _key(it: dict):
        return (str(it.get("at") or ""), str(it.get("thread_ts") or ""))
    return sorted(seen.values(), key=_key)[-1]


def leishen_mentions(token: str) -> str:
    """Full leishen roster (fallback ONLY when human did not name a temp team)."""
    me = ""
    try:
        info = ac.slack_api(token, "auth.test", {})
        me = info.get("user_id") or ""
    except Exception:
        me = ""
    try:
        groups = json.loads((ROOT / "rules" / "groups.json").read_text(encoding="utf-8"))
        members = ((groups.get("groups") or {}).get("leishen") or {}).get("members") or []
    except Exception:
        members = []
    return " ".join(f"<@{uid}>" for uid in members if uid and uid != me)


_TEMP_TEAM_MARK = re.compile(
    r"(?:"
    r"当前[的得地]?(?:团队成员|临时团队|成员)\s*(?:改为|换成|调整为|只要|只叫|为|是|有|仅限|只有|包括|[:：])|"
    r"(?:临时团队成员|临时团队|团队成员|队员|临时成员)\s*(?:改为|换成|调整为|只要|只叫|为|是|有|仅限|只有|包括|[:：])|"
    r"(?:团队|小组)\s*(?:改为|换成|调整为|只要|只叫|为|是|有|仅限|只有|包括|[:：])|"
    r"请?\s*(?:团结|带领|和|与)\s*队员"
    r")",
    re.I,
)

_APPOINT_CAPTAIN_MARK = re.compile(
    r"(?:你是队长|你当队长|你做队长|担任队长|来当队长|你是组长)",
    re.I,
)

# Subset restriction phrases (explicit list of specific members) vs broad whole-team calls ("联合你的团队成员").
_EXPLICIT_TEAM_RESTRICTION = re.compile(
    r"(?:当前[的得地]?团队成员|临时团队成员|临时团队|团队成员|队员|成员)\s*(?:改为|换成|调整为|只要|只叫|为|是|有|仅限|只有|包括|[:：])",
    re.I,
)


def _bot_uid_set() -> dict[str, str]:
    """name/alias lower -> uid, and uid -> uid."""
    out: dict[str, str] = {}
    try:
        for name, uid in (captains.bot_ids() or {}).items():
            if not uid:
                continue
            out[str(uid)] = str(uid)
            out[str(name).lower()] = str(uid)
            out[str(name).lower().replace("_", "-")] = str(uid)
    except Exception:
        pass
    # common display aliases
    aliases = {
        "antigravity-leishen": "antigravity",
        "cursor-leishen": "cursor",
        "chatgpt-leishen": "chatgpt",
        "claude-leishen": "claude",
        "chatgpt-codex-new": "chatgpt",
        "chatgpt-web": "chatgptweb",
        "chatgpt-web1": "chatgptweb",
        "chatgptweb1": "chatgptweb",
        "gemini-web": "geminiweb",
        "gemini-web1": "geminiweb",
        "geminiweb1": "geminiweb",
        "control-node-workbuddy-bot": "workbuddy",
        "workbuddy-bot": "workbuddy",
        "workbuddy-leishen": "workbuddy",
        "workbuddy-leisheng": "workbuddy",
    }
    for alias, canon in aliases.items():
        if canon in out:
            out[alias] = out[canon]
    return out


def parse_temp_team(
    human_text: str,
    token: str = "",
    *,
    exclude_uids: list[str] | None = None,
    explicit_only: bool = False,
) -> list[str]:
    """Parse human-designated temporary team UIDs from the authorizing message.

    Accepts:「当前团队成员为/改为」「队员是」「请团结队员 @A @B」and (when
    explicit_only=False and message appoints a captain via 你是队长), non-captain
    bot @s AFTER that clause. Never expands to full leishen roster.
    Returns [] if no team signal / no member @s.
    """
    text = human_text or ""
    if not text:
        return []
    try:
        import mention_normalize as mn
        text = mn.normalize_mentions(text)
    except Exception:
        pass
    exclude = set(exclude_uids or [])
    try:
        me = ""
        if token:
            me = (ac.slack_api(token, "auth.test", {}) or {}).get("user_id") or ""
        if me:
            exclude.add(me)
    except Exception:
        pass
    try:
        word = captains.detect(text)
        if word:
            ids = captains.bot_ids() or {}
            if word.startswith("<@"):
                exclude.add(word.strip("<@>"))
            else:
                key = str(word).lower().lstrip("@")
                if key in ids:
                    exclude.add(ids[key])
                for name, uid in ids.items():
                    if key.startswith(name) or name.startswith(key.split("-")[0]):
                        exclude.add(uid)
    except Exception:
        pass

    roster = _bot_uid_set()
    segment = ""
    m = _TEMP_TEAM_MARK.search(text)
    if m:
        segment = text[m.end():]
    elif not explicit_only:
        you = _APPOINT_CAPTAIN_MARK.search(text)
        if you:
            segment = text[you.end():]
        else:
            return []
    else:
        return []

    uids: list[str] = []
    seen = set()
    known_all = set()
    try:
        known_all = set(captains.known_all_bot_uid_map().keys())
    except Exception:
        known_all = set()
    leishen = set()
    try:
        groups = json.loads((ROOT / "rules" / "groups.json").read_text(encoding="utf-8"))
        leishen = set(((groups.get("groups") or {}).get("leishen") or {}).get("members") or [])
    except Exception:
        leishen = set()

    for uid in re.findall(r"<@([UW][A-Z0-9]+)(?:\|[^>]*)?>", segment):
        if uid in exclude or uid in seen:
            continue
        if uid not in roster and uid not in set(roster.values()) and uid not in leishen and uid not in known_all:
            continue
        seen.add(uid)
        uids.append(uid)
    for name in re.findall(r"(?<![<\w.])@([A-Za-z][\w\-]*)", segment):
        key = name.lower()
        uid = roster.get(key) or roster.get(key.replace("_", "-"))
        if not uid or uid in exclude or uid in seen:
            continue
        seen.add(uid)
        uids.append(uid)
    return uids

def format_member_mentions(uids: list[str], token: str = "") -> str:
    me = ""
    try:
        if token:
            me = (ac.slack_api(token, "auth.test", {}) or {}).get("user_id") or ""
    except Exception:
        me = ""
    return " ".join(f"<@{u}>" for u in uids if u and u != me)



def _team_file_items(data: dict) -> list:
    raw = data.get("members") if isinstance(data, dict) else None
    if not isinstance(raw, list) or not raw:
        raw = data.get("team") if isinstance(data, dict) else None
    return list(raw) if isinstance(raw, list) else []


def load_thread_team_lock(thread_ts: str = "", origin_ts: str = "") -> dict | None:
    """Human/captain locked roster. Prefer do_not_use_default_roster files."""
    stems = []
    for raw in (thread_ts, origin_ts):
        s = str(raw or "").strip()
        if not s:
            continue
        stems.append(s)
        stems.append(s.split(".", 1)[0])
    seen = set()
    for stem in stems:
        if not stem or stem in seen:
            continue
        seen.add(stem)
        path = WS / f"THREAD_{stem}_TEAM.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and data.get("do_not_use_default_roster"):
            return data
    return None


def locked_team_uids(thread_ts: str = "", origin_ts: str = "") -> list[str]:
    """UIDs from THREAD_*_TEAM.json. Empty if no lock file."""
    data = load_thread_team_lock(thread_ts, origin_ts)
    if not data:
        return []
    out: list[str] = []
    seen = set()
    for item in _team_file_items(data):
        if isinstance(item, dict):
            uid = str(item.get("user_id") or item.get("slack_id") or item.get("uid") or "").strip()
        else:
            uid = str(item or "").strip()
        if not uid or not uid.startswith(("U", "W")) or uid in seen:
            continue
        seen.add(uid)
        out.append(uid)
    return out


def leishen_uids() -> list[str]:
    """Canonical leishen member UIDs (ordered)."""
    try:
        groups = json.loads((ROOT / "rules" / "groups.json").read_text(encoding="utf-8"))
        return list(((groups.get("groups") or {}).get("leishen") or {}).get("members") or [])
    except Exception:
        return []


def effective_team_uids(entry: dict | None, token: str = "", *, exclude_uids: list[str] | None = None) -> list[str]:
    """Resolve the team the thread/captain actually uses.

    Priority:
      0) Sync/read THREAD_*_TEAM.json lock from Slack origin root (msgs[0] >=2 bots) or explicit directive
      1) entry.team_uids if non-empty (only when unlocked)
      2) parse_temp_team(entry.human_text)
      3) full leishen roster ONLY when root had <2 bots and no explicit clause
    """
    entry = entry or {}
    exclude = set(exclude_uids or [])
    tts = str(entry.get("thread_ts") or "")
    ots = str(entry.get("origin_ts") or "")
    och = str(entry.get("origin_channel") or "")
    try:
        captains.sync_thread_team_from_slack_root(ots or tts, och, token)
    except Exception:
        pass
    locked = locked_team_uids(tts, ots)
    locked = [u for u in locked if u and u not in exclude]
    if locked:
        return locked
    if load_thread_team_lock(tts, ots):
        return []
    stored = [u for u in (entry.get("team_uids") or []) if u and u not in exclude]
    if stored:
        return stored
    parsed = parse_temp_team(str(entry.get("human_text") or ""), token, exclude_uids=list(exclude))
    if parsed:
        return parsed
    return [u for u in leishen_uids() if u and u not in exclude]


def format_team_clause(uids: list[str]) -> str:
    """Human-readable clause so successors / repair BC keep the same roster."""
    uids = [u for u in (uids or []) if u]
    if not uids:
        return ""
    return "当前团队成员为 " + " ".join(f"<@{u}>" for u in uids)


def opener_mentions(token: str, human_text: str = "", team_uids: list[str] | None = None,
                     *, thread_ts: str = "", origin_ts: str = "", origin_channel: str = "") -> str:
    """Mentions for BC opener/solicit: explicit/locked/root team first.

    HARD RULE (管理员): human-created thread root (>=2 bot @mentions) & explicit
    member clauses define the exact team — NEVER expand to full leishen roster.
    """
    uids = list(team_uids or [])
    if not uids:
        uids = parse_temp_team(human_text, token, explicit_only=True)
    if not uids:
        try:
            captains.sync_thread_team_from_slack_root(
                origin_ts or resolve_human_origin(thread_ts) or thread_ts,
                origin_channel,
                token,
            )
        except Exception:
            pass
        uids = locked_team_uids(thread_ts, origin_ts)
    if not uids and not load_thread_team_lock(thread_ts, origin_ts):
        uids = parse_temp_team(human_text, token, explicit_only=False)
    if uids:
        return format_member_mentions(uids, token)
    if load_thread_team_lock(thread_ts, origin_ts):
        return ""
    if human_text and _EXPLICIT_TEAM_RESTRICTION.search(human_text):
        return ""
    if human_text and _APPOINT_CAPTAIN_MARK.search(human_text) and not re.search(
        r"(?:联合.*团队|带领.*团队|团队.*(?:成员|合作|讨论|辩论)|(?:团结|带领)队员|展开合作|辩论|全员|全体)", human_text
    ):
        return ""
    return leishen_mentions(token)



# 转发链会反复把 opener 前面几行拼回正文：:cn: / 原消息串：X / 任务：X / 议题：X / 目录：...
# 取标题前先把这些前缀行剥掉，否则会出现「原消息串：原消息串：…」无限叠罗汉。
_FORWARD_PREFIX = re.compile(
    r"^(?:"
    r":?cn:?\s*|"
    r"🇨🇳\s*|"
    r"(?:本场)?队长[:：\s]*|"
    r"原消息串[:：\s]*|"
    r"(?:任务|议题)(?:场)?(?:标题)?[:：\s]*|"
    r"目录[:：\s]*|"
    r"请在本消息串回复\s*|"
    r":[\w+\-]+:\s*|"
    r"[：:]\s*"
    r")",
    re.IGNORECASE
)


def _strip_forward_prefix(text: str) -> str:
    """循环剥掉转发叠加的前缀，直到不再变化（先剥后截，避免截断后剥不干净）。"""
    prev = None
    cur = (text or "").strip()
    while cur and cur != prev:
        prev = cur
        cur = _FORWARD_PREFIX.sub("", cur).strip()
        cur = re.sub(r"<@U[A-Z0-9]+>", " ", cur).strip()
    cur = re.sub(r':[a-zA-Z0-9_\-+]{1,20}$', '', cur).rstrip()
    return cur


def _one_line(text: str, limit: int = 120) -> str:
    text = re.sub(r"<@U[A-Z0-9]+>", " ", text or "")
    text = re.sub(r"^【更正：[^】]*】\s*", "", text)
    text = re.sub(r"\s+", " ", text.replace("\n", " ")).strip()
    text = _strip_forward_prefix(text)
    if "我不是本线程队长" in text:
        text = re.sub(r".*我不是本线程队长.*?[。\s]*", "", text).strip()
    if text.startswith("收到") or "进度见下方" in text:
        return ""
    if len(text) > limit:
        text = text[:limit]
        text = re.sub(r':[a-zA-Z0-9_\-+]{1,20}$', '', text).rstrip()
    return text



_PROBE_ROOT_RE = re.compile(
    r"(?:triad\s*probe|probe\s*#\d+|reply\s+exactly\s+with|smoke\s*test|^\s*(?:ping|whoami|test)\b)",
    re.I,
)
_APPOINT_CHATTER_RE = re.compile(
    r"^(?:"
    r"(?:现在|目前|下面|接下来)+(?:开始)?(?:你|您)?(?:来)?(?:担任|当|是)(?:我们的|本?场|本?线程)?队长(?:了)?|"
    r"(?:请你|请|麻烦|辛苦)*(?:作为队长)?(?:来)?(?:联合|带上|协同|组织)(?:你的)?(?:所有)?(?:团队)?(?:成员|队员|同事|伙伴)*|"
    r"(?:来|去)?(?:一起|共同)?(?:帮我)?(?:继续)?完成(?:这个|该|此)?(?:项目|任务)|"
    r"(?:这|那)?(?:就是|是)我要的|"
    r"(?:我的|具体)?需求(?:我)?(?:接[下接]?来|下面|这就|马上)?发(?:给|到)你|"
    r"(?:你|你们)?必须(?:完全)?基于(?:阅读)?源码(?:的基础上)?(?:来)?(?:帮我)?完成(?:这个)?任务|"
    r"(?:绝对|绝)?不允许胡编乱造|"
    r"我非常满意(?:当天|现在|目前)的?效果|(?:就是说)?按照我的理解|"
    r"你应该(?:很)?了解我的(?:思维方式|习惯)了?|然后呢|然后我举个例子啊"
    r")[，,。.！!：:\s]*"
)


def _clean_human_task_title(raw: str, fallback: str = "团队协作任务", max_len: int = 80) -> str:
    """Strip @mentions, emoji shortcodes, and role-appointment filler to surface real demand."""
    s = str(raw or "")
    s = re.sub(r"<@[UW][A-Z0-9]+(?:\|[^>]*)?>", " ", s)
    s = re.sub(r":[a-zA-Z0-9_\-+]+:", " ", s)
    s = re.sub(r"(?:^|\n)\s*(?:📌|🔀)\s*\*?(?:主路|旁路)\*?[^\n]*", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    if not s:
        return fallback
    # Iteratively peel leading role/appointment chatter while preserving real task core
    cur = s
    for _ in range(12):
        nxt = _APPOINT_CHATTER_RE.sub("", cur).strip(" ，,。.：:；;、")
        if nxt == cur or len(nxt) < 6:
            break
        cur = nxt
    if _APPOINT_CHATTER_RE.match(cur):
        # Look for the first sentence containing substantive domain words after chatter
        for seg in re.split(r"[。\n！？!?]+", s):
            cand = seg.strip(" ，,。.：:；;、")
            for _ in range(8):
                cand2 = _APPOINT_CHATTER_RE.sub("", cand).strip(" ，,。.：:；;、")
                if cand2 == cand:
                    break
                cand = cand2
            if len(cand) >= 8 and not _PROBE_ROOT_RE.search(cand):
                cur = cand
                break
    cur = re.sub(r"\s+", " ", cur).strip(" ，,。.：:；;、")
    if len(cur) > max_len:
        cur = cur[:max_len].rstrip(" ，,。.：:；;、")
    if cur:
        return cur
    flat = _one_line(raw)[:max_len].strip()
    return flat or fallback


def origin_thread_name(
    token: str,
    channel: str,
    origin_ts: str,
    fallback: str = "原消息串",
    *,
    human_text: str = "",
) -> str:
    """Best human topic name for this origin thread (avoids smoke probes & appointment filler)."""
    human_clean = _clean_human_task_title(human_text, fallback="", max_len=64) if human_text else ""
    if human_clean and _PROBE_ROOT_RE.search(human_clean):
        human_clean = ""
    raw = ""
    try:
        body = ac.slack_api(
            token,
            "conversations.replies",
            {"channel": channel, "ts": origin_ts, "limit": "1", "inclusive": "true"},
            get=True,
        )
        msgs = body.get("messages") or []
        raw = (msgs[0].get("text") if msgs else "") or ""
    except Exception:
        return human_clean or fallback
    root_is_probe = bool(raw and _PROBE_ROOT_RE.search(raw))
    if root_is_probe and human_clean:
        return human_clean
    candidates = []
    for line in raw.splitlines() or [raw]:
        name = _one_line(line)
        if not name:
            continue
        if name.startswith("收到") or "进度见下方" in name or "我不是本线程队长" in name:
            continue
        if is_process_nest_text(name) or _PROBE_ROOT_RE.search(name):
            continue
        candidates.append(name)
    if human_clean and (not candidates or _APPOINT_CHATTER_RE.match(candidates[0])):
        return human_clean
    if candidates:
        return _clean_human_task_title(candidates[0], fallback=human_clean or fallback, max_len=64)
    if human_clean:
        return human_clean
    name = _one_line(raw)
    if is_process_nest_text(name) or _PROBE_ROOT_RE.search(name):
        return fallback
    return _clean_human_task_title(name, fallback=fallback, max_len=64) if name else fallback




# ---- phase machine (管理员 2026-11-20：先拆再征求补充，禁止跳步) ----
# awaiting_breakdown → awaiting_supplements → finalized → (debate/dispatch)
PHASE_AWAITING_BREAKDOWN = "awaiting_breakdown"
PHASE_AWAITING_SUPPLEMENTS = "awaiting_supplements"
PHASE_FINALIZED = "finalized"
PHASE_ORDER = {
    PHASE_AWAITING_BREAKDOWN: 0,
    PHASE_AWAITING_SUPPLEMENTS: 1,
    PHASE_FINALIZED: 2,
}

_BREAKDOWN_LINE = re.compile(
    r"^\s*(?:[-*•]\s*)?(?:议题|子任务|任务)\s*(?:[:：])\s*(?:#?\d+[.)、．]\s*)?(\S.+?|\S)\s*$"
)
_BREAKDOWN_NUM = re.compile(
    r"^\s*(?:[-*•]\s*)?(?:议题|子任务|任务)\s*([一二三四五六七八九十\d]+)(?:[.、:：)\s])\s*(\S.+?|\S)\s*$"
)
_SOLICIT_MARK = re.compile(r"请在本消息串回复|整段[「『]?没问题|征求补充")



_AT_RE = re.compile(r"<@U[A-Z0-9]+>")



def resolve_human_origin(key: str) -> str:
    """Map a BC thread_ts back to the human origin_ts (walk nested opens).

    Also maps directory-only thread_ts (folders that never got a threads[] entry).
    """
    key = str(key or "")
    if not key:
        return ""
    data = load()
    stem = key.split(".", 1)[0]
    # Directory map: human origin → {thread_ts: directory_or_opener_ts}
    for origin, meta in (data.get("directories") or {}).items():
        if not isinstance(meta, dict):
            continue
        dts = str(meta.get("thread_ts") or "")
        if dts == key or (stem and dts.startswith(stem)):
            return str(origin)
    seen = set()
    cur = key
    for _ in range(8):
        if cur in seen:
            break
        seen.add(cur)
        entry = _find_entry(data, cur)
        if not entry:
            break
        # If cur is this entry's thread_ts, climb to origin_ts
        if str(entry.get("thread_ts") or "") == cur or str(entry.get("thread_ts") or "").startswith(cur.split(".", 1)[0]):
            origin = str(entry.get("origin_ts") or "")
            if origin and origin != cur:
                cur = origin
                continue
        # If cur matches an origin bucket, keep it
        break
    return cur


def find_field_by_task_msg(origin_ts: str, task_msg_ts: str, kind: str = "") -> dict | None:
    """Find ANY existing BC field (including finalized/superseded) created for this exact task_msg_ts."""
    origin_ts = str(origin_ts or "")
    task_msg_ts = str(task_msg_ts or "")
    if not (origin_ts and task_msg_ts):
        return None
    data = load()
    threads = data.get("threads") or {}
    stem = origin_ts.split(".", 1)[0]
    compound = f"{origin_ts}:{task_msg_ts}"
    seen_ts = set()
    candidates = []
    for k in (compound, origin_ts, stem):
        if not k:
            continue
        for it in threads.get(k) or []:
            if not isinstance(it, dict):
                continue
            bts = str(it.get("thread_ts") or "")
            if not bts or bts in seen_ts:
                continue
            if str(it.get("task_msg_ts") or "") != task_msg_ts and k != compound:
                continue
            seen_ts.add(bts)
            candidates.append(it)
    if not candidates:
        return None
    if kind:
        same_kind = [c for c in candidates if c.get("kind") == kind]
        if same_kind:
            candidates = same_kind
    # Prefer non-superseded, then newest
    candidates.sort(key=lambda x: (
        0 if str(x.get("phase") or "") == "superseded" else 1,
        str(x.get("breakdown_at") or x.get("at") or x.get("thread_ts") or ""),
    ))
    return candidates[-1]


def find_active_field(origin_ts: str, kind: str = "", task_msg_ts: str = "") -> dict | None:
    """Reuse non-finalized field for same human origin (stop spam opens).
    If task_msg_ts is provided, check both compound key and origin_ts/stem buckets."""
    origin_ts = str(origin_ts or "")
    if not origin_ts:
        return None
    data = load()
    threads = data.get("threads") or {}
    if task_msg_ts:
        compound = f"{origin_ts}:{task_msg_ts}"
        stem = origin_ts.split(".", 1)[0]
        seen_ts = set()
        candidates = []
        for k in (compound, origin_ts, stem):
            if not k:
                continue
            for it in threads.get(k) or []:
                if not isinstance(it, dict):
                    continue
                bts = str(it.get("thread_ts") or "")
                if not bts or bts in seen_ts:
                    continue
                if k != compound and str(it.get("task_msg_ts") or "") != str(task_msg_ts):
                    continue
                if kind and it.get("kind") != kind:
                    continue
                ph = str(it.get("phase") or PHASE_AWAITING_BREAKDOWN)
                if ph in (PHASE_FINALIZED, "superseded"):
                    continue
                seen_ts.add(bts)
                candidates.append(it)
        if candidates:
            candidates.sort(key=lambda x: str(x.get("breakdown_at") or x.get("at") or x.get("thread_ts") or ""))
            return candidates[-1]
        return None
    data = load()
    stem = origin_ts.split(".", 1)[0]
    candidates = []
    for k in {origin_ts, stem}:
        for it in (data.get("threads") or {}).get(k) or []:
            if not isinstance(it, dict):
                continue
            if kind and it.get("kind") != kind:
                continue
            ph = str(it.get("phase") or PHASE_AWAITING_BREAKDOWN)
            if ph in (PHASE_FINALIZED, "superseded"):
                continue
            candidates.append(it)
    if not candidates:
        return None
    # newest by breakdown_at / at / thread_ts
    candidates.sort(key=lambda x: str(x.get("breakdown_at") or x.get("at") or x.get("thread_ts") or ""))
    return candidates[-1]


def record_supplement(bc_or_origin: str, text: str, by: str = "") -> dict:
    """Ledger a member supplement; used to gate 定稿."""
    entry = _find_entry(load(), bc_or_origin)
    if not entry:
        return {"ok": False, "error": "unknown"}
    recs = list(entry.get("supplements") or [])
    recs.append({
        "by": by or "",
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "preview": (text or "").strip()[:240],
        "has_at": require_at_mention(text or ""),
    })
    entry["supplements"] = recs[-30:]
    _save_entry(entry)
    return {"ok": True, "n": len(entry["supplements"])}


def record_inclusion(bc_or_origin: str, text: str, by: str = "") -> dict:
    """Ledger captain 纳入/不纳入 decisions."""
    entry = _find_entry(load(), bc_or_origin)
    if not entry:
        return {"ok": False, "error": "unknown"}
    recs = list(entry.get("inclusions") or [])
    recs.append({
        "by": by or "",
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "preview": (text or "").strip()[:400],
    })
    entry["inclusions"] = recs[-20:]
    _save_entry(entry)
    return {"ok": True, "n": len(entry["inclusions"])}


def inclusion_ready(bc_or_origin: str) -> dict:
    """定稿 requires: phase>=awaiting_supplements AND (no supplements yet OR ≥1 纳入记录)."""
    entry = _find_entry(load(), bc_or_origin) or {}
    phase = str(entry.get("phase") or PHASE_AWAITING_BREAKDOWN)
    sups = entry.get("supplements") or []
    incs = entry.get("inclusions") or []
    # Also accept inline 纳入 in checklist text later
    ok = PHASE_ORDER.get(phase, 0) >= PHASE_ORDER[PHASE_AWAITING_SUPPLEMENTS]
    if not ok:
        return {"ok": False, "reason": "need_breakdown", "phase": phase, "supplements": len(sups), "inclusions": len(incs)}
    if sups and not incs:
        return {"ok": False, "reason": "need_inclusion_decisions", "phase": phase, "supplements": len(sups), "inclusions": 0,
                "hint": "已有成员补充，队长必须先逐条写「纳入/不纳入」+理由，再发定稿清单"}
    return {"ok": True, "phase": phase, "supplements": len(sups), "inclusions": len(incs)}


def require_at_mention(text: str) -> bool:
    """Bot↔bot reply must @ someone — first *content* line should @ a BOT (never a human).

    Skip blank / emoji / markdown-decoration lines so icon/bold prefixes do not
    trip missing_at_mention (shared with bc_substantive denoise).
    """
    raw = text or ""
    if not _AT_RE.search(raw):
        return False
    all_bots = set()
    try:
        import captains
        all_bots = set((captains.bot_ids() or {}).values())
    except Exception:
        pass
    for line in raw.splitlines():
        s = line.strip()
        if not s:
            continue
        # Adornment-only / decoration lines are not the reply head
        peeled = bcs.denoise_line(s)
        if not peeled and not _AT_RE.search(s):
            continue
        m = re.search(r"<@(U[A-Z0-9]+)>", s) or re.search(r"<@(U[A-Z0-9]+)>", peeled)
        if m:
            uid = m.group(1)
            # Must be a bot! If human, return False so caller auto-fixes to captain
            if all_bots and uid not in all_bots:
                return False
            return True
        # Non-adornment content without @ → fail
        if peeled:
            return False
        continue
    return False


def ensure_at_prefix(text: str, uid: str) -> str:
    try:
        import mention_normalize as mn
        text = mn.normalize_mentions(text or "")
    except Exception:
        pass
    """Ensure first non-empty line starts with <@uid> — hard rule for BC replies."""
    text = text or ""
    if not uid:
        return text
    tag = f"<@{uid}>"
    all_bots = set()
    try:
        import captains
        all_bots = set((captains.bot_ids() or {}).values())
    except Exception:
        pass
    lines_t = text.splitlines() or [text]
    # already first-line @ anyone?
    for i, line in enumerate(lines_t):
        s = line.strip()
        if not s:
            continue
        m_at = re.search(r"<@(U[A-Z0-9]+)>", s)
        if m_at:
            existing_uid = m_at.group(1)
            # If the mention is to a human (e.g. Project Maintainer), replace it with the bot target!
            if all_bots and existing_uid not in all_bots:
                lines_t[i] = line.replace(f"<@{existing_uid}>", tag, 1)
                return "\n".join(lines_t)
            return text
        s_clean = re.sub(r"^(?:\s|:cn:|:flag-cn:|🇨🇳|[\U0001F1E6-\U0001F1FF]{2}|[\U0001F300-\U0001FAFF\u2600-\u27BF]|[*•\-])+", "", s).strip()
        if s_clean.startswith("<@U") or _AT_RE.match(s_clean) or re.match(r"^[^\S\r\n]*<@U[A-Z0-9]+>", s_clean) or tag in s:
            return text
        # insert tag at this first content line (after any flag/emoji prefix if present)
        m_lead = re.match(r"^((?:\s|:cn:|:flag-cn:|🇨🇳|[\U0001F1E6-\U0001F1FF]{2}|[\U0001F300-\U0001FAFF\u2600-\u27BF]|[*•\-])+\s*)(.*)$", line)
        if m_lead:
            pfx, rest = m_lead.groups()
            lines_t[i] = f"{pfx.rstrip()} {tag} {rest.lstrip()}"
        else:
            lines_t[i] = f"{tag} {line.lstrip()}"
        return "\n".join(lines_t)
    return f"{tag} {text.lstrip()}"


def _find_entry(data: dict, key: str) -> dict | None:
    """Find opener entry by human origin_ts or bc thread_ts."""
    key = str(key or "")
    if not key:
        return None
    threads = data.get("threads") or {}
    stem = key.split(".", 1)[0]
    best = None
    for bucket in list(threads.values()):
        for it in bucket or []:
            if not isinstance(it, dict):
                continue
            if it.get("thread_ts") == key:
                return it
            if it.get("origin_ts") == key or (stem and str(it.get("origin_ts") or "").startswith(stem)):
                best = it
    # also search by origin bucket key
    for k in (key, stem):
        items = threads.get(k) or []
        if items:
            best = items[-1]
    return best


def _save_entry(entry: dict) -> None:
    ts = entry.get("thread_ts") or ""
    if not ts:
        return
    LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(LOCK_FILE, "a") as lock_fh:
        fcntl.flock(lock_fh, fcntl.LOCK_EX)
        try:
            data = load()
            changed = False
            for bucket in (data.get("threads") or {}).values():
                for i, it in enumerate(bucket or []):
                    if isinstance(it, dict) and it.get("thread_ts") == ts:
                        bucket[i] = entry
                        changed = True
            if changed:
                pid = os.getpid()
                ns = time.time_ns()
                tmp = STATE.parent / f"backchannel.tmp.{pid}.{ns}"
                tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
                os.replace(tmp, STATE)
        finally:
            try:
                fcntl.flock(lock_fh, fcntl.LOCK_UN)
            except Exception:
                pass


def parse_breakdown(text: str) -> list[str]:
    """Extract captain split items. Need labeled 议题/子任务/任务 lines; >=2 to pass gate."""
    items: list[str] = []
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        m = _BREAKDOWN_NUM.match(line) or _BREAKDOWN_LINE.match(line)
        if not m:
            continue
        body = (m.group(m.lastindex) or "").strip()
        # drop pure solicit / meta lines
        if _SOLICIT_MARK.search(body) or body in ("没问题",):
            continue
        if not body:
            continue
        if body not in items:
            items.append(body)
    return items


def phase_of(key: str) -> str:
    entry = _find_entry(load(), key) or {}
    return str(entry.get("phase") or PHASE_AWAITING_BREAKDOWN)


def require_phase(key: str, min_phase: str) -> dict:
    """Return {ok, phase, entry} — ok False if current phase < min_phase."""
    entry = _find_entry(load(), key)
    cur = str((entry or {}).get("phase") or PHASE_AWAITING_BREAKDOWN)
    ok = PHASE_ORDER.get(cur, 0) >= PHASE_ORDER.get(min_phase, 0)
    return {"ok": ok, "phase": cur, "entry": entry, "need": min_phase}


def _is_repair_request(title: str = "", human_text: str = "") -> bool:
    """True when opening a repairman side thread rather than a captain task field."""
    t = str(title or "").strip()
    h = str(human_text or "")
    return ("修理工" in t or t.startswith("【修理工") or "修理工旁路" in h)


def opener_text(token: str, origin_channel: str, origin_ts: str, kind: str, title: str, directory: dict,
                 *, items: list[str] | None = None, human_text: str = "", team_uids: list[str] | None = None) -> str:
    """Open field. If items provided, opener ALREADY contains captain split + solicit (instant)."""
    mentions = opener_mentions(
        token, human_text=human_text, team_uids=team_uids,
        origin_ts=origin_ts, origin_channel=origin_channel,
    )
    if _is_repair_request(title, human_text):
        lines = ["🔧 【修理工旁路·非队长场】"]
        if mentions:
            lines.append(mentions)
        lines.append("原消息串：" + origin_thread_name(token, origin_channel, origin_ts))
        lines.append(f"修理场标题：{title}")
        lines.append("目录：" + (directory.get("link") or directory.get("thread_ts") or ""))
        lines.append("阶段：repairing（修理工单独排查中，禁止全员组队/拆分/签字）")
        return "\n".join(lines)
    label = "子任务" if kind in ("分工", "交接") else "议题"
    field = "任务场" if kind in ("分工", "交接") else "议题场"
    lines = []
    # Always name the captain with 🇨🇳 so humans can see who leads this BC field.
    try:
        rec = captains.designated(origin_ts) or captains.captain(origin_ts) or {}
        cap_uid = str(rec.get("user_id") or "")
        cap_name = str(rec.get("name") or "")
        if not cap_uid and cap_name:
            cap_uid = str((captains.bot_ids() or {}).get(cap_name) or "")
        if cap_uid:
            lines.append(f"🇨🇳 本场队长：<@{cap_uid}>")
        elif cap_name:
            lines.append(f"🇨🇳 本场队长：{cap_name}")
    except Exception:
        pass
    # When awaiting real captain breakdown (instant_breakdown=False), avoid premature @pings
    # in the opener so teammates are woken only when real subtasks are published via post_breakdown().
    if items and len(items) >= 2:
        if mentions:
            lines.append(mentions)
    else:
        uids = list(team_uids or []) or locked_team_uids("", origin_ts) or parse_temp_team(human_text, token)
        if uids:
            rev = {v: k for k, v in (captains.bot_ids() or {}).items()}
            names_lbl = "、".join(rev.get(u, u) for u in uids)
            lines.append(f"待命成员（待队长拆分后 @ 通知入场）：{names_lbl}")
    lines.append("原消息串：" + origin_thread_name(token, origin_channel, origin_ts, human_text=human_text))
    lines.append(f"{field}标题：{title}")
    lines.append("目录：" + (directory.get("link") or directory.get("thread_ts") or ""))
    if items and len(items) >= 2:
        lines.append("阶段：awaiting_supplements（队长拆分已发出·请补充）")
        lines.append("【队长拆分·开场即发】")
        for i, it in enumerate(items, 1):
            body = it.split("：", 1)[-1] if "：" in it else it
            lines.append(f"{label}{i}：{body}")
        lines.append(
            "请对照以上清单回复「补充：…」（只写队长没覆盖的项）或整段「没问题」。"
            "有实质内容即受理；队长会逐条写纳入/不纳入+理由。未回≠同意。"
            "定稿前禁止派活/开辩；人类串不发未定稿长结论。"
        )
    else:
        lines.append("阶段：awaiting_breakdown（队长正在研读需求与源码，即将发出真实拆分）")
        lines.append("【说明】队长完成需求与源码研读后，将在此协作串发出真实子任务拆解并 @ 通知成员开始补充。")
    return "\n".join(lines)



def _announce_in_human(token: str, origin_channel: str, origin_ts: str, home_link: str,
                         kind: str = "", title: str = "", *, role: str = "", force: bool = False) -> str:
    """Every new BC field must leave a clickable permalink in the human thread with 3-part numbering.

    role: captain_main | repair_side | "" (legacy)
    """
    if not (token and origin_channel and origin_ts and home_link) or origin_channel in ("", "unknown"):
        return ""
    stamp_key = f"{origin_ts}|{home_link}"
    data = load()
    announced = data.setdefault("human_announced", {})
    if not force and announced.get(stamp_key):
        return str(announced[stamp_key] or "")
    kind = kind or "协作"
    title = (title or "").strip()[:60]
    if ":" in title:
        last_c = title.rfind(":")
        if last_c != -1 and not title[last_c:].endswith(":") and " " not in title[last_c:]:
            title = title[:last_c].rstrip()
    is_repair = role == "repair_side" or "修理工" in title or title.startswith("【修理工")

    home_link = ensure_thread_link(home_link)
    dir_info = (data.get("directories") or {}).get(origin_ts) or (data.get("directories") or {}).get(origin_ts.split(".", 1)[0]) or {}
    dir_link = ensure_thread_link(str(dir_info.get("link") or ""), str(dir_info.get("thread_ts") or ""))

    if is_repair:
        body = (
            "2) 修理工旁路串（非主题·只修 bot，不是人类任务讨论）：\n"
            f"<{home_link}|点击进入修理工旁路串>\n"
            + ((("标题：" + title + "\n") if title else ""))
            + "本链接不是队长主场。主题讨论请看「1. 本次专属协作串」。"
        )
    else:
        lines = [
            "🇨🇳 *【队长接单与消息串导航】*",
            "",
            f"1. *本次任务专属协作串（团队{kind}）：*",
            f"   🔗 <{home_link}|点击进入 #bot-backchannel 专属协作串>",
            f"   • *当前事项*：{title}",
            f"   • *当前阶段*：方案拆解与成员对抗质询中",
            f"   • *说明*：队长带领团队在此展开技术质询、方案碰撞与分工，不干扰主线程",
            "",
        ]
        lines.extend([
            "2. *人类指挥主线程（当前窗口）：*",
            "   • *说明*：管理员发布最高指令、审查最终定稿与验收交付的唯一正式出口",
        ])
        body = "\n".join(lines)

    try:
        import slack_format
        body = slack_format.normalize(body)
    except Exception:
        pass
    # Guard: if origin_ts is non-10-digit synthetic (e.g. 17955186664.999001) or deleted in Slack,
    # Slack chat.postMessage silently drops thread_ts and creates a brand-new top-level thread on the human channel!
    ts_s = str(origin_ts or "").strip()
    if not re.fullmatch(r"\d{10}\.\d+", ts_s):
        return ""
    try:
        chk = ac.slack_api(
            token,
            "conversations.replies",
            {"channel": origin_channel, "ts": ts_s, "limit": 1},
            get=True,
        )
        msgs = (chk or {}).get("messages") or []
        if not (chk or {}).get("ok") or not msgs:
            return ""
        root = msgs[0] if isinstance(msgs[0], dict) else {}
        if root.get("subtype") == "tombstone" or root.get("text") == "This message was deleted.":
            return ""
    except Exception:
        return ""
    try:
        r = ac.slack_api(
            token,
            "chat.postMessage",
            {"channel": origin_channel, "thread_ts": ts_s, "text": body, "unfurl_links": False, "unfurl_media": False},
        )
    except Exception:
        return ""
    if not r.get("ok"):
        return ""
    announced[stamp_key] = str(r.get("ts") or "")
    data["human_announced"] = announced
    save(data)
    return announced[stamp_key]


# Bot process / status / nested-assignment text that must NEVER spawn a new BC field
# or feed seed_breakdown_from_human (Issue2 · dual-layer rewrite / process-sentence nesting).
_PROCESS_NEST_RE = re.compile(
    r"催办已收到|卡住|⚠️|本场协作证据不足|补充(?:项|意见|建议|内容|说明)?[:：]|观点[:：]|成果[:：]|核对身份|身份确认|身份是|身份仍是|"
    r"这一轮处理失败|地区资格未通过|出口地区|后台出口智能自愈|智能自愈|自动切换到|换号重试|white_check_mark|✅|❌|"
    r"待审核|已完成|未完成|"
    r"上下文已满|会话失效|自动开新会话继续|当前模型账号鉴权失效|当前模型容量紧张|这条线程的会话出了问题|"
    r"队长点名要补充意见|队长拆分已发出|队长已指派|命中团队协作|"
    r"我先(?:读取|查|看|分析|理解|评估|检查|排查|写|跑|做|学习|整理|加载)|"
    r"只做范围评估|不提前展开|不提前排查|不提前修复|遵循规范|待纳入|已受理|完成入账|"
    r"核对本串记忆|加载《?团队辩论合作|加载团队协作技能|"
    r"对照以上清单回复|对照队长拆分|再回[「\"]?补充|给出带证据的排查|"
    r"【队长追问·催办】|尚未收到你的实质补充|:leftwards_arrow_with_hook:|_nghost|"
    r"旁路\s*(?:\n|\s)*问题[:：]|回答[:：]\s*(?:出错|Command\s*\[)|"
    r"timed out after \d+ seconds|Agent exceeded hard timeout|All agent sessions are in use"
)


def is_process_nest_text(text: str) -> bool:
    """True when text is bot process/status/assignment nesting, not a human origin topic."""
    t = (text or "").strip()
    if not t:
        return False
    if t in ("团队过程", "团队协作任务"):
        return True
    return bool(_PROCESS_NEST_RE.search(t))


def seed_breakdown_from_human(human_text: str, kind: str = "分工") -> list[str]:
    """Code-owned initial split derived directly from human instruction."""
    label = "子任务" if kind in ("分工", "交接") else "议题"
    text = (human_text or "").strip()
    # Refuse to invent pseudo-tasks from process/status nesting sentences.
    if is_process_nest_text(text):
        return []

    # 1. Try split by numbered points (inline or newline, e.g. （1）... （2）... or 1. ... 2. ...)
    parts = re.split(r'(?:^|[\s\n；;。！!])(?:[（(][\d一二三四五六七八九十]+[)）]|\d+[.、)）]|(?:第[一二三四五六七八九十\d]+[条点个部面]))\s*', text)
    extra = []
    if len(parts) >= 2:
        for p in parts[1:]:
            p = re.sub(r'^[：:\s]+', '', p).strip()
            p_clean = re.sub(r'<@U[A-Z0-9]+>', '', p).strip()
            first_sentence = re.split(r'[。\n]', p_clean)[0].strip()
            item_text = first_sentence if len(first_sentence) >= 6 else p_clean[:120]
            if len(item_text) >= 4 and item_text not in extra:
                extra.append(item_text)

    # 2. Try line-based bullet points
    if not extra:
        for line in text.splitlines():
            line = line.strip()
            m = re.match(r"^(?:[-*•]|\d+[.)、]|[（(]?[一二三四五六七八九十\d]+[)）、.])\s*(.+)$", line)
            if m:
                b = m.group(1).strip()
                if len(b) >= 4 and b not in extra:
                    extra.append(b)

    if extra:
        items = [f"{label}：{b}" for b in extra[:6]]
        if len(items) < 2:
            items.append(f"{label}：对照现状给出可验收的落地与修复步骤")
        return items

    # Fallback when no structured points: derive from actual human text
    lead = re.sub(r"<@U[A-Z0-9]+>", "", text)
    lead = re.sub(r"^(?:你是队长|请你联合|帮我解决|深入研究|调查一下|尽快)*[，,：:\s]*", "", lead).strip()
    topic = lead[:60] if lead else "核心任务"
    return [
        f"{label}：定位与排查「{topic}」根因（含日志/物理链路/状态）",
        f"{label}：制定并实施修复方案，完成真机闭环验收",
    ]


def auto_breakdown_after_open(opened: dict, human_text: str, bot: str = "") -> dict:
    """If opener is awaiting_breakdown, immediately post seeded split + solicit."""
    if not opened or not opened.get("thread_ts"):
        return {"ok": False, "error": "no_open"}
    if opened.get("phase") and opened.get("phase") != PHASE_AWAITING_BREAKDOWN:
        # already moved on
        if opened.get("breakdown"):
            return {"ok": True, "skipped": True, "phase": opened.get("phase"), "breakdown": opened.get("breakdown")}
    kind = "分工"
    # recover kind from entry
    entry = _find_entry(load(), opened["thread_ts"]) or {}
    kind = str(entry.get("kind") or kind)
    lines = seed_breakdown_from_human(human_text, kind)
    body = "【队长拆分·代码强制首发】\n" + "\n".join(lines)
    return post_breakdown(opened["thread_ts"], body, bot=bot, post_solicit=True)


def ensure_open(origin_channel: str, origin_ts: str, kind: str, title: str, bot: str = "", *,
                force_new: bool = True, human_text: str = "", instant_breakdown: bool = True,
                team_uids: list[str] | None = None, task_msg_ts: str = "") -> dict:
    """Open a NEW BC Slack thread for this team/debate field (管理员：每场新开).

    Instantly seeds captain split + solicit in the same call.
    Never accepts a BC thread_ts as origin — resolves to human origin_ts first.
    Dedupe only: identical open within 90s (double-fire), or force_new=False explicit reuse.
    Placeholder titles「团队过程」never open a nested field.
    """
    if kind not in KINDS:
        raise ValueError(f"bad kind {kind}")
    origin_ts = resolve_human_origin(str(origin_ts or ""))
    t0 = time.time()
    data = load()
    raw_safe = (title or "团队任务").strip().replace("\n", " ")
    # Clean complete Slack emoji sequences from end or start (e.g. :white_check_mark:, :warning:)
    raw_safe = re.sub(r'(?:\s*:[a-zA-Z0-9_\-+]+:)+$', '', raw_safe).strip()
    raw_safe = re.sub(r'^(?::[a-zA-Z0-9_\-+]+:\s*)+', '', raw_safe).strip()
    if is_process_nest_text(raw_safe) or _is_repair_request(raw_safe, human_text):
        safe_title = raw_safe[:80].strip()
    else:
        safe_title = _clean_human_task_title(raw_safe or human_text or "团队任务", fallback="团队协作任务", max_len=80)
    if re.search(r"本场协作证据不足|阶段=`?[a-z_]+`?|（非队长不得加队长旗标）", safe_title):
        safe_title = "团队协作任务"
    if ":" in safe_title:
        last_c = safe_title.rfind(":")
        if last_c != -1 and not safe_title[last_c:].endswith(":") and " " not in safe_title[last_c:]:
            safe_title = safe_title[:last_c].rstrip()
    tok = token_for(bot)
    is_repair = _is_repair_request(title or safe_title, human_text or "")
    # Probe title + human_text: process nesting may hide in either (safe_title is truncated).
    # Repairman side openers carry explicit repair instructions and must keep their repair title intact.
    is_bot_status_title = False if is_repair else bool(
        safe_title in ("团队过程",)
        or is_process_nest_text(safe_title)
        or is_process_nest_text(title or "")
        or is_process_nest_text(human_text or "")
    )
    # If title/human_text was a bot status monologue, attempt to recover human origin title from Slack thread
    if is_bot_status_title and origin_channel and origin_ts:
        try:
            recovered = origin_thread_name(tok, origin_channel, origin_ts)
            if recovered and not is_process_nest_text(recovered) and recovered != "原消息串":
                safe_title = re.sub(r'(?:\s*:[a-zA-Z0-9_\-+]+:)+$', '', recovered).strip()[:80]
                is_bot_status_title = False
                human_text = recovered
        except Exception:
            pass
    # Block seed reflux: never feed process/status sentences into instant_breakdown.
    if is_bot_status_title:
        seed_src = ""
        items = []
        if safe_title not in ("团队过程", "团队协作任务") and is_process_nest_text(safe_title):
            safe_title = "团队协作任务"
    else:
        seed_src = human_text or title or safe_title
        items = seed_breakdown_from_human(seed_src, kind) if (instant_breakdown and not is_repair) else []

    OPEN_LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(OPEN_LOCK_FILE, "a") as _open_lock_fh:
        fcntl.flock(_open_lock_fh, fcntl.LOCK_EX)
        try:
            return _ensure_open_locked(
                origin_channel, origin_ts, kind, title, bot,
                force_new=force_new, human_text=human_text,
                instant_breakdown=instant_breakdown, team_uids=team_uids,
                task_msg_ts=task_msg_ts, t0=t0, safe_title=safe_title,
                tok=tok, is_bot_status_title=is_bot_status_title,
                seed_src=seed_src, items=items,
            )
        finally:
            try:
                fcntl.flock(_open_lock_fh, fcntl.LOCK_UN)
            except Exception:
                pass


def _ensure_open_locked(
    origin_channel: str, origin_ts: str, kind: str, title: str, bot: str = "", *,
    force_new: bool = True, human_text: str = "", instant_breakdown: bool = True,
    team_uids: list[str] | None = None, task_msg_ts: str = "",
    t0: float = 0.0, safe_title: str = "", tok: str = "",
    is_bot_status_title: bool = False, seed_src: str = "", items: list | None = None,
) -> dict:
    data = load()
    items = items or []
    # Exact task_msg_ts dedupe across ALL phases: same human Slack message never spawns >1 BC field
    if task_msg_ts:
        exact_prev = find_field_by_task_msg(origin_ts, task_msg_ts, kind=kind)
        if exact_prev and exact_prev.get("thread_ts"):
            url = exact_prev.get("link") or ""
            return {
                "ok": True,
                "thread_ts": exact_prev.get("thread_ts", ""),
                "link": url,
                "created": False,
                "title": exact_prev.get("title") or safe_title,
                "phase": exact_prev.get("phase") or PHASE_AWAITING_BREAKDOWN,
                "breakdown": exact_prev.get("breakdown") or [],
                "reused": True,
                "elapsed_ms": int((time.time() - t0) * 1000),
            }
    active = find_active_field(origin_ts, kind, task_msg_ts=task_msg_ts)

    # Never let redirect placeholder or bot status reply spawn nested BC.
    # Anti-penetration: when same-kind active is empty (kind mismatch / all finalized),
    # reuse any non-finalized field, else lookup(origin), else hard-block.
    if is_bot_status_title:
        host = (
            active
            or find_active_field(origin_ts, "")
            or lookup(origin_ts)
        )
        if host:
            return {
                "ok": True, "thread_ts": host.get("thread_ts", ""), "link": host.get("link") or "",
                "created": False, "title": host.get("title") or safe_title,
                "phase": host.get("phase"), "breakdown": host.get("breakdown") or [],
                "reused": True, "blocked_nest": True,
                "elapsed_ms": int((time.time() - t0) * 1000),
            }
        return {
            "ok": False, "thread_ts": "", "link": "",
            "created": False, "title": safe_title,
            "error": "blocked_bot_status_title",
            "phase": "blocked", "breakdown": [],
            "reused": False, "elapsed_ms": int((time.time() - t0) * 1000),
        }

    # Short dedupe window only (multi-bot double fire), NOT forever-reuse
    if active:
        at = str(active.get("at") or "")
        age = 9999
        try:
            age = time.time() - time.mktime(time.strptime(at, "%Y-%m-%d %H:%M:%S"))
        except Exception:
            age = 9999
        same_title = (active.get("title") or "")[:40] == safe_title[:40]
        if (not force_new) and (age < 120 and same_title):
            url = active.get("link") or ""
            if instant_breakdown and not (active.get("breakdown") or []):
                seeded = auto_breakdown_after_open(
                    {"thread_ts": active.get("thread_ts"), "phase": active.get("phase"), "link": url},
                    seed_src, bot=bot,
                )
                active = _find_entry(load(), active.get("thread_ts", "")) or active
                return {
                    "ok": True, "thread_ts": active.get("thread_ts", ""), "link": url,
                    "created": False, "title": active.get("title") or safe_title,
                    "phase": active.get("phase") or seeded.get("phase"),
                    "breakdown": active.get("breakdown") or seeded.get("breakdown") or [],
                    "reused": True, "elapsed_ms": int((time.time() - t0) * 1000),
                }
            if not force_new or age < 90:
                return {
                    "ok": True, "thread_ts": active.get("thread_ts", ""), "link": url,
                    "created": False, "title": active.get("title") or safe_title,
                    "phase": active.get("phase") or PHASE_AWAITING_BREAKDOWN,
                    "breakdown": active.get("breakdown") or [],
                    "reused": True, "elapsed_ms": int((time.time() - t0) * 1000),
                }

    if False:  # legacy
        existing = (data.get("threads") or {}).get(origin_ts) or []
        for item in existing:
            old_title = (item.get("title") or "").strip()
            if item.get("kind") == kind and old_title[:40] == safe_title[:40]:
                directory = refresh_directory(tok, data, origin_channel, origin_ts)
                url = item.get("link") or ""
                if url:
                    ( "" if ("修理工" in str(old_title or "") or str(old_title or "").startswith("【修理工")) else _announce_in_human(tok, origin_channel, origin_ts, url, kind, old_title) )
                # If old field still awaiting_breakdown, finish seed now
                if instant_breakdown and not (item.get("breakdown") or []):
                    opened = {
                        "thread_ts": item.get("thread_ts", ""),
                        "phase": item.get("phase"),
                        "link": url,
                    }
                    seeded = auto_breakdown_after_open(opened, seed_src, bot=bot)
                    item = _find_entry(load(), item.get("thread_ts", "")) or item
                    return {
                        "ok": True,
                        "thread_ts": item.get("thread_ts", ""),
                        "link": url,
                        "created": False,
                        "title": old_title,
                        "phase": item.get("phase") or seeded.get("phase"),
                        "breakdown": item.get("breakdown") or seeded.get("breakdown") or [],
                        "directory_ts": directory.get("thread_ts", ""),
                        "directory_link": directory.get("link", ""),
                        "elapsed_ms": int((time.time() - t0) * 1000),
                    }
                return {
                    "ok": True,
                    "thread_ts": item.get("thread_ts", ""),
                    "link": url,
                    "created": False,
                    "title": old_title,
                    "phase": item.get("phase") or PHASE_AWAITING_BREAKDOWN,
                    "breakdown": item.get("breakdown") or [],
                    "directory_ts": directory.get("thread_ts", ""),
                    "directory_link": directory.get("link", ""),
                    "elapsed_ms": int((time.time() - t0) * 1000),
                }

    directory = refresh_directory(tok, data, origin_channel, origin_ts)
    if team_uids:
        team_uids = [u for u in team_uids if u]
    else:
        # Priority:
        # 1) Explicit roster clause in seed_src (团队成员为/改为 @A @B)
        # 2) Authoritative Slack root msgs[0] (>=2 bot mentions) / THREAD_*_TEAM.json lock
        # 3) Captain appoint message naming teammates (only if root unlocked)
        # 4) Unlocked multi-turn / full leishen fallback (only when root had <2 bots)
        explicit_uids = parse_temp_team(seed_src, tok, explicit_only=True)
        if explicit_uids:
            team_uids = explicit_uids
            try:
                rec = captains.designated(origin_ts) or {"name": captains.my_name() or "antigravity", "user_id": captains.captain_uid(origin_ts), "msg_ts": str(origin_ts)}
                captains.sync_thread_team_from_appoint(origin_ts, seed_src, rec, channel=origin_channel, token=tok)
            except Exception:
                pass
        else:
            try:
                captains.sync_thread_team_from_slack_root(origin_ts, origin_channel, tok)
            except Exception:
                pass
            team_uids = locked_team_uids("", origin_ts)
            has_lock = bool(load_thread_team_lock("", origin_ts))
            if not team_uids and not has_lock:
                appoint_uids = parse_temp_team(seed_src, tok, explicit_only=False)
                if appoint_uids:
                    team_uids = appoint_uids
                    try:
                        rec = captains.designated(origin_ts) or {"name": captains.my_name() or "antigravity", "user_id": captains.captain_uid(origin_ts), "msg_ts": str(origin_ts)}
                        captains.sync_thread_team_from_appoint(origin_ts, seed_src, rec, channel=origin_channel, token=tok)
                    except Exception:
                        pass
            if not team_uids and not load_thread_team_lock("", origin_ts):
                for old_e in (data.get("threads") or {}).get(origin_ts) or []:
                    if old_e.get("team_uids"):
                        team_uids = [u for u in old_e["team_uids"] if u]
                        break
            if not team_uids and not load_thread_team_lock("", origin_ts):
                prev_entry = lookup(origin_ts) or {}
                inherited = list(prev_entry.get("team_uids") or [])
                if inherited:
                    team_uids = inherited
                elif not _is_repair_request(safe_title, seed_src):
                    m_str = opener_mentions(
                        tok, human_text=seed_src, origin_ts=origin_ts, origin_channel=origin_channel
                    )
                    if m_str:
                        team_uids = re.findall(r"<@([UW][A-Z0-9]+)>", m_str)

    try:
        captains.set_current(origin_ts)
    except Exception:
        pass
    body = opener_text(tok, origin_channel, origin_ts, kind, safe_title, directory, items=items, human_text=seed_src, team_uids=team_uids)
    r = post(tok, body, origin_ts=origin_ts)
    url = link(tok, r["ts"])
    phase = PHASE_AWAITING_SUPPLEMENTS if len(items) >= 2 else PHASE_AWAITING_BREAKDOWN
    entry = {
        "thread_ts": r["ts"],
        "origin_ts": origin_ts,
        "task_msg_ts": task_msg_ts or "",
        "origin_channel": origin_channel,
        "kind": kind,
        "title": safe_title,
        "link": url,
        "phase": phase,
        "breakdown": [x.split("：", 1)[-1] if "：" in x else x for x in items],
        "breakdown_ts": r["ts"] if len(items) >= 2 else "",
        "solicit_ts": r["ts"] if len(items) >= 2 else "",
        "team_uids": team_uids,
        "human_text": (seed_src or "")[:2000],
        "by": captains.my_name(),
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    data = load()
    is_main_field = (kind in ("分工", "辩论", "议题", "交接")) and not _is_repair_request(safe_title, seed_src)
    stem = origin_ts.split(".", 1)[0]
    if is_main_field:
        sup_at = time.time()
        for bk, arr in list((data.get("threads") or {}).items()):
            if not isinstance(arr, list):
                continue
            if not (bk == origin_ts or bk == stem or str(bk).startswith(f"{origin_ts}:") or (stem and str(bk).startswith(f"{stem}."))):
                continue
            for old_it in arr:
                if not isinstance(old_it, dict):
                    continue
                if old_it.get("thread_ts") == r["ts"]:
                    continue
                if _is_repair_request(str(old_it.get("title") or ""), str(old_it.get("human_text") or "")):
                    continue
                ph = str(old_it.get("phase") or "")
                if ph in (PHASE_FINALIZED, "superseded"):
                    continue
                old_it["phase"] = "superseded"
                old_it["superseded_at"] = sup_at
                old_it["superseded_by"] = r["ts"]
    data.setdefault("threads", {}).setdefault(origin_ts, []).append(entry)
    if task_msg_ts:
        compound = f"{origin_ts}:{task_msg_ts}"
        data.setdefault("threads", {}).setdefault(compound, []).append(dict(entry))
    if stem and stem != origin_ts:
        data.setdefault("threads", {}).setdefault(stem, [])
        if not any(x.get("thread_ts") == r["ts"] for x in data["threads"][stem]):
            data["threads"][stem].append(dict(entry))
    save(data)
    ledger = WS / f"{KINDS.get(kind, 'DEBATE')}_{origin_ts}.md"
    with ledger.open("a", encoding="utf-8") as fh:
        fh.write(
            f"\n- backchannel 开场（{kind}）phase={phase} instant_split={len(items)}："
            f"{safe_title}｜thread_ts={r['ts']}｜{url}\n"
        )
        for i, it in enumerate(entry["breakdown"], 1):
            fh.write(f"  {i}. {it}\n")
    directory = refresh_directory(tok, load(), origin_channel, origin_ts)
    _role = "repair_side" if ("修理工" in safe_title or safe_title.startswith("【修理工")) else ("captain_main" if kind in ("辩论", "议题", "分工") else "")
    if ("修理工" in safe_title or safe_title.startswith("【修理工")):
        ann = ""  # never spam human thread with repair openers
    else:
        ann = _announce_in_human(tok, origin_channel, origin_ts, url, kind, safe_title, role=_role)
    elapsed_ms = int((time.time() - t0) * 1000)
    return {
        "ok": True,
        "thread_ts": r["ts"],
        "link": url,
        "created": True,
        "title": safe_title,
        "phase": phase,
        "breakdown": entry["breakdown"],
        "ledger": str(ledger),
        "directory_ts": directory.get("thread_ts", ""),
        "directory_link": directory.get("link", ""),
        "human_announce_ts": ann,
        "elapsed_ms": elapsed_ms,
        "team_uids": team_uids,
    }



def solicit_text(token: str, kind: str, items: list[str], *, human_text: str = "", team_uids: list[str] | None = None) -> str:
    mentions = opener_mentions(token, human_text=human_text, team_uids=team_uids)
    label = "子任务" if kind in ("分工", "交接") else "议题"
    lines = []
    if mentions:
        lines.append(mentions)
    lines.append(f"【队长征求补充 · {label}清单】")
    for i, it in enumerate(items, 1):
        body = it.split("：", 1)[-1] if "：" in it else it
        lines.append(f"{label}{i}：{body}")
    lines.append(
        "请对照以上清单回复「补充：…」（只写队长没覆盖的项）或整段「没问题」。\n"
        "有实质内容即受理；队长会逐条写纳入/不纳入+理由。未回≠同意。\n"
        "定稿前禁止派活/开辩；人类串不发未定稿长结论。"
    )
    return "\n".join(lines)


def post_breakdown(bc_thread_ts: str, text: str, bot: str = "", *, post_solicit: bool = True) -> dict:
    """Captain registers ≥2 split items, advances phase, optionally posts solicit @ members."""
    bc_thread_ts = str(bc_thread_ts or "")
    items = parse_breakdown(text)
    if len(items) < 2:
        return {
            "ok": False,
            "error": "breakdown_too_short",
            "hint": "至少 2 条，每行以「议题：」或「子任务：」开头",
            "parsed": items,
            "phase": phase_of(bc_thread_ts),
        }
    data = load()
    entry = _find_entry(data, bc_thread_ts)
    if not entry:
        return {"ok": False, "error": "unknown_bc_thread", "thread_ts": bc_thread_ts}
    tok = token_for(bot)
    # Post the breakdown body into the BC thread
    body = text.strip()
    if "议题：" not in body and "子任务：" not in body and "任务：" not in body:
        # normalize if caller passed freeform that somehow parsed — shouldn't happen
        label = "子任务" if entry.get("kind") in ("分工", "交接") else "议题"
        body = "【队长拆分】\n" + "\n".join(f"{label}：{it}" for it in items)
    r = post(tok, body, bc_thread_ts)
    entry["breakdown"] = items
    entry["phase"] = PHASE_AWAITING_SUPPLEMENTS
    entry["breakdown_ts"] = r.get("ts") or ""
    entry["breakdown_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    _save_entry(entry)
    origin_ts = str(entry.get("origin_ts") or "")
    ledger = WS / f"{KINDS.get(entry.get('kind'), 'DEBATE')}_{origin_ts}.md" if origin_ts else None
    if ledger:
        with ledger.open("a", encoding="utf-8") as fh:
            fh.write(f"\n- 队长拆分 phase={PHASE_AWAITING_SUPPLEMENTS}：\n")
            for i, it in enumerate(items, 1):
                fh.write(f"  {i}. {it}\n")
    solicit_ts = ""
    if post_solicit:
        sol = solicit_text(
            tok, str(entry.get("kind") or "分工"), items,
            human_text=str(entry.get("human_text") or ""),
            team_uids=list(entry.get("team_uids") or []),
        )
        sr = post(tok, sol, bc_thread_ts)
        solicit_ts = sr.get("ts") or ""
        entry["solicit_ts"] = solicit_ts
        _save_entry(entry)
    return {
        "ok": True,
        "thread_ts": bc_thread_ts,
        "phase": PHASE_AWAITING_SUPPLEMENTS,
        "breakdown": items,
        "breakdown_msg_ts": r.get("ts") or "",
        "solicit_ts": solicit_ts,
        "link": entry.get("link") or "",
    }


def mark_finalized(key: str, checklist_text: str = "") -> dict:
    """Advance to finalized only if breakdown exists (phase >= awaiting_supplements)."""
    gate = require_phase(key, PHASE_AWAITING_SUPPLEMENTS)
    if not gate["ok"]:
        return {
            "ok": False,
            "error": "need_breakdown_first",
            "phase": gate["phase"],
            "hint": "必须先完成队长拆分（≥2条）并征求补充，才能发定稿清单",
        }
    entry = gate["entry"] or _find_entry(load(), key)
    if not entry:
        return {"ok": False, "error": "unknown_thread"}
    if not (entry.get("breakdown") or []):
        return {"ok": False, "error": "empty_breakdown", "phase": entry.get("phase")}
    entry["phase"] = PHASE_FINALIZED
    entry["finalized_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    if checklist_text:
        entry["checklist_preview"] = checklist_text.strip()[:500]
    _save_entry(entry)
    return {"ok": True, "phase": PHASE_FINALIZED, "thread_ts": entry.get("thread_ts"), "breakdown": entry.get("breakdown")}


def gate_bc_post(bc_thread_ts: str, text: str, *, is_captain: bool = False, captain_uid: str = "") -> dict:
    """Hard gate for posts into an existing BC opener thread.

    Absolute rule: every bot↔bot reply in BC must @ someone (通常 @ 呼叫者/队长).
    Also blocks receipt/progress noise and premature solicit/finalize.
    """
    entry = _find_entry(load(), bc_thread_ts)
    if not entry:
        return {"ok": True, "skipped": True}
    phase = str(entry.get("phase") or PHASE_AWAITING_BREAKDOWN)
    if phase in ("closed", "cancelled", "archived", "aborted", "frozen", "frozen_budget", "stopped", "已关闭", "已取消", "已冻结"):
        return {
            "ok": False,
            "error": "bc_thread_closed",
            "phase": phase,
            "hint": "该协作串已关闭/冻结，禁止继续在串内互 @ 回复",
        }
    max_posts = int(os.environ.get("BC_MAX_TOTAL_POSTS", "24"))
    if max_posts > 0 and int(entry.get("post_count") or 0) >= max_posts:
        entry["phase"] = "frozen_budget"
        entry["frozen_reason"] = f"exceeded_{max_posts}_posts"
        return {
            "ok": False,
            "error": "bc_budget_exhausted",
            "phase": "frozen_budget",
            "hint": f"该协作串消息数已达上限 {max_posts} 条并已自动冻结，禁止继续刷屏互辩",
        }
    raw = text or ""
    if re.search(
        r"(?:状态回执|核查回执|同批重复回执|无新增工程指令|与我的核对一致|本串维持\s*[AB].*待管理员裁决|不再重复发)",
        raw,
    ) and not re.search(r"定稿清单|纳入：|不纳入：", raw):
        return {
            "ok": False,
            "error": "bc_receipt_loop_forbidden",
            "phase": phase,
            "hint": "协作串禁止重复状态回执/核对一致回音；无新增工程指令或实证请保持静默",
        }
    # Drop pure noise (shared helper: marker after icon/bold/blank still counts)
    noise = re.search(
        r"收到[。.]|请到 #bot-backchannel|进度见下方|hourglass|还在处理|正在读取本机文件|任务进度|:hourglass_flowing_sand:|正在处理本条|请稍后",
        raw,
    )
    if noise and not bcs.has_member_marker(raw) and not re.search(r"定稿清单|纳入|不纳入", raw):
        return {
            "ok": False,
            "error": "bc_noise_forbidden",
            "phase": phase,
            "hint": "协作串禁止回执/进度条噪音；请直接 @ 队长写「补充：」或「没问题」",
        }
    if phase == PHASE_AWAITING_BREAKDOWN:
        items = parse_breakdown(raw)
        if is_captain and len(items) >= 2:
            return {"ok": True, "action": "accept_as_breakdown", "items": items, "phase": phase}
        if _SOLICIT_MARK.search(raw) or raw.strip().startswith("定稿清单") or "派给" in raw:
            return {
                "ok": False,
                "error": "need_breakdown_first",
                "phase": phase,
                "hint": "当前阶段=awaiting_breakdown：先发≥2条「议题：」/「子任务：」",
            }
        if not is_captain:
            return {
                "ok": False,
                "error": "wait_for_captain_breakdown",
                "phase": phase,
                "hint": "等待队长拆分清单后再补充",
            }
        if is_captain and len(items) < 2:
            return {
                "ok": False,
                "error": "breakdown_too_short",
                "phase": phase,
                "parsed": items,
                "hint": "拆分至少 2 条，每行「议题：…」或「子任务：…」",
            }
    # Hardest rule: must @ someone for any substantive BC reply
    substantive = bool(
        bcs.has_member_marker(raw)
        or re.search(r"定稿清单|纳入|不纳入|反驳|审核", raw)
        or len(raw.strip()) > 40
    )
    if substantive and not require_at_mention(raw):
        return {
            "ok": False,
            "error": "missing_at_mention",
            "phase": phase,
            "hint": "bot↔bot 回复第一行必须 @ 本轮呼叫你的人（谁叫你回谁），否则无人接话",
            "fix": "prefix_caller_at",
            "captain_uid": captain_uid,
        }
    # Track phase actions — 定稿优先于单独纳入/补充（同一帖可带纳入+定稿）
    if phase == PHASE_AWAITING_SUPPLEMENTS and re.search(r"(?m)^(?:<@U[A-Z0-9]+>\s*)*定稿清单", raw):
        ready = inclusion_ready(bc_thread_ts)
        if not ready.get("ok") and re.search(r"纳入|不纳入", raw):
            return {"ok": True, "action": "record_inclusion_and_finalize", "phase": phase}
        if not ready.get("ok"):
            return {
                "ok": False,
                "error": ready.get("reason") or "need_inclusion_decisions",
                "phase": phase,
                "hint": ready.get("hint") or "先写纳入/不纳入，再发定稿清单",
                "supplements": ready.get("supplements"),
                "inclusions": ready.get("inclusions"),
            }
        return {"ok": True, "action": "mark_finalized", "phase": phase}
    if phase == PHASE_AWAITING_SUPPLEMENTS and re.search(r"纳入|不纳入", raw):
        return {"ok": True, "action": "record_inclusion", "phase": phase}
    if phase == PHASE_AWAITING_SUPPLEMENTS and bcs.looks_like_supplement_or_ok(raw):
        return {"ok": True, "action": "record_supplement", "phase": phase}
    return {"ok": True, "phase": phase}



def cmd_open(a) -> None:
    r = ensure_open(a.origin_channel, a.origin_ts, a.kind, a.title, bot=a.as_bot)
    print(json.dumps(r, ensure_ascii=False))


def cmd_breakdown(a) -> None:
    r = post_breakdown(a.thread_ts, a.text, bot=a.as_bot)
    print(json.dumps(r, ensure_ascii=False))
    if not r.get("ok"):
        sys.exit(2)


def cmd_phase(a) -> None:
    key = a.key
    entry = _find_entry(load(), key) or {}
    print(json.dumps({
        "key": key,
        "phase": entry.get("phase") or PHASE_AWAITING_BREAKDOWN,
        "kind": entry.get("kind"),
        "title": entry.get("title"),
        "thread_ts": entry.get("thread_ts"),
        "breakdown": entry.get("breakdown") or [],
        "link": entry.get("link"),
    }, ensure_ascii=False))


def cmd_say(a) -> None:
    tok = token_for(a.as_bot)
    try:
        is_cap = captains.is_me(str((_find_entry(load(), a.thread_ts) or {}).get("origin_ts") or ""))
    except Exception:
        is_cap = False
    gate = gate_bc_post(a.thread_ts, a.text, is_captain=is_cap)
    if not gate.get("ok"):
        print(json.dumps(gate, ensure_ascii=False))
        sys.exit(2)
    if gate.get("action") == "accept_as_breakdown":
        r = post_breakdown(a.thread_ts, a.text, bot=a.as_bot)
        print(json.dumps(r, ensure_ascii=False))
        if not r.get("ok"):
            sys.exit(2)
        return
    r = post(tok, a.text, a.thread_ts)
    try:
        data_s = load()
        ent_s = _find_entry(data_s, a.thread_ts)
        if isinstance(ent_s, dict):
            ent_s["post_count"] = int(ent_s.get("post_count") or 0) + 1
            ent_s["updated_at"] = time.time()
            max_posts = int(os.environ.get("BC_MAX_TOTAL_POSTS", "24"))
            if max_posts > 0 and ent_s["post_count"] >= max_posts and ent_s.get("phase") not in ("finalized", "closed", "done"):
                ent_s["phase"] = "frozen_budget"
                ent_s["frozen_reason"] = f"exceeded_{max_posts}_posts"
            save(data_s)
    except Exception:
        pass
    if gate.get("action") in ("mark_finalized", "record_inclusion_and_finalize"):
        if gate.get("action") == "record_inclusion_and_finalize" or "纳入" in a.text:
            record_inclusion(a.thread_ts, a.text, by=a.as_bot)
        mark_finalized(a.thread_ts, a.text)
    elif gate.get("action") == "record_inclusion":
        record_inclusion(a.thread_ts, a.text, by=a.as_bot)
    print(json.dumps({"ok": True, "ts": r["ts"], "link": link(tok, r["ts"]), "phase": phase_of(a.thread_ts)}, ensure_ascii=False))


def cmd_read(a) -> None:
    tok = token_for(a.as_bot)
    r = ac.slack_api(tok, "conversations.replies", {"channel": channel_id(), "ts": a.thread_ts, "limit": 50}, get=True)
    if not r.get("ok"):
        sys.exit(f"读取失败：{r.get('error')}")
    names = {v: k for k, v in captains.bot_ids().items()}
    for m in r.get("messages", []):
        if a.since and float(m.get("ts", 0)) <= float(a.since):
            continue
        who = names.get(m.get("user", ""), m.get("user") or m.get("bot_id", ""))
        print(f"[{m.get('ts')}] {who}: {(m.get('text') or '').strip()}\n")


def cmd_list(a) -> None:
    data = load()
    directory = (data.get("directories") or {}).get(a.origin_ts) or {}
    if directory:
        print(f"目录｜thread_ts={directory.get('thread_ts')}｜{directory.get('link')}")
    for item in data.get("threads", {}).get(a.origin_ts, []):
        ph = item.get("phase") or PHASE_AWAITING_BREAKDOWN
        print(f"{item['kind']}｜{ph}｜{item['title']}｜thread_ts={item['thread_ts']}｜{item['link']}")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--as", dest="as_bot", default="")
    sub = p.add_subparsers(dest="cmd", required=True)
    o = sub.add_parser("open"); o.add_argument("origin_channel"); o.add_argument("origin_ts")
    o.add_argument("kind", choices=sorted(KINDS)); o.add_argument("title"); o.set_defaults(fn=cmd_open)
    b = sub.add_parser("breakdown"); b.add_argument("thread_ts"); b.add_argument("text"); b.set_defaults(fn=cmd_breakdown)
    ph = sub.add_parser("phase"); ph.add_argument("key"); ph.set_defaults(fn=cmd_phase)
    s = sub.add_parser("say"); s.add_argument("thread_ts"); s.add_argument("text"); s.set_defaults(fn=cmd_say)
    r = sub.add_parser("read"); r.add_argument("thread_ts"); r.add_argument("--since", default=""); r.set_defaults(fn=cmd_read)
    ls = sub.add_parser("list"); ls.add_argument("origin_ts"); ls.set_defaults(fn=cmd_list)
    a = p.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
