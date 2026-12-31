#!/usr/bin/env python3
"""X (Twitter) Account Pool Plugin with Dual-Target Multi-Device Sealing.

Supports:
  - 3 onboarding sources: `gmail_sso`, `password_2fa`, `token_import` (+ `local_import`)
  - Multi-host sealing (`seals.hosts[host_id]`): `leishen` (vdesk/Chrome), `thinkbook` (DSH), custom hosts
  - Unified multi-phone sealing (`seals.phones[phone_id]`): `cloud:isolated` (Redroid 13 per-account container),
    `cloud:minimal` (shared Redroid :15556), `physical:<id>` / `physical_ts:<ip>` (LAN / Tailscale ADB via scrcpy)
  - Hard anti-risk rules: same pinned proxy across host & phone, single active-end lock per account,
    optional auto-sleep to cold state (0 MB RAM) after cloud phone snapshot.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import shlex
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any

_THIS_UI_DIR = str(Path(__file__).resolve().parent)
_SHARED_BOTS_DIR = str(Path(__file__).resolve().parent.parent / "bots/shared")
for _p in (_THIS_UI_DIR, _SHARED_BOTS_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import google_sso_vault as gsv  # noqa: E402
import seal_targets  # noqa: E402
import social_mobile_pool as social_mobile  # noqa: E402

try:
    import host_bridge_helper as host_bridge  # type: ignore
except Exception:
    host_bridge = None  # type: ignore

try:
    import scrcpy_bridge  # type: ignore
except Exception:
    scrcpy_bridge = None  # type: ignore

POOL_NAME = "x"
X_LOGIN_URL = "https://x.com/i/flow/login"
X_HOME_URL = "https://x.com/home"
X_PACKAGE = "com.twitter.android"
X_COOKIE_DOMAINS: tuple[str, ...] = (".x.com", "x.com", ".twitter.com", "twitter.com")
DEFAULT_POLICY: dict[str, Any] = {
    "auto_sleep_cloud_phone": True,
    "enforce_same_proxy": True,
    "exclusive_active_lock": True,
}

_X_OP_LOCK = threading.RLock()
_X_SEAL_LOCK = threading.RLock()
_X_SEAL_SESSIONS: dict[str, dict[str, Any]] = {}


def _is_temp_root(root: Path) -> bool:
    tmp_dir = tempfile.gettempdir()
    try:
        return str(root.resolve()).startswith(str(Path(tmp_dir).resolve()))
    except Exception:
        return str(root).startswith(tmp_dir)


def _atomic_save_json(path: Path, data: Any, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(raw)
        os.chmod(tmp_name, mode)
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def _load_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _bot_dir(root: Path) -> Path:
    return root / "bots" / POOL_NAME


def _config_path(root: Path) -> Path:
    return _bot_dir(root) / "config.json"


def _creds_path(root: Path) -> Path:
    return _bot_dir(root) / "credentials.json"


def _status_path(root: Path) -> Path:
    return _bot_dir(root) / "state" / "accounts-status.json"


def _profile_dir(root: Path, acct_name: str) -> Path:
    return _bot_dir(root) / "profiles" / acct_name


def _vault_session_path(root: Path, acct_name: str) -> Path:
    return _bot_dir(root) / "vault" / acct_name / "x_session.json"


def _load_config(root: Path) -> dict[str, Any]:
    raw = _load_json(_config_path(root), None)
    if not isinstance(raw, dict):
        return {"version": 1, "policy": dict(DEFAULT_POLICY), "accounts": []}
    pol = dict(DEFAULT_POLICY)
    if isinstance(raw.get("policy"), dict):
        pol.update(raw["policy"])
    accts = raw.get("accounts") if isinstance(raw.get("accounts"), list) else []
    return {"version": int(raw.get("version") or 1), "policy": pol, "accounts": accts}


def _save_config(root: Path, cfg: dict[str, Any]) -> None:
    _atomic_save_json(_config_path(root), cfg, mode=0o600)


def _load_all_creds(root: Path) -> dict[str, dict[str, Any]]:
    raw = _load_json(_creds_path(root), {})
    return raw if isinstance(raw, dict) else {}


def _save_all_creds(root: Path, creds: dict[str, dict[str, Any]]) -> None:
    _atomic_save_json(_creds_path(root), creds, mode=0o600)


def _load_status_map(root: Path) -> dict[str, dict[str, Any]]:
    raw = _load_json(_status_path(root), {})
    if isinstance(raw, dict) and isinstance(raw.get("accounts"), dict):
        return raw["accounts"]
    return {}


def _save_status_entry(root: Path, acct_name: str, **updates: Any) -> None:
    raw = _load_json(_status_path(root), {})
    accts = dict(raw.get("accounts")) if isinstance(raw, dict) and isinstance(raw.get("accounts"), dict) else {}
    cur = dict(accts.get(acct_name)) if isinstance(accts.get(acct_name), dict) else {}
    cur.update(updates)
    cur["updated_at"] = int(time.time())
    accts[acct_name] = cur
    _atomic_save_json(_status_path(root), {"accounts": accts}, mode=0o600)


def _sanitize_account_name(raw: str) -> str:
    s = str(raw or "").strip().lower()
    if s.startswith("@"):
        s = s[1:]
    if "@" in s:
        s = s.split("@", 1)[0]
    s = re.sub(r"[^a-z0-9._-]+", "_", s).strip("._-")
    if not s:
        s = f"acct_{int(time.time()) % 100000}"
    if not s[0].isalnum():
        s = f"x_{s}"
    if not s.startswith("x_") and len(s) <= 44:
        s = f"x_{s}"
    return s[:48]


def _normalize_handle(raw: str, fallback: str = "") -> str:
    h = str(raw or "").strip()
    if not h:
        h = str(fallback or "").strip()
    if not h:
        return ""
    if "@" in h and "." in h.split("@", 1)[-1]:
        h = h.split("@", 1)[0]
    h = h.lstrip("@").strip()
    return f"@{h}" if h else ""


def _ensure_seals_shape(acct_row: dict[str, Any]) -> dict[str, dict[str, Any]]:
    raw = acct_row.get("seals")
    if not isinstance(raw, dict):
        raw = {}
    hosts = raw.get("hosts") if isinstance(raw.get("hosts"), dict) else {}
    phones = raw.get("phones") if isinstance(raw.get("phones"), dict) else {}
    return {"hosts": dict(hosts), "phones": dict(phones)}


def _compute_totp(secret: str, now: float | None = None) -> dict[str, Any]:
    raw = re.sub(r"[\s\-]+", "", str(secret or "")).upper()
    if not raw:
        return {"available": False, "code": "", "remaining_sec": 0, "period": 30}
    try:
        pad = "=" * ((8 - len(raw) % 8) % 8)
        key = base64.b32decode(raw + pad, casefold=True)
        ts = int(time.time() if now is None else now)
        period = 30
        counter = ts // period
        digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
        offset = digest[-1] & 0x0F
        code_int = (struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF) % 1_000_000
        return {
            "available": True,
            "code": f"{code_int:06d}",
            "remaining_sec": period - (ts % period),
            "period": period,
        }
    except Exception:
        return {"available": False, "code": "", "remaining_sec": 0, "period": 30}


def _is_x_domain(host: str) -> bool:
    h = str(host or "").strip().lower().lstrip(".")
    return h in ("x.com", "twitter.com") or h.endswith(".x.com") or h.endswith(".twitter.com")


def _build_x_cookies_from_tokens(auth_token: str, ct0: str = "") -> list[dict[str, Any]]:
    now = int(time.time())
    exp = now + 365 * 86400
    cookies: list[dict[str, Any]] = []
    at = str(auth_token or "").strip()
    c0 = str(ct0 or "").strip()
    if not at:
        return cookies
    for dom in (".x.com", ".twitter.com"):
        cookies.append({
            "name": "auth_token",
            "value": at,
            "domain": dom,
            "path": "/",
            "expires": exp,
            "httpOnly": True,
            "secure": True,
            "sameSite": "None",
        })
        if c0:
            cookies.append({
                "name": "ct0",
                "value": c0,
                "domain": dom,
                "path": "/",
                "expires": exp,
                "httpOnly": False,
                "secure": True,
                "sameSite": "Lax",
            })
    return cookies


def _extract_tokens_from_cookies(cookies: list[dict[str, Any]]) -> tuple[str, str]:
    auth_token = ""
    ct0 = ""
    for c in cookies or []:
        if not isinstance(c, dict):
            continue
        nm = str(c.get("name") or "").strip()
        val = str(c.get("value") or "").strip()
        dom = str(c.get("domain") or "")
        if not val or (dom and not _is_x_domain(dom)):
            continue
        if nm == "auth_token":
            if not auth_token or "x.com" in dom:
                auth_token = val
        elif nm == "ct0":
            if not ct0 or "x.com" in dom:
                ct0 = val
    return auth_token, ct0


def _ensure_x_proxy(
    root: Path,
    acct_row: dict[str, Any],
    *,
    preferred_port: int = 0,
    preferred_node: str = "",
) -> tuple[int, str]:
    in_temp = _is_temp_root(root)
    existing_port = int(acct_row.get("proxy_port") or 0)
    existing_node = str(acct_row.get("proxy_node") or "").strip()
    email = str(acct_row.get("email") or "").strip()
    if preferred_port > 0:
        node = preferred_node
        if not node and not in_temp:
            try:
                node = str(gsv._load_clash_port_node_map().get(preferred_port) or "")
            except Exception:
                node = ""
        return int(preferred_port), node or existing_node

    if email and "@" in email and not in_temp:
        try:
            pin = gsv.resolve_pinned_proxy(
                root,
                email,
                auto_assign=True,
                preferred_port=existing_port,
                preferred_node=existing_node,
            )
            pt = int(pin.get("proxy_port") or 0)
            nd = str(pin.get("proxy_node") or "").strip()
            if pt > 0:
                return pt, nd or existing_node
        except Exception:
            pass

    if existing_port > 0:
        if not existing_node and not in_temp:
            try:
                existing_node = str(gsv._load_clash_port_node_map().get(existing_port) or "")
            except Exception:
                pass
        return existing_port, existing_node

    if in_temp:
        return 7890, existing_node or "test-local"

    try:
        ports = [p for p in gsv._listening_clash_ports() if p != 7890]
        if ports:
            cfg = _load_config(root)
            counts: dict[int, int] = {p: 0 for p in ports}
            for a in cfg.get("accounts") or []:
                if isinstance(a, dict):
                    ap = int(a.get("proxy_port") or 0)
                    if ap in counts:
                        counts[ap] += 1
            best = min(ports, key=lambda p: (counts.get(p, 0), p))
            nd_map = gsv._load_clash_port_node_map()
            return int(best), str(nd_map.get(best) or "")
    except Exception:
        pass
    return 7890, existing_node


def _inject_cookies_safe(prof_dir: Path, google_cookies: list[dict[str, Any]], x_cookies: list[dict[str, Any]]) -> bool:
    prof_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    ok = False
    try:
        gsv.inject_plaintext_cookies_v10(
            prof_dir,
            google_cookies or [],
            preserve_app_domains=X_COOKIE_DOMAINS,
            extra_app_cookies=x_cookies or None,
            flush_sqlite=True,
        )
        ok = True
    except Exception:
        pass
    # Always write storage_state.json sidecar so Playwright/extractors can recover cookies cleanly
    ss_path = prof_dir / "storage_state.json"
    existing = _load_json(ss_path, {})
    prev_cookies = existing.get("cookies") if isinstance(existing, dict) and isinstance(existing.get("cookies"), list) else []
    merged_map: dict[tuple[str, str, str], dict[str, Any]] = {}
    for c in prev_cookies + list(google_cookies or []) + list(x_cookies or []):
        if isinstance(c, dict) and c.get("name"):
            k = (str(c.get("domain") or ""), str(c.get("name") or ""), str(c.get("path") or "/"))
            merged_map[k] = c
    _atomic_save_json(
        ss_path,
        {
            "cookies": list(merged_map.values()),
            "origins": existing.get("origins", []) if isinstance(existing, dict) else [],
        },
        mode=0o600,
    )
    return ok


def _save_x_vault_session(
    root: Path,
    acct_name: str,
    *,
    cookies: list[dict[str, Any]],
    auth_token: str,
    ct0: str,
    host_id: str,
    proxy_port: int,
) -> None:
    _atomic_save_json(
        _vault_session_path(root, acct_name),
        {
            "account": acct_name,
            "auth_token": auth_token,
            "ct0": ct0,
            "cookies": cookies,
            "cookie_count": len(cookies),
            "host_id": host_id,
            "proxy_port": int(proxy_port or 0),
            "sealed_at": int(time.time()),
        },
        mode=0o600,
    )


def _find_account(cfg: dict[str, Any], acct_name: str) -> dict[str, Any] | None:
    for a in cfg.get("accounts") or []:
        if isinstance(a, dict) and str(a.get("name") or "") == acct_name:
            return a
    return None


def _sanitize_session(sess: dict[str, Any]) -> dict[str, Any]:
    return {
        "session_id": sess["session_id"],
        "account": sess["account"],
        "handle": sess.get("handle") or "",
        "email": sess.get("email") or "",
        "target_kind": sess["target_kind"],
        "target_id": sess["target_id"],
        "target_label": sess.get("target_label") or sess["target_id"],
        "target_short": sess.get("target_short") or sess["target_id"],
        "target_group": sess.get("target_group") or "",
        "viewer_target": sess.get("viewer_target") or "",
        "display": sess.get("display") or "",
        "adb_serial": sess.get("adb_serial") or "",
        "slot_id": sess.get("slot_id") or "",
        "phone_id": sess.get("phone_id") or "",
        "proxy_port": int(sess.get("proxy_port") or 0),
        "proxy_node": sess.get("proxy_node") or "",
        "app_mode": sess.get("app_mode") or "web",
        "auto_sleep_cloud": bool(sess.get("auto_sleep_cloud", True)),
        "status": sess.get("status") or "active",
        "step": int(sess.get("step") or 2),
        "message": sess.get("message") or "",
        "started_at": int(sess.get("started_at") or 0),
        "updated_at": int(sess.get("updated_at") or 0),
        "locked_target": str(sess.get("viewer_target") or "").startswith(("vdesk:", "emulator:", "phone:")),
    }


def _active_session_for_account(acct_name: str) -> dict[str, Any] | None:
    with _X_SEAL_LOCK:
        for s in _X_SEAL_SESSIONS.values():
            if s.get("account") == acct_name and s.get("status") == "active":
                return _sanitize_session(s)
    return None


def _build_public_account_row(
    root: Path,
    acct: dict[str, Any],
    cred: dict[str, Any],
    st_ent: dict[str, Any],
    *,
    live_sess: dict[str, Any] | None = None,
) -> dict[str, Any]:
    name = str(acct.get("name") or "")
    seals = _ensure_seals_shape(acct)
    host_sealed_count = sum(1 for v in seals["hosts"].values() if isinstance(v, dict) and str(v.get("status") or "").startswith("sealed"))
    phone_sealed_count = sum(1 for v in seals["phones"].values() if isinstance(v, dict) and str(v.get("status") or "").startswith("sealed"))
    has_pw = bool(cred.get("password"))
    has_totp = bool(cred.get("totp_secret"))
    has_at = bool(cred.get("auth_token"))
    has_ct0 = bool(cred.get("ct0"))
    src = str(acct.get("source") or "password_2fa")
    enabled = bool(acct.get("enabled", True))
    state = "disabled" if not enabled else ("ok" if (host_sealed_count > 0 or phone_sealed_count > 0) else "unsealed")
    return {
        "name": name,
        "handle": str(acct.get("handle") or f"@{name}"),
        "email": str(acct.get("email") or ""),
        "source": src,
        "enabled": enabled,
        "state": state,
        "note": str(acct.get("note") or ""),
        "proxy_port": int(acct.get("proxy_port") or 0),
        "proxy_node": str(acct.get("proxy_node") or ""),
        "device_template": str(acct.get("device_template") or "samsung_s23u"),
        "social_slot_id": str(acct.get("social_slot_id") or ""),
        "seals": seals,
        "host_sealed_count": host_sealed_count,
        "phone_sealed_count": phone_sealed_count,
        "dual_sealed": host_sealed_count > 0 and phone_sealed_count > 0,
        "has_password": has_pw,
        "has_totp": has_totp,
        "has_auth_token": has_at,
        "has_ct0": has_ct0,
        "active_lock": acct.get("active_lock"),
        "active_session": live_sess,
        "detail": str(st_ent.get("detail") or ""),
        "created_at": int(acct.get("created_at") or 0),
        "updated_at": int(acct.get("updated_at") or st_ent.get("updated_at") or 0),
    }


def read_x_pool_detail(
    root: Path,
    *,
    probe: bool = True,
    lite: bool = False,
    include_seal: bool = True,
) -> dict[str, Any]:
    cfg = _load_config(root)
    creds = _load_all_creds(root)
    st_map = _load_status_map(root)
    active_sessions = list_x_seal_sessions(root)
    sess_by_acct = {s["account"]: s for s in active_sessions if s.get("status") == "active"}

    rows: list[dict[str, Any]] = []
    for a in cfg.get("accounts") or []:
        if not isinstance(a, dict) or not a.get("name"):
            continue
        nm = str(a["name"])
        rows.append(
            _build_public_account_row(
                root,
                a,
                creds.get(nm) if isinstance(creds.get(nm), dict) else {},
                st_map.get(nm) if isinstance(st_map.get(nm), dict) else {},
                live_sess=sess_by_acct.get(nm),
            )
        )

    total = len(rows)
    enabled_cnt = sum(1 for r in rows if r["enabled"])
    host_sealed = sum(1 for r in rows if r["host_sealed_count"] > 0)
    phone_sealed = sum(1 for r in rows if r["phone_sealed_count"] > 0)
    dual_sealed = sum(1 for r in rows if r["dual_sealed"])
    available = sum(1 for r in rows if r["enabled"] and (r["host_sealed_count"] > 0 or r["phone_sealed_count"] > 0))
    unsealed = total - sum(1 for r in rows if r["host_sealed_count"] > 0 or r["phone_sealed_count"] > 0)

    return {
        "pool": POOL_NAME,
        "label": "X (Twitter) 账号池",
        "kind": "social+dual-seal",
        "unit": "",
        "active": f"双端 {dual_sealed} · 主机 {host_sealed} · 手机 {phone_sealed}" if total else "",
        "forbidden_cmds": [],
        "policy": cfg.get("policy") or dict(DEFAULT_POLICY),
        "accounts": rows,
        "summary": {
            "total": total,
            "enabled": enabled_cnt,
            "available": available,
            "ok": available,
            "sealed_hosts": host_sealed,
            "sealed_phones": phone_sealed,
            "dual_sealed": dual_sealed,
            "unsealed": unsealed,
            "cooldown": 0,
            "invalid": 0,
            "disabled": total - enabled_cnt,
        },
        "extra": {
            "x_stats": {
                "total": total,
                "host_sealed": host_sealed,
                "phone_sealed": phone_sealed,
                "dual_sealed": dual_sealed,
                "unsealed": unsealed,
            },
            "active_sessions": active_sessions,
        },
    }


def add_x_account(
    root: Path,
    *,
    name: str = "",
    handle: str = "",
    email: str = "",
    source: str = "password_2fa",
    password: str = "",
    totp_secret: str = "",
    auth_token: str = "",
    ct0: str = "",
    note: str = "",
    proxy_port: int = 0,
    proxy_node: str = "",
    device_template: str = "",
    cookies: list[dict[str, Any]] | None = None,
    seal_host_id: str = "",
) -> dict[str, Any]:
    with _X_OP_LOCK:
        cfg = _load_config(root)
        creds = _load_all_creds(root)
        clean_email = str(email or "").strip()
        clean_handle = _normalize_handle(handle, fallback=clean_email or name)
        acct_name = _sanitize_account_name(name or clean_handle or clean_email)
        src = str(source or "password_2fa").strip().lower()
        if src not in ("gmail_sso", "password_2fa", "token_import", "local_import"):
            src = "token_import" if auth_token else ("gmail_sso" if clean_email and not password else "password_2fa")

        existing = _find_account(cfg, acct_name)
        now = int(time.time())
        if existing is None:
            acct_row: dict[str, Any] = {
                "name": acct_name,
                "handle": clean_handle or f"@{acct_name}",
                "email": clean_email,
                "source": src,
                "enabled": True,
                "note": str(note or "").strip(),
                "proxy_port": 0,
                "proxy_node": "",
                "device_template": str(device_template or "samsung_s23u").strip() or "samsung_s23u",
                "social_slot_id": "",
                "active_lock": None,
                "seals": {"hosts": {}, "phones": {}},
                "created_at": now,
                "updated_at": now,
            }
            cfg["accounts"].append(acct_row)
        else:
            acct_row = existing
            if clean_handle:
                acct_row["handle"] = clean_handle
            if clean_email:
                acct_row["email"] = clean_email
            if source:
                acct_row["source"] = src
            if note:
                acct_row["note"] = str(note).strip()
            if device_template:
                acct_row["device_template"] = str(device_template).strip()
            acct_row["updated_at"] = now

        p_port, p_node = _ensure_x_proxy(root, acct_row, preferred_port=int(proxy_port or 0), preferred_node=proxy_node)
        acct_row["proxy_port"] = p_port
        acct_row["proxy_node"] = p_node

        c_ent = dict(creds.get(acct_name)) if isinstance(creds.get(acct_name), dict) else {}
        if password:
            c_ent["password"] = str(password)
        if totp_secret:
            c_ent["totp_secret"] = re.sub(r"\s+", "", str(totp_secret)).upper()

        at_val = str(auth_token or "").strip()
        ct0_val = str(ct0 or "").strip()
        x_cookies: list[dict[str, Any]] = list(cookies or [])
        if x_cookies and not at_val:
            at_val, ct0_ext = _extract_tokens_from_cookies(x_cookies)
            ct0_val = ct0_val or ct0_ext
        if at_val and not x_cookies:
            x_cookies = _build_x_cookies_from_tokens(at_val, ct0_val)

        if at_val:
            c_ent["auth_token"] = at_val
        if ct0_val:
            c_ent["ct0"] = ct0_val

        creds[acct_name] = c_ent
        _save_all_creds(root, creds)

        if at_val:
            host_id = str(seal_host_id or "leishen").strip().lower()
            host_meta = seal_targets.resolve_seal_target_meta(root, "host", host_id)
            if host_id == "leishen":
                _inject_cookies_safe(_profile_dir(root, acct_name), [], x_cookies)
            _save_x_vault_session(
                root,
                acct_name,
                cookies=x_cookies,
                auth_token=at_val,
                ct0=ct0_val,
                host_id=host_id,
                proxy_port=p_port,
            )
            seals = _ensure_seals_shape(acct_row)
            seals["hosts"][host_id] = {
                "host_id": host_id,
                "host_label": str(host_meta.get("short_label") or host_id),
                "status": "sealed",
                "has_auth_token": True,
                "has_ct0": bool(ct0_val),
                "cookie_count": len(x_cookies),
                "proxy_port": p_port,
                "sealed_at": now,
                "via": src,
            }
            acct_row["seals"] = seals
            _save_status_entry(root, acct_name, state="ok", detail=f"已固化到 {host_meta.get('short_label') or host_id} ({src})")
        else:
            _save_status_entry(root, acct_name, state="unsealed", detail="已入库，请选择固化到主机或手机")

        _save_config(root, cfg)
        pub = _build_public_account_row(root, acct_row, c_ent, _load_status_map(root).get(acct_name) or {})
        return {"ok": True, "pool": POOL_NAME, "account": acct_name, "entry": pub}


def delete_x_account(root: Path, acct_name: str, *, purge: bool = False) -> dict[str, Any]:
    with _X_OP_LOCK:
        # Cancel any live seal session first
        active = _active_session_for_account(acct_name)
        if active:
            try:
                cancel_x_seal_session(root, active["session_id"])
            except Exception:
                pass
        cfg = _load_config(root)
        target = _find_account(cfg, acct_name)
        if target is None:
            raise KeyError(f"账号 '{acct_name}' 不存在于 x 账号池")
        cfg["accounts"] = [a for a in cfg["accounts"] if not (isinstance(a, dict) and a.get("name") == acct_name)]
        _save_config(root, cfg)
        if purge:
            creds = _load_all_creds(root)
            if acct_name in creds:
                creds.pop(acct_name, None)
                _save_all_creds(root, creds)
            for p in (_profile_dir(root, acct_name), _vault_session_path(root, acct_name).parent):
                if p.is_dir():
                    shutil.rmtree(p, ignore_errors=True)
        return {"ok": True, "pool": POOL_NAME, "account": acct_name, "deleted": True, "purged": bool(purge)}


def mutate_x_account(root: Path, acct_name: str, action: str) -> dict[str, Any]:
    with _X_OP_LOCK:
        act = str(action or "").strip().lower()
        cfg = _load_config(root)
        target = _find_account(cfg, acct_name)
        if target is None:
            raise KeyError(f"账号 '{acct_name}' 不存在于 x 账号池")
        if act == "enable":
            target["enabled"] = True
        elif act == "disable":
            target["enabled"] = False
        elif act in ("reset", "release_lock"):
            target["active_lock"] = None
            active = _active_session_for_account(acct_name)
            if active:
                try:
                    cancel_x_seal_session(root, active["session_id"])
                except Exception:
                    pass
        else:
            raise ValueError(f"Unsupported x account action: {action}")
        target["updated_at"] = int(time.time())
        _save_config(root, cfg)
        return {"ok": True, "pool": POOL_NAME, "account": acct_name, "action": act}


def get_x_account_credentials(root: Path, acct_name: str, now: float | None = None) -> dict[str, Any]:
    cfg = _load_config(root)
    acct = _find_account(cfg, acct_name)
    if acct is None:
        raise KeyError(f"账号 '{acct_name}' 不存在于 x 账号池")
    cred = _load_all_creds(root).get(acct_name) or {}
    totp_info = _compute_totp(str(cred.get("totp_secret") or ""), now=now) if cred.get("totp_secret") else {
        "available": False, "code": "", "remaining_sec": 0, "period": 30
    }
    return {
        "ok": True,
        "pool": POOL_NAME,
        "account": acct_name,
        "username": str(acct.get("handle") or acct.get("email") or acct_name),
        "email": str(acct.get("email") or ""),
        "sources": ["x:credentials.json"] if cred else [],
        "has_password": bool(cred.get("password")),
        "password_masked": "••••••••••••" if cred.get("password") else "",
        "has_totp": bool(totp_info.get("available")),
        "totp": totp_info,
        "has_auth_token": bool(cred.get("auth_token")),
        "has_ct0": bool(cred.get("ct0")),
    }


def reveal_x_account_credentials(root: Path, acct_name: str) -> dict[str, Any]:
    cfg = _load_config(root)
    acct = _find_account(cfg, acct_name)
    if acct is None:
        raise KeyError(f"账号 '{acct_name}' 不存在于 x 账号池")
    cred = _load_all_creds(root).get(acct_name) or {}
    return {
        "ok": True,
        "pool": POOL_NAME,
        "account": acct_name,
        "handle": str(acct.get("handle") or ""),
        "username": str(acct.get("handle") or acct.get("email") or acct_name),
        "password": str(cred.get("password") or ""),
        "totp_secret": str(cred.get("totp_secret") or ""),
        "auth_token": str(cred.get("auth_token") or ""),
        "ct0": str(cred.get("ct0") or ""),
        "sources": ["x:credentials.json"],
        "auto_hide_sec": 30,
    }


def update_x_account_credentials(root: Path, acct_name: str, payload: dict[str, Any]) -> dict[str, Any]:
    with _X_OP_LOCK:
        cfg = _load_config(root)
        acct = _find_account(cfg, acct_name)
        if acct is None:
            raise KeyError(f"账号 '{acct_name}' 不存在于 x 账号池")
        creds = _load_all_creds(root)
        c_ent = dict(creds.get(acct_name)) if isinstance(creds.get(acct_name), dict) else {}

        if payload.get("handle") is not None:
            nh = _normalize_handle(str(payload.get("handle") or ""))
            if nh:
                acct["handle"] = nh
        if payload.get("email") is not None:
            acct["email"] = str(payload.get("email") or "").strip()
        if payload.get("note") is not None:
            acct["note"] = str(payload.get("note") or "").strip()
        if payload.get("proxy_port"):
            pt = int(payload["proxy_port"])
            if pt > 0:
                acct["proxy_port"] = pt
                if payload.get("proxy_node") is not None:
                    acct["proxy_node"] = str(payload.get("proxy_node") or "").strip()

        for k in ("password", "totp_secret", "auth_token", "ct0"):
            if k in payload and payload[k] is not None:
                v = str(payload[k]).strip()
                if k == "totp_secret":
                    v = re.sub(r"\s+", "", v).upper()
                c_ent[k] = v

        creds[acct_name] = c_ent
        _save_all_creds(root, creds)

        if payload.get("auth_token"):
            at_val = str(c_ent.get("auth_token") or "")
            ct0_val = str(c_ent.get("ct0") or "")
            x_cookies = _build_x_cookies_from_tokens(at_val, ct0_val)
            _inject_cookies_safe(_profile_dir(root, acct_name), [], x_cookies)
            _save_x_vault_session(
                root,
                acct_name,
                cookies=x_cookies,
                auth_token=at_val,
                ct0=ct0_val,
                host_id="leishen",
                proxy_port=int(acct.get("proxy_port") or 0),
            )
            seals = _ensure_seals_shape(acct)
            seals["hosts"]["leishen"] = {
                "host_id": "leishen",
                "host_label": "雷神主机",
                "status": "sealed",
                "has_auth_token": True,
                "has_ct0": bool(ct0_val),
                "cookie_count": len(x_cookies),
                "proxy_port": int(acct.get("proxy_port") or 0),
                "sealed_at": int(time.time()),
                "via": "manual_token",
            }
            acct["seals"] = seals

        acct["updated_at"] = int(time.time())
        _save_config(root, cfg)
        return {
            "ok": True,
            "pool": POOL_NAME,
            "account": acct_name,
            "entry": _build_public_account_row(root, acct, c_ent, _load_status_map(root).get(acct_name) or {}),
        }


def export_x_account_session(root: Path, acct_name: str) -> dict[str, Any]:
    cfg = _load_config(root)
    acct = _find_account(cfg, acct_name)
    if acct is None:
        raise KeyError(f"账号 '{acct_name}' 不存在于 x 账号池")
    cred = _load_all_creds(root).get(acct_name) or {}
    vault = _load_json(_vault_session_path(root, acct_name), {})
    if not isinstance(vault, dict):
        vault = {}
    at_val = str(vault.get("auth_token") or cred.get("auth_token") or "")
    ct0_val = str(vault.get("ct0") or cred.get("ct0") or "")
    cookies = vault.get("cookies") if isinstance(vault.get("cookies"), list) and vault.get("cookies") else _build_x_cookies_from_tokens(at_val, ct0_val)
    return {
        "ok": True,
        "pool": POOL_NAME,
        "account": acct_name,
        "handle": str(acct.get("handle") or ""),
        "email": str(acct.get("email") or ""),
        "proxy_port": int(acct.get("proxy_port") or 0),
        "proxy_node": str(acct.get("proxy_node") or ""),
        "auth_token": at_val,
        "ct0": ct0_val,
        "cookies": cookies,
        "seals": _ensure_seals_shape(acct),
    }


def import_sealed_gmails_to_x_pool(
    root: Path,
    emails: list[str] | None = None,
    *,
    only_sealed: bool = True,
) -> dict[str, Any]:
    in_tmp = _is_temp_root(root)
    gmail_rows: dict[str, dict[str, Any]] = {}

    try:
        import email_directory as _ed  # type: ignore
        ed_res = _ed.list_email_directory(root, scope="all")
        for row in (ed_res.get("emails") if isinstance(ed_res, dict) else []) or []:
            if not isinstance(row, dict) or row.get("provider") != "gmail":
                continue
            raw_e = str(row.get("canonical_email") or row.get("display_email") or row.get("email") or "").strip()
            if "@" not in raw_e:
                continue
            ce, _ = gsv.canonical_email(raw_e)
            if ce:
                gmail_rows[ce] = row
    except Exception:
        pass

    try:
        for vsum in gsv.list_vault_accounts_summary(root):
            em = str(vsum.get("email") or vsum.get("canonical_email") or "").strip()
            if "@" not in em:
                continue
            ce, _ = gsv.canonical_email(em)
            if ce and ce not in gmail_rows:
                gmail_rows[ce] = {
                    "canonical_email": ce,
                    "display_email": em,
                    "provider": "gmail",
                    "gmail_session": vsum,
                }
    except Exception:
        pass

    port_node_map: dict[int, str] = {}
    if not in_tmp:
        try:
            port_node_map = gsv._load_clash_port_node_map()
        except Exception:
            port_node_map = {}

    def _extract_candidate(ce: str, disp: str, row: dict[str, Any]) -> dict[str, Any]:
        gs = row.get("gmail_session") or row.get("seal_status") or {}
        p_port = int(gs.get("pinned_proxy_port") or row.get("pinned_proxy_port") or 0)
        p_node = str(gs.get("pinned_proxy_node") or row.get("pinned_proxy_node") or "").strip()
        if p_port <= 0 and not in_tmp:
            try:
                pin = gsv.resolve_pinned_proxy(root, ce, auto_assign=False)
                p_port = int(pin.get("proxy_port") or 0)
                p_node = p_node or str(pin.get("proxy_node") or "").strip()
            except Exception:
                pass
        if p_port > 0 and not p_node:
            p_node = str(port_node_map.get(p_port) or "").strip()
        return {
            "canonical_email": ce,
            "email": disp or ce,
            "proxy_port": p_port,
            "proxy_node": p_node,
        }

    requested_list = [str(e).strip() for e in (emails or []) if str(e).strip() and "@" in str(e)]
    candidates: list[dict[str, Any]] = []
    if requested_list:
        seen_req: set[str] = set()
        for raw_e in requested_list:
            ce, _ = gsv.canonical_email(raw_e)
            if not ce or ce in seen_req:
                continue
            seen_req.add(ce)
            row = gmail_rows.get(ce) or {}
            disp = str(row.get("display_email") or raw_e).strip()
            candidates.append(_extract_candidate(ce, disp, row))
    else:
        for ce, row in sorted(gmail_rows.items()):
            gs = row.get("gmail_session") or row.get("seal_status") or {}
            lvl = str(gs.get("seal_level") or gs.get("level") or "").strip().lower()
            if only_sealed and lvl != "sealed":
                try:
                    cks_probe, _ = gsv.load_master_vault_cookies(root, ce)
                    if not (cks_probe and gsv.summarize_google_cookies(cks_probe).get("valid_auth")):
                        continue
                except Exception:
                    continue
            disp = str(row.get("display_email") or ce).strip()
            candidates.append(_extract_candidate(ce, disp, row))

    cfg = _load_config(root)
    existing_canon: set[str] = set()
    for a in cfg.get("accounts") or []:
        if isinstance(a, dict) and a.get("email"):
            ce_ex, _ = gsv.canonical_email(str(a["email"]))
            if ce_ex:
                existing_canon.add(ce_ex)

    imported: list[str] = []
    skipped: list[str] = []
    for c in candidates:
        ce = c["canonical_email"]
        em = c["email"]
        if ce in existing_canon:
            skipped.append(em)
            continue
        res = add_x_account(
            root,
            email=em,
            handle=em.split("@", 1)[0],
            source="gmail_sso",
            proxy_port=int(c.get("proxy_port") or 0),
            proxy_node=str(c.get("proxy_node") or ""),
            note=f"导入自已固化 Gmail ({em})",
        )
        imported.append(res["account"])
        existing_canon.add(ce)

    return {
        "ok": True,
        "imported": imported,
        "imported_count": len(imported),
        "skipped": skipped,
        "skipped_count": len(skipped),
        "total_candidates": len(candidates),
    }


def _inspect_local_x_profile(prof_path: Path, host_id: str) -> dict[str, Any] | None:
    if not prof_path.is_dir():
        return None
    try:
        cookies, _stats = gsv.extract_profile_cookies_plaintext(prof_path, domain_filter=_is_x_domain)
    except Exception:
        cookies = []
    at_val, ct0_val = _extract_tokens_from_cookies(cookies)
    return {
        "id": f"{host_id}:{prof_path.name}",
        "host_id": host_id,
        "host_label": "雷神主机" if host_id == "leishen" else "ThinkBook",
        "name": prof_path.name,
        "path": str(prof_path),
        "cookie_count": len(cookies),
        "has_auth_token": bool(at_val),
        "has_ct0": bool(ct0_val),
    }


def discover_local_x_profiles(root: Path) -> dict[str, Any]:
    found: list[dict[str, Any]] = []
    local_candidates: list[Path] = [
        Path.home() / ".ai-social-mcp" / "x-profile",
        root / "bots" / "x" / "profiles" / "default",
    ]
    chrome_root = Path.home() / ".config" / "google-chrome"
    if chrome_root.is_dir():
        for d in sorted(chrome_root.iterdir()):
            if d.is_dir() and (d.name == "Default" or d.name.startswith("Profile ")):
                local_candidates.append(d)
    for cp in local_candidates:
        item = _inspect_local_x_profile(cp, "leishen")
        if item and (item["has_auth_token"] or (item["cookie_count"] > 0 and "google-chrome" not in str(cp))):
            found.append(item)

    if not _is_temp_root(root) and host_bridge is not None:
        tb_script = (
            "import glob, json, os, sqlite3, shutil, tempfile\n"
            "cands = [('x-profile', os.path.expanduser('~/.ai-social-mcp/x-profile'))]\n"
            "for d in sorted(glob.glob(os.path.expanduser('~/.config/google-chrome/*'))):\n"
            "    bn = os.path.basename(d)\n"
            "    if os.path.isdir(d) and (bn == 'Default' or bn.startswith('Profile ')):\n"
            "        cands.append((f'Chrome {bn}', d))\n"
            "out = []\n"
            "for label, p in cands:\n"
            "    if not os.path.isdir(p): continue\n"
            "    for rel in ('Cookies', 'Network/Cookies', 'Default/Cookies', 'Default/Network/Cookies'):\n"
            "        db = os.path.join(p, rel)\n"
            "        if not os.path.isfile(db): continue\n"
            "        tmp = tempfile.NamedTemporaryFile(delete=False); tmp.close()\n"
            "        try:\n"
            "            shutil.copy2(db, tmp.name)\n"
            "            con = sqlite3.connect(tmp.name)\n"
            "            rows = con.execute(\"SELECT name, host_key FROM cookies WHERE host_key LIKE '%x.com' OR host_key LIKE '%twitter.com'\").fetchall()\n"
            "            con.close()\n"
            "            has_at = any(r[0] == 'auth_token' for r in rows)\n"
            "            has_ct0 = any(r[0] == 'ct0' for r in rows)\n"
            "            if has_at or (len(rows) > 0 and 'google-chrome' not in p):\n"
            "                out.append({'name': label, 'path': p, 'db_path': db, 'cookie_count': len(rows), 'has_auth_token': has_at, 'has_ct0': has_ct0})\n"
            "            break\n"
            "        except Exception:\n"
            "            pass\n"
            "        finally:\n"
            "            try: os.unlink(tmp.name)\n"
            "            except Exception: pass\n"
            "print(json.dumps({'ok': True, 'profiles': out}, ensure_ascii=False))\n"
        )
        try:
            tb = host_bridge._run_thinkbook_py(tb_script, timeout_sec=12.0)
            for ent in (tb.get("profiles") if isinstance(tb, dict) else []) or []:
                found.append({
                    "id": f"thinkbook:{ent.get('name')}",
                    "host_id": "thinkbook",
                    "host_label": "ThinkBook",
                    "name": str(ent.get("name") or "x-profile"),
                    "path": str(ent.get("path") or ""),
                    "db_path": str(ent.get("db_path") or ""),
                    "cookie_count": int(ent.get("cookie_count") or 0),
                    "has_auth_token": bool(ent.get("has_auth_token")),
                    "has_ct0": bool(ent.get("has_ct0")),
                })
        except Exception:
            pass

    return {"ok": True, "profiles": found}


def import_local_x_profile(root: Path, selections: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    sels = selections if isinstance(selections, list) and selections else discover_local_x_profiles(root).get("profiles", [])
    imported: list[dict[str, Any]] = []
    errors: list[str] = []

    for sel in sels:
        if not isinstance(sel, dict):
            continue
        hid = str(sel.get("host_id") or "leishen").strip().lower()
        raw_path = str(sel.get("path") or "").strip()
        db_path = str(sel.get("db_path") or "").strip()
        label = str(sel.get("name") or "local_x").strip()
        try:
            if hid == "leishen":
                p = Path(raw_path).expanduser()
                cookies, _ = gsv.extract_profile_cookies_plaintext(p, domain_filter=_is_x_domain)
                at_val, ct0_val = _extract_tokens_from_cookies(cookies)
                res = add_x_account(
                    root,
                    name=f"x_local_{label}",
                    handle=str(sel.get("handle") or f"@{re.sub(r'[^a-zA-Z0-9_]+', '_', label)}"),
                    source="local_import",
                    auth_token=at_val,
                    ct0=ct0_val,
                    cookies=cookies,
                    seal_host_id="leishen",
                    note=f"采集自雷神本机 ({raw_path})",
                )
                imported.append(res["entry"])
            elif hid == "thinkbook" and host_bridge is not None and not _is_temp_root(root):
                extract_script = (
                    "import base64, json, os, sys\n"
                    "from pathlib import Path\n"
                    "args = json.loads(base64.b64decode(sys.argv[1]).decode('utf-8'))\n"
                    "sys.path.insert(0, os.path.expanduser('~/.local/bin'))\n"
                    "import host_companion as hc\n"
                    "db = Path(args.get('db_path') or '')\n"
                    "if not db.is_file():\n"
                    "    p = Path(args.get('path') or '').expanduser()\n"
                    "    for rel in ('Cookies', 'Network/Cookies', 'Default/Cookies', 'Default/Network/Cookies'):\n"
                    "        if (p / rel).is_file(): db = p / rel; break\n"
                    "cks = hc._fast_load_linux_chromium_cookies(db, ['x.com', 'twitter.com']) if db.is_file() else []\n"
                    "print(json.dumps({'ok': True, 'cookies': cks or []}, ensure_ascii=False))\n"
                )
                ext = host_bridge._run_thinkbook_py(
                    extract_script,
                    payload={"path": raw_path, "db_path": db_path},
                    timeout_sec=15.0,
                )
                cookies = ext.get("cookies") if isinstance(ext, dict) and isinstance(ext.get("cookies"), list) else []
                at_val, ct0_val = _extract_tokens_from_cookies(cookies)
                res = add_x_account(
                    root,
                    name=f"x_tb_{label}",
                    handle=str(sel.get("handle") or f"@tb_{re.sub(r'[^a-zA-Z0-9_]+', '_', label)}"),
                    source="local_import",
                    auth_token=at_val,
                    ct0=ct0_val,
                    cookies=cookies,
                    seal_host_id="thinkbook",
                    note=f"采集自 ThinkBook ({label})" if at_val else f"关联自 ThinkBook ({label})，未解密出 auth_token",
                )
                # If we extracted real auth_token from ThinkBook, also write into leishen host profile so both hosts have it ready
                if at_val:
                    _inject_cookies_safe(_profile_dir(root, res["account"]), [], cookies)
                imported.append(res["entry"])
        except Exception as exc:
            errors.append(f"{hid}:{label} -> {exc}")

    return {"ok": True, "imported": imported, "imported_count": len(imported), "errors": errors}


# ---------------------------------------------------------------------------
# Dual-Target Seal Sessions (Hosts x Phones)
# ---------------------------------------------------------------------------

def _find_chrome_binary() -> str:
    for cand in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser"):
        p = shutil.which(cand)
        if p:
            return p
    return ""


def _terminate_proc(proc: Any) -> None:
    if proc is None:
        return
    try:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=4)
            except Exception:
                proc.kill()
    except Exception:
        pass


def _release_vdesk_ticket(ticket: Any) -> None:
    if ticket is None:
        return
    try:
        import pools_helper as _pools  # type: ignore
        _pools.release_recovery_handoff(ticket)
    except Exception:
        pass


def _open_url_in_mobile_chrome(adb_bin: str, serial: str, url: str) -> None:
    if not adb_bin or not serial or not url:
        return
    try:
        subprocess.run(
            [adb_bin, "-s", serial, "shell", "pm disable-user --user 0 org.chromium.webview_shell >/dev/null 2>&1 || true"],
            capture_output=True,
            timeout=6,
        )
    except Exception:
        pass
    chrome_pkg = ""
    try:
        cp = subprocess.run(
            [adb_bin, "-s", serial, "shell", "pm", "list", "packages"],
            capture_output=True,
            text=True,
            timeout=6,
        )
        pkgs = cp.stdout or ""
        for cand in ("com.android.chrome", "org.chromium.chrome"):
            if f"package:{cand}" in pkgs:
                chrome_pkg = cand
                break
    except Exception:
        chrome_pkg = ""
    cmd = [adb_bin, "-s", serial, "shell", "am", "start", "-a", "android.intent.action.VIEW", "-d", url]
    if chrome_pkg:
        cmd.extend(["-p", chrome_pkg])
    subprocess.run(cmd, capture_output=True, timeout=10)


def list_x_seal_sessions(root: Path) -> list[dict[str, Any]]:
    with _X_SEAL_LOCK:
        items = [_sanitize_session(s) for s in _X_SEAL_SESSIONS.values() if s.get("status") == "active"]
    items.sort(key=lambda x: x.get("started_at") or 0, reverse=True)
    return items


def start_x_seal_session(
    root: Path,
    acct_name: str,
    *,
    target_kind: str,
    target_id: str,
    auto_sleep_cloud: bool = True,
    inject_gmail: bool = True,
) -> dict[str, Any]:
    kind = str(target_kind or "").strip().lower()
    tid = str(target_id or "").strip()
    if kind not in ("host", "phone"):
        raise ValueError(f"target_kind must be 'host' or 'phone', got: {target_kind}")
    if not tid:
        raise ValueError("target_id is required")

    with _X_OP_LOCK:
        cfg = _load_config(root)
        acct = _find_account(cfg, acct_name)
        if acct is None:
            raise KeyError(f"账号 '{acct_name}' 不存在于 x 账号池")

        # Enforce single-active-end lock: cleanly close any prior session for this account
        prev = _active_session_for_account(acct_name)
        if prev:
            cancel_x_seal_session(root, prev["session_id"])

        p_port, p_node = _ensure_x_proxy(root, acct)
        acct["proxy_port"] = p_port
        acct["proxy_node"] = p_node

        cred = _load_all_creds(root).get(acct_name) or {}
        t_meta = seal_targets.resolve_seal_target_meta(root, kind, tid)
        now = int(time.time())
        sid = f"xs_{uuid.uuid4().hex[:10]}"
        viewer_target = ""
        display = ""
        adb_serial = ""
        slot_id = ""
        phone_id = ""
        app_mode = "web"
        msg = ""
        proc = None
        vdesk_ticket = None
        thinkbook_job_id = ""

        if kind == "host":
            if tid == "leishen":
                prof_dir = _profile_dir(root, acct_name)
                google_cookies: list[dict[str, Any]] = []
                email = str(acct.get("email") or "").strip()
                if inject_gmail and email and "@" in email:
                    try:
                        google_cookies, _ = gsv.load_master_vault_cookies(root, email)
                    except Exception:
                        google_cookies = []
                x_cookies: list[dict[str, Any]] = []
                if cred.get("auth_token"):
                    x_cookies = _build_x_cookies_from_tokens(str(cred.get("auth_token")), str(cred.get("ct0") or ""))
                _inject_cookies_safe(prof_dir, google_cookies, x_cookies)

                if not _is_temp_root(root):
                    try:
                        import pools_helper as _pools  # type: ignore
                        ticket = _pools.enqueue_recovery_handoff(
                            job_id=sid,
                            job_kind="x_seal",
                            pool=POOL_NAME,
                            account=acct_name,
                            email=email,
                            reason=f"X 账号固化: {acct.get('handle') or acct_name}",
                            resource_key=f"x:{acct_name}",
                        )
                        if _pools.try_claim_recovery_handoff(ticket):
                            vdesk_ticket = ticket
                            display = str(ticket.get("display") or ":98")
                            viewer_target = str(ticket.get("target") or "recovery")
                        else:
                            _pools.cancel_recovery_handoff_waiter(ticket)
                            _pools.ensure_recovery_display()
                            display = getattr(_pools, "RECOVERY_DISPLAY", ":98")
                            viewer_target = "recovery"
                    except Exception:
                        display = ":98"
                        viewer_target = "recovery"

                    chrome_bin = _find_chrome_binary()
                    start_url = X_HOME_URL if cred.get("auth_token") else X_LOGIN_URL
                    if chrome_bin:
                        cmd = [
                            chrome_bin,
                            f"--user-data-dir={prof_dir}",
                            "--no-first-run",
                            "--no-default-browser-check",
                            "--disable-blink-features=AutomationControlled",
                            "--window-size=1280,820",
                            "--window-position=40,20",
                        ]
                        if p_port > 0:
                            cmd.append(f"--proxy-server=http://127.0.0.1:{p_port}")
                        cmd.append(start_url)
                        env = os.environ.copy()
                        env["DISPLAY"] = display
                        proc = subprocess.Popen(
                            cmd,
                            env=env,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            start_new_session=True,
                        )
                else:
                    display = ":98"
                    viewer_target = "recovery"
                msg = f"已在雷神主机拉起 X 登录窗口（代理 :{p_port}），登录进入 X 主页后点击「完成并写入固化」"

            elif tid == "thinkbook":
                viewer_target = "bot:thinkbook:display0"
                if not _is_temp_root(root) and host_bridge is not None:
                    try:
                        res = host_bridge.dsh_thinkbook_launch_login({
                            "pool": POOL_NAME,
                            "account": acct_name,
                            "email": str(acct.get("email") or ""),
                            "url": X_LOGIN_URL,
                            "proxy_url": f"http://127.0.0.1:{p_port}" if p_port > 0 else "",
                        })
                        thinkbook_job_id = str(res.get("job_id") or "")
                    except Exception:
                        try:
                            tb_prof = f"$HOME/.ai-social-mcp/x-profiles/{acct_name}"
                            px = f"--proxy-server=http://127.0.0.1:{p_port}" if p_port > 0 else ""
                            host_bridge.dsh_run_thinkbook(
                                ["bash", "-lc", f"mkdir -p {tb_prof} && (DISPLAY=:0 nohup google-chrome --user-data-dir={tb_prof} {px} {shlex.quote(X_LOGIN_URL)} >/dev/null 2>&1 &)"],
                                timeout_sec=12.0,
                            )
                        except Exception:
                            pass
                msg = f"已在 ThinkBook 拉起 X 登录画面（代理 :{p_port}），完成后点击「完成并写入固化」"
            else:
                viewer_target = str(t_meta.get("default_viewer_target") or "recovery")
                msg = f"已连接主机 {t_meta.get('name') or tid}，请在画面中完成 X 登录并点击固化"

        else:  # kind == "phone"
            if tid == "cloud:isolated":
                slot_id = str(acct.get("social_slot_id") or f"x_{acct_name}")
                slot_id = social_mobile._sanitize_slot_id(slot_id)
                sm_cfg = social_mobile._load_config(root)
                sm_exists = any(
                    isinstance(a, dict) and social_mobile._sanitize_slot_id(a.get("name", "")) == slot_id
                    for a in (sm_cfg.get("accounts") or [])
                )
                if not sm_exists:
                    social_mobile.add_social_account(
                        root,
                        name=slot_id,
                        platform="x",
                        handle=str(acct.get("handle") or acct_name),
                        email=str(acct.get("email") or ""),
                        password=str(cred.get("password") or ""),
                        totp_secret=str(cred.get("totp_secret") or ""),
                        proxy_port=p_port,
                        proxy_node=p_node,
                        device_template=str(acct.get("device_template") or "samsung_s23u"),
                        note=f"X 插件专属云手机 ({acct.get('handle') or acct_name})",
                    )
                acct["social_slot_id"] = slot_id
                launch_res = social_mobile.launch_social_slot(
                    root,
                    slot_id,
                    install_app=True,
                    open_app=True,
                    auto_inject_gmail=inject_gmail,
                )
                adb_serial = str(launch_res.get("adb_serial") or "")
                launched_app = bool(launch_res.get("launched_app"))
                app_mode = "app" if launched_app else "mobile_web"
                if not launched_app and adb_serial and not _is_temp_root(root):
                    adb_bin = social_mobile._adb_bin()
                    if adb_bin:
                        _open_url_in_mobile_chrome(adb_bin, adb_serial, X_LOGIN_URL)
                viewer_target = f"emulator:{slot_id}"
                mode_lbl = "X App" if app_mode == "app" else "手机 Chrome (x.com)"
                msg = f"专属云手机已就绪 · {mode_lbl} · 代理 :{p_port}，登录完成后点「完成并写入固化」"

            elif tid == "cloud:minimal":
                viewer_target = "emulator"
                app_mode = "mobile_web"
                if not _is_temp_root(root):
                    import pools_helper as _pools  # type: ignore
                    _pools.android_recovery_launch(root, proxy_port=p_port or 7890)
                    email = str(acct.get("email") or "").strip()
                    if inject_gmail and email:
                        try:
                            _pools.android_import_account_session(
                                root, pool=POOL_NAME, account=acct_name, email=email, target_url=X_LOGIN_URL, proxy_port=p_port or 7890
                            )
                        except Exception:
                            pass
                    adb_bin = social_mobile._adb_bin()
                    if adb_bin:
                        _open_url_in_mobile_chrome(adb_bin, "127.0.0.1:15556", X_LOGIN_URL)
                        adb_serial = "127.0.0.1:15556"
                msg = f"极简恢复手机已拉起（代理 :{p_port}），请在手机屏完成 X 登录并点击固化"

            elif tid.startswith("physical:") or tid.startswith("physical_ts:"):
                if scrcpy_bridge is None:
                    raise RuntimeError("scrcpy_bridge 模块不可用")
                if tid.startswith("physical_ts:"):
                    ip = tid.split(":", 1)[1].strip()
                    conn = scrcpy_bridge.connect_remote_phone(root, host=ip, port=5555)
                    phone_id = str((conn.get("phone") or {}).get("id") or conn.get("id") or "")
                    adb_serial = str((conn.get("phone") or {}).get("serial") or f"{ip}:5555")
                    tid = f"physical:{phone_id}" if phone_id else tid
                else:
                    phone_id = tid.split(":", 1)[1].strip()
                    _, adb_serial, _ = scrcpy_bridge.resolve_phone_target_serial(root, f"phone:{phone_id}")
                viewer_target = f"phone:{phone_id}" if phone_id else ""
                app_mode = "mobile_web"
                if adb_serial and not _is_temp_root(root):
                    adb_bin = social_mobile._adb_bin()
                    if adb_bin:
                        rc_p, out_p = 1, ""
                        try:
                            cp = subprocess.run(
                                [adb_bin, "-s", adb_serial, "shell", "pm", "list", "packages", X_PACKAGE],
                                capture_output=True, text=True, timeout=8,
                            )
                            rc_p, out_p = cp.returncode, cp.stdout or ""
                        except Exception:
                            pass
                        if rc_p == 0 and X_PACKAGE in out_p:
                            subprocess.run(
                                [adb_bin, "-s", adb_serial, "shell", "monkey", "-p", X_PACKAGE, "-c", "android.intent.category.LAUNCHER", "1"],
                                capture_output=True, timeout=8,
                            )
                            app_mode = "app"
                        else:
                            _open_url_in_mobile_chrome(adb_bin, adb_serial, X_LOGIN_URL)
                msg = f"已连接个人真机 {t_meta.get('short_label') or phone_id}，登录 X 后点击「完成并写入固化」"
            else:
                raise ValueError(f"Unsupported phone target_id: {tid}")

        sess: dict[str, Any] = {
            "session_id": sid,
            "account": acct_name,
            "handle": str(acct.get("handle") or acct_name),
            "email": str(acct.get("email") or ""),
            "target_kind": kind,
            "target_id": tid,
            "target_label": str(t_meta.get("name") or tid),
            "target_short": str(t_meta.get("short_label") or tid),
            "target_group": str(t_meta.get("group") or ""),
            "viewer_target": viewer_target,
            "display": display,
            "adb_serial": adb_serial,
            "slot_id": slot_id,
            "phone_id": phone_id,
            "proxy_port": p_port,
            "proxy_node": p_node,
            "app_mode": app_mode,
            "auto_sleep_cloud": bool(auto_sleep_cloud),
            "status": "active",
            "step": 2,
            "message": msg,
            "started_at": now,
            "updated_at": now,
            "_proc": proc,
            "_vdesk_ticket": vdesk_ticket,
            "_thinkbook_job_id": thinkbook_job_id,
        }
        with _X_SEAL_LOCK:
            _X_SEAL_SESSIONS[sid] = sess

        acct["active_lock"] = {
            "session_id": sid,
            "target_kind": kind,
            "target_id": tid,
            "target_short": sess["target_short"],
            "locked_at": now,
        }
        acct["updated_at"] = now
        _save_config(root, cfg)
        return {"ok": True, "session": _sanitize_session(sess)}


def complete_x_seal_session(
    root: Path,
    session_id: str,
    *,
    auto_sleep_cloud: bool | None = None,
    force_record: bool = False,
) -> dict[str, Any]:
    with _X_SEAL_LOCK:
        sess = _X_SEAL_SESSIONS.get(session_id)
    if not sess:
        raise KeyError(f"固化会话不存在或已过期: {session_id}")

    acct_name = sess["account"]
    kind = sess["target_kind"]
    tid = sess["target_id"]
    now = int(time.time())

    with _X_OP_LOCK:
        cfg = _load_config(root)
        acct = _find_account(cfg, acct_name)
        if acct is None:
            raise KeyError(f"账号 '{acct_name}' 不存在于 x 账号池")
        creds = _load_all_creds(root)
        c_ent = dict(creds.get(acct_name)) if isinstance(creds.get(acct_name), dict) else {}
        seals = _ensure_seals_shape(acct)
        p_port = int(acct.get("proxy_port") or sess.get("proxy_port") or 0)

        if kind == "host":
            cookies: list[dict[str, Any]] = []
            at_val = ""
            ct0_val = ""
            if tid == "leishen":
                prof_dir = _profile_dir(root, acct_name)
                try:
                    cookies, _ = gsv.extract_profile_cookies_plaintext(prof_dir, domain_filter=_is_x_domain)
                except Exception:
                    cookies = []
                at_val, ct0_val = _extract_tokens_from_cookies(cookies)
                if not at_val:
                    # Also check storage_state.json sidecar
                    ss = _load_json(prof_dir / "storage_state.json", {})
                    if isinstance(ss, dict) and isinstance(ss.get("cookies"), list):
                        cookies = [c for c in ss["cookies"] if isinstance(c, dict) and _is_x_domain(str(c.get("domain") or ""))]
                        at_val, ct0_val = _extract_tokens_from_cookies(cookies)
            elif tid == "thinkbook":
                tb_jid = str(sess.get("_thinkbook_job_id") or "")
                if tb_jid and host_bridge is not None and not _is_temp_root(root):
                    try:
                        cap = host_bridge.dsh_thinkbook_web_login_capture(tb_jid)
                        if isinstance(cap.get("cookies"), list):
                            cookies = [c for c in cap["cookies"] if isinstance(c, dict) and _is_x_domain(str(c.get("domain") or ""))]
                            at_val, ct0_val = _extract_tokens_from_cookies(cookies)
                    except Exception:
                        pass
                if not at_val:
                    at_val = str(c_ent.get("auth_token") or "")
                    ct0_val = str(c_ent.get("ct0") or "")

            if not at_val and not force_record:
                return {
                    "ok": False,
                    "needs_login": True,
                    "error": "尚未检测到 X 登录凭据 (auth_token)，请先在画面中完成登录进入 X 主页后再点击「完成并写入固化」",
                    "session": _sanitize_session(sess),
                }

            if at_val:
                c_ent["auth_token"] = at_val
            if ct0_val:
                c_ent["ct0"] = ct0_val
            creds[acct_name] = c_ent
            _save_all_creds(root, creds)
            if at_val:
                _save_x_vault_session(
                    root,
                    acct_name,
                    cookies=cookies or _build_x_cookies_from_tokens(at_val, ct0_val),
                    auth_token=at_val,
                    ct0=ct0_val,
                    host_id=tid,
                    proxy_port=p_port,
                )

            seals["hosts"][tid] = {
                "host_id": tid,
                "host_label": str(sess.get("target_short") or tid),
                "status": "sealed",
                "has_auth_token": bool(at_val),
                "has_ct0": bool(ct0_val),
                "cookie_count": len(cookies),
                "proxy_port": p_port,
                "sealed_at": now,
                "via": "remote_login",
            }
            _terminate_proc(sess.get("_proc"))
            _release_vdesk_ticket(sess.get("_vdesk_ticket"))

        else:  # phone
            if tid == "cloud:isolated":
                slot_id = str(sess.get("slot_id") or acct.get("social_slot_id") or "")
                snap_res = social_mobile.snapshot_social_slot(root, slot_id)
                snap_meta = snap_res.get("snapshot") if isinstance(snap_res, dict) else {}
                want_sleep = bool(sess.get("auto_sleep_cloud", True)) if auto_sleep_cloud is None else bool(auto_sleep_cloud)
                if want_sleep:
                    social_mobile.stop_social_slot(root, slot_id)
                    seal_status = "sealed_cold"
                else:
                    seal_status = "sealed"
                seals["phones"][tid] = {
                    "phone_id": tid,
                    "phone_label": str(sess.get("target_short") or "专属云手机"),
                    "group": "cloud",
                    "slot_id": slot_id,
                    "device_model": str(acct.get("device_template") or "samsung_s23u"),
                    "snapshot_mb": float((snap_meta or {}).get("snapshot_mb") or 0.0),
                    "app_mode": str(sess.get("app_mode") or "mobile_web"),
                    "proxy_port": p_port,
                    "status": seal_status,
                    "sealed_at": now,
                }
            elif tid == "cloud:minimal":
                if not _is_temp_root(root):
                    try:
                        import pools_helper as _pools  # type: ignore
                        _pools.android_capture_mobile_session(
                            root,
                            pool=POOL_NAME,
                            account=acct_name,
                            email=str(acct.get("email") or ""),
                            target_url=X_HOME_URL,
                        )
                    except Exception:
                        pass
                seals["phones"][tid] = {
                    "phone_id": tid,
                    "phone_label": str(sess.get("target_short") or "极简手机 :15556"),
                    "group": "cloud",
                    "proxy_port": p_port,
                    "status": "sealed",
                    "sealed_at": now,
                }
            else:
                seals["phones"][tid] = {
                    "phone_id": tid,
                    "phone_label": str(sess.get("target_short") or tid),
                    "group": "physical",
                    "serial": str(sess.get("adb_serial") or ""),
                    "app_mode": str(sess.get("app_mode") or "mobile_web"),
                    "proxy_port": p_port,
                    "status": "sealed",
                    "sealed_at": now,
                }

        acct["seals"] = seals
        acct["active_lock"] = None
        acct["updated_at"] = now
        _save_config(root, cfg)
        _save_status_entry(root, acct_name, state="ok", detail=f"已固化到 {sess.get('target_short') or tid}")

        with _X_SEAL_LOCK:
            sess["status"] = "completed"
            sess["step"] = 4
            sess["updated_at"] = now
            sess["message"] = f"已成功固化到 {sess.get('target_short') or tid}"
            _X_SEAL_SESSIONS.pop(session_id, None)

        pub = _build_public_account_row(root, acct, c_ent, _load_status_map(root).get(acct_name) or {})
        return {"ok": True, "session": _sanitize_session(sess), "account": pub}


def cancel_x_seal_session(root: Path, session_id: str) -> dict[str, Any]:
    with _X_SEAL_LOCK:
        sess = _X_SEAL_SESSIONS.pop(session_id, None)
    if not sess:
        return {"ok": True, "cancelled": False, "session_id": session_id}
    _terminate_proc(sess.get("_proc"))
    _release_vdesk_ticket(sess.get("_vdesk_ticket"))
    tb_jid = str(sess.get("_thinkbook_job_id") or "")
    if tb_jid and host_bridge is not None and not _is_temp_root(root):
        try:
            host_bridge.dsh_thinkbook_web_login_cancel(tb_jid)
        except Exception:
            pass
    acct_name = sess.get("account") or ""
    if acct_name:
        with _X_OP_LOCK:
            cfg = _load_config(root)
            acct = _find_account(cfg, acct_name)
            if acct and isinstance(acct.get("active_lock"), dict) and acct["active_lock"].get("session_id") == session_id:
                acct["active_lock"] = None
                acct["updated_at"] = int(time.time())
                _save_config(root, cfg)
    sess["status"] = "cancelled"
    return {"ok": True, "cancelled": True, "session": _sanitize_session(sess)}


def _escape_adb_text(text: str) -> str:
    return (
        str(text or "")
        .replace("\\", "\\\\")
        .replace(" ", "%s")
        .replace("&", "\\&")
        .replace("<", "\\<")
        .replace(">", "\\>")
        .replace("(", "\\(")
        .replace(")", "\\)")
        .replace("'", "\\'")
        .replace('"', '\\"')
        .replace(";", "\\;")
    )


def _send_text_to_session(root: Path, sess: dict[str, Any], text: str) -> None:
    if not text:
        raise ValueError("要填入的内容为空")
    if sess["target_kind"] == "host":
        disp = str(sess.get("display") or ":98")
        if _is_temp_root(root):
            return
        env = os.environ.copy()
        env["DISPLAY"] = disp
        subprocess.run(
            ["xdotool", "type", "--clearmodifiers", "--delay", "18", text],
            env=env,
            capture_output=True,
            timeout=10,
        )
    else:
        if _is_temp_root(root):
            return
        vt = str(sess.get("viewer_target") or "")
        if vt.startswith("phone:") and scrcpy_bridge is not None:
            scrcpy_bridge.dispatch_phone_input(root, vt, {"type": "text", "text": text})
            return
        adb_bin = social_mobile._adb_bin()
        serial = str(sess.get("adb_serial") or "")
        if adb_bin and serial:
            subprocess.run(
                [adb_bin, "-s", serial, "shell", "input", "text", _escape_adb_text(text)],
                capture_output=True,
                timeout=10,
            )


def x_seal_session_action(root: Path, session_id: str, action: str) -> dict[str, Any]:
    with _X_SEAL_LOCK:
        sess = _X_SEAL_SESSIONS.get(session_id)
    if not sess:
        raise KeyError(f"固化会话不存在或已过期: {session_id}")
    act = str(action or "").strip().lower()
    acct_name = sess["account"]
    cfg = _load_config(root)
    acct = _find_account(cfg, acct_name) or {}
    cred = _load_all_creds(root).get(acct_name) or {}

    if act == "fill_handle":
        handle = str(acct.get("handle") or acct.get("email") or acct_name).lstrip("@")
        _send_text_to_session(root, sess, handle)
        return {"ok": True, "action": act, "message": f"已填入账号：{handle}"}
    if act == "fill_password":
        pw = str(cred.get("password") or "")
        if not pw:
            raise ValueError("该账号尚未保存密码")
        _send_text_to_session(root, sess, pw)
        return {"ok": True, "action": act, "message": "已填入账号密码"}
    if act == "fill_totp":
        sec = str(cred.get("totp_secret") or "")
        if not sec:
            raise ValueError("该账号尚未保存 2FA TOTP 密钥")
        t = _compute_totp(sec)
        if not t.get("available"):
            raise ValueError("2FA TOTP 密钥格式无效")
        _send_text_to_session(root, sess, str(t["code"]))
        return {"ok": True, "action": act, "code": t["code"], "message": f"已填入 6 位 TOTP 验证码：{t['code']}"}
    if act in ("phone_back", "phone_home"):
        kc = 4 if act == "phone_back" else 3
        if not _is_temp_root(root):
            vt = str(sess.get("viewer_target") or "")
            if vt.startswith("phone:") and scrcpy_bridge is not None:
                scrcpy_bridge.dispatch_phone_input(root, vt, {"type": "key", "key": "Back" if kc == 4 else "Home"})
            else:
                adb_bin = social_mobile._adb_bin()
                serial = str(sess.get("adb_serial") or "")
                if adb_bin and serial:
                    subprocess.run([adb_bin, "-s", serial, "shell", "input", "keyevent", str(kc)], capture_output=True, timeout=6)
        return {"ok": True, "action": act, "message": "已发送返回键" if kc == 4 else "已回到手机主页"}
    if act == "inject_gmail":
        email = str(acct.get("email") or "").strip()
        if sess["target_id"] == "cloud:isolated" and sess.get("slot_id"):
            res = social_mobile.inject_social_slot_gmail(root, str(sess["slot_id"]), target_url=X_LOGIN_URL)
            return {"ok": True, "action": act, "result": res, "message": "已将已固化 Gmail 会话注入专属云手机"}
        elif sess["target_id"] == "cloud:minimal" and email and not _is_temp_root(root):
            import pools_helper as _pools  # type: ignore
            res = _pools.android_import_account_session(
                root, pool=POOL_NAME, account=acct_name, email=email, target_url=X_LOGIN_URL, proxy_port=int(sess.get("proxy_port") or 7890)
            )
            return {"ok": True, "action": act, "result": res, "message": "已将已固化 Gmail 会话注入极简恢复手机"}
        raise ValueError("当前目标不支持直接注入 Gmail 会话（请确认账号已关联 Gmail 且目标为云手机）")
    if act == "press_enter":
        if not _is_temp_root(root):
            if sess["target_kind"] == "host":
                env = os.environ.copy()
                env["DISPLAY"] = str(sess.get("display") or ":98")
                subprocess.run(["xdotool", "key", "Return"], env=env, capture_output=True, timeout=6)
            else:
                vt = str(sess.get("viewer_target") or "")
                if vt.startswith("phone:") and scrcpy_bridge is not None:
                    scrcpy_bridge.dispatch_phone_input(root, vt, {"type": "key", "key": "Enter"})
                else:
                    adb_bin = social_mobile._adb_bin()
                    serial = str(sess.get("adb_serial") or "")
                    if adb_bin and serial:
                        subprocess.run([adb_bin, "-s", serial, "shell", "input", "keyevent", "66"], capture_output=True, timeout=6)
        return {"ok": True, "action": act, "message": "已发送回车 / 下一步"}
    if act == "open_x_url":
        if not _is_temp_root(root) and sess["target_kind"] == "phone":
            adb_bin = social_mobile._adb_bin()
            serial = str(sess.get("adb_serial") or "")
            if adb_bin and serial:
                _open_url_in_mobile_chrome(adb_bin, serial, X_LOGIN_URL)
        return {"ok": True, "action": act, "message": "已在手机 Chrome 打开 x.com 登录页"}
    raise ValueError(f"不支持的会话动作: {action}")
