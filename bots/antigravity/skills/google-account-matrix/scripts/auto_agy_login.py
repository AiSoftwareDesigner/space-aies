#!/usr/bin/env python3
"""Automated Google OAuth Login and Enrollment Engine for Antigravity (agy).
Uses Playwright with anti-detection evasions, TOTP dynamic code generation,
recovery email handling, and automatic PTY code injection.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import urllib.parse as up
import requests

import builtins
import functools
builtins.print = functools.partial(builtins.print, flush=True)

try:
    sys.stdout.reconfigure(line_buffering=True)
except Exception:
    pass

DIR = os.path.dirname(os.path.abspath(__file__))
AGY_DIR = "/home/ubuntu/ai-group-chat/agy"
if AGY_DIR not in sys.path:
    sys.path.insert(0, AGY_DIR)
DB_PATH = "/home/ubuntu/ai-group-chat/agy/skills/google-account-matrix/data/google_accounts_database.json"

def _ensure_login_proxies() -> None:
    """Run agy/ensure_login_proxies.sh so Clash CF-OK + google_connect :8899
    (+ optional IPRoyal :18899 when AGY_RESIDENTIAL=1) match telephone-code SOP.
    Does not invent beyond ensure_login_proxies.sh / SOP_RESIDENTIAL_IP_ACCOUNT_LOGIN.md.
    """
    script = os.path.join(DIR, "ensure_login_proxies.sh")
    if not os.path.isfile(script):
        return
    try:
        subprocess.run(["bash", script], check=False, timeout=45)
    except Exception as e:
        print(f"[!] ensure_login_proxies: {e}")

def _chrome_proxy() -> str:
    # Prefer AGY_CHROME_PROXY (set by ensure_login_proxies); fall back AGY_PROXY / Clash.
    return (
        os.environ.get("AGY_CHROME_PROXY")
        or os.environ.get("AGY_PROXY")
        or "http://127.0.0.1:7890"
    ).strip()

PROXY = _chrome_proxy()  # may be refreshed again after ensure_login_proxies()


def get_totp(secret: str) -> str:
    """Calculate RFC 6238 TOTP 6-digit code from Base32 secret without external deps."""
    if not secret:
        return ""
    secret = secret.replace(" ", "").upper()
    missing_padding = len(secret) % 8
    if missing_padding:
        secret += "=" * (8 - missing_padding)
    key = base64.b32decode(secret)
    counter = int(time.time() // 30)
    msg = struct.pack(">Q", counter)
    h = hmac.new(key, msg, hashlib.sha1).digest()
    offset = h[-1] & 0x0F
    code = (struct.unpack(">I", h[offset:offset+4])[0] & 0x7FFFFFFF) % 1000000
    return f"{code:06d}"


def load_database() -> dict:
    if os.path.exists(DB_PATH):
        with open(DB_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    return {}


def find_account_creds(email: str = None, acct: str = None) -> dict:
    db = load_database()
    if email:
        for item in db.get("accounts", []):
            if item.get("email") == email or item.get("raw_email") == email:
                return item
    if acct:
        for item in db.get("accounts", []):
            if item.get("agy_slot") == acct:
                return item
    return {}


def launch_login_pty(acct: str, timeout: int = 120) -> tuple[subprocess.Popen, str, str]:
    """Start login_pty.py in background and wait for login-url.txt."""
    home = os.path.join(AGY_DIR, "homes", acct)
    fakebin = os.path.join(home, ".agy-login-bin")
    os.makedirs(fakebin, exist_ok=True)
    url_file = os.path.join(fakebin, "login-url.txt")
    code_file = os.path.join(fakebin, "code.txt")
    
    # Remove stale files
    for f in (url_file, code_file):
        if os.path.exists(f):
            try: os.remove(f)
            except OSError: pass

    # Ensure stale read-only token does not block agy writing new token
    tok = os.path.join(home, ".gemini", "antigravity-cli", "antigravity-oauth-token")
    if os.path.exists(tok):
        try:
            os.chmod(tok, 0o600)
            shutil.copy2(tok, tok + ".bak")
            os.remove(tok)
            print(f"[*] 备份并清理旧 Token: {tok}")
        except Exception as e:
            print(f"[!] 清理旧 Token 提示: {e}")

    env = dict(os.environ)
    env["AGY_NO_BROWSER"] = "1"
    env["AGY_LOGIN_TIMEOUT"] = str(timeout + 180)
    env["http_proxy"] = PROXY
    env["https_proxy"] = PROXY
    env["all_proxy"] = PROXY
    env["DISPLAY"] = env.get("DISPLAY", ":0")
    env["XDG_RUNTIME_DIR"] = "/run/user/1000"
    env["DBUS_SESSION_BUS_ADDRESS"] = "unix:path=/run/user/1000/bus"

    print(f"[*] 启动 login_pty.py 对接槽位 {acct}...")
    proc = subprocess.Popen(
        [sys.executable, os.path.join(AGY_DIR, "login_pty.py"), acct],
        cwd=AGY_DIR,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL,
        text=True
    )

    t0 = time.time()
    url = ""
    while time.time() - t0 < timeout:
        if os.path.exists(url_file):
            try:
                content = open(url_file).read().strip()
                if content.startswith("http"):
                    url = content
                    break
            except Exception:
                pass
        if proc.poll() is not None:
            break
        time.sleep(1)

    return proc, fakebin, url


CAP_FILE = os.path.expanduser("/home/ubuntu/softwares/antigravity-skills/platform-pool/credentials/capsolver_key.json")

def cap_key():
    if os.path.isfile(CAP_FILE):
        try:
            d = json.loads(open(CAP_FILE).read())
            return d.get("clientKey") or d.get("apiKey") or ""
        except Exception:
            pass
    return ""

def curl_json(url, payload, proxy="http://127.0.0.1:7890"):
    cmd = ["curl", "-sS", "--max-time", "90", "-H", "Content-Type: application/json", "-d", json.dumps(payload), url]
    if proxy:
        cmd[1:1] = ["-x", proxy]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError(r.stderr[:200])
    return json.loads(r.stdout)

def solve_ocr_captcha_loop(page, max_tries=5) -> bool:
    """Detect and solve wavy inline text captcha (e.g. img[src*='Captcha'], #ca)."""
    for i in range(max_tries):
        img = page.query_selector("img[src*='Captcha'], #captchaimg")
        if not img or not img.is_visible():
            return True
        print(f"[*] 发现文字验证码 (第 {i+1} 次)，调用 Gemini 视觉识别...")
        try:
            img_bytes = img.screenshot()
            b64 = base64.b64encode(img_bytes).decode()
            api_key = os.environ.get("GEMINI_API_KEY", "AIza***REMOVED***")
            url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent?key={api_key}"
            payload = {
                "contents": [{
                    "parts": [
                        {"text": "Read the text shown in this captcha image. It contains random English lowercase/uppercase letters or digits. Return ONLY the exact text string, no explanations, no spaces, no punctuation."},
                        {"inline_data": {"mime_type": "image/png", "data": b64}}
                    ]
                }],
                "generationConfig": {"temperature": 0.0}
            }
            r = requests.post(url, json=payload, proxies={"http": "http://127.0.0.1:7890", "https": "http://127.0.0.1:7890"}, timeout=20)
            txt = r.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
            print(f"[+] 第 {i+1} 次识别结果: {txt}")
        except Exception as e:
            print(f"[!] OCR 视觉识别请求异常: {e}")
            break

        ca_inp = page.query_selector("#ca, input[name='ca']")
        if ca_inp and ca_inp.is_visible():
            ca_inp.fill(txt)
            page.wait_for_timeout(1000)
            btn = page.query_selector("#identifierNext button, #identifierNext, button:has-text('下一步'), button:has-text('Next')")
            if btn and btn.is_visible():
                btn.click()
            else:
                page.keyboard.press("Enter")
            page.wait_for_timeout(4000)
    return False

def solve_recaptcha_challenge(page) -> bool:
    """Detect and solve Google reCAPTCHA v2 / Enterprise challenge via Gemini Vision."""
    has_recaptcha = False
    for fr in page.frames:
        if "recaptcha" in (fr.url or "") and "anchor" in (fr.url or ""):
            has_recaptcha = True
            break
    if not has_recaptcha and "/challenge/recaptcha" not in page.url:
        return False

    print("[*] 检查是否存在 reCAPTCHA 挑战...")
    clicked = False
    for _ in range(12):
        for fr in page.frames:
            if "recaptcha" in (fr.url or "") and "anchor" in (fr.url or ""):
                el = fr.query_selector("#recaptcha-anchor")
                if el:
                    checked = el.get_attribute("aria-checked")
                    if checked == "true":
                        print("[+] reCAPTCHA 已处于打勾状态！")
                        clicked = True
                        break
                    print("[*] 点击 reCAPTCHA anchor 复选框...")
                    try:
                        el.click(timeout=3000)
                        clicked = True
                    except Exception as e:
                        print("Click hint:", e)
                    break
        if clicked:
            break
        page.wait_for_timeout(1000)

    page.wait_for_timeout(3000)
    try:
        sys.path.insert(0, "/home/ubuntu/softwares/antigravity-skills/telephone-code/scripts")
        import residential_google_login as RGL
        ok = RGL.solve_recaptcha_visually(page)
        print("[*] solve_recaptcha_visually 返回:", ok)
    except Exception as e:
        print(f"[!] 调用 solve_recaptcha_visually 异常: {e}")
        ok = False

    page.wait_for_timeout(2000)
    next_btn = page.query_selector("button:has-text('下一步'), button:has-text('Next')")
    if next_btn and next_btn.is_visible():
        print("[*] 点击 reCAPTCHA 完成后的下一步按钮...")
        try: next_btn.click()
        except Exception: pass
        page.wait_for_timeout(4000)
    return ok

def automate_google_oauth(login_url: str, creds: dict, headful: bool = True, timeout: int = 300, acct: str | None = None) -> str:
    """Use Playwright/Patchright to execute OAuth login, handle consent, and capture authorization code."""
    try:
        from patchright.sync_api import sync_playwright
    except ImportError:
        from playwright.sync_api import sync_playwright

    email = creds.get("raw_email") or creds.get("email")
    norm_email = email.split("@")[0].replace(".", "") + "@" + email.split("@")[1] if "@" in email else email
    password = creds.get("password")
    recovery_email = creds.get("recovery_email")
    two_fa_key = creds.get("2fa_key")
    
    print(f"[*] 启动自动化浏览器进行 OAuth 授权 (目标账号: {email})...")

    # Persistent per-account Chrome profile (never mkdtemp+rmtree — that wiped Google trust).
    import chrome_profile as CP
    slot = acct or creds.get("agy_slot") or "acct-unknown"
    temp_profile = CP.profile_dir(slot)
    print(f"[*] 使用持久 Chrome 目录: {temp_profile}")

    env = dict(os.environ)
    env["DISPLAY"] = env.get("DISPLAY", ":0")
    env["NO_PROXY"] = "127.0.0.1,localhost"
    env["DBUS_SESSION_BUS_ADDRESS"] = "unix:path=/run/user/1000/bus"

    def click_next(pg):
        for sel in ['#identifierNext button', '#identifierNext', '#passwordNext button', '#passwordNext',
                    'button:has-text("下一步")', 'button:has-text("Next")', 'button:has-text("继续")',
                    'button:has-text("Verify")', 'button:has-text("验证")', 'div[role="button"]:has-text("下一步")']:
            try:
                el = pg.query_selector(sel)
                if el and el.is_visible():
                    el.click()
                    pg.wait_for_timeout(1500)
                    return True
            except Exception:
                pass
        try:
            pg.keyboard.press("Enter")
            pg.wait_for_timeout(1500)
            return True
        except Exception:
            return False

    code = ""
    with sync_playwright() as pw:
        context = pw.chromium.launch_persistent_context(
            user_data_dir=temp_profile,
            executable_path="/opt/google/chrome/chrome",
            headless=not headful,
            env=env,
            proxy={"server": PROXY},
            locale="zh-CN",
            viewport={"width": 1280, "height": 860},
            args=[
                "--disable-blink-features=AutomationControlled",
                "--no-first-run",
                "--no-sandbox",
                "--disable-setuid-sandbox",
                "--profile-directory=Default"
            ],
            ignore_default_args=["--enable-automation", "--password-store=basic", "--use-mock-keychain"]
        )

        page = context.pages[0] if context.pages else context.new_page()

        page.add_init_script("""
            Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
            window.chrome = { runtime: {} };
        """)

        try:
            print(f"[*] 正在导航至 Google OAuth 授权页...")
            page.goto(login_url, wait_until="domcontentloaded", timeout=45000)
            page.wait_for_timeout(3000)

            t_start = time.time()
            email_submitted = False
            pwd_submitted = False
            last_totp_time = 0.0

            while time.time() - t_start < timeout:
                current_url = page.url
                print(f"[*] [Loop {int(time.time() - t_start)}s] URL: {current_url[:90]}")
                
                # Check if reached callback URL strictly on antigravity.google domain
                if current_url.startswith("https://antigravity.google/oauth-callback") or up.urlsplit(current_url).netloc == "antigravity.google":
                    print(f"[+] 捕获到回调 URL: {current_url[:80]}...")
                    q = up.parse_qs(up.urlsplit(current_url).query)
                    if q.get("code"):
                        code = q["code"][0]
                        print(f"[✅] 成功提取 OAuth Code: {code[:15]}...")
                        break

                # Check inline OCR wavy text captcha
                img_ca = page.query_selector("img[src*='Captcha'], #captchaimg, #ca, input[name='ca']")
                if img_ca and img_ca.is_visible():
                    solve_ocr_captcha_loop(page)
                    page.wait_for_timeout(2000)
                    continue

                # Check account chooser (e.g. prompt=select_account)
                if "challenge" not in current_url:
                    acct_btn = page.query_selector(f'[data-email="{email}"], [data-identifier="{email}"], [data-email="{norm_email}"], [data-identifier="{norm_email}"]')
                    if acct_btn and acct_btn.is_visible():
                        print(f"[*] 点击已有账号列表项: {email}")
                        acct_btn.click()
                        page.wait_for_timeout(3000)
                        continue

                    use_another = page.query_selector('div:has-text("使用其他账号"), div:has-text("Use another account")')
                    if use_another and use_another.is_visible():
                        print("[*] 发现账号选择器但无目标账号，点击「使用其他账号」...")
                        use_another.click()
                        page.wait_for_timeout(3000)
                        continue

                # Check email input
                email_input = page.query_selector('input[type="email"], #identifierId, input[name="identifier"]')
                if email_input and email_input.is_visible() and not email_submitted:
                    print(f"[*] 填写账号邮箱: {email}")
                    email_input.fill("")
                    email_input.type(email, delay=50)
                    page.wait_for_timeout(500)
                    click_next(page)
                    email_submitted = True
                    page.wait_for_timeout(3000)
                    continue

                # Check reCAPTCHA challenge (when neither email nor password input is currently ready)
                pwd_input = page.query_selector('input[type="password"]:not([aria-hidden="true"]), input[name="Passwd"]')
                if (not pwd_input or not pwd_input.is_visible()) and (email_submitted or not email_input or not email_input.is_visible()):
                    if solve_recaptcha_challenge(page):
                        page.wait_for_timeout(2000)
                        continue

                # Check password input
                if pwd_input and pwd_input.is_visible() and (not pwd_submitted or pwd_input.input_value() == ""):
                    print(f"[*] 填写账号密码...")
                    pwd_input.fill("")
                    pwd_input.type(password, delay=50)
                    page.wait_for_timeout(500)
                    click_next(page)
                    pwd_submitted = True
                    page.wait_for_timeout(4000)
                    continue

                # Check 2FA method selection if shown
                totp_opt = page.query_selector('div:has-text("Google Authenticator"), div:has-text("身份验证器"), div:has-text("使用身份验证器"), div:has-text("Get a verification code from the Google Authenticator app")')
                if totp_opt and totp_opt.is_visible():
                    print("[*] 点击 Google Authenticator 验证选项...")
                    totp_opt.click()
                    page.wait_for_timeout(2000)
                    continue

                # Check 2FA TOTP input
                totp_input = page.query_selector('input[type="tel"], input#totpPin, input[name="totpPin"], input[id="idvPin"], input[name="pin"]')
                if totp_input and totp_input.is_visible() and two_fa_key and (time.time() - last_totp_time > 20):
                    totp_val = get_totp(two_fa_key)
                    print(f"[*] 检测到 2FA TOTP 动态码输入框，生成计算动态码: {totp_val}")
                    totp_input.fill("")
                    totp_input.type(totp_val, delay=80)
                    page.wait_for_timeout(500)
                    click_next(page)
                    last_totp_time = time.time()
                    page.wait_for_timeout(4000)
                    continue

                # Check passkey / not now / skip interstitials
                not_now = page.query_selector('button:has-text("Not now"), button:has-text("以后再说"), button:has-text("暂不"), button:has-text("Skip"), button:has-text("跳过")')
                if not_now and not_now.is_visible():
                    print("[*] 发现跳过/以后再说提示，点击跳过...")
                    not_now.click()
                    page.wait_for_timeout(2000)
                    continue

                # Check recovery email prompt
                rec_option = page.query_selector('div:has-text("确认辅助邮箱"), div:has-text("Confirm your recovery email")')
                if rec_option and rec_option.is_visible():
                    print("[*] 命中辅助邮箱验证卡片，点击确认...")
                    rec_option.click()
                    page.wait_for_timeout(2000)
                    continue

                rec_input = page.query_selector('input[type="email"], input#knowledge-preregistered-email-response')
                if rec_input and rec_input.is_visible() and recovery_email:
                    print(f"[*] 输入辅助邮箱: {recovery_email}")
                    rec_input.fill("")
                    rec_input.type(recovery_email, delay=50)
                    page.wait_for_timeout(500)
                    click_next(page)
                    page.wait_for_timeout(4000)
                    continue

                # Check Advanced / Unverified app warnings
                adv = page.query_selector('a:has-text("高级"), a:has-text("Advanced"), button:has-text("高级"), button:has-text("Advanced")')
                if adv and adv.is_visible():
                    print("[*] 发现高级安全提示，点击展开...")
                    try: adv.click(); page.wait_for_timeout(1500)
                    except Exception: pass
                goto_unsafe = page.query_selector('a[id="safety-interstitial-continue-link"], a:has-text("转到"), a:has-text("Go to")')
                if goto_unsafe and goto_unsafe.is_visible():
                    print("[*] 点击继续转到应用...")
                    try: goto_unsafe.click(); page.wait_for_timeout(2000)
                    except Exception: pass

                # Check scope checkboxes / select all
                select_all = page.query_selector('input#select-all-checkbox:not(:checked), div:has-text("全选"), div:has-text("Select all")')
                if select_all and select_all.is_visible():
                    print("[*] 发现全选复选框，点击选中...")
                    try: select_all.click(); page.wait_for_timeout(1000)
                    except Exception: pass
                for cb in page.query_selector_all('input[type="checkbox"]:not(:checked)'):
                    try:
                        if cb.is_visible(): cb.click(); page.wait_for_timeout(300)
                    except Exception: pass

                # Check OAuth Consent: "Continue" / "Allow" / "同意" / "继续"
                continue_btn = page.query_selector('button:has-text("继续"), button:has-text("Continue"), button:has-text("允许"), button:has-text("Allow"), #submit_approve_access, div[id="submit_approve_access"] button')
                if continue_btn and continue_btn.is_visible():
                    print("[*] 发现 OAuth 授权同意按钮，点击确认...")
                    continue_btn.click()
                    page.wait_for_timeout(3000)
                    continue

                # Check Copy code button if rendered on page
                copy_btn = page.query_selector('button:has-text("Copy to clipboard"), button:has-text("复制")')
                if copy_btn and copy_btn.is_visible():
                    print("[*] 发现授权码复制按钮...")
                    text = page.inner_text("body")
                    m = re.search(r'(4/[0-9A-Za-z_-]+)', text)
                    if m:
                        code = m.group(1)
                        print(f"[✅] 从页面文本中提取到 Code: {code[:15]}...")
                        break

                page.wait_for_timeout(2000)

        except Exception as e:
            print(f"[!] 自动化流程异常: {e}")
            try:
                page.screenshot(path=f"/tmp/agy_login_err_{slot}.png")
            except Exception:
                pass
        finally:
            try:
                context.close()
            except Exception:
                pass
            # keep persistent chrome profile (do not rmtree)

    return code


def main():
    # HARD POLICY: local OAuth login/enroll needs AGY_ALLOW_LOCAL_LOGIN=1 (ThinkBook captain). 雷神禁止；勿在 ECS 装浏览器登录。
    if os.environ.get("AGY_ALLOW_LOCAL_LOGIN") != "1":
        print(
            "FORBIDDEN: set AGY_ALLOW_LOCAL_LOGIN=1 for ThinkBook captain login; tokens seed to ECS.\n"
            "禁止：雷神禁止本机登录。ThinkBook 队长登录需 AGY_ALLOW_LOCAL_LOGIN=1；票种子写 ECS；勿在 ECS 装浏览器登录。\n"
            "Do not install browsers on ECS for Antigravity login.",
            file=sys.stderr,
        )
        raise SystemExit(1)

    parser = argparse.ArgumentParser(description="Automated Antigravity Google Account Enrollment")
    parser.add_argument("--acct", default="acct14", help="Target Antigravity slot name (e.g. acct14)")
    parser.add_argument("--email", default="demoacct02@gmail.com", help="Google Account Email")
    parser.add_argument("--headless", action="store_true", help="Run headless browser (not recommended for Google)")
    args = parser.parse_args()
    _ensure_login_proxies()
    global PROXY
    PROXY = _chrome_proxy()
    print(f"[*] chrome/login proxy={PROXY} residential={os.environ.get('AGY_RESIDENTIAL', '0')}")

    creds = find_account_creds(email=args.email, acct=args.acct)
    if not creds:
        sys.exit(f"[!] 未在数据库中找到账号凭据: email={args.email}, acct={args.acct}")

    print(f"=== Antigravity 自动化新增入池流水线 ===")
    print(f"目标槽位: {args.acct}")
    print(f"目标邮箱: {creds.get('email')}")
    print(f"2FA密钥: {'已配置' if creds.get('2fa_key') else '无'}")

    proc, fakebin, login_url = launch_login_pty(args.acct)
    if not login_url:
        sys.exit(f"[!] 无法获取 {args.acct} 的 OAuth 登录 URL，进程退出码: {proc.poll()}")

    print(f"[+] 捕获 Google OAuth URL:\n{login_url}\n")

    code = automate_google_oauth(login_url, creds, headful=not args.headless, acct=args.acct)
    if not code:
        print("[!] 未能自动捕获授权 Code，请检查浏览器执行日志或手动授权。")
        try: proc.terminate()
        except Exception: pass
        sys.exit(1)

    print(f"[*] 写入授权码至 {os.path.join(fakebin, 'code.txt')}...")
    with open(os.path.join(fakebin, "code.txt"), "w") as f:
        f.write(code.strip() + "\n")

    print("[*] 等待 login_pty 换票并落盘 Token...")
    t0 = time.time()
    success = False
    while time.time() - t0 < 60:
        token_path = os.path.join(AGY_DIR, "homes", args.acct, ".gemini", "antigravity-cli", "antigravity-oauth-token")
        if os.path.exists(token_path) and os.path.getsize(token_path) > 10:
            print(f"[✅] 检测到 Token 已生成: {token_path}")
            success = True
            break
        if proc.poll() is not None:
            break
        time.sleep(2)

    try:
        proc.wait(timeout=5)
    except Exception:
        proc.terminate()

    if success:
        print(f"[*] 执行 accounts.py _finish 校验与收口...")
        res = subprocess.run([sys.executable, os.path.join(AGY_DIR, "accounts.py"), "_finish", args.acct], capture_output=True, text=True)
        print(res.stdout)
        
        # 探活复验
        print(f"[*] 执行 accounts.py check {args.acct} 实机探活...")
        chk_env = dict(os.environ, AGY_ALLOW_LOCAL_CHECK="1")
        chk = subprocess.run([sys.executable, os.path.join(AGY_DIR, "accounts.py"), "check", args.acct], capture_output=True, text=True, env=chk_env)
        print(chk.stdout)
        print(f"[🎉] 槽位 {args.acct} ({creds.get('email')}) 自动化入池全部完成！")
    else:
        sys.exit(f"[❌] 槽位 {args.acct} 自动化换票失败。")


if __name__ == "__main__":
    main()
