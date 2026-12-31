#!/usr/bin/env python3
"""Unified 5-step remote-desktop auto-login & human-takeover state machine.

States (in order):
  1. starting_desktop  - acquire per-profile mutex, ensure Xvfb (:98), hydrate profile/proxy, launch or attach Chrome
  2. auto_stepping     - Playwright over CDP drives URL navigation, cookie banners, Google SSO, exact-match
                         multi-language onboarding buttons, and privacy/terms scrolling (never substring "close")
  3. needs_human       - pause auto-stepping strictly on phone verification, SMS/OTP, 2FA, CAPTCHA, security
                         challenges, account mismatch, or stalled manual login; raise window + emit takeover banner
  4. verifying         - check platform completion signals (DOM + API HTTP 200 for Kaggle; live workspace +
                         Google auth for Colab; reusable auth checks for all other pools) and write state atomically
  5. auto_teardown     - close Chrome cleanly, release per-profile lock & temp clones on completion/cancel/idle timeout

Terminal statuses attached after teardown/completion:
  verified | cancelled | failed | closed
"""
from __future__ import annotations

import base64
import collections
import fcntl
import hashlib
import http.server
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

_THIS_UI_DIR = str(Path(__file__).resolve().parent)
if _THIS_UI_DIR not in sys.path:
    sys.path.insert(0, _THIS_UI_DIR)
import freefall_desktop_bridge as ffb  # noqa: E402
_SHARED_BOTS_DIR = str(Path(__file__).resolve().parent.parent / "bots/shared")
if _SHARED_BOTS_DIR not in sys.path:
    sys.path.insert(0, _SHARED_BOTS_DIR)

import cred_lookup as _cred_lookup  # noqa: E402
import google_sso_vault as gsv  # noqa: E402
import google_web_sso as gws  # noqa: E402

FLOW_STATES = (
    "starting_desktop",
    "auto_stepping",
    "needs_human",
    "verifying",
    "auto_teardown",
)
TERMINAL_FLOW_STATES = frozenset({"verified", "cancelled", "failed", "closed"})
DEFAULT_IDLE_TIMEOUT_SEC = 600
VERIFIED_TEARDOWN_GRACE_SEC = 5
MAX_AUTO_STEP_ROUNDS = 24
MAX_FLOW_HISTORY = 48
JANITOR_INTERVAL_SEC = 30.0

PLATFORM_ADAPTERS: dict[str, dict[str, Any]] = {
    "kaggle": {
        "pool": "google-media",
        "label": "Kaggle 登录",
        "target_url": "https://www.kaggle.com/settings/account",
        "ready_hosts": ("kaggle.com",),
        "login_hosts": ("kaggle.com/account/login", "accounts.google.com"),
        "pause_on_2fa": True,
    },
    "colab": {
        "pool": "google-media",
        "label": "Colab 登录 / GPU 核验",
        "target_url": "https://colab.research.google.com/?hl=en",
        "ready_hosts": ("colab.research.google.com",),
        "login_hosts": ("accounts.google.com",),
        "pause_on_2fa": True,
    },
    "flow": {
        "pool": "google-media",
        "label": "Google Flow 登录",
        "target_url": "https://labs.google/fx/tools/flow",
        "ready_hosts": ("labs.google", "flow.google.com"),
        "login_hosts": ("accounts.google.com",),
        "pause_on_2fa": True,
    },
    "email": {
        "pool": "email",
        "label": "Gmail 邮箱登录",
        "target_url": "https://mail.google.com/mail/u/0/#inbox",
        "ready_hosts": ("mail.google.com", "myaccount.google.com"),
        "login_hosts": ("accounts.google.com",),
        "pause_on_2fa": True,
    },
    "gemini-web": {
        "pool": "gemini-web",
        "label": "Gemini Web 登录",
        "target_url": "https://gemini.google.com/app",
        "ready_hosts": ("gemini.google.com",),
        "login_hosts": ("accounts.google.com",),
        "pause_on_2fa": True,
    },
    "google-web": {
        "pool": "google-web",
        "label": "Google AI Mode 登录",
        "target_url": "https://www.google.com/search?udm=50&hl=en",
        "ready_hosts": ("www.google.com", "google.com"),
        "login_hosts": ("accounts.google.com",),
        "pause_on_2fa": True,
    },
    "chatgpt-web": {
        "pool": "chatgpt-web",
        "label": "ChatGPT Web 登录",
        "target_url": "https://chatgpt.com/",
        "ready_hosts": ("chatgpt.com",),
        "login_hosts": ("auth.openai.com", "accounts.google.com"),
        "pause_on_2fa": True,
    },
    "deepseek-web": {
        "pool": "deepseek-web",
        "label": "DeepSeek Web 登录",
        "target_url": "https://chat.deepseek.com/",
        "ready_hosts": ("chat.deepseek.com",),
        "login_hosts": ("chat.deepseek.com/sign_in", "accounts.google.com"),
        "pause_on_2fa": True,
    },
    "aistudio": {
        "pool": "aistudio",
        "label": "Google AI Studio 登录 / API Key 提取",
        "target_url": "https://aistudio.google.com/apikey",
        "ready_hosts": ("aistudio.google.com",),
        "login_hosts": ("accounts.google.com",),
        "pause_on_2fa": True,
    },
    "onemin": {
        "pool": "onemin",
        "label": "1min.AI 登录 / 每日免费积分",
        "target_url": "https://app.1min.ai/",
        "ready_hosts": ("app.1min.ai", "1min.ai"),
        "login_hosts": ("app.1min.ai/login", "accounts.google.com"),
        "pause_on_2fa": True,
    },
    "apinex": {
        "pool": "apinex",
        "label": "APInex 登录 / 免费网关 Key 提取",
        "target_url": "https://apinex.bond/login",
        "ready_hosts": ("apinex.bond",),
        "login_hosts": ("apinex.bond/login", "accounts.google.com"),
        "pause_on_2fa": True,
    },
    "zemith": {
        "pool": "zemith",
        "label": "Zemith 登录 / 每日 1100 积分",
        "target_url": "https://www.zemith.com/app",
        "ready_hosts": ("www.zemith.com", "zemith.com"),
        "login_hosts": ("accounts.google.com",),
        "pause_on_2fa": True,
    },
    "parallax": {
        "pool": "parallax",
        "label": "Parallax 登录 / 每日免费额度",
        "target_url": "https://parallax.kr/signin",
        "ready_hosts": ("parallax.kr", "www.parallax.kr"),
        "login_hosts": ("parallax.kr/signin", "parallax.kr/signup", "accounts.google.com"),
        "pause_on_2fa": True,
    },
    "overchat": {
        "pool": "overchat",
        "label": "Overchat AI 登录 / 每日免费积分",
        "target_url": "https://overchat.ai/web/",
        "ready_hosts": ("overchat.ai", "www.overchat.ai"),
        "login_hosts": ("accounts.google.com",),
        "pause_on_2fa": True,
    },
    "claude": {
        "pool": "claude",
        "label": "Claude 登录",
        "target_url": "https://claude.ai/",
        "ready_hosts": ("claude.ai",),
        "login_hosts": ("claude.ai/login", "accounts.google.com"),
        "pause_on_2fa": True,
    },
    "cursor": {
        "pool": "cursor",
        "label": "Cursor 登录",
        "target_url": "https://cursor.com/dashboard",
        "ready_hosts": ("cursor.com",),
        "login_hosts": ("authenticator.cursor.sh", "accounts.google.com"),
        "pause_on_2fa": True,
    },
    "workbuddy": {
        "pool": "workbuddy",
        "label": "WorkBuddy 登录",
        "target_url": "https://www.codebuddy.ai/",
        "ready_hosts": ("codebuddy.ai",),
        "login_hosts": ("accounts.google.com",),
        "pause_on_2fa": True,
    },
    "google_account": {
        "pool": "antigravity",
        "label": "Google 账号登录 / 邮箱优先打开",
        "target_url": "https://myaccount.google.com/",
        "ready_hosts": ("myaccount.google.com",),
        "login_hosts": ("accounts.google.com",),
        "pause_on_2fa": True,
    },
    "antigravity": {
        "pool": "antigravity",
        "label": "Antigravity Google OAuth 登录",
        "target_url": "https://accounts.google.com/o/oauth2/v2/auth",
        "ready_hosts": ("127.0.0.1", "localhost", "antigravity.google"),
        "login_hosts": ("accounts.google.com",),
        "pause_on_2fa": True,
    },
    "default": {
        "pool": "",
        "label": "通用账号自动登录",
        "target_url": "https://accounts.google.com/",
        "ready_hosts": (),
        "login_hosts": ("accounts.google.com",),
        "pause_on_2fa": True,
    },
}

# Strictly reject destructive / dismissal labels — explicitly including "close"
FORBIDDEN_BUTTON_SUBSTRINGS = (
    "close",
    "cancel",
    "delete",
    "remove",
    "deactivate",
    "sign out",
    "log out",
    "logout",
    "disconnect",
    "revoke",
    "verify phone",
    "send code",
    "resend",
    "fechar",
    "cancelar",
    "excluir",
    "sair",
    "desconectar",
    "cerrar",
    "eliminar",
    "salir",
    "fermer",
    "annuler",
    "supprimer",
    "schließen",
    "abbrechen",
    "关闭",
    "取消",
    "删除",
    "退出",
    "注销",
    "移除",
    "发送验证码",
    "验证手机号",
)

PRE_LOGIN_BUTTON_EXACT = frozenset({
    "log in",
    "login",
    "sign in",
    "signin",
    "get started",
    "登录",
    "로그인",
})

SSO_BUTTON_EXACT = frozenset({
    "sign in with google",
    "continue with google",
    "log in with google",
    "login with google",
    "sign up with google",
    "fazer login com o google",
    "continuar com o google",
    "entrar com o google",
    "iniciar sesión con google",
    "iniciar sesion con google",
    "continuar con google",
    "se connecter avec google",
    "continuer avec google",
    "mit google anmelden",
    "weiter mit google",
    "使用 google 账号登录",
    "使用google账号登录",
    "通过 google 登录",
    "用 google 继续",
    "使用 google 继续",
    "google 登录",
})

CONSENT_BUTTON_EXACT = frozenset({
    # Cookie banners
    "ok, got it",
    "got it",
    "accept",
    "accept all",
    "accept cookies",
    "accept all cookies",
    "allow all",
    "allow cookies",
    "ok",
    "i agree",
    "agree",
    "agree & continue",
    "agree and continue",
    "aceitar",
    "aceitar tudo",
    "aceitar todos",
    "concordo",
    "concordar",
    "aceptar",
    "aceptar todo",
    "aceptar todas",
    "de acuerdo",
    "accepter",
    "tout accepter",
    "j'accepte",
    "akzeptieren",
    "alle akzeptieren",
    "zustimmen",
    "同意",
    "接受",
    "接受全部",
    "全部接受",
    "我知道了",
    "知道了",
    "好的",
    # Multi-language onboarding / Google SSO consent
    "next",
    "create account",
    "create kaggle account",
    "continue",
    "confirm",
    "allow",
    "i understand",
    "done",
    "finish",
    "skip",
    "not now",
    "maybe later",
    "proceed",
    "continue to kaggle",
    "continue to colab",
    "no thanks",
    "avançar",
    "avancar",
    "continuar",
    "concluir",
    "confirmar",
    "permitir",
    "entendi",
    "pular",
    "agora não",
    "agora nao",
    "pronto",
    "siguiente",
    "finalizar",
    "listo",
    "omitir",
    "ahora no",
    "suivant",
    "continuer",
    "terminer",
    "confirmer",
    "autoriser",
    "ignorer",
    "pas maintenant",
    "weiter",
    "fortfahren",
    "bestätigen",
    "zulassen",
    "fertig",
    "überspringen",
    "jetzt nicht",
    "下一步",
    "继续",
    "继续使用",
    "继续前往",
    "继续前往kaggle",
    "继续前往 colab",
    "确认",
    "允许",
    "完成",
    "跳过",
    "暂不",
    "以后再说",
    "我了解",
    "authorize",
    "grant access",
    "授权",
    "允许访问",
})

HUMAN_REASON_BANNERS: dict[str, str] = {
    "phone_verify": "请在远程桌面完成手机号验证（点击 Phone verification / 输入手机号并接收短信验证码），完成后系统将自动核验并写回账号池。",
    "sms_otp": "检测到 SMS / 邮箱验证码步骤，请在远程桌面输入验证码；验证通过后系统将自动核验并写回状态。",
    "two_factor": "检测到 2FA / 两步验证步骤，请在远程桌面完成验证（若账号存有 TOTP，也可点击下方「填2FA」按钮）；完成后自动核验。",
    "captcha": "检测到 CAPTCHA / 人机验证，请在远程桌面手动完成拼图或勾选；通过后自动继续。",
    "security_challenge": "检测到 Google 安全挑战（确认本人 / Passkey / 二维码 / 设备确认），请在远程桌面完成确认。",
    "account_mismatch": "当前浏览器登录账号与目标邮箱不一致，请在远程桌面切换至正确账号后点「立即核验」。",
    "manual_login": "自动步进已停在登录页面，请在远程桌面完成登录或点击下方「填邮箱/填密码/填2FA」按钮后点「立即核验」。",
    "account_banned": "检测到该账号已被 Kaggle 官方封禁（Account unavailable / suspended or banned），已同步更新账号池为封禁态并停止自动登录。",
    "timeout": "等待自动步进超时，请检查远程桌面当前画面并手动完成剩余步骤，或点「关闭」结束会话。",
}

_FLOW_LOCK = threading.RLock()
_FLOWS: dict[str, dict[str, Any]] = {}
_PROFILE_THREAD_LOCKS_GUARD = threading.Lock()
_PROFILE_THREAD_LOCKS: dict[str, threading.Lock] = {}
_PROFILE_SIBLING_FDS: dict[int, int] = {}
_JANITOR_STARTED = False
_JANITOR_GUARD = threading.Lock()

# ---------------------------------------------------------------------------
# Pure helper functions (easy to unit-test without browser or network)
# ---------------------------------------------------------------------------


def normalize_btn_text(text: str) -> str:
    """Normalize button text for exact matching (collapses whitespace, trims trailing sentence punctuation)."""
    raw = str(text or "").replace("\u00a0", " ")
    raw = re.sub(r"\s+", " ", raw).strip().lower()
    raw = raw.rstrip(".!。！？")
    return raw.strip()


def is_forbidden_button_text(text: str) -> bool:
    """Return True if button text contains any forbidden action (strictly blocks 'close', 'cancel', 'verify phone', etc.)."""
    norm = normalize_btn_text(text)
    if not norm:
        return True
    for bad in FORBIDDEN_BUTTON_SUBSTRINGS:
        if bad in norm:
            return True
    return False


def is_exact_sso_button(text: str) -> bool:
    """Return True strictly on exact normalized match for Google SSO sign-in buttons."""
    if is_forbidden_button_text(text):
        return False
    return normalize_btn_text(text) in SSO_BUTTON_EXACT


def is_exact_consent_button(text: str) -> bool:
    """Return True strictly on exact normalized match for safe cookie/onboarding/consent buttons."""
    if is_forbidden_button_text(text):
        return False
    return normalize_btn_text(text) in CONSENT_BUTTON_EXACT


GMAIL_WARMUP_FIRST_PLATFORMS = frozenset({
    "kaggle",
    "colab",
    "flow",
    "gemini-web",
    "google-web",
    "google-media",
    "chatgpt-web",
    "deepseek-web",
    "workbuddy",
    "chatgpt",
    "claude",
    "cursor",
    "antigravity",
    "google_account",
    "aistudio",
    "onemin",
    "apinex",
    "zemith",
    "parallax",
    "overchat",
})


def should_warm_gmail_first(pool: str, platform: str, email: str, payload: dict[str, Any] | None = None) -> bool:
    """Return True when flow should open Tab 1 Gmail first to verify/warm Google SSO before Tab 2 target."""
    body = payload if isinstance(payload, dict) else {}
    if body.get("skip_gmail_warmup"):
        return False
    p = str(platform or "").strip().lower()
    pl = str(pool or "").strip().lower()
    if pl == "email" or p in ("email", "default"):
        return False
    em = str(email or "").strip()
    if "@" not in em or em == "-":
        return False
    if body.get("gmail_warmup"):
        return True
    em_low = em.lower()
    is_google_mail = em_low.endswith("@gmail.com") or em_low.endswith("@googlemail.com")
    if p in ("kaggle", "colab", "flow", "gemini-web", "google-web", "google-media", "aistudio"):
        return True
    return is_google_mail and (p in GMAIL_WARMUP_FIRST_PLATFORMS or pl in GMAIL_WARMUP_FIRST_PLATFORMS)


def resolve_adapter(pool: str, platform: str = "") -> tuple[str, dict[str, Any]]:
    """Pick the matching platform adapter for a pool/platform pair."""
    p = str(platform or "").strip().lower()
    pl = str(pool or "").strip().lower()
    if p and p in PLATFORM_ADAPTERS:
        return p, PLATFORM_ADAPTERS[p]
    if pl in PLATFORM_ADAPTERS:
        return pl, PLATFORM_ADAPTERS[pl]
    if pl == "google-media":
        return "colab", PLATFORM_ADAPTERS["colab"]
    return "default", PLATFORM_ADAPTERS["default"]


KAGGLE_NON_USER_SLUGS: frozenset[str] = frozenset({
    "competitions",
    "datasets",
    "models",
    "code",
    "learn",
    "discussions",
    "settings",
    "account",
    "work",
    "search",
    "benchmarks",
    "arenas",
    "game-arena",
    "data-hub",
    "bookmarks",
    "cookies",
    "privacy",
    "terms",
    "organizations",
    "host-a-competition",
    "rankings",
    "progression",
    "about",
    "contact",
    "blog",
    "docs",
    "documentation",
    "education",
    "plus",
    "c",
    "more",
    "create",
    "home",
})


def clean_kaggle_username(raw: Any) -> str:
    s = str(raw or "").strip().lstrip("@").strip("/")
    if not s or not re.fullmatch(r"[a-zA-Z0-9_-]{3,40}", s):
        return ""
    if s.lower() in KAGGLE_NON_USER_SLUGS:
        return ""
    return s


def extract_kaggle_username_from_page(page: Any) -> str:
    """Extract logged-in Kaggle username safely without matching header/footer slugs like benchmarks/cookies."""
    if page is None:
        return ""
    try:
        u = str(getattr(page, "url", "") or "").lower()
        if "kaggle.com" not in u or "/account/login" in u or "/account/sign-in" in u:
            return ""
        raw = page.evaluate(r"""(badList) => {
            const bad = new Set((badList || []).map(x => String(x || '').toLowerCase()));
            const ks = window.Kaggle && window.Kaggle.State ? window.Kaggle.State : null;
            if (ks && ks.user && ks.user.userName && !bad.has(String(ks.user.userName).toLowerCase())) {
                return String(ks.user.userName);
            }
            const cleanSlug = (href) => {
                const m = String(href || '').trim().match(/^\/([a-z0-9_-]{3,40})\/?$/i);
                if (!m) return '';
                const slug = m[1];
                return bad.has(slug.toLowerCase()) ? '' : slug;
            };
            // 1) Explicit "Your profile" navigation link or profile aria-label
            for (const a of Array.from(document.querySelectorAll('a[href]'))) {
                const lbl = ((a.innerText || '') + ' ' + (a.getAttribute('aria-label') || '')).toLowerCase();
                if (lbl.includes('your profile') || lbl.includes('profile')) {
                    const slug = cleanSlug(a.getAttribute('href'));
                    if (slug) return slug;
                }
            }
            // 2) Settings "Your profile URL" text preview (e.g. kaggle.com/<username>)
            const body = (document.body && document.body.innerText) || '';
            const pm = body.match(/kaggle\.com\/([a-z0-9_-]{3,40})/i);
            if (pm && !bad.has(pm[1].toLowerCase())) {
                return pm[1];
            }
            return '';
        }""", sorted(KAGGLE_NON_USER_SLUGS))
        return clean_kaggle_username(raw)
    except Exception:
        return ""


def evaluate_kaggle_page_state(url: str, title: str, body_text: str) -> dict[str, Any]:
    """Classify a live Kaggle page into verified / needs_registration / needs_login / loading_settings / logged_in_need_settings."""
    u = str(url or "").lower()
    t = str(title or "").lower()
    b = str(body_text or "")
    low = b.lower()

    if not u:
        return {"status": "loading", "phone_verified": False, "logged_in": False, "banned": False, "snippet": ""}

    if "kaggle.com" in u and (
        "messageid=banned" in u
        or "your account has been suspended or banned" in low
        or "account has been suspended or banned" in low
        or ("account unavailable" in low and ("suspended" in low or "banned" in low))
    ):
        return {
            "status": "banned",
            "phone_verified": False,
            "logged_in": False,
            "banned": True,
            "snippet": b[:220].replace("\n", " | "),
        }

    if "kaggle.com" in u and (
        "finishssoregistration" in u
        or ("complete registration" in low and "sign in with google" not in low)
    ):
        return {
            "status": "needs_registration",
            "phone_verified": False,
            "logged_in": False,
            "banned": False,
            "snippet": b[:220].replace("\n", " | "),
        }

    if (
        "accounts.google.com" in u
        or "/account/login" in u
        or "/account/sign-in" in u
        or "/signin" in u
    ):
        return {"status": "needs_login", "phone_verified": False, "logged_in": False, "banned": False, "snippet": b[:200].replace("\n", " | ")}

    if "kaggle.com" not in u:
        return {"status": "other_host", "phone_verified": False, "logged_in": False, "snippet": b[:160].replace("\n", " | ")}

    # Explicit login-wall text on Kaggle pages
    has_login_wall = (
        ("sign in with google" in low or "sign in with email" in low)
        and "sign out" not in low
        and "phone verification" not in low
        and "change email" not in low
        and "your email address" not in low
        and "your username" not in low
        and "api tokens" not in low
    )
    if has_login_wall or ("sign in" in t and "settings" not in u):
        return {"status": "needs_login", "phone_verified": False, "logged_in": False, "snippet": b[:200].replace("\n", " | ")}

    idx = low.find("phone")
    snip = b[max(0, idx - 30): idx + 200].replace("\n", " | ") if idx >= 0 else b[:220].replace("\n", " | ")

    # Optional passive phone-verification metadata (never blocks login verification)
    unverified_markers = (
        "your account is not verified",
        "account is not verified",
        "not verified. verifying your account",
        "verify your account with a phone",
        "phone number is not verified",
        "unverified",
        "phone verification required",
        "phone verify",
    )
    verified_markers = (
        "your account is verified",
        "account is verified",
        "phone verified",
        "verified phone",
        "phone number verified",
        "phone number is verified",
        "phone number has been verified",
        "sms verified",
    )
    has_unverified = any(m in low for m in unverified_markers)
    has_phone_verified = (not has_unverified) and (
        any(m in low for m in verified_markers) or bool(re.search(r"phone\s+verification[\s|:]+verified\b", low))
    )

    # On settings/account page: once hydrated, Kaggle login itself is verified regardless of phone verification
    settings_hydrated = any(
        m in low
        for m in (
            "your email address",
            "your username",
            "your account number",
            "change email",
            "phone verification",
            "api tokens",
            "notifications",
            "sign out",
        )
    )
    if "/settings" in u:
        if settings_hydrated or has_phone_verified or has_unverified:
            return {"status": "verified", "phone_verified": bool(has_phone_verified), "logged_in": True, "snippet": snip}
        return {"status": "loading_settings", "phone_verified": False, "logged_in": True, "snippet": snip}

    # Logged-in non-settings Kaggle page (e.g. home/notebooks) — hop to settings once to extract username if needed
    return {"status": "logged_in_need_settings", "phone_verified": bool(has_phone_verified), "logged_in": True, "snippet": snip}


