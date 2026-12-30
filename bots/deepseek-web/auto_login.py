#!/usr/bin/env python3
"""Automated & desktop-interactive DeepSeek Web (`deepseek-web`) login.

Features:
- Smart Clash overseas proxy probing (avoids :7890 CN-only UI & 403 WAF nodes).
- Pre-launch Google cookie seeding from sibling pools / storage_states via email_directory.
- Tolerant DeepSeek AWS WAF 202 settling + concise error summaries (no Chrome SSL log floods).
- Decision tree across Google SSO (with popup handling & TOTP), Email+Password (with Shumei 3D
  VLM solver), safe Email-OTP detection (never mistakes +86 SMS phone inputs for email OTP),
  and clean exit code 4 on hCaptcha/Turnstile (`needs_human_verification`).
- `--headful --wait-manual` interactive desktop mode that auto-verifies & clears cooldowns.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import contextlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT_CANDIDATE = SCRIPT_DIR.parent.parent if (SCRIPT_DIR.parent / "config.json").is_file() else Path(os.environ.get("OPENAB_HOME") or "/home/ubuntu/ai-group-chat")
BOT_DIR = SCRIPT_DIR.parent if (SCRIPT_DIR.parent / "gpool.py").is_file() else (ROOT_CANDIDATE / "bots/deepseek-web")
SHARED_DIR = ROOT_CANDIDATE / "bots/shared"
for p in (str(SCRIPT_DIR), str(BOT_DIR), str(SHARED_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from cred_lookup import (  # noqa: E402
    canonical_email,
    clear_web_bridge_cooldown,
    load_credentials_for_account,
)
try:
    from web import solve_shumei_captcha_on_page  # noqa: E402
except Exception:
    solve_shumei_captcha_on_page = None  # type: ignore

from google_web_sso import (  # noqa: E402
    auto_check_safe_checkboxes,
    poll_handoff_cmd_file,
    build_chrome_context,
    fetch_email_otp,
    gsv,
    launch_xvfb_or_env,
    prepare_v10_profile_cookies,
    safe_body_text,
    has_automatable_google_step,
        is_human_challenge_active,
        step_google_oauth,
    stop_xvfb,
    visible_locator,
    warm_sealed_gmail_in_context,
)

DEFAULT_PROXY = "http://127.0.0.1:7890"
_CLASH_YAML_DEFAULT = Path.home() / ".local/share/io.github.clash-verge-rev.clash-verge-rev/clash-verge.yaml"
_VAULT_MANIFEST_DEFAULT = Path.home() / ".ai-account-vault/manifest.json"


def _summarize_exc(exc: BaseException) -> str:
    msg = str(exc or type(exc).__name__).strip()
    first = msg.splitlines()[0] if msg else type(exc).__name__
    return re.sub(r"\s+", " ", first)[:220]


_PROXY_LATENCY_MS: dict[str, int] = {}


def _probe_single_proxy(item: tuple[str, str]) -> tuple[str, str, int, int]:
    proxy_url, reason = item
    try:
        pr = urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url})
        op = urllib.request.build_opener(pr)
    except Exception:
        return proxy_url, reason, 0, 0

    g_code = 0
    try:
        resp = op.open(urllib.request.Request("https://accounts.google.com/favicon.ico", method="HEAD"), timeout=2.5)
        g_code = int(getattr(resp, "status", 200) or 200)
    except urllib.error.HTTPError as e:
        g_code = int(e.code)
    except Exception:
        g_code = 0

    ds_code = 0
    t_ds = time.monotonic()
    body = ""
    try:
        req = urllib.request.Request(
            "https://chat.deepseek.com/sign_in",
            headers={
                "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) Chrome/145.0.0.0 Safari/537.36",
                "Accept-Language": "en-US,en;q=0.9",
            },
        )
        resp = op.open(req, timeout=2.2)
        ds_code = int(getattr(resp, "status", 200) or 200)
        body = resp.read(4096).decode("utf-8", "ignore")
    except urllib.error.HTTPError as e:
        ds_code = int(e.code)
        if ds_code in (200, 202):
            try:
                body = e.read(4096).decode("utf-8", "ignore")
            except Exception:
                body = ""
    except Exception:
        ds_code = 0
    _PROXY_LATENCY_MS[proxy_url] = int((time.monotonic() - t_ds) * 1000)
    if ds_code in (200, 202):
        is_cn = ('content="CN"' in body) or ("+86" in body and "Wechat" in body and "google" not in body.lower())
        if is_cn:
            ds_code = 451

    return proxy_url, reason, g_code, ds_code


def _collect_proxy_candidates(root: Path, acct: str, target_email: str, explicit_proxy: str = "") -> list[tuple[str, str]]:
    cands: list[tuple[str, str]] = []
    seen: set[str] = set()

    def _add(url: str, reason: str) -> None:
        u = str(url or "").strip()
        if not u:
            return
        if "://" not in u:
            u = f"http://127.0.0.1:{u}" if u.isdigit() else f"http://{u}"
        if u not in seen:
            seen.add(u)
            cands.append((u, reason))

    exp_clean = str(explicit_proxy or "").strip().rstrip("/")
    if exp_clean and exp_clean != DEFAULT_PROXY:
        _add(explicit_proxy, "explicit --proxy")

    env_proxy = str(os.environ.get("DEEPSEEKWEB_PROXY") or "").strip()
    if env_proxy and env_proxy.rstrip("/") != DEFAULT_PROXY:
        _add(env_proxy, "env DEEPSEEKWEB_PROXY")

    vault_slow: list[tuple[str, str]] = []
    # Prefer deepseek-web's dedicated pool port from config.json when not SanJose07/0.1x/TW
    ds_cfg_p = root / "bots" / "deepseek-web" / "config.json"
    if ds_cfg_p.is_file():
        try:
            ds_cfg = json.loads(ds_cfg_p.read_text(encoding="utf-8"))
            for row in ds_cfg.get("accounts") or []:
                if isinstance(row, dict) and str(row.get("name") or "") == acct:
                    cpt = int(row.get("proxy_port") or 0)
                    cnd = str(row.get("proxy_node") or "")
                    if cpt > 0 and cpt != 7890:
                        citem = (f"http://127.0.0.1:{cpt}", f"deepseek config :{cpt} ({cnd or 'Clash'})")
                        if any(m in cnd for m in ("0.1倍", "0.01倍", "圣何塞07", "台湾")):
                            vault_slow.append(citem)
                        else:
                            _add(citem[0], citem[1])
                    break
        except Exception:
            pass

    if gsv is not None and target_email:
        try:
            pin = gsv.resolve_pinned_proxy(root, target_email, auto_assign=False)
            purl = str(pin.get("proxy_url") or "").strip()
            pnode = str(pin.get("proxy_node") or "")
            if purl and purl.rstrip("/") != DEFAULT_PROXY:
                pitem = (purl, f"sso vault pinned :{pin.get('proxy_port')} ({pnode or 'Clash'})")
                if any(m in pnode for m in ("0.1倍", "0.01倍", "圣何塞07", "台湾")):
                    vault_slow.append(pitem)
                else:
                    _add(pitem[0], pitem[1])
        except Exception:
            pass
    if _VAULT_MANIFEST_DEFAULT.is_file():
        try:
            manifest = json.loads(_VAULT_MANIFEST_DEFAULT.read_text(encoding="utf-8"))
            canon, _ = canonical_email(target_email)
            for vname, vrec in (manifest.get("accounts") or {}).items():
                if not isinstance(vrec, dict):
                    continue
                vem = str(vrec.get("email") or "").strip().lower()
                if vname == acct or (canon and canonical_email(vem)[0] == canon):
                    pport = vrec.get("proxy_port")
                    pnode = str(vrec.get("proxy_node") or pport or "")
                    if isinstance(pport, int) and pport > 0:
                        item = (f"http://127.0.0.1:{pport}", f"vault slot {vname} ({pnode})")
                        if "0.1倍" in pnode:
                            vault_slow.append(item)
                        else:
                            _add(item[0], item[1])
        except Exception:
            pass

    # Discover healthy Clash listeners deduplicated by node name, preferring hy2 / non-0.1x
    if _CLASH_YAML_DEFAULT.is_file():
        try:
            txt = _CLASH_YAML_DEFAULT.read_text(encoding="utf-8", errors="ignore")
            slot_ports: dict[str, int] = {}
            for m in re.finditer(r"name:\s*(acct-slot-\d+)\s*\n\s*type:\s*\w+\s*\n\s*port:\s*(\d+)", txt):
                slot_ports[m.group(1)] = int(m.group(2))
            slot_node: dict[str, str] = {}
            cur_group = None
            for ln in txt.splitlines():
                gm = re.match(r"^-\s*name:\s*(acct-slot-\d+)\s*$", ln.strip())
                if gm:
                    cur_group = gm.group(1)
                    continue
                if cur_group:
                    pm = re.match(r"^-\s*(.+?)\s*$", ln.strip())
                    if pm and not ln.strip().startswith("- name:"):
                        val = pm.group(1).strip().strip("\"'")
                        if val not in ("select", "DIRECT") and not val.startswith("type:"):
                            slot_node[cur_group] = val
                            cur_group = None

            by_node: dict[str, int] = {}
            for slot, port in sorted(slot_ports.items(), key=lambda x: x[1]):
                node = slot_node.get(slot, "")
                if node and node not in by_node:
                    by_node[node] = port

            def _node_rank(item: tuple[int, str]) -> tuple[int, int]:
                port, node = item
                low = node.lower()
                if "高速专线" in node or "hy2" in low:
                    return (0, port)
                if not any(m in node for m in ("0.1倍", "0.01倍", "圣何塞07", "台湾", "合适下载使用", "避免晚高峰", "自动", "故障")) and "cn" not in low:
                    return (1, port)
                return (2, port)

            ranked = sorted([(p, n) for n, p in by_node.items()], key=_node_rank)
            for port, node in ranked[:10]:
                _add(f"http://127.0.0.1:{port}", node)
        except Exception:
            pass

    for known_port in (17926, 17903, 17912, 17913, 17901):
        _add(f"http://127.0.0.1:{known_port}", f"overseas port :{known_port}")

    for u, r in vault_slow:
        _add(u, r)
    if not cands:
        _add(DEFAULT_PROXY, "default :7890 (no overseas port found)")
    return cands


def _resolve_login_proxies(root: Path, acct: str, target_email: str, explicit_proxy: str = "") -> list[tuple[str, str]]:
    """Return ordered proxy URLs validated for DeepSeek (non-403) + Google SSO."""
    cands = _collect_proxy_candidates(root, acct, target_email, explicit_proxy=explicit_proxy)
    exp_non_7890 = bool(str(explicit_proxy or "").strip().rstrip("/") not in ("", DEFAULT_PROXY))
    env_non_7890 = bool(str(os.environ.get("DEEPSEEKWEB_PROXY") or "").strip().rstrip("/") not in ("", DEFAULT_PROXY))
    has_pinned_first = bool(exp_non_7890 or env_non_7890 or any(("deepseek config" in r or "sso vault pinned" in r) for _, r in cands[:1]))
    if has_pinned_first:
        head, tail = cands[:1], cands[1:9]
    else:
        head, tail = [], cands[:10]

    ordered: list[tuple[str, str]] = []
    slow_fallback: list[tuple[str, str]] = []
    if head:
        p0, r0, g0, ds0 = _probe_single_proxy(head[0])
        ms0 = _PROXY_LATENCY_MS.get(p0, 9999)
        if ds0 in (200, 202):
            if exp_non_7890 or env_non_7890 or (ms0 <= 1250 and "圣何塞07" not in r0):
                ordered.append((p0, f"{r0} [google={g0}, ds={ds0}, {ms0}ms]"))
            else:
                slow_fallback.append((p0, f"{r0} [google={g0}, ds={ds0}, {ms0}ms]"))
    to_probe = tail[:6]
    if to_probe:
        results: list[tuple[str, str, int, int, int]] = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
            futs = [ex.submit(_probe_single_proxy, item) for item in to_probe]
            for fut in concurrent.futures.as_completed(futs):
                url, reason, g, ds = fut.result()
                results.append((url, reason, g, ds, _PROXY_LATENCY_MS.get(url, 9999)))
        tier1 = sorted([x for x in results if x[2] == 200 and x[3] in (200, 202)], key=lambda x: x[4])
        for url, reason, g, ds, ms in tier1[:3]:
            ordered.append((url, f"{reason} [google=200, ds={ds}, {ms}ms]"))
        for url, reason, g, ds, ms in sorted(results, key=lambda x: x[4]):
            if g != 200 and ds in (200, 202):
                ordered.append((url, f"{reason} [google={g}, ds={ds}, {ms}ms]"))
    ordered.extend(slow_fallback)
    if not ordered:
        ordered.append((explicit_proxy or os.environ.get("DEEPSEEKWEB_PROXY") or DEFAULT_PROXY, "fallback default"))
    return ordered


def _is_deepseek_ready(page: Any) -> bool:
    try:
        url = str(page.url or "").lower()
    except Exception:
        return False
    if "accounts.google.com" in url or "/sign_in" in url or "/login" in url or "/cdn-cgi/" in url:
        return False
    if "chat.deepseek.com" not in url:
        return False
    return bool(visible_locator(page, 'textarea, div#chat-input[contenteditable="true"], textarea[placeholder]', 900))


def _any_page_ready(ctx: Any) -> Any | None:
    try:
        for pg in list(ctx.pages):
            if _is_deepseek_ready(pg):
                return pg
    except Exception:
        pass
    return None


def _mark_ok(acct: str, email: str, *, ctx: Any = None) -> None:
    prof_dir = BOT_DIR / "profiles" / acct
    prof_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    clean_em = (email or "").strip()
    if clean_em:
        (prof_dir.parent / f"{acct}.email").write_text(clean_em + "\n", encoding="utf-8")
    if ctx is not None:
        if hasattr(ctx, "storage_state"):
            try:
                ss_path = prof_dir / "storage_state.json"
                ctx.storage_state(path=str(ss_path))
                os.chmod(ss_path, 0o600)
            except Exception:
                pass
        if gsv is not None:
            try:
                gsv.wean_third_party_profile_google_cookies(
                    ROOT_CANDIDATE, "deepseek-web", prof_dir, email=clean_em, ctx=ctx, source="oauth_wean:deepseek-web"
                )
            except Exception:
                pass
    try:
        import gpool as P  # type: ignore

        with P._locked() as st:
            prev = dict(st["accounts"].get(acct) or {})
            prev.update({
                "state": "ok",
                "until": 0,
                "last_ok": time.time(),
                "last_error": "",
                "detail": "auto_login verified",
            })
            st["accounts"][acct] = prev
        P.refresh_table(P.load_config())
    except Exception:
        pass
    clear_web_bridge_cooldown(ROOT_CANDIDATE, "deepseek-web", acct)


def _accept_agreements(page: Any) -> None:
    try:
        auto_check_safe_checkboxes(page, max_clicks=6)
    except Exception:
        pass


def _seed_google_cookies_for_deepseek(root: Path, acct: str, target_email: str, prof_dir: Path) -> list[dict[str, Any]]:
    """Seed v10 Google OAuth cookies from Master Vault first, else sibling pools."""
    if gsv is not None:
        try:
            vault_cks = prepare_v10_profile_cookies(
                root, "deepseek-web", acct, prof_dir, email_hint=target_email, for_oauth_login=True
            ) or []
            if not vault_cks:
                vault_cks = gsv.checkout_latest_google_cookies(root, target_email, include_live_pools=True)
            if vault_cks:
                print(f"[{acct}] 将从 Single-Writer Vault 预注入 {len(vault_cks)} 条最新 Google SSO Cookies...", flush=True)
                return vault_cks
        except Exception:
            pass
    ui_dir = root / "ui"
    if not ui_dir.is_dir():
        return []
    if str(ui_dir) not in sys.path:
        sys.path.insert(0, str(ui_dir))
    try:
        import email_directory as ed  # type: ignore
    except Exception:
        return []

    try:
        info_self = ed._inspect_chrome_google_cookies(prof_dir)
        if info_self.get("auth_hits"):
            return []
        _, rec, _ = ed._resolve_email_record(root, target_email)
        sources = ed._discover_google_cookie_sources(root, rec)
        if not sources:
            return []
        for src in sources:
            kind = src.get("kind")
            if kind == "storage_state" and src.get("google_cookies"):
                valid = ed._sanitize_playwright_cookies(
                    list(src["google_cookies"]),
                    domains=("google.com", "accounts.google.com", "mail.google.com"),
                )
                if valid:
                    print(f"[{acct}] 将向上下文注入已存 Google Cookies ({src.get('source')}, {len(valid)} 条)...", flush=True)
                    return valid
        for src in sources:
            if src.get("kind") == "chrome_profile" and src.get("auth_hits"):
                src_prof = Path(str(src.get("path") or ""))
                if src_prof.is_dir() and src_prof.resolve() != prof_dir.resolve():
                    if ed._seed_chrome_cookies_once(src_prof, prof_dir, force=True):
                        print(f"[{acct}] 已从 {src.get('source')} 预同步 Google Cookies 至隔离配置目录", flush=True)
                        return []
    except Exception:
        pass
    return []


def _wait_waf_settle(page: Any, max_wait_sec: float = 18.0) -> tuple[bool, str]:
    """Wait for DeepSeek AWS WAF 202 JS challenge or sign-in form to render."""
    deadline = time.time() + max_wait_sec
    while time.time() < deadline:
        if _is_deepseek_ready(page):
            return True, "ready"
        body = safe_body_text(page).strip()
        if len(body) >= 20:
            low = body.lower()
            if "access denied" in low or "403 forbidden" in low or "error 10" in low:
                return False, "waf_blocked"
            return True, "rendered"
        try:
            if page.locator('input, button, [role="button"]').count() > 0:
                return True, "controls"
        except Exception:
            pass
        page.wait_for_timeout(1200)
    return False, "empty_body"


def _detect_challenge(page: Any) -> str:
    try:
        url = str(page.url or "").lower()
    except Exception:
        url = ""
    if "/cdn-cgi/challenge" in url:
        return "cloudflare_challenge"
    try:
        for sel, label in (
            ('iframe[src*="hcaptcha.com"][src*="frame=challenge"], iframe[title*="hCaptcha挑战" i], iframe[title*="hCaptcha challenge" i]', "hCaptcha"),
            ('iframe[src*="hcaptcha.com"]', "hCaptcha"),
            ('iframe[src*="challenges.cloudflare.com"]', "Cloudflare Turnstile"),
            ('iframe[src*="recaptcha"]', "reCAPTCHA"),
        ):
            cnt = page.locator(sel).count()
            for idx in range(min(cnt, 4)):
                loc = page.locator(sel).nth(idx)
                try:
                    if loc.is_visible(timeout=200):
                        if label == "hCaptcha" and sel == 'iframe[src*="hcaptcha.com"]':
                            box = loc.bounding_box()
                            if not box or (box.get("width", 0) < 120 and box.get("height", 0) < 120):
                                continue
                        return label
                except Exception:
                    continue
    except Exception:
        pass
    body = safe_body_text(page).lower()
    for pat, label in (
        ("请完成真人验证", "人机验证"),
        ("请完成安全验证", "安全验证"),
        ("人机验证", "人机验证"),
        ("verify you are human", "Cloudflare/Turnstile"),
        ("i am human", "hCaptcha"),
        ("geetest", "GeeTest"),
    ):
        if pat in body:
            return label
    return ""


def _has_pending_hcaptcha(page: Any) -> bool:
    try:
        return any("hcaptcha.com" in str(getattr(f, "url", "") or "").lower() for f in (getattr(page, "frames", None) or []))
    except Exception:
        return False


def _is_cn_domestic_deepseek(page: Any) -> bool:
    """Return True when chat.deepseek.com rendered the CN domestic (+86 / WeChat) login UI with NO Google SSO."""
    body = safe_body_text(page)
    low = body.lower()
    has_cn = ("+86" in body) or ("wechat" in low) or ("微信" in body) or ("手机号" in body and "邮箱" not in body)
    if not has_cn:
        return False
    if "google" in low or "使用 google" in low:
        return False
    gbtn = visible_locator(page, 'button:has-text("Google"), div[role="button"]:has-text("Google"), button:has-text("使用 Google")', 250)
    return gbtn is None


def _save_challenge_shot(page: Any, acct: str) -> str:
    shot = f"/tmp/{acct}_deepseek_challenge.png"
    try:
        page.screenshot(path=shot, timeout=4000)
        return shot
    except Exception:
        return ""


def _has_email_otp_ui(page: Any) -> bool:
    """Return True only when an Email OTP form (with code field / send-code button AND email input) is active."""
    body = safe_body_text(page)
    if "+86" in body and "邮箱" not in body and "email" not in body.lower():
        return False
    em_inp = visible_locator(page, 'input[placeholder*="邮箱"], input[placeholder*="mail" i], input[type="email"]', 500)
    if em_inp is None:
        return False
    otp_ctrl = visible_locator(
        page,
        'input[placeholder*="code" i], input[placeholder*="验证码"], button:has-text("发送验证码"), button:has-text("Send code"), div[role="button"]:has-text("发送验证码"), div[role="button"]:has-text("Send code")',
        500,
    )
    return otp_ctrl is not None


def _try_google_sso_flow(
    ctx: Any,
    page: Any,
    acct: str,
    creds: dict[str, Any],
    *,
    timeout_sec: int,
    started_ts: float,
    pause_on_challenge: bool,
) -> tuple[bool, int, str, Any]:
    """Click Google SSO button on DeepSeek and step through OAuth (same-tab or popup)."""
    gbtn = visible_locator(
        page,
        'button:has-text("Google"), div[role="button"]:has-text("Google"), .ds-sign-in-form__social-link:has-text("Google"), button:has-text("使用 Google")',
        1800,
    )
    if gbtn is None:
        return False, 1, "no_google_button", page

    try:
        ck_all = page.locator(".cookie_banner-accept-all-button, button:has-text('接受全部'), button:has-text('Accept all')").first
        if ck_all.count() and ck_all.is_visible(timeout=500):
            ck_all.click(timeout=2000)
            page.wait_for_timeout(400)
    except Exception:
        pass
    _accept_agreements(page)
    print(f"[{acct}] Clicking DeepSeek Google SSO...", flush=True)
    prev_pages = len(ctx.pages)
    try:
        gbtn.click(timeout=3000)
    except Exception as exc:
        return False, 1, f"google_click_err: {_summarize_exc(exc)}", page

    oauth_page = page
    wait_end = time.time() + 25.0
    while time.time() < wait_end:
        ready_pg = _any_page_ready(ctx)
        if ready_pg is not None:
            return True, 0, "ready", ready_pg
        if len(ctx.pages) > prev_pages:
            oauth_page = ctx.pages[-1]
        for pg in list(ctx.pages):
            try:
                u = str(pg.url or "").lower()
            except Exception:
                u = ""
            if "accounts.google.com" in u:
                oauth_page = pg
                break
        if "accounts.google.com" in str(oauth_page.url or "").lower():
            break
        chal = _detect_challenge(oauth_page) or _detect_challenge(page)
        if chal and pause_on_challenge:
            try:
                oauth_page.wait_for_timeout(1200)
            except Exception:
                pass
            shot = _save_challenge_shot(oauth_page, acct)
            msg = f"needs_human_verification: Google SSO 触发 {chal}" + (f" (screenshot={shot})" if shot else "")
            return False, 4, msg, oauth_page
        page.wait_for_timeout(600)

    chal = _detect_challenge(oauth_page) or _detect_challenge(page)
    if not chal and _has_pending_hcaptcha(page):
        for _ in range(8):
            page.wait_for_timeout(600)
            chal = _detect_challenge(oauth_page) or _detect_challenge(page)
            if chal or "accounts.google.com" in str(oauth_page.url or "").lower():
                break
        if not chal and _has_pending_hcaptcha(page):
            chal = "hCaptcha"
    if chal and "accounts.google.com" not in str(oauth_page.url or "").lower():
        shot = _save_challenge_shot(oauth_page, acct)
        msg = f"needs_human_verification: Google SSO 触发 {chal}" + (f" (screenshot={shot})" if shot else "")
        return False, 4, msg, oauth_page

    if "accounts.google.com" not in str(oauth_page.url or "").lower():
        return False, 1, "google_no_redirect", oauth_page

    ok, rc, detail = step_google_oauth(
        oauth_page,
        acct,
        creds,
        root=ROOT_CANDIDATE,
        timeout_sec=max(40, timeout_sec),
        is_target_ready=_is_deepseek_ready,
        started_ts=started_ts,
        pause_on_challenge=pause_on_challenge,
    )
    if ok or _any_page_ready(ctx) is not None:
        return True, 0, "ready", (_any_page_ready(ctx) or oauth_page)
    return False, rc, detail, oauth_page


def _try_password_login(page: Any, acct: str, target_email: str, password: str) -> tuple[bool, str]:
    pw_tab = visible_locator(
        page,
        'div[role="button"].ds-button:has-text("密码登录"), .ds-button:has-text("Login with password"), .ds-button:has-text("Password")',
        1800,
    )
    if pw_tab is not None:
        try:
            pw_tab.click()
            page.wait_for_timeout(600)
        except Exception:
            pass

    em_inp = visible_locator(page, 'input[type="text"], input[type="email"], input[placeholder*="mail" i], input[placeholder*="邮箱"]', 2500)
    pw_inp = visible_locator(page, 'input[type="password"]', 1500)
    if em_inp is None or pw_inp is None:
        return False, "no_password_form"

    print(f"[{acct}] Filling DeepSeek email & password...", flush=True)
    try:
        em_inp.fill(target_email, timeout=5000)
        pw_inp.fill(password, timeout=5000)
    except Exception as exc:
        chal = _detect_challenge(page)
        if chal or "hcaptcha" in str(exc).lower():
            return False, f"challenge:{chal or 'hCaptcha'}"
        return False, "password_not_ready"
    _accept_agreements(page)
    sub_btn = visible_locator(
        page,
        '.ds-sign-in-form__login-button, div[role="button"].ds-button--primary:has-text("登录"), div[role="button"]:has-text("Log in"), button[type="submit"], button:has-text("登录")',
        2000,
    )
    try:
        if sub_btn is not None:
            sub_btn.click(timeout=5000)
        else:
            page.keyboard.press("Enter")
    except Exception as exc:
        chal = _detect_challenge(page)
        if chal or "hcaptcha" in str(exc).lower():
            return False, f"challenge:{chal or 'hCaptcha'}"
        raise
    page.wait_for_timeout(3200)
    if solve_shumei_captcha_on_page is not None:
        solve_shumei_captcha_on_page(page, max_attempts=3)
        page.wait_for_timeout(2000)

    if _is_deepseek_ready(page):
        return True, "ok"

    chal = _detect_challenge(page)
    if chal:
        return False, f"challenge:{chal}"

    b_after = safe_body_text(page)
    if any(k in b_after for k in ("密码错误", "密码不匹配", "账户不存在", "Incorrect", "not found")):
        return False, "wrong_password"
    return False, "password_not_ready"


def auto_login(
    acct: str,
    email: str = "",
    *,
    headful: bool = False,
    wait_manual: bool = False,
    proxy: str = "",
    timeout_sec: int = 120,
) -> int:
    creds = load_credentials_for_account(ROOT_CANDIDATE, pool="deepseek-web", acct=acct, email=email)
    target_email = str(email or creds.get("raw_email") or creds.get("email") or "").strip()
    password = str(creds.get("password") or "").strip()
    is_gmail = target_email.lower().endswith(("@gmail.com", "@googlemail.com"))

    proxies = _resolve_login_proxies(ROOT_CANDIDATE, acct, target_email, explicit_proxy=proxy)
    prof_dir = BOT_DIR / "profiles" / acct

    try:
        from patchright.sync_api import sync_playwright
    except ImportError:
        from playwright.sync_api import sync_playwright

    env, headless, xvfb = launch_xvfb_or_env(acct, headful=headful)
    ctx = None
    lease_cm = (
        gsv.google_session_lease(ROOT_CANDIDATE, target_email, holder=f"oauth:deepseek-web:{acct}", timeout_sec=90.0)
        if (gsv is not None and is_gmail)
        else contextlib.nullcontext({"acquired": False})
    )
    try:
        with lease_cm, sync_playwright() as pw:
            pending_cookies = _seed_google_cookies_for_deepseek(ROOT_CANDIDATE, acct, target_email, prof_dir) if is_gmail else []
            page = None
            active_proxy = proxies[0][0]
            max_px_try = min(len(proxies), 3)
            for idx, (proxy_url, reason) in enumerate(proxies[:max_px_try]):
                active_proxy = proxy_url
                print(f"[{acct}] 选择代理出口: {proxy_url} ({reason})", flush=True)
                _ds_prefs = prof_dir / "Default/Preferences"
                if _ds_prefs.is_file():
                    try:
                        _pd = json.loads(_ds_prefs.read_text(encoding="utf-8", errors="ignore"))
                        if isinstance(_pd, dict):
                            _pd.setdefault("intl", {}).update({"accept_languages": "en-US,en", "selected_languages": "en-US,en"})
                            _ds_prefs.write_text(json.dumps(_pd, ensure_ascii=False), encoding="utf-8")
                    except Exception:
                        pass
                env = {**env, "LANG": "en_US.UTF-8", "LANGUAGE": "en_US:en"}
                try:
                    ctx = build_chrome_context(pw, prof_dir, headless=headless, env=env, proxy_url=proxy_url, locale="en-US", extra_args=["--lang=en-US", "--accept-lang=en-US"])
                except Exception as exc:
                    print(f"[{acct}] Chrome 启动异常 ({_summarize_exc(exc)})", flush=True)
                    if idx + 1 < max_px_try:
                        continue
                    return 1

                if pending_cookies:
                    try:
                        ctx.add_cookies(pending_cookies)
                    except Exception:
                        pass

                for extra_pg in list(ctx.pages)[1:]:
                    try:
                        extra_pg.close()
                    except Exception:
                        pass
                page = ctx.pages[0] if ctx.pages else ctx.new_page()
                if is_gmail and pending_cookies:
                    warm_sealed_gmail_in_context(
                        ROOT_CANDIDATE, ctx, page, target_email, pool="deepseek-web", acct=acct
                    )
                try:
                    page.goto("https://chat.deepseek.com/", wait_until="domcontentloaded", timeout=35000)
                except Exception as exc:
                    print(f"[{acct}] 页面加载超时提示 ({_summarize_exc(exc)})，继续检测状态...", flush=True)

                settled, s_reason = _wait_waf_settle(page, max_wait_sec=18.0)
                if settled and not (is_gmail and _is_cn_domestic_deepseek(page)):
                    break
                if settled and is_gmail and _is_cn_domestic_deepseek(page):
                    print(f"[{acct}] 代理 {proxy_url} 命中 DeepSeek 国内版(+86/微信，无 Google SSO)，尝试切换下一个海外节点...", flush=True)
                    if idx + 1 >= max_px_try:
                        break
                else:
                    print(f"[{acct}] 代理 {proxy_url} DeepSeek 页面未就绪 ({s_reason})", flush=True)
                if idx + 1 < max_px_try:
                    try:
                        ctx.close()
                    except Exception:
                        pass
                    ctx = None
                    continue

            if ctx is None or page is None:
                print(f"[{acct}] 启动 DeepSeek 登录浏览器失败 (proxy={active_proxy})", flush=True)
                return 1

            ready_pg = _any_page_ready(ctx)
            if ready_pg is not None:
                print(f"[{acct}] DeepSeek Web already logged in.", flush=True)
                _mark_ok(acct, target_email, ctx=ctx)
                return 0

            started_ts = time.time()
            google_state: dict[str, Any] = {"sent_ts": started_ts}

            def _handoff_and_wait(reason_msg: str, fail_rc: int = 1, *, had_ds_sso_challenge: bool = False) -> int:
                if not wait_manual:
                    return fail_rc
                # Never click/fill the background DeepSeek email box when Gmail SSO or a challenge modal is active,
                # as clicking behind the backdrop dismisses hCaptcha and locks activeElement on <input>!
                if target_email and not is_gmail and not had_ds_sso_challenge and not _detect_challenge(page) and not _has_pending_hcaptcha(page):
                    try:
                        em_inp = visible_locator(page, 'input[placeholder*="邮箱"], input[placeholder*="mail" i], input[type="email"]', 800)
                        if em_inp is not None and not (em_inp.input_value() or "").strip():
                            em_inp.fill(target_email)
                    except Exception:
                        pass
                disp_d = str(env.get("DISPLAY") or ":0").strip() or ":0"
                tgt_d = str(os.environ.get("AIGROUPCHAT_HANDOFF_TARGET") or ("recovery" if disp_d == ":98" else "display0"))
                last_rs = ""

                eff_wait_ds = (7200 if int(timeout_sec or 0) <= 0 else max(180, int(timeout_sec)))

                def _emit_ds(rs: str) -> None:
                    nonlocal last_rs
                    rs_d = (rs or "请完成 DeepSeek 人机滑块/登录验证").replace("\n", " ")[:120]
                    if rs_d != last_rs:
                        last_rs = rs_d
                        print(f"[{acct}] [HANDOFF_REQUIRED] target={tgt_d} display={disp_d} reason={rs_d}", flush=True)
                        wait_lbl = "不会提前关闭，直到登录成功或您关闭窗口" if int(timeout_sec or 0) <= 0 else f"等待 {eff_wait_ds}s 内完成"
                        print(
                            f"[{acct}] waiting_manual_login: 自动化已停在最后一步 ({rs_d})，{wait_lbl}，通过后将自动续接...",
                            flush=True,
                        )

                _emit_ds(reason_msg)
                deadline_m = time.time() + eff_wait_ds
                last_resume_fp = ""
                last_resume_ts = 0.0
                retried_ds_pw = False
                retried_ds_sso = False
                while time.time() < deadline_m:
                    if poll_handoff_cmd_file is not None:
                        _d_pages = [p for p in ctx.pages if not p.is_closed()] if ctx else []
                        c_res = poll_handoff_cmd_file(
                            _d_pages[-1] if _d_pages else page,
                            creds,
                            google_state,
                            target_ready_fn=lambda _p: _any_page_ready(ctx) is not None,
                        )
                        if c_res and c_res.get("completed") and _any_page_ready(ctx) is not None:
                            _mark_ok(acct, target_email, ctx=ctx)
                            print(f"[{acct}] DeepSeek 完成确认并校验成功。", flush=True)
                            return 0
                    rpg = _any_page_ready(ctx)
                    if rpg is not None:
                        _mark_ok(acct, target_email, ctx=ctx)
                        print(f"[{acct}] DeepSeek 桌面交互登录校验成功。", flush=True)
                        return 0
                    try:
                        open_pgs = [p for p in ctx.pages if not p.is_closed()]
                    except Exception:
                        open_pgs = []
                    if not open_pgs:
                        break
                    g_pg = next((p for p in open_pgs if "accounts.google.com" in str(getattr(p, "url", "") or "").lower()), None)
                    if g_pg is not None and has_automatable_google_step(g_pg, creds, google_state):
                        g_u = str(getattr(g_pg, "url", "") or "").split("?", 1)[0]
                        fp = f"{g_u}|{google_state.get('pwd_attempts',0)}|{google_state.get('totp_attempts',0)}"
                        if fp != last_resume_fp or (time.time() - last_resume_ts) > 3.0:
                            last_resume_fp = fp
                            last_resume_ts = time.time()
                            print(f"[{acct}] [HANDOFF_RESUMED] 检测到人机验证已通过，正在自动续接填写密码/2FA...", flush=True)
                            ok_r, _rc_r, det_r = step_google_oauth(
                                g_pg,
                                acct,
                                creds,
                                root=ROOT_CANDIDATE,
                                timeout_sec=min(45, max(20, int(deadline_m - time.time()))),
                                is_target_ready=_is_deepseek_ready,
                                started_ts=started_ts,
                                pause_on_challenge=True,
                                state=google_state,
                            )
                            if ok_r or _any_page_ready(ctx) is not None:
                                _mark_ok(acct, target_email, ctx=ctx)
                                print(f"[{acct}] DeepSeek Google SSO 自动续接校验成功。", flush=True)
                                return 0
                            _emit_ds(f"Google 验证停在 {det_r}，请完成当前操作后自动续接")
                    elif g_pg is None and is_gmail and had_ds_sso_challenge and not retried_ds_sso and not _detect_challenge(open_pgs[-1]) and not _has_pending_hcaptcha(open_pgs[-1]):
                        cur_pg = open_pgs[-1]
                        cur_u = str(getattr(cur_pg, "url", "") or "").lower()
                        if "chat.deepseek.com" in cur_u:
                            try:
                                active_tag = str(cur_pg.evaluate("() => (document.activeElement && document.activeElement.tagName) || ''") or "").upper()
                            except Exception:
                                active_tag = ""
                            if active_tag not in ("INPUT", "TEXTAREA"):
                                cur_pg.wait_for_timeout(2800)
                                rpg_chk = _any_page_ready(ctx)
                                if rpg_chk is not None:
                                    _mark_ok(acct, target_email, ctx=ctx)
                                    return 0
                                if (
                                    not any("accounts.google.com" in str(getattr(p, "url", "") or "").lower() for p in ctx.pages if not p.is_closed())
                                    and not _detect_challenge(cur_pg)
                                    and not _has_pending_hcaptcha(cur_pg)
                                ):
                                    gbtn_chk = visible_locator(cur_pg, 'button:has-text("Google"), div[role="button"]:has-text("Google"), .ds-sign-in-form__social-link:has-text("Google"), button:has-text("使用 Google")', 300)
                                    if gbtn_chk is not None:
                                        retried_ds_sso = True
                                        print(f"[{acct}] [HANDOFF_RESUMED] 检测到 DeepSeek 人机验证已通过，正在自动续接 Google 登录...", flush=True)
                                        ok_s2, rc_s2, det_s2, _ = _try_google_sso_flow(
                                            ctx,
                                            cur_pg,
                                            acct,
                                            creds,
                                            timeout_sec=min(45, max(20, int(deadline_m - time.time()))),
                                            started_ts=started_ts,
                                            pause_on_challenge=True,
                                        )
                                        if ok_s2 or _any_page_ready(ctx) is not None:
                                            _mark_ok(acct, target_email, ctx=ctx)
                                            return 0
                                        if rc_s2 == 4:
                                            _emit_ds(det_s2)
                    elif not had_ds_sso_challenge and not is_gmail and not retried_ds_pw and password and g_pg is None and not _detect_challenge(open_pgs[-1]) and not _has_pending_hcaptcha(open_pgs[-1]):
                        if visible_locator(open_pgs[-1], 'input[type="password"]', 150) is not None:
                            retried_ds_pw = True
                            print(f"[{acct}] [HANDOFF_RESUMED] 检测到验证已通过，正在自动提交密码...", flush=True)
                            ok_p, p_st = _try_password_login(open_pgs[-1], acct, target_email, password)
                            if ok_p or _any_page_ready(ctx) is not None:
                                _mark_ok(acct, target_email, ctx=ctx)
                                return 0
                            if p_st.startswith("challenge:"):
                                _emit_ds(f"请完成 {p_st.split(':',1)[1]} 验证")
                    try:
                        open_pgs[-1].wait_for_timeout(700)
                    except Exception:
                        time.sleep(0.7)
                print(f"[{acct}] waiting_manual_login: DeepSeek 桌面交互登录等待超时 ({timeout_sec}s)", flush=True)
                return fail_rc

            if not target_email:
                print(f"[{acct}] missing_password: 缺少邮箱凭据，需切「桌面交互」模式完成登录: ./login.sh {acct}", flush=True)
                return _handoff_and_wait("缺少邮箱凭据，请在下方手动输入账号登录", 1)

            sso_challenge_msg = ""
            pw_status = ""

            # 1. For Gmail accounts, try Google SSO when Overseas Google button is visible
            if is_gmail:
                ok_sso, rc_sso, detail_sso, _ = _try_google_sso_flow(
                    ctx,
                    page,
                    acct,
                    creds,
                    timeout_sec=(90 if int(timeout_sec or 0) <= 0 else min(timeout_sec, 90)),
                    started_ts=started_ts,
                    pause_on_challenge=True,
                )
                if ok_sso:
                    _mark_ok(acct, target_email, ctx=ctx)
                    print(f"[{acct}] DeepSeek Google SSO verified OK.", flush=True)
                    return 0
                if rc_sso == 2:
                    return _handoff_and_wait("需要 Google 手机/扫码确认", 2)
                if rc_sso == 4:
                    sso_challenge_msg = detail_sso
                    print(f"[{acct}] {detail_sso}", flush=True)
                    if wait_manual:
                        return _handoff_and_wait(sso_challenge_msg, 4, had_ds_sso_challenge=True)
                elif detail_sso == "missing_password":
                    print(
                        f"[{acct}] missing_password: Google 账号 ({target_email}) 缺少密码且无已存 Google 登录态，请切「桌面交互」或「本机 Chrome」完成登录: ./login.sh {acct}",
                        flush=True,
                    )
                    if wait_manual:
                        return _handoff_and_wait("缺少 Google 密码，请在下方画面输入密码或登录 DeepSeek", 1)
                    return 1
                elif detail_sso != "no_google_button":
                    print(f"[{acct}] Google SSO 提示 ({detail_sso})，检查直连邮箱登录...", flush=True)

                if "chat.deepseek.com" not in str(page.url or "").lower():
                    try:
                        page.goto("https://chat.deepseek.com/sign_in", wait_until="domcontentloaded", timeout=25000)
                        _wait_waf_settle(page, max_wait_sec=10.0)
                    except Exception:
                        pass

            # 2. Password login (when password exists in cred_lookup and not already paused on Google SSO challenge)
            if password and not sso_challenge_msg:
                ok_pw, pw_status = _try_password_login(page, acct, target_email, password)
                if ok_pw:
                    _mark_ok(acct, target_email, ctx=ctx)
                    print(f"[{acct}] DeepSeek password login verified OK.", flush=True)
                    return 0
                if pw_status.startswith("challenge:"):
                    shot = _save_challenge_shot(page, acct)
                    chal_name = pw_status.split(":", 1)[1]
                    print(
                        f"[{acct}] needs_human_verification: 遇到 {chal_name} 验证，请切「桌面交互」或「本机 Chrome」完成: ./login.sh {acct}"
                        + (f" (screenshot={shot})" if shot else ""),
                        flush=True,
                    )
                    return _handoff_and_wait(f"请完成 {chal_name} 验证（拖滑块/点人机验证）", 4)

            if sso_challenge_msg:
                return _handoff_and_wait(sso_challenge_msg, 4, had_ds_sso_challenge=True)

            # 3. Safe Email-OTP check ONLY if DeepSeek presents an Email OTP form (NOT +86 Phone SMS)
            otp_tab = visible_locator(
                page,
                'div[role="button"].ds-button:has-text("验证码登录"), .ds-button:has-text("验证码登录"), div[role="button"]:has-text("Code login"), div[role="button"]:has-text("Email code")',
                1500,
            )
            if otp_tab is not None:
                try:
                    otp_tab.click()
                    page.wait_for_timeout(800)
                except Exception:
                    pass

            if _has_email_otp_ui(page):
                em_inp = visible_locator(page, 'input[placeholder*="邮箱"], input[placeholder*="mail" i], input[type="email"]', 1500)
                if em_inp is not None:
                    em_inp.fill(target_email)
                _accept_agreements(page)
                deadline = time.time() + (75 if int(timeout_sec or 0) <= 0 else max(30, min(timeout_sec - 20, 75)))
                sent_ts = started_ts
                otp_sent = False
                otp_filled = False
                while time.time() < deadline:
                    rpg = _any_page_ready(ctx)
                    if rpg is not None:
                        _mark_ok(acct, target_email, ctx=ctx)
                        print(f"[{acct}] DeepSeek Web login verified OK.", flush=True)
                        return 0
                    if solve_shumei_captcha_on_page is not None and solve_shumei_captcha_on_page(page, max_attempts=3):
                        page.wait_for_timeout(1500)
                        continue
                    chal = _detect_challenge(page)
                    if chal:
                        shot = _save_challenge_shot(page, acct)
                        print(
                            f"[{acct}] needs_human_verification: 遇到 {chal}，请切「桌面交互」完成: ./login.sh {acct}"
                            + (f" (screenshot={shot})" if shot else ""),
                            flush=True,
                        )
                        return _handoff_and_wait(f"请完成 {chal} 人机验证", 4)
                    code_inp = visible_locator(page, 'input[placeholder*="code" i], input[placeholder*="验证码"]', 600)
                    if code_inp is not None:
                        if not otp_sent:
                            send_btn = visible_locator(
                                page,
                                'div[role="button"]:has-text("发送验证码"), div[role="button"]:has-text("Send code"), button:has-text("Send code"), button:has-text("发送验证码"), span:has-text("发送验证码"), span:has-text("Send code")',
                                800,
                            )
                            if send_btn is not None:
                                sent_ts = time.time()
                                send_btn.click()
                                otp_sent = True
                                page.wait_for_timeout(1500)
                                if solve_shumei_captcha_on_page is not None:
                                    solve_shumei_captcha_on_page(page, max_attempts=3)
                        if otp_sent and not otp_filled:
                            code = fetch_email_otp(ROOT_CANDIDATE, target_email, since_ts=sent_ts, timeout_sec=45, keyword="DeepSeek")
                            if code:
                                print(f"[{acct}] Filling DeepSeek email OTP...", flush=True)
                                code_inp.fill(code)
                                otp_filled = True
                                _accept_agreements(page)
                                sub_btn = visible_locator(
                                    page,
                                    '.ds-sign-in-form__login-button, div[role="button"].ds-button--primary:has-text("登录"), div[role="button"]:has-text("Log in"), button:has-text("Log in"), button:has-text("登录"), div[role="button"]:has-text("Verify")',
                                    1200,
                                )
                                if sub_btn is not None:
                                    sub_btn.click()
                    page.wait_for_timeout(1500)

            if pw_status == "wrong_password":
                print(
                    f"[{acct}] wrong_password: {target_email} 账号或密码不匹配 (DeepSeek 独立密码未录入，请使用「桌面交互」或「本机 Chrome」Google 登录后自动保存)",
                    flush=True,
                )
                return _handoff_and_wait("密码错误，请在下方输入正确密码完成登录", 1)
            if not password:
                print(
                    f"[{acct}] missing_password: 账号 {target_email} 缺少可用密码/免密邮件入口，请切「桌面交互」或「本机 Chrome」登录: ./login.sh {acct}",
                    flush=True,
                )
                return _handoff_and_wait("缺少登录密码，请在下方完成登录/滑块验证", 1)

            print(f"[{acct}] DeepSeek 登录未完成，请切「桌面交互」完成验证: ./login.sh {acct}", flush=True)
            return _handoff_and_wait("请完成 DeepSeek 登录/滑块验证", 1)
    finally:
        if ctx is not None:
            if gsv is not None:
                try:
                    gsv.wean_third_party_profile_google_cookies(
                        ROOT_CANDIDATE, "deepseek-web", prof_dir, email=target_email, ctx=ctx, source="oauth_exit_wean:deepseek-web"
                    )
                except Exception:
                    pass
            try:
                ctx.close()
            except Exception:
                pass
        if gsv is not None and prof_dir.is_dir():
            try:
                gsv.wean_third_party_profile_google_cookies(
                    ROOT_CANDIDATE, "deepseek-web", prof_dir, email=target_email, ctx=None, source="oauth_disk_wean:deepseek-web"
                )
            except Exception:
                pass
        stop_xvfb(xvfb)


def main() -> int:
    ap = argparse.ArgumentParser(description="Automated deepseek-web login")
    ap.add_argument("--acct", required=True)
    ap.add_argument("--email", default="")
    ap.add_argument("--proxy", default="")
    ap.add_argument("--headful", action="store_true")
    ap.add_argument("--wait-manual", action="store_true")
    ap.add_argument("--timeout", type=int, default=120)
    args = ap.parse_args()
    return auto_login(
        args.acct,
        args.email,
        headful=args.headful,
        wait_manual=args.wait_manual,
        proxy=args.proxy,
        timeout_sec=args.timeout,
    )


if __name__ == "__main__":
    raise SystemExit(main())
