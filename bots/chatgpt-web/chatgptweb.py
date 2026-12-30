#!/usr/bin/env python3
"""chatgptweb.py login <acct>   visible browser at chatgpt.com; sign in, then close the window
   chatgptweb.py check <acct>   probe headless / xvfb; exit 0 ok, 3 logged out / captcha, 1 failure
   chatgptweb.py ask <acct> "问题"   one-off test question (prints markdown)
"""
import os, sys, time
import web

DIR = os.path.dirname(os.path.abspath(__file__))


def login(acct):
    """Launch visible browser for human login."""
    print(f"打开浏览器窗口以登录 ChatGPT 账号 {acct} ...")
    c = web.ChatGPT(acct, mode="headful")
    c.start(headful=True)
    c.page.goto(web.HOME_URL, timeout=60000)
    print("请在浏览器中完成登录，确认能看到输入框后关闭浏览器窗口即可保存登录态。")
    try:
        while True:
            try:
                if not c.page or c.page.is_closed():
                    break
            except Exception:
                break
            time.sleep(1)
    finally:
        c.close()
    print(f"账号 {acct} 登录窗口已关闭，配置已保存至 profiles/{acct}/")


def check(acct):
    """Probe account login status. 0=ok, 3=logged_out/captcha, 1=other failure."""
    c = web.ChatGPT(acct)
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
    c = web.ChatGPT(acct)
    try:
        c.start(headful=False)
        st, md, conv = c.ask(prompt)
        print(f"status: {st}\nconversation: {conv}\n\n{md}")
        return 0 if st == "ok" else 1
    finally:
        c.close()


if __name__ == "__main__":
    if len(sys.argv) < 3:
        print(f"用法: {sys.argv[0]} login|check|ask <acct> [prompt]")
        sys.exit(1)
    cmd = sys.argv[1]
    acct = sys.argv[2]
    if cmd == "login":
        login(acct)
    elif cmd == "check":
        sys.exit(check(acct))
    elif cmd == "ask":
        prompt = sys.argv[3] if len(sys.argv) > 3 else "你好"
        sys.exit(ask(acct, prompt))
    else:
        print(f"未知命令: {cmd}")
        sys.exit(1)
