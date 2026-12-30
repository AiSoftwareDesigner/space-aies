"""Gemini-web account pool (like grokbot/pool.py): one Google account (browser profile) per app,
failover only to FREE healthy accounts, never another app's bound account unless it is shared.

config.json:
  "accounts": [{"name": "acct1", "enabled": true, "note": ""}],      order = preference
  "bindings": {"gemini-web1": "acct1" | ["acct1", "acct2"]},
  "shared":   ["acctX"],                                            may serve several apps
  "apps":     {"gemini-web1": {"model": "Gemini 4", "strength": "medium"}},
  "quota_cooldown_min": 180, "invalid_cooldown_min": 360
  "strategy": "balance" | "sticky"     balance (default): new thread -> healthiest least-loaded candidate,
                                        a thread stays on its account while healthy; sticky = old preference order
  "prefer_accounts": ["acct7"]         pin healthy accounts first (latency; failover still walks rest)
  "warm_slots": 4                      always-on Donut browsers for this bot (isolated HOME)
  "switch_states": ["quota","logged_out"]  ONLY these force thread rebind; timeout/network do not
state/accounts-status.json: {"accounts": {name: {state, until, last_ok, last_error, detail, turns, quota_hits}},
                             "assignments": {app: acct}, "table": [key-free rows for the canvas]}
state/pool_errors.jsonl: every page/runtime error for pool-manager review (user teaches which matter).
Page states -> verdicts: quota -> cooldown; logged_out/captcha/unsupported -> invalid (retried after
invalid_cooldown or after a successful `accounts.py check`); timeout/error -> transient (no change).
"""
from __future__ import annotations

import fcntl, json, os, re, time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.join(DIR, "config.json")
STATUS = os.path.join(DIR, "state", "accounts-status.json")
ERROR_LOG = os.path.join(DIR, "state", "pool_errors.jsonl")
TZ = timezone(timedelta(hours=8))
NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,30}$")
RESERVED = {"accounts", "bindings", "shared", "apps", "files", "quota_cooldown_min", "invalid_cooldown_min",
            "strategy", "prefer_accounts", "warm_slots", "switch_states"}
BAD = {"quota": "quota", "logged_out": "invalid", "captcha": "invalid", "unsupported": "invalid"}
# Hard rebind only on quota exhaustion or ban/logout. Network timeout stays on the same account.
DEFAULT_SWITCH_STATES = ("quota", "logged_out", "unsupported", "captcha", "invalid", "error")
DEFAULT_WARM_SLOTS = 4


def load_config(path=None) -> dict:
    p = path or CONFIG
    try:
        c = json.load(open(p))
    except (FileNotFoundError, ValueError):
        c = {}
    return migrate(c)


def migrate(c: dict) -> dict:
    """Old format {"gemini-web1": "acct1", "files": {...}} -> accounts/bindings."""
    c.setdefault("accounts", []); c.setdefault("bindings", {}); c.setdefault("shared", []); c.setdefault("apps", {})
    for k in [k for k, v in c.items() if k not in RESERVED and isinstance(v, str)]:
        c["bindings"].setdefault(k, c.pop(k))
    names = {a["name"] for a in c["accounts"]}
    for v in c["bindings"].values():
        for n in ([v] if isinstance(v, str) else v):
            if n not in names:
                c["accounts"].append({"name": n, "enabled": True, "note": ""}); names.add(n)
    return c


def save_config(c: dict, path=None):
    p = path or CONFIG
    with open(p + ".tmp", "w") as f:
        json.dump(c, f, ensure_ascii=False, indent=1); f.write("\n")
    os.replace(p + ".tmp", p)


@contextmanager
def _locked(path=None):
    p = path or STATUS
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p + ".lock", "w") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            st = json.load(open(p))
        except (FileNotFoundError, ValueError):
            st = {}
        st.setdefault("accounts", {}); st.setdefault("assignments", {})
        yield st
        with open(p + ".tmp", "w") as f:
            json.dump(st, f, ensure_ascii=False, indent=1)
        os.replace(p + ".tmp", p)


