#!/usr/bin/env python3
"""Per-thread captain (队长/组长) records.

Store: $OPENAB_HOME/state/captains.json  {"<thread_ts int>": {"user_id", "name", "source", "msg_ts", "at"}}
Lookup order for a thread: record in the store (set by set_captain.sh, or auto-detected from a
human's message in that thread such as 「队长是X」「X当队长」「@X 你是组长」, newest wins; after OpenAB strips <@me>, ACK path still records via receiver_id), else the
default in rules/CAPTAIN (fallback only when this thread has never been designated). The captain may be a bot on another machine (stored by Slack user id).
CLI:  captains.py set <bot|@Uxxx|Uxxx> <thread_ts>   captains.py clear <thread_ts>
      captains.py get <thread_ts>                     captains.py list
      captains.py scan <channel_id> [<thread_ts> ...]  (re-read Slack history, read-only)
"""
from __future__ import annotations
import re

import fcntl
import json
import os
import re
import sys
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(os.environ.get("OPENAB_HOME") or Path(__file__).resolve().parents[1])

def _leishen_state(filename: str) -> Path:
    """雷神上 Antigravity 与其余 bot 分属两个目录，队长账和辩论开关只留一份。"""
    override = os.environ.get("OPENAB_STATE_FILE", "").strip()
    if override and filename == "captains.json":
        return Path(override)
    homes = {Path("/home/ubuntu/ai-group-chat"), Path("/data/home/ubuntu/openab-bots")}
    shared_dir = Path("/home/ubuntu/ai-group-chat/state")
    try:
        if ROOT.resolve() in {p.resolve() for p in homes} and shared_dir.is_dir():
            return shared_dir / filename
    except OSError:
        pass
    return ROOT / "state" / filename


STORE = _leishen_state("captains.json")
IDS = ROOT / "state" / "bot_ids.json"
DEFAULT = ROOT / "team" / "constitution" / "DEFAULT_CAPTAIN"
RULES_DEFAULT = ROOT / "rules" / "CAPTAIN"
VICE_FILE = ROOT / "team" / "constitution" / "VICE_CAPTAIN"
RULES_VICE_FILE = ROOT / "rules" / "VICE_CAPTAIN"
NUMERIC_THREAD_RE = re.compile(r"^\d{9,14}(?:\.\d+)?$")
ALIASES = {"agy": "antigravity", "codex": "chatgpt", "gpt": "chatgpt", "chatgpt-codex-new": "chatgpt", "gemini": "geminiweb", "gemini-web": "geminiweb", "grok": "grokbot"}
TOKEN_PREFIX = {"antigravity": "agy", "geminiweb": "geminiweb", "grokbot": "grokbot"}
DISPLAY = {"cursor": "Cursor", "antigravity": "Antigravity", "claude": "Claude", "chatgpt": "ChatGPT-Codex-New", "chatgpt-codex-new": "ChatGPT-Codex-New", "geminiweb": "Gemini", "grokbot": "Grok"}
FLAG = "🇨🇳"

NAME = r"(<@U[A-Z0-9]+>|[A-Za-z][A-Za-z0-9_.-]*)"
PATTERNS = [
    re.compile(r"(?:队长|组长)\s*(?:现在|改|换)?\s*(?:是|为|换成|改成|改为|由|[:：])\s*" + NAME),
    re.compile(r"让\s*" + NAME + r"\s*(?:来)?\s*(?:当|做|担任|任)\s*(?:本线程的?|这个线程的?|这次的?)?\s*(?:队长|组长)"),
    re.compile(NAME + r"\s*(?:[,，:：])?\s*(?:现在)?\s*(?:你)?\s*(?:来)?\s*(?:当|做|担任|任|是|作为)\s*(?:本线程的?|这个线程的?|这次的?)?\s*(?:队长|组长)"),
    re.compile(NAME + r"\s*(?:[,，:：])?\s*(?:现在你是|你现在是|现在是)\s*(?:队长|组长)"),
]
YOU_ARE = re.compile(r"(?:现在)?你(?:现在)?(?:是|当|做|来当|来做|担任|作为)\s*(?:本线程的?)?(?:队长|组长)")
NEGATE = re.compile(r"(不要让|不要再|别让|别再|不再|不是队长|不是组长|不当|取消)")


_LOCAL = threading.local()


def set_current(ts: str) -> None:
    """Remember which Slack thread this adapter thread/process is answering."""
    _LOCAL.ts = ts or ""
    if ts:
        os.environ["OPENAB_THREAD_TS"] = ts


def current() -> str:
    return getattr(_LOCAL, "ts", "") or os.environ.get("OPENAB_THREAD_TS", "")


def thread_key(ts: str) -> str:
    return str(ts or "").split(".", 1)[0]


def bots() -> list[dict]:
    p = ROOT / "bots.json"
    if p.exists():
        return json.loads(p.read_text(encoding="utf-8"))
    out = []
    for t in sorted(ROOT.glob("*.toml")):
        n = t.stem
        out.append({"name": n, "token": TOKEN_PREFIX.get(n, n), "display": DISPLAY.get(n, n.title())})
    return out


def _suffixes() -> list[str]:
    out = []
    for f in ("bot-suffix.txt", "host-prefix.txt"):
        try:
            out.append((ROOT / f).read_text(encoding="utf-8").strip().lower())
        except OSError:
            pass
    return [s for s in out if s]


def _token(prefix: str) -> str:
    try:
        return (ROOT / f"{prefix}-bot.token").read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def slack(token: str, method: str, params: dict) -> dict:
    try:  # same proxy logic as the adapters (env is empty under OpenAB)
        import acp_common
        return acp_common.slack_api(token, method, params, get=True)
    except ImportError:
        pass
    url = f"https://slack.com/api/{method}?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    proxy = os.environ.get("BOTS_PROXY") or os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({"https": proxy, "http": proxy} if proxy else {}))
    for _ in range(2):
        try:
            with opener.open(req, timeout=15) as resp:
                return json.loads(resp.read().decode())
        except Exception as exc:  # noqa: BLE001
            last = {"ok": False, "error": type(exc).__name__}
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    return last


