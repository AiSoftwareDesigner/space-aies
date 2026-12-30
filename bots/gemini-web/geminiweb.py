#!/usr/bin/env python3
"""geminiweb.py login <acct>   visible browser at gemini.google.com; YOU sign in, then close the window
   geminiweb.py addlogin <acct> visible browser at the Google sign-in page; returns by itself once Gemini
                               shows a signed-in account (prints LOGGED_IN <email>), or when the window is closed
   geminiweb.py import <acct> "<Chrome profile dir>" [authuser]   copy that normal-Chrome profile's Google
                               session into profiles/<acct> (no password), verify, record email
   geminiweb.py check <acct>   probe headless, fall back to Xvfb (hidden display); saves the working mode + email
                               exit 0 ok, 3 logged out / captcha (login lost), 1 other failure
   geminiweb.py ask <acct> "问题"   one-off test question (prints markdown)"""
import os, sys, time
import web

SIGNIN = ("https://accounts.google.com/ServiceLogin?hl=zh-CN&continue=" + "https://gemini.google.com/app")


def save_email(acct, e):
    if e:
        open(os.path.join(web.DIR, "profiles", acct + ".email"), "w").write(e + "\n")


CLONE_EXCLUDE = ["Cache", "Code Cache", "GPUCache", "DawnGraphiteCache", "DawnWebGPUCache", "Service Worker/CacheStorage",
                 "Service Worker/ScriptCache", "IndexedDB", "File System", "Extensions", "Local Extension Settings",
                 "optimization_guide*", "Singleton*", "History*", "Visited Links", "Top Sites*", "Favicons*", "*.log"]


def import_chrome(acct, chrome_dir, authuser=0):
    """Extract plaintext Google cookies from local Chrome and inject into clean v10 profile (no raw SQLite copy)."""
    import shutil, chromecookies as C
    from pathlib import Path
    src = os.path.join(C.CHROME, chrome_dir)
    dst = os.path.join(web.DIR, "profiles", acct)
    if not os.path.isfile(os.path.join(src, "Cookies")):
        print("没有这个 Chrome 用户:", chrome_dir); return 1
    gsv_mod = getattr(getattr(web, "_gws", None), "gsv", None)
    (cookies, _) = gsv_mod.extract_cookies_from_sqlite_db(Path(src), domain_filter=gsv_mod.is_google_domain) if gsv_mod else (C.google_cookies(src), {})
    if not cookies:
        print("未提取到有效 Google Cookie:", chrome_dir); return 1
    shutil.rmtree(dst, ignore_errors=True); os.makedirs(dst, mode=0o700, exist_ok=True)
    try:
        os.remove(os.path.join(web.DIR, "profiles", acct + ".chrome"))
    except FileNotFoundError:
        pass
    if gsv_mod is not None:
        gsv_mod.inject_plaintext_cookies_v10(Path(dst), cookies, flush_sqlite=False, clear_v11_chrome_marker=True, acct_name=acct)
    open(os.path.join(web.DIR, "profiles", acct + ".authuser"), "w").write(f"{int(authuser)}\n")
    open(web.mode_file(acct), "w").write("headless\n")
    g = web.Gemini(acct, mode="headless").start()
    try:
        if gsv_mod is None and cookies:
            try:
                g.ctx.add_cookies(cookies)
            except Exception:
                pass
        st, box, snap = g.open()
        for _ in range(2):                  # first load of a fresh clone sometimes lands signed-out
            if st == "ok":
                break
            time.sleep(5); st, box, snap = g.open()
        e = g.email() if st == "ok" else ""
        print(f"clone {chrome_dir} authuser={authuser}: {st} {e} url={snap.get('url')}")
        if st != "ok" or not e:
            return 3 if st in ("logged_out", "captcha") else 1
        save_email(acct, e)
        if gsv_mod is not None and e:
            try:
                gsv_mod.record_google_sso_success(Path(web.DIR).parents[1], e, source_pool="gemini-web", source_profile_dir=Path(dst), cookies=g.ctx.cookies(), verified_ok=True, propagate=True, flush_sqlite=False)
            except Exception:
                pass
        print("IMPORTED", e, flush=True)
        return 0
    finally:
        g.close()


