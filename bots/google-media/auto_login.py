#!/usr/bin/env python3
"""Headless / headful auto_login wrapper for google-media (Colab + Flow + Kaggle, independently or combined) using Google SSO Vault & Playwright."""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
DIR = Path(__file__).resolve().parent
SHARED_DIR = ROOT / "bots" / "shared"
UI_DIR = ROOT / "ui"
for p in (str(DIR), str(SHARED_DIR), str(UI_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import email_directory as ed  # noqa: E402
import google_sso_vault as gsv  # noqa: E402
import google_web_sso as gwsso  # noqa: E402

try:
    import desktop_login_flow as dlf  # noqa: E402
except Exception:
    dlf = None


def _extract_kaggle_username(page: Any) -> str:
    if dlf is not None and hasattr(dlf, "extract_kaggle_username_from_page"):
        u = dlf.extract_kaggle_username_from_page(page)
        if u:
            return u
    try:
        cur_u = str(getattr(page, "url", "") or "").lower()
        if "kaggle.com" not in cur_u or "/account/login" in cur_u or "/account/sign-in" in cur_u:
            return ""
        href = page.evaluate(r"""() => {
            const bad = new Set([
                'competitions','datasets','models','code','learn','discussions','settings','account','work','search',
                'benchmarks','arenas','game-arena','data-hub','bookmarks','cookies','privacy','terms',
                'organizations','host-a-competition','rankings','progression','about','contact','blog',
                'docs','documentation','education','plus','c','more','create','home'
            ]);
            const ks = window.Kaggle && window.Kaggle.State ? window.Kaggle.State : null;
            if (ks && ks.user && ks.user.userName && !bad.has(String(ks.user.userName).toLowerCase())) {
                return String(ks.user.userName);
            }
            for (const a of Array.from(document.querySelectorAll('a[href]'))) {
                const lbl = ((a.innerText || '') + ' ' + (a.getAttribute('aria-label') || '')).toLowerCase();
                if (lbl.includes('your profile') || lbl.includes('profile')) {
                    const h = a.getAttribute('href') || '';
                    const m = h.match(/^\/([a-z0-9_-]{3,40})\/?$/i);
                    if (m && !bad.has(m[1].toLowerCase())) return m[1];
                }
            }
            return '';
        }""")
        return str(href or "").strip()
    except Exception:
        return ""


def _drive_kaggle_sso(
    ctx: Any,
    page: Any,
    acct: str,
    creds: dict[str, Any],
    *,
    timeout_sec: int,
    wait_manual: bool,
    display: str,
) -> dict[str, Any]:
    try:
        page.goto("https://www.kaggle.com/settings/account", wait_until="domcontentloaded", timeout=25000)
    except Exception:
        pass
    page.wait_for_timeout(3200)

    def _eval_k(pg: Any) -> dict[str, Any]:
        u = str(getattr(pg, "url", "") or "")
        try:
            t = str(pg.title() or "")
        except Exception:
            t = ""
        try:
            b = str(pg.inner_text("body") or "")[:3500]
        except Exception:
            b = ""
        if dlf is not None:
            return dlf.evaluate_kaggle_page_state(u, t, b)
        logged = ("kaggle.com" in u.lower()) and ("/account/login" not in u.lower()) and ("accounts.google.com" not in u.lower())
        return {"status": "verified" if logged else "needs_login", "phone_verified": False, "logged_in": logged, "banned": False}

    kstate = _eval_k(page)
    if kstate.get("status") == "banned":
        return {**kstate, "username": _extract_kaggle_username(page)}

    if kstate.get("status") == "needs_login" or "kaggle.com" not in str(page.url or "").lower():
        if "kaggle.com/account/login" not in str(page.url or "").lower():
            try:
                page.goto("https://www.kaggle.com/account/login", wait_until="domcontentloaded", timeout=25000)
                page.wait_for_timeout(2000)
            except Exception:
                pass

        for csel in ('button:has-text("OK, Got it.")', 'button:has-text("Accept")'):
            try:
                cloc = page.locator(csel).first
                if cloc.count() > 0 and cloc.is_visible(timeout=400):
                    cloc.click(timeout=1500, no_wait_after=True)
                    page.wait_for_timeout(400)
                    break
            except Exception:
                pass
        sso_pg = page
        for sel in (
            'a[href*="accounts.google"]',
            'button:has-text("Sign in with Google")',
            'button:has-text("Continue with Google")',
            'div[role="button"]:has-text("Sign in with Google")',
            'a:has-text("Sign in with Google")',
            '[data-provider="google"]',
        ):
            try:
                loc = page.locator(sel).first
                if loc.count() > 0 and loc.is_visible(timeout=800):
                    try:
                        with ctx.expect_page(timeout=5000) as pop_ev:
                            loc.click(timeout=3000)
                        sso_pg = pop_ev.value
                    except Exception:
                        try:
                            loc.click(timeout=3000)
                        except Exception:
                            pass
                    break
            except Exception:
                pass

        try:
            sso_pg.wait_for_load_state("domcontentloaded", timeout=15000)
        except Exception:
            pass
        sso_pg.wait_for_timeout(2200)

        def _kaggle_sso_ready(_pg: Any) -> bool:
            pgs = [x for x in (ctx.pages or []) if not x.is_closed()]
            cur = pgs[-1] if pgs else _pg
            cu = str(getattr(cur, "url", "") or "").lower()
            mu = str(getattr(page, "url", "") or "").lower()
            if "kaggle.com" in cu and "finishssoregistration" in cu:
                return True
            if "kaggle.com" in mu and "finishssoregistration" in mu:
                return True
            if "kaggle.com" in cu and "/account/login" not in cu and "/account/sign-in" not in cu:
                try:
                    bt = (cur.inner_text("body") or "")[:1200]
                except Exception:
                    bt = ""
                if "sign in with google" not in bt.lower() or "settings" in cu:
                    return True
            if "kaggle.com" in mu and "/account/login" not in mu:
                st_main = _eval_k(page)
                if st_main.get("logged_in") or st_main.get("banned"):
                    return True
            return False

        if not _kaggle_sso_ready(sso_pg):
            ok_k, _rc_k, _det_k = gwsso.run_google_oauth_with_handoff(
                sso_pg,
                acct,
                creds,
                root=ROOT,
                timeout_sec=min(90, max(35, int(timeout_sec or 90))) if not wait_manual else int(timeout_sec or 0),
                wait_manual=bool(wait_manual),
                is_target_ready=_kaggle_sso_ready,
                disp=display,
            )
            if ok_k:
                page.wait_for_timeout(1500)

        def _pick_kaggle_reg_page() -> Any:
            live = [x for x in (ctx.pages or []) if not x.is_closed()]
            for x in reversed(live):
                if "finishssoregistration" in str(getattr(x, "url", "") or "").lower():
                    return x
            for x in reversed(live):
                if "kaggle.com" in str(getattr(x, "url", "") or "").lower() and "/account/login" not in str(getattr(x, "url", "") or "").lower():
                    return x
            return sso_pg if (sso_pg is not None and not sso_pg.is_closed() and "kaggle.com" in str(getattr(sso_pg, "url", "") or "").lower()) else page

        # Complete multi-step FinishSSORegistration (Step 1: Next -> Step 2: I Agree / Agree & Continue / Create account)
        reg_pg = _pick_kaggle_reg_page()
        for _reg_round in range(6):
            reg_pg = _pick_kaggle_reg_page()
            st_cur = _eval_k(reg_pg)
            if st_cur.get("logged_in") or st_cur.get("banned"):
                page = reg_pg
                break
            if st_cur.get("status") != "needs_registration":
                # Allow slow SPA redirect from Google OAuth callback before giving up
                reg_pg.wait_for_timeout(1500)
                reg_pg = _pick_kaggle_reg_page()
                st_cur = _eval_k(reg_pg)
                if st_cur.get("status") != "needs_registration":
                    if st_cur.get("logged_in") or st_cur.get("banned"):
                        page = reg_pg
                    break
            try:
                reg_pg.bring_to_front()
            except Exception:
                pass
            for cbs in ('button:has-text("OK, Got it.")', 'button:has-text("Accept")'):
                try:
                    cbl = reg_pg.locator(cbs).first
                    if cbl.count() > 0 and cbl.is_visible(timeout=400):
                        cbl.click(timeout=1200, no_wait_after=True)
                        reg_pg.wait_for_timeout(300)
                        break
                except Exception:
                    pass
            # If Kaggle flags short/invalid/taken username (or hidden userName < 6 chars) on FinishSSORegistration, switch via Edit
            try:
                bt_low = str(reg_pg.inner_text("body") or "").lower()
                cur_un_val = ""
                try:
                    cur_un_val = str(reg_pg.locator('input[name="userName"]').first.input_value(timeout=400) or "").strip()
                except Exception:
                    pass
                need_uname_fix = any(
                    m in bt_low
                    for m in (
                        "already taken",
                        "username is already in use",
                        "username is not available",
                        "at least 6 characters",
                        "must have at least",
                        "invalid username",
                        "letters and numbers",
                    )
                ) or (bool(cur_un_val) and (len(cur_un_val) < 6 or not re.fullmatch(r"[a-z0-9-]+", cur_un_val)))
                if need_uname_fix:
                    ed_btn = reg_pg.locator('button[aria-label="Edit your profile URL"], button:has-text("Edit")').first
                    if ed_btn.count() > 0 and ed_btn.is_visible(timeout=500):
                        ed_btn.click(timeout=1500, no_wait_after=True)
                        reg_pg.wait_for_timeout(500)
                    un_inp = reg_pg.locator(
                        'input[name="userName"]:not([type="hidden"]), input[aria-label*="profile" i], input[aria-label*="username" i], input[type="text"]:not([name="displayName"])'
                    ).first
                    if un_inp.count() > 0 and un_inp.is_visible(timeout=800):
                        base_u = re.sub(r"[^a-z0-9]", "", acct.lower())
                        if len(base_u) < 6:
                            base_u = (base_u + "media88")[:12]
                        suffixes = ["", "a1", "k8", "v2"]
                        cand_u = (base_u[:18] + suffixes[min(_reg_round, len(suffixes) - 1)])[:20]
                        un_inp.click(timeout=1000)
                        un_inp.fill(cand_u, timeout=1500)
                        reg_pg.wait_for_timeout(600)
            except Exception:
                pass
            clicked_reg = False
            for btxt in ("Next", "I Agree", "Agree & Continue", "Create account", "I agree", "Continue", "Finish", "Accept"):
                try:
                    loc = reg_pg.locator(f'button:has-text("{btxt}")').first
                    if loc.count() > 0 and loc.is_visible(timeout=500):
                        loc.click(timeout=2500, no_wait_after=True)
                        reg_pg.wait_for_timeout(2400)
                        clicked_reg = True
                        break
                except Exception:
                    pass
            if not clicked_reg:
                break

        page = _pick_kaggle_reg_page()
        try:
            page.goto("https://www.kaggle.com/settings/account", wait_until="domcontentloaded", timeout=25000)
            for _ in range(7):
                page.wait_for_timeout(1500)
                kstate = _eval_k(page)
                if kstate.get("status") != "loading_settings":
                    break
        except Exception:
            kstate = _eval_k(page)

    if wait_manual and not kstate.get("banned") and not kstate.get("logged_in"):
        disp_str = str(display or os.environ.get("DISPLAY") or ":98").strip() or ":98"
        tgt = str(os.environ.get("AIGROUPCHAT_HANDOFF_TARGET") or ("recovery" if disp_str == ":98" else "display0"))
        wait_budget = gwsso.effective_manual_wait_sec(timeout_sec, default_min=240)
        dl_k = time.time() + wait_budget
        print(
            f"[{acct}] [HANDOFF_REQUIRED] target={tgt} display={disp_str} reason=请在画面点击确认 Kaggle 单独登录或注册引导，完成后将自动检测保存",
            flush=True,
        )
        try:
            gwsso.focus_display_chrome_window(disp_str, pid=os.getpid())
        except Exception:
            pass
        st_cmd: dict[str, Any] = {}
        while time.time() < dl_k:
            try:
                if page.is_closed():
                    break
            except Exception:
                break
            pgs_cur = [x for x in (ctx.pages or []) if not x.is_closed()]
            act_pg = pgs_cur[-1] if pgs_cur else page
            cmd_res = gwsso.poll_handoff_cmd_file(
                act_pg,
                creds,
                st_cmd,
                target_ready_fn=lambda pg: bool(_eval_k(pg).get("logged_in")),
            )
            kstate = _eval_k(act_pg)
            if not kstate.get("logged_in") and act_pg is not page:
                kstate_m = _eval_k(page)
                if kstate_m.get("logged_in") or kstate_m.get("banned"):
                    kstate = kstate_m
            if (cmd_res and cmd_res.get("completed")) or kstate.get("logged_in") or kstate.get("banned"):
                break
            try:
                page.wait_for_timeout(800)
            except Exception:
                time.sleep(0.8)

    uname = _extract_kaggle_username(page)
    return {**kstate, "username": uname}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--acct", required=True)
    ap.add_argument("--email", default="")
    ap.add_argument("--sub-platform", choices=("all", "colab", "kaggle", "flow"), default="all")
    ap.add_argument("--headful", action="store_true")
    ap.add_argument("--wait-manual", action="store_true")
    ap.add_argument("--timeout", type=int, default=240)
    args = ap.parse_args()

    sub_plat = str(args.sub_platform or "all").strip().lower()
    run_colab = sub_plat in ("all", "colab")
    run_flow = sub_plat in ("all", "flow")
    run_kaggle = sub_plat in ("all", "kaggle")

    prof_dir = DIR / "profiles" / args.acct
    prof_dir.mkdir(parents=True, exist_ok=True)
    if args.email:
        (DIR / "profiles" / f"{args.acct}.email").write_text(args.email.strip() + "\n", encoding="utf-8")

    canon, _ = gsv.canonical_email(args.email)
    if canon and not args.headful:
        try:
            ka = ed.keepalive_gmail_account(ROOT, canon, auto_login=True, sync_sources=True)
            if ka.get("logged_in"):
                print(f"auto_password_totp_ok: {args.acct} -> {ka.get('login_method')}")
        except Exception as exc:
            print(f"keepalive_note: {str(exc)[:140]}")

    pinned = gsv.ensure_live_proxy_for_email(
        ROOT,
        canon or args.acct,
        prefer_us=(sub_plat in ("all", "flow")),
        check_connectivity=True,
        check_kaggle=run_kaggle,
    )
    proxy_port = int((pinned or {}).get("proxy_port") or 0)
    proxy_url = str((pinned or {}).get("proxy_url") or "")

    master_ck = gsv.checkout_latest_google_cookies(
        ROOT,
        canon or args.email,
        target_profile_dir=prof_dir,
        preserve_app_domains=gsv.APP_COOKIE_DOMAINS.get("google-media", ()),
        proxy_url=proxy_url,
        include_live_pools=True,
        flush_sqlite=True,
        acct_name=args.acct,
    )

    try:
        from patchright.sync_api import sync_playwright  # type: ignore
    except Exception:
        from playwright.sync_api import sync_playwright

    gwsso.clean_chrome_locks(prof_dir)
    env, _, xvfb_proc = gwsso.launch_xvfb_or_env(args.acct, headful=args.headful)
    for k, v in env.items():
        os.environ[k] = v

    launch_kw: dict[str, Any] = {
        "user_data_dir": str(prof_dir),
        "headless": False,
        "executable_path": "/opt/google/chrome/chrome",
        "locale": "zh-CN",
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

    from cred_lookup import load_credentials_for_account as _load_cred
    gmed_creds = _load_cred(ROOT, pool="google-media", acct=args.acct, email=canon or args.email)

    colab_ok = False
    colab_url_cur = ""
    flow_ok = False
    kaggle_res: dict[str, Any] = {"status": "needs_login", "phone_verified": False, "logged_in": False, "banned": False, "username": ""}
    final_url = ""

    lease_cm = (
        gsv.google_session_lease(ROOT, canon or args.email, holder=f"oauth:google-media:{sub_plat}:{args.acct}", timeout_sec=120.0)
        if (canon or "@" in args.email)
        else contextlib.nullcontext({"acquired": False})
    )
    try:
        with lease_cm, sync_playwright() as pw:
            ctx = pw.chromium.launch_persistent_context(**launch_kw)
            try:
                setattr(ctx, "_aigroupchat_profile_dir", str(prof_dir))
            except Exception:
                pass
            if master_ck:
                try:
                    ctx.add_cookies(master_ck)
                except Exception:
                    pass
            gmail_pg = ctx.pages[0] if ctx.pages else ctx.new_page()
            gmail_au = gsv.get_email_authuser(ROOT, canon or args.email) if (canon or "@" in args.email) else 0
            try:
                gmail_pg.goto(f"https://mail.google.com/mail/u/{max(0, int(gmail_au))}/#inbox", wait_until="domcontentloaded", timeout=25000)
                gmail_pg.wait_for_timeout(2500)
            except Exception:
                pass

            def _gmail_tab_ready(pg: Any) -> bool:
                gu = str(getattr(pg, "url", "") or "").lower()
                if "mail.google.com/mail/u/" in gu and "accounts.google.com" not in gu:
                    try:
                        gb = (pg.inner_text("body") or "")[:600].lower()
                    except Exception:
                        gb = ""
                    if not any(m in gb for m in ("signed out", "已退出账号", "verify it's you", "verify it’s you", "验证您的身份")):
                        return True
                return False

            if not _gmail_tab_ready(gmail_pg) and (args.wait_manual or gmed_creds.get("password") or bool(master_ck)):
                if "workspace.google.com" in str(getattr(gmail_pg, "url", "") or "").lower():
                    try:
                        gmail_pg.goto(
                            f"https://accounts.google.com/ServiceLogin?service=mail&passive=true&continue=https%3A%2F%2Fmail.google.com%2Fmail%2Fu%2F{max(0, int(gmail_au))}%2F%23inbox",
                            wait_until="domcontentloaded",
                            timeout=25000,
                        )
                    except Exception:
                        pass
                gwsso.run_google_oauth_with_handoff(
                    gmail_pg,
                    args.acct,
                    gmed_creds,
                    root=ROOT,
                    timeout_sec=min(90, max(35, int(args.timeout or 90))) if not args.wait_manual else int(args.timeout or 0),
                    wait_manual=bool(args.wait_manual),
                    is_target_ready=_gmail_tab_ready,
                    disp=str(env.get("DISPLAY") or ":0"),
                )
            if _gmail_tab_ready(gmail_pg) and canon:
                try:
                    _gm_cks = ctx.cookies() or []
                    gsv.checkin_rotated_google_cookies(
                        ROOT,
                        canon,
                        _gm_cks,
                        source=f"gmail_warm:google-media:{sub_plat}",
                        profile_dir=prof_dir,
                        verified_inbox=True,
                    )
                    gsv.record_google_sso_success(
                        ROOT,
                        canon,
                        source_pool="gmail",
                        source_profile_dir=prof_dir,
                        cookies=_gm_cks,
                        verified_ok=True,
                        propagate=True,
                        flush_sqlite=False,
                        proxy_port=proxy_port,
                    )
                except Exception:
                    pass

            p = ctx.new_page()

            if run_colab:
                try:
                    p.goto("https://colab.research.google.com/?hl=en", wait_until="domcontentloaded", timeout=25000)
                except Exception:
                    pass
                p.wait_for_timeout(3200)

                def _colab_ready(pg: Any) -> bool:
                    u_m = str(getattr(pg, "url", "") or "")
                    try:
                        t_m = str(pg.inner_text("body") or "")[:1200]
                    except Exception:
                        t_m = ""
                    if dlf is not None:
                        try:
                            ttl = str(pg.title() or "")
                        except Exception:
                            ttl = ""
                        st_c = dlf.evaluate_colab_page_state(u_m, ttl, t_m, has_google_cookie=True)
                        if st_c.get("logged_in"):
                            return True
                    return ("colab.research.google.com" in u_m) and ("accounts.google.com" not in u_m) and ("sign in" not in t_m.lower()[:240])

                if not _colab_ready(p) and (args.wait_manual or gmed_creds.get("password") or bool(master_ck)):
                    gwsso.run_google_oauth_with_handoff(
                        p,
                        args.acct,
                        gmed_creds,
                        root=ROOT,
                        timeout_sec=min(90, max(35, int(args.timeout or 90))) if not args.wait_manual else int(args.timeout or 0),
                        wait_manual=bool(args.wait_manual),
                        is_target_ready=_colab_ready,
                        disp=str(env.get("DISPLAY") or ":0"),
                    )
                colab_ok = _colab_ready(p)
                colab_url_cur = str(p.url or "")
                final_url = colab_url_cur

            if run_flow:
                try:
                    p.goto("https://flow.google.com/", wait_until="domcontentloaded", timeout=25000)
                    p.wait_for_timeout(3000)
                except Exception:
                    pass
                fu = str(p.url or "")
                try:
                    ftxt = (p.inner_text("body") or "")[:500]
                except Exception:
                    ftxt = ""
                flow_ok = ("flow.google.com" in fu) and ("/about" not in fu) and any(k in ftxt for k in ("Nano Banana", "Projects", "Projekte", "Create", "erstellen", "Flow"))
                final_url = fu or final_url

            if run_kaggle:
                kaggle_res = _drive_kaggle_sso(
                    ctx,
                    p,
                    args.acct,
                    gmed_creds,
                    timeout_sec=int(args.timeout or 0) if args.wait_manual else int(args.timeout or 120),
                    wait_manual=bool(args.wait_manual),
                    display=str(env.get("DISPLAY") or ":0"),
                )
                final_url = str(p.url or final_url)

            if canon:
                try:
                    gsv.checkin_rotated_google_cookies(
                        ROOT,
                        canon,
                        ctx.cookies() or [],
                        source=f"pool:google-media:{sub_plat}:close",
                        profile_dir=prof_dir,
                        verified_inbox=False,
                    )
                except Exception:
                    pass
            try:
                ss = ctx.storage_state()
                (prof_dir / "storage_state.json").write_text(json.dumps(ss, ensure_ascii=False), encoding="utf-8")
            except Exception:
                pass
            try:
                ctx.close()
            except Exception:
                pass
    finally:
        if xvfb_proc:
            try:
                xvfb_proc.terminate()
            except Exception:
                pass

    kaggle_logged_in = bool(kaggle_res.get("logged_in"))
    kaggle_banned = bool(kaggle_res.get("banned"))
    kaggle_phone_ok = bool(kaggle_res.get("phone_verified"))
    kaggle_uname = str(kaggle_res.get("username") or "")

    if dlf is not None:
        if run_colab:
            try:
                dlf.persist_colab_verification(
                    ROOT,
                    slot=args.acct,
                    email=canon or args.email,
                    colab_url=colab_url_cur if colab_ok else "https://colab.research.google.com/",
                    proxy_port=proxy_port,
                    logged_in=colab_ok,
                )
            except Exception:
                pass
        if run_kaggle:
            try:
                tok_chk = dlf.check_kaggle_api_token(ROOT, args.acct, canon or args.email, proxy_url or "")
                dlf.persist_kaggle_verification(
                    ROOT,
                    slot=args.acct,
                    email=canon or args.email,
                    phone_verified=kaggle_phone_ok,
                    logged_in=kaggle_logged_in,
                    api_ok=bool(tok_chk.get("ok")) and not kaggle_banned,
                    api_status=int(tok_chk.get("http_status") or 0),
                    banned=kaggle_banned,
                    username=kaggle_uname,
                )
            except Exception:
                pass

    st_path = DIR / "state" / "accounts-status.json"
    st_doc: dict[str, Any] = {"accounts": {}}
    if st_path.is_file():
        try:
            st_doc = json.loads(st_path.read_text(encoding="utf-8"))
        except Exception:
            st_doc = {"accounts": {}}
    rec = dict((st_doc.get("accounts") or {}).get(args.acct) or {})
    if run_flow:
        rec["flow_ok"] = bool(flow_ok)
    if run_colab:
        rec["colab_ok"] = bool(colab_ok)
        if colab_ok:
            rec["colab_verified_at"] = int(time.time())
    if run_kaggle:
        rec["kaggle_ok"] = bool(kaggle_logged_in and not kaggle_banned)
        rec["kaggle_phone_verified"] = bool(kaggle_phone_ok and not kaggle_banned)
        rec["kaggle_banned"] = bool(kaggle_banned)
        if dlf is not None and hasattr(dlf, "clean_kaggle_username"):
            clean_u = dlf.clean_kaggle_username(kaggle_uname)
            if clean_u:
                rec["kaggle_username"] = clean_u
            elif not dlf.clean_kaggle_username(rec.get("kaggle_username")):
                rec["kaggle_username"] = ""
        elif kaggle_uname:
            rec["kaggle_username"] = kaggle_uname

    eff_flow = bool(rec.get("flow_ok"))
    eff_colab = bool(rec.get("colab_ok"))
    eff_kag_ban = bool(rec.get("kaggle_banned"))
    eff_kag_ph = bool(rec.get("kaggle_phone_verified"))
    eff_kag_ok = bool(rec.get("kaggle_ok") and not eff_kag_ban)
    if run_flow or run_colab or not str(rec.get("detail") or "").strip():
        k_lbl = "ban" if eff_kag_ban else ("ok+sms" if eff_kag_ph else ("ok(no_sms)" if eff_kag_ok else "out"))
        rec["detail"] = f"flow={'ok' if eff_flow else 'out'} / colab={'ok' if eff_colab else 'out'} / kaggle={k_lbl} (:{proxy_port})"

    target_succeeded = (
        (colab_ok if sub_plat == "colab" else False)
        or (eff_kag_ok if sub_plat == "kaggle" else False)
        or (flow_ok if sub_plat == "flow" else False)
        or ((flow_ok or colab_ok or kaggle_logged_in) if sub_plat == "all" else False)
    )
    if eff_flow or eff_colab or eff_kag_ok or target_succeeded:
        rec["state"] = "ok"
        rec["until"] = 0
        rec["last_ok"] = int(time.time())
    st_doc.setdefault("accounts", {})[args.acct] = rec
    st_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_st = st_path.with_suffix(".tmp")
    tmp_st.write_text(json.dumps(st_doc, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp_st.replace(st_path)

    if target_succeeded:
        if canon:
            try:
                gsv.record_google_sso_success(ROOT, canon, source_pool="google-media", source_profile_dir=prof_dir, verified_ok=True, propagate=False, flush_sqlite=False)
            except Exception:
                pass
        print(f"oauth_ok: {args.acct} [{sub_plat}] | {rec['detail']}")
        return 0

    if sub_plat == "kaggle" and eff_kag_ban:
        print(f"[{args.acct}] account_deactivated: Kaggle account banned ({kaggle_uname or args.acct})")
        return 2

    print(f"[{args.acct}] needs_human_verification: {sub_plat} not authenticated ({final_url[:90]})")
    return 3


if __name__ == "__main__":
    raise SystemExit(main())
