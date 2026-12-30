#!/usr/bin/env python3
"""Unified Google / Gmail SSO Master Vault, v10 Plaintext Interchange & Pinning.

Single source of truth for persisted Google/Gmail sessions across:
  - state/google_sso_vault/<canon_slug>/
  - state/email_web_profiles/gmail/<canon_slug>/
  - bots/{gemini-web,google-web,chatgpt-web,deepseek-web}/profiles/<acct>/

Design guarantees:
  1. Never copy raw Chromium SQLite `Cookies` files (`shutil.copy2`) across profiles/hosts.
  2. Always decrypt/export into plaintext Playwright JSON (`storage_state.json` / `master_state.json`)
     supporting both Chromium `v10` ('peanuts') and `v11` (GNOME Keyring 'Chrome Safe Storage').
  3. Always re-inject via Playwright persistent context with `--password-store=basic --use-mock-keychain`
     so every persisted profile on `leishen` uses deterministic `v10` ('peanuts') encryption.
  4. Never mistake anonymous Google `NID`/`AEC`/`SOCS` shell DBs for authenticated Google sessions.
  5. Lock each canonical Google account to 1 dedicated local Clash listener port (`17901..17959`).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import socket
import sqlite3
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from cred_lookup import canonical_email, canonical_slug

_canonical_email = canonical_email

EPOCH_OFFSET = 11644473600

GOOGLE_ROOT_AUTH_NAMES = frozenset({
    "SID",
    "HSID",
    "SSID",
    "APISID",
    "SAPISID",
    "__Secure-1PSID",
    "__Secure-3PSID",
})

GOOGLE_EXTENDED_AUTH_NAMES = GOOGLE_ROOT_AUTH_NAMES | frozenset({
    "__Secure-1PSIDTS",
    "__Secure-3PSIDTS",
    "__Secure-1PAPISID",
    "__Secure-3PAPISID",
    "__Secure-1PSIDCC",
    "__Secure-3PSIDCC",
    "__Secure-OSID",
    "OSID",
    "LSID",
    "SIDCC",
    "ACCOUNT_CHOOSER",
    "GMAIL_AT",
    "COMPASS",
    "OTZ",
})

GOOGLE_STATIC_DOMAINS = (
    "google.com",
    "accounts.google.com",
    "mail.google.com",
    "gemini.google.com",
    "googleusercontent.com",
    "youtube.com",
    "accounts.youtube.com",
    "withgoogle.com",
    "gstatic.com",
)

FREE_GATEWAY_POOLS: tuple[str, ...] = (
    "aistudio",
    "onemin",
    "apinex",
    "zemith",
    "parallax",
    "overchat",
)
FREE_THIRD_PARTY_POOLS: tuple[str, ...] = (
    "onemin",
    "apinex",
    "zemith",
    "parallax",
    "overchat",
)

APP_COOKIE_DOMAINS: dict[str, tuple[str, ...]] = {
    "chatgpt-web": ("chatgpt.com", "openai.com", "auth.openai.com", "oaistatic.com"),
    "deepseek-web": ("deepseek.com", "chat.deepseek.com"),
    "google-media": ("flow.google.com", "labs.google", "www.flowmusic.app", "colab.research.google.com", "aistudio.google.com", "notebooklm.google.com", "www.kaggle.com", "kaggle.com", "me.developers.google.com"),
    "aistudio": ("aistudio.google.com", "makersuite.google.com", "developers.google.com"),
    "onemin": ("1min.ai", "app.1min.ai", "api.1min.ai"),
    "apinex": ("apinex.bond", "api.apinex.bond"),
    "zemith": ("zemith.com", "www.zemith.com"),
    "parallax": ("parallax.kr", "www.parallax.kr"),
    "overchat": ("overchat.ai", "www.overchat.ai"),
}

APP_AUTH_COOKIE_NAMES: dict[str, frozenset[str]] = {
    "chatgpt-web": frozenset({
        "__Secure-next-auth.session-token",
        "__Secure-next-auth.session-token.0",
        "__Secure-next-auth.session-token.1",
    }),
    "deepseek-web": frozenset({"userToken", "auth_token", "sessionid"}),
    "onemin": frozenset({
        "token",
        "auth_token",
        "access_token",
        "jwt",
        "__Secure-next-auth.session-token",
        "next-auth.session-token",
    }),
    "apinex": frozenset({
        "connect.sid",
        "apinex_session",
        "session",
        "sessionid",
        "token",
        "auth_token",
    }),
    "zemith": frozenset({
        "__Secure-next-auth.session-token",
        "next-auth.session-token",
        "__Secure-better-auth.session_token",
        "better-auth.session_token",
        "__session",
        "__client_uat",
        "sb-access-token",
        "token",
        "session",
    }),
    "parallax": frozenset({
        "__Secure-next-auth.session-token",
        "next-auth.session-token",
        "__Secure-better-auth.session_token",
        "better-auth.session_token",
        "__session",
        "__client_uat",
        "sb-access-token",
        "token",
        "session",
    }),
    "overchat": frozenset({
        "__Secure-next-auth.session-token",
        "next-auth.session-token",
        "__Secure-better-auth.session_token",
        "better-auth.session_token",
        "__session",
        "__client_uat",
        "auth_token",
        "token",
        "session",
    }),
}

KAGGLE_AUTH_COOKIE_NAMES: frozenset[str] = frozenset({
    "__Host-KAGGLEID",
    "ka_db",
})

_GOOGLE_CCTLD_RE = re.compile(r"^(?:[a-z0-9-]+\.)*google(?:\.co(?:m)?\.[a-z]{2}|\.[a-z]{2,3})$", re.I)

WEB_BOT_POOLS = ("gemini-web", "google-web", "google-media", "chatgpt-web", "deepseek-web", *FREE_GATEWAY_POOLS)
GOOGLE_SSO_ONBOARD_POOLS: tuple[str, ...] = ("workbuddy", "gemini-web", "google-web", "google-media", "chatgpt-web", "deepseek-web", "chatgpt", *FREE_GATEWAY_POOLS)
GOOGLE_SSO_POOLS = ("gmail", "gemini-web", "google-web", "google-media", "chatgpt-web", "deepseek-web", "aistudio")

DEFAULT_VAULT_MANIFEST = Path("/home/ubuntu/.ai-account-vault/manifest.json")
DEFAULT_CLASH_VERGE_YAML = Path("/home/ubuntu/.local/share/io.github.clash-verge-rev.clash-verge-rev/clash-verge.yaml")
CLASH_SLOT_PORT_START = 17901
CLASH_SLOT_PORT_END = 17959


def _atomic_write_json(path: Path, data: Any, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


def is_google_domain(host: str) -> bool:
    h = str(host or "").strip().lstrip(".").lower()
    if not h:
        return False
    for dom in GOOGLE_STATIC_DOMAINS:
        if h == dom or h.endswith("." + dom):
            return True
    return bool(_GOOGLE_CCTLD_RE.match(h))


def domain_matches(host: str, domain: str) -> bool:
    h = str(host or "").strip().lstrip(".").lower()
    d = str(domain or "").strip().lstrip(".").lower()
    if not h or not d:
        return False
    return h == d or h.endswith("." + d)


def vault_root_dir(root: Path) -> Path:
    return root / "state/google_sso_vault"


def gmail_profile_dir(root: Path, email: str) -> Path:
    _, slug = canonical_email(email)
    return root / "state/email_web_profiles/gmail" / (slug or "_invalid")


def vault_account_dir(root: Path, email: str) -> Path:
    _, slug = canonical_email(email)
    return vault_root_dir(root) / (slug or "_invalid")


def master_state_path(root: Path, email: str) -> Path:
    return vault_account_dir(root, email) / "master_state.json"


def pinned_proxy_path(root: Path, email: str) -> Path:
    return vault_account_dir(root, email) / "pinned_proxy.json"


def seal_manifest_path(root: Path, email: str) -> Path:
    return vault_account_dir(root, email) / "seal_manifest.json"


def v10_bundle_dir(root: Path, email: str) -> Path:
    return vault_account_dir(root, email) / "v10_bundle"


_V10_BUNDLE_TOP_FILES = ("Local State", "First Run")
_V10_BUNDLE_DEFAULT_FILES = (
    "Cookies", "Cookies-wal", "Cookies-shm", "Cookies-journal",
    "Preferences", "Secure Preferences",
    "Web Data", "Web Data-journal",
    "Account Web Data", "Account Web Data-journal",
    "DIPS", "DIPS-wal", "DIPS-shm",
)
_V10_BUNDLE_DEFAULT_DIRS = ("Network", "Accounts")


def profile_is_pure_v10(profile_dir: Path) -> bool:
    if not profile_dir.is_dir():
        return False
    info = inspect_chrome_cookies_summary(profile_dir)
    if not (info.get("google_any_sid") or info.get("storage_state_valid")):
        return False
    prefs = set(info.get("prefixes") or [])
    return "v11" not in prefs


def snapshot_v10_profile_bundle(root: Path, email: str, source_profile_dir: Path) -> dict[str, Any]:
    """Snapshot compact (~400KB) v10 Google DBSC session bundle (excluding Cache) into Master Vault."""
    canon, slug = canonical_email(email)
    if not canon or not source_profile_dir or not source_profile_dir.is_dir():
        return {"ok": False, "reason": "missing_source"}
    if not profile_is_pure_v10(source_profile_dir):
        return {"ok": False, "reason": "not_pure_v10_google_auth"}

    src_def = source_profile_dir / "Default" if (source_profile_dir / "Default").is_dir() else source_profile_dir
    bdir = v10_bundle_dir(root, canon)
    tmp_dir = bdir.parent / f".v10_bundle.tmp.{os.getpid()}"
    if tmp_dir.exists():
        shutil.rmtree(tmp_dir, ignore_errors=True)
    tmp_def = tmp_dir / "Default"
    tmp_def.mkdir(parents=True, mode=0o700, exist_ok=True)

    copied = 0
    for fn in _V10_BUNDLE_TOP_FILES:
        sp = source_profile_dir / fn
        if sp.is_file():
            shutil.copy2(sp, tmp_dir / fn)
            copied += 1
    for fn in _V10_BUNDLE_DEFAULT_FILES:
        sp = src_def / fn
        if sp.is_file():
            shutil.copy2(sp, tmp_def / fn)
            copied += 1
    ensure_signin_disabled_pref(tmp_dir)
    for dn in _V10_BUNDLE_DEFAULT_DIRS:
        sp = src_def / dn
        if sp.is_dir():
            shutil.copytree(sp, tmp_def / dn, dirs_exist_ok=True, ignore=shutil.ignore_patterns("LOCK", "*.lock", "*Cache*"))
            copied += 1
    ls_src = src_def / "Local Storage"
    if ls_src.is_dir():
        shutil.copytree(ls_src, tmp_def / "Local Storage", dirs_exist_ok=True, ignore=shutil.ignore_patterns("LOCK", "*.lock", "*Cache*"))

    if not ((tmp_def / "Cookies").is_file() or (tmp_def / "Network/Cookies").is_file()):
        shutil.rmtree(tmp_dir, ignore_errors=True)
        return {"ok": False, "reason": "no_cookies_db"}

    bak_dir = bdir.parent / f".v10_bundle.old.{os.getpid()}"
    if bdir.exists():
        shutil.move(str(bdir), str(bak_dir))
    shutil.move(str(tmp_dir), str(bdir))
    if bak_dir.exists():
        shutil.rmtree(bak_dir, ignore_errors=True)
    return {"ok": True, "bundle_dir": str(bdir), "items": copied}


def get_email_authuser(root: Path, email: str) -> int:
    """Return stored Google multi-login `authuser` slot index (default 0) from Vault state."""
    canon, _ = canonical_email(email)
    if not canon:
        return 0
    for fn in ("master_state.json", "seal_manifest.json"):
        fp = vault_account_dir(root, canon) / fn
        if fp.is_file():
            try:
                doc = _read_json_cached(fp)
                if isinstance(doc, dict) and "authuser" in doc and doc.get("authuser") is not None:
                    return max(0, int(doc.get("authuser") or 0))
            except Exception:
                pass
    return 0


DBSC_DISABLE_FEATURES = "BoundSessionCredentials"
DBSC_DISABLE_FEATURES_ARG = f"--disable-features={DBSC_DISABLE_FEATURES}"

_ALL_GOOGLE_SESSION_COOKIE_NAMES = frozenset({
    "SID", "HSID", "SSID", "APISID", "SAPISID",
    "__Secure-1PSID", "__Secure-3PSID",
    "__Secure-1PAPISID", "__Secure-3PAPISID",
    "__Secure-1PSIDTS", "__Secure-3PSIDTS",
    "SIDCC", "__Secure-1PSIDCC", "__Secure-3PSIDCC",
    "LSID", "__Host-1PLSID", "__Host-3PLSID", "__Host-GAPS",
    "OSID", "__Secure-OSID",
    "ACCOUNT_CHOOSER", "SMSV",
})


def ensure_dbsc_disabled_args(args: list[str] | tuple[str, ...]) -> list[str]:
    """Ensure Chrome 145+ launches with `--disable-features=BoundSessionCredentials` so sessions stay portable."""
    out: list[str] = []
    merged = False
    for a in (args or ()):
        s = str(a or "")
        if s.startswith("--disable-features="):
            feats = [x.strip() for x in s.split("=", 1)[1].split(",") if x.strip()]
            if DBSC_DISABLE_FEATURES not in feats:
                feats.append(DBSC_DISABLE_FEATURES)
            out.append("--disable-features=" + ",".join(feats))
            merged = True
        else:
            out.append(s)
    if not merged:
        out.append(DBSC_DISABLE_FEATURES_ARG)
    return out


def _extract_root_google_sid_value(cookies: list[dict[str, Any]]) -> str:
    """Return canonical `.google.com` root SID (or `__Secure-1PSID`) value for session-generation matching."""
    best_val = ""
    best_exp = -1.0
    for c in cookies or []:
        if not isinstance(c, dict):
            continue
        dom = str(c.get("domain") or "").strip().lower().lstrip(".")
        if dom != "google.com":
            continue
        nm = str(c.get("name") or "")
        if nm == "SID":
            val = str(c.get("value") or "")
            exp = float(c.get("expires") or 0)
            if val and exp >= best_exp:
                best_val = val
                best_exp = exp
    if best_val:
        return best_val
    for c in cookies or []:
        if not isinstance(c, dict):
            continue
        dom = str(c.get("domain") or "").strip().lower().lstrip(".")
        if dom == "google.com" and str(c.get("name") or "") in ("__Secure-1PSID", "__Secure-3PSID"):
            val = str(c.get("value") or "")
            if val:
                return val
    return ""


def ensure_signin_disabled_pref(profile_dir: Path) -> None:
    """Disable Chrome DICE/AccountReconcilor cookie-wipe and DBSC hardware binding on persistent profiles."""
    if not profile_dir:
        return
    def_dir = profile_dir if profile_dir.name == "Default" else (profile_dir / "Default")
    try:
        def_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
        pf = def_dir / "Preferences"
        doc: dict[str, Any] = {}
        if pf.is_file():
            raw = json.loads(pf.read_text(encoding="utf-8", errors="ignore"))
            if isinstance(raw, dict):
                doc = raw
        signin = doc.get("signin") if isinstance(doc.get("signin"), dict) else {}
        if signin.get("allowed") is False and signin.get("allowed_on_next_startup") is False:
            return
        signin["allowed"] = False
        signin["allowed_on_next_startup"] = False
        doc["signin"] = signin
        _atomic_write_json(pf, doc, mode=0o600)
    except Exception:
        pass


def restore_v10_profile_bundle(
    root: Path,
    email: str,
    target_profile_dir: Path,
    *,
    preserve_app_local_storage: bool = False,
    clear_v11_chrome_marker: bool = True,
    acct_name: str = "",
    authuser: int | None = None,
) -> bool:
    """Apply Master Vault v10 Google DBSC bundle onto `target_profile_dir` safely."""
    canon, _ = canonical_email(email)
    if not canon:
        return False
    bdir = v10_bundle_dir(root, canon)
    bdef = bdir / "Default"
    if not bdir.is_dir() or not bdef.is_dir():
        return False
    if _active_chrome_owns_profile(target_profile_dir):
        return False

    target_profile_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    tdef = target_profile_dir / "Default"
    tdef.mkdir(parents=True, mode=0o700, exist_ok=True)

    for rel in (
        "Default/Cookies", "Default/Cookies-wal", "Default/Cookies-shm", "Default/Cookies-journal",
        "Cookies", "Cookies-wal", "Cookies-shm", "Cookies-journal",
        "Default/Web Data", "Default/Account Web Data", "Default/DIPS",
    ):
        tp = target_profile_dir / rel
        if tp.is_file():
            try:
                tp.unlink()
            except OSError:
                pass
    for dn in _V10_BUNDLE_DEFAULT_DIRS:
        td = tdef / dn
        if td.is_dir():
            shutil.rmtree(td, ignore_errors=True)

    for fn in _V10_BUNDLE_TOP_FILES:
        sp = bdir / fn
        if sp.is_file():
            shutil.copy2(sp, target_profile_dir / fn)
    for fn in _V10_BUNDLE_DEFAULT_FILES:
        sp = bdef / fn
        if sp.is_file():
            shutil.copy2(sp, tdef / fn)
    for dn in _V10_BUNDLE_DEFAULT_DIRS:
        sp = bdef / dn
        if sp.is_dir():
            shutil.copytree(sp, tdef / dn, dirs_exist_ok=True, ignore=shutil.ignore_patterns("LOCK", "*.lock", "*Cache*"))
    if not preserve_app_local_storage and (bdef / "Local Storage").is_dir():
        if (tdef / "Local Storage").is_dir():
            shutil.rmtree(tdef / "Local Storage", ignore_errors=True)
        shutil.copytree(bdef / "Local Storage", tdef / "Local Storage", dirs_exist_ok=True, ignore=shutil.ignore_patterns("LOCK", "*.lock", "*Cache*"))

    ensure_signin_disabled_pref(target_profile_dir)

    if clear_v11_chrome_marker and acct_name:
        parent_prof = target_profile_dir.parent
        if parent_prof.parent.name in ("gemini-web", "google-web"):
            try:
                eff_au = max(0, int(authuser)) if authuser is not None else get_email_authuser(root, email)
                (parent_prof / f"{acct_name}.authuser").write_text(f"{eff_au}\n", encoding="utf-8")
            except OSError:
                pass
        try:
            (parent_prof / f"{acct_name}.chrome").unlink(missing_ok=True)
            (parent_prof / f"{acct_name}.seeded").unlink(missing_ok=True)
        except OSError:
            pass
    try:
        os.chmod(target_profile_dir, 0o700)
    except OSError:
        pass
    return True


def sanitize_playwright_cookies(
    raw_cookies: list[dict[str, Any]],
    *,
    filter_fn: Any = None,
    now_ts: float | None = None,
) -> list[dict[str, Any]]:
    """Deduplicate, validate, and normalize cookie dicts for Playwright `add_cookies`."""
    now = float(time.time() if now_ts is None else now_ts)
    dedup: dict[tuple[str, str, str], dict[str, Any]] = {}
    for c in raw_cookies or []:
        if not isinstance(c, dict):
            continue
        name = str(c.get("name") or "").strip()
        value = str(c.get("value") or "")
        domain = str(c.get("domain") or "").strip()
        if not name or not domain or value == "":
            continue
        if filter_fn is not None and not filter_fn(c):
            continue
        path = str(c.get("path") or "/") or "/"
        secure = bool(c.get("secure"))
        http_only = bool(c.get("httpOnly"))
        if name.startswith("__Host-"):
            domain = domain.lstrip(".")
            path = "/"
            secure = True
        elif name.startswith("__Secure-"):
            secure = True
        ss_raw = str(c.get("sameSite") or "Lax").strip().capitalize()
        same_site = ss_raw if ss_raw in ("Lax", "Strict", "None") else "Lax"
        if same_site == "None" and not secure:
            same_site = "Lax"
        exp_raw = c.get("expires")
        try:
            exp = float(exp_raw) if exp_raw not in (None, "") else -1.0
        except (TypeError, ValueError):
            exp = -1.0
        if exp > 0 and exp < now - 60:
            continue
        item: dict[str, Any] = {
            "name": name,
            "value": value,
            "domain": domain,
            "path": path,
            "httpOnly": http_only,
            "secure": secure,
            "sameSite": same_site,
        }
        if exp > 0:
            item["expires"] = exp
        key = (name, domain.lower(), path)
        prev = dedup.get(key)
        if prev is None or float(item.get("expires") or 0) >= float(prev.get("expires") or 0):
            dedup[key] = item
    return list(dedup.values())


_CHROMIUM_KEYS_LOCK = threading.Lock()
_CHROMIUM_KEYS_CACHE: dict[bool, tuple[float, list[bytes]]] = {}
_SQLITE_COOKIE_CACHE: dict[tuple[Any, ...], tuple[float, dict[str, Any], list[dict[str, Any]]]] = {}
_PEEK_SUMMARY_CACHE: dict[tuple[Any, ...], tuple[float, int, tuple[str, ...], list[tuple[bool, str, bool, int]]]] = {}
_JSON_FILE_CACHE: dict[tuple[str, int, int], Any] = {}
_STORAGE_GOOGLE_ROWS_CACHE: dict[tuple[str, int, int], list[tuple[str, str, int]]] = {}
_STORAGE_SID_FP_CACHE: dict[tuple[str, int, int], str] = {}
_MTIME_CACHE_TTL = 600.0
_CACHE_MAX_ENTRIES = 2048
_CACHE_EVICT_BATCH = 512


def _evict_oldest_locked(cache: dict[Any, Any], max_entries: int = _CACHE_MAX_ENTRIES, batch: int = _CACHE_EVICT_BATCH) -> None:
    if len(cache) >= max_entries:
        for _k in list(cache.keys())[:batch]:
            cache.pop(_k, None)


def _read_json_cached(path: Path) -> Any:
    """Thread-safe mtime_ns+size-keyed JSON loader. Callers must not mutate the returned object in place."""
    try:
        st = path.stat()
    except OSError:
        return None
    key = (str(path), int(st.st_mtime_ns), int(st.st_size))
    with _CHROMIUM_KEYS_LOCK:
        if key in _JSON_FILE_CACHE:
            return _JSON_FILE_CACHE[key]
    try:
        data = json.loads(path.read_text(encoding="utf-8", errors="ignore"))
    except Exception:
        return None
    with _CHROMIUM_KEYS_LOCK:
        _evict_oldest_locked(_JSON_FILE_CACHE)
        _JSON_FILE_CACHE[key] = data
    return data


def _read_storage_state_google_rows(sf: Path) -> list[tuple[str, str, int]] | None:
    """Return cached lightweight `(host, name, unix_exp)` tuples for non-empty Google cookies in a JSON state file."""
    try:
        st = sf.stat()
    except OSError:
        return None
    key = (str(sf), int(st.st_mtime_ns), int(st.st_size))
    with _CHROMIUM_KEYS_LOCK:
        cached = _STORAGE_GOOGLE_ROWS_CACHE.get(key)
        if cached is not None:
            return cached
    sdoc = _read_json_cached(sf)
    if not isinstance(sdoc, dict):
        return None
    raw_cookies = sdoc.get("cookies")
    if not isinstance(raw_cookies, list):
        raw_cookies = []
    rows: list[tuple[str, str, int]] = []
    for c in raw_cookies:
        if not isinstance(c, dict):
            continue
        val = str(c.get("value") or "")
        if not val:
            continue
        dom = str(c.get("domain") or "")
        if not is_google_domain(dom):
            continue
        nm = str(c.get("name") or "")
        raw_exp = c.get("expires")
        if raw_exp is None:
            raw_exp = c.get("expirationDate")
        try:
            exp_i = int(float(raw_exp)) if raw_exp not in (None, "") else -1
        except (TypeError, ValueError):
            exp_i = -1
        rows.append((dom, nm, exp_i))
    sid_fp = compute_sid_fingerprint(raw_cookies)
    with _CHROMIUM_KEYS_LOCK:
        _evict_oldest_locked(_STORAGE_GOOGLE_ROWS_CACHE)
        _evict_oldest_locked(_STORAGE_SID_FP_CACHE)
        _STORAGE_GOOGLE_ROWS_CACHE[key] = rows
        _STORAGE_SID_FP_CACHE[key] = sid_fp
    return rows


def _read_storage_state_sid_fingerprint(sf: Path) -> str:
    try:
        st = sf.stat()
    except OSError:
        return ""
    key = (str(sf), int(st.st_mtime_ns), int(st.st_size))
    with _CHROMIUM_KEYS_LOCK:
        fp = _STORAGE_SID_FP_CACHE.get(key)
        if fp is not None:
            return fp
    _read_storage_state_google_rows(sf)
    with _CHROMIUM_KEYS_LOCK:
        return _STORAGE_SID_FP_CACHE.get(key, "")


def _eval_google_rows_summary(rows: list[tuple[str, str, int]], now_ts: float) -> dict[str, Any]:
    now_i = int(now_ts)
    root_names: set[str] = set()
    any_names: set[str] = set()
    max_exp = 0
    total = 0
    for dom, nm, exp_i in rows:
        if exp_i > 0 and exp_i < now_i - 60:
            continue
        total += 1
        if nm in GOOGLE_EXTENDED_AUTH_NAMES:
            any_names.add(nm)
        if nm in ("SID", "__Secure-1PSID"):
            if dom.lstrip(".").lower() == "google.com":
                root_names.add(nm)
            if exp_i > max_exp:
                max_exp = exp_i
    return {
        "total": total,
        "auth_names": sorted(any_names),
        "has_root_sid": bool(root_names),
        "valid_auth": bool(root_names or ("SID" in any_names or "__Secure-1PSID" in any_names)),
        "max_exp": max_exp,
    }


def _chromium_decrypt_keys(need_v11: bool = False) -> list[bytes]:
    now = time.time()
    ttl = 300.0 if need_v11 else 86400.0
    with _CHROMIUM_KEYS_LOCK:
        ent = _CHROMIUM_KEYS_CACHE.get(bool(need_v11))
        if ent and (now - ent[0]) < ttl:
            return ent[1]
    from Crypto.Protocol.KDF import PBKDF2

    passwords: list[bytes] = [b"peanuts"]
    if need_v11:
        v11_pw: list[bytes] = []
        os.environ.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path=/run/user/{os.getuid()}/bus")
        try:
            import secretstorage  # type: ignore

            bus = secretstorage.dbus_init()
            for col in secretstorage.get_all_collections(bus):
                if col.is_locked():
                    continue
                for item in col.get_all_items():
                    lbl = str(item.get_label() or "")
                    if lbl in ("Chrome Safe Storage", "Chromium Safe Storage", "Brave Safe Storage"):
                        sec = item.get_secret()
                        if isinstance(sec, (bytes, bytearray)) and bytes(sec) not in v11_pw:
                            v11_pw.append(bytes(sec))
        except Exception:
            pass
        if b"" not in v11_pw:
            v11_pw.append(b"")
        passwords = v11_pw + passwords
    keys = [PBKDF2(pw, b"saltysalt", 16, 1) for pw in passwords]
    with _CHROMIUM_KEYS_LOCK:
        _CHROMIUM_KEYS_CACHE[bool(need_v11)] = (now, keys)
    return keys


def _decrypt_chromium_blob(blob: bytes, keys: list[bytes], host: str, meta_v: int) -> str | None:
    if not blob:
        return ""
    if blob[:3] not in (b"v10", b"v11"):
        try:
            return blob.decode("utf-8")
        except UnicodeDecodeError:
            return None
    from Crypto.Cipher import AES

    payload = blob[3:]
    if not payload or (len(payload) % 16) != 0:
        return None
    host_digest = hashlib.sha256(host.encode("utf-8")).digest() if meta_v >= 24 else b""
    for k in keys:
        try:
            raw = AES.new(k, AES.MODE_CBC, b" " * 16).decrypt(payload)
            pad = raw[-1]
            if not 1 <= pad <= 16:
                continue
            if any(b != pad for b in raw[-pad:]):
                continue
            raw = raw[:-pad]
            if meta_v >= 24:
                if len(raw) < 32 or raw[:32] != host_digest:
                    continue
                raw = raw[32:]
            return raw.decode("utf-8")
        except Exception:
            continue
    return None


def _select_cookies_rows(con: sqlite3.Connection) -> list[tuple[Any, ...]]:
    cols = {str(r[1]).lower() for r in con.execute("PRAGMA table_info(cookies)").fetchall()}
    sel_parts = [
        "host_key" if "host_key" in cols else "''",
        "name" if "name" in cols else "''",
        "value" if "value" in cols else "''",
        "encrypted_value" if "encrypted_value" in cols else "X''",
        "path" if "path" in cols else "'/'",
        "expires_utc" if "expires_utc" in cols else "0",
        "is_secure" if "is_secure" in cols else "1",
        "is_httponly" if "is_httponly" in cols else "1",
        "samesite" if "samesite" in cols else "1",
    ]
    return con.execute(f"SELECT {', '.join(sel_parts)} FROM cookies").fetchall()


def _resolve_cookies_db_path(profile_dir: Path) -> Path | None:
    for rel in ("Default/Cookies", "Cookies"):
        cand = profile_dir / rel
        if cand.is_file():
            return cand
    return None


def inspect_chrome_cookies_summary(profile_dir: Path, now_ts: float | None = None) -> dict[str, Any]:
    """Quickly inspect SQLite encryption versions & Google cookie metadata without modifying profile."""
    now = float(time.time() if now_ts is None else now_ts)
    out: dict[str, Any] = {
        "has_db": False,
        "db_path": "",
        "meta_version": 0,
        "prefixes": [],
        "google_total": 0,
        "google_root_sid": False,
        "google_any_sid": False,
        "google_auth_names": [],
        "anon_only": False,
        "max_google_exp": 0,
        "has_storage_state": False,
        "storage_state_valid": False,
    }
    st_sum: dict[str, Any] | None = None
    sf = profile_dir / "storage_state.json"
    if sf.is_file():
        out["has_storage_state"] = True
        try:
            st_rows = _read_storage_state_google_rows(sf)
            if st_rows is not None:
                st_sum = _eval_google_rows_summary(st_rows, now)
                out["storage_state_valid"] = st_sum["valid_auth"]
                if st_sum["max_exp"] > out["max_google_exp"]:
                    out["max_google_exp"] = st_sum["max_exp"]
        except Exception:
            pass

    db_path = _resolve_cookies_db_path(profile_dir)
    if not db_path:
        if st_sum is not None:
            out["google_total"] = st_sum["total"]
            out["google_auth_names"] = st_sum["auth_names"]
            out["google_root_sid"] = st_sum["has_root_sid"]
            out["google_any_sid"] = st_sum["valid_auth"]
            out["anon_only"] = bool(st_sum["total"] > 0 and not st_sum["valid_auth"] and not st_sum["auth_names"])
        return out
    out["has_db"] = True
    out["db_path"] = str(db_path)

    try:
        db_st = db_path.stat()
        wal_p = Path(str(db_path) + "-wal")
        wal_st = wal_p.stat() if wal_p.is_file() else None
        peek_key = (
            str(db_path),
            int(db_st.st_mtime_ns),
            int(db_st.st_size),
            int(wal_st.st_mtime_ns) if wal_st else 0,
            int(wal_st.st_size) if wal_st else 0,
        )
    except OSError:
        peek_key = None

    cached_peek = None
    if peek_key is not None:
        with _CHROMIUM_KEYS_LOCK:
            cand_pk = _PEEK_SUMMARY_CACHE.get(peek_key)
            if cand_pk and (time.time() - cand_pk[0]) < _MTIME_CACHE_TTL:
                cached_peek = cand_pk
            elif cand_pk:
                _PEEK_SUMMARY_CACHE.pop(peek_key, None)

    if cached_peek is not None:
        _, meta_v_cached, prefixes_cached, google_rows = cached_peek
        out["meta_version"] = meta_v_cached
    else:
        meta_v_cached = 0
        pfx_set: set[str] = set()
        google_rows = []
        td = tempfile.mkdtemp(prefix="sso_peek_")
        try:
            for suf in ("", "-wal", "-shm"):
                src = Path(str(db_path) + suf)
                if src.is_file():
                    shutil.copy2(src, Path(td) / src.name)
            con = sqlite3.connect(str(Path(td) / db_path.name), timeout=2.0)
            try:
                try:
                    mv_row = con.execute("SELECT value FROM meta WHERE key='version'").fetchone()
                    meta_v_cached = int(mv_row[0]) if mv_row else 0
                    out["meta_version"] = meta_v_cached
                except Exception:
                    pass
                raw_rows = _select_cookies_rows(con)
                for r in raw_rows:
                    enc_b = r[3]
                    enc_has = False
                    if isinstance(enc_b, (bytes, bytearray)) and len(enc_b) >= 3:
                        pfx = bytes(enc_b[:3])
                        enc_has = True
                        if pfx in (b"v10", b"v11"):
                            pfx_set.add(pfx.decode("ascii"))
                    host_s = str(r[0] or "")
                    if not is_google_domain(host_s):
                        continue
                    exp_raw = r[5]
                    unix_exp = int(exp_raw / 1e6 - EPOCH_OFFSET) if exp_raw else -1
                    google_rows.append((
                        host_s.lstrip(".").lower() == "google.com",
                        str(r[1] or ""),
                        bool(r[2] or enc_has),
                        unix_exp,
                    ))
            finally:
                con.close()
        except Exception:
            return out
        finally:
            shutil.rmtree(td, ignore_errors=True)
        prefixes_cached = tuple(sorted(pfx_set))
        if peek_key is not None:
            with _CHROMIUM_KEYS_LOCK:
                _evict_oldest_locked(_PEEK_SUMMARY_CACHE)
                _PEEK_SUMMARY_CACHE[peek_key] = (time.time(), meta_v_cached, prefixes_cached, google_rows)

    now_cutoff = int(now) - 60
    prefixes: set[str] = set(prefixes_cached)
    auth_names: set[str] = set()
    root_sid = False
    any_sid = False
    g_total = 0
    max_exp = int(out["max_google_exp"] or 0)
    for is_root_dom, nm, has_val, unix_exp in google_rows:
        if unix_exp > 0 and unix_exp < now_cutoff:
            continue
        g_total += 1
        if nm in GOOGLE_EXTENDED_AUTH_NAMES:
            auth_names.add(nm)
        if nm in ("SID", "__Secure-1PSID") and has_val:
            any_sid = True
            if is_root_dom:
                root_sid = True
            if unix_exp > max_exp:
                max_exp = unix_exp

    if st_sum is not None:
        auth_names.update(st_sum["auth_names"])
        root_sid = root_sid or bool(st_sum["has_root_sid"])
        any_sid = any_sid or bool(st_sum["valid_auth"])
        g_total = max(g_total, int(st_sum["total"]))
        if int(st_sum["max_exp"]) > max_exp:
            max_exp = int(st_sum["max_exp"])
    out["prefixes"] = sorted(prefixes)
    out["google_total"] = g_total
    out["google_auth_names"] = sorted(auth_names)
    out["google_root_sid"] = root_sid
    out["google_any_sid"] = any_sid
    out["max_google_exp"] = max_exp
    out["anon_only"] = bool(g_total > 0 and not any_sid and not auth_names and not out["storage_state_valid"])
    return out


def extract_cookies_from_sqlite_db(
    profile_or_db: Path,
    *,
    domain_filter: Any = None,
    now_ts: float | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Read and decrypt Playwright cookies from a Chromium profile or `Cookies` DB.

    Supports both `v10` (peanuts) and `v11` (GNOME Keyring 'Chrome Safe Storage').
    Returns `(cookies, stats)`.
    """
    now = float(time.time() if now_ts is None else now_ts)
    if profile_or_db.is_dir():
        db_path = _resolve_cookies_db_path(profile_or_db)
    else:
        db_path = profile_or_db if profile_or_db.is_file() else None
    stats: dict[str, Any] = {
        "db_found": bool(db_path),
        "meta_version": 0,
        "prefixes": [],
        "decrypted": 0,
        "failed_decrypt": 0,
        "expired_skipped": 0,
    }
    if db_path is None:
        return [], stats

    try:
        db_st = db_path.stat()
        wal_p = Path(str(db_path) + "-wal")
        wal_st = wal_p.stat() if wal_p.is_file() else None
        cache_key = (
            str(db_path),
            int(db_st.st_mtime_ns),
            int(db_st.st_size),
            int(wal_st.st_mtime_ns) if wal_st else 0,
            int(wal_st.st_size) if wal_st else 0,
        )
    except OSError:
        cache_key = None

    cached_entry = None
    if cache_key is not None:
        with _CHROMIUM_KEYS_LOCK:
            cand_entry = _SQLITE_COOKIE_CACHE.get(cache_key)
            if cand_entry and (time.time() - cand_entry[0]) < _MTIME_CACHE_TTL:
                cached_entry = cand_entry
            elif cand_entry:
                _SQLITE_COOKIE_CACHE.pop(cache_key, None)

    if cached_entry is not None:
        _, base_stats, all_decoded = cached_entry
    else:
        td = tempfile.mkdtemp(prefix="sso_dec_")
        try:
            for suf in ("", "-wal", "-shm"):
                src = Path(str(db_path) + suf)
                if src.is_file():
                    shutil.copy2(src, Path(td) / src.name)
            con = sqlite3.connect(str(Path(td) / db_path.name), timeout=2.0)
            try:
                try:
                    mv_row = con.execute("SELECT value FROM meta WHERE key='version'").fetchone()
                    meta_v = int(mv_row[0]) if mv_row else 0
                except Exception:
                    meta_v = 0
                rows = _select_cookies_rows(con)
            finally:
                con.close()
        except Exception as exc:
            stats["error"] = str(exc)
            return [], stats
        finally:
            shutil.rmtree(td, ignore_errors=True)

        has_v11 = any(
            isinstance(r[3], (bytes, bytearray)) and bytes(r[3][:3]) == b"v11"
            for r in rows
        )
        prefixes: set[str] = set()
        keys_v10: list[bytes] | None = None
        keys_v11: list[bytes] | None = None
        failed_decrypt = 0
        all_decoded = []
        for host, name, val, enc, path, exp, sec, http, ss in rows:
            host_s = str(host or "").strip()
            name_s = str(name or "").strip()
            if not host_s or not name_s:
                continue
            expires = float(exp / 1e6 - EPOCH_OFFSET) if exp else -1.0
            plain = str(val or "")
            if not plain and isinstance(enc, (bytes, bytearray)) and len(enc) > 0:
                blob = bytes(enc)
                pfx = blob[:3]
                if pfx == b"v10":
                    prefixes.add("v10")
                    if keys_v10 is None:
                        keys_v10 = _chromium_decrypt_keys(need_v11=False)
                    dec = _decrypt_chromium_blob(blob, keys_v10, host_s, meta_v)
                elif pfx == b"v11":
                    prefixes.add("v11")
                    if keys_v11 is None:
                        keys_v11 = _chromium_decrypt_keys(need_v11=has_v11)
                    dec = _decrypt_chromium_blob(blob, keys_v11, host_s, meta_v)
                else:
                    if keys_v10 is None:
                        keys_v10 = _chromium_decrypt_keys(need_v11=False)
                    dec = _decrypt_chromium_blob(blob, keys_v10, host_s, meta_v)
                if dec is None:
                    failed_decrypt += 1
                    continue
                plain = dec
            if not plain:
                continue
            same_site = {0: "None", 1: "Lax", 2: "Strict"}.get(int(ss or 1), "Lax")
            if same_site == "None" and not sec:
                same_site = "Lax"
            item: dict[str, Any] = {
                "name": name_s,
                "value": plain,
                "domain": host_s,
                "path": str(path or "/") or "/",
                "httpOnly": bool(http),
                "secure": bool(sec),
                "sameSite": same_site,
            }
            if expires > 0:
                item["expires"] = expires
            all_decoded.append(item)

        base_stats = {
            "db_found": True,
            "meta_version": meta_v,
            "prefixes": sorted(prefixes),
            "failed_decrypt": failed_decrypt,
        }
        if cache_key is not None:
            with _CHROMIUM_KEYS_LOCK:
                _evict_oldest_locked(_SQLITE_COOKIE_CACHE)
                _SQLITE_COOKIE_CACHE[cache_key] = (time.time(), base_stats, all_decoded)

    stats.update(base_stats)
    filtered_pre: list[dict[str, Any]] = []
    for item in all_decoded:
        if domain_filter is not None and not domain_filter(str(item.get("domain") or "")):
            continue
        exp = float(item.get("expires") or -1.0)
        if exp > 0 and exp < now - 60:
            stats["expired_skipped"] += 1
            continue
        filtered_pre.append(item)
    stats["decrypted"] = len(filtered_pre)
    return sanitize_playwright_cookies(filtered_pre, now_ts=now), stats


