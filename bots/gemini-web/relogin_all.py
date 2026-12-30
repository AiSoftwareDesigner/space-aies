#!/usr/bin/env python3
"""把 Notion 账号矩阵里的 Google 账号逐个「密码 + TOTP」重新登录到 gemini-web。

设计要点（2026-11-02 实测教训）：
1. Google 的 v3 登录页是重 SPA，经代理加载 20–60 秒/步；不能按固定 sleep 走，必须轮询 URL/输入框。
2. nodriver 的 page.evaluate 在导航期间会**永久阻塞**，所以每次 evaluate 都包 asyncio.wait_for。
3. nodriver 不自动调用箭头函数：DOM 操作一律写 `(() => {...})()`。
4. Playwright 会被 Google 判「浏览器不安全」（/signin/rejected），所以坚持用 nodriver + 真 Chrome。
5. 任何一步超过预算就截图落盘并换下一个账号，不做无意义重试。

用法：
  python3 relogin_all.py                 # 处理矩阵里所有有密码的账号
  python3 relogin_all.py acct12 acct13   # 指定账号
  python3 relogin_all.py --keep-profile  # 保留旧 profile（默认会备份后换全新 profile）
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import subprocess
import sys
import time

import login_nodriver as L
import web

GEMINI = "https://gemini.google.com/app"
SIGNIN = ("https://accounts.google.com/ServiceLogin?hl=zh-CN&continue=" + GEMINI)
SHOT = os.path.join(web.DIR, "state")
LOG = os.path.join(web.DIR, "state", "relogin_all.log")


def log(acct, msg):
    line = f"{time.strftime('%H:%M:%S')} [{acct}] {msg}"
    print(line, flush=True)
    try:
        with open(LOG, "a") as f:
            f.write(line + "\n")
    except OSError:
        pass


async def ev(page, js, default=None, secs=20):
    """带超时的 evaluate：导航期间 nodriver 会卡死，绝不能裸调。"""
    try:
        return await asyncio.wait_for(page.evaluate(js), timeout=secs)
    except Exception:
        return default


async def href(page):
    v = await ev(page, "location.href", "", secs=12)
    return v if isinstance(v, str) else ""


async def text(page, n=600):
    v = await ev(page, f"(document.body ? document.body.innerText : '').slice(0,{n})", "", secs=15)
    return v if isinstance(v, str) else ""


async def shot(page, acct, tag):
    try:
        p = os.path.join(SHOT, f"relogin_{acct}_{tag}.png")
        await asyncio.wait_for(page.save_screenshot(p), timeout=25)
        log(acct, f"截图 {p}")
    except Exception:
        pass


async def click(page, pattern) -> str:
    """按坐标做真实鼠标点击（Google 登录页只认真实指针事件）。

    选择器放宽到 role=link/radio/li/div[jsname]，并优先点「最小可点元素」，
    避免点到外层容器；失败时把页面上所有可点文本打出来，方便定位。
    """
    js = """(() => {
      const re = new RegExp(%s);
      const sel = 'button,[role=button],[role=link],[role=radio],li,div[jsname],a,span,label';
      const cand = [...document.querySelectorAll(sel)].filter(b => {
        const r = b.getBoundingClientRect();
        return b.offsetParent !== null && r.width > 16 && r.height > 8 && re.test((b.innerText||'').trim());
      });
      if (!cand.length) {
        const all = [...document.querySelectorAll('button,[role=button],[role=link],[role=radio],li')]
          .filter(b => b.offsetParent !== null && (b.innerText||'').trim())
          .map(b => (b.innerText||'').trim().slice(0, 24));
        return JSON.stringify({none: true, seen: [...new Set(all)].slice(0, 14)});
      }
      cand.sort((a, b) => {
        const ra = a.getBoundingClientRect(), rb = b.getBoundingClientRect();
        return ra.width * ra.height - rb.width * rb.height;
      });
      const b = cand[0], r = b.getBoundingClientRect();
      return JSON.stringify({x: r.x + r.width / 2, y: r.y + r.height / 2,
                             t: (b.innerText || '').trim().slice(0, 20)});
    })()""" % json.dumps(pattern)
    v = await ev(page, js, "none", secs=15)
    if isinstance(v, str) and v.startswith("{"):
        d = json.loads(v)
        if d.get("none"):
            log("?", f"没找到「{pattern}」，页面可选文本={d.get('seen')}")
            return "none"
        try:
            await asyncio.wait_for(page.mouse_click(int(d["x"]), int(d["y"])), timeout=15)
            return d.get("t") or "clicked"
        except Exception:
            return "click-err"
    return "none"


async def wait_input(page, sels, secs):
    """轮询输入框（不看 evaluate，直接用 select，避免 evaluate 卡死）。"""
    t = time.time()
    while time.time() - t < secs:
        for sel in sels:
            try:
                el = await asyncio.wait_for(page.select(sel, timeout=2), timeout=8)
            except Exception:
                el = None
            if el:
                return el
        await asyncio.sleep(2)
    return None


async def type_into(el, value, per_char=0.08):
    try:
        await asyncio.wait_for(el.click(), timeout=12)
    except Exception:
        pass
    for ch in value:
        try:
            await el.send_keys(ch)
        except Exception:
            return False
        await asyncio.sleep(per_char)
    return True


async def run_one(acct, creds, proxy, keep_profile=False, budget=900):
    import nodriver as uc

    email = (creds.get("raw_email") or creds.get("email") or "").strip()
    password = creds.get("password") or ""
    totp = (creds.get("2fa_key") or "").strip()
    if not email or not password:
        log(acct, "Notion 里没有密码，跳过（需人工）")
        return "no-creds"

    prof = os.path.join(web.DIR, "profiles", acct)
    if os.path.isdir(prof) and not keep_profile:
        bak = os.path.join(web.DIR, "profiles_backup")
        os.makedirs(bak, exist_ok=True)
        try:
            os.rename(prof, os.path.join(bak, f"{acct}.bak-{time.strftime('%Y%m%d-%H%M%S')}"))
        except OSError:
            shutil.rmtree(prof, ignore_errors=True)
    os.makedirs(prof, exist_ok=True)
    for n in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
        p = os.path.join(prof, n)
        if os.path.islink(p) or os.path.exists(p):
            try:
                os.unlink(p)
            except OSError:
                pass

    disp = ":%d" % (160 + (sum(map(ord, acct)) % 20))
    xvfb = subprocess.Popen(["Xvfb", disp, "-screen", "0", "1440x900x24", "-nolisten", "tcp"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    await asyncio.sleep(1.5)
    os.environ["DISPLAY"] = disp

    args = ["--no-first-run", "--no-default-browser-check", "--disable-gpu", "--lang=zh-CN",
            "--window-size=1440,900",
            f"--proxy-server={proxy}", "--proxy-bypass-list=127.0.0.1,localhost"]
    browser = None
    try:
        browser = await uc.start(user_data_dir=prof, browser_args=args, headless=False,
                                 sandbox=False, lang="zh-CN")
        page = await browser.get(SIGNIN, new_tab=False)
        log(acct, f"打开登录页 {await href(page)}")
        await asyncio.sleep(8)

        em = await wait_input(page, ("#identifierId", 'input[name="identifier"]'), 120)
        if not em:
            log(acct, "120s 内没等到邮箱框"); await shot(page, acct, "noform"); return "no-form"

        advanced = False
        for attempt in range(6):
            url = await href(page)
            if "challenge" in url or await wait_input(page, ('input[name="Passwd"]',), 1):
                advanced = True
                break
            em = await wait_input(page, ("#identifierId", 'input[name="identifier"]'), 2)
            if not em:
                advanced = "challenge" in (await href(page))
                if advanced:
                    break
                await asyncio.sleep(5)
                continue
            cur = await ev(page, "document.querySelector('#identifierId') ? document.querySelector('#identifierId').value : ''", "", 12)
            if cur != email:
                log(acct, f"输入邮箱（第 {attempt+1} 次）")
                await type_into(em, email)
                await asyncio.sleep(1.2)
            got = await click(page, "下一步|Next|继续|Continue")
            log(acct, f"提交 -> {got}")
            for _ in range(4):
                await asyncio.sleep(4)
                if "challenge" in (await href(page)) or await wait_input(page, ('input[name="Passwd"]',), 1):
                    advanced = True
                    break
            if advanced:
                break
            log(acct, "URL 未推进，准备重点击")
        if not advanced:
            log(acct, "邮箱步无法推进"); await shot(page, acct, "stuck-email"); return "stuck-email"
        log(acct, "已进入下一步页")

        step = "email"
        pwd_done = code_done = False
        deadline = time.time() + budget
        last_log = 0
        while time.time() < deadline:
            await asyncio.sleep(3)
            url = await href(page)

            # 1) 密码
            if not pwd_done:
                pwd = await wait_input(page, ('input[name="Passwd"]',), 1)
                if pwd:
                    log(acct, "输入密码")
                    await type_into(pwd, password)
                    await asyncio.sleep(0.6)
                    log(acct, "提交密码 -> " + await click(page, "下一步|Next|继续|Continue"))
                    pwd_done = True
                    step = "password"
                    await asyncio.sleep(6)
                    t = await text(page, 300)
                    if "密码不正确" in t or "Wrong password" in t:
                        log(acct, "密码不正确"); await shot(page, acct, "badpwd"); return "bad-password"
                    continue

            # 2) TOTP
            if not code_done:
                pin = await wait_input(page, ('input[name="totpPin"]', "#totpPin",
                                              'input[autocomplete="one-time-code"]', 'input[type="tel"]'), 1)
                if pin:
                    if not totp:
                        log(acct, "需要 2FA 但 Notion 无密钥"); await shot(page, acct, "need2fa"); return "need-2fa"
                    code = L.get_totp(totp)
                    if not code:
                        log(acct, "2fa_key 非法 base32"); return "bad-2fa-key"
                    log(acct, f"输入 TOTP {code}")
                    await type_into(pin, code, per_char=0.12)
                    await asyncio.sleep(0.8)
                    log(acct, "提交验证码 -> " + await click(page, "下一步|Next|继续|Continue"))
                    code_done = True
                    step = "totp"
                    await asyncio.sleep(8)
                    t = await text(page, 400)
                    if "验证码不正确" in t or "Wrong code" in t or "输入验证码" in t:
                        log(acct, "验证码被拒（密钥与账号不匹配？）")
                        await shot(page, acct, "badtotp")
                        return "bad-totp"
                    continue

            # 3) 选择验证方式 → 身份验证器
            t = await text(page, 600)
            if ("选择一种验证方式" in t or "试试其他方式" in t or "Choose a way to sign in" in t
                    or "在您的手机上" in t or "点按" in t or "tap Yes" in t):
                if totp:
                    got = await click(page, "身份验证器|Authenticator|验证器应用")
                    if got != "none":
                        log(acct, f"选了身份验证器（{got}）")
                        await asyncio.sleep(5)
                        continue
                    # 先点「试试其他方式」，把选项列表打开再选
                    got2 = await click(page, "试试其他方式|Try another way|其他方式")
                    if got2 != "none":
                        log(acct, f"展开其他方式（{got2}）")
                        await asyncio.sleep(5)
                        continue
                log(acct, "需要人工选验证方式"); await shot(page, acct, "otherways"); return "need-manual-2fa"

            # 4) 人机验证
            if "证明您不是自动程序" in t or "not a robot" in t.lower():
                log(acct, "Google 弹人机验证"); await shot(page, acct, "captcha")
                if totp and await click(page, "试试其他方式|Try another way") != "none":
                    await asyncio.sleep(4)
                    continue
                return "captcha"

            # 5) 已登录？
            if L.cookie_has_session(acct):
                log(acct, "拿到 Google 认证 cookie，验证 Gemini…")
                g = await browser.get(GEMINI, new_tab=False)
                await asyncio.sleep(8)
                if await wait_input(g, ('rich-textarea div.ql-editor', 'div[contenteditable="true"]'), 60):
                    open(os.path.join(web.DIR, "profiles", f"{acct}.email"), "w").write(email + "\n")
                    open(os.path.join(web.DIR, "profiles", f"{acct}.mode"), "w").write("headless\n")
                    n = await L.export_cookies(browser, acct)
                    log(acct, f"✅ 登录成功（认证 cookie {n} 条）")
                    return "ok"
                page = await browser.get(SIGNIN, new_tab=False)
                continue

            if time.time() - last_log > 30:
                last_log = time.time()
                log(acct, f"等待中 step={step} url={url[:70]}")

        log(acct, "超时"); await shot(page, acct, "timeout"); return "timeout"
    except Exception as e:
        log(acct, f"异常 {type(e).__name__}: {str(e)[:160]}")
        return "error"
    finally:
        try:
            if browser:
                browser.stop()
        except Exception:
            pass
        try:
            xvfb.terminate()
        except Exception:
            pass


async def main_async(a):
    m = L.load_matrix()
    accts = list(a.accts) or [k for k, v in m.items() if v.get("password")]
    results = {}
    for acct in accts:
        results[acct] = await run_one(acct, m.get(acct) or {}, a.proxy,
                                      keep_profile=a.keep_profile, budget=a.budget)
        log(acct, f"=> {results[acct]}")
        try:
            json.dump(results, open(os.path.join(web.DIR, "state", "relogin_all.json"), "w"),
                      ensure_ascii=False, indent=1)
        except OSError:
            pass
        await asyncio.sleep(3)
    print(json.dumps(results, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("accts", nargs="*")
    ap.add_argument("--proxy", default=os.environ.get("GEMINIWEB_PROXY", "http://127.0.0.1:7891"))
    ap.add_argument("--budget", type=int, default=900)
    ap.add_argument("--keep-profile", action="store_true")
    asyncio.run(main_async(ap.parse_args()))
