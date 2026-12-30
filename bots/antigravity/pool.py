"""Antigravity (agy) account pool for the scheme1 agy bot.

How agy authenticates: the agy CLI stores its OAuth token in the OS keyring (Secret Service
item service=gemini, username=antigravity) when a D-Bus session bus exists, otherwise in a
file under $HOME/.gemini/. The keyring slot is global, so the keyring can hold ONE account.
Isolation: every extra account runs agy with HOME=agy/homes/<acct> and NO D-Bus session bus,
which makes agy use file token storage inside that HOME (conversations live there too).
The account in mode "system" (acct1, the original login) keeps the real HOME + keyring.

config.json: {"accounts": [{"name": "acct1", "enabled": true, "mode": "system", "note": "",
                            "cooldown_min": 300}], "quota_cooldown_min": 300, "invalid_cooldown_min": 360}
state/accounts-status.json: {"accounts": {name: {state, until, last_ok, last_error, detail}},
                             "current": name, "table": [...key-free rows for the canvas]}
"""
from __future__ import annotations
import json
from pathlib import Path

import fcntl, json, os, re, time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

DIR = os.path.dirname(os.path.realpath(__file__))
_cur = DIR
while _cur and _cur != os.path.dirname(_cur):
    if os.path.isdir(os.path.join(_cur, "runtime")) and os.path.isdir(os.path.join(_cur, "bots")):
        break
    _cur = os.path.dirname(_cur)
ROOT_DIR = _cur if (os.path.isdir(os.path.join(_cur, "runtime"))) else "/home/ubuntu/ai-group-chat"
BUSY_DIR = os.path.join(ROOT_DIR, "runtime", "state", "busy")

CONFIG = os.path.join(DIR, "config.json")
STATUS = os.path.join(DIR, "state", "accounts-status.json")

LEASES = os.path.join(DIR, "state", "account-leases.json")
# 管理员：一线程一号；占用中的号不可被其它线程抢；回合结束必须释放。
# 保护上限：15分钟（心跳持续刷新；进程死亡秒级自动回收）。
LEASE_STALE_SEC = 180
MAX_CONCURRENT_PER_ACCOUNT = int(os.environ.get("AGY_MAX_CONCURRENT_PER_ACCOUNT", "5"))


def _read_leases() -> dict:
    try:
        with open(LEASES, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {"leases": {}}
    except (OSError, ValueError):
        return {"leases": {}}


def _write_leases(data: dict) -> None:
    os.makedirs(os.path.dirname(LEASES), exist_ok=True)
    tmp = LEASES + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, LEASES)


def _leases_locked():
    """Exclusive lock around lease file."""
    import fcntl
    from contextlib import contextmanager

    @contextmanager
    def _cm():
        os.makedirs(os.path.dirname(LEASES), exist_ok=True)
        with open(LEASES + ".lock", "a+") as lk:
            fcntl.flock(lk, fcntl.LOCK_EX)
            try:
                data = _read_leases()
                yield data
                _write_leases(data)
            finally:
                fcntl.flock(lk, fcntl.LOCK_UN)
    return _cm()


def _thread_matches(t1: str, t2: str) -> bool:
    if not t1 or not t2:
        return True
    if t1 == t2:
        return True
    ts1 = t1.split(":")[-1] if ":" in t1 else t1
    ts2 = t2.split(":")[-1] if ":" in t2 else t2
    return ts1 == ts2


def _is_lease_alive(rec: dict, now: float) -> bool:
    """Return True only if the lease holder process/thread is actively alive."""
    if not isinstance(rec, dict):
        return False
    at = float(rec.get("at") or 0)
    if not at or (now - at > LEASE_STALE_SEC):
        return False

    holders = rec.get("holders")
    threads = rec.get("threads") if isinstance(rec.get("threads"), list) else ([str(rec.get("thread") or "")] if rec.get("thread") else [])

    if isinstance(holders, dict):
        alive_holders = {}
        for th, hinfo in list(holders.items()):
            h_at = float(hinfo.get("at") or 0) if isinstance(hinfo, dict) else at
            if (now - h_at) <= LEASE_STALE_SEC:
                alive_holders[th] = hinfo
        rec["holders"] = alive_holders
        threads = [t for t in threads if t in alive_holders]
        rec["threads"] = threads
        rec["thread"] = threads[0] if threads else ""
        if not threads:
            return False

    th = str(rec.get("thread") or "")
    ts = th.split(":")[-1] if ":" in th else th
    if os.path.isdir(BUSY_DIR) and ts:
        found_busy = False
        any_alive = False
        try:
            for bf in os.listdir(BUSY_DIR):
                if ts in bf and bf.endswith(".json"):
                    found_busy = True
                    try:
                        with open(os.path.join(BUSY_DIR, bf), encoding="utf-8") as fp:
                            bdata = json.load(fp)
                        bpid = bdata.get("pid")
                        if bpid:
                            os.kill(int(bpid), 0)
                            any_alive = True
                            break
                        cpgid = bdata.get("cli_pgid")
                        if cpgid:
                            os.kill(int(cpgid), 0)
                            any_alive = True
                            break
                    except Exception:
                        pass
        except OSError:
            pass
        if found_busy:
            return any_alive

    return bool(threads)


def occupied_accounts(except_thread: str | None = None, now: float | None = None) -> dict[str, str]:
    """acct -> thread holding it. Dead or stale leases auto-drop.
    Only returns an account if its concurrent capacity is full."""
    import time as _t
    now = now or _t.time()
    out = {}
    with _leases_locked() as data:
        leases = data.setdefault("leases", {})
        for acct, rec in list(leases.items()):
            if not _is_lease_alive(rec, now):
                leases.pop(acct, None)
                continue
            holders = rec.get("threads") if isinstance(rec.get("threads"), list) else ([str(rec.get("thread") or "")] if rec.get("thread") else [])
            active_holders = [h for h in holders if h and not (except_thread and _thread_matches(h, except_thread))]
            if len(active_holders) >= MAX_CONCURRENT_PER_ACCOUNT:
                out[acct] = active_holders[0]
    return out


def acquire_lease(name: str, thread: str, now: float | None = None, pid: int | None = None, allow_overflow: bool = True) -> tuple[bool, str]:
    """Occupy account for this Slack thread. Allows up to MAX_CONCURRENT_PER_ACCOUNT threads,
    with elastic overflow sharing to ensure healthy accounts never block the user."""
    import time as _t
    now = now or _t.time()
    pid = pid or os.getpid()
    name = str(name or "")
    thread = str(thread or "")
    if not name or not thread:
        return False, "missing-name-or-thread"
    with _leases_locked() as data:
        leases = data.setdefault("leases", {})
        # drop dead or stale leases
        for acct, rec in list(leases.items()):
            if not _is_lease_alive(rec, now):
                leases.pop(acct, None)
        cur = leases.get(name)
        if isinstance(cur, dict):
            holders = cur.get("threads") if isinstance(cur.get("threads"), list) else ([str(cur.get("thread") or "")] if cur.get("thread") else [])
            holders = [h for h in holders if h]
            holder_map = cur.get("holders") if isinstance(cur.get("holders"), dict) else {}
            if not any(_thread_matches(h, thread) for h in holders):
                if len(holders) >= MAX_CONCURRENT_PER_ACCOUNT and not allow_overflow:
                    return False, f"occupied-by:{holders[0]}"
                holders.append(thread)
            holder_map[thread] = {"at": now, "pid": pid}
            cur["thread"] = holders[0]
            cur["threads"] = holders
            cur["holders"] = holder_map
            cur["at"] = now
            cur["pid"] = pid
            leases[name] = cur
        else:
            leases[name] = {
                "thread": thread,
                "threads": [thread],
                "holders": {thread: {"at": now, "pid": pid}},
                "at": now,
                "pid": pid,
            }
        switch_event("lease-acquire", name, thread=thread)
    return True, "ok"


