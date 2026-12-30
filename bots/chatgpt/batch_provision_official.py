#!/usr/bin/env python3
"""ChatGPT 账号池批量自动化扩充引擎 (Official OAuth + Hero-SMS)

完整端到端流程:
  1. 从微软账号库 accounts.txt 读取未使用的 Outlook 邮箱
  2. 启动 codex login (PKCE OAuth) 并截获授权 URL
  3. 使用 Playwright 自动完成 OpenAI → 微软 OAuth 登录
  4. 如需手机验证，自动联动 Hero-SMS 泰国号码接码
  5. OAuth 回调后 codex 自动写入 auth.json (含 refresh_token)
  6. 将 auth.json 固化到独立 CODEX_HOME 并入库 config.json
  7. 实机探活验证

安全限制:
  - Hero-SMS 每日接码上限 10 次
  - 每次接码超时 5 分钟 (300s)
  - 同国家连续 2 枚号无码触发熔断
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path

# ── 路径常量 ──────────────────────────────────────────────
BASE_DIR = Path("/home/ubuntu/ai-group-chat")
CHATGPT_DIR = BASE_DIR / "chatgpt"
CONFIG_PATH = CHATGPT_DIR / "config.json"
HOMES_DIR = CHATGPT_DIR / "homes"
ACCOUNTS_TXT = Path("/home/ubuntu/softwares/antigravity-skills/email_login_cursor/data/accounts.txt")
_HERO_API_SCRIPT = BASE_DIR / "agy/skills/hero-sms-verification/scripts/hero_sms_api.py"
_HERO_API_KEY_FILE = BASE_DIR / "workspace/state/hero_sms_api_key.json"
if _HERO_API_SCRIPT.exists() and (os.environ.get("HERO_SMS_API_KEY") or _HERO_API_KEY_FILE.exists() or os.environ.get("USE_HERO_API") == "1"):
    HERO_SMS_SCRIPT = _HERO_API_SCRIPT
else:
    HERO_SMS_SCRIPT = BASE_DIR / "agy/skills/hero-sms-verification/scripts/hero_sms.py"
STATE_DIR = BASE_DIR / "workspace/state"
LOG_FILE = CHATGPT_DIR / "batch_provision.log"
GOLDEN_TEMPLATE = HOMES_DIR / "acct1"       # 已知健康的母本 (有 sqlite 骨架)
REAL_CODEX_HOME = Path("/home/ubuntu/.codex")
PROXY = "http://127.0.0.1:7890"
HERO_SMS_USAGE = STATE_DIR / "hero_sms_usage.json"
DAILY_SMS_LIMIT = 10
XVFB_DISPLAY = os.environ.get("PROVISION_DISPLAY", ":0")

# ── 日志 ─────────────────────────────────────────────────

def soft_screenshot(page, path, timeout_ms: int = 8000) -> None:
    if os.environ.get("SKIP_SOFT_SCREENSHOT", "").strip().lower() in ("1","true","yes","on"):
        return
    """Best-effort screenshot; never abort the OAuth flow on font/load hangs."""
    try:
        page.screenshot(path=str(path), timeout=timeout_ms)
    except Exception as e:
        try:
            name = Path(path).name
        except Exception:
            name = str(path)
        log(f"  soft_screenshot {name}: {e}", "WARN")



def abort_if_account_dead(page, result: dict) -> bool:
    """Stop immediately on account_deactivated; never buy Hero for dead accounts."""
    try:
        url = page.url or ""
        txt = ""
        try:
            txt = page.locator("body").inner_text(timeout=3000) or ""
        except Exception:
            txt = page.content()[:8000]
        low = (url + " " + txt).lower()
        if "account_deactivated" in low or "账号已停用" in txt or "account has been deactivated" in low:
            result["error"] = "account_deactivated (OpenAI 账号停用，禁止再 Hero/重试)"
            log(f"  🛑 {result['error']}", "ERROR")
            return True
    except Exception as exc:
        log(f"  abort_if_account_dead warn: {exc}", "WARN")
    return False


def click_session_ended_login(page) -> bool:
    """Handle auth.openai.com consent '你的会话已结束' → 登录."""
    try:
        txt = ""
        try:
            txt = page.locator("body").inner_text(timeout=3000) or ""
        except Exception:
            pass
        if "会话已结束" not in txt and "session has ended" not in txt.lower() and "sign-in-with-chatgpt/codex/consent" not in (page.url or ""):
            return False
        log("  检测到「会话已结束」consent，点击登录…")
        for sel in [
            'button:has-text("登录")',
            'button:has-text("Log in")',
            'button:has-text("Log In")',
            'a:has-text("登录")',
            'a:has-text("Log in")',
        ]:
            loc = page.locator(sel).first
            if loc.count() > 0:
                try:
                    loc.click(timeout=5000)
                    page.wait_for_timeout(2000)
                    return True
                except Exception:
                    continue
        # JS fallback
        page.evaluate(r"""() => {
          const btns=[...document.querySelectorAll('button,a')];
          const b=btns.find(x => /登录|log\s*in/i.test((x.innerText||x.textContent||'').trim()));
          if (b) b.click();
        }""")
        page.wait_for_timeout(2000)
        return True
    except Exception as exc:
        log(f"  click_session_ended_login: {exc}", "WARN")
        return False


def log(msg: str, level: str = "INFO"):
    ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts}] [{level}] {msg}"
    print(line, flush=True)
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(line + "\n")


# ── 账号库 ───────────────────────────────────────────────
def load_ms_accounts() -> list[dict]:
    """读取微软 Outlook 账号库"""
    accounts = []
    with open(ACCOUNTS_TXT, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = [p.strip() for p in line.split("----")]
            if len(parts) >= 3:
                note_parts = parts[2].split("#")
                accounts.append({
                    "email": parts[0],
                    "email_password": parts[1],
                    "account_password": note_parts[0].strip(),
                    "note": note_parts[1].strip() if len(note_parts) > 1 else "",
                })
    return accounts


def load_config() -> dict:
    if CONFIG_PATH.exists():
        with open(CONFIG_PATH, encoding="utf-8") as f:
            return json.load(f)
    return {"strategy": "balance", "model": "gpt-6-luna", "reasoning": "low", "accounts": []}


def save_config(cfg: dict):
    tmp = str(CONFIG_PATH) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, str(CONFIG_PATH))


def get_existing_emails(cfg: dict) -> set:
    return {a.get("email", "").lower() for a in cfg.get("accounts", [])}


def next_ms_name(cfg: dict) -> str:
    """Next free acct-msXX slot.

    CRITICAL: also skip homes/*/auth.json that already hold a refresh_token,
    even if that account was never written into config.json. Reusing such a
    CODEX_HOME for a different email and running `codex login` can revoke the
    previous OpenAI session while leaving the old auth.json on disk.
    """
    existing = {a["name"] for a in cfg.get("accounts", [])}
    for p in HOMES_DIR.glob("acct-ms*/auth.json"):
        try:
            if p.stat().st_size < 500:
                continue
            data = json.loads(p.read_text(encoding="utf-8"))
            if (data.get("tokens") or {}).get("refresh_token"):
                existing.add(p.parent.name)
        except Exception:
            existing.add(p.parent.name)
    nums = []
    for name in existing:
        m = re.match(r"^acct-ms(\d+)$", name)
        if m:
            nums.append(int(m.group(1)))
    n = (max(nums) + 1) if nums else 1
    while f"acct-ms{n:02d}" in existing:
        n += 1
    return f"acct-ms{n:02d}"


# ── Hero-SMS 接码配额 ───────────────────────────────────
def hero_sms_used_today() -> int:
    today = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).strftime("%Y-%m-%d")
    if HERO_SMS_USAGE.exists():
        try:
            data = json.loads(HERO_SMS_USAGE.read_text(encoding="utf-8"))
            return data.get(today, 0)
        except Exception:
            pass
    return 0


def hero_sms_record():
    today = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).strftime("%Y-%m-%d")
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    data = {}
    if HERO_SMS_USAGE.exists():
        try:
            data = json.loads(HERO_SMS_USAGE.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    data[today] = data.get(today, 0) + 1
    HERO_SMS_USAGE.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return data[today]


# ── 工具函数 ─────────────────────────────────────────────
def find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("", 0))
        return s.getsockname()[1]


