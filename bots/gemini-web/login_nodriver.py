#!/usr/bin/env python3
"""Google / Gemini 自动登录（nodriver，规避 Google 的 CDP 完整性检测）。

背景：Playwright 启动的 Chrome 会强开 `--remote-debugging-pipe`，Google 现在判定为
「此浏览器或应用可能不安全」，登录直接被踢到 /v3/signin/rejected。nodriver 使用真实
Chrome、不启用 Runtime.enable 等被检测的 CDP 域，可正常走邮箱/密码/2FA 流程。

关键坑（已踩过）：
  1. Google 的 identifier 页里已经存在一个 **隐藏** 的 `input[type=password]`；
     必须用 `input[name="Passwd"]` 且等它真正可见（getBoundingClientRect 宽 > 10）再输入，
     否则 send_keys 静默失败（value 一直为空）。
  2. nodriver 的 `tab.url` 常常不刷新，流程判断只能用 DOM / cookie，不能信 URL。
  3. 登录成功产生的部分 cookie 是 session cookie，浏览器被强杀会丢失；
     所以成功后立刻用 CDP `Storage.getCookies` 导出到 `sessions/<acct>.json`，
     由 `web.py::_seed()` 在后续启动时注入。

用法：
  python3 login_nodriver.py acct1              # 单账号
  python3 login_nodriver.py acct1 acct5        # 多账号串行
  python3 login_nodriver.py --all              # 矩阵里所有带密码的账号
  python3 login_nodriver.py acct1 --headful    # 在真实桌面上可见地登录
"""
from __future__ import annotations

import argparse
import asyncio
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
import time

DIR = os.path.dirname(os.path.abspath(__file__))
MATRIX_FILE = os.path.join(os.path.dirname(os.path.dirname(DIR)), "workspace", "NOTION_ACCOUNTS_MATRIX.json")
SIGNIN_URL = "https://accounts.google.com/ServiceLogin?hl=zh-CN&continue=https://gemini.google.com/app"
GEMINI = "https://gemini.google.com/app"
SESSION_NAMES = ("__Secure-1PSID", "__Secure-3PSID", "SID", "SAPISID", "__Secure-1PAPISID",
                 "__Secure-3PAPISID", "HSID", "SSID", "APISID", "__Secure-1PSIDTS", "__Secure-3PSIDTS")


def log(acct, msg):
    print(f"[{acct}] {msg}", flush=True)


