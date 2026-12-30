"""ChatGPT app (Codex CLI) account pool.

The desktop app always logs into ~/.codex/auth.json, one account at a time.
Each pool account is a CODEX_HOME under chatgpt/homes/<name> with its own
auth.json, so a later desktop login does not wipe the accounts already captured.
`adopt_current_login()` copies the desktop login in when its email is new, and
refreshes the copy when the same email logs in again.

config.json lists accounts only (no tokens). Tokens stay in homes/<name>/auth.json.

P2 strategy (aligned with agy/pool.py):
  sticky  — pin thread→account on success; pick prefers the pin.
  balance — true load-balance when handoff is ready (chatgpt/memory.py + config
            handoff!=false). Existing st.threads pins are soft preference only
            (put first if still healthy); record_ok does not write new pins.
            If handoff is not ready, pick stays hard-sticky and logs blocked.
"""
from __future__ import annotations

import base64
import fcntl
import hashlib
import json
import os
import re
import shutil
import time
import urllib.request
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

# HARD 2026-11-22: ChatGPT-Codex-New must share ONE pool with chatgpt (ECS /opt/chatgpt-pool).
# Bot process lives under chatgpt-codex-new/, but pool authority is always CHATGPT_POOL_DIR.
_POOL_SELF = os.path.dirname(os.path.abspath(__file__))
DIR = os.path.realpath(os.environ.get("CHATGPT_POOL_DIR", "/home/ubuntu/ai-group-chat/chatgpt"))
CONFIG = os.path.join(DIR, "config.json")
# handoff memory import: ensure canonical pool dir is on path when loaded via importlib
import sys as _sys
if DIR not in _sys.path:
    _sys.path.insert(0, DIR)

STATUS = os.path.join(DIR, "state", "accounts-status.json")
STATUS_ECS = os.path.join(DIR, "state", "ecs-status.json")
MISREPORT_AUDIT = os.path.join(DIR, "state", "keepalive", "status_misreport_audit.log")
HOMES = os.path.join(DIR, "homes")
_ECS_STATUS_CACHE: dict = {"ts": 0.0, "data": None, "err": ""}
_ECS_STATUS_CACHE_TTL = 60.0
REAL_HOME = os.environ.get("BOTS_REAL_HOME", "/home/ubuntu")
LOGIN_AUTH = os.path.join(REAL_HOME, ".codex", "auth.json")
TZ = timezone(timedelta(hours=8))
NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,30}$")

# True billing / plan usage exhaustion only. Model capacity is CAPACITY_RE.
QUOTA_RE = re.compile(
    r"you(?:['’]ve| have) hit your usa|"
    r"usage limit|quota(?: limit)? reached|limit reached|rate_limit_reached|insufficient|"
    r"start a free trial|plus today|out of (?:credits|messages)",
    re.I,
)
# Soft OpenAI/Codex capacity: switch model (high→low), do NOT burn the account as quota.
CAPACITY_RE = re.compile(
    r"selected model is at capacity|model is at capacity|\bat capacity\b|"
    r"try a different model|pre-sampling compact|remote compact task|"
    r"error running remote compact|"
    r"model_not_found|model is not supported|unsupported model|unknown model",
    re.I,
)
# High → low for ChatGPT/Codex OAuth accounts (ids must be ChatGPT-supported).
# ChatGPT OAuth only — never put API-only ids (o3 / gpt-6.1-sol) here.
DEFAULT_MODEL_LADDER = [
    "gpt-6-luna",
    "gpt-6-astra",
    "gpt-5.6-terra",
    "gpt-5.4",
]
RETRY_RE = re.compile(
    r"try again at ([A-Za-z]{3} \d{1,2}(?:st|nd|rd|th)?, \d{4} \d{1,2}:\d{2}\s*[AP]M)",
    re.I,
)
RATE_RE = re.compile(r"\b429\b|too many requests|rate.?limit", re.I)
AUTH_RE = re.compile(
    r"invalid api key|authentication required|authentication failed|not logged in|"
    r"invalid_grant|token (?:has been )?(?:expired|revoked)|token_revoked|"
    r"access_token_revoked|refresh_token_revoked|unauthenticated|\b401\b|"
    r"refresh_token_invalidated|refresh_token_reused|account_deactivated|session has ended|unauthorized",
    re.I,
)
# Confirmed RT/login death — never clear these on stale ECS "healthy" alone.
CONFIRMED_AUTH_RE = re.compile(
    r"refresh_token_invalidated|refresh_token_reused|token_revoked|access_token_revoked|"
    r"refresh_token_revoked|token (?:has been )?(?:expired|revoked)|account_deactivated|"
    r"invalid_grant|session has ended",
    re.I,
)
SOFT_FALSE_INVALID_RE = re.compile(
    r"没有文字回复|Reconnecting\.\.\.|reconnect(?:ing)?|hung|no text reply",
    re.I,
)


def retry_epoch(text: str) -> float:
    """Official 'try again at Nov 20th, 2026 11:27 AM' as a local timestamp."""
    match = RETRY_RE.search(str(text or ""))
    if not match:
        return 0
    raw = re.sub(r"(\d)(?:st|nd|rd|th)", r"\1", match.group(1), flags=re.I)
    raw = re.sub(r"\s+", " ", raw).strip()
    try:
        return datetime.strptime(raw, "%b %d, %Y %I:%M %p").replace(tzinfo=TZ).timestamp()
    except ValueError:
        return 0


def _drop_thread_pins(st: dict, name: str) -> None:
    threads = st.get("threads") or {}
    st["threads"] = {key: value for key, value in threads.items() if value != name}