def evaluate_colab_page_state(
    url: str,
    title: str,
    body_text: str,
    *,
    has_google_cookie: bool = False,
) -> dict[str, Any]:
    """Classify a live Google Colab page into verified / needs_login / loading."""
    u = str(url or "").lower()
    low = str(body_text or "").lower()
    t = str(title or "").lower()
    if not u:
        return {"status": "loading", "logged_in": False}
    if "accounts.google.com" in u or "/signin" in u:
        return {"status": "needs_login", "logged_in": False}
    if "colab.research.google.com" not in u:
        return {"status": "other_host", "logged_in": False}

    # Workspace markers present when Colab UI has rendered
    workspace_markers = (
        "new notebook",
        "upload notebook",
        "open notebook",
        "google drive",
        "examples",
        "recent",
        "runtime",
        "connect",
        "welcome to colab",
        "novo notebook",
        "nuevo cuaderno",
        "新建笔记本",
        "示例",
        "最近",
        "代码执行程序",
    )
    has_ws = any(m in low for m in workspace_markers) or "colab" in t
    # Explicit sign-in wall text without workspace cookie
    logged_out_markers = ("sign in to continue", "sign in to colab", "you must be signed in")
    if any(m in low for m in logged_out_markers) or not has_google_cookie:
        return {"status": "needs_login", "logged_in": False}
    if has_ws and has_google_cookie:
        return {"status": "verified", "logged_in": True}
    return {"status": "loading", "logged_in": False}


def classify_human_gate(
    platform: str,
    url: str,
    title: str,
    body_text: str,
    *,
    has_visible_captcha: bool = False,
    has_visible_password: bool = False,
    has_visible_totp: bool = False,
    has_visible_tel: bool = False,
    has_creds_password: bool = False,
    has_creds_totp: bool = False,
    pause_on_2fa: bool = True,
) -> tuple[str | None, str]:
    """Return (reason_code, banner_zh) if human intervention is strictly required, else (None, '')."""
    u = str(url or "").lower()
    t = str(title or "").lower()
    low = str(body_text or "").lower()

    if has_visible_captcha or any(
        k in u for k in ("challenge/recaptcha", "challenge/captcha", "/cdn-cgi/challenge")
    ) or any(
        k in low or k in t
        for k in (
            "just a moment",
            "verify you are human",
            "i'm not a robot",
            "type the text you hear or see",
            "attention required",
            "请输入您听到或看到的文字",
            "人机验证",
        )
    ):
        return "captcha", HUMAN_REASON_BANNERS["captcha"]

    if platform == "kaggle" and "kaggle.com" in u:
        kstate = evaluate_kaggle_page_state(url, title, body_text)
        if kstate["status"] == "banned":
            return "account_banned", HUMAN_REASON_BANNERS["account_banned"]
        if kstate.get("logged_in"):
            return None, ""

    # Phone verification / SMS OTP
    phone_markers = (
        "enter a phone number",
        "verify your phone",
        "verify phone number",
        "add a phone number",
        "phone verification",
        "confirm your phone",
        "get a verification code",
        "we sent a verification code",
        "text message (sms)",
        "验证您的电话",
        "输入电话号码",
        "短信验证码",
        "发送短信",
        "número de telefone",
        "verificar telefone",
    )
    sms_markers = (
        "enter the code",
        "enter code",
        "6-digit code",
        "verification code",
        "código de verificação",
        "codigo de verificacion",
        "输入验证码",
    )
    if has_visible_tel and any(m in low for m in phone_markers + sms_markers):
        code_kind = "sms_otp" if any(m in low for m in sms_markers) and "phone number" not in low else "phone_verify"
        return code_kind, HUMAN_REASON_BANNERS[code_kind]

    if "accounts.google.com" in u:
        if any(m in u for m in ("challenge/ipp", "challenge/iap", "challenge/bc")):
            return "phone_verify", HUMAN_REASON_BANNERS["phone_verify"]
        if any(m in u for m in ("challenge/totp",)):
            if pause_on_2fa and not (has_visible_totp and has_creds_totp):
                return "two_factor", HUMAN_REASON_BANNERS["two_factor"]
        if any(m in u for m in ("challenge/az", "challenge/dp", "challenge/sq", "challenge/sk", "challenge/pk")):
            if pause_on_2fa:
                return "two_factor", HUMAN_REASON_BANNERS["two_factor"]
        if has_visible_totp and pause_on_2fa and not has_creds_totp:
            return "two_factor", HUMAN_REASON_BANNERS["two_factor"]
        if any(
            m in low
            for m in (
                "2-step verification",
                "two-step verification",
                "google authenticator",
                "tap yes on your phone",
                "check your phone",
                "scan the qr code",
                "use your passkey",
                "两步验证",
                "在手机上点按",
                "扫描二维码",
                "通行密钥",
            )
        ):
            if not has_visible_password and pause_on_2fa:
                return "two_factor", HUMAN_REASON_BANNERS["two_factor"]
        if any(m in low for m in ("verify it's you", "confirm it's you", "unusual activity", "couldn't verify it's you", "验证您的身份", "确认是您本人")):
            if not has_visible_password:
                return "security_challenge", HUMAN_REASON_BANNERS["security_challenge"]
        if has_visible_password and not has_creds_password:
            return "manual_login", "当前页需要输入密码，未找到该账号保存的密码，请在远程桌面手动输入后系统将自动继续。"
        if has_visible_totp and has_creds_totp and not has_visible_tel and "sms" not in low and "text message" not in low:
            return None, ""
        if any(m in low for m in phone_markers):
            return "phone_verify", HUMAN_REASON_BANNERS["phone_verify"]
        if any(m in low for m in sms_markers):
            return "sms_otp", HUMAN_REASON_BANNERS["sms_otp"]

    return None, ""


# ---------------------------------------------------------------------------
# Atomic JSON & state write-back helpers (zero secret logging)
# ---------------------------------------------------------------------------


