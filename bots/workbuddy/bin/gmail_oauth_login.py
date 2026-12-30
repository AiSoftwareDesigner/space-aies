#!/usr/bin/env python3
"""WorkBuddy AI Pool isolated Google SSO / Master Vault OAuth login helper.

Drives WorkBuddy `/v2/plugin/auth/state?platform=workbuddy-ai` in isolated Chrome
seeded with Master Vault Google v10_bundle + pinned Clash proxy, auto-fills Email ->
Password -> 2FA (TOTP), pauses in :98 RemoteDesktopViewer via [HANDOFF_REQUIRED] on
challenges without premature close when `--wait-manual --timeout 0`, saves
`workbuddy-desktop-ai.info`, syncs ~/.ai-account-vault, and reloads :8046.
"""
from __future__ import annotations

import argparse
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
BOT_DIR = SCRIPT_DIR.parent
ROOT_DIR = BOT_DIR.parent.parent
SHARED_DIR = ROOT_DIR / "bots/shared"
for p in (str(SCRIPT_DIR), str(BOT_DIR), str(SHARED_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from cred_lookup import load_credentials_for_account  # noqa: E402
from google_web_sso import (  # noqa: E402
    build_chrome_context,
    effective_manual_wait_sec,
    ensure_google_sso_seeded_into_profile,
    focus_display_chrome_window,
    launch_xvfb_or_env,
    poll_handoff_cmd_file,
    resolve_proxy_for_pool_account,
    run_google_oauth_with_handoff,
    step_google_oauth,
    stop_xvfb,
    warm_sealed_gmail_in_context,
)

try:
    import google_sso_vault as gsv  # type: ignore
except Exception:
    gsv = None

API = "https://www.workbuddy.ai"
UA = "WorkBuddy/1.0"
HDRS = {
    "User-Agent": UA,
    "Accept": "application/json",
    "X-No-Enterprise": "true",
    "X-No-Tenant": "true",
    "X-No-Quota": "true",
    "X-No-RateLimit": "true",
}


def _http_json(
    url: str,
    headers: dict[str, str],
    timeout: float = 20.0,
    *,
    method: str = "GET",
    body: dict[str, Any] | None = None,
    proxy_mode: str = "default",
    proxy_url: str = "",
) -> tuple[int, Any]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    hdrs = dict(headers)
    if data is not None and "Content-Type" not in hdrs:
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
    try:
        if proxy_mode == "direct":
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            ctx_mgr = opener.open(req, timeout=timeout)
        elif proxy_mode == "explicit" and proxy_url:
            opener = urllib.request.build_opener(
                urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url})
            )
            ctx_mgr = opener.open(req, timeout=timeout)
        else:
            ctx_mgr = urllib.request.urlopen(req, timeout=timeout)
        with ctx_mgr as r:
            raw = r.read().decode("utf-8", errors="replace")
            return int(r.status), json.loads(raw)
    except urllib.error.HTTPError as he:
        try:
            err_body = json.loads(he.read().decode("utf-8", errors="replace"))
        except Exception:
            err_body = {}
        return int(he.code), err_body
    except Exception as exc:
        return 0, {"_error": f"{type(exc).__name__}: {exc}"}


def _fetch_auth_state(proxy_url: str = "") -> dict[str, Any]:
    routes: list[tuple[str, str]] = [
        ("https://www.workbuddy.ai", "direct"),
        ("https://www.codebuddy.ai", "direct"),
    ]
    if proxy_url:
        routes.append(("https://www.workbuddy.ai", "explicit"))
    routes.extend([
        ("https://www.workbuddy.ai", "default"),
        ("https://www.codebuddy.ai", "default"),
    ])
    last_err = "unknown"
    for round_idx in range(2):
        for base_api, p_mode in routes:
            code, j = _http_json(
                f"{base_api}/v2/plugin/auth/state?platform=workbuddy-ai",
                HDRS,
                timeout=15.0,
                method="POST",
                body={},
                proxy_mode=p_mode,
                proxy_url=proxy_url,
            )
            if code == 200 and isinstance(j, dict) and isinstance(j.get("data"), dict):
                return j["data"]
            err_detail = j.get("_error") if isinstance(j, dict) else ""
            last_err = f"{base_api} ({p_mode}): HTTP {code}" + (f" {err_detail}" if err_detail else "")
        if round_idx == 0:
            time.sleep(0.5)
    raise RuntimeError(f"workbuddy auth/state failed after retries: {last_err}")