def verdict(text: str) -> str:
    t = str(text or "")
    if AUTH_RE.search(t):
        return "invalid"
    # Capacity before quota: "at capacity" must not lock the account as usage-exhausted.
    if CAPACITY_RE.search(t):
        return "capacity"
    if QUOTA_RE.search(t):
        return "quota"
    if RATE_RE.search(t):
        return "rate"
    return ""


def model_ladder(cfg=None) -> list[str]:
    """Ordered models high → low. Always starts with cfg model when set."""
    cfg = cfg or load_config()
    raw = cfg.get("model_ladder") or DEFAULT_MODEL_LADDER
    out = []
    for m in list(raw):
        m = str(m or "").strip()
        if m and m not in out:
            out.append(m)
    primary = str(cfg.get("model") or "").strip()
    if primary:
        out = [primary] + [m for m in out if m != primary]
    return out or ["gpt-6-luna"]


def clear_capacity_false_quota(cfg=None) -> list[str]:
    """Clear account cooldowns that were mislabeled quota from model capacity errors."""
    cfg = cfg or load_config()
    cleared = []
    with _locked_status() as st:
        for name, info in list((st.get("accounts") or {}).items()):
            if not isinstance(info, dict):
                continue
            detail = str(info.get("detail") or "")
            if info.get("state") != "quota":
                continue
            if QUOTA_RE.search(detail) and not CAPACITY_RE.search(detail):
                continue  # real usage quota — keep
            used = info.get("used_percent")
            soft = (
                bool(CAPACITY_RE.search(detail))
                or "selected model is a" in detail.lower()
                # Truncated capacity detail often ends mid JSON after item.completed/error.
                or ("item.completed" in detail and "error" in detail and not QUOTA_RE.search(detail))
                # Stale display: 0% used but locked as quota with no usage-limit text.
                or (used is not None and float(used) == 0 and not QUOTA_RE.search(detail))
            )
            if soft:
                info["state"] = "ok"
                info["until"] = 0
                info["detail"] = f"cleared capacity false-quota | {detail}"[:160]
                cleared.append(name)
    if cleared:
        refresh_table(cfg)
    return cleared


def auth_signal(text: str) -> str:
    """Short confirmed/auth reason pulled from a long Codex dump (for detail truncation)."""
    t = str(text or "")
    m = CONFIRMED_AUTH_RE.search(t)
    if m:
        return m.group(0)
    m = AUTH_RE.search(t)
    if m:
        return m.group(0)
    return ""


def confirmed_auth_invalid(text_or_info) -> bool:
    """True when local detail/error is a real RT revoke / deactivated — keep red."""
    if isinstance(text_or_info, dict):
        blob = " ".join(
            str(text_or_info.get(k) or "")
            for k in ("detail", "state", "last_error_text")
        )
    else:
        blob = str(text_or_info or "")
    return bool(CONFIRMED_AUTH_RE.search(blob))


def may_clear_local_against_ecs(local: dict | None, ecs_info: dict | None) -> bool:
    """Clear local invalid only when ECS evidence is safe — not on stale empty status.

    - Confirmed RT invalidate (refresh_token_invalidated / token_revoked / account_deactivated):
      clear ONLY if ECS last_ok is strictly newer than local last_error (real post-failure healthy).
    - Soft/ambiguous false reds (Reconnecting / 没有文字回复): clear when ECS looks healthy
      AND the ecs row is non-empty with a last_ok or explicit ok/transient state.
    - Empty/missing ecs-status row → never clear.
    """
    local = local or {}
    ecs_info = ecs_info or {}
    if not ecs_info:
        return False
    # Truly empty/stale placeholder: no state and no last_ok
    ecs_state = str(ecs_info.get("state") or "").strip()
    ecs_ok_ts = float(ecs_info.get("last_ok") or 0)
    if not ecs_state and not ecs_ok_ts:
        return False
    if not ecs_info_healthy(ecs_info):
        return False
    if confirmed_auth_invalid(local):
        local_err = float(local.get("last_error") or 0)
        # HARD: never clear confirmed RT death on stale/empty ECS healthy illusion
        return bool(ecs_ok_ts and local_err and ecs_ok_ts > local_err)
    # Soft false red: require some positive ECS health signal
    if ecs_state in ("ok", "transient", "") and (ecs_ok_ts > 0 or ecs_state in ("ok", "transient")):
        return True
    return False


def load_config(path=None) -> dict:
    try:
        with open(path or CONFIG, encoding="utf-8") as f:
            cfg = json.load(f)
    except (OSError, ValueError):
        cfg = {}
    cfg.setdefault("accounts", [])
    cfg.setdefault("strategy", "balance")
    cfg.setdefault("model", "gpt-6-luna")
    cfg.setdefault("reasoning", "max")
    cfg.setdefault("model_ladder", list(DEFAULT_MODEL_LADDER))
    cfg.setdefault("quota_cooldown_min", 180)
    cfg.setdefault("invalid_cooldown_min", 360)
    cfg.setdefault("capacity_cooldown_min", 0)
    return cfg


def save_config(cfg: dict, path=None) -> None:
    p = path or CONFIG
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, p)


@contextmanager
def _locked_status(path=None):
    p = path or STATUS
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p + ".lock", "a") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        st = read_status(p)
        try:
            yield st
        finally:
            _write_status(st, p)
            fcntl.flock(lk, fcntl.LOCK_UN)