def _atomic_write_json(path: Path, data: Any, *, mode: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
            fh.flush()
            os.fsync(fh.fileno())
        if mode is not None:
            os.chmod(tmp_name, mode)
        elif path.exists():
            os.chmod(tmp_name, path.stat().st_mode & 0o777)
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def _find_kaggle_token_file(root: Path, slot: str, email: str) -> tuple[Path | None, dict[str, Any]]:
    tok_dir = root / "state/kaggle_tokens"
    if not tok_dir.is_dir():
        return None, {}
    canon, _ = _cred_lookup.canonical_email(email) if "@" in str(email or "") else ("", "")
    direct = tok_dir / f"{slot}.json"
    if direct.is_file():
        try:
            d = json.loads(direct.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                return direct, d
        except Exception:
            pass
    for kf in sorted(tok_dir.glob("*.json")):
        try:
            d = json.loads(kf.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(d, dict):
            continue
        d_slot = str(d.get("slot") or kf.stem).strip()
        d_em, _ = _cred_lookup.canonical_email(str(d.get("email") or "")) if "@" in str(d.get("email") or "") else ("", "")
        if (slot and d_slot == slot) or (canon and d_em == canon):
            return kf, d
    return None, {}


def check_kaggle_api_token(root: Path, slot: str, email: str, proxy_url: str = "") -> dict[str, Any]:
    """Verify Kaggle API Bearer token HTTP status without exposing or logging token material."""
    tf, doc = _find_kaggle_token_file(root, slot, email)
    if tf is None or not doc:
        return {"has_token": False, "http_status": 0, "ok": False, "username": "", "token_file": ""}
    tok = str(doc.get("token") or doc.get("key") or "").strip()
    uname = str(doc.get("username") or "").strip()
    if not tok:
        return {"has_token": False, "http_status": 0, "ok": False, "username": uname, "token_file": tf.name}

    proxies_to_try: list[str] = []
    if proxy_url:
        proxies_to_try.append(proxy_url)
    if "http://127.0.0.1:7890" not in proxies_to_try:
        proxies_to_try.append("http://127.0.0.1:7890")

    last_code = 0
    last_err = ""
    for px in proxies_to_try:
        req = urllib.request.Request(
            "https://www.kaggle.com/api/v1/competitions/list?page=1",
            headers={"Authorization": f"Bearer {tok}", "User-Agent": "ai-group-chat-verifier/1.0"},
        )
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({"http": px, "https": px}))
        try:
            with opener.open(req, timeout=10) as resp:
                last_code = int(getattr(resp, "status", 200))
                if last_code == 200:
                    return {
                        "has_token": True,
                        "http_status": 200,
                        "ok": True,
                        "username": uname,
                        "token_file": tf.name,
                        "proxy_used": px,
                    }
        except urllib.error.HTTPError as exc:
            last_code = int(exc.code)
            last_err = f"HTTP {exc.code}"
            if exc.code in (401, 403):
                break
        except Exception as exc:
            last_err = type(exc).__name__
    return {
        "has_token": True,
        "http_status": last_code,
        "ok": last_code == 200,
        "username": uname,
        "token_file": tf.name,
        "error": last_err,
    }


def persist_kaggle_verification(
    root: Path,
    *,
    slot: str,
    email: str,
    phone_verified: bool,
    api_ok: bool,
    api_status: int = 0,
    username: str = "",
    banned: bool = False,
    logged_in: bool | None = None,
    detail_note: str = "",
) -> dict[str, Any]:
    """Atomically write Kaggle verification status to accounts-status.json, kaggle_tokens/<slot>.json, and video_bases_state.json."""
    now_ts = int(time.time())
    canon, _ = _cred_lookup.canonical_email(email) if "@" in str(email or "") else ("", "")
    updated_files: list[str] = []
    username = clean_kaggle_username(username)
    if banned:
        phone_verified = False
    eff_logged = bool(logged_in if logged_in is not None else (phone_verified or api_ok)) and not banned

    # 1. state/kaggle_tokens/<slot>.json (preserve token verbatim with 0600 permissions)
    tf, doc = _find_kaggle_token_file(root, slot, email)
    if tf is not None and doc:
        doc["phone_verified"] = bool(phone_verified)
        doc["banned"] = bool(banned)
        doc["api_http_status"] = int(api_status or 0)
        doc["last_checked_at"] = now_ts
        if not banned and eff_logged and int(api_status or 0) == 401 and not api_ok:
            doc["token_expired_401"] = True
        else:
            doc.pop("token_expired_401", None)
        if phone_verified:
            doc["phone_verified_at"] = now_ts
        if banned:
            doc["banned_at"] = now_ts
        else:
            doc.pop("banned_at", None)
        cur_doc_u = clean_kaggle_username(doc.get("username"))
        if username:
            doc["username"] = username
        elif not cur_doc_u:
            doc["username"] = ""
        _atomic_write_json(tf, doc, mode=0o600)
        updated_files.append(f"state/kaggle_tokens/{tf.name}")
        username = username or clean_kaggle_username(doc.get("username"))

    # 2. bots/google-media/state/accounts-status.json
    st_path = root / "bots/google-media/state/accounts-status.json"
    st_doc = {"accounts": {}}
    if st_path.is_file():
        try:
            loaded = json.loads(st_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                st_doc = loaded
        except Exception:
            pass
    accts = st_doc.setdefault("accounts", {})
    rec = dict(accts.get(slot) or {}) if isinstance(accts.get(slot), dict) else {}
    rec["kaggle_banned"] = bool(banned)
    if banned:
        rec["kaggle_ok"] = False
        rec["kaggle_token_ok"] = False
        rec["kaggle_phone_verified"] = False
    else:
        rec["kaggle_ok"] = bool(eff_logged or phone_verified or api_ok or rec.get("kaggle_ok"))
        rec["kaggle_token_ok"] = bool(api_ok)
        rec["kaggle_phone_verified"] = bool(phone_verified)
    rec["kaggle_verified_at"] = now_ts
    cur_rec_u = clean_kaggle_username(rec.get("kaggle_username"))
    if username:
        rec["kaggle_username"] = username
    elif not cur_rec_u and rec.get("kaggle_username"):
        rec["kaggle_username"] = ""
    else:
        username = cur_rec_u
    if not banned and (phone_verified or eff_logged):
        if str(rec.get("state") or "").lower() in ("", "invalid", "forbidden", "banned", "error") or "AttributeError:" in str(rec.get("detail") or ""):
            rec["state"] = "ok"
            rec["until"] = 0
            rec["cooldown_until"] = 0
            rec["last_ok"] = now_ts
        elif phone_verified:
            rec["state"] = "ok"
            rec["until"] = 0
            rec["cooldown_until"] = 0
            rec["last_ok"] = now_ts
    prev_detail = str(rec.get("detail") or "")
    if "AttributeError:" in prev_detail or prev_detail.startswith("login_rc_"):
        prev_detail = ""
    if banned:
        tag = f"kaggle=@{username}(已封禁 HTTP {int(api_status or 401)})" if username else f"kaggle=(已封禁 HTTP {int(api_status or 401)})"
    elif eff_logged or phone_verified or api_ok:
        st_lbl = "已登录+GPU已手机验" if phone_verified else ("已登录+API200" if api_ok else "已登录")
        tag = f"kaggle=@{username}({st_lbl})" if username else f"kaggle=({st_lbl})"
    else:
        tag = f"kaggle=@{username}(待登录)" if username else "kaggle=(待登录)"
    if detail_note:
        rec["detail"] = detail_note[:220]
    elif "kaggle=" in prev_detail:
        rec["detail"] = re.sub(r"kaggle=[^/|]+", tag + " ", prev_detail).strip()[:220]
    else:
        rec["detail"] = f"{prev_detail} / {tag}".strip(" /")[:220]
    accts[slot] = rec
    st_doc["updated_at"] = now_ts
    _atomic_write_json(st_path, st_doc)
    updated_files.append("bots/google-media/state/accounts-status.json")

    # 3. state/video_bases_state.json
    if canon:
        vb_path = root / "state/video_bases_state.json"
        vb_doc: dict[str, Any] = {"nodes": {}, "accounts": {}, "updated_at": now_ts}
        if vb_path.is_file():
            try:
                loaded_vb = json.loads(vb_path.read_text(encoding="utf-8"))
                if isinstance(loaded_vb, dict):
                    vb_doc = loaded_vb
            except Exception:
                pass
        vb_accts = vb_doc.setdefault("accounts", {})
        arec = dict(vb_accts.get(canon) or {}) if isinstance(vb_accts.get(canon), dict) else {}
        cur_arec_u = clean_kaggle_username(arec.get("kaggle_username"))
        if username:
            arec["kaggle_username"] = username
        elif not cur_arec_u and arec.get("kaggle_username"):
            arec["kaggle_username"] = ""
        arec["kaggle_phone_verified"] = bool(phone_verified)
        arec["kaggle_banned"] = bool(banned)
        if banned:
            arec["kaggle_ok"] = False
            arec["kaggle_status"] = "banned_401"
        else:
            arec["kaggle_ok"] = bool(eff_logged or phone_verified or api_ok or arec.get("kaggle_ok"))
            arec["kaggle_status"] = (
                "phone_verified_gpu_ready"
                if phone_verified
                else (
                    "logged_in_api_ok"
                    if api_ok
                    else ("logged_in_ready" if arec["kaggle_ok"] else "needs_login")
                )
            )
        arec["updated_at"] = now_ts
        vb_accts[canon] = arec
        vb_doc["updated_at"] = now_ts
        _atomic_write_json(vb_path, vb_doc)
        updated_files.append("state/video_bases_state.json")

    return {"updated_files": updated_files, "logged_in": bool(eff_logged), "phone_verified": bool(phone_verified), "api_ok": bool(api_ok), "banned": bool(banned), "username": username}


def persist_colab_verification(
    root: Path,
    *,
    slot: str,
    email: str,
    colab_url: str,
    proxy_port: int = 0,
    logged_in: bool = True,
) -> dict[str, Any]:
    """Atomically write Colab verification status to accounts-status.json and video_bases_state.json."""
    now_ts = int(time.time())
    canon, _ = _cred_lookup.canonical_email(email) if "@" in str(email or "") else ("", "")
    updated_files: list[str] = []

    st_path = root / "bots/google-media/state/accounts-status.json"
    st_doc: dict[str, Any] = {"accounts": {}}
    if st_path.is_file():
        try:
            loaded = json.loads(st_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                st_doc = loaded
        except Exception:
            pass
    accts = st_doc.setdefault("accounts", {})
    rec = dict(accts.get(slot) or {}) if isinstance(accts.get(slot), dict) else {}
    rec["colab_ok"] = bool(logged_in)
    rec["colab_verified_at"] = now_ts
    if logged_in:
        rec["state"] = "ok"
        rec["until"] = 0
        rec["cooldown_until"] = 0
        rec["last_ok"] = now_ts
    prev_detail = str(rec.get("detail") or "")
    ctag = "colab=ok" if logged_in else "colab=out"
    if "colab=" in prev_detail:
        rec["detail"] = re.sub(r"colab=[a-zA-Z0-9_-]+", ctag, prev_detail)[:220]
    else:
        rec["detail"] = f"{prev_detail} / {ctag}".strip(" /")[:220]
    accts[slot] = rec
    st_doc["updated_at"] = now_ts
    _atomic_write_json(st_path, st_doc)
    updated_files.append("bots/google-media/state/accounts-status.json")

    if canon:
        vb_path = root / "state/video_bases_state.json"
        vb_doc: dict[str, Any] = {"nodes": {}, "accounts": {}, "updated_at": now_ts}
        if vb_path.is_file():
            try:
                loaded_vb = json.loads(vb_path.read_text(encoding="utf-8"))
                if isinstance(loaded_vb, dict):
                    vb_doc = loaded_vb
            except Exception:
                pass
        vb_accts = vb_doc.setdefault("accounts", {})
        arec = dict(vb_accts.get(canon) or {}) if isinstance(vb_accts.get(canon), dict) else {}
        lp = dict(arec.get("live_probe") or {}) if isinstance(arec.get("live_probe"), dict) else {}
        lp.update({
            "checked_at": now_ts,
            "proxy_port": int(proxy_port or lp.get("proxy_port") or 0),
            "colab_url": str(colab_url or lp.get("colab_url") or ""),
            "colab_logged_in": bool(logged_in),
        })
        arec["live_probe"] = lp
        arec["colab_status"] = "verified_live_sso" if logged_in else "needs_login"
        arec["updated_at"] = now_ts
        vb_accts[canon] = arec
        vb_doc["updated_at"] = now_ts
        _atomic_write_json(vb_path, vb_doc)
        updated_files.append("state/video_bases_state.json")

    return {"updated_files": updated_files, "colab_ok": bool(logged_in)}


# ---------------------------------------------------------------------------
# Per-profile mutual exclusion (thread lock + OS flock)
# ---------------------------------------------------------------------------


def _get_profile_thread_lock(profile_key: str) -> threading.Lock:
    with _PROFILE_THREAD_LOCKS_GUARD:
        lk = _PROFILE_THREAD_LOCKS.get(profile_key)
        if lk is None:
            lk = threading.Lock()
            _PROFILE_THREAD_LOCKS[profile_key] = lk
        return lk


def _try_attach_sibling_lock(profile_dir: Path, fd: int | None) -> None:
    """Attach sibling `profiles/<acct>.lock` if not already held (e.g. after reclaiming mcp-bridge)."""
    if fd is None or profile_dir.parent.name != "profiles":
        return
    with _PROFILE_THREAD_LOCKS_GUARD:
        if fd in _PROFILE_SIBLING_FDS:
            return
    if not re.fullmatch(r"[A-Za-z0-9._-]+", profile_dir.name):
        return
    sib_path = profile_dir.parent / f"{profile_dir.name}.lock"
    sib_fd: int | None = None
    try:
        sib_fd = os.open(str(sib_path), os.O_CREAT | os.O_RDWR, 0o600)
        fcntl.flock(sib_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        os.ftruncate(sib_fd, 0)
        os.write(sib_fd, f"{os.getpid()}:{int(time.time())}:desktop\n".encode("ascii"))
        with _PROFILE_THREAD_LOCKS_GUARD:
            _PROFILE_SIBLING_FDS[fd] = sib_fd
    except Exception:
        if sib_fd is not None:
            try:
                os.close(sib_fd)
            except OSError:
                pass


def _acquire_profile_lock(profile_dir: Path) -> tuple[str, threading.Lock, int | None]:
    profile_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    key = str(profile_dir.resolve())
    tlk = _get_profile_thread_lock(key)
    if not tlk.acquire(blocking=False):
        raise RuntimeError(f"该账号 Profile 正被另一远程桌面登录任务占用: {profile_dir.name}")
    lock_file = profile_dir / ".agui_login.lock"
    fd: int | None = None
    sib_fd: int | None = None
    try:
        fd = os.open(str(lock_file), os.O_CREAT | os.O_RDWR, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        os.ftruncate(fd, 0)
        os.write(fd, f"{os.getpid()}:{int(time.time())}\n".encode("ascii"))
        if profile_dir.parent.name == "profiles" and not gsv._active_chrome_owns_profile(profile_dir):
            sib_path = profile_dir.parent / f"{profile_dir.name}.lock"
            sib_fd = os.open(str(sib_path), os.O_CREAT | os.O_RDWR, 0o600)
            fcntl.flock(sib_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            os.ftruncate(sib_fd, 0)
            os.write(sib_fd, f"{os.getpid()}:{int(time.time())}:desktop\n".encode("ascii"))
            with _PROFILE_THREAD_LOCKS_GUARD:
                _PROFILE_SIBLING_FDS[fd] = sib_fd
        return key, tlk, fd
    except BlockingIOError:
        if sib_fd is not None:
            try:
                fcntl.flock(sib_fd, fcntl.LOCK_UN)
            except OSError:
                pass
            try:
                os.close(sib_fd)
            except OSError:
                pass
        if fd is not None:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
            try:
                os.close(fd)
            except OSError:
                pass
        tlk.release()
        raise RuntimeError(f"该账号 Profile 已被其他进程锁定: {profile_dir.name}")
    except Exception:
        if sib_fd is not None:
            try:
                os.close(sib_fd)
            except OSError:
                pass
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        tlk.release()
        raise


def _release_profile_lock(tlk: threading.Lock | None, fd: int | None) -> None:
    sib_fd: int | None = None
    if fd is not None:
        with _PROFILE_THREAD_LOCKS_GUARD:
            sib_fd = _PROFILE_SIBLING_FDS.pop(fd, None)
        if sib_fd is not None:
            try:
                fcntl.flock(sib_fd, fcntl.LOCK_UN)
            except OSError:
                pass
            try:
                os.close(sib_fd)
            except OSError:
                pass
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            os.close(fd)
        except OSError:
            pass
    if tlk is not None:
        try:
            tlk.release()
        except RuntimeError:
            pass


# ---------------------------------------------------------------------------
# Profile & proxy resolution + Kaggle cookie hydration
# ---------------------------------------------------------------------------


def _port_listening(port: int) -> bool:
    if port <= 0:
        return False
    try:
        with socket.create_connection(("127.0.0.1", int(port)), timeout=0.35):
            return True
    except OSError:
        return False


def _active_flow_ports(exclude_flow_id: str = "") -> set[int]:
    out: set[int] = set()
    with _FLOW_LOCK:
        for fid, f in _FLOWS.items():
            if fid == exclude_flow_id:
                continue
            if f.get("state") in TERMINAL_FLOW_STATES:
                continue
            px = str(f.get("proxy_url") or "")
            m = re.search(r":(\d+)$", px)
            if m:
                out.add(int(m.group(1)))
    return out


_DEEPSEEK_PROXY_PROBE_CACHE: dict[int, tuple[float, bool]] = {}


def _probe_deepseek_proxy_port(port: int, *, timeout: float = 1.6) -> bool:
    p = int(port or 0)
    if p <= 0 or p == 7890:
        return False
    now = time.time()
    cached = _DEEPSEEK_PROXY_PROBE_CACHE.get(p)
    if cached and (now - cached[0]) < 60.0:
        return bool(cached[1])
    ok = False
    try:
        node_name = str(gsv._load_clash_port_node_map().get(p, "") or "")
        if any(m in node_name for m in ("0.1倍", "0.01倍", "圣何塞07", "台湾", "合适下载使用", "避免晚高峰")):
            _DEEPSEEK_PROXY_PROBE_CACHE[p] = (now, False)
            return False
        pst = gsv.probe_clash_proxy_port(p, timeout=2.2)
        if pst.get("ok"):
            ph = urllib.request.ProxyHandler({"http": f"http://127.0.0.1:{p}", "https": f"http://127.0.0.1:{p}"})
            op = urllib.request.build_opener(ph)
            req = urllib.request.Request(
                "https://chat.deepseek.com/sign_in",
                headers={
                    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/145.0.0.0 Safari/537.36",
                    "Accept-Language": "en-US,en;q=0.9",
                },
            )
            t0 = time.monotonic()
            body = ""
            code = 0
            try:
                with op.open(req, timeout=timeout) as r:
                    code = int(getattr(r, "status", 200) or 200)
                    body = r.read(4096).decode("utf-8", "ignore")
            except urllib.error.HTTPError as he:
                code = int(he.code)
                body = he.read(4096).decode("utf-8", "ignore") if code in (200, 202) else ""
            dt = time.monotonic() - t0
            is_cn = ('content="CN"' in body) or ("+86" in body and "Wechat" in body and "google" not in body.lower())
            ok = (code in (200, 202)) and (not is_cn) and dt <= 1.25
    except Exception:
        ok = False
    _DEEPSEEK_PROXY_PROBE_CACHE[p] = (now, ok)
    return ok


def resolve_slot_proxy(root: Path, pool: str, acct: str, email: str, *, exclude_flow_id: str = "", platform: str = "") -> tuple[int, str]:
    """Pick a healthy, non-conflicting local Clash proxy port for (pool, acct, email)."""
    busy_ports = _active_flow_ports(exclude_flow_id=exclude_flow_id)
    canon, _ = _cred_lookup.canonical_email(email) if "@" in str(email or "") else ("", "")
    pl_low = str(platform or pool or "").strip().lower()
    is_live_kaggle = (pl_low == "kaggle") and (not str(root).startswith(tempfile.gettempdir()))
    is_live_deepseek = (pl_low == "deepseek-web") and (not str(root).startswith(tempfile.gettempdir()))

    candidates: list[int] = []
    # 1. pool config.json proxy_port
    cfg_p = root / "bots" / pool / "config.json"
    if cfg_p.is_file():
        try:
            cfg = json.loads(cfg_p.read_text(encoding="utf-8"))
            for row in cfg.get("accounts") or []:
                if isinstance(row, dict) and str(row.get("name") or "") == acct:
                    pt = int(row.get("proxy_port") or 0)
                    if pt > 0:
                        candidates.append(pt)
                    break
        except Exception:
            pass
    # 2. pinned_proxy.json from google_sso_vault
    if canon:
        try:
            pin = gsv.resolve_pinned_proxy(root, canon, auto_assign=False)
            pt = int(pin.get("proxy_port") or 0)
            if pt > 0 and pt not in candidates:
                candidates.append(pt)
        except Exception:
            pass

    def _port_healthy_for_target(pt: int) -> bool:
        if not _port_listening(pt):
            return False
        if is_live_deepseek:
            return _probe_deepseek_proxy_port(pt)
        if not is_live_kaggle:
            return True
        try:
            pst = gsv.probe_clash_proxy_port(pt, timeout=2.5, check_kaggle=True)
            return bool(pst.get("ok") and pst.get("kaggle_ok"))
        except Exception:
            return True

    # Prefer candidate that is listening (and Google+Kaggle reachable if Kaggle) and not used by another live login flow
    for pt in candidates:
        if pt != 7890 and pt not in busy_ports and _port_healthy_for_target(pt):
            return pt, f"http://127.0.0.1:{pt}"
    for pt in candidates:
        if _port_healthy_for_target(pt):
            return pt, f"http://127.0.0.1:{pt}"

    # 3. Pick any free listening slot port in 17901..17959 (verified for Kaggle if live)
    try:
        free_ports = [pt for pt in gsv._listening_clash_ports() if pt not in busy_ports and pt != 7890]
        for pt in free_ports:
            if _port_healthy_for_target(pt):
                return pt, f"http://127.0.0.1:{pt}"
        for pt in free_ports:
            if _port_listening(pt):
                return pt, f"http://127.0.0.1:{pt}"
    except Exception:
        pass
    if _port_listening(7890):
        return 7890, "http://127.0.0.1:7890"
    return 0, ""


def hydrate_kaggle_cookies_if_needed(root: Path, slot: str, email: str, target_prof: Path, proxy_url: str = "") -> bool:
    """Sync freshest plaintext Kaggle cookies from gmail profile into google-media profile (never raw SQLite copy)."""
    canon, slug = _cred_lookup.canonical_email(email) if "@" in str(email or "") else ("", "")
    cand_dirs: list[Path] = []
    if slug:
        cand_dirs.append(root / "state/email_web_profiles/gmail" / slug)
    if canon:
        cand_dirs.append(gsv.gmail_profile_dir(root, canon))
    target_db = gsv._resolve_cookies_db_path(target_prof)
    target_mtime = target_db.stat().st_mtime if (target_db and target_db.is_file()) else 0.0
    target_has_kaggle = gsv.profile_has_kaggle_auth(target_prof)
    seen: set[str] = set()
    for src in cand_dirs:
        rs = str(src)
        if rs in seen or not src.is_dir() or src.resolve() == target_prof.resolve():
            continue
        seen.add(rs)
        if not gsv.profile_has_kaggle_auth(src):
            continue
        src_db = gsv._resolve_cookies_db_path(src)
        src_mtime = src_db.stat().st_mtime if (src_db and src_db.is_file()) else 0.0
        if target_has_kaggle and src_mtime <= target_mtime:
            continue
        try:
            cookies, _ = gsv.extract_profile_cookies_plaintext(
                src,
                domain_filter=lambda h: gsv.domain_matches(h, "kaggle.com"),
            )
            if cookies:
                gsv.inject_plaintext_cookies_v10(
                    target_prof,
                    cookies,
                    preserve_app_domains=gsv.APP_COOKIE_DOMAINS.get("google-media", ()),
                    proxy_url=proxy_url,
                    flush_sqlite=True,
                    acct_name=slot,
                )
                return True
        except Exception:
            continue
    return False


def _resolve_pool_account_email_and_slot(root: Path, pool: str, acct: str, email_hint: str = "") -> tuple[str, str]:
    email = str(email_hint or "").strip()
    if pool == "email":
        canon, slug = _cred_lookup.canonical_email(email or acct)
        return canon or email or acct, slug or acct
    cfg_p = root / "bots" / pool / "config.json"
    if cfg_p.is_file():
        try:
            cfg = json.loads(cfg_p.read_text(encoding="utf-8"))
            for row in cfg.get("accounts") or []:
                if not isinstance(row, dict):
                    continue
                nm = str(row.get("name") or "")
                em = str(row.get("email") or "").strip()
                if nm == acct:
                    return em or email, nm
                if "@" in acct and em:
                    c1, _ = _cred_lookup.canonical_email(acct)
                    c2, _ = _cred_lookup.canonical_email(em)
                    if c1 == c2:
                        return em, nm
        except Exception:
            pass
    if not email:
        ef = root / "bots" / pool / "profiles" / f"{acct}.email"
        if ef.is_file():
            try:
                email = ef.read_text(encoding="utf-8", errors="ignore").strip()
            except OSError:
                pass
    return email, acct


def _resolve_profile_dir(root: Path, pool: str, slot: str, email: str) -> Path:
    if pool == "email":
        canon, _ = _cred_lookup.canonical_email(email or slot)
        return gsv.gmail_profile_dir(root, canon or email or slot)
    if pool == "antigravity":
        return root / "bots/antigravity/profiles" / f"{slot}_view"
    return root / "bots" / pool / "profiles" / slot


# ---------------------------------------------------------------------------
# Playwright DOM automation primitives
# ---------------------------------------------------------------------------


def _scroll_privacy_dialogs(page: Any) -> int:
    """Scroll any visible terms/privacy/agreement modal container to bottom so disabled Agree buttons enable."""
    try:
        return int(page.evaluate(r"""() => {
            let scrolled = 0;
            const kws = ['privacy', 'terms', 'policy', 'agreement', 'consent', 'cookie',
                         'privacidade', 'termos', 'política', 'privacidad', 'términos',
                         'confidentialité', 'datenschutz', '隐私', '条款', '协议', '政策'];
            const els = Array.from(document.querySelectorAll('[role="dialog"], [aria-modal="true"], div, section, main'));
            for (const el of els) {
                const st = window.getComputedStyle(el);
                if (!st || st.display === 'none' || st.visibility === 'hidden') continue;
                if (el.scrollHeight <= el.clientHeight + 40) continue;
                if (!(st.overflowY === 'auto' || st.overflowY === 'scroll' || el.matches('[role="dialog"], [aria-modal="true"]'))) continue;
                const txt = (el.innerText || '').toLowerCase();
                if (!txt || (!el.matches('[role="dialog"], [aria-modal="true"]') && !kws.some(k => txt.includes(k)))) continue;
                const prev = el.scrollTop;
                el.scrollTop = el.scrollHeight;
                el.dispatchEvent(new Event('scroll', { bubbles: true }));
                if (el.scrollTop !== prev) scrolled += 1;
            }
            // Fallback: scroll document if modal is full-page privacy policy
            const bodyTxt = (document.body?.innerText || '').toLowerCase();
            if (scrolled === 0 && kws.some(k => bodyTxt.includes(k)) && document.documentElement.scrollHeight > window.innerHeight + 120) {
                if ((window.scrollY || 0) + window.innerHeight < document.documentElement.scrollHeight - 20) {
                    window.scrollTo(0, document.documentElement.scrollHeight);
                    scrolled += 1;
                }
            }
            return scrolled;
        }""") or 0)
    except Exception:
        return 0


def _click_exact_button(page: Any, *, mode: str) -> str:
    """Click a visible enabled button whose normalized label matches an exact safe allow-list.

    mode: 'sso', 'pre', or 'consent'. Strictly never clicks any button containing 'close' or other forbidden words.
    """
    if mode == "sso":
        allowed = sorted(SSO_BUTTON_EXACT)
    elif mode == "pre":
        allowed = sorted(PRE_LOGIN_BUTTON_EXACT)
    else:
        allowed = sorted(CONSENT_BUTTON_EXACT)
    forbidden = list(FORBIDDEN_BUTTON_SUBSTRINGS)
    try:
        clicked = page.evaluate(
            """({ allowed, forbidden, mode }) => {
                const norm = (s) => String(s || '').replace(/\\u00a0/g, ' ').replace(/\\s+/g, ' ').trim().toLowerCase().replace(/[.!。！？]+$/, '').trim();
                const allowSet = new Set(allowed);
                const sel = 'button, a[role="button"], [role="button"], input[type="submit"], input[type="button"], a, div, span';
                const modalEls = Array.from(document.querySelectorAll('.ant-modal-content, [role="dialog"], [aria-modal="true"]')).flatMap((m) => Array.from(m.querySelectorAll(sel)));
                const allEls = Array.from(document.querySelectorAll(sel));
                const ordered = mode === 'sso' ? [...modalEls, ...allEls] : allEls;
                const seen = new Set();
                for (const el of ordered) {
                    if (seen.has(el)) continue;
                    seen.add(el);
                    const tag = (el.tagName || '').toLowerCase();
                    const st = window.getComputedStyle(el);
                    if (!st || st.display === 'none' || st.visibility === 'hidden' || Number(st.opacity) === 0) continue;
                    if ((tag === 'div' || tag === 'span') && el.childElementCount > 0 && st.cursor !== 'pointer') continue;
                    if (el.disabled || el.getAttribute('aria-disabled') === 'true' || (el.classList && el.classList.contains('is-disabled'))) continue;
                    if (mode === 'pre' && el.closest && el.closest('.ant-modal-content')) continue;
                    const rect = el.getBoundingClientRect();
                    if (rect.width < 8 || rect.height < 8) continue;
                    const label = norm(el.innerText || el.textContent || el.value || el.getAttribute('aria-label') || '');
                    if (!label) continue;
                    if (forbidden.some(bad => label.includes(bad))) continue;
                    if (!allowSet.has(label)) continue;
                    el.scrollIntoView({ block: 'center', inline: 'center' });
                    el.click();
                    return label;
                }
                return '';
            }""",
            {"allowed": allowed, "forbidden": forbidden, "mode": mode},
        )
        return str(clicked or "")
    except Exception:
        return ""


def _prepare_free_platform_dom(page: Any, pool: str, *, wait_gsi_ms: int = 0) -> dict[str, Any]:
    """Handle platform-specific DOM blockers (1min Reactour overlay/GSI async script, APInex terms checkbox)."""
    out = {"tour_cleared": False, "terms_checked": False, "gsi_ready": True}
    if page is None:
        return out
    try:
        import free_platform_sso as _fps  # type: ignore
    except Exception:
        _fps = None
    if pool == "onemin":
        if _fps is not None and hasattr(_fps, "_dismiss_1min_tour_and_prepare"):
            _fps._dismiss_1min_tour_and_prepare(page, wait_gsi_ms=0)
            out["tour_cleared"] = True
        if wait_gsi_ms > 0:
            try:
                has_modal_google = page.locator('.ant-modal-content button:has-text("Log in with Google"), button:has-text("Log in with Google")').first.is_visible(timeout=200)
                if has_modal_google:
                    out["gsi_ready"] = bool(
                        page.wait_for_function(
                            "() => Boolean(window.google && window.google.accounts && window.google.accounts.oauth2)",
                            timeout=wait_gsi_ms,
                        )
                    )
            except Exception:
                out["gsi_ready"] = False
    try:
        cb_res = gws.auto_check_safe_checkboxes(page, max_clicks=6)
        if cb_res.get("checked"):
            out["terms_checked"] = True
            time.sleep(0.4)
    except Exception:
        pass
    return out


def _page_has_visible_captcha(page: Any) -> bool:
    try:
        info = page.evaluate(r"""() => {
            let hasOther = false;
            let hasBframe = false;
            let hasAnchor = false;
            const iframes = Array.from(document.querySelectorAll('iframe'));
            for (const f of iframes) {
                const src = (f.getAttribute('src') || '').toLowerCase();
                const r = f.getBoundingClientRect();
                const st = window.getComputedStyle(f);
                if (r.width <= 40 || r.height <= 30 || st.display === 'none' || st.visibility === 'hidden') continue;
                if (src.includes('challenges.cloudflare.com') || src.includes('hcaptcha.com')) {
                    hasOther = true;
                } else if (src.includes('recaptcha') && src.includes('bframe')) {
                    if (r.width > 120 && r.height > 120) hasBframe = true;
                } else if (src.includes('recaptcha') && src.includes('anchor')) {
                    hasAnchor = true;
                }
            }
            return { hasOther, hasBframe, hasAnchor };
        }""") or {}
        if info.get("hasOther") or info.get("hasBframe"):
            return True
        if info.get("hasAnchor"):
            anchor_checked = False
            try:
                for fr in (getattr(page, "frames", None) or []):
                    fu = str(getattr(fr, "url", "") or "").lower()
                    if "recaptcha" in fu and "anchor" in fu:
                        val = fr.locator("#recaptcha-anchor").first.get_attribute("aria-checked", timeout=300)
                        if str(val or "").lower() == "true":
                            anchor_checked = True
                            break
            except Exception:
                anchor_checked = False
            return not anchor_checked
        return False
    except Exception:
        return False


def _has_pending_captcha_frame(page: Any) -> bool:
    """Return True if an anti-bot challenge frame (hCaptcha/Turnstile/bframe) is attached/loading in `page`."""
    try:
        for fr in (getattr(page, "frames", None) or []):
            fu = str(getattr(fr, "url", "") or "").lower()
            if "hcaptcha.com" in fu or "challenges.cloudflare.com" in fu or ("recaptcha" in fu and "bframe" in fu):
                return True
    except Exception:
        pass
    try:
        return bool(page.evaluate("""() => !!document.querySelector('iframe[src*="hcaptcha.com"], iframe[src*="challenges.cloudflare.com"]')"""))
    except Exception:
        return False


def _has_visible_selector(page: Any, selector: str) -> bool:
    try:
        loc = page.locator(selector).first
        return loc.count() > 0 and loc.is_visible(timeout=150)
    except Exception:
        return False


def _click_google_account_tile(page: Any, email: str) -> bool:
    if not email:
        return False
    canon, _ = _cred_lookup.canonical_email(email)
    targets = [t for t in dict.fromkeys([email.strip().lower(), canon]) if t]
    for tgt in targets:
        for sel in (
            f'button[name="chooser[select]"]:has-text("{tgt}")',
            f'[data-identifier="{tgt}"]',
            f'[data-email="{tgt}"]',
            f'li:has-text("{tgt}") button',
            f'li[role="link"]:has-text("{tgt}")',
            f'div[role="link"]:has-text("{tgt}")',
        ):
            try:
                loc = page.locator(sel).first
                if loc.count() > 0 and loc.is_visible():
                    loc.scroll_into_view_if_needed(timeout=1500)
                    loc.click(timeout=3000)
                    return True
            except Exception:
                pass
    try:
        return bool(page.evaluate(
            r"""(targets) => {
                const normEmail = (s) => {
                    s = String(s || '').trim().toLowerCase();
                    if (!s.includes('@')) return s;
                    const [lp, dom] = s.split('@');
                    if (dom === 'gmail.com' || dom === 'googlemail.com') return lp.replace(/\./g, '') + '@gmail.com';
                    return s;
                };
                const tset = new Set(targets.map(normEmail));
                const nodes = Array.from(document.querySelectorAll('button[name="chooser[select]"], [data-identifier], [data-email], li[role="link"], div[role="link"], li'));
                for (const el of nodes) {
                    const idv = el.getAttribute('data-identifier') || el.getAttribute('data-email') || '';
                    const txt = (el.innerText || '').trim();
                    const emailHit = tset.has(normEmail(idv)) || Array.from(tset).some(t => txt.toLowerCase().includes(t) || normEmail(txt.split(/\s+/)[0]) === t);
                    if (!emailHit) continue;
                    const r = el.getBoundingClientRect();
                    if (r.width < 20 || r.height < 20) continue;
                    el.scrollIntoView({ block: 'center' });
                    el.click();
                    return true;
                }
                return false;
            }""",
            targets,
        ))
    except Exception:
        return False


def _click_other_google_account(page: Any) -> bool:
    """Click 'Use another account' on Google AccountChooser when target email tile is absent."""
    try:
        u = str(getattr(page, "url", "") or "").lower()
        if "accounts.google.com" not in u:
            return False
        for sel in (
            "#identifierLink",
            'li[data-identifier=""]',
            '[role="link"]:has-text("Use another account")',
            '[role="link"]:has-text("Use a different account")',
            '[role="link"]:has-text("使用其他账号")',
            '[role="link"]:has-text("使用其他帐户")',
            'button:has-text("Use another account")',
            'button:has-text("使用其他账号")',
            'li:has-text("Use another account")',
            'li:has-text("使用其他账号")',
        ):
            try:
                loc = page.locator(sel).first
                if loc.count() > 0 and loc.is_visible(timeout=200):
                    loc.scroll_into_view_if_needed(timeout=1500)
                    loc.click(timeout=3000)
                    return True
            except Exception:
                pass
    except Exception:
        pass
    return False


def _is_latest_active_flow_on_display(flow: dict[str, Any]) -> bool:
    """Return True if no newer active flow on the same X11 display supersedes this flow."""
    fid = str(flow.get("flow_id") or "")
    disp = str(flow.get("display") or ":98")
    my_ts = (float(flow.get("last_activity_at") or 0), float(flow.get("started_at") or 0))
    with _FLOW_LOCK:
        for other in _FLOWS.values():
            if other.get("flow_id") == fid:
                continue
            if other.get("state") in TERMINAL_FLOW_STATES or other.get("_torn_down"):
                continue
            if str(other.get("display") or ":98") != disp:
                continue
            oth_ts = (float(other.get("last_activity_at") or 0), float(other.get("started_at") or 0))
            if oth_ts > my_ts:
                return False
    return True


def _append_flow_log(flow: dict[str, Any], msg: str) -> None:
    line = f"[{time.strftime('%H:%M:%S')}] {str(msg or '').strip()[:260]}"
    with _FLOW_LOCK:
        logs = flow.setdefault("logs", [])
        logs.append(line)
        if len(logs) > 80:
            del logs[:-80]
        flow["updated_at"] = int(time.time())


def _set_flow_state(
    flow: dict[str, Any],
    state: str,
    *,
    human_reason_code: str = "",
    human_banner: str = "",
    verify_detail: str = "",
    error: str = "",
    last_step: str = "",
) -> None:
    with _FLOW_LOCK:
        flow["state"] = state
        flow["step_index"] = FLOW_STATES.index(state) + 1 if state in FLOW_STATES else flow.get("step_index", 5)
        flow["updated_at"] = int(time.time())
        if last_step:
            flow["last_step"] = last_step
        if state == "needs_human":
            flow["human_reason_code"] = human_reason_code or "manual_login"
            flow["human_banner"] = human_banner or HUMAN_REASON_BANNERS.get(flow["human_reason_code"], HUMAN_REASON_BANNERS["manual_login"])
        elif state in ("auto_stepping", "verifying", "verified", "auto_teardown", "closed", "cancelled"):
            flow["human_reason_code"] = ""
            flow["human_banner"] = ""
        if verify_detail:
            flow["verify_detail"] = verify_detail[:280]
        if error:
            flow["error"] = error[:280]


def _public_flow(flow: dict[str, Any]) -> dict[str, Any]:
    with _FLOW_LOCK:
        out = {k: v for k, v in flow.items() if not str(k).startswith("_")}
        out["logs"] = list(flow.get("logs") or [])[-20:]
        idle_limit = int(flow.get("idle_timeout_sec") or DEFAULT_IDLE_TIMEOUT_SEC)
        last_touch = float(flow.get("last_activity_at") or flow.get("started_at") or time.time())
        is_term = flow.get("state") in TERMINAL_FLOW_STATES
        out["idle_remaining_sec"] = 0 if is_term else max(0, int(idle_limit - (time.time() - last_touch)))
        out["deadline_at"] = 0 if is_term else int(last_touch + idle_limit)
        out["timed_out"] = bool(flow.get("timed_out"))
        out["timed_out_banner"] = str(flow.get("timed_out_banner") or "")
        return out


# ---------------------------------------------------------------------------
# Verification dispatcher (per-platform)
# ---------------------------------------------------------------------------



# ---------------------------------------------------------------------------
# Antigravity Google OAuth 2.0 PKCE local callback server (remote desktop :98)
# ---------------------------------------------------------------------------

AGY_OAUTH_SCOPES: dict[str, str] = {
    "antigravity_enterprise": (
        "https://www.googleapis.com/auth/cloud-platform "
        "https://www.googleapis.com/auth/userinfo.email "
        "https://www.googleapis.com/auth/userinfo.profile "
        "https://www.googleapis.com/auth/cclog "
        "https://www.googleapis.com/auth/experimentsandconfigs "
        "https://www.googleapis.com/auth/aicode "
        "openid"
    ),
    "antigravity_unified": (
        "https://www.googleapis.com/auth/flexible-api "
        "openid "
        "https://www.googleapis.com/auth/userinfo.email"
    ),
}


def _resolve_agy_oauth_client(client_type: str = "enterprise") -> tuple[str, dict[str, str]]:
    ck = "antigravity_unified" if str(client_type or "").strip().lower() in ("unified", "antigravity_unified") else "antigravity_enterprise"
    try:
        import antigravity_plus as _ap  # type: ignore
        raw = dict((_ap._AGY_OAUTH_CLIENTS or {}).get(ck) or {})
    except Exception:
        raw = {}
    if not raw.get("client_id") or not raw.get("client_secret"):
        if ck == "antigravity_unified":
            raw = {
                "client_id": os.environ.get("AGY_UNI_CLIENT_ID", ""),
                "client_secret": os.environ.get("AGY_UNI_CLIENT_SECRET", ""),
            }
        else:
            raw = {
                "client_id": os.environ.get("AGY_ENT_CLIENT_ID", ""),
                "client_secret": os.environ.get("AGY_ENT_CLIENT_SECRET", ""),
            }
    raw["scopes"] = str(raw.get("scopes") or AGY_OAUTH_SCOPES[ck])
    return ck, raw


def _decode_jwt_claims(tok: str) -> dict[str, Any]:
    parts = str(tok or "").split(".")
    if len(parts) < 2:
        return {}
    try:
        seg = parts[1] + "=" * (-len(parts[1]) % 4)
        obj = json.loads(base64.urlsafe_b64decode(seg.encode("ascii")).decode("utf-8", errors="replace"))
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def _build_proxy_opener(proxy_url: str) -> urllib.request.OpenerDirector:
    px = str(proxy_url or "").strip()
    if px:
        return urllib.request.build_opener(urllib.request.ProxyHandler({"http": px, "https": px}))
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _stop_agy_oauth_server(flow: dict[str, Any]) -> None:
    srv = flow.pop("_agy_oauth_server", None)
    if srv is not None:
        try:
            srv.shutdown()
        except Exception:
            pass
        try:
            srv.server_close()
        except Exception:
            pass


def _start_agy_oauth_listener(
    root: Path,
    flow: dict[str, Any],
    *,
    pools_mod: Any,
    client_type: str = "enterprise",
    proxy_url: str = "",
) -> dict[str, str]:
    ck, creds = _resolve_agy_oauth_client(client_type)
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode("ascii")
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
    state = secrets.token_urlsafe(24)
    expected_email = str(flow.get("email") or "").strip()
    slot = str(flow.get("account") or "").strip()
    effective_proxy = str(proxy_url or flow.get("proxy_url") or "").strip()

    oauth_box: dict[str, Any] = {
        "status": "waiting_oauth",
        "client_type": ck,
        "detected_email": "",
        "seeded_ecs": False,
        "error": "",
        "detail": "等待完成 Antigravity Google OAuth 授权回调...",
        "token_doc": None,
    }
    flow["_agy_oauth_state"] = oauth_box

    def _sync_pub() -> None:
        with _FLOW_LOCK:
            flow["oauth_client_type"] = ck
            flow["oauth_status"] = str(oauth_box.get("status") or "")
            flow["oauth_detected_email"] = str(oauth_box.get("detected_email") or "")
            flow["oauth_error_code"] = str(oauth_box.get("error_code") or "")
            flow["oauth_error"] = str(oauth_box.get("error") or "")
            flow["oauth_validation_url"] = str(oauth_box.get("validation_url") or "")
            flow["oauth_appeal_url"] = str(oauth_box.get("appeal_url") or "")

    def _exchange_code(code: str, redirect_uri: str) -> None:
        try:
            oauth_box["status"] = "exchanging"
            oauth_box["detail"] = "已收到 Google OAuth 回调，正在换取 Antigravity Token..."
            _sync_pub()
            _append_flow_log(flow, "已收到 Antigravity Google OAuth 回调，正在换票...")
            opener = _build_proxy_opener(effective_proxy)
            form = urllib.parse.urlencode({
                "client_id": creds["client_id"],
                "client_secret": creds["client_secret"],
                "code": code,
                "code_verifier": verifier,
                "redirect_uri": redirect_uri,
                "grant_type": "authorization_code",
            }).encode("utf-8")
            req = urllib.request.Request(
                "https://oauth2.googleapis.com/token",
                data=form,
                headers={"Content-Type": "application/x-www-form-urlencoded", "Connection": "close"},
                method="POST",
            )
            with opener.open(req, timeout=22.0) as resp:
                tok_body = json.loads(resp.read().decode("utf-8", errors="replace"))
            at = str(tok_body.get("access_token") or "").strip()
            rt = str(tok_body.get("refresh_token") or "").strip()
            if not at or not rt:
                raise RuntimeError("OAuth 换票未返回 access_token 或 refresh_token（请确认勾选全部授权项）")
            id_tok = str(tok_body.get("id_token") or "").strip()
            claims = _decode_jwt_claims(id_tok)
            det_email = str(claims.get("email") or "").strip()
            if not det_email:
                try:
                    ureq = urllib.request.Request(
                        "https://www.googleapis.com/oauth2/v2/userinfo",
                        headers={"Authorization": f"Bearer {at}"},
                    )
                    with opener.open(ureq, timeout=12.0) as ur:
                        det_email = str(json.loads(ur.read().decode("utf-8", errors="replace")).get("email") or "").strip()
                except Exception:
                    pass
            oauth_box["detected_email"] = det_email
            if expected_email and "@" in expected_email and det_email and "@" in det_email:
                exp_canon, _ = _cred_lookup.canonical_email(expected_email)
                det_canon, _ = _cred_lookup.canonical_email(det_email)
                if exp_canon and det_canon and exp_canon != det_canon:
                    msg = f"OAuth 授权邮箱 ({det_email}) 与目标账号 ({expected_email}) 不一致，已拒绝写入。"
                    oauth_box.update({"status": "account_mismatch", "error": msg, "detail": msg})
                    _sync_pub()
                    _append_flow_log(flow, msg)
                    return
            now = int(time.time())
            expires_in = int(tok_body.get("expires_in") or 3599)
            exp_iso = datetime.fromtimestamp(now + expires_in, tz=timezone.utc).isoformat().replace("+00:00", "Z")
            is_uni = ck == "antigravity_unified"
            doc: dict[str, Any] = {
                "auth_method": "consumer",
                "id_token_email": det_email or expected_email,
                "last_refresh": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
                "oauth_client_key": ck,
                "token": {
                    "access_token": at,
                    "token_type": str(tok_body.get("token_type") or "Bearer"),
                    "refresh_token": rt,
                    "expiry": exp_iso,
                    "expires_in": expires_in,
                },
            }
            if is_uni:
                doc["unified"] = True
            if id_tok:
                doc["id_token"] = id_tok
            oauth_box["token_doc"] = doc
            px_port_imp = 0
            px_node_imp = ""
            m_px_imp = re.search(r":(\d+)$", str(effective_proxy or ""))
            if m_px_imp:
                px_port_imp = int(m_px_imp.group(1))
            try:
                pin_imp = gsv.resolve_pinned_proxy(root, det_email or expected_email, auto_assign=False)
                if not px_port_imp and int(pin_imp.get("proxy_port") or 0) > 0:
                    px_port_imp = int(pin_imp["proxy_port"])
                px_node_imp = str(pin_imp.get("proxy_node") or "")
            except Exception:
                pass
            imp_res = pools_mod.import_pool_session(
                root,
                "antigravity",
                account=slot,
                email=det_email or expected_email,
                info_json=doc,
                proxy_port=px_port_imp,
                proxy_node=px_node_imp,
            ) or {}
            seeded = bool(imp_res.get("seeded_ecs"))
            probe_ok = bool(imp_res.get("probe_ok", True))
            p_code = str(imp_res.get("probe_error_code") or "").strip()
            p_msg = str(imp_res.get("probe_error_message") or "").strip()
            p_val_url = str(imp_res.get("validation_url") or "").strip()
            p_app_url = str(imp_res.get("appeal_url") or "").strip()
            if not probe_ok:
                err_txt = f"[{p_code}] {p_msg}" if p_msg else (p_code or "Antigravity 登录资格校验未通过")
                detail = f"Google OAuth 授权已获取，但无法登录 Antigravity: {err_txt}"
                oauth_box.update({
                    "status": "probe_failed",
                    "seeded_ecs": seeded,
                    "error_code": p_code,
                    "error": err_txt,
                    "validation_url": p_val_url,
                    "appeal_url": p_app_url,
                    "detail": detail,
                })
                _sync_pub()
                _append_flow_log(flow, detail)
                return
            detail = f"Antigravity OAuth 授权与登录校验通过 ({det_email or expected_email})，Token 已写入 {slot}" + (" 并同步 ECS" if seeded else "（本机已保存，ECS 同步可稍后重试）")
            oauth_box.update({
                "status": "succeeded",
                "seeded_ecs": seeded,
                "error_code": "",
                "error": "",
                "validation_url": "",
                "appeal_url": "",
                "detail": detail,
            })
            _sync_pub()
            _append_flow_log(flow, detail)
        except Exception as exc:
            msg = f"Antigravity OAuth 换票/保存失败: {str(exc)[:220]}"
            oauth_box.update({"status": "failed", "error": msg, "detail": msg})
            _sync_pub()
            _append_flow_log(flow, msg)
        finally:
            _stop_agy_oauth_server(flow)

    class _CallbackHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _reply_html(self, title_txt: str, body_txt: str, *, code: int = 200) -> None:
            html = (
                f"<!doctype html><html><meta charset='utf-8'><title>{title_txt}</title>"
                f"<body style='font-family:sans-serif;background:#0b101b;color:#e2e8f0;padding:48px;text-align:center'>"
                f"<h2>{title_txt}</h2><p style='color:#94a3b8'>{body_txt}</p></body></html>"
            ).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html)))
            self.end_headers()
            self.wfile.write(html)

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path not in ("/oauth-callback", "/auth/callback"):
                self._reply_html("Not Found", "无效的回调路径", code=404)
                return
            qs = urllib.parse.parse_qs(parsed.query)
            code = str((qs.get("code") or [""])[0]).strip()
            got_state = str((qs.get("state") or [""])[0]).strip()
            err = str((qs.get("error") or [""])[0]).strip()
            if err:
                msg = f"Google OAuth 返回错误: {err}"
                oauth_box.update({"status": "failed", "error": msg, "detail": msg})
                _sync_pub()
                _append_flow_log(flow, msg)
                self._reply_html("Antigravity 授权失败", msg, code=400)
                return
            if not code or got_state != state:
                msg = "OAuth 回调缺少 code 或 state 校验失败"
                oauth_box.update({"status": "failed", "error": msg, "detail": msg})
                _sync_pub()
                _append_flow_log(flow, msg)
                self._reply_html("校验失败", msg, code=400)
                return
            self._reply_html("Antigravity 授权已接收", "正在交换 Token 并写入账号池，请返回控制台查看结果（窗口将自动核验并回收）。")
            threading.Thread(
                target=_exchange_code,
                args=(code, redirect_uri),
                name=f"agui-agy-oauth-ex-{slot}",
                daemon=True,
            ).start()

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _CallbackHandler)
    port = int(srv.server_address[1])
    redirect_uri = f"http://127.0.0.1:{port}/oauth-callback"
    params = {
        "client_id": creds["client_id"],
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": creds["scopes"],
        "access_type": "offline",
        "prompt": "consent select_account",
        "include_granted_scopes": "true",
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    if expected_email and expected_email != "-":
        params["login_hint"] = expected_email
    auth_url = f"https://accounts.google.com/o/oauth2/v2/auth?{urllib.parse.urlencode(params)}"
    flow["_agy_oauth_server"] = srv
    with _FLOW_LOCK:
        flow["oauth_client_type"] = ck
        flow["oauth_auth_url"] = auth_url
        flow["oauth_redirect_uri"] = redirect_uri
        flow["oauth_status"] = "waiting_oauth"
        flow["oauth_detected_email"] = ""
        flow["oauth_error"] = ""
    threading.Thread(target=srv.serve_forever, name=f"agui-agy-oauth-cb-{slot}", daemon=True).start()
    return {"client_type": ck, "auth_url": auth_url, "redirect_uri": redirect_uri}


def _save_browser_state_and_google_sso(
    root: Path,
    flow: dict[str, Any],
    bctx: Any,
    *,
    propagate: bool | None = None,
    mark_gmail_logged_in: bool = False,
) -> dict[str, Any]:
    src_prof = Path(str(flow.get("profile_dir") or ""))
    email = str(flow.get("email") or "")
    pool = str(flow.get("pool") or "")
    canon, slug = _cred_lookup.canonical_email(email) if "@" in email else ("", "")
    saved_cookies: list[dict[str, Any]] = []
    sealed_google = False
    if bctx is not None and not flow.get("cloned_readonly"):
        try:
            saved_cookies = bctx.cookies() or []
            sf = src_prof / "storage_state.json"
            sf.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
            bctx.storage_state(path=str(sf))
            os.chmod(sf, 0o600)
        except Exception:
            pass
    if canon and saved_cookies:
        has_root_g = any(
            c.get("name") in ("SID", "__Secure-1PSID", "__Secure-3PSID") and "google." in str(c.get("domain") or "")
            for c in saved_cookies
        )
        if has_root_g:
            try:
                px_m = re.search(r":(\d+)$", str(flow.get("proxy_url") or ""))
                px_port = int(px_m.group(1)) if px_m else 0
                do_prop = (pool == "email") if propagate is None else bool(propagate)
                try:
                    gsv.checkin_rotated_google_cookies(
                        root,
                        canon,
                        saved_cookies,
                        source=f"desktop_flow:{'gmail' if (pool == 'email' or mark_gmail_logged_in) else pool}",
                        profile_dir=(src_prof if pool in ("email", "gemini-web", "google-web", "google-media", "aistudio") else None),
                        verified_inbox=bool(pool == "email" or mark_gmail_logged_in),
                    )
                except Exception:
                    pass
                gsv.record_google_sso_success(
                    root,
                    canon,
                    source_pool=("gmail" if (pool == "email" or mark_gmail_logged_in) else pool),
                    source_profile_dir=src_prof,
                    cookies=saved_cookies,
                    verified_ok=True,
                    propagate=do_prop,
                    flush_sqlite=False,
                    proxy_port=px_port,
                )
                sealed_google = True
                if mark_gmail_logged_in:
                    try:
                        import email_directory as _ed  # type: ignore
                        now_ts = int(time.time())
                        g_hits = sorted({
                            str(c.get("name") or "")
                            for c in saved_cookies
                            if c.get("name") in gsv.GOOGLE_EXTENDED_AUTH_NAMES
                        })
                        _ed._save_gmail_session_record(root, canon, {
                            "slug": slug,
                            "status": "logged_in",
                            "has_profile": True,
                            "has_auth_cookies": True,
                            "auth_cookie_hits": g_hits,
                            "auth_cookie_count": len(g_hits),
                            "last_verified_at": now_ts,
                            "last_keepalive_at": now_ts,
                            "last_method": "gmail_warmup_tab",
                            "needs_manual": False,
                            "last_error": "",
                            "profile_dir": str(gsv.gmail_profile_dir(root, canon)),
                            "updated_at": now_ts,
                            "source": f"bots/{pool}/profiles/{flow.get('account') or slug}" if pool else "gmail_warmup",
                        })
                    except Exception:
                        pass
            except Exception:
                pass
    return {"cookies": saved_cookies, "sealed_google": sealed_google}


def _verify_page(
    root: Path,
    flow: dict[str, Any],
    bctx: Any,
    page: Any,
    *,
    pools_mod: Any,
    explicit_verify: bool = False,
) -> dict[str, Any]:
    """Check completion criteria for the active platform and write back state on success."""
    platform = str(flow.get("platform") or "default")
    pool = str(flow.get("pool") or "")
    slot = str(flow.get("account") or "")
    email = str(flow.get("email") or "")
    proxy_url = str(flow.get("proxy_url") or "")
    cur_url = str(getattr(page, "url", "") or "")
    try:
        title = str(page.title() or "")
    except Exception:
        title = ""
    try:
        body = str(page.evaluate("() => (document.body && document.body.innerText) || ''") or "")
    except Exception:
        body = ""

    if platform == "kaggle":
        if explicit_verify and "kaggle.com/settings" not in cur_url.lower() and "accounts.google.com" not in cur_url.lower() and "finishssoregistration" not in cur_url.lower():
            try:
                page.goto("https://www.kaggle.com/settings/account", wait_until="domcontentloaded", timeout=25000)
                page.wait_for_timeout(2000)
                cur_url = str(page.url or "")
                title = str(page.title() or "")
                body = str(page.evaluate("() => (document.body && document.body.innerText) || ''") or "")
            except Exception:
                pass
        kstate = evaluate_kaggle_page_state(cur_url, title, body)
        page_uname = extract_kaggle_username_from_page(page)
        api_chk = check_kaggle_api_token(root, slot, email, proxy_url)
        eff_uname = page_uname or clean_kaggle_username(api_chk.get("username")) or clean_kaggle_username(flow.get("kaggle_username"))
        flow["api_token_ok"] = bool(api_chk.get("ok"))
        flow["api_http_status"] = int(api_chk.get("http_status") or 0)
        flow["kaggle_username"] = eff_uname
        if kstate["status"] == "banned":
            persist_kaggle_verification(
                root,
                slot=slot,
                email=email,
                phone_verified=False,
                logged_in=False,
                api_ok=bool(api_chk.get("ok")),
                api_status=int(api_chk.get("http_status") or 401),
                username=eff_uname,
                banned=True,
            )
            return {
                "verified": False,
                "status": "banned",
                "reason_code": "account_banned",
                "detail": "Kaggle 返回 Account unavailable / suspended or banned，已写回封禁状态。",
            }
        if kstate["status"] == "needs_registration":
            return {"verified": False, "status": "needs_registration", "reason_code": "", "detail": "正在自动完成 Kaggle 首次 Google 关联注册..."}
        if kstate["status"] == "verified" or (kstate["logged_in"] and (explicit_verify or bool(eff_uname))):
            save_meta = _save_browser_state_and_google_sso(root, flow, bctx)
            wb = persist_kaggle_verification(
                root,
                slot=slot,
                email=email,
                phone_verified=bool(kstate.get("phone_verified")),
                logged_in=True,
                api_ok=bool(api_chk.get("ok")),
                api_status=int(api_chk.get("http_status") or 0),
                username=eff_uname,
                banned=False,
            )
            api_note = "HTTP 200" if api_chk.get("ok") else (f"{api_chk.get('http_status')}(旧Token失效·Web已登录)" if api_chk.get("has_token") else "Web已登录")
            return {
                "verified": True,
                "status": "verified",
                "detail": f"Kaggle 登录已通过 (@{eff_uname or slot})，API={api_note}，已写回 {', '.join(wb['updated_files'])}",
                "sealed_google": save_meta["sealed_google"],
            }
        if kstate["status"] == "logged_in_need_settings":
            return {"verified": False, "status": "need_settings_nav", "reason_code": "", "detail": "已登录 Kaggle，正在读取账号信息..."}
        return {"verified": False, "status": kstate["status"], "reason_code": "manual_login", "detail": "尚未检测到 Kaggle 登录态。"}

    if platform == "colab":
        cookies = []
        if bctx is not None:
            try:
                cookies = bctx.cookies() or []
            except Exception:
                pass
        has_g = any(
            c.get("name") in ("SID", "__Secure-1PSID", "__Secure-3PSID") and "google." in str(c.get("domain") or "")
            for c in cookies
        )
        if not has_g:
            prof = Path(str(flow.get("profile_dir") or ""))
            has_g = prof.is_dir() and gsv.profile_has_valid_google_auth(prof)
        cstate = evaluate_colab_page_state(cur_url, title, body, has_google_cookie=has_g)
        if cstate["status"] == "verified":
            save_meta = _save_browser_state_and_google_sso(root, flow, bctx)
            port_m = re.search(r":(\d+)$", proxy_url)
            wb = persist_colab_verification(
                root,
                slot=slot,
                email=email,
                colab_url=cur_url,
                proxy_port=int(port_m.group(1)) if port_m else 0,
                logged_in=True,
            )
            return {
                "verified": True,
                "status": "verified",
                "detail": f"Colab 已登录且保持 Google 会话，已写回 {', '.join(wb['updated_files'])}",
                "sealed_google": save_meta["sealed_google"],
            }
        return {"verified": False, "status": cstate["status"], "reason_code": "manual_login", "detail": "尚未检测到 Colab 登录态。"}

    if platform == "antigravity":
        oauth_box = flow.get("_agy_oauth_state")
        if isinstance(oauth_box, dict):
            ost = str(oauth_box.get("status") or "waiting_oauth")
            detail = str(oauth_box.get("detail") or "")
            if ost == "succeeded":
                save_meta = _save_browser_state_and_google_sso(root, flow, bctx)
                return {
                    "verified": True,
                    "status": "verified",
                    "detail": detail or f"antigravity/{slot} OAuth 授权并写入 Token 成功。",
                    "sealed_google": save_meta["sealed_google"],
                }
            if ost == "exchanging":
                return {
                    "verified": False,
                    "status": "exchanging",
                    "reason_code": "",
                    "detail": detail or "正在交换 Antigravity OAuth Token...",
                }
            if ost == "probe_failed":
                if explicit_verify:
                    try:
                        qres = pools_mod.refresh_antigravity_quotas(root, account=slot)
                        qrow = next((x for x in (qres.get("results") or []) if x.get("account") == slot), None)
                        if isinstance(qrow, dict):
                            p_code = str(qrow.get("error_code") or "").strip()
                            p_msg = str(qrow.get("error_message") or "").strip()
                            p_val_url = str(qrow.get("validation_url") or "").strip()
                            p_app_url = str(qrow.get("appeal_url") or "").strip()
                            hard_denials = {"TOS_VIOLATION", "VALIDATION_REQUIRED", "UNSUPPORTED_LOCATION", "INELIGIBLE", "SUBSCRIPTION_REQUIRED", "INVALID_GRANT"}
                            if qrow.get("ok") and p_code not in hard_denials:
                                pools_mod.update_pool_account_state(root, "antigravity", slot, "ok", detail="oauth login probe verified", last_ok=time.time())
                                ok_detail = f"Antigravity 登录校验已通过 ({oauth_box.get('detected_email') or email})，{slot} 已恢复正常。"
                                oauth_box.update({"status": "succeeded", "error_code": "", "error": "", "validation_url": "", "appeal_url": "", "detail": ok_detail})
                                with _FLOW_LOCK:
                                    flow["oauth_status"] = "succeeded"
                                    flow["oauth_error_code"] = ""
                                    flow["oauth_error"] = ""
                                    flow["oauth_validation_url"] = ""
                                    flow["oauth_appeal_url"] = ""
                                save_meta = _save_browser_state_and_google_sso(root, flow, bctx)
                                return {"verified": True, "status": "verified", "detail": ok_detail, "sealed_google": save_meta["sealed_google"]}
                            err_txt = f"[{p_code}] {p_msg}" if p_msg else (p_code or "仍未通过 Antigravity 登录校验")
                            new_detail = f"仍无法登录 Antigravity: {err_txt}"
                            st_name = "invalid" if p_code == "INVALID_GRANT" else "forbidden"
                            pools_mod.update_pool_account_state(root, "antigravity", slot, st_name, detail=err_txt[:320], until=0)
                            oauth_box.update({"error_code": p_code, "error": err_txt, "validation_url": p_val_url, "appeal_url": p_app_url, "detail": new_detail})
                            with _FLOW_LOCK:
                                flow["oauth_error_code"] = p_code
                                flow["oauth_error"] = err_txt
                                flow["oauth_validation_url"] = p_val_url
                                flow["oauth_appeal_url"] = p_app_url
                            detail = new_detail
                    except Exception as _re:
                        detail = f"重检 Antigravity 失败: {str(_re)[:180]}"
                return {
                    "verified": False,
                    "status": "probe_failed",
                    "reason_code": "manual_login",
                    "detail": detail,
                }
            if ost == "account_mismatch":
                return {
                    "verified": False,
                    "status": "account_mismatch",
                    "reason_code": "account_mismatch",
                    "detail": detail,
                }
            if ost == "failed":
                return {
                    "verified": False,
                    "status": "oauth_failed",
                    "reason_code": "manual_login",
                    "detail": detail,
                }
            return {
                "verified": False,
                "status": "waiting_oauth",
                "reason_code": "manual_login",
                "detail": detail or "请在远程桌面完成 Antigravity Google OAuth 授权（切勿停在 Google 账号介绍页）。",
            }
        return {
            "verified": False,
            "status": "missing_oauth_listener",
            "reason_code": "manual_login",
            "detail": "未启动 Antigravity OAuth 回调监听，请关闭后重新点击「登录 / 去验证」。",
        }

    if platform == "google_account":
        if "myaccount.google.com" in cur_url.lower() and "accounts.google.com" not in cur_url.lower() and "sign in" not in title.lower():
            save_meta = _save_browser_state_and_google_sso(root, flow, bctx, propagate=True, mark_gmail_logged_in=True)
            return {
                "verified": True,
                "status": "verified",
                "detail": f"{pool}/{slot} (google_account) Gmail 与 Google 账号已在线。",
                "sealed_google": save_meta["sealed_google"],
            }
        return {"verified": False, "status": "needs_login", "reason_code": "manual_login", "detail": "正在完成 Google 账号登录..."}

    # Generic reusable verifier for flow / email / gemini-web / google-web / chatgpt-web / deepseek-web / claude / cursor / etc.
    hint = pools_mod._infer_open_login_hint(
        pool,
        cur_url,
        title,
        body,
        require_hydrated_body=(not explicit_verify and pool != "email"),
    )
    if hint == "page_ready" and pool in ("chatgpt-web", "chatgpt") and page is not None and not explicit_verify:
        if _has_visible_selector(page, 'button[data-testid="login-button"], [data-testid="signup-button"]'):
            hint = "logged_out"
    if hint == "page_ready":
        save_meta = _save_browser_state_and_google_sso(root, flow, bctx)
        if pool == "email":
            try:
                import gmail_account_ops as _gops  # type: ignore
                id_res = _gops.verify_gmail_cdp_identity(int(flow.get("cdp_port") or 0), email, timeout_sec=3.0)
                if id_res.get("status") == "account_mismatch":
                    return {"verified": False, "status": "account_mismatch", "reason_code": "account_mismatch", "detail": f"当前邮箱 {id_res.get('verified_email')} 与目标 {email} 不一致"}
                if id_res.get("status") != "session_ok":
                    return {"verified": False, "status": str(id_res.get("status") or "pending"), "reason_code": "manual_login", "detail": "正在等待邮箱身份核验通过"}
                pools_mod._sync_verified_desktop_session_state(
                    root,
                    {
                        "pool": pool,
                        "account": slot,
                        "email": email,
                        "canonical_email": _cred_lookup.canonical_email(email)[0],
                        "current_url": cur_url,
                        "login_hint": "page_ready",
                        "identity_status": "session_ok",
                        "cdp_port": int(flow.get("cdp_port") or 0),
                    },
                    force_page_ready=True,
                    reason="统一登录流核验通过",
                )
            except Exception as exc:
                return {"verified": False, "status": "error", "reason_code": "manual_login", "detail": f"身份校验异常: {str(exc)[:100]}"}
        elif pool in ("aistudio", "onemin", "apinex", "zemith", "parallax", "overchat"):
            try:
                import free_platform_sso as _fps  # type: ignore
                loc_info = _fps._extract_page_local_tokens(page)
                ak_l, jwt_l = _fps._parse_jwt_or_token_from_map(loc_info.get("tokens") or {})
                cap_hdrs = dict(flow.get("_captured_headers") or {})
                has_loc_auth = bool(ak_l or jwt_l or loc_info.get("hasAuthMarker") or cap_hdrs.get("jwt_token") or cap_hdrs.get("api_key") or explicit_verify)
                fstate = _fps.evaluate_free_platform_page_state(pool, cur_url, title, body, has_local_auth=has_loc_auth)
                if not fstate.get("logged_in") and not explicit_verify:
                    return {
                        "verified": False,
                        "status": str(fstate.get("status") or "needs_login"),
                        "reason_code": "manual_login",
                        "detail": f"尚未检测到 {pool} 完成登录态 ({fstate.get('reason')})",
                    }
                px_m = re.search(r":(\d+)$", proxy_url)
                keep_open_flag = bool(flow.get("keep_open"))
                hres = _fps.harvest_and_persist_platform_credentials(
                    root,
                    pool,
                    slot,
                    email,
                    ctx=bctx,
                    page=page,
                    proxy_port=(int(px_m.group(1)) if px_m else 0),
                    captured_headers=cap_hdrs,
                    wean_google=(not keep_open_flag and pool != "aistudio"),
                )
                if not hres.get("ok") and not explicit_verify:
                    return {
                        "verified": False,
                        "status": "pending_auth_cookie",
                        "reason_code": "manual_login",
                        "detail": f"页面已就绪但尚未提取到 {pool} 持久凭据，请确认已登录。",
                    }
            except Exception as _fexc:
                if not explicit_verify:
                    return {"verified": False, "status": "error", "reason_code": "manual_login", "detail": f"提取 {pool} 凭据异常: {str(_fexc)[:120]}"}
        else:
            chk_cookies = list(save_meta["cookies"] or [])
            if not chk_cookies and bctx is not None:
                try:
                    chk_cookies = bctx.cookies() or []
                except Exception:
                    chk_cookies = []
            if pool in ("chatgpt-web", "chatgpt"):
                has_oai_sess = any(
                    str(c.get("name") or "") in gsv.APP_AUTH_COOKIE_NAMES.get("chatgpt-web", frozenset())
                    or "session-token" in str(c.get("name") or "")
                    for c in chk_cookies if isinstance(c, dict)
                )
                if not has_oai_sess and flow.get("profile_dir"):
                    try:
                        has_oai_sess = bool(gsv._profile_has_any_app_auth(Path(str(flow["profile_dir"])), "chatgpt-web"))
                    except Exception:
                        pass
                if not has_oai_sess:
                    return {
                        "verified": False,
                        "status": "logged_out",
                        "reason_code": "manual_login",
                        "detail": "ChatGPT 尚未检测到有效登录会话 Cookie (session-token)，请在远程桌面完成登录后点「立即核验」。",
                    }
                if page is not None and "chatgpt.com" in cur_url.lower():
                    try:
                        me_info = page.evaluate("""async () => {
                            try {
                                const r = await fetch('/backend-api/me', {credentials: 'include'});
                                if (!r.ok) return {status: r.status};
                                const j = await r.json();
                                return {status: r.status, id: String(j.id || ''), email: String(j.email || '')};
                            } catch (e) {
                                return null;
                            }
                        }""")
                        if isinstance(me_info, dict):
                            me_id = str(me_info.get("id") or "")
                            me_email = str(me_info.get("email") or "").strip()
                            if me_id.startswith("ua-") and not me_email:
                                return {
                                    "verified": False,
                                    "status": "guest_session",
                                    "reason_code": "manual_login",
                                    "detail": "当前为 ChatGPT 游客临时会话，请登录目标账号后再核验。",
                                }
                            if me_email and "@" in email:
                                me_canon, _ = _cred_lookup.canonical_email(me_email)
                                exp_canon, _ = _cred_lookup.canonical_email(email)
                                if me_canon and exp_canon and me_canon != exp_canon:
                                    return {
                                        "verified": False,
                                        "status": "account_mismatch",
                                        "reason_code": "account_mismatch",
                                        "detail": f"当前 ChatGPT 已登录账号为 {me_email}，与目标账号 {email} 不一致！请退出后切换正确账号。",
                                    }
                    except Exception:
                        pass
            synced = pools_mod._sync_verified_desktop_session_state(
                root,
                {
                    "pool": pool,
                    "account": slot,
                    "email": email,
                    "canonical_email": _cred_lookup.canonical_email(email)[0] if "@" in email else "",
                    "current_url": cur_url,
                    "login_hint": "page_ready",
                    "cookies": chk_cookies,
                },
                force_page_ready=explicit_verify,
                reason=f"统一登录流({platform})核验通过",
            )
            has_auth_fn = getattr(pools_mod, "_desktop_session_has_auth", None)
            has_auth = (
                bool(has_auth_fn(root, pool, slot, cookies=(chk_cookies or None)))
                if callable(has_auth_fn)
                else False
            )
            if not synced and not has_auth and not explicit_verify:
                return {"verified": False, "status": "pending_auth_cookie", "reason_code": "manual_login", "detail": "页面已打开，但尚未检测到有效登录 Cookie。"}
        return {
            "verified": True,
            "status": "verified",
            "detail": f"{pool}/{slot} ({platform}) 登录核验通过，状态已写回账号池。",
            "sealed_google": save_meta["sealed_google"],
        }
    if hint == "challenge":
        return {"verified": False, "status": "challenge", "reason_code": "captcha", "detail": "仍处于人机验证挑战页。"}
    return {"verified": False, "status": hint, "reason_code": "manual_login", "detail": "尚未进入已登录目标页。"}


# ---------------------------------------------------------------------------
# Background state-machine runner & teardown janitor
# ---------------------------------------------------------------------------


def _prepare_banned_flow_failure(
    root: Path,
    flow: dict[str, Any],
    *,
    platform: str,
    slot: str,
    email: str,
    detail: str = "",
    persist_kaggle: bool = True,
) -> None:
    ban_msg = str(detail or "").strip() or HUMAN_REASON_BANNERS["account_banned"]
    if persist_kaggle and platform == "kaggle" and slot:
        try:
            persist_kaggle_verification(
                root,
                slot=slot,
                email=email,
                phone_verified=False,
                logged_in=False,
                api_ok=bool(flow.get("api_token_ok")),
                api_status=int(flow.get("api_http_status") or 401),
                username=str(flow.get("kaggle_username") or ""),
                banned=True,
            )
        except Exception:
            pass
    with _FLOW_LOCK:
        flow["error"] = ban_msg[:280]
        flow["failed_reason_code"] = "account_banned"
    _append_flow_log(flow, f"账号已被封禁，停止自动登录并回收桌面窗口: {ban_msg}")


def _teardown_flow(
    root: Path,
    flow: dict[str, Any],
    *,
    pools_mod: Any,
    final_state: str,
    reason: str = "",
    close_browser: bool = True,
) -> None:
    if flow.get("_torn_down"):
        return
    flow["_torn_down"] = True
    _set_flow_state(flow, "auto_teardown", last_step=f"auto_teardown:{reason or final_state}")
    _append_flow_log(flow, f"{'已完成登录并保持浏览窗口开启' if (final_state == 'verified' and not close_browser) else '开始自动回收会话'} ({reason or final_state})")
    _stop_agy_oauth_server(flow)
    sid = str(flow.get("session_id") or "")
    if close_browser and sid:
        with pools_mod._OPEN_DESKTOP_LOCK:
            popped = pools_mod._OPEN_DESKTOP_SESSIONS.pop(sid, None)
        if popped is not None:
            try:
                pools_mod._close_open_desktop_session_obj(popped)
            except Exception:
                pass
    if close_browser and not flow.get("cloned_readonly") and flow.get("profile_dir"):
        try:
            _td_pdir_close = Path(str(flow.get("profile_dir") or ""))
            if _td_pdir_close.is_dir():
                if gsv.find_chrome_pids_owning_profile(_td_pdir_close, include_headless=True):
                    gsv.terminate_chrome_owning_profile(_td_pdir_close, include_headless=True, timeout_sec=2.0)
                gsv.normalize_chrome_profile_for_launch(_td_pdir_close, clean_locks=True, reset_crash_state=True)
        except Exception:
            pass
    if (
        final_state == "verified"
        and not flow.get("cloned_readonly")
        and close_browser
        and str(flow.get("pool") or "") in ("chatgpt-web", "deepseek-web", "workbuddy", "claude", "cursor", "chatgpt", "antigravity", *gsv.FREE_THIRD_PARTY_POOLS)
    ):
        try:
            _td_pdir = Path(str(flow.get("profile_dir") or ""))
            if _td_pdir.is_dir() and not gsv._active_chrome_owns_profile(_td_pdir):
                gsv.wean_third_party_profile_google_cookies(
                    root,
                    str(flow["pool"]),
                    _td_pdir,
                    email=str(flow.get("email") or ""),
                    source=f"desktop_flow_wean:{flow['pool']}",
                )
        except Exception:
            pass
    tlk = flow.pop("_profile_tlock", None)
    fd = flow.pop("_profile_lock_fd", None)
    if sid and not close_browser and fd is not None and hasattr(pools_mod, "_OPEN_DESKTOP_LOCK"):
        with _PROFILE_THREAD_LOCKS_GUARD:
            sib_fd = _PROFILE_SIBLING_FDS.pop(fd, None)
        if sib_fd is not None:
            transferred = False
            with pools_mod._OPEN_DESKTOP_LOCK:
                s_obj = pools_mod._OPEN_DESKTOP_SESSIONS.get(sid)
                if s_obj is not None and not s_obj.get("cloned_readonly"):
                    s_obj.setdefault("_viewer_lock_fds", []).append(sib_fd)
                    transferred = True
            if not transferred:
                try:
                    fcntl.flock(sib_fd, fcntl.LOCK_UN)
                except OSError:
                    pass
                try:
                    os.close(sib_fd)
                except OSError:
                    pass
    _release_profile_lock(tlk, fd)
    is_idle_to = str(reason or "") in ("idle_timeout", "janitor_idle_timeout")
    prev_banner = str(flow.get("human_banner") or "").strip()
    prev_rc = str(flow.get("human_reason_code") or "").strip()
    with _FLOW_LOCK:
        flow["state"] = final_state
        flow["teardown_reason"] = reason or final_state
        flow["finished_at"] = int(time.time())
        flow["updated_at"] = int(time.time())
        if is_idle_to:
            flow["timed_out"] = True
            flow["timed_out_banner"] = prev_banner or f"等待人工点击确认超时（{flow.get('platform_label') or flow.get('platform')}）"
            flow["timed_out_reason_code"] = prev_rc or "timeout"
        if final_state == "failed":
            if not flow.get("error"):
                flow["error"] = (prev_banner or str(flow.get("verify_detail") or "") or str(reason or "") or "flow_failed")[:280]
            if prev_rc and not flow.get("failed_reason_code"):
                flow["failed_reason_code"] = prev_rc
        flow["human_reason_code"] = ""
        flow["human_banner"] = ""
    _append_flow_log(flow, f"已完成回收，最终状态: {final_state}" + (" (超时未操作，可重新发起继续)" if is_idle_to else ""))
    try:
        sub_p = str(flow.get("platform") or "") if str(flow.get("pool") or "") == "google-media" else ""
        if is_idle_to and hasattr(pools_mod, "record_pool_action_alert"):
            pools_mod.record_pool_action_alert(
                root,
                str(flow.get("pool") or ""),
                account=str(flow.get("account") or ""),
                email=str(flow.get("email") or ""),
                sub_platform=sub_p,
                kind="handoff_timeout",
                reason=str(flow.get("timed_out_banner") or "等待人工点击确认已超时"),
            )
        elif final_state == "verified" and hasattr(pools_mod, "clear_pool_action_alert"):
            pools_mod.clear_pool_action_alert(
                root,
                str(flow.get("pool") or ""),
                account=str(flow.get("account") or ""),
                email=str(flow.get("email") or ""),
                sub_platform=sub_p,
            )
    except Exception:
        pass
    cb = flow.get("_on_state_change")
    if callable(cb):
        try:
            cb()
        except Exception:
            pass


def _evaluate_gmail_warmup_page(bctx: Any, page: Any, expected_email: str, body_text: str = "", title: str = "") -> dict[str, Any]:
    """Inspect Tab 1 (Gmail) state during Gmail-first warm-up."""
    cur_url = str(getattr(page, "url", "") or "")
    low_u = cur_url.lower()
    if not cur_url or cur_url.startswith("about:blank"):
        return {"status": "blank", "verified_email": ""}
    if any(k in low_u for k in ("workspace.google.com", "google.com/gmail/about", "google.com/intl/")):
        return {"status": "marketing_page", "verified_email": ""}
    if "accounts.google.com" in low_u or "/servicelogin" in low_u or "/signin" in low_u:
        return {"status": "needs_login", "verified_email": ""}

    low_b = str(body_text or "").lower()
    signed_out_markers = (
        "signed out",
        "已退出账号",
        "verify it's you",
        "verify it’s you",
        "验证您的身份",
        "couldn't find your google account",
        "session expired",
    )
    if any(m in low_b for m in signed_out_markers):
        return {"status": "needs_login", "verified_email": ""}

    if "mail.google.com" in low_u or "myaccount.google.com" in low_u:
        canon_exp, _ = _cred_lookup.canonical_email(expected_email) if "@" in str(expected_email or "") else ("", "")
        try:
            import gmail_account_ops as _gops  # type: ignore
            id_res = _gops.verify_gmail_page_identity(page, canon_exp or expected_email)
            st = str(id_res.get("status") or "")
            if st == "session_ok":
                return {"status": "ready", "verified_email": str(id_res.get("verified_email") or canon_exp)}
            if st == "account_mismatch":
                return {"status": "account_mismatch", "verified_email": str(id_res.get("verified_email") or "")}
            if st == "challenge_blocked":
                return {"status": "needs_login", "verified_email": ""}
            if st == "session_missing":
                return {"status": "needs_login", "verified_email": ""}
        except Exception:
            pass
        try:
            cks = bctx.cookies(["https://mail.google.com", "https://accounts.google.com", "https://www.google.com"]) or []
            has_sid = any(c.get("name") in ("SID", "__Secure-1PSID", "__Secure-3PSID") for c in cks)
        except Exception:
            has_sid = False
        t_low = str(title or "").lower()
        if "loading" in t_low or any(m in low_b[:400] for m in ("loading gmail", "loading standard view", "正在加载")):
            return {"status": "loading", "verified_email": ""}
        inbox_markers = ("inbox", "compose", "收件箱", "写邮件", "starred", "已加星标", "sent", "已发送")
        if has_sid and ("mail.google.com/mail/u/" in low_u or "mail.google.com/mail/?" in low_u):
            if canon_exp:
                if canon_exp in t_low or canon_exp in low_b:
                    return {"status": "ready", "verified_email": canon_exp}
            elif any(m in low_b for m in inbox_markers):
                return {"status": "ready", "verified_email": expected_email}
        return {"status": "loading", "verified_email": ""}

    return {"status": "other_host", "verified_email": ""}


def _open_target_tab_after_gmail_warmup(
    root: Path,
    flow: dict[str, Any],
    bctx: Any,
    gmail_pg: Any,
    *,
    pools_mod: Any,
) -> Any:
    """Save/propagate verified Gmail SSO, then open Tab 2 for the final target URL."""
    time.sleep(0.8)
    _save_browser_state_and_google_sso(root, flow, bctx, propagate=True, mark_gmail_logged_in=True)
    target_url = str(flow.get("target_url") or "")
    platform_label = str(flow.get("platform_label") or flow.get("platform") or "目标页")
    email = str(flow.get("email") or "")
    _append_flow_log(flow, f"Tab 1 Gmail 登录态已确认 ({email})，正在新建标签页打开 {platform_label}...")
    target_pg = bctx.new_page()
    flow["_gmail_page"] = gmail_pg
    flow["_target_page"] = target_pg
    with _FLOW_LOCK:
        flow["gmail_warmup_done"] = True
        flow["phase_label"] = f"Tab 2: {platform_label}"
        flow["current_url"] = target_url
        flow["last_activity_at"] = time.time()
    try:
        target_pg.goto(target_url, wait_until="domcontentloaded", timeout=30000)
    except Exception as exc:
        _append_flow_log(flow, f"Tab 2 加载目标页异常: {str(exc)[:100]}")
    try:
        target_pg.bring_to_front()
    except Exception:
        pass
    try:
        if _is_latest_active_flow_on_display(flow):
            pools_mod._focus_pid_x11_window(
                str(flow.get("display") or ":98"),
                int(flow.get("pid") or 0),
                profile_dir=flow.get("profile_dir"),
            )
    except Exception:
        pass
    return target_pg


def _pick_active_page(bctx: Any, preferred_host: str = "", *, flow: dict[str, Any] | None = None) -> Any:
    pages = [p for p in (bctx.pages if bctx else []) if not p.is_closed()]
    if not pages:
        return None
    web_pages = [
        p
        for p in pages
        if not str(p.url or "").lower().startswith(("chrome://", "chrome-extension://", "devtools://"))
    ]
    pool_pages = web_pages or pages
    if flow is not None:
        in_warmup = bool(flow.get("gmail_warmup_enabled") and not flow.get("gmail_warmup_done"))
        gmail_pg = flow.get("_gmail_page")
        target_pg = flow.get("_target_page")
        if in_warmup:
            for p in reversed(pool_pages):
                if "accounts.google.com" in str(p.url or "").lower():
                    return p
            if gmail_pg is not None and not gmail_pg.is_closed():
                return gmail_pg
            for p in reversed(pool_pages):
                if "mail.google.com" in str(p.url or "").lower():
                    return p
            return pool_pages[0]
        if flow.get("gmail_warmup_done"):
            non_gmail = [p for p in pool_pages if p is not gmail_pg and "mail.google.com" not in str(p.url or "").lower()]
            if non_gmail:
                pool_pages = non_gmail
            for p in reversed(pool_pages):
                if "accounts.google.com" in str(p.url or "").lower():
                    return p
            if preferred_host:
                for p in reversed(pool_pages):
                    if preferred_host in str(p.url or "").lower():
                        return p
            if target_pg is not None and not target_pg.is_closed() and target_pg in pool_pages:
                return target_pg
    # Prefer Google SSO popup/tab while active
    for p in reversed(pool_pages):
        if "accounts.google.com" in str(p.url or "").lower():
            return p
    if preferred_host:
        for p in reversed(pool_pages):
            if preferred_host in str(p.url or "").lower():
                return p
    return pool_pages[-1]


def _run_flow_worker(root: Path, flow: dict[str, Any], *, pools_mod: Any) -> None:
    fid = flow["flow_id"]
    platform = str(flow.get("platform") or "default")
    adapter = PLATFORM_ADAPTERS.get(platform, PLATFORM_ADAPTERS["default"])
    pool = str(flow.get("pool") or "")
    slot = str(flow.get("account") or "")
    email = str(flow.get("email") or "")
    target_url = str(flow.get("target_url") or adapter["target_url"])
    cdp_port = int(flow.get("cdp_port") or 0)
    auto_fill_password = bool(flow.get("auto_fill_password", True))
    pause_on_2fa = bool(adapter.get("pause_on_2fa", True))

    creds = _cred_lookup.load_credentials_for_account(root, pool=pool, acct=slot, email=email)
    pw_val = str(creds.get("password") or creds.get("cursor_password") or "").strip()
    totp_sec = str(creds.get("totp_secret") or "").strip()
    pw_filled = False
    totp_filled = False
    last_sso_ts = 0.0
    sso_attempts = 0
    last_sso_url = ""
    last_pre_ts = 0.0
    pre_attempts = 0
    keep_open = bool(flow.get("keep_open"))
    keep_browser_alive = False
    tile_clicked = False
    email_filled = False
    nav_settings_attempts = 0
    chrome_err_retries = 0
    gmail_load_ticks = 0
    stalled_ticks = 0
    last_seen_url = ""
    last_body_len = 0
    auto_rounds = 0
    idle_reason = ""
    final_state = "closed"

    try:
        try:
            from patchright.sync_api import sync_playwright  # type: ignore
        except Exception:
            from playwright.sync_api import sync_playwright  # type: ignore
    except Exception as exc:
        _set_flow_state(flow, "needs_human", human_reason_code="manual_login", human_banner=f"Playwright 不可用 ({exc})，请直接在远程桌面手动完成登录。")
        _append_flow_log(flow, f"Playwright 导入失败: {exc}")
        return

    with sync_playwright() as pw:
        br = None
        last_cdp_err = ""
        direct_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        for _ in range(16):
            if flow.get("_cancel_event").is_set():
                _teardown_flow(root, flow, pools_mod=pools_mod, final_state="cancelled", reason="user_cancel")
                return
            try:
                # Resolve ws:// URL bypassing systemd HTTP_PROXY=127.0.0.1:7890 (no NO_PROXY in unit env)
                cdp_endpoint = f"http://127.0.0.1:{cdp_port}"
                try:
                    with direct_opener.open(f"http://127.0.0.1:{cdp_port}/json/version", timeout=3.0) as vr:
                        vdoc = json.loads(vr.read().decode("utf-8", errors="ignore"))
                        ws_u = str(vdoc.get("webSocketDebuggerUrl") or "").strip()
                        if ws_u.startswith("ws://"):
                            cdp_endpoint = ws_u
                except Exception as vexc:
                    last_cdp_err = f"version:{type(vexc).__name__}:{str(vexc)[:80]}"
                    time.sleep(0.5)
                    continue
                br = pw.chromium.connect_over_cdp(cdp_endpoint, timeout=8000)
                break
            except Exception as cexc:
                last_cdp_err = f"{type(cexc).__name__}:{str(cexc)[:100]}"
                time.sleep(0.5)
        if br is None or not br.contexts:
            _set_flow_state(flow, "needs_human", human_reason_code="manual_login", human_banner="浏览器已打开，但 CDP 附加超时，请直接在远程桌面操作完成后点「立即核验」。")
            _append_flow_log(flow, f"CDP connect timeout ({last_cdp_err}), staying alive for manual control")
            while not flow.get("_cancel_event").is_set():
                last_act = float(flow.get("last_activity_at") or time.time())
                if (time.time() - last_act) >= int(flow.get("idle_timeout_sec") or DEFAULT_IDLE_TIMEOUT_SEC):
                    idle_reason = "idle_timeout"
                    break
                time.sleep(1.5)
            _teardown_flow(root, flow, pools_mod=pools_mod, final_state="cancelled" if flow.get("_cancel_event").is_set() else "closed", reason=idle_reason or "user_cancel")
            return

        bctx = br.contexts[0]
        try:
            max_init = 2 if flow.get("gmail_warmup_enabled") else 1
            trimmed_n = gws.trim_startup_extra_pages(bctx, max_keep=max_init)
            if trimmed_n:
                _append_flow_log(flow, f"已自动清理启动残留冗余标签页 ({trimmed_n} 个)")
        except Exception:
            pass
        if pool in ("onemin", "apinex"):
            cap_hdrs = flow.setdefault("_captured_headers", {})
            def _on_ctx_req(req: Any) -> None:
                try:
                    ru = str(req.url or "").lower()
                    hdrs = req.headers or {}
                    if pool == "onemin" and "1min.ai" in ru:
                        ak_h = hdrs.get("api-key") or ""
                        if ak_h and len(ak_h) >= 24:
                            cap_hdrs["api_key"] = ak_h
                        xh = hdrs.get("x-auth-token") or hdrs.get("X-Auth-Token") or ""
                        if xh and len(xh) >= 24:
                            cap_hdrs["jwt_token"] = xh
                        ah = hdrs.get("authorization") or ""
                        if ah.lower().startswith("bearer ") and len(ah[7:].strip()) >= 24:
                            cap_hdrs["jwt_token"] = ah[7:].strip()
                    elif pool == "apinex" and "apinex.bond" in ru:
                        ah = hdrs.get("authorization") or ""
                        m_ap = re.search(r"\b(sk-apx-[A-Za-z0-9_-]{16,128})\b", ah)
                        if m_ap:
                            cap_hdrs["api_key"] = m_ap.group(1)
                except Exception:
                    pass
            try:
                bctx.on("request", _on_ctx_req)
            except Exception:
                pass
        if flow.get("gmail_warmup_enabled") and bctx.pages:
            flow["_gmail_page"] = bctx.pages[0]
        _set_flow_state(flow, "auto_stepping", last_step="cdp_attached")
        _append_flow_log(flow, f"已附加 CDP :{cdp_port}，开始自动步进 ({platform})")
        if _is_latest_active_flow_on_display(flow):
            try:
                pools_mod._focus_pid_x11_window(
                    str(flow.get("display") or ":98"),
                    int(flow.get("pid") or 0),
                    profile_dir=flow.get("profile_dir"),
                    wait_sec=1.2,
                )
            except Exception:
                pass
        preferred_host = "kaggle.com" if platform == "kaggle" else ("colab.research.google.com" if platform == "colab" else "")
        oai_email_filled = False
        other_acct_clicked = False

        while not flow.get("_cancel_event").is_set():
            now = time.time()
            last_act = float(flow.get("last_activity_at") or now)
            idle_limit = int(flow.get("idle_timeout_sec") or DEFAULT_IDLE_TIMEOUT_SEC)
            if (now - last_act) >= idle_limit:
                idle_reason = "idle_timeout"
                final_state = "closed"
                _append_flow_log(flow, f"空闲超过 {idle_limit}s，触发自动回收")
                break

            in_gmail_warmup = bool(flow.get("gmail_warmup_enabled") and not flow.get("gmail_warmup_done"))
            page = _pick_active_page(bctx, preferred_host=preferred_host, flow=flow)
            if page is None:
                idle_reason = "browser_closed"
                final_state = "closed"
                break

            # Handle explicit manual Verify Now request
            verify_evt: threading.Event = flow["_verify_now_event"]
            explicit_verify = verify_evt.is_set()
            if explicit_verify:
                verify_evt.clear()
                flow["last_activity_at"] = now
                if in_gmail_warmup:
                    try:
                        gm_t = str(page.title() or "")
                    except Exception:
                        gm_t = ""
                    try:
                        gm_b = str(page.evaluate("() => (document.body && document.body.innerText) || ''") or "")
                    except Exception:
                        gm_b = ""
                    gm_st = _evaluate_gmail_warmup_page(bctx, page, email, gm_b, gm_t)
                    if gm_st.get("status") == "ready":
                        _set_flow_state(flow, "auto_stepping", last_step="gmail_warmup_ready")
                        _open_target_tab_after_gmail_warmup(root, flow, bctx, page, pools_mod=pools_mod)
                        tile_clicked = email_filled = pw_filled = totp_filled = False
                        stalled_ticks = nav_settings_attempts = 0
                        last_sso_ts = 0.0
                        sso_attempts = 0
                        last_sso_url = ""
                        time.sleep(2.2)
                        continue
                    _set_flow_state(
                        flow,
                        "needs_human",
                        human_reason_code="manual_login",
                        human_banner=f"Tab 1 Gmail 尚未完成登录，请先在本标签页登录 {email}；完成后系统会自动新开标签页打开 {flow.get('platform_label') or platform}。",
                        last_step="gmail_warmup_pending",
                    )
                    _append_flow_log(flow, "收到立即核验，但 Tab 1 Gmail 仍未登录完成")
                    time.sleep(1.5)
                    continue
                _set_flow_state(flow, "verifying", last_step="manual_verify_now")
                _append_flow_log(flow, "收到人工触发「立即核验」，正在检查完成状态...")
                vres = _verify_page(root, flow, bctx, page, pools_mod=pools_mod, explicit_verify=True)
                flow["verify_detail"] = str(vres.get("detail") or "")
                if vres.get("verified"):
                    _append_flow_log(flow, f"核验成功: {vres['detail']}")
                    _set_flow_state(flow, "verified", verify_detail=vres["detail"], last_step="verified")
                    cb = flow.get("_on_state_change")
                    if callable(cb):
                        try:
                            cb()
                        except Exception:
                            pass
                    if keep_open:
                        gm_pg = flow.get("_gmail_page")
                        gm_u = str(flow.get("gmail_warmup_url") or "")
                        if gm_pg is not None and not gm_pg.is_closed() and gm_u:
                            try:
                                gcu = str(getattr(gm_pg, "url", "") or "").lower()
                                if "accounts.google.com" in gcu:
                                    gm_pg.goto(gm_u, wait_until="domcontentloaded", timeout=15000)
                            except Exception:
                                pass
                        try:
                            page.bring_to_front()
                        except Exception:
                            pass
                        try:
                            pools_mod._focus_pid_x11_window(str(flow.get("display") or ":98"), int(flow.get("pid") or 0), profile_dir=flow.get("profile_dir"))
                        except Exception:
                            pass
                        sid_open = str(flow.get("session_id") or "")
                        if sid_open:
                            with pools_mod._OPEN_DESKTOP_LOCK:
                                s_open = pools_mod._OPEN_DESKTOP_SESSIONS.get(sid_open)
                                if s_open is not None:
                                    s_open["verified_open"] = True
                                    s_open["verified_at"] = int(time.time())
                                    s_open["login_hint"] = "page_ready"
                                    s_open["current_url"] = str(getattr(page, "url", "") or s_open.get("current_url") or "")
                        keep_browser_alive = True
                        final_state = "verified"
                        idle_reason = "verified_keep_open"
                        break
                    time.sleep(VERIFIED_TEARDOWN_GRACE_SEC)
                    final_state = "verified"
                    idle_reason = "verified_complete"
                    break
                rc = str(vres.get("reason_code") or "manual_login")
                banner_txt = str(vres.get("detail") or "") if vres.get("status") in ("probe_failed", "oauth_failed") else HUMAN_REASON_BANNERS.get(rc, str(vres.get("detail") or ""))
                if rc == "account_banned" or vres.get("status") == "banned":
                    _prepare_banned_flow_failure(root, flow, platform=platform, slot=slot, email=email, detail=banner_txt, persist_kaggle=False)
                    final_state = "failed"
                    idle_reason = "account_banned"
                    keep_browser_alive = False
                    break
                _set_flow_state(flow, "needs_human", human_reason_code=rc, human_banner=banner_txt, verify_detail=str(vres.get("detail") or ""), last_step=f"verify_pending:{rc}")
                _append_flow_log(flow, f"暂未完成: {vres.get('detail')}")
                time.sleep(1.5)
                continue

            cur_state = str(flow.get("state") or "")
            if cur_state == "needs_human":
                if in_gmail_warmup:
                    try:
                        gm_u = str(getattr(page, "url", "") or "")
                        gm_t = str(page.title() or "")
                        gm_b = str(page.evaluate("() => (document.body && document.body.innerText) || ''") or "")
                    except Exception:
                        gm_u, gm_t, gm_b = "", "", ""
                    gm_st = _evaluate_gmail_warmup_page(bctx, page, email, gm_b, gm_t)
                    if gm_st.get("status") == "ready":
                        _set_flow_state(flow, "auto_stepping", last_step="gmail_warmup_ready")
                        _open_target_tab_after_gmail_warmup(root, flow, bctx, page, pools_mod=pools_mod)
                        tile_clicked = email_filled = pw_filled = totp_filled = False
                        stalled_ticks = nav_settings_attempts = 0
                        last_sso_ts = 0.0
                        sso_attempts = 0
                        last_sso_url = ""
                        time.sleep(2.2)
                        continue
                    if "accounts.google.com" in gm_u.lower() and not _page_has_visible_captcha(page):
                        has_pw_nh = _has_visible_selector(page, 'input[type="password"], input[name="Passwd"]')
                        has_totp_nh = _has_visible_selector(page, 'input#totpPin, input[name="totpPin"]')
                        if (has_pw_nh and pw_val and auto_fill_password and not pw_filled) or (has_totp_nh and totp_sec and auto_fill_password and not totp_filled):
                            _set_flow_state(flow, "auto_stepping", last_step="resume_after_challenge")
                            _append_flow_log(flow, "检测到安全挑战已放行至密码/2FA步骤，自动恢复步进")
                            time.sleep(0.8)
                            continue
                    time.sleep(2.2)
                    continue
                # Keep polling passively every 2.5s so once the user completes phone/2FA/login we auto-verify!
                try:
                    vres = _verify_page(root, flow, bctx, page, pools_mod=pools_mod, explicit_verify=False)
                except Exception:
                    vres = {"verified": False}
                if vres.get("status") == "needs_registration" and platform == "kaggle":
                    _set_flow_state(flow, "auto_stepping", last_step="resume_kaggle_registration")
                    _append_flow_log(flow, "检测到已完成授权并进入 Kaggle 注册引导，自动继续完成注册")
                    time.sleep(0.8)
                    continue
                if "accounts.google.com" in str(getattr(page, "url", "") or "").lower() and not _page_has_visible_captcha(page):
                    has_pw_nh = _has_visible_selector(page, 'input[type="password"], input[name="Passwd"]')
                    has_totp_nh = _has_visible_selector(page, 'input#totpPin, input[name="totpPin"]')
                    if (has_pw_nh and pw_val and auto_fill_password and not pw_filled) or (has_totp_nh and totp_sec and auto_fill_password and not totp_filled):
                        _set_flow_state(flow, "auto_stepping", last_step="resume_after_challenge")
                        _append_flow_log(flow, "检测到安全挑战已放行至密码/2FA步骤，自动恢复步进")
                        time.sleep(0.8)
                        continue
                if vres.get("status") == "need_settings_nav" and platform == "kaggle" and nav_settings_attempts < 2:
                    nav_settings_attempts += 1
                    _append_flow_log(flow, "检测到已登录 Kaggle，自动跳转 /settings/account 读取账号信息")
                    try:
                        page.goto("https://www.kaggle.com/settings/account", wait_until="domcontentloaded", timeout=25000)
                        _set_flow_state(flow, "auto_stepping", last_step="nav_kaggle_settings")
                    except Exception:
                        pass
                    time.sleep(1.8)
                    continue
                if vres.get("verified"):
                    _set_flow_state(flow, "verifying", last_step="auto_verified")
                    _append_flow_log(flow, f"自动检测到完成信号: {vres['detail']}")
                    _set_flow_state(flow, "verified", verify_detail=vres["detail"], last_step="verified")
                    cb = flow.get("_on_state_change")
                    if callable(cb):
                        try:
                            cb()
                        except Exception:
                            pass
                    if keep_open:
                        gm_pg = flow.get("_gmail_page")
                        gm_u = str(flow.get("gmail_warmup_url") or "")
                        if gm_pg is not None and not gm_pg.is_closed() and gm_u:
                            try:
                                gcu = str(getattr(gm_pg, "url", "") or "").lower()
                                if "accounts.google.com" in gcu:
                                    gm_pg.goto(gm_u, wait_until="domcontentloaded", timeout=15000)
                            except Exception:
                                pass
                        try:
                            page.bring_to_front()
                        except Exception:
                            pass
                        try:
                            pools_mod._focus_pid_x11_window(str(flow.get("display") or ":98"), int(flow.get("pid") or 0), profile_dir=flow.get("profile_dir"))
                        except Exception:
                            pass
                        sid_open = str(flow.get("session_id") or "")
                        if sid_open:
                            with pools_mod._OPEN_DESKTOP_LOCK:
                                s_open = pools_mod._OPEN_DESKTOP_SESSIONS.get(sid_open)
                                if s_open is not None:
                                    s_open["verified_open"] = True
                                    s_open["verified_at"] = int(time.time())
                                    s_open["login_hint"] = "page_ready"
                                    s_open["current_url"] = str(getattr(page, "url", "") or s_open.get("current_url") or "")
                        keep_browser_alive = True
                        final_state = "verified"
                        idle_reason = "verified_keep_open"
                        break
                    time.sleep(VERIFIED_TEARDOWN_GRACE_SEC)
                    final_state = "verified"
                    idle_reason = "verified_complete"
                    break
                try:
                    nh_u = str(getattr(page, "url", "") or "").lower()
                    if "accounts.google.com" in nh_u and str(flow.get("oauth_status") or "") != "probe_failed" and not _page_has_visible_captcha(page):
                        has_pw_nh = _has_visible_selector(page, 'input[type="password"], input[name="Passwd"]')
                        has_totp_nh = _has_visible_selector(page, 'input#totpPin, input[name="totpPin"]')
                        if (has_pw_nh and pw_val and auto_fill_password and not pw_filled) or (has_totp_nh and totp_sec and auto_fill_password and not totp_filled):
                            _set_flow_state(flow, "auto_stepping", last_step="resume_after_challenge")
                            _append_flow_log(flow, "检测到 Google 验证页面已切到密码/2FA步骤，自动恢复步进")
                            time.sleep(0.8)
                            continue
                except Exception:
                    pass
                time.sleep(2.5)
                continue

            # Ensure initial URL navigation / transient proxy error retry
            active_nav_url = str(flow.get("gmail_warmup_url") or target_url) if in_gmail_warmup else target_url
            cur_url = str(getattr(page, "url", "") or "")
            if not cur_url or cur_url.startswith("about:blank"):
                try:
                    page.goto(active_nav_url, wait_until="domcontentloaded", timeout=30000)
                    _append_flow_log(flow, f"打开页面: {active_nav_url}")
                    stalled_ticks = 0
                    time.sleep(2.0)
                    continue
                except Exception as exc:
                    _append_flow_log(flow, f"目标页加载异常: {str(exc)[:100]}")
            if cur_url.startswith("chrome-error://") and chrome_err_retries < 2:
                chrome_err_retries += 1
                _append_flow_log(flow, f"检测到页面网络/代理瞬断 ({cur_url})，正在重试打开 ({chrome_err_retries}/2)")
                try:
                    page.goto(active_nav_url, wait_until="domcontentloaded", timeout=30000)
                except Exception:
                    pass
                stalled_ticks = 0
                time.sleep(2.5)
                continue

            try:
                title = str(page.title() or "")
            except Exception:
                title = ""
            try:
                body = str(page.evaluate("() => (document.body && document.body.innerText) || ''") or "")
            except Exception:
                body = ""
            with _FLOW_LOCK:
                flow["current_url"] = cur_url
                flow["page_title"] = title

            if cur_url != last_seen_url or abs(len(body) - last_body_len) > 40:
                last_seen_url = cur_url
                last_body_len = len(body)
                stalled_ticks = 0

            # 0) If Antigravity OAuth flow landed on Google marketing page or oauth/error, jump back to full oauth_auth_url!
            if platform == "antigravity" and (
                "google.com/account/about" in cur_url.lower()
                or ("accounts.google.com/signin/oauth/error" in cur_url.lower() and "response_type" in body.lower())
            ):
                auth_url = str(flow.get("oauth_auth_url") or "").strip()
                if auth_url and nav_settings_attempts < 2:
                    nav_settings_attempts += 1
                    _append_flow_log(flow, "检测到 OAuth 参数丢失或落入介绍页，自动跳回完整 Antigravity OAuth 授权页")
                    try:
                        page.goto(auth_url, wait_until="domcontentloaded", timeout=25000)
                    except Exception:
                        pass
                    stalled_ticks = 0
                    time.sleep(2.0)
                    continue

            # 0b) If in Tab 1 Gmail warm-up, confirm Gmail login before opening Tab 2 target
            if in_gmail_warmup:
                gm_st = _evaluate_gmail_warmup_page(bctx, page, email, body, title)
                gm_code = gm_st.get("status")
                if gm_code == "marketing_page":
                    sl_u = (
                        "https://accounts.google.com/ServiceLogin?service=mail&passive=true&continue="
                        + urllib.parse.quote(str(flow.get("gmail_warmup_url") or "https://mail.google.com/mail/u/0/#inbox"), safe="")
                    )
                    _append_flow_log(flow, "Tab 1 落入 Gmail 介绍页，跳转 ServiceLogin 校验邮箱登录态...")
                    try:
                        page.goto(sl_u, wait_until="domcontentloaded", timeout=30000)
                    except Exception:
                        pass
                    stalled_ticks = 0
                    time.sleep(2.0)
                    continue
                if gm_code == "account_mismatch":
                    if _is_latest_active_flow_on_display(flow):
                        pools_mod._focus_pid_x11_window(str(flow.get("display") or ":98"), int(flow.get("pid") or 0), profile_dir=flow.get("profile_dir"))
                    _set_flow_state(
                        flow,
                        "needs_human",
                        human_reason_code="account_mismatch",
                        human_banner=f"Tab 1 Gmail 当前已登录账号为 {gm_st.get('verified_email')}，与目标 {email} 不一致；请在远程桌面切换正确 Gmail 后继续。",
                        last_step="gmail_account_mismatch",
                    )
                    _append_flow_log(flow, f"Tab 1 Gmail 账号不一致 ({gm_st.get('verified_email')} != {email})")
                    time.sleep(1.5)
                    continue
                if gm_code == "ready":
                    _open_target_tab_after_gmail_warmup(root, flow, bctx, page, pools_mod=pools_mod)
                    tile_clicked = email_filled = pw_filled = totp_filled = False
                    stalled_ticks = nav_settings_attempts = 0
                    last_sso_ts = 0.0
                    sso_attempts = 0
                    last_sso_url = ""
                    time.sleep(2.2)
                    continue
                if gm_code == "loading" and gmail_load_ticks < 6:
                    gmail_load_ticks += 1
                    time.sleep(1.5)
                    continue

            # 1) Scroll privacy/terms modals first so disabled buttons unlock
            scrolled = _scroll_privacy_dialogs(page)
            if scrolled:
                _append_flow_log(flow, f"已滚动隐私/协议弹窗到底部 ({scrolled})")
                stalled_ticks = 0
                time.sleep(0.6)

            # 2) Check Kaggle already-logged-in redirect or hydrating /settings/account SPA
            if platform == "kaggle" and "kaggle.com" in cur_url.lower():
                kstate = evaluate_kaggle_page_state(cur_url, title, body)
                if kstate["status"] == "logged_in_need_settings" and nav_settings_attempts < 2:
                    nav_settings_attempts += 1
                    _append_flow_log(flow, "已进入 Kaggle，自动跳转 /settings/account 读取账号信息")
                    try:
                        page.goto("https://www.kaggle.com/settings/account", wait_until="domcontentloaded", timeout=25000)
                    except Exception:
                        pass
                    stalled_ticks = 0
                    time.sleep(2.2)
                    continue
                if kstate["status"] == "needs_registration":
                    reg_clicked = False
                    for cb_sel in ('button:has-text("OK, Got it.")', 'button:has-text("Accept")'):
                        try:
                            cbloc = page.locator(cb_sel).first
                            if cbloc.count() > 0 and cbloc.is_visible():
                                cbloc.click(timeout=1200, no_wait_after=True)
                                time.sleep(0.3)
                                break
                        except Exception:
                            pass
                    try:
                        _low_reg = str(body or "").lower()
                        _un_cur = ""
                        try:
                            _un_cur = str(page.locator('input[name="userName"]').first.input_value(timeout=300) or "").strip()
                        except Exception:
                            pass
                        if any(m in _low_reg for m in ("at least 6 characters", "already taken", "username is not available", "invalid username")) or (bool(_un_cur) and len(_un_cur) < 6):
                            _edb = page.locator('button[aria-label="Edit your profile URL"], button:has-text("Edit")').first
                            if _edb.count() > 0 and _edb.is_visible():
                                _edb.click(timeout=1200, no_wait_after=True)
                                time.sleep(0.5)
                            _uinp = page.locator('input[name="userName"]:not([type="hidden"]), input[aria-label*="username" i], input[type="text"]:not([name="displayName"])').first
                            if _uinp.count() > 0 and _uinp.is_visible():
                                _cu = re.sub(r"[^a-z0-9]", "", str(slot or email.split("@")[0]).lower())
                                if len(_cu) < 6:
                                    _cu = (_cu + "media88")[:12]
                                _uinp.fill((_cu[:16] + ("k" if auto_rounds > 0 else ""))[:20], timeout=1200)
                                time.sleep(0.5)
                    except Exception:
                        pass
                    for rsel in (
                        'button:has-text("Next")',
                        'button:has-text("I Agree")',
                        'button:has-text("Agree & Continue")',
                        'button:has-text("Create account")',
                        'button:has-text("I agree")',
                        'button:has-text("Continue")',
                        'button:has-text("Finish")',
                    ):
                        try:
                            rloc = page.locator(rsel).first
                            if rloc.count() > 0 and rloc.is_visible():
                                rloc.click(timeout=2500, no_wait_after=True)
                                _append_flow_log(flow, f"Kaggle 首次关联注册自动点击: {rsel}")
                                reg_clicked = True
                                stalled_ticks = 0
                                auto_rounds += 1
                                time.sleep(2.2)
                                break
                        except Exception:
                            pass
                    if reg_clicked:
                        continue
                if kstate["status"] == "loading_settings" and stalled_ticks < 10:
                    try:
                        page.evaluate("() => window.scrollBy(0, 320)")
                    except Exception:
                        pass
                    stalled_ticks += 1
                    time.sleep(1.5)
                    continue

            # 3) Always dismiss safe cookie / onboarding banners before judging human gates
            #    (Skip clicking Next/Continue when Google signin has a visible email/pw/TOTP input not filled yet)
            _skip_consent_for_input = (
                "accounts.google.com" in cur_url.lower()
                and (
                    _has_visible_selector(page, 'input[type="email"], input#identifierId')
                    or _has_visible_selector(page, 'input[type="password"], input[name="Passwd"]')
                    or _has_visible_selector(page, 'input#totpPin, input[name="totpPin"]')
                )
            )
            ck_hit = "" if _skip_consent_for_input else _click_exact_button(page, mode="consent")
            if ck_hit and ck_hit in ("ok, got it", "got it", "accept", "accept all", "accept cookies", "accept all cookies", "allow all", "allow cookies", "aceitar", "aceitar tudo", "aceptar", "aceptar todo", "同意", "接受", "接受全部", "全部接受", "我知道了", "知道了"):
                _append_flow_log(flow, f"自动点击 Cookie/提示按钮: {ck_hit}")
                auto_rounds += 1
                stalled_ticks = 0
                time.sleep(1.0)
                continue

            # 4) Check if already verified! (Skipped while Tab 1 Gmail warm-up is active)
            vres: dict[str, Any] = {"verified": False}
            if not in_gmail_warmup:
                vres = _verify_page(root, flow, bctx, page, pools_mod=pools_mod, explicit_verify=False)
                if vres.get("verified"):
                    _set_flow_state(flow, "verifying", last_step="auto_verified")
                    _append_flow_log(flow, f"核验完成: {vres['detail']}")
                    _set_flow_state(flow, "verified", verify_detail=vres["detail"], last_step="verified")
                    cb = flow.get("_on_state_change")
                    if callable(cb):
                        try:
                            cb()
                        except Exception:
                            pass
                    if keep_open:
                        gm_pg = flow.get("_gmail_page")
                        gm_u = str(flow.get("gmail_warmup_url") or "")
                        if gm_pg is not None and not gm_pg.is_closed() and gm_u:
                            try:
                                gcu = str(getattr(gm_pg, "url", "") or "").lower()
                                if "accounts.google.com" in gcu:
                                    gm_pg.goto(gm_u, wait_until="domcontentloaded", timeout=15000)
                            except Exception:
                                pass
                        try:
                            page.bring_to_front()
                        except Exception:
                            pass
                        try:
                            pools_mod._focus_pid_x11_window(str(flow.get("display") or ":98"), int(flow.get("pid") or 0), profile_dir=flow.get("profile_dir"))
                        except Exception:
                            pass
                        sid_open = str(flow.get("session_id") or "")
                        if sid_open:
                            with pools_mod._OPEN_DESKTOP_LOCK:
                                s_open = pools_mod._OPEN_DESKTOP_SESSIONS.get(sid_open)
                                if s_open is not None:
                                    s_open["verified_open"] = True
                                    s_open["verified_at"] = int(time.time())
                                    s_open["login_hint"] = "page_ready"
                                    s_open["current_url"] = str(getattr(page, "url", "") or s_open.get("current_url") or "")
                        keep_browser_alive = True
                        final_state = "verified"
                        idle_reason = "verified_keep_open"
                        break
                    time.sleep(VERIFIED_TEARDOWN_GRACE_SEC)
                    final_state = "verified"
                    idle_reason = "verified_complete"
                    break
                if vres.get("status") == "banned" or vres.get("reason_code") == "account_banned":
                    _prepare_banned_flow_failure(root, flow, platform=platform, slot=slot, email=email, detail=str(vres.get("detail") or ""), persist_kaggle=False)
                    final_state = "failed"
                    idle_reason = "account_banned"
                    keep_browser_alive = False
                    break

            # 5) Check human takeover gates strictly (phone verify / SMS / 2FA / CAPTCHA / security challenge)
            has_cap = _page_has_visible_captcha(page)
            has_pw = _has_visible_selector(page, 'input[type="password"], input[name="Passwd"]')
            has_totp = _has_visible_selector(page, 'input#totpPin, input[name="totpPin"]')
            has_tel = _has_visible_selector(page, 'input[type="tel"]')
            rc, banner = classify_human_gate(
                platform,
                cur_url,
                title,
                body,
                has_visible_captcha=has_cap,
                has_visible_password=has_pw,
                has_visible_totp=has_totp,
                has_visible_tel=has_tel,
                has_creds_password=bool(pw_val and auto_fill_password),
                has_creds_totp=bool(totp_sec and auto_fill_password and not totp_filled),
                pause_on_2fa=pause_on_2fa,
            )
            if rc and in_gmail_warmup:
                banner = f"[步骤 1/2 · Gmail 会话校验] {banner}（完成 Gmail 登录后将自动保存会话并新开标签页打开 {flow.get('platform_label') or platform}，无需在目标站点重登）"
            if platform == "antigravity" and str(vres.get("status") or "") == "exchanging":
                stalled_ticks = 0
                time.sleep(1.0)
                continue
            if vres.get("status") == "probe_failed":
                val_u = str(flow.get("oauth_validation_url") or flow.get("oauth_appeal_url") or "").strip()
                if val_u and flow.get("_auto_opened_validation_url") != val_u:
                    flow["_auto_opened_validation_url"] = val_u
                    try:
                        _append_flow_log(flow, "已在服务器远程桌面 (:98) 自动打开 Google 验证/申诉页")
                        page.goto(val_u, wait_until="domcontentloaded", timeout=25000)
                    except Exception as _ne:
                        _append_flow_log(flow, f"自动跳转验证页失败（可点击按钮手动打开）: {str(_ne)[:100]}")
                if _is_latest_active_flow_on_display(flow):
                    pools_mod._focus_pid_x11_window(str(flow.get("display") or ":98"), int(flow.get("pid") or 0), profile_dir=flow.get("profile_dir"))
                extra_detail = str(vres.get("detail") or "")
                _set_flow_state(flow, "needs_human", human_reason_code="manual_login", human_banner=extra_detail, verify_detail=extra_detail, last_step="paused:probe_failed")
                _append_flow_log(flow, f"Antigravity 登录校验失败，保留窗口供查看/验证: {extra_detail}")
                time.sleep(1.5)
                continue
            if rc:
                if rc == "account_banned":
                    _prepare_banned_flow_failure(root, flow, platform=platform, slot=slot, email=email, detail=banner, persist_kaggle=True)
                    final_state = "failed"
                    idle_reason = "account_banned"
                    keep_browser_alive = False
                    break
                if (
                    os.environ.get("AGUI_AUTO_FREEFALL", "1") != "0"
                    and rc in ("account_mismatch", "manual_login", "security_challenge")
                    and not has_cap
                    and not (has_pw and not (pw_val and auto_fill_password))
                    and not (has_totp and not totp_sec)
                    and not has_tel
                    and int(flow.get("_ff_gate_attempts") or 0) < 1
                ):
                    flow["_ff_gate_attempts"] = int(flow.get("_ff_gate_attempts") or 0) + 1
                    ff_gate = _run_freefall_for_flow(
                        root,
                        flow,
                        pools_mod=pools_mod,
                        reason_code=rc,
                        banner=banner,
                        auto_trigger=True,
                    )
                    if not ff_gate.get("captcha_blocked") and int(ff_gate.get("mutating_count") or 0) > 0:
                        stalled_ticks = 0
                        time.sleep(1.8)
                        continue
                if _is_latest_active_flow_on_display(flow):
                    pools_mod._focus_pid_x11_window(str(flow.get("display") or ":98"), int(flow.get("pid") or 0), profile_dir=flow.get("profile_dir"))
                extra_detail = str(vres.get("detail") or "")
                _set_flow_state(flow, "needs_human", human_reason_code=rc, human_banner=banner, verify_detail=extra_detail, last_step=f"paused:{rc}")
                _append_flow_log(flow, f"暂停交由人工接管 [{rc}]: {banner}")
                time.sleep(1.2)
                continue

            # 6) Auto-step Google SSO / account chooser / email / password / exact-match onboarding buttons
            acted = False
            low_url = cur_url.lower()
            em_low = str(email or "").strip().lower()
            is_google_mailbox = (not em_low) or em_low.endswith("@gmail.com") or em_low.endswith("@googlemail.com")
            if "accounts.google.com" in low_url:
                if not tile_clicked and _click_google_account_tile(page, email):
                    tile_clicked = True
                    acted = True
                    _append_flow_log(flow, f"Google 账号选择器已点击 {email}")
                    time.sleep(2.2)
                elif not email_filled and email and _has_visible_selector(page, 'input[type="email"], input#identifierId'):
                    try:
                        page.locator('input[type="email"], input#identifierId').first.fill(email)
                        page.keyboard.press("Enter")
                        email_filled = True
                        acted = True
                        _append_flow_log(flow, "已自动填入目标邮箱并继续")
                        time.sleep(2.2)
                    except Exception:
                        pass
                elif not other_acct_clicked and "accountchooser" in low_url and not email_filled and _click_other_google_account(page):
                    other_acct_clicked = True
                    acted = True
                    _append_flow_log(flow, "账号选择器中未见目标邮箱，已点击「使用其他账号」")
                    time.sleep(2.0)
                elif has_pw and auto_fill_password and pw_val and not pw_filled:
                    try:
                        page.locator('input[type="password"], input[name="Passwd"]').first.fill(pw_val)
                        page.keyboard.press("Enter")
                        pw_filled = True
                        acted = True
                        _append_flow_log(flow, "已自动填入密码并继续（密码仅内存使用，未记录）")
                        time.sleep(2.5)
                    except Exception:
                        pass
                elif has_totp and auto_fill_password and totp_sec and not totp_filled:
                    try:
                        t_info = pools_mod.compute_totp(totp_sec)
                        t_code = str(t_info.get("code") or "").strip() if t_info.get("available") else ""
                        if t_code:
                            page.locator('input#totpPin, input[name="totpPin"]').first.fill(t_code)
                            page.keyboard.press("Enter")
                            totp_filled = True
                            acted = True
                            _append_flow_log(flow, "已自动填入 2FA TOTP 验证码并继续")
                            time.sleep(2.5)
                    except Exception:
                        pass
                elif has_pw and pw_filled and stalled_ticks >= 3:
                    _set_flow_state(flow, "needs_human", human_reason_code="manual_login", human_banner="已填入密码但未自动跳转（可能密码错误或需验证码），请在远程桌面确认。", last_step="pw_retry_stopped")
                    _append_flow_log(flow, "密码提交后未离开密码页，停止重试转人工")
                    continue

            if not acted and "accounts.google.com" not in low_url and not vres.get("verified"):
                dom_prep = _prepare_free_platform_dom(page, pool, wait_gsi_ms=(6500 if pool == "onemin" else 0))
                if dom_prep.get("terms_checked"):
                    acted = True
                    _append_flow_log(flow, "已自动勾选平台协议复选框")
                    time.sleep(0.8)
                if pool in ("chatgpt-web", "chatgpt") and not is_google_mailbox and ("auth.openai.com" in low_url or "chatgpt.com" in low_url):
                    if not oai_email_filled and email and _has_visible_selector(page, 'input[type="email"], input[name="email"], input#email-input'):
                        try:
                            page.locator('input[type="email"], input[name="email"], input#email-input').first.fill(email)
                            page.keyboard.press("Enter")
                            oai_email_filled = True
                            acted = True
                            _append_flow_log(flow, f"已自动填入非 Gmail ChatGPT 邮箱并继续 ({email})")
                            time.sleep(2.2)
                        except Exception:
                            pass
                    elif has_pw and auto_fill_password and pw_val and not pw_filled:
                        try:
                            page.locator('input[type="password"]').first.fill(pw_val)
                            page.keyboard.press("Enter")
                            pw_filled = True
                            acted = True
                            _append_flow_log(flow, "已自动填入 ChatGPT 账号密码并继续（密码仅内存使用，未记录）")
                            time.sleep(2.5)
                        except Exception:
                            pass
                if last_sso_url and cur_url and cur_url.split("?", 1)[0] != last_sso_url.split("?", 1)[0]:
                    sso_attempts = 0
                    last_sso_url = ""
                sso_cooldown = 20.0 if pool == "deepseek-web" else 15.0
                sso_max_attempts = 1 if pool == "deepseek-web" else 2
                if (
                    not acted
                    and is_google_mailbox
                    and sso_attempts < sso_max_attempts
                    and (time.time() - last_sso_ts) >= sso_cooldown
                    and not _has_pending_captcha_frame(page)
                ):
                    if pool == "onemin" and not dom_prep.get("gsi_ready"):
                        _append_flow_log(flow, "等待 1min.AI Google 登录组件加载...")
                    sso_hit = _click_exact_button(page, mode="sso")
                    if sso_hit:
                        last_sso_ts = time.time()
                        sso_attempts += 1
                        last_sso_url = cur_url
                        acted = True
                        _append_flow_log(flow, f"自动点击 Google SSO 入口: {sso_hit}")
                        time.sleep(2.8)
                if not acted and pre_attempts < 3 and (time.time() - last_pre_ts) >= 7.0 and ((not is_google_mailbox) or (time.time() - last_sso_ts) >= sso_cooldown) and not _has_pending_captcha_frame(page):
                    pre_hit = _click_exact_button(page, mode="pre")
                    if pre_hit:
                        pre_attempts += 1
                        last_pre_ts = time.time()
                        acted = True
                        _append_flow_log(flow, f"自动点击平台登录入口: {pre_hit}")
                        time.sleep(2.0)

            if not acted and (
                "accounts.google.com/signin/oauth" in low_url
                or not _has_pending_captcha_frame(page)
            ):
                try:
                    cb_res = gws.auto_check_safe_checkboxes(page, max_clicks=8)
                    if cb_res.get("checked"):
                        acted = True
                        lbls = [str(x) for x in (cb_res.get("labels") or []) if x]
                        detail_lbl = (": " + " / ".join(lbls[:2])) if lbls else ""
                        _append_flow_log(flow, f"已自动勾选页面/授权复选框 ({cb_res['checked']} 项){detail_lbl}")
                        time.sleep(0.6)
                except Exception:
                    pass

            if not acted and ck_hit:
                acted = True
                _append_flow_log(flow, f"自动点击引导/授权按钮: {ck_hit}")
                time.sleep(1.8)

            if acted:
                auto_rounds += 1
                stalled_ticks = 0
                flow["auto_rounds"] = auto_rounds
                if auto_rounds >= MAX_AUTO_STEP_ROUNDS:
                    _set_flow_state(flow, "needs_human", human_reason_code="timeout", human_banner=HUMAN_REASON_BANNERS["timeout"], last_step="max_rounds")
                    _append_flow_log(flow, f"达到最大自动步进轮数 ({MAX_AUTO_STEP_ROUNDS})，转为人工接管")
                continue

            if (not str(body or "").strip() or "请稍候" in title or "正在加载" in body or "loading" in title.lower() or "checking session" in body.lower()) and stalled_ticks < 12:
                stalled_ticks += 1
                time.sleep(1.5)
                continue
            stalled_ticks += 1
            # Give React SPA / Google SSO redirects up to ~10.5s (7 ticks * 1.5s) to render before concluding manual takeover
            if platform == "antigravity" and str(vres.get("status") or "") in ("exchanging", "verified"):
                stalled_ticks = 0
                time.sleep(1.0)
                continue
            if stalled_ticks >= 10:
                if (
                    os.environ.get("AGUI_AUTO_FREEFALL", "1") != "0"
                    and not has_cap
                    and int(flow.get("_ff_auto_attempts") or 0) < 2
                ):
                    flow["_ff_auto_attempts"] = int(flow.get("_ff_auto_attempts") or 0) + 1
                    ff_stalled = _run_freefall_for_flow(
                        root,
                        flow,
                        pools_mod=pools_mod,
                        reason_code="manual_login",
                        banner=f"url={cur_url[:120]} title={title[:80]}",
                        auto_trigger=True,
                    )
                    if not ff_stalled.get("captcha_blocked") and (ff_stalled.get("ok") or int(ff_stalled.get("mutating_count") or 0) > 0):
                        stalled_ticks = 0
                        time.sleep(1.8)
                        continue
                if _is_latest_active_flow_on_display(flow):
                    pools_mod._focus_pid_x11_window(str(flow.get("display") or ":98"), int(flow.get("pid") or 0), profile_dir=flow.get("profile_dir"))
                _set_flow_state(flow, "needs_human", human_reason_code="manual_login", human_banner=HUMAN_REASON_BANNERS["manual_login"], last_step="no_more_auto_steps")
                _append_flow_log(flow, "当前页无更多可自动点击的安全步骤，转为人工接管")
                continue

            time.sleep(1.5)

        if flow.get("_cancel_event").is_set() and final_state != "verified":
            final_state = "cancelled"
            idle_reason = idle_reason or "user_cancel"

    _teardown_flow(root, flow, pools_mod=pools_mod, final_state=final_state, reason=idle_reason or final_state, close_browser=(not keep_browser_alive))


def _start_janitor_if_needed(root: Path, pools_mod: Any) -> None:
    global _JANITOR_STARTED
    with _JANITOR_GUARD:
        if _JANITOR_STARTED:
            return
        _JANITOR_STARTED = True

    def _loop() -> None:
        while True:
            time.sleep(JANITOR_INTERVAL_SEC)
            now = time.time()
            stale: list[dict[str, Any]] = []
            with _FLOW_LOCK:
                for f in _FLOWS.values():
                    if f.get("state") in TERMINAL_FLOW_STATES or f.get("_torn_down"):
                        continue
                    last_act = float(f.get("last_activity_at") or f.get("started_at") or now)
                    idle_limit = int(f.get("idle_timeout_sec") or DEFAULT_IDLE_TIMEOUT_SEC)
                    if (now - last_act) >= idle_limit + 15:
                        stale.append(f)
            for f in stale:
                try:
                    f["_cancel_event"].set()
                    _teardown_flow(root, f, pools_mod=pools_mod, final_state="closed", reason="janitor_idle_timeout")
                except Exception:
                    pass

    t = threading.Thread(target=_loop, name="agui-login-flow-janitor", daemon=True)
    t.start()


# ---------------------------------------------------------------------------
# Public API used by ui/server.py
# ---------------------------------------------------------------------------


def start_login_flow(
    root: Path,
    payload: dict[str, Any],
    *,
    pools_mod: Any,
    on_state_change: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Start (or attach to existing active) unified 5-step remote-desktop auto-login flow."""
    body = payload if isinstance(payload, dict) else {}
    pool = str(body.get("pool") or "google-media").strip()
    acct = str(body.get("account") or "").strip()
    platform, adapter = resolve_adapter(pool, str(body.get("platform") or ""))
    if not pool and adapter.get("pool"):
        pool = str(adapter["pool"])
    if not acct:
        raise ValueError("Missing account / slot")
    if pool != "email" and pool not in pools_mod.POOL_ORDER:
        raise ValueError(f"Unsupported pool: {pool}")

    email, slot = _resolve_pool_account_email_and_slot(root, pool, acct, str(body.get("email") or ""))
    canon, _ = _cred_lookup.canonical_email(email) if "@" in email else ("", "")

    # Reuse live active flow for the same (pool, slot, platform) instead of spawning duplicate Chromium
    reused_existing: dict[str, Any] | None = None
    stale_dead_flows: list[dict[str, Any]] = []
    with _FLOW_LOCK:
        for existing in list(_FLOWS.values()):
            if (
                existing.get("pool") == pool
                and existing.get("account") == slot
                and existing.get("platform") == platform
                and existing.get("state") not in TERMINAL_FLOW_STATES
                and not existing.get("_torn_down")
            ):
                sid_chk = str(existing.get("session_id") or "")
                sess_chk = None
                if sid_chk and hasattr(pools_mod, "_OPEN_DESKTOP_SESSIONS"):
                    with pools_mod._OPEN_DESKTOP_LOCK:
                        sess_chk = pools_mod._OPEN_DESKTOP_SESSIONS.get(sid_chk)
                proc_chk = (sess_chk or {}).get("_proc")
                if proc_chk is not None and getattr(proc_chk, "poll", None) is not None and proc_chk.poll() is not None:
                    stale_dead_flows.append(existing)
                    continue
                if body.get("keep_open"):
                    existing["keep_open"] = True
                existing["last_activity_at"] = time.time()
                reused_existing = existing
                break
    for dead_fl in stale_dead_flows:
        try:
            dead_fl["_cancel_event"].set()
            _teardown_flow(root, dead_fl, pools_mod=pools_mod, final_state="closed", reason="stale_browser_closed", close_browser=True)
        except Exception:
            pass
    if reused_existing is not None:
        pools_mod._focus_pid_x11_window(
            str(reused_existing.get("display") or ":98"),
            int(reused_existing.get("pid") or 0),
            profile_dir=reused_existing.get("profile_dir"),
        )
        sid = str(reused_existing.get("session_id") or "")
        with pools_mod._OPEN_DESKTOP_LOCK:
            sess = pools_mod._OPEN_DESKTOP_SESSIONS.get(sid)
        return {
            "ok": True,
            "attached": True,
            "target": reused_existing.get("target") or "recovery",
            "flow": _public_flow(reused_existing),
            "session": pools_mod._public_open_session(sess) if sess else None,
        }

    _start_janitor_if_needed(root, pools_mod)
    fid = f"flow-{platform}-{slot}-{uuid.uuid4().hex[:6]}"
    target_url = str(body.get("url") or "").strip() or str(adapter["target_url"])
    raw_target = str(body.get("target") or "recovery").strip()
    if raw_target.lower().startswith("vdesk:"):
        target = pools_mod._normalize_remote_target(raw_target)
        _leased_disp, _ = pools_mod._resolve_x11_target_display(target, require_active_lease=True)
    else:
        target = raw_target.lower()
        if target not in ("recovery", "display0"):
            target = "recovery"
        _leased_disp = pools_mod.RECOVERY_DISPLAY if target == "recovery" else ":0"
    idle_timeout_sec = max(60, min(int(body.get("idle_timeout_sec") or DEFAULT_IDLE_TIMEOUT_SEC), 3600))

    prof_dir = _resolve_profile_dir(root, pool, slot, email)
    if hasattr(pools_mod, "_OPEN_DESKTOP_LOCK"):
        _stale_view_sids: list[str] = []
        with _FLOW_LOCK:
            _live_flow_sids = {
                str(f.get("session_id") or "")
                for f in _FLOWS.values()
                if f.get("state") not in TERMINAL_FLOW_STATES and not f.get("_torn_down") and f.get("session_id")
            }
        with pools_mod._OPEN_DESKTOP_LOCK:
            for _vs_id, _vs in list(pools_mod._OPEN_DESKTOP_SESSIONS.items()):
                if _vs_id in _live_flow_sids or _vs.get("cloned_readonly"):
                    continue
                if str(_vs.get("source_profile_dir") or _vs.get("launch_profile_dir") or "") == str(prof_dir):
                    _stale_view_sids.append(_vs_id)
        for _vs_id in _stale_view_sids:
            try:
                pools_mod.action_open_desktop_session(root, _vs_id, {"kind": "close"})
            except Exception:
                pass
    _key, tlk, lock_fd = _acquire_profile_lock(prof_dir)

    warm_gmail = should_warm_gmail_first(pool, platform, canon or email, body)
    gmail_au = 0
    if warm_gmail and (canon or "@" in email):
        try:
            gmail_au = int(gsv.get_email_authuser(root, canon or email))
        except Exception:
            gmail_au = 0
    gmail_warmup_url = f"https://mail.google.com/mail/u/{max(0, gmail_au)}/#inbox" if warm_gmail else ""
    initial_launch_url = gmail_warmup_url or target_url

    flow: dict[str, Any] = {
        "flow_id": fid,
        "pool": pool,
        "account": slot,
        "email": canon or email,
        "platform": platform,
        "platform_label": str(adapter["label"]),
        "target_url": target_url,
        "current_url": initial_launch_url,
        "page_title": "",
        "gmail_warmup_enabled": bool(warm_gmail),
        "gmail_warmup_done": False,
        "gmail_warmup_url": gmail_warmup_url,
        "phase_label": ("Tab 1: 校验 Gmail 登录态" if warm_gmail else ""),
        "target": target,
        "display": _leased_disp,
        "state": "starting_desktop",
        "step_index": 1,
        "human_reason_code": "",
        "human_banner": "",
        "verify_detail": "",
        "error": "",
        "last_step": "starting_desktop",
        "auto_rounds": 0,
        "auto_fill_password": bool(body.get("auto_fill_password", True)),
        "keep_open": bool(body.get("keep_open")),
        "profile_dir": str(prof_dir),
        "cloned_readonly": False,
        "proxy_url": "",
        "session_id": "",
        "cdp_port": 0,
        "pid": 0,
        "api_token_ok": False,
        "api_http_status": 0,
        "kaggle_username": "",
        "idle_timeout_sec": idle_timeout_sec,
        "started_at": int(time.time()),
        "updated_at": int(time.time()),
        "last_activity_at": time.time(),
        "logs": [],
        "_cancel_event": threading.Event(),
        "_verify_now_event": threading.Event(),
        "_profile_tlock": tlk,
        "_profile_lock_fd": lock_fd,
        "_torn_down": False,
        "_on_state_change": on_state_change,
    }

    with _FLOW_LOCK:
        _FLOWS[fid] = flow
        if len(_FLOWS) > MAX_FLOW_HISTORY:
            finished_keys = [
                k for k, v in sorted(_FLOWS.items(), key=lambda kv: kv[1].get("started_at", 0))
                if v.get("state") in TERMINAL_FLOW_STATES
            ]
            for dk in finished_keys[:-16]:
                _FLOWS.pop(dk, None)

    try:
        _append_flow_log(flow, f"步骤 1/5: 加锁 Profile ({prof_dir.name}) 并确保远程桌面 {_leased_disp} 就绪")
        port, proxy_url = resolve_slot_proxy(root, pool, slot, email, exclude_flow_id=fid, platform=platform)
        flow["proxy_url"] = proxy_url
        if proxy_url:
            _append_flow_log(flow, f"已分配代理端口: :{port}")
        if warm_gmail and (canon or email) and not str(root).startswith(tempfile.gettempdir()):
            try:
                _gp = gsv.probe_google_session_via_http(root, canon or email, proxy_url=proxy_url, timeout=6.0)
                if _gp.get("valid_session") is True:
                    _append_flow_log(flow, "✓ Vault Gmail 会话 HTTP 预检在线 (ListAccounts=1)，将优先复用固化 Cookie")
                elif _gp.get("checked") and _gp.get("valid_session") is False:
                    _append_flow_log(flow, "⚠ 预检显示该 Gmail 后台登录态已被 Google 吊销 (ListAccounts valid_session=0)，需过一次验证并重新固化")
            except Exception:
                pass

        # Start real Google OAuth 2.0 PKCE listener for Antigravity instead of opening myaccount.google.com
        if platform == "antigravity":
            req_url = str(body.get("url") or "").strip()
            if not req_url.startswith("https://accounts.google.com/o/oauth2/"):
                client_type = str(body.get("client_type") or "enterprise").strip() or "enterprise"
                oauth_meta = _start_agy_oauth_listener(
                    root,
                    flow,
                    pools_mod=pools_mod,
                    client_type=client_type,
                    proxy_url=proxy_url,
                )
                target_url = oauth_meta["auth_url"]
                flow["target_url"] = target_url
                if not warm_gmail:
                    initial_launch_url = target_url
                    flow["current_url"] = initial_launch_url
                _append_flow_log(
                    flow,
                    f"已启动 Antigravity OAuth 2.0 PKCE 回调监听 ({oauth_meta['redirect_uri']}, client={oauth_meta['client_type']})",
                )

        # Hydrate Kaggle cookies from gmail profile when missing in google-media profile
        if platform == "kaggle" and not gsv._active_chrome_owns_profile(prof_dir):
            hydrated = hydrate_kaggle_cookies_if_needed(root, slot, email, prof_dir, proxy_url=proxy_url)
            if hydrated:
                _append_flow_log(flow, "已从 Gmail Profile 安全同步 Kaggle 登录 Cookie (plaintext v10)")

        if warm_gmail:
            _append_flow_log(flow, f"启用 Gmail 优先两步开页: Tab 1 先核验 {canon or email} 邮箱登录态，再开 Tab 2 ({platform})")

        # Open session via existing desktop launcher (reuses RECOVERY_XVFB_UNIT & profile safety)
        if pool == "email":
            open_res = pools_mod.open_email_on_desktop(root, {"email": email, "target": target, "url": initial_launch_url})
        else:
            open_res = pools_mod.open_pool_account_on_desktop(
                root,
                pool,
                slot,
                {
                    "target": target,
                    "email": email,
                    "url": initial_launch_url,
                    "proxy_url": proxy_url,
                    "proxy_explicit": bool(str(body.get("proxy_url") or "").strip()),
                    "for_login_flow": True,
                },
            )
        sess_pub = open_res.get("session") or {}
        flow["target"] = str(open_res.get("target") or target)
        flow["display"] = str(sess_pub.get("display") or pools_mod.RECOVERY_DISPLAY)
        flow["session_id"] = str(sess_pub.get("session_id") or "")
        flow["cdp_port"] = int(sess_pub.get("cdp_port") or 0)
        flow["pid"] = int(sess_pub.get("pid") or 0)
        flow["cloned_readonly"] = bool(sess_pub.get("cloned_readonly"))
        if flow["cloned_readonly"]:
            raise RuntimeError(f"{pool}/{slot} 仍被占用且以只读副本打开，无法写回登录态；请稍候再试。")
        _try_attach_sibling_lock(prof_dir, lock_fd)
        if sess_pub.get("proxy_url"):
            flow["proxy_url"] = str(sess_pub["proxy_url"])

        # Attach flow_id back onto open session metadata so /sessions shows live state machine info
        with pools_mod._OPEN_DESKTOP_LOCK:
            s_obj = pools_mod._OPEN_DESKTOP_SESSIONS.get(flow["session_id"])
            if s_obj is not None:
                s_obj["login_flow_id"] = fid
                s_obj["login_platform"] = platform

        t = threading.Thread(
            target=_run_flow_worker,
            args=(root, flow),
            kwargs={"pools_mod": pools_mod},
            name=f"agui-{fid}",
            daemon=True,
        )
        flow["_worker"] = t
        t.start()

        return {
            "ok": True,
            "attached": False,
            "target": flow["target"],
            "flow": _public_flow(flow),
            "session": sess_pub,
        }
    except Exception as exc:
        _teardown_flow(root, flow, pools_mod=pools_mod, final_state="failed", reason=f"start_error:{type(exc).__name__}")
        flow["error"] = str(exc)[:280]
        raise


def find_active_flow_for_account(pool: str, account: str, platform: str = "") -> dict[str, Any] | None:
    p = str(pool or "").strip()
    a = str(account or "").strip()
    plat = str(platform or "").strip().lower()
    if not p or not a:
        return None
    with _FLOW_LOCK:
        cands = [
            f for f in _FLOWS.values()
            if f.get("pool") == p
            and f.get("account") == a
            and f.get("state") not in TERMINAL_FLOW_STATES
            and not f.get("_torn_down")
        ]
        if not cands:
            return None
        picked = None
        if plat:
            picked = next((f for f in cands if str(f.get("platform") or "").lower() == plat), None)
        if picked is None:
            cands.sort(key=lambda x: -int(x.get("started_at") or 0))
            picked = cands[0]
        picked["last_activity_at"] = time.time()
        return _public_flow(picked)


def list_login_flows() -> dict[str, Any]:
    with _FLOW_LOCK:
        rows = sorted(_FLOWS.values(), key=lambda x: -int(x.get("started_at") or 0))
    return {"ok": True, "flows": [_public_flow(r) for r in rows]}


def clear_finished_login_flows() -> dict[str, Any]:
    with _FLOW_LOCK:
        dead_ids = [fid for fid, fl in _FLOWS.items() if fl.get("state") in TERMINAL_FLOW_STATES]
        for fid in dead_ids:
            _FLOWS.pop(fid, None)
        rows = sorted(_FLOWS.values(), key=lambda x: -int(x.get("started_at") or 0))
    return {"ok": True, "cleared": len(dead_ids), "flows": [_public_flow(r) for r in rows]}


def get_login_flow(flow_id: str) -> dict[str, Any]:
    fid = str(flow_id or "").strip()
    with _FLOW_LOCK:
        flow = _FLOWS.get(fid)
    if flow is None:
        raise KeyError(f"Login flow '{fid}' not found")
    return {"ok": True, "flow": _public_flow(flow)}




def _run_freefall_for_flow(
    root: Path,
    flow: dict[str, Any],
    *,
    pools_mod: Any,
    custom_prompt: str = "",
    reason_code: str = "",
    banner: str = "",
    auto_trigger: bool = False,
) -> dict[str, Any]:
    if _is_latest_active_flow_on_display(flow):
        try:
            pools_mod._focus_pid_x11_window(
                str(flow.get("display") or ":98"),
                int(flow.get("pid") or 0),
                profile_dir=flow.get("profile_dir"),
            )
        except Exception:
            pass
    platform = str(flow.get("platform_label") or flow.get("platform") or "")
    email = str(flow.get("email") or "")
    acct = str(flow.get("account") or "")
    rc = str(reason_code or flow.get("human_reason_code") or "")
    bn = str(banner or flow.get("human_banner") or "")
    if ffb.is_captcha_blocked_context(custom_prompt, bn, reason_code=rc):
        res = {
            "ok": False,
            "status": "captcha_blocked",
            "captcha_blocked": True,
            "error": "检测到 CAPTCHA / 人机验证挑战，已保持人工验证保护",
            "mutating_count": 0,
            "command_count": 0,
        }
        flow["freefall_last"] = res
        return res

    base_p = custom_prompt.strip()
    if not base_p:
        acct_clause = f" If a Google or SSO account chooser is shown, click the account matching {email}." if email else ""
        base_p = (
            f"Complete the pending UI step on this {platform or 'web'} login/authorization window: "
            "click Sign in with Google, Continue, Next, Allow, Authorize, Accept, Agree, Confirm, or dismiss blocking onboarding/cookie modals."
            + acct_clause
        )
    prefix = "⚡ [Freefall自动代点]" if auto_trigger else "⚡ [Freefall手动触发]"
    _append_flow_log(flow, f"{prefix} 开始观察桌面 ({flow.get('display') or ':98'}) 并执行视觉解卡...")
    res = pools_mod.run_remote_desktop_freefall(
        root,
        str(flow.get("target") or "recovery"),
        {
            "prompt": base_p,
            "reason_code": rc,
            "context_hint": f"platform={platform} account={acct} email={email} note={bn}".strip(),
            "timeout_sec": 40.0,
        },
    )
    flow["freefall_last"] = {
        "ok": bool(res.get("ok")),
        "status": str(res.get("status") or ""),
        "captcha_blocked": bool(res.get("captcha_blocked")),
        "summary": str(res.get("summary") or res.get("error") or "")[:220],
        "mutating_count": int(res.get("mutating_count") or 0),
        "ts": int(time.time()),
        "auto": auto_trigger,
    }
    flow["last_activity_at"] = time.time()
    if res.get("captcha_blocked"):
        _append_flow_log(flow, f"{prefix} 检测到人机验证挑战，按安全规则交由人工完成")
    elif res.get("ok") or int(res.get("mutating_count") or 0) > 0:
        _append_flow_log(flow, f"{prefix} 已执行 {res.get('mutating_count') or 0} 步点击/输入: {str(res.get('summary') or '完成')[:140]}")
    else:
        _append_flow_log(flow, f"{prefix} 未发现可推进按钮: {str(res.get('error') or res.get('summary') or '')[:140]}")
    return res


def action_login_flow(root: Path, flow_id: str, payload: dict[str, Any], *, pools_mod: Any) -> dict[str, Any]:
    fid = str(flow_id or "").strip()
    body = payload if isinstance(payload, dict) else {}
    kind = str(body.get("kind") or "").strip().lower()
    with _FLOW_LOCK:
        flow = _FLOWS.get(fid)
    if flow is None:
        raise KeyError(f"Login flow '{fid}' not found")
    flow["last_activity_at"] = time.time()

    if kind == "touch":
        return {"ok": True, "flow": _public_flow(flow)}
    if kind == "verify_now":
        flow["_verify_now_event"].set()
        _append_flow_log(flow, "已排队立即核验")
        return {"ok": True, "message": "已发起核验，正在检测页面与状态...", "flow": _public_flow(flow)}
    if kind == "resume":
        if flow.get("state") == "needs_human":
            _set_flow_state(flow, "auto_stepping", last_step="user_resumed")
            _append_flow_log(flow, "人工交还控制权，继续自动步进")
        return {"ok": True, "flow": _public_flow(flow)}
    if kind in ("freefall", "freefall_auto", "skydive"):
        ff_res = _run_freefall_for_flow(
            root,
            flow,
            pools_mod=pools_mod,
            custom_prompt=str(body.get("prompt") or body.get("text") or ""),
            auto_trigger=False,
        )
        if not ff_res.get("captcha_blocked") and (ff_res.get("ok") or int(ff_res.get("mutating_count") or 0) > 0):
            if flow.get("state") == "needs_human":
                _set_flow_state(flow, "auto_stepping", last_step="freefall_resumed")
            flow["_verify_now_event"].set()
        msg_ff = str(ff_res.get("summary") or ff_res.get("error") or "Freefall 执行完毕")
        return {
            "ok": bool(ff_res.get("ok") or int(ff_res.get("mutating_count") or 0) > 0),
            "captcha_blocked": bool(ff_res.get("captcha_blocked")),
            "message": f"Freefall: {msg_ff}",
            "freefall": ff_res,
            "flow": _public_flow(flow),
        }
    if kind == "pause":
        if flow.get("state") not in TERMINAL_FLOW_STATES:
            _set_flow_state(flow, "needs_human", human_reason_code="manual_login", human_banner="已手动暂停自动步进，请操作完成后点击「立即核验」。", last_step="user_paused")
        return {"ok": True, "flow": _public_flow(flow)}
    if kind in ("cancel", "close"):
        flow["_cancel_event"].set()
        _teardown_flow(root, flow, pools_mod=pools_mod, final_state="cancelled", reason=f"user_{kind}")
        return {"ok": True, "closed": True, "flow": _public_flow(flow)}
    if kind == "dismiss":
        if flow.get("state") not in TERMINAL_FLOW_STATES:
            raise ValueError("仅已结束的登录任务记录可移除")
        with _FLOW_LOCK:
            _FLOWS.pop(fid, None)
        return {"ok": True, "dismissed": True, "flow_id": fid}

    # Proxy Chrome session actions (focus / navigate / email / password / totp / enter / save)
    sid = str(flow.get("session_id") or "")
    if sid and kind in ("focus", "navigate", "email", "password", "password_only", "totp", "enter", "save"):
        res = pools_mod.action_open_desktop_session(root, sid, body)
        return {**res, "flow": _public_flow(flow)}
    raise ValueError(f"Unsupported login flow action: {kind}")


def attach_flow_summaries_to_sessions(sessions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Enrich /api/pools/remote-desktop/sessions entries with live login_flow snapshot."""
    with _FLOW_LOCK:
        by_sid = {str(f.get("session_id") or ""): f for f in _FLOWS.values() if f.get("session_id")}
    for s in sessions:
        fid_obj = by_sid.get(str(s.get("session_id") or ""))
        if fid_obj is not None:
            s["login_flow"] = _public_flow(fid_obj)
    return sessions


def touch_flows_for_target(target: str) -> int:
    """Refresh idle timer for active flows rendered on the specified X11 target."""
    t = str(target or "").strip().lower()
    now = time.time()
    touched = 0
    with _FLOW_LOCK:
        for f in _FLOWS.values():
            if f.get("state") in TERMINAL_FLOW_STATES or f.get("_torn_down"):
                continue
            if str(f.get("target") or "").lower() == t:
                f["last_activity_at"] = now
                touched += 1
    return touched


def close_flows_for_session(root: Path, session_id: str, *, pools_mod: Any) -> int:
    """Cancel and tear down any login flow bound to a session closed via legacy endpoints."""
    sid = str(session_id or "").strip()
    if not sid:
        return 0
    targets: list[dict[str, Any]] = []
    with _FLOW_LOCK:
        for f in _FLOWS.values():
            if str(f.get("session_id") or "") == sid and not f.get("_torn_down"):
                targets.append(f)
    for f in targets:
        f["_cancel_event"].set()
        _teardown_flow(root, f, pools_mod=pools_mod, final_state="closed", reason="session_closed", close_browser=False)
    return len(targets)


def cancel_all_flows(root: Path, *, pools_mod: Any) -> int:
    """Cancel and tear down all active non-terminal desktop login flows on shutdown."""
    targets: list[dict[str, Any]] = []
    with _FLOW_LOCK:
        for f in _FLOWS.values():
            if not f.get("_torn_down") and f.get("state") not in TERMINAL_FLOW_STATES:
                targets.append(f)
    for f in targets:
        try:
            f["_cancel_event"].set()
            _teardown_flow(root, f, pools_mod=pools_mod, final_state="cancelled", reason="server_shutdown", close_browser=True)
        except Exception:
            pass
    return len(targets)


def _reset_flows_for_tests() -> None:
    """Test-only helper to clear in-memory flow registry."""
    with _FLOW_LOCK:
        _FLOWS.clear()

