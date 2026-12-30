#!/usr/bin/env python3
"""Automated ChatGPT Web login engine (System Chrome + Xvfb/Headful + Password + 2FA + Email OTP).

Supports both:
- Google OAuth accounts (@gmail.com / @googlemail.com): optionally reuses local Chrome /
  gemini-web / google-web Google SSO cookies for the same email, auto-fills email, password,
  RFC 6238 TOTP 2FA, recovery email, and consent prompts.
- Direct OpenAI email/password accounts (@outlook.com / @icloud.com / custom): auto-fills email,
  password, TOTP 2FA, or fetches email OTP codes via ui/email_directory when configured.

Human-in-the-loop boundary:
- Never attempts to bypass or solve Cloudflare Turnstile or Google image reCAPTCHA challenges.
- In auto mode, pauses immediately with `needs_human_verification` / `google_qr_verify` /
  `phone verification required (aborted safely)` so the UI hands off to Remote Desktop (:0)
  or local browser login.
- In interactive mode (`--headful --wait-manual`), keeps the visible Chrome window open on DISPLAY=:0,
  auto-fills available credentials, and waits for human completion.

Exit codes:
- 0: ChatGPT Web logged in and verified via /backend-api/me (gpool & bridge cooldown reset to ok).
- 1: Failed, missing credentials, Cloudflare/reCAPTCHA challenge, or timeout.
- 2: Google QR / phone verification prompt detected (surfaces g.co/verify URL if present).
"""
from __future__ import annotations

import argparse
import contextlib
import base64
import fcntl
import hashlib
import hmac
import json
import os
import re
import shutil
import sqlite3
import struct
import sys
import tempfile
import time
import urllib.parse
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

DIR = os.path.dirname(os.path.abspath(__file__))
if DIR not in sys.path:
    sys.path.insert(0, DIR)

import gpool  # noqa: E402
import web  # noqa: E402

ROOT = Path(DIR).resolve().parent.parent
UI_DIR = ROOT / "ui"
SHARED_DIR = ROOT / "bots" / "shared"
PROXY = os.environ.get("CHATGPTWEB_PROXY", "http://127.0.0.1:7890")
CHROME_DIR = os.path.expanduser("~/.config/google-chrome")
DOMAINS = ("google.com", "gemini.google.com", "accounts.google.com", "googleusercontent.com", "youtube.com")
EPOCH = 11644473600

_GWS_MOD: Any = None
if SHARED_DIR.is_dir():
    if str(SHARED_DIR) not in sys.path:
        sys.path.insert(0, str(SHARED_DIR))
    try:
        import google_web_sso as _GWS_MOD  # type: ignore
    except Exception:
        _GWS_MOD = None

_QR_MARKERS = (
    "扫描二维码", "扫码", "二维码", "qr code", "scan the qr",
    "在手机上打开 google", "open the google app", "tap yes on your phone",
    "check your phone", "use your phone to", "手机上点按", "手机上打开",
    "google prompt", "i'll use my phone", "用手机确认",
)
_PHONE_MARKERS = (
    "verify your phone", "get a verification code at", "enter a phone number",
    "enter your phone", "phone number", "验证您的手机号", "请输入手机号码", "短信验证码",
)
_VERIFY_URL_RE = re.compile(r"(https?://g\.co/verify/[A-Za-z0-9_-]+|g\.co/verify/[A-Za-z0-9_-]+)", re.I)
_CF_HARD_MARKERS = (
    "verify you are human", "确认您是真人", "请完成人机验证",
    "i'm not a robot", "我不是机器人", "unusual traffic", "异常流量",
)
_CF_SOFT_MARKERS = (
    "just a moment", "checking if the site connection is secure", "请稍候",
)
_WRONG_PW_MARKERS = (
    "wrong password", "incorrect password", "密码错误",
    "couldn't find your google account", "找不到您的 google 账号",
    "invalid email or password",
)
_EMAIL_OTP_MARKERS = (
    "check your inbox", "check your email", "emailed", "sent a code",
    "verification code to", "one-time code", "发送至", "收件箱", "验证您的邮箱",
)
_TOTP_APP_MARKERS = (
    "authenticator", "two-factor", "2fa", "身份验证器", "两步验证", "动态口令",
)


def _canon_gmail(email: Any) -> str:
    e = str(email or "").strip().lower()
    if "@" not in e:
        return e
    local, dom = e.split("@", 1)
    if dom in ("gmail.com", "googlemail.com"):
        clean_local = local.split("+", 1)[0].replace(".", "")
        return f"{clean_local}@gmail.com"
    return e


