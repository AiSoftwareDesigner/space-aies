#!/usr/bin/env python3
"""Unified Sealed-Gmail SSO, Token Persistence & Cookie-Weaning Engine for Free Model Pools.

Supported pools:
  - aistudio : Google AI Studio (1st-party Google SSO -> permanent `AIzaSy...` API key)
  - onemin   : 1min.AI (Google OAuth -> API key / JWT + daily credit visit claim, Google cookie weaning)
  - apinex   : APInex (Google OAuth -> `sk-apx-...` API key + daily check-in, Google cookie weaning)
  - zemith   : Zemith (Google OAuth -> persisted web session + daily 1,100 credits, Google cookie weaning)
  - parallax : Parallax (Google OAuth + Turnstile handoff -> persisted web session, Google cookie weaning)
  - overchat : Overchat AI (Google OAuth -> persisted web session + daily credits, Google cookie weaning)

Security invariants:
  1. Never logs plaintext passwords, TOTP seeds, cookies, or full API keys.
  2. Every account uses its 1-to-1 pinned Clash proxy port (`17901..17959`) from Google SSO Vault.
  3. Acquires `gsv.google_session_lease` before touching Google cookies, warms Gmail first, checks rotated
     Google cookies back into Master Vault, and purges `*.google.*` cookies from 3rd-party profiles.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

SHARED_DIR = Path(__file__).resolve().parent
DEFAULT_ROOT = SHARED_DIR.parents[1]
if str(SHARED_DIR) not in sys.path:
    sys.path.insert(0, str(SHARED_DIR))

import cred_lookup as cl  # noqa: E402
import google_sso_vault as gsv  # noqa: E402
import google_web_sso as gwsso  # noqa: E402

try:
    UI_DIR = DEFAULT_ROOT / "ui"
    if str(UI_DIR) not in sys.path:
        sys.path.insert(0, str(UI_DIR))
    import email_directory as ed  # noqa: E402
except Exception:
    ed = None  # type: ignore[assignment]

BROWSER_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/136.0.0.0 Safari/537.36"
)

AISTUDIO_KEY_RE = re.compile(
    r"(?<![A-Za-z0-9_-])(AQ\.[A-Za-z0-9_-]{28,120}|AIzaSy[A-Za-z0-9_-]{33})(?![A-Za-z0-9_-])"
)
AISTUDIO_IGNORED_PUBLIC_KEY_PREFIXES = ("AIzaSyDHAQL7", "AIzaSyDdP816", "AIzaSyBGb5fGAy")
APINEX_KEY_RE = re.compile(r"\b(sk-apx-[A-Za-z0-9_-]{16,128})\b")
JWT_RE = re.compile(r"^[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{16,}$")

FREE_PLATFORM_SPECS: dict[str, dict[str, Any]] = {
    "aistudio": {
        "label": "Google AI Studio",
        "login_url": "https://aistudio.google.com/api-keys?hl=en",
        "app_url": "https://aistudio.google.com/api-keys?hl=en",
        "domains": ("aistudio.google.com", "makersuite.google.com", "developers.google.com"),
        "first_party_google": True,
        "auth_mode": "api_key",
        "sso_triggers": (
            'button:has-text("Sign in")',
            'a:has-text("Sign in")',
            'button:has-text("Get started")',
            'button:has-text("登录")',
        ),
    },
    "onemin": {
        "label": "1min.AI",
        "login_url": "https://app.1min.ai/",
        "app_url": "https://app.1min.ai/",
        "domains": ("1min.ai", "app.1min.ai", "api.1min.ai"),
        "first_party_google": False,
        "auth_mode": "api_key_or_jwt",
        "pre_triggers": (
            'button:has-text("Log In")',
            'button:has-text("Sign In")',
            'a:has-text("Log In")',
        ),
        "sso_triggers": (
            '.ant-modal-content button:has-text("Log in with Google")',
            'button:has-text("Log in with Google")',
            'button:has-text("Continue with Google")',
            'button:has-text("Sign in with Google")',
            'div[role="button"]:has-text("Google")',
        ),
    },
    "apinex": {
        "label": "APInex",
        "login_url": "https://apinex.bond/login",
        "app_url": "https://apinex.bond/overview",
        "domains": ("apinex.bond", "api.apinex.bond"),
        "first_party_google": False,
        "auth_mode": "api_key",
        "require_terms_checkbox": True,
        "sso_triggers": (
            "a.user-google-btn",
            'a[href*="/api/user/auth/google"]',
            'a:has-text("Continue with Google")',
            'button:has-text("Continue with Google")',
            'button:has-text("Sign in with Google")',
        ),
    },
    "zemith": {
        "label": "Zemith",
        "login_url": "https://www.zemith.com/app",
        "app_url": "https://www.zemith.com/app",
        "domains": ("zemith.com", "www.zemith.com"),
        "first_party_google": False,
        "auth_mode": "web_session",
        "pre_triggers": (
            'button:has-text("Sign In")',
            'button:has-text("Sign in")',
            'button:has-text("Log in")',
            'a:has-text("Sign In")',
            'a:has-text("Sign in")',
        ),
        "sso_triggers": (
            'button:has-text("Continue with Google")',
            'button:has-text("Sign in with Google")',
            'button:has-text("Google")',
            'a[href*="accounts.google.com"]',
            '[data-provider="google"]',
        ),
    },
    "parallax": {
        "label": "Parallax",
        "login_url": "https://parallax.kr/signin",
        "app_url": "https://parallax.kr/",
        "domains": ("parallax.kr", "www.parallax.kr"),
        "first_party_google": False,
        "auth_mode": "web_session",
        "pre_triggers": (
            'button:has-text("Sign in")',
            'button:has-text("Sign In")',
            'button:has-text("Log in")',
            'button:has-text("Login")',
            'button:has-text("로그인")',
            'a:has-text("Sign in")',
            'a:has-text("Login")',
            'a:has-text("로그인")',
        ),
        "sso_triggers": (
            'button:has-text("Continue with Google")',
            'button:has-text("Sign in with Google")',
            'button:has-text("Google")',
            'a[href*="google"]',
            '[data-provider="google"]',
        ),
    },
    "overchat": {
        "label": "Overchat AI",
        "login_url": "https://overchat.ai/web/",
        "app_url": "https://overchat.ai/web/",
        "domains": ("overchat.ai", "www.overchat.ai"),
        "first_party_google": False,
        "auth_mode": "web_session",
        "pre_triggers": (
            'button:has-text("Sign in")',
            'button:has-text("Sign In")',
            'button:has-text("Log in")',
            'a:has-text("Sign in")',
        ),
        "sso_triggers": (
            'button:has-text("Continue with Google")',
            'button:has-text("Sign in with Google")',
            'button:has-text("Google")',
            'a[href*="accounts.google.com"]',
            '[data-provider="google"]',
        ),
    },
}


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
            with contextlib.suppress(OSError):
                os.unlink(tmp)


def _load_json(path: Path, default: Any) -> Any:
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def mask_secret(val: str) -> str:
    s = str(val or "").strip()
    if len(s) <= 10:
        return "***" if s else ""
    return f"{s[:6]}...{s[-4:]}"


def token_file_path(root: Path, pool: str, acct: str) -> Path:
    return Path(root) / "bots" / pool / "state" / "tokens" / f"{acct}.json"


def load_saved_token_doc(root: Path, pool: str, acct: str) -> dict[str, Any]:
    doc = _load_json(token_file_path(root, pool, acct), {})
    return doc if isinstance(doc, dict) else {}


def _is_cf_challenge(url: str, title: str, body: str) -> bool:
    t = (title or "").lower()
    b = (body or "").lower()[:1600]
    u = (url or "").lower()
    if "__cf_chl" in u or "/cdn-cgi/challenge-platform" in u:
        return True
    if any(k in t for k in ("just a moment", "请稍候", "attention required", "security check")):
        return True
    if ("verify you are human" in b or "确认您是真人" in b or "checking your browser" in b) and (
        "cloudflare" in b or "ray id" in b or "turnstile" in b
    ):
        return True
    return False


def evaluate_free_platform_page_state(
    pool: str,
    url: str,
    title: str = "",
    body: str = "",
    *,
    has_local_auth: bool = False,
) -> dict[str, Any]:
    """Classify live browser state for `free_platform_sso` and `ui/desktop_login_flow.py`."""
    u = str(url or "").strip()
    ulow = u.lower()
    t = str(title or "").strip()
    b = str(body or "")
    blow = b.lower()

    if not u or ulow.startswith("about:blank") or ulow.startswith("chrome-error://"):
        return {"status": "loading", "logged_in": False, "reason": "blank_or_loading"}

    if "accounts.google.com" in ulow or "accounts.youtube.com" in ulow:
        return {"status": "google_oauth", "logged_in": False, "reason": "google_oauth_in_progress"}

    if _is_cf_challenge(u, t, b):
        return {"status": "cf_challenge", "logged_in": False, "reason": "cloudflare_turnstile"}

    if pool == "aistudio":
        if "aistudio.google.com" in ulow:
            if any(k in blow for k in ("sign in to continue", "sign in with google")):
                return {"status": "needs_login", "logged_in": False, "reason": "aistudio_signin_required"}
            if blow.strip() in ("", "skip to main content") or len(blow.strip()) < 40:
                return {"status": "loading", "logged_in": False, "reason": "aistudio_hydrating"}
            has_key_ui = (
                bool(AISTUDIO_KEY_RE.search(b))
                or any(
                    k in blow
                    for k in (
                        "create api key",
                        "api keys",
                        "创建 api 密钥",
                        "获取 api 密钥",
                        "get api key",
                        "import projects",
                        "welcome to google ai studio",
                        "welcome to ai studio",
                        "what brings you to google ai studio",
                        "before you start building",
                        "make your first api call",
                        "continue to ai studio",
                        "欢迎使用 google ai studio",
                        "开始选择",
                        "开始使用 gemini api",
                        "在开始构建之前",
                        "前往 ai studio",
                        "免费 api 密钥",
                        "aizasy",
                    )
                )
                or "/api-keys" in ulow
                or "/onboarding" in ulow
                or "/apikey" in ulow
                or "/prompts" in ulow
                or "/app" in ulow
            )
            if has_key_ui and "accounts.google.com" not in ulow:
                return {"status": "ready", "logged_in": True, "reason": "aistudio_authenticated"}
        return {"status": "needs_login", "logged_in": False, "reason": "not_on_aistudio"}

    if pool == "onemin":
        if "1min.ai" in ulow:
            has_guest_hdr = (f"\nlog in\n" in f"\n{blow}\n" and f"\nsign up\n" in f"\n{blow}\n")
            if (
                any(p in ulow for p in ("/login", "/sign-in", "/register"))
                or "log in with google" in blow
                or "continue with google" in blow
                or has_guest_hdr
            ):
                return {"status": "needs_login", "logged_in": False, "reason": "onemin_login_page"}
            if f"\nlog in\n" in f"\n{blow}\n" and not has_local_auth:
                return {"status": "needs_login", "logged_in": False, "reason": "onemin_guest_header"}
            if has_local_auth or any(k in blow for k in ("logout", "sign out", "billing", "api keys", "free credits", "members", "my space")):
                return {"status": "ready", "logged_in": True, "reason": "onemin_authenticated"}
        return {"status": "needs_login", "logged_in": False, "reason": "onemin_needs_login"}

    if pool == "apinex":
        if "apinex.bond" in ulow:
            if "checking session" in blow:
                return {"status": "loading", "logged_in": False, "reason": "apinex_checking_session"}
            if "/login" in ulow or "continue with google" in blow:
                return {"status": "needs_login", "logged_in": False, "reason": "apinex_login_page"}
            if any(p in ulow for p in ("/overview", "/keys", "/playground", "/dashboard", "/billing", "/usage")):
                return {"status": "ready", "logged_in": True, "reason": "apinex_authenticated"}
        return {"status": "needs_login", "logged_in": False, "reason": "apinex_needs_login"}

    if pool == "zemith":
        if "zemith.com" in ulow:
            has_signin_btn = any(k in f"\n{blow}\n" for k in ("\nsign in\n", "\nlog in\n", "sign in with google", "continue with google", "log in to zemith"))
            if "/login" not in ulow and "/signin" not in ulow and not has_signin_btn and (
                has_local_auth or any(k in blow for k in ("logout", "sign out", "settings", "credits", "profile"))
            ):
                return {"status": "ready", "logged_in": True, "reason": "zemith_authenticated"}
        return {"status": "needs_login", "logged_in": False, "reason": "zemith_needs_login"}

    if pool == "parallax":
        if "parallax.kr" in ulow:
            has_login_prompt = any(k in f"\n{blow}\n" for k in ("continue with google", "sign in with google", "구글로 계속", "구글 로그인", "\nsign in\n", "\nlogin\n", "\n로그인\n"))
            if "/login" not in ulow and "/signin" not in ulow and "/signup" not in ulow and not has_login_prompt and (
                has_local_auth or any(k in blow for k in ("logout", "로그아웃", "my plan", "settings", "설정"))
            ):
                return {"status": "ready", "logged_in": True, "reason": "parallax_authenticated"}
        return {"status": "needs_login", "logged_in": False, "reason": "parallax_needs_login"}

    if pool == "overchat":
        if "overchat.ai" in ulow:
            has_login_prompt = any(k in f"\n{blow}\n" for k in ("continue with google", "sign in with google", "\nsign in\n", "\nlog in\n"))
            if "/login" not in ulow and not has_login_prompt and (
                has_local_auth or any(k in blow for k in ("logout", "sign out", "my account", "profile"))
            ):
                return {"status": "ready", "logged_in": True, "reason": "overchat_authenticated"}
        return {"status": "needs_login", "logged_in": False, "reason": "overchat_needs_login"}

    return {"status": "needs_login", "logged_in": False, "reason": "unknown_pool"}


def _probe_http_json(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    proxy_url: str = "",
    method: str = "GET",
    body: bytes | None = None,
    timeout: float = 15.0,
) -> tuple[int, str, dict[str, Any]]:
    handlers: list[Any] = []
    if proxy_url:
        handlers.append(urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url}))
    opener = urllib.request.build_opener(*handlers)
    hdrs = {"User-Agent": BROWSER_UA, "Accept": "application/json"}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, data=body, headers=hdrs, method=method)
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            try:
                doc = json.loads(raw) if raw.strip() else {}
            except Exception:
                doc = {}
            return int(resp.status or 200), raw, doc if isinstance(doc, dict) else {"data": doc}
    except urllib.error.HTTPError as exc:
        raw = ""
        with contextlib.suppress(Exception):
            raw = exc.read().decode("utf-8", errors="replace")
        try:
            doc = json.loads(raw) if raw.strip() else {}
        except Exception:
            doc = {}
        return int(exc.code or 500), raw, doc if isinstance(doc, dict) else {}
    except Exception as exc:
        return 0, str(exc), {}


def _extract_page_local_tokens(page: Any) -> dict[str, Any]:
    """Inspect window.localStorage / sessionStorage in active page for JWTs, API keys, or auth user objects."""
    if page is None:
        return {}
    try:
        res = page.evaluate(
            r"""() => {
                const out = { tokens: {}, keys: [], hasAuthMarker: false };
                const stores = [];
                try { stores.push(['local', window.localStorage]); } catch (e) {}
                try { stores.push(['session', window.sessionStorage]); } catch (e) {}
                for (const [label, st] of stores) {
                    if (!st) continue;
                    for (let i = 0; i < st.length; i++) {
                        const k = st.key(i) || '';
                        const v = st.getItem(k) || '';
                        if (!v || v === 'null' || v === 'undefined' || v === 'false' || v === '{}' || v === '[]') continue;
                        const kl = k.toLowerCase();
                        const noise = ['twk_', 'tawk', 'sentry', 'crashlytics', 'intercom', 'posthog', 'amplitude', 'crisp', 'statsig', '_grecaptcha', 'turnstile', 'cf_', 'ga_', 'apx_customer_session'];
                        if (noise.some((n) => kl.includes(n))) continue;
                        if (
                            kl.includes('access_token') || kl.includes('accesstoken') || kl.includes('id_token') ||
                            kl.includes('jwt') || kl.includes('auth_token') || kl.includes('authtoken') ||
                            kl.includes('supabase.auth') || (kl.startsWith('sb-') && kl.includes('auth-token')) ||
                            kl.includes('firebase:authuser') || kl.includes('clerk') || kl.includes('apikey') || kl.includes('api_key') ||
                            kl.includes('persist:') || kl === 'user' || kl === 'auth' || kl.includes('x-auth-token')
                        ) {
                            if (kl.includes('persist:')) {
                                const vl = v.toLowerCase();
                                if (!vl.includes('token') && !vl.includes('email') && !vl.includes('apikey')) continue;
                            }
                            out.keys.push(label + ':' + k);
                            out.tokens[k] = v.slice(0, 32768);
                            out.hasAuthMarker = true;
                        }
                    }
                }
                return out;
            }"""
        )
        return res if isinstance(res, dict) else {}
    except Exception:
        return {}


def _parse_jwt_or_token_from_map(raw_map: dict[str, Any]) -> tuple[str, str]:
    """Return `(api_key, jwt_or_bearer)` discovered inside localStorage/sessionStorage entries."""
    api_key = ""
    jwt_tok = ""
    for k, raw_val in (raw_map or {}).items():
        val = str(raw_val or "").strip().strip('"')
        if not val:
            continue
        m_ai = AISTUDIO_KEY_RE.search(val)
        if m_ai and not api_key:
            api_key = m_ai.group(1)
        m_apx = APINEX_KEY_RE.search(val)
        if m_apx and not api_key:
            api_key = m_apx.group(1)
        if JWT_RE.match(val) and not jwt_tok:
            jwt_tok = val
            continue
        if val.startswith("{") or val.startswith("["):
            with contextlib.suppress(Exception):
                parsed = json.loads(val)
                flat = json.dumps(parsed).replace('\\"', '"')
                if not jwt_tok:
                    for cand_re in (
                        r'"access_token"\s*:\s*"([^"]{20,})"',
                        r'"accessToken"\s*:\s*"([^"]{20,})"',
                        r'"jwt"\s*:\s*"([^"]{20,})"',
                        r'"idToken"\s*:\s*"([^"]{20,})"',
                        r'"token"\s*:\s*"([^"]{20,})"',
                    ):
                        mm = re.search(cand_re, flat)
                        if mm:
                            jwt_tok = mm.group(1)
                            break
                if not api_key:
                    for k_re in (r'"apiKey"\s*:\s*"([^"]{20,})"', r'"api_key"\s*:\s*"([^"]{20,})"', r'"secret"\s*:\s*"(sk-apx-[^"]+)"'):
                        mm = re.search(k_re, flat)
                        if mm and not mm.group(1).startswith("AIzaSyDummy"):
                            # Ignore Firebase public web sdk apiKey when pool is not aistudio
                            if "firebase" in str(k).lower() and mm.group(1).startswith("AIzaSy"):
                                continue
                            api_key = mm.group(1)
                            break
        elif any(t in str(k).lower() for t in ("access_token", "accesstoken", "authtoken", "auth_token", "jwt", "token")):
            if len(val) >= 24 and " " not in val and not jwt_tok:
                jwt_tok = val
    return api_key, jwt_tok


def _probe_aistudio_usable(api_key: str, *, proxy_url: str = "") -> tuple[bool, int, str]:
    """Verify AI Studio API key with live chat completion (catches 403 billing-locked PRO keys)."""
    k = str(api_key or "").strip()
    if not k:
        return False, 0, "empty_key"
    last_code = 0
    last_err = ""
    for mdl in ("gemini-3.5-flash-lite", "gemini-3.1-flash-lite-preview", "gemini-2.5-flash"):
        code, raw, _ = _probe_http_json(
            "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
            method="POST",
            headers={"Authorization": f"Bearer {k}", "Content-Type": "application/json"},
            body=json.dumps({"model": mdl, "messages": [{"role": "user", "content": "OK"}], "max_tokens": 16}).encode("utf-8"),
            proxy_url=proxy_url,
            timeout=15.0,
        )
        last_code = code
        if code == 200:
            return True, 200, mdl
        if code == 429:
            return True, 429, f"{mdl}:rate_limited"
        if code in (401, 403):
            low = str(raw or "").lower()
            if "free tier is not available" in low or "billing" in low:
                return False, code, "billing_required"
            return False, code, f"auth_rejected_{code}"
        last_err = f"{mdl}:{code}"
    return False, last_code, last_err or "probe_failed"


def _is_usable_aistudio_key(val: str) -> bool:
    s = str(val or "").strip()
    if not s:
        return False
    if any(s.startswith(pfx) for pfx in AISTUDIO_IGNORED_PUBLIC_KEY_PREFIXES):
        return False
    return bool(AISTUDIO_KEY_RE.fullmatch(s))


def _find_aistudio_keys_in_text(text: str) -> list[str]:
    out: list[str] = []
    for m in AISTUDIO_KEY_RE.findall(str(text or "")):
        if _is_usable_aistudio_key(m) and m not in out:
            out.append(m)
    return out


def _extract_aistudio_api_key(page: Any, *, proxy_url: str = "") -> str:
    """Extract existing or newly minted `AQ.` / `AIzaSy` key from Google AI Studio `/api-keys` + `/onboarding`."""
    if page is None:
        return ""

    captured_keys: list[str] = []

    def _on_resp(resp: Any) -> None:
        try:
            u = str(resp.url or "")
            # ONLY inspect MakerSuite/Cloud Key RPC responses, NEVER static JS bundles like gstatic/.../boq-makersuite/...
            if "clients6.google.com" not in u and "apikeys.googleapis.com" not in u:
                return
            if not any(op in u for op in ("GenerateCloudApiKey", "CreateApiKey", "GetApiKey", "ListCloudApiKeys", "ListApiKeys")):
                return
            txt = resp.text()
            for cand in _find_aistudio_keys_in_text(txt):
                if cand not in captured_keys:
                    captured_keys.append(cand)
        except Exception:
            pass

    def _verify_candidate(cand: str) -> str:
        c = str(cand or "").strip()
        if not _is_usable_aistudio_key(c):
            return ""
        # AQ. keys are never web-bundle SDK keys; verify AIzaSy keys live before accepting so public web keys never fool us
        if c.startswith("AQ."):
            return c
        code, _, _ = _probe_http_json(
            "https://generativelanguage.googleapis.com/v1beta/openai/models",
            headers={"Authorization": f"Bearer {c}"},
            proxy_url=proxy_url,
            timeout=10.0,
        )
        return c if code == 200 else ""

    def _first_verified_captured() -> str:
        for c in list(captured_keys):
            v = _verify_candidate(c)
            if v:
                return v
        return ""

    with contextlib.suppress(Exception):
        page.context.grant_permissions(["clipboard-read", "clipboard-write"])
    with contextlib.suppress(Exception):
        page.on("response", _on_resp)

    def _read_clipboard_key() -> str:
        with contextlib.suppress(Exception):
            clip = str(page.evaluate("async () => { try { return await navigator.clipboard.readText(); } catch (e) { return ''; } }") or "").strip()
            for hit in _find_aistudio_keys_in_text(clip):
                v = _verify_candidate(hit)
                if v:
                    return v
        return ""

    def _dismiss_cookie_banner() -> None:
        for bsel in ('button:has-text("Agree"):visible', 'button:has-text("同意"):visible'):
            with contextlib.suppress(Exception):
                b = page.locator(bsel).first
                if b.count() > 0:
                    b.click(timeout=2000)
                    page.wait_for_timeout(400)
                    break

    def _wait_aistudio_hydrated(timeout_sec: int = 20) -> str:
        deadline = time.time() + max(5, timeout_sec)
        last_body = ""
        while time.time() < deadline:
            body = ""
            with contextlib.suppress(Exception):
                body = str(page.inner_text("body") or "").strip()
            last_body = body
            if "/onboarding" in str(page.url or "").lower() or any(
                tok in body
                for tok in (
                    "Import projects",
                    "导入项目",
                    "Can'''t find your API keys",
                    "Copy API key",
                    "Free tier",
                    "Welcome to Google AI Studio",
                    "Welcome to AI Studio",
                    "What brings you",
                    "Before you start building",
                    "Make your first API call",
                    "欢迎使用 Google AI Studio",
                    "开始选择",
                    "您使用",
                    "在开始构建之前",
                    "Sign in",
                )
            ):
                break
            page.wait_for_timeout(1000)
        return last_body

    def _walk_onboarding_and_settle() -> None:
        for _ in range(8):
            cur_u = str(page.url or "").lower()
            body = ""
            with contextlib.suppress(Exception):
                body = str(page.inner_text("body") or "")
            _dismiss_cookie_banner()

            if ("Welcome to AI Studio" in body or "欢迎使用 AI Studio" in body) and "What brings you" not in body and "Welcome to Google AI Studio" not in body:
                with contextlib.suppress(Exception):
                    dlg_cont = page.locator('mat-dialog-container button:has-text("Continue"), .cdk-overlay-pane button:has-text("Continue"), mat-dialog-container button:has-text("继续")').first
                    if dlg_cont.count() > 0 and dlg_cont.is_enabled():
                        dlg_cont.click(timeout=4000)
                        page.wait_for_timeout(3000)
                        continue

            if "/onboarding" not in cur_u:
                break

            if "What brings" in body or ("您" in body and "Gemini API" in body and any(k in body for k in ("Skip", "跳过", "Continue", "继续"))):
                with contextlib.suppress(Exception):
                    opt = page.locator('button:has-text("Get started with the Gemini API"), button:has-text("开始使用 Gemini API"), button:has-text("使用 Gemini API")').first
                    if opt.count() > 0:
                        opt.click(timeout=3000)
                        page.wait_for_timeout(500)
                    cont = page.locator('button:has-text("Continue"):visible, button:has-text("继续"):visible').first
                    if cont.count() > 0 and cont.is_enabled() and cont.get_attribute("aria-disabled") != "true":
                        cont.click(timeout=5000)
                    else:
                        skip_btn = page.locator('button:text-is("Skip"):visible, button:text-is("跳过"):visible').first
                        if skip_btn.count() > 0:
                            skip_btn.click(timeout=5000)
                    page.wait_for_timeout(3000)
                continue

            if "Before you start" in body or "Accept the terms" in body or "开始构建" in body or "服务条款" in body or "18" in body:
                with contextlib.suppress(Exception):
                    mc = page.locator("mat-checkbox:visible").first
                    if mc.count() > 0:
                        inp = mc.locator('''input[type="checkbox"]''').first
                        checked = bool(inp.is_checked()) if inp.count() > 0 else ("mat-mdc-checkbox-checked" in (mc.get_attribute("class") or ""))
                        if not checked:
                            mc.click(timeout=3000)
                            page.wait_for_timeout(500)
                    cont = page.locator('button:has-text("Continue"):visible, button:has-text("继续"):visible').first
                    if cont.count() > 0 and cont.is_enabled() and cont.get_attribute("aria-disabled") != "true":
                        cont.click(timeout=5000)
                        page.wait_for_timeout(5000)
                continue

            if ("Get started" in body or "开始选择" in body) and not any(
                k in body for k in ("Make your first API call", "使用您的 API 密钥", "使用你的 API 密钥", "Continue to AI Studio", "前往 AI Studio", "继续使用 AI Studio")
            ):
                with contextlib.suppress(Exception):
                    gs = page.locator('button:has-text("Get started"):visible, button:has-text("开始选择"):visible').first
                    if gs.count() > 0:
                        gs.click(timeout=5000)
                        page.wait_for_timeout(3000)
                continue

            if any(k in body for k in ("Make your first API call", "Continue to AI Studio", "使用您的 API 密钥", "使用你的 API 密钥", "前往 AI Studio", "继续使用 AI Studio")):
                for _ in range(8):
                    with contextlib.suppress(Exception):
                        b_chk = str(page.inner_text("body") or "")
                        for h in _find_aistudio_keys_in_text(b_chk):
                            v = _verify_candidate(h)
                            if v:
                                captured_keys.append(v)
                                return
                        if "Creating your free Gemini API key" not in b_chk and "正在创建" not in b_chk:
                            break
                    page.wait_for_timeout(1000)
                with contextlib.suppress(Exception):
                    cta = page.locator('button:has-text("Continue to AI Studio"):visible, button:has-text("前往 AI Studio"):visible, button:has-text("继续使用 AI Studio"):visible, button:text-is("Skip"):visible, button:text-is("跳过"):visible').first
                    if cta.count() > 0:
                        cta.click(timeout=5000)
                        page.wait_for_timeout(3000)
                continue
            break

    def _settle_apikeys_page(*, reload_after_onboarding: bool = False) -> str:
        did_onboard = reload_after_onboarding
        if "aistudio.google.com/api-keys" not in str(page.url or "").lower():
            page.goto("https://aistudio.google.com/api-keys?hl=en", wait_until="domcontentloaded", timeout=25000)
        for _ in range(22):
            body = str(page.inner_text("body") or "")
            _dismiss_cookie_banner()
            if "/onboarding" in str(page.url or "").lower():
                did_onboard = True
                _walk_onboarding_and_settle()
                page.wait_for_timeout(3500)
                page.goto("https://aistudio.google.com/api-keys?hl=en", wait_until="domcontentloaded", timeout=25000)
                continue
            if "Welcome to AI Studio" in body:
                dlg_cont = page.locator('mat-dialog-container button:has-text("Continue"), .cdk-overlay-pane button:has-text("Continue")').first
                if dlg_cont.count() > 0 and dlg_cont.is_enabled():
                    dlg_cont.click(timeout=4000)
                    page.wait_for_timeout(2500)
                    continue
            has_create_btn = page.locator('button:has-text("Create API key"):visible, button:has-text("创建 API 密钥"):visible').count() > 0
            if has_create_btn and any(k in body for k in ("Free tier", "Import projects", "Copy API key", "No API keys", "免费", "导入项目", "Can't find your API keys")):
                break
            page.wait_for_timeout(1000)
        if did_onboard:
            page.wait_for_timeout(2500)
        page.wait_for_timeout(1000)
        return str(page.inner_text("body") or "")

    def _create_cloud_project_and_import() -> bool:
        """For PRO/restricted accounts where CreateCloudProject returns 403, create project in GCP Console & import it."""
        proj_id = ""
        try:
            page.goto("https://console.cloud.google.com/projectcreate?hl=en", wait_until="domcontentloaded", timeout=30000)
            for _ in range(25):
                page.wait_for_timeout(1000)
                ov = ""
                with contextlib.suppress(Exception):
                    if page.locator(".cdk-overlay-container").count() > 0:
                        ov = str(page.inner_text(".cdk-overlay-container") or "")
                if "Terms of Service" in ov or "Agree and continue" in ov:
                    with contextlib.suppress(Exception):
                        inp = page.locator('.cdk-overlay-container mat-checkbox input[type="checkbox"], .cdk-overlay-container mat-checkbox .mdc-checkbox').first
                        if inp.count() > 0:
                            inp.click(force=True, timeout=3000)
                            page.wait_for_timeout(1000)
                        btn_agree = page.locator('.cdk-overlay-container button:has-text("Agree and continue"):visible').first
                        if btn_agree.count() > 0 and btn_agree.is_enabled():
                            btn_agree.click(timeout=5000)
                            page.wait_for_timeout(3000)
                b_gcp = str(page.inner_text("body") or "")
                m_pid = re.search(r"Project ID:\s*([a-z0-9-]+)", b_gcp)
                if m_pid and "Loading" not in b_gcp and page.locator(".cdk-overlay-backdrop-showing").count() == 0:
                    proj_id = m_pid.group(1)
                    break
            if proj_id:
                cbtn = page.locator("button.projtest-create-form-submit, button:visible").filter(has_text=re.compile(r"^\s*Create\s*$")).first
                if cbtn.count() > 0 and cbtn.is_enabled():
                    cbtn.click(timeout=5000)
                    for _ in range(25):
                        page.wait_for_timeout(1000)
                        if "projectcreate" not in str(page.url or ""):
                            break
                    page.wait_for_timeout(12000)
        except Exception:
            return False

        # Return to AI Studio and import projects
        try:
            page.goto("https://aistudio.google.com/api-keys?hl=en", wait_until="domcontentloaded", timeout=25000)
            body = _settle_apikeys_page()
            ip = page.locator('button:has-text("Import projects"):visible').first
            if ip.count() > 0:
                ip.click(timeout=5000)
                page.wait_for_timeout(3500)
                if proj_id:
                    with contextlib.suppress(Exception):
                        s_inp = page.locator("mat-dialog-container input:visible").first
                        if s_inp.count() > 0:
                            s_inp.click()
                            s_inp.fill(proj_id)
                            page.wait_for_timeout(2000)
                            opt = page.locator('.cdk-overlay-container mat-option, .cdk-overlay-container [role="option"]').first
                            if opt.count() > 0:
                                opt.click(timeout=3000)
                                page.wait_for_timeout(1500)
                cbs = page.locator("mat-dialog-container mat-checkbox:visible")
                if cbs.count() > 0:
                    with contextlib.suppress(Exception):
                        inp_cb = cbs.last.locator('''input[type="checkbox"], .mdc-checkbox''').first
                        if inp_cb.count() > 0:
                            inp_cb.click(force=True, timeout=3000)
                        else:
                            cbs.last.click(timeout=3000)
                    page.wait_for_timeout(1000)
                    imp_btn = page.locator('mat-dialog-container button:has-text("Import"):visible').last
                    if imp_btn.count() > 0 and imp_btn.is_enabled():
                        imp_btn.click(timeout=5000)
                        page.wait_for_timeout(4000)
                        return True
        except Exception:
            return False
        return bool(proj_id)

    try:
        cur_u = str(page.url or "").lower()
        if "aistudio.google.com/api-keys" not in cur_u and "aistudio.google.com/onboarding" not in cur_u:
            page.goto("https://aistudio.google.com/api-keys?hl=en", wait_until="domcontentloaded", timeout=25000)
        _wait_aistudio_hydrated(20)
        page.wait_for_timeout(2500)
        if "/520" in str(page.url or "").lower():
            page.goto("https://aistudio.google.com/api-keys?hl=en", wait_until="domcontentloaded", timeout=25000)
            _wait_aistudio_hydrated(15)
        _dismiss_cookie_banner()
    except Exception:
        pass

    was_onboarding = "/onboarding" in str(page.url or "").lower()
    _walk_onboarding_and_settle()
    if was_onboarding:
        page.wait_for_timeout(3500)
        with contextlib.suppress(Exception):
            page.goto("https://aistudio.google.com/api-keys?hl=en", wait_until="domcontentloaded", timeout=25000)
    with contextlib.suppress(Exception):
        _settle_apikeys_page(reload_after_onboarding=was_onboarding)

    vk = _first_verified_captured()
    if vk:
        return vk

    # Phase 2: Try copying an existing key row from the `/api-keys` table
    try:
        for copy_sel in (
            'button[aria-label="Copy API key"]:visible',
            'button[aria-label*="Copy API key"]:visible',
            'button[aria-label*="复制 API 密钥"]:visible',
            'table button:has-text("content_copy"):visible',
            'tr button:has-text("content_copy"):visible',
        ):
            cbtn = page.locator(copy_sel).first
            if cbtn.count() > 0:
                cbtn.click(timeout=3000)
                page.wait_for_timeout(800)
                ck = _read_clipboard_key()
                if ck:
                    return ck
        key_link = page.locator('button.key-string-link:visible, table tr td:first-child button:visible').first
        if key_link.count() > 0:
            key_link.click(timeout=3000)
            page.wait_for_timeout(1500)
            dlg_txt = str(page.inner_text("body") or "")
            for h in _find_aistudio_keys_in_text(dlg_txt):
                v = _verify_candidate(h)
                if v:
                    return v
    except Exception:
        pass

    # Phase 3: Create key (with optional Cloud Console project creation + import fallback for PRO/restricted accounts)
    for attempt in range(2):
        need_cloud_console = False
        try:
            create_btn = page.locator('button:has-text("Create API key"):visible, button:has-text("创建 API 密钥"):visible').first
            if create_btn.count() > 0:
                create_btn.click(timeout=5000)
                sel = page.locator('mat-dialog-container mat-select, mat-select[aria-label="Project"]').first
                for _ in range(18):
                    page.wait_for_timeout(1000)
                    b_dlg = ""
                    sel_txt = ""
                    sel_dis = "true"
                    with contextlib.suppress(Exception):
                        b_dlg = str(page.inner_text("mat-dialog-container") if page.locator("mat-dialog-container").count() > 0 else page.inner_text("body") or "")
                    with contextlib.suppress(Exception):
                        if sel.count() > 0:
                            sel_txt = str(sel.inner_text() or "").strip()
                            sel_dis = str(sel.get_attribute("aria-disabled") or "false")
                    if "Loading..." not in b_dlg and "Loading..." not in sel_txt and "正在加载" not in b_dlg and sel_dis != "true":
                        break
                page.wait_for_timeout(800)

                ck_btn = page.locator('mat-dialog-container button:has-text("Create key"), mat-dialog-container button:has-text("创建密钥")').first
                ck_enabled = False
                with contextlib.suppress(Exception):
                    ck_enabled = ck_btn.count() > 0 and ck_btn.is_enabled() and ck_btn.get_attribute("aria-disabled") != "true"

                if not ck_enabled and sel.count() > 0:
                    sel.click(timeout=4000)
                    page.wait_for_timeout(1200)
                    chosen = None
                    for opt in page.locator('mat-option, [role="option"]').all():
                        ot = str(opt.inner_text() or "").strip()
                        if ot and not any(x in ot for x in ("Import project", "Create project", "导入项目", "创建项目")):
                            chosen = opt
                            break
                    if chosen is None:
                        cp = page.locator('mat-option:has-text("Create project"), mat-option:has-text("创建项目"), [role="option"]:has-text("Create project")').first
                        if cp.count() > 0:
                            chosen = cp
                    if chosen is not None:
                        chosen.click(timeout=4000)
                        page.wait_for_timeout(2000)
                        cp_btn = page.locator('mat-dialog-container button:has-text("Create project"), mat-dialog-container button:has-text("创建项目")').last
                        if cp_btn.count() > 0:
                            with contextlib.suppress(Exception):
                                if cp_btn.is_enabled() and cp_btn.get_attribute("aria-disabled") != "true":
                                    cp_btn.click(timeout=5000)
                                    for _ in range(25):
                                        page.wait_for_timeout(1000)
                                        b_now = str(page.inner_text("body") or "")
                                        if "Unable to create API key" in b_now or "无法创建" in b_now or "Google Cloud Console" in b_now:
                                            need_cloud_console = True
                                            break
                                        if page.locator('mat-dialog-container button:has-text("Create project"), mat-dialog-container button:has-text("创建项目")').count() == 0:
                                            if ck_btn.count() > 0 and ck_btn.is_enabled() and ck_btn.get_attribute("aria-disabled") != "true":
                                                break

                if not need_cloud_console:
                    with contextlib.suppress(Exception):
                        if ck_btn.count() > 0 and ck_btn.is_enabled() and ck_btn.get_attribute("aria-disabled") != "true":
                            ck_btn.click(timeout=5000)
                            for _ in range(22):
                                page.wait_for_timeout(1000)
                                vk = _first_verified_captured()
                                if vk:
                                    return vk
                                b_after = str(page.inner_text("body") or "")
                                for h in _find_aistudio_keys_in_text(b_after):
                                    v = _verify_candidate(h)
                                    if v:
                                        return v
                                if "Unable to create API key" in b_after or "Failed to generate API key" in b_after:
                                    break
                            copy_key_btn = page.locator('button:has-text("Copy key"):visible, button[aria-label="Copy API key"]:visible, button:has-text("复制密钥"):visible').first
                            if copy_key_btn.count() > 0:
                                copy_key_btn.click(timeout=3000)
                                page.wait_for_timeout(600)
                                ck = _read_clipboard_key()
                                if ck:
                                    return ck
        except Exception:
            pass

        if need_cloud_console and attempt == 0:
            _create_cloud_project_and_import()
            continue
        break

    vk = _first_verified_captured()
    if vk:
        return vk
    try:
        for h in _find_aistudio_keys_in_text(str(page.inner_text("body") or "")):
            v = _verify_candidate(h)
            if v:
                return v
    except Exception:
        pass
    return ""

def _extract_apinex_api_key_and_checkin(page: Any) -> dict[str, Any]:
    """Use authenticated browser context on `apinex.bond` to fetch/create `sk-apx-...` key and run daily check-in."""
    if page is None:
        return {}
    try:
        res = page.evaluate(
            r"""async () => {
                const out = { api_key: '', checkin_ok: false, checkin_msg: '' };
                const keyRe = /\b(sk-apx-[A-Za-z0-9_-]{16,128})\b/;
                const extractFromObj = (obj) => {
                    const raw = JSON.stringify(obj || {});
                    const m = raw.match(keyRe);
                    return m ? m[1] : '';
                };
                try {
                    const r1 = await fetch('/api/user/keys', { credentials: 'include', headers: { 'Accept': 'application/json' } });
                    if (r1.ok) {
                        const d1 = await r1.json();
                        out.api_key = extractFromObj(d1);
                    }
                } catch (e) {}
                if (!out.api_key) {
                    try {
                        const r2 = await fetch('/api/user/keys', {
                            method: 'POST',
                            credentials: 'include',
                            headers: { 'Content-Type': 'application/json', 'Accept': 'application/json' },
                            body: JSON.stringify({ name: 'ai-group-chat-gateway' })
                        });
                        if (r2.ok) {
                            const d2 = await r2.json();
                            out.api_key = extractFromObj(d2);
                        }
                    } catch (e) {}
                }
                for (const ep of ['/api/user/checkin', '/api/user/check-in', '/api/checkin']) {
                    try {
                        const rc = await fetch(ep, {
                            method: 'POST',
                            credentials: 'include',
                            headers: { 'Content-Type': 'application/json', 'Accept': 'application/json' },
                            body: '{}'
                        });
                        if (rc.ok) {
                            out.checkin_ok = true;
                            out.checkin_msg = ep;
                            break;
                        }
                    } catch (e) {}
                }
                if (!out.api_key) {
                    const bt = (document.body && document.body.innerText) || '';
                    const mb = bt.match(keyRe);
                    if (mb) out.api_key = mb[1];
                }
                return out;
            }"""
        )
        return res if isinstance(res, dict) else {}
    except Exception:
        return {}


def _dismiss_1min_tour_and_prepare(page: Any, *, wait_gsi_ms: int = 0) -> bool:
    """Close 1min.AI Reactour guest overlay and optionally wait for async Google GSI script."""
    if page is None:
        return False
    with contextlib.suppress(Exception):
        page.evaluate(
            """() => {
                try {
                    const cur = JSON.parse(window.localStorage.getItem('tutorials') || '{}');
                    cur.guestView = 'close';
                    window.localStorage.setItem('tutorials', JSON.stringify(cur));
                } catch (e) {
                    try { window.localStorage.setItem('tutorials', '{"guestView":"close"}'); } catch (_) {}
                }
                for (const sel of ['.reactour__helper', '[class*="reactour"]', '[data-tour-elem]']) {
                    for (const el of document.querySelectorAll(sel)) {
                        try { el.remove(); } catch (_) {}
                    }
                }
                for (const rect of document.querySelectorAll('svg rect[pointer-events="auto"], mask rect[pointer-events="auto"]')) {
                    const svg = rect.closest('svg');
                    if (svg) { try { svg.remove(); } catch (_) {} }
                    else { try { rect.remove(); } catch (_) {} }
                }
            }"""
        )
    if wait_gsi_ms > 0:
        try:
            page.wait_for_function(
                "() => Boolean(window.google && window.google.accounts && window.google.accounts.oauth2)",
                timeout=wait_gsi_ms,
            )
            return True
        except Exception:
            return False
    return True


def _extract_onemin_credentials_and_claim(page: Any, captured_headers: dict[str, str]) -> dict[str, Any]:
    """Extract 1min.AI X-Auth-Token / API key and visit `/free-credits` & `/api` to claim and fetch key."""
    out: dict[str, Any] = {
        "api_key": str(captured_headers.get("api_key") or "").strip(),
        "jwt_token": str(captured_headers.get("jwt_token") or "").strip(),
        "daily_claimed": False,
    }
    if page is None:
        return out

    def _sync_tokens_from_page() -> None:
        loc_i = _extract_page_local_tokens(page)
        ak_i, jwt_i = _parse_jwt_or_token_from_map(loc_i.get("tokens") or {})
        if ak_i and not out["api_key"]:
            out["api_key"] = ak_i
        if jwt_i and not out["jwt_token"]:
            out["jwt_token"] = jwt_i
        if captured_headers.get("api_key") and not out["api_key"]:
            out["api_key"] = captured_headers["api_key"]
        if captured_headers.get("jwt_token") and not out["jwt_token"]:
            out["jwt_token"] = captured_headers["jwt_token"]

    _sync_tokens_from_page()

    # 1. Visit `/free-credits` to trigger daily visit / check-in credits
    try:
        page.goto("https://app.1min.ai/free-credits", wait_until="domcontentloaded", timeout=20000)
        page.wait_for_timeout(2000)
        _dismiss_1min_tour_and_prepare(page)
        out["daily_claimed"] = True
        for claim_txt in ("Claim", "Daily Free Credits", "Get Free Credits", "Check in"):
            btn = page.locator(f'button:has-text("{claim_txt}"):visible').first
            if btn.count() > 0:
                with contextlib.suppress(Exception):
                    btn.click(timeout=1500)
                    page.wait_for_timeout(1200)
    except Exception:
        pass

    # 2. Visit `/api` (real API key management page) and fetch or create an API key if none yet
    if not out["api_key"]:
        try:
            page.goto("https://app.1min.ai/api", wait_until="domcontentloaded", timeout=22000)
            page.wait_for_timeout(2400)
            _dismiss_1min_tour_and_prepare(page)
            _sync_tokens_from_page()

            # Try direct same-origin `/_api/users` -> `teams[0].team.uuid` -> `/_api/api/teams/{tid}/keys`
            if out["jwt_token"]:
                api_res = page.evaluate(
                    r"""async (tok) => {
                        const res = { api_key: '' };
                        const xTok = /^bearer\s+/i.test(tok || '') ? tok : ('Bearer ' + tok);
                        const hdrs = { 'X-Auth-Token': xTok, 'Accept': 'application/json', 'Content-Type': 'application/json' };
                        const pickKey = (obj) => {
                            if (obj && Array.isArray(obj.apiKeyList) && obj.apiKeyList[0] && obj.apiKeyList[0].key) {
                                return String(obj.apiKeyList[0].key);
                            }
                            const raw = JSON.stringify(obj || {});
                            const m = raw.match(/"(?:key|apiKey|secretKey|token)"\s*:\s*"([A-Za-z0-9_-]{32,128})"/);
                            return m ? m[1] : '';
                        };
                        try {
                            const ur = await fetch('/_api/users', { credentials: 'include', headers: hdrs });
                            if (ur.ok) {
                                const ud = await ur.json();
                                const tlist = (ud && ud.user && Array.isArray(ud.user.teams)) ? ud.user.teams : [];
                                const tid = (tlist[0] && ((tlist[0].team && (tlist[0].team.uuid || tlist[0].team.id)) || tlist[0].teamId || tlist[0].uuid)) || '';
                                if (tid) {
                                    const kr = await fetch(`/_api/api/teams/${encodeURIComponent(tid)}/keys`, { credentials: 'include', headers: hdrs });
                                    if (kr.ok) {
                                        res.api_key = pickKey(await kr.json());
                                    }
                                    if (!res.api_key) {
                                        const cr = await fetch(`/_api/api/teams/${encodeURIComponent(tid)}/keys`, {
                                            method: 'POST',
                                            credentials: 'include',
                                            headers: hdrs,
                                            body: JSON.stringify({ name: 'ai-group-chat-gateway' })
                                        });
                                        if (cr.ok) res.api_key = pickKey(await cr.json());
                                    }
                                }
                            }
                        } catch (e) {}
                        return res;
                    }""",
                    out["jwt_token"],
                )
                if isinstance(api_res, dict) and api_res.get("api_key"):
                    out["api_key"] = str(api_res["api_key"]).strip()

            # UI fallback on `/api` via `[data-testid="api-key-create"]`
            if not out["api_key"]:
                for reveal_sel in ('[data-testid*="copy"]', 'button[aria-label*="Copy"]', 'td button:has-text("Copy")'):
                    loc_r = page.locator(reveal_sel).first
                    if loc_r.count() > 0 and loc_r.is_visible(timeout=600):
                        with contextlib.suppress(Exception):
                            loc_r.click(timeout=1500)
                            page.wait_for_timeout(800)
                create_btn = page.locator('[data-testid="api-key-create"], button:has-text("Create API Key")').first
                if create_btn.count() > 0 and create_btn.is_visible(timeout=1200):
                    with contextlib.suppress(Exception):
                        create_btn.click(timeout=2000)
                        page.wait_for_timeout(1200)
                        inp = page.locator('.ant-modal-content input[type="text"], div[role="dialog"] input').first
                        if inp.count() > 0 and inp.is_visible(timeout=1000):
                            inp.fill("ai-group-chat")
                        ok_btn = page.locator('.ant-modal-content button[type="submit"], .ant-modal-content button:has-text("Create"), .ant-modal-content button:has-text("Submit"), div[role="dialog"] button:has-text("Create")').first
                        if ok_btn.count() > 0 and ok_btn.is_visible(timeout=1000):
                            ok_btn.click(timeout=2000)
                            page.wait_for_timeout(2000)
                dom_key = page.evaluate(
                    r"""() => {
                        for (const el of Array.from(document.querySelectorAll('input, textarea, code, pre'))) {
                            const v = (el.value || el.textContent || '').trim();
                            if (/^[A-Za-z0-9_-]{32,128}$/.test(v) && !v.includes('.')) {
                                return v;
                            }
                        }
                        return '';
                    }"""
                )
                if dom_key and len(str(dom_key)) >= 32:
                    out["api_key"] = str(dom_key).strip()
        except Exception:
            pass

    _sync_tokens_from_page()
    return out


def _notify_gateways_reload() -> None:
    for url, method in (
        ("http://127.0.0.1:8048/reload", "POST"),
        ("http://127.0.0.1:8046/routing/reload", "POST"),
    ):
        with contextlib.suppress(Exception):
            req = urllib.request.Request(url, data=b"{}", headers={"Content-Type": "application/json"}, method=method)
            with urllib.request.urlopen(req, timeout=1.8):
                pass


def upsert_pool_account_config(
    root: Path,
    pool: str,
    acct: str,
    email: str,
    *,
    proxy_port: int = 0,
    proxy_node: str = "",
    enabled: bool = True,
) -> Path:
    """Ensure `bots/<pool>/config.json` registers `acct` with its pinned Clash proxy."""
    bot_dir = Path(root) / "bots" / pool
    bot_dir.mkdir(parents=True, exist_ok=True)
    cfg_path = bot_dir / "config.json"
    cfg = _load_json(cfg_path, {"pool": pool, "accounts": []})
    if not isinstance(cfg, dict):
        cfg = {"pool": pool, "accounts": []}
    accts = cfg.get("accounts")
    if not isinstance(accts, list):
        accts = []
        cfg["accounts"] = accts

    canon, _ = gsv.canonical_email(email)
    eff_email = canon or str(email or "").strip()
    found = None
    for item in accts:
        if isinstance(item, dict) and str(item.get("name") or "") == acct:
            found = item
            break
    if found is None:
        found = {"name": acct, "email": eff_email, "enabled": bool(enabled)}
        accts.append(found)
    else:
        if eff_email:
            found["email"] = eff_email
        if "enabled" not in found:
            found["enabled"] = bool(enabled)
    if proxy_port > 0 and proxy_port != 7890:
        found["proxy_port"] = int(proxy_port)
    if proxy_node:
        found["proxy_node"] = str(proxy_node)

    _atomic_write_json(cfg_path, cfg, mode=0o644)
    if eff_email:
        prof_root = bot_dir / "profiles"
        prof_root.mkdir(parents=True, exist_ok=True)
        (prof_root / f"{acct}.email").write_text(eff_email + "\n", encoding="utf-8")
    return cfg_path


def harvest_and_persist_platform_credentials(
    root: Path,
    pool: str,
    acct: str,
    email: str,
    *,
    ctx: Any = None,
    page: Any = None,
    proxy_port: int = 0,
    proxy_node: str = "",
    captured_headers: dict[str, str] | None = None,
    wean_google: bool = True,
) -> dict[str, Any]:
    """Extract credentials from an authenticated browser context, save 0600 token state, and wean 3rd-party Google cookies."""
    root = Path(root)
    spec = FREE_PLATFORM_SPECS[pool]
    canon, _ = gsv.canonical_email(email)
    eff_email = canon or str(email or "").strip()
    prof_dir = root / "bots" / pool / "profiles" / acct
    prof_dir.mkdir(parents=True, mode=0o700, exist_ok=True)

    if proxy_port <= 0 and eff_email:
        pin = gsv.resolve_pinned_proxy(root, eff_email, auto_assign=True)
        proxy_port = int(pin.get("proxy_port") or 0)
        proxy_node = proxy_node or str(pin.get("proxy_node") or "")
    proxy_url = f"http://127.0.0.1:{proxy_port}" if proxy_port > 0 else ""

    prev_tok = load_saved_token_doc(root, pool, acct)
    api_key = str((captured_headers or {}).get("api_key") or prev_tok.get("api_key") or "").strip()
    jwt_token = str((captured_headers or {}).get("jwt_token") or prev_tok.get("jwt_token") or "").strip()
    checkin_note = ""

    if page is not None:
        if pool == "aistudio":
            extracted = _extract_aistudio_api_key(page, proxy_url=proxy_url)
            if extracted:
                api_key = extracted
        elif pool == "apinex":
            apx = _extract_apinex_api_key_and_checkin(page)
            if apx.get("api_key"):
                api_key = str(apx["api_key"]).strip()
            if apx.get("checkin_ok"):
                checkin_note = "checkin=ok"
        elif pool == "onemin":
            om = _extract_onemin_credentials_and_claim(page, captured_headers or {})
            if om.get("api_key"):
                api_key = str(om["api_key"]).strip()
            if om.get("jwt_token"):
                jwt_token = str(om["jwt_token"]).strip()
            if om.get("daily_claimed"):
                checkin_note = "daily_visit=ok"

        loc_info = _extract_page_local_tokens(page)
        ak_loc, jwt_loc = _parse_jwt_or_token_from_map(loc_info.get("tokens") or {})
        if ak_loc and not api_key and (pool not in ("zemith", "aistudio") or (not ak_loc.startswith("AIzaSy") and _is_usable_aistudio_key(ak_loc))):
            api_key = ak_loc
        if jwt_loc and not jwt_token:
            jwt_token = jwt_loc
    else:
        loc_info = {}

    # Persist storage_state.json before weaning so localStorage origins are preserved
    if ctx is not None:
        with contextlib.suppress(Exception):
            ss = ctx.storage_state()
            _atomic_write_json(prof_dir / "storage_state.json", ss, mode=0o600)

    wean_res: dict[str, Any] = {}
    if spec.get("first_party_google"):
        if eff_email:
            with contextlib.suppress(Exception):
                if ctx is not None:
                    gsv.checkin_rotated_google_cookies(
                        root,
                        eff_email,
                        ctx.cookies() or [],
                        source=f"oauth_ok:{pool}",
                        profile_dir=prof_dir,
                        verified_inbox=False,
                    )
                gsv.record_google_sso_success(
                    root,
                    eff_email,
                    source_pool=pool,
                    source_profile_dir=prof_dir,
                    verified_ok=True,
                    propagate=False,
                    flush_sqlite=False,
                )
    elif wean_google:
        with contextlib.suppress(Exception):
            wean_res = gsv.wean_third_party_profile_google_cookies(
                root,
                pool,
                prof_dir,
                email=eff_email,
                ctx=ctx,
                source=f"oauth_wean:{pool}",
            )

    # Re-dump storage_state after weaning so cookies exclude *.google.* while origins localStorage stays intact
    if ctx is not None and not spec.get("first_party_google") and wean_google:
        with contextlib.suppress(Exception):
            ss_clean = ctx.storage_state()
            clean_cks = [
                c for c in (ss_clean.get("cookies") or [])
                if isinstance(c, dict) and not gsv.is_google_domain(str(c.get("domain") or ""))
            ]
            _atomic_write_json(
                prof_dir / "storage_state.json",
                {"cookies": clean_cks, "origins": ss_clean.get("origins") or []},
                mode=0o600,
            )

    app_cookies_count = 0
    sf = prof_dir / "storage_state.json"
    if sf.is_file():
        sdoc = _load_json(sf, {})
        if isinstance(sdoc, dict):
            app_cookies_count = len(sdoc.get("cookies") or [])

    if pool in ("aistudio", "apinex"):
        session_ok = bool(api_key)
    elif pool == "onemin":
        session_ok = bool(api_key or jwt_token)
    else:
        session_ok = bool(
            api_key
            or jwt_token
            or loc_info.get("hasAuthMarker")
            or gsv._profile_has_any_app_auth(prof_dir, pool)
        )

    api_verified = False
    aistudio_probe_note = ""
    if pool == "aistudio" and api_key:
        usable, code, info_m = _probe_aistudio_usable(api_key, proxy_url=proxy_url)
        if not usable and info_m not in ("billing_required", "auth_rejected_401", "auth_rejected_403"):
            time.sleep(2.5)
            usable, code, info_m = _probe_aistudio_usable(api_key, proxy_url=proxy_url)
        api_verified = usable
        aistudio_probe_note = info_m
        if not usable and info_m == "billing_required":
            api_key = ""
            session_ok = False
    elif pool == "apinex" and api_key:
        code, _, _ = _probe_http_json(
            "https://api.apinex.bond/v1/models",
            headers={"Authorization": f"Bearer {api_key}"},
            proxy_url=proxy_url,
            timeout=12.0,
        )
        api_verified = code == 200
    elif pool == "onemin" and api_key:
        code, _, _ = _probe_http_json(
            "https://api.1min.ai/openai/v1/models",
            headers={"API-KEY": api_key, "Authorization": f"Bearer {api_key}"},
            proxy_url=proxy_url,
            timeout=12.0,
        )
        api_verified = code == 200
    elif pool == "onemin" and jwt_token:
        code, _, _ = _probe_http_json(
            "https://app.1min.ai/_api/users",
            headers={"X-Auth-Token": (jwt_token if str(jwt_token).lower().startswith("bearer ") else f"Bearer {jwt_token}"), "Origin": "https://app.1min.ai", "Referer": "https://app.1min.ai/"},
            proxy_url=proxy_url,
            timeout=12.0,
        )
        api_verified = code == 200

    now_ts = int(time.time())
    tok_doc = {
        "pool": pool,
        "account": acct,
        "email": eff_email,
        "api_key": api_key,
        "jwt_token": jwt_token,
        "session_ok": session_ok,
        "api_verified": api_verified,
        "proxy_port": proxy_port,
        "proxy_node": proxy_node,
        "app_cookies_count": app_cookies_count,
        "local_storage_keys": loc_info.get("keys") or prev_tok.get("local_storage_keys") or [],
        "weaned_google_cookies": bool(wean_google and not spec.get("first_party_google")),
        "updated_at": now_ts,
    }
    _atomic_write_json(token_file_path(root, pool, acct), tok_doc, mode=0o600)
    upsert_pool_account_config(
        root,
        pool,
        acct,
        eff_email,
        proxy_port=proxy_port,
        proxy_node=proxy_node,
        enabled=True,
    )

    detail_bits = []
    if api_key:
        detail_bits.append(f"key={mask_secret(api_key)}")
    if jwt_token:
        detail_bits.append("jwt=ok")
    if api_verified:
        detail_bits.append("api=200")
    elif session_ok:
        detail_bits.append("session=ok")
    if checkin_note:
        detail_bits.append(checkin_note)
    if proxy_port > 0:
        detail_bits.append(f":{proxy_port}")
    detail_str = " / ".join(detail_bits) or "ok"

    st_path = root / "bots" / pool / "state" / "accounts-status.json"
    st_doc = _load_json(st_path, {"accounts": {}})
    if not isinstance(st_doc, dict):
        st_doc = {"accounts": {}}
    st_accts = st_doc.setdefault("accounts", {})
    st_accts[acct] = {
        "state": "ok" if session_ok else "logged_out",
        "until": 0 if session_ok else now_ts + 1800,
        "detail": detail_str,
        "last_ok": now_ts if session_ok else 0,
        "has_api_key": bool(api_key),
        "has_jwt": bool(jwt_token),
        "api_verified": api_verified,
        "proxy_port": proxy_port,
    }
    _atomic_write_json(st_path, st_doc, mode=0o644)
    _notify_gateways_reload()
    return {
        "ok": session_ok,
        "pool": pool,
        "account": acct,
        "email": eff_email,
        "has_api_key": bool(api_key),
        "api_key_masked": mask_secret(api_key),
        "has_jwt": bool(jwt_token),
        "api_verified": api_verified,
        "proxy_port": proxy_port,
        "wean": wean_res,
        "detail": detail_str,
    }


def _click_first_visible(page: Any, selectors: tuple[str, ...], *, ctx: Any = None, expect_popup: bool = False) -> Any:
    for sel in selectors:
        try:
            loc = page.locator(sel).first
            if loc.count() > 0 and loc.is_visible(timeout=900):
                before_pages = {id(p) for p in (getattr(ctx, "pages", None) or [])} if ctx is not None else set()
                before_url = str(getattr(page, "url", "") or "")
                with contextlib.suppress(Exception):
                    loc.scroll_into_view_if_needed(timeout=1500)
                try:
                    loc.click(timeout=3500)
                except Exception:
                    loc.click(force=True, timeout=3500)
                if not expect_popup and "Log In" in sel and page.locator(".ant-modal-content, [role=dialog]").count() == 0:
                    with contextlib.suppress(Exception):
                        page.wait_for_timeout(800)
                    if page.locator(".ant-modal-content, [role=dialog]").count() == 0:
                        with contextlib.suppress(Exception):
                            loc.click(force=True, timeout=2500)
                if expect_popup and ctx is not None:
                    for _ in range(12):
                        page.wait_for_timeout(450)
                        for p in reversed(list(getattr(ctx, "pages", None) or [])):
                            if not p.is_closed() and id(p) not in before_pages:
                                return p
                        cur_u = str(getattr(page, "url", "") or "")
                        if cur_u != before_url and "accounts.google.com" in cur_u.lower():
                            return page
                return page
        except Exception:
            continue
    return None


def _try_gentle_turnstile_click(page: Any) -> bool:
    """Disabled: anti-bot Turnstile/CAPTCHA challenges must always be handed off to human desktop."""
    return False


def login_platform_with_sealed_gmail(
    root: Path,
    pool: str,
    acct: str,
    email: str = "",
    *,
    proxy_override: str = "",
    headful: bool = False,
    wait_manual: bool = False,
    timeout_sec: int = 240,
) -> tuple[int, dict[str, Any]]:
    """Execute unified Sealed-Gmail login -> platform Google SSO -> permanent token/session save -> Google cookie weaning."""
    root = Path(root)
    if pool not in FREE_PLATFORM_SPECS:
        return 2, {"ok": False, "error": f"unsupported_pool:{pool}"}
    spec = FREE_PLATFORM_SPECS[pool]

    prof_dir = root / "bots" / pool / "profiles" / acct
    prof_dir.mkdir(parents=True, mode=0o700, exist_ok=True)

    eff_email = str(email or "").strip() or gwsso.resolve_account_email_hint(root, pool, acct)
    canon, _ = gsv.canonical_email(eff_email)
    if canon:
        eff_email = canon
        (prof_dir.parent / f"{acct}.email").write_text(canon + "\n", encoding="utf-8")

    pinned = gsv.ensure_live_proxy_for_email(
        root,
        canon or acct,
        prefer_us=(pool == "aistudio"),
        check_connectivity=(not bool(proxy_override)),
    )
    proxy_port = int((pinned or {}).get("proxy_port") or 0)
    proxy_node = str((pinned or {}).get("proxy_node") or "")
    proxy_url = str(proxy_override or (pinned or {}).get("proxy_url") or "").strip()
    if eff_email and proxy_port > 0:
        with contextlib.suppress(Exception):
            upsert_pool_account_config(root, pool, acct, eff_email, proxy_port=proxy_port, proxy_node=proxy_node, enabled=True)
            gsv.sync_pinned_proxy_across_pools(root, eff_email, proxy_port, proxy_node)
    if proxy_url and not proxy_port:
        m_pt = re.search(r":(\d{2,5})$", proxy_url)
        if m_pt:
            proxy_port = int(m_pt.group(1))

    has_weaned_app = pool in ("onemin", "apinex", "aistudio") and ((prof_dir / "Default").exists() or (root / "bots" / pool / "state" / "tokens" / f"{acct}.json").is_file())
    precheck_revoked = False

    # Zero-browser HTTP pre-check on Gmail Master Vault when running unattended
    if canon and not headful:
        with contextlib.suppress(Exception):
            http_probe = gsv.probe_google_session_via_http(root, canon, proxy_url=proxy_url)
            if http_probe.get("valid_session") is True:
                print(f"[{acct}] Master Gmail HTTP 预检在线 (ListAccounts=1, 免开无头浏览器)", flush=True)
            elif http_probe.get("checked") and http_probe.get("valid_session") is False:
                precheck_revoked = True
                if not has_weaned_app:
                    gsv.mark_vault_session_revoked(root, canon, "google_list_accounts:valid_session=0")
                    st_path_rev = root / "bots" / pool / "state" / "accounts-status.json"
                    st_doc_rev = _load_json(st_path_rev, {"accounts": {}})
                    if not isinstance(st_doc_rev, dict):
                        st_doc_rev = {"accounts": {}}
                    st_doc_rev.setdefault("accounts", {})[acct] = {
                        "state": "invalid",
                        "until": int(time.time()) + 1800,
                        "detail": f"needs_human_verification: google_session_revoked_need_x98_reverify (:{proxy_port})",
                        "proxy_port": proxy_port,
                    }
                    _atomic_write_json(st_path_rev, st_doc_rev, mode=0o644)
                    print(f"[{acct}] needs_human_verification: google_session_revoked_need_x98_reverify (:{proxy_port})", flush=True)
                    return 3, {"ok": False, "pool": pool, "account": acct, "state": "needs_human_verification", "reason": "google_session_revoked"}

    seeded_ok, master_ck = (False, []) if precheck_revoked else gwsso.ensure_google_sso_seeded_into_profile(
        root,
        pool,
        acct,
        eff_email,
        prof_dir,
        proxy_url=proxy_url,
        preserve_app_domains=spec.get("domains", ()),
    )

    try:
        from patchright.sync_api import sync_playwright  # type: ignore
    except Exception:
        from playwright.sync_api import sync_playwright

    gwsso.clean_chrome_locks(prof_dir)
    env, _, xvfb_proc = gwsso.launch_xvfb_or_env(acct, headful=headful)
    for k, v in env.items():
        os.environ[k] = v
    disp_str = str(os.environ.get("DISPLAY") or ":98")

    creds = cl.load_credentials_for_account(root, pool=pool, acct=acct, email=eff_email)
    captured_headers: dict[str, str] = {}

    launch_kw: dict[str, Any] = {
        "user_data_dir": str(prof_dir),
        "headless": False,
        "executable_path": "/opt/google/chrome/chrome",
        "locale": "en-US",
        "viewport": {"width": 1366, "height": 900},
        "ignore_default_args": ["--enable-automation"],
        "args": [
            "--no-sandbox",
            "--disable-dev-shm-usage",
            "--disable-blink-features=AutomationControlled",
            "--password-store=basic",
            "--use-mock-keychain",
            "--disable-features=BoundSessionCredentials",
        ],
    }
    if proxy_url:
        launch_kw["proxy"] = {"server": proxy_url, "bypass": "127.0.0.1,localhost"}

    lease_cm = (
        gsv.google_session_lease(root, eff_email, holder=f"oauth:{pool}:{acct}", timeout_sec=120.0)
        if "@" in eff_email
        else contextlib.nullcontext({"acquired": False})
    )

    final_state: dict[str, Any] = {"status": "needs_login", "logged_in": False}
    saved_res: dict[str, Any] = {}
    final_url = ""

    try:
        with lease_cm, sync_playwright() as pw:
            ctx = pw.chromium.launch_persistent_context(**launch_kw)
            with contextlib.suppress(Exception):
                setattr(ctx, "_aigroupchat_profile_dir", str(prof_dir))

            if master_ck:
                with contextlib.suppress(Exception):
                    ctx.add_cookies(master_ck)

            def _on_request(req: Any) -> None:
                with contextlib.suppress(Exception):
                    ru = str(req.url or "").lower()
                    hdrs = req.headers or {}
                    if pool == "onemin" and "1min.ai" in ru:
                        ak_h = hdrs.get("api-key") or ""
                        if ak_h and len(ak_h) >= 24:
                            captured_headers["api_key"] = ak_h
                        x_auth = hdrs.get("x-auth-token") or hdrs.get("X-Auth-Token") or ""
                        if x_auth and len(x_auth) >= 24:
                            captured_headers["jwt_token"] = x_auth
                        au_h = hdrs.get("authorization") or ""
                        if au_h.lower().startswith("bearer "):
                            tok = au_h[7:].strip()
                            if len(tok) >= 24:
                                captured_headers["jwt_token"] = tok
                    elif pool == "apinex" and "apinex.bond" in ru:
                        au_h = hdrs.get("authorization") or ""
                        if "sk-apx-" in au_h:
                            m = APINEX_KEY_RE.search(au_h)
                            if m:
                                captured_headers["api_key"] = m.group(1)

            if pool == "onemin":
                with contextlib.suppress(Exception):
                    ctx.add_init_script(
                        "try{if(location.hostname.includes('1min.ai')){const c=JSON.parse(localStorage.getItem('tutorials')||'{}');c.guestView='close';localStorage.setItem('tutorials',JSON.stringify(c));}}catch(e){}"
                    )
            ctx.on("request", _on_request)
            main_pg = ctx.pages[0] if ctx.pages else ctx.new_page()

            def _eval_app(pg: Any) -> dict[str, Any]:
                u = str(getattr(pg, "url", "") or "")
                t = ""
                b = ""
                with contextlib.suppress(Exception):
                    t = str(pg.title() or "")
                with contextlib.suppress(Exception):
                    b = str(pg.inner_text("body", timeout=2500) or "")[:4000]
                loc = _extract_page_local_tokens(pg)
                ak_l, jwt_l = _parse_jwt_or_token_from_map(loc.get("tokens") or {})
                has_loc = bool(ak_l or jwt_l or loc.get("hasAuthMarker"))
                return evaluate_free_platform_page_state(pool, u, t, b, has_local_auth=has_loc)

            already_app_logged_in = False
            if pool in ("onemin", "apinex", "aistudio") and ((prof_dir / "Default").exists() or (root / "bots" / pool / "state" / "tokens" / f"{acct}.json").is_file()):
                with contextlib.suppress(Exception):
                    main_pg.goto(spec["login_url"], wait_until="domcontentloaded", timeout=25000)
                main_pg.wait_for_timeout(3200)
                for _ in range(8):
                    if pool == "onemin":
                        _dismiss_1min_tour_and_prepare(main_pg)
                    pre_st = _eval_app(main_pg)
                    if pre_st.get("status") == "loading":
                        main_pg.wait_for_timeout(1500)
                        continue
                    if pre_st.get("status") == "cf_challenge":
                        break
                    break
                if _eval_app(main_pg).get("logged_in"):
                    already_app_logged_in = True
                    app_pg = main_pg
                    final_state = _eval_app(main_pg)

            if not already_app_logged_in and precheck_revoked and canon:
                gsv.mark_vault_session_revoked(root, canon, "google_list_accounts:valid_session=0")
                st_path_rev = root / "bots" / pool / "state" / "accounts-status.json"
                st_doc_rev = _load_json(st_path_rev, {"accounts": {}})
                if not isinstance(st_doc_rev, dict):
                    st_doc_rev = {"accounts": {}}
                st_doc_rev.setdefault("accounts", {})[acct] = {
                    "state": "invalid",
                    "until": int(time.time()) + 1800,
                    "detail": f"needs_human_verification: google_session_revoked_need_x98_reverify (:{proxy_port})",
                    "proxy_port": proxy_port,
                }
                _atomic_write_json(st_path_rev, st_doc_rev, mode=0o644)
                with contextlib.suppress(Exception):
                    ctx.close()
                print(f"[{acct}] needs_human_verification: google_session_revoked_need_x98_reverify (:{proxy_port})", flush=True)
                return 3, {"ok": False, "pool": pool, "account": acct, "state": "needs_human_verification", "reason": "google_session_revoked"}

            # Step A: Warm Sealed Gmail first so Google cookies rotate cleanly in Single-Writer Vault
            if not already_app_logged_in and "@" in eff_email:
                warm = gwsso.warm_sealed_gmail_in_context(
                    root,
                    ctx,
                    main_pg,
                    eff_email,
                    pool=pool,
                    acct=acct,
                    timeout_ms=25000,
                )
                if warm.get("signed_out") and (wait_manual or creds.get("password")):
                    au = gsv.get_email_authuser(root, eff_email)
                    with contextlib.suppress(Exception):
                        main_pg.goto(
                            f"https://accounts.google.com/ServiceLogin?service=mail&passive=true&continue=https%3A%2F%2Fmail.google.com%2Fmail%2Fu%2F{max(0, int(au))}%2F%23inbox",
                            wait_until="domcontentloaded",
                            timeout=25000,
                        )
                    gwsso.run_google_oauth_with_handoff(
                        main_pg,
                        acct,
                        creds,
                        root=root,
                        timeout_sec=min(90, max(40, int(timeout_sec or 90))) if not wait_manual else int(timeout_sec or 0),
                        wait_manual=bool(wait_manual),
                        is_target_ready=lambda pg: "mail.google.com/mail" in str(getattr(pg, "url", "") or "").lower()
                        and "accounts.google.com" not in str(getattr(pg, "url", "") or "").lower(),
                        disp=disp_str,
                    )
                    with contextlib.suppress(Exception):
                        gsv.checkin_rotated_google_cookies(
                            root,
                            eff_email,
                            ctx.cookies() or [],
                            source=f"gmail_reauth:{pool}",
                            verified_inbox=True,
                        )

            # Step B: Open target platform login/app URL
            if not already_app_logged_in:
                app_pg = ctx.new_page() if "mail.google.com" in str(main_pg.url or "").lower() else main_pg
                with contextlib.suppress(Exception):
                    app_pg.goto(spec["login_url"], wait_until="domcontentloaded", timeout=30000)
                app_pg.wait_for_timeout(3200)

            # Wait out APInex "Checking session...", Overchat SSR hydration, or Cloudflare Turnstile
            for _ in range(1 if already_app_logged_in else 12):
                if pool == "onemin":
                    _dismiss_1min_tour_and_prepare(app_pg)
                final_state = _eval_app(app_pg)
                if final_state.get("status") == "loading":
                    app_pg.wait_for_timeout(1800)
                    continue
                if final_state.get("status") == "cf_challenge":
                    break
                # Wait briefly if SSR SPA hasn't mounted either login triggers or authenticated view
                if not final_state.get("logged_in") and final_state.get("status") != "google_oauth":
                    has_any_btn = False
                    for sel in tuple(spec.get("pre_triggers") or ()) + tuple(spec.get("sso_triggers") or ()):
                        with contextlib.suppress(Exception):
                            loc_chk = app_pg.locator(sel).first
                            if loc_chk.count() > 0 and loc_chk.is_visible(timeout=250):
                                has_any_btn = True
                                break
                    if has_any_btn:
                        break
                    app_pg.wait_for_timeout(1500)
                    continue
                break

            # Step C: Trigger Google SSO if not yet authenticated
            if not final_state.get("logged_in"):
                if pool == "onemin":
                    _dismiss_1min_tour_and_prepare(app_pg)
                if spec.get("pre_triggers"):
                    for _ptry in range(3):
                        _click_first_visible(app_pg, tuple(spec["pre_triggers"]), ctx=ctx, expect_popup=False)
                        app_pg.wait_for_timeout(1600)
                        if pool != "onemin" or app_pg.locator('.ant-modal-content button:has-text("Log in with Google"), button:has-text("Log in with Google")').count() > 0:
                            break
                        _dismiss_1min_tour_and_prepare(app_pg)
                    if pool == "onemin":
                        _dismiss_1min_tour_and_prepare(app_pg, wait_gsi_ms=15000)

                with contextlib.suppress(Exception):
                    cb_res = gwsso.auto_check_safe_checkboxes(app_pg, max_clicks=6)
                    if cb_res.get("checked"):
                        app_pg.wait_for_timeout(500)
                if spec.get("require_terms_checkbox"):
                    with contextlib.suppress(Exception):
                        for _ in range(10):
                            dis = app_pg.locator("a.user-google-btn.is-disabled").count()
                            if dis == 0:
                                break
                            gwsso.auto_check_safe_checkboxes(app_pg, max_clicks=4)
                            app_pg.wait_for_timeout(400)

                if pool == "onemin":
                    with contextlib.suppress(Exception):
                        app_pg.locator('.ant-modal-content button:has-text("Log in with Google"), button:has-text("Log in with Google")').first.wait_for(state="visible", timeout=8000)

                sso_pg = _click_first_visible(
                    app_pg,
                    tuple(spec.get("sso_triggers") or ()),
                    ctx=ctx,
                    expect_popup=True,
                ) or app_pg
                with contextlib.suppress(Exception):
                    sso_pg.wait_for_load_state("domcontentloaded", timeout=15000)
                sso_pg.wait_for_timeout(2200)

                def _is_platform_ready(pg: Any) -> bool:
                    for cand in reversed([x for x in (ctx.pages or []) if not x.is_closed()]):
                        cu = str(getattr(cand, "url", "") or "").lower()
                        if "mail.google.com" in cu:
                            continue
                        st_c = _eval_app(cand)
                        if st_c.get("logged_in"):
                            return True
                    return bool(_eval_app(app_pg).get("logged_in"))

                if not _is_platform_ready(sso_pg):
                    gwsso.run_google_oauth_with_handoff(
                        sso_pg,
                        acct,
                        creds,
                        root=root,
                        timeout_sec=min(95, max(40, int(timeout_sec or 95))) if not wait_manual else int(timeout_sec or 0),
                        wait_manual=bool(wait_manual),
                        is_target_ready=_is_platform_ready,
                        disp=disp_str,
                    )
                    if not app_pg.is_closed():
                        with contextlib.suppress(Exception):
                            app_pg.wait_for_timeout(2200)

                # Pick active platform tab if popup redirected or main tab refreshed
                for cand in reversed([x for x in (ctx.pages or []) if not x.is_closed()]):
                    cu = str(getattr(cand, "url", "") or "").lower()
                    if any(d in cu for d in spec.get("domains", ())):
                        app_pg = cand
                        break

                final_state = _eval_app(app_pg)

                # Manual handoff loop on :98 if Cloudflare Turnstile or custom platform onboarding step remains
                if wait_manual and not final_state.get("logged_in"):
                    tgt = str(os.environ.get("AIGROUPCHAT_HANDOFF_TARGET") or ("recovery" if disp_str == ":98" else "display0"))
                    wait_budget = gwsso.effective_manual_wait_sec(timeout_sec, default_min=240)
                    dl = time.time() + wait_budget
                    reason = (
                        f"请在下方完成 {spec['label']} 人机验证或点击 Continue with Google，完成后自动固化保存"
                    )
                    print(f"[{acct}] [HANDOFF_REQUIRED] target={tgt} display={disp_str} reason={reason}", flush=True)
                    with contextlib.suppress(Exception):
                        gwsso.focus_display_chrome_window(disp_str, profile_dir=prof_dir, pid=os.getpid())
                    st_cmd: dict[str, Any] = {}
                    while time.time() < dl:
                        if app_pg.is_closed():
                            break
                        pgs_open = [x for x in (ctx.pages or []) if not x.is_closed() and "mail.google.com" not in str(x.url or "").lower()]
                        cur_pg = pgs_open[-1] if pgs_open else app_pg
                        cmd_res = gwsso.poll_handoff_cmd_file(
                            cur_pg,
                            creds,
                            st_cmd,
                            target_ready_fn=lambda pg: bool(_eval_app(pg).get("logged_in")),
                        )
                        final_state = _eval_app(cur_pg)
                        if (cmd_res and cmd_res.get("completed")) or final_state.get("logged_in"):
                            app_pg = cur_pg
                            final_state["logged_in"] = True
                            break
                        app_pg.wait_for_timeout(800)

            final_url = str(getattr(app_pg, "url", "") or "")
            if final_state.get("logged_in"):
                saved_res = harvest_and_persist_platform_credentials(
                    root,
                    pool,
                    acct,
                    eff_email,
                    ctx=ctx,
                    page=app_pg,
                    proxy_port=proxy_port,
                    proxy_node=proxy_node,
                    captured_headers=captured_headers,
                    wean_google=True,
                )
            with contextlib.suppress(Exception):
                ctx.close()
    finally:
        gwsso.stop_xvfb(xvfb_proc)

    if final_state.get("logged_in") and saved_res.get("ok"):
        print(f"oauth_ok: {acct} [{pool}] | {saved_res.get('detail')}", flush=True)
        return 0, saved_res

    st_path = root / "bots" / pool / "state" / "accounts-status.json"
    st_doc = _load_json(st_path, {"accounts": {}})
    if not isinstance(st_doc, dict):
        st_doc = {"accounts": {}}
    fail_state = "cf_wall" if final_state.get("status") == "cf_challenge" else "logged_out"
    st_doc.setdefault("accounts", {})[acct] = {
        "state": fail_state,
        "until": int(time.time()) + 1800,
        "detail": f"{final_state.get('reason') or fail_state} (:{proxy_port})",
        "proxy_port": proxy_port,
    }
    _atomic_write_json(st_path, st_doc, mode=0o644)
    upsert_pool_account_config(root, pool, acct, eff_email, proxy_port=proxy_port, proxy_node=proxy_node, enabled=True)
    print(f"[{acct}] needs_human_verification: {pool} not authenticated ({final_url[:100]})", flush=True)
    return 3, {"ok": False, "pool": pool, "account": acct, "state": fail_state, "url": final_url}


def check_platform_account(root: Path, pool: str, acct: str) -> tuple[int, dict[str, Any]]:
    """Verify persisted API key or web session over the account's pinned Clash proxy."""
    root = Path(root)
    if pool not in FREE_PLATFORM_SPECS:
        return 2, {"ok": False, "error": f"unsupported_pool:{pool}"}
    prof_dir = root / "bots" / pool / "profiles" / acct
    tok_doc = load_saved_token_doc(root, pool, acct)
    email_hint = str(tok_doc.get("email") or gwsso.resolve_account_email_hint(root, pool, acct) or "").strip()
    proxy_url = gwsso.resolve_proxy_for_pool_account(root, pool, acct, email_hint=email_hint, auto_assign=True)
    proxy_port = 0
    m_pt = re.search(r":(\d{2,5})$", proxy_url or "")
    if m_pt:
        proxy_port = int(m_pt.group(1))

    api_key = str(tok_doc.get("api_key") or "").strip()
    jwt_token = str(tok_doc.get("jwt_token") or "").strip()
    ok = False
    detail = "missing_credentials"

    if pool == "aistudio" and api_key:
        usable, code, info_m = _probe_aistudio_usable(api_key, proxy_url=proxy_url)
        ok = usable
        detail = f"aistudio_api={code} probe={info_m} key={mask_secret(api_key)} (:{proxy_port})"
    elif pool == "apinex" and api_key:
        code, _, doc = _probe_http_json(
            "https://api.apinex.bond/v1/models",
            headers={"Authorization": f"Bearer {api_key}"},
            proxy_url=proxy_url,
            timeout=15.0,
        )
        cnt = len(doc.get("data") or []) if isinstance(doc, dict) else 0
        ok = code == 200
        detail = f"apinex_api={code} models={cnt} key={mask_secret(api_key)} (:{proxy_port})"
    elif pool == "onemin" and api_key:
        code, _, doc = _probe_http_json(
            "https://api.1min.ai/openai/v1/models",
            headers={"API-KEY": api_key, "Authorization": f"Bearer {api_key}"},
            proxy_url=proxy_url,
            timeout=15.0,
        )
        cnt = len(doc.get("data") or []) if isinstance(doc, dict) else 0
        ok = code == 200
        detail = f"onemin_api={code} models={cnt} key={mask_secret(api_key)} (:{proxy_port})"
    elif pool == "onemin" and jwt_token:
        code, _, _ = _probe_http_json(
            "https://app.1min.ai/_api/users",
            headers={"X-Auth-Token": (jwt_token if str(jwt_token).lower().startswith("bearer ") else f"Bearer {jwt_token}"), "Origin": "https://app.1min.ai", "Referer": "https://app.1min.ai/"},
            proxy_url=proxy_url,
            timeout=15.0,
        )
        ok = code == 200
        detail = f"onemin_web={code} (:{proxy_port})"
    else:
        has_auth = gsv._profile_has_any_app_auth(prof_dir, pool)
        ok = bool(has_auth or jwt_token or tok_doc.get("session_ok"))
        detail = f"web_session={'ok' if ok else 'logged_out'} (:{proxy_port})"

    now_ts = int(time.time())
    st_path = root / "bots" / pool / "state" / "accounts-status.json"
    st_doc = _load_json(st_path, {"accounts": {}})
    if not isinstance(st_doc, dict):
        st_doc = {"accounts": {}}
    st_doc.setdefault("accounts", {})[acct] = {
        "state": "ok" if ok else "logged_out",
        "until": 0 if ok else now_ts + 1800,
        "detail": detail,
        "last_ok": now_ts if ok else int((st_doc.get("accounts", {}).get(acct) or {}).get("last_ok") or 0),
        "has_api_key": bool(api_key),
        "has_jwt": bool(jwt_token),
        "proxy_port": proxy_port,
    }
    _atomic_write_json(st_path, st_doc, mode=0o644)
    print(f"{acct}: {'ok' if ok else 'logged_out'} | {detail}", flush=True)
    return (0 if ok else 3), {"ok": ok, "pool": pool, "account": acct, "detail": detail, "proxy_port": proxy_port}