def bot_ids(refresh: bool = False) -> dict:
    """local bot name -> Slack user id (auth.test once, cached)."""
    try:
        cached = json.loads(IDS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cached = {}
    names = [b["name"] for b in bots()]
    if not refresh and all(n in cached for n in names):
        return cached
    for b in bots():
        if b["name"] in cached and not refresh:
            continue
        if b.get("bot_id"):
            cached[b["name"]] = b["bot_id"]
            continue
        tok = _token(str(b.get("token") or b.get("name") or ""))
        if tok:
            r = slack(tok, "auth.test", {})
            if r.get("ok") and r.get("user_id"):
                cached[b["name"]] = r["user_id"]
    try:
        IDS.parent.mkdir(parents=True, exist_ok=True)
        IDS.write_text(json.dumps(cached, indent=1) + "\n", encoding="utf-8")
    except OSError:
        pass
    return cached


def resolve(word: str) -> tuple[str, str]:
    """-> (user_id, local name). Unknown / other-machine names -> ("", "")."""
    word = (word or "").strip()
    ids = bot_ids()
    by_id = {v: k for k, v in ids.items()}
    m = re.fullmatch(r"<?@?(U[A-Z0-9]{6,})>?", word)
    if m:
        return m.group(1), by_id.get(m.group(1), "")
    w = word.lower().strip(".-_")
    for s in _suffixes():
        w = w.replace("-" + s, "").replace(s + "-", "")
    w = re.sub(r"-?bot$", "", w)
    w = ALIASES.get(w, w)
    for b in bots():
        keys = {str(b.get("name") or "").lower(), str(b.get("token") or b.get("name") or "").lower(), str(b.get("display") or "").lower()}
        if w in keys or ALIASES.get(w) in keys:
            return ids.get(b["name"], ""), b["name"]
    return "", ""


# 引用 / 粘贴的聊天记录里的「你是队长」不算点名（管理员 2026-10-17：引用里的「你是队长」把 gemini 记成了队长）
QUOTE_LINE = re.compile(r"^\s*(?:&gt;|>)")
PASTE_HEADER = re.compile(
    r"^\s*(?:\*[^*\n]{1,60}\*\s*)?\[\s*(?:上午|中午|下午|晚上|凌晨|早上|今天|昨天)?\s*\d{1,2}:\d{2}(?:\s*[AaPp][Mm])?\s*\]\s*$")


def strip_quoted(text: str) -> str:
    """Drop Slack blockquotes (> …) and everything from the first pasted-transcript header
    (「*Project Maintainer*  [中午 12:21]」 / 「[下午 12:45]」) on, keeping only her own words."""
    out = []
    for line in (text or "").split("\n"):
        if PASTE_HEADER.match(line):
            break
        if not QUOTE_LINE.match(line):
            out.append(line)
    return "\n".join(out)


def detect(text: str, receiver_id: str | None = None) -> str:
    """Return the designated captain word (mention or name) in a human message, or ''.

    OpenAB strips this bot's own <@me> from the prompt before the adapter sees it, so a
    human「@某bot 你是队长」arrives as just「你是队长」with an empty mention list. Pass
    receiver_id (Slack ctx.receiver_id = the bot that was @'d this turn) so YOU_ARE still
    resolves to that bot.

    HARD RULE (管理员 2026-11-22): mentions AFTER「你是队长」— especially after
    「团队成员是 / 队员是」— are TEAM MEMBERS, never the captain. Prefer receiver_id
    when the addressed bot is being told「你是队长」and its own @ was stripped.
    """
    text = strip_quoted(text or "")
    text = text.replace("对长", "队长")
    all_mentions = list(dict.fromkeys(re.findall(r"<@U[A-Z0-9]+>", text)))
    rid = (receiver_id or "").strip().strip("<>@")
    if not re.fullmatch(r"U[A-Z0-9]{6,}", rid or ""):
        rid = ""
    pos = 0
    for line in re.split(r"(?<=[\n。！!；;])", text):
        start, pos = pos, pos + len(line)
        if "队长" not in line and "组长" not in line:
            continue
        if NEGATE.search(line) or re.search(r"(吗|[?？])\s*$", line.strip()):
            continue
        for pat in PATTERNS:
            m = pat.search(line)
            if m and not re.fullmatch(r"(?i)(?:你|我|他|她|bot|the)", m.group(1)):
                return m.group(1)
        you = YOU_ARE.search(line)
        if you:
            # Mentions that appear in the "team members" clause are NEVER captain.
            team_clause = re.search(
                r"(?:联合你的团队成员|带领你的团队成员|和你的团队成员|团队成员|队员|临时团队|成员)\s*(?:为|是|[:：]|[\s<@])",
                line,
            )
            cut = team_clause.start() if team_clause else len(line)
            lead = re.findall(r"<@U[A-Z0-9]+>", line[: you.start()])
            before_team = re.findall(r"<@U[A-Z0-9]+>", line[:cut])
            # 1) explicit @ before「你是队长」wins
            if lead:
                return lead[-1]
            # 2) OpenAB stripped <@me> on the addressed bot being told 你是队长
            # HARD: If rid or its bot name/alias appears in the team clause (after cut),
            # this bot is an explicit TEAM MEMBER, NEVER the captain!
            team_part = line[cut:] if team_clause else ""
            is_in_team = False
            if rid:
                if f"<@{rid}>" in team_part or rid in team_part:
                    is_in_team = True
                else:
                    try:
                        bids = bot_ids()
                        for bname, buid in bids.items():
                            if buid == rid and bname.lower() in team_part.lower():
                                is_in_team = True
                                break
                    except Exception:
                        pass
            if rid and not is_in_team:
                return f"<@{rid}>"
            # 3) only then: a single @ still in the captain half of the line
            captain_half = [u for u in before_team if True]
            # drop any @ that sits after YOU_ARE and inside/after team clause
            after_you = re.findall(r"<@U[A-Z0-9]+>", line[you.end() : cut])
            # if no team clause, after_you mentions are ambiguous — do NOT treat as captain
            here_captain_side = lead or re.findall(r"<@U[A-Z0-9]+>", line[: you.start()])
            if len(set(here_captain_side)) == 1:
                return here_captain_side[0]
            before = re.findall(r"<@U[A-Z0-9]+>", text[:start])
            if before:
                return before[-1]
    return ""



class _Locked:
    def __enter__(self):
        STORE.parent.mkdir(parents=True, exist_ok=True)
        self.fh = open(str(STORE) + ".lock", "a")
        fcntl.flock(self.fh, fcntl.LOCK_EX)
        try:
            self.data = json.loads(STORE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.data = {}
        return self.data

    def __exit__(self, *exc):
        tmp = STORE.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        tmp.replace(STORE)
        fcntl.flock(self.fh, fcntl.LOCK_UN)
        self.fh.close()


def load() -> dict:
    try:
        return json.loads(STORE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _norm_bot_name(name: str) -> str:
    n = (name or "").strip().lower()
    return ALIASES.get(n, n)


def _abort_debate_on_captain_change(ts: str, old_name: str, new_name: str) -> None:
    """P3: when the human switches captain, abort any in-progress debate phase.

    Calls debate.cmd_abort directly (no CLI mode_block). Safe no-op if no active phase.
    Does not touch PROGRESS / workspace engineering files.
    """
    try:
        import debate
        reason = f"队长变更 {old_name}→{new_name}"
        rc = debate.cmd_abort(ts, reason)
        print(f"captains: debate abort on change {ts}: {reason} rc={rc}", file=sys.stderr)
    except (Exception, SystemExit) as exc:
        print(f"captains: debate abort on change failed for {ts}: {exc!r}", file=sys.stderr)


def _mark_progress_handover(ts: str, old_name: str, new_name: str) -> None:
    """Signal progress_bar to immediately reset stale old-captain state and switch owner."""
    try:
        pdir = _leishen_state("progress")
        pdir.mkdir(parents=True, exist_ok=True)
        for key in {str(ts or ""), thread_key(ts)}:
            if not key:
                continue
            esc = pdir / f"escalate_{key}.json"
            if esc.exists():
                esc.unlink()
        if ts:
            ho = pdir / f"handover_{ts}.json"
            ho.write_text(
                json.dumps({"from": old_name, "to": new_name, "at": time.time()}, ensure_ascii=False),
                encoding="utf-8",
            )
    except OSError as exc:
        print(f"captains: mark_progress_handover failed for {ts}: {exc!r}", file=sys.stderr)


def _clear_debate_absent_safe(ts: str, bot_name: str) -> None:
    if not bot_name or not NUMERIC_THREAD_RE.match(str(ts or "")):
        return
    try:
        import debate
        debate.clear_absent(ts, bot_name)
    except (Exception, SystemExit):
        pass


def _clear_succession_suppression(ts: str, new_name: str, new_uid: str) -> None:
    """When a human/WebUI manually switches captain, remove stale suppression for the newly chosen captain."""
    try:
        succ_path = _leishen_state("captain_succession.json")
        if not succ_path.is_file():
            return
        state = json.loads(succ_path.read_text(encoding="utf-8"))
        if not isinstance(state, dict):
            return
        threads = state.get("threads")
        if not isinstance(threads, dict):
            return
        stem = thread_key(ts)
        changed = False
        for key in {str(ts or ""), stem}:
            th = threads.get(key)
            if not isinstance(th, dict):
                continue
            for field in ("do_not_at_uids", "do_not_at_names"):
                arr = th.get(field)
                if isinstance(arr, list):
                    filtered = [
                        x for x in arr
                        if str(x).lower() != new_name.lower() and (not new_uid or str(x) != new_uid)
                    ]
                    if len(filtered) != len(arr):
                        th[field] = filtered
                        changed = True
            if str(th.get("from") or "").lower() == new_name.lower():
                th.pop("from", None)
                changed = True
        if changed:
            tmp = succ_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            os.replace(tmp, succ_path)
    except Exception:
        pass


def record(ts: str, word: str, source: str, msg_ts: float | None = None) -> dict | None:
    uid, name = resolve(word)
    if not uid and not name:
        return None
    rec = {"user_id": uid, "name": name or word, "source": source,
           "msg_ts": float(msg_ts if msg_ts is not None else time.time()), "at": time.strftime("%F %T")}
    with _Locked() as data:
        old = data.get(thread_key(ts))
        if old and float(old.get("msg_ts") or 0) > rec["msg_ts"]:
            return old
        data[thread_key(ts)] = rec
    # After lock released: if captain identity changed, abort old debate phase (P3) and mark handover.
    old_name = _norm_bot_name((old or {}).get("name") or "") if old else ""
    new_name = _norm_bot_name(rec.get("name") or "")
    is_numeric = bool(NUMERIC_THREAD_RE.match(str(ts or "")))
    if new_name:
        _clear_debate_absent_safe(ts, new_name)
        write_heartbeat(ts, phase="handover", detail=f"{source}:{old_name or '-'}->{new_name}", bot=new_name)
    if old_name and new_name and old_name != new_name:
        _mark_progress_handover(ts, old_name, new_name)
        reconcile_thread_team_on_captain_change(ts, rec, old)
        if not str(source).startswith("succession"):
            _clear_succession_suppression(ts, new_name, uid)
            if is_numeric:
                _abort_debate_on_captain_change(ts, old_name, new_name)
    return rec


def _read_first_token(path: Path) -> str:
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            s = line.split("#", 1)[0].strip()
            if s:
                return s.split()[0]
    except (OSError, IndexError):
        pass
    return ""


def default() -> dict:
    # Prefer whichever default file exists (and if both exist, prefer the most recently modified
    # so both set_captain.sh -> rules/CAPTAIN and constitution DEFAULT_CAPTAIN stay coherent).
    cands = [p for p in (DEFAULT, RULES_DEFAULT) if p.is_file() and _read_first_token(p)]
    cands.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    word = _read_first_token(cands[0]) if cands else ""
    if not word:
        return {}
    uid, name = resolve(word)
    return {"user_id": uid, "name": name or word, "source": "default"}


def set_default_captain(word: str) -> dict | None:
    """Update both rules/CAPTAIN and team/constitution/DEFAULT_CAPTAIN atomically."""
    uid, name = resolve(word)
    canon = _norm_bot_name(name or word)
    if not uid and not name:
        return None
    val = (canon or name or word).strip() + "\n"
    for p in (RULES_DEFAULT, DEFAULT):
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_suffix(".tmp")
            tmp.write_text(val, encoding="utf-8")
            os.replace(tmp, p)
        except OSError:
            pass
    return {"user_id": uid, "name": canon or name or word, "source": "default"}


def set_vice_captain(word: str) -> dict | None:
    """Update both team/constitution/VICE_CAPTAIN and rules/VICE_CAPTAIN atomically."""
    uid, name = resolve(word)
    canon = _norm_bot_name(name or word)
    if not uid and not name:
        return None
    val = (canon or name or word).strip() + "\n"
    for p in (VICE_FILE, RULES_VICE_FILE):
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_suffix(".tmp")
            tmp.write_text(val, encoding="utf-8")
            os.replace(tmp, p)
        except OSError:
            pass
    return {"user_id": uid, "name": canon or name or word, "source": "vice"}


def _merge_legacy_captains() -> None:
    """数据盘上较新的点名并进共享账，只做一次。"""
    if STORE.name != "captains.json":
        return
    legacy = Path("/data/home/ubuntu/openab-bots/state/captains.json")
    mark = STORE.parent / "captains.merge-done"
    try:
        if not legacy.is_file() or legacy.resolve() == STORE.resolve() or mark.exists():
            return
        old = json.loads(legacy.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if not isinstance(old, dict):
        return
    with _Locked() as data:
        for key, rec in old.items():
            cur = data.get(key)
            if not cur or float((rec or {}).get("msg_ts") or 0) > float((cur or {}).get("msg_ts") or 0):
                data[key] = rec
    try:
        mark.write_text("merged\n", encoding="utf-8")
    except OSError:
        pass


def designated(ts: str) -> dict:
    """Only a human-designated (or default-activated) record. Empty if this thread has none.

    BC / bot-backchannel sessions must resolve to the human origin thread first.
    Otherwise captains.json is looked up by the BC stem (empty) while the inaugurate
    card still says「本场队长」, and the bot injects「还没有人类点名的队长」—exactly the
    human-串 vs bot-串 identity split.
    """
    _merge_legacy_captains()
    ts = str(ts or "")
    if ts:
        try:
            import backchannel as _bc
            ts = _bc.resolve_human_origin(ts) or ts
        except Exception:
            pass
    return dict(load().get(thread_key(ts)) or {})




def captain_uid(ts: str) -> str:
    """Slack uid of the designated captain for this thread. Empty if none.

    Resolve BC ts → human origin first. Never invent antigravity.
    """
    ts = str(ts or "")
    if not ts:
        return ""
    try:
        import backchannel as _bc
        ts = _bc.resolve_human_origin(ts) or ts
    except Exception:
        pass
    rec = designated(ts) or {}
    uid = str(rec.get("user_id") or "").strip()
    if uid.startswith(("U", "W")):
        return uid
    name = str(rec.get("name") or "").strip()
    if not name:
        return ""
    name = ALIASES.get(name.lower(), name.lower())
    return str((bot_ids() or {}).get(name) or "")


def superseded_captain_uids(ts: str) -> set[str]:
    """Previous captains after succession — MUST NOT be @'d as acting captain."""
    out: set[str] = set()
    ts = str(ts or "")
    if not ts:
        return out
    try:
        import backchannel as _bc
        origin = _bc.resolve_human_origin(ts) or ts
    except Exception:
        origin = ts
    stem = thread_key(origin)
    try:
        import json as _json
        state = _json.loads((_leishen_state("captain_succession.json")).read_text(encoding="utf-8"))
        threads = (state.get("threads") or {}) if isinstance(state, dict) else {}
        for key in (origin, stem, ts, thread_key(ts)):
            th = threads.get(key) or {}
            if not isinstance(th, dict):
                continue
            names = [th.get("from")]
            extra = th.get("do_not_at_names") or []
            if isinstance(extra, list):
                names.extend(extra)
            for name in names:
                if not name:
                    continue
                n = ALIASES.get(str(name).lower(), str(name).lower())
                uid = str((bot_ids() or {}).get(n) or "")
                if uid:
                    out.add(uid)
            for uid in (th.get("do_not_at_uids") or []):
                u = str(uid or "").strip()
                if u.startswith(("U", "W")):
                    out.add(u)
    except Exception:
        pass
    cur = captain_uid(origin)
    if cur:
        out.discard(cur)
    return out


def bc_at_target(ts: str, caller_uid: str = "") -> str:
    """Who to @ in #bot-backchannel.

    After succession, NEVER @ the previous captain (会死等).
    Prefer living locked-team caller; else ALWAYS current captain.
    Wake-sender peers (e.g. AGY 0账号) must not become the permanent @ target.
    Never hardcode antigravity.
    """
    cur = captain_uid(ts)
    bad = superseded_captain_uids(ts)
    caller = str(caller_uid or "").strip()
    if not (caller.startswith(("U", "W"))):
        return cur or ""
    all_bots = set((bot_ids() or {}).values())
    if caller not in all_bots:
        # Caller is human (e.g. Project Maintainer) -> must target current captain in BC!
        return cur or ""
    try:
        me = bot_ids().get(my_name() or "") or ""
        if me and caller == me:
            return cur or ""
    except Exception:
        pass
    if caller in bad:
        return cur or ""
    # If this origin had a succession, only allow @ to locked-team members / current captain.
    # Otherwise replies @ wake-sender (often impaired AGY) and 死等.
    team_uids = set()
    try:
        import backchannel as _bc
        origin = _bc.resolve_human_origin(str(ts or "")) or str(ts or "")
        for u in (_bc.locked_team_uids("", origin) or []):
            if u:
                team_uids.add(str(u))
        # succession active?
        succ = bool(bad)
        if not succ:
            try:
                import json as _json
                state = _json.loads((_leishen_state("captain_succession.json")).read_text(encoding="utf-8"))
                th = (state.get("threads") or {}).get(origin) or (state.get("threads") or {}).get(thread_key(origin)) or {}
                succ = bool(th.get("from") or th.get("to") or th.get("do_not_at_uids"))
            except Exception:
                succ = False
        if succ:
            if cur:
                team_uids.add(cur)
            if caller not in team_uids:
                return cur or ""
    except Exception:
        pass
    return caller


def rewrite_superseded_at(text: str, ts: str) -> str:
    """Rewrite first-line @ if it would wait forever on a dead/previous captain.

    Uses the same policy as bc_at_target. ensure_at_prefix keeps an existing first @,
    so this MUST run before it.
    """
    text = text or ""
    lines = text.splitlines() or [text]
    for i, line in enumerate(lines):
        s = line.strip()
        if not s:
            continue
        m = re.search(r"<@(U[A-Z0-9]+)>", s)
        if not m:
            return text
        uid = m.group(1)
        want = bc_at_target(ts, uid)
        if want and want != uid:
            lines[i] = re.sub(r"<@" + uid + r">", "<@" + want + ">", line, count=1)
            return "\n".join(lines)
        return text
    return text



def captain(ts: str, *, allow_default: bool = False) -> dict:
    """Speaking authority: designated captain only by default.

    allow_default=True is for rare infra fallbacks (who may auto-drive when team/debate
    is on and nobody was named yet). It must NOT be used for is_me / 🇨🇳 / 「我是队长」.
    """
    rec = designated(ts)
    if rec:
        return rec
    return default() if allow_default else {}


def label(rec: dict) -> str:
    if not rec:
        return "未指定"
    name = rec.get("name") or ""
    disp = next((b.get("display") for b in bots() if b["name"] == name), "")
    uid = rec.get("user_id") or ""
    if not disp and (name.startswith("<@") or name == uid):
        return f"<@{uid}>（其他电脑的 bot）" if uid else name
    # 统一 Codex Bot 命名：本项目唯一 codex bot 对应 U0EXAMPLE002 / ChatGPT-Codex-New
    if name in ("chatgpt", "chatgpt-codex-new") or uid == "U0EXAMPLE002":
        return f"ChatGPT-Codex-New（<@{uid or 'U0EXAMPLE002'}>）"
    return f"{(disp + '-Bot') if disp else name}" + (f"（<@{uid}>）" if uid else "")


def my_name() -> str:
    """This adapter's bot name. OpenAB clears the env (only HOME/PATH/USER reach the adapter),
    so fall back to the adapter script name: cursor_acp_retry[-tok].py, agy_acp[-tok].py,
    cli_acp[-tok].py <claude|chatgpt>."""
    env = os.environ.get("OPENAB_BOT", "")
    if env:
        return env
    script = Path(sys.argv[0]).name if sys.argv and sys.argv[0] else ""
    m = re.fullmatch(r"(cursor_acp_retry|agy_acp|cli_acp|chatgpt_codex_new_acp)(?:-(.+))?\.py", script)
    if not m:
        return ""
    if m.group(2):
        tok = m.group(2)
        return next((b["name"] for b in bots() if (b.get("token") or b.get("name")) == tok), tok)
    if m.group(1) == "cursor_acp_retry":
        return "cursor"
    if m.group(1) == "agy_acp":
        return "antigravity"
    if m.group(1) == "chatgpt_codex_new_acp":
        return "chatgpt-codex-new"
    kind = sys.argv[1] if len(sys.argv) > 1 else ""
    return kind


def my_token() -> str:
    tok = os.environ.get("SLACK_BOT_TOKEN", "")
    if tok:
        return tok
    me = my_name()
    b = next((b for b in bots() if b["name"] == me), None)
    return _token(str(b.get("token") or b.get("name") or "")) if b else ""


def is_me(ts: str, me: str | None = None) -> bool:
    """True only when this bot is the designated captain of the thread.

    DEFAULT_CAPTAIN alone does NOT make is_me True. That was the bug: Antigravity
    spoke as「本线程队长」before the human named anyone (or after naming someone else
    while a stale default turn was still running).

    Always resolve BC → human origin (via designated) so a captain answering on the
    collaboration thread still recognizes itself.
    """
    me = (me or my_name()).lower()
    me = ALIASES.get(me, me)
    if not me or not ts:
        return False
    rec = designated(ts)
    if not rec:
        return False
    ids = bot_ids() or {}
    rec_uid = str(rec.get("user_id") or "").strip()
    if rec_uid:
        my_uids = set()
        for n, uid in ids.items():
            if not uid:
                continue
            if n == me or ALIASES.get(n, n) == me:
                my_uids.add(uid)
        if me in ids and ids[me]:
            my_uids.add(ids[me])
        if rec_uid in my_uids:
            return True
    rec_name = ALIASES.get(str(rec.get("name") or "").lower(), str(rec.get("name") or "").lower())
    return bool(rec_name) and rec_name == me


def ensure_default_captain(ts: str, reason: str = "team-or-debate") -> dict:
    """If team/debate needs a driver and nobody was named, activate DEFAULT_CAPTAIN into the store."""
    rec = designated(ts)
    if rec:
        return rec
    d = default()
    if not d:
        return {}
    word = d.get("name") or d.get("user_id") or ""
    return record(ts, word, f"default-activated:{reason}") or designated(ts)


def scan_thread(token: str, channel: str, ts: str) -> dict | None:
    '''Re-read the human thread; captain = NEWEST human appointment in that thread.

    Authority = human Slack messages, not a hand-edited ledger.
    Always resolves BC thread_ts -> human origin thread + origin_channel first,
    and syncs THREAD_*_TEAM.json from root message msgs[0] (>=2 bot mentions)
    or explicit human team directive even when no captain line matched yet.
    '''
    origin, origin_ch, tok = _resolve_origin_thread(ts, channel, token)
    if not (tok and origin_ch and origin):
        return None
    r, _used_tok = _fetch_thread_replies(tok, origin_ch, origin, limit=200)
    if not r.get("ok"):
        return None
    msgs = r.get("messages") or []
    local = set(known_all_bot_uid_map().keys()) | set(bot_ids().values())
    try:  # 辩论开关/级别（管理员 2026-10-17）：人类在本线程说的最新一条为准
        import debate_mode
        debate_mode.scan_messages(origin, msgs, local)
    except Exception:
        pass
    found = None  # (word, msg_ts, raw_text)
    for msg in msgs:
        if msg.get("bot_id") or msg.get("subtype") or msg.get("user") in local:
            continue
        raw = msg.get("text") or ""
        word = detect(raw)
        if word:
            found = (word, float(msg.get("ts") or 0), raw)
    if not found:
        try:
            sync_thread_team_from_slack_root(origin, origin_ch, _used_tok or tok, messages=msgs)
        except Exception as e:
            print(f"scan_thread root team sync failed: {e}", file=sys.stderr)
        return None
    rec = record(origin, found[0], "auto", found[1])
    try:
        if rec:
            sync_thread_team_from_slack_root(origin, origin_ch, _used_tok or tok, messages=msgs, captain_rec=rec)
            sync_thread_team_from_appoint(origin, found[2], rec, channel=origin_ch, token=_used_tok or tok)
    except Exception as e:
        print(f"scan_thread team sync failed: {e}", file=sys.stderr)
    return rec

LEAD_FLAG = re.compile(r"^\s*(?:(?:🇨🇳|:cn:|:flag-cn:)\s*)+")


def strip_flag(text: str) -> str:
    return LEAD_FLAG.sub("", text or "", count=1)


_CAPTAIN_CLAIM = re.compile(
    r"(?:我是|本人是|作为)(?:本线程|本线|本串|这个线程)?(?:的)?(?:唯一)?队长"
    r"|(?:本线程|本线|本串)(?:的)?(?:唯一)?队长"
)


def scrub_captain_claim(text: str) -> str:
    """Non-captains must not verbally claim captaincy even if the model writes it."""
    if not text:
        return text
    # Soften common claim phrases without deleting the whole reply.
    out = text
    out = re.sub(r"我是\s*(?:Slack\s*里的\s*)?[^。\n]{0,40}?（本线程队长）", "我是团队成员（不是本线程队长）", out)
    out = re.sub(r"（本线程队长）", "（不是本线程队长）", out)
    out = re.sub(r"本线程队长已会同", "按成员身份已会同", out)
    out = re.sub(r"按照团队红线[^。]{0,20}队长已", "按团队红线，成员已", out)
    out = re.sub(r"【队长接单[^】]*】", "【成员协同】", out)
    out = re.sub(r"(?:🇨🇳|:cn:)", "", out)
    if _CAPTAIN_CLAIM.search(out) and "不是本线程队长" not in out[:80]:
        out = "【更正：我不是本线程队长】\n" + out
    return out


def flag(text: str, ts: str | None = None, me: str | None = None) -> str:
    """Only the designated captain may wear 🇨🇳. Everyone else: strip it.

    If ts is a BC thread_ts, resolve to human origin first (管理员 2026-11-20).
    """
    ts = ts or current()
    if not text:
        return text
    # BC ts → human origin for captain identity
    try:
        import backchannel as _bc
        ts = _bc.resolve_human_origin(str(ts or "")) or ts
    except Exception:
        pass
    body = strip_flag(text)
    # also strip mid-line accidental flags at start after whitespace/emoji noise
    body = LEAD_FLAG.sub("", body or "", count=1)
    if is_me(ts, me):
        return f"{FLAG} {body}"
    # Non-captain: never keep 🇨🇳 / :cn:
    body = scrub_captain_claim(body)
    body = LEAD_FLAG.sub("", body or "", count=1)
    body = re.sub(r"^\s*(?:🇨🇳|:cn:|:flag-cn:|🚩)\s*", "", body)
    return body



_EXPLICIT_TEAM_LOCK_RE = re.compile(
    r"(?:"
    r"(?:当前[的得地]?(?:团队成员|临时团队|成员)|临时团队成员|临时团队|团队成员|队员|临时成员|团队|小组)\s*(?:改为|换成|调整为|只要|只叫|为|是|有|仅限|只有|包括|[:：])"
    r"|请?\s*(?:团结|带领|和|与)\s*队员"
    r")",
    re.I,
)

_WHOLE_GROUP_ROOT_RE = re.compile(
    r"(?:<!(?:channel|here|everyone)>|(?:^|[\s，,。！!])@(?:all|everyone|here|leishen|leisheng|全员|全体)(?![A-Za-z0-9_-]))",
    re.I,
)


def known_all_bot_uid_map() -> dict[str, str]:
    '''Map every known bot Slack UID across leishen/think16/gamepc to canonical name.'''
    uid_map: dict[str, str] = {}
    try:
        groups_data = json.loads((ROOT / "rules" / "groups.json").read_text(encoding="utf-8"))
        for g in (groups_data.get("groups") or {}).values():
            for u in (g.get("members") or []):
                u = str(u or "").strip()
                if u.startswith(("U", "W")) and u not in uid_map:
                    uid_map[u] = u
    except Exception:
        pass
    try:
        raw_ids = json.loads(IDS.read_text(encoding="utf-8"))
    except Exception:
        raw_ids = bot_ids() or {}
    preferred_names = [b.get("name") for b in bots() if b.get("name")]
    for nm in preferred_names:
        uid = str(raw_ids.get(nm) or "").strip()
        if uid.startswith(("U", "W")):
            uid_map[uid] = nm
    for nm, uid in (raw_ids or {}).items():
        uid = str(uid or "").strip()
        if uid.startswith(("U", "W")) and (uid not in uid_map or uid_map[uid] == uid):
            uid_map[uid] = str(nm)
    return uid_map


def _extract_bot_uids_in_text(text: str, *, include_plain_aliases: bool = False) -> list[str]:
    known = known_all_bot_uid_map()
    if not text:
        return []
    uids: list[str] = []
    seen: set[str] = set()
    for uid in re.findall(r"<@([UW][A-Z0-9]+)(?:\|[^>]*)?>", text):
        if uid in known and uid not in seen:
            seen.add(uid)
            uids.append(uid)
    if include_plain_aliases:
        try:
            import backchannel as _bc
            roster = _bc._bot_uid_set()
        except Exception:
            roster = {}
        if roster:
            for name in re.findall(r"(?<![<\w.])@([A-Za-z][\w-]*)", text):
                key = name.lower()
                uid = roster.get(key) or roster.get(key.replace("_", "-")) or ""
                if uid and uid in known and uid not in seen:
                    seen.add(uid)
                    uids.append(uid)
    return uids


def _is_valid_channel_id(ch: str) -> bool:
    return bool(re.match(r"^[CDG][A-Z0-9]{6,}$", str(ch or "").strip()))


def _any_slack_token(preferred: str = "") -> list[str]:
    out: list[str] = []
    for cand in (preferred, my_token()):
        if cand and cand not in out:
            out.append(cand)
    for b in bots():
        pref = str(b.get("token") or "").strip()
        if not pref:
            continue
        tok = _token(pref)
        if tok and tok not in out:
            out.append(tok)
    return out


def _resolve_origin_thread(ts: str, channel: str = "", token: str = "") -> tuple[str, str, str]:
    '''Resolve any thread ts (including #bot-backchannel) -> (origin_ts, origin_channel, slack_token).'''
    raw_ts = str(ts or "").strip()
    origin = raw_ts
    bc_cid = ""
    bc_data: dict = {}
    try:
        import backchannel as _bc
        bc_data = _bc.load() or {}
        bc_cid = str(bc_data.get("channel_id") or "")
        if raw_ts:
            origin = _bc.resolve_human_origin(raw_ts) or raw_ts
    except Exception:
        origin = raw_ts

    ch = str(channel or "").strip()
    if ch and ch == bc_cid:
        ch = ""
    if not _is_valid_channel_id(ch):
        ch = ""

    if not ch and origin and isinstance(bc_data, dict):
        stem = thread_key(origin)
        dirs = bc_data.get("directories") or {}
        for k in (origin, stem):
            meta = dirs.get(k) or {}
            cand = str(meta.get("origin_channel") or "").strip()
            if _is_valid_channel_id(cand) and cand != bc_cid:
                ch = cand
                break
        if not ch:
            threads = bc_data.get("threads") or {}
            for k in (origin, stem):
                for it in (threads.get(k) or []):
                    if isinstance(it, dict):
                        cand = str(it.get("origin_channel") or "").strip()
                        if _is_valid_channel_id(cand) and cand != bc_cid:
                            ch = cand
                            break
                if ch:
                    break
            if not ch and raw_ts:
                try:
                    import backchannel as _bc
                    ent = _bc._find_entry(bc_data, raw_ts) or {}
                    cand = str(ent.get("origin_channel") or "").strip()
                    if _is_valid_channel_id(cand) and cand != bc_cid:
                        ch = cand
                except Exception:
                    pass

    if not ch and origin:
        stem = thread_key(origin)
        for p in (ROOT / "workspace" / f"PROGRESS_{origin}.json", ROOT / "workspace" / f"PROGRESS_{stem}.json"):
            try:
                pdata = json.loads(p.read_text(encoding="utf-8"))
                cand = str(pdata.get("channel") or "").strip()
                if _is_valid_channel_id(cand) and cand != bc_cid:
                    ch = cand
                    break
            except Exception:
                continue

    if not ch:
        for env_key in ("OPENAB_ORIGIN_CHANNEL", "OPENAB_CHANNEL", "SLACK_CHANNEL"):
            cand = str(os.environ.get(env_key) or "").strip()
            if _is_valid_channel_id(cand) and cand != bc_cid:
                ch = cand
                break

    toks = _any_slack_token(token)
    return origin, ch, (toks[0] if toks else "")


def _fetch_thread_replies(token: str, channel: str, origin_ts: str, limit: int = 200) -> tuple[dict, str]:
    toks = _any_slack_token(token)
    if not (toks and channel and origin_ts):
        return {"ok": False, "error": "missing_params"}, token
    last: dict = {"ok": False, "error": "no_token"}
    for i, tok in enumerate(toks):
        r = slack(tok, "conversations.replies", {"channel": channel, "ts": origin_ts, "limit": limit})
        if r.get("ok"):
            return r, tok
        last = r
        err = str(r.get("error") or "")
        if err not in ("not_in_channel", "channel_not_found", "invalid_auth", "account_inactive", "missing_scope"):
            return r, tok
        if i >= 3:
            break
    return last, token


def _write_thread_rosters_fast_path(ts: str, stem: str, members: list[dict], source: str) -> None:
    roster_dir = ROOT / "state" / "thread_rosters"
    roster_dir.mkdir(parents=True, exist_ok=True)
    local = [m["name"] for m in members if isinstance(m, dict) and m.get("name")]
    for key in (ts, stem):
        if not key:
            continue
        (roster_dir / f"{key}.json").write_text(
            json.dumps(
                {
                    "thread_ts": key,
                    "leishen_local_bots": local,
                    "do_not_use_default_roster": True,
                    "source": source,
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )


def _write_locked_thread_team(
    origin_ts: str,
    root_uids: list[str],
    captain_rec: dict | None,
    source: str,
    note: str,
    *,
    preserve_impaired: bool = True,
) -> dict | None:
    stem = thread_key(origin_ts)
    if not stem:
        return None
    known = known_all_bot_uid_map()
    ids = bot_ids() or {}
    cap_rec = captain_rec if isinstance(captain_rec, dict) else {}
    cap_name = str(cap_rec.get("name") or "").strip()
    cap_uid = str(cap_rec.get("user_id") or "").strip()
    if not cap_uid and cap_name:
        cap_uid = str(ids.get(cap_name.lower()) or ids.get(cap_name) or "")

    team_path = ROOT / "workspace" / f"THREAD_{stem}_TEAM.json"
    existing: dict = {}
    try:
        if team_path.is_file():
            existing = json.loads(team_path.read_text(encoding="utf-8"))
    except Exception:
        existing = {}

    impaired_uids: list[str] = []
    if preserve_impaired and isinstance(existing, dict) and not str(source).startswith("human_explicit_"):
        for u in (existing.get("impaired_uids") or []):
            su = str(u or "").strip()
            if su and su not in impaired_uids:
                impaired_uids.append(su)
    impaired_set = set(impaired_uids)

    ordered_root: list[str] = []
    seen_root: set[str] = set()
    for u in (root_uids or []):
        su = str(u or "").strip()
        if su and su.startswith(("U", "W")) and su not in seen_root:
            seen_root.add(su)
            ordered_root.append(su)

    members: list[dict] = []
    for uid in ordered_root:
        if uid == cap_uid or uid in impaired_set:
            continue
        members.append({"name": known.get(uid, uid), "user_id": uid})

    if (
        isinstance(existing, dict)
        and existing.get("do_not_use_default_roster")
        and existing.get("source") == source
        and (existing.get("captain") or {}).get("user_id", "") == cap_uid
        and [m.get("user_id") for m in (existing.get("members") or []) if isinstance(m, dict)] == [m["user_id"] for m in members]
        and list(existing.get("root_uids") or []) == ordered_root
    ):
        return existing

    out = {
        "thread_ts": origin_ts,
        "captain": {
            "name": cap_name,
            "user_id": cap_uid,
        },
        "source": source,
        "at": str(cap_rec.get("at") or time.strftime("%F %T")),
        "root_uids": ordered_root,
        "members": members,
        "team": members,
        "impaired_uids": impaired_uids,
        "do_not_use_default_roster": True,
        "enforce_in_debate_py": True,
        "note": note,
    }
    team_path.parent.mkdir(parents=True, exist_ok=True)
    team_path.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    _write_thread_rosters_fast_path(origin_ts, stem, members, source)
    return out


def sync_thread_team_from_slack_root(
    ts: str,
    channel: str = "",
    token: str = "",
    *,
    messages: list | None = None,
    captain_rec: dict | None = None,
) -> dict | None:
    '''Authoritative thread-team resolver from Slack human history:
    1) Newest human explicit roster directive (e.g. 团队成员为/改为 @A @B) wins.
    2) Otherwise, human thread-creation root message (msgs[0], excluding bots & @all/@leishen)
       with >=2 mentioned bots locks the team strictly to those invited bots.
    3) If root had <2 bots and an existing explicit/appoint lock is already present, preserve it.
    '''
    try:
        origin, origin_ch, tok = _resolve_origin_thread(ts, channel, token)
        if not origin:
            return None
        stem = thread_key(origin)
        team_path = ROOT / "workspace" / f"THREAD_{stem}_TEAM.json"
        existing: dict | None = None
        try:
            if team_path.is_file():
                d = json.loads(team_path.read_text(encoding="utf-8"))
                if isinstance(d, dict) and d.get("do_not_use_default_roster"):
                    existing = d
        except Exception:
            existing = None

        msgs = list(messages) if messages is not None else None
        if msgs is None:
            if not (origin_ch and tok):
                return existing
            r, _used_tok = _fetch_thread_replies(tok, origin_ch, origin, limit=200)
            if not r.get("ok"):
                return existing
            msgs = r.get("messages") or []

        known = known_all_bot_uid_map()
        human_msgs = [
            m for m in (msgs or [])
            if isinstance(m, dict)
            and not m.get("bot_id")
            and not m.get("subtype")
            and str(m.get("user") or "").strip() not in known
        ]
        if not human_msgs:
            return existing

        explicit_found: tuple[list[str], list[str], str] | None = None
        for hm in human_msgs:
            raw = strip_quoted(hm.get("text") or "")
            m_exp = _EXPLICIT_TEAM_LOCK_RE.search(raw)
            if not m_exp:
                continue
            seg_uids = _extract_bot_uids_in_text(raw[m_exp.end():], include_plain_aliases=True)
            if seg_uids:
                all_in_msg = _extract_bot_uids_in_text(raw, include_plain_aliases=True)
                hm_ts = str(hm.get("ts") or origin)
                explicit_found = (seg_uids, all_in_msg, f"human_explicit_{hm_ts}")

        cap_rec = captain_rec if captain_rec is not None else (designated(origin) or {})
        cap_uid = str((cap_rec or {}).get("user_id") or "").strip()
        if explicit_found:
            seg_uids, all_in_msg, src = explicit_found
            root_list = ([cap_uid] if cap_uid and cap_uid in all_in_msg and cap_uid not in seg_uids else []) + list(seg_uids)
            return _write_locked_thread_team(
                origin,
                root_list,
                cap_rec,
                src,
                "人类显式指定成员列表；debate/ACP/BC 只准叫此名单。",
            )

        first_raw = strip_quoted(human_msgs[0].get("text") or "")
        if not _WHOLE_GROUP_ROOT_RE.search(first_raw):
            root_uids = _extract_bot_uids_in_text(first_raw, include_plain_aliases=True)
            if len(root_uids) >= 2:
                root_ts = str(human_msgs[0].get("ts") or origin)
                return _write_locked_thread_team(
                    origin,
                    root_uids,
                    cap_rec,
                    f"human_thread_root_{root_ts}",
                    "人类创建消息串群聊时 @ 邀请的成员（>=2 名）；debate/ACP/BC 只准叫此名单。",
                )

        if existing:
            reconcile_thread_team_on_captain_change(origin, cap_rec)
            try:
                return json.loads(team_path.read_text(encoding="utf-8"))
            except Exception:
                return existing
        return None
    except Exception as e:
        print(f"sync_thread_team_from_slack_root failed: {e}", file=sys.stderr)
        return None


def reconcile_thread_team_on_captain_change(
    ts: str, new_rec: dict | None, old_rec: dict | None = None
) -> None:
    '''When captaincy changes on a thread with an existing THREAD_*_TEAM.json lock,
    keep the lock coherent: set captain=new_rec, remove new_rec from members, and retain
    the outgoing captain in members (when part of root_uids or when root_uids unset).'''
    try:
        origin, _, _ = _resolve_origin_thread(ts)
        stem = thread_key(origin or ts)
        if not stem:
            return
        team_path = ROOT / "workspace" / f"THREAD_{stem}_TEAM.json"
        if not team_path.is_file():
            return
        try:
            data = json.loads(team_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(data, dict) or not data.get("do_not_use_default_roster"):
            return
        known = known_all_bot_uid_map()
        ids = bot_ids() or {}
        by_id = {**{v: k for k, v in ids.items() if v}, **known}
        new_name = str((new_rec or {}).get("name") or "").strip()
        new_uid = str((new_rec or {}).get("user_id") or "").strip() or str(ids.get(new_name.lower()) or ids.get(new_name) or "")
        if not new_uid and not new_name:
            return
        old_in_file = data.get("captain") if isinstance(data.get("captain"), dict) else {}
        old_name = str((old_rec or {}).get("name") or old_in_file.get("name") or "").strip()
        old_uid = str((old_rec or {}).get("user_id") or old_in_file.get("user_id") or "").strip()
        if not old_uid and old_name:
            old_uid = str(ids.get(old_name.lower()) or ids.get(old_name) or "")

        impaired_set = {str(u).strip() for u in (data.get("impaired_uids") or []) if u}
        root_uids = [str(u).strip() for u in (data.get("root_uids") or []) if str(u).strip().startswith(("U", "W"))]

        members: list[dict] = []
        seen_uids: set[str] = set()
        if root_uids:
            for uid in root_uids:
                if uid == new_uid or uid in impaired_set or uid in seen_uids:
                    continue
                seen_uids.add(uid)
                members.append({"name": by_id.get(uid, uid), "user_id": uid})
        else:
            raw_members = data.get("members") if isinstance(data.get("members"), list) else (data.get("team") or [])
            for item in raw_members:
                if isinstance(item, dict):
                    uid = str(item.get("user_id") or item.get("slack_id") or item.get("uid") or "").strip()
                    name = str(item.get("name") or "").strip()
                else:
                    uid = str(item or "").strip()
                    name = ""
                if not uid and name:
                    uid = str(ids.get(name.lower()) or ids.get(name) or "")
                if not uid or uid == new_uid or uid in impaired_set or uid in seen_uids:
                    continue
                seen_uids.add(uid)
                entry = dict(item) if isinstance(item, dict) else {}
                entry["user_id"] = uid
                entry["name"] = name or by_id.get(uid, uid)
                members.append(entry)

            if old_uid and old_uid != new_uid and old_uid not in impaired_set and old_uid not in seen_uids and old_uid.startswith(("U", "W")):
                seen_uids.add(old_uid)
                members.append({"name": old_name or by_id.get(old_uid, old_uid), "user_id": old_uid})

        data["captain"] = {"name": new_name or by_id.get(new_uid, new_uid), "user_id": new_uid}
        data["members"] = members
        data["team"] = members
        data["reconciled_at"] = time.strftime("%F %T")
        team_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        _write_thread_rosters_fast_path(origin or ts, stem, members, "reconcile_captain_change")
    except Exception as e:
        print(f"reconcile_thread_team_on_captain_change failed: {e}", file=sys.stderr)


def sync_thread_team_from_appoint(
    ts: str, text: str, captain_rec: dict, channel: str = "", token: str = ""
) -> None:
    '''Sync THREAD_*_TEAM.json when human appoints captain or specifies members.

    Priority:
      1) Explicit team clause in this message (团队成员为/改为/... @A @B) -> locks explicitly.
      2) Slack root message msgs[0] (>=2 bot mentions) or explicit history -> locks root team.
      3) Fallback if no root lock yet: captain appoint message listing >=1 non-captain teammate @s.
      Never create a 0-member lock for a 1-bot call like「@Cap 你是队长，联合团队」.
    '''
    try:
        origin, origin_ch, tok = _resolve_origin_thread(ts, channel, token)
        target_ts = origin or ts
        clean_text = strip_quoted(text or "")
        explicit = bool(_EXPLICIT_TEAM_LOCK_RE.search(clean_text))

        known = known_all_bot_uid_map()
        ids = bot_ids()
        cap_name = (captain_rec or {}).get("name") or ""
        cap_uid = (captain_rec or {}).get("user_id") or ids.get(cap_name.lower(), "") or ids.get(cap_name, "")

        if explicit:
            uids: list[str] = []
            try:
                import backchannel as _bc
                uids = list(_bc.parse_temp_team(clean_text, exclude_uids=[cap_uid] if cap_uid else None) or [])
            except Exception:
                uids = []
            if not uids:
                m = _EXPLICIT_TEAM_LOCK_RE.search(clean_text)
                segment = clean_text[m.end():] if m else ""
                uids = _extract_bot_uids_in_text(segment, include_plain_aliases=True)
            uids = [u for u in uids if u and u != cap_uid and u in known]
            if uids:
                all_in_msg = _extract_bot_uids_in_text(clean_text, include_plain_aliases=True)
                root_list = ([cap_uid] if cap_uid and cap_uid in all_in_msg and cap_uid not in uids else []) + uids
                _write_locked_thread_team(
                    target_ts,
                    root_list,
                    captain_rec,
                    f"human_explicit_{(captain_rec or {}).get('msg_ts') or ''}",
                    "人类点名队长+显式指定成员；debate/ACP/BC 只准叫此名单。",
                )
                return

        synced = sync_thread_team_from_slack_root(target_ts, origin_ch, tok, captain_rec=captain_rec)
        if synced and synced.get("do_not_use_default_roster"):
            return

        try:
            import backchannel as _bc
            appoint_uids = list(_bc.parse_temp_team(clean_text, exclude_uids=[cap_uid] if cap_uid else None) or [])
        except Exception:
            appoint_uids = []
        appoint_uids = [u for u in appoint_uids if u and u != cap_uid and u in known]
        if appoint_uids:
            _write_locked_thread_team(
                target_ts,
                ([cap_uid] if cap_uid else []) + appoint_uids,
                captain_rec,
                f"human_appoint_{(captain_rec or {}).get('msg_ts') or ''}",
                "人类点名队长+成员；debate/ACP/BC 只准叫此名单。",
            )
            return

        reconcile_thread_team_on_captain_change(target_ts, captain_rec)
    except Exception as e:
        print(f"sync_thread_team_from_appoint failed: {e}", file=sys.stderr)

def statutory_vice_captain() -> str:
    """Default deputy name from VICE_CAPTAIN file (not hand-picked per thread unless human names one)."""
    for p in (ROOT / "team" / "constitution" / "VICE_CAPTAIN", ROOT / "rules" / "VICE_CAPTAIN"):
        try:
            for line in p.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line and not line.startswith("#"):
                    return ALIASES.get(line, line)
        except OSError:
            continue
    order = succession_order()
    return order[1] if len(order) > 1 else (order[0] if order else "cursor")


def announce_vice_on_appoint(ts: str, captain_rec: dict, channel: str = "", token: str = "") -> None:
    """When human appoints a captain, tell the human who the statutory deputy is."""
    try:
        vice = statutory_vice_captain()
        cap_name = (captain_rec or {}).get("name") or ""
        if not vice or vice == cap_name:
            # next in succession after captain
            succ = [x for x in succession_order() if x != cap_name]
            vice = succ[0] if succ else "cursor"
        ids = bot_ids()
        vuid = ids.get(vice, "")
        cuid = (captain_rec or {}).get("user_id") or ids.get(cap_name, "")
        body = (
            f"🇨🇳【队长任命回执】队长：{cap_name}"
            + (f"（<@{cuid}>）" if cuid else "")
            + f"\n法定副队长：`{vice}`"
            + (f"（<@{vuid}>）" if vuid else "")
            + "（见 team/constitution/VICE_CAPTAIN；人类可另点名更换）\n"
            "监管：队长空转约 5 分钟且进度条唤醒耗尽/心跳停滞 → 副队长接任续跑主场，禁止团队空转。\n"
            "主场过程写 #bot-backchannel；人类串只留编号链接与短回执。"
        )
        if not (channel and ts and token):
            return
        import acp_common as ac
        ac.slack_api(
            token,
            "chat.postMessage",
            {"channel": channel, "thread_ts": str(ts), "text": body, "unfurl_links": False},
        )
    except Exception as e:
        print(f"announce_vice_on_appoint failed: {e}", file=sys.stderr)


def note_designation(ts: str, text: str, msg_ts, receiver_id: str | None = None, channel: str = "", token: str = "") -> dict | None:
    """Record a captain designation in a human message right away (before ack/flag), so a
    stale record never lets the old captain keep its flag. Never raises.

    receiver_id: the addressed bot after OpenAB strips <@me>; see detect().
    After a successful write, clear this bot's debate-absent.active so a prior 辩论缺席
    cannot be shown as 队长缺席 on the progress bar.
    """
    try:
        if "〔辩论呼叫〕" in (text or ""):
            return None
        if ts:
            sync_thread_team_from_slack_root(ts, channel, token)
        cur = designated(ts)
        # Avoid multi-bot race condition overwriting captain on the exact same human message
        if cur and cur.get("msg_ts") and abs(float(cur.get("msg_ts", 0)) - float(msg_ts)) < 2.0:
            return cur
        word = detect(text or "", receiver_id=receiver_id)
        if not (ts and word):
            return None
        rec = record(ts, word, "auto", float(msg_ts))
        if not rec:
            return None
        try:
            sync_thread_team_from_appoint(ts, text or "", rec, channel=channel, token=token)
        except Exception as e:
            print(f"note_designation: team sync failed for {ts}: {e}", file=sys.stderr)
        # Deputy is statutory unless human names one; always disclose on appoint
        try:
            ch = ""
            tok = my_token()
            # channel not always known here — acp ack path can pass via env
            import os
            ch = os.environ.get("OPENAB_CHANNEL") or os.environ.get("SLACK_CHANNEL") or ""
            if ch and tok:
                announce_vice_on_appoint(ts, rec, channel=ch, token=tok)
        except Exception as e:
            print(f"note_designation: vice announce failed: {e}", file=sys.stderr)
        try:
            import debate
            bot = ALIASES.get((rec.get("name") or "").lower(), (rec.get("name") or "").lower())
            if bot:
                debate.clear_absent(ts, bot)
        except Exception as e:
            print(f"note_designation: clear_absent failed for {ts}: {e}", file=sys.stderr)
        return rec
    except Exception:
        return None


def rules_line(ts: str) -> str:
    rec = designated(ts)
    if not rec:
        d = default()
        dname = label(d) if d else "DEFAULT_CAPTAIN"
        return (f"【本线程队长】thread_ts={ts} 还没有人类点名的队长。"
                "点名之前任何 bot（含默认候选人）都不得以队长身份发言，不得自称本线程队长，不得加 🇨🇳。"
                f"仅当人类明确说「你是队长/队长是X」，或以联合团队/辩论授权且仍无人点名时，才由 {dname} 写入账本接任。"
                "所有 bot 服从 captains.json 这一本账。")
    me = is_me(ts)
    src_raw = rec.get("source", "") or ""
    if src_raw == "manual":
        src = "人工指定"
    elif src_raw == "auto":
        src = "人类在本线程点名"
    elif str(src_raw).startswith("default"):
        src = "默认接任（因团队/辩论需要且无人点名）"
    elif str(src_raw).startswith("succession"):
        src = "顺位接任（原队长停滞/失联，系统监视器法定移交）"
    else:
        src = src_raw or "指定"

    is_succession = str(src_raw).startswith("succession")

    if me:
        succession_note = (
            "【顺位接任法定有效】本线程队长已通过系统顺位继承监视器（succession）移交给你，顺位继承是团队法定机制；"
            "你现在就是本线程正式队长，你在本线程的每条消息会自动带 🇨🇳，不要自己再加。"
            "当人类询问你是否是顺位继承的队长时，必须正面确认接任（如「是的，我已顺位接任本线程队长」），严禁以「未经人类点名」为由自我否定。\n"
            if is_succession else
            "你就是本线程队长，你在本线程的每条消息会自动带 🇨🇳，不要自己再加。"
        )
        return (f"【本线程队长】thread_ts={ts} 的队长是 {label(rec)}（{src}）。"
                + succession_note
                + "本会话第一次以队长身份行动前（刚被任命、新开会话、上下文压缩后），先完整读一遍队长记忆 "
                "`/home/ubuntu/ai-group-chat/team/CAPTAIN_MEMORY.md` 和队长 QA 专家手册 `/home/ubuntu/ai-group-chat/team/CAPTAIN_BOT_QA_EXPERT.md`；本会话读过就不再读。"
                "两份里的旧条目与宪法、技能冲突时，以宪法和技能为准。"
                "只有人类能主动换队长（或由系统顺位继承交接）；各线程的队长互不相同，不要沿用其他线程的队长。"
                "换队长时旧队长只停止驱动辩论（debate.py），工程/PROGRESS 由新队长交接继续——禁止理解成一切任务全停。")
    else:
        return (f"【本线程队长】thread_ts={ts} 的队长是 {label(rec)}（{src}）。"
                "你不是本线程队长，禁止自称队长/本线程队长，也不要自己加 🇨🇳。若上一回合误称，本回合必须更正。"
                "只有人类能主动换队长（或由系统顺位继承交接）；各线程的队长互不相同，不要沿用其他线程的队长。"
                "换队长时旧队长只停止驱动辩论（debate.py），工程/PROGRESS 由新队长交接继续——禁止理解成一切任务全停。")


SUCCESSION_FILE = ROOT / "team" / "constitution" / "SUCCESSION_ORDER"
HEARTBEAT_DIR = _leishen_state("captain_heartbeat")


def succession_order() -> list[str]:
    """Ordered captain successors (bot names)."""
    try:
        lines = SUCCESSION_FILE.read_text(encoding="utf-8").splitlines()
    except OSError:
        lines = []
    out = []
    for ln in lines:
        s = ln.split("#", 1)[0].strip().lower()
        if not s:
            continue
        s = ALIASES.get(s, s)
        if s and s not in out:
            out.append(s)
    if not out:
        d = default().get("name") or "antigravity"
        out = [ALIASES.get(d, d)]
    return out


def write_heartbeat(ts: str, *, phase: str = "", detail: str = "", bot: str | None = None) -> None:
    """Captain (or acting captain) pulse — vice-captain monitors this."""
    bot = bot or my_name() or ""
    if not ts or not bot:
        return
    try:
        HEARTBEAT_DIR.mkdir(parents=True, exist_ok=True)
        path = HEARTBEAT_DIR / f"{thread_key(ts)}.json"
        payload = {
            "thread_ts": ts,
            "bot": bot,
            "user_id": bot_ids().get(bot, ""),
            "phase": phase or "",
            "detail": (detail or "")[:200],
            "at": time.strftime("%F %T"),
            "epoch": time.time(),
        }
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass


def read_heartbeat(ts: str) -> dict:
    try:
        return json.loads((HEARTBEAT_DIR / f"{thread_key(ts)}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def next_successors(current_name: str) -> list[str]:
    """Circular succession order excluding current captain (never leaves trailing bots with only web-bots)."""
    order = succession_order()
    cur = ALIASES.get((current_name or "").lower(), (current_name or "").lower())
    if cur in order:
        idx = order.index(cur)
        return order[idx + 1 :] + order[:idx]
    return [n for n in order if n != cur]


def promote_successor(ts: str, new_bot: str, *, reason: str = "dead") -> dict | None:
    """Promote next bot as captain WITHOUT aborting in-flight team/debate work."""
    return record(ts, new_bot, f"succession:{reason}")


def handover_thread_captain(
    ts: str,
    new_bot: str,
    *,
    source: str = "manual",
    wake: bool = False,
    reason: str = "",
) -> dict:
    """Seamless manual captain handover across captains.json, team lock, progress, ledgers, and optional BC wake."""
    old_rec = designated(ts) or {}
    old_name = _norm_bot_name(old_rec.get("name") or "") or (default().get("name") or "")
    rec = record(ts, new_bot, source)
    if not rec:
        return {"ok": False, "error": f"unknown bot: {new_bot}"}
    new_name = _norm_bot_name(rec.get("name") or new_bot)
    steps: list[str] = ["captains_json", "progress_handover", "team_reconcile", "heartbeat"]

    origin = str(ts or "")
    try:
        import backchannel as _bc
        origin = _bc.resolve_human_origin(origin) or origin
    except Exception:
        pass
    stem = thread_key(origin or ts)
    why_txt = (reason or f"手动切换队长 ({source})").strip()

    # Append handover note to existing ledgers / thread memory so the new captain inherits context.
    try:
        note = (
            f"\n## 👑 队长手动切换 {time.strftime('%F %T')}\n"
            f"- from: {old_name or '-'}\n"
            f"- to: {new_name}\n"
            f"- source: {source}\n"
            f"- reason: {why_txt}\n"
        )
        ws = ROOT / "workspace"
        if ws.is_dir():
            for fname in (f"COLLAB_{stem}.md", f"DEBATE_{stem}.md", f"DEBATE_{origin}.md", f"THREAD_{stem}_MEMORY.md"):
                p = ws / fname
                if p.is_file():
                    with p.open("a", encoding="utf-8") as fh:
                        fh.write(note)
                    steps.append(f"ledger:{fname}")
    except OSError:
        pass

    wake_res: dict = {"ok": False, "skipped": not wake}
    if wake and NUMERIC_THREAD_RE.match(origin) and old_name != new_name:
        try:
            import backchannel as _bc
            import captain_succession as _cs
            entry = _bc.lookup_main_field(origin) or {}
            if entry and not _bc.is_repair_bc(entry):
                field = {
                    "origin_ts": origin,
                    "bc_ts": str(entry.get("thread_ts") or ""),
                    "phase": str(entry.get("phase") or "awaiting_supplements"),
                    "link": str(entry.get("link") or ""),
                    "channel_id": str((_bc.load() or {}).get("channel_id") or ""),
                    "human_channel": str(entry.get("human_channel") or entry.get("origin_channel") or ""),
                    "title": str(entry.get("title") or ""),
                    "breakdown": list(entry.get("breakdown") or []),
                    "team_uids": list(_bc.locked_team_uids(str(entry.get("thread_ts") or ""), origin) or entry.get("team_uids") or []),
                }
                if field.get("bc_ts") and field.get("channel_id"):
                    sender = _cs.pick_wake_sender(new_name, also_exclude=[old_name]) or new_name
                    new_uid = str((bot_ids() or {}).get(new_name) or "")
                    at_new = f"<@{new_uid}>" if new_uid else new_name
                    team_uids = field["team_uids"]
                    team_str = " ".join(f"<@{u}>" for u in team_uids) if team_uids else "沿用锁定名单"
                    bd_str = "\n".join(f"  {i}. {b}" for i, b in enumerate(field["breakdown"][:8], 1)) or "  （读取主场台账续跑）"
                    brief = (
                        f"{at_new} 【手动换帅·无缝接棒】人类已将本线程队长从 `{old_name}` 切换为 `{new_name}`（原因：{why_txt}）。\n"
                        f"主场协作串：<{field['link'] or field['bc_ts']}> · origin=`{origin}` · 阶段=`{field['phase']}`\n"
                        f"锁定议题（原样继承，禁止推倒重来）：\n{bd_str}\n"
                        f"当前团队成员（原样沿用）：{team_str}\n"
                        f"本回合立刻做：{_cs.phase_action(field['phase'])}"
                    )
                    ok_bc = _cs.post_as(sender, field["channel_id"], brief, field["bc_ts"])
                    ok_h = False
                    if field["human_channel"]:
                        h_msg = (
                            f"{at_new} 🇨🇳【队长交接回执】人类已在本控制台将本线程队长切换为 `{new_name}`（接替 `{old_name}`），"
                            f"完整继承原团队与锁定议题，继续在主场协作串推进：<{field['link'] or field['bc_ts']}>"
                        )
                        ok_h = _cs.post_as(new_name, field["human_channel"], h_msg, origin)
                    wake_res = {"ok": bool(ok_bc or ok_h), "bc": ok_bc, "human": ok_h, "sender": sender}
                    if wake_res["ok"]:
                        steps.append("slack_wake")
        except Exception as exc:
            wake_res = {"ok": False, "error": repr(exc)}

    return {
        "ok": True,
        "thread_ts": origin,
        "old_captain": old_name,
        "new_captain": new_name,
        "record": rec,
        "steps": steps,
        "wake": wake_res,
    }


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__)
        return 2
    cmd = argv[1]
    if cmd == "set" and len(argv) == 4:
        rec = record(argv[3], argv[2], "manual")
        if not rec:
            print(f"unknown bot: {argv[2]}", file=sys.stderr)
            return 2
        print(f"thread {thread_key(argv[3])} captain = {label(rec)}")
    elif cmd == "handover" and len(argv) >= 4:
        wake = "--wake" in argv[4:]
        reason = ""
        if "--reason" in argv[4:]:
            ri = argv.index("--reason")
            if ri + 1 < len(argv):
                reason = argv[ri + 1]
        res = handover_thread_captain(argv[3], argv[2], source="webui", wake=wake, reason=reason)
        if not res.get("ok"):
            print(res.get("error") or "handover failed", file=sys.stderr)
            return 2
        print(json.dumps(res, ensure_ascii=False))
    elif cmd == "set-default" and len(argv) == 3:
        rec = set_default_captain(argv[2])
        if not rec:
            print(f"unknown bot: {argv[2]}", file=sys.stderr)
            return 2
        print(f"default captain = {rec['name']}")
    elif cmd == "set-vice" and len(argv) == 3:
        rec = set_vice_captain(argv[2])
        if not rec:
            print(f"unknown bot: {argv[2]}", file=sys.stderr)
            return 2
        print(f"vice captain = {rec['name']}")
    elif cmd == "clear" and len(argv) == 3:
        with _Locked() as data:
            data.pop(thread_key(argv[2]), None)
        print(f"thread {thread_key(argv[2])} captain = 未指定")
    elif cmd == "get" and len(argv) == 3:
        print(label(captain(argv[2])))
    elif cmd == "list":
        for k, v in sorted(load().items()):
            print(k, label(v), v.get("source"), v.get("at"))
        print("default", label(default()))
    elif cmd == "scan" and len(argv) >= 3:
        b0 = bots()[0]
        tok = _token(str(b0.get("token") or b0.get("name") or ""))
        for ts in argv[3:]:
            rec = scan_thread(tok, argv[2], ts)
            print(ts, label(rec) if rec else "-")
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
