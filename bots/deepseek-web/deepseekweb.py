#!/usr/bin/env python3
"""deepseekweb.py login <acct>   visible browser at chat.deepseek.com; sign in, then close the window
   deepseekweb.py check <acct>   probe headless / xvfb; exit 0 ok, 3 logged out / captcha, 1 failure
   deepseekweb.py ask <acct> "问题"   one-off test question (prints markdown)
"""
import os, sys, time
import web

DIR = os.path.dirname(os.path.abspath(__file__))


def login(acct):
    """Launch visible browser on desktop for human login with automated detection & cookie pre-injection."""
    print(f"正在管理员桌面（DISPLAY=:0）弹出 DeepSeek 登录窗口（账号 {acct}）...")
    import sys
    for _cg_dir in (os.path.join(os.path.dirname(DIR), "chatgpt-web"), "/home/ubuntu/ai-group-chat/chatgptweb"):
        if os.path.isdir(_cg_dir) and _cg_dir not in sys.path:
            sys.path.insert(0, _cg_dir)
    try:
        import login_google
        cookies = login_google.extract_google_cookies("Default")
    except Exception as e:
        cookies = []
        print(f"提取 Google Cookies 提示: {e}")

    c = web.DeepSeek(acct, mode="headful")
    c.start(headful=True)
    if cookies and c.ctx:
        try:
            c.ctx.add_cookies(cookies)
            print(f"已自动为账号 {acct} 预先注入 {len(cookies)} 条 Google 登录态 Cookies！")
        except Exception as e:
            print(f"注入 Cookies 提示: {e}")

    try:
        c.page.goto(web.HOME_URL, timeout=60000)
    except Exception as e:
        print(f"导航异常: {e}")

    print("登录窗口已弹在屏幕上，正在实时自动侦测登录态...")
    try:
        t0 = time.time()
        while time.time() - t0 < 600:
            try:
                if not c.page or c.page.is_closed():
                    break
                url = c.page.url or ""
                if "sign_in" not in url and "auth" not in url and ("deepseek.com" in url):
                    # Check for chat input or successful conversation page
                    inputs = c.page.locator("textarea#chat-input, textarea, div[contenteditable='true']")
                    if inputs.count() > 0 and inputs.first.is_visible():
                        print(f"🎉 检测到账号 {acct} 已成功进入 DeepSeek 聊天主页！自动保存登录态...")
                        time.sleep(2)
                        break
            except Exception:
                pass
            time.sleep(1.5)
    finally:
        c.close()

    print(f"账号 {acct} 登录凭证已持久化写入 profiles/{acct}/")
    try:
        import gpool
        gpool.clear_cooldown(acct)
        print(f"账号 {acct} 冷却已清除并自动激活！")
    except Exception as e:
        print(f"自动激活提示: {e}")


def check(acct):
    """Probe account login status. 0=ok, 3=logged_out/captcha, 1=other failure."""
    c = web.DeepSeek(acct)
    try:
        c.start(headful=False)
        st, box, snap = c.open()
        print(f"check {acct}: status={st} url={snap.get('url', '')}")
        if st == "ok":
            return 0
        elif st in ("logged_out", "captcha"):
            return 3
        else:
            return 1
    except Exception as e:
        print(f"check {acct} error: {e}")
        return 1
    finally:
        c.close()


def ask(acct, prompt):
    """One-off prompt test."""
    c = web.DeepSeek(acct)
    try:
        c.start(headful=False)
        st, md, conv = c.ask(prompt)
        print(f"status: {st}\nconversation: {conv}\n\n{md}")
        return 0 if st == "ok" else 1
    finally:
        c.close()


if __name__ == "__main__":
    if len(sys.argv) < 3:
        print(__doc__.strip())
        sys.exit(2)
    cmd, a = sys.argv[1], sys.argv[2]
    if cmd == "login":
        login(a)
    elif cmd == "check":
        sys.exit(check(a))
    elif cmd == "ask":
        p = sys.argv[3] if len(sys.argv) > 3 else "你好，请确认你的模型版本并介绍你的核心能力。"
        sys.exit(ask(a, p))
    else:
        print(f"未知子命令: {cmd}")
        sys.exit(2)
