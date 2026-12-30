"""Extract decrypted ChatGPT / OpenAI cookies from source profiles and inject into chatgptweb profiles."""
import hashlib
import os
import shutil
import sqlite3
import tempfile
import time
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
from playwright.sync_api import sync_playwright
import secretstorage

DIR = os.path.dirname(os.path.abspath(__file__))
PROXY = os.environ.get("CHATGPTWEB_PROXY", "http://127.0.0.1:7890")
EPOCH = 11644473600


def get_keys():
    os.environ["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path=/run/user/{os.getuid()}/bus"
    bus = secretstorage.dbus_init()
    pws = []
    for col in secretstorage.get_all_collections(bus):
        if not col.is_locked():
            for it in col.get_all_items():
                if it.get_label() == "Chrome Safe Storage":
                    pws.append(it.get_secret())

    def get_key(pw):
        kdf = PBKDF2HMAC(algorithm=hashes.SHA1(), length=16, salt=b"saltysalt", iterations=1)
        return kdf.derive(pw)

    return [get_key(pw) for pw in pws] + [get_key(b"peanuts")]


def dec(blob, keys, host):
    if blob[:3] not in (b"v10", b"v11"):
        return blob.decode("utf-8", "replace")
    for k in keys:
        cipher = Cipher(algorithms.AES(k), modes.CBC(b" " * 16))
        decryptor = cipher.decryptor()
        raw = decryptor.update(blob[3:]) + decryptor.finalize()
        pad = raw[-1]
        if not 1 <= pad <= 16:
            continue
        raw = raw[:-pad]
        if len(raw) >= 32 and raw[:32] == hashlib.sha256(host.encode()).digest():
            raw = raw[32:]
        try:
            return raw.decode("utf-8")
        except:
            pass
    return None


def extract_chatgpt_cookies(src_db, keys):
    if not os.path.exists(src_db):
        return []
    td = tempfile.mkdtemp()
    dst = os.path.join(td, "Cookies")
    shutil.copy2(src_db, dst)
    conn = sqlite3.connect(dst)
    cur = conn.cursor()
    cur.execute(
        "SELECT host_key, name, value, encrypted_value, path, expires_utc, is_secure, is_httponly, samesite FROM cookies WHERE host_key LIKE '%chatgpt%' OR host_key LIKE '%openai%'"
    )
    rows = cur.fetchall()
    conn.close()
    shutil.rmtree(td)

    now = time.time()
    out = []
    for host, name, val, enc, path, exp, sec, http, ss in rows:
        v = val or dec(enc, keys, host)
        if not v:
            continue
        expires = exp / 1e6 - EPOCH if exp else -1
        if expires != -1 and expires < now:
            continue
        c = {
            "name": name,
            "value": v,
            "domain": host,
            "path": path or "/",
            "expires": expires,
            "httpOnly": bool(http),
            "secure": bool(sec),
            "sameSite": {0: "None", 1: "Lax", 2: "Strict"}.get(ss, "Lax"),
        }
        if c["sameSite"] == "None" and not c["secure"]:
            c["sameSite"] = "Lax"
        out.append(c)
    return out


def inject_and_verify(target_acct, cookies):
    pdir = os.path.join(DIR, "profiles", target_acct)
    os.makedirs(pdir, mode=0o700, exist_ok=True)
    for lock in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
        lp = os.path.join(pdir, lock)
        if os.path.exists(lp) or os.path.islink(lp):
            try: os.unlink(lp)
            except: pass

    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            user_data_dir=pdir,
            headless=True,
            proxy={"server": PROXY},
            args=["--no-sandbox", "--disable-blink-features=AutomationControlled"],
            viewport={"width": 1280, "height": 860},
        )
        ctx.add_cookies(cookies)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto("https://chatgpt.com/", timeout=45000)
        page.wait_for_timeout(3000)

        # Check for banner / dialog dismissal
        btn = page.query_selector("button:has-text('Got it'), button:has-text('好的'), button:has-text('继续')")
        if btn:
            try: btn.click()
            except: pass

        has_input = page.locator("#prompt-textarea").count() > 0
        login_btn = page.locator("button[data-testid='login-button'], a[href*='/auth/login']").count() > 0
        status = "ok" if (has_input and not login_btn) else ("anonymous" if has_input else "logged_out")

        print(f"[{target_acct}] Result: status={status} has_input={has_input} login_btn={login_btn}")
        page.screenshot(path=f"/tmp/{target_acct}_status.png")
        ctx.close()
        return status


if __name__ == "__main__":
    keys = get_keys()

    # Sources of known ChatGPT cookies:
    sources = {
        "acct2": "/home/ubuntu/ai-group-chat/geminiweb/profiles/acct2/Default/Cookies",
        "acct4": "/home/ubuntu/ai-group-chat/geminiweb/profiles/acct4/Default/Cookies",
        "acct5": "/home/ubuntu/ai-group-chat/geminiweb/profiles/acct5/Default/Cookies",
    }

    for acct, src in sources.items():
        cookies = extract_chatgpt_cookies(src, keys)
        has_session = any("session-token" in c["name"] for c in cookies)
        print(f"Source for {acct}: {len(cookies)} cookies (has_session_token={has_session})")
        inject_and_verify(acct, cookies)