def release_lease(name: str, thread: str) -> None:
    """Release only if this thread holds the lease."""
    name = str(name or "")
    thread = str(thread or "")
    if not name:
        return
    with _leases_locked() as data:
        leases = data.setdefault("leases", {})
        cur = leases.get(name)
        if isinstance(cur, dict):
            holders = cur.get("threads") if isinstance(cur.get("threads"), list) else ([str(cur.get("thread") or "")] if cur.get("thread") else [])
            holder_map = cur.get("holders") if isinstance(cur.get("holders"), dict) else {}
            new_holders = [h for h in holders if not _thread_matches(h, thread)]
            for h in list(holder_map.keys()):
                if _thread_matches(h, thread):
                    holder_map.pop(h, None)
            if new_holders:
                cur["thread"] = new_holders[0]
                cur["threads"] = new_holders
                cur["holders"] = holder_map
            else:
                leases.pop(name, None)
            switch_event("lease-release", name, thread=thread)


def refresh_lease(name: str, thread: str) -> None:
    import time as _t
    now = _t.time()
    with _leases_locked() as data:
        leases = data.setdefault("leases", {})
        cur = leases.get(name)
        if isinstance(cur, dict):
            holder_map = cur.setdefault("holders", {})
            for h in list(cur.get("threads") or []):
                if _thread_matches(h, thread):
                    holder_map[h] = {"at": now, "pid": os.getpid()}
            cur["at"] = now

STATUS_ECS = os.path.join(DIR, "state", "ecs-status.json")
MISREPORT_AUDIT = os.path.join(DIR, "state", "keepalive", "status_misreport_audit.log")
HOMES = os.path.join(DIR, "homes")
_ECS_STATUS_CACHE: dict = {"ts": 0.0, "data": None, "err": ""}
_ECS_STATUS_CACHE_TTL = 60.0
REAL_HOME = os.environ.get("BOTS_REAL_HOME", "/home/ubuntu")
TZ = timezone(timedelta(hours=8))
NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,30}$")
# Hard RT death confirmed by Google / ECS keepalive — never clear on soft ECS illusion.
CONFIRMED_AUTH_RE = re.compile(
    r"refresh_token_invalidated|invalid_grant|token (?:has been )?revoked|account_deactivated",
    re.I,
)

# Permanent account/plan blocks (never recoverable by OAuth refresh or egress switching).
TOS_RE = re.compile(
    r"tos_violation|violation of terms of service|disabled in this account for violation|"
    r"this service has been disabled in this account",
    re.I,
)
SUBSCRIPTION_RE = re.compile(
    r"subscription_required|valid license of this product",
    re.I,
)

# Only explicit model/account allowance errors, never generic exhausted/capacity.
QUOTA_RE = re.compile(
    r"individual quota reached|baseline model quota reached|"
    r"third-party quota reached|switch to gemini models|"
    r"your AI credits balance is too low to continue|"
    r"out of (?:ai )?credits|insufficient (?:ai )?credits|"
    r"(?:daily|monthly|per[- ]day|per[- ]account) (?:usage )?quota (?:exceeded|exhausted)|"
    r"(?:you have |you've )?exhausted your (?:model |account |daily )?quota|"
    r"quota (?:exceeded|exhausted)[^\n]{0,80}resets? in",
    re.I)
RATE_RE = re.compile(r"\b429\b|too many requests|rate.?limit", re.I)
AUTH_RE = re.compile(
    r"authentication required|authentication failed|not logged in|You are not logged into|"
    r"invalid_grant|token (?:has been )?(?:expired|revoked)|unauthenticated|\b401\b|permission_denied",
    re.I)


def permanent_block_reason(text: str) -> str:
    """Return 'tos_violation' or 'subscription_required' for permanent/plan blocks, else ''."""
    t = str(text or "")
    if TOS_RE.search(t):
        return "tos_violation"
    if SUBSCRIPTION_RE.search(t):
        return "subscription_required"
    return ""


def verdict(text: str) -> str:
    """'quota' | 'rate' | 'invalid' | '' for an agy error text (never applied to a real reply)."""
    t = str(text or "")
    # Explicit quota messages can include HTTP 429; check QUOTA_RE before RATE_RE.
    if permanent_block_reason(t):
        return "invalid"
    # agy wraps oauth EOF/network flakes as "authentication failed or timed out" (often plus
    # "authentication required"). That must NOT burn invalid_cooldown_min (6h) or hang failover
    # finds an empty pool. Hard auth failures still count as invalid.
    if re.search(r"authentication failed or timed out", t, re.I):
        if re.search(r"unauthenticated|\b401\b|invalid_grant|token (?:has been )?(?:expired|revoked)", t, re.I):
            return "invalid"
        return ""
    if QUOTA_RE.search(t):
        return "quota"
    if AUTH_RE.search(t):
        return "invalid"
    if re.search(r"no (?:remaining )?capacity|\b503\b|\bUNAVAILABLE\b", t, re.I):
        return ""
    if RATE_RE.search(t):
        return "rate"
    return ""


RESET_RE = re.compile(r"resets? in\s+((?:\d+\s*[dhms]\s*)+)", re.I)


def reset_seconds(text: str):
    """'Resets in 1h10m26s' (agy's real quota message) -> seconds, else None."""
    m = RESET_RE.search(str(text or ""))
    if not m:
        return None
    mult = {"d": 86400, "h": 3600, "m": 60, "s": 1}
    return sum(int(n) * mult[u.lower()] for n, u in re.findall(r"(\d+)\s*([dhms])", m.group(1), re.I))


def load_config(path=None) -> dict:
    try:
        c = json.load(open(path or CONFIG))
    except (FileNotFoundError, ValueError):
        c = {}
    c.setdefault("accounts", [])
    if not c["accounts"]:
        c["accounts"].append({"name": "acct1", "enabled": True, "mode": "system", "note": "原登录账号(keyring)"})
    return c


def save_config(c: dict, path=None):
    p = path or CONFIG
    with open(p + ".tmp", "w") as f:
        json.dump(c, f, ensure_ascii=False, indent=1); f.write("\n")
    os.replace(p + ".tmp", p)


@contextmanager
def locked(path=None):
    p = path or STATUS
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p + ".lock", "w") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            st = json.load(open(p))
        except (FileNotFoundError, ValueError):
            st = {}
        st.setdefault("accounts", {})
        yield st
        with open(p + ".tmp", "w") as f:
            json.dump(st, f, ensure_ascii=False, indent=1)
        os.replace(p + ".tmp", p)


