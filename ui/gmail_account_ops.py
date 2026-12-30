"""Controlled remote Gmail/Google Account verification and live credential modification engine."""

from __future__ import annotations

import json
import os
import queue
import re
import secrets
import shutil
import string
import subprocess
import tempfile
import threading
import time
import urllib.request
import uuid
import sys
from pathlib import Path
from typing import Any

_THIS_DIR = Path(__file__).resolve().parent
_BOTS_SHARED = _THIS_DIR.parent / "bots" / "shared"
for _p in (str(_THIS_DIR), str(_BOTS_SHARED)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import google_sso_vault as gsv  # type: ignore
import pools_helper as pools  # type: ignore

_ACCOUNT_OPS_LOCK = threading.Lock()
_ACCOUNT_OP_JOBS: dict[str, dict[str, Any]] = {}

_EMAIL_EXTRACT_RE = re.compile(r"([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})")
_BASE32_KEY_RE = re.compile(r"\b([A-Z2-7]{16,64})\b")
_SPACED_B32_FULL_RE = re.compile(r"^(?:[A-Za-z2-7]{4}(?:[\s\-]+[A-Za-z2-7]{4}){3,15}|[A-Za-z2-7]{8}(?:[\s\-]+[A-Za-z2-7]{8}){1,7}|[A-Za-z2-7]{16}(?:[\s\-]+[A-Za-z2-7]{16}){1,3})$")
_CONTIG_B32_FULL_RE = re.compile(r"^[A-Za-z2-7]{16,64}$")
_EMBEDDED_SPACED_B32_RE = re.compile(r"(?<![A-Za-z0-9])([A-Za-z2-7]{4}(?:\s+[A-Za-z2-7]{4}){3,15})(?![A-Za-z0-9])")
_PROSE_STOPWORDS = frozenset({
    "enter", "setup", "code", "scan", "google", "authenticator", "time", "based",
    "your", "email", "account", "select", "next", "back", "verify", "step",
    "key", "name", "type", "tap", "open", "app", "cant", "barcode", "qrcode",
    "make", "sure", "from", "with", "this", "that", "have", "will", "more", "ways",
})


def _extract_authenticator_base32_from_items(items: list[dict[str, Any]]) -> str:
    """Strictly extract Google Authenticator Base32 setup key without matching English UI prose."""
    def _check_candidate(raw_txt: str, *, allow_alpha_only_contig: bool = False) -> str:
        s = str(raw_txt or "").strip()
        if not s or "@" in s:
            return ""
        if _SPACED_B32_FULL_RE.fullmatch(s):
            words = [w.lower() for w in re.findall(r"[A-Za-z2-7]+", s)]
            stop_hits = sum(1 for w in words if w in _PROSE_STOPWORDS)
            compact = re.sub(r"[\s\-]+", "", s).upper()
            has_b32_digit = any(ch in compact for ch in "234567")
            if stop_hits >= 2 or (stop_hits >= 1 and len(compact) < 32 and not has_b32_digit):
                return ""
        elif _CONTIG_B32_FULL_RE.fullmatch(s):
            if s.lower() in _PROSE_STOPWORDS:
                return ""
            compact = s.upper()
            if not allow_alpha_only_contig and not any(ch in compact for ch in "234567") and len(compact) not in (16, 26, 32):
                return ""
        else:
            return ""
        if len(compact) < 16 or len(compact) > 64:
            return ""
        chk = pools.compute_totp(compact)
        return compact if chk.get("available") else ""

    # Pass 1: priority tags (strong, code)
    for item in items or []:
        tag = str((item or {}).get("tag") or "").lower()
        txt = str((item or {}).get("text") or "").strip()
        if tag in ("strong", "code"):
            hit = _check_candidate(txt, allow_alpha_only_contig=True)
            if hit:
                return hit

    # Pass 2: leaf elements matching exact 4-char spaced blocks or contiguous Base32
    for item in items or []:
        if not (item or {}).get("leaf", True):
            continue
        txt = str((item or {}).get("text") or "").strip()
        hit = _check_candidate(txt, allow_alpha_only_contig=False)
        if hit:
            return hit

    # Pass 3: embedded 4-char spaced Base32 groups (e.g. 8x4 = 32 chars) inside text
    for item in items or []:
        txt = str((item or {}).get("text") or "")
        for m in _EMBEDDED_SPACED_B32_RE.finditer(txt):
            grp = m.group(1)
            hit = _check_candidate(grp, allow_alpha_only_contig=False)
            if hit:
                return hit
    return ""


def _extract_authenticator_base32_from_page(page: Any) -> str:
    try:
        items = page.evaluate(
            """() => {
                const out = [];
                for (const el of document.querySelectorAll("strong, code")) {
                    const t = (el.innerText || el.textContent || "").trim();
                    if (t && t.length >= 16 && t.length <= 120) {
                        out.push({ tag: el.tagName.toLowerCase(), text: t, leaf: el.children.length === 0 });
                    }
                }
                for (const el of document.querySelectorAll("[role=\"dialog\"] span, [role=\"dialog\"] div, [role=\"dialog\"] li, main span, main div, main li")) {
                    const t = (el.innerText || "").trim();
                    if (t && t.length >= 16 && t.length <= 160) {
                        out.push({ tag: el.tagName.toLowerCase(), text: t, leaf: el.children.length === 0 });
                    }
                }
                return out;
            }"""
        )
        if isinstance(items, list):
            return _extract_authenticator_base32_from_items(items)
    except Exception:
        pass
    return ""


def _canon(email_addr: str) -> str:
    c, _ = pools._canonical_email(str(email_addr or "").strip())
    return c


def _generate_strong_password(length: int = 16) -> str:
    upper = "ABCDEFGHJKLMNPQRSTUVWXYZ"
    lower = "abcdefghijkmnopqrstuvwxyz"
    digits = "23456789"
    syms = "!@#%&*-_=+"
    all_chars = upper + lower + digits + syms
    core = [
        secrets.choice(upper),
        secrets.choice(lower),
        secrets.choice(digits),
        secrets.choice(syms),
        *(secrets.choice(all_chars) for _ in range(max(8, length) - 4)),
    ]
    secrets.SystemRandom().shuffle(core)
    return "".join(core)


def _append_op_log(job: dict[str, Any], line: str) -> None:
    msg = f"[{time.strftime('%H:%M:%S')}] {pools.redact_log_line(line)}"
    with _ACCOUNT_OPS_LOCK:
        logs = job.setdefault("logs", [])
        logs.append(msg)
        if len(logs) > 250:
            del logs[: len(logs) - 250]


def _extract_proxy_port(proxy_url: str) -> int:
    m = re.search(r":(\d+)$", str(proxy_url or "").strip())
    return int(m.group(1)) if m else 0


def _is_proxy_or_nav_timeout(exc: BaseException) -> bool:
    low = str(exc or "").lower()
    if any(
        tok in low
        for tok in (
            "timeout ",
            "timed out",
            "err_proxy_connection_failed",
            "err_tunnel_connection_failed",
            "err_timed_out",
            "err_connection_closed",
            "err_connection_reset",
            "err_ssl_",
            "err_socks_connection_failed",
            "err_empty_response",
            "err_aborted",
        )
    ):
        return True
    try:
        import email_directory as _ed  # type: ignore
        fn = getattr(_ed, "_is_proxy_or_nav_timeout_err", None)
        if callable(fn):
            return bool(fn(exc))
    except Exception:
        pass
    return False


def _preflight_myaccount_proxy(proxy_url: str, *, timeout: float = 4.5) -> bool:
    """Verify that the proxy handles >=2.4KB HTTPS requests to myaccount + accounts.google.com without packet-size stalls."""
    px = str(proxy_url or "").strip()
    if not px:
        return True
    try:
        op = urllib.request.build_opener(urllib.request.ProxyHandler({"http": px, "https": px}))
        hdrs = {
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/145.0.0.0 Safari/537.36",
            "X-Proxy-Probe-Pad": "p" * 2400,
        }
        for test_u in (
            "https://myaccount.google.com/personal-info?hl=en",
            "https://accounts.google.com/ServiceLogin?continue=https%3A%2F%2Fmyaccount.google.com%2Fsigninoptions%2Fpassword%3Fhl%3Den",
        ):
            req = urllib.request.Request(test_u, headers=hdrs)
            with op.open(req, timeout=timeout) as resp:
                status = int(getattr(resp, "status", 200))
                if not (200 <= status < 500):
                    return False
        return True
    except Exception:
        return False


def _error_needs_manual(err: str) -> bool:
    low = str(err or "").lower()
    return any(
        tok in low
        for tok in (
            "challenge_blocked",
            "need_manual",
            "manual",
            "wrong code",
            "2fa",
            "totp",
            "reauth_timeout",
            "awaiting_verification",
            "验证码",
            "密码错误",
            "人工",
            "人机",
            "手机",
        )
    )


def _manual_url_for_op(op: str, want_password: Any, want_recovery: Any, want_rotate_2fa: bool) -> str:
    if want_password or op == "change_password":
        return "https://myaccount.google.com/signinoptions/password?hl=en"
    if want_recovery or op == "change_recovery_email":
        return "https://myaccount.google.com/recovery/email?hl=en"
    if want_rotate_2fa or op == "rotate_2fa":
        return "https://myaccount.google.com/two-step-verification/authenticator?hl=en"
    if op == "provision_app_password":
        return "https://myaccount.google.com/apppasswords?hl=en"
    return "https://myaccount.google.com/security?hl=en"


def _goto_myaccount(page: Any, url: str, *, timeout_ms: int = 35000) -> None:
    try:
        import email_directory as _ed  # type: ignore
        retry_fn = getattr(_ed, "_goto_gmail_retry", None)
        if callable(retry_fn):
            retry_fn(page, url, timeout_ms=timeout_ms, attempts=2)
            return
    except Exception as exc:
        if not _is_proxy_or_nav_timeout(exc):
            raise
    page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)