def read_status(path=None) -> dict:
    try:
        with open(path or STATUS, encoding="utf-8") as f:
            st = json.load(f)
    except (OSError, ValueError):
        st = {}
    if not isinstance(st, dict):
        st = {}
    st.setdefault("accounts", {})
    st.setdefault("threads", {})
    st.setdefault("table", [])
    return st


def _write_status(st: dict, path=None) -> None:
    p = path or STATUS
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, p)


def account(cfg, name):
    return next((a for a in cfg.get("accounts", []) if a.get("name") == name), None)


def home(name) -> str:
    return os.path.join(HOMES, name)


def _b64(seg: str) -> dict:
    seg += "=" * ((4 - len(seg) % 4) % 4)
    return json.loads(base64.urlsafe_b64decode(seg))


def read_login(path=None) -> dict:
    """Email / plan / account id from a Codex auth.json. Tokens are not returned."""
    with open(path or LOGIN_AUTH, encoding="utf-8") as f:
        data = json.load(f)
    tokens = data.get("tokens") or {}
    id_tok = str(tokens.get("id_token") or "")
    parts = id_tok.split(".")
    claims = _b64(parts[1]) if len(parts) > 1 else {}
    auth = claims.get("https://api.openai.com/auth") or {}
    return {
        "email": str(claims.get("email") or ""),
        "display": str(claims.get("name") or ""),
        "plan": str(auth.get("chatgpt_plan_type") or ""),
        "account_id": str(auth.get("chatgpt_account_id") or tokens.get("account_id") or ""),
    }


def _home_config(cfg: dict) -> str:
    model = cfg.get("model") or "gpt-6-luna"
    effort = cfg.get("reasoning") or "max"
    return (
        f'model = "{model}"\n'
        f'review_model = "{model}"\n'
        f'model_reasoning_effort = "{effort}"\n'
        "model_context_window = 272000\n"
        "model_auto_compact_token_limit = 272000\n"
    )


def install_auth(name: str, src: str, cfg: dict) -> str:
    dest_home = home(name)
    os.makedirs(dest_home, mode=0o700, exist_ok=True)
    dest = os.path.join(dest_home, "auth.json")
    shutil.copyfile(src, dest)
    os.chmod(dest, 0o600)
    with open(os.path.join(dest_home, "config.toml"), "w", encoding="utf-8") as f:
        f.write(_home_config(cfg))
    clear_status_after_seed(name, cfg)
    return dest_home


def next_name(cfg: dict) -> str:
    have = {a.get("name") for a in cfg.get("accounts", [])}
    n = 1
    while f"acct{n}" in have:
        n += 1
    return f"acct{n}"


def find_email(cfg: dict, email: str):
    want = (email or "").lower()
    return next((a for a in cfg.get("accounts", []) if (a.get("email") or "").lower() == want), None)


def adopt_current_login(src=None, cfg=None) -> str:
    """Copy ~/.codex login into the pool. Returns 'added acctN', 'refreshed acctN', or ''."""
    src = src or LOGIN_AUTH
    if not os.path.isfile(src):
        return ""
    ident = read_login(src)
    if not ident["email"]:
        return ""
    cfg = cfg or load_config()
    existing = find_email(cfg, ident["email"])
    if existing:
        name = existing["name"]
        dest = os.path.join(home(name), "auth.json")
        src_m = os.path.getmtime(src)
        dst_m = os.path.getmtime(dest) if os.path.isfile(dest) else 0
        changed = src_m > dst_m + 1 or existing.get("plan") != ident["plan"]
        existing["plan"] = ident["plan"]
        existing["account_id"] = ident["account_id"]
        if ident["display"] and not existing.get("note"):
            existing["note"] = ident["display"]
        save_config(cfg)
        if changed or not os.path.isfile(dest):
            install_auth(name, src, cfg)
            return f"refreshed {name}"
        return ""
    name = next_name(cfg)
    cfg["accounts"].append({
        "name": name,
        "enabled": True,
        "email": ident["email"],
        "plan": ident["plan"],
        "account_id": ident["account_id"],
        "note": ident["display"],
    })
    save_config(cfg)
    install_auth(name, src, cfg)
    return f"added {name}"


def is_available(name: str, st: dict, now: float) -> bool:
    info = st.get("accounts", {}).get(name, {})
    state = str(info.get("state") or "").lower()
    if state in ("disabled", "invalid"):
        return False
    # Confirmed RT death stays out of the 2-attempt window until reseed
    # clears the detail. A 2-minute cooldown was putting the same dead
    # tickets back at the front of pick().
    if confirmed_auth_invalid(info):
        return False
    return float(info.get("until") or 0) <= now


def load_score(st: dict, name: str, now: float) -> int:
    info = st.get("accounts", {}).get(name, {})
    return len([t for t in (info.get("turns") or []) if now - t < 3600])


_HANDOFF_BLOCK_LOGGED = False


def handoff_ready(cfg=None) -> bool:
    """True when ChatGPT local thread memory is available for account-switch seed.

    Gate for true balance: without handoff, pick must keep hard-sticky (P2).
    Config may force-disable with ``"handoff": false``.
    """
    cfg = cfg or load_config()
    if cfg.get("handoff") is False:
        return False
    try:
        import memory as _mem  # chatgpt/memory.py (same dir on sys.path)
        return callable(getattr(_mem, "seed", None)) and callable(getattr(_mem, "add", None))
    except Exception:
        return False


def strategy_of(cfg=None) -> str:
    cfg = cfg or load_config()
    s = (cfg.get("strategy") or "balance").strip().lower()
    return s if s in ("balance", "sticky") else "balance"


def _prefer_own(names: list[str], own: str) -> list[str]:
    if own and own in names:
        return [own] + [n for n in names if n != own]
    return names