def read_status(path=None) -> dict:
    try:
        st = json.load(open(path or STATUS))
    except (FileNotFoundError, ValueError):
        st = {}
    st.setdefault("accounts", {})
    # Soft-heal (2026-11-16): expired ticket/quota/sync must not keep stale labels.
    # invalid is NOT soft-healed here — status()/reconcile vs ECS decides.
    now = time.time()
    for _n, _s in (st.get("accounts") or {}).items():
        if not isinstance(_s, dict):
            continue
        stt = str(_s.get("state") or "")
        if stt in ("ticket", "quota", "sync") and float(_s.get("until") or 0) <= now:
            _s["state"] = "ok"
            _s["until"] = 0
            _s["detail"] = ""
    return st


def account(c, name):
    return next((a for a in c["accounts"] if a["name"] == name), None)


def usable(c, st, name, now) -> bool:
    a = account(c, name)
    if not a or not a.get("enabled", True):
        return False
    return st["accounts"].get(name, {}).get("until", 0) <= now


def candidates(c=None, st=None, now=None) -> list[str]:
    """Current account first (sticky), then config order."""
    c = c or load_config(); st = st or read_status(); now = now or time.time()
    order = ([st["current"]] if st.get("current") else []) + [a["name"] for a in c["accounts"]]
    out = []
    for n in order:
        if n not in out and usable(c, st, n, now):
            out.append(n)
    return out


LOAD_HOURS = 5          # balance window: turns in the last N hours
PENALTY_QUOTA = 6       # one quota hit (24 h) weighs like 6 turns
PENALTY_HANG = 3        # one hung/timed-out turn (6 h) weighs like 3 turns


def _recent(lst, since):
    return [t for t in (lst or []) if t >= since]


def load_score(st, name, now) -> float:
    s = st["accounts"].get(name, {})
    return (len(_recent(s.get("turns"), now - LOAD_HOURS * 3600))
            + PENALTY_QUOTA * len(_recent(s.get("quota_hits"), now - 86400))
            + PENALTY_HANG * len(_recent(s.get("hangs"), now - 6 * 3600)))


def pick(thread=None, c=None, st=None, now=None) -> list[str]:
    """Order of accounts to try for one turn.

    管理员设计（恢复）：
      - 一线程一号：balance 也粘住本线程上次成功的号（健康则优先）
      - 已被其它线程占用的号：不可选（不抢）
      - sticky：显式策略时同样遵守占用
    """
    c = c or load_config(); st = st or read_status(); now = now or time.time()
    busy = occupied_accounts(except_thread=thread, now=now)
    strategy = c.get("strategy", "balance")

    def _free(names):
        return [n for n in names if n not in busy]

    if strategy == "sticky":
        base = _free(candidates(c, st, now))
        own = (st.get("threads") or {}).get(thread) if thread else None
        if own in base:
            base = [own] + [n for n in base if n != own]
        return base

    usable_ = [a["name"] for a in c["accounts"] if usable(c, st, a["name"], now)]
    free_ = [n for n in usable_ if n not in busy]
    cands = free_ if free_ else usable_
    order = {a["name"]: i for i, a in enumerate(c["accounts"])}
    # balance：本线程粘性优先（README），再按负载
    own = (st.get("threads") or {}).get(thread) if thread else None

    def _key(n):
        s = st["accounts"].get(n, {})
        sticky_rank = 0 if (own and n == own) else 1
        is_curr = 0 if (st.get("current") == n) else 1
        is_free = 0 if n in free_ else 1
        last_err = float(s.get("last_error") or 0)
        last_ok = float(s.get("last_ok") or 0)
        has_error = 1 if (last_err > last_ok and (s.get("detail") or s.get("until", 0) > now)) else 0
        prefer = 0 if s.get("state") == "ok" else 1
        return (sticky_rank, has_error, is_curr, is_free, prefer, load_score(st, n, now), order[n])
    return sorted(cands, key=_key)


def home(name, c=None) -> str:
    a = account(c or load_config(), name) or {}
    return REAL_HOME if a.get("mode") == "system" else os.path.join(HOMES, name)


def env_for(name, base: dict, c=None) -> dict:
    env = dict(base)
    a = account(c or load_config(), name) or {}
    if a.get("mode") != "system":
        env["HOME"] = home(name, c)
        # Template restore may have only shipped the token; recreate the symlink farm into the real home.
        if not os.path.lexists(os.path.join(env["HOME"], ".local")):
            try:
                prepare_home(name)
            except OSError:
                pass
        # No session bus -> agy uses file token storage under this HOME instead of the shared keyring slot.
        env.pop("DBUS_SESSION_BUS_ADDRESS", None)
        env.pop("GNOME_KEYRING_CONTROL", None)
        # Without this, agy still finds the session bus at $XDG_RUNTIME_DIR/bus and silently uses
        # acct1's keyring token (that is why the first add attempt "logged in" as acct1).
        run = os.path.join(env["HOME"], ".run")
        os.makedirs(run, mode=0o700, exist_ok=True)
        env["XDG_RUNTIME_DIR"] = run
    return env


SKIP_TOP = {".gemini", ".config", ".dbus", ".pki"}
SKIP_CONFIG = {"antigravity", "Antigravity", "gemini"}


def prepare_home(name, real=None, base=None) -> str:
    """agy/homes/<name>: own .gemini (token, conversations); everything else symlinked to the
    real home so the agent's tools (git, ssh, gh, ~/.local ...) behave as before."""
    real = real or REAL_HOME
    h = os.path.join(base or HOMES, name)
    os.makedirs(os.path.join(h, ".gemini"), exist_ok=True)
    os.makedirs(os.path.join(h, ".config"), exist_ok=True)
    def link(src, dst):
        if not os.path.lexists(dst):
            os.symlink(src, dst)
    for e in os.listdir(real):
        if e in SKIP_TOP or e.startswith(".antigravity"):
            continue
        link(os.path.join(real, e), os.path.join(h, e))
    if os.path.isdir(os.path.join(real, ".config")):
        for e in os.listdir(os.path.join(real, ".config")):
            if e not in SKIP_CONFIG:
                link(os.path.join(real, ".config", e), os.path.join(h, ".config", e))
    for e in ("skills", "GEMINI.md"):
        if os.path.exists(os.path.join(real, ".gemini", e)):
            link(os.path.join(real, ".gemini", e), os.path.join(h, ".gemini", e))
    return h


EMAIL_RE = re.compile(r"authenticated successfully as ([^\s@]+@[^\s]+)")


def detect_email(name, c=None) -> str:
    """Google email agy logged in as, from agy's own cli logs in that account's HOME (no secrets read)."""
    g = os.path.join(home(name, c), ".gemini", "antigravity-cli")
    files = [os.path.join(g, "cli.log")]
    try:
        files += [os.path.join(g, "log", f) for f in os.listdir(os.path.join(g, "log"))]
    except OSError:
        pass
    files = sorted((f for f in files if os.path.isfile(f)), key=os.path.getmtime, reverse=True)
    for f in files[:20]:
        try:
            hits = EMAIL_RE.findall(open(f, errors="replace").read())
        except OSError:
            continue
        if hits:
            return hits[-1].strip(".,;")
    return ""


def email(name, c=None) -> str:
    c = c or load_config()
    a = account(c, name) or {}
    return a.get("email") or detect_email(name, c)