def export_session(acct, out):
    """Portable session: decrypted Google cookies (keyring v11 or basic v10) + authuser + email -> JSON."""
    import json, chromecookies as C
    prof = os.path.join(web.DIR, "profiles", acct, "Default")
    side = lambda ext: (open(os.path.join(web.DIR, "profiles", f"{acct}.{ext}")).read().strip()
                        if os.path.exists(os.path.join(web.DIR, "profiles", f"{acct}.{ext}")) else "")
    d = {"acct": acct, "email": side("email"), "authuser": int(side("authuser") or 0),
         "exported_at": time.time(), "cookies": C.google_cookies(prof)}
    with open(out, "w") as f:
        json.dump(d, f, ensure_ascii=False)
    os.chmod(out, 0o600)
    print(f"exported {acct} {d['email']} cookies={len(d['cookies'])}")
    return 0 if d["cookies"] else 1


def restore_session(acct, src):
    """New machine: fresh profiles/<acct> (Playwright, basic key) + inject exported cookies; verify."""
    import json, shutil
    d = json.load(open(src))
    dst = os.path.join(web.DIR, "profiles", acct)
    if os.path.isdir(os.path.join(dst, "Default")) and os.environ.get("GEMINIWEB_RESTORE_FORCE") != "1":
        print("已有登录配置，跳过（GEMINIWEB_RESTORE_FORCE=1 覆盖）:", acct); return 0
    shutil.rmtree(dst, ignore_errors=True); os.makedirs(dst, mode=0o700)
    try: os.remove(os.path.join(web.DIR, "profiles", f"{acct}.chrome"))
    except FileNotFoundError: pass
    open(os.path.join(web.DIR, "profiles", acct + ".authuser"), "w").write(f"{d.get('authuser', 0)}\n")
    open(web.mode_file(acct), "w").write("headless\n")
    g = web.Gemini(acct, mode="headless").start()
    try:
        g.ctx.add_cookies(d["cookies"])
        st, box, snap = g.open()
        e = g.email() if st == "ok" else ""
        print(f"restore {acct}: {st} {e}")
        if st == "ok" and e:
            save_email(acct, e)
        return 0 if st == "ok" else 3
    finally:
        g.close()


def addlogin(acct, timeout=int(os.environ.get("GEMINI_LOGIN_TIMEOUT", "900"))):
    """No-terminal add/re-login: sign in in the visible window; we detect success ourselves."""
    import urllib.parse as _up
    g = web.Gemini(acct, mode="headful").start(headful=True)
    rc = 1
    target_email = (os.environ.get("GEMINIWEB_LOGIN_EMAIL") or "").strip()
    start_url = (
        f"https://accounts.google.com/AccountChooser?Email={_up.quote(target_email)}&continue=https%3A%2F%2Fgemini.google.com%2Fapp"
        if target_email else SIGNIN
    )
    try:
        g.page.goto(start_url, wait_until="domcontentloaded", timeout=90000)
        print("浏览器已打开：请登录 Google 账号，登录成功后窗口会自动关闭。", flush=True)
        t0, seen = time.time(), 0
        while time.time() - t0 < timeout and g.ctx.pages:
            time.sleep(2)
            page = next((p for p in g.ctx.pages if (p.url or "").startswith("https://gemini.google.com")), None)
            if not page:
                continue
            g.page = page
            try:
                st = web.classify(g.snapshot(), has_input=g._first(web.INPUT, 3000) is not None)
            except Exception:
                continue
            e = g.email() if st == "ok" else ""
            seen = seen + 1 if st == "ok" and e else 0
            if seen >= 2:
                save_email(acct, e)
                open(os.path.join(web.DIR, "profiles", acct + ".authuser"), "w").write("0\n")
                try:
                    os.remove(os.path.join(web.DIR, "profiles", acct + ".chrome"))
                except FileNotFoundError:
                    pass
                open(web.mode_file(acct), "w").write("xvfb\n")
                gsv_mod = getattr(getattr(web, "_gws", None), "gsv", None)
                if gsv_mod is not None and e:
                    try:
                        from pathlib import Path as _P
                        gsv_mod.record_google_sso_success(_P(web.DIR).parents[1], e, source_pool="gemini-web", source_profile_dir=_P(web.DIR) / "profiles" / acct, cookies=g.ctx.cookies(), verified_ok=True, propagate=True, flush_sqlite=False)
                    except Exception:
                        pass
                print("LOGGED_IN", e, flush=True)
                time.sleep(3); rc = 0
                break
    except Exception as ex:
        print("login window error:", type(ex).__name__, str(ex)[:200], flush=True)
    finally:
        g.close()
    return rc