def get_totp(secret: str) -> str:
    if not secret:
        return ""
    secret = secret.replace(" ", "").upper()
    pad = len(secret) % 8
    if pad:
        secret += "=" * (8 - pad)
    try:
        key = base64.b32decode(secret)
    except Exception:
        return ""
    counter = int(time.time() // 30)
    h = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    off = h[-1] & 0x0F
    return f"{(struct.unpack('>I', h[off:off + 4])[0] & 0x7FFFFFFF) % 1000000:06d}"


def load_matrix() -> dict:
    for p in (MATRIX_FILE, os.path.join(DIR, "NOTION_ACCOUNTS_MATRIX.json")):
        if os.path.exists(p):
            with open(p, encoding="utf-8") as f:
                return json.load(f)
    return {}


def profile_dir(acct: str) -> str:
    return os.path.join(DIR, "profiles", acct)


def cookie_has_session(acct: str) -> bool:
    """CDP-free check: does this profile's cookie DB carry a Google auth cookie?"""
    import sqlite3
    import tempfile

    p = os.path.join(profile_dir(acct), "Default", "Cookies")
    if not os.path.isfile(p):
        return False
    td = tempfile.mkdtemp(prefix="ckchk-")
    try:
        dst = os.path.join(td, "Cookies")
        shutil.copy2(p, dst)
        con = sqlite3.connect(dst)
        n = con.execute(
            "select count(*) from cookies where name in "
            "('__Secure-1PSID','__Secure-3PSID','SID','SAPISID','__Secure-1PAPISID')").fetchone()[0]
        return n > 0
    except Exception:
        return False
    finally:
        shutil.rmtree(td, ignore_errors=True)


# ---------------------------------------------------------------- helpers
async def _first(page, sels, secs=60, visible=False):
    """Poll until one of `sels` matches (optionally requiring a real layout box)."""
    t = time.time()
    while time.time() - t < secs:
        for sel in sels:
            try:
                el = await page.select(sel, timeout=1)
            except Exception:
                el = None
            if el and visible:
                try:
                    box = await el.apply("(e)=>{const b=e.getBoundingClientRect();return [b.width,b.height]}")
                    if not box or box[0] < 10:
                        el = None
                except Exception:
                    el = None
            if el:
                return el
        await asyncio.sleep(1)
    return None


async def _has_composer(page) -> bool:
    for sel in ('div[contenteditable="true"]', "rich-textarea"):
        try:
            if await page.select(sel, timeout=2):
                return True
        except Exception:
            continue
    return False


async def _shot(page, acct, tag):
    try:
        p = os.path.join(DIR, "state", f"nodriver_{acct}_{tag}.png")
        await page.save_screenshot(p)
        log(acct, f"截图 {p}")
    except Exception:
        pass


async def export_cookies(browser, acct, authuser=None) -> int:
    """把当前浏览器的完整 cookie 落到 sessions/<acct>.json（web.py::_seed 会注入）。"""
    try:
        raw = await browser.cookies.get_all()
    except Exception as e:
        log(acct, f"导出 cookie 失败: {type(e).__name__}: {e}")
        return 0
    same = {0: "None", 1: "Lax", 2: "Strict", "None": "None", "Lax": "Lax", "Strict": "Strict"}
    out = []
    for c in raw:
        try:
            out.append({
                "name": c.name,
                "value": c.value,
                "domain": c.domain,
                "path": c.path or "/",
                "expires": c.expires if c.expires is not None else -1,
                "httpOnly": bool(c.http_only),
                "secure": bool(c.secure),
                "sameSite": same.get(c.same_site, "Lax"),
            })
        except Exception:
            continue
    os.makedirs(os.path.join(DIR, "sessions"), exist_ok=True)
    dst = os.path.join(DIR, "sessions", f"{acct}.json")
    json.dump({"acct": acct, "exported_at": time.time(), "authuser": authuser, "cookies": out},
              open(dst, "w"), ensure_ascii=False)
    try:
        os.chmod(dst, 0o600)
    except OSError:
        pass
    n_auth = sum(1 for c in out if c["name"] in SESSION_NAMES)
    log(acct, f"已导出 {len(out)} 条 cookie（其中认证 cookie {n_auth} 条）-> sessions/{acct}.json")
    # 让 web.py 重新 seed
    mark = os.path.join(DIR, "profiles", f"{acct}.seeded")
    if os.path.exists(mark):
        os.unlink(mark)
    return n_auth


def _save_ok(acct, email):
    with open(os.path.join(DIR, "profiles", f"{acct}.email"), "w") as f:
        f.write(email + "\n")
    with open(os.path.join(DIR, "profiles", f"{acct}.mode"), "w") as f:
        f.write("headless\n")


# ---------------------------------------------------------------- main flow
async def _body(page, n=1500) -> str:
    try:
        return await page.evaluate(f"document.body ? document.body.innerText.slice(0,{n}) : ''") or ""
    except Exception:
        return ""


async def _wait_body(page, needle, secs=25) -> bool:
    """等页面文本变化到包含 needle（Google 的 SPA 每步都要 5-15s，固定 sleep 会错步）。"""
    t = time.time()
    while time.time() - t < secs:
        if needle in (await _body(page)):
            return True
        await asyncio.sleep(1.5)
    return False


async def _click_text(page, labels, secs=8):
    """按可见文本点按钮（Google 的按钮 id 会变，文本更稳）。"""
    t = time.time()
    while time.time() - t < secs:
        for lab in labels:
            for xp in (f"//button[contains(.,'{lab}')]", f"//div[@role='button'][contains(.,'{lab}')]",
                       f"//span[normalize-space()='{lab}']/ancestor::button[1]"):
                try:
                    el = await page.find(xp, timeout=1)
                except Exception:
                    el = None
                if el:
                    try:
                        await el.click()
                        return True
                    except Exception:
                        pass
        await asyncio.sleep(1)
    return False


async def _type(el, text):
    """清空 + 逐字输入（Quill/React 输入框只认真实按键事件）。"""
    try:
        await el.apply("(e)=>{e.focus(); e.value='';}")
    except Exception:
        try:
            await el.click()
        except Exception:
            pass
    await el.send_keys(text)


async def _submit(page, kind="next"):
    """点当前步骤的主按钮；找不到就回车兜底。"""
    labels = ["下一步", "Next", "继续", "Continue", "验证", "Verify"]
    if await _click_text(page, labels, secs=4):
        return "click"
    return "none"


async def _totp_fields(page):
    out = []
    for sel in ('input[name="totpPin"]', "#totpPin", 'input[autocomplete="one-time-code"]',
                'input[type="tel"]', 'input[name="Pin"]'):
        try:
            el = await page.select(sel, timeout=1)
        except Exception:
            el = None
        if el:
            out.append(el)
    return out


async def _do_totp(page, secret, acct) -> bool:
    boxes = await _totp_fields(page)
    if not boxes:
        return False
    code = get_totp(secret)
    if not code:
        log(acct, "2fa_key 不是合法 base32，无法生成验证码")
        return False
    log(acct, f"输入 TOTP {code}")
    await _type(boxes[0], code)
    await asyncio.sleep(0.4)
    if await _submit(page, "next") == "none":
        try:
            await boxes[0].send_keys("\n")
        except Exception:
            pass
    return True


async def login_one(acct: str, creds: dict, headful: bool = False,
                    proxy: str = "http://127.0.0.1:7890", timeout: int = 420) -> bool:
    """密码 + 2FA 全自动登录（老 profile 坏了就自动换全新 profile）。"""
    import nodriver as uc

    email = (creds.get("raw_email") or creds.get("email") or "").strip()
    password = creds.get("password") or ""
    recovery_email = creds.get("recovery_email") or ""
    totp_secret = (creds.get("2fa_key") or "").strip()
    if not email or not password:
        log(acct, "缺少邮箱/密码，跳过（需人工 login.sh）")
        return False

    prof = profile_dir(acct)
    os.makedirs(prof, exist_ok=True)
    os.makedirs(os.path.join(DIR, "state"), exist_ok=True)
    xvfb = None
    disp_env = os.environ.get("DISPLAY")

    if not headful:
        disp = ":%d" % (150 + (sum(map(ord, acct)) % 40))
        try:
            xvfb = subprocess.Popen(["Xvfb", disp, "-screen", "0", "1440x900x24", "-nolisten", "tcp"],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            time.sleep(1.5)
            if xvfb.poll() is None:
                os.environ["DISPLAY"] = disp
            else:
                xvfb = None
        except Exception:
            xvfb = None

    for name in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
        p = os.path.join(prof, name)
        if os.path.islink(p) or os.path.exists(p):
            try:
                os.unlink(p)
            except OSError:
                pass

    args = ["--no-first-run", "--no-default-browser-check", "--disable-gpu",
            "--disable-blink-features=AutomationControlled", "--lang=zh-CN",
            "--window-size=1440,900"]
    if proxy:
        args += [f"--proxy-server={proxy}", "--proxy-bypass-list=127.0.0.1,localhost"]

    browser = None
    try:
        browser = await uc.start(user_data_dir=prof, browser_args=args, headless=False,
                                 sandbox=False, lang="zh-CN")
        page = await browser.get(SIGNIN_URL, new_tab=False)

        # 已有 session 直接过（只验证 Gemini 打开后有没有输入框）
        if cookie_has_session(acct):
            log(acct, "profile 已有 Google 会话，验证 Gemini 后导出 cookie")
            try:
                g = await browser.get(GEMINI, new_tab=False)
                await asyncio.sleep(6)
                if await _has_composer(g):
                    _save_ok(acct, email)
                    await export_cookies(browser, acct)
                    return True
            except Exception:
                pass
            log(acct, "已有 cookie 但 Gemini 不可用，走完整登录")
            page = await browser.get(SIGNIN_URL, new_tab=False)

        em = await _first(page, ("#identifierId", 'input[name="identifier"]'), secs=60)
        if not em:
            bad = await _body(page, 600)
            if ("无法访问此网站" in bad or "ERR_INVALID_ARGUMENT" in bad
                    or "ERR_CONNECTION" in bad or "chrome-error" in str(getattr(page, "url", ""))):
                # 老 profile 的内战状态会把 Google 域名打成 ERR_INVALID_ARGUMENT（2026-11-02 实测），
                # 这种 profile 谁也救不回来：整体挪到 profiles_backup 再开全新 profile 重登。
                log(acct, "profile 已损坏（ERR_INVALID_ARGUMENT），换全新 profile 重试")
                await _shot(page, acct, "badprofile")
                backup = os.path.join(DIR, "profiles_backup")
                os.makedirs(backup, exist_ok=True)
                dst = os.path.join(backup, f"{acct}.bak-{time.strftime('%Y%m%d-%H%M%S')}")
                try:
                    browser.stop()
                except Exception:
                    pass
                browser = None
                try:
                    os.rename(prof, dst)
                except OSError:
                    pass
                os.makedirs(prof, exist_ok=True)
                for name in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
                    p = os.path.join(prof, name)
                    if os.path.islink(p) or os.path.exists(p):
                        try:
                            os.unlink(p)
                        except OSError:
                            pass
                browser = await uc.start(user_data_dir=prof, browser_args=args, headless=False,
                                         sandbox=False, lang="zh-CN")
                page = await browser.get(SIGNIN_URL, new_tab=False)
                em = await _first(page, ("#identifierId", 'input[name="identifier"]'), secs=90)
        if not em:
            log(acct, "未找到邮箱框")
            await _shot(page, acct, "noform")
            return False
        log(acct, "输入邮箱")
        await _type(em, email)
        await asyncio.sleep(0.4)
        await _submit(page)
        log(acct, "已提交邮箱，等下一步页面…")

        # ---- 状态机：密码 / 2FA / 选验证方式 / 辅助邮箱 / 人机挑战
        deadline = time.time() + max(timeout, 420)
        last_shot, told = 0, set()
        pwd_done = False
        while time.time() < deadline:
            await asyncio.sleep(2.5)
            if cookie_has_session(acct):
                log(acct, "已获得 Google 认证 cookie")
                try:
                    g = await browser.get(GEMINI, new_tab=False)
                    await asyncio.sleep(7)
                    if await _has_composer(g):
                        _save_ok(acct, email)
                        await export_cookies(browser, acct)
                        return True
                    log(acct, "Gemini 无输入框，继续等待")
                except Exception as e:
                    log(acct, f"打开 Gemini 失败 {type(e).__name__}")
                continue

            txt = await _body(page, 2500)
            if "此浏览器或应用可能不安全" in txt or "may not be secure" in txt:
                log(acct, "Google 判定浏览器不安全，拒绝登录")
                await _shot(page, acct, "rejected")
                return False
            if "尝试次数过多" in txt or "too many failed" in txt.lower():
                log(acct, "Google 提示尝试次数过多，稍后再试")
                await _shot(page, acct, "ratelimit")
                return False

            # Amanda 雷神规则：手机扫码 / IAP QR = 废号，不干等
            qr_markers = (
                "扫描二维码", "扫码", "二维码", "qr code", "scan the qr",
                "在手机上打开 google", "open the google app", "tap yes on your phone",
                "check your phone", "use your phone to", "手机上点按", "手机上打开",
                "google prompt", "用手机确认", "i'll use my phone",
            )
            tl = txt.lower()
            if any(m in tl or m in txt for m in qr_markers):
                log(acct, "DEAD_QR 检测到手机扫码/IAP QR，按废号处理")
                await _shot(page, acct, "qr_dead")
                return False

            # 1) 密码页
            pwd = await _first(page, ('input[name="Passwd"]',), secs=1, visible=True)
            if pwd and not pwd_done:
                log(acct, "输入密码")
                await _type(pwd, password)
                await asyncio.sleep(0.5)
                try:
                    vlen = len(await pwd.apply("(e)=>e.value") or "")
                except Exception:
                    vlen = -1
                log(acct, f"密码长度校验 {vlen}")
                if vlen == 0:
                    await pwd.click()
                    await pwd.send_keys(password)
                await asyncio.sleep(0.3)
                await _submit(page)
                pwd_done = True
                await asyncio.sleep(4)
                if "密码不正确" in (await _body(page)) or "Wrong password" in (await _body(page)):
                    log(acct, "密码不正确（Notion 里的密码可能已改）")
                    await _shot(page, acct, "badpwd")
                    return False
                continue

            # 2) TOTP 输入框
            if await _totp_fields(page):
                if totp_secret:
                    if "totp" not in told:
                        told.add("totp")
                        log(acct, "两步验证：输入身份验证器验证码")
                    if await _do_totp(page, totp_secret, acct):
                        await asyncio.sleep(6)
                        after = await _body(page)
                        if "验证码不正确" in after or "Wrong code" in after or "输入验证码" in after:
                            log(acct, "验证码被拒（密钥可能不是这个账号的）")
                            await _shot(page, acct, "badtotp")
                        continue
                else:
                    if "nototp" not in told:
                        told.add("nototp")
                        log(acct, "需要 2FA 但 Notion 里没有这个号的密钥")
                    await _shot(page, acct, "need2fa")
                    return False

            # 3) 选择验证方式 -> 身份验证器
            if ("选择一种验证方式" in txt or "Choose a way to sign in" in txt
                    or "试试其他方式" in txt or "Try another way" in txt):
                if totp_secret and await _click_text(page, ["身份验证器", "Authenticator", "验证器应用"], secs=5):
                    log(acct, "选择身份验证器")
                    await asyncio.sleep(4)
                    continue
                if "otherapp" not in told:
                    told.add("otherapp")
                    log(acct, "需要人工选验证方式")
                    await _shot(page, acct, "otherways")
                    if await _click_text(page, ["试试其他方式", "Try another way"], secs=4):
                        await asyncio.sleep(4)
                        await _shot(page, acct, "otherways2")
                    return False

            # 4) 辅助邮箱
            rec = await _first(page, ('input[name="knowledgePreregisteredEmailResponse"]',), secs=1)
            if rec and recovery_email:
                log(acct, "输入辅助邮箱")
                await _type(rec, recovery_email)
                await _submit(page)
                await asyncio.sleep(4)
                continue

            # 5) 人机挑战（有 TOTP 时尝试用「试试其他方式」绕到验证器）
            if "证明您不是自动程序" in txt or "not a robot" in txt.lower():
                if "captcha" not in told:
                    told.add("captcha")
                    log(acct, "Google 弹人机验证（IP/环境被风控）")
                    await _shot(page, acct, "captcha")
                    if totp_secret and await _click_text(page, ["试试其他方式", "Try another way"], secs=4):
                        await asyncio.sleep(4)
                        continue
                await asyncio.sleep(4)
                continue

            if time.time() - last_shot > 40:
                last_shot = time.time()
                await _shot(page, acct, "waiting")

        log(acct, "登录超时")
        await _shot(page, acct, "timeout")
        return False
    except Exception as e:
        log(acct, f"异常 {type(e).__name__}: {e}")
        return False
    finally:
        try:
            if browser is not None:
                browser.stop()
        except Exception:
            pass
        if xvfb:
            try:
                xvfb.terminate()
            except Exception:
                pass
        if disp_env:
            os.environ["DISPLAY"] = disp_env


async def main_async(args):
    matrix = load_matrix()
    accts = list(args.accts)
    if args.all:
        accts = [k for k, v in matrix.items() if v.get("password")]
    if not accts:
        sys.exit("用法: login_nodriver.py acct1 [acct2 ...] | --all")
    results = {}
    for acct in accts:
        creds = matrix.get(acct) or {}
        if cookie_has_session(acct) and not args.force:
            log(acct, "已有 Google 会话 cookie，跳过（--force 强制重登）")
            results[acct] = "already"
            continue
        res = await login_one(acct, creds, headful=args.headful, proxy=args.proxy)
        results[acct] = "ok" if res else "fail"
        log(acct, f"=> {results[acct]}")
    print(json.dumps(results, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("accts", nargs="*")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--headful", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--proxy", default=os.environ.get("GEMINIWEB_PROXY", "http://127.0.0.1:7890"))
    a = ap.parse_args()
    asyncio.run(main_async(a))