def _exclude_busy(names: list[str], exclude_homes) -> list[str]:
    """Put accounts whose CODEX_HOME is not in exclude_homes first (side/bypass)."""
    if not exclude_homes:
        return names
    excl = {os.path.realpath(h) for h in exclude_homes if h}
    free, used = [], []
    for n in names:
        if not n:
            free.append(n)
            continue
        home_path = os.path.realpath(home(n))
        (used if home_path in excl else free).append(n)
    return free + used


def pick(thread: str = "", cfg=None, st=None, now=None, exclude_homes=None) -> list[str]:
    """Healthy accounts, least recently used first.

    Respects config.strategy (P2):
      sticky  — hard-prefer thread pin.
      balance — if handoff_ready: soft-prefer existing pin only (no new pins on
                record_ok); else hard-sticky and log blocked once.
    exclude_homes: optional iterable of CODEX_HOME paths busy on the main path;
    free homes are ordered first (side/bypass prefer-free, no variable shadowing).
    """
    global _HANDOFF_BLOCK_LOGGED
    cfg = cfg or load_config()
    st = st or read_status()
    now = time.time() if now is None else now
    order = {a["name"]: i for i, a in enumerate(cfg.get("accounts", []))}
    names = []
    for a in cfg.get("accounts", []):
        name = a.get("name")
        if a.get("enabled", True) and name and is_available(name, st, now):
            names.append(name)
    names.sort(key=lambda n: (load_score(st, n, now), order.get(n, 0)))
    own = (st.get("threads") or {}).get(thread or "")
    strat = strategy_of(cfg)
    ready = handoff_ready(cfg)
    if strat == "sticky":
        names = _prefer_own(names, own)
    elif strat == "balance":
        if not ready:
            if not _HANDOFF_BLOCK_LOGGED:
                print(
                    "[chatgpt-pool] P2 blocked: strategy=balance but handoff not ready "
                    "(need chatgpt/memory.py + handoff!=false); keeping hard sticky",
                    flush=True,
                )
                _HANDOFF_BLOCK_LOGGED = True
            names = _prefer_own(names, own)  # hard sticky until handoff
        else:
            # Soft preference: keep legacy pin at front if still healthy; do not
            # require it. New pins are not written by record_ok under balance.
            names = _prefer_own(names, own)
    names = _exclude_busy(names, exclude_homes)
    return names


def record_ok(name: str, thread: str = "", cfg=None) -> None:
    """Mark account healthy and pin this Slack thread to the account that answered.

    A thread with no pin yet still goes to the least-loaded account. After the
    first success it stays on that account. record_error drops the pin only when
    the account is quota or auth limited.
    """
    cfg = cfg or load_config()
    now = time.time()
    pin = bool(thread)
    with _locked_status() as st:
        info = st.setdefault("accounts", {}).setdefault(name, {})
        info["state"] = "ok"
        info["until"] = 0
        info["last_ok"] = now
        info["detail"] = ""
        turns = info.setdefault("turns", [])
        turns.append(now)
        info["turns"] = turns[-50:]
        if pin:
            st.setdefault("threads", {})[str(thread)] = name
    refresh_table(cfg)



def remember_conv(thread: str, conv: str) -> None:
    """Remember the Codex session id for this Slack thread."""
    if not (thread and conv):
        return
    with _locked_status() as st:
        st.setdefault("convs", {})[str(thread)] = str(conv)


def conv_for(thread: str, st=None) -> str:
    st = st or read_status()
    return str((st.get("convs") or {}).get(str(thread) or "") or "")


def has_rollout(name: str, resume: str) -> bool:
    if not (name and resume):
        return False
    root = home(name)
    patterns = (
        os.path.join(root, "sessions", "**", f"rollout-*-{resume}.jsonl"),
        os.path.join(root, ".codex", "sessions", "**", f"rollout-*-{resume}.jsonl"),
    )
    import glob
    return any(glob.glob(pat, recursive=True) for pat in patterns)


def hold_turn(name: str, timeout: float | None = None):
    """One writer at a time for a Codex home."""
    path = os.path.join(home(name) if name else DIR, ".turn.lock")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fh = open(path, "a")
    if timeout is None:
        fcntl.flock(fh, fcntl.LOCK_EX)
        return fh
    deadline = time.monotonic() + max(0.0, timeout)
    while True:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fh
        except BlockingIOError:
            if time.monotonic() >= deadline:
                fh.close()
                raise TimeoutError("codex home busy")
            time.sleep(0.4)


def release_turn(fh) -> None:
    if fh is None:
        return
    try:
        fcntl.flock(fh, fcntl.LOCK_UN)
    finally:
        fh.close()


def clear_status_after_seed(name: str, cfg=None) -> None:
    """HARD 2026-10-27: after reauth/OAuth seed, drop stale invalid cooldown.

    accounts-status.json used to keep state=invalid / detail=refresh_token_invalidated
    from the pre-reauth failure, so `accounts.py status` stayed 🔴 even when the new
    auth.json was green. Call this whenever a fresh auth.json is written or seeded.
    Does not append a turn (unlike record_ok).
    """
    if not name:
        return
    now = time.time()
    with _locked_status() as st:
        info = st.setdefault("accounts", {}).setdefault(name, {})
        info["state"] = "ok"
        info["until"] = 0
        info["detail"] = ""
        info["last_ok"] = now
        # keep last_error for forensics; do not revive cooldown
    refresh_table(cfg)