def login(acct):
    g = web.Gemini(acct, mode="headful").start(headful=True)
    g.page.goto(web.HOME_URL, wait_until="domcontentloaded", timeout=90000)
    print("浏览器已打开：请在窗口里登录 Google 账号并确认能看到 Gemini 对话框，然后关闭浏览器窗口。")
    try:
        while g.ctx.pages:
            time.sleep(1)
    except Exception:
        pass
    g.close()


def check(acct, modes=("headless", "xvfb")):
    res = {}
    for m in modes:
        g = web.Gemini(acct, mode=m)
        try:
            g.start(); st, box, snap = g.open()
            res[m] = st
            if st == "ok":
                save_email(acct, g.email())
            print(f"{m}: {st}  url={snap.get('url')}  title={g.page.title()!r}")
        except Exception as e:
            res[m] = "error"; print(f"{m}: error {type(e).__name__}: {str(e)[:200]}")
        finally:
            g.close()
        if res[m] == "ok":
            open(web.mode_file(acct), "w").write(m + "\n")
            print(f"使用模式: {m}")
            return 0
    print("未能以 ok 状态打开 Gemini（未登录/被拦截）。请运行 login.sh", acct)
    return 3 if set(res.values()) & {"logged_out", "captcha"} else 1


if __name__ == "__main__":
    cmd, acct = sys.argv[1], sys.argv[2]
    if cmd == "login":
        login(acct)
    elif cmd == "export":
        sys.exit(export_session(acct, sys.argv[3]))
    elif cmd == "restore":
        sys.exit(restore_session(acct, sys.argv[3]))
    elif cmd == "import":
        sys.exit(import_chrome(acct, sys.argv[3], int(sys.argv[4]) if len(sys.argv) > 4 else 0))
    elif cmd == "addlogin":
        sys.exit(addlogin(acct))
    elif cmd == "check":
        sys.exit(check(acct))
    elif cmd == "ask":
        import files
        acc = files.Access(files.load_cfg(), files.os.path.join(web.DIR, "apps", "cli", "file-access.log"))
        ctx, _ = files.context(sys.argv[3], acc)
        prompt = "\n\n".join(x for x in (files.SYSTEM.format(rounds=acc.cfg["max_rounds"], base=acc.cfg["base"]),
                                         sys.argv[3], ctx) if x)
        g = web.Gemini(acct).start()
        try:
            import gpool, models as M
            sett = gpool.app_settings(sys.argv[4] if len(sys.argv) > 4 else "gemini-web1")
            st, md, conv, rounds, seen = files.agent(lambda p, u: g.ask(p, u, model=sett["model"], level=sett["strength"]),
                                                     prompt, None, acc,
                                                     progress=lambda ps: print("🔎 正在阅读：", ps, flush=True))
            sel = (g.last or {}).get("select") or {}
            print(f"state={st} rounds={rounds} conv={conv} model={sel.get('model')} level={sel.get('level')} ok={sel.get('ok')} note={sel.get('note')}\n{md}")
        finally:
            g.close()
