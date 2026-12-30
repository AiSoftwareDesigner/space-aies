#!/usr/bin/env python3
"""One persistent Chrome --user-data-dir per Antigravity account.

Sticky Google browser sessions live under agy/chrome-profiles/<acct>.
This is separate from CLI oauth tokens under agy/homes/<acct>/...

NEED_LOGIN is derived from accounts-status.json (invalid / no token), not a
hardcoded list. profile_dir(acct) always creates/returns the directory so
login paths can isolate every account.
"""
from __future__ import annotations

import json
import os
import sys

DIR = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(DIR, "chrome-profiles")
STATUS = os.path.join(DIR, "state", "accounts-status.json")
CONFIG = os.path.join(DIR, "config.json")


def _load_json(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _email_for(acct: str) -> str:
    cfg = _load_json(CONFIG)
    for a in cfg.get("accounts") or []:
        if a.get("name") == acct:
            return (a.get("email") or a.get("note") or acct).strip()
    return acct


def need_login_accounts() -> dict[str, str]:
    """acct -> email/label for accounts that should re-OAuth.

    Criteria (any):
      - status state in invalid / need_login / logged_out / error
      - missing antigravity-oauth-token under homes/<acct>
    Ok accounts are omitted (do not force re-login).
    """
    st = _load_json(STATUS)
    accounts = st.get("accounts") or {}
    bad_states = {"invalid", "need_login", "logged_out", "error", "unauthenticated"}
    out: dict[str, str] = {}
    # Prefer status keys; also scan homes for token-less slots listed in config.
    names = set(accounts) | {a.get("name") for a in (_load_json(CONFIG).get("accounts") or []) if a.get("name")}
    for acct in sorted(n for n in names if n):
        info = accounts.get(acct) or {}
        state = str(info.get("state") or "").lower()
        tok = os.path.join(DIR, "homes", acct, ".gemini", "antigravity-cli", "antigravity-oauth-token")
        no_tok = not os.path.isfile(tok) or os.path.getsize(tok) < 40
        if state in bad_states or no_tok:
            # Skip explicitly ok with a real token
            if state in {"ok", "valid", "healthy"} and not no_tok:
                continue
            out[acct] = _email_for(acct)
    return out


# Back-compat alias used by older scripts/docs
@property
def _NEED_LOGIN_prop():
    return need_login_accounts()


def __getattr__(name: str):
    if name == "NEED_LOGIN":
        return need_login_accounts()
    raise AttributeError(name)


def profile_dir(acct: str, *, require_need_login: bool = False) -> str:
    """Return persistent Chrome user-data-dir for acct; create if missing.

    By default any acct may get a directory (login isolation).
    Pass require_need_login=True to refuse healthy accounts (legacy CLI).
    """
    if require_need_login and acct not in need_login_accounts():
        raise SystemExit(f"{acct} 当前状态正常且已有令牌，不建强制重登浏览器目录（可用 profile_dir(acct) 无此限制）")
    path = os.path.join(ROOT, acct)
    os.makedirs(path, mode=0o700, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass
    marker = os.path.join(path, "ACCOUNT.txt")
    if not os.path.exists(marker):
        with open(marker, "w", encoding="utf-8") as f:
            f.write(_email_for(acct) + "\n")
        try:
            os.chmod(marker, 0o600)
        except OSError:
            pass
    return path


def chrome_launch_args(acct: str) -> list[str]:
    """Args to pass to Google Chrome for an isolated persistent profile.

    Proxy: AGY_CHROME_PROXY (set by agy/ensure_login_proxies.sh).
    Residential login uses :18899 per telephone-code SOP; else Clash :7890.
    """
    ud = profile_dir(acct)
    args = [
        f"--user-data-dir={ud}",
        "--profile-directory=Default",
        "--no-first-run",
        "--no-default-browser-check",
    ]
    proxy = (os.environ.get("AGY_CHROME_PROXY") or "").strip()
    if proxy:
        args.append(f"--proxy-server={proxy}")
    return args


def main() -> None:
    if len(sys.argv) == 2 and sys.argv[1] in ("--need-login", "need-login"):
        for a, email in need_login_accounts().items():
            # print acct only on first field; email may be present for operator
            print(f"{a}\t{email}")
        return
    if len(sys.argv) != 2:
        raise SystemExit("usage: chrome_profile.py <acct> | --need-login")
    print(profile_dir(sys.argv[1]))


if __name__ == "__main__":
    main()