def _ecs_ssh_base() -> tuple[str, str, str, list[str]]:
    """Host/user/remote/ssh_opts for ECS status pulls. Never refreshes tokens."""
    host = os.environ.get("CHATGPT_POOL_HOST", "203.0.113.10")
    user = os.environ.get("CHATGPT_POOL_USER", "root")
    remote = os.environ.get("CHATGPT_POOL_REMOTE", "/opt/chatgpt-pool")
    opts = ["-o", "StrictHostKeyChecking=no", "-o", "ConnectTimeout=12", "-o", "BatchMode=yes"]
    return host, user, remote, opts


def _on_ecs_authority() -> bool:
    return os.path.realpath(DIR) == "/opt/chatgpt-pool" or os.environ.get("CHATGPT_POOL_PROXY") == "direct"


def ecs_info_healthy(info: dict | None) -> bool:
    """True when ECS status entry looks ok/green (not invalid cooldown)."""
    info = info or {}
    state = str(info.get("state") or "ok")
    until = float(info.get("until") or 0)
    detail = str(info.get("detail") or "")
    if state in ("invalid", "disabled"):
        return False
    if until > time.time() and state in ("invalid", "quota", "rate"):
        # quota/rate on ECS is real but not 'needs login'; treat quota as not-healthy for overwrite
        if state == "invalid":
            return False
        if state in ("quota", "rate"):
            return False
    if "refresh_token_invalidated" in detail or "account_deactivated" in detail:
        if state == "invalid" or until > time.time():
            return False
    return state in ("", "ok", "transient") or (until <= time.time() and state not in ("invalid", "disabled"))


def local_looks_false_invalid(info: dict | None) -> bool:
    """Local row that would show 🔴 需登录 / stale invalid — candidate for ECS reconcile."""
    info = info or {}
    state = str(info.get("state") or "")
    until = float(info.get("until") or 0)
    detail = str(info.get("detail") or "")
    now = time.time()
    if state == "invalid":
        return True
    if "refresh_token_invalidated" in detail and (state != "ok" or until > now):
        return True
    if until > now and state not in ("quota", "rate", "ok", ""):
        return True
    return False


def detect_recent_writers(name: str) -> dict:
    """Best-effort: who may have dirtied local status / auth for this account."""
    out: dict = {"auth_mtime": None, "pull_tail": [], "codex_procs": [], "status_mtime": None}
    try:
        ap = os.path.join(home(name), "auth.json")
        if os.path.isfile(ap):
            out["auth_mtime"] = datetime.fromtimestamp(os.path.getmtime(ap), TZ).isoformat()
    except OSError:
        pass
    try:
        if os.path.isfile(STATUS):
            out["status_mtime"] = datetime.fromtimestamp(os.path.getmtime(STATUS), TZ).isoformat()
    except OSError:
        pass
    pull_log = os.path.join(DIR, "state", "keepalive", "pull.log")
    try:
        if os.path.isfile(pull_log):
            with open(pull_log, encoding="utf-8", errors="replace") as f:
                lines = f.readlines()[-8:]
            out["pull_tail"] = [ln.strip() for ln in lines if ln.strip()][-5:]
    except OSError:
        pass
    # /proc scan for CODEX_HOME pointing at this account (best-effort, no root needed)
    want = os.path.realpath(home(name))
    try:
        for pid in os.listdir("/proc"):
            if not pid.isdigit():
                continue
            try:
                with open(f"/proc/{pid}/environ", "rb") as ef:
                    env = ef.read().split(b"\0")
                ch = ""
                for item in env:
                    if item.startswith(b"CODEX_HOME="):
                        ch = item.split(b"=", 1)[1].decode("utf-8", "replace")
                        break
                if not ch:
                    continue
                if os.path.realpath(ch) != want:
                    continue
                cmd = ""
                try:
                    with open(f"/proc/{pid}/cmdline", "rb") as cf:
                        cmd = cf.read().replace(b"\0", b" ").decode("utf-8", "replace")[:160]
                except OSError:
                    pass
                out["codex_procs"].append({"pid": int(pid), "cmd": cmd})
            except (OSError, PermissionError, ValueError):
                continue
    except OSError:
        pass
    return out


def append_misreport_audit(entry: dict) -> None:
    """Append one JSON line to state/keepalive/status_misreport_audit.log."""
    os.makedirs(os.path.dirname(MISREPORT_AUDIT), exist_ok=True)
    row = dict(entry)
    row.setdefault("ts", datetime.now(TZ).isoformat())
    line = json.dumps(row, ensure_ascii=False, default=str)
    with open(MISREPORT_AUDIT, "a", encoding="utf-8") as f:
        f.write(line + "\n")
    # best-effort mirror on ECS when we cleared a local false invalid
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
            _write_status(data, STATUS_ECS)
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
            # fall back to last ecs-status.json on disk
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


