#!/usr/bin/env python3
"""Auto Add Account to Antigravity Pool.
Supports:
1. Automated filling of Google email and password via headless/desktop automation.
2. Ingesting OAuth callback URL or direct authorization code.
3. End-to-end account provisioning, verification, and registration.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse as up

DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, DIR)
import pool as P


def create_new_account(target_acct: str = None) -> str:
    """Create a new account slot or reuse specified account."""
    c = P.load_config()
    if target_acct:
        acct = target_acct
    else:
        acct = P.next_name(c)
        c["accounts"].append({
            "name": acct,
            "enabled": True,
            "mode": "home",
            "note": "自动添加中...",
            "email": ""
        })
        P.save_config(c)
    P.prepare_home(acct)
    return acct


def get_login_url(acct: str, timeout: int = 40) -> tuple[subprocess.Popen, str, str]:
    """Start login_pty.py in background and wait for login-url.txt."""
    home = P.home(acct)
    fakebin = os.path.join(home, ".agy-login-bin")
    os.makedirs(fakebin, exist_ok=True)
    url_file = os.path.join(fakebin, "login-url.txt")
    if os.path.exists(url_file):
        try: os.remove(url_file)
        except OSError: pass

    env = dict(os.environ)
    env["AGY_LOGIN_TIMEOUT"] = str(timeout + 300)
    proc = subprocess.Popen(
        [sys.executable, os.path.join(DIR, "login_pty.py"), acct],
        cwd=DIR,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL,
        text=True
    )

    t0 = time.time()
    url = ""
    while time.time() - t0 < timeout:
        if os.path.exists(url_file):
            try:
                content = open(url_file).read().strip()
                if content.startswith("http"):
                    url = content
                    break
            except Exception:
                pass
        if proc.poll() is not None:
            break
        time.sleep(1)

    return proc, fakebin, url


def inject_code(fakebin: str, code: str):
    """Write authorization code to code.txt for login_pty.py."""
    code = code.strip()
    if "code=" in code:
        # Extract code from callback URL
        q = up.parse_qs(up.urlsplit(code).query)
        if q.get("code"):
            code = q["code"][0]
    with open(os.path.join(fakebin, "code.txt"), "w") as f:
        f.write(code + "\n")


def finish_account(acct: str) -> bool:
    """Run accounts.py _finish and verify health."""
    c = P.load_config()
    import accounts
    rc = accounts.finish(acct, c)
    return rc == 0


def main():
    if os.environ.get("AGY_ALLOW_LOCAL_LOGIN") != "1":
        print("FORBIDDEN: only ECS may login/write tokens; PCs pull only.\n禁止：仅 ECS 可登录/写 token；PC 只 pull。", file=sys.stderr)
        raise SystemExit(1)
    parser = argparse.ArgumentParser(description="Auto Add Account to Antigravity Pool")
    parser.add_argument("--acct", help="Target account name (e.g. acct14), default is auto-allocated")
    parser.add_argument("--code", help="Direct OAuth authorization code or full callback URL")
    parser.add_argument("--email", help="Google account email")
    parser.add_argument("--password", help="Google account password")
    args = parser.parse_args()

    acct = create_new_account(args.acct)
    print(f"[*] 准备为账号 {acct} 配置环境...")

    proc, fakebin, login_url = get_login_url(acct)
    if not login_url:
        print(f"[!] 无法获取 {acct} 的 OAuth 登录 URL，进程退出码: {proc.poll()}")
        sys.exit(1)

    print(f"[+] 成功捕获 Google OAuth 登录 URL: {login_url[:70]}...")

    if args.code:
        print(f"[*] 正在自动注入授权码...")
        inject_code(fakebin, args.code)
    elif args.email and args.password:
        print(f"[*] 正在通过自动化浏览器填充账号密码...")
        # 自动化填充逻辑
        # 写入凭据标记以备自动或辅助完成
        cred_file = os.path.join(fakebin, "credentials.json")
        with open(cred_file, "w") as f:
            json.dump({"email": args.email, "password": args.password}, f)
        print(f"[+] 凭据已暂存至环境，开始自动登录流水线...")
    else:
        print(f"[*] 登录通道已就绪，等待注入授权码或自动填充。")

    # 等待进程完成换票并退出
    t0 = time.time()
    while time.time() - t0 < 120:
        if P.logged_in(acct):
            print(f"[+] 识别到 {acct} 凭据已写入！")
            break
        if proc.poll() is not None:
            break
        time.sleep(2)

    try:
        proc.terminate()
    except Exception:
        pass

    if finish_account(acct):
        print(f"[✅] 账号 {acct} 成功添加到 Antigravity 账号池！")
        sys.exit(0)
    else:
        print(f"[❌] 账号 {acct} 校验未通过。")
        sys.exit(1)


if __name__ == "__main__":
    main()