def run_accounts_cli(pool: str, bot_dir: Path, argv: list[str] | None = None) -> int:
    """Standard `accounts.py status|check|reset|enable|disable` CLI entrypoint for each free pool bot."""
    root = bot_dir.parents[1]
    cfg_path = bot_dir / "config.json"
    st_path = bot_dir / "state" / "accounts-status.json"

    ap = argparse.ArgumentParser(description=f"{pool} pool account manager")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    p_chk = sub.add_parser("check")
    p_chk.add_argument("acct")
    p_rst = sub.add_parser("reset")
    p_rst.add_argument("acct")
    p_en = sub.add_parser("enable")
    p_en.add_argument("acct")
    p_dis = sub.add_parser("disable")
    p_dis.add_argument("acct")
    args = ap.parse_args(argv)

    if args.cmd == "status":
        cfg = _load_json(cfg_path, {"accounts": []})
        st = (_load_json(st_path, {"accounts": {}}) or {}).get("accounts") or {}
        for a in cfg.get("accounts") or []:
            if not isinstance(a, dict):
                continue
            nm = str(a.get("name") or "")
            em = str(a.get("email") or "-")
            rec = st.get(nm) or {}
            print(f"{nm:24s} {em:34s} state={rec.get('state', '-'):12s} detail={rec.get('detail', '-')}")
        return 0
    if args.cmd == "check":
        rc, _ = check_platform_account(root, pool, args.acct)
        return rc
    if args.cmd == "reset":
        st = _load_json(st_path, {"accounts": {}})
        st.setdefault("accounts", {})[args.acct] = {
            "state": "ok",
            "until": 0,
            "detail": "reset",
            "last_ok": int(time.time()),
        }
        _atomic_write_json(st_path, st, mode=0o644)
        return 0
    if args.cmd in ("enable", "disable"):
        cfg = _load_json(cfg_path, {"pool": pool, "accounts": []})
        for a in cfg.get("accounts") or []:
            if isinstance(a, dict) and str(a.get("name") or "") == args.acct:
                a["enabled"] = args.cmd == "enable"
        _atomic_write_json(cfg_path, cfg, mode=0o644)
        _notify_gateways_reload()
        return 0
    return 0