def read_status(path=None) -> dict:
    try:
        st = json.load(open(path or STATUS))
    except (FileNotFoundError, ValueError):
        st = {}
    st.setdefault("accounts", {}); st.setdefault("assignments", {})
    # Soft-heal: expired cooldowns should not keep state=invalid/quota forever.
    now = time.time()
    for _n, _s in st["accounts"].items():
        _u = float(_s.get("until") or 0)
        _det = str(_s.get("detail") or "").lower()
        _hard = any(k in _det for k in ("logged_out", "captcha", "needs_human_verification", "token_revoked", "deactivated", "unsupported", "restricted_403"))
        if _s.get("state") == "quota" and 0 < _u <= now and not _hard:
            _s["state"] = "ok"
            _s["until"] = 0
    return st


def base_app(app: str) -> str:
    """Strip machine suffix from app name so multi-host instances share bindings.
    e.g. 'gemini-web1-leishen' -> 'gemini-web1'
    """
    return re.sub(r"-(leishen|leisheng|think16|gamepc|apple)$", "", app)


def bound(c, app) -> list[str]:
    v = c["bindings"].get(app) or c["bindings"].get(base_app(app))
    return [] if not v else [v] if isinstance(v, str) else list(v)


def owners(c, st, acct) -> set:
    o = {base_app(a) for a in c["bindings"] if acct in bound(c, a)}
    o |= {base_app(a) for a, n in st["assignments"].items() if n == acct}
    return o


def usable(c, st, name, now) -> bool:
    a = next((x for x in c["accounts"] if x["name"] == name), None)
    if not a or not a.get("enabled", True):
        return False
    return st["accounts"].get(name, {}).get("until", 0) <= now


def candidates(app, c=None, st=None, now=None) -> list[str]:
    c = c or load_config(); st = st or read_status(); now = now or time.time()
    out = []
    bapp = base_app(app)
    def ok_for(n):
        others = owners(c, st, n) - {bapp}
        return n not in out and usable(c, st, n, now) and (not others or n in c["shared"])
    for n in bound(c, app):
        if ok_for(n): out.append(n)
    cur = st["assignments"].get(app) or st["assignments"].get(bapp)
    if cur and ok_for(cur): out.append(cur)
    for a in c["accounts"]:
        if ok_for(a["name"]): out.append(a["name"])
    return out


def switch_states(c=None) -> set[str]:
    c = c or load_config()
    raw = c.get("switch_states") or list(DEFAULT_SWITCH_STATES)
    return {str(x) for x in raw}


def switch_worthy(state: str, c=None) -> bool:
    """True only when a Slack thread must leave its bound account (quota / ban)."""
    return (state or "") in switch_states(c)


def warm_slot_count(c=None) -> int:
    c = c or load_config()
    try:
        n = int(c.get("warm_slots", DEFAULT_WARM_SLOTS))
    except (TypeError, ValueError):
        n = DEFAULT_WARM_SLOTS
    return max(1, min(n, DEFAULT_WARM_SLOTS))


