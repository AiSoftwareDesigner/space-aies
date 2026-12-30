#!/usr/bin/env python3
"""Codex re-login for one pool slot through its Donut Wayfern profile (CDP AX + Input; no Runtime.evaluate).

Usage: reauth_codex_wayfern.py <slot> <email> [port]
New auth.json lands in /tmp/reauth/<slot>/auth.json; installing into the pool is a separate step.
Secrets are read from the local redeem file and never printed.
"""
from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

os.environ["DISPLAY"] = os.environ.get("REAUTH_DISPLAY", ":99")
sys.path.insert(0, "/home/ubuntu/ai-group-chat/chatgpt/state")
import pyotp  # noqa: E402
import rotate_one_donut_wayfern as rw  # noqa: E402

RAW = Path("/home/ubuntu/ai-group-chat/workspace/redeemed_accounts_raw.json")
CODEX = "/home/ubuntu/.local/bin/codex"


def creds_for(email: str) -> dict:
    for item in json.loads(RAW.read_text()):
        for acc in item.get("accounts", []):
            if (acc.get("email") or "").strip().lower() == email.lower():
                return acc
    rot = json.loads(rw.ROT_PATH.read_text()) if rw.ROT_PATH.exists() else {}
    for acc in (rot.get("accounts") or {}).values():
        if (acc.get("email") or "").strip().lower() == email.lower():
            return {"email": acc["email"], "password": acc.get("old_password") or "",
                    "2fa": acc.get("totp_secret") or ""}
    raise SystemExit(f"no credentials for {email}")


def blob(hits) -> str:
    return " | ".join(n.lower() for _, n, _ in hits)


def textbox(hits, *needles):
    for r, n, bid in hits:
        if r.lower() in ("textbox", "searchbox") and bid and any(k in n.lower() for k in needles):
            return bid
    return None


# EN + ES + PT + ZH labels used by auth.openai.com locale variants
EMAIL_NEEDLES = ("email", "e-mail", "correo", "e-mail", "邮箱", "邮")
PWD_NEEDLES = ("password", "contraseña", "contrasena", "senha", "密码", "口令")
CODE_NEEDLES = ("code", "one-time", "código", "codigo", "验证码", "otp")
CONTINUE_LABS = ("Continue", "Continuar", "Continua", "继续", "下一步", "Next")
LOGIN_LABS = ("Log in", "Sign in", "登录", "Iniciar sesión", "Entrar", "Acceder")
CONSENT_LABS = ("Continue", "Continuar", "Allow", "Authorize", "Accept", "Permitir", "Aceptar", "授权", "允许")
WELCOME_MARKERS = (
    "welcome back",
    "te damos la bienvenida",
    "bienvenida de nuevo",
    "bem-vindo",
    "bem vindo",
    "欢迎回来",
    "choose an account",
)