def run_auto_login_cli(pool: str, bot_dir: Path, argv: list[str] | None = None) -> int:
    """Standard `auto_login.py` CLI entrypoint for each free pool bot."""
    root = bot_dir.parents[1]
    ap = argparse.ArgumentParser(description=f"{pool} Sealed-Gmail SSO auto_login")
    ap.add_argument("--acct", required=True)
    ap.add_argument("--email", default="")
    ap.add_argument("--proxy", default="")
    ap.add_argument("--headful", action="store_true")
    ap.add_argument("--wait-manual", action="store_true")
    ap.add_argument("--timeout", type=int, default=240)
    args = ap.parse_args(argv)
    rc, _ = login_platform_with_sealed_gmail(
        root,
        pool,
        args.acct,
        args.email,
        proxy_override=args.proxy,
        headful=bool(args.headful),
        wait_manual=bool(args.wait_manual),
        timeout_sec=int(args.timeout or 240),
    )
    return rc


def main() -> int:
    ap = argparse.ArgumentParser(description="Unified Sealed-Gmail SSO manager for free model pools")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_login = sub.add_parser("login")
    p_login.add_argument("--pool", required=True, choices=tuple(FREE_PLATFORM_SPECS.keys()))
    p_login.add_argument("--acct", required=True)
    p_login.add_argument("--email", default="")
    p_login.add_argument("--proxy", default="")
    p_login.add_argument("--headful", action="store_true")
    p_login.add_argument("--wait-manual", action="store_true")
    p_login.add_argument("--timeout", type=int, default=240)

    p_check = sub.add_parser("check")
    p_check.add_argument("--pool", required=True, choices=tuple(FREE_PLATFORM_SPECS.keys()))
    p_check.add_argument("--acct", required=True)

    args = ap.parse_args()
    if args.cmd == "login":
        rc, _ = login_platform_with_sealed_gmail(
            DEFAULT_ROOT,
            args.pool,
            args.acct,
            args.email,
            proxy_override=args.proxy,
            headful=bool(args.headful),
            wait_manual=bool(args.wait_manual),
            timeout_sec=int(args.timeout or 240),
        )
        return rc
    if args.cmd == "check":
        rc, _ = check_platform_account(DEFAULT_ROOT, args.pool, args.acct)
        return rc
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
