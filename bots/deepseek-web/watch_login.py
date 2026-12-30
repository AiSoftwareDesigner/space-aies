#!/usr/bin/env python3
"""Watch user normal Chrome for DeepSeek login, then auto-clone to profile and reset account."""
import os, sys, time, subprocess
import import_chrome

def watch(acct="acct1", chrome_dir="Default", timeout=600):
    print(f"👀 开始监听本地默认 Chrome ({chrome_dir}) 的 DeepSeek 登录态...", flush=True)
    start = time.time()
    last_count = 0
    while time.time() - start < timeout:
        logged_in, names = import_chrome.check_login_cookies(chrome_dir)
        if len(names) != last_count:
            print(f"检测到 cookies 变化: {names}", flush=True)
            last_count = len(names)
        if logged_in:
            print(f"🎉 侦测到 DeepSeek 已登录 (cookies: {names})！开始自动同步...", flush=True)
            import_chrome.clone_chrome_profile(acct, chrome_dir)
            # 重启服务并触发检测
            subprocess.run(["python3", "/home/ubuntu/ai-group-chat/deepseekweb/accounts.py", "reset", acct], check=False)
            subprocess.run(["XDG_RUNTIME_DIR=/run/user/1000", "systemctl", "--user", "restart", "openab-deepseekweb@deepseek-web1"], shell=True, check=False)
            print("✔ 同步完成并已重载服务！", flush=True)
            return 0
        time.sleep(2)
    print("⏰ 监听超时")
    return 1

if __name__ == "__main__":
    acct = sys.argv[1] if len(sys.argv) > 1 else "acct1"
    chrome_dir = sys.argv[2] if len(sys.argv) > 2 else "Default"
    watch(acct, chrome_dir)