def compute_totp(secret: str, *, now: float | None = None) -> str:
    """Calculate 6-digit RFC 6238 TOTP code from Base32 secret."""
    clean = re.sub(r"[\s-]+", "", str(secret or "")).upper()
    if not clean:
        return ""
    pad = len(clean) % 8
    if pad:
        clean += "=" * (8 - pad)
    try:
        key = base64.b32decode(clean, casefold=True)
    except Exception:
        return ""
    counter = int((now if now is not None else time.time()) // 30)
    msg = struct.pack(">Q", counter)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code = (struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF) % 1_000_000
    return f"{code:06d}"


def resolve_credentials(acct: str, email_hint: str = "", *, root: Path = ROOT) -> dict[str, Any]:
    """Resolve email, password(s), TOTP secret(s), and recovery email without exposing secrets in logs."""
    email = str(email_hint or "").strip()
    if not email:
        try:
            cfg = json.loads((root / "bots/chatgpt-web/config.json").read_text(encoding="utf-8"))
            for item in cfg.get("accounts") or []:
                if isinstance(item, dict) and str(item.get("name") or "") == acct:
                    email = str(item.get("email") or "").strip()
                    break
        except Exception:
            pass
    if not email:
        ef = root / "bots/chatgpt-web/profiles" / f"{acct}.email"
        if ef.is_file():
            try:
                email = ef.read_text(encoding="utf-8", errors="ignore").strip()
            except OSError:
                pass

    cred: dict[str, Any] = {}
    canonical = _canon_gmail(email) if email else ""

    if SHARED_DIR.is_dir():
        if str(SHARED_DIR) not in sys.path:
            sys.path.insert(0, str(SHARED_DIR))
        try:
            import cred_lookup as cl  # type: ignore

            cred = cl.load_credentials_for_account(root, pool="chatgpt-web", acct=acct, email=email) or {}
            if email and not cred.get("raw_email"):
                cred["raw_email"] = email
        except Exception:
            cred = {}

    if not cred.get("password") and UI_DIR.is_dir():
        if str(UI_DIR) not in sys.path:
            sys.path.append(str(UI_DIR))
        try:
            import pools_helper as pools  # type: ignore

            idx = pools._load_credentials_index(root)
            by_slot = idx.get("by_pool_slot") or {}
            by_email = idx.get("by_email") or {}
            by_slug = idx.get("by_slug") or {}
            canon_em, slug = pools._canonical_email(email) if email else ("", "")
            if canon_em:
                canonical = canon_em
            cred = (
                by_slot.get(("chatgpt-web", acct))
                or (by_email.get(canon_em) if canon_em else None)
                or (by_email.get(email.lower()) if email else None)
                or (by_slug.get(slug) if slug else None)
                or cred
            )
        except Exception:
            pass

    final_email = email or str(cred.get("raw_email") or cred.get("canonical_email") or cred.get("email") or "").strip()
    if not canonical and final_email:
        canonical = _canon_gmail(final_email)
    pw = str(cred.get("password") or cred.get("email_password") or "")
    email_pw = str(cred.get("email_password") or "")
    pw_alt = str(cred.get("password_alt") or "")
    if not pw_alt and email_pw and email_pw != pw and (
        canonical.endswith("@gmail.com") or "@googlemail.com" in final_email.lower()
    ):
        pw_alt = email_pw
    totp = str(cred.get("totp_secret") or "").strip()
    totp_old = str(cred.get("totp_secret_old") or "").strip()
    rec_email = str(cred.get("recovery_email") or "").strip()
    return {
        "email": final_email,
        "canonical_email": canonical,
        "password": pw,
        "password_alt": pw_alt if pw_alt and pw_alt != pw else "",
        "totp_secret": totp,
        "totp_secret_old": totp_old if totp_old and totp_old != totp else "",
        "recovery_email": rec_email,
        "sources": list(cred.get("sources") or []),
    }


def _fetch_email_otp(email_addr: str, *, root: Path = ROOT, timeout_sec: int = 45) -> tuple[str, str]:
    """Fetch latest OpenAI verification code from inbox via ui/email_directory when configured."""
    if not email_addr or not UI_DIR.is_dir():
        return "", "未找到邮箱取码模块"
    if str(UI_DIR) not in sys.path:
        sys.path.append(str(UI_DIR))
    try:
        import email_directory as ed  # type: ignore

        canon, rec, env_meta = ed._resolve_email_record(root, email_addr)
        res = ed._execute_email_code_fetch(
            root,
            canon,
            rec,
            env_meta,
            method="auto",
            keyword="openai",
        )
        code = str(res.get("latest_code") or "").strip()
        if not code:
            for msg in res.get("messages") or []:
                codes = msg.get("codes") or []
                if codes:
                    code = str(codes[0]).strip()
                    break
        if code:
            return code, f"via={res.get('used_method') or 'mail'}"
        return "", str(res.get("error") or "未在收件箱找到 6 位验证码")
    except Exception as exc:
        return "", str(exc)


def get_keys() -> list[bytes]:
    import secretstorage

    os.environ["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path=/run/user/{os.getuid()}/bus"
    bus = secretstorage.dbus_init()
    pws = []
    for col in secretstorage.get_all_collections(bus):
        if not col.is_locked():
            for it in col.get_all_items():
                if it.get_label() == "Chrome Safe Storage":
                    pws.append(it.get_secret())

    def get_key(pw: bytes) -> bytes:
        kdf = PBKDF2HMAC(algorithm=hashes.SHA1(), length=16, salt=b"saltysalt", iterations=1)
        return kdf.derive(pw)

    return [get_key(pw) for pw in pws] + [get_key(b"peanuts")]


def dec(blob: bytes, keys: list[bytes], host: str) -> str | None:
    if blob[:3] not in (b"v10", b"v11"):
        return blob.decode("utf-8", "replace")
    for k in keys:
        cipher = Cipher(algorithms.AES(k), modes.CBC(b" " * 16))
        decryptor = cipher.decryptor()
        raw = decryptor.update(blob[3:]) + decryptor.finalize()
        pad = raw[-1]
        if not 1 <= pad <= 16:
            continue
        raw = raw[:-pad]
        if len(raw) >= 32 and raw[:32] == hashlib.sha256(host.encode()).digest():
            raw = raw[32:]
        try:
            return raw.decode("utf-8")
        except Exception:
            pass
    return None


def _extract_google_cookies_from_db(cookie_path: Path) -> list[dict]:
    if not cookie_path.is_file():
        return []
    td = tempfile.mkdtemp()
    dst = os.path.join(td, "Cookies")
    try:
        shutil.copy2(str(cookie_path), dst)
        conn = sqlite3.connect(dst)
        rows = conn.execute(
            "SELECT host_key, name, value, encrypted_value, path, expires_utc, is_secure, is_httponly, samesite FROM cookies"
        ).fetchall()
        conn.close()
    except Exception:
        return []
    finally:
        shutil.rmtree(td, ignore_errors=True)

    try:
        keys = get_keys()
    except Exception:
        return []
    out = []
    now = time.time()
    for host, name, val, enc, path, exp, sec, http, ss in rows:
        if not any(host.lstrip(".") == d or host.endswith("." + d) for d in DOMAINS):
            continue
        v = val or dec(enc, keys, host)
        if not v:
            continue
        expires = exp / 1e6 - EPOCH if exp else -1
        if expires != -1 and expires < now:
            continue
        c = {
            "name": name,
            "value": v,
            "domain": host,
            "path": path or "/",
            "expires": expires,
            "httpOnly": bool(http),
            "secure": bool(sec),
            "sameSite": {0: "None", 1: "Lax", 2: "Strict"}.get(ss, "Lax"),
        }
        if c["sameSite"] == "None" and not c["secure"]:
            c["sameSite"] = "Lax"
        out.append(c)
    return out


def _find_cookie_db(profile_dir: Path) -> Path | None:
    for rel in ("Default/Cookies", "Default/Network/Cookies", "Cookies", "Network/Cookies"):
        cand = profile_dir / rel
        if cand.is_file():
            return cand
    return None


def _discover_google_cookie_sources(target_email: str, chrome_profile: str, *, root: Path = ROOT) -> list[tuple[str, Path]]:
    """Find matching Google SSO Chrome cookie databases for `target_email`."""
    canon_target = _canon_gmail(target_email)
    sources: list[tuple[str, Path]] = []
    seen_paths: set[str] = set()

    def _add(label: str, db: Path | None) -> None:
        if db is None or not db.is_file():
            return
        rp = str(db.resolve())
        if rp not in seen_paths:
            seen_paths.add(rp)
            sources.append((label, db))

    gsv_mod = getattr(_GWS_MOD, "gsv", None) if _GWS_MOD is not None else None

    # 0. Master Google SSO Vault plaintext JSON + Gmail web keepalive profile
    if canon_target:
        if gsv_mod is not None:
            ms = gsv_mod.master_state_path(root, canon_target)
            if ms.is_file():
                _add(f"master_vault:{canon_target}", ms)
            gp = gsv_mod.gmail_profile_dir(root, canon_target)
            if gp.is_dir() and gsv_mod.profile_has_valid_google_auth(gp):
                _add(f"gmail:{gp.name}", _find_cookie_db(gp) or (gp / "storage_state.json"))

    # 1. Matching gemini-web / google-web pool profiles (prefer state == 'ok')
    if canon_target:
        pool_cands: list[tuple[int, str, Path]] = []
        for pname in ("gemini-web", "google-web"):
            pdir = root / "bots" / pname
            try:
                cfg = json.loads((pdir / "config.json").read_text(encoding="utf-8"))
            except Exception:
                cfg = {}
            try:
                st_accts = json.loads((pdir / "state/accounts-status.json").read_text(encoding="utf-8")).get("accounts") or {}
            except Exception:
                st_accts = {}
            for item in cfg.get("accounts") or []:
                if not isinstance(item, dict) or not item.get("name"):
                    continue
                cname = str(item["name"])
                em = str(item.get("email") or "").strip()
                if not em:
                    ef = pdir / "profiles" / f"{cname}.email"
                    if ef.is_file():
                        em = ef.read_text(encoding="utf-8", errors="ignore").strip()
                if _canon_gmail(em) != canon_target:
                    continue
                db = _find_cookie_db(pdir / "profiles" / cname)
                if db is None:
                    continue
                is_ok = (st_accts.get(cname) or {}).get("state") == "ok"
                rank = (0 if is_ok else 2) + (0 if pname == "gemini-web" else 1)
                pool_cands.append((rank, f"{pname}/{cname}", db))
        pool_cands.sort(key=lambda x: x[0])
        for _, lbl, db in pool_cands:
            _add(lbl, db)

    # 2. Local ~/.config/google-chrome profiles matching target_email in Preferences / Local State
    chrome_root = Path(CHROME_DIR)
    if canon_target and chrome_root.is_dir():
        ls_path = chrome_root / "Local State"
        if ls_path.is_file():
            try:
                ls = json.loads(ls_path.read_text(encoding="utf-8", errors="ignore"))
                cache = (ls.get("profile") or {}).get("info_cache") or {}
                for prof_name, info in cache.items():
                    if not isinstance(info, dict):
                        continue
                    un = str(info.get("user_name") or "").strip()
                    if _canon_gmail(un) == canon_target:
                        _add(f"chrome:{prof_name}", _find_cookie_db(chrome_root / prof_name))
            except Exception:
                pass
        for sub in sorted(chrome_root.iterdir()):
            if not sub.is_dir():
                continue
            pref_p = sub / "Preferences"
            if pref_p.is_file():
                try:
                    pref = json.loads(pref_p.read_text(encoding="utf-8", errors="ignore"))
                    for acct_info in pref.get("account_info") or []:
                        if isinstance(acct_info, dict) and _canon_gmail(acct_info.get("email")) == canon_target:
                            _add(f"chrome:{sub.name}", _find_cookie_db(sub))
                except Exception:
                    pass

    # 3. Explicit fallback chrome_profile if nothing email-matched was found
    if not sources and chrome_profile:
        _add(f"chrome:{chrome_profile}", _find_cookie_db(chrome_root / chrome_profile))
    return sources


def extract_google_cookies(chrome_profile: str, target_email: str = "", *, root: Path = ROOT) -> tuple[list[dict], str]:
    gsv_mod = getattr(_GWS_MOD, "gsv", None) if _GWS_MOD is not None else None
    for label, db in _discover_google_cookie_sources(target_email, chrome_profile, root=root):
        cks: list[dict] = []
        if db.suffix == ".json":
            try:
                raw = json.loads(db.read_text(encoding="utf-8", errors="ignore"))
                raw_list = raw if isinstance(raw, list) else (raw.get("cookies") or [])
                if gsv_mod is not None:
                    cks = gsv_mod.sanitize_playwright_cookies(raw_list, filter_fn=gsv_mod.is_google_domain)
                else:
                    cks = [c for c in raw_list if isinstance(c, dict) and any(d in str(c.get("domain") or "").lower() for d in DOMAINS)]
            except Exception:
                cks = []
        elif gsv_mod is not None:
            cks, _ = gsv_mod.extract_cookies_from_sqlite_db(db, domain_filter=gsv_mod.is_google_domain)
        if not cks and db.suffix != ".json":
            cks = _extract_google_cookies_from_db(db)
        if any(c.get("name") in ("SID", "__Secure-1PSID", "__Secure-3PSID") for c in cks):
            return cks, label
    return [], ""


def _sync_pool_status_ok(acct: str, *, root: Path = ROOT) -> None:
    """Clear invalid/cooldown state in accounts-status.json and mcp-bridge cooldowns.json."""
    try:
        cfg = gpool.load_config()
        now = time.time()
        with gpool._locked() as status_doc:
            rec = status_doc["accounts"].setdefault(acct, {})
            rec.update(state="ok", until=0, last_ok=now, detail="")
            status_doc["table"] = gpool.rows(cfg, status_doc, now)
            status_doc["table_at"] = now
    except Exception as exc:
        print(f"[{acct}] warn updating gpool status: {exc}", flush=True)

    cd_path = root / "mcp-bridge/state/cooldowns.json"
    if cd_path.exists():
        try:
            data = json.loads(cd_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and acct in data:
                data.pop(acct, None)
                tmp = cd_path.with_suffix(".tmp")
                tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
                tmp.replace(cd_path)
        except Exception:
            pass


def _build_launch_kwargs(acct: str, pdir: str, *, headful: bool, env: dict[str, str], proxy: str = PROXY) -> dict[str, Any]:
    """Build system Chrome launch options (never uses missing bundled playwright headless_shell)."""
    chrome = web.chrome_path()
    kw: dict[str, Any] = {
        "user_data_dir": pdir,
        "headless": False,
        "env": env,
        "locale": "zh-CN",
        "proxy": {"server": proxy, "bypass": "127.0.0.1,localhost"},
        "args": [
            "--disable-blink-features=AutomationControlled",
            "--password-store=basic",
            "--use-mock-keychain",
            "--no-first-run",
            "--no-default-browser-check",
            "--hide-crash-restore-bubble",
            "--no-sandbox",
            "--disable-dev-shm-usage",
            "--disable-gpu",
            "--enable-unsafe-swiftshader",
            "--disable-features=BoundSessionCredentials",
        ],
        "ignore_default_args": ["--enable-automation"],
        "viewport": {"width": 1440, "height": 900} if (str(env.get("DISPLAY") or "").strip() == ":98" or (str(env.get("DISPLAY") or "").strip().startswith(":") and str(env.get("DISPLAY") or "").strip()[1:].isdigit() and 220 <= int(str(env.get("DISPLAY") or "").strip()[1:]) <= 239)) else {"width": 1280, "height": 860},
        "timeout": 60000,
    }
    if (str(env.get("DISPLAY") or "").strip() == ":98" or (str(env.get("DISPLAY") or "").strip().startswith(":") and str(env.get("DISPLAY") or "").strip()[1:].isdigit() and 220 <= int(str(env.get("DISPLAY") or "").strip()[1:]) <= 239)):
        kw["args"].extend(["--window-size=1440,900", "--window-position=0,0"])
    if chrome:
        kw["executable_path"] = chrome
    elif not headful:
        kw["headless"] = True
    return kw


def _visible(page: Any, selector: str, timeout_ms: int = 800):
    try:
        loc = page.locator(selector).first
        loc.wait_for(state="visible", timeout=timeout_ms)
        return loc
    except Exception:
        return None


def _page_body(page: Any) -> str:
    try:
        return page.inner_text("body") or ""
    except Exception:
        return ""


def _safe_shot(page: Any, path: str) -> None:
    try:
        page.screenshot(path=path, full_page=False, timeout=4000)
    except Exception:
        pass


def _parse_openai_auth_error(url: str) -> str:
    """Extract errorCode/kind from https://auth.openai.com/error?payload=... if present."""
    u = str(url or "")
    if "auth.openai.com/error" not in u.lower():
        return ""
    try:
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(u).query)
        raw_p = (qs.get("payload") or [""])[0]
        if raw_p:
            pad = "=" * (-len(raw_p) % 4)
            info = json.loads(base64.urlsafe_b64decode(raw_p + pad).decode("utf-8", "replace"))
            code = str(info.get("errorCode") or info.get("kind") or "").strip()
            if code:
                return code
    except Exception:
        pass
    return "openai_auth_error"


def _detect_challenge(page: Any) -> tuple[str, str]:
    """Detect Cloudflare/reCAPTCHA, Google phone/QR device challenge, or soft CF wait state."""
    if _GWS_MOD is not None and hasattr(_GWS_MOD, "detect_human_challenge"):
        try:
            kind, detail = _GWS_MOD.detect_human_challenge(page)
            if kind in ("google_qr", "captcha", "cf_loading"):
                return kind, detail
        except Exception:
            pass
    body = _page_body(page)
    low = body.lower()
    try:
        title = (page.title() or "").lower()
    except Exception:
        title = ""
    m_url = _VERIFY_URL_RE.search(body)
    verify_url = m_url.group(1) if m_url else ""
    if verify_url and not verify_url.lower().startswith("http"):
        verify_url = "https://" + verify_url

    cur = (getattr(page, "url", "") or "").lower()
    if "accounts.google.com" in cur or verify_url:
        has_qr = bool(verify_url) or any(m in low or m in body for m in _QR_MARKERS) or bool(
            _visible(page, 'img[alt*="QR"], img[alt*="二维码"]', 300)
        )
        if has_qr:
            return "google_qr", verify_url

    has_auth_input = bool(
        _visible(
            page,
            'input[type="email"]:visible, input[type="password"]:visible, input[id="totpPin"]:visible, input[name="code"]:visible',
            200,
        )
    )
    try:
        for sel in (
            "iframe[src*='challenges.cloudflare.com']:visible",
            "iframe[src*='recaptcha'][src*='bframe']:visible",
        ):
            loc = page.locator(sel)
            if loc.count() > 0 and loc.first.is_visible():
                return "captcha", ""
    except Exception:
        pass

    if not has_auth_input:
        if any(m in low or m in title for m in _CF_HARD_MARKERS):
            return "captcha", ""
        if any(m in low or m in title for m in _CF_SOFT_MARKERS):
            return "cf_loading", ""
    return "", ""


_COMPOSER_SELECTOR = (
    "div[contenteditable='true'].ProseMirror:visible, "
    "div[contenteditable='true']#prompt-textarea:visible, "
    "textarea#prompt-textarea:visible, "
    "#pending-home-input:visible"
)
_EXTRA_LOGGED_OUT_RE = re.compile(
    r"(无法加载你的账户|请重试，或退出登录后重新登录|Log in or sign up|Continue with Google)",
    re.I,
)


def _clear_stale_openai_cookies(ctx: Any) -> int:
    """Drop expired ChatGPT/OpenAI auth cookies while keeping Cloudflare clearance & Google cookies."""
    if ctx is None or not hasattr(ctx, "cookies") or not hasattr(ctx, "clear_cookies"):
        return 0
    try:
        all_cks = ctx.cookies()
    except Exception:
        return 0
    drop_names = ("session-token", "next-auth", "oai-sc", "oai-asli", "oai-client-auth-info", "__oailb")
    kept = []
    dropped = 0
    for c in all_cks:
        dom = (c.get("domain") or "").lower()
        name = (c.get("name") or "").lower()
        is_oai = "chatgpt.com" in dom or "openai.com" in dom
        if is_oai and any(k in name for k in drop_names):
            dropped += 1
            continue
        kept.append(c)
    if dropped:
        try:
            ctx.clear_cookies()
            if kept:
                ctx.add_cookies(kept)
        except Exception:
            return 0
    return dropped


def _save_session_artifacts(acct: str, pdir: str, ctx: Any, email_addr: str) -> None:
    prof_path = Path(pdir)
    if email_addr:
        try:
            (prof_path.parent / f"{acct}.email").write_text(email_addr.strip() + "\n", encoding="utf-8")
        except OSError:
            pass
    if ctx is not None and hasattr(ctx, "storage_state"):
        try:
            ss_path = prof_path / "storage_state.json"
            ctx.storage_state(path=str(ss_path))
            os.chmod(ss_path, 0o600)
        except Exception:
            pass
    gsv_mod = getattr(_GWS_MOD, "gsv", None) if _GWS_MOD is not None else None
    if gsv_mod is not None and ctx is not None:
        try:
            gsv_mod.wean_third_party_profile_google_cookies(
                ROOT, "chatgpt-web", prof_path, email=email_addr, ctx=ctx, source="oauth_wean:chatgpt-web"
            )
        except Exception:
            pass


def _verify_chatgpt_me(page: Any, expected_email: str = "", *, ctx: Any = None, wait_sec: float = 10.0) -> dict[str, Any] | None:
    """Verify genuine authenticated ChatGPT session (must have composer/ok state, not guest ua- ID)."""
    cur = (getattr(page, "url", "") or "").lower()
    if "chatgpt.com" not in cur or "/auth/" in cur or "auth.openai.com" in cur or "accounts.google.com" in cur:
        return None

    deadline = time.monotonic() + max(1.0, wait_sec)
    has_composer = False
    while time.monotonic() < deadline:
        # Dismiss optional post-login welcome modal if blocking composer
        for sel in (
            'button:has-text("Okay, let\'s go")',
            'button:has-text("Okay, let’s go")',
            'button:has-text("Get started")',
            'button:has-text("开始使用")',
            'button:has-text("好的")',
        ):
            btn = _visible(page, sel, 200)
            if btn:
                try:
                    btn.click(timeout=2000)
                    page.wait_for_timeout(800)
                except Exception:
                    pass
        body = _page_body(page)
        if web.LOGGED_OUT_BODY.search(body) or _EXTRA_LOGGED_OUT_RE.search(body):
            return None
        if _visible(page, _COMPOSER_SELECTOR, 400):
            has_composer = True
            break
        time.sleep(0.5)

    if not has_composer:
        return None

    if ctx is not None and hasattr(ctx, "cookies"):
        try:
            cks = {c.get("name") for c in ctx.cookies("https://chatgpt.com") if c.get("value")}
            has_sess = any("session-token" in (n or "") for n in cks)
            if not has_sess:
                return None
        except Exception:
            pass

    try:
        snap = page.evaluate(web.SNAP_JS, [web.RESP, web.STOP])
    except Exception:
        snap = None
    if isinstance(snap, dict) and "url" in snap:
        if web.classify(snap, has_input=True) != "ok":
            return None

    try:
        me = page.evaluate(
            """async () => {
                try {
                    const r = await fetch('/backend-api/me', { credentials: 'include' });
                    return r.ok ? await r.json() : null;
                } catch (e) {
                    return null;
                }
            }"""
        )
    except Exception:
        return None
    if not isinstance(me, dict) or not me.get("id"):
        return None
    uid_low = str(me.get("id") or "").strip().lower()
    got_em = str(me.get("email") or "").strip().lower()
    if uid_low.startswith("ua-") or (not got_em):
        return None
    exp_low = expected_email.strip().lower()
    if exp_low and got_em and "@privaterelay.appleid.com" not in got_em:
        if _canon_gmail(exp_low) != _canon_gmail(got_em) and not exp_low.startswith(got_em.split("@", 1)[0]):
            return None
    return me


def _fill_and_submit(loc: Any, value: str, btn_selectors: tuple[str, ...], page: Any) -> None:
    loc.click()
    try:
        loc.fill("")
    except Exception:
        pass
    loc.type(value, delay=35)
    page.wait_for_timeout(350)
    for sel in btn_selectors:
        btn = _visible(page, sel, 500)
        if btn:
            try:
                btn.click(timeout=4000)
                return
            except Exception:
                pass
    try:
        loc.press("Enter")
    except Exception:
        page.keyboard.press("Enter")


def _wait_manual_loop(
    page: Any,
    acct: str,
    expected_email: str,
    max_wait: int,
    *,
    ctx: Any = None,
    reason: str = "",
    creds: dict[str, Any] | None = None,
    gws_state: dict[str, Any] | None = None,
    resume_on_clear: bool = False,
) -> bool | str:
    """Wait in visible desktop Chrome mode until human completes login or challenge clears for auto-resume."""
    disp = os.environ.get("DISPLAY", ":0").strip() or ":0"
    tgt = str(os.environ.get("AIGROUPCHAT_HANDOFF_TARGET") or ("recovery" if disp == ":98" else "display0"))
    eff_wait = (_GWS_MOD.effective_manual_wait_sec(max_wait, 180) if (_GWS_MOD is not None and hasattr(_GWS_MOD, "effective_manual_wait_sec")) else (7200 if int(max_wait or 0) <= 0 else max(180, int(max_wait))))
    rs = (reason or "请完成最后一步验证").replace("\n", " ")[:120]
    print(f"[{acct}] [HANDOFF_REQUIRED] target={tgt} display={disp} reason={rs}", flush=True)
    wait_desc = "不会提前关闭，直到登录成功或您关闭窗口" if int(max_wait or 0) <= 0 else f"最长 {eff_wait}s"
    print(f"[{acct}] 桌面交互等待人工完成验证（{wait_desc}，通过后将自动续接并保存）...", flush=True)
    deadline = time.monotonic() + eff_wait
    g_creds_poll = creds or {"email": expected_email, "raw_email": expected_email}
    def _cgw_ready(p):
        u_p = getattr(p, "url", "") or ""
        return "chatgpt.com" in u_p and "/auth/" not in u_p and "auth.openai.com" not in u_p and bool(_verify_chatgpt_me(p, expected_email=expected_email, ctx=ctx, wait_sec=1.5))
    while time.monotonic() < deadline:
        try:
            if page.is_closed():
                return False
        except Exception:
            return False
        if _GWS_MOD is not None and hasattr(_GWS_MOD, "poll_handoff_cmd_file"):
            c_res = _GWS_MOD.poll_handoff_cmd_file(page, g_creds_poll, gws_state or {}, target_ready_fn=_cgw_ready)
            if c_res and c_res.get("completed"):
                return True
        cur = getattr(page, "url", "") or ""
        if "chatgpt.com" in cur and "/auth/" not in cur and "auth.openai.com" not in cur:
            me = _verify_chatgpt_me(page, expected_email=expected_email, ctx=ctx, wait_sec=3.0)
            if me:
                print(f"[{acct}] Login verified! user={me.get('email') or me.get('id')}", flush=True)
                return True
        if resume_on_clear:
            kind_now, _ = _detect_challenge(page)
            low_c = cur.lower()
            if "accounts.google.com" in low_c and _GWS_MOD is not None and hasattr(_GWS_MOD, "has_automatable_google_step"):
                g_creds = creds or {"email": expected_email, "raw_email": expected_email}
                if _GWS_MOD.has_automatable_google_step(page, g_creds, gws_state):
                    print(f"[{acct}] [HANDOFF_RESUMED] 检测到 Google 人机验证已通过，正在自动续接填写密码/2FA...", flush=True)
                    return "resume"
            elif "accounts.google.com" not in low_c and kind_now is None and "auth.openai.com/about-you" not in low_c:
                if _visible(page, 'button:has-text("Continue with Google"), button:has-text("使用 Google"), button:has-text("Log in"), button:has-text("登录"), input[type="email"]', 150):
                    print(f"[{acct}] [HANDOFF_RESUMED] 检测到护盾验证已通过，正在自动续接登录流程...", flush=True)
                    return "resume"
        time.sleep(0.75)
    return False


def _run_login_steps(page: Any, acct: str, creds: dict[str, Any], *, max_wait: int, wait_manual: bool, ctx: Any = None) -> tuple[bool, int]:
    email = creds["email"]
    canon = creds["canonical_email"]
    pw = creds["password"]
    pw_alt = creds["password_alt"]
    totp = creds["totp_secret"]
    totp_old = creds["totp_secret_old"]
    rec_email = creds["recovery_email"]
    is_gmail = canon.endswith("@gmail.com") or email.lower().endswith("@googlemail.com")

    print(
        f"[{acct}] Creds: email={email or '-'} mode={'google_oauth' if is_gmail else 'openai_direct'} "
        f"has_pw={bool(pw)} has_2fa={bool(totp)} has_recovery={bool(rec_email)}",
        flush=True,
    )

    page.goto("https://chatgpt.com/auth/login", wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(3000)

    # Dismiss optional cookie banner or landing login CTA
    for sel in (
        'button:has-text("Accept all")',
        'button:has-text("全部接受")',
        'button[data-testid="login-button"]',
        'a[href*="/auth/login"]',
        'button:has-text("Log in")',
        'button:has-text("登录")',
    ):
        btn = _visible(page, sel, 700)
        if btn:
            try:
                btn.click(timeout=3000)
                page.wait_for_timeout(1500)
            except Exception:
                pass

    state_flags = {
        "clicked_google_btn": False,
        "email_sent": False,
        "clicked_other_acct": False,
        "clicked_try_other_way": False,
        "pw_attempts": 0,
        "totp_attempts": 0,
        "email_otp_attempts": 0,
        "recovery_sent": False,
    }
    cf_loading_since: float | None = None
    run_started_ts = time.time()
    gws_state: dict[str, Any] = {"sent_ts": run_started_ts}
    g_creds_obj = {
        "raw_email": email,
        "email": canon or email,
        "password": pw,
        "password_alt": pw_alt,
        "totp_secret": totp,
        "totp_secret_old": totp_old,
        "recovery_email": rec_email,
    }
    deadline = time.monotonic() + max_wait
    submit_btns = ('button:has-text("下一步")', 'button:has-text("Next")', 'button:has-text("Continue")', 'button:has-text("继续")', 'button[type="submit"]')

    while time.monotonic() < deadline:
        cur = getattr(page, "url", "") or ""
        oai_err = _parse_openai_auth_error(cur)
        if oai_err:
            shot = f"/tmp/{acct}_openai_err.png"
            _safe_shot(page, shot)
            print(f"[{acct}] OpenAI 登录拒绝 ({oai_err})，无需继续等待 (screenshot={shot})", flush=True)
            return False, 1

        if "chatgpt.com" in cur and "/auth/" not in cur and "auth.openai.com" not in cur:
            page.wait_for_timeout(2000)
            me = _verify_chatgpt_me(page, expected_email=email, ctx=ctx, wait_sec=8.0)
            if me:
                print(f"[{acct}] Login verified! user={me.get('email') or me.get('id')}", flush=True)
                return True, 0

        kind, verify_url = _detect_challenge(page)
        if kind == "cf_loading":
            if cf_loading_since is None:
                cf_loading_since = time.monotonic()
            if time.monotonic() - cf_loading_since < 8.0:
                time.sleep(1.5)
                continue
            kind = "captcha"
        else:
            cf_loading_since = None

        if kind == "google_qr":
            shot = f"/tmp/{acct}_qr.png"
            _safe_shot(page, shot)
            print(f"[{acct}] needs_human_verification: Google QR / phone verification detected {verify_url} (screenshot={shot})", flush=True)
            if wait_manual and _wait_manual_loop(page, acct, email, (0 if max_wait <= 0 else max(max_wait, 180)), ctx=ctx, creds=g_creds_obj, gws_state=gws_state, reason="请在手机端完成 Google 确认或扫码验证"):
                return True, 0
            return False, 2
        if kind == "captcha":
            shot = f"/tmp/{acct}_cf.png"
            _safe_shot(page, shot)
            print(f"[{acct}] needs_human_verification: Cloudflare / reCAPTCHA challenge detected (screenshot={shot})", flush=True)
            if wait_manual:
                wres = _wait_manual_loop(
                    page, acct, email, (0 if max_wait <= 0 else max(max_wait, 180)),
                    ctx=ctx, reason="请点击画面里的 Cloudflare / Google 人机验证",
                    creds=g_creds_obj, gws_state=gws_state, resume_on_clear=True,
                )
                if wres == "resume":
                    cf_loading_since = None
                    deadline = max(deadline, time.monotonic() + 60)
                    page.wait_for_timeout(400)
                    continue
                if wres:
                    return True, 0
            return False, 1

        body = _page_body(page)
        low = body.lower()

        if any(m in low for m in _WRONG_PW_MARKERS):
            if not (pw_alt and state_flags["pw_attempts"] == 1):
                shot = f"/tmp/{acct}_wrong_pw.png"
                _safe_shot(page, shot)
                print(f"[{acct}] wrong password or Google account not found (screenshot={shot})", flush=True)
                if wait_manual and _wait_manual_loop(page, acct, email, (0 if max_wait <= 0 else max(max_wait, 180)), ctx=ctx, creds=g_creds_obj, gws_state=gws_state, reason="账号或密码不匹配，请在下方输入正确密码完成登录"):
                    return True, 0
                return False, 1

        if "auth.openai.com/about-you" in cur.lower() or (
            _visible(page, 'input[name="name"]:visible', 250) and _visible(page, '[aria-label^="month"], [aria-label^="year"]', 250)
        ):
            shot = f"/tmp/{acct}_about_you.png"
            _safe_shot(page, shot)
            print(f"[{acct}] needs_human_verification: auth.openai.com/about-you requires manual profile completion (screenshot={shot})", flush=True)
            if wait_manual and _wait_manual_loop(page, acct, email, (0 if max_wait <= 0 else max(max_wait, 180)), ctx=ctx, creds=g_creds_obj, gws_state=gws_state, reason="请在画面里填写 OpenAI 姓名与生日 (about-you) 后点继续"):
                return True, 0
            return False, 1

        if "accounts.google.com" in cur:
            if _GWS_MOD is not None and hasattr(_GWS_MOD, "step_google_oauth"):
                rem_sec = min(90, max(20, int(deadline - time.monotonic())))
                sso_ok, sso_rc, sso_detail = _GWS_MOD.step_google_oauth(
                    page,
                    acct,
                    {
                        "raw_email": email,
                        "email": canon or email,
                        "password": pw,
                        "password_alt": pw_alt,
                        "totp_secret": totp,
                        "totp_secret_old": totp_old,
                        "recovery_email": rec_email,
                    },
                    root=ROOT,
                    timeout_sec=rem_sec,
                    is_target_ready=lambda p: "accounts.google.com" not in str(getattr(p, "url", "") or "").lower(),
                    started_ts=run_started_ts,
                    pause_on_challenge=True,
                    state=gws_state,
                )
                if sso_ok:
                    page.wait_for_timeout(1500)
                    continue
                shot = f"/tmp/{acct}_google_sso.png"
                _safe_shot(page, shot)
                if sso_rc == 4:
                    print(f"[{acct}] needs_human_verification: Cloudflare / reCAPTCHA challenge detected ({sso_detail}) (screenshot={shot})", flush=True)
                    if wait_manual:
                        wres = _wait_manual_loop(
                            page, acct, email, (0 if max_wait <= 0 else max(max_wait, 180)),
                            ctx=ctx, reason="请完成 Google 人机验证，通过后将自动填写密码/2FA",
                            creds=g_creds_obj, gws_state=gws_state, resume_on_clear=True,
                        )
                        if wres == "resume":
                            deadline = max(deadline, time.monotonic() + 60)
                            page.wait_for_timeout(400)
                            continue
                        if wres:
                            return True, 0
                    return False, 1
                if sso_rc == 2:
                    if wait_manual and _wait_manual_loop(page, acct, email, (0 if max_wait <= 0 else max(max_wait, 180)), ctx=ctx, creds=g_creds_obj, gws_state=gws_state, reason=f"需要手机确认 ({sso_detail})"):
                        return True, 0
                    return False, 2
                if wait_manual and _wait_manual_loop(page, acct, email, (0 if max_wait <= 0 else max(max_wait, 180)), ctx=ctx, creds=g_creds_obj, gws_state=gws_state, reason=f"Google 登录停在人工确认处 ({sso_detail})"):
                    return True, 0
                return False, 1

            # Fallback Google OAuth state machine when standalone tests run without google_web_sso.py
            # 1. Google password input (MUST precede account-chip check because /challenge/pwd shows email pill at top)
            pwd_loc = _visible(page, 'input[type="password"]:visible, input[name="Passwd"]:visible', 600)
            if pwd_loc:
                use_pw = pw_alt if (state_flags["pw_attempts"] == 1 and pw_alt) else pw
                if not use_pw:
                    print(f"[{acct}] 缺少密码凭据，无法自动登录 {email}", flush=True)
                    if wait_manual and _wait_manual_loop(page, acct, email, (0 if max_wait <= 0 else max(max_wait, 180)), ctx=ctx, creds=g_creds_obj, gws_state=gws_state, reason="缺少密码，请在下方输入密码完成登录"):
                        return True, 0
                    return False, 1
                if state_flags["pw_attempts"] < (2 if pw_alt else 1):
                    label = "备用密码" if (state_flags["pw_attempts"] == 1 and pw_alt) else "密码"
                    print(f"[{acct}] 正在自动填充 Google {label}...", flush=True)
                    _fill_and_submit(pwd_loc, use_pw, submit_btns, page)
                    state_flags["pw_attempts"] += 1
                    page.wait_for_timeout(2500)
                    continue

            # 2. Phone SMS verification check (try Authenticator alternative if available, else abort safely)
            if any(m in low for m in _PHONE_MARKERS) and not _visible(page, 'input[id="totpPin"]:visible, input[name="totpPin"]:visible', 200):
                if totp and not state_flags["clicked_try_other_way"]:
                    alt = _visible(page, 'button:has-text("Try another way"), button:has-text("试试其他方式")', 600)
                    if alt:
                        print(f"[{acct}] 尝试切换为 2FA 身份验证器验证...", flush=True)
                        state_flags["clicked_try_other_way"] = True
                        alt.click(timeout=3000)
                        page.wait_for_timeout(2000)
                        continue
                shot = f"/tmp/{acct}_phone.png"
                _safe_shot(page, shot)
                print(f"[{acct}] phone verification required (aborted safely) (screenshot={shot})", flush=True)
                if wait_manual and _wait_manual_loop(page, acct, email, (0 if max_wait <= 0 else max(max_wait, 180)), ctx=ctx):
                    return True, 0
                return False, 2

            # 3. Choose verification method (/challenge/selection -> Authenticator first, then recovery email)
            if "/challenge/selection" in cur or "choose a way to sign in" in low or "选择" in body or "verify it" in low:
                opt = None
                if totp and not state_flags.get("clicked_totp_opt"):
                    opt = _visible(
                        page,
                        'div[data-challengetype="6"], li:has-text("身份验证器"), div[role="link"]:has-text("身份验证器"), '
                        'li:has-text("Authenticator"), div[role="link"]:has-text("Authenticator")',
                        600,
                    )
                    if opt:
                        print(f"[{acct}] 选择 2FA 身份验证器验证...", flush=True)
                        state_flags["clicked_totp_opt"] = True
                        opt.click(timeout=3000)
                        page.wait_for_timeout(2000)
                        continue
                if rec_email and not state_flags.get("clicked_rec_opt"):
                    opt = _visible(
                        page,
                        'div[data-challengetype="12"], li:has-text("辅助邮箱"), div[role="link"]:has-text("辅助邮箱"), '
                        'li:has-text("Confirm your recovery email"), div[role="link"]:has-text("recovery email")',
                        500,
                    )
                    if opt:
                        print(f"[{acct}] 选择辅助邮箱验证...", flush=True)
                        state_flags["clicked_rec_opt"] = True
                        opt.click(timeout=3000)
                        page.wait_for_timeout(2000)
                        continue
                if "/challenge/selection" in cur and not state_flags.get("logged_selection_opts"):
                    state_flags["logged_selection_opts"] = True
                    try:
                        opts = page.evaluate(
                            "() => Array.from(document.querySelectorAll('[data-challengetype], li[jsaction], div[role=link]')).map(e => (e.getAttribute('data-challengetype') || '') + ':' + (e.innerText || '').trim().slice(0, 80))"
                        )
                        print(f"[{acct}] selection options: {opts}", flush=True)
                    except Exception:
                        pass

            # 4. Google TOTP 2FA pin
            totp_loc = _visible(page, 'input[id="totpPin"]:visible, input[name="totpPin"]:visible', 600)
            if totp_loc:
                sec = totp_old if (state_flags["totp_attempts"] == 1 and totp_old) else totp
                if not sec:
                    print(f"[{acct}] 页面要求 2FA 动态验证码，但凭据库未存 totp_secret", flush=True)
                    if wait_manual and _wait_manual_loop(page, acct, email, (0 if max_wait <= 0 else max(max_wait, 180)), ctx=ctx):
                        return True, 0
                    return False, 1
                if state_flags["totp_attempts"] < (2 if totp_old else 1):
                    code = compute_totp(sec)
                    print(f"[{acct}] 正在自动生成并填入 Google 2FA 验证码...", flush=True)
                    _fill_and_submit(totp_loc, code, submit_btns, page)
                    state_flags["totp_attempts"] += 1
                    page.wait_for_timeout(3000)
                    continue

            # 5. Recovery email
            rec_loc = _visible(page, 'input[name="knowledgePreregisteredEmailResponse"]:visible', 500)
            if rec_loc and rec_email and not state_flags["recovery_sent"]:
                print(f"[{acct}] 正在自动填充辅助邮箱验证...", flush=True)
                _fill_and_submit(rec_loc, rec_email, submit_btns, page)
                state_flags["recovery_sent"] = True
                page.wait_for_timeout(2500)
                continue

            # 6. Google email identifier input
            em_loc = _visible(page, 'input[type="email"]:visible, input[name="identifier"]:visible', 500)
            if em_loc and not state_flags["email_sent"] and email:
                print(f"[{acct}] 正在自动填充 Google 邮箱...", flush=True)
                _fill_and_submit(em_loc, email, submit_btns, page)
                state_flags["email_sent"] = True
                page.wait_for_timeout(2500)
                continue

            # 7. Google account chooser (only outside /challenge/* pages so profile pill never loops)
            if email and "/challenge/" not in cur and not em_loc:
                target = email.lower()
                canon_target = _canon_gmail(target)
                if not state_flags.get("clicked_chooser_acct"):
                    acc_loc = _visible(
                        page,
                        f"[data-email='{target}'], [data-identifier='{target}'], [data-email='{canon_target}'], [data-identifier='{canon_target}']",
                        400,
                    )
                    if acc_loc:
                        print(f"[{acct}] 选择匹配的 Google 账号项...", flush=True)
                        state_flags["clicked_chooser_acct"] = True
                        try:
                            acc_loc.click(timeout=3000)
                        except Exception:
                            pass
                        page.wait_for_timeout(2500)
                        continue
                if not state_flags["clicked_other_acct"]:
                    other = _visible(page, 'div:has-text("Use another account"), div:has-text("使用其他账号"), li:has-text("Use another account"), li:has-text("使用其他账号")', 400)
                    if other:
                        print(f"[{acct}] 点击「使用其他账号」切换目标邮箱...", flush=True)
                        other.click(timeout=3000)
                        state_flags["clicked_other_acct"] = True
                        page.wait_for_timeout(2000)
                        continue

            # 8. Consent / Skip / Agree buttons on Google
            consent = _visible(
                page,
                'button:has-text("继续"), button:has-text("Continue"), button:has-text("允许"), button:has-text("Allow"), '
                'button:has-text("我同意"), button:has-text("I agree"), button:has-text("以后再说"), button:has-text("Not now"), '
                'button:has-text("暂不"), button:has-text("跳过"), button#confirm',
                500,
            )
            if consent:
                print(f"[{acct}] 点击 Google 授权/确认按钮...", flush=True)
                consent.click(timeout=3000)
                page.wait_for_timeout(2500)
                continue

        else:
            if is_gmail and not state_flags["clicked_google_btn"]:
                g_btn = _visible(
                    page,
                    "button:has-text('Google'), button:has-text('Google 账户'), button[data-provider='google'], [data-testid*='google'], a:has-text('Google')",
                    4500,
                )
                if g_btn:
                    print(f"[{acct}] Clicking 'Continue with Google'...", flush=True)
                    state_flags["clicked_google_btn"] = True
                    try:
                        g_btn.click(timeout=5000)
                        page.wait_for_timeout(3000)
                        continue
                    except Exception as exc:
                        print(f"[{acct}] Google button click warn: {exc}", flush=True)
                else:
                    time.sleep(1.0)
                    continue

            # OpenAI / ChatGPT direct login flow (Outlook / iCloud / email+password)
            em_loc = None if is_gmail else _visible(page, 'input[name="username"]:visible, input[name="email"]:visible, input[type="email"]:visible, #email-input:visible', 600)
            if em_loc and not state_flags["email_sent"] and email:
                print(f"[{acct}] 正在自动填充 ChatGPT 邮箱...", flush=True)
                _fill_and_submit(em_loc, email, ('button[type="submit"]', 'button:has-text("Continue")', 'button:has-text("继续")'), page)
                state_flags["email_sent"] = True
                page.wait_for_timeout(2500)
                continue

            pw_alt_btn = _visible(page, 'button:has-text("Log in with a password"), button:has-text("改用密码"), button:has-text("使用密码")', 400)
            if pw_alt_btn and pw:
                pw_alt_btn.click(timeout=3000)
                page.wait_for_timeout(1500)
                continue

            pwd_loc = _visible(page, 'input[type="password"]:visible, input[name="password"]:visible, #password:visible', 600)
            if pwd_loc:
                use_pw = pw_alt if (state_flags["pw_attempts"] == 1 and pw_alt) else pw
                if not use_pw:
                    print(f"[{acct}] 缺少密码凭据，无法自动登录 {email}", flush=True)
                    if wait_manual and _wait_manual_loop(page, acct, email, (0 if max_wait <= 0 else max(max_wait, 180)), ctx=ctx, creds=g_creds_obj, gws_state=gws_state, reason="缺少密码，请在下方输入密码完成登录"):
                        return True, 0
                    return False, 1
                if state_flags["pw_attempts"] < (2 if pw_alt else 1):
                    print(f"[{acct}] 正在自动填充 ChatGPT 密码...", flush=True)
                    _fill_and_submit(pwd_loc, use_pw, ('button[type="submit"]', 'button:has-text("Continue")', 'button:has-text("继续")', 'button:has-text("Log in")'), page)
                    state_flags["pw_attempts"] += 1
                    page.wait_for_timeout(2500)
                    continue

            otp_loc = _visible(
                page,
                'input[name="code"]:visible, input[name="totp"]:visible, input[autocomplete="one-time-code"]:visible, input[inputmode="numeric"]:visible',
                600,
            )
            if otp_loc:
                wants_email_otp = any(m in low for m in _EMAIL_OTP_MARKERS) and not any(m in low for m in _TOTP_APP_MARKERS)
                if not wants_email_otp and totp and state_flags["totp_attempts"] < (2 if totp_old else 1):
                    sec = totp_old if (state_flags["totp_attempts"] == 1 and totp_old) else totp
                    code = compute_totp(sec)
                    print(f"[{acct}] 正在自动生成并填入 ChatGPT 2FA 验证码...", flush=True)
                    _fill_and_submit(otp_loc, code, ('button[type="submit"]', 'button:has-text("Continue")', 'button:has-text("Verify")', 'button:has-text("继续")', 'button:has-text("验证")'), page)
                    state_flags["totp_attempts"] += 1
                    page.wait_for_timeout(3000)
                    continue
                if state_flags["email_otp_attempts"] == 0 and email:
                    print(f"[{acct}] 检测到邮箱一次性验证码页，尝试自动读取收件箱验证码...", flush=True)
                    code, note = _fetch_email_otp(email)
                    state_flags["email_otp_attempts"] += 1
                    if code:
                        print(f"[{acct}] 已取得邮箱验证码 ({note})，正在填入...", flush=True)
                        _fill_and_submit(otp_loc, code, ('button[type="submit"]', 'button:has-text("Continue")', 'button:has-text("Verify")', 'button:has-text("继续")'), page)
                        page.wait_for_timeout(3000)
                        continue
                    print(f"[{acct}] needs_human_verification: 邮箱验证码未自动取到 ({note})", flush=True)
                    if wait_manual and _wait_manual_loop(page, acct, email, (0 if max_wait <= 0 else max(max_wait, 180)), ctx=ctx, creds=g_creds_obj, gws_state=gws_state, reason="请填入邮箱收到的验证码"):
                        return True, 0
                    return False, 1

            # Post-login OpenAI authorize / continue buttons
            if "auth.openai.com" in cur.lower():
                for pat in ("Continue", "Authorize", "Allow", "继续", "授权", "允许"):
                    btn = _visible(page, f'button:has-text("{pat}")', 250)
                    if btn:
                        try:
                            btn.click(timeout=2500)
                            page.wait_for_timeout(1500)
                            break
                        except Exception:
                            pass

        time.sleep(1.5)

    if wait_manual and _wait_manual_loop(page, acct, email, (0 if max_wait <= 0 else max(max_wait, 180)), ctx=ctx, reason="页面停在当前步骤，请完成后点击检测或继续", creds=g_creds_obj, gws_state=gws_state, resume_on_clear=True):
        return True, 0
    shot = f"/tmp/{acct}_timeout.png"
    _safe_shot(page, shot)
    print(f"[{acct}] Login timed out after {max_wait}s. URL={getattr(page, 'url', '')} screenshot={shot}", flush=True)
    return False, 1


def login_account(
    acct: str,
    email: str = "",
    chrome_profile: str = "Default",
    max_wait: int = 120,
    *,
    headful: bool = False,
    wait_manual: bool = False,
) -> tuple[bool, int]:
    """Launch system Chrome (Xvfb or DISPLAY=:0) and perform ChatGPT Web login for `acct`."""
    creds = resolve_credentials(acct, email)
    target_email = creds["email"]
    print(f"[{acct}] Starting login for {target_email or acct} (headful={headful}, chrome={web.chrome_path() or 'bundled'})...", flush=True)

    pdir = os.path.join(DIR, "profiles", acct)
    os.makedirs(pdir, mode=0o700, exist_ok=True)
    lock_path = os.path.join(os.path.dirname(pdir), f"{acct}.lock")
    lockf = open(lock_path, "w", encoding="utf-8")
    try:
        fcntl.flock(lockf, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lockf.close()
        print(f"[{acct}] 账号浏览器当前正在被对话服务占用，请稍后空闲时再点重登。", flush=True)
        return False, 1

    xvfb = None
    ctx = None
    try:
        web._safe_clean_singleton(pdir)
        env = dict(os.environ)
        if headful:
            env.setdefault("DISPLAY", ":0")
            if str(env.get("DISPLAY") or "").strip() != ":0" and str(env.get("DISPLAY") or "").strip().startswith(":"):
                env.pop("XAUTHORITY", None)
            else:
                gdm_xauth = f"/run/user/{os.getuid()}/gdm/Xauthority"
                if not env.get("XAUTHORITY"):
                    env["XAUTHORITY"] = gdm_xauth if os.access(gdm_xauth, os.R_OK) else os.path.expanduser("~/.Xauthority")
        else:
            base_disp = 140 + (sum(map(ord, acct)) % 50)
            try:
                xvfb, disp, _ = web.launch_xvfb(base_disp)
                env["DISPLAY"] = disp
                env.pop("XAUTHORITY", None)
            except Exception as exc:
                print(f"[{acct}] Xvfb 启动异常 ({exc})，尝试默认环境", flush=True)

        try:
            from patchright.sync_api import sync_playwright
        except ImportError:
            from playwright.sync_api import sync_playwright

        active_proxy = PROXY
        if _GWS_MOD is not None and (not (os.environ.get("CHATGPTWEB_PROXY") or "").strip() or os.environ.get("CHATGPTWEB_PROXY", "").strip().rstrip("/") == "http://127.0.0.1:7890"):
            active_proxy = _GWS_MOD.resolve_proxy_for_pool_account(
                ROOT, "chatgpt-web", acct, fallback_proxy=PROXY, email_hint=target_email
            )
        gsv_mod = getattr(_GWS_MOD, "gsv", None) if _GWS_MOD is not None else None
        is_gmail_acct = target_email.lower().endswith(("@gmail.com", "@googlemail.com"))
        lease_cm = (
            gsv_mod.google_session_lease(ROOT, target_email, holder=f"oauth:chatgpt-web:{acct}", timeout_sec=90.0)
            if (gsv_mod is not None and is_gmail_acct)
            else contextlib.nullcontext({"acquired": False})
        )
        with lease_cm:
            cookies: list[dict] = []
            cookie_src = ""
            if _GWS_MOD is not None:
                cookies = _GWS_MOD.prepare_v10_profile_cookies(
                    ROOT, "chatgpt-web", acct, Path(pdir), email_hint=target_email, proxy_url=active_proxy, for_oauth_login=True
                ) or []
                if cookies:
                    cookie_src = "single_writer_vault"
            if not cookies and is_gmail_acct:
                cookies, cookie_src = extract_google_cookies(chrome_profile, target_email=target_email)
            if cookies:
                print(f"[{acct}] Seeded {len(cookies)} v10 Google SSO cookies from {cookie_src}", flush=True)

            kw = _build_launch_kwargs(acct, pdir, headful=headful, env=env, proxy=active_proxy)
            with sync_playwright() as p:
                ctx = p.chromium.launch_persistent_context(**kw)
                if cookies:
                    try:
                        ctx.add_cookies(cookies)
                    except Exception:
                        pass
                page = ctx.pages[0] if ctx.pages else ctx.new_page()

                if is_gmail_acct and _GWS_MOD is not None and hasattr(_GWS_MOD, "warm_sealed_gmail_in_context"):
                    _GWS_MOD.warm_sealed_gmail_in_context(
                        ROOT, ctx, page, target_email, pool="chatgpt-web", acct=acct
                    )

                try:
                    page.goto("https://chatgpt.com/", wait_until="domcontentloaded", timeout=45000)
                    page.wait_for_timeout(2500)
                    me_res = _verify_chatgpt_me(page, expected_email=target_email, ctx=ctx, wait_sec=10.0)
                    if me_res:
                        print(f"[{acct}] Already logged in as {me_res.get('email') or me_res.get('id')}!", flush=True)
                        _save_session_artifacts(acct, pdir, ctx, target_email or str(me_res.get("email") or ""))
                        _sync_pool_status_ok(acct)
                        return True, 0
                    dropped = _clear_stale_openai_cookies(ctx)
                    if dropped:
                        print(f"[{acct}] Cleared {dropped} stale ChatGPT auth cookies before relogin.", flush=True)
                except Exception as exc:
                    print(f"[{acct}] Pre-check notice: {exc}", flush=True)

                ok, rc = _run_login_steps(page, acct, creds, max_wait=max_wait, wait_manual=wait_manual, ctx=ctx)
                if ok:
                    _save_session_artifacts(acct, pdir, ctx, target_email)
                    _sync_pool_status_ok(acct)
                return ok, rc
    finally:
        _gsv_fin = getattr(_GWS_MOD, "gsv", None) if _GWS_MOD is not None else None
        if ctx is not None:
            if _gsv_fin is not None:
                try:
                    _gsv_fin.wean_third_party_profile_google_cookies(
                        ROOT, "chatgpt-web", Path(pdir), email=target_email, ctx=ctx, source="oauth_exit_wean:chatgpt-web"
                    )
                except Exception:
                    pass
            try:
                ctx.close()
            except Exception:
                pass
        if _gsv_fin is not None and Path(pdir).is_dir():
            try:
                _gsv_fin.wean_third_party_profile_google_cookies(
                    ROOT, "chatgpt-web", Path(pdir), email=target_email, ctx=None, source="oauth_disk_wean:chatgpt-web"
                )
            except Exception:
                pass
        if xvfb is not None:
            try:
                xvfb.terminate()
                xvfb.wait(timeout=3)
            except Exception:
                pass
        try:
            fcntl.flock(lockf, fcntl.LOCK_UN)
        except Exception:
            pass
        lockf.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="ChatGPT Web Auto/Interactive Login")
    parser.add_argument("--acct", required=True)
    parser.add_argument("--email", default="")
    parser.add_argument("--chrome", default="Default")
    parser.add_argument("--headful", action="store_true")
    parser.add_argument("--wait-manual", action="store_true")
    parser.add_argument("--timeout", type=int, default=120)
    args = parser.parse_args()

    ok, rc = login_account(
        args.acct,
        args.email,
        args.chrome,
        max_wait=args.timeout,
        headful=bool(args.headful),
        wait_manual=bool(args.wait_manual),
    )
    print(f"Result for {args.acct}: {'SUCCESS' if ok else 'FAILED'} (rc={rc})", flush=True)
    sys.exit(rc)
