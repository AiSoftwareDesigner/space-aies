"""Claude account pool management (stdlib only).

Supports multi-key load balancing, health monitoring, auto-failover, and cooldown.
Config: claude/config.json (chmod 600)
Status: claude/state/accounts-status.json
"""
import fcntl
import json
import os
import re
import time
import urllib.request
import urllib.error
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.join(DIR, "config.json")
STATUS = os.path.join(DIR, "state", "accounts-status.json")
TZ = timezone(timedelta(hours=8))

QUOTA_RE = re.compile(
    r"quota|credit|balance|insufficient|budget|usage\s*limit|resource_exhausted|"
    r"额度不足|剩余额度|预扣费|用户额度",
    re.I,
)
RATE_RE = re.compile(r"\b429\b|too many requests|rate.?limit", re.I)
AUTH_RE = re.compile(
    r"authentication required|authentication failed|invalid.?(?:api.?key|key|token)|"
    r"unauthenticated|\b401\b|incorrect.?api.?key|"
    r"卡密已过期|卡密过期|card_token|不属于卡密|此 key 属于卡密",
    re.I,
)


def verdict(text: str) -> str:
    t = str(text or "")
    # Quota/billing before auth: litellm wraps 额度不足 as PermissionDeniedError.
    if QUOTA_RE.search(t):
        return "quota"
    if RATE_RE.search(t):
        return "rate"
    if AUTH_RE.search(t):
        return "invalid"
    return ""



def _duplicate_api_keys(cfg: dict) -> list[str]:
    """Return account-name groups that share the exact same api_key (假池化)."""
    by_key: dict[str, list[str]] = {}
    for a in cfg.get("accounts", []) or []:
        if not isinstance(a, dict) or not a.get("enabled", True):
            continue
        key = (a.get("api_key") or a.get("key") or "").strip()
        if not key:
            continue
        by_key.setdefault(key, []).append(str(a.get("name") or "?"))
    return [",".join(names) for names in by_key.values() if len(names) > 1]


def load_config() -> dict:
    try:
        with open(CONFIG, "r", encoding="utf-8") as f:
            cfg = json.load(f)
    except Exception:
        cfg = {}
    cfg.setdefault("accounts", [])
    cfg.setdefault("bindings", {"claude": [a["name"] for a in cfg.get("accounts", [])]})
    cfg.setdefault("strategy", "balance")
    cfg.setdefault("quota_cooldown_min", 180)
    cfg.setdefault("invalid_cooldown_min", 360)
    dups = _duplicate_api_keys(cfg)
    if dups:
        # Surface 假池化 so ops see single-key blast radius before pick storms.
        cfg["_duplicate_api_key_groups"] = dups
        try:
            import sys
            print(
                f"[claude.pool] WARN duplicate api_key groups: {dups}",
                file=sys.stderr,
            )
        except Exception:
            pass
    return cfg


def save_config(cfg: dict) -> None:
    tmp = CONFIG + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    os.chmod(tmp, 0o600)
    os.replace(tmp, CONFIG)


@contextmanager
def _locked_status():
    os.makedirs(os.path.dirname(STATUS), exist_ok=True)
    lock_file = STATUS + ".lock"
    with open(lock_file, "a") as lf:
        fcntl.flock(lf, fcntl.LOCK_EX)
        st = read_status()
        try:
            yield st
        finally:
            _write_status(st)
            fcntl.flock(lf, fcntl.LOCK_UN)


def read_status() -> dict:
    if not os.path.exists(STATUS):
        return {"accounts": {}, "assignments": {}, "table": []}
    try:
        with open(STATUS, "r", encoding="utf-8") as f:
            data = json.load(f)
            if isinstance(data, dict):
                data.setdefault("accounts", {})
                data.setdefault("assignments", {})
                data.setdefault("table", [])
                return data
    except Exception:
        pass
    return {"accounts": {}, "assignments": {}, "table": []}


