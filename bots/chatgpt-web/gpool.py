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
state/accounts-status.json: {"accounts": {name: {state, until, last_ok, last_error, detail, turns, quota_hits}},
                             "assignments": {app: acct}, "table": [key-free rows for the canvas]}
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
TZ = timezone(timedelta(hours=8))
NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,30}$")
RESERVED = {"accounts", "bindings", "shared", "apps", "files", "quota_cooldown_min", "invalid_cooldown_min",
            "strategy", "prefer_accounts", "warm_slots", "switch_states"}
BAD = {"quota": "quota", "logged_out": "invalid", "captcha": "invalid", "unsupported": "invalid", "cf_wall": "cf_wall"}
ERROR_LOG = os.path.join(DIR, "state", "pool_errors.jsonl")
DEFAULT_SWITCH_STATES = ("quota", "logged_out", "captcha", "unsupported", "cf_wall")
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


def switch_states(c=None) -> set:
    c = c or load_config()
    raw = c.get("switch_states") or list(DEFAULT_SWITCH_STATES)
    return {str(x) for x in raw}


def switch_worthy(state: str, c=None) -> bool:
    return (state or "") in switch_states(c)


def warm_slot_count(c=None) -> int:
    c = c or load_config()
    try:
        n = int(c.get("warm_slots", DEFAULT_WARM_SLOTS))
    except (TypeError, ValueError):
        n = DEFAULT_WARM_SLOTS
    return max(1, min(n, DEFAULT_WARM_SLOTS))


def warm_accounts(app, c=None, st=None, now=None) -> list:
    c = c or load_config(); st = st or read_status(); now = now or time.time()
    n = warm_slot_count(c)
    prefer = [x for x in (c.get("prefer_accounts") or []) if isinstance(x, str)]
    ordered, seen = [], set()
    pool_order = prefer + bound(c, app) + [a["name"] for a in c["accounts"]]
    # Prefer currently healthy/usable accounts so cooled-down accounts do not hog warm slots.
    for pass_usable in (True, False):
        for name in pool_order:
            if name in seen:
                continue
            a = account(c, name)
            if not a or not a.get("enabled", True):
                continue
            if pass_usable and not usable(c, st, name, now):
                continue
            has_prof = (
                os.path.isdir(os.path.join(DIR, "profiles", name))
                or os.path.isdir(os.path.join(DIR, "chatgptweb_donut_profiles", name, "profile"))
            )
            if not has_prof and len(ordered) >= n:
                continue
            seen.add(name); ordered.append(name)
            if len(ordered) >= n:
                return ordered[:n]
    return ordered[:n]


def log_error(app, name, state, detail="", thread_key="", extra=None):
    try:
        os.makedirs(os.path.dirname(ERROR_LOG), exist_ok=True)
        rec = {"t": round(time.time(), 3), "app": app, "acct": name, "state": state,
               "detail": (detail or "")[:500], "thread": thread_key or "",
               "switch_worthy": switch_worthy(state)}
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
            if verdict == "quota":
                mins = c.get("quota_cooldown_min", 180)
            elif verdict == "cf_wall":
                mins = c.get("cf_cooldown_min", 5)
            else:
                mins = c.get("invalid_cooldown_min", 360)
            s.update(state=verdict, until=now + mins * 60, last_error=now, detail=(state + " " + detail).strip()[:200])
            if verdict == "quota":
                s["quota_hits"] = _recent(s.get("quota_hits"), now - 86400) + [now]
            if st["assignments"].get(app) == name:
                st["assignments"].pop(app, None)
        else:
            if state in ("timeout", "partial", "not_ready"):
                s["hangs"] = _recent(s.get("hangs"), now - 6 * 3600) + [now]
            s.update(last_error=now, detail=("transient " + state + " " + detail).strip()[:200])
        st["table"] = rows(c, st, now); st["table_at"] = now


LOAD_HOURS = 5          # balance window: turns in the last N hours
PENALTY_QUOTA = 6       # one quota hit (24 h) weighs like 6 turns
PENALTY_HANG = 8        # one timeout (6 h) weighs like 8 turns (was 3; cold failover prefer known-good)
# 账号档位：付钱号能用到更强的模型（管理员 2026-11-02「必须用最高级的模型」）→ 选号时优先
PLAN_RANK = {"pro": 0, "team": 0, "business": 0, "plus": 1, "": 2, "free": 3}


