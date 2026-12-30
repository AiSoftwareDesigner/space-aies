import os
import sys
import sqlite3
import hashlib
import tempfile
import shutil
import time
import json
import re
import secretstorage
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
from cryptography.hazmat.primitives import hashes
from playwright.sync_api import sync_playwright

def get_slack_cookies():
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

    keys = [get_key(pw) for pw in pws] + [get_key(b"peanuts")]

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
            except Exception:
                pass
        return None

    td = tempfile.mkdtemp()
    src = "/home/ubuntu/.config/google-chrome/Default/Cookies"
    dst = os.path.join(td, "Cookies")
    shutil.copy2(src, dst)
    conn = sqlite3.connect(dst)
    cur = conn.cursor()
    cur.execute("SELECT host_key, name, value, encrypted_value, path, expires_utc, is_secure, is_httponly, samesite FROM cookies WHERE host_key LIKE '%slack%'")
    rows = cur.fetchall()
    conn.close()
    shutil.rmtree(td)

    pw_cookies = []
    EPOCH = 11644473600
    now = time.time()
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
            "sameSite": {0: "None", 1: "Lax", 2: "Strict"}.get(ss, "Lax")
        }
        if c["sameSite"] == "None" and not c["secure"]:
            c["sameSite"] = "Lax"
        pw_cookies.append(c)
    return pw_cookies

