"""grokbot webhook account pool: exclusive per-app accounts, quota tracking, auto reset (stdlib only).

accounts.json (chmod 600, hot-reloaded on every send):
  {"accounts": [{"name": "acctA", "url": "...", "key": "...", "header": "Authorization",
                 "reset": "7d"|"daily"|"monthly"|"none", "reset_anchor": "2026-10-01T00:00:00+08:00",
                 "note": "", "enabled": true}],
   "bindings": {"main": "acctA", "pro1": ["acctB", "acctC"]},   # explicit, optional
   "shared": ["acctA"]}                                          # accounts allowed on several apps
Rules: every app uses its OWN account. Explicit bindings first; otherwise an auto-assigned free account
(persisted in the status file). An account bound/assigned to one app is never used by another app unless
it is in "shared" AND explicitly bound to both. When the app's accounts are exhausted/invalid/gone it is
moved to a FREE healthy account; if none is free it logs and waits for its own account's reset.
Errors: 429 / quota|budget|limit text -> exhausted (until next_reset from the account's reset period,
7d if unknown); 401/403 -> invalid; 404/410 -> gone; 5xx / network -> transient (retried).
Status (no keys): ../state/accounts-status.json.
"""
import calendar, datetime as dt, fcntl, json, os, re, time, urllib.error

DIR = os.path.dirname(os.path.abspath(__file__))
ACCOUNTS = os.path.join(DIR, "accounts.json")
LEGACY = os.path.join(DIR, "webhook.json")
STATUS = os.path.join(os.path.dirname(DIR), "state", "accounts-status.json")
TZ = dt.timezone(dt.timedelta(hours=8))
PERIOD = {"daily": 86400, "7d": 7 * 86400, "weekly": 7 * 86400}
QUOTA_RE = re.compile(r"quota|budget|limit|exceeded|exhausted|insufficient|credit|billing|too many requests", re.I)
QUOTA_EXHAUST_RE = re.compile(r"quota|budget|insufficient|credit|billing|usage\s*limit|\b(?:monthly|daily|weekly)\b", re.I)
RATE_LIMIT_RE = re.compile(r"rate\s*limit|per\s*minute", re.I)
OK, EXHAUSTED, INVALID, GONE, UNKNOWN = "ok", "exhausted", "invalid", "gone", "unknown"


# ---------- config ----------

def migrate_legacy():
    """webhook.json (old pool or single form) -> accounts.json. Every app keeps working: the one
    account is bound to all existing apps and marked shared."""
    if os.path.exists(ACCOUNTS) or not os.path.exists(LEGACY):
        return False
    with open(LEGACY) as f:
        w = json.load(f)
    old = w.get("pool") if "pool" in w else [dict(w, name="main")]
    accts = [{"name": e.get("name") or "main", "url": e["url"], "key": e["key"],
              "header": e.get("header") or "Authorization", "reset": "7d", "note": "migrated from webhook.json",
              "enabled": e.get("enabled", True)} for e in old if e.get("url") and e.get("key")]
    apps = ["main"] + sorted(d for d in os.listdir(os.path.join(DIR, "apps")) if os.path.isdir(os.path.join(DIR, "apps", d))) \
        if os.path.isdir(os.path.join(DIR, "apps")) else ["main"]
    first = accts[0]["name"] if accts else ""
    cfg = {"accounts": accts, "bindings": {a: first for a in apps} if first else {},
           "shared": [first] if first and len(apps) > 1 else []}
    save_config(cfg)
    os.replace(LEGACY, LEGACY + ".migrated")
    return True


def save_config(cfg):
    tmp = ACCOUNTS + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=1)
    os.chmod(tmp, 0o600)
    os.replace(tmp, ACCOUNTS)


def config():
    try:
        migrate_legacy()
    except (OSError, ValueError, KeyError):
        pass
    try:
        with open(ACCOUNTS) as f:
            cfg = json.load(f)
    except (OSError, ValueError):
        cfg = {}
    cfg.setdefault("accounts", []); cfg.setdefault("bindings", {}); cfg.setdefault("shared", [])
    return cfg


