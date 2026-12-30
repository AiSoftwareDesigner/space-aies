#!/usr/bin/env python3
"""ChatGPT Web Google password login using Notion/matrix creds. Never prints secrets."""
from __future__ import annotations
import argparse, base64, hashlib, hmac, json, os, re, struct, sys, time
from pathlib import Path

DIR = Path(__file__).resolve().parents[1]
NOTION = Path('/home/ubuntu/ai-group-chat/workspace/NOTION_ACCOUNTS_MATRIX.json')
GDB = Path('/home/ubuntu/ai-group-chat/agy/skills/google-account-matrix/data/google_accounts_database.json')
PROXY = os.environ.get('CHATGPTWEB_PROXY', 'http://127.0.0.1:7890')

def totp(secret: str) -> str:
    if not secret: return ''
    s = secret.replace(' ', '').upper()
    s += '=' * ((8 - len(s) % 8) % 8)
    key = base64.b32decode(s)
    counter = int(time.time() // 30)
    h = hmac.new(key, struct.pack('>Q', counter), hashlib.sha1).digest()
    o = h[-1] & 0x0F
    return f"{(struct.unpack('>I', h[o:o+4])[0] & 0x7FFFFFFF) % 1000000:06d}"

def load_creds(acct: str, email_hint: str | None = None) -> dict:
    creds = {}
    hint = (email_hint or '').strip().lower()
    if NOTION.exists():
        m = json.loads(NOTION.read_text())
        # Prefer match by email (slot keys historically drifted vs config.json)
        by_email = None
        if hint:
            for _k, v in m.items():
                if isinstance(v, dict) and (v.get('email') or '').strip().lower() == hint:
                    by_email = v
                    break
                if isinstance(v, dict) and (v.get('raw_email') or '').strip().lower() == hint:
                    by_email = v
                    break
        src = by_email if by_email is not None else (m.get(acct) if isinstance(m.get(acct), dict) else None)
        if src:
            creds.update({k: src.get(k) for k in ('email', 'raw_email', 'password', '2fa_key', 'recovery_email')})
    if GDB.exists():
        g = json.loads(GDB.read_text())
        for a in g.get('accounts') or []:
            slot = a.get('chatgptweb_slot')
            em = (a.get('email') or '').lower()
            raw = (a.get('raw_email') or '').lower()
            if slot == acct or (hint and em == hint) or (hint and raw == hint) or (creds.get('email') and em == creds['email'].lower()):
                for k in ('email', 'raw_email', 'password', '2fa_key', 'recovery_email'):
                    if a.get(k) and not creds.get(k):
                        creds[k] = a[k]
                break
    if email_hint and not creds.get('email'):
        creds['email'] = email_hint
    return creds

def login(acct: str, headful: bool = False, timeout: int = 180) -> bool:
    from playwright.sync_api import sync_playwright
    cfg = json.loads((DIR/'config.json').read_text())
    email_hint = None
    for a in cfg.get('accounts') or []:
        if a.get('name') == acct:
            email_hint = a.get('email') or a.get('note'); break
    creds = load_creds(acct, email_hint)
    # Prefer pool config email (undotted) for the Google identifier field.
    email = email_hint or creds.get('email') or creds.get('raw_email')
    password = creds.get('password')
    two = creds.get('2fa_key') or ''
    if not email or not password:
        print(f'[{acct}] missing email/password in matrix')
        return False
    prof = DIR/'profiles'/acct
    prof.mkdir(mode=0o700, exist_ok=True)
    print(f'[{acct}] auto Google login for {email} -> chatgpt.com')
    env = dict(os.environ)
    env['DISPLAY'] = env.get('DISPLAY', ':0')
    env['XAUTHORITY'] = env.get('XAUTHORITY', '/run/user/1000/gdm/Xauthority')
    with sync_playwright() as pw:
        # Headful on leishen: bundled Chromium often TargetClosed; system google-chrome is stable.
        launch_kwargs = dict(
            user_data_dir=str(prof),
            headless=not headful,
            env=env,
            proxy={'server': PROXY, 'bypass': '127.0.0.1,localhost'},
            locale='zh-CN',
            viewport={'width': 1280, 'height': 860},
            args=[
                '--disable-blink-features=AutomationControlled',
                '--no-sandbox',
                '--disable-setuid-sandbox',
                '--no-first-run',
                '--disable-dev-shm-usage',
                '--disable-gpu',
            ],
            ignore_default_args=['--enable-automation'],
        )
        if headful:
            launch_kwargs['channel'] = 'chrome'
        ctx = pw.chromium.launch_persistent_context(**launch_kwargs)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.add_init_script("Object.defineProperty(navigator,'webdriver',{get:()=>undefined});")
        try:
            # Optional CF clearance graft (same egress IP) to bypass curl-403 challenge pages.
            graft = Path(os.environ.get('GRAFT_CF_JSON', '/tmp/cf_graft_cookies.json'))
            if graft.exists():
                try:
                    cookies = json.loads(graft.read_text())
                    if cookies:
                        ctx.add_cookies(cookies)
                        print(f'[{acct}] grafted {len(cookies)} CF cookies from {graft}', flush=True)
                except Exception as e:
                    print(f'[{acct}] CF graft skip: {e}', flush=True)
            # Prefer auth.openai.com — chatgpt.com/auth/login often spins forever under CF.
            landed = False
            for url in ('https://auth.openai.com/log-in', 'https://chatgpt.com/'):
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
            page.wait_for_timeout(1000)
            # already in?
            me = page.evaluate("""async () => { try { const r=await fetch('/backend-api/me'); return r.ok?await r.json():null;} catch(e){return null;} }""")
            # Anonymous chatgpt sessions have id but empty email — not a real login.
            if me and me.get('id') and (me.get('email') or '').strip():
                print(f"[{acct}] already logged in id={me.get('id')} email={me.get('email')}")
                return True
            print(f"[{acct}] not logged in (me email empty/guest); continuing Google SSO url={page.url}")

            def _click_login_cta(tag: str) -> bool:
                # 「你的会话已结束」大黑按钮 / auth login CTA
                candidates = []
                try:
                    candidates.append(page.get_by_role('button', name='登录').first)
                except Exception:
                    pass
                for sel in (
                    "button[data-testid='login-button']",
                    "button[data-login-button]",
                    "button:has-text('登录')",
                    "a:has-text('登录')",
                    "button:has-text('Log in')",
                    "button:has-text('Log In')",
                    "a:has-text('Log in')",
                ):
                    candidates.append(page.locator(sel).first)
                for loc in candidates:
                    try:
                        # Prefer first match; avoid strict-mode multi-hit
                        if not loc.is_visible():
                            continue
                        try:
                            txt = (loc.inner_text(timeout=1000) or '').strip()
                        except Exception:
                            txt = ''
                        if txt and ('条款' in txt or '隐私' in txt or len(txt) > 20):
                            continue
                        loc.click(force=True, timeout=5000)
                        page.wait_for_timeout(3000)
                        print(f"[{acct}] clicked login CTA ({tag}) text={txt!r} -> {page.url}")
                        return True
                    except Exception as e:
                        print(f"[{acct}] login CTA try fail ({tag}): {e}")
                        continue
                return False

            def _google_visible() -> bool:
                for sel in (
                    "button:has-text('使用 Google 账户继续')",
                    "button:has-text('Continue with Google')",
                    "button:has-text('继续使用 Google')",
                    "button[data-provider='google']",
                    "button:has-text('Google')",
                ):
                    loc = page.locator(sel)
                    try:
                        if loc.count() and loc.first.is_visible():
                            return True
                    except Exception:
                        pass
                return False

            def _on_google() -> bool:
                u = (page.url or '')
                return 'accounts.google.com' in u

            def _click_auth_openai_login() -> bool:
                """Black primary 登录 on auth.openai.com/log-in session-ended page."""
                try:
                    clicked = page.evaluate("""() => {
                      const nodes = Array.from(document.querySelectorAll('button,a,[role=button]'));
                      const hit = nodes.find(e => {
                        const t=(e.innerText||e.textContent||'').trim();
                        return t === '登录' || t === 'Log in' || t === 'Log In';
                      });
                      if (!hit) return false;
                      hit.click();
                      return true;
                    }""")
                    if clicked:
                        page.wait_for_timeout(3500)
                        print(f"[{acct}] clicked auth.openai primary 登录 -> {page.url[:120]}")
                        return True
                except Exception as e:
                    print(f"[{acct}] auth.openai JS click warn: {e}")
                return _click_login_cta('auth-openai')

            # Drain session-ended interstitial then land on provider chooser OR Google
            for round_i in range(6):
                if _google_visible() or _on_google():
                    break
                url_now = page.url or ''
                if 'auth.openai.com' in url_now:
                    _click_auth_openai_login()
                else:
                    _click_login_cta(f'round{round_i}')
                if _google_visible() or _on_google():
                    break
                # Prefer provider chooser over direct login_with (login_with often bounces to session-ended)
                if not _google_visible() and 'accounts.google.com' not in (page.url or ''):
                    try:
                        page.goto('https://auth.openai.com/log-in', timeout=45000, wait_until='domcontentloaded')
                        page.wait_for_timeout(2000)
                        print(f"[{acct}] goto auth.openai.com/log-in -> {page.url}")
                    except Exception as e:
                        print(f"[{acct}] goto openai log-in warn: {e}")
                    _click_login_cta(f'after-openai-auth-{round_i}')
                if _google_visible() or _on_google():
                    break
                if 'auth.openai.com' in (page.url or '') or round_i >= 2:
                    try:
                        page.goto('https://auth.openai.com/log-in', timeout=45000, wait_until='domcontentloaded')
                        page.wait_for_timeout(2000)
                        print(f"[{acct}] goto auth.openai.com/log-in -> {page.url}")
                    except Exception as e:
                        print(f"[{acct}] goto openai log-in warn: {e}")
                    _click_auth_openai_login()
                if _google_visible() or _on_google():
                    break
                # last resorts: google oauth entry
                if round_i >= 3:
                    try:
                        loc = page.locator("a[href*='connection=google'], button[data-provider='google']").first
                        if loc.count() and loc.is_visible():
                            loc.click(force=True)
                            page.wait_for_timeout(3000)
                            print(f"[{acct}] clicked google provider entry -> {page.url[:120]}")
                    except Exception:
                        pass

            # click Google unless already on accounts.google.com
            if not _on_google():
                clicked = False
                for _try in range(3):
                    if _on_google():
                        clicked = True
                        break
                    if 'auth.openai.com' in (page.url or ''):
                        _click_auth_openai_login()
                        page.wait_for_timeout(2000)
                    for sel in [
                        "button:has-text('使用 Google 账户继续')",
                        "button:has-text('Continue with Google')",
                        "button:has-text('继续使用 Google')",
                        "button[data-provider='google']",
                        "[data-testid*='google']",
                        "button:has-text('Google')",
                    ]:
                        loc = page.locator(sel)
                        try:
                            if loc.count() and loc.first.is_visible():
                                try:
                                    with page.expect_popup(timeout=8000) as pop_info:
                                        loc.first.click(force=True)
                                    page = pop_info.value
                                    print(f"[{acct}] clicked Google popup: {sel} -> {page.url[:100]}")
                                except Exception:
                                    loc.first.click(force=True)
                                    print(f"[{acct}] clicked Google same-tab: {sel}")
                                clicked = True
                                break
                        except Exception:
                            continue
                    if clicked or _on_google():
                        break
                    page.wait_for_timeout(1500)
                if not clicked and not _on_google():
                    try:
                        btns = page.evaluate("""() => Array.from(document.querySelectorAll('button,a')).slice(0,40).map(e => ({t:(e.innerText||'').trim().slice(0,80), href:e.href||'', test:e.getAttribute('data-testid')}))""")
                        print(f"[{acct}] DOM CTAs: {btns}")
                    except Exception as e:
                        print(f"[{acct}] DOM dump fail: {e}")
                    page.screenshot(path=str(DIR / f'state/login_{acct}_no_google.png'))
                    print(f'[{acct}] Google button missing url={page.url}')
                    return False
            else:
                print(f"[{acct}] already on Google: {page.url[:120]}")

            try:
                page.wait_for_load_state('domcontentloaded', timeout=20000)
            except Exception:
                pass
            page.wait_for_timeout(1500)
            try:
                for pg in list(ctx.pages):
                    u = pg.url or ''
                    if 'accounts.google.com' in u:
                        page = pg
                        print(f"[{acct}] switched to Google page: {u[:100]}")
                        break
            except Exception as e:
                print(f"[{acct}] popup switch warn: {e}")

            t0 = time.time()
            while time.time() - t0 < timeout:
                try:
                    url = page.url or ''
                    # Account chooser: use another account if wrong account listed
                    if 'accountchooser' in url or page.locator("text=使用其他账号").count():
                        try:
                            other = page.get_by_text('使用其他账号', exact=False)
                            if other.count() and other.first.is_visible():
                                other.first.click(force=True)
                                page.wait_for_timeout(2000)
                                print(f"[{acct}] clicked 使用其他账号")
                                continue
                        except Exception:
                            pass
                        # click matching email tile if present
                        try:
                            tile = page.get_by_text(email, exact=False)
                            if tile.count() and tile.first.is_visible():
                                tile.first.click(force=True)
                                page.wait_for_timeout(2500)
                                print(f"[{acct}] clicked account tile {email}")
                                continue
                        except Exception:
                            pass
                    if page.locator('input[type=email], input[name=identifier]').count():
                        el = page.locator('input[type=email], input[name=identifier]').first
                        if el.is_visible():
                            el.fill('')
                            el.type(email, delay=40)
                            clicked_next=False
                            for s in ['#identifierNext', 'button:has-text("下一步")', 'button:has-text("Next")']:
                                loc=page.locator(s)
                                if loc.count():
                                    try:
                                        loc.first.click(force=True, timeout=8000)
                                        clicked_next=True
                                        break
                                    except Exception as e:
                                        print(f"[{acct}] identifierNext warn {s}: {str(e)[:80]}")
                            if not clicked_next:
                                try:
                                    page.keyboard.press('Enter')
                                except Exception:
                                    pass
                            page.wait_for_timeout(2500)
                            continue
                    if page.locator('input[type=password], input[name=Passwd]').count():
                        el = page.locator('input[type=password], input[name=Passwd]').first
                        if el.is_visible():
                            el.fill('')
                            el.type(password, delay=40)
                            for s in ['#passwordNext', 'button:has-text("下一步")', 'button:has-text("Next")']:
                                loc=page.locator(s)
                                if loc.count():
                                    try:
                                        loc.first.click(force=True, timeout=8000)
                                        break
                                    except Exception as e:
                                        print(f"[{acct}] passwordNext warn: {str(e)[:80]}")
                                        page.keyboard.press('Enter')
                                        break
                            page.wait_for_timeout(3000)
                            continue
                    if two and page.locator('input[id=totpPin], input[name=totpPin], input[type=tel]').count():
                        el = page.locator('input[id=totpPin], input[name=totpPin], input[type=tel]').first
                        if el.is_visible():
                            code = totp(two)
                            el.fill('')
                            el.type(code, delay=40)
                            for s in ['#totpNext', 'button:has-text("下一步")', 'button:has-text("Next")', 'button:has-text("验证")']:
                                if page.locator(s).count():
                                    page.locator(s).first.click()
                                    break
                            page.wait_for_timeout(3000)
                            continue
                    # dismiss Chrome password save / bubble overlays
                    try:
                        for s in ["button:has-text('Never')", "button:has-text('永不')", "button:has-text('Not now')", "[aria-label='Close']", "button:has-text('Save')"]:
                            loc = page.locator(s)
                            if loc.count() and loc.first.is_visible():
                                # prefer Never over Save
                                if 'Save' in s and page.locator("button:has-text('Never')").count():
                                    continue
                                loc.first.click(force=True)
                                page.wait_for_timeout(500)
                                print(f"[{acct}] dismissed overlay via {s}")
                                break
                        page.keyboard.press('Escape')
                    except Exception:
                        pass
                    # OpenAI about-you / age gate (new Google accounts)
                    if 'about-you' in url or page.locator('text=你的年龄').count() or page.locator('text=How old are you').count():
                        try:
                            filled = page.evaluate("""() => {
                              const inputs=[...document.querySelectorAll('input')];
                              const setter=Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype,'value').set;
                              let age=null, name=null;
                              for (const i of inputs){
                                const p=((i.placeholder||'')+(i.name||'')+(i.id||'')+(i.getAttribute('aria-label')||'')+(i.type||'')).toLowerCase();
                                if (!age && (i.type==='number' || /age|年龄|岁/.test(p))) age=i;
                                if (!name && (/name|姓名|full/.test(p) || i.type==='text')) name=i;
                              }
                              if (!age && inputs.length>=2) age=inputs[1];
                              if (!name && inputs.length>=1) name=inputs[0];
                              if (name && !(name.value||'').trim()){
                                setter.call(name,'hai guan');
                                name.dispatchEvent(new Event('input',{bubbles:true}));
                                name.dispatchEvent(new Event('change',{bubbles:true}));
                              }
                              if (!age) return 'no-age-input';
                              age.focus();
                              setter.call(age,'28');
                              age.dispatchEvent(new Event('input',{bubbles:true}));
                              age.dispatchEvent(new Event('change',{bubbles:true}));
                              // React 17+ often listens on the tracker
                              const proto=Object.getPrototypeOf(age);
                              const key=Object.keys(age).find(k=>k.startsWith('__reactProps')||k.startsWith('__reactEventHandlers'));
                              if (key && age[key] && age[key].onChange){
                                try { age[key].onChange({target:age}); } catch(e) {}
                              }
                              return 'age='+(age.value||'');
                            }""")
                            print(f"[{acct}] about-you react-fill {filled}")
                            # Also type via Playwright as backup
                            try:
                                age_loc = page.locator('input[type=number]').first
                                if age_loc.count() and age_loc.is_visible():
                                    age_loc.click(force=True)
                                    age_loc.press('Control+a')
                                    age_loc.press_sequentially('28', delay=60)
                                else:
                                    vis = page.locator('input:visible')
                                    if vis.count() >= 2:
                                        a = vis.nth(1)
                                        a.click(force=True)
                                        a.press('Control+a')
                                        a.press_sequentially('28', delay=60)
                            except Exception as e:
                                print(f"[{acct}] about-you press_seq warn: {e}")
                            page.wait_for_timeout(600)
                            btn = page.get_by_role('button', name=re.compile(r'继续|Continue', re.I))
                            if btn.count():
                                btn.first.click(force=True)
                                print(f"[{acct}] about-you clicked continue")
                            else:
                                for s in ["button:has-text('继续')", "button:has-text('Continue')"]:
                                    loc = page.locator(s)
                                    if loc.count() and loc.first.is_visible():
                                        loc.first.click(force=True)
                                        print(f"[{acct}] about-you clicked continue via {s}")
                                        break
                            page.wait_for_timeout(4000)
                            continue
                        except Exception as e:
                            print(f"[{acct}] about-you warn: {e}")
                    for s in ["button:has-text('继续')", "button:has-text('Continue')", "button:has-text('允许')", "button:has-text('Allow')", "button:has-text('我了解')", "button:has-text('完成')"]:
                        loc = page.locator(s)
                        if loc.count() and loc.first.is_visible():
                            loc.first.click()
                            page.wait_for_timeout(2000)
                            break
                    if 'chatgpt.com' in url and '/auth/' not in url:
                        me = page.evaluate("""async () => { try { const r=await fetch('/backend-api/me'); return r.ok?await r.json():null;} catch(e){return null;} }""")
                        if me and me.get('id') and (me.get('email') or '').strip():
                            print(f"[{acct}] SUCCESS id={me.get('id')} email={me.get('email')}")
                            return True
                        # UI fallback: composer / sidebar means session is real even if /me flaky
                        try:
                            ui_ok = page.evaluate("""() => {
                              const t=(document.body&&document.body.innerText)||'';
                              if (/今天想聊些什么|What can I help|Ask anything|给 ChatGPT 发送消息/.test(t)) return true;
                              if (document.querySelector('[data-testid="composer"], #prompt-textarea, textarea')) return true;
                              return false;
                            }""")
                            if ui_ok:
                                print(f"[{acct}] SUCCESS via UI fallback url={url[:80]} me={bool(me)}")
                                return True
                        except Exception:
                            pass
                    page.wait_for_timeout(1500)
                except Exception as e:
                    msg = str(e)
                    if 'Execution context was destroyed' in msg or 'navigation' in msg.lower() or 'Target closed' in msg:
                        print(f"[{acct}] nav race, retry: {msg[:120]}")
                        try:
                            page.wait_for_load_state('domcontentloaded', timeout=15000)
                        except Exception:
                            pass
                        try:
                            for pg in list(ctx.pages):
                                if not pg.is_closed():
                                    page = pg
                        except Exception:
                            pass
                        page.wait_for_timeout(1500)
                        continue
                    print(f"[{acct}] loop warn: {msg[:160]}")
                    page.wait_for_timeout(1500)
            page.screenshot(path=str(DIR / f'state/login_{acct}_timeout.png'))
            print(f'[{acct}] timeout url={page.url}')
            return False
        finally:
            ctx.close()

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('acct')
    ap.add_argument('--headful', action='store_true')
    args=ap.parse_args()
    ok=login(args.acct, headful=args.headful)
    print('Result', 'SUCCESS' if ok else 'FAILED')
    sys.exit(0 if ok else 1)

if __name__=='__main__':
    main()
