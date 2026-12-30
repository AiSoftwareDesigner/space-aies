"""Shared Slack Web API HTTP resilience (stdlib only).

Used by web-suite slackapi.py wrappers and acp_common.slack_api:
  - proxy (7890) then direct fallback when proxy is dead or a hop fails
  - finite retries + exponential backoff for IncompleteRead / SSL EOF / URLError / timeout
  - never retry Slack auth / scope hard errors
  - big-read methods (history/replies/...) cap + degrade limit on IncompleteRead
"""
from __future__ import annotations

import http.client
import json
import os
import socket
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_PROXY = "http://127.0.0.1:7890"
BIG_READ_METHODS = frozenset({
    "conversations.history",
    "conversations.replies",
    "users.conversations",
    "conversations.list",
    "search.messages",
})
NON_RETRYABLE_SLACK = frozenset({
    "invalid_auth",
    "not_authed",
    "account_inactive",
    "token_revoked",
    "token_expired",
    "invalid_token",
    "missing_scope",
    "not_allowed_token_type",
    "ekm_access_denied",
    "team_access_not_granted",
    "channel_not_found",
    "is_archived",
    "msg_too_long",
    "cannot_reply_to_message",
    "rate_limited",  # handled by caller / Slack Retry-After; don't tight-loop
})
_BACKOFF = (0.4, 1.0, 2.5, 5.0)


def proxy_url() -> str:
    return (
        os.environ.get("BOTS_PROXY")
        or os.environ.get("HTTPS_PROXY")
        or os.environ.get("https_proxy")
        or DEFAULT_PROXY
    )


def proxy_alive(url: str = "") -> bool:
    m = __import__("re").match(r"^\w+://([^:/]+):(\d+)", url or proxy_url())
    if not m:
        return True
    try:
        with socket.create_connection((m.group(1), int(m.group(2))), timeout=1.5):
            return True
    except OSError:
        return False


def _is_retryable(exc: BaseException) -> bool:
    if isinstance(exc, http.client.IncompleteRead):
        return True
    if isinstance(exc, http.client.RemoteDisconnected):
        return True
    if isinstance(exc, ssl.SSLError):
        return True
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return True
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code >= 500 or exc.code == 429
    if isinstance(exc, urllib.error.URLError):
        reason = getattr(exc, "reason", None)
        if isinstance(reason, (ssl.SSLError, TimeoutError, socket.timeout, ConnectionError,
                               http.client.IncompleteRead, http.client.RemoteDisconnected)):
            return True
        # generic network
        return True
    if isinstance(exc, (ConnectionError, BrokenPipeError, ConnectionResetError)):
        return True
    # OSError covers many socket failures; skip local filesystem-ish ones
    if isinstance(exc, OSError) and not isinstance(exc, (FileNotFoundError, PermissionError, IsADirectoryError)):
        return True
    return False


def _routes():
    """Yield (name, opener). Prefer proxy when the port answers; always keep direct."""
    out = []
    pu = proxy_url()
    if proxy_alive(pu):
        out.append((
            "proxy",
            urllib.request.build_opener(
                urllib.request.ProxyHandler({"http": pu, "https": pu})
            ),
        ))
    out.append(("direct", urllib.request.build_opener(urllib.request.ProxyHandler({}))))
    return out


def _cap_params(method: str, params: dict) -> dict:
    p = dict(params or {})
    if method in BIG_READ_METHODS:
        try:
            lim = int(p.get("limit") or 0)
        except (TypeError, ValueError):
            lim = 0
        if lim <= 0:
            p["limit"] = 50
        elif lim > 100:
            p["limit"] = 100
    return p