def merge_local_status_from_ecs(ecs_st: dict | None = None, caller: str = "pull", cfg=None) -> list[dict]:
    """Merge policy: ECS ok + local invalid/stale → force local ok + audit.

    Does not trust local accounts-status alone. Prunes keys not in config.
    Returns list of audit actions taken.
    """
    cfg = cfg or load_config()
    allowed = {a.get("name") for a in (cfg.get("accounts") or []) if a.get("name")}
    enabled = {a.get("name") for a in (cfg.get("accounts") or []) if a.get("name") and a.get("enabled", True)}
    ecs_st = ecs_st if ecs_st is not None else fetch_ecs_accounts_status(force=True)
    ecs_acc = (ecs_st or {}).get("accounts") or {}
    actions = []
    with _locked_status() as st:
        acc = st.setdefault("accounts", {})
        # prune ghosts
        for k in list(acc.keys()):
            if k not in allowed:
                del acc[k]
        for name in sorted(enabled):
            local = acc.setdefault(name, {})
            ecs_info = ecs_acc.get(name) or {}
            # Seed missing local fields from ECS (do not clobber fresher local ok/quota)
            if ecs_info and not local:
                acc[name] = dict(ecs_info)
                local = acc[name]
            elif ecs_info and not local.get("state") and ecs_info.get("state"):
                local.setdefault("state", ecs_info.get("state"))
                local.setdefault("last_ok", ecs_info.get("last_ok"))
            # Propagate authoritative ECS invalid onto stale local quota/expired rows (e.g. acct2)
            ecs_state_l = str(ecs_info.get("state") or "").lower()
            if ecs_state_l == "invalid" or confirmed_auth_invalid(ecs_info):
                local_ok_ts = float(local.get("last_ok") or 0)
                ecs_err_ts = float(ecs_info.get("last_error") or 0)
                if local_ok_ts <= ecs_err_ts or str(local.get("state") or "").lower() != "ok":
                    if local.get("state") != "invalid":
                        local["state"] = "invalid"
                        local["until"] = max(float(local.get("until") or 0), float(ecs_info.get("until") or 0))
                        local["detail"] = ecs_info.get("detail") or local.get("detail") or "ecs invalid"
                        local["last_error"] = max(float(local.get("last_error") or 0), ecs_err_ts)
            if local_looks_false_invalid(local) and may_clear_local_against_ecs(local, ecs_info):
                prev = {
                    "state": local.get("state"),
                    "until": local.get("until"),
                    "detail": local.get("detail"),
                    "last_error": local.get("last_error"),
                }
                writers = detect_recent_writers(name)
                local["state"] = "ok"
                local["until"] = 0
                local["detail"] = ""
                local["last_ok"] = time.time()
                entry = {
                    "account": name,
                    "local_detail": prev,
                    "ecs_state": {
                        "state": ecs_info.get("state"),
                        "until": ecs_info.get("until"),
                        "detail": ecs_info.get("detail"),
                        "last_ok": ecs_info.get("last_ok"),
                    },
                    "action": "cleared_local",
                    "caller": caller,
                    "note": "ECS healthy; local false invalid overwritten",
                    "writers": writers,
                }
                actions.append(entry)
            elif local_looks_false_invalid(local):
                note = "ECS also invalid/unhealthy"
                if confirmed_auth_invalid(local) and ecs_info_healthy(ecs_info):
                    note = "kept confirmed RT invalidate; ECS status stale/not newer than local last_error"
                elif not ecs_info:
                    note = "ECS status missing for account"
                entry = {
                    "account": name,
                    "local_detail": {
                        "state": local.get("state"),
                        "until": local.get("until"),
                        "detail": local.get("detail"),
                    },
                    "ecs_state": {
                        "state": ecs_info.get("state"),
                        "until": ecs_info.get("until"),
                        "detail": ecs_info.get("detail"),
                        "last_ok": ecs_info.get("last_ok"),
                    },
                    "action": "kept_invalid",
                    "caller": caller,
                    "note": note,
                }
                actions.append(entry)
    for entry in actions:
        append_misreport_audit(entry)
    return actions


def reconcile_status_with_ecs(name: str | None = None, caller: str = "accounts.status", force: bool = False) -> dict:
    """Before printing 🔴 需登录: re-check ECS; if healthy, clear local + audit.

    name=None reconciles every enabled account that looks falsely invalid.
    Returns {name: action} map. Cached ECS fetch (~60s) unless force.
    """
    if _on_ecs_authority():
        # On ECS itself there is nothing to reconcile against; status is authoritative.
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
        # If ECS snapshot missing this account, optional remote probe via status file only
        # (no local refresh; cheap SSH already done).
        if may_clear_local_against_ecs(local, ecs_info):
            prev = {
                "state": local.get("state"),
                "until": local.get("until"),
                "detail": local.get("detail"),
                "last_error": local.get("last_error"),
            }
            writers = detect_recent_writers(n)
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
                "writers": writers,
            }
            append_misreport_audit(entry)
            results[n] = "cleared_local"
            print(f"[reconcile] {n}: ECS healthy → cleared local false invalid", flush=True)
        else:
            note = "reconcile: ECS also invalid or missing"
            if confirmed_auth_invalid(local) and ecs_info_healthy(ecs_info):
                note = "reconcile: kept confirmed RT invalidate (ECS last_ok not newer than local error)"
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
                "writers": detect_recent_writers(n),
            }
            append_misreport_audit(entry)
            results[n] = "kept_invalid"
    return results


