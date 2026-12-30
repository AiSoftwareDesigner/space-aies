#!/usr/bin/env python3
"""Automated + HITL Google / Gemini Web Login Engine with MFA/2FA & Email OTP Support.

Reads account credentials from ui/email_directory (via bots/shared/cred_lookup)
and workspace/NOTION_ACCOUNTS_MATRIX.json, automates standard Google Sign-In steps
(email, password, RFC 6238 TOTP, recovery email, email OTP, consent), and when
--wait-manual is passed pauses cleanly on a visible :0 window for any human
verification (CAPTCHA / Cloudflare / QR / missing password) without bypassing gates.
"""
from __future__ import annotations

import base64
import contextlib
import hashlib
import hmac
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.abspath(os.path.join(DIR, "..", ".."))
SHARED_DIR = os.path.join(ROOT_DIR, "bots", "shared")
for _p in (DIR, SHARED_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

MATRIX_FILE = "/home/ubuntu/ai-group-chat/workspace/NOTION_ACCOUNTS_MATRIX.json"
SIGNIN_URL = "https://accounts.google.com/ServiceLogin?hl=zh-CN&continue=https%3A%2F%2Fgemini.google.com%2Fapp"
PROXY = os.environ.get("GEMINIWEB_PROXY", "http://127.0.0.1:7890")
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")

try:
    import cred_lookup  # type: ignore
except Exception:
    cred_lookup = None

try:
    import google_web_sso as gws  # type: ignore
except Exception:
    gws = None


def get_totp(secret: str) -> str:
    """Calculate RFC 6238 TOTP 6-digit code from Base32 secret without external deps."""
    if not secret:
        return ""
    secret = secret.replace(" ", "").upper()
    missing_padding = len(secret) % 8
    if missing_padding:
        secret += "=" * (8 - missing_padding)
    try:
        key = base64.b32decode(secret)
    except Exception as e:
        print(f"Error decoding secret: {e}")
        return ""
    counter = int(time.time() // 30)
    msg = struct.pack(">Q", counter)
    h = hmac.new(key, msg, hashlib.sha1).digest()
    offset = h[-1] & 0x0F
    code = (struct.unpack(">I", h[offset:offset + 4])[0] & 0x7FFFFFFF) % 1000000
    return f"{code:06d}"


def fetch_2fa_web(secret: str) -> str:
    """Fallback fetch from 2fa.fun if needed."""
    try:
        url = f"https://2fa.fun/api/2fa?secret={urllib.parse.quote(secret.strip())}"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read().decode())
            return data.get("data", {}).get("code") or data.get("code", "")
    except Exception:
        return ""


def load_matrix() -> dict:
    if os.path.exists(MATRIX_FILE):
        with open(MATRIX_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {}


def profile_dir(acct: str) -> str:
    return os.path.join(DIR, "profiles", acct)


def _visible(page: Any, selector: str, timeout_ms: int = 1000) -> Any:
    try:
        loc = page.locator(selector).first
        loc.wait_for(state="visible", timeout=timeout_ms)
        return loc
    except Exception:
        return None


def _body(page: Any) -> str:
    try:
        return page.inner_text("body") or ""
    except Exception:
        return ""


def _netloc(url: str) -> str:
    return urllib.parse.urlparse(url or "").netloc


def _at_gemini(page: Any) -> bool:
    return _netloc(getattr(page, "url", "") or "") == "gemini.google.com"


def _detected_gemini_email(page: Any) -> str:
    try:
        txt = page.evaluate(
            """() => [...document.querySelectorAll('[aria-label*="@"], img[alt*="@"]')]
            .map(e => (e.getAttribute('aria-label') || '') + ' ' + (e.getAttribute('alt') || '')).join(' ')"""
        )
    except Exception:
        return ""
    m = EMAIL_RE.search(txt or "")
    return m.group(0).lower() if m else ""


def _canonical(e: str) -> str:
    if cred_lookup is not None and hasattr(cred_lookup, "canonical_email"):
        return cred_lookup.canonical_email(e)[0]
    e = str(e or "").strip().lower()
    if "@" not in e:
        return e
    loc, dom = e.split("@", 1)
    if dom in ("gmail.com", "googlemail.com"):
        return f"{loc.split('+', 1)[0].replace('.', '')}@gmail.com"
    return e


def _is_gemini_signed_in(ctx: Any, page: Any, expected_email: str = "") -> tuple[bool, str]:
    if not _at_gemini(page):
        return False, ""
    body0 = _body(page).lower()
    signed_out_markers = ("sign in", "登录", "sign-in", "get started", "开始使用", "use gemini", "登录即可保存")
    has_signin_cta = bool(
        _visible(page, 'a[href*="ServiceLogin"], a[href*="accounts.google.com"], button:has-text("Sign in"), button:has-text("登录")', 1000)
    )
    has_composer = bool(_visible(page, 'rich-textarea div.ql-editor[contenteditable="true"], div.ql-editor[contenteditable="true"], div[contenteditable="true"]', 2500))
    if not has_composer or has_signin_cta:
        return False, ""
    try:
        cks = ctx.cookies(["https://www.google.com", "https://accounts.google.com", "https://gemini.google.com"])
    except Exception:
        cks = []
    has_sid = any(c.get("name") in ("SID", "SAPISID", "__Secure-1PSID", "__Secure-3PSID") for c in cks)
    if not has_sid:
        return False, ""
    det_email = _detected_gemini_email(page)
    if not det_email and any(m in body0 for m in signed_out_markers):
        return False, ""
    if expected_email and det_email and _canonical(expected_email) != _canonical(det_email):
        return False, det_email
    return True, det_email


def save_login_success(acct: str, email: str, *, ctx: Any = None, update_vault: bool = True) -> None:
    """Save email, authuser=0, mode file, and propagate v10 Google SSO to Master Vault."""
    prof_root = os.path.join(DIR, "profiles")
    os.makedirs(prof_root, mode=0o700, exist_ok=True)
    clean_em = (email or "").strip()
    if clean_em:
        with open(os.path.join(prof_root, f"{acct}.email"), "w", encoding="utf-8") as f:
            f.write(clean_em + "\n")
    with open(os.path.join(prof_root, f"{acct}.authuser"), "w", encoding="utf-8") as f:
        f.write("0\n")
    chrome_marker = os.path.join(prof_root, f"{acct}.chrome")
    if os.path.exists(chrome_marker):
        try:
            os.remove(chrome_marker)
        except OSError:
            pass
    with open(os.path.join(prof_root, f"{acct}.mode"), "w", encoding="utf-8") as f:
        f.write("xvfb\n")
    if update_vault and clean_em and "@" in clean_em and gws is not None and getattr(gws, "gsv", None) is not None:
        try:
            live_cookies = ctx.cookies() if ctx is not None else None
            gws.gsv.record_google_sso_success(
                Path(ROOT_DIR),
                clean_em,
                source_pool="gemini-web",
                source_profile_dir=Path(profile_dir(acct)),
                cookies=live_cookies,
                verified_ok=True,
                propagate=True,
                flush_sqlite=False,
            )
        except Exception as exc:
            print(f"[{acct}] Master Vault 同步告警: {exc}", flush=True)
    print(f"[{acct}] 凭证与工作模式已固化: email={email or '-'} (authuser=0, mode=xvfb)", flush=True)


def _get_playwright_sync():
    try:
        from patchright.sync_api import sync_playwright  # type: ignore
        return sync_playwright, "patchright"
    except Exception:
        from playwright.sync_api import sync_playwright  # type: ignore
        return sync_playwright, "playwright"


def _wait_manual_loop(ctx: Any, page: Any, acct: str, expected_email: str, max_wait: int, *, creds: dict[str, Any] | None = None) -> tuple[bool, str]:
    eff_wait = (gws.effective_manual_wait_sec(max_wait, 180) if (gws is not None and hasattr(gws, "effective_manual_wait_sec")) else (7200 if int(max_wait or 0) <= 0 else max(60, int(max_wait))))
    deadline = time.time() + eff_wait
    seen = 0
    poll_creds = creds or {"email": expected_email, "raw_email": expected_email}
    while time.time() < deadline:
        try:
            open_pages = [p for p in ctx.pages if not p.is_closed()]
        except Exception:
            break
        if not open_pages:
            break
        gem_page = next((p for p in open_pages if _at_gemini(p)), open_pages[-1])
        if gws is not None and hasattr(gws, "poll_handoff_cmd_file"):
            c_res = gws.poll_handoff_cmd_file(
                gem_page,
                poll_creds,
                {},
                target_ready_fn=lambda p: _is_gemini_signed_in(ctx, p, expected_email=expected_email)[0],
            )
            if c_res and c_res.get("completed"):
                ok_c, det_c = _is_gemini_signed_in(ctx, gem_page, expected_email=expected_email)
                if ok_c:
                    return True, det_c or expected_email
        ok, det_email = _is_gemini_signed_in(ctx, gem_page, expected_email=expected_email)
        if ok and det_email:
            seen += 1
            if seen >= 2:
                return True, det_email
        else:
            seen = 0
        time.sleep(2.0)
    return False, ""


def login_google_rc(
    acct: str,
    creds: dict[str, Any],
    *,
    headful: bool = False,
    wait_manual: bool = False,
    timeout: int = 120,
) -> tuple[bool, int]:
    """Automated + HITL Google sign-in -> persist session into profiles/<acct>.

    Returns (ok, exit_code): 0=ok, 1=failed/timeout, 2=QR/phone prompt, 4=captcha/cloudflare paused.
    """
    email = str(creds.get("raw_email") or creds.get("email") or "").strip()
    password = str(creds.get("password") or creds.get("password_alt") or "").strip()
    pw_alt = str(creds.get("password_alt") or "").strip()
    recovery_email = str(creds.get("recovery_email") or "").strip()
    totp_secret = str(creds.get("2fa_secret") or creds.get("totp_secret") or creds.get("2fa_key") or "").strip()
    totp_old = str(creds.get("totp_secret_old") or "").strip()

    if not email and not wait_manual:
        print(f"[{acct}] 缺少邮箱凭据，无法自动登录。", flush=True)
        return False, 1
    _has_vault_sso = False
    if gws is not None and email and getattr(gws, "gsv", None) is not None:
        try:
            _vck, _ = gws.gsv.load_master_vault_cookies(Path(ROOT_DIR), email)
            _has_vault_sso = bool(_vck and gws.gsv.summarize_google_cookies(_vck).get("valid_auth"))
        except Exception:
            _has_vault_sso = False
    if not password and not wait_manual and not _has_vault_sso:
        print(f"[{acct}] 缺少密码凭据，无法自动登录；请切「桌面交互」模式或补充密码 (needs_human_verification: missing_password)", flush=True)
        return False, 1

    prof_dir = Path(profile_dir(acct))
    prof_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    os.makedirs(os.path.join(DIR, "state"), exist_ok=True)
    print(f"[{acct}] 开始{'桌面交互' if wait_manual else '自动化'}登录流程: 目标账号={email or '(未指定邮箱)'}", flush=True)

    if gws is not None:
        env, headless, xvfb = gws.launch_xvfb_or_env(acct, headful=headful)
    else:
        env = dict(os.environ)
        xvfb = None
        headless = False
        env.setdefault("DISPLAY", ":0")

    active_proxy = PROXY
    gsv_mod = getattr(gws, "gsv", None) if gws is not None else None
    lease_cm = (
        gsv_mod.google_session_lease(Path(ROOT_DIR), email, holder=f"oauth:gemini-web:{acct}", timeout_sec=90.0)
        if (gsv_mod is not None and email and "@" in email)
        else contextlib.nullcontext({"acquired": False})
    )

    shot_prefix = os.path.join(DIR, "state", f"login_{acct}")
    sync_pw, drv_name = _get_playwright_sync()
    chrome = os.environ.get("GEMINIWEB_CHROME_BIN") or shutil.which("google-chrome")
    ctx = None
    try:
        with lease_cm, sync_pw() as pw:
            vault_seed_cookies: list[dict[str, Any]] = []
            if gws is not None:
                gws.clean_chrome_locks(prof_dir)
                gws.quarantine_sync_data(prof_dir)
                ep = (os.environ.get("GEMINIWEB_PROXY") or "").strip()
                if not ep or ep.rstrip("/") == "http://127.0.0.1:7890":
                    active_proxy = gws.resolve_proxy_for_pool_account(
                        Path(ROOT_DIR), "gemini-web", acct, fallback_proxy=PROXY, email_hint=email
                    )
                vault_seed_cookies = gws.prepare_v10_profile_cookies(
                    Path(ROOT_DIR), "gemini-web", acct, prof_dir, email_hint=email, proxy_url=active_proxy, for_oauth_login=True
                )
            kw: dict[str, Any] = dict(
                user_data_dir=str(prof_dir),
                headless=headless,
                env=env,
                proxy={"server": active_proxy, "bypass": "127.0.0.1,localhost"},
                locale="zh-CN",
                viewport={"width": 1280, "height": 860},
                args=[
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
                    "--enable-unsafe-swiftshader",
                    "--disable-features=BoundSessionCredentials",
                ],
                ignore_default_args=["--enable-automation"],
                timeout=60000,
            )
            if chrome:
                kw["executable_path"] = chrome
            ctx = pw.chromium.launch_persistent_context(**kw)
            if vault_seed_cookies:
                try:
                    ctx.add_cookies(vault_seed_cookies)
                    print(f"[{acct}] 已从 Single-Writer Vault 检出并注入 {len(vault_seed_cookies)} 条最新 Google SSO Cookie", flush=True)
                except Exception:
                    pass
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            try:
                page.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined}); window.chrome = window.chrome || { runtime: {} };")
            except Exception:
                pass

            # 0a. Warm Gmail FIRST under Single-Writer lease & immediately check in rotated 1PSIDTS
            gmail_session_dead = False
            if gws is not None and hasattr(gws, "warm_sealed_gmail_in_context"):
                wres = gws.warm_sealed_gmail_in_context(
                    Path(ROOT_DIR), ctx, page, email, pool="gemini-web", acct=acct
                )
                gmail_session_dead = bool(wres.get("signed_out"))

            # 0b. Pre-check existing Gemini login
            try:
                page.goto("https://gemini.google.com/app", wait_until="domcontentloaded", timeout=45000)
            except Exception:
                pass
            time.sleep(3.5)
            already_ok, det_email = _is_gemini_signed_in(ctx, page, expected_email=email)
            if already_ok and (not gmail_session_dead or bool(det_email)):
                print(f"[{acct}] 该 profile 已登录目标账号 Gemini ({det_email or email})，无需重登。", flush=True)
                save_login_success(acct, det_email or email, ctx=ctx, update_vault=bool(det_email and not gmail_session_dead))
                return True, 0
            print(f"[{acct}] 预检未确认已登录目标账号 ({det_email or 'signed_out'})，进入 Google 登录页 (driver={drv_name})…", flush=True)

            start_url = (
                f"https://accounts.google.com/AccountChooser?Email={urllib.parse.quote(email)}&continue=https%3A%2F%2Fgemini.google.com%2Fapp"
                if email else SIGNIN_URL
            )
            try:
                page.goto(start_url, wait_until="domcontentloaded", timeout=60000)
            except Exception as e:
                print(f"[{acct}] 导航未完全结束（{type(e).__name__}），继续检查页面状态", flush=True)

            if not password and wait_manual:
                disp_m = str(env.get("DISPLAY") or ":0").strip() or ":0"
                tgt_m = str(os.environ.get("AIGROUPCHAT_HANDOFF_TARGET") or ("recovery" if disp_m == ":98" else "display0"))
                print(f"[{acct}] [HANDOFF_REQUIRED] target={tgt_m} display={disp_m} reason=未配置密码，请在下方画面输入密码完成登录", flush=True)
                print(f"[{acct}] 未录入账号密码，已在远程桌面 ({disp_m}) 打开可见 Chrome，请在「实时交互桌面」完成 Google 登录…", flush=True)
                ok_m, det_m = _wait_manual_loop(ctx, page, acct, email, (0 if (wait_manual and timeout <= 0) else max(timeout, 300)), creds={raw_email: email, email: email, password: password, password_alt: pw_alt, totp_secret: totp_secret, totp_secret_old: totp_old, recovery_email: recovery_email})
                if ok_m:
                    save_login_success(acct, det_m or email, ctx=ctx)
                    return True, 0
                try:
                    page.screenshot(path=shot_prefix + "_manual_timeout.png")
                except Exception:
                    pass
                print(f"[{acct}] 桌面交互登录超时或窗口已关闭。", flush=True)
                return False, 1

            # 1. Automated Google SSO state machine + human-challenge pause/auto-resume loop
            if gws is not None:
                started_ts = time.time()
                _creds_gem = {
                    "raw_email": email,
                    "email": email,
                    "password": password,
                    "password_alt": pw_alt,
                    "totp_secret": totp_secret,
                    "totp_secret_old": totp_old,
                    "recovery_email": recovery_email,
                }
                sso_ok, sso_rc, sso_detail = gws.run_google_oauth_with_handoff(
                    page,
                    acct,
                    _creds_gem,
                    root=Path(ROOT_DIR),
                    timeout_sec=(0 if (wait_manual and timeout <= 0) else max(timeout, 240)),
                    wait_manual=wait_manual,
                    is_target_ready=lambda p: _is_gemini_signed_in(ctx, p, expected_email=email)[0],
                    started_ts=started_ts,
                    disp=str(env.get("DISPLAY") or ":0"),
                )
                if sso_ok:
                    gem_p = next((p for p in ctx.pages if _at_gemini(p)), page)
                    _, det_fin = _is_gemini_signed_in(ctx, gem_p, expected_email=email)
                    save_login_success(acct, det_fin or email, ctx=ctx)
                    return True, 0
                try:
                    page.screenshot(path=shot_prefix + f"_rc{sso_rc}.png")
                except Exception:
                    pass
                return False, sso_rc or 1

            print(f"[{acct}] 缺少 shared/google_web_sso 模块。", flush=True)
            return False, 1
    except Exception as e:
        if "TargetClosedError" in type(e).__name__ or "has been closed" in str(e):
            print(f"[{acct}] 浏览器窗口已关闭（会话未完成）", flush=True)
            return False, 3
        print(f"[{acct}] 登录异常: {type(e).__name__}: {e}", flush=True)
        return False, 1
    finally:
        if ctx and email and "@" in email and gsv_mod is not None and not locals().get("gmail_session_dead", False):
            try:
                gsv_mod.checkin_rotated_google_cookies(
                    Path(ROOT_DIR),
                    email,
                    ctx.cookies() or [],
                    source="pool:gemini-web:auto_login",
                    profile_dir=prof_dir,
                    verified_inbox=False,
                )
            except Exception:
                pass
        try:
            if ctx:
                ctx.close()
        except Exception:
            pass
        if gws is not None:
            gws.stop_xvfb(xvfb)