def warm_accounts(app, c=None, st=None, now=None, donut_dir: str | None = None) -> list[str]:
    """Up to warm_slots accounts kept always-on for this bot, prioritizing usable active-driver profiles."""
    c = c or load_config(); st = st or read_status(); now = now or time.time()
    n = warm_slot_count(c)
    prefer = [x for x in (c.get("prefer_accounts") or []) if isinstance(x, str)]
    b_mode = (os.environ.get("GEMINIWEB_BROWSER") or "playwright").strip().lower()
    use_donut = (donut_dir is not None) or (b_mode not in {"patchright", "playwright", "profiles", "chrome", "system", "legacy"})
    donut_base = donut_dir or os.path.join(DIR, "geminiweb_donut_profiles")
    prof_base = os.environ.get("GEMINIWEB_PROFILES_DIR") or os.path.join(DIR, "profiles")
    ranked, seen = [], set()
    idx = 0
    bound_list = bound(c, app)
    pool_src = [x for x in (prefer + bound_list) if x in set(bound_list)] if (c.get("warm_bound_only") and bound_list) else (prefer + bound_list + [a["name"] for a in c["accounts"]])
    for name in pool_src:
        if name in seen:
            continue
        a = account(c, name)
        if not a or not a.get("enabled", True):
            continue
        seen.add(name)
        is_usable = usable(c, st, name, now)
        if use_donut:
            has_prof = os.path.isdir(os.path.join(donut_base, name, "profile"))
        else:
            pdir = os.path.join(prof_base, name)
            has_prof = os.path.isfile(os.path.join(pdir, "Default", "Cookies")) or os.path.isfile(os.path.join(pdir, "Cookies"))
        tier_rank = (0 if is_usable else 2) + (0 if has_prof else 1)
        ranked.append((tier_rank, idx, name))
        idx += 1
    ranked.sort(key=lambda item: (item[0], item[1]))
    return [name for _tr, _i, name in ranked[:n]]