def _write_status(st: dict) -> None:
    tmp = STATUS + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=2)
    os.replace(tmp, STATUS)


def is_available(acct_name: str, st: dict, now: float = None) -> bool:
    if now is None:
        now = time.time()
    info = st.get("accounts", {}).get(acct_name, {})
    state = info.get("state", "ok")
    until = info.get("until", 0)
    if state == "disabled":
        return False
    if until > now:
        return False
    return True


def get_account(name: str, cfg: dict = None) -> dict | None:
    if cfg is None:
        cfg = load_config()
    for a in cfg.get("accounts", []):
        if a.get("name") == name:
            return a
    return None


def candidates(cfg: dict = None, st: dict = None, now: float = None) -> list[str]:
    if cfg is None:
        cfg = load_config()
    if st is None:
        st = read_status()
    if now is None:
        now = time.time()

    cands = []
    for a in cfg.get("accounts", []):
        if not a.get("enabled", True):
            continue
        name = a.get("name")
        if is_available(name, st, now):
            cands.append(name)
    return cands


def pick(thread_ts: str = None, cfg: dict = None) -> dict | None:
    """Select the best account for the given thread_ts according to strategy."""
    if cfg is None:
        cfg = load_config()
    st = read_status()
    now = time.time()

    # 1. Thread stickiness
    if thread_ts:
        assigned = st.get("assignments", {}).get(str(thread_ts))
        if assigned and is_available(assigned, st, now):
            acct = get_account(assigned, cfg)
            if acct and acct.get("enabled", True):
                return acct

    # 2. Pick candidate
    cands = candidates(cfg, st, now)
    if not cands:
        # Fallback only for soft cooldown (rate/transient). Never force-pick
        # invalid/quota accounts — that creates 卡密已过期 retry storms.
        all_accts = [a.get("name") for a in cfg.get("accounts", []) if a.get("enabled", True)]
        soft = []
        for n in all_accts:
            info = st.get("accounts", {}).get(n, {})
            if info.get("state") in ("invalid", "quota_cooldown", "disabled"):
                continue
            soft.append(n)
        if not soft:
            return None
        soft.sort(key=lambda n: st.get("accounts", {}).get(n, {}).get("until", 0))
        chosen_name = soft[0]
    else:
        strategy = cfg.get("strategy", "balance")
        if strategy == "balance":
            # Pick account with lowest turn count / score
            def score(name):
                info = st.get("accounts", {}).get(name, {})
                turns = info.get("turns", [])
                # Count turns in last 1 hour
                recent = [t for t in turns if now - t < 3600]
                return len(recent)
            cands.sort(key=score)
            chosen_name = cands[0]
        else:
            chosen_name = cands[0]

    # Save assignment
    if thread_ts:
        with _locked_status() as locked_st:
            locked_st.setdefault("assignments", {})[str(thread_ts)] = chosen_name

    return get_account(chosen_name, cfg)


def record_ok(acct_name: str, cfg: dict = None) -> None:
    now = time.time()
    with _locked_status() as st:
        info = st.setdefault("accounts", {}).setdefault(acct_name, {})
        info["state"] = "ok"
        info["until"] = 0
        info["last_ok"] = now
        info["detail"] = ""
        turns = info.setdefault("turns", [])
        turns.append(now)
        # Keep last 50 turns
        if len(turns) > 50:
            info["turns"] = turns[-50:]
    refresh_table(cfg)


def record_error(acct_name: str, err_text: str, cfg: dict = None) -> None:
    if cfg is None:
        cfg = load_config()
    now = time.time()
    v = verdict(err_text)
    cooldown = 0
    state = "error"
    if v == "quota":
        cooldown = cfg.get("quota_cooldown_min", 180) * 60
        state = "quota_cooldown"
    elif v == "rate":
        cooldown = 60
        state = "rate_limit"
    elif v == "invalid":
        cooldown = cfg.get("invalid_cooldown_min", 360) * 60
        state = "invalid"
    else:
        cooldown = 30
        state = "transient"

    with _locked_status() as st:
        info = st.setdefault("accounts", {}).setdefault(acct_name, {})
        info["state"] = state
        info["until"] = now + cooldown
        info["last_error"] = now
        info["detail"] = (str(err_text or "")[:120]).replace("\n", " ")

    refresh_table(cfg)