def token_files(name, base=None) -> list:
    """Real (non-symlink) files under homes/<name>/.gemini whose name looks like a stored login."""
    g = os.path.join(base or HOMES, name, ".gemini")
    out = []
    for root, dirs, files in os.walk(g):
        dirs[:] = [d for d in dirs if not os.path.islink(os.path.join(root, d)) and d not in ("conversations", "brain")]
        for f in files:
            if re.search(r"token|cred|oauth|account", f, re.I) and not os.path.islink(os.path.join(root, f)):
                out.append(os.path.join(root, f))
    return out


def next_name(c=None) -> str:
    names = {a["name"] for a in (c or load_config())["accounts"]}
    i = 1
    while f"acct{i}" in names or os.path.lexists(os.path.join(HOMES, f"acct{i}")):
        i += 1
    return f"acct{i}"


def logged_in(name, c=None) -> bool:
    a = account(c or load_config(), name) or {}
    if a.get("mode") == "system":
        return True
    g = os.path.join(HOMES, name, ".gemini")
    try:
        names = os.listdir(g) + os.listdir(os.path.join(g, "antigravity-cli"))
    except OSError:
        return False
    return any(re.search(r"token|cred|oauth", n, re.I) for n in names)


def record(name, state, detail="", c=None, now=None, path=None, set_current=True, thread=None):
    """state: ok | quota | invalid | (anything else = transient note)."""
    c = c or load_config(); now = now or time.time()
    with locked(path) as st:
        s = st["accounts"].setdefault(name, {})
        if state == "ok":
            s.update(state="ok", until=0, last_ok=now, detail="")
            if set_current or not st.get("current"):
                st["current"] = name
            if thread:
                s["turns"] = _recent(s.get("turns"), now - 86400 * 2) + [now]
                # 管理员：balance/sticky 都粘住本线程成功号（占用租约另管并发）
                th = st.setdefault("threads", {})
                th.pop(thread, None); th[thread] = name
                while len(th) > 3000:
                    th.pop(next(iter(th)))
        elif state == "location":
            mins = 30
            s.update(state="location", until=now + mins * 60, last_error=now, detail=("location " + detail).strip()[:200])
            if st.get("current") == name:
                st.pop("current", None)
            _drop_thread_pins(st, name)
        elif state == "rate":
            mins = c.get("rate_cooldown_min", 10)
            s.update(state="rate", until=now + mins * 60, last_error=now, detail=("rate " + detail).strip()[:200])
            if st.get("current") == name:
                st.pop("current", None)
            _drop_thread_pins(st, name)
        elif state in ("ticket", "sync"):
            mins = c.get("sync_cooldown_min", 1) if state == "sync" else c.get("ticket_cooldown_min", 10)
            s.update(state=state, until=now + mins * 60, last_error=now,
                     detail=(state + " " + safe_error(detail)).strip()[:200])
            if st.get("current") == name:
                st.pop("current", None)
            _drop_thread_pins(st, name)
        elif state in ("quota", "invalid"):
            a = account(c, name) or {}
            perm = permanent_block_reason(detail)
            if perm == "tos_violation":
                # Permanently disabled by Google ToS; quarantine cleanly & never let ECS OAuth clear it.
                s.update(
                    state="invalid",
                    until=now + 30 * 86400,
                    last_error=now,
                    marked_dead_reason="tos_violation",
                    detail=("DEAD tos_violation: " + safe_error(detail)).strip()[:200],
                )
            elif perm == "subscription_required":
                s.update(
                    state="invalid",
                    until=now + 7 * 86400,
                    last_error=now,
                    marked_dead_reason="subscription_required",
                    detail=("DEAD subscription_required: " + safe_error(detail)).strip()[:200],
                )
            else:
                mins = (a.get("cooldown_min") or c.get("quota_cooldown_min", 300)) if state == "quota" \
                    else c.get("invalid_cooldown_min", 360)
                secs = reset_seconds(detail) if state == "quota" else None
                if state == "quota":
                    s["quota_hits"] = _recent(s.get("quota_hits"), now - 86400) + [now]
                s.update(state=state, until=now + (secs + 60 if secs else mins * 60), last_error=now, detail=(state + " " + detail).strip()[:200])
            if st.get("current") == name:
                st.pop("current", None)
            _drop_thread_pins(st, name)
        else:
            if state == "hang":
                s["hangs"] = _recent(s.get("hangs"), now - 6 * 3600) + [now]
            s.update(last_error=now, detail=(state + " " + detail).strip()[:200])
        st["table"] = rows(c, st, now)
        st["table_at"] = now
        switch_event("state", name, state=s.get("state"), cooldown_until=s.get("until", 0),
                     detail=safe_error(s.get("detail", "")))
    # HARD 2026-11-12: after local ticket/invalid/sync, reconcile vs ECS — do not keep false reds.
    # Never auto-clear permanent blocks (ToS violation / missing subscription) using OAuth checks.
    if state in ("ticket", "invalid", "sync") and not permanent_block_reason(detail) and not str(detail or "").startswith("DEAD ") and not _on_ecs_authority():
        try:
            reconcile_status_with_ecs(name, caller=f"record.{state}", force=True)
        except Exception as exc:
            print(f"[agy-reconcile] record warn: {exc!r}", flush=True)


def _drop_thread_pins(st: dict, name: str):
    """A cooled account must not stay pinned to any thread."""
    th = st.get("threads") or {}
    for key, acct in list(th.items()):
        if acct == name:
            th.pop(key, None)


def fmt(ts) -> str:
    return datetime.fromtimestamp(ts, TZ).strftime("%m-%d %H:%M") if ts else "-"


def rows(c=None, st=None, now=None) -> list[dict]:
    c = c or load_config(); st = st or read_status(); now = now or time.time()
    out = []
    for a in c["accounts"]:
        n = a["name"]; s = st["accounts"].get(n, {})
        if not a.get("enabled", True):
            state = "⚪ 停用"
        elif s.get("until", 0) > now:
            # DEAD marks (ECS sole-source policy): do NOT look like local "需登录"
            # — Amanda/PCs cannot login; those slots await ECS seed/relogin.
            reason = s.get("marked_dead_reason") or ""
            detail = s.get("detail") or ""
            detail_l = str(detail).lower()
            if reason == "no-ecs-token" or detail.startswith("DEAD no oauth"):
                state = "⚫ ECS未播种" + f" 至 {fmt(s['until'])}"
            elif reason == "401" or "DEAD real 401" in detail:
                state = "🔴 ECS需重登" + f" 至 {fmt(s['until'])}"
            elif ("location" in detail_l or "not eligible" in detail_l
                    or "user location" in detail_l or "unsupported_location" in detail_l):
                state = f"地区资格 至 {fmt(s['until'])}"
                state = f"地区资格 至 {fmt(s['until'])}"
            else:
                state = {"quota": "🔴 额度用尽", "invalid": "🔴 需登录", "rate": "🟡 限流",
                             "ticket": "🔴 票未过检", "sync": "🟡 ECS同步失败"}.get(
                        s.get("state"), "🟡 冷却") + f" 至 {fmt(s['until'])}"
        elif s.get("state") in ("quota", "invalid", "ticket", "sync"):
            state = "🟡 待重试"
        elif s.get("last_ok"):
            state = "🟢 正常"
        else:
            state = "⚪ 未使用"
        if st.get("current") == n:
            state += " ⭐当前"
        until = s.get("until", 0)
        midnight = datetime.fromtimestamp(now, TZ).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        today = len(_recent(s.get("turns"), midnight))
        out.append({"account": n, "email": a.get("email") or "-", "current": "⭐" if st.get("current") == n else "",
                    "reset": fmt(until) if until > now else "-", "apps": a.get("email") or "-",
                    "today": today, "score": round(load_score(st, n, now), 1), "state": state, "last_ok": fmt(s.get("last_ok")),
                    "last_error": fmt(s.get("last_error")), "detail": s.get("detail", ""),
                    "mode": "keyring" if a.get("mode") == "system" else "独立目录",
                    "login": "有" if logged_in(n, c) else "无", "note": a.get("note", "")})
    return out



