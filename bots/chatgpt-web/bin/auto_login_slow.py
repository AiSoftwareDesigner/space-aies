#!/usr/bin/env python3
"""ChatGPT-Web 自动登录（适配慢速代理）
慢代理根因：chatgpt.com/cdn/assets/*.js 单个 chunk 要 ~45s，页面 readyState 长期 loading；
所以必须「耐心等渲染」，不能靠 domcontentloaded。

流程（已在 acct6 上跑通，2026-11-01）：
  1. 直开 /auth/login_with?...connection=google-oauth2（等 1~4 分钟渲染）
  2. 若出现「Let's confirm your age」-> 填全名+生日 -> Continue
  3. 若出现「Continue with Google」-> 点 -> accounts.google.com 输邮箱/密码/TOTP
  4. 验证 UI（侧栏出现免费版/用户名）而不是只信 /backend-api/me

用法: auto_login_slow.py acct6 [--headful] [--timeout 300]
"""
from __future__ import annotations
import argparse, base64, hashlib, hmac, json, os, struct, sys, time
from pathlib import Path

DIR = Path("/home/ubuntu/ai-group-chat/chatgptweb")
PROXY = os.environ.get("CHATGPTWEB_PROXY", "http://127.0.0.1:7890")
NOTION = Path("/home/ubuntu/ai-group-chat/workspace/NOTION_ACCOUNTS_MATRIX.json")
GDB = Path("/home/ubuntu/ai-group-chat/agy/skills/google-account-matrix/data/google_accounts_database.json")
LOGIN_WITH = ("https://chatgpt.com/auth/login_with?callback_path=%2F&connection=google-oauth2"
              "&screen_hint=login_or_signup")


def log(acct, msg):
    print(f"[{acct}] {time.strftime('%H:%M:%S')} {msg}", flush=True)