def probe_account(acct: dict) -> tuple[bool, str]:
    """Test account against gateway /v1/models, Anthropic /v1/messages, or isolated OAuth HOME."""
    key = str(acct.get("key") or acct.get("api_key") or "").strip()
    if not key:
        try:
            import claude_login as _cl  # type: ignore
            return _cl._probe_oauth(str(acct.get("name") or ""))
        except Exception:
            pass
    base_url = acct.get("base_url", "http://llm.example.invalid:9000").rstrip("/")
    if "anthropic" in base_url or "api.anthropic.com" in base_url:
        url = f"{base_url}/v1/messages"
        payload = json.dumps({
            "model": acct.get("model", "deepseek-flash[1m]"),
            "max_tokens": 1,
            "messages": [{"role": "user", "content": "ping"}]
        }).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=payload,
            headers={
                "x-api-key": key,
                "Authorization": f"Bearer {key}",
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
            method="POST",
        )
    else:
        url = f"{base_url}/v1/models"
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {key}"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            if resp.status == 200:
                return True, "ok"
            return False, f"HTTP {resp.status}"
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")[:100]
        return False, f"HTTP {e.code}: {body}"
    except Exception as e:
        return False, str(e)[:100]


def probe_all() -> dict:
    cfg = load_config()
    results = {}
    now = time.time()
    for acct in cfg.get("accounts", []):
        name = acct.get("name")
        ok, detail = probe_account(acct)
        results[name] = (ok, detail)
        with _locked_status() as st:
            info = st.setdefault("accounts", {}).setdefault(name, {})
            if ok:
                info["state"] = "ok"
                info["until"] = 0
                info["last_ok"] = now
                info["detail"] = "probed"
            else:
                info["state"] = "invalid" if "401" in detail or "403" in detail else "error"
                info["until"] = now + 300
                info["last_error"] = now
                info["detail"] = detail
    refresh_table(cfg)
    return results


def refresh_table(cfg: dict = None) -> list[dict]:
    if cfg is None:
        cfg = load_config()
    st = read_status()
    now = time.time()
    today_start = datetime.now(TZ).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()

    rows = []
    for acct in cfg.get("accounts", []):
        name = acct.get("name")
        info = st.get("accounts", {}).get(name, {})
        state = info.get("state", "ok")
        until = info.get("until", 0)

        if not acct.get("enabled", True):
            st_text = "⚪ 已禁用"
        elif until > now:
            mins = int((until - now) / 60) + 1
            st_text = f"🟡 冷却中({mins}m)"
        elif state == "ok":
            st_text = "🟢 正常" if info.get("last_ok") else "⚪ 未使用"
        else:
            st_text = f"🔴 {state}"

        turns = info.get("turns", [])
        today_turns = len([t for t in turns if t >= today_start])
        recent_turns = len([t for t in turns if now - t < 3600])

        last_ok_str = datetime.fromtimestamp(info["last_ok"], TZ).strftime("%m-%d %H:%M") if info.get("last_ok") else "-"
        last_err_str = datetime.fromtimestamp(info["last_error"], TZ).strftime("%m-%d %H:%M") if info.get("last_error") else "-"

        rows.append({
            "account": name,
            "user": acct.get("user", ""),
            "note": acct.get("note", ""),
            "state": st_text,
            "today": today_turns,
            "score": recent_turns,
            "last_ok": last_ok_str,
            "last_error": last_err_str,
            "detail": info.get("detail", "")
        })

    with _locked_status() as locked_st:
        locked_st["table"] = rows
        locked_st["table_at"] = now
    return rows