def safe_error(value) -> str:
    """Do not persist bearer credentials, URLs with query strings, or opaque secrets."""
    text = str(value or "")
    text = re.sub(r'(?i)(?:access_token|refresh_token|password|authorization|secret|totp)["\']?\s*[:=]\s*(?:"[^"\n]*"|\'[^\'\n]*\'|[^\s,;]+)', "[redacted]", text)
    text = re.sub(r"(?i)bearer\s+\S+", "Bearer [redacted]", text)
    text = re.sub(r"https?://[^\s]+", "[url]", text)
    text = re.sub(r"[A-Za-z0-9_./+~=-]{32,}", "[opaque]", text)
    return text.replace("\n", " ").replace("\r", " ")[:400]


def switch_event(stage, acct=None, **fields):
    """Key-free append-only diagnostics; stderr is safe for the ACP stdout protocol."""
    import sys
    event = dict(at=datetime.now(TZ).isoformat(), stage=stage, acct=acct, **fields)
    line = json.dumps(event, ensure_ascii=False, default=str)
    print("[agy-switch] " + line, file=sys.stderr, flush=True)
    try:
        path = os.path.join(DIR, "state", "switch-events.jsonl")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a") as f:
            f.write(line + "\n")
    except OSError as exc:
        print("[agy-switch] diagnostic-write " + type(exc).__name__, file=sys.stderr)


def ticket_meta(name, c=None, data=None):
    import hashlib
    try:
        if data is None:
            with open(oauth_path(name, c)) as f:
                data = json.load(f)
        token = data.get("token", data)
        access = token.get("access_token") or ""
        expiry = token.get("expires_at", token.get("expiry_date", token.get("expiry", token.get("expires"))))
        # Only scalar timestamps are allowed into diagnostics.
        if not isinstance(expiry, (int, float)):
            expiry = expiry if isinstance(expiry, str) and re.fullmatch(r"[0-9TZ:+. -]{1,40}", expiry) else None
        return {"at_sha8": hashlib.sha256(access.encode()).hexdigest()[:8] if access else None,
                "expiry": expiry}
    except (OSError, ValueError, TypeError, AttributeError):
        return {"at_sha8": None, "expiry": None}


def _sync_script(script: str, name: str | None = None, timeout: int = 90, detailed=False, attempt_id=None):
    import subprocess
    path = os.path.join(DIR, "bin", script)
    result = {"ok": False, "rc": None, "error": "missing-script"}
    if os.path.isfile(path):
        try:
            env = os.environ.copy()
            # The imported pool, not an inherited HOME/AGY_HOME, defines the destination.
            env["AGY_HOME"] = DIR
            proc = subprocess.run([path] + ([str(name)] if name else []), cwd=DIR,
                                  capture_output=True, text=True, timeout=timeout, env=env)
            result = {"ok": proc.returncode == 0, "rc": proc.returncode,
                      "error": safe_error(proc.stderr or proc.stdout) if proc.returncode else ""}
        except subprocess.TimeoutExpired:
            result = {"ok": False, "rc": None, "error": "pull-timeout"}
        except Exception as exc:
            result = {"ok": False, "rc": None, "error": type(exc).__name__}
    switch_event("pull", name, attempt_id=attempt_id, script=script, **result)
    return result if detailed else result["ok"]


def pull_auth_from_server(name: str | None = None, detailed=False, attempt_id=None):
    """PC only pulls; every switch requires a successful single-account pull."""
    return _sync_script("pull_auth_from_server.sh", name, detailed=detailed, attempt_id=attempt_id)


def push_auth_to_server(name: str | None = None) -> bool:
    """Casual push FORBIDDEN. Captain seed after ThinkBook login: AGY_ALLOW_SEED_PUSH=1.

    Tokens are stored only on ECS /opt/agy-pool. Login runs on ThinkBook; do not
    install browsers on ECS. 雷神 and other PCs pull only.
    """
    if os.environ.get("AGY_ALLOW_SEED_PUSH") == "1":
        if not name:
            msg = (
                "REFUSE: AGY_ALLOW_SEED_PUSH requires account name. "
                "拒绝：受控种子必须指定账号。"
            )
            print(f"[agy-pool] {msg}", flush=True)
            raise RuntimeError(msg)
        return _sync_script("push_auth_to_server.sh", name)
    msg = (
        "FORBIDDEN: casual push banned; PCs/雷神 pull only. "
        "Captain seed after ThinkBook login: AGY_ALLOW_SEED_PUSH=1 "
        "push_auth_to_server.sh <acct> (or scp token to ECS). "
        "禁止日常 push；本机登录成功后受控种子才可写 ECS 票仓。"
    )
    print(f"[agy-pool] {msg}", flush=True)
    raise RuntimeError(msg)


def oauth_path(name, c=None) -> str:
    return os.path.join(home(name, c), ".gemini", "antigravity-cli", "antigravity-oauth-token")


def ticket_hard(why: str) -> bool:
    """A failed probe of the ticket itself. Network failure of the probe is not a bad ticket."""
    return not str(why or "").startswith("probe")


REAL_AGY_FAIL_RE = re.compile(
    r"not eligible|ineligible-for-antigravity|no-antigravity-models|please sign in|all-models-quota|"
    r"real-test|tos_violation|terms of service|has been disabled in this account|"
    r"subscription_required|valid license|not currently available in your location",
    re.I,
)


def _model_policy():
    import importlib.util, sys
    mname = "agy_model_policy_for_pool"
    mod = sys.modules.get(mname)
    if mod is not None:
        return mod
    spec = importlib.util.spec_from_file_location(mname, os.path.join(DIR, "model_policy.py"))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mname] = mod
    spec.loader.exec_module(mod)
    return mod


def check_antigravity_capability(name: str, cap_path: str | None = None,
                                 cooldown_path: str | None = None, now: float | None = None) -> tuple[bool, str]:
    """Verify Antigravity capability, eligibility, and un-cooled model availability beyond OAuth tokeninfo."""
    cap_file = cap_path or os.path.join(DIR, "state", "account-capabilities.json")
    if os.path.isfile(cap_file):
        try:
            cap_row = (json.load(open(cap_file, encoding="utf-8")).get("accounts") or {}).get(name) or {}
            avail_m = cap_row.get("available_models")
            if isinstance(avail_m, list) and len(avail_m) == 0:
                return False, "no-antigravity-models"
            if cap_row.get("tos_banned"):
                return False, "tos-banned"
            if cap_row.get("subscription_required"):
                return False, "subscription-required"
            if cap_row.get("account_ineligible"):
                return False, "ineligible-for-antigravity"
            if cap_row.get("verified_working_models") == [] and cap_row.get("tested_models"):
                errs = " ".join(str(v.get("error", "")) for v in cap_row["tested_models"].values()).lower()
                if permanent_block_reason(errs) == "tos_violation":
                    return False, "tos-banned"
                if permanent_block_reason(errs) == "subscription_required":
                    return False, "subscription-required"
                if "not eligible" in errs or "not currently available in your location" in errs:
                    return False, "ineligible-for-antigravity"
        except Exception:
            pass
    try:
        mp = _model_policy()
        if not mp.has_available_model(name, now=now, path=cooldown_path, cap_path=cap_path):
            return False, "all-models-quota-cooled"
    except Exception:
        pass
    return True, "ok"


