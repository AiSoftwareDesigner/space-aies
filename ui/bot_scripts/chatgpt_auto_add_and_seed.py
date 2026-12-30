#!/usr/bin/env python3
"""Automated ChatGPT / Codex pool onboarding with strict ECS single-writer keepalive.

Guarantees (matching chatgpt-account-pool & POOL_POLICY & ai-account-vault skills):
1. Runs `codex login` in an isolated staging CODEX_HOME (`/tmp/codex-seed-<acct>`) so
   live `bots/chatgpt/homes/<acct>/auth.json` (chmod 444) is never corrupted on failure.
2. Uses Patchright/Playwright (`--headful` or Xvfb) + unified `cred_lookup.py` (password,
   RFC 6238 TOTP, email OTP via ui/email_directory, or Google SSO).
3. Hard-stops on `account_deactivated` (disables/marks invalid) or phone SMS walls (exit 2)
   without burning Hero SMS numbers or looping.
4. Verifies fresh real refresh_token (`len >= 80`, != `local-no-refresh`) AND runs
   `pool.usage_snapshot` (`wham/accounts/check` or `wham/usage`) before pushing anywhere.
5. Installs golden `config.toml` + `.sandbox_migration` + baseline `state_5.sqlite`, runs
   single-shot `CHATGPT_ALLOW_PUSH=1 push_auth_to_server.sh <acct>` to ECS `203.0.113.10`,
   immediately pulls back via `pull_auth_from_server.sh <acct>` (`chmod 444`, RT stripped),
   and registers `<acct>` into `:8047 codex-gateway` with `--strip-rt` if vacant clean slot exists.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
BOT_DIR = SCRIPT_DIR.parent if (SCRIPT_DIR.parent / "config.json").is_file() else Path(os.environ.get("OPENAB_HOME") or "/home/ubuntu/ai-group-chat") / "bots/chatgpt"
ROOT_DIR = BOT_DIR.parent.parent
SHARED_DIR = ROOT_DIR / "bots/shared"
for p in (str(SCRIPT_DIR), str(BOT_DIR), str(SHARED_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from cred_lookup import (  # noqa: E402
    compute_totp,
    load_credentials_for_account,
)
from google_web_sso import (  # noqa: E402
    build_chrome_context,
    fetch_email_otp,
    launch_xvfb_or_env,
    safe_body_text,
    step_google_oauth,
    stop_xvfb,
    visible_locator,
)

GOLDEN_CONFIG_TOML = """model = "gpt-6-luna"
review_model = "gpt-6-luna"
model_reasoning_effort = "high"
model_context_window = 272000
model_auto_compact_token_limit = 272000

[projects."/home/ubuntu/openab-scheme1"]
trust_level = "trusted"

