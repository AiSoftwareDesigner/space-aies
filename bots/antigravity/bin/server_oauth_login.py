#!/usr/bin/env python3
"""Server-side Antigravity Google OAuth 2.0 PKCE login runner on leishen (:98 / headless).

Uses raw /opt/google/chrome/chrome + Playwright connect_over_cdp (never Playwright's
launch_persistent_context, which Google BotGuard rejects as insecure) and never dispatches
to ThinkBook DSH (:8791) or opens a browser on the user's local host.
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import hmac
import json
import os
import re
import socket
import struct
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
BOT_DIR = SCRIPT_DIR.parent
ROOT_DIR = BOT_DIR.parent.parent
UI_DIR = ROOT_DIR / "ui"
SHARED_DIR = ROOT_DIR / "bots/shared"
for p in (str(UI_DIR), str(SHARED_DIR), str(BOT_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import cred_lookup as _cred_lookup  # noqa: E402
import desktop_login_flow as dlf  # noqa: E402
import google_sso_vault as gsv  # noqa: E402
import pools_helper as pools  # noqa: E402


def _gen_totp(secret: str) -> str:
    import base64 as _b64
    clean = re.sub(r"[^A-Z2-7]", "", str(secret or "").upper())
    if not clean:
        return ""
    pad = "=" * (-len(clean) % 8)
    key = _b64.b32decode(clean + pad)
    counter = int(time.time()) // 30
    msg = struct.pack(">Q", counter)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    off = digest[-1] & 0x0F
    code_int = (struct.unpack(">I", digest[off:off + 4])[0] & 0x7FFFFFFF) % 1000000
    return f"{code_int:06d}"


def _atomic_write_json(path: Path, doc: dict[str, Any]) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def _alloc_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _service_handoff_cmd(
    page: Any,
    email: str,
    pw_val: str,
    totp_secret: str,
) -> tuple[bool, str, dict[str, Any]]:
    cmd_env = str(os.environ.get("AIGROUPCHAT_HANDOFF_CMD_FILE") or "").strip()
    if not cmd_env:
        return False, "", {}
    cmd_path = Path(cmd_env)
    if not cmd_path.is_file():
        return False, "", {}
    try:
        doc = json.loads(cmd_path.read_text(encoding="utf-8"))
        cmd_path.unlink(missing_ok=True)
    except Exception:
        return False, "", {}
    req_id = str(doc.get("req_id") or "")
    kind = str(doc.get("kind") or "").strip().lower()
    resp_path = Path(str(cmd_path) + ".resp")
    res: dict[str, Any] = {"req_id": req_id, "ok": False}

    try:
        if kind == "complete":
            res = {"req_id": req_id, "ok": True, "message": "已收到人工完成信号，正在核验 Antigravity 状态..."}
            _atomic_write_json(resp_path, res)
            return True, "complete", res
        if kind == "email":
            if not email:
                res["error"] = "未找到账号邮箱"
            elif page is not None and dlf._has_visible_selector(page, 'input[type="email"], input#identifierId'):
                page.locator('input[type="email"], input#identifierId').first.fill(email)
                page.keyboard.press("Enter")
                res = {"req_id": req_id, "ok": True, "message": "已填入邮箱并提交"}
            else:
                res["error"] = "当前页未发现邮箱输入框"
        elif kind in ("password", "password_only"):
            if not pw_val:
                res["error"] = "未保存该账号密码"
            elif page is not None and dlf._has_visible_selector(page, 'input[type="password"], input[name="Passwd"]'):
                page.locator('input[type="password"], input[name="Passwd"]').first.fill(pw_val)
                if kind == "password":
                    page.keyboard.press("Enter")
                res = {"req_id": req_id, "ok": True, "message": "已填入密码"}
            else:
                res["error"] = "当前页未发现密码输入框"
        elif kind == "totp":
            code = _gen_totp(totp_secret)
            if not code:
                res["error"] = "未配置该账号 2FA TOTP 密钥"
            elif page is not None and dlf._has_visible_selector(page, 'input#totpPin, input[name="totpPin"], input[type="tel"]'):
                page.locator('input#totpPin, input[name="totpPin"], input[type="tel"]').first.fill(code)
                page.keyboard.press("Enter")
                res = {"req_id": req_id, "ok": True, "code": code, "message": f"已填入 2FA ({code})"}
            else:
                res["error"] = "当前页未发现 2FA 输入框"
        elif kind == "enter":
            if page is not None:
                page.keyboard.press("Enter")
                res = {"req_id": req_id, "ok": True, "message": "已发送回车"}
        else:
            res["error"] = f"未知指令: {kind}"
    except Exception as exc:
        res["error"] = str(exc)[:180]
        res["fallback_x11"] = True

    try:
        _atomic_write_json(resp_path, res)
    except Exception:
        pass
    return True, kind, res


def _emit_probe_error(code: str, msg: str, val_url: str = "", app_url: str = "") -> None:
    one_line_msg = " ".join(str(msg or code).split())[:320]
    print(
        f"AGY_PROBE_ERROR code={code or 'PROBE_FAILED'} "
        f"validation_url={val_url or '-'} appeal_url={app_url or '-'} message={one_line_msg}",
        flush=True,
    )


def _save_cookies_to_vault(prof_dir: Path, email: str, proxy_url: str, bctx: Any) -> None:
    if bctx is None:
        return
    try:
        cks = bctx.cookies() or []
        sf = prof_dir / "storage_state.json"
        bctx.storage_state(path=str(sf))
        os.chmod(sf, 0o600)
        canon, _ = _cred_lookup.canonical_email(email) if "@" in email else ("", "")
        has_g = any(c.get("name") in ("SID", "__Secure-1PSID", "__Secure-3PSID") and "google." in str(c.get("domain") or "") for c in cks)
        if canon and has_g:
            pm = re.search(r":(\d+)$", str(proxy_url or ""))
            px_port = int(pm.group(1)) if pm else 0
            gsv.record_google_sso_success(
                ROOT_DIR,
                canon,
                source_pool="antigravity",
                source_profile_dir=prof_dir,
                cookies=cks,
                verified_ok=True,
                propagate=False,
                flush_sqlite=False,
                proxy_port=px_port,
            )
    except Exception:
        pass


def run_server_oauth(
    acct: str,
    email_arg: str = "",
    proxy_arg: str = "",
    *,
    headful: bool = False,
    wait_manual: bool = False,
    timeout_sec: int = 120,
    client_type: str = "enterprise",
) -> int:
    cfg_path = BOT_DIR / "config.json"
    cfg = json.loads(cfg_path.read_text(encoding="utf-8")) if cfg_path.is_file() else {"accounts": []}
    cfg_row = next((a for a in (cfg.get("accounts") or []) if isinstance(a, dict) and a.get("name") == acct), None) or {}
    email = str(email_arg or cfg_row.get("email") or "").strip()
    if not email:
        ef = BOT_DIR / "profiles" / f"{acct}.email"
        if ef.is_file():
            email = ef.read_text(encoding="utf-8", errors="ignore").strip()
    canon, _ = _cred_lookup.canonical_email(email) if "@" in email else ("", "")

    proxy_url = str(proxy_arg or "").strip()
    if not proxy_url and int(cfg_row.get("proxy_port") or 0) > 0:
        proxy_url = f"http://127.0.0.1:{int(cfg_row['proxy_port'])}"
    if not proxy_url and canon:
        try:
            pin = gsv.ensure_live_proxy_for_email(ROOT_DIR, canon, prefer_us=True, check_connectivity=True)
            proxy_url = str(pin.get("proxy_url") or "")
        except Exception:
            pass

    creds = _cred_lookup.load_credentials_for_account(ROOT_DIR, pool="antigravity", acct=acct, email=email)
    pw_val = str(creds.get("password") or "").strip()
    totp_secret = str(creds.get("totp_secret") or "").strip()

    prof_dir = BOT_DIR / "profiles" / f"{acct}_view"
    prof_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    for lk in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
        lp = prof_dir / lk
        if lp.is_symlink() or lp.exists():
            try:
                lp.unlink()
            except OSError:
                pass

    lease_cm = (
        gsv.google_session_lease(ROOT_DIR, canon or email, holder=f"oauth:antigravity:{acct}", timeout_sec=90.0)
        if (canon or "@" in email)
        else contextlib.nullcontext({"acquired": False})
    )
    lease_cm.__enter__()
    vault_cks: list[dict[str, Any]] = []
    if canon or "@" in email:
        try:
            vault_cks = gsv.checkout_latest_google_cookies(
                ROOT_DIR,
                canon or email,
                target_profile_dir=prof_dir,
                proxy_url=proxy_url,
                include_live_pools=True,
                flush_sqlite=True,
                acct_name=acct,
            )
        except Exception as exc:
            print(f"[{acct}] warn: cookie hydrate failed: {exc}", flush=True)

    flow: dict[str, Any] = {
        "flow_id": f"srv-agy-{acct}-{int(time.time())}",
        "pool": "antigravity",
        "account": acct,
        "email": canon or email,
        "platform": "antigravity",
        "proxy_url": proxy_url,
        "logs": [],
    }
    oauth_meta = dlf._start_agy_oauth_listener(
        ROOT_DIR,
        flow,
        pools_mod=pools,
        client_type=client_type,
        proxy_url=proxy_url,
    )
    auth_url = oauth_meta["auth_url"]
    print(f"[{acct}] 启动服务器端 Antigravity PKCE OAuth ({oauth_meta['redirect_uri']}, proxy={proxy_url or 'direct'}, headful={headful})", flush=True)

    chrome_bin = pools._resolve_chrome_binary() or "/opt/google/chrome/chrome"
    disp = str(os.environ.get("DISPLAY") or ":98")
    try:
        pools.ensure_recovery_display()
    except Exception:
        pass
    # Google rejects --headless=new JS/BotGuard on OAuth signin; run inside Xvfb (:98) even for auto attempts
    # while keeping headful=True when interactive handoff is requested.
    chrome_env = pools._x11_env(disp)

    cdp_port = _alloc_free_port()
    launch_args = [
        chrome_bin,
        f"--user-data-dir={prof_dir}",
        f"--remote-debugging-port={cdp_port}",
        "--remote-debugging-address=127.0.0.1",
        "--no-sandbox",
        "--disable-dev-shm-usage",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-session-crashed-bubble",
        "--disable-blink-features=AutomationControlled",
        "--password-store=basic",
        "--use-mock-keychain",
        "--window-size=1420,880",
        "--window-position=10,10",
        "--new-window",
        "--disable-features=BoundSessionCredentials",
    ]
    if proxy_url:
        launch_args.append(f"--proxy-server={proxy_url}")
        launch_args.append("--proxy-bypass-list=<-loopback>;127.0.0.1;localhost")
    gmail_au = gsv.get_email_authuser(ROOT_DIR, canon or email) if (canon or "@" in email) else 0
    initial_url = f"https://mail.google.com/mail/u/{max(0, int(gmail_au))}/#inbox" if vault_cks else auth_url
    launch_args.append(initial_url)

    # Clear proxy env vars for Playwright's own local CDP websocket connection
    for pk in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY", "all_proxy"):
        os.environ.pop(pk, None)
    os.environ["NO_PROXY"] = "127.0.0.1,localhost"

    deadline = (time.time() + max(30, int(timeout_sec or 120))) if (not wait_manual or int(timeout_sec or 0) > 0) else (time.time() + 3600)
    proc = subprocess.Popen(launch_args, env=chrome_env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    direct_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    br = None
    bctx = None
    rc_exit = 1

    try:
        from playwright.sync_api import sync_playwright  # type: ignore
        with sync_playwright() as pw:
            for _ in range(18):
                if proc.poll() is not None:
                    raise RuntimeError(f"Chrome exited immediately (rc={proc.returncode})")
                try:
                    with direct_opener.open(f"http://127.0.0.1:{cdp_port}/json/version", timeout=2.5) as vr:
                        ws_u = str(json.loads(vr.read().decode("utf-8", errors="ignore")).get("webSocketDebuggerUrl") or "")
                    br = pw.chromium.connect_over_cdp(ws_u or f"http://127.0.0.1:{cdp_port}", timeout=8000)
                    if br.contexts:
                        bctx = br.contexts[0]
                        break
                except Exception:
                    time.sleep(0.5)
            if bctx is None:
                raise RuntimeError("Failed to attach CDP to server Chrome")

            if headful:
                try:
                    pools._focus_pid_x11_window(disp, int(proc.pid))
                except Exception:
                    pass

            if vault_cks:
                try:
                    bctx.add_cookies(vault_cks)
                except Exception:
                    pass
            page = dlf._pick_active_page(bctx, preferred_host="mail.google.com") or dlf._pick_active_page(bctx, preferred_host="accounts.google.com") or bctx.pages[0]
            if vault_cks and (canon or "@" in email):
                try:
                    import google_web_sso as _gws_agy  # type: ignore
                    _gws_agy.warm_sealed_gmail_in_context(
                        ROOT_DIR, bctx, page, canon or email, pool="antigravity", acct=acct
                    )
                except Exception:
                    pass
                try:
                    page.goto(auth_url, wait_until="domcontentloaded", timeout=30000)
                except Exception:
                    pass
            tile_clicked = False
            email_filled = False
            pw_filled = False
            totp_filled = False
            handoff_emitted = False
            opened_val_url = ""
            last_consent_ts = 0.0
            stalled = 0

            while time.time() < deadline:
                active_pg = dlf._pick_active_page(bctx, preferred_host="accounts.google.com") or page
                got_cmd, cmd_kind, _ = _service_handoff_cmd(active_pg, email, pw_val, totp_secret)
                if got_cmd and cmd_kind == "complete":
                    try:
                        qres = pools.refresh_antigravity_quotas(ROOT_DIR, account=acct)
                        qrow = next((x for x in (qres.get("results") or []) if x.get("account") == acct), None)
                        if isinstance(qrow, dict):
                            p_code = str(qrow.get("error_code") or "").strip()
                            p_msg = str(qrow.get("error_message") or "").strip()
                            p_vu = str(qrow.get("validation_url") or "").strip()
                            p_au = str(qrow.get("appeal_url") or "").strip()
                            hard_denials = {"TOS_VIOLATION", "VALIDATION_REQUIRED", "UNSUPPORTED_LOCATION", "INELIGIBLE", "SUBSCRIPTION_REQUIRED", "INVALID_GRANT"}
                            if qrow.get("ok") and p_code not in hard_denials:
                                pools.update_pool_account_state(ROOT_DIR, "antigravity", acct, "ok", detail="server oauth login & verified", last_ok=time.time())
                                _save_cookies_to_vault(prof_dir, email, proxy_url, bctx)
                                try:
                                    gsv.wean_third_party_profile_google_cookies(ROOT_DIR, "antigravity", prof_dir, email=email, ctx=bctx, source="oauth_wean:antigravity")
                                except Exception:
                                    pass
                                print("ANTIGRAVITY_OAUTH_OK", flush=True)
                                rc_exit = 0
                                break
                            _emit_probe_error(p_code, p_msg, p_vu, p_au)
                            if p_vu and p_vu != opened_val_url:
                                opened_val_url = p_vu
                                try:
                                    active_pg.goto(p_vu, wait_until="domcontentloaded", timeout=25000)
                                except Exception:
                                    pass
                    except Exception as _ce:
                        print(f"[{acct}] re-probe error: {_ce}", flush=True)

                obox = flow.get("_agy_oauth_state") or {}
                ost = str(obox.get("status") or "waiting_oauth")
                if ost == "succeeded":
                    _det_em_agy = str(obox.get("detected_email") or email)
                    _save_cookies_to_vault(prof_dir, _det_em_agy, proxy_url, bctx)
                    try:
                        gsv.wean_third_party_profile_google_cookies(ROOT_DIR, "antigravity", prof_dir, email=_det_em_agy, ctx=bctx, source="oauth_wean:antigravity")
                    except Exception:
                        pass
                    print(f"[{acct}] {obox.get('detail') or 'OAuth + Antigravity 登录校验通过'}", flush=True)
                    print("ANTIGRAVITY_OAUTH_OK", flush=True)
                    rc_exit = 0
                    break
                if ost == "probe_failed":
                    p_code = str(obox.get("error_code") or "PROBE_FAILED")
                    p_msg = str(obox.get("error") or "Antigravity 登录校验失败")
                    p_vu = str(obox.get("validation_url") or "")
                    p_au = str(obox.get("appeal_url") or "")
                    _emit_probe_error(p_code, p_msg, p_vu, p_au)
                    jump_url = p_vu or p_au
                    if headful and wait_manual and jump_url and jump_url != opened_val_url:
                        opened_val_url = jump_url
                        try:
                            active_pg.goto(jump_url, wait_until="domcontentloaded", timeout=25000)
                        except Exception:
                            pass
                        if not handoff_emitted:
                            handoff_emitted = True
                            print(
                                f"[HANDOFF_REQUIRED] target={os.environ.get('AIGROUPCHAT_HANDOFF_TARGET') or 'recovery'} display={disp} "
                                f"reason=[{p_code}] 已在远程桌面 :98 打开验证/申诉页，请完成后点「我已完成」",
                                flush=True,
                            )
                        time.sleep(1.5)
                        continue
                    rc_exit = 1
                    break
                if ost in ("failed", "account_mismatch"):
                    print(f"OAUTH_FAILED: {obox.get('error') or ost}", flush=True)
                    rc_exit = 1
                    break
                if ost == "exchanging":
                    time.sleep(0.6)
                    continue

                if active_pg is None or active_pg.is_closed():
                    time.sleep(0.5)
                    continue

                cur_url = str(active_pg.url or "")
                low_url = cur_url.lower()
                try:
                    title = str(active_pg.title() or "")
                except Exception:
                    title = ""
                try:
                    body = str(active_pg.evaluate("() => (document.body && document.body.innerText) || ''") or "")
                except Exception:
                    body = ""

                if "google.com/account/about" in low_url or (
                    "accounts.google.com/signin/oauth/error" in low_url and "response_type" in body.lower()
                ):
                    try:
                        active_pg.goto(auth_url, wait_until="domcontentloaded", timeout=25000)
                    except Exception:
                        pass
                    time.sleep(1.5)
                    continue

                dlf._scroll_privacy_dialogs(active_pg)

                has_cap = dlf._page_has_visible_captcha(active_pg)
                has_pw = dlf._has_visible_selector(active_pg, 'input[type="password"], input[name="Passwd"]')
                has_totp = dlf._has_visible_selector(active_pg, 'input#totpPin, input[name="totpPin"]')
                has_tel = dlf._has_visible_selector(active_pg, 'input[type="tel"]')

                if has_totp and totp_secret and not totp_filled:
                    code = _gen_totp(totp_secret)
                    if code:
                        try:
                            active_pg.locator('input#totpPin, input[name="totpPin"]').first.fill(code)
                            active_pg.keyboard.press("Enter")
                            totp_filled = True
                            stalled = 0
                            time.sleep(2.2)
                            continue
                        except Exception:
                            pass

                rc_gate, banner = dlf.classify_human_gate(
                    "antigravity",
                    cur_url,
                    title,
                    body,
                    has_visible_captcha=has_cap,
                    has_visible_password=has_pw,
                    has_visible_totp=has_totp,
                    has_visible_tel=has_tel,
                    has_creds_password=bool(pw_val),
                    has_creds_totp=bool(totp_secret and not totp_filled),
                    pause_on_2fa=(not bool(totp_secret)),
                )
                if rc_gate:
                    if not headful:
                        shot_p = f"/tmp/agy_{acct}_challenge.png"
                        try:
                            active_pg.screenshot(path=shot_p)
                        except Exception:
                            shot_p = ""
                        tag = "GOOGLE_QR_VERIFY" if rc_gate in ("two_factor", "phone_verify", "security_challenge") else "NEEDS_HUMAN_VERIFICATION"
                        print(f"{tag}: {banner} (screenshot={shot_p})", flush=True)
                        rc_exit = 2
                        break
                    if not handoff_emitted:
                        handoff_emitted = True
                        print(f"[HANDOFF_REQUIRED] target={os.environ.get('AIGROUPCHAT_HANDOFF_TARGET') or 'recovery'} display={disp} reason={banner}", flush=True)
                    time.sleep(1.2)
                    continue

                acted = False
                if "accounts.google.com" in low_url:
                    if not tile_clicked and dlf._click_google_account_tile(active_pg, email):
                        tile_clicked = True
                        acted = True
                        time.sleep(2.2)
                    elif not email_filled and email and dlf._has_visible_selector(active_pg, 'input[type="email"], input#identifierId'):
                        try:
                            active_pg.locator('input[type="email"], input#identifierId').first.fill(email)
                            active_pg.keyboard.press("Enter")
                            email_filled = True
                            acted = True
                            time.sleep(2.0)
                        except Exception:
                            pass
                    elif has_pw and pw_val and not pw_filled:
                        try:
                            active_pg.locator('input[type="password"], input[name="Passwd"]').first.fill(pw_val)
                            active_pg.keyboard.press("Enter")
                            pw_filled = True
                            acted = True
                            time.sleep(2.5)
                        except Exception:
                            pass

                if not acted and "accounts.google.com/signin/oauth" in low_url:
                    try:
                        cbs = active_pg.locator('input[type="checkbox"]:not(:checked)')
                        cb_cnt = cbs.count()
                        if cb_cnt > 0:
                            for ci in range(min(cb_cnt, 10)):
                                try:
                                    if cbs.nth(ci).is_visible():
                                        cbs.nth(ci).check(timeout=1500)
                                        acted = True
                                except Exception:
                                    pass
                            if acted:
                                time.sleep(0.8)
                    except Exception:
                        pass

                _skip_consent = (
                    "accounts.google.com" in low_url
                    and (
                        dlf._has_visible_selector(active_pg, 'input[type="email"], input#identifierId')
                        or has_pw
                        or has_totp
                    )
                )
                if not acted and not _skip_consent and (time.time() - last_consent_ts) >= 1.8:
                    hit = dlf._click_exact_button(active_pg, mode="consent")
                    if hit:
                        last_consent_ts = time.time()
                        acted = True
                        time.sleep(2.2)

                if acted:
                    stalled = 0
                    continue

                if ("正在加载" in body or "loading" in title.lower()) and stalled < 10:
                    stalled += 1
                    time.sleep(1.5)
                    continue

                stalled += 1
                if not headful and stalled >= 12:
                    shot_p = f"/tmp/agy_{acct}_challenge.png"
                    try:
                        active_pg.screenshot(path=shot_p)
                    except Exception:
                        shot_p = ""
                    print(f"NEEDS_HUMAN_VERIFICATION: 自动步进超时停在 {cur_url} (screenshot={shot_p})", flush=True)
                    rc_exit = 2
                    break
                if headful and stalled >= 10 and not handoff_emitted:
                    handoff_emitted = True
                    print(f"[HANDOFF_REQUIRED] target={os.environ.get('AIGROUPCHAT_HANDOFF_TARGET') or 'recovery'} display={disp} reason=请在远程桌面 {disp} 完成 Google OAuth 确认", flush=True)

                time.sleep(1.2)
    finally:
        try:
            if br is not None:
                br.close()
        except Exception:
            pass
        if proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=3)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        dlf._stop_agy_oauth_server(flow)
        try:
            lease_cm.__exit__(None, None, None)
        except Exception:
            pass

    return rc_exit


def main() -> int:
    ap = argparse.ArgumentParser(description="Server-side Antigravity OAuth login on leishen (:98)")
    ap.add_argument("--acct", required=True)
    ap.add_argument("--email", default="")
    ap.add_argument("--proxy", default="")
    ap.add_argument("--headful", action="store_true")
    ap.add_argument("--wait-manual", action="store_true")
    ap.add_argument("--timeout", type=int, default=120)
    ap.add_argument("--client-type", default="enterprise")
    args = ap.parse_args()
    return run_server_oauth(
        args.acct,
        email_arg=args.email,
        proxy_arg=args.proxy,
        headful=bool(args.headful),
        wait_manual=bool(args.wait_manual),
        timeout_sec=int(args.timeout),
        client_type=str(args.client_type or "enterprise"),
    )


if __name__ == "__main__":
    raise SystemExit(main())