def main():
    manifest_path = "/home/ubuntu/ai-group-chat/chatgptweb/manifests/slack-manifest-chatgpt-web1.json"
    manifest_text = open(manifest_path).read()

    cookies = get_slack_cookies()
    print(f"Loaded {len(cookies)} Slack cookies")

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=["--no-sandbox", "--disable-blink-features=AutomationControlled"])
        context = browser.new_context()
        context.add_cookies(cookies)
        page = context.new_page()

        print("Navigating to https://api.slack.com/apps ...")
        page.goto("https://api.slack.com/apps", timeout=25000)
        page.wait_for_timeout(2000)

        # Check if chatgpt-web1-think16 already exists in the list
        existing_app_link = page.query_selector("a:has-text('chatgpt-web1-think16')")
        app_id = None
        if existing_app_link:
            href = existing_app_link.get_attribute("href")
            print(f"Found existing app link: {href}")
            m = re.search(r"/apps/([A-Z0-9]+)", href)
            if m:
                app_id = m.group(1)
                print(f"Existing app_id = {app_id}")
                page.goto(f"https://api.slack.com/apps/{app_id}", timeout=25000)
                page.wait_for_timeout(2000)

        if not app_id:
            print("Clicking Create New App ...")
            page.click("button:has-text('Create New App')")
            page.wait_for_timeout(1000)
            page.click("text=From a manifest")
            page.wait_for_timeout(500)
            page.click("button:has-text('Continue')")
            page.wait_for_timeout(1500)

            print("Selecting workspace ai-team-bots ...")
            page.click("#manifest_team_and_input_workspace_select")
            page.wait_for_timeout(500)
            page.locator(".c-menu_item__button:has-text('ai-team-bots'), [role='option']:has-text('ai-team-bots')").first.click()
            page.wait_for_timeout(1000)

            print("Entering manifest into CodeMirror ...")
            page.click(".CodeMirror-scroll")
            page.keyboard.press("Control+A")
            page.keyboard.press("Backspace")
            page.keyboard.insert_text(manifest_text)
            page.wait_for_timeout(1000)

            print("Clicking Next ...")
            page.click("[data-qa='new_app_modal_go']")
            page.wait_for_timeout(2000)

            print("Clicking Create ...")
            page.locator(".c-sk-modal button:has-text('Create')").click()
            for _ in range(15):
                page.wait_for_timeout(1000)
                m = re.search(r"(A0[A-Z0-9]+)", page.url)
                if m:
                    break
            if not m:
                raise RuntimeError(f"Unexpected URL after app creation: {page.url}")
            app_id = m.group(1)
            print(f"App created successfully! app_id = {app_id}")

        page.screenshot(path=f"/tmp/slack_app_{app_id}_basic.png")

        # Step 1: App-level token
        print("Checking App-Level tokens on Basic Information page ...")
        # Ensure we are on basic page
        if not page.url.endswith(f"/apps/{app_id}") and not page.url.endswith(f"/apps/{app_id}/"):
            page.goto(f"https://api.slack.com/apps/{app_id}", timeout=25000)
            page.wait_for_timeout(2000)

        xapp_token = None
        # Check if token already exists on page
        # Usually listed under App-Level Tokens table
        tokens_on_page = re.findall(r"xapp-[0-9A-Za-z-]+", page.content())
        if tokens_on_page:
            xapp_token = tokens_on_page[0]
            print(f"Found existing xapp token on page: {xapp_token[:10]}...")

        if not xapp_token:
            print("Generating new App-Level Token ...")
            gen_btn = page.locator("button:has-text('Generate Token and Scopes'), button:has-text('Generate New Token')").first
            gen_btn.click()
            page.wait_for_timeout(1500)

            # Fill token name
            inp = page.locator("input[placeholder*='refer to your token']").first
            inp.click()
            page.keyboard.type("socket", delay=50)
            page.keyboard.press("Tab")
            page.wait_for_timeout(500)

            # Click Add Scope
            print("Adding connections:write scope ...")
            page.locator(".c-sk-modal button:has-text('Add Scope')").click()
            page.wait_for_timeout(500)
            page.locator("[role='option']:has-text('connections:write'), .c-menu_item:has-text('connections:write')").first.click()
            page.wait_for_timeout(1000)

            # Click Generate
            print("Submitting Generate Token modal ...")
            gen_btn = page.locator(".c-sk-modal button:has-text('Generate')")
            gen_btn.click()
            page.wait_for_timeout(2000)
            page.screenshot(path="/tmp/slack_token_generated.png")

            # Extract generated xapp token from input
            xapp_token = page.evaluate("""() => {
                const inputs = Array.from(document.querySelectorAll("input"));
                for (const inp of inputs) {
                    if (inp.value && inp.value.startsWith("xapp-")) return inp.value;
                }
                return null;
            }""")
            if not xapp_token:
                m_token = re.search(r"(xapp-[0-9A-Za-z-]+)", page.content())
                if m_token:
                    xapp_token = m_token.group(1)
            if not xapp_token:
                raise RuntimeError("Failed to extract xapp token from modal")
            print(f"Extracted xapp_token: {xapp_token[:10]}...")

            # Close modal
            done_btn = page.query_selector(".c-sk-modal button:has-text('Done')")
            if done_btn:
                done_btn.click()
                page.wait_for_timeout(1000)

        # Step 2: Install App to Workspace
        print("Navigating to install-on-team page ...")
        page.goto(f"https://api.slack.com/apps/{app_id}/install-on-team", timeout=25000)
        page.wait_for_timeout(5000)
        page.screenshot(path="/tmp/slack_install_page.png")

        # Check if already installed and xoxb token is visible
        tokens_on_page = re.findall(r"xoxb-[0-9A-Za-z-]+", page.content())
        xoxb_token = tokens_on_page[0] if tokens_on_page else None

        if not xoxb_token:
            print("Clicking Install to ai-team-bots ...")
            install_btn = page.locator("button:has-text('Install to ai-team-bots'), button:has-text('Install to Workspace'), button:has-text('Reinstall to ai-team-bots')").first
            install_btn.click()
            page.wait_for_url("**/oauth/**", timeout=25000)
            page.wait_for_timeout(2000)
            page.screenshot(path="/tmp/slack_oauth_authorize.png")

            print("Clicking Allow on OAuth page ...")
            allow_btn = page.locator("button:has-text('Allow'), input[value='Allow'], .c-button--primary").first
            allow_btn.click()
            page.wait_for_url(f"**/apps/{app_id}/**", timeout=25000)
            page.wait_for_timeout(4000)
            page.screenshot(path="/tmp/slack_install_success.png")

            xoxb_token = page.evaluate("""() => {
                const inputs = Array.from(document.querySelectorAll("input"));
                for (const inp of inputs) {
                    if (inp.value && inp.value.startsWith("xoxb-")) return inp.value;
                }
                return null;
            }""")
            if not xoxb_token:
                tokens_on_page = re.findall(r"xoxb-[0-9A-Za-z-]+", page.content())
                if tokens_on_page:
                    xoxb_token = tokens_on_page[0]

            if not xoxb_token:
                raise RuntimeError("Failed to extract xoxb token after installation")

        print(f"Extracted xoxb_token: {xoxb_token[:10]}...")

        # Save tokens
        tokens = {
            "app_id": app_id,
            "xapp_token": xapp_token,
            "xoxb_token": xoxb_token
        }
        token_file = "/home/ubuntu/ai-group-chat/chatgptweb/state/slack_tokens.json"
        os.makedirs(os.path.dirname(token_file), exist_ok=True)
        with open(token_file, "w") as f:
            json.dump(tokens, f, indent=2)
        print(f"Saved tokens to {token_file}")

        browser.close()
        print("SLACK SETUP COMPLETE!")

if __name__ == "__main__":
    main()