def _poll_wb_token(state_tok: str, proxy_url: str = "") -> dict[str, Any] | None:
    modes: list[str] = ["direct"]
    if proxy_url:
        modes.append("explicit")
    modes.append("default")
    for p_mode in modes:
        code, j = _http_json(
            f"{API}/v2/plugin/auth/token?state={state_tok}",
            HDRS,
            timeout=10.0,
            proxy_mode=p_mode,
            proxy_url=proxy_url,
        )
        if code == 200 and isinstance(j, dict):
            data = j.get("data")
            if isinstance(data, dict) and data.get("accessToken"):
                auth = dict(data)
                now = int(time.time() * 1000)
                if not auth.get("expiresAt") and auth.get("expiresIn"):
                    auth["expiresAt"] = now + int(auth["expiresIn"]) * 1000
                if not auth.get("refreshExpiresAt") and auth.get("refreshExpiresIn"):
                    auth["refreshExpiresAt"] = now + int(auth["refreshExpiresIn"]) * 1000
                auth["lastRefreshTime"] = now
                return auth
            return None
        if code != 0:
            return None
    return None


def _authed_get(auth: dict[str, Any], path: str) -> Any:
    hdrs = {"User-Agent": UA, "Accept": "application/json", "Authorization": f"Bearer {auth['accessToken']}"}
    if auth.get("domain"):
        hdrs["X-Domain"] = str(auth["domain"])
    code, j = _http_json(f"{API}{path}", hdrs, timeout=20.0)
    if code == 200 and isinstance(j, dict):
        return j.get("data")
    return None


def _atomic_write_json(path: Path, doc: Any) -> None:
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def _save_workbuddy_auth(slot: str, email: str, auth: dict[str, Any], *, proxy_url: str = "") -> None:
    account = _authed_get(auth, "/v2/plugin/account") or {}
    accounts_raw = _authed_get(auth, "/v2/plugin/accounts")
    accounts = (accounts_raw.get("accounts") if isinstance(accounts_raw, dict) else None) or ([account] if account else [])
    if isinstance(account, dict):
        account["lastLogin"] = True
        if email and not account.get("nickname"):
            account["nickname"] = email
    artifact = {
        "account": account,
        "auth": auth,
        "accounts": accounts,
        "allAccounts": accounts,
    }
    home_dir = BOT_DIR / "homes" / slot
    for rel in (
        "auth/workbuddy-desktop-ai.info",
        ".local/share/CodeBuddyExtension/Data/Public/auth/workbuddy-desktop-ai.info",
    ):
        _atomic_write_json(home_dir / rel, artifact)

    vdir_env = os.environ.get("AI_VAULT_DIR")
    vdir = Path(vdir_env) if vdir_env else (Path.home() / ".ai-account-vault")
    slug = re.sub(r"[^a-z0-9]", "", (email.split("@", 1)[0] if "@" in email else slot).lower()) or slot
    acct_vdir = vdir / "accounts" / slug
    if vdir.is_dir() or acct_vdir.parent.is_dir():
        _atomic_write_json(acct_vdir / "home/auth/workbuddy-desktop-ai.info", artifact)
        idf_p = acct_vdir / "identity.json"
        ident = json.loads(idf_p.read_text(encoding="utf-8")) if idf_p.is_file() else {}
        if not isinstance(ident, dict):
            ident = {}
        ident.setdefault("slug", slug)
        if email:
            ident["email"] = email
        ident["wb_slot"] = slot
        ident["enabled"] = True
        ident["desktop_exclusive"] = False
        if proxy_url and ":" in proxy_url:
            try:
                ident["proxy_port"] = int(proxy_url.rsplit(":", 1)[-1])
            except Exception:
                pass
        _atomic_write_json(idf_p, ident)

    cfg_p = BOT_DIR / "config.json"
    cfg = json.loads(cfg_p.read_text(encoding="utf-8")) if cfg_p.is_file() else {"accounts": []}
    accts = cfg.setdefault("accounts", [])
    row = next((a for a in accts if isinstance(a, dict) and a.get("name") == slot), None)
    if row is None:
        row = {"name": slot, "enabled": True}
        accts.append(row)
    row["enabled"] = True
    if email:
        row["email"] = email
        row["gmail_id"] = email.split("@", 1)[0]
    row["slug"] = slug
    row["desktop_exclusive"] = False
    _atomic_write_json(cfg_p, cfg)

    st_p = BOT_DIR / "state/accounts-status.json"
    st_doc = json.loads(st_p.read_text(encoding="utf-8")) if st_p.is_file() else {"accounts": {}}
    st_doc.setdefault("accounts", {})[slot] = {
        "state": "ok",
        "detail": f"Gmail Google OAuth ok ({(account or {}).get('nickname') or email or slot})",
        "updated": int(time.time()),
    }
    st_doc["updated_at"] = int(time.time())
    _atomic_write_json(st_p, st_doc)

    try:
        gw_cfg_p = Path.home() / ".wb-gateway/config.json"
        gw_cfg = json.loads(gw_cfg_p.read_text(encoding="utf-8")) if gw_cfg_p.is_file() else {}
        port = int(gw_cfg.get("port") or 8046)
        api_key = str(gw_cfg.get("api_key") or "")
        hdrs_gw = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        _http_json(f"http://127.0.0.1:{port}/status", hdrs_gw, timeout=2.5)
    except Exception:
        pass


