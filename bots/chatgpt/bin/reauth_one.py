#!/usr/bin/env python3
"""Re-login one Codex pool account (no phone): codex login + Patchright (email/password/TOTP).

Usage: reauth_one.py <slot> <email>
Writes the new auth.json to /tmp/reauth/<slot>/auth.json only; installing into the pool is a separate step.
Credentials are read from the local redeem file; nothing secret is printed.
"""
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pyotp
from patchright.sync_api import sync_playwright

RAW = Path("/home/ubuntu/ai-group-chat/workspace/redeemed_accounts_raw.json")
CODEX = "/home/ubuntu/.local/bin/codex"
PROXY = "http://127.0.0.1:7890"
WAYFERN = "/home/ubuntu/.local/share/DonutBrowser/binaries/wayfern/156.0.8078.84/chrome"
DONUT_PROFILES = Path("/home/ubuntu/ai-group-chat/chatgpt/chatgpt_donut_profiles")


def creds_for(email: str) -> dict:
    for item in json.loads(RAW.read_text()):
        for acc in item.get("accounts", []):
            if (acc.get("email") or "").strip().lower() == email.lower():
                return acc
    raise SystemExit(f"no credentials for {email}")


def main() -> int:
    slot, email = sys.argv[1], sys.argv[2]
    acc = creds_for(email)
    home = Path(f"/tmp/reauth/{slot}")
    shots = Path(f"/tmp/reauth/shots/{slot}")
    home.mkdir(parents=True, exist_ok=True)
    shots.mkdir(parents=True, exist_ok=True)
    (home / "auth.json").unlink(missing_ok=True)
    env = dict(os.environ, CODEX_HOME=str(home), BROWSER="/bin/true",
               HTTPS_PROXY=PROXY, HTTP_PROXY=PROXY, NO_PROXY="localhost,127.0.0.1")
    proc = subprocess.Popen([CODEX, "login"], env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, bufsize=1)
    url = ""
    deadline = time.time() + 30
    while time.time() < deadline and not url:
        line = proc.stdout.readline()
        m = re.search(r"https://auth\.openai\.com/oauth/authorize\S+", line or "")
        if m:
            url = m.group(0)
    if not url:
        proc.kill()
        print("STEP fail: no login url")
        return 2
    print("STEP login url ready")

    step = 0

    def shot(name: str) -> None:
        nonlocal step
        step += 1
        page.screenshot(path=str(shots / f"{step:02d}_{name}.png"))

    result = "unknown"
    with sync_playwright() as p:
        profile = DONUT_PROFILES / slot / "profile"
        profile.mkdir(parents=True, exist_ok=True)
        ctx = p.chromium.launch_persistent_context(
            str(profile), executable_path=WAYFERN, headless=False, proxy={"server": PROXY},
            locale="en-US", args=["--no-first-run", "--lang=en-US"])
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=60000)
        except Exception as exc:
            print(f"STEP goto: {type(exc).__name__}", flush=True)
        page.wait_for_timeout(8000)
        shot("start")
        for _ in range(20):
            if (home / "auth.json").exists():
                result = "ok"
                break
            try:
                body = (page.inner_text("body", timeout=5000) or "").lower()
            except Exception:
                body = ""
            try:
                print(f"STEP at {page.url.split('?')[0]} title={page.title()!r} body_len={len(body)}", flush=True)
            except Exception:
                pass
            if "phone" in body and ("verify" in body or "number" in body):
                result = "needs_phone"
                shot("phone")
                break
            if "check your inbox" in body or "verification code" in body and "email" in body:
                result = "needs_email_code"
                shot("email_code")
                break
            try:
                email_box = page.locator("input[type=email], input[name=email], input[name=username]")
                pwd_box = page.locator("input[type=password]")
                code_box = page.locator("input[autocomplete=one-time-code], input[name=code], input[inputmode=numeric]")
                if email_box.count() and email_box.first.is_visible() and not email_box.first.input_value():
                    email_box.first.fill(acc["email"])
                    shot("email")
                    page.keyboard.press("Enter")
                elif pwd_box.count() and pwd_box.first.is_visible():
                    pwd_box.first.fill(acc["password"])
                    shot("password")
                    page.keyboard.press("Enter")
                elif code_box.count() and code_box.first.is_visible():
                    code_box.first.fill(pyotp.TOTP(acc["2fa"].replace(" ", "")).now())
                    shot("totp")
                    page.keyboard.press("Enter")
                else:
                    btn = page.get_by_role("button", name=re.compile(r"^(continue|allow|authorize|accept|log in|sign in)", re.I))
                    if btn.count():
                        shot("consent")
                        btn.first.click()
                    else:
                        shot("waiting")
            except Exception as exc:
                print(f"STEP retry: {type(exc).__name__}", flush=True)
            page.wait_for_timeout(4000)
        shot("end")
        ctx.close()
    try:
        proc.wait(timeout=20)
    except subprocess.TimeoutExpired:
        proc.kill()
    if (home / "auth.json").exists():
        result = "ok"
    size = (home / "auth.json").stat().st_size if (home / "auth.json").exists() else 0
    print(f"RESULT {slot} {result} auth_bytes={size} shots={shots}")
    return 0 if result == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
