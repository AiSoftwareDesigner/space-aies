#!/usr/bin/env python3
"""Claude CLI / API Pool login & verification helper (API Key + isolated OAuth HOME)."""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
BOT_DIR = SCRIPT_DIR.parent if (SCRIPT_DIR.parent / "pool.py").is_file() else Path(os.environ.get("OPENAB_HOME") or "/home/ubuntu/ai-group-chat") / "bots/claude"
ROOT_DIR = BOT_DIR.parent.parent
for p in (str(SCRIPT_DIR), str(BOT_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)


def _claude_bin() -> str:
    return shutil.which("claude") or str(Path.home() / ".local/bin/claude")


def _oauth_cred_path(acct: str) -> Path:
    return BOT_DIR / "homes" / acct / ".claude/.credentials.json"


def _probe_oauth(acct: str) -> tuple[bool, str]:
    cp = _oauth_cred_path(acct)
    if not cp.is_file():
        return False, "missing .credentials.json"
    try:
        doc = json.loads(cp.read_text(encoding="utf-8"))
    except Exception as exc:
        return False, f"invalid credentials json: {exc}"
    oauth = doc.get("claudeAiOauth") if isinstance(doc, dict) else None
    if not isinstance(oauth, dict) or not str(oauth.get("accessToken") or "").strip():
        return False, "missing claudeAiOauth.accessToken"
    cbin = _claude_bin()
    if Path(cbin).is_file() or shutil.which(cbin):
        home_dir = BOT_DIR / "homes" / acct
        env = dict(os.environ, HOME=str(home_dir), CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1")
        try:
            r = subprocess.run([cbin, "auth", "status"], env=env, capture_output=True, text=True, timeout=15)
            out = (r.stdout or r.stderr or "").strip()
            if r.returncode == 0 and ("loggedIn" in out or "authenticated" in out.lower() or "claude.ai" in out.lower() or "true" in out.lower()):
                return True, "oauth_ok"
            if r.returncode == 0:
                return True, out[:120] or "oauth_ok"
            return False, out[:140] or f"claude auth status rc={r.returncode}"
        except Exception as exc:
            return False, f"claude auth status err: {exc}"
    return True, "oauth_token_present"


def probe_entry(acct_obj: dict) -> tuple[bool, str]:
    import pool as P  # type: ignore

    name = str(acct_obj.get("name") or "")
    key = str(acct_obj.get("key") or acct_obj.get("api_key") or "").strip()
    if key:
        return P.probe_account(acct_obj)
    return _probe_oauth(name)


def _run_claude_browser_oauth(
    acct: str,
    email: str = "",
    *,
    headful: bool = False,
    wait_manual: bool = False,
    timeout_sec: int = 180,
) -> int:
    import pool as P  # type: ignore

    shared_dir = ROOT_DIR / "bots/shared"
    if str(shared_dir) not in sys.path:
        sys.path.insert(0, str(shared_dir))
    from cred_lookup import load_credentials_for_account
    from google_web_sso import (
        build_chrome_context,
        effective_manual_wait_sec,
        ensure_google_sso_seeded_into_profile,
        launch_xvfb_or_env,
        poll_handoff_cmd_file,
        resolve_proxy_for_pool_account,
        run_google_oauth_with_handoff,
        step_google_oauth,
        stop_xvfb,
    )
    try:
        import google_sso_vault as gsv  # type: ignore
    except Exception:
        gsv = None

    cbin = _claude_bin()
    if not Path(cbin).is_file() and not shutil.which(cbin):
        print(f"[{acct}] claude CLI not found: {cbin}", flush=True)
        return 1

    creds = load_credentials_for_account(ROOT_DIR, pool="claude", acct=acct, email=email)
    target_email = str(email or creds.get("raw_email") or creds.get("email") or "").strip()
    proxy_url = resolve_proxy_for_pool_account(ROOT_DIR, "claude", acct, email_hint=target_email)

    home_dir = BOT_DIR / "homes" / acct
    (home_dir / ".claude").mkdir(parents=True, mode=0o700, exist_ok=True)
    c_env = dict(os.environ, HOME=str(home_dir), CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1", BROWSER="/bin/echo")
    if proxy_url:
        c_env["HTTPS_PROXY"] = proxy_url
        c_env["HTTP_PROXY"] = proxy_url
    cmd = [cbin, "auth", "login"]
    if target_email:
        cmd.extend(["--email", target_email])

    proc = subprocess.Popen(cmd, env=c_env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
    auth_url = ""
    dl_u = time.time() + 15
    while time.time() < dl_u and proc.stdout is not None:
        ln = proc.stdout.readline()
        if ln:
            m = re.search(r"https://claude\.ai/oauth/authorize\S+", ln)
            if m:
                auth_url = m.group(0).strip()
                break
        if proc.poll() is not None:
            break

    if not auth_url:
        try:
            proc.terminate()
        except Exception:
            pass
        print(f"[{acct}] Failed to capture Claude OAuth URL", flush=True)
        return 1

    prof_dir = BOT_DIR / "profiles" / acct
    prof_dir.mkdir(parents=True, mode=0o700, exist_ok=True)

    try:
        from patchright.sync_api import sync_playwright
    except ImportError:
        from playwright.sync_api import sync_playwright
    from google_web_sso import warm_sealed_gmail_in_context

    env, headless, xvfb = launch_xvfb_or_env(acct, headful=headful)
    ctx = None
    code_submitted = False

    def _claude_ready(_p: Any = None) -> bool:
        ok_p, _ = _probe_oauth(acct)
        return ok_p

    lease_cm = (
        gsv.google_session_lease(ROOT_DIR, target_email, holder=f"oauth:claude:{acct}", timeout_sec=90.0)
        if (gsv is not None and "@" in target_email)
        else contextlib.nullcontext({"acquired": False})
    )
    try:
        with lease_cm, sync_playwright() as pw:
            seeded, vault_ck = ensure_google_sso_seeded_into_profile(ROOT_DIR, "claude", acct, target_email, prof_dir, proxy_url=proxy_url)
            ctx = build_chrome_context(pw, prof_dir, headless=headless, env=env, proxy_url=proxy_url, locale="en-US")
            if vault_ck:
                try:
                    ctx.add_cookies(vault_ck)
                except Exception:
                    pass
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            if vault_ck and "@" in target_email:
                warm_sealed_gmail_in_context(ROOT_DIR, ctx, page, target_email, pool="claude", acct=acct)
            try:
                page.goto(auth_url, wait_until="domcontentloaded", timeout=35000)
            except Exception:
                pass

            eff_wait = effective_manual_wait_sec(timeout_sec, 180) if wait_manual else max(60, int(timeout_sec or 120))
            deadline = time.time() + eff_wait
            g_clicked = False
            g_state: dict[str, Any] = {"sent_ts": time.time()}
            disp_v = str(env.get("DISPLAY") or ":0").strip() or ":0"
            tgt_v = str(os.environ.get("AIGROUPCHAT_HANDOFF_TARGET") or ("recovery" if disp_v == ":98" else "display0"))
            announced = False

            while time.time() < deadline:
                if _claude_ready():
                    break
                try:
                    pgs = [p for p in ctx.pages if not p.is_closed()]
                except Exception:
                    break
                if not pgs:
                    break
                cp = pgs[-1]
                cu = str(getattr(cp, "url", "") or "").lower()
                poll_handoff_cmd_file(cp, creds, g_state, target_ready_fn=_claude_ready)

                if "accounts.google.com" in cu:
                    if wait_manual:
                        ok_g, rc_g, det_g = run_google_oauth_with_handoff(
                            cp, acct, creds, root=ROOT_DIR,
                            timeout_sec=(0 if int(timeout_sec or 0) <= 0 else max(45, int(deadline - time.time()))),
                            wait_manual=True, is_target_ready=_claude_ready, started_ts=g_state["sent_ts"], disp=disp_v,
                        )
                    else:
                        ok_g, rc_g, det_g = step_google_oauth(
                            cp, acct, creds, root=ROOT_DIR,
                            timeout_sec=min(75, max(25, int(deadline - time.time()))),
                            is_target_ready=_claude_ready, started_ts=g_state["sent_ts"], pause_on_challenge=True, state=g_state,
                        )
                    if ok_g or _claude_ready():
                        break
                    if not wait_manual:
                        print(f"[{acct}] needs_human_verification: Claude Google SSO paused ({det_g})", flush=True)
                        return rc_g or 1

                if not g_clicked and "claude.ai" in cu:
                    for sel in ("button:has-text('Continue with Google')", "button:has-text('Google')"):
                        try:
                            loc = cp.locator(sel).first
                            if loc.count() > 0 and loc.is_visible():
                                loc.click(timeout=3000)
                                g_clicked = True
                                print(f"[{acct}] Clicked Claude Continue with Google...", flush=True)
                                break
                        except Exception:
                            pass

                for btxt in ("Authorize", "Allow", "Continue", "确认", "授权"):
                    try:
                        loc = cp.locator(f"button:has-text('{btxt}')").first
                        if loc.count() > 0 and loc.is_visible():
                            loc.click(timeout=2000)
                            time.sleep(1.5)
                            break
                    except Exception:
                        pass

                if ("oauth/code/callback" in cu or "claude.ai/oauth" in cu) and not code_submitted and proc.stdin is not None:
                    try:
                        code_txt = cp.evaluate("""() => {
                            const pre = document.querySelector('pre, code, input[readonly]');
                            if (pre) return (pre.value || pre.textContent || '').trim();
                            return '';
                        }""")
                        if code_txt and "#" in code_txt and len(code_txt) > 15:
                            proc.stdin.write(code_txt.strip() + "\n")
                            proc.stdin.flush()
                            code_submitted = True
                            print(f"[{acct}] Submitted Claude OAuth authorization code.", flush=True)
                    except Exception:
                        pass

                if wait_manual and not announced and (time.time() - g_state["sent_ts"]) > 12:
                    announced = True
                    print(f"[{acct}] [HANDOFF_REQUIRED] target={tgt_v} display={disp_v} reason=请在画面完成 Claude Google / Cloudflare 验证并点击 Authorize", flush=True)

                time.sleep(0.8)

            if _claude_ready():
                P.record_ok(acct, P.load_config())
                if gsv is not None:
                    try:
                        gsv.wean_third_party_profile_google_cookies(ROOT_DIR, "claude", prof_dir, email=target_email, ctx=ctx, source="oauth_wean:claude")
                    except Exception:
                        pass
                print(f"[{acct}] Claude Gmail OAuth ok (seeded={seeded}).", flush=True)
                return 0
            print(f"[{acct}] needs_human_verification: Claude OAuth did not complete", flush=True)
            return 1
    finally:
        if ctx is not None:
            try:
                ctx.close()
            except Exception:
                pass
        stop_xvfb(xvfb)
        if proc.poll() is None:
            try:
                proc.terminate()
            except Exception:
                pass


def run_login(acct: str, *, mode: str = "auto", email: str = "", headful: bool = False, wait_manual: bool = False, gmail_sso: bool = False, timeout_sec: int = 180) -> int:
    import pool as P  # type: ignore

    cfg = P.load_config()
    acct_obj = P.get_account(acct, cfg)
    if not acct_obj:
        print(f"[{acct}] Error: account not found in bots/claude/config.json", flush=True)
        return 1

    key = str(acct_obj.get("key") or acct_obj.get("api_key") or "").strip()
    if key:
        ok, detail = P.probe_account(acct_obj)
        if ok:
            P.record_ok(acct, cfg)
            print(f"[{acct}] Claude API key verified OK ({detail}).", flush=True)
            return 0
        P.record_error(acct, detail, cfg)
        print(f"[{acct}] Claude API key probe failed: {detail}", flush=True)
        return 1

    ok, detail = _probe_oauth(acct)
    if ok:
        P.record_ok(acct, cfg)
        print(f"[{acct}] Claude OAuth session already valid ({detail}).", flush=True)
        return 0

    target_email = str(email or acct_obj.get("email") or "").strip()
    if gmail_sso or target_email.lower().endswith(("@gmail.com", "@googlemail.com")) or wait_manual or headful:
        return _run_claude_browser_oauth(acct, target_email, headful=headful, wait_manual=wait_manual, timeout_sec=timeout_sec)
    if mode == "auto":
        print(
            f"[{acct}] Claude OAuth 尚未登录且无 API Key。请改用「桌面/人工认证」或 Gmail 固化登录，"
            "或在添加/导入中填入 API Key 或 .claude/.credentials.json。",
            flush=True,
        )
        return 1

    cbin = _claude_bin()
    if not Path(cbin).is_file() and not shutil.which(cbin):
        print(f"[{acct}] claude CLI not found: {cbin}", flush=True)
        return 1

    home_dir = BOT_DIR / "homes" / acct
    (home_dir / ".claude").mkdir(parents=True, mode=0o700, exist_ok=True)
    env = dict(os.environ, HOME=str(home_dir), CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1")
    print(f"[{acct}] Starting isolated `claude auth login` (HOME={home_dir})...", flush=True)
    proc = subprocess.Popen(
        [cbin, "auth", "login"],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )
    deadline = time.time() + max(60, timeout_sec)
    while time.time() < deadline:
        if proc.stdout is not None:
            try:
                line = proc.stdout.readline()
            except Exception:
                line = ""
            if line:
                print(line.rstrip(), flush=True)
        if _oauth_cred_path(acct).is_file():
            ok2, det2 = _probe_oauth(acct)
            if ok2:
                P.record_ok(acct, cfg)
                print(f"[{acct}] Claude OAuth login verified OK ({det2}).", flush=True)
                try:
                    proc.wait(timeout=5)
                except Exception:
                    proc.terminate()
                return 0
        if proc.poll() is not None:
            break
        time.sleep(0.5)

    if proc.poll() is None:
        proc.terminate()
    ok3, det3 = _probe_oauth(acct)
    if ok3:
        P.record_ok(acct, cfg)
        return 0
    print(f"[{acct}] Claude OAuth did not complete: {det3}", flush=True)
    return 1


def main() -> int:
    ap = argparse.ArgumentParser(description="Claude pool login & verification")
    ap.add_argument("--acct", required=True)
    ap.add_argument("--mode", default="auto", choices=("auto", "interactive"))
    ap.add_argument("--email", default="")
    ap.add_argument("--headful", action="store_true")
    ap.add_argument("--wait-manual", action="store_true")
    ap.add_argument("--gmail-sso", action="store_true")
    ap.add_argument("--timeout", type=int, default=180)
    args = ap.parse_args()
    return run_login(args.acct, mode=args.mode, email=args.email, headful=args.headful, wait_manual=args.wait_manual, gmail_sso=args.gmail_sso, timeout_sec=args.timeout)


if __name__ == "__main__":
    raise SystemExit(main())