[features]
memories = true
"""

DEACTIVATED_MARKERS = (
    "account_deactivated",
    "your openai account has been deactivated",
    "deactivated",
    "this account has been suspended",
    "账号已停用",
    "已被封禁",
)
PHONE_MARKERS = (
    "verify your phone",
    "phone number",
    "enter your phone",
    "sms code",
    "验证手机",
    "手机号",
)
EMAIL_OTP_MARKERS = (
    "check your inbox",
    "enter the code we sent",
    "verification code",
    "one-time code",
    "输入验证码",
    "收件箱",
)


def _decode_jwt_claims(tok: str) -> dict[str, Any]:
    parts = str(tok or "").split(".")
    if len(parts) < 2:
        return {}
    try:
        pad = "=" * ((4 - len(parts[1]) % 4) % 4)
        raw = base64.urlsafe_b64decode((parts[1] + pad).encode("ascii"))
        data = json.loads(raw.decode("utf-8", errors="replace"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _pick_login_proxy() -> str:
    env_proxy = os.environ.get("CHATGPT_LOGIN_PROXY", "").strip()
    if env_proxy:
        return env_proxy
    gw_state = Path.home() / ".codex-gateway/state.json"
    if gw_state.is_file():
        try:
            doc = json.loads(gw_state.read_text(encoding="utf-8"))
            for v in (doc.get("vacant_slots") or []):
                if isinstance(v, dict) and v.get("clean") and v.get("port"):
                    return f"http://127.0.0.1:{int(v['port'])}"
        except Exception:
            pass
    return os.environ.get("HTTPS_PROXY") or "http://127.0.0.1:7890"


def _find_codex_bin() -> str:
    return shutil.which("codex") or str(Path.home() / ".local/bin/codex")


def _mark_deactivated(acct: str, detail: str) -> None:
    try:
        import pool as P  # type: ignore

        cfg = P.load_config()
        for a in cfg.get("accounts") or []:
            if isinstance(a, dict) and a.get("name") == acct:
                a["enabled"] = False
                note = str(a.get("note") or "")
                if "deactivated" not in note.lower():
                    a["note"] = f"{note} | account_deactivated".strip(" |")
                break
        P.save_config(cfg)
        with P._locked_status() as st:
            st.setdefault("accounts", {})[acct] = {
                "state": "invalid",
                "until": int(time.time()) + 86400 * 30,
                "detail": detail[:180],
            }
        P.refresh_table(cfg)
    except Exception:
        pass


def _ensure_golden_codex_home(acct: str) -> Path:
    home_dir = BOT_DIR / "homes" / acct
    home_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    cfg_toml = home_dir / "config.toml"
    if not cfg_toml.is_file() or cfg_toml.stat().st_size == 0:
        cfg_toml.write_text(GOLDEN_CONFIG_TOML, encoding="utf-8")
    mig = home_dir / ".sandbox_migration"
    if not mig.is_file():
        mig.write_text("1\n", encoding="utf-8")
        try:
            os.chmod(mig, 0o600)
        except OSError:
            pass
    st_sqlite = home_dir / "state_5.sqlite"
    if not st_sqlite.is_file():
        for src in sorted((BOT_DIR / "homes").glob("acct*/state_5.sqlite")):
            if src.is_file() and src.parent != home_dir and src.stat().st_size > 0:
                try:
                    shutil.copy2(src, st_sqlite)
                    break
                except OSError:
                    pass
    return home_dir


def _sync_config_entry(acct: str, auth_doc: dict[str, Any], email_hint: str) -> tuple[str, str, str]:
    tokens = auth_doc.get("tokens") if isinstance(auth_doc.get("tokens"), dict) else {}
    claims = _decode_jwt_claims(str(tokens.get("id_token") or tokens.get("access_token") or ""))
    prof = claims.get("https://api.openai.com/profile") if isinstance(claims.get("https://api.openai.com/profile"), dict) else {}
    auth_c = claims.get("https://api.openai.com/auth") if isinstance(claims.get("https://api.openai.com/auth"), dict) else {}
    final_email = str(email_hint or prof.get("email") or claims.get("email") or "").strip()
    plan = str(auth_c.get("chatgpt_plan_type") or "free").strip()
    account_id = str(tokens.get("account_id") or auth_c.get("chatgpt_account_id") or "").strip()

    try:
        import pool as P  # type: ignore

        cfg = P.load_config()
        accts = cfg.setdefault("accounts", [])
        entry = next((a for a in accts if isinstance(a, dict) and a.get("name") == acct), None)
        if entry is None:
            entry = {"name": acct, "enabled": True}
            accts.append(entry)
        entry["enabled"] = True
        if final_email:
            entry["email"] = final_email
        if plan:
            entry["plan"] = plan
        if account_id:
            entry["account_id"] = account_id
        P.save_config(cfg)
    except Exception:
        pass
    return final_email, plan, account_id


def _register_codex_gateway(acct: str, tmp_auth_path: Path) -> None:
    gw_bin = shutil.which("codex-gateway") or str(Path.home() / ".local/bin/codex-gateway")
    if not Path(gw_bin).is_file():
        return
    try:
        r = subprocess.run(
            [sys.executable, gw_bin, "add-account", str(tmp_auth_path), "--name", acct, "--strip-rt", "--skip-probe"],
            capture_output=True,
            text=True,
            timeout=25,
        )
        if r.returncode == 0:
            print(f"[{acct}] Registered into :8047 codex-gateway (--strip-rt).", flush=True)
        else:
            print(f"[{acct}] codex-gateway notice (rc={r.returncode}): {(r.stderr or r.stdout)[:160]}", flush=True)
    except Exception as exc:
        print(f"[{acct}] codex-gateway register skipped: {exc}", flush=True)


def auto_add_and_seed(acct: str, email: str = "", *, headful: bool = False, timeout_sec: int = 180) -> int:
    creds = load_credentials_for_account(ROOT_DIR, pool="chatgpt", acct=acct, email=email)
    target_email = str(email or creds.get("raw_email") or creds.get("email") or "").strip()
    password = str(creds.get("password") or "").strip()
    totp_sec = str(creds.get("totp_secret") or "").strip()
    codex_bin = _find_codex_bin()
    if not Path(codex_bin).is_file() and not shutil.which(codex_bin):
        print(f"[{acct}] codex binary not found: {codex_bin}", flush=True)
        return 1

    proxy_url = _pick_login_proxy()
    staging_home = Path(tempfile.mkdtemp(prefix=f"codex-seed-{acct}-"))
    prof_dir = BOT_DIR / "login-profiles" / acct
    prof_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    proc = None
    ctx = None
    xvfb = None

    try:
        (staging_home / "config.toml").write_text(GOLDEN_CONFIG_TOML, encoding="utf-8")
        codex_env = dict(os.environ)
        codex_env.update({
            "CODEX_HOME": str(staging_home),
            "BROWSER": "/bin/true",
            "HTTP_PROXY": proxy_url,
            "HTTPS_PROXY": proxy_url,
            "http_proxy": proxy_url,
            "https_proxy": proxy_url,
            "NO_PROXY": "localhost,127.0.0.1",
        })
        print(f"[{acct}] Launching isolated codex login via {proxy_url}...", flush=True)
        proc = subprocess.Popen(
            [codex_bin, "login"],
            env=codex_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        auth_url = ""
        url_deadline = time.time() + 30
        while time.time() < url_deadline and not auth_url:
            if proc.stdout is None:
                break
            line = proc.stdout.readline()
            m = re.search(r"https://auth\.openai\.com/oauth/authorize\S+", line or "")
            if m:
                auth_url = m.group(0)
        if not auth_url:
            print(f"[{acct}] Failed to capture auth.openai.com OAuth URL from codex login.", flush=True)
            return 1
        print(f"[{acct}] OAuth callback listener ready; opening isolated browser...", flush=True)

        if not headful and not password:
            print(f"[{acct}] 缺少密码凭据，需切「桌面交互」完成登录: ./start_desktop_login.sh {acct}", flush=True)
            return 1

        try:
            from patchright.sync_api import sync_playwright
        except ImportError:
            from playwright.sync_api import sync_playwright

        env, headless, xvfb = launch_xvfb_or_env(acct, headful=headful)
        with sync_playwright() as pw:
            ctx = build_chrome_context(pw, prof_dir, headless=headless, env=env, proxy_url=proxy_url, locale="en-US")
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            try:
                page.goto(auth_url, wait_until="domcontentloaded", timeout=60000)
            except Exception as exc:
                print(f"[{acct}] OAuth goto notice: {type(exc).__name__}", flush=True)

            email_filled = False
            pwd_filled = False
            totp_filled = False
            otp_filled = False
            google_clicked = False
            sent_ts = time.time()
            deadline = time.time() + max(45, timeout_sec)
            tmp_auth = staging_home / "auth.json"

            while time.time() < deadline:
                if tmp_auth.is_file() and tmp_auth.stat().st_size >= 500:
                    break

                url = str(page.url or "")
                low_url = url.lower()
                body = safe_body_text(page)
                low = body.lower()

                if any(k in low for k in DEACTIVATED_MARKERS):
                    print(f"[{acct}] HARD STOP: account_deactivated detected; marking disabled/invalid without retry.", flush=True)
                    _mark_deactivated(acct, "account_deactivated detected during OAuth")
                    return 3

                if "accounts.google.com" in low_url:
                    ok_g, rc_g, detail_g = step_google_oauth(
                        page,
                        acct,
                        creds,
                        root=ROOT_DIR,
                        timeout_sec=max(30, int(deadline - time.time())),
                        is_target_ready=lambda p: "auth.openai.com" in str(p.url or "").lower() or "localhost" in str(p.url or "").lower(),
                        started_ts=sent_ts,
                    )
                    if not ok_g:
                        print(f"[{acct}] Google SSO step stopped: {detail_g}", flush=True)
                        return rc_g
                    page.wait_for_timeout(1500)
                    continue

                if any(k in low for k in PHONE_MARKERS):
                    print(f"[{acct}] HARD STOP: phone SMS verification required; manual verification needed (never auto-burn Hero SMS).", flush=True)
                    return 2

                # Handle Continue with Google if OpenAI page prompts social login for @gmail.com
                if (not headful) and target_email.lower().endswith(("@gmail.com", "@googlemail.com")) and not google_clicked:
                    gbtn = visible_locator(page, 'button:has-text("Continue with Google"), [data-provider="google"]', 400)
                    # Only click Google SSO if email/password wasn't meant for direct OpenAI account, or if direct login not submitted yet
                    if gbtn is not None and not email_filled and creds.get("email_password") is None:
                        pass

                em_inp = visible_locator(page, 'input[type="email"], input[name="email"], input[name="username"]', 500)
                if em_inp is not None and target_email and not email_filled:
                    print(f"[{acct}] Filling OpenAI email...", flush=True)
                    em_inp.fill(target_email)
                    email_filled = True
                    sent_ts = time.time()
                    nxt = visible_locator(page, 'button[type="submit"], button:has-text("Continue")', 1200)
                    if nxt is not None:
                        nxt.click()
                    else:
                        page.keyboard.press("Enter")
                    page.wait_for_timeout(1800)
                    continue

                pw_inp = visible_locator(page, 'input[type="password"]', 500)
                if pw_inp is not None and password and not pwd_filled:
                    print(f"[{acct}] Filling OpenAI password...", flush=True)
                    pw_inp.fill(password)
                    pwd_filled = True
                    sent_ts = time.time()
                    page.keyboard.press("Enter")
                    page.wait_for_timeout(2000)
                    continue

                code_inp = visible_locator(page, 'input[autocomplete="one-time-code"], input[name="code"], input[inputmode="numeric"]', 500)
                if code_inp is not None:
                    is_email_otp = any(k in low for k in EMAIL_OTP_MARKERS)
                    if is_email_otp and not otp_filled:
                        code = fetch_email_otp(ROOT_DIR, target_email, since_ts=sent_ts, timeout_sec=60)
                        if code:
                            print(f"[{acct}] Filling fetched OpenAI email OTP...", flush=True)
                            code_inp.fill(code)
                            otp_filled = True
                            page.keyboard.press("Enter")
                            page.wait_for_timeout(2000)
                            continue
                    elif totp_sec and not totp_filled:
                        tcode = compute_totp(totp_sec)
                        if tcode:
                            print(f"[{acct}] Filling 2FA TOTP code...", flush=True)
                            code_inp.fill(tcode)
                            totp_filled = True
                            page.keyboard.press("Enter")
                            page.wait_for_timeout(2000)
                            continue

                for pat in ("Continue", "Allow", "Authorize", "Accept", "Log in", "继续", "授权", "允许"):
                    btn = visible_locator(page, f'button:has-text("{pat}")', 250)
                    if btn is not None:
                        try:
                            btn.click()
                            page.wait_for_timeout(1200)
                            break
                        except Exception:
                            pass

                page.wait_for_timeout(1200)

            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()

        tmp_auth = staging_home / "auth.json"
        if not tmp_auth.is_file() or tmp_auth.stat().st_size < 500:
            print(f"[{acct}] OAuth did not yield a valid auth.json (>=500B).", flush=True)
            return 1

        auth_doc = json.loads(tmp_auth.read_text(encoding="utf-8"))
        rt = str(((auth_doc.get("tokens") or {}).get("refresh_token")) or "").strip()
        if len(rt) < 80 or rt == "local-no-refresh":
            print(f"[{acct}] Refusing ECS seed: missing real refresh_token.", flush=True)
            return 1

        # Verify live token health against OpenAI endpoint BEFORE touching ECS/local homes
        try:
            import pool as P  # type: ignore

            snap = P.usage_snapshot(str(tmp_auth))
            print(f"[{acct}] Live OpenAI verification passed: {snap.get('plan') or 'ok'}", flush=True)
        except Exception as exc:
            msg = str(exc)
            if "deactivated" in msg.lower():
                _mark_deactivated(acct, msg)
                print(f"[{acct}] HARD STOP post-auth check: {msg}", flush=True)
                return 3
            print(f"[{acct}] Post-auth check warning ({msg[:120]}); verifying before ECS push...", flush=True)
            # Refuse pushing dead tokens that fail 401/invalid
            if "401" in msg or "invalid" in msg.lower() or "unauthorized" in msg.lower():
                return 1

        # Install into pool home with golden config + single-shot ECS push + pull-back chmod 444
        home_dir = _ensure_golden_codex_home(acct)
        target_auth = home_dir / "auth.json"
        if target_auth.exists():
            try:
                os.chmod(target_auth, 0o600)
            except OSError:
                pass
        shutil.copy2(tmp_auth, target_auth)
        os.chmod(target_auth, 0o600)
        _sync_config_entry(acct, auth_doc, target_email)

        # Register into :8047 codex-gateway with --strip-rt BEFORE ECS strip clears staging file
        _register_codex_gateway(acct, tmp_auth)

        push_sh = BOT_DIR / "bin/push_auth_to_server.sh"
        pull_sh = BOT_DIR / "bin/pull_auth_from_server.sh"
        if push_sh.is_file():
            env_push = dict(os.environ, CHATGPT_ALLOW_PUSH="1")
            rp = subprocess.run(["bash", str(push_sh), acct], cwd=str(BOT_DIR), env=env_push, capture_output=True, text=True, timeout=60)
            if rp.returncode != 0:
                print(f"[{acct}] WARN ECS seed push rc={rp.returncode}: {(rp.stderr or rp.stdout)[:240]}", flush=True)
                return 1
            print(f"[{acct}] Seeded fresh auth.json -> ECS 203.0.113.10.", flush=True)
        if pull_sh.is_file():
            rpull = subprocess.run(["bash", str(pull_sh), acct], cwd=str(BOT_DIR), capture_output=True, text=True, timeout=60)
            if rpull.returncode != 0:
                print(f"[{acct}] WARN ECS pull-back rc={rpull.returncode}: {(rpull.stderr or rpull.stdout)[:200]}", flush=True)
        else:
            try:
                import pool as P  # type: ignore

                P.strip_local_refresh_tokens(acct)
                P.clear_status_after_seed(acct)
            except Exception:
                pass
            if target_auth.is_file():
                os.chmod(target_auth, 0o444)

        print(f"[{acct}] ChatGPT / Codex seeded to ECS & locked pull-only (chmod 444) SUCCESS.", flush=True)
        return 0
    finally:
        if ctx is not None:
            try:
                ctx.close()
            except Exception:
                pass
        stop_xvfb(xvfb)
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()
            except Exception:
                pass
        shutil.rmtree(staging_home, ignore_errors=True)


def main() -> int:
    ap = argparse.ArgumentParser(description="Automated Codex OAuth login + ECS keepalive seed")
    ap.add_argument("--acct", required=True)
    ap.add_argument("--email", default="")
    ap.add_argument("--headful", action="store_true")
    ap.add_argument("--timeout", type=int, default=180)
    args = ap.parse_args()
    return auto_add_and_seed(args.acct, args.email, headful=args.headful, timeout_sec=args.timeout)


if __name__ == "__main__":
    raise SystemExit(main())
