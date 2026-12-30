#!/usr/bin/env python3
"""Import/Clone logged-in session from user's NORMAL Chrome (~/.config/google-chrome)
into deepseekweb/profiles/<acct>. No passwords retyped!
"""
import os, sys, shutil, subprocess, time, sqlite3, tempfile, json

DIR = os.path.dirname(os.path.abspath(__file__))
CHROME = os.path.expanduser("~/.config/google-chrome")

CLONE_EXCLUDE = [
    "Cache", "Code Cache", "GPUCache", "DawnGraphiteCache", "DawnWebGPUCache",
    "Service Worker/CacheStorage", "Service Worker/ScriptCache", "IndexedDB",
    "File System", "Extensions", "Local Extension Settings", "optimization_guide*",
    "Singleton*", "History*", "Visited Links", "Top Sites*", "Favicons*", "*.log"
]


def check_login_cookies(chrome_dir="Default"):
    """Check if deepseek login token exists in chrome profile."""
    cp = os.path.join(CHROME, chrome_dir, "Cookies")
    if not os.path.exists(cp):
        return False, []
    td = tempfile.mkdtemp(prefix="ds-chk-")
    try:
        tmp_db = os.path.join(td, "Cookies")
        shutil.copy2(cp, tmp_db)
        con = sqlite3.connect(tmp_db)
        rows = con.execute("select name from cookies where host_key like '%deepseek%'").fetchall()
        names = [r[0] for r in rows]
        # userToken is DeepSeek's main auth token
        logged_in = any(n in names for n in ("userToken", "auth_token", "token"))
        return logged_in, names
    except Exception as e:
        return False, []
    finally:
        shutil.rmtree(td, ignore_errors=True)


def clone_chrome_profile(acct="acct1", chrome_dir="Default"):
    """Clone user's normal Chrome profile into deepseekweb/profiles/<acct>."""
    src = os.path.join(CHROME, chrome_dir)
    dst = os.path.join(DIR, "profiles", acct)
    if not os.path.isfile(os.path.join(src, "Cookies")):
        print(f"❌ 未找到 Chrome 用户目录: {src}")
        return False

    os.makedirs(os.path.join(dst, "Default"), mode=0o700, exist_ok=True)
    # Copy Local State
    ls = os.path.join(CHROME, "Local State")
    if os.path.isfile(ls):
        shutil.copy2(ls, dst)

    # Rsync profile
    cmd = ["rsync", "-a", *[f"--exclude={e}" for e in CLONE_EXCLUDE], src + "/", os.path.join(dst, "Default") + "/"]
    subprocess.run(cmd, check=True)

    with open(os.path.join(dst, ".chrome_source"), "w") as f:
        f.write(f"{chrome_dir}\n")

    print(f"✔ 成功将本地默认 Chrome ({chrome_dir}) 的全量 Google 账号与会话克隆至 {dst}")
    return True


if __name__ == "__main__":
    acct = sys.argv[1] if len(sys.argv) > 1 else "acct1"
    chrome_dir = sys.argv[2] if len(sys.argv) > 2 else "Default"
    clone_chrome_profile(acct, chrome_dir)
