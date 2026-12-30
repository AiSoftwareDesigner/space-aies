import time
from web import ChatGPT

bot = ChatGPT("acct2", mode="xvfb")
bot.start()
st, box, snap = bot.open(None)
print("Open st:", st)

t0 = time.time()
while time.time() - t0 < 30:
    body = bot.page.inner_text("body")
    has_loading = "正在加载个人资料" in body
    send_btn = bot.page.locator("button[aria-label=\"发送\"]").first
    disabled = send_btn.get_attribute("disabled") if send_btn.count() else "no_btn"
    aria = send_btn.get_attribute("aria-disabled") if send_btn.count() else "no_btn"
    print("Elapsed: %.1fs | loading_profile: %s | send disabled: %s ariaDisabled: %s" % (
        time.time() - t0, has_loading, disabled, aria
    ))
    if not has_loading:
        print("Profile finished loading!")
        break
    time.sleep(2)

bot.close()