def _wb_overlay_visible(page: Any) -> bool:
    try:
        ov = page.locator("div.absolute.inset-0.z-1:visible")
        return ov.count() > 0
    except Exception:
        return False


def _click_wb_google_sso(page: Any) -> bool:
    if _wb_overlay_visible(page):
        return False
    for fr in [page, *list(getattr(page, "frames", []) or [])]:
        try:
            body_txt = (fr.inner_text("body") or "")[:800]
            if "账号访问受限" in body_txt or "安全策略限制" in body_txt:
                return False
        except Exception:
            body_txt = ""
        # Switch to Log in tab when present so we click the active login policy/social section
        try:
            tab = fr.locator("div.login-tab[data-tab='email']:visible").first
            if tab.count() > 0:
                tab.click(timeout=1500)
                time.sleep(0.2)
        except Exception:
            pass
        # Check EVERY visible policy checkbox (Service Agreement + Privacy Policy), never only .first
        try:
            fr.evaluate("""() => {
                for (const el of document.querySelectorAll('input[type="checkbox"]')) {
                    if (el.id && el.id.includes('agree-policy') && !el.checked) {
                        const lbl = el.closest('label') || document.querySelector('label[for="' + el.id + '"]');
                        if (lbl && lbl.offsetParent !== null) { lbl.click(); }
                    }
                }
                for (const lbl of document.querySelectorAll('label.custom-checkbox')) {
                    if (lbl.offsetParent === null) continue;
                    const txt = (lbl.innerText || '').toLowerCase();
                    if (txt.includes('remember') || txt.includes('记住')) continue;
                    const cb = lbl.querySelector('input[type="checkbox"]');
                    if (cb && !cb.checked) lbl.click();
                }
            }""")
            time.sleep(0.2)
        except Exception:
            pass
        # Dismiss any "Service Agreement and Privacy Terms" confirm modal if already open
        for csel in (
            "button:has-text('Confirm'):visible",
            "button:has-text('确认'):visible",
            "button:has-text('同意'):visible",
            "button:has-text('Agree'):visible",
            "a:has-text('Confirm'):visible",
        ):
            try:
                cloc = fr.locator(csel).first
                if cloc.count() > 0:
                    cloc.click(no_wait_after=True, timeout=2000)
                    time.sleep(0.4)
                    return True
            except Exception:
                pass
        for gsel in (
            "#social-google:visible",
            "a[href*='google']:visible",
            "button:has-text('Google'):visible",
            "[data-provider='google']:visible",
        ):
            try:
                gloc = fr.locator(gsel).first
                if gloc.count() > 0:
                    gloc.click(no_wait_after=True, timeout=4000)
                    time.sleep(0.6)
                    # If clicking opened the agreement confirm modal instead of redirecting, confirm it immediately
                    for csel in (
                        "button:has-text('Confirm'):visible",
                        "button:has-text('确认'):visible",
                        "button:has-text('同意'):visible",
                        "button:has-text('Agree'):visible",
                    ):
                        try:
                            cloc = fr.locator(csel).first
                            if cloc.count() > 0:
                                cloc.click(no_wait_after=True, timeout=2000)
                                break
                        except Exception:
                            pass
                    return True
            except Exception:
                pass
    return False


