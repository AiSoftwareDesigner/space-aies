#!/usr/bin/env python3
"""Password login for ChatGPT Web pool; handles Google OAuth redirect."""
from __future__ import annotations
import json, os, sys, time
from pathlib import Path

DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DIR))
import web

HOME = "https://chatgpt.com/"
AUTH = "https://chatgpt.com/auth/login"
PASS_FILE = DIR / "state" / "web_login_password"


def email_for(acct: str) -> str:
    ep = DIR / "profiles" / f"{acct}.email"
    if ep.exists():
        return ep.read_text().strip().splitlines()[0].strip()
    cfg = json.loads((DIR / "config.json").read_text())
    for a in cfg.get("accounts", []):
        if a.get("name") == acct:
            return (a.get("email") or a.get("note") or "").split()[0]
    raise SystemExit(f"no email for {acct}")


def password() -> str:
    pw = PASS_FILE.read_text().strip()
    if not pw:
        raise SystemExit("empty password file")
    return pw


def shot(page, name):
    try:
        page.screenshot(path=str(DIR / "state" / name), full_page=True)
    except Exception:
        pass


def safe_url(page):
    try:
        return page.url or ""
    except Exception:
        return ""


def click_first(page, selectors, timeout=8000):
    for sel in selectors:
        try:
            loc = page.locator(sel).first
            if loc.count() == 0:
                continue
            if loc.is_visible(timeout=1500):
                loc.click(timeout=timeout)
                return sel
        except Exception:
            continue
    return None


def fill_first(page, selectors, value, timeout=10000):
    for sel in selectors:
        try:
            loc = page.locator(sel).first
            if loc.count() == 0:
                continue
            if loc.is_visible(timeout=2000):
                loc.click(timeout=2000)
                try:
                    loc.fill("", timeout=2000)
                except Exception:
                    pass
                loc.fill(value, timeout=timeout)
                return sel
        except Exception:
            continue
    return None


def wait_url_contains(page, parts, timeout=30):
    end = time.time() + timeout
    while time.time() < end:
        u = safe_url(page)
        if any(p in u for p in parts):
            return u
        time.sleep(0.4)
    return safe_url(page)


def dismiss_cookies(page):
    click_first(page, [
        'button:has-text("全部接受")',
        'button:has-text("拒绝非必要 Cookie")',
        'button:has-text("Accept all")',
        'button:has-text("Reject non-essential")',
    ], timeout=2500)


def already_ok(c):
    try:
        st, box, snap = c.open()
        print(f"open status={st} url={snap.get('url')}", flush=True)
        return st == "ok"
    except Exception as e:
        print(f"open err {e}", flush=True)
        return False


def wait_stable(page, seconds=1.0):
    time.sleep(seconds)
    try:
        page.wait_for_load_state("domcontentloaded", timeout=15000)
    except Exception:
        pass


def fill_google(page, email, pw):
    wait_stable(page, 1.5)
    print(f"google url={safe_url(page)}", flush=True)
    # email / identifier step
    if fill_first(page, [
        'input[type="email"]',
        'input[name="identifier"]',
        '#identifierId',
    ], email):
        click_first(page, [
            '#identifierNext',
            'button:has-text("Next")',
            'button:has-text("下一步")',
            'button:has-text("继续")',
        ])
        wait_stable(page, 2.5)
        print(f"after identifier url={safe_url(page)}", flush=True)
    # password
    for _ in range(15):
        if fill_first(page, [
            'input[type="password"]',
            'input[name="Passwd"]',
            'input[name="password"]',
            'input[autocomplete="current-password"]',
        ], pw):
            click_first(page, [
                '#passwordNext',
                'button:has-text("Next")',
                'button:has-text("下一步")',
                'button:has-text("继续")',
            ])
            wait_stable(page, 3)
            print(f"after password url={safe_url(page)}", flush=True)
            return True
        # challenge interstitial?
        click_first(page, [
            'button:has-text("Try another way")',
            'button:has-text("尝试其他方式")',
            'div[role="link"]:has-text("password")',
        ], timeout=1500)
        time.sleep(1)
    print("google password field missing", flush=True)
    shot(page, "login-fail-google-pw.png")
    return False


def fill_openai_email(page, email):
    dismiss_cookies(page)
    wait_stable(page, 0.8)
    if not fill_first(page, [
        'input[name="username"]',
        'input[type="email"]',
        'input[autocomplete="username"]',
    ], email):
        return False
    click_first(page, [
        'button[type="submit"]:has-text("继续")',
        'button[type="submit"]:has-text("Continue")',
        'form button[type="submit"]',
    ])
    return True


def do_login(acct: str) -> int:
    email = email_for(acct)
    pw = password()
    print(f"[{acct}] auto login for {email}", flush=True)
    os.environ.setdefault("CHATGPTWEB_USE_CHROME", "1")
    os.environ.setdefault("DISPLAY", ":0")
    c = web.ChatGPT(acct, mode="headful")
    try:
        c.start(headful=True)
        page = c.page
        page.goto(HOME, timeout=90000)
        wait_stable(page, 2)
        if already_ok(c):
            print(f"[{acct}] already ok", flush=True)
            return 0
        page.goto(AUTH, timeout=90000)
        wait_stable(page, 2)
        dismiss_cookies(page)
        if not fill_openai_email(page, email):
            print(f"[{acct}] no email field url={safe_url(page)}", flush=True)
            shot(page, f"login-fail-{acct}-email.png")
            return 1
        # wait for either google or password
        u = wait_url_contains(page, ["accounts.google.com", "auth.openai.com", "password"], timeout=25)
        print(f"post-email url={u}", flush=True)
        wait_stable(page, 1.5)
        u = safe_url(page)
        if "accounts.google.com" in u:
            if not fill_google(page, email, pw):
                return 1
        else:
            # OpenAI password
            if not fill_first(page, [
                'input[type="password"]',
                'input[name="password"]',
                'input[autocomplete="current-password"]',
            ], pw):
                # maybe redirected late to google
                wait_stable(page, 2)
                u = safe_url(page)
                if "accounts.google.com" in u:
                    if not fill_google(page, email, pw):
                        return 1
                else:
                    print(f"[{acct}] no password field url={u}", flush=True)
                    shot(page, f"login-fail-{acct}-pw.png")
                    return 1
            else:
                click_first(page, [
                    'button[type="submit"]',
                    'button:has-text("Continue")',
                    'button:has-text("继续")',
                    'button:has-text("Log in")',
                ])
        # consent / land
        end = time.time() + 90
        while time.time() < end:
            click_first(page, [
                'button:has-text("Continue")',
                'button:has-text("继续")',
                'button:has-text("Allow")',
                'button:has-text("允许")',
                'div[role="button"]:has-text("Continue")',
            ], timeout=1500)
            if already_ok(c):
                print(f"[{acct}] login ok", flush=True)
                return 0
            time.sleep(2)
        print(f"[{acct}] timeout url={safe_url(page)}", flush=True)
        shot(page, f"login-fail-{acct}-timeout.png")
        return 3
    except Exception as e:
        print(f"[{acct}] error: {e}", flush=True)
        try:
            shot(c.page, f"login-fail-{acct}-exc.png")
        except Exception:
            pass
        return 1
    finally:
        try:
            c.close()
        except Exception:
            pass


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(f"usage: {sys.argv[0]} <acct>")
        sys.exit(1)
    sys.exit(do_login(sys.argv[1]))