def record_plan(name, plan, path=None):
    """记下账号档位（free/plus/pro/team），供选号时优先用能上强模型的号。"""
    plan = (plan or "").strip().lower()
    if not (name and plan):
        return
    try:
        with _locked(path) as st:
            st["accounts"].setdefault(name, {})["plan"] = plan
    except Exception:
        pass


def _recent(lst, since):
    return [t for t in (lst or []) if t >= since]


def load_score(st, name, now) -> float:
    s = st["accounts"].get(name, {})
    return (len(_recent(s.get("turns"), now - LOAD_HOURS * 3600))
            + PENALTY_QUOTA * len(_recent(s.get("quota_hits"), now - 86400))
            + PENALTY_HANG * len(_recent(s.get("hangs"), now - 6 * 3600)))


def pick(app, thread_acct=None, c=None, st=None, now=None) -> list[str]:
    """Accounts to try for one turn of `app`, best first.
    balance (default): the thread's own account first while it is usable (its Gemini conversation lives
    there); otherwise healthy candidates by load score (least loaded), config order breaking ties.
    sticky: candidates() order (bound account, stand-in, then pool order)."""
    c = c or load_config(); st = st or read_status(); now = now or time.time()
    base = candidates(app, c, st, now)
    if c.get("strategy", "balance") != "sticky":
        order = {a["name"]: i for i, a in enumerate(c["accounts"])}
        never_bad = lambda n: 0 if st["accounts"].get(n, {}).get("state") not in ("quota", "invalid") else 1
        plan_rank = lambda n: PLAN_RANK.get((st["accounts"].get(n, {}).get("plan") or "").lower(), 2)
        base = sorted(base, key=lambda n: (never_bad(n), plan_rank(n), load_score(st, n, now), order.get(n, 99)))
    if thread_acct in base:
        base = [thread_acct] + [n for n in base if n != thread_acct]
    return base


RR_CURSOR = os.path.join(DIR, "state", "rr-cursor.json")


def _next_rr_order(pool: list[str], app: str, advance: bool = True, cursor_path: str | None = None) -> list[str]:
    """Atomically rotate through ALL healthy candidates for brand-new Slack threads."""
    if len(pool) <= 1:
        return list(pool)
    p = cursor_path or RR_CURSOR
    bapp = base_app(app)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p + ".lock", "w") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            data = json.load(open(p))
            if not isinstance(data, dict):
                data = {}
        except (FileNotFoundError, ValueError):
            data = {}
        rec = data.get(bapp) if isinstance(data.get(bapp), dict) else {}
        last_acct = rec.get("last_acct")
        if last_acct in pool:
            start = (pool.index(last_acct) + 1) % len(pool)
        else:
            last_idx = rec.get("idx")
            try:
                start = (int(last_idx) + 1) % len(pool) if last_idx is not None else 0
            except (TypeError, ValueError):
                start = 0
        rotated = pool[start:] + pool[:start]
        if advance:
            data[bapp] = {"last_acct": rotated[0], "idx": start, "at": time.time()}
            with open(p + ".tmp", "w") as f:
                json.dump(data, f, ensure_ascii=False, indent=1)
            os.replace(p + ".tmp", p)
        return rotated


def pick_for_thread(app, thread_acct=None, c=None, st=None, now=None, advance_rr: bool = True) -> list:
    """Thread->account strategy:
    - Existing thread (thread_acct set & usable): strictly sticky to thread_acct, with healthy
      pool backups appended for failover only if thread_acct hits quota/ban mid-turn.
    - Brand-new thread (no usable thread_acct): strict round-robin across ALL healthy enabled
      candidates in config.json (not restricted to the 4 warm slots), rotating on every new thread.
    """
    c = c or load_config(); st = st or read_status(); now = now or time.time()
    all_cands = candidates(app, c, st, now)
    if thread_acct and usable(c, st, thread_acct, now):
        rest = [n for n in all_cands if n != thread_acct]
        return [thread_acct] + rest
    if not all_cands:
        return []
    return _next_rr_order(all_cands, app, advance=advance_rr)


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
                    "profile": (os.path.isdir(os.path.join(DIR, "chatgptweb_donut_profiles", n, "profile")) or os.path.isdir(os.path.join(DIR, "profiles", n)))})
    return out