def record_error(name: str, err_text: str, cfg=None, cooldown_min=None) -> str:
    """Write cooldown. For invalid: put auth signal first in detail; then auto-reconcile soft false reds.

    cooldown_min overrides the config default. Login-revoked turns pass 2 so a dead
    local ticket is not locked for invalid_cooldown_min (360) before the next ECS pull.
    """
    cfg = cfg or load_config()
    now = time.time()
    kind = verdict(err_text) or "transient"
    if cooldown_min is not None:
        minutes = float(cooldown_min)
    else:
        minutes = {"quota": cfg.get("quota_cooldown_min", 180),
                   "invalid": cfg.get("invalid_cooldown_min", 360),
                   "rate": 1,
                   "capacity": float(cfg.get("capacity_cooldown_min", 0))}.get(kind, 0.5)
    state = {"quota": "quota", "invalid": "invalid", "rate": "rate",
             "capacity": "ok"}.get(kind, "transient")
    until = now + minutes * 60
    if kind == "capacity":
        # Keep account selectable; detail only for observability.
        until = 0
        state = "ok"
    if kind == "quota":
        official = retry_epoch(err_text)
        if official > until:
            until = official
    raw = re.sub(r"sk-[A-Za-z0-9_\-]{8,}", "sk-…", str(err_text or "")).replace("\n", " ")
    sig = auth_signal(raw)
    # Put signal first so [:160] truncation cannot hide token_revoked behind Reconnecting noise.
    if sig:
        rest = raw
        # avoid duplicating the same token at the front
        if rest.lower().startswith(sig.lower()):
            detail = rest[:160]
        else:
            detail = f"{sig} | {rest}"[:160]
    else:
        detail = raw[:160]
    with _locked_status() as st:
        info = st.setdefault("accounts", {}).setdefault(name, {})
        stored = float(info.get("until") or 0)
        if kind in ("quota", "invalid") and stored > until and info.get("state") in ("quota", "invalid"):
            until = stored
            state = info.get("state") or state
        info["state"] = state
        info["until"] = until
        info["last_error"] = now
        info["detail"] = detail
        if kind in ("quota", "invalid"):
            _drop_thread_pins(st, name)
    refresh_table(cfg)
    # HARD 2026-10-28: after writing invalid/hung, reconcile immediately — do not wait for pull.
    # Confirmed RT invalidate is kept when ECS is stale; soft false reds clear if ECS healthy.
    if kind == "invalid" and not _on_ecs_authority():
        try:
            reconcile_status_with_ecs(name, caller="record_error", force=True)
        except Exception as exc:
            print(f"[reconcile] record_error warn: {exc!r}", flush=True)
    return kind


def usage_snapshot(auth_path: str) -> dict:
    """Official Codex usage for this login. Empty dict on failure."""
    ident = read_login(auth_path)
    with open(auth_path, encoding="utf-8") as f:
        token = (json.load(f).get("tokens") or {}).get("access_token") or ""
    if not token:
        return {}
    req = urllib.request.Request(
        "https://chatgpt.com/backend-api/wham/usage",
        headers={
            "Authorization": f"Bearer {token}",
            "ChatGPT-Account-Id": ident.get("account_id") or "",
            "Accept": "application/json",
            "User-Agent": "codex-cli",
        },
    )
    proxy = os.environ.get("https_proxy") or "http://127.0.0.1:7890"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    with opener.open(req, timeout=20) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    window = (data.get("rate_limit") or {}).get("primary_window") or {}
    return {
        "plan": data.get("plan_type") or ident.get("plan") or "",
        "used_percent": window.get("used_percent"),
        "limit_reached": bool((data.get("rate_limit") or {}).get("limit_reached")),
        "allowed": bool((data.get("rate_limit") or {}).get("allowed", True)),
        "reset_at": float(window.get("reset_at") or 0),
    }


def fmt(ts) -> str:
    """MM-DD HH:MM in Asia/Shanghai, or '-' when missing."""
    try:
        ts = float(ts or 0)
    except (TypeError, ValueError):
        return "-"
    if ts <= 0:
        return "-"
    return datetime.fromtimestamp(ts, TZ).strftime("%m-%d %H:%M")



def _sync_script(script: str, name: str | None = None, timeout: int = 90) -> bool:
    """Run bin/pull_auth_from_server.sh or push_auth_to_server.sh. Best-effort."""
    import subprocess
    path = os.path.join(DIR, "bin", script)
    if not os.path.isfile(path):
        return False
    cmd = [path]
    if name:
        cmd.append(str(name))
    try:
        proc = subprocess.run(
            cmd,
            cwd=DIR,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=os.environ.copy(),
        )
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "")[-400:]
            print(f"[chatgpt-pool] {script} failed rc={proc.returncode}: {err}", flush=True)
            return False
        return True
    except Exception as exc:
        print(f"[chatgpt-pool] {script} error: {exc!r}", flush=True)
        return False


def is_auth_valid(name: str, margin_sec: float = 1800.0) -> bool:
    """Check if local auth.json has an access_token that is not expiring within margin_sec."""
    try:
        auth_f = os.path.join(DIR, "homes", name, "auth.json")
        if not os.path.isfile(auth_f) or os.path.getsize(auth_f) < 500:
            return False
        with open(auth_f, "r", encoding="utf-8") as f:
            data = json.load(f)
        at = (data.get("tokens") or {}).get("access_token", "")
        if at and "." in at:
            p = at.split(".")[1]
            p += "=" * (-len(p) % 4)
            payload = json.loads(base64.urlsafe_b64decode(p))
            exp = payload.get("exp", 0)
            if exp - time.time() > margin_sec:
                return True
    except Exception:
        pass
    return False


def auth_fingerprint(name: str) -> str:
    """sha256 of local auth.json. Empty when missing. Does not log the file."""
    path = os.path.join(home(name), "auth.json")
    try:
        data = open(path, "rb").read()
    except OSError:
        return ""
    return hashlib.sha256(data).hexdigest()


def _local_auth_suspect(name: str) -> bool:
    """True when local status already says the login is dead. JWT exp is not proof."""
    info = (read_status().get("accounts") or {}).get(name) or {}
    if str(info.get("state") or "") == "invalid":
        return True
    return confirmed_auth_invalid(info)


# Codex refuses to load auth.json when refresh_token is absent. This value is
# not an OpenAI refresh token. If the CLI presents it, OpenAI rejects it and
# the ECS ticket stays valid.
LOCAL_RT_PLACEHOLDER = "local-no-refresh"