def main() -> int:
    ap = argparse.ArgumentParser(description="WorkBuddy Gmail Google OAuth helper")
    ap.add_argument("--acct", required=True)
    ap.add_argument("--email", default="")
    ap.add_argument("--proxy", default="")
    ap.add_argument("--headful", action="store_true")
    ap.add_argument("--wait-manual", action="store_true")
    ap.add_argument("--timeout", type=int, default=120)
    args = ap.parse_args()

    acct = str(args.acct).strip()
    creds = load_credentials_for_account(ROOT_DIR, pool="workbuddy", acct=acct, email=args.email)
    target_email = str(args.email or creds.get("raw_email") or creds.get("email") or "").strip()
    proxy_url = str(args.proxy or resolve_proxy_for_pool_account(ROOT_DIR, "workbuddy", acct, email_hint=target_email) or "").strip()

    state_obj = _fetch_auth_state(proxy_url=proxy_url)
    state_tok = str(state_obj.get("state") or "")
    auth_url = str(state_obj.get("authUrl") or "")
    if not state_tok or not auth_url:
        print(f"[{acct}] Missing state/authUrl from WorkBuddy API", flush=True)
        return 1

    prof_dir = BOT_DIR / "profiles" / acct
    prof_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    if target_email:
        (BOT_DIR / "profiles" / f"{acct}.email").write_text(target_email + "\n", encoding="utf-8")

    try:
        from patchright.sync_api import sync_playwright
    except ImportError:
        from playwright.sync_api import sync_playwright

    env, headless, xvfb = launch_xvfb_or_env(acct, headful=args.headful)
    ctx = None
    token_cache: dict[str, Any] = {"auth": None, "last_poll": 0.0}

    def _is_wb_ready(_p: Any = None) -> bool:
        if token_cache["auth"]:
            return True
        now = time.time()
        if now - token_cache["last_poll"] < 1.8:
            return False
        token_cache["last_poll"] = now
        tok = _poll_wb_token(state_tok, proxy_url=proxy_url)
        if tok:
            token_cache["auth"] = tok
            return True
        return False

    lease_cm = (
        gsv.google_session_lease(ROOT_DIR, target_email, holder=f"oauth:workbuddy:{acct}", timeout_sec=90.0)
        if (gsv is not None and "@" in target_email)
        else contextlib.nullcontext({"acquired": False})
    )
    try:
        with lease_cm:
            seeded, vault_ck = ensure_google_sso_seeded_into_profile(
                ROOT_DIR,
                "workbuddy",
                acct,
                target_email,
                prof_dir,
                proxy_url=proxy_url,
            )
            print(f"[{acct}] WorkBuddy Google OAuth start email={target_email or '-'} seeded={seeded} proxy={proxy_url or 'direct'}", flush=True)
            with sync_playwright() as pw:
                ctx = build_chrome_context(pw, prof_dir, headless=headless, env=env, proxy_url=proxy_url, locale="en-US")
                if vault_ck:
                    try:
                        ctx.add_cookies(vault_ck)
                    except Exception:
                        pass
                page = ctx.pages[0] if ctx.pages else ctx.new_page()
                if vault_ck and "@" in target_email:
                    warm_sealed_gmail_in_context(
                        ROOT_DIR, ctx, page, target_email, pool="workbuddy", acct=acct
                    )
                try:
                    page.goto(auth_url, wait_until="domcontentloaded", timeout=35000)
                except Exception as exc:
                    print(f"[{acct}] WorkBuddy nav notice: {type(exc).__name__}", flush=True)

                eff_wait = effective_manual_wait_sec(args.timeout, 180) if args.wait_manual else max(75, int(args.timeout or 150))
                deadline = time.time() + eff_wait
                last_sso_try = 0.0
                sso_attempts = 0
                g_state: dict[str, Any] = {"sent_ts": time.time()}
                announced_wait = False
                disp_v = str(env.get("DISPLAY") or os.environ.get("DISPLAY") or ":0").strip() or ":0"
                tgt_v = str(os.environ.get("AIGROUPCHAT_HANDOFF_TARGET") or ("recovery" if disp_v == ":98" else "display0"))
                if not headless and disp_v:
                    focus_display_chrome_window(disp_v, profile_dir=prof_dir, pid=os.getpid(), wait_sec=1.5)

                while time.time() < deadline:
                    if _is_wb_ready(page):
                        break
                    try:
                        open_pgs = [p for p in ctx.pages if not p.is_closed()]
                    except Exception:
                        break
                    if not open_pgs:
                        break
                    cur_p = open_pgs[-1]
                    cur_u = str(getattr(cur_p, "url", "") or "").lower()

                    poll_handoff_cmd_file(cur_p, creds, g_state, target_ready_fn=_is_wb_ready)

                    if ("workbuddy.ai/login" in cur_u or "codebuddy.ai/login" in cur_u) and (time.time() - last_sso_try) >= 4.0 and sso_attempts < 8:
                        if _click_wb_google_sso(cur_p):
                            last_sso_try = time.time()
                            sso_attempts += 1
                            print(f"[{acct}] Clicked WorkBuddy Google login (attempt {sso_attempts})...", flush=True)
                            cur_p.wait_for_timeout(1500)
                            continue

                    if "accounts.google.com" in cur_u:
                        if args.wait_manual:
                            ok_g, rc_g, det_g = run_google_oauth_with_handoff(
                                cur_p,
                                acct,
                                creds,
                                root=ROOT_DIR,
                                timeout_sec=args.timeout if int(args.timeout or 0) <= 0 else max(60, int(deadline - time.time())),
                                wait_manual=True,
                                is_target_ready=_is_wb_ready,
                                started_ts=g_state["sent_ts"],
                                disp=disp_v,
                            )
                            if ok_g or _is_wb_ready():
                                break
                            print(f"[{acct}] Google OAuth stopped: {det_g}", flush=True)
                            return rc_g or 1
                        else:
                            ok_g, rc_g, det_g = step_google_oauth(
                                cur_p,
                                acct,
                                creds,
                                root=ROOT_DIR,
                                timeout_sec=min(60, max(25, int(deadline - time.time()))),
                                is_target_ready=_is_wb_ready,
                                started_ts=g_state["sent_ts"],
                                pause_on_challenge=True,
                                state=g_state,
                            )
                            if ok_g or _is_wb_ready():
                                break
                            time.sleep(0.8)
                            if _is_wb_ready():
                                break
                            print(f"[{acct}] needs_human_verification: WorkBuddy Google OAuth paused ({det_g})", flush=True)
                            return rc_g or 1

                    if "first-broker-login" in cur_u or "/login/select" in cur_u or "/login/oneid" in cur_u:
                        for btxt in ("Authorize", "继续", "Continue", "确认", "Allow", "允许", "进入", "Continuar", "Permitir", "Autorizar", "Confirm", "Confirmar"):
                            try:
                                loc = cur_p.get_by_text(btxt, exact=False).first
                                if loc.count() > 0 and loc.is_visible():
                                    loc.click(timeout=2000)
                                    time.sleep(1.5)
                                    break
                            except Exception:
                                pass

                    if args.wait_manual and not announced_wait and (time.time() - g_state["sent_ts"]) > 12:
                        announced_wait = True
                        focus_display_chrome_window(disp_v, profile_dir=prof_dir, pid=os.getpid())
                        print(f"[{acct}] [HANDOFF_REQUIRED] target={tgt_v} display={disp_v} reason=请点击或确认 WorkBuddy Google 授权，完成后自动写入网关", flush=True)

                    time.sleep(0.8)

                tok_final = token_cache["auth"] or _poll_wb_token(state_tok)
                if not tok_final:
                    print(f"[{acct}] needs_human_verification: WorkBuddy token not obtained before exit", flush=True)
                    return 1
                _save_workbuddy_auth(acct, target_email, tok_final, proxy_url=proxy_url)
                if gsv is not None:
                    try:
                        gsv.wean_third_party_profile_google_cookies(
                            ROOT_DIR, "workbuddy", prof_dir, email=target_email, ctx=ctx, source="oauth_wean:workbuddy"
                        )
                    except Exception:
                        pass
                print(f"[{acct}] WorkBuddy Gmail Google OAuth login & :8046 sync OK.", flush=True)
                return 0
    finally:
        if ctx is not None:
            if gsv is not None:
                try:
                    gsv.wean_third_party_profile_google_cookies(
                        ROOT_DIR, "workbuddy", prof_dir, email=target_email, ctx=ctx, source="oauth_exit_wean:workbuddy"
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
                    ROOT_DIR, "workbuddy", prof_dir, email=target_email, ctx=None, source="oauth_disk_wean:workbuddy"
                )
            except Exception:
                pass
        stop_xvfb(xvfb)


if __name__ == "__main__":
    raise SystemExit(main())
