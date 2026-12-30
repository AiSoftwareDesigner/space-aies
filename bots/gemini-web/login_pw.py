#!/usr/bin/env python3
"""Playwright 版 Google 登录（密码 + TOTP 全自动）。

为什么单独写一个：nodriver 的 send_keys 在 Google 新版 React 表单上经常「输入了但页面不动」，
而 Playwright 的 fill() 走 CDP Input.insertText，会触发真实 input 事件，Google 认这个。

用法：
  python3 login_pw.py acct12 [acct13 ...]        # 使用 Notion 矩阵里的密码/2FA
  python3 login_pw.py acct12 --proxy http://127.0.0.1:7891 --headful
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

import login_nodriver as L  # 复用 load_matrix / get_totp / export 逻辑
import web

SIGNIN = ("https://accounts.google.com/ServiceLogin?hl=zh-CN&continue=https://gemini.google.com/app")
GEMINI = "https://gemini.google.com/app"
SHOT_DIR = os.path.join(web.DIR, "state")


def log(acct, msg):
    print(f"[{acct}] {msg}", flush=True)


def shot(page, acct, tag):
    try:
        p = os.path.join(SHOT_DIR, f"pw_{acct}_{tag}.png")
        page.screenshot(path=p, full_page=False)
        log(acct, f"截图 {p}")
    except Exception:
        pass


def body(page) -> str:
    try:
        return page.inner_text("body")[:2500]
    except Exception:
        return ""


def visible(page, sel, secs=20):
    """等元素可见；返回 locator 或 None。"""
    t = time.time()
    while time.time() - t < secs:
        try:
            loc = page.locator(sel).first
            if loc.count() and loc.is_visible():
                return loc
        except Exception:
            pass
        time.sleep(0.8)
    return None


def click_text(page, labels, secs=6) -> bool:
    t = time.time()
    while time.time() - t < secs:
        for lab in labels:
            for sel in (f'button:has-text("{lab}")', f'[role="button"]:has-text("{lab}")',
                        f'div[role="link"]:has-text("{lab}")'):
                try:
                    loc = page.locator(sel).first
                    if loc.count() and loc.is_visible():
                        loc.click(timeout=3000)
                        return True
                except Exception:
                    pass
        time.sleep(0.8)
    return False


def export_cookies(ctx, acct) -> int:
    data = ctx.cookies()
    out = []
    for c in data:
        out.append({
            "name": c.get("name"), "value": c.get("value"), "domain": c.get("domain"),
            "path": c.get("path") or "/", "expires": c.get("expires", -1),
            "httpOnly": bool(c.get("httpOnly")), "secure": bool(c.get("secure")),
            "sameSite": c.get("sameSite") or "Lax",
        })
    os.makedirs(os.path.join(web.DIR, "sessions"), exist_ok=True)
    dst = os.path.join(web.DIR, "sessions", f"{acct}.json")
    n_auth = sum(1 for c in out if c["name"] in L.SESSION_NAMES)
    json.dump({"acct": acct, "cookies": out, "exported_at": time.time()},
              open(dst, "w"), ensure_ascii=False, indent=1)
    log(acct, f"已导出 {len(out)} 条 cookie（认证 {n_auth} 条）-> sessions/{acct}.json")
    mark = os.path.join(web.DIR, "profiles", f"{acct}.seeded")
    if os.path.exists(mark):
        os.unlink(mark)
    return n_auth


def login_one(acct: str, creds: dict, proxy: str, headful: bool = False, timeout: int = 420) -> bool:
    from playwright.sync_api import sync_playwright

    email = (creds.get("raw_email") or creds.get("email") or "").strip()
    password = creds.get("password") or ""
    totp_secret = (creds.get("2fa_key") or "").strip()
    recovery = creds.get("recovery_email") or ""
    if not email or not password:
        log(acct, "缺少邮箱/密码，跳过")
        return False

    prof = os.path.join(web.DIR, "profiles", acct)
    os.makedirs(prof, exist_ok=True)
    for n in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
        p = os.path.join(prof, n)
        if os.path.islink(p) or os.path.exists(p):
            try:
                os.unlink(p)
            except OSError:
                pass

    pw = sync_playwright().start()
    ctx = None
    try:
        launch = dict(user_data_dir=prof, headless=not headful, locale="zh-CN",
                      viewport={"width": 1440, "height": 900},
                      args=["--disable-blink-features=AutomationControlled",
                            "--no-first-run", "--no-default-browser-check",
                            "--no-sandbox", "--disable-setuid-sandbox", "--disable-gpu"],
                      ignore_default_args=["--enable-automation"],
                      proxy={"server": proxy} if proxy else None)
        try:
            ctx = pw.chromium.launch_persistent_context(channel="chrome", **launch)
        except Exception as e:
            log(acct, f"channel=chrome 启动失败（{type(e).__name__}），用自带 chromium")
            ctx = pw.chromium.launch_persistent_context(**launch)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.set_default_timeout(30000)

        page.goto(SIGNIN, wait_until="domcontentloaded", timeout=120000)
        time.sleep(3)

        # 已登录且 Gemini 可用 -> 直接导出
        if L.cookie_has_session(acct):
            log(acct, "profile 已有会话，先验证 Gemini")
            page.goto(GEMINI, wait_until="domcontentloaded", timeout=120000)
            time.sleep(8)
            if visible(page, 'rich-textarea div.ql-editor, div.ql-editor, [contenteditable="true"]', 25):
                L._save_ok(acct, email) if hasattr(L, "_save_ok") else None
                export_cookies(ctx, acct)
                return True
            log(acct, "cookie 无效，走完整登录")
            page.goto(SIGNIN, wait_until="domcontentloaded", timeout=120000)
            time.sleep(2)

        em = visible(page, '#identifierId, input[name="identifier"]', 45)
        if not em:
            log(acct, "未找到邮箱框"); shot(page, acct, "noform"); return False
        log(acct, "输入邮箱")
        em.click()
        em.fill(email)
        time.sleep(0.4)
        if not click_text(page, ["下一步", "Next"], 5):
            em.press("Enter")
        log(acct, "已提交邮箱")

        deadline = time.time() + timeout
        pwd_done = False
        told = set()
        _dbg = [0.0]
        last_shot = 0
        while time.time() < deadline:
            time.sleep(2)
            txt = body(page)
            url = page.url or ""

            # 已登录成功？
            if L.cookie_has_session(acct):
                log(acct, "已获得 Google 认证 cookie")
                page.goto(GEMINI, wait_until="domcontentloaded", timeout=120000)
                time.sleep(8)
                if visible(page, 'rich-textarea div.ql-editor, div.ql-editor, [contenteditable="true"]', 30):
                    try:
                        open(os.path.join(web.DIR, "profiles", f"{acct}.email"), "w").write(email + "\n")
                        open(os.path.join(web.DIR, "profiles", f"{acct}.mode"), "w").write("headless\n")
                    except Exception:
                        pass
                    export_cookies(ctx, acct)
                    return True
                log(acct, "Gemini 无输入框，继续等")
                page.goto(SIGNIN, wait_until="domcontentloaded", timeout=120000)
                continue

            if "此浏览器或应用可能不安全" in txt or "may not be secure" in txt:
                log(acct, "Google 判定浏览器不安全"); shot(page, acct, "rejected"); return False
            if "尝试次数过多" in txt or "too many failed" in txt.lower():
                log(acct, "提示尝试次数过多"); shot(page, acct, "ratelimit"); return False

            # 密码页
            pwd = visible(page, 'input[name="Passwd"]', 1)
            if pwd and not pwd_done:
                log(acct, "输入密码")
                pwd.click()
                pwd.fill(password)
                time.sleep(0.4)
                if not click_text(page, ["下一步", "Next"], 4):
                    pwd.press("Enter")
                pwd_done = True
                time.sleep(4)
                if "密码不正确" in body(page) or "Wrong password" in body(page):
                    log(acct, "密码不正确"); shot(page, acct, "badpwd"); return False
                log(acct, "已提交密码")
                continue

            # 2FA 验证码
            pin = visible(page, 'input[name="totpPin"], #totpPin, input[autocomplete="one-time-code"], input[type="tel"]', 1)
            if pin:
                if not totp_secret:
                    log(acct, "需要 2FA 但无密钥"); shot(page, acct, "need2fa"); return False
                code = L.get_totp(totp_secret)
                if "totp" not in told:
                    told.add("totp")
                    log(acct, f"输入 TOTP {code}")
                pin.click()
                pin.fill("")
                pin.fill(code)
                time.sleep(0.5)
                if not click_text(page, ["下一步", "Next"], 4):
                    pin.press("Enter")
                time.sleep(6)
                after = body(page)
                if "验证码不正确" in after or "Wrong code" in after:
                    log(acct, "验证码被拒（密钥可能不匹配）"); shot(page, acct, "badtotp")
                    return False
                continue

            # 选择验证方式
            if "选择一种验证方式" in txt or "Choose a way to sign in" in txt or "试试其他方式" in txt:
                if totp_secret and click_text(page, ["身份验证器", "Authenticator", "验证器应用"], 5):
                    log(acct, "选择身份验证器"); time.sleep(3); continue
                log(acct, "需要人工选验证方式"); shot(page, acct, "otherways")
                return False

            # 辅助邮箱
            rec = visible(page, 'input[name="knowledgePreregisteredEmailResponse"]', 1)
            if rec and recovery:
                log(acct, "输入辅助邮箱")
                rec.click(); rec.fill(recovery)
                if not click_text(page, ["下一步", "Next"], 4):
                    rec.press("Enter")
                time.sleep(3)
                continue

            # 人机验证
            if "证明您不是自动程序" in txt or "not a robot" in txt.lower():
                if "captcha" not in told:
                    told.add("captcha")
                    log(acct, "Google 弹人机验证（IP/环境风控）"); shot(page, acct, "captcha")
                    if totp_secret and click_text(page, ["试试其他方式", "Try another way"], 4):
                        time.sleep(3); continue
                time.sleep(3)
                continue

        log(acct, "登录超时"); shot(page, acct, "timeout")
        return False
    except Exception as e:
        log(acct, f"异常 {type(e).__name__}: {str(e)[:200]}")
        return False
    finally:
        try:
            if ctx:
                ctx.close()
        except Exception:
            pass
        try:
            pw.stop()
        except Exception:
            pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("accts", nargs="*")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--headful", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--proxy", default=os.environ.get("GEMINIWEB_PROXY", "http://127.0.0.1:7891"))
    a = ap.parse_args()
    m = L.load_matrix()
    accts = list(a.accts) or ([k for k, v in m.items() if v.get("password")] if a.all else [])
    if not accts:
        sys.exit("用法: login_pw.py acct12 [acct13 ...] | --all")
    res = {}
    for acct in accts:
        if L.cookie_has_session(acct) and not a.force:
            log(acct, "已有会话 cookie，跳过（--force 强制）")
            res[acct] = "already"
            continue
        ok = login_one(acct, m.get(acct) or {}, a.proxy, headful=a.headful)
        res[acct] = "ok" if ok else "fail"
        log(acct, f"=> {res[acct]}")
    print(json.dumps(res, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
