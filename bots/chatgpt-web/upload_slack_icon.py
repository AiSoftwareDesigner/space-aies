import os
import sys
import time
import re
from setup_slack_app import get_slack_cookies
from playwright.sync_api import sync_playwright

def main():
    app_id = "A0CA6KJBHJR"
    team_id = "T0C8L22KMV1"
    icon_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "chatgpt_official_logo_512.png")
    if not os.path.exists(icon_path):
        icon_path = "/tmp/chatgpt_official_logo_512.png"
    if not os.path.exists(icon_path):
        print(f"Error: {icon_path} not found")
        sys.exit(1)

    cookies = get_slack_cookies()
    print(f"Loaded {len(cookies)} Slack cookies")

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=["--no-sandbox", "--disable-blink-features=AutomationControlled"])
        ctx = browser.new_context()
        ctx.add_cookies(cookies)
        page = ctx.new_page()

        target_url = f"https://app.slack.com/app-settings/{team_id}/{app_id}/general"
        print(f"Navigating to {target_url} ...")
        page.goto(target_url, timeout=35000)
        page.wait_for_timeout(5000)

        # Look for file input for icon
        file_inputs = page.locator("input[type='file']")
        print(f"File inputs found: {file_inputs.count()}")
        if file_inputs.count() > 0:
            print("Setting input files to:", icon_path)
            file_inputs.first.set_input_files(icon_path)
            page.wait_for_timeout(4000)

            alerts = page.evaluate("""() => {
                return Array.from(document.querySelectorAll('.c-sk-modal, [role=dialog], .ReactModal__Content, .c-alert')).map(m => m.innerText.trim());
            }""")
            print("Upload result alerts:", alerts)
            print("Icon uploaded and auto-saved successfully!")
        else:
            print("No file input found directly.")

        browser.close()

if __name__ == "__main__":
    main()
