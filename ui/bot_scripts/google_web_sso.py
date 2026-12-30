#!/usr/bin/env python3
"""Shared Chrome/Playwright Google SSO + challenge classifier helpers for bots/*.

Never logs plaintext passwords, TOTP seeds, or tokens.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path
from typing import Any

from cred_lookup import canonical_email, compute_totp

QR_MARKERS = (
    "扫描二维码", "扫码", "二维码", "qr code", "scan the qr",
    "g.co/verify", "send this message without editing", "244444",
    "在手机上打开 google", "open the google app", "tap yes on your phone",
    "check your phone", "use your phone to", "手机上点按", "手机上打开",
    "google prompt", "i'll use my phone", "用手机确认",
)
CAPTCHA_MARKERS = (
    "verify you are human", "just a moment", "请完成人机验证", "确认您是真人",
    "i'm not a robot", "我不是机器人", "unusual traffic", "异常流量", "recaptcha",
    "turnstile", "cloudflare",
)
EMAIL_OTP_MARKERS = (
    "check your inbox", "check your email", "sent a code", "verification code to",
    "one-time code", "发送至", "收件箱", "验证您的邮箱", "enter the code", "输入验证码",
)
PHONE_MARKERS = (
    "phone number", "get a verification code at", "手机号", "电话号码", "sms", "text message",
)
VERIFY_URL_RE = re.compile(r"(https?://g\.co/verify/[A-Za-z0-9_-]+|g\.co/verify/[A-Za-z0-9_-]+)", re.I)


def visible_locator(page: Any, selector: str, timeout_ms: int = 1200) -> Any:
    try:
        loc = page.locator(selector).first
        loc.wait_for(state="visible", timeout=timeout_ms)
        return loc
    except Exception:
        return None


def safe_body_text(page: Any) -> str:
    try:
        return str(page.inner_text("body", timeout=3000) or "")
    except Exception:
        return ""


def clean_chrome_locks(profile_dir: Path) -> None:
    for fn in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
        p = profile_dir / fn
        if p.is_symlink() or p.exists():
            try:
                p.unlink()
            except OSError:
                pass


def quarantine_sync_data(profile_dir: Path) -> None:
    """Quarantine corrupted Default/Sync Data LevelDB that causes Chrome 145 SIGTRAP."""
    sd = profile_dir / "Default" / "Sync Data"
    if not sd.exists():
        return
    dst = profile_dir / "Default" / "Sync Data.bak-sigtrap"
    try:
        if dst.exists():
            shutil.rmtree(dst, ignore_errors=True)
        shutil.move(str(sd), str(dst))
    except Exception:
        pass


def prune_chrome_profile_bloat(profile_dir: Path) -> int:
    """Remove non-auth telemetry/shader/metric caches that bloat Chrome launch time without touching Cookies or Local Storage."""
    removed = 0
    if not profile_dir.is_dir():
        return 0
    for rel in (
        "BrowserMetrics",
        "ShaderCache",
        "GrShaderCache",
        "GraphiteDawnCache",
        "Crashpad/reports",
        "Default/Code Cache",
        "Default/GPUCache",
        "Default/Sessions",
    ):
        target = profile_dir / rel
        if target.is_dir():
            try:
                shutil.rmtree(target, ignore_errors=True)
                removed += 1
            except Exception:
                pass
    for pma in profile_dir.glob("*.pma"):
        try:
            pma.unlink()
            removed += 1
        except Exception:
            pass
    return removed


def launch_xvfb_or_env(acct: str, headful: bool) -> tuple[dict[str, str], bool, subprocess.Popen[bytes] | None]:
    env = dict(os.environ)
    env["NO_PROXY"] = "127.0.0.1,localhost"
    env["no_proxy"] = "127.0.0.1,localhost"
    uid = os.getuid()
    if not env.get("XDG_RUNTIME_DIR") and os.path.isdir(f"/run/user/{uid}"):
        env["XDG_RUNTIME_DIR"] = f"/run/user/{uid}"
    if not env.get("DBUS_SESSION_BUS_ADDRESS") and os.path.exists(f"/run/user/{uid}/bus"):
        env["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path=/run/user/{uid}/bus"
    if headful:
        env.setdefault("DISPLAY", ":0")
        xauth = Path.home() / ".Xauthority"
        if xauth.is_file():
            env.setdefault("XAUTHORITY", str(xauth))
        return env, False, None

    base = 150 + (sum(map(ord, acct)) % 50)
    for off in range(10):
        num = base + off
        disp = f":{num}"
        sock_path = Path(f"/tmp/.X11-unix/X{num}")
        lock_path = Path(f"/tmp/.X{num}-lock")
        if lock_path.exists():
            try:
                pid_s = lock_path.read_text(encoding="utf-8", errors="ignore").strip()
                if pid_s.isdigit() and not Path(f"/proc/{pid_s}").exists():
                    lock_path.unlink(missing_ok=True)
                    sock_path.unlink(missing_ok=True)
            except Exception:
                pass
        try:
            proc = subprocess.Popen(
                ["Xvfb", disp, "-screen", "0", "1366x900x24", "-nolisten", "tcp"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            for _ in range(20):
                if proc.poll() is not None:
                    break
                if sock_path.exists():
                    env["DISPLAY"] = disp
                    env.pop("XAUTHORITY", None)
                    return env, False, proc
                time.sleep(0.15)
            if proc.poll() is None:
                proc.terminate()
        except Exception:
            pass
    return env, True, None


def stop_xvfb(proc: subprocess.Popen[bytes] | None) -> None:
    if proc is None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=3)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def build_chrome_context(
    pw: Any,
    profile_dir: Path,
    *,
    headless: bool,
    env: dict[str, str],
    proxy_url: str,
    locale: str = "zh-CN",
    timeout_ms: int = 90000,
    block_weixin_localhost: bool = True,
    extra_args: list[str] | None = None,
) -> Any:
    clean_chrome_locks(profile_dir)
    quarantine_sync_data(profile_dir)
    prune_chrome_profile_bloat(profile_dir)
    profile_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    chrome_bin = (
        os.environ.get("CHROME_BIN")
        or shutil.which("google-chrome")
        or shutil.which("chromium")
        or shutil.which("chromium-browser")
    )
    args = [
        "--disable-blink-features=AutomationControlled",
        "--disable-features=BoundSessionCredentials",
        "--no-first-run",
        "--no-default-browser-check",
        "--hide-crash-restore-bubble",
        "--no-sandbox",
        "--disable-setuid-sandbox",
        "--disable-dev-shm-usage",
        "--disable-gpu",
        "--enable-unsafe-swiftshader",
        "--disable-background-networking",
        "--disable-component-update",
        "--disable-sync",
        "--disable-domain-reliability",
        "--disable-breakpad",
        "--log-level=3",
    ]
    if block_weixin_localhost:
        args.append("--host-resolver-rules=MAP localhost.weixin.qq.com ~NOTFOUND")
    for a in (extra_args or ()):
        if a and a not in args:
            args.append(a)
    kw: dict[str, Any] = {
        "user_data_dir": str(profile_dir),
        "headless": headless,
        "env": env,
        "proxy": {"server": proxy_url, "bypass": "127.0.0.1,localhost"} if proxy_url else None,
        "locale": locale,
        "viewport": {"width": 1280, "height": 860},
        "args": args,
        "ignore_default_args": ["--enable-automation"],
        "timeout": max(30000, int(timeout_ms)),
    }
    if kw["proxy"] is None:
        del kw["proxy"]
    if chrome_bin:
        kw["executable_path"] = chrome_bin
    try:
        ctx = pw.chromium.launch_persistent_context(**kw)
    except Exception as exc:
        msg = str(exc)
        if "Timeout" in msg or "Target" in msg or "closed" in msg:
            clean_chrome_locks(profile_dir)
            quarantine_sync_data(profile_dir)
            prune_chrome_profile_bloat(profile_dir)
            time.sleep(1.0)
            ctx = pw.chromium.launch_persistent_context(**kw)
        else:
            raise
    try:
        ctx.add_init_script(
            "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
            "window.chrome = window.chrome || { runtime: {} };"
        )
    except Exception:
        pass
    return ctx


def fetch_email_otp(
    root: Path,
    email: str,
    *,
    since_ts: float,
    timeout_sec: int = 75,
    keyword: str = "",
    exclude: set[str] | None = None,
) -> str:
    """Best-effort email OTP polling via ui/email_directory (IMAP / Graph / Webmail)."""
    ui_dir = root / "ui"
    if not ui_dir.is_dir():
        return ""
    if str(ui_dir) not in sys.path:
        sys.path.insert(0, str(ui_dir))
    try:
        import email_directory as ed  # type: ignore
    except Exception:
        return ""

    if hasattr(ed, "poll_email_code") or hasattr(ed, "fetch_email_verification_code"):
        try:
            fn = getattr(ed, "poll_email_code", None) or getattr(ed, "fetch_email_verification_code", None)
            res = fn(root, email, since_ts=since_ts, timeout_sec=timeout_sec)
            if isinstance(res, dict):
                return str(res.get("code") or res.get("otp") or "").strip()
            return str(res or "").strip()
        except Exception:
            pass

    if not hasattr(ed, "_resolve_email_record") or not hasattr(ed, "_execute_email_code_fetch"):
        return ""

    deadline = time.time() + max(10, int(timeout_sec))
    excl = set(exclude or ())
    while time.time() < deadline:
        try:
            canon, rec, env_meta = ed._resolve_email_record(root, email)
            res = ed._execute_email_code_fetch(
                root,
                canon,
                rec,
                env_meta,
                method="auto",
                keyword=keyword,
                exclude=excl,
            )
            code = str((res or {}).get("latest_code") or "").strip()
            if not code and (res or {}).get("codes"):
                code = str(res["codes"][0].get("code") or "").strip()
            if code and code not in excl:
                return code
        except Exception:
            pass
        if time.time() + 6.0 >= deadline:
            break
        time.sleep(5.0)
    return ""


def step_google_oauth(
    page: Any,
    acct: str,
    creds: dict[str, Any],
    *,
    root: Path,
    timeout_sec: int = 120,
    is_target_ready: Any,
    started_ts: float | None = None,
    pause_on_challenge: bool = False,
) -> tuple[bool, int, str]:
    """Drive Google Accounts Sign-In state machine until `is_target_ready(page)` returns True.

    Returns (ok, exit_code, detail).
    Exit codes: 0=ok, 1=failed/timeout, 2=QR/phone challenge, 4=captcha/turnstile paused.
    """
    email = str(creds.get("raw_email") or creds.get("email") or "").strip()
    password = str(creds.get("password") or creds.get("password_alt") or "").strip()
    pw_alt = str(creds.get("password_alt") or "").strip()
    totp_sec = str(creds.get("totp_secret") or "").strip()
    totp_old = str(creds.get("totp_secret_old") or "").strip()
    recovery = str(creds.get("recovery_email") or "").strip()

    email_filled = False
    pwd_attempts = 0
    totp_attempts = 0
    rec_filled = False
    otp_filled = False
    sent_ts = started_ts or time.time()

    deadline = time.time() + max(30, timeout_sec)
    while time.time() < deadline:
        if is_target_ready(page):
            return True, 0, "ready"

        url = str(page.url or "")
        low_url = url.lower()
        body = safe_body_text(page)
        try:
            title_low = str(page.title() or "").lower()
        except Exception:
            title_low = ""
        low = body.lower()

        m_qr = VERIFY_URL_RE.search(body)
        if m_qr or any(m in low for m in QR_MARKERS):
            vurl = m_qr.group(1) if m_qr else ""
            if vurl and not vurl.startswith("http"):
                vurl = f"https://{vurl}"
            msg = f"google_qr_verify {vurl}".strip()
            print(f"[{acct}] {msg}", flush=True)
            return False, 2, msg

        cf_iframe = False
        try:
            loc_cf = page.locator('iframe[src*="challenges.cloudflare.com"], iframe[src*="hcaptcha.com"]').first
            cf_iframe = bool(loc_cf.count() > 0 and loc_cf.is_visible(timeout=200))
        except Exception:
            cf_iframe = False

        if (
            cf_iframe
            or "/cdn-cgi/challenge" in low_url
            or any(m in low for m in CAPTCHA_MARKERS)
            or any(m in title_low for m in CAPTCHA_MARKERS)
        ):
            msg = f"needs_human_verification: challenge detected at {url[:90]}"
            print(f"[{acct}] {msg}", flush=True)
            if pause_on_challenge:
                return False, 4, msg
            # Give desktop / solver a brief moment before failing if headless
            page.wait_for_timeout(2000)

        # Choose existing account tile on accounts.google.com
        if "accounts.google.com" in low_url:
            if email:
                canon_target, _ = canonical_email(email)
                tile = page.locator(f'[data-identifier="{email}"], [data-email="{email}"], [data-identifier="{canon_target}"]')
                if tile.count() > 0:
                    try:
                        tile.first.click(timeout=2500)
                        page.wait_for_timeout(1200)
                        continue
                    except Exception:
                        pass

            # Identifier (email)
            em_inp = visible_locator(page, 'input[type="email"], input#identifierId', 800)
            if em_inp is not None:
                if not email:
                    return False, 1, "missing_email"
                if not email_filled:
                    print(f"[{acct}] filling Google email...", flush=True)
                    em_inp.fill(email)
                    email_filled = True
                    nxt = visible_locator(page, '#identifierNext button, #identifierNext', 1500)
                    if nxt is not None:
                        nxt.click()
                    else:
                        page.keyboard.press("Enter")
                    page.wait_for_timeout(1800)
                    continue

            # Password
            pw_inp = visible_locator(page, 'input[type="password"], input[name="Passwd"]', 800)
            if pw_inp is not None:
                use_pw = pw_alt if (pwd_attempts == 1 and pw_alt) else password
                if not use_pw:
                    return False, 1, "missing_password"
                max_pw_attempts = 2 if (pw_alt and pw_alt != password) else 1
                if pwd_attempts < max_pw_attempts:
                    print(f"[{acct}] filling Google password...", flush=True)
                    pw_inp.fill(use_pw)
                    pwd_attempts += 1
                    nxt = visible_locator(page, '#passwordNext button, #passwordNext', 1500)
                    if nxt is not None:
                        nxt.click()
                    else:
                        page.keyboard.press("Enter")
                    page.wait_for_timeout(2000)
                    continue

            # Challenge selection -> prefer Authenticator (TOTP) or Recovery Email
            if "challenge/selection" in low_url:
                if totp_sec:
                    btn = page.locator('[data-challengetype="6"], [data-challengeindex] :text-matches("Authenticator|身份验证器", "i")')
                    if btn.count() > 0:
                        btn.first.click()
                        page.wait_for_timeout(1500)
                        continue
                if recovery:
                    btn = page.locator('[data-challengetype="12"], :text-matches("辅助邮箱|recovery email", "i")')
                    if btn.count() > 0:
                        btn.first.click()
                        page.wait_for_timeout(1500)
                        continue

            # TOTP input
            totp_in = visible_locator(page, 'input#totpPin, input[name="totpPin"], input[type="tel"]', 600)
            if totp_in is not None and not any(m in low for m in PHONE_MARKERS):
                use_totp = totp_old if (totp_attempts == 1 and totp_old) else totp_sec
                max_totp_attempts = 2 if (totp_old and totp_old != totp_sec) else 1
                if use_totp and totp_attempts < max_totp_attempts:
                    code = compute_totp(use_totp)
                    if code:
                        print(f"[{acct}] filling 6-digit TOTP code...", flush=True)
                        totp_in.fill(code)
                        totp_attempts += 1
                        nxt = visible_locator(page, '#totpNext button, #totpNext, button:has-text("Next"), button:has-text("下一步")', 1500)
                        if nxt is not None:
                            nxt.click()
                        else:
                            page.keyboard.press("Enter")
                        page.wait_for_timeout(2200)
                        continue

            # Recovery email confirmation
            rec_in = visible_locator(page, 'input#knowledge-preregistered-email-response, input[name="knowledgePreregisteredEmailResponse"]', 600)
            if rec_in is not None and recovery and not rec_filled:
                print(f"[{acct}] confirming recovery email...", flush=True)
                rec_in.fill(recovery)
                rec_filled = True
                page.keyboard.press("Enter")
                page.wait_for_timeout(2000)
                continue

            # Email OTP fallback
            if not otp_filled and any(m in low for m in EMAIL_OTP_MARKERS):
                otp_in = visible_locator(page, 'input[name="code"], input[autocomplete="one-time-code"], input[type="text"]', 600)
                if otp_in is not None:
                    code = fetch_email_otp(root, email, since_ts=sent_ts, timeout_sec=45)
                    if code:
                        print(f"[{acct}] filling fetched email OTP code...", flush=True)
                        otp_in.fill(code)
                        otp_filled = True
                        page.keyboard.press("Enter")
                        page.wait_for_timeout(2000)
                        continue

            # Try another way if stuck on phone prompt without TOTP already tried
            if any(m in low for m in PHONE_MARKERS) and totp_sec and totp_attempts == 0:
                alt = visible_locator(page, 'button:has-text("Try another way"), button:has-text("试试其他方式")', 800)
                if alt is not None:
                    alt.click()
                    page.wait_for_timeout(1500)
                    continue

            # Consent / Continue / Confirm prompts
            for pat in ("Continue", "Allow", "Confirm", "Accept", "I understand", "继续", "允许", "确认", "我了解", "跳过", "Not now", "暂不"):
                btn = page.locator(f'button:has-text("{pat}")').first
                try:
                    if btn.is_visible(timeout=200):
                        btn.click()
                        page.wait_for_timeout(1200)
                        break
                except Exception:
                    pass

        page.wait_for_timeout(1200)

    return False, 1, "timeout"