def totp(secret: str) -> str:
    if not secret:
        return ""
    s = secret.replace(" ", "").upper()
    s += "=" * ((8 - len(s) % 8) % 8)
    key = base64.b32decode(s)
    counter = int(time.time() // 30)
    h = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    o = h[-1] & 0x0F
    return f"{(struct.unpack('>I', h[o:o+4])[0] & 0x7FFFFFFF) % 1000000:06d}"


def load_creds(acct, email_hint=None):
    creds, hint = {}, (email_hint or "").strip().lower()
    if NOTION.exists():
        m = json.loads(NOTION.read_text())
        by_email = None
        if hint:
            for _k, v in m.items():
                if isinstance(v, dict) and (v.get("email") or "").strip().lower() == hint:
                    by_email = v; break
                if isinstance(v, dict) and (v.get("raw_email") or "").strip().lower() == hint:
                    by_email = v; break
        src = by_email if by_email is not None else (m.get(acct) if isinstance(m.get(acct), dict) else None)
        if src:
            creds.update({k: src.get(k) for k in ("email", "raw_email", "password", "2fa_key", "recovery_email")})
    if GDB.exists():
        g = json.loads(GDB.read_text())
        for a in g.get("accounts") or []:
            slot = a.get("chatgptweb_slot")
            em = (a.get("email") or "").lower()
            raw = (a.get("raw_email") or "").lower()
            if slot == acct or (hint and em == hint) or (hint and raw == hint) or (creds.get("email") and em == creds["email"].lower()):
                for k in ("email", "raw_email", "password", "2fa_key", "recovery_email"):
                    if a.get(k) and not creds.get(k):
                        creds[k] = a[k]
                break
    return creds


def body(page):
    try:
        return page.evaluate("() => (document.body && document.body.innerText || '')") or ""
    except Exception:
        return ""


def has_text(page, *words):
    t = body(page).lower()
    return any(w.lower() in t for w in words)


def ui_logged_in(page):
    """侧栏「免费版 / Upgrade / 新聊天」等，比 /backend-api/me 可靠。"""
    t = body(page)
    if not t:
        return False
    low = t.lower()
    return bool(
        ("免费版" in t or "free" in low) and ("新聊天" in t or "new chat" in low)
    ) or ("where should we begin" in low) or ("今天想聊些什么" in t)


def api_logged_in(page):
    try:
        me = page.evaluate("""async () => { try { const r=await fetch('/backend-api/me');
            return r.ok?await r.json():null; } catch(e){ return null; } }""")
        return bool(me and me.get("id") and (me.get("email") or "").strip()), (me or {}).get("email")
    except Exception:
        return False, None


def wait_render(page, acct, timeout, poll=6):
    """等页面出正文（慢代理下 chunk 加载很慢）。"""
    t0 = time.monotonic()
    last = ""
    while time.monotonic() - t0 < timeout:
        t = body(page)
        if len(t) > 20:
            log(acct, f"渲染完成 {int(time.monotonic()-t0)}s url={page.url[:70]}")
            return t
        n = int(time.monotonic() - t0)
        if n and n % 30 == 0 and n != last:
            last = n
            log(acct, f"等待渲染 {n}s url={page.url[:70]}")
        page.wait_for_timeout(poll * 1000)
    log(acct, f"渲染超时 {timeout}s url={page.url[:80]}")
    return body(page)


def click_visible(page, texts, exact=False):
    return page.evaluate("""([texts, exact]) => {
        const nodes = Array.from(document.querySelectorAll('button,a,[role=button]'));
        for (const t of texts) {
            for (const e of nodes) {
                const s = (e.innerText || '').trim();
                if (!s) continue;
                const hit = exact ? (s === t) : s.includes(t);
                if (!hit) continue;
                const r = e.getBoundingClientRect();
                if (!r.width || !r.height) continue;
                e.click();
                return t;
            }
        }
        return null;
    }""", [texts, exact])


def robust_click(page, texts):
    """多路兜底点击：role -> css locator -> JS 可见元素。返回命中的文案或 None。"""
    for t in texts:
        try:
            loc = page.get_by_role("button", name=t, exact=False)
            if loc.count():
                for i in range(min(loc.count(), 3)):
                    try:
                        if loc.nth(i).is_visible():
                            loc.nth(i).click(force=True, timeout=6000)
                            return t
                    except Exception:
                        continue
        except Exception:
            pass
        for sel in (f"button:has-text('{t}')", f"[role=button]:has-text('{t}')", f"a:has-text('{t}')"):
            try:
                loc = page.locator(sel)
                for i in range(min(loc.count(), 4)):
                    el = loc.nth(i)
                    try:
                        if el.is_visible():
                            el.click(force=True, timeout=6000)
                            return t
                    except Exception:
                        continue
            except Exception:
                pass
    return click_visible(page, texts)


def fill_about_you(page, acct, full_name="Hai Guoan", bd=("06", "15", "1995")):
    log(acct, "出现年龄/姓名表单，开始填写")
    try:
        page.fill("input[name=name]", full_name)
    except Exception as e:
        log(acct, f"填名字失败 {str(e)[:60]}")
    page.wait_for_timeout(600)
    for label, val in zip(("month", "day", "year"), bd):
        seg = page.locator(f'[aria-label^="{label}"]').first
        try:
            if seg.count():
                seg.click(); page.wait_for_timeout(250)
                page.keyboard.press("Control+A")
                page.keyboard.type(val, delay=90)
                page.wait_for_timeout(250)
                log(acct, f"{label}={val}")
        except Exception as e:
            log(acct, f"{label} 失败 {str(e)[:50]}")
    page.wait_for_timeout(600)
    log(acct, "birthday=" + str(page.evaluate("() => (document.querySelector('input[name=birthday]')||{}).value")))
    click_visible(page, ["Continue", "继续"])
    page.wait_for_timeout(10000)


def google_login(page, acct, email, password, two):
    """在 accounts.google.com 完成登录。"""
    idle = 0
    tries_email = 0
    tries_pwd = 0
    for step in range(60):
        u = page.url
        if "accounts.google.com" not in u:
            if "chatgpt.com" in u or "openai.com" in u:
                return True
            page.wait_for_timeout(3000)
            continue
        page.wait_for_timeout(2500)
        t = body(page)
        low = t.lower()
        acted = False
        try:
            if page.locator("input[name=identifier]:visible, input[type=email]:visible").count():
                tries_email += 1
                if tries_email > 4:
                    log(acct, "邮箱步骤反复回到起点（Google 不接受），放弃该号")
                    try:
                        page.screenshot(path=str(DIR / f"state/login_{acct}_email_loop.png"), timeout=20000)
                    except Exception:
                        pass
                    return False
                log(acct, f"输入邮箱（第{tries_email}次）+回车")
                el = page.locator("input[name=identifier]:visible, input[type=email]:visible").first
                el.click(); page.wait_for_timeout(200)
                el.fill(""); el.type(email, delay=25)
                page.wait_for_timeout(400)
                el.press("Enter")
                page.wait_for_timeout(1000)
                click_visible(page, ["Next", "下一步"])
                page.wait_for_timeout(7000); continue
            if page.locator("input[name=Passwd]:visible, input[type=password]:visible").count():
                tries_pwd += 1
                if tries_pwd > 4:
                    log(acct, "密码步骤反复失败，放弃该号")
                    try:
                        page.screenshot(path=str(DIR / f"state/login_{acct}_pwd_loop.png"), timeout=20000)
                    except Exception:
                        pass
                    return False
                log(acct, f"输入密码（第{tries_pwd}次）+回车")
                el = page.locator("input[name=Passwd]:visible, input[type=password]:visible").first
                el.click(); page.wait_for_timeout(200)
                el.fill(""); el.type(password, delay=25)
                page.wait_for_timeout(400)
                el.press("Enter")
                page.wait_for_timeout(1000)
                click_visible(page, ["Next", "下一步"])
                page.wait_for_timeout(9000); continue
            for sel in ("input[name=totpPin]:visible", "input[id=totpPin]:visible",
                        "input[name=idvPin]:visible", "input[type=tel]:visible",
                        "input[aria-label*='code']:visible", "input[aria-label*='验证码']:visible"):
                if page.locator(sel).count():
                    code = totp(two)
                    log(acct, f"输入 TOTP {code[:2]}**")
                    if not code:
                        log(acct, "缺 2fa_key，人工介入")
                        return False
                    page.fill(sel, code)
                    click_visible(page, ["Next", "下一步", "Verify", "验证", "Continue"])
                    page.wait_for_timeout(8000)
                    break
            else:
                # 账号选择（仅在真的出现选择器/选择账号文案时才点）
                chooser = ("choose an account" in low or "选择账号" in low
                           or page.locator("div[data-identifier], li[data-identifier]").count() > 0)
                if chooser and email.lower() in low:
                    log(acct, "点击账号条目")
                    page.evaluate("""(em) => {
                        const n = Array.from(document.querySelectorAll('div[data-identifier],li[data-identifier],div,li,a,button'));
                        const h = n.find(e => (e.innerText||'').toLowerCase().includes(em) && e.getBoundingClientRect().width);
                        if (h) h.click(); }""", email.lower())
                    page.wait_for_timeout(6000); continue
                c = click_visible(page, ["Continue", "继续", "Allow", "允许", "我了解", "I understand", "Confirm", "确认"])
                if c:
                    log(acct, f"点 {c}")
                    page.wait_for_timeout(5000); continue
                page.wait_for_timeout(4000)
                # 连续 4 次无所作为 -> 打点，便于排查
                idle += 1
                if idle % 4 == 0:
                    ins = page.evaluate("""() => Array.from(document.querySelectorAll('input')).map(e =>
                        ({t:e.type||'', n:e.name||'', vis:!!e.getBoundingClientRect().width}))""")
                    log(acct, f"停滞 url={page.url[:70]} inputs={ins} body={t.replace(chr(10),' | ')[:180]}")
                    try:
                        page.screenshot(path=str(DIR / f"state/login_{acct}_stall.png"), timeout=20000)
                    except Exception:
                        pass
        except Exception as e:
            if "Execution context was destroyed" in str(e) or "navigation" in str(e).lower():
                page.wait_for_timeout(3000); continue
            log(acct, f"google warn {str(e)[:80]}")
            page.wait_for_timeout(3000)
    return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("acct")
    ap.add_argument("--headful", action="store_true")
    ap.add_argument("--timeout", type=int, default=300)
    ap.add_argument("--name", default="Hai Guoan")
    ap.add_argument("--birthday", default="06-15-1995")
    a = ap.parse_args()
    acct = a.acct

    cfg = json.loads((DIR / "config.json").read_text())
    hint = next((x.get("email") or x.get("note") for x in cfg["accounts"] if x["name"] == acct), None)
    creds = load_creds(acct, hint)
    email = (hint or creds.get("email") or creds.get("raw_email") or "").strip()
    password = creds.get("password") or ""
    two = creds.get("2fa_key") or ""
    log(acct, f"email={email} password={'有' if password else '缺'} 2fa={'有' if two else '无'}")
    if not email:
        log(acct, "缺邮箱，退出"); return 2

    from playwright.sync_api import sync_playwright
    prof = DIR / "profiles" / acct
    prof.mkdir(mode=0o700, exist_ok=True)
    env = dict(os.environ)
    if a.headful:
        env["DISPLAY"] = env.get("DISPLAY", ":0")

    with sync_playwright() as pw:
        kw = dict(user_data_dir=str(prof), headless=not a.headful, env=env,
                  proxy={"server": PROXY, "bypass": "127.0.0.1,localhost"},
                  locale="en-US", viewport={"width": 1280, "height": 900},
                  args=["--disable-blink-features=AutomationControlled", "--no-sandbox",
                        "--disable-setuid-sandbox", "--disable-dev-shm-usage", "--disable-gpu", "--no-first-run"],
                  ignore_default_args=["--enable-automation"])
        if a.headful:
            kw["channel"] = "chrome"
        ctx = pw.chromium.launch_persistent_context(**kw)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.add_init_script("Object.defineProperty(navigator,'webdriver',{get:()=>undefined});")
        try:
            def goto(url, tries=6):
                for i in range(tries):
                    try:
                        page.goto(url, timeout=75000, wait_until="commit")
                        return True
                    except Exception as e:
                        log(acct, f"goto 重试{i+1} {str(e).split(chr(10))[0][:80]}")
                        page.wait_for_timeout(4000)
                return False

            goto(LOGIN_WITH)
            t = wait_render(page, acct, a.timeout)
            if not t:
                log(acct, "页面空白，失败"); return 1
            log(acct, f"bodylen={len(t)} head={t.replace(chr(10),' | ')[:200]}")

            if ui_logged_in(page):
                log(acct, "已登录（UI 判定）"); return 0

            # 1) 年龄表单
            for _ in range(3):
                if page.locator("input[name=name]").count():
                    fill_about_you(page, acct, a.name, tuple(a.birthday.split("-")))
                    wait_render(page, acct, 120)
                if ui_logged_in(page):
                    log(acct, "SUCCESS 登录成功（年龄表单路径）"); return 0
                if page.locator("input[name=name]").count():
                    continue
                break

            # 2) Google 按钮（不再先判 has_text，直接尝试点）
            c = robust_click(page, ["Continue with Google", "使用 Google 账户继续", "继续使用 Google"])
            if c:
                log(acct, f"点击 Google -> {c}")
                for _ in range(40):
                    page.wait_for_timeout(3000)
                    if "accounts.google.com" in page.url:
                        break
                log(acct, f"Google 页 {page.url[:100]}")
                if "accounts.google.com" in page.url:
                    google_login(page, acct, email, password, two)
                    log(acct, f"google_login 返回 url={page.url[:90]}")
            else:
                log(acct, f"没找到 Google 按钮 bodylen={len(body(page))}")

            # 3) 等回 chatgpt.com 并验证
            for _ in range(30):
                if ui_logged_in(page):
                    log(acct, "SUCCESS 登录成功（Google 路径）"); return 0
                ok, me = api_logged_in(page)
                if ok:
                    log(acct, f"SUCCESS /me {me}"); return 0
                page.wait_for_timeout(5000)
                if "accounts.google.com" in page.url:
                    google_login(page, acct, email, password, two)

            log(acct, f"FAILED url={page.url[:110]}")
            try:
                page.screenshot(path=str(DIR / f"state/login_{acct}_fail.png"), timeout=25000)
            except Exception:
                pass
            return 1
        finally:
            ctx.close()


if __name__ == "__main__":
    sys.exit(main())
