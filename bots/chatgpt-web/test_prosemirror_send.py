import time
from web import ChatGPT

bot = ChatGPT("acct2", mode="xvfb")
bot.start()
st, box, snap = bot.open(None)
print("Opened st:", st)

# Wait for ProseMirror to mount
print("Waiting for ProseMirror...")
bot.page.wait_for_selector("div.ProseMirror", timeout=15000)
pm = bot.page.locator("div.ProseMirror").first
print("Found ProseMirror!")

pm.focus()
pm.fill("你好，请只回复数字 888", force=True)
time.sleep(1)

# Check send button
send_btn = bot.page.locator("button[aria-label=发送], button[data-testid=send-button]").first
print("Send button count:", send_btn.count())
if send_btn.count():
    print("disabled:", send_btn.get_attribute("disabled"))
    print("aria-disabled:", send_btn.get_attribute("aria-disabled"))
    print("Clicking send...")
    send_btn.click()
    print("Clicked! Waiting 10s for response...")
    time.sleep(10)
    snap2 = bot.snapshot()
    print("Count:", snap2.get("count"), "Stop:", snap2.get("stop"))
    print("HTML len:", len(snap2.get("html", "")))
    print("HTML preview:", snap2.get("html", "")[:300])

bot.page.screenshot(path="/home/ubuntu/ai-group-chat-deploy/chatgptweb/pm_result.png")
bot.close()