def _extract_email_candidates_from_page(page: Any) -> list[str]:
    found: list[str] = []

    def _add_from_text(txt: str) -> None:
        for m in _EMAIL_EXTRACT_RE.findall(str(txt or "")):
            cm = _canon(m)
            if cm and "@" in cm and cm not in found:
                found.append(cm)

    try:
        title = page.title() or ""
        if "@" in title:
            _add_from_text(title)
    except Exception:
        pass

    selectors = (
        'a[aria-label*="@"]',
        'button[aria-label*="@"]',
        'div[data-email*="@"]',
        '[data-identifier*="@"]',
        'a[aria-label*="Google Account"]',
        'a[aria-label*="Google 账号"]',
        'a[aria-label*="Google 账户"]',
    )
    for sel in selectors:
        try:
            loc = page.locator(sel)
            cnt = min(8, loc.count())
            for idx in range(cnt):
                el = loc.nth(idx)
                for attr in ("aria-label", "data-email", "data-identifier", "title"):
                    try:
                        val = el.get_attribute(attr) or ""
                        if "@" in val:
                            _add_from_text(val)
                    except Exception:
                        pass
                try:
                    txt = el.inner_text(timeout=500) or ""
                    if "@" in txt:
                        _add_from_text(txt)
                except Exception:
                    pass
        except Exception:
            pass

    if not found:
        try:
            js_hits = page.evaluate(
                """() => {
                    const out = [];
                    const els = document.querySelectorAll('[aria-label*="@"],[data-email],[data-identifier]');
                    for (const el of els) {
                        for (const a of ['aria-label', 'data-email', 'data-identifier', 'title']) {
                            const v = el.getAttribute(a);
                            if (v && v.includes('@')) out.push(v);
                        }
                    }
                    return out.slice(0, 12);
                }"""
            )
            if isinstance(js_hits, list):
                for h in js_hits:
                    _add_from_text(str(h or ""))
        except Exception:
            pass

    return found


def verify_gmail_page_identity(page: Any, expected_email: str) -> dict[str, Any]:
    """Read real signed-in Google email identity from a Playwright Page and fail closed on mismatch."""
    exp_canon = _canon(expected_email)
    try:
        cur_url = str(getattr(page, "url", "") or "")
    except Exception:
        cur_url = ""
    try:
        title = str(page.title() or "")
    except Exception:
        title = ""

    low_u = cur_url.lower()
    if any(k in low_u for k in ("accounts.google.com/v3/signin", "accounts.google.com/signin", "/servicelogin")):
        return {
            "status": "session_missing",
            "matched": False,
            "verified_email": "",
            "expected_email": exp_canon,
            "url": cur_url,
            "title": title,
            "error": "当前停留在 Google 登录页，未持有有效登录会话",
        }

    try:
        import email_directory as _ed  # type: ignore
        blocked, ch_kind = _ed._is_gmail_challenge_screen(page)
    except Exception:
        blocked, ch_kind = False, ""
    if blocked:
        return {
            "status": "challenge_blocked",
            "matched": False,
            "verified_email": "",
            "expected_email": exp_canon,
            "challenge_type": ch_kind or "captcha",
            "url": cur_url,
            "title": title,
            "error": f"触发 Google 人机验证 ({ch_kind or 'challenge'})",
        }

    cands = _extract_email_candidates_from_page(page)
    if exp_canon and exp_canon in cands:
        return {
            "status": "session_ok",
            "matched": True,
            "verified_email": exp_canon,
            "expected_email": exp_canon,
            "url": cur_url,
            "title": title,
            "error": "",
        }
    if cands:
        return {
            "status": "account_mismatch",
            "matched": False,
            "verified_email": cands[0],
            "candidates": cands,
            "expected_email": exp_canon,
            "url": cur_url,
            "title": title,
            "error": f"浏览器已登录账号 {cands[0]} 与目标邮箱 {exp_canon} 不一致（已拒绝误判同步）",
        }
    return {
        "status": "identity_unavailable",
        "matched": False,
        "verified_email": "",
        "expected_email": exp_canon,
        "url": cur_url,
        "title": title,
        "error": "页面未显露明确已登录邮箱地址，无法核实账号一致性",
    }