def login_google(acct: str, creds: dict, headful: bool = False, timeout: int = 90) -> bool:
    ok, _ = login_google_rc(acct, creds, headful=headful, wait_manual=headful, timeout=timeout)
    return ok


def main() -> None:
    import argparse
    parser = argparse.ArgumentParser(description="Google / Gemini Web Automated + HITL Login")
    parser.add_argument("cmd", choices=["login", "sync", "totp", "status"])
    parser.add_argument("acct", nargs="?", help="Account name, e.g. acct12")
    parser.add_argument("--headful", action="store_true", help="Launch headful browser")
    parser.add_argument("--wait-manual", action="store_true", help="Keep window open for human verification")
    parser.add_argument("--secret", help="Base32 secret for TOTP")
    parser.add_argument("--email", default="", help="Override/explicit email address")
    parser.add_argument("--timeout", type=int, default=150, help="Login timeout in seconds")
    args = parser.parse_args()

    if args.cmd == "totp":
        sec = args.secret or (args.acct if args.acct else "")
        print(f"TOTP Code: {get_totp(sec)}")
        return

    matrix = load_matrix()

    if args.cmd == "status":
        print(f"矩阵在册账号数: {len(matrix)}")
        for k, v in matrix.items():
            print(f"  {k}: {v.get('email')} (Has 2FA: {bool(v.get('2fa_key'))})")
        return

    if args.cmd == "login":
        if not args.acct:
            sys.exit("请指定要登录的账号，例如 acct12")
        creds = dict(matrix.get(args.acct) or {})
        if cred_lookup is not None:
            try:
                uc = cred_lookup.load_credentials_for_account(Path(ROOT_DIR), pool="gemini-web", acct=args.acct, email=args.email)
                for k in ("email", "raw_email", "password", "password_alt", "recovery_email", "totp_secret", "totp_secret_old"):
                    if uc.get(k) and not creds.get(k):
                        creds[k] = uc[k]
                if uc.get("totp_secret") and not (creds.get("2fa_secret") or creds.get("2fa_key")):
                    creds["2fa_secret"] = uc["totp_secret"]
            except Exception:
                pass
        if args.email and not (creds.get("raw_email") or creds.get("email")):
            creds["raw_email"] = args.email
            creds["email"] = args.email

        wait_manual = bool(args.wait_manual or args.headful)
        _has_vault_main = False
        _em_chk = str((creds or {}).get("raw_email") or (creds or {}).get("email") or args.email or "").strip()
        if gws is not None and _em_chk and getattr(gws, "gsv", None) is not None:
            try:
                _vck2, _ = gws.gsv.load_master_vault_cookies(Path(ROOT_DIR), _em_chk)
                _has_vault_main = bool(_vck2 and gws.gsv.summarize_google_cookies(_vck2).get("valid_auth"))
            except Exception:
                _has_vault_main = False
        if not wait_manual and (not creds or not (creds.get("raw_email") or creds.get("email")) or (not (creds.get("password") or creds.get("password_alt")) and not _has_vault_main)):
            print(f"[{args.acct}] 在矩阵或 UI 凭据库中未找到完整账号密码配置（needs_human_verification: missing_password；请点「切桌面交互并打开远程桌面」或「本机 Chrome」）", flush=True)
            sys.exit(1)

        ok, rc = login_google_rc(
            args.acct,
            creds,
            headful=args.headful,
            wait_manual=wait_manual,
            timeout=(max(args.timeout, 300) if wait_manual else args.timeout),
        )
        if ok:
            print(f"✔ {args.acct} 登录成功，正在进行探活回读校验...", flush=True)
            subprocess.run([sys.executable, os.path.join(DIR, "accounts.py"), "reset", args.acct], check=False)
            chk = subprocess.run([sys.executable, os.path.join(DIR, "accounts.py"), "check", args.acct], check=False)
            if cred_lookup is not None:
                try:
                    cred_lookup.clear_web_bridge_cooldown(Path(ROOT_DIR), "gemini-web", args.acct)
                except Exception:
                    pass
            sys.exit(0 if chk.returncode == 0 else chk.returncode)
        else:
            print(f"✖ {args.acct} 登录未完成 (rc={rc})，请查看日志或截图。", flush=True)
            sys.exit(rc or 1)

    if args.cmd == "sync":
        print("== 全池对齐检查与自动登录 ==")
        for k, v in matrix.items():
            if not v.get("password"):
                continue
            email_f = os.path.join(DIR, "profiles", f"{k}.email")
            if os.path.exists(email_f):
                print(f"[{k}] 凭证已存在，跳过。")
                continue
            print(f"[{k}] 正在执行自动化登录...")
            ok = login_google(k, v, headful=args.headful)
            if ok:
                subprocess.run([sys.executable, os.path.join(DIR, "accounts.py"), "reset", k], check=False)
                subprocess.run([sys.executable, os.path.join(DIR, "accounts.py"), "check", k], check=False)


if __name__ == "__main__":
    main()