def probe_ticket(name, c=None, timeout=12, attempt_id=None,
                 cap_path: str | None = None, cooldown_path: str | None = None) -> tuple[bool, str]:
    """Live test of the pulled access token AND Antigravity model/eligibility state."""
    path = oauth_path(name, c)
    if not os.path.isfile(path):
        return False, "no-ticket"
    try:
        data = json.load(open(path))
    except (OSError, ValueError):
        return False, "unreadable"
    token = data.get("token") if isinstance(data.get("token"), dict) else data
    access = (token or {}).get("access_token") or ""
    if not access:
        return False, "no-access-token"
    ok, why = _tokeninfo(access, timeout)
    if ok:
        ok, why = check_antigravity_capability(name, cap_path=cap_path, cooldown_path=cooldown_path)
    http = re.match(r"http (\d+)", why)
    switch_event("probe", name, attempt_id=attempt_id, **ticket_meta(name, c, data=data),
                 ok=ok, http=int(http[1]) if http else (200 if why in ("ok", "expires-soon") else None),
                 error="" if ok else safe_error(why))
    return ok, why


def _tokeninfo(access: str, timeout: int) -> tuple[bool, str]:
    import urllib.error
    import urllib.parse
    import urllib.request
    proxy = (os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY")
             or os.environ.get("BOTS_PROXY") or "http://127.0.0.1:7890")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    req = urllib.request.Request(
        "https://oauth2.googleapis.com/tokeninfo",
        data=urllib.parse.urlencode({"access_token": access}).encode(),
        method="POST",
    )
    try:
        with opener.open(req, timeout=timeout) as resp:
            info = json.loads(resp.read(2000).decode())
    except urllib.error.HTTPError as exc:
        raw = exc.read(300).decode("utf-8", "replace")
        err = raw
        try:
            body = json.loads(raw)
            err = body.get("error_description") or body.get("error") or raw
        except ValueError:
            pass
        return False, f"http {exc.code} {safe_error(str(err).replace(access, '[redacted]'))[:80]}"
    except Exception as exc:
        return False, f"probe {type(exc).__name__}"
    try:
        left = int(info.get("expires_in") or 0)
    except (TypeError, ValueError):
        left = 0
    if left < 180:
        return False, "expires-soon"
    return True, "ok"


_BG_PULL_INFLIGHT: set[str] = set()


def local_ticket_remaining_sec(name: str, c=None, now: float | None = None) -> float:
    """Return remaining seconds on the local cached OAuth token without network I/O (<0 if missing/invalid)."""
    path = oauth_path(name, c)
    if not os.path.isfile(path):
        return -1.0
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return -1.0
    token = data.get("token") if isinstance(data.get("token"), dict) else data
    if not isinstance(token, dict) or not (token.get("access_token") or "").strip():
        return -1.0
    raw_exp = token.get("expires_at", token.get("expiry_date", token.get("expiry", token.get("expires"))))
    exp_ts = 0.0
    if isinstance(raw_exp, (int, float)):
        exp_ts = float(raw_exp) / 1000.0 if float(raw_exp) > 1e12 else float(raw_exp)
    elif isinstance(raw_exp, str) and raw_exp.strip():
        s = raw_exp.strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(s)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            exp_ts = dt.timestamp()
        except ValueError:
            return -1.0
    if exp_ts <= 0:
        return -1.0
    cur_now = float(now if now is not None else time.time())
    return exp_ts - cur_now


def _trigger_bg_pull(name: str) -> None:
    if name in _BG_PULL_INFLIGHT:
        return
    import threading
    _BG_PULL_INFLIGHT.add(name)

    def _bg():
        try:
            pull_auth_from_server(name, detailed=True, attempt_id=f"bg-{int(time.time())}")
        except Exception:
            pass
        finally:
            _BG_PULL_INFLIGHT.discard(name)

    threading.Thread(target=_bg, daemon=True, name=f"agy-bg-pull-{name}").start()


def prepare_account(name, c=None, attempt_id=None, *, fast_local: bool = False) -> tuple[bool, str]:
    """Fail closed: ECS single-account pull MUST succeed before the only probe.

    When `fast_local=True` (interactive UI low-latency path), an enabled account whose local cached
    OAuth token still has >=10 minutes remaining and passes local capability checks returns in <1ms
    (scheduling an async background ECS pull when <30 minutes remain).
    """
    import uuid
    attempt_id = attempt_id or uuid.uuid4().hex
    cfg = c or load_config()
    a = account(cfg, name)
    if not a or not a.get("enabled", True):
        switch_event("prepare", name, attempt_id=attempt_id, ok=False, error="disabled-or-unknown")
        return False, "disabled-or-unknown"
    if fast_local:
        st_rec = (read_status().get("accounts") or {}).get(name) or {}
        if not confirmed_auth_invalid(st_rec):
            rem = local_ticket_remaining_sec(name, cfg)
            if rem >= 600.0:
                cap_ok, cap_why = check_antigravity_capability(name)
                if cap_ok:
                    if rem < 1800.0:
                        _trigger_bg_pull(name)
                    switch_event("prepare-result", name, attempt_id=attempt_id, ok=True,
                                 state="ready-fast-local", rem_sec=int(rem))
                    return True, "ok"
    switch_event("prepare", name, attempt_id=attempt_id, policy="ecs-pull-before-probe")
    try:
        result = pull_auth_from_server(name, detailed=True, attempt_id=attempt_id)
    except Exception as exc:
        result = {"ok": False, "rc": None, "error": type(exc).__name__}
    if not result["ok"]:
        why = f"pull-failed rc={result['rc']} {safe_error(result['error'])}"
        switch_event("prepare-result", name, attempt_id=attempt_id, ok=False,
                     state="sync", rc=result["rc"], error=safe_error(result["error"]))
        return False, why
    ok, why = probe_ticket(name, cfg, attempt_id=attempt_id)
    switch_event("prepare-result", name, attempt_id=attempt_id, ok=ok,
                 state="ready" if ok else ("probe-network" if not ticket_hard(why) else "ticket"))
    return ok, why


def pool_snapshot(c=None, st=None, now=None):
    c = c or load_config(); st = st if st is not None else read_status(); now = now or time.time()
    out = []
    for a in c["accounts"]:
        n = a["name"]; s = st["accounts"].get(n, {})
        state = ("disabled" if not a.get("enabled", True) else
                 s.get("state", "unknown") if s.get("until", 0) > now else "retryable")
        out.append({"acct": n, "state": state, "cooldown_until": s.get("until", 0),
                    "error": safe_error(s.get("detail", ""))})
    return out