def ensure_xvfb():
    """确保 Xvfb 在指定 DISPLAY 运行；真实桌面 :0 直接跳过"""
    if XVFB_DISPLAY in (":0", "0"):
        log(f"使用真实桌面 DISPLAY={XVFB_DISPLAY}，跳过 Xvfb")
        return
    display_num = XVFB_DISPLAY.lstrip(":")
    # 检查是否已运行
    result = subprocess.run(["pgrep", "-a", "Xvfb"], capture_output=True, text=True)
    if f":{display_num}" in result.stdout:
        return
    subprocess.Popen(
        ["Xvfb", XVFB_DISPLAY, "-screen", "0", "1366x900x24", "-nolisten", "tcp"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    time.sleep(1)
    log(f"已启动 Xvfb on {XVFB_DISPLAY}")


def init_acct_home(name: str) -> Path:
    """创建独立 CODEX_HOME 目录, 从母本复制 sqlite 骨架"""
    target = HOMES_DIR / name
    target.mkdir(parents=True, exist_ok=True)

    # 从母本复制基础 sqlite 数据库骨架 (防止 codex 报错)
    if GOLDEN_TEMPLATE.exists():
        for item in ("state_5.sqlite", "goals_1.sqlite", "queue_1.sqlite",
                      "logs_2.sqlite", "thread_history_1.sqlite", "memories_1.sqlite",
                      "installation_id", "version.json"):
            src = GOLDEN_TEMPLATE / item
            dst = target / item
            if src.exists() and not dst.exists():
                shutil.copy2(str(src), str(dst))

    # 写入离线插件市场 config.toml (避免网络超时卡死)
    config_toml = '''model = "gpt-6-luna"
review_model = "gpt-6-luna"
model_reasoning_effort = "low"
model_context_window = 272000
model_auto_compact_token_limit = 272000

[desktop]
followUpQueueMode = "queue"
appearanceTheme = "dark"

[marketplaces.openai-bundled]
source_type = "local"
source = "/home/ubuntu/.codex/.tmp/bundled-marketplaces/openai-bundled"

[marketplaces.openai-primary-runtime]
source_type = "local"
source = "/home/ubuntu/.cache/codex-runtimes/codex-primary-runtime/plugins/openai-primary-runtime"

[projects."/home/ubuntu/ai-group-chat/workspace"]
trust_level = "trusted"
'''
    (target / "config.toml").write_text(config_toml, encoding="utf-8")
    (target / ".sandbox_migration").write_text("ok\n", encoding="utf-8")

    # 创建必要的子目录
    for subdir in ("sessions", "log", "shell_snapshots", "thread-writer-locks",
                   "skills", "tmp"):
        (target / subdir).mkdir(exist_ok=True)

    return target


# ── 核心: 单账号 OAuth 登录流程 ────────────────────────────
def provision_single_account(
    acct_name: str,
    email: str,
    email_password: str,
    account_password: str,
    note: str = "",
    screenshot_dir: Path | None = None,
) -> dict:
    """
    对单个微软账号执行完整的 ChatGPT 官方 OAuth 登录。

    返回:
      {"success": bool, "email": str, "acct_name": str, "error": str, "auth_mode": str}
    """
    try:
        from patchright.sync_api import sync_playwright
        log("  使用 patchright（降低 Cloudflare 检测）")
    except Exception:
        from playwright.sync_api import sync_playwright
        log("  patchright 不可用，回退 playwright")

    result = {"success": False, "email": email, "acct_name": acct_name, "error": "", "auth_mode": ""}
    acct_home = init_acct_home(acct_name)
    existing_auth = acct_home / "auth.json"
    if existing_auth.exists() and existing_auth.stat().st_size >= 500 and not os.environ.get("FORCE_REAUTH"):
        try:
            prev = json.loads(existing_auth.read_text(encoding="utf-8"))
            prev_rt = (prev.get("tokens") or {}).get("refresh_token")
            prev_email = ""
            # best-effort email from id_token not required; block any live RT
            if prev_rt:
                result["error"] = (
                    f"拒绝复用 {acct_name}: homes/{acct_name}/auth.json 已有 refresh_token。"
                    f"换新槽位或显式 FORCE_REAUTH=1（会作废旧会话）"
                )
                log(f"  ❌ {result['error']}")
                return result
        except Exception as e:
            result["error"] = f"拒绝复用 {acct_name}: 无法解析已有 auth.json ({e})"
            log(f"  ❌ {result['error']}")
            return result
    ss_dir = screenshot_dir or (CHATGPT_DIR / "screenshots")
    ss_dir.mkdir(parents=True, exist_ok=True)

    log(f"▶ 开始处理 {acct_name} ({email})")

    # ── Step 1: 启动 codex login 并截获授权 URL ──
    codex_env = os.environ.copy()
    codex_env["CODEX_HOME"] = str(acct_home)
    codex_env["BROWSER"] = "echo"  # 防止自动打开浏览器, 改为打印 URL
    codex_env["DISPLAY"] = os.environ.get("DISPLAY", XVFB_DISPLAY)
    codex_env.setdefault("XAUTHORITY", os.environ.get("XAUTHORITY", "/run/user/1000/gdm/Xauthority"))
    codex_env["http_proxy"] = PROXY
    codex_env["https_proxy"] = PROXY
    codex_env["all_proxy"] = PROXY

    log(f"  启动 codex login (CODEX_HOME={acct_home})")
    codex_proc = subprocess.Popen(
        ["codex", "login"],
        env=codex_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )

    # 等待并解析出授权 URL 和本地回调端口
    auth_url = None
    callback_port = None
    deadline = time.time() + 15
    output_lines = []
    while time.time() < deadline:
        line = codex_proc.stdout.readline()
        if not line:
            if codex_proc.poll() is not None:
                break
            time.sleep(0.1)
            continue
        line = line.strip()
        output_lines.append(line)
        log(f"  [codex] {line}")

        # 解析本地端口
        m = re.search(r"localhost:(\d+)", line)
        if m and not callback_port:
            callback_port = int(m.group(1))

        # 解析授权 URL
        if "auth.openai.com" in line and "authorize" in line:
            auth_url = line.strip()
            break

    if not auth_url:
        result["error"] = f"未能获取 OAuth 授权 URL. codex 输出: {' | '.join(output_lines[-5:])}"
        log(f"  ✗ {result['error']}", "ERROR")
        codex_proc.terminate()
        return result

    log(f"  ✓ 获取到授权 URL (callback port: {callback_port})")

    # ── Step 2: Playwright 自动化 OAuth 登录 ──
    pw = None
    browser_ctx = None
    try:
        pw = sync_playwright().start()
        # Always use Clash mixed-port for Playwright. TUN-only Chrome often gets
        # ERR_CONNECTION_RESET/TIMED_OUT on auth.openai.com even when curl works.
        launch_kwargs = dict(
            headless=False,
            args=[
                "--disable-blink-features=AutomationControlled",
                "--no-first-run",
                "--no-sandbox",
                "--disable-dev-shm-usage",
                "--disable-quic",
                "--disable-extensions",
                "--disable-sync",
                "--disable-background-networking",
            ],
            ignore_default_args=["--enable-automation"],
            # OpenAI via Clash; MS login blank/hang via proxy → DIRECT bypass
            proxy={
                "server": PROXY,
                "bypass": "login.live.com,*.live.com,*.microsoft.com,*.microsoftonline.com,*.office.com,*.office.net,localhost,127.0.0.1",
            },
        )
        log(f"  Playwright 走 mixed-port 代理: {PROXY}")
        try:
            browser_ctx = pw.chromium.launch(channel="chrome", **launch_kwargs)
            log("  Playwright 使用系统 Chrome")
        except Exception as launch_exc:
            log(f"  channel=chrome 失败 ({launch_exc}); 回退 chromium")
            browser_ctx = pw.chromium.launch(**launch_kwargs)
        page = browser_ctx.new_page()
        page.set_default_timeout(60000)

        log(f"  正在打开 OpenAI 授权页面...")
        last_goto_err = None
        for attempt in range(3):
            try:
                page.goto(auth_url, wait_until="domcontentloaded", timeout=90000)
                last_goto_err = None
                break
            except Exception as goto_exc:
                last_goto_err = goto_exc
                log(f"  goto 尝试 {attempt+1}/3 失败: {goto_exc}")
                page.wait_for_timeout(2000)
        if last_goto_err is not None:
            raise last_goto_err
        page.wait_for_timeout(2000)
        # Wait out Cloudflare managed challenge / Turnstile before clicking Microsoft
        log("  等待 Cloudflare / 登录页就绪...")
        ready = False
        for cf_i in range(60):
            url = page.url or ""
            try:
                body = page.locator("body").inner_text(timeout=2000) or ""
            except Exception:
                body = ""
            if "__cf_chl" in url or "Just a moment" in body or "Checking your browser" in body or "请稍候" in body:
                log(f"  Cloudflare 挑战中 ({cf_i+1}/60)...")
                _handle_turnstile(page, max_wait=3)
                page.wait_for_timeout(2000)
                continue
            ms_vis = page.locator('button:has-text("Microsoft"), button:has-text("微软")').count() > 0
            email_vis = page.locator('input[type="email"], input[name="email"]').count() > 0
            if ms_vis or email_vis or "欢迎回来" in body or "Welcome back" in body:
                log(f"  登录页就绪: {url[:90]}")
                if abort_if_account_dead(page, result):
                    return result
                click_session_ended_login(page)
                if abort_if_account_dead(page, result):
                    return result
                ready = True
                break
            _handle_turnstile(page, max_wait=2)
            page.wait_for_timeout(1500)
        if not ready:
            soft_screenshot(page, str(ss_dir / f"{acct_name}_01_cf_stuck.png"))
            log("  Cloudflare/登录页未就绪，继续尝试", "WARN")
        try:
            soft_screenshot(page, str(ss_dir / f"{acct_name}_01_auth_page.png"), 1500)
        except Exception as e:
            log(f"  screenshot auth_page: {e}", "WARN")
        page.wait_for_timeout(500)
        soft_screenshot(page, str(ss_dir / f"{acct_name}_01_auth_page.png"))

        # Recover OpenAI "Oops, an error occurred" / Route Error 500
        for _ in range(3):
            try:
                body = page.locator("body").inner_text()
            except Exception:
                body = ""
            if "Oops, an error occurred" in body or "Route Error" in body or "Try again" in body:
                log("  检测到 OpenAI 错误页，点击 Try again")
                try:
                    page.locator('button:has-text("Try again"), a:has-text("Try again")').first.click(timeout=5000)
                except Exception:
                    page.reload(wait_until="domcontentloaded")
                page.wait_for_timeout(3000)
                soft_screenshot(page, str(ss_dir / f"{acct_name}_01b_after_try_again.png"))
            else:
                break

        # ── Outlook: 优先点「使用 Microsoft 账户继续」；否则填邮箱再点继续并等待跳转 ──
        log(f"  邮箱: {email}（微软账号：先邮箱+继续，再 Microsoft 按钮）")
        is_ms = any(x in email.lower() for x in ("@outlook.", "@hotmail.", "@live.", "@msn."))
        # Email-first: OpenAI routes Outlook to Microsoft more reliably than the MS button under proxy
        if is_ms:
            try:
                email_input = page.locator('input[name="email"], input[type="email"], input[id="email-input"]').first
                if email_input.count() > 0 and email_input.is_visible():
                    log("  优先：填邮箱并点继续（Outlook→Microsoft）")
                    try:
                        email_input.click(force=True, timeout=5000)
                    except Exception:
                        pass
                    try:
                        email_input.fill("")
                        email_input.fill(email, force=True)
                    except Exception:
                        page.evaluate(
                            """(val) => {
                              const el = document.querySelector('input[name="email"], input[type="email"], input[id="email-input"]');
                              if (!el) return;
                              const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
                              setter.call(el, val);
                              el.dispatchEvent(new Event('input', {bubbles:true}));
                              el.dispatchEvent(new Event('change', {bubbles:true}));
                            }""",
                            email,
                        )
                    page.wait_for_timeout(500)
                    cont = page.locator('button:has-text("继续"), button:has-text("Continue"), button[type="submit"]').first
                    if cont.count() > 0:
                        # Do not require expect_navigation — Outlook→MS often same-doc or slow proxy
                        try:
                            cont.click(force=True, timeout=8000)
                        except Exception:
                            page.evaluate("""() => {
                              const b=[...document.querySelectorAll('button')].find(x=>/继续|Continue/i.test(x.innerText||''));
                              if (b) b.click();
                            }""")
                    # Poll for MS redirect / password / about-you (~4s)
                    try:
                        email_input.press("Enter")
                    except Exception:
                        pass
                    for _ in range(8):
                        u = page.url or ""
                        if re.search(r"login\.(microsoftonline|live)\.com|microsoftonline\.com|account\.live\.com", u):
                            break
                        if "password" in u or "about-you" in u or "email-verification" in u or "add-phone" in u:
                            break
                        for pg in list(page.context.pages):
                            if re.search(r"login\.(microsoftonline|live)\.com", pg.url or ""):
                                page = pg
                                break
                        else:
                            page.wait_for_timeout(500)
                            continue
                        break
                    page.wait_for_timeout(1500)
                    soft_screenshot(page, str(ss_dir / f"{acct_name}_02_emailfirst.png"))
                    log(f"  邮箱继续后 URL: {(page.url or '')[:100]}")
            except Exception as e:
                log(f"  邮箱优先失败: {e}", "WARN")
        ms_btn = page.locator('button:has-text("Microsoft"), button:has-text("微软")').first
        if is_ms and ms_btn.count() > 0 and ms_btn.is_visible() and not re.search(r"login\.(microsoftonline|live)\.com|microsoft\.com", page.url or ""):
            for ms_try in range(5):
                log(f"  点击「使用 Microsoft 账户继续」 (try {ms_try+1}/5)")
                # Dismiss common overlays that steal clicks (Google Translate, cookie, etc.)
                try:
                    page.evaluate("""() => {
                      for (const sel of ['#google_translate_element','.skiptranslate','iframe.goog-te-banner-frame','.cf-turnstile']) {
                        document.querySelectorAll(sel).forEach(el => { try { el.remove(); } catch(e){} });
                      }
                      document.querySelectorAll('[aria-label*="翻译"], [aria-label*="Translate"]').forEach(el => { try { el.remove(); } catch(e){} });
                    }""")
                except Exception:
                    pass
                navigated = False
                # Click Microsoft then poll URL (avoid 45s load-wait)
                try:
                    ms = page.locator('button:has-text("Microsoft"), button:has-text("微软")').first
                    clicked = ""
                    if ms.count() > 0:
                        box = ms.bounding_box()
                        if box:
                            page.mouse.click(box["x"] + box["width"]/2, box["y"] + box["height"]/2)
                            clicked = "mouse"
                            log("  Microsoft mouse click via bbox")
                        else:
                            ms.click(force=True, timeout=3000)
                            clicked = "force"
                    if not clicked:
                        clicked = page.evaluate("""() => {
                          const b = document.querySelector('button[value="microsoft"], button[name="intent"][value="microsoft"]');
                          if (b) { b.click(); return 'value'; }
                          return '';
                        }""") or ""
                    log(f"  Microsoft click: {clicked or 'none'}")
                    for _ in range(8):
                        u = page.url or ""
                        if re.search(r"login\.(microsoftonline|live)\.com|microsoftonline\.com|account\.live\.com", u):
                            navigated = True
                            break
                        for pg in list(page.context.pages):
                            if re.search(r"login\.(microsoftonline|live)\.com|microsoftonline\.com|account\.live\.com", pg.url or ""):
                                page = pg
                                navigated = True
                                break
                        if navigated:
                            break
                        page.wait_for_timeout(500)
                    if not navigated:
                        log(f"  Microsoft 跳转未到 (url={(page.url or '')[:100]})")
                except Exception as e:
                    log(f"  Microsoft 点击/轮询: {e}")

                if not navigated:
                    try:
                        with page.expect_popup(timeout=2000) as pop_info:
                            page.evaluate("""() => {
                              const b = document.querySelector('button[value="microsoft"]');
                              if (b) b.click();
                            }""")
                        pop = pop_info.value
                        pop.wait_for_load_state("domcontentloaded", timeout=45000)
                        page = pop
                        log(f"  微软弹窗: {page.url[:90]}")
                    except Exception as e2:
                        log(f"  Microsoft 弹窗等待: {e2}")
                        page.wait_for_timeout(2000)
                        # last resort: submit associated form
                        try:
                            page.evaluate("""() => {
                              const b = document.querySelector('button[value="microsoft"]');
                              if (b && b.form) { b.form.requestSubmit(b); }
                            }""")
                            page.wait_for_timeout(5000)
                        except Exception:
                            pass
                # URL poll (same tab slow redirect)
                for _ in range(15):
                    if re.search(r"login\.(microsoftonline|live)\.com", page.url or ""):
                        break
                    for pg in page.context.pages:
                        if re.search(r"login\.(microsoftonline|live)\.com", pg.url or ""):
                            page = pg
                            break
                    else:
                        page.wait_for_timeout(1000)
                        continue
                    break
                page.wait_for_timeout(500)
                # popup / other tab
                for pg in page.context.pages:
                    if re.search(r"login\.(microsoftonline|live)\.com", pg.url):
                        page = pg
                        log(f"  切换到微软登录页: {pg.url[:80]}")
                        break
                if re.search(r"login\.(microsoftonline|live)\.com", page.url or ""):
                    break
                # OpenAI error page after MS click
                try:
                    body = page.locator("body").inner_text()
                except Exception:
                    body = ""
                if "Oops, an error occurred" in body or "Route Error" in body:
                    log("  MS 点击后 OpenAI 500，Try again 后重试")
                    try:
                        page.locator('button:has-text("Try again")').first.click(timeout=5000)
                    except Exception:
                        page.goto(auth_url, wait_until="domcontentloaded", timeout=90000)
                    page.wait_for_timeout(2500)
                    ms_btn = page.locator('button:has-text("Microsoft"), button:has-text("微软")').first
                    continue
                # after first MS failure, also try email+继续 (OpenAI often routes Outlook to MS)
                if ms_try >= 1:
                    try:
                        log("  MS 未跳转，改走邮箱+继续 回退")
                        email_input = page.locator('input[name="email"], input[type="email"], input[id="email-input"]').first
                        if email_input.count() > 0:
                            # React Aria label overlays the input; force click / JS fill
                            try:
                                email_input.click(force=True, timeout=5000)
                            except Exception:
                                pass
                            try:
                                email_input.fill("")
                                email_input.fill(email, force=True)
                            except Exception:
                                page.evaluate(
                                    """([sel, val]) => {
                                      const el = document.querySelector(sel);
                                      if (!el) return;
                                      el.focus();
                                      el.value = val;
                                      el.dispatchEvent(new Event('input', {bubbles:true}));
                                      el.dispatchEvent(new Event('change', {bubbles:true}));
                                    }""",
                                    ['input[name="email"], input[type="email"], input[id="email-input"]', email],
                                )
                            page.wait_for_timeout(400)
                            continue_btn = page.locator('button:has-text("继续"), button:has-text("Continue"), button[type="submit"]').first
                            if continue_btn.count() > 0:
                                continue_btn.click(force=True)
                                page.wait_for_timeout(6000)
                    except Exception as exc:
                        log(f"  邮箱回退失败: {exc}", "WARN")
                # still on openai login — force click again
                ms_btn = page.locator('button:has-text("Microsoft"), button:has-text("微软")').first
                if ms_btn.count() > 0:
                    try:
                        ms_btn.click(force=True)
                        page.wait_for_timeout(5000)
                    except Exception:
                        pass
                for pg in page.context.pages:
                    if re.search(r"login\.(microsoftonline|live)\.com", pg.url):
                        page = pg
                        break
                if re.search(r"login\.(microsoftonline|live)\.com", page.url or ""):
                    break
        else:
            email_input = page.locator('input[name="email"], input[type="email"], input[id="email-input"]').first
            if email_input.count() > 0:
                try:
                    email_input.click(force=True, timeout=5000)
                except Exception:
                    pass
                try:
                    email_input.fill("")
                    email_input.fill(email, force=True)
                except Exception:
                    page.evaluate(
                        """([sel, val]) => {
                          const el = document.querySelector(sel);
                          if (!el) return;
                          el.focus();
                          el.value = val;
                          el.dispatchEvent(new Event('input', {bubbles:true}));
                          el.dispatchEvent(new Event('change', {bubbles:true}));
                        }""",
                        ['input[name="email"], input[type="email"], input[id="email-input"]', email],
                    )
                page.wait_for_timeout(400)
                continue_btn = page.locator('button:has-text("继续"), button:has-text("Continue"), button[type="submit"]').first
                if continue_btn.count() > 0:
                    continue_btn.click(force=True)
                    try:
                        page.wait_for_load_state("domcontentloaded", timeout=15000)
                        page.wait_for_timeout(2000)
                        # 若仍停在欢迎页，再点一次继续
                        if page.locator('text=欢迎回来').count() > 0 and page.locator('input[type="password"]').count() == 0:
                            log("  仍在欢迎页，强制再点继续")
                            continue_btn.click(force=True)
                            page.wait_for_timeout(4000)
                    except Exception as e:
                        log(f"  继续后等待异常: {e}")

        soft_screenshot(page, str(ss_dir / f"{acct_name}_02_after_email.png"))

        # 若 Microsoft 开了新标签，切过去
        for pg in list(page.context.pages):
            if re.search(r"login\.(microsoftonline|live)\.com", pg.url):
                page = pg
                log(f"  使用微软页: {page.url[:90]}")
                break

        # ── 处理微软 OAuth 登录页面 ──
        current_url = page.url
        log(f"  当前页面: {current_url[:80]}...")

        if "login.microsoftonline.com" in current_url or "login.live.com" in current_url:
            log(f"  检测到微软 OAuth 页面，开始完整登录...")
            # Settle: live.com via proxy can briefly close/replace the document
            try:
                page.wait_for_load_state("domcontentloaded", timeout=30000)
            except Exception:
                pass
            page.wait_for_timeout(2000)
            if page.is_closed():
                # Prefer any still-open MS tab
                for pg in list(page.context.pages):
                    if re.search(r"login\.(microsoftonline|live)\.com", pg.url or ""):
                        page = pg
                        log(f"  原页已关，改用仍打开的微软页: {pg.url[:80]}")
                        break
                else:
                    raise RuntimeError("微软登录页在切换后被关闭（browser/page closed）")
            # Blank white MS pages: reload a few times until fields appear
            fields = 'input[name="loginfmt"], input[type="email"], input[name="passwd"], input[type="password"]'
            for reload_i in range(4):
                try:
                    if page.is_closed():
                        raise RuntimeError("page closed before wait_for_selector")
                    page.wait_for_selector(fields, timeout=15000)
                    break
                except Exception as e:
                    log(f"  微软页字段等待 ({reload_i+1}/4): {e}")
                    if "closed" in str(e).lower():
                        for pg in list(page.context.pages):
                            if re.search(r"login\.(microsoftonline|live)\.com", pg.url or ""):
                                page = pg
                                log(f"  字段等待时页已关，切换: {pg.url[:80]}")
                                break
                        else:
                            raise
                    click_session_ended_login(page)
                    if abort_if_account_dead(page, result):
                        return result
                    try:
                        page.reload(wait_until="domcontentloaded", timeout=60000)
                        page.wait_for_timeout(3000)
                    except Exception as rel_exc:
                        log(f"  微软页 reload: {rel_exc}")

            # Email step (may already be filled by OpenAI handoff)
            for _ in range(3):
                ms_email = page.locator('input[name="loginfmt"], input[type="email"]').first
                ms_pwd = page.locator('input[name="passwd"], input[type="password"]').first
                try:
                    email_vis = ms_email.count() > 0 and ms_email.is_visible()
                except Exception:
                    email_vis = False
                try:
                    pwd_vis = ms_pwd.count() > 0 and ms_pwd.is_visible()
                except Exception:
                    pwd_vis = False
                if pwd_vis:
                    break
                if email_vis:
                    try:
                        cur = ms_email.input_value() or ""
                    except Exception:
                        cur = ""
                    if email.lower() not in cur.lower():
                        ms_email.fill("")
                        ms_email.fill(email)
                    page.wait_for_timeout(400)
                    next_btn = page.locator('#idSIButton9, input[type="submit"], button[type="submit"]').first
                    if next_btn.count() > 0:
                        next_btn.click()
                        page.wait_for_timeout(2500)
                    try:
                        page.wait_for_selector('input[name="passwd"], input[type="password"]', timeout=15000)
                        break
                    except Exception:
                        continue
                else:
                    page.wait_for_timeout(1000)

            # Password step
            ms_pwd = page.locator('input[name="passwd"], input[type="password"]').first
            if ms_pwd.count() > 0:
                try:
                    page.wait_for_selector('input[name="passwd"], input[type="password"]', timeout=15000)
                except Exception:
                    pass
                if ms_pwd.is_visible():
                    # 微软邮箱登录必须用第二段 邮箱密码，第三段是 Cursor 密码
                    ms_pwd.fill(email_password)
                    page.wait_for_timeout(400)
                    sign_in_btn = page.locator('#idSIButton9, input[type="submit"], button[type="submit"]').first
                    if sign_in_btn.count() > 0:
                        sign_in_btn.click()
                        page.wait_for_timeout(5000)
                else:
                    log("  ⚠ 密码框不可见", "WARN")
            else:
                log("  ⚠ 未找到密码框", "WARN")

            soft_screenshot(page, str(ss_dir / f"{acct_name}_03_after_ms_login.png"))

            # KMSI / stay signed in (up to a few rounds)
            for _ in range(4):
                stay_signed = page.locator(
                    '#idSIButton9, input[type="submit"][value="Yes"], input[type="submit"][value="是"], button:has-text("Yes"), button:has-text("是")'
                ).first
                dont_show = page.locator('input[name="DontShowAgain"]').first
                try:
                    if dont_show.count() > 0 and dont_show.is_visible():
                        dont_show.check()
                except Exception:
                    pass
                try:
                    if stay_signed.count() > 0 and stay_signed.is_visible():
                        # Only click if we're on KMSI / confirm, not still on password
                        body = ""
                        try:
                            body = page.locator("body").inner_text()
                        except Exception:
                            pass
                        if any(k in body for k in ("保持登录", "Stay signed in", "Don't show this", "不再显示")) or "passwd" not in page.content().lower():
                            stay_signed.click()
                            page.wait_for_timeout(3000)
                            continue
                except Exception:
                    pass
                break

        elif "auth.openai.com" in current_url:
            # Outlook/Hotmail: OpenAI password page is wrong path — force Microsoft SSO
            if is_ms:
                log("  OpenAI 密码页：微软邮箱改点 Microsoft SSO（勿填邮箱密码）")
                for ms_try in range(6):
                    if re.search(r"login\.(microsoftonline|live)\.com", page.url or ""):
                        break
                    # Prefer explicit Microsoft intent buttons / social row
                    clicked = False
                    try:
                        clicked = page.evaluate("""() => {
                          const sels = [
                            'button[value="microsoft"]',
                            'button[name="intent"][value="microsoft"]',
                            'button[data-provider="microsoft"]',
                            'a[href*="microsoft"]',
                          ];
                          for (const s of sels) {
                            const el = document.querySelector(s);
                            if (el) { el.click(); return true; }
                          }
                          const nodes = [...document.querySelectorAll('button, a, [role="button"]')];
                          const t = nodes.find(x => /Microsoft|微软|Continue with Microsoft|使用 Microsoft/i.test(x.innerText||x.getAttribute('aria-label')||''));
                          if (t) { t.click(); return true; }
                          return false;
                        }""")
                    except Exception as e:
                        log(f"  MS SSO evaluate: {e}", "WARN")
                    if not clicked:
                        ms_btn = page.locator('button:has-text("Microsoft"), button:has-text("微软"), a:has-text("Microsoft")').first
                        try:
                            if ms_btn.count() > 0 and ms_btn.is_visible():
                                ms_btn.click(force=True)
                                clicked = True
                        except Exception:
                            pass
                    # Wait for MS navigation or popup
                    try:
                        page.wait_for_url(re.compile(r"login\.(microsoftonline|live)\.com"), timeout=8000)
                    except Exception:
                        for pg in list(page.context.pages):
                            if re.search(r"login\.(microsoftonline|live)\.com", pg.url or ""):
                                page = pg
                                break
                        page.wait_for_timeout(1500)
                    log(f"  MS SSO try {ms_try+1}/6 → {(page.url or '')[:100]}")
                # If still on OpenAI password after tries, go back to /log-in and click Microsoft
                if not re.search(r"login\.(microsoftonline|live)\.com", page.url or ""):
                    try:
                        log("  仍停在 OpenAI 密码页，回 /log-in 点 Microsoft")
                        page.goto("https://auth.openai.com/log-in", wait_until="domcontentloaded", timeout=30000)
                        page.wait_for_timeout(2000)
                        page.evaluate("""() => {
                          const b = document.querySelector('button[value="microsoft"], button[name="intent"][value="microsoft"]');
                          if (b) { b.click(); return; }
                          const t = [...document.querySelectorAll('button')].find(x => /Microsoft|微软/.test(x.innerText||''));
                          if (t) t.click();
                        }""")
                        try:
                            page.wait_for_url(re.compile(r"login\.(microsoftonline|live)\.com"), timeout=20000)
                        except Exception:
                            for pg in list(page.context.pages):
                                if re.search(r"login\.(microsoftonline|live)\.com", pg.url or ""):
                                    page = pg
                                    break
                    except Exception as e:
                        log(f"  回退 Microsoft 失败: {e}", "WARN")
                # After landing on MS, fall through by re-entering MS branch via recursion-like recheck
                current_url = page.url or ""
                if "login.microsoftonline.com" in current_url or "login.live.com" in current_url:
                    log(f"  已到微软页，继续密码登录: {current_url[:90]}")
                    ms_email = page.locator('input[name="loginfmt"], input[type="email"]').first
                    ms_pwd = page.locator('input[name="passwd"], input[type="password"]').first
                    try:
                        if ms_email.count() > 0 and ms_email.is_visible():
                            cur = ""
                            try:
                                cur = ms_email.input_value() or ""
                            except Exception:
                                pass
                            if email.lower() not in cur.lower():
                                ms_email.fill("")
                                ms_email.fill(email)
                            page.wait_for_timeout(400)
                            next_btn = page.locator('#idSIButton9, input[type="submit"], button[type="submit"]').first
                            if next_btn.count() > 0:
                                next_btn.click()
                                page.wait_for_timeout(2500)
                    except Exception as e:
                        log(f"  微软邮箱步: {e}", "WARN")
                    try:
                        page.wait_for_selector('input[name="passwd"], input[type="password"]', timeout=15000)
                    except Exception:
                        pass
                    ms_pwd = page.locator('input[name="passwd"], input[type="password"]').first
                    if ms_pwd.count() > 0 and ms_pwd.is_visible():
                        ms_pwd.fill(email_password)
                        page.wait_for_timeout(400)
                        sign_in_btn = page.locator('#idSIButton9, input[type="submit"], button[type="submit"]').first
                        if sign_in_btn.count() > 0:
                            sign_in_btn.click()
                            page.wait_for_timeout(5000)
                    soft_screenshot(page, str(ss_dir / f"{acct_name}_03_after_ms_login.png"))
                    for _ in range(4):
                        stay_signed = page.locator(
                            '#idSIButton9, input[type="submit"][value="Yes"], input[type="submit"][value="是"], button:has-text("Yes"), button:has-text("是")'
                        ).first
                        dont_show = page.locator('input[name="DontShowAgain"]').first
                        try:
                            if dont_show.count() > 0 and dont_show.is_visible():
                                dont_show.check()
                        except Exception:
                            pass
                        try:
                            if stay_signed.count() > 0 and stay_signed.is_visible():
                                body = ""
                                try:
                                    body = page.locator("body").inner_text()
                                except Exception:
                                    pass
                                if any(k in body for k in ("保持登录", "Stay signed in", "Don't show this", "不再显示")) or "passwd" not in page.content().lower():
                                    stay_signed.click()
                                    page.wait_for_timeout(3000)
                                    continue
                        except Exception:
                            pass
                        break
            else:
                # non-MS: fill OpenAI password
                pwd_input = page.locator('input[type="password"]').first
                if pwd_input.count() > 0 and pwd_input.is_visible():
                    pwd_input.fill(email_password)
                    page.wait_for_timeout(500)
                    submit_btn = page.locator('button[type="submit"], button:has-text("Continue")').first
                    if submit_btn.count() > 0:
                        submit_btn.click()
                        page.wait_for_timeout(5000)

        soft_screenshot(page, str(ss_dir / f"{acct_name}_04_post_auth.png"))

        # ── 轮询等待手机验证 / OpenAI 授权页（微软跳转可能较慢）──
        phone_verification_needed = False
        poll_deadline = time.time() + 120
        body_text = ""
        current_url = page.url
        cf_clicks = 0
        while time.time() < poll_deadline:
            # switch to newest matching tab if any
            for pg in list(page.context.pages):
                u = pg.url or ""
                if any(x in u for x in ("auth.openai.com", "chatgpt.com", "login.live.com", "login.microsoftonline.com", "phone")):
                    page = pg
            try:
                current_url = page.url
                body_text = page.locator("body").inner_text()
            except Exception:
                page.wait_for_timeout(1000)
                continue
            low = (body_text or "").lower()
            # Cloudflare interstitial after MS redirect — must clear before phone page
            if any(k in (body_text or "") for k in ("正在进行安全验证", "请验证您是真人", "Verify you are human", "Just a moment")) \
                    or "challenges.cloudflare.com" in (current_url or ""):
                if cf_clicks < 8:
                    log(f"  检测到 Cloudflare，尝试 Turnstile (#{cf_clicks+1})")
                    _handle_turnstile(page, max_wait=8)
                    cf_clicks += 1
                    page.wait_for_timeout(2500)
                    continue
            # 仅 OpenAI 手机验证页；勿把微软登录/验证码文案当成 OpenAI 接码
            on_openai_phone = bool(re.search(r"auth\.openai\.com/.*(add-phone|phone|verify)", current_url or "", re.I))
            openai_phone_text = any(kw in low for kw in [
                "verify your phone", "add a phone number", "phone number", "手机号",
                "phone verification", "add phone", "add-phone", "你的手机号码",
            ])
            if on_openai_phone or (openai_phone_text and "auth.openai.com" in (current_url or "")):
                phone_verification_needed = True
                log(f"  检测到手机验证相关页: {current_url[:90]}")
                break
            # OAuth may already be completing
            if "localhost:1455" in (current_url or "") or (acct_home / "auth.json").exists():
                log("  已到回调或 auth 已出现，跳过手机验证等待")
                break
            if "auth.openai.com" in (current_url or "") and any(k in low for k in ("authorize", "allow", "continue")) \
                    and "安全验证" not in (body_text or "") and "cloudflare" not in low:
                log(f"  已到 OpenAI 授权页: {current_url[:90]}")
                break
            page.wait_for_timeout(1500)

        soft_screenshot(page, str(ss_dir / f"{acct_name}_04b_after_poll.png"))

        if phone_verification_needed:
            log(f"  ⚠ 检测到手机验证页面，启动 Hero-SMS 接码流程...")
            sms_used = hero_sms_used_today()
            if sms_used >= DAILY_SMS_LIMIT:
                result["error"] = f"Hero-SMS 今日已用 {sms_used}/{DAILY_SMS_LIMIT} 次，达到上限！"
                log(f"  ✗ {result['error']}", "ERROR")
                codex_proc.terminate()
                return result

            # 从 Hero-SMS 购买泰国号码
            os.environ["CURRENT_PROVISION_EMAIL"] = email
            phone_result = buy_hero_sms_number(page, ss_dir, acct_name)
            if not phone_result.get("success"):
                result["error"] = f"Hero-SMS 接码失败: {phone_result.get('error', 'unknown')}"
                log(f"  ✗ {result['error']}", "ERROR")
                codex_proc.terminate()
                return result

            phone_number = phone_result["phone_number"]
            log(f"  ✓ 获得泰国号码: {phone_number}")
            digits = "".join(ch for ch in phone_number if ch.isdigit())
            national = digits[2:] if digits.startswith("66") and len(digits) > 2 else digits

            # OpenAI 默认常停在美国(+1)：必须先切到泰国(+66)再填国内号
            try:
                country_btn = page.locator('button:has-text("+1"), button:has-text("美国"), button:has-text("United States")').first
                if country_btn.count() == 0:
                    country_btn = page.locator('[aria-label*="country" i], [data-testid*="country" i]').first
                if country_btn.count() == 0:
                    country_btn = page.locator('button').filter(has_text="+").first
                if country_btn.count() > 0 and country_btn.is_visible():
                    country_btn.click(timeout=5000)
                    page.wait_for_timeout(800)
                    search = page.locator('input[placeholder*="Search" i], input[placeholder*="搜索"], input[type="search"]').first
                    if search.count() > 0:
                        search.fill("Thailand")
                        page.wait_for_timeout(700)
                    clicked = False
                    for sel in (
                        'button:has-text("Thailand")',
                        'button:has-text("泰国")',
                        'div[role="option"]:has-text("Thailand")',
                        'li:has-text("Thailand")',
                        'div[role="option"]:has-text("泰国")',
                        'text=Thailand (+66)',
                        'text=泰国',
                    ):
                        loc = page.locator(sel).first
                        if loc.count() > 0:
                            try:
                                loc.click(timeout=4000)
                                clicked = True
                                break
                            except Exception:
                                continue
                    if not clicked:
                        page.get_by_text("Thailand", exact=False).first.click(timeout=5000)
                    page.wait_for_timeout(800)
                    log("  已选择国家/地区: 泰国 (+66)")
            except Exception as exc:
                log(f"  切换泰国区号失败(将仍尝试填号): {exc}", "WARN")

            phone_input = page.locator('input[type="tel"], input[name="phone"], input[autocomplete="tel"]').first
            if phone_input.count() > 0:
                try:
                    phone_input.click(timeout=3000)
                    phone_input.fill("")
                    page.wait_for_timeout(200)
                    phone_input.fill(national)
                    page.wait_for_timeout(400)
                    try:
                        cur = phone_input.evaluate("el => el.value") or ""
                    except Exception:
                        cur = ""
                    if len("".join(ch for ch in cur if ch.isdigit())) < 8:
                        phone_input.fill("+" + digits if not phone_number.startswith("+") else phone_number)
                    log(f"  已填手机号 national={national} raw={phone_number}")
                except Exception as exc:
                    log(f"  填手机号失败: {exc}", "WARN")
                page.wait_for_timeout(500)
                send_btn = page.locator('button:has-text("Send code"), button:has-text("Send"), button:has-text("发送"), button:has-text("继续"), button:has-text("Continue"), button[type="submit"]').first
                if send_btn.count() > 0:
                    send_btn.click()
                    page.wait_for_timeout(4000)

            soft_screenshot(page, str(ss_dir / f"{acct_name}_05_phone_sent.png"))
            try:
                body_now = page.locator("body").inner_text() or ""
                if "电话号码是必填项" in body_now or "Phone number is required" in body_now:
                    log("  ⚠ 填号后仍提示电话必填，可能未切到泰国区号", "WARN")
            except Exception:
                pass
            log(f"  已发送验证码，开始盯码...")

            # 等待验证码 (从 Hero-SMS 获取)
            code = wait_for_sms_code(phone_result, timeout=300)
            if not code:
                result["error"] = "等待验证码超时 (300s)"
                log(f"  ✗ {result['error']}", "ERROR")
                try:
                    env = os.environ.copy()
                    env["DISPLAY"] = os.environ.get("PROVISION_DISPLAY", os.environ.get("DISPLAY", ":0"))
                    env.setdefault("http_proxy", PROXY)
                    env.setdefault("https_proxy", PROXY)
                    subprocess.run(
                        [sys.executable, str(HERO_SMS_SCRIPT), "refund", "--phone", phone_number],
                        capture_output=True, text=True, timeout=180, env=env,
                    )
                except Exception as refund_exc:
                    log(f"  refund after timeout failed: {refund_exc}", "WARN")
                codex_proc.terminate()
                return result

            log(f"  ✓ 收到验证码: {code}")

            # 填入验证码
            code_input = page.locator('input[type="text"], input[name="code"], input[inputmode="numeric"]').first
            if code_input.count() > 0:
                code_input.fill(code)
                page.wait_for_timeout(500)
                verify_btn = page.locator('button:has-text("Verify"), button:has-text("验证"), button[type="submit"]').first
                if verify_btn.count() > 0:
                    verify_btn.click()
                    page.wait_for_timeout(5000)

            soft_screenshot(page, str(ss_dir / f"{acct_name}_06_code_verified.png"))

        def _body():
            try:
                return page.locator("body").inner_text() or ""
            except Exception:
                return ""

        def _click_retry_if_route_error() -> bool:
            body = _body()
            if ("糟糕，出错了" in body) or ("Route Error" in body) or ("Invalid content type" in body):
                log("  检测到 OpenAI Route Error，点击重试", "WARN")
                soft_screenshot(page, str(ss_dir / f"{acct_name}_06c_route_error.png"))
                btn = page.locator('button:has-text("重试"), button:has-text("Retry"), a:has-text("重试")').first
                if btn.count() > 0:
                    try:
                        btn.click(timeout=5000)
                    except Exception as exc:
                        log(f"  重试点击失败: {exc}", "WARN")
                        return False
                    page.wait_for_timeout(4000)
                    return True
                return False
            return False

        # 验证码后偶发 Route Error / 会话失效：先重试再进资料页
        for _ in range(3):
            body = _body()
            if ("会话已失效" in body) or ("invalid_state" in body) or ("请重新开始" in body):
                log("  检测到 OAuth 会话失效(invalid_state)，点击重试", "WARN")
                soft_screenshot(page, str(ss_dir / f"{acct_name}_06d_session_expired.png"))
                btn = page.locator('button:has-text("重试"), button:has-text("Retry")').first
                if btn.count() > 0:
                    try:
                        btn.click(timeout=5000)
                        page.wait_for_timeout(4000)
                    except Exception as exc:
                        log(f"  会话失效重试点击失败: {exc}", "WARN")
                else:
                    break
                continue
            if not _click_retry_if_route_error():
                break

        # ── 新账号资料页：姓名/年龄（勿用裸「年龄」，会误匹配页脚）──
        for _ in range(6):
            _click_retry_if_route_error()
            body_text = _body()
            if any(k in body_text for k in ("你的年龄是多少", "How old are you", "About you")):
                log("  检测到年龄/资料页，填写成年年龄并继续")
                age_input = page.locator('input[placeholder*="年龄"], input[name*="age" i], input[placeholder*="Age" i]').first
                if age_input.count() == 0:
                    age_input = page.locator('input[type="text"], input[type="number"]').nth(1)
                try:
                    if age_input.count() > 0:
                        try:
                            age_input.click(timeout=3000)
                        except Exception:
                            pass
                        page.evaluate(
                            """(el) => { el.disabled=false; el.removeAttribute('disabled'); el.value='28';
                            el.dispatchEvent(new Event('input',{bubbles:true}));
                            el.dispatchEvent(new Event('change',{bubbles:true})); }""",
                            age_input.element_handle(),
                        )
                        page.wait_for_timeout(400)
                except Exception as exc:
                    log(f"  填年龄失败: {exc}", "WARN")
                cont = page.locator('button:has-text("继续"), button:has-text("Continue")').first
                if cont.count() > 0:
                    cont.click()
                    page.wait_for_timeout(4000)
                soft_screenshot(page, str(ss_dir / f"{acct_name}_06b_after_age.png"))
                continue
            break

        # ── 检查是否有额外的同意/授权页面 ──
        for _ in range(8):
            _click_retry_if_route_error()
            body_text = _body()
            low = body_text.lower()
            if any(kw in low for kw in ["authorize", "allow", "consent", "agree"]) or "授权" in body_text:
                allow_btn = page.locator('button:has-text("Allow"), button:has-text("Authorize"), button:has-text("Continue"), button:has-text("继续"), button:has-text("允许")').first
                if allow_btn.count() > 0:
                    allow_btn.click()
                    page.wait_for_timeout(3000)
                    continue
            if any(k in body_text for k in ("你的年龄是多少", "How old are you")):
                age_input = page.locator('input[placeholder*="年龄"], input[type="number"], input[type="text"]').nth(1)
                try:
                    age_input.fill("28")
                except Exception:
                    pass
                cont = page.locator('button:has-text("继续"), button:has-text("Continue")').first
                if cont.count() > 0:
                    cont.click()
                    page.wait_for_timeout(3000)
                continue
            break

        # ── 等待 OAuth 回调完成 ──
        log(f"  等待 codex login 接收 OAuth 回调...")
        # codex login 应该在浏览器完成授权后自动收到回调并写入 auth.json
        callback_deadline = time.time() + 150
        auth_written = False
        auth_path = acct_home / "auth.json"

        while time.time() < callback_deadline:
            try:
                _click_retry_if_route_error()
            except Exception:
                pass
            try:
                click_session_ended_login(page)
            except Exception:
                pass
            try:
                u = page.url or ""
                if "consent" in u or "sign-in-with-chatgpt" in u:
                    btn = page.locator('button:has-text("继续"), button:has-text("Continue"), button:has-text("允许"), button:has-text("Allow")').first
                    if btn.count() > 0 and btn.is_visible():
                        btn.click(force=True)
                        page.wait_for_timeout(1500)
            except Exception:
                pass
            if codex_proc.poll() is not None:
                # codex 进程已退出
                break
            if auth_path.exists():
                try:
                    with open(auth_path, encoding="utf-8") as af:
                        auth_data = json.load(af)
                    tokens = auth_data.get("tokens", {})
                    if tokens.get("refresh_token"):
                        auth_written = True
                        break
                except (json.JSONDecodeError, IOError):
                    pass
            time.sleep(1)

        # 如果 codex 还没退出，再多等一下
        if not auth_written:
            try:
                codex_proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                codex_proc.terminate()

            # 再次检查
            if auth_path.exists():
                try:
                    with open(auth_path, encoding="utf-8") as af:
                        auth_data = json.load(af)
                    if auth_data.get("tokens", {}).get("refresh_token"):
                        auth_written = True
                except Exception:
                    pass

        soft_screenshot(page, str(ss_dir / f"{acct_name}_07_final.png"))

        if not auth_written:
            # 尝试读取 codex 输出以获取错误信息
            remaining = ""
            try:
                remaining = codex_proc.stdout.read()
            except Exception:
                pass
            result["error"] = f"OAuth 回调超时，auth.json 未写入. codex 输出: {remaining[-200:]}"
            log(f"  ✗ {result['error']}", "ERROR")
            return result

        # ── 验证 auth.json ──
        with open(auth_path, encoding="utf-8") as af:
            auth_data = json.load(af)

        tokens = auth_data.get("tokens", {})
        auth_mode = auth_data.get("auth_mode", "")
        has_refresh = bool(tokens.get("refresh_token"))
        has_access = bool(tokens.get("access_token"))
        account_id = tokens.get("account_id", "")

        log(f"  auth.json 验证: mode={auth_mode}, has_refresh={has_refresh}, has_access={has_access}, account_id={account_id[:12]}...")

        if not has_refresh:
            result["error"] = "auth.json 中缺少 refresh_token"
            log(f"  ✗ {result['error']}", "ERROR")
            return result

        result["success"] = True
        result["auth_mode"] = auth_mode
        result["account_id"] = account_id
        log(f"  ✓ {acct_name} ({email}) OAuth 登录成功！refresh_token 已固化")

    except Exception as exc:
        result["error"] = f"Playwright 异常: {traceback.format_exc()[-300:]}"
        log(f"  ✗ {result['error']}", "ERROR")
    finally:
        # Hero 会话在整次账号处理结束后再关，避免登录成功又关窗重登
        try:
            close_hero_session()
        except Exception:
            pass
        if browser_ctx:
            try:
                browser_ctx.close()
            except Exception:
                pass
        if pw:
            try:
                pw.stop()
            except Exception:
                pass
        # 确保 codex 进程退出
        if codex_proc.poll() is None:
            codex_proc.terminate()
            try:
                codex_proc.wait(timeout=5)
            except Exception:
                codex_proc.kill()

    return result


# ── Hero-SMS 接码子流程（同一浏览器会话，登录后不关窗） ──
class HeroSMSSession:
    """Long-lived hero_sms.py `serve` process: login once, then buy/wait/refund."""

    def __init__(self):
        self.proc = None
        self.env = None

    def start(self) -> dict:
        if self.proc and self.proc.poll() is None:
            return {"status": "ready"}
        self.env = os.environ.copy()
        self.env["DISPLAY"] = os.environ.get("PROVISION_DISPLAY", os.environ.get("DISPLAY", ":0"))
        hero_proxy = os.environ.get("HERO_SMS_PROXY", PROXY).strip()
        if hero_proxy.lower() in ("", "direct", "none", "off", "0"):
            self.env["HERO_SMS_PROXY"] = "direct"
            for k in ("http_proxy","https_proxy","all_proxy","HTTP_PROXY","HTTPS_PROXY","ALL_PROXY"):
                self.env.pop(k, None)
            log("  启动 Hero-SMS serve（直连，登录一次，会话不关）")
        else:
            self.env.setdefault("http_proxy", PROXY)
            self.env.setdefault("https_proxy", PROXY)
            self.env.setdefault("all_proxy", PROXY)
            self.env["HERO_SMS_PROXY"] = hero_proxy
            log("  启动 Hero-SMS serve（登录一次，会话不关）")
        self.proc = subprocess.Popen(
            [sys.executable, str(HERO_SMS_SCRIPT), "serve"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            env=self.env,
        )
        ready = self._read_json(timeout=180)
        if not ready or ready.get("status") != "ready":
            self.close()
            raise RuntimeError(f"Hero-SMS serve 登录失败: {ready}")
        log("  ✓ Hero-SMS 已登录，浏览器保持打开")
        return ready

    def _read_json(self, timeout: float = 240) -> dict | None:
        import select
        deadline = time.time() + timeout
        buf = ""
        while time.time() < deadline:
            if self.proc.poll() is not None:
                rest = ""
                try:
                    rest = self.proc.stdout.read() or ""
                except Exception:
                    pass
                buf += rest
                break
            r, _, _ = select.select([self.proc.stdout], [], [], 1.0)
            if not r:
                continue
            line = self.proc.stdout.readline()
            if not line:
                continue
            line = line.strip()
            if not line:
                continue
            log(f"  [hero] {line[:300]}")
            if line.startswith("{"):
                try:
                    return json.loads(line)
                except Exception:
                    # accumulate multi-line json
                    buf = line
                    while time.time() < deadline:
                        more = self.proc.stdout.readline()
                        if not more:
                            break
                        buf += more
                        try:
                            return json.loads(buf)
                        except Exception:
                            continue
        if buf.strip().startswith("{"):
            try:
                return json.loads(buf[buf.find("{"):buf.rfind("}")+1])
            except Exception:
                pass
        return None

    def request(self, payload: dict, timeout: float = 300) -> dict:
        if not self.proc or self.proc.poll() is not None:
            self.start()
        line = json.dumps(payload, ensure_ascii=False) + "\n"
        assert self.proc.stdin is not None
        self.proc.stdin.write(line)
        self.proc.stdin.flush()
        data = self._read_json(timeout=timeout)
        return data or {"status": "error", "error": "no_response"}

    def close(self):
        if not self.proc:
            return
        try:
            if self.proc.poll() is None and self.proc.stdin:
                self.proc.stdin.write(json.dumps({"cmd": "quit"}) + "\n")
                self.proc.stdin.flush()
                self.proc.wait(timeout=15)
        except Exception:
            try:
                self.proc.terminate()
            except Exception:
                pass
        self.proc = None


_HERO_SESSION: HeroSMSSession | None = None


def get_hero_session() -> HeroSMSSession:
    global _HERO_SESSION
    if _HERO_SESSION is None:
        _HERO_SESSION = HeroSMSSession()
    if _HERO_SESSION.proc is None or _HERO_SESSION.proc.poll() is not None:
        _HERO_SESSION.start()
    return _HERO_SESSION


def close_hero_session():
    global _HERO_SESSION
    if _HERO_SESSION is not None:
        _HERO_SESSION.close()
        _HERO_SESSION = None


def buy_hero_sms_number(openai_page, ss_dir: Path, acct_name: str) -> dict:
    """Buy via persistent Hero serve session (no re-login / no browser restart)."""
    result = {"success": False, "phone_number": "", "error": ""}
    pre = (os.environ.get("PREBOUGHT_HERO_PHONE") or "").strip()

    def _normalize_hero_phone(raw: str) -> str:
        digits = "".join(ch for ch in raw if ch.isdigit())
        if digits.startswith("66"):
            return "+" + digits
        if digits.startswith("0"):
            return "+66" + digits[1:]
        if raw.strip().startswith("+"):
            return raw.strip().replace(" ", "")
        return "+66" + digits

    # REQUIRE_USER_HERO=1: never auto-buy; poll pending_hero_phone.txt up to 15 min
    if not pre and (os.environ.get("REQUIRE_USER_HERO") or "").strip() in ("1", "true", "True", "yes", "on"):
        pending = CHATGPT_DIR / "state" / "pending_hero_phone.txt"
        waiting_marker = CHATGPT_DIR / "state" / "WAITING_USER_HERO"
        email_hint = (os.environ.get("CURRENT_PROVISION_EMAIL") or "").strip()
        ts = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S %z")
        try:
            waiting_marker.write_text(
                f"email={email_hint}\nacct_name={acct_name}\nts={ts}\npending={pending}\n"
                f"action=drop Thailand Hero phone into pending_hero_phone.txt; SMS code into state/sms_inbox/<phone>.txt\n",
                encoding="utf-8",
            )
        except Exception as exc:
            log(f"  WAITING_USER_HERO write warn: {exc}", "WARN")
        log(f"  REQUIRE_USER_HERO=1: polling {pending} up to 15 min (no auto-buy)")
        deadline = time.time() + 15 * 60
        while time.time() < deadline:
            try:
                if pending.exists():
                    raw = pending.read_text(encoding="utf-8").strip().splitlines()[0].strip()
                    if raw:
                        phone = _normalize_hero_phone(raw)
                        os.environ["PREBOUGHT_HERO_PHONE"] = phone
                        try:
                            pending.rename(pending.with_suffix(pending.suffix + f".used-{int(time.time())}"))
                        except Exception:
                            try:
                                pending.write_text("", encoding="utf-8")
                            except Exception:
                                pass
                        try:
                            waiting_marker.unlink(missing_ok=True)
                        except Exception:
                            pass
                        log(f"  使用用户提供 Hero 号（跳过购买）: {phone}")
                        result["success"] = True
                        result["phone_number"] = phone
                        result["hero_meta"] = {"status": "prebought", "phone": phone, "source": "pending_hero_phone"}
                        return result
            except Exception as exc:
                log(f"  pending_hero_phone poll warn: {exc}", "WARN")
            time.sleep(3)
        result["error"] = "WAITING_USER_HERO"
        log("  ✗ WAITING_USER_HERO timeout (15 min); did not auto-buy", "ERROR")
        return result

    if pre:
        phone = _normalize_hero_phone(pre)
        log(f"  使用预购 Hero 号（跳过购买）: {phone}")
        result["success"] = True
        result["phone_number"] = phone
        result["hero_meta"] = {"status": "prebought", "phone": phone}
        return result
    try:
        sess = get_hero_session()
        log("  Hero serve: buy OpenAI / 泰国（同会话）")
        data = sess.request({"cmd": "buy", "service": "OpenAI", "country": "泰国"}, timeout=240)
        phone = (data.get("phone") or "").strip() if isinstance(data, dict) else ""
        if not phone or data.get("status") != "purchased":
            result["error"] = f"buy failed: {data}"
            return result
        result["success"] = True
        result["phone_number"] = phone
        result["hero_meta"] = data
        log(f"  Hero-SMS purchased {phone}")
        return result
    except Exception as exc:
        result["error"] = f"Hero-SMS session error: {exc}"
        return result


def wait_for_sms_code(hero_result: dict, timeout: int = 300) -> str:
    """Race Hero serve wait with a shared inbox file (box/manual code drop)."""
    phone = (hero_result.get("phone_number") or hero_result.get("phone") or "").strip()
    log(f"  Hero serve: wait phone={phone} timeout={timeout}")
    # PREBOUGHT_SMS_INBOX may be a file path, a directory, or a junk flag like "1"
    _inbox_env = (os.environ.get("PREBOUGHT_SMS_INBOX") or "").strip()
    if _inbox_env in ("", "0", "1", "true", "True", "yes", "on"):
        inbox = Path(f"/home/ubuntu/ai-group-chat/chatgpt/state/sms_inbox/{phone}.txt")
    else:
        cand = Path(_inbox_env)
        inbox = cand / f"{phone}.txt" if cand.is_dir() or not cand.suffix else cand
    inbox.parent.mkdir(parents=True, exist_ok=True)
    # Clear stale code from a previous attempt so we don't submit an old OTP
    try:
        if inbox.exists():
            inbox.write_text("", encoding="utf-8")
    except Exception:
        pass
    deadline = time.time() + timeout

    def _read_inbox() -> str:
        try:
            if not inbox.exists():
                return ""
            code = inbox.read_text(encoding="utf-8").strip()
            if code and code.isdigit() and 4 <= len(code) <= 8:
                return code
        except Exception:
            pass
        return ""

    # Prefer inbox (box Hero bridge). Only touch Hero serve when not prebought.
    prebought = bool((os.environ.get("PREBOUGHT_HERO_PHONE") or "").strip())
    while time.time() < deadline:
        code = _read_inbox()
        if code:
            log(f"  ✓ 从 inbox 读到验证码: {code}")
            return code
        remaining = int(deadline - time.time())
        if remaining <= 0:
            break
        if prebought:
            # Hybrid: Hero stays on box; poll inbox only
            time.sleep(2)
            continue
        chunk = min(20, remaining)
        try:
            sess = get_hero_session()
            data = sess.request({"cmd": "wait", "phone": phone, "timeout": chunk}, timeout=chunk + 45)
            if isinstance(data, dict) and data.get("status") == "got_code":
                return str(data.get("code") or "").strip()
            if isinstance(data, dict) and data.get("status") not in ("timeout", "got_code"):
                log(f"  hero wait chunk: {data}", "WARN")
        except Exception as exc:
            log(f"  hero wait chunk error: {exc}", "WARN")
        code = _read_inbox()
        if code:
            log(f"  ✓ 从 inbox 读到验证码: {code}")
            return code
        time.sleep(2)
    return ""


def _handle_turnstile(page, max_wait=10):
    """处理 Cloudflare Turnstile 验证"""
    t0 = time.time()
    while time.time() - t0 < max_wait:
        try:
            # Visible checkbox label on interstitial
            for sel in (
                'text=请验证您是真人',
                'text=Verify you are human',
                'input[type="checkbox"]',
            ):
                loc = page.locator(sel).first
                if loc.count() > 0:
                    try:
                        if loc.is_visible():
                            loc.click(timeout=2000)
                            time.sleep(2)
                    except Exception:
                        pass
            ifr = page.locator('iframe[src*="challenges.cloudflare.com"], iframe[src*="turnstile"]').first
            if ifr.count() > 0:
                box = ifr.bounding_box()
                if box:
                    page.mouse.click(box["x"] + 28, box["y"] + box["height"] / 2)
                    time.sleep(2)
                    # success markers
                    body = ""
                    try:
                        body = page.locator("body").inner_text()
                    except Exception:
                        pass
                    if not any(k in body for k in ("正在进行安全验证", "请验证您是真人", "Verify you are human", "Just a moment")):
                        return True
        except Exception:
            pass
        time.sleep(1)
    return False


# ── 入库与探活 ──────────────────────────────────────────
def _clear_status_after_seed(acct_name: str) -> None:
    """Drop stale invalid cooldown after fresh auth.json (pool.clear_status_after_seed)."""
    try:
        sys.path.insert(0, str(CHATGPT_DIR))
        import pool as _pool  # noqa: WPS433
        _pool.clear_status_after_seed(acct_name)
        log(f"  ✓ 已清除 {acct_name} 的陈旧 invalid 状态")
    except Exception as exc:
        log(f"  ⚠ 清除 status 失败: {exc}", "WARN")


def register_to_pool(acct_name: str, email: str, account_id: str, note: str):
    """将账号注册到 config.json 账号池"""
    cfg = load_config()

    # 检查是否已存在
    for a in cfg.get("accounts", []):
        if a.get("name") == acct_name or a.get("email", "").lower() == email.lower():
            a["enabled"] = True
            a["plan"] = "free"
            a["account_id"] = account_id
            a["note"] = note
            save_config(cfg)
            log(f"  ✓ 已更新池中已有账号: {acct_name}")
            return

    cfg["accounts"].append({
        "name": acct_name,
        "enabled": True,
        "email": email,
        "plan": "free",
        "account_id": account_id,
        "note": note,
    })
    save_config(cfg)
    log(f"  ✓ 新账号已注册入池: {acct_name} ({email})")


def probe_account(acct_name: str) -> bool:
    """实机探活 - 使用 codex exec 执行简单命令验证 token 有效性"""
    acct_home = HOMES_DIR / acct_name
    env = os.environ.copy()
    env["CODEX_HOME"] = str(acct_home)
    env["http_proxy"] = PROXY
    env["https_proxy"] = PROXY
    env["all_proxy"] = PROXY
    env["DISPLAY"] = XVFB_DISPLAY

    try:
        res = subprocess.run(
            ["codex", "exec", "--skip-git-repo-check", "echo probe_ok"],
            env=env, capture_output=True, text=True, timeout=30,
        )
        if res.returncode == 0:
            log(f"  ✓ 探活成功: {acct_name}")
            return True
        log(f"  ✗ 探活失败 (exit {res.returncode}): {(res.stdout + res.stderr)[-150:]}", "WARN")
        return False
    except subprocess.TimeoutExpired:
        log(f"  ✗ 探活超时 (30s): {acct_name}", "WARN")
        return False
    except Exception as exc:
        log(f"  ✗ 探活异常: {exc}", "WARN")
        return False


# ── 主入口 ──────────────────────────────────────────────
def main():
    parser = argparse.ArgumentParser(description="ChatGPT 账号池批量自动化扩充引擎")
    parser.add_argument("--batch", type=int, default=1,
                        help="本次扩充账号数量 (受每日接码限制, 最大10)")
    parser.add_argument("--skip-probe", action="store_true",
                        help="跳过实机探活 (调试用)")
    parser.add_argument("--dry-run", action="store_true",
                        help="仅输出计划, 不实际执行")
    parser.add_argument("--start-index", type=int, default=0,
                        help="从候选列表的第几个开始")
    parser.add_argument("--reauth", action="append", default=[],
                        help="重登已入库账号名，可重复，如 --reauth acct-ms07（需 FORCE_REAUTH 语义）")
    args = parser.parse_args()

    # Make sure mixed-port proxy is up before Playwright
    try:
        subprocess.run(["bash", "/home/ubuntu/ai-group-chat/bin/ensure-clash.sh"], check=False, timeout=60)
    except Exception as exc:
        log(f"ensure-clash warn: {exc}", "WARN")
    log("=" * 60)
    log("ChatGPT 账号池批量自动化扩充引擎启动")
    log("=" * 60)

    # 加载数据
    all_ms = load_ms_accounts()
    cfg = load_config()
    existing = get_existing_emails(cfg)
    # Merge forever-skip lists before building candidates (dead / prior Hero attempts)
    _skip_files = [
        CHATGPT_DIR / "state" / "dead_emails.txt",
        CHATGPT_DIR / "state" / "phone_attempted_emails.txt",
    ]
    for _sf in _skip_files:
        try:
            if not _sf.exists():
                continue
            for _line in _sf.read_text(encoding="utf-8").splitlines():
                _line = _line.strip()
                if not _line or _line.startswith("#"):
                    continue
                _em = _line.split()[0].strip().lower()
                if "@" in _em:
                    existing.add(_em)
        except Exception as _exc:
            log(f"skip-list read warn {_sf.name}: {_exc}", "WARN")
    candidates = [a for a in all_ms if a["email"].lower() not in existing]
    by_email = {a["email"].lower(): a for a in all_ms}

    sms_used = hero_sms_used_today()
    sms_remaining = max(0, DAILY_SMS_LIMIT - sms_used)

    log(f"微软账号库总量: {len(all_ms)}")
    log(f"当前池中已有: {len(existing)}")
    log(f"待扩充候选: {len(candidates)}")
    log(f"Hero-SMS 今日已用: {sms_used}/{DAILY_SMS_LIMIT} (剩余 {sms_remaining} 次)")

    # HARD reauth path: reuse existing slot names (ms07/08/09), require SMS budget
    reauth_jobs = []
    if args.reauth:
        os.environ["FORCE_REAUTH"] = "1"
        name_to_acct = {a["name"]: a for a in cfg.get("accounts") or []}
        for name in args.reauth:
            row = name_to_acct.get(name)
            if not row:
                log(f"REAUTH skip: {name} 不在 config", "ERROR")
                continue
            email = (row.get("email") or "").lower()
            cred = by_email.get(email)
            if not cred:
                log(f"REAUTH skip: {name} 邮箱 {email} 不在 accounts.txt", "ERROR")
                continue
            reauth_jobs.append((name, cred))
        if not reauth_jobs:
            log("REAUTH: 无有效任务", "ERROR")
            return
        if sms_remaining <= 0:
            log("今日 Hero-SMS 接码配额已耗尽, 无法重登!", "ERROR")
            return
        log(f"REAUTH 模式: {len(reauth_jobs)} 个 (FORCE_REAUTH=1)")
        to_process = None  # signal below
    else:
        if not candidates:
            log("所有微软账号均已入库, 无需扩充!")
            return
        effective_batch = min(args.batch, len(candidates), sms_remaining)
        if effective_batch <= 0:
            log("今日 Hero-SMS 接码配额已耗尽, 请明天继续!")
            return
        to_process = candidates[args.start_index:args.start_index + effective_batch]
        log(f"本批次将处理 {len(to_process)} 个账号")

    if args.dry_run:
        if args.reauth:
            for i, (name, cred) in enumerate(reauth_jobs):
                log(f"  [DRY-RUN REAUTH] #{i+1}: {name} → {cred['email']}")
        else:
            for i, item in enumerate(to_process):
                name = next_ms_name(cfg)
                log(f"  [DRY-RUN] #{i+1}: {name} → {item['email']}")
                cfg["accounts"].append({"name": name, "email": item["email"]})
        return

    # 在用户主机上用真实桌面 :0；仅当明确要求才用 Xvfb
    host_display = os.environ.get("PROVISION_DISPLAY") or os.environ.get("DISPLAY") or ":0"
    if host_display.startswith(":"):
        os.environ["DISPLAY"] = host_display
        os.environ.setdefault("XAUTHORITY", "/run/user/1000/gdm/Xauthority")
        print(f"using host DISPLAY={os.environ['DISPLAY']}", flush=True)
    else:
        ensure_xvfb()
        os.environ["DISPLAY"] = XVFB_DISPLAY

    # 逐个处理
    success_count = 0
    fail_count = 0
    ss_dir = CHATGPT_DIR / "screenshots"
    ss_dir.mkdir(exist_ok=True)

    if args.reauth:
        loop_items = [(n, c) for n, c in reauth_jobs]
    else:
        loop_items = [(None, item) for item in to_process]

    for i, (fixed_name, item) in enumerate(loop_items):
        cfg = load_config()  # 每次重新加载 (可能被其他进程修改)
        acct_name = fixed_name or next_ms_name(cfg)
        email = item["email"]
        email_pwd = item["email_password"]
        acct_pwd = item["account_password"]
        note = item.get("note", "")

        log(f"\n{'='*50}")
        log(f"[{i+1}/{len(loop_items)}] 开始处理: {acct_name} → {email}")
        log(f"{'='*50}")

        result = provision_single_account(
            acct_name=acct_name,
            email=email,
            email_password=email_pwd,
            account_password=acct_pwd,
            note=note,
            screenshot_dir=ss_dir,
        )

        if result["success"]:
            # 入库
            register_to_pool(
                acct_name=acct_name,
                email=email,
                account_id=result.get("account_id", ""),
                note=f"Outlook ({note})" if note else "Outlook",
            )
            # MUST clear pre-reauth invalid cooldown so status is not stuck 🔴
            _clear_status_after_seed(acct_name)

            # 探活
            if not args.skip_probe:
                probe_ok = probe_account(acct_name)
                if not probe_ok:
                    log(f"  ⚠ 探活未通过, 但 auth.json 已固化, 标记为待验证")
                else:
                    # Live check also marks ok / used_percent
                    try:
                        subprocess.run(
                            [sys.executable, str(CHATGPT_DIR / "accounts.py"), "check", acct_name],
                            check=False,
                        )
                    except Exception as exc:
                        log(f"  ⚠ accounts.py check 失败: {exc}", "WARN")

            success_count += 1
            log(f"  🎉 {acct_name} ({email}) 完整扩充成功!")
        else:
            fail_count += 1
            log(f"  ❌ {acct_name} ({email}) 失败: {result['error']}")

        # 防止过于频繁
        if i < len(loop_items) - 1:
            log(f"  等待 5 秒后继续下一个...")
            time.sleep(5)

    log(f"\n{'='*60}")
    log(f"批量扩充完成! 成功: {success_count}, 失败: {fail_count}")
    log(f"{'='*60}")

    # 最终状态
    subprocess.run([sys.executable, str(CHATGPT_DIR / "accounts.py"), "status"])


if __name__ == "__main__":
    main()