def by_name(cfg):
    return {a["name"]: a for a in cfg["accounts"] if a.get("name")}


def bound(cfg, app):
    b = cfg["bindings"].get(app)
    return [b] if isinstance(b, str) else list(b or [])


def headers(a):
    hdr, key = (a.get("header") or "Authorization").strip(), a["key"]
    return {hdr: ("Bearer " + key) if hdr.lower() == "authorization" and not key.lower().startswith("bearer ") else key}


# ---------- status (locked JSON, no keys) ----------

def _rw(fn):
    os.makedirs(os.path.dirname(STATUS), exist_ok=True)
    with open(STATUS + ".lock", "a") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        st = read_status()
        res = fn(st)
        tmp = STATUS + ".tmp"
        with open(tmp, "w") as f:
            json.dump(st, f, ensure_ascii=False, indent=1)
        os.replace(tmp, STATUS)
        return res


def read_status():
    try:
        with open(STATUS) as f:
            st = json.load(f)
    except (OSError, ValueError):
        st = {}
    st.setdefault("accounts", {}); st.setdefault("assignments", {})
    return st


def next_reset(acct, at, detail=""):
    """Unix time when an account exhausted at `at` gets its quota back."""
    kind = (acct.get("reset") or "7d").lower()
    if kind == "none":
        return 0.0
    if detail:
        if re.search(r"(per\s*minute|current\s*minute|\bminute\b)", detail, re.I):
            return at + 60.0
        if not QUOTA_EXHAUST_RE.search(detail):
            if RATE_LIMIT_RE.search(detail) or re.search(r"\b429\b", detail):
                return at + 60.0
    anchor = None
    if acct.get("reset_anchor"):
        try:
            anchor = dt.datetime.fromisoformat(acct["reset_anchor"])
            anchor = anchor if anchor.tzinfo else anchor.replace(tzinfo=TZ)
        except ValueError:
            anchor = None
    if kind == "monthly":
        a = anchor or dt.datetime(2000, 1, 1, tzinfo=TZ)
        t = dt.datetime.fromtimestamp(at, TZ)
        y, m = t.year, t.month
        for _ in range(3):
            day = min(a.day, calendar.monthrange(y, m)[1])
            cand = dt.datetime(y, m, day, a.hour, a.minute, tzinfo=a.tzinfo).timestamp()
            if cand > at:
                return cand
            y, m = (y + 1, 1) if m == 12 else (y, m + 1)
        return at + 31 * 86400
    period = PERIOD.get(kind) or (int(kind[:-1]) * 86400 if re.fullmatch(r"\d+d", kind) else 7 * 86400)
    if anchor is None:
        if kind == "daily":  # next local midnight
            t = dt.datetime.fromtimestamp(at, TZ)
            return (dt.datetime(t.year, t.month, t.day, tzinfo=TZ) + dt.timedelta(days=1)).timestamp()
        return at + period
    a = anchor.timestamp()
    k = max(0, int((at - a) // period) + 1)
    return a + k * period


def classify(status, body=""):
    """-> ok | exhausted | invalid | gone | transient | drop."""
    if not isinstance(status, int):
        return "transient"
    if 200 <= status < 300:
        compact = (body or "").replace(" ", "")
        return EXHAUSTED if '"ok":false' in compact and QUOTA_RE.search(body or "") else OK
    if status == 429 or (status in (400, 402, 403) and QUOTA_RE.search(body or "")):
        return EXHAUSTED
    if status in (401, 403):
        return INVALID
    if status in (404, 410):
        return GONE
    if status >= 500:
        return "transient"
    return "drop"


LOAD_HOURS = 5          # balance window: turns in the last N hours
PENALTY_QUOTA = 6       # one quota hit (24 h) weighs like 6 turns
PENALTY_HANG = 3        # one timeout (6 h) weighs like 3 turns
HOLD_HOURS = 5          # keep the current account at least N hours (cfg "hold_hours"); switch earlier only if it fails


def hold_first(cfg, st, live, now):
    """Pool-wide current account stays first while its hold window lasts and it is usable."""
    cur = st.get("current") or {}
    n, since = cur.get("name"), float(cur.get("since") or 0)
    if n in live and now - since < float(cfg.get("hold_hours", HOLD_HOURS)) * 3600:
        return [n] + [x for x in live if x != n]
    return live


def mark_current(cfg, name, now):
    hold = float(cfg.get("hold_hours", HOLD_HOURS)) * 3600

    def fn(st):
        cur = st.get("current") or {}
        if cur.get("name") != name or now - float(cur.get("since") or 0) >= hold:
            st["current"] = {"name": name, "since": now}
    _rw(fn)


def _recent(lst, since):
    return [t for t in (lst or []) if t >= since]


def load_score(st, name, now) -> float:
    s = (st.get("accounts") or {}).get(name, {})
    return (len(_recent(s.get("turns"), now - LOAD_HOURS * 3600))
            + PENALTY_QUOTA * len(_recent(s.get("quota_hits"), now - 86400))
            + PENALTY_HANG * len(_recent(s.get("hangs"), now - 6 * 3600)))


def record(name, verdict, acct=None, detail="", now=None, turn=True):
    now = now or time.time()

    def fn(st):
        r = st["accounts"].setdefault(name, {})
        if verdict == OK:
            r.update(state=OK, last_ok=now, next_reset=0, exhausted_at=0)
            r["turns"] = _recent(r.get("turns"), now - 86400 * 2) + ([now] if turn else [])
        elif verdict == EXHAUSTED:
            r.update(state=EXHAUSTED, exhausted_at=now, next_reset=next_reset(acct or {}, now, detail=detail))
            r["quota_hits"] = _recent(r.get("quota_hits"), now - 86400 * 2) + [now]
        elif verdict in (INVALID, GONE):
            r.update(state=verdict)
        elif verdict == "transient":
            r["hangs"] = _recent(r.get("hangs"), now - 6 * 3600) + [now]
        if verdict != OK:
            r.update(last_error=f"{verdict}: {detail}"[:200], last_error_at=now)
    _rw(fn)


def usable(cfg, st, name, now):
    a = by_name(cfg).get(name)
    if not a or a.get("enabled", True) is False:
        return False
    r = st["accounts"].get(name) or {}
    s = r.get("state", UNKNOWN)
    if s == EXHAUSTED:
        nr = float(r.get("next_reset") or 0)
        return bool(nr) and now >= nr  # reset passed: try it again (auto re-enable)
    return s not in (INVALID, GONE)


def owners(cfg, st, name):
    apps = {app for app in cfg["bindings"] if name in bound(cfg, app)}
    apps |= {app for app, n in st["assignments"].items() if n == name}
    return apps


def candidates(app, cfg, st, now, log=None):
    """Ordered account names this app may use now. May persist a new auto assignment."""
    shared = set(cfg.get("shared") or [])
    own = []
    for n in bound(cfg, app):
        others = owners(cfg, st, n) - {app}
        if others and n not in shared:
            if log: log.warning("binding %s->%s ignored: also bound to %s and not shared", app, n, sorted(others))
            continue
        own.append(n)
    if not own and st["assignments"].get(app):
        own = [st["assignments"][app]]
    live = [n for n in own if usable(cfg, st, n, now)]
    if live:
        if bound(cfg, app) and st["assignments"].get(app) and st["assignments"][app] not in live:
            _rw(lambda s: s["assignments"].pop(app, None))   # own binding healthy again: release the stand-in
            st["assignments"].pop(app, None)
        if cfg.get("strategy", "balance") != "sticky":
            order = {a["name"]: i for i, a in enumerate(cfg["accounts"])}
            live = sorted(live, key=lambda n: (load_score(st, n, now), order.get(n, 99)))
            live = hold_first(cfg, st, live, now)
        return live
    free = [a["name"] for a in cfg["accounts"] if not owners(cfg, st, a["name"]) - {app}
            and a["name"] not in own and usable(cfg, st, a["name"], now)]
    if free:
        if cfg.get("strategy", "balance") != "sticky":
            order = {a["name"]: i for i, a in enumerate(cfg["accounts"])}
            free = sorted(free, key=lambda n: (load_score(st, n, now), order.get(n, 99)))
        pick = free[0]
        old = st["assignments"].get(app)

        def fn(s):
            s["assignments"][app] = pick
        _rw(fn)
        st["assignments"][app] = pick
        if log: log.warning("app %s: %s -> free account %s", app, old or bound(cfg, app) or "-", pick)
        return [pick]
    if log: log.error("app %s: no usable account (own=%s) and no free account; waiting for reset", app, own)
    return []


def send(app, payload, post, log, sleep=time.sleep, now=None):
    """Deliver one event for `app`. post(url, payload, headers) -> (status, body). Returns account name or None."""
    now = now or time.time()
    cfg = config()
    accts = by_name(cfg)
    tried = set()
    for _ in range(len(accts) + 1):
        st = read_status()
        names = [n for n in candidates(app, cfg, st, now, log) if n not in tried]
        if not names:
            break
        name = names[0]
        tried.add(name)
        a = accts[name]
        for attempt in range(3):
            body = ""
            try:
                code, body = post(a["url"], payload, headers(a))
            except urllib.error.HTTPError as exc:
                code = exc.code
                try:
                    body = exc.read(500).decode(errors="replace")
                except Exception:
                    body = ""
            except Exception as exc:  # timeout, proxy, DNS
                code = type(exc).__name__
            v = classify(code, body)
            if v == OK:
                record(name, OK, a, now=now)
                mark_current(cfg, name, now)
                log.info("webhook ok app=%s account=%s status=%s", app, name, code)
                return name
            if v == "transient":
                log.warning("webhook app=%s account=%s transient %s (attempt %d)", app, name, code, attempt + 1)
                sleep(min(2 ** attempt, 10))
                continue
            if v == "drop":
                log.error("webhook app=%s account=%s rejected payload %s %s", app, name, code, body[:200])
                return None
            record(name, v, a, f"{code} {body[:200]}", now)
            log.warning("webhook app=%s account=%s -> %s (%s); switching", app, name, v, code)
            break
        else:
            return None  # transient only: do not burn other apps' accounts
    log.error("webhook gave up app=%s", app)
    return None


def probe(name=None, post=None, log=None, now=None, force=False):
    """POST {"test": true} to accounts that are due: healthy/unknown, invalid/gone (key may be fixed),
    or exhausted past next_reset. force=True probes exhausted ones too. Returns {name: verdict}."""
    now = now or time.time()
    cfg = config()
    st = read_status()
    out = {}
    for a in cfg["accounts"]:
        n = a["name"]
        if name and n != name:
            continue
        r = st["accounts"].get(n) or {}
        if r.get("state") == EXHAUSTED and not force and not (r.get("next_reset") and now >= float(r["next_reset"])):
            out[n] = "skip (exhausted)"
            continue
        if a.get("enabled", True) is False:
            out[n] = "skip (disabled)"
            continue
        try:
            code, body = post(a["url"], {"test": True, "probe": True}, headers(a))
        except urllib.error.HTTPError as exc:
            code, body = exc.code, ""
            try:
                body = exc.read(500).decode(errors="replace")
            except Exception:
                pass
        except Exception as exc:
            code, body = type(exc).__name__, ""
        v = classify(code, body)
        if v in (OK, EXHAUSTED, INVALID, GONE):
            record(n, v, a, f"probe {code} {body[:200]}", now, turn=False)
        out[n] = f"{v} ({code})"
        if log: log.info("probe %s -> %s %s", n, v, code)
    return out