def extract_profile_cookies_plaintext(
    profile_dir: Path,
    *,
    domain_filter: Any = None,
    now_ts: float | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Extract plaintext Playwright cookies combining SQLite DB + sidecar `storage_state.json`."""
    now = float(time.time() if now_ts is None else now_ts)
    db_cookies, stats = extract_cookies_from_sqlite_db(
        profile_dir,
        domain_filter=domain_filter,
        now_ts=now,
    )
    sf_cookies: list[dict[str, Any]] = []
    sf = profile_dir / "storage_state.json"
    if sf.is_file():
        try:
            doc = json.loads(sf.read_text(encoding="utf-8"))
            raw_sc = doc.get("cookies") if isinstance(doc, dict) else []
            sf_cookies = sanitize_playwright_cookies(
                raw_sc or [],
                filter_fn=(lambda c: domain_filter(str(c.get("domain") or ""))) if domain_filter else None,
                now_ts=now,
            )
            stats["storage_state_count"] = len(sf_cookies)
        except Exception:
            pass
    merged = sanitize_playwright_cookies(sf_cookies + db_cookies, now_ts=now)
    return merged, stats


def summarize_google_cookies(cookies: list[dict[str, Any]], now_ts: float | None = None) -> dict[str, Any]:
    """Evaluate Google SSO strength without mistaking anonymous NID/AEC cookies for login."""
    now = float(time.time() if now_ts is None else now_ts)
    g_cookies = [
        c for c in (cookies or [])
        if isinstance(c, dict) and is_google_domain(str(c.get("domain") or "")) and str(c.get("value") or "")
    ]
    root_names: set[str] = set()
    any_names: set[str] = set()
    max_sid_exp = 0
    min_sid_exp = 0
    sid_exps: list[int] = []
    for c in g_cookies:
        nm = str(c.get("name") or "")
        dom = str(c.get("domain") or "").lstrip(".").lower()
        try:
            exp = int(float(c.get("expires") or 0))
        except (TypeError, ValueError):
            exp = 0
        if exp > 0 and exp < int(now) - 60:
            continue
        if nm in GOOGLE_EXTENDED_AUTH_NAMES:
            any_names.add(nm)
            if dom == "google.com":
                root_names.add(nm)
        if nm in ("SID", "__Secure-1PSID", "__Secure-3PSID") and exp > 0:
            sid_exps.append(exp)
            if exp > max_sid_exp:
                max_sid_exp = exp
    if sid_exps:
        min_sid_exp = min(sid_exps)

    has_root_sid = "SID" in root_names and bool({"__Secure-1PSID", "__Secure-3PSID", "SAPISID"} & root_names)
    has_any_sid = "SID" in any_names or (
        bool({"__Secure-1PSID", "__Secure-3PSID"} & any_names) and "SAPISID" in any_names
    )
    valid_auth = bool(has_root_sid or has_any_sid)
    score = 0
    if has_root_sid:
        score += 120
    elif has_any_sid:
        score += 55
    if "__Secure-1PSID" in root_names:
        score += 25
    if "__Secure-OSID" in any_names or "OSID" in any_names:
        score += 10
    score += min(30, len(g_cookies))
    return {
        "total": len(g_cookies),
        "valid_auth": valid_auth,
        "has_root_sid": has_root_sid,
        "has_any_sid": has_any_sid,
        "auth_names": sorted(any_names),
        "root_auth_names": sorted(root_names),
        "max_exp": max_sid_exp,
        "min_exp": min_sid_exp,
        "score": score,
    }


def _listening_clash_ports(port_start: int = CLASH_SLOT_PORT_START, port_end: int = CLASH_SLOT_PORT_END) -> list[int]:
    """Return localhost ports in [port_start, port_end] actively bound."""
    live: list[int] = []
    for port in range(port_start, port_end + 1):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(0.12)
        try:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                live.append(port)
        except OSError:
            pass
        finally:
            s.close()
    return live


_MIHOMO_NODE_CACHE: tuple[float, dict[str, str]] = (0.0, {})


def _load_mihomo_group_nodes() -> dict[str, str]:
    global _MIHOMO_NODE_CACHE
    now = time.time()
    if _MIHOMO_NODE_CACHE[1] and (now - _MIHOMO_NODE_CACHE[0]) < 60.0:
        return dict(_MIHOMO_NODE_CACHE[1])
    if os.environ.get("AIGC_CLASH_YAML"):
        return {}
    out: dict[str, str] = {}
    try:
        import urllib.request as _ur
        req = _ur.Request(
            os.environ.get("AIGC_MIHOMO_PROXIES_URL") or "http://127.0.0.1:9097/proxies",
            headers={"Authorization": "Bearer " + (os.environ.get("AIGC_MIHOMO_SECRET") or "set-your-secret")},
        )
        with _ur.urlopen(req, timeout=0.6) as r:
            proxies = (json.loads(r.read().decode("utf-8", "replace")) or {}).get("proxies") or {}
        for k, v in proxies.items():
            if isinstance(v, dict) and v.get("now"):
                out[str(k)] = str(v["now"])
    except Exception:
        return {}
    if out:
        _MIHOMO_NODE_CACHE = (now, out)
    return out


def _load_clash_port_node_map(clash_yaml_path: Path | None = None) -> dict[int, str]:
    p = clash_yaml_path or Path(os.environ.get("AIGC_CLASH_YAML") or DEFAULT_CLASH_VERGE_YAML)
    if not p.is_file():
        return {}
    out: dict[int, str] = {}
    try:
        lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return {}
    mihomo = _load_mihomo_group_nodes() if clash_yaml_path is None else {}
    cur_name = ""
    cur_port = 0
    for ln in lines[:600]:
        s = ln.strip()
        if s.startswith("- name:"):
            cur_name = s.split(":", 1)[1].strip().strip("'\"")
            cur_port = 0
        elif s.startswith("port:") and cur_name:
            try:
                cur_port = int(s.split(":", 1)[1].strip())
            except ValueError:
                cur_port = 0
        elif s.startswith("proxy:") and cur_port:
            pn = s.split(":", 1)[1].strip().strip("'\"")
            resolved = mihomo.get(pn or cur_name) or mihomo.get(cur_name) or pn or cur_name
            out[cur_port] = resolved
    return out


def _lookup_manifest_proxy(email: str, vault_manifest_path: Path | None = None) -> tuple[int, str]:
    canon, slug = canonical_email(email)
    mp = vault_manifest_path or Path(os.environ.get("AIGC_VAULT_MANIFEST") or DEFAULT_VAULT_MANIFEST)
    if not mp.is_file():
        return 0, ""
    try:
        doc = json.loads(mp.read_text(encoding="utf-8"))
    except Exception:
        return 0, ""
    accts = doc.get("accounts")
    entries: list[dict[str, Any]] = []
    if isinstance(accts, dict):
        entries = [v for v in accts.values() if isinstance(v, dict)]
    elif isinstance(accts, list):
        entries = [v for v in accts if isinstance(v, dict)]
    for ent in entries:
        e_em, e_slug = canonical_email(ent.get("email") or ent.get("slug") or "")
        if (canon and e_em == canon) or (slug and (e_slug == slug or canonical_slug(ent.get("slug")) == slug)):
            try:
                port = int(ent.get("proxy_port") or 0)
            except (TypeError, ValueError):
                port = 0
            if port > 0:
                return port, str(ent.get("proxy_node") or "")
    return 0, ""


_PROXY_ASSIGN_LOCK = threading.Lock()


def _claimed_proxy_port_counts(
    root: Path,
    vault_manifest_path: Path | None = None,
    *,
    exclude_email: str = "",
) -> dict[int, int]:
    counts: dict[int, int] = {}
    seen_slugs: set[str] = set()
    ex_canon, ex_slug = canonical_email(exclude_email) if exclude_email else ("", "")
    vr = vault_root_dir(root)
    if vr.is_dir():
        for pf in vr.glob("*/pinned_proxy.json"):
            try:
                pd = json.loads(pf.read_text(encoding="utf-8"))
                pt = int(pd.get("proxy_port") or 0)
                if pt <= 0 or pt == 7890:
                    continue
                em = str(pd.get("email") or "").strip()
                c, s = canonical_email(em) if em else ("", pf.parent.name)
                if ex_canon and (c == ex_canon or s == ex_slug or pf.parent.name == ex_slug):
                    continue
                key = c or s or pf.parent.name
                seen_slugs.add(key)
                counts[pt] = counts.get(pt, 0) + 1
            except Exception:
                pass
    mp = vault_manifest_path or Path(os.environ.get("AIGC_VAULT_MANIFEST") or DEFAULT_VAULT_MANIFEST)
    if mp.is_file():
        try:
            doc = json.loads(mp.read_text(encoding="utf-8"))
            accts = doc.get("accounts")
            vals = accts.values() if isinstance(accts, dict) else (accts if isinstance(accts, list) else [])
            for v in vals:
                if not isinstance(v, dict) or not v.get("proxy_port"):
                    continue
                pt = int(v["proxy_port"])
                if pt <= 0 or pt == 7890:
                    continue
                em = str(v.get("email") or "").strip()
                c, s = canonical_email(em) if em else ("", "")
                if ex_canon and (c == ex_canon or s == ex_slug):
                    continue
                key = c or s
                if key and key in seen_slugs:
                    continue
                if key:
                    seen_slugs.add(key)
                counts[pt] = counts.get(pt, 0) + 1
        except Exception:
            pass
    return counts


def _all_claimed_proxy_ports(root: Path, vault_manifest_path: Path | None = None) -> set[int]:
    return set(_claimed_proxy_port_counts(root, vault_manifest_path=vault_manifest_path).keys())


def resolve_pinned_proxy(
    root: Path,
    email: str,
    *,
    auto_assign: bool = True,
    preferred_port: int = 0,
    preferred_node: str = "",
    vault_manifest_path: Path | None = None,
    available_ports: list[int] | None = None,
) -> dict[str, Any]:
    """Return sticky per-account proxy `{proxy_port, proxy_url, proxy_node, source}`."""
    canon, slug = canonical_email(email)
    if not canon:
        return {"proxy_port": 0, "proxy_url": "", "proxy_node": "", "source": "none"}

    pfile = pinned_proxy_path(root, canon)
    existing_raw = _read_json_cached(pfile)
    existing: dict[str, Any] = dict(existing_raw) if isinstance(existing_raw, dict) else {}

    if preferred_port > 0:
        info = {
            "email": canon,
            "slug": slug,
            "proxy_port": int(preferred_port),
            "proxy_url": f"http://127.0.0.1:{int(preferred_port)}",
            "proxy_node": preferred_node or existing.get("proxy_node") or "",
            "source": "explicit",
            "pinned_at": int(time.time()),
        }
        _atomic_write_json(pfile, info)
        return info

    if existing and int(existing.get("proxy_port") or 0) > 0:
        ex_node = str(existing.get("proxy_node") or "")
        if not preferred_node or ex_node == preferred_node:
            port = int(existing["proxy_port"])
            return {
                "email": canon,
                "slug": slug,
                "proxy_port": port,
                "proxy_url": f"http://127.0.0.1:{port}",
                "proxy_node": ex_node,
                "source": str(existing.get("source") or "pinned_file"),
                "pinned_at": int(existing.get("pinned_at") or 0),
            }

    if preferred_node:
        node_map_pref = _load_clash_port_node_map()
        live_pref = set(_listening_clash_ports())
        used_pref = _all_claimed_proxy_ports(root, vault_manifest_path=vault_manifest_path)
        pref_ports = [pt for pt, nm in node_map_pref.items() if nm == preferred_node and (not live_pref or pt in live_pref)]
        if pref_ports:
            free_pref = [pt for pt in pref_ports if pt not in used_pref]
            chosen_pref = int(sorted(free_pref or pref_ports)[0])
            info = {
                "email": canon,
                "slug": slug,
                "proxy_port": chosen_pref,
                "proxy_url": f"http://127.0.0.1:{chosen_pref}",
                "proxy_node": preferred_node,
                "source": "preferred_node_match",
                "pinned_at": int(time.time()),
            }
            _atomic_write_json(pfile, info)
            return info

    m_port, m_node = _lookup_manifest_proxy(canon, vault_manifest_path=vault_manifest_path)
    if m_port > 0:
        info = {
            "email": canon,
            "slug": slug,
            "proxy_port": m_port,
            "proxy_url": f"http://127.0.0.1:{m_port}",
            "proxy_node": m_node,
            "source": "vault_manifest",
            "pinned_at": int(time.time()),
        }
        _atomic_write_json(pfile, info)
        return info

    for pool in WEB_BOT_POOLS:
        cfg_p = root / "bots" / pool / "config.json"
        if not cfg_p.is_file():
            continue
        try:
            cfg = json.loads(cfg_p.read_text(encoding="utf-8"))
        except Exception:
            continue
        for item in cfg.get("accounts") or []:
            if not isinstance(item, dict):
                continue
            em_i, _ = canonical_email(item.get("email") or "")
            if em_i == canon and item.get("proxy_port"):
                p_cfg = int(item["proxy_port"])
                if p_cfg > 0:
                    info = {
                        "email": canon,
                        "slug": slug,
                        "proxy_port": p_cfg,
                        "proxy_url": f"http://127.0.0.1:{p_cfg}",
                        "proxy_node": str(item.get("proxy_node") or ""),
                        "source": f"pool_config:{pool}",
                        "pinned_at": int(time.time()),
                    }
                    _atomic_write_json(pfile, info)
                    return info

    if not auto_assign:
        return {"email": canon, "slug": slug, "proxy_port": 0, "proxy_url": "", "proxy_node": "", "source": "unpinned"}

    used = _all_claimed_proxy_ports(root, vault_manifest_path=vault_manifest_path)
    live_ports = list(available_ports) if available_ports is not None else _listening_clash_ports()
    if not live_ports:
        live_ports = list(range(17912, CLASH_SLOT_PORT_END + 1))
    node_map = _load_clash_port_node_map()
    non_shared = [pt for pt in live_ports if pt != 7890]
    clean_us = [
        pt for pt in non_shared
        if not _is_node_aim_blocked(node_map.get(pt, ""))
        and _node_country_hint(node_map.get(pt, "")) == "US"
        and "AWS" not in str(node_map.get(pt, "")).upper()
    ]
    clean_non_cloud = [
        pt for pt in non_shared
        if not _is_node_aim_blocked(node_map.get(pt, ""))
        and "AWS" not in str(node_map.get(pt, "")).upper()
        and _node_country_hint(node_map.get(pt, "")) not in ("HK", "TW")
    ]
    candidates = [pt for pt in clean_us if pt not in used] or clean_us or [pt for pt in clean_non_cloud if pt not in used] or clean_non_cloud or [pt for pt in non_shared if pt not in used] or non_shared
    if not candidates:
        return {"email": canon, "slug": slug, "proxy_port": 0, "proxy_url": "", "proxy_node": "", "source": "no_slot"}

    idx = int(hashlib.sha256(canon.encode("utf-8")).hexdigest(), 16) % len(candidates)
    chosen = int(candidates[idx])
    info = {
        "email": canon,
        "slug": slug,
        "proxy_port": chosen,
        "proxy_url": f"http://127.0.0.1:{chosen}",
        "proxy_node": node_map.get(chosen, f"acct-slot-{chosen - 17900}" if chosen >= 17901 else ""),
        "source": "clash_slot_auto",
        "pinned_at": int(time.time()),
    }
    _atomic_write_json(pfile, info)
    return info


def load_master_vault_cookies(root: Path, email: str, now_ts: float | None = None) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Load plaintext Google cookies + metadata from `master_state.json` (fallback `email_web_profiles/gmail`)."""
    canon, _ = canonical_email(email)
    if not canon:
        return [], {}
    mp = master_state_path(root, canon)
    if mp.is_file():
        try:
            doc = json.loads(mp.read_text(encoding="utf-8"))
            cookies = sanitize_playwright_cookies(doc.get("cookies") or [], now_ts=now_ts)
            if cookies:
                return cookies, doc
        except Exception:
            pass
    gdir = gmail_profile_dir(root, canon)
    if gdir.is_dir():
        cookies, _ = extract_profile_cookies_plaintext(gdir, domain_filter=is_google_domain, now_ts=now_ts)
        if cookies and summarize_google_cookies(cookies).get("valid_auth"):
            return cookies, {"email": canon, "source": "gmail_profile_dir", "updated_at": int(gdir.stat().st_mtime)}
    return [], {}


def _merge_origins(existing: Any, incoming: Any) -> list[dict[str, Any]]:
    by_orig: dict[str, dict[str, Any]] = {}
    for src in (existing, incoming):
        if not isinstance(src, list):
            continue
        for item in src:
            if not isinstance(item, dict):
                continue
            org = str(item.get("origin") or "").strip()
            if org.startswith(("http://", "https://")):
                by_orig[org] = item
    return list(by_orig.values())


def save_master_vault_cookies(
    root: Path,
    email: str,
    cookies: list[dict[str, Any]],
    *,
    origins: list[dict[str, Any]] | None = None,
    source: str = "",
    verified_ok: bool | None = None,
    keepalive_ts: int = 0,
    pin_proxy: bool = True,
    proxy_port: int = 0,
    proxy_node: str = "",
    authuser: int | None = None,
    replace_stale_google: bool = False,
) -> dict[str, Any]:
    """Save plaintext Google cookies into Master Vault and dual-write `gmail/<slug>/storage_state.json`."""
    canon, slug = canonical_email(email)
    if not canon:
        raise ValueError(f"Invalid email for Google SSO Master Vault: {email!r}")
    now = int(time.time())
    clean_google = sanitize_playwright_cookies(
        cookies,
        filter_fn=lambda c: is_google_domain(str(c.get("domain") or "")),
        now_ts=now,
    )
    existing_cookies, existing_doc = load_master_vault_cookies(root, canon, now_ts=now)
    old_root_sid = _extract_root_google_sid_value(existing_cookies)
    new_root_sid = _extract_root_google_sid_value(clean_google)
    generation_changed = bool(new_root_sid and old_root_sid and new_root_sid != old_root_sid)
    fresh_keys = {
        (str(c.get("name") or ""), str(c.get("domain") or "").strip().lower(), str(c.get("path") or "/") or "/")
        for c in clean_google
    }
    if (replace_stale_google or generation_changed) and clean_google:
        drop_all_auth = generation_changed or bool(
            any(str(c.get("domain") or "").strip().lower().lstrip(".") == "accounts.google.com" and str(c.get("name") or "") == "LSID" for c in clean_google)
        )
        kept_old = []
        for c in existing_cookies:
            ck_key = (str(c.get("name") or ""), str(c.get("domain") or "").strip().lower(), str(c.get("path") or "/") or "/")
            if ck_key in fresh_keys:
                continue
            nm = str(c.get("name") or "")
            dom_clean = str(c.get("domain") or "").strip().lower().lstrip(".")
            if nm in _ALL_GOOGLE_SESSION_COOKIE_NAMES:
                if drop_all_auth:
                    continue
                if dom_clean not in ("google.com", "accounts.google.com", "mail.google.com", "gemini.google.com"):
                    continue
            elif generation_changed and dom_clean != "google.com" and "google." in dom_clean:
                continue
            kept_old.append(c)
        merged = sanitize_playwright_cookies(kept_old + clean_google, now_ts=now)
    else:
        kept_old = [
            c for c in existing_cookies
            if (str(c.get("name") or ""), str(c.get("domain") or "").strip().lower(), str(c.get("path") or "/") or "/") not in fresh_keys
        ]
        merged = sanitize_playwright_cookies(kept_old + clean_google, now_ts=now)
    gsum = summarize_google_cookies(merged, now_ts=now)
    if (
        "SID" not in (gsum.get("root_auth_names") or ())
        and not verified_ok
        and (str(source or "").startswith(("pool:", "bots/")) or not existing_cookies)
    ):
        return {
            "ok": False,
            "skipped": "no_root_google_sid",
            "email": canon,
            "slug": slug,
            "has_root_sid": False,
            "cookies_count": len(merged),
        }

    eff_au = max(0, int(authuser)) if authuser is not None else max(0, int(existing_doc.get("authuser") or 0))
    doc = {
        "email": canon,
        "slug": slug,
        "authuser": eff_au,
        "updated_at": now,
        "source": source or str(existing_doc.get("source") or "vault"),
        "has_root_sid": gsum["has_root_sid"],
        "valid_auth": gsum["valid_auth"],
        "cookie_expires_at": gsum["max_exp"],
        "cookies": merged,
        "origins": _merge_origins(existing_doc.get("origins"), origins),
    }
    _atomic_write_json(master_state_path(root, canon), doc)

    gdir = gmail_profile_dir(root, canon)
    gdir.mkdir(parents=True, mode=0o700, exist_ok=True)
    _atomic_write_json(gdir / "storage_state.json", {"cookies": merged, "origins": doc["origins"]})
    if (replace_stale_google or generation_changed) and merged:
        for _sync_dir in (v10_bundle_dir(root, canon), gdir):
            _db_chk = _resolve_cookies_db_path(_sync_dir)
            if _db_chk is not None and _db_chk.is_file() and not _active_chrome_owns_profile(_sync_dir):
                try:
                    _write_v10_sqlite_fallback(_sync_dir, merged)
                except Exception:
                    pass

    pinned = (
        resolve_pinned_proxy(root, canon, auto_assign=pin_proxy, preferred_port=proxy_port, preferred_node=proxy_node)
        if (pin_proxy or proxy_port > 0)
        else resolve_pinned_proxy(root, canon, auto_assign=False)
    )

    sm_p = seal_manifest_path(root, canon)
    sm: dict[str, Any] = {}
    if sm_p.is_file():
        try:
            sm = json.loads(sm_p.read_text(encoding="utf-8"))
        except Exception:
            sm = {}
    sm.update({
        "email": canon,
        "slug": slug,
        "has_master_sid": bool(gsum["valid_auth"]),
        "has_root_sid": bool(gsum["has_root_sid"]),
        "has_plaintext_state": bool(merged),
        "cookies_count": len(merged),
        "cookie_expires_at": int(gsum["max_exp"] or 0),
        "pinned_proxy_port": int(pinned.get("proxy_port") or 0),
        "proxy_node": str(pinned.get("proxy_node") or ""),
        "authuser": eff_au,
        "source": doc["source"],
        "updated_at": now,
    })
    if verified_ok is True:
        sm["last_verified_ok"] = True
        sm["last_verified_at"] = now
        sm["last_sealed_at"] = now
        if not int(sm.get("first_sealed_at") or 0):
            sm["first_sealed_at"] = now
        sm.pop("revoked_reason", None)
    elif verified_ok is not None:
        sm["last_verified_ok"] = bool(verified_ok)
        sm["last_verified_at"] = now
    if keepalive_ts > 0:
        sm["last_keepalive_at"] = int(keepalive_ts)
    _atomic_write_json(sm_p, sm)
    if verified_ok is True and bool(gsum["has_root_sid"]) and int(pinned.get("proxy_port") or 0) not in (0, 7890):
        with contextlib.suppress(Exception):
            record_solidification_ledger_event(
                root,
                canon,
                sealed=True,
                source=str(doc["source"] or ""),
                proxy_port=int(pinned.get("proxy_port") or 0),
                proxy_node=str(pinned.get("proxy_node") or ""),
                now_ts=now,
            )
    return {
        "email": canon,
        "slug": slug,
        "cookies_count": len(merged),
        "summary": gsum,
        "pinned_proxy": pinned,
        "seal_manifest": sm,
    }


def _active_chrome_owns_profile(profile_dir: Path) -> bool:
    slock = profile_dir / "SingletonLock"
    if not slock.is_symlink():
        return False
    try:
        target = os.readlink(slock)
        m = re.search(r"-(\d+)$", target)
        if not m:
            return False
        pid = int(m.group(1))
        if not os.path.exists(f"/proc/{pid}"):
            return False
        argv = Path(f"/proc/{pid}/cmdline").read_bytes()
        real = str(profile_dir.resolve()).encode("utf-8")
        return real in argv or str(profile_dir).encode("utf-8") in argv
    except Exception:
        return False


def find_chrome_pids_owning_profile(profile_dir: Path, *, include_headless: bool = True) -> list[int]:
    """Return live Chromium/Chrome PIDs currently using `profile_dir` as `--user-data-dir`."""
    p_raw = str(profile_dir)
    try:
        p_res = str(profile_dir.resolve())
    except Exception:
        p_res = p_raw
    needles = {
        f"--user-data-dir={p_raw}",
        f"--user-data-dir={p_res}",
    }
    pids: list[int] = []
    proc_root = Path("/proc")
    if not proc_root.is_dir():
        return pids
    for entry in proc_root.iterdir():
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        if pid == os.getpid():
            continue
        try:
            raw = (entry / "cmdline").read_bytes()
        except OSError:
            continue
        if not raw:
            continue
        parts = [x.decode("utf-8", errors="ignore") for x in raw.split(b"\x00") if x]
        if not parts:
            continue
        exe = os.path.basename(parts[0]).lower()
        if "chrome" not in exe and "chromium" not in exe and "wayfern" not in exe:
            continue
        if not any(arg in needles for arg in parts[1:]):
            continue
        if not include_headless and any(arg.startswith("--headless") for arg in parts[1:]):
            continue
        pids.append(pid)
    slock = profile_dir / "SingletonLock"
    if slock.is_symlink():
        try:
            m = re.search(r"-(\d+)$", os.readlink(slock))
            if m:
                spid = int(m.group(1))
                if spid not in pids and spid != os.getpid() and (proc_root / str(spid)).exists():
                    parts = [
                        x.decode("utf-8", errors="ignore")
                        for x in (proc_root / str(spid) / "cmdline").read_bytes().split(b"\x00")
                        if x
                    ]
                    if parts and any(arg in needles for arg in parts[1:]):
                        if include_headless or not any(arg.startswith("--headless") for arg in parts[1:]):
                            pids.append(spid)
        except Exception:
            pass
    return sorted(set(pids))


def terminate_chrome_owning_profile(
    profile_dir: Path,
    *,
    include_headless: bool = False,
    timeout_sec: float = 3.0,
) -> list[int]:
    """Cleanly terminate Chrome instances owning `profile_dir` and clear stale Singleton* only after exit."""
    import signal as _signal

    pids = find_chrome_pids_owning_profile(profile_dir, include_headless=include_headless)
    if not pids:
        return []
    for pid in pids:
        try:
            os.kill(pid, _signal.SIGTERM)
        except OSError:
            pass
    dl = time.time() + max(0.3, float(timeout_sec))
    while time.time() < dl:
        alive = [p for p in pids if Path(f"/proc/{p}").exists()]
        if not alive:
            break
        time.sleep(0.15)
    still = [p for p in pids if Path(f"/proc/{p}").exists()]
    for pid in still:
        try:
            os.kill(pid, _signal.SIGKILL)
        except OSError:
            pass
    if still:
        time.sleep(0.2)
    _invalidate_sqlite_cookie_cache(profile_dir)
    if not _active_chrome_owns_profile(profile_dir):
        for lk in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
            lp = profile_dir / lk
            if lp.is_symlink() or lp.exists():
                try:
                    lp.unlink()
                except OSError:
                    pass
    return pids


def normalize_chrome_profile_for_launch(
    profile_dir: Path,
    *,
    clean_locks: bool = True,
    reset_crash_state: bool = True,
) -> dict[str, Any]:
    """Prepare an idle Chrome user-data-dir so it launches cleanly without crash/profile-error bubbles."""
    profile_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    if _active_chrome_owns_profile(profile_dir):
        return {"ok": False, "locked": True, "profile_dir": str(profile_dir)}
    if clean_locks:
        for lk in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
            lp = profile_dir / lk
            if lp.is_symlink() or lp.exists():
                try:
                    lp.unlink()
                except OSError:
                    pass
    scrubbed = 0
    try:
        scrubbed = int(scrub_duplicate_google_cookies_sqlite(profile_dir) or 0)
    except Exception:
        scrubbed = 0
    prefs_fixed = False
    sessions_purged = 0
    if reset_crash_state:
        def_dir = profile_dir / "Default"
        def_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
        sess_dir = def_dir / "Sessions"
        if sess_dir.is_dir():
            try:
                shutil.rmtree(sess_dir, ignore_errors=True)
                sessions_purged += 1
            except Exception:
                pass
        for legacy_sf in ("Current Session", "Current Tabs", "Last Session", "Last Tabs"):
            lp_sf = def_dir / legacy_sf
            if lp_sf.is_file() or lp_sf.is_symlink():
                try:
                    lp_sf.unlink()
                    sessions_purged += 1
                except OSError:
                    pass
        prefs_path = def_dir / "Preferences"
        pdoc: dict[str, Any] = {}
        if prefs_path.is_file():
            try:
                loaded = json.loads(prefs_path.read_text(encoding="utf-8", errors="ignore"))
                if isinstance(loaded, dict):
                    pdoc = loaded
            except Exception:
                try:
                    prefs_path.rename(prefs_path.with_suffix(f".corrupt.{int(time.time())}"))
                except OSError:
                    pass
                pdoc = {}
        prof_sec = pdoc.setdefault("profile", {})
        if not isinstance(prof_sec, dict):
            prof_sec = {}
            pdoc["profile"] = prof_sec
        prof_sec["exit_type"] = "Normal"
        prof_sec["exited_cleanly"] = True
        sess_sec = pdoc.setdefault("session", {})
        if not isinstance(sess_sec, dict):
            sess_sec = {}
            pdoc["session"] = sess_sec
        sess_sec["restore_on_startup"] = 5
        sess_sec.pop("startup_urls", None)
        sess_sec.pop("urls_to_restore_on_startup", None)
        try:
            _atomic_write_json(prefs_path, pdoc)
            prefs_fixed = True
        except Exception:
            pass
    return {
        "ok": True,
        "locked": False,
        "scrubbed_cookies": scrubbed,
        "prefs_fixed": prefs_fixed,
        "sessions_purged": sessions_purged,
        "profile_dir": str(profile_dir),
    }


def _inject_cookies_via_playwright(
    profile_dir: Path,
    merged_cookies: list[dict[str, Any]],
    *,
    proxy_url: str = "",
) -> bool:
    """Launch short-lived headless Chromium with `--password-store=basic` to flush `v10` Cookies DB."""
    import asyncio as _asyncio
    import concurrent.futures as _cf
    in_loop = False
    try:
        _asyncio.get_running_loop()
        in_loop = True
    except RuntimeError:
        in_loop = False
    if not in_loop:
        try:
            in_loop = _asyncio._get_running_loop() is not None
        except Exception:
            in_loop = False
    if in_loop:
        with _cf.ThreadPoolExecutor(max_workers=1) as _ex:
            return bool(_ex.submit(
                _inject_cookies_via_playwright_impl,
                profile_dir,
                merged_cookies,
                proxy_url=proxy_url,
            ).result(timeout=60))
    try:
        return _inject_cookies_via_playwright_impl(profile_dir, merged_cookies, proxy_url=proxy_url)
    except Exception as exc:
        if "asyncio loop" in str(exc).lower():
            with _cf.ThreadPoolExecutor(max_workers=1) as _ex:
                return bool(_ex.submit(
                    _inject_cookies_via_playwright_impl,
                    profile_dir,
                    merged_cookies,
                    proxy_url=proxy_url,
                ).result(timeout=60))
        return False


def _inject_cookies_via_playwright_impl(
    profile_dir: Path,
    merged_cookies: list[dict[str, Any]],
    *,
    proxy_url: str = "",
) -> bool:
    """Inner Playwright flush implementation."""
    if _active_chrome_owns_profile(profile_dir):
        return False
    try:
        from patchright.sync_api import sync_playwright  # type: ignore
    except Exception:
        try:
            from playwright.sync_api import sync_playwright
        except Exception:
            return False

    for lock_fn in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
        lp = profile_dir / lock_fn
        if lp.is_symlink() or lp.exists():
            try:
                lp.unlink()
            except OSError:
                pass

    chrome_bin = (
        os.environ.get("CHROME_BIN")
        or shutil.which("google-chrome")
        or shutil.which("chromium")
        or shutil.which("chromium-browser")
    )
    args = [
        "--disable-blink-features=AutomationControlled",
        "--password-store=basic",
        "--use-mock-keychain",
        "--no-first-run",
        "--no-default-browser-check",
        "--no-sandbox",
        "--disable-setuid-sandbox",
        "--disable-dev-shm-usage",
        "--disable-gpu",
        "--disable-background-networking",
        "--disable-sync",
        DBSC_DISABLE_FEATURES_ARG,
    ]
    kw: dict[str, Any] = {
        "user_data_dir": str(profile_dir),
        "headless": True,
        "locale": "zh-CN",
        "viewport": {"width": 1366, "height": 900},
        "args": args,
        "ignore_default_args": ["--enable-automation"],
        "timeout": 45000,
    }
    if proxy_url:
        kw["proxy"] = {"server": proxy_url, "bypass": "127.0.0.1,localhost"}
    if chrome_bin:
        kw["executable_path"] = chrome_bin

    ensure_signin_disabled_pref(profile_dir)
    with sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(**kw)
        try:
            if merged_cookies:
                ctx.add_cookies(merged_cookies)
            ctx.storage_state(path=str(profile_dir / "storage_state.json"))
        finally:
            ctx.close()
    ensure_signin_disabled_pref(profile_dir)
    return True


def _invalidate_sqlite_cookie_cache(profile_or_db: Path | None = None) -> None:
    with _CHROMIUM_KEYS_LOCK:
        if profile_or_db is None:
            _SQLITE_COOKIE_CACHE.clear()
            _PEEK_SUMMARY_CACHE.clear()
            _JSON_FILE_CACHE.clear()
            _STORAGE_GOOGLE_ROWS_CACHE.clear()
            _STORAGE_SID_FP_CACHE.clear()
            return
        prefix = str(profile_or_db)
        for k in [k for k in _SQLITE_COOKIE_CACHE if str(k[0]).startswith(prefix)]:
            _SQLITE_COOKIE_CACHE.pop(k, None)
        for k in [k for k in _PEEK_SUMMARY_CACHE if str(k[0]).startswith(prefix)]:
            _PEEK_SUMMARY_CACHE.pop(k, None)
        for k in [k for k in _JSON_FILE_CACHE if str(k[0]).startswith(prefix)]:
            _JSON_FILE_CACHE.pop(k, None)
        for k in [k for k in _STORAGE_GOOGLE_ROWS_CACHE if str(k[0]).startswith(prefix)]:
            _STORAGE_GOOGLE_ROWS_CACHE.pop(k, None)
        for k in [k for k in _STORAGE_SID_FP_CACHE if str(k[0]).startswith(prefix)]:
            _STORAGE_SID_FP_CACHE.pop(k, None)


def _write_v10_sqlite_fallback(profile_dir: Path, merged_cookies: list[dict[str, Any]]) -> bool:
    _invalidate_sqlite_cookie_cache(profile_dir)
    """Write a Chromium v24-compatible v10 (`peanuts`) Cookies SQLite DB adapting dynamically to any Cookies schema."""
    from Crypto.Cipher import AES
    from Crypto.Protocol.KDF import PBKDF2

    db_path = profile_dir / "Default" / "Cookies"
    db_path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    for _suf in ("-wal", "-shm", "-journal"):
        try:
            Path(str(db_path) + _suf).unlink(missing_ok=True)
        except OSError:
            pass
    key = PBKDF2(b"peanuts", b"saltysalt", 16, 1)
    now_utc = int((time.time() + EPOCH_OFFSET) * 1e6)
    con = sqlite3.connect(str(db_path))
    try:
        con.execute("CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT)")
        con.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('version', '24')")
        con.execute(
            "CREATE TABLE IF NOT EXISTS cookies("
            "creation_utc INTEGER NOT NULL DEFAULT 0, host_key TEXT NOT NULL, "
            "top_frame_site_key TEXT NOT NULL DEFAULT '', name TEXT NOT NULL, value TEXT NOT NULL DEFAULT '', "
            "encrypted_value BLOB NOT NULL DEFAULT X'', path TEXT NOT NULL DEFAULT '/', "
            "expires_utc INTEGER NOT NULL DEFAULT 0, is_secure INTEGER NOT NULL DEFAULT 0, "
            "is_httponly INTEGER NOT NULL DEFAULT 0, last_access_utc INTEGER NOT NULL DEFAULT 0, "
            "has_expires INTEGER NOT NULL DEFAULT 1, is_persistent INTEGER NOT NULL DEFAULT 1, "
            "priority INTEGER NOT NULL DEFAULT 1, samesite INTEGER NOT NULL DEFAULT 1, "
            "source_scheme INTEGER NOT NULL DEFAULT 2, source_port INTEGER NOT NULL DEFAULT 443, "
            "last_update_utc INTEGER NOT NULL DEFAULT 0, source_type INTEGER NOT NULL DEFAULT 0, "
            "has_cross_site_ancestor INTEGER NOT NULL DEFAULT 0)"
        )
        col_rows = con.execute("PRAGMA table_info(cookies)").fetchall()
        col_names = [str(r[1]) for r in col_rows]
        col_types = {str(r[1]): str(r[2] or "").upper() for r in col_rows}
        con.execute("DELETE FROM cookies")
        placeholders = ",".join(["?"] * len(col_names))
        sql = f"INSERT OR REPLACE INTO cookies({','.join(col_names)}) VALUES({placeholders})"
        for idx_c, c in enumerate(merged_cookies):
            host = str(c.get("domain") or "")
            name = str(c.get("name") or "")
            val = str(c.get("value") or "")
            path = str(c.get("path") or "/")
            exp = float(c.get("expires") or 0)
            exp_utc = int((exp + EPOCH_OFFSET) * 1e6) if exp > 0 else 0
            is_sec = int(bool(c.get("secure")))
            is_http = int(bool(c.get("httpOnly")))
            ss_i = {"None": 0, "Lax": 1, "Strict": 2}.get(str(c.get("sameSite") or "Lax"), 1)
            body = hashlib.sha256(host.encode("utf-8")).digest() + val.encode("utf-8")
            pad = 16 - (len(body) % 16)
            ct = AES.new(key, AES.MODE_CBC, b" " * 16).encrypt(body + bytes([pad] * pad))
            known: dict[str, Any] = {
                "creation_utc": now_utc + idx_c,
                "host_key": host,
                "top_frame_site_key": "",
                "name": name,
                "value": "",
                "encrypted_value": b"v10" + ct,
                "path": path,
                "expires_utc": exp_utc,
                "is_secure": is_sec,
                "is_httponly": is_http,
                "last_access_utc": now_utc + idx_c,
                "has_expires": 1 if exp_utc > 0 else 0,
                "is_persistent": 1 if exp_utc > 0 else 0,
                "priority": 1,
                "samesite": ss_i,
                "source_scheme": 2 if is_sec else 1,
                "source_port": 443 if is_sec else 80,
                "last_update_utc": now_utc + idx_c,
                "source_type": 0,
                "has_cross_site_ancestor": 0,
            }
            row_vals: list[Any] = []
            for cname in col_names:
                if cname in known:
                    row_vals.append(known[cname])
                else:
                    ctyp = col_types.get(cname, "")
                    row_vals.append(b"" if "BLOB" in ctyp else ("" if ("TEXT" in ctyp or "CHAR" in ctyp) else 0))
            con.execute(sql, row_vals)
        con.commit()
    finally:
        con.close()
    return db_path.is_file()


def scrub_duplicate_google_cookies_sqlite(profile_dir: Path) -> int:
    """Drop older duplicate Google cookie rows (e.g. stale has_cross_site_ancestor=0 vs newer 1)."""
    db_path = profile_dir / "Default" / "Cookies"
    if not db_path.is_file() or _active_chrome_owns_profile(profile_dir):
        return 0
    try:
        con = sqlite3.connect(str(db_path))
    except Exception:
        return 0
    deleted = 0
    try:
        cols = {str(r[1]) for r in con.execute("PRAGMA table_info(cookies)").fetchall()}
        if not ({"host_key", "name", "path", "creation_utc", "has_cross_site_ancestor"} <= cols):
            return 0
        top_expr = "top_frame_site_key" if "top_frame_site_key" in cols else "''"
        rows = con.execute(
            f"SELECT rowid, host_key, {top_expr}, name, path, creation_utc, has_cross_site_ancestor "
            "FROM cookies WHERE host_key LIKE ? OR host_key LIKE ? "
            "ORDER BY creation_utc DESC, has_cross_site_ancestor DESC, rowid DESC",
            ("%google.%", "%youtube.com"),
        ).fetchall()
        seen: set[tuple[str, str, str, str]] = set()
        drop_ids: list[int] = []
        for rowid, host, top_k, name, path, cr_utc, anc in rows:
            key = (str(host or ""), str(top_k or ""), str(name or ""), str(path or ""))
            if key in seen:
                drop_ids.append(int(rowid))
            else:
                seen.add(key)
        if drop_ids:
            con.executemany("DELETE FROM cookies WHERE rowid = ?", [(i,) for i in drop_ids])
            con.commit()
            deleted = len(drop_ids)
    except Exception:
        return 0
    finally:
        con.close()
    if deleted:
        _invalidate_sqlite_cookie_cache(profile_dir)
    return deleted


def inject_plaintext_cookies_v10(
    profile_dir: Path,
    google_cookies: list[dict[str, Any]],
    *,
    preserve_app_domains: tuple[str, ...] = (),
    extra_app_cookies: list[dict[str, Any]] | None = None,
    proxy_url: str = "",
    flush_sqlite: bool = True,
    clear_v11_chrome_marker: bool = True,
    acct_name: str = "",
    authuser: int = 0,
) -> dict[str, Any]:
    """Write plaintext Google SSO (+ optional app) cookies into `profile_dir` in Chromium `v10` format."""
    _invalidate_sqlite_cookie_cache(profile_dir)
    profile_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    preserved: list[dict[str, Any]] = []
    if preserve_app_domains:
        existing_all, _ = extract_profile_cookies_plaintext(profile_dir)
        for c in existing_all:
            dom = str(c.get("domain") or "")
            if any(domain_matches(dom, d) for d in preserve_app_domains):
                preserved.append(c)

    incoming_google = sanitize_playwright_cookies(
        google_cookies,
        filter_fn=lambda c: is_google_domain(str(c.get("domain") or "")),
    )
    incoming_app = sanitize_playwright_cookies(extra_app_cookies or [])
    merged = sanitize_playwright_cookies(preserved + incoming_google + incoming_app)

    db_info = inspect_chrome_cookies_summary(profile_dir)
    if not _active_chrome_owns_profile(profile_dir):
        if "v11" in (db_info.get("prefixes") or []) or db_info.get("anon_only"):
            for rel in ("Default/Cookies", "Default/Cookies-wal", "Default/Cookies-shm", "Cookies", "Cookies-wal", "Cookies-shm"):
                tp = profile_dir / rel
                if tp.is_file():
                    try:
                        tp.unlink()
                    except OSError:
                        pass

    origins: list[Any] = []
    sf = profile_dir / "storage_state.json"
    if sf.is_file():
        try:
            old_doc = json.loads(sf.read_text(encoding="utf-8"))
            if isinstance(old_doc, dict) and isinstance(old_doc.get("origins"), list):
                origins = old_doc["origins"]
        except Exception:
            pass
    _atomic_write_json(sf, {"cookies": merged, "origins": origins})

    flushed = False
    if merged:
        if flush_sqlite:
            flushed = _inject_cookies_via_playwright(profile_dir, merged, proxy_url=proxy_url)
        else:
            _write_v10_sqlite_fallback(profile_dir, merged)

    ensure_signin_disabled_pref(profile_dir)

    if clear_v11_chrome_marker and acct_name:
        parent_prof = profile_dir.parent
        if parent_prof.parent.name in ("gemini-web", "google-web"):
            authu_f = parent_prof / f"{acct_name}.authuser"
            try:
                authu_f.write_text(f"{max(0, int(authuser))}\n", encoding="utf-8")
            except OSError:
                pass
        mp_chrome = parent_prof / f"{acct_name}.chrome"
        if mp_chrome.is_file():
            try:
                mp_chrome.unlink()
            except OSError:
                pass
        mp_seeded = parent_prof / f"{acct_name}.seeded"
        if mp_seeded.is_file():
            try:
                mp_seeded.unlink()
            except OSError:
                pass

    return {
        "ok": bool(merged),
        "google_cookies": len(incoming_google),
        "app_cookies": len(incoming_app),
        "preserved_app_cookies": len(preserved),
        "total_cookies": len(merged),
        "sqlite_flushed": flushed,
    }


def profile_has_valid_google_auth(profile_dir: Path, *, now_ts: float | None = None) -> bool:
    """True ONLY when profile has real Google SID / 1PSID / SAPISID (never True for NID/AEC shells)."""
    if not profile_dir.is_dir():
        return False
    info = inspect_chrome_cookies_summary(profile_dir, now_ts=now_ts)
    if info.get("storage_state_valid") or info.get("google_any_sid"):
        return True
    return False


def _storage_state_has_deepseek_token(profile_dir: Path) -> bool:
    sf = profile_dir / "storage_state.json"
    if sf.is_file():
        try:
            doc = json.loads(sf.read_text(encoding="utf-8", errors="ignore"))
            for org in (doc.get("origins") or []) if isinstance(doc, dict) else []:
                if not isinstance(org, dict):
                    continue
                origin_url = str(org.get("origin") or "").lower()
                if "deepseek" not in origin_url:
                    continue
                for ls in org.get("localStorage") or []:
                    if not isinstance(ls, dict):
                        continue
                    k = str(ls.get("name") or "")
                    v = str(ls.get("value") or "").strip()
                    if k in ("userToken", "auth_token") and v and v not in ("null", "undefined", '""'):
                        return True
        except Exception:
            pass
    return False


def profile_has_kaggle_auth(profile_dir: Path, *, now_ts: float | None = None) -> bool:
    if not profile_dir.is_dir():
        return False
    cookies, _ = extract_profile_cookies_plaintext(
        profile_dir,
        domain_filter=lambda h: domain_matches(h, "kaggle.com"),
        now_ts=now_ts,
    )
    return any(str(c.get("name") or "") in KAGGLE_AUTH_COOKIE_NAMES for c in cookies)


_NOISE_LOCAL_STORAGE_SUBSTRS = (
    "twk_", "tawk", "sentry", "crashlytics", "intercom", "posthog",
    "amplitude", "crisp", "statsig", "_grecaptcha", "turnstile",
    "cf_", "ga_", "apx_customer_session",
)


def _free_pool_has_saved_token_or_storage_auth(profile_dir: Path, pool: str) -> bool:
    """Detect persisted API key / JWT / verified session in `bots/<pool>/state/tokens/<acct>.json`."""
    try:
        tok_file = profile_dir.parent.parent / "state" / "tokens" / f"{profile_dir.name}.json"
        if tok_file.is_file():
            doc = json.loads(tok_file.read_text(encoding="utf-8", errors="ignore"))
            if isinstance(doc, dict):
                if pool in ("aistudio", "apinex"):
                    return bool(str(doc.get("api_key") or "").strip())
                if pool == "onemin":
                    return bool(str(doc.get("api_key") or doc.get("jwt_token") or "").strip())
                if any(str(doc.get(k) or "").strip() for k in ("api_key", "jwt_token", "access_token", "bearer_token")):
                    return True
                if bool(doc.get("session_ok")):
                    return True
    except Exception:
        pass
    if pool in ("aistudio", "apinex", "onemin"):
        return False
    sf = profile_dir / "storage_state.json"
    if sf.is_file():
        try:
            sdoc = json.loads(sf.read_text(encoding="utf-8", errors="ignore"))
            if isinstance(sdoc, dict):
                for origin_item in sdoc.get("origins") or []:
                    if not isinstance(origin_item, dict):
                        continue
                    for kv in origin_item.get("localStorage") or []:
                        if not isinstance(kv, dict):
                            continue
                        k = str(kv.get("name") or "").lower()
                        v = str(kv.get("value") or "").strip()
                        if not v or v in ("null", "undefined", "{}", "[]", "false"):
                            continue
                        if any(ns in k for ns in _NOISE_LOCAL_STORAGE_SUBSTRS):
                            continue
                        if any(tok in k for tok in ("supabase.auth.token", "sb-", "firebase:authuser", "clerk", "access_token", "id_token", "auth_token")):
                            return True
        except Exception:
            pass
    return False


def _profile_has_any_app_auth(profile_dir: Path, pool: str, now_ts: float | None = None) -> bool:
    if pool == "deepseek-web" and _storage_state_has_deepseek_token(profile_dir):
        return True
    if pool in FREE_GATEWAY_POOLS:
        if _free_pool_has_saved_token_or_storage_auth(profile_dir, pool):
            return True
        if pool in ("aistudio", "apinex"):
            return False
    domains = APP_COOKIE_DOMAINS.get(pool)
    auth_names = APP_AUTH_COOKIE_NAMES.get(pool)
    if not domains or not auth_names:
        return False
    cookies, _ = extract_profile_cookies_plaintext(
        profile_dir,
        domain_filter=lambda h: any(domain_matches(h, d) for d in domains),
        now_ts=now_ts,
    )
    for c in cookies:
        nm = str(c.get("name") or "")
        if nm in auth_names:
            return True
        if pool in FREE_THIRD_PARTY_POOLS and (nm.startswith("sb-") and "auth-token" in nm):
            return True
    return False


def quarantine_anonymous_shells(
    root: Path,
    pools: tuple[str, ...] = ("gmail", "gemini-web", "google-web", "chatgpt-web", "deepseek-web", *FREE_GATEWAY_POOLS),
) -> dict[str, Any]:
    """Identify and clean anonymous Google shell `Cookies` DBs blocking SSO inheritance."""
    cleaned: list[dict[str, str]] = []
    skipped_active: list[str] = []
    for pool in pools:
        if pool == "gmail":
            base = root / "state/email_web_profiles/gmail"
        else:
            base = root / "bots" / pool / "profiles"
        if not base.is_dir():
            continue
        for prof_dir in sorted(base.iterdir()):
            if not prof_dir.is_dir() or prof_dir.name.startswith("."):
                continue
            info = inspect_chrome_cookies_summary(prof_dir)
            if not info.get("has_db"):
                continue
            if info.get("google_any_sid") or info.get("storage_state_valid"):
                continue
            if pool in APP_COOKIE_DOMAINS and _profile_has_any_app_auth(prof_dir, pool):
                continue
            if not info.get("anon_only"):
                continue
            if _active_chrome_owns_profile(prof_dir):
                skipped_active.append(f"{pool}/{prof_dir.name}")
                continue
            removed_files: list[str] = []
            for rel in ("Default/Cookies", "Default/Cookies-wal", "Default/Cookies-shm", "Cookies", "Cookies-wal", "Cookies-shm"):
                tp = prof_dir / rel
                if tp.is_file():
                    try:
                        tp.unlink()
                        removed_files.append(rel)
                    except OSError:
                        pass
            if pool == "gemini-web":
                marker = base / f"{prof_dir.name}.chrome"
                if marker.is_file():
                    try:
                        marker.unlink()
                        removed_files.append(marker.name)
                    except OSError:
                        pass
            if removed_files:
                cleaned.append({"pool": pool, "profile": prof_dir.name, "removed": ",".join(removed_files)})
    return {
        "cleaned_count": len(cleaned),
        "cleaned": cleaned,
        "skipped_active": skipped_active,
    }


def _find_pool_accounts_for_email(root: Path, email: str, pools: tuple[str, ...] = WEB_BOT_POOLS) -> dict[str, list[dict[str, Any]]]:
    canon, slug = canonical_email(email)
    out: dict[str, list[dict[str, Any]]] = {p: [] for p in pools}
    if not canon:
        return out
    for pool in pools:
        cfg_p = root / "bots" / pool / "config.json"
        if not cfg_p.is_file():
            continue
        try:
            cfg = json.loads(cfg_p.read_text(encoding="utf-8"))
        except Exception:
            continue
        for item in cfg.get("accounts") or []:
            if not isinstance(item, dict) or not item.get("name"):
                continue
            raw_i_em = str(item.get("email") or "").strip()
            if not raw_i_em:
                ef_i = root / "bots" / pool / "profiles" / f"{item['name']}.email"
                if ef_i.is_file():
                    try:
                        raw_i_em = ef_i.read_text(encoding="utf-8", errors="ignore").strip()
                    except OSError:
                        raw_i_em = ""
            i_em, i_slug = canonical_email(raw_i_em)
            if (i_em and i_em == canon) or (slug and i_slug == slug):
                out[pool].append(item)
    return out


def _sync_pool_config_proxy(root: Path, pool: str, acct_name: str, proxy_port: int, proxy_node: str, *, force_update: bool = False) -> None:
    if proxy_port <= 0:
        return
    cfg_p = root / "bots" / pool / "config.json"
    if not cfg_p.is_file():
        return
    try:
        cfg = json.loads(cfg_p.read_text(encoding="utf-8"))
    except Exception:
        return
    changed = False
    for item in cfg.get("accounts") or []:
        if isinstance(item, dict) and str(item.get("name") or "") == acct_name:
            cur_port = int(item.get("proxy_port") or 0)
            if not cur_port or (force_update and cur_port != int(proxy_port)):
                item["proxy_port"] = int(proxy_port)
                if proxy_node:
                    item["proxy_node"] = proxy_node
                changed = True
    if changed:
        _atomic_write_json(cfg_p, cfg, mode=0o644)


_BRIDGE_STATE_SUBDIR = {
    "chatgpt-web": "state",
    "gemini-web": "state-gemini",
    "deepseek-web": "state-deepseek",
    "google-web": "state-google",
}


def clear_pool_slot_cooldown(
    root: Path,
    pool: str,
    acct_name: str,
    *,
    new_detail: str = "synced_from_gmail_vault",
    preserve_states: tuple[str, ...] = (),
) -> bool:
    """Clear stale logged_out/invalid/unsupported cooldown in BOTH accounts-status.json and mcp-bridge cooldowns.json."""
    cleared = False
    preserve_set = {str(s).strip().lower() for s in (preserve_states or ()) if str(s).strip()}
    blocked_by_state = False
    st_p = root / "bots" / pool / "state" / "accounts-status.json"
    if st_p.is_file():
        try:
            doc = json.loads(st_p.read_text(encoding="utf-8"))
            accts = doc.get("accounts")
            if isinstance(accts, dict) and isinstance(accts.get(acct_name), dict):
                rec = accts[acct_name]
                cur_state = str(rec.get("state") or rec.get("status") or "").lower()
                if cur_state in preserve_set:
                    blocked_by_state = True
                elif cur_state in ("invalid", "logged_out", "unsupported", "captcha", "error", "check-failed", "cf_wall") or int(float(rec.get("until") or 0)) > 0 or int(float(rec.get("cooldown_until") or 0)) > 0:
                    rec["state"] = "ok"
                    rec["until"] = 0
                    rec["cooldown_until"] = 0
                    rec["detail"] = new_detail
                    rec.pop("last_error_ts", None)
                    accts[acct_name] = rec
                    _atomic_write_json(st_p, doc, mode=0o644)
                    cleared = True
        except Exception:
            pass
    sub = _BRIDGE_STATE_SUBDIR.get(pool)
    if sub and not blocked_by_state:
        cd_p = root / "mcp-bridge" / sub / "cooldowns.json"
        if cd_p.is_file():
            try:
                cd = json.loads(cd_p.read_text(encoding="utf-8"))
                if isinstance(cd, dict) and acct_name in cd:
                    cd.pop(acct_name, None)
                    _atomic_write_json(cd_p, cd, mode=0o644)
                    cleared = True
            except Exception:
                pass
    return cleared


_PROXY_HEALTH_CACHE: dict[int, tuple[float, dict[str, Any]]] = {}
_PROXY_HEALTH_TTL = 120.0
_BAD_AIM_IP_PREFIXES = ("104.251.122.", "207.32.218.", "203.10.96.", "108.181.24.", "67.159.48.", "142.202.242.", "162.251.162.")
_BAD_AIM_NODE_MARKERS = (
    "0.1倍",
    "0.01倍",
    "避免晚高峰",
    "合适下载使用",
    "美国01-",
    "美国02-",
    "美国03-",
    "美国08-",
    "洛杉矶08",
    "圣何塞01",
    "圣何塞02",
    "圣何塞03",
    "圣何塞04",
    "台湾",
    "AWS新加坡",
    "新加坡 |",
    "新加坡01-",
    "新加坡05-",
    "日本东京",
)


def _node_country_hint(node_name: str) -> str:
    n = str(node_name or "")
    if not n:
        return ""
    up = n.upper()
    if "美国" in n or "US" in up or "圣何塞" in n or "洛杉矶" in n:
        return "US"
    if "日本" in n or "JP" in up:
        return "JP"
    if "新加坡" in n or "SG" in up:
        return "SG"
    if "台湾" in n or "TW" in up:
        return "TW"
    if "香港" in n or "HK" in up:
        return "HK"
    return ""



def compute_sid_fingerprint(cookies: list[dict[str, Any]] | None) -> str:
    """Return a 12-hex SHA-256 fingerprint of the root Google SID/1PSID so we can distinguish shared vs independent sessions without logging raw secrets."""
    raw_sid = _extract_root_google_sid_value(cookies or [])
    if not raw_sid:
        for c in (cookies or []):
            if isinstance(c, dict) and str(c.get("name") or "") in ("SID", "__Secure-1PSID", "__Secure-3PSID") and c.get("value"):
                raw_sid = str(c.get("value") or "")
                break
    if not raw_sid:
        return ""
    return hashlib.sha256(raw_sid.encode("utf-8")).hexdigest()[:12]


def is_cloned_browser_source(source: str) -> bool:
    s = str(source or "").strip().lower()
    return s.startswith(("batch_chrome:", "local_chrome:", "thinkbook_chrome", "donut:", "chrome_import", "host_companion"))


def classify_session_isolation(
    seal_manifest: dict[str, Any] | None,
    current_sid_fp: str = "",
    gmail_sess_record: dict[str, Any] | None = None,
) -> str:
    """Classify whether Master Vault holds an independent server-minted SID or a SID cloned from the user's local browser."""
    sm = seal_manifest if isinstance(seal_manifest, dict) else {}
    grec = gmail_sess_record if isinstance(gmail_sess_record, dict) else {}
    cur_fp = str(current_sid_fp or sm.get("sid_fingerprint") or "").strip()
    imp_fp = str(sm.get("imported_sid_fingerprint") or "").strip()
    explicit = str(sm.get("session_isolation") or "").strip()
    src = str(sm.get("source") or "").strip()
    g_src = str(grec.get("source") or "").strip()
    g_method = str(grec.get("last_method") or "").strip()
    if int(sm.get("decoupled_at") or 0) > 0 or g_method in ("shadow_fork_independent", "auto_password_totp"):
        if not imp_fp or (cur_fp and cur_fp != imp_fp):
            return "independent_server_sid"
    if cur_fp and imp_fp:
        return "shared_cloned_sid" if cur_fp == imp_fp else "independent_server_sid"
    if is_cloned_browser_source(src) or (not imp_fp and is_cloned_browser_source(g_src)):
        return "shared_cloned_sid"
    if explicit in ("independent_server_sid", "shared_cloned_sid"):
        return explicit
    if src:
        return "independent_server_sid"
    return "unknown"


_GEO_BROWSER_PROFILES: dict[str, tuple[str, str]] = {
    "US": ("America/Los_Angeles", "en-US"),
    "CA": ("America/Toronto", "en-US"),
    "GB": ("Europe/London", "en-GB"),
    "DE": ("Europe/Berlin", "en-US"),
    "NL": ("Europe/Amsterdam", "en-US"),
    "SG": ("Asia/Singapore", "en-SG"),
    "JP": ("Asia/Tokyo", "en-US"),
    "KR": ("Asia/Seoul", "en-US"),
    "TW": ("Asia/Taipei", "zh-TW"),
    "HK": ("Asia/Hong_Kong", "zh-HK"),
    "AU": ("Australia/Sydney", "en-AU"),
}


def geo_browser_context_kwargs(country_or_node: str = "", *, port: int = 0) -> dict[str, str]:
    """Return Playwright timezone_id & locale aligned with the Clash exit node country to eliminate Asia/Shanghai TZ-IP spoofing alerts."""
    ctry = str(country_or_node or "").strip().upper()
    if len(ctry) != 2:
        ctry = _node_country_hint(str(country_or_node or ""))
    if not ctry and int(port or 0) > 0:
        nm = _load_clash_port_node_map().get(int(port), "")
        ctry = _node_country_hint(nm)
    tz_id, loc = _GEO_BROWSER_PROFILES.get(ctry, ("Asia/Singapore", "en-US"))
    return {"timezone_id": tz_id, "locale": loc, "geo_country": ctry or "SG"}


def _is_node_aim_blocked(node_name: str) -> bool:
    n = str(node_name or "")
    return bool(n and any(m in n for m in _BAD_AIM_NODE_MARKERS))


def probe_clash_proxy_port(
    port: int,
    *,
    timeout: float = 2.5,
    check_geo: bool = False,
    check_ai_mode: bool = False,
    check_kaggle: bool = False,
    force_refresh: bool = False,
) -> dict[str, Any]:
    """Check whether local Clash HTTP proxy port is reachable to external internet (Google + optional Kaggle / AI Mode)."""
    p = int(port or 0)
    if p <= 0:
        return {"ok": False, "country": "", "port": p, "ai_mode_ok": False, "kaggle_ok": False}
    now = time.time()
    if force_refresh:
        _PROXY_HEALTH_CACHE.pop(p, None)
    cached = _PROXY_HEALTH_CACHE.get(p)
    if (not force_refresh) and cached and (now - cached[0]) < _PROXY_HEALTH_TTL:
        if (
            ((not check_geo) or cached[1].get("geo_checked"))
            and ((not check_ai_mode) or cached[1].get("ai_mode_checked"))
            and ((not check_kaggle) or cached[1].get("kaggle_checked"))
        ):
            return dict(cached[1])
    node_name = _load_clash_port_node_map().get(p, "")
    node_geo = _node_country_hint(node_name)
    node_blocked = _is_node_aim_blocked(node_name) or (check_ai_mode and node_geo in ("SG", "TW", "HK", "CN"))
    info: dict[str, Any] = {
        "ok": False,
        "country": node_geo,
        "port": p,
        "node": node_name,
        "ai_mode_ok": (not node_blocked),
        "kaggle_ok": False,
        "geo_checked": bool(check_geo),
        "ai_mode_checked": bool(check_ai_mode),
        "kaggle_checked": bool(check_kaggle),
    }
    try:
        with socket.create_connection(("127.0.0.1", p), timeout=0.4):
            pass
    except OSError:
        info["ai_mode_ok"] = False
        _PROXY_HEALTH_CACHE[p] = (now, info)
        return info
    try:
        import urllib.request as _ur
        ph = _ur.ProxyHandler({"http": f"http://127.0.0.1:{p}", "https": f"http://127.0.0.1:{p}"})
        op = _ur.build_opener(ph)
        if check_geo:
            try:
                with op.open("http://ip-api.com/json/?fields=countryCode,city,isp,org,as,query", timeout=timeout) as r:
                    d = json.loads(r.read().decode("utf-8", "replace"))
                    if d.get("countryCode"):
                        info["ok"] = True
                        info["country"] = str(d.get("countryCode") or "").upper()
                        info["city"] = str(d.get("city") or "")
                        ip_q = str(d.get("query") or "")
                        info["ip"] = ip_q
                        isp_blob = " ".join(str(d.get(k) or "") for k in ("isp", "org", "as")).lower()
                        info["isp"] = str(d.get("isp") or d.get("org") or "")
                        info["is_cloud"] = any(k in isp_blob for k in ("amazon", "aws", "as16509", "alibaba", "aliyun", "tencent", "oracle", "google cloud", "digitalocean", "vultr", "linode"))
                        if any(ip_q.startswith(pref) for pref in _BAD_AIM_IP_PREFIXES):
                            info["ai_mode_ok"] = False
            except Exception:
                pass
        if not info["ok"]:
            with op.open("http://www.gstatic.com/generate_204", timeout=timeout) as r:
                if r.status in (200, 204):
                    info["ok"] = True
        if info["ok"]:
            # Require actual HTTPS TLS tunnel to both accounts.google.com and mail.google.com so stalled nodes fail fast
            try:
                for _g_url in ("https://accounts.google.com/ServiceLogin?service=mail&passive=true", "https://mail.google.com/mail/"):
                    tls_req = _ur.Request(
                        _g_url,
                        headers={
                            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/145.0.0.0 Safari/537.36",
                            "X-Proxy-Probe-Pad": "p" * 2400,
                        },
                    )
                    _t_dl0 = time.time()
                    with op.open(tls_req, timeout=min(max(float(timeout), 3.0), 3.6)) as tr:
                        if int(getattr(tr, "status", 200)) not in (200, 204):
                            info["ok"] = False
                            break
                        _sl_chunk = tr.read(16384 if "ServiceLogin" in _g_url else 8192)
                        if isinstance(_sl_chunk, (bytes, bytearray)):
                            if len(_sl_chunk) < (2048 if "ServiceLogin" in _g_url else 1024) or (time.time() - _t_dl0) > 4.5:
                                info["ok"] = False
                                break
            except Exception:
                info["ok"] = False
        if info["ok"] and check_kaggle:
            info["kaggle_checked"] = True
            try:
                _kt0 = time.time()
                kreq = _ur.Request(
                    "https://www.kaggle.com/account/login",
                    headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/145.0.0.0 Safari/537.36"},
                )
                with op.open(kreq, timeout=min(max(float(timeout), 3.0), 3.5)) as kr:
                    _kb = kr.read(2048)
                    info["kaggle_latency_ms"] = int((time.time() - _kt0) * 1000)
                    info["kaggle_ok"] = int(getattr(kr, "status", 200)) < 500 and len(_kb) > 100
            except Exception:
                info["kaggle_ok"] = False
        if info["ok"] and check_ai_mode and info.get("ai_mode_ok", True):
            info["ai_mode_checked"] = True
            try:
                req = _ur.Request(
                    "https://www.google.com/search?udm=50&hl=en&gl=us",
                    headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/145.0.0.0 Safari/537.36"},
                )
                with op.open(req, timeout=max(timeout, 3.5)) as rg:
                    body = rg.read(32768).decode("utf-8", "ignore").lower()
                    rg_u = (rg.url or "").lower()
                    if rg.status == 429 or "sorry/index" in rg_u or "www.google.com." in rg_u or "www.google.co." in rg_u or "not currently available on your device or account" in body or "ai mode is not currently available" in body:
                        info["ai_mode_ok"] = False
                    elif rg.status >= 400:
                        info["ai_mode_ok"] = False
            except Exception:
                info["ai_mode_ok"] = False
    except Exception:
        pass
    if not info.get("ok"):
        info["ai_mode_ok"] = False
        info["kaggle_ok"] = False
    _PROXY_HEALTH_CACHE[p] = (now, info)
    return info


def ensure_live_proxy_for_email(
    root: Path,
    email: str,
    *,
    prefer_us: bool = False,
    check_connectivity: bool = True,
    check_kaggle: bool = False,
    exclude_ports: set[int] | list[int] | tuple[int, ...] | None = None,
    force_probe: bool = False,
) -> dict[str, Any]:
    """Ensure pinned Clash proxy port is alive (auto-heals dead/429/Kaggle-unreachable/AI-Mode-blocked ports)."""
    canon, slug = canonical_email(email)
    excl = {int(x) for x in (exclude_ports or ()) if int(x or 0) > 0}
    for bad_pt in excl:
        _PROXY_HEALTH_CACHE.pop(bad_pt, None)
    pinned = resolve_pinned_proxy(root, canon, auto_assign=True)
    port = int(pinned.get("proxy_port") or 0)
    locked_geo = str(pinned.get("original_country") or _node_country_hint(str(pinned.get("proxy_node") or "")) or "").upper()
    if locked_geo in ("CN", "HK", "MO"):
        locked_geo = ""
    if not canon or port <= 0 or not check_connectivity:
        return pinned

    def _port_ok(pst: dict[str, Any]) -> bool:
        return bool(pst.get("ok")) and (not check_kaggle or bool(pst.get("kaggle_ok")))

    # Keep already-verified sealed accounts pinned ONLY if their port is not excluded and passes live cleanliness
    sm_p = seal_manifest_path(root, canon)
    if port not in excl and sm_p.is_file():
        try:
            sm_doc = json.loads(sm_p.read_text(encoding="utf-8", errors="ignore"))
            if isinstance(sm_doc, dict) and sm_doc.get("last_verified_ok") and sm_doc.get("has_master_sid"):
                st_sealed = probe_clash_proxy_port(port, timeout=3.5, check_geo=False, check_ai_mode=prefer_us, check_kaggle=check_kaggle, force_refresh=force_probe)
                if not _port_ok(st_sealed):
                    time.sleep(0.35)
                    st_sealed = probe_clash_proxy_port(port, timeout=4.2, check_geo=False, check_ai_mode=prefer_us, check_kaggle=check_kaggle, force_refresh=True)
                if (
                    _port_ok(st_sealed)
                    and not any(m in str(st_sealed.get("node") or pinned.get("proxy_node") or "") for m in ("0.1倍", "0.01倍", "合适下载使用", "避免晚高峰"))
                    and (not prefer_us or (not _is_node_aim_blocked(st_sealed.get("node", "")) and st_sealed.get("ai_mode_ok", True)))
                ):
                    return pinned
        except Exception:
            pass

    st = {"ok": False} if port in excl else probe_clash_proxy_port(port, check_geo=True, check_ai_mode=prefer_us, check_kaggle=check_kaggle, force_refresh=force_probe)
    _is_throttled_cur = any(m in str(st.get("node") or pinned.get("proxy_node") or "") for m in ("0.1倍", "0.01倍", "合适下载使用", "避免晚高峰"))
    if (
        port not in excl
        and _port_ok(st)
        and not _is_throttled_cur
        and (not prefer_us or st.get("ai_mode_ok", True))
        and not st.get("is_cloud")
        and st.get("country") not in ("CN", "HK", "MO")
        and (not prefer_us or st.get("country") in ("US", ""))
    ):
        return pinned
    _ephemeral_us_only = bool(
        prefer_us
        and port not in excl
        and _port_ok(st)
        and not _is_throttled_cur
        and st.get("country") not in ("CN", "HK", "MO", "US")
    )

    with _PROXY_ASSIGN_LOCK:
        pinned = resolve_pinned_proxy(root, canon, auto_assign=True)
        port = int(pinned.get("proxy_port") or 0)
        live_ports = _listening_clash_ports()
        if not live_ports:
            return pinned
        port_counts = _claimed_proxy_port_counts(root, exclude_email=canon)
        node_map = _load_clash_port_node_map()
        unused_ports = [pt for pt in live_ports if pt != 7890 and pt != port and pt not in excl and port_counts.get(pt, 0) == 0]
        reused_ports = [pt for pt in live_ports if pt != 7890 and pt != port and pt not in excl and port_counts.get(pt, 0) > 0]
        # Rotate deterministically per email so accounts spread evenly across healthy clean nodes
        rot = int(hashlib.sha256(canon.encode("utf-8")).hexdigest(), 16)
        if unused_ports:
            r0 = rot % len(unused_ports)
            unused_ports = unused_ports[r0:] + unused_ports[:r0]
        if reused_ports:
            r1 = rot % len(reused_ports)
            reused_ports = reused_ports[r1:] + reused_ports[:r1]
        def _sort_key(pt: int) -> tuple[int, int, int]:
            nm = node_map.get(pt, "")
            cnt = port_counts.get(pt, 0)
            blk = 1 if (prefer_us and _is_node_aim_blocked(nm)) else 0
            geo_k = 0 if (not prefer_us or _node_country_hint(nm) == "US") else 1
            return (cnt, blk, geo_k)
        unused_ports = sorted(unused_ports, key=_sort_key)
        reused_ports = sorted(reused_ports, key=_sort_key)
        ordered = unused_ports + reused_ports

        chosen = 0
        chosen_geo = ""
        from concurrent.futures import ThreadPoolExecutor as _TPE
        cands = (
            [pt for pt in ordered if not (prefer_us and _is_node_aim_blocked(node_map.get(pt, "")))][:48]
            or ordered[:48]
        )
        if cands:
            with _TPE(max_workers=min(16, len(cands))) as pool_exec:
                probe_res = list(pool_exec.map(lambda c: (c, probe_clash_proxy_port(c, timeout=2.5, check_geo=True, check_ai_mode=prefer_us, check_kaggle=check_kaggle)), cands))
            if not any(_port_ok(cst) for _, cst in probe_res):
                rem_cands = [pt for pt in ordered if pt not in set(cands)][:48]
                if rem_cands:
                    with _TPE(max_workers=min(16, len(rem_cands))) as pool_exec:
                        probe_res.extend(
                            pool_exec.map(lambda c: (c, probe_clash_proxy_port(c, timeout=2.5, check_geo=True, check_ai_mode=prefer_us, check_kaggle=check_kaggle)), rem_cands)
                        )
            def _rank(item: tuple[int, dict[str, Any]], *, is_current: bool = False) -> tuple[int, int, int, int, int, int, int, int]:
                cand, cst = item
                if not cst.get("ok"):
                    return (9, 9, 9, 9, 9, 9, 999999, 999999)
                nm_c = str(cst.get("node") or node_map.get(cand, "") or "")
                throttled = 1 if any(m in nm_c for m in ("0.1倍", "0.01倍", "合适下载使用", "避免晚高峰")) else 0
                kag_ms = int(cst.get("kaggle_latency_ms") or 0)
                kag_rank = (0 if kag_ms < 2200 else 1) if (not check_kaggle or cst.get("kaggle_ok")) else 7
                aim_rank = (0 if cst.get("ai_mode_ok", True) else 5) if prefer_us else 0
                cloud_rank = 1 if cst.get("is_cloud") else 0
                ctry = str(cst.get("country") or "")
                if prefer_us:
                    geo_rank = 0 if ctry == "US" else (1 if ctry == "" else (4 if ctry in ("CN", "HK", "MO") else 2))
                elif locked_geo:
                    geo_rank = 0 if ctry == locked_geo else (1 if ctry == "" else (4 if ctry in ("CN", "HK", "MO") else 2))
                else:
                    geo_rank = 3 if ctry in ("CN", "HK", "MO") else 0
                cnt_rank = port_counts.get(cand, 0)
                if is_current and cnt_rank > 0:
                    cnt_rank = max(0, cnt_rank)
                lat_tier = min(9, kag_ms // 500) if kag_ms > 0 else 2
                tie_rot = (rot ^ (cand * 2654435761)) & 0xFFFFF
                return (throttled, kag_rank, aim_rank, geo_rank, cloud_rank, lat_tier, cnt_rank, tie_rot)
            best_cand, best_st = min(probe_res, key=lambda it: _rank(it, is_current=False))
            if _port_ok(best_st) and ((not _port_ok(st)) or _rank((best_cand, best_st), is_current=False) < _rank((port, st), is_current=True)):
                chosen = best_cand
                chosen_geo = str(best_st.get("country") or "")
        if not chosen and _port_ok(st):
            return pinned

        if not chosen:
            return pinned

        node_name = node_map.get(chosen) or (f"{chosen_geo} slot :{chosen}" if chosen_geo else f"clash :{chosen}")
        prev_hist = list(pinned.get("proxy_history") or []) if isinstance(pinned.get("proxy_history"), list) else []
        if port > 0 and int(chosen) != port:
            prev_hist.append({
                "at": int(time.time()),
                "old_port": int(port),
                "old_node": str(pinned.get("proxy_node") or ""),
                "new_port": int(chosen),
                "new_node": node_name,
            })
        eff_orig_geo = locked_geo or chosen_geo or _node_country_hint(node_name)
        info = {
            "email": canon,
            "slug": slug,
            "proxy_port": int(chosen),
            "proxy_url": f"http://127.0.0.1:{int(chosen)}",
            "proxy_node": node_name,
            "original_country": eff_orig_geo,
            "proxy_history": prev_hist[-8:],
            "source": "ephemeral_us_aim" if _ephemeral_us_only else "auto_healed_live",
            "pinned_at": int(time.time()),
        }
        if not _ephemeral_us_only:
            _atomic_write_json(pinned_proxy_path(root, canon), info)
            if sm_p.is_file():
                with contextlib.suppress(Exception):
                    _sm_u = json.loads(sm_p.read_text(encoding="utf-8", errors="ignore"))
                    if isinstance(_sm_u, dict):
                        _sm_u["pinned_proxy_port"] = int(chosen)
                        _sm_u["proxy_node"] = node_name
                        _atomic_write_json(sm_p, _sm_u)
    _sync_targets = ("google-web", "google-media") if _ephemeral_us_only else (*WEB_BOT_POOLS, "workbuddy")
    for pool in _sync_targets:
        for item in _find_pool_accounts_for_email(root, canon, pools=(pool,)).get(pool, []):
            _sync_pool_config_proxy(
                root,
                pool,
                str(item.get("name") or ""),
                chosen,
                node_name,
                force_update=True,
            )
    return info


def fanout_google_sso_to_pools(
    root: Path,
    email: str,
    *,
    google_cookies: list[dict[str, Any]] | None = None,
    app_cookies_by_pool: dict[str, list[dict[str, Any]]] | None = None,
    target_pools: tuple[str, ...] = WEB_BOT_POOLS,
    overwrite_existing: bool = True,
    flush_sqlite: bool = True,
) -> dict[str, Any]:
    """Propagate plaintext Google SSO (+ optional app) cookies + pinned proxy to matching Web Bot pools."""
    canon, slug = canonical_email(email)
    eff_au = get_email_authuser(root, canon)
    if not canon:
        return {"ok": False, "error": "invalid_email"}

    if google_cookies is None:
        google_cookies, _ = load_master_vault_cookies(root, canon)
    gsum = summarize_google_cookies(google_cookies or [])
    if not google_cookies or not gsum["valid_auth"]:
        return {
            "ok": False,
            "email": canon,
            "error": "master_vault_missing_valid_sid",
            "cookies_count": len(google_cookies or []),
        }

    pinned = resolve_pinned_proxy(root, canon, auto_assign=True)
    proxy_url = str(pinned.get("proxy_url") or "")
    proxy_port = int(pinned.get("proxy_port") or 0)
    proxy_node = str(pinned.get("proxy_node") or "")

    matched = _find_pool_accounts_for_email(root, canon, pools=target_pools)
    synced: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for pool in target_pools:
        items = matched.get(pool) or []
        extra_app = list((app_cookies_by_pool or {}).get(pool) or [])
        for item in items:
            acct = str(item.get("name") or "")
            pdir = root / "bots" / pool / "profiles" / acct
            has_valid = profile_has_valid_google_auth(pdir)
            if has_valid and not overwrite_existing and not extra_app:
                _sync_pool_config_proxy(
                    root, pool, acct, proxy_port, proxy_node,
                    force_update=True,
                )
                skipped.append({"pool": pool, "account": acct, "reason": "already_valid"})
                continue
            preserve = APP_COOKIE_DOMAINS.get(pool, ())
            preserved_app: list[dict[str, Any]] = []
            if preserve:
                ex_all, _ = extract_profile_cookies_plaintext(pdir)
                for c in ex_all:
                    if any(domain_matches(str(c.get("domain") or ""), d) for d in preserve):
                        preserved_app.append(c)

            restored_bundle = restore_v10_profile_bundle(
                root,
                canon,
                pdir,
                preserve_app_local_storage=bool(preserve),
                clear_v11_chrome_marker=True,
                acct_name=acct,
                authuser=eff_au,
            )
            if restored_bundle:
                existing_g, _ = extract_profile_cookies_plaintext(pdir)
                existing_g = [c for c in existing_g if is_google_domain(str(c.get("domain") or ""))]
                merged_g = sanitize_playwright_cookies(existing_g + google_cookies)
                merged_app = sanitize_playwright_cookies(preserved_app + extra_app)
                all_sc = sanitize_playwright_cookies(merged_g + merged_app)
                if all_sc:
                    if flush_sqlite:
                        _inject_cookies_via_playwright(pdir, all_sc, proxy_url=proxy_url)
                    else:
                        _write_v10_sqlite_fallback(pdir, all_sc)
                old_origins: list[Any] = []
                sf_p = pdir / "storage_state.json"
                if sf_p.is_file():
                    try:
                        od = json.loads(sf_p.read_text(encoding="utf-8"))
                        if isinstance(od, dict) and isinstance(od.get("origins"), list):
                            old_origins = od["origins"]
                    except Exception:
                        pass
                _atomic_write_json(sf_p, {"cookies": all_sc, "origins": old_origins})
                res = {
                    "ok": True,
                    "google_cookies": len(google_cookies),
                    "app_cookies": len(extra_app),
                    "preserved_app_cookies": len(preserved_app),
                    "total_cookies": len(all_sc),
                    "sqlite_flushed": True,
                    "bundle_restored": True,
                }
            else:
                res = inject_plaintext_cookies_v10(
                    pdir,
                    google_cookies,
                    preserve_app_domains=preserve,
                    extra_app_cookies=extra_app,
                    proxy_url=proxy_url,
                    flush_sqlite=flush_sqlite,
                    clear_v11_chrome_marker=True,
                    acct_name=acct,
                    authuser=eff_au,
                )
            if pool in ("gemini-web", "google-web"):
                try:
                    em_file = pdir.parent / f"{acct}.email"
                    em_file.write_text(canon + "\n", encoding="utf-8")
                except OSError:
                    pass
            _sync_pool_config_proxy(root, pool, acct, proxy_port, proxy_node, force_update=True)
            if pool in ("chatgpt-web", "deepseek-web", *FREE_THIRD_PARTY_POOLS):
                _auth_names = APP_AUTH_COOKIE_NAMES.get(pool, frozenset())
                _extra_has_auth = any(str(c.get("name") or "") in _auth_names for c in (extra_app or []))
                if res.get("ok") and (_extra_has_auth or _profile_has_any_app_auth(pdir, pool)):
                    clear_pool_slot_cooldown(
                        root,
                        pool,
                        acct,
                        new_detail="synced_from_gmail_vault",
                        preserve_states=("cf_wall",),
                    )
            elif res.get("ok") and pool in ("gemini-web", "google-web", "google-media", "aistudio"):
                if profile_has_valid_google_auth(pdir):
                    clear_pool_slot_cooldown(
                        root,
                        pool,
                        acct,
                        new_detail="synced_from_gmail_vault",
                        preserve_states=("captcha", "blocked", "restricted_403", "auth_403", "auth_403_illegal", "cf_wall"),
                    )
            synced.append({"pool": pool, "account": acct, **res})

    sm_p = seal_manifest_path(root, canon)
    sm: dict[str, Any] = {}
    if sm_p.is_file():
        try:
            sm = json.loads(sm_p.read_text(encoding="utf-8"))
        except Exception:
            sm = {}
    now = int(time.time())
    pp_map = sm.get("propagated_pools") if isinstance(sm.get("propagated_pools"), dict) else {}
    for row in synced:
        pp_map[f"{row['pool']}/{row['account']}"] = {
            "synced_at": now,
            "google_cookies": row.get("google_cookies", 0),
            "app_cookies": row.get("app_cookies", 0),
            "sqlite_flushed": bool(row.get("sqlite_flushed")),
        }
    sm["propagated_pools"] = pp_map
    sm["last_sync_at"] = now
    sm["pinned_proxy_port"] = proxy_port
    sm["proxy_node"] = proxy_node
    _atomic_write_json(sm_p, sm)
    return {
        "ok": True,
        "email": canon,
        "slug": slug,
        "pinned_proxy": pinned,
        "synced": synced,
        "skipped": skipped,
    }


def record_google_sso_success(
    root: Path,
    email: str,
    *,
    source_pool: str,
    source_profile_dir: Path | None = None,
    cookies: list[dict[str, Any]] | None = None,
    origins: list[dict[str, Any]] | None = None,
    verified_ok: bool = True,
    propagate: bool = True,
    flush_sqlite: bool = True,
    proxy_port: int = 0,
    proxy_node: str = "",
) -> dict[str, Any]:
    """Bidirectional sink: capture plaintext cookies from any successful login -> Master Vault -> 4 pools."""
    canon, slug = canonical_email(email)
    if not canon:
        return {"ok": False, "error": "invalid_email"}
    all_extracted = list(cookies or [])
    if not all_extracted and source_profile_dir is not None and source_profile_dir.is_dir():
        all_extracted, _ = extract_profile_cookies_plaintext(source_profile_dir)

    g_extracted = [c for c in all_extracted if is_google_domain(str(c.get("domain") or ""))]
    if not g_extracted:
        return {"ok": False, "email": canon, "error": "no_google_cookies_extracted"}

    gsum = summarize_google_cookies(g_extracted)
    if not gsum["valid_auth"]:
        return {"ok": False, "email": canon, "error": "no_valid_google_sid", "summary": gsum}

    bundle_res: dict[str, Any] = {}
    if source_profile_dir is not None and source_profile_dir.is_dir() and verified_ok:
        try:
            bundle_res = snapshot_v10_profile_bundle(root, canon, source_profile_dir)
        except Exception as exc:
            bundle_res = {"ok": False, "error": str(exc)}
    saved = save_master_vault_cookies(
        root,
        canon,
        g_extracted,
        origins=origins,
        source=f"pool:{source_pool}",
        verified_ok=verified_ok,
        keepalive_ts=int(time.time()) if verified_ok else 0,
        pin_proxy=True,
        proxy_port=int(proxy_port or 0),
        proxy_node=str(proxy_node or ""),
        replace_stale_google=bool(verified_ok),
    )
    merged_google, _ = load_master_vault_cookies(root, canon)
    if not merged_google:
        merged_google = g_extracted

    gdir = gmail_profile_dir(root, canon)
    if source_pool != "gmail" and flush_sqlite and not _active_chrome_owns_profile(gdir):
        try:
            if not restore_v10_profile_bundle(root, canon, gdir):
                inject_plaintext_cookies_v10(
                    gdir,
                    merged_google,
                    proxy_url=str((saved.get("pinned_proxy") or {}).get("proxy_url") or ""),
                    flush_sqlite=flush_sqlite,
                )
        except Exception:
            pass

    app_cookies_by_pool: dict[str, list[dict[str, Any]]] = {}
    for app_pool, domains in APP_COOKIE_DOMAINS.items():
        hits = [c for c in all_extracted if any(domain_matches(str(c.get("domain") or ""), d) for d in domains)]
        if hits:
            app_cookies_by_pool[app_pool] = hits

    fanout_res: dict[str, Any] = {}
    if propagate:
        other_pools = tuple(p for p in WEB_BOT_POOLS if p != source_pool or app_cookies_by_pool.get(p))
        if other_pools:
            fanout_res = fanout_google_sso_to_pools(
                root,
                canon,
                google_cookies=merged_google,
                app_cookies_by_pool=app_cookies_by_pool,
                target_pools=other_pools,
                overwrite_existing=True,
                flush_sqlite=flush_sqlite,
            )
    return {
        "ok": True,
        "email": canon,
        "slug": slug,
        "saved": saved,
        "v10_bundle": bundle_res,
        "fanout": fanout_res,
    }


_ROTATING_GOOGLE_AUTH_COOKIES = (
    "SID",
    "HSID",
    "SSID",
    "APISID",
    "SAPISID",
    "__Secure-1PSID",
    "__Secure-3PSID",
    "__Secure-1PAPISID",
    "__Secure-3PAPISID",
    "__Secure-1PSIDTS",
    "__Secure-3PSIDTS",
    "__Secure-1PSIDCC",
    "__Secure-3PSIDCC",
)


def _read_storage_state_google_cookies(profile_dir: Path) -> list[dict[str, Any]]:
    sf = profile_dir / "storage_state.json"
    if not sf.is_file():
        return []
    try:
        doc = json.loads(sf.read_text(encoding="utf-8", errors="ignore"))
        raw = doc.get("cookies") if isinstance(doc, dict) else []
        if not isinstance(raw, list):
            return []
        return [c for c in raw if isinstance(c, dict) and is_google_domain(str(c.get("domain") or ""))]
    except Exception:
        return []


def collect_freshest_google_cookies(
    root: Path,
    email: str,
    *,
    include_live_pools: bool = True,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Collect & merge the freshest Google cookies across Master Vault, v10 bundle, Gmail profile, and live pools."""
    canon, slug = canonical_email(email)
    if not canon:
        return [], {"email": "", "sources": []}
    now = time.time()
    candidates: list[tuple[str, list[dict[str, Any]]]] = []

    master_ck, _ = load_master_vault_cookies(root, canon)
    if master_ck:
        candidates.append(("master_vault", master_ck))

    vdir = v10_bundle_dir(root, canon)
    if vdir.is_dir():
        v_ck, _ = extract_profile_cookies_plaintext(vdir)
        v_g = [c for c in v_ck if is_google_domain(str(c.get("domain") or ""))]
        if v_g:
            candidates.append(("v10_bundle", v_g))

    gdir = gmail_profile_dir(root, canon)
    if gdir.is_dir():
        g_ck, _ = extract_profile_cookies_plaintext(gdir)
        g_sql = [c for c in g_ck if is_google_domain(str(c.get("domain") or ""))]
        if g_sql:
            candidates.append(("gmail_profile:sqlite", sanitize_playwright_cookies(g_sql, now_ts=now)))
        g_ss = _read_storage_state_google_cookies(gdir)
        if g_ss:
            candidates.append(("gmail_profile:storage_state", sanitize_playwright_cookies(g_ss, now_ts=now)))

    if include_live_pools:
        pool_map = _find_pool_accounts_for_email(root, canon, pools=WEB_BOT_POOLS)
        for pool_name, items in pool_map.items():
            for row in items:
                acct = str(row.get("name") or "").strip()
                if not acct:
                    continue
                pdir = root / "bots" / pool_name / "profiles" / acct
                if not pdir.is_dir():
                    continue
                p_ck, _ = extract_profile_cookies_plaintext(pdir)
                p_sql = [c for c in p_ck if is_google_domain(str(c.get("domain") or ""))]
                if p_sql:
                    candidates.append((f"pool:{pool_name}/{acct}:sqlite", sanitize_playwright_cookies(p_sql, now_ts=now)))
                p_ss = _read_storage_state_google_cookies(pdir)
                if p_ss:
                    candidates.append((f"pool:{pool_name}/{acct}:storage_state", sanitize_playwright_cookies(p_ss, now_ts=now)))

    cleaned_candidates: list[tuple[str, list[dict[str, Any]], str, float, float]] = []
    for src_name, ck_list in candidates:
        cleaned = sanitize_playwright_cookies(
            ck_list,
            filter_fn=lambda c: is_google_domain(str(c.get("domain") or "")),
            now_ts=now,
        )
        if not cleaned:
            continue
        root_sid_val = _extract_root_google_sid_value(cleaned)
        psidts_exp = max(
            [float(c.get("expires") or 0) for c in cleaned if c.get("name") in ("__Secure-1PSIDTS", "__Secure-3PSIDTS")]
            or [0.0]
        )
        sid_exp = max(
            [float(c.get("expires") or 0) for c in cleaned if c.get("name") in ("SID", "__Secure-1PSID", "__Secure-3PSID")]
            or [0.0]
        )
        cleaned_candidates.append((src_name, cleaned, root_sid_val, sid_exp, psidts_exp))

    authoritative_sid = ""
    for src_name, _cl, r_sid, _se, _pe in cleaned_candidates:
        if src_name == "master_vault" and r_sid:
            authoritative_sid = r_sid
            break
    if not authoritative_sid:
        with_sid = [x for x in cleaned_candidates if x[2]]
        if with_sid:
            authoritative_sid = max(with_sid, key=lambda x: (x[4], x[3]))[2]

    source_stats: list[dict[str, Any]] = []
    best_psidts_src = ""
    best_psidts_exp = 0.0
    best_sid_src = ""
    best_sid_exp = 0.0
    same_gen_sources: list[tuple[str, list[dict[str, Any]], float, float]] = []
    for src_name, cleaned, r_sid, sid_exp, psidts_exp in cleaned_candidates:
        if authoritative_sid and r_sid and r_sid != authoritative_sid:
            continue
        if authoritative_sid and not r_sid and any(c.get("name") in _ALL_GOOGLE_SESSION_COOKIE_NAMES for c in cleaned):
            continue
        same_gen_sources.append((src_name, cleaned, sid_exp, psidts_exp))
        if psidts_exp >= best_psidts_exp and psidts_exp > 0:
            best_psidts_exp = psidts_exp
            best_psidts_src = src_name
        if sid_exp >= best_sid_exp and sid_exp > 0:
            best_sid_exp = sid_exp
            best_sid_src = src_name
        source_stats.append({
            "source": src_name,
            "count": len(cleaned),
            "sid_exp": int(sid_exp),
            "psidts_exp": int(psidts_exp),
        })

    same_gen_sources.sort(key=lambda it: (it[3], it[2]))
    by_key: dict[tuple[str, str, str], dict[str, Any]] = {}
    for _src_n, cleaned, _se, _pe in same_gen_sources:
        for c in cleaned:
            k = (str(c.get("name") or ""), str(c.get("domain") or "").lower(), str(c.get("path") or "/") or "/")
            by_key[k] = c
    merged = list(by_key.values())
    meta = {
        "email": canon,
        "slug": slug,
        "count": len(merged),
        "sources": source_stats,
        "newest_sid_source": best_sid_src,
        "newest_psidts_source": best_psidts_src,
        "summary": summarize_google_cookies(merged, now_ts=now),
    }
    return merged, meta


def merge_freshest_google_cookies_into_profile(
    root: Path,
    email: str,
    profile_dir: Path,
    *,
    preserve_app_domains: tuple[str, ...] = (),
    proxy_url: str = "",
    flush_sqlite: bool = True,
    acct_name: str = "",
    include_live_pools: bool = True,
) -> dict[str, Any]:
    """Ensure `profile_dir` has the freshest Google session cookies (including rotated `__Secure-1PSIDTS`)."""
    canon, _ = canonical_email(email)
    if not canon:
        return {"ok": False, "skipped": "invalid_email"}
    if _active_chrome_owns_profile(profile_dir):
        return {"ok": False, "skipped": "active_chrome_owns_profile"}

    freshest, meta = collect_freshest_google_cookies(root, canon, include_live_pools=include_live_pools)
    if not freshest:
        return {"ok": False, "skipped": "no_freshest_cookies"}

    restored_bundle = False
    if not (profile_dir / "Default" / "Cookies").is_file():
        try:
            restored_bundle = bool(restore_v10_profile_bundle(root, canon, profile_dir))
        except Exception:
            restored_bundle = False

    existing_all, _ = extract_profile_cookies_plaintext(profile_dir)
    existing_g = [c for c in existing_all if is_google_domain(str(c.get("domain") or ""))]
    ex_map: dict[tuple[str, str], tuple[str, float]] = {}
    for c in existing_g:
        nm = str(c.get("name") or "")
        dom = str(c.get("domain") or "").lower()
        val = str(c.get("value") or "")
        exp = float(c.get("expires") or 0)
        prev = ex_map.get((nm, dom))
        if prev is None or exp >= prev[1]:
            ex_map[(nm, dom)] = (val, exp)

    need_update = not summarize_google_cookies(existing_g).get("valid_auth")
    updated_keys: list[str] = []
    for c in freshest:
        nm = str(c.get("name") or "")
        if nm not in _ROTATING_GOOGLE_AUTH_COOKIES:
            continue
        dom = str(c.get("domain") or "").lower()
        val = str(c.get("value") or "")
        exp = float(c.get("expires") or 0)
        ex = ex_map.get((nm, dom))
        if ex is None:
            need_update = True
            updated_keys.append(f"+{nm}")
        elif ex[0] != val and exp > ex[1]:
            need_update = True
            updated_keys.append(f"~{nm}")

    info = inspect_chrome_cookies_summary(profile_dir)
    if "v11" in (info.get("prefixes") or []):
        need_update = True
        updated_keys.append("v11->v10")

    if not need_update:
        return {
            "ok": True,
            "updated": False,
            "restored_bundle": restored_bundle,
            "newest_psidts_source": meta.get("newest_psidts_source") or "",
        }

    merged_for_inject = sanitize_playwright_cookies(existing_g + freshest, now_ts=time.time())
    inj = inject_plaintext_cookies_v10(
        profile_dir,
        merged_for_inject,
        preserve_app_domains=preserve_app_domains,
        proxy_url=proxy_url,
        flush_sqlite=flush_sqlite,
        clear_v11_chrome_marker=True,
        acct_name=acct_name,
    )
    return {
        "ok": bool(inj.get("ok", True)),
        "updated": True,
        "restored_bundle": restored_bundle,
        "updated_keys": updated_keys[:12],
        "newest_psidts_source": meta.get("newest_psidts_source") or "",
        "meta": meta,
    }


def compute_seal_status(
    root: Path,
    email: str,
    *,
    gmail_sess_record: dict[str, Any] | None = None,
    now_ts: float | None = None,
) -> dict[str, Any]:
    """Compute the 4-factor Permanent Persistence Seal status for UI & Web Bot anchors."""
    now = float(time.time() if now_ts is None else now_ts)
    canon, slug = canonical_email(email)
    if not canon:
        return {
            "seal_level": "unsealed",
            "seal_label": "未固化",
            "permanently_sealed": False,
            "seal_checks": {"master_sid": False, "root_sid": False, "plaintext_state": False, "pinned_proxy": False, "live_verified": False},
            "pinned_proxy_port": 0,
            "proxy_node": "",
            "cookie_expires_at": 0,
            "remaining_days": 0,
            "propagated_pools": {},
            "seal_reasons": ["无效邮箱"],
        }

    mp = master_state_path(root, canon)
    sm_p = seal_manifest_path(root, canon)
    sm_raw = _read_json_cached(sm_p)
    sm: dict[str, Any] = sm_raw if isinstance(sm_raw, dict) else {}

    has_plaintext_state = mp.is_file()
    gsum: dict[str, Any] = {"total": 0, "auth_names": [], "has_root_sid": False, "valid_auth": False, "max_exp": 0}
    sid_fp_val = ""
    if has_plaintext_state:
        mp_rows = _read_storage_state_google_rows(mp)
        if mp_rows is not None:
            gsum = _eval_google_rows_summary(mp_rows, now)
            sid_fp_val = _read_storage_state_sid_fingerprint(mp)

    gdir = gmail_profile_dir(root, canon)
    prof_info = inspect_chrome_cookies_summary(gdir, now_ts=now) if gdir.is_dir() else {}
    if not has_plaintext_state and not prof_info and gdir.is_dir():
        prof_info = {}

    has_sqlite_db = bool(prof_info.get("db_found"))
    has_master_sid = bool(prof_info.get("google_any_sid")) if has_sqlite_db else bool(gsum["valid_auth"] or prof_info.get("storage_state_valid"))
    has_root_sid = bool(prof_info.get("google_root_sid")) if has_sqlite_db else bool(gsum["has_root_sid"])
    pinned = resolve_pinned_proxy(root, canon, auto_assign=False)
    pinned_port = int(pinned.get("proxy_port") or sm.get("pinned_proxy_port") or 0)
    proxy_node = str(pinned.get("proxy_node") or sm.get("proxy_node") or "")
    has_pinned_proxy = bool(pinned_port > 0 and pinned_port != 7890)

    exp_at = int(gsum["max_exp"] or prof_info.get("max_google_exp") or sm.get("cookie_expires_at") or 0)
    rem_days = max(0, int((exp_at - now) // 86400)) if exp_at > now else 0
    cookie_expired = bool(exp_at > 0 and exp_at < int(now))

    g_rec = gmail_sess_record or {}
    g_status = str(g_rec.get("status") or "").lower()
    revoked_reason = str(sm.get("revoked_reason") or "").strip()
    live_verified = bool(
        (g_status == "logged_in" or sm.get("last_verified_ok") is True)
        and g_status not in ("logged_out", "needs_manual_login", "error")
        and sm.get("last_verified_ok") is not False
        and not revoked_reason
    )

    reasons: list[str] = []
    if not has_master_sid:
        reasons.append("缺少 Google SID / 1PSID 母库凭据（需首次登录或 ThinkBook Chrome 导入）")
    elif not has_root_sid:
        reasons.append("仅区域谷歌域名 Cookie，建议刷新补齐 .google.com 主域 SID")
    if not has_plaintext_state:
        reasons.append("尚未落盘明文 master_state.json")
    if not has_pinned_proxy:
        reasons.append("尚未固定专属 Clash 代理端口（仍走公共 7890）")
    if revoked_reason:
        reasons.append(f"在线会话已掉线 ({revoked_reason})，需重新登录并固化")
    elif not live_verified:
        reasons.append("尚未完成近期在线保活校验")
    if cookie_expired:
        reasons.append("Google SID 已过期")

    permanently_sealed = bool(
        has_root_sid
        and has_plaintext_state
        and has_pinned_proxy
        and live_verified
        and not cookie_expired
    )
    if permanently_sealed:
        seal_level = "sealed"
        seal_label = "已永久固化"
    elif has_master_sid:
        seal_level = "staged"
        seal_label = "待固化"
    else:
        seal_level = "unsealed"
        seal_label = "未固化"

    ledger_rec = get_solidification_ledger_account(
        root,
        canon,
        permanently_sealed=permanently_sealed,
        seal_manifest=sm,
        now_ts=now,
    )
    return {
        "email": canon,
        "slug": slug,
        "seal_level": seal_level,
        "seal_label": seal_label,
        "permanently_sealed": permanently_sealed,
        "seal_checks": {
            "master_sid": has_master_sid,
            "root_sid": has_root_sid,
            "plaintext_state": has_plaintext_state,
            "pinned_proxy": has_pinned_proxy,
            "live_verified": live_verified,
        },
        "pinned_proxy_port": pinned_port,
        "proxy_node": proxy_node,
        "cookie_expires_at": exp_at,
        "remaining_days": rem_days,
        "last_verified_at": int(sm.get("last_verified_at") or g_rec.get("last_checked_at") or 0),
        "last_keepalive_at": int(sm.get("last_keepalive_at") or g_rec.get("last_keepalive_at") or 0),
        "last_sync_at": int(sm.get("last_sync_at") or 0),
        "propagated_pools": sm.get("propagated_pools") if isinstance(sm.get("propagated_pools"), dict) else {},
        "seal_reasons": reasons,
        "sealed_7d": bool(ledger_rec.get("sealed_7d")),
        "dropped_7d": bool(ledger_rec.get("dropped_7d")),
        "first_sealed_at": int(ledger_rec.get("first_sealed_at") or 0),
        "last_sealed_at": int(ledger_rec.get("last_sealed_at") or 0),
        "dropped_at": int(ledger_rec.get("dropped_at") or 0),
        "drop_reason": str(ledger_rec.get("drop_reason") or ""),
        "drop_count_7d": int(ledger_rec.get("drop_count_7d") or 0),
        "sid_fingerprint": sid_fp_val or str(sm.get("sid_fingerprint") or ""),
        "imported_sid_fingerprint": str(sm.get("imported_sid_fingerprint") or ""),
        "session_isolation": classify_session_isolation(sm, sid_fp_val, g_rec),
        "decoupled_at": int(sm.get("decoupled_at") or 0),
    }


def list_vault_accounts_summary(root: Path, *, now_ts: float | None = None) -> list[dict[str, Any]]:
    vr = vault_root_dir(root)
    if not vr.is_dir():
        return []
    sess_map: dict[str, Any] = {}
    for _sname in ("gmail_sessions.json", "email_gmail_sessions.json"):
        sess_p = root / "state" / _sname
        if sess_p.is_file():
            try:
                sdoc = json.loads(sess_p.read_text(encoding="utf-8"))
                if isinstance(sdoc, dict):
                    part = sdoc.get("accounts") if isinstance(sdoc.get("accounts"), dict) else (sdoc.get("sessions") if isinstance(sdoc.get("sessions"), dict) else sdoc)
                    if isinstance(part, dict):
                        for _ek, _ev in part.items():
                            if _ek not in sess_map and isinstance(_ev, dict):
                                sess_map[_ek] = _ev
            except Exception:
                pass
    out: list[dict[str, Any]] = []
    for d in sorted(vr.iterdir()):
        if not d.is_dir():
            continue
        email = ""
        for fn in ("master_state.json", "seal_manifest.json", "pinned_proxy.json"):
            fp = d / fn
            if fp.is_file():
                try:
                    email = str(json.loads(fp.read_text(encoding="utf-8")).get("email") or "").strip()
                    if email:
                        break
                except Exception:
                    pass
        if not email:
            email = f"{d.name}@gmail.com"
        ce_k = canonical_email(email)[0]
        out.append(compute_seal_status(root, email, gmail_sess_record=(sess_map.get(ce_k) if isinstance(sess_map.get(ce_k), dict) else None), now_ts=now_ts))
    return out


def rebalance_duplicate_pinned_proxies(root: Path, *, check_connectivity: bool = True) -> dict[str, Any]:
    """Ensure every Vault account sharing a Clash proxy port with another gets a distinct live Clash port."""
    vr = vault_root_dir(root)
    if not vr.is_dir():
        return {"ok": True, "reassigned": [], "collisions_before": 0}

    live_ports = _listening_clash_ports() if check_connectivity else list(range(CLASH_SLOT_PORT_START, CLASH_SLOT_PORT_END + 1))
    live_ports = [pt for pt in live_ports if pt != 7890]
    if not live_ports:
        return {"ok": False, "error": "no_live_clash_ports", "reassigned": []}

    node_map = _load_clash_port_node_map()
    by_port: dict[int, list[dict[str, Any]]] = {}
    for d in sorted(vr.iterdir()):
        if not d.is_dir():
            continue
        pf = d / "pinned_proxy.json"
        if not pf.is_file():
            continue
        try:
            pd = json.loads(pf.read_text(encoding="utf-8"))
        except Exception:
            continue
        pt = int(pd.get("proxy_port") or 0)
        if pt <= 0 or pt == 7890:
            continue
        em = str(pd.get("email") or f"{d.name}@gmail.com").strip()
        canon, slug = canonical_email(em)
        sm = {}
        smp = d / "seal_manifest.json"
        if smp.is_file():
            try:
                sm = json.loads(smp.read_text(encoding="utf-8"))
            except Exception:
                sm = {}
        is_sealed = bool(sm.get("last_verified_ok") and sm.get("has_master_sid"))
        is_explicit = str(pd.get("source") or "") in ("explicit", "vault_manifest")
        # Lowest rank keeps the port
        keep_rank = (0 if is_sealed else 1, 0 if is_explicit else 1, int(pd.get("pinned_at") or 0), canon)
        by_port.setdefault(pt, []).append({
            "email": canon,
            "slug": slug or d.name,
            "dir": d,
            "port": pt,
            "keep_rank": keep_rank,
        })

    used_ports = set(by_port.keys())
    free_ports = [pt for pt in live_ports if pt not in used_ports]
    if check_connectivity and free_ports:
        healthy_free: list[int] = []
        from concurrent.futures import ThreadPoolExecutor as _TPE
        with _TPE(max_workers=min(12, len(free_ports))) as ex:
            res = list(ex.map(lambda c: (c, probe_clash_proxy_port(c, timeout=2.0, check_geo=True)), free_ports))
        def _is_throttled(cst_d: dict[str, Any]) -> bool:
            nm_s = str(cst_d.get("node") or "")
            return any(m in nm_s for m in ("0.1倍", "0.01倍", "合适下载使用", "避免晚高峰"))
        for cand, cst in res:
            if cst.get("ok") and not _is_throttled(cst) and not cst.get("is_cloud"):
                healthy_free.append(cand)
        for cand, cst in res:
            if cst.get("ok") and not _is_throttled(cst) and cand not in healthy_free:
                healthy_free.append(cand)
        for cand, cst in res:
            if cst.get("ok") and cand not in healthy_free:
                healthy_free.append(cand)
        free_ports = healthy_free

    reassigned: list[dict[str, Any]] = []
    collisions = sum(len(v) - 1 for v in by_port.values() if len(v) > 1)
    for pt, owners in sorted(by_port.items()):
        if len(owners) <= 1:
            continue
        owners_sorted = sorted(owners, key=lambda x: x["keep_rank"])
        for loser in owners_sorted[1:]:
            if not free_ports:
                break
            new_port = free_ports.pop(0)
            node_name = node_map.get(new_port) or f"clash :{new_port}"
            info = {
                "email": loser["email"],
                "slug": loser["slug"],
                "proxy_port": new_port,
                "proxy_url": f"http://127.0.0.1:{new_port}",
                "proxy_node": node_name,
                "source": "rebalanced_unique_slot",
                "pinned_at": int(time.time()),
            }
            _atomic_write_json(loser["dir"] / "pinned_proxy.json", info)
            smp = loser["dir"] / "seal_manifest.json"
            if smp.is_file():
                try:
                    sm_doc = json.loads(smp.read_text(encoding="utf-8"))
                    if isinstance(sm_doc, dict):
                        sm_doc["pinned_proxy_port"] = new_port
                        sm_doc["proxy_node"] = node_name
                        _atomic_write_json(smp, sm_doc)
                except Exception:
                    pass
            for pool in WEB_BOT_POOLS:
                for item in _find_pool_accounts_for_email(root, loser["email"], pools=(pool,)).get(pool, []):
                    _sync_pool_config_proxy(root, pool, str(item.get("name") or ""), new_port, node_name, force_update=True)
            reassigned.append({"email": loser["email"], "old_port": pt, "new_port": new_port, "node": node_name})

    return {
        "ok": True,
        "collisions_before": collisions,
        "reassigned_count": len(reassigned),
        "reassigned": reassigned,
        "remaining_free_ports": len(free_ports),
    }


_SOLIDIFICATION_LEDGER_LOCK = threading.Lock()
SOLIDIFICATION_WINDOW_7D_SEC = 7 * 86400
SOLIDIFICATION_RETENTION_SEC = 30 * 86400


def solidification_ledger_path(root: Path) -> Path:
    return Path(root) / "state" / "gmail_solidification_ledger.json"


def _infer_historical_sealed_ts(root: Path, canon: str, sm: dict[str, Any] | None = None) -> int:
    """Infer last permanently-sealed timestamp from existing Vault / v10_bundle / platform onboarding evidence."""
    doc = sm if isinstance(sm, dict) else {}
    if not doc:
        sm_p = seal_manifest_path(root, canon)
        if sm_p.is_file():
            with contextlib.suppress(Exception):
                doc = json.loads(sm_p.read_text(encoding="utf-8", errors="ignore")) or {}
    cands: list[int] = [
        int(doc.get("last_sealed_at") or 0),
        int(doc.get("last_keepalive_at") or 0),
    ]
    if doc.get("last_verified_ok") is True:
        cands.append(int(doc.get("last_verified_at") or 0))
    ob_p = Path(root) / "state" / "platform_onboard_status.json"
    if not any(t > 0 for t in cands) and ob_p.is_file():
        with contextlib.suppress(Exception):
            ob_doc = json.loads(ob_p.read_text(encoding="utf-8", errors="ignore")) or {}
            ob_accts = ob_doc.get("accounts") if isinstance(ob_doc, dict) else {}
            ob_rec = ob_accts.get(canon) if isinstance(ob_accts, dict) else None
            if isinstance(ob_rec, dict):
                plats = ob_rec.get("platforms") if isinstance(ob_rec.get("platforms"), dict) else ob_rec
                for pv in plats.values():
                    if isinstance(pv, dict) and pv.get("ok") is True:
                        cands.append(int(pv.get("updated_at") or pv.get("at") or 0))
    if not any(t > 0 for t in cands):
        prop = doc.get("propagated_pools")
        has_v10 = v10_bundle_dir(root, canon).is_dir()
        if has_v10 and isinstance(prop, dict) and prop:
            cands.append(int(doc.get("last_sync_at") or 0))
    return max([t for t in cands if t > 0] or [0])


def record_solidification_ledger_event(
    root: Path,
    email: str,
    *,
    sealed: bool,
    reason: str = "",
    source: str = "",
    proxy_port: int = 0,
    proxy_node: str = "",
    now_ts: float | None = None,
) -> dict[str, Any]:
    """Persistently record every solidification & drop transition so 7-day history is never lost."""
    canon, slug = canonical_email(email)
    if not canon:
        return {}
    ts = int(time.time() if now_ts is None else now_ts)
    min_keep = ts - SOLIDIFICATION_RETENTION_SEC
    lp = solidification_ledger_path(root)
    with _SOLIDIFICATION_LEDGER_LOCK:
        doc: dict[str, Any] = {}
        if lp.is_file():
            with contextlib.suppress(Exception):
                doc = json.loads(lp.read_text(encoding="utf-8", errors="ignore")) or {}
        if not isinstance(doc, dict):
            doc = {}
        accts = doc.get("accounts")
        if not isinstance(accts, dict):
            accts = {}
        entry = dict(accts.get(canon) or {})
        prev_last_sealed = int(entry.get("last_sealed_at") or 0)
        if prev_last_sealed <= 0:
            inferred = _infer_historical_sealed_ts(root, canon)
            if inferred > 0:
                prev_last_sealed = inferred
                entry["first_sealed_at"] = int(entry.get("first_sealed_at") or inferred)
                entry["last_sealed_at"] = inferred

        if sealed:
            entry["email"] = canon
            entry["slug"] = slug
            entry["first_sealed_at"] = int(entry.get("first_sealed_at") or ts)
            entry["last_sealed_at"] = max(prev_last_sealed, ts)
            entry["currently_sealed"] = True
            if source:
                entry["last_sealed_source"] = str(source)[:120]
            if proxy_port > 0:
                entry["last_sealed_port"] = int(proxy_port)
            if proxy_node:
                entry["last_sealed_node"] = str(proxy_node)[:120]
            entry["dropped_at"] = 0
            entry["drop_reason"] = ""
            st_list = [int(x) for x in (entry.get("seal_timestamps") or []) if int(x or 0) >= min_keep]
            if not st_list or (ts - st_list[-1]) >= 300:
                st_list.append(ts)
            entry["seal_timestamps"] = st_list[-60:]
            accts[canon] = entry
        elif prev_last_sealed > 0:
            was_sealed = bool(entry.get("currently_sealed", True))
            entry["email"] = canon
            entry["slug"] = slug
            entry["currently_sealed"] = False
            clean_rs = str(reason or entry.get("drop_reason") or "session_revoked")[:180]
            entry["drop_reason"] = clean_rs
            if was_sealed or int(entry.get("dropped_at") or 0) <= 0:
                entry["dropped_at"] = ts
            dev_list = [
                d for d in (entry.get("drop_events") or [])
                if isinstance(d, dict) and int(d.get("at") or 0) >= min_keep
            ]
            if was_sealed or not dev_list or (ts - int(dev_list[-1].get("at") or 0)) >= 300:
                dev_list.append({"at": ts, "reason": clean_rs})
            entry["drop_events"] = dev_list[-30:]
            accts[canon] = entry
        else:
            return {}

        doc["updated_at"] = ts
        doc["accounts"] = accts
        with contextlib.suppress(Exception):
            lp.parent.mkdir(parents=True, exist_ok=True)
            _atomic_write_json(lp, doc, mode=0o600)
        return entry


def get_solidification_ledger_account(
    root: Path,
    email: str,
    *,
    permanently_sealed: bool,
    seal_manifest: dict[str, Any] | None = None,
    now_ts: float | None = None,
) -> dict[str, Any]:
    """Return 7-day solidification & drop tracking metadata for a single account (auto-backfilling historical evidence)."""
    canon, _ = canonical_email(email)
    now_i = int(time.time() if now_ts is None else now_ts)
    cutoff = now_i - SOLIDIFICATION_WINDOW_7D_SEC
    if not canon:
        return {"sealed_7d": False, "dropped_7d": False, "first_sealed_at": 0, "last_sealed_at": 0, "dropped_at": 0, "drop_reason": "", "drop_count_7d": 0}

    sm = seal_manifest if isinstance(seal_manifest, dict) else {}
    lp = solidification_ledger_path(root)
    entry: dict[str, Any] = {}
    raw = _read_json_cached(lp)
    if isinstance(raw, dict) and isinstance(raw.get("accounts"), dict):
        ent_raw = raw["accounts"].get(canon)
        if isinstance(ent_raw, dict):
            entry = dict(ent_raw)

    inferred_ts = _infer_historical_sealed_ts(root, canon, sm)
    last_sealed = max(int(entry.get("last_sealed_at") or 0), inferred_ts)
    if permanently_sealed:
        live_ts = max(int(sm.get("last_verified_at") or 0), int(sm.get("last_keepalive_at") or 0), now_i)
        if last_sealed <= 0 or not entry.get("currently_sealed") or int(entry.get("dropped_at") or 0) > 0:
            entry = record_solidification_ledger_event(
                root,
                canon,
                sealed=True,
                source=str(sm.get("source") or ""),
                proxy_port=int(sm.get("pinned_proxy_port") or 0),
                proxy_node=str(sm.get("proxy_node") or ""),
                now_ts=live_ts,
            ) or entry
            last_sealed = max(last_sealed, int(entry.get("last_sealed_at") or live_ts))
    elif last_sealed > 0 and (not entry or entry.get("currently_sealed") is True):
        drop_ts = int(sm.get("last_verified_at") or sm.get("updated_at") or now_i)
        drop_rs = str(sm.get("revoked_reason") or entry.get("drop_reason") or "会话失效待重新固化")
        entry = record_solidification_ledger_event(
            root,
            canon,
            sealed=False,
            reason=drop_rs,
            now_ts=drop_ts,
        ) or entry

    first_sealed = int(entry.get("first_sealed_at") or last_sealed or 0)
    sealed_7d = bool(last_sealed > 0 and last_sealed >= cutoff) or permanently_sealed
    dropped_7d = bool(sealed_7d and not permanently_sealed)
    dropped_at = 0 if permanently_sealed else int(entry.get("dropped_at") or sm.get("last_verified_at") or 0)
    drop_reason = "" if permanently_sealed else str(entry.get("drop_reason") or sm.get("revoked_reason") or "")
    drop_events = entry.get("drop_events") if isinstance(entry.get("drop_events"), list) else []
    drop_count_7d = sum(1 for d in drop_events if isinstance(d, dict) and int(d.get("at") or 0) >= cutoff)
    if dropped_7d and drop_count_7d == 0:
        drop_count_7d = 1
    return {
        "sealed_7d": sealed_7d,
        "dropped_7d": dropped_7d,
        "first_sealed_at": first_sealed,
        "last_sealed_at": last_sealed,
        "dropped_at": dropped_at,
        "drop_reason": drop_reason,
        "drop_count_7d": drop_count_7d,
    }


def summarize_solidification_7d(
    root: Path,
    seal_by_email: dict[str, dict[str, Any]],
    *,
    now_ts: float | None = None,
) -> dict[str, Any]:
    """Aggregate 7-day solidification memory & dropped-from-seal report across all Gmail records."""
    now_i = int(time.time() if now_ts is None else now_ts)
    sealed_7d_emails: list[str] = []
    sealed_7d_active = 0
    dropped_items: list[dict[str, Any]] = []
    for canon, sdoc in sorted(seal_by_email.items()):
        if not isinstance(sdoc, dict):
            continue
        is_perm = bool(sdoc.get("permanently_sealed") or sdoc.get("seal_level") == "sealed")
        s7 = bool(sdoc.get("sealed_7d")) or is_perm
        if not s7:
            continue
        sealed_7d_emails.append(canon)
        if is_perm:
            sealed_7d_active += 1
        else:
            dropped_items.append({
                "email": canon,
                "seal_level": str(sdoc.get("seal_level") or "unsealed"),
                "last_sealed_at": int(sdoc.get("last_sealed_at") or 0),
                "dropped_at": int(sdoc.get("dropped_at") or 0),
                "drop_reason": str(sdoc.get("drop_reason") or sdoc.get("last_error") or (sdoc.get("seal_reasons") or [""])[0] or ""),
                "pinned_proxy_port": int(sdoc.get("pinned_proxy_port") or 0),
                "has_password": bool(sdoc.get("can_auto_login") or sdoc.get("has_password")),
                "has_totp": bool(sdoc.get("has_totp")),
            })
    dropped_items.sort(key=lambda x: (-int(x.get("dropped_at") or 0), -int(x.get("last_sealed_at") or 0), x["email"]))
    return {
        "window_days": 7,
        "updated_at": now_i,
        "sealed_7d_total": len(sealed_7d_emails),
        "sealed_7d_active": sealed_7d_active,
        "dropped_7d_count": len(dropped_items),
        "sealed_7d_emails": sealed_7d_emails,
        "dropped_7d_emails": [x["email"] for x in dropped_items],
        "dropped_7d_items": dropped_items,
    }


def mark_vault_session_revoked(
    root: Path,
    email: str,
    reason: str = "gmail_signed_out",
    *,
    force: bool = False,
) -> dict[str, Any]:
    """Demote a sealed Gmail record ONLY when verified dead, and record the drop in the 7-day solidification ledger."""
    canon, slug = canonical_email(email)
    if not canon:
        return {"ok": False, "error": "invalid_email"}
    now = int(time.time())
    in_tmp = str(root).startswith(tempfile.gettempdir())
    # Anti-false-drop shield: never allow a background caller to revoke a live Google session
    if (not force) and (not in_tmp) and "valid_session=0" in str(reason or ""):
        with contextlib.suppress(Exception):
            recheck = probe_google_session_via_http(root, canon)
            if isinstance(recheck, dict) and recheck.get("valid_session") is True:
                return {"ok": True, "shielded": True, "still_valid": True, "email": canon, "slug": slug}

    sm_p = seal_manifest_path(root, canon)
    if sm_p.is_file():
        try:
            sm = json.loads(sm_p.read_text(encoding="utf-8"))
            if isinstance(sm, dict):
                sm["last_verified_ok"] = False
                sm["last_verified_at"] = now
                sm["revoked_reason"] = str(reason or "gmail_signed_out")[:180]
                _atomic_write_json(sm_p, sm)
        except Exception:
            pass
    with contextlib.suppress(Exception):
        record_solidification_ledger_event(
            root,
            canon,
            sealed=False,
            reason=str(reason or "gmail_signed_out")[:180],
            now_ts=now,
        )
    gs_p = Path(root) / "state/gmail_sessions.json"
    if gs_p.is_file():
        try:
            gs = json.loads(gs_p.read_text(encoding="utf-8"))
            if isinstance(gs, dict) and canon in gs and isinstance(gs[canon], dict):
                rec = gs[canon]
                rec["status"] = "needs_manual_login"
                rec["needs_manual"] = True
                rec["last_error"] = str(reason or "gmail_signed_out")[:180]
                rec["last_verified_at"] = now
                rec["updated_at"] = now
                _atomic_write_json(gs_p, gs)
        except Exception:
            pass
    sess_p = root / "state/email_gmail_sessions.json"
    if sess_p.is_file():
        try:
            sdoc = json.loads(sess_p.read_text(encoding="utf-8"))
            if isinstance(sdoc, dict) and isinstance(sdoc.get("accounts"), dict) and canon in sdoc["accounts"]:
                srec = dict(sdoc["accounts"].get(canon) or {})
                if srec.get("status") == "logged_in":
                    srec["status"] = "needs_refresh"
                srec["last_error"] = str(reason or "session_revoked")[:180]
                srec["updated_at"] = now
                sdoc["accounts"][canon] = srec
                _atomic_write_json(sess_p, sdoc)
        except Exception:
            pass
    return {"ok": True, "email": canon, "slug": slug, "reason": reason}


_LISTACCOUNTS_BAD_PROXIES: dict[str, float] = {}
_LISTACCOUNTS_GOOD_PROXY: list[str] = ["http://127.0.0.1:17901"]
_LISTACCOUNTS_GOOD_PROXY_BY_GEO: dict[str, str] = {}


def _same_country_listaccounts_proxies(locked_geo: str) -> list[str]:
    """Return clean non-throttled Clash proxy URLs matching `locked_geo` first so SID cookies never teleport across continents."""
    nmap = _load_clash_port_node_map()
    same_geo: list[str] = []
    other_clean: list[str] = []
    if locked_geo and _LISTACCOUNTS_GOOD_PROXY_BY_GEO.get(locked_geo):
        same_geo.append(_LISTACCOUNTS_GOOD_PROXY_BY_GEO[locked_geo])
    for pt in sorted(nmap.keys()):
        if pt <= 0 or pt == 7890:
            continue
        nm = str(nmap.get(pt) or "")
        if any(m in nm for m in ("0.1倍", "0.01倍", "合适下载使用", "避免晚高峰")):
            continue
        g = _node_country_hint(nm)
        if g in ("CN", "HK", "MO"):
            continue
        u = f"http://127.0.0.1:{pt}"
        if locked_geo and g == locked_geo:
            if u not in same_geo:
                same_geo.append(u)
        elif u not in other_clean:
            other_clean.append(u)
    return (same_geo[:4] + other_clean[:2]) if locked_geo else (other_clean[:4] or ["http://127.0.0.1:17904"])
# Must include rotating short-lived tokens (__Secure-1PSIDTS / __Secure-3PSIDTS / SIDCC / __Secure-1PSIDCC / __Secure-3PSIDCC);
# omitting __Secure-1PSIDTS causes Google ListAccounts to report valid_session=0 on active DBSC/rotating accounts!
_LISTACCOUNTS_CORE_COOKIE_NAMES = frozenset({
    "SID", "HSID", "SSID", "APISID", "SAPISID",
    "__Secure-1PSID", "__Secure-3PSID",
    "__Secure-1PAPISID", "__Secure-3PAPISID",
    "__Secure-1PSIDTS", "__Secure-3PSIDTS",
    "SIDCC", "__Secure-1PSIDCC", "__Secure-3PSIDCC",
    "LSID", "__Host-1PLSID", "__Host-3PLSID",
    "OSID", "__Secure-OSID",
    "ACCOUNT_CHOOSER",
})


def _build_listaccounts_cookie_map(cookies: list[dict[str, Any]]) -> dict[str, str]:
    by_name: dict[str, str] = {}
    for c in cookies or []:
        if not isinstance(c, dict):
            continue
        dom = str(c.get("domain") or "").lower()
        if dom not in (".google.com", "accounts.google.com"):
            continue
        nm = str(c.get("name") or "")
        val = str(c.get("value") or "")
        if not nm or not val:
            continue
        if nm not in by_name or dom == "accounts.google.com":
            by_name[nm] = val
    core_map = {k: v for k, v in by_name.items() if k in _LISTACCOUNTS_CORE_COOKIE_NAMES}
    return core_map if (core_map and len(by_name) > len(core_map)) else by_name


def probe_google_session_via_http(
    root: Path,
    email: str,
    *,
    proxy_url: str = "",
    timeout: float = 10.0,
    cookies_override: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Zero-browser HTTP check against Google ListAccounts using Vault + freshest pool cookies & Clash proxy failover."""
    canon, slug = canonical_email(email)
    if not canon:
        return {"checked": False, "ok": False, "valid_session": None, "status": "invalid_email", "email": ""}
    if cookies_override is not None:
        cookies = cookies_override
    else:
        cookies, _meta = load_master_vault_cookies(root, canon)
    if not cookies and cookies_override is None:
        cookies, _ = collect_freshest_google_cookies(root, canon, include_live_pools=True)
    if not cookies:
        return {"checked": False, "ok": False, "valid_session": None, "status": "no_cookies", "email": canon}

    use_map = _build_listaccounts_cookie_map(cookies)
    if not any(k in use_map for k in ("SID", "__Secure-1PSID", "__Secure-3PSID")):
        return {"checked": False, "ok": False, "valid_session": None, "status": "no_root_sid", "email": canon}
    ck_hdr = "; ".join(f"{k}={v}" for k, v in use_map.items())

    pinned_meta = resolve_pinned_proxy(root, canon, auto_assign=False) or {}
    locked_geo = str(pinned_meta.get("original_country") or _node_country_hint(str(pinned_meta.get("proxy_node") or "")) or "").upper()
    eff_proxy = str(proxy_url or "").strip()
    if not eff_proxy:
        pt = int(pinned_meta.get("proxy_port") or 0)
        if pt > 0 and pt != 7890:
            eff_proxy = f"http://127.0.0.1:{pt}"
    if eff_proxy.rstrip("/").endswith(":7890"):
        eff_proxy = ""

    in_tmp = str(root).startswith(tempfile.gettempdir())
    now_m = time.monotonic()
    proxy_candidates: list[str] = []
    if in_tmp:
        proxy_candidates = [eff_proxy]
    else:
        raw_cands = [
            eff_proxy,
            *_same_country_listaccounts_proxies(locked_geo),
        ]
        fresh_cands: list[str] = []
        cooled_cands: list[str] = []
        seen_px: set[str] = set()
        for px in raw_cands:
            if not px and raw_cands.index(px) > 0:
                continue
            if px in seen_px:
                continue
            seen_px.add(px)
            if px and _LISTACCOUNTS_BAD_PROXIES.get(px, 0.0) > now_m:
                cooled_cands.append(px)
            else:
                fresh_cands.append(px)
        proxy_candidates = (fresh_cands + cooled_cands)[:4] or [eff_proxy]

    last_exc: Exception | None = None
    used_proxy = eff_proxy
    for idx_px, cand_px in enumerate(proxy_candidates):
        used_proxy = cand_px
        per_to = float(timeout) if len(proxy_candidates) == 1 else min(float(timeout), 3.2 if idx_px == 0 else 3.8)
        handlers = [urllib.request.ProxyHandler({"http": cand_px, "https": cand_px} if cand_px else {})]
        opener = urllib.request.build_opener(*handlers)
        req = urllib.request.Request(
            "https://accounts.google.com/ListAccounts?gpsia=1&source=ChromiumBrowser&json=standard",
            data=b" ",
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Origin": "https://accounts.google.com",
                "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/145.0.0.0 Safari/537.36",
                "Cookie": ck_hdr,
            },
            method="POST",
        )
        try:
            with opener.open(req, timeout=per_to) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
            if cand_px and not in_tmp:
                _LISTACCOUNTS_BAD_PROXIES.pop(cand_px, None)
                _LISTACCOUNTS_GOOD_PROXY[:] = [cand_px]
                m_cpt = re.search(r":(\d+)(?:/|$)", cand_px)
                if m_cpt:
                    c_geo = _node_country_hint(_load_clash_port_node_map().get(int(m_cpt.group(1)), ""))
                    if c_geo:
                        _LISTACCOUNTS_GOOD_PROXY_BY_GEO[c_geo] = cand_px
            body = raw.lstrip()
            if body.startswith(")]}'"):
                body = body.split("\n", 1)[1] if "\n" in body else body[4:]
            doc = json.loads(body)
            entries = doc[1] if isinstance(doc, list) and len(doc) > 1 and isinstance(doc[1], list) else []
            matched = None
            for ent in entries:
                if not isinstance(ent, list) or len(ent) < 4:
                    continue
                e_str = str(ent[3] or "").strip()
                e_canon, e_slug = canonical_email(e_str)
                if e_canon == canon or (slug and e_slug == slug):
                    matched = ent
                    break
            if matched is None and len(entries) == 1 and isinstance(entries[0], list):
                matched = entries[0]
            if matched is None:
                return {
                    "checked": True,
                    "ok": False,
                    "valid_session": False,
                    "status": "revoked",
                    "email": canon,
                    "matched_email": "",
                    "proxy_url": cand_px,
                }
            valid_flag = bool(len(matched) > 9 and str(matched[9]) == "1")
            if (not valid_flag) and cookies_override is None:
                with contextlib.suppress(Exception):
                    freshest_cks, _ = collect_freshest_google_cookies(root, canon, include_live_pools=True)
                    fresh_map = _build_listaccounts_cookie_map(freshest_cks)
                    if freshest_cks and fresh_map != use_map and any(k in fresh_map for k in ("SID", "__Secure-1PSID", "__Secure-3PSID")):
                        retry_fresh = probe_google_session_via_http(
                            root,
                            canon,
                            proxy_url=cand_px or eff_proxy,
                            timeout=timeout,
                            cookies_override=freshest_cks,
                        )
                        if retry_fresh.get("valid_session") is True:
                            save_master_vault_cookies(
                                root,
                                canon,
                                freshest_cks,
                                source="auto_healed_freshest",
                                verified_ok=True,
                                keepalive_ts=int(time.time()),
                                pin_proxy=False,
                            )
                            return retry_fresh
            return {
                "checked": True,
                "ok": valid_flag,
                "valid_session": valid_flag,
                "status": "valid" if valid_flag else "revoked",
                "email": canon,
                "matched_email": str(matched[3] if len(matched) > 3 else ""),
                "proxy_url": cand_px,
            }
        except urllib.error.HTTPError as he:
            if he.code in (401, 403):
                return {
                    "checked": True,
                    "ok": False,
                    "valid_session": False,
                    "status": "revoked",
                    "http_status": int(he.code),
                    "email": canon,
                    "proxy_url": cand_px,
                }
            if idx_px + 1 >= len(proxy_candidates):
                return {
                    "checked": False,
                    "ok": False,
                    "valid_session": None,
                    "status": "http_error",
                    "http_status": int(he.code),
                    "error": str(he)[:160],
                    "email": canon,
                    "proxy_url": cand_px,
                }
            if cand_px and not in_tmp:
                _LISTACCOUNTS_BAD_PROXIES[cand_px] = time.monotonic() + 180.0
        except Exception as exc:
            last_exc = exc
            if cand_px and not in_tmp:
                _LISTACCOUNTS_BAD_PROXIES[cand_px] = time.monotonic() + 180.0
            if idx_px + 1 < len(proxy_candidates):
                continue
    exc = last_exc or RuntimeError("ListAccounts unreachable")
    if True:
        eff_proxy = used_proxy
        return {
            "checked": False,
            "ok": False,
            "valid_session": None,
            "status": "network_error",
            "error": str(exc)[:160],
            "email": canon,
            "proxy_url": eff_proxy,
        }


def sync_pinned_proxy_across_pools(
    root: Path,
    email: str,
    port: int,
    node: str = "",
) -> int:
    """Propagate a canonical account's pinned proxy port cleanly to all pool configs/statuses/tokens."""
    canon, slug = canonical_email(email)
    if not canon or int(port or 0) <= 0 or int(port) == 7890:
        return 0
    port_i = int(port)
    updated_files = 0
    bots_dir = Path(root) / "bots"
    if not bots_dir.is_dir():
        return 0
    for bdir in sorted(bots_dir.iterdir()):
        if not bdir.is_dir():
            continue
        matched_accts: set[str] = set()
        cfg_p = bdir / "config.json"
        if cfg_p.is_file():
            try:
                cfg = json.loads(cfg_p.read_text(encoding="utf-8"))
                accts = cfg.get("accounts") if isinstance(cfg, dict) else None
                if isinstance(accts, list):
                    changed = False
                    for row in accts:
                        if not isinstance(row, dict):
                            continue
                        row_em = str(row.get("email") or "").strip()
                        if not row_em and row.get("name"):
                            ef = bdir / "profiles" / f"{row['name']}.email"
                            if ef.is_file():
                                row_em = ef.read_text(encoding="utf-8", errors="ignore").strip()
                        c_row, s_row = canonical_email(row_em)
                        if row_em and (c_row == canon or s_row == slug):
                            if row.get("name"):
                                matched_accts.add(str(row["name"]))
                            if int(row.get("proxy_port") or 0) != port_i or (node and str(row.get("proxy_node") or "") != node):
                                row["proxy_port"] = port_i
                                if node:
                                    row["proxy_node"] = node
                                changed = True
                    if changed:
                        _atomic_write_json(cfg_p, cfg)
                        updated_files += 1
            except Exception:
                pass
        st_p = bdir / "state" / "accounts-status.json"
        if st_p.is_file():
            try:
                st = json.loads(st_p.read_text(encoding="utf-8"))
                amap = st.get("accounts") if isinstance(st, dict) else None
                if isinstance(amap, dict):
                    changed = False
                    for aname in matched_accts:
                        rec = amap.get(aname)
                        if isinstance(rec, dict) and int(rec.get("proxy_port") or 0) != port_i:
                            rec["proxy_port"] = port_i
                            changed = True
                    if changed:
                        _atomic_write_json(st_p, st)
                        updated_files += 1
            except Exception:
                pass
        tok_dir = bdir / "state" / "tokens"
        if tok_dir.is_dir():
            for aname in matched_accts:
                tp = tok_dir / f"{aname}.json"
                if not tp.is_file():
                    continue
                try:
                    td = json.loads(tp.read_text(encoding="utf-8"))
                    if isinstance(td, dict) and (int(td.get("proxy_port") or 0) != port_i or (node and str(td.get("proxy_node") or "") != node)):
                        td["proxy_port"] = port_i
                        if node:
                            td["proxy_node"] = node
                        _atomic_write_json(tp, td)
                        updated_files += 1
                except Exception:
                    pass
    return updated_files


def rebalance_crowded_proxy_pins(
    root: Path,
    *,
    max_per_port: int = 2,
    preserve_verified_ok: bool = True,
) -> dict[str, Any]:
    """Spread overloaded unsealed vault proxy pins across idle listening Clash ports and sync pools."""
    vr = vault_root_dir(root)
    if not vr.is_dir():
        return {"ok": True, "moved": 0, "synced_files": 0}
    live_ports = [pt for pt in _listening_clash_ports() if pt != 7890]
    if not live_ports:
        return {"ok": False, "error": "no_listening_clash_ports", "moved": 0}
    node_map = _load_clash_port_node_map()

    with _PROXY_ASSIGN_LOCK:
        entries: list[dict[str, Any]] = []
        counts: dict[int, int] = {pt: 0 for pt in live_ports}
        for d in sorted(vr.iterdir()):
            if not d.is_dir():
                continue
            pp = d / "pinned_proxy.json"
            sm_p = d / "seal_manifest.json"
            pd: dict[str, Any] = {}
            sm: dict[str, Any] = {}
            if pp.is_file():
                try:
                    pd = json.loads(pp.read_text(encoding="utf-8"))
                except Exception:
                    pd = {}
            if sm_p.is_file():
                try:
                    sm = json.loads(sm_p.read_text(encoding="utf-8"))
                except Exception:
                    sm = {}
            em = str((pd or sm).get("email") or "").strip()
            pt = int(pd.get("proxy_port") or sm.get("pinned_proxy_port") or 0)
            if pt in counts:
                counts[pt] += 1
            entries.append({
                "dir": d,
                "pp": pp,
                "sm_p": sm_p,
                "pd": pd,
                "sm": sm,
                "email": em,
                "port": pt,
                "verified_ok": bool(sm.get("last_verified_ok") is True and sm.get("has_master_sid")),
            })

        moved = 0
        synced_files = 0
        for ent in entries:
            em = ent["email"]
            pt = ent["port"]
            if not em:
                continue
            if pt > 0 and pt in counts and (preserve_verified_ok and ent["verified_ok"]):
                synced_files += sync_pinned_proxy_across_pools(root, em, pt, str(ent["pd"].get("proxy_node") or node_map.get(pt) or ""))
                continue
            if pt <= 0 or pt not in counts or counts.get(pt, 0) > max(1, int(max_per_port)):
                cand_ports = sorted(
                    live_ports,
                    key=lambda p: (counts.get(p, 0), 0 if _node_country_hint(node_map.get(p, "")) == "US" else 1, p),
                )
                target_pt = next((p for p in cand_ports if counts.get(p, 0) < max(1, int(max_per_port))), cand_ports[0])
                if target_pt != pt:
                    if pt in counts and counts[pt] > 0:
                        counts[pt] -= 1
                    counts[target_pt] = counts.get(target_pt, 0) + 1
                    nd = node_map.get(target_pt) or ""
                    canon_e, slug_e = canonical_email(em)
                    new_pin = {
                        "email": canon_e or em,
                        "slug": slug_e or ent["dir"].name,
                        "proxy_port": int(target_pt),
                        "proxy_url": f"http://127.0.0.1:{int(target_pt)}",
                        "proxy_node": nd,
                        "source": "rebalanced_uncrowded",
                        "pinned_at": int(time.time()),
                    }
                    _atomic_write_json(ent["pp"], new_pin)
                    if ent["sm_p"].is_file() and isinstance(ent["sm"], dict):
                        ent["sm"]["pinned_proxy_port"] = int(target_pt)
                        if nd:
                            ent["sm"]["proxy_node"] = nd
                        _atomic_write_json(ent["sm_p"], ent["sm"])
                    moved += 1
                    pt = int(target_pt)
            synced_files += sync_pinned_proxy_across_pools(root, em, pt, node_map.get(pt) or str(ent["pd"].get("proxy_node") or ""))
        return {"ok": True, "moved": moved, "synced_files": synced_files}


# ==============================================================================
# Single-Writer Session Vault Authority (Mutex Lease + Checkout/Checkin + Wean)
# ==============================================================================
import contextlib
import fcntl as _fcntl

WEANED_THIRD_PARTY_POOLS = ("chatgpt-web", "deepseek-web", "workbuddy", *FREE_THIRD_PARTY_POOLS)


@contextlib.contextmanager
def google_session_lease(
    root: Path,
    email: str,
    *,
    holder: str = "vault",
    timeout_sec: float = 45.0,
):
    """Serialize browser sessions rotating `__Secure-1PSIDTS` for the same Google account."""
    canon, slug = canonical_email(email)
    if not canon:
        yield {"acquired": False, "email": ""}
        return
    vdir = vault_account_dir(root, canon)
    vdir.mkdir(parents=True, mode=0o700, exist_ok=True)
    lease_file = vdir / ".session.lease"
    fh = open(lease_file, "a+", encoding="utf-8")
    acquired = False
    deadline = time.monotonic() + max(0.5, float(timeout_sec))
    try:
        while time.monotonic() < deadline:
            try:
                _fcntl.flock(fh.fileno(), _fcntl.LOCK_EX | _fcntl.LOCK_NB)
                acquired = True
                break
            except BlockingIOError:
                time.sleep(0.15)
        if acquired:
            try:
                fh.seek(0)
                fh.truncate()
                fh.write(json.dumps({"email": canon, "holder": holder, "pid": os.getpid(), "ts": int(time.time())}) + "\n")
                fh.flush()
            except Exception:
                pass
        yield {"acquired": acquired, "email": canon, "slug": slug, "holder": holder}
    finally:
        if acquired:
            try:
                _fcntl.flock(fh.fileno(), _fcntl.LOCK_UN)
            except Exception:
                pass
        try:
            fh.close()
        except Exception:
            pass


def checkin_rotated_google_cookies(
    root: Path,
    email: str,
    cookies: list[dict[str, Any]],
    *,
    source: str = "checkin",
    profile_dir: Path | None = None,
    verified_inbox: bool = False,
) -> dict[str, Any]:
    """Atomically write back rotated Google cookies (`__Secure-1PSIDTS`, `SIDCC`, `LSID`, `OSID`) to Master Vault & v10_bundle."""
    canon, slug = canonical_email(email)
    if not canon:
        return {"ok": False, "reason": "invalid_email"}
    now = time.time()
    g_cks = sanitize_playwright_cookies(
        cookies or [],
        filter_fn=lambda c: is_google_domain(str(c.get("domain") or "")),
        now_ts=now,
    )
    gsum = summarize_google_cookies(g_cks, now_ts=now)
    if not g_cks or not gsum.get("valid_auth") or not gsum.get("has_root_sid"):
        return {"ok": False, "email": canon, "reason": "no_valid_root_sid"}

    existing_cks, _ = load_master_vault_cookies(root, canon, now_ts=now)
    if existing_cks and not verified_inbox:
        same_gen_ci = (_extract_root_google_sid_value(existing_cks) == _extract_root_google_sid_value(g_cks))
        ex_ts_exp = max([float(c.get("expires") or 0) for c in existing_cks if c.get("name") in ("__Secure-1PSIDTS", "__Secure-3PSIDTS")] or [0.0])
        in_ts_exp = max([float(c.get("expires") or 0) for c in g_cks if c.get("name") in ("__Secure-1PSIDTS", "__Secure-3PSIDTS")] or [0.0])
        ex_sid_exp = max([float(c.get("expires") or 0) for c in existing_cks if c.get("name") in ("SID", "__Secure-1PSID")] or [0.0])
        in_sid_exp = max([float(c.get("expires") or 0) for c in g_cks if c.get("name") in ("SID", "__Secure-1PSID")] or [0.0])
        if same_gen_ci and ((ex_ts_exp > 0 and in_ts_exp > 0 and in_ts_exp < ex_ts_exp - 30) or (ex_ts_exp > 0 and in_ts_exp == 0)):
            return {"ok": True, "email": canon, "updated": False, "skipped": "older_than_master"}
        if ex_sid_exp > 0 and in_sid_exp < ex_sid_exp - 300:
            return {"ok": True, "email": canon, "updated": False, "skipped": "older_than_master"}
    ex_map = {
        (str(c.get("name") or ""), str(c.get("domain") or "").lower()): str(c.get("value") or "")
        for c in existing_cks
    }
    changed = not existing_cks
    for c in g_cks:
        nm = str(c.get("name") or "")
        if nm in _ALL_GOOGLE_SESSION_COOKIE_NAMES:
            dom = str(c.get("domain") or "").lower()
            if ex_map.get((nm, dom)) != str(c.get("value") or ""):
                changed = True
                break

    if not changed and not verified_inbox:
        return {"ok": True, "email": canon, "updated": False}

    saved = save_master_vault_cookies(
        root,
        canon,
        g_cks,
        source=source,
        verified_ok=(True if verified_inbox else None),
        keepalive_ts=(int(now) if verified_inbox else 0),
        pin_proxy=False,
        replace_stale_google=True,
    )
    merged_latest, _ = load_master_vault_cookies(root, canon, now_ts=now)

    bdir = v10_bundle_dir(root, canon)
    if profile_dir is not None and profile_dir.is_dir() and not _active_chrome_owns_profile(profile_dir) and profile_is_pure_v10(profile_dir):
        try:
            snapshot_v10_profile_bundle(root, canon, profile_dir)
        except Exception:
            pass
    elif merged_latest and (bdir / "Default").is_dir() and not _active_chrome_owns_profile(bdir):
        try:
            _write_v10_sqlite_fallback(bdir, merged_latest)
            ensure_signin_disabled_pref(bdir)
        except Exception:
            pass

    gdir = gmail_profile_dir(root, canon)
    if merged_latest and gdir.is_dir() and (profile_dir is None or gdir.resolve() != profile_dir.resolve()) and not _active_chrome_owns_profile(gdir):
        try:
            _write_v10_sqlite_fallback(gdir, merged_latest)
            ensure_signin_disabled_pref(gdir)
        except Exception:
            pass

    return {
        "ok": True,
        "email": canon,
        "slug": slug,
        "updated": True,
        "cookies_count": len(merged_latest),
        "saved": saved,
    }


def checkout_latest_google_cookies(
    root: Path,
    email: str,
    *,
    target_profile_dir: Path | None = None,
    preserve_app_domains: tuple[str, ...] = (),
    proxy_url: str = "",
    include_live_pools: bool = True,
    flush_sqlite: bool = False,
    acct_name: str = "",
) -> list[dict[str, Any]]:
    """Check out the freshest same-generation Google cookies across Vault + live Google pools, healing stale master_state first."""
    canon, _ = canonical_email(email)
    if not canon:
        return []
    freshest, meta = collect_freshest_google_cookies(root, canon, include_live_pools=include_live_pools)
    if not freshest:
        return []
    if "SID" not in (summarize_google_cookies(freshest).get("root_auth_names") or ()):
        return []
    src_best = str(meta.get("newest_psidts_source") or "")
    if src_best and src_best != "master_vault" and summarize_google_cookies(freshest).get("has_root_sid"):
        try:
            checkin_rotated_google_cookies(root, canon, freshest, source=f"checkout_sync:{src_best}", verified_inbox=False)
            freshest, _ = load_master_vault_cookies(root, canon)
        except Exception:
            pass
    if target_profile_dir is not None and not _active_chrome_owns_profile(target_profile_dir):
        try:
            inject_plaintext_cookies_v10(
                target_profile_dir,
                freshest,
                preserve_app_domains=preserve_app_domains,
                proxy_url=proxy_url,
                flush_sqlite=flush_sqlite,
                clear_v11_chrome_marker=True,
                acct_name=acct_name,
                authuser=get_email_authuser(root, canon),
            )
        except Exception:
            pass
    return freshest


def wean_third_party_profile_google_cookies(
    root: Path,
    pool: str,
    profile_dir: Path,
    *,
    email: str = "",
    ctx: Any = None,
    source: str = "",
) -> dict[str, Any]:
    """Check in any rotated Google cookies after OAuth succeeds, then purge `*.google.*` cookies from 3rd-party pool profile."""
    canon, _ = canonical_email(email) if email else ("", "")
    all_cks: list[dict[str, Any]] = []
    if ctx is not None:
        try:
            all_cks = list(ctx.cookies() or [])
        except Exception:
            all_cks = []
    if not all_cks and profile_dir.is_dir():
        all_cks, _ = extract_profile_cookies_plaintext(profile_dir)
        sf = profile_dir / "storage_state.json"
        if sf.is_file():
            try:
                sdoc = json.loads(sf.read_text(encoding="utf-8", errors="ignore"))
                if isinstance(sdoc, dict) and isinstance(sdoc.get("cookies"), list):
                    all_cks = sanitize_playwright_cookies(all_cks + sdoc["cookies"])
            except Exception:
                pass

    g_cks = [c for c in all_cks if isinstance(c, dict) and is_google_domain(str(c.get("domain") or ""))]
    non_g_cks = [c for c in all_cks if isinstance(c, dict) and not is_google_domain(str(c.get("domain") or ""))]

    checked_in = False
    if ctx is not None and canon and g_cks and summarize_google_cookies(g_cks).get("has_root_sid"):
        try:
            ci = checkin_rotated_google_cookies(root, canon, g_cks, source=source or f"oauth_wean:{pool}")
            checked_in = bool(ci.get("updated"))
        except Exception:
            pass

    if ctx is not None:
        try:
            ctx.clear_cookies()
            if non_g_cks:
                ctx.add_cookies(sanitize_playwright_cookies(non_g_cks))
        except Exception:
            pass

    sf = profile_dir / "storage_state.json"
    if sf.is_file() or non_g_cks:
        origins: list[Any] = []
        if sf.is_file():
            try:
                od = json.loads(sf.read_text(encoding="utf-8", errors="ignore"))
                if isinstance(od, dict) and isinstance(od.get("origins"), list):
                    origins = od["origins"]
            except Exception:
                pass
        try:
            _atomic_write_json(sf, {"cookies": sanitize_playwright_cookies(non_g_cks), "origins": origins})
        except Exception:
            pass

    removed_sqlite = 0
    if profile_dir.is_dir() and not _active_chrome_owns_profile(profile_dir):
        db_p = _resolve_cookies_db_path(profile_dir)
        if db_p and db_p.is_file():
            try:
                con = sqlite3.connect(str(db_p))
                cur = con.execute("DELETE FROM cookies WHERE host_key LIKE '%google.%' OR host_key LIKE '%youtube.com'")
                removed_sqlite = int(cur.rowcount or 0)
                con.commit()
                con.close()
                _invalidate_sqlite_cookie_cache(profile_dir)
            except Exception:
                pass
    return {
        "ok": True,
        "pool": pool,
        "checked_in_to_vault": checked_in,
        "purged_google_cookies": len(g_cks),
        "kept_app_cookies": len(non_g_cks),
        "removed_sqlite_rows": removed_sqlite,
    }


def enforce_single_proxy_across_all_pools(root: Path) -> dict[str, Any]:
    """Ensure every Vault account uses its single `pinned_proxy_port` uniformly across ALL bot pools."""
    vr = vault_root_dir(root)
    updated: list[dict[str, Any]] = []
    if not vr.is_dir():
        return {"ok": True, "updated_count": 0, "updated": []}
    for d in sorted(vr.iterdir()):
        pf = d / "pinned_proxy.json"
        if not pf.is_file():
            continue
        try:
            pd = json.loads(pf.read_text(encoding="utf-8"))
        except Exception:
            continue
        em = str(pd.get("email") or "").strip()
        pt = int(pd.get("proxy_port") or 0)
        nd = str(pd.get("proxy_node") or "")
        canon, _ = canonical_email(em)
        if not canon or pt <= 0 or pt == 7890:
            continue
        for pool in (*WEB_BOT_POOLS, "workbuddy"):
            for item in _find_pool_accounts_for_email(root, canon, pools=(pool,)).get(pool, []):
                acct = str(item.get("name") or "")
                old_pt = int(item.get("proxy_port") or 0)
                if acct and old_pt != pt:
                    _sync_pool_config_proxy(root, pool, acct, pt, nd, force_update=True)
                    updated.append({"email": canon, "pool": pool, "account": acct, "old_port": old_pt, "new_port": pt})
    return {"ok": True, "updated_count": len(updated), "updated": updated}


@contextlib.contextmanager
def open_sealed_google_browser(
    root: Path,
    email: str,
    *,
    headless: bool = True,
    persistent_profile_dir: Path | None = None,
    lease_timeout_sec: float = 60.0,
    holder: str = "sealed_browser",
):
    """Canonical Single-Writer Google browser launcher with automatic Lease + Checkout + Checkin write-back."""
    canon, slug = canonical_email(email)
    if not canon:
        raise ValueError(f"Invalid Google email: {email!r}")
    try:
        from patchright.sync_api import sync_playwright  # type: ignore
    except Exception:
        from playwright.sync_api import sync_playwright

    with google_session_lease(root, canon, holder=holder, timeout_sec=lease_timeout_sec) as lease_info:
        pinned = ensure_live_proxy_for_email(root, canon, check_connectivity=(not str(root).startswith(tempfile.gettempdir())))
        proxy_url = str(pinned.get("proxy_url") or "")
        temp_cm = tempfile.TemporaryDirectory(prefix=f"gsv_sealed_{slug}_") if persistent_profile_dir is None else None
        pdir = persistent_profile_dir if persistent_profile_dir is not None else (Path(temp_cm.name) / "prof")
        pdir.mkdir(parents=True, mode=0o700, exist_ok=True)
        ensure_signin_disabled_pref(pdir)
        cks = checkout_latest_google_cookies(
            root,
            canon,
            target_profile_dir=(pdir if persistent_profile_dir is not None else None),
            proxy_url=proxy_url,
            include_live_pools=True,
            flush_sqlite=False,
        )
        chrome_bin = (
            os.environ.get("CHROME_BIN")
            or shutil.which("google-chrome")
            or "/opt/google/chrome/chrome"
        )
        args = ensure_dbsc_disabled_args([
            "--disable-blink-features=AutomationControlled",
            "--password-store=basic",
            "--use-mock-keychain",
            "--no-first-run",
            "--no-default-browser-check",
            "--hide-crash-restore-bubble",
            "--no-sandbox",
            "--disable-setuid-sandbox",
            "--disable-dev-shm-usage",
            "--disable-gpu",
        ])
        if headless:
            args.insert(0, "--headless=new")
        kw: dict[str, Any] = {
            "user_data_dir": str(pdir),
            "headless": headless,
            "locale": "zh-CN",
            "viewport": {"width": 1366, "height": 900},
            "args": args,
            "ignore_default_args": ["--enable-automation"],
            "timeout": 45000,
        }
        if proxy_url:
            kw["proxy"] = {"server": proxy_url, "bypass": "127.0.0.1,localhost"}
        if chrome_bin and os.path.exists(chrome_bin):
            kw["executable_path"] = chrome_bin

        ctx = None
        try:
            with sync_playwright() as pw:
                ctx = pw.chromium.launch_persistent_context(**kw)
                if cks:
                    ctx.add_cookies(cks)
                page = ctx.pages[0] if ctx.pages else ctx.new_page()
                meta = {
                    "email": canon,
                    "slug": slug,
                    "proxy_url": proxy_url,
                    "proxy_port": int(pinned.get("proxy_port") or 0),
                    "seeded_cookies": len(cks),
                    "lease": lease_info,
                }
                try:
                    yield ctx, page, meta
                finally:
                    try:
                        post_cks = ctx.cookies() or []
                        cur_u = str(getattr(page, "url", "") or "").lower()
                        in_inbox = ("mail.google.com/mail" in cur_u and "accounts.google.com" not in cur_u and "workspace.google.com" not in cur_u)
                        checkin_rotated_google_cookies(
                            root,
                            canon,
                            post_cks,
                            source=f"sealed_browser:{holder}",
                            profile_dir=(pdir if persistent_profile_dir is not None else None),
                            verified_inbox=in_inbox,
                        )
                    except Exception:
                        pass
                    try:
                        ctx.close()
                    except Exception:
                        pass
                    ctx = None
        finally:
            if temp_cm is not None:
                try:
                    temp_cm.cleanup()
                except Exception:
                    pass