def log_error(app, name, state, detail="", thread_key="", extra=None):
    """Append every non-ok outcome for pool-manager teaching / triage. Never raises."""
    try:
        os.makedirs(os.path.dirname(ERROR_LOG), exist_ok=True)
        rec = {
            "t": round(time.time(), 3),
            "app": app,
            "acct": name,
            "state": state,
            "detail": (detail or "")[:500],
            "thread": thread_key or "",
            "switch_worthy": switch_worthy(state),
        }
        if extra:
            rec["extra"] = extra
        with open(ERROR_LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError:
        pass


def record(app, name, state, detail="", c=None, now=None, path=None, turn=False, thread_key=""):
    """Feed back a page state for account `name` used by `app` (turn=True: one answered Slack turn)."""
    c = c or load_config(); now = now or time.time()
    if state and state != "ok":
        log_error(app, name, state, detail=detail, thread_key=thread_key)
    with _locked(path) as st:
        s = st["accounts"].setdefault(name, {})
        if state == "ok":
            s.update(state="ok", until=0, last_ok=now, detail="")
            if turn:
                s["turns"] = _recent(s.get("turns"), now - 86400 * 2) + [now]
            if name not in bound(c, app):
                st["assignments"][app] = name          # persist the stand-in / auto assignment
            elif st["assignments"].get(app) and st["assignments"][app] != name:
                st["assignments"].pop(app, None)       # bound account healthy again: release stand-in
        elif state in BAD:
            verdict = BAD[state]
            if state == "unsupported":
                mins = c.get("unsupported_cooldown_min", 3)
            elif verdict == "quota":
                mins = c.get("quota_cooldown_min", 180)
            else:
                mins = c.get("invalid_cooldown_min", 360)
            s.update(state=verdict, until=now + mins * 60, last_error=now, detail=(state + " " + detail).strip()[:200])
            if verdict == "quota":
                s["quota_hits"] = _recent(s.get("quota_hits"), now - 86400) + [now]
            if st["assignments"].get(app) == name:
                st["assignments"].pop(app, None)
        else:
            if state in ("timeout", "partial"):
                s["hangs"] = _recent(s.get("hangs"), now - 6 * 3600) + [now]
            s.update(last_error=now, detail=("transient " + state + " " + detail).strip()[:200])
        st["table"] = rows(c, st, now); st["table_at"] = now


def pick_for_thread(app, thread_acct=None, c=None, st=None, now=None, exclude_emails=None) -> list[str]:
    """Thread→account sticky policy (2026-11-11):
    - Always operate inside warm_slots (default 4) Donut accounts.
    - If the thread already has an account and it is usable → only that account.
    - New threads / rebound threads → least-loaded warm account.
    - Never expand beyond warm_slots just because Slack has >4 threads.
    """
    c = c or load_config(); st = st or read_status(); now = now or time.time()
    warm = warm_accounts(app, c, st, now)
    if not warm:
        return pick(app, thread_acct, c, st, now, exclude_emails=exclude_emails)
    if thread_acct and thread_acct in warm and usable(c, st, thread_acct, now):
        return [thread_acct]
    # Rebind or first assign: least-loaded usable warm slot (still sticky thereafter).
    usable_warm = [n for n in warm if usable(c, st, n, now)]
    if exclude_emails:
        ban = {e.lower() for e in exclude_emails if e}
        filtered = [n for n in usable_warm if live_email(n, c) not in ban or n == thread_acct]
        if filtered:
            usable_warm = filtered
    if not usable_warm:
        # Fallback: if all warm accounts are in cooldown or claimed,
        # never return empty and drop user requests. Fallback to thread_acct or all warm slots.
        usable_warm = [thread_acct] if (thread_acct and thread_acct in warm) else list(warm)
    order = {n: i for i, n in enumerate(warm)}
    usable_warm.sort(key=lambda n: (load_score(st, n, now), order.get(n, 99)))
    return usable_warm


LOAD_HOURS = 5          # balance window: turns in the last N hours
PENALTY_QUOTA = 6       # one quota hit (24 h) weighs like 6 turns
PENALTY_HANG = 3        # one timeout (6 h) weighs like 3 turns


def _recent(lst, since):
    return [t for t in (lst or []) if t >= since]


def load_score(st, name, now) -> float:
    s = st["accounts"].get(name, {})
    return (len(_recent(s.get("turns"), now - LOAD_HOURS * 3600))
            + PENALTY_QUOTA * len(_recent(s.get("quota_hits"), now - 86400))
            + PENALTY_HANG * len(_recent(s.get("hangs"), now - 6 * 3600)))


def pick(app, thread_acct=None, c=None, st=None, now=None, exclude_emails=None) -> list[str]:
    """Accounts to try for one turn of `app`, best first.
    balance (default): the thread's own account first while it is usable (its Gemini conversation lives
    there); otherwise healthy candidates by load score (least loaded), config order breaking ties.
    sticky: candidates() order (bound account, stand-in, then pool order).
    prefer_accounts: healthy pinned accounts are tried first (before load-balance), for latency."""
    c = c or load_config(); st = st or read_status(); now = now or time.time()
    base = candidates(app, c, st, now)
    if c.get("strategy", "balance") != "sticky":
        order = {a["name"]: i for i, a in enumerate(c["accounts"])}
        never_bad = lambda n: 0 if st["accounts"].get(n, {}).get("state") not in ("quota", "invalid") else 1
        base = sorted(base, key=lambda n: (never_bad(n), load_score(st, n, now), order.get(n, 99)))
    prefer = [n for n in (c.get("prefer_accounts") or []) if n in base]
    if prefer:
        # Pin preferred accounts that are currently usable. Stale state=invalid/quota with
        # until already expired must NOT block prefer (repro 2026-10-28: acct7 warm but never first).
        healthy_pref = [n for n in prefer if usable(c, st, n, now)]
        if healthy_pref:
            base = healthy_pref + [n for n in base if n not in healthy_pref]
    if thread_acct in base:
        base = [thread_acct] + [n for n in base if n != thread_acct]
    # Drop accounts whose live Google email is already claimed by another Slack thread,
    # unless this thread is already sticky on that account (thread_acct).
    if exclude_emails:
        ban = {e.lower() for e in exclude_emails if e}
        if ban:
            kept = []
            for n in base:
                if n == thread_acct:
                    kept.append(n)
                    continue
                if live_email(n, c) in ban:
                    continue
                kept.append(n)
            if kept:
                base = kept
    return base


def account(c, name):
    return next((a for a in c["accounts"] if a["name"] == name), None)


def next_name(c=None) -> str:
    names = {a["name"] for a in (c or load_config())["accounts"]}
    i = 1
    while f"acct{i}" in names or os.path.exists(os.path.join(DIR, "profiles", f"acct{i}")):
        i += 1
    return f"acct{i}"


def email_file(name) -> str:
    return os.path.join(DIR, "profiles", name + ".email")


def email(name, c=None) -> str:
    a = account(c or load_config(), name) or {}
    if a.get("email"):
        return a["email"]
    try:
        return open(email_file(name)).read().strip()
    except OSError:
        return ""


def live_email(name, c=None) -> str:
    """Google identity actually logged into profiles/<name> (email_file), not the possibly-stale
    config.json label. Config can say rachel@… while the Chrome profile is saa@… — stickiness
    and cross-thread isolation must key on the live identity."""
    try:
        e = open(email_file(name)).read().strip()
        if e:
            return e.lower()
    except OSError:
        pass
    return (email(name, c) or "").lower()


def emails_claimed_by_threads(app, exclude_key=None, threads=None, max_age_s=1800) -> dict:
    """Map live_email -> thread key for *recent* threads of this app that stick an acct+url.
    Prevents a new Slack thread from picking a geminiweb acct that is the same Google user
    as another active thread (root cause of E/F sharing conv 840756).
    Older threads (default >6h) are ignored so historical smoke tests do not starve the pool."""
    out = {}
    prefix = f"{app}:"
    now = time.time()
    for k, info in (threads or {}).items():
        if not isinstance(info, dict) or not k.startswith(prefix):
            continue
        if exclude_key and k == exclude_key:
            continue
        acct = info.get("acct")
        if not acct or not info.get("url"):
            continue
        at = info.get("at") or 0
        try:
            at = float(at)
        except (TypeError, ValueError):
            at = 0
        if at and now - at > max_age_s:
            continue
        em = live_email(acct)
        if em and em not in out:
            out[em] = k
    return out


def refresh_table(c=None, path=None):
    c = c or load_config()
    with _locked(path) as st:
        st["table"] = rows(c, st); st["table_at"] = time.time()


def app_settings(app, c=None) -> dict:
    c = c or load_config()
    d = {"model": "Gemini 4", "strength": "medium"}
    d.update(c["apps"].get(app) or {})
    return d


def fmt(ts) -> str:
    return datetime.fromtimestamp(ts, TZ).strftime("%m-%d %H:%M") if ts else "-"


def rows(c=None, st=None, now=None) -> list[dict]:
    c = c or load_config(); st = st or read_status(); now = now or time.time()
    out = []
    for a in c["accounts"]:
        n = a["name"]; s = st["accounts"].get(n, {})
        apps = sorted(owners(c, st, n))
        if not a.get("enabled", True):
            state = "⚪ 停用"
        elif s.get("until", 0) > now:
            state = ("🔴 额度用尽" if s.get("state") == "quota" else "🔴 需登录") + f" 至 {fmt(s['until'])}"
        elif s.get("state") in ("quota", "invalid"):
            state = "🟡 待重试"
        elif s.get("last_ok"):
            state = "🟢 正常"
        else:
            state = "⚪ 未使用"
        midnight = datetime.fromtimestamp(now, TZ).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        out.append({"account": n, "email": a.get("email") or email(n, c) or "-",
                    "today": len(_recent(s.get("turns"), midnight)), "score": round(load_score(st, n, now), 1),
                    "app_list": ",".join(apps) + (" (共享)" if n in c["shared"] else ""), "state": state,
                    "last_ok": fmt(s.get("last_ok")), "last_error": fmt(s.get("last_error")),
                    "detail": s.get("detail", ""), "apps": a.get("email") or email(n, c) or "-",
                    "profile": os.path.isdir(os.path.join(DIR, "profiles", n))})
    return out