def _egress_hint() -> str:
    """Embed shared-egress probe into unavailable messages (管理员 2026-11-20)."""
    bases = [
        Path(__file__).resolve().parent / "state" / "keepalive",
        Path(__file__).resolve().parent.parent / "bots" / "antigravity" / "state" / "keepalive",
    ]
    country = ip = pinned = ""
    for base in bases:
        health = base / "egress_health.json"
        pin = base / "EGRESS_PIN.json"
        try:
            if health.exists() and not country:
                doc = json.loads(health.read_text(encoding="utf-8"))
                eg = doc.get("egress") or {}
                country = str(eg.get("country") or "")
                ip = str(eg.get("ip") or "")
        except Exception:
            pass
        try:
            if pin.exists() and not pinned:
                pdoc = json.loads(pin.read_text(encoding="utf-8"))
                if pdoc.get("pinned"):
                    pinned = str(pdoc.get("node") or pdoc.get("country") or "pinned")
        except Exception:
            pass
    if country or pinned:
        bits = []
        if country:
            bits.append(f"出口 {country}" + (f"/{ip}" if ip else ""))
        if pinned:
            bits.append(f"已钉 {pinned}")
        return "共享出口：" + "；".join(bits) + "（见 bin/agy_egress_heal.py / EGRESS_PIN.json）"
    return "共享出口：尚无 egress 探针数据（见 bin/agy_egress_heal.py）"



def occupied_skip_message(thread=None, c=None, st=None, now=None) -> str | None:
    """管理员定论：健康账号支持多线程并发复用，绝不因占用拒答或跳过。"""
    return None


def unavailable_message(c=None, tried=None, model_attempts=0):
    tried = tried or []
    labels = {"disabled": "停用未尝试", "ticket": "票预检失败冷却", "sync": "ECS同步失败冷却",
              "quota": "历史额度错误冷却（本次未测额度）", "invalid": "认证错误冷却",
              "rate": "限流冷却", "retryable": "冷却已到期", "unknown": "状态未知"}
    snapshot = pool_snapshot(c)
    switch_event("exhausted", attempted=tried, model_attempts=model_attempts, accounts=snapshot)
    lines = [f"Antigravity 本请求预备尝试 {len(tried)} 个账号，模型调用 {model_attempts} 次；当前无可选账号。不是全池额度检测结论。"]
    eg = _egress_hint()
    if eg:
        lines.append(eg)
    tried_set = {str(x) for x in (tried or [])}
    for item in snapshot:
        until = item["cooldown_until"]
        suffix = f"，至 {fmt(until)}（Asia/Shanghai）" if until > time.time() else ""
        detail = f"；{item['error'][:120]}" if item["error"] else ""
        err_l = str(item.get("error") or "").lower()
        st = item["state"]
        if ("location" in err_l or "not eligible" in err_l or "user location" in err_l
                or "unsupported_location" in err_l):
            label = "地区资格冷却（共享出口/地理，不是单号限流）"
        elif st == "retryable":
            # until 已过期时 snapshot 一律标 retryable；区分本轮是否真点过，避免假「本轮已尝试」
            if item["acct"] in tried_set:
                label = "本轮已尝试（票预检/拉票或调用未过，冷却已到期）"
            else:
                label = "冷却已到期（本轮未点到，仍可选）"
        else:
            label = labels.get(st, st)
        lines.append(f"{item['acct']}：{label}{suffix}{detail}")
    return chr(10).join(lines)




def _ecs_ssh_base() -> tuple[str, str, str, list[str]]:
    """Host/user/remote/ssh_opts for ECS status pulls. Never refreshes tokens."""
    host = os.environ.get("AGY_POOL_HOST", "203.0.113.10")
    user = os.environ.get("AGY_POOL_USER", "root")
    remote = os.environ.get("AGY_POOL_REMOTE", "/opt/agy-pool")
    opts = ["-o", "StrictHostKeyChecking=no", "-o", "ConnectTimeout=12", "-o", "BatchMode=yes"]
    return host, user, remote, opts


def _on_ecs_authority() -> bool:
    return os.path.realpath(DIR) == "/opt/agy-pool" or os.environ.get("AGY_POOL_PROXY") == "direct"


def clear_status_after_seed(name: str, c=None) -> None:
    """Drop stale ticket/invalid after ECS-healthy reconcile or controlled reseed."""
    if not name:
        return
    now = time.time()
    with locked() as st:
        info = st.setdefault("accounts", {}).setdefault(name, {})
        info["state"] = "ok"
        info["until"] = 0
        info["detail"] = ""
        info["last_ok"] = now
        info.pop("marked_dead_reason", None)
    refresh_table(c)


def confirmed_auth_invalid(local: dict | None) -> bool:
    local = local or {}
    blob = f"{local.get('state') or ''} {local.get('detail') or ''}"
    return bool(CONFIRMED_AUTH_RE.search(blob))


def ecs_info_healthy(info: dict | None) -> bool:
    """True when ECS status entry looks ticket-healthy (not invalid cooldown)."""
    info = info or {}
    state = str(info.get("state") or "ok")
    until = float(info.get("until") or 0)
    detail = str(info.get("detail") or "")
    if state in ("invalid", "disabled"):
        return False
    if CONFIRMED_AUTH_RE.search(detail) and (state == "invalid" or until > time.time()):
        return False
    if until > time.time() and state in ("invalid", "quota", "rate"):
        return False
    return state in ("", "ok", "transient") or (
        until <= time.time() and state not in ("invalid", "disabled")
    )


def local_looks_false_invalid(info: dict | None) -> bool:
    """Local row that would scare operators / block pick — candidate for ECS reconcile.

    Includes stale ticket/sync/quota labels that display as retry-yellow.
    Only skip hard ECS-DEAD rows (detail starts with DEAD). Stale marked_dead_reason
    like no-ecs-token on a ticket row must NOT block reconcile (2026-11-16 HARD).
    Active quota (until>now) is left alone so real local quota is not wiped blindly.
    """
    info = info or {}
    state = str(info.get("state") or "")
    detail = str(info.get("detail") or "")
    now = time.time()
    until = float(info.get("until") or 0)
    if detail.startswith("DEAD "):
        return False
    if until > now and REAL_AGY_FAIL_RE.search(detail):
        return False
    if state in ("ticket", "sync", "invalid"):
        return True
    if state == "quota" and until <= now:
        return True
    if CONFIRMED_AUTH_RE.search(detail) and state != "ok":
        return True
    return False


def may_clear_local_against_ecs(local: dict | None, ecs_info: dict | None) -> bool:
    """Clear local false red only when ECS evidence is safe."""
    local = local or {}
    ecs_info = ecs_info or {}
    if not ecs_info:
        return False
    ecs_state = str(ecs_info.get("state") or "").strip()
    ecs_ok_ts = float(ecs_info.get("last_ok") or 0)
    if not ecs_state and not ecs_ok_ts:
        return False
    if not ecs_info_healthy(ecs_info):
        return False
    local_det = str(local.get("detail") or "")
    if local_det.startswith("DEAD ") or permanent_block_reason(local_det):
        return False
    if float(local.get("until") or 0) > time.time() and REAL_AGY_FAIL_RE.search(local_det):
        return False
    if confirmed_auth_invalid(local):
        local_err = float(local.get("last_error") or 0)
        return bool(ecs_ok_ts and local_err and ecs_ok_ts > local_err)
    if ecs_state in ("ok", "transient", "") and (ecs_ok_ts > 0 or ecs_state in ("ok", "transient")):
        return True
    return False


