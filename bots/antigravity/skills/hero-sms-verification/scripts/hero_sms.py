#!/usr/bin/env python3
"""Hero-SMS (hero-sms.com) automated client and verification code receiver.

Designed for automated phone verification during OpenAI / ChatGPT account onboarding.
Enforces safety rules:
1. Hard daily limit: Max 10 number purchases per day.
2. Service: OpenAI, Country: 泰国 (Thailand), Option: 短信 (SMS, ~$0.12).
3. 5-minute timeout: If no SMS code arrives within 300 seconds, auto-refunds.
4. Persistent browser profile with automatic Cloudflare Turnstile bypass.
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import subprocess
import sys
import time
from pathlib import Path
try:
    from patchright.sync_api import sync_playwright
except ImportError:
    from playwright.sync_api import sync_playwright

BASE_DIR = Path(__file__).resolve().parent
STATE_DIR = Path("/home/ubuntu/ai-group-chat/workspace/state")
USAGE_FILE = STATE_DIR / "hero_sms_usage.json"
PROFILE_DIR = STATE_DIR / "hero_sms_profile"
SCREENSHOT_DIR = STATE_DIR / "hero_sms_screenshots"

DAILY_LIMIT = 10
TIMEOUT_SECONDS = 300
_raw_proxy = os.environ.get("HERO_SMS_PROXY", "http://127.0.0.1:7890").strip()
PROXY_SERVER = "" if _raw_proxy.lower() in ("", "direct", "none", "off", "0") else _raw_proxy

HERO_EMAIL = os.environ.get("HERO_SMS_EMAIL", "")
HERO_PASSWORD = os.environ.get("HERO_SMS_PASSWORD", "")


CAPSOLVER_CREATE = "https://api.capsolver.com/createTask"
CAPSOLVER_RESULT = "https://api.capsolver.com/getTaskResult"
CAPSOLVER_KEY_PATHS = [
    Path("/home/ubuntu/softwares/antigravity-skills/platform-pool/credentials/capsolver_key.json"),
    Path("/home/ubuntu/softwares/antigravity-skills/credentials/capsolver_key.json"),
    Path.home() / ".x-auto-publish" / "capsolver_key.json",
]

TURNSTILE_HOOK = r"""
(() => {
  let _cb;
  Object.defineProperty(window, 'onloadTurnstileCallback', {
    configurable: true,
    enumerable: true,
    get() {
      return function () {
        if (window.turnstile && window.turnstile.render && !window.turnstile.__hooked) {
          const orig = window.turnstile.render.bind(window.turnstile);
          window.turnstile.render = function (a, b) {
            window.__tsParams = b || {};
            try {
              if (b && b.sitekey) window.__tsSitekey = b.sitekey;
            } catch (e) {}
            return orig(a, b);
          };
          window.turnstile.__hooked = true;
        }
        if (typeof _cb === 'function') return _cb.apply(this, arguments);
      };
    },
    set(fn) { _cb = fn; }
  });
})();
"""


def load_capsolver_key() -> str:
    for key in ("CAPSOLVER_API_KEY", "CAPSOLVER_KEY", "CAP_CLIENT_KEY"):
        v = (os.environ.get(key) or "").strip()
        if v:
            return v
    for p in CAPSOLVER_KEY_PATHS:
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        if isinstance(data, dict):
            k = (data.get("clientKey") or data.get("apiKey") or data.get("key") or "").strip()
            if k:
                return k
        if isinstance(data, str) and data.strip():
            return data.strip()
    return ""


def _cap_post(url: str, payload: dict) -> dict:
    """POST to CapSolver via curl+7890 (Python urllib often hits IPv6 connection refused)."""
    import subprocess, tempfile
    body = json.dumps(payload)
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
        f.write(body)
        path = f.name
    try:
        # Prefer Clash mixed-port; fall back to direct IPv4
        cmds = [
            ["curl", "-sS", "-m", "60", "-4", "-x", "http://127.0.0.1:7890",
             "-H", "Content-Type: application/json", "--data-binary", f"@{path}", url],
            ["curl", "-sS", "-m", "60", "-4",
             "-H", "Content-Type: application/json", "--data-binary", f"@{path}", url],
        ]
        last_err = ""
        for cmd in cmds:
            r = subprocess.run(cmd, capture_output=True, text=True)
            if r.returncode == 0 and r.stdout.strip():
                try:
                    return json.loads(r.stdout)
                except Exception as e:
                    last_err = f"bad json: {e}: {r.stdout[:200]}"
            else:
                last_err = (r.stderr or r.stdout or f"rc={r.returncode}")[:300]
        raise RuntimeError(f"CapSolver POST failed: {last_err}")
    finally:
        try:
            os.unlink(path)
        except Exception:
            pass


def solve_turnstile_token(page_url: str, sitekey: str, action: str | None = None) -> str:
    key = load_capsolver_key()
    if not key:
        raise RuntimeError("CapSolver key missing")
    if not sitekey:
        raise RuntimeError("Turnstile sitekey missing")
    task = {"type": "AntiTurnstileTaskProxyLess", "websiteURL": page_url, "websiteKey": sitekey}
    if action:
        task["metadata"] = {"action": action}
    created = _cap_post(CAPSOLVER_CREATE, {"clientKey": key, "task": task})
    tid = created.get("taskId")
    if not tid:
        raise RuntimeError(f"createTask failed: {created}")
    for _ in range(40):
        time.sleep(2.5)
        jj = _cap_post(CAPSOLVER_RESULT, {"clientKey": key, "taskId": tid})
        if jj.get("status") == "ready":
            token = ((jj.get("solution") or {}).get("token") or "").strip()
            if token:
                return token
            raise RuntimeError(f"empty token: {jj}")
        if jj.get("status") == "failed" or jj.get("errorId"):
            raise RuntimeError(jj)
    raise RuntimeError("AntiTurnstile timeout")



def ensure_dirs():
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)


def check_daily_limit() -> int:
    ensure_dirs()
    today = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).strftime("%Y-%m-%d")
    data = {}
    if USAGE_FILE.exists():
        try:
            data = json.loads(USAGE_FILE.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    count = data.get(today, 0)
    return count


def record_purchase():
    ensure_dirs()
    today = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).strftime("%Y-%m-%d")
    data = {}
    if USAGE_FILE.exists():
        try:
            data = json.loads(USAGE_FILE.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    data[today] = data.get(today, 0) + 1
    USAGE_FILE.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    return data[today]


class HeroSMSClient:
    def __init__(self, headless=True, proxy=PROXY_SERVER):
        self.headless = headless
        self.proxy = proxy
        self.pw = None
        self.ctx = None
        self.page = None
        self.xvfb = None

    def start(self):
        ensure_dirs()
        # If headful or Turnstile sensitive, launch Xvfb if DISPLAY is not set
        if not self.headless or os.environ.get("DISPLAY") is None:
            self.disp_num = 155
            self.xvfb = subprocess.Popen(
                ["Xvfb", f":{self.disp_num}", "-screen", "0", "1366x900x24", "-nolisten", "tcp"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL
            )
            time.sleep(1)
            os.environ["DISPLAY"] = f":{self.disp_num}"

        self.pw = sync_playwright().start()
        launch_kwargs = dict(
            headless=False,
            locale="zh-CN",
            viewport={"width": 1366, "height": 860},
            args=[
                "--disable-blink-features=AutomationControlled",
                "--no-first-run",
                "--no-sandbox",
                "--disable-dev-shm-usage",
            ],
            ignore_default_args=["--enable-automation"],
            channel="chrome",
        )
        if self.proxy:
            launch_kwargs["proxy"] = {"server": self.proxy}
        else:
            # True direct: Chromium otherwise inherits http_proxy from parent batch
            import os as _os
            for k in ("http_proxy","https_proxy","all_proxy","HTTP_PROXY","HTTPS_PROXY","ALL_PROXY","no_proxy","NO_PROXY"):
                _os.environ.pop(k, None)
        try:
            self.ctx = self.pw.chromium.launch_persistent_context(str(PROFILE_DIR), **launch_kwargs)
        except Exception as exc:
            print(f"channel=chrome failed ({exc}); fallback chromium", flush=True)
            launch_kwargs.pop("channel", None)
            self.ctx = self.pw.chromium.launch_persistent_context(str(PROFILE_DIR), **launch_kwargs)
        # Inject fresh decrypted cookies from system Chrome session if available
        cookie_file = STATE_DIR / "hero_sms_clean_cookies.json"
        if cookie_file.exists():
            try:
                cookies = json.loads(cookie_file.read_text(encoding="utf-8"))
                cookie_list = []
                for k, v in cookies.items():
                    dom = ".hero-sms.com" if k.startswith("_") or k in ["cf_clearance", "refresh_token", "user_id", "XSRF-TOKEN", "laravelapi_session"] else "hero-sms.com"
                    cookie_list.append({"name": k, "value": v, "domain": dom, "path": "/"})
                self.ctx.add_cookies(cookie_list)
            except Exception:
                pass
        try:
            self.ctx.add_init_script(TURNSTILE_HOOK)
        except Exception:
            pass
        self.page = self.ctx.pages[0] if self.ctx.pages else self.ctx.new_page()
        try:
            self.page.add_init_script(TURNSTILE_HOOK)
        except Exception:
            pass

    def close(self):
        if self.ctx:
            try:
                self.ctx.close()
            except Exception:
                pass
        if self.pw:
            try:
                self.pw.stop()
            except Exception:
                pass
        if self.xvfb:
            try:
                self.xvfb.terminate()
                self.xvfb.wait(timeout=2)
            except Exception:
                pass

    def _turnstile_token_len(self) -> int:
        try:
            return int(self.page.evaluate(
                """() => {
                  const el = document.querySelector('[name="cf-turnstile-response"], textarea[name="cf-turnstile-response"]');
                  return el && el.value ? el.value.length : 0;
                }"""
            ) or 0)
        except Exception:
            return 0

    def _turnstile_passed(self) -> bool:
        if self._turnstile_token_len() > 20:
            return True
        try:
            # Success UI often replaces checkbox with a green check / "成功"
            body = self.page.locator("body").inner_text()
            if "请确认你不是机器人" in body:
                return False
            # iframe title / aria
            ok = self.page.evaluate(
                """() => {
                  const ifr = document.querySelector('iframe[src*="challenges.cloudflare.com"], iframe[src*="turnstile"]');
                  if (!ifr) return false;
                  const t = (ifr.getAttribute('title') || '') + ' ' + (ifr.getAttribute('aria-label') || '');
                  return /success|完成|verified|通过/i.test(t);
                }"""
            )
            return bool(ok)
        except Exception:
            return False

    
    def click_turnstile_checkbox(self) -> bool:
        """Just click the Turnstile checkbox / iframe — no CapSolver."""
        try:
            if self._turnstile_passed():
                return True
        except Exception:
            pass
        # Try iframe body click (classic checkbox)
        for sel in [
            'iframe[src*="challenges.cloudflare.com"]',
            'iframe[src*="turnstile"]',
            'iframe[title*="Widget"]',
            'iframe[title*="Cloudflare"]',
        ]:
            try:
                loc = self.page.locator(sel).first
                if loc.count() == 0:
                    continue
                loc.wait_for(state="visible", timeout=3000)
                box = loc.bounding_box()
                if box:
                    # checkbox is usually left side of widget
                    self.page.mouse.click(box["x"] + 28, box["y"] + box["height"] / 2)
                    self.page.wait_for_timeout(1200)
                    if self._turnstile_passed():
                        return True
                frame = loc.content_frame()
                if frame:
                    try:
                        frame.locator("body").click(position={"x": 30, "y": 30}, timeout=2000)
                        self.page.wait_for_timeout(1200)
                        if self._turnstile_passed():
                            return True
                    except Exception:
                        pass
            except Exception:
                continue
        # Click .cf-turnstile container
        try:
            w = self.page.locator(".cf-turnstile, [data-sitekey]").first
            if w.count() > 0:
                box = w.bounding_box()
                if box:
                    self.page.mouse.click(box["x"] + 25, box["y"] + box["height"] / 2)
                    self.page.wait_for_timeout(1200)
                    return self._turnstile_passed()
        except Exception:
            pass
        return self._turnstile_passed()


    def handle_turnstile(self, max_wait=10):
        """Click the Turnstile checkbox (preferred); CapSolver callback inject as fallback."""
        t0 = time.time()
        while time.time() - t0 < max_wait:
            if self._turnstile_passed():
                self.soft_screenshot("turnstile_ok.png")
                return True

            # 1) Click inside CF iframe via frame_locator (most reliable for checkbox)
            try:
                fl = self.page.frame_locator(
                    'iframe[src*="challenges.cloudflare.com"], iframe[src*="turnstile"]'
                ).first
                # body click near left checkbox
                fl.locator("body").click(position={"x": 30, "y": 30}, timeout=2000)
                time.sleep(1.5)
            except Exception:
                pass

            # 2) Outer iframe bounding-box clicks
            candidates = self.page.locator(
                'iframe[src*="challenges.cloudflare.com"], iframe[src*="turnstile"], iframe[title*="Widget"]'
            )
            n = candidates.count()
            for i in range(n):
                try:
                    ifr = candidates.nth(i)
                    if not ifr.is_visible():
                        continue
                    box = ifr.bounding_box()
                    if not box:
                        continue
                    for dx, dy in ((26, 0.5), (30, 0.5), (22, 0.55), (34, 0.45)):
                        self.page.mouse.click(box["x"] + dx, box["y"] + box["height"] * dy)
                        time.sleep(0.25)
                    time.sleep(1.0)
                except Exception:
                    pass

            if self._turnstile_passed():
                self.soft_screenshot("turnstile_ok.png")
                return True
            time.sleep(0.5)

        # CapSolver fallback with callback inject
        try:
            sitekey = self.page.evaluate(
                """() => {
                  if (window.__tsSitekey) return window.__tsSitekey;
                  const p = window.__tsParams || {};
                  if (p.sitekey) return p.sitekey;
                  const el = document.querySelector('[data-sitekey], .cf-turnstile, #cf-turnstile');
                  if (el && el.getAttribute('data-sitekey')) return el.getAttribute('data-sitekey');
                  const ifr = document.querySelector('iframe[src*="turnstile"], iframe[src*="challenges.cloudflare.com"]');
                  if (ifr && ifr.src) {
                    try { return new URL(ifr.src).searchParams.get('sitekey') || ''; } catch (e) { return ''; }
                  }
                  const m = document.documentElement.innerHTML.match(/0x[0-9A-Za-z_-]{20,}/);
                  return m ? m[0] : '';
                }"""
            ) or ""
            action = None
            try:
                meta = self.page.evaluate("() => (window.__tsParams || {})") or {}
                if isinstance(meta, dict):
                    action = meta.get("action")
                    sitekey = sitekey or meta.get("sitekey") or ""
            except Exception:
                pass
            if sitekey and load_capsolver_key():
                print(f"turnstile click insufficient; CapSolver sitekey={sitekey[:18]}...", flush=True)
                token = solve_turnstile_token(self.page.url, sitekey, action)
                injected = self.page.evaluate(
                    """(token) => {
                      const p = window.__tsParams || {};
                      if (typeof p.callback === 'function') { p.callback(token); return 'callback'; }
                      // Try turnstile.getResponse / force hidden inputs in modal
                      const nodes = document.querySelectorAll('[name="cf-turnstile-response"], textarea[name="cf-turnstile-response"]');
                      if (nodes.length) {
                        nodes.forEach(el => { el.value = token; el.dispatchEvent(new Event('input', {bubbles:true})); });
                        return 'field';
                      }
                      const el = document.createElement('input');
                      el.type = 'hidden'; el.name = 'cf-turnstile-response'; el.value = token;
                      const modal = document.querySelector('[data-slot="base"]') || document.body;
                      modal.appendChild(el);
                      return 'created';
                    }""",
                    token,
                )
                print(f"CapSolver token injected via {injected}", flush=True)
                # wait for passed marker
                for _ in range(10):
                    if self._turnstile_passed() or injected == "callback":
                        break
                    time.sleep(0.4)
                self.soft_screenshot("turnstile_capsolver.png")
                return True
        except Exception as exc:
            print(f"CapSolver turnstile fallback failed: {exc}", flush=True)

        self.soft_screenshot("turnstile_failed.png")
        return False

    def soft_screenshot(self, name: str) -> None:
        """Never fail the flow because a screenshot hung on fonts."""
        try:
            self.page.screenshot(path=str(SCREENSHOT_DIR / name), timeout=5000)
        except Exception as exc:
            print(f"soft_screenshot {name}: {exc}", flush=True)

    def _dismiss_cookies(self):


        try:
            btn = self.page.locator('button:has-text("接受所有 cookies"), button:has-text("接受所有")').first
            if btn.count() > 0 and btn.is_visible():
                btn.click(timeout=2000)
                self.page.wait_for_timeout(500)
        except Exception:
            pass

    def _login_modal_open(self) -> bool:
        try:
            modal = self.page.locator('text="登录账户"').first
            return modal.count() > 0 and modal.is_visible()
        except Exception:
            return False

    def _is_logged_in(self) -> bool:
        if self._login_modal_open():
            return False
        # Anonymous: header 「登录」 / 「Log in」
        try:
            top_login = self.page.locator(
                'header button:has-text("登录"), header a:has-text("登录"), '
                'button:has-text("Log in"), a:has-text("Log in")'
            ).first
            if top_login.count() > 0 and top_login.is_visible():
                return False
        except Exception:
            pass
        # Logged-in chrome: 充值 / profile / logout (no bare 登录)
        try:
            recharge = self.page.locator(
                'header button:has-text("充值"), header a:has-text("充值"), '
                'button:has-text("Recharge"), a:has-text("Top up")'
            ).first
            if recharge.count() > 0 and recharge.is_visible():
                return True
        except Exception:
            pass
        try:
            logout = self.page.locator(
                'button:has-text("退出"), a:has-text("退出登录"), button:has-text("Log out"), a:has-text("Log out")'
            ).first
            if logout.count() > 0 and logout.is_visible():
                return True
        except Exception:
            pass
        try:
            # User avatar / account menu in header (logged-in shell)
            avatar = self.page.locator(
                'header img[alt*="avatar" i], header [data-testid*="avatar"], '
                'header button[aria-label*="account" i], header button[aria-label*="user" i]'
            ).first
            if avatar.count() > 0 and avatar.is_visible():
                return True
        except Exception:
            pass
        body = self.page.locator("body").inner_text()
        if "登录账户" in body:
            return False
        if "退出登录" in body or "Log out" in body:
            return True
        # Header area often shows balance like "$1.23" (never marketing 起/从)
        head = "\n".join(body.splitlines()[:25])
        if "充值" in head and "登录" not in head.split("充值")[0][-20:]:
            # 充值 present near top and not next to a login CTA
            return True
        for line in body.splitlines()[:40]:
            s = line.strip()
            if s.startswith("起") or s.startswith("从"):
                continue
            if s.startswith("$") and any(ch.isdigit() for ch in s) and len(s) < 16:
                return True
        return False

    def login(self) -> bool:
        self.page.goto("https://hero-sms.com/cn", timeout=45000)
        self.page.wait_for_timeout(3000)
        self._dismiss_cookies()

        if self._is_logged_in():
            self.soft_screenshot("login_check.png")
            return True

        # Click top-nav login button if modal not already open
        if not self._login_modal_open():
            login_btn = self.page.locator('button:has-text("登录")').first
            if login_btn.count() > 0:
                login_btn.click()
                self.page.wait_for_timeout(2000)

        # Fill email and password
        email_inp = self.page.locator('input[type="email"]').first
        if email_inp.count() > 0:
            email_inp.fill(HERO_EMAIL)
            pass_inp = self.page.locator('input[type="password"]').first
            pass_inp.fill(HERO_PASSWORD)
            self.page.wait_for_timeout(800)

            # If Turnstile iframe visible → click checkbox; otherwise submit login immediately
            has_cf = False
            try:
                has_cf = self.page.locator(
                    'iframe[src*="challenges.cloudflare.com"], iframe[src*="turnstile"], .cf-turnstile iframe'
                ).count() > 0
            except Exception:
                has_cf = False
            if has_cf and not self._turnstile_passed():
                t_end = time.time() + 20
                while time.time() < t_end and not self._turnstile_passed():
                    if self.click_turnstile_checkbox():
                        break
                    self.page.wait_for_timeout(500)
            # No captcha or already passed → click 登录 right away
            submit = self.page.locator('[data-slot="base"] button:has-text("登录"), button:has-text("登录")').last
            submit.click()
            self.page.wait_for_timeout(4000)

            # Post-submit robot error → re-solve then click login again
            for _ in range(4):
                body = self.page.locator("body").inner_text()
                if "请确认你不是机器人" in body or (self._login_modal_open() and not self._is_logged_in()):
                    self.handle_turnstile(max_wait=30)
                    wait2 = time.time() + 20
                    while time.time() < wait2 and not self._turnstile_passed():
                        self.handle_turnstile(max_wait=6)
                        self.page.wait_for_timeout(600)
                    try:
                        submit = self.page.locator('[data-slot="base"] button:has-text("登录"), button:has-text("登录")').last
                        if submit.count() > 0 and submit.is_visible():
                            submit.click()
                            self.page.wait_for_timeout(4000)
                    except Exception:
                        pass
                else:
                    break

        # Wait for modal to close
        for _ in range(10):
            if not self._login_modal_open():
                break
            self.page.wait_for_timeout(1000)

        self.soft_screenshot("login_check.png")
        ok = self._is_logged_in()
        if not ok:
            body = self.page.locator("body").inner_text()
            print(f"login_failed_snippet={body[:400]!r}", flush=True)
        return ok

    def get_balance(self) -> str:
        if not self.login():
            return "登录失败"
        body = self.page.locator("body").inner_text()
        for line in body.splitlines():
            line = line.strip()
            if line.startswith("起") or "起 $" in line or "从 $" in line:
                continue
            if line.startswith("$") and any(ch.isdigit() for ch in line) and len(line) < 20:
                return line
        if self._is_logged_in():
            return "已登录 (未解析到余额)"
        return "未登录"

    def purchase_number(self, service="OpenAI", country="泰国") -> dict:
        cur_count = check_daily_limit()
        if cur_count >= DAILY_LIMIT:
            raise RuntimeError(f"🚨 已达每日购买号码安全上限 ({cur_count}/{DAILY_LIMIT} 次)，拒绝继续购买！")

        # Reuse open session — do NOT restart browser / re-login if already in
        if not self._is_logged_in():
            if not self.login():
                raise RuntimeError("Hero-SMS 登录失败，请检查凭据与网络代理。")
        else:
            print("reuse_logged_in_session", flush=True)

        self._dismiss_cookies()

        for _ in range(15):
            overlay = self.page.locator('[data-slot="overlay"][data-state="open"]')
            if overlay.count() == 0 or not overlay.first.is_visible():
                break
            try:
                self.page.keyboard.press("Escape")
            except Exception:
                pass
            self.page.wait_for_timeout(400)

        # Go to numbers activation page (SMS), not Full rent marketing home
        try:
            self.page.goto("https://hero-sms.com/cn", timeout=45000)
            self.page.wait_for_timeout(1500)
        except Exception:
            pass

        # Clear Full rent / email mode if selected
        for label in ("Full rent", "全租", "邮件", "Emails"):
            try:
                tag = self.page.locator(f'[data-slot="chip"]:has-text("{label}"), button:has-text("{label}")').first
                if tag.count() > 0 and tag.is_visible():
                    # click Numbers / 号码 mode
                    num = self.page.locator('button:has-text("号码"), [role="tab"]:has-text("号码")').first
                    if num.count() > 0:
                        num.click()
                        self.page.wait_for_timeout(800)
                    break
            except Exception:
                pass
        try:
            num_tab = self.page.locator('button:has-text("号码"), [role="tab"]:has-text("号码")').first
            if num_tab.count() > 0 and num_tab.is_visible():
                num_tab.click()
                self.page.wait_for_timeout(500)
        except Exception:
            pass

        # Open 接收短信 if present
        sms_menu = self.page.locator('a:has-text("接收短信"), button:has-text("接收短信")').first
        if sms_menu.count() > 0:
            try:
                sms_menu.click(force=True)
                self.page.wait_for_timeout(2000)
            except Exception:
                pass

        # Service search
        search_service = self.page.locator('input[placeholder*="服务"], input[placeholder*="找服务"], input[placeholder*="Service"]').first
        if search_service.count() == 0:
            self.soft_screenshot("no_service_search.png")
            raise RuntimeError("找不到服务搜索框；未扣费")
        search_service.click()
        search_service.fill("")
        search_service.fill(service)
        self.page.wait_for_timeout(1500)
        service_item = self.page.locator(
            f'[role="option"]:has-text("{service}"), button:has-text("{service}"), '
            f'li:has-text("{service}"), div[class*="cursor"]:has-text("{service}")'
        ).first
        clicked_svc = False
        for _ in range(15):
            try:
                if service_item.count() > 0 and service_item.is_visible():
                    service_item.click()
                    clicked_svc = True
                    break
            except Exception:
                pass
            self.page.wait_for_timeout(400)
        if not clicked_svc:
            # fallback exact text
            t = self.page.locator(f'text="{service}"').first
            if t.count() > 0:
                t.click()
                clicked_svc = True
                self.page.wait_for_timeout(1500)
        if not clicked_svc:
            self.soft_screenshot("service_not_found.png")
            raise RuntimeError(f"未选中服务 {service}；未扣费")
        self.page.wait_for_timeout(1500)

        # Country
        search_country = self.page.locator('input[placeholder*="国家"], input[placeholder*="Country"]').first
        if search_country.count() == 0:
            self.soft_screenshot("no_country_search.png")
            raise RuntimeError("找不到国家搜索框；未扣费")
        search_country.click()
        search_country.fill("")
        search_country.fill(country)
        matched = False
        for _ in range(25):
            self.page.wait_for_timeout(400)
            country_item = self.page.locator(
                f'[role="option"]:has-text("{country}"), button:has-text("{country}"), '
                f'li:has-text("{country}")'
            ).first
            try:
                if country_item.count() > 0 and country_item.is_visible():
                    country_item.click()
                    matched = True
                    break
            except Exception:
                pass
        if not matched:
            self.soft_screenshot("country_wait.png")
            raise RuntimeError(f"国家列表未出现: {country}；未扣费")
        self.page.wait_for_timeout(2000)

        # Buy button — prefer explicit 购买 / Buy near OpenAI price, avoid random $0. marketing
        buy_btn = None
        for _ in range(25):
            for sel in (
                'button:has-text("以 $"):has-text("购买")',
                'button:has-text("购买")',
                'button:has-text("Buy")',
                f'button:has-text("{service}"):has-text("$")',
            ):
                cand = self.page.locator(sel).first
                try:
                    if cand.count() > 0 and cand.is_visible():
                        txt = (cand.inner_text() or "").strip()
                        # skip Full rent expensive buttons
                        if "Full rent" in txt or "全租" in txt:
                            continue
                        buy_btn = cand
                        break
                except Exception:
                    pass
            if buy_btn is not None:
                break
            self.page.wait_for_timeout(400)

        self.soft_screenshot("pre_purchase.png")
        if buy_btn is None:
            raise RuntimeError("找不到购买按钮；未扣配额")

        buy_btn.click()
        self.page.wait_for_timeout(3500)
        self.soft_screenshot("post_purchase.png")

        def _extract_phone(src: str):
            import re
            phones = []
            for line in (src or "").splitlines():
                s = line.strip().replace(" ", "")
                if s.startswith("+") and sum(ch.isdigit() for ch in s) >= 8:
                    phones.append(s)
            if phones:
                return phones[0]
            # Thailand often 66...
            m = re.search(r"(\+?66\d{8,10})", (src or "").replace(" ", ""))
            return m.group(1) if m else None

        body = self.page.locator("body").inner_text()
        phone = _extract_phone(body)

        if not phone:
            # Check purchases page without closing browser
            try:
                self.page.goto(
                    "https://hero-sms.com/purchases/numbers?tab=sms",
                    timeout=60000,
                    wait_until="domcontentloaded",
                )
                self.page.wait_for_timeout(2500)
                self.soft_screenshot("purchases_after_buy.png")
                phone = _extract_phone(self.page.locator("body").inner_text())
            except Exception as exc:
                print(f"purchases_nav_failed: {exc}", flush=True)

        if not phone:
            # Do NOT increment daily counter — purchase likely failed
            self.soft_screenshot("purchase_no_phone.png")
            return {
                "status": "failed",
                "service": service,
                "country": country,
                "phone": None,
                "daily_count": cur_count,
                "timestamp": time.time(),
                "error": "clicked buy but no phone visible; daily counter NOT incremented",
                "screenshot": str(SCREENSHOT_DIR / "purchase_no_phone.png"),
            }

        new_count = record_purchase()
        return {
            "status": "purchased",
            "service": service,
            "country": country,
            "phone": phone,
            "daily_count": new_count,
            "timestamp": time.time(),
            "screenshot": str(SCREENSHOT_DIR / "post_purchase.png"),
        }

    def wait_for_code(self, phone: str = "", timeout: int = TIMEOUT_SECONDS) -> dict:
        """Poll purchases SMS tab for a verification code; refund on timeout.

        Returns dict: {status: got_code|timeout|error, code, phone, refunded}
        """
        import re
        out = {"status": "error", "code": "", "phone": phone or "", "refunded": False}
        # Keep the same browser: only login if session actually dropped
        if not self._is_logged_in():
            if not self.login():
                out["status"] = "error"
                out["error"] = "Hero-SMS login failed before wait"
                return out
            print("relogin_during_wait", flush=True)
        else:
            print("wait_reuse_session", flush=True)

        sms_url = "https://hero-sms.com/purchases/numbers?tab=sms"
        deadline = time.time() + max(30, int(timeout))
        phone_digits = re.sub(r"\D", "", phone or "")
        phone_tail = phone_digits[-8:] if len(phone_digits) >= 8 else phone_digits
        last_body = ""

        while time.time() < deadline:
            try:
                self.page.goto(sms_url, timeout=20000)
                self.page.wait_for_timeout(2000)
                self._dismiss_cookies()
                body = self.page.locator("body").inner_text()
                last_body = body
                # Prefer rows that mention OpenAI / ChatGPT and our phone
                lines = [ln.strip() for ln in body.splitlines() if ln.strip()]
                joined = "\n".join(lines)
                candidates = []
                for m in re.finditer(r"\b(\d{4,8})\b", joined):
                    code = m.group(1)
                    # skip pure phone fragments
                    if phone_digits and code in phone_digits:
                        continue
                    # window around match
                    start = max(0, m.start() - 120)
                    end = min(len(joined), m.end() + 120)
                    window = joined[start:end].lower()
                    score = 0
                    if "openai" in window or "chatgpt" in window or "chat gpt" in window:
                        score += 2
                    if phone_tail and phone_tail in re.sub(r"\D", "", window):
                        score += 2
                    if any(k in window for k in ("code", "验证码", "otp", "sms")):
                        score += 1
                    if 4 <= len(code) <= 8:
                        candidates.append((score, code))
                candidates.sort(key=lambda x: (-x[0], -len(x[1])))
                if candidates and candidates[0][0] >= 2:
                    out["status"] = "got_code"
                    out["code"] = candidates[0][1]
                    self.soft_screenshot("wait_got_code.png")
                    return out
                # weaker fallback: 6-digit near phone_tail
                if phone_tail:
                    for m in re.finditer(r"\b(\d{6})\b", joined):
                        code = m.group(1)
                        if code in phone_digits:
                            continue
                        start = max(0, m.start() - 200)
                        end = min(len(joined), m.end() + 200)
                        window_digits = re.sub(r"\D", "", joined[start:end])
                        if phone_tail in window_digits:
                            out["status"] = "got_code"
                            out["code"] = code
                            self.soft_screenshot("wait_got_code.png")
                            return out
            except Exception as exc:
                out["last_error"] = str(exc)
            remaining = int(deadline - time.time())
            print(f"Hero-SMS wait: no code yet, {remaining}s left", flush=True)
            time.sleep(5)

        # timeout -> refund
        self.soft_screenshot("wait_timeout.png")
        refunded = self.refund_number(phone)
        out["status"] = "timeout"
        out["refunded"] = bool(refunded)
        out["error"] = "no SMS within timeout"
        return out

    def refund_number(self, phone: str = "") -> bool:
        """Best-effort refund/cancel for the active purchase row."""
        import re
        try:
            sms_url = "https://hero-sms.com/purchases/numbers?tab=sms"
            self.page.goto(sms_url, timeout=20000)
            self.page.wait_for_timeout(2000)
            self._dismiss_cookies()
            phone_digits = re.sub(r"\D", "", phone or "")
            phone_tail = phone_digits[-8:] if len(phone_digits) >= 8 else phone_digits

            # Try buttons near the phone row first
            labels = ["退款", "取消", "Cancel", "Refund", "Report", "报告", "问题"]
            clicked = False
            if phone_tail:
                row = self.page.locator(f"tr:has-text('{phone_tail}'), div:has-text('{phone_tail}')").first
                if row.count() > 0:
                    for lab in labels:
                        btn = row.locator(f"button:has-text('{lab}'), a:has-text('{lab}')").first
                        try:
                            if btn.count() > 0 and btn.is_visible():
                                btn.click()
                                clicked = True
                                break
                        except Exception:
                            pass
            if not clicked:
                for lab in labels:
                    btn = self.page.locator(f"button:has-text('{lab}'), a:has-text('{lab}')").first
                    try:
                        if btn.count() > 0 and btn.is_visible():
                            btn.click()
                            clicked = True
                            break
                    except Exception:
                        pass
            if clicked:
                self.page.wait_for_timeout(1500)
                # confirm dialogs
                for lab in ("确认", "Confirm", "Yes", "确定", "OK"):
                    conf = self.page.locator(f"button:has-text('{lab}')").first
                    try:
                        if conf.count() > 0 and conf.is_visible():
                            conf.click()
                            self.page.wait_for_timeout(1000)
                            break
                    except Exception:
                        pass
                self.soft_screenshot("refund_clicked.png")
                return True
            self.soft_screenshot("refund_not_found.png")
            return False
        except Exception:
            return False




def main():
    parser = argparse.ArgumentParser(description="Hero-SMS automation client")
    sub = parser.add_subparsers(dest="cmd")

    sub.add_parser("status", help="Check login and balance")
    sub.add_parser("limit", help="Check daily purchase limit")
    sub.add_parser("serve", help="Login once; read JSON cmds from stdin (buy/wait/refund/quit). Keeps browser open.")

    buy_p = sub.add_parser("buy", help="Purchase a phone number")
    buy_p.add_argument("--service", default="OpenAI")
    buy_p.add_argument("--country", default="泰国")

    wait_p = sub.add_parser("wait", help="Poll for SMS code; refund on timeout")
    wait_p.add_argument("--phone", default="", help="Purchased phone number to match")
    wait_p.add_argument("--timeout", type=int, default=TIMEOUT_SECONDS)

    refund_p = sub.add_parser("refund", help="Refund/cancel a purchase by phone")
    refund_p.add_argument("--phone", default="")

    args = parser.parse_args()

    if args.cmd == "limit":
        cnt = check_daily_limit()
        print(f"今日已购买号码次数: {cnt}/{DAILY_LIMIT}")
        return

    client = HeroSMSClient()
    try:
        client.start()
        if args.cmd in (None, "status"):
            bal = client.get_balance()
            cnt = check_daily_limit()
            print(f"Hero-SMS 状态: {bal} | 今日购买: {cnt}/{DAILY_LIMIT}")
        elif args.cmd == "serve":
            # One browser session for the whole OpenAI phone flow.
            if not client.login():
                print(json.dumps({"status": "error", "error": "login_failed"}, ensure_ascii=False), flush=True)
                sys.exit(2)
            print(json.dumps({"status": "ready", "logged_in": True}, ensure_ascii=False), flush=True)
            for line in sys.stdin:
                line = (line or "").strip()
                if not line:
                    continue
                try:
                    req = json.loads(line)
                except Exception as exc:
                    print(json.dumps({"status": "error", "error": f"bad_json: {exc}"}, ensure_ascii=False), flush=True)
                    continue
                cmd = (req.get("cmd") or "").strip()
                if cmd == "quit":
                    print(json.dumps({"status": "bye"}, ensure_ascii=False), flush=True)
                    break
                try:
                    if cmd == "buy":
                        res = client.purchase_number(req.get("service") or "OpenAI", req.get("country") or "泰国")
                        print(json.dumps(res, ensure_ascii=False), flush=True)
                    elif cmd == "wait":
                        res = client.wait_for_code(phone=req.get("phone") or "", timeout=int(req.get("timeout") or TIMEOUT_SECONDS))
                        print(json.dumps(res, ensure_ascii=False), flush=True)
                    elif cmd == "refund":
                        ok = client.refund_number(req.get("phone") or "")
                        print(json.dumps({"status": "refunded" if ok else "not_found", "phone": req.get("phone") or ""}, ensure_ascii=False), flush=True)
                    elif cmd == "ping":
                        print(json.dumps({"status": "ok", "logged_in": client._is_logged_in()}, ensure_ascii=False), flush=True)
                    else:
                        print(json.dumps({"status": "error", "error": f"unknown_cmd:{cmd}"}, ensure_ascii=False), flush=True)
                except Exception as exc:
                    print(json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False), flush=True)
        elif args.cmd == "buy":
            res = client.purchase_number(args.service, args.country)
            print(json.dumps(res, indent=2, ensure_ascii=False))
            if res.get("status") != "purchased" or not res.get("phone"):
                sys.exit(2)
        elif args.cmd == "wait":
            res = client.wait_for_code(phone=args.phone, timeout=args.timeout)
            print(json.dumps(res, indent=2, ensure_ascii=False))
            if res.get("status") != "got_code":
                sys.exit(2)
        elif args.cmd == "refund":
            ok = client.refund_number(args.phone)
            print(json.dumps({"status": "refunded" if ok else "not_found", "phone": args.phone}, ensure_ascii=False))
            if not ok:
                sys.exit(2)
    finally:
        client.close()


if __name__ == "__main__":
    main()