def _degrade_limit(params: dict) -> dict:
    p = dict(params)
    try:
        lim = int(p.get("limit") or 50)
    except (TypeError, ValueError):
        lim = 50
    p["limit"] = max(20, lim // 2)
    return p


def _log(msg: str) -> None:
    print(f"slack_http: {msg}", file=sys.stderr, flush=True)


def slack_call(
    token: str,
    method: str,
    params: dict | None = None,
    *,
    form: bool = False,
    get: bool = False,
    timeout: float = 30,
    max_attempts: int = 4,
    raise_on_exhaust: bool = False,
) -> dict:
    """POST/GET https://slack.com/api/<method> with proxy→direct + retries.

    Returns Slack JSON dict. On total failure:
      raise_on_exhaust=True  -> raise last exception (web relays)
      raise_on_exhaust=False -> {"ok": False, "error": "<ExcName>", ...} (ACP)
    """
    if not token:
        out = {"ok": False, "error": "no_token"}
        if raise_on_exhaust:
            raise RuntimeError("slack_call: no token")
        return out

    params = _cap_params(method, params or {})
    last_exc: BaseException | None = None
    last_body: dict = {}

    for attempt in range(max_attempts):
        routes = _routes()
        for route_name, opener in routes:
            url = "https://slack.com/api/" + method
            headers = {"Authorization": "Bearer " + token}
            data = None
            if get:
                url += "?" + urllib.parse.urlencode(params)
            elif form:
                data = urllib.parse.urlencode(params).encode()
                headers["Content-Type"] = "application/x-www-form-urlencoded"
            else:
                data = json.dumps(params).encode()
                headers["Content-Type"] = "application/json; charset=utf-8"
            req = urllib.request.Request(
                url, data=data, headers=headers, method="GET" if get else "POST"
            )
            try:
                with opener.open(req, timeout=timeout) as resp:
                    raw = resp.read()
                body = json.loads(raw.decode())
                if isinstance(body, dict) and body.get("ok") is False:
                    err = str(body.get("error") or "")
                    if err in NON_RETRYABLE_SLACK:
                        return body
                    # soft Slack errors (e.g. fatal_error, internal_error): retry
                    last_body = body
                    last_exc = RuntimeError(f"slack soft error: {err}")
                    _log(f"{method} {route_name} attempt={attempt+1} soft={err}")
                    continue
                if attempt or route_name != routes[0][0]:
                    _log(f"{method} ok via {route_name} attempt={attempt+1}")
                return body
            except Exception as exc:  # noqa: BLE001 — classified below
                last_exc = exc
                if not _is_retryable(exc):
                    _log(f"{method} {route_name} non-retryable {type(exc).__name__}: {exc}")
                    if raise_on_exhaust:
                        raise
                    return {
                        "ok": False,
                        "error": type(exc).__name__,
                        "error_detail": str(exc)[:240],
                    }
                _log(
                    f"{method} {route_name} attempt={attempt+1} "
                    f"{type(exc).__name__}: {str(exc)[:160]}"
                )
                if isinstance(exc, http.client.IncompleteRead) and method in BIG_READ_METHODS:
                    params = _degrade_limit(params)
                    _log(f"{method} degrade limit -> {params.get('limit')}")
                continue
        # exhausted routes this attempt
        if attempt + 1 < max_attempts:
            time.sleep(_BACKOFF[min(attempt, len(_BACKOFF) - 1)])

    if raise_on_exhaust and last_exc is not None:
        raise last_exc
    if last_body:
        return last_body
    return {
        "ok": False,
        "error": type(last_exc).__name__ if last_exc else "exhausted",
        "error_detail": (str(last_exc)[:240] if last_exc else "no attempt"),
    }


def post_json(url: str, payload: dict, headers: dict, timeout: float = 30):
    """Webhook / generic JSON POST with same proxy→direct resilience (no Slack auth)."""
    last_exc: BaseException | None = None
    body = json.dumps(payload).encode()
    for attempt in range(3):
        for route_name, opener in _routes():
            h = {"Content-Type": "application/json"}
            h.update(headers or {})
            req = urllib.request.Request(url, data=body, headers=h, method="POST")
            try:
                with opener.open(req, timeout=timeout) as resp:
                    return resp.status, resp.read(500).decode(errors="replace")
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                if not _is_retryable(exc):
                    raise
                _log(f"post_json {route_name} attempt={attempt+1} {type(exc).__name__}")
                continue
        time.sleep(_BACKOFF[min(attempt, len(_BACKOFF) - 1)])
    assert last_exc is not None
    raise last_exc