def main() -> int:
    slot, email = sys.argv[1], sys.argv[2]
    port = int(sys.argv[3]) if len(sys.argv) > 3 else 9631
    acc = creds_for(email)
    home = Path(f"/tmp/reauth/{slot}")
    home.mkdir(parents=True, exist_ok=True)
    (home / "auth.json").unlink(missing_ok=True)
    env = dict(os.environ, CODEX_HOME=str(home), BROWSER="/bin/true",
               HTTPS_PROXY=rw.PROXY, HTTP_PROXY=rw.PROXY, NO_PROXY="localhost,127.0.0.1")
    login = subprocess.Popen([CODEX, "login"], env=env, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, text=True, bufsize=1)
    url = ""
    end = time.time() + 30
    while time.time() < end and not url:
        m = re.search(r"https://auth\.openai\.com/oauth/authorize\S+", login.stdout.readline() or "")
        url = m.group(0) if m else ""
    if not url:
        login.kill()
        print("RESULT", slot, "fail_no_login_url")
        return 2

    browser = rw.launch(slot, port)
    result = "unknown"
    try:
        for _ in range(75):
            try:
                tabs = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=2))
                if any(t.get("type") == "page" and t.get("webSocketDebuggerUrl") for t in tabs):
                    break
            except Exception:
                pass
            time.sleep(0.4)
        cdp = rw.Cdp(port, Path(f"/tmp/reauth/shots/{slot}"))
        cdp.navigate(url, 6)
        did = {"email": 0, "password": 0, "totp": 0, "consent": 0}
        for i in range(40):
            if (home / "auth.json").exists():
                result = "ok"
                break
            if login.poll() is not None and not (home / "auth.json").exists():
                result = f"codex_login_exited_{login.returncode}"
                break
            try:
                hits = cdp.ax()
            except Exception as exc:
                print("STEP ax_error", type(exc).__name__, flush=True)
                time.sleep(3)
                continue
            b = blob(hits)
            cdp.shot(f"s{i:02d}")
            if "localhost:1455" in b or "signed in to codex" in b or "you may now close" in b:
                time.sleep(3)
                continue
            if "security verification" in b or "just a moment" in b:
                import mfa_rotate_one as mr
                mr.cloudflare(cdp)
                print("STEP cloudflare", flush=True)
                time.sleep(5)
                continue
            if "phone number" in b or "verify your phone" in b:
                result = "needs_phone"
                break
            if "check your inbox" in b or ("email" in b and "verification code" in b and "authenticator" not in b):
                result = "needs_email_code"
                break
            if "account has been deactivated" in b or ("deactivated" in b and "account" in b):
                result = "account_deactivated"
                break
            if "session has ended" in b or "会话已结束" in b:
                # Consent interstitial: click Log in / 登录 and continue OAuth
                clicked = False
                for lab in (*LOGIN_LABS, *CONTINUE_LABS):
                    if cdp.click("button", lab):
                        print("STEP session_ended_login", lab, flush=True)
                        clicked = True
                        break
                if not clicked:
                    for lab in LOGIN_LABS:
                        if cdp.click("link", lab):
                            print("STEP session_ended_login_link", lab, flush=True)
                            clicked = True
                            break
                if not clicked:
                    result = "session_ended_no_login_btn"
                    break
                time.sleep(4)
                continue
            bid_email = textbox(hits, *EMAIL_NEEDLES)
            bid_pwd = textbox(hits, *PWD_NEEDLES)
            bid_code = textbox(hits, *CODE_NEEDLES)
            totp_page = any(
                k in b
                for k in (
                    "authenticator",
                    "authentication code",
                    "one-time",
                    "enter code",
                    "autenticación",
                    "autenticacion",
                    "aplicación de autenticación",
                    "codigo de autenticacion",
                    "código",
                    "codigo",
                    "verificación",
                    "verificacion",
                    "验证码",
                    "mfa",
                )
            )
            # Spanish MFA often only exposes textbox "Código" — treat any code box on MFA URL/blob as TOTP
            if bid_code and not totp_page and ("código" in b or "codigo" in b or "code" in b):
                totp_page = True
            if bid_code and totp_page:
                if did["totp"] >= 2:
                    result = "totp_rejected"
                    break
                cdp.click_bid(bid_code)
                cdp.type_text(pyotp.TOTP(acc["2fa"].replace(" ", "").upper()).now())
                did["totp"] += 1
                print("STEP totp", flush=True)
                for lab in (*CONTINUE_LABS, "Verify", "Submit", "Verificar", "Confirmar"):
                    if cdp.click("button", lab):
                        break
            elif bid_pwd:
                if did["password"] >= 2:
                    result = "password_rejected"
                    break
                cdp.click_bid(bid_pwd)
                cdp.type_text(acc["password"])
                did["password"] += 1
                print("STEP password", flush=True)
                for lab in (*CONTINUE_LABS, *LOGIN_LABS):
                    if cdp.click("button", lab):
                        break
            elif bid_email and did["email"] < 2:
                cdp.click_bid(bid_email)
                cdp.type_text(acc["email"])
                did["email"] += 1
                print("STEP email", flush=True)
                clicked = False
                for lab in CONTINUE_LABS:
                    if cdp.click("button", lab):
                        clicked = True
                        break
                if not clicked:
                    print("STEP email_no_continue_btn", flush=True)
            elif any(m in b for m in WELCOME_MARKERS):
                # Click saved account chip (email/name), not "Use another account"
                clicked = False
                email_l = (acc.get("email") or "").lower()
                local = email_l.split("@")[0] if email_l else ""
                for r, n, bid in hits:
                    nl = (n or "").lower()
                    if not bid:
                        continue
                    if email_l and email_l in nl:
                        cdp.click_bid(bid); clicked=True; print("STEP welcome_account_email", flush=True); break
                    if local and local in nl and "@" in nl:
                        cdp.click_bid(bid); clicked=True; print("STEP welcome_account_local", flush=True); break
                if not clicked:
                    for r, n, bid in hits:
                        rl=(r or "").lower(); nl=(n or "").lower()
                        if bid and rl in ("button","link","cell","generic") and ("@" in nl) and "another" not in nl and "create" not in nl and "otra" not in nl:
                            cdp.click_bid(bid); clicked=True; print("STEP welcome_account_chip", n[:60], flush=True); break
                # Spanish/PT welcome often is just email textbox (no chip) — fall through to email fill next loop
                if not clicked and bid_email:
                    cdp.click_bid(bid_email)
                    cdp.type_text(acc["email"])
                    did["email"] += 1
                    print("STEP welcome_email_fill", flush=True)
                    for lab in CONTINUE_LABS:
                        if cdp.click("button", lab):
                            break
                    clicked = True
                if not clicked:
                    # last resort: Continuar on empty form so locale pages don't spin forever
                    for lab in CONTINUE_LABS:
                        if cdp.click("button", lab):
                            print("STEP welcome_continue", lab, flush=True)
                            clicked = True
                            break
                if not clicked:
                    print("STEP welcome_back_no_chip", (b[:160] or ""), flush=True)
            else:
                clicked = False
                for lab in CONSENT_LABS:
                    if cdp.click("button", lab):
                        did["consent"] += 1
                        print("STEP consent", lab, flush=True)
                        clicked = True
                        break
                if not clicked:
                    print("STEP waiting", (b[:160] or "(empty)"), flush=True)
            time.sleep(5)
        try:
            login.wait(timeout=20)
        except subprocess.TimeoutExpired:
            pass
    finally:
        try:
            os.killpg(browser.pid, signal.SIGTERM)
        except Exception:
            pass
        if login.poll() is None:
            login.kill()
    if (home / "auth.json").exists():
        result = "ok"
    size = (home / "auth.json").stat().st_size if (home / "auth.json").exists() else 0
    print("RESULT", slot, result, f"auth_bytes={size}")
    return 0 if result == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
