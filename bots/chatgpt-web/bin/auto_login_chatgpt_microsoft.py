#!/usr/bin/env python3
"""ChatGPT Web Microsoft/Outlook password login. Never prints secrets."""
from __future__ import annotations
import argparse, json, os, sys, time
from pathlib import Path

DIR = Path(__file__).resolve().parents[1]
PROXY = os.environ.get('CHATGPTWEB_PROXY', 'http://127.0.0.1:7890')
CAND = Path('/home/ubuntu/ai-group-chat/workspace/account_continue_1793513759/leishen_outlook_candidates.json')


def load_ms_cred(email: str | None = None, index: int = 0) -> dict:
    if not CAND.exists():
        return {}
    rows = json.loads(CAND.read_text())
    if email:
        for r in rows:
            if (r.get('email') or '').lower() == email.lower():
                return r
        return {}
    if 0 <= index < len(rows):
        return rows[index]
    return {}


def login(acct: str, email: str, password: str, headful: bool = True, timeout: int = 240) -> bool:
    from playwright.sync_api import sync_playwright
    prof = DIR / 'profiles' / acct
    prof.mkdir(mode=0o700, exist_ok=True)
    print(f'[{acct}] auto Microsoft login for {email} -> chatgpt.com')
    env = dict(os.environ)
    env['DISPLAY'] = env.get('DISPLAY', ':0')
    with sync_playwright() as pw:
        kwargs = dict(
            user_data_dir=str(prof),
            headless=not headful,
            env=env,
            proxy={'server': PROXY, 'bypass': '127.0.0.1,localhost'},
            locale='zh-CN',
            viewport={'width': 1280, 'height': 860},
            args=[
                '--disable-blink-features=AutomationControlled',
                '--no-sandbox',
                '--no-first-run',
                '--disable-dev-shm-usage',
                '--disable-gpu',
            ],
            ignore_default_args=['--enable-automation'],
        )
        if headful:
            kwargs['channel'] = 'chrome'
        ctx = pw.chromium.launch_persistent_context(**kwargs)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.add_init_script("Object.defineProperty(navigator,'webdriver',{get:()=>undefined});")
        try:
            graft = Path(os.environ.get('GRAFT_CF_JSON', '/tmp/cf_graft_cookies.json'))
            if graft.exists():
                try:
                    cookies = json.loads(graft.read_text())
                    if cookies:
                        ctx.add_cookies(cookies)
                        print(f'[{acct}] grafted {len(cookies)} CF cookies from {graft}', flush=True)
                except Exception as e:
                    print(f'[{acct}] CF graft skip: {e}', flush=True)
            # chatgpt.com homepage often hangs under CF; prefer auth.openai.com then MS IdP.
            landed = False
            for url in (
                'https://auth.openai.com/log-in',
                'https://chatgpt.com/',
            ):
                try:
                    page.goto(url, timeout=45000, wait_until='domcontentloaded')
                    page.wait_for_timeout(2000)
                    print(f'[{acct}] landed {page.url}', flush=True)
                    landed = True
                    break
                except Exception as e:
                    print(f'[{acct}] goto warn {url}: {e}', flush=True)
            if not landed:
                print(f'[{acct}] cannot open auth entry', flush=True)
                return False
            try:
                me = page.evaluate("""async () => { try { const r=await fetch('/backend-api/me'); return r.ok?await r.json():null;} catch(e){return null;} }""")
            except Exception:
                me = None
            if me and me.get('id') and (me.get('email') or '').strip():
                print(f"[{acct}] already logged in id={me.get('id')} email={me.get('email')}")
                return True

            def click_login():
                for sel in ["button:has-text('登录')", "button:has-text('Log in')", "a:has-text('登录')"]:
                    loc = page.locator(sel)
                    if loc.count() and loc.first.is_visible():
                        try:
                            t = (loc.first.inner_text(timeout=800) or '').strip()
                        except Exception:
                            t = ''
                        if t and ('条款' in t or '隐私' in t):
                            continue
                        loc.first.click(force=True)
                        page.wait_for_timeout(2500)
                        print(f"[{acct}] clicked login CTA -> {page.url[:100]}")
                        return True
                return False

            # Outlook mailbox: prefer OpenAI email→Continue path (Microsoft OAuth often
            # bounces back to「会话已结束」under this CF/tunnel). Fall back to MS IdP later.
            prefer_email = '@outlook.' in email.lower() or '@hotmail.' in email.lower() or '@live.' in email.lower()
            for _ in range(3):
                if 'login.microsoftonline.com' in (page.url or '') or 'login.live.com' in (page.url or ''):
                    break
                # session-ended → 登录 (must clear before email field is real)
                if page.locator("text=你的会话已结束").count() or page.locator("text=session has ended").count():
                    try:
                        page.evaluate("""() => {
                          const b=[...document.querySelectorAll('button,a')].find(e => (e.innerText||'').trim()==='登录' || (e.innerText||'').trim()==='Log in');
                          if (b) b.click();
                        }""")
                        page.wait_for_timeout(2500)
                        print(f'[{acct}] JS-clicked 登录 on session-ended', flush=True)
                    except Exception as e:
                        print(f'[{acct}] session-ended JS click warn: {e}', flush=True)
                        click_login()
                if prefer_email:
                    # Real welcome-back email box (not hidden DOM on session-ended)
                    welcome = page.locator("text=欢迎回来").count() or page.locator("text=Welcome back").count()
                    em = page.locator("input[type=email]:visible, input[name=email]:visible, input[autocomplete=username]:visible")
                    if welcome and em.count():
                        print(f'[{acct}] welcome-back email field visible; skip Microsoft OAuth', flush=True)
                        break
                click_login()
                if prefer_email and not (
                    page.locator("text=你的会话已结束").count() or page.locator("text=session has ended").count()
                ):
                    # after 登录, wait for welcome-back once
                    page.wait_for_timeout(2000)
                    if page.locator("text=欢迎回来").count() or page.locator("input[type=email]:visible").count():
                        break
                # Microsoft provider (non-outlook or email field missing)
                clicked = False
                for sel in [
                    "button:has-text('继续使用 Microsoft')",
                    "button:has-text('Continue with Microsoft')",
                    "button:has-text('使用 Microsoft 账户继续')",
                    "button:has-text('Microsoft')",
                    "button[data-provider='windowslive']",
                    "button[data-provider='microsoft']",
                ]:
                    loc = page.locator(sel)
                    if loc.count() and loc.first.is_visible():
                        loc.first.click(force=True)
                        page.wait_for_timeout(3000)
                        print(f"[{acct}] clicked Microsoft provider {sel}")
                        clicked = True
                        break
                if clicked:
                    break
                try:
                    page.goto('https://auth.openai.com/log-in', timeout=45000, wait_until='domcontentloaded')
                    page.wait_for_timeout(2000)
                except Exception as e:
                    print(f'[{acct}] auth.openai retry warn: {e}', flush=True)

            t0 = time.time()
            while time.time() - t0 < timeout:
                url = page.url or ''
                try:
                    # Re-drain auth.openai session-ended interstitial
                    if 'auth.openai.com' in url and (
                        page.locator("text=你的会话已结束").count()
                        or page.locator("text=session has ended").count()
                        or page.locator("button:has-text('登录')").count()
                    ):
                        try:
                            btn = page.locator("button:has-text('登录')").first
                            if btn.count() and btn.is_visible():
                                btn.click(force=True)
                                page.wait_for_timeout(2000)
                                print(f'[{acct}] re-clicked 登录 on session-ended', flush=True)
                        except Exception:
                            pass
                        for sel in [
                            "button:has-text('使用 Microsoft 账户继续')",
                            "button:has-text('继续使用 Microsoft')",
                            "button:has-text('Continue with Microsoft')",
                            "button:has-text('Microsoft')",
                        ]:
                            loc = page.locator(sel)
                            if loc.count() and loc.first.is_visible():
                                loc.first.click(force=True)
                                page.wait_for_timeout(2500)
                                print(f'[{acct}] re-clicked Microsoft {sel}', flush=True)
                                break
                    # Still on session-ended? click 登录 again
                    if page.locator("text=你的会话已结束").count() or page.locator("text=session has ended").count():
                        try:
                            page.evaluate("""() => {
                              const b=[...document.querySelectorAll('button,a')].find(e => (e.innerText||'').trim()==='登录' || (e.innerText||'').trim()==='Log in');
                              if (b) b.click();
                            }""")
                            page.wait_for_timeout(2000)
                            print(f'[{acct}] loop JS 登录', flush=True)
                        except Exception:
                            pass
                    # OpenAI / Microsoft email field then Continue
                    for sel in ['input[name=loginfmt]', 'input[type=email]', '#i0116', 'input[name=email]', 'input[autocomplete=username]']:
                        loc = page.locator(f'{sel}:visible')
                        if loc.count() and loc.first.is_visible():
                            try:
                                cur = (loc.first.input_value(timeout=800) or '').strip()
                            except Exception:
                                cur = ''
                            if cur.lower() != email.lower():
                                loc.first.fill(email, timeout=10000)
                                print(f'[{acct}] filled email into {sel}', flush=True)
                            for s in [
                                "button:has-text('继续')",
                                "button:has-text('Continue')",
                                'input[type=submit]',
                                '#idSIButton9',
                                "button:has-text('Next')",
                                "button:has-text('下一步')",
                            ]:
                                b = page.locator(s)
                                if b.count() and b.first.is_visible():
                                    # avoid OAuth provider buttons that also contain 继续
                                    try:
                                        t = (b.first.inner_text(timeout=600) or '').strip()
                                    except Exception:
                                        t = ''
                                    if t and ('Google' in t or 'Microsoft' in t or 'Apple' in t or '电话' in t):
                                        continue
                                    b.first.click(force=True)
                                    print(f'[{acct}] clicked continue via {s} text={t!r}', flush=True)
                                    break
                            page.wait_for_timeout(2500)
                            break
                    # password (OpenAI or Microsoft)
                    for sel in ['input[name=passwd]', 'input[type=password]', '#i0118', 'input[name=password]', 'input[autocomplete=current-password]']:
                        loc = page.locator(sel)
                        if loc.count() and loc.first.is_visible():
                            loc.first.fill('')
                            loc.first.type(password, delay=35)
                            print(f'[{acct}] typed password into {sel}', flush=True)
                            for s in [
                                'input[type=submit]',
                                '#idSIButton9',
                                "button:has-text('Sign in')",
                                "button:has-text('登录')",
                                "button:has-text('Continue')",
                                "button:has-text('继续')",
                            ]:
                                b = page.locator(s)
                                if b.count() and b.first.is_visible():
                                    b.first.click(force=True)
                                    print(f'[{acct}] clicked password submit {s}', flush=True)
                                    break
                            page.wait_for_timeout(3000)
                            break
                    # stay signed in / KMSI
                    for s in ["input[type=submit]#idSIButton9", "button:has-text('Yes')", "button:has-text('是')", "button:has-text('No')"]:
                        loc = page.locator(s)
                        if loc.count() and loc.first.is_visible() and ('kmsi' in url.lower() or 'Stay' in (page.content()[:500] if False else '') or True):
                            # Prefer Yes for persistence
                            if 'No' in s and page.locator("button:has-text('Yes')").count():
                                continue
                            try:
                                loc.first.click(force=True, timeout=2000)
                                page.wait_for_timeout(2000)
                            except Exception:
                                pass
                    # about-you age
                    if 'about-you' in url or page.locator('text=你的年龄').count():
                        vis = page.locator('input:visible')
                        if vis.count() >= 2:
                            a = vis.nth(1)
                            a.click()
                            a.fill('28')
                        for s in ["button:has-text('继续')", "button:has-text('Continue')"]:
                            if page.locator(s).count():
                                page.locator(s).first.click(force=True)
                                break
                        page.wait_for_timeout(3000)
                    if 'chatgpt.com' in url and '/auth/' not in url and 'login.' not in url:
                        me = page.evaluate("""async () => { try { const r=await fetch('/backend-api/me'); return r.ok?await r.json():null;} catch(e){return null;} }""")
                        if me and me.get('id') and (me.get('email') or '').strip():
                            print(f"[{acct}] SUCCESS id={me.get('id')} email={me.get('email')}")
                            return True
                        ui = page.evaluate("""() => { const t=(document.body&&document.body.innerText)||''; return /今天想聊些什么|What can I help|Ask anything/.test(t); }""")
                        if ui:
                            print(f"[{acct}] SUCCESS via UI")
                            return True
                    page.wait_for_timeout(1500)
                except Exception as e:
                    msg = str(e)
                    if 'Execution context was destroyed' in msg or 'navigation' in msg.lower():
                        print(f"[{acct}] nav race: {msg[:100]}")
                        page.wait_for_timeout(1500)
                        continue
                    print(f"[{acct}] loop warn: {msg[:140]}")
                    page.wait_for_timeout(1500)
            page.screenshot(path=str(DIR / f'state/login_{acct}_ms_timeout.png'))
            print(f'[{acct}] timeout url={page.url}')
            return False
        finally:
            ctx.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('acct')
    ap.add_argument('--email', default='')
    ap.add_argument('--index', type=int, default=0, help='index into outlook candidates if --email omitted')
    ap.add_argument('--headful', action='store_true', default=True)
    ap.add_argument('--headless', action='store_true')
    args = ap.parse_args()
    cred = load_ms_cred(args.email or None, args.index)
    email = args.email or cred.get('email')
    password = cred.get('email_password') or cred.get('password')
    if not email or not password:
        print(f'[{args.acct}] missing outlook email/password')
        sys.exit(2)
    ok = login(args.acct, email, password, headful=not args.headless)
    print('Result', 'SUCCESS' if ok else 'FAILED')
    sys.exit(0 if ok else 1)


if __name__ == '__main__':
    main()