def real_refresh_token(value: str) -> bool:
    rt = (value or "").strip()
    return len(rt) >= 80 and rt != LOCAL_RT_PLACEHOLDER


def strip_local_refresh_tokens(name: str | None = None) -> int:
    # HARD 2026-11-25 雷神 Codex: keep real RT locally so Codex can refresh AT.
    # ECS remains SoT; hourly pull still overwrites homes from ECS first.
    if os.environ.get("CHATGPT_KEEP_LOCAL_RT") == "1":
        return 0
    """Replace local refresh_token with a placeholder.

    ECS keeps the only real refresh token and rotates it. Codex on a PC still
    needs the field present so it can read the access token, but the value must
    not be the live ticket. OpenAI invalidates a refresh token after one use.
    """
    if name:
        names = [name]
    else:
        try:
            names = sorted(os.listdir(HOMES))
        except OSError:
            return 0
    changed = 0
    for acct in names:
        path = os.path.join(home(acct), "auth.json")
        if not os.path.isfile(path):
            continue
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            continue
        tokens = data.get("tokens")
        if not isinstance(tokens, dict) or "access_token" not in tokens:
            try:
                os.chmod(path, 0o444)
            except OSError:
                pass
            continue
        if tokens.get("refresh_token") != LOCAL_RT_PLACEHOLDER:
            tokens["refresh_token"] = LOCAL_RT_PLACEHOLDER
            tmp = path + ".strip"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f)
            os.replace(tmp, path)
            changed += 1
        try:
            os.chmod(path, 0o444)
        except OSError:
            pass
    return changed


def pull_auth_from_server(name: str | None = None, max_age_sec: float = 86400.0, force: bool = False) -> bool:
    """Pull auth from ECS before local Codex use. name=None pulls all homes.

    Skip the network only when this account is not already marked invalid and the
    local access token is still inside its JWT window, or the file is younger than
    max_age_sec. force=True always pulls. A server-side token_revoked can happen
    while the local JWT exp is still in the future, so that cache must not apply
    once the account is suspect.

    Local copies never keep refresh_token. The shell pull downloads the full ECS
    file, then this function removes the refresh token again.
    """
    strip_local_refresh_tokens(name)
    if name and not force and not _local_auth_suspect(name):
        if is_auth_valid(name):
            return True
        auth_f = os.path.join(DIR, "homes", name, "auth.json")
        if os.path.isfile(auth_f) and os.path.getsize(auth_f) >= 1000:
            age = time.time() - os.path.getmtime(auth_f)
            if age < max_age_sec:
                return True
    ok = _sync_script("pull_auth_from_server.sh", name)
    strip_local_refresh_tokens(name)
    return ok


def push_auth_to_server(name: str | None = None) -> bool:
    """HARD 2026-10-27: PCs must not push ChatGPT auth in daily use.

    Dual push/Codex rewrite causes refresh_token_invalidated.
    Captain OAuth seed only: set CHATGPT_ALLOW_PUSH=1 then call script.
    """
    if os.environ.get("CHATGPT_ALLOW_PUSH") != "1":
        raise RuntimeError(
            "FORBIDDEN: PC/雷神禁止 push ChatGPT auth.json；日常只 pull。"
            "队长 OAuth 播种：CHATGPT_ALLOW_PUSH=1。权威源 ECS /opt/chatgpt-pool。"
        )
    ok = _sync_script("push_auth_to_server.sh", name)
    if ok and name:
        clear_status_after_seed(name)
    # The seed file on disk still has the refresh token. Drop it after a
    # successful upload so this PC cannot rotate the ticket ECS just stored.
    if ok:
        strip_local_refresh_tokens(name)
    return ok


def refresh_table(cfg=None) -> list[dict]:
    """Status table with agy-style traffic lights + reset time."""
    cfg = cfg or load_config()
    st = read_status()
    now = time.time()
    today = datetime.now(TZ).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    rows = []
    for a in cfg.get("accounts", []):
        name = a["name"]
        info = st.get("accounts", {}).get(name, {})
        until = float(info.get("until") or 0)
        reset_at = float(info.get("reset_at") or 0)
        state = info.get("state") or "ok"
        used = info.get("used_percent")
        # Display-only: 100% used with no cooldown still shows as quota
        if (
            a.get("enabled", True)
            and used is not None
            and float(used) >= 100
            and until <= now
            and state not in ("invalid", "disabled")
        ):
            state = "quota"
            if reset_at > now:
                until = reset_at
        if not a.get("enabled", True):
            label = "⚪ 停用"
        elif until > now or state in ("quota", "invalid", "rate"):
            if state == "quota" or (used is not None and float(used) >= 100):
                base = "🔴 额度用尽"
            elif state == "invalid":
                base = "🔴 需登录"
            elif state == "rate":
                base = "🟡 限流"
            else:
                base = "🟡 冷却"
            label = f"{base} 至 {fmt(until)}" if until > now else base
        else:
            label = "🟢 正常"
        last_ok = info.get("last_ok")
        if until > now:
            reset_col = fmt(until)
        elif reset_at > 0:
            reset_col = fmt(reset_at)
        else:
            reset_col = "-"
        rows.append({
            "account": name,
            "email": a.get("email") or "",
            "plan": a.get("plan") or "",
            "state": label,
            "today": len([t for t in (info.get("turns") or []) if t >= today]),
            "used": "" if used is None else f"{used}%",
            "reset": reset_col,
            "last_ok": fmt(last_ok) if last_ok else "-",
            "detail": info.get("detail") or "",
        })
    with _locked_status() as locked:
        locked["table"] = rows
    return rows