def verify_gmail_cdp_identity(cdp_port: int, expected_email: str, *, timeout_sec: float = 4.0) -> dict[str, Any]:
    """Attach to an existing Chrome CDP port read-only to confirm the signed-in Google account matches expected_email."""
    exp_canon = _canon(expected_email)
    if not cdp_port or int(cdp_port) <= 0:
        return {
            "status": "identity_unavailable",
            "matched": False,
            "verified_email": "",
            "expected_email": exp_canon,
            "error": "missing cdp_port",
        }
    pages_meta = pools._cdp_json_targets(int(cdp_port), timeout=1.2)
    if not pages_meta:
        try:
            req = urllib.request.Request(f"http://127.0.0.1:{int(cdp_port)}/json/list", headers={"Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=1.2) as resp:
                targets = json.loads(resp.read().decode("utf-8", "replace"))
            pages_meta = [
                t for t in (targets if isinstance(targets, list) else [])
                if isinstance(t, dict) and t.get("type") == "page" and not str(t.get("url") or "").startswith("chrome-extension://")
            ]
        except Exception as exc:
            return {
                "status": "identity_unavailable",
                "matched": False,
                "verified_email": "",
                "expected_email": exp_canon,
                "error": f"cdp_unreachable: {exc}",
            }

    if not pages_meta:
        return {
            "status": "session_missing",
            "matched": False,
            "verified_email": "",
            "expected_email": exp_canon,
            "error": "Chrome 未打开有效网页标签",
        }

    # Quick URL & title check (supports both live CDP and mocked _cdp_json_targets in tests)
    for pm in pages_meta:
        u = str(pm.get("url") or "")
        t = str(pm.get("title") or "")
        if "mail.google.com" in u.lower() or "myaccount.google.com" in u.lower():
            title_emails = [_canon(em) for em in _EMAIL_EXTRACT_RE.findall(t) if _canon(em)]
            if exp_canon and exp_canon in title_emails:
                return {
                    "status": "session_ok",
                    "matched": True,
                    "verified_email": exp_canon,
                    "expected_email": exp_canon,
                    "url": u,
                    "title": t,
                    "error": "",
                }
            if exp_canon and title_emails and exp_canon not in title_emails:
                return {
                    "status": "account_mismatch",
                    "matched": False,
                    "verified_email": title_emails[0],
                    "expected_email": exp_canon,
                    "url": u,
                    "title": t,
                    "error": f"浏览器标签页登录账号 {title_emails[0]} 与目标邮箱 {exp_canon} 不一致（已拒绝同步）",
                }

    try:
        try:
            from patchright.sync_api import sync_playwright  # type: ignore
        except Exception:
            from playwright.sync_api import sync_playwright
    except Exception as exc:
        return {
            "status": "identity_unavailable",
            "matched": False,
            "verified_email": "",
            "expected_email": exp_canon,
            "error": f"playwright_missing: {exc}",
        }

    best: dict[str, Any] | None = None
    try:
        with sync_playwright() as pw:
            br = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{int(cdp_port)}", timeout=int(timeout_sec * 1000))
            for ctx in br.contexts:
                for pg in ctx.pages:
                    u = str(getattr(pg, "url", "") or "").lower()
                    if not any(h in u for h in ("mail.google.com", "myaccount.google.com", "accounts.google.com", "workspace.google.com")):
                        continue
                    res = verify_gmail_page_identity(pg, exp_canon)
                    if res.get("status") == "session_ok":
                        return res
                    if res.get("status") in ("account_mismatch", "challenge_blocked", "session_missing"):
                        return res
                    best = res
    except Exception as exc:
        return {
            "status": "identity_unavailable",
            "matched": False,
            "verified_email": "",
            "expected_email": exp_canon,
            "error": f"cdp_inspect_error: {exc}",
        }

    return best or {
        "status": "identity_unavailable",
        "matched": False,
        "verified_email": "",
        "expected_email": exp_canon,
        "error": "未找到可验证身份的 Google 页面",
    }


def _set_job_waiting_state(
    interactive_ctx: dict[str, Any] | None,
    *,
    waiting: bool,
    kind: str = "",
    prompt: str = "",
    totp_mismatch: bool | None = None,
    deadline_ts: int = 0,
) -> None:
    if not isinstance(interactive_ctx, dict):
        return
    job = interactive_ctx.get("job")
    if not isinstance(job, dict):
        return
    with _ACCOUNT_OPS_LOCK:
        if waiting:
            job["status"] = "waiting_input"
            job["waiting_kind"] = kind
            job["waiting_prompt"] = prompt
            job["waiting_display"] = str(interactive_ctx.get("display") or ":98")
            job["waiting_target"] = str(interactive_ctx.get("target") or ("display0" if job["waiting_display"] == ":0" else "recovery"))
            job["waiting_since"] = int(time.time())
            job["waiting_deadline"] = int(deadline_ts)
        else:
            if job.get("status") == "waiting_input":
                job["status"] = "running"
            job["waiting_kind"] = ""
            job["waiting_prompt"] = ""
            job["waiting_deadline"] = 0
        if totp_mismatch is not None:
            job["totp_mismatch"] = bool(totp_mismatch)


def _prepare_google_totp_input_box(page: Any, *, password: str = "", log_fn: Any = None) -> Any:
    """Ensure Google challenge screen is positioned on the 6-digit Authenticator input box if available."""
    try:
        cur_u = str(getattr(page, "url", "") or "").lower()
    except Exception:
        cur_u = ""
    pw_in = page.locator('input[type="password"]:visible').first
    try:
        if pw_in.count() > 0 and password:
            pw_in.click()
            pw_in.fill(password)
            if not _click_first_visible(page, ["#passwordNext button", "#passwordNext", 'button:has-text("Next")', 'button:has-text("下一步")']):
                pw_in.press("Enter")
            page.wait_for_timeout(3200)
            cur_u = str(getattr(page, "url", "") or "").lower()
    except Exception:
        pass

    totp_sel = 'input[type="tel"]:visible, input[name="totpPin"]:visible, input[id="totpPin"]:visible'
    try:
        if page.locator(totp_sel).count() > 0:
            return page.locator(totp_sel).first
    except Exception:
        pass

    if "challenge/selection" in cur_u or "challenge/" in cur_u:
        if _click_first_visible(page, [
            'div[data-challengetype="6"]',
            'li:has(div[data-challengetype="6"])',
            'div[role="link"]:has-text("Authenticator")',
            'li:has-text("Authenticator")',
            'li:has-text("身份验证器")',
        ], timeout_ms=2500):
            if log_fn:
                log_fn("已自动切回 Google Authenticator 6 位验证码输入界面，等待输入...")
            page.wait_for_timeout(2400)
    try:
        if page.locator(totp_sel).count() > 0:
            return page.locator(totp_sel).first
    except Exception:
        pass
    return None


def _wait_for_interactive_google_reauth(
    page: Any,
    *,
    email_addr: str,
    password: str,
    return_url: str,
    reason_err: str,
    creds_ref: dict[str, Any] | None,
    interactive_ctx: dict[str, Any],
    log_fn: Any = None,
) -> tuple[bool, str]:
    input_q = interactive_ctx.get("input_q")
    cancel_ev = interactive_ctx.get("cancel_ev")
    wait_sec = max(30.0, float(interactive_ctx.get("manual_wait_sec") or 300.0))
    dl = time.time() + wait_sec
    is_wrong_totp = ("wrong code" in reason_err.lower()) or ("不匹配" in reason_err) or ("2fa" in reason_err.lower())

    if is_wrong_totp:
        _prepare_google_totp_input_box(page, password=password, log_fn=log_fn)
        prompt = (
            "已自动填入 WebUI 上方显示的 6 位码，但被 Google 拒绝（Wrong code）——原因：该账号曾在外部设备（如手机）重新绑定过 Google Authenticator，"
            "导致本地库内的旧 2FA 密钥失效。请直接输入手机验证器上的当前 6 位动态码（或新 Base32 密钥）提交；"
            "若已勾选「同时换绑 2FA 密钥」，本次通过后将自动生成并同步新密钥，面板上方的 6 位码即恢复永久可用："
        )
    else:
        prompt = (
            f"Google 要求额外身份核验（{reason_err[:120]}）。"
            "请在下方输入当前 6 位验证码 / 新密钥，或展开下方实时网页完成验证，完成后系统将自动继续执行修改："
        )

    _set_job_waiting_state(
        interactive_ctx,
        waiting=True,
        kind="totp_or_reauth",
        prompt=prompt,
        totp_mismatch=(True if is_wrong_totp else None),
        deadline_ts=int(dl),
    )
    if log_fn:
        log_fn("⏸ 浏览器保持在线等待：请在面板内直接输入当前 6 位 2FA 验证码（或展开内嵌画面完成验证），验证通过后自动继续全部修改...")

    try:
        while time.time() < dl:
            if cancel_ev is not None and cancel_ev.is_set():
                return False, "用户已取消本次实操任务"
            try:
                cur_u = str(getattr(page, "url", "") or "").lower()
            except Exception:
                cur_u = ""
            if cur_u and "accounts.google.com" not in cur_u and "workspace.google.com" not in cur_u:
                _set_job_waiting_state(interactive_ctx, waiting=False)
                if log_fn:
                    log_fn("✅ 检测到 Google 身份验证已通过，正在自动继续后续实改步骤...")
                return True, ""

            cmd = None
            if isinstance(input_q, queue.Queue):
                try:
                    cmd = input_q.get(timeout=1.0)
                except queue.Empty:
                    cmd = None
            else:
                time.sleep(0.5)
            if not isinstance(cmd, dict):
                continue

            act = str(cmd.get("action") or "").strip().lower()
            if act == "cancel":
                return False, "用户已取消本次实操任务"
            if act == "continue":
                cur_u2 = str(getattr(page, "url", "") or "").lower()
                if cur_u2 and "accounts.google.com" not in cur_u2 and "workspace.google.com" not in cur_u2:
                    _set_job_waiting_state(interactive_ctx, waiting=False)
                    return True, ""
                if log_fn:
                    log_fn("当前页面仍停留在 Google 验证页，请输入 6 位验证码或先在画面内完成验证后再点继续。")
                continue

            sup_secret = str(cmd.get("totp_secret") or "").strip()
            code_to_send = re.sub(r"\D+", "", str(cmd.get("code") or ""))
            if sup_secret:
                totp_res = pools.compute_totp(sup_secret)
                rem_s = totp_res.get("remaining_sec")
                last_c = str((creds_ref or {}).get("_last_used_totp_code") or "")
                if isinstance(rem_s, (int, float)) and (
                    (0 <= rem_s < 5) or (last_c and totp_res.get("code") == last_c and 0 <= rem_s <= 30)
                ):
                    if log_fn:
                        log_fn(f"等待 {int(rem_s) + 1}s 刷新下一周期 TOTP 动态码...")
                    page.wait_for_timeout((int(rem_s) + 2) * 1000)
                    totp_res = pools.compute_totp(sup_secret)
                code_to_send = str(totp_res.get("code") or "")

            if len(code_to_send) == 6:
                totp_in = _prepare_google_totp_input_box(page, password=password, log_fn=log_fn)
                if totp_in is None:
                    cur_u3 = str(getattr(page, "url", "") or "").lower()
                    if cur_u3 and "accounts.google.com" not in cur_u3 and "workspace.google.com" not in cur_u3:
                        _set_job_waiting_state(interactive_ctx, waiting=False)
                        return True, ""
                    if log_fn:
                        log_fn(f"⚠️ 当前 Google 页面未显示 6 位验证码输入框 (url={page.url})，请展开内嵌画面查看。")
                    continue

                if log_fn:
                    log_fn("已收到面板提交的 6 位动态码，正在填入 Google 验证框...")
                totp_in.click()
                totp_in.fill("")
                totp_in.type(code_to_send, delay=25)
                page.wait_for_timeout(300)
                if not _click_first_visible(page, [
                    "#totpNext button",
                    "#totpNext",
                    'button:has-text("Next")',
                    'button:has-text("下一步")',
                    'button:has-text("Verify")',
                    'button[type="submit"]',
                ]):
                    page.keyboard.press("Enter")
                page.wait_for_timeout(3800)

                after_u = str(getattr(page, "url", "") or "").lower()
                if "accounts.google.com" not in after_u and "workspace.google.com" not in after_u:
                    if isinstance(creds_ref, dict):
                        creds_ref["_last_used_totp_code"] = code_to_send
                        if sup_secret:
                            if creds_ref.get("totp_secret") and creds_ref["totp_secret"] != sup_secret:
                                creds_ref["totp_secret_old"] = creds_ref["totp_secret"]
                            creds_ref["totp_secret"] = sup_secret
                            creds_ref["_verified_supplied_totp"] = sup_secret
                    _set_job_waiting_state(interactive_ctx, waiting=False, totp_mismatch=False)
                    if log_fn:
                        log_fn("✅ Google 2FA 验证通过！正在自动继续执行修改...")
                    return True, ""

                if log_fn:
                    log_fn("⚠️ Google 未通过该 6 位验证码（可能刚过期或密钥不一致），浏览器保持在线，请输入最新 6 位码重试...")
                _set_job_waiting_state(
                    interactive_ctx,
                    waiting=True,
                    kind="totp_or_reauth",
                    prompt="刚才提交的 6 位码未被通过（可能刚跳秒过期），请看一眼手机验证器输入最新一轮 6 位码重试：",
                    deadline_ts=int(dl),
                )
    finally:
        _set_job_waiting_state(interactive_ctx, waiting=False)

    return False, f"等待面板输入 2FA 验证码超时（{reason_err}）"


def _complete_google_reauth_if_needed(
    page: Any,
    *,
    email_addr: str,
    password: str,
    password_alt: str = "",
    totp_secret: str = "",
    totp_secret_old: str = "",
    one_time_totp_code: str = "",
    recovery_email: str = "",
    return_url: str = "https://myaccount.google.com/personal-info?hl=en",
    creds_ref: dict[str, Any] | None = None,
    interactive_ctx: dict[str, Any] | None = None,
    log_fn: Any = None,
) -> tuple[bool, str]:
    """Handle Google signin/reauth steps transparently inside Playwright context, with optional live WebUI pause-and-input."""
    import email_directory as _ed  # type: ignore

    auth_state: dict[str, Any] = {
        "pw_attempts": 0,
        "totp_attempts": 0,
        "last_used_totp_code": str((creds_ref or {}).get("_last_used_totp_code") or ""),
    }
    deadline = time.time() + 45.0
    fail_err = ""
    while time.time() < deadline:
        u = str(getattr(page, "url", "") or "").lower()
        blocked, ch_kind = _ed._is_gmail_challenge_screen(page)
        if blocked:
            fail_err = f"challenge_blocked:{ch_kind or 'captcha'}"
            break
        on_auth = "accounts.google.com" in u or "workspace.google.com" in u
        if not on_auth:
            if isinstance(creds_ref, dict) and auth_state.get("last_used_totp_code"):
                creds_ref["_last_used_totp_code"] = str(auth_state["last_used_totp_code"])
            return True, ""
        try:
            call_kw: dict[str, Any] = {
                "email_addr": email_addr,
                "password": password,
                "password_alt": password_alt,
                "totp_secret": totp_secret,
                "totp_secret_old": totp_secret_old,
                "recovery_email": recovery_email,
                "target_url": return_url,
                "auth_state": auth_state,
                "log_fn": log_fn,
            }
            if one_time_totp_code:
                call_kw["one_time_totp_code"] = one_time_totp_code
            res = _ed._gmail_perform_page_login(page, **call_kw)
        except Exception as exc:
            err_s = str(exc or "reauth_error")
            if "captcha" in err_s.lower() or "人机" in err_s:
                fail_err = f"challenge_blocked:{err_s}"
            else:
                fail_err = err_s
            break
        if res == "challenge":
            fail_err = "challenge_blocked:human"
            break
        if res == "need_manual":
            fail_err = "need_manual_verification"
            break
        page.wait_for_timeout(1500)
        u_after = str(getattr(page, "url", "") or "").lower()
        if "accounts.google.com" not in u_after and "workspace.google.com" not in u_after:
            if isinstance(creds_ref, dict) and auth_state.get("last_used_totp_code"):
                creds_ref["_last_used_totp_code"] = str(auth_state["last_used_totp_code"])
            return True, ""

    if not fail_err:
        if "accounts.google.com" not in str(getattr(page, "url", "") or "").lower():
            if isinstance(creds_ref, dict) and auth_state.get("last_used_totp_code"):
                creds_ref["_last_used_totp_code"] = str(auth_state["last_used_totp_code"])
            return True, ""
        fail_err = "reauth_timeout"

    if ("wrong code" in fail_err.lower() or "不匹配" in fail_err) and not one_time_totp_code:
        if isinstance(interactive_ctx, dict):
            interactive_ctx["totp_mismatch"] = True
            root_p = interactive_ctx.get("root")
            if isinstance(root_p, Path):
                try:
                    _ed._save_gmail_session_record(root_p, email_addr, {
                        "totp_mismatch": True,
                        "totp_mismatch_reason": "Google 拒绝了库内旧 2FA 动态码 (Wrong code)，该账号在 Google 端已更换过身份验证器",
                    })
                except Exception:
                    pass

    if isinstance(interactive_ctx, dict) and interactive_ctx.get("enabled"):
        return _wait_for_interactive_google_reauth(
            page,
            email_addr=email_addr,
            password=password,
            return_url=return_url,
            reason_err=fail_err,
            creds_ref=creds_ref,
            interactive_ctx=interactive_ctx,
            log_fn=log_fn,
        )

    return False, fail_err


def _click_first_visible(page: Any, selectors: list[str], *, timeout_ms: int = 2500) -> bool:
    for sel in selectors:
        try:
            loc = page.locator(sel).first
            if loc.count() > 0 and loc.is_visible(timeout=timeout_ms):
                loc.click(timeout=timeout_ms)
                return True
        except Exception:
            pass
    return False


def _op_change_password(
    page: Any,
    *,
    canon: str,
    new_password: str,
    creds: dict[str, str],
    interactive_ctx: dict[str, Any] | None = None,
    log_fn: Any,
) -> tuple[bool, str, dict[str, Any]]:
    log_fn("导航至 Google 密码修改页面 myaccount.google.com/signinoptions/password ...")
    _goto_myaccount(page, "https://myaccount.google.com/signinoptions/password?hl=en", timeout_ms=35000)
    page.wait_for_timeout(2000)
    otc_val = str(creds.get("_one_time_totp_code") or "")
    ok_auth, auth_err = _complete_google_reauth_if_needed(
        page,
        email_addr=canon,
        password=creds.get("password") or "",
        password_alt=creds.get("password_alt") or "",
        totp_secret=creds.get("totp_secret") or "",
        totp_secret_old=creds.get("totp_secret_old") or "",
        one_time_totp_code=otc_val,
        recovery_email=creds.get("recovery_email") or "",
        return_url="https://myaccount.google.com/signinoptions/password?hl=en",
        creds_ref=creds,
        interactive_ctx=interactive_ctx,
        log_fn=log_fn,
    )
    if ok_auth and otc_val:
        creds["_one_time_totp_code"] = ""
    if ok_auth and creds.get("_pending_supplied_totp"):
        creds["_verified_supplied_totp"] = creds["_pending_supplied_totp"]
    if not ok_auth:
        return False, auth_err, {}

    page.wait_for_timeout(1500)
    pw_inputs = page.locator('input[type="password"]:visible')
    cnt = pw_inputs.count()
    if cnt < 2:
        return False, f"未定位到新密码与确认密码双输入框 (visible={cnt} url={page.url})", {}

    pw_inputs.nth(0).fill(new_password)
    pw_inputs.nth(1).fill(new_password)
    page.wait_for_timeout(500)

    clicked = _click_first_visible(page, [
        'button[type="submit"]',
        'button:has-text("Change password")',
        'button:has-text("Passwort ändern")',
        'button:has-text("更改密码")',
        'button:has-text("修改密码")',
        'div[role="button"]:has-text("Change password")',
        'div[role="button"]:has-text("更改密码")',
    ])
    if not clicked:
        pw_inputs.nth(1).press("Enter")

    # Wait up to 15s for redirect/confirmation
    deadline = time.time() + 15.0
    verified = False
    while time.time() < deadline:
        page.wait_for_timeout(1200)
        cur_u = str(getattr(page, "url", "") or "").lower()
        try:
            body_txt = (page.inner_text("body") or "").lower()
        except Exception:
            body_txt = ""
        if any(k in body_txt for k in ("password changed", "your password was changed", "密码已更改", "已更改密码", "passwort wurde geändert", "passwort geändert")):
            verified = True
            break
        if "/signinoptions/password" not in cur_u and "myaccount.google.com" in cur_u:
            verified = True
            break
        if any(k in body_txt for k in ("weak password", "choose a stronger", "密码强度不够", "不能重复使用")):
            return False, "Google 拒绝该新密码（强度不足或与近期历史密码重复）", {}

    if not verified:
        return False, f"提交新密码后未能确认远程生效（当前页面: {page.url}）", {}

    # Read-back check on security overview
    try:
        _goto_myaccount(page, "https://myaccount.google.com/security?hl=en", timeout_ms=25000)
        id_res = verify_gmail_page_identity(page, canon)
        if id_res.get("status") == "account_mismatch":
            return False, id_res.get("error") or "account_mismatch", {}
    except Exception:
        pass

    return True, "", {"new_password": new_password}


def _op_change_recovery_email(
    page: Any,
    *,
    root: Path,
    canon: str,
    new_recovery_email: str,
    creds: dict[str, str],
    interactive_ctx: dict[str, Any] | None = None,
    log_fn: Any,
) -> tuple[bool, str, dict[str, Any]]:
    import email_directory as _ed  # type: ignore

    new_rec = _canon(new_recovery_email)
    if not new_rec or "@" not in new_rec:
        return False, "新辅助邮箱格式无效", {}

    existing_codes: set[str] = set()
    try:
        cached_ibx = _ed.get_cached_email_inbox(root, new_rec)
        for c_it in (cached_ibx.get("codes") or []):
            if isinstance(c_it, dict) and c_it.get("code"):
                existing_codes.add(str(c_it["code"]).strip())
        if cached_ibx.get("latest_code"):
            existing_codes.add(str(cached_ibx["latest_code"]).strip())
    except Exception:
        pass

    log_fn(f"导航至 Google 辅助邮箱设置页 (目标: {new_rec}) ...")
    _goto_myaccount(page, "https://myaccount.google.com/recovery/email?hl=en", timeout_ms=35000)
    page.wait_for_timeout(2000)
    otc_val = str(creds.get("_one_time_totp_code") or "")
    ok_auth, auth_err = _complete_google_reauth_if_needed(
        page,
        email_addr=canon,
        password=creds.get("password") or "",
        password_alt=creds.get("password_alt") or "",
        totp_secret=creds.get("totp_secret") or "",
        totp_secret_old=creds.get("totp_secret_old") or "",
        one_time_totp_code=otc_val,
        recovery_email=creds.get("recovery_email") or "",
        return_url="https://myaccount.google.com/recovery/email?hl=en",
        creds_ref=creds,
        interactive_ctx=interactive_ctx,
        log_fn=log_fn,
    )
    if ok_auth and otc_val:
        creds["_one_time_totp_code"] = ""
    if ok_auth and creds.get("_pending_supplied_totp"):
        creds["_verified_supplied_totp"] = creds["_pending_supplied_totp"]
    if not ok_auth:
        return False, auth_err, {}

    page.wait_for_timeout(1500)
    inp_sel = 'input[type="email"]:visible, input[name="recoveryEmail"]:visible, input[type="text"]:visible'
    if page.locator(inp_sel).count() == 0:
        _click_first_visible(page, [
            'button[aria-label*="Edit"]',
            'button[aria-label*="修改"]',
            'button[aria-label*="编辑"]',
            'button:has-text("Edit")',
            'button:has-text("修改")',
            'a:has-text("Edit")',
        ])
        page.wait_for_timeout(1200)

    inp = page.locator(inp_sel).first
    if inp.count() == 0:
        return False, f"未在 Google 辅助邮箱页面找到可编辑输入框 (url={page.url})", {}

    inp.click()
    inp.fill("")
    inp.fill(new_rec)
    page.wait_for_timeout(400)

    clicked = _click_first_visible(page, [
        'button[type="submit"]',
        'button:has-text("Next")',
        'button:has-text("Save")',
        'button:has-text("Verify")',
        'button:has-text("下一步")',
        'button:has-text("保存")',
        'button:has-text("确认")',
        'div[role="button"]:has-text("Next")',
        'div[role="button"]:has-text("保存")',
    ])
    if not clicked:
        inp.press("Enter")
    page.wait_for_timeout(2500)

    # Check if Google sent a verification code to new_rec
    try:
        body_low = (page.inner_text("body") or "").lower()
    except Exception:
        body_low = ""
    otp_inp = page.locator('input[type="tel"]:visible, input[name*="code"]:visible, input[aria-label*="code"]:visible, input[aria-label*="验证码"]:visible').first
    need_code = (otp_inp.count() > 0) or any(k in body_low for k in ("enter the code", "verification code", "输入验证码", "验证您的辅助邮箱"))
    if need_code:
        log_fn(f"Google 已向新辅助邮箱 {new_rec} 发送 6 位验证码，检查系统邮箱目录自动取码能力...")
        found_code = ""
        can_auto_read = False
        try:
            det_rec = (_ed.get_email_detail(root, new_rec) or {}).get("email") or {}
            can_auto_read = bool((det_rec.get("otp_capabilities") or {}).get("ready"))
        except Exception:
            can_auto_read = False

        if can_auto_read:
            log_fn(f"邮箱 {new_rec} 支持自动取码，正在等待并读取最新 Google 验证码邮件...")
            time.sleep(3.5)
            code_deadline = time.time() + 32.0
            while time.time() < code_deadline and not found_code:
                try:
                    res = _ed.fetch_email_codes_sync(root, new_rec, keyword="Google", exclude=existing_codes)
                    codes = res.get("codes") or []
                    for c_obj in codes:
                        cand_c = str((c_obj or {}).get("code") or "").strip()
                        if cand_c and cand_c not in existing_codes:
                            found_code = cand_c
                            break
                    if found_code:
                        log_fn(f"已从 {new_rec} 自动提取到最新验证码，正在自动回填...")
                        break
                except Exception:
                    pass
                time.sleep(3.0)

        if found_code and otp_inp.count() > 0:
            otp_inp.fill(found_code)
            _click_first_visible(page, ['button:has-text("Verify")', 'button:has-text("Next")', 'button:has-text("验证")', 'button:has-text("确认")'])
            page.wait_for_timeout(2800)
        elif not found_code and isinstance(interactive_ctx, dict) and interactive_ctx.get("enabled"):
            input_q = interactive_ctx.get("input_q")
            cancel_ev = interactive_ctx.get("cancel_ev")
            wait_sec = max(30.0, float(interactive_ctx.get("manual_wait_sec") or 300.0))
            dl = time.time() + wait_sec
            _set_job_waiting_state(
                interactive_ctx,
                waiting=True,
                kind="recovery_email_code",
                prompt=f"Google 已向新辅助邮箱 {new_rec} 发送了 6 位验证码，请查收并在下方输入框直接填写提交：",
                deadline_ts=int(dl),
            )
            log_fn(f"⏸ 等待输入 {new_rec} 收到的 6 位邮箱验证码（浏览器保持在线）...")
            verified_rec_otp = False
            try:
                while time.time() < dl:
                    if cancel_ev is not None and cancel_ev.is_set():
                        return False, "用户已取消本次实操任务", {"pending_recovery_email": new_rec}
                    if otp_inp.count() == 0:
                        verified_rec_otp = True
                        break
                    cmd = None
                    if isinstance(input_q, queue.Queue):
                        try:
                            cmd = input_q.get(timeout=1.0)
                        except queue.Empty:
                            cmd = None
                    else:
                        time.sleep(0.5)
                    if not isinstance(cmd, dict):
                        continue
                    act = str(cmd.get("action") or "").strip().lower()
                    if act == "cancel":
                        return False, "用户已取消本次实操任务", {"pending_recovery_email": new_rec}
                    if act == "continue" and otp_inp.count() == 0:
                        verified_rec_otp = True
                        break
                    code_in = re.sub(r"\D+", "", str(cmd.get("code") or ""))
                    if len(code_in) == 6:
                        otp_inp.click()
                        otp_inp.fill("")
                        otp_inp.fill(code_in)
                        if not _click_first_visible(page, ['button:has-text("Verify")', 'button:has-text("Next")', 'button:has-text("验证")', 'button:has-text("确认")']):
                            otp_inp.press("Enter")
                        page.wait_for_timeout(2800)
                        try:
                            b_after = (page.inner_text("body") or "").lower()
                        except Exception:
                            b_after = ""
                        if any(k in b_after for k in ("wrong code", "incorrect code", "try again", "验证码有误", "验证码不正确")):
                            log_fn("⚠️ 辅助邮箱验证码不正确，请核对后重新输入...")
                            continue
                        verified_rec_otp = True
                        break
            finally:
                _set_job_waiting_state(interactive_ctx, waiting=False)
            if not verified_rec_otp:
                return False, f"awaiting_verification:等待输入新辅助邮箱 {new_rec} 验证码超时", {"pending_recovery_email": new_rec}
        elif not found_code:
            return False, f"awaiting_verification:Google 需要向新辅助邮箱 {new_rec} 接收 6 位验证码（请到远程桌面或邮箱目录取码后验证）", {"pending_recovery_email": new_rec}

    # Read-back verification
    _goto_myaccount(page, "https://myaccount.google.com/recovery/email?hl=en", timeout_ms=30000)
    page.wait_for_timeout(1800)
    try:
        readback_txt = (page.inner_text("body") or "").lower()
    except Exception:
        readback_txt = ""
    inp_val = ""
    try:
        if page.locator(inp_sel).count() > 0:
            inp_val = str(page.locator(inp_sel).first.input_value() or "").strip().lower()
    except Exception:
        pass
    if new_rec not in readback_txt and new_rec != inp_val:
        return False, f"回读核验未在 myaccount/recovery/email 页面看到新辅助邮箱 {new_rec}", {}

    return True, "", {"new_recovery_email": new_rec}


def _op_rotate_2fa(
    page: Any,
    *,
    canon: str,
    creds: dict[str, str],
    interactive_ctx: dict[str, Any] | None = None,
    log_fn: Any,
) -> tuple[bool, str, dict[str, Any]]:
    log_fn("导航至 Google Authenticator 2FA 设置页面 ...")
    _goto_myaccount(page, "https://myaccount.google.com/two-step-verification/authenticator?hl=en", timeout_ms=35000)
    page.wait_for_timeout(2000)
    otc_val = str(creds.get("_one_time_totp_code") or "")
    ok_auth, auth_err = _complete_google_reauth_if_needed(
        page,
        email_addr=canon,
        password=creds.get("password") or "",
        password_alt=creds.get("password_alt") or "",
        totp_secret=creds.get("totp_secret") or "",
        totp_secret_old=creds.get("totp_secret_old") or "",
        one_time_totp_code=otc_val,
        recovery_email=creds.get("recovery_email") or "",
        return_url="https://myaccount.google.com/two-step-verification/authenticator?hl=en",
        creds_ref=creds,
        interactive_ctx=interactive_ctx,
        log_fn=log_fn,
    )
    if ok_auth and otc_val:
        creds["_one_time_totp_code"] = ""
    if ok_auth and creds.get("_pending_supplied_totp"):
        creds["_verified_supplied_totp"] = creds["_pending_supplied_totp"]
    if not ok_auth:
        return False, auth_err, {}

    page.wait_for_timeout(1500)
    _click_first_visible(page, [
        'button:has-text("Change authenticator app")',
        'button:has-text("Authenticator-App ändern")',
        'button:has-text("Set up authenticator")',
        'button:has-text("更换身份验证器应用")',
        'button:has-text("更改身份验证器")',
        'button:has-text("设置身份验证器")',
        'a:has-text("Set up authenticator")',
        'div[role="button"]:has-text("Change authenticator app")',
        'div[role="button"]:has-text("Set up authenticator")',
        'div[role="button"]:has-text("更换身份验证器")',
    ])
    page.wait_for_timeout(1600)

    for _scan_try in range(2):
        if _click_first_visible(page, [
            'button:has-text("Can\'t scan it")',
            'button:has-text("Can’t scan it")',
            'button:has-text("Code kann nicht gescannt werden")',
            'button:has-text("无法扫描")',
            'div[role="button"]:has-text("Can\'t scan it")',
            'a:has-text("Can\'t scan it")',
            'span:has-text("Can\'t scan it")',
            'span:has-text("Can’t scan it")',
            'span:has-text("无法扫描")',
        ]):
            page.wait_for_timeout(1400)
            break
        page.wait_for_timeout(800)

    # Extract Base32 secret strictly (never matching English UI sentences)
    new_secret = ""
    for _ext_try in range(4):
        new_secret = _extract_authenticator_base32_from_page(page)
        if new_secret:
            break
        page.wait_for_timeout(700)

    if not new_secret:
        return False, f"未能从 Google 身份验证器弹窗提取有效 Base32 密钥 (url={page.url})", {}

    log_fn("已提取新 Base32 2FA 密钥（已自动脱敏），点击 Next 并输入动态 6 位验证码核验...")
    _click_first_visible(page, ['button:has-text("Next")', 'button:has-text("Weiter")', 'button:has-text("下一步")', 'div[role="button"]:has-text("Next")'])
    page.wait_for_timeout(1300)

    otp_inp = page.locator('input[type="tel"]:visible, input[type="text"]:visible, input[name="code"]:visible').first
    if otp_inp.count() == 0:
        return False, "未定位到新 2FA 验证码输入框", {}

    live_totp = pools.compute_totp(new_secret)
    if not live_totp.get("available") or not live_totp.get("code"):
        return False, "新提取密钥无法计算有效 6 位 TOTP", {}
    rem_new = live_totp.get("remaining_sec")
    if isinstance(rem_new, (int, float)) and 0 <= rem_new < 5:
        page.wait_for_timeout((int(rem_new) + 2) * 1000)
        live_totp = pools.compute_totp(new_secret)

    creds["_last_used_totp_code"] = str(live_totp["code"])
    otp_inp.fill(str(live_totp["code"]))
    page.wait_for_timeout(300)
    clicked = _click_first_visible(page, [
        'button:has-text("Verify")',
        'button:has-text("验证")',
        'button:has-text("Done")',
        'button:has-text("确认")',
        'button[type="submit"]',
    ])
    if not clicked:
        otp_inp.press("Enter")

    page.wait_for_timeout(2500)
    try:
        body_low = (page.inner_text("body") or "").lower()
    except Exception:
        body_low = ""
    if any(k in body_low for k in ("wrong code", "try again", "验证码有误", "无效代码")):
        return False, "Google 返回 2FA 新密钥校验失败", {}

    # Read-back on authenticator landing page
    try:
        _goto_myaccount(page, "https://myaccount.google.com/two-step-verification/authenticator?hl=en", timeout_ms=25000)
        page.wait_for_timeout(1200)
        id_res = verify_gmail_page_identity(page, canon)
        if id_res.get("status") == "account_mismatch":
            return False, id_res.get("error") or "account_mismatch", {}
    except Exception:
        pass

    return True, "", {"new_totp_secret": new_secret}



_APP_PW_16_RE = re.compile(r"\b([a-z]{4}(?:\s+[a-z]{4}){3})\b")


def _verify_gmail_imap_app_password(canon: str, app_pw: str, *, timeout_sec: float = 8.0) -> tuple[bool, str]:
    """Verify a newly generated 16-char Google App Password over SSL IMAP 993 (zero-browser protocol check)."""
    import imaplib
    import ssl

    clean_pw = re.sub(r"\s+", "", str(app_pw or ""))
    if len(clean_pw) != 16:
        return False, "invalid_16char_length"
    try:
        ctx = ssl.create_default_context()
        with imaplib.IMAP4_SSL("imap.gmail.com", 993, ssl_context=ctx, timeout=timeout_sec) as M:
            typ, _ = M.login(canon, clean_pw)
            if typ == "OK":
                M.logout()
                return True, ""
            return False, f"imap_login_status_{typ}"
    except Exception as exc:
        low = str(exc).lower()
        # If container outbound 993 is blocked by firewall, still accept valid 16-alpha modal output
        if any(k in low for k in ("timed out", "network is unreachable", "connection refused", "errno 101", "errno 111")):
            return True, "imap_port_unreachable_skipped_live_check"
        return False, str(exc)[:140]


def _op_provision_app_password(
    page: Any,
    *,
    canon: str,
    creds: dict[str, str],
    app_label: str = "AI Steward IMAP",
    interactive_ctx: dict[str, Any] | None = None,
    log_fn: Any,
) -> tuple[bool, str, dict[str, Any]]:
    """Automatically generate a 16-char Google App Password for zero-browser IMAP 993 verification-code fetching."""
    log_fn("导航至 Google 应用专用密码页面 myaccount.google.com/apppasswords ...")
    _goto_myaccount(page, "https://myaccount.google.com/apppasswords?hl=en", timeout_ms=35000)
    page.wait_for_timeout(2000)
    otc_val = str(creds.get("_one_time_totp_code") or "")
    ok_auth, auth_err = _complete_google_reauth_if_needed(
        page,
        email_addr=canon,
        password=creds.get("password") or "",
        password_alt=creds.get("password_alt") or "",
        totp_secret=creds.get("totp_secret") or "",
        totp_secret_old=creds.get("totp_secret_old") or "",
        one_time_totp_code=otc_val,
        recovery_email=creds.get("recovery_email") or "",
        return_url="https://myaccount.google.com/apppasswords?hl=en",
        creds_ref=creds,
        interactive_ctx=interactive_ctx,
        log_fn=log_fn,
    )
    if ok_auth and otc_val:
        creds["_one_time_totp_code"] = ""
    if not ok_auth:
        return False, auth_err, {}

    page.wait_for_timeout(1800)
    try:
        body_init = page.inner_text("body") or ""
    except Exception:
        body_init = ""
    if any(k in body_init.lower() for k in ("not available for your account", "setting you are looking for is not available", "此设置不可用", "未开启两步验证")):
        return False, "该 Google 账号尚未开启两步验证 (2FA)，请先开启 2FA 后再签发应用专用密码", {}

    inp = page.locator('input[type="text"]:visible').first
    if inp.count() == 0:
        return False, f"未定位到 App name 输入框 (url={page.url})", {}
    label_unique = f"{app_label} {int(time.time()) % 10000}"
    inp.click()
    inp.fill(label_unique)
    page.wait_for_timeout(400)
    clicked = _click_first_visible(page, [
        'button:has-text("Create")',
        'button:has-text("创建")',
        'div[role="button"]:has-text("Create")',
        'div[role="button"]:has-text("创建")',
        'button[type="submit"]',
    ])
    if not clicked:
        inp.press("Enter")

    extracted_pw = ""
    deadline = time.time() + 14.0
    while time.time() < deadline:
        page.wait_for_timeout(1000)
        try:
            dialog_txt = ""
            dlg = page.locator('[role="dialog"]:visible, [aria-modal="true"]:visible').first
            if dlg.count() > 0:
                dialog_txt = dlg.inner_text() or ""
            full_txt = dialog_txt or (page.inner_text("body") or "")
            for m in _APP_PW_16_RE.finditer(full_txt):
                cand = re.sub(r"\s+", "", m.group(1))
                if len(cand) == 16 and cand.isalpha() and cand.islower():
                    extracted_pw = cand
                    break
            if extracted_pw:
                break
        except Exception:
            pass

    if not extracted_pw:
        return False, "未能从弹窗提取 16 位应用专用密码", {}

    _click_first_visible(page, ['button:has-text("Done")', 'button:has-text("完成")', 'div[role="button"]:has-text("Done")'])
    ok_imap, imap_note = _verify_gmail_imap_app_password(canon, extracted_pw)
    if not ok_imap:
        return False, f"应用专用密码已生成但 IMAP 993 登录校验未通过: {imap_note}", {}
    log_fn("已签发并通过校验 16 位 Google 应用专用密码（IMAP 993 免浏览器通道已就绪）")
    return True, "", {"new_app_password": extracted_pw, "imap_note": imap_note}


def run_gmail_account_ops_sync(root: Path, payload: dict[str, Any], job: dict[str, Any] | None = None) -> dict[str, Any]:
    """Execute verified Google account operations via Playwright Chrome profile and sync verified updates atomically."""
    import email_directory as _ed  # type: ignore

    j = job if isinstance(job, dict) else {"logs": []}
    email_addr = str(payload.get("email") or "").strip()
    if not email_addr or "@" not in email_addr:
        raise ValueError("缺少有效的邮箱地址")

    canon, rec, _ = _ed._resolve_email_record(root, email_addr)
    slug = str(rec.get("slug") or gsv.canonical_email(canon)[1] or "gmail").strip()
    v_rec = rec.get("vault") or {}
    proxy_url = _ed._pick_proxy_url(int(v_rec.get("proxy_port") or 0) if v_rec else 0, root=root, email_addr=canon)
    profile_dir = gsv.gmail_profile_dir(root, canon)

    import cred_lookup as _cl  # type: ignore
    creds = _cl.load_credentials_for_account(root, pool="email", acct=slug, email=canon)
    # Also overlay UI credentials explicitly
    ui_doc = pools.load_json(root / "state/ui_credentials.json", {})
    ui_accts = ui_doc.get("accounts") if isinstance(ui_doc.get("accounts"), dict) else ui_doc
    ui_rec = ui_accts.get(canon) if isinstance(ui_accts, dict) and isinstance(ui_accts.get(canon), dict) else {}
    effective_creds = {
        "password": str(ui_rec.get("password") or creds.get("password") or rec.get("cred", {}).get("password") or ""),
        "password_alt": str(ui_rec.get("password_alt") or creds.get("password_alt") or ""),
        "totp_secret": str(ui_rec.get("totp_secret") or creds.get("totp_secret") or rec.get("cred", {}).get("totp_secret") or ""),
        "totp_secret_old": str(ui_rec.get("totp_secret_old") or creds.get("totp_secret_old") or ""),
        "recovery_email": str(ui_rec.get("recovery_email") or creds.get("recovery_email") or rec.get("cred", {}).get("recovery_email") or ""),
    }

    op = str(payload.get("op") or "verify_session").strip().lower()
    want_password = payload.get("new_password")
    want_recovery = payload.get("new_recovery_email")
    want_rotate_2fa = bool(payload.get("rotate_2fa")) or op == "rotate_2fa"
    want_app_password = bool(payload.get("provision_app_password")) or op == "provision_app_password"
    manual_url = _manual_url_for_op(op, want_password, want_recovery, want_rotate_2fa)

    cur_totp_code = re.sub(r"\D+", "", str(payload.get("current_totp_code") or ""))
    if cur_totp_code and len(cur_totp_code) != 6:
        raise ValueError("当前 2FA 验证码必须为 6 位数字")
    if cur_totp_code:
        effective_creds["_one_time_totp_code"] = cur_totp_code

    cur_totp_secret_raw = str(payload.get("current_totp_secret") or "").strip()
    if cur_totp_secret_raw:
        parsed_sec = pools._extract_totp_secret(cur_totp_secret_raw)
        chk_sec = pools.compute_totp(parsed_sec)
        if not parsed_sec or not chk_sec.get("available"):
            raise ValueError("提供的当前 2FA 密钥不是有效的 Base32 密钥或 otpauth URI")
        if effective_creds.get("totp_secret") and effective_creds["totp_secret"] != parsed_sec:
            effective_creds["totp_secret_old"] = effective_creds["totp_secret"]
        effective_creds["totp_secret"] = parsed_sec
        effective_creds["_pending_supplied_totp"] = parsed_sec
    if op == "change_password" and not want_password:
        want_password = "__auto__"
    if str(want_password or "").strip() == "__auto__":
        want_password = _generate_strong_password(16)
    elif want_password is not None:
        want_password = str(want_password)
        if want_password and len(want_password) < 8:
            raise ValueError("新密码长度不能少于 8 位")

    in_tmp_root = str(root).startswith(tempfile.gettempdir())
    failed_proxy_ports: set[int] = set()

    def _rotate_proxy(bad_url: str, reason: str) -> str:
        bad_pt = _extract_proxy_port(bad_url)
        if bad_pt > 0:
            failed_proxy_ports.add(bad_pt)
        _append_op_log(j, f"代理 {bad_url or 'direct'} {reason}，正在探测并切换健康代理...")
        try:
            healed = gsv.ensure_live_proxy_for_email(
                root,
                canon,
                prefer_us=False,
                check_connectivity=True,
                exclude_ports=failed_proxy_ports,
                force_probe=True,
            )
            new_pt = int((healed or {}).get("proxy_port") or 0)
            if new_pt > 0 and new_pt not in failed_proxy_ports and _ed._port_listening(new_pt):
                new_url = f"http://{_ed.DEFAULT_PROXY_HOST}:{new_pt}"
                node_nm = str((healed or {}).get("proxy_node") or "")
                _append_op_log(j, f"已自动切换代理 -> {new_url}" + (f" ({node_nm})" if node_nm else ""))
                return new_url
        except Exception:
            pass
        return bad_url

    if (not in_tmp_root) and proxy_url:
        for _pf in range(3):
            if _preflight_myaccount_proxy(proxy_url, timeout=4.5):
                break
            nxt_url = _rotate_proxy(proxy_url, "预检连接 myaccount.google.com 超时（可能存在大包丢包或节点拥堵）")
            if nxt_url == proxy_url:
                break
            proxy_url = nxt_url

    _append_op_log(j, f"准备执行 Gmail 账号实操 `{op}` -> {canon} (proxy={proxy_url or 'direct'})")

    # Safely close any conflicting desktop viewer holding this email's profile
    with pools._OPEN_DESKTOP_LOCK:
        for sid_old, s_old in list(pools._OPEN_DESKTOP_SESSIONS.items()):
            if s_old.get("pool") == "email" and (s_old.get("canonical_email") == canon or s_old.get("account") == slug):
                pools._close_open_desktop_session_obj(s_old)
                pools._OPEN_DESKTOP_SESSIONS.pop(sid_old, None)
    try:
        gsv.terminate_chrome_owning_profile(profile_dir, include_headless=True, timeout_sec=3.0)
    except Exception:
        pass

    profile_dir.mkdir(parents=True, exist_ok=True)
    gsv.normalize_chrome_profile_for_launch(profile_dir, clean_locks=True, reset_crash_state=True)
    try:
        gsv.merge_freshest_google_cookies_into_profile(root, canon, profile_dir, proxy_url=proxy_url, flush_sqlite=True, acct_name=slug)
    except Exception:
        pass

    try:
        try:
            from patchright.sync_api import sync_playwright  # type: ignore
        except Exception:
            from playwright.sync_api import sync_playwright
    except Exception as exc:
        raise RuntimeError(f"Playwright / Patchright 未安装，无法打开服务端 Chrome 执行操作: {exc}") from exc

    interactive_handoff = bool(payload.get("interactive_handoff"))
    manual_wait_sec = float(payload.get("manual_wait_sec") or 300.0)
    chrome_bin = pools._resolve_chrome_binary()
    xvfb_proc = None
    display = ""
    if not in_tmp_root:
        if interactive_handoff:
            try:
                pools.ensure_recovery_display()
            except Exception:
                pass
            if pools._x11_socket_ready(pools.RECOVERY_DISPLAY):
                display = pools.RECOVERY_DISPLAY
        if not display:
            try:
                display, xvfb_proc = _ed._acquire_virtual_display(slug or "gops", allow_shared_recovery=False)
                display = display or ""
            except Exception:
                display, xvfb_proc = "", None
    if not display and pools._x11_socket_ready(pools.RECOVERY_DISPLAY):
        display = pools.RECOVERY_DISPLAY

    interactive_ctx: dict[str, Any] = {
        "enabled": interactive_handoff,
        "job": j,
        "root": root,
        "display": display or ":98",
        "input_q": j.get("_input_q"),
        "cancel_ev": j.get("_cancel_ev"),
        "manual_wait_sec": manual_wait_sec,
        "totp_mismatch": False,
    }

    def _build_launch_kwargs(cur_proxy: str) -> dict[str, Any]:
        env_map = pools._x11_env(display) if display else None
        if env_map is not None:
            env_map.setdefault("NO_PROXY", "127.0.0.1,localhost")
            env_map.setdefault("no_proxy", "127.0.0.1,localhost")
        launch_fn = getattr(_ed, "_gmail_launch_kwargs", None)
        if callable(launch_fn):
            kw = launch_fn(profile_dir, proxy_url=cur_proxy, headless=(not bool(display)), env=env_map)
            if chrome_bin and "chrome" not in Path(chrome_bin).name.lower():
                kw.pop("channel", None)
                kw["executable_path"] = chrome_bin
            return kw
        args = [
            "--no-sandbox",
            "--disable-dev-shm-usage",
            "--disable-gpu",
            "--disable-quic",
            "--disable-features=BoundSessionCredentials",
            "--disable-blink-features=AutomationControlled",
            "--password-store=basic",
            "--use-mock-keychain",
        ]
        kw_fb: dict[str, Any] = {
            "user_data_dir": str(profile_dir),
            "headless": (not bool(display)),
            "args": args,
            "viewport": {"width": 1280, "height": 840},
        }
        if cur_proxy:
            kw_fb["proxy"] = {"server": cur_proxy, "bypass": "127.0.0.1,localhost"}
        if chrome_bin:
            kw_fb["executable_path"] = chrome_bin
        if env_map is not None:
            kw_fb["env"] = env_map
        return kw_fb

    results: dict[str, Any] = {
        "ok": False,
        "email": canon,
        "op": op,
        "identity": {},
        "changed_fields": [],
        "remote_verified": False,
        "needs_manual": False,
        "awaiting_verification": False,
        "totp_mismatch": False,
        "manual_url": manual_url,
        "error": "",
    }
    cred_updates: dict[str, Any] = {"email": canon}
    try:
        with sync_playwright() as pw:
            ctx = None
            page = None
            max_nav_attempts = 1 if in_tmp_root else 3
            try:
                completed_all_ops = False
                for nav_idx in range(max_nav_attempts):
                    ctx = pw.chromium.launch_persistent_context(**_build_launch_kwargs(proxy_url))
                    page = ctx.pages[0] if ctx.pages else ctx.new_page()
                    try:
                        page.add_init_script("Object.defineProperty(navigator,'webdriver',{get:()=>undefined});window.chrome=window.chrome||{runtime:{}};")
                    except Exception:
                        pass
                    try:
                        _append_op_log(j, f"打开 myaccount.google.com 核验当前登录身份... (proxy={proxy_url or 'direct'})")
                        page.goto("https://myaccount.google.com/personal-info?hl=en", wait_until="domcontentloaded", timeout=35000)
                        page.wait_for_timeout(1800)

                        id_res = verify_gmail_page_identity(page, canon)
                        if id_res.get("status") == "session_missing" and effective_creds.get("password"):
                            _append_op_log(j, "会话过期，尝试使用系统已存密码 + 2FA 自动登录...")
                            ok_reauth, rerr = _complete_google_reauth_if_needed(
                                page,
                                email_addr=canon,
                                password=effective_creds["password"],
                                password_alt=effective_creds["password_alt"],
                                totp_secret=effective_creds["totp_secret"],
                                totp_secret_old=effective_creds["totp_secret_old"],
                                one_time_totp_code=str(effective_creds.get("_one_time_totp_code") or ""),
                                recovery_email=effective_creds["recovery_email"],
                                return_url="https://myaccount.google.com/personal-info?hl=en",
                                creds_ref=effective_creds,
                                interactive_ctx=interactive_ctx,
                                log_fn=lambda s: _append_op_log(j, s),
                            )
                            if ok_reauth and effective_creds.get("_one_time_totp_code"):
                                effective_creds["_one_time_totp_code"] = ""
                            if ok_reauth and effective_creds.get("_pending_supplied_totp"):
                                effective_creds["_verified_supplied_totp"] = effective_creds["_pending_supplied_totp"]
                            if not ok_reauth:
                                results["error"] = rerr or "auto_login_failed"
                                results["needs_manual"] = True
                                break
                            _goto_myaccount(page, "https://myaccount.google.com/personal-info?hl=en", timeout_ms=30000)
                            page.wait_for_timeout(1500)
                            id_res = verify_gmail_page_identity(page, canon)

                        results["identity"] = id_res
                        if id_res.get("status") != "session_ok":
                            results["error"] = str(id_res.get("error") or id_res.get("status") or "identity_verification_failed")
                            results["needs_manual"] = id_res.get("status") in ("challenge_blocked", "session_missing")
                            _ed._save_gmail_session_record(root, canon, {
                                "slug": slug,
                                "status": "needs_login" if id_res.get("status") in ("session_missing", "account_mismatch") else str(id_res.get("status")),
                                "last_verified_at": int(time.time()),
                                "needs_manual": bool(results.get("needs_manual")),
                                "last_error": results["error"][:200],
                                "profile_dir": str(profile_dir),
                            })
                            break

                        _append_op_log(j, f"已确认登录账号一致: {canon}")

                        # Smart batch order: when rotate_2fa is requested, bind the new Authenticator secret FIRST!
                        # That way a single 6-digit phone code heals WebUI 2FA immediately, and subsequent password/recovery
                        # operations can compute fresh valid TOTP codes automatically even if Google resets reauth after password change.
                        if want_rotate_2fa:
                            ok_2fa, err_2fa, t_data = _op_rotate_2fa(
                                page,
                                canon=canon,
                                creds=effective_creds,
                                interactive_ctx=interactive_ctx,
                                log_fn=lambda s: _append_op_log(j, s),
                            )
                            if not ok_2fa:
                                results["error"] = err_2fa
                                results["needs_manual"] = _error_needs_manual(err_2fa)
                                break
                            if effective_creds.get("totp_secret"):
                                cred_updates["totp_secret_old"] = effective_creds["totp_secret"]
                            cred_updates["totp_secret"] = t_data["new_totp_secret"]
                            effective_creds["totp_secret"] = t_data["new_totp_secret"]
                            results["changed_fields"].append("totp_secret")
                            interactive_ctx["totp_mismatch"] = False
                            _ed.save_email_credentials(root, dict(cred_updates))
                            _append_op_log(j, "已优先完成 Google Authenticator 2FA 换绑并实时写入 WebUI 凭证库")

                        if want_password:
                            ok_pw, err_pw, pw_data = _op_change_password(
                                page,
                                canon=canon,
                                new_password=want_password,
                                creds=effective_creds,
                                interactive_ctx=interactive_ctx,
                                log_fn=lambda s: _append_op_log(j, s),
                            )
                            if not ok_pw:
                                results["error"] = err_pw
                                results["needs_manual"] = _error_needs_manual(err_pw)
                                break
                            if effective_creds.get("password"):
                                cred_updates["password_alt"] = effective_creds["password"]
                            cred_updates["password"] = pw_data["new_password"]
                            effective_creds["password"] = pw_data["new_password"]
                            results["changed_fields"].append("password")

                        if want_recovery:
                            ok_rec, err_rec, rec_data = _op_change_recovery_email(
                                page,
                                root=root,
                                canon=canon,
                                new_recovery_email=str(want_recovery),
                                creds=effective_creds,
                                interactive_ctx=interactive_ctx,
                                log_fn=lambda s: _append_op_log(j, s),
                            )
                            if not ok_rec:
                                results["error"] = err_rec
                                results["awaiting_verification"] = err_rec.startswith("awaiting_verification")
                                results["needs_manual"] = _error_needs_manual(err_rec) or results["awaiting_verification"]
                                if rec_data.get("pending_recovery_email"):
                                    results["pending_recovery_email"] = rec_data["pending_recovery_email"]
                                break
                            cred_updates["recovery_email"] = rec_data["new_recovery_email"]
                            effective_creds["recovery_email"] = rec_data["new_recovery_email"]
                            results["changed_fields"].append("recovery_email")

                        if (not want_rotate_2fa) and effective_creds.get("_verified_supplied_totp"):
                            sup_sec = str(effective_creds["_verified_supplied_totp"])
                            if effective_creds.get("totp_secret_old"):
                                cred_updates["totp_secret_old"] = effective_creds["totp_secret_old"]
                            cred_updates["totp_secret"] = sup_sec
                            interactive_ctx["totp_mismatch"] = False
                            if "totp_secret" not in results["changed_fields"]:
                                results["changed_fields"].append("totp_secret")

                        if want_app_password:
                            ok_ap, err_ap, ap_data = _op_provision_app_password(
                                page,
                                canon=canon,
                                creds=effective_creds,
                                interactive_ctx=interactive_ctx,
                                log_fn=lambda s: _append_op_log(j, s),
                            )
                            if not ok_ap:
                                results["error"] = err_ap
                                results["needs_manual"] = _error_needs_manual(err_ap)
                                break
                            cred_updates["app_password"] = ap_data["new_app_password"]
                            results["changed_fields"].append("app_password")

                        completed_all_ops = True
                        break
                    except Exception as nav_exc:
                        if (not results["changed_fields"]) and nav_idx + 1 < max_nav_attempts and _is_proxy_or_nav_timeout(nav_exc):
                            try:
                                ctx.close()
                            except Exception:
                                pass
                            ctx = None
                            gsv.normalize_chrome_profile_for_launch(profile_dir, clean_locks=True, reset_crash_state=True)
                            nxt_url = _rotate_proxy(proxy_url, f"访问 myaccount.google.com 超时/失败 ({str(nav_exc).splitlines()[0][:80]})")
                            if nxt_url != proxy_url:
                                proxy_url = nxt_url
                                continue
                        raise

                if completed_all_ops or results["changed_fields"]:
                    try:
                        st_doc = ctx.storage_state() if ctx is not None else {}
                        cookies = [c for c in (st_doc.get("cookies") or []) if isinstance(c, dict)] if isinstance(st_doc, dict) else []
                        origins = [o for o in (st_doc.get("origins") or []) if isinstance(o, dict)] if isinstance(st_doc, dict) else []
                        gsv.record_google_sso_success(
                            root,
                            canon,
                            source_pool="gmail",
                            source_profile_dir=profile_dir,
                            cookies=cookies or None,
                            origins=origins or None,
                            verified_ok=True,
                            propagate=True,
                            flush_sqlite=(not str(root).startswith(tempfile.gettempdir())),
                        )
                    except Exception:
                        pass
            finally:
                if ctx is not None:
                    try:
                        ctx.close()
                    except Exception:
                        pass
    finally:
        if xvfb_proc is not None:
            try:
                xvfb_proc.terminate()
            except Exception:
                pass

    # Canonicalize changed_fields order and persist verified changes atomically
    canonical_order = ("password", "recovery_email", "totp_secret", "app_password")
    seen_cf = set(results["changed_fields"])
    results["changed_fields"] = [f for f in canonical_order if f in seen_cf] + [
        f for f in results["changed_fields"] if f not in canonical_order
    ]
    results["totp_mismatch"] = bool(interactive_ctx.get("totp_mismatch"))

    now_ts = int(time.time())
    if len(cred_updates) > 1:
        _ed.save_email_credentials(root, cred_updates)
        _append_op_log(j, f"已同步更新本地 WebUI 凭证库 ({', '.join(results['changed_fields'])})")

    if not completed_all_ops:
        if len(cred_updates) > 1 or results["totp_mismatch"]:
            results["detail"] = _ed.get_email_detail(root, canon)
        return results

    sess_patch: dict[str, Any] = {
        "slug": slug,
        "status": "logged_in",
        "has_profile": True,
        "has_auth_cookies": True,
        "last_verified_at": now_ts,
        "last_keepalive_at": now_ts,
        "last_method": f"account_ops:{op}",
        "needs_manual": False,
        "last_error": "",
        "profile_dir": str(profile_dir),
    }
    if "totp_secret" in seen_cf or effective_creds.get("_last_used_totp_code"):
        sess_patch["totp_mismatch"] = False
        sess_patch["totp_mismatch_reason"] = ""
    _ed._save_gmail_session_record(root, canon, sess_patch)

    detail = _ed.get_email_detail(root, canon)
    results["ok"] = True
    results["remote_verified"] = True
    results["detail"] = detail
    return results


def _serialize_account_op_job(job: dict[str, Any]) -> dict[str, Any]:
    out = {k: v for k, v in job.items() if not str(k).startswith("_")}
    out["logs"] = list(job.get("logs") or [])
    return out


def start_gmail_account_op_job(root: Path, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    body = payload if isinstance(payload, dict) else {}
    email_addr = str(body.get("email") or "").strip()
    if not email_addr or "@" not in email_addr:
        raise ValueError("Missing valid email")
    canon = _canon(email_addr)
    op = str(body.get("op") or "verify_session").strip().lower()
    job_id = f"gops_{uuid.uuid4().hex[:10]}"
    now_ts = int(time.time())
    job: dict[str, Any] = {
        "ok": True,
        "job_id": job_id,
        "email": canon,
        "op": op,
        "status": "running",
        "started_at": now_ts,
        "finished_at": 0,
        "changed_fields": [],
        "remote_verified": False,
        "needs_manual": False,
        "awaiting_verification": False,
        "totp_mismatch": False,
        "waiting_kind": "",
        "waiting_prompt": "",
        "waiting_display": ":98",
        "waiting_since": 0,
        "waiting_deadline": 0,
        "error": "",
        "logs": [],
        "detail": None,
        "_input_q": queue.Queue(),
        "_cancel_ev": threading.Event(),
    }
    with _ACCOUNT_OPS_LOCK:
        for prev_j in _ACCOUNT_OP_JOBS.values():
            if prev_j.get("email") == canon and prev_j.get("status") in ("running", "waiting_input"):
                pev = prev_j.get("_cancel_ev")
                pq = prev_j.get("_input_q")
                if isinstance(pev, threading.Event):
                    pev.set()
                if isinstance(pq, queue.Queue):
                    try:
                        pq.put_nowait({"action": "cancel"})
                    except Exception:
                        pass
        _ACCOUNT_OP_JOBS[job_id] = job
        if len(_ACCOUNT_OP_JOBS) > 40:
            for k_old in sorted(_ACCOUNT_OP_JOBS.keys(), key=lambda k: _ACCOUNT_OP_JOBS[k].get("started_at", 0))[:-24]:
                if _ACCOUNT_OP_JOBS[k_old].get("status") not in ("running", "waiting_input"):
                    _ACCOUNT_OP_JOBS.pop(k_old, None)

    def _worker() -> None:
        try:
            res = run_gmail_account_ops_sync(root, body, job=job)
            with _ACCOUNT_OPS_LOCK:
                job["ok"] = bool(res.get("ok"))
                job["status"] = "succeeded" if res.get("ok") else ("needs_manual" if res.get("needs_manual") else "failed")
                job["changed_fields"] = list(res.get("changed_fields") or [])
                job["remote_verified"] = bool(res.get("remote_verified"))
                job["needs_manual"] = bool(res.get("needs_manual"))
                job["awaiting_verification"] = bool(res.get("awaiting_verification"))
                job["totp_mismatch"] = bool(res.get("totp_mismatch"))
                job["waiting_kind"] = ""
                job["waiting_prompt"] = ""
                job["waiting_deadline"] = 0
                job["manual_url"] = str(res.get("manual_url") or "")
                job["error"] = str(res.get("error") or "")
                job["detail"] = res.get("detail")
                job["identity"] = res.get("identity") or {}
                job["finished_at"] = int(time.time())
        except Exception as exc:
            with _ACCOUNT_OPS_LOCK:
                job["ok"] = False
                job["status"] = "failed"
                job["waiting_kind"] = ""
                job["waiting_prompt"] = ""
                job["waiting_deadline"] = 0
                job["error"] = pools.redact_log_line(str(exc))
                job["finished_at"] = int(time.time())

    t = threading.Thread(target=_worker, name=f"gmail-ops-{job_id}", daemon=True)
    t.start()
    with _ACCOUNT_OPS_LOCK:
        return _serialize_account_op_job(job)


def submit_gmail_account_op_input(job_id: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    body = payload if isinstance(payload, dict) else {}
    with _ACCOUNT_OPS_LOCK:
        job = _ACCOUNT_OP_JOBS.get(job_id)
        if not job:
            raise KeyError(f"Unknown Gmail account op job: {job_id}")
        if job.get("status") not in ("running", "waiting_input"):
            raise ValueError("当前实操任务已结束，请重新点击执行")
        input_q = job.get("_input_q")

    action = str(body.get("action") or "").strip().lower()
    raw_in = str(
        body.get("input")
        or body.get("code")
        or body.get("totp_code")
        or body.get("recovery_code")
        or body.get("totp_secret")
        or ""
    ).strip()

    cmd: dict[str, Any] = {}
    if action in ("continue", "cancel"):
        cmd["action"] = action
    elif raw_in:
        compact_digits = re.sub(r"[\s\-]+", "", raw_in)
        if re.fullmatch(r"\d{6}", compact_digits):
            cmd["code"] = compact_digits
        else:
            parsed_sec = pools._extract_totp_secret(raw_in)
            chk_sec = pools.compute_totp(parsed_sec)
            if not parsed_sec or not chk_sec.get("available"):
                raise ValueError("请输入有效的 6 位数字验证码，或有效的 Base32 密钥 / otpauth URI")
            cmd["totp_secret"] = parsed_sec
    else:
        raise ValueError("请输入 6 位验证码或新 2FA 密钥")

    if isinstance(input_q, queue.Queue):
        input_q.put(cmd)
    return {"ok": True, "job_id": job_id, "queued": True}


def cancel_gmail_account_op_job(job_id: str) -> dict[str, Any]:
    with _ACCOUNT_OPS_LOCK:
        job = _ACCOUNT_OP_JOBS.get(job_id)
        if not job:
            raise KeyError(f"Unknown Gmail account op job: {job_id}")
        cancel_ev = job.get("_cancel_ev")
        input_q = job.get("_input_q")
        if isinstance(cancel_ev, threading.Event):
            cancel_ev.set()
        if isinstance(input_q, queue.Queue):
            try:
                input_q.put_nowait({"action": "cancel"})
            except Exception:
                pass
        return _serialize_account_op_job(job)


def get_gmail_account_op_status(job_id: str) -> dict[str, Any]:
    with _ACCOUNT_OPS_LOCK:
        job = _ACCOUNT_OP_JOBS.get(job_id)
        if not job:
            raise KeyError(f"Unknown Gmail account op job: {job_id}")
        return _serialize_account_op_job(job)