def append_misreport_audit(entry: dict) -> None:
    os.makedirs(os.path.dirname(MISREPORT_AUDIT), exist_ok=True)
    row = dict(entry)
    row.setdefault("ts", datetime.now(TZ).isoformat())
    line = json.dumps(row, ensure_ascii=False, default=str)
    with open(MISREPORT_AUDIT, "a", encoding="utf-8") as f:
        f.write(line + "\n")
    if row.get("action") == "cleared_local" and not _on_ecs_authority():
        try:
            import subprocess
            host, user, remote, opts = _ecs_ssh_base()
            remote_log = f"{remote}/state/keepalive/status_misreport_audit.log"
            subprocess.run(
                ["ssh", *opts, f"{user}@{host}",
                 f"mkdir -p {remote}/state/keepalive && cat >> {remote_log}"],
                input=(line + "\n").encode(),
                capture_output=True,
                timeout=20,
                check=False,
            )
        except Exception:
            pass


def fetch_ecs_accounts_status(force: bool = False) -> dict:
    """Pull ECS accounts-status.json (cached ~60s). On ECS, read local STATUS."""
    global _ECS_STATUS_CACHE
    now = time.time()
    if (
        not force
        and _ECS_STATUS_CACHE.get("data") is not None
        and (now - float(_ECS_STATUS_CACHE.get("ts") or 0)) < _ECS_STATUS_CACHE_TTL
    ):
        return _ECS_STATUS_CACHE["data"] or {}

    if _on_ecs_authority():
        data = read_status(STATUS)
        _ECS_STATUS_CACHE = {"ts": now, "data": data, "err": ""}
        try:
            os.makedirs(os.path.dirname(STATUS_ECS), exist_ok=True)
            with open(STATUS_ECS + ".tmp", "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=1)
                f.write("\n")
            os.replace(STATUS_ECS + ".tmp", STATUS_ECS)
        except OSError:
            pass
        return data

    import subprocess
    host, user, remote, opts = _ecs_ssh_base()
    remote_path = f"{remote}/state/accounts-status.json"
    os.makedirs(os.path.dirname(STATUS_ECS), exist_ok=True)
    tmp = STATUS_ECS + ".tmp"
    try:
        proc = subprocess.run(
            ["scp", *opts, f"{user}@{host}:{remote_path}", tmp],
            capture_output=True,
            text=True,
            timeout=25,
        )
        if proc.returncode != 0 or not os.path.isfile(tmp):
            err = (proc.stderr or proc.stdout or "scp failed")[:240]
            _ECS_STATUS_CACHE = {"ts": now, "data": _ECS_STATUS_CACHE.get("data"), "err": err}
            if _ECS_STATUS_CACHE.get("data") is not None:
                return _ECS_STATUS_CACHE["data"] or {}
            if os.path.isfile(STATUS_ECS):
                return read_status(STATUS_ECS)
            return {}
        os.replace(tmp, STATUS_ECS)
        data = read_status(STATUS_ECS)
        _ECS_STATUS_CACHE = {"ts": now, "data": data, "err": ""}
        return data
    except Exception as exc:
        _ECS_STATUS_CACHE = {"ts": now, "data": _ECS_STATUS_CACHE.get("data"), "err": repr(exc)}
        if os.path.isfile(STATUS_ECS):
            return read_status(STATUS_ECS)
        return _ECS_STATUS_CACHE.get("data") or {}
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


def reconcile_status_with_ecs(name: str | None = None, caller: str = "accounts.status", force: bool = False) -> dict:
    """Before printing 待重试/票未过检: re-check ECS; if healthy, clear local + audit.

    name=None reconciles every enabled account that looks falsely bad.
    Returns {name: action} map. Cached ECS fetch (~60s) unless force.
    Authority: ECS /opt/agy-pool state + keepalive — not local tokeninfo probe.
    """
    if _on_ecs_authority():
        return {}
    cfg = load_config()
    st = read_status()
    targets = []
    if name:
        targets = [name]
    else:
        for a in cfg.get("accounts") or []:
            n = a.get("name")
            if not n or not a.get("enabled", True):
                continue
            if local_looks_false_invalid((st.get("accounts") or {}).get(n)):
                targets.append(n)
    if not targets:
        return {}

    ecs_st = fetch_ecs_accounts_status(force=force)
    ecs_acc = (ecs_st or {}).get("accounts") or {}
    results = {}
    for n in targets:
        local = (read_status().get("accounts") or {}).get(n) or {}
        if not local_looks_false_invalid(local):
            results[n] = "skip_ok"
            continue
        ecs_info = ecs_acc.get(n) or {}
        if may_clear_local_against_ecs(local, ecs_info):
            prev = {
                "state": local.get("state"),
                "until": local.get("until"),
                "detail": local.get("detail"),
                "last_error": local.get("last_error"),
            }
            clear_status_after_seed(n, cfg)
            entry = {
                "account": n,
                "local_detail": prev,
                "ecs_state": {
                    "state": ecs_info.get("state"),
                    "until": ecs_info.get("until"),
                    "detail": ecs_info.get("detail"),
                    "last_ok": ecs_info.get("last_ok"),
                },
                "action": "cleared_local",
                "caller": caller,
                "note": "reconcile: ECS ok → force local 正常",
            }
            append_misreport_audit(entry)
            results[n] = "cleared_local"
            print(f"[agy-reconcile] {n}: ECS healthy → cleared local false ticket/invalid", flush=True)
        else:
            note = "reconcile: ECS also invalid or missing"
            if confirmed_auth_invalid(local) and ecs_info_healthy(ecs_info):
                note = "reconcile: kept confirmed RT invalidate (ECS last_ok not newer than local error)"
            # Align local label to ECS truth so UI does not keep stale "ticket http 400"
            # when ECS already knows refresh_token_invalidated / invalid_grant.
            if ecs_info and str(ecs_info.get("state") or "") == "invalid":
                now = time.time()
                floor = now + float(cfg.get("invalid_cooldown_min", 360)) * 60
                with locked() as st:
                    info = st.setdefault("accounts", {}).setdefault(n, {})
                    info["state"] = "invalid"
                    info["detail"] = str(ecs_info.get("detail") or info.get("detail") or "invalid")[:200]
                    info["until"] = max(float(ecs_info.get("until") or 0), float(info.get("until") or 0), floor)
                    info["last_error"] = float(info.get("last_error") or now)
                    info["marked_dead_reason"] = info.get("marked_dead_reason") or "401"
                refresh_table(cfg)
                note = "reconcile: kept invalid; aligned local to ECS + cooldown (box relogin)"
            entry = {
                "account": n,
                "local_detail": {
                    "state": local.get("state"),
                    "until": local.get("until"),
                    "detail": local.get("detail"),
                },
                "ecs_state": {
                    "state": (ecs_info or {}).get("state"),
                    "until": (ecs_info or {}).get("until"),
                    "detail": (ecs_info or {}).get("detail"),
                    "last_ok": (ecs_info or {}).get("last_ok"),
                },
                "action": "kept_invalid",
                "caller": caller,
                "note": note,
            }
            append_misreport_audit(entry)
            results[n] = "kept_invalid"
    return results


def refresh_table(c=None, path=None):
    c = c or load_config()
    with locked(path) as st:
        st["table"] = rows(c, st); st["table_at"] = time.time()
    return rows(c)
