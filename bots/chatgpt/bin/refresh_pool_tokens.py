#!/usr/bin/env python3
"""Refresh Codex ChatGPT refresh_tokens for every enabled pool account.

Why: OpenAI returns refresh_token_invalidated if the RT is revoked (new login
elsewhere, password change, or two copies of auth.json both rotate the RT).
Keep ONE writer (this script / ThinkBook pool homes only). Never refresh the
same auth.json from box and ThinkBook in parallel.

Exit 0 if all ok or only transient errors; exit 1 if any invalidated.
"""
from __future__ import annotations
import json, os, sys, time, urllib.parse, urllib.request, urllib.error, tempfile
from datetime import datetime
from zoneinfo import ZoneInfo
import socket

def _assert_ecs_only() -> None:
    """HARD 2026-10-27 Amanda: only ECS /opt/chatgpt-pool may refresh."""
    here = os.path.realpath(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    on_ecs = here == "/opt/chatgpt-pool" or os.environ.get("CHATGPT_POOL_PROXY") == "direct"
    if on_ecs:
        return
    print(
        "FORBIDDEN: refresh_pool_tokens.py ONLY on ECS /opt/chatgpt-pool. "
        "ThinkBook/雷神/box must NEVER refresh. "
        "禁止：仅 ECS 可刷 refresh_token；各 PC 只允许 pull。",
        flush=True,
    )
    raise SystemExit(2)



sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import pool as P

TZ = ZoneInfo("Asia/Shanghai")
TOKEN_URL = "https://auth.openai.com/oauth/token"
CLIENT_ID = "app_EMoamEEZ73f0CkXaXp7hrann"
LOG = os.path.join(P.DIR, "state", "keepalive", "refresh.log")
def _proxy_url() -> str | None:
    """Resolve HTTP(S) proxy for OAuth refresh.

    HARD 2026-10-28: ECS cron sets CHATGPT_POOL_PROXY=direct because this host
    has working direct egress and no local clash on :7890 (xray is inbound :443
    only). Honoring that flag avoids Errno 111 Connection refused since 10-27.
    ThinkBook/雷神 must never run this script (_assert_ecs_only).
    """
    mode = (os.environ.get("CHATGPT_POOL_PROXY") or "").strip().lower()
    if mode in ("direct", "off", "none", "0", "disable", "disabled"):
        return None
    if mode.startswith("http://") or mode.startswith("https://") or mode.startswith("socks"):
        return mode
    env = os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY") or ""
    if env.strip():
        return env.strip()
    # On ECS authority path default to direct (no clash). Elsewhere keep old default.
    here = os.path.realpath(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    if here == "/opt/chatgpt-pool":
        return None
    return "http://127.0.0.1:7890"


PROXY = _proxy_url()  # None => direct


def log(msg: str) -> None:
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    line = f"{datetime.now(TZ).isoformat()} {msg}"
    print(line, flush=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def refresh_one(path: str) -> tuple[str, str]:
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    tok = data.get("tokens") or {}
    rt = tok.get("refresh_token")
    if not rt:
        return "missing", "no refresh_token"
    body = urllib.parse.urlencode({
        "grant_type": "refresh_token",
        "refresh_token": rt,
        "client_id": CLIENT_ID,
    }).encode()
    req = urllib.request.Request(
        TOKEN_URL, data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded", "User-Agent": "codex-cli"},
    )
    if PROXY:
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": PROXY, "https": PROXY})
        )
    else:
        # Explicit empty ProxyHandler → urllib must not fall back to env proxy.
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=30) as resp:
            out = json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            err = json.loads(raw).get("error") or {}
            code = err.get("code") or ""
            msg = err.get("message") or raw[:200]
        except Exception:
            code, msg = "", raw[:200]
        if (
            code in ("refresh_token_invalidated", "refresh_token_reused", "token_revoked")
            or "session has ended" in msg.lower()
            or "try signing in again" in msg.lower()
        ):
            return "invalidated", f"{code}:{msg}"
        return "http_error", f"{e.code}:{code}:{msg}"
    except Exception as e:
        return "transient", f"{type(e).__name__}:{e}"

    new_tok = {
        "id_token": out.get("id_token") or tok.get("id_token"),
        "access_token": out.get("access_token") or tok.get("access_token"),
        "refresh_token": out.get("refresh_token") or rt,
        "account_id": tok.get("account_id") or "",
    }
    data["tokens"] = new_tok
    data["last_refresh"] = datetime.utcnow().isoformat() + "Z"
    # atomic replace
    fd, tmp = tempfile.mkstemp(prefix="auth.", suffix=".json", dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
            f.write("\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass
    return "ok", f"expires_in={out.get('expires_in')}"


def main() -> int:
    log(f"refresh start proxy={'direct' if not PROXY else PROXY}")
    cfg = P.load_config()
    bad = 0
    for a in cfg.get("accounts", []):
        if not a.get("enabled", True):
            continue
        name = a["name"]
        path = os.path.join(P.home(name), "auth.json")
        if not os.path.isfile(path):
            log(f"{name} skip no_auth")
            continue
        kind, detail = refresh_one(path)
        log(f"{name} {kind} {detail}")
        if kind == "invalidated":
            bad += 1
            P.record_error(name, f"refresh_token_invalidated {detail}", cfg)
        elif kind == "ok":
            # Keep accounts-status in sync: ok vs invalidated (ECS authority)
            P.clear_status_after_seed(name, cfg)
            with P._locked_status() as st:
                info = st.setdefault("accounts", {}).setdefault(name, {})
                info["last_ok"] = time.time()
                info["state"] = "ok"
                info["until"] = 0
                info["detail"] = ""
    # Mirror status snapshot for pull clients
    try:
        st = P.read_status()
        P._write_status(st, getattr(P, "STATUS_ECS", os.path.join(P.DIR, "state", "ecs-status.json")))
    except Exception:
        pass
    return 1 if bad else 0


if __name__ == "__main__":
    _assert_ecs_only()
    raise SystemExit(main())
