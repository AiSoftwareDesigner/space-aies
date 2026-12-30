#!/usr/bin/env python3
"""Cursor multi-account pool management (stdlib only).

Layout under bots/cursor/:
- config.json: account list (`name`, `email`, `membership_type`, `enabled`, `note`), `active`, `strategy`
- state/accounts-status.json: pool health & cooldown ledger (`ok`, `quota`, `invalid`, `disabled`)
- accounts/<acct>/auth.json: snake_case account auth metadata (Cockpit & desktop switch compatible)
- homes/<acct>/cursor/auth.json: camelCase XDG_CONFIG_HOME auth.json (`accessToken`, `refreshToken`)
  respected natively by `/home/ubuntu/.local/bin/cursor-agent` (`--xdg-config-home` / `XDG_CONFIG_HOME`)
- homes/<acct>/cursor/meta.json: optional `api_key` / `session_token` (chmod 600, never logged)
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from typing import Any

DIR = Path(__file__).resolve().parent
CONFIG = DIR / "config.json"
STATUS = DIR / "state/accounts-status.json"

QUOTA_RE = re.compile(r"quota|usage.?limit|slow.?request|fast.?request|429|rate.?limit|exceeded|limit reached", re.I)
AUTH_RE = re.compile(r"unauthorized|not logged in|invalid.?token|session.?expired|401|403|login required", re.I)


def load_config() -> dict[str, Any]:
    try:
        cfg = json.loads(CONFIG.read_text(encoding="utf-8")) if CONFIG.is_file() else {}
    except Exception:
        cfg = {}
    if not isinstance(cfg, dict):
        cfg = {}
    cfg.setdefault("accounts", [])
    cfg.setdefault("strategy", "balance")
    cfg.setdefault("quota_cooldown_min", 180)
    cfg.setdefault("invalid_cooldown_min", 360)
    return cfg


def save_config(cfg: dict[str, Any]) -> None:
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, CONFIG)


def _default_status() -> dict[str, Any]:
    return {"accounts": {}, "current": "", "updated_at": int(time.time())}


def read_status() -> dict[str, Any]:
    try:
        st = json.loads(STATUS.read_text(encoding="utf-8")) if STATUS.is_file() else _default_status()
    except Exception:
        st = _default_status()
    if not isinstance(st, dict):
        st = _default_status()
    st.setdefault("accounts", {})
    return st


@contextmanager
def _locked_status():
    STATUS.parent.mkdir(parents=True, exist_ok=True)
    lock_p = STATUS.with_suffix(".json.lock")
    with lock_p.open("a+", encoding="utf-8") as lf:
        fcntl.flock(lf, fcntl.LOCK_EX)
        try:
            st = read_status()
            yield st
            tmp = STATUS.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")
            os.chmod(tmp, 0o600)
            os.replace(tmp, STATUS)
        finally:
            fcntl.flock(lf, fcntl.LOCK_UN)


def xdg_home(acct: str) -> Path:
    return DIR / "homes" / acct


def xdg_auth_file(acct: str) -> Path:
    return xdg_home(acct) / "cursor/auth.json"


def acct_auth_file(acct: str) -> Path:
    return DIR / "accounts" / acct / "auth.json"


def meta_file(acct: str) -> Path:
    return xdg_home(acct) / "cursor/meta.json"


def write_account_tokens(
    acct: str,
    *,
    email: str = "",
    access_token: str = "",
    refresh_token: str = "",
    session_token: str = "",
    api_key: str = "",
    auth_id: str = "",
    membership_type: str = "",
    subscription_status: str = "",
    sign_up_type: str = "Auth_0",
) -> None:
    """Persist tokens strictly isolated under accounts/<acct>/ & homes/<acct>/cursor/ (chmod 600)."""
    # Extract user::jwt components when only WorkosCursorSessionToken was supplied
    st = str(session_token or "").strip()
    if st and "::" in st and not access_token:
        uid_part, jwt_part = st.split("::", 1)
        if not auth_id:
            auth_id = uid_part.strip()
        access_token = jwt_part.strip()
        refresh_token = refresh_token or jwt_part.strip()

    if access_token or refresh_token:
        af = acct_auth_file(acct)
        af.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        existing_af = {}
        if af.is_file():
            try:
                existing_af = json.loads(af.read_text(encoding="utf-8"))
            except Exception:
                pass
        doc = {
            "email": email or existing_af.get("email") or "",
            "access_token": access_token or existing_af.get("access_token") or "",
            "refresh_token": refresh_token or existing_af.get("refresh_token") or access_token,
            "auth_id": auth_id or existing_af.get("auth_id") or "",
            "membership_type": membership_type or existing_af.get("membership_type") or "free",
            "subscription_status": subscription_status or existing_af.get("subscription_status") or "",
            "sign_up_type": sign_up_type or existing_af.get("sign_up_type") or "Auth_0",
        }
        tmp = af.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, af)

        xf = xdg_auth_file(acct)
        xf.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        xdoc = {
            "accessToken": doc["access_token"],
            "refreshToken": doc["refresh_token"],
        }
        xtmp = xf.with_suffix(".json.tmp")
        xtmp.write_text(json.dumps(xdoc, ensure_ascii=False, indent=2), encoding="utf-8")
        os.chmod(xtmp, 0o600)
        os.replace(xtmp, xf)

    if st or api_key:
        mf = meta_file(acct)
        mf.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        mdoc = {}
        if mf.is_file():
            try:
                mdoc = json.loads(mf.read_text(encoding="utf-8"))
            except Exception:
                mdoc = {}
        if st:
            mdoc["session_token"] = st
        if api_key:
            mdoc["api_key"] = api_key
        mtmp = mf.with_suffix(".json.tmp")
        mtmp.write_text(json.dumps(mdoc, ensure_ascii=False, indent=2), encoding="utf-8")
        os.chmod(mtmp, 0o600)
        os.replace(mtmp, mf)


def sync_xdg_from_account_auth(acct: str) -> Path | None:
    af = acct_auth_file(acct)
    xf = xdg_auth_file(acct)
    if af.is_file():
        try:
            doc = json.loads(af.read_text(encoding="utf-8"))
            at = str(doc.get("access_token") or doc.get("accessToken") or "").strip()
            rt = str(doc.get("refresh_token") or doc.get("refreshToken") or at).strip()
            if at or rt:
                xf.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
                xf.write_text(json.dumps({"accessToken": at, "refreshToken": rt}, indent=2), encoding="utf-8")
                os.chmod(xf, 0o600)
                return xf
        except Exception:
            pass
    if xf.is_file():
        return xf
    return None


def verify_session_token_me(session_token: str) -> tuple[bool, dict[str, Any] | str]:
    tok = urllib.parse.unquote(str(session_token or "").strip())
    if not tok:
        return False, "empty WorkosCursorSessionToken"
    req = urllib.request.Request(
        "https://cursor.com/api/auth/me",
        headers={
            "Cookie": f"WorkosCursorSessionToken={urllib.parse.quote(tok, safe='')}",
            "User-Agent": "Mozilla/5.0",
        },
    )
    proxy = os.environ.get("CURSOR_PROXY") or os.environ.get("HTTPS_PROXY") or "http://127.0.0.1:7890"
    handlers = [urllib.request.ProxyHandler({"http": proxy, "https": proxy})] if proxy else []
    opener = urllib.request.build_opener(*handlers)
    try:
        with opener.open(req, timeout=18) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
            if isinstance(data, dict) and (data.get("email") or data.get("sub")):
                return True, data
            return False, "unexpected /api/auth/me response"
    except urllib.error.HTTPError as exc:
        return False, f"HTTP {exc.code}"
    except Exception as exc:
        return False, str(exc)[:140]


def _cursor_agent_bin() -> str:
    return shutil.which("cursor-agent") or str(Path.home() / ".local/bin/cursor-agent")


def probe_account(acct_obj: dict[str, Any]) -> tuple[bool, str]:
    name = str(acct_obj.get("name") or "").strip()
    if not name:
        return False, "missing name"

    mf = meta_file(name)
    meta = {}
    if mf.is_file():
        try:
            meta = json.loads(mf.read_text(encoding="utf-8"))
        except Exception:
            meta = {}
    api_key = str(acct_obj.get("api_key") or meta.get("api_key") or "").strip()
    session_tok = str(meta.get("session_token") or "").strip()

    agent_bin = _cursor_agent_bin()
    xf = sync_xdg_from_account_auth(name)

    if (Path(agent_bin).is_file() or shutil.which(agent_bin)) and (api_key or xf is not None):
        env = dict(os.environ)
        env["XDG_CONFIG_HOME"] = str(xdg_home(name))
        if api_key:
            env["CURSOR_API_KEY"] = api_key
        else:
            env.pop("CURSOR_API_KEY", None)
        cmd = [agent_bin]
        if api_key:
            cmd.extend(["--api-key", api_key])
        cmd.append("status")
        try:
            r = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=18)
            out = (r.stdout or r.stderr or "").strip()
            if r.returncode == 0 and ("not logged in" not in out.lower()):
                return True, (out.splitlines()[0][:120] if out else "cursor-agent ok")
            if session_tok:
                ok_me, me_res = verify_session_token_me(session_tok)
                if ok_me and isinstance(me_res, dict):
                    return True, f"web auth ok ({me_res.get('email') or me_res.get('sub')})"
            return False, (out[:160] or f"cursor-agent rc={r.returncode}")
        except Exception as exc:
            return False, f"cursor-agent err: {exc}"

    if session_tok:
        ok_me, me_res = verify_session_token_me(session_tok)
        if ok_me and isinstance(me_res, dict):
            return True, f"web auth ok ({me_res.get('email') or me_res.get('sub')})"
        return False, str(me_res)

    if xf is not None:
        return True, "auth.json present"

    return False, "missing Cursor token or api_key"


def get_account(acct_name: str, cfg: dict[str, Any] | None = None) -> dict[str, Any] | None:
    cfg = cfg or load_config()
    for a in cfg.get("accounts") or []:
        if isinstance(a, dict) and a.get("name") == acct_name:
            return a
    return None


def record_ok(acct_name: str, detail: str = "ok") -> None:
    now = int(time.time())
    with _locked_status() as st:
        st.setdefault("accounts", {})[acct_name] = {
            "state": "ok",
            "until": 0,
            "last_ok": now,
            "updated": now,
            "detail": detail[:180],
        }


def record_error(acct_name: str, detail: str, cfg: dict[str, Any] | None = None) -> str:
    cfg = cfg or load_config()
    now = int(time.time())
    if QUOTA_RE.search(detail):
        state = "quota"
        cd = int(cfg.get("quota_cooldown_min") or 180) * 60
    elif AUTH_RE.search(detail):
        state = "invalid"
        cd = int(cfg.get("invalid_cooldown_min") or 360) * 60
    else:
        state = "cooldown"
        cd = 900
    with _locked_status() as st:
        rec = st.setdefault("accounts", {}).setdefault(acct_name, {})
        rec.update({"state": state, "until": now + cd, "updated": now, "last_error": detail[:180], "detail": detail[:180]})
    return state


def select_candidate(cfg: dict[str, Any] | None = None, preferred: str = "") -> str:
    cfg = cfg or load_config()
    st = read_status().get("accounts") or {}
    now = time.time()
    accts = [a for a in (cfg.get("accounts") or []) if isinstance(a, dict) and a.get("enabled", True)]
    if not accts:
        return ""
    if preferred:
        for a in accts:
            n = str(a.get("name") or "")
            if n == preferred:
                rec = st.get(n) or {}
                if float(rec.get("until") or 0) <= now and str(rec.get("state") or "ok") not in ("invalid", "disabled"):
                    return n
    active = str(cfg.get("active") or "").strip()
    ordered = sorted(
        accts,
        key=lambda a: (
            0 if str(a.get("name") or "") == active else 1,
            float((st.get(str(a.get("name") or "")) or {}).get("until") or 0),
        ),
    )
    for a in ordered:
        n = str(a.get("name") or "")
        rec = st.get(n) or {}
        if float(rec.get("until") or 0) <= now and str(rec.get("state") or "ok") in ("ok", "valid", "active", ""):
            return n
    return str(ordered[0].get("name") or "")
